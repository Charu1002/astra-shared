"""Tests for the CLI subsystem (cli.py, cli_config.py, cli_engine.py).

Covers config validation, config loading with overrides, CLI error handling,
and integration batch runs for coverage and point analysis modes.
All tests use synthetic constellations (no network) and tmp_path for output.
"""

from __future__ import annotations

import csv
import copy
import datetime as _dt
import json
import math
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Ensure project root is importable
sys.path.insert(0, str(Path(__file__).parent.parent))

from multibeam_coverage_oracle import NEW_HEADER as MULTIBEAM_COVERAGE_HEADER

import cli_engine
from cli_config import extract_rf_params, load_config, validate_config
from csv_writers import export_manifest_path, write_export_manifest
from engine_client import GridResult, _rf_to_payload

ISS_L1 = "1 25544U 98067A   24168.55834491  .00016717  00000+0  30443-3 0  9998"
ISS_L2 = "2 25544  51.6416  16.4891 0005051 113.7533  12.0918 15.49515343457566"
HST_L1 = "1 20580U 90037B   24167.87008102  .00000100  00000+0  00000+0 0  9999"
HST_L2 = "2 20580  28.4691 108.8805 0002692 330.8029 153.5436  1.00272286124845"


# Expected CSV column lists (source of truth: csv_writers.py and orbit_propagation.py)
def _mock_coverage_http(satellites, rf_params, center_lat=0.0, center_lon=0.0, span_km=500.0, step_km=50.0, **kwargs):
    """Simple stub for cli_engine._radio_coverage_http."""
    sat = satellites[0] if satellites else {}
    points = [
        {
            "lat": center_lat,
            "lon": center_lon,
            "sat_id": sat.get("id", sat.get("name", "SAT")),
            "sat_lat": float(sat.get("lat", 0.0)),
            "sat_lon": float(sat.get("lon", 0.0)),
            "sat_alt": float(sat.get("alt_km", 550.0)),
            "distance_km": max(float(sat.get("alt_km", 550.0)), 550.0),
            "elevation_deg": 70.0,
            "azimuth_deg": 180.0,
            "off_axis_deg": 2.0,
            "fspl": 169.0,
            "pattern_db": -2.0,
            "clutter": 0.0,
            "rx": -95.0,
            "doppler_hz": 1000.0,
            "atm_total_db": 0.0,
            "atm_rain_db": 0.0,
            "atm_gas_db": 0.0,
            "atm_cloud_db": 0.0,
            "atm_scint_db": 0.0,
            "additional_losses_db": float(rf_params.get("additional_losses_db", 0.0)),
            "polarization_loss_db": float(rf_params.get("polarization_loss_db", 0.0)),
        }
    ]
    bounds = {
        "west": center_lon - 1.0,
        "south": center_lat - 1.0,
        "east": center_lon + 1.0,
        "north": center_lat + 1.0,
        "latSteps": 1,
        "lonSteps": 1,
    }
    return points, bounds


def _mock_constellation_geo_positions_http(satellites, epoch_iso, timesteps, **kwargs):
    """Stub for cli_engine._constellation_geo_positions_http.

    Like the constellation engine, it returns one row per configured satellite
    (a CLI GEO run stops when one is missing, spec 5.11) and echoes the caller's
    client_sat_ids as each row's client_sat_id, but only when the caller passes
    them (CLI GEO coverage since the canonical-id change); run_footprint still
    calls without them.
    """
    client_sat_ids = kwargs.get("client_sat_ids")
    rows = []
    for index, sat in enumerate(satellites or [{"lon": 83.0, "name": "GEO-1"}]):
        position = {
            "id": sat.get("name", "GEO-1"),
            "name": sat.get("name", "GEO-1"),
            "lat": 0.0,
            "lon": float(sat.get("lon", 83.0)),
            "alt_km": 35786.0,
            "vel_x": 0.0,
            "vel_y": 0.0,
            "vel_z": 0.0,
        }
        if client_sat_ids:
            position["client_sat_id"] = client_sat_ids[index]
        rows.append(position)
    return {timestep: [dict(row) for row in rows] for timestep in timesteps}


def test_cli_footprint_keeps_versioned_clutter_fields(monkeypatch):
    captured = {}
    envelope = {
        "model": "worldcover_p2108_p833",
        "rf_schema_version": 1,
        "percentile": 50.0,
        "notices": [{"code": "clutter.data_unavailable", "message": "1 of 1 clutter lookups had no data."}],
    }
    counts = {"total": 1, "data_unavailable": 1, "rasterio_unavailable": False}

    def fake_footprint(satellites, rf_params, rx_power_threshold_dbm, timestamp_iso):
        captured.update(rf_params)
        return {
            "footprints": [{"has_footprint": True}],
            "clutter": envelope,
            "clutter_counts": counts,
        }

    state = cli_engine.ConstellationState(
        epoch=_dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc),
        precomputed_positions={
            "2026-01-01T00:00:00+00:00": [{"id": "GEO", "lat": 0.0, "lon": 77.0, "alt_km": 35786.0}]
        },
    )
    rf_params = {
        "rf_schema_version": 1,
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": 50.0,
        "freq_hz": 12e9,
        "eirp_dbw": 70.0,
    }

    monkeypatch.setattr(cli_engine, "_radio_footprint_http", fake_footprint)

    result = cli_engine.compute_footprint_timestep(state, state.epoch, rf_params, -130.0)

    assert result["footprints"] == [{"has_footprint": True}]
    assert result["clutter"] == envelope
    assert result["clutter_counts"] == counts
    notices = cli_engine.aggregate_clutter_timesteps(rf_params, [result])["notices"]
    assert notices[0]["code"] == "clutter.data_unavailable"
    assert captured["rf_schema_version"] == 1
    assert captured["clutter_mode"] == "worldcover_p2108_p833"
    assert captured["clutter_percentile"] == 50.0


def test_cli_coverage_logs_clutter_notices(monkeypatch, tmp_path: Path):
    messages = []
    envelope = {
        "model": "worldcover_p2108_p833",
        "rf_schema_version": 1,
        "percentile": 50.0,
        "notices": [{"code": "clutter.data_unavailable", "message": "1 of 1 clutter lookups had no data."}],
    }
    counts = {"total": 1, "data_unavailable": 1, "rasterio_unavailable": False}

    def fake_coverage(*args, **kwargs):
        return GridResult([{"lat": 0.0, "lon": 77.0, "rx": -95.0}], {}, envelope, counts)

    monkeypatch.setattr(cli_engine, "_radio_coverage_http", fake_coverage)
    written: dict = {}

    def capture_write(timesteps, out_path, **kwargs):
        written["clutter"] = kwargs.get("clutter")

    monkeypatch.setattr(cli_engine, "write_coverage_grid_csv", capture_write)
    state = cli_engine.ConstellationState(
        epoch=_dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc),
        precomputed_positions={
            "2026-01-01T00:00:00+00:00": [{"id": "GEO", "lat": 0.0, "lon": 77.0, "alt_km": 35786.0}]
        },
    )
    rf_params = {
        "rf_schema_version": 1,
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": 50.0,
        "freq_hz": 12e9,
    }
    analysis_params = {"duration_h": 1 / 3600, "step_s": 1, "lat": 0.0, "lon": 77.0}

    cli_engine.run_coverage(state, {}, rf_params, analysis_params, tmp_path, progress_cb=messages.append)

    assert any("Clutter notice:" in msg for msg in messages)

    # The notice log is not the deliverable: the sidecar is. Pin that the envelope
    # reaches the writer, so a CLI export cannot go out unidentified (PH4-04).
    assert written["clutter"] is not None
    assert written["clutter"]["model"] == "worldcover_p2108_p833"
    assert written["clutter"]["percentile"] == 50.0
    notice = next(item for item in written["clutter"]["notices"] if item["code"] == "clutter.data_unavailable")
    assert (notice["count"], notice["total"]) == (1, 1)


def test_cli_point_analysis_logs_clutter_notices(monkeypatch, tmp_path: Path):
    messages = []
    envelope = {
        "model": "worldcover_p2108_p833",
        "rf_schema_version": 1,
        "percentile": 50.0,
        "notices": [{"code": "clutter.data_unavailable", "message": "1 of 1 clutter lookups had no data."}],
    }

    def fake_rf_log(*args, **kwargs):
        return {
            "columns": ["time_iso", "sat_id", "rx_dbm"],
            "rows": [["2026-01-01T00:00:00Z", "GEO", -95.0]],
            "clutter": envelope,
            "clutter_counts": {"total": 1, "data_unavailable": 1, "rasterio_unavailable": False},
        }

    monkeypatch.setattr(cli_engine, "_radio_rf_log_http", fake_rf_log)
    state = cli_engine.ConstellationState(
        epoch=_dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc),
        sat_payload=[{"id": "GEO", "lat": 0.0, "lon": 77.0, "alt_km": 35786.0}],
    )
    rf_params = {
        "rf_schema_version": 1,
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": 50.0,
        "freq_hz": 12e9,
    }
    analysis_params = {"lat": 0.0, "lon": 77.0, "min_el": 5.0}

    cli_engine.run_point_analysis(state, {}, rf_params, analysis_params, tmp_path, progress_cb=messages.append)

    assert any("Clutter notice:" in msg for msg in messages)


def test_cli_footprint_logs_clutter_notices(monkeypatch, tmp_path: Path):
    messages = []
    envelope = {
        "model": "worldcover_p2108_p833",
        "rf_schema_version": 1,
        "percentile": 50.0,
        "notices": [{"code": "clutter.test.interim", "message": "Interim clutter notice"}],
    }

    def fake_footprint(*args, **kwargs):
        return {
            "footprints": [{"has_footprint": True}],
            "clutter": envelope,
            "clutter_counts": {"total": 1, "data_unavailable": 0, "rasterio_unavailable": False},
        }

    monkeypatch.setattr(cli_engine, "_radio_footprint_http", fake_footprint)
    monkeypatch.setattr(cli_engine, "write_all_footprints_csv", lambda timesteps, out_path: None)
    state = cli_engine.ConstellationState(
        epoch=_dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc),
        precomputed_positions={
            "2026-01-01T00:00:00+00:00": [{"id": "GEO", "lat": 0.0, "lon": 77.0, "alt_km": 35786.0}]
        },
    )
    rf_params = {
        "rf_schema_version": 1,
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": 50.0,
        "freq_hz": 6e9,
    }
    analysis_params = {"duration_h": 1 / 3600, "step_s": 1, "rx_power_threshold_dbm": -110}

    cli_engine.run_footprint(state, {}, rf_params, analysis_params, tmp_path, progress_cb=messages.append)

    assert any("Clutter notice: Interim clutter notice" in msg for msg in messages)


