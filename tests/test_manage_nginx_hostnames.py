"""The /manage/nginx page: the app's hostnames, and a read-only nginx.conf.

One install can serve several customers, each on its own subdomain. Adding one
is a name in server_name -- in the server block(s) that proxy to the app and in
the http->https redirect that serves only those names. Nothing else in the file
may change, other sites' blocks (Keycloak's auth.*, a catch-all redirect) are
never touched, and the console's own hostname can never be removed.

nginx.exe is replaced by the recorder from test_manage_nginx_timeout.
"""

import pytest

from tests.test_manage_nginx_timeout import (  # noqa: F401  (fixtures)
    TOOLCONFIGS,
    _backups,
    _changed_lines,
    _signed_in,
)

pytest_plugins = ("tests.test_manage_nginx_timeout",)

TETCOS, OTHERS = TOOLCONFIGS
NEW = "acme.netsim-astra.com"


def _crlf(path):
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n").replace("\n", "\r\n")


# ── Which blocks are in scope ─────────────────────────────────────────────────


def test_customer_config_lists_its_names_and_both_blocks(console, nginx):
    nginx["conf"].write_bytes(OTHERS.read_bytes())

    status = console.nginx_hostnames_status()

    assert status["state"] == "ok", status["message"]
    assert status["hostnames"] == ["rakuten.netsim-astra.com", "www.rakuten.netsim-astra.com"]
    assert [(b["listen"], b["app"]) for b in status["blocks"]] == [("443 ssl", True), ("80", False)]


def test_tetcos_config_leaves_auth_and_the_catch_all_redirect_out(console, nginx):
    nginx["conf"].write_bytes(TETCOS.read_bytes())

    status = console.nginx_hostnames_status()

    assert status["hostnames"] == ["tetcos.netsim-astra.com", "www.tetcos.netsim-astra.com"]
    assert [b["app"] for b in status["blocks"]] == [True]


# ── Editing ───────────────────────────────────────────────────────────────────


def test_add_changes_only_the_server_name_lines_of_the_customer_config(console):
    text = _crlf(OTHERS)

    new_text, changes = console.nginx_with_hostname(text, NEW, add=True)

    assert len(changes) == 2
    diff = _changed_lines(text, new_text)
    assert sorted(diff) == sorted(
        ["-        server_name rakuten.netsim-astra.com www.rakuten.netsim-astra.com;"] * 2
        + [f"+        server_name rakuten.netsim-astra.com www.rakuten.netsim-astra.com {NEW};"] * 2
    )
    assert "\n" not in new_text.replace("\r\n", ""), "CRLF line endings must be kept"


def test_add_on_tetcos_touches_only_the_app_block(console):
    text = TETCOS.read_text(encoding="utf-8")

    new_text, changes = console.nginx_with_hostname(text, NEW, add=True)

    assert len(changes) == 1
    assert _changed_lines(text, new_text) == [
        "-        server_name tetcos.netsim-astra.com www.tetcos.netsim-astra.com;",
        f"+        server_name tetcos.netsim-astra.com www.tetcos.netsim-astra.com {NEW};",
    ]


def test_remove_takes_the_name_out_of_every_block(console):
    text, _ = console.nginx_with_hostname(OTHERS.read_text(encoding="utf-8"), NEW, add=True)

    new_text, changes = console.nginx_with_hostname(text, NEW, add=False)

    assert len(changes) == 2
    assert new_text == OTHERS.read_text(encoding="utf-8")


def test_add_twice_and_remove_absent_change_nothing(console):
    text = OTHERS.read_text(encoding="utf-8")
    assert console.nginx_with_hostname(text, "rakuten.netsim-astra.com", add=True) == (text, [])
    assert console.nginx_with_hostname(text, NEW, add=False) == (text, [])


def test_the_last_name_of_a_block_cannot_be_removed(console):
    text = (
        "http { server { listen 443 ssl; server_name only.example.com;\n"
        "  location / { proxy_pass http://127.0.0.1:8000; } } }\n"
    )
    with pytest.raises(ValueError, match="only name"):
        console.nginx_with_hostname(text, "only.example.com", add=False)


