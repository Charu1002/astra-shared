"""A Run Simulation click writes exactly one usage row; nothing else does.

The browser sends the run's config to /save_run_config with
usage_event="run_simulation" (form-manager.js openViewerWithConfig). Autosave
and project saves reuse the endpoint without the marker and must not count.
"""

import csv

import pytest

import satellite_planner as sp
from test_clutter_config_doors_phase3 import _valid_project_config


@pytest.fixture
def usage(tmp_path, monkeypatch):
    log_dir = tmp_path / "usage"
    monkeypatch.setattr(sp.usage_log, "USAGE_DIR", log_dir)
    monkeypatch.setattr(sp.usage_log, "ACTIVE", log_dir / "usage_log.csv")
    monkeypatch.setattr(sp.usage_log, "PREV", log_dir / "usage_log.1.csv")
    monkeypatch.setattr(sp.usage_log, "_counter", None)
    monkeypatch.setattr(sp.usage_log, "ENABLED", True)
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path / "projects")
    return log_dir / "usage_log.csv"


@pytest.fixture
def client():
    sp.APP.config["TESTING"] = True
    with sp.APP.test_client() as c:
        with c.session_transaction() as s:
            s["user"] = {"sub": "sub-alice", "preferred_username": "alice"}
        yield c


def _rows(path):
    if not path.exists():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    return [dict(zip(rows[0], r)) for r in rows[1:]]


def test_run_simulation_writes_one_row_with_user_and_source(client, usage):
    resp = client.post("/save_run_config", json={**_valid_project_config(), "usage_event": "run_simulation"})

    assert resp.status_code == 200
    rows = _rows(usage)
    assert len(rows) == 1
    row = rows[0]
    assert row["user_name"] == "alice"
    assert row["user_sub"] == "sub-alice"
    assert row["source_ip"] == "127.0.0.1"
    assert row["constellation_type"] == "synthetic"
    assert row["analysis_mode"] == "coverage"


def test_each_run_is_a_new_row(client, usage):
    for _ in range(3):
        client.post("/save_run_config", json={**_valid_project_config(), "usage_event": "run_simulation"})

    rows = _rows(usage)
    assert len(rows) == 3
    assert len({r["run_id"] for r in rows}) == 3


def test_autosave_without_the_marker_is_not_counted(client, usage):
    resp = client.post("/save_run_config", json=_valid_project_config())

    assert resp.status_code == 200
    assert _rows(usage) == []


@pytest.mark.parametrize("marker", ["autosave", "", None, "RUN_SIMULATION"])
def test_only_the_exact_marker_counts(client, usage, marker):
    client.post("/save_run_config", json={**_valid_project_config(), "usage_event": marker})

    assert _rows(usage) == []


def test_the_marker_is_not_saved_into_the_run_config(client, usage, tmp_path):
    client.post("/save_run_config", json={**_valid_project_config(), "usage_event": "run_simulation"})

    saved = list((tmp_path / "projects").rglob("config.json"))
    assert saved, "run config was not saved"
    assert "usage_event" not in saved[0].read_text(encoding="utf-8")


def test_a_logging_failure_does_not_fail_the_run(client, usage, monkeypatch):
    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(sp.usage_log, "_append_row", boom)

    resp = client.post("/save_run_config", json={**_valid_project_config(), "usage_event": "run_simulation"})

    assert resp.status_code == 200
