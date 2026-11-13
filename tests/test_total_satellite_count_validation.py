"""veeresh requested (2026-09-18): validate the TOTAL satellite count for a
constellation request, not just each individual dimension.

Before this fix, num_planes and sats_per_plane were each independently
clamped (via astra_shared.param_parsing._get_int) to [1,100] and [1,360]
respectively, but their PRODUCT was never checked -- a request could ask for
up to 100 x 360 = 36,000 satellites with no validation at all. Same gap for
GEO manual mode's satellite list length. Since engine_client.py's
constellation-build polling has no timeout, an oversized request doesn't
fail cleanly -- it hangs instead.

Fix: satellite_planner.MAX_TOTAL_SATELLITES (10,000) is enforced via the new
_total_satellite_count_error() helper, called for Walker mode's
num_planes * sats_per_plane at all three constellation routes (/view,
/globe, /footprint), and folded into validate_geo_satellite_definitions()
for GEO manual/preset satellite lists (which is itself the shared choke
point for GEO validation across /view, /globe [via
build_geo_coverage_constellation], /footprint, and /save_project).

These tests prove: (a) the pure helper's boundary behavior, (b) GEO manual
mode's oversized list is rejected, (c) each of the three routes rejects an
over-cap Walker request BEFORE ever calling the constellation engine (mocks
raise if invoked, proving the fail-fast short-circuit), and (d) an at/under
-cap request is unaffected.
"""

from __future__ import annotations

import json
import os

os.environ["TESTING"] = "1"

import pytest

import satellite_planner as sp
from satellite_planner import APP

DEV_USER_ID = "dev-local-user"

TEST_POLYGON = [
    [77.50, 12.90],
    [77.55, 12.90],
    [77.55, 12.95],
    [77.50, 12.95],
    [77.50, 12.90],
]


def _fail_if_called(**kwargs):
    raise AssertionError(
        "constellation engine was called despite an over-cap satellite count "
        "-- the validation should short-circuit before this point"
    )


@pytest.fixture(autouse=True)
def _clean_polygon_state():
    us = sp.get_user_state(DEV_USER_ID)
    us.coverage_polygons = []
    yield
    us = sp.get_user_state(DEV_USER_ID)
    for entry in us.coverage_polygons:
        sp.delete_polygon_geojson(entry["id"], user_id=DEV_USER_ID)
    us.coverage_polygons = []


class TestTotalSatelliteCountHelper:
    def test_at_cap_is_allowed(self):
        assert sp._total_satellite_count_error(sp.MAX_TOTAL_SATELLITES) is None

    def test_one_over_cap_is_rejected(self):
        err = sp._total_satellite_count_error(sp.MAX_TOTAL_SATELLITES + 1)
        assert err is not None
        assert str(sp.MAX_TOTAL_SATELLITES) in err

    def test_well_under_cap_is_allowed(self):
        assert sp._total_satellite_count_error(66) is None


class TestGeoManualSatelliteCountValidation:
    # GEO/IGSO lists have their own, lower cap (astra-shared#49, D7); the
    # 10,000 Walker total does not apply to them first.
    def test_oversized_geo_manual_list_is_rejected(self):
        satellites = [{"name": f"S{i}", "lon": 0.0, "inc": 0.0} for i in range(sp.MAX_GEO_SATELLITES + 1)]
        errors = sp.validate_geo_satellite_definitions(satellites)
        assert errors, "expected a validation error for an oversized GEO satellite list"
        assert f"{sp.MAX_GEO_SATELLITES:,}" in errors[0]

    def test_at_cap_geo_manual_list_has_no_count_error(self):
        satellites = [{"name": f"S{i}", "lon": 0.0, "inc": 0.0} for i in range(sp.MAX_GEO_SATELLITES)]
        errors = sp.validate_geo_satellite_definitions(satellites)
        assert errors == []

    def test_geo_cap_is_below_the_walker_total(self):
        assert sp.MAX_GEO_SATELLITES == 1_000 < sp.MAX_TOTAL_SATELLITES


