"""
polygon_geometry.py

Validation and geometry helpers for Polygon-Based Coverage Prediction.

Pure functions, no Flask/project dependencies (mirrors csv_writers.py's
"pure I/O, importable outside the web app" convention) so this module is
usable from tests, the CLI, and the web app alike.

Coordinates are (lon, lat) tuples throughout, matching GeoJSON convention.
"""

from __future__ import annotations

import logging
import math
import re

import numpy as np
from shapely import contains_xy, make_valid, prepare
from shapely.geometry import LinearRing, MultiPolygon, Polygon
from shapely.geometry import shape as geojson_to_shape
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

LOGGER = logging.getLogger(__name__)

MIN_VERTICES = 3

# Polygon names end up in the UI, in exported GeoJSON properties, and as a
# column in coverage_grid.csv — kept short and free of control characters so
# they render/print predictably everywhere they're used.
MAX_POLYGON_NAME_LENGTH = 120
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Minimum polygon area, in km^2, below which a polygon is rejected as "too small".
MIN_POLYGON_AREA_KM2: float | None = 1.0

# Non-simulation-affecting soft cap purely to keep the polygon list UI and per-run
# outputs manageable. Not a hard simulation limit (that's MAX_GRID_POINTS, enforced
# via coarsen_polygons_to_budget below). Unconfirmed exact number; low risk either way.
MAX_POLYGON_LIST_SIZE = 50

_POLE_LAT_THRESHOLD = 89.9

# (area_km2 upper bound exclusive, suggested step_km) — spec's Recommended Grid
# Granularity table.
_GRANULARITY_TABLE: list[tuple[float, float]] = [
    (10.0, 0.25),
    (100.0, 0.5),
    (500.0, 1.0),
    (5000.0, 2.0),
    (20000.0, 5.0),
    (float("inf"), 10.0),
]

MIN_GRANULARITY_KM = 0.25
MAX_GRANULARITY_KM = 25.0


def validate_polygon_geometry(
    coords: list[tuple[float, float]], *, is_import: bool = False, check_area: bool = True
) -> list[str]:
    """Validate a polygon ring against the Polygon-Based Coverage Prediction spec rules.

    Args:
        coords: Ring vertices as (lon, lat) tuples. The ring does not need to be
            pre-closed (first == last) — that is itself checked here.
        is_import: Selects import-flow error message wording vs. draw-flow wording
            per the functional spec (the two flows have distinct copy for the same
            underlying rule).
        check_area: Whether to reject this ring for being individually smaller
            than MIN_POLYGON_AREA_KM2. Callers validating a single standalone
            ring (e.g. /polygon/validate, the pre-clip draw check) want this on.
            validate_multipart_polygon() passes False and does its own single
            whole-shape area check instead — a hole or a secondary MultiPolygon
            part can legitimately be smaller than the minimum on its own
            without the combined shape being "too small" (CR-02/CODE-04).

    Returns:
        List of human-readable error messages. Empty list means the polygon is valid.
        Mirrors the shape of validate_geo_satellite_definitions() in satellite_planner.py.
    """
    errors: list[str] = []

    if len(coords) < MIN_VERTICES:
        errors.append("A polygon must contain at least three vertices before it can be saved.")
        return errors

    if coords[0] != coords[-1]:
        errors.append(
            "The imported polygon is not closed. Please ensure the first and last "
            "vertices are connected before importing the file."
            if is_import
            else "The polygon is not closed. Double-click the last vertex or click "
            "the starting vertex to complete the polygon."
        )
        return errors

    for lon, lat in coords:
        if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
            errors.append(
                "Invalid coordinate format detected. Please verify the latitude/longitude "
                "order and import the file again."
                if is_import
                else "One or more vertices contain invalid geographic coordinates."
            )
            return errors

    for (lon1, _lat1), (lon2, _lat2) in zip(coords, coords[1:]):
        if abs(lon1 - lon2) > 180:
            errors.append(
                "The imported polygon crosses the International Date Line and is "
                "currently not supported."
                if is_import
                else "Polygons crossing the International Date Line are currently not supported."
            )
            return errors

    try:
        ring = LinearRing(coords)
    except Exception:
        errors.append("Invalid polygon geometry detected. Please redraw the polygon.")
        return errors

    # Check self-intersection on the ring itself, before constructing a Polygon —
    # Shapely's Polygon.is_valid treats a self-intersecting ring as "invalid" too,
    # which would collapse this into the generic "Invalid polygon geometry" message
    # below. The spec wants self-intersection reported as its own distinct error.
    if not ring.is_simple:
        errors.append(
            "The imported polygon contains self-intersecting edges. Please correct "
            "the polygon geometry and import the file again."
            if is_import
            else "The polygon contains self-intersecting edges. Please modify the "
            "vertices and try again."
        )
        return errors

    try:
        poly = Polygon(coords)
    except Exception:
        errors.append("Invalid polygon geometry detected. Please redraw the polygon.")
        return errors

    if not poly.is_valid or poly.area == 0:
        errors.append("Invalid polygon geometry detected. Please redraw the polygon.")
        return errors

    min_lat = min(c[1] for c in coords)
    max_lat = max(c[1] for c in coords)
    if max_lat >= _POLE_LAT_THRESHOLD or min_lat <= -_POLE_LAT_THRESHOLD:
        errors.append(
            "The imported polygon crosses the polar region and is currently not supported."
            if is_import
            else "Polygons crossing the polar regions are currently not supported."
        )
        return errors

    if check_area and MIN_POLYGON_AREA_KM2 is not None:
        if area_km2(coords) < MIN_POLYGON_AREA_KM2:
            errors.append("The selected polygon is too small for coverage analysis. Please draw a larger polygon.")
            return errors

    return errors


