#!/usr/bin/env python3
"""Coverage Grid (Actual Values) — one browser test per acceptance criterion A-01 … A-55.

Each test builds the population its criterion names and asserts the criterion itself.
The docstring of every test starts with its criterion ID; the acceptance matrix checks
that binding. Two harnesses (tests/e2e/coverage_grid_harness.py):

* renderer tests run the real generator in Chromium, so masks and pixels come from real
  canvas rasterisation;
* viewer tests boot the real coverage-viewer.js on a canned payload and read what is
  actually on the globe — the Cesium layer's rectangle and filters, the click panel.

A-31 and A-40 compare against the generator as it was before this feature, taken from
git at PRE_FEATURE_COMMIT; they skip if that commit is not in the checkout.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from playwright.sync_api import Page

from tests.e2e.coverage_grid_harness import (
    coverage_layers,
    current_bounds,
    open_generator,
    open_viewer,
    render_state,
    select_at,
    set_render_mode,
    uniform_grid,
    viewer_payload,
    wait_committed,
)

pytestmark = pytest.mark.e2e

APP_ROOT = Path(__file__).resolve().parents[2]
PRE_FEATURE_COMMIT = "b509bcd"  # astra-ui-app HEAD before the Grid (Actual Values) change
EPS = 1e-9


def _js(page: Page, body: str, arg=None):
    return page.evaluate(f"async (arg) => {{ {body} }}", arg)


def _baseline_generator_source() -> str:
    try:
        return subprocess.run(
            ["git", "show", f"{PRE_FEATURE_COMMIT}:static/js/heatmap-generator.js"],
            cwd=APP_ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        pytest.skip(f"pre-feature commit {PRE_FEATURE_COMMIT} not available in this checkout")


def _load_baseline(page: Page) -> None:
    source = _baseline_generator_source()
    # Function scope keeps the baseline's top-level const/class from colliding with the current ones.
    page.evaluate("(src) => { (new Function(src + ';window.BaselineHG = HeatmapGenerator;'))(); }", source)


def _generator(page, base_url):
    open_generator(page, base_url)


def _layer(page) -> dict:
    layers = coverage_layers(page)
    assert len(layers) == 1, layers
    return layers[0]


def _to_grid_mode(page) -> dict:
    set_render_mode(page, "grid_actual")
    wait_committed(page, 1, "grid_actual")
    return _layer(page)


def _to_interpolated(page) -> dict:
    set_render_mode(page, "interpolated")
    wait_committed(page, 1, "interpolated")
    return _layer(page)


# =====================================================================================
# Geometry
# =====================================================================================


def test_a01_cell_centres_sit_on_actual_coordinates(page: Page, base_url: str):
    """A-01 — on a span that is NOT a multiple of the step, every cell centre is its point."""
    _generator(page, base_url)
    result = _js(
        page,
        """
      const grid = CG.pts(3, 4);
      const r = await CG.render({grid, bounds: CG.bnd(3, 4, {north: 11.3, east: 21.7})});
      const rb = r.renderBounds, W = r.rasterWidth, H = r.rasterHeight, errs = [];
      for (let c = 0; c < 4; c++) errs.push(Math.abs(rb.west + (c + 0.5) * r.sLon / W * (rb.east - rb.west) - grid[c].lon));
      for (let k = 0; k < 3; k++) errs.push(Math.abs(rb.north - (k + 0.5) * r.sLat / H * (rb.north - rb.south) - grid[(2 - k) * 4].lat));
      return {status: r.status, maxErr: Math.max(...errs)};""",
    )
    assert result["status"] == "ok"
    assert result["maxErr"] < EPS


def test_a02_displayed_extent_is_grid_extent_plus_half_a_step(page: Page, base_url: str):
    """A-02 — the Grid layer on the globe spans the points ± half the effective spacing."""
    grid = uniform_grid(2, 3, lat0=0.0, lon0=0.0, step=0.1)
    open_viewer(page, base_url, viewer_payload(grid, current_bounds(2, 3, lat0=0.0, lon0=0.0, step=0.1)))
    layer = _to_grid_mode(page)
    assert abs(layer["west"] - -0.05) < EPS and abs(layer["east"] - 0.25) < EPS
    assert abs(layer["south"] - -0.05) < EPS and abs(layer["north"] - 0.15) < EPS


def test_a03_single_row_cell_height_is_the_effective_latitude_spacing(page: Page, base_url: str):
    """A-03 — a single-row grid's cell height is the effective LATITUDE spacing."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const r = await CG.render({grid: CG.pts(1, 4, {latStep: 0.2, lonStep: 0.5}), bounds: CG.bnd(1, 4, {latStep: 0.2, lonStep: 0.5})});
      return {status: r.status, height: r.renderBounds.north - r.renderBounds.south, rows: r.rasterHeight, sLat: r.sLat};""",
    )
    assert r["status"] == "ok"
    assert abs(r["height"] - 0.2) < EPS  # not the span (0), not the longitude spacing (0.5)
    assert r["rows"] == r["sLat"]


def test_a04_single_column_cell_width_is_the_effective_longitude_spacing(page: Page, base_url: str):
    """A-04 — a single-column grid's cell width is the effective LONGITUDE spacing."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const r = await CG.render({grid: CG.pts(4, 1, {latStep: 0.5, lonStep: 0.3}), bounds: CG.bnd(4, 1, {latStep: 0.5, lonStep: 0.3})});
      return {status: r.status, width: r.renderBounds.east - r.renderBounds.west, cols: r.rasterWidth, sLon: r.sLon};""",
    )
    assert r["status"] == "ok"
    assert abs(r["width"] - 0.3) < EPS
    assert r["cols"] == r["sLon"]


def test_a05_both_modes_place_each_point_at_the_same_location(page: Page, base_url: str):
    """A-05 — Grid and Interpolated put each point at the same place, from the constructed layer rectangles."""
    grid = uniform_grid(3, 4)
    open_viewer(page, base_url, viewer_payload(grid, current_bounds(3, 4, north=11.3, east=21.7)))
    interp = _layer(page)
    gridl = _to_grid_mode(page)
    for c in range(4):
        lon = grid[c]["lon"]
        interp_lon = interp["west"] + c / 3 * (interp["east"] - interp["west"])  # point-aligned raster
        grid_lon = gridl["west"] + (c + 0.5) / 4 * (gridl["east"] - gridl["west"])  # cell-aligned raster
        assert abs(interp_lon - lon) < EPS and abs(grid_lon - lon) < EPS, (c, interp_lon, grid_lon, lon)
    for r in range(3):
        lat = grid[r * 4]["lat"]
        interp_lat = interp["south"] + r / 2 * (interp["north"] - interp["south"])
        grid_lat = gridl["south"] + (r + 0.5) / 3 * (gridl["north"] - gridl["south"])
        assert abs(interp_lat - lat) < EPS and abs(grid_lat - lat) < EPS, (r, interp_lat, grid_lat, lat)


def test_a06_raster_row_zero_is_the_northernmost_row_in_both_modes(page: Page, base_url: str):
    """A-06 — row 0 of the raster is the northernmost points, in both modes."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const value = (row) => [-120, -95, -60][row];
      const grid = CG.pts(3, 2, {value: (row) => value(row)});
      const out = {};
      for (const mode of ['grid_actual', 'interpolated']) {
        const res = await CG.render({grid, bounds: CG.bnd(3, 2), mode, supersample: 2});
        out[mode] = {top: CG.px(res.canvas, 0, 0), bottom: CG.px(res.canvas, 0, res.rasterHeight - 1)};
      }
      out.north = CG.roundTrip(CG.colour(-60)); out.south = CG.roundTrip(CG.colour(-120));
      return out;""",
    )
    for mode in ("grid_actual", "interpolated"):
        assert r[mode]["top"] == r["north"], mode
        assert r[mode]["bottom"] == r["south"], mode


# =====================================================================================
# Raster
# =====================================================================================


def test_a07_adjacent_cells_have_no_intermediate_colour(page: Page, base_url: str):
    """A-07 — between two very different cells, every pixel is one of the two source colours."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const res = await CG.render({grid: CG.pts(1, 2, {value: (row, col) => col ? -60 : -120}), bounds: CG.bnd(1, 2)});
      const a = CG.roundTrip(CG.colour(-120)), b = CG.roundTrip(CG.colour(-60)), d = CG.data(res.canvas);
      let other = 0, na = 0, nb = 0;
      for (let i = 0; i < d.length; i += 4) {
        const p = [d[i], d[i + 1], d[i + 2], d[i + 3]];
        if (CG.same(p, a)) na++; else if (CG.same(p, b)) nb++; else other++;
      }
      return {other, na, nb};""",
    )
    assert r["other"] == 0 and r["na"] > 0 and r["nb"] > 0


def test_a08_zoomed_out_grid_cells_minify_without_blending(page: Page, base_url: str):
    """A-08 — when a cell is smaller than a screen pixel, minification is NEAREST, so no blending."""
    open_viewer(page, base_url, viewer_payload(uniform_grid(3, 3), current_bounds(3, 3)))
    layer = _to_grid_mode(page)
    assert layer["min"] == layer["NEAREST"]


def test_a09_filters_are_nearest_in_grid_and_linear_in_interpolated(page: Page, base_url: str):
    """A-09 — the active layer reports NEAREST for both filters in Grid mode, LINEAR in Interpolated."""
    open_viewer(page, base_url, viewer_payload(uniform_grid(3, 3), current_bounds(3, 3)))
    interp = _layer(page)
    assert interp["mag"] == interp["LINEAR"] and interp["min"] == interp["LINEAR"]
    gridl = _to_grid_mode(page)
    assert gridl["mag"] == gridl["NEAREST"] and gridl["min"] == gridl["NEAREST"]
    back = _to_interpolated(page)
    assert back["mag"] == back["LINEAR"] and back["min"] == back["LINEAR"]


def test_a10_sentinel_renders_no_coverage_and_is_not_averaged(page: Page, base_url: str):
    """A-10 — a sentinel point renders the no-coverage colour and is not averaged with neighbours."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const res = await CG.render({grid: CG.pts(1, 3, {value: (row, col) => col === 1 ? -999 : -60}), bounds: CG.bnd(1, 3)});
      const S = res.sLon, grey = CG.roundTrip([128, 128, 128, 128]), valid = CG.roundTrip(CG.colour(-60));
      const bad = [];
      for (let x = 0; x < res.rasterWidth; x++) for (let y = 0; y < res.rasterHeight; y++) {
        const want = (x >= S && x < 2 * S) ? grey : valid;
        if (!CG.same(CG.px(res.canvas, x, y), want)) bad.push([x, y]);
      }
      return {bad: bad.length};""",
    )
    assert r["bad"] == 0


# =====================================================================================
# Clipping
# =====================================================================================


def test_a11_straddling_cell_is_opaque_inside_and_transparent_outside(page: Page, base_url: str):
    """A-11 — a cell cut by the boundary is opaque inside and fully transparent outside; no uniform intermediate alpha."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const res = await CG.render({grid: CG.pts(3, 3), bounds: CG.bnd(3, 3), boundary: CG.rect(19, 9, 20.63, 12)});
      const S = res.sLon, alphas = new Set();
      for (let x = S; x < 2 * S; x++) for (let y = S; y < 2 * S; y++) alphas.add(CG.px(res.canvas, x, y)[3]);
      return [...alphas].sort((a, b) => a - b);""",
    )
    assert r == [0, 179]


def test_a12_clipped_edge_is_within_ten_percent_of_a_cell(page: Page, base_url: str):
    """A-12 — the clipped edge lies within 10 % of a cell dimension of the true boundary, on each axis."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const grid = CG.pts(4, 4, {latStep: 1, lonStep: 1});
      const bounds = CG.bnd(4, 4, {latStep: 1, lonStep: 1});
      let worst = 0;
      const measureRows = (res, trueEdgeAt) => {         // edge crossed moving east along each pixel row
        const rb = res.renderBounds, W = res.rasterWidth, H = res.rasterHeight, d = CG.data(res.canvas);
        for (let y = 0; y < H; y++) {
          const lat = rb.north - (y + 0.5) / H * (rb.north - rb.south);
          let x = 0; while (x < W && d[(y * W + x) * 4 + 3] > 0) x++;
          const edge = rb.west + x / W * (rb.east - rb.west);
          worst = Math.max(worst, Math.abs(edge - trueEdgeAt(lat)) / 1.0);
        }
      };
      const measureCols = (res, trueEdgeAt) => {         // edge crossed moving north along each pixel column
        const rb = res.renderBounds, W = res.rasterWidth, H = res.rasterHeight, d = CG.data(res.canvas);
        for (let x = 0; x < W; x++) {
          const lon = rb.west + (x + 0.5) / W * (rb.east - rb.west);
          let y = H - 1; while (y >= 0 && d[(y * W + x) * 4 + 3] > 0) y--;
          const edge = rb.north - (y + 1) / H * (rb.north - rb.south);
          worst = Math.max(worst, Math.abs(edge - trueEdgeAt(lon)) / 1.0);
        }
      };
      for (let f = 0.05; f < 1; f += 0.1) {
        const xe = 20.5 + f;
        measureRows(await CG.render({grid, bounds, boundary: CG.rect(10, 5, xe, 15)}), () => xe);
        const ye = 10.5 + f;
        measureCols(await CG.render({grid, bounds, boundary: CG.rect(10, 5, 30, ye)}), () => ye);
      }
      // A diagonal edge from (20.5, 9.5) to (22.3, 13.5); inside is to its west.
      const diag = {type: 'Polygon', coordinates: [[[10, 9.5], [20.5, 9.5], [22.3, 13.5], [10, 13.5], [10, 9.5]]]};
      measureRows(await CG.render({grid, bounds, boundary: diag}), (lat) => 20.5 + (lat - 9.5) * 1.8 / 4);
      return {worst, S: HeatmapGenerator.gridSubdivision().sLon};""",
    )
    assert r["worst"] <= 0.10, r


def test_a13_cells_inside_a_polygon_hole_are_transparent(page: Page, base_url: str):
    """A-13 — rendering against a boundary with interior rings leaves cells inside a hole transparent."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const hole = [[21.5, 11.5], [22.5, 11.5], [22.5, 12.5], [21.5, 12.5], [21.5, 11.5]];
      const res = await CG.render({grid: CG.pts(5, 5, {latStep: 1, lonStep: 1}), bounds: CG.bnd(5, 5, {latStep: 1, lonStep: 1}),
                                   boundary: CG.rect(19, 9, 25, 15, [hole])});
      const S = res.sLon, alphas = (col, cellRow) => {
        const s = new Set();
        for (let x = col * S + 1; x < (col + 1) * S - 1; x++) for (let y = cellRow * S + 1; y < (cellRow + 1) * S - 1; y++)
          s.add(CG.px(res.canvas, x, y)[3]);
        return [...s];
      };
      return {hole: alphas(2, 2), ring: alphas(0, 0)};""",
    )
    assert r["hole"] == [0]
    assert r["ring"] == [179]


def test_a14_no_boundary_renders_the_full_edge_extended_rectangle(page: Page, base_url: str):
    """A-14 — with no boundary, the full rectangular grid renders at the edge-extended extent."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const res = await CG.render({grid: CG.pts(2, 3), bounds: CG.bnd(2, 3)});
      const d = CG.data(res.canvas); let transparent = 0;
      for (let i = 3; i < d.length; i += 4) if (d[i] !== 179) transparent++;
      return {rb: res.renderBounds, transparent, membership: res.insideBoundary};""",
    )
    assert r["rb"] == {"west": 19.75, "south": 9.75, "east": 21.25, "north": 10.75}
    assert r["transparent"] == 0 and r["membership"] is None


def test_a15_below_the_fidelity_floor_degrades_explicitly(page: Page, base_url: str):
    """A-15 — a grid that cannot meet the clipping tolerance degrades explicitly rather than rendering coarser."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const grid = CG.pts(40, 40), bounds = CG.bnd(40, 40), limits = {maxTextureSize: 100};
      const withBoundary = await CG.render({grid, bounds, limits, boundary: CG.rect(19, 9, 60, 60)});
      const without = await CG.render({grid, bounds, limits});
      return [withBoundary.status, withBoundary.reason, without.status];""",
    )
    assert r == ["degraded", "clip_fidelity_unavailable", "ok"]


# =====================================================================================
# Mode switching
# =====================================================================================


def test_a16_mode_switch_issues_no_coverage_requests(page: Page, base_url: str):
    """A-16 — switching modes issues zero requests to coverage/RF endpoints."""
    open_viewer(page, base_url, viewer_payload(uniform_grid(3, 3), current_bounds(3, 3)))
    seen: list[str] = []
    page.on("request", lambda req: seen.append(req.url))
    _to_grid_mode(page)
    _to_interpolated(page)
    _to_grid_mode(page)
    data_requests = [u for u in seen if not re.search(r"/(static|cesium)/", u)]
    assert data_requests == []


def test_a17_mode_switch_leaves_grid_data_and_timestep_unchanged(page: Page, base_url: str):
    """A-17 — grid data and the timestep index are byte-identical before and after a switch."""
    open_viewer(page, base_url, viewer_payload(uniform_grid(3, 3), current_bounds(3, 3)))
    before = render_state(page)
    step_before = page.inner_text("#timestep-display")
    _to_grid_mode(page)
    _to_interpolated(page)
    after = render_state(page)
    assert after["loadedGridJson"] == before["loadedGridJson"]
    assert after["loadedBoundsJson"] == before["loadedBoundsJson"]
    assert page.inner_text("#timestep-display") == step_before


def test_a18_switching_modes_changes_the_layer_rectangle(page: Page, base_url: str):
    """A-18 — with unchanged coverage bounds, switching modes changes the layer's geographic rectangle."""
    open_viewer(page, base_url, viewer_payload(uniform_grid(3, 3), current_bounds(3, 3)))
    interp = _layer(page)
    bounds_before = render_state(page)["loadedBoundsJson"]
    gridl = _to_grid_mode(page)
    assert render_state(page)["loadedBoundsJson"] == bounds_before
    assert (interp["west"], interp["east"], interp["south"], interp["north"]) != (
        gridl["west"],
        gridl["east"],
        gridl["south"],
        gridl["north"],
    )
    assert abs((gridl["east"] - gridl["west"]) - (interp["east"] - interp["west"]) - 0.5) < EPS  # one step wider


