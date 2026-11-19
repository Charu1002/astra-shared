"""Save Project is bound to the run it names (R5-01), from one locked snapshot (R5-02).

The save thread used to read the user-wide state (another run's replay, RF
settings and epoch, or none) and fall back to Current/BASE_DIR for files, so
saving run A while run B was current could produce a project mixing both. The
route now binds the run before the thread starts: the replay inputs come from
that run's own state or record, the files from a private copy of that run's
folder taken under point_live_session_lock, and a malformed, unknown, foreign
or mode-mismatched run id is refused.
"""

import datetime as dt
import json
import time
from pathlib import Path

import pytest
from astra_shared import live_source_store

import satellite_planner as sp
from csv_writers import export_manifest_path, run_window_path
from progress_state import RunExecution, UserState

USER = "save-binding-user"
OTHER = "save-binding-other"
RF = {
    "rf_schema_version": 2,
    "digital_link": False,
    "mcs_selection": "fixed",
    "modulation": "QPSK",
    "code_rate": 0.5,
    "shannon_attenuation_factor": 1.0,
    "overhead_percent": 0.0,
    "clutter_mode": "disabled",
    "clutter_percentile": None,
}
EPOCH_A = dt.datetime(2026, 10, 5, 4, 30, tzinfo=dt.timezone.utc)
EPOCH_B = dt.datetime(2026, 10, 7, 0, 0, tzinfo=dt.timezone.utc)
POINT_CSV = "timestamp,sat_id,elevation_deg,received_power_dbm\n2026-10-05T04:30:00Z,{tag},20,-100\n"


@pytest.fixture
def env(monkeypatch, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("ASTRA_DATA_DIR", str(data_dir))
    live_source_store.init_schema()
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path / "projects")
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    monkeypatch.setattr(sp, "BASE_DIR", base_dir)
    sp.APP.config["TESTING"] = True
    sp._USER_STATES.pop(USER, None)
    sp._RUN_SETTINGS_BY_TOKEN.clear()
    sp._RUN_TOKEN_BY_RUN.clear()
    with sp.APP.test_client() as client:
        with client.session_transaction() as sess:
            sess["user"] = {"sub": USER}
        yield client, tmp_path
    sp._USER_STATES.pop(USER, None)


def _current(tmp_path: Path) -> Path:
    folder = tmp_path / "projects" / USER / sp.CURRENT_PROJECT_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _project(tmp_path: Path, name: str) -> Path:
    return tmp_path / "projects" / USER / name


def _base() -> UserState:
    return sp.get_user_state(USER)


def _run_folder(tmp_path: Path, run_id: str, tag: str) -> Path:
    folder = _current(tmp_path) / "runs" / run_id
    folder.mkdir(parents=True, exist_ok=True)
    csv_path = folder / "point_analysis.csv"
    csv_path.write_text(POINT_CSV.format(tag=tag), encoding="utf-8")
    export_manifest_path(csv_path).write_text(json.dumps({"tag": tag}), encoding="utf-8")
    run_window_path(csv_path).write_text(json.dumps({"run_id": run_id, "tag": tag}), encoding="utf-8")
    (folder / "satellite_footprint.csv").write_text(f"scope\n{tag}\n", encoding="utf-8")
    return folder


def _run_state(tag: str, epoch: dt.datetime, step: float, eirp: float) -> UserState:
    state = UserState()
    state.precomputed_point_analysis_timesteps = [{"tag": tag, "kind": "point"}]
    state.precomputed_timesteps = [{"tag": tag, "kind": "coverage"}]
    state.precomputed_footprints = [{"tag": tag, "kind": "footprint"}]
    state.constellation_epoch = epoch
    state.cached_polling_interval = step
    state.cached_footprint_polling_interval = step + 1
    state.footprint_rx_power_threshold = -100.0 - eirp
    # Replay writers persist a completed Version 2 RF block.  Keep the test
    # run snapshots realistic so this suite verifies preservation of the
    # run-bound RF settings rather than an obsolete unversioned placeholder.
    state.footprint_rf_params = {**RF, "tag": tag}
    state.cached_rf_params = {**RF, "eirp_dbw": eirp, "antenna_model": f"model-{tag}"}
    state.coverage_aoi = {"city": f"city-{tag}"}
    return state


def _settings(mode: str = "point", **extra) -> dict:
    """The project settings a page records for a run as it starts it."""
    settings = {"constellation": {"mode": "live"}, "analysis": {"mode": mode}, "rf": dict(RF)}
    settings.update(extra)
    return settings


def _inputs(run_id: str, mode: str = "point", user_id: str = USER, **params) -> dict:
    """The run_inputs record a loading route writes for a run as it starts it."""
    return {
        "schema": "run_inputs_v1",
        "run_id": run_id,
        "user_id": user_id,
        "analysis_mode": mode,
        "params": {"analysis_mode": mode, **params},
    }