def test_cli_multibeam_logs_clutter_notices(monkeypatch, tmp_path: Path):
    messages = []
    envelope = {
        "model": "worldcover_p2108_p833",
        "rf_schema_version": 1,
        "percentile": 50.0,
        "notices": [{"code": "clutter.data_unavailable", "message": "1 of 1 clutter lookups had no data."}],
    }

    def fake_multibeam(*args, **kwargs):
        return GridResult(
            [{"lat": 0.0, "lon": 77.0, "cinr_db": 12.0, "cn_db": 13.0}],
            {},
            envelope,
            {"total": 1, "data_unavailable": 1, "rasterio_unavailable": False},
        )

    monkeypatch.setattr("multibeam_cinr_client.compute_multibeam_cinr_grid", fake_multibeam)
    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", _mock_constellation_geo_positions_http)
    monkeypatch.setattr(cli_engine, "write_coverage_grid_csv", lambda *args, **kwargs: None)
    state = cli_engine.ConstellationState(
        epoch=_dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc),
        constellation_params={
            "mode": "geo",
            "satellites": [{"name": "GEO", "lon": 77.0}],
            "epoch_iso": "2026-01-01T00:00:00+00:00",
        },
    )
    rf_params = {
        "rf_schema_version": 1,
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": 50.0,
        "freq_hz": 12e9,
        "eirp_dbw": 70.0,
    }
    analysis_params = {
        "beams": [{"label": "B1", "target_lat": 0.0, "target_lon": 77.0, "freq_group": 1}],
        "freq_reuse_factor": 1,
        "lat": 0.0,
        "lon": 77.0,
        "side_length_km": 10.0,
        "granularity_km": 10.0,
    }

    cli_engine.run_multibeam_cinr(state, {}, rf_params, analysis_params, tmp_path, progress_cb=messages.append)

    assert any("Clutter notice:" in msg for msg in messages)


def _mock_constellation_build_http(
    planes,
    sats_per_plane,
    alt_km,
    inc_deg,
    raan_spacing_deg,
    phase_spacing_deg,
    duration_h,
    step_s,
    epoch_iso,
    pattern="delta",
    **kwargs,
):
    """Stub for cli_engine._constellation_build_http."""
    return {
        "period_s": 5760.0,
        "start_iso": epoch_iso,
        "sat_payload": [
            {
                "id": "PL-1-SAT-1",
                "base_raan_deg": 0.0,
                "positions": [
                    epoch_iso,
                    0.0,
                    0.0,
                    6928000.0,
                    0.0,
                    7500.0,
                    0.0,
                ],
            }
        ],
        "plane_meta": [{"base_raan_deg": 0.0}],
        "ring_series": [],
    }


def _mock_constellation_positions_http(
    planes, sats_per_plane, alt_km, inc_deg, raan_spacing_deg, phase_offset_deg, pattern, epoch_iso, timesteps, **kwargs
):
    """Stub for cli_engine._constellation_positions_http — returns one fake sat per timestep."""
    positions = [
        {
            "id": "PL-1-SAT-1",
            "name": "PL-1-SAT-1",
            "lat": 35.0,
            "lon": 120.0,
            "alt_km": alt_km,
            "vel_x": 7500.0,
            "vel_y": 0.0,
            "vel_z": 0.0,
        }
    ]
    return dict.fromkeys(timesteps, positions)


def _mock_multibeam_cinr_http(sat_lat, sat_lon, sat_alt_km, beams, rf_params, **kwargs):
    """Minimal stub for multibeam_cinr._radio_multibeam_cinr_http.

    Returns one point per beam with GEO-plausible CINR values.
    Co-frequency beams get non-zero interference; sole-group beams get i_dbm=-999.
    """
    if not beams:
        return [], {}
    freq_hz = float(rf_params.get("freq_hz", 12e9))
    slant_m = sat_alt_km * 1000.0
    fspl = 20 * math.log10(max(slant_m, 1.0)) + 20 * math.log10(freq_hz) - 147.55
    eirp = float(rf_params.get("eirp_dbw", 70.0))
    c_dbm = eirp - fspl + 30.0
    n_dbm = -130.0

    from collections import Counter

    fg_count = Counter(b.get("freq_group", 1) for b in beams)

    points = []
    for beam in beams:
        fg = beam.get("freq_group", 1)
        i_dbm = c_dbm - 20.0 if fg_count[fg] > 1 else -999.0
        if i_dbm != -999.0:
            i_lin = 10 ** (i_dbm / 10)
            n_lin = 10 ** (n_dbm / 10)
            cinr_db = c_dbm - 10 * math.log10(i_lin + n_lin)
        else:
            cinr_db = c_dbm - n_dbm
        points.append(
            {
                "lat": float(beam.get("target_lat", 0.0)),
                "lon": float(beam.get("target_lon", 0.0)),
                "serving_beam": beam.get("label", ""),
                "serving_freq_group": fg,
                "distance_km": sat_alt_km,
                "elevation_deg": 45.0,
                "azimuth_deg": 180.0,
                "off_axis_deg": 1.0,
                "fspl": fspl,
                "pattern_db": -2.0,
                "clutter": 0.0,
                "c_dbm": c_dbm,
                "i_dbm": i_dbm,
                "n_dbm": n_dbm,
                "cinr_db": cinr_db,
                "rx": c_dbm,
            }
        )
    bounds = {"west": 60.0, "south": 10.0, "east": 100.0, "north": 40.0}
    return points, bounds


COVERAGE_COLUMNS = [
    "timestamp",
    "sat_id",
    "sat_name",
    "grid_lat",
    "grid_lon",
    "sat_lat",
    "sat_lon",
    "sat_alt_km",
    "distance_km",
    "elevation_deg",
    "azimuth_deg",
    "off_axis_deg",
    "no_coverage_reason",  # issue #143: shared by both pointing modes
    "fspl_db",
    "pattern_db",
    "clutter_db",
    "clutter_class",
    "atm_total_db",
    "atm_rain_db",
    "atm_gas_db",
    "atm_cloud_db",
    "atm_scint_db",
    "additional_losses_db",
    "polarization_loss_db",
    "received_power_dbm",
    "cn0_db_hz",
    "cn_db",
    "g_over_t_db_per_k",
    "doppler_hz",
    "modulation",
    "eb_n0_db",
    "ber",
    "ber_coded",
    "symbol_rate_baud",
    "pfd_limit_band",
    "pfd_ref_bw_hz",
    "serving_sat_pfd_dbw_m2",
    "pfd_atm_dbw_m2",
    "pfd_ref_dbw_m2",
    "pfd_limit_dbw_m2",
    "pfd_margin_db",
    # N2 (2026-08-28): appended at the end, not inserted after "timestamp" —
    # see csv_writers.write_coverage_grid_csv()'s docstring.
    "polygon_id",
    "polygon_name",
    # V3-02 (2026-08-28): the step_km this row's polygon was actually
    # sampled at, which can differ from its requested granularity_km.
    "effective_granularity_km",
    "mcs_index",
    "peak_data_rate_bps",
]

POINT_COLUMNS = [
    "timestamp",
    "sat_id",
    "rank",
    "sat_lat_deg",
    "sat_lon_deg",
    "sat_alt_km",
    "elevation_deg",
    "distance_km",
    "azimuth_deg",
    "off_axis_deg",
    "fspl_db",
    "pattern_db",
    "clutter_db",
    "clutter_class",
    "additional_losses_db",
    "polarization_loss_db",
    "received_power_dbm",
    "cn0_db_hz",
    "cn_db",
    "g_over_t_db_per_k",
    "doppler_hz",
]


def _make_config(analysis_mode: str = "coverage") -> dict:
    """Build a minimal synthetic CLI config dict.

    Uses a fixed epoch for determinism, a tiny constellation (2×2),
    small grid, and short duration. Clutter and atmospheric disabled.

    Args:
        analysis_mode: 'coverage' or 'point'.

    Returns:
        Complete config dict ready for validate_config / run_batch.
    """
    config: dict = {
        "constellation": {
            "mode": "synthetic",
            "synthetic": {
                "num_planes": 2,
                "sats_per_plane": 2,
                "altitude_km": 550,
                "inclination_deg": 53,
                "raan_spacing": 180,
                "phase_offset": 0,
                "pattern": "delta",
                "epoch": "2025-01-15T12:00",
                "duration_h": 0.05,
                "step_s": 60,
            },
        },
        "rf": {
            "frequency_ghz": 12,
            "tx_power_dbw": 40,
            "tx_gain_dbi": 30,
            "eirp_dbw": 70,
            "rx_gain_dbi": 0,
            "beamwidth_deg": 4.5,
            "antenna_model": "gaussian",
            "rf_schema_version": 1,
            "clutter_mode": "disabled",
            "clutter_percentile": None,
            "additional_losses_db": 0,
            "polarization_loss_db": 0,
        },
        "analysis": {
            "mode": analysis_mode,
        },
    }

    if analysis_mode == "coverage":
        config["analysis"]["coverage"] = {
            "lat": 12.97,
            "lon": 77.59,
            "side_length_km": 100,
            "granularity_km": 50,
            "min_el": 10,
            "duration_h": 0.05,
            "step_s": 60,
        }
    elif analysis_mode == "point":
        config["analysis"]["point"] = {
            "lat": 12.97,
            "lon": 77.59,
            "min_el": 10,
        }

    return config


@pytest.mark.parametrize(
    ("analysis_mode", "analysis_min_el"),
    [("point", 10.0), ("coverage", 15.0)],
)
def test_cli_rf_params_use_analysis_min_elevation_in_engine_payload(
    analysis_mode: str,
    analysis_min_el: float,
):
    """Point and Coverage payloads use the Analysis minimum elevation."""
    config = _make_config(analysis_mode)
    config["analysis"][analysis_mode]["min_el"] = analysis_min_el
    analysis_mode, _analysis_params = cli_engine.extract_analysis_params(config)

    rf_params = cli_engine._extract_cli_rf_params(config, analysis_mode, lambda _message: None)

    assert _rf_to_payload(rf_params)["min_elevation_deg"] == analysis_min_el


def test_cli_rf_params_ignore_legacy_rf_min_elevation_and_log_notice():
    """A legacy RF value cannot override Analysis minimum elevation."""
    config = _make_config("point")
    config["analysis"]["point"]["min_el"] = 10.0
    config["rf"]["min_elevation_deg"] = 20.0
    notices: list[str] = []
    analysis_mode, _analysis_params = cli_engine.extract_analysis_params(config)

    rf_params = cli_engine._extract_cli_rf_params(config, analysis_mode, notices.append)

    assert _rf_to_payload(rf_params)["min_elevation_deg"] == 10.0
    assert notices == ["Ignoring rf.min_elevation_deg; using analysis.point.min_el."]


def test_cli_rf_params_keep_point_default_when_analysis_min_elevation_is_missing():
    """Point retains its established 10-degree default without an Analysis value."""
    config = _make_config("point")
    del config["analysis"]["point"]["min_el"]
    config["rf"]["min_elevation_deg"] = 20.0
    notices: list[str] = []
    analysis_mode, _analysis_params = cli_engine.extract_analysis_params(config)

    rf_params = cli_engine._extract_cli_rf_params(config, analysis_mode, notices.append)

    assert _rf_to_payload(rf_params)["min_elevation_deg"] == 10.0
    assert notices == ["Ignoring rf.min_elevation_deg; using analysis.point.min_el."]


def test_cli_rf_params_use_analysis_min_elevation_for_earth_fixed_point():
    """Earth-Fixed Point runs use the same Analysis minimum elevation rule."""
    config = _make_config("point")
    config["analysis"]["point"]["min_el"] = 20.0
    config["rf"].update(
        {
            "pointing_mode": "earth_fixed",
            "min_elevation_deg": 5.0,
            "targets": [{"target_lat": 12.97, "target_lon": 77.59}],
        }
    )
    analysis_mode, _analysis_params = cli_engine.extract_analysis_params(config)

    rf_params = cli_engine._extract_cli_rf_params(config, analysis_mode, lambda _message: None)

    assert _rf_to_payload(rf_params)["min_elevation_deg"] == 20.0


