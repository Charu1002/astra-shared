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

from astra_shared.clutter_config import ClutterTally, build_clutter_envelope
from astra_shared.coverage_identity import canonical_coverage_sat_id
from astra_shared.earth_fixed_validation import EarthFixedRuntimeError
from astra_shared.geo_math import ecef_to_geodetic, geodetic_to_ecef, teme_state_to_ecef
from astra_shared.param_parsing import _get_float, _get_int
from sgp4.api import jday

from cli_config import (
    analysis_min_elevation,
    boundary_bbox,
    build_polygon_regions,
    extract_analysis_params,
    extract_constellation_params,
    extract_rf_params,
    multibeam_min_elevation,
    preset_label,
    rf_with_analysis_min_elevation,
    resolve_boundary,
    resolve_epoch,
)
from config_ui import GEO_PRESETS
from csv_writers import (
    build_multibeam_coverage_points,
    sanitize_point_csv_rows,
    write_all_footprints_csv,
    write_coverage_grid_csv,
    write_export_manifest,
    write_run_window,
)
from engine_client import constellation_build as _constellation_build_http
from engine_client import constellation_coverage_positions as _constellation_positions_http
from engine_client import constellation_geo_build as _constellation_geo_build_http
from engine_client import constellation_geo_positions as _constellation_geo_positions_http
from engine_client import constellation_live_build as _constellation_live_build_http
from engine_client import constellation_live_positions as _constellation_live_positions_http
from engine_client import radio_coverage as _radio_coverage_http
from engine_client import radio_footprint as _radio_footprint_http
from engine_client import radio_rf_log as _radio_rf_log_http
from polygon_geometry import filter_points_to_shape, filter_preset_csv_timesteps, preset_boundary_shape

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
    planes = _get_int(c_params, "num_planes", 6, min_val=1, max_val=5000)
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
            planes=planes,
            sats_per_plane=sats_per_plane,
            alt_km=alt_km,
            inc_deg=inc_deg,
            raan_spacing_deg=raan_spacing,
            phase_spacing_deg=phase_offset,
            duration_h=duration_h,
            step_s=step_s,
            epoch_iso=epoch.isoformat(),
            pattern=pattern,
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
            planes=planes,
            sats_per_plane=sats_per_plane,
            alt_km=alt_km,
            inc_deg=inc_deg,
            raan_spacing_deg=raan_spacing,
            phase_spacing_deg=phase_offset,
            duration_h=duration_h,
            step_s=step_s,
            epoch_iso=epoch.isoformat(),
            pattern=pattern,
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
        saved_source = saved_tles.get("source") or c_params.get("live_source") or c_params.get("source")
        exact_saved_set = saved_source in {"tle_list", "ids_names"}
        preloaded_tles = list(saved_tles["satellites"]) if exact_saved_set else saved_tles["satellites"][:max_sats]
        epoch_str = saved_tles.get("scenario_epoch")
        if epoch_str:
            try:
                epoch = _dt.datetime.fromisoformat(str(epoch_str).replace("Z", "+00:00"))
            except (ValueError, TypeError):
                pass
        log(f"Using {len(preloaded_tles)} saved TLEs (epoch {epoch_str})")

    def _fetch_live(ep: _dt.datetime) -> dict:
        result = _constellation_live_build_http(
            category_id=category_id,
            max_sats=max_sats,
            duration_h=duration_h,
            step_s=step_s,
            epoch_iso=ep.isoformat(),
            tle_source=tle_source,
        )
        if result is None:
            raise RuntimeError("Live constellation requires the constellation engine (USE_ENGINE_HTTP=1)")
        return result

    if analysis_mode == "point":
        result = _fetch_live(epoch)
        state.sat_payload = result["sat_payload"]
        state.start_iso = result["start_iso"]
        state.period_s = result["period_s"]
        log(f"Live point: {len(state.sat_payload)} sats, {duration_h}h @ {step_s}s")
    else:
        # coverage / footprint — positions fetched from CONST per run
        log(f"Live {analysis_mode}: positions via CONST engine (category {category_id})")
        state.constellation_params = {
            "mode": "live",
            "category_id": category_id,
            "max_sats": max_sats,
            "tle_source": tle_source,
        }

        # sat_payload via CONST engine
        result = _fetch_live(epoch)
        state.sat_payload = result["sat_payload"]
        state.start_iso = result["start_iso"]
        state.period_s = result["period_s"]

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
        x_m, y_m, z_m = geodetic_to_ecef(lat, lon, alt_km * 1000.0)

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
            result = _constellation_live_build_http(
                category_id=category,
                max_sats=max_sats,
                duration_h=duration_h,
                step_s=step_s,
                epoch_iso=epoch.isoformat(),
                tle_source="celestrak",
            )
            if result is None:
                raise RuntimeError("GEO constellation requires the constellation engine (USE_ENGINE_HTTP=1)")
            state.sat_payload = result["sat_payload"]
            state.start_iso = result["start_iso"]
            state.period_s = result["period_s"]
            log(f"GEO (CelesTrak) point: {len(state.sat_payload)} sats")
        else:
            log(f"GEO (CelesTrak) {analysis_mode}: positions via CONST engine (category {category})")
            state.constellation_params = {
                "mode": "live",
                "category_id": category,
                "max_sats": max_sats,
                "tle_source": "celestrak",
            }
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
            result = _constellation_geo_build_http(
                satellites=geo_sats,
                duration_h=duration_h,
                step_s=step_s,
                epoch_iso=epoch.isoformat(),
            )
            if result is None:
                raise RuntimeError("GEO constellation requires the constellation engine (USE_ENGINE_HTTP=1)")
            state.sat_payload = result["sat_payload"]
            state.start_iso = result["start_iso"]
            state.period_s = result["period_s"]
            log(f"GEO ({source}) point: {len(state.sat_payload)} sats")
        else:
            # coverage / footprint — store GEO params; positions fetched from CONST per run
            log(f"GEO ({source}) {analysis_mode}: {len(geo_sats)} sats via CONST engine")
            state.constellation_params = {
                "mode": "geo",
                "satellites": geo_sats,
                "epoch_iso": epoch.isoformat(),
            }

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

        # Earth-relative ECEF velocity (Issue #19): includes the -omega x r term.
        (xe, ye, ze), (vxe, vye, vze) = teme_state_to_ecef(r_teme, v_teme, jd + fr)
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