class TestViewRouteRejectsOversizedWalkerConstellation:
    def _base_params(self, **overrides):
        params = {
            "const_mode": "synthetic",
            "epoch": "2020-03-15T00:00:00Z",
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

    def test_over_cap_rejected_without_calling_engine(self, monkeypatch):
        monkeypatch.setattr(sp, "_constellation_build_http", _fail_if_called)
        with APP.test_client() as client:
            params = self._base_params(num_planes="100", sats_per_plane="200")  # 20,000 total
            resp = client.get("/view", query_string={**params, "prepare": "1"})
            body = resp.get_json()
        assert body.get("ready") is False, body
        assert str(sp.MAX_TOTAL_SATELLITES) in body.get("error", "")

    def test_under_cap_reaches_the_engine(self, monkeypatch):
        called = {}

        def _mock_build(**kwargs):
            called["hit"] = True
            return {
                "period_s": 5760.0,
                "start_iso": "2020-03-15T00:00:00Z",
                "sat_payload": [
                    {"id": "SAT-1", "positions": ["2020-03-15T00:00:00Z", 0.0, 0.0, 6928000.0, 0.0, 7500.0, 0.0]}
                ],
                "plane_meta": [{"base_raan_deg": 0.0}],
                "ring_series": [],
            }

        monkeypatch.setattr(sp, "_constellation_build_http", _mock_build)
        monkeypatch.setattr(
            sp,
            "_radio_rf_log_http",
            lambda sat_data, ground_lat_deg, ground_lon_deg, rf_params, **kw: {
                "columns": ["time_iso", "rx_dbm"],
                "rows": [["2020-03-15T00:00:00Z", -95.0]],
            },
        )
        with APP.test_client() as client:
            params = self._base_params(num_planes="6", sats_per_plane="11")  # 66 total, well under cap
            resp = client.get("/view", query_string={**params, "prepare": "1"})
            body = resp.get_json()
        assert body.get("ready") is True, body
        assert called.get("hit") is True


class TestGlobeRouteRejectsOversizedWalkerConstellation:
    def _save_polygon(self, client, name="SatCountTest"):
        resp = client.post("/polygon/save", json={"name": name, "coords": TEST_POLYGON})
        assert resp.status_code == 200, resp.get_json()
        return resp.get_json()["polygon"]["id"]

    def test_over_cap_rejected_without_calling_engine(self, monkeypatch):
        monkeypatch.setattr(sp, "_constellation_build_http", _fail_if_called)
        with APP.test_client() as client:
            self._save_polygon(client)
            params = {
                "const_mode": "synthetic",
                "area_of_interest_mode": "polygon",
                "rf_schema_version": "1",
                "clutter_mode": "disabled",
                "clutter_percentile": "",
                "num_planes": "100",
                "sats_per_plane": "200",  # 20,000 total
                "altitude_km": "550",
                "coverage_duration_h": "0.05",
                "coverage_step_s": "60",
            }
            resp = client.get("/globe", query_string={**params, "prepare": "1"})
            body = resp.get_json()
        assert body.get("ready") is False, body
        assert str(sp.MAX_TOTAL_SATELLITES) in body.get("error", "")

    def test_under_cap_still_completes(self):
        with APP.test_client() as client:
            self._save_polygon(client, name="SatCountUnderCap")
            params = {
                "const_mode": "synthetic",
                "area_of_interest_mode": "polygon",
                "rf_schema_version": "1",
                "clutter_mode": "disabled",
                "clutter_percentile": "",
                "num_planes": "1",
                "sats_per_plane": "1",
                "altitude_km": "550",
                "coverage_duration_h": "0.05",
                "coverage_step_s": "60",
            }
            prepare_resp = client.get("/globe", query_string={**params, "prepare": "1"})
            body = prepare_resp.get_json()
        assert body.get("ready") is True, body


class TestFootprintRouteRejectsOversizedWalkerConstellation:
    def test_over_cap_rejected_without_calling_engine(self, monkeypatch):
        monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(sp, "_constellation_build_http", _fail_if_called)
        with APP.test_client() as client:
            params = {
                "const_mode": "synthetic",
                "num_planes": "100",
                "sats_per_plane": "200",  # 20,000 total
                "altitude_km": "550",
                "duration_h": "0.1",
                "step_s": "60",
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
            }
            resp = client.get("/footprint", query_string={**params, "prepare": "1"})
        assert resp.status_code == 400, resp.get_data(as_text=True)
        body = resp.get_json()
        assert str(sp.MAX_TOTAL_SATELLITES) in body.get("error", "")
