#!/usr/bin/env python3
"""Regression tests for two client-side polygon guards the review flagged as
code-only, with no test in either direction (CODE-02, CODE-03).

Both fixes live entirely in polygon-drawing.js and react to a server
response shape/status that's easy to reproduce deterministically, but hard
to provoke reliably from real geometry/timing (a genuine Live-session 409
for CODE-02; a genuinely clip-produced MultiPolygon for CODE-03). Both tests
intercept the relevant fetch via Playwright route mocking instead, so they
exercise the actual client guard logic without depending on unrelated
subsystems (the Live-session lock, exact overlap-clip geometry) being
correctly wired too — those already have their own coverage elsewhere.
"""

import re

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
    _clear_all_polygons(base_url)
    yield
    _clear_all_polygons(base_url)


def _open_polygon_panel(page: Page, base_url: str):
    page.goto(base_url)
    page.wait_for_load_state("networkidle")
    page.click("button[data-tab='analysis']")
    page.click("label.mode-option:has-text('Coverage Prediction')")
    page.click("label.aoi-mode-option:has-text('Polygon')")
    expect(page.locator("#polygon-aoi-section")).to_have_class("aoi-sub-fields active")
    page.click("#polygonLoadGlobeBtn")
    canvas = page.locator("#polygonCesiumContainer canvas").first
    expect(canvas).to_be_visible(timeout=15000)
    box = canvas.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    for _ in range(2):
        page.mouse.wheel(0, -600)
        page.wait_for_timeout(50)
    page.wait_for_timeout(300)
    return canvas


def _draw_polygon(page: Page, canvas, name: str):
    box = canvas.bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.click("#polygonArmBtn")
    for vx, vy in [(cx, cy - 40), (cx + 40, cy + 30), (cx - 40, cy + 30)]:
        page.mouse.click(vx, vy)
        page.wait_for_timeout(120)
    page.click("#polygonFinishBtn")
    expect(page.locator("#polygonNameRow")).to_be_visible()
    page.fill("#polygonNameInput", name)
    page.click("#polygonNameSaveBtn")
    entry = page.locator(".polygon-list-entry", has_text=name)
    expect(entry).to_be_visible(timeout=10000)
    return entry.get_attribute("data-id")


@pytest.mark.e2e
def test_delete_keeps_row_on_409_instead_of_removing_it(page: Page, base_url: str):
    """CODE-02: deletePolygon() previously removed the row from the list on
    ANY response, including a 409 (server refused — e.g. a Live session is
    actively polling this polygon). Only a successful delete should drop the
    row."""
    canvas = _open_polygon_panel(page, base_url)
    polygon_id = _draw_polygon(page, canvas, "Region_409")

    def _fulfil_409(route):
        route.fulfill(
            status=409,
            content_type="application/json",
            body='{"error": "Cannot delete polygons while a Live session is actively polling them. Stop the Live session first."}',
        )

    page.route(
        f"**/polygon/{polygon_id}",
        lambda route: _fulfil_409(route) if route.request.method == "DELETE" else route.continue_(),
    )

    page.click(f'.polygon-list-entry[data-id="{polygon_id}"] .polygon-list-action-btn.remove')
    expect(page.locator("#confirmOverlay")).to_have_class(re.compile(r"\bshow\b"))
    page.click("#confirmOk")
    page.wait_for_timeout(500)

    expect(page.locator(f'.polygon-list-entry[data-id="{polygon_id}"]')).to_be_visible()
    expect(page.locator(".polygon-list-entry")).to_have_count(1)
    expect(page.locator("#polygonDrawStatus")).to_contain_text("Live session")


