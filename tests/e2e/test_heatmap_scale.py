#!/usr/bin/env python3
"""
E2E tests for heatmap scale controls (min/max) in coverage mode.

Tests cover:
1. JS-level color mapping with custom min/max bounds (receivedPowerToRgba)
2. CINR color mapping independence from Rx scale settings
3. Coverage viewer scale control UI (apply, reset, enter key)
4. Scale input validation (NaN, clamping, min >= max, gap < 1)
5. Cross-mode verification (scale controls absent in other viewers)

USAGE:
    # Run all heatmap scale tests
    pytest tests/e2e/test_heatmap_scale.py -v

    # Run only the fast JS unit tests (no simulation needed)
    pytest tests/e2e/test_heatmap_scale.py -v -k "ColorMapping or Cinr"

    # Run with visible browser
    pytest tests/e2e/test_heatmap_scale.py -v --headed
"""
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from .helpers import run_synthetic_coverage

PROJECT_ROOT = Path(__file__).parent.parent.parent


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def heatmap_page(page: Page) -> Page:
    """Load HeatmapGenerator JS into a blank page for unit testing."""
    page.goto("about:blank")
    page.add_script_tag(
        path=str(PROJECT_ROOT / "static" / "js" / "heatmap-generator.js")
    )
    return page


@pytest.fixture(scope="module")
def coverage_viewer(browser, base_url):
    """
    Run a synthetic coverage simulation once and yield the viewer page.

    Module-scoped so all scale UI tests share one simulation run.
    Each test should call reset_scale() before asserting to ensure clean state.
    """
    context = browser.new_context(
        viewport={"width": 1920, "height": 1080},
        ignore_https_errors=True,
    )
    main_page = context.new_page()
    result_page = run_synthetic_coverage(main_page, base_url)
    # Give the viewer time to fully initialize JS
    result_page.wait_for_timeout(2000)
    yield result_page
    context.close()


def reset_scale(viewer_page: Page) -> None:
    """Reset scale controls to defaults (-130 / -60) for test isolation."""
    viewer_page.click("#scale-reset")
    viewer_page.wait_for_timeout(300)


# ---------------------------------------------------------------------------
# Part 1: JS-level unit tests for receivedPowerToRgba
# ---------------------------------------------------------------------------

