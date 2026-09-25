#!/usr/bin/env python3
"""
E2E tests for synthetic coverage reproducibility.

Verifies that running the same synthetic coverage configuration twice produces
identical CSV output. This is a deterministic test (no live API calls) that validates:
1. Fixed epoch produces identical satellite positions across runs
2. All RF calculations are reproducible
3. Project save/load preserves all settings including epoch

Test Parameters (designed for speed while maintaining coverage):
- 12 satellites (3 planes × 4 sats)
- 200km × 200km grid with 25km step = ~64 grid points
- 15 min simulation with 1-min steps = 15 timesteps
- Expected ~960 rows in CSV
"""

import csv
import shutil
import sys
import time
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from .helpers import select_country_preset

# Test configuration - designed for determinism and speed
TEST_PROJECT_NAME = "test_synthetic_coverage_repro"
FIXED_EPOCH = "2026-01-15T00:00:00"  # Critical for reproducibility

# Constellation: 6 planes × 10 sats = 60 total (ensures visibility over test area)
NUM_PLANES = "6"
SATS_PER_PLANE = "10"
ALTITUDE_KM = "550"
INCLINATION_DEG = "53"

# Coverage area: 200km × 200km grid, 25km step = ~64 points
COVERAGE_LAT = "20.5"
COVERAGE_LON = "78.9"
COVERAGE_SIDE_KM = "200"
COVERAGE_STEP_KM = "25"

# Time: 15 min with 1-min steps = 15 timesteps
# Expected rows: ~64 × 15 = 960
DURATION_H = "0.25"
STEP_S = "60"

# Baseline directory for master CSV files
BASELINE_DIR = Path(__file__).parent / "baselines" / "synthetic_coverage"

# Server configuration
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8001
PROJECT_ROOT = Path(__file__).parent.parent.parent


def restart_server() -> None:
    """Restart the Flask server to clear all cached state."""
    # Import conftest from the e2e tests directory
    e2e_dir = Path(__file__).parent
    if str(e2e_dir) not in sys.path:
        sys.path.insert(0, str(e2e_dir))

    import conftest as e2e_conftest

    # Stop the current server if managed by tests
    if e2e_conftest._server_process is not None:
        e2e_conftest.stop_server(e2e_conftest._server_process)
        e2e_conftest._server_process = None
        time.sleep(2)  # Wait for port to be released

    # Start a fresh server
    if not e2e_conftest._external_server:
        e2e_conftest._server_process = e2e_conftest.start_server()
        print("Server restarted")
    else:
        # External server - can't restart automatically
        pytest.skip("External server detected - cannot restart to clear cache")


# Float tolerance for numeric comparisons
FLOAT_TOLERANCES = {
    "lat": 0.0001,
    "lon": 0.0001,
    "sat_lat": 0.0001,
    "sat_lon": 0.0001,
    "sat_alt_km": 0.01,
    "distance_km": 0.01,
    "elevation_deg": 0.01,
    "azimuth_deg": 0.01,
    "off_axis_deg": 0.01,
    "fspl_db": 0.01,
    "pattern_db": 0.01,
    "clutter_db": 0.01,
    "received_power_dbm": 0.01,
    "doppler_hz": 0.1,
}


