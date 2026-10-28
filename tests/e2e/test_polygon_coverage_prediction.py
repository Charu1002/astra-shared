#!/usr/bin/env python3
"""
E2E tests for the Polygon-Based Coverage Prediction "Create / Edit on Globe"
drawing UI. Follows the pattern in test_coverage_prediction.py.

These drive a real Cesium globe in a real browser (Playwright/Chromium) — the
only realistic way to verify the ScreenSpaceEventHandler click-to-vertex flow,
since it depends on WebGL canvas coordinates that can't be unit tested.
"""

import json

import pytest
import requests
from playwright.sync_api import Page, expect

# Polygon-Based Coverage Prediction keeps drawn/imported polygons in TWO places:
# an in-memory session list (us.coverage_polygons, shared across every test that
# runs against this session-scoped server) and a .geojson file per polygon under
# projects/{user}/Current/. Both must be cleared between tests, or a later test's
# "N polygons" assertions see leftovers from an earlier test — the server is one
# long-lived subprocess for the whole e2e run (see conftest.py's flask_server
# fixture), so state genuinely persists across test functions unless we clear it
# via the app's own DELETE /polygon/<id> route (not just deleting files on disk,
# which was the file-diff-only version of this fixture before — the in-memory
# list survived that and leaked into later tests).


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


def _open_polygon_aoi(page: Page, base_url: str):
    page.goto(base_url)
    page.click("button[data-tab='analysis']")
    page.click("label.mode-option:has-text('Coverage Prediction')")
    page.click("label.aoi-mode-option:has-text('Polygon')")
    expect(page.locator("#polygon-aoi-section")).to_have_class("aoi-sub-fields active")


@pytest.mark.e2e
class TestPolygonAoiToggle:
    def test_selecting_polygon_mode_shows_polygon_section_and_hides_legacy_fields(self, page: Page, base_url: str):
        _open_polygon_aoi(page, base_url)
        expect(page.locator("#legacy-aoi-fields")).to_have_class("aoi-sub-fields")
        expect(page.locator("#polygon-draw-fields")).to_be_visible()
        expect(page.locator("#polygonLoadGlobeBtn")).to_be_visible()

    def test_switching_back_to_country_preset_restores_legacy_fields(self, page: Page, base_url: str):
        _open_polygon_aoi(page, base_url)
        page.click("label.aoi-mode-option:has-text('Country Preset')")
        expect(page.locator("#legacy-aoi-fields")).to_have_class("aoi-sub-fields active")
        expect(page.locator("#polygon-aoi-section")).to_have_class("aoi-sub-fields")


