"""Run lists travel by upload, not in the viewer URL (astra-shared#49, Step 1).

A Manual GEO run used to put its whole satellite list in the viewer URL, and
nginx's 8 KB request-line limit failed runs above about 100 satellites with
HTTP 414; beam and Earth-Fixed target lists hit the same limit. As TLE import
does, the form now POSTs the lists to /api/run-lists/store, gets a
run_list_id, and the run URL carries only that id. The loading routes copy the
lists into the run's recorded inputs, and the prepare/ready requests read them
from there through _pin_run_request_to_recorded_inputs().

These tests prove: the upload validates and stores the lists for the user who
sent them; the loading pages keep their URLs short while the run computes from
the full lists; unknown, expired and other users' ids are refused with 410
before a run is reserved; a prepare request whose record is missing gets 410
instead of computing without its lists; and old URLs that carry the lists
still work.
"""

import json
import os
import re
from urllib.parse import parse_qs, urlparse

os.environ["TESTING"] = "1"

import pytest

import satellite_planner as sp
from astra_shared import live_source_store
from satellite_planner import APP

EPOCH = "2020-03-15T00:00:00Z"
USER = str(sp.DEV_BYPASS_USER["sub"])


def _geo_sats(count, prefix="GEO"):
    return [{"name": f"{prefix}-{i + 1}", "lon": round(-179.0 + (i % 359), 3), "inc": 0.0} for i in range(count)]


def _targets(count):
    return [
        {"target_id": f"target-{i + 1}", "label": f"Target {i + 1}", "target_lat": 10.0, "target_lon": 77.0, "target_alt_km": 0}
        for i in range(count)
    ]


def _geo_params(**overrides):
    params = {
        "const_mode": "geo",
        "geo_source": "manual",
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
        "multibeam_enabled": "0",
    }
    params.update(overrides)
    return params


def _store(client, **lists):
    return client.post("/api/run-lists/store", json=lists)


def _loading_target(html):
    target = re.search(r"targetUrl: '([^']+)'", html).group(1)
    return target, {key: value[0] for key, value in parse_qs(urlparse(target).query).items()}


@pytest.fixture
def geo_engine(monkeypatch):
    calls = {"geo": [], "rf": 0}

    def _geo_build(**kwargs):
        calls["geo"].append(kwargs["satellites"])
        return {
            "period_s": 86400.0,
            "start_iso": EPOCH,
            "sat_payload": [{"id": "GEO-1", "positions": [EPOCH, 42164000.0, 0.0, 0.0, 0.0, 0.0, 0.0]}],
            "plane_meta": [],
            "ring_series": [],
        }

    def _rf_log(*_args, **_kwargs):
        calls["rf"] += 1
        return {"columns": ["timestamp", "sat_id", "received_power_dbm"], "rows": [[EPOCH, "GEO-1", -95.0]]}

    monkeypatch.setattr(sp, "_constellation_geo_build_http", _geo_build)
    monkeypatch.setattr(sp, "_radio_rf_log_http", _rf_log)
    return calls


def _registry_size():
    us = sp.get_user_state(USER)
    with us.run_registry_lock:
        return len(us.run_registry)


def _execution(run_id):
    us = sp.get_user_state(USER)
    with us.run_registry_lock:
        return us.run_registry[run_id]


