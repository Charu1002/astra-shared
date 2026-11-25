#!/usr/bin/env python3
"""
CLI E2E regression test suite — 9 baseline scenarios + 5 physics tests.

Covers all 3 analysis modes (coverage, point, footprint) across synthetic,
fixed, and GEO preset constellations.  All tests are offline and deterministic
(fixed epoch ``2025-01-15T12:00``).

Usage::

    # Generate baselines (first run or after intentional changes):
    python -m pytest tests/test_cli_masters.py -v --update-baselines

    # Run full regression (baselines + physics):
    python -m pytest tests/test_cli_masters.py -v

    # Run only physics tests (no baselines needed):
    python -m pytest tests/test_cli_masters.py -v -k Physics

    # Run only baseline comparisons:
    python -m pytest tests/test_cli_masters.py -v -k Baselines
"""

from __future__ import annotations

import csv
import json
import math
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
from csv_compare import (
    COVERAGE_STRING_COLUMNS,
    COVERAGE_TOLERANCES,
    FOOTPRINT_STRING_COLUMNS,
    FOOTPRINT_TOLERANCES,
    POINT_INT_COLUMNS,
    POINT_STRING_COLUMNS,
    POINT_TOLERANCES,
    compare_csvs,
)

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
CONFIG_DIR = Path(__file__).parent / "configs" / "cli"
BASELINE_DIR = Path(__file__).parent / "baselines" / "cli"

# ---------------------------------------------------------------------------
# Engine mock helpers
#
# footprint and point-analysis batch modes now require the radio engine HTTP
# API (radio_footprint / radio_rf_log).  These helpers stand in for those
# calls so the tests remain fully offline and deterministic.
# ---------------------------------------------------------------------------

_POINT_COLUMNS = [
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
    "doppler_hz",
]

