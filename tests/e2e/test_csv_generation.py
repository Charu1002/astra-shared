#!/usr/bin/env python3
"""
E2E tests for CSV file generation.

Tests that point_analysis.csv and coverage_grid.csv are created
with correct structure and data.
"""

import csv
from pathlib import Path

import pytest
from playwright.sync_api import Page

from .helpers import (
    run_synthetic_coverage,
    run_synthetic_point_analysis,
    verify_csv_structure,
)

# Required columns for each CSV type
POINT_ANALYSIS_COLUMNS = [
    "timestamp",
    "sat_id",
    "rank",
    "sat_lat_deg",
    "sat_lon_deg",
    "sat_alt_km",
    "elevation_deg",
    "distance_km",
    "azimuth_deg",
    "off_axis_deg",
    "fspl_db",
    "pattern_db",
    "received_power_dbm",
]

COVERAGE_GRID_COLUMNS = [
    "timestamp",
    "sat_id",
    "grid_lat",
    "grid_lon",
    "sat_lat",
    "sat_lon",
    "sat_alt_km",
    "distance_km",
    "elevation_deg",
    "azimuth_deg",
    "off_axis_deg",
    "fspl_db",
    "pattern_db",
    "clutter_db",
    "clutter_class",
    "received_power_dbm",
]


