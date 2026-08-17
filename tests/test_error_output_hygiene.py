"""Filesystem errors must not disclose server paths to the client (SEC-015, F-8).

`OSError` carries the path that failed. Returned to the browser, that discloses
the deployment root, the directory layout and -- because project storage is
keyed on the identity-provider subject -- another user's subject identifier, to
anyone who can provoke a file error.

These tests exist because the fix was not covered by anything. The full suite
passed with `uuid` unimported and `_filesystem_error` therefore raising
`NameError` on every call: nothing exercised those handlers. Ruff caught it;
the tests did not. That is the gap this file closes.
"""

import json
import shutil
import time
from pathlib import Path

import pytest

import satellite_planner
from satellite_planner import APP, PROJECTS_DIR

USER = {"sub": "error-hygiene-user", "preferred_username": "erin", "username": "erin"}

# A plausible OSError, carrying exactly the kind of path that must not escape.
LEAKY = OSError(
    13, "Permission denied",
    "/srv/deploy/app/ui/projects/some-other-users-subject/Mission/config.json",
)


@pytest.fixture(autouse=True)
def _guards_live(monkeypatch):
    monkeypatch.setitem(APP.config, "TESTING", False)
    monkeypatch.setattr(satellite_planner, "DEV_AUTH_BYPASS", False)


@pytest.fixture(autouse=True)
def _clean():
    shutil.rmtree(PROJECTS_DIR / USER["sub"], ignore_errors=True)
    yield
    shutil.rmtree(PROJECTS_DIR / USER["sub"], ignore_errors=True)


@pytest.fixture
def client():
    c = APP.test_client()
    with c.session_transaction() as sess:
        sess["user"] = dict(USER)
        sess["auth_time"] = time.time()
    return c


def test_helper_returns_a_reference_and_withholds_the_path():
    with APP.test_request_context("/"):
        response, status = satellite_planner._filesystem_error("Failed to load the project", LEAKY)
        body = response.get_json()

    assert status == 500
    assert "Reference:" in body["error"], "the caller needs an id to quote to support"
    assert "Permission denied" not in body["error"]
    assert "projects" not in body["error"]
    assert "some-other-users-subject" not in body["error"], (
        "the failing path names another user's subject; it must not be returned"
    )


def test_the_reference_is_unique_per_call():
    """Two failures must be distinguishable in the log."""
    with APP.test_request_context("/"):
        a = satellite_planner._filesystem_error("x", LEAKY)[0].get_json()["error"]
        b = satellite_planner._filesystem_error("x", LEAKY)[0].get_json()["error"]
    assert a != b


def test_the_detail_is_logged_server_side(caplog):
    """Withheld from the response, not discarded -- otherwise support is blind."""
    with APP.test_request_context("/"), caplog.at_level("ERROR"):
        satellite_planner._filesystem_error("Failed to load the project", LEAKY)

    logged = caplog.text
    assert "Failed to load the project" in logged
    assert "some-other-users-subject" in logged, (
        "the path must reach the server log; only the response withholds it"
    )


def test_a_real_load_failure_does_not_leak_the_path(client, monkeypatch):
    """End to end through a route, not just the helper in isolation."""
    base = PROJECTS_DIR / USER["sub"] / "Mission"
    base.mkdir(parents=True, exist_ok=True)
    (base / "config.json").write_text(json.dumps({"name": "Mission"}), encoding="utf-8")

    real_open = Path.read_text

    def _explode(self, *args, **kwargs):
        if self.name == "config.json":
            raise LEAKY
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _explode)

    response = client.get("/load_project/Mission")
    body = response.get_data(as_text=True)

    assert "some-other-users-subject" not in body
    assert "/srv/deploy" not in body
    assert "Permission denied" not in body


def test_no_filesystem_handler_still_interpolates_the_exception():
    """Guards against a new handler reintroducing the pattern.

    Greps the source for the shape that was removed. Crude, but it catches the
    case the route tests cannot: a handler added later that formats an OSError
    straight into a response.
    """
    import re

    source = Path(satellite_planner.__file__).read_text(encoding="utf-8")
    offenders = []
    for match in re.finditer(r"except OSError as (\w+):\n(.*?)(?=\n    \w|\nclass |\ndef )", source, re.S):
        name, block = match.group(1), match.group(2)
        for line in block.splitlines():
            # Only a line that RETURNS the exception matters. print() and
            # logging calls interpolating it are server-side and are the
            # correct place for the detail to go -- an earlier version of this
            # test flagged those too and failed against correct code.
            if not line.lstrip().startswith("return"):
                continue
            if f"str({name})" in line or f"{{{name}}}" in line:
                offenders.append(line.strip()[:90])

    assert not offenders, (
        "An OSError is being returned to the client instead of going through "
        f"_filesystem_error: {offenders}"
    )
