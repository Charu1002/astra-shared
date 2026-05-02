"""CLI computation engine — shared across all CLI analysis modes.

Orchestrates constellation setup, per-timestep computation, and CSV output
without any Flask/web dependencies.
"""

from __future__ import annotations

import datetime as _dt
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from sgp4.api import WGS72, Satrec, jday
from sgp4.propagation import gstime

from cli_config import (
    extract_analysis_params,
    extract_constellation_params,
    extract_rf_params,
    resolve_bbox,
    resolve_epoch,
)
from config_constellation import GEO_MEAN_MOTION
from config_ui import GEO_PRESETS
from csv_writers import write_all_footprints_csv, write_coverage_grid_csv
from engine_client import constellation_build as _constellation_build_http
from engine_client import constellation_coverage_positions as _constellation_positions_http
from engine_client import radio_coverage as _radio_coverage_http
from engine_client import radio_footprint as _radio_footprint_http
from engine_client import radio_rf_log as _radio_rf_log_http
from astra_shared.geo_math import latlon_to_ecef
from orbit_propagation import (
    build_geo_constellation,
    build_live_constellation,
    ecef_to_geodetic,
    format_tle,
    teme_to_ecef,
    teme_vel_to_ecef,
)
from astra_shared.param_parsing import _get_float, _get_int
from astra_shared.worldcover import clutter_loss_db, set_active_bbox

# ---------------------------------------------------------------------------
# Progress helper
# ---------------------------------------------------------------------------
ProgressCb = Callable[[str], None] | None


def _noop_progress(msg: str) -> None:
    pass


# ---------------------------------------------------------------------------
# ConstellationState
# ---------------------------------------------------------------------------


@dataclass
class ConstellationState:
    """Holds the result of constellation setup for use across analysis modes."""

    satellites: list[dict] = field(default_factory=list)
    """Satrec-bearing dicts for non-synthetic coverage/footprint propagation."""

    epoch: _dt.datetime = field(default_factory=lambda: _dt.datetime.now(_dt.timezone.utc))
    """Constellation epoch (UTC)."""

    source: str = ""
    """'synthetic', 'live', 'fixed', or 'geo'."""

    sat_payload: list[dict] | None = None
    """Flat positions array for point analysis."""

    start_iso: str = ""
    """ISO-8601 start time from orbit propagation builders."""

    period_s: float = 0.0
    """Orbital period in seconds (approximate for live)."""

    precomputed_positions: dict[str, list[dict]] | None = None
    """timestep_iso → satellite positions — pre-fetched from constellation engine."""

    constellation_params: dict | None = None
    """Walker params stored for synthetic mode (planes, sats_per_plane, etc.)."""


# ---------------------------------------------------------------------------
# Constellation setup
# ---------------------------------------------------------------------------


def setup_constellation(
    config: dict,
    analysis_mode: str,
    progress_cb: ProgressCb = None,
) -> ConstellationState:
    """Build the constellation from config, dispatching by mode.

    Args:
        config: Full CLI config dict.
        analysis_mode: 'point', 'coverage', or 'footprint'.
        progress_cb: Optional progress callback.

    Returns:
        ConstellationState ready for the requested analysis.
    """
    log = progress_cb or _noop_progress
    c_mode, c_params = extract_constellation_params(config)
    epoch = resolve_epoch(config)
    state = ConstellationState(source=c_mode, epoch=epoch)

    if c_mode == "synthetic":
        state = _setup_synthetic(config, c_params, epoch, analysis_mode, log)
    elif c_mode == "live":
        state = _setup_live(config, c_params, epoch, analysis_mode, log)
    elif c_mode == "fixed":
        state = _setup_fixed(config, c_params, epoch, analysis_mode, log)
    elif c_mode == "geo":
        state = _setup_geo(config, c_params, epoch, analysis_mode, log)
    else:
        raise ValueError(f"Unknown constellation mode: {c_mode}")

    state.source = c_mode
    state.epoch = epoch
    return state


def _get_duration_step(config: dict) -> tuple[float, float]:
    """Extract duration_h and step_s from the active constellation/analysis section.

    For point analysis, checks the active constellation section first (e.g.
    constellation.geo, constellation.live), then falls back to synthetic defaults.
    For coverage/footprint, reads from the analysis section as before.
    """
    a_mode, a_params = extract_analysis_params(config)
    if a_mode == "point":
        c_mode = config["constellation"].get("mode", "synthetic")
        active = config["constellation"].get(c_mode, {})
        duration_h = active.get("duration_h")
        step_s = active.get("step_s")
        if duration_h is not None and step_s is not None:
            return float(duration_h), float(step_s)
        syn = config["constellation"].get("synthetic", {})
        return float(syn.get("duration_h", 6)), float(syn.get("step_s", 60))
    duration_h = float(a_params.get("duration_h", 0.25))
    step_s = float(a_params.get("step_s", 30))
    return duration_h, step_s


