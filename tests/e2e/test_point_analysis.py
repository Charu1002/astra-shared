#!/usr/bin/env python3
"""
E2E tests for Point Analysis functionality.
"""

import pytest
from playwright.sync_api import Page, expect


@pytest.mark.e2e
class TestPointAnalysisForm:
    """Basic form tests for point analysis."""

    def test_form_loads(self, page: Page, base_url: str):
        """Verify main form page loads correctly."""
        page.goto(base_url)
        expect(page).to_have_title("NetSim Astra - Satellite Planning & RF Coverage Studio")

        # Check tabs are visible
        expect(page.locator("button[data-tab='constellation']")).to_be_visible()
        expect(page.locator("button[data-tab='rf']")).to_be_visible()
        expect(page.locator("button[data-tab='analysis']")).to_be_visible()

    def test_constellation_tab_has_fields(self, page: Page, base_url: str):
        """Verify constellation tab has expected input fields."""
        page.goto(base_url)
        page.click("button[data-tab='constellation']")

        # Check synthetic fields are visible
        expect(page.locator("input[name='num_planes']")).to_be_visible()
        expect(page.locator("input[name='sats_per_plane']")).to_be_visible()
        expect(page.locator("input[name='altitude_km']")).to_be_visible()
        expect(page.locator("input[name='inclination_deg']")).to_be_visible()

    def test_rf_tab_has_fields(self, page: Page, base_url: str):
        """Verify RF parameters tab has expected input fields."""
        page.goto(base_url)
        page.click("button[data-tab='rf']")

        expect(page.locator("input[name='eirp_dbw']")).to_be_visible()
        expect(page.locator("input[name='frequency_ghz']")).to_be_visible()
        expect(page.locator("input[name='beamwidth_deg']")).to_be_visible()

    def test_point_analysis_tab_has_fields(self, page: Page, base_url: str):
        """Verify point analysis fields are visible."""
        page.goto(base_url)
        page.click("button[data-tab='analysis']")

        # Coverage is the default mode - select Point Analysis
        page.click("label.mode-option:has-text('Point Analysis')")
        expect(page.locator("input[name='analysis_mode'][value='point']")).to_be_checked()
        expect(page.locator("input[name='point_lat']")).to_be_visible()
        expect(page.locator("input[name='point_lon']")).to_be_visible()
        expect(page.locator("input[name='point_min_el']")).to_be_visible()

    def test_can_fill_form_values(self, page: Page, base_url: str):
        """Test that form values can be filled."""
        page.goto(base_url)
        page.click("button[data-tab='constellation']")

        # Fill constellation params
        page.fill("input[name='num_planes']", "3")
        page.fill("input[name='sats_per_plane']", "8")
        page.fill("input[name='altitude_km']", "600")

        # Verify values stuck
        expect(page.locator("input[name='num_planes']")).to_have_value("3")
        expect(page.locator("input[name='sats_per_plane']")).to_have_value("8")
        expect(page.locator("input[name='altitude_km']")).to_have_value("600")

    def test_run_button_exists(self, page: Page, base_url: str):
        """Verify run simulation button exists."""
        page.goto(base_url)
        expect(page.locator("#runSimBtn")).to_be_visible()
        expect(page.locator("#runSimBtn")).to_have_text("Run Simulation")