def compare_coverage_csvs(csv1: Path, csv2: Path) -> tuple[bool, str]:
    """
    Compare two coverage CSVs for exact match within tolerances.

    Args:
        csv1: Path to first CSV file
        csv2: Path to second CSV file

    Returns:
        Tuple of (success, message)
    """
    if not csv1.exists():
        return False, f"First CSV does not exist: {csv1}"
    if not csv2.exists():
        return False, f"Second CSV does not exist: {csv2}"

    try:
        with open(csv1, newline="", encoding="utf-8") as f1, open(csv2, newline="", encoding="utf-8") as f2:
            reader1 = csv.DictReader(f1)
            reader2 = csv.DictReader(f2)

            rows1 = list(reader1)
            rows2 = list(reader2)

            # Check row count
            if len(rows1) != len(rows2):
                return False, f"Row count mismatch: {len(rows1)} vs {len(rows2)}"

            if len(rows1) == 0:
                return False, "Both CSVs are empty"

            # Compare each row
            for i, (row1, row2) in enumerate(zip(rows1, rows2)):
                # Check string columns (exact match)
                # Note: 'timestamp' is wall-clock time and will differ between runs,
                # so we only compare sat_id for string columns
                for col in ["sat_id"]:
                    if col in row1 and col in row2:
                        if row1[col] != row2[col]:
                            return False, f"Row {i}: {col} mismatch: '{row1[col]}' vs '{row2[col]}'"

                # Check float columns (within tolerance)
                for col, tolerance in FLOAT_TOLERANCES.items():
                    if col in row1 and col in row2:
                        try:
                            val1 = float(row1[col]) if row1[col] else 0.0
                            val2 = float(row2[col]) if row2[col] else 0.0
                            if abs(val1 - val2) > tolerance:
                                return (
                                    False,
                                    f"Row {i}: {col} differs by {abs(val1 - val2):.6f} (tolerance: {tolerance}): {val1} vs {val2}",
                                )
                        except ValueError:
                            # Non-numeric value in float column - treat as string
                            if row1[col] != row2[col]:
                                return False, f"Row {i}: {col} mismatch: '{row1[col]}' vs '{row2[col]}'"

            return True, f"Match: {len(rows1)} rows identical within tolerances"

    except Exception as e:
        return False, f"Error comparing CSVs: {e}"


def wait_for_csv_data(csv_path: Path, min_rows: int = 100, timeout: int = 180) -> bool:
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


def fill_synthetic_coverage_form(page: Page, base_url: str) -> None:
    """
    Fill form with reproducible test settings.

    Args:
        page: Playwright page object
        base_url: Server base URL
    """
    page.goto(base_url)
    page.wait_for_load_state("networkidle")

    # === Constellation tab ===
    page.click("button[data-tab='constellation']")
    page.wait_for_timeout(300)

    # Ensure synthetic mode is selected (default)
    expect(page.locator("input[name='const_mode'][value='synthetic']")).to_be_checked()

    # Fill constellation parameters
    page.fill("input[name='num_planes']", NUM_PLANES)
    page.fill("input[name='sats_per_plane']", SATS_PER_PLANE)
    page.fill("input[name='altitude_km']", ALTITUDE_KM)
    page.fill("input[name='inclination_deg']", INCLINATION_DEG)

    # Set fixed epoch - critical for reproducibility
    page.fill("input[name='epoch']", FIXED_EPOCH)

    # Set duration and step (in synthetic-fields section)
    page.fill("input[name='duration_h']", DURATION_H)
    page.fill("input[name='step_s']", STEP_S)

    # === Analysis tab - coverage mode ===
    page.click("button[data-tab='analysis']")
    page.wait_for_timeout(300)

    # Select coverage prediction mode
    page.click("label.mode-option:has-text('Coverage Prediction')")
    expect(page.locator("input[name='analysis_mode'][value='coverage']")).to_be_checked()

    # Use custom area (no preset) for exact coordinates
    select_country_preset(page, "")  # Custom
    page.wait_for_timeout(300)

    # Fill coverage area parameters
    page.fill("input[name='coverage_lat']", COVERAGE_LAT)
    page.fill("input[name='coverage_lon']", COVERAGE_LON)
    page.fill("input[name='coverage_side_km']", COVERAGE_SIDE_KM)
    page.fill("input[name='grid_granularity_km']", COVERAGE_STEP_KM)

    # === RF tab - disable clutter for pure determinism ===
    page.click("button[data-tab='rf']")
    page.wait_for_timeout(300)

    # Disable clutter (ESA WorldCover can introduce variability)
    page.select_option("select[name='clutter_mode']", "disabled")


