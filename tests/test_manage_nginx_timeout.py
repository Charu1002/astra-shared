"""The management console raises nginx's proxy_read_timeout for the app.

Servers configured from ToolConfig/nginx_*.conf had no timeout on the app
location, so nginx cut every request off at its 60s default and showed a 504
while the app was still working. fix_nginx_app_timeout() sets 300s on the
location(s) that proxy to the app and changes nothing else in the file; the
console is served through the same nginx, so a bad edit must never survive.

nginx.exe is replaced by a recorder here, except in the last test, which runs a
real nginx when NGINX_TEST_EXE points at one.
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
MANAGE_SRC = REPO / "manage" / "manage_server.py"
TOOLCONFIGS = [REPO / "ToolConfig" / "nginx_tetcos.conf", REPO / "ToolConfig" / "nginx_others.conf"]
TIMEOUT_LINE = "proxy_read_timeout 300s;"


@pytest.fixture
def console(monkeypatch):
    """manage_server bound to a throwaway install whose nginx lives in <root>/nginx."""
    root = Path(tempfile.mkdtemp(prefix="mgr_nginx_"))
    manage = root / "manage"
    manage.mkdir()
    ui = root / "ui"
    (ui / ".git").mkdir(parents=True)
    (root / "nginx" / "conf").mkdir(parents=True)
    shutil.copy2(MANAGE_SRC, manage / "manage_server.py")
    shutil.copytree(MANAGE_SRC.parent / "templates", manage / "templates", dirs_exist_ok=True)
    (manage / "manage_config.json").write_text(
        json.dumps(
            {
                "repo_path": str(ui),
                "git_branch": "main",
                "service_name": "netsim-astra",
                "health_url": "http://127.0.0.1:8000/",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("MANAGE_SECRET", "test-secret")
    monkeypatch.setenv("MANAGE_KC_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("NGINX_DIR", str(root / "nginx"))
    monkeypatch.delenv("MANAGE_DEV_BYPASS", raising=False)

    name = f"ms_nginx_{root.name}"
    spec = importlib.util.spec_from_file_location(name, manage / "manage_server.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)

    yield module

    sys.modules.pop(name, None)
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def nginx(console, monkeypatch):
    """Recorder for nginx.exe calls; set results["-t"] / results["-s reload"] to fail one."""
    calls: list[str] = []
    results: dict = {}

    def run(*args):
        key = " ".join(args)
        calls.append(key)
        return results.get(key, (True, f"nginx {key} ok"))

    monkeypatch.setattr(console, "_run_nginx", run)
    return {"calls": calls, "results": results, "conf": console.NGINX_CONF}


def _without_timeout(text: str) -> str:
    """A ToolConfig file as it was before 27 Sep 2026 (no app timeout)."""
    kept = [ln for ln in text.splitlines(keepends=True) if TIMEOUT_LINE not in ln]
    assert len(kept) == len(text.splitlines()) - 1, "expected exactly one app timeout line"
    return "".join(kept)


def _changed_lines(before: str, after: str) -> list[str]:
    import difflib

    return [
        ln for ln in difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=0)
        if ln[:1] in "+-" and not ln.startswith(("+++", "---"))
    ]


# ── Parsing and editing ───────────────────────────────────────────────────────


@pytest.mark.parametrize("path", TOOLCONFIGS, ids=lambda p: p.name)
def test_repo_nginx_configs_give_the_app_300s(console, path):
    """The files servers are set up from must not regress to nginx's 60s default."""
    new_text, changes = console.nginx_with_app_timeout(path.read_text(encoding="utf-8"))
    assert changes == []


@pytest.mark.parametrize("path", TOOLCONFIGS, ids=lambda p: p.name)
def test_old_server_config_gets_exactly_one_line(console, path):
    raw = path.read_bytes().decode("utf-8")
    text = _without_timeout(raw.replace("\r\n", "\n")).replace("\n", "\r\n")

    new_text, changes = console.nginx_with_app_timeout(text)

    assert len(changes) == 1 and "location /" in changes[0] and "60s from nginx default" in changes[0]
    assert _changed_lines(text, new_text) == [f"+            {TIMEOUT_LINE}"]
    assert "\r\n" in new_text and "\n" not in new_text.replace("\r\n", "")
    # /manage keeps its own 90s -- it proxies to the console, not the app.
    assert "proxy_read_timeout    90s;" in new_text


def test_only_app_locations_are_touched(console):
    text = (
        "http {\n"
        "  server { listen 80; location / { return 301 https://$host$request_uri; } }\n"
        "  server {\n"
        "    location ^~ /auth/ { proxy_pass http://127.0.0.1:8080; }\n"
        "    location /manage {\n"
        "        proxy_pass http://127.0.0.1:8500;\n"
        "        proxy_read_timeout 90s;\n"
        "    }\n"
        "    location / {\n"
        "        proxy_pass http://localhost:8000/;\n"
        "    }\n"
        "  }\n"
        "}\n"
    )
    new_text, changes = console.nginx_with_app_timeout(text)

    assert len(changes) == 1
    assert _changed_lines(text, new_text) == [f"+        {TIMEOUT_LINE}"]


