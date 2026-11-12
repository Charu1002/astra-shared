"""The Analysis "Min Elevation (deg)" is validated, not clamped (A0 review P2-2).

Since issue #131 it is the run's one elevation mask: satellite visibility, and
Earth-fixed target assignment. An invalid value used to run silently (nadir:
95 ran at 90, "abc" at 10, "nan" at 0) or, for Earth-fixed, failed with a
different RF error. Now /view (Point) and /globe (Coverage, GEO multibeam
included) reject it before the run, in every pointing mode, with the same
message as the CLI (cli_config.analysis_min_elevation).
"""

import pytest

import satellite_planner as sp
from cli_config import analysis_min_elevation, multibeam_min_elevation
from engine_client import _rf_to_payload
from satellite_planner import APP
from tests.test_access_report_run_window_live import _synthetic_params, engines  # noqa: F401
from tests.test_clutter_envelope_phase3 import _multibeam_prepare_params
from tests.test_country_boundary_filter import FIXED_COVERAGE_PARAMS, _prepare_fixed_run

INVALID = ["95", "-3", "90.5", "abc", "nan", "inf", "-inf", "true"]

EARTH_FIXED = {
    "pointing_mode": "earth_fixed",
    "assignment_rule": "highest_elevation",
    "max_steer_deg": "60",
    "targets_json": '[{"target_id": "t1", "label": "T1", "target_lat": 12.0, "target_lon": 78.0}]',
}


def _message(mode: str, value: str) -> str:
    return f"analysis.{mode}.min_el must be a finite number between 0 and 90 (got {value!r})"


# --- the shared rule (cli_config) ------------------------------------------


@pytest.mark.parametrize(
    "value, want", [(None, 10.0), ("", 10.0), ("0", 0.0), ("90", 90.0), ("12.5", 12.5), (25, 25.0)]
)
def test_a_valid_or_missing_value_is_accepted(value, want):
    assert analysis_min_elevation(value, "analysis.point.min_el") == want


@pytest.mark.parametrize("value", [*INVALID, True, False, float("nan"), 90.000001, -0.1, [10]])
def test_an_invalid_value_is_rejected_with_the_field_name(value):
    with pytest.raises(ValueError) as exc:
        analysis_min_elevation(value, "analysis.point.min_el")
    assert str(exc.value).startswith("analysis.point.min_el must be a finite number between 0 and 90 (got ")


def test_the_multibeam_message_is_unchanged():
    with pytest.raises(ValueError) as exc:
        multibeam_min_elevation("95")
    assert str(exc.value) == "analysis.coverage.min_el must be a finite number between 0 and 90 (got '95')"


# --- Point: /view -----------------------------------------------------------


def _record_rf_log_calls(monkeypatch):
    calls = []
    real = sp._radio_rf_log_http

    def rf_log(sat_data, lat, lon, rf, **kwargs):
        calls.append(rf.get("min_el_deg"))
        return real(sat_data, lat, lon, rf, **kwargs)

    monkeypatch.setattr(sp, "_radio_rf_log_http", rf_log)
    return calls


@pytest.mark.parametrize("pointing", [{}, EARTH_FIXED], ids=["nadir", "earth_fixed"])
@pytest.mark.parametrize("value", INVALID)
def test_point_rejects_an_invalid_min_elevation_before_the_run(engines, monkeypatch, pointing, value):  # noqa: F811
    calls = _record_rf_log_calls(monkeypatch)
    with APP.test_client() as client:
        params = {**_synthetic_params(min_el_deg=value, **pointing), "prepare": "1"}
        response = client.get("/view", query_string=params)
        assert response.status_code == 400
        assert response.get_json() == {"ready": False, "error": _message("point", value)}
        progress = sp.get_user_state(str(sp.DEV_BYPASS_USER["sub"])).progress
        assert progress.error == _message("point", value) and progress.complete
    assert calls == []


@pytest.mark.parametrize("value", ["0", "25", "90", ""])
def test_point_still_runs_with_a_valid_or_blank_min_elevation(engines, value):  # noqa: F811
    with APP.test_client() as client:
        body = client.get("/view", query_string={**_synthetic_params(min_el_deg=value), "prepare": "1"}).get_json()
    assert body.get("ready") is True, body


# --- Coverage: /globe -------------------------------------------------------