class TestStoreRoute:
    def test_stores_lists_for_the_user_and_returns_an_id(self):
        sats, beams, targets = _geo_sats(3), [{"label": "B1", "target_lat": 1.0, "target_lon": 2.0}], _targets(2)
        with APP.test_client() as client:
            response = _store(client, geo_satellites=sats, multibeam_beams=beams, targets=targets)
        data = response.get_json()
        assert response.status_code == 200 and data["success"] is True
        assert re.fullmatch(r"[0-9a-f]{32}", data["run_list_id"])
        stored = live_source_store.retrieve_payload(data["run_list_id"], include_consumed=True)
        assert stored["source"] == "run_lists"
        assert stored["owner"] == USER
        assert stored["geo_satellites"] == sats
        assert stored["multibeam_beams"] == beams
        assert stored["targets"] == targets

    def test_lists_not_sent_are_stored_as_absent(self):
        with APP.test_client() as client:
            data = _store(client, targets=_targets(1)).get_json()
        stored = live_source_store.retrieve_payload(data["run_list_id"], include_consumed=True)
        assert stored["geo_satellites"] is None and stored["multibeam_beams"] is None

    @pytest.mark.parametrize(
        "body",
        [
            [],
            "text",
            {},
            {"geo_satellites": None, "multibeam_beams": None, "targets": None},
            {"geo_satellites": "GEO-1"},
            {"targets": [1, 2]},
            {"multibeam_beams": {"label": "B1"}},
        ],
    )
    def test_rejects_malformed_bodies(self, body):
        with APP.test_client() as client:
            response = client.post("/api/run-lists/store", json=body)
        assert response.status_code == 400
        assert response.get_json()["success"] is False

    @pytest.mark.parametrize(
        "sats, expected",
        [
            ([{"name": "GEO-1", "lon": 200, "inc": 0}], "longitude must be between -180 and +180"),
            ([{"name": " ", "lon": 10, "inc": 0}], "Satellite 1: a name is required."),
            (
                [{"name": "GEO-1", "lon": 10, "inc": 0}, {"name": "geo-1 ", "lon": 10, "inc": 0}],
                "Satellite 2: the name 'geo-1' is already used by satellite 1.",
            ),
        ],
    )
    def test_rejects_invalid_satellites_with_a_message(self, sats, expected):
        with APP.test_client() as client:
            response = _store(client, geo_satellites=sats)
        data = response.get_json()
        assert response.status_code == 400
        assert any(expected in error for error in data["errors"]), data

    def test_repeated_longitudes_and_inclinations_are_allowed(self):
        sats = [{"name": "A", "lon": 74.0, "inc": 5.0}, {"name": "B", "lon": 74.0, "inc": 5.0}]
        with APP.test_client() as client:
            assert _store(client, geo_satellites=sats).status_code == 200

    def test_cap_of_1000_satellites(self):
        with APP.test_client() as client:
            accepted = _store(client, geo_satellites=_geo_sats(1000))
            rejected = _store(client, geo_satellites=_geo_sats(1001))
        assert accepted.status_code == 200
        assert rejected.status_code == 400
        assert rejected.get_json()["errors"] == ["The GEO/IGSO list has 1,001 satellites. The maximum is 1,000."]


    def test_cap_of_1000_targets(self):
        with APP.test_client() as client:
            accepted = _store(client, targets=_targets(1000))
            rejected = _store(client, targets=_targets(1001))
        assert accepted.status_code == 200
        assert rejected.status_code == 400
        assert rejected.get_json()["errors"] == ["The run has 1,001 Earth-Fixed targets. The maximum is 1,000."]

    def test_cap_of_100_beams(self):
        beams = [{"label": f"B{i}", "target_lat": 1.0, "target_lon": 1.0, "freq_group": 1} for i in range(101)]
        with APP.test_client() as client:
            accepted = _store(client, multibeam_beams=beams[:100])
            rejected = _store(client, multibeam_beams=beams)
        assert accepted.status_code == 200
        assert rejected.get_json()["errors"] == ["The run has 101 beams. The maximum is 100."]

    def test_target_cap_matches_astra_shared(self):
        # CI installs astra-shared from its default branch. Until the astra-shared
        # change that adds MAX_EARTH_FIXED_TARGETS is merged there, the app uses its
        # own fallback of 1,000 (satellite_planner.py), so only check the match
        # when the installed astra-shared has the constant.
        try:
            from astra_shared.param_parsing import MAX_EARTH_FIXED_TARGETS
        except ImportError:
            assert sp.MAX_EARTH_FIXED_TARGETS == 1_000
            pytest.skip("installed astra-shared has no MAX_EARTH_FIXED_TARGETS yet")

        assert sp.MAX_EARTH_FIXED_TARGETS == MAX_EARTH_FIXED_TARGETS == 1_000