def test_other_server_name_arguments_are_kept_verbatim(console):
    text = (
        "http {\n"
        "  server {\n"
        '    server_name a.example.com "~^www\\.(?<d>.+)$"\n'
        "                b.example.com;  # two lines\n"
        "    location / { proxy_pass http://127.0.0.1:8000; }\n"
        "  }\n"
        "}\n"
    )

    new_text, _ = console.nginx_with_hostname(text, "c.example.com", add=True)

    assert (
        'server_name a.example.com "~^www\\.(?<d>.+)$"\n'
        "                b.example.com c.example.com;  # two lines"
    ) in new_text


def test_a_mixed_block_is_not_in_scope(console):
    text = (
        "http {\n"
        "  server { listen 80; server_name a.example.com other.example.com; return 301 https://$host; }\n"
        "  server { listen 443 ssl; server_name a.example.com;\n"
        "    location / { proxy_pass http://127.0.0.1:8000; } }\n"
        "}\n"
    )

    new_text, changes = console.nginx_with_hostname(text, "b.example.com", add=True)

    assert len(changes) == 1
    assert "server_name a.example.com other.example.com;" in new_text


def test_a_config_without_an_app_block_is_refused(console):
    with pytest.raises(ValueError, match="no server block"):
        console.nginx_with_hostname("http { server { server_name a.b; } }", NEW, add=True)


@pytest.mark.parametrize(
    "bad",
    ["", "acme", "*.netsim-astra.com", "acme.netsim-astra.com:443", "a_b.com", "-a.com", "a-.com",
     "a.com;", "a.com b.com", "a..com", "~^x$", "a." + "b" * 64 + ".com"],
)
def test_invalid_hostnames_are_refused(console, nginx, bad):
    nginx["conf"].write_bytes(OTHERS.read_bytes())

    ok, steps, message = console.change_nginx_hostname(bad, True, {"rakuten.netsim-astra.com"})

    assert not ok and steps[0]["name"] == "Check hostname"
    assert nginx["calls"] == []
    assert nginx["conf"].read_bytes() == OTHERS.read_bytes()


def test_upper_case_and_spaces_are_normalised(console, nginx):
    nginx["conf"].write_bytes(OTHERS.read_bytes())

    ok, _, _ = console.change_nginx_hostname("  ACME.NetSim-Astra.com ", True, set())

    assert ok
    assert NEW in console.nginx_hostnames_status()["hostnames"]


# ── Applying: back up, nginx -t, reload, restore ──────────────────────────────


def test_add_backs_up_tests_and_reloads(console, nginx):
    nginx["conf"].write_bytes(OTHERS.read_bytes())

    ok, steps, message = console.change_nginx_hostname(NEW, True, {"rakuten.netsim-astra.com"})

    assert ok, steps
    assert nginx["calls"] == ["-t", "-s reload"]
    assert [s["name"] for s in steps] == [
        "Read nginx.conf", "Back up nginx.conf", "Write nginx.conf", "Test config (nginx -t)", "Reload nginx",
    ]
    [backup] = _backups(nginx["conf"])
    assert backup.read_bytes() == OTHERS.read_bytes()
    assert NEW in console.nginx_hostnames_status()["hostnames"]


def test_a_rejected_config_is_restored(console, nginx):
    nginx["conf"].write_bytes(OTHERS.read_bytes())
    nginx["results"]["-t"] = (False, "nginx: [emerg] could not build server_names_hash")

    ok, steps, message = console.change_nginx_hostname(NEW, True, set())

    assert not ok and "restored" in message
    assert nginx["calls"] == ["-t"]
    assert nginx["conf"].read_bytes() == OTHERS.read_bytes()


def test_the_hostname_this_page_is_open_on_cannot_be_removed(console, nginx):
    nginx["conf"].write_bytes(OTHERS.read_bytes())

    ok, _, message = console.change_nginx_hostname("Rakuten.netsim-astra.com", False, {"rakuten.netsim-astra.com"})

    assert not ok and "this page is open on" in message
    assert nginx["calls"] == []


def test_nothing_to_do_touches_nothing(console, nginx):
    nginx["conf"].write_bytes(OTHERS.read_bytes())

    ok, _, message = console.change_nginx_hostname("rakuten.netsim-astra.com", True, set())

    assert ok and "nothing changed" in message
    assert nginx["calls"] == [] and _backups(nginx["conf"]) == []


