"""Plan §6.5 handover value: each four-part key stores last_time,
last_semantic_content_hash and last_transition_metadata beside the engine's
prior-serving context; the engine still receives only that context, and a
record persisted before these fields existed still restores."""

import time

import pytest
from astra_shared import live_source_store

import satellite_planner as sp
from tests.test_point_live_csv_commit import USER_ID, _start_live_point_run, client  # noqa: F401

_COLUMNS = [
    "sat_id",
    "sat_name",
    "rx_power_dbm",
    "serving_target_id",
    "serving_target",
    "beam_idle",
    "transition_type",
    "assignment_changed",
    "previous_serving_target_id",
    "previous_serving_target",
]


def test_each_key_stores_its_last_time_hash_and_transition_metadata(client, monkeypatch):  # noqa: F811
    contexts = []

    def engine(*args, handover_context_by_sat_id=None, **kwargs):
        contexts.append(handover_context_by_sat_id)
        first = not contexts[:-1]
        return {
            "columns": list(_COLUMNS),
            "rows": [
                ["25544", "ISS", -100.0, "T1", "Bengaluru", "false"]
                + (["initial", "false", "", ""] if first else ["same_target", "false", "T1", "Bengaluru"])
            ],
        }

    monkeypatch.setattr(sp, "_radio_point_analysis_bulk", engine)
    run_id = _start_live_point_run()
    client.get(f"/view_poll?run_id={run_id}")
    time.sleep(0.01)
    client.get(f"/view_poll?run_id={run_id}")

    # The engine got only the prior-serving context, never the bookkeeping.
    assert contexts[1] == {
        "25544": {"previous_serving_target_id": "T1", "previous_serving_target": "Bengaluru", "previous_beam_idle": False}
    }
    records = live_source_store.retrieve_run(run_id)["point_analysis"]["handover_state"]
    assert len(records) == 1
    state = records[0]["state"]
    projection_times = [row["time_iso"] for row in live_source_store.retrieve_point_projection_rows(run_id)]
    assert state["last_time"] == projection_times[-1]
    assert isinstance(state["last_semantic_content_hash"], str) and len(state["last_semantic_content_hash"]) == 64
    assert state["last_transition_metadata"] == {
        "transition_type": "same_target",
        "assignment_changed": False,
        "previous_serving_target_id": "T1",
        "previous_serving_target": "Bengaluru",
    }


def test_restore_accepts_legacy_and_extended_values_but_not_unknown_fields():
    scope = ("u", "run-1", "hash")
    context = {"previous_serving_target_id": "T1", "previous_serving_target": "B", "previous_beam_idle": False}
    extended = {**context, "last_time": "2026-01-01T00:00:00Z", "last_semantic_content_hash": None, "last_transition_metadata": None}

    def record(sat_id, state):
        return {"user_or_session_id": "u", "run_id": "run-1", "pointing_config_hash": "hash", "sat_id": sat_id, "state": state}

    restored = sp._restore_point_handover_state(
        [record("LEGACY", context), record("NEW", extended), record("ODD", {**context, "unexpected": 1})], scope
    )
    assert restored == {(*scope, "LEGACY"): context, (*scope, "NEW"): extended}
    assert sp._point_handover_context_for_scope(restored, scope) == {"LEGACY": context, "NEW": context}


_CONTEXT = {"previous_serving_target_id": "T1", "previous_serving_target": "B", "previous_beam_idle": False}
_HASH = "a" * 64
_METADATA = {
    "transition_type": "target_changed",
    "assignment_changed": True,
    "previous_serving_target_id": "T0",
    "previous_serving_target": "A",
}


def _restore_one(state):
    scope = ("u", "run-1", "hash")
    record = {"user_or_session_id": "u", "run_id": "run-1", "pointing_config_hash": "hash", "sat_id": "S", "state": state}
    return sp._restore_point_handover_state([record], scope)


def test_restore_installs_well_formed_bookkeeping():
    state = {**_CONTEXT, "last_time": "2026-01-01T00:00:00.123Z", "last_semantic_content_hash": _HASH,
             "last_transition_metadata": dict(_METADATA)}
    assert _restore_one(state) == {("u", "run-1", "hash", "S"): state}


@pytest.mark.parametrize(
    "field, value",
    [
        # R7-06: right-typed but malformed values are refused, not installed.
        ("last_time", "yesterday"),
        ("last_time", ""),
        ("last_semantic_content_hash", "not-a-hash"),
        ("last_semantic_content_hash", "A" * 64),
        ("last_semantic_content_hash", "a" * 63),
        ("last_transition_metadata", {}),
        ("last_transition_metadata", {"transition_type": "teleported"}),
        ("last_transition_metadata", {"transition_type": "initial", "extra": 1}),
        ("last_transition_metadata", {"assignment_changed": "true"}),
        ("last_transition_metadata", {"previous_serving_target_id": 7}),
        ("last_transition_metadata", {"transition_type": None, "assignment_changed": None}),
        # R9-03: a FULL four-key record is still rejected when a value the
        # producer always writes is absent/None -- transition_type None, or
        # assignment_changed non-boolean -- because that combination cannot
        # describe a real transition.
        ("last_transition_metadata", {
            "transition_type": None, "assignment_changed": False,
            "previous_serving_target_id": "T0", "previous_serving_target": "A"}),
        ("last_transition_metadata", {
            "transition_type": "target_changed", "assignment_changed": None,
            "previous_serving_target_id": "T0", "previous_serving_target": "A"}),
    ],
)
def test_restore_refuses_malformed_bookkeeping(field, value):
    state = {**_CONTEXT, "last_time": "2026-01-01T00:00:00.123Z", "last_semantic_content_hash": _HASH,
             "last_transition_metadata": dict(_METADATA), field: value}
    assert _restore_one(state) == {}


def test_an_accepted_sample_stores_bookkeeping_its_restore_accepts():
    result = {
        "columns": list(_COLUMNS),
        "rows": [["25544", "ISS", -100.0, "42", "Bengaluru", "false", "target_changed", True, 41, "Delhi"]],
    }
    value = sp._point_handover_value_by_sat_id(result, "2026-10-05T04:30:00.123456Z")["25544"]
    assert value["last_time"] == "2026-10-05T04:30:00.123456Z"  # the accepted sample's own time text
    assert value["last_transition_metadata"] == {
        "transition_type": "target_changed",
        "assignment_changed": True,
        "previous_serving_target_id": "41",
        "previous_serving_target": "Delhi",
    }
    record = {"user_or_session_id": "u", "run_id": "r", "pointing_config_hash": "h", "sat_id": "25544", "state": value}
    # What a run stores, it restores.
    assert sp._restore_point_handover_state([record], ("u", "r", "h")) == {("u", "r", "h", "25544"): value}