class TestGeoSatelliteCap:
    def test_one_message_for_an_oversized_list(self):
        errors = sp.validate_geo_satellite_definitions(_geo_sats(1001) + [{"name": "X", "lon": 999}])
        assert errors == ["The GEO/IGSO list has 1,002 satellites. The maximum is 1,000."]

    def test_1000_satellites_pass(self):
        assert sp.validate_geo_satellite_definitions(_geo_sats(1000)) == []

    def test_save_project_refuses_more_than_1000_manual_satellites(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
        # The RF section is not under test; the GEO list check comes after it.
        monkeypatch.setattr(sp, "_complete_browser_saved_rf", lambda _data: None)
        monkeypatch.setattr(sp, "_validate_project_rf_on_write", lambda _data: None)
        body = {
            "name": "cap-check",
            "config_only": True,
            "constellation": {"mode": "geo", "geo": {"source": "manual", "satellites": _geo_sats(1001)}},
        }
        with APP.test_client() as client:
            response = client.post("/save_project", json=body)
        assert response.status_code == 400
        assert "maximum is 1,000" in response.get_json()["error"]


class TestLoadingRoutesRestoreIntoTheRunRecord:
    def test_point_run_with_1000_satellites_keeps_urls_short(self, geo_engine):
        sats = _geo_sats(1000)
        with APP.test_client() as client:
            run_list_id = _store(client, geo_satellites=sats, multibeam_beams=[]).get_json()["run_list_id"]
            redirect = client.get("/view", query_string=_geo_params(run_list_id=run_list_id))
            loading = client.get(redirect.headers["Location"])
            target, target_query = _loading_target(loading.data.decode("utf-8"))
            prepared = client.get("/view", query_string={**target_query, "prepare": "1"}).get_json()
            ready = client.get(
                "/view", query_string={**target_query, "ready": "1", "run_id": prepared["run_id"]}
            )

        assert redirect.status_code == 302
        assert len(redirect.headers["Location"]) < 2048
        assert len(target) < 2048
        assert "geo_satellites_json" not in target_query
        assert prepared.get("ready") is True, prepared
        assert ready.status_code == 200
        assert geo_engine["geo"] == [sats]
        record = _execution(prepared["run_id"]).prepared_config
        assert json.loads(record["geo_satellites_json"]) == sats
        assert json.loads(record["multibeam_json"]) == []

    @pytest.mark.parametrize("route, mode", [("/globe_loading", "coverage"), ("/footprint_loading", "footprint")])
    def test_coverage_and_footprint_record_the_lists(self, route, mode):
        sats, targets = _geo_sats(150), _targets(60)
        with APP.test_client() as client:
            run_list_id = _store(client, geo_satellites=sats, targets=targets).get_json()["run_list_id"]
            loading = client.get(route, query_string=_geo_params(analysis_mode=mode, run_list_id=run_list_id))
        target, target_query = _loading_target(loading.data.decode("utf-8"))
        assert loading.status_code == 200
        assert len(target) < 2048
        assert not any(key in target_query for key in sp.RUN_LIST_FIELDS)
        record = _execution(target_query["run_id"]).prepared_config
        assert json.loads(record["geo_satellites_json"]) == sats
        assert json.loads(record["targets_json"]) == targets
        assert "multibeam_json" not in record

    def test_recorded_inputs_are_what_save_project_reads(self):
        sats = _geo_sats(2)
        with APP.test_client() as client:
            run_list_id = _store(client, geo_satellites=sats).get_json()["run_list_id"]
            loading = client.get("/view_loading", query_string=_geo_params(run_list_id=run_list_id))
        _, target_query = _loading_target(loading.data.decode("utf-8"))
        with APP.test_request_context("/"):
            record, _ = sp._read_run_inputs(target_query["run_id"], _execution(target_query["run_id"]))
        assert json.loads(record["params"]["geo_satellites_json"]) == sats


class TestUnavailableLists:
    @pytest.mark.parametrize("route", ["/view_loading", "/globe_loading", "/footprint_loading"])
    @pytest.mark.parametrize("run_list_id", ["0" * 32, "not-an-id"])
    def test_unknown_id_is_410_and_reserves_no_run(self, route, run_list_id):
        before = _registry_size()
        with APP.test_client() as client:
            response = client.get(route, query_string=_geo_params(run_list_id=run_list_id))
        assert response.status_code == 410
        assert sp.RUN_LIST_UNAVAILABLE_MESSAGE in response.data.decode("utf-8")
        assert _registry_size() == before

    def test_another_users_id_is_410(self):
        other = live_source_store.store_payload(
            "run_lists", {"owner": "someone-else", "geo_satellites": _geo_sats(2), "multibeam_beams": None, "targets": None}
        )
        with APP.test_client() as client:
            response = client.get("/view_loading", query_string=_geo_params(run_list_id=other))
        assert response.status_code == 410

    def test_a_tle_payload_id_is_not_a_run_list(self):
        tle = live_source_store.store_payload("tle_list", {"owner": USER, "geo_satellites": _geo_sats(2)})
        with APP.test_client() as client:
            response = client.get("/view_loading", query_string=_geo_params(run_list_id=tle))
        assert response.status_code == 410

    def test_prepare_without_a_record_is_410_not_no_satellites(self, geo_engine):
        with APP.test_client() as client:
            run_list_id = _store(client, geo_satellites=_geo_sats(2)).get_json()["run_list_id"]
            response = client.get(
                "/view",
                query_string=_geo_params(run_list_id=run_list_id, prepare="1", run_id="f" * 32),
                headers={"X-Astra-Loading-Prepare": "1"},
            )
        assert response.status_code == 410
        assert response.get_json()["code"] == "run_lists_unavailable"
        assert geo_engine["geo"] == []

    def test_prepare_without_run_id_is_410(self, geo_engine):
        with APP.test_client() as client:
            run_list_id = _store(client, geo_satellites=_geo_sats(2)).get_json()["run_list_id"]
            response = client.get("/view", query_string=_geo_params(run_list_id=run_list_id, prepare="1"))
        assert response.status_code == 410
        assert geo_engine["geo"] == []


class TestOldUrlsStillWork:
    def test_geo_satellites_json_in_the_url(self, geo_engine):
        sats = _geo_sats(3)
        with APP.test_client() as client:
            loading = client.get("/view_loading", query_string=_geo_params(geo_satellites_json=json.dumps(sats)))
            _, target_query = _loading_target(loading.data.decode("utf-8"))
            prepared = client.get("/view", query_string={**target_query, "prepare": "1"}).get_json()
        assert prepared.get("ready") is True, prepared
        assert geo_engine["geo"] == [sats]