@pytest.mark.parametrize("analysis_mode", ["point", "coverage"])
@pytest.mark.parametrize("value", [95, -0.1, float("nan"), True, "abc", "  "])
def test_validate_config_rejects_invalid_active_analysis_minimum_elevation(analysis_mode: str, value):
    """The active CLI Analysis mask is rejected before parsing can clamp it."""
    config = _make_config(analysis_mode)
    config["analysis"][analysis_mode]["min_el"] = value

    errors = validate_config(config)

    assert any(f"analysis.{analysis_mode}.min_el" in error for error in errors), errors


@pytest.mark.parametrize("analysis_mode", ["point", "coverage"])
def test_validate_config_ignores_invalid_inactive_analysis_minimum_elevation(analysis_mode: str):
    """A stale inactive Analysis section cannot block the selected mode."""
    config = _make_config(analysis_mode)
    inactive_mode = "coverage" if analysis_mode == "point" else "point"
    config["analysis"][inactive_mode] = {"min_el": 95}

    errors = validate_config(config)

    assert not any(f"analysis.{inactive_mode}.min_el" in error for error in errors), errors


@pytest.mark.parametrize("analysis_mode", ["point", "coverage"])
@pytest.mark.parametrize("value", [0, 90])
def test_validate_config_accepts_active_analysis_minimum_elevation_boundaries(analysis_mode: str, value):
    """Both endpoints of the active Analysis mask range remain valid."""
    config = _make_config(analysis_mode)
    config["analysis"][analysis_mode]["min_el"] = value

    errors = validate_config(config)
    rf_params = extract_rf_params(config)

    assert not any(f"analysis.{analysis_mode}.min_el" in error for error in errors), errors
    assert rf_params["min_elevation_deg"] == float(value)


@pytest.mark.parametrize("analysis_mode, value", [("point", None), ("point", ""), ("coverage", None), ("coverage", "")])
def test_extract_rf_params_uses_ten_degree_default_for_blank_analysis_minimum_elevation(analysis_mode: str, value):
    """Missing or blank active Analysis masks resolve to the common 10° default."""
    config = _make_config(analysis_mode)
    config["analysis"][analysis_mode]["min_el"] = value

    rf_params = extract_rf_params(config)

    assert rf_params["min_elevation_deg"] == 10.0


# ---------------------------------------------------------------------------
# Class 1: Config validation and loading
# ---------------------------------------------------------------------------


class TestCliConfig:
    """Fast tests for validate_config() and load_config()."""

    def test_validate_config_valid_and_invalid(self):
        """validate_config returns empty list for valid config,
        and descriptive errors for various invalid configs."""

        # Valid config → no errors
        cfg = _make_config("coverage")
        errors = validate_config(cfg)
        assert errors == [], f"Expected no errors, got: {errors}"

        # Missing 'constellation' section
        cfg_no_const = _make_config("coverage")
        del cfg_no_const["constellation"]
        errors = validate_config(cfg_no_const)
        assert len(errors) > 0
        assert any("constellation" in e.lower() for e in errors)

        # Invalid constellation mode
        cfg_bad_mode = _make_config("coverage")
        cfg_bad_mode["constellation"]["mode"] = "bogus"
        errors = validate_config(cfg_bad_mode)
        assert len(errors) > 0
        assert any("bogus" in e or "mode" in e.lower() for e in errors)

        # Coverage mode but missing coverage section
        cfg_no_cov = _make_config("coverage")
        del cfg_no_cov["analysis"]["coverage"]
        errors = validate_config(cfg_no_cov)
        assert len(errors) > 0
        assert any("coverage" in e.lower() for e in errors)

    def test_validate_config_rejects_negative_granularity_km(self):
        # N4: a negative value used to sail straight through validation (it's
        # truthy) and defeat the MAX_GRID_POINTS safety budget downstream —
        # estimate_point_count() treats step<=0 as 0 points, so
        # coarsen_polygons_to_budget() sees nothing to coarsen and
        # refine_for_min_points() floors out at a 1-metre grid.
        cfg = _make_config("coverage")
        cfg["analysis"]["coverage"]["granularity_km"] = -5
        errors = validate_config(cfg)
        assert any("granularity_km" in e for e in errors), errors

    def test_validate_config_rejects_out_of_range_granularity_km(self):
        cfg = _make_config("coverage")
        cfg["analysis"]["coverage"]["granularity_km"] = 500
        errors = validate_config(cfg)
        assert any("granularity_km" in e for e in errors), errors

    def test_validate_config_accepts_granularity_km_within_gui_range(self):
        # Matches the GUI's own general coverage field range
        # (satellite_planner.py: min_val=0.25, max_val=100.0) -- confirms
        # this isn't accidentally using polygon_geometry's tighter
        # per-polygon manual-entry ceiling (0.25-25).
        cfg = _make_config("coverage")
        cfg["analysis"]["coverage"]["granularity_km"] = 100.0
        errors = validate_config(cfg)
        assert errors == [], f"Expected no errors, got: {errors}"

    def test_load_config_with_overrides(self, tmp_path: Path):
        """load_config applies dotted-path overrides with auto-casting."""

        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_make_config("coverage")), encoding="utf-8")

        config = load_config(
            str(cfg_path),
            overrides=["rf.frequency_ghz=14", "analysis.mode=point"],
        )

        # int auto-cast
        assert config["rf"]["frequency_ghz"] == 14
        assert isinstance(config["rf"]["frequency_ghz"], int)

        # string preserved
        assert config["analysis"]["mode"] == "point"

        # untouched fields
        assert config["rf"]["beamwidth_deg"] == 4.5
        assert config["constellation"]["mode"] == "synthetic"

        # malformed override raises ValueError
        with pytest.raises(ValueError, match="missing '='"):
            load_config(str(cfg_path), overrides=["no_equals_sign"])

    def test_validate_config_rejects_invalid_cn_rf_params(self):
        cfg = _make_config("coverage")

        cfg["rf"]["system_noise_temp_k"] = 5
        errors = validate_config(cfg)
        assert any("system_noise_temp_k" in e for e in errors)

        cfg = _make_config("coverage")
        cfg["rf"]["system_noise_temp_k"] = 10001
        errors = validate_config(cfg)
        assert any("system_noise_temp_k" in e for e in errors)

        cfg = _make_config("coverage")
        cfg["rf"]["bandwidth_hz"] = -1
        errors = validate_config(cfg)
        assert any("bandwidth_hz" in e for e in errors)

    def test_validate_config_reports_each_rf_error_once_with_a_message(self):
        """CLI validation must not expose raw parser codes or duplicate fields."""
        cfg = _make_config("coverage")
        cfg["rf"]["bandwidth_hz"] = -1
        cfg["rf"]["modulation"] = "not-a-modulation"

        errors = validate_config(cfg)

        assert errors == [
            "rf.bandwidth_hz: Bandwidth must be a positive finite number.",
            "rf.modulation: Modulation must be one of BPSK, QPSK, OQPSK, 8PSK, 16QAM, 64QAM or 256QAM.",
        ]

    def test_validate_config_allows_blank_bandwidth(self):
        cfg = _make_config("coverage")
        cfg["rf"]["system_noise_temp_k"] = 290
        cfg["rf"]["bandwidth_hz"] = None
        assert validate_config(cfg) == []


# ---------------------------------------------------------------------------
# Class 2: CLI runner error handling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_mode", [[], {}, ["point"], {"x": 1}])
def test_validate_config_reports_non_string_analysis_mode(bad_mode):
    """A list or object mode gets the mode message, not a TypeError (review 135-I)."""
    config = _make_config("point")
    config["analysis"]["mode"] = bad_mode

    errors = validate_config(config)

    assert any(error.startswith("analysis.mode must be one of") for error in errors), errors


@pytest.mark.parametrize("analysis_mode", ["point", "coverage"])
@pytest.mark.parametrize("bad_section", ["bad", 5, True, ["x"]])
def test_validate_config_reports_non_object_analysis_section(analysis_mode, bad_section):
    """A non-empty non-object section is named, not an AttributeError (135-I)."""
    config = _make_config(analysis_mode)
    config["analysis"][analysis_mode] = bad_section

    errors = validate_config(config)

    assert f"analysis.{analysis_mode} must be an object (got {type(bad_section).__name__})" in errors, errors


@pytest.mark.parametrize("analysis_mode", ["point", "coverage"])
@pytest.mark.parametrize("empty_section", [None, [], {}, 0, False, ""])
def test_validate_config_keeps_falsy_analysis_section_as_defaults(analysis_mode, empty_section):
    """A falsy Point or Coverage section still means the defaults."""
    config = _make_config(analysis_mode)
    config["analysis"][analysis_mode] = empty_section

    assert validate_config(config) == []


@pytest.mark.parametrize("bad_section", ["bad", 5, True, ["x"]])
def test_normalize_config_geo_multibeam_copy_skips_a_non_object_coverage_section(bad_section):
    """normalize_config's multibeam copy must not raise before validate_config names the section."""
    from cli_config import normalize_config

    config = _make_config("coverage")
    config["constellation"]["geo"] = {"multibeam_enabled": True, "multibeam_bandwidth_mhz": 10}
    config["analysis"]["coverage"] = bad_section

    normalize_config(config)

    assert config["analysis"]["coverage"] == bad_section
    assert f"analysis.coverage must be an object (got {type(bad_section).__name__})" in validate_config(config)


@pytest.mark.parametrize("key", ["point", "coverage"])
@pytest.mark.parametrize("value", [None, [], 0, False, ""])
def test_normalize_config_stores_empty_analysis_sections_as_objects(key, value):
    from cli_config import normalize_config

    config = _make_config("point")
    config["analysis"][key] = value
    normalize_config(config)
    assert config["analysis"][key] == {}


@pytest.mark.parametrize("value", [[], 0])
def test_normalize_empty_coverage_copies_geo_multibeam_settings(value):
    from cli_config import normalize_config

    config = _make_multibeam_config()
    config["constellation"]["geo"]["multibeam_enabled"] = True
    config["analysis"]["coverage"] = value
    normalize_config(config)
    assert config["analysis"]["coverage"]["multibeam_enabled"] is True


def test_point_multibeam_flag_does_not_override_point_elevation():
    config = _make_config("point")
    config["analysis"]["point"].update(min_el=23, multibeam_enabled=True)
    config["rf"]["min_elevation_deg"] = 40
    notices = []
    rf = cli_engine._extract_cli_rf_params(config, "point", notices.append)
    assert _rf_to_payload(rf)["min_elevation_deg"] == 23
    assert notices == ["Ignoring rf.min_elevation_deg; using analysis.point.min_el."]


