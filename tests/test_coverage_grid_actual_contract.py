"""Fast contract tests for the Coverage Grid render pipeline (heatmap-generator.js).

These load the browser module in Node with a minimal canvas stub. They cover the pure,
pre-allocation part of the pipeline and the selection resolver — everything whose
answer does not depend on real rasterisation. Criteria that need real canvas
rasterisation (masks, pixels, clipping accuracy) run in the browser suite
tests/e2e/test_coverage_grid_actual_a01_a55_acceptance.py.
"""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

ROOT = Path(__file__).parent.parent
JS = ROOT / "static" / "js"

_PRELUDE = """
const fs = require('fs');
const vm = require('vm');
const fakeCanvas = () => {
  const c = { width: 0, height: 0 };
  c.getContext = () => ({
    createImageData: (w, h) => ({ data: new Uint8ClampedArray(w * h * 4) }),
    putImageData() {}, drawImage() {}, beginPath() {}, moveTo() {}, lineTo() {}, closePath() {}, fill() {},
    getImageData: (x, y, w, h) => ({ data: new Uint8ClampedArray(w * h * 4) }),
  });
  return c;
};
const context = { console: { log() {}, warn() {}, error() {} }, process, setTimeout,
                  performance: { now: () => 0 }, document: { createElement: fakeCanvas } };
context.globalThis = context;
vm.createContext(context);
for (const [file, name] of [[%(chunker)s, 'GridChunkedRenderer'], [%(generator)s, 'HeatmapGenerator']]) {
  vm.runInContext(fs.readFileSync(file, 'utf8') + `;globalThis.${name} = ${name};`, context);
}
context.generator = context.HeatmapGenerator;
context.pts = (rows, cols, o = {}) => {
  const out = [];
  const latStep = o.latStep ?? 0.5, lonStep = o.lonStep ?? 0.5, lat0 = o.lat0 ?? 10, lon0 = o.lon0 ?? 20;
  for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++)
    out.push({ lat: lat0 + r * latStep, lon: lon0 + c * lonStep, rx: -80 - r - c });
  return out;
};
context.bnd = (rows, cols, o = {}) => {
  const latStep = o.latStep ?? 0.5, lonStep = o.lonStep ?? 0.5, lat0 = o.lat0 ?? 10, lon0 = o.lon0 ?? 20;
  const b = { west: lon0, south: lat0, east: o.east ?? lon0 + (cols - 1) * lonStep,
              north: o.north ?? lat0 + (rows - 1) * latStep, latSteps: rows, lonSteps: cols };
  if (!o.legacy) Object.assign(b, { effectiveLatStepDeg: latStep, effectiveLonStepDeg: lonStep, boundsSchemaVersion: 2 });
  return Object.assign(b, o.extra || {});
};
"""


def _run(expression: str):
    prelude = _PRELUDE % {
        "chunker": json.dumps(str(JS / "grid-chunked-renderer.js")),
        "generator": json.dumps(str(JS / "heatmap-generator.js")),
    }
    script = (
        prelude
        + f"""
vm.runInContext(`Promise.resolve(${{{json.dumps(expression)}}}).then((value) => process.stdout.write(JSON.stringify(value)))`, context);
"""
    )
    completed = subprocess.run(
        ["node", "-e", script], check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
    )
    return json.loads(completed.stdout)


def _strip(result: dict) -> dict:
    return {k: v for k, v in result.items() if k in ("status", "reason", "mode")}


# ---------------------------------------------------------------- dimensions (GA-018/019)


def test_grid_rejects_invalid_dimensions_before_rendering():
    result = _run("""generator.renderRequest({
      grid: [{lat: 10, lon: 20, rx: -80}],
      bounds: {west: 20, south: 10, east: 20, north: 10, latSteps: '1', lonSteps: 1},
      mode: 'grid_actual'
    })""")
    assert _strip(result) == {"status": "degraded", "mode": "grid_actual", "reason": "invalid_dimensions"}


def test_dimension_inference_retains_one_valid_axis_and_uses_ceil_partner():
    assert _run("generator.resolveDimensions({latSteps: 2, lonSteps: 0}, 5)") == {
        "latSteps": 2,
        "lonSteps": 3,
        "declared": False,
    }


