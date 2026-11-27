"""A0 plan §7.7 item 8: served and N/A Coverage ticks use the same grid.

A served tick's grid comes from the radio engine (``rf_vectorized.generate_grid_arrays``
for a centre/span, ``generate_grid_arrays_from_bbox`` for a bbox; radio #71), which
samples the step it is sent and does not coarsen. A tick with no satellite is built in
the UI by ``build_na_grid``. Both must give the same axes, bounds and spacing, so a
served-to-N/A transition never changes the grid, at a normal latitude and near a pole.

``_engine_reference`` below is a copy of the two engine generators (radio
``rf_vectorized.py:374-458``), the expected result named by the plan (§7.1). The
named cases also carry independent expected values.
"""

from __future__ import annotations

import datetime as dt

import numpy as np
import pytest
from flask import session

import satellite_planner as sp
from engine_client import GridResult

USER_ID = "a0-na-grid-axes"

GEOMETRY_KEYS = (
    "west",
    "south",
    "east",
    "north",
    "latSteps",
    "lonSteps",
    "effectiveLatStepDeg",
    "effectiveLonStepDeg",
    "boundsSchemaVersion",
    "latStep",
    "lonStep",
)


def _engine_reference(center_lat, center_lon, span_km, step_km, bbox=None):
    """Copy of radio #71's generate_grid_arrays / generate_grid_arrays_from_bbox."""
    lat_km_to_deg = 1.0 / 110.574
    if bbox is not None:
        min_lon, min_lat, max_lon, max_lat = bbox
        mid = (min_lat + max_lat) / 2.0
        lon_km_to_deg = 1.0 / (111.320 * np.cos(np.radians(mid)) + 1e-9)
        lat_step = step_km * lat_km_to_deg
        lon_step = step_km * lon_km_to_deg
        lat_1d = np.clip(np.arange(min_lat, max_lat + lat_step * 0.5, lat_step), -90.0, 90.0)
        lon_1d = np.arange(min_lon, max_lon + lon_step * 0.5, lon_step)
        west, south, east, north = float(min_lon), float(min_lat), float(max_lon), float(max_lat)
    else:
        raw = 1.0 / (111.320 * np.cos(np.radians(center_lat)))
        capped = span_km > 0 and raw > 180.0 / span_km
        lon_km_to_deg = min(raw, 180.0 / span_km) if span_km > 0 else raw
        lat_start = center_lat - span_km * lat_km_to_deg
        lat_end = center_lat + span_km * lat_km_to_deg
        lon_start = center_lon - span_km * lon_km_to_deg
        lon_end = center_lon + span_km * lon_km_to_deg
        lat_step = step_km * lat_km_to_deg
        lon_step = step_km * lon_km_to_deg
        lat_1d = np.arange(lat_start, lat_end + lat_step * 0.5, lat_step)
        lon_1d = np.arange(lon_start, lon_end + lon_step * 0.5, lon_step)
        keep = (lat_1d >= -90.0 - 1e-9) & (lat_1d <= 90.0 + 1e-9)
        lat_1d = np.clip(lat_1d[keep], -90.0, 90.0)
        if lat_1d.size == 0:
            lat_1d = np.array([float(center_lat)])
        if capped and lon_1d.size > 1 and abs(lon_1d[-1] - lon_1d[0] - 360.0) < 1e-9:
            lon_1d = lon_1d[:-1]
        south = float(lat_start) if lat_start >= -90.0 else float(lat_1d[0])
        north = float(lat_end) if lat_end <= 90.0 else float(lat_1d[-1])
        if south > north:
            north = float(lat_1d[-1])
        west, east = float(lon_start), float(lon_end)
    lon_grid, lat_grid = np.meshgrid(lon_1d, lat_1d)
    bounds = {
        "west": west,
        "south": south,
        "east": east,
        "north": north,
        "latSteps": len(lat_1d),
        "lonSteps": len(lon_1d),
        "effectiveLatStepDeg": float(lat_step),
        "effectiveLonStepDeg": float(lon_step),
        "boundsSchemaVersion": 2,
        "latStep": float(lat_step),
        "lonStep": float(lon_step),
    }
    return lat_grid.ravel().tolist(), lon_grid.ravel().tolist(), bounds


# (centre lat, centre lon, half-span km, step km, bbox)
CASES = {
    # Normal latitude: 1.809° / 0.2713° = 6.67 steps, so the engine's half-step
    # endpoint rule gives 8 rows (the old N/A builder gave 7).
    "normal_latitude_span": (10.0, 20.0, 100.0, 30.0, None),
    "equator_3x3": (0.0, 0.0, 10.0, 10.0, None),
    "near_north_pole_span": (89.9, 0.0, 100.0, 25.0, None),
    "south_pole_one_point": (-90.0, 0.0, 10.0, 50.0, None),
    # A bbox converts longitude at the bbox's own mid-latitude, not the form centre.
    "normal_latitude_bbox": (10.0, 20.0, None, 20.0, (20.0, 40.0, 23.0, 45.0)),
    # A bbox whose final half-step row passes the pole is clipped onto it.
    "polar_bbox": (0.0, 0.0, None, 30.0, (-10.0, 89.0, 10.0, 89.98)),
}
# Below the engine's 1 km floor: the served tick is sampled at 1 km (not in CASES,
# whose N/A grid is compared with the generators at the step as sent).
SUB_KM = {"sub_km_span": (0.0, 0.0, 10.0, 0.25, None), "sub_km_bbox": (0.0, 0.0, None, 0.5, (0.0, 0.0, 0.1, 0.1))}