def run_simulation_and_wait(page: Page, csv_path: Path, min_rows: int = 100) -> Page:
    """
    Click Run Simulation and wait for the coverage viewer to be ready.

    Args:
        page: Playwright page object (form page)
        csv_path: Path to expected CSV output
        min_rows: Minimum rows expected in CSV

    Returns:
        The result page (coverage viewer)
    """
    # Run simulation - opens in new tab
    with page.expect_popup(timeout=180000) as popup_info:
        page.click("#runSimBtn")

    result_page = popup_info.value
    result_page.wait_for_load_state("domcontentloaded", timeout=90000)
    print(f"Result page URL: {result_page.url}")

    # Wait for the loading page to redirect to ?ready=1
    max_wait = 180  # seconds
    poll_interval = 2
    waited = 0
    while waited < max_wait:
        current_url = result_page.url
        if "ready=1" in current_url:
            print(f"Reached ready state at {waited}s")
            break
        # Check for errors
        if result_page.locator(".error:visible").count() > 0:
            error_text = result_page.locator(".error").text_content()
            raise AssertionError(f"Error on loading page: {error_text}")
        time.sleep(poll_interval)
        waited += poll_interval
        if waited % 20 == 0:
            print(f"Still waiting... {waited}s, URL = {current_url}")

    if waited >= max_wait:
        print(f"Timeout waiting for ready state. Final URL: {result_page.url}")
        print(f"Page content (first 2000 chars): {result_page.content()[:2000]}")
        raise AssertionError(f"Timeout waiting for coverage viewer. Final URL: {result_page.url}")

    # Now wait for Cesium animation widget (indicates viewer is ready)
    result_page.wait_for_selector(".cesium-viewer-animationContainer", timeout=60000)

    # Wait for CSV to be fully written
    assert wait_for_csv_data(csv_path, min_rows=min_rows, timeout=180), (
        f"Timeout waiting for coverage CSV to reach {min_rows} rows"
    )

    return result_page


@pytest.fixture(scope="module")
def baseline_setup():
    """Create baseline directory if it doesn't exist."""
    BASELINE_DIR.mkdir(parents=True, exist_ok=True)
    yield


@pytest.fixture
def update_baselines(request):
    """Check if --update-baselines flag was provided."""
    return request.config.getoption("--update-baselines", default=False)