def _playback_payload():
    grids = {k: uniform_grid(3, 4, value=lambda r, c, k=k: -80.0 - 10 * k - r - c) for k in range(3)}
    bounds = current_bounds(3, 4)
    payload = viewer_payload(grids[0], bounds, epoch_iso="2026-01-01T00:00:00Z", step_s=60, num_timesteps=3)
    timesteps = {k: {"grid": grids[k], "bounds": bounds, "satellites": []} for k in range(3)}
    return payload, timesteps


def _show_timestep(page, k):
    page.evaluate(
        """(k) => {
        const v = window.__coverageViewer;
        v.clock.shouldAnimate = false;
        v.clock.currentTime = Cesium.JulianDate.addSeconds(Cesium.JulianDate.fromIso8601('2026-01-01T00:00:00Z'), k * 60 + 1, new Cesium.JulianDate());
        v.scene.requestRender();
    }""",
        k,
    )
    page.wait_for_function(
        "(v) => { const s = window.__coverageRenderState(); return s.committed.length === 1 && s.committed[0].firstValue === v; }",
        arg=-80.0 - 10 * k,
        timeout=30000,
    )


def test_a19_every_playback_frame_renders_in_grid_mode(page: Page, base_url: str):
    """A-19 — with Grid mode selected, every playback frame renders at Grid raster dimensions with NEAREST."""
    payload, timesteps = _playback_payload()
    open_viewer(page, base_url, payload, const_mode="synthetic", timesteps=timesteps)
    _to_grid_mode(page)
    S = page.evaluate("HeatmapGenerator.gridSubdivision().sLon")
    for k in (1, 2, 0):
        _show_timestep(page, k)
        state = render_state(page)
        layer = _layer(page)
        assert state["committed"][0]["mode"] == "grid_actual"
        assert (layer["width"], layer["height"]) == (4 * S, 3 * S)
        assert layer["mag"] == layer["NEAREST"] and layer["min"] == layer["NEAREST"]


