#!/usr/bin/env python3
"""N1 (review's "XSS half of the Critical") regression test.

GAP-V4-06 closed the *id* half of this: is_safe_polygon_filename_component()
now only accepts UUID-shaped strings, so a malicious id from an
attacker-controlled config.json (CR-01/CODE-08's load_project path) is
rejected before it ever reaches the client. The polygon *name* field is not
validated server-side at all, though (see satellite_planner.py's
load_project handler — poly.get("name", "Polygon") is passed through
unchecked) — so protection against a malicious name rests entirely on the
client's escapeHtml() call in polygon-drawing.js's list-rendering code
(`escapeHtml(p.name)`, ~line 883). This was previously unguarded by any
test, in either direction: nothing proved the escaping actually works, and
nothing would catch a future refactor (e.g. switching to a template literal
without escaping) silently reopening it.

Uses the draw-and-name UI flow (simpler to set up than round-tripping a
crafted project config.json through /load_project, and exercises the exact
same rendering code path) with a real event-handler-based XSS payload —
<script> tags inserted via innerHTML are inert per the HTML5 spec, so they
wouldn't actually prove anything either way; an onerror handler will only
fire if the payload lands in the DOM unescaped.
"""

import pytest
import requests
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e

XSS_PAYLOAD = '<img src=x onerror="window.__polygonXssFired=true">'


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


@pytest.mark.e2e
def test_polygon_name_with_html_payload_is_escaped_not_executed(page: Page, base_url: str):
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

    cx = box["x"] + box["width"] / 2
    cy = box["y"] + box["height"] / 2
    page.click("#polygonArmBtn")
    for vx, vy in [(cx, cy - 40), (cx + 40, cy + 30), (cx - 40, cy + 30)]:
        page.mouse.click(vx, vy)
        page.wait_for_timeout(120)
    page.click("#polygonFinishBtn")
    expect(page.locator("#polygonNameRow")).to_be_visible()
    page.fill("#polygonNameInput", XSS_PAYLOAD)
    page.click("#polygonNameSaveBtn")

    name_div = page.locator(".polygon-list-name")
    expect(name_div).to_be_visible(timeout=10000)

    # The payload's onerror handler must never have fired.
    assert page.evaluate("() => window.__polygonXssFired") is None

    # It must render as literal, visible text (proving escapeHtml() ran)...
    assert name_div.text_content() == XSS_PAYLOAD
    # ...not as a live <img> element inserted into the DOM.
    assert name_div.locator("img").count() == 0
    # ...and the markup itself must be HTML-entity-escaped, not raw.
    inner_html = name_div.inner_html()
    assert "<img" not in inner_html
    assert "&lt;img" in inner_html
