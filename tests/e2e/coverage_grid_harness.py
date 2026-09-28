"""Browser harnesses for the Coverage Grid (Actual Values) acceptance tests.

Two pages, both served from the application's own origin so the real static assets
load (Cesium from /cesium/, the viewer scripts from /static/js/):

* ``open_generator(page, base_url)`` — a bare page with the grid renderer scripts.
  Renderer criteria (geometry, raster, masking, selection) run here against real
  canvas rasterisation, which Node cannot provide.

* ``open_viewer(page, base_url, payload, ...)`` — the REAL coverage viewer
  (static/js/coverage-viewer.js) booted on a canned payload, with the DOM that
  templates/coverage_viewer.html provides. Viewer criteria (layer rectangles,
  filters, mode switching, playback, live refresh, the click panel) run here, with
  /timestep and /poll answered by Playwright routes instead of a radio engine.

The page HTML is fulfilled by a Playwright route on an unused path, so nothing is
added to the application to support the tests.
"""

from __future__ import annotations

import html
import json
import mimetypes
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from playwright.sync_api import Page

_APP_ROOT = Path(__file__).resolve().parents[2]


def cesium_build_dir() -> Path | None:
    """Cesium's build is not tracked in git. Use the app's own copy (what /cesium/ serves)
    or, for a checkout without one, the directory named by CESIUM_BUILD_DIR."""
    for candidate in (_APP_ROOT / "Cesium" / "Build" / "Cesium", os.environ.get("CESIUM_BUILD_DIR")):
        if candidate and (Path(candidate) / "Cesium.js").is_file():
            return Path(candidate)
    return None


GENERATOR_PATH = "/__coverage_grid_generator_harness__"
VIEWER_PATH = "/__coverage_grid_viewer_harness__"

_GENERATOR_HTML = """<!doctype html><html><head><meta charset="utf-8"></head><body>
<script src="/static/js/grid-chunked-renderer.js"></script>
<script src="/static/js/heatmap-generator.js"></script>
</body></html>"""

# Mirrors the elements coverage_viewer.html gives coverage-viewer.js.
_VIEWER_HTML = """<!doctype html><html><head><meta charset="utf-8">
<script>window.CESIUM_BASE_URL = "/cesium/";</script>
<link rel="stylesheet" href="/cesium/Widgets/widgets.css">
<link rel="stylesheet" href="/static/css/coverage.css">
<style>html, body, #cesiumContainer {{ width: 100%; height: 100%; margin: 0; }}</style>
</head><body>
<div id="cesiumContainer"></div>
<div id="info"><div id="timestep-display" class="timestep-display"></div></div>
<div id="polygon-panel" style="display:none;"><div id="polygon-aggregate-stats" class="coords"></div></div>
<div id="click-info"></div>
<div id="legend">
  <div class="coverage-legend-row"><div class="bar coverage-legend-bar" id="legend-bar"></div>
  <span id="legend-label" class="coverage-legend-label">Rx (dBm)</span></div>
  <div id="legend-range" class="coverage-legend-note">-130 dBm (red) to -60 dBm (green)</div>
  <div id="scale-controls">
    <input type="number" id="scale-min" value="-130" step="1">
    <input type="number" id="scale-max" value="-60" step="1">
    <button id="scale-apply">Apply</button><button id="scale-reset">Reset</button>
  </div>
</div>
<div id="loading">Generating heatmap...</div>
<div id="recording-panel" style="display:none;"><span id="elapsed-time">00:00:00</span><span id="total-duration">00:00:00</span></div>
<div id="stopped-panel" style="display:none;"><span id="final-time">00:00:00</span></div>
<div id="coverage-config" data-config="{config}" data-const-mode="{const_mode}" data-cesium-token=""
     data-refresh-sec="{refresh_sec}" data-duration-h="{duration_h}" data-multibeam="{multibeam}"
     data-clutter-model="disabled" data-live-data-enabled="false" data-orbital-provider="" style="display:none;"></div>
<script src="/cesium/Cesium.js"></script>
<script src="/static/js/cesium-helpers.js"></script>
<script src="/static/js/grid-chunked-renderer.js"></script>
<script src="/static/js/heatmap-generator.js"></script>
<script src="/static/js/clutter-notices.js"></script>
<script src="/static/js/coverage-viewer.js"></script>
</body></html>"""


def _block_external(page: Page) -> None:
    """Keep the tests hermetic: Cesium ion imagery and anything off-host is refused."""
    page.route(
        "**/*",
        lambda route: (
            route.abort()
            if not route.request.url.startswith(("http://127.0.0.1", "http://localhost"))
            else route.fallback()
        ),
    )


