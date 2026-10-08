"""Shared CSV comparison utilities for golden-master regression tests.

Provides ``compare_csvs`` (row-by-row comparison with per-column tolerances)
and pre-built tolerance dicts for each CSV type (coverage, point, footprint).

Usage::

    from csv_compare import compare_csvs, COVERAGE_TOLERANCES, COVERAGE_STRING_COLUMNS

    ok, msg = compare_csvs(actual, baseline, COVERAGE_TOLERANCES, COVERAGE_STRING_COLUMNS)
    assert ok, msg
"""

from __future__ import annotations

import csv
from pathlib import Path

# ---------------------------------------------------------------------------
# Coverage grid tolerances  (coverage_grid.csv)
# ---------------------------------------------------------------------------
COVERAGE_TOLERANCES: dict[str, float] = {
    "grid_lat": 0.0001,
    "grid_lon": 0.0001,
    "sat_lat": 0.0001,
    "sat_lon": 0.0001,
    "sat_alt_km": 0.01,
    "distance_km": 0.01,
    "elevation_deg": 0.01,
    "azimuth_deg": 0.01,
    "off_axis_deg": 0.01,
    "fspl_db": 0.01,
    "pattern_db": 0.01,
    "clutter_db": 0.01,
    "atm_total_db": 0.01,
    "atm_rain_db": 0.01,
    "atm_gas_db": 0.01,
    "atm_cloud_db": 0.01,
    "atm_scint_db": 0.01,
    "additional_losses_db": 0.01,
    "polarization_loss_db": 0.01,
    "received_power_dbm": 0.01,
    "doppler_hz": 0.1,
    "atmospheric_loss_db": 0.01,
}

COVERAGE_STRING_COLUMNS: tuple[str, ...] = ("sat_id",)

# ---------------------------------------------------------------------------
# Point analysis tolerances  (point_analysis.csv)
# ---------------------------------------------------------------------------
POINT_TOLERANCES: dict[str, float] = {
    "sat_lat_deg": 0.0001,
    "sat_lon_deg": 0.0001,
    "sat_alt_km": 0.01,
    "distance_km": 0.01,
    "elevation_deg": 0.01,
    "azimuth_deg": 0.01,
    "off_axis_deg": 0.01,
    "fspl_db": 0.01,
    "pattern_db": 0.01,
    "clutter_db": 0.01,
    "additional_losses_db": 0.01,
    "polarization_loss_db": 0.01,
    "received_power_dbm": 0.01,
    "doppler_hz": 0.1,
}

POINT_STRING_COLUMNS: tuple[str, ...] = ("sat_id",)
POINT_INT_COLUMNS: tuple[str, ...] = ("rank",)

# ---------------------------------------------------------------------------
# Footprint tolerances  (satellite_footprint.csv)
# ---------------------------------------------------------------------------
FOOTPRINT_TOLERANCES: dict[str, float] = {
    "sat_lat": 0.0001,
    "sat_lon": 0.0001,
    "sat_alt_km": 0.01,
    "nadir_lat": 0.0001,
    "nadir_lon": 0.0001,
    "footprint_area_km2": 1.0,
    "nadir_rx_power_dbm": 0.01,
    "rx_power_threshold_dbm": 0.1,
}

FOOTPRINT_STRING_COLUMNS: tuple[str, ...] = ("sat_id", "sat_name", "has_footprint")

# ---------------------------------------------------------------------------
# Generic comparison
# ---------------------------------------------------------------------------


def compare_csvs(
    actual: Path,
    baseline: Path,
    tolerances: dict[str, float],
    string_columns: tuple[str, ...] = (),
    int_columns: tuple[str, ...] = (),
) -> tuple[bool, str]:
    """Compare two CSVs row-by-row with per-column tolerances.

    Args:
        actual: Path to the newly generated CSV.
        baseline: Path to the stored baseline CSV.
        tolerances: Mapping of column name → max allowed absolute difference.
        string_columns: Columns that must match exactly as strings.
        int_columns: Columns that must match as integers.

    Returns:
        ``(success, message)`` tuple.
    """
    if not actual.exists():
        return False, f"Actual CSV does not exist: {actual}"
    if not baseline.exists():
        return False, f"Baseline CSV does not exist: {baseline}"

    with (
        open(actual, newline="", encoding="utf-8") as f_act,
        open(baseline, newline="", encoding="utf-8") as f_base,
    ):
        reader_act = csv.DictReader(f_act)
        reader_base = csv.DictReader(f_base)

        rows_act = list(reader_act)
        rows_base = list(reader_base)

        # Header check
        if reader_act.fieldnames != reader_base.fieldnames:
            return False, (
                f"Column headers differ:\n  actual:   {reader_act.fieldnames}\n  baseline: {reader_base.fieldnames}"
            )

        # Row count check
        if len(rows_act) != len(rows_base):
            return False, (f"Row count mismatch: actual={len(rows_act)}, baseline={len(rows_base)}")

        if len(rows_act) == 0:
            return False, "Both CSVs are empty"

        # Row-by-row comparison
        for i, (row_a, row_b) in enumerate(zip(rows_act, rows_base)):
            # Exact-match string columns
            for col in string_columns:
                if col in row_a and col in row_b:
                    if row_a[col] != row_b[col]:
                        return False, (f"Row {i}: {col} mismatch: '{row_a[col]}' vs '{row_b[col]}'")

            # Integer columns
            for col in int_columns:
                if col in row_a and col in row_b:
                    try:
                        if int(row_a[col]) != int(row_b[col]):
                            return False, (f"Row {i}: {col} mismatch: {row_a[col]} vs {row_b[col]}")
                    except ValueError:
                        if row_a[col] != row_b[col]:
                            return False, (f"Row {i}: {col} mismatch: '{row_a[col]}' vs '{row_b[col]}'")

            # Float columns within tolerance
            for col, tol in tolerances.items():
                if col in row_a and col in row_b:
                    try:
                        val_a = float(row_a[col]) if row_a[col] else 0.0
                        val_b = float(row_b[col]) if row_b[col] else 0.0
                        diff = abs(val_a - val_b)
                        if diff > tol:
                            return False, (
                                f"Row {i}: {col} differs by {diff:.6f} (tolerance {tol}): {val_a} vs {val_b}"
                            )
                    except ValueError:
                        if row_a[col] != row_b[col]:
                            return False, (f"Row {i}: {col} mismatch: '{row_a[col]}' vs '{row_b[col]}'")

        return True, f"Match: {len(rows_act)} rows identical within tolerances"