def test_a20_live_refresh_keeps_grid_mode(page: Page, base_url: str):
    """A-20 — the same holds across a live-mode refresh cycle, on the refreshed data."""
    grid = uniform_grid(3, 4)
    fresh = uniform_grid(3, 4, value=lambda r, c: -91.0 - r - c)
    open_viewer(
        page,
        base_url,
        viewer_payload(grid, current_bounds(3, 4)),
        const_mode="live",
        refresh_sec=1,
        poll=lambda: {
            "grid": fresh,
            "bounds": current_bounds(3, 4),
            "points": [],
            "session_active": True,
            "elapsed_seconds": 1,
        },
    )
    _to_grid_mode(page)
    page.wait_for_function(
        "() => { const s = window.__coverageRenderState(); return s.committed.length === 1 && s.committed[0].firstValue === -91 && s.committed[0].mode === 'grid_actual'; }",
        timeout=30000,
    )
    S = page.evaluate("HeatmapGenerator.gridSubdivision().sLon")
    layer = _layer(page)
    assert (layer["width"], layer["height"]) == (4 * S, 3 * S)
    assert layer["mag"] == layer["NEAREST"] and layer["min"] == layer["NEAREST"]


def test_a21_in_flight_render_does_not_revert_a_mode_switch(page: Page, base_url: str):
    """A-21 — a mode switch during an in-flight asynchronous render is not reverted when it completes."""
    rows = cols = 300  # large enough for the Grid raster to take an asynchronous route
    open_viewer(
        page, base_url, viewer_payload(uniform_grid(rows, cols, step=0.01), current_bounds(rows, cols, step=0.01))
    )
    page.evaluate("""() => {
        document.querySelector("input[name='render_mode'][value='grid_actual']").click();
        document.querySelector("input[name='render_mode'][value='interpolated']").click();
    }""")
    page.wait_for_function("() => !HeatmapGenerator._workerBusy", timeout=60000)
    page.wait_for_timeout(1500)
    state = render_state(page)
    layer = _layer(page)
    assert state["renderMode"] == "interpolated"
    assert [c["mode"] for c in state["committed"]] == ["interpolated"]
    assert layer["mag"] == layer["LINEAR"]


def test_a22_round_trip_restores_interpolated_rendering(page: Page, base_url: str):
    """A-22 — back in Interpolated: smooth raster, LINEAR filtering and the un-extended extent."""
    grid = uniform_grid(3, 4)
    open_viewer(page, base_url, viewer_payload(grid, current_bounds(3, 4, north=11.3, east=21.7)))
    _to_grid_mode(page)
    layer = _to_interpolated(page)
    assert layer["mag"] == layer["LINEAR"] and layer["min"] == layer["LINEAR"]
    assert (layer["west"], layer["east"]) == pytest.approx((20.0, 21.5), abs=EPS)
    assert (layer["south"], layer["north"]) == pytest.approx((10.0, 11.0), abs=EPS)
    assert (layer["width"], layer["height"]) == (3 * 2 + 1, 2 * 2 + 1)  # point-aligned, HEATMAP_SUPERSAMPLE 2


def test_a23_every_metric_renders_in_grid_mode_without_errors(page: Page, base_url: str):
    """A-23 — every metric the viewer offers renders in Grid mode, no console errors, legend follows the metric."""
    problems: list[str] = []
    page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
    page.on(
        "console",
        lambda m: (
            problems.append(f"console: {m.text}")
            if m.type == "error"
            and re.search(r"HeatmapGenerator|coverage|render|commitLayer|TypeError|ReferenceError", m.text)
            else None
        ),
    )
    grid = uniform_grid(3, 3, extra=lambda r, c: {"cinr_db": 5.0 + r + c})
    payload = viewer_payload(grid, current_bounds(3, 3), multibeam_config={"cinr_floor_db": -5, "beams": []})
    open_viewer(page, base_url, payload, multibeam=True)
    _to_grid_mode(page)
    offered = page.eval_on_selector_all("input[name='display_mode']", "els => els.map((e) => e.value)")
    labels = {}
    for metric in offered:
        page.locator(f"input[name='display_mode'][value='{metric}']").check()
        page.wait_for_function("(m) => window.__coverageRenderState().displayMode === m", arg=metric)
        wait_committed(page, 1, "grid_actual")
        assert render_state(page)["committed"][0]["status"] == "ok", metric
        labels[metric] = page.inner_text("#legend-label")
    assert set(offered) == {"cinr", "rx"}
    assert labels == {"cinr": "CINR (dB)", "rx": "Rx (dBm)"}
    assert problems == []


