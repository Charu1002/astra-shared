"""R6-08: a same-millisecond live Point poll is classified per satellite.

An exact retry has the same four-part projection keys (run, instant, sat_id,
pointing config) with the same semantic content as the records already accepted
for that instant; anything added, missing or different is point_time_collision.
"""

import datetime as dt
import uuid
from pathlib import Path

import pytest
from astra_shared import live_source_store
from flask import session

import satellite_planner as sp
from progress_state import UserState

USER_ID = "point-same-instant-user"
ISS_L1 = "1 25544U 98067A   24168.55834491  .00016717  00000+0  30443-3 0  9998"
ISS_L2 = "2 25544  51.6416  16.4891 0005051 113.7533  12.0918 15.49515343457566"
COLUMNS = ["timestamp", "sat_id", "sat_name", "rx_power_dbm", "serving_target_id", "transition_type"]
RF = {"min_el_deg": 10, "freq_hz": 12e9, "rf_schema_version": 1, "clutter_mode": "disabled"}
T0 = "2026-10-05T04:30:00.123Z"


def _result(*rows):
    return {"columns": list(COLUMNS), "rows": [list(row) for row in rows]}


def _row(sat_id="25544", rx="-100.000", transition="initial", stamp=T0):
    return [stamp, sat_id, "ISS", rx, "T1", transition]


def _state_with(result, time_iso=T0):
    us = UserState()
    us.live_point_analysis_csv_rows = [{"time_iso": time_iso, **result}] if result["rows"] else []
    us.last_point_analysis_instant_ms = 1
    us.last_point_analysis_semantic_hash = sp._point_semantic_content_hash(result) if result["rows"] else None
    return us


@pytest.fixture(autouse=True)
def _empty_durable_store(monkeypatch):
    monkeypatch.setattr(sp.live_source_store, "retrieve_point_projection_rows", lambda run_id: [])


def test_the_same_rows_are_a_retry():
    us = _state_with(_result(_row()))
    assert sp._classify_point_same_instant(us, "run-1", T0, RF, _result(_row())) == "retry"


def test_transition_decoration_and_number_spelling_do_not_make_a_collision():
    # The retry runs after its own commit advanced the handover state, so its
    # transition differs; "-100.0" and "-100.000" are the same value.
    us = _state_with(_result(_row()))
    retry = _result(_row(rx="-100.0", transition="same_target", stamp="2026-10-05T04:30:00.123456Z"))
    assert sp._classify_point_same_instant(us, "run-1", T0, RF, retry) == "retry"


def test_a_different_value_for_one_satellite_is_a_collision():
    us = _state_with(_result(_row(), _row(sat_id="99999")))
    changed = _result(_row(), _row(sat_id="99999", rx="-101.000"))
    assert sp._classify_point_same_instant(us, "run-1", T0, RF, changed) == "collision"


def test_an_added_or_missing_satellite_is_a_collision():
    us = _state_with(_result(_row()))
    assert sp._classify_point_same_instant(us, "run-1", T0, RF, _result(_row(), _row(sat_id="99999"))) == "collision"
    us = _state_with(_result(_row(), _row(sat_id="99999")))
    assert sp._classify_point_same_instant(us, "run-1", T0, RF, _result(_row())) == "collision"


def test_two_empty_samples_are_a_retry_and_empty_versus_rows_is_a_collision():
    empty = _result()
    assert sp._classify_point_same_instant(_state_with(empty), "run-1", T0, RF, empty) == "retry"
    assert sp._classify_point_same_instant(_state_with(empty), "run-1", T0, RF, _result(_row())) == "collision"
    assert sp._classify_point_same_instant(_state_with(_result(_row())), "run-1", T0, RF, empty) == "collision"


def test_another_pointing_config_is_another_key_and_a_collision(monkeypatch):
    # The durable rows carry the pointing config they were committed under.
    stored = sp._point_projection_rows("run-1", T0, RF, _result(_row()))
    monkeypatch.setattr(sp.live_source_store, "retrieve_point_projection_rows", lambda run_id: stored)
    other_rf = {**RF, "pointing_mode": "earth_fixed", "targets": [{"target_id": "T9", "target_lat": 1, "target_lon": 2}]}
    assert sp._classify_point_same_instant(UserState(), "run-1", T0, other_rf, _result(_row())) == "collision"


def test_the_durable_rows_are_the_authority_after_a_restart(monkeypatch):
    # A new process: no rows in memory, and its run-wide hash is from an older
    # format. The durable per-satellite projection rows decide.
    stored = sp._point_projection_rows("run-1", T0, RF, _result(_row()))
    monkeypatch.setattr(sp.live_source_store, "retrieve_point_projection_rows", lambda run_id: stored)
    us = UserState()
    us.last_point_analysis_semantic_hash = "an-older-format-hash"
    assert sp._classify_point_same_instant(us, "run-1", T0, RF, _result(_row())) == "retry"
    assert sp._classify_point_same_instant(us, "run-1", T0, RF, _result(_row(rx="-90.000"))) == "collision"