@pytest.mark.e2e
class TestCsvGeneration:
    """Test CSV file generation and structure."""

    def test_point_analysis_creates_csv(self, page: Page, base_url: str, project_root: Path, csv_cleanup):
        """Run point analysis and verify point_analysis.csv is created."""
        result_page = run_synthetic_point_analysis(page, base_url)
        result_page.wait_for_load_state("networkidle", timeout=60000)

        # Verify CSV file exists
        csv_path = project_root / "point_analysis.csv"
        assert csv_path.exists(), "point_analysis.csv was not created"

        # Verify file is not empty
        assert csv_path.stat().st_size > 0, "point_analysis.csv is empty"

    def test_point_csv_has_required_columns(self, page: Page, base_url: str, project_root: Path, csv_cleanup):
        """Verify point_analysis.csv has all required columns."""
        result_page = run_synthetic_point_analysis(page, base_url)
        result_page.wait_for_load_state("networkidle", timeout=60000)

        csv_path = project_root / "point_analysis.csv"
        success, message = verify_csv_structure(csv_path, POINT_ANALYSIS_COLUMNS)
        assert success, message

    def test_coverage_creates_csv(self, page: Page, base_url: str, project_root: Path, csv_cleanup):
        """Run coverage prediction and verify coverage_grid.csv is created."""
        import time

        run_synthetic_coverage(page, base_url)

        # Poll for CSV file existence (written during prepare phase)
        csv_path = project_root / "coverage_grid.csv"
        timeout = 120
        start = time.time()
        while time.time() - start < timeout:
            if csv_path.exists() and csv_path.stat().st_size > 0:
                break
            time.sleep(1)

        # Verify CSV file exists
        assert csv_path.exists(), "coverage_grid.csv was not created"

        # Verify file is not empty
        assert csv_path.stat().st_size > 0, "coverage_grid.csv is empty"

    def test_coverage_csv_has_required_columns(self, page: Page, base_url: str, project_root: Path, csv_cleanup):
        """Verify coverage_grid.csv has all required columns."""
        import time

        run_synthetic_coverage(page, base_url)

        # Poll for CSV file existence (written during prepare phase)
        csv_path = project_root / "coverage_grid.csv"
        timeout = 120
        start = time.time()
        while time.time() - start < timeout:
            if csv_path.exists() and csv_path.stat().st_size > 0:
                break
            time.sleep(1)

        success, message = verify_csv_structure(csv_path, COVERAGE_GRID_COLUMNS)
        assert success, message

    def test_csv_has_data_rows(self, page: Page, base_url: str, project_root: Path, csv_cleanup):
        """Verify CSVs have actual data rows, not just headers."""
        # Run point analysis
        result_page = run_synthetic_point_analysis(page, base_url)
        result_page.wait_for_load_state("networkidle", timeout=60000)

        # Count rows in point_analysis.csv
        point_csv = project_root / "point_analysis.csv"
        with open(point_csv, newline="", encoding="utf-8") as f:
            reader = csv.reader(f)
            rows = list(reader)

        # Should have header + at least 1 data row
        assert len(rows) >= 2, f"Expected at least 2 rows, got {len(rows)}"

        # Verify data row has values
        data_row = rows[1]
        assert len(data_row) > 0, "Data row is empty"
        assert any(val.strip() for val in data_row), "Data row has no values"

    def test_coverage_csv_multiple_timesteps(self, page: Page, base_url: str, project_root: Path, csv_cleanup):
        """Verify synthetic coverage writes multiple timesteps to CSV."""
        # Run with longer duration to get multiple timesteps
        result_page = run_synthetic_coverage(
            page,
            base_url,
            coverage_duration_h="0.1",  # 6 minutes
            coverage_step_s="60",  # 1 minute steps = 6 timesteps
        )
        # Wait for Cesium animation widget to appear (indicates viewer is ready)
        # Don't use networkidle - coverage viewer has continuous polling
        result_page.wait_for_selector(".cesium-viewer-animationContainer", timeout=120000)

        # Read CSV and check for multiple timestamps
        csv_path = project_root / "coverage_grid.csv"

        with open(csv_path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            timestamps = set()
            for row in reader:
                if "timestamp" in row:
                    timestamps.add(row["timestamp"])

        # Should have multiple unique timestamps (one per timestep)
        assert len(timestamps) >= 2, f"Expected multiple timestamps, got {len(timestamps)}"


@pytest.mark.e2e
class TestCsvDataValidity:
    """Test that CSV data values are valid."""

    def test_point_csv_numeric_fields(self, page: Page, base_url: str, project_root: Path, csv_cleanup):
        """Verify numeric fields in point_analysis.csv contain valid numbers."""
        result_page = run_synthetic_point_analysis(page, base_url)
        result_page.wait_for_load_state("networkidle", timeout=60000)

        csv_path = project_root / "point_analysis.csv"

        with open(csv_path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            row = next(reader)  # Check first data row

        # Verify numeric fields can be parsed
        numeric_fields = [
            "sat_lat_deg",
            "sat_lon_deg",
            "sat_alt_km",
            "elevation_deg",
            "distance_km",
            "fspl_db",
            "received_power_dbm",
        ]

        for field in numeric_fields:
            if field in row and row[field]:
                try:
                    float(row[field])
                except ValueError:
                    pytest.fail(f"Field {field} has non-numeric value: {row[field]}")

    def test_coverage_csv_coordinates_in_range(self, page: Page, base_url: str, project_root: Path, csv_cleanup):
        """Verify coverage grid coordinates are within expected bounds."""
        # Use smaller constellation and the largest valid grid step for faster execution.
        result_page = run_synthetic_coverage(
            page,
            base_url,
            country_preset="japan",
            num_planes="3",
            sats_per_plane="6",
            grid_granularity_km="100",
        )
        # Wait for Cesium animation widget to appear (indicates viewer is ready)
        # Don't use networkidle - coverage viewer has continuous polling
        result_page.wait_for_selector(".cesium-viewer-animationContainer", timeout=120000)

        csv_path = project_root / "coverage_grid.csv"

        with open(csv_path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if "grid_lat" in row and row["grid_lat"]:
                    lat = float(row["grid_lat"])
                    # Japan is roughly 24-46 N latitude
                    assert 20 < lat < 50, f"Latitude {lat} outside Japan bounds"

                if "grid_lon" in row and row["grid_lon"]:
                    lon = float(row["grid_lon"])
                    # Japan is roughly 122-154 E longitude
                    assert 120 < lon < 160, f"Longitude {lon} outside Japan bounds"

                break  # Just check first row for speed
