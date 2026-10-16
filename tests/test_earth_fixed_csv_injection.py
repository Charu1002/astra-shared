"""User-typed target labels/ids never reach a CSV as a live spreadsheet formula."""

import csv
from pathlib import Path

import pytest

from csv_writers import sanitize_point_csv_rows, write_coverage_grid_csv

_FORMULA = '=HYPERLINK("http://evil","x")'


def _earth_fixed_point(**overrides):
    point = {
        "sat_id": "@SAT-1",
        "grid_lat": 12.9,
        "grid_lon": 77.5,
        "sat_lat": 0.0,
        "sat_lon": 77.0,
        "sat_alt": 550.0,
        "rx_dbm": -85.0,
        "assignment_index": 0,
        "pointing_mode": "earth_fixed",
        "serving_target_id": "+T1",
        "serving_target": _FORMULA,
        "serving_target_index": 0,
        "serving_satellite_present": True,
        "serving_beam_idle": False,
        "in_field_of_regard": True,
    }
    point.update(overrides)
    return point


def test_coverage_csv_escapes_target_and_satellite_text(tmp_path: Path):
    out_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv([{"time_iso": "2026-01-01T00:00:00Z", "grid": [_earth_fixed_point()]}], out_path)

    with open(out_path, newline="", encoding="utf-8") as f:
        row = next(csv.DictReader(f))
    assert row["serving_target"] == "'" + _FORMULA
    assert row["serving_target_id"] == "'+T1"
    assert row["sat_id"] == "'@SAT-1"
    # Numeric cells keep their sign.
    assert row["received_power_dbm"].startswith("-85")


def test_point_rows_escape_only_user_text_columns():
    columns = ["sat_id", "received_power_dbm", "serving_target_id", "serving_target", "previous_serving_target"]
    rows = [["SAT-1", "-12.34", "-T1", _FORMULA, "@old"]]
    assert sanitize_point_csv_rows(columns, rows) == [["SAT-1", "-12.34", "'-T1", "'" + _FORMULA, "'@old"]]
    # The engine's own rows are not mutated.
    assert rows[0][3] == _FORMULA


def test_point_rows_without_target_columns_are_unchanged():
    columns = ["sat_id", "received_power_dbm"]
    rows = [["SAT-1", "-12.34"]]
    assert sanitize_point_csv_rows(columns, rows) == rows


def test_merged_envelope_with_stray_time_is_rejected(tmp_path: Path):
    result = {
        "coverage_times": ["2026-01-01T00:00:00.000Z"],
        "points": [_earth_fixed_point(time="2026-01-01T00:01:00.000Z")],
    }
    with pytest.raises(ValueError, match="not in coverage_times"):
        write_coverage_grid_csv(result, tmp_path / "coverage_grid.csv")
