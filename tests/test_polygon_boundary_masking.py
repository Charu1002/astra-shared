"""Regression test for a real bug: the coverage heatmap always rendered the
full polygon bbox rectangle instead of being clipped to the drawn shape.

Root cause: applyBoundaryMask() in heatmap-generator.js requires a GeoJSON
FeatureCollection (it reads boundary.features and silently no-ops otherwise —
not an error, just a masking skip). But polygons are stored on disk as a bare
Feature (see save_polygon_geojson / polygon_import.py), and
_compute_polygon_coverage() was passing that Feature straight through as
"boundary" without wrapping it — so masking silently did nothing for every
polygon-mode run.
"""

import os

os.environ["TESTING"] = "1"

from satellite_planner import _as_boundary_feature_collection

FEATURE = {
    "type": "Feature",
    "properties": {"name": "Bengaluru_Region"},
    "geometry": {
        "type": "Polygon",
        "coordinates": [[[77.5, 12.9], [77.6, 12.9], [77.6, 13.0], [77.5, 13.0], [77.5, 12.9]]],
    },
}


def test_bare_feature_gets_wrapped_in_feature_collection():
    result = _as_boundary_feature_collection(FEATURE)
    assert result["type"] == "FeatureCollection"
    assert result["features"] == [FEATURE]
    # This is exactly what applyBoundaryMask() checks before it will do anything.
    assert "features" in result and len(result["features"]) >= 1


def test_already_a_feature_collection_is_passed_through_unchanged():
    fc = {"type": "FeatureCollection", "features": [FEATURE]}
    result = _as_boundary_feature_collection(fc)
    assert result is fc


def test_multipolygon_feature_also_gets_wrapped():
    multi_feature = {
        "type": "Feature",
        "properties": {"name": "Island_Chain"},
        "geometry": {
            "type": "MultiPolygon",
            "coordinates": [
                [[[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]],
                [[[20.0, 20.0], [20.1, 20.0], [20.1, 20.1], [20.0, 20.1], [20.0, 20.0]]],
            ],
        },
    }
    result = _as_boundary_feature_collection(multi_feature)
    assert result["type"] == "FeatureCollection"
    assert result["features"][0]["geometry"]["type"] == "MultiPolygon"


def test_bare_polygon_geometry_gets_wrapped_as_a_feature():
    geometry = FEATURE["geometry"]
    result = _as_boundary_feature_collection(geometry)
    assert result == {
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "properties": {}, "geometry": geometry}],
    }