# Fixture and pixel helpers for renderer-level tests, installed as window.CG.
GENERATOR_HELPERS = """
window.CG = {
  pts(rows, cols, o = {}) {
    const latStep = o.latStep ?? 0.5, lonStep = o.lonStep ?? 0.5, lat0 = o.lat0 ?? 10, lon0 = o.lon0 ?? 20;
    const out = [];
    for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++)
      out.push({lat: lat0 + r * latStep, lon: lon0 + c * lonStep, rx: o.value ? o.value(r, c) : -80 - r - c});
    return out;
  },
  bnd(rows, cols, o = {}) {
    const latStep = o.latStep ?? 0.5, lonStep = o.lonStep ?? 0.5, lat0 = o.lat0 ?? 10, lon0 = o.lon0 ?? 20;
    const b = {west: lon0, south: lat0, east: o.east ?? lon0 + (cols - 1) * lonStep,
               north: o.north ?? lat0 + (rows - 1) * latStep, latSteps: rows, lonSteps: cols};
    if (!o.legacy) Object.assign(b, {effectiveLatStepDeg: latStep, effectiveLonStepDeg: lonStep, boundsSchemaVersion: 2});
    return b;
  },
  render(o) { return HeatmapGenerator.renderRequest(Object.assign({mode: 'grid_actual'}, o)); },
  rect(west, south, east, north, holes = []) {
    return {type: 'Polygon', coordinates: [[[west, south], [east, south], [east, north], [west, north], [west, south]], ...holes]};
  },
  data(canvas) { return canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data; },
  px(canvas, x, y) { return Array.from(canvas.getContext('2d').getImageData(x, y, 1, 1).data); },
  // A colour as it reads back from a canvas (readback un-premultiplies alpha).
  roundTrip(rgba) {
    const c = document.createElement('canvas'); c.width = c.height = 1;
    const x = c.getContext('2d'); const d = x.createImageData(1, 1); d.data.set(rgba);
    x.putImageData(d, 0, 0); return Array.from(x.getImageData(0, 0, 1, 1).data);
  },
  colour(v, min, max) { const c = HeatmapGenerator.receivedPowerToRgba(v, min, max); return [c.r, c.g, c.b, c.a]; },
  same(a, b) { return a.length === b.length && a.every((v, i) => v === b[i]); },
};
"""


def open_generator(page: Page, base_url: str) -> None:
    _block_external(page)
    page.route(f"**{GENERATOR_PATH}", lambda route: route.fulfill(content_type="text/html", body=_GENERATOR_HTML))
    page.goto(f"{base_url}{GENERATOR_PATH}")
    page.wait_for_function("typeof HeatmapGenerator !== 'undefined' && typeof GridChunkedRenderer !== 'undefined'")
    page.evaluate(GENERATOR_HELPERS)


def _serve_cesium(page: Page) -> None:
    build = cesium_build_dir()
    if build is None:
        pytest.skip("Cesium build not available: no Cesium/Build/Cesium in the app and CESIUM_BUILD_DIR unset")
    if (_APP_ROOT / "Cesium" / "Build" / "Cesium" / "Cesium.js").is_file():
        return  # the app serves it itself

    def _fulfil(route):
        rel = route.request.url.split("/cesium/", 1)[1].split("?", 1)[0]
        target = (build / rel).resolve()
        if build.resolve() not in target.parents or not target.is_file():
            route.fulfill(status=404, body="")
            return
        route.fulfill(path=str(target), content_type=mimetypes.guess_type(str(target))[0] or "application/octet-stream")

    page.route("**/cesium/**", _fulfil)


def open_viewer(
    page: Page,
    base_url: str,
    payload: dict,
    *,
    const_mode: str = "fixed",
    multibeam: bool = False,
    refresh_sec: int = 5,
    duration_h: float = 0.1,
    timesteps: dict[int, dict] | None = None,
    poll: Callable[[], dict] | None = None,
    wait_for_layers: int = 1,
) -> None:
    """Boot the real viewer on ``payload`` (the dict the template would embed)."""
    _block_external(page)
    _serve_cesium(page)
    body = _VIEWER_HTML.format(
        config=html.escape(json.dumps(payload), quote=True),
        const_mode=const_mode,
        refresh_sec=refresh_sec,
        duration_h=duration_h,
        multibeam="true" if multibeam else "false",
    )
    page.route(f"**{VIEWER_PATH}", lambda route: route.fulfill(content_type="text/html", body=body))
    if timesteps is not None:

        def _timestep(route):
            idx = int(route.request.url.split("/timestep/")[1].split("?")[0])
            route.fulfill(content_type="application/json", body=json.dumps(timesteps[idx]))

        page.route("**/timestep/*", _timestep)
    if poll is not None:
        page.route("**/poll*", lambda route: route.fulfill(content_type="application/json", body=json.dumps(poll())))
    page.goto(f"{base_url}{VIEWER_PATH}")
    page.wait_for_function("typeof window.__coverageRenderState === 'function'")
    if wait_for_layers:
        wait_committed(page, wait_for_layers)