@pytest.mark.e2e
class TestHeatmapColorMapping:
    """Unit tests for HeatmapGenerator.receivedPowerToRgba with custom min/max.

    These load the JS file into a blank page — no server simulation needed.
    """

    def test_default_constants(self, heatmap_page: Page) -> None:
        """DEFAULT_RX_MIN and DEFAULT_RX_MAX match expected values."""
        result = heatmap_page.evaluate("""() => ({
            min: HeatmapGenerator.DEFAULT_RX_MIN,
            max: HeatmapGenerator.DEFAULT_RX_MAX,
        })""")
        assert result["min"] == -130
        assert result["max"] == -60

    def test_min_power_maps_to_red(self, heatmap_page: Page) -> None:
        """Value at min power should be pure red (255, 0, 0)."""
        color = heatmap_page.evaluate(
            "() => HeatmapGenerator.receivedPowerToRgba(-130, -130, -60)"
        )
        assert color["r"] == 255
        assert color["g"] == 0
        assert color["b"] == 0
        assert color["a"] == 179

    def test_max_power_maps_to_green(self, heatmap_page: Page) -> None:
        """Value at max power should be pure green (0, 255, 0)."""
        color = heatmap_page.evaluate(
            "() => HeatmapGenerator.receivedPowerToRgba(-60, -130, -60)"
        )
        assert color["r"] == 0
        assert color["g"] == 255
        assert color["b"] == 0
        assert color["a"] == 179

    def test_midpoint_maps_to_yellow(self, heatmap_page: Page) -> None:
        """Value at midpoint should be yellow (255, 255, 0)."""
        # -95 is the midpoint of [-130, -60]: (-130 + -60) / 2 = -95
        color = heatmap_page.evaluate(
            "() => HeatmapGenerator.receivedPowerToRgba(-95, -130, -60)"
        )
        assert color["r"] == 255
        assert color["g"] == 255
        assert color["b"] == 0

    def test_custom_range_min_is_red(self, heatmap_page: Page) -> None:
        """With custom range -100 to -50, value at -100 should be red."""
        color = heatmap_page.evaluate(
            "() => HeatmapGenerator.receivedPowerToRgba(-100, -100, -50)"
        )
        assert color["r"] == 255
        assert color["g"] == 0

    def test_custom_range_max_is_green(self, heatmap_page: Page) -> None:
        """With custom range -100 to -50, value at -50 should be green."""
        color = heatmap_page.evaluate(
            "() => HeatmapGenerator.receivedPowerToRgba(-50, -100, -50)"
        )
        assert color["r"] == 0
        assert color["g"] == 255

    def test_custom_range_midpoint_is_yellow(self, heatmap_page: Page) -> None:
        """With custom range -100 to -50, midpoint -75 should be yellow."""
        color = heatmap_page.evaluate(
            "() => HeatmapGenerator.receivedPowerToRgba(-75, -100, -50)"
        )
        assert color["r"] == 255
        assert color["g"] == 255
        assert color["b"] == 0

    def test_value_below_min_clamps_to_red(self, heatmap_page: Page) -> None:
        """Value well below custom min should clamp to t=0 (red)."""
        color = heatmap_page.evaluate(
            "() => HeatmapGenerator.receivedPowerToRgba(-200, -100, -50)"
        )
        assert color["r"] == 255
        assert color["g"] == 0, "Below-min value should clamp to pure red"

    def test_value_above_max_clamps_to_green(self, heatmap_page: Page) -> None:
        """Value above custom max should clamp to t=1 (green)."""
        color = heatmap_page.evaluate(
            "() => HeatmapGenerator.receivedPowerToRgba(10, -100, -50)"
        )
        assert color["r"] == 0
        assert color["g"] == 255, "Above-max value should clamp to pure green"

    def test_narrow_range_gradient(self, heatmap_page: Page) -> None:
        """Narrow range (-90 to -80) should still produce correct red/yellow/green."""
        colors = heatmap_page.evaluate("""() => ({
            at_min: HeatmapGenerator.receivedPowerToRgba(-90, -90, -80),
            at_mid: HeatmapGenerator.receivedPowerToRgba(-85, -90, -80),
            at_max: HeatmapGenerator.receivedPowerToRgba(-80, -90, -80),
        })""")
        assert colors["at_min"]["r"] == 255 and colors["at_min"]["g"] == 0
        assert colors["at_mid"]["r"] == 255 and colors["at_mid"]["g"] == 255
        assert colors["at_max"]["r"] == 0 and colors["at_max"]["g"] == 255

    def test_same_value_different_scales(self, heatmap_page: Page) -> None:
        """Same Rx power should map to different colors under different scales."""
        colors = heatmap_page.evaluate("""() => ({
            default_scale: HeatmapGenerator.receivedPowerToRgba(-95, -130, -60),
            at_new_min:    HeatmapGenerator.receivedPowerToRgba(-95, -95,  -60),
            at_new_max:    HeatmapGenerator.receivedPowerToRgba(-95, -130, -95),
        })""")
        # Default scale: -95 is midpoint → yellow
        assert colors["default_scale"]["r"] == 255
        assert colors["default_scale"]["g"] == 255
        # -95 at new min boundary → red
        assert colors["at_new_min"]["r"] == 255
        assert colors["at_new_min"]["g"] == 0
        # -95 at new max boundary → green
        assert colors["at_new_max"]["r"] == 0
        assert colors["at_new_max"]["g"] == 255

    def test_sentinel_gray_with_custom_range(self, heatmap_page: Page) -> None:
        """Sentinel value -999 should always be gray regardless of scale."""
        color = heatmap_page.evaluate(
            "() => HeatmapGenerator.receivedPowerToRgba(-999, -100, -50)"
        )
        assert color == {"r": 128, "g": 128, "b": 128, "a": 128}

    def test_null_gray_with_custom_range(self, heatmap_page: Page) -> None:
        """null should be gray regardless of scale."""
        color = heatmap_page.evaluate(
            "() => HeatmapGenerator.receivedPowerToRgba(null, -100, -50)"
        )
        assert color == {"r": 128, "g": 128, "b": 128, "a": 128}

    def test_nan_gray_with_custom_range(self, heatmap_page: Page) -> None:
        """NaN should be gray regardless of scale."""
        color = heatmap_page.evaluate(
            "() => HeatmapGenerator.receivedPowerToRgba(NaN, -100, -50)"
        )
        assert color == {"r": 128, "g": 128, "b": 128, "a": 128}

    def test_undefined_min_max_uses_defaults(self, heatmap_page: Page) -> None:
        """When min/max not provided, should fall back to DEFAULT_RX_MIN/MAX."""
        result = heatmap_page.evaluate("""() => {
            const withDefaults = HeatmapGenerator.receivedPowerToRgba(-130);
            const withExplicit = HeatmapGenerator.receivedPowerToRgba(-130, -130, -60);
            return { withDefaults, withExplicit };
        }""")
        assert result["withDefaults"] == result["withExplicit"]

    def test_quarter_and_three_quarter_colors(self, heatmap_page: Page) -> None:
        """Verify intermediate gradient values at t=0.25 and t=0.75."""
        colors = heatmap_page.evaluate("""() => {
            // range: -100 to -60 (span 40)
            // t=0.25 → -90, t=0.75 → -70
            return {
                quarter:       HeatmapGenerator.receivedPowerToRgba(-90, -100, -60),
                three_quarter: HeatmapGenerator.receivedPowerToRgba(-70, -100, -60),
            };
        }""")
        # t=0.25: Red-to-Yellow region → r=255, g=round(0.25*2*255)=128
        assert colors["quarter"]["r"] == 255
        assert colors["quarter"]["g"] == 128
        assert colors["quarter"]["b"] == 0
        # t=0.75: Yellow-to-Green region → r=round((1-(0.75-0.5)*2)*255)=128, g=255
        assert colors["three_quarter"]["r"] == 128
        assert colors["three_quarter"]["g"] == 255
        assert colors["three_quarter"]["b"] == 0