def test_a24_a_new_run_starts_in_interpolated_mode(page: Page, base_url: str):
    """A-24 — a new run starts in Interpolated mode."""
    open_viewer(page, base_url, viewer_payload(uniform_grid(3, 3), current_bounds(3, 3)))
    assert page.is_checked("input[name='render_mode'][value='interpolated']")
    assert render_state(page)["renderMode"] == "interpolated"
    layer = _layer(page)
    assert layer["mag"] == layer["LINEAR"]


# =====================================================================================
# Edge cases and selection
# =====================================================================================


def test_a25_never_computed_is_transparent_and_sentinel_is_grey(page: Page, base_url: str):
    """A-25 — in a truncated grid, never-computed positions are transparent and sentinels grey, distinguishably."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const grid = CG.pts(3, 3, {value: (row, col) => (row === 1 && col === 1) ? -999 : -70}).slice(0, 7);
      const res = await CG.render({grid, bounds: CG.bnd(3, 3)});
      const S = res.sLon, mid = (col, cellRow) => CG.px(res.canvas, col * S + (S >> 1), cellRow * S + (S >> 1));
      return {neverComputed: mid(2, 0), sentinel: mid(1, 1), valid: mid(0, 0), grey: CG.roundTrip([128, 128, 128, 128])};""",
    )
    assert r["neverComputed"][3] == 0
    assert r["sentinel"] == r["grey"]
    assert r["valid"][3] == 179 and r["neverComputed"] != r["sentinel"]


def _cell_payload(rows=3, cols=4, **kw):
    grid = uniform_grid(rows, cols, value=lambda r, c: -75.0 - 3 * r - c)
    return grid, viewer_payload(grid, current_bounds(rows, cols), **kw)


def test_a26_cell_centre_reports_its_point_in_its_raster_colour(page: Page, base_url: str):
    """A-26 — clicking a cell centre reports that cell's point, whose colour is that cell's colour in the source raster."""
    grid, payload = _cell_payload()
    open_viewer(page, base_url, payload)
    _to_grid_mode(page)
    sel = select_at(page, 10.5, 21.0)  # cell (row 1, col 2)
    assert sel["kind"] == "point" and sel["index"] == 1 * 4 + 2
    value = grid[6]["rx"]
    assert "Lat: 10.5000, Lon: 21.0000" in sel["text"] and f"Rx Power: {value:.2f} dBm" in sel["text"]
    colours = page.evaluate(
        """([v]) => {
        const v2 = window.__coverageViewer, S = HeatmapGenerator.gridSubdivision().sLon;
        let canvas = null;
        for (let i = 0; i < v2.imageryLayers.length; i++) {
          const p = v2.imageryLayers.get(i).imageryProvider;
          if (p instanceof CanvasImageryProvider) canvas = p._canvas;
        }
        const x = Math.floor(2.5 * S), y = Math.floor(1.5 * S);   // raster row 1 is latitude row 1 of 3
        const px = Array.from(canvas.getContext('2d').getImageData(x, y, 1, 1).data);
        const c = HeatmapGenerator.receivedPowerToRgba(v, -130, -60);
        const t = document.createElement('canvas'); t.width = t.height = 1; const tc = t.getContext('2d');
        const d = tc.createImageData(1, 1); d.data.set([c.r, c.g, c.b, c.a]); tc.putImageData(d, 0, 0);
        return {px, expected: Array.from(tc.getImageData(0, 0, 1, 1).data)};
    }""",
        [value],
    )
    assert colours["px"] == colours["expected"]


def test_a27_clicks_near_a_cell_edge_stay_in_the_cell_in_both_modes(page: Page, base_url: str):
    """A-27 — clicking near, but inside, each cell edge reports the same grid point, in both modes."""
    grid, payload = _cell_payload()
    open_viewer(page, base_url, payload)
    for mode in ("grid_actual", "interpolated"):
        _to_grid_mode(page) if mode == "grid_actual" else _to_interpolated(page)
        for index, point in enumerate(grid):
            for dlat, dlon in ((0.24, 0.24), (-0.24, 0.24), (0.24, -0.24), (-0.24, -0.24)):
                sel = select_at(page, point["lat"] + dlat, point["lon"] + dlon)
                assert sel["kind"] == "point" and sel["index"] == index, (mode, index, dlat, dlon, sel)

    # Plan §3.8 margin branch: with a boundary, Interpolated clicks just beyond
    # the first/last displayed grid point but still within the half-cell gate
    # use the resolved grid point's own mask texel.
    boundary = {"type": "Polygon", "coordinates": [[[19.7, 9.7], [21.9, 9.7], [21.9, 11.3], [19.7, 11.3], [19.7, 9.7]]]}
    open_viewer(page, base_url, viewer_payload(grid, current_bounds(3, 4), boundary))
    _to_interpolated(page)
    west_margin = select_at(page, 10.5, 19.76)
    east_margin = select_at(page, 10.5, 21.74)
    assert west_margin["kind"] == "point" and west_margin["index"] == 4, west_margin
    assert east_margin["kind"] == "point" and east_margin["index"] == 7, east_margin


def test_a28_boundary_clipped_part_of_a_cell_reports_nothing_in_both_modes(page: Page, base_url: str):
    """A-28 — clicking the boundary-clipped part of a cell reports nothing, in both modes."""
    grid = uniform_grid(3, 3)
    boundary = {"type": "Polygon", "coordinates": [[[19, 9], [20.63, 9], [20.63, 12], [19, 12], [19, 9]]]}
    open_viewer(page, base_url, viewer_payload(grid, current_bounds(3, 3), boundary))
    for mode in ("interpolated", "grid_actual"):
        _to_grid_mode(page) if mode == "grid_actual" else _to_interpolated(page)
        assert select_at(page, 10.5, 20.72)["kind"] == "none", mode  # cell of lon 20.5, east of the cut
        kept = select_at(page, 10.5, 20.55)
        assert kept["kind"] == "point" and kept["index"] == 4, mode
        assert page.evaluate("document.getElementById('click-info').style.display") == "block"
        select_at(page, 10.5, 20.72)
        assert page.evaluate("document.getElementById('click-info').style.display") == "none"


def test_a29_polygon_hole_reports_nothing_in_both_modes(page: Page, base_url: str):
    """A-29 — clicking inside a polygon hole reports nothing, in both modes."""
    grid = uniform_grid(5, 5, step=1.0)
    hole = [[21.5, 11.5], [22.5, 11.5], [22.5, 12.5], [21.5, 12.5], [21.5, 11.5]]
    boundary = {"type": "Polygon", "coordinates": [[[19, 9], [25, 9], [25, 15], [19, 15], [19, 9]], hole]}
    open_viewer(page, base_url, viewer_payload(grid, current_bounds(5, 5, step=1.0), boundary))
    for mode in ("interpolated", "grid_actual"):
        _to_grid_mode(page) if mode == "grid_actual" else _to_interpolated(page)
        assert select_at(page, 12.0, 22.0)["kind"] == "none", mode
        assert select_at(page, 10.0, 20.0)["kind"] == "point", mode


def test_a30_no_data_position_reports_no_result_available(page: Page, base_url: str):
    """A-30 — clicking a no-data position reports "no result available", not "no coverage" and not a neighbour."""
    grid = uniform_grid(3, 3)[:7]
    open_viewer(page, base_url, viewer_payload(grid, current_bounds(3, 3)))
    for mode in ("interpolated", "grid_actual"):
        _to_grid_mode(page) if mode == "grid_actual" else _to_interpolated(page)
        # Index 7 is the FIRST never-computed position (the payload holds indices 0-6), index 8 the last.
        for lat, lon in ((11.0, 20.5), (11.0, 21.0)):
            sel = select_at(page, lat, lon)
            assert sel["kind"] == "no_data", (mode, lat, lon)
            assert "No result available" in sel["text"]
            assert "No coverage" not in sel["text"] and "Rx Power" not in sel["text"]
        assert select_at(page, 11.0, 20.0)["kind"] == "point", mode  # index 6: the last computed one


