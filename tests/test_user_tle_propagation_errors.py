"""Regression coverage for issue #165's live TLE failure diagnostics."""

from __future__ import annotations

import pytest

import satellite_planner as sp
from tests.test_country_boundary_filter import FIXED_COVERAGE_PARAMS
from tests.test_saved_tle_rerun_binding import POINT_LIVE


def test_live_tle_failure_message_identifies_the_actual_source(monkeypatch):
    """A wrong source branch would misleadingly tell user TLE runs to check a fetch."""
    monkeypatch.setattr(sp, "HAS_SGP4", True)

    assert sp._live_tle_load_error("category", 0, "Starlink", 52) == (
        "No satellites loaded for Starlink (category 52). "
        "TLE fetch may have failed; check constellation engine logs."
    )
    assert sp._live_tle_load_error("tle_list", 2, "User TLEs", 52) == (
        "None of the 2 validated TLE records could be propagated."
    )
    assert sp._live_tle_load_error("ids_names", 2, "Selected satellites", 52) == (
        "None of the 2 validated TLE records could be propagated."
    )


def test_live_tle_failure_message_reports_missing_sgp4(monkeypatch):
    """Removing SGP4 must not turn into a false constellation-fetch failure."""
    monkeypatch.setattr(sp, "HAS_SGP4", False)

    assert sp._live_tle_load_error("tle_list", 2, "User TLEs", 52) == "SGP4 is not installed on the server."


def test_builder_reports_bad_tle_skip_count_and_first_norad_id(monkeypatch, caplog):
    """Dropping a malformed record must remain visible even when another record succeeds."""

    class FakeSatrec:
        @classmethod
        def twoline2rv(cls, line1, _line2, _gravity):
            if line1 == "bad":
                raise ValueError("invalid TLE line")
            return object()

    user_id = "issue-165-skip-test"
    monkeypatch.setattr(sp, "HAS_SGP4", True)
    monkeypatch.setattr(sp, "Satrec", FakeSatrec)
    sp._USER_STATES.pop(user_id, None)
    caplog.set_level("WARNING", logger=sp.APP.logger.name)

    satellites = sp.build_live_coverage_constellation(
        category_id=52,
        max_sats=2,
        preloaded_tles=[
            {"norad_id": 12345, "satname": "BAD", "line1": "bad", "line2": "bad"},
            {"norad_id": 25544, "satname": "GOOD", "line1": "good", "line2": "good"},
        ],
        user_id=user_id,
    )

    assert [satellite["satnum"] for satellite in satellites] == [25544]
    assert "1 record skipped" in sp.get_user_state(user_id).progress.messages[-2]
    assert "12345" in sp.get_user_state(user_id).progress.messages[-2]
    assert "1 record skipped" in caplog.text
    assert "12345" in caplog.text


@pytest.mark.parametrize(
    ("live_source", "expected"),
    [
        ("category", "No satellites loaded for Starlink (category 52). TLE fetch may have failed; check constellation engine logs."),
        ("tle_list", "None of the 2 validated TLE records could be propagated."),
        ("ids_names", "None of the 2 validated TLE records could be propagated."),
    ],
)
def test_coverage_empty_live_constellation_reports_its_source(monkeypatch, live_source, expected):
    """Coverage must turn an empty builder result into the source-specific error."""
    user_id = f"issue-165-coverage-{live_source}"
    monkeypatch.setattr(sp, "HAS_SGP4", True)
    monkeypatch.setattr(sp, "build_live_coverage_constellation", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        sp,
        "_load_new_live_payload",
        lambda _params: {
            "provider": "user_tle",
            "satellites": [
                {"norad_id": 12345, "satname": "ONE", "line1": "one", "line2": "one"},
                {"norad_id": 25544, "satname": "TWO", "line1": "two", "line2": "two"},
            ],
        },
    )
    sp._USER_STATES.pop(user_id, None)

    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": user_id}
        response = client.get(
            "/globe",
            query_string={
                **FIXED_COVERAGE_PARAMS,
                "const_mode": "live",
                "live_constellation": "52",
                "live_source": live_source,
                "tle_source": "celestrak",
                "max_sats": "10",
                "prepare": "1",
            },
            headers={"X-Astra-Loading-Prepare": "1"},
        )

    assert response.get_json()["error"] == expected


def test_point_prepare_announces_final_user_tle_mode_name(monkeypatch):
    """Printing the mode before payload loading would regress this to Starlink."""
    user_id = "issue-165-point-mode"
    monkeypatch.setattr(sp, "HAS_SGP4", True)
    monkeypatch.setattr(sp, "build_live_coverage_constellation", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        sp,
        "_load_new_live_payload",
        lambda _params: {
            "provider": "user_tle",
            "satellites": [{"norad_id": 25544, "satname": "ISS", "line1": "one", "line2": "two"}],
        },
    )
    sp._USER_STATES.pop(user_id, None)

    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": user_id}
        response = client.get(
            "/view",
            query_string={**POINT_LIVE, "live_source": "tle_list", "prepare": "1"},
            headers={"X-Astra-Loading-Prepare": "1"},
        )

    assert response.get_json()["error"] == "No satellites found"
    messages = sp.get_user_state(user_id).progress.messages
    assert "Mode: Live User TLEs satellites" in messages
    assert "Mode: Live Starlink satellites" not in messages
