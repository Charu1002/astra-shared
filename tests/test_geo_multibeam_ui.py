from pathlib import Path
import datetime as dt
import html
import json
from urllib.parse import parse_qs, urlparse

import satellite_planner
from engine_client import GridResult
from satellite_planner import APP


USER_ID = "test-user"


def _client():
    satellite_planner.APP.config["TESTING"] = True
    satellite_planner._USER_STATES.pop(USER_ID, None)
    client = APP.test_client()
    with client.session_transaction() as flask_session:
        flask_session["user"] = {"sub": USER_ID}
    return client


def test_multibeam_repair_restores_geo_satellite_names_from_beam_labels():
    satellites = [
        {"name": "Beam-1", "lon": 14, "inc": 58},
        {"name": "Beam-2", "lon": 13, "inc": 0},
        {"name": "GEO-3", "lon": 20, "inc": 0},
    ]
    beams = [
        {"label": "Beam-1", "target_lat": 16, "target_lon": 0, "freq_group": 1},
        {"label": "Beam-2", "target_lat": 13, "target_lon": 0, "freq_group": 2},
    ]

    repaired = satellite_planner._repair_geo_satellite_names_for_multibeam(satellites, beams)

    assert [sat["name"] for sat in repaired] == ["GEO-1", "GEO-2", "GEO-3"]
    assert repaired[0]["lon"] == 14
    assert repaired[1]["inc"] == 0


def test_geo_satellite_sync_is_scoped_to_satellite_rows():
    script = (Path(APP.root_path) / "static" / "js" / "form-manager.js").read_text(encoding="utf-8")

    assert "geo-satellite-entry" in script
    assert "multibeam-entry" in script
    assert "querySelectorAll('#geo-satellite-list .geo-satellite-entry')" in script


def test_multibeam_footprint_viewer_draws_beam_footprints():
    script = (Path(APP.root_path) / "static" / "js" / "footprint-viewer.js").read_text(encoding="utf-8")

    assert "fp.sat_id || fp.beam_id || fp.beam_label || fp.label" in script
    assert "updateFootprints(beamFootprints || [])" in script
    assert "function beamFootprintsToGeoJson(footprints)" in script
    assert "createRxHeatmapOverlay(cinrGrid, cinrBounds, beamFootprints)" in script
    assert "HeatmapGenerator.generate(maskedGrid, bounds, 4, footprintMask" in script


def test_multibeam_footprint_payload_keeps_all_geo_satellites():
    source = (Path(APP.root_path) / "satellite_planner.py").read_text(encoding="utf-8")

    assert "viewer_satellites = [" in source
    assert '"satellites": viewer_satellites' in source


def test_geo_footprint_defaults_to_minus_115_for_manual_and_other_geo_sources():
    script = (Path(APP.root_path) / "static" / "js" / "form-manager.js").read_text(encoding="utf-8")
    source = (Path(APP.root_path) / "satellite_planner.py").read_text(encoding="utf-8")

    assert "return analysisMode === 'footprint' && constMode === 'geo';" in script
    assert 'default_rx_threshold_dbm = -115.0 if const_mode == "geo" else -110.0' in source


def test_multibeam_footprint_timestep_returns_requested_run_clutter():
    client = _client()
    us = satellite_planner.get_user_state(USER_ID)
    envelope_a = {"notices": [{"code": "clutter.data_unavailable", "count": 2, "total": 4}]}
    envelope_b = {"notices": [{"code": "clutter.data_unavailable", "count": 9, "total": 10}]}
    for run_id, envelope in (("footprint-a", envelope_a), ("footprint-b", envelope_b)):
        satellite_planner._store_prepared_run(
            us,
            us.progress.prepared_footprint_by_run,
            run_id,
            {"run_id": run_id},
            "footprint",
            {
                "config": {"multibeam": True, "clutter": envelope},
                "footprints": [
                    {
                        "timestamp": "2026-10-01T00:00:00+00:00",
                        "footprints": [],
                        "satellites": [],
                        "multibeam": True,
                        "beam_footprints": [],
                        "clutter": {"notices": [{"code": "clutter.data_unavailable", "count": 3, "total": 5}]},
                    }
                ],
                "rx_power_threshold_dbm": -110.0,
            },
        )

    response = client.get("/footprint_timestep/0?run_id=footprint-a")

    assert response.status_code == 200
    assert response.get_json()["clutter"] == {
        "notices": [{"code": "clutter.data_unavailable", "count": 3, "total": 5}]
    }


def test_multibeam_footprint_ready_page_keeps_run_scoped_clutter():
    client = _client()
    us = satellite_planner.get_user_state(USER_ID)
    envelope_a = {"notices": [{"code": "clutter.data_unavailable", "count": 2, "total": 4}]}
    envelope_b = {"notices": [{"code": "clutter.data_unavailable", "count": 9, "total": 10}]}
    for run_id, envelope in (("footprint-ready-a", envelope_a), ("footprint-ready-b", envelope_b)):
        satellite_planner._store_prepared_run(
            us,
            us.progress.prepared_footprint_by_run,
            run_id,
            {"run_id": run_id},
            "footprint",
            {
                "config": {
                    "const_mode": "geo",
                    "multibeam": True,
                    "multibeam_config": {"beams": []},
                    "beam_footprints": [],
                    "clutter": envelope,
                },
                "footprints": [],
                "rx_power_threshold_dbm": -110.0,
            },
        )

    for run_id, envelope in (("footprint-ready-a", envelope_a), ("footprint-ready-b", envelope_b)):
        response = client.get(f"/footprint?ready=1&run_id={run_id}")
        assert response.status_code == 200
        page = html.unescape(response.get_data(as_text=True))
        assert f'"count": {envelope["notices"][0]["count"]}' in page
        assert f'"total": {envelope["notices"][0]["total"]}' in page


