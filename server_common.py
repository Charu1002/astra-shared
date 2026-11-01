"""server_common.py

Shared helpers extracted from satellite_planner.py.

Phase 1: pure functions, data classes, and thin CSV wrappers that are
identical (or trivially parameterised) between both server variants.

Nothing in this module references module-level globals from either server.
"""

from __future__ import annotations

import copy
import json
import logging
from dataclasses import dataclass
from pathlib import Path

import orjson
from flask import Response

from csv_writers import write_all_footprints_csv as _write_all_footprints_csv_impl
from csv_writers import write_footprint_csv as _write_footprint_csv_impl

# -- repo root (same as BASE_DIR in both servers) --
REPO_ROOT = Path(__file__).resolve().parent


# =============================================================================
# Flask utility helpers
# =============================================================================


def fast_json_response(data: dict) -> Response:
    """Serialize data to JSON using orjson (10-20x faster than stdlib json).

    Used for large timestep payloads (~13K grid points) where Flask's
    jsonify (stdlib json.dumps) is the serialization bottleneck.
    """
    return Response(orjson.dumps(data), content_type="application/json")


def sanitize_project_name(name: str) -> str:
    """Sanitize project name for use as folder name."""
    safe = "".join(c for c in name if c.isalnum() or c in " _-").strip()
    return safe.replace(" ", "_")


# =============================================================================
# Response Slimming Helpers (strip CSV-only fields at JSON boundary)
# =============================================================================

# Fields the browser needs for rendering + click info panel
_BROWSER_GRID_FIELDS = {
    # Rendering (HeatmapGenerator)
    "lat",
    "lon",
    "rx",
    "rssi",
    "rx_dbm",
    "serving_sat_pfd_dbw_m2",
    "pfd_ref_dbw_m2",
    "pfd_limit_dbw_m2",
    "pfd_margin_db",
    "pfd_limit_band",
    "pfd_ref_bw_hz",
    "pfd_atm_dbw_m2",
    "modulation",
    "peak_data_rate_bps",
    "code_rate",
    "eb_n0_db",
    "ber",
    "ber_coded",
    "symbol_rate_baud",
    # Click info panel (standard)
    "sat_id",
    "elevation_deg",
    "distance_km",
    "pattern_db",
    "clutter",
    "clutter_class",
    "atm_total_db",
    "additional_losses_db",
    "polarization_loss_db",
    # Click info panel (multibeam CINR)
    "cinr_db",
    "c_dbm",
    "i_dbm",
    "n_dbm",
    "cn0_db_hz",
    "cn_db",
    "g_over_t_db_per_k",
    "serving_beam",
    "serving_beam_idx",
    "serving_freq_group",
    # Earth-fixed Coverage v2 assignment and cell identity
    "time",
    "row",
    "col",
    "assignment_index",
    "pointing_mode",
    "serving_target_id",
    "serving_target",
    "serving_target_index",
    "target_lat",
    "target_lon",
    "target_alt_km",
    "steering_deg",
    "target_elevation_deg",
    "in_field_of_regard",
    "serving_satellite_present",
    "serving_beam_idle",
    "no_coverage_reason",
}


def _slim_grid(grid: list[dict]) -> list[dict]:
    """Strip fields the browser doesn't need (CSV-only fields like sat_lat, fspl, doppler, etc.)."""
    return [{k: v for k, v in pt.items() if k in _BROWSER_GRID_FIELDS} for pt in grid]


def _slim_aoi(aoi: dict | None) -> dict:
    """Extract only the fields the browser reads from the AOI config."""
    if not aoi:
        return {}
    return {
        "lat": aoi.get("lat", 0),
        "lon": aoi.get("lon", 0),
        "side_length_km": aoi.get("side_length_km"),
        "constellation_name": aoi.get("constellation_name"),
        "planes": aoi.get("planes"),
        "sats_per_plane": aoi.get("sats_per_plane"),
        "altitude_km": aoi.get("altitude_km"),
        "refresh_sec": aoi.get("refresh_sec"),
        "const_mode": aoi.get("const_mode"),
        "pointing_mode": aoi.get("pointing_mode", "nadir"),
        "assignment_rule": aoi.get("assignment_rule", "highest_elevation"),
        "max_steer_deg": aoi.get("max_steer_deg", 60.0),
        "targets": aoi.get("targets", []),
    }


# =============================================================================
# Progress Tracking for Loading Pages
# =============================================================================


@dataclass
class ProgressState:
    """Encapsulates progress tracking state for coverage computation."""

    messages: list[str]
    complete: bool
    error: str | None
    prepared_payload: dict | None
    prepared_boundary: dict | None
    message: str = ""  # Current status message (for footprint mode)
    percent: int = 0  # Completion percentage (for footprint mode)

    def add_message(self, msg: str) -> None:
        """Add a progress message and print to console."""
        self.messages.append(msg)
        self.message = msg  # Also update current message
        print(msg, flush=True)

    def reset(self) -> None:
        """Reset all progress state for a new operation."""
        self.messages.clear()
        self.complete = False
        self.error = None
        self.prepared_payload = None
        self.prepared_boundary = None
        self.message = ""
        self.percent = 0

    def to_dict(self) -> dict:
        """Convert to dictionary for JSON response."""
        return {
            "messages": self.messages.copy(),
            "complete": self.complete,
            "error": self.error,
            "message": self.message,
            "percent": self.percent,
        }


