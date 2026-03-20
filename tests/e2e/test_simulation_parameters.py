#!/usr/bin/env python3
"""
E2E tests for simulation parameter variations.

Tests duration, step size, time multiplier, and constellation size variations.
"""

import pytest
from playwright.sync_api import Page, expect

from .helpers import run_synthetic_coverage, run_synthetic_point_analysis


@pytest.mark.e2e
class TestDurationVariations:
    """Test different simulation durations."""

    def test_short_duration(self, page: Page, base_url: str):
        """Test very short duration (3 minutes)."""
        result_page = run_synthetic_point_analysis(
            page, base_url, duration_h="0.05", step_s="30"
        )
        result_page.wait_for_load_state("networkidle", timeout=60000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content

    def test_medium_duration(self, page: Page, base_url: str):
        """Test medium duration (30 minutes)."""
        result_page = run_synthetic_point_analysis(
            page, base_url, duration_h="0.5", step_s="60"
        )
        result_page.wait_for_load_state("networkidle", timeout=90000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content


@pytest.mark.e2e
class TestStepSizeVariations:
    """Test different time step sizes."""

    def test_small_step_size(self, page: Page, base_url: str):
        """Test small step size (10 seconds) - more timesteps."""
        result_page = run_synthetic_point_analysis(
            page, base_url, duration_h="0.05", step_s="10"
        )
        result_page.wait_for_load_state("networkidle", timeout=60000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content

    def test_large_step_size(self, page: Page, base_url: str):
        """Test large step size (300 seconds) - fewer timesteps."""
        result_page = run_synthetic_point_analysis(
            page, base_url, duration_h="0.1", step_s="300"
        )
        result_page.wait_for_load_state("networkidle", timeout=60000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content


@pytest.mark.e2e
class TestConstellationSizeVariations:
    """Test different constellation sizes."""

    def test_minimal_constellation(self, page: Page, base_url: str):
        """Test minimal constellation (1 plane, 1 sat)."""
        result_page = run_synthetic_point_analysis(
            page, base_url, num_planes="1", sats_per_plane="1"
        )
        result_page.wait_for_load_state("networkidle", timeout=60000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content

    def test_medium_constellation(self, page: Page, base_url: str):
        """Test medium constellation (4 planes, 6 sats)."""
        result_page = run_synthetic_point_analysis(
            page, base_url, num_planes="4", sats_per_plane="6"
        )
        result_page.wait_for_load_state("networkidle", timeout=90000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content

    def test_large_constellation(self, page: Page, base_url: str):
        """Test larger constellation (4 planes, 8 sats)."""
        result_page = run_synthetic_point_analysis(
            page,
            base_url,
            num_planes="4",
            sats_per_plane="8",
            duration_h="0.05",  # Keep short for speed
            step_s="120",  # Larger step for faster computation
        )
        result_page.wait_for_load_state("networkidle", timeout=90000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content


@pytest.mark.e2e
class TestCoverageGridParameters:
    """Test coverage grid parameter variations."""

    def test_fine_grid_step(self, page: Page, base_url: str):
        """Test fine grid step (50 km) - more grid points."""
        result_page = run_synthetic_coverage(
            page,
            base_url,
            num_planes="1",
            sats_per_plane="2",
            grid_granularity_km="50",  # Moderately fine
            coverage_duration_h="0.05",
            coverage_step_s="120",
        )
        result_page.wait_for_load_state("networkidle", timeout=90000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content

    def test_coarse_grid_step(self, page: Page, base_url: str):
        """Test coarse grid step (200 km) - fewer grid points."""
        result_page = run_synthetic_coverage(
            page, base_url, grid_granularity_km="200", coverage_duration_h="0.1"
        )
        result_page.wait_for_load_state("networkidle", timeout=120000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content


@pytest.mark.e2e
class TestPlaybackParameters:
    """Test playback control parameters."""

    def test_playback_hidden_inputs_exist(self, page: Page, base_url: str):
        """Verify hidden playback inputs exist for backend compatibility."""
        page.goto(base_url)
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")

        # Inputs exist but are hidden (speed now controlled at runtime in viewer)
        multiplier = page.locator("input[name='time_multiplier']")
        expect(multiplier).to_be_attached()
        expect(multiplier).to_be_hidden()
        expect(multiplier).to_have_value("5")  # Default value

        refresh = page.locator("input[name='refresh_sec']")
        expect(refresh).to_be_attached()
        expect(refresh).to_be_hidden()
        expect(refresh).to_have_value("5")  # Default value

    def test_cesium_animation_widget_in_coverage_viewer(self, page: Page, base_url: str):
        """Verify Cesium animation widget exists in coverage viewer for playback control."""
        result_page = run_synthetic_coverage(
            page, base_url,
            num_planes="1", sats_per_plane="2",
            coverage_duration_h="0.05", coverage_step_s="120"
        )
        result_page.wait_for_load_state("networkidle", timeout=120000)

        # Verify Cesium animation widget (shuttle ring for speed control) is visible
        expect(result_page.locator(".cesium-viewer-animationContainer")).to_be_visible()
        # Verify timeline widget is also visible
        expect(result_page.locator(".cesium-viewer-timelineContainer")).to_be_visible()

    def test_cesium_timeline_widget_exists(self, page: Page, base_url: str):
        """Test Cesium timeline widget exists for time scrubbing."""
        result_page = run_synthetic_coverage(
            page, base_url,
            num_planes="1", sats_per_plane="2",
            coverage_duration_h="0.05", coverage_step_s="120"
        )
        result_page.wait_for_load_state("networkidle", timeout=120000)

        # Verify timeline can be found and interacted with
        timeline = result_page.locator(".cesium-viewer-timelineContainer")
        expect(timeline).to_be_visible()
        # Timeline should have non-zero width (properly initialized)
        box = timeline.bounding_box()
        assert box is not None, "Timeline widget should have a bounding box"
        assert box["width"] > 0, "Timeline widget should have positive width"


@pytest.mark.e2e
class TestAltitudeVariations:
    """Test different orbital altitudes."""

    def test_leo_altitude(self, page: Page, base_url: str):
        """Test LEO altitude (550 km - Starlink-like)."""
        result_page = run_synthetic_point_analysis(
            page, base_url, altitude_km="550"
        )
        result_page.wait_for_load_state("networkidle", timeout=60000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content

    def test_meo_altitude(self, page: Page, base_url: str):
        """Test MEO altitude (20000 km - GPS-like)."""
        result_page = run_synthetic_point_analysis(
            page, base_url, altitude_km="20000", num_planes="2", sats_per_plane="3"
        )
        result_page.wait_for_load_state("networkidle", timeout=60000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content

    def test_geo_altitude(self, page: Page, base_url: str):
        """Test GEO altitude (35786 km)."""
        result_page = run_synthetic_point_analysis(
            page, base_url, altitude_km="35786", num_planes="1", sats_per_plane="3"
        )
        result_page.wait_for_load_state("networkidle", timeout=60000)

        content = result_page.content()
        assert "500 Internal Server Error" not in content
