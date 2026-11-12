"""Browser-level regression tests for the read-only reference tables."""

import pytest
from playwright.sync_api import Page


def _show_reference_tables(page: Page, base_url: str, theme: str) -> None:
    """Reveal both RF reference tables and apply a theme without reloading."""
    page.goto(base_url)
    page.click("button[data-tab='rf']")
    page.select_option("#compute_mcs", "true")
    page.select_option("#mcs_selection", "auto")
    page.evaluate(
        """theme => {
            document.documentElement.dataset.theme = theme;
            document.querySelector('#mcs-table-details').open = true;
            document.querySelector('#clutter-routing-details').open = true;
        }""",
        theme,
    )


def _table_styles(page: Page) -> dict:
    return page.evaluate(
        """() => {
            const style = element => getComputedStyle(element);
            const mcsPanel = document.querySelector('#mcs-table-details');
            const routingPanel = document.querySelector('#clutter-routing-details');
            const mcsHeader = document.querySelector('#mcs-selection-table th');
            const routingHeader = document.querySelector('#clutter-routing-details th');
            const mcsScroll = document.querySelector('#mcs-table-details .reference-table-scroll');
            return {
                panelWidths: [style(mcsPanel).width, style(routingPanel).width],
                panelBackgrounds: [style(mcsPanel).backgroundColor, style(routingPanel).backgroundColor],
                headerStyles: [mcsHeader, routingHeader].map(header => {
                    const computed = style(header);
                    return [computed.padding, computed.color, computed.borderBottomColor];
                }),
                mcsScrollWidth: mcsScroll.scrollWidth,
                mcsClientWidth: mcsScroll.clientWidth,
                mcsPanelWidth: mcsPanel.getBoundingClientRect().width,
                parentWidth: mcsPanel.parentElement.getBoundingClientRect().width,
            };
        }"""
    )


def _focus_with_tab(page: Page, selector: str) -> dict:
    """Move focus with real Tab keypresses until the requested summary is focused."""
    for _ in range(120):
        page.keyboard.press("Tab")
        if page.evaluate("selector => document.activeElement.matches(selector)", selector):
            return page.evaluate(
                """selector => {
                    const computed = getComputedStyle(document.querySelector(selector));
                    return {style: computed.outlineStyle, offset: computed.outlineOffset};
                }""",
                selector,
            )
    raise AssertionError(f"Tab navigation did not reach {selector}")


@pytest.mark.e2e
def test_reference_tables_share_rendered_styles_and_visible_keyboard_focus(page: Page, base_url: str):
    """Reference tables remain consistent, scroll safely, and expose keyboard focus."""
    theme_backgrounds = []
    for theme in ("light", "dark"):
        _show_reference_tables(page, base_url, theme)
        styles = _table_styles(page)

        assert styles["panelWidths"][0] == styles["panelWidths"][1]
        assert styles["panelBackgrounds"][0] == styles["panelBackgrounds"][1]
        assert styles["headerStyles"][0] == styles["headerStyles"][1]
        theme_backgrounds.append(styles["panelBackgrounds"][0])

    assert theme_backgrounds[0] != theme_backgrounds[1]

    page.set_viewport_size({"width": 768, "height": 1080})
    _show_reference_tables(page, base_url, "light")
    narrow_styles = _table_styles(page)
    assert narrow_styles["mcsScrollWidth"] > narrow_styles["mcsClientWidth"]
    assert narrow_styles["mcsPanelWidth"] <= narrow_styles["parentWidth"]

    for selector in ("#mcs-table-details summary", "#clutter-routing-details summary"):
        focus = _focus_with_tab(page, selector)
        assert focus == {"style": "solid", "offset": "-2px"}
