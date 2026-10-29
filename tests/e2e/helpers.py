#!/usr/bin/env python3
"""
Helper functions for E2E tests.

These functions provide common workflows that can be reused across tests.
"""

import csv
from pathlib import Path


def select_country_preset(page, value: str) -> None:
    """Select a coverage country preset through the hidden native select.

    The app now renders a custom country picker and hides the native
    ``select[name='country_preset']``. Older tests used Playwright's
    ``select_option`` on the native select; setting the value in-page keeps the
    test aligned with the app's form submission model while still dispatching
    the same change event the custom picker uses.
    """
    page.evaluate(
        """(value) => {
            const select = document.querySelector("select[name='country_preset']");
            if (!select) throw new Error("country_preset select not found");
            select.value = value;
            select.dispatchEvent(new Event('change', {bubbles: true}));
            if (typeof window.syncCountryPresetPickerFromSelect === 'function') {
                window.syncCountryPresetPickerFromSelect(select);
            }
        }""",
        value,
    )


def select_city_preset(page, value: str) -> None:
    """Switch the coverage area to City Preset mode and select ``value``.

    ``value`` is a ``CITY_PRESETS`` key such as ``"india/bengaluru"``. The city
    boundary's bbox defines the coverage area, so no center/side inputs apply.
    """
    page.click("button.aoi-mode-option[data-aoi-mode='city_preset']")
    page.evaluate(
        """(value) => {
            const select = document.querySelector("select[name='city_preset']");
            if (!select) throw new Error("city_preset select not found");
            select.value = value;
            if (select.value !== value) throw new Error("unknown city preset: " + value);
            select.dispatchEvent(new Event('change', {bubbles: true}));
            if (typeof window.syncCityPresetPickerFromSelect === 'function') {
                window.syncCityPresetPickerFromSelect(select);
            }
        }""",
        value,
    )


def select_state_preset(page, country: str, state: str) -> None:
    """Select a country preset, then one of its states (India or USA).

    Both selections fetch preset data asynchronously and the responses can
    overwrite ``grid_granularity_km``, so this waits for every fetch to finish.
    Fill ``grid_granularity_km`` only after calling this.
    """
    with page.expect_response(lambda r: "/states/" in r.url), page.expect_response(
        lambda r: "/country_preset/" in r.url
    ):
        select_country_preset(page, country)
    page.wait_for_function(
        """(state) => Array.from(document.querySelectorAll("select[name='state_preset'] option"))
            .some(o => o.value === state)""",
        arg=state,
    )
    with page.expect_response(lambda r: "/state_preset/" in r.url):
        page.evaluate(
            """(state) => {
                const select = document.querySelector("select[name='state_preset']");
                select.value = state;
                select.dispatchEvent(new Event('change', {bubbles: true}));
                if (typeof window.syncStatePresetPickerFromSelect === 'function') {
                    window.syncStatePresetPickerFromSelect(select);
                }
            }""",
            state,
        )


def verify_csv_structure(filepath: Path, required_columns: list[str]) -> tuple[bool, str]:
    """
    Verify CSV has required columns and at least one data row.

    Args:
        filepath: Path to CSV file
        required_columns: List of column names that must exist

    Returns:
        Tuple of (success, message)
    """
    if not filepath.exists():
        return False, f"File does not exist: {filepath}"

    try:
        with open(filepath, newline="", encoding="utf-8") as f:
            reader = csv.reader(f)
            header = next(reader, None)

            if header is None:
                return False, "CSV file is empty (no header)"

            # Check required columns
            missing = [col for col in required_columns if col not in header]
            if missing:
                return False, f"Missing columns: {missing}"

            # Check for at least one data row
            first_row = next(reader, None)
            if first_row is None:
                return False, "CSV has header but no data rows"

            return True, "CSV structure valid"
    except Exception as e:
        return False, f"Error reading CSV: {e}"


