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
from urllib.parse import parse_qs, urlparse

os.environ["TESTING"] = "1"

import pytest

import satellite_planner as sp
from satellite_planner import APP

EPOCH = "2020-03-15T00:00:00Z"
RF_COLUMNS = ["timestamp", "sat_id", "received_power_dbm"]
RF_ROWS = [[EPOCH, "SAT-1", -95.0]]


def test_rx_power_series_normalizes_satellite_keys():
    assert sp._build_rx_power_series(
        RF_COLUMNS,
        [[EPOCH, " SAT-1 ", -95.0]],
    ) == {"SAT-1": [[EPOCH, -95.0]]}


def test_point_assignment_series_compacts_fields_and_rounds_steering():
    columns = ["timestamp", "sat_id", "serving_target_id", "serving_target", "steering_deg", "beam_idle"]
    rows = [[EPOCH, "SAT-1", "T1", "Bengaluru", 4.256, False]]
    assert sp._build_point_assignment_series(columns, rows) == {
        "SAT-1": [[EPOCH, "T1", "Bengaluru", 4.26, False]],
    }


def _extract_config(html: str) -> dict:
    match = re.search(r"data-config='(.*?)'\s+cesium-token", html) or re.search(r"data-config='(.*?)'", html)
    assert match, "data-config attribute not found in rendered point analysis page"
    raw = match.group(1).replace("&#39;", "'").replace("&amp;", "&")
    return json.loads(raw)


