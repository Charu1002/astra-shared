"""CLI configuration: loading, validation, parameter extraction."""

from __future__ import annotations

import hashlib
import json
import math
import reprlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from astra_shared.clutter_config import (
    CLUTTER_MODE_DISABLED,
    OLD_CLUTTER_FIELDS,
    RF_SCHEMA_VERSION,
    ClutterConfigError,
)
from astra_shared.custom_antenna_schema import default_custom_antenna, normalize_custom_antenna
from astra_shared.earth_fixed_validation import validate_earth_fixed_request, validation_error_detail
from astra_shared.param_parsing import parse_rf_params
from astra_shared.rf_schema import convert_rf_block
from astra_shared.worldcover import get_geojson_bounding_box, load_city_boundary, load_country_boundary

from config_ui import MAX_GRID_POINTS
from custom_antenna_store import (
    LEGACY_CUSTOM_ANTENNA_JSON,
    load_custom_antenna_pattern,
    meta_from_rf,
)
from polygon_geometry import (
    MIN_POLYGON_AREA_KM2,
    area_km2_multipart,
    clip_against_existing,
    coarsen_polygons_to_budget,
    component_area_ratio,
    dedupe_polygon_name,
    estimate_point_count,
    find_overlapping_polygon,
    fix_winding_order_multipart,
    geometry_from_parts,
    refine_for_min_points,
    repair_self_intersections_multipart,
    rewrite_geometry_coordinates,
    sanitize_imported_polygon_name,
    suggest_grid_granularity_km,
    validate_multipart_polygon,
)
from polygon_import import MAX_UPLOAD_BYTES, PolygonImportError, parse_geojson_upload, polygon_parts_lonlat

BOUNDARIES_DIR = Path(__file__).parent / "data" / "boundaries"

REPO_ROOT = Path(__file__).resolve().parent
BOUNDARIES_DIR = next(
    (
        p
        for p in [
            REPO_ROOT.parent / "astra-data" / "data" / "boundaries",
            REPO_ROOT.parent / "data" / "data" / "boundaries",
            REPO_ROOT / "data" / "boundaries",
        ]
        if p.exists()
    ),
    REPO_ROOT / "data" / "boundaries",
)
REQUIRED_SECTIONS = ("constellation", "rf", "analysis")


def analysis_min_elevation(value: Any, field: str) -> float:
    """Return an Analysis minimum elevation (deg) or reject an invalid value.

    One rule for the CLI and the web form: a missing or blank value is the
    10 deg default; a bool, a non-numeric, a non-finite or an out-of-range
    value is rejected with a message naming ``field``, never clamped.
    """
    if value is None or value == "":
        return 10.0
    message = f"{field} must be a finite number between 0 and 90 (got {reprlib.repr(value)})"
    if isinstance(value, bool):
        raise ValueError(message)
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(message) from exc
    if not math.isfinite(number) or not 0.0 <= number <= 90.0:
        raise ValueError(message)
    return number


def multibeam_min_elevation(value: Any) -> float:
    """Return the CLI Multibeam mask or reject an invalid supplied value."""
    return analysis_min_elevation(value, "analysis.coverage.min_el")


def rf_with_analysis_min_elevation(config: dict) -> tuple[dict, list[str]]:
    """Return copied RF settings with the applicable Analysis mask installed.

    Point and non-multibeam Coverage runs have one authoritative elevation
    mask: the active Analysis section.  Old project files may still carry RF
    aliases, so remove both without changing the caller's config and report
    which ones were ignored to the CLI progress log.
    """
    rf = dict(config.get("rf") or {})
    analysis = config.get("analysis") or {}
    mode = analysis.get("mode", "point")
    # Only Point and Coverage have an Analysis mask (Footprint keeps its own
    # path default). Checked before the lookup: validate_config reports a
    # list or object mode, and this helper must not raise on it first.
    if mode not in ("point", "coverage"):
        return rf, []
    section = analysis.get(mode)
    section = section if isinstance(section, dict) else {}
    if mode == "point" or not section.get("multibeam_enabled"):
        ignored = [key for key in ("min_elevation_deg", "min_el_deg") if key in rf]
        for key in ignored:
            rf.pop(key)
        rf["min_elevation_deg"] = analysis_min_elevation(section.get("min_el"), f"analysis.{mode}.min_el")
        return rf, ignored
    return rf, []


def load_config(path: str | Path, overrides: list[str] | None = None) -> dict:
    """Load JSON config and apply --set key=value overrides via dotted paths.

    Args:
        path: Path to JSON config file.
        overrides: List of "dotted.key=value" strings.

    Returns:
        Parsed config dict.
    """
    with open(path, encoding="utf-8") as f:
        config = json.load(f)

    rf = config.get("rf")
    if isinstance(rf, dict) and rf:
        config["rf"], _ = convert_rf_block(rf)

    # N10: --set overrides must be applied BEFORE anything derives computed
    # state from the config, not after. Both hydration steps below read
    # values out of `config` once and bake the result in (each polygon's own
    # "granularity_km", the resolved custom antenna payload) — with the
    # overrides loop running last, `--set analysis.coverage.granularity_km=5`
    # silently had no effect on a polygon run: the override landed in
    # `config` correctly, but the already-hydrated per-polygon value it
    # should have influenced was baked in from the OLD value moments
    # earlier and never revisited. Ordinary (non-polygon, non-custom-antenna)
    # coverage runs never hit this, since nothing else in load_config() bakes
    # in a derived copy of a raw config value the way these two hydration
    # steps do. (Overriding analysis.coverage.polygon_files itself is a
    # separate, pre-existing limitation: _auto_cast() only casts
    # bool/int/float, so a list value has no way to reach --set at all yet —
    # out of scope here.)
    for ov in overrides or []:
        if "=" not in ov:
            raise ValueError(f"Invalid override (missing '='): {ov}")
        key, value = ov.split("=", 1)
        _set_dotted(config, key.strip(), _auto_cast(value.strip()))

    _hydrate_custom_antenna_reference(config, Path(path).parent)
    _hydrate_polygon_files(config, Path(path).parent)

    return config


