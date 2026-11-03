#!/usr/bin/env python3
"""
E2E tests for full workflow - runs all analysis modes and verifies no crashes.

This test suite runs:
1. Point analysis (synthetic)
2. Point analysis (live)
3. Coverage prediction (Japan)
4. Coverage prediction (Karnataka)
5. Coverage prediction (Japan) - repeated to verify stability
"""

import pytest
from playwright.sync_api import Page, expect


@pytest.mark.e2e
class TestFullWorkflow:
    """End-to-end tests running complete analysis workflows."""

    def test_point_analysis_synthetic(self, page: Page, base_url: str):
        """Run point analysis with synthetic constellation and verify no crashes."""
        page.goto(base_url)

        # Coverage is the default mode - select Point Analysis first so the
        # point-only duration/step fields are shown.
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Point Analysis')")

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Ensure synthetic mode is selected (default)
        expect(page.locator("input[name='const_mode'][value='synthetic']")).to_be_checked()

        # Configure constellation parameters (use small values for speed)
        page.fill("input[name='num_planes']", "2")
        page.fill("input[name='sats_per_plane']", "4")
        page.fill("input[name='altitude_km']", "550")

        # Configure simulation time (in constellation tab, synthetic-fields)
        page.fill("input[name='duration_h']", "0.1")  # 6 minutes for speed
        page.fill("input[name='step_s']", "30")

        # Go to analysis tab and ensure point analysis is selected
        page.click("button[data-tab='analysis']")
        expect(page.locator("input[name='analysis_mode'][value='point']")).to_be_checked()

        # Configure point analysis parameters
        page.fill("input[name='point_lat']", "35.6762")
        page.fill("input[name='point_lon']", "139.6503")

        # Click Run Simulation
        page.click("#runSimBtn")

        # Wait for the analysis page to load (may open in new tab)
        page.wait_for_timeout(5000)

        # Get the result page (either new tab or same page)
        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        # Wait for page to finish loading - look for canvas (RSSI plot) or any content
        result_page.wait_for_load_state("networkidle", timeout=60000)

        # Verify no crash - page should have loaded something
        # Point analysis shows a canvas with RSSI plot
        expect(result_page.locator("body")).to_be_visible()

        # Check that we didn't get an error page
        page_content = result_page.content()
        assert "500 Internal Server Error" not in page_content
        assert "Error" not in result_page.title() if result_page.title() else True

    @pytest.mark.live
    def test_point_analysis_live(self, page: Page, base_url: str):
        """Run point analysis with live constellation (CelesTrak) and verify no crashes."""
        page.goto(base_url)

        # Coverage is the default mode - select Point Analysis first.
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Point Analysis')")

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Switch to live mode
        page.click("label.mode-option:has-text('TLE-Based Satellites')")
        expect(page.locator("input[name='const_mode'][value='live']")).to_be_checked()

        # Configure live constellation (use CelesTrak for reliability)
        page.select_option("select[name='tle_source']", "celestrak")
        page.select_option("select[name='live_constellation']", "52")  # Starlink
        page.fill("input[name='max_sats']", "5")  # Limit satellites for speed

        # Configure simulation time (in constellation tab, live-fields)
        page.fill("input[name='live_duration_h']", "0.5")  # 30 minutes minimum
        page.fill("input[name='live_step_s']", "60")

        # Go to analysis tab and ensure point analysis is selected
        page.click("button[data-tab='analysis']")
        expect(page.locator("input[name='analysis_mode'][value='point']")).to_be_checked()

        # Configure point analysis parameters
        page.fill("input[name='point_lat']", "35.6762")
        page.fill("input[name='point_lon']", "139.6503")

        # Click Run Simulation
        page.click("#runSimBtn")

        # Wait for the analysis page to load (API calls take time)
        page.wait_for_timeout(15000)

        # Get the result page
        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        # Wait for page to finish loading
        result_page.wait_for_load_state("networkidle", timeout=90000)

        # Verify no crash
        expect(result_page.locator("body")).to_be_visible()

        # Check that we didn't get an error page
        page_content = result_page.content()
        assert "500 Internal Server Error" not in page_content

    def test_coverage_prediction_japan_synthetic(self, page: Page, base_url: str):
        """Run coverage prediction for Japan with synthetic constellation."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Ensure synthetic mode is selected
        expect(page.locator("input[name='const_mode'][value='synthetic']")).to_be_checked()

        # Configure constellation parameters (small for speed)
        page.fill("input[name='num_planes']", "2")
        page.fill("input[name='sats_per_plane']", "4")
        page.fill("input[name='altitude_km']", "550")

        # Go to analysis tab and select coverage prediction
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")
        expect(page.locator("input[name='analysis_mode'][value='coverage']")).to_be_checked()

        # Select Japan preset
        page.select_option("select[name='country_preset']", "japan")
        page.wait_for_timeout(500)

        # Verify Japan coordinates were populated
        expect(page.locator("input[name='coverage_lat']")).to_have_value("36.2")
        expect(page.locator("input[name='coverage_lon']")).to_have_value("138.2")

        # Configure coverage parameters for speed
        page.fill("input[name='grid_granularity_km']", "100")  # Large step for fewer grid points
        page.fill("input[name='coverage_duration_h']", "0.1")
        page.fill("input[name='coverage_step_s']", "60")

        # Click Run Simulation
        page.click("#runSimBtn")

        # Wait for new tab to open
        page.wait_for_timeout(2000)

        # Get the result page (loading page -> coverage viewer)
        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        # Debug: Print page info
        print(f"DEBUG: result_page URL = {result_page.url}")
        print(f"DEBUG: Number of pages = {len(page.context.pages)}")

        # Wait for the page to complete loading (the loading page will redirect)
        # First, wait for initial page to load
        result_page.wait_for_load_state("domcontentloaded", timeout=30000)
        print(f"DEBUG: After domcontentloaded, URL = {result_page.url}")

        # If we're on the loading page, wait for redirect to coverage viewer
        # The loading page has .loading-container, coverage viewer has #cesiumContainer
        max_wait = 180  # seconds
        poll_interval = 2  # seconds
        waited = 0
        while waited < max_wait:
            current_url = result_page.url
            # Check if we've reached the ready state
            if "ready=1" in current_url:
                print(f"DEBUG: Reached ready state at {waited}s")
                break
            # Check for error
            if result_page.locator(".error:visible").count() > 0:
                error_text = result_page.locator(".error").text_content()
                raise AssertionError(f"Error on loading page: {error_text}")
            page.wait_for_timeout(poll_interval * 1000)
            waited += poll_interval
            if waited % 10 == 0:
                print(f"DEBUG: Still waiting... {waited}s, URL = {current_url}")

        if waited >= max_wait:
            # Capture page content for debugging
            page_content = result_page.content()
            print(f"DEBUG: Final URL = {result_page.url}")
            print(f"DEBUG: Page content (first 2000 chars): {page_content[:2000]}")
            raise AssertionError(f"Timeout waiting for coverage viewer. Final URL: {result_page.url}")

        # Now wait for the coverage viewer elements
        result_page.wait_for_load_state("domcontentloaded", timeout=30000)
        expect(result_page.locator("#cesiumContainer")).to_be_visible(timeout=60000)

        # For synthetic mode, sim-time-panel should be visible
        expect(result_page.locator(".cesium-viewer-animationContainer")).to_be_visible(timeout=30000)

        # Verify no crash
        expect(result_page.locator("body")).to_be_visible()

        # Check for error pages
        page_content = result_page.content()
        assert "500 Internal Server Error" not in page_content

    def test_coverage_prediction_karnataka_synthetic(self, page: Page, base_url: str):
        """Run coverage prediction for Karnataka (Indian state) with synthetic constellation."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Ensure synthetic mode is selected
        expect(page.locator("input[name='const_mode'][value='synthetic']")).to_be_checked()

        # Configure constellation parameters (small for speed)
        page.fill("input[name='num_planes']", "2")
        page.fill("input[name='sats_per_plane']", "4")
        page.fill("input[name='altitude_km']", "550")

        # Go to analysis tab and select coverage prediction
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")

        # Select India first, then Karnataka
        page.select_option("select[name='country_preset']", "india")
        page.wait_for_timeout(1000)  # Wait for state dropdown to populate

        # Select Karnataka from state dropdown
        page.select_option("select[name='state_preset']", "karnataka")
        page.wait_for_timeout(500)

        # Verify Karnataka coordinates (15.3173, 75.7139)
        lat_value = page.input_value("input[name='coverage_lat']")
        lat = float(lat_value)
        assert 14 < lat < 17, f"Karnataka latitude should be ~15.3, got {lat}"

        # Configure coverage parameters for speed
        page.fill("input[name='grid_granularity_km']", "80")  # Large step for fewer grid points
        page.fill("input[name='coverage_duration_h']", "0.1")
        page.fill("input[name='coverage_step_s']", "60")

        # Click Run Simulation
        page.click("#runSimBtn")

        # Wait for coverage computation
        page.wait_for_timeout(10000)

        # Get the result page
        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        # Wait for Cesium globe to load - use domcontentloaded since networkidle won't
        # work with synthetic mode's continuous timestep polling
        result_page.wait_for_load_state("domcontentloaded", timeout=120000)

        # Wait for sim-time-panel to be visible (indicates synthetic playback is ready)
        try:
            expect(result_page.locator(".cesium-viewer-animationContainer")).to_be_visible(timeout=60000)
        except Exception:
            expect(result_page.locator("#cesiumContainer")).to_be_visible(timeout=30000)

        # Verify no crash
        expect(result_page.locator("body")).to_be_visible()

        # Check for error pages
        page_content = result_page.content()
        assert "500 Internal Server Error" not in page_content

    def test_coverage_prediction_japan_repeat(self, page: Page, base_url: str):
        """Run coverage prediction for Japan again to verify stability after multiple runs."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Ensure synthetic mode is selected
        expect(page.locator("input[name='const_mode'][value='synthetic']")).to_be_checked()

        # Configure constellation parameters
        page.fill("input[name='num_planes']", "3")  # Slightly different config
        page.fill("input[name='sats_per_plane']", "5")
        page.fill("input[name='altitude_km']", "600")

        # Go to analysis tab and select coverage prediction
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")

        # Select Japan preset
        page.select_option("select[name='country_preset']", "japan")
        page.wait_for_timeout(500)

        # Configure coverage parameters
        page.fill("input[name='grid_granularity_km']", "100")
        page.fill("input[name='coverage_duration_h']", "0.1")
        page.fill("input[name='coverage_step_s']", "60")

        # Click Run Simulation
        page.click("#runSimBtn")

        # Wait for coverage computation
        page.wait_for_timeout(10000)

        # Get the result page
        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        # Wait for Cesium globe to load - use domcontentloaded since networkidle won't
        # work with synthetic mode's continuous timestep polling
        result_page.wait_for_load_state("domcontentloaded", timeout=120000)

        # Wait for sim-time-panel to be visible (indicates synthetic playback is ready)
        try:
            expect(result_page.locator(".cesium-viewer-animationContainer")).to_be_visible(timeout=60000)
        except Exception:
            expect(result_page.locator("#cesiumContainer")).to_be_visible(timeout=30000)

        # Verify no crash
        expect(result_page.locator("body")).to_be_visible()

        # Check for error pages
        page_content = result_page.content()
        assert "500 Internal Server Error" not in page_content


@pytest.mark.e2e
@pytest.mark.live
class TestFullWorkflowLive:
    """End-to-end tests running complete workflows with live satellite data."""

    def test_coverage_prediction_japan_live(self, page: Page, base_url: str):
        """Run coverage prediction for Japan with live constellation data."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Switch to live mode
        page.click("label.mode-option:has-text('TLE-Based Satellites')")
        expect(page.locator("input[name='const_mode'][value='live']")).to_be_checked()

        # Configure live constellation
        page.select_option("select[name='tle_source']", "celestrak")
        page.select_option("select[name='live_constellation']", "52")  # Starlink
        page.fill("input[name='max_sats']", "5")

        # Go to analysis tab and select coverage prediction
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")

        # Select Japan preset
        page.select_option("select[name='country_preset']", "japan")
        page.wait_for_timeout(500)

        # Configure coverage parameters for speed
        page.fill("input[name='grid_granularity_km']", "100")
        page.fill("input[name='coverage_duration_h']", "0.05")  # 3 minutes
        page.fill("input[name='coverage_step_s']", "60")

        # Click Run Simulation
        page.click("#runSimBtn")

        # Wait for coverage computation (live API calls take longer)
        page.wait_for_timeout(20000)

        # Get the result page
        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        # Wait for Cesium globe to load - use domcontentloaded since networkidle won't
        # work with live mode's continuous polling
        result_page.wait_for_load_state("domcontentloaded", timeout=120000)

        # For live coverage, wait for recording panel to appear
        try:
            expect(result_page.locator("#recording-panel")).to_be_visible(timeout=60000)
        except Exception:
            # Recording panel might not appear if session already ended, check cesium
            expect(result_page.locator("#cesiumContainer")).to_be_visible(timeout=30000)

        # Verify no crash
        expect(result_page.locator("body")).to_be_visible()

        # Check for error pages
        page_content = result_page.content()
        assert "500 Internal Server Error" not in page_content