def test_rows_of_another_instant_or_run_are_not_records_of_this_one(monkeypatch):
    other = sp._point_projection_rows("run-1", "2026-10-05T04:30:01.000Z", RF, _result(_row()))
    other += sp._point_projection_rows("run-2", T0, RF, _result(_row()))
    monkeypatch.setattr(sp.live_source_store, "retrieve_point_projection_rows", lambda run_id: other)
    assert sp._classify_point_same_instant(UserState(), "run-1", T0, RF, _result()) == "retry"
    assert sp._classify_point_same_instant(UserState(), "run-1", T0, RF, _result(_row())) == "collision"


def test_an_unreadable_store_with_nothing_in_memory_falls_back_to_the_run_hash(monkeypatch):
    def unreadable(run_id):
        raise OSError("disk gone")

    monkeypatch.setattr(sp.live_source_store, "retrieve_point_projection_rows", unreadable)
    us = UserState()
    us.last_point_analysis_semantic_hash = sp._point_semantic_content_hash(_result(_row()))
    assert sp._classify_point_same_instant(us, "run-1", T0, RF, _result(_row())) == "retry"
    assert sp._classify_point_same_instant(us, "run-1", T0, RF, _result(_row(rx="-90.000"))) == "collision"


# --- /view_poll end to end, with a frozen clock -----------------------------


