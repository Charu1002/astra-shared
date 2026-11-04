"""Behavior tests for Digital Link project loading and reset state."""

import pytest
from playwright.sync_api import Page


def _digital_link_state(page: Page) -> dict:
    return page.evaluate(
        """() => ({
            enabled: document.querySelector('[name="compute_mcs"]').value,
            selection: document.querySelector('[name="mcs_selection"]').value,
            modulation: document.querySelector('[name="modulation"]').value,
            code_rate: document.querySelector('[name="code_rate"]').value,
            alpha: document.querySelector('[name="shannon_attenuation_factor"]').value,
            overhead: document.querySelector('[name="overhead_percent"]').value,
            selection_visible: document.querySelector('[name="mcs_selection"]')
                .closest('.digital-link-dependent').style.display !== 'none',
            fixed_visible: document.querySelector('[name="modulation"]')
                .closest('.digital-link-fixed').style.display !== 'none',
            auto_visible: document.querySelector('[name="shannon_attenuation_factor"]')
                .closest('.digital-link-auto').style.display !== 'none',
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
            digital_link: true,
            mcs_selection: 'auto',
            modulation: '8PSK',
            code_rate: 0.75,
            shannon_attenuation_factor: 0.73,
            overhead_percent: 14
        }})"""
    )
    state_a = _digital_link_state(page)
    assert state_a["enabled"] == "true"
    assert state_a["selection"] == "auto"
    assert state_a["modulation"] == "8PSK"
    assert state_a["code_rate"] == "0.75"
    assert state_a["alpha"] == "0.73"
    assert state_a["overhead"] == "14"
    assert state_a["selection_visible"] is True
    assert state_a["fixed_visible"] is False
    assert state_a["auto_visible"] is True
    # Hidden Fixed fields are intentionally disabled while Auto is active.
    assert state_a["disabled"] is False

    # Load project B without Digital Link keys. It must not inherit project A.
    page.evaluate("""() => populateForm({rf: {}})""")
    state_b = _digital_link_state(page)
    assert state_b["enabled"] == "false"
    assert state_b["selection"] == "fixed"
    assert state_b["modulation"] == "QPSK"
    assert state_b["code_rate"] == "1"
    assert state_b["alpha"] == "0.6"
    assert state_b["overhead"] == "0"
    assert state_b["selection_visible"] is False
    assert state_b["fixed_visible"] is False
    assert state_b["auto_visible"] is False
    assert state_b["disabled"] is True

    # User values survive a disable → enable toggle.
    page.evaluate(
        """() => {
            const set = (name, value) => {
                const input = document.querySelector(`[name="${name}"]`);
                input.value = value;
                input.dispatchEvent(new Event('change', {bubbles: true}));
            };
            set('compute_mcs', 'true');
            set('mcs_selection', 'auto');
            set('modulation', '8PSK');
            set('code_rate', '0.75');
            set('shannon_attenuation_factor', '0.73');
            set('overhead_percent', '14');
            set('compute_mcs', 'false');
            set('compute_mcs', 'true');
        }"""
    )
    toggled = _digital_link_state(page)
    assert toggled["selection"] == "auto"
    assert toggled["modulation"] == "8PSK"
    assert toggled["code_rate"] == "0.75"
    assert toggled["alpha"] == "0.73"
    assert toggled["overhead"] == "14"

    # New Project invokes resetFormToDefaults and hides the dependent fields.
    page.once("dialog", lambda dialog: dialog.accept())
    page.click("#newProjectBtn")
    page.wait_for_timeout(250)
    reset = _digital_link_state(page)
    assert reset["enabled"] == "false"
    assert reset["selection_visible"] is False
    assert reset["fixed_visible"] is False
    assert reset["auto_visible"] is False
    assert reset["disabled"] is True


