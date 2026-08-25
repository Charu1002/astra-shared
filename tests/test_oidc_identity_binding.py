#!/usr/bin/env python3
"""Regression tests for OIDC identity binding at the login callback (SEC-009).

The session subject must come from the ID Token that Authlib validated, never
from the separate UserInfo response. Two things are asserted here:

  1. a callback with no validated ID Token subject is rejected;
  2. a UserInfo response whose ``sub`` disagrees with the ID Token is rejected.

Both are cheap to delete by accident -- the comparison is four lines in the
middle of a working login flow -- and neither shows up in any other test, so
without these the protection could be removed and every other test would pass.

The questionnaire answer for control 5.04 rests on this behaviour.
"""

import satellite_planner
from satellite_planner import APP

# The callback is only reachable when the dev bypass is inactive; these tests
# drive it directly, so the bypass must be off for every case below.
VALID_ID_CLAIMS = {"sub": "id-token-subject", "preferred_username": "alice"}


class _FakeKeycloak:
    """Stands in for ``oauth.keycloak`` -- returns canned token and UserInfo."""

    def __init__(self, token, userinfo):
        self._token = token
        self._userinfo = userinfo
        self.userinfo_calls = 0

    def authorize_access_token(self):
        return self._token

    def get(self, _url):
        self.userinfo_calls += 1

        class _Resp:
            def __init__(self, payload):
                self._payload = payload

            def json(self):
                return self._payload

        return _Resp(self._userinfo)


def _drive_callback(monkeypatch, token, userinfo):
    """Call /callback with a stubbed identity provider; return the response."""
    fake = _FakeKeycloak(token, userinfo)
    monkeypatch.setattr(satellite_planner.oauth, "keycloak", fake, raising=False)
    monkeypatch.setattr(satellite_planner, "_dev_auth_bypass_active", lambda: False)
    monkeypatch.setattr(satellite_planner, "DEV_AUTH_BYPASS", False)
    monkeypatch.setitem(APP.config, "TESTING", False)

    with APP.test_client() as client:
        with client.session_transaction() as sess:
            sess.clear()
        response = client.get("/callback")
        session_user = None
        with client.session_transaction() as sess:
            session_user = sess.get("user")
    return response, session_user, fake


def test_callback_binds_session_to_validated_id_token_subject(monkeypatch):
    """The happy path: session subject comes from the ID Token, not UserInfo."""
    token = {"userinfo": VALID_ID_CLAIMS, "access_token": "at", "id_token": "it"}
    userinfo = {"sub": "id-token-subject", "preferred_username": "alice", "email": "a@example.com"}

    response, session_user, _ = _drive_callback(monkeypatch, token, userinfo)

    assert response.status_code in (301, 302), "a valid callback should redirect"
    assert session_user is not None, "a valid callback should establish a session"
    assert session_user["sub"] == "id-token-subject"


def test_callback_rejects_userinfo_subject_that_does_not_match_id_token(monkeypatch):
    """OIDC Core 5.3.2 -- a mismatched UserInfo subject must not establish a session.

    This is the defect SEC-009 exists to close: identity was previously read
    straight out of the UserInfo response with no comparison, so whatever that
    endpoint returned became the session principal.
    """
    token = {"userinfo": VALID_ID_CLAIMS, "access_token": "at", "id_token": "it"}
    userinfo = {"sub": "a-different-subject", "preferred_username": "mallory"}

    response, session_user, _ = _drive_callback(monkeypatch, token, userinfo)

    assert response.status_code == 401
    assert session_user is None, "a mismatched subject must not establish a session"


def test_callback_rejects_token_with_no_validated_id_token_claims(monkeypatch):
    """A token carrying no validated ID Token claims must not establish a session.

    Covers the tampered- or absent-``id_token`` case: Authlib leaves ``userinfo``
    unset when it cannot validate the ID Token, so an empty value here is what a
    rejected token looks like by the time the callback sees it.
    """
    token = {"access_token": "at"}  # no "userinfo" key -- nothing was validated
    userinfo = {"sub": "id-token-subject", "preferred_username": "alice"}

    response, session_user, fake = _drive_callback(monkeypatch, token, userinfo)

    assert response.status_code == 401
    assert session_user is None
    assert fake.userinfo_calls == 0, "the UserInfo endpoint should not be called once the ID Token has already failed"


def test_userinfo_is_still_consulted_for_profile_fields(monkeypatch):
    """UserInfo must still be fetched -- the ID Token need not carry profile claims.

    Note what this test deliberately does *not* claim to prove. Once the
    subject comparison is in place a successful login requires both values to be
    equal, so no passing case can distinguish "took it from the ID Token" from
    "took it from UserInfo" -- the two rejection tests above are what pin the
    source. What this guards is the opposite mistake: satisfying the comparison
    by dropping the UserInfo call altogether, which would silently empty the
    display name and email on every session.
    """
    token = {
        "userinfo": {"sub": "shared-subject", "preferred_username": "alice"},
        "access_token": "at",
        "id_token": "it",
    }
    userinfo = {"sub": "shared-subject", "preferred_username": "alice-display", "name": "Alice"}

    _, session_user, fake = _drive_callback(monkeypatch, token, userinfo)

    assert session_user["sub"] == "shared-subject"
    assert fake.userinfo_calls == 1, "UserInfo is still consulted for profile fields"
    assert session_user["username"] == "alice-display", "profile fields come from UserInfo"
