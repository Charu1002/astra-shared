import datetime as dt
import json
import logging

import pytest

import polygon_geometry
import satellite_planner as sp
from polygon_geometry import preset_boundary_shape

# A 2x2 degree square. Grid points sit on whole degrees, so exactly the four
# points at lat/lon 1 and 2 fall inside it and the other twelve are outside.
SQUARE = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[0.5, 0.5], [2.5, 0.5], [2.5, 2.5], [0.5, 2.5], [0.5, 0.5]]],
            },
        }
    ],
}
INSIDE = {(1.0, 1.0), (1.0, 2.0), (2.0, 1.0), (2.0, 2.0)}

# A square between grid points: no whole-degree point falls inside it.
SLIVER = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[1.2, 1.2], [1.4, 1.2], [1.4, 1.4], [1.2, 1.4], [1.2, 1.2]]],
            },
        }
    ],
}

FIXED_COVERAGE_PARAMS = {
    "const_mode": "fixed",
    "analysis_mode": "coverage",
    "prepare": "1",
    "country": "japan",
    "cov_lat": "1.5",
    "cov_lon": "1.5",
    "cov_side": "100",
    "grid_granularity": "10",
    "min_el_deg": "0",
    "fixed_sat_lat": "1.5",
    "fixed_sat_lon": "1.5",
    "fixed_sat_alt_km": "550",
    "eirp_dbw": "70",
    "rx_gain_dbi": "0",
    "frequency_ghz": "12",
    "antenna_model": "gaussian",
    "beamwidth_deg": "4.5",
    "additional_losses_db": "2",
    "polarization_loss_db": "0",
    "rf_schema_version": "1",
    "clutter_mode": "disabled",
}

SYNTHETIC_COVERAGE_PARAMS = {
    "const_mode": "synthetic",
    "analysis_mode": "coverage",
    "prepare": "1",
    "country": "japan",
    "num_planes": "1",
    "sats_per_plane": "1",
    "altitude_km": "550",
    "inclination_deg": "53",
    "cov_lat": "1.5",
    "cov_lon": "1.5",
    "cov_side": "100",
    "grid_granularity": "10",
    "min_el_deg": "0",
    "coverage_duration_h": "0.1",
    "coverage_step_s": "60",
    "frequency": "12",
    "eirp": "70",
    "rx_gain": "0",
    "beamwidth": "3",
    "rf_schema_version": "1",
    "clutter_mode": "disabled",
}

GEO_SATELLITES = [{"id": "GEO-1", "name": "GEO-1", "lat": 0.0, "lon": 1.5, "alt_km": 35786.0}]

GEO_COVERAGE_PARAMS = {
    "const_mode": "geo",
    "analysis_mode": "coverage",
    "prepare": "1",
    "country": "japan",
    "geo_source": "manual",
    "geo_satellites_json": json.dumps(GEO_SATELLITES),
    "cov_lat": "1.5",
    "cov_lon": "1.5",
    "cov_side": "100",
    "grid_granularity": "10",
    "min_el_deg": "0",
    "step_s": "60",
    "duration_h": "0.1",
    "frequency": "12",
    "eirp": "70",
    "rx_gain": "0",
    "beamwidth": "3",
    "rf_schema_version": "1",
    "clutter_mode": "disabled",
}

MULTIBEAM_PARAMS = {
    **GEO_COVERAGE_PARAMS,
    "multibeam_enabled": "1",
    "multibeam_json": json.dumps([{"label": "B1", "target_lat": 1.5, "target_lon": 1.5, "freq_group": 1}]),
    "freq_reuse_factor": "1",
    "duration_h": "1",
}


def test_country_grid_removes_points_outside_country_boundary():
    boundary = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
                },
            }
        ],
    }
    grid = [
        {"lat": 0.5, "lon": 0.5},
        {"lat": 1.5, "lon": 1.5},
    ]

    filtered = sp._filter_country_grid_points(grid, boundary)

    assert filtered == [{"lat": 0.5, "lon": 0.5}]