def _geo_client_sat_ids(satellites: list[dict]) -> list[str]:
    """Canonical ids of the configured GEO slots, as the GUI sends them."""
    return [
        canonical_coverage_sat_id(sat, source="geo", slot_index=i, order_index=i) for i, sat in enumerate(satellites)
    ]


def _geo_positions_with_canonical_ids(p: dict, timesteps: list[str]) -> dict | None:
    """Fetch GEO positions with client_sat_ids and give each row its canonical id.

    The GUI asks the constellation engine for GEO positions under the canonical id
    of each configured slot (spec of 20 Nov 2026, D15); the CLI does the same, so a
    CLI GEO run writes the same sat_id as the GUI. The row keeps its name, so the
    radio engine's sat_name stays the satellite name.

    Raises ValueError for an invalid configured id (spec 5.11), before any request.
    A duplicate configured id comes back from the engine as a RadioValidationError.
    A row whose client_sat_id is missing, foreign or repeated in a timestep raises
    RuntimeError. A response that leaves out a configured satellite at a requested
    time step, or the whole time step, raises EarthFixedRuntimeError
    ("coverage_propagation_failed"; spec 5.11, C-3), so the run never evaluates
    another satellite in place of the missing one. No file is written in any of
    these cases.
    """
    ids = _geo_client_sat_ids(p["satellites"])
    result = _constellation_geo_positions_http(
        satellites=p["satellites"],
        epoch_iso=p["epoch_iso"],
        timesteps=timesteps,
        client_sat_ids=ids,
    )
    if result is None:
        return None
    expected = set(ids)
    for ts_iso, rows in result.items():
        seen = set()
        for row in rows:
            client_id = str(row.get("client_sat_id") or "").strip()
            if client_id not in expected or client_id in seen:
                raise RuntimeError(
                    f"Constellation engine returned GEO row {client_id!r} at {ts_iso} "
                    "that does not match the configured satellites"
                )
            seen.add(client_id)
            row["canonical_sat_id"] = client_id
            row["id"] = client_id
    for ts_iso in timesteps:
        returned = {row["canonical_sat_id"] for row in result.get(ts_iso) or []}
        missing = [sat_id for sat_id in ids if sat_id not in returned]
        if missing:
            raise EarthFixedRuntimeError(
                "coverage_propagation_failed",
                detail=f"Constellation engine returned no position at {ts_iso} "
                f"for configured GEO satellites {missing}",
            )
    return result