class _FrozenDatetime(dt.datetime):
    instant = dt.datetime(2026, 10, 5, 4, 30, 0, 123000, tzinfo=dt.timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.instant if tz is None else cls.instant.astimezone(tz)


@pytest.fixture
def client(monkeypatch, tmp_path):
    data_dir = Path(sp.BASE_DIR) / ".pytest-tmp" / f"ui-point-same-instant-{uuid.uuid4().hex}"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ASTRA_DATA_DIR", str(data_dir))
    live_source_store.init_schema()
    monkeypatch.undo()  # drop the autouse empty-store stub: use the real store here
    monkeypatch.setenv("ASTRA_DATA_DIR", str(data_dir))
    monkeypatch.setattr(sp, "resolve_run_output_dir", lambda run_id, create=True: tmp_path)
    monkeypatch.setattr(sp._dt, "datetime", _FrozenDatetime)
    # sgp4 is not needed: positions are stubbed below, so the restored run only
    # has to carry its satellites.
    monkeypatch.setattr(sp, "_build_satrecs_from_tles", lambda tles: [{"id": "25544", "name": "ISS"}])
    monkeypatch.setattr(
        sp, "propagate_satellite_positions",
        lambda sim_time, satellites=None, user_id=None, pointing_mode=None: [
            {"id": "25544", "name": "ISS", "lat": 12.0, "lon": 77.0, "alt_km": 420.0, "vel_x": 0.0, "vel_y": 7.6, "vel_z": 0.0}
        ],
    )
    engine = {"rows": [["25544", "ISS", -100.0, "T1", "initial"]]}
    monkeypatch.setattr(
        sp, "_radio_point_analysis_bulk",
        lambda *args, **kwargs: {
            "columns": ["sat_id", "sat_name", "rx_power_dbm", "serving_target_id", "transition_type"],
            "rows": [list(row) for row in engine["rows"]],
        },
    )
    sp.APP.config["TESTING"] = True
    sp._USER_STATES.pop(USER_ID, None)
    with sp.APP.test_client() as test_client:
        with test_client.session_transaction() as sess:
            sess["user"] = {"sub": USER_ID}
        yield test_client, engine


def _start_live_point_run():
    payload = {
        "source": "tle_list",
        "provider": "user_tle",
        "satellites": [{"norad_id": 25544, "satname": "ISS", "line1": ISS_L1, "line2": ISS_L2}],
    }
    payload_id = live_source_store.store_payload("tle_list", payload)
    us = sp.get_user_state(USER_ID)
    start = _FrozenDatetime.instant - dt.timedelta(seconds=1)
    us.sim_start_time = start
    us.point_analysis_session_active = True
    us.point_analysis_session_start = start
    us.point_analysis_session_duration = 1800.0
    us.point_analysis_ground = (12.9716, 77.5946)
    us.point_analysis_rf_params = dict(RF)
    us.constellation_sats = [{"id": "25544"}]
    us.session_tles = {"source": "tle_list", "provider": "user_tle", "satellites": payload["satellites"]}
    with sp.APP.test_request_context(f"/view?const_mode=live&live_source=tle_list&payload_id={payload_id}"):
        session["user"] = {"sub": USER_ID}
        return sp._store_new_live_run(
            {"const_mode": "live", "live_source": "tle_list", "payload_id": payload_id},
            {**payload, "_payload_id": payload_id},
            us,
            "point",
        )


def test_a_same_millisecond_poll_with_the_same_content_is_a_retry(client):
    test_client, _engine = client
    run_id = _start_live_point_run()
    first = test_client.get(f"/view_poll?run_id={run_id}")
    retry = test_client.get(f"/view_poll?run_id={run_id}")
    assert first.status_code == 200, first.get_json()
    assert retry.status_code == 200, retry.get_json()
    assert len(live_source_store.retrieve_point_projection_rows(run_id)) == 1


def test_a_same_millisecond_poll_with_different_content_is_a_409_and_changes_nothing(client):
    test_client, engine = client
    run_id = _start_live_point_run()
    assert test_client.get(f"/view_poll?run_id={run_id}").status_code == 200
    stored_before = live_source_store.retrieve_point_projection_rows(run_id)
    engine["rows"] = [["25544", "ISS", -90.0, "T1", "initial"]]
    collision = test_client.get(f"/view_poll?run_id={run_id}")
    assert collision.status_code == 409
    assert collision.get_json()["error"] == "point_time_collision"
    assert live_source_store.retrieve_point_projection_rows(run_id) == stored_before


def test_reset_timesteps_clears_the_point_state():
    us = UserState()
    us.live_point_analysis_timesteps = [{"time_iso": T0}]
    us.precomputed_point_analysis_timesteps = [{"time_iso": T0}]
    us.live_point_analysis_csv_rows = [{"time_iso": T0, **_result(_row())}]
    us.live_point_analysis_projection_keys = {"k"}
    us.point_handover_state = {"scope": {}}
    us.last_point_analysis_instant_ms = 1
    us.last_point_analysis_semantic_hash = "h"
    sp.APP.config["TESTING"] = True
    sp._USER_STATES[USER_ID] = us
    with sp.APP.test_client() as test_client:
        with test_client.session_transaction() as sess:
            sess["user"] = {"sub": USER_ID}
        response = test_client.post("/reset_timesteps")
    state = sp.get_user_state(USER_ID)
    assert response.status_code == 200
    assert state.live_point_analysis_timesteps == [] and state.precomputed_point_analysis_timesteps == []
    assert state.live_point_analysis_csv_rows == [] and state.live_point_analysis_projection_keys == set()
    assert state.point_handover_state == {}
    assert state.last_point_analysis_instant_ms is None and state.last_point_analysis_semantic_hash is None


def test_an_exact_retry_renders_the_transition_stored_with_the_sample(client, monkeypatch):
    # R7-06 / plan §6.5 rule 3: the first poll at this instant was a target
    # change. Recomputed now (the handover context has moved on to that
    # sample), the same satellite reads same_target; the retry must show the
    # stored target_changed, not the recomputation.
    test_client, engine = client
    columns = ["sat_id", "sat_name", "rx_power_dbm", "serving_target_id", "serving_target", "beam_idle",
               "transition_type", "assignment_changed", "previous_serving_target_id", "previous_serving_target"]
    monkeypatch.setattr(
        sp, "_radio_point_analysis_bulk",
        lambda *args, **kwargs: {"columns": list(columns), "rows": [list(row) for row in engine["rows"]]},
    )
    rendered = []
    real_summary = sp.summarize_point_cn_metrics

    def capture(cols, rows):
        rendered.append({"columns": list(cols or []), "rows": [list(row) for row in rows or []]})
        return real_summary(cols, rows)

    monkeypatch.setattr(sp, "summarize_point_cn_metrics", capture)
    run_id = _start_live_point_run()
    engine["rows"] = [["25544", "ISS", -100.0, "T2", "Delhi", "false", "target_changed", "true", "T1", "Bengaluru"]]
    assert test_client.get(f"/view_poll?run_id={run_id}").status_code == 200
    engine["rows"] = [["25544", "ISS", -100.0, "T2", "Delhi", "false", "same_target", "false", "T2", "Delhi"]]
    retry = test_client.get(f"/view_poll?run_id={run_id}")
    assert retry.status_code == 200, retry.get_json()

    row = dict(zip(rendered[-1]["columns"], rendered[-1]["rows"][0]))
    assert (row["transition_type"], row["assignment_changed"]) == ("target_changed", True)
    assert (row["previous_serving_target_id"], row["previous_serving_target"]) == ("T1", "Bengaluru")
    # Nothing was committed by the retry.
    assert len(live_source_store.retrieve_point_projection_rows(run_id)) == 1
