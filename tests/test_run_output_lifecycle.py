"""Regression tests for run-scoped output retention and Project Save."""

import ast
import inspect
import json
import os
import shutil
import textwrap
import time
from pathlib import Path
from unittest import mock

import satellite_planner as sp


def _config(name: str, run_id: str | None = None) -> dict:
    data = {
        "name": name,
        "rf": {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": None},
        "constellation": {"mode": "live"},
        "analysis": {"mode": "point", "point": {}},
    }
    if run_id:
        data["run_id"] = run_id
    return data


def test_a_bound_save_copies_only_its_runs_exports_never_current(tmp_path, monkeypatch):
    # R5-01: a save bound to a run copies that run's exports and nothing from
    # Current or BASE_DIR, which may hold another run's output.
    user_id = "run-output-user"
    project_name = "run-output-project"
    current_dir = tmp_path / user_id / "Current"

    def project_dir(name, user_id=None):
        return tmp_path / str(user_id or "anonymous") / name

    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(sp, "BASE_DIR", tmp_path)
    monkeypatch.setattr(sp, "get_project_dir", project_dir)
    current_dir.mkdir(parents=True)
    run_dir = current_dir / "runs" / "live-run-1"
    run_dir.mkdir(parents=True)

    (current_dir / "point_analysis.csv").write_text("scope\ncurrent\n", encoding="utf-8")
    (run_dir / "point_analysis.csv").write_text("scope\nrun\n", encoding="utf-8")
    (run_dir / "point_analysis.meta.json").write_text(
        '{"export_schema_version": 1, "clutter": {"model": "worldcover_p2108_p833", '
        '"rf_schema_version": 1, "percentile": 80.0}}\n',
        encoding="utf-8",
    )
    (current_dir / "satellite_footprint.csv").write_text("scope\nfootprint-current\n", encoding="utf-8")
    (run_dir / "satellite_footprint.csv").write_text("scope\nfootprint-run\n", encoding="utf-8")
    (current_dir / "coverage_grid.csv").write_text("scope\ncoverage-current\n", encoding="utf-8")
    (current_dir / "coverage_grid.meta.json").write_text('{"kind": "coverage"}\n', encoding="utf-8")
    # A leftover file of the retired multi-beam export (spec of 20 Nov 2026) in the run
    # folder: it is no longer a run export, so the save does not copy it.
    (run_dir / "multibeam_cinr.csv").write_text("scope\nmultibeam-leftover\n", encoding="utf-8")
    (run_dir / "multibeam_cinr.meta.json").write_text('{"kind": "multibeam"}\n', encoding="utf-8")

    # The route binds the run and hands the thread a private copy of its folder.
    exports_dir = tmp_path / "snapshot"
    shutil.copytree(run_dir, exports_dir)
    binding = {"run_id": "live-run-1", "replay": None, "exports_dir": exports_dir, "warnings": []}
    sp._do_save_project(_config(project_name, "live-run-1"), user_id=user_id, run_binding=binding)

    saved_dir = project_dir(project_name, user_id)
    assert (saved_dir / "point_analysis.csv").read_text(encoding="utf-8") == "scope\nrun\n"
    assert json.loads((saved_dir / "point_analysis.meta.json").read_text(encoding="utf-8")) == {
        "export_schema_version": 1,
        "clutter": {
            "model": "worldcover_p2108_p833",
            "rf_schema_version": 1,
            "percentile": 80.0,
        },
    }
    assert (saved_dir / "satellite_footprint.csv").read_text(encoding="utf-8") == "scope\nfootprint-run\n"
    # Current's files belong to no particular run: none is copied.
    for name in ("coverage_grid.csv", "coverage_grid.meta.json"):
        assert not (saved_dir / name).exists(), name
    for name in ("multibeam_cinr.csv", "multibeam_cinr.meta.json"):
        assert not (saved_dir / name).exists(), name
    assert "run_id" not in json.loads((saved_dir / "config.json").read_text(encoding="utf-8"))
    # The private copy is removed once the save is done.
    assert not exports_dir.exists()


def test_save_without_a_run_saves_the_configuration_only(tmp_path, monkeypatch):
    # R5-01: no run, no fallback -- Current and BASE_DIR may hold another run's output.
    user_id = "current-output-user"
    project_name = "current-output-project"

    def project_dir(name, user_id=None):
        return tmp_path / str(user_id or "anonymous") / name

    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(sp, "BASE_DIR", tmp_path)
    monkeypatch.setattr(sp, "get_project_dir", project_dir)
    current_dir = project_dir("Current", user_id)
    current_dir.mkdir(parents=True)
    (current_dir / "point_analysis.csv").write_text("scope\ncurrent-only\n", encoding="utf-8")
    (current_dir / "LastRunConfig.json").write_text("{}", encoding="utf-8")
    (tmp_path / "coverage_grid.csv").write_text("scope\nbase-dir\n", encoding="utf-8")

    sp._do_save_project(_config(project_name), user_id=user_id)

    saved = project_dir(project_name, user_id)
    assert sorted(path.name for path in saved.iterdir()) == ["config.json"]


def test_project_overwrite_removes_stale_manifest_when_source_has_none(tmp_path, monkeypatch):
    user_id = "stale-manifest-user"
    project_name = "stale-manifest-project"

    def project_dir(name, user_id=None):
        return tmp_path / str(user_id or "anonymous") / name

    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(sp, "BASE_DIR", tmp_path)
    monkeypatch.setattr(sp, "get_project_dir", project_dir)
    current_dir = project_dir("Current", user_id)
    saved_dir = project_dir(project_name, user_id)
    current_dir.mkdir(parents=True)
    saved_dir.mkdir(parents=True)
    exports_dir = tmp_path / "snapshot"
    exports_dir.mkdir()
    (exports_dir / "coverage_grid.csv").write_text("scope\nnew\n", encoding="utf-8")
    (saved_dir / "coverage_grid.meta.json").write_text('{"stale": true}\n', encoding="utf-8")

    binding = {"run_id": "run-1", "replay": None, "exports_dir": exports_dir, "warnings": []}
    sp._do_save_project(_config(project_name), user_id=user_id, run_binding=binding)

    assert not (saved_dir / "coverage_grid.meta.json").exists()


def test_seed_false_does_not_copy_the_top_level_point_csv(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
    (tmp_path / "point_analysis.csv").write_text("scope\nold-run\n", encoding="utf-8")

    sp._copy_point_analysis_csv_to_run("live-run-2", seed=False)

    assert not (tmp_path / "runs" / "live-run-2" / "point_analysis.csv").exists()


def test_non_live_run_keeps_its_just_prepared_point_csv(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
    (tmp_path / "point_analysis.csv").write_text("scope\nprepared-run\n", encoding="utf-8")

    sp._copy_point_analysis_csv_to_run("prepared-run-3", seed=True)

    assert (tmp_path / "runs" / "prepared-run-3" / "point_analysis.csv").read_text(encoding="utf-8") == (
        "scope\nprepared-run\n"
    )


def test_pruning_ignores_locked_folder_errors(tmp_path, monkeypatch):
    run_dir = tmp_path / "runs" / "stale-run"
    run_dir.mkdir(parents=True)
    (run_dir / "point_analysis.csv").write_text("scope\nstale\n", encoding="utf-8")
    # Must look idle, or the recency check skips the folder before rmtree is
    # reached and this test passes without exercising the handler at all.
    _age_run_dir(run_dir, sp.RUN_OUTPUT_IDLE_GRACE_SECONDS + 60)
    attempted = []

    def _locked(path):
        attempted.append(path)
        raise OSError("locked")

    monkeypatch.setattr(sp.shutil, "rmtree", _locked)

    sp._prune_run_output_dirs(sp.UserState(), output_dir=tmp_path)

    assert attempted == [run_dir]
    assert run_dir.exists()


def _age_run_dir(run_dir, seconds: float) -> None:
    """Backdate every mtime in a run folder, as an idle run's folder would be."""
    stamp = time.time() - seconds
    for entry in run_dir.iterdir():
        os.utime(entry, (stamp, stamp))
    os.utime(run_dir, (stamp, stamp))


def test_prune_keeps_live_coverage_and_footprint_run_folders(tmp_path):
    """PH3-50: the keep-set is point-only, so recency has to cover the other two.

    A live coverage or footprint run appears in none of the point dictionaries
    while poll()/footprint_poll() are still appending to its folder. Pruning it
    loses every row recorded so far, because the next poll re-creates the
    directory and writes a fresh header.
    """
    us = sp.UserState()
    # point run: active live session, evicted from the prepared-view cache
    us.point_live_sessions_by_run["point-live"] = {"active": True}

    for run_id, name, body in (
        ("point-live", "point_analysis.csv", "scope\npoint\n"),
        ("coverage-live", "coverage_grid.csv", "scope\ncoverage-row-1\n"),
        ("footprint-live", "satellite_footprint.csv", "scope\nfootprint-row-1\n"),
    ):
        run_dir = tmp_path / "runs" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / name).write_text(body, encoding="utf-8")

    # The point run is kept by the keep-set, so age it -- left fresh, its
    # assertion would be carried by recency and pin nothing. The other two are
    # deliberately fresh: recency is the whole mechanism under test for them.
    _age_run_dir(tmp_path / "runs" / "point-live", sp.RUN_OUTPUT_IDLE_GRACE_SECONDS + 60)

    sp._prune_run_output_dirs(us, output_dir=tmp_path)

    assert (tmp_path / "runs" / "point-live").is_dir()
    assert (tmp_path / "runs" / "coverage-live" / "coverage_grid.csv").read_text(
        encoding="utf-8"
    ) == "scope\ncoverage-row-1\n"
    assert (tmp_path / "runs" / "footprint-live" / "satellite_footprint.csv").read_text(
        encoding="utf-8"
    ) == "scope\nfootprint-row-1\n"


def test_prune_removes_idle_run_folders_of_every_mode(tmp_path):
    """The upper bound: once nothing is appending, the folder does go away.

    Without this, keeping live runs would degenerate into keeping everything --
    nothing else removes these folders, because clear_current() skips
    directories.
    """
    for run_id, name in (
        ("idle-point", "point_analysis.csv"),
        ("idle-coverage", "coverage_grid.csv"),
        ("idle-footprint", "satellite_footprint.csv"),
    ):
        run_dir = tmp_path / "runs" / run_id
        run_dir.mkdir(parents=True)
        (run_dir / name).write_text("scope\nold\n", encoding="utf-8")
        _age_run_dir(run_dir, sp.RUN_OUTPUT_IDLE_GRACE_SECONDS + 60)

    sp._prune_run_output_dirs(sp.UserState(), output_dir=tmp_path)

    assert sorted(p.name for p in (tmp_path / "runs").iterdir()) == []


def test_prune_keeps_idle_folder_that_is_still_in_the_keep_set(tmp_path):
    """Recency is an additional reason to keep, never a reason to delete."""
    us = sp.UserState()
    us.point_live_sessions_by_run["idle-but-registered"] = {"active": True}
    run_dir = tmp_path / "runs" / "idle-but-registered"
    run_dir.mkdir(parents=True)
    (run_dir / "point_analysis.csv").write_text("scope\nrows\n", encoding="utf-8")
    _age_run_dir(run_dir, sp.RUN_OUTPUT_IDLE_GRACE_SECONDS + 60)

    sp._prune_run_output_dirs(us, output_dir=tmp_path)

    assert (run_dir / "point_analysis.csv").exists()


def test_prune_keeps_folder_when_its_write_time_cannot_be_read(tmp_path, monkeypatch):
    """An unreadable folder must not be read as "this run is over"."""
    run_dir = tmp_path / "runs" / "unreadable-run"
    run_dir.mkdir(parents=True)
    (run_dir / "coverage_grid.csv").write_text("scope\nrows\n", encoding="utf-8")
    _age_run_dir(run_dir, sp.RUN_OUTPUT_IDLE_GRACE_SECONDS + 60)
    monkeypatch.setattr(sp, "_run_output_last_write", lambda _run_dir: None)

    sp._prune_run_output_dirs(sp.UserState(), output_dir=tmp_path)

    assert (run_dir / "coverage_grid.csv").exists()


def test_run_output_last_write_prefers_a_recent_file_over_a_stale_directory(tmp_path):
    """A fresh CSV keeps the folder even when the directory mtime is old."""
    run_dir = tmp_path / "runs" / "partly-readable"
    run_dir.mkdir(parents=True)
    (run_dir / "coverage_grid.csv").write_text("scope\nrows\n", encoding="utf-8")
    _age_run_dir(run_dir, sp.RUN_OUTPUT_IDLE_GRACE_SECONDS + 60)
    fresh = run_dir / "point_analysis.csv"
    fresh.write_text("scope\nfresh\n", encoding="utf-8")
    # only the file is recent -- creating it also touched the directory
    stale = time.time() - sp.RUN_OUTPUT_IDLE_GRACE_SECONDS - 60
    os.utime(run_dir, (stale, stale))

    assert sp._run_output_is_active(run_dir, time.time())


def test_run_output_last_write_skips_an_unstattable_entry(tmp_path, monkeypatch):
    """One entry that cannot be stat-ed must not hide a recent write beside it."""
    run_dir = tmp_path / "runs" / "partly-unreadable"
    run_dir.mkdir(parents=True)
    (run_dir / "coverage_grid.csv").write_text("scope\nrows\n", encoding="utf-8")
    (run_dir / "point_analysis.csv").write_text("scope\nfresh\n", encoding="utf-8")
    stale = time.time() - sp.RUN_OUTPUT_IDLE_GRACE_SECONDS - 60
    os.utime(run_dir / "coverage_grid.csv", (stale, stale))
    os.utime(run_dir, (stale, stale))

    real_stat = Path.stat

    def _stat(self, *args, **kwargs):
        if self.name == "coverage_grid.csv":
            raise OSError("cannot stat")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _stat)

    # Assert the recent write was actually seen. Without the inner handler the
    # OSError reaches the outer one, _run_output_last_write() returns None and the
    # folder is kept for the *wrong* reason -- which _run_output_is_active() alone
    # cannot tell apart.
    newest = sp._run_output_last_write(run_dir)
    assert newest is not None
    assert time.time() - newest < 60
    assert sp._run_output_is_active(run_dir, time.time())


def test_prune_keeps_a_folder_idle_for_longer_than_one_poll_interval(tmp_path):
    """The grace has to exceed a live poll interval, not merely be non-zero.

    Every live mode clamps polling_interval_s to at most 60 s, so a folder last
    written a few minutes ago may still have a poll appending to it. This pins
    the magnitude of RUN_OUTPUT_IDLE_GRACE_SECONDS: the other keep tests write
    milliseconds before pruning, so they would pass with a 1 s grace.
    """
    run_dir = tmp_path / "runs" / "between-polls"
    run_dir.mkdir(parents=True)
    (run_dir / "coverage_grid.csv").write_text("scope\nrows\n", encoding="utf-8")
    _age_run_dir(run_dir, 300)  # five minutes: five times the longest live interval

    sp._prune_run_output_dirs(sp.UserState(), output_dir=tmp_path)

    assert (run_dir / "coverage_grid.csv").exists()


def test_run_output_idle_grace_is_derived_from_the_live_poll_ceiling():
    """The grace and the cadence ceiling must not be able to drift apart.

    This is the whole basis of the guard: a folder idle for longer than any live
    poll can be scheduled has nothing appending to it. Asserting the relation
    rather than the number means raising the ceiling raises the grace with it, and
    pinning the multiple means the margin cannot be quietly shaved.
    """
    assert sp.RUN_OUTPUT_IDLE_GRACE_SECONDS == 60 * sp.LIVE_POLL_INTERVAL_MAX_S
    assert sp.LIVE_POLL_INTERVAL_MIN_S <= sp.LIVE_POLL_INTERVAL_MAX_S
    assert sp.RUN_OUTPUT_IDLE_GRACE_SECONDS >= 10 * sp.LIVE_POLL_INTERVAL_MAX_S


def test_every_live_mode_clamps_its_cadence_through_the_named_bounds():
    """No live mode may clamp to a literal of its own.

    A literal ceiling is invisible to the test above, so a mode raised on its own
    would break the grace's invariant silently. Driving the three routes needs a
    live engine and a TLE fetch, so this pins the parse: each must reference the
    shared bounds, and none may read either value raw.
    """
    expected = {
        "polling_interval_s": ("LIVE_POLL_INTERVAL_MIN_S", "LIVE_POLL_INTERVAL_MAX_S"),
        "live_recording_duration_h": (
            "LIVE_RECORDING_DURATION_MIN_H",
            "LIVE_RECORDING_DURATION_MAX_H",
        ),
    }
    for route in (sp.view, sp.globe, sp.footprint):
        name = route.__name__
        tree = ast.parse(textwrap.dedent(inspect.getsource(route)))
        for key, (want_min, want_max) in expected.items():
            calls = [
                node
                for node in ast.walk(tree)
                if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in {"_get_int", "_get_float"}
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value == key
            ]
            assert calls, f"{name} never parses {key}"
            # A compliant call is not enough: a raw params.get() of the same key,
            # before or after it, overwrites the clamped value and is invisible to
            # the bound checks below.
            raw_reads = [
                node
                for node in ast.walk(tree)
                if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "params"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == key
            ]
            assert not raw_reads, (name, key, "params.get() bypasses the clamp")
            for call in calls:
                bounds = {kw.arg: kw.value for kw in call.keywords}
                for arg, want in (("min_val", want_min), ("max_val", want_max)):
                    node = bounds.get(arg)
                    assert node is not None, (name, key, arg, "no bound at all")
                    # float(CONST) is the same name, one call deep
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                            and node.func.id in {"float", "int"} and len(node.args) == 1:
                        node = node.args[0]
                    # a bare Name and nothing else: arithmetic on the constant, a
                    # literal, or the other bound in its place all fail here
                    assert isinstance(node, ast.Name), (name, key, arg, ast.dump(node)[:120])
                    assert node.id == want, (name, key, arg, node.id)


def test_live_footprint_clamps_its_poll_interval_and_duration():
    """PH3-50's grace assumes no live mode can out-wait it.

    Live footprint read polling_interval_s and live_recording_duration_h straight
    from the query string, so polling_interval_s=4000 made the gap between two
    appends exceed the grace and the prune deleted a recording in progress.
    """
    # Driving /footprint?prepare=1 needs a live engine and a TLE fetch, so this
    # pins the parse itself: footprint() must not read either value raw again.
    # The bounds and the absence of a raw read are pinned for all three routes by
    # test_every_live_mode_clamps_its_cadence_through_the_named_bounds; what is left
    # worth asserting here is that the clamp yields what PH3-50 needs.
    params = {"polling_interval_s": "4000", "live_recording_duration_h": "9"}
    clamped = sp._get_int(
        params,
        "polling_interval_s",
        sp.LIVE_POLL_INTERVAL_DEFAULT_S,
        min_val=sp.LIVE_POLL_INTERVAL_MIN_S,
        max_val=sp.LIVE_POLL_INTERVAL_MAX_S,
    )
    assert clamped == sp.LIVE_POLL_INTERVAL_MAX_S
    # and the grace has to out-wait the clamped cadence by a wide margin
    assert sp.RUN_OUTPUT_IDLE_GRACE_SECONDS >= 10 * clamped


def test_prune_keeps_a_run_folder_that_has_no_output_yet(tmp_path):
    """resolve_run_output_dir(create=True) makes the folder before the first append.

    Nothing in it to date the folder by, so the directory's own mtime has to
    count -- otherwise a run is pruned in the window between preparing and its
    first poll.
    """
    run_dir = tmp_path / "runs" / "just-created"
    run_dir.mkdir(parents=True)

    sp._prune_run_output_dirs(sp.UserState(), output_dir=tmp_path)

    assert run_dir.is_dir()


def test_prune_removes_an_empty_run_folder_once_it_is_idle(tmp_path):
    """The other half: an empty folder nobody ever wrote to still goes away."""
    run_dir = tmp_path / "runs" / "abandoned"
    run_dir.mkdir(parents=True)
    _age_run_dir(run_dir, sp.RUN_OUTPUT_IDLE_GRACE_SECONDS + 60)

    sp._prune_run_output_dirs(sp.UserState(), output_dir=tmp_path)

    assert not run_dir.exists()


def test_prune_keeps_a_folder_whose_mtime_is_in_the_future(tmp_path):
    """A timestamp we cannot trust keeps the folder, deliberately.

    A corrected clock or a restored snapshot can date a file ahead of now. The
    cost is one directory left on disk until the clock catches up; treating the
    timestamp as stale instead would risk deleting a recording in progress.
    """
    run_dir = tmp_path / "runs" / "future-dated"
    run_dir.mkdir(parents=True)
    csv = run_dir / "coverage_grid.csv"
    csv.write_text("scope\nrows\n", encoding="utf-8")
    # Age everything first, so the future timestamp is the only thing keeping this
    # folder. Left fresh, the directory's own mtime carries the assertion and a
    # "treat an implausible timestamp as stale" variant passes unnoticed.
    _age_run_dir(run_dir, sp.RUN_OUTPUT_IDLE_GRACE_SECONDS + 60)
    ahead = time.time() + 86400
    os.utime(csv, (ahead, ahead))

    sp._prune_run_output_dirs(sp.UserState(), output_dir=tmp_path)

    assert csv.exists()


def test_restoring_a_live_footprint_run_clamps_the_cadence_the_viewer_polls_at(monkeypatch):
    """A record minted before the clamp must not restore an out-of-range cadence.

    The live footprint viewer polls at cached_rf_params["refresh_sec"], which
    _load_saved_rf_settings copies through verbatim -- not at
    cached_footprint_polling_interval. Both have to come back clamped, or the gap
    between two appends outlasts the grace and the prune deletes the folder
    mid-recording, which is PH3-50.
    """
    record = {
        "kind": "live_source_selection_v2",
        "analysis_mode": "footprint",
        "live_source": "tle_list",
        "satellites": [],
        "cached_rf_params": {
            "rf_schema_version": 2,
            "clutter_mode": "disabled",
            "clutter_percentile": None,
            "digital_link": False,
            "mcs_selection": "fixed",
            "modulation": "QPSK",
            "code_rate": 1.0,
            "shannon_attenuation_factor": 0.6,
            "overhead_percent": 0.0,
            "refresh_sec": 4000,
            "duration_h": 9.0,
        },
        "footprint": {"polling_interval": 4000},
    }
    monkeypatch.setattr(sp, "_retrieve_live_run", lambda _run_id: record)
    us = sp.UserState()

    with sp.APP.test_request_context("/footprint_poll?run_id=restored-run"):
        sp._restore_new_live_run_from_request(us, "footprint")

    assert us.cached_footprint_polling_interval == sp.LIVE_POLL_INTERVAL_MAX_S
    assert us.cached_rf_params["refresh_sec"] == sp.LIVE_POLL_INTERVAL_MAX_S
    assert sp.RUN_OUTPUT_IDLE_GRACE_SECONDS > us.cached_rf_params["refresh_sec"]


def test_restoring_a_live_run_without_a_cached_refresh_sec_adds_none():
    """Absent means absent -- the clamp must not invent a cadence."""
    us = sp.UserState()
    us.cached_rf_params = {
        "rf_schema_version": 2,
        "clutter_mode": "disabled",
        "digital_link": False,
        "mcs_selection": "fixed",
        "modulation": "QPSK",
        "code_rate": 1.0,
        "shannon_attenuation_factor": 0.6,
        "overhead_percent": 0.0,
    }
    record = {
        "kind": "live_source_selection_v2",
        "analysis_mode": "footprint",
        "live_source": "tle_list",
        "satellites": [],
        "footprint": {},
    }

    with sp.APP.test_request_context("/footprint_poll?run_id=no-refresh"):
        with mock.patch.object(sp, "_retrieve_live_run", lambda _run_id: record):
            sp._restore_new_live_run_from_request(us, "footprint")

    assert "refresh_sec" not in us.cached_rf_params
    assert us.cached_footprint_polling_interval == sp.LIVE_POLL_INTERVAL_DEFAULT_S


def test_restoring_a_live_footprint_run_clamps_a_legacy_recording_duration(monkeypatch):
    """The duration half of the pair, for the same reason as the cadence half.

    Footprint read live_recording_duration_h straight from the query string before
    these bounds existed, so a legacy record can carry a 9 h session -- and that
    window is what bounds the residual exposure _run_output_is_active() appeals to.
    """
    record = {
        "kind": "live_source_selection_v2",
        "analysis_mode": "footprint",
        "live_source": "tle_list",
        "satellites": [],
        "cached_rf_params": {
            "rf_schema_version": 2,
            "clutter_mode": "disabled",
            "clutter_percentile": None,
            "digital_link": False,
            "mcs_selection": "fixed",
            "modulation": "QPSK",
            "code_rate": 1.0,
            "shannon_attenuation_factor": 0.6,
            "overhead_percent": 0.0,
            "duration_h": 9.0,
        },
        "footprint": {"session_duration": 9 * 3600},
    }
    monkeypatch.setattr(sp, "_retrieve_live_run", lambda _run_id: record)
    us = sp.UserState()

    with sp.APP.test_request_context("/footprint_poll?run_id=legacy-duration"):
        sp._restore_new_live_run_from_request(us, "footprint")

    assert us.footprint_session_duration == sp.LIVE_RECORDING_DURATION_MAX_H * 3600
    assert us.cached_rf_params["duration_h"] == sp.LIVE_RECORDING_DURATION_MAX_H


def test_restored_session_duration_of_zero_stays_zero():
    """Zero means "no session" and must not become the maximum."""
    assert sp._clamp_restored_session_duration(None) == 0.0
    assert sp._clamp_restored_session_duration(0) == 0.0
    assert sp._clamp_restored_session_duration("") == 0.0
    assert sp._clamp_restored_session_duration("not a number") == 0.0
    assert sp._clamp_restored_session_duration(-5) == 0.0
    assert sp._clamp_restored_session_duration(600) == 600.0


def test_restored_session_duration_is_total():
    """The helper runs inside a poll, so no stored value may make it raise.

    A record is JSON from disk: it can hold an integer too large for a float, or a
    NaN, and min(nan, cap) is nan -- which would leave the session with no end and
    defeat the bound _run_output_is_active()'s docstring appeals to.
    """
    assert sp._clamp_restored_session_duration(10**309) == 0.0
    assert sp._clamp_restored_session_duration(float("nan")) == 0.0
    assert sp._clamp_restored_session_duration(float("inf")) == (
        sp.LIVE_RECORDING_DURATION_MAX_H * 3600
    )
    assert sp._clamp_restored_session_duration({}) == 0.0
    assert sp._clamp_restored_session_duration("9000") == sp.LIVE_RECORDING_DURATION_MAX_H * 3600
