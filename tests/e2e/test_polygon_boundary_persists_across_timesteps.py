#!/usr/bin/env python3
"""Regression test for veeresh's 2026-07-14 report (with screenshots): both
polygons' heatmaps render correctly on initial load, but after the first
timestep advance ("refresh"), the second polygon's heatmap goes fully blank.

Root cause: /timestep/<idx> responses omit "boundary" per polygon (it's
static, sent once in the initial embedded payload, to save bandwidth on every
poll). coverage-viewer.js's renderAllPolygonHeatmaps() fell back to a single
shared `boundary` variable when a bucket had no boundary of its own — but that
variable only ever holds the FIRST region's shape (the legacy single-region
field). Every other region's mask then ran against a boundary that doesn't
overlap its own canvas at all, so applyBoundaryMask()'s destination-in
compositing wiped the entire canvas to fully transparent. This only showed up
starting from the SECOND /timestep/<idx> fetch onward — the initial payload
correctly includes each region's own boundary, so timestep 0 always looked
right, matching the report ("looks fine initially, breaks after a refresh").

Caught by direct pixel inspection of each polygon's imagery-layer canvas
(layer *count* and grid *data* checks both stay correct throughout — only the
actual masked pixel content breaks, same class of gap as the grid-index-cache
bug fixed earlier the same day).
"""

import pytest
import requests
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e


def _clear_all_polygons(base_url: str):
    try:
        resp = requests.get(f"{base_url}/polygon/list", timeout=5)
        for entry in resp.json().get("polygons", []):
            requests.delete(f"{base_url}/polygon/{entry['id']}", timeout=5)
    except requests.RequestException:
        pass


@pytest.fixture(autouse=True)
def _cleanup_polygon_files(base_url):
    # Without teardown cleanup here, this file's drawn polygons leaked into
    # whichever polygon test file ran next in the same pytest session (one
    # long-lived server subprocess, see conftest.py's flask_server fixture),
    # producing flaky "N polygon(s)" count mismatches there.
    _clear_all_polygons(base_url)
    yield
    _clear_all_polygons(base_url)


def _draw_polygon(page: Page, canvas, offset_x: float, name: str):
    box = canvas.bounding_box()
    cx = box["x"] + box["width"] / 2 + offset_x
    cy = box["y"] + box["height"] / 2
    page.click("#polygonArmBtn")
    for vx, vy in [(cx, cy - 40), (cx + 40, cy + 30), (cx - 40, cy + 30)]:
        page.mouse.click(vx, vy)
        page.wait_for_timeout(120)
    page.click("#polygonFinishBtn")
    expect(page.locator("#polygonNameRow")).to_be_visible()
    page.fill("#polygonNameInput", name)
    page.click("#polygonNameSaveBtn")
    expect(page.locator(".polygon-list-entry", has_text=name)).to_be_visible(timeout=10000)


def _layer_pixel_summary(result_page):
    """Inspect actual pixel content of every imagery layer's canvas — not just
    layer count/bounds, which both stay correct even when this bug is present."""
    return result_page.evaluate("""() => {
        const v = window.__coverageViewer;
        if (!v) return [];
        const results = [];
        for (let i = 0; i < v.imageryLayers.length; i++) {
            const provider = v.imageryLayers.get(i).imageryProvider;
            const canvas = provider && provider._canvas;
            if (!canvas || !canvas.getContext) continue;
            const ctx = canvas.getContext('2d');
            const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
            let nonTransparent = 0;
            const total = pixels.length / 4;
            for (let p = 3; p < pixels.length; p += 4) {
                if (pixels[p] > 0) nonTransparent++;
            }
            results.push({ total, nonTransparent });
        }
        return results;
    }""")


@pytest.mark.e2e
def test_second_polygon_heatmap_survives_a_timestep_refresh(page: Page, base_url: str):
    page.goto(base_url)

    page.click("button[data-tab='constellation']")
    page.fill("input[name='num_planes']", "2")
    page.fill("input[name='sats_per_plane']", "4")
    page.fill("input[name='altitude_km']", "550")

    page.click("button[data-tab='analysis']")
    page.click("label.mode-option:has-text('Coverage Prediction')")
    page.click("label.aoi-mode-option:has-text('Polygon')")
    expect(page.locator("#polygon-aoi-section")).to_have_class("aoi-sub-fields active")

    # Multiple timesteps so a real /timestep/<idx> fetch (not just the
    # embedded initial payload) actually happens during the test.
    page.fill("input[name='coverage_duration_h']", "0.3")
    page.fill("input[name='coverage_step_s']", "60")

    page.click("#polygonLoadGlobeBtn")
    canvas = page.locator("#polygonCesiumContainer canvas").first
    expect(canvas).to_be_visible(timeout=15000)

    # Two zoom steps (not three) — three came out under MIN_POLYGON_AREA_KM2
    # (1 km2) in this environment's viewport; see test_polygon_simulation_run.py
    # for the same fix with a fuller explanation.
    box = canvas.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    for _ in range(2):
        page.mouse.wheel(0, -600)
        page.wait_for_timeout(50)
    page.wait_for_timeout(300)

    _draw_polygon(page, canvas, offset_x=-90, name="Region_A")
    _draw_polygon(page, canvas, offset_x=90, name="Region_B")
    expect(page.locator(".polygon-list-entry")).to_have_count(2)

    page.click("#runSimBtn")
    page.wait_for_timeout(2000)

    result_page = page.context.pages[-1] if len(page.context.pages) > 1 else page
    result_page.wait_for_load_state("domcontentloaded", timeout=30000)

    max_wait_s, poll_s, waited = 180, 2, 0
    while waited < max_wait_s:
        if "ready=1" in result_page.url:
            break
        page.wait_for_timeout(poll_s * 1000)
        waited += poll_s
    assert waited < max_wait_s, f"Timeout waiting for coverage viewer. Final URL: {result_page.url}"

    result_page.wait_for_load_state("domcontentloaded", timeout=30000)
    expect(result_page.locator("#cesiumContainer")).to_be_visible(timeout=60000)

    initial_summary = _layer_pixel_summary(result_page)
    assert len(initial_summary) >= 2, f"Expected 2 polygon layers initially, got {initial_summary}"

    # Wait past the first timestep advance ("refresh") — this is the exact
    # transition where the bug wiped out non-first regions. At step_s=60 and
    # the viewer's 5x clock multiplier, one step takes ~12s of real time to
    # elapse; poll with margin rather than a single fixed sleep.
    step_after_wait = None
    for _ in range(15):
        result_page.wait_for_timeout(2000)
        step_after_wait = result_page.locator("#timestep-display").text_content()
        if step_after_wait and not step_after_wait.startswith("Step 1 /"):
            break
    assert step_after_wait and not step_after_wait.startswith("Step 1 /"), (
        f"Test setup assumption broken — playback never advanced past step 1: {step_after_wait!r}"
    )

    after_refresh_summary = _layer_pixel_summary(result_page)
    assert len(after_refresh_summary) >= 2, f"Lost a polygon layer after refresh: {after_refresh_summary}"

    for i, layer in enumerate(after_refresh_summary):
        assert layer["nonTransparent"] > 0, (
            f"Polygon layer {i} is fully transparent after a timestep refresh "
            f"({layer}) — its boundary mask likely fell back to the wrong region's shape."
        )
