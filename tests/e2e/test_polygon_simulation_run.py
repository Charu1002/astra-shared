#!/usr/bin/env python3
"""
E2E test that drives a REAL polygon-based coverage simulation end-to-end:
draw two polygons -> run simulation -> verify the multi-region coverage
viewer renders with a polygon selector -> verify the CSV output has
polygon_id/polygon_name columns for both regions.

Mirrors the run-and-wait pattern in test_full_workflow.py
(TestFullWorkflow.test_coverage_prediction_japan_synthetic).
"""

import csv
import time
from pathlib import Path

import pytest
import requests
from playwright.sync_api import Page, expect

# Dev-auth-bypass identity varies by how the server was launched (TESTING=1 vs.
# the persistent DEV_AUTH_BYPASS env var take different code paths in
# get_user_id() and can resolve to different DEV_BYPASS_USER["sub"] values
# depending on the machine's env) — so this file discovers whichever user
# folder a run actually wrote into rather than hardcoding one.
_PROJECTS_DIR = Path(__file__).parent.parent.parent / "projects"


def _all_current_dirs():
    if not _PROJECTS_DIR.exists():
        return []
    return [p / "Current" for p in _PROJECTS_DIR.iterdir() if p.is_dir() and (p / "Current").exists()]


def _clear_all_polygons(base_url: str):
    """Clear server-side us.coverage_polygons (not just files) — the server is
    one long-lived subprocess for the whole e2e run (conftest.py's flask_server
    fixture), so in-memory session state persists across test files/functions
    unless cleared via the app's own DELETE /polygon/<id> route."""
    try:
        resp = requests.get(f"{base_url}/polygon/list", timeout=5)
        for entry in resp.json().get("polygons", []):
            requests.delete(f"{base_url}/polygon/{entry['id']}", timeout=5)
    except requests.RequestException:
        pass


@pytest.fixture(autouse=True)
def _cleanup_polygon_files(base_url):
    _clear_all_polygons(base_url)
    yield
    _clear_all_polygons(base_url)


def _draw_polygon(page: Page, canvas, offset_x: float, name: str):
    """Draw a small triangle offset horizontally from canvas center, Finish, and
    name it. Reuses the click-to-vertex flow verified in
    test_polygon_coverage_prediction.py."""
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


