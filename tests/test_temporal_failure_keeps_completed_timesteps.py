"""A temporal run that fails part way keeps the timesteps it finished (R2-03).

REV4-05: earlier successful timesteps stay readable after a failure. Timesteps
run in parallel, so the failure handling waits for the earlier ones, reports the
lowest failing index, and keeps the unbroken run of finished timesteps before it.
"""

import datetime as dt
import json
import re
import shutil
import tempfile
import time
from pathlib import Path

import pytest
from astra_shared.earth_fixed_validation import EarthFixedRuntimeError
from engine_client import GridResult
from flask import session

import satellite_planner as sp
from tests.test_point_live_csv_commit import USER_ID


def _run_temporal(monkeypatch, fail, delay=None):
    snapshots = [[{"id": f"SAT-{i}", "lat": 0.0, "lon": 0.0, "alt_km": 550.0}] for i in range(4)]

    def grid(*args, **kwargs):
        index = next(i for i, snapshot in enumerate(snapshots) if kwargs.get("satellites") is snapshot)
        if delay and index in delay:
            time.sleep(delay[index])
        if index in fail:
            raise EarthFixedRuntimeError("coverage_propagation_failed", detail=f"timestep {index}")
        return [], {}

    monkeypatch.setattr(sp, "build_coverage_grid", grid)
    monkeypatch.setenv("RADIO_ENGINE_WORKERS", "4")
    with sp.APP.test_request_context("/"), pytest.raises(EarthFixedRuntimeError) as exc:
        session["user"] = {"sub": USER_ID}
        sp.compute_temporal_coverage_grid(
            dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc), 4 * 60 / 3600, 60, 0.0, 0.0, 100.0, None, 50.0,
            10.0, 40.0, 30.0, 4.5, 12e9, progress_cb=lambda message: None, precomputed_sat_snapshots=snapshots, user_id=USER_ID,
        )
    return exc.value


def test_a_failure_keeps_the_earlier_timesteps_even_while_they_are_still_running(monkeypatch):
    # Timestep 2 fails at once while 0 and 1 are still computing.
    exc = _run_temporal(monkeypatch, fail={2}, delay={0: 0.3, 1: 0.3})
    assert exc.failed_timestep_index == 2
    assert len(exc.completed_timesteps) == 2
    assert all(ts is not None for ts in exc.completed_timesteps)


def test_the_lowest_failing_timestep_is_the_one_reported(monkeypatch):
    # Timestep 3 fails first, but timestep 1 also fails: 1 is the run's failure.
    exc = _run_temporal(monkeypatch, fail={1, 3}, delay={0: 0.2, 1: 0.3})
    assert exc.failed_timestep_index == 1
    assert "timestep 1" in str(exc.detail if hasattr(exc, "detail") else exc)
    assert len(exc.completed_timesteps) == 1


def test_a_failed_synthetic_coverage_run_still_serves_the_finished_timesteps(monkeypatch):
    finished = [{"time_iso": "2026-01-01T00:00:00Z", "grid": [], "bounds": {}}, {"time_iso": "2026-01-01T00:01:00Z", "grid": [], "bounds": {}}]

    def temporal_fails_at_two(**kwargs):
        exc = EarthFixedRuntimeError("coverage_propagation_failed")
        exc.failed_timestep_index = 2
        exc.completed_timesteps = list(finished)
        raise exc

    isolated = tempfile.mkdtemp(prefix="astra-temporal-failure-")
    monkeypatch.setattr(sp, "PROJECTS_DIR", Path(isolated))
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: Path(isolated))
    monkeypatch.setattr(sp, "compute_temporal_coverage_grid", temporal_fails_at_two)
    monkeypatch.setattr(
        sp, "propagate_satellite_positions", lambda *args, **kwargs: [{"id": "SYN-1", "lat": 0.0, "lon": 0.0, "alt_km": 550.0}]
    )
    params = {
        "const_mode": "synthetic", "analysis_mode": "coverage", "num_planes": "1", "sats_per_plane": "1",
        "altitude_km": "550", "inclination_deg": "53", "cov_lat": "12", "cov_lon": "77", "cov_side": "100",
        "grid_granularity": "10", "min_el_deg": "0", "coverage_duration_h": "0.1", "coverage_step_s": "60",
        "frequency": "12", "eirp": "70", "rx_gain": "0", "beamwidth": "3", "rf_schema_version": "1",
        "clutter_mode": "disabled", "clutter_percentile": "50",
    }
    try:
        with sp.APP.test_client() as client:
            with client.session_transaction() as sess:
                sess["user"] = {"sub": "temporal-failure-user"}
            loading = client.get("/globe_loading", query_string=params).get_data(as_text=True)
            run_id = re.search(r"runId: '([^']+)'", loading).group(1)
            prepared = client.get("/globe", query_string={**params, "prepare": "1", "run_id": run_id})
            assert prepared.status_code == 500

            first = client.get(f"/timestep/0?run_id={run_id}")
            second = client.get(f"/timestep/1?run_id={run_id}")
            failed = client.get(f"/timestep/2?run_id={run_id}")
    finally:
        shutil.rmtree(isolated, ignore_errors=True)

    assert first.status_code == 200 and first.get_json()["time_iso"] == finished[0]["time_iso"]
    assert second.status_code == 200 and second.get_json()["time_iso"] == finished[1]["time_iso"]
    # The unfinished index returns the run's stored failure envelope.
    assert failed.status_code == 500
    assert failed.get_json()["errors"][0]["code"] == "coverage_propagation_failed"