# ---- Synthetic ----


def _setup_synthetic(
    config: dict,
    c_params: dict,
    epoch: _dt.datetime,
    analysis_mode: str,
    log: Callable,
) -> ConstellationState:
    planes = _get_int(c_params, "num_planes", 6, min_val=1, max_val=100)
    spp_max = 50 if analysis_mode == "coverage" else 360
    sats_per_plane = _get_int(c_params, "sats_per_plane", 11, min_val=1, max_val=spp_max)
    alt_km = _get_float(c_params, "altitude_km", 550.0, min_val=100.0, max_val=36000.0)
    inc_deg = _get_float(c_params, "inclination_deg", 53.0)
    raan_spacing = _get_float(c_params, "raan_spacing", 0.0, min_val=0.0, max_val=360.0)
    phase_offset = _get_float(c_params, "phase_offset", 0.0)
    pattern = c_params.get("pattern", "delta")
    duration_h, step_s = _get_duration_step(config)

    state = ConstellationState()

    if analysis_mode == "point":
        result = _constellation_build_http(
            planes=planes, sats_per_plane=sats_per_plane, alt_km=alt_km, inc_deg=inc_deg,
            raan_spacing_deg=raan_spacing, phase_spacing_deg=phase_offset,
            duration_h=duration_h, step_s=step_s, epoch_iso=epoch.isoformat(), pattern=pattern,
        )
        if result is None:
            raise RuntimeError("Synthetic constellation requires the constellation engine (USE_ENGINE_HTTP=1)")
        state.sat_payload = result["sat_payload"]
        state.start_iso = result["start_iso"]
        state.period_s = result["period_s"]
        log(f"Synthetic point: {len(state.sat_payload)} sats, {duration_h}h @ {step_s}s")
    else:
        # coverage / footprint — store Walker params; positions fetched from CONST per run
        n_steps = max(1, int(duration_h * 3600 / step_s))
        log(f"Synthetic {analysis_mode}: {planes}p x {sats_per_plane}s, {n_steps} timesteps")
        state.constellation_params = {
            "planes": planes,
            "sats_per_plane": sats_per_plane,
            "alt_km": alt_km,
            "inc_deg": inc_deg,
            "raan_spacing_deg": raan_spacing,
            "phase_offset_deg": phase_offset,
            "pattern": pattern,
            "epoch_iso": epoch.isoformat(),
            "duration_h": duration_h,
            "step_s": step_s,
        }

        # Also fetch sat_payload for potential dual use (point analysis)
        result = _constellation_build_http(
            planes=planes, sats_per_plane=sats_per_plane, alt_km=alt_km, inc_deg=inc_deg,
            raan_spacing_deg=raan_spacing, phase_spacing_deg=phase_offset,
            duration_h=duration_h, step_s=step_s, epoch_iso=epoch.isoformat(), pattern=pattern,
        )
        if result is None:
            raise RuntimeError("Synthetic constellation requires the constellation engine (USE_ENGINE_HTTP=1)")
        state.sat_payload = result["sat_payload"]
        state.start_iso = result["start_iso"]
        state.period_s = result["period_s"]

    return state


# ---- Live ----