def test_multibeam_footprint_prepare_merges_cinr_clutter_counts(monkeypatch, tmp_path):
    client = _client()
    params = {
        "const_mode": "geo",
        "analysis_mode": "footprint",
        "geo_source": "manual",
        "geo_satellites_json": json.dumps(
            [{"id": "GEO-1", "name": "GEO-1", "lat": 0.0, "lon": 77.0, "alt_km": 35786.0}]
        ),
        "multibeam_enabled": "1",
        "multibeam_json": json.dumps([{"label": "B1", "target_lat": 12.0, "target_lon": 77.0}]),
        "freq_reuse_factor": "1",
        "rf_schema_version": "1",
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": "50",
        "eirp": "70",
        "rx_gain": "0",
        "frequency": "12",
        "antenna_model": "gaussian",
        "beamwidth": "3",
        "prepare": "1",
    }

    monkeypatch.setattr(
        satellite_planner,
        "_radio_footprint_http",
        lambda *args, **kwargs: {
            "footprints": [{
                "sat_id": "GEO-1",
                "boundary": [[11.0, 76.0], [13.0, 76.0], [12.0, 78.0]],
                "has_footprint": True,
            }],
            "clutter_counts": {"total": 4, "data_unavailable": 2},
        },
    )
    monkeypatch.setattr(satellite_planner, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(
        satellite_planner,
        "_radio_multibeam_cinr_http",
        lambda **kwargs: GridResult(
            [{"lat": 12.0, "lon": 77.0, "cinr_db": 10.0}],
            {"min_lat": 11.0, "max_lat": 13.0, "min_lon": 76.0, "max_lon": 78.0},
            clutter_counts={"total": 6, "data_unavailable": 1},
        ),
    )
    monkeypatch.setattr(satellite_planner, "resolve_output_dir", lambda: tmp_path)
    monkeypatch.setattr("csv_writers.write_multibeam_footprint_csv", lambda *args, **kwargs: None)
    monkeypatch.setattr("csv_writers.write_multibeam_cinr_csv", lambda *args, **kwargs: None)

    response = client.get("/footprint", query_string=params)

    assert response.status_code == 302
    location = response.headers["Location"]
    run_id = parse_qs(urlparse(location).query)["run_id"][0]
    assert client.get(location).status_code == 200
    prepared = satellite_planner.get_user_state(USER_ID).progress.prepared_footprint_by_run[run_id]
    notice = next(item for item in prepared["config"]["clutter"]["notices"] if item["code"] == "clutter.data_unavailable")
    assert (notice["count"], notice["total"]) == (3, 10)
    assert prepared["footprints"][0]["clutter_counts"] == {
        "total": 10,
        "data_unavailable": 3,
        "rasterio_unavailable": False,
    }


def test_footprint_poll_returns_clutter_for_requested_run(monkeypatch):
    client = _client()
    us = satellite_planner.get_user_state(USER_ID)
    us.footprint_session_active = True
    us.footprint_session_start = dt.datetime.now(dt.timezone.utc)
    us.footprint_session_duration = 1800.0
    us.constellation_sats = [{"id": "GEO-1", "name": "GEO-1", "lat": 10.0, "lon": 20.0, "alt_km": 35786.0}]
    us.footprint_rf_params = {
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": 50,
        "freq_hz": 17.7e9,
    }
    us.cached_rf_params = {}
    seen_run_ids = []

    monkeypatch.setattr(satellite_planner, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(
        satellite_planner,
        "_restore_new_live_run_from_request",
        lambda state, analysis: ("footprint-poll", {"kind": "live_source_selection_v2"}),
    )
    monkeypatch.setattr(
        satellite_planner,
        "_radio_footprint_http",
        lambda *args, **kwargs: {
            "footprints": [],
            "clutter_counts": {"total": 4, "data_unavailable": 2},
        },
    )
    monkeypatch.setattr(satellite_planner, "_write_footprint_csv", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        satellite_planner,
        "resolve_run_output_dir",
        lambda run_id=None: seen_run_ids.append(run_id) or None,
    )

    response = client.get("/footprint_poll?run_id=footprint-poll")

    assert response.status_code == 200
    notice = next(
        item for item in response.get_json()["clutter"]["notices"] if item["code"] == "clutter.data_unavailable"
    )
    assert (notice["count"], notice["total"]) == (2, 4)
    assert seen_run_ids == ["footprint-poll"]


def test_multibeam_footprint_viewer_renders_clutter_notices():
    template = (Path(APP.root_path) / "templates" / "footprint_viewer.html").read_text(encoding="utf-8")
    script = (Path(APP.root_path) / "static" / "js" / "footprint-viewer.js").read_text(encoding="utf-8")

    assert '<div id="clutter-notices"></div>' in template
    assert 'js/clutter-notices.js' in template
    assert "updateClutterNotices(data.clutter)" in script
    assert "fetch('/footprint_poll'" in script
