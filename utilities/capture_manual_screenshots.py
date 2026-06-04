#!/usr/bin/env python3
"""
Automated screenshot capture for NetSim Astra user manual.

This script launches the NetSim Astra application, configures a Fixed Satellite
coverage simulation, and captures a screenshot of the heatmap result.

Usage:
    python utilities/capture_manual_screenshots.py

Prerequisites:
    pip install playwright
    playwright install chromium

Output:
    images/screenshots/coverage_heatmap_example.png
"""

import subprocess
import sys
import time
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))


def wait_for_server(url: str, timeout: int = 30) -> bool:
    """Wait for server to become available."""
    import urllib.error
    import urllib.request

    start = time.time()
    while time.time() - start < timeout:
        try:
            urllib.request.urlopen(url, timeout=2)
            return True
        except (urllib.error.URLError, ConnectionRefusedError):
            time.sleep(0.5)
    return False


def capture_coverage_heatmap():
    """Capture a coverage heatmap screenshot using Fixed Satellite mode."""
    from playwright.sync_api import sync_playwright

    # Ensure output directory exists
    output_dir = Path(__file__).parent.parent / "images" / "screenshots"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "coverage_heatmap_example.png"

    # Start the Flask server
    server_process = None
    server_started_by_us = False

    # Check if server is already running
    if not wait_for_server("http://127.0.0.1:8001/", timeout=2):
        print("Starting NetSim Astra server...")
        server_process = subprocess.Popen(
            [sys.executable, "satellite_planner.py"],
            cwd=Path(__file__).parent.parent,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        server_started_by_us = True

        if not wait_for_server("http://127.0.0.1:8001/", timeout=30):
            print("ERROR: Server failed to start")
            if server_process:
                server_process.terminate()
            return False
        print("Server started successfully")
    else:
        print("Server already running")

    try:
        with sync_playwright() as p:
            print("Launching browser...")
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1600, "height": 900},
                device_scale_factor=1.5,  # Higher quality screenshot
            )
            page = context.new_page()

            # Navigate to main page
            print("Loading form page...")
            page.goto("http://127.0.0.1:8001/")
            page.wait_for_load_state("networkidle")

            # Navigate to Constellation tab first
            print("Switching to Constellation tab...")
            page.click('button[data-tab="constellation"]')
            time.sleep(0.5)

            # Select Fixed Satellite mode (click the label, not the hidden input)
            print("Configuring Fixed Satellite mode...")
            page.click('label.mode-option:has-text("Single Fixed Satellite")')
            time.sleep(0.5)

            # Wait for fixed satellite fields to become visible
            page.wait_for_selector("#fixed-fields.active", timeout=5000)
            time.sleep(0.3)

            # Set satellite position (over Japan for good visual)
            page.fill('input[name="fixed_sat_lat"]', "36")
            page.fill('input[name="fixed_sat_lon"]', "138")
            page.fill('input[name="fixed_sat_alt_km"]', "550")

            # Navigate to Analysis tab
            print("Switching to Analysis tab...")
            page.click('button[data-tab="analysis"]')
            time.sleep(0.5)

            # Select Coverage Prediction (click the label)
            page.click('label.mode-option:has-text("Coverage Prediction")')
            time.sleep(0.5)

            # Wait for coverage fields to appear
            page.wait_for_selector("#coverage-fields.active", timeout=5000)
            time.sleep(0.3)

            # Set a coarser grid for faster computation (field is grid_granularity_km)
            page.fill('input[name="grid_granularity_km"]', "50")

            # Submit form (button has id="runSimBtn")
            print("Running simulation (this may take 30-60 seconds)...")
            page.click("#runSimBtn")

            # Wait for globe page to load with coverage
            page.wait_for_url("**/globe**", timeout=120000)
            page.wait_for_load_state("networkidle")

            # Wait for Cesium to render and heatmap to appear
            print("Waiting for coverage heatmap to render...")
            time.sleep(5)  # Allow time for heatmap primitives to render

            # Hide any UI overlays for cleaner screenshot
            page.evaluate("""
                // Hide recording panel if present
                const panel = document.querySelector('.recording-panel');
                if (panel) panel.style.display = 'none';

                // Ensure the info panel is hidden
                const infoPanel = document.getElementById('info-panel');
                if (infoPanel) infoPanel.style.display = 'none';
            """)

            # Take screenshot
            print(f"Capturing screenshot to {output_path}...")
            page.screenshot(path=str(output_path), full_page=False)

            browser.close()

        print(f"SUCCESS: Screenshot saved to {output_path}")
        return True

    except Exception as e:
        print(f"ERROR: {e}")
        return False

    finally:
        if server_process and server_started_by_us:
            print("Stopping server...")
            server_process.terminate()
            server_process.wait(timeout=5)


def main():
    """Main entry point."""
    print("=" * 60)
    print("NetSim Astra User Manual Screenshot Capture")
    print("=" * 60)
    print()

    success = capture_coverage_heatmap()

    print()
    if success:
        print("Screenshot capture completed successfully!")
        print("Add to LaTeX with:")
        print("  \\includegraphics[width=\\textwidth]{screenshots/coverage_heatmap_example.png}")
    else:
        print("Screenshot capture failed.")
        sys.exit(1)


if __name__ == "__main__":
    main()