# ---------------------------------------------------------------------------
# Part 2: CINR independence from Rx scale
# ---------------------------------------------------------------------------

@pytest.mark.e2e
class TestCinrIndependence:
    """Verify CINR color mapping is not affected by Rx power scale params."""

    def test_cinr_at_boundaries(self, heatmap_page: Page) -> None:
        """cinrToRgba uses its own [-5, 30] range, not Rx scale."""
        colors = heatmap_page.evaluate("""() => ({
            at_min:    HeatmapGenerator.cinrToRgba(-5),
            at_max:    HeatmapGenerator.cinrToRgba(30),
            sentinel:  HeatmapGenerator.cinrToRgba(-999),
        })""")
        # At min (-5 dB): deep blue (r=0, g=0, b=128)
        assert colors["at_min"]["r"] == 0
        assert colors["at_min"]["g"] == 0
        assert colors["at_min"]["b"] == 128
        # At max (30 dB): red (r=255, g=0, b=0)
        assert colors["at_max"]["r"] == 255
        assert colors["at_max"]["g"] == 0
        assert colors["at_max"]["b"] == 0
        # Sentinel: gray
        assert colors["sentinel"] == {"r": 128, "g": 128, "b": 128, "a": 128}

    def test_cinr_custom_floor(self, heatmap_page: Page) -> None:
        """cinrToRgba respects custom minCinr floor parameter."""
        colors = heatmap_page.evaluate("""() => ({
            default_floor: HeatmapGenerator.cinrToRgba(0, -5),
            raised_floor:  HeatmapGenerator.cinrToRgba(0, 0),
        })""")
        # With raised floor (0): 0 dB is at min → deep blue
        assert colors["raised_floor"]["r"] == 0
        assert colors["raised_floor"]["b"] == 128
        # With default floor (-5): 0 dB is above min → should be different
        assert colors["default_floor"] != colors["raised_floor"]

    def test_cinr_and_rx_functions_independent(self, heatmap_page: Page) -> None:
        """Calling receivedPowerToRgba with custom range does not affect cinrToRgba."""
        result = heatmap_page.evaluate("""() => {
            // Call Rx mapping with custom range first
            HeatmapGenerator.receivedPowerToRgba(-80, -80, -40);
            // Then call CINR — should still use its own range
            return HeatmapGenerator.cinrToRgba(-5);
        }""")
        assert result["r"] == 0
        assert result["g"] == 0
        assert result["b"] == 128