# Footprint: the same REV4-05 rule, through the real loading -> prepare ->
# /footprint_timestep flow. The prepare response itself is unchanged.

from tests.test_footprint_threshold_route import GEO_MANUAL, USER_ID as FOOTPRINT_USER, _client, _params, engine  # noqa: E402,F401


def _run_ids():
    user_state = sp.get_user_state(FOOTPRINT_USER)
    with user_state.run_registry_lock:
        return set(user_state.run_registry)


def _run_logged(text, earlier_run_ids):
    """True once a Footprint run of FOOTPRINT_USER started by this test has logged a progress
    line containing `text`. Runs left by earlier tests are ignored."""
    user_state = sp.get_user_state(FOOTPRINT_USER)
    with user_state.run_registry_lock:
        executions = [e for run_id, e in user_state.run_registry.items() if run_id not in earlier_run_ids]
    return any(text in str(message) for execution in executions for message in list(execution.state.progress.messages))


def _failing_footprint_run(engine, monkeypatch):  # noqa: F811
    calls = []
    real_footprint = sp._radio_footprint_http
    earlier_run_ids = _run_ids()

    def footprint_fails_on_third(satellites, rf_params, threshold_dbm, timestamp_iso, **kwargs):
        calls.append(timestamp_iso)
        if len(calls) == 3:
            # Fail only once the run has read timesteps 0 and 1. Futures that are already
            # done when as_completed() starts come back in no fixed order, so failing at once
            # could let this failure be read first, before any "Computing timestep" line.
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and not _run_logged("Computing timestep 2/3", earlier_run_ids):
                time.sleep(0.01)
            raise RuntimeError("footprint engine unavailable")
        return real_footprint(satellites, rf_params, threshold_dbm, timestamp_iso, **kwargs)

    monkeypatch.setattr(sp, "_radio_footprint_http", footprint_fails_on_third)
    monkeypatch.setenv("FOOTPRINT_ENGINE_WORKERS", "1")  # timesteps run in index order
    client = _client()
    params = {key: value for key, value in _params(**GEO_MANUAL, rx_power_threshold_dbm="-110").items() if key != "prepare"}
    loading = client.get("/footprint_loading", query_string=params).get_data(as_text=True)
    run_id = re.search(r"runId: '([^']+)'", loading).group(1)
    prepared = client.get("/footprint", query_string={**params, "prepare": "1", "run_id": run_id})
    return client, run_id, prepared, calls


def test_a_failed_footprint_run_serves_its_finished_timesteps(engine, monkeypatch):  # noqa: F811
    client, run_id, prepared, calls = _failing_footprint_run(engine, monkeypatch)

    # The prepare response is the same as before this change.
    assert prepared.status_code == 500
    assert prepared.get_json()["error"] == "Failed to compute footprints: footprint engine unavailable"
    assert prepared.get_json()["ready"] is False

    first = client.get(f"/footprint_timestep/0?run_id={run_id}")
    second = client.get(f"/footprint_timestep/1?run_id={run_id}")
    failed = client.get(f"/footprint_timestep/2?run_id={run_id}")
    assert first.status_code == 200 and first.get_json()["timestamp"] == calls[0]
    assert second.status_code == 200 and second.get_json()["timestamp"] == calls[1]
    assert failed.status_code == 500
    assert failed.get_json()["errors"][0]["message"] == "footprint engine unavailable"


