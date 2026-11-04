"""Two-account isolation suite (TEST-001) — evidence for controls 1.01 and 8.01.

Both rows are answered `Missing Control` even though the code was fixed on
31 July, because a fix is not evidence. This suite is the evidence: it drives
the real routes with two distinct authenticated identities and asserts that
neither can reach the other's data.

READ THIS BEFORE ADDING A TEST HERE
-----------------------------------
`login_required`, `get_user_id`, the CSRF check and the rate limiter all short
out when `APP.config["TESTING"]` is set, and conftest sets it for every test in
this repository. **A test written here without disabling that bypass passes no
matter what the authorisation code does.** Every fixture below turns it off
explicitly, and `test_the_bypass_is_actually_disabled` exists solely to prove
the harness itself is honest.

That is not a hypothetical concern: an isolation suite that silently tests
nothing is worse than no suite, because it produces a green tick that a
questionnaire answer then cites.
"""

import json
import shutil
import time
from io import BytesIO

import pytest

import satellite_planner
from satellite_planner import APP, PROJECTS_DIR

USER_A = {"sub": "isolation-user-a", "preferred_username": "alice", "username": "alice"}
USER_B = {"sub": "isolation-user-b", "preferred_username": "bob", "username": "bob"}

# Minimal valid pattern; column names must match the validator exactly.
ANTENNA_CSV = b"psi_deg,phi_deg,gain_dbi\n0,0,10\n0,90,9\n30,0,8\n30,90,7\n"


@pytest.fixture(autouse=True)
def _guards_live(monkeypatch):
    """Turn the test bypass OFF for every test in this module."""
    monkeypatch.setitem(APP.config, "TESTING", False)
    monkeypatch.setattr(satellite_planner, "DEV_AUTH_BYPASS", False)


@pytest.fixture(autouse=True)
def _clean_user_dirs():
    """Remove this suite's artefacts before and after, so runs are independent.

    Both users' trees, and anything a traversal test may have created. That
    second part is not hypothetical: while mutation-testing this suite, a
    deliberately broken build let traversal names escape and wrote `escaped/`
    and `fooescaped/` into the projects root. They then failed the *restored*
    build, because the assertion is "this path does not exist" and a previous
    run had created it. A leaked artefact that makes later runs fail is only
    marginally better than one that makes them pass.
    """
    leaked = ["escaped", "fooescaped", "alice-project", "bob-project", "alice-secret-mission"]

    def _purge():
        for user in (USER_A, USER_B):
            shutil.rmtree(PROJECTS_DIR / user["sub"], ignore_errors=True)
        for name in leaked:
            shutil.rmtree(PROJECTS_DIR / name, ignore_errors=True)
            shutil.rmtree(PROJECTS_DIR.parent / name, ignore_errors=True)

    _purge()
    yield
    _purge()


def _client_for(user):
    client = APP.test_client()
    with client.session_transaction() as sess:
        sess["user"] = dict(user)
        sess["auth_time"] = time.time()
    return client


@pytest.fixture
def alice():
    return _client_for(USER_A)


@pytest.fixture
def bob():
    return _client_for(USER_B)


@pytest.fixture
def anonymous():
    return APP.test_client()


# ---------------------------------------------------------------------------
# 0. The harness must be honest before anything below it means anything
# ---------------------------------------------------------------------------


def test_the_bypass_is_actually_disabled():
    """If this fails, every other test in this file is meaningless."""
    assert APP.config.get("TESTING") is False, (
        "APP.config['TESTING'] is set. login_required, get_user_id and the CSRF "
        "check all short out, so no test in this file proves anything."
    )
    assert satellite_planner._test_bypass_active() is False
    assert satellite_planner.DEV_AUTH_BYPASS is False


def test_two_accounts_have_distinct_subjects_and_separate_storage(alice, bob):
    """Isolation is keyed on `sub`; if the two collide, nothing else holds."""
    assert USER_A["sub"] != USER_B["sub"]
    base_a = satellite_planner.get_user_projects_base(USER_A["sub"])
    base_b = satellite_planner.get_user_projects_base(USER_B["sub"])
    assert base_a != base_b
    assert base_a.resolve() not in base_b.resolve().parents
    assert base_b.resolve() not in base_a.resolve().parents


# ---------------------------------------------------------------------------
# 1. Unauthenticated access
# ---------------------------------------------------------------------------

