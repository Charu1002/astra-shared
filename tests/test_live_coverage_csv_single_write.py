"""A live Coverage recording appends each poll's timestep to coverage_grid.csv once.

Regressions:
- /poll appended every live-recording timestep twice: once right after the
  timestep was built and again after the run was committed.
- The Earth-Fixed CSV timestep was rebuilt without its bounds and coverage
  metadata, and with the un-normalised simulation time.
"""

import datetime as dt

import pytest

import satellite_planner as sp

USER_ID = "coverage-single-write-user"
SATS = [{"id": "SAT-1", "name": "SAT-1", "lat": 35.5, "lon": 139.5, "alt_km": 550.0}]
GRID = [{"lat": 35.0, "lon": 139.0, "rx": -90.0, "sat_id": "SAT-1"}]
BOUNDS = {"west": 138.0, "east": 140.0, "south": 34.0, "north": 36.0, "latSteps": 1, "lonSteps": 1}
EF_ASSIGNMENT = {
    "assignment_index": 0, "sat_id": "SAT-1", "pointing_mode": "earth_fixed", "beam_idle": False,
    "beam_idle_reason": "", "serving_target_id": "T1", "serving_target": "Target 1", "serving_target_index": 0,
    "target_lat": 35.0, "target_lon": 139.0, "target_alt_km": 0.0, "target_x_km": 1000.0,
    "target_y_km": 2000.0, "target_z_km": 3000.0, "steering_deg": 5.0, "target_elevation_deg": 45.0,
    "in_field_of_regard": True,
}


@pytest.fixture
def client():
    sp.APP.config["TESTING"] = True
    sp._USER_STATES.pop(USER_ID, None)
    with sp.APP.test_client() as test_client:
        with test_client.session_transaction() as sess:
            sess["user"] = {"sub": USER_ID}
        yield test_client
    sp._USER_STATES.pop(USER_ID, None)


def _start_live_recording(pointing_mode="nadir"):
    us = sp.get_user_state(USER_ID)
    us.coverage_aoi = {
        "lat": 35.0, "lon": 139.0, "side_length_km": 200, "bbox": None, "step_km": 50, "min_el_deg": 10,
        "time_multiplier": 1.0, "refresh_sec": 5, "beamwidth_deg": 4.5, "frequency_hz": 12e9,
        "const_mode": "live", "area_of_interest_mode": "manual", "category_id": 52, "duration_h": 1.0,
        "pointing_mode": pointing_mode, "targets": [{"id": "T1", "lat": 35.0, "lon": 139.0}],
    }
    # A start time with sub-second precision, so the raw and normalised forms differ.
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=123456)
    us.sim_start_time = now
    us.constellation_epoch = now
    us.live_session_active = True
    us.live_session_start = dt.datetime.now(dt.timezone.utc)
    us.live_session_duration = 3600.0
    if pointing_mode == "earth_fixed":
        # The live session's one result id, set when the session started.
        us.live_coverage_result_id = "live-session-1"
    return us


def _stub_engine(monkeypatch):
    monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *a, **k: SATS)

    def build(*_a, pointing_mode="nadir", coverage_time=None, coverage_result_id=None, **_k):
        if pointing_mode != "earth_fixed":
            return [dict(p) for p in GRID], dict(BOUNDS)
        # A complete v2 Earth-fixed result (one covered cell, one assignment
        # row): every live poll timestep must merge (R7-05).
        assignment = {**EF_ASSIGNMENT, "time": coverage_time}
        cell = {
            **GRID[0], "row": 0, "col": 0, "assignment_index": 0, "pointing_mode": "earth_fixed",
            "serving_satellite_present": True, "serving_beam_idle": False, "no_coverage_reason": None,
            "time": coverage_time, **{key: assignment[key] for key in sp._COVERAGE_COVERED_SERVING_KEYS},
        }
        return {
            "result_schema_version": 2,
            "coverage_config_hash": "hash-1",
            "coverage_result_id": coverage_result_id,
            "coverage_time": coverage_time,
            "pointing_mode": "earth_fixed",
            "satellite_order": ["SAT-1"],
            "points": [cell],
            "bounds": dict(BOUNDS),
            "coverage": {"assignment_table": [assignment]},
        }

    monkeypatch.setattr(sp, "build_coverage_grid", build)


def _capture_appends(monkeypatch, tmp_path):
    appended = []

    def capture(timesteps, *_a, **k):
        assert k.get("append") is True
        appended.extend(timesteps)

    monkeypatch.setattr(sp, "write_coverage_grid_csv", capture)
    monkeypatch.setattr(sp, "resolve_run_output_dir", lambda *a, **k: tmp_path)
    return appended


@pytest.mark.parametrize("polls", [1, 3])
def test_n_live_polls_append_n_timesteps(client, monkeypatch, tmp_path, polls):
    us = _start_live_recording()
    _stub_engine(monkeypatch)
    appended = _capture_appends(monkeypatch, tmp_path)

    for _ in range(polls):
        response = client.get("/poll")
        assert response.status_code == 200, response.get_json()
        assert response.get_json()["error"] is None

    assert len(appended) == polls
    # Each timestep is also kept for replay, once.
    assert len(us.live_session_timesteps) == polls


def test_an_earth_fixed_polls_csv_timestep_keeps_its_normalised_time_and_metadata(client, monkeypatch, tmp_path):
    us = _start_live_recording("earth_fixed")
    _stub_engine(monkeypatch)
    appended = _capture_appends(monkeypatch, tmp_path)

    response = client.get("/poll")
    assert response.status_code == 200, response.get_json()

    (timestep,) = appended
    normalised, error = sp.normalize_simulation_time(timestep["time_iso"])
    assert error is None and timestep["time_iso"] == normalised  # YYYY-MM-DDTHH:MM:SS.mmmZ
    assert timestep["time_iso"].endswith("Z") and "." in timestep["time_iso"]
    assert timestep["bounds"] == BOUNDS
    assert timestep["coverage_time"] == timestep["time_iso"]
    assert timestep["coverage_config_hash"] == "hash-1" and timestep["coverage_result_id"] == "live-session-1"
    assert timestep["assignment_table"] == [{**EF_ASSIGNMENT, "time": timestep["time_iso"]}]
    # The replay copy carries the same normalised time.
    assert us.live_session_timesteps[-1]["time_iso"] == timestep["time_iso"]


def test_a_failed_csv_append_stops_the_recording(client, monkeypatch, tmp_path):
    us = _start_live_recording()
    _stub_engine(monkeypatch)
    monkeypatch.setattr(sp, "resolve_run_output_dir", lambda *a, **k: tmp_path)

    def locked(*_a, **_k):
        raise PermissionError("coverage_grid.csv is open in another application")

    monkeypatch.setattr(sp, "write_coverage_grid_csv", locked)
    body = client.get("/poll").get_json()

    assert body["session_active"] is False and "Cannot write to CSV" in body["error"]
    assert us.live_session_active is False