def _hydrate_custom_antenna_reference(config: dict, project_dir: Path) -> None:
    """Resolve the durable, project-local custom antenna payload when present.

    veeresh (2026-11-11): a custom_antenna.csv/.ffd reference is parsed from
    that file in the config's folder with the recorded filename and
    frequency_hz -- the same loader the GUI uses -- and an inline
    rf.custom_antenna next to it is ignored. A reference that cannot be
    loaded raises ValueError naming the reason, rather than quietly running
    without the pattern. The older custom_antenna.json reference is not
    supported (Issue #149) and is rejected the same way. A config with no
    reference keeps its own rf.custom_antenna, as a hand-written CLI config
    always could.
    """
    rf = config.get("rf")
    if not isinstance(rf, dict) or str(rf.get("antenna_model", "")).lower() != "custom":
        return
    ref = rf.get("custom_antenna_ref")
    if ref is None:
        return
    if ref == LEGACY_CUSTOM_ANTENNA_JSON:
        raise ValueError(
            "rf.custom_antenna_ref: custom_antenna.json is no longer supported; "
            "upload the pattern CSV or FFD file in Astra and save the project again"
        )
    payload, reason = load_custom_antenna_pattern(project_dir, meta_from_rf(rf))
    if payload is None:
        raise ValueError(f"rf.custom_antenna_ref: custom antenna pattern could not be loaded ({reason})")
    rf["custom_antenna"] = payload


def _stable_polygon_id(rel_path: str, index_in_file: int) -> str:
    """Deterministic polygon id for a CLI-hydrated polygon (GAP-V4-04).

    Derived from (relative file path, index of this feature within that
    file) rather than uuid.uuid4() — the same config's polygon_files list
    always produces the same ids run-to-run, so CSV output can be diffed/
    joined across runs of the same config instead of every polygon_id
    changing on every invocation. Content-independent by design: it only
    needs to be stable and unique within one config, not tied to the
    geometry itself (which can legitimately change, e.g. after an
    overlap-clip, without that being a reason to change identity).
    """
    return hashlib.sha256(f"{rel_path}#{index_in_file}".encode()).hexdigest()


