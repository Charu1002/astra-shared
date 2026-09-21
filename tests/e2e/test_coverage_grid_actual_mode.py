#!/usr/bin/env python3
"""Coverage Grid (Actual Values) — component contracts of the raster stage.

The acceptance criteria live in test_coverage_grid_actual_a01_a55_acceptance.py. These
tests pin the internal contracts the three raster routes share (plan v2.7 §3A.4,
§3.7.3, §6.10 item 20): the Worker's RasterStageResult, the "Worker alone" capability
row, identical output from every route, and render-identity checking.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import Page

from tests.e2e.coverage_grid_harness import open_generator

pytestmark = pytest.mark.e2e

# A worker with no OffscreenCanvas: the real worker script, loaded after the API is removed.
_NO_OFFSCREEN_WORKER = """
  (() => {
    const src = `self.OffscreenCanvas = undefined; importScripts('${location.origin}/static/js/heatmap-worker.js');`;
    return new Worker(URL.createObjectURL(new Blob([src], {type: 'application/javascript'})));
  })()
"""


def _post(page: Page, worker_expr: str, message_js: str):
    return page.evaluate(f"""async () => {{
        const worker = {worker_expr};
        const reply = await new Promise((resolve) => {{
            worker.onmessage = ({{data}}) => resolve(data);
            worker.postMessage({message_js});
        }});
        worker.terminate();
        const copy = Object.assign({{}}, reply);
        copy.pixels = reply.pixels ? Array.from(reply.pixels) : null;
        copy.insideBoundary = reply.insideBoundary ? Array.from(reply.insideBoundary) : null;
        return copy;
    }}""")


def test_worker_returns_a_raster_stage_result_with_per_axis_subdivision(page: Page, base_url: str):
    open_generator(page, base_url)
    reply = _post(
        page,
        "new Worker('/static/js/heatmap-worker.js')",
        """{
        receivedPowerGrid: new Float32Array([-80, -90, NaN, -999]), latSteps: 2, lonSteps: 2,
        supersample: 1, sLon: 3, sLat: 2, mode: 'rx', scaleMin: -130, scaleMax: -60, cinrFloorDb: -5,
        gridActual: true, requestKey: 'k', renderGeneration: 4}""",
    )
    assert reply["ok"] is True
    assert (reply["width"], reply["height"], reply["sLon"], reply["sLat"]) == (6, 4, 3, 2)
    assert (reply["requestKey"], reply["renderGeneration"]) == ("k", 4)
    px = reply["pixels"]

    def alpha(x, y):
        return px[(y * 6 + x) * 4 + 3]

    # Raster row 0 is the northern latitude row [NaN, -999]: never computed, then sentinel.
    assert alpha(0, 0) == 0  # NaN: fully transparent (GA-102)
    assert px[(0 * 6 + 3) * 4 : (0 * 6 + 3) * 4 + 4] == [128, 128, 128, 128]
    assert alpha(0, 3) == 179  # a valid southern cell
    assert reply["insideBoundary"] is None


def test_worker_without_offscreen_canvas_reports_a_capability_miss(page: Page, base_url: str):
    open_generator(page, base_url)
    reply = _post(
        page,
        _NO_OFFSCREEN_WORKER,
        """{
        receivedPowerGrid: new Float32Array([-80, -90, -85, -95]), latSteps: 2, lonSteps: 2,
        sLon: 2, sLat: 2, mode: 'rx', scaleMin: -130, scaleMax: -60, gridActual: true,
        boundary: {type: 'FeatureCollection', features: [{type: 'Feature', geometry:
                   {type: 'Polygon', coordinates: [[[0, 0], [1, 0], [1, 1], [0, 0]]]}}]},
        boundaryBounds: {west: 0, south: 0, east: 1, north: 1}, requestKey: 'k', renderGeneration: 1}""",
    )
    assert reply["ok"] is False
    assert reply["reason"] == "worker_capability_unavailable"  # not "raster_allocation_failed"


def test_capability_miss_routes_to_the_chunked_renderer(page: Page, base_url: str):
    """CR-11: the "Worker alone" capability row renders through the chunker; it does not decline."""
    open_generator(page, base_url)
    result = page.evaluate(f"""async () => {{
        HeatmapGenerator._worker = {_NO_OFFSCREEN_WORKER};
        HeatmapGenerator._workerBusy = false;
        const grid = CG.pts(120, 120, {{latStep: 0.01, lonStep: 0.01}});
        const r = await CG.render({{grid, bounds: CG.bnd(120, 120, {{latStep: 0.01, lonStep: 0.01}}),
            boundary: CG.rect(19, 9, 20.5, 11), workerOpts: {{mode: 'rx', scaleMin: -130, scaleMax: -60}},
            requestKey: 'k', renderGeneration: 1}});
        return {{status: r.status, route: r.route, membership: Boolean(r.insideBoundary)}};
    }}""")
    assert result == {"status": "ok", "route": "chunked-grid", "membership": True}


def test_sync_worker_and_chunked_routes_produce_identical_rasters(page: Page, base_url: str):
    """§6.10 item 20 / CR-18: every route returns the same pixels and the same membership."""
    open_generator(page, base_url)
    result = page.evaluate("""async () => {
        const grid = CG.pts(40, 50, {latStep: 0.02, lonStep: 0.02,
            value: (r, c) => (r * 50 + c) % 17 === 0 ? -999 : -130 + (r + c) % 70}).slice(0, 1960);
        const bounds = CG.bnd(40, 50, {latStep: 0.02, lonStep: 0.02});
        const boundary = {type: 'Polygon', coordinates: [
            [[19.9, 9.9], [20.7, 10.05], [20.95, 10.5], [20.3, 10.85], [19.95, 10.6], [19.9, 9.9]],
            [[20.2, 10.2], [20.4, 10.2], [20.4, 10.4], [20.2, 10.4], [20.2, 10.2]]]};
        const workerOpts = {mode: 'rx', scaleMin: HeatmapGenerator.DEFAULT_RX_MIN, scaleMax: HeatmapGenerator.DEFAULT_RX_MAX};
        const routes = {};
        const run = async (name, extra) => {
            const r = await CG.render(Object.assign({grid, bounds, boundary}, extra));
            routes[name] = {route: r.route, data: Array.from(CG.data(r.canvas)), membership: Array.from(r.insideBoundary)};
        };
        await run('sync', {limits: {syncRasterPixelBudget: 1e9}});
        await run('worker', {limits: {syncRasterPixelBudget: 1}, workerOpts});
        await run('chunked', {limits: {syncRasterPixelBudget: 1}});
        const eq = (a, b) => a.length === b.length && a.every((v, i) => v === b[i]);
        return {
            routes: [routes.sync.route, routes.worker.route, routes.chunked.route],
            pixels: [eq(routes.sync.data, routes.worker.data), eq(routes.sync.data, routes.chunked.data)],
            membership: [eq(routes.sync.membership, routes.worker.membership), eq(routes.sync.membership, routes.chunked.membership)],
        };
    }""")
    assert result["routes"] == ["sync-grid", "worker-grid", "chunked-grid"]
    assert result["pixels"] == [True, True]
    assert result["membership"] == [True, True]


def test_a_raster_stage_for_another_request_is_reported_not_committed(page: Page, base_url: str):
    """§3A: a stage echoing a different request identity is a named failure, never a render."""
    open_generator(page, base_url)
    result = page.evaluate("""async () => {
        // A worker that answers every job with someone else's identity.
        const listeners = {};
        HeatmapGenerator._worker = {
            addEventListener(type, fn) { listeners[type] = fn; },
            removeEventListener() {},
            postMessage(msg) {
                const n = msg.latSteps * msg.lonSteps * msg.sLon * msg.sLat;
                setTimeout(() => listeners.message({data: {ok: true, pixels: new Uint8ClampedArray(n * 4),
                    width: msg.lonSteps * msg.sLon, height: msg.latSteps * msg.sLat, sLon: msg.sLon, sLat: msg.sLat,
                    insideBoundary: null, requestKey: 'someone-else', renderGeneration: msg.renderGeneration}}), 0);
            },
        };
        HeatmapGenerator._workerBusy = false;
        const r = await CG.render({grid: CG.pts(120, 120, {latStep: 0.01, lonStep: 0.01}),
            bounds: CG.bnd(120, 120, {latStep: 0.01, lonStep: 0.01}),
            workerOpts: {mode: 'rx', scaleMin: -130, scaleMax: -60}, requestKey: 'mine', renderGeneration: 3});
        return [r.status, r.reason, r.requestKey, r.canvas === undefined];
    }""")
    assert result == ["degraded", "render_identity_mismatch", "mine", True]


# =====================================================================================
# Viewer behaviour outside the acceptance criteria (review findings with no A-number)
# =====================================================================================

from tests.e2e.coverage_grid_harness import (  # noqa: E402
    coverage_layers,
    current_bounds,
    open_viewer,
    render_state,
    select_at,
    set_render_mode,
    uniform_grid,
    viewer_payload,
    wait_committed,
)


def test_effective_spacing_is_shown_when_it_was_adjusted(page: Page, base_url: str):
    """GA-014 (CR-09): where the effective spacing differs from the requested one, the UI says so."""
    bounds = current_bounds(3, 3, requestedStepKm=10.0, spacingWasAdjusted=True)
    open_viewer(page, base_url, viewer_payload(uniform_grid(3, 3), bounds))
    note = render_state(page)["spacingNote"]
    assert "requested 10.00 km" in note and f"effective {0.5 * 110.574:.2f} km" in note

    open_viewer(page, base_url, viewer_payload(uniform_grid(3, 3), current_bounds(3, 3)))
    assert render_state(page)["spacingNote"] == ""


def test_viewer_admits_grid_rasters_against_the_gpu_texture_limit(page: Page, base_url: str):
    """CR-10: admission reads Cesium's ContextLimits, not a property scene.context does not have."""
    boundary = {"type": "Polygon", "coordinates": [[[19, 9], [40, 9], [40, 12], [19, 12], [19, 9]]]}
    open_viewer(page, base_url, viewer_payload(uniform_grid(3, 20), current_bounds(3, 20), boundary))
    reported = page.evaluate("Cesium.ContextLimits.maximumTextureSize")
    assert reported >= 4096
    page.evaluate("Cesium.ContextLimits._maximumTextureSize = 64")  # a small GPU
    set_render_mode(page, "grid_actual")
    page.wait_for_function("() => window.__coverageRenderState().notice !== ''")
    assert "clip fidelity unavailable" in render_state(page)["notice"]
    page.evaluate(f"Cesium.ContextLimits._maximumTextureSize = {reported}")
    set_render_mode(page, "interpolated")
    wait_committed(page, 1, "interpolated")
    set_render_mode(page, "grid_actual")
    wait_committed(page, 1, "grid_actual")


