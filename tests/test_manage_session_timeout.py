"""Session idle and absolute timeouts on the management console (SEC-013).

The user application got these in 933b0f1; the console is a separate Flask
application with its own cookie, so none of that reached it. This is the other
half of control 1.06.

Two mechanisms, and the distinction is the whole point:

  * idle     -- PERMANENT_SESSION_LIFETIME, which Flask refreshes on every
                request, so it expires only after a period of inactivity;
  * absolute -- a cap measured from authentication that activity cannot extend.

An idle timeout alone is not a session lifetime: an operator who keeps clicking
is never signed out.

Worth recording why these tests hit an @admin_required endpoint with a *valid*
signed-in user rather than an empty session. admin_required already redirects
when there is no user, so a test using an empty session would pass whether or
not the lifetime hook exists. Every test below starts from a session that
admin_required would happily admit, so the only thing that can reject it is the
hook under test.
"""

import importlib.util
import json
import shutil
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path

import pytest

MANAGE_SRC = Path(__file__).resolve().parent.parent / "manage" / "manage_server.py"


@pytest.fixture
def console(monkeypatch):
    """A manage_server module bound to a throwaway install, plus a signed-in admin."""
    root = Path(tempfile.mkdtemp(prefix="mgr_timeout_"))
    manage, repo = root / "manage", root / "repo"
    manage.mkdir()
    repo.mkdir()
    (repo / ".git").mkdir()
    shutil.copy2(MANAGE_SRC, manage / "manage_server.py")
    shutil.copytree(MANAGE_SRC.parent / "templates", manage / "templates", dirs_exist_ok=True)
    (manage / "manage_config.json").write_text(
        json.dumps(
            {
                "repo_path": str(repo),
                "git_branch": "main",
                "service_name": "netsim-astra",
                "health_url": "http://127.0.0.1:8000/health",
            }
        ),
        encoding="utf-8",
    )
    (repo / "projects").mkdir()

    monkeypatch.setenv("MANAGE_SECRET", "test-secret")
    monkeypatch.setenv("MANAGE_KC_CLIENT_SECRET", "test-client-secret")
    monkeypatch.delenv("MANAGE_DEV_BYPASS", raising=False)

    name = f"ms_timeout_{root.name}"
    spec = importlib.util.spec_from_file_location(name, manage / "manage_server.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)

    yield module

    sys.modules.pop(name, None)
    shutil.rmtree(root, ignore_errors=True)


def _signed_in(module, auth_age_seconds=None):
    """A client holding a session admin_required would admit."""
    client = module.APP.test_client()
    with client.session_transaction() as sess:
        sess["user"] = {"username": "admin", "sub": "admin-sub", "roles": ["deploy-admin"]}
        if auth_age_seconds is not None:
            sess["auth_time"] = time.time() - auth_age_seconds
    return client


def test_idle_timeout_is_configured(console):
    """Without this the cookie has no lifetime and dies only with the browser."""
    assert console.MANAGE_SESSION_IDLE_MINUTES == 30
    assert console.MANAGE_SESSION_ABSOLUTE_HOURS == 10
    assert console.APP.config["PERMANENT_SESSION_LIFETIME"] == timedelta(minutes=30)
    assert console.APP.config["SESSION_REFRESH_EACH_REQUEST"] is True


def test_the_defaults_match_the_user_application_and_the_realm(console):
    """1.06 claims the app and the identity provider expire together.

    Keycloak's realm carries ssoSessionIdleTimeout 1800 and
    ssoSessionMaxLifespan 36000. Both halves of the product read the same two
    environment variables so a host cannot configure them to disagree.
    """
    assert console.MANAGE_SESSION_IDLE_MINUTES * 60 == 1800
    assert console.MANAGE_SESSION_ABSOLUTE_HOURS * 3600 == 36000


def test_session_within_the_absolute_cap_is_accepted(console):
    client = _signed_in(console, auth_age_seconds=60 * 60)  # 1h old

    response = client.get("/manage/api/lock-status")

    assert response.status_code == 200
    with client.session_transaction() as sess:
        assert sess.get("user") is not None, "a session inside the cap must survive"


def test_session_past_the_absolute_cap_is_cleared_and_redirected(console):
    """Activity must not extend the cap -- the half an idle timeout misses."""
    client = _signed_in(console, auth_age_seconds=11 * 60 * 60)  # 11h old

    response = client.get("/manage/users")

    assert response.status_code in (301, 302), (
        f"An expired session returned {response.status_code}; expected a redirect to login."
    )
    assert "login" in (response.headers.get("Location") or "")
    with client.session_transaction() as sess:
        assert sess.get("user") is None, "an expired session must be cleared"


def test_expired_session_on_an_api_path_returns_401_not_a_redirect(console):
    """A fetch() caller needs a status it can act on, not an HTML login page."""
    client = _signed_in(console, auth_age_seconds=11 * 60 * 60)

    response = client.get("/manage/api/lock-status")

    assert response.status_code == 401
    assert "Session expired" in response.get_json()["error"]


def test_requests_do_not_move_the_auth_time_anchor(console):
    """The anchor is the absolute cap. Refreshing it on activity would remove it.

    This is the mutation the cap exists to prevent: a well-meaning change that
    stamps auth_time on every request turns the absolute cap back into a second
    idle timeout, and every test above still passes.
    """
    client = _signed_in(console, auth_age_seconds=60 * 60)
    with client.session_transaction() as sess:
        anchor = sess["auth_time"]

    for _ in range(5):
        assert client.get("/manage/api/lock-status").status_code == 200

    with client.session_transaction() as sess:
        assert sess["auth_time"] == pytest.approx(anchor, abs=0.001), (
            "activity moved the authentication anchor; the absolute cap is not absolute"
        )


def test_a_session_without_auth_time_is_stamped_not_rejected(console):
    """Sessions predating this change must not be signed out on deploy."""
    client = _signed_in(console, auth_age_seconds=None)  # no auth_time at all

    response = client.get("/manage/api/lock-status")

    assert response.status_code == 200, "an existing session must survive the rollout"
    with client.session_transaction() as sess:
        assert sess.get("auth_time"), "the session should be stamped on first sight"
        assert sess["auth_time"] == pytest.approx(time.time(), abs=10)


def test_the_dev_bypass_short_circuits_the_lifetime_check(console, monkeypatch):
    """Local development must not be signed out by a stale stamp."""
    monkeypatch.setattr(console, "DEV_BYPASS", True)
    client = _signed_in(console, auth_age_seconds=99 * 60 * 60)

    response = client.get("/manage/api/lock-status", base_url="http://127.0.0.1")

    assert response.status_code == 200
    with client.session_transaction() as sess:
        assert sess.get("user") is not None
