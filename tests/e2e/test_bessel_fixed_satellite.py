#!/usr/bin/env python3
"""
E2E visual regression test for Bessel antenna pattern with fixed satellite.

This test configures a single fixed satellite over Bangalore with a Bessel
antenna pattern, captures a screenshot, and compares it against a baseline
image to verify the characteristic Bessel pattern (concentric rings/sidelobes).

USAGE:
    # Run test (compares against baseline)
    pytest tests/e2e/test_bessel_fixed_satellite.py -v

    # Run with visible browser
    pytest tests/e2e/test_bessel_fixed_satellite.py -v --headed

    # Update baseline image (when pattern is verified correct)
    pytest tests/e2e/test_bessel_fixed_satellite.py -v --update-baselines

Baseline: tests/e2e/baselines/bessel_fixed_sat_bangalore.png
"""
import io
from pathlib import Path

import pytest
from PIL import Image
from playwright.sync_api import Page


def compare_images(baseline_path: Path, current_bytes: bytes, tolerance: float = 0.01) -> tuple[bool, float, Image.Image | None]:
    """
    Compare current screenshot against baseline image.

    Args:
        baseline_path: Path to baseline image
        current_bytes: Current screenshot as bytes
        tolerance: Maximum allowed difference ratio (0.01 = 1%)

    Returns:
        Tuple of (passed, diff_ratio, diff_image)
        - passed: True if difference is within tolerance
        - diff_ratio: Ratio of different pixels (0.0 to 1.0)
        - diff_image: Visual diff image (None if passed)
    """
    if not baseline_path.exists():
        return False, 1.0, None

    # Load images
    baseline = Image.open(baseline_path).convert("RGB")
    current = Image.open(io.BytesIO(current_bytes)).convert("RGB")

    # Check dimensions match
    if baseline.size != current.size:
        return False, 1.0, None

    # Pixel-by-pixel comparison
    baseline_pixels = baseline.load()
    current_pixels = current.load()
    width, height = baseline.size

    diff_image = Image.new("RGB", (width, height))
    diff_pixels = diff_image.load()

    diff_count = 0
    total_pixels = width * height

    # Compare each pixel with threshold for color differences
    # Higher threshold needed for 3D rendering variations (Cesium/WebGL)
    color_threshold = 30  # Allow color variations (0-255 scale)

    for y in range(height):
        for x in range(width):
            br, bg, bb = baseline_pixels[x, y]
            cr, cg, cb = current_pixels[x, y]

            # Check if pixel differs beyond threshold
            if (abs(br - cr) > color_threshold or
                abs(bg - cg) > color_threshold or
                abs(bb - cb) > color_threshold):
                diff_count += 1
                # Highlight difference in red
                diff_pixels[x, y] = (255, 0, 0)
            else:
                # Show original pixel (dimmed)
                diff_pixels[x, y] = (cr // 3, cg // 3, cb // 3)

    diff_ratio = diff_count / total_pixels
    passed = diff_ratio <= tolerance

    return passed, diff_ratio, diff_image if not passed else None


@pytest.mark.e2e
class TestBesselFixedSatellite:
    """Visual regression test for Bessel antenna pattern with fixed satellite."""

    BASELINE_NAME = "bessel_fixed_sat_bangalore.png"
    # Tolerance for Cesium 3D rendering variations (WebGL/GPU differences)
    DIFF_TOLERANCE = 0.05  # 5% pixel difference allowed

    def test_bessel_pattern_fixed_satellite_bangalore(
        self, page: Page, base_url: str, baseline_dir: Path, request
    ):
        """
        Configure fixed satellite over Bangalore with Bessel pattern and verify
        the heatmap matches the baseline image.

        Test configuration:
        - Satellite Mode: Fixed (single stationary satellite)
        - Satellite Position: 12.97°N, 77.59°E (Bangalore)
        - Satellite Altitude: 500 km
        - Analysis Mode: Coverage Prediction
        - Coverage Center: 12.97°N, 77.59°E (Bangalore)
        - Coverage Area: 150 km x 150 km (custom)
        - Grid Spacing: 2 km (fine grid to show sidelobes)
        - Antenna Pattern: Bessel

        Expected result:
        - Heatmap with concentric rings (Bessel sidelobes)
        - Central bright spot with visible rings radiating outward
        - Pattern resembles a "bullseye" with rings of varying intensity
        """
        baseline_path = baseline_dir / self.BASELINE_NAME
        update_baselines = request.config.getoption("--update-baselines", default=False)

        # 1. Navigate to form
        page.goto(base_url)
        page.wait_for_load_state("networkidle")

        # 2. Constellation tab: Set fixed satellite mode
        page.click("button[data-tab='constellation']")
        page.wait_for_timeout(300)

        page.click("label.mode-option:has-text('Single Fixed Satellite')")
        page.wait_for_timeout(300)

        # Fill in fixed satellite parameters (Bangalore coordinates)
        page.fill("input[name='fixed_sat_lat']", "12.97")
        page.fill("input[name='fixed_sat_lon']", "77.59")
        page.fill("input[name='fixed_sat_alt_km']", "500")

        # 3. Analysis tab: Set coverage with custom area
        page.click("button[data-tab='analysis']")
        page.wait_for_timeout(300)

        page.click("label.mode-option:has-text('Coverage Prediction')")
        page.wait_for_timeout(300)

        page.select_option("select[name='country_preset']", "")
        page.wait_for_timeout(300)

        # Fill in coverage area parameters (centered on Bangalore)
        page.fill("input[name='coverage_lat']", "12.97")
        page.fill("input[name='coverage_lon']", "77.59")
        page.fill("input[name='coverage_side_km']", "150")
        page.fill("input[name='grid_granularity_km']", "2")

        # 4. RF tab: Set Bessel antenna pattern and disable clutter
        page.click("button[data-tab='rf']")
        page.wait_for_timeout(300)

        page.select_option("select[name='antenna_model']", "bessel")
        page.select_option("select[name='clutter_mode']", "disable")
        page.wait_for_timeout(300)

        # 5. Run simulation
        with page.expect_popup(timeout=180000) as popup_info:
            page.click("#runSimBtn")

        result_page = popup_info.value

        # 6. Wait for coverage viewer to be ready
        result_page.wait_for_url("**/globe?*", timeout=180000)
        result_page.wait_for_selector("#cesiumContainer", timeout=30000)

        # Wait for heatmap generation to complete (loading indicator becomes hidden)
        result_page.wait_for_selector("#loading", state="hidden", timeout=60000)

        # Wait for camera fly animation to complete (1.5s duration + buffer)
        result_page.wait_for_timeout(3000)

        # 7. Capture screenshot
        screenshot_bytes = result_page.screenshot()

        # 8. Compare or update baseline
        if update_baselines:
            # Update mode: save current screenshot as new baseline
            baseline_path.write_bytes(screenshot_bytes)
            print(f"\nBaseline updated: {baseline_path}")
            return

        # Comparison mode: check against baseline
        if not baseline_path.exists():
            # No baseline exists - save current and fail with instructions
            baseline_path.write_bytes(screenshot_bytes)
            pytest.fail(
                f"No baseline image found. Created new baseline at:\n"
                f"  {baseline_path}\n\n"
                f"Please verify the image shows correct Bessel pattern, then re-run the test."
            )

        # Compare images
        passed, diff_ratio, diff_image = compare_images(
            baseline_path, screenshot_bytes, self.DIFF_TOLERANCE
        )

        if not passed:
            # Save current screenshot and diff for debugging
            current_path = baseline_dir / "bessel_fixed_sat_bangalore_CURRENT.png"
            diff_path = baseline_dir / "bessel_fixed_sat_bangalore_DIFF.png"

            current_path.write_bytes(screenshot_bytes)
            if diff_image:
                diff_image.save(str(diff_path))

            pytest.fail(
                f"Screenshot differs from baseline by {diff_ratio*100:.2f}% "
                f"(tolerance: {self.DIFF_TOLERANCE*100:.1f}%)\n\n"
                f"Files saved for comparison:\n"
                f"  Baseline: {baseline_path}\n"
                f"  Current:  {current_path}\n"
                f"  Diff:     {diff_path}\n\n"
                f"If the new screenshot is correct, update baseline with:\n"
                f"  pytest tests/e2e/test_bessel_fixed_satellite.py --update-baselines"
            )

        print(f"\nVisual comparison passed (diff: {diff_ratio*100:.2f}%)")