def _setup_live(
    config: dict,
    c_params: dict,
    epoch: _dt.datetime,
    analysis_mode: str,
    log: Callable,
) -> ConstellationState:
    category_id = int(c_params.get("constellation", 52))
    max_sats = int(c_params.get("max_sats", 100))
    tle_source = c_params.get("tle_source", "celestrak")
    duration_h, step_s = _get_duration_step(config)

    state = ConstellationState()

    # Check for saved TLEs
    saved_tles = c_params.get("saved_tles")
    preloaded_tles = None
    if saved_tles and saved_tles.get("satellites"):
        preloaded_tles = saved_tles["satellites"][:max_sats]
        captured_at_str = saved_tles.get("captured_at", "")
        if captured_at_str:
            try:
                epoch = _dt.datetime.fromisoformat(captured_at_str.replace("Z", "+00:00"))
            except (ValueError, TypeError):
                pass
        log(f"Using {len(preloaded_tles)} saved TLEs (captured {captured_at_str})")

    if analysis_mode == "point":
        if preloaded_tles:
            # Build sat_payload from saved TLEs by using build_live_constellation
            # with preloaded data
            period, start_iso, sat_payload, _, _ = build_live_constellation(
                category_id,
                max_sats,
                duration_h,
                step_s,
                epoch,
                progress_callback=log,
                tle_source=tle_source,
            )
        else:
            period, start_iso, sat_payload, _, _ = build_live_constellation(
                category_id,
                max_sats,
                duration_h,
                step_s,
                epoch,
                progress_callback=log,
                tle_source=tle_source,
            )
        state.sat_payload = sat_payload
        state.start_iso = start_iso
        state.period_s = period
        log(f"Live point: {len(sat_payload)} sats, {duration_h}h @ {step_s}s")
    else:
        # coverage / footprint — need Satrec objects
        if preloaded_tles:
            tles = preloaded_tles
        else:
            from celestrak_api import get_constellation_tles

            tles = get_constellation_tles(category_id, max_sats, progress_callback=log)
            log(f"Fetched {len(tles)} TLEs via {tle_source}")

        satellites = []
        for tle_info in tles:
            norad_id = tle_info.get("norad_id", 0)
            satname = tle_info.get("satname", f"SAT-{norad_id}")
            try:
                satrec = Satrec.twoline2rv(tle_info["line1"], tle_info["line2"], WGS72)
            except Exception:
                continue
            satellites.append(
                {
                    "id": satname,
                    "satnum": norad_id,
                    "satrec": satrec,
                    "base_raan_deg": 0.0,
                }
            )

        state.satellites = satellites
        log(f"Live {analysis_mode}: {len(satellites)} sats with Satrec objects")

        # Also build sat_payload for potential dual use
        period, start_iso, sat_payload, _, _ = build_live_constellation(
            category_id,
            max_sats,
            duration_h,
            step_s,
            epoch,
            progress_callback=log,
            tle_source=tle_source,
        )
        state.sat_payload = sat_payload
        state.start_iso = start_iso
        state.period_s = period

    return state


# ---- Fixed ----


def _setup_fixed(
    config: dict,
    c_params: dict,
    epoch: _dt.datetime,
    analysis_mode: str,
    log: Callable,
) -> ConstellationState:
    lat = float(c_params.get("lat", 0))
    lon = float(c_params.get("lon", 0))
    alt_km = float(c_params.get("alt_km", 500))

    state = ConstellationState()
    start_iso = epoch.isoformat()
    state.start_iso = start_iso

    if analysis_mode == "point":
        # Build flat positions array for point analysis
        x_km, y_km, z_km = latlon_to_ecef(lat, lon, alt_km)
        x_m, y_m, z_m = x_km * 1000.0, y_km * 1000.0, z_km * 1000.0

        duration_h, step_s = _get_duration_step(config)
        n_steps = max(1, int(duration_h * 3600 / step_s))
        positions: list[Any] = []
        for i in range(n_steps):
            sim_time = epoch + _dt.timedelta(seconds=i * step_s)
            positions.extend([sim_time.isoformat(), x_m, y_m, z_m, 0.0, 0.0, 0.0])

        state.sat_payload = [{"id": "FIXED_SAT", "positions": positions}]
        log(f"Fixed point: 1 sat at ({lat}, {lon}, {alt_km} km), {n_steps} steps")
    else:
        # coverage / footprint — inline dict (no satrec needed)
        state.satellites = [
            {
                "id": "FIXED_SAT",
                "satnum": 99999,
                "lat": lat,
                "lon": lon,
                "alt_km": alt_km,
                "is_fixed": True,
            }
        ]
        log(f"Fixed {analysis_mode}: 1 sat at ({lat}, {lon}, {alt_km} km)")

    return state


# ---- GEO ----


