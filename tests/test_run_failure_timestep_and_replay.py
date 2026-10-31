"""earth_fixed_run_failure_v1.failed_timestep_index is populated, and a failed
run's replay still serves the timesteps saved before the failure."""

import datetime as dt
import json
import time
import uuid

import pytest
from astra_shared import live_source_store
from astra_shared.earth_fixed_validation import EarthFixedRuntimeError
from flask import session

import satellite_planner as sp
from tests.test_point_live_csv_commit import USER_ID, _start_live_point_run, client  # noqa: F401


def test_temporal_coverage_tags_the_failing_timestep(monkeypatch):
    snapshots = [[{"id": f"SAT-{i}", "lat": 0.0, "lon": 0.0, "alt_km": 550.0}] for i in range(4)]

    def grid(*args, **kwargs):
        if kwargs.get("satellites") is snapshots[2]:
            raise EarthFixedRuntimeError("coverage_propagation_failed")
        return [], {}

    monkeypatch.setattr(sp, "build_coverage_grid", grid)
    monkeypatch.setenv("RADIO_ENGINE_WORKERS", "1")
    with sp.APP.test_request_context("/"), pytest.raises(EarthFixedRuntimeError) as exc:
        session["user"] = {"sub": USER_ID}
        sp.compute_temporal_coverage_grid(
            dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc), 4 * 60 / 3600, 60, 0.0, 0.0, 100.0, None, 50.0,
            10.0, 40.0, 30.0, 4.5, 12e9, progress_cb=lambda message: None, precomputed_sat_snapshots=snapshots, user_id=USER_ID,
        )
    assert exc.value.failed_timestep_index == 2
    assert sp._failed_timestep_index(exc.value, sp.UserState(), "coverage", live=False) == 2


def test_live_point_failure_records_the_index_of_the_sample_that_failed(client, monkeypatch):  # noqa: F811
    run_id = _start_live_point_run()
    client.get(f"/view_poll?run_id={run_id}")
    time.sleep(0.01)
    client.get(f"/view_poll?run_id={run_id}")

    def engine_fails(*args, **kwargs):
        raise EarthFixedRuntimeError("point_time_collision")

    monkeypatch.setattr(sp, "_radio_point_analysis_bulk", engine_fails)
    time.sleep(0.01)
    assert client.get(f"/view_poll?run_id={run_id}").status_code == 500

    failure = live_source_store.retrieve_run(run_id)["run_failure"]
    assert failure["schema"] == "earth_fixed_run_failure_v1"
    assert failure["failed_timestep_index"] == 2  # samples 0 and 1 were committed


def _failed_run_with_replay(tmp_path, monkeypatch, timesteps, analysis_mode="coverage"):
    run_id = uuid.uuid4().hex
    failure = {
        "schema": "earth_fixed_run_failure_v1",
        "error_envelope": {"error": "earth_fixed_runtime_failed", "errors": [{"code": "coverage_propagation_failed"}]},
        "failed_timestep_index": len(timesteps),
    }
    live_source_store.store_run(
        {
            "kind": "live_source_selection_v2",
            "analysis_mode": analysis_mode,
            "user_id": USER_ID,
            "_lifecycle_state": "failed",
            "_lifecycle_generation": 1,
            "run_failure": failure,
        },
        run_id=run_id,
    )
    project = tmp_path / "proj"
    project.mkdir()
    name = "footprint_replay.json" if analysis_mode == "footprint" else "replay.json"
    (project / name).write_text(json.dumps({"timesteps": timesteps, "rf_settings": {}}), encoding="utf-8")
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(sp, "get_project_dir", lambda name, user_id=None: project)
    monkeypatch.setattr(sp, "_load_saved_rf_settings", lambda value, label=None: {})
    return run_id, failure


@pytest.mark.parametrize(
    ("route", "analysis_mode", "count_key"),
    [("/load_replay/proj", "coverage", "loaded"), ("/load_footprint_replay/proj", "footprint", "num_timesteps")],
)
def test_failed_run_replay_serves_the_timesteps_saved_before_the_failure(
    client, tmp_path, monkeypatch, route, analysis_mode, count_key  # noqa: F811
):
    timesteps = [{"time_iso": "2026-01-01T00:00:00Z", "grid": []}, {"time_iso": "2026-01-01T00:01:00Z", "grid": []}]
    run_id, failure = _failed_run_with_replay(tmp_path, monkeypatch, timesteps, analysis_mode)

    response = client.post(f"{route}?run_id={run_id}&analysis={analysis_mode}")

    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body[count_key] == 2
    assert body["run_failure"]["failed_timestep_index"] == 2


def test_failed_run_with_nothing_saved_still_returns_the_stored_envelope(client, tmp_path, monkeypatch):  # noqa: F811
    run_id, failure = _failed_run_with_replay(tmp_path, monkeypatch, [])
    response = client.post(f"/load_replay/proj?run_id={run_id}")
    assert response.status_code == 500
    assert response.get_json() == failure["error_envelope"]