def test_a_low_value_on_the_location_is_replaced_in_place(console):
    text = "server {\n  location / {\n    proxy_pass http://127.0.0.1:8000;\n    proxy_read_timeout    60s;  # old\n  }\n}\n"
    new_text, _ = console.nginx_with_app_timeout(text)
    assert _changed_lines(text, new_text) == [
        "-    proxy_read_timeout    60s;  # old",
        "+    proxy_read_timeout    300s;  # old",
    ]


@pytest.mark.parametrize("value", ["300s", "300", "5m", "10m", "1h"])
def test_a_location_already_at_300s_or_more_is_left_alone(console, value):
    text = f"server {{ location / {{ proxy_pass http://127.0.0.1:8000; proxy_read_timeout {value}; }} }}"
    assert console.nginx_with_app_timeout(text) == (text, [])


def test_a_server_level_value_is_inherited(console):
    high = "server { proxy_read_timeout 600s; location / { proxy_pass http://127.0.0.1:8000; } }"
    assert console.nginx_with_app_timeout(high)[1] == []

    low = "http { proxy_read_timeout 30s; server { location / {\n  proxy_pass http://127.0.0.1:8000;\n} } }"
    new_text, changes = console.nginx_with_app_timeout(low)
    assert "30s from http" in changes[0]
    assert f"  {TIMEOUT_LINE}" in new_text


def test_a_one_line_block_gets_the_directive_inside_its_braces(console):
    text = "server { location / { proxy_pass http://127.0.0.1:8000; } }\n"
    new_text, _ = console.nginx_with_app_timeout(text)
    assert new_text == f"server {{ location / {{ proxy_pass http://127.0.0.1:8000; {TIMEOUT_LINE} }} }}\n"


def test_braces_in_quotes_comments_and_variables_do_not_confuse_the_parser(console):
    text = (
        "server {\n"
        "  # location / { proxy_pass http://127.0.0.1:8000; }\n"
        '  add_header X-Test "a { b } c" always;\n'
        "  set $u ${host}x;\n"
        "  location / {\n"
        "    proxy_pass http://127.0.0.1:8000;\n"
        "  }\n"
        "}\n"
    )
    new_text, changes = console.nginx_with_app_timeout(text)
    assert len(changes) == 1 and "(line 5)" in changes[0]
    assert _changed_lines(text, new_text) == [f"+    {TIMEOUT_LINE}"]


@pytest.mark.parametrize(
    "text, reason",
    [
        ("server { location / { proxy_pass http://127.0.0.1:9999; } }", "proxies to 127.0.0.1:8000"),
        ("server { include conf.d/*.conf; }", "included file"),
        ("server { location / { proxy_pass http://127.0.0.1:8000; }", "never closed"),
        ("server { location / { proxy_pass http://127.0.0.1:8000; } } }", "unbalanced"),
        ('server { add_header X "open; }', "unterminated quote"),
    ],
)
def test_a_file_it_cannot_edit_safely_is_refused(console, text, reason):
    with pytest.raises(ValueError, match=reason):
        console.nginx_with_app_timeout(text)


def test_an_edit_that_did_not_land_is_caught_before_writing(console, monkeypatch):
    """The re-parse of the edited text must actually be checked, not just done."""
    text = "server { location / { proxy_pass http://127.0.0.1:8000; } }"
    real_parse = console._nginx_parse
    monkeypatch.setattr(console, "_nginx_parse", lambda _t: real_parse(text))  # edit "lost"
    with pytest.raises(ValueError, match="internal check failed"):
        console.nginx_with_app_timeout(text)


def test_an_unreadable_value_is_replaced(console):
    text = "server { location / { proxy_pass http://127.0.0.1:8000; proxy_read_timeout lots; } }"
    new_text, changes = console.nginx_with_app_timeout(text)
    assert "unreadable" in changes[0] and "proxy_read_timeout 300s;" in new_text


@pytest.mark.parametrize(
    "value, seconds",
    [("300", 300), ("300s", 300), ("5m", 300), ("1m30s", 90), ("500ms", 0.5), ("1h", 3600), ("abc", None), ("", None), ("5x", None)],
)
def test_nginx_time_values(console, value, seconds):
    assert console._nginx_time_s(value) == seconds


# ── Apply: back up, write, nginx -t, reload, restore on failure ───────────────