def _setup_geo(
    config: dict,
    c_params: dict,
    epoch: _dt.datetime,
    analysis_mode: str,
    log: Callable,
) -> ConstellationState:
    source = c_params.get("source", "manual")  # "manual", "preset", or "celestrak"
    duration_h, step_s = _get_duration_step(config)

    state = ConstellationState()

    if source == "celestrak":
        # Live GEO fetch — treat like live mode
        category = int(c_params.get("category", 100))
        max_sats = int(c_params.get("max_sats", 50))

        if analysis_mode == "point":
            period, start_iso, sat_payload, _, _ = build_live_constellation(
                category,
                max_sats,
                duration_h,
                step_s,
                epoch,
                progress_callback=log,
                tle_source="celestrak",
            )
            state.sat_payload = sat_payload
            state.start_iso = start_iso
            state.period_s = period
            log(f"GEO (CelesTrak) point: {len(sat_payload)} sats")
        else:
            from celestrak_api import get_constellation_tles

            tles = get_constellation_tles(category, max_sats, progress_callback=log)
            satellites = []
            for tle_info in tles:
                norad_id = tle_info.get("norad_id", 0)
                satname = tle_info.get("satname", f"GEO-{norad_id}")
                try:
                    satrec = Satrec.twoline2rv(tle_info["line1"], tle_info["line2"], WGS72)
                except Exception:
                    continue
                satellites.append(
                    {
                        "id": satname,
                        "satnum": norad_id,
                        "satrec": satrec,
                        "base_raan_deg": 0.0,
                    }
                )
            state.satellites = satellites
            log(f"GEO (CelesTrak) {analysis_mode}: {len(satellites)} sats")
    else:
        # Manual or preset GEO
        if source == "preset":
            preset_name = c_params.get("preset", "india_insat")
            preset = GEO_PRESETS.get(preset_name, {})
            geo_sats = preset.get("satellites", [])
        else:
            geo_sats = c_params.get("satellites", [])

        if not geo_sats:
            log("Warning: No GEO satellites defined")
            return state

        if analysis_mode == "point":
            period, start_iso, sat_payload, _, _ = build_geo_constellation(
                geo_sats,
                duration_h,
                step_s,
                epoch,
            )
            state.sat_payload = sat_payload
            state.start_iso = start_iso
            state.period_s = period
            log(f"GEO ({source}) point: {len(sat_payload)} sats")
        else:
            # Build Satrec objects from GEO TLEs
            # Calculate GMST at epoch for correct RAAN positioning
            jd_epoch, fr_epoch = jday(
                epoch.year,
                epoch.month,
                epoch.day,
                epoch.hour,
                epoch.minute,
                epoch.second + epoch.microsecond * 1e-6,
            )
            gmst_deg = math.degrees(gstime(jd_epoch + fr_epoch))

            satellites = []
            for idx, sat_def in enumerate(geo_sats):
                lon_slot = float(sat_def.get("lon", 0))
                inc = float(sat_def.get("inc", 0))
                name = sat_def.get("name", f"GEO-{idx + 1}")
                raan = (lon_slot + gmst_deg) % 360.0
                mean_anom = 0.0

                line1, line2 = format_tle(
                    90000 + idx,
                    epoch,
                    inc,
                    raan,
                    mean_anom,
                    GEO_MEAN_MOTION,
                )
                try:
                    satrec = Satrec.twoline2rv(line1, line2, WGS72)
                except Exception:
                    continue
                satellites.append(
                    {
                        "id": name,
                        "satnum": 90000 + idx,
                        "satrec": satrec,
                        "base_raan_deg": raan,
                    }
                )
            state.satellites = satellites
            log(f"GEO ({source}) {analysis_mode}: {len(satellites)} sats")

    return state


# ---------------------------------------------------------------------------
# Propagation
# ---------------------------------------------------------------------------


def propagate_with_velocity(
    satellites: list[dict],
    sim_time: _dt.datetime,
) -> list[dict]:
    """Propagate Satrec-bearing satellites to sim_time, returning geodetic + velocity.

    Args:
        satellites: Dicts with 'satrec', 'id', 'satnum' keys (and optionally 'is_fixed').
        sim_time: Target simulation datetime (UTC).

    Returns:
        List of position dicts: {name, id, lat, lon, alt_km, vel_x, vel_y, vel_z}.
    """
    if sim_time.tzinfo is None:
        sim_time = sim_time.replace(tzinfo=_dt.timezone.utc)

    jd, fr = jday(
        sim_time.year,
        sim_time.month,
        sim_time.day,
        sim_time.hour,
        sim_time.minute,
        sim_time.second + sim_time.microsecond * 1e-6,
    )

    results = []
    for sat_info in satellites:
        sat_name = sat_info.get("id") or f"SAT-{sat_info.get('satnum', 0)}"
        sat_name = str(sat_name)
        sat_identifier = sat_name
        # Handle fixed satellites (no satrec)
        if sat_info.get("is_fixed"):
            results.append(
                {
                    "name": sat_name,
                    "id": sat_identifier,
                    "lat": sat_info["lat"],
                    "lon": sat_info["lon"],
                    "alt_km": sat_info["alt_km"],
                    "vel_x": 0.0,
                    "vel_y": 0.0,
                    "vel_z": 0.0,
                }
            )
            continue

        satrec = sat_info.get("satrec")
        if not satrec:
            continue

        e, r_teme, v_teme = satrec.sgp4(jd, fr)
        if e != 0:
            continue

        xe, ye, ze = teme_to_ecef(r_teme[0], r_teme[1], r_teme[2], jd + fr)
        vxe, vye, vze = teme_vel_to_ecef(v_teme[0], v_teme[1], v_teme[2], jd + fr)
        lat, lon, alt_m = ecef_to_geodetic(xe * 1000, ye * 1000, ze * 1000)

        results.append(
            {
                "name": sat_name,
                "id": sat_identifier,
                "lat": lat,
                "lon": lon,
                "alt_km": alt_m / 1000.0,
                "vel_x": vxe * 1000.0,  # km/s → m/s
                "vel_y": vye * 1000.0,
                "vel_z": vze * 1000.0,
            }
        )

    return results