@pytest.mark.e2e
def test_edit_refuses_a_clipped_multipolygon_instead_of_corrupting_it(page: Page, base_url: str):
    """CODE-03: editPolygon() used to read only coordinates[0] of whatever
    geometry came back, silently dropping every other part/hole of a
    clip-produced MultiPolygon (or feeding a MultiPolygon's nested ring
    arrays into Cartesian3.fromDegrees as bogus [lon, lat] pairs). It must
    now refuse to open the editor for a MultiPolygon (or a Polygon with
    holes) and say why, rather than silently corrupting the shape."""
    canvas = _open_polygon_panel(page, base_url)
    polygon_id = _draw_polygon(page, canvas, "Region_Clipped")

    multipolygon_body = (
        '{"polygon": {"id": "%s", "name": "Region_Clipped", "source": "draw"}, '
        '"geojson": {"type": "Feature", "properties": {}, "geometry": {"type": "MultiPolygon", '
        '"coordinates": [[[[0,0],[1,0],[1,1],[0,0]]], [[[2,2],[3,2],[3,3],[2,2]]]]}}}' % polygon_id
    )

    def _fulfil_multipolygon(route):
        route.fulfill(status=200, content_type="application/json", body=multipolygon_body)

    page.route(
        f"**/polygon/{polygon_id}",
        lambda route: _fulfil_multipolygon(route) if route.request.method == "GET" else route.continue_(),
    )

    page.click(f'.polygon-list-entry[data-id="{polygon_id}"] .polygon-list-action-btn[title="Edit vertices"]')
    page.wait_for_timeout(500)

    expect(page.locator("#polygonDrawStatus")).to_contain_text("can't be edited directly")
    # The draw tool must not have armed with the (corrupted) MultiPolygon's
    # vertices -- no finish button should be active from a resumed edit.
    expect(page.locator("#polygonFinishBtn")).to_be_hidden()


@pytest.mark.e2e
def test_out_of_order_granularity_responses_do_not_clobber_the_latest_edit(page: Page, base_url: str):
    """Two PUT /polygon/<id> requests for the SAME polygon in flight at once
    (e.g. clicking the granularity input's spinner arrows twice before the
    first request resolves) can have their responses arrive out of order.
    Whichever resolved last used to win regardless of which request was
    actually issued more recently -- the displayed (and persisted, via the
    hidden field) value could end up stale.

    window.fetch is monkey-patched in the PAGE (not via Playwright route
    mocking) so the delayed response resolves via the browser's own
    setTimeout, deterministically out of order, without depending on real
    network/server timing. (Playwright's sync-API route.fulfill() can't be
    called from a background Python thread -- "Cannot switch to a different
    thread" -- so a Python-side delay can't create this race either; it
    would block the single routing thread and serialize both requests
    instead of overlapping them.)"""
    canvas = _open_polygon_panel(page, base_url)
    polygon_id = _draw_polygon(page, canvas, "Region_Race")

    page.evaluate(
        """(id) => {
            const originalFetch = window.fetch;
            window.fetch = function(url, opts) {
                if (typeof url === 'string' && url === '/polygon/' + encodeURIComponent(id)
                        && opts && opts.method === 'PUT') {
                    const granularity = JSON.parse(opts.body).granularity_km;
                    const delayMs = granularity === 1 ? 600 : 0;  // 1 = the stale request
                    const payload = JSON.stringify({
                        polygon: {
                            id, name: 'Region_Race', source: 'draw',
                            granularity_km: granularity, granularity_auto_suggested: false,
                        },
                    });
                    return new Promise((resolve) => setTimeout(
                        () => resolve(new Response(payload, {
                            status: 200, headers: { 'Content-Type': 'application/json' },
                        })),
                        delayMs
                    ));
                }
                return originalFetch(url, opts);
            };
        }""",
        polygon_id,
    )

    page.evaluate("(id) => PolygonDrawing.updatePolygonGranularity(id, '1')", polygon_id)
    page.wait_for_timeout(50)  # ensure request #1 is in flight before #2 fires
    page.evaluate("(id) => PolygonDrawing.updatePolygonGranularity(id, '2')", polygon_id)

    page.wait_for_timeout(1000)  # long enough for both responses (incl. the 600ms delay) to land

    granularity_input = page.locator(f'.polygon-list-entry[data-id="{polygon_id}"] .polygon-granularity-input')
    expect(granularity_input).to_have_value("2")
