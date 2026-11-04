"""R6-07: a single Coverage chunk is validated as completely as a merged one."""

import math

import pytest

import satellite_planner as sp


def _merge_engine_chunks(chunks):
    """Engine-shaped chunks through the plan's engine adapter (R7-05: the merge
    helper itself takes only normalized CoverageMergeChunkV2 chunks)."""
    return sp.merge_coverage_sources([("engine", chunk) for chunk in chunks])


_BOUNDS = {"west": 0, "south": 0, "east": 1, "north": 1, "latSteps": 1, "lonSteps": 1, "latStep": 1, "lonStep": 1}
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


def _chunk(point, *, mode="earth_fixed", assignments=None, order=None):
    return {
        "result_schema_version": 2,
        "coverage_config_hash": "h",
        "coverage_result_id": "r",
        "coverage_time": "2026-01-01T00:00:00Z",
        "pointing_mode": mode,
        "satellite_order": order if order is not None else ["SAT-1"],
        "assignment_table": assignments if assignments is not None else [dict(_ASSIGNMENT)],
        "bounds": dict(_BOUNDS),
        "points": [point],
    }


def _no_serving_cell(**extra):
    cell = {
        "row": 0,
        "col": 0,
        "assignment_index": -1,
        "serving_satellite_present": False,
        "serving_beam_idle": False,
        "no_coverage_reason": "no_visible_satellite",
    }
    cell.update(dict.fromkeys(sp._COVERAGE_NO_SERVING_NULL_KEYS))
    cell.update(extra)
    return cell


def _covered_cell(**extra):
    cell = {
        "row": 0,
        "col": 0,
        "assignment_index": 0,
        "serving_satellite_present": True,
        "serving_beam_idle": False,
        "no_coverage_reason": None,
        "rx_dbm": -80.0,
        "cn_db": 10.0,
    }
    cell.update({key: _ASSIGNMENT[key] for key in sp._COVERAGE_COVERED_SERVING_KEYS})
    cell.update(extra)
    return cell


def test_a_no_serving_cell_with_every_engine_field_null_is_accepted():
    merged, errors = _merge_engine_chunks([_chunk(_no_serving_cell(pointing_mode="earth_fixed"))])
    assert errors == []
    assert merged is not None


@pytest.mark.parametrize(
    ("mcs_selection", "modulation", "code_rate"),
    [
        ("Fixed", "256QAM", 0.75),
        # Auto modulation and code rate are selected results, so an idle or
        # not-visible cell has no valid values for them.  Symbol rate is still
        # the configured bandwidth whenever Digital Link is on.
        ("Auto", None, None),
    ],
)
def test_no_serving_link_on_engine_cells_keep_the_allowed_setting_values(mcs_selection, modulation, code_rate):
    cell = _no_serving_cell(
        pointing_mode="earth_fixed",
        digital_link=True,
        mcs_selection=mcs_selection,
        modulation=modulation,
        code_rate=code_rate,
        symbol_rate_baud=20_000_000.0,
        mcs_index=None,
        peak_data_rate_bps=None,
    )

    merged, errors = _merge_engine_chunks([_chunk(cell)])

    assert errors == []
    assert merged is not None


def test_a_no_serving_cell_without_the_null_fields_is_still_accepted():
    # Absent fields are null fields; only a present value is a contradiction.
    cell = {
        "row": 0,
        "col": 0,
        "assignment_index": -1,
        "serving_satellite_present": False,
        "serving_beam_idle": False,
        "no_coverage_reason": "beam_idle",
    }
    merged, errors = _merge_engine_chunks([_chunk(cell)])
    assert errors == []


@pytest.mark.parametrize(
    "field, value",
    [
        ("rx_dbm", -80.0),
        ("cn_db", 3.0),
        ("pfd_margin_db", 1.0),
        ("elevation_deg", 30.0),
        ("distance_km", 900.0),
        ("in_field_of_regard", True),
        ("serving_target_id", "T1"),
        ("sat_id", "SAT-1"),
    ],
)
def test_a_no_serving_cell_carrying_a_serving_or_link_value_is_rejected(field, value):
    merged, errors = _merge_engine_chunks([_chunk(_no_serving_cell(**{field: value}))])
    assert merged is None
    assert errors == ["conflicting_coverage_assignment_chunk"]


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("field", ["rx_dbm", "cn_db", "pfd_margin_db"])
def test_a_covered_cell_with_a_non_finite_link_value_is_rejected(field, value):
    merged, errors = _merge_engine_chunks([_chunk(_covered_cell(**{field: value}))])
    assert merged is None
    assert errors == ["conflicting_coverage_assignment_chunk"]


def test_a_covered_cell_whose_pointing_mode_disagrees_with_the_chunk_is_rejected():
    merged, errors = _merge_engine_chunks([_chunk(_covered_cell(pointing_mode="nadir"))])
    assert merged is None
    assert errors == ["conflicting_coverage_assignment_chunk"]


def test_a_valid_covered_cell_is_accepted():
    merged, errors = _merge_engine_chunks([_chunk(_covered_cell(pointing_mode="earth_fixed"))])
    assert errors == []
    assert merged is not None
