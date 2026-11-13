"""Spot Beams: "Single beam" / "Multibeam" radio buttons replace the old
"Enable Multibeam" checkbox.

The Multibeam radio keeps id="multibeam_enabled", so every reader of
#multibeam_enabled.checked (run params, project save, C/N columns, Earth-Fixed
controls) is unchanged. These checks cover the parts the radios add: one of the
two is always selected, the beam settings follow the choice, and project load
and reset select the right radio.
"""

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e


def _open_geo_manual(page: Page, base_url: str):
    page.goto(base_url)
    page.click("button[data-tab='constellation']")
    page.click("label.mode-option:has-text('GEO/IGSO Satellites')")
    expect(page.locator("#multibeam-section")).to_be_visible()


def _expect_mode(page: Page, multibeam: bool):
    if multibeam:
        expect(page.locator("#multibeam_enabled")).to_be_checked()
        expect(page.locator("#multibeam_single")).not_to_be_checked()
        expect(page.locator("#multibeam-config")).to_be_visible()
    else:
        expect(page.locator("#multibeam_single")).to_be_checked()
        expect(page.locator("#multibeam_enabled")).not_to_be_checked()
        expect(page.locator("#multibeam-config")).to_be_hidden()


def test_single_beam_is_selected_by_default(page: Page, base_url: str):
    _open_geo_manual(page, base_url)
    expect(page.locator(".beam-mode-title")).to_have_text(["Single beam", "Multibeam"])
    expect(page.locator(".beam-mode-desc")).to_have_text([
        "One beam, set on the RF Parameters tab. Output: C/N",
        "One row per beam below. Beams in the same frequency group interfere. Output: C/(I+N)",
    ])
    _expect_mode(page, multibeam=False)


def test_switching_between_single_beam_and_multibeam(page: Page, base_url: str):
    _open_geo_manual(page, base_url)
    page.click("label.beam-mode-option:has-text('Multibeam')")
    _expect_mode(page, multibeam=True)
    page.click("label.beam-mode-option:has-text('Single beam')")
    _expect_mode(page, multibeam=False)
    page.check("#multibeam_enabled")
    _expect_mode(page, multibeam=True)


def test_project_load_selects_the_saved_mode(page: Page, base_url: str):
    _open_geo_manual(page, base_url)
    page.evaluate("""() => populateForm({constellation: {mode: 'geo', geo: {source: 'manual',
        satellites: [{name: 'G', lon: 1, inc: 0}], multibeam_enabled: true}}, analysis: {mode: 'coverage'}})""")
    _expect_mode(page, multibeam=True)
    page.evaluate("""() => populateForm({constellation: {mode: 'geo', geo: {source: 'manual',
        satellites: [{name: 'G', lon: 1, inc: 0}], multibeam_enabled: false}}, analysis: {mode: 'coverage'}})""")
    _expect_mode(page, multibeam=False)


def test_reset_returns_to_single_beam(page: Page, base_url: str):
    _open_geo_manual(page, base_url)
    page.check("#multibeam_enabled")
    page.evaluate("() => resetFormToDefaults()")
    page.click("button[data-tab='constellation']")
    page.click("label.mode-option:has-text('GEO/IGSO Satellites')")
    _expect_mode(page, multibeam=False)


def test_leaving_geo_mode_switches_back_to_single_beam(page: Page, base_url: str):
    _open_geo_manual(page, base_url)
    page.check("#multibeam_enabled")
    page.click("label.mode-option:has-text('TLE-Based Satellites')")
    page.click("label.mode-option:has-text('GEO/IGSO Satellites')")
    _expect_mode(page, multibeam=False)
