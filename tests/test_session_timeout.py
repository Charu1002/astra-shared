"""Tests for session idle and absolute timeouts (SEC-013, control 1.06).

Two separate mechanisms, and the distinction is the point:

  * idle    -- PERMANENT_SESSION_LIFETIME, refreshed on every request, so it
               expires only after a period of inactivity;
  * absolute -- a cap measured from authentication that activity cannot extend.

An idle timeout alone is not a session lifetime. A user who keeps clicking is
never logged out, which is exactly the case control 1.06 asks about.

The guard is bypassed under the test config, so these tests turn that off
explicitly -- otherwise they would pass regardless of what the code does.
"""

import time

import satellite_planner
from satellite_planner import APP


def _authenticated_client(monkeypatch, auth_age_seconds: float):
    """A client whose session was authenticated `auth_age_seconds` ago."""
    monkeypatch.setitem(APP.config, "TESTING", False)
    monkeypatch.setattr(satellite_planner, "DEV_AUTH_BYPASS", False)
    client = APP.test_client()
    with client.session_transaction() as sess:
        sess["user"] = {"sub": "user-a", "preferred_username": "alice"}
        sess["auth_time"] = time.time() - auth_age_seconds
    return client


def test_session_within_the_absolute_cap_is_accepted(monkeypatch):
    monkeypatch.setattr(satellite_planner, "SESSION_ABSOLUTE_HOURS", 10)
    client = _authenticated_client(monkeypatch, auth_age_seconds=60 * 60)  # 1h old

    response = client.get("/health")
    assert response.status_code == 200

    with client.session_transaction() as sess:
        assert sess.get("user") is not None, "a session inside the cap must survive"


def test_session_past_the_absolute_cap_is_cleared_and_redirected(monkeypatch):
    """Activity must not extend the cap -- this is the half idle timeout misses."""
    monkeypatch.setattr(satellite_planner, "SESSION_ABSOLUTE_HOURS", 10)
    client = _authenticated_client(monkeypatch, auth_age_seconds=11 * 60 * 60)  # 11h

    response = client.get("/")
    assert response.status_code in (301, 302), (
        f"An expired session returned {response.status_code}; expected a redirect to login."
    )
    assert "login" in (response.headers.get("Location") or "")

    with client.session_transaction() as sess:
        assert sess.get("user") is None, "an expired session must be cleared"


def test_expired_session_on_a_json_request_returns_401_not_a_redirect(monkeypatch):
    """A fetch() caller needs a status it can act on, not an HTML login page."""
    monkeypatch.setattr(satellite_planner, "SESSION_ABSOLUTE_HOURS", 10)
    client = _authenticated_client(monkeypatch, auth_age_seconds=11 * 60 * 60)

    response = client.get("/api/custom_antenna/status", json={})
    assert response.status_code == 401


def test_expired_session_on_ajax_project_list_returns_401_not_a_redirect(monkeypatch):
    """Project Manager fetches must not turn an expired session into an empty table."""
    monkeypatch.setattr(satellite_planner, "SESSION_ABSOLUTE_HOURS", 10)
    client = _authenticated_client(monkeypatch, auth_age_seconds=11 * 60 * 60)

    response = client.get("/list_projects", headers={"X-Requested-With": "XMLHttpRequest"})
    assert response.status_code == 401
    assert "Session expired" in response.get_json()["error"]


def test_logout_preserves_safe_next_url(monkeypatch):
    """Frontend session-expiry redirects should send the user back after login."""
    monkeypatch.setitem(APP.config, "TESTING", False)
    monkeypatch.setattr(satellite_planner, "DEV_AUTH_BYPASS", False)
    client = APP.test_client()
    with client.session_transaction() as sess:
        sess["user"] = {"sub": "user-a", "preferred_username": "alice"}
        sess["auth_time"] = time.time()

    response = client.get("/logout?next=http://localhost/%23project-manager")
    location = response.headers.get("Location") or ""
    assert response.status_code in (301, 302)
    assert location.startswith("/login?")
    assert "next=http://localhost/%23project-manager" in location


def test_a_session_with_no_auth_time_is_stamped_not_rejected(monkeypatch):
    """Deploying this must not log out everyone holding a pre-existing session."""
    monkeypatch.setitem(APP.config, "TESTING", False)
    monkeypatch.setattr(satellite_planner, "DEV_AUTH_BYPASS", False)
    client = APP.test_client()
    with client.session_transaction() as sess:
        sess["user"] = {"sub": "user-a"}
        sess.pop("auth_time", None)

    assert client.get("/health").status_code == 200
    with client.session_transaction() as sess:
        assert sess.get("user") is not None, "a legacy session must not be dropped"
        assert sess.get("auth_time"), "it must be stamped so it expires from now on"


def test_idle_and_absolute_defaults_match_the_identity_provider():
    """The app and Keycloak must not disagree about when a session ends.

    The realm export carries ssoSessionIdleTimeout 1800s and
    ssoSessionMaxLifespan 36000s. If these drift apart, one side keeps a session
    the other considers dead -- which is the confusing half of a session bug.
    """
    assert satellite_planner.SESSION_IDLE_MINUTES == 30, "realm ssoSessionIdleTimeout is 1800s"
    assert satellite_planner.SESSION_ABSOLUTE_HOURS == 10, "realm ssoSessionMaxLifespan is 36000s"
    assert APP.config["PERMANENT_SESSION_LIFETIME"].total_seconds() == 30 * 60
    assert APP.config["SESSION_REFRESH_EACH_REQUEST"] is True