def _write_old_config(conf: Path, bom: bool = False) -> bytes:
    text = _without_timeout(TOOLCONFIGS[0].read_bytes().decode("utf-8").replace("\r\n", "\n"))
    raw = (b"\xef\xbb\xbf" if bom else b"") + text.replace("\n", "\r\n").encode("utf-8")
    conf.write_bytes(raw)
    return raw


def _backups(conf: Path) -> list[Path]:
    return sorted(conf.parent.glob("nginx.conf.bak-*"))


def test_fix_backs_up_writes_tests_then_reloads(console, nginx):
    original = _write_old_config(nginx["conf"], bom=True)

    ok, steps, message = console.fix_nginx_app_timeout()

    assert ok, steps
    assert nginx["calls"] == ["-t", "-s reload"]
    assert [s["name"] for s in steps] == [
        "Read nginx.conf", "Back up nginx.conf", "Write nginx.conf", "Test config (nginx -t)", "Reload nginx",
    ]
    [backup] = _backups(nginx["conf"])
    assert backup.read_bytes() == original
    new = nginx["conf"].read_bytes()
    assert new.startswith(b"\xef\xbb\xbf"), "BOM must be kept"
    assert _changed_lines(original.decode("utf-8-sig"), new.decode("utf-8-sig")) == [f"+            {TIMEOUT_LINE}"]
    assert console.nginx_timeout_status()["state"] == "ok"
    assert list(nginx["conf"].parent.glob("nginx.conf.new-*")) == []


def test_a_config_nginx_rejects_is_restored_and_not_reloaded(console, nginx):
    original = _write_old_config(nginx["conf"])
    nginx["results"]["-t"] = (False, 'nginx: [emerg] unknown directive "x" in conf/nginx.conf:12')

    ok, steps, message = console.fix_nginx_app_timeout()

    assert not ok
    assert nginx["calls"] == ["-t"], "must never reload a config nginx -t rejected"
    assert nginx["conf"].read_bytes() == original
    assert "restored" in message and "unknown directive" in message
    assert steps[-1]["name"] == "Test config (nginx -t)" and not steps[-1]["success"]


def test_a_failed_reload_restores_the_original(console, nginx):
    original = _write_old_config(nginx["conf"])
    nginx["results"]["-s reload"] = (False, "nginx: [error] OpenEvent(...) failed")

    ok, _, message = console.fix_nginx_app_timeout()

    assert not ok and "restored" in message
    assert nginx["conf"].read_bytes() == original


def test_nothing_to_do_touches_nothing(console, nginx):
    nginx["conf"].write_bytes(TOOLCONFIGS[0].read_bytes())

    ok, steps, message = console.fix_nginx_app_timeout()

    assert ok and "nothing changed" in message
    assert nginx["calls"] == [] and _backups(nginx["conf"]) == []


def test_a_file_it_cannot_parse_is_not_touched(console, nginx):
    nginx["conf"].write_text("server { location / { proxy_pass http://127.0.0.1:8000; }", encoding="utf-8")
    before = nginx["conf"].read_bytes()

    ok, _, message = console.fix_nginx_app_timeout()

    assert not ok and "by hand" in message
    assert nginx["calls"] == [] and _backups(nginx["conf"]) == []
    assert nginx["conf"].read_bytes() == before


def test_missing_nginx_conf_is_reported(console, nginx):
    ok, _, message = console.fix_nginx_app_timeout()
    assert not ok and "nginx.conf not found" in message
    assert console.nginx_timeout_status()["state"] == "error"


def test_status_reports_the_effective_timeout(console, nginx):
    _write_old_config(nginx["conf"])
    status = console.nginx_timeout_status()
    assert status["state"] == "needs_fix"
    assert status["locations"] == [{"location": "/", "line": status["locations"][0]["line"], "timeout_s": 60.0, "source": "nginx default"}]


# ── Routes ────────────────────────────────────────────────────────────────────


def _signed_in(module):
    client = module.APP.test_client()
    with client.session_transaction() as sess:
        sess["user"] = {"username": "admin", "sub": "admin-sub", "roles": ["deploy-admin"]}
        sess["csrf_token"] = "t"
        sess["auth_time"] = time.time()
    return client


def test_fix_route_applies_and_audits(console, nginx, monkeypatch):
    _write_old_config(nginx["conf"])
    audits: list[dict] = []
    monkeypatch.setattr(console, "write_audit_log", lambda **kw: audits.append(kw))
    monkeypatch.setattr(console, "git_current_head", lambda rp=None: "a" * 40)
    client = _signed_in(console)

    assert client.get("/manage/api/nginx").get_json()["state"] == "needs_fix"
    body = client.post("/manage/api/nginx/fix-timeout", headers={"X-CSRF-Token": "t"}).get_json()

    assert body["status"] == "success", body
    assert [a["action"] for a in audits] == ["nginx-timeout"] and audits[0]["result"] == "success"
    assert client.get("/manage/api/nginx").get_json()["state"] == "ok"
    assert not console.LOCK_FILE.exists()


