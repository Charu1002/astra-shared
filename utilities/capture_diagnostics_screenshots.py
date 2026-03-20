#!/usr/bin/env python3
"""
Capture screenshots of the two diagnostic tools for the user manual:
1. Ctrl+Shift+D label diagnostics panel
2. ?debug=animation performance overlay

Requires a running localhost server (port 8001) with precomputed timesteps.

Usage:
    python utilities/capture_diagnostics_screenshots.py

Output:
    images/screenshots/label_diagnostics_panel.png
    images/screenshots/animation_debug_overlay.png
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))


def capture_diagnostics():
    """Capture both diagnostic tool screenshots."""
    from playwright.sync_api import sync_playwright

    output_dir = Path(__file__).parent.parent / "images" / "screenshots"
    output_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 1600, "height": 900},
            device_scale_factor=1.5,
        )

        # ── Screenshot 1: Animation Debug Overlay ──────────────────────
        print("Capturing animation debug overlay...")
        page = context.new_page()
        page.goto(
            "http://127.0.0.1:8001/globe?ready=1&debug=animation",
            wait_until="networkidle",
        )

        # Wait for Cesium globe + heatmap to render
        time.sleep(6)

        # Let the overlay collect some data by triggering a few ticks
        # The overlay updates every 500ms, wait for a few cycles
        time.sleep(3)

        # Screenshot the full page showing the overlay
        out1 = output_dir / "animation_debug_overlay.png"
        page.screenshot(path=str(out1), full_page=False)
        print(f"  Saved: {out1}")
        page.close()

        # ── Screenshot 2: Label Diagnostics Panel (Ctrl+Shift+D) ──────
        print("Capturing label diagnostics panel...")
        page2 = context.new_page()
        page2.goto(
            "http://127.0.0.1:8001/globe?ready=1",
            wait_until="networkidle",
        )

        # Wait for Cesium to render
        time.sleep(5)

        # Toggle the diagnostics panel with Ctrl+Shift+D
        page2.keyboard.press("Control+Shift+KeyD")
        time.sleep(1.5)  # Let panel render

        # Screenshot the full page showing the diagnostics panel
        out2 = output_dir / "label_diagnostics_panel.png"
        page2.screenshot(path=str(out2), full_page=False)
        print(f"  Saved: {out2}")
        page2.close()

        browser.close()

    print("\nDone! Add to LaTeX with:")
    print(
        r"  \includegraphics[width=\textwidth]"
        "{screenshots/animation_debug_overlay.png}"
    )
    print(
        r"  \includegraphics[width=\textwidth]"
        "{screenshots/label_diagnostics_panel.png}"
    )


if __name__ == "__main__":
    print("=" * 60)
    print("Diagnostic Tools Screenshot Capture")
    print("=" * 60)
    print()
    capture_diagnostics()
