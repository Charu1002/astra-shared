"""usage_log.py: the Run Simulation usage writer.

Best-effort, single-writer CSV: header on a new file, one sanitised row per
run, rotation at MAX_DATA_ROWS into a single previous file, a rotation blocked
by a Windows reader deferred rather than dropping the row, and never raising
into the run path.
"""

import csv
import json
from pathlib import Path

import pytest

import usage_log


@pytest.fixture
def log_dir(tmp_path, monkeypatch):
    """Point the writer at a fresh directory with a fresh row counter."""
    monkeypatch.setattr(usage_log, "USAGE_DIR", tmp_path)
    monkeypatch.setattr(usage_log, "ACTIVE", tmp_path / "usage_log.csv")
    monkeypatch.setattr(usage_log, "PREV", tmp_path / "usage_log.1.csv")
    monkeypatch.setattr(usage_log, "_counter", None)
    monkeypatch.setattr(usage_log, "ENABLED", True)
    return tmp_path


def _rows(path: Path) -> list[list[str]]:
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.reader(f))


def _synthetic(**rf):
    return {
        "constellation": {
            "mode": "synthetic",
            "synthetic": {"num_planes": 6, "sats_per_plane": 11, "altitude_km": 550,
                          "inclination_deg": 53, "pattern": "delta"},
        },
        "analysis": {"mode": "coverage", "coverage": {"lat": 12.9, "lon": 77.6, "duration_h": 6, "step_s": 60}},
        "rf": {"frequency_ghz": 12, "eirp_dbw": 70, "bandwidth_mhz": 10, "rx_gain_dbi": 0,
               "antenna_model": "gaussian", **rf},
    }


def test_new_file_gets_the_current_header_and_one_row_per_run(log_dir):
    usage_log.log_run("alice", _synthetic(), source_ip="10.0.0.5", user_sub="sub-alice")
    usage_log.log_run("bob", _synthetic(), source_ip="10.0.0.6", user_sub="sub-bob")

    rows = _rows(log_dir / "usage_log.csv")
    assert rows[0] == usage_log.HEADER == usage_log.HEADER_V2
    assert len(rows) == 3
    row = dict(zip(rows[0], rows[1]))
    assert row["user_name"] == "alice"
    assert (row["source_ip"], row["user_sub"]) == ("10.0.0.5", "sub-alice")
    assert row["constellation_type"] == "synthetic" and row["analysis_mode"] == "coverage"
    assert row["num_satellites_configured"] == "66" and row["num_planes"] == "6"
    assert (row["freq_ghz"], row["eirp_dbw"], row["bandwidth_mhz"], row["rx_gain_dbi"]) == ("12", "70", "10", "0")
    assert row["time"].endswith("Z") and len(row["run_id"]) == 16
    assert rows[1][1] != rows[2][1]  # run ids are unique