def test_self_intersecting_part_is_repaired_not_dropped():
    """P1-1: a bow-tie part is invalid, and the old shape builder skipped it, so
    every point inside it was dropped. make_valid() keeps both lobes."""
    bow_tie = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[0, 0], [4, 4], [4, 0], [0, 4], [0, 0]]],
                },
            }
        ],
    }
    grid = [{"lat": 2.0, "lon": 0.5}, {"lat": 2.0, "lon": 3.5}, {"lat": 0.5, "lon": 2.0}]

    assert sp._filter_country_grid_points(grid, bow_tie) == grid[:2]


def test_bare_geometry_boundary_is_filtered_not_skipped():
    """P2-3: a boundary that is a bare geometry used to give no parts, so the
    filter was silently skipped."""
    geometry = SQUARE["features"][0]["geometry"]

    assert preset_boundary_shape(geometry) is not None
    assert _points(sp._filter_country_grid_points(_bbox_grid(), geometry)) == INSIDE


def test_preset_boundary_shape_warns_when_a_feature_cannot_be_built(caplog):
    boundary = {
        "type": "FeatureCollection",
        "features": [
            SQUARE["features"][0],
            {"type": "Feature", "properties": {}, "geometry": {"type": "NotAGeometry"}},
        ],
    }

    with caplog.at_level(logging.WARNING, logger="polygon_geometry"):
        shape = preset_boundary_shape(boundary)

    assert shape is not None
    assert "Skipping unusable boundary feature 1" in caplog.text


def _bbox_grid():
    """The rectangular bbox grid the radio engine returns: 4 x 4 whole-degree points."""
    return [
        {"lat": float(lat), "lon": float(lon), "sat_id": "FIXED_SAT", "rx": -90.0}
        for lat in range(4)
        for lon in range(4)
    ]


def _bounds():
    return {"west": 0.0, "east": 3.0, "south": 0.0, "north": 3.0, "latSteps": 4, "lonSteps": 4}


def _stub_boundary(monkeypatch, boundary):
    monkeypatch.setattr(sp, "load_country_boundary", lambda *a, **k: boundary)
    monkeypatch.setattr(sp, "load_city_boundary", lambda *a, **k: boundary)


def _count_shape_builds(monkeypatch):
    builds = []
    real = sp.preset_boundary_shape

    def counting(boundary):
        builds.append(boundary)
        return real(boundary)

    monkeypatch.setattr(sp, "preset_boundary_shape", counting)
    return builds


def _capture_coverage_csv(monkeypatch, tmp_path):
    written = []
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda ts, *a, **k: written.extend(ts))
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(sp, "_publish_prepared_exports_to_run", lambda *a, **k: None)
    return written


def _prepare(user, params):
    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": user}
        response = client.get("/globe", query_string=params)
    body = response.get_json()
    assert response.status_code == 200, body
    assert body.get("ready") is True, body
    return body


def _prepare_fixed_run(monkeypatch, user, **overrides):
    """Drive /globe prepare in fixed-satellite mode; return (csv_timesteps, cached payload)."""
    written = []

    monkeypatch.setattr(sp, "build_coverage_grid", lambda *a, **k: (_bbox_grid(), _bounds()))
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda ts, *a, **k: written.extend(ts))
    _stub_boundary(monkeypatch, SQUARE)

    body = _prepare(user, {**FIXED_COVERAGE_PARAMS, **overrides})
    us = sp.get_user_state(user)
    prepared = us.progress.prepared_coverage_by_run[body["run_id"]]
    return written, prepared["payload"]


def _points(grid):
    return {(p["lat"], p["lon"]) for p in grid}


def test_country_preset_csv_keeps_only_points_inside_the_boundary(monkeypatch):
    written, _payload = _prepare_fixed_run(monkeypatch, "country-csv-filter")

    assert len(written) == 1
    assert _points(written[0]["grid"]) == INSIDE
    assert any("4 rows" in m for m in sp.get_user_state("country-csv-filter").progress.messages)


def test_country_preset_viewer_grid_stays_the_full_rectangle(monkeypatch):
    """The heatmap needs a complete row-major grid; thinning it hides the heatmap.

    heatmap-generator.js indexes the grid as row * lonSteps + col and refuses a grid
    whose points do not line up, so only the CSV is filtered. The country shape is
    applied on screen by applyBoundaryMask().
    """
    _written, payload = _prepare_fixed_run(monkeypatch, "country-viewer-grid")

    assert len(payload["grid"]) == 16
    assert (0.0, 0.0) in _points(payload["grid"])
    assert payload["boundary"] == SQUARE