def test_dimension_inference_uses_square_branch_for_unsafe_product():
    assert _run("generator.resolveDimensions({latSteps: Number.MAX_SAFE_INTEGER, lonSteps: 2}, 5)") == {
        "latSteps": 3,
        "lonSteps": 3,
        "declared": False,
    }


def test_legacy_generate_never_passes_an_invalid_declaration_to_the_allocator():
    # CR-15 / GA-018: a fraction used to reach `new Float32Array(latSteps * lonSteps)`
    # through generate()'s truthiness path and throw RangeError.
    result = _run("""(() => {
      const canvas = generator.generate(pts(2, 2), Object.assign(bnd(2, 2), {latSteps: 1.5}), 2);
      return {width: canvas.width, height: canvas.height};
    })()""")
    assert result == {"width": 3, "height": 3}  # GA-019's square branch: 2 x 2 points


# ---------------------------------------------------------------- spacing (GA-013, GA-017)


def test_current_schema_cannot_silently_fall_back_to_legacy_spacing():
    result = _run("""(() => {
      const dims = {latSteps: 2, lonSteps: 2, declared: true};
      return generator.resolveEffectiveSpacing({boundsSchemaVersion: 2}, dims, generator.scanAxisSummary(pts(2, 2), dims));
    })()""")
    assert result["source"] == "invalid_current_metadata"


def test_current_schema_without_effective_fields_is_reported_as_a_producer_failure():
    result = _run("""generator.renderRequest({grid: pts(3, 3),
      bounds: Object.assign(bnd(3, 3), {effectiveLatStepDeg: undefined}), mode: 'grid_actual'})""")
    assert _strip(result) == {"status": "degraded", "mode": "grid_actual", "reason": "spacing_metadata_invalid"}


def test_legacy_single_row_derives_lat_spacing_from_lon_spacing_ratio():
    result = _run("""(() => {
      const dims = {latSteps: 1, lonSteps: 3, declared: true};
      const points = [{lat: 60, lon: 10}, {lat: 60, lon: 11}, {lat: 60, lon: 12}];
      return generator.resolveEffectiveSpacing({}, dims, generator.scanAxisSummary(points, dims));
    })()""")
    assert result["source"] == "coordinate_ratio"
    assert abs(result["lonStep"] - 1) < 1e-12
    assert abs(result["latStep"] - (111.320 * 0.5 + 1e-6) / 110.574) < 1e-12


def test_single_column_second_longitude_is_not_taken_from_the_next_row():
    # CR-20: with lonSteps === 1, grid[1] is the next ROW's point. It must not be
    # reported as the longitude axis's index 1.
    result = _run("""(() => {
      const dims = {latSteps: 3, lonSteps: 1, declared: true};
      return generator.scanAxisSummary([{lat: 10, lon: 20}, {lat: 11, lon: 20}, {lat: 12, lon: 20}], dims);
    })()""")
    assert result["secondLonPresent"] is False
    assert result["secondLatPresent"] is True and result["secondLat"] == 11


# ---------------------------------------------------------------- uniformity (§3.4, CR-16)


def test_uniformity_uses_the_plans_epsilon_constants():
    assert _run("[generator.AXIS_EPS_ABS, generator.AXIS_EPS_REL]") == [1e-7, 1e-5]


def test_six_decimal_coordinates_pass_and_real_non_uniformity_fails():
    result = _run("""(() => {
      const dims = {latSteps: 3, lonSteps: 3, declared: true};
      const step = 0.2261 / 3;
      const rounded = [];
      for (let r = 0; r < 3; r++) for (let c = 0; c < 3; c++)
        rounded.push({lat: +(10 + r * step).toFixed(6), lon: +(20 + c * step).toFixed(6)});
      const skewed = rounded.map((p, i) => i === 4 ? {lat: p.lat + 0.01 * step, lon: p.lon} : p);
      const spacing = {latStep: step, lonStep: step};
      return [generator.validateGridShape(dims, generator.scanAxisSummary(rounded, dims), spacing).ok,
              generator.validateGridShape(dims, generator.scanAxisSummary(skewed, dims), spacing).reason];
    })()""")
    assert result == [True, "nonuniform_axis"]