def _polygon_payload(value_offset: float = 0.0):
    regions = []
    for k, lon0 in enumerate((20.0, 30.0)):
        grid = uniform_grid(3, 3, lon0=lon0, value=lambda r, c, k=k: -80.0 - value_offset - 5 * k - r - c)
        boundary = {
            "type": "Polygon",
            "coordinates": [[[lon0 - 1, 9], [lon0 + 2, 9], [lon0 + 2, 12], [lon0 - 1, 12], [lon0 - 1, 9]]],
        }
        regions.append(
            {
                "id": f"poly-{k}",
                "name": f"Region {k}",
                "boundary": boundary,
                "grid": grid,
                "bounds": current_bounds(3, 3, lon0=lon0),
            }
        )
    return regions


def test_polygon_regions_render_and_select_in_grid_mode(page: Page, base_url: str):
    """Multi-polygon runs render one Grid layer per region, and a click resolves in its own region."""
    regions = _polygon_payload()
    payload = viewer_payload(regions[0]["grid"], regions[0]["bounds"], regions[0]["boundary"], polygons=regions)
    open_viewer(page, base_url, payload, wait_for_layers=2)
    set_render_mode(page, "grid_actual")
    state = wait_committed(page, 2, "grid_actual")
    layers = coverage_layers(page)
    assert len(layers) == 2 and all(layer["mag"] == layer["NEAREST"] for layer in layers)
    for region in regions:
        point = region["grid"][4]
        sel = select_at(page, point["lat"], point["lon"])
        assert sel["kind"] == "point" and f"Rx Power: {point['rx']:.2f} dBm" in sel["text"]
    assert [c["mode"] for c in state["committed"]] == ["grid_actual", "grid_actual"]