def _hydrate_polygon_files(config: dict, project_dir: Path) -> None:
    """CLI polygon-AOI parity: load analysis.coverage.polygon_files (paths
    resolved relative to the config file's own directory) into
    analysis.coverage.polygons — a list of {id, name, geojson, area_km2}
    dicts ready for build_polygon_regions().

    Mirrors the GUI's /polygon/import route step for step, so a CLI run over
    the same file(s) produces the same polygon set an import would: each
    file is parsed the same way (parse_geojson_upload — a FeatureCollection's
    features each become their own polygon, per the 2026-08-09 decision),
    self-intersections are auto-repaired, winding order is corrected, a
    polygon that overlaps an earlier one in this same list is clipped to its
    non-overlapping remainder ("first wins", same precedence the GUI uses
    against already-saved polygons), and names are sanitized + deduped.

    Unlike the GUI, there is no persisted "already saved" polygon list to
    check against — only the polygons named in this same config file — since
    a CLI run is a one-shot batch, not a project session.

    Raises (N16: corrected — this previously said "Raises ValueError," but a
    missing/escaping polygon file has always raised FileNotFoundError/
    ValueError respectively, not ValueError alone; cli.py's config-error
    handler already catches both, same as any other load_config() failure):
    - FileNotFoundError if a polygon_files entry doesn't exist.
    - ValueError for every other problem (path escapes project_dir, file
      too large, malformed/invalid/too-small geometry, overlap that
      consumes the whole polygon).
    Either way, a malformed polygon fails at config-load time — before any
    engine call — rather than partway through a run.
    """
    coverage = config.get("analysis", {}).get("coverage")
    if not isinstance(coverage, dict):
        return
    polygon_files = coverage.get("polygon_files")
    if not polygon_files:
        return

    # GAP-V4-04: (rel_path, index-within-that-file) is carried alongside each
    # raw entry so a stable polygon id can be derived below — a plain
    # uuid.uuid4() here meant the exact same config produced a DIFFERENT
    # polygon_id on every run, making CSV output impossible to diff/join
    # across runs of the same config.
    raw_entries: list[tuple[str, int, dict]] = []
    # N11: confine polygon_files entries to project_dir, same as
    # save_project()'s own path-traversal check elsewhere in the app.
    # `project_dir / rel_path` alone gives no protection: pathlib's `/`
    # discards the left operand entirely when the right one is absolute
    # (`project_dir / "/etc/passwd"` == Path("/etc/passwd")), and a relative
    # "../../etc/passwd" resolves outside project_dir just as easily. Low
    # severity here (a CLI config is authored and run by the same user who
    # could read any file they want directly anyway — no privilege boundary
    # is crossed), but is_safe_polygon_filename_component()'s equivalent
    # protection exists for exactly this pattern on the GUI side, so this
    # closes the same gap for consistency.
    resolved_project_dir = project_dir.resolve()
    for rel_path in polygon_files:
        file_path = (project_dir / rel_path).resolve()
        if not file_path.is_relative_to(resolved_project_dir):
            raise ValueError(f"Polygon file path escapes the project directory: {rel_path}")
        if not file_path.is_file():
            raise FileNotFoundError(f"Polygon file not found: {rel_path}")
        # N5: check the file's size on disk BEFORE reading it into memory —
        # parse_geojson_upload() enforces the same MAX_UPLOAD_BYTES cap, but
        # only after being handed the fully-read bytes, by which point a
        # config pointing at a multi-GB file has already OOM'd on
        # read_bytes() itself. The GUI's own /polygon/import route avoids
        # this by checking Content-Length before reading the body; a CLI
        # config has no request to inspect, so stat() the file directly.
        file_size = file_path.stat().st_size
        if file_size > MAX_UPLOAD_BYTES:
            raise ValueError(
                f"{rel_path}: file is too large ({file_size / (1024 * 1024):.1f} MB). "
                f"The maximum supported size is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB."
            )
        try:
            parsed = parse_geojson_upload(file_path.read_bytes())
        except PolygonImportError as exc:
            raise ValueError(f"{rel_path}: {exc}") from exc
        if not parsed:
            raise ValueError(f"{rel_path}: No valid polygon geometry found in the file.")
        for index_in_file, item in enumerate(parsed):
            raw_entries.append((rel_path, index_in_file, item))

    global_granularity_km = coverage.get("granularity_km")
    polygons: list[dict] = []
    accepted: list[tuple[str, list[list[list[tuple[float, float]]]]]] = []  # (name, parts) — this batch only
    # GAP-V4-05: the GUI's /polygon/import route returns a "warnings" list
    # for exactly these two silent-mutation cases (self-intersection repair,
    # overlap-clip); the CLI hydration path had no equivalent channel at
    # all, so a config could load, run, and produce a CSV that quietly
    # covers less area than the source file(s) described, with no
    # indication anywhere. Collected here and surfaced by cli.py right
    # after load_config() returns (see coverage["polygon_hydration_warnings"]
    # below).
    hydration_warnings: list[str] = []

    for rel_path, index_in_file, item in raw_entries:
        feature = item["geojson"]
        try:
            parts = polygon_parts_lonlat(feature)
        except (TypeError, ValueError, IndexError) as exc:
            raise ValueError(f"Polygon '{item['name']}' contains invalid geographic coordinates.") from exc

        repaired_parts, was_repaired, discarded_km2 = (
            repair_self_intersections_multipart(parts) if parts else (parts, False, 0.0)
        )
        if was_repaired:
            # CODE-05: quantify what was discarded — see the matching GUI
            # warning in satellite_planner.py's /polygon/import for why.
            hydration_warnings.append(
                f"Polygon '{item['name']}' ({rel_path}): self-intersecting edges were detected and "
                f"repaired automatically (discarded {discarded_km2:.2f} km² of geometry)."
            )
            feature = rewrite_geometry_coordinates(feature, repaired_parts)
            parts = repaired_parts

        corrected_parts, was_corrected = fix_winding_order_multipart(parts) if parts else (parts, False)
        if was_corrected:
            feature = rewrite_geometry_coordinates(feature, corrected_parts)
            parts = corrected_parts

        errors = validate_multipart_polygon(parts, is_import=True)
        if errors:
            raise ValueError(f"Polygon '{item['name']}': " + "; ".join(errors))

        overlap_name = find_overlapping_polygon(parts, accepted)
        if overlap_name is not None:
            clipped = clip_against_existing(parts, [p for _, p in accepted])
            if clipped is None:
                raise ValueError(
                    f"Polygon '{item['name']}' is entirely contained within the already-listed "
                    f"polygon '{overlap_name}'. There is no non-overlapping area left."
                )
            if MIN_POLYGON_AREA_KM2 is not None and area_km2_multipart(clipped) < MIN_POLYGON_AREA_KM2:
                raise ValueError(
                    f"After excluding the area already covered by '{overlap_name}', polygon "
                    f"'{item['name']}' is too small for coverage analysis."
                )
            errors = validate_multipart_polygon(clipped, is_import=True)
            if errors:
                raise ValueError(f"Polygon '{item['name']}' (after overlap clip): " + "; ".join(errors))
            # GAP-V4-05: the config file's own geometry for this polygon
            # describes an area that isn't what actually gets simulated —
            # quantify how much was clipped away, same as the GUI's
            # overlap_warning (satellite_planner.py's _resolve_overlap_or_error).
            original_area_km2 = area_km2_multipart(parts)
            clipped_area_km2 = area_km2_multipart(clipped)
            hydration_warnings.append(
                f"Polygon '{item['name']}' ({rel_path}) overlaps '{overlap_name}' and was clipped to its "
                f"non-overlapping remainder: {original_area_km2:.2f} km² → {clipped_area_km2:.2f} km² "
                f"({original_area_km2 - clipped_area_km2:.2f} km² discarded)."
            )
            feature = dict(feature)
            feature["geometry"] = geometry_from_parts(clipped)
            parts = clipped

        name = sanitize_imported_polygon_name(item["name"])
        name = dedupe_polygon_name(name, [p["name"] for p in polygons])
        feature = dict(feature)
        feature.setdefault("properties", {})
        feature["properties"] = {**feature["properties"], "name": name}

        polygons.append(
            {
                "id": _stable_polygon_id(rel_path, index_in_file),
                "name": name,
                "geojson": feature,
                "parts": parts,
                "area_km2": area_km2_multipart(parts),
                "granularity_km": global_granularity_km,
            }
        )
        accepted.append((name, parts))

    coverage["polygons"] = polygons
    if hydration_warnings:
        # GAP-V4-05: read and printed by cli.py right after load_config()
        # returns, then popped — a transient diagnostic, not a real config
        # field (nothing else reads or expects it).
        coverage["polygon_hydration_warnings"] = hydration_warnings