def test_uniformity_walks_only_the_payloads_own_prefix():
    # A truncated payload is legal (GA-102) and must neither throw nor fail uniformity.
    result = _run("""(() => {
      const dims = {latSteps: 10, lonSteps: 10, declared: true};
      const axes = generator.scanAxisSummary(pts(10, 10).slice(0, 95), dims);
      return generator.validateGridShape(dims, axes, {latStep: 0.5, lonStep: 0.5});
    })()""")
    assert result == {"ok": True, "reason": None}


# ---------------------------------------------------------------- geometry (GA-041, GA-051, GA-027)


def test_grid_geometry_extends_half_an_effective_cell():
    result = _run("""(() => {
      const dims = {latSteps: 2, lonSteps: 3, declared: true};
      return generator.buildGeometry(dims, generator.scanAxisSummary(pts(2, 3, {latStep: 1, lonStep: 1}), dims), {latStep: 1, lonStep: 1});
    })()""")
    assert result["registeredBounds"] == {"west": 19.5, "south": 9.5, "east": 22.5, "north": 11.5}
    assert result["pointBounds"] == {"west": 20, "south": 10, "east": 22, "north": 11}


def test_exact_pole_degenerate_axis_has_a_nonzero_inward_extent():
    result = _run("""(() => {
      const dims = {latSteps: 1, lonSteps: 1, declared: true};
      return generator.buildGeometry(dims, generator.scanAxisSummary([{lat: 90, lon: 0}], dims), {latStep: 1, lonStep: 1});
    })()""")
    assert result["pointBounds"]["south"] == 89.5 and result["pointBounds"]["north"] == 90


def test_exact_antimeridian_degenerate_axis_has_a_half_cell_inward_extent():
    result = _run("""(() => {
      const dims = {latSteps: 2, lonSteps: 1, declared: true};
      return generator.buildGeometry(dims, generator.scanAxisSummary([{lat: 10, lon: 180}, {lat: 11, lon: 180}], dims), {latStep: 1, lonStep: 1});
    })()""")
    assert (result["pointBounds"]["west"], result["pointBounds"]["east"]) == (179.5, 180)
    assert (result["registeredBounds"]["west"], result["registeredBounds"]["east"]) == (179.5, 180)


def test_two_ended_polar_crop_quantizes_each_end_downward():
    result = _run("""(() => {
      const dims = {latSteps: 3, lonSteps: 2, declared: true};
      const points = [{lat: -89, lon: 0}, {lat: -89, lon: 1}, {lat: 0, lon: 0}, {lat: 0, lon: 1}, {lat: 89, lon: 0}, {lat: 89, lon: 1}];
      const geom = generator.buildGeometry(dims, generator.scanAxisSummary(points, dims), {latStep: 89, lonStep: 1});
      return generator.resolvePolarCrop(geom, {height: 30, sLat: 10});
    })()""")
    assert (result["cropNorthRows"], result["cropSouthRows"], result["croppedHeight"]) == (5, 5, 20)
    assert (result["renderBounds"]["north"], result["renderBounds"]["south"]) == (89, -89)


# ---------------------------------------------------------------- subdivision and admission (GA-062/064/066)


def test_subdivision_is_derived_from_the_clipping_tolerance_per_axis():
    result = _run("[generator.gridSubdivision(), generator.gridSubdivision(0.05), generator.gridSubdivision(0.25, 0)]")
    derived, tighter, looser = result
    assert derived["tolerance"] == 0.10
    assert derived["sLon"] == derived["sLat"] == math.ceil((0.5 + derived["allowancePx"]) / 0.10 - 1e-9)
    assert tighter["sLon"] > derived["sLon"]  # derived, not a fixed constant
    assert looser["sLon"] == 2
    assert (0.5 + derived["allowancePx"]) / derived["sLon"] <= 0.10


def test_grid_with_boundary_declines_below_the_fidelity_floor():
    # A-15 / GA-064: with a boundary, S may not drop below the GA-066 value; the same grid
    # without a boundary renders at the S that fits.
    result = _run("""(async () => {
      const boundary = {type: 'Polygon', coordinates: [[[19, 9], [60, 9], [60, 60], [19, 9]]]};
      const limits = {maxTextureSize: 100};
      const withBoundary = await generator.renderRequest({grid: pts(40, 40), bounds: bnd(40, 40), mode: 'grid_actual', boundary, limits});
      const without = await generator.renderRequest({grid: pts(40, 40), bounds: bnd(40, 40), mode: 'grid_actual', limits});
      return [withBoundary.reason, without.status, without.sLon];
    })()""")
    assert result == ["clip_fidelity_unavailable", "ok", 2]


