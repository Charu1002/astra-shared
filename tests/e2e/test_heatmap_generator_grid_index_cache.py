#!/usr/bin/env python3
"""Regression test for HeatmapGenerator's grid-index cache bug (2026-07-14):
'only the first polygon renders, the others disappear' after a coverage run.

Root cause: HeatmapGenerator.generate() cached its lat/lon -> index lookup
keyed only by latSteps/lonSteps (dimensions), not by which geographic region
the grid belonged to. Polygon-Based Coverage Prediction's
renderAllPolygonHeatmaps() calls generate() once per polygon region in a
single pass; two different regions commonly share the same grid dimensions
(same granularity), so the second region's call incorrectly reused the first
region's coordinate map, every coordinate lookup missed, and the second
region's entire grid rendered as fully-transparent "no coverage".

Fast, focused check: load heatmap-generator.js directly (no full simulation
run needed) and call generate() twice with same-shaped but different-location
grids, exactly as renderAllPolygonHeatmaps() does.
"""

import pytest

pytestmark = pytest.mark.e2e


def test_generate_does_not_reuse_grid_index_across_different_regions(page, base_url):
    # Navigate to a real page first (establishes same-origin context / auth
    # cookies) — about:blank can't load a same-origin script tag reliably.
    page.goto(base_url)
    page.add_script_tag(url="/static/js/heatmap-generator.js")

    result = page.evaluate("""() => {
        // Two 2x2 grids, same dimensions (the condition that triggered the bug),
        // at completely different lat/lon locations (as two drawn polygons would be).
        const gridA = [
            { lat: 10.0, lon: 20.0, rx: -70 },
            { lat: 10.0, lon: 20.1, rx: -70 },
            { lat: 10.1, lon: 20.0, rx: -70 },
            { lat: 10.1, lon: 20.1, rx: -70 },
        ];
        const boundsA = { west: 20.0, south: 10.0, east: 20.1, north: 10.1, latSteps: 2, lonSteps: 2 };

        const gridB = [
            { lat: 50.0, lon: 80.0, rx: -70 },
            { lat: 50.0, lon: 80.1, rx: -70 },
            { lat: 50.1, lon: 80.0, rx: -70 },
            { lat: 50.1, lon: 80.1, rx: -70 },
        ];
        const boundsB = { west: 80.0, south: 50.0, east: 80.1, north: 50.1, latSteps: 2, lonSteps: 2 };

        HeatmapGenerator.generate(gridA, boundsA, 2);
        const canvasB = HeatmapGenerator.generate(gridB, boundsB, 2);

        // The "no coverage" sentinel color is SEMI-TRANSPARENT gray (128,128,128,128),
        // not fully transparent — a plain alpha>0 check would false-pass even when
        // every point missed its coordinate lookup. Check for actual colored (non-gray)
        // pixels instead: every point in gridB has a valid rx=-70, so if the coordinate
        // lookup worked, most pixels should NOT be the gray sentinel.
        const ctx = canvasB.getContext('2d');
        const pixels = ctx.getImageData(0, 0, canvasB.width, canvasB.height).data;
        let coloredPixelCount = 0;
        for (let i = 0; i < pixels.length; i += 4) {
            const isGraySentinel = pixels[i] === 128 && pixels[i + 1] === 128 && pixels[i + 2] === 128;
            if (!isGraySentinel) coloredPixelCount++;
        }
        return { totalPixels: pixels.length / 4, coloredPixelCount };
    }""")

    assert result["coloredPixelCount"] > 0, (
        f"Second region's heatmap canvas is entirely the 'no coverage' gray sentinel ({result}) — "
        "the grid-index cache reused the first region's coordinate map, so "
        "every lookup for the second region's points missed."
    )