@pytest.mark.e2e
class TestSequentialWorkflows:
    """Test running multiple workflows sequentially to verify no state leakage."""

    def test_sequential_point_then_coverage(self, page: Page, base_url: str):
        """Run point analysis then coverage prediction sequentially."""
        # First: Point Analysis
        page.goto(base_url)

        # Coverage is the default mode - select Point Analysis first.
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Point Analysis')")

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        page.fill("input[name='num_planes']", "2")
        page.fill("input[name='sats_per_plane']", "3")
        page.fill("input[name='altitude_km']", "550")

        # Set duration in constellation tab (synthetic-fields)
        page.fill("input[name='duration_h']", "0.1")
        page.fill("input[name='step_s']", "30")

        page.click("button[data-tab='analysis']")
        page.fill("input[name='point_lat']", "35.0")
        page.fill("input[name='point_lon']", "139.0")

        page.click("#runSimBtn")
        page.wait_for_timeout(5000)

        # Get result and verify
        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
            result_page.close()
        page.wait_for_timeout(1000)

        # Second: Coverage Prediction
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        page.fill("input[name='num_planes']", "2")
        page.fill("input[name='sats_per_plane']", "3")
        page.fill("input[name='altitude_km']", "550")

        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")
        page.select_option("select[name='country_preset']", "japan")
        page.wait_for_timeout(500)

        page.fill("input[name='grid_granularity_km']", "100")
        page.fill("input[name='coverage_duration_h']", "0.05")
        page.fill("input[name='coverage_step_s']", "60")

        page.click("#runSimBtn")
        page.wait_for_timeout(10000)

        # Verify no crash
        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        result_page.wait_for_load_state("domcontentloaded", timeout=120000)
        try:
            expect(result_page.locator(".cesium-viewer-animationContainer")).to_be_visible(timeout=60000)
        except Exception:
            expect(result_page.locator("#cesiumContainer")).to_be_visible(timeout=30000)
        expect(result_page.locator("body")).to_be_visible()

        page_content = result_page.content()
        assert "500 Internal Server Error" not in page_content

    def test_sequential_different_presets(self, page: Page, base_url: str):
        """Run coverage prediction with different presets sequentially."""
        presets = [
            ("japan", None),
            ("india", "karnataka"),
            ("japan", None),
        ]

        for country, state in presets:
            page.goto(base_url)

            # Navigate to constellation tab first
            page.click("button[data-tab='constellation']")

            page.fill("input[name='num_planes']", "2")
            page.fill("input[name='sats_per_plane']", "3")
            page.fill("input[name='altitude_km']", "550")

            page.click("button[data-tab='analysis']")
            page.click("label.mode-option:has-text('Coverage Prediction')")

            # Select preset
            page.select_option("select[name='country_preset']", country)
            page.wait_for_timeout(500)

            if state:
                page.wait_for_timeout(500)  # Wait for state dropdown
                page.select_option("select[name='state_preset']", state)
                page.wait_for_timeout(500)

            page.fill("input[name='grid_granularity_km']", "100")
            page.fill("input[name='coverage_duration_h']", "0.05")
            page.fill("input[name='coverage_step_s']", "60")

            page.click("#runSimBtn")
            page.wait_for_timeout(8000)

            # Verify no crash
            if len(page.context.pages) > 1:
                result_page = page.context.pages[-1]
            else:
                result_page = page

            result_page.wait_for_load_state("domcontentloaded", timeout=120000)
            try:
                expect(result_page.locator(".cesium-viewer-animationContainer")).to_be_visible(timeout=60000)
            except Exception:
                expect(result_page.locator("#cesiumContainer")).to_be_visible(timeout=30000)

            page_content = result_page.content()
            assert "500 Internal Server Error" not in page_content, f"Crash on preset {country}/{state}"

            # Close any additional pages
            while len(page.context.pages) > 1:
                page.context.pages[-1].close()
            page.wait_for_timeout(1000)