def test_a_failed_footprint_run_records_the_failing_timestep(engine, monkeypatch):  # noqa: F811
    client, run_id, _prepared, _calls = _failing_footprint_run(engine, monkeypatch)
    user_state = sp.get_user_state(FOOTPRINT_USER)
    with user_state.run_registry_lock:
        execution = user_state.run_registry[run_id]
    assert execution.lifecycle_state == "failed"
    assert execution.failure["schema"] == "earth_fixed_run_failure_v1"
    assert execution.failure["failed_timestep_index"] == 2
    assert execution.failure["failed_operation"] == "temporal_footprint"


def test_another_user_cannot_read_a_failed_footprint_run(engine, monkeypatch):  # noqa: F811
    _client_owner, run_id, _prepared, _calls = _failing_footprint_run(engine, monkeypatch)
    other = sp.APP.test_client()
    with other.session_transaction() as flask_session:
        flask_session["user"] = {"sub": "someone-else"}
    response = other.get(f"/footprint_timestep/0?run_id={run_id}")
    # The run is not in the other user's registry, so it is refused as unknown.
    assert response.status_code == 410
    assert "footprints" not in (response.get_json() or {})


def test_the_loading_page_still_shows_the_footprint_failure_message(engine, monkeypatch):  # noqa: F811
    # The loading page polls /footprint_progress; it must keep showing the same
    # message and log as before the run started keeping its finished timesteps.
    client, run_id, _prepared, _calls = _failing_footprint_run(engine, monkeypatch)
    progress = client.get(f"/footprint_progress?run_id={run_id}")
    assert progress.status_code == 200
    body = progress.get_json()
    assert body["error"] == "Failed to compute footprints: footprint engine unavailable"
    assert body["complete"] is True
    assert body["run_id"] == run_id
    assert any("Computing timestep" in str(message) for message in body["messages"])


def test_a_footprint_run_that_failed_some_other_way_still_returns_its_stored_failure(engine, monkeypatch):  # noqa: F811
    # Without a progress message from the preparation (the failure escaped to
    # the run guard), the progress route keeps returning the stored failure.
    client, run_id, _prepared, _calls = _failing_footprint_run(engine, monkeypatch)
    sp.get_user_state(FOOTPRINT_USER).run_registry[run_id].state.progress.error = None
    progress = client.get(f"/footprint_progress?run_id={run_id}")
    assert progress.status_code == 500
    assert progress.get_json()["errors"][0]["message"] == "footprint engine unavailable"



# R3-04: a run that fails at its first timestep must never serve timesteps it
# inherited from the user's earlier state (a run's state is copied from it).

_STALE = [{"time_iso": "2025-01-01T00:00:00Z", "grid": [], "bounds": {}, "stale": True}] * 3


def _synthetic_params(**extra):
    return {
        "const_mode": "synthetic", "analysis_mode": "coverage", "num_planes": "1", "sats_per_plane": "1",
        "altitude_km": "550", "inclination_deg": "53", "cov_lat": "12", "cov_lon": "77", "cov_side": "100",
        "grid_granularity": "10", "min_el_deg": "0", "coverage_duration_h": "0.1", "coverage_step_s": "60",
        "frequency": "12", "eirp": "70", "rx_gain": "0", "beamwidth": "3", "rf_schema_version": "1",
        "clutter_mode": "disabled", "clutter_percentile": "50", **extra,
    }


def _run_failing_at_first_timestep(monkeypatch, user, params, positions=None):
    isolated = tempfile.mkdtemp(prefix="astra-index0-")
    monkeypatch.setattr(sp, "PROJECTS_DIR", Path(isolated))
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: Path(isolated))
    if positions is None:
        positions = [{"id": "SYN-1", "lat": 0.0, "lon": 0.0, "alt_km": 550.0}]
    monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *args, **kwargs: positions)
    sp._USER_STATES.pop(user, None)
    sp.get_user_state(user).precomputed_timesteps = list(_STALE)  # an earlier run's timesteps
    try:
        with sp.APP.test_client() as client:
            with client.session_transaction() as sess:
                sess["user"] = {"sub": user}
            loading = client.get("/globe_loading", query_string=params).get_data(as_text=True)
            run_id = re.search(r"runId: '([^']+)'", loading).group(1)
            prepared = client.get("/globe", query_string={**params, "prepare": "1", "run_id": run_id})
            first = client.get(f"/timestep/0?run_id={run_id}")
    finally:
        shutil.rmtree(isolated, ignore_errors=True)
    return prepared, first