# ---------------------------------------------------------------------------
# Per-timestep computation
# ---------------------------------------------------------------------------


def compute_coverage_timestep(
    state: ConstellationState,
    sim_time: _dt.datetime,
    rf_params: dict,
    analysis_params: dict,
    bbox: tuple[float, float, float, float] | None,
    clutter_func: Callable | None,
) -> dict:
    """Compute one coverage timestep.

    Args:
        state: ConstellationState with satellites.
        sim_time: Simulation datetime.
        rf_params: Canonical RF params from parse_rf_params().
        analysis_params: Analysis-mode-specific dict.
        bbox: Optional bounding box (min_lon, min_lat, max_lon, max_lat).
        clutter_func: Optional clutter function, or None.

    Returns:
        Dict with 'time_iso' and 'grid' keys.
    """
    # Use pre-fetched positions (synthetic) or local propagation (live/fixed/geo)
    if state.precomputed_positions is not None:
        positions = state.precomputed_positions.get(sim_time.isoformat(), [])
    else:
        positions = propagate_with_velocity(state.satellites, sim_time)
    if not positions:
        return {"time_iso": sim_time.isoformat(), "grid": []}

    center_lat = float(analysis_params.get("lat", 0))
    center_lon = float(analysis_params.get("lon", 0))
    span_km = float(analysis_params.get("side_length_km", 1000)) / 2.0
    step_km = float(analysis_params.get("granularity_km", 25))
    min_el_deg = float(analysis_params.get("min_el", 10))

    _exclude = {"clutter_enable", "clutter_values", "clutter_fallback"}
    rf_params_clean = {k: v for k, v in rf_params.items() if k not in _exclude}

    result = _radio_coverage_http(
        satellites=positions,
        rf_params=rf_params_clean,
        center_lat=center_lat,
        center_lon=center_lon,
        span_km=span_km,
        step_km=step_km,
        bbox=bbox,
        min_el_deg=min_el_deg,
        atmospheric_mode=rf_params.get("atmospheric_mode", "disable"),
        availability_percent=float(rf_params.get("availability_percent", 99.0)),
        aperture_radius_wl=float(rf_params.get("aperture_radius_wl", 10.0)),
    )
    if result is None:
        raise RuntimeError(
            "Coverage computation requires the radio engine (USE_ENGINE_HTTP=1)"
        )
    grid, _bounds = result
    return {"time_iso": sim_time.isoformat(), "grid": grid}


def compute_footprint_timestep(
    state: ConstellationState,
    sim_time: _dt.datetime,
    rf_params: dict,
    threshold_dbm: float,
) -> dict:
    """Compute one footprint timestep.

    Args:
        state: ConstellationState with satellites.
        sim_time: Simulation datetime.
        rf_params: Canonical RF params.
        threshold_dbm: Rx power threshold in dBm.

    Returns:
        Dict with 'timestamp' and 'footprints' keys.
    """
    if state.precomputed_positions is not None:
        positions = state.precomputed_positions.get(sim_time.isoformat(), [])
    else:
        positions = propagate_with_velocity(state.satellites, sim_time)
    if not positions:
        return {"timestamp": sim_time.isoformat(), "footprints": []}

    # Footprint computation excludes clutter/atmospheric
    fp_rf = {
        k: v for k, v in rf_params.items() if k not in ("clutter_enable", "atmospheric_mode", "availability_percent")
    }

    _fp_result = _radio_footprint_http(positions, fp_rf, threshold_dbm, sim_time.isoformat())
    if "error" in _fp_result:
        return {"timestamp": sim_time.isoformat(), "footprints": [], "error": _fp_result["error"]}

    return {"timestamp": sim_time.isoformat(), "footprints": _fp_result["footprints"]}


# ---------------------------------------------------------------------------
# Analysis runners
# ---------------------------------------------------------------------------


