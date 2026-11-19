"""Apply PR #101's _filter_country_grid_points to every country/state/city preset.

Grid = radio engine's generate_grid_arrays_from_bbox() over the same 5%-padded
bbox /globe uses. Reference = shapely.make_valid(union of every feature's
geometry), boundary-inclusive buffer(1e-9). Reports per preset: grid size,
kept-by-PR, kept-by-reference, mismatches, invalid parts the PR's
_multipart_shape() silently drops, filter time.

Usage: python sweep_presets.py <astra-ui-app checkout> <boundaries dir> <out.csv>
(set FLASK_SECRET to any value first; satellite_planner refuses to import without it)
"""

import csv
import sys
import time
from pathlib import Path

ui_dir, boundaries_dir, out_csv = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, str(ui_dir))

import numpy as np  # noqa: E402
import shapely  # noqa: E402
from shapely.geometry import Polygon, shape as to_shape  # noqa: E402

import satellite_planner as sp  # noqa: E402
from config_ui import CITY_PRESETS, INDIA_STATES, USA_STATES  # noqa: E402
from polygon_import import polygon_parts_lonlat  # noqa: E402

sp.BOUNDARIES_DIR = boundaries_dir


def engine_grid(bbox, step_km):
    # Copy of astra-radio-engine rf_vectorized.generate_grid_arrays_from_bbox
    min_lon, min_lat, max_lon, max_lat = bbox
    center_lat = (min_lat + max_lat) / 2.0
    lat_step = step_km / 110.574
    lon_step = step_km / (111.320 * np.cos(np.radians(center_lat)) + 1e-9)
    lat_1d = np.arange(min_lat, max_lat + lat_step * 0.5, lat_step)
    lon_1d = np.arange(min_lon, max_lon + lon_step * 0.5, lon_step)
    lon_g, lat_g = np.meshgrid(lon_1d, lat_1d)
    return [{"lat": float(a), "lon": float(o)} for a, o in zip(lat_g.ravel(), lon_g.ravel())]


def padded_bbox(boundary):
    b = sp.get_geojson_bounding_box(boundary)
    pl, po = (b[3] - b[1]) * 0.05, (b[2] - b[0]) * 0.05
    return (b[0] - po, b[1] - pl, b[2] + po, b[3] + pl)


def reference_shape(boundary):
    geoms = [shapely.make_valid(to_shape(f["geometry"])) for f in boundary.get("features", []) if f.get("geometry")]
    return shapely.unary_union(geoms).buffer(1e-9)


def pr_parts(boundary):
    parts = []
    for feature in boundary.get("features", []):
        parts.extend(polygon_parts_lonlat(feature))
    return parts


def invalid_parts(parts):
    bad, bad_area = 0, 0.0
    for part in parts:
        try:
            poly = Polygon(part[0], part[1:]) if len(part) > 1 else Polygon(part[0])
        except Exception:
            bad += 1
            continue
        if not (poly.is_valid and poly.area > 0):
            bad += 1
            bad_area += shapely.make_valid(poly).area
    return bad, bad_area


presets = [("country", c, None, None) for c in ("japan", "india", "usa", "chile", "indonesia", "philippines", "brazil")]
presets += [("state", "india", s, None) for s in INDIA_STATES]
presets += [("state", "usa", s, None) for s in USA_STATES]
presets += [("city", None, None, c) for c in CITY_PRESETS]

rows = []
for kind, country, state, city in presets:
    label = city or (f"{country}/{state}" if state else country)
    if kind == "city":
        boundary = sp.load_city_boundary(city, sp.BOUNDARIES_DIR, lambda _m: None)
        step = 2.0
    else:
        boundary = sp.load_country_boundary(country, sp.BOUNDARIES_DIR, lambda _m: None, state_code=state)
        step = 25.0
    if boundary is None:
        rows.append({"kind": kind, "preset": label, "note": "BOUNDARY NOT FOUND"})
        print(f"{label:45s} BOUNDARY NOT FOUND")
        continue
    grid = engine_grid(padded_bbox(boundary), step)
    t0 = time.perf_counter()
    kept = sp._filter_country_grid_points(grid, boundary)
    dt = time.perf_counter() - t0
    ref = reference_shape(boundary)
    lons = np.array([p["lon"] for p in grid])
    lats = np.array([p["lat"] for p in grid])
    ref_mask = shapely.contains_xy(ref, lons, lats)
    kept_set = {(p["lat"], p["lon"]) for p in kept}
    pr_mask = np.array([(p["lat"], p["lon"]) in kept_set for p in grid])
    parts = pr_parts(boundary)
    n_bad, bad_area = invalid_parts(parts)
    row = {
        "kind": kind,
        "preset": label,
        "step_km": step,
        "grid": len(grid),
        "kept_pr": len(kept),
        "kept_ref": int(ref_mask.sum()),
        "pr_only": int((pr_mask & ~ref_mask).sum()),
        "ref_only": int((ref_mask & ~pr_mask).sum()),
        "pct_kept": round(100.0 * len(kept) / len(grid), 1) if grid else 0,
        "features": len(boundary.get("features", [])),
        "parts": len(parts),
        "invalid_parts": n_bad,
        "invalid_area_pct": round(100.0 * bad_area / ref.area, 2) if ref.area else 0,
        "filter_s": round(dt, 4),
        "note": "",
    }
    if len(kept) == len(grid):
        row["note"] = "UNFILTERED (fail-open?)"
    elif len(kept) == 0:
        row["note"] = "EMPTY CSV"
    rows.append(row)
    print(
        f"{label:45s} grid={row['grid']:6d} pr={row['kept_pr']:6d} ref={row['kept_ref']:6d} "
        f"pr_only={row['pr_only']:4d} ref_only={row['ref_only']:4d} bad_parts={n_bad:3d} "
        f"t={dt:.3f}s {row['note']}"
    )

fields = list(rows[0].keys()) if rows and "grid" in rows[0] else None
fields = [
    "kind", "preset", "step_km", "grid", "kept_pr", "kept_ref", "pr_only", "ref_only", "pct_kept",
    "features", "parts", "invalid_parts", "invalid_area_pct", "filter_s", "note",
]
with open(out_csv, "w", newline="", encoding="utf-8") as fh:
    w = csv.DictWriter(fh, fieldnames=fields)
    w.writeheader()
    for r in rows:
        w.writerow(r)