def _write_inputs(record: dict) -> Path:
    folder = sp.PROJECTS_DIR / record["user_id"] / sp.CURRENT_PROJECT_FOLDER / "runs" / record["run_id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / sp.RUN_INPUTS_FILENAME).write_text(json.dumps(record), encoding="utf-8")
    return folder


def _reserve(
    run_id: str,
    mode: str,
    state: UserState,
    user_id: str = USER,
    settings: dict | None = None,
    inputs: dict | None = None,
) -> RunExecution:
    base = _base()
    execution = RunExecution(run_id=run_id, user_id=user_id, analysis_mode=mode, state=state)
    execution.run_inputs = inputs if inputs is not None else _inputs(run_id, mode, user_id)
    with base.run_registry_lock:
        base.run_registry[run_id] = execution
    sp._record_run_settings_for_run(user_id, run_id, settings if settings is not None else _settings(mode))
    return execution


def _populate_user_wide_state_and_current(tmp_path: Path) -> None:
    """What another run (B) left user-wide: none of it may reach a save of A."""
    base = _base()
    other = _run_state("B", EPOCH_B, 9.0, 99.0)
    for name in (
        "precomputed_point_analysis_timesteps",
        "precomputed_timesteps",
        "precomputed_footprints",
        "constellation_epoch",
        "cached_polling_interval",
        "cached_footprint_polling_interval",
        "footprint_rx_power_threshold",
        "footprint_rf_params",
        "cached_rf_params",
        "coverage_aoi",
    ):
        setattr(base, name, getattr(other, name))
    current = _current(tmp_path)
    (current / "point_analysis.csv").write_text(POINT_CSV.format(tag="current"), encoding="utf-8")
    (current / "coverage_grid.csv").write_text("scope\ncurrent\n", encoding="utf-8")
    (current / "multibeam_footprint.csv").write_text("scope\ncurrent\n", encoding="utf-8")
    (current / "LastRunConfig.json").write_text('{"config": {"tag": "B"}}', encoding="utf-8")
    (sp.BASE_DIR / "point_analysis.csv").write_text(POINT_CSV.format(tag="base"), encoding="utf-8")


def _payload(name: str, mode: str = "point", run_id=None, **extra) -> dict:
    body = {"name": name, "constellation": {"mode": "live"}, "analysis": {"mode": mode}, "rf": dict(RF)}
    if run_id is not None:
        body["run_id"] = run_id
    body.update(extra)
    return body


def _save(client, body: dict):
    response = client.post("/save_project", json=body)
    progress = {}
    if response.status_code == 200:
        deadline = time.time() + 10
        while time.time() < deadline:
            progress = client.get("/save_progress").get_json() or {}
            if progress.get("complete"):
                break
            time.sleep(0.02)
        assert progress.get("success"), progress
    return response, progress


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_replay_writer_converts_an_unversioned_legacy_rf_block_to_version_2():
    """A saved Version 1 replay is persisted with the Version 2 RF contract."""
    replay_rf = sp._prepare_replay_rf_settings(
        {
            "data_rate_bps": 10_000_000,
            "modulation": "16QAM",
            "code_rate": 0.75,
            "clutter_mode": "disabled",
        }
    )

    assert replay_rf["rf_schema_version"] == 2
    assert replay_rf["digital_link"] is True
    assert replay_rf["mcs_selection"] == "fixed"
    assert "data_rate_bps" not in replay_rf


def test_replay_writer_preserves_unversioned_normalized_version_2_rf():
    replay_rf = sp._prepare_replay_rf_settings(
        {
            "digital_link": True,
            "mcs_selection": "Auto",
            "shannon_attenuation_factor": 0.6,
            "overhead_percent": 14.0,
            "clutter_mode": "disabled",
        }
    )

    assert replay_rf["rf_schema_version"] == 2
    assert replay_rf["digital_link"] is True
    assert replay_rf["mcs_selection"] == "Auto"
    assert replay_rf["shannon_attenuation_factor"] == 0.6
    assert replay_rf["overhead_percent"] == 14.0


@pytest.mark.parametrize("mode", ["point", "coverage", "footprint"])
def test_saving_run_a_while_run_b_is_current_saves_only_run_as_artifacts(env, mode):
    client, tmp_path = env
    _populate_user_wide_state_and_current(tmp_path)
    _run_folder(tmp_path, "runA", "A")
    _run_folder(tmp_path, "runB", "B")
    _reserve("runA", mode, _run_state("A", EPOCH_A, 3.0, 41.0))
    _reserve("runB", mode, _run_state("B", EPOCH_B, 9.0, 99.0))
    _base().current_run_id = "runB"

    response, _ = _save(client, _payload("project-a", mode, run_id="runA"))
    assert response.status_code == 200, response.get_json()

    project = _project(tmp_path, "project-a")
    assert (project / "point_analysis.csv").read_text(encoding="utf-8") == POINT_CSV.format(tag="A")
    assert _json(export_manifest_path(project / "point_analysis.csv")) == {"tag": "A"}
    assert _json(run_window_path(project / "point_analysis.csv"))["tag"] == "A"
    assert (project / "satellite_footprint.csv").read_text(encoding="utf-8") == "scope\nA\n"
    # Nothing from Current or BASE_DIR: those belong to no particular run.
    assert not (project / "coverage_grid.csv").exists()
    assert not (project / "multibeam_footprint.csv").exists()
    assert not (project / "LastRunConfig.json").exists()
    config = _json(project / "config.json")
    assert "run_id" not in config and config["has_replay"] is True

    # As on main, a live footprint save also writes replay.json from the point series.
    replay = _json(project / "replay.json")
    assert replay["timesteps"] == [{"tag": "A", "kind": "coverage" if mode == "coverage" else "point"}]
    assert replay["epoch_iso"] == EPOCH_A.isoformat()
    assert replay["step_s"] == 3.0
    assert replay["city"] == "city-A"
    assert replay["rf_settings"]["eirp_dbw"] == 41.0
    assert replay["rf_settings"]["antenna_model"] == "model-A"
    if mode == "footprint":
        footprint = _json(project / "footprint_replay.json")
        assert footprint["timesteps"] == [{"tag": "A", "kind": "footprint"}]
        assert footprint["epoch_iso"] == EPOCH_A.isoformat()
        assert footprint["step_s"] == 4.0
        assert footprint["rx_power_threshold_dbm"] == -141.0
        assert footprint["rf_settings"]["tag"] == "A"
        assert footprint["rf_settings"]["rf_schema_version"] == 2
        assert config["has_footprint_replay"] is True
    else:
        assert not (project / "footprint_replay.json").exists()


def _store(run_id: str, *, user_id=USER, mode="point", lifecycle="active", with_interval=True, inputs=None) -> None:
    record = {
        "kind": "live_source_selection_v2",
        "analysis_mode": mode,
        "scenario_epoch": "2026-10-05T04:30:00Z",
        "coverage_aoi": {"city": "city-row"},
        "cached_rf_params": {"eirp_dbw": 52.0, "antenna_model": "model-row"},
        "point_analysis": {"timesteps": [{"tag": "row-live"}], "replay_timesteps": [{"tag": "row-replay"}]},
        "coverage": {"timesteps": [{"tag": "row-coverage"}]},
        "footprint": {
            "timesteps": [],
            "precomputed_footprints": [{"tag": "row-footprint"}],
            "rf_params": {**RF, "tag": "row"},
            "rx_power_threshold": -120.0,
            "polling_interval": 11,
        },
        "_lifecycle_state": lifecycle,
        "run_settings": _settings(mode),
    }
    if user_id is not None:
        record["user_id"] = user_id
    if with_interval:
        record["cached_polling_interval"] = 7
    live_source_store.store_run(record, run_id=run_id)
    if user_id is not None:
        _write_inputs(inputs if inputs is not None else _inputs(run_id, mode, user_id))


@pytest.mark.parametrize("lifecycle", ["active", "closed", "failed"])
def test_a_persisted_run_saves_from_its_own_record_in_any_lifecycle_state(env, lifecycle):
    client, tmp_path = env
    _populate_user_wide_state_and_current(tmp_path)
    _run_folder(tmp_path, "liveA", "A")
    _store("liveA", lifecycle=lifecycle)

    response, _ = _save(client, _payload("project-live", run_id="liveA"))
    assert response.status_code == 200, response.get_json()

    project = _project(tmp_path, "project-live")
    replay = _json(project / "replay.json")
    assert replay["timesteps"] == [{"tag": "row-live"}]
    assert replay["step_s"] == 7
    assert replay["epoch_iso"] == "2026-10-05T04:30:00+00:00"
    assert replay["city"] == "city-row"
    assert replay["rf_settings"]["eirp_dbw"] == 52.0
    assert (project / "point_analysis.csv").read_text(encoding="utf-8") == POINT_CSV.format(tag="A")


def test_a_persisted_footprint_run_saves_its_footprint_replay_from_the_record(env):
    client, tmp_path = env
    _populate_user_wide_state_and_current(tmp_path)
    _run_folder(tmp_path, "liveF", "F")
    _store("liveF", mode="footprint", lifecycle="closed")

    response, _ = _save(client, _payload("project-fp", "footprint", run_id="liveF"))
    assert response.status_code == 200, response.get_json()

    replay = _json(_project(tmp_path, "project-fp") / "footprint_replay.json")
    assert replay["timesteps"] == [{"tag": "row-footprint"}]
    assert replay["step_s"] == 11
    assert replay["rx_power_threshold_dbm"] == -120.0
    assert replay["rf_settings"]["tag"] == "row"
    assert replay["rf_settings"]["rf_schema_version"] == 2


def test_a_record_without_a_stored_cadence_uses_the_runs_state_then_the_default(env):
    client, tmp_path = env
    _populate_user_wide_state_and_current(tmp_path)
    _store("oldRow", with_interval=False)

    response, _ = _save(client, _payload("old-default", run_id="oldRow"))
    assert response.status_code == 200, response.get_json()
    assert _json(_project(tmp_path, "old-default") / "replay.json")["step_s"] == 5.0  # not the user-wide 9.0

    execution = _reserve("oldRow", "point", _run_state("A", EPOCH_A, 3.0, 41.0))
    execution.persisted = True
    response, _ = _save(client, _payload("old-state", run_id="oldRow"))
    assert response.status_code == 200, response.get_json()
    assert _json(_project(tmp_path, "old-state") / "replay.json")["step_s"] == 3.0


def test_an_old_live_session_saves_its_own_cadence_not_a_newer_runs(env):
    # R6-02: a Point live session saved after a newer run changed the user-wide
    # cadence keeps the step it was recorded at.
    client, tmp_path = env
    _populate_user_wide_state_and_current(tmp_path)  # the newer run B: 9 s cadence
    _run_folder(tmp_path, "oldSession", "S")
    _write_inputs(_inputs("oldSession"))
    base = _base()
    base.point_live_sessions_by_run["oldSession"] = {
        "live_point_analysis_timesteps": [{"tag": "session"}],
        "constellation_epoch": EPOCH_A,
        "cached_rf_params": {"eirp_dbw": 41.0, "antenna_model": "model-session"},
        "cached_polling_interval": 3.0,
    }
    assert base.cached_polling_interval == 9.0

    response, _ = _save(client, _payload("old-session", run_id="oldSession"))
    assert response.status_code == 200, response.get_json()

    project = _project(tmp_path, "old-session")
    replay = _json(project / "replay.json")
    assert replay["step_s"] == 3.0  # the session's, not the newer run's 9.0
    assert replay["timesteps"] == [{"tag": "session"}]
    assert replay["epoch_iso"] == EPOCH_A.isoformat()
    assert replay["rf_settings"]["eirp_dbw"] == 41.0
    assert (project / "point_analysis.csv").read_text(encoding="utf-8") == POINT_CSV.format(tag="S")


def _setup_unavailable(case: str, tmp_path: Path) -> None:
    if case == "foreign-record":
        _store("theRun", user_id=OTHER)
    elif case == "record-without-owner":
        _store("theRun", user_id=None)
    elif case == "foreign-reservation":
        _reserve("theRun", "point", _run_state("X", EPOCH_A, 3.0, 1.0), user_id=OTHER)


@pytest.mark.parametrize("case", ["unknown", "foreign-record", "record-without-owner", "foreign-reservation"])
def test_an_unknown_or_foreign_run_is_refused_with_nothing_saved(env, case):
    client, tmp_path = env
    _populate_user_wide_state_and_current(tmp_path)
    _setup_unavailable(case, tmp_path)

    response, _ = _save(client, _payload("refused", run_id="theRun"))
    assert response.status_code == 404
    assert response.get_json() == {"error": sp.SAVE_RUN_UNAVAILABLE_MESSAGE, "code": "save_run_unavailable"}
    assert not _project(tmp_path, "refused").exists()
    assert _base().save_progress.get("active") is not True


@pytest.mark.parametrize("persisted", [False, True])
def test_a_run_of_another_analysis_mode_is_refused(env, persisted):
    client, tmp_path = env
    if persisted:
        _store("covRun", mode="coverage")
    else:
        _reserve("covRun", "coverage", _run_state("C", EPOCH_A, 3.0, 1.0))

    response, _ = _save(client, _payload("mismatch", "point", run_id="covRun"))
    assert response.status_code == 409
    body = response.get_json()
    assert body["code"] == "save_run_mismatch"
    assert "coverage run" in body["error"] and "point" in body["error"]
    assert not _project(tmp_path, "mismatch").exists()


@pytest.mark.parametrize("run_id", ["../escape", "a" * 65, 7, ["runA"], "has space"])
def test_a_malformed_run_id_is_refused(env, run_id):
    client, tmp_path = env
    response, _ = _save(client, _payload("malformed", run_id=run_id))
    assert response.status_code == 400
    assert response.get_json()["code"] == "save_run_invalid"
    assert not _project(tmp_path, "malformed").exists()


def test_a_run_store_error_fails_closed(env, monkeypatch):
    client, tmp_path = env

    def broken(run_id):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(live_source_store, "retrieve_run", broken)
    response, _ = _save(client, _payload("store-error", run_id="anyRun"))
    assert response.status_code == 503
    assert response.get_json() == {"error": sp.SAVE_RUN_UNREADABLE_MESSAGE}
    assert not _project(tmp_path, "store-error").exists()


@pytest.mark.parametrize("folder_mode", ["point", "coverage"])
def test_a_reaped_run_whose_folder_alone_remains_is_refused(env, folder_mode):
    # Files alone cannot prove the run's mode, cadence or settings (R6-02): a
    # retained Coverage folder must not be saved into a Point project either.
    client, tmp_path = env
    _populate_user_wide_state_and_current(tmp_path)
    folder = _run_folder(tmp_path, "reaped", "R")
    if folder_mode == "coverage":
        (folder / "coverage_grid.csv").write_text("scope\nR\n", encoding="utf-8")

    response, _ = _save(client, _payload("reaped-project", run_id="reaped"))
    assert response.status_code == 404
    assert response.get_json()["code"] == "save_run_unavailable"
    assert not _project(tmp_path, "reaped-project").exists()


def test_a_configuration_only_save_copies_nothing_of_any_run(env):
    client, tmp_path = env
    _populate_user_wide_state_and_current(tmp_path)
    _run_folder(tmp_path, "runA", "A")
    _reserve("runA", "point", _run_state("A", EPOCH_A, 3.0, 41.0))

    response, _ = _save(client, _payload("config-only", run_id="runA", config_only=True))
    assert response.status_code == 200, response.get_json()

    project = _project(tmp_path, "config-only")
    assert sorted(path.name for path in project.iterdir()) == ["config.json"]
    config = _json(project / "config.json")
    assert "run_id" not in config and "config_only" not in config
    assert config["has_replay"] is False


def test_a_save_without_a_run_id_saves_the_configuration_only(env):
    # No run named: no fallback to the user-wide state, Current or BASE_DIR,
    # any of which may hold another run's data; the user is told why.
    client, tmp_path = env
    _populate_user_wide_state_and_current(tmp_path)

    response, progress = _save(client, _payload("no-run-id"))
    assert response.status_code == 200, response.get_json()

    project = _project(tmp_path, "no-run-id")
    assert sorted(path.name for path in project.iterdir()) == ["config.json"]
    assert _json(project / "config.json")["has_replay"] is False
    assert sp.SAVE_NO_RUN_MESSAGE in progress["messages"]


def test_a_stale_version_1_config_only_save_requires_a_reload_and_writes_nothing(env):
    client, tmp_path = env
    stale = _payload("stale-auto")
    stale["rf"] = {
        "rf_schema_version": 1,
        "data_rate_bps": 10_000_000,
        "modulation": "16QAM",
        "code_rate": 0.75,
    }

    response, _ = _save(client, stale)

    assert response.status_code == 422
    assert response.get_json()["error"] == sp._STALE_BROWSER_SAVE_ERROR
    assert not _project(tmp_path, "stale-auto").exists()


@pytest.mark.parametrize("run_id", [None, ""])
def test_an_empty_run_id_is_the_same_as_none(env, run_id):
    client, tmp_path = env
    _populate_user_wide_state_and_current(tmp_path)

    response, _ = _save(client, {**_payload("empty-run-id"), "run_id": run_id})
    assert response.status_code == 200, response.get_json()
    assert sorted(path.name for path in _project(tmp_path, "empty-run-id").iterdir()) == ["config.json"]


def test_a_poll_after_the_save_is_bound_does_not_reach_the_saved_copy(env, monkeypatch):
    # R5-02: the thread copies from the snapshot the route took under the lock,
    # so a poll appending to the run's CSV meanwhile cannot mix generations.
    client, tmp_path = env
    folder = _run_folder(tmp_path, "runA", "A")
    _reserve("runA", "point", _run_state("A", EPOCH_A, 3.0, 41.0))
    started = []
    real_worker = sp._do_save_project
    monkeypatch.setattr(
        sp, "_do_save_project", lambda data, user_id=None, **kwargs: started.append((data, user_id, kwargs))
    )

    assert client.post("/save_project", json=_payload("snapshot", run_id="runA")).status_code == 200
    deadline = time.time() + 5
    while not started and time.time() < deadline:
        time.sleep(0.01)
    data, user_id, kwargs = started[0]
    exports_dir = kwargs["run_binding"]["exports_dir"]
    assert exports_dir.is_dir() and not exports_dir.is_relative_to(folder)

    with (folder / "point_analysis.csv").open("a", encoding="utf-8") as stream:
        stream.write("2026-10-05T04:31:00Z,late,21,-99\n")
    export_manifest_path(folder / "point_analysis.csv").write_text('{"tag": "late"}', encoding="utf-8")

    real_worker(data, user_id, **kwargs)
    project = _project(tmp_path, "snapshot")
    assert (project / "point_analysis.csv").read_text(encoding="utf-8") == POINT_CSV.format(tag="A")
    assert _json(export_manifest_path(project / "point_analysis.csv")) == {"tag": "A"}
    assert not exports_dir.exists()


def test_a_run_bound_save_cleans_its_export_snapshot_when_config_derivation_fails(env, monkeypatch):
    client, tmp_path = env
    _run_folder(tmp_path, "runA", "A")
    _reserve("runA", "point", _run_state("A", EPOCH_A, 3.0, 41.0))
    captured = {}

    def fail_config_derivation(_data, binding, _save_tles):
        captured["exports_dir"] = binding["exports_dir"]
        raise RuntimeError("simulated run-bound config failure")

    monkeypatch.setattr(sp, "_run_bound_project_data", fail_config_derivation)

    with pytest.raises(RuntimeError, match="simulated run-bound config failure"):
        client.post("/save_project", json=_payload("failed-derived-project", run_id="runA"))

    assert captured["exports_dir"] is not None
    assert not captured["exports_dir"].exists()


_READERS = [
    "/rf_log?run_id={}",
    "/rf_log?run_id={}&download=manifest",
    "/access_report?run_id={}",
    "/time_series_plot?run_id={}",
]


@pytest.mark.parametrize("reader", _READERS + ["save"])
def test_every_consumer_reads_the_run_and_repairs_under_the_lock(env, monkeypatch, reader):
    # R5-02: the run record is read after point_live_session_lock is taken, and
    # the repair and the copy happen before it is released.
    client, tmp_path = env
    _run_folder(tmp_path, "liveA", "A")
    _store("liveA")
    lock = _base().point_live_session_lock
    held = {"read": [], "repair": [], "copy": []}
    real_retrieve = live_source_store.retrieve_run
    real_copy = sp.shutil.copy2

    def retrieve(run_id):
        held["read"].append(lock._is_owned())
        return real_retrieve(run_id)

    def repair(run_id, point, rf_params):
        held["repair"].append(lock._is_owned())
        return True

    def copy(src, dst, *args, **kwargs):
        if "astra-run-snapshot-" in str(dst):
            held["copy"].append(lock._is_owned())
        return real_copy(src, dst, *args, **kwargs)

    monkeypatch.setattr(live_source_store, "retrieve_run", retrieve)
    monkeypatch.setattr(sp, "_repair_point_run_csv", repair)
    monkeypatch.setattr(sp.shutil, "copy2", copy)
    if reader == "save":
        response, _ = _save(client, _payload("locked", run_id="liveA"))
    else:
        response = client.get(reader.format("liveA"))
    assert response.status_code == 200, response.get_data(as_text=True)[:500]
    response.close()
    assert held["read"] and all(held["read"])
    assert held["repair"] and all(held["repair"])
    assert held["copy"] and all(held["copy"])


def _track_snapshots(monkeypatch):
    made = []
    real = sp._snapshot_run_exports

    def tracking(*args, **kwargs):
        repaired, folder = real(*args, **kwargs)
        made.append(folder)
        return repaired, folder

    monkeypatch.setattr(sp, "_snapshot_run_exports", tracking)
    return made


def test_a_download_streams_the_snapshot_and_removes_it_when_closed(env, monkeypatch):
    client, tmp_path = env
    folder = _run_folder(tmp_path, "liveA", "A")
    _store("liveA")
    monkeypatch.setattr(sp, "_repair_point_run_csv", lambda run_id, point, rf_params: True)
    made = _track_snapshots(monkeypatch)

    response = client.get("/rf_log?run_id=liveA", buffered=False)
    assert response.status_code == 200
    with (folder / "point_analysis.csv").open("a", encoding="utf-8") as stream:
        stream.write("2026-10-05T04:31:00Z,late,21,-99\n")
    assert response.get_data(as_text=True).replace("\r\n", "\n") == POINT_CSV.format(tag="A")
    assert "attachment" in response.headers["Content-Disposition"]
    assert "point_analysis.csv" in response.headers["Content-Disposition"]
    response.close()
    assert made and not made[0].exists()


@pytest.mark.parametrize("reader", ["/access_report?run_id={}", "/time_series_plot?run_id={}"])
def test_a_report_removes_its_snapshot_after_the_request(env, monkeypatch, reader):
    client, tmp_path = env
    _run_folder(tmp_path, "liveA", "A")
    _store("liveA")
    monkeypatch.setattr(sp, "_repair_point_run_csv", lambda run_id, point, rf_params: True)
    made = _track_snapshots(monkeypatch)

    response = client.get(reader.format("liveA"))
    assert response.status_code == 200
    assert made and not made[0].exists()


def test_a_download_of_a_run_without_the_file_is_404_and_leaves_no_snapshot(env, monkeypatch):
    client, tmp_path = env
    (_current(tmp_path) / "runs" / "emptyRun").mkdir(parents=True)
    made = _track_snapshots(monkeypatch)

    response = client.get("/rf_log?run_id=emptyRun")
    assert response.status_code == 404
    assert made and not made[0].exists()


# A footprint run's exports have to be in its run folder, since a bound save
# (and the run-scoped download) never falls back to Current.


def test_a_non_live_footprint_run_writes_its_csv_into_its_run_folder(monkeypatch, tmp_path):
    from urllib.parse import parse_qs, urlparse

    from tests import test_geo_multibeam_ui as geo

    client = geo._client()
    written = []
    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
    monkeypatch.setattr(
        sp,
        "_radio_footprint_http",
        lambda satellites, rf_params, threshold_dbm, timestamp_iso, **kwargs: {
            "footprints": [],
            "clutter_counts": {"total": 0, "data_unavailable": 0},
        },
    )
    monkeypatch.setattr(
        sp, "_write_all_footprints_csv", lambda timesteps, output_dir=None, **kwargs: written.append(Path(output_dir))
    )

    response = client.get("/footprint", query_string=geo._footprint_route_params())
    assert response.status_code == 302
    run_id = parse_qs(urlparse(response.headers["Location"]).query)["run_id"][0]
    assert written == [tmp_path, tmp_path / "runs" / run_id]


def test_a_multibeam_footprint_csv_is_published_into_its_run_folder(monkeypatch, tmp_path):
    from urllib.parse import parse_qs, urlparse

    from engine_client import GridResult
    from tests import test_geo_multibeam_ui as geo

    client = geo._client()
    params = {
        "const_mode": "geo",
        "analysis_mode": "footprint",
        "geo_source": "manual",
        "geo_satellites_json": json.dumps(
            [{"id": "GEO-1", "name": "GEO-1", "lat": 0.0, "lon": 77.0, "alt_km": 35786.0}]
        ),
        "multibeam_enabled": "1",
        "multibeam_json": json.dumps([{"label": "B1", "target_lat": 12.0, "target_lon": 77.0}]),
        "freq_reuse_factor": "1",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "eirp": "70",
        "rx_gain": "0",
        "frequency": "12",
        "antenna_model": "gaussian",
        "beamwidth": "3",
        "prepare": "1",
    }
    monkeypatch.setattr(
        sp,
        "_radio_footprint_http",
        lambda *args, **kwargs: {
            "footprints": [
                {"sat_id": "GEO-1", "boundary": [[11.0, 76.0], [13.0, 76.0], [12.0, 78.0]], "has_footprint": True}
            ],
            "clutter_counts": {"total": 0, "data_unavailable": 0},
        },
    )
    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(
        sp,
        "_radio_multibeam_cinr_http",
        lambda **kwargs: GridResult([], {"min_lat": 11.0, "max_lat": 13.0, "min_lon": 76.0, "max_lon": 78.0}),
    )
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)

    def write_multibeam_footprint(*args, output_dir=None, **kwargs):
        (Path(output_dir) / "multibeam_footprint.csv").write_text("beam\nB1\n", encoding="utf-8")

    monkeypatch.setattr("csv_writers.write_multibeam_footprint_csv", write_multibeam_footprint)

    response = client.get("/footprint", query_string=params)
    assert response.status_code == 302
    run_id = parse_qs(urlparse(response.headers["Location"]).query)["run_id"][0]
    assert (tmp_path / "runs" / run_id / "multibeam_footprint.csv").read_text(encoding="utf-8") == "beam\nB1\n"


