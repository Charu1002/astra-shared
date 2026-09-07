#!/usr/bin/env python3
"""GAP-POLY-12 / H12: Polygon AOI + Multibeam CINR (GEO-only) must be rejected
at the client-side form check, not just the backend route (covered separately
in tests/test_polygon_constellation_modes.py::TestPolygonMultibeamRejection).

The client-side check lives in form-manager.js's collectFormData()/submit
handler: an alert() fires and the run never navigates away, mirroring the
server-side rejection in globe()'s GEO branch.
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
    _clear_all_polygons(base_url)
    yield
    _clear_all_polygons(base_url)


def test_geo_polygon_with_multibeam_blocked_by_client_side_alert(page: Page, base_url: str):
    page.goto(base_url)

    page.click("button[data-tab='analysis']")
    page.click("label.mode-option:has-text('Coverage Prediction')")
    page.click("label.aoi-mode-option:has-text('Polygon')")
    expect(page.locator("#polygon-aoi-section")).to_have_class("aoi-sub-fields active")

    # Draw one polygon (well above MIN_POLYGON_AREA_KM2 — see
    # test_polygon_coverage_prediction.py's draw pattern).
    page.click("#polygonLoadGlobeBtn")
    canvas = page.locator("#polygonCesiumContainer canvas").first
    expect(canvas).to_be_visible(timeout=15000)

    box = canvas.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    for _ in range(1):
        page.mouse.wheel(0, -600)
        page.wait_for_timeout(50)
    page.wait_for_timeout(300)

    cx = box["x"] + box["width"] / 2
    cy = box["y"] + box["height"] / 2
    page.click("#polygonArmBtn")
    for vx, vy in [(cx, cy - 40), (cx + 40, cy + 30), (cx - 40, cy + 30)]:
        page.mouse.click(vx, vy)
        page.wait_for_timeout(120)
    page.click("#polygonFinishBtn")
    expect(page.locator("#polygonNameRow")).to_be_visible()
    page.fill("#polygonNameInput", "MultibeamRejectTest")
    page.click("#polygonNameSaveBtn")
    expect(page.locator(".polygon-list-entry", has_text="MultibeamRejectTest")).to_be_visible(timeout=10000)

    # Switch to GEO mode and enable Multibeam CINR (both live on the
    # constellation tab, per test_full_workflow.py's tab-switch pattern).
    page.click("button[data-tab='constellation']")
    page.click("label.mode-option:has-text('GEO/IGSO Satellites')")
    page.check("#multibeam_enabled")

    dialog_messages = []
    page.on("dialog", lambda dialog: (dialog_messages.append(dialog.message), dialog.accept()))

    pages_before = len(page.context.pages)
    page.click("#runSimBtn")
    page.wait_for_timeout(1000)

    assert dialog_messages, "Expected a client-side alert() blocking Polygon+Multibeam, got none"
    assert "does not support Multibeam CINR mode" in dialog_messages[0], dialog_messages

    # The run must not have navigated anywhere — no new tab, still on the form.
    assert len(page.context.pages) == pages_before
    assert "/globe" not in page.url