def build_polygon_regions(
    polygons: list[dict],
    progress_cb: Any = None,
) -> tuple[list[dict], str | None]:
    """CLI-side, Flask-free port of satellite_planner.py's
    _build_polygon_regions(): turns the hydrated analysis.coverage.polygons
    list into per-region dicts (id, name, geojson, parts, bbox, center_lat,
    center_lon, step_km, requested_step_km, components), coarsened to a
    single combined MAX_GRID_POINTS budget across every component of every
    polygon, then refined so every component keeps at least 3 sample points
    (H6/V2-05), with the region's reported step_km set to the finest value
    actually used across its components after refinement (CODE-10).

    Every CLI polygon comes from a file (analysis.coverage.polygon_files) —
    there's no CLI equivalent of the GUI's interactive draw tool — so, like
    the GUI's imported polygons (2026-08-25), each region always gets exactly
    ONE component spanning its whole bbox, computed like a country preset in
    one pass, regardless of how many connected parts the underlying geometry
    has. V2-05's original per-part split (still used for the GUI's drawn
    polygons) traded accuracy for speed the wrong way for real-world
    multi-part imports (e.g. a country boundary with many islands/exclaves)
    — see satellite_planner.py's _build_polygon_regions() docstring for the
    full reasoning both here and there mirror.

    Returns (regions, error_message); error_message is None on success.
    """
    if not polygons:
        return [], "No polygons defined. Add at least one analysis.coverage.polygon_files entry."

    regions: list[dict] = []
    for entry in polygons:
        geojson = entry["geojson"]
        parts = entry.get("parts") or polygon_parts_lonlat(geojson)
        p_bbox = get_geojson_bounding_box(geojson)
        p_center_lat = (p_bbox[1] + p_bbox[3]) / 2.0
        p_center_lon = (p_bbox[0] + p_bbox[2]) / 2.0
        p_step_km = entry.get("granularity_km") or suggest_grid_granularity_km(entry.get("area_km2") or 1.0)

        components = [
            {
                "bbox": p_bbox,
                "center_lat": p_center_lat,
                "center_lon": p_center_lon,
                "step_km": p_step_km,
                "requested_step_km": p_step_km,
                # N1: this component's bbox spans the whole (possibly
                # scattered multi-part) shape — see component_area_ratio().
                "parts": parts,
            }
        ]

        regions.append(
            {
                "id": entry["id"],
                "name": entry["name"],
                "geojson": geojson,
                "parts": parts,
                "bbox": p_bbox,
                "center_lat": p_center_lat,
                "center_lon": p_center_lon,
                "step_km": p_step_km,
                "requested_step_km": p_step_km,
                "components": components,
            }
        )

    # Combined budget across every component of every region (V2-05) — not
    # one entry per region, so a multi-polygon (or multi-part) run's budget
    # is driven by actual sampled area, not padded by empty inter-part space.
    flat_components = [
        {**comp, "_region_idx": region_idx}
        for region_idx, region in enumerate(regions)
        for comp in region["components"]
    ]
    flat_components = coarsen_polygons_to_budget(flat_components, MAX_GRID_POINTS, progress_callback=progress_cb)
    idx = 0
    for region in regions:
        n = len(region["components"])
        region["components"] = [
            {k: v for k, v in c.items() if k != "_region_idx"} for c in flat_components[idx : idx + n]
        ]
        idx += n
        region["step_km"] = region["components"][0]["step_km"]

    # Guarantee >=3 sample points per connected component (H6/V2-05).
    # N1: ratio the estimate/refine target down to the component's real land
    # area (component_area_ratio), not its raw bbox — see
    # satellite_planner.py's _build_polygon_regions() for the full reasoning
    # this CLI port mirrors.
    refined_names: list[str] = []
    still_sparse_names: list[str] = []
    for region in regions:
        region_refined = False
        region_still_sparse = False
        for comp in region["components"]:
            area_ratio = component_area_ratio(comp["bbox"], comp["parts"])
            if estimate_point_count(comp["bbox"], comp["step_km"], comp["center_lat"], area_ratio) < 3:
                # max_raw_points: see satellite_planner.py's mirrored loop —
                # bounds how far a near-zero area_ratio can shrink the step
                # before this component's raw (pre-filter) grid explodes.
                comp["step_km"] = refine_for_min_points(
                    comp["bbox"],
                    comp["step_km"],
                    comp["center_lat"],
                    min_points=3,
                    area_ratio=area_ratio,
                    max_raw_points=MAX_GRID_POINTS,
                )
                region_refined = True
                if estimate_point_count(comp["bbox"], comp["step_km"], comp["center_lat"], area_ratio) < 3:
                    region_still_sparse = True
        if region_refined:
            refined_names.append(region["name"])
            # CODE-10: report the finest step_km actually used, not the stale
            # pre-refine representative value.
            region["step_km"] = min(c["step_km"] for c in region["components"])
        if region_still_sparse:
            still_sparse_names.append(region["name"])
    if refined_names and progress_cb:
        progress_cb(
            "Grid refined to ensure at least 3 sampling points for polygon(s) "
            + ", ".join(f"'{n}'" for n in refined_names)
            + "."
        )
    if still_sparse_names and progress_cb:
        progress_cb(
            "Polygon(s) "
            + ", ".join(f"'{n}'" for n in still_sparse_names)
            + " have very little area relative to their bounding box; coverage "
            "results for these may be based on fewer than 3 sample points and "
            "could be unreliable."
        )

    # GAP-V4-01: see satellite_planner.py's mirrored check — refinement above
    # can push the combined total back over MAX_GRID_POINTS after
    # coarsen_polygons_to_budget() already brought it under; disclose the
    # final total rather than leaving it unmonitored.
    if refined_names:
        final_total_points = sum(
            estimate_point_count(comp["bbox"], comp["step_km"], comp["center_lat"])
            for region in regions
            for comp in region["components"]
        )
        if final_total_points > MAX_GRID_POINTS and progress_cb:
            progress_cb(
                f"After refining for minimum sample points, the combined grid is "
                f"{final_total_points:,} points — back over the {MAX_GRID_POINTS:,}-point "
                f"target. This is expected when guaranteeing at least 3 points for a "
                f"small or sparse polygon; reduce the number/size of such polygons to "
                f"bring the total back under budget."
            )

    return regions, None