def wait_committed(page: Page, count: int = 1, mode: str | None = None, timeout: int = 30000) -> dict:
    """Wait until ``count`` render results are committed (in ``mode``, if given)."""
    page.wait_for_function(
        """([count, mode]) => {
            const s = window.__coverageRenderState();
            return s.committed.length === count && (!mode || s.committed.every((c) => c.mode === mode));
        }""",
        arg=[count, mode],
        timeout=timeout,
    )
    return render_state(page)


def render_state(page: Page) -> dict:
    return page.evaluate("window.__coverageRenderState()")


def set_render_mode(page: Page, mode: str) -> None:
    page.locator(f"input[name='render_mode'][value='{mode}']").check()


def coverage_layers(page: Page) -> list[dict]:
    """The coverage imagery layers actually on the globe: rectangle (degrees) and filters."""
    return page.evaluate(
        """() => {
            const v = window.__coverageViewer;
            const out = [];
            for (let i = 0; i < v.imageryLayers.length; i++) {
                const layer = v.imageryLayers.get(i);
                const p = layer.imageryProvider;
                if (!(p instanceof CanvasImageryProvider)) continue;
                const r = p.rectangle;
                out.push({
                    west: Cesium.Math.toDegrees(r.west), south: Cesium.Math.toDegrees(r.south),
                    east: Cesium.Math.toDegrees(r.east), north: Cesium.Math.toDegrees(r.north),
                    width: p._canvas.width, height: p._canvas.height,
                    mag: layer.magnificationFilter, min: layer.minificationFilter,
                    NEAREST: Cesium.TextureMagnificationFilter.NEAREST,
                    LINEAR: Cesium.TextureMagnificationFilter.LINEAR,
                });
            }
            return out;
        }"""
    )


def select_at(page: Page, lat: float, lon: float) -> dict:
    """Resolve a click at (lat, lon) through the viewer's own handler; returns the
    selection and the panel text it produced."""
    return page.evaluate(
        """([lat, lon]) => {
            const selection = window.__coverageSelectAt(lat, lon);
            const panel = document.getElementById('click-info');
            const visible = panel.style.display === 'block';
            return {kind: selection.kind, index: selection.index ?? null,
                    text: visible ? panel.innerText : ''};
        }""",
        [lat, lon],
    )


def uniform_grid(
    rows: int,
    cols: int,
    *,
    lat0: float = 10.0,
    lon0: float = 20.0,
    step: float = 0.5,
    lat_step: float | None = None,
    lon_step: float | None = None,
    value: Callable[[int, int], float] | None = None,
    extra: Callable[[int, int], dict] | None = None,
) -> list[dict]:
    """Row-major, south-to-north, west-to-east — the order the engine emits."""
    lat_step = step if lat_step is None else lat_step
    lon_step = step if lon_step is None else lon_step
    points = []
    for r in range(rows):
        for c in range(cols):
            point = {
                "lat": lat0 + r * lat_step,
                "lon": lon0 + c * lon_step,
                "rx": value(r, c) if value else -80.0 - r - c,
            }
            if extra:
                point.update(extra(r, c))
            points.append(point)
    return points


def current_bounds(
    rows: int,
    cols: int,
    *,
    lat0: float = 10.0,
    lon0: float = 20.0,
    step: float = 0.5,
    lat_step: float | None = None,
    lon_step: float | None = None,
    north: float | None = None,
    east: float | None = None,
    **extra,
) -> dict:
    """Bounds as a current producer emits them: the advertised (requested) extent, which
    need not end on the last grid point, plus the v2 spacing schema."""
    lat_step = step if lat_step is None else lat_step
    lon_step = step if lon_step is None else lon_step
    bounds = {
        "west": lon0,
        "south": lat0,
        "east": lon0 + (cols - 1) * lon_step if east is None else east,
        "north": lat0 + (rows - 1) * lat_step if north is None else north,
        "latSteps": rows,
        "lonSteps": cols,
        "effectiveLatStepDeg": lat_step,
        "effectiveLonStepDeg": lon_step,
        "boundsSchemaVersion": 2,
        "requestedStepKm": 25.0,
        "spacingWasAdjusted": False,
    }
    bounds.update(extra)
    return bounds


def viewer_payload(grid: list[dict], bounds: dict, boundary: dict | None = None, **extra) -> dict:
    payload = {
        "grid": grid,
        "bounds": bounds,
        "boundary": boundary,
        "points": [],
        "aoi": {"lat": bounds["south"], "lon": bounds["west"], "side_length_km": 200},
    }
    payload.update(extra)
    return payload