def repair_self_intersecting_ring(
    coords: list[tuple[float, float]],
) -> tuple[list[tuple[float, float]], bool, float]:
    """Attempt to repair a self-intersecting ring via shapely's make_valid().

    Real-world boundary data (shapefile-to-GeoJSON conversions in particular)
    occasionally has a single near-zero-area "spike" self-intersection — the
    boundary line briefly touches/crosses itself at one point due to
    coordinate-precision snapping during digitization — rather than a
    genuinely malformed shape. make_valid() resolves this into either a
    single Polygon or a small cluster of pieces (a MultiPolygon/
    GeometryCollection where every extra piece besides the real boundary is
    a negligible sliver or a degenerate LineString). This keeps only the
    largest-area Polygon component and discards the rest.

    CODE-05: a genuinely multi-lobed self-intersecting ring (corrupt data, a
    figure-8) loses a real second lobe this same way, not just a negligible
    sliver — and neither caller used to say anything about what, if
    anything, was thrown away. Returns the discarded pieces' combined area
    (km^2, same equirectangular-tangent-plane projection as area_km2()) so
    callers can quantify it in their own warning instead of a generic
    "repaired automatically" with no indication of how much was discarded.

    Returns (repaired_or_original_coords, was_repaired, discarded_area_km2).
    was_repaired is False whenever the ring was already simple, or repair
    didn't produce any usable polygon (so a genuinely malformed ring still
    falls through to the normal self-intersection validation error rather
    than being silently passed through as an empty/degenerate shape) —
    discarded_area_km2 is always 0.0 in that case.
    """
    if len(coords) < MIN_VERTICES + 1:
        return coords, False, 0.0
    try:
        ring = LinearRing(coords)
    except Exception:
        return coords, False, 0.0
    if ring.is_simple:
        return coords, False, 0.0

    try:
        repaired = make_valid(Polygon(coords))
    except Exception:
        return coords, False, 0.0

    if repaired.geom_type == "Polygon":
        candidates = [repaired]
    elif repaired.geom_type in ("MultiPolygon", "GeometryCollection"):
        candidates = [g for g in repaired.geoms if g.geom_type == "Polygon"]
    else:
        candidates = []

    if not candidates:
        return coords, False, 0.0

    best = max(candidates, key=lambda p: p.area)
    if best.area <= 0:
        return coords, False, 0.0

    discarded = [c for c in candidates if c is not best]
    discarded_area_km2 = 0.0
    if discarded:
        center_lat = sum(c[1] for c in coords) / len(coords)
        lat_km_per_deg = 110.574
        lon_km_per_deg = 111.320 * math.cos(math.radians(center_lat))
        discarded_area_km2 = sum(
            abs(Polygon([(x * lon_km_per_deg, y * lat_km_per_deg) for x, y in c.exterior.coords]).area)
            for c in discarded
        )

    repaired_coords = [(round(x, 10), round(y, 10)) for x, y in best.exterior.coords]
    return repaired_coords, True, discarded_area_km2


def repair_self_intersections_multipart(
    parts: list[list[list[tuple[float, float]]]],
) -> tuple[list[list[list[tuple[float, float]]]], bool, float]:
    """repair_self_intersecting_ring(), applied independently to every ring of
    every part (outer boundary and holes alike).

    Returns (repaired_parts, was_any_ring_repaired, total_discarded_area_km2).
    """
    repaired_parts = []
    any_repaired = False
    total_discarded_area_km2 = 0.0
    for part in parts:
        repaired_rings = []
        for ring in part:
            repaired, was_repaired, discarded_area_km2 = repair_self_intersecting_ring(ring)
            repaired_rings.append(repaired)
            any_repaired = any_repaired or was_repaired
            total_discarded_area_km2 += discarded_area_km2
        repaired_parts.append(repaired_rings)
    return repaired_parts, any_repaired, total_discarded_area_km2


def validate_multipart_polygon(
    parts: list[list[list[tuple[float, float]]]], *, is_import: bool = True, check_area: bool = True
) -> list[str]:
    """Validate every ring of every part of a multi-part polygon (any
    MultiPolygon — a standalone geometry, or a single FeatureCollection
    feature's own MultiPolygon, per polygon_import.parse_geojson_upload()).

    Each part is a ring-group: part[0] is its outer boundary, part[1:] are its
    interior rings (holes), if any. Applies validate_polygon_geometry() to
    every ring — outer and holes alike, since none of that function's non-area
    checks are winding-direction-specific — and returns on the first ring that
    fails, so a bad second/third district/island (or a malformed hole) still
    blocks the whole polygon rather than silently passing.

    Area is deliberately NOT checked per-ring here (CR-02/CODE-04): a hole, or
    one island of a MultiPolygon, can legitimately be smaller than
    MIN_POLYGON_AREA_KM2 without the combined shape being "too small" — e.g. a
    large region with one small lake cut out, or an archipelago with one tiny
    islet. Instead this checks (a) each part's — and, for a MultiPolygon, the
    whole assembly's — topological validity (a hole positioned outside its own
    shell, overlapping holes, or overlapping MultiPolygon parts all fail this,
    where per-ring checks alone would miss them), and (b), if check_area,
    the combined net area (area_km2_multipart, holes already subtracted)
    once, for the whole shape.

    check_area=False (Veeresh, 2026-08-26): the polygon-import route now
    merges every feature of an uploaded file into one final entry (see its
    docstring) and validates each feature individually first, before
    merging, with check_area=False — an individual feature (e.g. one tiny
    islet in a real-world multi-feature country boundary file) can be well
    under MIN_POLYGON_AREA_KM2 on its own without the merged whole being
    anywhere near "too small". The route runs its own area check once,
    directly, against the fully merged shape instead.
    """
    if not parts:
        return ["No valid polygon geometry found in the selected file."]
    for part in parts:
        for ring in part:
            errors = validate_polygon_geometry(ring, is_import=is_import, check_area=False)
            if errors:
                return errors

    bad_topology = ["Invalid polygon geometry detected. Please redraw the polygon."]
    part_polys = []
    for part in parts:
        if not part:
            continue
        try:
            poly = Polygon(part[0], part[1:]) if len(part) > 1 else Polygon(part[0])
        except Exception:
            return bad_topology
        if not poly.is_valid or poly.area == 0:
            return bad_topology
        part_polys.append(poly)
    if not part_polys:
        return ["No valid polygon geometry found in the selected file."]
    if len(part_polys) > 1:
        try:
            whole = MultiPolygon(part_polys)
        except Exception:
            return bad_topology
        if not whole.is_valid:
            return bad_topology

    if check_area and MIN_POLYGON_AREA_KM2 is not None and area_km2_multipart(parts) < MIN_POLYGON_AREA_KM2:
        return ["The selected polygon is too small for coverage analysis. Please draw a larger polygon."]
    return []


def area_km2_with_holes(rings: list[list[tuple[float, float]]]) -> float:
    """Area of a single polygon part (outer ring minus any interior-ring holes)
    in km^2. rings[0] is the outer boundary, rings[1:] are holes.

    Projects every ring onto the same local equirectangular tangent plane
    (centered on the outer ring's centroid latitude, matching area_km2()) so
    outer and hole areas are directly comparable before shapely subtracts them.
    """
    if not rings or len(rings[0]) < 3:
        return 0.0
    outer, holes = rings[0], rings[1:]
    center_lat = sum(c[1] for c in outer) / len(outer)
    lat_km_per_deg = 110.574
    lon_km_per_deg = 111.320 * math.cos(math.radians(center_lat))

    def project(ring):
        return [(lon * lon_km_per_deg, lat * lat_km_per_deg) for lon, lat in ring]

    hole_shells = [project(h) for h in holes if len(h) >= 3]
    try:
        poly = Polygon(project(outer), hole_shells)
    except Exception:
        poly = Polygon(project(outer))
    return abs(poly.area)


