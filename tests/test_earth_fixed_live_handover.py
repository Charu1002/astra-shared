import shutil

import pytest
from astra_shared.earth_fixed_validation import EarthFixedRuntimeError
from astra_shared.rf_schema import RfKeyError

import engine_client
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
    base = {
        "result_schema_version": 2,
        "coverage_config_hash": "h",
        "coverage_result_id": "r",
        "coverage_time": "2026-01-01T00:00:00Z",
        "pointing_mode": "earth_fixed",
        "satellite_order": ["SAT-1"],
        "assignment_table": [assignment],
        "bounds": {
            "west": 0,
            "south": 0,
            "east": 1,
            "north": 1,
            "latSteps": 1,
            "lonSteps": 1,
            "latStep": 1,
            "lonStep": 1,
        },
    }
    cell = {
        "row": 0,
        "col": 0,
        "assignment_index": 0,
        "serving_satellite_present": True,
        "serving_beam_idle": False,
        "no_coverage_reason": None,
    }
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
        "bounds": {
            "west": 0,
            "south": 0,
            "east": 1,
            "north": 1,
            "latSteps": 1,
            "lonSteps": 1,
            "latStep": 1,
            "lonStep": 1,
        },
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
        "bounds": {
            "west": 0,
            "south": 0,
            "east": 1,
            "north": 1,
            "latSteps": 1,
            "lonSteps": 1,
            "latStep": 1,
            "lonStep": 1,
        },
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


def _sat_row(sat_id):
    return {"id": sat_id, "lat": 0.0, "lon": 0.0, "alt_km": 550.0, "vel_x": 1.0, "vel_y": 0.0, "vel_z": 0.0}


def test_completeness_check_is_strict_by_default_and_relaxable():
    rows = [_sat_row("A")]

    with pytest.raises(EarthFixedRuntimeError) as exc:
        _validate_coverage_propagation_rows(rows, expected_ids=["A", "B"], moving_source=True)
    assert exc.value.code == "coverage_propagation_failed"
    assert "B" in str(exc.value)

    kept = _validate_coverage_propagation_rows(
        rows, expected_ids=["A", "B"], moving_source=True, require_complete=False
    )
    assert [row["id"] for row in kept] == ["A"]


def test_relaxed_completeness_still_rejects_foreign_and_bad_rows():
    with pytest.raises(EarthFixedRuntimeError):
        _validate_coverage_propagation_rows(
            [_sat_row("X")], expected_ids=["A"], moving_source=True, require_complete=False
        )
    bad = _sat_row("A")
    bad["lat"] = float("nan")
    with pytest.raises(EarthFixedRuntimeError):
        _validate_coverage_propagation_rows([bad], expected_ids=["A"], moving_source=True, require_complete=False)
    partial = _sat_row("A")
    del partial["vel_z"]
    with pytest.raises(EarthFixedRuntimeError):
        _validate_coverage_propagation_rows([partial], expected_ids=["A"], moving_source=True, require_complete=False)


class _FakeSatrec:
    def __init__(self, error):
        self.error = error

    def sgp4(self, jd, fr):
        if self.error:
            return self.error, None, None
        return 0, (7000.0, 0.0, 0.0), (0.0, 7.5, 0.0)


@pytest.mark.parametrize(
    ("pointing_mode", "expect_failure"),
    [("nadir", False), ("earth_fixed", True), (None, True)],
)
def test_sgp4_failed_satellite_fails_only_earth_fixed_runs(monkeypatch, pointing_mode, expect_failure):
    import datetime as dt

    monkeypatch.setattr(sp, "jday", lambda *a: (2460000.5, 0.0))
    monkeypatch.setattr(sp, "_teme_state_to_ecef", lambda r, v, jd: ((7000.0, 0.0, 0.0), (0.0, 7.5, 0.0)))
    monkeypatch.setattr(sp, "_ecef_to_geodetic", lambda x, y, z: (0.0, 0.0, 621_863.0))
    sats = [
        {"id": "OK", "canonical_sat_id": "OK", "satrec": _FakeSatrec(0)},
        {"id": "DECAYED", "canonical_sat_id": "DECAYED", "satrec": _FakeSatrec(6)},
    ]
    when = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(
        sp,
        "get_user_state",
        lambda user_id=None: type("US", (), {"constellation_params": None, "constellation_sats": []})(),
    )

    if expect_failure:
        with pytest.raises(EarthFixedRuntimeError) as exc:
            sp.propagate_satellite_positions(when, satellites=sats, pointing_mode=pointing_mode)
        assert exc.value.code == "coverage_propagation_failed"
        assert "DECAYED" in str(exc.value)
    else:
        rows = sp.propagate_satellite_positions(when, satellites=sats, pointing_mode=pointing_mode)
        assert [row["id"] for row in rows] == ["OK"]
        batch = sp._propagate_satellite_positions_batch([when], satellites=sats, pointing_mode=pointing_mode)
        assert [[row["id"] for row in step] for step in batch] == [["OK"]]


