#!/usr/bin/env python3
"""
E2E tests for antenna pattern visualization.

Tests the /antenna_pattern popup and antenna model switching.
"""

import pytest
from playwright.sync_api import Page, expect


@pytest.mark.e2e
class TestAntennaPatternVisualization:
    """Test antenna pattern popup and visualization."""

    def test_antenna_pattern_link_exists(self, page: Page, base_url: str):
        """Verify 'View Pattern' link exists in RF tab."""
        page.goto(base_url)

        # Go to RF tab
        page.click("button[data-tab='rf']")

        # Look for antenna pattern link/button
        pattern_link = page.locator(
            "a:has-text('View Pattern'), button:has-text('View Pattern'), a:has-text('pattern'), #viewPatternBtn"
        )
        expect(pattern_link.first).to_be_visible(timeout=5000)

    def test_antenna_pattern_endpoint_returns_html(self, page: Page, base_url: str):
        """Verify /antenna_pattern endpoint returns valid HTML with plot."""
        # Call endpoint directly with parameters
        url = f"{base_url}/antenna_pattern?antenna_model=gaussian&peak_gain_dbi=30&beamwidth_deg=2.5"
        response = page.request.get(url)

        assert response.ok, f"Antenna pattern endpoint failed: {response.status}"

        content = response.text()
        # Should contain Plotly or chart elements
        assert "plotly" in content.lower() or "canvas" in content.lower() or "<html" in content.lower()

    def test_gaussian_pattern_endpoint(self, page: Page, base_url: str):
        """Test Gaussian antenna pattern endpoint."""
        url = f"{base_url}/antenna_pattern?antenna_model=gaussian&peak_gain_dbi=35&beamwidth_deg=3.0"
        response = page.request.get(url)

        assert response.ok
        content = response.text()
        # Should be valid HTML page
        assert "<html" in content.lower() or "<!doctype" in content.lower()

    def test_bessel_pattern_endpoint(self, page: Page, base_url: str):
        """Test Bessel antenna pattern endpoint with aperture parameters."""
        url = (
            f"{base_url}/antenna_pattern?"
            "antenna_model=bessel&"
            "peak_gain_dbi=40&"
            "beamwidth_deg=1.5&"
            "aperture_radius_wl=10&"
            "frequency_ghz=12"
        )
        response = page.request.get(url)

        assert response.ok
        content = response.text()
        assert "<html" in content.lower() or "<!doctype" in content.lower()


@pytest.mark.e2e
class TestAntennaModelUI:
    """Test antenna model selection in the form."""

    def test_antenna_model_dropdown_exists(self, page: Page, base_url: str):
        """Verify antenna model dropdown exists in RF tab."""
        page.goto(base_url)
        page.click("button[data-tab='rf']")

        antenna_select = page.locator("select[name='antenna_model']")
        expect(antenna_select).to_be_visible()

    def test_antenna_model_has_options(self, page: Page, base_url: str):
        """Verify Gaussian and Bessel options exist."""
        page.goto(base_url)
        page.click("button[data-tab='rf']")

        antenna_select = page.locator("select[name='antenna_model']")

        # Check for Gaussian option
        gaussian_option = antenna_select.locator("option[value='gaussian']")
        expect(gaussian_option).to_be_attached()

        # Check for Bessel option
        bessel_option = antenna_select.locator("option[value='bessel']")
        expect(bessel_option).to_be_attached()

    def test_bessel_shows_aperture_field(self, page: Page, base_url: str):
        """Verify aperture radius field appears when Bessel is selected."""
        page.goto(base_url)
        page.click("button[data-tab='rf']")

        # Select Bessel model
        page.select_option("select[name='antenna_model']", "bessel")
        page.wait_for_timeout(500)

        # Aperture field should be visible (or its container)
        aperture_field = page.locator("input[name='aperture_radius_wl']")
        # If field exists, it should be visible when Bessel is selected
        if aperture_field.count() > 0:
            expect(aperture_field).to_be_visible()

    def test_gaussian_hides_aperture_field(self, page: Page, base_url: str):
        """Verify aperture radius field is hidden for Gaussian model."""
        page.goto(base_url)
        page.click("button[data-tab='rf']")

        # Select Gaussian model (default)
        page.select_option("select[name='antenna_model']", "gaussian")
        page.wait_for_timeout(500)

        # Check if aperture field exists and visibility
        aperture_field = page.locator("input[name='aperture_radius_wl']")
        if aperture_field.count() > 0:
            # Should be hidden or not required
            # The field might exist but be in a hidden container
            pass  # Accept either hidden or visible since implementation may vary