def area_km2_multipart(parts: list[list[list[tuple[float, float]]]]) -> float:
    """Sum of area_km2_with_holes() across every part of a multi-part polygon."""
    return sum(area_km2_with_holes(part) for part in parts)


def fix_winding_order_multipart(
    parts: list[list[list[tuple[float, float]]]],
) -> tuple[list[list[list[tuple[float, float]]]], bool]:
    """fix_winding_order() applied independently to every ring of every part —
    the outer ring (index 0) is corrected to counter-clockwise, and every
    interior ring / hole (index >= 1) is corrected to clockwise, per the
    GeoJSON right-hand rule (RFC 7946 §3.1.6: exterior CCW, interior CW).

    Returns (corrected_parts, was_any_ring_corrected).
    """
    corrected_parts = []
    any_corrected = False
    for part in parts:
        corrected_rings = []
        for i, ring in enumerate(part):
            # A malformed ring (too few vertices, etc.) is left as-is here —
            # shapely's orient()/LinearRing() require >=4 coords and would
            # raise before validate_multipart_polygon() gets a chance to
            # report it as a normal validation error instead of a 500.
            if len(ring) < MIN_VERTICES + 1:
                corrected_rings.append(ring)
                continue
            corrected, was_corrected = fix_winding_order(ring, ccw=(i == 0))
            corrected_rings.append(corrected)
            any_corrected = any_corrected or was_corrected
        corrected_parts.append(corrected_rings)
    return corrected_parts, any_corrected


def area_km2(coords: list[tuple[float, float]]) -> float:
    """Approximate planar area of a (lon, lat) ring in km^2.

    Projects to a local equirectangular tangent plane centered on the ring's
    centroid latitude. Accurate enough for the small-to-regional AOIs this
    feature targets (spec's largest bucket is >20,000 km^2, e.g. a large
    state/country-sized region) — not intended for continent-scale geodesy.
    """
    if len(coords) < 3:
        return 0.0
    center_lat = sum(c[1] for c in coords) / len(coords)
    lat_km_per_deg = 110.574
    lon_km_per_deg = 111.320 * math.cos(math.radians(center_lat))
    projected = [(lon * lon_km_per_deg, lat * lat_km_per_deg) for lon, lat in coords]
    return abs(Polygon(projected).area)


def fix_winding_order(
    coords: list[tuple[float, float]], *, ccw: bool = True
) -> tuple[list[tuple[float, float]], bool]:
    """Correct ring winding order per the GeoJSON right-hand rule: counter-clockwise
    for an exterior/outer ring (ccw=True, the default — every call site before
    interior-ring support existed only ever handled outer rings), clockwise for
    an interior ring / hole (ccw=False).

    Returns:
        (corrected_coords, was_corrected) — used by the import flow to decide whether
        to surface the "winding order corrected automatically" warning.
    """
    poly = orient(Polygon(coords), sign=1.0 if ccw else -1.0)
    corrected = [(round(x, 10), round(y, 10)) for x, y in poly.exterior.coords]
    original = [(round(x, 10), round(y, 10)) for x, y in coords]
    return corrected, corrected != original


def suggest_grid_granularity_km(polygon_area_km2: float) -> float:
    """Recommended Grid Granularity table from the functional spec."""
    for upper_bound, step_km in _GRANULARITY_TABLE:
        if polygon_area_km2 < upper_bound:
            return step_km
    return _GRANULARITY_TABLE[-1][1]  # unreachable (last bucket is inf), defensive only


def estimate_point_count(
    bbox: tuple[float, float, float, float],
    step_km: float,
    center_lat: float,
    area_ratio: float = 1.0,
) -> int:
    """Estimate sampling-point count for a bbox at a given grid step.

    Mirrors the lat_steps/lon_steps math used by build_na_grid() at
    satellite_planner.py:2009-2010, generalized to accept an explicit bbox
    rather than reading it off enclosing-function locals.

    area_ratio (default 1.0, i.e. "assume the shape fills its bbox") scales
    the raw bbox-grid estimate down to approximate how many of those points
    would actually land inside the real polygon shape after
    filter_points_to_shape() — see component_area_ratio(). Left at 1.0 for
    callers that intentionally want the raw bbox count (e.g.
    coarsen_polygons_to_budget(), which bounds the actual compute cost of the
    bbox grid the radio engine samples, not the post-filter point count).
    """
    if step_km <= 0:
        return 0
    lat_km_to_deg = 1.0 / 110.574
    lon_km_to_deg = 1.0 / (111.320 * math.cos(math.radians(center_lat)) + 1e-6)
    min_lon, min_lat, max_lon, max_lat = bbox
    lat_steps = int((max_lat - min_lat) / (step_km * lat_km_to_deg)) + 1
    lon_steps = int((max_lon - min_lon) / (step_km * lon_km_to_deg)) + 1
    return int(lat_steps * lon_steps * area_ratio)


def component_area_ratio(
    bbox: tuple[float, float, float, float],
    parts: list[list[list[tuple[float, float]]]],
) -> float:
    """Fraction of `bbox`'s area actually covered by `parts`' real shape.

    N1 fix: an imported polygon's single "whole shape" component (see
    _build_polygon_regions()) can have a bbox that's mostly empty space —
    e.g. a country's scattered islands inside one wide ocean-spanning bbox.
    Feeding that raw bbox into estimate_point_count()/refine_for_min_points()
    unscaled always looks like "plenty of points," so the ">=3 sample
    points" safety net never fires even though filter_points_to_shape()
    later drops every point outside the actual land, silently leaving the
    region with 0-2 real points. Multiplying the raw estimate by this ratio
    makes both functions reflect the real, post-filter point count instead.

    Both areas are computed in the same raw lon/lat degree units, so the
    ratio is unitless and needs no km conversion.
    """
    shape = _multipart_shape(parts)
    if shape is None or shape.is_empty:
        return 0.0
    min_lon, min_lat, max_lon, max_lat = bbox
    bbox_area = (max_lon - min_lon) * (max_lat - min_lat)
    if bbox_area <= 0:
        return 0.0
    return min(1.0, shape.area / bbox_area)


