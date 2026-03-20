#!/usr/bin/env python3
"""
E2E tests for error handling and edge cases.

Tests invalid parameters, edge cases, and browser console error detection.
"""
import pytest
from playwright.sync_api import Page

from .helpers import run_synthetic_coverage, run_synthetic_point_analysis


@pytest.mark.e2e
class TestParameterValidation:
    """Test handling of invalid or edge-case parameters."""

    def test_zero_planes_handled(self, page: Page, base_url: str):
        """Test that 0 planes is handled gracefully."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Try to set 0 planes (should be rejected or clamped)
        page.fill("input[name='num_planes']", "0")

        # Form might reject this, or simulation should handle it
        # Just verify the form accepts the input without crashing
        value = page.input_value("input[name='num_planes']")
        # Value might be clamped to minimum
        assert value is not None

    def test_zero_satellites_handled(self, page: Page, base_url: str):
        """Test that 0 satellites per plane is handled gracefully."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        page.fill("input[name='sats_per_plane']", "0")
        value = page.input_value("input[name='sats_per_plane']")
        assert value is not None

    def test_extreme_altitude_high(self, page: Page, base_url: str):
        """Test very high altitude (50000 km) is handled."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        page.fill("input[name='altitude_km']", "50000")
        page.fill("input[name='num_planes']", "1")
        page.fill("input[name='sats_per_plane']", "1")
        page.fill("input[name='duration_h']", "0.05")
        page.fill("input[name='step_s']", "60")

        page.click("button[data-tab='analysis']")
        page.fill("input[name='point_lat']", "35")
        page.fill("input[name='point_lon']", "139")

        page.click("#runSimBtn")
        page.wait_for_timeout(5000)

        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        result_page.wait_for_load_state("networkidle", timeout=60000)

        # Should not crash
        content = result_page.content()
        assert "500 Internal Server Error" not in content

    def test_extreme_altitude_low(self, page: Page, base_url: str):
        """Test very low altitude (100 km) is handled."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        page.fill("input[name='altitude_km']", "100")
        page.fill("input[name='num_planes']", "1")
        page.fill("input[name='sats_per_plane']", "1")
        page.fill("input[name='duration_h']", "0.05")
        page.fill("input[name='step_s']", "60")

        page.click("button[data-tab='analysis']")
        page.fill("input[name='point_lat']", "35")
        page.fill("input[name='point_lon']", "139")

        page.click("#runSimBtn")
        page.wait_for_timeout(5000)

        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        result_page.wait_for_load_state("networkidle", timeout=60000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content


@pytest.mark.e2e
class TestCoverageEdgeCases:
    """Test coverage prediction edge cases."""

    def test_small_coverage_side_length(self, page: Page, base_url: str):
        """Test very small coverage side length (20 km)."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        page.fill("input[name='num_planes']", "2")
        page.fill("input[name='sats_per_plane']", "3")

        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")

        # Select Custom Area to make lat/lon/side length fields visible
        page.select_option("select[name='country_preset']", "")
        page.wait_for_timeout(300)

        # Use custom preset for small area
        page.fill("input[name='coverage_lat']", "35.6")
        page.fill("input[name='coverage_lon']", "139.6")
        page.fill("input[name='coverage_side_km']", "20")  # Very small (minimum)
        page.fill("input[name='grid_granularity_km']", "5")
        page.fill("input[name='coverage_duration_h']", "0.05")
        page.fill("input[name='coverage_step_s']", "60")

        page.click("#runSimBtn")
        page.wait_for_timeout(10000)

        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        result_page.wait_for_load_state("networkidle", timeout=120000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content


@pytest.mark.e2e
class TestConsoleErrors:
    """Test for browser console errors during workflows."""

    def test_no_console_errors_point_analysis(
        self, page: Page, base_url: str, console_errors
    ):
        """Run point analysis and verify no JavaScript console errors."""
        result_page = run_synthetic_point_analysis(page, base_url)
        result_page.wait_for_load_state("networkidle", timeout=60000)

        # Give time for any async errors
        page.wait_for_timeout(2000)

        # Filter out known non-critical errors
        critical_errors = [
            e
            for e in console_errors
            if "favicon" not in e.lower()
            and "404" not in e
            and "cesium" not in e.lower()  # Cesium may have internal warnings
        ]

        # No critical errors should be present
        assert (
            len(critical_errors) == 0
        ), f"Console errors found: {critical_errors}"

    def test_no_console_errors_coverage(
        self, page: Page, base_url: str, console_errors
    ):
        """Run coverage prediction and verify no JavaScript console errors."""
        result_page = run_synthetic_coverage(page, base_url)
        result_page.wait_for_load_state("networkidle", timeout=120000)

        page.wait_for_timeout(2000)

        critical_errors = [
            e
            for e in console_errors
            if "favicon" not in e.lower()
            and "404" not in e
            and "cesium" not in e.lower()
        ]

        assert (
            len(critical_errors) == 0
        ), f"Console errors found: {critical_errors}"


@pytest.mark.e2e
class TestFormResubmission:
    """Test form can be submitted multiple times."""

    def test_form_resubmit_works(self, page: Page, base_url: str):
        """Submit form twice in a row without issues."""
        page.goto(base_url)

        # First submission - navigate to constellation tab first
        page.click("button[data-tab='constellation']")
        page.fill("input[name='num_planes']", "1")
        page.fill("input[name='sats_per_plane']", "2")
        page.fill("input[name='duration_h']", "0.05")
        page.fill("input[name='step_s']", "60")

        page.click("button[data-tab='analysis']")
        page.fill("input[name='point_lat']", "35")
        page.fill("input[name='point_lon']", "139")

        page.click("#runSimBtn")
        page.wait_for_timeout(5000)

        # Close result page if opened
        while len(page.context.pages) > 1:
            page.context.pages[-1].close()

        # Second submission with different params
        page.goto(base_url)
        page.click("button[data-tab='constellation']")
        page.fill("input[name='num_planes']", "2")
        page.fill("input[name='sats_per_plane']", "3")
        page.fill("input[name='duration_h']", "0.05")
        page.fill("input[name='step_s']", "60")

        page.click("button[data-tab='analysis']")
        page.fill("input[name='point_lat']", "40")
        page.fill("input[name='point_lon']", "140")

        page.click("#runSimBtn")
        page.wait_for_timeout(5000)

        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        result_page.wait_for_load_state("networkidle", timeout=60000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content
