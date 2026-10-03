"""The management console repairs a missing ENGINE_SECRET_TOKEN (SEC-006).

Servers installed before deploy.ps1 set the token (e9eeed3, 4 Aug 2026) and
updated only through Pull Latest end up with engine code that refuses to start
without it and NSSM services that do not carry it. ensure_engine_token() fills
that gap from the console, while the services are stopped.

The registry is replaced by a dict here. The one test that touches the real
registry only reads a key that cannot exist, so it needs no administrator.
"""

import importlib.util
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

MANAGE_SRC = Path(__file__).resolve().parent.parent / "manage" / "manage_server.py"
SERVICES = ["netsim-astra", "netsim-radio", "netsim-constellation"]
VAR = "ENGINE_SECRET_TOKEN"


@pytest.fixture
def console(monkeypatch):
    """manage_server bound to a throwaway install managing the three services."""
    root = Path(tempfile.mkdtemp(prefix="mgr_token_"))
    manage = root / "manage"
    manage.mkdir()
    repos = {name: root / name for name in ("ui", "radio", "constellation")}
    for rp in repos.values():
        (rp / ".git").mkdir(parents=True)
    shutil.copy2(MANAGE_SRC, manage / "manage_server.py")
    shutil.copytree(MANAGE_SRC.parent / "templates", manage / "templates", dirs_exist_ok=True)
    (manage / "manage_config.json").write_text(
        json.dumps(
            {
                "repo_path": str(repos["ui"]),
                "git_branch": "main",
                "service_name": "netsim-astra",
                "health_url": "http://127.0.0.1:8000/health",
                "extra_repos": [
                    {"repo_path": str(repos["radio"]), "service_name": "netsim-radio"},
                    {"repo_path": str(repos["constellation"]), "service_name": "netsim-constellation"},
                ],
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("MANAGE_SECRET", "test-secret")
    monkeypatch.setenv("MANAGE_KC_CLIENT_SECRET", "test-client-secret")
    monkeypatch.delenv("MANAGE_DEV_BYPASS", raising=False)

    name = f"ms_token_{root.name}"
    spec = importlib.util.spec_from_file_location(name, manage / "manage_server.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)

    yield module

    sys.modules.pop(name, None)
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def registry(console, monkeypatch):
    """Fake NSSM Parameters keys: service -> AppEnvironmentExtra (None = key absent)."""
    reg: dict = {svc: [] for svc in SERVICES}
    writes: list[str] = []

    def read(svc):
        env = reg.get(svc)
        return None if env is None else list(env)

    def write(svc, entries):
        writes.append(svc)
        reg[svc] = list(entries)

    monkeypatch.setattr(console, "_read_service_env", read)
    monkeypatch.setattr(console, "_write_service_env", write)
    monkeypatch.setattr(console.sys, "platform", "win32")
    reg["_writes"] = writes
    return reg


def _token(entries):
    return [e.split("=", 1)[1] for e in entries if e.startswith(VAR + "=")]


def test_the_managed_services_are_the_three_from_config(console):
    assert sorted(console._ALL_SERVICES) == sorted(SERVICES)


def test_no_token_anywhere_generates_one_shared_value(console, registry):
    registry["netsim-astra"] = ["FLASK_SECRET=f", "KC_REALM=Tetcos"]
    registry["netsim-constellation"] = ["N2YO_TOKEN=n"]

    ok, msg = console.ensure_engine_token()

    assert ok, msg
    values = {svc: _token(registry[svc]) for svc in SERVICES}
    assert all(len(v) == 1 for v in values.values()), values
    (token,) = {v[0] for v in values.values()}
    assert re.fullmatch(r"[0-9a-f]{64}", token)
    # other entries survive
    assert registry["netsim-astra"][:2] == ["FLASK_SECRET=f", "KC_REALM=Tetcos"]
    assert "N2YO_TOKEN=n" in registry["netsim-constellation"]
    # the secret is never reported
    assert token not in msg


def test_an_existing_value_is_copied_not_replaced(console, registry):
    registry["netsim-astra"] = ["FLASK_SECRET=f", f"{VAR}=keepme"]

    ok, msg = console.ensure_engine_token()

    assert ok, msg
    assert registry["_writes"] == ["netsim-radio", "netsim-constellation"]
    for svc in SERVICES:
        assert _token(registry[svc]) == ["keepme"]
    assert "keepme" not in msg


def test_an_empty_entry_counts_as_missing_and_is_replaced_not_duplicated(console, registry):
    registry["netsim-astra"] = [f"{VAR}=abc"]
    registry["netsim-radio"] = [f"{VAR}=", "WORLDCOVER_DIR=D:/wc"]
    registry["netsim-constellation"] = [f"{VAR}=abc"]

    ok, _ = console.ensure_engine_token()

    assert ok
    assert registry["netsim-radio"] == ["WORLDCOVER_DIR=D:/wc", f"{VAR}=abc"]


def test_all_services_agree_nothing_is_written(console, registry):
    for svc in SERVICES:
        registry[svc] = [f"{VAR}=same"]

    ok, _ = console.ensure_engine_token()

    assert ok
    assert registry["_writes"] == []


def test_services_that_disagree_are_left_alone(console, registry):
    registry["netsim-astra"] = [f"{VAR}=tok-alpha"]
    registry["netsim-radio"] = [f"{VAR}=tok-bravo"]

    ok, msg = console.ensure_engine_token()

    assert not ok
    assert "differs" in msg
    assert registry["_writes"] == []
    assert "tok-alpha" not in msg and "tok-bravo" not in msg


def test_a_service_without_nssm_parameters_fails_before_any_write(console, registry):
    registry["netsim-constellation"] = None

    ok, msg = console.ensure_engine_token()

    assert not ok
    assert "netsim-constellation" in msg
    assert registry["_writes"] == []


def test_no_permission_to_write_is_reported(console, registry, monkeypatch):
    def denied(svc, entries):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(console, "_write_service_env", denied)

    ok, msg = console.ensure_engine_token()

    assert not ok
    assert "Remote Desktop" in msg


def test_skipped_off_windows(console, registry, monkeypatch):
    monkeypatch.setattr(console.sys, "platform", "linux")

    ok, msg = console.ensure_engine_token()

    assert ok and "skipped" in msg
    assert registry["_writes"] == []


def _signed_in(module):
    client = module.APP.test_client()
    with client.session_transaction() as sess:
        sess["user"] = {"username": "admin", "sub": "admin-sub", "roles": ["deploy-admin"]}
        sess["csrf_token"] = "t"
        sess["auth_time"] = __import__("time").time()
    return client


def _record_order(console, monkeypatch, calls):
    monkeypatch.setattr(console, "stop_all_services", lambda: (calls.append("stop"), (True, "stopped"))[1])
    monkeypatch.setattr(console, "start_all_services", lambda: (calls.append("start"), (True, "started"))[1])
    real = console.ensure_engine_token
    monkeypatch.setattr(console, "ensure_engine_token", lambda: (calls.append("token"), real())[1])
    monkeypatch.setattr(console, "health_check", lambda: {"healthy": True, "http_status": 200, "elapsed_ms": 1})
    monkeypatch.setattr(console.time, "sleep", lambda s: None)
    monkeypatch.setattr(console, "write_audit_log", lambda **kw: None)
    monkeypatch.setattr(console, "git_current_head", lambda rp=None: "a" * 40)


def test_restart_writes_the_token_between_stop_and_start(console, registry, monkeypatch):
    calls: list[str] = []
    _record_order(console, monkeypatch, calls)

    resp = _signed_in(console).post("/manage/api/restart", headers={"X-CSRF-Token": "t"})

    body = resp.get_json()
    assert resp.status_code == 200, body
    assert calls == ["stop", "token", "start"]
    assert "Engine token" in [s["name"] for s in body["steps"]]
    assert body["status"] == "success"
    (token,) = {_token(registry[svc])[0] for svc in SERVICES}
    assert token not in json.dumps(body)


def test_restart_reports_error_when_the_token_cannot_be_fixed(console, registry, monkeypatch):
    registry["netsim-astra"] = [f"{VAR}=one"]
    registry["netsim-radio"] = [f"{VAR}=two"]
    _record_order(console, monkeypatch, [])

    body = _signed_in(console).post("/manage/api/restart", headers={"X-CSRF-Token": "t"}).get_json()

    assert body["status"] == "error"


def test_pull_writes_the_token_after_stop_and_before_any_start(console, registry, monkeypatch):
    calls: list[str] = []
    _record_order(console, monkeypatch, calls)
    # git fails so the sequence restores services and returns early; the
    # ordering of the token step relative to stop/start is what is under test.
    monkeypatch.setattr(console, "_git", lambda args, rp=None, timeout=60: (False, "offline"))
    monkeypatch.setattr(console, "_self_update_manage", lambda: (True, "unchanged", False))

    result = console.deploy_sequence("pull", None, {"username": "admin", "sub": "s"}, "127.0.0.1")

    assert calls == ["stop", "token", "start"]
    assert "Engine token" in [s["name"] for s in result["steps"]]
    assert all(_token(registry[svc]) for svc in SERVICES)


@pytest.mark.skipif(sys.platform != "win32", reason="real winreg")
def test_real_registry_read_of_an_absent_service_returns_none(console):
    assert console._read_service_env("netsim-no-such-service-3f9a") is None
