"""Point analysis goes through the loading page in every mode.

With nginx's proxy_read_timeout at 300 s, Coverage kept working on large runs
but Point Analysis returned 504. Coverage always routes through /globe_loading:
if nginx drops the prepare request, the loading page's progress poll still
opens the ready page once the server finishes. Point Analysis only did that
for live and GEO-manual; Synthetic, Fixed and GEO preset/live loaded /view
directly, running the whole computation inside the page request.

Fix: every non-replay /view request redirects to /view_loading, and prepare
caches the built view for all modes so the ready render restores it instead of
calling the constellation and radio engines a second time.

These tests prove: (a) a direct Synthetic /view load redirects to the loading
page, (b) prepare + ready calls each engine exactly once and the ready page
carries the prepared satellites and rx series, (c) Fixed mode restores its
satellite position for the header, and (d) a cache from a different mode is
never reused.
"""

import json
import os
import re

os.environ["TESTING"] = "1"

import pytest

import satellite_planner as sp
from satellite_planner import APP

EPOCH = "2020-03-15T00:00:00Z"
RF_COLUMNS = ["timestamp", "sat_id", "received_power_dbm"]
RF_ROWS = [[EPOCH, "SAT-1", -95.0]]


def _extract_config(html: str) -> dict:
    match = re.search(r"data-config='(.*?)'\s+cesium-token", html) or re.search(r"data-config='(.*?)'", html)
    assert match, "data-config attribute not found in rendered point analysis page"
    raw = match.group(1).replace("&#39;", "'").replace("&amp;", "&")
    return json.loads(raw)


@pytest.fixture
def engine_calls(monkeypatch):
    calls = {"build": 0, "geo": 0, "rf": 0}

    def _build(**kwargs):
        calls["build"] += 1
        return {
            "period_s": 5760.0,
            "start_iso": EPOCH,
            "sat_payload": [{"id": "SAT-1", "positions": [EPOCH, 0.0, 0.0, 6928000.0, 0.0, 7500.0, 0.0]}],
            "plane_meta": [{"base_raan_deg": 0.0}],
            "ring_series": [],
        }

    def _geo_build(**kwargs):
        calls["geo"] += 1
        return {
            "period_s": 86400.0,
            "start_iso": EPOCH,
            "sat_payload": [{"id": "GEO-1", "positions": [EPOCH, 42164000.0, 0.0, 0.0, 0.0, 0.0, 0.0]}],
            "plane_meta": [],
            "ring_series": [],
        }

    def _rf_log(sat_data, ground_lat_deg, ground_lon_deg, rf_params, **kwargs):
        calls["rf"] += 1
        return {"columns": RF_COLUMNS, "rows": RF_ROWS}

    monkeypatch.setattr(sp, "_constellation_build_http", _build)
    monkeypatch.setattr(sp, "_constellation_geo_build_http", _geo_build)
    monkeypatch.setattr(sp, "_radio_rf_log_http", _rf_log)
    return calls


def _params(**overrides):
    params = {
        "const_mode": "synthetic",
        "epoch": EPOCH,
        "lat": "12.9716",
        "lon": "77.5946",
        "min_el_deg": "10",
        "eirp_dbw": "40",
        "rx_gain_dbi": "30",
        "frequency_ghz": "12",
        "antenna_model": "isotropic",
        "duration_h": "0.1",
        "step_s": "60",
        "num_planes": "2",
        "sats_per_plane": "3",
    }
    params.update(overrides)
    return params


def _prepare_then_ready(client, params):
    prepare_resp = client.get("/view", query_string={**params, "prepare": "1"})
    assert prepare_resp.get_json().get("ready") is True, prepare_resp.get_json()
    ready_resp = client.get("/view", query_string={**params, "ready": "1"})
    assert ready_resp.status_code == 200
    return ready_resp.data.decode("utf-8")


