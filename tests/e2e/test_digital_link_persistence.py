"""Behavior tests for Digital Link project loading and reset state."""

import pytest
from playwright.sync_api import Page


def _digital_link_state(page: Page) -> dict:
    return page.evaluate(
        """() => ({
            enabled: document.querySelector('[name="compute_mcs"]').value,
            data_rate: document.querySelector('[name="data_rate_bps"]').value,
            modulation: document.querySelector('[name="modulation"]').value,
            code_rate: document.querySelector('[name="code_rate"]').value,
            visible: [...document.querySelectorAll('.digital-link-dependent')]
                .every(field => field.style.display !== 'none'),
            disabled: [...document.querySelectorAll('.digital-link-dependent input, .digital-link-dependent select')]
                .every(field => field.disabled),
        })"""
    )


@pytest.mark.e2e
def test_digital_link_load_reset_and_toggle_behavior(page: Page, base_url: str):
    page.goto(base_url)
    page.wait_for_load_state("networkidle")

    # Load project A through the real project restoration function.
    page.evaluate(
        """() => populateForm({rf: {
            data_rate_bps: 5000000,
            modulation: '8PSK',
            code_rate: 0.75
        }})"""
    )
    state_a = _digital_link_state(page)
    assert state_a["enabled"] == "true"
    assert state_a["data_rate"] == "5000000"
    assert state_a["modulation"] == "8PSK"
    assert state_a["code_rate"] == "0.75"
    assert state_a["visible"] is True
    assert state_a["disabled"] is False

    # Load project B without Digital Link keys. It must not inherit project A.
    page.evaluate("""() => populateForm({rf: {}})""")
    state_b = _digital_link_state(page)
    assert state_b["enabled"] == "false"
    assert state_b["data_rate"] == "1000000"
    assert state_b["modulation"] == "QPSK"
    assert state_b["code_rate"] == "1"
    assert state_b["visible"] is False
    assert state_b["disabled"] is True

    # User values survive a disable → enable toggle.
    page.select_option('[name="compute_mcs"]', "true")
    page.fill('[name="data_rate_bps"]', "5000000")
    page.select_option('[name="modulation"]', "8PSK")
    page.select_option('[name="code_rate"]', "0.75")
    page.select_option('[name="compute_mcs"]', "false")
    page.select_option('[name="compute_mcs"]', "true")
    toggled = _digital_link_state(page)
    assert toggled["data_rate"] == "5000000"
    assert toggled["modulation"] == "8PSK"
    assert toggled["code_rate"] == "0.75"

    # New Project invokes resetFormToDefaults and hides the dependent fields.
    page.once("dialog", lambda dialog: dialog.accept())
    page.click("#newProjectBtn")
    page.wait_for_timeout(250)
    reset = _digital_link_state(page)
    assert reset["enabled"] == "false"
    assert reset["visible"] is False
    assert reset["disabled"] is True
