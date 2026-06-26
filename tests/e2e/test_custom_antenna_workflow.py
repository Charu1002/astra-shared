#!/usr/bin/env python3
"""Browser E2E coverage for the Custom Pattern upload and analysis workflow."""

import pytest
from playwright.sync_api import Page, expect

CUSTOM_PATTERN_CSV = b"""psi_deg,phi_deg,gain_dbi
0,0,0
0,90,-1
30,0,-3
30,90,-4
"""


@pytest.mark.e2e
def test_custom_pattern_upload_and_synthetic_point_analysis(page: Page, base_url: str):
    """A valid uploaded custom pattern can be used in a complete browser run."""
    page.goto(base_url)

    page.click("button[data-tab='rf']")
    page.select_option("select[name='antenna_model']", "custom")
    expect(page.locator("#custom-upload-field")).to_be_visible()

    page.set_input_files(
        "#custom_pattern_file",
        {
            "name": "custom_pattern.csv",
            "mimeType": "text/csv",
            "buffer": CUSTOM_PATTERN_CSV,
        },
    )
    page.click("#custom_pattern_upload_btn")
    expect(page.locator("#custom-upload-status")).to_contain_text("Loaded", timeout=10_000)

    page.click("button[data-tab='constellation']")
    page.fill("input[name='num_planes']", "2")
    page.fill("input[name='sats_per_plane']", "4")
    page.fill("input[name='altitude_km']", "550")
    page.fill("input[name='duration_h']", "0.1")
    page.fill("input[name='step_s']", "30")

    page.click("button[data-tab='analysis']")
    page.fill("input[name='point_lat']", "35.6762")
    page.fill("input[name='point_lon']", "139.6503")

    page.click("#runSimBtn")
    page.wait_for_timeout(5_000)
    result_page = page.context.pages[-1]
    result_page.wait_for_load_state("networkidle", timeout=60_000)

    expect(result_page.locator("body")).to_be_visible()
    content = result_page.content()
    assert "422 Unprocessable Entity" not in content
    assert "500 Internal Server Error" not in content
