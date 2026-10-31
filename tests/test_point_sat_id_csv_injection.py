"""Satellite id/name text never reaches a Point or footprint CSV as a live formula,
and the escape does not change the identity used to skip already-written rows."""

import csv
from pathlib import Path

from csv_writers import sanitize_point_csv_rows, write_all_footprints_csv, write_footprint_csv

import satellite_planner as sp

_FORMULA = '=HYPERLINK("http://evil","x")'
_RF = {"point_lat": 12.9, "point_lon": 77.6, "pointing_mode": "earth_fixed", "targets": []}
_FOOTPRINT = {
    "sat_id": _FORMULA,
    "sat_name": "@name",
    "sat_lat": 0.0,
    "sat_lon": 56.0,
    "sat_alt_km": 35786.0,
    "nadir_lat": 0.0,
    "nadir_lon": 56.0,
    "footprint_area_km2": 5998131,
    "nadir_rx_power_dbm": -107.11,
    "rx_power_threshold_dbm": -110.0,
    "has_footprint": True,
}


def _result():
    return {
        "columns": ["sat_name", "sat_id", "received_power_dbm"],
        "rows": [["+name", _FORMULA, -12.34]],
    }


def test_point_rows_escape_sat_id_and_sat_name_but_not_numbers():
    columns = ["sat_name", "sat_id", "received_power_dbm"]
    assert sanitize_point_csv_rows(columns, [["-n", _FORMULA, -12.34]]) == [["'-n", "'" + _FORMULA, -12.34]]


def test_point_csv_writer_escapes_sat_id(tmp_path: Path):
    out_path = tmp_path / "point_analysis.csv"
    sp._write_point_analysis_csv_rows(_result(), "2026-01-01T00:00:00Z", out_path, _RF, append=False)

    with open(out_path, newline="", encoding="utf-8") as f:
        row = next(csv.DictReader(f))
    assert row["sat_id"] == "'" + _FORMULA
    assert row["sat_name"] == "'+name"
    assert row["received_power_dbm"] == "-12.34"


def test_escaped_sat_id_is_still_skipped_when_the_same_sample_is_written_again(tmp_path: Path):
    out_path = tmp_path / "point_analysis.csv"
    keys: set[str] = set()
    for _ in range(2):
        sp._write_point_analysis_csv_rows(
            _result(), "2026-01-01T00:00:00Z", out_path, _RF, projection_keys=keys, projection_key_prefix="run-1:t0"
        )

    with open(out_path, newline="", encoding="utf-8") as f:
        assert len(list(csv.DictReader(f))) == 1
    # The key holds the engine's raw id, the same spelling the durable rows use.
    assert any(f":{_FORMULA}:" in key for key in keys)


def test_footprint_csvs_escape_sat_id_and_sat_name(tmp_path: Path):
    single = tmp_path / "footprint.csv"
    write_footprint_csv([_FOOTPRINT], "2026-01-01T00:00:00Z", single)
    every = tmp_path / "footprints_all.csv"
    write_all_footprints_csv([{"timestamp": "2026-01-01T00:00:00Z", "footprints": [_FOOTPRINT]}], every)

    for path in (single, every):
        with open(path, newline="", encoding="utf-8") as f:
            row = next(csv.DictReader(f))
        assert row["sat_id"] == "'" + _FORMULA
        assert row["sat_name"] == "'@name"