# ---------------------------------------------------------------------------
# Part 3: Coverage viewer scale control UI
# ---------------------------------------------------------------------------

@pytest.mark.e2e
class TestScaleControlsPresence:
    """Verify scale controls are visible with correct defaults in coverage viewer."""

    def test_scale_controls_visible(self, coverage_viewer: Page) -> None:
        """Scale controls container should be visible in coverage viewer."""
        expect(coverage_viewer.locator("#scale-controls")).to_be_visible()

    def test_scale_inputs_visible(self, coverage_viewer: Page) -> None:
        """Min and max input fields should be visible."""
        expect(coverage_viewer.locator("#scale-min")).to_be_visible()
        expect(coverage_viewer.locator("#scale-max")).to_be_visible()

    def test_scale_buttons_visible(self, coverage_viewer: Page) -> None:
        """Apply and Reset buttons should be visible."""
        expect(coverage_viewer.locator("#scale-apply")).to_be_visible()
        expect(coverage_viewer.locator("#scale-reset")).to_be_visible()

    def test_default_input_values(self, coverage_viewer: Page) -> None:
        """Default input values should match DEFAULT_RX_MIN/MAX."""
        reset_scale(coverage_viewer)
        min_val = coverage_viewer.input_value("#scale-min")
        max_val = coverage_viewer.input_value("#scale-max")
        assert float(min_val) == -130, f"Default min should be -130, got {min_val}"
        assert float(max_val) == -60, f"Default max should be -60, got {max_val}"

    def test_default_legend_text(self, coverage_viewer: Page) -> None:
        """Legend range should show default scale values."""
        reset_scale(coverage_viewer)
        legend = coverage_viewer.locator("#legend-range")
        expect(legend).to_contain_text("-130 dBm (red) to -60 dBm (green)")


@pytest.mark.e2e
class TestScaleApplyAndReset:
    """Test apply, reset, and enter-key interactions for scale controls."""

    def test_apply_updates_legend(self, coverage_viewer: Page) -> None:
        """Clicking Apply with new values should update the legend text."""
        reset_scale(coverage_viewer)
        coverage_viewer.fill("#scale-min", "-100")
        coverage_viewer.fill("#scale-max", "-40")
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(500)

        legend = coverage_viewer.locator("#legend-range")
        expect(legend).to_contain_text("-100 dBm (red) to -40 dBm (green)")

    def test_apply_updates_input_values(self, coverage_viewer: Page) -> None:
        """After applying, input fields should reflect the new values."""
        reset_scale(coverage_viewer)
        coverage_viewer.fill("#scale-min", "-110")
        coverage_viewer.fill("#scale-max", "-45")
        coverage_viewer.wait_for_timeout(200)
        coverage_viewer.locator("#scale-apply").click(timeout=10000)
        coverage_viewer.wait_for_timeout(500)

        assert float(coverage_viewer.input_value("#scale-min")) == -110
        assert float(coverage_viewer.input_value("#scale-max")) == -45

    def test_reset_restores_defaults(self, coverage_viewer: Page) -> None:
        """Reset button should restore default min/max and legend text."""
        # Apply custom values first
        coverage_viewer.fill("#scale-min", "-100")
        coverage_viewer.fill("#scale-max", "-40")
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(300)

        # Now reset
        coverage_viewer.click("#scale-reset")
        coverage_viewer.wait_for_timeout(500)

        assert float(coverage_viewer.input_value("#scale-min")) == -130
        assert float(coverage_viewer.input_value("#scale-max")) == -60
        legend = coverage_viewer.locator("#legend-range")
        expect(legend).to_contain_text("-130 dBm (red) to -60 dBm (green)")

    def test_enter_key_in_min_input(self, coverage_viewer: Page) -> None:
        """Pressing Enter in the min input should apply the scale."""
        reset_scale(coverage_viewer)
        coverage_viewer.fill("#scale-min", "-105")
        coverage_viewer.press("#scale-min", "Enter")
        coverage_viewer.wait_for_timeout(500)

        legend = coverage_viewer.locator("#legend-range")
        expect(legend).to_contain_text("-105 dBm (red) to -60 dBm (green)")

    def test_enter_key_in_max_input(self, coverage_viewer: Page) -> None:
        """Pressing Enter in the max input should apply the scale."""
        reset_scale(coverage_viewer)
        coverage_viewer.fill("#scale-max", "-45")
        coverage_viewer.press("#scale-max", "Enter")
        coverage_viewer.wait_for_timeout(500)

        legend = coverage_viewer.locator("#legend-range")
        expect(legend).to_contain_text("-130 dBm (red) to -45 dBm (green)")

    def test_multiple_applies_in_sequence(self, coverage_viewer: Page) -> None:
        """Applying different values sequentially should each update correctly."""
        reset_scale(coverage_viewer)
        legend = coverage_viewer.locator("#legend-range")

        # First apply
        coverage_viewer.fill("#scale-min", "-120")
        coverage_viewer.fill("#scale-max", "-50")
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(300)
        expect(legend).to_contain_text("-120 dBm (red) to -50 dBm (green)")

        # Second apply — narrower range
        coverage_viewer.fill("#scale-min", "-90")
        coverage_viewer.fill("#scale-max", "-70")
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(300)
        expect(legend).to_contain_text("-90 dBm (red) to -70 dBm (green)")

        # Third apply — wider range
        coverage_viewer.fill("#scale-min", "-200")
        coverage_viewer.fill("#scale-max", "10")
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(300)
        expect(legend).to_contain_text("-200 dBm (red) to 10 dBm (green)")


