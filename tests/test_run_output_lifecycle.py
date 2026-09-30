"""Regression tests for run-scoped output retention and Project Save."""

import json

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
