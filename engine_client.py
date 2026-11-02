"""
engine_client.py  —  HTTP client for astra engine services.

Provides wrapper functions that call the radio engine (port 8010) and
constellation engine (port 8020) over HTTP.

Configuration (environment variables):
  RADIO_ENGINE_URL          Default: http://localhost:8010
  CONSTELLATION_ENGINE_URL  Default: http://localhost:8020
  USE_ENGINE_HTTP           Set to "1" to route compute through HTTP engines.
                            Default: "0" (use in-process fallback).
  ENGINE_HTTP_TIMEOUT       Per-request timeout in seconds. Default: 30.
  ENGINE_POLL_INTERVAL      Polling interval for async jobs in seconds. Default: 5.
  ENGINE_POLL_MAX_WAIT      Max total wait for async jobs in seconds. Default: 120.

Usage:
    from engine_client import radio_footprint, constellation_pass_analysis

    # When USE_ENGINE_HTTP=1 and engine is reachable, uses HTTP.
    # Otherwise falls back transparently to the in-process function.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Callable

import requests
import requests.adapters
from astra_shared.clutter_config import ClutterConfigError, normalize_clutter_rf
from astra_shared.rf_schema import RfConfigError, convert_rf_block

logger = logging.getLogger(__name__)


class GridResult(tuple):
    def __new__(cls, points, bounds, clutter=None, clutter_counts=None):
        result = super().__new__(cls, (points, bounds))
        result.clutter = clutter
        result.clutter_counts = clutter_counts
        return result


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

_radio_url_from_env = os.environ.get("RADIO_ENGINE_URL")
_const_url_from_env = os.environ.get("CONSTELLATION_ENGINE_URL")

RADIO_ENGINE_URL = (_radio_url_from_env or "http://localhost:8010").rstrip("/")
CONSTELLATION_ENGINE_URL = (_const_url_from_env or "http://localhost:8020").rstrip("/")
USE_ENGINE_HTTP: bool = os.environ.get("USE_ENGINE_HTTP", "0") == "1"
ENGINE_HTTP_TIMEOUT: float = float(os.environ.get("ENGINE_HTTP_TIMEOUT", "180"))
ENGINE_POLL_INTERVAL: float = float(os.environ.get("ENGINE_POLL_INTERVAL", "5"))
ENGINE_POLL_MAX_WAIT: float = float(os.environ.get("ENGINE_POLL_MAX_WAIT", "120"))
ENGINE_HTTP_MAX_RETRIES: int = int(os.environ.get("ENGINE_HTTP_MAX_RETRIES", "10"))
ENGINE_HTTP_RETRY_INTERVAL: float = float(os.environ.get("ENGINE_HTTP_RETRY_INTERVAL", "120"))
# No default. The previous fallback was "dev-shared-token", the same literal
# both engines used, so with the variable unset the UI and the engines agreed on
# a constant published in these repositories. Both engines now refuse to start
# without a real value; if this is unset the header is simply omitted below and
# every engine call returns 401, which is a visible failure rather than a silent
# downgrade to a public secret.
ENGINE_SECRET_TOKEN = os.environ.get("ENGINE_SECRET_TOKEN", "")
OWNED_JOB_IDS_MAX: int = int(os.environ.get("UI_OWNED_JOB_IDS_MAX", "1024"))


class RadioValidationError(ValueError):
    """Structured request validation returned by the radio engine."""

    def __init__(self, envelope: dict):
        self.envelope = envelope
        self.codes = [item.get("code") for item in envelope.get("errors", []) if item.get("code")]
        super().__init__(", ".join(self.codes) or envelope.get("error", "Radio validation failed"))


class EngineInputError(RadioValidationError):
    """A rejected engine request, not an engine availability failure."""

    def __init__(self, envelope: dict, status_code: int = 400):
        super().__init__(envelope)
        self.status_code = status_code
        self.detail = envelope.get("detail") or envelope.get("error", "Invalid engine input")
        self.args = (self.detail,)


class RadioRuntimeError(RuntimeError):
    """Structured runtime failure returned by the radio engine."""

    def __init__(self, envelope: dict):
        self.envelope = envelope
        self.codes = [item.get("code") for item in envelope.get("errors", []) if item.get("code")]
        super().__init__(", ".join(self.codes) or envelope.get("error", "Radio runtime failure"))


def _raise_structured_radio_error(response) -> None:
    try:
        body = response.json()
    except ValueError:
        return
    if not isinstance(body, dict):
        return
    if getattr(response, "status_code", None) in (400, 422) and body.get("error") in {
        "invalid_numeric_input",
        "invalid_custom_antenna",
        "invalid_rf_config",
    }:
        raise EngineInputError(body, response.status_code)
    if body.get("error") == "invalid_clutter_config":
        raise ClutterConfigError(body.get("detail") or "Invalid clutter configuration")
    if body.get("error") == "request_validation_failed":
        raise RadioValidationError(body)
    if body.get("error") == "earth_fixed_runtime_failed":
        raise RadioRuntimeError(body)
    # The constellation routes now emit the standard request_validation_failed
    # envelope for client_sat_id_invalid (handled above), so no client-side bridge
    # of a flat {error,codes,field} body is needed any more.
# ---------------------------------------------------------------------------
# Engine failure visibility
#
# Every engine call in this module falls back to in-process computation when the
# HTTP call fails. That is deliberate and worth keeping -- the application stays
# usable when an engine is down. What was wrong was the reporting: each site
# logged one logger.warning line and returned None, so a completely broken
# engine looked identical to a healthy one from outside.
#
# On 10 August 2026 that cost a day of diagnosis. Coverage returned 502 and
# point analysis did not, so the engines looked implicated. They were not -- the
# real cause was response-header size -- but nothing anywhere could confirm the
# engines were fine, because a failing engine produces no visible signal.
#
# Three things change here. Failures are classified, so a token mismatch reads
# differently from an engine that is simply down. Configuration faults log at
# ERROR with the remediation in the message, because they never fix themselves.
# And the last failure per engine is retained and published on /health, so the
# question "are the engines actually being used?" has an answer that does not
# involve grepping stderr.
# ---------------------------------------------------------------------------

# Kept deliberately small: last failure per engine plus a count. This is a
# breadcrumb for whoever is debugging, not a metrics system.
_ENGINE_FAILURES: dict[str, dict] = {}
_ENGINE_FAILURES_LOCK = threading.Lock()

FAILURE_AUTH = "auth"
FAILURE_UNREACHABLE = "unreachable"
FAILURE_TIMEOUT = "timeout"
FAILURE_HTTP = "http"
FAILURE_OTHER = "other"

# Configuration faults. These do not heal on their own and every subsequent
# call fails the same way, so they are logged at ERROR however often they recur.
_CONFIG_FAULTS = (FAILURE_AUTH, FAILURE_UNREACHABLE)

_REMEDIATION = {
    FAILURE_AUTH: (
        "ENGINE_SECRET_TOKEN does not match the engine's. Compare "
        "'nssm get netsim-astra AppEnvironmentExtra' with the engine service; "
        "the values must be byte-identical. Every engine call will fail until "
        "they agree."
    ),
    FAILURE_UNREACHABLE: (
        "The engine is not accepting connections. Check the service is running "
        "and answering /health on its loopback port."
    ),
    FAILURE_TIMEOUT: (
        "The engine accepted the request but did not answer within "
        "ENGINE_HTTP_TIMEOUT. It may be overloaded, or the job may be larger "
        "than the timeout allows."
    ),
}


def _classify_failure(exc: BaseException) -> str:
    """Map an exception to a cause an operator can act on."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status in (401, 403):
        return FAILURE_AUTH
    if isinstance(exc, requests.exceptions.ConnectionError):
        return FAILURE_UNREACHABLE
    if isinstance(exc, requests.exceptions.Timeout):
        return FAILURE_TIMEOUT
    if status is not None:
        return FAILURE_HTTP
    return FAILURE_OTHER