def test_city_preset_csv_keeps_only_points_inside_the_boundary(monkeypatch):
    written, payload = _prepare_fixed_run(
        monkeypatch, "city-csv-filter", preset_type="city", city="japan/tokyo", country=""
    )

    assert _points(written[0]["grid"]) == INSIDE
    assert len(payload["grid"]) == 16


def test_city_preset_without_a_city_uses_the_country_boundary(monkeypatch):
    """/globe falls back to the country when preset_type is city but no city is
    given; the filter must follow the same precedence, not warn and skip."""
    written, _payload = _prepare_fixed_run(
        monkeypatch, "city-without-city", preset_type="city", city="", country="japan"
    )

    assert _points(written[0]["grid"]) == INSIDE
    messages = sp.get_user_state("city-without-city").progress.messages
    assert not any("could not be applied" in m for m in messages)


def test_run_without_a_boundary_writes_the_whole_grid(monkeypatch):
    monkeypatch.setattr(sp, "load_country_boundary", lambda *a, **k: None)
    written = []
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda ts, *a, **k: written.extend(ts))
    monkeypatch.setattr(
        sp,
        "build_coverage_grid",
        lambda *a, **k: (_bbox_grid(), {"west": 0.0, "east": 3.0, "south": 0.0, "north": 3.0}),
    )

    _prepare("no-boundary", FIXED_COVERAGE_PARAMS)

    assert len(written[0]["grid"]) == 16
    messages = sp.get_user_state("no-boundary").progress.messages
    assert not any("could not be applied" in m for m in messages)


POLAR_SQUARE = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[0.0, 89.0], [1.0, 89.0], [1.0, 90.0], [0.0, 90.0], [0.0, 89.0]]],
            },
        }
    ],
}


def _record_coverage_grid_calls(monkeypatch):
    calls = []

    def fake_build_coverage_grid(*args, **kwargs):
        calls.append((args, kwargs))
        return _bbox_grid(), _bounds()

    monkeypatch.setattr(sp, "build_coverage_grid", fake_build_coverage_grid)
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda ts, *a, **k: None)
    return calls


def test_globe_sends_the_pole_clamped_preset_bbox_to_the_engine(monkeypatch):
    """Issue #64: /globe must pass the preset's padded bbox, clamped at the pole."""
    calls = _record_coverage_grid_calls(monkeypatch)
    _stub_boundary(monkeypatch, POLAR_SQUARE)

    _prepare("globe-polar-bbox", FIXED_COVERAGE_PARAMS)

    assert calls
    args, kwargs = calls[0]
    assert kwargs["bbox"] == pytest.approx((-0.05, 88.95, 1.05, 90.0))
    assert tuple(args[:2]) == pytest.approx((89.475, 0.5))


def test_globe_falls_back_to_the_manual_centre_for_an_empty_boundary(monkeypatch):
    calls = _record_coverage_grid_calls(monkeypatch)
    _stub_boundary(monkeypatch, {})

    _prepare("globe-empty-boundary", FIXED_COVERAGE_PARAMS)

    assert calls
    args, kwargs = calls[0]
    assert kwargs.get("bbox") is None
    assert tuple(args[:2]) == (1.5, 1.5)


def test_polygon_mode_does_not_apply_the_preset_filter(monkeypatch):
    """Polygon mode filters per region inside _compute_polygon_snapshot; the preset
    filter must stay out of its way."""
    written = []
    calls = []
    region = {"id": "p1", "name": "P", "step_km": 10.0}
    bucket = [{"id": "p1", "name": "P", "grid": _bbox_grid(), "bounds": {}, "boundary": SQUARE}]

    monkeypatch.setattr(sp, "_build_polygon_regions", lambda us, user_id: ([region], None))
    monkeypatch.setattr(sp, "_polygon_regions_union_bbox", lambda regions: (None, 1.5, 1.5, 100.0))
    monkeypatch.setattr(sp, "_compute_polygon_snapshot", lambda *a, **k: (bucket, _bbox_grid(), {}))
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda ts, *a, **k: written.extend(ts))
    monkeypatch.setattr(sp, "preset_boundary_shape", lambda boundary: calls.append(1))
    monkeypatch.setattr(sp, "filter_preset_csv_timesteps", lambda *a, **k: calls.append(2))

    _prepare("polygon-mode", {**FIXED_COVERAGE_PARAMS, "area_of_interest_mode": "polygon"})

    assert calls == []
    assert len(written[0]["grid"]) == 16


