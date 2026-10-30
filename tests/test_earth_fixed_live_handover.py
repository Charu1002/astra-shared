import shutil

import pytest
from astra_shared.earth_fixed_validation import EarthFixedRuntimeError

import satellite_planner as sp
from satellite_planner import (
    _repair_point_csv_projection,
    _validate_coverage_propagation_rows,
)


def _merge_engine_chunks(chunks):
    """Engine-shaped chunks through the plan's engine adapter (R7-05: the merge
    helper itself takes only normalized CoverageMergeChunkV2 chunks)."""
    return sp.merge_coverage_sources([("engine", chunk) for chunk in chunks])


def test_coverage_merge_rejects_conflicting_same_cell_assignment():
    # Two chunks of one identity/time/order with valid dense grids that DISAGREE
    # on the same (time, cell) row content must be rejected at the cross-chunk
    # merge stage (not an earlier gate). Both chunks are individually valid; they
    # differ only in the served cell's rx_dbm.
    assignment = {
        "assignment_index": 0, "sat_id": "SAT-1", "time": "2026-01-01T00:00:00Z",
        "pointing_mode": "earth_fixed", "beam_idle": False, "beam_idle_reason": "",
        "serving_target_id": "T1", "serving_target": "Target 1", "serving_target_index": 0,
        "target_lat": 12.0, "target_lon": 77.0, "target_alt_km": 0.0,
        "target_x_km": 1000.0, "target_y_km": 2000.0, "target_z_km": 3000.0,
        "steering_deg": 5.0, "target_elevation_deg": 45.0, "in_field_of_regard": True,
    }
    base = {
        "result_schema_version": 2,
        "coverage_config_hash": "h",
        "coverage_result_id": "r",
        "coverage_time": "2026-01-01T00:00:00Z",
        "pointing_mode": "earth_fixed",
        "satellite_order": ["SAT-1"],
        "assignment_table": [assignment],
        "bounds": {"west": 0, "south": 0, "east": 1, "north": 1, "latSteps": 1, "lonSteps": 1, "latStep": 1, "lonStep": 1},
    }
    cell = {"row": 0, "col": 0, "assignment_index": 0, "serving_satellite_present": True, "serving_beam_idle": False, "no_coverage_reason": None}
    # A complete covered cell (it carries its serving fields), so the only
    # difference between the two chunks is rx_dbm.
    cell.update({key: assignment[key] for key in sp._COVERAGE_COVERED_SERVING_KEYS})
    first = {**base, "points": [{**cell, "rx_dbm": -80.0}]}
    second = {**base, "points": [{**cell, "rx_dbm": -90.0}]}
    merged, errors = _merge_engine_chunks([first, second])
    assert merged is None
    assert errors == ["conflicting_coverage_assignment_chunk"]


def test_coverage_merge_rejects_mixed_series_pointing_mode():
    base = {
        "result_schema_version": 2,
        "coverage_config_hash": "h",
        "coverage_result_id": "r",
        "satellite_order": [],
        "assignment_table": [],
        "points": [
            {
                "row": 0,
                "col": 0,
                "assignment_index": -1,
                "serving_satellite_present": False,
                "serving_beam_idle": False,
                "no_coverage_reason": "no_visible_satellite",
            }
        ],
        "bounds": {"west": 0, "south": 0, "east": 1, "north": 1, "latSteps": 1, "lonSteps": 1, "latStep": 1, "lonStep": 1},
    }
    first = {**base, "coverage_time": "2026-01-01T00:00:00Z", "pointing_mode": "nadir"}
    second = {**base, "coverage_time": "2026-01-01T00:01:00Z", "pointing_mode": "earth_fixed"}

    merged, errors = _merge_engine_chunks([first, second])

    assert merged is None
    assert errors == ["conflicting_coverage_assignment_chunk"]


def test_nadir_assignment_row_rejects_target_fields():
    chunk = {
        "result_schema_version": 2,
        "coverage_config_hash": "h",
        "coverage_result_id": "r",
        "coverage_time": "2026-01-01T00:00:00Z",
        "pointing_mode": "nadir",
        "satellite_order": ["S"],
        "assignment_table": [
            {
                "assignment_index": 0,
                "sat_id": "S",
                "time": "2026-01-01T00:00:00Z",
                "pointing_mode": "nadir",
                "beam_idle": False,
                "beam_idle_reason": "",
                "serving_target_id": None,
                "serving_target": None,
                "serving_target_index": None,
                "target_lat": 12.3,
                "target_lon": None,
                "target_alt_km": None,
                "steering_deg": 0.0,
                "target_elevation_deg": None,
                "in_field_of_regard": None,
            }
        ],
        "points": [],
        "bounds": {"west": 0, "south": 0, "east": 1, "north": 1, "latSteps": 1, "lonSteps": 1, "latStep": 1, "lonStep": 1},
    }

    merged, errors = _merge_engine_chunks([chunk])

    assert merged is None
    assert errors == ["conflicting_coverage_assignment_chunk"]


def test_propagation_duplicate_ids_are_checked_after_trimming():
    rows = [
        {"id": "SAT", "lat": 0.0, "lon": 0.0, "alt_km": 550.0, "vel_x": 1.0, "vel_y": 0.0, "vel_z": 0.0},
        {"id": " SAT ", "lat": 0.0, "lon": 1.0, "alt_km": 550.0, "vel_x": 1.0, "vel_y": 0.0, "vel_z": 0.0},
    ]

    with pytest.raises(EarthFixedRuntimeError) as exc:
        _validate_coverage_propagation_rows(rows, expected_ids=["SAT"], moving_source=True)

    assert exc.value.code == "coverage_propagation_failed"


def test_point_csv_repair_keeps_multiple_satellites_at_one_timestamp(monkeypatch):
    out_dir = sp.BASE_DIR / "test-output" / "point-csv-repair"
    shutil.rmtree(out_dir, ignore_errors=True)
    monkeypatch.setattr(sp, "resolve_run_output_dir", lambda run_id: out_dir)
    monkeypatch.setattr(
        sp.live_source_store,
        "retrieve_point_projection_rows",
        lambda run_id: [
            {"key": "k1", "time_iso": "2026-01-01T00:00:00Z", "columns": ["sat_id", "rx"], "row": ["SAT-1", -80.0]},
            {"key": "k2", "time_iso": "2026-01-01T00:00:00Z", "columns": ["sat_id", "rx"], "row": ["SAT-2", -81.0]},
        ],
    )

    try:
        _repair_point_csv_projection("run-1", [])

        lines = (out_dir / "point_analysis.csv").read_text(encoding="utf-8").splitlines()
        assert lines == [
            "timestamp,sat_id,rx",
            # Written with the live CSV writer's canonical millisecond timestamp.
            "2026-01-01T00:00:00.000Z,SAT-1,-80.0",
            "2026-01-01T00:00:00.000Z,SAT-2,-81.0",
        ]
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)