def normalize_config(config: dict) -> dict:
    """Normalize GUI auto-save config to CLI canonical format (in-place).

    Handles format differences between GUI auto-save and CLI-expected config:
    - Copies multibeam params from constellation.geo → analysis.coverage
    - Converts GEO source "live" to "celestrak"

    Idempotent — safe to call on configs already in CLI format.

    Args:
        config: Config dict to normalize (modified in-place).

    Returns:
        The same config dict (for chaining).
    """
    geo = config.get("constellation", {}).get("geo", {})

    # A falsy Analysis section (null, [], 0, false, "") means the defaults.
    # Store it as {} so every later reader -- the multibeam copy below, a
    # saved project's Open, the runners -- sees an object (review 135-I).
    analysis = config.get("analysis")
    if isinstance(analysis, dict):
        for key in ("point", "coverage"):
            if key in analysis and not analysis[key] and not isinstance(analysis[key], dict):
                analysis[key] = {}

    # Gap 1: Copy multibeam params from constellation.geo → analysis.coverage
    cov = config.get("analysis", {}).get("coverage")
    if cov is None and config.get("analysis", {}).get("mode") == "coverage":
        config.setdefault("analysis", {})["coverage"] = {}
        cov = config["analysis"]["coverage"]
    if isinstance(cov, dict) and geo.get("multibeam_enabled") and not cov.get("multibeam_enabled"):
        for key in ("multibeam_enabled", "multibeam_bandwidth_mhz", "freq_reuse_factor", "beams", "cinr_floor_db"):
            if key in geo and key not in cov:
                cov[key] = geo[key]

    # Gap 2: GEO source "live" → "celestrak"
    if geo.get("source") == "live":
        geo["source"] = "celestrak"

    rf = config.get("rf")
    if isinstance(rf, dict):
        antenna_model = str(rf.get("antenna_model", "")).strip().lower()
        if "custom_antenna" in rf:
            rf["custom_antenna"] = normalize_custom_antenna(rf.get("custom_antenna"))
        elif antenna_model == "custom":
            rf["custom_antenna"] = default_custom_antenna()

    return config


def _set_dotted(obj: dict, dotted_key: str, value: Any) -> None:
    """Set a value in a nested dict via a dotted path like 'rf.freq_hz'."""
    parts = dotted_key.split(".")
    for part in parts[:-1]:
        if part not in obj or not isinstance(obj[part], dict):
            obj[part] = {}
        obj = obj[part]
    obj[parts[-1]] = value


def _auto_cast(value: str) -> Any:
    """Cast string value to appropriate Python type."""
    if value.lower() == "true":
        return True
    if value.lower() == "false":
        return False
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        pass
    return value


def _parse_rf_for_pointing_validation(rf: dict) -> dict:
    """Parse RF settings for the Earth-fixed pointing checks only.

    Clutter versioning (rf_schema_version / clutter_mode) is validated by the
    clutter path itself and reported as a config error when the run starts, so
    an unversioned or invalid clutter block must not abort config validation
    here. Fall back to a clutter-neutral copy so the pointing fields are still
    checked.
    """
    try:
        return parse_rf_params(rf, path_default_min_elevation_deg=10.0, collect_errors=True)
    except ClutterConfigError:
        neutral = {key: value for key, value in rf.items() if key not in OLD_CLUTTER_FIELDS}
        neutral.update({"rf_schema_version": RF_SCHEMA_VERSION, "clutter_mode": CLUTTER_MODE_DISABLED})
        neutral.pop("clutter_percentile", None)
        return parse_rf_params(neutral, path_default_min_elevation_deg=10.0, collect_errors=True)


def _rf_validation_messages(codes) -> list[str]:
    """Render shared RF validation codes as one descriptive CLI message each."""
    messages: list[str] = []
    seen = set()
    for code in codes or ():
        detail = validation_error_detail(code)
        field = detail.get("field")
        message = f"rf.{field}: {detail['message']}" if field else detail["message"]
        if message not in seen:
            seen.add(message)
            messages.append(message)
    return messages