def _temporal_timesteps(count=3):
    return [{"time_iso": f"2026-01-01T00:0{i}:00Z", "grid": _bbox_grid(), "bounds": _bounds()} for i in range(count)]


def _stub_temporal(monkeypatch):
    monkeypatch.setattr(sp, "compute_temporal_coverage_grid", lambda **k: _temporal_timesteps())
    monkeypatch.setattr(
        sp,
        "propagate_satellite_positions",
        lambda *a, **k: [{"id": "SAT-1", "name": "SAT-1", "lat": 1.5, "lon": 1.5, "alt_km": 550.0}],
    )


@pytest.mark.parametrize("params", [SYNTHETIC_COVERAGE_PARAMS, GEO_COVERAGE_PARAMS], ids=["synthetic", "geo"])
def test_temporal_run_filters_every_timestep_and_builds_the_shape_once(monkeypatch, tmp_path, params):
    """P2-1: the shape used to be rebuilt for every timestep (about 1.25 s each for
    Andhra Pradesh). It is now built once per preset and cached across runs."""
    written = _capture_coverage_csv(monkeypatch, tmp_path)
    _stub_boundary(monkeypatch, SQUARE)
    _stub_temporal(monkeypatch)
    builds = _count_shape_builds(monkeypatch)
    user = f"temporal-{params['const_mode']}"

    _prepare(user, params)

    assert len(written) == 3
    assert all(_points(ts["grid"]) == INSIDE for ts in written)
    assert len(builds) == 1
    assert any("(12 rows)" in m for m in sp.get_user_state(user).progress.messages)

    # A second run of the same preset reuses the cached shape.
    _prepare(user, params)
    assert len(builds) == 1
    assert len(written) == 6


def test_temporal_run_keeps_the_full_grid_for_the_viewer(monkeypatch, tmp_path):
    _capture_coverage_csv(monkeypatch, tmp_path)
    _stub_boundary(monkeypatch, SQUARE)
    _stub_temporal(monkeypatch)

    body = _prepare("temporal-viewer", SYNTHETIC_COVERAGE_PARAMS)

    us = sp.get_user_state("temporal-viewer")
    payload = us.progress.prepared_coverage_by_run[body["run_id"]]["payload"]
    assert len(payload["grid"]) == 16


def test_empty_preset_csv_warns_and_suggests_a_finer_granularity(monkeypatch, tmp_path):
    """P2-2: Chandigarh and Lakshadweep have no grid point inside at 25 km."""
    written = _capture_coverage_csv(monkeypatch, tmp_path)
    _stub_boundary(monkeypatch, SLIVER)
    _stub_temporal(monkeypatch)

    _prepare("empty-preset", SYNTHETIC_COVERAGE_PARAMS)

    assert all(ts["grid"] == [] for ts in written)
    warnings = [m for m in sp.get_user_state("empty-preset").progress.messages if m.startswith("Warning:")]
    assert len(warnings) == 1
    assert "only 0 of 16 grid points" in warnings[0]
    assert "finer granularity" in warnings[0]


def test_filter_that_cannot_be_applied_warns(monkeypatch, tmp_path):
    """P2-3: the fallback to the full rectangle is no longer silent."""
    written = _capture_coverage_csv(monkeypatch, tmp_path)
    _stub_boundary(monkeypatch, SQUARE)
    _stub_temporal(monkeypatch)
    monkeypatch.setattr(sp, "preset_boundary_shape", lambda boundary: None)

    _prepare("filter-not-applied", SYNTHETIC_COVERAGE_PARAMS)

    assert all(len(ts["grid"]) == 16 for ts in written)
    messages = sp.get_user_state("filter-not-applied").progress.messages
    assert any("boundary filter could not be applied" in m and "full bounding box" in m for m in messages)