def refine_for_min_points(
    bbox: tuple[float, float, float, float],
    step_km: float,
    center_lat: float,
    min_points: int = 3,
    area_ratio: float = 1.0,
    max_raw_points: int | None = None,
) -> float:
    """Shrink step_km until the bbox yields at least min_points sampling points.

    Spec: "If the selected grid is too coarse for a very small polygon, Astra
    automatically refines the grid to ensure at least three sampling points
    within the polygon."

    area_ratio: see estimate_point_count() — pass the real component's
    component_area_ratio() so this refines against the actual land-filtered
    point count (N1), not the raw bbox count.

    max_raw_points: safety cap on the RAW (unscaled) bbox grid this can grow
    to while chasing that target. Without it, an area_ratio close to 0 (a
    tiny island in a bbox spanning a whole scattered-island country) can
    drive the raw grid the RF engine actually computes into the millions
    before the ratio-scaled estimate ever reaches min_points — the fix for
    N1's silent under-sampling must not trade it for a compute-cost/hang
    regression. When the cap is hit before min_points is reached, the
    returned step is best-effort, not a guarantee — callers should recheck
    with estimate_point_count(..., area_ratio) and warn if still short.
    """
    step = step_km
    while step > 0.001:
        if estimate_point_count(bbox, step, center_lat, area_ratio) >= min_points:
            break
        if max_raw_points is not None and estimate_point_count(bbox, step, center_lat) >= max_raw_points:
            break
        step /= 2
    return max(step, 0.001)


def coarsen_polygons_to_budget(
    polygons: list[dict],
    max_total_points: int,
    progress_callback=None,
) -> list[dict]:
    """Scale every polygon's step_km up proportionally if the combined estimated
    point count exceeds max_total_points. Coarsens, never rejects — generalizes
    the single-region "shrink and warn" behavior at satellite_planner.py:2012-2024
    (MAX_GRID_POINTS handling) to N polygons, per veeresh's clarification that the
    fixed polygon-count limit is replaced by this budget check.

    Scaled step_km is clamped at MAX_GRANULARITY_KM (V2-04, 2026-08-10) — the
    same ceiling already enforced when a user manually sets granularity_km
    (PUT /polygon/<id>). Without this, a large-enough scale factor could push
    the auto-coarsened step arbitrarily far past that ceiling with nothing
    stopping it, silently producing a grid coarser than the app considers
    usable anywhere else. If clamping means the budget still isn't fully met,
    that's accepted (more points, not a useless single-cell grid) and
    reported honestly in the progress message rather than implied as met.

    Args:
        polygons: list of dicts, each with keys "bbox", "step_km", "center_lat".
            Other keys are passed through unchanged.
        max_total_points: budget to stay within (config_ui.MAX_GRID_POINTS).
        progress_callback: optional callable(str), e.g. us.progress.add_message.

    Returns:
        New list of polygon dicts with "step_km" scaled up as needed (clamped
        at MAX_GRANULARITY_KM). Input list is not mutated.
    """
    if not polygons:
        return polygons

    counts = [estimate_point_count(p["bbox"], p["step_km"], p["center_lat"]) for p in polygons]
    total = sum(counts)
    if total <= max_total_points or total == 0:
        return polygons

    scale = math.sqrt(total / max_total_points)
    # Checked explicitly (not inferred from new_total > max_total_points below)
    # — the sqrt-scale is itself only an estimate, so the resulting point
    # count can land slightly over budget from ordinary grid-dimension
    # rounding even when no polygon actually needed clamping at all. Only a
    # real min()-triggered clamp should produce the "hit the ceiling" message.
    was_clamped = any(p["step_km"] * scale > MAX_GRANULARITY_KM for p in polygons)
    out = [{**p, "step_km": min(p["step_km"] * scale, MAX_GRANULARITY_KM)} for p in polygons]

    if progress_callback:
        new_total = sum(estimate_point_count(p["bbox"], p["step_km"], p["center_lat"]) for p in out)
        if was_clamped and new_total > max_total_points:
            progress_callback(
                f"Combined grid points ({total:,}) exceeds limit of {max_total_points:,}. "
                f"Polygon step sizes scaled up to the {MAX_GRANULARITY_KM:.0f} km maximum "
                f"({new_total:,} points total — still above the {max_total_points:,} target; "
                f"reduce the number or size of polygons to fit within it)."
            )
        elif was_clamped:
            progress_callback(
                f"Combined grid points ({total:,}) exceeds limit of {max_total_points:,}. "
                f"Polygon step sizes scaled up to the {MAX_GRANULARITY_KM:.0f} km maximum "
                f"({new_total:,} points total)."
            )
        else:
            progress_callback(
                f"Combined grid points ({total:,}) exceeds limit of {max_total_points:,}. "
                f"All polygon step sizes scaled by {scale:.2f}x ({new_total:,} points total)."
            )
    return out


def aggregate_polygon_stats(per_polygon: list[dict]) -> dict:
    """Combine per-polygon coverage sample stats into one area-weighted
    aggregate (H4): a straight average over every polygon's samples
    concatenated together over-represents whichever polygon happens to be
    gridded finer (more sample points per km^2 at a smaller granularity_km),
    regardless of its actual share of the analyzed area. Weighting each
    polygon's own local coverage_percent/mean_rx_dbm by its area_km2 before
    combining removes that bias.

    Args:
        per_polygon: one dict per polygon, each with:
            "area_km2": float — the polygon's own area.
            "total_points": int — sample points inside this polygon's true
                shape (i.e. already run through filter_points_to_shape()).
            "valid_rx": list[float] — rx_dbm of this polygon's covered
                (visible-satellite) points, a subset of total_points.

    Returns:
        {
            "total_points": int,               # sum across all polygons — unweighted, "how many CSV rows"
            "polygon_count": int,
            "coverage_percent": float | None,  # area-weighted mean of each polygon's own coverage %
            "mean_rx_dbm": float | None,       # area-weighted mean of each polygon's own mean rx
            "per_polygon": [{"area_km2", "total_points", "coverage_percent", "mean_rx_dbm"}, ...],
        }
        mean_rx_dbm is None when no polygon has any valid (visible-satellite)
        points; coverage_percent falls back to 0.0 (not None) when no polygon
        has any points at all — matches the prior un-weighted behavior's
        contract exactly, since the frontend readout (coverage-viewer.js)
        only guards coverage_percent against `undefined`, not `null`.
    """
    per_polygon_out = []
    coverage_weighted_sum = 0.0
    coverage_weight_total = 0.0
    rx_weighted_sum = 0.0
    rx_weight_total = 0.0

    for p in per_polygon:
        area = p["area_km2"]
        total = p["total_points"]
        valid_rx = p["valid_rx"]

        local_coverage_pct = (100.0 * len(valid_rx) / total) if total else None
        local_mean_rx = (sum(valid_rx) / len(valid_rx)) if valid_rx else None

        if local_coverage_pct is not None:
            coverage_weighted_sum += area * local_coverage_pct
            coverage_weight_total += area
        if local_mean_rx is not None:
            rx_weighted_sum += area * local_mean_rx
            rx_weight_total += area

        per_polygon_out.append(
            {
                "area_km2": area,
                "total_points": total,
                "coverage_percent": local_coverage_pct,
                "mean_rx_dbm": local_mean_rx,
            }
        )

    return {
        "total_points": sum(p["total_points"] for p in per_polygon),
        "polygon_count": len(per_polygon),
        "coverage_percent": (coverage_weighted_sum / coverage_weight_total) if coverage_weight_total else 0.0,
        "mean_rx_dbm": (rx_weighted_sum / rx_weight_total) if rx_weight_total else None,
        "per_polygon": per_polygon_out,
    }