def validate_config(config: dict) -> list[str]:
    """Check required fields, return list of error messages (empty = valid).

    Args:
        config: Loaded config dict.

    Returns:
        List of error strings; empty if valid.
    """
    errors: list[str] = []

    for section in REQUIRED_SECTIONS:
        if section not in config:
            errors.append(f"Missing required section: '{section}'")

    if "constellation" in config:
        c = config["constellation"]
        mode = c.get("mode")
        if mode not in ("synthetic", "live", "fixed", "geo"):
            errors.append(f"constellation.mode must be one of: synthetic, live, fixed, geo (got '{mode}')")
        if mode == "synthetic" and "synthetic" not in c:
            errors.append("constellation.mode is 'synthetic' but no 'synthetic' section")
        if mode == "live" and "live" not in c:
            errors.append("constellation.mode is 'live' but no 'live' section")
        if mode == "fixed" and "fixed" not in c:
            errors.append("constellation.mode is 'fixed' but no 'fixed' section")
        if mode == "geo" and "geo" not in c:
            errors.append("constellation.mode is 'geo' but no 'geo' section")

    if "analysis" in config:
        a = config["analysis"]
        amode = a.get("mode")
        if amode not in ("point", "coverage", "footprint"):
            errors.append(f"analysis.mode must be one of: point, coverage, footprint (got '{amode}')")
        if amode == "point" and "point" not in a:
            errors.append("analysis.mode is 'point' but no 'point' section")
        if amode == "coverage" and "coverage" not in a:
            errors.append("analysis.mode is 'coverage' but no 'coverage' section")
        if amode == "footprint" and "footprint" not in a:
            errors.append("analysis.mode is 'footprint' but no 'footprint' section")

        # A falsy section (null, [], 0, false, "") still means "use the
        # defaults", as extract_analysis_params and the page loader
        # (project-manager.js) treat it; any other non-object is named.
        if amode in ("point", "coverage") and a.get(amode) and not isinstance(a[amode], dict):
            errors.append(f"analysis.{amode} must be an object (got {type(a[amode]).__name__})")
        elif amode in ("point", "coverage"):
            try:
                analysis_min_elevation((a.get(amode) or {}).get("min_el"), f"analysis.{amode}.min_el")
            except ValueError as exc:
                errors.append(str(exc))

        # N4: analysis.coverage.granularity_km was never validated — a
        # negative value is truthy, so it sailed straight through as
        # p_step_km. estimate_point_count() returns 0 for step<=0,
        # coarsen_polygons_to_budget() sees a 0 total and skips coarsening
        # entirely, and refine_for_min_points() floors out at 0.001 km — the
        # combined effect defeats the MAX_GRID_POINTS budget outright and
        # can produce a 1-metre grid over the whole AOI (OOM/hang). Range
        # matches the GUI's own general coverage grid_granularity field
        # (satellite_planner.py: _get_float(..., "grid_granularity", 25.0,
        # min_val=0.25, max_val=100.0)) — NOT polygon_geometry's tighter
        # MIN/MAX_GRANULARITY_KM (0.25-25), which is specifically the
        # per-polygon manual-entry ceiling (PUT /polygon/<id>), confirmed
        # too narrow here by real GUI-exported configs using up to 100.
        # The Coverage section, or {} when it is not an object (reported above).
        coverage_section = a.get("coverage") if isinstance(a.get("coverage"), dict) else {}
        if amode == "coverage":
            granularity_km = coverage_section.get("granularity_km")
            if granularity_km is not None:
                if not isinstance(granularity_km, (int, float)) or isinstance(granularity_km, bool):
                    errors.append(
                        f"analysis.coverage.granularity_km must be a number (got {type(granularity_km).__name__})"
                    )
                elif not math.isfinite(granularity_km) or not (0.25 <= granularity_km <= 100.0):
                    errors.append(
                        f"analysis.coverage.granularity_km must be between 0.25 and 100.0 km (got {granularity_km!r})"
                    )
        if amode == "coverage":
            cov = coverage_section
            preset_type = cov.get("preset_type", "country")
            # veeresh (2026-09-30): "polygon" has been a real, GUI-saved value
            # here since Polygon-Based Coverage Prediction shipped
            # (project-manager.js sets preset_type from getCoveragePresetType(),
            # which returns "polygon" for that AOI mode) -- this check was
            # never updated to know about it. Went unnoticed until
            # /import_project started round-tripping a polygon project's own
            # config.json back through validate_config().
            if preset_type not in ("country", "city", "polygon"):
                errors.append(
                    f"analysis.coverage.preset_type must be one of: country, city, polygon (got '{preset_type}')"
                )
            if preset_type == "city" and not cov.get("city_preset"):
                errors.append("analysis.coverage.city_preset is required when preset_type is 'city'")

        # Multibeam CINR validation (sub-mode of coverage)
        if amode == "coverage" and coverage_section.get("multibeam_enabled"):
            cov = coverage_section
            try:
                multibeam_min_elevation(cov.get("min_el"))
            except ValueError as exc:
                errors.append(str(exc))
            if cov.get("polygons"):
                # D4 (CLI polygon parity plan): polygon AOI + multibeam CINR is an
                # explicitly descoped combination, not a silently-guessed one — the
                # GUI's polygon feature doesn't support multibeam either, and
                # multibeam's own grid is keyed off a single rectangular
                # center/span, not a polygon shape.
                errors.append(
                    "analysis.coverage.polygon_files (polygon AOI) is not supported together with "
                    "multibeam_enabled. Use lat/lon/side_length_km or country_preset for multibeam runs."
                )
            if config.get("constellation", {}).get("mode") != "geo":
                errors.append(
                    "Multibeam CINR requires constellation.mode = 'geo' "
                    f"(got '{config.get('constellation', {}).get('mode')}')"
                )
            beams = cov.get("beams")
            if not beams or not isinstance(beams, list) or len(beams) == 0:
                errors.append("Multibeam CINR requires a non-empty 'beams' list")
            else:
                for i, beam in enumerate(beams):
                    missing = [k for k in ("target_lat", "target_lon", "freq_group") if k not in beam]
                    if missing:
                        errors.append(f"Beam {i}: missing required fields: {', '.join(missing)}")
            fr = cov.get("freq_reuse_factor", 3)
            if not isinstance(fr, int) or fr < 1 or fr > 4:
                errors.append(f"freq_reuse_factor must be int 1-4 (got {fr!r})")
            bw = cov.get("multibeam_bandwidth_mhz", 500)
            if not isinstance(bw, (int, float)) or bw <= 0:
                errors.append(f"multibeam_bandwidth_mhz must be > 0 (got {bw!r})")
            cinr_floor = cov.get("cinr_floor_db", -5)
            if not isinstance(cinr_floor, (int, float)) or cinr_floor > 0 or cinr_floor < -60:
                errors.append(f"cinr_floor_db must be between -60 and 0 (got {cinr_floor!r})")

    rf = config.get("rf", {})
    try:
        pointing_rf, _ = rf_with_analysis_min_elevation(config)
    except ValueError:
        # The Analysis error above is the useful diagnostic.  Still run the
        # pointing checks against an RF copy that cannot be poisoned by an
        # ignored legacy mask.
        pointing_rf = dict(rf or {})
        pointing_rf.pop("min_elevation_deg", None)
        pointing_rf.pop("min_el_deg", None)
    parsed_rf = _parse_rf_for_pointing_validation(pointing_rf)
    validation_mode = config.get("analysis", {}).get("mode", "point")
    parser_codes = set(parsed_rf.get("parser_errors", []))
    errors.extend(
        _rf_validation_messages(
            validate_earth_fixed_request(parsed_rf, analysis_mode=validation_mode, entry_point="ui_cli")
        )
    )
    system_noise_temp_k = rf.get("system_noise_temp_k")
    if system_noise_temp_k is not None:
        if not isinstance(system_noise_temp_k, (int, float)):
            errors.append(
                f"rf.system_noise_temp_k must be a number between 10 and 10000 K (got {type(system_noise_temp_k).__name__})"
            )
        elif not math.isfinite(system_noise_temp_k) or system_noise_temp_k < 10 or system_noise_temp_k > 10000:
            errors.append(f"rf.system_noise_temp_k must be between 10 and 10000 K (got {system_noise_temp_k!r})")

    bandwidth_mhz = rf.get("bandwidth_mhz")
    bandwidth_hz = rf.get("bandwidth_hz")
    if bandwidth_mhz is not None and "bandwidth_mhz_invalid" not in parser_codes:
        if not isinstance(bandwidth_mhz, (int, float)):
            errors.append(f"rf.bandwidth_mhz must be a number > 0 MHz (got {type(bandwidth_mhz).__name__})")
        elif not math.isfinite(bandwidth_mhz) or bandwidth_mhz <= 0:
            errors.append(f"rf.bandwidth_mhz must be > 0 MHz (got {bandwidth_mhz!r})")
    elif bandwidth_hz is not None and "bandwidth_hz_invalid" not in parser_codes:
        if not isinstance(bandwidth_hz, (int, float)):
            errors.append(f"rf.bandwidth_hz must be a number > 0 Hz (got {type(bandwidth_hz).__name__})")
        elif not math.isfinite(bandwidth_hz) or bandwidth_hz <= 0:
            errors.append(f"rf.bandwidth_hz must be > 0 Hz (got {bandwidth_hz!r})")
    modulation = rf.get("modulation", "QPSK")
    valid_modulations = {"BPSK", "QPSK", "OQPSK", "8PSK", "16QAM", "64QAM", "256QAM"}
    if "invalid_modulation" not in parser_codes and str(modulation).upper() not in valid_modulations:
        errors.append(f"rf.modulation must be one of: {', '.join(sorted(valid_modulations))} (got {modulation!r})")

    code_rate = rf.get("code_rate", 1.0)
    valid_code_rates = (
        1.0 / 4.0,
        1.0 / 3.0,
        2.0 / 5.0,
        1.0 / 2.0,
        3.0 / 5.0,
        2.0 / 3.0,
        3.0 / 4.0,
        4.0 / 5.0,
        5.0 / 6.0,
        8.0 / 9.0,
        9.0 / 10.0,
        1.0,
    )
    valid_code_rate_labels = "1/4, 1/3, 2/5, 1/2, 3/5, 2/3, 3/4, 4/5, 5/6, 8/9, 9/10, 1"
    if "code_rate_invalid" not in parser_codes and code_rate not in (None, "", "null"):
        if not isinstance(code_rate, (int, float)):
            errors.append(f"rf.code_rate must be one of: {valid_code_rate_labels} (got {type(code_rate).__name__})")
        elif not math.isfinite(code_rate) or not any(
            math.isclose(code_rate, allowed, rel_tol=0.0, abs_tol=1.0e-9) for allowed in valid_code_rates
        ):
            errors.append(f"rf.code_rate must be one of: {valid_code_rate_labels} (got {code_rate!r})")

    compute_pfd = rf.get("compute_pfd", True)
    if not isinstance(compute_pfd, bool):
        errors.append(f"rf.compute_pfd must be boolean (got {type(compute_pfd).__name__})")

    pfd_limit_band = rf.get("pfd_limit_band")
    if pfd_limit_band in ("", "none", "null"):
        pfd_limit_band = None
    valid_pfd_bands = {
        None,
        "S-2500-2690-FSS",
        "C-3400-4200-GSO",
        "C-4500-4800-FSS",
        "C-5150-5216-FSS",
        "C-6700-6825-FSS",
        "C-6825-7075-FSS",
        "X-7250-7900-FSS",
        "Ku-10700-11700-GSO",
        "Ku-10700-11700-NGSO-normal",
        "Ka-17700-19300-GSO-or-old-NGSO",
        "Ka-19300-19700-FSS",
        "Ka-27500-27501-FSS",
        "Q-37500-40000-NGSO",
        "Q-37500-40000-GSO",
        "Q-40000-40500-FSS",
        "Q-40500-42000-NGSO",
        "Q-40500-42000-GSO",
        "Q-42000-42500-NGSO",
        "Q-42000-42500-GSO",
        "custom",
    }
    if pfd_limit_band not in valid_pfd_bands:
        allowed = ", ".join(str(b) for b in sorted(valid_pfd_bands - {None}))
        errors.append(f"rf.pfd_limit_band must be one of: none, {allowed} (got {pfd_limit_band!r})")

    pfd_ref_bw_hz = rf.get("pfd_ref_bw_hz", 1.0e6)
    if pfd_ref_bw_hz not in (None, "", "null"):
        if not isinstance(pfd_ref_bw_hz, (int, float)):
            errors.append(f"rf.pfd_ref_bw_hz must be a number > 0 Hz (got {type(pfd_ref_bw_hz).__name__})")
        elif not math.isfinite(pfd_ref_bw_hz) or pfd_ref_bw_hz <= 0:
            errors.append(f"rf.pfd_ref_bw_hz must be > 0 Hz (got {pfd_ref_bw_hz!r})")

    pfd_l0 = rf.get("pfd_l0_dbw_m2")
    pfd_l25 = rf.get("pfd_l25_dbw_m2")
    custom_pfd_min = -200.0
    custom_pfd_max = 0.0
    if compute_pfd and pfd_limit_band == "custom":
        if pfd_l0 in (None, "", "null"):
            errors.append("rf.pfd_l0_dbw_m2 is required when rf.pfd_limit_band is 'custom'")
        if pfd_l25 in (None, "", "null"):
            errors.append("rf.pfd_l25_dbw_m2 is required when rf.pfd_limit_band is 'custom'")
    for key, value in (("pfd_l0_dbw_m2", pfd_l0), ("pfd_l25_dbw_m2", pfd_l25)):
        if value in (None, "", "null"):
            continue
        if not isinstance(value, (int, float)):
            errors.append(f"rf.{key} must be a number (got {type(value).__name__})")
        elif not math.isfinite(value):
            errors.append(f"rf.{key} must be finite (got {value})")
        elif value < custom_pfd_min or value > custom_pfd_max:
            errors.append(f"rf.{key} must be between {custom_pfd_min:g} and {custom_pfd_max:g} dBW/m^2 (got {value!r})")

    # Several compatibility checks intentionally inspect the same RF block.
    # Keep the first occurrence so CLI callers get one clear message per
    # problem rather than duplicate modulation/bandwidth errors.
    return list(dict.fromkeys(errors))