def test_polygon_timesteps_never_stack_stale_layers(page: Page, base_url: str):
    """CR-12: a slow render of an earlier timestep never lands on top of a newer one."""
    # Four frames, so stepping to frame 2 stays short of the last one (reaching the end loops to 0).
    frames = {k: _polygon_payload(value_offset=10.0 * k) for k in range(4)}
    payload = viewer_payload(
        frames[0][0]["grid"],
        frames[0][0]["bounds"],
        frames[0][0]["boundary"],
        polygons=frames[0],
        epoch_iso="2026-01-01T00:00:00Z",
        step_s=60,
        num_timesteps=4,
    )
    timesteps = {k: {"polygons": frames[k], "satellites": []} for k in range(4)}
    open_viewer(page, base_url, payload, const_mode="synthetic", timesteps=timesteps, wait_for_layers=2)
    set_render_mode(page, "grid_actual")
    wait_committed(page, 2, "grid_actual")
    # Force the race deterministically: frame 1's renders finish only AFTER frame 2's have.
    page.evaluate("""() => {
        const original = HeatmapGenerator.renderRequest.bind(HeatmapGenerator);
        HeatmapGenerator.renderRequest = async (req) => {
            const result = await original(req);
            if (req.grid[0].rx === -90 || req.grid[0].rx === -95) await new Promise((r) => setTimeout(r, 800));
            return result;
        };
        const v = window.__coverageViewer, t0 = Cesium.JulianDate.fromIso8601('2026-01-01T00:00:00Z');
        v.clock.shouldAnimate = false;
        v.clock.currentTime = Cesium.JulianDate.addSeconds(t0, 61, new Cesium.JulianDate());
        setTimeout(() => { v.clock.currentTime = Cesium.JulianDate.addSeconds(t0, 121, new Cesium.JulianDate()); }, 200);
    }""")
    page.wait_for_function(
        "() => { const s = window.__coverageRenderState(); return s.committed.length === 2 && s.committed.every((c) => c.firstValue <= -100); }",
        timeout=30000,
    )
    page.wait_for_timeout(2500)  # long enough for frame 1's delayed renders to land
    state = render_state(page)
    assert len(coverage_layers(page)) == 2
    assert sorted(c["firstValue"] for c in state["committed"]) == [-105.0, -100.0]