# ---------------------------------------------------------------------------
# Per-timestep computation
# ---------------------------------------------------------------------------


def compute_coverage_timestep(
    state: ConstellationState,
    sim_time: _dt.datetime,
    rf_params: dict,
    analysis_params: dict,
    bbox: tuple[float, float, float, float] | None,
) -> dict:
    """Compute one coverage timestep.

    Args:
        state: ConstellationState with satellites.
        sim_time: Simulation datetime.
        rf_params: Canonical RF params from parse_rf_params().
        analysis_params: Analysis-mode-specific dict.
        bbox: Optional bounding box (min_lon, min_lat, max_lon, max_lat).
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
    min_el_deg = analysis_min_elevation(analysis_params.get("min_el"), "analysis.coverage.min_el")

    result = _radio_coverage_http(
        satellites=positions,
        rf_params=rf_params,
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
        raise RuntimeError("Coverage computation requires the radio engine (USE_ENGINE_HTTP=1)")
    grid, _bounds = result
    return {
        "time_iso": sim_time.isoformat(),
        "grid": grid,
        "clutter": getattr(result, "clutter", None),
        "clutter_counts": getattr(result, "clutter_counts", None),
    }


def compute_polygon_coverage_timestep(
    state: ConstellationState,
    sim_time: _dt.datetime,
    rf_params: dict,
    regions: list[dict],
    min_el_deg: float,
) -> dict:
    """Compute one polygon-AOI coverage timestep — the CLI-side counterpart
    of compute_coverage_timestep(), looping over every region's connected
    components (see cli_config.build_polygon_regions()) instead of a single
    rectangular AOI.

    One _radio_coverage_http() call per component (same call
    compute_coverage_timestep() makes for the rectangular case, just against
    that component's own tight bbox/center/step instead of the whole AOI), a
    region's components merged back into one grid, tagged with
    polygon_id/polygon_name, then clipped to the region's actual polygon
    shape via filter_points_to_shape() (boundary-inclusive, post-CODE-07) so
    the CSV only carries points genuinely inside the drawn/imported AOI, not
    every point in each component's enclosing rectangle.

    Returns:
        Dict with 'time_iso' and 'grid' keys (grid = every region's points,
        concatenated) — same shape compute_coverage_timestep() returns, so
        write_coverage_grid_csv() needs no changes.
    """
    if state.precomputed_positions is not None:
        positions = state.precomputed_positions.get(sim_time.isoformat(), [])
    else:
        positions = propagate_with_velocity(state.satellites, sim_time)
    if not positions:
        return {"time_iso": sim_time.isoformat(), "grid": []}

    flat_grid: list[dict] = []
    clutter_tally = ClutterTally()
    for region in regions:
        region_grid: list[dict] = []
        for comp in region["components"]:
            result = _radio_coverage_http(
                satellites=positions,
                rf_params=rf_params,
                center_lat=comp["center_lat"],
                center_lon=comp["center_lon"],
                span_km=500,  # ignored — bbox below takes precedence
                step_km=comp["step_km"],
                bbox=comp["bbox"],
                min_el_deg=min_el_deg,
                atmospheric_mode=rf_params.get("atmospheric_mode", "disable"),
                availability_percent=float(rf_params.get("availability_percent", 99.0)),
                aperture_radius_wl=float(rf_params.get("aperture_radius_wl", 10.0)),
            )
            if result is None:
                raise RuntimeError("Polygon coverage computation requires the radio engine (USE_ENGINE_HTTP=1)")
            grid, _bounds = result
            clutter_tally.merge(ClutterTally.from_dict(getattr(result, "clutter_counts", None)))
            for pt in grid:
                pt["polygon_id"] = region["id"]
                pt["polygon_name"] = region["name"]
                pt["effective_granularity_km"] = comp["step_km"]
            region_grid.extend(grid)
        flat_grid.extend(filter_points_to_shape(region_grid, region["parts"]))

    return {
        "time_iso": sim_time.isoformat(),
        "grid": flat_grid,
        "clutter": build_clutter_envelope(rf_params, clutter_tally),
        "clutter_counts": clutter_tally.to_dict(),
    }


def aggregate_clutter_timesteps(rf_params: dict, timesteps: list[dict]) -> dict:
    tally = ClutterTally()
    notices = []
    seen_notice_codes = set()
    for timestep in timesteps:
        tally.merge(ClutterTally.from_dict(timestep.get("clutter_counts")))
        for notice in (timestep.get("clutter") or {}).get("notices", []):
            code = notice.get("code")
            if code not in seen_notice_codes:
                seen_notice_codes.add(code)
                notices.append(notice)
    envelope = build_clutter_envelope(rf_params, tally)
    for notice in notices:
        if notice.get("code") not in {item.get("code") for item in envelope.get("notices", [])}:
            envelope.setdefault("notices", []).append(notice)
    return envelope


def _log_clutter_notices(envelope: dict | None, log: ProgressCb = None) -> None:
    logger = log or _noop_progress
    for notice in (envelope or {}).get("notices", []):
        message = notice.get("message") or notice.get("code")
        if message:
            logger(f"  Clutter notice: {message}")


def _footprint_velocity_km_s(position: dict) -> dict:
    """Copy of a satellite state with its m/s velocity in km/s for Radio Footprint."""
    converted = dict(position)
    for key in ("vel_x", "vel_y", "vel_z"):
        if converted.get(key) is not None:
            converted[key] = float(converted[key]) / 1000.0
    return converted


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
    # These states carry velocity in m/s (SGP4 here, or the Constellation
    # engine); Radio's Footprint request takes km/s. Convert once, on copies.
    positions = [_footprint_velocity_km_s(p) for p in positions]

    # Footprint computation excludes atmospheric and PFD fields.  Keep the
    # versioned clutter keys so the radio-engine payload normalizer can reject
    # or accept the request through the same path as every other CLI mode.
    fp_rf = {
        k: v
        for k, v in rf_params.items()
        if k
        not in (
            "atmospheric_mode",
            "availability_percent",
            "compute_pfd",
            "pfd_limit_band",
            "pfd_ref_bw_hz",
            "pfd_l0_dbw_m2",
            "pfd_l25_dbw_m2",
            # Footprint has no elevation mask: its contour is the strict elevation > 0
            # horizon (plan 6.5). The saved aliases were parsed and validated; the
            # finite value is discarded here, as the web Footprint sends none.
            "min_elevation_deg",
            "min_el_deg",
        )
    }

    _fp_result = _radio_footprint_http(positions, fp_rf, threshold_dbm, sim_time.isoformat())
    if "error" in _fp_result:
        return {"timestamp": sim_time.isoformat(), "footprints": [], "error": _fp_result["error"]}

    return {
        "timestamp": sim_time.isoformat(),
        "footprints": _fp_result["footprints"],
        "clutter": _fp_result.get("clutter"),
        "clutter_counts": _fp_result.get("clutter_counts"),
    }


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
    min_el = analysis_min_elevation(analysis_params.get("min_el"), "analysis.point.min_el")

    if state.sat_payload is None:
        log("Error: No satellite payload for point analysis")
        return out_path

    log(f"Writing point analysis: {len(state.sat_payload)} sats, ground ({ground_lat}, {ground_lon}), min_el {min_el}°")

    _http_result = _radio_rf_log_http(state.sat_payload, ground_lat, ground_lon, rf_params)
    # The CLI does not write a run window: a window left by an earlier UI run in
    # this folder would describe a different CSV, so it goes before the rewrite
    # and the Access Report falls back to the data span (KD-ORB-2, as PH4-04).
    write_run_window(out_path, None)
    if "error" in _http_result:
        with out_path.open("w", encoding="utf-8") as _f:
            _f.write(_http_result["error"] + "\n")
            if _http_result.get("detail"):
                _f.write(_http_result["detail"] + "\n")
        # An error file describes no run, so any sidecar from a previous run must go:
        # a manifest beside a file it does not describe is believed (PH4-04).
        write_export_manifest(out_path, None)
        log(f"RF log error: {_http_result['error']}")
    else:
        import csv as _csv

        _log_clutter_notices(_http_result.get("clutter"), log)
        with out_path.open("w", newline="", encoding="utf-8") as _f:
            _w = _csv.writer(_f)
            _w.writerow(_http_result["columns"])
            _w.writerows(sanitize_point_csv_rows(_http_result["columns"], _http_result["rows"]))
        # The CSV is written directly here rather than through csv_writers, so the
        # sidecar has to be published explicitly. Without it a CLI export is
        # unidentified, and an enabled-mode run over a disabled-mode one would leave the
        # older sidecar claiming model: disabled beside the new file (PH4-04).
        write_export_manifest(
            out_path,
            aggregate_clutter_timesteps(
                rf_params,
                [
                    {
                        "clutter_counts": _http_result.get("clutter_counts"),
                        "clutter": _http_result.get("clutter"),
                    }
                ],
            ),
        )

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

    # Resolve the preset boundary once: its bbox drives the engine grid and its
    # shape filters the CSV rows to the inside of the boundary.
    boundary = resolve_boundary(analysis_params, progress_cb=log)
    bbox = boundary_bbox(boundary)

    sat_count = (
        state.constellation_params.get("sats_per_plane", 0) * state.constellation_params.get("planes", 0)
        if state.constellation_params
        else len(state.satellites)
    )
    log(f"Coverage: {n_steps} timesteps, {duration_h}h @ {step_s}s, {sat_count} sats")
    if bbox:
        log(f"  Bbox: {bbox}")

    # Pre-fetch all satellite positions from constellation engine
    if state.constellation_params is not None:
        timestep_isos = [(state.epoch + _dt.timedelta(seconds=i * step_s)).isoformat() for i in range(n_steps)]
        p = state.constellation_params
        log("Fetching satellite positions from constellation engine...")
        if p.get("mode") == "geo":
            precomputed = _geo_positions_with_canonical_ids(p, timestep_isos)
        elif p.get("mode") == "live":
            precomputed = _constellation_live_positions_http(
                category_id=p["category_id"],
                max_sats=p["max_sats"],
                tle_source=p.get("tle_source", "celestrak"),
                timesteps=timestep_isos,
            )
        else:
            precomputed = _constellation_positions_http(
                planes=p["planes"],
                sats_per_plane=p["sats_per_plane"],
                alt_km=p["alt_km"],
                inc_deg=p["inc_deg"],
                raan_spacing_deg=p["raan_spacing_deg"],
                phase_offset_deg=p["phase_offset_deg"],
                pattern=p["pattern"],
                epoch_iso=p["epoch_iso"],
                timesteps=timestep_isos,
            )
        if precomputed is None:
            raise RuntimeError("Coverage requires the constellation engine (USE_ENGINE_HTTP=1)")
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
        )
        timesteps.append(ts)
        pct = int((i + 1) / n_steps * 100)
        log(f"  Timestep {i + 1}/{n_steps} ({pct}%): {len(ts.get('grid', []))} grid points")

    # Clutter totals come from each timestep's clutter_counts (the engine's
    # tally over the computed grid), not from the rows, so filtering after
    # this leaves the sidecar as it was.
    clutter_envelope = aggregate_clutter_timesteps(rf_params, timesteps)
    rows = sum(len(ts.get("grid") or []) for ts in timesteps)
    if boundary is not None:
        timesteps, rows = filter_preset_csv_timesteps(
            timesteps,
            preset_boundary_shape(boundary),
            label=preset_label(analysis_params),
            step_km=float(analysis_params.get("granularity_km", 25)),
            warn=log,
        )
    write_coverage_grid_csv(timesteps, out_path, clutter=clutter_envelope)
    _log_clutter_notices(clutter_envelope, log)
    log(f"Coverage written to {out_path} ({rows:,} rows)")
    return out_path


def run_polygon_coverage(
    state: ConstellationState,
    config: dict,
    rf_params: dict,
    analysis_params: dict,
    output_dir: Path,
    progress_cb: ProgressCb = None,
) -> Path:
    """Run polygon-AOI coverage prediction and write coverage_grid.csv — the
    CLI-side counterpart of run_coverage(), used when
    analysis.coverage.polygon_files was configured (see
    cli_config._hydrate_polygon_files()).

    Args:
        state: ConstellationState (must have satellites with Satrec).
        config: Full config dict.
        rf_params: Canonical RF params.
        analysis_params: Coverage-specific params — must have "polygons"
            (hydrated by cli_config.load_config()).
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
    min_el_deg = analysis_min_elevation(analysis_params.get("min_el"), "analysis.coverage.min_el")

    regions, error = build_polygon_regions(analysis_params.get("polygons", []), progress_cb=log)
    if error:
        raise ValueError(error)

    sat_count = (
        state.constellation_params.get("sats_per_plane", 0) * state.constellation_params.get("planes", 0)
        if state.constellation_params
        else len(state.satellites)
    )
    log(
        f"Polygon coverage: {n_steps} timesteps, {duration_h}h @ {step_s}s, {sat_count} sats, {len(regions)} polygon(s)"
    )
    for region in regions:
        n_parts = len(region["components"])
        label = f"'{region['name']}'" + (f" ({n_parts} parts)" if n_parts > 1 else "")
        log(f"  {label}: step {region['step_km']:.2f} km")

    # Pre-fetch all satellite positions from constellation engine
    if state.constellation_params is not None:
        timestep_isos = [(state.epoch + _dt.timedelta(seconds=i * step_s)).isoformat() for i in range(n_steps)]
        p = state.constellation_params
        log("Fetching satellite positions from constellation engine...")
        if p.get("mode") == "geo":
            precomputed = _geo_positions_with_canonical_ids(p, timestep_isos)
        elif p.get("mode") == "live":
            precomputed = _constellation_live_positions_http(
                category_id=p["category_id"],
                max_sats=p["max_sats"],
                tle_source=p.get("tle_source", "celestrak"),
                timesteps=timestep_isos,
            )
        else:
            precomputed = _constellation_positions_http(
                planes=p["planes"],
                sats_per_plane=p["sats_per_plane"],
                alt_km=p["alt_km"],
                inc_deg=p["inc_deg"],
                raan_spacing_deg=p["raan_spacing_deg"],
                phase_offset_deg=p["phase_offset_deg"],
                pattern=p["pattern"],
                epoch_iso=p["epoch_iso"],
                timesteps=timestep_isos,
            )
        if precomputed is None:
            raise RuntimeError("Coverage requires the constellation engine (USE_ENGINE_HTTP=1)")
        state.precomputed_positions = precomputed
        log(f"Positions fetched for {len(precomputed)} timesteps")

    timesteps: list[dict] = []
    for i in range(n_steps):
        sim_time = state.epoch + _dt.timedelta(seconds=i * step_s)
        ts = compute_polygon_coverage_timestep(state, sim_time, rf_params, regions, min_el_deg)
        timesteps.append(ts)
        pct = int((i + 1) / n_steps * 100)
        log(f"  Timestep {i + 1}/{n_steps} ({pct}%): {len(ts.get('grid', []))} grid points")

    clutter_envelope = aggregate_clutter_timesteps(rf_params, timesteps)
    write_coverage_grid_csv(timesteps, out_path, clutter=clutter_envelope)
    _log_clutter_notices(clutter_envelope, log)
    log(f"Coverage written to {out_path}")
    return out_path


# GEO comsat live categories (CelesTrak ids, as in the UI's form-manager.js and
# engine_client.py). Their satellites sit at GEO distance, where the -110 dBm
# LEO default leaves no footprint at Ku/Ka with typical defaults.
_GEO_COMSAT_CATEGORY_IDS = {100, 101, 102, 103, 104}


def _cli_footprint_default_dbm(state: ConstellationState) -> float:
    """Default footprint threshold when the config does not set one."""
    if state.source == "geo":
        return -115.0
    if state.source == "live":
        try:
            category = int((state.constellation_params or {}).get("category_id"))
        except (TypeError, ValueError):
            category = None
        if category in _GEO_COMSAT_CATEGORY_IDS:
            return -115.0
    return -110.0


def _finite_or_none(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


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

    # A UI-saved project always carries a threshold; it records separately
    # whether the user chose it (rx_power_threshold_user_set). Honour that, as
    # the UI server does, so a re-run of a GEO project does not pin -110.
    saved_threshold = analysis_params.get("rx_power_threshold_dbm")
    if saved_threshold is None or analysis_params.get("rx_power_threshold_user_set") is False:
        threshold_dbm = _cli_footprint_default_dbm(state)
    else:
        threshold_dbm = float(saved_threshold)
    duration_h = float(analysis_params.get("duration_h", 0.25))
    step_s = float(analysis_params.get("step_s", 30))
    n_steps = max(1, int(duration_h * 3600 / step_s))

    sat_count = (
        state.constellation_params.get("sats_per_plane", 0) * state.constellation_params.get("planes", 0)
        if state.constellation_params
        else len(state.satellites)
    )
    log(f"Footprint: {n_steps} timesteps, {duration_h}h @ {step_s}s, {sat_count} sats, threshold {threshold_dbm} dBm")

    # Pre-fetch all satellite positions from constellation engine
    if state.constellation_params is not None:
        timestep_isos = [(state.epoch + _dt.timedelta(seconds=i * step_s)).isoformat() for i in range(n_steps)]
        p = state.constellation_params
        if p.get("mode") == "geo":
            precomputed = _constellation_geo_positions_http(
                satellites=p["satellites"],
                epoch_iso=p["epoch_iso"],
                timesteps=timestep_isos,
            )
        elif p.get("mode") == "live":
            precomputed = _constellation_live_positions_http(
                category_id=p["category_id"],
                max_sats=p["max_sats"],
                tle_source=p.get("tle_source", "celestrak"),
                timesteps=timestep_isos,
            )
        else:
            precomputed = _constellation_positions_http(
                planes=p["planes"],
                sats_per_plane=p["sats_per_plane"],
                alt_km=p["alt_km"],
                inc_deg=p["inc_deg"],
                raan_spacing_deg=p["raan_spacing_deg"],
                phase_offset_deg=p["phase_offset_deg"],
                pattern=p["pattern"],
                epoch_iso=p["epoch_iso"],
                timesteps=timestep_isos,
            )
        if precomputed is None:
            raise RuntimeError("Footprint requires the constellation engine (USE_ENGINE_HTTP=1)")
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
    all_footprints = [fp for ts in timesteps for fp in ts.get("footprints", [])]
    if all_footprints and not any(fp.get("has_footprint") for fp in all_footprints):
        powers = [_finite_or_none(fp.get("nadir_rx_power_dbm")) for fp in all_footprints]
        best = max((p for p in powers if p is not None), default=None)
        best_text = f" (best nadir {best:.2f} dBm)" if best is not None else ""
        log(
            f"Warning: no satellite reaches {threshold_dbm:.1f} dBm{best_text}; lower the threshold or raise EIRP / Rx gain"
        )
    _log_clutter_notices(aggregate_clutter_timesteps(rf_params, timesteps), log)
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
    """Run multibeam CINR analysis and write coverage_grid.csv (spec of 20 Nov 2026).

    The file has the coverage columns with the beam group (include_multibeam=True);
    sat_id is the satellite's canonical id (geo-slot-i for an unnamed GEO slot).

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
    from multibeam_cinr_client import compute_multibeam_cinr_grid

    log = progress_cb or _noop_progress
    out_path = output_dir / "coverage_grid.csv"

    # Extract multibeam params
    beams = analysis_params.get("beams", [])
    freq_reuse_factor = int(analysis_params.get("freq_reuse_factor", 3))
    bandwidth_mhz = float(analysis_params.get("multibeam_bandwidth_mhz", 500.0))

    # Extract grid params
    center_lat = float(analysis_params.get("center_lat", analysis_params.get("lat", 0)))
    center_lon = float(analysis_params.get("center_lon", analysis_params.get("lon", 0)))
    span_km = float(analysis_params.get("side_length_km", 1000)) / 2.0
    step_km = float(analysis_params.get("granularity_km", 25))
    min_el_deg = multibeam_min_elevation(analysis_params.get("min_el"))

    # Resolve the preset boundary once: bbox for the engine grid, shape for
    # the CSV rows.
    boundary = resolve_boundary(analysis_params, progress_cb=log)
    bbox = boundary_bbox(boundary)

    # Propagate — single timestep for GEO
    if state.constellation_params and state.constellation_params.get("mode") == "geo":
        p = state.constellation_params
        ts_iso = state.epoch.isoformat()
        geo_pos = _geo_positions_with_canonical_ids(p, [ts_iso])
        positions = (geo_pos or {}).get(ts_iso, [])
    else:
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
    _exclude_keys = {
        "rf_schema_version",
        "clutter_mode",
        "clutter_percentile",
        "atmospheric_mode",
        "availability_percent",
        "aperture_radius_wl",
        "bandwidth_hz",
        "pointing_mode",
        "assignment_rule",
        "max_steer_deg",
        "min_elevation_deg",
        "min_el_deg",
        "targets",
        # PFD checks are parser metadata; the multibeam wrapper receives the
        # individual PFD settings above, not this aggregate helper field.
        "pfd_checks",
    }
    rf_kwargs = {k: v for k, v in rf_params.items() if k not in _exclude_keys}

    result = compute_multibeam_cinr_grid(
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
        clutter_mode=rf_params.get("clutter_mode", "disabled"),
        clutter_percentile=rf_params.get("clutter_percentile"),
        progress_callback=log,
        **rf_kwargs,
    )
    grid, bounds = result

    _log_clutter_notices(getattr(result, "clutter", None), log)
    log(f"  Grid: {len(grid)} points computed")

    # Clip to the preset boundary first, then build writer copies of the clipped
    # points (the engine grid is not changed).
    csv_timesteps = [{"time_iso": state.epoch.isoformat(), "grid": grid}]
    rows = len(grid)
    if boundary is not None:
        csv_timesteps, rows = filter_preset_csv_timesteps(
            csv_timesteps,
            preset_boundary_shape(boundary),
            label=preset_label(analysis_params),
            step_km=step_km,
            warn=log,
        )
    sat_id = sat.get("canonical_sat_id") or str(sat.get("id") or "")
    csv_timesteps = [
        {
            **timestep,
            "grid": build_multibeam_coverage_points(
                timestep["grid"],
                sat_id=sat_id,
                sat_name=sat.get("name") or sat_id,
                sat=sat,
                min_el_deg=min_el_deg,
                additional_losses_db=float(rf_params.get("additional_losses_db") or 0.0),
                polarization_loss_db=float(rf_params.get("polarization_loss_db") or 0.0),
            ),
        }
        for timestep in csv_timesteps
    ]

    write_coverage_grid_csv(
        csv_timesteps,
        out_path,
        include_doppler=True,
        include_multibeam=True,
        clutter=aggregate_clutter_timesteps(
            rf_params,
            [
                {
                    "clutter_counts": getattr(result, "clutter_counts", None),
                    "clutter": getattr(result, "clutter", None),
                }
            ],
        ),
    )

    log(f"Coverage grid (multibeam) written to {out_path} ({rows:,} rows)")
    return out_path


# ---------------------------------------------------------------------------
# Top-level orchestrator
# ---------------------------------------------------------------------------


def _extract_cli_rf_params(
    config: dict,
    analysis_mode: str,
    log: ProgressCb,
) -> dict:
    """Parse UI-CLI RF parameters with the Analysis elevation mask applied.

    The RF copy whose ignored keys are logged is the one that is parsed.
    """
    rf, ignored = rf_with_analysis_min_elevation(config)
    for key in ignored:
        log(f"Ignoring rf.{key}; using analysis.{analysis_mode}.min_el.")
    return extract_rf_params(config, prepared_rf=rf)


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
    rf_params = _extract_cli_rf_params(config, analysis_mode, log)

    # N9: validate_config() already rejects multibeam_enabled + polygons
    # together, but run_batch() is a public function any caller (tests,
    # future code, a script that skips validate_config()) can invoke
    # directly against an unvalidated config -- without this, that
    # combination would silently take the multibeam branch below and just
    # never look at analysis_params["polygons"] at all, dropping the polygon
    # AOI with no error. Defense-in-depth: re-check here too, before paying
    # for constellation setup, not just at the dispatch point below.
    if analysis_mode == "coverage" and analysis_params.get("multibeam_enabled") and analysis_params.get("polygons"):
        raise ValueError(
            "analysis.coverage.polygon_files (polygon AOI) is not supported together with "
            "multibeam_enabled. Use lat/lon/side_length_km or country_preset for multibeam runs."
        )

    # Same defense-in-depth reasoning as the polygon+multibeam check above:
    # validate_config() already rejects an out-of-range granularity_km
    # (N4's fix), but run_batch() is directly callable, bypassing it. A
    # negative/zero value defeats coarsen_polygons_to_budget() (which sees a
    # 0 total and skips scaling) and makes refine_for_min_points() return
    # its 0.001 km floor immediately (the `while step > 0.001` loop never
    # executes for a non-positive step) — a 1-metre grid over the whole AOI,
    # for either the polygon or the rectangular/country-preset path (both
    # read this same config field). Bounds match validate_config()'s.
    if analysis_mode == "coverage":
        granularity_km = analysis_params.get("granularity_km")
        if granularity_km is not None:
            if not isinstance(granularity_km, (int, float)) or isinstance(granularity_km, bool):
                raise ValueError(
                    f"analysis.coverage.granularity_km must be a number (got {type(granularity_km).__name__})"
                )
            if not math.isfinite(granularity_km) or not (0.25 <= granularity_km <= 100.0):
                raise ValueError(
                    f"analysis.coverage.granularity_km must be between 0.25 and 100.0 km (got {granularity_km!r})"
                )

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
        if analysis_params.get("polygons"):
            return run_polygon_coverage(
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