def test_extract_cli_rf_params_parses_the_rf_copy_it_logs():
    """The batch helper builds the Analysis RF copy once (review 135-J)."""
    import cli_config

    config = _make_config("point")
    config["analysis"]["point"]["min_el"] = 12.0
    config["rf"]["min_el_deg"] = 30.0
    calls: list[dict] = []
    real = cli_config.rf_with_analysis_min_elevation

    def counting(cfg):
        calls.append(cfg)
        return real(cfg)

    notices: list[str] = []
    analysis_mode, _analysis_params = cli_engine.extract_analysis_params(config)
    with (
        patch("cli_config.rf_with_analysis_min_elevation", side_effect=counting),
        patch("cli_engine.rf_with_analysis_min_elevation", side_effect=counting),
    ):
        rf_params = cli_engine._extract_cli_rf_params(config, analysis_mode, notices.append)

    assert len(calls) == 1
    assert notices == ["Ignoring rf.min_el_deg; using analysis.point.min_el."]
    assert _rf_to_payload(rf_params)["min_elevation_deg"] == 12.0


def test_extract_rf_params_uses_a_prepared_rf_copy():
    """extract_rf_params parses the prepared copy it is given."""
    config = _make_config("point")
    config["analysis"]["point"]["min_el"] = 12.0
    prepared = {**config["rf"], "min_elevation_deg": 33.0}

    assert _rf_to_payload(extract_rf_params(config, prepared_rf=prepared))["min_elevation_deg"] == 33.0
    assert _rf_to_payload(extract_rf_params(config))["min_elevation_deg"] == 12.0


class TestCliRunner:
    """Tests for the Click CLI entry point error paths."""

    @pytest.mark.parametrize("legacy_value", [95, "bad"])
    def test_satplan_run_earth_fixed_ignores_invalid_legacy_analysis_mask(self, tmp_path: Path, legacy_value):
        """The real CLI ignores old RF masks but still sends the valid Analysis mask."""
        from click.testing import CliRunner

        from cli import satplan

        config = _make_config("point")
        config["analysis"]["point"]["min_el"] = 20
        config["rf"].update(
            {
                "pointing_mode": "earth_fixed",
                "targets_json": json.dumps([{"target_id": "T1", "target_lat": 12.97, "target_lon": 77.59}]),
                "min_elevation_deg": legacy_value,
            }
        )
        config_path = tmp_path / "earth-fixed.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        captured: list[float] = []

        def capture_point(_satellites, _lat, _lon, rf_params):
            captured.append(_rf_to_payload(rf_params)["min_elevation_deg"])
            return {"columns": [], "rows": []}

        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._radio_rf_log_http", side_effect=capture_point),
        ):
            result = CliRunner().invoke(satplan, ["run", str(config_path), "--output-dir", str(tmp_path / "out")])

        output = result.output + (result.stderr or "")
        assert result.exit_code == 0, output
        assert captured == [20.0]
        assert "Ignoring rf.min_elevation_deg" in output

    def test_project_import_reports_invalid_active_point_analysis_mask(self):
        """Import rejects an invalid active Point mask, like an invalid multibeam mask."""
        import satellite_planner

        config = _make_config("point")
        config["analysis"]["point"]["min_el"] = 95

        errors = satellite_planner._import_validation_errors(config)

        assert any("analysis.point.min_el" in error for error in errors), errors

    @pytest.mark.parametrize(
        ("change", "expected"),
        [
            ({"mode": []}, "analysis.mode must be one of"),
            ({"mode": {}}, "analysis.mode must be one of"),
            ({"point": "bad"}, "analysis.point must be an object (got str)"),
            ({"mode": "coverage", "coverage": "bad"}, "analysis.coverage must be an object (got str)"),
        ],
    )
    def test_project_import_reports_malformed_analysis_section(self, change, expected):
        """Import gets a named message for a malformed mode or section, not an exception (135-I)."""
        import satellite_planner

        config = _make_config("point")
        config["analysis"].update(change)

        errors = satellite_planner._import_validation_errors(config)

        assert any(error.startswith(expected) for error in errors), errors

    @pytest.mark.parametrize(
        ("analysis_min_el", "rf_overrides", "expected_field"),
        [
            (20, {"min_elevation_deg": 95, "max_steer_deg": 95}, "max_steer"),
            (95, {}, "analysis.point.min_el"),
        ],
    )
    def test_satplan_run_keeps_unrelated_rf_and_analysis_mask_errors(
        self, tmp_path: Path, analysis_min_el, rf_overrides, expected_field
    ):
        """Ignoring only the legacy mask never suppresses other invalid input."""
        from click.testing import CliRunner

        from cli import satplan

        config = _make_config("point")
        config["analysis"]["point"]["min_el"] = analysis_min_el
        config["rf"].update(
            {
                "pointing_mode": "earth_fixed",
                "targets_json": json.dumps([{"target_id": "T1", "target_lat": 12.97, "target_lon": 77.59}]),
                **rf_overrides,
            }
        )
        config_path = tmp_path / "invalid-earth-fixed.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")

        def fail_http(*_args, **_kwargs):
            raise AssertionError("invalid config must not make an engine request")

        with (
            patch("cli_engine._constellation_build_http", side_effect=fail_http),
            patch("cli_engine._constellation_positions_http", side_effect=fail_http),
            patch("cli_engine._radio_rf_log_http", side_effect=fail_http),
        ):
            result = CliRunner().invoke(satplan, ["run", str(config_path), "--output-dir", str(tmp_path / "out")])

        output = result.output + (result.stderr or "")
        assert result.exit_code == 1, output
        assert expected_field in output

    @pytest.mark.parametrize(
        ("change", "expected"),
        [
            ({"mode": []}, "analysis.mode must be one of"),
            ({"point": "bad"}, "analysis.point must be an object (got str)"),
            ({"mode": "coverage", "coverage": "bad"}, "analysis.coverage must be an object (got str)"),
        ],
    )
    def test_satplan_run_reports_malformed_analysis_section(self, tmp_path: Path, change, expected):
        """A malformed Analysis mode or section stops the run with its message, not a traceback."""
        from click.testing import CliRunner

        from cli import satplan

        config = _make_config("point")
        config["analysis"].update(change)
        config_path = tmp_path / "malformed-analysis.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")

        def fail_http(*_args, **_kwargs):
            raise AssertionError("invalid config must not make an engine request")

        with (
            patch("cli_engine._constellation_build_http", side_effect=fail_http),
            patch("cli_engine._constellation_positions_http", side_effect=fail_http),
            patch("cli_engine._radio_rf_log_http", side_effect=fail_http),
        ):
            result = CliRunner().invoke(satplan, ["run", str(config_path), "--output-dir", str(tmp_path / "out")])

        output = result.output + (result.stderr or "")
        assert result.exit_code == 1, output
        assert expected in output
        assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)

    def test_cli_error_handling(self, tmp_path: Path):
        """satplan run returns correct exit codes for various error cases."""

        from click.testing import CliRunner

        from cli import satplan

        runner = CliRunner()

        # Missing file → exit code 2 (Click's file-not-found for Path(exists=True))
        result = runner.invoke(satplan, ["run", "nonexistent_xyz.json"])
        assert result.exit_code == 2
        assert (
            "Error" in result.output
            or "error" in result.output.lower()
            or "Error" in (result.stderr or "")
            or "does not exist" in (result.output or "").lower()
        )

        # Invalid --mode override
        cfg_path = tmp_path / "valid.json"
        cfg_path.write_text(json.dumps(_make_config("coverage")), encoding="utf-8")
        result = runner.invoke(satplan, ["run", str(cfg_path), "--mode=bogus"])
        assert result.exit_code == 1
        assert "Invalid --mode" in (result.output + (result.stderr or ""))

        # Invalid config (missing rf section) → validation failure
        bad_cfg = _make_config("coverage")
        del bad_cfg["rf"]
        bad_path = tmp_path / "bad.json"
        bad_path.write_text(json.dumps(bad_cfg), encoding="utf-8")
        result = runner.invoke(satplan, ["run", str(bad_path)])
        assert result.exit_code == 1
        assert "validation failed" in (result.output + (result.stderr or "")).lower()

    def test_cli_prints_polygon_hydration_warnings(self, tmp_path: Path):
        # GAP-V4-05: the CLI used to silently perform self-intersection
        # repair / overlap-clipping with no message at all — confirms
        # cli.py actually prints load_config()'s hydration warnings, and
        # pops the key so it never reaches validate_config()/run_batch() as
        # a real config field. Paired with an unrelated validation failure
        # (missing rf section) so this stays a fast, engine-free test while
        # still observing the print happening before that failure.
        from click.testing import CliRunner

        from cli import satplan

        spike_square = {
            "type": "Feature",
            "properties": {"name": "Spiky"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[0, 0], [10, 0], [10, 10], [5, 10], [5, 10.001], [5.001, 10], [0, 10], [0, 0]]],
            },
        }
        (tmp_path / "spiky.geojson").write_text(json.dumps(spike_square), encoding="utf-8")

        cfg = _make_config("coverage")
        del cfg["rf"]  # forces a fast validation failure right after hydration
        cfg["analysis"]["coverage"]["polygon_files"] = ["spiky.geojson"]
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

        runner = CliRunner()
        result = runner.invoke(satplan, ["run", str(cfg_path)])

        assert "Polygon hydration warnings" in result.output
        assert "self-intersecting" in result.output.lower()
        assert "km²" in result.output
        assert result.exit_code == 1
        assert "validation failed" in (result.output + (result.stderr or "")).lower()


# ---------------------------------------------------------------------------
# Class 3: Integration batch runs
# ---------------------------------------------------------------------------