def test_web_multibeam_csv_keeps_only_points_inside_the_boundary(monkeypatch, tmp_path):
    captured = {}
    cinr_grid = [{**p, "sat_id": "GEO-1", "beam_id": "B1", "cinr_db": 12.0} for p in _bbox_grid()]
    _stub_boundary(monkeypatch, SQUARE)
    monkeypatch.setattr(
        sp, "propagate_satellite_positions", lambda *a, **k: [{**GEO_SATELLITES[0], "canonical_sat_id": "GEO-1"}]
    )

    def fake_multibeam(**kwargs):
        captured["request"] = kwargs
        return cinr_grid, _bounds()

    monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", fake_multibeam)
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(sp, "_publish_prepared_exports_to_run", lambda *a, **k: None)
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda ts, *a, **k: captured.setdefault("grid", ts[0]["grid"]))

    body = _prepare("web-multibeam", {**MULTIBEAM_PARAMS, "min_el_deg": "15"})

    assert _points(captured["grid"]) == INSIDE
    us = sp.get_user_state("web-multibeam")
    assert any("coverage_grid.csv (4 rows)" in m for m in us.progress.messages)
    payload = us.progress.prepared_coverage_by_run[body["run_id"]]["payload"]
    assert len(payload["grid"]) == 16
    assert captured["request"]["min_el_deg"] == 15.0
    assert captured["request"]["rf_params"]["min_el_deg"] == 15.0


@pytest.mark.parametrize("form_mask, expected", [("0", 0.0), ("15", 15.0)])
def test_web_multibeam_fallback_retry_sends_the_form_mask(
    monkeypatch, tmp_path, radio_engine_session, form_mask, expected
):
    """When the first engine call fails, the fallback retry must still send the form mask."""
    cinr_grid = [{**p, "sat_id": "GEO-1", "beam_id": "B1", "cinr_db": 12.0} for p in _bbox_grid()]
    _stub_boundary(monkeypatch, SQUARE)
    monkeypatch.setattr(
        sp, "propagate_satellite_positions", lambda *a, **k: [{**GEO_SATELLITES[0], "canonical_sat_id": "GEO-1"}]
    )
    # Only the primary planner alias fails; multibeam_cinr_client keeps its own real alias.
    monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", lambda **kwargs: None)
    posted = radio_engine_session(cinr_grid, _bounds())
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(sp, "_publish_prepared_exports_to_run", lambda *a, **k: None)
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda *a, **k: None)

    _prepare(f"web-multibeam-fallback-{form_mask}", {**MULTIBEAM_PARAMS, "min_el_deg": form_mask})

    multibeam_posts = [p for p in posted if "beams" in p]
    assert len(multibeam_posts) == 1
    assert multibeam_posts[0]["min_el_deg"] == expected


# --- /poll -----------------------------------------------------------------

POLL_USER = "preset-poll-user"


def _poll_aoi(const_mode, **extra):
    return {
        "lat": 1.5,
        "lon": 1.5,
        "side_length_km": 100,
        "bbox": None,
        "step_km": 10,
        "min_el_deg": 0,
        "time_multiplier": 1.0,
        "refresh_sec": 5,
        "beamwidth_deg": 4.5,
        "frequency_hz": 12e9,
        "const_mode": const_mode,
        "area_of_interest_mode": "country_preset",
        "preset_type": "country",
        "country": "japan",
        "state": "",
        "city": "",
        "category_id": 52,
        "duration_h": 1.0,
        **extra,
    }


@pytest.fixture
def poll_client():
    sp._USER_STATES.pop(POLL_USER, None)
    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": POLL_USER}
        yield client
    sp._USER_STATES.pop(POLL_USER, None)


def _forbid_boundary_loading(monkeypatch):
    def forbidden(*_a, **_k):
        raise AssertionError("the boundary must not be loaded on this poll")

    monkeypatch.setattr(sp, "load_country_boundary", forbidden)
    monkeypatch.setattr(sp, "load_city_boundary", forbidden)
    monkeypatch.setattr(sp, "preset_boundary_shape", forbidden)


def _stub_poll_engine(monkeypatch):
    sats = [{"id": "SAT-1", "name": "SAT-1", "lat": 1.5, "lon": 1.5, "alt_km": 550.0}]
    monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *a, **k: sats)
    monkeypatch.setattr(sp, "_radio_coverage_http", lambda *a, **k: (_bbox_grid(), _bounds()))


def _start_live(active):
    us = sp.get_user_state(POLL_USER)
    us.coverage_aoi = _poll_aoi("live")
    now = dt.datetime.now(dt.timezone.utc)
    us.sim_start_time = now
    us.constellation_epoch = now
    us.live_session_active = active
    us.live_session_start = now
    us.live_session_duration = 3600.0
    return us