def test_a31_interpolated_raster_is_byte_identical_to_the_pre_change_baseline(page: Page, base_url: str):
    """A-31 — with no boundary, Interpolated raster output is byte-identical to the pre-change renderer."""
    _generator(page, base_url)
    _load_baseline(page)
    r = _js(
        page,
        """
      const grid = CG.pts(5, 7, {value: (row, col) => (row * 7 + col) % 6 === 0 ? -999 : -130 + 9 * row + 5 * col}).slice(0, 33);
      const bounds = CG.bnd(5, 7, {north: 12.3, east: 23.4});
      const cf = (v) => HeatmapGenerator.receivedPowerToRgba(v, -130, -60);
      const out = [];
      for (const S of [2, 4]) {                          // single-region and multi-polygon supersampling
        const base = BaselineHG.generate(grid, bounds, S, null, null, cf);
        const baseData = Array.from(CG.data(base));
        const now = await CG.render({grid, bounds, mode: 'interpolated', supersample: S, colorFunc: cf});
        out.push({S, same: CG.same(baseData, Array.from(CG.data(now.canvas))), w: [base.width, now.rasterWidth]});
      }
      return out;""",
    )
    for entry in r:
        assert entry["same"], entry


def test_a32_existing_suites_are_unchanged(page: Page, base_url: str):
    """A-32 — unrelated heatmap/TLE suites stay unchanged.

    Phase 3 updates the RF-schema/clutter-mode contract and the country-preset
    picker, so those coverage suites may carry targeted compatibility edits.
    This guard still proves the unrelated suites were not edited to pass.
    """
    suites = [
        "tests/e2e/test_heatmap_scale.py",
        "tests/e2e/test_tle_reproducibility.py",
    ]
    _baseline_generator_source()  # skips if the pre-feature commit is unavailable
    assert all((APP_ROOT / suite).is_file() for suite in suites), suites
    diff = subprocess.run(
        ["git", "diff", "--name-only", PRE_FEATURE_COMMIT, "--", *suites],
        cwd=APP_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert diff == []


def test_a33_metadata_bearing_degenerate_shapes_render_in_both_modes(page: Page, base_url: str):
    """A-33 — 1×N, N×1, 2×N, N×2 and 1×1 grids with spacing metadata render in both modes within the texture limit."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const out = [];
      for (const [rows, cols] of [[1, 4], [4, 1], [2, 4], [4, 2], [1, 1]])
        for (const mode of ['grid_actual', 'interpolated']) {
          const res = await CG.render({grid: CG.pts(rows, cols), bounds: CG.bnd(rows, cols), mode, limits: {maxTextureSize: 4096}});
          out.push([rows, cols, mode, res.status, Math.max(res.rasterWidth, res.rasterHeight) <= 4096]);
        }
      return out;""",
    )
    for rows, cols, mode, status, within in r:
        assert status == "ok" and within, (rows, cols, mode, status)


def test_a34_one_by_one_renders_one_correctly_sized_cell(page: Page, base_url: str):
    """A-34 — a 1×1 grid with metadata renders one cell of the effective size; a legacy 1×1 is unrenderable in Grid."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const good = await CG.render({grid: CG.pts(1, 1), bounds: CG.bnd(1, 1)});
      const legacy = await CG.render({grid: CG.pts(1, 1), bounds: {west: 19, south: 9, east: 21, north: 11, latSteps: 1, lonSteps: 1}});
      return {rb: good.renderBounds, w: good.rasterWidth, h: good.rasterHeight, S: good.sLon,
              legacy: [legacy.status, legacy.reason, legacy.canvas === undefined]};""",
    )
    assert r["rb"] == {"west": 19.75, "south": 9.75, "east": 20.25, "north": 10.25}
    assert r["w"] == r["h"] == r["S"]
    assert r["legacy"] == ["degraded", "spacing_unresolvable", True]


def test_a35_extended_extent_across_the_antimeridian_renders_nothing_and_reports(page: Page, base_url: str):
    """A-35 — a Grid extent crossing ±180° is detected before rectangle construction; nothing is rendered."""
    grid = uniform_grid(2, 3, lon0=179.0)
    open_viewer(page, base_url, viewer_payload(grid, current_bounds(2, 3, lon0=179.0)))
    assert len(coverage_layers(page)) == 1  # Interpolated is legal here
    set_render_mode(page, "grid_actual")
    page.wait_for_function("() => window.__coverageRenderState().notice !== ''")
    assert coverage_layers(page) == []  # the Interpolated layer is not left under a Grid label
    state = render_state(page)
    assert state["committed"] == [] and "antimeridian" in state["notice"]


def test_a36_polar_row_is_clipped_and_every_other_row_is_full_height(page: Page, base_url: str):
    """A-36 — a grid crossing ±90° has its polar row clipped; every other row is exactly full height."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const grid = CG.pts(3, 2, {lat0: 88.5, latStep: 0.75});
      const res = await CG.render({grid, bounds: CG.bnd(3, 2, {lat0: 88.5, latStep: 0.75, north: 90})});
      return {status: res.status, rb: res.renderBounds, H: res.rasterHeight, S: res.sLat};""",
    )
    assert r["status"] == "ok"
    assert r["rb"]["north"] <= 90
    assert r["H"] < 3 * r["S"]  # the polar row was cropped
    assert abs((r["rb"]["north"] - r["rb"]["south"]) / r["H"] - 0.75 / r["S"]) < 1e-12  # uniform rows


def test_a37_every_rf_value_carries_two_decimals(page: Page, base_url: str):
    """A-37 — every RF value in the panel has 2 decimals; values differing in the 2nd decimal read differently."""
    grid = uniform_grid(
        2,
        2,
        extra=lambda r, c: {
            "sat_id": "S1",
            "cn_db": 12.346,
            "eb_n0_db": 7.891,
            "atm_total_db": 0.456,
            "polarization_loss_db": 0.789,
            "elevation_deg": 45.6,
        },
    )
    grid[0]["rx"], grid[1]["rx"] = -80.12, -80.13
    open_viewer(page, base_url, viewer_payload(grid, current_bounds(2, 2)))
    first = select_at(page, 10.0, 20.0)["text"]
    second = select_at(page, 10.0, 20.5)["text"]
    for fragment in (
        "Rx Power: -80.12 dBm",
        "C/N: 12.35 dB",
        "Eb/N0: 7.89 dB",
        "Atmospheric: 0.46 dB",
        "Polarization Loss: 0.79 dB",
    ):
        assert fragment in first, (fragment, first)
    assert "Rx Power: -80.13 dBm" in second
    rf_numbers = re.findall(r"(-?\d+(?:\.\d+)?) dBm?\b", first)
    assert rf_numbers and all(re.fullmatch(r"-?\d+\.\d{2}", n) for n in rf_numbers), rf_numbers


def test_a37_multibeam_panel_carries_two_decimals(page: Page, base_url: str):
    """A-37 — the multibeam panel's carrier, interference, noise and CINR carry 2 decimals too."""
    grid = uniform_grid(
        2,
        2,
        extra=lambda r, c: {"cinr_db": 9.876, "rx": -90.111, "i_dbm": -101.222, "n_dbm": -110.333, "cn_db": 20.444},
    )
    open_viewer(
        page,
        base_url,
        viewer_payload(grid, current_bounds(2, 2), multibeam_config={"cinr_floor_db": -5, "beams": []}),
        multibeam=True,
    )
    text = select_at(page, 10.0, 20.0)["text"]
    for fragment in (
        "CINR: 9.88 dB",
        "C (carrier): -90.11 dBm",
        "I (interference): -101.22 dBm",
        "N (noise): -110.33 dBm",
        "C/N: 20.44 dB",
    ):
        assert fragment in text, (fragment, text)
    # The browser grid has no c_dbm (spec of 20 Nov 2026): the carrier is the point's rx,
    # shown once as "C (carrier)".
    assert "Rx Power" not in text


