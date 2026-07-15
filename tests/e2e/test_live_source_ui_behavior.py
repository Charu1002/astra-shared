#!/usr/bin/env python3
"""Runtime UI behavior tests for live-source run_id plumbing.

These complement the lightweight source-contract tests with browser-executed
checks against the real viewer JavaScript.
"""

import pytest
from playwright.sync_api import Page, expect


@pytest.mark.e2e
class TestLiveSourceRunIdBehavior:
    def test_flag_off_saved_new_mode_project_disables_run_and_shows_banner(
        self, page: Page, base_url: str, project_root
    ):
        page.goto(base_url)
        page.set_content(
            """
            <button id="runSimBtn">Run</button>
            <div id="tle-warning" style="display:none"></div>
            """
        )
        page.evaluate(
            """
            window.fetch = async () => ({
                ok: true,
                json: async () => ({projects: []}),
                blob: async () => new Blob([])
            });
            """
        )
        page.add_script_tag(path=str(project_root / "static" / "js" / "project-manager.js"))

        page.evaluate(
            """
            handleUnavailableLiveSourceV2({
                source: 'tle_list',
                saved_tles: {
                    captured_at: '2026-07-09T00:00:00Z',
                    scenario_epoch: '2026-07-09T05:42:30Z',
                    satellites: [{norad_id: 25544, satname: 'ISS'}]
                }
            });
            """
        )

        expect(page.locator("#runSimBtn")).to_be_disabled()
        expect(page.locator("#runSimBtn")).to_have_attribute(
            "data-disabled-reason",
            "live_source_selection_v2_disabled",
        )
        expect(page.locator("#tle-warning")).to_be_visible()
        expect(page.locator("#tle-warning")).to_have_text(
            "This project uses a source mode that requires LIVE_SOURCE_SELECTION_V2. Contact your administrator to enable it."
        )

    def test_point_viewer_appends_run_id_to_followup_links(self, page: Page, base_url: str, project_root):
        page.goto(base_url)
        page.set_content(
            """
            <a id="pointLogLink" href="/rf_log?project=current">RF Log</a>
            <a id="accessReportHref" href="/access_report">Access Report</a>
            <a id="timeSeriesHref" href="/time_series_plot">Time Series</a>
            """
        )
        page.evaluate("history.pushState({}, '', '/view?ready=1&run_id=run%201')")
        page.add_script_tag(path=str(project_root / "static" / "js" / "point-analysis.js"))

        page.evaluate("PointAnalysis.updateRunScopedLinks()")

        expect(page.locator("#pointLogLink")).to_have_attribute("href", "/rf_log?project=current&run_id=run%201")
        expect(page.locator("#accessReportHref")).to_have_attribute("href", "/access_report?run_id=run%201")
        expect(page.locator("#timeSeriesHref")).to_have_attribute("href", "/time_series_plot?run_id=run%201")

    def test_point_viewer_stop_and_poll_use_current_run_id(self, page: Page, base_url: str, project_root):
        page.goto(base_url)
        page.set_content(
            """
            <div id="recordingPanel"></div>
            <span id="recordingStatus"></span>
            <span id="elapsedTime"></span>
            <button id="stopBtn"></button>
            <a id="accessReportLink" style="display:none"></a>
            """
        )
        page.evaluate("history.pushState({}, '', '/view?ready=1&run_id=tab-run-42')")
        page.add_script_tag(path=str(project_root / "static" / "js" / "point-analysis.js"))
        page.evaluate(
            """
            window.__fetches = [];
            window.fetch = async (url, options = {}) => {
                window.__fetches.push({url, method: options.method || 'GET'});
                return {
                    json: async () => ({
                        stopped: true,
                        elapsed_seconds: 12,
                        session_active: false,
                        satellites: [],
                    })
                };
            };
            PointAnalysis.config = {maxDurationS: 1800, stepS: 5};
            PointAnalysis.sessionActive = true;
            PointAnalysis.satEntities = [];
            PointAnalysis.updateLiveDisplay = () => {};
            """
        )

        page.evaluate("PointAnalysis.stopRecording()")
        page.wait_for_function("window.__fetches[0]?.url === '/stop_point_analysis?run_id=tab-run-42'")
        assert page.evaluate("window.__fetches[0]?.method") == "POST"

        page.evaluate("window.__fetches = []; PointAnalysis.sessionActive = true; PointAnalysis.pollPositions()")
        page.wait_for_function("(window.__fetches[0]?.url || '').includes('/view_poll?_=')")
        poll_url = page.evaluate("window.__fetches[0]?.url || ''")
        assert "&run_id=tab-run-42" in poll_url