def _multipart_shape(parts: list[list[list[tuple[float, float]]]]) -> Polygon | MultiPolygon | None:
    """Build a shapely Polygon/MultiPolygon from a list of ring-group parts (as
    returned by polygon_import.polygon_parts_lonlat) — part[0] is each part's
    outer ring, part[1:] are its interior rings (holes), which shapely
    subtracts automatically. Skips any part too degenerate to form a valid
    shape. Returns None if no valid part remains.
    """
    polys = []
    for part in parts:
        if not part:
            continue
        try:
            poly = Polygon(part[0], part[1:]) if len(part) > 1 else Polygon(part[0])
        except Exception:
            continue
        if poly.is_valid and poly.area > 0:
            polys.append(poly)
    if not polys:
        return None
    if len(polys) == 1:
        return polys[0]
    return MultiPolygon(polys)


def _overlapping_keys(
    new_shape,
    existing: list[tuple[object, list[list[list[tuple[float, float]]]]]],
) -> list:
    """Shared walk used by find_overlapping_polygon()/
    find_all_overlapping_polygon_ids(): every key from `existing` (a name or
    an id, whichever the caller passed) whose shape shares area > 0 with
    new_shape, in `existing`'s own order.

    "Overlap" means shared area > 0 — partial overlap, one polygon fully
    containing another, or duplicate shapes all count. Merely touching along
    an edge or at a vertex (zero-area intersection) does not. Interior rings
    (holes) are excluded area on both sides, same as everywhere else in this
    module, via _multipart_shape().
    """
    matches = []
    for key, parts in existing:
        other_shape = _multipart_shape(parts)
        if other_shape is None or other_shape.is_empty:
            continue
        if not new_shape.intersects(other_shape):
            continue
        try:
            if new_shape.intersection(other_shape).area > 0:
                matches.append(key)
        except Exception:
            continue
    return matches


def find_overlapping_polygon(
    new_parts: list[list[list[tuple[float, float]]]],
    existing: list[tuple[str, list[list[list[tuple[float, float]]]]]],
) -> str | None:
    """Check whether a candidate polygon (its list of ring-group parts) shares
    any area with an already-saved polygon. Only cross-polygon overlap is
    checked — a multi-part polygon's own parts overlapping each other (e.g. a
    self-overlapping imported MultiPolygon) is out of scope here.

    Args:
        new_parts: the candidate polygon's ring-group parts (part[0] = outer
            ring, part[1:] = holes).
        existing: list of (name, ring_group_parts) for every other saved
            polygon to check against.

    Returns:
        The name of the first overlapping polygon found, or None if the
        candidate doesn't overlap anything.
    """
    new_shape = _multipart_shape(new_parts)
    if new_shape is None or new_shape.is_empty:
        return None
    matches = _overlapping_keys(new_shape, existing)
    return matches[0] if matches else None


def find_all_overlapping_polygon_ids(
    new_parts: list[list[list[tuple[float, float]]]],
    existing: list[tuple[str, list[list[list[tuple[float, float]]]]]],
) -> list[str]:
    """Like find_overlapping_polygon(), but returns the id of EVERY existing
    polygon the candidate shares area with, not just the first — used for H8
    reclaim-on-delete: recording every polygon a clip actually took area
    from, so deleting any one of them later can warn, not just whichever was
    named in the original overlap error/warning message.

    Args:
        new_parts: the candidate polygon's ring-group parts.
        existing: list of (id, ring_group_parts) for every other saved
            polygon to check against — ids, not names, since names can be
            renamed later and this list is meant to be looked up by id.

    Returns:
        List of ids (existing's own order) whose shape overlaps new_parts.
        Empty list if none do.
    """
    new_shape = _multipart_shape(new_parts)
    if new_shape is None or new_shape.is_empty:
        return []
    return _overlapping_keys(new_shape, existing)


def clip_against_existing(
    new_parts: list[list[list[tuple[float, float]]]],
    existing_parts: list[list[list[list[tuple[float, float]]]]],
) -> list[list[list[tuple[float, float]]]] | None:
    """Trim a candidate polygon's ring-group parts to exclude any area already
    covered by other saved polygons — the "first-saved wins" precedence rule
    for warn-and-allow overlap (C1/H4): whichever polygon exists first keeps
    its full shape, and a new or edited polygon only keeps its non-overlapping
    remainder.

    Args:
        new_parts: the candidate polygon's own ring-group parts.
        existing_parts: ring-group parts for every other saved polygon (not
            flattened — same per-polygon grouping find_overlapping_polygon()'s
            `existing` argument uses, minus the names).

    Returns:
        The clipped parts, winding-order corrected and ready to re-validate,
        or None if the candidate is entirely contained within the existing
        polygons (nothing non-overlapping left to save). A clip that splits
        the candidate into disjoint pieces (e.g. an existing polygon carves
        it in two) is returned as a multi-part result, same shape as a
        genuine imported MultiPolygon.
    """
    new_shape = _multipart_shape(new_parts)
    if new_shape is None or new_shape.is_empty:
        return None

    other_shapes = [s for s in (_multipart_shape(p) for p in existing_parts) if s is not None and not s.is_empty]
    if not other_shapes:
        return new_parts

    # CR-08: unlike _overlapping_keys() above, this was previously unguarded —
    # a pathological-but-validation-passing geometry (e.g. an edge case in a
    # repaired self-intersection, see repair_self_intersecting_ring) can make
    # shapely's own difference()/unary_union() raise (e.g. a GEOS topology
    # exception), which would otherwise propagate as an uncaught 500 instead
    # of the clean "unable to resolve overlap" error every other failure mode
    # in this function already returns.
    try:
        clipped = new_shape.difference(unary_union(other_shapes))
    except Exception:
        return None
    # A near-coincident-edge cut can leave shapely's difference() result
    # borderline-invalid (e.g. a bowtie self-touch at a single point) even
    # though both inputs were valid — make_valid() repairs this the same way
    # repair_self_intersecting_ring() repairs a self-intersecting drawn/
    # imported ring, so a clip doesn't get hard-rejected by the re-validation
    # step below over a micro-artifact of the cut itself, not the underlying
    # shape. Only invoked when actually needed, matching that function's
    # "repair only if broken" precedent.
    if not clipped.is_valid:
        clipped = make_valid(clipped)
    if clipped.is_empty:
        return None

    if clipped.geom_type == "Polygon":
        polys = [clipped]
    elif clipped.geom_type in ("MultiPolygon", "GeometryCollection"):
        polys = [g for g in clipped.geoms if g.geom_type == "Polygon" and g.area > 0]
    else:
        polys = []
    if not polys:
        return None

    clipped_parts = []
    for poly in polys:
        exterior = [(round(x, 10), round(y, 10)) for x, y in poly.exterior.coords]
        holes = [[(round(x, 10), round(y, 10)) for x, y in interior.coords] for interior in poly.interiors]
        clipped_parts.append([exterior, *holes])

    clipped_parts, _ = fix_winding_order_multipart(clipped_parts)
    return clipped_parts


