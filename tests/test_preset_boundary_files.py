"""Every preset boundary file, filtered the way a preset run filters its CSV.

PR #101 review, P2-4 (1) and (2). The route tests stub the boundary with a
valid square, which cannot show the bug where self-intersecting parts of the
real files were dropped. These tests run the real files through the same
helper the web app and the CLI use and compare against an independent
make_valid() reference. They skip when the astra-data boundaries are absent.
"""

import json
from pathlib import Path

import numpy as np
import pytest
import shapely
from shapely.geometry import shape as to_shape

import satellite_planner as sp
from polygon_geometry import filter_preset_csv_timesteps, preset_boundary_shape

BOUNDARIES_DIR = Path(sp.BOUNDARIES_DIR)
BOUNDARY_FILES = sorted(BOUNDARIES_DIR.rglob("*.geojson")) if BOUNDARIES_DIR.is_dir() else []

pytestmark = pytest.mark.skipif(not BOUNDARY_FILES, reason="astra-data boundaries not available")


def _engine_grid(bbox, step_km):
    """Copy of astra-radio-engine rf_vectorized.generate_grid_arrays_from_bbox."""
    min_lon, min_lat, max_lon, max_lat = bbox
    center_lat = (min_lat + max_lat) / 2.0
    lat_step = step_km / 110.574
    lon_step = step_km / (111.320 * np.cos(np.radians(center_lat)) + 1e-9)
    lat_1d = np.arange(min_lat, max_lat + lat_step * 0.5, lat_step)
    lon_1d = np.arange(min_lon, max_lon + lon_step * 0.5, lon_step)
    lon_g, lat_g = np.meshgrid(lon_1d, lat_1d)
    return [{"lat": float(a), "lon": float(o)} for a, o in zip(lat_g.ravel(), lon_g.ravel())]


def _padded_bbox(boundary):
    """The 5%-padded bbox /globe sends to the engine."""
    b = sp.get_geojson_bounding_box(boundary)
    pad_lat, pad_lon = (b[3] - b[1]) * 0.05, (b[2] - b[0]) * 0.05
    return (b[0] - pad_lon, b[1] - pad_lat, b[2] + pad_lon, b[3] + pad_lat)


def _load(path: Path):
    """Load a boundary file the way its preset is loaded, with its default granularity."""
    rel = path.relative_to(BOUNDARIES_DIR)
    if rel.parts[0] == "cities":
        return sp.load_city_boundary(f"{rel.parts[1]}/{path.stem}", BOUNDARIES_DIR, lambda _m: None), 2.0
    if len(rel.parts) == 2:
        return sp.load_country_boundary(rel.parts[0], BOUNDARIES_DIR, lambda _m: None, state_code=path.stem), 25.0
    return sp.load_country_boundary(path.stem, BOUNDARIES_DIR, lambda _m: None), 25.0


def _reference_mask(boundary, grid):
    """Independent reference: make_valid() of every feature, unioned, boundary-inclusive."""
    geoms = [shapely.make_valid(to_shape(f["geometry"])) for f in boundary["features"] if f.get("geometry")]
    reference = shapely.unary_union(geoms).buffer(1e-9)
    lons = np.array([p["lon"] for p in grid])
    lats = np.array([p["lat"] for p in grid])
    return shapely.contains_xy(reference, lons, lats)


def _key(point):
    return (point["lat"], point["lon"])


@pytest.mark.parametrize("path", BOUNDARY_FILES, ids=[p.relative_to(BOUNDARIES_DIR).as_posix() for p in BOUNDARY_FILES])
def test_preset_csv_rows_match_the_make_valid_reference(path):
    boundary, step_km = _load(path)
    assert boundary is not None, f"{path} did not load"
    grid = _engine_grid(_padded_bbox(boundary), step_km)

    shape = preset_boundary_shape(boundary)
    assert shape is not None
    csv_timesteps, rows = filter_preset_csv_timesteps([{"grid": grid}], shape)

    expected = {_key(p) for p, keep in zip(grid, _reference_mask(boundary, grid)) if keep}
    assert {_key(p) for p in csv_timesteps[0]["grid"]} == expected
    assert rows == len(expected)


@pytest.mark.parametrize(
    ("state", "reference_rows"),
    [("mizoram", 34), ("andaman_and_nicobar_islands", 12)],
)
def test_self_intersecting_state_keeps_every_inside_point_at_25_km(state, reference_rows):
    """Regression for P1-1: at c46d4ae Mizoram kept 21 of 34 and Andaman 7 of 12,
    because their self-intersecting parts were skipped."""
    if not (BOUNDARIES_DIR / "india" / f"{state}.geojson").exists():
        pytest.skip(f"{state} boundary not available")
    boundary = sp.load_country_boundary("india", BOUNDARIES_DIR, lambda _m: None, state_code=state)
    raw = json.loads((BOUNDARIES_DIR / "india" / f"{state}.geojson").read_text(encoding="utf-8"))
    assert any(not to_shape(f["geometry"]).is_valid for f in raw["features"]), "fixture lost its invalid part"
    grid = _engine_grid(_padded_bbox(boundary), 25.0)

    assert len(sp._filter_country_grid_points(grid, boundary)) == reference_rows
