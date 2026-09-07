"""
polygon_import.py

GeoJSON parsing for Polygon Import (Polygon-Based Coverage Prediction).

Phase 1 scope: GeoJSON only (.geojson/.json). KML/KMZ are deferred to a later
phase per veeresh's clarification (2026-07-13) — see the developer guide.

Pure function module, no Flask/project dependencies, mirrors csv_writers.py's
"pure I/O, importable outside the web app" convention.
"""

from __future__ import annotations

import json

_SUPPORTED_GEOMETRY_TYPES = ("Polygon", "MultiPolygon")

# Resource limits for uploaded files (GAP-POLY-07 / H7): the 20,000-point
# MAX_GRID_POINTS budget bounds generated *sampling* points, not raw uploaded
# geometry — nothing else stopped a file with millions of vertices from being
# parsed/validated/rendered/exported in full. MAX_UPLOAD_BYTES is capped at 5 MB
# to match the production nginx reverse proxy's client_max_body_size — keep the
# two in sync; raising one without the other either rejects legitimate uploads
# (app cap above nginx's) or lets nginx's generic 413 page fire instead of this
# module's clean error message (app cap below nginx's is fine, just redundant).
# Note: the largest real boundary file this app ships with
# (data/boundaries/india/andhra_pradesh.geojson: ~7.4 MB, 26 features, 34 rings,
# ~52,900 vertices) is now BIGGER than this limit — that file is only ever read
# server-side for the country-preset path, never re-uploaded through this import
# route, so it's unaffected; but a user's own custom AOI file of similar size
# would be rejected. Raise this (and nginx's client_max_body_size) together if
# that turns out to matter.
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_IMPORT_FEATURES = 2_000
MAX_IMPORT_RINGS = 5_000
MAX_IMPORT_VERTICES = 150_000


class PolygonImportError(ValueError):
    """Raised for malformed input that isn't a per-polygon validation failure
    (those are reported via polygon_geometry.validate_polygon_geometry instead).
    Callers should catch this and surface the spec's "Unsupported file format" /
    "No valid polygon geometry found" messages as appropriate."""