# An overwrite without a bound run deletes the old project's results: the
# overwrite dialog is told whether there are any, and the save says so.


def _saved_project_with_results(tmp_path: Path, name: str, *, results: bool) -> Path:
    project = _project(tmp_path, name)
    project.mkdir(parents=True, exist_ok=True)
    (project / "config.json").write_text(json.dumps({"analysis": {"mode": "point"}}), encoding="utf-8")
    if results:
        (project / "point_analysis.csv").write_text(POINT_CSV.format(tag="old"), encoding="utf-8")
        (project / "replay.json").write_text("{}", encoding="utf-8")
    return project


@pytest.mark.parametrize("results", [True, False])
def test_the_overwrite_prompt_says_whether_the_project_has_saved_results(env, results):
    client, tmp_path = env
    _saved_project_with_results(tmp_path, "existing", results=results)
    response = client.post("/save_project", json=_payload("existing"))
    assert response.status_code == 409
    assert response.get_json()["existing"]["has_results"] is results


@pytest.mark.parametrize("body_extra", [{}, {"run_id": "runA", "config_only": True}], ids=["no_run", "config_only"])
def test_an_overwrite_without_run_results_warns_that_the_old_results_were_removed(env, body_extra):
    client, tmp_path = env
    _run_folder(tmp_path, "runA", "A")
    _reserve("runA", "point", _run_state("A", EPOCH_A, 3.0, 41.0))
    project = _saved_project_with_results(tmp_path, "existing", results=True)

    response, progress = _save(client, _payload("existing", overwrite=True, **body_extra))
    assert response.status_code == 200, response.get_json()
    assert sorted(path.name for path in project.iterdir()) == ["config.json"]
    assert sp.SAVE_OVERWRITE_RESULTS_REMOVED_WARNING in progress["messages"]