def test_decline_notice_clears_when_the_next_render_succeeds(page: Page, base_url: str):
    """CR-17: the Grid decline notice does not linger over the Interpolated view."""
    open_viewer(page, base_url, viewer_payload(uniform_grid(2, 3, lon0=179.0), current_bounds(2, 3, lon0=179.0)))
    set_render_mode(page, "grid_actual")
    page.wait_for_function("() => window.__coverageRenderState().notice !== ''")
    set_render_mode(page, "interpolated")
    state = wait_committed(page, 1, "interpolated")
    assert state["notice"] == ""


def test_declined_playback_frame_is_reported_once_and_named(page: Page, base_url: str):
    """CR-05: a declined frame removes the layer, names its timestep, and is not rendered a second time."""
    good = uniform_grid(2, 3)
    crossing = uniform_grid(2, 3, lon0=179.0)
    timesteps = {
        0: {"grid": good, "bounds": current_bounds(2, 3), "satellites": []},
        1: {"grid": crossing, "bounds": current_bounds(2, 3, lon0=179.0), "satellites": []},
        2: {"grid": good, "bounds": current_bounds(2, 3), "satellites": []},
    }
    payload = viewer_payload(good, current_bounds(2, 3), epoch_iso="2026-01-01T00:00:00Z", step_s=60, num_timesteps=3)
    open_viewer(page, base_url, payload, const_mode="synthetic", timesteps=timesteps)
    set_render_mode(page, "grid_actual")
    wait_committed(page, 1, "grid_actual")
    page.evaluate("""() => {
        window.__renderCalls = 0;
        const original = HeatmapGenerator.renderRequest.bind(HeatmapGenerator);
        HeatmapGenerator.renderRequest = (req) => { window.__renderCalls++; return original(req); };
        const v = window.__coverageViewer;
        v.clock.shouldAnimate = false;
        v.clock.currentTime = Cesium.JulianDate.addSeconds(Cesium.JulianDate.fromIso8601('2026-01-01T00:00:00Z'), 61, new Cesium.JulianDate());
    }""")
    page.wait_for_function("() => window.__coverageRenderState().notice !== ''", timeout=30000)
    page.wait_for_timeout(1000)
    state = render_state(page)
    assert coverage_layers(page) == [] and state["committed"] == []
    assert "Step 2 / 3" in state["notice"] and "antimeridian" in state["notice"]
    assert page.evaluate("window.__renderCalls") == 1