def _globe(user: str, params: dict):
    with APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": user}
        return client.get("/globe", query_string=params)


@pytest.mark.parametrize("pointing", [{}, EARTH_FIXED], ids=["nadir", "earth_fixed"])
@pytest.mark.parametrize("value", INVALID)
def test_coverage_rejects_an_invalid_min_elevation_before_the_run(monkeypatch, pointing, value):
    monkeypatch.setattr(sp, "build_coverage_grid", lambda *a, **k: pytest.fail("the grid must not be built"))
    user = f"p2-2-coverage-{value}-{bool(pointing)}"
    response = _globe(user, {**FIXED_COVERAGE_PARAMS, **pointing, "min_el_deg": value})
    assert response.status_code == 400
    assert response.get_json() == {"ready": False, "error": _message("coverage", value)}
    progress = sp.get_user_state(user).progress
    assert progress.error == _message("coverage", value) and progress.complete


def test_geo_multibeam_coverage_rejects_an_invalid_min_elevation(monkeypatch):
    monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", lambda **k: pytest.fail("multibeam must not run"))
    response = _globe("p2-2-multibeam", {**_multibeam_prepare_params(), "min_el_deg": "95"})
    assert response.status_code == 400
    assert response.get_json() == {"ready": False, "error": _message("coverage", "95")}


@pytest.mark.parametrize("value", ["0", "25", "90", ""])
def test_coverage_still_runs_with_a_valid_or_blank_min_elevation(monkeypatch, value):
    written, _payload = _prepare_fixed_run(monkeypatch, f"p2-2-coverage-ok-{value}", min_el_deg=value)
    assert written


# --- one mask: blank means 10, and an RF min_elevation_deg is ignored --------
# Review 153-A: a blank Analysis value ran at the parser's 5 deg path default.
# Review 153-E: a request's RF min_elevation_deg overrode the Analysis value.


def _record_engine_mask(monkeypatch):
    """Record the mask each Point rf-log request would send to the engine."""
    sent = []
    real = sp._radio_rf_log_http

    def rf_log(sat_data, lat, lon, rf, **kwargs):
        sent.append(_rf_to_payload(rf)["min_elevation_deg"])
        return real(sat_data, lat, lon, rf, **kwargs)

    monkeypatch.setattr(sp, "_radio_rf_log_http", rf_log)
    return sent


def _record_route_parses(monkeypatch):
    """Record (default, RF min_elevation_deg) for each run parse, not the validation-only one."""
    calls = []
    real = sp.parse_rf_params

    def parse(params, *args, **kwargs):
        if not kwargs.get("collect_errors"):
            calls.append((kwargs.get("path_default_min_elevation_deg"), params.get("min_elevation_deg")))
        return real(params, *args, **kwargs)

    monkeypatch.setattr(sp, "parse_rf_params", parse)
    return calls


@pytest.mark.parametrize("pointing", [{}, EARTH_FIXED], ids=["nadir", "earth_fixed"])
def test_point_runs_a_blank_min_elevation_at_10(engines, monkeypatch, pointing):  # noqa: F811
    sent = _record_engine_mask(monkeypatch)
    with APP.test_client() as client:
        params = {**_synthetic_params(min_el_deg="", **pointing), "prepare": "1"}
        body = client.get("/view", query_string=params).get_json()
    assert body.get("ready") is True, body
    assert sent and all(value == 10.0 for value in sent), sent


def test_earth_fixed_point_ignores_an_rf_min_elevation(engines, monkeypatch):  # noqa: F811
    sent = _record_engine_mask(monkeypatch)
    with APP.test_client() as client:
        params = {**_synthetic_params(min_el_deg="15", min_elevation_deg="25", **EARTH_FIXED), "prepare": "1"}
        body = client.get("/view", query_string=params).get_json()
    assert body.get("ready") is True, body
    assert sent and all(value == 15.0 for value in sent), sent


def test_coverage_parses_with_a_10_default_and_without_the_rf_min_elevation(monkeypatch):
    calls = _record_route_parses(monkeypatch)
    written, _payload = _prepare_fixed_run(monkeypatch, "p2-2-coverage-one-mask", min_el_deg="", min_elevation_deg="25")
    assert written
    assert calls and all(call == (10.0, None) for call in calls), calls