def record_engine_failure(engine: str, operation: str, exc: BaseException) -> str:
    """Log an engine failure at a level matching its cause, and remember it.

    Returns the classification, so callers can vary their own behaviour.
    """
    kind = _classify_failure(exc)
    status = getattr(getattr(exc, "response", None), "status_code", None)

    with _ENGINE_FAILURES_LOCK:
        prior = _ENGINE_FAILURES.get(engine, {})
        _ENGINE_FAILURES[engine] = {
            "kind": kind,
            "operation": operation,
            "error": f"{type(exc).__name__}: {exc}"[:300],
            "status_code": status,
            "at": time.time(),
            "consecutive": int(prior.get("consecutive", 0)) + 1 if prior.get("kind") == kind else 1,
        }

    remedy = _REMEDIATION.get(kind, "")
    detail = f" (HTTP {status})" if status is not None else ""
    message = (
        "Engine call failed: %s on the %s engine%s -- %s. "
        "Falling back to in-process computation, which is slower and hides "
        "this from the user.%s"
    )
    args = (operation, engine, detail, exc, f" {remedy}" if remedy else "")

    if kind in _CONFIG_FAULTS:
        logger.error(message, *args)
    elif kind == FAILURE_OTHER:
        # Unexpected shape -- the traceback is the only useful thing here.
        logger.error(message, *args, exc_info=exc)
    else:
        logger.warning(message, *args)
    return kind


def record_engine_success(engine: str) -> None:
    """Clear a remembered failure once the engine answers again."""
    with _ENGINE_FAILURES_LOCK:
        _ENGINE_FAILURES.pop(engine, None)


def engine_failures() -> dict:
    """Snapshot of the last failure per engine, for /health."""
    with _ENGINE_FAILURES_LOCK:
        return {k: dict(v) for k, v in _ENGINE_FAILURES.items()}


# ---------------------------------------------------------------------------
# Unified engine status — covers both connection retries and long poll waits.
#
#   type "retry"  : engine unreachable, waiting between reconnect attempts
#   type "waiting": engine running, job taking longer than ENGINE_POLL_MAX_WAIT
#
# Both the cancel event and status dict are thread-local: each Flask request
# thread owns its own state, so one user clicking Stop cannot cancel another
# user's in-flight job.
# ---------------------------------------------------------------------------

_DEFAULT_STATUS: dict = {
    "active": False,
    "type": None,
    "attempt": 0,
    "max": ENGINE_HTTP_MAX_RETRIES,
    "wait_remaining": 0,
    "elapsed": 0,
}


def _job_cancel(cancel_event: threading.Event | None = None) -> threading.Event:
    if cancel_event is not None:
        return cancel_event
    if not hasattr(_thread_local, "cancel_event"):
        _thread_local.cancel_event = threading.Event()
    return _thread_local.cancel_event


def bind_engine_cancel_event(cancel_event: threading.Event) -> None:
    """Bind the current request thread to its owning user's cancel event."""
    _thread_local.cancel_event = cancel_event


def _engine_status() -> dict:
    if not hasattr(_thread_local, "engine_status"):
        _thread_local.engine_status = dict(_DEFAULT_STATUS)
    return _thread_local.engine_status


def cancel_http_retries(cancel_event: threading.Event | None = None) -> None:
    """Cancel in-progress retry wait or long poll — falls back to in-process."""
    _job_cancel(cancel_event).set()


def reset_http_retries(cancel_event: threading.Event | None = None) -> None:
    """Clear cancel flag and reset status. Called before each new request."""
    _job_cancel(cancel_event).clear()
    _engine_status().update(
        {
            "active": False,
            "type": None,
            "attempt": 0,
            "wait_remaining": 0,
            "elapsed": 0,
        }
    )


def get_retry_status() -> dict:
    """Return a snapshot of current engine status for the UI progress endpoint."""
    return dict(_engine_status())


def _interruptible_sleep(seconds: float, cancel_event: threading.Event | None = None) -> bool:
    """Sleep for `seconds`, waking every 1s to check the cancel event.
    Returns True if cancelled, False if completed normally."""
    cancel = _job_cancel(cancel_event)
    status = _engine_status()
    remaining = int(seconds)
    while remaining > 0:
        if cancel.is_set():
            return True
        status["wait_remaining"] = remaining
        time.sleep(1)
        remaining -= 1
    status["wait_remaining"] = 0
    return cancel.is_set()


def _post_with_retry(
    fn: Callable,
    *args,
    cancel_event: threading.Event | None = None,
    **kwargs,
) -> dict:
    """Call fn(*args, **kwargs), retrying on ConnectionError/Timeout.

    Handles the case where the engine process is not yet running.
    Retries up to ENGINE_HTTP_MAX_RETRIES times with ENGINE_HTTP_RETRY_INTERVAL
    seconds between attempts.
    """
    reset_http_retries(cancel_event)
    if cancel_event is not None:
        kwargs["cancel_event"] = cancel_event
    status = _engine_status()
    last_exc: Exception | None = None

    for attempt in range(ENGINE_HTTP_MAX_RETRIES + 1):
        try:
            return fn(*args, **kwargs)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
            last_exc = exc
            if attempt >= ENGINE_HTTP_MAX_RETRIES:
                break
            status.update(
                {
                    "active": True,
                    "type": "retry",
                    "attempt": attempt + 1,
                    "max": ENGINE_HTTP_MAX_RETRIES,
                    "wait_remaining": int(ENGINE_HTTP_RETRY_INTERVAL),
                }
            )
            # Recorded, not just logged. A retry means the engine is not
            # answering right now, which is exactly what /health should show
            # while it is happening. It self-corrects: a later success calls
            # record_engine_success and clears the entry, and if the retries
            # are exhausted the caller records the final failure too.
            record_engine_failure(
                _engine_name(args[0]) if args else "engine",
                "{} retry {}/{} in {}s".format(
                    args[1] if len(args) > 1 else "call",
                    attempt + 1,
                    ENGINE_HTTP_MAX_RETRIES,
                    int(ENGINE_HTTP_RETRY_INTERVAL),
                ),
                exc,
            )
            if _interruptible_sleep(ENGINE_HTTP_RETRY_INTERVAL, cancel_event):
                status["active"] = False
                raise RuntimeError("HTTP retries cancelled by user") from exc

    status["active"] = False
    raise last_exc


LIVE_CATEGORY_GROUPS: list[dict] = [
    {
        "label": "LEO Broadband",
        "options": [
            {"id": 52, "name": "Starlink"},
            {"id": 53, "name": "OneWeb"},
            {"id": 15, "name": "Iridium"},
        ],
    },
    {
        "label": "GNSS",
        "options": [
            {"id": 20, "name": "GPS"},
            {"id": 21, "name": "GLONASS"},
            {"id": 22, "name": "Galileo"},
        ],
    },
    {
        "label": "GEO Comsat",
        "options": [
            {"id": 100, "name": "GEO (All Active)"},
            {"id": 101, "name": "Intelsat"},
            {"id": 102, "name": "SES"},
            {"id": 103, "name": "Eutelsat"},
            {"id": 104, "name": "Telesat"},
        ],
    },
    {
        "label": "Other",
        "options": [
            {"id": 3, "name": "Weather"},
            {"id": 18, "name": "Amateur"},
        ],
    },
]