def test_an_overwrite_with_the_runs_results_or_of_a_project_without_results_does_not_warn(env):
    client, tmp_path = env
    _run_folder(tmp_path, "runA", "A")
    _reserve("runA", "point", _run_state("A", EPOCH_A, 3.0, 41.0))
    project = _saved_project_with_results(tmp_path, "existing", results=True)
    response, progress = _save(client, _payload("existing", run_id="runA", overwrite=True))
    assert response.status_code == 200, response.get_json()
    assert (project / "point_analysis.csv").read_text(encoding="utf-8") == POINT_CSV.format(tag="A")
    assert sp.SAVE_OVERWRITE_RESULTS_REMOVED_WARNING not in progress["messages"]

    _saved_project_with_results(tmp_path, "empty", results=False)
    response, progress = _save(client, _payload("empty", overwrite=True))
    assert response.status_code == 200, response.get_json()
    assert sp.SAVE_OVERWRITE_RESULTS_REMOVED_WARNING not in progress["messages"]


def test_the_frontend_pairs_a_run_with_its_start_settings_and_warns_on_overwrite():
    # tests/js/test_project_save_run_settings.js drives project-manager.js's
    # save flow in node: run tokens, the changed-settings choice, and both
    # overwrite warnings.
    import shutil
    import subprocess

    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    root = Path(__file__).resolve().parents[1]
    script = root / "tests" / "js" / "test_project_save_run_settings.js"
    result = subprocess.run(["node", str(script)], cwd=root, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


# R6-01: the saved configuration and TLEs are the run's own, not the form's or
# the browser's last-fetched TLEs, which another viewer or a reload can change.

TLES_A = [{"satname": "SAT-A", "line1": "1 A", "line2": "2 A"}]
TLES_B = [{"satname": "SAT-B", "line1": "1 B", "line2": "2 B"}]


def _live_run_settings(eirp: float) -> dict:
    return _settings(
        rf={**RF, "eirp_dbw": eirp},
        constellation={
            "mode": "live",
            "live": {
                "source": "tle_list",
                "max_sats": 10,
                # What the page held when the run started: input metadata is
                # kept, its TLEs are replaced by the run's own.
                "saved_tles": {"satellites": TLES_B, "input_text": "input of A", "input_key": "key-A"},
            },
        },
        analysis={"mode": "point", "point": {"lat": 12.5, "lon": 77.5}},
    )


def _late_tle_form(eirp: float) -> dict:
    """The form at save time: edited since the run, with run B's TLEs."""
    return {
        "constellation": {"mode": "live", "live": {"source": "category", "saved_tles": {"satellites": TLES_B}}},
        "analysis": {"mode": "point", "point": {"lat": -1.0, "lon": -1.0}},
        "rf": {**RF, "eirp_dbw": eirp},
    }


def test_a_run_bound_save_writes_the_runs_own_settings_and_tles(env):
    client, tmp_path = env
    _run_folder(tmp_path, "runA", "A")
    state = _run_state("A", EPOCH_A, 3.0, 41.0)
    state.session_tles = {"provider": "user_tle", "source": "tle_list", "satellites": TLES_A}
    _reserve("runA", "point", state, settings=_live_run_settings(41.0))

    response, _ = _save(client, _payload("bound", run_id="runA", save_tles=True, **_late_tle_form(99.0)))
    assert response.status_code == 200, response.get_json()

    config = _json(_project(tmp_path, "bound") / "config.json")
    assert config["rf"]["eirp_dbw"] == 41.0
    assert config["analysis"]["point"] == {"lat": 12.5, "lon": 77.5}
    live = config["constellation"]["live"]
    assert live["source"] == "tle_list" and live["max_sats"] == 10
    saved = live["saved_tles"]
    assert saved["satellites"] == TLES_A
    assert saved["provider"] == "user_tle" and saved["source"] == "tle_list"
    assert saved["input_text"] == "input of A" and saved["input_key"] == "key-A"
    assert saved["scenario_epoch"] == "2026-10-05T04:30:00Z"
    assert "save_tles" not in config
    # replay.json's analysis context is the run's too.
    assert _json(_project(tmp_path, "bound") / "replay.json")["analysis_context"]["point"] == {"lat": 12.5, "lon": 77.5}


def test_a_run_bound_save_without_the_tles_option_saves_no_tles(env):
    client, tmp_path = env
    _run_folder(tmp_path, "runA", "A")
    state = _run_state("A", EPOCH_A, 3.0, 41.0)
    state.session_tles = {"satellites": TLES_A}
    _reserve("runA", "point", state, settings=_live_run_settings(41.0))

    response, _ = _save(client, _payload("no-tles", run_id="runA", save_tles=False, **_late_tle_form(99.0)))
    assert response.status_code == 200, response.get_json()
    assert "saved_tles" not in _json(_project(tmp_path, "no-tles") / "config.json")["constellation"]["live"]


def test_a_run_bound_save_whose_run_has_no_tles_saves_none_and_warns(env):
    client, tmp_path = env
    _run_folder(tmp_path, "runA", "A")
    _reserve("runA", "point", _run_state("A", EPOCH_A, 3.0, 41.0), settings=_live_run_settings(41.0))

    response, progress = _save(client, _payload("tles-gone", run_id="runA", save_tles=True, **_late_tle_form(99.0)))
    assert response.status_code == 200, response.get_json()
    assert "saved_tles" not in _json(_project(tmp_path, "tles-gone") / "config.json")["constellation"]["live"]
    assert sp.SAVE_RUN_TLES_UNAVAILABLE_WARNING in progress["messages"]


def test_a_persisted_run_saves_the_settings_in_its_record_after_a_restart(env):
    client, tmp_path = env
    _run_folder(tmp_path, "liveA", "A")
    _store("liveA")
    sp._RUN_SETTINGS_BY_TOKEN.clear()  # a restart: nothing in memory
    sp._RUN_TOKEN_BY_RUN.clear()

    response, _ = _save(client, _payload("restarted", run_id="liveA", rf={**RF, "eirp_dbw": 99.0}))
    assert response.status_code == 200, response.get_json()
    saved_rf = _json(_project(tmp_path, "restarted") / "config.json")["rf"]
    assert "eirp_dbw" not in saved_rf  # the record's settings, not the form's 99.0
    assert saved_rf["rf_schema_version"] == 2
    assert saved_rf["clutter_mode"] == RF["clutter_mode"]
    assert saved_rf["clutter_percentile"] == RF["clutter_percentile"]


def test_the_page_records_a_runs_settings_by_its_token(env):
    client, tmp_path = env
    _run_folder(tmp_path, "runT", "T")
    response = client.post("/remember_run_settings", json={"run_token": "tok-1", "settings": _live_run_settings(47.0)})
    assert response.status_code == 200
    # Reserving the run from the viewer URL that carries the token links them.
    with sp.APP.test_request_context("/view_loading?run_token=tok-1"):
        sp._link_run_token(USER, "runT", sp.request.args.get("run_token"))
    base = _base()
    execution = RunExecution(
        run_id="runT", user_id=USER, analysis_mode="point", state=_run_state("T", EPOCH_A, 3.0, 47.0)
    )
    execution.run_inputs = _inputs("runT")  # no EIRP sent: the recorded settings supply it
    with base.run_registry_lock:
        base.run_registry["runT"] = execution

    response, _ = _save(client, _payload("by-token", run_id="runT", rf={**RF, "eirp_dbw": 1.0}))
    assert response.status_code == 200, response.get_json()
    assert _json(_project(tmp_path, "by-token") / "config.json")["rf"]["eirp_dbw"] == 47.0
    # Another user's identical token names nothing of theirs.
    assert sp._run_settings_for(OTHER, "runT") is None


@pytest.mark.parametrize(
    "body", [{}, {"run_token": "bad token", "settings": {}}, {"run_token": "t", "settings": []}, {"settings": {}}]
)
def test_recording_run_settings_needs_a_token_and_an_object(env, body):
    client, _ = env
    assert client.post("/remember_run_settings", json=body).status_code == 400


def test_one_users_runs_do_not_evict_another_users_run_settings(env):
    sp._record_run_settings_for_run(USER, "mine", _settings())
    for index in range(sp._RUN_TOKENS_KEPT_PER_USER + 5):
        sp._record_run_settings_for_run(OTHER, f"theirs{index}", _settings())
    assert sp._run_settings_for(USER, "mine") == _settings()
    assert sp._run_settings_for(OTHER, "theirs0") is None  # their own oldest went


# R6-01: every run-dependent field of a run-bound save is the value the run was
# started with, as the server recorded it from the loading route's request
# (run_inputs.json), whatever the page sends or recorded.


def _live_point_params(**extra) -> dict:
    """What form-manager.js sends to /view for a live Point run (strings, as a query)."""
    params = {
        "const_mode": "live",
        "analysis_mode": "point",
        "live_constellation": "7",
        "tle_source": "celestrak",
        "max_sats": "25",
        "polling_interval_s": "10",
        "live_source": "tle_list",
        "eirp": "41.5",
        "rx_gain": "2",
        "frequency_ghz": "11.7",
        "antenna_model": "parabolic",
        "pointing_mode": "nadir",
        "beamwidth_deg": "",
        "max_gain_dbi": "35.5",
        "num_elements_x": "8",
        "system_noise_temp_k": "290",
        "bandwidth_hz": "36000000",
        "modulation": "QPSK",
        "code_rate": "1.0",
        "compute_pfd": "true",
        "pfd_limit_band": "none",
        "pfd_ref_bw_hz": "4000",
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": "50",
        "atmospheric_mode": "enable",
        "availability_percent": "99.5",
        "lat": "28.6",
        "lon": "77.2",
        "min_el_deg": "10",
        "live_recording_duration_h": "0.5",
    }
    params.update(extra)
    return params


def _edited_form() -> dict:
    """The page at save time: everything edited since the run started."""
    return {
        "constellation": {
            "mode": "live",
            "live": {"source": "category", "constellation": 1, "max_sats": 999, "polling_interval_s": 1},
            "synthetic": {"num_planes": 4, "note": "form-only"},
        },
        "analysis": {"mode": "point", "point": {"lat": -1.0, "lon": -1.0, "min_el": 0, "recording_duration_h": 9}},
        "rf": {
            **RF,
            "eirp_dbw": 99.0,
            "tx_power_dbw": 1.0,
            "frequency_ghz": 30.0,
            "max_gain_dbi": 10.0,
            "data_rate_bps": 5e6,
            "pfd_l0_dbw_m2": -150.0,
            "pfd_limit_band": "ka",
            "atmospheric_mode": "disable",
            "code_rate": 0.25,
        },
        "clutter": {"mode": "disabled", "percentile": None},
        "ui": {"theme": "dark"},
    }


def test_a_run_bound_save_writes_every_run_input_the_server_recorded(env):
    client, tmp_path = env
    _run_folder(tmp_path, "runA", "A")
    inputs = _inputs("runA", **_live_point_params())
    # The page's copy of the form never reached the server (or was edited): it
    # has no say in any run-dependent field.
    _reserve("runA", "point", _run_state("A", EPOCH_A, 3.0, 41.5), settings=_edited_form(), inputs=inputs)

    response, _ = _save(client, _payload("all-inputs", run_id="runA", **_edited_form()))
    assert response.status_code == 200, response.get_json()
    config = _json(_project(tmp_path, "all-inputs") / "config.json")

    live = config["constellation"]["live"]
    assert (live["source"], live["constellation"], live["tle_source"]) == ("tle_list", 7, "celestrak")
    assert (live["max_sats"], live["polling_interval_s"]) == (25, 10.0)
    rf = config["rf"]
    assert (rf["eirp_dbw"], rf["rx_gain_dbi"], rf["frequency_ghz"], rf["max_gain_dbi"]) == (41.5, 2.0, 11.7, 35.5)
    assert rf["tx_power_dbw"] == pytest.approx(6.0)  # what reproduces the run's EIRP on load
    assert rf["num_elements_x"] == 8 and rf["bandwidth_mhz"] == 36.0 and rf["modulation"] == "QPSK"
    assert rf["code_rate"] == 1.0  # the saved run record, not the later edited form
    assert rf["compute_pfd"] is True and rf["pfd_ref_bw_hz"] == 4000.0
    # Sent only when set: the run had none, whatever the form holds now.
    assert "data_rate_bps" not in rf and rf["pfd_l0_dbw_m2"] is None and rf["pfd_limit_band"] is None
    assert (rf["clutter_mode"], rf["clutter_percentile"]) == ("worldcover_p2108_p833", 50.0)
    assert config["clutter"] == {"mode": "worldcover_p2108_p833", "percentile": 50.0}
    assert rf["atmospheric_mode"] == "enable" and rf["availability_percent"] == 99.5
    assert config["analysis"]["point"] == {"lat": 28.6, "lon": 77.2, "min_el": 10.0, "recording_duration_h": 0.5}
    # Fields no run reads keep the page's values.
    assert config["constellation"]["synthetic"] == {"num_planes": 4, "note": "form-only"}
    assert config["ui"] == {"theme": "dark"}
    assert _json(_project(tmp_path, "all-inputs") / "replay.json")["analysis_context"]["point"]["lat"] == 28.6


def test_without_the_pages_copy_the_form_sent_now_supplies_only_the_other_fields(env):
    # The /remember_run_settings POST never arrived (closed tab, network): the
    # run's inputs still decide every run-dependent field.
    client, tmp_path = env
    _run_folder(tmp_path, "runA", "A")
    execution = _reserve(
        "runA", "point", _run_state("A", EPOCH_A, 3.0, 41.5), inputs=_inputs("runA", **_live_point_params())
    )
    sp._RUN_SETTINGS_BY_TOKEN.clear()
    sp._RUN_TOKEN_BY_RUN.clear()
    assert execution.run_inputs is not None

    response, _ = _save(client, _payload("no-copy", run_id="runA", **_edited_form()))
    assert response.status_code == 200, response.get_json()
    config = _json(_project(tmp_path, "no-copy") / "config.json")
    assert config["rf"]["eirp_dbw"] == 41.5 and config["analysis"]["point"]["lat"] == 28.6
    assert config["ui"] == {"theme": "dark"}


def test_a_run_whose_inputs_are_not_recorded_is_refused(env):
    client, tmp_path = env
    _run_folder(tmp_path, "runA", "A")
    execution = _reserve("runA", "point", _run_state("A", EPOCH_A, 3.0, 41.0))
    execution.run_inputs = None

    response, _ = _save(client, _payload("unknown-inputs", run_id="runA"))
    assert response.status_code == 404
    assert response.get_json() == {"error": sp.SAVE_RUN_INPUTS_UNAVAILABLE_MESSAGE, "code": "save_run_unavailable"}
    assert not _project(tmp_path, "unknown-inputs").exists()


@pytest.mark.parametrize("field, value", [("run_id", "runB"), ("user_id", OTHER), ("schema", "other")])
def test_a_run_inputs_file_of_another_run_or_user_is_not_the_runs(env, field, value):
    client, tmp_path = env
    _run_folder(tmp_path, "runA", "A")
    execution = _reserve("runA", "point", _run_state("A", EPOCH_A, 3.0, 41.0))
    execution.run_inputs = None
    record = _inputs("runA", eirp="1")
    record[field] = value
    folder = _current(tmp_path) / "runs" / "runA"
    (folder / sp.RUN_INPUTS_FILENAME).write_text(json.dumps(record), encoding="utf-8")

    response, _ = _save(client, _payload("foreign-inputs", run_id="runA"))
    assert response.status_code == 404
    assert response.get_json()["code"] == "save_run_unavailable"


def test_inputs_of_another_analysis_mode_are_refused(env):
    client, tmp_path = env
    _run_folder(tmp_path, "runA", "A")
    _reserve("runA", "point", _run_state("A", EPOCH_A, 3.0, 41.0), inputs=_inputs("runA", "coverage"))

    response, _ = _save(client, _payload("wrong-inputs", run_id="runA"))
    assert response.status_code == 409
    assert response.get_json()["code"] == "save_run_mismatch"
    assert not _project(tmp_path, "wrong-inputs").exists()


def test_a_pages_copy_of_another_analysis_mode_is_not_used(env):
    client, tmp_path = env
    _run_folder(tmp_path, "runA", "A")
    _reserve("runA", "point", _run_state("A", EPOCH_A, 3.0, 41.0), settings=_settings("coverage", ui={"from": "copy"}))

    response, _ = _save(client, _payload("other-copy", run_id="runA", ui={"from": "form"}))
    assert response.status_code == 200, response.get_json()
    assert _json(_project(tmp_path, "other-copy") / "config.json")["ui"] == {"from": "form"}


def test_a_persisted_run_saves_its_recorded_inputs_after_a_restart(env):
    client, tmp_path = env
    _run_folder(tmp_path, "liveA", "A")
    _store("liveA", inputs=_inputs("liveA", **_live_point_params()))
    # A restart: nothing of the run in memory, its page's copy gone with it.
    sp._RUN_SETTINGS_BY_TOKEN.clear()
    sp._RUN_TOKEN_BY_RUN.clear()
    with _base().run_registry_lock:
        _base().run_registry.clear()

    response, _ = _save(client, _payload("restarted-inputs", run_id="liveA", **_edited_form()))
    assert response.status_code == 200, response.get_json()
    config = _json(_project(tmp_path, "restarted-inputs") / "config.json")
    assert config["rf"]["eirp_dbw"] == 41.5
    assert config["constellation"]["live"]["max_sats"] == 25
    assert config["analysis"]["point"]["lat"] == 28.6


def test_a_non_live_run_keeps_the_forms_live_block_untouched(env):
    # The live block of a Synthetic project is no run's input: it is the form's,
    # saved TLEs included.
    client, tmp_path = env
    _run_folder(tmp_path, "synA", "A")
    params = {
        "const_mode": "synthetic",
        "num_planes": "6",
        "sats_per_plane": "11",
        "altitude_km": "550",
        "inclination_deg": "53",
        "raan_spacing": "60",
        "phase_offset": "1",
        "constellation_pattern": "walker_delta",
        "duration_h": "2",
        "step_s": "30",
        "epoch": "2026-10-05T04:30:00Z",
        "lat": "1",
        "lon": "2",
    }
    _reserve("synA", "point", _run_state("A", EPOCH_A, 3.0, 41.0), settings={}, inputs=_inputs("synA", **params))
    form = _payload(
        "synthetic",
        run_id="synA",
        save_tles=True,
        constellation={"mode": "synthetic", "live": {"source": "tle_list", "saved_tles": {"satellites": TLES_B}}},
    )

    response, _ = _save(client, form)
    assert response.status_code == 200, response.get_json()
    constellation = _json(_project(tmp_path, "synthetic") / "config.json")["constellation"]
    assert constellation["live"]["saved_tles"] == {"satellites": TLES_B}
    assert constellation["synthetic"] == {
        "num_planes": 6,
        "sats_per_plane": 11,
        "altitude_km": 550.0,
        "inclination_deg": 53.0,
        "raan_spacing": 60.0,
        "phase_offset": 1.0,
        "pattern": "walker_delta",
        "duration_h": 2.0,
        "step_s": 30.0,
        "epoch": "2026-10-05T04:30:00Z",
    }


def test_geo_footprint_and_coverage_map_their_duration_and_keep_the_users_clutter():
    base = {"rf": {"clutter_mode": "worldcover_p2108_p833", "clutter_percentile": 50, "atmospheric_mode": "enable"}}
    geo = {
        "const_mode": "geo",
        "geo_source": "preset",
        "geo_preset": "intelsat",
        "multibeam_enabled": "1",
        "multibeam_json": '[{"lat": 1, "lon": 2}]',
        "freq_reuse_factor": "4",
        "duration_h": "6",
        "step_s": "60",
    }
    footprint = sp._config_from_run_inputs(
        base,
        _inputs(
            "f",
            "footprint",
            **geo,
            **{
                "clutter_mode": "disabled",
                "clutter_percentile": "",
                "atmospheric_mode": "disable",
                "rx_power_threshold_dbm": "-110",
                "rx_power_threshold_explicit": "1",
                "footprint_duration_h": "3",
                "footprint_step_s": "20",
            },
        ),
    )
    assert (
        footprint["constellation"]["geo"]["duration_h"] == 6.0 and footprint["constellation"]["geo"]["step_s"] == 60.0
    )
    assert footprint["constellation"]["geo"]["beams"] == [{"lat": 1, "lon": 2}]
    assert footprint["constellation"]["geo"]["multibeam_enabled"] is True
    # Footprint's forced-off clutter and atmosphere are not the user's settings.
    assert footprint["rf"] == base["rf"] and "clutter" not in footprint
    assert footprint["analysis"]["footprint"] == {
        "rx_power_threshold_dbm": -110.0,
        "rx_power_threshold_user_set": True,
        "duration_h": 3.0,
        "step_s": 20.0,
    }

    coverage = sp._config_from_run_inputs(
        {},
        _inputs(
            "c",
            "coverage",
            **geo,
            **{
                "cov_lat": "10",
                "cov_lon": "20",
                "cov_side": "500",
                "grid_granularity": "25",
                "time_mult": "60",
                "refresh_sec": "2",
                "area_of_interest_mode": "country_preset",
                "preset_type": "country",
                "country": "India",
            },
        ),
    )
    # The Coverage form sends its own duration/step in GEO's place.
    assert "duration_h" not in coverage["constellation"]["geo"]
    cov = coverage["analysis"]["coverage"]
    assert (cov["duration_h"], cov["step_s"], cov["beams"], cov["freq_reuse_factor"]) == (
        6.0,
        60.0,
        [{"lat": 1, "lon": 2}],
        4,
    )
    assert (cov["lat"], cov["lon"], cov["side_length_km"], cov["granularity_km"]) == (10.0, 20.0, 500.0, 25.0)
    assert (cov["preset_type"], cov["country_preset"]) == ("country", "India")
    assert "area_of_interest_mode" not in cov  # the form's other area modes travel as country_preset


def test_a_run_input_mapping_covers_earth_fixed_and_custom_antennas():
    record = _inputs(
        "ef",
        "point",
        eirp="50",
        max_gain_dbi="40",
        antenna_model="custom",
        pointing_mode="earth_fixed",
        assignment_rule="nearest",
        max_steer_deg="45",
        targets_json='[{"lat": 1, "lon": 2}]',
    )
    record["custom_antenna"] = {"pattern": [1, 2, 3]}
    config = sp._config_from_run_inputs({}, record)
    rf = config["rf"]
    assert rf["custom_antenna"] == {"pattern": [1, 2, 3]} and rf["targets"] == [{"lat": 1, "lon": 2}]
    assert (rf["assignment_rule"], rf["max_steer_deg"]) == ("nearest", 45.0)
    # Issue #131: Earth-fixed has no RF minimum elevation of its own.
    assert "min_elevation_deg" not in rf and "min_elevation_user_set" not in rf
    digital = sp._config_from_run_inputs({}, _inputs("d", modulation="8PSK", data_rate_bps="2e6", code_rate="0.75"))
    assert "data_rate_bps" not in digital["rf"]
    assert (digital["rf"]["modulation"], digital["rf"]["code_rate"]) == ("8PSK", 0.75)
    assert rf["tx_power_dbw"] == 10.0
    # A nadir run sends none of the Earth-fixed fields: the form's stay.
    nadir = sp._config_from_run_inputs(
        {"rf": {"assignment_rule": "x"}}, _inputs("n", pointing_mode="nadir", assignment_rule="y")
    )
    assert nadir["rf"]["assignment_rule"] == "x"


@pytest.mark.parametrize("mode", ["point", "coverage"])
def test_an_earth_fixed_run_saves_only_the_analysis_min_elevation(mode):
    # Issue #131: one minimum elevation per run, the Analysis tab's. A request
    # that still carries the old RF min_elevation_deg (an older page or an API
    # caller) does not put an RF copy in the saved project.
    record = _inputs("ef", mode, pointing_mode="earth_fixed", min_elevation_deg="25", min_el_deg="15")
    config = sp._config_from_run_inputs({"rf": {}}, record)
    assert "min_elevation_deg" not in config["rf"]
    assert "min_elevation_user_set" not in config["rf"]
    if mode == "point":
        assert config["analysis"]["point"]["min_el"] == 15.0


def test_a_save_of_an_earth_fixed_run_keeps_the_runs_analysis_min_elevation(env):
    client, tmp_path = env
    _run_folder(tmp_path, "runA", "A")
    inputs = _inputs("runA", **_live_point_params(pointing_mode="earth_fixed", min_el_deg="20"))
    _reserve("runA", "point", _run_state("A", EPOCH_A, 3.0, 41.5), inputs=inputs)
    sp._RUN_SETTINGS_BY_TOKEN.clear()
    sp._RUN_TOKEN_BY_RUN.clear()
    form = _edited_form()
    form["rf"] = {**form["rf"], "pointing_mode": "earth_fixed"}

    response, _ = _save(client, _payload("ef-min-el", run_id="runA", **form))
    assert response.status_code == 200, response.get_json()
    config = _json(_project(tmp_path, "ef-min-el") / "config.json")
    assert config["analysis"]["point"]["min_el"] == 20.0
    assert "min_elevation_deg" not in config["rf"]
    assert "min_elevation_user_set" not in config["rf"]


def _login(client):
    with client.session_transaction() as sess:
        sess["user"] = {"sub": USER}


def test_the_loading_route_records_the_runs_inputs_beside_its_outputs(env, monkeypatch):
    client, tmp_path = env
    monkeypatch.setattr(sp, "_get_custom_antenna_viewer_payload", lambda handle: {"handle": handle} if handle else None)
    query = {
        **_live_point_params(),
        "antenna_model": "custom",
        "custom_pattern_id": "h1",
        "run_token": "tok",
        "custom_antenna": "x",
    }
    response = client.get("/view_loading", query_string=query)
    assert response.status_code == 200

    base = _base()
    with base.run_registry_lock:
        (execution,) = [e for e in base.run_registry.values() if e.analysis_mode == "point"]
    record = _json(_current(tmp_path) / "runs" / execution.run_id / sp.RUN_INPUTS_FILENAME)
    assert record["run_id"] == execution.run_id and record["user_id"] == USER and record["analysis_mode"] == "point"
    assert record["params"]["eirp"] == "41.5" and record["params"]["lat"] == "28.6"
    assert "run_token" not in record["params"] and "custom_antenna" not in record["params"]
    assert record["custom_antenna"] == {"handle": "h1"}
    assert execution.run_inputs == record


POLYGON_ID = "0b6f8a2e-4c1d-4f7a-9e2b-1a2b3c4d5e6f"


def _polygon_geojson(x: float) -> dict:
    ring = [[x, 0.0], [x + 1, 0.0], [x + 1, 1.0], [x, 0.0]]
    return {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]}, "properties": {}}