class TestCliBatchRun:
    """Integration tests that exercise the full computation stack
    (SGP4 → RF → CSV) via run_batch()."""

    @pytest.mark.parametrize(("analysis_mode", "analysis_min_el"), [("point", 12.0), ("coverage", 17.0)])
    def test_run_batch_captures_active_analysis_mask_and_ignores_legacy_aliases(
        self, tmp_path: Path, analysis_mode: str, analysis_min_el: float
    ):
        """The engine request, not a helper result, carries the active Analysis mask."""
        config = _make_config(analysis_mode)
        config["analysis"][analysis_mode]["min_el"] = analysis_min_el
        config["rf"].update({"min_elevation_deg": 20.0, "min_el_deg": 30.0})
        original_config = copy.deepcopy(config)
        captured: list[float] = []
        notices: list[str] = []

        def capture_point(_satellites, _lat, _lon, rf_params):
            captured.append(_rf_to_payload(rf_params)["min_elevation_deg"])
            return {"columns": [], "rows": []}

        def capture_coverage(*, rf_params, **_kwargs):
            captured.append(_rf_to_payload(rf_params)["min_elevation_deg"])
            return [], {}

        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._radio_rf_log_http", side_effect=capture_point),
            patch("cli_engine._radio_coverage_http", side_effect=capture_coverage),
        ):
            cli_engine.run_batch(config, tmp_path, progress_cb=notices.append)

        assert captured
        assert all(value == analysis_min_el for value in captured)
        assert config == original_config
        assert f"Ignoring rf.min_elevation_deg; using analysis.{analysis_mode}.min_el." in notices
        assert f"Ignoring rf.min_el_deg; using analysis.{analysis_mode}.min_el." in notices

    @pytest.mark.parametrize(("analysis_mode", "analysis_min_el"), [("point", 12.0), ("coverage", 17.0)])
    def test_run_batch_captures_active_analysis_mask_without_legacy_rf_key(
        self, tmp_path: Path, analysis_mode: str, analysis_min_el: float
    ):
        """A clean project sends its Analysis mask through the actual batch runner."""
        config = _make_config(analysis_mode)
        config["analysis"][analysis_mode]["min_el"] = analysis_min_el
        original_config = copy.deepcopy(config)
        captured: list[float] = []

        def capture_point(_satellites, _lat, _lon, rf_params):
            captured.append(_rf_to_payload(rf_params)["min_elevation_deg"])
            return {"columns": [], "rows": []}

        def capture_coverage(*, rf_params, **_kwargs):
            captured.append(_rf_to_payload(rf_params)["min_elevation_deg"])
            return [], {}

        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._radio_rf_log_http", side_effect=capture_point),
            patch("cli_engine._radio_coverage_http", side_effect=capture_coverage),
        ):
            cli_engine.run_batch(config, tmp_path)

        assert captured
        assert all(value == analysis_min_el for value in captured)
        assert config == original_config

    @pytest.mark.parametrize(
        ("analysis_mode", "analysis_min_el"), [("point", None), ("point", ""), ("coverage", None), ("coverage", "")]
    )
    def test_run_batch_defaults_blank_active_analysis_mask_to_ten_degrees(
        self, tmp_path: Path, analysis_mode: str, analysis_min_el: float | None | str
    ):
        """A blank active mask reaches the engine as the 10° default."""
        config = _make_config(analysis_mode)
        config["analysis"][analysis_mode]["min_el"] = analysis_min_el
        captured: list[float] = []

        def capture_point(_satellites, _lat, _lon, rf_params):
            captured.append(_rf_to_payload(rf_params)["min_elevation_deg"])
            return {"columns": [], "rows": []}

        def capture_coverage(*, rf_params, **_kwargs):
            captured.append(_rf_to_payload(rf_params)["min_elevation_deg"])
            return [], {}

        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._radio_rf_log_http", side_effect=capture_point),
            patch("cli_engine._radio_coverage_http", side_effect=capture_coverage),
        ):
            cli_engine.run_batch(config, tmp_path)

        assert captured
        assert all(value == 10.0 for value in captured)

    @pytest.mark.parametrize("analysis_mode", ["point", "coverage"])
    @pytest.mark.parametrize("empty_section", [None, [], 0, False, ""])
    def test_run_batch_runs_a_falsy_analysis_section_with_defaults(
        self, tmp_path: Path, analysis_mode: str, empty_section
    ):
        """A falsy Analysis section passes validation and runs with the 10° default (135-K)."""
        config = _make_config(analysis_mode)
        config["analysis"][analysis_mode] = empty_section
        assert validate_config(config) == []
        captured: list[float] = []

        def capture_point(_satellites, _lat, _lon, rf_params):
            captured.append(_rf_to_payload(rf_params)["min_elevation_deg"])
            return {"columns": [], "rows": []}

        def capture_coverage(*, rf_params, **_kwargs):
            captured.append(_rf_to_payload(rf_params)["min_elevation_deg"])
            return [], {}

        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._radio_rf_log_http", side_effect=capture_point),
            patch("cli_engine._radio_coverage_http", side_effect=capture_coverage),
        ):
            cli_engine.run_batch(config, tmp_path)

        assert captured
        assert all(value == 10.0 for value in captured)

    def test_synthetic_coverage_batch(self, tmp_path: Path):
        """Synthetic coverage produces a valid coverage_grid.csv."""

        from cli_engine import run_batch

        def _mock_coverage(satellites, rf_params, center_lat, center_lon, span_km, step_km, **kwargs):
            points = [
                {
                    "lat": center_lat,
                    "lon": center_lon,
                    "sat_id": satellites[0].get("id", "SAT0") if satellites else "SAT0",
                    "sat_lat": satellites[0].get("lat", 0.0) if satellites else 0.0,
                    "sat_lon": satellites[0].get("lon", 0.0) if satellites else 0.0,
                    "sat_alt": satellites[0].get("alt_km", 550.0) if satellites else 550.0,
                    "distance_km": 600.0,
                    "elevation_deg": 70.0,
                    "azimuth_deg": 180.0,
                    "off_axis_deg": 2.0,
                    "fspl": 169.0,
                    "pattern_db": -2.0,
                    "clutter": 0.0,
                    "rx": -95.0,
                    "doppler_hz": 1000.0,
                    "atm_total_db": 0.0,
                    "atm_rain_db": 0.0,
                    "atm_gas_db": 0.0,
                    "atm_cloud_db": 0.0,
                    "atm_scint_db": 0.0,
                    "additional_losses_db": 0.0,
                    "polarization_loss_db": 0.0,
                }
            ]
            bounds = {"west": -10.0, "south": -10.0, "east": 10.0, "north": 10.0, "latSteps": 1, "lonSteps": 1}
            return points, bounds

        config = _make_config("coverage")
        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._radio_coverage_http", side_effect=_mock_coverage),
        ):
            result_path = run_batch(config, tmp_path)

        assert result_path.exists()
        assert result_path.name == "coverage_grid.csv"

        with result_path.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            columns = reader.fieldnames
            assert columns is not None
            assert columns == COVERAGE_COLUMNS, (
                f"Column mismatch.\nExpected: {COVERAGE_COLUMNS}\nGot:      {list(columns)}"
            )

            rows = list(reader)

        assert len(rows) >= 1, "Expected at least 1 data row in coverage CSV"

        # Filter to rows with an actual serving satellite (grid points with
        # no visible sat get default zeros and sat_id "NO_VISIBLE_SAT").
        served_rows = [r for r in rows if r["sat_id"] != "NO_VISIBLE_SAT"]

        for row in served_rows:
            fspl = float(row["fspl_db"])
            assert fspl > 100, f"FSPL should be >100 dB for LEO, got {fspl}"

            elev = float(row["elevation_deg"])
            assert elev >= 0, f"Elevation should be ≥0°, got {elev}"

            alt = float(row["sat_alt_km"])
            assert alt > 400, f"Sat altitude should be >400 km, got {alt}"

            dist = float(row["distance_km"])
            assert dist > 0, f"Distance should be >0, got {dist}"

    def test_synthetic_point_analysis_batch(self, tmp_path: Path):
        """Synthetic point analysis produces a valid point_analysis.csv.

        Point analysis now routes entirely through the radio engine HTTP API
        (radio_rf_log). The engine client is mocked so this test validates the
        full pipeline — constellation setup, CSV write, column schema — without
        requiring a live engine.
        """
        from cli_engine import run_batch

        def _mock_rf_log(sat_payload, ground_lat, ground_lon, rf_params):
            rows = [
                [
                    "2025-01-15T12:00:00",
                    sat.get("id", str(i)),
                    1,
                    10.0,
                    80.0,
                    550.0,
                    45.0,
                    778.0,
                    180.0,
                    3.0,
                    169.0,
                    -2.0,
                    0.0,
                    0.0,
                    0.0,
                    -111.0,
                    1000.0,
                ]
                for i, sat in enumerate(sat_payload)
            ]
            return {"columns": list(POINT_COLUMNS), "rows": rows}

        config = _make_config("point")
        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._radio_rf_log_http", side_effect=_mock_rf_log),
        ):
            result_path = run_batch(config, tmp_path)

        assert result_path.exists()
        assert result_path.name == "point_analysis.csv"

        with result_path.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            columns = reader.fieldnames
            assert columns is not None
            assert columns == POINT_COLUMNS, f"Column mismatch.\nExpected: {POINT_COLUMNS}\nGot:      {list(columns)}"

            rows = list(reader)

        assert len(rows) >= 1, "Expected at least 1 row from mocked engine response"
        for row in rows:
            rank = int(row["rank"])
            assert rank >= 1, f"Rank should be ≥1, got {rank}"

            elev = float(row["elevation_deg"])
            assert elev >= 10, f"Elevation should be ≥ min_el (10°), got {elev}"

            rx = float(row["received_power_dbm"])
            assert math.isfinite(rx), f"Rx power should be finite, got {rx}"


# Expected CSV columns of a multibeam CINR run: coverage_grid.csv with the beam
# group (plan v6 Appendix A, an explicit 52-name literal in the oracle module).
MULTIBEAM_CINR_COLUMNS = MULTIBEAM_COVERAGE_HEADER


def _make_multibeam_config() -> dict:
    """Build a minimal GEO multibeam CINR config dict.

    Uses 1 manual GEO sat at 83°E, 3 beams (Mumbai/Delhi in group 1,
    Bangalore in group 2), FR2, 500 MHz, 500 km grid at 100 km step.

    Returns:
        Complete config dict ready for validate_config / run_batch.
    """
    return {
        "constellation": {
            "mode": "geo",
            "geo": {
                "source": "manual",
                "satellites": [{"lon": 83.0, "inc": 0.0, "name": "INSAT-4A"}],
                "epoch": "2025-01-15T12:00",
            },
        },
        "rf": {
            "frequency_ghz": 12,
            "tx_power_dbw": 40,
            "tx_gain_dbi": 30,
            "eirp_dbw": 70,
            "rx_gain_dbi": 0,
            "beamwidth_deg": 4.5,
            "antenna_model": "gaussian",
            "rf_schema_version": 1,
            "clutter_mode": "disabled",
            "clutter_percentile": None,
            "additional_losses_db": 0,
            "polarization_loss_db": 0,
        },
        "analysis": {
            "mode": "coverage",
            "coverage": {
                "multibeam_enabled": True,
                "multibeam_bandwidth_mhz": 500,
                "freq_reuse_factor": 2,
                "beams": [
                    {"target_lat": 19.08, "target_lon": 72.88, "label": "Mumbai", "freq_group": 1},
                    {"target_lat": 28.61, "target_lon": 77.21, "label": "Delhi", "freq_group": 1},
                    {"target_lat": 12.97, "target_lon": 77.59, "label": "Bangalore", "freq_group": 2},
                ],
                "center_lat": 20.0,
                "center_lon": 78.0,
                "side_length_km": 500,
                "granularity_km": 100,
                "min_el": 5,
            },
        },
    }


# ---------------------------------------------------------------------------
# Class 4: Multibeam CINR config validation
# ---------------------------------------------------------------------------