def run_point_analysis(
    state: ConstellationState,
    config: dict,
    rf_params: dict,
    analysis_params: dict,
    output_dir: Path,
    progress_cb: ProgressCb = None,
) -> Path:
    """Run point analysis and write point_analysis.csv.

    Args:
        state: ConstellationState (must have sat_payload).
        config: Full config dict.
        rf_params: Canonical RF params.
        analysis_params: Point-analysis-specific params.
        output_dir: Directory for output files.
        progress_cb: Optional progress callback.

    Returns:
        Path to the output CSV file.
    """
    log = progress_cb or _noop_progress
    out_path = output_dir / "point_analysis.csv"

    ground_lat = float(analysis_params.get("lat", 12.9716))
    ground_lon = float(analysis_params.get("lon", 77.5946))
    min_el = float(analysis_params.get("min_el", 10))

    if rf_params.get("clutter_enable"):
        # Set bbox around ground station for efficient tile loading
        set_active_bbox(
            (
                ground_lon - 1.0,
                ground_lat - 1.0,
                ground_lon + 1.0,
                ground_lat + 1.0,
            )
        )

    if state.sat_payload is None:
        log("Error: No satellite payload for point analysis")
        return out_path

    log(f"Writing point analysis: {len(state.sat_payload)} sats, ground ({ground_lat}, {ground_lon}), min_el {min_el}°")

    point_rf = {**rf_params, "min_el_deg": min_el}
    _http_result = _radio_rf_log_http(state.sat_payload, ground_lat, ground_lon, point_rf)
    if "error" in _http_result:
        with out_path.open("w", encoding="utf-8") as _f:
            _f.write(_http_result["error"] + "\n")
            if _http_result.get("detail"):
                _f.write(_http_result["detail"] + "\n")
        log(f"RF log error: {_http_result['error']}")
    else:
        import csv as _csv
        with out_path.open("w", newline="", encoding="utf-8") as _f:
            _w = _csv.writer(_f)
            _w.writerow(_http_result["columns"])
            _w.writerows(_http_result["rows"])

    log(f"Point analysis written to {out_path}")
    return out_path


def run_coverage(
    state: ConstellationState,
    config: dict,
    rf_params: dict,
    analysis_params: dict,
    output_dir: Path,
    progress_cb: ProgressCb = None,
) -> Path:
    """Run coverage prediction and write coverage_grid.csv.

    Args:
        state: ConstellationState (must have satellites with Satrec).
        config: Full config dict.
        rf_params: Canonical RF params.
        analysis_params: Coverage-specific params.
        output_dir: Directory for output files.
        progress_cb: Optional progress callback.

    Returns:
        Path to the output CSV file.
    """
    log = progress_cb or _noop_progress
    out_path = output_dir / "coverage_grid.csv"

    duration_h = float(analysis_params.get("duration_h", 0.25))
    step_s = float(analysis_params.get("step_s", 30))
    n_steps = max(1, int(duration_h * 3600 / step_s))

    # Resolve bounding box from country preset
    bbox = resolve_bbox(analysis_params, progress_cb=log)

    # Setup clutter
    clutter_func_arg = None
    if rf_params.get("clutter_enable"):
        _cv = rf_params.get("clutter_values")
        _cf = rf_params.get("clutter_fallback")
        clutter_func_arg = lambda lat, lon: clutter_loss_db(lat, lon, 0, loss_table=_cv, fallback_db=_cf)  # noqa: E731
        if bbox:
            set_active_bbox(bbox)

    sat_count = state.constellation_params.get("sats_per_plane", 0) * state.constellation_params.get("planes", 0) if state.constellation_params else len(state.satellites)
    log(f"Coverage: {n_steps} timesteps, {duration_h}h @ {step_s}s, {sat_count} sats")
    if bbox:
        log(f"  Bbox: {bbox}")

    # Pre-fetch all satellite positions from constellation engine (synthetic mode)
    if state.constellation_params is not None:
        timestep_isos = [
            (state.epoch + _dt.timedelta(seconds=i * step_s)).isoformat()
            for i in range(n_steps)
        ]
        p = state.constellation_params
        log("Fetching satellite positions from constellation engine...")
        precomputed = _constellation_positions_http(
            planes=p["planes"], sats_per_plane=p["sats_per_plane"],
            alt_km=p["alt_km"], inc_deg=p["inc_deg"],
            raan_spacing_deg=p["raan_spacing_deg"], phase_offset_deg=p["phase_offset_deg"],
            pattern=p["pattern"], epoch_iso=p["epoch_iso"],
            timesteps=timestep_isos,
        )
        if precomputed is None:
            raise RuntimeError(
                "Coverage requires the constellation engine (USE_ENGINE_HTTP=1)"
            )
        state.precomputed_positions = precomputed
        log(f"Positions fetched for {len(precomputed)} timesteps")

    timesteps: list[dict] = []
    for i in range(n_steps):
        sim_time = state.epoch + _dt.timedelta(seconds=i * step_s)
        ts = compute_coverage_timestep(
            state,
            sim_time,
            rf_params,
            analysis_params,
            bbox,
            clutter_func_arg,
        )
        timesteps.append(ts)
        pct = int((i + 1) / n_steps * 100)
        log(f"  Timestep {i + 1}/{n_steps} ({pct}%): {len(ts.get('grid', []))} grid points")

    write_coverage_grid_csv(timesteps, out_path)
    log(f"Coverage written to {out_path}")
    return out_path