def test_a_polygon_coverage_run_saves_the_polygons_it_ran_with(env):
    client, tmp_path = env
    current = _current(tmp_path)
    (current / "Area.geojson").write_text(json.dumps(_polygon_geojson(10.0)), encoding="utf-8")
    entry = {"id": POLYGON_ID, "name": "Area", "source": "drawn", "geojson_file": "Area.geojson", "granularity_km": 5}
    state = _run_state("C", EPOCH_A, 3.0, 41.0)
    state.coverage_polygons = [dict(entry)]
    execution = _reserve("covP", "coverage", state)
    folder = _run_folder(tmp_path, "covP", "P")
    (folder / "coverage_grid.csv").write_text("scope\nP\n", encoding="utf-8")
    params = {"analysis_mode": "coverage", "area_of_interest_mode": "polygon", "const_mode": "synthetic"}
    with sp.APP.test_request_context("/globe_loading"):
        sp.session["user"] = {"sub": USER}
        sp._record_run_inputs(execution, params, state)
    # Ran at a coarser step than asked.
    state.coverage_polygons[0]["effective_granularity_km"] = 8
    # After the run: the polygon is redrawn and renamed in the form, and gone
    # from the user's list.
    (current / "Area.geojson").write_text(json.dumps(_polygon_geojson(50.0)), encoding="utf-8")
    _base().coverage_polygons = []
    form_polygons = [{"id": POLYGON_ID, "name": "Renamed", "geojson_file": "Area.geojson"}]

    body = _payload(
        "polygons",
        "coverage",
        run_id="covP",
        analysis={
            "mode": "coverage",
            "coverage": {"area_of_interest_mode": "polygon", "polygons": form_polygons},
        },
    )
    response, progress = _save(client, body)
    assert response.status_code == 200, response.get_json()
    project = _project(tmp_path, "polygons")
    (saved,) = _json(project / "config.json")["analysis"]["coverage"]["polygons"]
    assert (saved["name"], saved["effective_granularity_km"], saved["geojson_file"]) == (
        "Area",
        8,
        f"{POLYGON_ID}.geojson",
    )
    assert _json(project / f"{POLYGON_ID}.geojson") == _polygon_geojson(10.0)
    assert not any("may not reflect" in message for message in progress["messages"])


