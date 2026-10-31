"""Live Point handover state: four-part key, JSON round-trip through the real
SQLite store, restore validation, durable failure after re-bind, and the
Point CSV projection repair running once per process instead of every poll."""

import json
import uuid
from pathlib import Path

import pytest
from astra_shared import live_source_store
from flask import session

import satellite_planner as sp
from progress_state import UserState

USER_ID = "handover-user"
_RF = {"point_lat": 12.9, "point_lon": 77.6, "pointing_mode": "earth_fixed", "targets": []}
_STATE = {"previous_serving_target_id": "T1", "previous_serving_target": "Bengaluru", "previous_beam_idle": False}


@pytest.fixture
def ctx(monkeypatch):
    data_dir = Path(sp.BASE_DIR) / ".pytest-tmp" / f"ui-handover-{uuid.uuid4().hex}"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ASTRA_DATA_DIR", str(data_dir))
    live_source_store.init_schema()
    sp.APP.config["TESTING"] = True
    sp._USER_STATES.pop(USER_ID, None)
    with sp.APP.test_request_context("/"):
        session["user"] = {"sub": USER_ID}
        yield


def _scope(run_id="run-1", rf=None):
    return sp._point_handover_scope(run_id, rf or _RF)


def test_handover_context_rows_read_boolean_text_correctly():
    result = {
        "columns": ["sat_id", "serving_target_id", "serving_target", "beam_idle"],
        "rows": [["SAT-1", "T1", "Bengaluru", "false"], ["SAT-2", "", "", "true"]],
    }
    context = sp._build_point_handover_context(result)
    assert context["SAT-1"]["previous_beam_idle"] is False
    assert context["SAT-2"]["previous_beam_idle"] is True
    assert context["SAT-2"]["previous_serving_target_id"] is None


def test_engine_context_only_uses_records_of_this_user_run_and_config(ctx):
    state = sp._keyed_point_handover_state(_scope(), {"SAT-1": _STATE})
    state.update(sp._keyed_point_handover_state(_scope("other-run"), {"SAT-2": _STATE}))
    state.update(sp._keyed_point_handover_state(_scope(rf={**_RF, "point_lat": 0.0}), {"SAT-3": _STATE}))
    assert sp._point_handover_context_for_scope(state, _scope()) == {"SAT-1": _STATE}


def test_handover_state_round_trips_through_sqlite(ctx):
    state = sp._keyed_point_handover_state(_scope(), {"SAT-2": _STATE, "SAT-1": {**_STATE, "previous_beam_idle": True}})
    records = sp._serialize_point_handover_state(state)
    assert [record["sat_id"] for record in records] == ["SAT-1", "SAT-2"]

    run_id = live_source_store.store_run({"kind": "test", "point_analysis": {"handover_state": records}})
    stored = live_source_store.retrieve_run(run_id)["point_analysis"]["handover_state"]

    assert sp._restore_point_handover_state(stored, _scope()) == state


def test_restore_drops_duplicated_malformed_and_foreign_records(ctx):
    good = sp._serialize_point_handover_state(sp._keyed_point_handover_state(_scope(), {"SAT-1": _STATE, "SAT-2": _STATE}))
    duplicate_conflicting = {**good[1], "state": {**_STATE, "previous_serving_target_id": "T9"}}
    malformed = {**good[0], "sat_id": "SAT-3", "state": {"previous_beam_idle": "no"}}
    foreign = {**good[0], "sat_id": "SAT-4", "user_or_session_id": "someone-else"}

    restored = sp._restore_point_handover_state([good[0], good[1], duplicate_conflicting, malformed, foreign], _scope())

    assert restored == sp._keyed_point_handover_state(_scope(), {"SAT-1": _STATE})


def test_restore_of_legacy_dict_shape_starts_fresh(ctx):
    assert sp._restore_point_handover_state({"SAT-1": _STATE}, _scope()) == {}


def test_persisted_live_run_rebound_in_new_process_fails_durably(ctx):
    run_id = live_source_store.store_run({"kind": "live_source_selection_v2", "analysis_mode": "point", "user_id": USER_ID})
    execution = sp._bind_execution_run(UserState(), run_id, "point")
    assert execution.persisted is True
    assert execution.durable_failure is True


def test_point_csv_projection_repair_runs_once_per_restored_run(ctx, monkeypatch):
    calls = []
    monkeypatch.setattr(sp, "_repair_point_csv_projection", lambda run_id, rows, **kwargs: calls.append(run_id))
    run_id = live_source_store.store_run(
        {
            "kind": "live_source_selection_v2",
            "analysis_mode": "point",
            "user_id": USER_ID,
            "satellites": [],
            "point_analysis": {"session_active": True, "handover_state": []},
            "coverage": {},
            "footprint": {},
            "session_tles": {"source": "tle_list", "satellites": []},
        }
    )
    us = sp.get_user_state(USER_ID)
    for _ in range(3):
        with sp.APP.test_request_context(f"/view_poll?run_id={run_id}"):
            session["user"] = {"sub": USER_ID}
            sp._restore_new_live_run_from_request(us, "point")
    assert calls == [run_id]


def test_binding_rejects_a_stored_live_run_without_user_id(ctx):
    # A missing user_id is not a wildcard: the strict binding refuses it.
    run_id = live_source_store.store_run({"kind": "live_source_selection_v2", "analysis_mode": "point"})
    with pytest.raises(sp.RunBindingError):
        sp._bind_execution_run(UserState(), run_id, "point")


def test_restored_live_run_continues_its_handover_history(ctx):
    rf = {**_RF, "rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": None}
    run_id = uuid.uuid4().hex
    records = sp._serialize_point_handover_state(
        sp._keyed_point_handover_state(sp._point_handover_scope(run_id, rf), {"SAT-1": _STATE})
    )
    live_source_store.store_run(
        {
            "kind": "live_source_selection_v2",
            "analysis_mode": "point",
            "user_id": USER_ID,
            "satellites": [],
            "point_analysis": {"session_active": True, "rf_params": rf, "handover_state": records},
            "coverage": {},
            "footprint": {},
            "session_tles": {"source": "tle_list", "satellites": []},
        },
        run_id=run_id,
    )
    us = sp.get_user_state(USER_ID)
    with sp.APP.test_request_context(f"/view_poll?run_id={run_id}"):
        session["user"] = {"sub": USER_ID}
        sp._restore_new_live_run_from_request(us, "point")
        scope = sp._point_handover_scope(run_id, us.point_analysis_rf_params)
    assert sp._point_handover_context_for_scope(us.point_handover_state, scope) == {"SAT-1": _STATE}


def test_serialized_state_is_json(ctx):
    state = sp._keyed_point_handover_state(_scope(), {"SAT-1": _STATE})
    json.dumps(sp._serialize_point_handover_state(state))
    
