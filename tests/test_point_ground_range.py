"""An out-of-range Point ground point is rejected before the run starts (R3-03).

The radio engine now rejects an observer outside lat [-90, 90] / lon
[-180, 180], so the UI must stop such a run up front with a clear message
instead of starting it and failing on the engine's 400.
"""

import pytest

import satellite_planner as sp
from satellite_planner import APP
from tests.test_access_report_run_window_live import _synthetic_params, engines  # noqa: F401


def _record_rf_log_calls(monkeypatch):
    real = sp._radio_rf_log_http
    calls = []

    def rf_log(sat_data, lat, lon, rf, **kwargs):
        calls.append((lat, lon))
        return real(sat_data, lat, lon, rf, **kwargs)

    monkeypatch.setattr(sp, "_radio_rf_log_http", rf_log)
    return calls


@pytest.mark.parametrize(
    "ground, message",
    [
        ({"lat": "90.5"}, "Point latitude must be between -90 and 90 degrees."),
        ({"lat": "-95"}, "Point latitude must be between -90 and 90 degrees."),
        ({"lon": "200"}, "Point longitude must be between -180 and 180 degrees."),
        ({"lon": "-180.5"}, "Point longitude must be between -180 and 180 degrees."),
        ({"lat": "abc"}, "Point latitude must be between -90 and 90 degrees."),
        ({"lon": "nan"}, "Point longitude must be between -180 and 180 degrees."),
    ],
)
def test_an_out_of_range_ground_point_is_rejected_before_the_run(engines, monkeypatch, ground, message):  # noqa: F811
    calls = _record_rf_log_calls(monkeypatch)
    with APP.test_client() as client:
        response = client.get("/view", query_string={**_synthetic_params(**ground), "prepare": "1"})
        assert response.status_code == 400
        assert response.get_json() == {"ready": False, "error": message}
        progress = sp.get_user_state(str(sp.DEV_BYPASS_USER["sub"])).progress
        assert progress.error == message and progress.complete
    assert calls == []


@pytest.mark.parametrize(
    "ground",
    [{"lat": "90", "lon": "-180"}, {"lat": "-90", "lon": "180"}, {"lat": "", "lon": ""}, {}],
)
def test_an_in_range_or_blank_ground_point_still_runs(engines, monkeypatch, ground):  # noqa: F811
    calls = _record_rf_log_calls(monkeypatch)
    params = _synthetic_params(**ground)
    for key in ("lat", "lon"):
        if key not in ground:
            params.pop(key)
    with APP.test_client() as client:
        body = client.get("/view", query_string={**params, "prepare": "1"}).get_json()
    assert body.get("ready") is True, body
    expected = (
        float(ground.get("lat") or 12.9716),
        float(ground.get("lon") or 77.5946),
    )
    assert calls == [expected]  # blank/absent keeps the form default, as before