UNAUTH_GET = [
    "/list_projects",
    "/load_project/anything",
    "/antenna_pattern",
]
UNAUTH_POST = [
    "/save_project",
    "/save_run_config",
    "/store_last_run_config",
]


@pytest.mark.parametrize("path", UNAUTH_GET)
def test_unauthenticated_get_is_refused(anonymous, path):
    response = anonymous.get(path)
    assert response.status_code in (301, 302, 401, 403), (
        f"GET {path} returned {response.status_code} with no session. "
        "It must redirect to login or refuse."
    )
    if response.status_code in (301, 302):
        assert "login" in (response.headers.get("Location") or "")


@pytest.mark.parametrize("path", UNAUTH_POST)
def test_unauthenticated_post_is_refused(anonymous, path):
    response = anonymous.post(path, json={"name": "x"})
    assert response.status_code in (301, 302, 401, 403), (
        f"POST {path} returned {response.status_code} with no session. "
        "Both of these endpoints were unauthenticated until 31 July 2026 (F-4)."
    )


def test_health_stays_open(anonymous):
    """Monitoring must not require a session."""
    assert anonymous.get("/health").status_code == 200


# ---------------------------------------------------------------------------
# 2. Cross-account project access
# ---------------------------------------------------------------------------


def _save_project(client, name, wait=True):
    """Save a project and, by default, wait for the write to finish.

    /save_project hands the work to a background thread and the caller polls
    /save_progress. Asserting immediately after the POST tests nothing -- an
    earlier draft of this file did exactly that, and several cross-account
    assertions passed only because no project existed yet to leak.
    """
    response = client.post(
        "/save_project",
        json={
            "name": name,
            "constellation": {"mode": "synthetic"},
            "rf": {
                "rf_schema_version": 2,
                "clutter_mode": "disabled",
                "clutter_percentile": 50,
                "digital_link": False,
                "mcs_selection": "fixed",
                "modulation": "QPSK",
                "code_rate": 1.0,
                "shannon_attenuation_factor": 0.6,
                "overhead_percent": 0.0,
            },
        },
    )
    assert response.status_code == 200, response.get_json()
    if not wait:
        return response

    deadline = time.time() + 10
    while time.time() < deadline:
        progress = client.get("/save_progress")
        if progress.status_code != 200:
            break
        state = progress.get_json() or {}
        if state.get("complete") or state.get("error"):
            break
        time.sleep(0.05)
    return response


def test_account_b_cannot_list_account_a_projects(alice, bob):
    _save_project(alice, "alice-secret-mission")

    response = bob.get("/list_projects")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "alice-secret-mission" not in body, (
        "Account B can see Account A's project in /list_projects."
    )


def test_account_b_cannot_load_account_a_project(alice, bob):
    _save_project(alice, "alice-secret-mission")

    response = bob.get("/load_project/alice-secret-mission")
    assert response.status_code != 200 or "error" in response.get_data(as_text=True).lower(), (
        "Account B loaded Account A's project."
    )


def test_account_b_cannot_delete_account_a_project(alice, bob):
    _save_project(alice, "alice-secret-mission")

    bob.delete("/delete_project/alice-secret-mission")

    # The decisive assertion is on disk, not on the status code: a handler may
    # answer 200 while having deleted nothing, or 404 while having deleted it.
    still_there = (PROJECTS_DIR / USER_A["sub"] / "alice-secret-mission").exists()
    listed = "alice-secret-mission" in alice.get("/list_projects").get_data(as_text=True)
    assert still_there or listed, "Account B deleted Account A's project."


def test_each_account_sees_only_its_own_projects(alice, bob):
    _save_project(alice, "alice-project")
    _save_project(bob, "bob-project")

    a_body = alice.get("/list_projects").get_data(as_text=True)
    b_body = bob.get("/list_projects").get_data(as_text=True)

    assert "bob-project" not in a_body, "Account A can see Account B's project."
    assert "alice-project" not in b_body, "Account B can see Account A's project."


# ---------------------------------------------------------------------------
# 3. The shared antenna cache (F-4)
# ---------------------------------------------------------------------------


