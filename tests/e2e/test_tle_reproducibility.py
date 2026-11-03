#!/usr/bin/env python3
"""
E2E tests for TLE reproducibility feature.

Verifies that saved TLE data produces identical satellite selections when replayed.
This tests the core TLE save/load functionality by:
1. Running a live simulation and saving the CSV as a master baseline
2. Saving the project with TLEs
3. Loading the project and running again with saved TLEs
4. Comparing the new CSV with the master baseline (satellite IDs must match exactly)
"""

import csv
import json
import shutil
import time
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from .helpers import select_state_preset

# Test configuration
TEST_PROJECT_NAME = "test_tle_reproducibility"
MAX_SATS = "50"  # More satellites for better coverage
POLL_INTERVAL = "5"  # Faster polling
RECORDING_DURATION = "0.1"  # 6 minutes in hours
MIN_CSV_ROWS = 2  # Minimum rows needed (header + at least 1 data row)

# Baseline directory for master CSV files
BASELINE_DIR = Path(__file__).parent / "baselines" / "tle_reproducibility"


def get_satellite_ids_from_csv(csv_path: Path, id_column: str) -> set[str]:
    """Extract unique satellite IDs from CSV file."""
    if not csv_path.exists():
        return set()

    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return {row[id_column] for row in reader if row.get(id_column)}


def compare_satellite_sets(csv1: Path, csv2: Path, id_column: str) -> tuple[bool, str]:
    """Compare satellite ID sets between two CSV files."""
    sats1 = get_satellite_ids_from_csv(csv1, id_column)
    sats2 = get_satellite_ids_from_csv(csv2, id_column)

    if not sats1:
        return False, f"No satellites found in {csv1}"
    if not sats2:
        return False, f"No satellites found in {csv2}"

    if sats1 != sats2:
        missing = sats1 - sats2
        extra = sats2 - sats1
        return False, f"Satellite mismatch. Missing: {missing}, Extra: {extra}"

    return True, f"Match: {len(sats1)} satellites identical"


def wait_for_csv_data(csv_path: Path, min_rows: int = 5, timeout: int = 120) -> bool:
    """Wait for CSV file to have sufficient data."""
    start = time.time()
    while time.time() - start < timeout:
        if csv_path.exists():
            try:
                with open(csv_path, newline="", encoding="utf-8") as f:
                    rows = len(f.readlines())
                    if rows >= min_rows:
                        return True
            except OSError:
                pass  # File may be locked
        time.sleep(2)
    return False


@pytest.fixture(scope="module")
def baseline_setup():
    """Create baseline directory if it doesn't exist."""
    BASELINE_DIR.mkdir(parents=True, exist_ok=True)
    yield