def _na(case):
    lat, lon, span, step, bbox = case
    return sp.build_na_grid(lat, lon, step, radius_km=span, bbox=bbox, user_id=USER_ID, requested_step_km=step)


@pytest.mark.parametrize("name", list(CASES))
def test_na_grid_matches_the_engine_grid(name):
    lat, lon, span, step, bbox = CASES[name]
    ref_lats, ref_lons, ref_bounds = _engine_reference(lat, lon, span if span else 500, step, bbox)

    points, bounds = _na(CASES[name])

    assert [p["lat"] for p in points] == ref_lats
    assert [p["lon"] for p in points] == ref_lons
    assert {k: bounds[k] for k in GEOMETRY_KEYS} == ref_bounds
    assert bounds["requestedStepKm"] == step
    assert bounds["spacingWasAdjusted"] is False


def test_named_cases_have_their_independent_values():
    _, bounds = _na(CASES["normal_latitude_span"])
    assert (bounds["latSteps"], bounds["lonSteps"]) == (8, 8)

    points, bounds = _na(CASES["equator_3x3"])
    assert (bounds["latSteps"], bounds["lonSteps"]) == (3, 3)
    assert bounds["effectiveLonStepDeg"] == 10.0 / 111.320

    # Plan §7.1: centre (−90°, 0°), 10 km half-span, 50 km step gives one point.
    points, bounds = _na(CASES["south_pole_one_point"])
    assert len(points) == 1 and points[0]["lat"] == -90.0
    assert (bounds["latSteps"], bounds["lonSteps"]) == (1, 1)
    assert bounds["south"] == -90.0
    assert bounds["north"] == pytest.approx(-89.9095628267, abs=1e-10)

    points, bounds = _na(CASES["polar_bbox"])
    assert max(p["lat"] for p in points) == 90.0
    assert bounds["north"] == 89.98


def test_na_grid_keeps_the_no_coverage_markers():
    points, _ = _na(CASES["equator_3x3"])
    for point in points:
        assert point["sat_id"] == "NO_VISIBLE_SAT"
        assert (point["sat_lat"], point["sat_lon"], point["sat_alt"]) == (-999.0, -999.0, -1.0)
        assert (point["rx"], point["distance_km"]) == (-999, -1)
        assert (point["elevation_deg"], point["azimuth_deg"], point["off_axis_deg"]) == (-999, -999, -999)
        assert (point["fspl"], point["pattern_db"], point["clutter"], point["doppler_hz"]) == (0, 0, 0, 0)


def test_na_grid_does_not_coarsen_where_the_engine_does_not(monkeypatch):
    # The served grid is never coarsened by the engine, so a large N/A tick keeps it too.
    monkeypatch.setattr(sp, "MAX_GRID_POINTS", 50)
    ref_lats, _, ref_bounds = _engine_reference(10.0, 20.0, 100.0, 5.0)

    points, bounds = sp.build_na_grid(10.0, 20.0, 5.0, radius_km=100.0, user_id=USER_ID, requested_step_km=5.0)

    assert len(points) == len(ref_lats) > 50
    assert {k: bounds[k] for k in GEOMETRY_KEYS} == ref_bounds
    assert bounds["spacingWasAdjusted"] is False


# Radio's /jobs/coverage worker samples at no less than 1 km before calling the generators
# (``step_km = max(step_km, 1.0)``, app._compute_prepared_coverage_grid).
ENGINE_MIN_STEP_KM = 1.0


def _fake_engine(**kwargs):
    """A served tick: the engine's grid for the request, with one serving satellite."""
    span = kwargs.get("span_km")
    lats, lons, bounds = _engine_reference(
        kwargs["center_lat"],
        kwargs["center_lon"],
        500.0 if span is None else span,
        max(kwargs["step_km"], ENGINE_MIN_STEP_KM),
        kwargs.get("bbox"),
    )
    sat = kwargs["satellites"][0]
    points = [{"lat": a, "lon": o, "sat_id": sat["id"], "rx": -90.0} for a, o in zip(lats, lons)]
    return GridResult(points, bounds)