def test_grid_declines_oversize_raster_before_canvas_allocation():
    result = _run("""generator.renderRequest({grid: pts(1, 20), bounds: bnd(1, 20), mode: 'grid_actual',
      limits: {maxTextureSize: 8}})""")
    assert result["reason"] == "raster_dimensions_unsupported"


def test_admission_budgets_peak_bytes_not_the_final_canvas():
    result = _run("""generator.admitGridRaster({latSteps: 100, lonSteps: 100}, false,
      {maxTextureSize: 16384, maxRasterBytes: 100 * 6 * 100 * 6 * 17 - 1})""")
    assert result["ok"] is True and result["sLon"] == 5  # 6 would need one byte more


def test_grid_rejects_non_polygon_boundary_before_rendering():
    result = _run("""generator.renderRequest({grid: pts(1, 1), bounds: bnd(1, 1), mode: 'grid_actual',
      boundary: {type: 'Feature', geometry: {type: 'LineString', coordinates: [[0, 0], [1, 1]]}}})""")
    assert result["reason"] == "boundary_unrenderable"


def test_grid_actual_legacy_1x1_without_spacing_declines_cleanly():
    result = _run("""generator.renderRequest({grid: [{lat: 0, lon: 0, rx: -80}],
      bounds: {west: -0.5, south: -0.5, east: 0.5, north: 0.5, latSteps: 1, lonSteps: 1}, mode: 'grid_actual'})""")
    assert _strip(result) == {"status": "degraded", "mode": "grid_actual", "reason": "spacing_unresolvable"}


# ---------------------------------------------------------------- never-computed cells (GA-102)


def test_never_computed_positions_are_nan_and_transparent():
    result = _run("""(() => {
      const values = Array.from(generator.buildGridValues(pts(2, 2).slice(0, 3), {latSteps: 2, lonSteps: 2}, null));
      const colour = generator.gridCellColour((v) => generator.receivedPowerToRgba(v));
      return {values: values.map((v) => Number.isNaN(v) ? 'NaN' : v), missing: colour(NaN), sentinel: colour(-999)};
    })()""")
    assert result["values"][3] == "NaN"
    assert result["missing"] == {"r": 0, "g": 0, "b": 0, "a": 0}
    assert result["sentinel"] == {"r": 128, "g": 128, "b": 128, "a": 128}


# ---------------------------------------------------------------- Interpolated registration (GA-025 – GA-029)


def test_interpolated_registers_on_the_actual_axis_not_the_advertised_extent():
    result = _run("""generator.renderRequest({grid: pts(3, 4), bounds: bnd(3, 4, {north: 11.3, east: 21.7}),
      mode: 'interpolated', supersample: 2})""")
    assert result["status"] == "ok"
    assert result["renderBounds"] == {"west": 20, "south": 10, "east": 21.5, "north": 11}


def test_interpolated_truncated_payload_spans_the_declared_axis():
    result = _run("""(async () => {
      const full = await generator.renderRequest({grid: pts(3, 4), bounds: bnd(3, 4), mode: 'interpolated'});
      const cut = await generator.renderRequest({grid: pts(3, 4).slice(0, 7), bounds: bnd(3, 4), mode: 'interpolated'});
      return [full.renderBounds, cut.renderBounds, cut.status];
    })()""")
    assert result[0] == result[1] and result[2] == "ok"


def test_interpolated_degenerate_axis_takes_the_full_cell_extent():
    result = _run(
        """generator.renderRequest({grid: pts(1, 3, {latStep: 0.2}), bounds: bnd(1, 3, {latStep: 0.2}), mode: 'interpolated'})"""
    )
    assert abs(result["renderBounds"]["north"] - result["renderBounds"]["south"] - 0.2) < 1e-12