def geometry_from_parts(parts: list[list[list[tuple[float, float]]]]) -> dict:
    """Build a fresh GeoJSON geometry dict (Polygon or MultiPolygon, chosen by
    whether `parts` has one ring-group or several) — used after clipping,
    which can turn a simple polygon into a MultiPolygon (an existing polygon
    carving it into disjoint pieces) or add a hole (an existing polygon fully
    enclosed by the new one). Shared by the web app's import/edit routes and
    the CLI's polygon-file loader."""
    if len(parts) == 1:
        return {"type": "Polygon", "coordinates": [[list(c) for c in ring] for ring in parts[0]]}
    return {
        "type": "MultiPolygon",
        "coordinates": [[[list(c) for c in ring] for ring in part] for part in parts],
    }


def rewrite_geometry_coordinates(feature: dict, parts: list[list[list[tuple[float, float]]]]) -> dict:
    """Write ring-group parts (post repair/winding-correction) back into a
    Feature's geometry.coordinates, preserving every ring (outer + holes) per
    part and the feature's existing Polygon/MultiPolygon type — used by both
    the self-intersection-repair and winding-order-correction steps of
    polygon import (web app and CLI alike), which both need to round-trip
    parts -> geometry the same way."""
    feature = dict(feature)
    feature["geometry"] = dict(feature["geometry"])
    if feature["geometry"]["type"] == "Polygon":
        feature["geometry"]["coordinates"] = [[list(c) for c in ring] for ring in parts[0]]
    else:  # MultiPolygon
        feature["geometry"]["coordinates"] = [
            [[list(c) for c in ring] for ring in part] for part in parts
        ]
    return feature


def buffered_multipart_shape(parts: list[list[list[tuple[float, float]]]]):
    """Build the boundary-inclusive shapely shape filter_points_to_shape()
    tests points against, or None if `parts` doesn't form a usable shape.

    N12: factored out of filter_points_to_shape() so a caller that filters
    the SAME parts repeatedly (e.g. once per timestep of a temporal run,
    where the polygon's shape never changes across timesteps) can build this
    once and pass it back in via filter_points_to_shape()'s `shape` param,
    instead of paying for _multipart_shape() + buffer() again on every call
    — T redundant rebuilds for a T-timestep run.

    Boundary-inclusive (CODE-07): contains_xy() is strict-interior — a grid
    point that lands exactly on the AOI's edge or a vertex (routine with
    axis-aligned bbox sampling against a straight polygon edge, and the only
    scenario a small/refined component's guaranteed->=3-points floor actually
    has to work with) would otherwise be silently dropped, which can defeat
    that guarantee. A microscopic buffer makes the containment test inclusive
    of the boundary without materially changing the shape's area.
    """
    shape = _multipart_shape(parts)
    if shape is None or shape.is_empty:
        return None
    return shape.buffer(1e-9)


def filter_points_to_shape(
    points: list[dict],
    parts: list[list[list[tuple[float, float]]]],
    *,
    shape=None,
) -> list[dict]:
    """Keep only the grid points that fall inside a polygon's actual shape.

    build_coverage_grid()/build_na_grid() sample a rectangular bbox around the
    polygon — the radio engine has no concept of polygon shape, only bbox
    (see engine_client.py's radio_coverage()) — so every raw grid includes
    bbox-corner points outside the drawn boundary. This is the server-side,
    stats/CSV-affecting counterpart to applyBoundaryMask()'s purely visual
    client-side clipping in heatmap-generator.js. Required (not just cosmetic)
    once overlapping polygons can be clipped against each other (C1/H4):
    without this, a clipped polygon's grid still samples its old rectangular
    bbox, and the double-counting overlap-allow is meant to eliminate comes
    right back.

    shape: optional pre-built shape from buffered_multipart_shape(parts) —
    see its docstring (N12). When omitted, built fresh from `parts` here,
    same as before.

    N13: a point missing "lon"/"lat" does NOT pass through unfiltered
    (an earlier version of this docstring claimed it did) — a missing key
    becomes NaN via .get()/np.array(dtype=float), and contains_xy() treats
    NaN as outside every shape, so such a point is silently dropped, same
    as any other genuinely-outside point. Not currently reachable in
    practice (every real grid point already carries lat/lon from
    build_coverage_grid()/build_na_grid()), but documented accurately
    rather than left describing behavior this function doesn't have.

    Guarded (N13): a pathological-but-technically-valid geometry can make
    shapely's buffer()/contains_xy() raise a GEOS error. Unlike CR-08's
    guarded difference()/unary_union() elsewhere in this module, this path
    was unguarded — fails open (returns points unfiltered, same as the
    empty/degenerate-shape case) rather than turning into an unhandled 500
    for the whole request over a stats/CSV filtering step.
    """
    if not points:
        return points
    try:
        if shape is None:
            shape = buffered_multipart_shape(parts)
        if shape is None:
            return points
        lons = np.array([p.get("lon") for p in points], dtype=float)
        lats = np.array([p.get("lat") for p in points], dtype=float)
        inside = contains_xy(shape, lons, lats)
    except Exception:
        return points
    return [pt for pt, keep in zip(points, inside) if keep]


