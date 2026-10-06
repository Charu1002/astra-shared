"""Pull Latest with a branch name from the dashboard.

The same name as the configured branch pulls it, as before. A different name
switches every managed repo to that branch, then pulls it, and is saved to
manage_config.json only once the health check passes. Every customer served
from one host runs the same code, so one name covers all repos.

These run real git against throwaway bare "origin" repos, because what is under
test is which branch each working copy ends up on.
"""

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from tests.test_manage_engine_token import _signed_in

MANAGE_SRC = Path(__file__).resolve().parent.parent / "manage" / "manage_server.py"
REPOS = ("ui", "radio", "constellation")

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _run(args, cwd):
    subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    )


def _out(args, cwd):
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(work, msg):
    (work / "f.txt").write_text(msg, encoding="utf-8")
    _run(["add", "f.txt"], work)
    _run(["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", msg], work)


def _make_origin(root, name, release=True):
    """A bare origin with main (2 commits) and optionally release/1.0; returns a clone on main."""
    seed = root / f"seed_{name}"
    seed.mkdir()
    _run(["init", "-q", "-b", "main"], seed)
    _commit(seed, f"{name} main 1")
    if release:
        _run(["switch", "-q", "-c", "release/1.0"], seed)
        _commit(seed, f"{name} release 1")
        _run(["switch", "-q", "main"], seed)
    origin = root / f"{name}.git"
    _run(["clone", "-q", "--bare", str(seed), str(origin)], root)
    work = root / name
    _run(["clone", "-q", str(origin), str(work)], root)
    # A new commit on origin/main so a pull of main has something to bring in.
    _commit(seed, f"{name} main 2")
    _run(["push", "-q", str(origin), "main"], seed)
    return work


