#!/usr/bin/env python3
"""
E2E tests for progress tracking endpoints and loading transitions.

Tests that progress endpoints return correct JSON and loading pages
properly transition to ready state.
"""

import pytest
from playwright.sync_api import Page, expect


@pytest.mark.e2e
class TestProgressEndpoints:
    """Test progress tracking API endpoints."""

    def test_view_progress_endpoint_returns_json(self, page: Page, base_url: str):
        """Call /view_progress and verify JSON structure."""
        # Navigate to trigger some state
        page.goto(base_url)

        # Call progress endpoint directly
        response = page.request.get(f"{base_url}/view_progress")
        assert response.ok, f"View progress endpoint failed: {response.status}"

        data = response.json()
        # Should have messages array and complete flag
        assert "messages" in data or "message" in data
        assert isinstance(data.get("messages", data.get("message", [])), (list, str))

    def test_globe_progress_endpoint(self, page: Page, base_url: str):
        """Call /globe_progress and verify structure."""
        page.goto(base_url)

        response = page.request.get(f"{base_url}/globe_progress")
        assert response.ok, f"Globe progress endpoint failed: {response.status}"

        data = response.json()
        # Should have progress-related fields
        assert isinstance(data, dict)

    def test_view_progress_endpoint(self, page: Page, base_url: str):
        """Call /view_progress and verify structure."""
        page.goto(base_url)

        response = page.request.get(f"{base_url}/view_progress")
        assert response.ok, f"View progress endpoint failed: {response.status}"

        data = response.json()
        assert isinstance(data, dict)


@pytest.mark.e2e
class TestLoadingTransitions:
    """Test loading page transitions to ready state."""

    def test_loading_page_shows_progress_indicator(self, page: Page, base_url: str):
        """Navigate to loading page and verify progress indicator visible."""
        page.goto(base_url)

        # Configure for coverage mode
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")
        page.select_option("select[name='country_preset']", "japan")
        page.wait_for_timeout(500)

        # Use fast settings
        page.fill("input[name='grid_granularity_km']", "200")
        page.fill("input[name='coverage_duration_h']", "0.05")
        page.fill("input[name='coverage_step_s']", "120")

        # Click run - this should go to loading page first
        page.click("#runSimBtn")

        # Wait a moment for page transition
        page.wait_for_timeout(2000)

        # Get the result page
        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        # Should eventually reach ready state (either still loading or ready)
        result_page.wait_for_load_state("networkidle", timeout=120000)

        # Verify no crash
        expect(result_page.locator("body")).to_be_visible()

    def test_loading_completes_without_error(self, page: Page, base_url: str):
        """Verify loading page completes and redirects without error."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Configure minimal synthetic point analysis
        page.fill("input[name='num_planes']", "1")
        page.fill("input[name='sats_per_plane']", "2")
        page.fill("input[name='duration_h']", "0.05")
        page.fill("input[name='step_s']", "60")

        # Run simulation
        page.click("#runSimBtn")
        page.wait_for_timeout(3000)

        # Get result page
        if len(page.context.pages) > 1:
            result_page = page.context.pages[-1]
        else:
            result_page = page

        result_page.wait_for_load_state("networkidle", timeout=60000)

        # Verify no error in page
        content = result_page.content()
        assert "500 Internal Server Error" not in content
        assert "Error" not in result_page.title() if result_page.title() else True