def extract_rf_params(config: dict, *, prepared_rf: dict | None = None) -> dict:
    """Extract canonical RF parameters from config via parse_rf_params.

    Args:
        config: Full config dict (must contain 'rf' section).
        prepared_rf: The RF copy that rf_with_analysis_min_elevation(config)
            already returned, so a caller that logs its ignored keys parses
            that same copy. Built here when omitted.

    Returns:
        Canonical RF params dict from parse_rf_params().

    An RF block with no mask parses at 10 degrees in every mode (A0 plan §6.5);
    an explicit 0 is kept. Point and Coverage get the Analysis value installed
    by rf_with_analysis_min_elevation, so this default reaches Footprint and
    multibeam Coverage, which keep their saved RF aliases.
    """
    rf = prepared_rf if prepared_rf is not None else rf_with_analysis_min_elevation(config)[0]
    return parse_rf_params(rf, path_default_min_elevation_deg=10.0)


def extract_constellation_params(config: dict) -> tuple[str, dict]:
    """Extract constellation mode and its mode-specific config section.

    Args:
        config: Full config dict.

    Returns:
        Tuple of (mode_str, mode_specific_dict).
    """
    c = config["constellation"]
    mode = c["mode"]
    return mode, c.get(mode, {})


def extract_analysis_params(config: dict) -> tuple[str, dict]:
    """Extract analysis mode and its mode-specific config section.

    Args:
        config: Full config dict.

    Returns:
        Tuple of (analysis_mode_str, analysis_specific_dict).
    """
    a = config["analysis"]
    mode = a["mode"]
    # A falsy section (null, [], 0, false, "") means the defaults, as
    # validate_config and the page loader treat it.
    return mode, a.get(mode) or {}


