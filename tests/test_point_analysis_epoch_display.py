"""veeresh reported (2026-09-16): loading a saved Point Analysis case and
running it correctly uses the saved epoch for the simulation itself, but the
animation time scale on the results page shows today's date instead. Coverage
Analysis is unaffected.

Root cause: Coverage (globe()) caches the full "prepare" payload and reuses it
unconditionally on the "ready" render (use_cached_data), so the client's clock
always reflects exactly what was computed. Point Analysis (view()) only caches
that payload for const_mode == "live" -- Synthetic/GEO's "ready" render
re-calls the constellation engine a second time with the same requested
epoch, and trusted the engine's own echoed "start_iso" field for the client's
clock display. That field isn't guaranteed to be a faithful echo of the
request on every call, even though the satellite positions the engine returns
are still correctly propagated from the requested epoch -- so the display
could silently drift to "now" while the actual results stayed correct.

Fix: use the locally-resolved scenario epoch (start_dt, parsed directly from
the request's own "epoch" param) for the client's displayed clock, instead of
trusting the engine's echoed start_iso -- exactly what Coverage already does
via us.constellation_epoch for the same purpose.

These tests mock the constellation engine to return a DELIBERATELY WRONG
start_iso (simulating exactly the untrustworthy-echo scenario) while the
request's own "epoch" param is set to a distinctive, correct value, and
assert the final rendered config uses the correct one.
"""

import json
import os
import re

os.environ["TESTING"] = "1"

import pytest

import satellite_planner as sp
from satellite_planner import APP

CORRECT_EPOCH = "2020-03-15T00:00:00Z"
WRONG_ENGINE_ECHO = "2099-01-01T00:00:00Z"  # simulates the engine NOT echoing the request faithfully


def _mock_constellation_build_http(**kwargs):
    return {
        "period_s": 5760.0,
        "start_iso": WRONG_ENGINE_ECHO,  # deliberately wrong, to prove the fix ignores this
        "sat_payload": [
            {
                "id": "SAT-1",
                "positions": [CORRECT_EPOCH, 0.0, 0.0, 6928000.0, 0.0, 7500.0, 0.0],
            }
        ],
        "plane_meta": [{"base_raan_deg": 0.0}],
        "ring_series": [],
    }


def _mock_constellation_geo_build_http(**kwargs):
    return {
        "period_s": 86400.0,
        "start_iso": WRONG_ENGINE_ECHO,
        "sat_payload": [
            {
                "id": "GEO-1",
                "positions": [CORRECT_EPOCH, 42164000.0, 0.0, 0.0, 0.0, 0.0, 0.0],
            }
        ],
        "plane_meta": [],
        "ring_series": [],
    }


def _mock_radio_rf_log_http(sat_data, ground_lat_deg, ground_lon_deg, rf_params, **kwargs):
    return {"columns": ["time_iso", "rx_dbm"], "rows": [[CORRECT_EPOCH, -95.0]]}


def _extract_config(html: str) -> dict:
    match = re.search(r"data-config='(.*?)'\s+cesium-token", html) or re.search(r"data-config='(.*?)'", html)
    assert match, "data-config attribute not found in rendered point analysis page"
    raw = match.group(1).replace("&#39;", "'").replace("&amp;", "&")
    return json.loads(raw)


@pytest.fixture(autouse=True)
def _mock_engine(monkeypatch):
    monkeypatch.setattr(sp, "_constellation_build_http", _mock_constellation_build_http)
    monkeypatch.setattr(sp, "_constellation_geo_build_http", _mock_constellation_geo_build_http)
    monkeypatch.setattr(sp, "_radio_rf_log_http", _mock_radio_rf_log_http)


def _base_params(**overrides):
    params = {
        "const_mode": "synthetic",
        "epoch": CORRECT_EPOCH,
        "lat": "12.9716",
        "lon": "77.5946",
        "min_el_deg": "10",
        "eirp_dbw": "40",
        "rx_gain_dbi": "30",
        "frequency_ghz": "12",
        "antenna_model": "isotropic",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "clutter_percentile": "",
        "duration_h": "0.1",
        "step_s": "60",
    }
    params.update(overrides)
    return params


class TestPointAnalysisEpochDisplay:
    def test_synthetic_ready_page_shows_requested_epoch_not_engine_echo(self):
        with APP.test_client() as client:
            params = _base_params()
            prepare_resp = client.get("/view", query_string={**params, "prepare": "1"})
            body = prepare_resp.get_json()
            assert body.get("ready") is True, body

            ready_resp = client.get("/view", query_string={**params, "ready": "1", "run_id": body["run_id"]})
            assert ready_resp.status_code == 200
            config = _extract_config(ready_resp.data.decode("utf-8"))

        assert config["startIso"] == CORRECT_EPOCH, (
            f"expected the client's clock to use the requested epoch ({CORRECT_EPOCH}), "
            f"got {config['startIso']!r} (the engine's dishonest echo is {WRONG_ENGINE_ECHO!r})"
        )
        assert config["startIso"] != WRONG_ENGINE_ECHO

    def test_geo_ready_page_shows_requested_epoch_not_engine_echo(self):
        with APP.test_client() as client:
            params = _base_params(const_mode="geo", geo_source="manual")
            params["geo_satellites_json"] = json.dumps([{"name": "GEO-1", "lon": 74.0, "inc": 0.0}])
            prepare_resp = client.get("/view", query_string={**params, "prepare": "1"})
            body = prepare_resp.get_json()
            assert body.get("ready") is True, body

            ready_resp = client.get("/view", query_string={**params, "ready": "1", "run_id": body["run_id"]})
            assert ready_resp.status_code == 200
            config = _extract_config(ready_resp.data.decode("utf-8"))

        assert config["startIso"] == CORRECT_EPOCH, (
            f"expected the client's clock to use the requested epoch ({CORRECT_EPOCH}), "
            f"got {config['startIso']!r} (the engine's dishonest echo is {WRONG_ENGINE_ECHO!r})"
        )
        assert config["startIso"] != WRONG_ENGINE_ECHO