def test_the_timeout_fix_still_uses_the_same_steps(console, nginx):
    text = OTHERS.read_text(encoding="utf-8").replace("proxy_read_timeout 300s;", "")
    nginx["conf"].write_text(text, encoding="utf-8")

    ok, steps, _ = console.fix_nginx_app_timeout()

    assert ok
    assert [s["name"] for s in steps][1:] == [
        "Back up nginx.conf", "Write nginx.conf", "Test config (nginx -t)", "Reload nginx",
    ]


# ── HTTP ──────────────────────────────────────────────────────────────────────


def test_page_renders_and_dashboard_links_to_it(console, nginx):
    client = _signed_in(console)
    html = client.get("/manage/nginx").get_data(as_text=True)
    assert "/static/manage/nginx.js" in html
    assert 'href="/manage/nginx"' in client.get("/manage").get_data(as_text=True)


def test_conf_view_returns_the_file(console, nginx):
    nginx["conf"].write_bytes(OTHERS.read_bytes())

    body = _signed_in(console).get("/manage/api/nginx/page").get_json()["conf"]

    assert body["text"] == OTHERS.read_bytes().decode("utf-8-sig")
    assert not body["truncated"] and body["message"] == ""


def test_conf_view_is_capped(console, nginx, monkeypatch):
    monkeypatch.setattr(console, "NGINX_VIEW_MAX_BYTES", 100)
    nginx["conf"].write_bytes(OTHERS.read_bytes())

    body = _signed_in(console).get("/manage/api/nginx/page").get_json()["conf"]

    assert body["truncated"] and len(body["text"]) <= 100


def test_hostnames_api_reports_the_current_host(console, nginx):
    nginx["conf"].write_bytes(OTHERS.read_bytes())

    body = _signed_in(console).get("/manage/api/nginx/page").get_json()

    assert body["current_hosts"] == ["localhost"]
    assert body["hostnames"]["hostnames"][0] == "rakuten.netsim-astra.com"


def test_add_over_http(console, nginx, monkeypatch):
    nginx["conf"].write_bytes(OTHERS.read_bytes())
    audit = []
    monkeypatch.setattr(console, "write_audit_log", lambda **kw: audit.append(kw))

    body = _signed_in(console).post(
        "/manage/api/nginx/hostnames", json={"action": "add", "name": NEW}, headers={"X-CSRF-Token": "t"}
    ).get_json()

    assert body["status"] == "success", body
    assert audit[0]["action"] == "nginx-hostname-add" and NEW in audit[0]["output_tail"]
    assert not console.LOCK_FILE.exists()


def test_the_open_hostname_is_protected_over_http(console, nginx):
    nginx["conf"].write_bytes(OTHERS.read_bytes())
    base = "https://rakuten.netsim-astra.com"
    client = console.APP.test_client()
    with client.session_transaction(base_url=base) as sess:
        sess["user"] = {"username": "admin", "sub": "admin-sub", "roles": ["deploy-admin"]}
        sess["csrf_token"] = "t"
        sess["auth_time"] = __import__("time").time()

    body = client.post(
        "/manage/api/nginx/hostnames",
        json={"action": "remove", "name": "rakuten.netsim-astra.com"},
        headers={"X-CSRF-Token": "t"},
        base_url=base,
    ).get_json()

    assert body["status"] == "error" and "this page is open on" in body["message"]
    assert nginx["calls"] == []


@pytest.mark.parametrize("payload", [{"name": NEW}, {"action": "rename", "name": NEW}, None])
def test_a_bad_action_is_refused(console, nginx, payload):
    resp = _signed_in(console).post("/manage/api/nginx/hostnames", json=payload, headers={"X-CSRF-Token": "t"})
    assert resp.status_code == 400
    assert not console.LOCK_FILE.exists()


def test_a_running_deploy_blocks_the_edit(console, nginx):
    nginx["conf"].write_bytes(OTHERS.read_bytes())
    console.LOCK_FILE.write_text("1")
    try:
        resp = _signed_in(console).post(
            "/manage/api/nginx/hostnames", json={"action": "add", "name": NEW}, headers={"X-CSRF-Token": "t"}
        )
    finally:
        console.LOCK_FILE.unlink()

    assert resp.status_code == 409
    assert nginx["conf"].read_bytes() == OTHERS.read_bytes()