@pytest.fixture
def setup(monkeypatch):
    """manage_server over three real clones; services, health and token stubbed."""
    root = Path(tempfile.mkdtemp(prefix="mgr_branch_"))
    repos = {name: _make_origin(root, name) for name in REPOS}
    manage = root / "manage"
    manage.mkdir()
    shutil.copy2(MANAGE_SRC, manage / "manage_server.py")
    shutil.copytree(MANAGE_SRC.parent / "templates", manage / "templates", dirs_exist_ok=True)
    config = manage / "manage_config.json"
    config.write_text(
        json.dumps(
            {
                "repo_path": str(repos["ui"]),
                "git_branch": "main",
                "service_name": "netsim-astra",
                "health_url": "http://127.0.0.1:8000/health",
                "extra_repos": [
                    {"repo_path": str(repos["radio"]), "service_name": "netsim-radio", "git_branch": "main"},
                    {"repo_path": str(repos["constellation"]), "service_name": "netsim-constellation", "git_branch": "main"},
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("MANAGE_SECRET", "test-secret")
    monkeypatch.setenv("MANAGE_KC_CLIENT_SECRET", "test-client-secret")
    monkeypatch.delenv("MANAGE_DEV_BYPASS", raising=False)

    name = f"ms_branch_{root.name}"
    spec = importlib.util.spec_from_file_location(name, manage / "manage_server.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)

    calls: list[str] = []
    health = {"healthy": True}
    monkeypatch.setattr(module, "stop_all_services", lambda: (calls.append("stop"), (True, "stopped"))[1])
    monkeypatch.setattr(module, "start_all_services", lambda: (calls.append("start"), (True, "started"))[1])
    monkeypatch.setattr(module, "ensure_engine_token", lambda: (True, "ok"))
    monkeypatch.setattr(
        module, "health_check",
        lambda: {"healthy": health["healthy"], "http_status": 200 if health["healthy"] else 500, "elapsed_ms": 1},
    )
    monkeypatch.setattr(module.time, "sleep", lambda s: None)
    monkeypatch.setattr(module, "write_audit_log", lambda **kw: None)

    yield {"ms": module, "repos": repos, "config": config, "calls": calls, "health": health}

    sys.modules.pop(name, None)
    shutil.rmtree(root, ignore_errors=True)


def _branches(repos):
    return {name: _out(["rev-parse", "--abbrev-ref", "HEAD"], rp) for name, rp in repos.items()}


def _subjects(repos):
    return {name: _out(["log", "-1", "--format=%s"], rp) for name, rp in repos.items()}


def _pull(ms, branch=None):
    return ms.deploy_sequence("pull", None, {"username": "admin", "sub": "s"}, "127.0.0.1", branch=branch)


def _saved(config):
    cfg = json.loads(config.read_text(encoding="utf-8"))
    return [cfg["git_branch"]] + [er["git_branch"] for er in cfg["extra_repos"]]


# ── Same branch: pull only ──────────────────────────────────────────────────────


def test_no_branch_pulls_the_configured_branch_without_switching(setup):
    result = _pull(setup["ms"])

    assert result["status"] == "success", result["steps"]
    assert _branches(setup["repos"]) == {n: "main" for n in REPOS}
    assert _subjects(setup["repos"]) == {n: f"{n} main 2" for n in REPOS}
    assert _saved(setup["config"]) == ["main"] * 3


def test_a_detached_head_is_put_back_on_the_branch_before_the_pull(setup):
    ui = setup["repos"]["ui"]
    _run(["checkout", "-q", "--detach", "HEAD"], ui)  # as a rollback leaves it

    result = _pull(setup["ms"])

    assert result["status"] == "success", result["steps"]
    assert _branches(setup["repos"])["ui"] == "main"
    assert _subjects(setup["repos"])["ui"] == "ui main 2"


# ── Different branch: switch, pull, save ────────────────────────────────────────


def test_a_new_branch_switches_every_repo_and_is_saved(setup):
    ms = setup["ms"]

    result = _pull(ms, "release/1.0")

    assert result["status"] == "success", result["steps"]
    assert _branches(setup["repos"]) == {n: "release/1.0" for n in REPOS}
    assert _subjects(setup["repos"]) == {n: f"{n} release 1" for n in REPOS}
    assert _saved(setup["config"]) == ["release/1.0"] * 3
    assert ms.GIT_BRANCH == "release/1.0"
    assert [r["branch"] for r in ms.EXTRA_REPOS] == ["release/1.0"] * 2
    assert "Save branch" in [s["name"] for s in result["steps"]]

    # The next plain Pull Latest stays on the new branch.
    again = _pull(ms)
    assert again["status"] == "success", again["steps"]
    assert _branches(setup["repos"]) == {n: "release/1.0" for n in REPOS}


def test_a_branch_missing_on_origin_stops_nothing_and_changes_nothing(setup):
    ms = setup["ms"]

    result = _pull(ms, "release/9.9")

    assert result["status"] == "error"
    assert setup["calls"] == []  # services never stopped
    assert _branches(setup["repos"]) == {n: "main" for n in REPOS}
    assert _saved(setup["config"]) == ["main"] * 3
    assert ms.GIT_BRANCH == "main"


def test_a_branch_missing_in_one_repo_only_is_refused_up_front(setup):
    # Rebuild constellation's origin without the release branch.
    repos = setup["repos"]
    work = repos["constellation"]
    _run(["push", "-q", "origin", "--delete", "release/1.0"], work)

    result = _pull(setup["ms"], "release/1.0")

    assert result["status"] == "error"
    assert "constellation" in result["steps"][0]["message"]
    assert setup["calls"] == []
    assert _branches(repos) == {n: "main" for n in REPOS}


def test_a_failed_switch_puts_already_switched_repos_back(setup, monkeypatch):
    ms = setup["ms"]
    real_git = ms._git

    def git(args, repo_path=None, timeout=60):
        if args[0] == "switch" and repo_path == setup["repos"]["ui"]:
            return False, "error: your local changes would be overwritten"
        return real_git(args, repo_path, timeout)

    monkeypatch.setattr(ms, "_git", git)

    result = _pull(ms, "release/1.0")

    assert result["status"] == "error"
    names = [s["name"] for s in result["steps"]]
    assert "Undo branch switch" in names
    assert _branches(setup["repos"]) == {n: "main" for n in REPOS}
    assert _saved(setup["config"]) == ["main"] * 3
    assert setup["calls"] == ["stop", "start"]  # services restored


def test_a_failed_health_check_rolls_back_onto_the_old_branch_and_saves_nothing(setup):
    ms = setup["ms"]
    setup["health"]["healthy"] = False
    before = _subjects(setup["repos"])

    # The from_commit rollback must pass for the branch to be re-attached.
    calls = {"n": 0}
    real_health = ms.health_check

    def health():
        calls["n"] += 1
        return {"healthy": calls["n"] > 1, "http_status": 200, "elapsed_ms": 1}

    ms.health_check = health
    try:
        result = _pull(ms, "release/1.0")
    finally:
        ms.health_check = real_health

    assert result["status"] == "warning", result["steps"]
    assert _branches(setup["repos"]) == {n: "main" for n in REPOS}
    assert _subjects(setup["repos"]) == before
    assert _saved(setup["config"]) == ["main"] * 3
    assert ms.GIT_BRANCH == "main"


# ── HTTP: validation and the branch list ───────────────────────────────────────


@pytest.mark.parametrize("bad", ["-x", "a..b", "a b", "x.lock", "HEAD", "a/", "/a", "a//b", "a;b"])
def test_pull_rejects_an_invalid_branch_name(setup, bad):
    resp = _signed_in(setup["ms"]).post(
        "/manage/api/pull", json={"branch": bad}, headers={"X-CSRF-Token": "t"}
    )

    assert resp.status_code == 400
    assert setup["calls"] == []


def test_pull_with_the_configured_branch_keeps_per_repo_branches(setup):
    resp = _signed_in(setup["ms"]).post(
        "/manage/api/pull", json={"branch": "main", "clear_logs": False}, headers={"X-CSRF-Token": "t"}
    )

    assert resp.status_code == 200
    assert resp.get_json()["status"] == "success"
    assert _branches(setup["repos"]) == {n: "main" for n in REPOS}


def test_pull_over_http_switches_branch(setup):
    resp = _signed_in(setup["ms"]).post(
        "/manage/api/pull", json={"branch": " release/1.0 ", "clear_logs": False}, headers={"X-CSRF-Token": "t"}
    )

    assert resp.status_code == 200
    assert resp.get_json()["status"] == "success"
    assert _branches(setup["repos"]) == {n: "release/1.0" for n in REPOS}


def test_branches_lists_origin_branches(setup):
    body = _signed_in(setup["ms"]).get("/manage/api/branches").get_json()

    assert body["configured"] == "main"
    assert body["branches"] == ["main", "release/1.0"]


def test_status_reports_the_configured_branch(setup):
    ms = setup["ms"]
    assert ms.git_status()["target_branch"] == "main"
    _pull(ms, "release/1.0")
    assert ms.git_status()["target_branch"] == "release/1.0"


# ── Review rev1: undo, rollback and stale-page paths ───────────────────────────


def _fail_git_on(ms, monkeypatch, verb, repo):
    real_git = ms._git

    def git(args, repo_path=None, timeout=60):
        if args[0] == verb and repo_path == repo:
            return False, f"simulated {verb} failure"
        return real_git(args, repo_path, timeout)

    monkeypatch.setattr(ms, "_git", git)


def test_a_failed_pull_after_switching_puts_every_repo_back(setup, monkeypatch):
    repos = setup["repos"]
    heads = {n: _out(["rev-parse", "HEAD"], rp) for n, rp in repos.items()}
    # ui is pulled last, after radio and constellation were switched and pulled.
    _fail_git_on(setup["ms"], monkeypatch, "pull", repos["ui"])

    result = _pull(setup["ms"], "release/1.0")

    assert result["status"] == "error"
    assert _branches(repos) == {n: "main" for n in REPOS}
    assert {n: _out(["rev-parse", "HEAD"], rp) for n, rp in repos.items()} == heads
    assert _saved(setup["config"]) == ["main"] * 3


def test_a_detached_repo_is_undone_to_its_commit(setup, monkeypatch):
    repos = setup["repos"]
    radio_head = _out(["rev-parse", "HEAD"], repos["radio"])
    _run(["checkout", "-q", "--detach", "HEAD"], repos["radio"])
    _fail_git_on(setup["ms"], monkeypatch, "switch", repos["ui"])

    result = _pull(setup["ms"], "release/1.0")

    assert result["status"] == "error"
    assert _branches(repos)["radio"] == "HEAD"
    assert _out(["rev-parse", "HEAD"], repos["radio"]) == radio_head


def test_both_rollbacks_failing_saves_nothing(setup):
    setup["health"]["healthy"] = False

    result = _pull(setup["ms"], "release/1.0")

    assert result["status"] == "critical"
    assert _saved(setup["config"]) == ["main"] * 3
    assert setup["ms"].GIT_BRANCH == "main"


def test_a_failed_config_write_warns_and_keeps_the_new_branch_in_memory(setup, monkeypatch):
    ms = setup["ms"]
    real_replace = ms.os.replace

    def locked(src, dst):
        raise PermissionError(32, "The process cannot access the file")

    monkeypatch.setattr(ms.os, "replace", locked)

    result = _pull(ms, "release/1.0")

    assert result["status"] == "warning"
    assert "manage_config.json" in result["message"]
    assert ms.GIT_BRANCH == "release/1.0"
    assert _saved(setup["config"]) == ["main"] * 3

    # A plain pull now stays on the deployed branch instead of reverting it.
    monkeypatch.setattr(ms.os, "replace", real_replace)
    again = _pull(ms)
    assert again["status"] == "success", again["steps"]
    assert _branches(setup["repos"]) == {n: "release/1.0" for n in REPOS}


def test_a_stale_local_branch_is_reset_to_origin(setup, tmp_path):
    ms = setup["ms"]
    repos = setup["repos"]
    assert _pull(ms, "release/1.0")["status"] == "success"
    assert _pull(ms, "main")["status"] == "success"  # back to main; local release/1.0 kept

    # Rewrite release/1.0 on origin so the old local copy has diverged.
    for n, rp in repos.items():
        redo = tmp_path / f"redo_{n}"
        _run(["clone", "-q", "-b", "main", _out(["remote", "get-url", "origin"], rp), str(redo)], tmp_path)
        _run(["switch", "-q", "-c", "release/1.0"], redo)
        _commit(redo, f"{n} release 2 rewritten")
        _run(["push", "-q", "-f", "origin", "release/1.0"], redo)

    result = _pull(ms, "release/1.0")

    assert result["status"] == "success", result["steps"]
    assert _subjects(repos) == {n: f"{n} release 2 rewritten" for n in REPOS}


def test_a_stale_page_cannot_switch_the_branch_back(setup):
    ms = setup["ms"]
    assert _pull(ms, "release/1.0")["status"] == "success"  # another admin switched
    setup["calls"].clear()

    # This page still believes the branch is main.
    resp = _signed_in(ms).post(
        "/manage/api/pull",
        json={"expected_branch": "main", "clear_logs": False},
        headers={"X-CSRF-Token": "t"},
    )

    assert resp.status_code == 412
    assert resp.get_json()["configured"] == "release/1.0"
    assert setup["calls"] == []
    assert _branches(setup["repos"]) == {n: "release/1.0" for n in REPOS}
    assert not ms.LOCK_FILE.exists()


def test_a_current_page_pulls_with_expected_branch(setup):
    resp = _signed_in(setup["ms"]).post(
        "/manage/api/pull",
        json={"expected_branch": "main", "clear_logs": False},
        headers={"X-CSRF-Token": "t"},
    )

    assert resp.status_code == 200
    assert resp.get_json()["status"] == "success"


def test_status_lists_repos_on_another_named_branch(setup):
    ms = setup["ms"]
    ui = setup["repos"]["ui"]
    _run(["switch", "-q", "-c", "customer-x"], ui)
    _run(["checkout", "-q", "--detach", "HEAD"], setup["repos"]["radio"])  # detached: not listed

    off = ms.git_status()["off_branch"]

    assert off == [{"repo": "ui", "branch": "customer-x", "configured": "main"}]
