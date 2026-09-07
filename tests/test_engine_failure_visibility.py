"""Engine failures must be visible without reading stderr on the host.

Every engine call in engine_client falls back to in-process computation when
the HTTP call fails. That is worth keeping -- the application stays usable when
an engine is down. What was wrong was the reporting: each site logged a single
logger.warning and returned None, so a completely broken engine was
indistinguishable from a healthy one from outside the process.

On 10 August 2026 coverage returned 502 and point analysis did not, which made
the engines look implicated. They were not; the cause was response-header size.
But nothing could confirm the engines were fine, because a failing engine
produces no outward signal. These tests are what makes that answerable.

Three properties, in order of how much they matter:

  1. a token mismatch is logged at ERROR with the remediation, because it is a
     configuration fault that never fixes itself and fails every call;
  2. the failure is retained and published on /health;
  3. a later success clears it, so /health does not report a fault that has
     already been fixed.
"""

import logging

import pytest
import requests

import engine_client
import satellite_planner
from satellite_planner import APP


@pytest.fixture(autouse=True)
def _clean_failures():
    """Failures live in module state; do not leak between tests."""
    engine_client.record_engine_success("radio")
    engine_client.record_engine_success("constellation")
    yield
    engine_client.record_engine_success("radio")
    engine_client.record_engine_success("constellation")


def _http_error(status: int) -> requests.exceptions.HTTPError:
    response = requests.Response()
    response.status_code = status
    return requests.exceptions.HTTPError(f"{status} Error", response=response)


# --- classification -------------------------------------------------------


@pytest.mark.parametrize(
    "exc, expected",
    [
        (_http_error(401), engine_client.FAILURE_AUTH),
        (_http_error(403), engine_client.FAILURE_AUTH),
        (_http_error(500), engine_client.FAILURE_HTTP),
        (requests.exceptions.ConnectionError("refused"), engine_client.FAILURE_UNREACHABLE),
        (requests.exceptions.Timeout("timed out"), engine_client.FAILURE_TIMEOUT),
        (ValueError("nonsense"), engine_client.FAILURE_OTHER),
    ],
)
def test_failures_are_classified_by_cause(exc, expected):
    assert engine_client._classify_failure(exc) == expected


# --- log level and remediation --------------------------------------------


def test_a_token_mismatch_logs_at_error_with_the_remediation(caplog):
    """The 401 case is the one that must not be missable in a log."""
    with caplog.at_level(logging.WARNING, logger="engine_client"):
        kind = engine_client.record_engine_failure("radio", "coverage", _http_error(401))

    assert kind == engine_client.FAILURE_AUTH
    records = [r for r in caplog.records if r.name == "engine_client"]
    assert records, "the failure produced no log record at all"
    assert records[-1].levelno == logging.ERROR, (
        "a token mismatch fails every engine call and never self-heals; "
        "it must not be a warning buried among transient ones"
    )
    message = records[-1].getMessage()
    assert "ENGINE_SECRET_TOKEN" in message, "the log must name the thing to fix"
    assert "falling back to in-process" in message.lower()


def test_an_unreachable_engine_logs_at_error(caplog):
    with caplog.at_level(logging.WARNING, logger="engine_client"):
        engine_client.record_engine_failure(
            "radio", "coverage", requests.exceptions.ConnectionError("refused")
        )

    records = [r for r in caplog.records if r.name == "engine_client"]
    assert records[-1].levelno == logging.ERROR
    assert "not accepting connections" in records[-1].getMessage()


def test_a_timeout_stays_a_warning(caplog):
    """Transient by nature -- raising it to ERROR would devalue the real ones."""
    with caplog.at_level(logging.WARNING, logger="engine_client"):
        engine_client.record_engine_failure(
            "radio", "coverage", requests.exceptions.Timeout("slow")
        )

    records = [r for r in caplog.records if r.name == "engine_client"]
    assert records[-1].levelno == logging.WARNING


# --- retained state --------------------------------------------------------