class TestCliMultibeamConfig:
    """Fast tests for multibeam CINR validation in validate_config()."""

    def test_valid_multibeam_config(self):
        """Valid multibeam config passes validation."""
        cfg = _make_multibeam_config()
        errors = validate_config(cfg)
        assert errors == [], f"Expected no errors, got: {errors}"

    def test_multibeam_requires_geo(self):
        """Multibeam with non-GEO constellation is rejected."""
        cfg = _make_multibeam_config()
        cfg["constellation"]["mode"] = "synthetic"
        cfg["constellation"]["synthetic"] = {
            "num_planes": 2,
            "sats_per_plane": 2,
            "altitude_km": 550,
            "inclination_deg": 53,
        }
        errors = validate_config(cfg)
        assert any("geo" in e.lower() for e in errors)

    def test_multibeam_requires_beams(self):
        """Multibeam with empty beams list is rejected."""
        cfg = _make_multibeam_config()
        cfg["analysis"]["coverage"]["beams"] = []
        errors = validate_config(cfg)
        assert any("beams" in e.lower() for e in errors)

    def test_beam_missing_fields(self):
        """Beam missing required fields is detected."""
        cfg = _make_multibeam_config()
        cfg["analysis"]["coverage"]["beams"] = [
            {"target_lat": 19.08, "label": "Incomplete"},  # missing target_lon, freq_group
        ]
        errors = validate_config(cfg)
        assert any("target_lon" in e for e in errors)
        assert any("freq_group" in e for e in errors)

    def test_invalid_freq_reuse_factor(self):
        """freq_reuse_factor outside 1-4 is rejected."""
        cfg = _make_multibeam_config()
        cfg["analysis"]["coverage"]["freq_reuse_factor"] = 5
        errors = validate_config(cfg)
        assert any("freq_reuse_factor" in e for e in errors)

    def test_invalid_bandwidth(self):
        """Zero bandwidth is rejected."""
        cfg = _make_multibeam_config()
        cfg["analysis"]["coverage"]["multibeam_bandwidth_mhz"] = 0
        errors = validate_config(cfg)
        assert any("bandwidth" in e.lower() for e in errors)

    @pytest.mark.parametrize("value", [True, "abc", float("nan"), 95, 90.5, -1, -0.5, "  ", [], {}])
    def test_multibeam_minimum_elevation_must_be_finite_and_in_range(self, value):
        cfg = _make_multibeam_config()
        cfg["analysis"]["coverage"]["min_el"] = value
        errors = validate_config(cfg)
        assert any("min_el" in error for error in errors)

    def test_multibeam_huge_minimum_elevation_is_rejected_with_a_short_message(self):
        """A 400-digit min_el takes the OverflowError branch; the message shows a capped value."""
        cfg = _make_multibeam_config()
        cfg["analysis"]["coverage"]["min_el"] = 10**400
        errors = [e for e in validate_config(cfg) if "min_el" in e]
        assert len(errors) == 1
        assert len(errors[0]) < 200, errors[0]
        assert "..." in errors[0]

    def test_multibeam_disabled_skips_validation(self):
        """multibeam_enabled=false skips all multibeam checks."""
        cfg = _make_multibeam_config()
        cfg["analysis"]["coverage"]["multibeam_enabled"] = False
        # Remove beams — should not trigger error when disabled
        del cfg["analysis"]["coverage"]["beams"]
        errors = validate_config(cfg)
        assert errors == [], f"Expected no errors when disabled, got: {errors}"


# ---------------------------------------------------------------------------
# Class 5: Multibeam CINR integration batch runs
# ---------------------------------------------------------------------------


class TestCliMultibeamBatchRun:
    """Integration tests for multibeam CINR via run_batch()."""

    def test_multibeam_real_rf_params_forward_explicit_values_once(self, tmp_path: Path):
        """The real parser must not duplicate explicitly forwarded multibeam keys."""
        from cli_engine import run_batch

        config = _make_multibeam_config()
        config["analysis"]["coverage"]["min_el"] = 17
        config["rf"].update(
            {
                "rf_schema_version": 2,
                "min_el_deg": 42,
                "clutter_mode": "worldcover_p2108_p833",
                "clutter_percentile": 73,
                "digital_link": True,
                "mcs_selection": "auto",
                "modulation": "16QAM",
                "code_rate": 0.75,
                "shannon_attenuation_factor": 0.73,
                "overhead_percent": 17,
            }
        )
        captured = {}

        def capture_multibeam_http(*args, **kwargs):
            captured.update(kwargs)
            return _mock_multibeam_cinr_http(*args, **kwargs)

        with (
            patch("cli_engine._constellation_geo_positions_http", side_effect=_mock_constellation_geo_positions_http),
            patch("multibeam_cinr_client._radio_multibeam_cinr_http", side_effect=capture_multibeam_http),
        ):
            result_path = run_batch(config, tmp_path)

        assert result_path.exists()
        assert captured["min_el_deg"] == 17.0
        assert captured["rf_params"]["clutter_mode"] == "worldcover_p2108_p833"
        assert captured["rf_params"]["clutter_percentile"] == 73.0
        assert captured["rf_params"]["digital_link"] is True
        assert captured["rf_params"]["mcs_selection"] == "auto"
        assert captured["rf_params"]["modulation"] == "16QAM"
        assert captured["rf_params"]["code_rate"] == 0.75
        assert captured["rf_params"]["shannon_attenuation_factor"] == 0.73
        assert captured["rf_params"]["overhead_percent"] == 17
        assert "data_rate_bps" not in captured["rf_params"]

    def test_multibeam_cli_defaults_empty_mask_to_ten_degrees(self, tmp_path: Path):
        """CLI null/empty mask follows the approved 10 degree default."""
        from cli_engine import run_batch

        config = _make_multibeam_config()
        config["analysis"]["coverage"]["min_el"] = ""
        captured = {}

        def capture_multibeam_http(*args, **kwargs):
            captured.update(kwargs)
            return _mock_multibeam_cinr_http(*args, **kwargs)

        with (
            patch("cli_engine._constellation_geo_positions_http", side_effect=_mock_constellation_geo_positions_http),
            patch("multibeam_cinr_client._radio_multibeam_cinr_http", side_effect=capture_multibeam_http),
        ):
            run_batch(config, tmp_path)

        assert captured["min_el_deg"] == 10.0

    def test_multibeam_cinr_produces_csv(self, tmp_path: Path):
        """Multibeam CINR produces a valid coverage_grid.csv and no multibeam_cinr.csv."""
        from cli_engine import run_batch

        config = _make_multibeam_config()
        with (
            patch("cli_engine._constellation_geo_positions_http", side_effect=_mock_constellation_geo_positions_http),
            patch("multibeam_cinr_client._radio_multibeam_cinr_http", side_effect=_mock_multibeam_cinr_http),
        ):
            result_path = run_batch(config, tmp_path)

        assert result_path.exists()
        assert result_path.name == "coverage_grid.csv"
        assert not (tmp_path / "multibeam_cinr.csv").exists()

        with result_path.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            columns = reader.fieldnames
            assert columns is not None
            assert columns == MULTIBEAM_CINR_COLUMNS, (
                f"Column mismatch.\nExpected: {MULTIBEAM_CINR_COLUMNS}\nGot:      {list(columns)}"
            )
            rows = list(reader)

        assert len(rows) >= 1, "Expected at least 1 data row in multibeam CSV"

    def test_multibeam_cinr_data_quality(self, tmp_path: Path):
        """Multibeam CINR values are physically plausible."""
        from cli_engine import run_batch

        config = _make_multibeam_config()
        with (
            patch("cli_engine._constellation_geo_positions_http", side_effect=_mock_constellation_geo_positions_http),
            patch("multibeam_cinr_client._radio_multibeam_cinr_http", side_effect=_mock_multibeam_cinr_http),
        ):
            result_path = run_batch(config, tmp_path)

        with result_path.open("r", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))

        beam_labels = {"Mumbai", "Delhi", "Bangalore"}
        freq_groups = {1, 2}

        for row in rows:
            n_dbm = float(row["n_dbm"])
            # N is written on every row, masked rows included
            assert math.isfinite(n_dbm), f"Bad N: {n_dbm}"

            if row["no_coverage_reason"]:
                # A masked row has no CINR and no placeholder
                assert row["cinr_db"] == "" and row["received_power_dbm"] == ""
                continue

            cinr = float(row["cinr_db"])
            rx = float(row["received_power_dbm"])
            fspl = float(row["fspl_db"])
            assert math.isfinite(cinr), f"Bad CINR: {cinr}"
            # C (received power) should be a plausible value (negative dBm for GEO)
            assert rx < 0, f"Received power should be negative for GEO, got {rx}"
            # GEO FSPL should be > 190 dB
            assert fspl > 190, f"GEO FSPL should be >190 dB, got {fspl}"

            # Serving beam should be one of the defined beams
            sb = row["serving_beam"]
            if sb:
                assert sb in beam_labels, f"Unknown serving beam: {sb}"

            # Freq group should be from our config
            fg = row["serving_freq_group"]
            if fg and fg != "0":
                assert int(fg) in freq_groups, f"Unknown freq group: {fg}"

    def test_multibeam_co_freq_interference(self, tmp_path: Path):
        """Co-frequency beams produce interference; sole-group beams don't."""
        from cli_engine import run_batch

        config = _make_multibeam_config()
        with (
            patch("cli_engine._constellation_geo_positions_http", side_effect=_mock_constellation_geo_positions_http),
            patch("multibeam_cinr_client._radio_multibeam_cinr_http", side_effect=_mock_multibeam_cinr_http),
        ):
            result_path = run_batch(config, tmp_path)

        with result_path.open("r", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))

        # Points served by Bangalore (sole group 2 member) should have no interference
        bangalore_rows = [r for r in rows if r["serving_beam"] == "Bangalore"]
        for row in bangalore_rows:
            assert row["i_dbm"] == "", f"Bangalore (sole group 2) should have an empty i_dbm, got {row['i_dbm']}"

        # Points served by Mumbai or Delhi (group 1, 2 members) should have interference
        group1_rows = [r for r in rows if r["serving_beam"] in ("Mumbai", "Delhi")]
        if group1_rows:
            has_interference = any(r["i_dbm"] != "" for r in group1_rows)
            assert has_interference, "Expected co-frequency interference for group 1 beams (Mumbai/Delhi)"


# ---------------------------------------------------------------------------
# Class 6: CLI ↔ GUI config compatibility
# ---------------------------------------------------------------------------


def _make_gui_autosave_config() -> dict:
    """Build a config dict matching what the GUI auto-save produces.

    Simulates the format emitted by collectFormData() in project-manager.js
    when running a GEO multibeam coverage analysis. Key differences from
    CLI canonical format:
    - Multibeam params in constellation.geo (not analysis.coverage)
    - GEO source may be "live" (instead of "celestrak")
    - Includes all constellation sections (synthetic, live, fixed, geo)

    Returns:
        A GUI-format config dict.
    """
    return {
        "constellation": {
            "mode": "geo",
            "synthetic": {
                "num_planes": 6,
                "sats_per_plane": 11,
                "altitude_km": 550,
                "inclination_deg": 53,
                "raan_spacing": 0,
                "phase_offset": 0,
                "pattern": "delta",
                "duration_h": 2,
                "step_s": 60,
                "epoch": "2025-01-15T12:00",
            },
            "live": {
                "constellation": 52,
                "tle_source": "celestrak",
                "max_sats": 200,
            },
            "fixed": {"lat": 0, "lon": 0, "alt_km": 35786},
            "geo": {
                "source": "manual",
                "satellites": [{"lon": 83.0, "inc": 0.0, "name": "INSAT-4A"}],
                "duration_h": 1,
                "step_s": 300,
                "multibeam_enabled": True,
                "multibeam_bandwidth_mhz": 500,
                "freq_reuse_factor": 2,
                "beams": [
                    {"target_lat": 19.08, "target_lon": 72.88, "label": "Mumbai", "freq_group": 1},
                    {"target_lat": 28.61, "target_lon": 77.21, "label": "Delhi", "freq_group": 1},
                    {"target_lat": 12.97, "target_lon": 77.59, "label": "Bangalore", "freq_group": 2},
                ],
            },
        },
        "rf": {
            "frequency_ghz": 12,
            "tx_power_dbw": 40,
            "max_gain_dbi": 30,
            "eirp_dbw": 70,
            "rx_gain_dbi": 0,
            "beamwidth_deg": 4.5,
            "antenna_model": "gaussian",
            "rf_schema_version": 1,
            "clutter_mode": "disabled",
            "clutter_percentile": None,
            "additional_losses_db": 0,
            "polarization_loss_db": 0,
        },
        "analysis": {
            "mode": "coverage",
            "point": {"lat": 0, "lon": 0, "min_el": 10},
            "coverage": {
                "lat": 20,
                "lon": 78,
                "side_length_km": 500,
                "granularity_km": 100,
                "min_el": 5,
                "duration_h": 2,
                "step_s": 60,
            },
            "footprint": {
                "rx_power_threshold_dbm": -110,
                "duration_h": 0.25,
                "step_s": 30,
            },
        },
    }


