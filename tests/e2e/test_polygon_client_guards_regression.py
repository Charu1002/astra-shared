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
    page.click("button.aoi-mode-option[data-aoi-mode='polygon']")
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


def _switch_to_import_tab(page: Page, base_url: str):
    page.goto(base_url)
    page.wait_for_load_state("networkidle")
    page.click("button[data-tab='analysis']")
    page.click("label.mode-option:has-text('Coverage Prediction')")
    page.click("button.aoi-mode-option[data-aoi-mode='polygon']")
    expect(page.locator("#polygon-aoi-section")).to_have_class("aoi-sub-fields active")
    page.click("label.polygon-source-option:has-text('Import Polygon')")
    expect(page.locator("#polygon-import-fields")).to_have_class(re.compile(r"\bactive\b"))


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


@pytest.mark.e2e
def test_deleting_an_imported_polygon_removes_it_from_the_globe(page: Page, base_url: str, tmp_path):
    """veeresh reported: deleting a DRAWN polygon removes it from both the
    list and the globe, but deleting an IMPORTED polygon only removes it from
    the list -- its shape stays stuck on the globe.

    Root cause: drawn polygons render via renderSavedPolygonPreview(), which
    indexes its Cesium entities by polygon id in savedPolygonEntities --
    exactly what deletePolygon() already knew how to clean up. Imported
    polygons instead rendered via renderImportPreview()'s own orange
    entities, pushed into a flat, id-unaware previewEntities list with no way
    to remove just one of them. Fixed by also indexing import-preview
    entities by polygon id (importPreviewEntitiesById) and having
    deletePolygon() clean those up too.
    """
    _switch_to_import_tab(page, base_url)

    geojson_path = tmp_path / "import_delete_test.geojson"
    geojson_path.write_text(
        '{"type": "Feature", "properties": {"name": "ImportedRegion"}, '
        '"geometry": {"type": "Polygon", "coordinates": [[[10.0, 10.0], [10.1, 10.0], '
        '[10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]]}}'
    )

    page.set_input_files("#polygonImportFile", str(geojson_path))
    page.click("#polygonImportBtn")

    entry = page.locator(".polygon-list-entry", has_text="ImportedRegion")
    expect(entry).to_be_visible(timeout=10000)
    polygon_id = entry.get_attribute("data-id")

    canvas = page.locator("#polygonCesiumContainer canvas").first
    expect(canvas).to_be_visible(timeout=15000)
    page.wait_for_timeout(500)  # let the import-preview flyTo/render settle

    before = page.evaluate("() => PolygonDrawing._debugPolygonEntityCount()")
    assert before >= 1, "expected the imported polygon's preview shape to be on the globe"

    page.click(f'.polygon-list-entry[data-id="{polygon_id}"] .polygon-list-action-btn.remove')
    expect(page.locator("#confirmOverlay")).to_have_class(re.compile(r"\bshow\b"))
    page.click("#confirmOk")
    page.wait_for_timeout(500)

    after = page.evaluate("() => PolygonDrawing._debugPolygonEntityCount()")
    assert after < before, (
        f"deleting the imported polygon should remove its shape from the globe "
        f"(entity count before={before}, after={after})"
    )
    expect(page.locator(f'.polygon-list-entry[data-id="{polygon_id}"]')).to_have_count(0)


@pytest.mark.e2e
def test_a_second_import_keeps_the_first_import_framed_on_the_globe(page: Page, base_url: str, tmp_path):
    """veeresh reported: after the delete fix above, importing a SECOND
    geojson file made the FIRST imported polygon's shape disappear from the
    globe (it stayed correctly in the list, and its entity was never actually
    removed -- _debugPolygonEntityCount() proved that). The real cause:
    renderImportPreview()'s camera flyTo always targeted only the newest
    batch's first ring at a fixed altitude, so a second import far from the
    first could easily fly the camera to a view that no longer includes the
    first shape at all -- indistinguishable from "it got removed" to a user
    just looking at the globe. Fixed by flying to frame every polygon-shaped
    entity currently on the globe (viewer.flyTo(entities)), not just the
    latest import.
    """
    _switch_to_import_tab(page, base_url)

    file_a = tmp_path / "region_a.geojson"
    file_b = tmp_path / "region_b.geojson"
    file_a.write_text(
        '{"type": "Feature", "properties": {"name": "RegionA"}, '
        '"geometry": {"type": "Polygon", "coordinates": [[[10.0, 10.0], [10.1, 10.0], '
        '[10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]]}}'
    )
    file_b.write_text(
        '{"type": "Feature", "properties": {"name": "RegionB"}, '
        '"geometry": {"type": "Polygon", "coordinates": [[[20.0, 20.0], [20.1, 20.0], '
        '[20.1, 20.1], [20.0, 20.1], [20.0, 20.0]]]}}'
    )

    page.set_input_files("#polygonImportFile", str(file_a))
    page.click("#polygonImportBtn")
    expect(page.locator(".polygon-list-entry", has_text="RegionA")).to_be_visible(timeout=10000)
    canvas = page.locator("#polygonCesiumContainer canvas").first
    expect(canvas).to_be_visible(timeout=15000)
    page.wait_for_timeout(1000)

    page.set_input_files("#polygonImportFile", str(file_b))
    page.click("#polygonImportBtn")
    expect(page.locator(".polygon-list-entry", has_text="RegionB")).to_be_visible(timeout=10000)
    page.wait_for_timeout(4000)  # let the flyTo animation to the combined view finish

    entity_count = page.evaluate("() => PolygonDrawing._debugPolygonEntityCount()")
    assert entity_count >= 2, f"both imported shapes should still be entities on the globe, got {entity_count}"

    a_in_view = page.evaluate("() => PolygonDrawing._debugIsLonLatInView(10.05, 10.05)")
    b_in_view = page.evaluate("() => PolygonDrawing._debugIsLonLatInView(20.05, 20.05)")
    assert a_in_view, "RegionA (the first import) should still be visible in the camera's view after importing RegionB"
    assert b_in_view, "RegionB (the just-imported polygon) should be visible in the camera's view"

    assert page.locator(".polygon-list-entry").count() == 2