def test_csrf_and_admin_are_required(console, nginx):
    assert _signed_in(console).post("/manage/api/nginx/hostnames", json={"action": "add", "name": NEW}).status_code == 403
    anon = console.APP.test_client()
    assert anon.post(
        "/manage/api/nginx/hostnames", json={"action": "add", "name": NEW}, headers={"X-CSRF-Token": "t"}
    ).status_code in (302, 401, 403)
    assert anon.get("/manage/api/nginx/page").status_code in (302, 401, 403)


# ── Review rev1 ───────────────────────────────────────────────────────────────

APP_LOC = "    location / { proxy_pass http://127.0.0.1:8000; }\n"


def _app_server(server_names: str, extra: str = "") -> str:
    return f"  server {{\n    listen 443 ssl;\n{server_names}{extra}{APP_LOC}  }}\n"


def test_every_server_name_directive_counts(console, nginx):
    text = "http {\n" + _app_server("    server_name a.example.com;\n    server_name b.example.com;\n") + "}\n"
    nginx["conf"].write_text(text, encoding="utf-8")

    assert console.nginx_hostnames_status()["hostnames"] == ["a.example.com", "b.example.com"]
    assert console.nginx_with_hostname(text, "b.example.com", add=True) == (text, [])

    # b is all its directive holds: the directive goes, a's is untouched.
    removed, changes = console.nginx_with_hostname(text, "b.example.com", add=False)
    assert len(changes) == 1
    assert "server_name a.example.com;" in removed and "b.example.com" not in removed

    # a is not the block's only name.
    removed_a, _ = console.nginx_with_hostname(text, "a.example.com", add=False)
    assert "a.example.com" not in removed_a and "server_name b.example.com;" in removed_a


def test_the_last_name_check_counts_every_directive(console):
    text = "http {\n" + _app_server("    server_name a.example.com;\n    server_name a.example.com;\n") + "}\n"
    with pytest.raises(ValueError, match="only name"):
        console.nginx_with_hostname(text, "a.example.com", add=False)


def test_a_name_another_site_serves_is_refused(console):
    text = (
        "http {\n"
        + _app_server("    server_name app.example.com;\n")
        + "  server { listen 443 ssl; server_name Grafana.example.com docs.example.com;\n"
        + "    location / { proxy_pass http://127.0.0.1:3000; } }\n"
        + "}\n"
    )
    with pytest.raises(ValueError, match="does not manage"):
        console.nginx_with_hostname(text, "grafana.example.com", add=True)


def test_nginx_t_warnings_are_shown(console, nginx):
    nginx["conf"].write_bytes(OTHERS.read_bytes())
    nginx["results"]["-t"] = (
        True,
        'nginx: [warn] conflicting server name "x" on 0.0.0.0:443, ignored\n'
        "nginx: configuration file conf/nginx.conf test is successful",
    )

    ok, steps, message = console.change_nginx_hostname(NEW, True, set())

    assert ok
    test_step = next(s for s in steps if s["name"] == "Test config (nginx -t)")
    assert "[warn] conflicting server name" in test_step["message"]
    assert "nginx warned" in message


def test_a_client_sent_forwarded_host_cannot_bypass_the_guard(console, nginx):
    nginx["conf"].write_bytes(OTHERS.read_bytes())
    base = "https://rakuten.netsim-astra.com"
    client = console.APP.test_client()
    with client.session_transaction(base_url=base) as sess:
        sess["user"] = {"username": "admin", "sub": "admin-sub", "roles": ["deploy-admin"]}
        sess["csrf_token"] = "t"
        sess["auth_time"] = __import__("time").time()

    body = client.post(
        "/manage/api/nginx/hostnames",
        json={"action": "remove", "name": "rakuten.netsim-astra.com"},
        headers={"X-CSRF-Token": "t", "X-Forwarded-Host": "evil.example.com"},
        base_url=base,
    ).get_json()

    assert body["status"] == "error" and "this page is open on" in body["message"]
    assert nginx["calls"] == []