class TestCliGuiConfigCompat:
    """Tests for GUI auto-save ↔ CLI config compatibility."""

    def test_gui_autosave_coverage_validates(self):
        """Full GUI-format config passes normalize_config() + validate_config()."""
        from cli_config import normalize_config, validate_config

        cfg = _make_gui_autosave_config()
        normalize_config(cfg)
        errors = validate_config(cfg)
        assert errors == [], f"Expected no errors, got: {errors}"

    def test_gui_multibeam_normalized(self):
        """Multibeam params in constellation.geo get copied to analysis.coverage."""
        from cli_config import normalize_config

        cfg = _make_gui_autosave_config()
        # Before normalization: multibeam in geo but not in coverage
        assert cfg["constellation"]["geo"]["multibeam_enabled"] is True
        assert "multibeam_enabled" not in cfg["analysis"]["coverage"]

        normalize_config(cfg)

        # After normalization: multibeam in both locations
        cov = cfg["analysis"]["coverage"]
        assert cov["multibeam_enabled"] is True
        assert cov["freq_reuse_factor"] == 2
        assert cov["multibeam_bandwidth_mhz"] == 500
        assert len(cov["beams"]) == 3
        assert cov["beams"][0]["label"] == "Mumbai"

    def test_gui_geo_live_source_normalized(self):
        """GEO source "live" is normalized to "celestrak"."""
        from cli_config import normalize_config

        cfg = _make_gui_autosave_config()
        cfg["constellation"]["geo"]["source"] = "live"

        normalize_config(cfg)

        assert cfg["constellation"]["geo"]["source"] == "celestrak"

    @pytest.mark.parametrize("source", ["tle_list", "ids_names"])
    def test_cli_saved_exact_tle_sets_use_scenario_epoch_and_ignore_max_sats(self, monkeypatch, source):
        """Saved TLE List/NORAD sets are exact and must not be sliced by max_sats."""
        from cli_engine import _setup_live

        captured = {}

        def _fake_live_build(**kwargs):
            captured.update(kwargs)
            return {
                "sat_payload": [
                    {"id": "ISS", "name": "ISS", "positions": []},
                    {"id": "HST", "name": "HST", "positions": []},
                ],
                "start_iso": kwargs["epoch_iso"],
                "period_s": 5400.0,
            }

        monkeypatch.setattr("cli_engine._constellation_live_build_http", _fake_live_build)
        logs = []
        c_params = {
            "constellation": 52,
            "max_sats": 1,
            "tle_source": "celestrak",
            "live_source": source,
            "duration_h": 0.1,
            "step_s": 60,
            "saved_tles": {
                "source": source,
                "captured_at": "2026-07-09T00:00:00Z",
                "scenario_epoch": "2026-07-09T05:42:30Z",
                "satellites": [
                    {"norad_id": 25544, "satname": "ISS", "line1": ISS_L1, "line2": ISS_L2},
                    {"norad_id": 20580, "satname": "HST", "line1": HST_L1, "line2": HST_L2},
                ],
            },
        }

        state = _setup_live(
            {"analysis": {"mode": "point"}, "constellation": {"mode": "live", "live": c_params}},
            c_params,
            _dt.datetime(2026, 7, 9, 0, 0, tzinfo=_dt.timezone.utc),
            "point",
            logs.append,
        )

        assert len(state.sat_payload) == 2
        assert captured["epoch_iso"].startswith("2026-07-09T05:42:30")
        assert any("Using 2 saved TLEs" in message for message in logs)

    def test_cli_saved_category_tles_never_use_captured_at_as_epoch(self, monkeypatch):
        """Saved category TLEs without scenario_epoch must use the resolved config epoch."""
        from cli_engine import _setup_live

        captured = {}

        def _fake_live_build(**kwargs):
            captured.update(kwargs)
            return {
                "sat_payload": [{"id": "ISS", "name": "ISS", "positions": []}],
                "start_iso": kwargs["epoch_iso"],
                "period_s": 5400.0,
            }

        monkeypatch.setattr("cli_engine._constellation_live_build_http", _fake_live_build)
        logs = []
        c_params = {
            "constellation": 52,
            "max_sats": 1,
            "tle_source": "celestrak",
            "source": "category",
            "duration_h": 0.1,
            "step_s": 60,
            "saved_tles": {
                "source": "category",
                "captured_at": "2026-07-09T00:00:00Z",
                "satellites": [
                    {"norad_id": 25544, "satname": "ISS", "line1": ISS_L1, "line2": ISS_L2},
                    {"norad_id": 20580, "satname": "HST", "line1": HST_L1, "line2": HST_L2},
                ],
            },
        }
        resolved_epoch = _dt.datetime(2026, 7, 9, 5, 42, 30, tzinfo=_dt.timezone.utc)

        state = _setup_live(
            {"analysis": {"mode": "point"}, "constellation": {"mode": "live", "live": c_params}},
            c_params,
            resolved_epoch,
            "point",
            logs.append,
        )

        assert len(state.sat_payload) == 1
        assert captured["epoch_iso"].startswith("2026-07-09T05:42:30")
        assert "2026-07-09T00:00:00" not in captured["epoch_iso"]
        assert any("Using 1 saved TLEs" in message for message in logs)

    def test_normalize_idempotent(self):
        """Calling normalize_config twice produces the same result."""
        from cli_config import normalize_config

        cfg = _make_gui_autosave_config()
        normalize_config(cfg)
        snapshot = json.dumps(cfg, sort_keys=True)

        normalize_config(cfg)
        assert json.dumps(cfg, sort_keys=True) == snapshot

    def test_cli_canonical_format_unchanged(self):
        """normalize_config does not alter configs already in CLI format."""
        from cli_config import normalize_config

        cfg = _make_multibeam_config()
        snapshot = json.dumps(cfg, sort_keys=True)

        normalize_config(cfg)
        assert json.dumps(cfg, sort_keys=True) == snapshot

    def test_gui_autosave_synthetic_coverage_roundtrip(self, tmp_path: Path):
        """GUI auto-save config (synthetic + coverage) runs through the full CLI pipeline."""
        from click.testing import CliRunner

        from cli import satplan

        # Build a config matching GUI auto-save for synthetic coverage
        cfg = _make_gui_autosave_config()
        cfg["constellation"]["mode"] = "synthetic"
        cfg["constellation"]["synthetic"]["num_planes"] = 2
        cfg["constellation"]["synthetic"]["sats_per_plane"] = 2
        cfg["constellation"]["synthetic"]["epoch"] = "2025-01-15T12:00"
        cfg["constellation"]["synthetic"]["duration_h"] = 0.05
        cfg["constellation"]["synthetic"]["step_s"] = 60
        cfg["analysis"]["coverage"]["side_length_km"] = 100
        cfg["analysis"]["coverage"]["granularity_km"] = 50
        cfg["analysis"]["coverage"]["duration_h"] = 0.05
        cfg["analysis"]["coverage"]["step_s"] = 60
        # Remove multibeam (testing plain coverage)
        del cfg["constellation"]["geo"]["multibeam_enabled"]
        # Add auto_saved and saved_at like the real server does
        cfg["auto_saved"] = True
        cfg["saved_at"] = "2025-01-15T12:00:00+00:00"

        config_path = tmp_path / "config.json"
        config_path.write_text(json.dumps(cfg), encoding="utf-8")

        out_dir = tmp_path / "output"
        runner = CliRunner()
        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._radio_coverage_http", side_effect=_mock_coverage_http),
        ):
            result = runner.invoke(satplan, ["run", str(config_path), "-o", str(out_dir)])

        assert result.exit_code == 0, f"CLI failed: {result.output}"
        csv_path = out_dir / "coverage_grid.csv"
        assert csv_path.exists(), f"Expected coverage_grid.csv in {out_dir}"

        with csv_path.open("r", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) >= 1, "Expected at least 1 data row"

    def test_gui_autosave_multibeam_roundtrip(self, tmp_path: Path):
        """GUI auto-save config (GEO + multibeam) runs through the full CLI pipeline."""
        from click.testing import CliRunner

        from cli import satplan

        # Build exact GUI auto-save format: multibeam ONLY in constellation.geo
        cfg = _make_gui_autosave_config()
        cfg["auto_saved"] = True
        cfg["saved_at"] = "2025-01-15T12:00:00+00:00"
        # Shrink grid for speed
        cfg["analysis"]["coverage"]["side_length_km"] = 500
        cfg["analysis"]["coverage"]["granularity_km"] = 100

        config_path = tmp_path / "config.json"
        config_path.write_text(json.dumps(cfg), encoding="utf-8")

        out_dir = tmp_path / "output"
        runner = CliRunner()
        with (
            patch("cli_engine._constellation_geo_positions_http", side_effect=_mock_constellation_geo_positions_http),
            patch("multibeam_cinr_client._radio_multibeam_cinr_http", side_effect=_mock_multibeam_cinr_http),
        ):
            result = runner.invoke(satplan, ["run", str(config_path), "-o", str(out_dir)])

        assert result.exit_code == 0, f"CLI failed: {result.output}"
        csv_path = out_dir / "coverage_grid.csv"
        assert csv_path.exists(), f"Expected coverage_grid.csv in {out_dir}"
        assert not (out_dir / "multibeam_cinr.csv").exists()

        with csv_path.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            columns = reader.fieldnames
            rows = list(reader)

        assert len(rows) >= 1, "Expected at least 1 data row"
        assert "cinr_db" in columns, "Expected cinr_db column in multibeam output"


def _point_state():
    return cli_engine.ConstellationState(
        epoch=_dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc),
        precomputed_positions={},
        sat_payload=[{"id": "SAT-1"}],
    )


_POINT_RF = {
    "rf_schema_version": 1,
    "clutter_mode": "worldcover_p2108_p833",
    "clutter_percentile": 80.0,
    "freq_hz": 12e9,
}


def _read_sidecar(csv_path: Path):
    manifest = export_manifest_path(csv_path)
    if not manifest.is_file():
        return None
    return json.loads(manifest.read_text(encoding="utf-8"))["clutter"]