@pytest.mark.e2e
def test_switching_source_tabs_with_existing_polygons_warns_and_clears(page: Page, base_url: str, tmp_path):
    """Superseded requirement (2026-09-19): Draw Polygon and Import Polygon
    produce different kinds of polygons (editable vs. read-only-imported), so
    carrying either set into the other tab is no longer allowed -- switching
    source with existing polygons now warns and, on confirm, clears every
    polygon (list, globe, and server-side) before the switch completes.

    This replaces the older expectation (see git history) that an earlier
    imported polygon must survive a Draw <-> Import tab switch -- that was a
    deliberate bug fix at the time, but the product requirement has since
    changed to the opposite: no polygons may be retained across a source
    switch.
    """
    _switch_to_import_tab(page, base_url)

    file_old = tmp_path / "region_old.geojson"
    file_new = tmp_path / "region_new.geojson"
    file_old.write_text(
        '{"type": "Feature", "properties": {"name": "OldImport"}, '
        '"geometry": {"type": "Polygon", "coordinates": [[[10.0, 10.0], [10.1, 10.0], '
        '[10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]]}}'
    )
    file_new.write_text(
        '{"type": "Feature", "properties": {"name": "NewImport"}, '
        '"geometry": {"type": "Polygon", "coordinates": [[[30.0, 30.0], [30.1, 30.0], '
        '[30.1, 30.1], [30.0, 30.1], [30.0, 30.0]]]}}'
    )

    page.set_input_files("#polygonImportFile", str(file_old))
    page.click("#polygonImportBtn")
    expect(page.locator(".polygon-list-entry", has_text="OldImport")).to_be_visible(timeout=10000)
    canvas = page.locator("#polygonCesiumContainer canvas").first
    expect(canvas).to_be_visible(timeout=15000)
    page.wait_for_timeout(1000)

    # Switching to Draw with an existing polygon must warn before clearing.
    page.click("label.polygon-source-option:has-text('Draw Polygon')")
    expect(page.locator("#confirmOverlay")).to_have_class(re.compile(r"\bshow\b"))
    page.click("#confirmOk")
    page.wait_for_timeout(300)

    # OldImport is gone -- list and globe both cleared by the confirmed switch.
    expect(page.locator(".polygon-list-entry")).to_have_count(0)

    # Switching back to Import (nothing left to warn about) then importing a
    # new file should not resurrect OldImport.
    page.click("label.polygon-source-option:has-text('Import Polygon')")
    page.wait_for_timeout(300)
    page.set_input_files("#polygonImportFile", str(file_new))
    page.click("#polygonImportBtn")
    expect(page.locator(".polygon-list-entry", has_text="NewImport")).to_be_visible(timeout=10000)
    page.wait_for_timeout(4000)  # let the baseline fetch + flyTo settle

    new_in_view = page.evaluate("() => PolygonDrawing._debugIsLonLatInView(30.05, 30.05)")
    assert new_in_view, "NewImport should be visible in the camera's view"

    assert page.locator(".polygon-list-entry").count() == 1


@pytest.mark.e2e
def test_switching_source_tabs_cancel_keeps_existing_polygons_and_tab(page: Page, base_url: str, tmp_path):
    """Declining the clear-on-switch warning must leave both the polygon and
    the originally-selected tab untouched -- the radio selection the browser
    already flipped before the 'change' handler ran needs to be reverted.
    """
    _switch_to_import_tab(page, base_url)

    file_old = tmp_path / "region_old.geojson"
    file_old.write_text(
        '{"type": "Feature", "properties": {"name": "OldImport"}, '
        '"geometry": {"type": "Polygon", "coordinates": [[[10.0, 10.0], [10.1, 10.0], '
        '[10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]]}}'
    )
    page.set_input_files("#polygonImportFile", str(file_old))
    page.click("#polygonImportBtn")
    expect(page.locator(".polygon-list-entry", has_text="OldImport")).to_be_visible(timeout=10000)
    page.wait_for_timeout(1000)

    page.click("label.polygon-source-option:has-text('Draw Polygon')")
    expect(page.locator("#confirmOverlay")).to_have_class(re.compile(r"\bshow\b"))
    page.click("#confirmCancel")
    page.wait_for_timeout(300)

    expect(page.locator(".polygon-list-entry", has_text="OldImport")).to_be_visible()
    assert page.evaluate(
        "() => document.querySelector('input[name=\"polygon_source\"]:checked').value"
    ) == "import"
    expect(page.locator("#polygon-import-fields")).to_have_class(re.compile(r"\bactive\b"))