def test_existing_file_keeps_its_header(log_dir):
    """The writer appends to an existing file without rewriting its header.
    This is why a v1-headed file holds v2 rows; the reader must cope (see
    test_manage_usage_mixed_schema)."""
    with open(log_dir / "usage_log.csv", "w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerow(usage_log.HEADER_V1)

    usage_log.log_run("alice", _synthetic(), user_sub="sub-alice")

    rows = _rows(log_dir / "usage_log.csv")
    assert rows[0] == usage_log.HEADER_V1
    assert len(rows[1]) == len(usage_log.HEADER_V2)


@pytest.mark.parametrize(
    "config, sats, planes, details",
    [
        (
            {"constellation": {"mode": "live", "live": {"constellation": 52, "tle_source": "celestrak", "max_sats": 200}},
             "analysis": {"mode": "point", "point": {"lat": 1.5, "lon": 2.5, "min_el": 10}}, "rf": {}},
            "200", "", {"live_constellation": 52, "tle_source": "celestrak", "max_sats": 200,
                        "lat": 1.5, "lon": 2.5, "min_el": 10},
        ),
        (
            {"constellation": {"mode": "geo", "geo": {"source": "manual", "satellites": [{}, {}, {}],
                                                     "multibeam_enabled": True}},
             "analysis": {"mode": "footprint", "footprint": {"rx_power_threshold_dbm": -115}}, "rf": {}},
            "3", "", {"geo_source": "manual", "multibeam_enabled": True, "rx_power_threshold_dbm": -115},
        ),
        (
            {"constellation": {"mode": "geo", "geo": {"source": "preset", "max_sats": 50}},
             "analysis": {"mode": "coverage", "coverage": {}}, "rf": {}},
            "50", "", {"geo_source": "preset", "geo_max_sats": 50},
        ),
        (
            {"constellation": {"mode": "fixed", "fixed": {"lat": 0, "lon": 80, "alt_km": 500}},
             "analysis": {"mode": "point", "point": {}}, "rf": {}},
            "1", "", {"fixed_lat": 0, "fixed_lon": 80, "fixed_alt_km": 500},
        ),
    ],
)
def test_columns_and_details_per_mode(log_dir, config, sats, planes, details):
    usage_log.log_run("u", config)

    rows = _rows(log_dir / "usage_log.csv")
    row = dict(zip(rows[0], rows[1]))
    assert row["num_satellites_configured"] == sats
    assert row["num_planes"] == planes
    assert json.loads(row["details"]) == details


def test_details_json_survives_separators_and_unicode(log_dir):
    cfg = _synthetic()
    cfg["constellation"]["synthetic"]["pattern"] = 'a;b=c,"d" ü'

    usage_log.log_run("u", cfg)

    row = dict(zip(*_rows(log_dir / "usage_log.csv")[:2]))
    assert json.loads(row["details"])["pattern"] == 'a;b=c,"d" ü'


@pytest.mark.parametrize("name", ["=HYPERLINK(1)", "+1", "-cmd", "@SUM(A1)"])
def test_text_fields_are_guarded_against_formula_injection(log_dir, name):
    usage_log.log_run(name, _synthetic(), source_ip="=1+1", user_sub="@x")

    row = dict(zip(*_rows(log_dir / "usage_log.csv")[:2]))
    assert row["user_name"] == "'" + name
    assert row["source_ip"] == "'=1+1"
    assert row["user_sub"] == "'@x"


def test_numeric_fields_keep_their_sign(log_dir):
    usage_log.log_run("u", _synthetic(eirp_dbw=-3, rx_gain_dbi=-1.5))

    row = dict(zip(*_rows(log_dir / "usage_log.csv")[:2]))
    assert (row["eirp_dbw"], row["rx_gain_dbi"]) == ("-3", "-1.5")


def test_newlines_never_split_a_row(log_dir):
    usage_log.log_run("multi\r\nline", _synthetic(), user_sub="a\nb")

    rows = _rows(log_dir / "usage_log.csv")
    assert len(rows) == 2
    row = dict(zip(*rows))
    assert row["user_name"] == "multi  line" and row["user_sub"] == "a b"


def test_rotation_keeps_two_files_and_never_drops_a_row(log_dir, monkeypatch):
    monkeypatch.setattr(usage_log, "MAX_DATA_ROWS", 3)

    for i in range(8):
        usage_log.log_run(f"user{i}", _synthetic())

    active, prev = _rows(log_dir / "usage_log.csv"), _rows(log_dir / "usage_log.1.csv")
    assert active[0] == prev[0] == usage_log.HEADER  # each file starts with a header
    assert [r[2] for r in prev[1:]] == ["user3", "user4", "user5"]
    assert [r[2] for r in active[1:]] == ["user6", "user7"]  # users 0-2 rotated out with the oldest file
    assert sorted(p.name for p in log_dir.iterdir()) == ["usage_log.1.csv", "usage_log.csv"]


def test_rotation_blocked_by_a_reader_appends_anyway(log_dir, monkeypatch):
    """Windows: a reader holding the file makes the rename fail. The row must
    still be written, and rotation retried on the next run."""
    monkeypatch.setattr(usage_log, "MAX_DATA_ROWS", 2)
    for i in range(2):
        usage_log.log_run(f"user{i}", _synthetic())

    real_replace = usage_log.os.replace
    calls = {"n": 0}

    def locked(src, dst):
        calls["n"] += 1
        raise PermissionError("file in use")

    monkeypatch.setattr(usage_log.os, "replace", locked)
    monkeypatch.setattr(usage_log.time, "sleep", lambda _s: None)
    usage_log.log_run("user2", _synthetic())

    assert calls["n"] > 0
    assert [r[2] for r in _rows(log_dir / "usage_log.csv")[1:]] == ["user0", "user1", "user2"]
    assert not (log_dir / "usage_log.1.csv").exists()

    monkeypatch.setattr(usage_log.os, "replace", real_replace)
    usage_log.log_run("user3", _synthetic())  # lock released: rotation happens now

    assert [r[2] for r in _rows(log_dir / "usage_log.1.csv")[1:]] == ["user0", "user1", "user2"]
    assert [r[2] for r in _rows(log_dir / "usage_log.csv")[1:]] == ["user3"]


def test_counter_resumes_from_an_existing_file(log_dir, monkeypatch):
    """A restarted process counts the rows already on disk before rotating."""
    monkeypatch.setattr(usage_log, "MAX_DATA_ROWS", 3)
    with open(log_dir / "usage_log.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(usage_log.HEADER)
        for i in range(3):
            w.writerow([f"r{i}"] + [""] * (len(usage_log.HEADER) - 1))

    usage_log.log_run("next", _synthetic())

    assert len(_rows(log_dir / "usage_log.1.csv")) == 4
    assert [r[2] for r in _rows(log_dir / "usage_log.csv")[1:]] == ["next"]


def test_disabled_logging_writes_nothing(log_dir, monkeypatch):
    monkeypatch.setattr(usage_log, "ENABLED", False)

    usage_log.log_run("alice", _synthetic())

    assert not (log_dir / "usage_log.csv").exists()


def test_log_run_never_raises_into_the_run(log_dir, monkeypatch, capsys):
    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(usage_log, "_append_row", boom)

    usage_log.log_run("alice", _synthetic())  # must not raise

    assert "[usage_log] failed" in capsys.readouterr().out