def _assert_loading_page_binds_run_id(html: str, target_path: str, progress_path: str) -> str:
    target = re.search(r"targetUrl: '([^']+)'", html).group(1)
    progress = re.search(r"progressEndpoint: '([^']+)'", html).group(1)
    template_run_id = re.search(r"runId: '([^']+)'", html).group(1)
    target_url = urlparse(target)
    progress_url = urlparse(progress)
    target_query = parse_qs(target_url.query)
    progress_query = parse_qs(progress_url.query)
    run_id = target_query["run_id"][0]

    assert target_url.path == target_path
    assert progress_url.path == progress_path
    assert run_id
    assert template_run_id == run_id
    assert progress_query["run_id"][0] == run_id
    return run_id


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

    @pytest.mark.parametrize("const_mode", ["synthetic", "geo"])
    def test_ready_config_carries_the_run_time_step(self, engine_calls, const_mode):
        # The label's gap check compares the clock with config.stepS in seconds, so the
        # ready page must carry the requested step. 120 s is not the 60 s default.
        params = _params(const_mode=const_mode, step_s="120")
        if const_mode == "geo":
            params.update(
                geo_source="manual",
                geo_satellites_json=json.dumps([{"name": "GEO-1", "lon": 74.0, "inc": 0.0}]),
            )
        with APP.test_client() as client:
            config = _extract_config(_prepare_then_ready(client, params))
        assert config["stepS"] == 120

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

    def test_geo_ready_page_restores_earth_fixed_assignment(self, engine_calls, monkeypatch):
        def _rf_log(_sat_data, _lat, _lon, rf_params, **_kwargs):
            engine_calls["rf"] += 1
            assert rf_params["pointing_mode"] == "earth_fixed"
            next_epoch = "2020-03-15T00:01:00Z"
            return {
                "columns": [*RF_COLUMNS, "serving_target_id", "serving_target", "steering_deg", "beam_idle"],
                "rows": [
                    [EPOCH, "GEO-1", -95.0, "", "", None, True],
                    [next_epoch, "GEO-1", -96.0, "T2", "Mysuru", 4.25, False],
                ],
            }

        monkeypatch.setattr(sp, "_radio_rf_log_http", _rf_log)
        params = _params(
            const_mode="geo",
            geo_source="manual",
            geo_satellites_json=json.dumps([{"name": "GEO-1", "lon": 74.0, "inc": 0.0}]),
            pointing_mode="earth_fixed",
            targets_json=json.dumps([{"target_id": "T1", "target_lat": 12.97, "target_lon": 77.59}]),
        )
        with APP.test_client() as client:
            config = _extract_config(_prepare_then_ready(client, params))

        assert config["pointAssignments"] == {
            "GEO-1": {"serving_target_id": "", "serving_target": "", "steering_deg": None, "beam_idle": True}
        }
        assert config["pointAssignmentSeries"]["GEO-1"] == [
            [EPOCH, "", "", None, True],
            ["2020-03-15T00:01:00Z", "T2", "Mysuru", 4.25, False],
        ]
        assert engine_calls["rf"] == 1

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

    def test_category_live_prepare_snapshot_is_used_by_poll(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sp, "HAS_SGP4", True)
        monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)

        def build_live(**kwargs):
            state = sp.get_user_state(kwargs["user_id"])
            state.constellation_sats = [{"id": "PREPARED-SAT"}]
            state.session_tles = {"source": "category", "satellites": [{"norad_id": 123}]}
            state.constellation_epoch = sp._dt.datetime(2026, 9, 29, tzinfo=sp._dt.timezone.utc)
            return [{"id": "PREPARED-SAT"}]

        monkeypatch.setattr(sp, "build_live_coverage_constellation", build_live)
        monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *_a, **_kw: [{"id": "PREPARED-SAT"}])
        written_runs = []
        writer_tallies = []

        def write_live_csv(**kwargs):
            written_runs.append((kwargs["ground_lat"], kwargs["ground_lon"], kwargs["rf_params"]["clutter_mode"], kwargs["rf_params"]["clutter_percentile"]))
            writer_tallies.append(
                {
                    "run_tally": kwargs["clutter_tally"],
                    "shared_tally": sp.get_user_state().progress.clutter_tally,
                    "total_before": kwargs["clutter_tally"].total,
                }
            )
            return {
                "columns": ["timestamp", "sat_id", "cn_db"],
                "rows": [],
                "clutter_counts": {"total": 1, "data_unavailable": 1},
            }

        monkeypatch.setattr(
            sp,
            "write_point_analysis_live_csv",
            write_live_csv,
        )

        params = _params(
            const_mode="live",
            live_source="category",
            live_constellation="52",
            max_sats="10",
            tle_source="celestrak",
            clutter_mode="worldcover_p2108_p833",
            clutter_percentile="80",
        )
        with APP.test_client() as client:
            prepared = client.get("/view", query_string={**params, "prepare": "1"}).get_json()
            assert prepared["ready"] is True, prepared
            state = sp.get_user_state()
            run_id = prepared["run_id"]
            assert state.point_live_sessions_by_run[run_id]["constellation_sats"][0]["id"] == "PREPARED-SAT"

            state.constellation_sats = [{"id": "OTHER-RUN-SAT"}]
            state.point_analysis_ground = (1.0, 2.0)
            state.point_analysis_rf_params = {"clutter_mode": "disabled", "clutter_percentile": None}
            response = client.get(f"/view_poll?run_id={run_id}")

        assert response.status_code == 200
        assert response.get_json()["satellites"] == [{"id": "PREPARED-SAT"}]
        assert state.point_analysis_ground == (12.9716, 77.5946)
        assert state.point_analysis_rf_params["clutter_mode"] == "worldcover_p2108_p833"
        assert state.point_analysis_rf_params["clutter_percentile"] == 80.0
        assert written_runs == [
            (12.9716, 77.5946, "worldcover_p2108_p833", 80.0),
            (12.9716, 77.5946, "worldcover_p2108_p833", 80.0),
        ]
        assert [entry["total_before"] for entry in writer_tallies] == [0, 1]
        assert all(
            entry["run_tally"] is not entry["shared_tally"]
            for entry in writer_tallies
        )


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
    def test_ready_request_without_run_id_is_rejected_without_recompute(self, engine_calls):
        with APP.test_client() as client:
            response = client.get("/view", query_string={**_params(), "ready": "1"})

        assert response.status_code == 400
        assert b"missing its run ID" in response.data
        assert engine_calls == {"build": 0, "geo": 0, "rf": 0}

    def test_loading_page_binds_progress_and_prepare_to_one_run_id(self, engine_calls):
        with APP.test_client() as client:
            loading = client.get("/view_loading", query_string=_params())
            html = loading.data.decode("utf-8")
            target = re.search(r"targetUrl: '([^']+)'", html).group(1)
            progress = re.search(r"progressEndpoint: '([^']+)'", html).group(1)
            target_query = parse_qs(urlparse(target).query)
            run_id = target_query["run_id"][0]
            template_run_id = _assert_loading_page_binds_run_id(html, "/view", "/view_progress")

            waiting = client.get(progress).get_json()
            prepared = client.get(
                "/view",
                query_string={key: value[0] for key, value in target_query.items()} | {"prepare": "1"},
            ).get_json()
            finished = client.get(progress).get_json()
            ready = client.get(
                "/view", query_string={**_params(), "ready": "1", "run_id": run_id}
            )

        assert waiting["complete"] is False
        assert template_run_id == run_id
        assert prepared["run_id"] == run_id
        assert finished["complete"] is True
        assert finished["run_id"] == run_id
        assert ready.status_code == 200
        assert engine_calls["build"] == 1
        assert engine_calls["rf"] == 1

    def test_loading_pages_bind_progress_and_prepare_to_one_run_id(self, engine_calls):
        with APP.test_client() as client:
            point_html = client.get("/view_loading", query_string=_params()).data.decode("utf-8")
            coverage_html = client.get(
                "/globe_loading", query_string={"const_mode": "synthetic", "analysis_mode": "coverage"}
            ).data.decode("utf-8")
            footprint_html = client.get(
                "/footprint_loading", query_string={"const_mode": "fixed", "analysis_mode": "footprint"}
            ).data.decode("utf-8")

        point_run_id = _assert_loading_page_binds_run_id(point_html, "/view", "/view_progress")
        coverage_run_id = _assert_loading_page_binds_run_id(coverage_html, "/globe", "/globe_progress")
        footprint_run_id = _assert_loading_page_binds_run_id(footprint_html, "/footprint", "/footprint_progress")

        assert len({point_run_id, coverage_run_id, footprint_run_id}) == 3

    def test_coverage_and_footprint_progress_are_run_specific(self, engine_calls):
        with APP.test_client() as client:
            coverage_a_html = client.get(
                "/globe_loading", query_string={"const_mode": "synthetic", "analysis_mode": "coverage"}
            ).data.decode("utf-8")
            coverage_b_html = client.get(
                "/globe_loading", query_string={"const_mode": "synthetic", "analysis_mode": "coverage"}
            ).data.decode("utf-8")
            footprint_a_html = client.get(
                "/footprint_loading", query_string={"const_mode": "fixed", "analysis_mode": "footprint"}
            ).data.decode("utf-8")
            footprint_b_html = client.get(
                "/footprint_loading", query_string={"const_mode": "fixed", "analysis_mode": "footprint"}
            ).data.decode("utf-8")

            coverage_a = _assert_loading_page_binds_run_id(coverage_a_html, "/globe", "/globe_progress")
            coverage_b = _assert_loading_page_binds_run_id(coverage_b_html, "/globe", "/globe_progress")
            footprint_a = _assert_loading_page_binds_run_id(footprint_a_html, "/footprint", "/footprint_progress")
            footprint_b = _assert_loading_page_binds_run_id(footprint_b_html, "/footprint", "/footprint_progress")

            us = sp.get_user_state(str(sp.DEV_BYPASS_USER["sub"]))
            us.progress.complete = True
            sp._finish_coverage_preparation(us, coverage_b)
            sp._finish_footprint_preparation(us, footprint_b)

            coverage_a_progress = client.get(f"/globe_progress?run_id={coverage_a}").get_json()
            coverage_b_progress = client.get(f"/globe_progress?run_id={coverage_b}").get_json()
            footprint_a_progress = client.get(f"/footprint_progress?run_id={footprint_a}").get_json()
            footprint_b_progress = client.get(f"/footprint_progress?run_id={footprint_b}").get_json()

        assert coverage_a_progress["complete"] is False
        assert coverage_a_progress["run_id"] == coverage_a
        assert coverage_b_progress["complete"] is True
        assert coverage_b_progress["run_id"] == coverage_b
        assert footprint_a_progress["complete"] is False
        assert footprint_a_progress["run_id"] == footprint_a
        assert footprint_b_progress["complete"] is True
        assert footprint_b_progress["run_id"] == footprint_b

    def test_coverage_and_footprint_prepare_routes_finish_run_progress(self, engine_calls, monkeypatch, tmp_path):
        def _build_coverage_grid(*_args, **_kwargs):
            return (
                [
                    {
                        "lat": 12.9,
                        "lon": 77.5,
                        "rx": -90.0,
                        "sat_id": "FIXED-1",
                    }
                ],
                {"south": 12.8, "north": 13.0, "west": 77.4, "east": 77.6},
            )

        footprint_calls = []

        def _footprint(*_args, **_kwargs):
            footprint_calls.append(1)
            return {
                "footprints": [
                    {
                        "sat_id": "FIXED-1",
                        "boundary": [[12.8, 77.4], [12.8, 77.6], [13.0, 77.6], [13.0, 77.4]],
                    }
                ],
                "clutter_counts": {"total": 1, "data_unavailable": 0},
            }

        monkeypatch.setattr(sp, "build_coverage_grid", _build_coverage_grid)
        monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda *args, **kwargs: None)
        monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
        monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(sp, "_radio_footprint_http", _footprint)
        monkeypatch.setattr(sp, "_write_all_footprints_csv", lambda *args, **kwargs: None)

        coverage_run_id = "coverage-route-status"
        footprint_run_id = "footprint-route-status"
        footprint_header_run_id = "footprint-header-status"
        coverage_params = {
            **_params(
                const_mode="fixed",
                analysis_mode="coverage",
                fixed_sat_lat="13",
                fixed_sat_lon="77",
                fixed_sat_alt_km="550",
                side_length_km="10",
                grid_step_km="50",
            ),
            "prepare": "1",
            "run_id": coverage_run_id,
        }
        footprint_params = {
            **_params(
                const_mode="fixed",
                analysis_mode="footprint",
                fixed_sat_lat="13",
                fixed_sat_lon="77",
                fixed_sat_alt_km="550",
                footprint_duration_h="0.01",
                footprint_step_s="60",
            ),
            "prepare": "1",
            "run_id": footprint_run_id,
        }
        footprint_header_params = {**footprint_params, "run_id": footprint_header_run_id}

        with APP.test_client() as client:
            coverage_response = client.get("/globe", query_string=coverage_params)
            footprint_response = client.get("/footprint", query_string=footprint_params)
            footprint_ready_response = client.get(footprint_response.headers["Location"])
            footprint_ready_again_response = client.get(footprint_response.headers["Location"])
            footprint_header_response = client.get(
                "/footprint",
                query_string=footprint_header_params,
                headers={"X-Astra-Loading-Prepare": "1"},
            )
            footprint_header_ready_response = client.get(
                "/footprint",
                query_string={
                    **{k: v for k, v in footprint_header_params.items() if k != "prepare"},
                    "ready": "1",
                },
            )
            coverage_progress = client.get(f"/globe_progress?run_id={coverage_run_id}").get_json()
            footprint_progress = client.get(f"/footprint_progress?run_id={footprint_run_id}").get_json()
            footprint_header_progress = client.get(f"/footprint_progress?run_id={footprint_header_run_id}").get_json()

        assert coverage_response.status_code == 200
        assert coverage_response.get_json()["ready"] is True
        assert coverage_progress["complete"] is True
        assert coverage_progress["error"] is None
        assert coverage_progress["run_id"] == coverage_run_id
        assert footprint_response.status_code == 302
        assert parse_qs(urlparse(footprint_response.headers["Location"]).query)["run_id"] == [footprint_run_id]
        assert footprint_ready_response.status_code == 200
        assert footprint_ready_again_response.status_code == 200
        assert footprint_progress["complete"] is True
        assert footprint_progress["error"] is None
        assert footprint_progress["run_id"] == footprint_run_id
        assert footprint_header_response.status_code == 200
        assert footprint_header_response.get_json() == {"ready": True, "run_id": footprint_header_run_id}
        assert footprint_header_response.location is None
        assert footprint_header_ready_response.status_code == 200
        assert footprint_header_progress["complete"] is True
        assert footprint_header_progress["error"] is None
        assert footprint_header_progress["run_id"] == footprint_header_run_id
        assert len(footprint_calls) == 2

    def test_coverage_and_footprint_prepare_errors_finish_run_progress(self, engine_calls):
        coverage_run_id = "coverage-route-error"
        footprint_run_id = "footprint-route-error"

        with APP.test_client() as client:
            coverage_response = client.get(
                "/globe",
                query_string={
                    **_params(
                        const_mode="synthetic",
                        analysis_mode="coverage",
                        num_planes="5000",
                        sats_per_plane="360",
                    ),
                    "prepare": "1",
                    "run_id": coverage_run_id,
                },
            )
            footprint_response = client.get(
                "/footprint",
                query_string={
                    **_params(const_mode="fixed", analysis_mode="footprint"),
                    "prepare": "1",
                    "run_id": footprint_run_id,
                },
            )
            coverage_progress = client.get(f"/globe_progress?run_id={coverage_run_id}").get_json()
            footprint_progress = client.get(f"/footprint_progress?run_id={footprint_run_id}").get_json()

        assert coverage_response.status_code == 200
        assert coverage_response.get_json()["ready"] is False
        assert coverage_response.get_json()["error"]
        assert coverage_progress["complete"] is True
        assert coverage_progress["error"]
        assert coverage_progress["run_id"] == coverage_run_id
        assert footprint_response.status_code == 503
        assert footprint_progress["complete"] is True
        assert footprint_progress["error"] == "Radio engine HTTP routing is disabled"
        assert footprint_progress["run_id"] == footprint_run_id

    def test_other_mode_cache_is_not_reused(self, engine_calls):
        geo_params = _params(
            const_mode="geo",
            geo_source="manual",
            geo_satellites_json=json.dumps([{"name": "GEO-1", "lon": 74.0, "inc": 0.0}]),
        )
        with APP.test_client() as client:
            client.get("/view", query_string={**_params(), "prepare": "1"})
            ready_resp = client.get("/view", query_string={**geo_params, "ready": "1", "run_id": "missing-run"})
        assert ready_resp.status_code == 410
        assert b"Return to the Point Analysis form" in ready_resp.data
        assert engine_calls["geo"] == 0, "an unissued run id must not start a recompute"

    def test_ready_request_with_changed_inputs_cannot_mutate_run_csv(self, engine_calls, monkeypatch, tmp_path):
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
        monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
        params = _params(clutter_mode="worldcover_p2108_p833")
        with APP.test_client() as client:
            prepared = client.get("/view", query_string={**params, "prepare": "1"}).get_json()
            run_csv = tmp_path / "runs" / prepared["run_id"] / "point_analysis.csv"
            original_csv = run_csv.read_bytes()
            changed_resp = client.get(
                "/view",
                query_string={**_params(lat="19", clutter_mode="worldcover_p2108_p833"), "ready": "1", "run_id": prepared["run_id"]},
            )
            original_html = client.get(
                "/view", query_string={**params, "ready": "1", "run_id": prepared["run_id"]}
            ).data.decode("utf-8")
            csv_response = client.get(f"/rf_log?project=current&run_id={prepared['run_id']}")

        config = _extract_config(original_html)
        assert changed_resp.status_code == 409
        assert b"The request changed after preparation" in changed_resp.data
        assert b"Return to the Point Analysis form" in changed_resp.data
        assert run_csv.read_bytes() == original_csv
        assert csv_response.status_code == 200
        assert csv_response.data == original_csv
        assert engine_calls["build"] == 1
        assert config["rxPowerSeries"]["SAT-1"][0][1] == float(params["lat"])

    def test_evicted_ready_is_refused_and_run_csv_untouched(self, engine_calls, monkeypatch, tmp_path):
        monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
        params = _params()
        with APP.test_client() as client:
            prepared = client.get("/view", query_string={**params, "prepare": "1"}).get_json()
            run_csv = tmp_path / "runs" / prepared["run_id"] / "point_analysis.csv"
            original_csv = run_csv.read_bytes()
            for state in sp._USER_STATES.values():
                state.progress.prepared_view_data_by_run.pop(prepared["run_id"], None)
            recompute = {**params, "lat": "23", "ready": "1", "run_id": prepared["run_id"]}
            response = client.get("/view", query_string=recompute)
            csv_response = client.get(f"/rf_log?run_id={prepared['run_id']}")

        assert response.status_code == 410
        assert b"This prepared run has expired" in response.data
        assert b"Return to the Point Analysis form" in response.data
        assert run_csv.read_bytes() == original_csv
        assert csv_response.status_code == 200
        assert csv_response.data == original_csv
        assert engine_calls["build"] == 1
        assert engine_calls["rf"] == 1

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
            changed_response = client.get(
                "/view",
                query_string={**changed_a, "ready": "1", "run_id": prepared_a["run_id"]},
            )
            html_a_again = client.get(
                "/view", query_string={**params_a, "ready": "1", "run_id": prepared_a["run_id"]}
            ).data.decode("utf-8")

        config_a = _extract_config(html_a)
        config_b = _extract_config(html_b)
        config_a_again = _extract_config(html_a_again)
        assert changed_response.status_code == 409
        assert engine_calls["build"] == 2
        assert engine_calls["rf"] == 2
        assert config_a["rxPowerSeries"]["SAT-1"][0][1] == 11.0
        assert config_b["rxPowerSeries"]["SAT-1"][0][1] == 22.0
        assert config_a["clutter"]["notices"][-1]["count"] == 11
        assert config_a["clutter"]["notices"][-1]["total"] == 11
        assert config_a["clutter"]["percentile"] == 50.0
        assert config_b["clutter"]["notices"][-1]["count"] == 22
        assert config_b["clutter"]["notices"][-1]["total"] == 22
        assert config_b["clutter"]["percentile"] == 80.0
        assert config_a_again["rxPowerSeries"]["SAT-1"][0][1] == 11.0
        assert config_a_again["clutter"]["percentile"] == 50.0