@pytest.mark.parametrize("path", TOOLCONFIGS, ids=lambda p: p.name)
def test_repo_configs_send_the_real_host_to_manage(console, path):
    root = console._nginx_parse(path.read_text(encoding="utf-8"))
    manage = [
        b for srv in console._server_blocks(root) for b in srv["blocks"]
        if b["name"] == "location" and b["args"] == ["/manage"]
    ]
    assert manage
    for loc in manage:
        headers = {tuple(d["args"][:2]) for d in loc["directives"] if d["name"] == "proxy_set_header"}
        assert ("X-Forwarded-Host", "$host") in headers


def test_comments_inside_server_name_survive_edits(console):
    text = "http {\n" + _app_server("    server_name a.example.com  # primary\n                b.example.com;\n") + "}\n"

    added, _ = console.nginx_with_hostname(text, "c.example.com", add=True)
    removed, _ = console.nginx_with_hostname(text, "b.example.com", add=False)

    assert "# primary" in added and "b.example.com c.example.com;" in added
    assert "# primary" in removed and "b.example.com" not in removed


def test_catch_all_names_do_not_pull_a_default_server_into_scope(console, nginx):
    text = (
        "http {\n"
        + _app_server("    server_name app.example.com _;\n")
        + "  server { listen 80 default_server; server_name _; return 444; }\n"
        + "}\n"
    )
    nginx["conf"].write_text(text, encoding="utf-8")

    status = console.nginx_hostnames_status()
    new_text, changes = console.nginx_with_hostname(text, "b.example.com", add=True)

    assert status["hostnames"] == ["app.example.com"] and status["patterns"] == ["_"]
    assert len(status["blocks"]) == 1 and len(changes) == 1
    assert "server_name _; return 444;" in new_text


def test_backups_are_unique_and_pruned(console, nginx, monkeypatch):
    monkeypatch.setattr(console, "NGINX_BACKUPS_KEPT", 3)
    nginx["conf"].write_bytes(OTHERS.read_bytes())
    for i in range(5):
        assert console.change_nginx_hostname(f"c{i}.netsim-astra.com", True, set())[0]

    backups = _backups(nginx["conf"])
    assert len(backups) == 3
    # The newest backup is the file as it was before the last edit.
    assert backups[-1].read_text(encoding="utf-8").count("c3.netsim-astra.com") == 2
    assert "c4.netsim-astra.com" not in backups[-1].read_text(encoding="utf-8")


def test_post_returns_the_fresh_page_state(console, nginx):
    nginx["conf"].write_bytes(OTHERS.read_bytes())

    body = _signed_in(console).post(
        "/manage/api/nginx/hostnames", json={"action": "add", "name": NEW}, headers={"X-CSRF-Token": "t"}
    ).get_json()

    assert NEW in body["page"]["hostnames"]["hostnames"]
    assert NEW in body["page"]["conf"]["text"]


def test_page_names_the_keycloak_to_configure(console, nginx):
    html = _signed_in(console).get("/manage/nginx").get_data(as_text=True)
    assert console.KEYCLOAK_BASE in html and console.KC_REALM in html
    assert "heatmap-web" in html and "manage-server" in html


# ── Both kinds of server: deploy.ps1 output, Keycloak on the app's host ───────

# What deploy.ps1 (astra-integration, step 7) writes for any SERVER_TYPE, with
# the UTF-8 BOM Windows PowerShell's Set-Content -Encoding utf8 adds.
DEPLOY_PS1_CONF = """worker_processes  1;
events { worker_connections 1024; }

http {
    include      mime.types;
    client_max_body_size 10M;

    server {
        listen 443 ssl;
        server_name customer.netsim-astra.com;

        ssl_certificate     C:/certs/fullchain.pem;
        ssl_certificate_key C:/certs/privkey.pem;

        location / {
            proxy_pass         http://127.0.0.1:8000;
            proxy_set_header   Host              $host;
            proxy_read_timeout 300s;
        }

        location /manage {
            proxy_pass         http://127.0.0.1:8500;
            proxy_set_header   Host              $host;
        }
    }

    server {
        listen 80;
        server_name customer.netsim-astra.com;
        return 301 https://$host$request_uri;
    }
}
""".replace("\n", "\r\n")