def test_mode_switch_during_a_playback_render_is_not_reverted(page: Page, base_url: str):
    """A-21 on the playback path: a Grid frame still rendering when the user switches to
    Interpolated must be discarded, not committed over the new mode."""
    grids = {k: uniform_grid(3, 4, value=lambda r, c, k=k: -80.0 - 10 * k - r - c) for k in range(4)}
    payload = viewer_payload(
        grids[0], current_bounds(3, 4), epoch_iso="2026-01-01T00:00:00Z", step_s=60, num_timesteps=4
    )
    timesteps = {k: {"grid": grids[k], "bounds": current_bounds(3, 4), "satellites": []} for k in range(4)}
    open_viewer(page, base_url, payload, const_mode="synthetic", timesteps=timesteps)
    set_render_mode(page, "grid_actual")
    wait_committed(page, 1, "grid_actual")
    page.evaluate("""() => {
        // Grid renders take 800 ms, so the switch below lands while frame 1 is in flight.
        const original = HeatmapGenerator.renderRequest.bind(HeatmapGenerator);
        HeatmapGenerator.renderRequest = async (req) => {
            const result = await original(req);
            if (req.mode === 'grid_actual') await new Promise((r) => setTimeout(r, 800));
            return result;
        };
        const v = window.__coverageViewer;
        v.clock.shouldAnimate = false;
        v.clock.currentTime = Cesium.JulianDate.addSeconds(Cesium.JulianDate.fromIso8601('2026-01-01T00:00:00Z'), 61, new Cesium.JulianDate());
        setTimeout(() => document.querySelector("input[name='render_mode'][value='interpolated']").click(), 200);
    }""")
    page.wait_for_timeout(2500)  # past the delayed Grid frame
    state = render_state(page)
    layers = coverage_layers(page)
    assert state["renderMode"] == "interpolated"
    assert [c["mode"] for c in state["committed"]] == ["interpolated"]
    assert len(layers) == 1 and layers[0]["mag"] == layers[0]["LINEAR"]
