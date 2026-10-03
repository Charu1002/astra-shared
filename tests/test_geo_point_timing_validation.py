import math

import satellite_planner as sp


def test_geo_point_timing_accepts_3600_seconds():
    assert sp._validate_geo_point_timing({"step_s": "3600", "duration_h": "0.1"}) is None


def test_geo_point_timing_rejects_step_above_3600_seconds():
    assert sp._validate_geo_point_timing({"step_s": "3601", "duration_h": "0.1"}) == (
        "GEO Point Analysis step must be between 60 and 3600 seconds."
    )


def test_geo_point_timing_enforces_timestep_guard(monkeypatch):
    monkeypatch.setattr(sp, "MAX_TIMESTEPS", 5)
    error = sp._validate_geo_point_timing({"step_s": "60", "duration_h": "0.1"})
    assert error == f"Too many timesteps ({math.ceil(0.1 * 3600 / 60)}). Max: 5"


def test_geo_coverage_timing_accepts_3600_seconds():
    assert sp._validate_geo_coverage_timing({"step_s": "3600"}) is None


def test_geo_coverage_timing_rejects_values_outside_range():
    assert sp._validate_geo_coverage_timing({"step_s": "59"}) == (
        "GEO Coverage time step must be between 60 and 3600 seconds."
    )
    assert sp._validate_geo_coverage_timing({"step_s": "3601"}) == (
        "GEO Coverage time step must be between 60 and 3600 seconds."
    )
