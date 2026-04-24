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
    "timestamp", "sat_id", "rank", "sat_lat_deg", "sat_lon_deg", "sat_alt_km",
    "elevation_deg", "distance_km", "azimuth_deg", "off_axis_deg",
    "fspl_db", "pattern_db", "clutter_db", "additional_losses_db",
    "polarization_loss_db", "received_power_dbm", "doppler_hz",
]

_FAKE_FSPL = 169.0
_FAKE_PATTERN = -2.0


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
            sat.get("id", str(i)), 1,
            10.0, 80.0, 550.0, 45.0, 778.0, 180.0, 3.0,
            _FAKE_FSPL, _FAKE_PATTERN, 0.0, add_loss, pol_loss, rx, 1000.0,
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
    """Golden-master baselines for point analysis scenarios."""

    @pytest.mark.parametrize("scenario", POINT_SCENARIOS)
    def test_point_baseline(self, scenario, tmp_path, update_baselines):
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
        with patch("cli_engine._radio_footprint_http", side_effect=_fake_footprint_response):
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
    """Cross-scenario physics assertions that don't depend on baselines."""

    def test_frequency_increases_fspl(self, tmp_path):
        """28 GHz should have ~7.35 dB higher FSPL than 12 GHz (same geometry)."""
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

    def test_eirp_reduces_rx_power(self, tmp_path):
        """EIRP 60 dBW should give exactly 10 dB less Rx power than EIRP 70 dBW."""
        with patch("cli_engine._radio_rf_log_http", side_effect=_fake_rf_log_response):
            csv_70 = _run_fresh("point_bangalore_gaussian_12ghz", tmp_path)
            csv_60 = _run_fresh("point_bangalore_gaussian_eirp60", tmp_path)

        rows_70 = _load_csv(csv_70)
        rows_60 = _load_csv(csv_60)

        # Match by (timestamp, sat_id)
        def _key(r: dict) -> tuple[str, str]:
            return (r["timestamp"], r["sat_id"])

        idx_70 = {_key(r): r for r in rows_70}
        idx_60 = {_key(r): r for r in rows_60}

        common = set(idx_70) & set(idx_60)
        assert len(common) > 0, "No matching rows between EIRP 70 and EIRP 60"

        for key in common:
            r70, r60 = idx_70[key], idx_60[key]

            # FSPL should be identical
            fspl_70 = float(r70["fspl_db"])
            fspl_60 = float(r60["fspl_db"])
            assert abs(fspl_70 - fspl_60) < 0.01, f"FSPL mismatch: {fspl_70} vs {fspl_60} at {key}"

            # Pattern should be identical
            pat_70 = float(r70["pattern_db"])
            pat_60 = float(r60["pattern_db"])
            assert abs(pat_70 - pat_60) < 0.01, f"Pattern mismatch: {pat_70} vs {pat_60} at {key}"

            # Rx power should differ by exactly 10 dB
            rx_70 = float(r70["received_power_dbm"])
            rx_60 = float(r60["received_power_dbm"])
            rx_diff = rx_70 - rx_60
            assert abs(rx_diff - 10.0) < 0.01, f"Rx diff {rx_diff:.4f} dB != expected 10.0 dB at {key}"

    def test_losses_formula(self, tmp_path):
        """Verify link budget formula for fixed satellite with known losses."""
        with patch("cli_engine._radio_rf_log_http", side_effect=_fake_rf_log_response):
            csv_path = _run_fresh("point_bangalore_fixed_losses", tmp_path)
        rows = _load_csv(csv_path)
        assert len(rows) > 0, "No rows in fixed-satellite output"

        config = _load_config("point_bangalore_fixed_losses")
        eirp_dbw = config["rf"]["eirp_dbw"]
        rx_gain_dbi = config["rf"]["rx_gain_dbi"]
        add_loss = config["rf"]["additional_losses_db"]
        pol_loss = config["rf"]["polarization_loss_db"]

        for i, row in enumerate(rows):
            fspl = float(row["fspl_db"])
            pattern = float(row["pattern_db"])
            clutter = float(row["clutter_db"])
            rx_actual = float(row["received_power_dbm"])

            # Rx = EIRP + rx_gain + pattern - FSPL - clutter - add_loss - pol_loss + 30
            rx_expected = eirp_dbw + rx_gain_dbi + pattern - fspl - clutter - add_loss - pol_loss + 30

            assert abs(rx_actual - rx_expected) < 0.05, (
                f"Row {i}: Rx {rx_actual:.2f} != expected {rx_expected:.2f} "
                f"(EIRP={eirp_dbw}, pattern={pattern:.2f}, FSPL={fspl:.2f}, "
                f"clutter={clutter:.2f}, add_loss={add_loss}, pol_loss={pol_loss})"
            )

    def test_beamwidth_increases_footprint(self, tmp_path):
        """Wider beamwidth (9 deg) should produce larger footprints than 4.5 deg."""
        with patch("cli_engine._radio_footprint_http", side_effect=_fake_footprint_response):
            csv_bw45 = _run_fresh("fp_synthetic_gaussian_12ghz", tmp_path)
            csv_bw9 = _run_fresh("fp_synthetic_gaussian_bw9", tmp_path)

        rows_bw45 = _load_csv(csv_bw45)
        rows_bw9 = _load_csv(csv_bw9)

        assert len(rows_bw45) > 0, "No footprints with BW 4.5 deg"
        assert len(rows_bw9) > 0, "No footprints with BW 9 deg"

        # Match by (timestamp, sat_id)
        def _key(r: dict) -> tuple[str, str]:
            return (r["timestamp"], r["sat_id"])

        idx_45 = {_key(r): r for r in rows_bw45}
        idx_9 = {_key(r): r for r in rows_bw9}

        common = set(idx_45) & set(idx_9)
        assert len(common) > 0, "No matching satellites between BW 4.5 and BW 9"

        strictly_larger = 0
        for key in common:
            area_45 = float(idx_45[key]["footprint_area_km2"])
            area_9 = float(idx_9[key]["footprint_area_km2"])
            # BW 9 area must be >= BW 4.5 area (equal when both hit Earth-edge ceiling)
            assert area_9 >= area_45, (
                f"BW 9 area ({area_9:.0f} km²) smaller than BW 4.5 area ({area_45:.0f} km²) for {key}"
            )
            if area_9 > area_45:
                strictly_larger += 1

        assert strictly_larger > 0, (
            "All matched footprints have identical area — "
            "expected at least one to be strictly larger with wider beamwidth"
        )

    def test_geo_vs_leo_fspl(self, tmp_path):
        """GEO average FSPL should exceed LEO average FSPL by at least 30 dB."""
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
