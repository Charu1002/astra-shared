"""Live Point CSV recovers in-process after a CSV write failure (R2-01).

SQLite is written first, so after a CSV write fails the durable rows exist but
the CSV is missing them. The run's next request must repair the CSV (not only a
restart), a failed write must not leave its rows marked as written, a locked CSV
during repair must not fail the run, and a cut-off row must be rewritten.
"""

import csv
import json
import re
import time

import pytest
from astra_shared import live_source_store

import satellite_planner as sp
from tests.test_point_live_csv_commit import _csv_rows, _start_live_point_run, client  # noqa: F401
from tests.test_point_live_initial_sample_durable import _data_rows, live  # noqa: F401


def test_a_failed_poll_csv_write_is_repaired_by_the_runs_next_request(client, tmp_path, monkeypatch):  # noqa: F811
    run_id = _start_live_point_run()
    real_write = sp._write_point_analysis_csv_rows
    calls = []

    def write_fails_on_second_poll(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise PermissionError("point_analysis.csv is open in another application")
        return real_write(*args, **kwargs)

    monkeypatch.setattr(sp, "_write_point_analysis_csv_rows", write_fails_on_second_poll)

    assert client.get(f"/view_poll?run_id={run_id}").status_code == 200
    time.sleep(0.01)
    failed = client.get(f"/view_poll?run_id={run_id}")
    # Main's behaviour is kept: the user is told and the session stops.
    assert failed.status_code == 200
    assert "Cannot write to CSV" in (failed.get_json().get("error") or "")
    assert failed.get_json()["session_active"] is False
    assert live_source_store.retrieve_run(run_id)["point_analysis"]["session_active"] is False
    # The second sample is durable even though its CSV row was not written, and
    # persisting the stop kept every durable key on the run record.
    durable_keys = sorted(row["key"] for row in live_source_store.retrieve_point_projection_rows(run_id))
    assert len(durable_keys) == 2
    assert sorted(live_source_store.retrieve_run(run_id)["point_analysis"]["projection_keys"]) == durable_keys
    assert len(_csv_rows(tmp_path)) == 1

    # The run's next request repairs the CSV in this process (no restart).
    time.sleep(0.01)
    assert client.get(f"/view_poll?run_id={run_id}").status_code == 200
    rows = _csv_rows(tmp_path)
    durable = live_source_store.retrieve_point_projection_rows(run_id)
    assert len(rows) == len(durable) == 2
    assert len({(row["timestamp"], row["sat_id"]) for row in rows}) == 2
    # The repaired row uses the live writer's canonical millisecond timestamp.
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", row["timestamp"]) for row in rows)


def test_a_failed_write_does_not_mark_its_rows_as_written(tmp_path, monkeypatch):
    real_writer = csv.writer

    class WriterThatFailsOnData:
        def __init__(self, stream):
            self._writer = real_writer(stream)
            self._rows = 0

        def writerow(self, row):
            self._rows += 1
            if self._rows > 1:  # the header goes through; the data row fails
                raise OSError("disk full")
            return self._writer.writerow(row)

    monkeypatch.setattr(csv, "writer", WriterThatFailsOnData)
    keys: set[str] = set()
    with pytest.raises(OSError):
        sp._write_point_analysis_csv_rows(
            {"columns": ["sat_id", "rx_power_dbm"], "rows": [["25544", -100.0]]},
            "2026-01-01T00:00:00Z",
            tmp_path / "point_analysis.csv",
            {"clutter_mode": "disabled"},
            append=False,
            projection_keys=keys,
            projection_key_prefix="run-1:2026-01-01T00:00:00.000Z",
        )
    assert keys == set()


def test_a_locked_csv_during_restore_repair_does_not_fail_the_run_and_is_retried(client, tmp_path, monkeypatch):  # noqa: F811
    run_id = _start_live_point_run()
    real_repair = sp._repair_point_csv_projection
    calls = []

    def repair_locked_first_time(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError("point_analysis.csv is open in another application")
        return real_repair(*args, **kwargs)

    monkeypatch.setattr(sp, "_repair_point_csv_projection", repair_locked_first_time)

    assert client.get(f"/view_poll?run_id={run_id}").status_code == 200
    time.sleep(0.01)
    assert client.get(f"/view_poll?run_id={run_id}").status_code == 200
    assert len(calls) == 2  # the repair was not marked done after the locked attempt
    assert live_source_store.retrieve_run(run_id)["_lifecycle_state"] == "active"
    assert len(_csv_rows(tmp_path)) == 2


def test_a_failed_initial_csv_write_keeps_the_run_and_the_first_poll_rebuilds_the_row(live, monkeypatch):  # noqa: F811
    tmp_path, params = live
    real_write = sp._write_point_analysis_csv_rows
    calls = []

    def initial_write_fails(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError("point_analysis.csv is open in another application")
        return real_write(*args, **kwargs)

    monkeypatch.setattr(sp, "_write_point_analysis_csv_rows", initial_write_fails)
    with sp.APP.test_client() as test_client:
        body = test_client.get("/view", query_string=params).get_json()
        assert body.get("ready") is True, body
        run_id = body["run_id"]
        assert live_source_store.retrieve_run(run_id)["_lifecycle_state"] == "active"
        assert [row for path, row in _data_rows(tmp_path) if run_id in str(path)] == []

        time.sleep(0.01)
        assert test_client.get(f"/view_poll?run_id={run_id}").status_code == 200

    run_rows = [row for path, row in _data_rows(tmp_path) if run_id in str(path)]
    durable = live_source_store.retrieve_point_projection_rows(run_id)
    assert len(run_rows) == len(durable) == 2
    assert run_rows[0]["timestamp"] < run_rows[1]["timestamp"]


_COLUMNS = ["sat_id", "rx_power_dbm"]
_TIME = "2026-01-01T00:00:00Z"
_HASH = "1" * 64


def _repair_existing(monkeypatch, tmp_path, csv_text):
    durable = [
        {"key": f"run-1:{_TIME}:SAT-1:{_HASH}", "time_iso": _TIME, "columns": _COLUMNS, "row": ["SAT-1", -80.25]},
        {"key": f"run-1:{_TIME}:SAT-2:{_HASH}", "time_iso": _TIME, "columns": _COLUMNS, "row": ["SAT-2", -91.5]},
    ]
    (tmp_path / "point_analysis.csv").write_text(csv_text, encoding="utf-8")
    monkeypatch.setattr(live_source_store, "retrieve_point_projection_rows", lambda run_id: list(durable))
    monkeypatch.setattr(sp, "resolve_run_output_dir", lambda run_id: tmp_path)
    sp._repair_point_csv_projection("run-1", [], pointing_config_hash=_HASH)
    with (tmp_path / "point_analysis.csv").open(newline="", encoding="utf-8") as stream:
        return [(row["sat_id"], row["rx_power_dbm"]) for row in csv.DictReader(stream)]


def test_repair_rewrites_a_row_cut_off_before_its_last_field(monkeypatch, tmp_path):
    rows = _repair_existing(monkeypatch, tmp_path, f"timestamp,sat_id,rx_power_dbm\n{_TIME},SAT-1\n")
    assert rows == [("SAT-1", "-80.25"), ("SAT-2", "-91.5")]


def test_repair_rewrites_a_row_cut_off_inside_a_value(monkeypatch, tmp_path):
    rows = _repair_existing(monkeypatch, tmp_path, f"timestamp,sat_id,rx_power_dbm\n{_TIME},SAT-1,-80.2\n")
    assert rows == [("SAT-1", "-80.25"), ("SAT-2", "-91.5")]


def test_repair_leaves_an_undamaged_file_to_the_normal_append(monkeypatch, tmp_path):
    original = f"timestamp,sat_id,rx_power_dbm\n{_TIME},SAT-1,-80.25\n"
    rows = _repair_existing(monkeypatch, tmp_path, original)
    assert rows == [("SAT-1", "-80.25"), ("SAT-2", "-91.5")]
    # The good row is untouched (the file was appended to, not rewritten).
    assert (tmp_path / "point_analysis.csv").read_text(encoding="utf-8").startswith(original)


# R3-01: a missing, cut-off or wrong header is damage too, rebuilt atomically.


@pytest.mark.parametrize(
    "csv_text",
    [
        "",  # the header write failed before anything landed
        f"timestamp,sat_id,rx_po\n{_TIME},SAT-1,-80.25\n",  # header cut off
        f"timestamp,sat,power\n{_TIME},SAT-1,-80.25\n",  # wrong header
    ],
)
def test_repair_rebuilds_a_file_with_a_damaged_header(monkeypatch, tmp_path, csv_text):
    rows = _repair_existing(monkeypatch, tmp_path, csv_text)
    assert rows == [("SAT-1", "-80.25"), ("SAT-2", "-91.5")]
    with (tmp_path / "point_analysis.csv").open(newline="", encoding="utf-8") as stream:
        assert next(csv.reader(stream)) == ["timestamp", "sat_id", "rx_power_dbm"]
    assert not (tmp_path / "point_analysis.csv.repair-tmp").exists()


def test_a_failed_header_rebuild_leaves_the_old_file(monkeypatch, tmp_path):
    original = f"timestamp,sat_id,rx_po\n{_TIME},SAT-1,-80.25\n"

    def replace_fails(*args, **kwargs):
        raise PermissionError("point_analysis.csv is open in another application")

    monkeypatch.setattr(sp.os, "replace", replace_fails)
    with pytest.raises(PermissionError):
        _repair_existing(monkeypatch, tmp_path, original)
    assert (tmp_path / "point_analysis.csv").read_text(encoding="utf-8") == original
    assert not (tmp_path / "point_analysis.csv.repair-tmp").exists()


def test_the_live_writer_writes_the_header_into_an_empty_file(tmp_path):
    out_path = tmp_path / "point_analysis.csv"
    out_path.write_text("", encoding="utf-8")
    sp._write_point_analysis_csv_rows(
        {"columns": ["sat_id", "rx_power_dbm"], "rows": [["25544", -100.0]]},
        _TIME,
        out_path,
        {"clutter_mode": "disabled"},
        append=True,
    )
    with out_path.open(newline="", encoding="utf-8") as stream:
        assert [(row["sat_id"], row["rx_power_dbm"]) for row in csv.DictReader(stream)] == [("25544", "-100.0")]


def _fail_second_csv_write(monkeypatch):
    real_write = sp._write_point_analysis_csv_rows
    calls = []

    def write_fails_on_second_poll(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise PermissionError("point_analysis.csv is open in another application")
        return real_write(*args, **kwargs)

    monkeypatch.setattr(sp, "_write_point_analysis_csv_rows", write_fails_on_second_poll)


@pytest.mark.parametrize("report", ["/access_report", "/time_series_plot"])
def test_a_report_after_a_failed_csv_write_reads_every_stored_sample(client, tmp_path, monkeypatch, report):  # noqa: F811
    # After the failure the browser stops polling, so the report itself must
    # repair the CSV before reading it.
    run_id = _start_live_point_run()
    _fail_second_csv_write(monkeypatch)
    client.get(f"/view_poll?run_id={run_id}")
    time.sleep(0.01)
    client.get(f"/view_poll?run_id={run_id}")
    assert len(_csv_rows(tmp_path)) == 1

    response = client.get(f"{report}?run_id={run_id}")
    assert response.status_code == 200
    rows = _csv_rows(tmp_path)
    assert len(rows) == len(live_source_store.retrieve_point_projection_rows(run_id)) == 2


def test_another_users_report_does_not_touch_the_runs_csv(client, tmp_path, monkeypatch):  # noqa: F811
    run_id = _start_live_point_run()
    _fail_second_csv_write(monkeypatch)
    client.get(f"/view_poll?run_id={run_id}")
    time.sleep(0.01)
    client.get(f"/view_poll?run_id={run_id}")
    other = sp.APP.test_client()
    with other.session_transaction() as sess:
        sess["user"] = {"sub": "someone-else"}
    other.get(f"/access_report?run_id={run_id}")
    assert len(_csv_rows(tmp_path)) == 1


def test_a_repair_refreshes_the_csv_export_manifest(client, tmp_path, monkeypatch):  # noqa: F811
    # Each sample has one clutter lookup without data; after the repair the
    # manifest must count both samples, as the live writer would have.
    monkeypatch.setattr(
        sp,
        "_radio_point_analysis_bulk",
        lambda *args, **kwargs: {
            "columns": ["sat_id", "sat_name", "rx_power_dbm"],
            "rows": [["25544", "ISS", -100.0]],
            "clutter_counts": {"total": 1, "data_unavailable": 1, "rasterio_unavailable": False},
        },
    )
    run_id = _start_live_point_run(clutter_mode=sp.CLUTTER_MODE_WORLDCOVER)
    _fail_second_csv_write(monkeypatch)
    client.get(f"/view_poll?run_id={run_id}")
    time.sleep(0.01)
    client.get(f"/view_poll?run_id={run_id}")
    manifest_path = tmp_path / "point_analysis.meta.json"
    notices = json.loads(manifest_path.read_text(encoding="utf-8"))["clutter"]["notices"]
    assert [(n["count"], n["total"]) for n in notices] == [(1, 1)]

    time.sleep(0.01)
    client.get(f"/view_poll?run_id={run_id}")  # the run's next request repairs
    assert len(_csv_rows(tmp_path)) == 2
    notices = json.loads(manifest_path.read_text(encoding="utf-8"))["clutter"]["notices"]
    assert [(n["count"], n["total"]) for n in notices] == [(2, 2)]


# R3-01: every run-scoped reader of the CSV repairs it first, and the manifest
# heals even when no row had to be rewritten.


def _fail_csv_on_second_poll(client, tmp_path, monkeypatch, run_id):  # noqa: F811
    _fail_second_csv_write(monkeypatch)
    client.get(f"/view_poll?run_id={run_id}")
    time.sleep(0.01)
    client.get(f"/view_poll?run_id={run_id}")
    assert len(_csv_rows(tmp_path)) == 1


def test_the_csv_download_after_a_failed_csv_write_has_every_stored_sample(client, tmp_path, monkeypatch):  # noqa: F811
    run_id = _start_live_point_run()
    _fail_csv_on_second_poll(client, tmp_path, monkeypatch, run_id)

    response = client.get(f"/rf_log?run_id={run_id}")
    assert response.status_code == 200
    served = list(csv.DictReader(response.get_data(as_text=True).splitlines()))
    response.close()
    assert len(served) == len(live_source_store.retrieve_point_projection_rows(run_id)) == 2


def _clutter_run(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(
        sp,
        "_radio_point_analysis_bulk",
        lambda *args, **kwargs: {
            "columns": ["sat_id", "sat_name", "rx_power_dbm"],
            "rows": [["25544", "ISS", -100.0]],
            "clutter_counts": {"total": 1, "data_unavailable": 1, "rasterio_unavailable": False},
        },
    )
    return _start_live_point_run(clutter_mode=sp.CLUTTER_MODE_WORLDCOVER)


def _manifest_counts(tmp_path):
    notices = json.loads((tmp_path / "point_analysis.meta.json").read_text(encoding="utf-8"))["clutter"]["notices"]
    return [(n["count"], n["total"]) for n in notices]


def _fail_second_manifest_write(monkeypatch):
    # The rows of the second poll land; only its manifest write fails.
    real_manifest = sp.write_export_manifest
    calls = []

    def manifest_fails_on_second_poll(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise PermissionError("point_analysis.meta.json is open in another application")
        return real_manifest(*args, **kwargs)

    monkeypatch.setattr(sp, "write_export_manifest", manifest_fails_on_second_poll)


def test_the_manifest_download_after_a_failed_manifest_write_is_healed(client, tmp_path, monkeypatch):  # noqa: F811
    run_id = _clutter_run(client, monkeypatch)
    _fail_second_manifest_write(monkeypatch)
    client.get(f"/view_poll?run_id={run_id}")
    time.sleep(0.01)
    client.get(f"/view_poll?run_id={run_id}")
    assert len(_csv_rows(tmp_path)) == 2  # every row landed
    assert _manifest_counts(tmp_path) == [(1, 1)]  # but the manifest is one sample behind

    response = client.get(f"/rf_log?run_id={run_id}&download=manifest")
    assert response.status_code == 200
    served = json.loads(response.get_data(as_text=True))
    response.close()
    assert [(n["count"], n["total"]) for n in served["clutter"]["notices"]] == [(2, 2)]


def test_the_runs_next_request_heals_a_failed_manifest_write(client, tmp_path, monkeypatch):  # noqa: F811
    run_id = _clutter_run(client, monkeypatch)
    _fail_second_manifest_write(monkeypatch)
    client.get(f"/view_poll?run_id={run_id}")
    time.sleep(0.01)
    client.get(f"/view_poll?run_id={run_id}")
    assert _manifest_counts(tmp_path) == [(1, 1)]

    time.sleep(0.01)
    client.get(f"/view_poll?run_id={run_id}")  # the run's next request repairs
    # The failed write stopped the session (main's behaviour), so this request
    # writes no sample of its own; the repair healed the manifest.
    assert _manifest_counts(tmp_path) == [(2, 2)]
    assert len(_csv_rows(tmp_path)) == 2


def test_save_project_repairs_the_runs_csv_before_copying_it(client, tmp_path, monkeypatch):  # noqa: F811
    run_id = _start_live_point_run()
    _fail_csv_on_second_poll(client, tmp_path, monkeypatch, run_id)
    project_root = tmp_path / "projects"
    monkeypatch.setattr(sp, "PROJECTS_DIR", project_root)
    monkeypatch.setattr(sp, "get_project_dir", lambda name, user_id=None: project_root / name)
    copied = []
    monkeypatch.setattr(sp, "_do_save_project", lambda data, user_id=None: copied.append(len(_csv_rows(tmp_path))))

    response = client.post(
        "/save_project",
        json={"name": "saved-point-run", "run_id": run_id, "rf": {"rf_schema_version": 1, "clutter_mode": "disabled"}},
    )
    assert response.status_code == 200, response.get_json()
    deadline = time.time() + 5
    while not copied and time.time() < deadline:
        time.sleep(0.01)
    # The CSV the save thread starts from already holds every stored sample.
    assert copied == [2]