@pytest.mark.e2e
class TestPolygonSourceToggle:
    def test_import_option_shows_file_input(self, page: Page, base_url: str):
        _open_polygon_aoi(page, base_url)
        page.click("label.polygon-source-option:has-text('Import Polygon')")
        expect(page.locator("#polygon-import-fields")).to_have_class("polygon-source-sub-fields active")
        expect(page.locator("#polygonImportFile")).to_be_visible()

    def test_manual_coordinates_option_is_removed(self, page: Page, base_url: str):
        _open_polygon_aoi(page, base_url)
        expect(page.locator('input[name="polygon_source"][value="manual"]')).to_have_count(0)
        expect(page.locator("label.polygon-source-option")).to_have_count(2)

    def test_chosen_file_and_status_clear_on_switch(self, page: Page, base_url: str, tmp_path):
        # Regression: <input type="file"> keeps its selection until explicitly
        # cleared -- switching Draw Polygon -> Import Polygon and back used to
        # leave a previously-chosen file (and its stale status text) in place.
        _open_polygon_aoi(page, base_url)
        page.click("label.polygon-source-option:has-text('Import Polygon')")

        geojson_path = tmp_path / "square.geojson"
        geojson_path.write_text(
            json.dumps(
                {
                    "type": "Feature",
                    "properties": {"name": "Square"},
                    "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]},
                }
            ),
            encoding="utf-8",
        )
        page.set_input_files("#polygonImportFile", str(geojson_path))
        assert page.evaluate("() => document.getElementById('polygonImportFile').files.length") == 1
        page.evaluate("() => { document.getElementById('polygonImportStatus').textContent = 'Imported 1 polygon.'; }")

        page.click("label.polygon-source-option:has-text('Draw Polygon')")
        page.click("label.polygon-source-option:has-text('Import Polygon')")

        assert page.evaluate("() => document.getElementById('polygonImportFile').files.length") == 0
        assert page.evaluate("() => document.getElementById('polygonImportStatus').textContent") == ""

    def test_clear_button_resets_chosen_file_and_status(self, page: Page, base_url: str, tmp_path):
        # veeresh (2026-09-22): Import Polygon's file picker/actions were
        # restyled to match the Custom Pattern (antenna) upload UI, including
        # a Clear button -- same idea as custom_pattern_clear_btn, scoped to
        # just resetting the file picker (not any already-imported polygon).
        _open_polygon_aoi(page, base_url)
        page.click("label.polygon-source-option:has-text('Import Polygon')")

        geojson_path = tmp_path / "square.geojson"
        geojson_path.write_text(
            json.dumps(
                {
                    "type": "Feature",
                    "properties": {"name": "Square"},
                    "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]},
                }
            ),
            encoding="utf-8",
        )
        page.set_input_files("#polygonImportFile", str(geojson_path))
        assert page.evaluate("() => document.getElementById('polygonImportFile').files.length") == 1

        page.click("#polygonImportClearBtn")

        assert page.evaluate("() => document.getElementById('polygonImportFile').files.length") == 0
        expect(page.locator("#polygonImportStatus")).to_have_text("Cleared.")


def _save_polygon_via_api(page: Page, name: str, coords: list):
    return page.evaluate(
        """([name, coords]) => fetch('/polygon/save', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({name, coords})
        }).then(r => r.json())""",
        [name, coords],
    )


SQUARE_COORDS = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]  # ~12,309 km^2 -> 5 km bucket
SMALL_SQUARE_COORDS = [[0.0, 0.0], [0.05, 0.0], [0.05, 0.05], [0.0, 0.05], [0.0, 0.0]]  # ~30.8 km^2 -> 0.5 km bucket
BIG_SQUARE_COORDS = [[20.0, 20.0], [40.0, 20.0], [40.0, 40.0], [20.0, 40.0], [20.0, 20.0]]  # >20,000 km^2 -> 10 km bucket


@pytest.mark.e2e
class TestPolygonGridGranularityField:
    """Grid Granularity (name="grid_granularity_km") is shared with the legacy
    rectangular AOI grid but unread by a polygon run -- it must stay disabled
    in Polygon AOI mode and mirror each polygon's own auto-suggested value,
    without misrepresenting a run of polygons with different granularities as
    a single shared number (see Polygon_based_coverage4.md's GUI fixes)."""

    def test_enabled_by_default_before_polygon_mode_is_selected(self, page: Page, base_url: str):
        # Regression: renderPolygonList() (which drives this field's disabled
        # state) runs unconditionally on every page load, before any AOI mode
        # has been chosen -- an earlier version of the disable logic didn't
        # check the current mode and disabled this field for every user on
        # every page load, including the default (non-polygon) Country Preset
        # mode, breaking normal rectangular-AOI coverage runs entirely.
        page.goto(base_url)
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")
        expect(page.locator('[name="grid_granularity_km"]')).to_be_enabled()

    def test_disabled_with_no_polygons(self, page: Page, base_url: str):
        _open_polygon_aoi(page, base_url)
        expect(page.locator('[name="grid_granularity_km"]')).to_be_disabled()

    def test_syncs_to_single_polygon_and_re_enables_on_mode_switch(self, page: Page, base_url: str):
        _open_polygon_aoi(page, base_url)
        field = page.locator('[name="grid_granularity_km"]')

        _save_polygon_via_api(page, "Square", SQUARE_COORDS)
        page.evaluate("() => window.PolygonDrawing.refreshPolygonListFromServer()")

        expect(field).to_be_disabled()
        expect(field).to_have_value("5")

        page.click("label.aoi-mode-option:has-text('Country Preset')")
        expect(field).to_be_enabled()

    def test_placeholder_shows_short_range_when_polygons_differ(self, page: Page, base_url: str):
        # Regression: the placeholder used to be a long sentence that got
        # visually clipped by the field's fixed width -- it must stay short
        # enough to actually be readable, with the full explanation moved to
        # the title tooltip instead.
        _open_polygon_aoi(page, base_url)
        field = page.locator('[name="grid_granularity_km"]')

        _save_polygon_via_api(page, "Small", SMALL_SQUARE_COORDS)
        _save_polygon_via_api(page, "Big", BIG_SQUARE_COORDS)
        page.evaluate("() => window.PolygonDrawing.refreshPolygonListFromServer()")

        expect(field).to_have_value("")
        placeholder = field.get_attribute("placeholder") or ""
        assert "0.5" in placeholder and "10" in placeholder
        assert len(placeholder) <= 15, f"placeholder too long, will clip: {placeholder!r}"
        assert "varies" in (field.get_attribute("title") or "").lower()