def test_fix_route_waits_for_a_running_deploy(console, nginx):
    _write_old_config(nginx["conf"])
    console.LOCK_FILE.write_text("1")
    try:
        resp = _signed_in(console).post("/manage/api/nginx/fix-timeout", headers={"X-CSRF-Token": "t"})
    finally:
        console.LOCK_FILE.unlink(missing_ok=True)
    assert resp.status_code == 409
    assert nginx["calls"] == []


def test_fix_route_needs_csrf_and_admin(console, nginx):
    _write_old_config(nginx["conf"])
    assert _signed_in(console).post("/manage/api/nginx/fix-timeout").status_code == 403
    anon = console.APP.test_client().post("/manage/api/nginx/fix-timeout", headers={"X-CSRF-Token": "t"})
    assert anon.status_code in (302, 403)
    assert nginx["calls"] == []


def test_dashboard_has_the_nginx_card(console):
    html = _signed_in(console).get("/manage").get_data(as_text=True)
    assert 'id="btn-nginx-timeout"' in html and 'id="nginx-badge"' in html


# ── Real nginx (opt-in) ───────────────────────────────────────────────────────


def _real_nginx(console, conf_text: str):
    """Copy the nginx in NGINX_TEST_EXE into the console's NGINX_DIR and start it."""
    src = Path(os.environ["NGINX_TEST_EXE"]).parent
    ngx = Path(console.NGINX_DIR)
    shutil.rmtree(ngx)
    shutil.copytree(src, ngx)
    console.NGINX_CONF.write_text(conf_text.replace("\n", "\r\n"), encoding="utf-8")
    master = subprocess.Popen([str(ngx / "nginx.exe")], cwd=str(ngx))
    for _ in range(50):
        if (ngx / "logs" / "nginx.pid").exists():
            break
        time.sleep(0.1)
    return ngx, master


def _stop_real_nginx(ngx, master):
    # `nginx -s` parses nginx.conf before signalling, so it cannot stop a
    # master while the file is broken; put a valid one back first.
    (ngx / "conf" / "nginx.conf").write_text(_real_conf(), encoding="utf-8")
    subprocess.run([str(ngx / "nginx.exe"), "-s", "stop"], cwd=str(ngx), capture_output=True)
    master.wait(timeout=20)


def _real_conf(extra: str = "") -> str:
    port = 18000 + os.getpid() % 1000
    return (
        "worker_processes 1;\nerror_log logs/error.log notice;\nevents { worker_connections 64; }\nhttp {\n"
        f"    server {{\n        listen 127.0.0.1:{port};\n{extra}"
        "        location / {\n            proxy_pass http://127.0.0.1:8000;\n\n"
        "            proxy_set_header Host $host;\n        }\n"
        "        location /manage {\n            proxy_pass http://127.0.0.1:8500;\n"
        "            proxy_read_timeout    90s;\n        }\n    }\n}\n"
    )


def _error_log(ngx: Path) -> str:
    return (ngx / "logs" / "error.log").read_text(encoding="utf-8", errors="replace")


needs_real_nginx = pytest.mark.skipif(
    not os.environ.get("NGINX_TEST_EXE"), reason="set NGINX_TEST_EXE to a nginx.exe to run"
)


@needs_real_nginx
def test_real_nginx_accepts_the_edit_and_reloads(console):
    """Runs nginx for real: `nginx -t` on the edited file, then a live reload."""
    ngx, master = _real_nginx(console, _real_conf())
    try:
        ok, steps, message = console.fix_nginx_app_timeout()
        assert ok, steps
        assert console.nginx_timeout_status()["state"] == "ok"
        for _ in range(50):
            if "reconfiguring" in _error_log(ngx):
                break
            time.sleep(0.1)
        assert "reconfiguring" in _error_log(ngx), "the running nginx never picked up the new config"
        assert master.poll() is None, "nginx must still be running after the reload"
    finally:
        _stop_real_nginx(ngx, master)


@needs_real_nginx
def test_real_nginx_rejecting_the_file_restores_it_and_keeps_serving(console):
    """A config nginx -t rejects (here: a bad directive elsewhere) is never reloaded."""
    ngx, master = _real_nginx(console, _real_conf())
    try:
        broken = _real_conf("        not_a_directive on;\n").replace("\n", "\r\n").encode("utf-8")
        console.NGINX_CONF.write_bytes(broken)

        ok, steps, message = console.fix_nginx_app_timeout()

        assert not ok and "restored" in message and "not_a_directive" in message
        assert console.NGINX_CONF.read_bytes() == broken
        time.sleep(0.5)
        assert "reconfiguring" not in _error_log(ngx)
        assert master.poll() is None
    finally:
        _stop_real_nginx(ngx, master)