# Below this many inside points a preset's CSV is effectively empty, so the
# run warns and suggests a finer granularity (PR #101 review, P2-2).
PRESET_MIN_INSIDE_POINTS = 3


class PresetBoundaryFilterError(RuntimeError):
    """Raised when a preset CSV cannot be safely boundary-filtered."""


def _boundary_features(boundary: dict) -> list[dict]:
    """The features of a loaded preset boundary. load_country_boundary()
    always returns a FeatureCollection, but a single Feature or a bare
    geometry is accepted too rather than being silently skipped."""
    boundary_type = boundary.get("type")
    if boundary_type == "FeatureCollection":
        return [f for f in boundary.get("features") or [] if isinstance(f, dict)]
    if boundary_type == "Feature":
        return [boundary]
    if "coordinates" in boundary:
        return [{"type": "Feature", "properties": {}, "geometry": boundary}]
    return []


def preset_boundary_shape(boundary: dict | None):
    """Build the prepared, boundary-inclusive shape a country/state/city
    preset's CSV rows are filtered against, or None if no usable shape can be
    built from `boundary`.

    Unlike _multipart_shape(), which skips any part that is not valid, every
    feature goes through shapely's make_valid() first. The preset boundary
    files are raw source data that never pass through the polygon-import
    repair step, and several of them have self-intersecting parts that cover
    real land (38% of Mizoram, 24% of London); skipping those parts dropped
    the grid points inside them. _multipart_shape() itself is left alone
    because polygon mode relies on its behaviour.

    The union is buffered by 1e-9 so points on the border count as inside
    (same rule as buffered_multipart_shape(), CODE-07), then prepared and
    queried once so its lazy point-in-area index is built before the shape is
    shared between requests.
    """
    if not boundary or not isinstance(boundary, dict):
        return None
    geometries = []
    for feature_index, feature in enumerate(_boundary_features(boundary)):
        geometry = feature.get("geometry")
        if not geometry:
            LOGGER.warning("Skipping unusable boundary feature %d: missing geometry", feature_index)
            continue
        try:
            geometries.append(make_valid(geojson_to_shape(geometry)))
        except Exception as exc:
            LOGGER.warning("Skipping unusable boundary feature %d: %s", feature_index, exc)
            continue
    if not geometries:
        return None
    try:
        merged = unary_union(geometries)
        if merged.is_empty:
            return None
        shape = merged.buffer(1e-9)
        if shape.is_empty:
            return None
        prepare(shape)
        point = shape.representative_point()
        contains_xy(shape, point.x, point.y)
    except Exception:
        return None
    return shape


def points_inside_preset_shape(points: list[dict], shape) -> list[dict]:
    """The points of `points` that fall inside `shape` (from
    preset_boundary_shape()). Unlike filter_points_to_shape(), a GEOS error is
    raised to the caller instead of returning the points unfiltered, so the
    caller can tell the user that the filter was not applied."""
    if not points:
        return []
    lons = np.array([p.get("lon") for p in points], dtype=float)
    lats = np.array([p.get("lat") for p in points], dtype=float)
    inside = contains_xy(shape, lons, lats)
    return [pt for pt, keep in zip(points, inside) if keep]


def filter_preset_csv_timesteps(
    timesteps: list[dict],
    shape,
    *,
    label: str = "preset",
    step_km: float | None = None,
    warn=None,
    fail_open: bool = True,
) -> tuple[list[dict], int]:
    """Turn a preset run's timesteps into the timesteps its CSV is written
    from: each timestep is copied with "grid" cut down to the points inside
    `shape`. The input timesteps are not modified, because the viewer and
    replay.json need the full row-major grid.

    Shared by the web app and the CLI so both write the same rows.

    Returns (csv_timesteps, rows), rows being the number of grid rows the
    CSV gets. `warn` (a progress callback) is told when:
      * `shape` is None or the containment test fails: by default the
        timesteps come back unfiltered, so the CSV holds the full bounding
        box (P2-3). When `fail_open` is false, a
        `PresetBoundaryFilterError` is raised instead;
      * a timestep that had grid points keeps fewer than
        PRESET_MIN_INSIDE_POINTS of them (P2-2).
    """
    notify = warn or (lambda _msg: None)
    if shape is None:
        message = f"Boundary filter could not be applied for {label}; recording stopped."
        if not fail_open:
            raise PresetBoundaryFilterError(message)
        notify(f"Warning: boundary filter could not be applied for {label}; the CSV contains the full bounding box.")
        return timesteps, sum(len(ts.get("grid") or []) for ts in timesteps)
    csv_timesteps = []
    smallest = None
    try:
        for timestep in timesteps:
            grid = timestep.get("grid") or []
            kept = points_inside_preset_shape(grid, shape)
            if grid and (smallest is None or len(kept) < smallest[0]):
                smallest = (len(kept), len(grid))
            csv_timesteps.append({**timestep, "grid": kept})
    except Exception as exc:
        if not fail_open:
            raise PresetBoundaryFilterError(
                f"Boundary filter could not be applied for {label}; recording stopped."
            ) from exc
        notify(f"Warning: boundary filter could not be applied for {label}; the CSV contains the full bounding box.")
        return timesteps, sum(len(ts.get("grid") or []) for ts in timesteps)
    if smallest is not None and smallest[0] < PRESET_MIN_INSIDE_POINTS:
        spacing = f" at {step_km:g} km granularity" if step_km else ""
        notify(
            f"Warning: only {smallest[0]} of {smallest[1]} grid points fall inside the {label} boundary"
            f"{spacing}, so the CSV has {smallest[0]} row(s) per timestep. Use a finer granularity for this preset."
        )
    return csv_timesteps, sum(len(ts["grid"]) for ts in csv_timesteps)


_UUID_LIKE_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def is_safe_polygon_filename_component(value) -> bool:
    """True if `value` is safe to use as a bare filesystem path component (a
    polygon id, standing in for its geojson filename).

    CR-01/CODE-08: a polygon's id and geojson_file are round-tripped through a
    project's config.json, which is attacker-controlled input on the
    import-a-project(-config)-then-load-it path (/import_project accepts an
    uploaded config.json with no polygon-specific validation). Both fields
    used to flow unsanitized into a shutil.copy2 source and destination path —
    a combined arbitrary-file-read (source) and arbitrary-file-write
    (destination, suffix pinned to ".geojson") primitive. Every caller of this
    function rejects (skips, does not crash) any polygon entry whose id fails
    this check, and derives the on-disk filename as "{id}.geojson" from the
    validated id rather than trusting a separately-supplied geojson_file
    string for either the copy source or destination.

    GAP-V4-06: originally a character-class blocklist (reject path
    separators/control chars/"."/".."), which closed the directory-traversal
    primitive but left plenty of Windows-hostile filenames accepted:
    reserved characters (< > : " \\ | ? *), a trailing dot or space (silently
    stripped by Windows, so "id." collides with "id"), reserved device names
    (CON, NUL, COM1, ...— these resolve to a device on Windows regardless of
    extension, so "CON.geojson" never becomes a real file), and a bare ":"
    opening an NTFS alternate data stream. Every polygon id this app ever
    generates is a str(uuid.uuid4()) (see /polygon/save, /polygon/import) —
    so instead of trying to enumerate every platform-specific hazard,
    positively allowlist that exact shape. Anything else is rejected
    outright, including a well-formed identifier for some other purpose:
    this function's only job is gatekeeping untrusted input on the
    project-load/import path, not validating identifiers in general.
    """
    return isinstance(value, str) and bool(_UUID_LIKE_RE.match(value))