# ---------------------------------------------------------------------------
# Part 4: Scale input validation
# ---------------------------------------------------------------------------

@pytest.mark.e2e
class TestScaleValidation:
    """Test that invalid scale inputs are properly rejected."""

    def test_nan_min_rejected(self, coverage_viewer: Page) -> None:
        """Empty min value (NaN after parseFloat) should be rejected."""
        reset_scale(coverage_viewer)
        original = coverage_viewer.locator("#legend-range").text_content()

        # Clear the input via JS to produce NaN on parseFloat("")
        coverage_viewer.evaluate(
            "document.getElementById('scale-min').value = ''"
        )
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(500)

        current = coverage_viewer.locator("#legend-range").text_content()
        assert current == original, "NaN min should not change the legend"

    def test_nan_max_rejected(self, coverage_viewer: Page) -> None:
        """Empty max value (NaN after parseFloat) should be rejected."""
        reset_scale(coverage_viewer)
        original = coverage_viewer.locator("#legend-range").text_content()

        # Clear the input via JS to produce NaN on parseFloat("")
        coverage_viewer.evaluate(
            "document.getElementById('scale-max').value = ''"
        )
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(500)

        current = coverage_viewer.locator("#legend-range").text_content()
        assert current == original, "NaN max should not change the legend"

    def test_min_greater_than_max_rejected(self, coverage_viewer: Page) -> None:
        """Min > Max should be rejected."""
        reset_scale(coverage_viewer)
        original = coverage_viewer.locator("#legend-range").text_content()

        coverage_viewer.fill("#scale-min", "-50")
        coverage_viewer.fill("#scale-max", "-100")
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(500)

        current = coverage_viewer.locator("#legend-range").text_content()
        assert current == original, "min > max should be rejected"

    def test_min_equal_max_rejected(self, coverage_viewer: Page) -> None:
        """Min == Max should be rejected (no gap)."""
        reset_scale(coverage_viewer)
        original = coverage_viewer.locator("#legend-range").text_content()

        coverage_viewer.fill("#scale-min", "-80")
        coverage_viewer.fill("#scale-max", "-80")
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(500)

        current = coverage_viewer.locator("#legend-range").text_content()
        assert current == original, "min == max should be rejected"

    def test_gap_less_than_1_rejected(self, coverage_viewer: Page) -> None:
        """Gap < 1 dBm between min and max should be rejected."""
        reset_scale(coverage_viewer)
        original = coverage_viewer.locator("#legend-range").text_content()

        coverage_viewer.fill("#scale-min", "-80")
        coverage_viewer.fill("#scale-max", "-79.5")
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(500)

        current = coverage_viewer.locator("#legend-range").text_content()
        assert current == original, "Gap < 1 dBm should be rejected"

    def test_extreme_min_clamped_to_negative_250(self, coverage_viewer: Page) -> None:
        """Min below -250 should be clamped to -250."""
        coverage_viewer.fill("#scale-min", "-300")
        coverage_viewer.fill("#scale-max", "-40")
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(500)

        min_val = coverage_viewer.input_value("#scale-min")
        assert float(min_val) == -250, f"Min should clamp to -250, got {min_val}"
        expect(coverage_viewer.locator("#legend-range")).to_contain_text("-250 dBm (red)")

    def test_extreme_max_clamped_to_50(self, coverage_viewer: Page) -> None:
        """Max above 50 should be clamped to 50."""
        coverage_viewer.fill("#scale-min", "-130")
        coverage_viewer.fill("#scale-max", "100")
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(500)

        max_val = coverage_viewer.input_value("#scale-max")
        assert float(max_val) == 50, f"Max should clamp to 50, got {max_val}"
        expect(coverage_viewer.locator("#legend-range")).to_contain_text("50 dBm (green)")

    def test_both_extremes_clamped(self, coverage_viewer: Page) -> None:
        """Both min and max beyond bounds should clamp to [-250, 50]."""
        coverage_viewer.fill("#scale-min", "-999")
        coverage_viewer.fill("#scale-max", "999")
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(500)

        min_val = float(coverage_viewer.input_value("#scale-min"))
        max_val = float(coverage_viewer.input_value("#scale-max"))
        assert min_val == -250
        assert max_val == 50

    def test_valid_after_invalid_still_works(self, coverage_viewer: Page) -> None:
        """A valid apply should succeed even after a previous invalid attempt."""
        reset_scale(coverage_viewer)

        # Invalid attempt (clear input → parseFloat("") = NaN)
        coverage_viewer.evaluate(
            "document.getElementById('scale-min').value = ''"
        )
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(300)

        # Valid attempt
        coverage_viewer.fill("#scale-min", "-100")
        coverage_viewer.fill("#scale-max", "-50")
        coverage_viewer.click("#scale-apply")
        coverage_viewer.wait_for_timeout(500)

        legend = coverage_viewer.locator("#legend-range")
        expect(legend).to_contain_text("-100 dBm (red) to -50 dBm (green)")