@pytest.mark.e2e
class TestPolygonSimulationRun:
    def test_two_polygon_run_produces_multi_region_viewer_and_csv(self, page: Page, base_url: str):
        page.goto(base_url)

        # Small constellation for speed.
        page.click("button[data-tab='constellation']")
        page.fill("input[name='num_planes']", "2")
        page.fill("input[name='sats_per_plane']", "4")
        page.fill("input[name='altitude_km']", "550")

        # Switch to Coverage Prediction + Polygon AOI.
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")
        page.click("label.aoi-mode-option:has-text('Polygon')")
        expect(page.locator("#polygon-aoi-section")).to_have_class("aoi-sub-fields active")

        # Short duration/step for a fast run.
        page.fill("input[name='coverage_duration_h']", "0.1")
        page.fill("input[name='coverage_step_s']", "60")

        # Draw two separate polygons, offset horizontally so they don't overlap.
        page.click("#polygonLoadGlobeBtn")
        canvas = page.locator("#polygonCesiumContainer canvas").first
        expect(canvas).to_be_visible(timeout=15000)

        # Zoom in before drawing. At the default (un-flown-to) whole-Earth camera
        # view, a few dozen screen pixels near center span a huge real-world
        # area — an un-zoomed test triangle came out at country/continent scale,
        # which forced the sampling-budget coarsening down to ~20,000 points per
        # timestep (a ~15MB CSV) and made the run needlessly slow. Two scroll
        # steps brings a similar pixel-sized triangle down to ~10-12 km² (verified
        # via _debugVertexLonLat()), keeping the run fast while still clearing
        # MIN_POLYGON_AREA_KM2 (1 km²) with comfortable margin — three steps used
        # to be the calibration here but came out under 1 km² in this environment's
        # viewport, which started failing once the min-area validator went live.
        box = canvas.bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        for _ in range(2):
            page.mouse.wheel(0, -600)
            page.wait_for_timeout(50)
        page.wait_for_timeout(300)

        # Small offsets: clicks much past ~100px from center risk missing the
        # globe (pickEllipsoid returns null) even at this zoom level.
        _draw_polygon(page, canvas, offset_x=-70, name="Region_Alpha")
        _draw_polygon(page, canvas, offset_x=70, name="Region_Beta")

        expect(page.locator(".polygon-list-entry")).to_have_count(2)

        # Run the simulation.
        run_started_at = time.time()
        page.click("#runSimBtn")
        page.wait_for_timeout(2000)

        result_page = page.context.pages[-1] if len(page.context.pages) > 1 else page
        result_page.wait_for_load_state("domcontentloaded", timeout=30000)

        max_wait_s, poll_s, waited = 180, 2, 0
        while waited < max_wait_s:
            if "ready=1" in result_page.url:
                break
            if result_page.locator(".error:visible").count() > 0:
                raise AssertionError(f"Error on loading page: {result_page.locator('.error').text_content()}")
            page.wait_for_timeout(poll_s * 1000)
            waited += poll_s
        assert waited < max_wait_s, f"Timeout waiting for coverage viewer. Final URL: {result_page.url}"

        result_page.wait_for_load_state("domcontentloaded", timeout=30000)
        expect(result_page.locator("#cesiumContainer")).to_be_visible(timeout=60000)

        page_content = result_page.content()
        assert "500 Internal Server Error" not in page_content

        # Every region renders simultaneously (no per-region selector, per
        # veeresh's 2026-07-14 direction) — the panel shows aggregate stats.
        # (It used to also list each region's name; dropped 2026-08-26 since a
        # multi-part import could flood that list with duplicate fallback names.)
        expect(result_page.locator("#polygon-panel")).to_be_visible(timeout=15000)
        expect(result_page.locator("#polygonSelector")).to_have_count(0)

        # Aggregate stats line should be populated (non-empty, mentions "2 polygon").
        stats_text = result_page.locator("#polygon-aggregate-stats").text_content()
        assert "2 polygon" in stats_text, stats_text

        # Both regions must actually be drawn on the globe at once — one imagery
        # layer per region (renderAllPolygonHeatmaps in coverage-viewer.js), not
        # a single shared layer requiring a selector to switch between them.
        imagery_layer_count = result_page.evaluate(
            "() => window.__coverageViewer ? window.__coverageViewer.imageryLayers.length : -1"
        )
        assert imagery_layer_count >= 2, (
            f"Expected at least 2 imagery layers (base + 2 polygon heatmaps), got {imagery_layer_count}"
        )

        # Regression check: each polygon's boundary must be a GeoJSON
        # FeatureCollection, not a bare Feature — applyBoundaryMask() in
        # heatmap-generator.js requires boundary.features and silently no-ops
        # (renders the full bbox rectangle, unmasked) for anything else. This is
        # exactly the bug reported: heatmap always covering the bbox regardless
        # of the drawn shape.
        boundary_shapes = result_page.evaluate("""() => {
            const cfg = JSON.parse(document.getElementById('coverage-config').dataset.config);
            return (cfg.polygons || []).map(p => ({
                name: p.name,
                boundaryType: p.boundary && p.boundary.type,
                featureCount: p.boundary && p.boundary.features ? p.boundary.features.length : 0,
            }));
        }""")
        assert len(boundary_shapes) == 2, boundary_shapes
        for shape in boundary_shapes:
            assert shape["boundaryType"] == "FeatureCollection", (
                f"Polygon '{shape['name']}' boundary is a bare '{shape['boundaryType']}', "
                "not a FeatureCollection — applyBoundaryMask() will silently skip masking "
                "and the heatmap will render the full bbox instead of the drawn shape."
            )
            assert shape["featureCount"] >= 1, shape


        # CSV output: single file, tagged with polygon_id/polygon_name for both regions.
        # Find whichever user's Current/coverage_grid.csv this run actually wrote
        # (see the module docstring note on dev-auth-bypass identity varying by
        # how the server was launched). This test is the only one in the e2e
        # suite that clicks Run Simulation for coverage prediction, so the
        # newest coverage_grid.csv anywhere is unambiguously this run's output —
        # no time-filter needed (avoids any clock-precision edge cases between
        # the test process and the server subprocess).
        candidates = [p for current_dir in _all_current_dirs() for p in current_dir.glob("coverage_grid.csv")]
        assert candidates, "coverage_grid.csv was not written to any user's Current folder during this run"
        csv_path = max(candidates, key=lambda p: p.stat().st_mtime)
        assert csv_path.stat().st_mtime >= run_started_at - 5, (
            f"Newest coverage_grid.csv ({csv_path}) predates this test run — likely stale from an earlier run."
        )
        with open(csv_path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) > 0
        polygon_names_in_csv = {r["polygon_name"] for r in rows}
        # Presence check, not exact-set equality: this Current/ folder is shared
        # across every e2e test file in the session (one long-lived server
        # subprocess, see conftest.py's flask_server fixture), and this sandbox
        # blocks bulk-clearing that folder ("path is protected from removal"),
        # so a stray row from an unrelated earlier run can legitimately still be
        # sitting in an old coverage_grid.csv. What actually matters — that THIS
        # run's two regions both got computed and correctly tagged — is exactly
        # what this checks.
        assert {"Region_Alpha", "Region_Beta"}.issubset(polygon_names_in_csv), polygon_names_in_csv
        rows_this_run = [r for r in rows if r["polygon_name"] in ("Region_Alpha", "Region_Beta")]
        assert all(r["polygon_id"] for r in rows_this_run), "every row must carry a non-empty polygon_id"

    def test_single_timestep_polygon_run_does_not_fall_back_to_live_polling(self, page: Page, base_url: str):
        # Regression test for veeresh's 2026-07-14 report: "after 1 refresh
        # (Refresh time) only 1st polygon renders, others disappear". Root
        # cause: coverage-viewer.js's mode dispatch was
        # `if (fixed) {...} else if (synthetic/replay && numTimesteps > 1) {
        # playback } else { LIVE POLLING }` — a synthetic run whose duration is
        # short relative to its step size legitimately produces exactly ONE
        # timestep (numTimesteps <= 1), which doesn't match the playback branch
        # and fell through to LIVE POLLING purely because constMode was never
        # checked there. That branch's poll() hits /poll on a timer (refreshSec,
        # labeled "Refresh Time" in the UI), which only knows the legacy
        # single-region AOI and stomped the correctly-rendered multi-polygon
        # heatmap on its first tick. Fix: a dedicated single-timestep
        # synthetic/replay branch that renders once and starts no polling at all.
        page.goto(base_url)

        page.click("button[data-tab='constellation']")
        page.fill("input[name='num_planes']", "2")
        page.fill("input[name='sats_per_plane']", "4")
        page.fill("input[name='altitude_km']", "550")

        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")
        page.click("label.aoi-mode-option:has-text('Polygon')")
        expect(page.locator("#polygon-aoi-section")).to_have_class("aoi-sub-fields active")

        # Duration far shorter than the step size -> exactly one timestep.
        page.fill("input[name='coverage_duration_h']", "0.01")
        page.fill("input[name='coverage_step_s']", "600")

        page.click("#polygonLoadGlobeBtn")
        canvas = page.locator("#polygonCesiumContainer canvas").first
        expect(canvas).to_be_visible(timeout=15000)

        box = canvas.bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        for _ in range(2):  # see comment in _draw_polygon()'s caller above re: MIN_POLYGON_AREA_KM2
            page.mouse.wheel(0, -600)
            page.wait_for_timeout(50)
        page.wait_for_timeout(300)

        _draw_polygon(page, canvas, offset_x=-70, name="Solo_Alpha")
        _draw_polygon(page, canvas, offset_x=70, name="Solo_Beta")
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

        num_timesteps = result_page.evaluate("""() => {
            const cfg = JSON.parse(document.getElementById('coverage-config').dataset.config);
            return cfg.num_timesteps || 0;
        }""")
        assert num_timesteps <= 1, f"Test setup assumption broken — expected a single timestep, got {num_timesteps}"

        layer_count_initial = result_page.evaluate(
            "() => window.__coverageViewer ? window.__coverageViewer.imageryLayers.length : -1"
        )
        assert layer_count_initial >= 2, f"Expected 2 polygon heatmap layers right after load, got {layer_count_initial}"

        # Direct signal for the actual root cause: a request to /poll means the
        # code fell into the LIVE MODE (POLLING) branch, which is only correct
        # for constMode === 'live'. This is what "Refresh Time" (refreshSec)
        # drives — /poll only knows the legacy single-region AOI and stomps the
        # multi-polygon display once it starts firing on a timer.
        poll_requests = []
        result_page.on("request", lambda req: poll_requests.append(req.url) if "/poll" in req.url else None)

        # Wait past the default 5s "Refresh Time" poll interval.
        result_page.wait_for_timeout(7000)

        assert poll_requests == [], (
            f"Got request(s) to /poll for a synthetic single-timestep run: {poll_requests} — "
            "the live-polling fallback fired even though constMode is not 'live'."
        )

        layer_count_after_wait = result_page.evaluate(
            "() => window.__coverageViewer ? window.__coverageViewer.imageryLayers.length : -1"
        )
        assert layer_count_after_wait == layer_count_initial, (
            f"Imagery layer count changed after waiting past the refresh interval "
            f"({layer_count_initial} -> {layer_count_after_wait})."
        )

        # Confirms the wait-past-refresh-interval didn't stomp the multi-polygon
        # display (the actual regression this test guards): both regions'
        # aggregate stats are still reflected, same as right after load.
        stats_text_after_wait = result_page.locator("#polygon-aggregate-stats").text_content()
        assert "2 polygon" in stats_text_after_wait, stats_text_after_wait