if USE_ENGINE_HTTP:
    if not _radio_url_from_env:
        print(f"[engine_client] WARNING: RADIO_ENGINE_URL not set — falling back to {RADIO_ENGINE_URL}")
    if not _const_url_from_env:
        print(f"[engine_client] WARNING: CONSTELLATION_ENGINE_URL not set — falling back to {CONSTELLATION_ENGINE_URL}")


# ---------------------------------------------------------------------------
# Persistent HTTP sessions — one per (thread, base_url) pair.
# Thread-local storage avoids sharing cookie jars across threads while still
# reusing TCP connections within the same thread's POST→poll→GET sequence.
# ---------------------------------------------------------------------------

_thread_local = threading.local()


def _session(base_url: str) -> requests.Session:
    if not hasattr(_thread_local, "sessions"):
        _thread_local.sessions = {}
    if base_url not in _thread_local.sessions:
        s = requests.Session()
        adapter = requests.adapters.HTTPAdapter(pool_connections=1, pool_maxsize=4)
        s.mount("http://", adapter)
        s.mount("https://", adapter)
        _thread_local.sessions[base_url] = s
    return _thread_local.sessions[base_url]


def _engine_headers() -> dict[str, str]:
    """Forward the authenticated UI user to internal engine services."""
    headers: dict[str, str] = {}
    try:
        from flask import has_request_context, session

        if has_request_context():
            user_sub = session.get("user", {}).get("sub")
            if user_sub:
                headers["X-User-Sub"] = str(user_sub)
    except Exception:
        pass
    if ENGINE_SECRET_TOKEN:
        headers["X-Engine-Token"] = ENGINE_SECRET_TOKEN
    return headers


def _assert_job_owned(job_id: str, owned_job_ids: set[str] | None) -> None:
    """Ensure a radio-engine job belongs to the current user's state."""
    if owned_job_ids is not None and job_id not in owned_job_ids:
        raise PermissionError(f"Engine job {job_id} is not owned by this user")


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------


def _engine_name(base_url: str) -> str:
    """Short label for the engine at base_url, for failure reporting."""
    return "radio" if base_url == RADIO_ENGINE_URL else "constellation"


def _post_sync(base_url: str, path: str, payload: dict, timeout: float = ENGINE_HTTP_TIMEOUT) -> dict:
    """POST JSON payload, return parsed response dict. Raises on error."""
    url = f"{base_url}{path}"
    r = _session(base_url).post(url, json=payload, timeout=timeout, headers=_engine_headers())
    if not r.ok:
        _raise_structured_radio_error(r)
    r.raise_for_status()
    # A remembered failure has to be cleared by a success, or /health keeps
    # reporting a fault that has already been fixed.
    record_engine_success(_engine_name(base_url))
    return r.json()


def _post_async(
    base_url: str,
    path: str,
    payload: dict,
    progress_cb: Callable[[int, str | None], None] | None = None,
    timeout: float = ENGINE_HTTP_TIMEOUT,
    poll_interval: float = ENGINE_POLL_INTERVAL,
    max_wait: float = ENGINE_POLL_MAX_WAIT,
    cancel_event: threading.Event | None = None,
    owned_job_ids: set[str] | None = None,
) -> dict:
    """POST to an async job endpoint, then poll until COMPLETED or user cancels.

    Polls indefinitely — no hard deadline. After max_wait seconds the UI
    panel changes to "still computing" so the user can choose to stop waiting.
    Polling stops when: job completes, job fails, or _job_cancel is set.
    """
    url = f"{base_url}{path}"
    sess = _session(base_url)
    r = sess.post(url, json=payload, timeout=timeout, headers=_engine_headers())
    if not r.ok:
        _raise_structured_radio_error(r)
    r.raise_for_status()
    job = r.json()
    job_id = job.get("id") or job.get("job_id")
    if not job_id:
        return job

    if owned_job_ids is not None:
        owned_job_ids.add(job_id)
        if len(owned_job_ids) > OWNED_JOB_IDS_MAX:
            owned_job_ids.discard(job_id)
            while len(owned_job_ids) >= OWNED_JOB_IDS_MAX:
                owned_job_ids.pop()
            owned_job_ids.add(job_id)

    start = time.monotonic()
    warned = False
    cancel = _job_cancel(cancel_event)
    eng_status = _engine_status()

    while not cancel.is_set():
        time.sleep(poll_interval)
        elapsed = int(time.monotonic() - start)

        _assert_job_owned(job_id, owned_job_ids)
        sr = sess.get(
            f"{base_url}/jobs/{job_id}/status",
            timeout=timeout,
            headers=_engine_headers(),
        )
        sr.raise_for_status()
        job_status = sr.json()

        if progress_cb:
            pct = job_status.get("progress_percent", 0)
            stage = job_status.get("stage")
            try:
                progress_cb(int(pct), stage)
            except Exception:
                pass

        if job_status.get("result_ready") or job_status.get("status") == "COMPLETED":
            eng_status["active"] = False
            _assert_job_owned(job_id, owned_job_ids)
            rr = sess.get(
                f"{base_url}/jobs/{job_id}/result",
                timeout=timeout,
                headers=_engine_headers(),
            )
            rr.raise_for_status()
            return rr.json()

        if job_status.get("status") == "FAILED":
            eng_status["active"] = False
            if job_status.get("error_envelope"):
                _raise_structured_radio_error(
                    type("Response", (), {"json": lambda self, body=job_status["error_envelope"]: body})()
                )
            _assert_job_owned(job_id, owned_job_ids)
            rr = sess.get(f"{base_url}/jobs/{job_id}/result", timeout=timeout, headers=_engine_headers())
            if not rr.ok:
                _raise_structured_radio_error(rr)
            # A typed server error was preserved above (error_envelope or a
            # recognized /result body). For an UNtyped FAILED job, raise a
            # generic job-failure code — NOT coverage_propagation_failed, which
            # is owned by the UI propagation-completeness adapter. This helper is
            # shared by coverage, rf-log, footprint, and constellation ops, so
            # mislabeling would send retry/fallback logic down the wrong branch.
            raise RadioRuntimeError(
                {
                    "error": "earth_fixed_runtime_failed",
                    "errors": [{"code": "engine_job_failed", "field": None, "message": f"Engine job {job_id} failed."}],
                }
            )

        # After max_wait seconds show the "still computing" panel
        if not warned and elapsed >= max_wait:
            warned = True
            logger.warning("Engine job %s still running after %ds — waiting for user to stop", job_id, elapsed)

        if warned:
            eng_status.update(
                {
                    "active": True,
                    "type": "waiting",
                    "elapsed": elapsed,
                }
            )

    eng_status["active"] = False
    raise RuntimeError(f"Engine job {job_id} cancelled by user after {int(time.monotonic() - start)}s")


def _health_check(base_url: str, timeout: float = 3.0) -> bool:
    """Return True if the engine's /health endpoint responds OK."""
    try:
        r = _session(base_url).get(f"{base_url}/health", timeout=timeout)
        ok = r.ok and r.json().get("status") == "ok"
    except Exception as exc:
        record_engine_failure(_engine_name(base_url), "health", exc)
        return False
    if ok:
        record_engine_success(_engine_name(base_url))
    return ok