def _guarded_args(url: str) -> dict:
    """The query a run's compute route sees once its guard has bound the run."""
    seen = {}

    @sp._run_compute_guard("point")
    def handler():
        seen.update(sp.request.args.to_dict())
        return "ok"

    with sp.APP.test_request_context(url):
        sp.session["user"] = {"sub": USER}
        handler()
    return seen


@pytest.mark.parametrize("control", ["prepare=1", "ready=1"])
def test_a_runs_prepare_and_ready_requests_compute_from_its_recorded_inputs(env, control):
    # A query changed after the run started (by hand or otherwise) must not
    # compute a run its recorded inputs, and so its saved project, do not describe.
    _reserve("runP", "point", _run_state("P", EPOCH_A, 3.0, 41.0), inputs=_inputs("runP", eirp="41", lat="28.6"))

    seen = _guarded_args(f"/view?run_id=runP&{control}&eirp=99&lat=0&max_sats=1")
    key, value = control.split("=")
    assert seen == {"analysis_mode": "point", "eirp": "41", "lat": "28.6", "run_id": "runP", key: value}


def test_other_requests_and_runs_without_recorded_inputs_keep_their_query(env):
    _reserve("runQ", "point", _run_state("Q", EPOCH_A, 3.0, 41.0), inputs=_inputs("runQ", eirp="41"))
    # A poll of the run is not its compute request.
    assert _guarded_args("/view?run_id=runQ&eirp=99")["eirp"] == "99"

    execution = _reserve("runR", "point", _run_state("R", EPOCH_A, 3.0, 41.0))
    execution.run_inputs = None
    assert _guarded_args("/view?run_id=runR&prepare=1&eirp=99")["eirp"] == "99"