def run_footprint(
    state: ConstellationState,
    config: dict,
    rf_params: dict,
    analysis_params: dict,
    output_dir: Path,
    progress_cb: ProgressCb = None,
) -> Path:
    """Run footprint analysis and write satellite_footprint.csv.

    Args:
        state: ConstellationState (must have satellites with Satrec).
        config: Full config dict.
        rf_params: Canonical RF params.
        analysis_params: Footprint-specific params.
        output_dir: Directory for output files.
        progress_cb: Optional progress callback.

    Returns:
        Path to the output CSV file.
    """
    log = progress_cb or _noop_progress
    out_path = output_dir / "satellite_footprint.csv"

    threshold_dbm = float(analysis_params.get("rx_power_threshold_dbm", -110))
    duration_h = float(analysis_params.get("duration_h", 0.25))
    step_s = float(analysis_params.get("step_s", 30))
    n_steps = max(1, int(duration_h * 3600 / step_s))

    sat_count = state.constellation_params.get("sats_per_plane", 0) * state.constellation_params.get("planes", 0) if state.constellation_params else len(state.satellites)
    log(f"Footprint: {n_steps} timesteps, {duration_h}h @ {step_s}s, {sat_count} sats, threshold {threshold_dbm} dBm")

    # Pre-fetch all satellite positions from constellation engine (synthetic mode)
    if state.constellation_params is not None:
        timestep_isos = [
            (state.epoch + _dt.timedelta(seconds=i * step_s)).isoformat()
            for i in range(n_steps)
        ]
        p = state.constellation_params
        precomputed = _constellation_positions_http(
            planes=p["planes"], sats_per_plane=p["sats_per_plane"],
            alt_km=p["alt_km"], inc_deg=p["inc_deg"],
            raan_spacing_deg=p["raan_spacing_deg"], phase_offset_deg=p["phase_offset_deg"],
            pattern=p["pattern"], epoch_iso=p["epoch_iso"],
            timesteps=timestep_isos,
        )
        if precomputed is None:
            raise RuntimeError(
                "Footprint requires the constellation engine (USE_ENGINE_HTTP=1)"
            )
        state.precomputed_positions = precomputed

    timesteps: list[dict] = []
    for i in range(n_steps):
        sim_time = state.epoch + _dt.timedelta(seconds=i * step_s)
        ts = compute_footprint_timestep(state, sim_time, rf_params, threshold_dbm)
        timesteps.append(ts)

        fp_count = sum(1 for fp in ts.get("footprints", []) if fp.get("has_footprint"))
        pct = int((i + 1) / n_steps * 100)
        log(f"  Timestep {i + 1}/{n_steps} ({pct}%): {fp_count} footprints")

    write_all_footprints_csv(timesteps, out_path)
    log(f"Footprint written to {out_path}")
    return out_path