def test_account_b_cannot_resolve_account_a_antenna_handle(alice):
    """The handle is unguessable, but an unguessable handle is not access control.

    This is F-4 exactly: the viewer cache was keyed on a random handle and
    readable by anyone holding it. Ownership binding was added on 31 July and
    this asserts it end to end -- upload through the real route as A, then
    resolve as B.

    CSRF is live here because the test bypass is off, so the token is seeded
    into the session and echoed in the header. That is deliberate: the subject
    under test is authorisation, and leaving CSRF to fail would have skipped
    this test rather than run it.
    """
    csrf = "isolation-suite-csrf-token"
    with alice.session_transaction() as sess:
        sess[satellite_planner._CUSTOM_ANTENNA_CSRF_SESSION_KEY] = csrf

    upload = alice.post(
        "/api/custom_antenna/upload_csv",
        data={"pattern_file": (BytesIO(ANTENNA_CSV), "pattern.csv")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf},
    )
    assert upload.status_code == 200, (
        f"Upload failed ({upload.status_code}): {upload.get_data(as_text=True)[:200]}"
    )

    handle = (upload.get_json() or {}).get("custom_pattern_id")
    assert handle, "Upload returned no viewer handle; the rest of this test cannot run."

    resolve = satellite_planner._resolve_custom_antenna_viewer_params

    # The owner can read it back -- otherwise a refusal below would prove nothing.
    with APP.test_request_context("/"):
        from flask import session as flask_session

        flask_session["user"] = dict(USER_A)
        assert "custom_antenna" in resolve({"custom_pattern_id": handle}), (
            "The owner cannot read their own pattern; the negative case below is meaningless."
        )

    # A different account holding the same handle gets nothing.
    with APP.test_request_context("/"):
        from flask import session as flask_session

        flask_session["user"] = dict(USER_B)
        assert "custom_antenna" not in resolve({"custom_pattern_id": handle}), (
            "Account B resolved Account A's antenna pattern from its handle (F-4)."
        )


# ---------------------------------------------------------------------------
# 4. No shared fallback directory
# ---------------------------------------------------------------------------


def test_projects_are_not_written_to_the_shared_root(alice):
    """Every project must land under <root>/<sub>/, never <root>/ directly.

    `list_projects` and `save_project` both carry an `except RuntimeError`
    fallback to the un-namespaced PROJECTS_DIR for unauthenticated callers.
    With @login_required that path should be unreachable; this asserts it.
    """
    _save_project(alice, "alice-project")

    assert (PROJECTS_DIR / USER_A["sub"] / "alice-project").exists(), (
        "Project was not written under the per-user namespace."
    )
    assert not (PROJECTS_DIR / "alice-project").exists(), (
        "Project was written to the SHARED project root, reachable by every user."
    )


# ---------------------------------------------------------------------------
# 5. Path traversal
# ---------------------------------------------------------------------------

TRAVERSAL_NAMES = [
    "../escaped",
    "../../escaped",
    "..\\escaped",
    "foo/../../escaped",
    "....//escaped",
]


@pytest.mark.parametrize("name", TRAVERSAL_NAMES)
def test_traversal_in_project_name_cannot_escape_the_user_namespace(alice, name):
    _save_project(alice, name)

    escaped = PROJECTS_DIR / "escaped"
    assert not escaped.exists(), (
        f"Project name {name!r} escaped the per-user namespace and wrote to {escaped}."
    )
    assert not (PROJECTS_DIR.parent / "escaped").exists(), (
        f"Project name {name!r} escaped the projects root entirely."
    )


@pytest.mark.parametrize("name", TRAVERSAL_NAMES)
def test_traversal_in_load_cannot_read_outside_the_user_namespace(alice, name):
    response = alice.get(f"/load_project/{name}")
    assert response.status_code != 200 or "error" in response.get_data(as_text=True).lower(), (
        f"Traversal name {name!r} was accepted by /load_project."
    )


def test_user_settings_are_namespaced_per_account():
    a = satellite_planner.get_user_settings_path(USER_A["sub"])
    b = satellite_planner.get_user_settings_path(USER_B["sub"])
    assert a != b
    assert USER_A["sub"] in str(a) and USER_B["sub"] in str(b)


def test_suite_covers_the_acceptance_criteria():
    """Guard against the suite quietly shrinking.

    TEST-001 lists specific criteria and this file is cited as the evidence for
    two questionnaire rows. If tests are removed, the citation stops being true
    -- so the count is asserted rather than left to a reader to notice.
    """
    import inspect
    import sys

    module = sys.modules[__name__]
    tests = [n for n, _ in inspect.getmembers(module, inspect.isfunction) if n.startswith("test_")]
    assert len(tests) >= 14, (
        f"Only {len(tests)} tests found. TEST-001 is cited as evidence for controls "
        "1.01 and 8.01; removing coverage invalidates that citation."
    )
    assert json is not None  # keep the import meaningful for future payload assertions