# --- Review R7-U1: a config-only save carrying a run_id is still validated ---


def test_a_stale_version_1_config_only_save_with_a_run_id_requires_a_reload_and_writes_nothing(env):
    client, tmp_path = env
    stale = _payload("stale-config-only", run_id="runA", config_only=True)
    stale["rf"] = {"rf_schema_version": 1, "data_rate_bps": 10_000_000, "modulation": "16QAM", "code_rate": 0.75}

    response, _ = _save(client, stale)

    assert response.status_code == 422
    assert response.get_json()["error"] == sp._STALE_BROWSER_SAVE_ERROR
    assert not _project(tmp_path, "stale-config-only").exists()


def test_an_invalid_clutter_config_only_save_with_a_run_id_is_rejected_and_writes_nothing(env):
    client, tmp_path = env
    body = _payload("bogus-config-only", run_id="runA", config_only=True)
    body["rf"] = {**body["rf"], "clutter_mode": "bogus"}

    response, _ = _save(client, body)

    assert response.status_code == 422
    assert not _project(tmp_path, "bogus-config-only").exists()


@pytest.mark.parametrize(
    "value, expected",
    [("true", True), ("on", True), ("yes", True), ("1", True), ("false", False), ("0", False)],
)
def test_run_input_digital_link_follows_the_shared_boolean_parser(value, expected):
    # The run itself parses digital_link with parse_bool_value; the run-bound
    # save must record the same link state (review R7 UI P3 / R8 refinement).
    mapper = dict((name, convert) for name, _path, convert in sp._RUN_INPUT_LINK_FIELDS)["digital_link"]
    assert mapper(value) is expected


