"""Pull Latest restarts the console when a template changed.

Outside debug mode Jinja caches a rendered template and never re-reads the
file, so a template copied in by the self-update kept serving its old version
until someone restarted the service -- the /manage/users CSP fix would have
stayed invisible after a pull.
"""

import pytest

from tests.test_manage_engine_token import console  # noqa: F401  (fixture)

pytest_plugins = ("tests.test_manage_engine_token",)


@pytest.fixture
def source(console):  # noqa: F811
    """The UI repo's manage/ folder, starting identical to the installed one."""
    src = console.REPO_PATH / "manage"
    src.mkdir(exist_ok=True)
    (src / "manage_server.py").write_bytes((console.BASE_DIR / "manage_server.py").read_bytes())
    (src / "templates" / "manage").mkdir(parents=True, exist_ok=True)
    (console.BASE_DIR / "templates" / "manage").mkdir(parents=True, exist_ok=True)
    for name in ("users.html", "forbidden.html"):
        text = f"<p>{name}</p>\n"
        (src / "templates" / "manage" / name).write_text(text, encoding="utf-8")
        (console.BASE_DIR / "templates" / "manage" / name).write_text(text, encoding="utf-8")
    (src / "static" / "manage").mkdir(parents=True, exist_ok=True)
    (src / "static" / "manage" / "users.js").write_text("load();\n", encoding="utf-8")
    return src


def test_nothing_changed_needs_no_restart(console, source):  # noqa: F811
    ok, _msg, restart = console._self_update_manage()
    assert ok and restart is False


def test_changed_template_needs_restart(console, source):  # noqa: F811
    (source / "templates" / "manage" / "users.html").write_text("<p>new</p>\n", encoding="utf-8")
    ok, _msg, restart = console._self_update_manage()
    assert ok and restart is True
    assert (console.BASE_DIR / "templates" / "manage" / "users.html").read_text(encoding="utf-8") == "<p>new</p>\n"


def test_new_template_needs_restart(console, source):  # noqa: F811
    (source / "templates" / "manage" / "added.html").write_text("<p>added</p>\n", encoding="utf-8")
    ok, _msg, restart = console._self_update_manage()
    assert ok and restart is True


def test_static_only_change_needs_no_restart(console, source):  # noqa: F811
    # Flask reads static files on every request.
    (source / "static" / "manage" / "users.js").write_text("load(); load();\n", encoding="utf-8")
    ok, _msg, restart = console._self_update_manage()
    assert ok and restart is False
    assert (console.BASE_DIR / "static" / "manage" / "users.js").read_text(encoding="utf-8") == "load(); load();\n"


def test_changed_server_still_needs_restart(console, source):  # noqa: F811
    with open(source / "manage_server.py", "a", encoding="utf-8") as f:
        f.write("\n# changed\n")
    ok, _msg, restart = console._self_update_manage()
    assert ok and restart is True