def test_cli_point_analysis_publishes_its_sidecar(monkeypatch, tmp_path: Path):
    """A CLI export with no sidecar has unidentified provenance (PH4-04).

    It also has to replace an older one: a disabled-mode sidecar left beside an
    enabled-mode CSV is an explicit false description, which is worse than none.
    """
    result = {
        "columns": ["timestamp", "sat_id", "received_power_dbm"],
        "rows": [["2026-01-01T00:00:00Z", "SAT-1", -95.0]],
        "clutter_counts": {"total": 2, "data_unavailable": 1, "rasterio_unavailable": False},
    }
    monkeypatch.setattr(cli_engine, "_radio_rf_log_http", lambda *a, **k: result)
    out_path = tmp_path / "point_analysis.csv"
    write_export_manifest(
        out_path,
        {"model": "disabled", "rf_schema_version": 1, "percentile": None, "notices": []},
    )

    cli_engine.run_point_analysis(_point_state(), {}, _POINT_RF, {"lat": 12.9, "lon": 77.6}, tmp_path)

    block = _read_sidecar(out_path)
    assert block is not None, "the CLI point export must carry a sidecar"
    assert block["model"] == "worldcover_p2108_p833"
    assert block["percentile"] == 80.0
    notice = next(item for item in block["notices"] if item["code"] == "clutter.data_unavailable")
    assert (notice["count"], notice["total"]) == (1, 2)


def test_cli_point_analysis_error_clears_a_stale_sidecar(monkeypatch, tmp_path: Path):
    """An error file describes no run, so a previous run's sidecar must not survive it."""
    monkeypatch.setattr(
        cli_engine,
        "_radio_rf_log_http",
        lambda *a, **k: {"error": "engine unavailable", "detail": "connection refused"},
    )
    out_path = tmp_path / "point_analysis.csv"
    write_export_manifest(
        out_path,
        {
            "model": "worldcover_p2108_p833",
            "rf_schema_version": 1,
            "percentile": 80.0,
            "notices": [],
        },
    )

    cli_engine.run_point_analysis(_point_state(), {}, _POINT_RF, {"lat": 12.9, "lon": 77.6}, tmp_path)

    assert "engine unavailable" in out_path.read_text(encoding="utf-8")
    assert _read_sidecar(out_path) is None


def _capture_clutter(monkeypatch, module_attr: str) -> dict:
    """Replace a writer with one that records the envelope it was handed."""
    captured: dict = {}

    def capture(*args, **kwargs):
        captured["clutter"] = kwargs.get("clutter")

    monkeypatch.setattr(cli_engine, module_attr, capture)
    return captured


def test_cli_polygon_coverage_passes_the_envelope_to_the_writer(monkeypatch, tmp_path: Path):
    """PH4-04: polygon coverage is a separate writer call and needs its own sidecar."""
    counts = {"total": 4, "data_unavailable": 3, "rasterio_unavailable": False}
    monkeypatch.setattr(
        cli_engine,
        "compute_polygon_coverage_timestep",
        lambda *a, **k: {"time_iso": "2026-01-01T00:00:00Z", "grid": [], "clutter_counts": counts},
    )
    monkeypatch.setattr(
        cli_engine,
        "build_polygon_regions",
        lambda *a, **k: (
            [
                {
                    "name": "r1",
                    "components": [[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)]],
                    "bbox": (0.0, 0.0, 1.0, 1.0),
                    "step_km": 10.0,
                }
            ],
            None,
        ),
    )
    captured = _capture_clutter(monkeypatch, "write_coverage_grid_csv")
    rf_params = {
        "rf_schema_version": 1,
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": 25.0,
        "freq_hz": 12e9,
    }
    state = cli_engine.ConstellationState(
        epoch=_dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc), precomputed_positions={}
    )

    cli_engine.run_polygon_coverage(
        state,
        {},
        rf_params,
        {"polygons": ["r1.geojson"], "duration_h": 0.1, "step_s": 3600},
        tmp_path,
    )

    assert captured["clutter"] is not None, "polygon coverage must publish a sidecar"
    assert captured["clutter"]["model"] == "worldcover_p2108_p833"
    assert captured["clutter"]["percentile"] == 25.0


def test_cli_multibeam_cinr_passes_the_envelope_to_the_writer(monkeypatch, tmp_path: Path):
    """PH4-04: the CLI multibeam CINR export is clutter-capable and needs its sidecar."""
    captured: dict = {}

    def capture(timesteps, *args, **kwargs):
        captured["timesteps"] = timesteps
        captured["clutter"] = kwargs.get("clutter")
        captured["include_multibeam"] = kwargs.get("include_multibeam")

    envelope = {
        "model": "worldcover_p2108_p833",
        "rf_schema_version": 1,
        "percentile": 50.0,
        "notices": [],
    }

    def fake_multibeam(*args, **kwargs):
        return GridResult(
            [{"lat": 0.0, "lon": 77.0, "cinr_db": 12.0, "cn_db": 13.0}],
            {},
            envelope,
            {"total": 6, "data_unavailable": 5, "rasterio_unavailable": False},
        )

    monkeypatch.setattr("multibeam_cinr_client.compute_multibeam_cinr_grid", fake_multibeam)
    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", _mock_constellation_geo_positions_http)
    monkeypatch.setattr(cli_engine, "write_coverage_grid_csv", capture)
    state = cli_engine.ConstellationState(
        epoch=_dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc),
        constellation_params={
            "mode": "geo",
            "satellites": [{"name": "GEO", "lon": 77.0}],
            "epoch_iso": "2026-01-01T00:00:00+00:00",
        },
    )
    rf_params = {
        "rf_schema_version": 1,
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": 50.0,
        "freq_hz": 12e9,
        "eirp_dbw": 70.0,
    }
    analysis_params = {
        "beams": [{"label": "B1", "target_lat": 0.0, "target_lon": 77.0, "freq_group": 1}],
        "freq_reuse_factor": 1,
        "lat": 0.0,
        "lon": 77.0,
        "side_length_km": 10.0,
        "granularity_km": 10.0,
    }

    cli_engine.run_multibeam_cinr(state, {}, rf_params, analysis_params, tmp_path)

    assert captured["include_multibeam"] is True
    assert [ts["time_iso"] for ts in captured["timesteps"]] == ["2026-01-01T00:00:00+00:00"]
    assert [p["sat_id"] for p in captured["timesteps"][0]["grid"]] == ["geo-slot-0"]
    assert captured["clutter"] is not None, "multibeam CINR must publish a sidecar"
    assert captured["clutter"]["model"] == "worldcover_p2108_p833"
    notice = next(item for item in captured["clutter"]["notices"] if item["code"] == "clutter.data_unavailable")
    assert (notice["count"], notice["total"]) == (5, 6)


# ---------------------------------------------------------------------------
# Multibeam elevation mask: CLI boundary, runner backstop, project import
# ---------------------------------------------------------------------------

INVALID_MULTIBEAM_MASKS = [float("nan"), 95, 90.5, -1, -0.5, True, "abc", "  ", [], {}]


def _fail_http(*args, **kwargs):
    raise AssertionError("no engine request may be made for an invalid mask")


class TestCliMultibeamMask:
    @pytest.mark.parametrize(
        "value",
        INVALID_MULTIBEAM_MASKS,
        ids=["nan", "95", "90.5", "-1", "-0.5", "true", "abc", "whitespace", "list", "dict"],
    )
    def test_satplan_run_rejects_invalid_mask_before_any_http(self, tmp_path: Path, value):
        """an invalid min_el fails config validation (exit 1) and nothing is sent."""
        import requests
        from click.testing import CliRunner

        from cli import satplan

        cfg = _make_multibeam_config()
        cfg["analysis"]["coverage"]["min_el"] = value
        cfg_path = tmp_path / "multibeam.json"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

        with (
            patch.object(requests.Session, "post", side_effect=_fail_http),
            patch.object(requests.Session, "get", side_effect=_fail_http),
            patch("cli_engine._constellation_geo_positions_http", side_effect=_fail_http),
            patch("multibeam_cinr_client._radio_multibeam_cinr_http", side_effect=_fail_http),
        ):
            result = CliRunner().invoke(satplan, ["run", str(cfg_path), "--output-dir", str(tmp_path / "out")])

        output = result.output + (result.stderr or "")
        assert result.exit_code == 1, output
        assert "validation failed" in output.lower()
        assert "min_el" in output

    @pytest.mark.parametrize("value, expected", [(0, 0.0), (90, 90.0), (None, 10.0)])
    def test_validate_config_and_run_batch_accept_boundary_masks(self, tmp_path: Path, value, expected):
        """validate_config accepts 0, 90 and null; run_batch then runs with 0, 90 and the 10 degree default."""
        from cli_engine import run_batch

        cfg = _make_multibeam_config()
        cfg["analysis"]["coverage"]["min_el"] = value
        assert not [e for e in validate_config(cfg) if "min_el" in e]
        captured = {}

        def capture(*args, **kwargs):
            captured.update(kwargs)
            return _mock_multibeam_cinr_http(*args, **kwargs)

        with (
            patch("cli_engine._constellation_geo_positions_http", side_effect=_mock_constellation_geo_positions_http),
            patch("multibeam_cinr_client._radio_multibeam_cinr_http", side_effect=capture),
        ):
            run_batch(cfg, tmp_path)

        assert captured["min_el_deg"] == expected

    def test_runner_rejects_invalid_mask_when_validation_is_skipped(self, tmp_path: Path):
        """run_multibeam_cinr raises the min_el ValueError before any constellation or radio request."""
        state = cli_engine.ConstellationState(
            epoch=_dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc),
            constellation_params={
                "mode": "geo",
                "satellites": [{"name": "GEO", "lon": 77.0}],
                "epoch_iso": "2026-01-01T00:00:00+00:00",
            },
        )
        rf_params = {"rf_schema_version": 1, "clutter_mode": "disabled", "freq_hz": 12e9, "eirp_dbw": 70.0}
        analysis_params = {
            "beams": [{"label": "B1", "target_lat": 0.0, "target_lon": 77.0, "freq_group": 1}],
            "freq_reuse_factor": 1,
            "lat": 0.0,
            "lon": 77.0,
            "side_length_km": 10.0,
            "granularity_km": 10.0,
            "min_el": 95,
        }

        with (
            patch("cli_engine._constellation_geo_positions_http", side_effect=_fail_http),
            patch("multibeam_cinr_client._radio_multibeam_cinr_http", side_effect=_fail_http),
            pytest.raises(ValueError, match="min_el"),
        ):
            cli_engine.run_multibeam_cinr(state, {}, rf_params, analysis_params, tmp_path, progress_cb=lambda m: None)

    def test_cli_config_without_mask_sends_ten_degrees(self, tmp_path: Path):
        """a multibeam config with no min_el key at all runs at the 10 degree default."""
        from cli_engine import run_batch

        cfg = _make_multibeam_config()
        cfg["analysis"]["coverage"].pop("min_el", None)
        captured = {}

        def capture(*args, **kwargs):
            captured.update(kwargs)
            return _mock_multibeam_cinr_http(*args, **kwargs)

        with (
            patch("cli_engine._constellation_geo_positions_http", side_effect=_mock_constellation_geo_positions_http),
            patch("multibeam_cinr_client._radio_multibeam_cinr_http", side_effect=capture),
        ):
            run_batch(cfg, tmp_path)

        assert captured["min_el_deg"] == 10.0

    def test_project_import_reports_invalid_mask(self):
        """a multibeam project whose min_el is out of range is rejected on import."""
        import satellite_planner

        cfg = _make_multibeam_config()
        cfg["analysis"]["coverage"]["min_el"] = 95

        errors = satellite_planner._import_validation_errors(cfg)

        assert any("analysis.coverage.min_el" in e for e in errors), errors