@pytest.mark.e2e
@pytest.mark.live
class TestTLEReproducibilityPointAnalysis:
    """Test TLE reproducibility for Live + Point Analysis mode."""

    def test_point_analysis_tle_reproducibility(
        self, page: Page, base_url: str, project_root: Path, baseline_setup, project_cleanup
    ):
        """
        Test that running with saved TLEs produces identical satellite selections.

        Steps:
        1. Run live point analysis, capture CSV as master
        2. Save project with TLEs
        3. Load project, run with saved TLEs
        4. Compare CSV with master - satellite IDs must match
        """
        csv_path = project_root / "point_analysis.csv"
        master_path = BASELINE_DIR / "point_analysis_master.csv"
        project_file = project_root / "projects" / f"{TEST_PROJECT_NAME}_point.json"

        # Clean up from previous runs
        for path in [csv_path, master_path, project_file]:
            if path.exists():
                path.unlink()

        # === RUN 1: Create master baseline ===
        page.goto(base_url)
        page.wait_for_load_state("networkidle")

        # Coverage is the default mode - select Point Analysis first.
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Point Analysis')")

        # Navigate to constellation tab and select Live mode
        page.click("button[data-tab='constellation']")
        page.click("label.mode-option:has-text('TLE-Based Satellites')")
        expect(page.locator("input[name='const_mode'][value='live']")).to_be_checked()

        # Wait for live fields to become visible
        expect(page.locator("#live-fields")).to_be_visible()

        # Configure live settings
        page.select_option("select[name='tle_source']", "celestrak")
        page.select_option("select[name='live_constellation']", "52")  # Starlink
        page.fill("input[name='max_sats']", MAX_SATS)
        page.fill("input[name='polling_interval_s']", POLL_INTERVAL)

        # Ensure "Save TLE data" checkbox is checked (scroll into view first)
        save_tle_checkbox = page.locator("#save_tles_checkbox")
        save_tle_checkbox.scroll_into_view_if_needed()
        if not save_tle_checkbox.is_checked():
            save_tle_checkbox.check()

        # Configure point analysis
        page.click("button[data-tab='analysis']")
        expect(page.locator("input[name='analysis_mode'][value='point']")).to_be_checked()
        page.fill("input[name='point_lat']", "12.9716")  # Bangalore
        page.fill("input[name='point_lon']", "77.5946")
        page.fill("input[name='point_min_el']", "5")  # Lower elevation for better visibility
        page.fill("input[name='point_recording_duration_h']", RECORDING_DURATION)

        # Run simulation
        with page.expect_popup(timeout=120000) as popup_info:
            page.click("#runSimBtn")

        result_page = popup_info.value
        result_page.wait_for_load_state("domcontentloaded", timeout=90000)
        # Wait for Cesium viewer to initialize
        result_page.wait_for_timeout(5000)

        # Wait for CSV data to be generated
        assert wait_for_csv_data(csv_path, min_rows=MIN_CSV_ROWS, timeout=90), "Timeout waiting for point analysis CSV"

        # Let it run for a bit to get more data points
        time.sleep(30)

        # Stop recording if button is visible
        stop_btn = result_page.locator("#stopBtn")
        if stop_btn.is_visible(timeout=5000):
            stop_btn.click()

        result_page.close()

        # Save CSV as master baseline
        shutil.copy(csv_path, master_path)
        print(f"Master baseline saved: {master_path}")

        # Verify master has data
        master_sats = get_satellite_ids_from_csv(master_path, "sat_name")
        assert len(master_sats) > 0, "Master CSV has no satellite data"
        print(f"Master CSV contains {len(master_sats)} unique satellites")

        # === SAVE PROJECT ===
        # Form page should still be open and have received TLEs via window.opener
        # Wait a moment for async TLE transfer to complete
        page.wait_for_timeout(2000)
        page.bring_to_front()

        # Click save button and enter project name
        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=5000)
        page.fill("#projectNameInput", f"{TEST_PROJECT_NAME}_point")
        page.click("#saveConfirmBtn")

        # Wait for save confirmation
        page.wait_for_timeout(2000)

        # Verify project file has saved_tles
        assert project_file.exists(), f"Project file not created: {project_file}"
        with open(project_file) as f:
            project_data = json.load(f)

        saved_tles = project_data.get("constellation", {}).get("live", {}).get("saved_tles")
        assert saved_tles is not None, "saved_tles not in project file"
        assert len(saved_tles.get("satellites", [])) > 0, "No satellites in saved_tles"
        print(f"Project saved with {len(saved_tles['satellites'])} TLEs")

        # Clean up CSV for second run
        if csv_path.exists():
            csv_path.unlink()

        # === RUN 2: Load project and use saved TLEs ===
        page.goto(base_url)
        page.wait_for_load_state("networkidle")

        # Load the project
        page.click("#loadProjectBtn")
        page.wait_for_selector("#projectDropdown.show", timeout=5000)
        page.locator("#projectDropdown").get_by_text(f"{TEST_PROJECT_NAME}_point").click()
        page.wait_for_timeout(2000)  # Wait for project to load

        # Navigate to constellation tab first to see the TLE status
        page.click("button[data-tab='constellation']")
        page.wait_for_timeout(500)

        # Verify live mode is restored (TLE status is inside live-fields)
        expect(page.locator("input[name='const_mode'][value='live']")).to_be_checked()
        expect(page.locator("#live-fields.active")).to_be_visible()

        # Verify TLE status is shown
        tle_status = page.locator("#tle-status")
        tle_status.scroll_into_view_if_needed()
        expect(tle_status).to_be_visible(timeout=5000)

        # Verify "Use saved TLEs" is selected (should be default after loading)
        use_saved_radio = page.locator("#use_saved_tles")
        expect(use_saved_radio).to_be_checked()

        # Run simulation with saved TLEs
        with page.expect_popup(timeout=120000) as popup_info:
            page.click("#runSimBtn")

        result_page = popup_info.value
        result_page.wait_for_load_state("domcontentloaded", timeout=90000)

        # Wait for CSV data
        assert wait_for_csv_data(csv_path, min_rows=MIN_CSV_ROWS, timeout=90), "Timeout waiting for second run CSV"

        # Let it run for a bit
        time.sleep(30)

        # Stop recording if button is visible
        stop_btn = result_page.locator("#stopBtn")
        if stop_btn.is_visible(timeout=5000):
            stop_btn.click()

        result_page.close()

        # === COMPARE CSVs ===
        match, message = compare_satellite_sets(master_path, csv_path, "sat_name")
        print(f"Comparison result: {message}")
        assert match, f"TLE reproducibility FAILED: {message}"
        print(f"TLE reproducibility PASSED: {message}")