def fetch_live_categories() -> dict:
    """
    Fetch the grouped live category registry from the constellation engine.

    This is used for UI initialization only; live run execution continues to
    send the selected category ID directly to the existing TLE fetch path.
    """
    try:
        r = _session(CONSTELLATION_ENGINE_URL).get(
            f"{CONSTELLATION_ENGINE_URL}/api/categories", timeout=ENGINE_HTTP_TIMEOUT
        )
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        logger.warning(
            "constellation category registry unavailable (%s); using built-in UI registry",
            exc,
        )
        return {"groups": LIVE_CATEGORY_GROUPS}


def _engine_json_response(method: str, path: str, *, payload: dict | None = None) -> dict:
    url = f"{CONSTELLATION_ENGINE_URL}{path}"
    sess = _session(CONSTELLATION_ENGINE_URL)
    if method.upper() == "GET":
        response = sess.get(url, timeout=ENGINE_HTTP_TIMEOUT, headers=_engine_headers())
    else:
        response = sess.post(url, json=payload or {}, timeout=ENGINE_HTTP_TIMEOUT, headers=_engine_headers())
    try:
        data = response.json()
    except Exception:
        data = {"error": response.text[:500]}
    if not response.ok:
        message = data.get("error", {}).get("message") if isinstance(data.get("error"), dict) else data.get("error")
        raise RuntimeError(message or f"Constellation engine HTTP {response.status_code}")
    return data


def live_tles_validate(tle_text: str, source: str = "tle_list", metadata: dict | None = None) -> dict:
    return _engine_json_response(
        "POST",
        "/api/live-tles/validate",
        payload={"tle_text": tle_text, "source": source, "metadata": metadata or {}},
    )


def live_tles_resolve(tokens: list[str]) -> dict:
    return _engine_json_response("POST", "/api/live-tles/resolve", payload={"tokens": tokens})


def live_tles_confirm(resolution_id: str, choices: list[dict]) -> dict:
    return _engine_json_response(
        "POST",
        "/api/live-tles/confirm",
        payload={"resolution_id": resolution_id, "choices": choices},
    )


def live_tles_restore_from_saved(saved_tles: dict, live_source: str) -> dict:
    return _engine_json_response(
        "POST",
        "/api/live-tles/restore-from-saved",
        payload={"saved_tles": saved_tles, "live_source": live_source},
    )


def live_tles_payload(payload_id: str) -> dict:
    return _engine_json_response("GET", f"/api/live-tles/payload/{payload_id}")


# ---------------------------------------------------------------------------
# Public health checks
# ---------------------------------------------------------------------------


def is_radio_available() -> bool:
    """Return True if the radio engine is reachable."""
    return _health_check(RADIO_ENGINE_URL)


def is_constellation_available() -> bool:
    """Return True if the constellation engine is reachable."""
    return _health_check(CONSTELLATION_ENGINE_URL)


# ---------------------------------------------------------------------------
# RF payload builder (matches what satellite_planner.py assembles)
# ---------------------------------------------------------------------------