@pytest.mark.e2e
class TestPolygonPerPolygonGranularityEdit:
    def test_edit_granularity_updates_row_and_clears_auto_tag(self, page: Page, base_url: str):
        _open_polygon_aoi(page, base_url)
        _save_polygon_via_api(page, "Square", SQUARE_COORDS)
        page.evaluate("() => window.PolygonDrawing.refreshPolygonListFromServer()")

        row_input = page.locator(".polygon-granularity-input").first
        expect(row_input).to_have_value("5")
        expect(page.locator(".polygon-granularity-auto")).to_be_visible()

        row_input.fill("3.5")
        row_input.dispatch_event("change")

        expect(page.locator(".polygon-granularity-input").first).to_have_value("3.5")
        expect(page.locator(".polygon-granularity-auto")).to_have_count(0)


@pytest.mark.e2e
class TestDrawOnGlobe:
    def test_load_globe_opens_panel_and_renders_cesium_canvas(self, page: Page, base_url: str):
        _open_polygon_aoi(page, base_url)
        page.click("#polygonLoadGlobeBtn")
        expect(page.locator("#polygonDrawPanel")).to_have_class("polygon-draw-panel open")
        expect(page.locator("#polygonCesiumContainer canvas").first).to_be_visible(timeout=15000)

    def test_draw_three_vertices_finish_and_save_polygon(self, page: Page, base_url: str):
        console_errors = []
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

        _open_polygon_aoi(page, base_url)
        page.click("#polygonLoadGlobeBtn")
        canvas = page.locator("#polygonCesiumContainer canvas").first
        expect(canvas).to_be_visible(timeout=15000)

        page.click("#polygonArmBtn")
        expect(page.locator("#polygonFinishBtn")).to_be_visible()

        box = canvas.bounding_box()
        assert box is not None
        cx = box["x"] + box["width"] / 2
        cy = box["y"] + box["height"] / 2

        # Three well-separated points around the canvas center form a simple
        # (non-self-intersecting) triangle on the visible globe hemisphere.
        vertices = [
            (cx, cy - 80),
            (cx + 90, cy + 60),
            (cx - 90, cy + 60),
        ]
        for vx, vy in vertices:
            page.mouse.click(vx, vy)
            page.wait_for_timeout(150)

        expect(page.locator("#polygonDrawStatus")).to_contain_text("3 vertices placed")

        page.click("#polygonFinishBtn")
        expect(page.locator("#polygonNameRow")).to_be_visible()
        page.fill("#polygonNameInput", "E2E_Test_Polygon")
        page.click("#polygonNameSaveBtn")

        expect(page.locator(".polygon-list-entry", has_text="E2E_Test_Polygon")).to_be_visible(timeout=10000)
        expect(page.locator("#polygonDrawErrors")).not_to_have_class("polygon-draw-errors visible")

        hidden_json = page.locator("#coverage_polygons_json").input_value()
        assert "E2E_Test_Polygon" in hidden_json
        assert "geojson_file" in hidden_json

        # Filter out Cesium Ion asset-loading noise, expected in this test
        # environment since no real Cesium ion token is configured (TESTING=1 /
        # dev auth bypass) — unrelated to the drawing UI's own correctness.
        # Ion's 401 surfaces both as a resource-load message and as its own
        # minified internal error class name in the console.
        noise_markers = ("favicon", "401", "cesium", "ion", "jte")
        real_errors = [e for e in console_errors if not any(m in e.lower() for m in noise_markers)]
        assert real_errors == [], f"Unexpected browser console errors: {real_errors}"

    def test_drag_existing_vertex_moves_it_without_adding_a_new_one(self, page: Page, base_url: str):
        # Regression test for the vertex-drag feature: pressing down on an
        # existing vertex point and moving the mouse should reposition that
        # vertex in place, not add a 4th vertex and not move the others.
        _open_polygon_aoi(page, base_url)
        page.click("#polygonLoadGlobeBtn")
        canvas = page.locator("#polygonCesiumContainer canvas").first
        expect(canvas).to_be_visible(timeout=15000)

        page.click("#polygonArmBtn")
        expect(page.locator("#polygonFinishBtn")).to_be_visible()

        box = canvas.bounding_box()
        assert box is not None
        cx = box["x"] + box["width"] / 2
        cy = box["y"] + box["height"] / 2

        vertices = [
            (cx, cy - 80),
            (cx + 90, cy + 60),
            (cx - 90, cy + 60),
        ]
        for vx, vy in vertices:
            page.mouse.click(vx, vy)
            page.wait_for_timeout(150)

        expect(page.locator("#polygonDrawStatus")).to_contain_text("3 vertices placed")

        before = page.evaluate("() => window.PolygonDrawing._debugVertexLonLat()")
        assert len(before) == 3

        # Drag vertex 0 (top point) to a new screen position.
        vx0, vy0 = vertices[0]
        target_x, target_y = vx0 + 60, vy0 - 40
        page.mouse.move(vx0, vy0)
        page.wait_for_timeout(100)
        page.mouse.down()
        page.mouse.move(target_x, target_y, steps=10)
        page.wait_for_timeout(100)
        page.mouse.up()
        page.wait_for_timeout(150)

        after = page.evaluate("() => window.PolygonDrawing._debugVertexLonLat()")
        assert len(after) == 3, "Dragging a vertex must not add or remove vertices"

        lon0_before, lat0_before = before[0]
        lon0_after, lat0_after = after[0]
        assert abs(lon0_after - lon0_before) > 0.01 or abs(lat0_after - lat0_before) > 0.01, (
            f"Dragged vertex did not move: before={before[0]}, after={after[0]}"
        )
        assert after[1] == before[1], "Vertex 1 should be unaffected by dragging vertex 0"
        assert after[2] == before[2], "Vertex 2 should be unaffected by dragging vertex 0"

        # Still armed with exactly 3 vertices — the drag must not have been
        # misread as "finish drawing" or "place a new vertex".
        expect(page.locator("#polygonDrawStatus")).to_contain_text("3 vertices placed")
        expect(page.locator("#polygonFinishBtn")).to_be_visible()

        # The moved geometry should still be a valid, saveable triangle.
        page.click("#polygonFinishBtn")
        expect(page.locator("#polygonNameRow")).to_be_visible()
        page.fill("#polygonNameInput", "E2E_Dragged_Polygon")
        page.click("#polygonNameSaveBtn")
        expect(page.locator(".polygon-list-entry", has_text="E2E_Dragged_Polygon")).to_be_visible(timeout=10000)

    def test_previously_saved_polygon_stays_visible_while_drawing_another(self, page: Page, base_url: str):
        # Regression test for veeresh's 2026-07-14 report: after Finish saved a
        # polygon, clearDrawingState() removed the in-progress cyan entities but
        # nothing static replaced them, so a previously-saved polygon vanished
        # from the globe the moment you started drawing the next one.
        _open_polygon_aoi(page, base_url)
        page.click("#polygonLoadGlobeBtn")
        canvas = page.locator("#polygonCesiumContainer canvas").first
        expect(canvas).to_be_visible(timeout=15000)
        box = canvas.bounding_box()

        def draw_triangle(offset_x, name):
            cx, cy = box["x"] + box["width"] / 2 + offset_x, box["y"] + box["height"] / 2
            page.click("#polygonArmBtn")
            for vx, vy in [(cx, cy - 40), (cx + 40, cy + 30), (cx - 40, cy + 30)]:
                page.mouse.click(vx, vy)
                page.wait_for_timeout(120)
            page.click("#polygonFinishBtn")
            expect(page.locator("#polygonNameRow")).to_be_visible()
            page.fill("#polygonNameInput", name)
            page.click("#polygonNameSaveBtn")
            expect(page.locator(".polygon-list-entry", has_text=name)).to_be_visible(timeout=10000)

        draw_triangle(-100, "First_Polygon")

        entity_count_after_first = page.evaluate("() => window.PolygonDrawing._debugPolygonEntityCount()")
        assert entity_count_after_first >= 1, (
            f"First polygon's static preview should render immediately after save, got {entity_count_after_first} entities"
        )

        draw_triangle(100, "Second_Polygon")

        entity_count_after_second = page.evaluate("() => window.PolygonDrawing._debugPolygonEntityCount()")
        assert entity_count_after_second >= 2, (
            "Both polygons should be visible on the globe after drawing a second one — "
            f"got {entity_count_after_second} entities (first polygon's preview likely disappeared)"
        )

    def test_finish_with_two_vertices_shows_validation_error(self, page: Page, base_url: str):
        _open_polygon_aoi(page, base_url)
        page.click("#polygonLoadGlobeBtn")
        canvas = page.locator("#polygonCesiumContainer canvas").first
        expect(canvas).to_be_visible(timeout=15000)

        page.click("#polygonArmBtn")
        box = canvas.bounding_box()
        cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.click(cx, cy - 50)
        page.wait_for_timeout(100)
        page.mouse.click(cx + 50, cy + 50)
        page.wait_for_timeout(100)

        page.click("#polygonFinishBtn")
        expect(page.locator("#polygonDrawErrors")).to_contain_text("three vertices")

    def test_undo_last_point_removes_a_vertex(self, page: Page, base_url: str):
        _open_polygon_aoi(page, base_url)
        page.click("#polygonLoadGlobeBtn")
        canvas = page.locator("#polygonCesiumContainer canvas").first
        expect(canvas).to_be_visible(timeout=15000)

        page.click("#polygonArmBtn")
        box = canvas.bounding_box()
        cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.click(cx, cy - 50)
        page.wait_for_timeout(100)
        page.mouse.click(cx + 50, cy + 50)
        page.wait_for_timeout(100)
        expect(page.locator("#polygonDrawStatus")).to_contain_text("2 vertices placed")

        page.click("#polygonUndoBtn")
        expect(page.locator("#polygonDrawStatus")).to_contain_text("1 vertex placed")

    def test_cancel_resets_drawing_state(self, page: Page, base_url: str):
        _open_polygon_aoi(page, base_url)
        page.click("#polygonLoadGlobeBtn")
        canvas = page.locator("#polygonCesiumContainer canvas").first
        expect(canvas).to_be_visible(timeout=15000)

        page.click("#polygonArmBtn")
        box = canvas.bounding_box()
        cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.click(cx, cy)
        page.wait_for_timeout(100)

        page.click("#polygonCancelBtn")
        expect(page.locator("#polygonArmBtn")).to_be_visible()
        expect(page.locator("#polygonFinishBtn")).to_be_hidden()

    def test_close_globe_hides_panel(self, page: Page, base_url: str):
        _open_polygon_aoi(page, base_url)
        page.click("#polygonLoadGlobeBtn")
        expect(page.locator("#polygonDrawPanel")).to_have_class("polygon-draw-panel open")
        page.click("#polygonCloseGlobeBtn")
        expect(page.locator("#polygonDrawPanel")).to_have_class("polygon-draw-panel")