# ---------------------------------------------------------------------------
# Part 5: Cross-mode checks (scale controls absent where not expected)
# ---------------------------------------------------------------------------

@pytest.mark.e2e
class TestScaleControlsAbsentInOtherTemplates:
    """Verify scale controls HTML is only in coverage_viewer.html."""

    def test_no_scale_controls_in_footprint_template(self) -> None:
        """footprint_viewer.html should not contain scale control elements."""
        template = PROJECT_ROOT / "templates" / "footprint_viewer.html"
        if not template.exists():
            pytest.skip("footprint_viewer.html not found")
        content = template.read_text(encoding="utf-8")
        assert "scale-controls" not in content
        assert "scale-min" not in content
        assert "scale-max" not in content

    def test_no_scale_controls_in_point_analysis_template(self) -> None:
        """point_analysis.html should not contain scale control elements."""
        template = PROJECT_ROOT / "templates" / "point_analysis.html"
        if not template.exists():
            pytest.skip("point_analysis.html not found")
        content = template.read_text(encoding="utf-8")
        assert "scale-controls" not in content
        assert "scale-min" not in content
        assert "scale-max" not in content

    def test_scale_controls_present_in_coverage_template(self) -> None:
        """coverage_viewer.html should contain all scale control elements."""
        template = PROJECT_ROOT / "templates" / "coverage_viewer.html"
        content = template.read_text(encoding="utf-8")
        assert "scale-controls" in content
        assert "scale-min" in content
        assert "scale-max" in content
        assert "scale-apply" in content
        assert "scale-reset" in content