def resolve_boundary(
    analysis_params: dict,
    progress_cb: Any = None,
) -> dict | None:
    """Load the country/state or city preset boundary GeoJSON.

    Checks analysis_params for 'preset_type'. City mode uses 'city_preset';
    country mode uses 'country_preset' and optionally 'state_preset'.

    Args:
        analysis_params: The analysis-mode-specific dict (e.g. config["analysis"]["coverage"]).
        progress_cb: Optional progress callback.

    Returns:
        The boundary (a FeatureCollection) or None when there is no preset or
        its file is missing.
    """
    preset_type = analysis_params.get("preset_type", "country")
    if preset_type == "city":
        city = analysis_params.get("city_preset", "")
        if not city or city == "none":
            return None
        return load_city_boundary(city, BOUNDARIES_DIR, progress_callback=progress_cb)

    country = analysis_params.get("country_preset", "")
    if not country or country == "none":
        return None

    state = analysis_params.get("state_preset")
    if state and state.lower() in ("none", ""):
        state = None

    return load_country_boundary(country, BOUNDARIES_DIR, progress_callback=progress_cb, state_code=state)


def preset_label(analysis_params: dict) -> str:
    """Human-readable name of the preset in analysis_params, for progress messages."""
    if analysis_params.get("preset_type", "country") == "city":
        return str(analysis_params.get("city_preset") or "city")
    country = str(analysis_params.get("country_preset") or "country")
    state = analysis_params.get("state_preset")
    if state and str(state).lower() not in ("none", ""):
        return f"{str(state).replace('_', ' ').title()}, {country.replace('_', ' ').title()}"
    return country.replace("_", " ").title()


def boundary_bbox(boundary: dict | None) -> tuple[float, float, float, float] | None:
    """The boundary's bounding box with the same 5% padding /globe uses, or None."""
    if not isinstance(boundary, dict) or not boundary:
        return None

    bbox = get_geojson_bounding_box(boundary)
    if not bbox:
        return None

    min_lon, min_lat, max_lon, max_lat = bbox
    padding_lat = (max_lat - min_lat) * 0.05
    padding_lon = (max_lon - min_lon) * 0.05

    return (
        min_lon - padding_lon,
        max(-90.0, min_lat - padding_lat),
        max_lon + padding_lon,
        min(90.0, max_lat + padding_lat),
    )


def resolve_bbox(
    analysis_params: dict,
    progress_cb: Any = None,
) -> tuple[float, float, float, float] | None:
    """Resolve country/state or city preset to a bounding box.

    See resolve_boundary() for the keys read from analysis_params.

    Args:
        analysis_params: The analysis-mode-specific dict (e.g. config["analysis"]["coverage"]).
        progress_cb: Optional progress callback.

    Returns:
        Bounding box tuple or None.
    """
    return boundary_bbox(resolve_boundary(analysis_params, progress_cb=progress_cb))


def resolve_epoch(config: dict) -> datetime:
    """Parse constellation epoch from config, falling back to now(UTC).

    Looks in the active constellation mode section for an 'epoch' field
    (ISO 8601 string). Falls back to current UTC time.

    Args:
        config: Full config dict.

    Returns:
        datetime with UTC timezone.
    """
    mode, params = extract_constellation_params(config)
    epoch_str = params.get("epoch", "")
    if epoch_str:
        try:
            dt = datetime.fromisoformat(epoch_str)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except (ValueError, TypeError):
            pass
    return datetime.now(timezone.utc)
