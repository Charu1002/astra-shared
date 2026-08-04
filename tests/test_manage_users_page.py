"""Tests for the management console's user-data page (SEC-031).

manage_server refuses to import from inside a repository it manages, and
requires a config file and two secrets, so each test builds a throwaway install
in a temp directory and imports the module against that.

What matters here, in order:

  1. the subject in the URL cannot escape the projects root;
  2. an administrator's export withholds the user's API tokens;
  3. deletion needs the id typed back, and touches only that user;
  4. every view, export and delete is written to the audit log.

Point 4 is not decoration. TETCOS declined the network allowlist for this
console (constraint C-2), so nothing *prevents* a session-holder reaching
customer data -- the audit trail is what makes it reconstructable afterwards.
A version of this page without it would make control 2.06 worse, not better.
"""

import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

import pytest

MANAGE_SRC = Path(__file__).resolve().parent.parent / "manage" / "manage_server.py"

USAGE_HEADER = (
    "time,run_id,user_name,constellation_type,analysis_mode,num_satellites_configured,"
    "num_planes,freq_ghz,eirp_dbw,bandwidth_mhz,rx_gain_dbi,details,source_ip,user_sub\n"
)


@pytest.fixture
def console(monkeypatch):
    """A manage_server module bound to a throwaway install, plus a signed-in admin."""
    root = Path(tempfile.mkdtemp(prefix="mgr_users_"))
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

    projects = repo / "projects"
    # alice: has an account record and saved API tokens
    (projects / "sub-alice" / "Mission").mkdir(parents=True)
    (projects / "sub-alice" / "Mission" / "r.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (projects / "sub-alice" / "UserSettings.json").write_text(
        json.dumps({"CESIUM_TOKEN": "ALICE-SECRET-TOKEN"}), encoding="utf-8"
    )
    (projects / "sub-alice" / "account.json").write_text(
        json.dumps(
            {
                "sub": "sub-alice",
                "username": "alice",
                "email": "a@example.com",
                "first_seen": "2026-01-02T09:00:00Z",
                "last_login": "2026-08-01T09:00:00Z",
                "login_count": 12,
            }
        ),
        encoding="utf-8",
    )
    # legacy: predates account.json, known only from the usage log
    (projects / "sub-legacy" / "Old").mkdir(parents=True)
    (projects / "sub-legacy" / "Old" / "x.csv").write_text("q\n1\n", encoding="utf-8")

    usage = repo / "logs" / "usage"
    usage.mkdir(parents=True)
    (usage / "usage_log.csv").write_text(
        USAGE_HEADER
        + "2026-02-10T10:00:00Z,r1,bob,synthetic,coverage,12,3,12.5,50,20,35,{},10.0.0.1,sub-legacy\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("MANAGE_SECRET", "test-secret")
    monkeypatch.setenv("MANAGE_KC_CLIENT_SECRET", "test-client-secret")

    name = f"ms_users_{root.name}"
    spec = importlib.util.spec_from_file_location(name, manage / "manage_server.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)

    module.APP.config["TESTING"] = True
    client = module.APP.test_client()
    with client.session_transaction() as sess:
        sess["user"] = {"username": "admin", "sub": "admin-sub", "roles": ["deploy-admin"]}
        sess["csrf_token"] = "test-csrf"

    yield module, client, projects, usage / "data_events.jsonl"

    sys.modules.pop(name, None)
    shutil.rmtree(root, ignore_errors=True)


CSRF = {"X-CSRF-Token": "test-csrf"}


def _events(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").strip().splitlines()]


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


def test_listing_reports_both_recorded_and_legacy_users(console):
    _, client, _, _ = console
    rows = {r["sub"]: r for r in client.get("/manage/api/users").get_json()["users"]}

    assert rows["sub-alice"]["username"] == "alice"
    assert rows["sub-alice"]["login_count"] == 12
    assert rows["sub-alice"]["projects"] == 1

    # The whole point of the usage-log fallback: a folder predating account.json
    # must still show a name, or every pre-existing user renders as a blank row.
    assert rows["sub-legacy"]["username"] == "bob"
    assert rows["sub-legacy"]["days_since"] is not None


def test_listing_is_sorted_most_dormant_first(console):
    _, client, _, _ = console
    rows = client.get("/manage/api/users").get_json()["users"]
    idle = [r["days_since"] for r in rows if r["days_since"] is not None]
    assert idle == sorted(idle, reverse=True), "the dormant accounts are the point of the page"


# ---------------------------------------------------------------------------
# Path traversal — the subject arrives in the URL
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["..", "../..", "..%2f..", "sub-alice/../sub-legacy", ".", ""])
def test_a_subject_cannot_escape_the_projects_root(console, bad):
    _, client, projects, _ = console

    assert client.get(f"/manage/api/users/{bad}/export").status_code in (404, 308)
    client.post(f"/manage/api/users/{bad}/delete", json={"confirm": bad}, headers=CSRF)

    assert (projects / "sub-alice").exists()
    assert projects.exists(), "the projects root itself must survive"


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def test_administrator_export_withholds_the_users_api_tokens(console):
    _, client, _, _ = console
    response = client.get("/manage/api/users/sub-alice/export")
    assert response.status_code == 200

    archive = zipfile.ZipFile(io.BytesIO(response.data))
    names = archive.namelist()

    assert "Mission/r.csv" in names
    assert "UserSettings.json" not in names
    assert any(n.endswith(".REDACTED.txt") for n in names), (
        "the file must be replaced with a note, not dropped -- otherwise the export "
        "looks complete when it is not"
    )
    for name in names:
        assert b"ALICE-SECRET-TOKEN" not in archive.read(name)


def test_export_of_an_unknown_user_is_refused(console):
    _, client, _, _ = console
    assert client.get("/manage/api/users/no-such-user/export").status_code == 404


# ---------------------------------------------------------------------------
# Deletion
# ---------------------------------------------------------------------------


def test_delete_requires_the_subject_typed_back(console):
    _, client, projects, _ = console
    response = client.post(
        "/manage/api/users/sub-legacy/delete", json={"confirm": "wrong"}, headers=CSRF
    )
    assert response.status_code == 400
    assert (projects / "sub-legacy").exists(), "nothing may be removed without confirmation"


def test_delete_removes_only_the_named_user(console):
    _, client, projects, _ = console
    response = client.post(
        "/manage/api/users/sub-legacy/delete", json={"confirm": "sub-legacy"}, headers=CSRF
    )
    assert response.status_code == 200
    assert response.get_json()["deleted"]["files"] >= 1

    assert not (projects / "sub-legacy").exists()
    assert (projects / "sub-alice").exists(), "deleting one user removed another's data"


def test_delete_is_rejected_without_a_csrf_token(console):
    _, client, projects, _ = console
    response = client.post("/manage/api/users/sub-legacy/delete", json={"confirm": "sub-legacy"})
    assert response.status_code == 403
    assert (projects / "sub-legacy").exists()


# ---------------------------------------------------------------------------
# Audit — see the module docstring for why this is load-bearing
# ---------------------------------------------------------------------------


def test_viewing_the_list_is_audited(console):
    _, client, _, events_path = console
    client.get("/manage/api/users")

    actions = [e["action"] for e in _events(events_path)]
    assert "admin_user_list_viewed" in actions


def test_export_is_audited_with_what_was_taken(console):
    _, client, _, events_path = console
    client.get("/manage/api/users/sub-alice/export")

    event = next(e for e in _events(events_path) if e["action"] == "admin_data_export")
    assert event["user_sub"] == "sub-alice"
    assert event["actor_name"] == "admin"
    assert event["self_service"] is False, (
        "an administrator acting on someone else's data must be distinguishable "
        "from a user acting on their own"
    )
    assert event["detail"]["bytes"] > 0
    assert event["detail"]["redacted_files"] == 1


def test_delete_is_audited_with_what_was_destroyed(console):
    _, client, _, events_path = console
    client.post("/manage/api/users/sub-legacy/delete", json={"confirm": "sub-legacy"}, headers=CSRF)

    event = next(e for e in _events(events_path) if e["action"] == "admin_data_delete")
    assert event["user_sub"] == "sub-legacy"
    assert event["actor_name"] == "admin"
    assert event["detail"]["files"] >= 1, (
        "the record must state what was destroyed, not merely that a delete ran -- "
        "after the fact the data is gone and this is the only account of it"
    )


def test_the_parent_check_rejects_a_link_out_of_the_projects_root(console):
    """Exercises the resolve-and-compare layer specifically.

    _resolve_user_dir is layered: it first rejects names containing separators,
    "." and "..", then resolves the path and requires the result to be a direct
    child of the projects root. The string checks catch every input in the
    parametrised test above, so removing the parent check does not fail it --
    verified by mutation. This test targets that layer on its own.

    A symlink is the realistic way a resolved path lands outside the root while
    the name itself looks ordinary. Creating one needs privileges on Windows, so
    the test skips rather than failing where it cannot.
    """
    module, _, projects, _ = console

    outside = projects.parent / "outside-the-root"
    (outside / "secret").mkdir(parents=True, exist_ok=True)
    link = projects / "looks-like-a-user"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError, AttributeError):
        pytest.skip("symlink creation not permitted on this platform")

    assert module._resolve_user_dir("looks-like-a-user") is None, (
        "A directory link resolving outside the projects root was accepted. "
        "Export would have zipped it and delete would have removed it."
    )