@pytest.mark.parametrize(
    ("rf_params", "expected_label"),
    [
        ({"pointing_mode": "nadir"}, "runtime_failed"),
        ({"pointing_mode": "earth_fixed"}, "earth_fixed_runtime_failed"),
        ({}, "earth_fixed_runtime_failed"),
    ],
)
def test_untyped_run_failure_label_follows_pointing_mode(rf_params, expected_label):
    import threading

    class _State:
        point_analysis_rf_params = rf_params
        coverage_aoi = None
        timesteps = []

    execution = type(
        "Execution",
        (),
        {
            "state": _State(),
            "lifecycle_state": "active",
            "lock": threading.RLock(),
            "durable_failure": False,
            "persisted": False,
            "run_id": "r",
            "user_id": "u",
            "failure": None,
        },
    )()

    sp._record_run_failure(execution, RuntimeError("boom"), "point", _State())

    assert execution.failure["error_envelope"]["error"] == expected_label
    assert execution.failure["error_envelope"]["errors"][0]["message"] == "boom"


@pytest.mark.parametrize(
    ("rf_params", "expected_label"),
    [({"pointing_mode": "nadir"}, "runtime_failed"), ({"pointing_mode": "earth_fixed"}, "earth_fixed_runtime_failed")],
)
def test_typed_run_failure_label_follows_pointing_mode(rf_params, expected_label):
    import threading

    class _State:
        point_analysis_rf_params = rf_params
        coverage_aoi = None
        timesteps = []

    execution = type(
        "Execution",
        (),
        {
            "state": _State(),
            "lifecycle_state": "active",
            "lock": threading.RLock(),
            "durable_failure": False,
            "persisted": False,
            "run_id": "r",
            "user_id": "u",
            "failure": None,
        },
    )()

    sp._record_run_failure(
        execution,
        EarthFixedRuntimeError(
            "coverage_propagation_failed", detail="Propagation omitted configured satellites: ['A']"
        ),
        "point",
        _State(),
    )

    envelope = execution.failure["error_envelope"]
    assert envelope["error"] == expected_label
    assert envelope["errors"][0]["code"] == "coverage_propagation_failed"
    assert "omitted configured satellites" in envelope["errors"][0]["message"]


def test_rf_key_error_is_recorded_as_a_field_specific_validation_failure():
    import threading

    class _State:
        point_analysis_rf_params = {"pointing_mode": "earth_fixed"}
        coverage_aoi = None
        timesteps = []

    execution = type(
        "Execution",
        (),
        {
            "state": _State(),
            "lifecycle_state": "active",
            "lock": threading.RLock(),
            "durable_failure": False,
            "persisted": False,
            "run_id": "r",
            "user_id": "u",
            "failure": None,
        },
    )()

    sp._record_run_failure(
        execution,
        RfKeyError(
            "Invalid Shannon attenuation factor",
            key="shannon_attenuation_factor",
            code="shannon_attenuation_factor_invalid",
        ),
        "point",
        _State(),
    )

    envelope = execution.failure["error_envelope"]
    assert envelope["error"] == "request_validation_failed"
    assert envelope["errors"] == [
        {
            "code": "shannon_attenuation_factor_invalid",
            "field": "shannon_attenuation_factor",
            "message": "Shannon attenuation factor must be a finite number in (0, 1].",
            "category": "request",
        }
    ]


def test_radio_validation_error_keeps_the_engine_envelope_when_recorded():
    import threading

    class _State:
        point_analysis_rf_params = {"pointing_mode": "earth_fixed"}
        coverage_aoi = None
        timesteps = []

    execution = type(
        "Execution",
        (),
        {
            "state": _State(),
            "lifecycle_state": "active",
            "lock": threading.RLock(),
            "durable_failure": False,
            "persisted": False,
            "run_id": "r",
            "user_id": "u",
            "failure": None,
        },
    )()
    envelope = {
        "error": "request_validation_failed",
        "errors": [{"code": "frequency_ghz_invalid", "field": "frequency_ghz", "message": "Engine says finite."}],
    }

    sp._record_run_failure(execution, engine_client.RadioValidationError(envelope), "point", _State())

    assert execution.failure["error_envelope"]["errors"][0]["message"] == "Engine says finite."


@pytest.mark.parametrize(
    ("mode", "expected_label"),
    [("nadir", "runtime_failed"), ("earth_fixed", "earth_fixed_runtime_failed"), (None, "earth_fixed_runtime_failed")],
)
def test_error_handler_label_follows_request_pointing_mode(mode, expected_label):
    with sp.APP.test_request_context("/"):
        sp._note_request_pointing_mode(mode)
        response, status = sp.handle_earth_fixed_runtime_error(
            EarthFixedRuntimeError("coverage_propagation_failed", detail="x")
        )
    assert status == 500
    assert response.get_json()["error"] == expected_label
