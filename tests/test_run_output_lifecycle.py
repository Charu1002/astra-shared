"""Regression tests for run-scoped output retention and Project Save."""

import inspect
import json
import os
import time
from pathlib import Path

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


def test_live_save_prefers_explicit_run_output_and_preserves_fallbacks(tmp_path, monkeypatch):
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
    (current_dir / "satellite_footprint.csv").write_text("scope\nfootprint-current\n", encoding="utf-8")
    (run_dir / "satellite_footprint.csv").write_text("scope\nfootprint-run\n", encoding="utf-8")
    (current_dir / "coverage_grid.csv").write_text("scope\ncoverage-current\n", encoding="utf-8")
    (current_dir / "multibeam_cinr.csv").write_text("scope\nmultibeam-current\n", encoding="utf-8")

    sp._do_save_project(_config(project_name, "live-run-1"), user_id=user_id)

    saved_dir = project_dir(project_name, user_id)
    assert (saved_dir / "point_analysis.csv").read_text(encoding="utf-8") == "scope\nrun\n"
    assert (saved_dir / "coverage_grid.csv").read_text(encoding="utf-8") == "scope\ncoverage-current\n"
    assert (saved_dir / "satellite_footprint.csv").read_text(encoding="utf-8") == "scope\nfootprint-run\n"
    assert (saved_dir / "multibeam_cinr.csv").read_text(encoding="utf-8") == "scope\nmultibeam-current\n"
    assert "run_id" not in json.loads((saved_dir / "config.json").read_text(encoding="utf-8"))


def test_save_without_run_id_uses_current_output(tmp_path, monkeypatch):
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

    sp._do_save_project(_config(project_name), user_id=user_id)

    assert (project_dir(project_name, user_id) / "point_analysis.csv").read_text(encoding="utf-8") == (
        "scope\ncurrent-only\n"
    )


def test_live_run_does_not_seed_stale_point_csv(tmp_path, monkeypatch):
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


def test_run_output_idle_grace_exceeds_the_longest_live_poll_interval():
    """A floor on the constant itself, so shrinking it cannot pass silently."""
    longest_live_poll_interval_s = 60
    assert sp.RUN_OUTPUT_IDLE_GRACE_SECONDS >= 10 * longest_live_poll_interval_s


def test_live_footprint_clamps_its_poll_interval_and_duration():
    """PH3-50's grace assumes no live mode can out-wait it.

    Live footprint read polling_interval_s and live_recording_duration_h straight
    from the query string, so polling_interval_s=4000 made the gap between two
    appends exceed the grace and the prune deleted a recording in progress.
    """
    # Driving /footprint?prepare=1 needs a live engine and a TLE fetch, so this
    # pins the parse itself: footprint() must not read either value raw again.
    source = " ".join(inspect.getsource(sp.footprint).split())
    assert 'int(params.get("polling_interval_s"' not in source
    assert 'float(params.get("live_recording_duration_h"' not in source
    assert '"polling_interval_s", 5, min_val=5, max_val=60' in source
    assert '"live_recording_duration_h", 0.5, min_val=0.1, max_val=2.0' in source

    params = {"polling_interval_s": "4000", "live_recording_duration_h": "9"}
    assert sp._get_int(params, "polling_interval_s", 5, min_val=5, max_val=60) == 60
    assert sp._get_float(params, "live_recording_duration_h", 0.5, min_val=0.1, max_val=2.0) == 2.0
    # and the grace has to out-wait the clamped cadence
    assert sp.RUN_OUTPUT_IDLE_GRACE_SECONDS > 60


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
    ahead = time.time() + 86400
    os.utime(csv, (ahead, ahead))

    sp._prune_run_output_dirs(sp.UserState(), output_dir=tmp_path)

    assert csv.exists()


def test_restoring_a_live_footprint_run_clamps_a_stored_poll_interval():
    """A record minted before the clamp must not restore an out-of-range cadence."""
    source = " ".join(inspect.getsource(sp._restore_new_live_run_from_request).split())
    assert 'int( footprint.get("polling_interval")' not in source
    assert '"polling_interval", int(us.cached_footprint_polling_interval or 5), min_val=5, max_val=60' in source
