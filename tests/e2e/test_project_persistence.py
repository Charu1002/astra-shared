#!/usr/bin/env python3
"""
E2E tests for project save/load persistence.

Tests that projects are actually saved to disk and can be loaded back
with all form values preserved.
"""

import json
import uuid
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from .helpers import select_country_preset, select_state_preset


def wait_for_save_complete(page: Page, timeout: int = 30000):
    """Wait for async save operation to complete.

    The save operation now uses a background thread. Wait for the success
    message to appear indicating save completion.

    Note: Timeout is 30s by default to accommodate large replay files.
    """
    # Wait for "Saved" message to appear (class becomes "success")
    page.wait_for_selector("#projectMessage.success", timeout=timeout)


@pytest.mark.e2e
class TestProjectPersistence:
    """Test actual project save/load functionality."""

    def test_save_project_creates_file(self, page: Page, base_url: str, project_root: Path, project_cleanup):
        """Save a project and verify JSON file is created on disk."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Fill in some distinctive values
        page.fill("input[name='num_planes']", "7")
        page.fill("input[name='sats_per_plane']", "11")
        page.fill("input[name='altitude_km']", "1200")

        # Open save dialog
        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=3000)

        # Enter project name and save
        page.fill("#projectNameInput", "test_persistence_basic")
        page.click("#saveConfirmBtn")

        # Wait for save to complete (async operation)
        wait_for_save_complete(page)

        # Verify folder and config file exist on disk
        project_folder = project_root / "projects" / "test_persistence_basic"
        project_file = project_folder / "config.json"
        assert project_folder.is_dir(), f"Project folder not created: {project_folder}"
        assert project_file.exists(), f"Config file not created: {project_file}"

        # Verify content (nested structure)
        with open(project_file) as f:
            data = json.load(f)

        # Data is stored in nested structure: constellation.synthetic.num_planes
        assert data["constellation"]["synthetic"]["num_planes"] == 7
        assert data["constellation"]["synthetic"]["sats_per_plane"] == 11
        assert data["constellation"]["synthetic"]["altitude_km"] == 1200

    def test_load_project_restores_values(self, page: Page, base_url: str, project_root: Path, project_cleanup):
        """Save a project, reload page, load project, verify values restored."""
        # First save a project
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        page.fill("input[name='num_planes']", "5")
        page.fill("input[name='sats_per_plane']", "8")
        page.fill("input[name='altitude_km']", "800")
        page.fill("input[name='inclination_deg']", "53")

        # Save
        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=3000)
        page.fill("#projectNameInput", "test_load_restore")
        page.click("#saveConfirmBtn")
        wait_for_save_complete(page)

        # Reload page (clear form)
        page.reload()
        page.wait_for_load_state("networkidle")

        # Load the project
        page.click("#loadProjectBtn")
        page.wait_for_selector("#projectDropdown.show", timeout=3000)

        # Select the project from dropdown (use text content selector)
        page.locator("#projectDropdown").get_by_text("test_load_restore").click()

        # Wait for load to complete (message shows "Loaded: <name>")
        page.wait_for_selector("#projectMessage.success", timeout=10000)

        # Navigate to constellation tab to verify values
        page.click("button[data-tab='constellation']")

        # Verify values are restored
        expect(page.locator("input[name='num_planes']")).to_have_value("5")
        expect(page.locator("input[name='sats_per_plane']")).to_have_value("8")
        expect(page.locator("input[name='altitude_km']")).to_have_value("800")
        expect(page.locator("input[name='inclination_deg']")).to_have_value("53")

    def test_load_project_restores_atmospheric_loss_setting(
        self, page: Page, base_url: str, project_root: Path, project_cleanup
    ):
        """veeresh reported: run a case with Atmospheric Loss enabled, then
        load a previously saved project with Atmospheric Loss disabled -- the
        UI kept showing it as enabled, mismatching the loaded config.

        Root cause: populateForm() (project-manager.js) never restored
        rf.atmospheric_mode (or rf.availability_percent) at all -- every other
        RF field had a restoration line, these two didn't, so the <select>
        just kept whatever value was left over from the page's current
        session instead of reflecting what was actually saved.
        """
        page.goto(base_url)

        # Save a project with Atmospheric Loss explicitly DISABLED (the default).
        page.click("button[data-tab='rf']")
        expect(page.locator("select[name='atmospheric_mode']")).to_have_value("disable")
        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=3000)
        page.fill("#projectNameInput", "test_atmospheric_disabled")
        page.click("#saveConfirmBtn")
        wait_for_save_complete(page)

        # Now simulate "ran a case with Atmospheric Loss enabled" in the same
        # session, without saving it anywhere.
        page.select_option("select[name='atmospheric_mode']", "enable")
        expect(page.locator("select[name='atmospheric_mode']")).to_have_value("enable")

        # Load the earlier project (Atmospheric Loss disabled) back, via the
        # Project Manager tab's table -- each row has an "Open" link.
        page.click("button[data-tab='project-manager']")
        row = page.locator("#pmProjectTable tr", has_text="test_atmospheric_disabled")
        expect(row).to_be_visible(timeout=10000)
        row.locator("a.pm-load-link").click()
        page.wait_for_selector("#projectMessage.success", timeout=10000)

        page.click("button[data-tab='rf']")
        expect(page.locator("select[name='atmospheric_mode']")).to_have_value("disable")

    def test_duplicate_project_shows_overwrite(self, page: Page, base_url: str, project_cleanup):
        """Try to save with same name, verify overwrite prompt appears."""
        page.goto(base_url)

        # Save first project
        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=3000)
        page.fill("#projectNameInput", "test_duplicate")
        page.click("#saveConfirmBtn")
        wait_for_save_complete(page)

        # Try to save again with same name
        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=3000)
        page.fill("#projectNameInput", "test_duplicate")
        page.click("#saveConfirmBtn")

        # Should show overwrite confirmation or error - wait for message to appear
        page.wait_for_selector("#projectMessage.show", timeout=5000)
        message = page.locator("#projectMessage")
        # Either shows "already exists" message or overwrite option
        expect(message).to_be_visible()

    def test_project_list_shows_saved_projects(self, page: Page, base_url: str, project_cleanup):
        """Save 2 projects, verify both appear in load dropdown."""
        page.goto(base_url)

        # Save first project
        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=3000)
        page.fill("#projectNameInput", "test_list_alpha")
        page.click("#saveConfirmBtn")
        wait_for_save_complete(page)

        # Navigate to constellation tab to modify value
        page.click("button[data-tab='constellation']")

        # Save second project
        page.fill("input[name='altitude_km']", "999")
        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=3000)
        page.fill("#projectNameInput", "test_list_beta")
        page.click("#saveConfirmBtn")
        wait_for_save_complete(page)

        # Open load dropdown
        page.click("#loadProjectBtn")
        page.wait_for_selector("#projectDropdown.show", timeout=3000)

        # Verify both projects appear (use data-name attribute for precise match)
        dropdown = page.locator("#projectDropdown")
        expect(dropdown.locator(".project-dropdown-item[data-name='test_list_alpha']")).to_be_visible()
        expect(dropdown.locator(".project-dropdown-item[data-name='test_list_beta']")).to_be_visible()

    def test_save_coverage_project(self, page: Page, base_url: str, project_root: Path, project_cleanup):
        """Save coverage mode project, load it, verify coverage fields preserved."""
        page.goto(base_url)

        # Switch to coverage mode
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")

        # Select Japan and configure
        page.select_option("select[name='country_preset']", "japan")
        page.wait_for_timeout(500)
        page.fill("input[name='grid_granularity_km']", "75")

        # Save project
        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=3000)
        page.fill("#projectNameInput", "test_coverage_mode")
        page.click("#saveConfirmBtn")
        wait_for_save_complete(page)

        # Verify folder and config file exist
        project_folder = project_root / "projects" / "test_coverage_mode"
        project_file = project_folder / "config.json"
        assert project_folder.is_dir()
        assert project_file.exists()

        with open(project_file) as f:
            data = json.load(f)

        # Data is stored in nested structure
        assert data["analysis"]["mode"] == "coverage"
        assert data["analysis"]["coverage"]["country_preset"] == "japan"
        assert data["analysis"]["coverage"]["granularity_km"] == 75

    @pytest.mark.parametrize("country,state", [("japan", None), ("india", "punjab")])
    def test_load_country_project_keeps_saved_granularity(
        self, page: Page, base_url: str, project_root: Path, project_cleanup, country, state
    ):
        """veeresh (2026-11-04): a Japan project saved with Grid Granularity 40
        opened showing 25. Loading fires a change event on the country (and
        state) dropdown; its async /country_preset fetch returned after the
        saved value was restored and replaced it with the preset default
        (step_km). Project-load events now skip that default."""
        project_name = f"test_granularity_{country}_{uuid.uuid4().hex[:8]}"
        page.goto(base_url)
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")
        if state:
            select_state_preset(page, country, state)
        else:
            with page.expect_response(lambda r: "/country_preset/" in r.url):
                select_country_preset(page, country)
        page.fill("input[name='grid_granularity_km']", "40")

        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=3000)
        page.fill("#projectNameInput", project_name)
        page.click("#saveConfirmBtn")
        wait_for_save_complete(page)

        project_file = project_root / "projects" / project_name / "config.json"
        if not project_file.exists():
            project_file = project_root / "projects" / "dev-local-user" / project_name / "config.json"
        with open(project_file) as f:
            cov = json.load(f)["analysis"]["coverage"]
        assert cov["granularity_km"] == 40
        assert cov["coverage_preset_values"]["country"]["gridGranularityKm"] == "40"

        page.reload()
        page.wait_for_load_state("networkidle")
        page.click("button[data-tab='project-manager']")
        row = page.locator("#pmProjectTable tr", has_text=project_name)
        expect(row).to_be_visible(timeout=10000)
        # The load's own preset fetch is what used to overwrite the field.
        with page.expect_response(lambda r: f"/country_preset/{country}" in r.url):
            row.locator("a.pm-load-link").click()
        page.wait_for_selector("#projectMessage.success", timeout=10000)
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(500)  # let the fetch's .then() handlers run

        page.click("button[data-tab='analysis']")
        expect(page.locator("input[name='grid_granularity_km']")).to_have_value("40")

        # A country the user picks still gets that country's default (usa: 50).
        with page.expect_response(lambda r: "/country_preset/usa" in r.url):
            select_country_preset(page, "usa")
        expect(page.locator("input[name='grid_granularity_km']")).to_have_value("50")

    def test_coverage_project_save_does_not_persist_render_mode(
        self, page: Page, base_url: str, project_root: Path, project_cleanup
    ):
        """A-38: render mode is viewer-only state and must not enter saved project JSON."""
        project_name = f"test_coverage_view_state_clean_{uuid.uuid4().hex[:8]}"
        page.goto(base_url)

        # Simulate the Coverage Viewer's client-only render-mode control being present
        # and set to Grid while saving a coverage project from the main form.  Project
        # persistence must ignore it completely.
        page.evaluate("""() => {
            const input = document.createElement('input');
            input.type = 'radio';
            input.name = 'render_mode';
            input.value = 'grid_actual';
            input.checked = true;
            document.body.appendChild(input);
        }""")

        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Coverage Prediction')")
        page.evaluate("""() => {
            const country = document.querySelector('select[name="country_preset"]');
            country.value = 'japan';
            country.dispatchEvent(new Event('change', {bubbles: true}));
        }""")
        page.fill("input[name='grid_granularity_km']", "75")
        page.fill("input[name='coverage_duration_h']", "0.1")
        page.fill("input[name='coverage_step_s']", "120")

        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=3000)
        page.fill("#projectNameInput", project_name)
        page.click("#saveConfirmBtn")
        wait_for_save_complete(page)

        project_file = project_root / "projects" / project_name / "config.json"
        if not project_file.exists():
            project_file = project_root / "projects" / "dev-local-user" / project_name / "config.json"
        with open(project_file) as f:
            data = json.load(f)

        serialized = json.dumps(data).lower()
        assert "render_mode" not in data
        assert "renderMode" not in data
        assert "render_mode" not in serialized
        assert "rendermode" not in serialized
        assert "grid_actual" not in serialized

    def test_save_live_mode_project(self, page: Page, base_url: str, project_root: Path, project_cleanup):
        """Save live mode project, verify live constellation settings preserved."""
        page.goto(base_url)

        # Navigate to constellation tab first
        page.click("button[data-tab='constellation']")

        # Switch to live mode
        page.click("label.mode-option:has-text('TLE-Based Satellites')")
        expect(page.locator("input[name='const_mode'][value='live']")).to_be_checked()

        # Configure live constellation
        page.select_option("select[name='live_constellation']", "53")  # OneWeb
        page.select_option("select[name='tle_source']", "celestrak")
        page.fill("input[name='max_sats']", "25")

        # Save project
        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=3000)
        page.fill("#projectNameInput", "test_live_mode")
        page.click("#saveConfirmBtn")
        wait_for_save_complete(page)

        # Verify folder and config file exist
        project_folder = project_root / "projects" / "test_live_mode"
        project_file = project_folder / "config.json"
        assert project_folder.is_dir()
        assert project_file.exists()

        with open(project_file) as f:
            data = json.load(f)

        # Data is stored in nested structure
        assert data["constellation"]["mode"] == "live"
        assert data["constellation"]["live"]["constellation"] == 53
        assert data["constellation"]["live"]["tle_source"] == "celestrak"
        assert data["constellation"]["live"]["max_sats"] == 25
