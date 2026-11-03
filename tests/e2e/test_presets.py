#!/usr/bin/env python3
"""
E2E tests for country/state presets and mode toggles.
"""

import pytest
from playwright.sync_api import Page, expect


@pytest.mark.e2e
class TestCountryPresets:
    """Tests for country preset selection."""

    def test_japan_preset_loads_coordinates(self, page: Page, base_url: str):
        """Test Japan preset updates form coordinates."""
        page.goto(base_url)

        # Switch to coverage mode
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")

        # Select Japan
        page.select_option("select[name='country_preset']", "japan")
        page.wait_for_timeout(500)

        # Verify coordinates
        expect(page.locator("input[name='coverage_lat']")).to_have_value("36.2")
        expect(page.locator("input[name='coverage_lon']")).to_have_value("138.2")

    def test_india_preset_shows_state_dropdown(self, page: Page, base_url: str):
        """Test India preset shows state dropdown."""
        page.goto(base_url)

        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")

        # Initially state field should be hidden
        expect(page.locator("#state-field")).to_be_hidden()

        # Select India
        page.select_option("select[name='country_preset']", "india")

        # State field should become visible
        page.wait_for_selector("#state-field:not([style*='none'])", timeout=5000)
        expect(page.locator("#state-field")).to_be_visible()

    def test_indian_state_preset(self, page: Page, base_url: str):
        """Test Indian state preset updates coordinates."""
        page.goto(base_url)

        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")

        # Select India
        page.select_option("select[name='country_preset']", "india")
        page.wait_for_timeout(1000)  # Wait for state dropdown to populate

        # Select Delhi from the dropdown
        page.select_option("select[name='state_preset']", "delhi")
        page.wait_for_timeout(500)

        # Verify Delhi coordinates (28.7041, 77.1025 approximately)
        lat_value = page.input_value("input[name='coverage_lat']")
        lat = float(lat_value)
        assert 28 < lat < 29, f"Delhi latitude should be ~28.7, got {lat}"

    def test_custom_preset_shows_side_length_field(self, page: Page, base_url: str):
        """Test custom preset shows side length field."""
        page.goto(base_url)

        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")

        # Select a country first (hides side length)
        page.select_option("select[name='country_preset']", "japan")
        page.wait_for_timeout(300)

        # Side length field should be hidden for country presets
        expect(page.locator("#side-length-field")).to_be_hidden()

        # Switch to custom (empty value)
        page.select_option("select[name='country_preset']", "")
        page.wait_for_timeout(300)

        # Side length field should be visible for custom mode
        expect(page.locator("#side-length-field")).to_be_visible()


@pytest.mark.e2e
class TestModeToggles:
    """Tests for mode toggle functionality."""

    def test_constellation_mode_toggle(self, page: Page, base_url: str):
        """Test switching between synthetic and live modes."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Default is synthetic
        expect(page.locator("input[name='const_mode'][value='synthetic']")).to_be_checked()
        expect(page.locator("#synthetic-fields")).to_be_visible()
        expect(page.locator("#live-fields")).to_be_hidden()

        # Switch to live
        page.click("label.mode-option:has-text('TLE-Based Satellites')")
        expect(page.locator("input[name='const_mode'][value='live']")).to_be_checked()
        expect(page.locator("#synthetic-fields")).to_be_hidden()
        expect(page.locator("#live-fields")).to_be_visible()

        # Switch back to synthetic
        page.click("label.mode-option:has-text('Generate Synthetic')")
        expect(page.locator("input[name='const_mode'][value='synthetic']")).to_be_checked()
        expect(page.locator("#synthetic-fields")).to_be_visible()

    def test_analysis_mode_toggle(self, page: Page, base_url: str):
        """Test switching between point analysis and coverage prediction."""
        page.goto(base_url)
        page.click("button[data-tab='analysis']")

        # Default is coverage prediction
        expect(page.locator("input[name='analysis_mode'][value='coverage']")).to_be_checked()
        expect(page.locator("#coverage-fields")).to_be_visible()
        expect(page.locator("#point-fields")).to_be_hidden()

        # Switch to point
        page.click("label.mode-option:has-text('Point Analysis')")
        expect(page.locator("input[name='analysis_mode'][value='point']")).to_be_checked()
        expect(page.locator("#point-fields")).to_be_visible()
        expect(page.locator("#coverage-fields")).to_be_hidden()

        # Switch back to coverage
        page.click("label.mode-option:has-text('Coverage Prediction')")
        expect(page.locator("input[name='analysis_mode'][value='coverage']")).to_be_checked()
        expect(page.locator("#coverage-fields")).to_be_visible()

    def test_manual_geo_footprint_preserves_explicit_minus_110_across_mode_switch(
        self, page: Page, base_url: str
    ):
        """Manual GEO footprint keeps an explicitly typed threshold value."""
        page.goto(base_url)

        page.click("button[data-tab='constellation']")
        page.click("label.mode-option:has-text('GEO/IGSO Satellites')")
        expect(page.locator("input[name='const_mode'][value='geo']")).to_be_checked()
        expect(page.locator("input[name='geo_source'][value='manual']")).to_be_checked()

        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Satellite Footprint')")
        threshold = page.locator("input[name='rx_power_threshold_dbm']")
        expect(threshold).to_have_value("-115")

        threshold.fill("-110")
        expect(threshold).to_have_value("-110")

        page.click("label.mode-option:has-text('Coverage Prediction')")
        expect(page.locator("input[name='analysis_mode'][value='coverage']")).to_be_checked()

        page.click("label.mode-option:has-text('Satellite Footprint')")
        expect(page.locator("input[name='analysis_mode'][value='footprint']")).to_be_checked()
        expect(threshold).to_have_value("-110")