@pytest.mark.e2e
@pytest.mark.live
class TestTLEReproducibilityCoverage:
    """Test TLE reproducibility for Live + Coverage mode."""

    def test_coverage_tle_reproducibility(
        self, page: Page, base_url: str, project_root: Path, baseline_setup, project_cleanup
    ):
        """
        Test that running with saved TLEs produces identical satellite selections.

        Steps:
        1. Run live coverage analysis, capture CSV as master
        2. Save project with TLEs
        3. Load project, run with saved TLEs
        4. Compare CSV with master - satellite IDs must match
        """
        csv_path = project_root / "coverage_grid.csv"
        master_path = BASELINE_DIR / "coverage_grid_master.csv"
        project_file = project_root / "projects" / f"{TEST_PROJECT_NAME}_coverage.json"

        # Clean up from previous runs
        for path in [csv_path, master_path, project_file]:
            if path.exists():
                path.unlink()

        # === RUN 1: Create master baseline ===
        page.goto(base_url)
        page.wait_for_load_state("networkidle")

        # Navigate to constellation tab and select Live mode
        page.click("button[data-tab='constellation']")
        page.click("label.mode-option:has-text('TLE-Based Satellites')")
        expect(page.locator("input[name='const_mode'][value='live']")).to_be_checked()

        # Wait for live fields to become visible
        expect(page.locator("#live-fields")).to_be_visible()

        # Configure live settings
        page.select_option("select[name='tle_source']", "celestrak")
        page.select_option("select[name='live_constellation']", "52")  # Starlink
        page.fill("input[name='max_sats']", MAX_SATS)
        page.fill("input[name='polling_interval_s']", POLL_INTERVAL)

        # Ensure "Save TLE data" checkbox is checked (scroll into view first)
        save_tle_checkbox = page.locator("#save_tles_checkbox")
        save_tle_checkbox.scroll_into_view_if_needed()
        if not save_tle_checkbox.is_checked():
            save_tle_checkbox.check()

        # Configure coverage analysis
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")
        expect(page.locator("input[name='analysis_mode'][value='coverage']")).to_be_checked()

        # Use a mid-size state preset (Punjab, ~320km × 360km bbox) for a faster test
        select_state_preset(page, "india", "punjab")
        page.fill("input[name='grid_granularity_km']", "50")
        page.fill("input[name='live_recording_duration_h']", RECORDING_DURATION)

        # Run simulation - opens in new tab
        with page.expect_popup(timeout=120000) as popup_info:
            page.click("#runSimBtn")

        result_page = popup_info.value
        result_page.wait_for_load_state("domcontentloaded", timeout=90000)

        # Wait for CSV data (coverage generates many grid points per poll)
        assert wait_for_csv_data(csv_path, min_rows=10, timeout=120), "Timeout waiting for coverage CSV"

        # Let it run for a bit to get more data
        time.sleep(30)

        # Stop recording if button is visible
        stop_btn = result_page.locator("button:has-text('Stop Recording')")
        if stop_btn.is_visible(timeout=5000):
            stop_btn.click()

        result_page.close()

        # Save CSV as master baseline
        shutil.copy(csv_path, master_path)
        print(f"Master baseline saved: {master_path}")

        # Verify master has data
        master_sats = get_satellite_ids_from_csv(master_path, "sat_id")
        # Filter out NO_VISIBLE_SAT marker
        master_sats = {s for s in master_sats if s != "NO_VISIBLE_SAT"}
        assert len(master_sats) > 0, "Master CSV has no satellite data"
        print(f"Master CSV contains {len(master_sats)} unique satellites")

        # === SAVE PROJECT ===
        # Form page should still be open and have received TLEs via window.opener
        # Wait a moment for async TLE transfer to complete
        page.wait_for_timeout(2000)
        page.bring_to_front()

        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=5000)
        page.fill("#projectNameInput", f"{TEST_PROJECT_NAME}_coverage")
        page.click("#saveConfirmBtn")
        page.wait_for_timeout(2000)

        # Verify project file has saved_tles
        assert project_file.exists(), f"Project file not created: {project_file}"
        with open(project_file) as f:
            project_data = json.load(f)

        saved_tles = project_data.get("constellation", {}).get("live", {}).get("saved_tles")
        assert saved_tles is not None, "saved_tles not in project file"
        assert len(saved_tles.get("satellites", [])) > 0, "No satellites in saved_tles"
        print(f"Project saved with {len(saved_tles['satellites'])} TLEs")

        # Clean up CSV for second run
        if csv_path.exists():
            csv_path.unlink()

        # === RUN 2: Load project and use saved TLEs ===
        page.goto(base_url)
        page.wait_for_load_state("networkidle")

        # Load project
        page.click("#loadProjectBtn")
        page.wait_for_selector("#projectDropdown.show", timeout=5000)
        page.locator("#projectDropdown").get_by_text(f"{TEST_PROJECT_NAME}_coverage").click()
        page.wait_for_timeout(2000)  # Wait for project to load

        # Navigate to constellation tab first to see the TLE status
        page.click("button[data-tab='constellation']")
        page.wait_for_timeout(500)

        # Verify live mode is restored (TLE status is inside live-fields)
        expect(page.locator("input[name='const_mode'][value='live']")).to_be_checked()
        expect(page.locator("#live-fields.active")).to_be_visible()

        # Verify TLE status is shown
        tle_status = page.locator("#tle-status")
        tle_status.scroll_into_view_if_needed()
        expect(tle_status).to_be_visible(timeout=5000)

        # Verify "Use saved TLEs" is selected
        use_saved_radio = page.locator("#use_saved_tles")
        expect(use_saved_radio).to_be_checked()

        # Run with saved TLEs - opens in new tab
        with page.expect_popup(timeout=120000) as popup_info:
            page.click("#runSimBtn")

        result_page = popup_info.value
        result_page.wait_for_load_state("domcontentloaded", timeout=90000)

        # Wait for CSV data
        assert wait_for_csv_data(csv_path, min_rows=50, timeout=120), "Timeout waiting for second run CSV"

        # Let it run for a bit
        time.sleep(30)

        # Stop recording if button is visible
        stop_btn = result_page.locator("button:has-text('Stop Recording')")
        if stop_btn.is_visible(timeout=5000):
            stop_btn.click()

        result_page.close()

        # === COMPARE CSVs ===
        # Custom comparison that excludes NO_VISIBLE_SAT markers
        sats1 = get_satellite_ids_from_csv(master_path, "sat_id")
        sats2 = get_satellite_ids_from_csv(csv_path, "sat_id")

        # Filter out NO_VISIBLE_SAT
        sats1 = {s for s in sats1 if s != "NO_VISIBLE_SAT"}
        sats2 = {s for s in sats2 if s != "NO_VISIBLE_SAT"}

        if not sats1:
            pytest.fail("No satellites found in master CSV")
        if not sats2:
            pytest.fail("No satellites found in second run CSV")

        if sats1 != sats2:
            missing = sats1 - sats2
            extra = sats2 - sats1
            pytest.fail(f"TLE reproducibility FAILED. Missing: {missing}, Extra: {extra}")

        print(f"TLE reproducibility PASSED: {len(sats1)} satellites identical")