def test_a38_render_mode_is_never_saved_and_a_reopen_starts_interpolated(page: Page, base_url: str):
    """A-38 — Grid mode is viewer-only state: nothing carries it to the server, and reopening lands in Interpolated.

    The project-save half (the saved JSON has no render-mode field) is
    tests/e2e/test_project_persistence.py::test_coverage_project_save_does_not_persist_render_mode.
    """
    payload = viewer_payload(uniform_grid(3, 3), current_bounds(3, 3))
    open_viewer(page, base_url, payload)
    sent: list[str] = []
    page.on("request", lambda req: sent.append(f"{req.url} {req.post_data or ''}"))
    _to_grid_mode(page)
    assert not [s for s in sent if re.search(r"render_?mode|grid_actual", s, re.I)]
    page.reload()
    page.wait_for_function("typeof window.__coverageRenderState === 'function'")
    wait_committed(page, 1)
    assert page.is_checked("input[name='render_mode'][value='interpolated']")
    assert render_state(page)["committed"][0]["mode"] == "interpolated"


def test_a39_grid_offers_exactly_the_interpolated_metric_set(page: Page, base_url: str):
    """A-39 — the Grid metric selector offers exactly the Interpolated set, and no PFD entry in either."""
    open_viewer(page, base_url, viewer_payload(uniform_grid(3, 3), current_bounds(3, 3)))

    def metrics():
        return sorted(page.eval_on_selector_all("input[name='display_mode']", "els => els.map((e) => e.value)"))

    interp = metrics()
    _to_grid_mode(page)
    assert metrics() == interp
    assert not [m for m in interp if "pfd" in m]


def test_a40_hole_fixture_differs_from_baseline_only_in_the_holes(page: Page, base_url: str):
    """A-40 — on an exact-multiple axis with interior rings, Interpolated output differs from the
    pre-change renderer in the holes only (which are excluded), and the no-boundary fixture is untouched.

    Holes were already excluded before this feature (the pre-feature renderer fills 'evenodd'),
    so the admitted difference is empty and the holes must be transparent in both.
    """
    _generator(page, base_url)
    _load_baseline(page)
    r = _js(
        page,
        """
      const grid = CG.pts(5, 5, {latStep: 1, lonStep: 1});
      const bounds = CG.bnd(5, 5, {latStep: 1, lonStep: 1});      // exact multiple: advertised == actual
      const hole = [[21.4, 11.4], [22.6, 11.4], [22.6, 12.6], [21.4, 12.6], [21.4, 11.4]];
      const boundary = {type: 'FeatureCollection', features: [{type: 'Feature', geometry: CG.rect(19.5, 9.5, 24.5, 14.5, [hole])}]};
      const cf = (v) => HeatmapGenerator.receivedPowerToRgba(v, -130, -60);
      const base = Array.from(CG.data(BaselineHG.generate(grid, bounds, 2, boundary, null, cf)));
      const now = await CG.render({grid, bounds, mode: 'interpolated', supersample: 2, colorFunc: cf, boundary});
      const d = Array.from(CG.data(now.canvas)), W = now.rasterWidth;
      let outsideHoleDiffs = 0;
      for (let i = 0; i < d.length; i += 4) {
        const x = (i / 4) % W, y = Math.floor(i / 4 / W);
        const lon = 20 + x / 2, lat = 14 - y / 2;
        const inHole = lon > 21.3 && lon < 22.7 && lat > 11.3 && lat < 12.7;
        if (!inHole && [0, 1, 2, 3].some((k) => d[i + k] !== base[i + k])) outsideHoleDiffs++;
      }
      return {outsideHoleDiffs, holeCentre: CG.px(now.canvas, 4, 4)[3]};""",
    )
    assert r["outsideHoleDiffs"] == 0
    assert r["holeCentre"] == 0


def test_a41_interpolated_rectangle_and_click_agree_with_the_rendered_colour(page: Page, base_url: str):
    """A-41 — the Interpolated rectangle runs first-to-last actual point, and at each point the
    reported value matches the rendered colour exactly."""
    grid = uniform_grid(3, 4, value=lambda r, c: -120.0 + 11 * r + 7 * c)
    open_viewer(page, base_url, viewer_payload(grid, current_bounds(3, 4, north=11.3, east=21.7)))
    layer = _layer(page)
    assert (layer["west"], layer["east"], layer["south"], layer["north"]) == pytest.approx(
        (20.0, 21.5, 10.0, 11.0), abs=EPS
    )
    for index, point in enumerate(grid):
        sel = select_at(page, point["lat"], point["lon"])
        assert sel["kind"] == "point" and sel["index"] == index
        assert f"Rx Power: {point['rx']:.2f} dBm" in sel["text"]
        r, c = divmod(index, 4)
        same = page.evaluate(
            """([x, y, v]) => {
            const v2 = window.__coverageViewer; let canvas = null;
            for (let i = 0; i < v2.imageryLayers.length; i++) {
              const p = v2.imageryLayers.get(i).imageryProvider; if (p instanceof CanvasImageryProvider) canvas = p._canvas;
            }
            const px = Array.from(canvas.getContext('2d').getImageData(x, y, 1, 1).data);
            const c = HeatmapGenerator.receivedPowerToRgba(v, -130, -60);
            const t = document.createElement('canvas'); t.width = t.height = 1; const tc = t.getContext('2d');
            const d = tc.createImageData(1, 1); d.data.set([c.r, c.g, c.b, c.a]); tc.putImageData(d, 0, 0);
            const want = Array.from(tc.getImageData(0, 0, 1, 1).data);
            return px.every((value, k) => value === want[k]);
        }""",
            [c * 2, (2 - r) * 2, point["rx"]],
        )
        assert same, index


def test_a42_gross_aoi_leaves_interpolated_unchanged_and_grid_declines(page: Page, base_url: str):
    """A-42 — an AOI already outside the valid range: Interpolated as before (no new report); Grid declines and reports."""
    grid = uniform_grid(2, 2, lat0=89.5, step=1.0)  # the northern row sits at 90.5
    open_viewer(page, base_url, viewer_payload(grid, current_bounds(2, 2, lat0=89.5, step=1.0, north=91.0)))
    state = render_state(page)
    assert state["committed"][0]["status"] == "compatibility" and state["notice"] == ""
    set_render_mode(page, "grid_actual")
    page.wait_for_function("() => window.__coverageRenderState().notice !== ''")
    state = render_state(page)
    assert state["committed"] == [] and coverage_layers(page) == []
    assert "gross aoi" in state["notice"]


def test_a43_degenerate_interpolated_layer_is_visible_and_placed_like_grid(page: Page, base_url: str):
    """A-43 — 1×N, N×1 and 1×1 Interpolated layers have non-zero area and place the point like Grid mode."""
    for rows, cols in ((1, 3), (3, 1), (1, 1)):
        grid = uniform_grid(rows, cols, lat_step=0.2, lon_step=0.3)
        open_viewer(page, base_url, viewer_payload(grid, current_bounds(rows, cols, lat_step=0.2, lon_step=0.3)))
        interp = _layer(page)
        assert interp["east"] > interp["west"] and interp["north"] > interp["south"], (rows, cols)
        gridl = _to_grid_mode(page)
        if rows == 1:
            assert abs((interp["north"] + interp["south"]) / 2 - grid[0]["lat"]) < EPS
            assert abs((gridl["north"] + gridl["south"]) / 2 - grid[0]["lat"]) < EPS
        if cols == 1:
            assert abs((interp["east"] + interp["west"]) / 2 - grid[0]["lon"]) < EPS
            assert abs((gridl["east"] + gridl["west"]) / 2 - grid[0]["lon"]) < EPS