@pytest.mark.parametrize("value", [None, "", "  "])
def test_an_empty_run_input_digital_link_keeps_the_form_value(value):
    mapper = dict((name, convert) for name, _path, convert in sp._RUN_INPUT_LINK_FIELDS)["digital_link"]
    assert mapper(value) is None


# --- Review R12: integer overflow and Boolean keys in a loaded RF block ---


_BIG = "1" + "0" * 400


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        (_BIG, _BIG),
        ("-" + _BIG, "-" + _BIG),
        ("1e309", "Infinity"),
        ("-1e309", "-Infinity"),
        # Review R12 (nested): containers keep their type; unsafe leaves become text.
        ("[1e309]", ["Infinity"]),
        ("[-" + _BIG + "]", ["-" + _BIG]),
        ('{"bad": 1e309}', {"bad": "Infinity"}),
        ('{"bad": [' + _BIG + ']}', {"bad": [_BIG]}),
    ],
)
def test_a_browser_unsafe_alpha_and_overhead_stay_invalid_through_load_save_and_reload(env, token, expected):
    """A value the browser cannot read back must not be repaired to the default.

    The browser decodes an overflowing number to Infinity, and JSON.stringify
    turns that into null, which the parser reads as absent.  Load therefore sends
    every such number, at any depth, as text, keeping the outer JSON type.
    """
    import io

    from astra_shared.rf_schema import RfKeyError

    client, _tmp_path = env
    fixture = Path(__file__).parent / "baselines" / "automatic_mcs_v1" / "01_point_fixed_v1.json"
    body = json.loads(fixture.read_text(encoding="utf-8"))
    body["name"] = "int-overflow"
    body["rf"] = {**RF, "digital_link": True, "mcs_selection": "auto",
                  "shannon_attenuation_factor": "__ALPHA__", "overhead_percent": "__OH__"}
    text = json.dumps(body).replace('"__ALPHA__"', token).replace('"__OH__"', token)

    imported = client.post(
        "/import_project?overwrite=1",
        data={"config_file": (io.BytesIO(text.encode("utf-8")), "int-overflow.json")},
        content_type="multipart/form-data",
    )
    assert imported.status_code == 200, imported.get_json()

    def load_rf():
        loaded = client.get("/load_project/int-overflow")
        assert loaded.status_code == 200
        return json.loads(loaded.get_data(as_text=True), parse_constant=lambda token: pytest.fail(token))["rf"]

    rf = load_rf()
    assert rf["shannon_attenuation_factor"] == expected
    assert rf["overhead_percent"] == expected

    # The browser retains the text and saves it back unchanged (project-manager.js).
    saved = {**body, "rf": rf, "config_only": True, "overwrite": True}
    response, _ = _save(client, saved)
    assert response.status_code == 200, response.get_json()

    rf = load_rf()
    assert rf["shannon_attenuation_factor"] == expected
    assert rf["overhead_percent"] == expected
    with pytest.raises(RfKeyError) as error:
        sp.parse_rf_params(rf)
    assert error.value.key in ("shannon_attenuation_factor", "overhead_percent")
    # Hidden (Fixed mode, link on) alpha stays saved but does not block the run.
    hidden = {**rf, "mcs_selection": "fixed", "overhead_percent": 0}
    assert sp.parse_rf_params(hidden)["shannon_attenuation_factor"] == 0.6


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 10**400])
def test_json_safe_rf_values_keep_the_parser_reading_of_a_boolean_key(value):
    from astra_shared.rf_schema import parse_bool_value

    safe = sp._json_safe_rf_values({"digital_link": value, "compute_pfd": value, "rf_schema_version": 2})

    assert safe["digital_link"] is parse_bool_value(value, False)
    assert safe["compute_pfd"] is parse_bool_value(value, False)
    json.dumps(safe, allow_nan=False)


# Custom Antenna pattern file (PR #156 review): the run records its own copy
# of the pattern file, a run-bound save writes it, and save warnings reach
# the page in the save result.

PATTERN_CSV = "psi_deg,phi_deg,gain_dbi\n0,0,10\n0,90,9\n30,0,8\n30,90,7\n"
OTHER_PATTERN_CSV = "psi_deg,phi_deg,gain_dbi\n0,0,20\n0,90,15\n30,0,12\n30,90,9\n"


def _pattern_in(folder: Path, text: str, filename: str, *, write_meta: bool = True) -> dict:
    import custom_antenna_store

    meta = custom_antenna_store.write_custom_antenna_pattern(
        folder, "custom_antenna.csv", text, filename=filename, frequency_hz="12000000000", write_meta=write_meta
    )
    payload, reason = custom_antenna_store.load_custom_antenna_pattern(folder, meta)
    assert reason is None, reason
    return payload


def test_loading_route_records_the_runs_pattern_file(env, monkeypatch):
    # Review 156-C: the loading route records the run's own copy of the
    # pattern file, which is what a run-bound save writes after a later upload.
    client, tmp_path = env
    payload = _pattern_in(_current(tmp_path), PATTERN_CSV, "used.csv")
    monkeypatch.setattr(sp, "_get_custom_antenna_viewer_payload", lambda h: payload if h == "h1" else None)
    query = {**_live_point_params(), "antenna_model": "custom", "custom_pattern_id": "h1", "run_token": "tok"}
    assert client.get("/view_loading", query_string=query).status_code == 200

    base = _base()
    with base.run_registry_lock:
        (execution,) = [e for e in base.run_registry.values() if e.analysis_mode == "point"]
    record = _json(_current(tmp_path) / "runs" / execution.run_id / sp.RUN_INPUTS_FILENAME)
    assert record["custom_antenna_source"]["text"] == PATTERN_CSV
    assert record["custom_antenna_source"]["custom_antenna_filename"] == "used.csv"


def test_two_tab_run_bound_overwrite_keeps_the_projects_own_pattern(env):
    # Review 156-A, step 2, through /save_project: the run used the project's
    # pattern X but recorded no source (another tab's Y was in Current when it
    # started). The page sends no pattern; the run's payload comes from the
    # run record (_config_from_run_inputs). The project's own X is kept.
    client, tmp_path = env
    project = _project(tmp_path, "custom-p1")
    run_payload = _pattern_in(project, PATTERN_CSV, "x.csv", write_meta=False)
    (project / "config.json").write_text(
        json.dumps(
            {
                "name": "custom-p1",
                "rf": {
                    "antenna_model": "custom",
                    "custom_antenna_ref": "custom_antenna.csv",
                    "custom_antenna_filename": "x.csv",
                    "custom_antenna_frequency_hz": "12000000000",
                },
            }
        ),
        encoding="utf-8",
    )
    _pattern_in(_current(tmp_path), OTHER_PATTERN_CSV, "other.csv")  # the other tab's upload
    _run_folder(tmp_path, "runA", "A")
    inputs = _inputs("runA", **_live_point_params(antenna_model="custom"))
    inputs["custom_antenna"] = run_payload  # no custom_antenna_source
    _reserve("runA", "point", _run_state("A", EPOCH_A, 3.0, 41.5), inputs=inputs)

    response, progress = _save(client, _payload("custom-p1", run_id="runA", overwrite=True))
    assert response.status_code == 200, response.get_json()

    assert (project / "custom_antenna.csv").read_text(encoding="utf-8") == PATTERN_CSV
    rf = _json(project / "config.json")["rf"]
    assert (rf["custom_antenna_ref"], rf["custom_antenna_filename"]) == ("custom_antenna.csv", "x.csv")
    assert progress["result"]["warnings"] == []


def test_a_save_returns_its_custom_antenna_warning_in_the_result(env):
    # Review 156-G: the progress list closes with the overlay, so the warning
    # the user must act on is returned in the result as well.
    client, tmp_path = env
    body = _payload("custom-no-pattern")
    body["rf"] = {**RF, "antenna_model": "custom"}
    response, progress = _save(client, body)
    assert response.status_code == 200, response.get_json()
    warnings = progress["result"]["warnings"]
    assert len(warnings) == 1 and "Custom Antenna pattern file was not saved" in warnings[0]
    assert warnings[0] in progress["messages"]