def test_the_failure_is_retained_with_enough_detail_to_act_on():
    engine_client.record_engine_failure("radio", "coverage", _http_error(401))

    snapshot = engine_client.engine_failures()

    assert "radio" in snapshot
    entry = snapshot["radio"]
    assert entry["kind"] == engine_client.FAILURE_AUTH
    assert entry["operation"] == "coverage"
    assert entry["status_code"] == 401
    assert entry["at"] > 0


def test_repeated_failures_of_the_same_kind_are_counted():
    """A count separates a blip from a service that has been down all morning."""
    for _ in range(3):
        engine_client.record_engine_failure("radio", "coverage", _http_error(401))

    assert engine_client.engine_failures()["radio"]["consecutive"] == 3


def test_a_different_kind_restarts_the_count():
    engine_client.record_engine_failure("radio", "coverage", _http_error(401))
    engine_client.record_engine_failure(
        "radio", "coverage", requests.exceptions.Timeout("slow")
    )

    entry = engine_client.engine_failures()["radio"]
    assert entry["kind"] == engine_client.FAILURE_TIMEOUT
    assert entry["consecutive"] == 1


def test_engines_are_tracked_separately():
    engine_client.record_engine_failure("radio", "coverage", _http_error(401))

    snapshot = engine_client.engine_failures()
    assert "radio" in snapshot
    assert "constellation" not in snapshot, "one engine failing is not both"


def test_a_success_clears_the_remembered_failure():
    """Otherwise /health reports a fault that was fixed an hour ago."""
    engine_client.record_engine_failure("radio", "coverage", _http_error(401))
    assert engine_client.engine_failures()

    engine_client.record_engine_success("radio")

    assert "radio" not in engine_client.engine_failures()


# --- /health ---------------------------------------------------------------


def test_health_is_quiet_when_the_engines_are_working(monkeypatch):
    monkeypatch.setitem(APP.config, "TESTING", True)
    client = APP.test_client()

    body = client.get("/health").get_json()

    assert body["status"] == "ok"
    assert "engines" not in body, "no failure should mean no noise"


def test_health_reports_a_failing_engine(monkeypatch):
    """The whole point: answerable without shell access to the host."""
    monkeypatch.setitem(APP.config, "TESTING", True)
    engine_client.record_engine_failure("radio", "coverage", _http_error(401))
    client = APP.test_client()

    response = client.get("/health")
    body = response.get_json()

    assert response.status_code == 200, (
        "a fallback-covered engine failure is degradation, not an outage; "
        "deploy.ps1 waits on this endpoint and must not be blocked by it"
    )
    assert body["status"] == "ok"
    assert body["engines"]["degraded"] is True
    assert body["engines"]["detail"]["radio"]["kind"] == engine_client.FAILURE_AUTH
    assert body["engines"]["detail"]["radio"]["operation"] == "coverage"


def test_health_stops_reporting_once_the_engine_recovers(monkeypatch):
    monkeypatch.setitem(APP.config, "TESTING", True)
    engine_client.record_engine_failure("radio", "coverage", _http_error(401))
    client = APP.test_client()
    assert "engines" in client.get("/health").get_json()

    engine_client.record_engine_success("radio")

    assert "engines" not in client.get("/health").get_json()


# --- every call site is wired ---------------------------------------------


def test_no_engine_call_site_still_reports_only_through_a_bare_logger():
    """A new fallback added later must not go back to being invisible.

    This reads the source rather than exercising each of the nineteen call
    sites, which would need nineteen fakes. It is the cheapest guard against
    the pattern coming back, and the pattern is the actual defect.
    """
    source = (satellite_planner.REPO_ROOT / "engine_client.py").read_text(encoding="utf-8")

    offenders = [
        line.strip()
        for line in source.splitlines()
        if "HTTP call failed" in line and "record_engine_failure" not in line
    ]

    assert not offenders, (
        "these fallback sites still log without recording the failure, so a "
        "broken engine stays invisible on /health:\n  " + "\n  ".join(offenders)
    )
