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

These tests prove: direct loads use the loading page, matching run-ID and
fingerprint caches avoid duplicate engine calls, Fixed mode restores its
satellite position, stale/mismatched preparations are recomputed, and
interleaved preparations retain their own RF series and clutter envelope.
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
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "clutter_percentile": "50.0",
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
    prepared = prepare_resp.get_json()
    assert prepared.get("ready") is True, prepared
    ready_resp = client.get("/view", query_string={**params, "ready": "1", "run_id": prepared["run_id"]})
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

    def test_prepared_rf_log_is_available_from_run_scoped_download(self, engine_calls, tmp_path, monkeypatch):
        monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
        params = _params(const_mode="fixed", fixed_sat_lat="10.5", fixed_sat_lon="80.25")

        with APP.test_client() as client:
            prepared = client.get("/view", query_string={**params, "prepare": "1"}).get_json()
            run_csv = tmp_path / "runs" / prepared["run_id"] / "point_analysis.csv"
            assert run_csv.is_file()

            response = client.get(f"/rf_log?project=current&run_id={prepared['run_id']}")

        assert response.status_code == 200
        body = response.data.decode("utf-8").replace("\r\n", "\n")
        assert body == "timestamp,sat_id,received_power_dbm\n2020-03-15T00:00:00Z,SAT-1,-95.0\n"


class TestCacheIsModeSpecific:
    def test_other_mode_cache_is_not_reused(self, engine_calls):
        geo_params = _params(
            const_mode="geo",
            geo_source="manual",
            geo_satellites_json=json.dumps([{"name": "GEO-1", "lon": 74.0, "inc": 0.0}]),
        )
        with APP.test_client() as client:
            client.get("/view", query_string={**_params(), "prepare": "1"})
            ready_resp = client.get("/view", query_string={**geo_params, "ready": "1", "run_id": "missing-run"})
        assert ready_resp.status_code == 200
        assert engine_calls["geo"] == 1, "a Synthetic cache must not stand in for a GEO ready render"

    def test_ready_request_with_changed_inputs_recomputes_its_own_clutter(self, engine_calls, monkeypatch):
        def _rf_log(sat_data, ground_lat_deg, ground_lon_deg, rf_params, **kwargs):
            marker = float(ground_lat_deg)
            return {
                "columns": RF_COLUMNS,
                "rows": [[EPOCH, "SAT-1", marker]],
                "clutter_counts": {
                    "total": int(marker),
                    "data_unavailable": int(marker),
                    "rasterio_unavailable": False,
                },
            }

        monkeypatch.setattr(sp, "_radio_rf_log_http", _rf_log)
        original_params = _params(clutter_mode="worldcover_p2108_p833")
        changed_params = _params(lat="19", clutter_mode="worldcover_p2108_p833")
        with APP.test_client() as client:
            prepared = client.get("/view", query_string={**original_params, "prepare": "1"}).get_json()
            html = client.get(
                "/view",
                query_string={**changed_params, "ready": "1", "run_id": prepared["run_id"]},
            ).data.decode("utf-8")

        config = _extract_config(html)
        assert engine_calls["build"] == 2
        assert config["rxPowerSeries"]["SAT-1"][0][1] == 19.0
        assert config["clutter"]["notices"][-1]["count"] == 19
        assert config["clutter"]["notices"][-1]["total"] == 19

    def test_interleaved_preparations_keep_run_data_and_match_fingerprint(self, engine_calls, monkeypatch):
        def _rf_log(sat_data, ground_lat_deg, ground_lon_deg, rf_params, **kwargs):
            engine_calls["rf"] += 1
            marker = {50.0: 11.0, 60.0: 33.0, 80.0: 22.0}[float(rf_params["clutter_percentile"])]
            return {
                "columns": RF_COLUMNS,
                "rows": [[EPOCH, "SAT-1", marker]],
                "clutter_counts": {
                    "total": int(marker),
                    "data_unavailable": int(marker),
                    "rasterio_unavailable": False,
                },
            }

        monkeypatch.setattr(sp, "_radio_rf_log_http", _rf_log)
        with APP.test_client() as client:
            params_a = _params(clutter_mode="worldcover_p2108_p833", clutter_percentile="50")
            params_b = _params(
                clutter_mode="worldcover_p2108_p833",
                clutter_percentile="80",
            )
            prepared_a = client.get("/view", query_string={**params_a, "prepare": "1"}).get_json()
            prepared_b = client.get("/view", query_string={**params_b, "prepare": "1"}).get_json()
            html_a = client.get(
                "/view", query_string={**params_a, "ready": "1", "run_id": prepared_a["run_id"]}
            ).data.decode("utf-8")
            html_b = client.get(
                "/view", query_string={**params_b, "ready": "1", "run_id": prepared_b["run_id"]}
            ).data.decode("utf-8")
            changed_a = _params(clutter_mode="worldcover_p2108_p833", clutter_percentile="60")
            html_changed_a = client.get(
                "/view",
                query_string={**changed_a, "ready": "1", "run_id": prepared_a["run_id"]},
            ).data.decode("utf-8")

        config_a = _extract_config(html_a)
        config_b = _extract_config(html_b)
        config_changed_a = _extract_config(html_changed_a)
        assert engine_calls["build"] == 3
        assert engine_calls["rf"] == 3
        assert config_a["rxPowerSeries"]["SAT-1"][0][1] == 11.0
        assert config_b["rxPowerSeries"]["SAT-1"][0][1] == 22.0
        assert config_a["clutter"]["notices"][-1]["count"] == 11
        assert config_a["clutter"]["notices"][-1]["total"] == 11
        assert config_a["clutter"]["percentile"] == 50.0
        assert config_b["clutter"]["notices"][-1]["count"] == 22
        assert config_b["clutter"]["notices"][-1]["total"] == 22
        assert config_b["clutter"]["percentile"] == 80.0
        assert config_changed_a["rxPowerSeries"]["SAT-1"][0][1] == 33.0
        assert config_changed_a["clutter"]["notices"][-1]["count"] == 33
        assert config_changed_a["clutter"]["percentile"] == 60.0
