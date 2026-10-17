"""Point CSV repair dedupes on (instant, sat_id, pointing_config_hash), like the
durable projection key, without adding a hash column to the CSV."""

import csv

from astra_shared import live_source_store

import satellite_planner as sp

_COLUMNS = ["sat_id", "rx_power_dbm"]
_TIME = "2026-01-01T00:00:00Z"
_H1 = "1" * 64
_H2 = "2" * 64


def _durable(sat_id, config_hash, rx):
    return {"key": f"run-1:{_TIME}:{sat_id}:{config_hash}", "time_iso": _TIME, "columns": _COLUMNS, "row": [sat_id, rx]}


def _repair(monkeypatch, tmp_path, durable_rows, run_hash, stored_rows=None):
    monkeypatch.setattr(live_source_store, "retrieve_point_projection_rows", lambda run_id: list(durable_rows))
    monkeypatch.setattr(sp, "resolve_run_output_dir", lambda run_id: tmp_path)
    sp._repair_point_csv_projection("run-1", stored_rows or [], pointing_config_hash=run_hash)
    with (tmp_path / "point_analysis.csv").open(newline="", encoding="utf-8") as stream:
        return [(row["sat_id"], row["rx_power_dbm"]) for row in csv.DictReader(stream)]


def test_same_instant_and_satellite_under_two_configs_are_two_rows(monkeypatch, tmp_path):
    rows = _repair(monkeypatch, tmp_path, [_durable("SAT-1", _H1, -80.0), _durable("SAT-1", _H2, -90.0)], _H1)
    assert rows == [("SAT-1", "-80.0"), ("SAT-1", "-90.0")]


def test_existing_csv_rows_count_as_the_runs_config(monkeypatch, tmp_path):
    (tmp_path / "point_analysis.csv").write_text(f"timestamp,sat_id,rx_power_dbm\n{_TIME},SAT-1,-80.0\n", encoding="utf-8")
    rows = _repair(monkeypatch, tmp_path, [_durable("SAT-1", _H1, -80.0), _durable("SAT-1", _H2, -90.0)], _H1)
    # The file's row is the run's own (H1) sample; only the H2 sample is added.
    assert rows == [("SAT-1", "-80.0"), ("SAT-1", "-90.0")]


def test_a_run_hash_missing_from_the_durable_keys_never_writes_a_second_copy(monkeypatch, tmp_path):
    rows = _repair(
        monkeypatch,
        tmp_path,
        [_durable("SAT-1", _H2, -90.0)],
        _H1,
        stored_rows=[{"time_iso": _TIME, "columns": _COLUMNS, "rows": [["SAT-1", -90.0]]}],
    )
    assert rows == [("SAT-1", "-90.0")]