def test_a44_masked_boundary_edge_is_where_grid_puts_it(page: Page, base_url: str):
    """A-44 — on a masked non-exact-multiple fixture, the Interpolated boundary edge falls where
    Grid's does, and the mask agrees with the raster it masks."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const grid = CG.pts(3, 4), bounds = CG.bnd(3, 4, {north: 11.3, east: 21.95});
      const E = 21.3, boundary = CG.rect(19, 9, E, 12);
      const g = await CG.render({grid, bounds, boundary});
      let gd = CG.data(g.canvas), W = g.rasterWidth, y = Math.floor(g.rasterHeight / 2), x = 0;
      while (x < W && gd[(y * W + x) * 4 + 3] > 0) x++;
      const gridEdge = g.renderBounds.west + x / W * (g.renderBounds.east - g.renderBounds.west);
      // A fine Interpolated raster: the criterion is about WHICH axis the mask is anchored on,
      // so resolution is chosen to separate right anchoring from the advertised-extent one.
      const S = 8;
      const i = await CG.render({grid, bounds, boundary, mode: 'interpolated', supersample: S});
      const id = CG.data(i.canvas), IW = i.rasterWidth, iy = 1 * S, span = i.renderBounds.east - i.renderBounds.west;
      let ix = 0;
      while (ix < IW && id[(iy * IW + ix) * 4 + 3] >= 90) ix++;
      // GA-026 keeps the legacy point-aligned mapping: canvas x = (lon - west) / span * (W - 1),
      // so pixel k's mask footprint is [x_k, x_k + d). The first pixel under 50 % coverage
      // puts the edge within d/2 of x_k itself.
      const d = span / (IW - 1), interpEdge = i.renderBounds.west + ix * d;
      // The mask agrees with the raster it masks: every node west of E inside, east of it outside.
      let disagree = 0;
      for (let c = 0; c < 4; c++) {
        const inside = i.insideBoundary[iy * IW + c * S] === 1;
        if (inside !== (20 + 0.5 * c < E)) disagree++;
      }
      return {gridEdge, interpEdge, halfPixel: d / 2, disagree};""",
    )
    assert abs(r["gridEdge"] - 21.3) <= 0.05  # Grid: within 10 % of a 0.5° cell
    # Same geographic position, to the two renderers' resolutions. Anchoring the mask on the
    # advertised extent (east 21.95, not 21.5) would put it about 0.3° west.
    assert abs(r["interpEdge"] - r["gridEdge"]) <= r["halfPixel"] + 0.05 + 1e-9
    assert r["disagree"] == 0


def test_a45_interpolated_selection_uses_the_effective_cell(page: Page, base_url: str):
    """A-45 — Interpolated clicks gate on the effective cell: coarse grids resolve beyond the old 0.5 deg²
    gate, fine grids stop reporting far outside, and unresolvable legacy payloads keep the old threshold."""
    coarse = uniform_grid(3, 3, step=2.0)
    open_viewer(page, base_url, viewer_payload(coarse, current_bounds(3, 3, step=2.0)))
    assert select_at(page, 12.9, 22.9)["kind"] == "point"  # d² = 1.62

    fine = uniform_grid(3, 3, step=0.1)
    open_viewer(page, base_url, viewer_payload(fine, current_bounds(3, 3, step=0.1)))
    assert select_at(page, 10.1, 20.5)["kind"] == "none"  # 0.3° east of the grid, d² = 0.09

    legacy = [{"lat": 10.0, "lon": 20.0, "rx": -80.0}]
    open_viewer(
        page,
        base_url,
        viewer_payload(legacy, {"west": 19.5, "south": 9.5, "east": 20.5, "north": 10.5, "latSteps": 1, "lonSteps": 1}),
    )
    assert render_state(page)["committed"][0]["status"] == "compatibility"
    assert select_at(page, 10.5, 20.3)["kind"] == "point"  # d² = 0.34 < 0.5
    assert select_at(page, 10.6, 20.6)["kind"] == "none"  # d² = 0.72


def test_a46_interpolated_membership_is_the_displayed_masks_decision(page: Page, base_url: str):
    """A-46 — Interpolated membership comes from the same boundary operation as the displayed mask:
    alpha 127 is outside, 128 inside, and a click between texel centres uses the nearer texel."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      // (1) Same operation: membership is exactly the rasterised mask at alpha >= 128, and the
      //     displayed alpha is the raster alpha scaled by that mask.
      const boundary = {type: 'Polygon', coordinates: [[[20.1, 10.1], [21.3, 10.2], [21.0, 11.0], [20.2, 10.9], [20.1, 10.1]]]};
      const res = await CG.render({grid: CG.pts(3, 4), bounds: CG.bnd(3, 4), mode: 'interpolated', supersample: 4, boundary});
      const fc = {type: 'FeatureCollection', features: [{type: 'Feature', geometry: boundary}]};
      const mask = HeatmapGenerator._rasteriseBoundaryMask(fc, res.renderBounds, res.rasterWidth, res.rasterHeight, 'point');
      const m = CG.data(mask), shown = CG.data(res.canvas);
      let membershipMismatch = 0, displayMismatch = 0;
      for (let i = 0; i < res.insideBoundary.length; i++) {
        if (res.insideBoundary[i] !== (m[i * 4 + 3] >= 128 ? 1 : 0)) membershipMismatch++;
        if (Math.abs(shown[i * 4 + 3] - Math.round(179 * m[i * 4 + 3] / 255)) > 1) displayMismatch++;
      }
      // (2) The threshold.
      const t = document.createElement('canvas'); t.width = 2; t.height = 1;
      const tc = t.getContext('2d'), d = tc.createImageData(2, 1);
      d.data.set([255, 255, 255, 127, 255, 255, 255, 128]); tc.putImageData(d, 0, 0);
      const threshold = Array.from(HeatmapGenerator._membershipFromMask(t));
      // (3) Nearer texel to the CURSOR, not the sample's texel: texels at lon 0, .5, 1, 1.5, 2.
      const grid = [{lat: 0, lon: 0, rx: -80}, {lat: 0, lon: 1, rx: -81}, {lat: 0, lon: 2, rx: -82}];
      const crafted = {status: 'ok', renderBounds: {west: 0, east: 2, south: -0.5, north: 0.5},
        insideBoundary: new Uint8Array([1, 0, 1, 1, 1]), rasterWidth: 5, rasterHeight: 1,
        selection: {kind: 'interpolated', registration: 'registered', dims: {latSteps: 1, lonSteps: 3}, gridLength: 3,
                    lat1d: null, lon1d: null, firstLat: 0, firstLon: 0, latStep: 1, lonStep: 1, supersample: 2}};
      const near = [0.2, 0.6, 0.9].map((lon) => HeatmapGenerator.resolveSelection(crafted, grid, 0, lon).kind);
      return {membershipMismatch, displayMismatch, threshold, near};""",
    )
    assert r["membershipMismatch"] == 0 and r["displayMismatch"] == 0
    assert r["threshold"] == [0, 1]
    # 0.2 -> texel 0 (inside); 0.6 -> texel 1 (outside) although its sample (lon 1) has texel 2 inside;
    # 0.9 -> texel 2 (inside).
    assert r["near"] == ["point", "none", "point"]


def test_a47_unresolvable_legacy_degenerate_payload_compatibility(page: Page, base_url: str):
    """A-47 — a metadata-free 1×1: Interpolated renders on the advertised extent without a visible error;
    Grid declines with a report."""
    legacy = [{"lat": 10.0, "lon": 20.0, "rx": -80.0}]
    open_viewer(
        page,
        base_url,
        viewer_payload(legacy, {"west": 19.5, "south": 9.5, "east": 20.5, "north": 10.5, "latSteps": 1, "lonSteps": 1}),
    )
    state = render_state(page)
    assert state["committed"][0]["status"] == "compatibility" and state["notice"] == ""
    assert state["committed"][0]["renderBounds"] == {"west": 19.5, "south": 9.5, "east": 20.5, "north": 10.5}
    set_render_mode(page, "grid_actual")
    page.wait_for_function("() => window.__coverageRenderState().notice !== ''")
    state = render_state(page)
    assert state["committed"] == [] and "spacing unresolvable" in state["notice"]


