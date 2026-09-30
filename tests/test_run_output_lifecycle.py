"""Regression tests for run-scoped output retention and Project Save."""

import json
import os
import time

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
    monkeypatch.setattr(sp.shutil, "rmtree", lambda _path: (_ for _ in ()).throw(OSError("locked")))

    sp._prune_run_output_dirs(sp.UserState(), output_dir=tmp_path)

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


def test_run_output_last_write_survives_an_unreadable_entry(tmp_path):
    """One unstattable entry must not hide a recent write elsewhere in the folder."""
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
