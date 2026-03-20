#!/usr/bin/env python3
"""
E2E tests for project save/load functionality.
"""

import pytest
from playwright.sync_api import Page, expect


@pytest.mark.e2e
class TestProjectWidget:
    """Tests for project management widget."""

    def test_project_widget_exists(self, page: Page, base_url: str):
        """Verify project widget is visible."""
        page.goto(base_url)

        expect(page.locator("#saveProjectBtn")).to_be_visible()
        expect(page.locator("#loadProjectBtn")).to_be_visible()
        expect(page.locator("#projectDisplayName")).to_be_visible()

    def test_initially_shows_unsaved(self, page: Page, base_url: str):
        """Verify initial state shows 'Unsaved'."""
        page.goto(base_url)
        expect(page.locator("#projectDisplayName")).to_have_text("Unsaved")

    def test_save_dialog_opens(self, page: Page, base_url: str):
        """Test that clicking save opens the input dialog."""
        page.goto(base_url)

        # Click save button
        page.click("#saveProjectBtn")

        # Save input wrapper should be visible
        page.wait_for_selector("#saveInputWrapper.show", timeout=3000)
        expect(page.locator("#projectNameInput")).to_be_visible()
        expect(page.locator("#saveConfirmBtn")).to_be_visible()

    def test_load_dialog_opens(self, page: Page, base_url: str):
        """Test that clicking load opens the dropdown."""
        page.goto(base_url)

        # Click load button
        page.click("#loadProjectBtn")

        # Dropdown should be visible
        page.wait_for_selector("#projectDropdown.show", timeout=3000)
        expect(page.locator("#projectDropdown")).to_be_visible()

    def test_empty_name_shows_error(self, page: Page, base_url: str):
        """Test that empty project name shows error."""
        page.goto(base_url)

        # Open save dialog
        page.click("#saveProjectBtn")
        page.wait_for_selector("#saveInputWrapper.show", timeout=3000)

        # Clear input and click save
        page.fill("#projectNameInput", "")
        page.click("#saveConfirmBtn")

        # Should show error message
        page.wait_for_selector("#projectMessage.show.error", timeout=3000)
