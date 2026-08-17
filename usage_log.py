"""Usage logging for Run Simulation events.

Best-effort, columnar CSV log written by the UI app (only writer process).
One row per "Run Simulation" click, gated by an explicit ``usage_event`` marker
so future reuse of ``/save_run_config`` cannot overcount non-runs.

Design notes live in ``docs/usage-report-log-plan.md``. Key properties:
  * Columnar schema (common fields as columns, mode-specific extras as JSON ``details``).
  * Rotation: up to 950,000 data rows + 1 header per file, max 2 files.
  * Windows-safe rotation: retry/backoff then defer — a locked rotate never drops a row.
  * All writes serialized by a thread lock (single writer process).
  * Never raises into the run path; any failure is logged and swallowed.
"""

from __future__ import annotations

import csv
import datetime as _dt
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path

# ── Config ──────────────────────────────────────────────────────────────────────

ENABLED = os.environ.get("USAGE_LOG_ENABLED", "1").strip() != "0"
MAX_DATA_ROWS = 950_000  # data rows per file (header row is separate, not counted)

_LOG = logging.getLogger(__name__)


def _resolve_usage_dir() -> Path:
    """Single source of truth shared with the Manage reader (see plan §3.2)."""
    override = os.environ.get("USAGE_LOG_DIR", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parent / "logs" / "usage"


USAGE_DIR = _resolve_usage_dir()
ACTIVE = USAGE_DIR / "usage_log.csv"
PREV = USAGE_DIR / "usage_log.1.csv"


def _audit_logging_state() -> None:
    """Record whether usage logging is enabled, at import time.

    Control 2.02 requires security-setting changes to be captured. Disabling the
    usage log is such a change, and USAGE_LOG_ENABLED=0 previously took effect
    silently -- the audit trail simply stopped, with nothing anywhere recording
    that it had been switched off or by whom.

    Two records are written. The application log always states the posture, so
    "was logging on that day?" is answerable. When logging is being disabled, a
    final marker is also appended to the usage log itself, so the gap is visible
    to whoever reads that file rather than only to whoever reads the service log.
    """
    if ENABLED:
        _LOG.info("AUDIT usage logging ENABLED (USAGE_LOG_ENABLED != 0), dir=%s", USAGE_DIR)
        return

    _LOG.warning(
        "AUDIT usage logging DISABLED by USAGE_LOG_ENABLED=0 -- no run activity "
        "will be recorded for the lifetime of this process (dir=%s)",
        USAGE_DIR,
    )
    # Best-effort marker in the log being silenced. Never raises: an unwritable
    # directory is exactly the condition under which logging is already lost.
    try:
        _append_disabled_marker()
    except Exception:  # pragma: no cover - defensive
        _LOG.warning("AUDIT could not write the usage-log disabled marker", exc_info=True)


def _append_disabled_marker() -> None:
    """Append a single row marking the point at which logging was switched off."""
    USAGE_DIR.mkdir(parents=True, exist_ok=True)
    is_new = not ACTIVE.exists() or ACTIVE.stat().st_size == 0
    with open(ACTIVE, "a", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        if is_new:
            writer.writerow(HEADER)
        row = [""] * len(HEADER)
        row[0] = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        row[1] = "audit-logging-disabled"
        row[2] = "system"
        row[HEADER.index("details")] = json.dumps({"event": "usage_logging_disabled", "reason": "USAGE_LOG_ENABLED=0"})
        writer.writerow(row)


# ── Schema / versioning ─────────────────────────────────────────────────────────

SCHEMA_VERSION = 2  # bump when columns are added/renamed
HEADER_V1 = [
    "time",
    "run_id",
    "user_name",
    "constellation_type",
    "analysis_mode",
    "num_satellites_configured",
    "num_planes",
    "freq_ghz",
    "eirp_dbw",
    "bandwidth_mhz",
    "rx_gain_dbi",
    "details",
]
# v2 adds the event source and the stable subject identifier. New columns are
# appended, never inserted: a v1 file keeps its column positions, so the reader
# resolves it by header row and back-fills the new fields as empty.
HEADER_V2 = HEADER_V1 + ["source_ip", "user_sub"]
HEADER = HEADER_V2  # the writer always writes the current version's header

# Reader registry: on-disk header row -> version tag. Future versions register here.
# Both are registered so a rotated v1 file stays readable after the bump.
KNOWN_HEADERS = {tuple(HEADER_V1): "v1", tuple(HEADER_V2): "v2"}

# ── State ───────────────────────────────────────────────────────────────────────

_LOCK = threading.Lock()
_counter: int | None = None  # in-process data-row count of ACTIVE; lazily initialized


# ── Sanitization (plan §3.6) ────────────────────────────────────────────────────

def _scrub(v) -> str:
    """Enforce single-line: strip CR/LF. Applied to every field."""
    if v is None:
        return ""
    return str(v).replace("\r", " ").replace("\n", " ")


def _harden(v) -> str:
    """Text/user fields: scrub + Excel formula-injection guard."""
    s = _scrub(v)
    return ("'" + s) if s[:1] in ("=", "+", "-", "@") else s


def _num(v) -> str:
    """Numeric fields: scrub only, NO formula prefix (keeps -3 as -3, not '-3)."""
    return _scrub(v)


# ── Row construction (plan §3.3 / §3.4) ─────────────────────────────────────────

def _put(d: dict, key: str, val) -> None:
    if val is not None:
        d[key] = val


def build_usage_columns(config: dict) -> dict:
    """Fixed columns from the nested keys emitted by collectFormData()."""
    constellation = config.get("constellation") or {}
    mode = constellation.get("mode") or ""
    analysis = config.get("analysis") or {}
    amode = analysis.get("mode") or ""
    rf = config.get("rf") or {}

    num_planes = ""
    if mode == "synthetic":
        syn = constellation.get("synthetic") or {}
        np_ = syn.get("num_planes")
        spp = syn.get("sats_per_plane")
        if np_ is not None:
            num_planes = np_
        if isinstance(np_, (int, float)) and isinstance(spp, (int, float)):
            num_sats = int(np_) * int(spp)
        else:
            num_sats = ""
    elif mode == "live":
        num_sats = (constellation.get("live") or {}).get("max_sats", "")
    elif mode == "fixed":
        num_sats = 1
    elif mode == "geo":
        geo = constellation.get("geo") or {}
        if geo.get("source") == "manual":
            sats = geo.get("satellites")
            num_sats = len(sats) if isinstance(sats, list) else ""
        else:
            num_sats = geo.get("max_sats", "")
    else:
        num_sats = ""

    return {
        "constellation_type": mode,
        "analysis_mode": amode,
        "num_satellites_configured": num_sats,
        "num_planes": num_planes,
        "freq_ghz": rf.get("frequency_ghz", ""),
        "eirp_dbw": rf.get("eirp_dbw", ""),
        "bandwidth_mhz": rf.get("bandwidth_mhz", ""),
        "rx_gain_dbi": rf.get("rx_gain_dbi", ""),
    }


def build_details(config: dict) -> str:
    """Mode-specific extras as a compact JSON object (robustly parseable)."""
    constellation = config.get("constellation") or {}
    mode = constellation.get("mode") or ""
    analysis = config.get("analysis") or {}
    amode = analysis.get("mode") or ""
    rf = config.get("rf") or {}
    d: dict = {}

    if mode == "synthetic":
        syn = constellation.get("synthetic") or {}
        for k in ("sats_per_plane", "altitude_km", "inclination_deg",
                  "raan_spacing", "phase_offset", "pattern"):
            _put(d, k, syn.get(k))
    elif mode == "live":
        live = constellation.get("live") or {}
        _put(d, "live_constellation", live.get("constellation"))
        _put(d, "tle_source", live.get("tle_source"))
        _put(d, "max_sats", live.get("max_sats"))
    elif mode == "fixed":
        fixed = constellation.get("fixed") or {}
        _put(d, "fixed_lat", fixed.get("lat"))
        _put(d, "fixed_lon", fixed.get("lon"))
        _put(d, "fixed_alt_km", fixed.get("alt_km"))
    elif mode == "geo":
        geo = constellation.get("geo") or {}
        _put(d, "geo_source", geo.get("source"))
        _put(d, "geo_category", geo.get("category"))
        _put(d, "geo_max_sats", geo.get("max_sats"))
        _put(d, "multibeam_enabled", geo.get("multibeam_enabled"))
        _put(d, "multibeam_bandwidth_mhz", geo.get("multibeam_bandwidth_mhz"))
        _put(d, "freq_reuse_factor", geo.get("freq_reuse_factor"))

    if amode == "point":
        point = analysis.get("point") or {}
        _put(d, "lat", point.get("lat"))
        _put(d, "lon", point.get("lon"))
        _put(d, "min_el", point.get("min_el"))
    elif amode == "coverage":
        cov = analysis.get("coverage") or {}
        for k in ("lat", "lon", "side_length_km", "granularity_km",
                  "min_el", "duration_h", "step_s"):
            _put(d, k, cov.get(k))
    elif amode == "footprint":
        fp = analysis.get("footprint") or {}
        for k in ("rx_power_threshold_dbm", "duration_h", "step_s"):
            _put(d, k, fp.get(k))

    _put(d, "antenna_model", rf.get("antenna_model"))

    return json.dumps(d, separators=(",", ":"), ensure_ascii=False)


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_row(
    run_id: str,
    user_name: str,
    config: dict,
    source_ip: str = "",
    user_sub: str = "",
) -> list:
    c = build_usage_columns(config)
    return [
        _scrub(_now_iso()),
        _scrub(run_id),
        _harden(user_name),
        _harden(c["constellation_type"]),
        _harden(c["analysis_mode"]),
        _num(c["num_satellites_configured"]),
        _num(c["num_planes"]),
        _num(c["freq_ghz"]),
        _num(c["eirp_dbw"]),
        _num(c["bandwidth_mhz"]),
        _num(c["rx_gain_dbi"]),
        _harden(build_details(config)),  # JSON text cell; starts with '{' so guard never fires
        _harden(source_ip),
        _harden(user_sub),
    ]


# ── Rotation / file IO (plan §3.5) ──────────────────────────────────────────────

def _count_data_rows(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            physical = sum(1 for _ in f)
        return max(0, physical - 1)  # minus header
    except OSError:
        return 0


def _ensure_counter() -> None:
    global _counter
    if _counter is None:
        _counter = _count_data_rows(ACTIVE)


def _try_rotate(attempts: int = 5, base_delay: float = 0.05) -> bool:
    """Delete old .1, rename active -> .1. Retry on Windows lock; caller defers on failure."""
    for i in range(attempts):
        try:
            if PREV.exists():
                os.remove(PREV)  # PermissionError/WinError 32 if a reader holds it
            os.replace(ACTIVE, PREV)  # atomic rename; new ACTIVE created on next append
            return True
        except FileNotFoundError:
            return True  # nothing to rotate (ACTIVE already gone)
        except PermissionError:
            time.sleep(base_delay * (2 ** i))
    return False


def _append_row(row: list) -> None:
    USAGE_DIR.mkdir(parents=True, exist_ok=True)
    write_header = (not ACTIVE.exists()) or ACTIVE.stat().st_size == 0
    with open(ACTIVE, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if write_header:
            w.writerow(HEADER)
        w.writerow(row)


# ── Public API ──────────────────────────────────────────────────────────────────

def log_run(
    user_name: str,
    config: dict,
    source_ip: str = "",
    user_sub: str = "",
) -> None:
    """Append one usage row. Best-effort: never raises into the caller.

    source_ip is the request's remote address. The application runs behind
    ProxyFix(x_for=1) and nginx sets X-Forwarded-For, so request.remote_addr is
    already the real client address and needs no header parsing here.
    """
    if not ENABLED:
        return
    try:
        run_id = uuid.uuid4().hex[:16]  # 64-bit; 8 chars would collide under ~1.9M rows
        row = build_row(run_id, user_name, config, source_ip, user_sub)  # outside the lock (pure)
        with _LOCK:
            global _counter
            _ensure_counter()
            if _counter >= MAX_DATA_ROWS:
                if _try_rotate():
                    _counter = 0
                # else: rotation deferred (reader holds file) — append anyway, retry next run
            _append_row(row)  # ALWAYS append: a locked rotate never drops the row
            _counter += 1
    except Exception as e:  # noqa: BLE001 — best-effort telemetry must not break the run
        print(f"[usage_log] failed: {e}")


# Emitted at import, after HEADER is defined so the marker row can be shaped.
# Placed here rather than beside ENABLED because _append_disabled_marker needs
# the schema, and the audit record is worthless if it cannot name the columns.
_audit_logging_state()


# ── Data-lifecycle audit events ────────────────────────────────────────────────
#
# Separate from the run log on purpose. That file is columnar and run-shaped
# (constellation type, satellite counts, RF parameters); forcing export and
# deletion events into those columns would distort both. These are append-only
# JSON lines beside it.
#
# Control 2.06 asks whether access to customer data appears in an activity log.
# Export and deletion are exactly that, whether performed by the user or by an
# administrator, so both are recorded here.

EVENTS = USAGE_DIR / "data_events.jsonl"


def log_event(*, action: str, user_name: str, user_sub: str, source_ip: str = "", detail: dict | None = None,
              actor_name: str = "", actor_sub: str = "") -> None:
    """Append one data-lifecycle audit event. Never raises into the caller.

    user_* identify whose data was acted on; actor_* identify who did it when
    that is somebody else. For a self-service action they are the same person
    and the actor fields stay empty, which is what makes an administrator's
    action distinguishable from a user's own in the log.
    """
    entry = {
        "time": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "action": _scrub(action),
        "user_name": _scrub(user_name),
        "user_sub": _scrub(user_sub),
        "actor_name": _scrub(actor_name or user_name),
        "actor_sub": _scrub(actor_sub or user_sub),
        "self_service": not bool(actor_sub and actor_sub != user_sub),
        "source_ip": _scrub(source_ip),
        "detail": detail or {},
    }
    try:
        USAGE_DIR.mkdir(parents=True, exist_ok=True)
        with open(EVENTS, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except Exception as exc:  # noqa: BLE001 - audit must not break the action
        _LOG.warning("Failed to write data event %s: %s", action, exc)