_FILENAME_UNSAFE_RE = re.compile(r"[^A-Za-z0-9 _()-]")
_RESERVED_WINDOWS_DEVICE_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{n}" for n in range(1, 10)),
    *(f"LPT{n}" for n in range(1, 10)),
}
MAX_POLYGON_FILENAME_STEM_LENGTH = 100


def validate_polygon_name(name: str) -> list[str]:
    """Validate a user-typed polygon name (Draw/Edit-on-Globe save, rename).
    Caller is expected to have already .strip()'d the raw input. Returns a
    list of error messages — empty means valid.

    A hard reject (rather than silent repair) is appropriate here since the
    user typed this name directly and can just fix it and resubmit — unlike
    sanitize_imported_polygon_name() below, where the name comes from a file
    the user didn't author by hand.

    veeresh (2026-09-30): also rejects anything sanitize_polygon_filename_
    stem() wouldn't pass through unchanged (characters outside its allowlist,
    or a bare reserved Windows device name like "CON") — the saved .geojson
    file is now named after this value, and rejecting here means the file
    always matches what the user actually typed, rather than silently
    mangling it into something else the user never sees. Import's own name
    (untrusted file metadata, not user-typed) keeps the opposite, sanitize-
    don't-reject treatment in sanitize_imported_polygon_name() below.
    """
    errors: list[str] = []
    if not name:
        errors.append("Polygon name is required.")
        return errors
    if len(name) > MAX_POLYGON_NAME_LENGTH:
        errors.append(f"Polygon name must be {MAX_POLYGON_NAME_LENGTH} characters or fewer.")
    if _CONTROL_CHAR_RE.search(name):
        errors.append("Polygon name contains unsupported control characters.")
    if _FILENAME_UNSAFE_RE.search(name):
        errors.append(
            "Polygon name can only contain letters, digits, spaces, underscores, "
            "hyphens, and parentheses — it's used as the saved file's name."
        )
    elif name.strip(" .").upper() in _RESERVED_WINDOWS_DEVICE_NAMES:
        errors.append(f"'{name}' is a reserved system name and can't be used as a polygon name.")
    return errors


def sanitize_imported_polygon_name(name: str, fallback: str = "Imported_Polygon") -> str:
    """Clean up a polygon name sourced from an uploaded file's own
    `properties.name` — untrusted, and not something the user typed into this
    app, so a whole-file reject over a cosmetic metadata issue would be overkill.
    Strips control characters, trims to the max length, and falls back to a
    generic name if nothing usable remains.
    """
    cleaned = _CONTROL_CHAR_RE.sub("", str(name or "")).strip()
    if not cleaned:
        cleaned = fallback
    return cleaned[:MAX_POLYGON_NAME_LENGTH]


def sanitize_polygon_filename_stem(name: str, fallback: str = "Polygon") -> str:
    """Derive a filesystem-safe filename stem from a polygon's display name,
    for naming its .geojson file in the Current/ working folder after the
    polygon itself instead of a UUID.

    Deliberately a TOTAL function — every input produces a safe, non-empty
    output, never a rejection. This matters for where it's called from: the
    project-load restore path never adopts a submitted geojson_file string
    for a security reason (GAP-V4-06 — a loaded project's config.json is
    attacker-controlled input via /import_project, and trusting an arbitrary
    string as a filesystem path component is an arbitrary-file-read/write
    primitive). Instead, the filename is always *recomputed* by running the
    polygon's own (already validated/sanitized) name back through this
    function, which can only ever produce something drawn from a strict
    allowlist — so there is nothing here to validate-and-reject, only to
    derive. is_safe_polygon_filename_component()'s UUID-only allowlist is
    untouched and still governs the separate, unchanged archive-format
    filenames (see save/load_project's polygon copy steps).

    Replaces anything outside letters/digits/space/underscore/hyphen/
    parentheses with "_", collapses runs of "_", strips the Windows-hostile
    leading/trailing dot or space, guards against reserved device names
    (CON, NUL, COM1, ...), and falls back to `fallback` if nothing usable
    remains.
    """
    cleaned = _FILENAME_UNSAFE_RE.sub("_", str(name or "")).strip(" .")
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        cleaned = fallback
    cleaned = cleaned[:MAX_POLYGON_FILENAME_STEM_LENGTH]
    if cleaned.upper() in _RESERVED_WINDOWS_DEVICE_NAMES:
        cleaned = f"{cleaned}_polygon"
    return cleaned


def dedupe_polygon_filename_stem(stem: str, existing_stems: list[str]) -> str:
    """Like dedupe_polygon_name(), but for filename stems specifically:
    Windows filesystems are case-insensitive, so two display names that
    differ only by case (already treated as distinct by dedupe_polygon_
    name's case-sensitive check) would otherwise collide as the same file.
    Compares case-insensitively and appends the same ' (2)', ' (3)', ...
    suffix convention on collision.
    """
    existing_lower = {s.lower() for s in existing_stems}
    if stem.lower() not in existing_lower:
        return stem
    n = 2
    while f"{stem} ({n})".lower() in existing_lower:
        n += 1
    return f"{stem} ({n})"


def dedupe_polygon_name(name: str, existing_names: list[str]) -> str:
    """Make `name` unique against `existing_names` by appending a numeric
    suffix on collision (' (2)', ' (3)', ...). Applied on save/import/rename
    so the polygon list, exported GeoJSON, and the CSV's polygon_name column
    never have two regions sharing one name — ambiguous for a user filtering
    the CSV by name, and confusing in the results-viewer polygon panel.
    """
    existing = set(existing_names)
    if name not in existing:
        return name
    n = 2
    while f"{name} ({n})" in existing:
        n += 1
    return f"{name} ({n})"
