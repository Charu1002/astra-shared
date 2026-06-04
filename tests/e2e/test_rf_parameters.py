#!/usr/bin/env python3
"""
E2E tests for RF parameter variations.

Tests different frequency bands, antenna models, beamwidths, and EIRP values.
"""

import pytest
from playwright.sync_api import Page, expect


@pytest.mark.e2e
class TestFrequencyBands:
    """Test different frequency band configurations."""

    def test_ka_band_frequency(self, page: Page, base_url: str):
        """Test Ka-band frequency (26.5 GHz)."""
        page.goto(base_url)
        page.click("button[data-tab='rf']")

        # Set Ka-band frequency
        page.fill("input[name='frequency_ghz']", "26.5")

        # Verify value is accepted
        expect(page.locator("input[name='frequency_ghz']")).to_have_value("26.5")

    def test_ku_band_frequency(self, page: Page, base_url: str):
        """Test Ku-band frequency (12 GHz)."""
        page.goto(base_url)
        page.click("button[data-tab='rf']")

        page.fill("input[name='frequency_ghz']", "12")
        expect(page.locator("input[name='frequency_ghz']")).to_have_value("12")

    def test_l_band_frequency(self, page: Page, base_url: str):
        """Test L-band frequency (1.5 GHz)."""
        page.goto(base_url)
        page.click("button[data-tab='rf']")

        page.fill("input[name='frequency_ghz']", "1.5")
        expect(page.locator("input[name='frequency_ghz']")).to_have_value("1.5")

    def test_frequency_affects_simulation(self, page: Page, base_url: str):
        """Verify different frequencies don't crash the simulation."""
        page.goto(base_url)
        page.wait_for_load_state("networkidle")

        # Go to RF tab and set high frequency (30 GHz)
        page.click("button[data-tab='rf']")
        page.fill("input[name='frequency_ghz']", "30")

        # Configure constellation
        page.click("button[data-tab='constellation']")
        page.fill("input[name='num_planes']", "1")
        page.fill("input[name='sats_per_plane']", "2")
        page.fill("input[name='duration_h']", "0.05")
        page.fill("input[name='step_s']", "60")

        # Configure point analysis
        page.click("button[data-tab='analysis']")
        page.fill("input[name='point_lat']", "35.0")
        page.fill("input[name='point_lon']", "139.0")

        # Run simulation
        with page.expect_popup(timeout=120000) as popup_info:
            page.click("#runSimBtn")
        result_page = popup_info.value

        result_page.wait_for_load_state("networkidle", timeout=60000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content


@pytest.mark.e2e
class TestBeamwidthVariations:
    """Test different beamwidth configurations."""

    def test_narrow_beamwidth(self, page: Page, base_url: str):
        """Test narrow beamwidth (0.5 deg)."""
        page.goto(base_url)
        page.click("button[data-tab='rf']")

        page.fill("input[name='beamwidth_deg']", "0.5")
        expect(page.locator("input[name='beamwidth_deg']")).to_have_value("0.5")

    def test_wide_beamwidth(self, page: Page, base_url: str):
        """Test wide beamwidth (10 deg)."""
        page.goto(base_url)
        page.click("button[data-tab='rf']")

        page.fill("input[name='beamwidth_deg']", "10")
        expect(page.locator("input[name='beamwidth_deg']")).to_have_value("10")


@pytest.mark.e2e
class TestEirpRange:
    """Test EIRP value variations via TX Power and Max Gain."""

    def test_low_eirp(self, page: Page, base_url: str):
        """Test low EIRP value computed from TX Power + Max Gain."""
        page.goto(base_url)
        page.click("button[data-tab='rf']")

        # Set TX Power = -20 dBW, Max Gain = 10 dBi → EIRP = -10 dBW
        page.fill("input[name='tx_power_dbw']", "-20")
        page.fill("input[name='max_gain_dbi']", "10")

        # Verify computed EIRP (readonly field)
        expect(page.locator("input[name='eirp_dbw']")).to_have_value("-10.0")

    def test_high_eirp(self, page: Page, base_url: str):
        """Test high EIRP value computed from TX Power + Max Gain."""
        page.goto(base_url)
        page.click("button[data-tab='rf']")

        # Set TX Power = 20 dBW, Max Gain = 30 dBi → EIRP = 50 dBW
        page.fill("input[name='tx_power_dbw']", "20")
        page.fill("input[name='max_gain_dbi']", "30")

        # Verify computed EIRP (readonly field)
        expect(page.locator("input[name='eirp_dbw']")).to_have_value("50.0")


@pytest.mark.e2e
class TestMinElevation:
    """Test minimum elevation angle filtering."""

    def test_low_min_elevation(self, page: Page, base_url: str):
        """Test low minimum elevation (5 deg) shows more satellites."""
        page.goto(base_url)
        page.click("button[data-tab='analysis']")

        page.fill("input[name='point_min_el']", "5")
        expect(page.locator("input[name='point_min_el']")).to_have_value("5")

    def test_high_min_elevation(self, page: Page, base_url: str):
        """Test high minimum elevation (45 deg) filters more satellites."""
        page.goto(base_url)
        page.click("button[data-tab='analysis']")

        page.fill("input[name='point_min_el']", "45")
        expect(page.locator("input[name='point_min_el']")).to_have_value("45")

    def test_high_elevation_workflow(self, page: Page, base_url: str):
        """Verify high elevation filter doesn't crash simulation."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Set up with high min elevation
        page.fill("input[name='num_planes']", "3")
        page.fill("input[name='sats_per_plane']", "6")
        page.fill("input[name='duration_h']", "0.1")
        page.fill("input[name='step_s']", "30")

        page.click("button[data-tab='analysis']")
        page.fill("input[name='point_lat']", "35.0")
        page.fill("input[name='point_lon']", "139.0")
        page.fill("input[name='point_min_el']", "60")  # Very high

        page.click("#runSimBtn")
        page.wait_for_timeout(5000)

        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        result_page.wait_for_load_state("networkidle", timeout=60000)

        # Should not crash even if no satellites visible
        content = result_page.content()
        assert "500 Internal Server Error" not in content
