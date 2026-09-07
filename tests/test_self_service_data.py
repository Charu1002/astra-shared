"""Self-service data export and deletion (SEC-031).

A user can take their own data out and delete it themselves, so a customer who
wants their data gone at the end of an evaluation does not have to ask TETCOS
and wait.

The property under test throughout is that **the subject comes from the session
and never from the request**. Accepting a subject from a caller is exactly the
defect F-4 recorded, and on these routes it would mean one user exporting or
deleting another user's data -- a worse outcome than the bug that was fixed.
"""

import io
import json
import shutil
import time
import zipfile

import pytest

import satellite_planner
from satellite_planner import APP, PROJECTS_DIR

ALICE = {"sub": "selfsvc-alice", "preferred_username": "alice", "username": "alice"}
BOB = {"sub": "selfsvc-bob", "preferred_username": "bob", "username": "bob"}


@pytest.fixture(autouse=True)
def _guards_live(monkeypatch):
    monkeypatch.setitem(APP.config, "TESTING", False)
    monkeypatch.setattr(satellite_planner, "DEV_AUTH_BYPASS", False)


@pytest.fixture(autouse=True)
def _clean():
    def _purge():
        for u in (ALICE, BOB):
            shutil.rmtree(PROJECTS_DIR / u["sub"], ignore_errors=True)

    _purge()
    yield
    _purge()


def _seed(user, project="Mission", token="TOKEN-SECRET"):
    base = PROJECTS_DIR / user["sub"]
    (base / project).mkdir(parents=True, exist_ok=True)
    (base / project / "result.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (base / satellite_planner.USER_SETTINGS_FILENAME).write_text(
        json.dumps({"CESIUM_TOKEN": token}), encoding="utf-8"
    )
    satellite_planner.record_account_login(user)


def _client(user):
    c = APP.test_client()
    with c.session_transaction() as sess:
        sess["user"] = dict(user)
        sess["auth_time"] = time.time()
    return c


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def test_summary_reports_only_the_callers_own_data():
    _seed(ALICE)
    _seed(BOB, project="BobProjectOne")
    _seed(BOB, project="BobProjectTwo")

    body = _client(ALICE).get("/api/my-data/summary").get_json()
    assert body["projects"] == 1, "Alice must not see Bob's project count"
    assert body["bytes"] > 0
    assert body["last_login"], "the account record should supply a login date"


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def test_export_returns_only_the_callers_own_files():
    _seed(ALICE, project="AliceMission")
    _seed(BOB, project="BobMission")

    response = _client(ALICE).get("/api/my-data/export")
    assert response.status_code == 200
    names = zipfile.ZipFile(io.BytesIO(response.data)).namelist()

    assert any("AliceMission" in n for n in names)
    assert not any("BobMission" in n for n in names), (
        "Alice's export contains Bob's data."
    )


def test_a_self_export_includes_the_users_own_api_tokens():
    """Their own credentials are theirs to take."""
    _seed(ALICE, token="ALICE-OWN-TOKEN")

    response = _client(ALICE).get("/api/my-data/export")
    archive = zipfile.ZipFile(io.BytesIO(response.data))
    assert satellite_planner.USER_SETTINGS_FILENAME in archive.namelist()
    assert b"ALICE-OWN-TOKEN" in archive.read(satellite_planner.USER_SETTINGS_FILENAME)


def test_an_administrator_export_withholds_the_users_api_tokens():
    """Otherwise data portability doubles as credential harvesting."""
    _seed(ALICE, token="ALICE-OWN-TOKEN")

    archive = zipfile.ZipFile(
        satellite_planner.build_user_data_archive(ALICE["sub"], redact_settings=True)
    )
    names = archive.namelist()

    assert satellite_planner.USER_SETTINGS_FILENAME not in names
    assert any(n.endswith(".REDACTED.txt") for n in names), (
        "The file must be replaced with a note, not silently dropped -- otherwise "
        "the export looks complete when it is not."
    )
    for name in names:
        assert b"ALICE-OWN-TOKEN" not in archive.read(name)


def test_export_requires_authentication():
    assert APP.test_client().get("/api/my-data/export").status_code in (301, 302, 401)


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


def test_delete_requires_the_username_typed_back():
    _seed(ALICE)
    client = _client(ALICE)

    assert client.post("/api/my-data/delete", json={}).status_code == 400
    assert client.post("/api/my-data/delete", json={"confirm": "wrong"}).status_code == 400
    assert (PROJECTS_DIR / ALICE["sub"]).exists(), "nothing may be removed without confirmation"


def test_delete_removes_only_the_callers_data():
    _seed(ALICE)
    _seed(BOB)

    response = _client(ALICE).post("/api/my-data/delete", json={"confirm": "alice"})
    assert response.status_code == 200

    assert not (PROJECTS_DIR / ALICE["sub"]).exists()
    assert (PROJECTS_DIR / BOB["sub"]).exists(), "Alice's deletion removed Bob's data."


def test_delete_reports_what_it_destroyed():
    """The audit record must state what was lost, not merely that a delete ran."""
    _seed(ALICE)

    body = _client(ALICE).post("/api/my-data/delete", json={"confirm": "alice"}).get_json()
    assert body["deleted"]["projects"] == 1
    assert body["deleted"]["files"] >= 2
    assert body["deleted"]["bytes"] > 0


def test_delete_requires_authentication():
    assert APP.test_client().post("/api/my-data/delete", json={"confirm": "alice"}).status_code in (
        301,
        302,
        401,
    )


def test_a_subject_supplied_in_the_request_is_ignored():
    """The decisive test. Alice asks to act on Bob and must act on herself.

    Every route here takes the subject from the session. If one ever accepted a
    caller-supplied subject, this fails -- and that is the F-4 defect returning
    on a route that exports and deletes entire accounts.
    """
    # Distinguishable project names, so the assertions below can actually tell
    # whose data came back. An earlier version of this test seeded both users
    # with the default name and asserted on a prefix that matched neither -- it
    # passed against a deliberately broken build.
    _seed(ALICE, project="AliceOnlyProject")
    _seed(BOB, project="BobOnlyProject")
    client = _client(ALICE)

    export = client.get(f"/api/my-data/export?sub={BOB['sub']}&user_id={BOB['sub']}")
    names = zipfile.ZipFile(io.BytesIO(export.data)).namelist()
    assert any("AliceOnlyProject" in n for n in names), "the caller's own data should be returned"
    assert not any("BobOnlyProject" in n for n in names), (
        "A caller-supplied subject reached the export path."
    )

    client.post(
        "/api/my-data/delete",
        json={"confirm": "alice", "sub": BOB["sub"], "user_id": BOB["sub"]},
    )
    assert (PROJECTS_DIR / BOB["sub"]).exists(), (
        "A caller-supplied subject reached the delete path."
    )
    assert not (PROJECTS_DIR / ALICE["sub"]).exists(), "the caller's own data should have gone"