def parse_geojson_upload(file_bytes: bytes) -> list[dict]:
    """Parse an uploaded GeoJSON file into one or more named polygon entries,
    one per supported-geometry feature in a FeatureCollection (or a single
    entry for a bare Feature/geometry).

    This function's own per-feature split is unchanged, but its caller
    (satellite_planner.polygon_import route) no longer saves one polygon-list
    entry per returned item — as of 2026-08-26 (Veeresh) it merges every
    returned entry's geometry into a single combined MultiPolygon and saves
    ONE entry per uploaded file, superseding the 2026-08-09 review decision
    described in prior versions of this docstring (a FeatureCollection's
    features each got their own separately-named entry, e.g.
    data/boundaries/india/goa.geojson's 2 district features importing as 2
    separate polygons). That per-feature naming is still returned here and
    used by the route when there's exactly one feature; multi-feature files
    now fall back to the uploaded filename for the single merged entry's name
    instead, since no one feature's name represents the combined whole.

    Returns:
        List of {"name": str, "geojson": <Feature dict>} entries, one per
        supported-geometry feature in a FeatureCollection, or a single entry
        for a bare Feature/geometry. Empty list if the file parses as JSON
        but contains no supported polygon geometry — callers should treat
        that as "No valid polygon geometry found in the selected file."

    Raises:
        PolygonImportError: if the bytes aren't valid JSON at all (caller maps
            this to "Unsupported file format"), the file exceeds MAX_UPLOAD_BYTES,
            or the parsed geometry exceeds the feature/ring/vertex resource caps
            (see module-level MAX_IMPORT_* constants).
    """
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise PolygonImportError(
            f"The uploaded file is too large ({len(file_bytes) / (1024 * 1024):.1f} MB). "
            f"The maximum supported size is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB."
        )

    try:
        data = json.loads(file_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        # RecursionError guards against pathologically deep-nested JSON arrays
        # (a small file crafted with thousands of nested "[" levels) that would
        # otherwise blow Python's json decoder recursion limit uncaught.
        raise PolygonImportError("Unsupported file format.") from exc

    if not isinstance(data, dict):
        raise PolygonImportError("Unsupported file format.")

    geojson_type = data.get("type")

    if geojson_type == "FeatureCollection":
        features = [f for f in data.get("features", []) if _has_supported_geometry(f)]
        if not features:
            return []
        _enforce_import_limits(features)
        return [_make_entry(f) for f in features]

    if geojson_type == "Feature":
        if not _has_supported_geometry(data):
            return []
        _enforce_import_limits([data])
        return [_make_entry(data)]

    if geojson_type in _SUPPORTED_GEOMETRY_TYPES:
        feature = {"type": "Feature", "properties": {}, "geometry": data}
        _enforce_import_limits([feature])
        return [_make_entry(feature)]

    return []


def _count_geometry_rings_and_vertices(geometry: dict) -> tuple[int, int]:
    """Return (ring_count, vertex_count) for a single Polygon/MultiPolygon
    geometry dict, counting every ring (outer boundary and holes alike)."""
    coords = geometry.get("coordinates") or []
    geom_type = geometry.get("type")
    if geom_type == "Polygon":
        rings = coords
    elif geom_type == "MultiPolygon":
        rings = [ring for part in coords for ring in (part or [])]
    else:
        rings = []
    return len(rings), sum(len(ring) for ring in rings)


def _enforce_import_limits(features: list[dict]) -> None:
    """Reject an import whose feature/ring/vertex counts are large enough to
    risk exhausting memory/CPU during parse, validation, rendering, or export
    — independent of MAX_GRID_POINTS, which only bounds generated sampling
    points, not uploaded geometry complexity."""
    if len(features) > MAX_IMPORT_FEATURES:
        raise PolygonImportError(
            f"The imported file contains too many features ({len(features)}). "
            f"The maximum supported is {MAX_IMPORT_FEATURES}."
        )

    total_rings = 0
    total_vertices = 0
    for feature in features:
        rings, vertices = _count_geometry_rings_and_vertices(feature.get("geometry") or {})
        total_rings += rings
        total_vertices += vertices

    if total_rings > MAX_IMPORT_RINGS:
        raise PolygonImportError(
            f"The imported polygon geometry is too complex ({total_rings} rings). "
            f"The maximum supported is {MAX_IMPORT_RINGS}."
        )
    if total_vertices > MAX_IMPORT_VERTICES:
        raise PolygonImportError(
            f"The imported polygon geometry has too many vertices ({total_vertices}). "
            f"The maximum supported is {MAX_IMPORT_VERTICES}."
        )


def _has_supported_geometry(feature: dict) -> bool:
    geometry = (feature or {}).get("geometry") or {}
    return geometry.get("type") in _SUPPORTED_GEOMETRY_TYPES


def _make_entry(feature: dict, default_name: str = "Imported_Polygon") -> dict:
    name = ((feature.get("properties") or {}).get("name")) or default_name
    return {"name": str(name), "geojson": feature}


def polygon_parts_lonlat(feature: dict) -> list[list[list[tuple[float, float]]]]:
    """Extract every part's full ring-group from a Feature's geometry as (lon,
    lat) tuples — one ring-group for Polygon (its whole coordinates array),
    one ring-group per part for MultiPolygon. A ring-group's index 0 is the
    part's outer boundary; index 1+ are its interior rings (holes), if any.
    Used by the import route for full multi-part validation, area, and
    winding-order correction (polygon_geometry.validate_multipart_polygon() /
    area_km2_multipart() / fix_winding_order_multipart()).
    """
    geometry = feature.get("geometry", {})
    geom_type = geometry.get("type")
    coordinates = geometry.get("coordinates", [])

    if geom_type == "Polygon":
        ring_groups = [coordinates] if coordinates else []
    elif geom_type == "MultiPolygon":
        ring_groups = [part for part in coordinates if part]
    else:
        ring_groups = []

    return [
        [[(float(c[0]), float(c[1])) for c in ring] for ring in group]
        for group in ring_groups
    ]
