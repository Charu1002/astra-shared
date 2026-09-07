"""Tests for the per-user account record (SEC-031).

`projects/<sub>/account.json` is stamped at login and read by the management
console's user page, so an administrator can see who owns each project folder
and how long it has been dormant before deciding what to delete.

Deletion here is a human decision -- there is no automatic expiry -- which is
precisely why the dates have to be trustworthy. Most of what is asserted below
is about the record staying correct under conditions that would quietly corrupt
it: repeat logins, a truncated file, a missing subject, an unwritable directory.
"""

import json
import shutil

import pytest

import satellite_planner
from satellite_planner import ACCOUNT_RECORD_FILENAME, PROJECTS_DIR, record_account_login

SUB = "account-record-test-user"
USER = {
    "sub": SUB,
    "preferred_username": "alice",
    "email": "alice@example.com",
    "name": "Alice Example",
    "username": "alice",
}


@pytest.fixture(autouse=True)
def _clean():
    shutil.rmtree(PROJECTS_DIR / SUB, ignore_errors=True)
    yield
    shutil.rmtree(PROJECTS_DIR / SUB, ignore_errors=True)


def _record():
    return json.loads((PROJECTS_DIR / SUB / ACCOUNT_RECORD_FILENAME).read_text(encoding="utf-8"))


def test_login_writes_the_account_record():
    record_account_login(USER)

    data = _record()
    assert data["sub"] == SUB
    assert data["username"] == "alice"
    assert data["email"] == "alice@example.com"
    assert data["last_login"].endswith("Z"), "timestamps must be UTC and explicit"
    assert data["first_seen"] == data["last_login"], "first login sets both"
    assert data["login_count"] == 1


def test_repeat_logins_preserve_first_seen_and_increment_the_count():
    record_account_login(USER)
    first = _record()
    record_account_login(USER)
    second = _record()

    assert second["first_seen"] == first["first_seen"], (
        "first_seen must survive later logins; it is how account age is shown."
    )
    assert second["login_count"] == 2
    assert second["last_login"] >= first["last_login"]


def test_a_corrupt_record_is_replaced_rather_than_blocking_the_write():
    """Losing a login count matters less than losing the date."""
    base = PROJECTS_DIR / SUB
    base.mkdir(parents=True, exist_ok=True)
    (base / ACCOUNT_RECORD_FILENAME).write_text("{ this is not json", encoding="utf-8")

    record_account_login(USER)

    data = _record()
    assert data["username"] == "alice"
    assert data["login_count"] == 1, "a corrupt record restarts the count rather than failing"


def test_no_temp_file_is_left_behind():
    """The write is atomic; a stray .tmp would be read by nothing and confuse everyone."""
    record_account_login(USER)
    leftovers = list((PROJECTS_DIR / SUB).glob("*.tmp"))
    assert not leftovers, f"temporary files left behind: {leftovers}"


def test_a_user_with_no_subject_is_ignored_silently():
    """Defensive: no sub means no folder to key on."""
    record_account_login({"preferred_username": "nobody"})
    record_account_login({})
    record_account_login(None)  # must not raise


def test_a_write_failure_does_not_propagate(monkeypatch):
    """A full disk or a permissions fault must never stop anyone signing in.

    This is the property that matters most in this file: the record is a
    convenience for administrators, and it must not be able to take the
    application's login flow down with it.
    """
    def _boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(satellite_planner, "get_account_record_path", _boom)
    record_account_login(USER)  # must not raise


def test_the_record_filename_cannot_collide_with_a_project():
    """Project folders sit at the same level as this file.

    Without the reservation a user could create a project called
    "account.json" and the two would fight over the same path.
    """
    assert ACCOUNT_RECORD_FILENAME.lower() in satellite_planner.RESERVED_PROJECT_NAMES
    assert satellite_planner.USER_SETTINGS_FILENAME.lower() in satellite_planner.RESERVED_PROJECT_NAMES
