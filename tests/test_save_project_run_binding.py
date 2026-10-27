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
RF = {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": None}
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
    state.footprint_rf_params = {"tag": tag}
    state.cached_rf_params = {"eirp_dbw": eirp, "antenna_model": f"model-{tag}"}
    state.coverage_aoi = {"city": f"city-{tag}"}
    return state


def _reserve(run_id: str, mode: str, state: UserState, user_id: str = USER) -> RunExecution:
    base = _base()
    execution = RunExecution(run_id=run_id, user_id=user_id, analysis_mode=mode, state=state)
    with base.run_registry_lock:
        base.run_registry[run_id] = execution
    return execution


def _populate_user_wide_state_and_current(tmp_path: Path) -> None:
    """What another run (B) left user-wide: none of it may reach a save of A."""
    base = _base()
    other = _run_state("B", EPOCH_B, 9.0, 99.0)
    for name in (
        "precomputed_point_analysis_timesteps", "precomputed_timesteps", "precomputed_footprints",
        "constellation_epoch", "cached_polling_interval", "cached_footprint_polling_interval",
        "footprint_rx_power_threshold", "footprint_rf_params", "cached_rf_params", "coverage_aoi",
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
        assert footprint["rf_settings"] == {"tag": "A"}
        assert config["has_footprint_replay"] is True
    else:
        assert not (project / "footprint_replay.json").exists()


def _store(run_id: str, *, user_id=USER, mode="point", lifecycle="active", with_interval=True) -> None:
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
            "rf_params": {"tag": "row"},
            "rx_power_threshold": -120.0,
            "polling_interval": 11,
        },
        "_lifecycle_state": lifecycle,
    }
    if user_id is not None:
        record["user_id"] = user_id
    if with_interval:
        record["cached_polling_interval"] = 7
    live_source_store.store_run(record, run_id=run_id)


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
    assert replay["rf_settings"] == {"tag": "row"}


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


def test_a_reaped_run_whose_folder_remains_saves_its_files_only(env):
    client, tmp_path = env
    _populate_user_wide_state_and_current(tmp_path)
    _run_folder(tmp_path, "reaped", "R")

    response, progress = _save(client, _payload("reaped-project", run_id="reaped"))
    assert response.status_code == 200, response.get_json()

    project = _project(tmp_path, "reaped-project")
    assert (project / "point_analysis.csv").read_text(encoding="utf-8") == POINT_CSV.format(tag="R")
    # Its replay is gone with the run: none is written, and none from another run.
    assert not (project / "replay.json").exists()
    assert _json(project / "config.json")["has_replay"] is False
    assert sp.SAVE_RUN_EXPIRED_WARNING in progress["messages"]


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
    monkeypatch.setattr(sp, "_do_save_project", lambda data, user_id=None, **kwargs: started.append((data, user_id, kwargs)))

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
    assert response.get_data(as_text=True) == POINT_CSV.format(tag="A")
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
            "footprints": [], "clutter_counts": {"total": 0, "data_unavailable": 0}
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
        "geo_satellites_json": json.dumps([{"id": "GEO-1", "name": "GEO-1", "lat": 0.0, "lon": 77.0, "alt_km": 35786.0}]),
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
            "footprints": [{"sat_id": "GEO-1", "boundary": [[11.0, 76.0], [13.0, 76.0], [12.0, 78.0]], "has_footprint": True}],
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