def test_live_poll_appends_only_inside_points_and_reuses_the_shape(monkeypatch, tmp_path, poll_client):
    _start_live(active=True)
    _stub_poll_engine(monkeypatch)
    _stub_boundary(monkeypatch, SQUARE)
    builds = _count_shape_builds(monkeypatch)
    appended = []

    def capture(timesteps, *a, **k):
        assert k.get("append") is True
        appended.extend(timesteps)

    monkeypatch.setattr(sp, "write_coverage_grid_csv", capture)
    monkeypatch.setattr(sp, "resolve_run_output_dir", lambda *a, **k: tmp_path)

    first = poll_client.get("/poll")
    second = poll_client.get("/poll")

    assert first.status_code == 200 and second.status_code == 200
    assert len(appended) == 2
    assert all(_points(ts["grid"]) == INSIDE for ts in appended)
    assert len(first.get_json()["grid"]) == 16
    assert len(builds) == 1


def test_live_poll_that_is_not_recording_does_not_load_the_boundary(monkeypatch, poll_client):
    _start_live(active=False)
    _stub_poll_engine(monkeypatch)
    _forbid_boundary_loading(monkeypatch)
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda *a, **k: pytest.fail("not recording"))

    response = poll_client.get("/poll")

    assert response.status_code == 200
    assert len(response.get_json()["grid"]) == 16


def test_live_poll_stops_without_appending_when_boundary_shape_fails(monkeypatch, poll_client):
    _start_live(active=True)
    _stub_poll_engine(monkeypatch)
    _stub_boundary(monkeypatch, SQUARE)
    appended = []
    monkeypatch.setattr(sp, "_preset_boundary_shape", lambda *a, **k: None)
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda timesteps, *a, **k: appended.extend(timesteps))

    response = poll_client.get("/poll")
    body = response.get_json()

    assert response.status_code == 200
    assert appended == []
    assert body["session_active"] is False
    assert "Boundary filter could not be applied for Japan" in body["error"]
    assert len(body["grid"]) == 16


def test_live_poll_stops_without_appending_when_boundary_contains_fails(monkeypatch, poll_client):
    _start_live(active=True)
    _stub_poll_engine(monkeypatch)
    _stub_boundary(monkeypatch, SQUARE)
    appended = []
    monkeypatch.setattr(
        polygon_geometry,
        "points_inside_preset_shape",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("GEOS failure")),
    )
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda timesteps, *a, **k: appended.extend(timesteps))

    response = poll_client.get("/poll")
    body = response.get_json()

    assert response.status_code == 200
    assert appended == []
    assert body["session_active"] is False
    assert "Boundary filter could not be applied for Japan" in body["error"]
    assert len(body["grid"]) == 16


def test_live_poll_warns_once_when_boundary_has_too_few_points(monkeypatch, poll_client):
    us = _start_live(active=True)
    _stub_poll_engine(monkeypatch)
    _stub_boundary(monkeypatch, SLIVER)
    appended = []
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda timesteps, *a, **k: appended.extend(timesteps))

    first = poll_client.get("/poll")
    second = poll_client.get("/poll")

    assert first.status_code == 200 and second.status_code == 200
    assert len(appended) == 2
    warnings = [message for message in us.progress.messages if message.startswith("Warning:")]
    assert len(warnings) == 1
    assert "finer granularity" in warnings[0]


@pytest.mark.parametrize("const_mode", ["geo", "synthetic"])
def test_non_live_poll_does_not_load_the_boundary(monkeypatch, poll_client, const_mode):
    us = sp.get_user_state(POLL_USER)
    us.coverage_aoi = _poll_aoi(const_mode)
    now = dt.datetime.now(dt.timezone.utc)
    us.sim_start_time = now
    us.constellation_epoch = now
    us.constellation_sats = []
    _stub_poll_engine(monkeypatch)
    _forbid_boundary_loading(monkeypatch)

    response = poll_client.get("/poll")

    # Before P2-1 the boundary was loaded while parsing the AOI, and a failure
    # there returned an empty poll.
    assert response.status_code == 200
    assert len(response.get_json()["grid"]) == 16