def _custom_antenna_is_valid(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    validation = payload.get("validation")
    return isinstance(validation, dict) and validation.get("is_valid") is True


def _rf_to_payload(rf_params: dict) -> dict:
    """
    Convert an internal rf_params dict (from parse_rf_params) into a flat
    payload dict that the radio engine endpoints accept.
    """
    rf_params, _ = convert_rf_block(rf_params)
    antenna_model = str(rf_params.get("antenna_model", "gaussian")).strip().lower()
    custom_antenna = rf_params.get("custom_antenna")
    if antenna_model == "custom" and not _custom_antenna_is_valid(custom_antenna):
        raise ValueError(
            "Custom antenna model requires a valid custom_antenna payload; "
            "upload or select a valid custom pattern before running."
        )

    payload = {
        "eirp_dbw": rf_params.get("eirp_dbw", 70.0),
        "rx_gain_dbi": rf_params.get("rx_gain_dbi", 0.0),
        "frequency_ghz": rf_params.get("freq_hz", 12e9) / 1e9,
        "antenna_model": antenna_model,
        "beamwidth_deg": rf_params.get("beamwidth_deg", 4.5),
        "max_gain_dbi": rf_params.get("max_gain_dbi", 30.0),
        "ln_db": rf_params.get("ln_db", -20.0),
        "ellipticity_ratio": rf_params.get("ellipticity_ratio", 1.0),
        "aperture_radius_m": rf_params.get("aperture_radius_m"),
        "aperture_radius_wl": rf_params.get("aperture_radius_wl", 10.0),
        "num_elements_x": rf_params.get("num_elements_x", 8),
        "num_elements_y": rf_params.get("num_elements_y", 8),
        "spacing_wl": rf_params.get("spacing_wl", 0.5),
        "element_exponent": rf_params.get("element_exponent", 1.3),
        "additional_losses_db": rf_params.get("additional_losses_db", 0.0),
        "polarization_loss_db": rf_params.get("polarization_loss_db", 0.0),
        "system_noise_temp_k": rf_params.get("system_noise_temp_k", 290.0),
        "bandwidth_hz": rf_params.get("bandwidth_hz"),
        **normalize_clutter_rf(rf_params),
        "digital_link": rf_params.get("digital_link", False),
        "mcs_selection": rf_params.get("mcs_selection", "fixed"),
        "modulation": rf_params.get("modulation", "QPSK"),
        "code_rate": rf_params.get("code_rate", 1.0),
        "shannon_attenuation_factor": rf_params.get("shannon_attenuation_factor", 0.6),
        "overhead_percent": rf_params.get("overhead_percent", 0.0),
        "compute_pfd": rf_params.get("compute_pfd", True),
        "pfd_limit_band": rf_params.get("pfd_limit_band"),
        "pfd_ref_bw_hz": rf_params.get("pfd_ref_bw_hz", 1.0e6),
        "pfd_l0_dbw_m2": rf_params.get("pfd_l0_dbw_m2"),
        "pfd_l25_dbw_m2": rf_params.get("pfd_l25_dbw_m2"),
        "atmospheric_mode": rf_params.get("atmospheric_mode", "disable"),
        "availability_percent": rf_params.get("availability_percent", 99.0),
        "pointing_mode": rf_params.get("pointing_mode", "nadir"),
        "assignment_rule": rf_params.get("assignment_rule", "highest_elevation"),
        "max_steer_deg": rf_params.get("max_steer_deg", 60.0),
        "targets": rf_params.get("targets", []),
    }
    min_el_value = next(
        (value for value in (rf_params.get("min_elevation_deg"), rf_params.get("min_el_deg")) if value is not None),
        None,
    )
    if min_el_value is not None:
        payload["min_elevation_deg"] = min_el_value
        payload["min_el_deg"] = min_el_value
    if antenna_model == "custom":
        payload["custom_antenna"] = custom_antenna
    return payload


# ---------------------------------------------------------------------------
# Radio engine — footprint
# ---------------------------------------------------------------------------


def radio_footprint(
    satellites: list[dict],
    rf_params: dict,
    rx_power_threshold_dbm: float,
    timestamp_iso: str,
    beams: list[dict] | None = None,
    progress_cb: Callable | None = None,
    cancel_event: threading.Event | None = None,
    owned_job_ids: set[str] | None = None,
) -> dict:
    """
    Call POST /jobs/footprint on the radio engine.

    Standard mode (beams=None): one footprint polygon per satellite.
    Multibeam mode (beams=[...]): one footprint polygon per beam, steered
    from the first satellite.

    Always returns a dict:
      Success: {"footprints": [...], ...}
      Failure: {"error": "<reason>", "detail": "<extra info>"}
    """
    if not USE_ENGINE_HTTP:
        return {
            "error": "Radio engine HTTP routing is disabled",
            "detail": "Set USE_ENGINE_HTTP=1 to enable radio engine calls.",
        }
    if not is_radio_available():
        return {
            "error": "Radio engine is not online",
            "detail": f"Could not reach {RADIO_ENGINE_URL}/health — start the radio engine and retry.",
        }
    try:
        payload = {
            "satellites": [
                {
                    "id": s.get("id", str(i)),
                    "name": s.get("name", f"Sat-{i}"),
                    "lat": float(s.get("lat", 0.0)),
                    "lon": float(s.get("lon", 0.0)),
                    "alt_km": float(s.get("alt_km", 550.0)),
                    "vel_x": float(s.get("vel_x", 0.0)),
                    "vel_y": float(s.get("vel_y", 0.0)),
                    "vel_z": float(s.get("vel_z", 0.0)),
                }
                for i, s in enumerate(satellites)
            ],
            "rx_power_threshold_dbm": float(rx_power_threshold_dbm),
            "timestamp_iso": timestamp_iso,
            "rf": _rf_to_payload(rf_params),
        }
        if beams is not None:
            payload["beams"] = beams
        return _post_async(
            RADIO_ENGINE_URL,
            "/jobs/footprint",
            payload,
            progress_cb=_make_progress_adapter(progress_cb),
            cancel_event=cancel_event,
            owned_job_ids=owned_job_ids,
        )
    # Typed request errors reach the caller with every code. A runtime engine
    # failure (RadioRuntimeError) keeps main's behaviour below: it is recorded
    # for the health indicator and the wrapper returns its usual failure
    # result, so callers keep their fallback.
    except (RadioValidationError, ClutterConfigError, RfConfigError):
        raise
    except Exception as exc:
        record_engine_failure("radio", "footprint", exc)
        return {
            "error": "Radio engine request failed",
            "detail": str(exc),
        }


# ---------------------------------------------------------------------------
# Radio engine — multibeam CINR
# ---------------------------------------------------------------------------


def radio_multibeam_cinr(
    sat_lat: float,
    sat_lon: float,
    sat_alt_km: float,
    beams: list[dict],
    rf_params: dict,
    freq_reuse_factor: int = 3,
    bandwidth_mhz: float = 500.0,
    noise_temp_k: float = 290.0,
    system_noise_temp_k: float | None = None,
    bandwidth_hz: float | None = None,
    center_lat: float = 0.0,
    center_lon: float = 0.0,
    span_km: float | None = None,
    step_km: float = 25.0,
    bbox: tuple | None = None,
    min_el_deg: float = 10.0,
    additional_losses_db: float = 0.0,
    polarization_loss_db: float = 0.0,
    progress_callback: Callable | None = None,
    cancel_event: threading.Event | None = None,
    owned_job_ids: set[str] | None = None,
    **kwargs,
) -> tuple[list[dict], dict] | None:
    """
    Call POST /jobs/multibeam-cinr on the radio engine.

    Returns (grid_points, bounds) same as compute_multibeam_cinr_grid,
    or None on any error.

    Clutter travels as versioned rf_params fields, which the engine evaluates itself.
    """
    if not USE_ENGINE_HTTP:
        return None
    try:
        rf = _rf_to_payload(rf_params)
        rf["eirp_dbw"] = float(kwargs.get("eirp_dbw", rf["eirp_dbw"]))
        rf["rx_gain_dbi"] = float(kwargs.get("rx_gain_dbi", rf["rx_gain_dbi"]))
        rf["frequency_ghz"] = float(kwargs.get("freq_hz", rf["frequency_ghz"] * 1e9)) / 1e9
        rf["antenna_model"] = str(kwargs.get("antenna_model", rf["antenna_model"]))
        if "custom_antenna" in kwargs:
            rf["custom_antenna"] = kwargs.get("custom_antenna")
        rf["beamwidth_deg"] = float(kwargs.get("beamwidth_deg", rf["beamwidth_deg"]))
        if system_noise_temp_k is None:
            system_noise_temp_k = kwargs.get("system_noise_temp_k", rf_params.get("system_noise_temp_k", noise_temp_k))
        if bandwidth_hz is None:
            bandwidth_hz = kwargs.get("bandwidth_hz", rf.get("bandwidth_hz"))
        rf["system_noise_temp_k"] = float(system_noise_temp_k)
        rf["bandwidth_hz"] = float(bandwidth_hz) if bandwidth_hz is not None else None

        payload = {
            "sat_lat": float(sat_lat),
            "sat_lon": float(sat_lon),
            "sat_alt_km": float(sat_alt_km),
            "beams": beams,
            "freq_reuse_factor": int(freq_reuse_factor),
            "bandwidth_mhz": float(bandwidth_mhz),
            "system_noise_temp_k": float(system_noise_temp_k),
            "bandwidth_hz": float(bandwidth_hz) if bandwidth_hz is not None else None,
            "center_lat": float(center_lat),
            "center_lon": float(center_lon),
            "span_km": float(span_km) if span_km is not None else None,
            "step_km": float(step_km),
            "min_el_deg": float(min_el_deg),
            "rf": rf,
        }
        if bbox is not None:
            payload["bbox"] = list(bbox)

        result = _post_async(
            RADIO_ENGINE_URL,
            "/jobs/multibeam-cinr",
            payload,
            progress_cb=_make_progress_adapter(progress_callback),
            cancel_event=cancel_event,
            owned_job_ids=owned_job_ids,
        )
        points = result.get("points", [])
        bounds = result.get("bounds", {})
        return GridResult(points, bounds, result.get("clutter"), result.get("clutter_counts"))
    # Typed request errors reach the caller with every code. A runtime engine
    # failure (RadioRuntimeError) keeps main's behaviour below: it is recorded
    # for the health indicator and the wrapper returns its usual failure
    # result, so callers keep their fallback.
    except (RadioValidationError, ClutterConfigError, RfConfigError):
        raise
    except Exception as exc:
        record_engine_failure("radio", "multibeam-cinr", exc)
        return None


# ---------------------------------------------------------------------------
# Radio engine — point analysis (sync)
# ---------------------------------------------------------------------------


def radio_point_analysis(payload: dict) -> dict | None:
    """
    Call POST /jobs/point-analysis on the radio engine.
    Returns result dict or None on error.
    """
    if not USE_ENGINE_HTTP:
        return None
    try:
        return _post_sync(RADIO_ENGINE_URL, "/jobs/point-analysis", payload)
    except (RadioValidationError, RadioRuntimeError, ClutterConfigError):
        raise
    except Exception as exc:
        record_engine_failure("radio", "point-analysis", exc)
        return None


# ---------------------------------------------------------------------------
# Radio engine — coverage grid (async)
# ---------------------------------------------------------------------------


def radio_coverage(
    satellites: list[dict],
    rf_params: dict,
    center_lat: float = 0.0,
    center_lon: float = 0.0,
    span_km: float = 500.0,
    step_km: float = 50.0,
    progress_cb: Callable | None = None,
    bbox: tuple | None = None,
    min_el_deg: float = 10.0,
    atmospheric_mode: str = "disable",
    availability_percent: float = 99.0,
    aperture_radius_wl: float = 10.0,
    cancel_event: threading.Event | None = None,
    owned_job_ids: set[str] | None = None,
    coverage_time: str | None = None,
    coverage_result_id: str | None = None,
    configured_satellite_manifest: list[dict] | None = None,
    return_envelope: bool = False,
    **kwargs,
) -> tuple[list[dict], dict] | dict | None:
    """
    Call POST /jobs/coverage on the radio engine.
    Returns (points, bounds) or None on error.
    """
    if not USE_ENGINE_HTTP:
        return None
    try:
        request_rf = dict(rf_params or {})
        if "min_elevation_deg" not in request_rf and "min_el_deg" not in request_rf:
            request_rf["min_elevation_deg"] = min_el_deg
        request_rf.setdefault("atmospheric_mode", atmospheric_mode)
        request_rf.setdefault("availability_percent", availability_percent)
        request_rf.setdefault("aperture_radius_wl", aperture_radius_wl)
        payload = {
            "center_lat": float(center_lat),
            "center_lon": float(center_lon),
            "span_km": float(span_km),
            "step_km": float(step_km),
            "satellites": satellites,
            "rf": _rf_to_payload(request_rf),
        }
        if bbox is not None:
            payload["bbox"] = list(bbox)
        if coverage_time is not None:
            payload["coverage_time"] = coverage_time
        if configured_satellite_manifest is not None:
            payload["configured_satellite_manifest"] = configured_satellite_manifest
        if (
            coverage_result_id is not None
            and isinstance(configured_satellite_manifest, list)
            and configured_satellite_manifest
        ):
            payload["coverage_result_id"] = coverage_result_id
        result = _post_with_retry(
            _post_async,
            RADIO_ENGINE_URL,
            "/jobs/coverage",
            payload,
            progress_cb=_make_progress_adapter(progress_cb),
            cancel_event=cancel_event,
            owned_job_ids=owned_job_ids,
        )
        if return_envelope:
            return result
        points = result.get("points", [])
        bounds = result.get("bounds", {})
        return GridResult(points, bounds, result.get("clutter"), result.get("clutter_counts"))
    except (RadioValidationError, RadioRuntimeError, ClutterConfigError, RfConfigError):
        raise
    except Exception as exc:
        record_engine_failure("radio", "coverage", exc)
        return None


# ---------------------------------------------------------------------------
# Constellation engine — pass analysis (sync)
# ---------------------------------------------------------------------------


def constellation_pass_analysis(payload: dict) -> dict | None:
    """
    Call POST /jobs/pass-analysis on the constellation engine.
    Returns result dict or None on error.
    """
    if not USE_ENGINE_HTTP:
        return None
    try:
        return _post_sync(CONSTELLATION_ENGINE_URL, "/jobs/pass-analysis", payload)
    except (RadioValidationError, RadioRuntimeError):
        raise
    except Exception as exc:
        record_engine_failure("constellation", "pass-analysis", exc)
        return None


# ---------------------------------------------------------------------------
# Constellation engine — access report (async)
# ---------------------------------------------------------------------------


def constellation_access_report(payload: dict, progress_cb: Callable | None = None) -> dict | None:
    """
    Call POST /jobs/access-report on the constellation engine.
    Returns result dict or None on error.
    """
    if not USE_ENGINE_HTTP:
        return None
    try:
        return _post_async(
            CONSTELLATION_ENGINE_URL,
            "/jobs/access-report",
            payload,
            progress_cb=_make_progress_adapter(progress_cb),
        )
    except RadioRuntimeError:
        raise
    except RadioValidationError:
        raise
    except Exception as exc:
        record_engine_failure("constellation", "access-report", exc)
        return None


# ---------------------------------------------------------------------------
# Constellation engine — coverage windows (async)
# ---------------------------------------------------------------------------


def constellation_coverage_windows(payload: dict, progress_cb: Callable | None = None) -> dict | None:
    """
    Call POST /jobs/coverage-windows on the constellation engine.
    Returns result dict or None on error.
    """
    if not USE_ENGINE_HTTP:
        return None
    try:
        return _post_async(
            CONSTELLATION_ENGINE_URL,
            "/jobs/coverage-windows",
            payload,
            progress_cb=_make_progress_adapter(progress_cb),
        )
    except Exception as exc:
        record_engine_failure("constellation", "coverage-windows", exc)
        return None


# ---------------------------------------------------------------------------
# Constellation engine — live TLE positions (per-timestep, async)
# ---------------------------------------------------------------------------


def constellation_live_positions(
    category_id: int,
    max_sats: int,
    tle_source: str,
    timesteps: list[str],
    progress_cb: Callable | None = None,
) -> dict[str, list[dict]] | None:
    """
    Call POST /jobs/live-positions on the constellation engine.

    Returns {iso_timestamp: [{id, lat, lon, alt_km, vel_x, vel_y, vel_z}]} or None.
    """
    if not USE_ENGINE_HTTP:
        return None
    try:
        payload = {
            "category_id": int(category_id),
            "max_sats": int(max_sats),
            "tle_source": tle_source,
            "timesteps": timesteps,
        }
        result = _post_async(
            CONSTELLATION_ENGINE_URL,
            "/jobs/live-positions",
            payload,
            progress_cb=_make_progress_adapter(progress_cb),
        )
        return result.get("positions", {})
    except Exception as exc:
        record_engine_failure("constellation", "live-positions", exc)
        return None


# ---------------------------------------------------------------------------
# Constellation engine — raw TLE fetch (sync, for real-time live sessions)
# ---------------------------------------------------------------------------


def constellation_fetch_tles(
    category_id: int,
    max_sats: int,
    tle_source: str = "celestrak",
) -> list[dict] | None:
    """
    Call GET /api/tles on the constellation engine.

    Returns [{norad_id, satname, line1, line2}] or None on error.
    """
    if not USE_ENGINE_HTTP:
        return None
    try:
        url = f"{CONSTELLATION_ENGINE_URL}/api/tles"
        params = {"category_id": category_id, "max_sats": max_sats, "tle_source": tle_source}
        r = _session(CONSTELLATION_ENGINE_URL).get(
            url,
            params=params,
            timeout=ENGINE_HTTP_TIMEOUT,
            headers=_engine_headers(),
        )
        if not r.ok:
            detail = ""
            try:
                err = r.json()
                detail = err.get("detail") or err.get("error") or ""
            except Exception:
                detail = r.text[:300]
            r.raise_for_status()
        return r.json()
    except Exception as exc:
        if "detail" in locals() and detail:
            record_engine_failure("constellation", f"fetch-tles ({detail})", exc)
        else:
            record_engine_failure("constellation", "fetch-tles", exc)
        return None


# ---------------------------------------------------------------------------
# Constellation engine — GEO positions (per-timestep propagation)
# ---------------------------------------------------------------------------


def constellation_geo_positions(
    satellites: list[dict],
    epoch_iso: str,
    timesteps: list[str],
    progress_cb: Callable | None = None,
    client_sat_ids: list[str] | None = None,
) -> dict[str, list[dict]] | None:
    """
    Call POST /jobs/geo-positions on the constellation engine.

    Returns {iso_timestamp: [{id, lat, lon, alt_km, vel_x, vel_y, vel_z}]} or None.
    """
    if not USE_ENGINE_HTTP:
        return None
    try:
        payload = {
            "satellites": [
                {**satellite, **({"client_sat_id": client_sat_ids[index]} if client_sat_ids is not None else {})}
                for index, satellite in enumerate(satellites)
            ],
            "epoch_iso": epoch_iso,
            "timesteps": timesteps,
        }
        result = _post_async(
            CONSTELLATION_ENGINE_URL,
            "/jobs/geo-positions",
            payload,
            progress_cb=_make_progress_adapter(progress_cb),
        )
        return result.get("positions", {})
    except requests.exceptions.ConnectionError as exc:
        record_engine_failure("constellation", "geo-positions", exc)
        return None
    except requests.exceptions.Timeout as exc:
        record_engine_failure("constellation", "geo-positions", exc)
        raise RadioRuntimeError(
            {
                "error": "earth_fixed_runtime_failed",
                "errors": [
                    {
                        "code": "coverage_propagation_failed",
                        "field": "satellites",
                        "message": "Constellation propagation timed out.",
                    }
                ],
            }
        ) from exc
    except (RadioValidationError, RadioRuntimeError):
        raise
    except Exception as exc:
        record_engine_failure("constellation", "geo-positions", exc)
        raise RadioRuntimeError(
            {
                "error": "earth_fixed_runtime_failed",
                "errors": [
                    {
                        "code": "coverage_propagation_failed",
                        "field": "satellites",
                        "message": "Constellation propagation failed.",
                    }
                ],
            }
        ) from exc


# ---------------------------------------------------------------------------
# Constellation engine — GEO constellation build (longitude slots)
# ---------------------------------------------------------------------------


def constellation_geo_build(
    satellites: list[dict],
    duration_h: float,
    step_s: float,
    epoch_iso: str,
    progress_cb: Callable | None = None,
) -> dict | None:
    """
    Call POST /jobs/geo-constellation on the constellation engine.

    Returns {period_s, start_iso, sat_payload, plane_meta, ring_series} or None on error.
    """
    if not USE_ENGINE_HTTP:
        return None
    try:
        payload = {
            "satellites": satellites,
            "duration_h": float(duration_h),
            "step_s": float(step_s),
            "epoch_iso": epoch_iso,
        }
        return _post_async(
            CONSTELLATION_ENGINE_URL,
            "/jobs/geo-constellation",
            payload,
            progress_cb=_make_progress_adapter(progress_cb),
        )
    except Exception as exc:
        record_engine_failure("constellation", "geo-build", exc)
        return None


# ---------------------------------------------------------------------------
# Constellation engine — live constellation build (TLE fetch + propagation)
# ---------------------------------------------------------------------------


def constellation_live_build(
    category_id: int,
    max_sats: int,
    duration_h: float,
    step_s: float,
    epoch_iso: str,
    tle_source: str = "celestrak",
    progress_cb: Callable | None = None,
) -> dict | None:
    """
    Call POST /jobs/live-constellation on the constellation engine.

    Returns {period_s, start_iso, sat_payload, plane_meta, ring_series} or None on error.
    """
    if not USE_ENGINE_HTTP:
        return None
    try:
        payload = {
            "category_id": int(category_id),
            "max_sats": int(max_sats),
            "duration_h": float(duration_h),
            "step_s": float(step_s),
            "epoch_iso": epoch_iso,
            "tle_source": tle_source,
        }
        return _post_async(
            CONSTELLATION_ENGINE_URL,
            "/jobs/live-constellation",
            payload,
            progress_cb=_make_progress_adapter(progress_cb),
        )
    except Exception as exc:
        record_engine_failure("constellation", "live-build", exc)
        return None


# ---------------------------------------------------------------------------
# Constellation engine — constellation build (Walker setup, async)
# ---------------------------------------------------------------------------


def constellation_build(
    planes: int,
    sats_per_plane: int,
    alt_km: float,
    inc_deg: float,
    raan_spacing_deg: float,
    phase_spacing_deg: float,
    duration_h: float,
    step_s: float,
    epoch_iso: str,
    pattern: str = "delta",
    progress_cb: Callable | None = None,
) -> dict | None:
    """
    Call POST /jobs/constellation-build on the constellation engine.

    Returns {period_s, start_iso, sat_payload, plane_meta, ring_series} or None on error.
    """
    if not USE_ENGINE_HTTP:
        return None
    try:
        payload = {
            "planes": int(planes),
            "sats_per_plane": int(sats_per_plane),
            "alt_km": float(alt_km),
            "inc_deg": float(inc_deg),
            "raan_spacing_deg": float(raan_spacing_deg),
            "phase_spacing_deg": float(phase_spacing_deg),
            "duration_h": float(duration_h),
            "step_s": float(step_s),
            "epoch_iso": epoch_iso,
            "pattern": pattern,
        }
        return _post_async(
            CONSTELLATION_ENGINE_URL,
            "/jobs/constellation-build",
            payload,
            progress_cb=_make_progress_adapter(progress_cb),
        )
    except Exception as exc:
        record_engine_failure("constellation", "build", exc)
        return None


# ---------------------------------------------------------------------------
# Constellation engine — coverage positions (Walker propagation, async)
# ---------------------------------------------------------------------------


def constellation_coverage_positions(
    planes: int,
    sats_per_plane: int,
    alt_km: float,
    inc_deg: float,
    raan_spacing_deg: float,
    phase_offset_deg: float,
    pattern: str,
    epoch_iso: str,
    timesteps: list[str],
    progress_cb: Callable | None = None,
    client_sat_ids: list[str] | None = None,
) -> dict[str, list[dict]] | None:
    """
    Call POST /jobs/coverage-positions on the constellation engine.

    Propagates a Walker constellation for each ISO timestamp in *timesteps*.
    Returns {iso_timestamp: [{id, lat, lon, alt_km, vel_x, vel_y, vel_z}]}
    or None on error.
    """
    if not USE_ENGINE_HTTP:
        return None
    try:
        payload = {
            "planes": int(planes),
            "sats_per_plane": int(sats_per_plane),
            "alt_km": float(alt_km),
            "inc_deg": float(inc_deg),
            "raan_spacing_deg": float(raan_spacing_deg),
            "phase_offset_deg": float(phase_offset_deg),
            "pattern": pattern,
            "epoch_iso": epoch_iso,
            "timesteps": timesteps,
        }
        if client_sat_ids is not None:
            payload["client_sat_ids"] = list(client_sat_ids)
        result = _post_async(
            CONSTELLATION_ENGINE_URL,
            "/jobs/coverage-positions",
            payload,
            progress_cb=_make_progress_adapter(progress_cb),
        )
        return result.get("positions", {})
    except requests.exceptions.ConnectionError as exc:
        record_engine_failure("constellation", "coverage-positions", exc)
        return None
    except requests.exceptions.Timeout as exc:
        record_engine_failure("constellation", "coverage-positions", exc)
        raise RadioRuntimeError(
            {
                "error": "earth_fixed_runtime_failed",
                "errors": [
                    {
                        "code": "coverage_propagation_failed",
                        "field": "satellites",
                        "message": "Constellation propagation timed out.",
                    }
                ],
            }
        ) from exc
    except (RadioValidationError, RadioRuntimeError):
        raise
    except Exception as exc:
        record_engine_failure("constellation", "coverage-positions", exc)
        raise RadioRuntimeError(
            {
                "error": "earth_fixed_runtime_failed",
                "errors": [
                    {
                        "code": "coverage_propagation_failed",
                        "field": "satellites",
                        "message": "Constellation propagation failed.",
                    }
                ],
            }
        ) from exc


# ---------------------------------------------------------------------------
# Radio engine — point analysis bulk (live mode polling)
# ---------------------------------------------------------------------------


def radio_point_analysis_bulk(
    satellites: list[dict],
    ground_lat_deg: float,
    ground_lon_deg: float,
    rf_params: dict,
    handover_context_by_sat_id: dict | None = None,
) -> dict:
    """
    Call POST /utils/point-analysis-bulk on the radio engine (synchronous).

    Computes RF metrics for each currently-visible satellite from the ground point.
    Accepts lat/lon snapshot positions (N2YO format), not ECEF time-series.

    Returns {"columns": [...], "rows": [[...], ...]} on success,
            {"error": "...", "detail": "..."} on failure.
    """
    if not USE_ENGINE_HTTP:
        return {
            "error": "Radio engine HTTP routing is disabled",
            "detail": "Set USE_ENGINE_HTTP=1 to enable radio engine calls.",
        }
    if not is_radio_available():
        return {
            "error": "Radio engine is not online",
            "detail": f"Could not reach {RADIO_ENGINE_URL}/health — start the radio engine and retry.",
        }
    try:
        payload = {
            "satellites": satellites,
            "ground_lat_deg": float(ground_lat_deg),
            "ground_lon_deg": float(ground_lon_deg),
            "rf_params": _rf_to_payload(rf_params),
        }
        # Prior accepted serving context per satellite so the engine evaluates a
        # handover-aware run (stay/switch/idle transitions) rather than a series
        # of independent initial selections.
        if handover_context_by_sat_id:
            payload["handover_context_by_sat_id"] = handover_context_by_sat_id
        return _post_sync(RADIO_ENGINE_URL, "/utils/point-analysis-bulk", payload)
    except (RadioValidationError, RadioRuntimeError, ClutterConfigError, RfConfigError):
        raise
    except Exception as exc:
        record_engine_failure("radio", "point-analysis-bulk", exc)
        return {"error": "Radio engine request failed", "detail": str(exc)}


def radio_atmospheric_attenuation(
    lat_arr,
    lon_arr,
    elevation_arr,
    freq_hz: float,
    availability_percent: float = 99.0,
    antenna_diameter_m: float = 1.0,
) -> dict | None:
    """
    Call POST /utils/atmospheric-attenuation on the radio engine (synchronous).

    Returns dict with keys total_db, rain_db, gas_db, cloud_db, scint_db
    (each a list of floats matching the input arrays), or None on any failure
    (caller should skip atmospheric losses gracefully).
    """
    if not USE_ENGINE_HTTP or not is_radio_available():
        return None
    try:
        payload = {
            "lat_arr": list(lat_arr),
            "lon_arr": list(lon_arr),
            "elevation_arr": list(elevation_arr),
            "freq_hz": float(freq_hz),
            "availability_percent": float(availability_percent),
            "antenna_diameter_m": float(antenna_diameter_m),
        }
        return _post_sync(RADIO_ENGINE_URL, "/utils/atmospheric-attenuation", payload)
    except (RadioValidationError, RadioRuntimeError, ClutterConfigError):
        raise
    except Exception as exc:
        record_engine_failure("radio", "atmospheric-attenuation", exc)
        return None


def radio_antenna_pattern(rf_params: dict) -> dict:
    """
    Call POST /utils/antenna-pattern on the radio engine (synchronous).

    Returns gain values at 0.1 degree steps from -90 to +90 degrees for
    antenna pattern visualization.

    Returns {"angles": [...], "gains": [...]} on success,
            {"error": "...", "detail": "..."} on failure.
    """
    if not USE_ENGINE_HTTP:
        return {
            "error": "Radio engine HTTP routing is disabled",
            "detail": "Set USE_ENGINE_HTTP=1 to enable radio engine calls.",
        }
    if not is_radio_available():
        return {
            "error": "Radio engine is not online",
            "detail": f"Could not reach {RADIO_ENGINE_URL}/health — start the radio engine and retry.",
        }
    try:
        return _post_sync(RADIO_ENGINE_URL, "/utils/antenna-pattern", rf_params)
    except (RadioValidationError, RadioRuntimeError, ClutterConfigError):
        raise
    except Exception as exc:
        record_engine_failure("radio", "antenna-pattern", exc)
        return {"error": "Radio engine request failed", "detail": str(exc)}


# ---------------------------------------------------------------------------
# Radio engine — RF log (per-pass link budget CSV)
# ---------------------------------------------------------------------------


def radio_rf_log(
    sat_data: list[dict],
    ground_lat_deg: float,
    ground_lon_deg: float,
    rf_params: dict,
    progress_cb: Callable | None = None,
    cancel_event: threading.Event | None = None,
    owned_job_ids: set[str] | None = None,
) -> dict:
    """
    Call POST /jobs/rf-log on the radio engine.

    Always returns a dict — either results or an error description:
      Success: {"columns": [...], "rows": [[...], ...]}
      Failure: {"error": "<reason>", "detail": "<extra info>"}

    The caller must check for the "error" key. There is no local fallback —
    rf-log computation is the radio engine's responsibility.

    Args:
        sat_data:        List of satellite dicts with "id" and "positions" keys.
                         positions is a flat array [iso, x_m, y_m, z_m, vx, vy, vz, ...].
        ground_lat_deg:  Ground station latitude (degrees).
        ground_lon_deg:  Ground station longitude (degrees).
        rf_params:       RF parameter dict (from parse_rf_params or equivalent).
        progress_cb:     Optional progress callback(msg: str).
    """
    if not USE_ENGINE_HTTP:
        return {
            "error": "Radio engine HTTP routing is disabled",
            "detail": "Set USE_ENGINE_HTTP=1 to enable radio engine calls.",
        }
    if not is_radio_available():
        return {
            "error": "Radio engine is not online",
            "detail": f"Could not reach {RADIO_ENGINE_URL}/health — start the radio engine and retry.",
        }
    try:
        rf_payload = _rf_to_payload(rf_params)
        payload = {
            "satellites": sat_data,
            "ground_lat_deg": float(ground_lat_deg),
            "ground_lon_deg": float(ground_lon_deg),
            "rf_params": rf_payload,
            "atmospheric_mode": rf_payload.get("atmospheric_mode", "disable"),
            "availability_percent": float(rf_payload.get("availability_percent", 99.0)),
        }
        return _post_async(
            RADIO_ENGINE_URL,
            "/jobs/rf-log",
            payload,
            progress_cb=_make_progress_adapter(progress_cb),
            cancel_event=cancel_event,
            owned_job_ids=owned_job_ids,
        )
    except (RadioValidationError, RadioRuntimeError, ClutterConfigError, RfConfigError):
        raise
    except Exception as exc:
        record_engine_failure("radio", "rf-log", exc)
        return {
            "error": "Radio engine request failed",
            "detail": str(exc),
        }


# ---------------------------------------------------------------------------
# Internal utility
# ---------------------------------------------------------------------------


def _make_progress_adapter(cb: Callable | None):
    """
    Wrap a satellite_planner.py-style progress callback (takes msg: str)
    into the (pct: int, stage: str | None) signature expected by _post_async.
    """
    if cb is None:
        return None

    def _adapted(pct: int, stage: str | None):
        try:
            if stage:
                cb(stage)
            else:
                cb(f"Progress: {pct}%")
        except Exception:
            pass

    return _adapted