def test_deploy_ps1_config_gets_the_name_in_both_blocks(console, nginx):
    nginx["conf"].write_bytes(b"\xef\xbb\xbf" + DEPLOY_PS1_CONF.encode("utf-8"))

    ok, steps, _ = console.change_nginx_hostname(NEW, True, set())

    assert ok, steps
    new = nginx["conf"].read_bytes()
    assert new.startswith(b"\xef\xbb\xbf")
    diff = _changed_lines(DEPLOY_PS1_CONF, new.decode("utf-8-sig"))
    assert sorted(diff) == sorted(
        ["-        server_name customer.netsim-astra.com;"] * 2
        + [f"+        server_name customer.netsim-astra.com {NEW};"] * 2
    )


def test_keycloak_on_the_app_host_is_left_alone(console):
    text = (
        "http {\n"
        "  server {\n"
        "    listen 443 ssl;\n"
        "    server_name tetcos.example.com;\n"
        "    location ^~ /auth/ { proxy_pass http://127.0.0.1:8080; proxy_set_header Host $host; }\n"
        f"{APP_LOC}"
        "  }\n"
        "}\n"
    )

    new_text, changes = console.nginx_with_hostname(text, "acme.example.com", add=True)

    assert len(changes) == 1
    assert _changed_lines(text, new_text) == [
        "-    server_name tetcos.example.com;",
        "+    server_name tetcos.example.com acme.example.com;",
    ]


# ── Review rev2 ───────────────────────────────────────────────────────────────


def test_hand_made_backups_are_never_pruned(console, nginx, monkeypatch):
    monkeypatch.setattr(console, "NGINX_BACKUPS_KEPT", 2)
    nginx["conf"].write_bytes(OTHERS.read_bytes())
    manual = [
        nginx["conf"].with_name("nginx.conf.bak-2025-01-01-before-ssl"),
        nginx["conf"].with_name("nginx.conf.bak-original"),
    ]
    for m in manual:
        m.write_text("known good", encoding="utf-8")

    for i in range(4):
        assert console.change_nginx_hostname(f"c{i}.netsim-astra.com", True, set())[0]

    assert all(m.read_text(encoding="utf-8") == "known good" for m in manual)
    ours = [b for b in _backups(nginx["conf"]) if b not in manual]
    assert len(ours) == 2, "the console keeps its own N newest, not counting hand-made ones"


@pytest.mark.parametrize("ip", ["10.0.0.5", "192.168.1.20", "acme.netsim-astra.com\n"])
def test_an_ip_address_or_trailing_newline_is_not_a_hostname(console, ip):
    assert not console.valid_hostname(ip)


def test_a_name_on_an_unmanaged_block_says_so(console):
    text = (
        "http {\n"
        + _app_server("    server_name app.example.com;\n")
        + "  server { listen 80; server_name app.example.com old.example.com; return 301 https://$host; }\n"
        + "}\n"
    )
    with pytest.raises(ValueError, match="does not manage"):
        console.nginx_with_hostname(text, "old.example.com", add=True)


def test_a_directive_on_its_own_line_goes_with_its_comment(console):
    text = (
        "http {\n  server {\n    listen 443 ssl;\n"
        "    server_name a.example.com;\n"
        "\tserver_name b.example.com;   # cust b\n"
        "    location / { proxy_pass http://127.0.0.1:8000; }\n  }\n}\n"
    )

    new_text, _ = console.nginx_with_hostname(text, "b.example.com", add=False)

    assert _changed_lines(text, new_text) == ["-\tserver_name b.example.com;   # cust b"]


def test_a_directive_sharing_its_line_leaves_the_rest_in_place(console):
    text = (
        "http {\n  server { listen 443 ssl; server_name a.example.com; server_name b.example.com; "
        "location / { proxy_pass http://127.0.0.1:8000; } }\n}\n"
    )

    new_text, _ = console.nginx_with_hostname(text, "b.example.com", add=False)

    assert "  server { listen 443 ssl; server_name a.example.com; location / {" in new_text


def test_crlf_whole_line_delete_keeps_crlf(console):
    text = (
        "http {\n  server {\n    server_name a.example.com;\n    server_name b.example.com;\n"
        "    location / { proxy_pass http://127.0.0.1:8000; }\n  }\n}\n"
    ).replace("\n", "\r\n")

    new_text, _ = console.nginx_with_hostname(text, "b.example.com", add=False)

    assert "b.example.com" not in new_text
    assert "\n" not in new_text.replace("\r\n", "") and "\r" not in new_text.replace("\r\n", "")
    assert "    server_name a.example.com;\r\n    location /" in new_text