class TestDirectLoadRedirectsToLoadingPage:
    @pytest.mark.parametrize("const_mode", ["synthetic", "fixed", "geo"])
    def test_non_live_modes_redirect(self, engine_calls, const_mode):
        with APP.test_client() as client:
            resp = client.get("/view", query_string=_params(const_mode=const_mode, geo_source="preset"))
        assert resp.status_code == 302
        assert resp.headers["Location"].startswith("/view_loading?")
        assert engine_calls == {"build": 0, "geo": 0, "rf": 0}


class TestReadyRestoresPreparedView:
    def test_synthetic_engines_called_once(self, engine_calls):
        with APP.test_client() as client:
            html = _prepare_then_ready(client, _params())
        assert engine_calls["build"] == 1
        assert engine_calls["rf"] == 1
        config = _extract_config(html)
        assert config["startIso"] == EPOCH
        assert [s["id"] for s in config["satellites"]] == ["SAT-1"]
        assert config["rxPowerSeries"] == {"SAT-1": [[EPOCH, -95.0]]}

    def test_geo_manual_engines_called_once(self, engine_calls):
        params = _params(
            const_mode="geo",
            geo_source="manual",
            geo_satellites_json=json.dumps([{"name": "GEO-1", "lon": 74.0, "inc": 0.0}]),
        )
        with APP.test_client() as client:
            html = _prepare_then_ready(client, params)
        assert engine_calls["geo"] == 1
        assert engine_calls["rf"] == 1
        assert _extract_config(html)["startIso"] == EPOCH

    def test_fixed_restores_satellite_position(self, engine_calls):
        params = _params(const_mode="fixed", fixed_sat_lat="10.5", fixed_sat_lon="80.25", fixed_sat_alt_km="600")
        with APP.test_client() as client:
            html = _prepare_then_ready(client, params)
        assert engine_calls["rf"] == 1
        assert "(10.50, 80.25)" in html


class TestGeoEngineUnavailableMarksRunFailed:
    """Background_prepare_504_fix_review.md, "GEO preset can spin forever":
    a bare `raise RuntimeError(...)` when _constellation_geo_build_http
    returns None never set us.progress.error/complete, so the loading
    page's poll loop (which only checks those two fields via /progress)
    had nothing to detect and spun forever. Covers both GEO preset and GEO
    manual, since both share the same code path in view()."""

    @staticmethod
    def _geo_build_unavailable(**kwargs):
        return None

    @pytest.mark.parametrize("geo_source", ["preset", "manual"])
    def test_prepare_marks_progress_failed_instead_of_raising(self, monkeypatch, geo_source):
        monkeypatch.setattr(sp, "_constellation_geo_build_http", self._geo_build_unavailable)
        params = _params(const_mode="geo", geo_source=geo_source)
        if geo_source == "manual":
            params["geo_satellites_json"] = json.dumps([{"name": "GEO-1", "lon": 74.0, "inc": 0.0}])

        with APP.test_client() as client:
            resp = client.get("/view", query_string={**params, "prepare": "1"})
            us = sp.get_user_state(sp.DEV_BYPASS_USER["sub"])

        assert resp.status_code == 200
        body = resp.get_json()
        assert body.get("ready") is False, body
        assert "engine unavailable" in body.get("error", "").lower()
        # The actual regression: the loading page polls exactly these two
        # fields to know the run finished. Before the fix, a bare raise never
        # touched them, so they stayed at their initial "not complete" state
        # forever from the poller's point of view.
        assert us.progress.complete is True
        assert us.progress.error and "engine unavailable" in us.progress.error.lower()


class TestCacheIsModeSpecific:
    def test_other_mode_cache_is_not_reused(self, engine_calls):
        geo_params = _params(
            const_mode="geo",
            geo_source="manual",
            geo_satellites_json=json.dumps([{"name": "GEO-1", "lon": 74.0, "inc": 0.0}]),
        )
        with APP.test_client() as client:
            client.get("/view", query_string={**_params(), "prepare": "1"})
            ready_resp = client.get("/view", query_string={**geo_params, "ready": "1"})
        assert ready_resp.status_code == 200
        assert engine_calls["geo"] == 1, "a Synthetic cache must not stand in for a GEO ready render"