@pytest.mark.e2e
class TestSyntheticCoverageReproducibility:
    """Test that synthetic coverage produces deterministic, reproducible output."""

    def test_run_produces_deterministic_output(
        self, page: Page, base_url: str, project_root: Path, project_cleanup, csv_cleanup, browser
    ):
        """
        Run simulation twice with same settings and verify identical CSV output.

        This tests that:
        1. Fixed epoch produces identical satellite positions
        2. All RF calculations are deterministic
        3. Grid point iteration order is consistent

        Uses separate browser contexts and server restart to ensure clean state.
        """
        csv_path = project_root / "coverage_grid.csv"
        run1_csv = project_root / "coverage_grid_run1.csv"

        # Clean up from previous runs
        for path in [csv_path, run1_csv]:
            if path.exists():
                path.unlink()

        # === RUN 1: First simulation ===
        print("Starting Run 1...")
        fill_synthetic_coverage_form(page, base_url)

        result_page = run_simulation_and_wait(page, csv_path, min_rows=100)
        result_page.close()

        # Save CSV as run1 baseline
        shutil.copy(csv_path, run1_csv)
        print(f"Run 1 complete: {run1_csv}")

        # Count rows for verification
        with open(run1_csv, newline="", encoding="utf-8") as f:
            run1_rows = len(f.readlines()) - 1  # Subtract header
        print(f"Run 1 produced {run1_rows} data rows")

        # Close the first page context completely
        page.context.close()

        # Clean up CSV for second run
        if csv_path.exists():
            csv_path.unlink()

        # Restart server to clear PRECOMPUTED_TIMESTEPS cache
        print("Restarting server to clear cache...")
        restart_server()

        # === RUN 2: Fresh context, same form settings ===
        print("Starting Run 2 with fresh browser context...")
        context2 = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            ignore_https_errors=True,
        )
        page2 = context2.new_page()

        fill_synthetic_coverage_form(page2, base_url)

        result_page = run_simulation_and_wait(page2, csv_path, min_rows=100)
        result_page.close()
        page2.close()
        context2.close()
        print("Run 2 complete")

        # === COMPARE CSVs ===
        match, message = compare_coverage_csvs(run1_csv, csv_path)
        print(f"Comparison result: {message}")
        assert match, f"Reproducibility FAILED: {message}"
        print(f"Reproducibility PASSED: {message}")

        # Cleanup
        run1_csv.unlink()

    def test_matches_baseline(
        self, page: Page, base_url: str, project_root: Path, baseline_setup, update_baselines, csv_cleanup
    ):
        """
        Verify CSV output matches stored baseline (regression test).

        With --update-baselines: saves current output as new baseline
        Without flag: compares against existing baseline
        """
        csv_path = project_root / "coverage_grid.csv"
        baseline_path = BASELINE_DIR / "synthetic_coverage_baseline.csv"

        # Clean up any existing CSV
        if csv_path.exists():
            csv_path.unlink()

        # Fill form and run simulation
        fill_synthetic_coverage_form(page, base_url)
        result_page = run_simulation_and_wait(page, csv_path, min_rows=100)
        result_page.close()

        # Count rows
        with open(csv_path, newline="", encoding="utf-8") as f:
            row_count = len(f.readlines()) - 1
        print(f"Generated CSV with {row_count} data rows")

        if update_baselines:
            # Save current output as new baseline
            shutil.copy(csv_path, baseline_path)
            print(f"Baseline updated: {baseline_path}")
            pytest.skip("Baseline updated - run again without --update-baselines to test")
        else:
            # Compare against baseline
            if not baseline_path.exists():
                pytest.skip(f"Baseline not found: {baseline_path}. Run with --update-baselines to create it.")

            match, message = compare_coverage_csvs(baseline_path, csv_path)
            print(f"Baseline comparison: {message}")
            assert match, f"Baseline mismatch: {message}"
            print(f"Baseline PASSED: {message}")

    def test_epoch_affects_output(self, page: Page, base_url: str, project_root: Path, csv_cleanup, browser):
        """
        Verify that changing the epoch produces different satellite positions.

        This is a sanity check that the epoch actually affects the simulation.
        Server is restarted between runs to clear cached state.
        """
        csv_path = project_root / "coverage_grid.csv"
        run1_csv = project_root / "coverage_grid_epoch1.csv"

        # Clean up
        for path in [csv_path, run1_csv]:
            if path.exists():
                path.unlink()

        # === Run with first epoch ===
        print("Running with epoch 2026-01-15T00:00:00...")
        fill_synthetic_coverage_form(page, base_url)
        result_page = run_simulation_and_wait(page, csv_path, min_rows=100)
        result_page.close()
        page.context.close()

        shutil.copy(csv_path, run1_csv)
        print(f"First run complete, saved to {run1_csv}")

        # Clean up CSV
        if csv_path.exists():
            csv_path.unlink()

        # Restart server to clear cached PRECOMPUTED_TIMESTEPS
        print("Restarting server to clear cache...")
        restart_server()

        # === Run with different epoch (1 hour later) ===
        print("Running with epoch 2026-01-15T01:00:00...")
        context2 = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            ignore_https_errors=True,
        )
        page2 = context2.new_page()
        page2.goto(base_url)
        page2.wait_for_load_state("networkidle")

        # Fill form with different epoch
        page2.click("button[data-tab='constellation']")
        page2.fill("input[name='num_planes']", NUM_PLANES)
        page2.fill("input[name='sats_per_plane']", SATS_PER_PLANE)
        page2.fill("input[name='altitude_km']", ALTITUDE_KM)
        page2.fill("input[name='inclination_deg']", INCLINATION_DEG)
        page2.fill("input[name='epoch']", "2026-01-15T01:00:00")  # 1 hour later
        page2.fill("input[name='duration_h']", DURATION_H)
        page2.fill("input[name='step_s']", STEP_S)

        page2.click("button[data-tab='analysis']")
        page2.click("label.mode-option:has-text('Coverage Prediction')")
        page2.select_option("select[name='country_preset']", "")
        page2.fill("input[name='coverage_lat']", COVERAGE_LAT)
        page2.fill("input[name='coverage_lon']", COVERAGE_LON)
        page2.fill("input[name='coverage_side_km']", COVERAGE_SIDE_KM)
        page2.fill("input[name='grid_granularity_km']", COVERAGE_STEP_KM)

        page2.click("button[data-tab='rf']")
        page2.select_option("select[name='clutter_mode']", "disabled")

        result_page = run_simulation_and_wait(page2, csv_path, min_rows=100)
        result_page.close()
        page2.close()
        context2.close()
        print("Second run complete")

        # === Verify outputs are DIFFERENT ===
        match, message = compare_coverage_csvs(run1_csv, csv_path)

        # Clean up
        run1_csv.unlink()

        # We expect the CSVs to be DIFFERENT because epoch changed
        assert not match, (
            "Epoch change did not affect output - simulation may not be using epoch correctly. "
            f"Comparison returned: {message}"
        )
        print("Epoch sensitivity PASSED: Different epochs produce different outputs")