def run_multibeam_cinr(
    state: ConstellationState,
    config: dict,
    rf_params: dict,
    analysis_params: dict,
    output_dir: Path,
    progress_cb: ProgressCb = None,
) -> Path:
    """Run multibeam CINR analysis and write multibeam_cinr.csv.

    Args:
        state: ConstellationState (must have satellites with Satrec — GEO).
        config: Full config dict.
        rf_params: Canonical RF params from parse_rf_params().
        analysis_params: Coverage-specific params with multibeam fields.
        output_dir: Directory for output files.
        progress_cb: Optional progress callback.

    Returns:
        Path to the output CSV file.
    """
    from csv_writers import write_multibeam_cinr_csv
    from multibeam_cinr_client import compute_multibeam_cinr_grid

    log = progress_cb or _noop_progress
    out_path = output_dir / "multibeam_cinr.csv"

    # Extract multibeam params
    beams = analysis_params.get("beams", [])
    freq_reuse_factor = int(analysis_params.get("freq_reuse_factor", 3))
    bandwidth_mhz = float(analysis_params.get("multibeam_bandwidth_mhz", 500.0))

    # Extract grid params
    center_lat = float(analysis_params.get("center_lat", analysis_params.get("lat", 0)))
    center_lon = float(analysis_params.get("center_lon", analysis_params.get("lon", 0)))
    span_km = float(analysis_params.get("side_length_km", 1000)) / 2.0
    step_km = float(analysis_params.get("granularity_km", 25))
    min_el_deg = float(analysis_params.get("min_el", 5))

    # Resolve bounding box from country preset
    bbox = resolve_bbox(analysis_params, progress_cb=log)

    # Setup clutter
    clutter_func = None
    if rf_params.get("clutter_enable"):
        _cv = rf_params.get("clutter_values")
        _cf = rf_params.get("clutter_fallback")
        clutter_func = lambda lat, lon: clutter_loss_db(lat, lon, 0, loss_table=_cv, fallback_db=_cf)  # noqa: E731
        if bbox:
            set_active_bbox(bbox)

    # Propagate — single timestep for GEO
    positions = propagate_with_velocity(state.satellites, state.epoch)
    if not positions:
        raise RuntimeError("No satellite positions after propagation")
    if len(positions) > 1:
        log(f"Warning: {len(positions)} sats found, using first for multibeam CINR")

    sat = positions[0]
    log(
        f"Multibeam CINR: {len(beams)} beams, FR{freq_reuse_factor}, "
        f"{bandwidth_mhz} MHz, sat at ({sat['lat']:.2f}, {sat['lon']:.2f}, {sat['alt_km']:.0f} km)"
    )

    # Build rf_kwargs excluding keys not accepted by compute_multibeam_cinr_grid
    _exclude_keys = {"clutter_enable", "clutter_values", "clutter_fallback", "atmospheric_mode", "availability_percent", "aperture_radius_wl"}
    rf_kwargs = {k: v for k, v in rf_params.items() if k not in _exclude_keys}

    grid, bounds = compute_multibeam_cinr_grid(
        sat_lat=sat["lat"],
        sat_lon=sat["lon"],
        sat_alt_km=sat["alt_km"],
        beams=beams,
        freq_reuse_factor=freq_reuse_factor,
        bandwidth_mhz=bandwidth_mhz,
        center_lat=center_lat,
        center_lon=center_lon,
        span_km=span_km,
        step_km=step_km,
        bbox=bbox,
        min_el_deg=min_el_deg,
        clutter_func=clutter_func,
        progress_callback=log,
        **rf_kwargs,
    )

    log(f"  Grid: {len(grid)} points computed")

    # Write CSV
    sat_info = {"lat": sat["lat"], "lon": sat["lon"], "alt_km": sat["alt_km"], "name": sat["name"]}
    timestamp_iso = state.epoch.isoformat()
    write_multibeam_cinr_csv(grid, timestamp_iso, sat_info, beams, freq_reuse_factor, bandwidth_mhz, out_path)

    log(f"Multibeam CINR written to {out_path}")
    return out_path


# ---------------------------------------------------------------------------
# Top-level orchestrator
# ---------------------------------------------------------------------------


def run_batch(
    config: dict,
    output_dir: Path,
    progress_cb: ProgressCb = None,
) -> Path:
    """Top-level CLI batch runner.

    Dispatches to the correct analysis runner based on config.

    Args:
        config: Full CLI config dict (loaded and validated).
        output_dir: Directory for output files (created if needed).
        progress_cb: Optional progress callback.

    Returns:
        Path to the primary output CSV file.
    """
    log = progress_cb or _noop_progress

    output_dir.mkdir(parents=True, exist_ok=True)

    analysis_mode, analysis_params = extract_analysis_params(config)
    rf_params = extract_rf_params(config)

    log(f"Analysis mode: {analysis_mode}")
    log(f"Constellation mode: {config['constellation']['mode']}")

    # Setup constellation
    state = setup_constellation(config, analysis_mode, progress_cb=log)

    # Dispatch to analysis runner
    if analysis_mode == "point":
        return run_point_analysis(
            state,
            config,
            rf_params,
            analysis_params,
            output_dir,
            progress_cb=log,
        )
    elif analysis_mode == "coverage":
        if analysis_params.get("multibeam_enabled"):
            return run_multibeam_cinr(
                state,
                config,
                rf_params,
                analysis_params,
                output_dir,
                progress_cb=log,
            )
        return run_coverage(
            state,
            config,
            rf_params,
            analysis_params,
            output_dir,
            progress_cb=log,
        )
    elif analysis_mode == "footprint":
        return run_footprint(
            state,
            config,
            rf_params,
            analysis_params,
            output_dir,
            progress_cb=log,
        )
    else:
        raise ValueError(f"Unknown analysis mode: {analysis_mode}")
