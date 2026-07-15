#!/usr/bin/env python3
"""
E2E tests for live satellite mode UI.

Note: Tests marked with @pytest.mark.live require actual API calls
and are skipped by default. Run with --live to enable them.
"""

import pytest
from playwright.sync_api import Page, expect


@pytest.mark.e2e
class TestLiveModeUI:
    """Tests for live satellite mode UI elements."""

    def test_live_mode_has_constellation_dropdown(self, page: Page, base_url: str):
        """Verify live mode shows constellation selector."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Switch to live mode
        page.click("label.mode-option:has-text('TLE-Based Satellites')")

        # Check live fields are visible
        expect(page.locator("select[name='live_constellation']")).to_be_visible()
        expect(page.locator("select[name='tle_source']")).to_be_visible()
        expect(page.locator("input[name='max_sats']")).to_be_visible()

    def test_live_constellation_options(self, page: Page, base_url: str):
        """Verify constellation dropdown has expected options."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        page.click("label.mode-option:has-text('TLE-Based Satellites')")

        # Check Starlink option exists
        starlink_option = page.locator("select[name='live_constellation'] option[value='52']")
        expect(starlink_option).to_have_text("Starlink")

        # Check OneWeb option exists
        oneweb_option = page.locator("select[name='live_constellation'] option[value='53']")
        expect(oneweb_option).to_have_text("OneWeb")

    def test_tle_source_options(self, page: Page, base_url: str):
        """Verify TLE source dropdown has expected options."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        page.click("label.mode-option:has-text('TLE-Based Satellites')")

        # Check CelesTrak option
        expect(page.locator("select[name='tle_source'] option[value='celestrak']")).to_be_attached()

        # Check N2YO option
        expect(page.locator("select[name='tle_source'] option[value='n2yo']")).to_be_attached()


@pytest.mark.e2e
class TestLiveCoverageRecordingUI:
    """Tests for live coverage recording UI elements.

    These tests verify the recording panel appears correctly
    when using Live mode with Coverage Prediction.
    """

    @pytest.mark.live
    def test_live_coverage_no_csv_link_in_info_panel(self, page: Page, base_url: str):
        """Verify that live coverage mode hides the CSV link in the left info panel.

        In live mode, the recording panel on the right provides access to the CSV,
        so the left link should be hidden to avoid redundancy.
        """
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Setup live mode + coverage prediction
        page.click("label.mode-option:has-text('TLE-Based Satellites')")
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")

        # Select Japan preset for a valid coverage area
        page.select_option("select[name='country_preset']", "japan")
        page.wait_for_timeout(500)

        # Click Run Simulation
        page.click("#runSimBtn")

        # Wait for coverage page to load (may take time due to API calls)
        page.wait_for_timeout(10000)

        # Switch to new tab if opened
        if len(page.context.pages) > 1:
            coverage_page = page.context.pages[-1]
        else:
            coverage_page = page

        # Wait for recording panel to confirm we're on the coverage page
        coverage_page.wait_for_selector("#recording-panel", timeout=30000)

        # Verify the CSV link in the left info panel is hidden in live mode
        # The info-panel-links should not contain a visible CSV link
        csv_link = coverage_page.locator("#info-panel a:has-text('CSV')")
        expect(csv_link).to_be_hidden()

    @pytest.mark.live
    def test_recording_panel_appears_in_live_coverage(self, page: Page, base_url: str):
        """Verify recording panel appears when loading live coverage.

        The recording panel should show:
        - Recording indicator (red dot)
        - Elapsed time / Total duration
        - Stop Recording button
        """
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Setup live mode + coverage prediction
        page.click("label.mode-option:has-text('TLE-Based Satellites')")
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")

        # Select Japan preset for a valid coverage area
        page.select_option("select[name='country_preset']", "japan")
        page.wait_for_timeout(500)

        # Click Run Simulation
        page.click("#runSimBtn")

        # Wait for coverage page to load (may take time due to API calls)
        page.wait_for_timeout(10000)

        # Switch to new tab if opened
        if len(page.context.pages) > 1:
            coverage_page = page.context.pages[-1]
        else:
            coverage_page = page

        # Verify recording panel elements
        expect(coverage_page.locator("#recording-panel")).to_be_visible(timeout=30000)
        expect(coverage_page.locator("#elapsed-time")).to_be_visible()
        expect(coverage_page.locator("#total-duration")).to_be_visible()
        expect(coverage_page.locator("button:has-text('Stop Recording')")).to_be_visible()

    @pytest.mark.live
    def test_stop_recording_shows_complete_panel(self, page: Page, base_url: str):
        """Verify clicking Stop Recording shows the completion panel."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Setup live mode + coverage prediction
        page.click("label.mode-option:has-text('TLE-Based Satellites')")
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")
        page.select_option("select[name='country_preset']", "japan")
        page.wait_for_timeout(500)

        page.click("#runSimBtn")
        page.wait_for_timeout(10000)

        # Switch to coverage page
        if len(page.context.pages) > 1:
            coverage_page = page.context.pages[-1]
        else:
            coverage_page = page

        # Wait for recording panel
        coverage_page.wait_for_selector("#recording-panel", timeout=30000)

        # Click stop recording
        coverage_page.click("button:has-text('Stop Recording')")
        coverage_page.wait_for_timeout(2000)

        # Verify stopped panel appears
        expect(coverage_page.locator("#stopped-panel")).to_be_visible()
        expect(coverage_page.locator("#recording-panel")).to_be_hidden()
        expect(coverage_page.locator("button:has-text('Open Coverage Log')")).to_be_visible()