@pytest.mark.parametrize(
    "name", ["normal_latitude_span", "near_north_pole_span", "normal_latitude_bbox", "sub_km_span"]
)
@pytest.mark.parametrize("max_points", [None, 50])
def test_a_served_to_na_transition_keeps_the_grid(monkeypatch, name, max_points):
    if max_points is not None:
        monkeypatch.setattr(sp, "MAX_GRID_POINTS", max_points)
    monkeypatch.setattr(sp, "_radio_coverage_http", _fake_engine)
    lat, lon, span, step, bbox = {**CASES, **SUB_KM}[name]
    if max_points is not None and name not in SUB_KM:
        step = step / 6.0  # a grid over the patched point limit
    snapshots = [
        [{"id": "SAT-1", "lat": lat, "lon": lon, "alt_km": 550.0}],
        [],
        [{"id": "SAT-1", "lat": lat, "lon": lon, "alt_km": 550.0}],
    ]

    with sp.APP.test_request_context("/"):
        session["user"] = {"sub": USER_ID}
        ticks = sp.compute_temporal_coverage_grid(
            dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc),
            3 * 60 / 3600,
            60,
            lat,
            lon,
            span,
            bbox,
            step,
            10.0,
            40.0,
            30.0,
            4.5,
            12e9,
            progress_cb=lambda message: None,
            precomputed_sat_snapshots=snapshots,
            user_id=USER_ID,
            requested_step_km=step,
        )

    served, na, served_again = ticks
    assert {p["sat_id"] for p in served["grid"]} == {"SAT-1"}
    assert {p["sat_id"] for p in na["grid"]} == {"NO_VISIBLE_SAT"}
    assert [(p["lat"], p["lon"]) for p in na["grid"]] == [(p["lat"], p["lon"]) for p in served["grid"]]
    assert na["bounds"] == served["bounds"] == served_again["bounds"]


@pytest.mark.parametrize("name", list(SUB_KM))
def test_na_grid_samples_at_the_engines_1_km_floor(name):
    # The form allows 0.25 km, but Radio samples at no less than 1 km; the N/A tick must
    # use the same (coarser) grid, not 16 times as many points at 0.25 km.
    lat, lon, span, step, bbox = SUB_KM[name]
    ref_lats, ref_lons, ref_bounds = _engine_reference(lat, lon, span if span else 500, ENGINE_MIN_STEP_KM, bbox)

    points, bounds = sp.build_na_grid(
        lat, lon, step, radius_km=span, bbox=bbox, user_id=USER_ID, requested_step_km=step
    )

    assert [p["lat"] for p in points] == ref_lats
    assert [p["lon"] for p in points] == ref_lons
    assert {k: bounds[k] for k in GEOMETRY_KEYS} == ref_bounds
    assert bounds["requestedStepKm"] == step


def test_sub_km_na_grid_point_count_is_the_1_km_count():
    # Independent count: a 10 km half-span at the equator sampled at 1 km is 21 x 21 points
    # (at 0.25 km it would be 81 x 81 = 6561).
    points, bounds = sp.build_na_grid(0.0, 0.0, 0.25, radius_km=10.0, user_id=USER_ID, requested_step_km=0.25)
    assert (bounds["latSteps"], bounds["lonSteps"]) == (21, 21)
    assert len(points) == 441


def test_a_served_to_na_transition_above_100000_points_keeps_the_grid(monkeypatch):
    # Plan 7.7 item 8 at the real MAX_GRID_POINTS (not patched): a 200 km half-span at 1 km
    # is 401 x 401 points, above 100,000. The old N/A builder coarsened such a grid to fit
    # 100,000 points, so its N/A tick changed the step; the N/A tick must keep the served grid.
    monkeypatch.setattr(sp, "_radio_coverage_http", _fake_engine)
    lat, lon, span, step = 0.0, 0.0, 200.0, 1.0
    snapshots = [
        [{"id": "SAT-1", "lat": lat, "lon": lon, "alt_km": 550.0}],
        [],
        [{"id": "SAT-1", "lat": lat, "lon": lon, "alt_km": 550.0}],
    ]

    with sp.APP.test_request_context("/"):
        session["user"] = {"sub": USER_ID}
        served, na, served_again = sp.compute_temporal_coverage_grid(
            dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc),
            3 * 60 / 3600,
            60,
            lat,
            lon,
            span,
            None,
            step,
            10.0,
            40.0,
            30.0,
            4.5,
            12e9,
            progress_cb=lambda message: None,
            precomputed_sat_snapshots=snapshots,
            user_id=USER_ID,
            requested_step_km=step,
        )

    assert sp.MAX_GRID_POINTS == 100000
    assert len(served["grid"]) == 401 * 401 > sp.MAX_GRID_POINTS
    assert {p["sat_id"] for p in na["grid"]} == {"NO_VISIBLE_SAT"}
    assert len(na["grid"]) == len(served["grid"])
    assert [(p["lat"], p["lon"]) for p in na["grid"]] == [(p["lat"], p["lon"]) for p in served["grid"]]
    assert na["bounds"] == served["bounds"] == served_again["bounds"]
