"""Live Point CSV: every committed /view_poll sample lands in point_analysis.csv.

Regression for the round-1 P1: the committed branch pre-registered the sample's
projection keys, so the CSV writer skipped every row and only the header was
written during a continuous live session.
"""

import csv
import datetime as dt
import re
import time
import uuid
from pathlib import Path

import pytest
from astra_shared import live_source_store
from flask import session

import satellite_planner as sp
from progress_state import UserState

USER_ID = "point-csv-commit-user"
ISS_L1 = "1 25544U 98067A   24168.55834491  .00016717  00000+0  30443-3 0  9998"
ISS_L2 = "2 25544  51.6416  16.4891 0005051 113.7533  12.0918 15.49515343457566"
_COLUMNS = ["sat_id", "sat_name", "rx_power_dbm", "serving_target_id", "serving_target", "beam_idle"]


@pytest.fixture
def client(monkeypatch, tmp_path):
    data_dir = Path(sp.BASE_DIR) / ".pytest-tmp" / f"ui-point-csv-{uuid.uuid4().hex}"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ASTRA_DATA_DIR", str(data_dir))
    live_source_store.init_schema()
    monkeypatch.setattr(sp, "resolve_run_output_dir", lambda run_id, create=True: tmp_path)
    monkeypatch.setattr(
        sp,
        "_radio_point_analysis_bulk",
        lambda *args, **kwargs: {"columns": list(_COLUMNS), "rows": [["25544", "ISS", -100.0, "T1", "Bengaluru", False]]},
    )
    sp.APP.config["TESTING"] = True
    sp._USER_STATES.pop(USER_ID, None)
    with sp.APP.test_client() as test_client:
        with test_client.session_transaction() as sess:
            sess["user"] = {"sub": USER_ID}
        yield test_client


def _start_live_point_run(clutter_mode="disabled"):
    payload = {
        "source": "tle_list",
        "provider": "user_tle",
        "satellites": [{"norad_id": 25544, "satname": "ISS", "line1": ISS_L1, "line2": ISS_L2}],
    }
    payload_id = live_source_store.store_payload("tle_list", payload)
    us = sp.get_user_state(USER_ID)
    start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)
    us.sim_start_time = start
    us.point_analysis_session_active = True
    us.point_analysis_session_start = start
    us.point_analysis_session_duration = 1800.0
    us.point_analysis_ground = (12.9716, 77.5946)
    us.point_analysis_rf_params = {
        "min_el_deg": 10,
        "freq_hz": 12e9,
        "rf_schema_version": 1,
        "clutter_mode": clutter_mode,
        "clutter_percentile": None if clutter_mode == "disabled" else 50.0,
    }
    us.session_tles = {"source": "tle_list", "provider": "user_tle", "satellites": payload["satellites"]}
    with sp.APP.test_request_context(f"/view?const_mode=live&live_source=tle_list&payload_id={payload_id}"):
        session["user"] = {"sub": USER_ID}
        return sp._store_new_live_run(
            {"const_mode": "live", "live_source": "tle_list", "payload_id": payload_id},
            {**payload, "_payload_id": payload_id},
            us,
            "point",
        )


def _csv_rows(tmp_path):
    with (tmp_path / "point_analysis.csv").open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def test_two_committed_live_polls_both_write_their_csv_rows(client, tmp_path):
    run_id = _start_live_point_run()
    assert run_id

    first = client.get(f"/view_poll?run_id={run_id}")
    time.sleep(0.01)  # a distinct millisecond, so the second poll is a new sample
    second = client.get(f"/view_poll?run_id={run_id}")

    assert first.status_code == 200 and second.status_code == 200
    rows = _csv_rows(tmp_path)
    assert len(rows) == 2
    assert [row["sat_id"] for row in rows] == ["25544", "25544"]
    assert rows[0]["timestamp"] != rows[1]["timestamp"]
    # The durable projection holds the same two samples the CSV shows.
    assert len(live_source_store.retrieve_point_projection_rows(run_id)) == 2


def test_already_committed_retry_heals_once_and_later_polls_keep_writing(client, tmp_path, monkeypatch):
    # The second poll's durable commit lands but its CSV write is reported as
    # not done (a crash or a parallel attempt won the CAS): the retry branch
    # repairs the CSV from the durable rows without a second copy, and the next
    # normal committed poll still writes its own row.
    run_id = _start_live_point_run()
    real_update = sp._update_new_live_run
    calls = []

    def update_then_report_already_committed(*args, **kwargs):
        status = real_update(*args, **kwargs)
        calls.append(status)
        return "already_committed" if len(calls) == 2 else status

    monkeypatch.setattr(sp, "_update_new_live_run", update_then_report_already_committed)

    for _ in range(3):
        client.get(f"/view_poll?run_id={run_id}")
        time.sleep(0.01)

    rows = _csv_rows(tmp_path)
    assert calls == ["committed", "committed", "committed"]
    assert len(rows) == 3
    assert len({(row["timestamp"], row["sat_id"]) for row in rows}) == 3


def test_restart_rebuilds_a_lost_csv_and_the_next_poll_appends_once(client, tmp_path, monkeypatch):
    run_id = _start_live_point_run()
    client.get(f"/view_poll?run_id={run_id}")
    time.sleep(0.01)
    client.get(f"/view_poll?run_id={run_id}")
    (tmp_path / "point_analysis.csv").unlink()

    # A new process: a fresh UserState with an empty run registry, and a fresh
    # app context (the test client preserves the last request's `g`).
    us = UserState()
    with sp.APP.app_context(), sp.APP.test_request_context(f"/view_poll?run_id={run_id}"):
        session["user"] = {"sub": USER_ID}
        sp._restore_new_live_run_from_request(us, "point")

    rows = _csv_rows(tmp_path)
    assert len(rows) == 2
    assert len({(row["timestamp"], row["sat_id"]) for row in rows}) == 2
    # Rebuilt rows use the live writer's canonical millisecond timestamp.
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", row["timestamp"]) for row in rows)

    # The restored run keeps recording: the next poll appends exactly one row.
    monkeypatch.setattr(sp, "get_user_state", lambda user_id=None: us)
    time.sleep(0.01)
    assert client.get(f"/view_poll?run_id={run_id}").status_code == 200
    rows = _csv_rows(tmp_path)
    assert len(rows) == 3
    assert len({(row["timestamp"], row["sat_id"]) for row in rows}) == 3
