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
import math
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
    "lat", "lon", "rx", "rssi",
    # Click info panel (standard)
    "sat_id", "elevation_deg", "distance_km", "pattern_db",
    "clutter", "atm_total_db", "additional_losses_db", "polarization_loss_db",
    # Click info panel (multibeam CINR)
    "cinr_db", "c_dbm", "i_dbm", "n_dbm",
    "serving_beam", "serving_beam_idx", "serving_freq_group",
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
    prepared_view_data: dict | None  # Cache for point analysis view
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
        self.prepared_view_data = None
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
# Pure math / geometry helpers
# =============================================================================


def compute_elevation(
    obs_lat: float, obs_lon: float, sat_lat: float, sat_lon: float, sat_alt_km: float, obs_alt_km: float = 0.0
) -> float:
    """Compute elevation angle from observer to satellite.

    Args:
        obs_lat, obs_lon: Observer position in degrees
        sat_lat, sat_lon: Satellite nadir position in degrees
        sat_alt_km: Satellite altitude in km
        obs_alt_km: Observer altitude in km (default 0 for sea level)
    """
    obs_lat_rad = math.radians(obs_lat)
    obs_lon_rad = math.radians(obs_lon)
    sat_lat_rad = math.radians(sat_lat)
    sat_lon_rad = math.radians(sat_lon)

    dlon = sat_lon_rad - obs_lon_rad
    d_sigma = math.acos(
        max(
            -1.0,
            min(
                1.0,
                math.sin(obs_lat_rad) * math.sin(sat_lat_rad)
                + math.cos(obs_lat_rad) * math.cos(sat_lat_rad) * math.cos(dlon),
            ),
        )
    )

    R = 6371.0
    R_obs = R + obs_alt_km  # Observer radius from Earth center
    Rs = R + sat_alt_km
    slant_km = math.sqrt(Rs**2 + R_obs**2 - 2 * Rs * R_obs * math.cos(d_sigma))

    try:
        el = math.degrees(math.asin((Rs * math.cos(d_sigma) - R_obs) / slant_km))
    except Exception:
        el = 0.0
    return el


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance between two points in km."""
    R = 6371.0
    lat1_rad, lat2_rad = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(dlon / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def select_best_satellite(
    satellites: list[dict], target_lat: float, target_lon: float, min_el_deg: float = 0.0,
    progress: ProgressState | None = None,
) -> dict | None:
    """Select satellite whose nadir is closest to target AND is visible."""
    if not satellites:
        return None

    best_sat = None
    best_dist = float("inf")

    for sat in satellites:
        nadir_lat = sat.get("lat", 0)
        nadir_lon = sat.get("lon", 0)
        sat_alt = sat.get("alt_km", 550)

        el = compute_elevation(target_lat, target_lon, nadir_lat, nadir_lon, sat_alt)
        if el < min_el_deg:
            continue

        sat["el"] = el
        dist = haversine_km(target_lat, target_lon, nadir_lat, nadir_lon)
        if dist < best_dist:
            best_dist = dist
            best_sat = sat

    if best_sat and progress is not None:
        progress.add_message(
            f"Selected satellite: {best_sat.get('name', 'Unknown')} - nadir {best_dist:.0f} km from center"
        )

    return best_sat


def latlon_to_ecef_coverage(lat_deg: float, lon_deg: float, alt_km: float = 0.0) -> tuple[float, float, float]:
    """Convert lat/lon/alt to ECEF coordinates (km)."""
    R = 6371.0 + alt_km
    lat_rad = math.radians(lat_deg)
    lon_rad = math.radians(lon_deg)
    x = R * math.cos(lat_rad) * math.cos(lon_rad)
    y = R * math.cos(lat_rad) * math.sin(lon_rad)
    z = R * math.sin(lat_rad)
    return x, y, z


def distance_3d(p1: tuple[float, float, float], p2: tuple[float, float, float]) -> float:
    """Calculate 3D distance between two points."""
    return math.sqrt((p1[0] - p2[0]) ** 2 + (p1[1] - p2[1]) ** 2 + (p1[2] - p2[2]) ** 2)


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


CONSTELLATION_NAMES = {52: "Starlink", 53: "OneWeb"}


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
    footprints: list[dict], timestamp_iso: str, mode: str = "w", output_dir: Path | None = None,
) -> None:
    """Write footprint data to CSV file (delegates to csv_writers).

    Args:
        footprints: List of footprint dicts to write.
        timestamp_iso: ISO timestamp string for the footprint.
        mode: File open mode ('w' for overwrite, 'a' for append).
        output_dir: Optional output directory override (production uses
                    ``resolve_output_dir()``; localhost omits this).
    """
    try:
        kwargs = {"output_dir": output_dir} if output_dir is not None else {}
        _write_footprint_csv_impl(
            footprints, timestamp_iso, REPO_ROOT / "satellite_footprint.csv", mode, **kwargs
        )
    except Exception as e:
        print(f"[Footprint] Error writing CSV: {e}")


def _write_all_footprints_csv(
    timesteps: list[dict], output_dir: Path | None = None,
) -> None:
    """Write all pre-computed footprints to CSV (delegates to csv_writers).

    Args:
        timesteps: List of timestep dicts containing footprint data.
        output_dir: Optional output directory override (production uses
                    ``resolve_output_dir()``; localhost omits this).
    """
    try:
        target = (
            (Path(output_dir) / "satellite_footprint.csv")
            if output_dir is not None
            else (REPO_ROOT / "satellite_footprint.csv")
        )
        logging.info("[Footprint] Writing all footprints CSV to %s", target)
        kwargs = {"output_dir": output_dir} if output_dir is not None else {}
        _write_all_footprints_csv_impl(
            timesteps, REPO_ROOT / "satellite_footprint.csv", **kwargs
        )
    except Exception as e:
        print(f"[Footprint] Error writing CSV: {e}")