@pytest.mark.e2e
def test_digital_link_browser_validation_and_hidden_mode_recovery(page: Page, base_url: str):
    page.goto(base_url)
    page.wait_for_load_state("networkidle")

    alpha_contract = page.evaluate(
        """() => {
            const input = document.querySelector('[name="shannon_attenuation_factor"]');
            return {step: input.getAttribute('step'), min: input.getAttribute('min')};
        }"""
    )
    assert alpha_contract == {"step": "any", "min": None}

    # The selector is a display-only 3GPP reference: a browser user cannot
    # edit MCS rows, and all 28 contract rows are visible.
    table_contract = page.evaluate(
        """() => {
            const table = document.querySelector('#mcs-selection-table');
            return {
                label: document.querySelector('[name="mcs_selection"]').previousElementSibling.textContent.trim(),
                rows: table.querySelectorAll('tbody tr').length,
                editable: table.querySelectorAll('input, select, textarea, [contenteditable="true"]').length,
                source: document.querySelector('#mcs-table-details summary').textContent,
            };
        }"""
    )
    assert table_contract["label"] == "MCS Selection"
    assert table_contract["rows"] == 28
    assert table_contract["editable"] == 0
    assert "TS 38.214 V18.11.0 Table 5.1.3.1-2" in table_contract["source"]

    # A stored invalid mode remains raw even while the link is off, and the
    # browser displays the same key-naming contract as the shared parser.
    page.evaluate(
        """() => populateForm({rf: {
            digital_link: false,
            mcs_selection: 'adaptive',
            modulation: 'QPSK',
            code_rate: 1,
            shannon_attenuation_factor: 0.6,
            overhead_percent: 0
        }})"""
    )
    dialogs = []
    page.once("dialog", lambda dialog: (dialogs.append(dialog.message), dialog.dismiss()))
    invalid_mode = page.evaluate(
        """() => {
            const result = parseDigitalLinkParams();
            const input = document.querySelector('[name="mcs_selection"]');
            return {
                result,
                raw: input.dataset.savedRawValue,
                message: input.validationMessage,
            };
        }"""
    )
    assert invalid_mode["result"] is None
    assert invalid_mode["raw"] == "adaptive"
    assert invalid_mode["message"] == ""  # disabled controls do not expose validationMessage
    assert dialogs == ["mcs_selection must be fixed or auto"]

    # A deliberate mode change clears the hidden raw value. Alpha 0.001 is a
    # valid browser number, Auto-only inputs enable, and Fixed-only inputs stay
    # disabled while their saved values are retained.
    recovered = page.evaluate(
        """() => {
            const set = (name, value) => {
                const input = document.querySelector(`[name="${name}"]`);
                input.value = value;
                input.dispatchEvent(new Event('change', {bubbles: true}));
            };
            set('compute_mcs', 'true');
            set('mcs_selection', 'auto');
            set('shannon_attenuation_factor', '0.001');
            const result = parseDigitalLinkParams();
            return {
                result,
                raw: document.querySelector('[name="mcs_selection"]').dataset.savedRawValue || null,
                alphaDisabled: document.querySelector('[name="shannon_attenuation_factor"]').disabled,
                modulationDisabled: document.querySelector('[name="modulation"]').disabled,
            };
        }"""
    )
    assert recovered["raw"] is None
    assert recovered["result"]["mcs_selection"] == "auto"
    assert recovered["result"]["shannon_attenuation_factor"] == "0.001"
    assert recovered["alphaDisabled"] is False
    assert recovered["modulationDisabled"] is True


@pytest.mark.e2e
def test_invalid_saved_alpha_blocks_after_switching_to_auto(page: Page, base_url: str):
    page.goto(base_url)
    page.wait_for_load_state("networkidle")
    result = page.evaluate(
        """() => {
            populateForm({rf: {
                digital_link: true,
                mcs_selection: 'fixed',
                modulation: 'QPSK', code_rate: 1,
                shannon_attenuation_factor: 'abc', overhead_percent: 0
            }});
            const mode = document.querySelector('[name="mcs_selection"]');
            mode.value = 'auto';
            mode.dispatchEvent(new Event('change', {bubbles: true}));
            const alpha = document.querySelector('[name="shannon_attenuation_factor"]');
            return {result: parseDigitalLinkParams(), raw: alpha.dataset.savedRawValue || null};
        }"""
    )
    assert result["result"] is None
    assert result["raw"] == "abc"
