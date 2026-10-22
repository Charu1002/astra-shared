import satellite_planner as sp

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


def _bbox_grid():
    """The rectangular bbox grid the radio engine returns: 4 x 4 whole-degree points."""
    return [
        {"lat": float(lat), "lon": float(lon), "sat_id": "FIXED_SAT", "rx": -90.0}
        for lat in range(4)
        for lon in range(4)
    ]


def _prepare_fixed_run(monkeypatch, user, **overrides):
    """Drive /globe prepare in fixed-satellite mode; return (csv_timesteps, cached payload)."""
    written = []

    def fake_build_coverage_grid(*args, **kwargs):
        bounds = {"west": 0.0, "east": 3.0, "south": 0.0, "north": 3.0, "latSteps": 4, "lonSteps": 4}
        return _bbox_grid(), bounds

    def fake_write_csv(timesteps, *args, **kwargs):
        written.extend(timesteps)

    monkeypatch.setattr(sp, "build_coverage_grid", fake_build_coverage_grid)
    monkeypatch.setattr(sp, "write_coverage_grid_csv", fake_write_csv)
    monkeypatch.setattr(sp, "load_country_boundary", lambda *a, **k: SQUARE)
    monkeypatch.setattr(sp, "load_city_boundary", lambda *a, **k: SQUARE)

    params = {**FIXED_COVERAGE_PARAMS, **overrides}
    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": user}
        response = client.get("/globe", query_string=params)

    body = response.get_json()
    assert response.status_code == 200, body
    assert body.get("ready") is True, body
    us = sp.get_user_state(user)
    prepared = us.progress.prepared_coverage_by_run[body["run_id"]]
    return written, prepared["payload"]


def _points(grid):
    return {(p["lat"], p["lon"]) for p in grid}


def test_country_preset_csv_keeps_only_points_inside_the_boundary(monkeypatch):
    written, _payload = _prepare_fixed_run(monkeypatch, "country-csv-filter")

    assert len(written) == 1
    assert _points(written[0]["grid"]) == INSIDE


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


def test_run_without_a_boundary_writes_the_whole_grid(monkeypatch):
    monkeypatch.setattr(sp, "load_country_boundary", lambda *a, **k: None)
    written = []
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda ts, *a, **k: written.extend(ts))
    monkeypatch.setattr(
        sp,
        "build_coverage_grid",
        lambda *a, **k: (_bbox_grid(), {"west": 0.0, "east": 3.0, "south": 0.0, "north": 3.0}),
    )

    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": "no-boundary"}
        response = client.get("/globe", query_string=FIXED_COVERAGE_PARAMS)

    assert response.status_code == 200, response.get_json()
    assert len(written[0]["grid"]) == 16


def test_polygon_mode_does_not_apply_the_country_filter(monkeypatch):
    """Polygon mode filters per region inside _compute_polygon_snapshot; the preset
    filter must stay out of its way."""
    written = []
    calls = []
    region = {"id": "p1", "name": "P", "step_km": 10.0}
    bucket = [{"id": "p1", "name": "P", "grid": _bbox_grid(), "bounds": {}, "boundary": SQUARE}]

    monkeypatch.setattr(sp, "_build_polygon_regions", lambda us, user_id: ([region], None))
    monkeypatch.setattr(sp, "_polygon_regions_union_bbox", lambda regions: (None, 1.5, 1.5, 100.0))
    monkeypatch.setattr(
        sp, "_compute_polygon_snapshot", lambda *a, **k: (bucket, _bbox_grid(), {})
    )
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda ts, *a, **k: written.extend(ts))
    monkeypatch.setattr(
        sp, "_filter_country_grid_points", lambda grid, boundary: calls.append(1) or grid
    )

    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": "polygon-mode"}
        response = client.get(
            "/globe", query_string={**FIXED_COVERAGE_PARAMS, "area_of_interest_mode": "polygon"}
        )

    assert response.status_code == 200, response.get_json()
    assert calls == []
    assert len(written[0]["grid"]) == 16