def test_a48_invalid_ordering_decides_membership_on_storage_position(page: Page, base_url: str):
    """A-48 — with invalid geographic ordering, an Interpolated click resolves to the nearest sample and
    decides membership on that sample's storage position."""
    grid = uniform_grid(3, 3, step=1.0, value=lambda r, c: -70.0 - 3 * r - c)
    grid[0], grid[8] = grid[8], grid[0]  # storage 0 now holds geo (12, 22); storage 8 holds geo (10, 20)
    boundary = {"type": "Polygon", "coordinates": [[[19.5, 9.5], [20.6, 9.5], [20.6, 10.6], [19.5, 10.6], [19.5, 9.5]]]}
    open_viewer(page, base_url, viewer_payload(grid, current_bounds(3, 3, step=1.0), boundary))
    assert render_state(page)["committed"][0]["status"] == "compatibility"
    # Geo (10, 20) is inside the boundary, but its sample is stored at index 8 (top-right texel): outside.
    assert select_at(page, 10.0, 20.0)["kind"] == "none"
    # Geo (12, 22) is outside the boundary, but its sample is stored at index 0 (bottom-left texel): inside.
    kept = select_at(page, 12.0, 22.0)
    assert kept["kind"] == "point" and kept["index"] == 0
    assert f"Rx Power: {grid[0]['rx']:.2f} dBm" in kept["text"]


def test_a49_fractional_polar_clips_keep_rows_exact(page: Page, base_url: str):
    """A-49 — north and south polar clips that are not whole subdivision rows: interior rows exact, the
    emitted polar edges inside ±90° and short of it by less than one subdivision row."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const grid = CG.pts(3, 2, {lat0: -89.6, latStep: 89.7});
      const res = await CG.render({grid, bounds: CG.bnd(3, 2, {lat0: -89.6, latStep: 89.7, north: 89.8})});
      return {status: res.status, rb: res.renderBounds, H: res.rasterHeight, S: res.sLat};""",
    )
    assert r["status"] == "ok"
    row = 89.7 / r["S"]
    assert 0 <= 90 - r["rb"]["north"] < row and 0 <= r["rb"]["south"] + 90 < row
    assert abs((r["rb"]["north"] - r["rb"]["south"]) / r["H"] - row) < 1e-12


def test_a50_truncated_payload_keeps_the_declared_interpolated_rectangle(page: Page, base_url: str):
    """A-50 — a payload truncated mid-row: the Interpolated rectangle spans the full declared axis,
    identical to the untruncated grid's, so computed points stay where they were."""
    full = uniform_grid(3, 4)
    # The advertised extent is deliberately NOT the declared axis, so a fallback to it would show.
    open_viewer(page, base_url, viewer_payload(full[:7], current_bounds(3, 4, north=11.3, east=21.7)))
    assert render_state(page)["committed"][0]["status"] == "ok"
    layer = _layer(page)
    assert (layer["west"], layer["east"], layer["south"], layer["north"]) == pytest.approx(
        (20.0, 21.5, 10.0, 11.0), abs=EPS
    )
    assert (layer["width"], layer["height"]) == (3 * 2 + 1, 2 * 2 + 1)


def test_a51_metadata_free_degenerate_axis_renders_in_both_modes(page: Page, base_url: str):
    """A-51 — a metadata-free 1×N with two or more usable coordinates renders in both modes, not via compatibility."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const grid = [{lat: 60, lon: 10, rx: -80}, {lat: 60, lon: 11, rx: -79}, {lat: 60, lon: 12, rx: -78}];
      const bounds = {west: 10, south: 60, east: 12, north: 60, latSteps: 1, lonSteps: 3};
      const out = [];
      for (const mode of ['grid_actual', 'interpolated']) {
        const res = await CG.render({grid, bounds, mode});
        out.push([mode, res.status, res.spacing && res.spacing.source]);
      }
      return out;""",
    )
    assert r == [["grid_actual", "ok", "coordinate_ratio"], ["interpolated", "ok", "coordinate_ratio"]]


def _both_modes_extent(page, rows, cols, lat0, lon0, lat_step, lon_step):
    return _js(
        page,
        """
      const [rows, cols, lat0, lon0, latStep, lonStep] = arg;
      const out = {};
      for (const mode of ['grid_actual', 'interpolated']) {
        const res = await CG.render({grid: CG.pts(rows, cols, {lat0, lon0, latStep, lonStep}),
                                     bounds: CG.bnd(rows, cols, {lat0, lon0, latStep, lonStep}), mode});
        out[mode] = {status: res.status, rb: res.renderBounds};
      }
      return out;""",
        [rows, cols, lat0, lon0, lat_step, lon_step],
    )


def test_a52_degenerate_latitude_near_a_pole_is_reduced_symmetrically(page: Page, base_url: str):
    """A-52 — a degenerate latitude strictly inside ±90° whose extent would cross a pole is reduced
    symmetrically, stays inside ±90°, and is placed identically in both modes."""
    _generator(page, base_url)
    r = _both_modes_extent(page, 1, 3, 89.8, 20.0, 1.0, 0.5)
    for mode in ("grid_actual", "interpolated"):
        assert r[mode]["status"] == "ok"
        assert r[mode]["rb"]["south"] == pytest.approx(89.6, abs=EPS) and r[mode]["rb"]["north"] == pytest.approx(
            90.0, abs=EPS
        )


def test_a53_degenerate_longitude_near_the_antimeridian_renders(page: Page, base_url: str):
    """A-53 — an N×1 at 179.8° (and its western mirror) is reduced symmetrically and renders in both modes."""
    _generator(page, base_url)
    for lon0, west, east in ((179.8, 179.6, 180.0), (-179.8, -180.0, -179.6)):
        r = _both_modes_extent(page, 3, 1, 10.0, lon0, 0.5, 1.0)
        for mode in ("grid_actual", "interpolated"):
            assert r[mode]["status"] == "ok", (lon0, mode)
            assert (r[mode]["rb"]["west"], r[mode]["rb"]["east"]) == pytest.approx((west, east), abs=EPS)


def test_a54_degenerate_axis_exactly_on_a_limit_is_one_sided_and_inward(page: Page, base_url: str):
    """A-54 — a degenerate point exactly on ±90° or ±180° gets a one-sided, inward half-cell, identical in both modes."""
    _generator(page, base_url)
    cases = [
        ((1, 3, 90.0, 20.0), ("south", "north"), (89.5, 90.0)),
        ((1, 3, -90.0, 20.0), ("south", "north"), (-90.0, -89.5)),
        ((3, 1, 10.0, 180.0), ("west", "east"), (179.5, 180.0)),
        ((3, 1, 10.0, -180.0), ("west", "east"), (-180.0, -179.5)),
    ]
    for (rows, cols, lat0, lon0), keys, expected in cases:
        r = _both_modes_extent(page, rows, cols, lat0, lon0, 1.0, 1.0)
        for mode in ("grid_actual", "interpolated"):
            assert r[mode]["status"] == "ok"
            assert (r[mode]["rb"][keys[0]], r[mode]["rb"][keys[1]]) == pytest.approx(expected, abs=EPS), (
                lat0,
                lon0,
                mode,
            )


def test_a55_a_grid_crossing_both_poles_clips_each_independently(page: Page, base_url: str):
    """A-55 — a non-degenerate grid crossing both poles clips each polar row independently, keeps interior
    rows exact, and emits a rectangle inside ±90° at both ends."""
    _generator(page, base_url)
    r = _js(
        page,
        """
      const dims = {latSteps: 3, lonSteps: 2};
      const grid = CG.pts(3, 2, {lat0: -89.5, latStep: 89.5});
      const res = await CG.render({grid, bounds: CG.bnd(3, 2, {lat0: -89.5, latStep: 89.5, north: 89.5})});
      const geom = HeatmapGenerator.buildGeometry(dims, HeatmapGenerator.scanAxisSummary(grid, dims), res.spacing);
      const crop = HeatmapGenerator.resolvePolarCrop(geom, {height: 3 * res.sLat, sLat: res.sLat});
      return {status: res.status, rb: res.renderBounds, H: res.rasterHeight, S: res.sLat, crop};""",
    )
    assert r["status"] == "ok"
    assert r["crop"]["cropNorthRows"] > 0 and r["crop"]["cropSouthRows"] > 0
    assert -90 <= r["rb"]["south"] and r["rb"]["north"] <= 90
    assert abs((r["rb"]["north"] - r["rb"]["south"]) / r["H"] - 89.5 / r["S"]) < 1e-12