@pytest.mark.e2e
class TestImportPolygon:
    def test_import_geojson_shows_read_only_preview(self, page: Page, base_url: str, tmp_path):
        geojson_path = tmp_path / "bengaluru.geojson"
        geojson_path.write_text(
            """{
                "type": "Feature",
                "properties": {"name": "Bengaluru_Import_Test"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[77.5, 12.9], [77.6, 12.9], [77.6, 13.0], [77.5, 13.0], [77.5, 12.9]]]
                }
            }""",
            encoding="utf-8",
        )

        _open_polygon_aoi(page, base_url)
        page.click("label.polygon-source-option:has-text('Import Polygon')")
        page.set_input_files("#polygonImportFile", str(geojson_path))
        page.click("#polygonImportBtn")

        expect(page.locator("#polygonImportStatus")).to_contain_text("Imported 1 polygon", timeout=10000)
        expect(page.locator(".polygon-list-entry", has_text="Bengaluru_Import_Test")).to_be_visible()

        # Preview panel opens automatically, read-only (no draw toolbar controls).
        expect(page.locator("#polygonDrawPanel")).to_have_class("polygon-draw-panel open")
        expect(page.locator("#polygonCesiumContainer canvas").first).to_be_visible(timeout=15000)
        expect(page.locator("#polygonDrawToolbar")).to_be_hidden()

    def test_second_import_preview_does_not_replace_first(self, page: Page, base_url: str, tmp_path):
        # Regression test: renderImportPreview() used to clearPreviewEntities()
        # on every call, so importing a 2nd polygon wiped the 1st import's
        # orange preview off the globe even though the Polygon List correctly
        # showed both. The preview must accumulate across imports, matching
        # what the list already does.
        def write_geojson(name, coords):
            path = tmp_path / f"{name}.geojson"
            path.write_text(
                json.dumps(
                    {
                        "type": "Feature",
                        "properties": {"name": name},
                        "geometry": {"type": "Polygon", "coordinates": [coords]},
                    }
                ),
                encoding="utf-8",
            )
            return path

        first = write_geojson(
            "First_Import", [[77.5, 12.9], [77.6, 12.9], [77.6, 13.0], [77.5, 13.0], [77.5, 12.9]]
        )
        second = write_geojson(
            "Second_Import", [[10.5, 45.9], [10.6, 45.9], [10.6, 46.0], [10.5, 46.0], [10.5, 45.9]]
        )

        _open_polygon_aoi(page, base_url)
        page.click("label.polygon-source-option:has-text('Import Polygon')")

        page.set_input_files("#polygonImportFile", str(first))
        page.click("#polygonImportBtn")
        expect(page.locator("#polygonImportStatus")).to_contain_text("Imported 1 polygon", timeout=10000)
        expect(page.locator("#polygonCesiumContainer canvas").first).to_be_visible(timeout=15000)

        entity_count_after_first = page.evaluate("() => window.PolygonDrawing._debugPolygonEntityCount()")
        assert entity_count_after_first >= 1

        page.set_input_files("#polygonImportFile", str(second))
        page.click("#polygonImportBtn")
        expect(page.locator("#polygonImportStatus")).to_contain_text("Imported 1 polygon", timeout=10000)

        expect(page.locator(".polygon-list-entry", has_text="First_Import")).to_be_visible()
        expect(page.locator(".polygon-list-entry", has_text="Second_Import")).to_be_visible()

        entity_count_after_second = page.evaluate("() => window.PolygonDrawing._debugPolygonEntityCount()")
        assert entity_count_after_second >= 2, (
            "Both imported polygons should remain visible in the preview after a 2nd import — "
            f"got {entity_count_after_second} entities (first import's preview likely disappeared)"
        )

    def test_import_rejects_malformed_file(self, page: Page, base_url: str, tmp_path):
        bad_path = tmp_path / "not_geojson.geojson"
        bad_path.write_text("this is not json", encoding="utf-8")

        _open_polygon_aoi(page, base_url)
        page.click("label.polygon-source-option:has-text('Import Polygon')")
        page.set_input_files("#polygonImportFile", str(bad_path))
        page.click("#polygonImportBtn")

        expect(page.locator("#polygonImportStatus")).to_contain_text("Unsupported file format", timeout=10000)