def test_interpolated_takes_the_compatibility_path_only_when_registration_is_impossible():
    result = _run("""(async () => {
      const shuffled = pts(3, 3); [shuffled[0], shuffled[6]] = [shuffled[6], shuffled[0]];
      const ordering = await generator.renderRequest({grid: shuffled, bounds: bnd(3, 3), mode: 'interpolated'});
      const inferred = await generator.renderRequest({grid: pts(3, 3), bounds: Object.assign(bnd(3, 3), {latSteps: 0}), mode: 'interpolated'});
      const skew = pts(3, 3).map((p, i) => i === 4 ? Object.assign({}, p, {lon: p.lon + 0.1}) : p);
      const nonuniform = await generator.renderRequest({grid: skew, bounds: bnd(3, 3), mode: 'interpolated'});
      return [[ordering.status, ordering.compatibilityReason, ordering.renderBounds],
              [inferred.status, inferred.compatibilityReason],
              [nonuniform.status]];
    })()""")
    assert result[0] == ["compatibility", "ordering_unverifiable", {"west": 20, "south": 10, "east": 21, "north": 11}]
    assert result[1] == ["compatibility", "dimensions_inferred"]
    assert result[2] == ["ok"]  # a non-uniform axis still has true extrema (§6.2)


# ---------------------------------------------------------------- selection (GA-150 – GA-158)


def test_grid_selection_reports_the_cells_own_point_and_no_data_for_never_computed_cells():
    result = _run("""(async () => {
      const grid = pts(3, 3).slice(0, 7);
      const r = await generator.renderRequest({grid, bounds: bnd(3, 3), mode: 'grid_actual'});
      return [generator.resolveSelection(r, grid, 10.5 + 0.24, 20.5 - 0.24),     // inside cell (1,1), near its corner
              generator.resolveSelection(r, grid, 11.0, 21.0),                   // cell (2,2): never computed
              generator.resolveSelection(r, grid, 11.3, 20.0)];                  // outside the extended extent
    })()""")
    assert result[0]["kind"] == "point" and result[0]["index"] == 4
    assert result[1] == {"kind": "no_data", "row": 2, "col": 2, "lat": 11.0, "lon": 21.0}
    assert result[2] == {"kind": "none"}


def test_interpolated_selection_uses_the_effective_cell_or_the_legacy_threshold():
    # A-45 / GA-153 / GA-157.
    result = _run("""(async () => {
      const coarse = pts(3, 3, {latStep: 2, lonStep: 2});
      const rc = await generator.renderRequest({grid: coarse, bounds: bnd(3, 3, {latStep: 2, lonStep: 2}), mode: 'interpolated'});
      const fine = pts(3, 3, {latStep: 0.1, lonStep: 0.1});
      const rf = await generator.renderRequest({grid: fine, bounds: bnd(3, 3, {latStep: 0.1, lonStep: 0.1}), mode: 'interpolated'});
      const legacy = [{lat: 10, lon: 20, rx: -80}];
      const rl = await generator.renderRequest({grid: legacy, bounds: {west: 19.5, south: 9.5, east: 20.5, north: 10.5, latSteps: 1, lonSteps: 1}, mode: 'interpolated'});
      return [generator.resolveSelection(rc, coarse, 12.9, 22.9).kind,     // d^2 = 1.62: old gate said nothing
              generator.resolveSelection(rf, fine, 10.1, 20.5).kind,       // 0.3 deg outside, d^2 = 0.09: old gate reported it
              rl.status,
              generator.resolveSelection(rl, legacy, 10.5, 20.3).kind,     // d^2 = 0.34 < 0.5: kept
              generator.resolveSelection(rl, legacy, 10.6, 20.6).kind];    // d^2 = 0.72: nothing
    })()""")
    assert result == ["point", "none", "compatibility", "point", "none"]


def test_render_identity_is_echoed_and_absent_identity_is_not_a_mismatch():
    result = _run("""(async () => {
      const big = pts(200, 300, {latStep: 0.01, lonStep: 0.01});
      const b = bnd(200, 300, {latStep: 0.01, lonStep: 0.01});
      const keyed = await generator.renderRequest({grid: big, bounds: b, mode: 'grid_actual', requestKey: 'k1', renderGeneration: 7});
      const bare = await generator.renderRequest({grid: big, bounds: b, mode: 'grid_actual'});
      return [keyed.status, keyed.requestKey, keyed.renderGeneration, keyed.route, bare.status];
    })()""")
    assert result == ["ok", "k1", 7, "chunked-grid", "ok"]
