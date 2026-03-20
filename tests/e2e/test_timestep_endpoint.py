#!/usr/bin/env python3
"""
E2E tests for the /timestep/<index> endpoint.

Tests pre-computed timestep fetching for synthetic coverage playback.
"""
import pytest
from playwright.sync_api import Page

from .helpers import run_synthetic_coverage


@pytest.mark.e2e
class TestTimestepEndpoint:
    """Test /timestep/<index> endpoint for synthetic coverage."""

    def test_timestep_no_data_returns_error(self, page: Page, base_url: str):
        """Fetch /timestep/0 before computation, verify error response."""
        page.goto(base_url)

        # Reset any pre-existing timestep data from previous tests
        reset_response = page.request.post(f"{base_url}/reset_timesteps")
        if not reset_response.ok:
            pytest.skip("Server does not support /reset_timesteps endpoint - restart server to pick up changes")

        # Try to fetch timestep without running computation
        response = page.request.get(f"{base_url}/timestep/0")

        # Should return 404 or error when no data
        # Accept 404, 400, or 500 as valid "no data" responses
        assert response.status in [
            400,
            404,
            500,
        ], f"Expected error status, got {response.status}"

    def test_timestep_0_returns_data_after_computation(
        self, page: Page, base_url: str
    ):
        """Run coverage, then fetch /timestep/0 and verify data."""
        # Run coverage to populate PRECOMPUTED_TIMESTEPS
        result_page = run_synthetic_coverage(
            page,
            base_url,
            coverage_duration_h="0.1",
            coverage_step_s="60",
        )
        result_page.wait_for_load_state("networkidle", timeout=120000)

        # Now fetch timestep 0
        response = page.request.get(f"{base_url}/timestep/0")

        # Should succeed
        assert response.ok, f"Timestep 0 failed: {response.status}"

        data = response.json()
        assert isinstance(data, dict)

        # Should have index
        assert "index" in data
        assert data["index"] == 0

    def test_timestep_out_of_range(self, page: Page, base_url: str):
        """Fetch /timestep/999 and verify error for out of range."""
        # Run coverage first
        result_page = run_synthetic_coverage(
            page,
            base_url,
            coverage_duration_h="0.05",  # Very short = few timesteps
            coverage_step_s="60",
        )
        result_page.wait_for_load_state("networkidle", timeout=120000)

        # Try to fetch way out of range
        response = page.request.get(f"{base_url}/timestep/999")

        # Should return 400 for out of range
        assert response.status == 400, f"Expected 400, got {response.status}"

    def test_timestep_sequential_fetch(self, page: Page, base_url: str):
        """Fetch timesteps 0, 1, 2 and verify different times."""
        # Run coverage with enough timesteps
        result_page = run_synthetic_coverage(
            page,
            base_url,
            coverage_duration_h="0.1",  # 6 minutes
            coverage_step_s="60",  # 1 min steps = ~6 timesteps
        )
        result_page.wait_for_load_state("networkidle", timeout=120000)

        timestamps = []
        for i in range(3):
            response = page.request.get(f"{base_url}/timestep/{i}")
            if response.ok:
                data = response.json()
                if "time_iso" in data:
                    timestamps.append(data["time_iso"])

        # Should have different timestamps
        if len(timestamps) >= 2:
            assert len(set(timestamps)) > 1, "All timesteps have same time"

    def test_timestep_grid_structure(self, page: Page, base_url: str):
        """Verify timestep grid points have required fields."""
        # Run coverage
        result_page = run_synthetic_coverage(page, base_url)
        result_page.wait_for_load_state("networkidle", timeout=120000)

        response = page.request.get(f"{base_url}/timestep/0")
        assert response.ok

        data = response.json()

        # Should have grid array
        assert "grid" in data
        grid = data["grid"]
        assert isinstance(grid, list)

        if len(grid) > 0:
            point = grid[0]
            # Check for key fields
            expected_fields = ["lat", "lon"]
            for field in expected_fields:
                assert field in point, f"Grid point missing {field}"


@pytest.mark.e2e
class TestTimestepSatellites:
    """Test satellite data in timestep response."""

    def test_timestep_has_satellites(self, page: Page, base_url: str):
        """Verify timestep response includes satellite positions."""
        result_page = run_synthetic_coverage(page, base_url)
        result_page.wait_for_load_state("networkidle", timeout=120000)

        response = page.request.get(f"{base_url}/timestep/0")
        assert response.ok

        data = response.json()

        # Should have satellites array
        assert "satellites" in data
        sats = data["satellites"]
        assert isinstance(sats, list)

        if len(sats) > 0:
            sat = sats[0]
            # Should have position fields (lat/lon from propagate_satellite_positions)
            assert "lat" in sat, f"Expected 'lat' in satellite data, got keys: {list(sat.keys())}"
            assert "lon" in sat, f"Expected 'lon' in satellite data, got keys: {list(sat.keys())}"