# =============================================================================
# Display helpers
# =============================================================================


@dataclass
class CoverageDisplayInfo:
    """Display variables extracted from coverage computation or cache."""

    constellation_name: str
    center_lat: float
    center_lon: float
    side_length_km: float
    num_planes: int
    sats_per_plane: int
    alt_km: float
    refresh_sec: int
    const_mode: str


CONSTELLATION_NAMES = {
    52: "Starlink",
    53: "OneWeb",
    15: "Iridium",
    20: "GPS",
    21: "GLONASS",
    22: "Galileo",
    100: "GEO (All Active)",
    101: "Intelsat",
    102: "SES",
    103: "Eutelsat",
    104: "Telesat",
    3: "Weather",
    18: "Amateur",
}


def _get_constellation_name(category_id: int) -> str:
    """Get human-readable constellation name from N2YO category ID."""
    return CONSTELLATION_NAMES.get(category_id, f"Category {category_id}")


def _extract_display_info_from_cache(payload: dict) -> CoverageDisplayInfo:
    """Extract display variables from cached payload."""
    aoi = payload.get("aoi", {})
    return CoverageDisplayInfo(
        constellation_name=aoi.get("constellation_name", "Coverage"),
        center_lat=aoi.get("lat", 36.2),
        center_lon=aoi.get("lon", 138.2),
        side_length_km=aoi.get("side_length_km", 1000),
        num_planes=aoi.get("planes", 0),
        sats_per_plane=aoi.get("sats_per_plane", 0),
        alt_km=aoi.get("altitude_km", 550),
        refresh_sec=aoi.get("refresh_sec", 15),
        const_mode=aoi.get("const_mode", "synthetic"),
    )


def _render_n2yo_error_page() -> str:
    """Render error page when N2YO API key is missing."""
    return """<!DOCTYPE html>
<html><head><title>Coverage Viewer</title></head>
<body style="background:#0c1220;color:#e8f0ff;padding:40px;font-family:Arial;">
<h1>N2YO API Key Missing</h1>
<p>Live satellite tracking requires an N2YO API key configured in settings.py.</p>
<p><a href="/" style="color:#26c6da;">Back to form</a></p>
</body></html>"""


# =============================================================================
# Config snapshot helpers
# =============================================================================


def _extract_config_snapshot(data: dict | None) -> dict | None:
    """Return a deep-copied subset of config fields for comparison and storage."""
    if not isinstance(data, dict):
        return None

    snapshot: dict[str, object] = {}
    for key in ("constellation", "rf", "analysis"):
        if key in data:
            snapshot[key] = copy.deepcopy(data[key])

    return snapshot or None


def _load_last_run_config(config_path: Path) -> dict | None:
    """Load the most recent run configuration snapshot from disk.

    Args:
        config_path: Path to the LastRunConfig.json file.
    """
    if not config_path.exists():
        return None

    try:
        with open(config_path, encoding="utf-8") as fp:
            payload = json.load(fp)
    except (OSError, json.JSONDecodeError) as exc:
        logging.warning("Failed to load LastRunConfig.json: %s", exc)
        return None

    if isinstance(payload, dict):
        if "config" in payload and isinstance(payload["config"], dict):
            return payload["config"]
        # Backward compatibility: file might just contain the config dict
        return payload

    return None


# =============================================================================
# Footprint CSV wrappers
# =============================================================================


def _write_footprint_csv(
    footprints: list[dict],
    timestamp_iso: str,
    mode: str = "w",
    output_dir: Path | None = None,
    include_cn_columns: bool = False,
) -> None:
    """Write footprint data to CSV file (delegates to csv_writers).

    Args:
        footprints: List of footprint dicts to write.
        timestamp_iso: ISO timestamp string for the footprint.
        mode: File open mode ('w' for overwrite, 'a' for append).
        output_dir: Optional output directory override (production uses
                    ``resolve_output_dir()``; localhost omits this).
    """
    if output_dir is None:
        raise RuntimeError("Cannot write footprint CSV: no authenticated user context")
    try:
        _write_footprint_csv_impl(
            footprints,
            timestamp_iso,
            REPO_ROOT / "satellite_footprint.csv",
            mode,
            include_cn_columns=include_cn_columns,
            output_dir=output_dir,
        )
    except Exception as e:
        print(f"[Footprint] Error writing CSV: {e}")


def _write_all_footprints_csv(
    timesteps: list[dict],
    output_dir: Path | None = None,
    include_cn_columns: bool = False,
) -> None:
    """Write all pre-computed footprints to CSV (delegates to csv_writers).

    Args:
        timesteps: List of timestep dicts containing footprint data.
        output_dir: Optional output directory override (production uses
                    ``resolve_output_dir()``; localhost omits this).
    """
    if output_dir is None:
        raise RuntimeError("Cannot write footprint CSV: no authenticated user context")
    try:
        target = Path(output_dir) / "satellite_footprint.csv"
        logging.info("[Footprint] Writing all footprints CSV to %s", target)
        _write_all_footprints_csv_impl(
            timesteps,
            REPO_ROOT / "satellite_footprint.csv",
            include_cn_columns=include_cn_columns,
            output_dir=output_dir,
        )
    except Exception as e:
        print(f"[Footprint] Error writing CSV: {e}")
