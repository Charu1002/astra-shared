#!/usr/bin/env python3
"""
E2E tests verifying CLI and GUI produce identical CSV output.

Both cli_engine.run_batch() and the web UI use the same core computation
modules but different parameter-parsing paths.  These tests:

1. Fill the web form with test parameters and click Run Simulation
2. Wait for the GUI to write LastRunConfig.json + its CSV output
3. Read LastRunConfig.json and extract the config dict
4. Pass that config to cli_engine.run_batch() → produces a CLI CSV
5. Compare GUI CSV vs CLI CSV using csv_compare.compare_csvs()

All tests use synthetic constellations with a fixed epoch, clutter and
atmospheric loss disabled, and small grids for speed.
"""
import json
import sys
import time
from pathlib import Path

import pytest
from playwright.sync_api import Page

# Project root for imports
PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from csv_compare import (
    COVERAGE_STRING_COLUMNS,
    COVERAGE_TOLERANCES,
    FOOTPRINT_STRING_COLUMNS,
    FOOTPRINT_TOLERANCES,
    POINT_INT_COLUMNS,
    POINT_STRING_COLUMNS,
    POINT_TOLERANCES,
    compare_csvs,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

FIXED_EPOCH = "2025-01-15T12:00"
LAST_RUN_CONFIG = "LastRunConfig.json"

# Constellation: 3 planes × 4 sats = 12 total
NUM_PLANES = "3"
SATS_PER_PLANE = "4"
ALTITUDE_KM = "550"
INCLINATION_DEG = "53"

# Duration / step for coverage + footprint
DURATION_H = "0.1"
STEP_S = "120"

# Coverage grid
COVERAGE_LAT = "12.97"
COVERAGE_LON = "77.59"
COVERAGE_SIDE_KM = "200"
COVERAGE_STEP_KM = "50"

# Point analysis ground station (Bangalore)
POINT_LAT = "12.97"
POINT_LON = "77.59"

# Footprint threshold
FOOTPRINT_THRESHOLD = "-80"

# RF (non-zero additional_losses to avoid JS falsy-zero bug)
TX_POWER = "40"
MAX_GAIN = "30"
FREQUENCY_GHZ = "12"
BEAMWIDTH = "4.5"
ADDITIONAL_LOSSES = "2.0"
POLARIZATION_LOSS = "1.0"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def wait_for_csv_data(csv_path: Path, min_rows: int = 1, timeout: int = 180) -> bool:
    """Wait for CSV file to have sufficient data rows."""
    start = time.time()
    while time.time() - start < timeout:
        if csv_path.exists():
            try:
                with open(csv_path, newline="", encoding="utf-8") as f:
                    rows = len(f.readlines())
                    if rows > min_rows:  # header + at least min_rows data rows
                        return True
            except OSError:
                pass  # File may be locked
        time.sleep(2)
    return False


def _fill_constellation_tab(page: Page) -> None:
    """Fill constellation tab with shared test parameters."""
    page.click("button[data-tab='constellation']")
    page.wait_for_timeout(300)

    page.fill("input[name='num_planes']", NUM_PLANES)
    page.fill("input[name='sats_per_plane']", SATS_PER_PLANE)
    page.fill("input[name='altitude_km']", ALTITUDE_KM)
    page.fill("input[name='inclination_deg']", INCLINATION_DEG)
    page.fill("input[name='epoch']", FIXED_EPOCH)


def _fill_rf_tab(page: Page) -> None:
    """Fill RF tab with shared test parameters."""
    page.click("button[data-tab='rf']")
    page.wait_for_timeout(300)

    page.fill("input[name='tx_power_dbw']", TX_POWER)
    page.fill("input[name='max_gain_dbi']", MAX_GAIN)
    page.fill("input[name='frequency_ghz']", FREQUENCY_GHZ)
    page.fill("input[name='beamwidth_deg']", BEAMWIDTH)
    page.select_option("select[name='clutter_mode']", "disable")
    page.select_option("select[name='atmospheric_mode']", "disable")
    page.fill("input[name='additional_losses_db']", ADDITIONAL_LOSSES)
    page.fill("input[name='polarization_loss_db']", POLARIZATION_LOSS)


def fill_coverage_form(page: Page, base_url: str) -> None:
    """Fill form for synthetic coverage prediction."""
    page.goto(base_url)
    page.wait_for_load_state("networkidle")

    # Constellation tab
    _fill_constellation_tab(page)
    page.fill("input[name='duration_h']", DURATION_H)
    page.fill("input[name='step_s']", STEP_S)

    # Analysis tab — coverage mode
    page.click("button[data-tab='analysis']")
    page.wait_for_timeout(300)
    page.click("label.mode-option:has-text('Coverage Prediction')")
    page.select_option("select[name='country_preset']", "")  # Custom area
    page.wait_for_timeout(300)
    page.fill("input[name='coverage_lat']", COVERAGE_LAT)
    page.fill("input[name='coverage_lon']", COVERAGE_LON)
    page.fill("input[name='coverage_side_km']", COVERAGE_SIDE_KM)
    page.fill("input[name='grid_granularity_km']", COVERAGE_STEP_KM)
    page.fill("input[name='coverage_min_el']", "10")
    page.fill("input[name='coverage_duration_h']", DURATION_H)
    page.fill("input[name='coverage_step_s']", STEP_S)

    # RF tab
    _fill_rf_tab(page)


def fill_point_form(page: Page, base_url: str) -> None:
    """Fill form for synthetic point analysis."""
    page.goto(base_url)
    page.wait_for_load_state("networkidle")

    # Constellation tab
    _fill_constellation_tab(page)
    page.fill("input[name='duration_h']", DURATION_H)
    page.fill("input[name='step_s']", STEP_S)

    # Analysis tab — point analysis (default mode)
    page.click("button[data-tab='analysis']")
    page.wait_for_timeout(300)
    page.click("label.mode-option:has-text('Point Analysis')")
    page.fill("input[name='point_lat']", POINT_LAT)
    page.fill("input[name='point_lon']", POINT_LON)
    page.fill("input[name='point_min_el']", "10")

    # RF tab
    _fill_rf_tab(page)


def fill_footprint_form(page: Page, base_url: str) -> None:
    """Fill form for synthetic footprint analysis."""
    page.goto(base_url)
    page.wait_for_load_state("networkidle")

    # Constellation tab
    _fill_constellation_tab(page)
    page.fill("input[name='duration_h']", DURATION_H)
    page.fill("input[name='step_s']", STEP_S)

    # Analysis tab — footprint mode
    page.click("button[data-tab='analysis']")
    page.wait_for_timeout(300)
    page.click("label.mode-option:has-text('Satellite Footprint')")
    page.fill("input[name='rx_power_threshold_dbm']", FOOTPRINT_THRESHOLD)
    page.fill("input[name='footprint_duration_h']", DURATION_H)
    page.fill("input[name='footprint_step_s']", STEP_S)

    # RF tab
    _fill_rf_tab(page)


def submit_and_wait_for_csv(
    page: Page, csv_path: Path, min_rows: int = 1, is_point: bool = False
) -> Page:
    """Click Run Simulation, wait for popup, wait for viewer, wait for CSV.

    For coverage/footprint modes the popup goes through a loading page that
    eventually redirects to ``?ready=1``.  For synthetic point analysis the
    server computes synchronously and renders the viewer directly — so we
    wait for the page to finish loading instead.

    Args:
        page: The form page.
        csv_path: Path to the expected CSV output file.
        min_rows: Minimum data rows expected in the CSV.
        is_point: True for synthetic point analysis (no ready=1 redirect).

    Returns:
        The result page (viewer).
    """
    with page.expect_popup(timeout=180000) as popup_info:
        page.click("#runSimBtn")

    result_page = popup_info.value

    if is_point:
        # Synthetic point analysis: the server computes synchronously.
        # The popup stays at /view?... until the template is rendered.
        result_page.wait_for_load_state("load", timeout=180000)
        result_page.wait_for_selector("#cesiumContainer", timeout=60000)
    else:
        # Coverage / footprint: loading page redirects to ?ready=1
        result_page.wait_for_load_state("domcontentloaded", timeout=90000)

        max_wait = 180  # seconds
        poll_interval = 2
        waited = 0
        while waited < max_wait:
            current_url = result_page.url
            if "ready=1" in current_url:
                break
            if result_page.locator(".error:visible").count() > 0:
                error_text = result_page.locator(".error").text_content()
                raise AssertionError(f"Error on loading page: {error_text}")
            time.sleep(poll_interval)
            waited += poll_interval

        if waited >= max_wait:
            raise AssertionError(
                f"Timeout waiting for viewer ready. Final URL: {result_page.url}"
            )

    # Wait for CSV to be fully written
    assert wait_for_csv_data(csv_path, min_rows=min_rows, timeout=180), (
        f"Timeout waiting for CSV to reach {min_rows} rows"
    )

    return result_page


def load_last_run_config(project_root: Path) -> dict:
    """Read LastRunConfig.json and return the inner config dict."""
    path = project_root / LAST_RUN_CONFIG
    assert path.exists(), f"LastRunConfig.json not found at {path}"
    with open(path, encoding="utf-8") as f:
        payload = json.load(f)
    config = payload.get("config")
    assert config is not None, "LastRunConfig.json has no 'config' key"
    return config


def run_cli_with_config(config: dict, tmp_path: Path) -> Path:
    """Run cli_engine.run_batch() with the given config, return CSV path."""
    from cli_engine import run_batch

    output_dir = tmp_path / "cli_output"
    output_dir.mkdir(parents=True, exist_ok=True)
    return run_batch(config, output_dir, progress_cb=lambda msg: print(f"  [CLI] {msg}"))


# ---------------------------------------------------------------------------
# Test class
# ---------------------------------------------------------------------------


@pytest.mark.e2e
class TestCLIvsGUI:
    """Verify CLI and web UI produce identical CSV output."""

    def test_coverage_output_matches(
        self,
        page: Page,
        base_url: str,
        project_root: Path,
        tmp_path: Path,
        csv_cleanup,
    ):
        """Coverage CSV from GUI matches CLI output."""
        gui_csv = project_root / "coverage_grid.csv"

        # 1. Run GUI
        fill_coverage_form(page, base_url)
        result_page = submit_and_wait_for_csv(page, gui_csv, min_rows=10)
        result_page.close()

        # 2. Get config from LastRunConfig.json
        config = load_last_run_config(project_root)

        # 3. Run CLI with same config
        cli_csv = run_cli_with_config(config, tmp_path)
        assert cli_csv.exists(), f"CLI did not produce CSV at {cli_csv}"

        # 4. Compare
        match, msg = compare_csvs(
            cli_csv, gui_csv, COVERAGE_TOLERANCES, COVERAGE_STRING_COLUMNS
        )
        assert match, f"Coverage CLI vs GUI mismatch: {msg}"
        print(f"Coverage PASSED: {msg}")

    def test_point_output_matches(
        self,
        page: Page,
        base_url: str,
        project_root: Path,
        tmp_path: Path,
        csv_cleanup,
    ):
        """Point analysis CSV from GUI matches CLI output."""
        gui_csv = project_root / "point_analysis.csv"

        # 1. Run GUI (synthetic point computes synchronously, no ready=1)
        fill_point_form(page, base_url)
        result_page = submit_and_wait_for_csv(
            page, gui_csv, min_rows=1, is_point=True
        )
        result_page.close()

        # 2. Get config from LastRunConfig.json
        config = load_last_run_config(project_root)

        # 3. Run CLI with same config
        cli_csv = run_cli_with_config(config, tmp_path)
        assert cli_csv.exists(), f"CLI did not produce CSV at {cli_csv}"

        # 4. Compare
        match, msg = compare_csvs(
            cli_csv,
            gui_csv,
            POINT_TOLERANCES,
            POINT_STRING_COLUMNS,
            POINT_INT_COLUMNS,
        )
        assert match, f"Point CLI vs GUI mismatch: {msg}"
        print(f"Point PASSED: {msg}")

    def test_footprint_output_matches(
        self,
        page: Page,
        base_url: str,
        project_root: Path,
        tmp_path: Path,
    ):
        """Footprint CSV from GUI matches CLI output."""
        gui_csv = project_root / "satellite_footprint.csv"

        # Clean up satellite_footprint.csv manually (not in csv_cleanup fixture)
        if gui_csv.exists():
            try:
                gui_csv.unlink()
            except OSError:
                pass

        try:
            # 1. Run GUI
            fill_footprint_form(page, base_url)
            result_page = submit_and_wait_for_csv(page, gui_csv, min_rows=1)
            result_page.close()

            # 2. Get config from LastRunConfig.json
            config = load_last_run_config(project_root)

            # 3. Run CLI with same config
            cli_csv = run_cli_with_config(config, tmp_path)
            assert cli_csv.exists(), f"CLI did not produce CSV at {cli_csv}"

            # 4. Compare
            match, msg = compare_csvs(
                cli_csv,
                gui_csv,
                FOOTPRINT_TOLERANCES,
                FOOTPRINT_STRING_COLUMNS,
            )
            assert match, f"Footprint CLI vs GUI mismatch: {msg}"
            print(f"Footprint PASSED: {msg}")

        finally:
            # Clean up satellite_footprint.csv
            if gui_csv.exists():
                try:
                    gui_csv.unlink()
                except OSError:
                    pass