def test_a_run_failing_at_its_first_timestep_serves_no_inherited_timesteps(monkeypatch):
    def fails_at_first_timestep(**kwargs):
        exc = EarthFixedRuntimeError("coverage_propagation_failed")
        exc.failed_timestep_index = 0
        exc.completed_timesteps = []
        raise exc

    monkeypatch.setattr(sp, "compute_temporal_coverage_grid", fails_at_first_timestep)
    prepared, first = _run_failing_at_first_timestep(monkeypatch, "index0-user", _synthetic_params())
    assert prepared.status_code == 500
    # Not the inherited data: the run's own stored failure.
    assert first.status_code == 500
    assert first.get_json()["errors"][0]["code"] == "coverage_propagation_failed"


def test_a_polygon_run_failing_at_its_first_timestep_serves_no_inherited_timesteps(monkeypatch):
    calls = []

    def polygon_fails(*args, **kwargs):
        calls.append(1)
        raise EarthFixedRuntimeError("coverage_propagation_failed")

    region = {"id": "poly-1", "name": "P", "step_km": 10.0, "components": []}
    monkeypatch.setattr(sp, "_build_polygon_regions", lambda us, user_id: ([region], None))
    monkeypatch.setattr(sp, "_polygon_regions_union_bbox", lambda regions: ((76.9, 11.9, 77.1, 12.1), 12.0, 77.0, 20.0))
    monkeypatch.setattr(sp, "_compute_polygon_coverage", polygon_fails)
    prepared, first = _run_failing_at_first_timestep(
        monkeypatch, "index0-polygon-user", _synthetic_params(area_of_interest_mode="polygon")
    )
    assert calls, "the polygon compute path was not reached"
    assert prepared.status_code == 500
    assert first.status_code == 500
    assert first.get_json()["errors"][0]["code"] == "coverage_propagation_failed"


# R4-01: the live and fixed coverage paths start the run's timesteps empty too.


@pytest.mark.parametrize(
    "mode_params",
    [
        {"const_mode": "live", "polling_interval_s": "10", "live_recording_duration_h": "0.1"},
        {"const_mode": "fixed", "fixed_sat_lat": "12", "fixed_sat_lon": "77", "fixed_sat_alt_km": "550"},
    ],
    ids=["live", "fixed"],
)
def test_a_live_or_fixed_run_that_fails_serves_no_inherited_timesteps(monkeypatch, mode_params):
    calls = []

    def grid_fails(*args, **kwargs):
        calls.append(1)
        raise EarthFixedRuntimeError("coverage_propagation_failed")

    monkeypatch.setattr(sp, "build_coverage_grid", grid_fails)
    # Live loads its TLEs before the grid; give it one satellite.
    monkeypatch.setattr(
        sp,
        "build_live_coverage_constellation",
        lambda *a, **k: [{"id": "LIVE-1", "lat": 0.0, "lon": 0.0, "alt_km": 550.0}],
    )
    prepared, first = _run_failing_at_first_timestep(
        monkeypatch, f"index0-{mode_params['const_mode']}-user", _synthetic_params(**mode_params)
    )
    assert calls, "the coverage grid was not reached"
    assert prepared.status_code == 500
    # Not the inherited data: the run's own stored failure.
    assert first.status_code == 500
    assert first.get_json()["errors"][0]["code"] == "coverage_propagation_failed"


# The same rule when the GEO multibeam path returns before the per-mode
# branches (it succeeds here; the helper only seeds the inherited timesteps).


def test_a_geo_multibeam_coverage_run_serves_no_inherited_timesteps(monkeypatch):
    calls = []

    def cinr_grid(**kwargs):
        calls.append(1)
        return GridResult(
            [{"lat": 12.0, "lon": 77.0, "cinr_db": 10.0}],
            {"min_lat": 11.0, "max_lat": 13.0, "min_lon": 76.0, "max_lon": 78.0},
        )

    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", cinr_grid)
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda *args, **kwargs: None)
    params = _synthetic_params(
        const_mode="geo",
        geo_source="manual",
        geo_satellites_json=json.dumps([{"id": "GEO-1", "name": "GEO-1", "lat": 0.0, "lon": 77.0, "alt_km": 35786.0}]),
        multibeam_enabled="1",
        multibeam_json=json.dumps([{"label": "B1", "target_lat": 12.0, "target_lon": 77.0}]),
        freq_reuse_factor="1",
        step_s="60",
    )
    geo = [{"id": "GEO-1", "name": "GEO-1", "canonical_sat_id": "GEO-1", "lat": 0.0, "lon": 77.0, "alt_km": 35786.0}]
    prepared, first = _run_failing_at_first_timestep(monkeypatch, "index0-multibeam-user", params, positions=geo)
    assert calls, "the multibeam compute path was not reached"
    assert prepared.status_code == 200, prepared.get_data(as_text=True)
    assert first.status_code != 200
    assert "stale" not in first.get_data(as_text=True)