def run_synthetic_point_analysis(page, base_url: str, **kwargs):
    """
    Helper to run point analysis with synthetic constellation.

    Args:
        page: Playwright page
        base_url: Server base URL
        **kwargs: Override defaults for num_planes, sats_per_plane, altitude_km,
                  inclination_deg, duration_h, step_s, point_lat, point_lon, min_el
    """
    # Use larger constellation to ensure reliable satellite visibility
    defaults = {
        "num_planes": "6",
        "sats_per_plane": "22",
        "altitude_km": "550",
        "inclination_deg": "53",
        "duration_h": "0.1",
        "step_s": "30",
        "point_lat": "35.6762",
        "point_lon": "139.6503",
        "min_el": "10",
    }
    params = {**defaults, **kwargs}

    page.goto(base_url)
    page.wait_for_load_state("networkidle")

    # Configure constellation (click tab first since it may not be visible by default)
    page.click("button[data-tab='constellation']")
    page.fill("input[name='num_planes']", params["num_planes"])
    page.fill("input[name='sats_per_plane']", params["sats_per_plane"])
    page.fill("input[name='altitude_km']", params["altitude_km"])
    page.fill("input[name='inclination_deg']", params["inclination_deg"])
    page.fill("input[name='duration_h']", params["duration_h"])
    page.fill("input[name='step_s']", params["step_s"])

    # Configure point analysis
    page.click("button[data-tab='analysis']")
    page.fill("input[name='point_lat']", params["point_lat"])
    page.fill("input[name='point_lon']", params["point_lon"])
    page.fill("input[name='point_min_el']", params["min_el"])

    # Run simulation - use expect_popup for proper popup handling
    with page.expect_popup(timeout=120000) as popup_info:
        page.click("#runSimBtn")
    result_page = popup_info.value

    # Wait for the page to fully load (synthetic mode computes all data before rendering)
    result_page.wait_for_load_state("networkidle", timeout=120000)

    return result_page


def run_synthetic_coverage(page, base_url: str, **kwargs):
    """
    Helper to run coverage prediction with synthetic constellation.

    Args:
        page: Playwright page
        base_url: Server base URL
        **kwargs: Override defaults for constellation and coverage params
    """
    # Use smaller constellation and the largest valid grid step for faster test execution.
    defaults = {
        "num_planes": "3",
        "sats_per_plane": "6",
        "altitude_km": "550",
        "country_preset": "japan",
        "grid_granularity_km": "100",
        "coverage_duration_h": "0.1",
        "coverage_step_s": "60",
    }
    params = {**defaults, **kwargs}

    page.goto(base_url)
    page.wait_for_load_state("networkidle")

    # Configure constellation (click tab first since it may not be visible by default)
    page.click("button[data-tab='constellation']")
    page.fill("input[name='num_planes']", params["num_planes"])
    page.fill("input[name='sats_per_plane']", params["sats_per_plane"])
    page.fill("input[name='altitude_km']", params["altitude_km"])

    # Configure coverage
    page.click("button[data-tab='analysis']")
    page.click("label.mode-option:has-text('Coverage Prediction')")
    select_country_preset(page, params["country_preset"])
    page.wait_for_timeout(500)

    page.fill("input[name='grid_granularity_km']", params["grid_granularity_km"])
    page.fill("input[name='coverage_duration_h']", params["coverage_duration_h"])
    page.fill("input[name='coverage_step_s']", params["coverage_step_s"])

    # Run simulation - use expect_popup for proper popup handling
    # Coverage mode opens a loading page first, then redirects to the viewer
    with page.expect_popup(timeout=120000) as popup_info:
        page.click("#runSimBtn")
    result_page = popup_info.value

    # Wait for the loading page to redirect and coverage viewer to fully load
    # The loading page polls /globe_progress and redirects to /globe?ready=1 when complete
    # We wait for Cesium's animation widget which indicates the viewer is ready
    result_page.wait_for_selector(".cesium-viewer-animationContainer", timeout=180000)

    return result_page
