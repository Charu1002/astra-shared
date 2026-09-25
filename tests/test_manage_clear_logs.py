"""The dashboard's "Clear service logs before starting" option.

NSSM appends to each service's logs/stdout.log and stderr.log across every
start, so after repeated failed starts the Service Logs page mixes runs and an
old error looks current. With the option on (the default) each file is moved
to <name>.prev.log while the services are stopped, before anything starts.
"""

from pathlib import Path

import pytest

from tests.test_manage_engine_token import (  # noqa: F401  (fixtures)
    SERVICES,
    _record_order,
    _signed_in,
)

pytest_plugins = ("tests.test_manage_engine_token",)


def _write_logs(console, text="old run\n"):
    """Give every managed service a stdout and stderr log with content."""
    files = []
    for _svc, log_dir in console._service_log_dirs():
        log_dir.mkdir(parents=True, exist_ok=True)
        for name in ("stdout.log", "stderr.log"):
            p = log_dir / name
            p.write_text(text, encoding="utf-8")
            files.append(p)
    return files


def test_every_managed_service_has_a_log_dir(console):
    assert [svc for svc, _ in console._service_log_dirs()] == SERVICES


def test_clear_moves_each_log_to_prev_and_keeps_its_content(console):
    files = _write_logs(console)

    ok, msg = console.clear_service_logs()

    assert ok, msg
    assert "6 file" in msg
    for p in files:
        assert not p.exists()
        assert p.with_name(f"{p.stem}.prev{p.suffix}").read_text(encoding="utf-8") == "old run\n"


def test_prev_holds_only_the_last_generation(console):
    files = _write_logs(console, "first\n")
    console.clear_service_logs()
    _write_logs(console, "second\n")

    console.clear_service_logs()

    prev = files[0].with_name("stdout.prev.log")
    assert prev.read_text(encoding="utf-8") == "second\n"


def test_legacy_app_log_names_are_cleared_too(console):
    _svc, log_dir = console._service_log_dirs()[0]
    log_dir.mkdir(parents=True)
    (log_dir / "app_stderr.log").write_text("legacy\n", encoding="utf-8")

    ok, _ = console.clear_service_logs()

    assert ok
    assert not (log_dir / "app_stderr.log").exists()
    assert (log_dir / "app_stderr.prev.log").exists()


def test_empty_and_missing_logs_are_left_alone(console):
    _svc, log_dir = console._service_log_dirs()[0]
    log_dir.mkdir(parents=True)
    (log_dir / "stdout.log").write_text("", encoding="utf-8")

    ok, msg = console.clear_service_logs()

    assert ok and "No service logs" in msg
    assert (log_dir / "stdout.log").exists()


def test_a_locked_file_is_reported_and_the_rest_still_cleared(console, monkeypatch):
    files = _write_logs(console)
    locked = files[0]
    real_replace = console.os.replace

    def replace(src, dst):
        if Path(src) == locked:
            raise PermissionError(32, "The process cannot access the file")
        return real_replace(src, dst)

    monkeypatch.setattr(console.os, "replace", replace)

    ok, msg = console.clear_service_logs()

    assert not ok
    assert "netsim-astra/stdout.log" in msg
    assert "cleared 5 other" in msg
    assert locked.exists()
    assert all(not p.exists() for p in files[1:])


# ── Wiring: the option reaches each action, default on, only when stopped ─────


def _hook_order(console, monkeypatch, calls):
    _record_order(console, monkeypatch, calls)
    real = console.clear_service_logs
    monkeypatch.setattr(console, "clear_service_logs", lambda: (calls.append("clear"), real())[1])


@pytest.mark.parametrize(
    "body,expect_clear",
    [({}, True), ({"clear_logs": True}, True), ({"clear_logs": False}, False)],
)
def test_restart_honours_the_option_and_defaults_on(console, registry, monkeypatch, body, expect_clear):
    calls: list[str] = []
    _hook_order(console, monkeypatch, calls)
    files = _write_logs(console)

    resp = _signed_in(console).post("/manage/api/restart", json=body, headers={"X-CSRF-Token": "t"})

    assert resp.status_code == 200, resp.get_json()
    if expect_clear:
        assert calls == ["stop", "token", "clear", "start"]
        assert not files[0].exists()
    else:
        assert calls == ["stop", "token", "start"]
        assert files[0].exists()


def test_pull_clears_once_between_stop_and_start(console, registry, monkeypatch):
    calls: list[str] = []
    _hook_order(console, monkeypatch, calls)
    monkeypatch.setattr(console, "_git", lambda args, rp=None, timeout=60: (False, "offline"))
    monkeypatch.setattr(console, "_self_update_manage", lambda: (True, "unchanged", False))

    resp = _signed_in(console).post("/manage/api/pull", json={}, headers={"X-CSRF-Token": "t"})

    body = resp.get_json()
    assert calls == ["stop", "token", "clear", "start"]
    assert "Clear service logs" in [s["name"] for s in body["steps"]]


def test_pull_with_the_option_off_does_not_clear(console, registry, monkeypatch):
    calls: list[str] = []
    _hook_order(console, monkeypatch, calls)
    monkeypatch.setattr(console, "_git", lambda args, rp=None, timeout=60: (False, "offline"))
    monkeypatch.setattr(console, "_self_update_manage", lambda: (True, "unchanged", False))

    _signed_in(console).post("/manage/api/pull", json={"clear_logs": False}, headers={"X-CSRF-Token": "t"})

    assert "clear" not in calls


def test_rollback_passes_the_option_through(console, registry, monkeypatch):
    seen = {}
    monkeypatch.setattr(console, "git_validate_commit", lambda h: True)

    def fake_deploy(action, target, user, ip, clear_logs=False):
        seen["clear_logs"] = clear_logs
        return {"status": "success", "steps": []}

    monkeypatch.setattr(console, "deploy_sequence", fake_deploy)
    client = _signed_in(console)

    client.post("/manage/api/rollback", json={"commit": "abc123"}, headers={"X-CSRF-Token": "t"})
    assert seen["clear_logs"] is True
    client.post(
        "/manage/api/rollback", json={"commit": "abc123", "clear_logs": False}, headers={"X-CSRF-Token": "t"}
    )
    assert seen["clear_logs"] is False


def test_dashboard_offers_the_option_checked_by_default(console):
    html = _signed_in(console).get("/manage").get_data(as_text=True)

    assert 'id="opt-clear-logs"' in html
    tag = html[html.index('id="opt-clear-logs"') - 40 : html.index('id="opt-clear-logs"') + 40]
    assert "checked" in tag
