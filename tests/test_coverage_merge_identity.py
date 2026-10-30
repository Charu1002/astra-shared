"""Coverage merge (plan §5.4): allowlisted envelope identity, canonical
cross-chunk content (transport fields removed, numeric quantization), and
covered cells that must carry their serving fields."""

import copy

import satellite_planner as sp


def _merge_engine_chunks(chunks):
    """Engine-shaped chunks through the plan's engine adapter (R7-05: the merge
    helper itself takes only normalized CoverageMergeChunkV2 chunks)."""
    return sp.merge_coverage_sources([("engine", chunk) for chunk in chunks])

_CONFLICT = (None, ["conflicting_coverage_assignment_chunk"])
_ASSIGNMENT = {
    "assignment_index": 0,
    "sat_id": "SAT-1",
    "time": "2026-01-01T00:00:00Z",
    "pointing_mode": "earth_fixed",
    "beam_idle": False,
    "beam_idle_reason": "",
    "serving_target_id": "T1",
    "serving_target": "Target 1",
    "serving_target_index": 0,
    "target_lat": 12.0,
    "target_lon": 77.0,
    "target_alt_km": 0.0,
    "target_x_km": 1000.0,
    "target_y_km": 2000.0,
    "target_z_km": 3000.0,
    "steering_deg": 5.0,
    "target_elevation_deg": 45.0,
    "in_field_of_regard": True,
}


def _chunk(**overrides):
    cell = {
        "row": 0,
        "col": 0,
        "assignment_index": 0,
        "serving_satellite_present": True,
        "serving_beam_idle": False,
        "no_coverage_reason": None,
        "rx_dbm": -80.0,
        **{key: _ASSIGNMENT[key] for key in sp._COVERAGE_COVERED_SERVING_KEYS},
    }
    chunk = {
        "result_schema_version": 2,
        "coverage_config_hash": "h",
        "coverage_result_id": "r",
        "coverage_time": "2026-01-01T00:00:00Z",
        "pointing_mode": "earth_fixed",
        "satellite_order": ["SAT-1"],
        "assignment_table": [dict(_ASSIGNMENT)],
        "bounds": {"west": 0, "south": 0, "east": 1, "north": 1, "latSteps": 1, "lonSteps": 1, "latStep": 1, "lonStep": 1},
        "points": [cell],
    }
    chunk.update(overrides)
    return chunk


def test_same_time_chunks_differing_only_by_numeric_noise_or_transport_fields_merge():
    first = _chunk()
    second = copy.deepcopy(first)
    second["points"][0]["rx_dbm"] = -80.0 + 1e-12
    second["points"][0]["poll_id"] = "poll-2"
    second["assignment_table"][0]["steering_deg"] = 5.0 + 1e-13
    second["assignment_table"][0]["chunk_id"] = "chunk-2"

    merged, errors = _merge_engine_chunks([first, second])

    assert errors == []
    assert merged["num_points"] == 1
    assert "poll_id" not in merged["points"][0]
    assert "chunk_id" not in merged["coverage"]["assignment_table"][0]


def test_a_real_content_difference_still_conflicts():
    second = _chunk()
    second["points"][0]["rx_dbm"] = -80.001
    assert _merge_engine_chunks([_chunk(), second]) == _CONFLICT


def test_envelope_identity_key_presence_and_value_must_match():
    tagged = _chunk(envelope_identity={"run_id": "run-1"})
    assert _merge_engine_chunks([tagged, _chunk(envelope_identity={"run_id": "run-1"})])[1] == []
    assert _merge_engine_chunks([tagged, _chunk(envelope_identity={"run_id": "run-2"})]) == _CONFLICT
    assert _merge_engine_chunks([tagged, _chunk()]) == _CONFLICT


def test_envelope_identity_rejects_keys_outside_the_allowlist():
    assert _merge_engine_chunks([_chunk(envelope_identity={"session": "s"})]) == _CONFLICT


def test_a_covered_cell_missing_a_serving_field_is_rejected():
    chunk = _chunk()
    del chunk["points"][0]["serving_target_id"]
    assert _merge_engine_chunks([chunk]) == _CONFLICT


def test_top_level_identity_from_a_real_source_payload_is_compared():
    # A source payload carries run_id / project_result_id / saved_result_id at
    # its top level, not under envelope_identity (R2-02).
    run_one = _chunk(run_id="run-1", saved_result_id="saved-1")
    assert _merge_engine_chunks([run_one, _chunk(run_id="run-1", saved_result_id="saved-1")])[1] == []
    assert _merge_engine_chunks([run_one, _chunk(run_id="run-2", saved_result_id="saved-1")]) == _CONFLICT
    assert _merge_engine_chunks([run_one, _chunk(run_id="run-1")]) == _CONFLICT


def test_top_level_and_nested_identity_must_agree():
    nested_and_top = _chunk(run_id="run-1", envelope_identity={"run_id": "run-1"})
    assert _merge_engine_chunks([nested_and_top, _chunk(run_id="run-1")])[1] == []
    assert _merge_engine_chunks([_chunk(run_id="run-1", envelope_identity={"run_id": "run-2"})]) == _CONFLICT


def test_a_structurally_empty_grid_merges_and_a_negative_size_does_not():
    # The plan allows a grid with 0 rows or 0 columns (R2-05).
    empty_bounds = {"west": 0, "south": 0, "east": 0, "north": 0, "latSteps": 0, "lonSteps": 0, "latStep": 1, "lonStep": 1}
    merged, errors = _merge_engine_chunks([_chunk(points=[], bounds=empty_bounds)])
    assert errors == []
    assert merged["num_points"] == 0
    negative = {**empty_bounds, "latSteps": -1, "lonSteps": -1}
    assert _merge_engine_chunks([_chunk(points=[], bounds=negative)]) == _CONFLICT