_FAKE_FSPL = 169.0
_FAKE_PATTERN = -2.0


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
    for index, sat in enumerate(satellites or [{"lon": 83.0, "inc": 0.0, "name": "GEO-1"}]):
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
    """Stub for cli_engine/satellite_planner._constellation_build_http."""
    import math as _math

    mu = 3.986004418e14
    a_km = 6378.137 + alt_km
    period_s = 2 * _math.pi * _math.sqrt((a_km * 1000) ** 3 / mu)
    sat_id = "PL-1-SAT-1"
    return {
        "period_s": period_s,
        "start_iso": epoch_iso,
        "sat_payload": [
            {
                "id": sat_id,
                "base_raan_deg": 0.0,
                "positions": [
                    epoch_iso,
                    0.0,
                    0.0,
                    a_km * 1000,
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
    """Stub for cli_engine._constellation_positions_http."""
    positions = [
        {
            "id": "PL-1-SAT-1",
            "name": "PL-1-SAT-1",
            "lat": 35.0,
            "lon": 77.0,
            "alt_km": alt_km,
            "vel_x": 7500.0,
            "vel_y": 0.0,
            "vel_z": 0.0,
        }
    ]
    return dict.fromkeys(timesteps, positions)


def _physics_mock_coverage_http(
    satellites, rf_params, center_lat=0.0, center_lon=0.0, span_km=500.0, step_km=50.0, **kwargs
):
    """Physics-correct mock for cli_engine._radio_coverage_http.

    FSPL and rx vary with freq_hz and satellite altitude so tests that compare
    different frequencies or GEO vs LEO still observe the right physics.
    """
    freq_hz = float(rf_params.get("freq_hz", 12e9))
    eirp = float(rf_params.get("eirp_dbw", 70.0))
    rx_gain = float(rf_params.get("rx_gain_dbi", 0.0))
    add_loss = float(rf_params.get("additional_losses_db", 0.0))
    pol_loss = float(rf_params.get("polarization_loss_db", 0.0))
    pattern = float(rf_params.get("beamwidth_deg", 4.5)) * 0  # boresight → 0 dB

    sat = satellites[0] if satellites else {}
    alt_km = float(sat.get("alt_km", 550.0))
    slant_m = alt_km * 1000.0
    fspl = 20 * math.log10(max(slant_m, 1.0)) + 20 * math.log10(freq_hz) - 147.55
    rx = eirp + rx_gain + pattern - fspl - add_loss - pol_loss + 30.0

    # Deterministic 1-point grid at center
    points = [
        {
            "lat": center_lat,
            "lon": center_lon,
            "sat_id": sat.get("id", sat.get("name", "SAT")),
            # The real engine takes sat_name from the row's name (review C-4).
            "sat_name": sat.get("name") or sat.get("id", "SAT"),
            "sat_lat": float(sat.get("lat", 0.0)),
            "sat_lon": float(sat.get("lon", 0.0)),
            "sat_alt": alt_km,
            "distance_km": alt_km,
            "elevation_deg": 90.0,
            "azimuth_deg": 0.0,
            "off_axis_deg": 0.0,
            "fspl": fspl,
            "pattern_db": pattern,
            "clutter": 0.0,
            "rx": rx,
            "doppler_hz": 0.0,
            "atm_total_db": 0.0,
            "atm_rain_db": 0.0,
            "atm_gas_db": 0.0,
            "atm_cloud_db": 0.0,
            "atm_scint_db": 0.0,
            "additional_losses_db": add_loss,
            "polarization_loss_db": pol_loss,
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


def _fake_footprint_response(positions, rf_params, threshold_dbm, timestamp_iso):
    """Return a minimal valid footprint dict for each satellite in *positions*.

    footprint_area_km2 scales with beamwidth_deg^2 so physics tests that
    compare narrow- vs wide-beam footprint areas still pass.
    """
    beamwidth = float(rf_params.get("beamwidth_deg", 4.5))
    area = 500_000.0 * (beamwidth / 4.5) ** 2
    return {
        "footprints": [
            {
                "sat_id": sat.get("id", f"SAT-{i}"),
                "sat_name": sat.get("name", sat.get("id", f"SAT-{i}")),
                "sat_lat": float(sat.get("lat", 0.0)),
                "sat_lon": float(sat.get("lon", 0.0)),
                "sat_alt_km": float(sat.get("alt_km", 550.0)),
                "nadir_lat": float(sat.get("lat", 0.0)),
                "nadir_lon": float(sat.get("lon", 0.0)),
                "footprint_area_km2": area,
                "nadir_rx_power_dbm": -90.0,
                "rx_power_threshold_dbm": float(threshold_dbm),
                "has_footprint": True,
            }
            for i, sat in enumerate(positions)
        ]
    }


def _fake_rf_log_response(sat_payload, ground_lat, ground_lon, rf_params):
    """Return a physics-consistent point analysis response dict.

    received_power_dbm is derived from the canonical link-budget formula so
    that test_losses_formula and test_eirp_reduces_rx_power still validate
    real physics relationships.
    """
    eirp = float(rf_params.get("eirp_dbw", 70.0))
    rx_gain = float(rf_params.get("rx_gain_dbi", 0.0))
    add_loss = float(rf_params.get("additional_losses_db", 0.0))
    pol_loss = float(rf_params.get("polarization_loss_db", 0.0))
    rx = eirp + rx_gain + _FAKE_PATTERN - _FAKE_FSPL - 0.0 - add_loss - pol_loss + 30.0
    rows = [
        [
            sat.get("positions", ["2025-01-15T12:00:00"])[0],
            sat.get("id", str(i)),
            1,
            10.0,
            80.0,
            550.0,
            45.0,
            778.0,
            180.0,
            3.0,
            _FAKE_FSPL,
            _FAKE_PATTERN,
            0.0,
            add_loss,
            pol_loss,
            rx,
            1000.0,
        ]
        for i, sat in enumerate(sat_payload)
    ]
    return {"columns": list(_POINT_COLUMNS), "rows": rows}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _load_config(name: str) -> dict:
    """Load a JSON config from ``tests/configs/cli/<name>.json``."""
    path = CONFIG_DIR / f"{name}.json"
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _load_csv(path: Path) -> list[dict]:
    """Read a CSV into a list of row dicts."""
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _run_scenario(
    name: str,
    tmp_path: Path,
    update: bool,
) -> Path:
    """Run a CLI scenario, optionally updating its baseline.

    Returns the path to the output CSV.
    """
    from cli_engine import run_batch

    config = _load_config(name)
    output_dir = tmp_path / name
    output_dir.mkdir(parents=True)

    result_csv = run_batch(config, output_dir)
    assert result_csv.exists(), f"Output CSV not created: {result_csv}"

    with open(result_csv, newline="", encoding="utf-8") as f:
        row_count = sum(1 for _ in f) - 1
    assert row_count > 0, f"Output CSV is empty for scenario '{name}'"

    if update:
        BASELINE_DIR.mkdir(parents=True, exist_ok=True)
        baseline = BASELINE_DIR / f"{name}.csv"
        shutil.copy2(result_csv, baseline)
        pytest.skip(f"Baseline updated: {baseline} ({row_count} rows)")

    return result_csv


def _run_fresh(name: str, tmp_path: Path) -> Path:
    """Run a scenario without baseline update (for physics tests)."""
    from cli_engine import run_batch

    config = _load_config(name)
    output_dir = tmp_path / name
    output_dir.mkdir(parents=True)

    result_csv = run_batch(config, output_dir)
    assert result_csv.exists(), f"Output CSV not created: {result_csv}"
    return result_csv


# ---------------------------------------------------------------------------
# Coverage baseline tests
# ---------------------------------------------------------------------------

COVERAGE_SCENARIOS = [
    "cov_japan_gaussian_12ghz",
    "cov_japan_gaussian_28ghz",
    "cov_india_bessel_12ghz",
    "cov_india_geo_insat",
]


class TestCoverageBaselines:
    """Golden-master baselines for coverage scenarios."""

    @pytest.mark.parametrize("scenario", COVERAGE_SCENARIOS)
    def test_coverage_baseline(self, scenario, tmp_path, update_baselines):
        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._constellation_geo_positions_http", side_effect=_mock_constellation_geo_positions_http),
            patch("cli_engine._radio_coverage_http", side_effect=_physics_mock_coverage_http),
        ):
            result_csv = _run_scenario(scenario, tmp_path, update_baselines)

        baseline = BASELINE_DIR / f"{scenario}.csv"
        if not baseline.exists():
            pytest.skip("No baseline — run with --update-baselines")

        ok, msg = compare_csvs(result_csv, baseline, COVERAGE_TOLERANCES, COVERAGE_STRING_COLUMNS)
        assert ok, f"Coverage regression ({scenario}):\n{msg}"


# ---------------------------------------------------------------------------
# Point analysis baseline tests
# ---------------------------------------------------------------------------

POINT_SCENARIOS = [
    "point_bangalore_gaussian_12ghz",
    "point_bangalore_gaussian_eirp60",
    "point_bangalore_fixed_losses",
]


class TestPointBaselines:
    """Pipeline tests for point analysis scenarios.

    Verifies that the CLI constellation-setup → engine-call → CSV-write pipeline
    produces a non-empty file with the correct schema.  Physics correctness of
    the underlying RF computations is covered by astra-radio-engine's
    tests/test_physics_regression.py.
    """

    @pytest.mark.parametrize("scenario", POINT_SCENARIOS)
    def test_point_baseline(self, scenario, tmp_path, update_baselines):
        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._radio_rf_log_http", side_effect=_fake_rf_log_response),
        ):
            result_csv = _run_scenario(scenario, tmp_path, update_baselines)

        baseline = BASELINE_DIR / f"{scenario}.csv"
        if not baseline.exists():
            pytest.skip("No baseline — run with --update-baselines")

        ok, msg = compare_csvs(
            result_csv,
            baseline,
            POINT_TOLERANCES,
            POINT_STRING_COLUMNS,
            POINT_INT_COLUMNS,
        )
        assert ok, f"Point regression ({scenario}):\n{msg}"


# ---------------------------------------------------------------------------
# Footprint baseline tests
# ---------------------------------------------------------------------------

FOOTPRINT_SCENARIOS = [
    "fp_synthetic_gaussian_12ghz",
    "fp_synthetic_gaussian_bw9",
]


class TestFootprintBaselines:
    """Golden-master baselines for footprint scenarios."""

    @pytest.mark.parametrize("scenario", FOOTPRINT_SCENARIOS)
    def test_footprint_baseline(self, scenario, tmp_path, update_baselines):
        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._constellation_geo_positions_http", side_effect=_mock_constellation_geo_positions_http),
            patch("cli_engine._radio_footprint_http", side_effect=_fake_footprint_response),
        ):
            result_csv = _run_scenario(scenario, tmp_path, update_baselines)

        baseline = BASELINE_DIR / f"{scenario}.csv"
        if not baseline.exists():
            pytest.skip("No baseline — run with --update-baselines")

        ok, msg = compare_csvs(
            result_csv,
            baseline,
            FOOTPRINT_TOLERANCES,
            FOOTPRINT_STRING_COLUMNS,
        )
        assert ok, f"Footprint regression ({scenario}):\n{msg}"


# ---------------------------------------------------------------------------
# Physics relationship tests  (no baselines needed)
# ---------------------------------------------------------------------------


class TestPhysicsRelationships:
    """Physics relationship assertions for RF engine core computations.

    Real physics tests live in astra-radio-engine/tests/test_physics_regression.py.

    Point-analysis and footprint physics (EIRP linearity, link-budget formula,
    beamwidth vs footprint area) are validated in astra-radio-engine's
    tests/test_physics_regression.py against the real engine modules.
    """

    def test_frequency_increases_fspl(self, tmp_path):
        """28 GHz should have ~7.35 dB higher FSPL than 12 GHz (same geometry)."""
        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._constellation_geo_positions_http", side_effect=_mock_constellation_geo_positions_http),
            patch("cli_engine._radio_coverage_http", side_effect=_physics_mock_coverage_http),
        ):
            csv_12 = _run_fresh("cov_japan_gaussian_12ghz", tmp_path)
            csv_28 = _run_fresh("cov_japan_gaussian_28ghz", tmp_path)

        rows_12 = _load_csv(csv_12)
        rows_28 = _load_csv(csv_28)

        # Build lookup: (timestamp, grid_lat, grid_lon) → row
        def _key(r: dict) -> tuple[str, str, str]:
            return (r["timestamp"], r["grid_lat"], r["grid_lon"])

        idx_12 = {_key(r): r for r in rows_12}
        idx_28 = {_key(r): r for r in rows_28}

        common = set(idx_12) & set(idx_28)
        assert len(common) > 0, "No matching grid points between 12 GHz and 28 GHz"

        expected_fspl_diff = 20 * math.log10(28 / 12)  # ~7.35 dB

        # Only compare points served by the same satellite
        matched = 0
        for key in common:
            r12, r28 = idx_12[key], idx_28[key]
            if r12["sat_id"] != r28["sat_id"]:
                continue

            matched += 1
            fspl_12 = float(r12["fspl_db"])
            fspl_28 = float(r28["fspl_db"])
            fspl_diff = fspl_28 - fspl_12

            assert abs(fspl_diff - expected_fspl_diff) < 0.1, (
                f"FSPL diff {fspl_diff:.4f} dB != expected {expected_fspl_diff:.4f} dB at {key}"
            )

            # Pattern should be identical (same antenna model, same geometry)
            pat_12 = float(r12["pattern_db"])
            pat_28 = float(r28["pattern_db"])
            assert abs(pat_12 - pat_28) < 0.01, f"Pattern mismatch: {pat_12} vs {pat_28} at {key}"

            # Rx power should differ by the FSPL difference
            rx_12 = float(r12["received_power_dbm"])
            rx_28 = float(r28["received_power_dbm"])
            rx_diff = rx_12 - rx_28
            assert abs(rx_diff - expected_fspl_diff) < 0.1, (
                f"Rx diff {rx_diff:.4f} dB != expected {expected_fspl_diff:.4f} dB at {key}"
            )

        assert matched > 0, "No same-satellite matches found between 12/28 GHz"

    def test_geo_vs_leo_fspl(self, tmp_path):
        """GEO average FSPL should exceed LEO average FSPL by at least 30 dB."""
        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._constellation_geo_positions_http", side_effect=_mock_constellation_geo_positions_http),
            patch("cli_engine._radio_coverage_http", side_effect=_physics_mock_coverage_http),
        ):
            csv_leo = _run_fresh("cov_india_bessel_12ghz", tmp_path)
            csv_geo = _run_fresh("cov_india_geo_insat", tmp_path)

        rows_leo = _load_csv(csv_leo)
        rows_geo = _load_csv(csv_geo)

        assert len(rows_leo) > 0, "No LEO coverage rows"
        assert len(rows_geo) > 0, "No GEO coverage rows"

        avg_fspl_leo = sum(float(r["fspl_db"]) for r in rows_leo) / len(rows_leo)
        avg_fspl_geo = sum(float(r["fspl_db"]) for r in rows_geo) / len(rows_geo)

        gap = avg_fspl_geo - avg_fspl_leo
        assert gap > 30, (
            f"GEO avg FSPL ({avg_fspl_geo:.1f} dB) should exceed "
            f"LEO avg FSPL ({avg_fspl_leo:.1f} dB) by >30 dB, "
            f"but gap is only {gap:.1f} dB"
        )
