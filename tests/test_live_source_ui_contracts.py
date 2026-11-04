from __future__ import annotations

import json
import subprocess
import shutil
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORM_MANAGER = (ROOT / "static" / "js" / "form-manager.js").read_text(encoding="utf-8")
PROJECT_MANAGER = (ROOT / "static" / "js" / "project-manager.js").read_text(encoding="utf-8")
POINT_ANALYSIS_TEMPLATE = (ROOT / "templates" / "point_analysis.html").read_text(encoding="utf-8")
LOADING_PROGRESS = (ROOT / "static" / "js" / "loading-progress.js").read_text(encoding="utf-8")
POINT_ANALYSIS = (ROOT / "static" / "js" / "point-analysis.js").read_text(encoding="utf-8")
COVERAGE_VIEWER = (ROOT / "static" / "js" / "coverage-viewer.js").read_text(encoding="utf-8")
CLUTTER_NOTICES = (ROOT / "static" / "js" / "clutter-notices.js").read_text(encoding="utf-8")
CLUTTER_THRESHOLDS = (ROOT / "static" / "js" / "clutter-thresholds.js").read_text(encoding="utf-8")
FOOTPRINT_VIEWER = (ROOT / "static" / "js" / "footprint-viewer.js").read_text(encoding="utf-8")
SATELLITE_PLANNER = (ROOT / "satellite_planner.py").read_text(encoding="utf-8")
FORM_TEMPLATE = (ROOT / "templates" / "form.html").read_text(encoding="utf-8")
COVERAGE_TEMPLATE = (ROOT / "templates" / "coverage_viewer.html").read_text(encoding="utf-8")
POINT_TEMPLATE = (ROOT / "templates" / "point_analysis.html").read_text(encoding="utf-8")


def test_tle_list_save_includes_input_satellites_epoch_and_validation_state():
    assert "input_text: getLiveSourceInputText(liveSource)" in PROJECT_MANAGER
    assert (
        "scenario_epoch: window.currentProjectTles.scenario_epoch || epochValue || getCurrentEpochIsoString()"
        in PROJECT_MANAGER
    )
    assert "satellites: window.currentProjectTles.satellites || []" in PROJECT_MANAGER
    assert "validation_summary: window.currentProjectTles.validation_summary || {}" in PROJECT_MANAGER
    assert "input_key: window.currentProjectTles.input_key || ''" in PROJECT_MANAGER


def test_ids_names_save_includes_ambiguity_decisions():
    assert "ambiguity_decisions: window.currentProjectTles.ambiguity_decisions || []" in PROJECT_MANAGER
    assert (
        "provider: window.currentProjectTles.provider || window.currentProjectTles.tle_source || (liveSource === 'ids_names' ? 'celestrak' : 'user_tle')"
        in PROJECT_MANAGER
    )


def test_tle_list_reload_restores_textarea_from_saved_input_or_satellites():
    assert "function restoreLiveSourceInput(savedTles, liveSource)" in PROJECT_MANAGER
    assert (
        "const textareaId = liveSource === 'ids_names' ? 'live_ids_names_text' : liveSource === 'tle_list' ? 'live_tle_text' : '';"
        in PROJECT_MANAGER
    )
    assert "textarea.value = inputText;" in PROJECT_MANAGER
    assert "restoreLiveSourceInput(window.currentProjectTles, window.currentProjectTles.source);" in PROJECT_MANAGER


def test_ids_names_reload_restores_input_from_saved_ids_when_text_missing():
    assert "if (liveSource === 'ids_names')" in PROJECT_MANAGER
    assert ".map(sat => sat?.norad_id ?? sat?.sat_id ?? '')" in PROJECT_MANAGER
    assert ".join('\\n');" in PROJECT_MANAGER


def test_reload_rehydrates_source_specific_saved_satellites():
    assert (
        "window.currentProjectTles = {...live.saved_tles, source: live.saved_tles.source || live.source || 'category'};"
        in PROJECT_MANAGER
    )
    assert (
        "setCurrentProjectTlesForSource(window.currentProjectTles.source, window.currentProjectTles);"
        in PROJECT_MANAGER
    )


def test_sticky_validation_status_restores_after_source_switch_when_input_unchanged():
    assert "function setFinalValidationStatus(source, message)" in FORM_MANAGER
    assert "input_key: liveSourceInputKey(source)" in FORM_MANAGER
    assert "function getFinalValidationStatus(source = getLiveSourceMode())" in FORM_MANAGER
    assert "if (!status || status.input_key !== liveSourceInputKey(source)) return null;" in FORM_MANAGER
    assert "setLiveTleStatus(restoreFinalValidationStatus(source));" in FORM_MANAGER


def test_sticky_validation_status_clears_when_tle_input_changes():
    assert "document.getElementById('live_tle_text')?.addEventListener('input', () => {" in FORM_MANAGER
    assert "clearValidatedLiveSourcePayload('tle_list');" in FORM_MANAGER
    assert "setLiveTleStatus('');" in FORM_MANAGER


def test_sticky_validation_status_clears_when_ids_names_input_changes():
    assert "document.getElementById('live_ids_names_text')?.addEventListener('input', () => {" in FORM_MANAGER
    assert "clearValidatedLiveSourcePayload('ids_names');" in FORM_MANAGER
    assert "setLiveTleStatus('');" in FORM_MANAGER


def test_run_requires_prior_validation_for_tle_list_and_ids_names():
    assert "Please validate TLEs before running Point/Coverage/Footprint Analysis." in FORM_MANAGER
    assert "Please validate NORAD IDs / Names before running Point/Coverage/Footprint Analysis." in FORM_MANAGER
    assert "return false;" in FORM_MANAGER


def test_run_uses_existing_valid_payload_without_silent_revalidation_unless_norad_fresh_selected():
    assert "const currentPayload = getValidatedLivePayload(source);" in FORM_MANAGER
    assert (
        "currentPayload?.source === source && currentPayload.input_key === inputKey && currentPayload.payload_id"
        in FORM_MANAGER
    )
    assert "params.set('payload_id', currentPayload.payload_id);" in FORM_MANAGER
    ensure_body = FORM_MANAGER.split("async function ensureLivePayloadForRun(params)", 1)[1].split(
        "// Tab switching", 1
    )[0]
    assert "validateTleListInput(" not in ensure_body
    assert "source === 'ids_names' && useFreshTles" in ensure_body
    assert "resolveIdsNamesInput({forRun: true, params, forceRefresh: true})" in ensure_body


def test_tle_list_saved_project_hides_fresh_api_option():
    assert "Use saved uploaded TLE file" in PROJECT_MANAGER
    assert "freshLabel.style.display = source === 'tle_list' ? 'none' : '';" in PROJECT_MANAGER


def test_ids_names_fresh_bypasses_saved_restore_and_cached_payload():
    assert (
        "async function resolveIdsNamesInput({forRun = false, params = null, forceRefresh = false} = {})"
        in FORM_MANAGER
    )
    assert "if (!forceRefresh && cachedPayload?.input_key === inputKey && cachedPayload.payload_id)" in FORM_MANAGER
    assert "if (!forceRefresh && cachedDraft?.input_key === inputKey)" in FORM_MANAGER


def test_run_removes_max_sats_for_tle_list_and_ids_names():
    assert "params.delete('max_sats');" in FORM_MANAGER


def test_viewer_url_sets_scenario_epoch_before_live_payload_restore():
    live_payload_block = FORM_MANAGER.split("if (constMode === 'live' && !(await ensureLivePayloadForRun(params)))", 1)[
        0
    ]
    assert "params.set('scenario_epoch'" in live_payload_block
    assert "params.set('scenario_epoch', getRunScenarioEpoch());" in FORM_MANAGER


def test_feature_flag_off_saved_new_mode_disables_run_and_shows_safe_banner():
    flag_block = PROJECT_MANAGER.split("function handleUnavailableLiveSourceV2(live)", 1)[1].split(
        "function collectFormData()", 1
    )[0]

    assert "handleUnavailableLiveSourceV2(live);" in PROJECT_MANAGER
    assert "window.currentProjectTles = live.saved_tles || null;" in flag_block
    assert "runButton.disabled = true;" in flag_block
    assert "runButton.dataset.disabledReason = 'live_source_selection_v2_disabled';" in flag_block
    assert (
        "warningEl.textContent = 'This project uses a source mode that requires LIVE_SOURCE_SELECTION_V2. Contact your administrator to enable it.';"
        in flag_block
    )
    assert "warningEl.innerHTML" not in flag_block
    assert "live.source =" not in flag_block


def test_feature_flag_off_runtime_preserves_saved_new_mode_project(monkeypatch):
    import satellite_planner as sp

    user_id = "test-user"
    project_name = "saved_tle_v2"
    projects_root = ROOT / "tmp" / "test_projects" / uuid.uuid4().hex
    project_dir = projects_root / user_id / project_name
    project_dir.mkdir(parents=True)
    config = {
        "schema_version": 2,
        "rf": {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": None},
        "name": project_name,
        "constellation": {
            "mode": "live",
            "live": {
                "source": "tle_list",
                "saved_tles": {
                    "source": "tle_list",
                    "captured_at": "2026-07-09T00:00:00Z",
                    "scenario_epoch": "2026-07-09T05:42:30Z",
                    "satellites": [
                        {
                            "norad_id": 25544,
                            "satname": "ISS",
                            "line1": "1 25544U 98067A   24168.55834491  .00016717  00000+0  30443-3 0  9998",
                            "line2": "2 25544  51.6416  16.4891 0005051 113.7533  12.0918 15.49515343457566",
                        }
                    ],
                },
            },
        },
        "analysis": {"mode": "point", "point": {"lat": 12.9716, "lon": 77.5946, "min_el": 10}},
    }
    (project_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")

    try:
        monkeypatch.setattr(sp, "PROJECTS_DIR", projects_root)
        monkeypatch.setattr(sp, "get_live_source_selection_enabled", lambda: False)
        sp.APP.config["TESTING"] = True
        with sp.APP.test_client() as client:
            with client.session_transaction() as flask_session:
                flask_session["user"] = {"sub": user_id}

            form_response = client.get("/")
            form_html = form_response.get_data(as_text=True)
            assert form_response.status_code == 200
            assert "window.LIVE_SOURCE_SELECTION_V2_ENABLED = false;" in form_html
            assert 'id="live_source_select"' not in form_html

            load_response = client.get(f"/load_project/{project_name}")
            loaded = load_response.get_json()
    finally:
        shutil.rmtree(projects_root, ignore_errors=True)

    assert load_response.status_code == 200
    assert loaded["constellation"]["live"]["source"] == "tle_list"
    assert loaded["constellation"]["live"]["saved_tles"]["satellites"][0]["norad_id"] == 25544
    assert loaded["constellation"]["live"]["saved_tles"]["scenario_epoch"] == "2026-07-09T05:42:30Z"


def test_provider_errors_are_mapped_to_friendly_ids_names_message():
    assert "function friendlyIdsNamesLookupError(message, status = null)" in FORM_MANAGER
    assert "status === 403" in FORM_MANAGER
    assert "Satellite lookup is currently blocked by the external data provider" in FORM_MANAGER
    assert (
        "friendlyIdsNamesLookupError(resolved?.error?.message || 'Satellite resolution failed.', resolveResponse.status)"
        in FORM_MANAGER
    )


def test_tle_partial_success_warns_without_blocking_run():
    assert "Validated ${validCount} satellites${skippedCount ? `, ${skippedCount} skipped` : ''}." in FORM_MANAGER
    assert "satellites validated successfully." in FORM_MANAGER
    assert "records were'} skipped before reaching the limit." in FORM_MANAGER
    assert "Any remaining TLE records in the file were not checked." in FORM_MANAGER
    assert "limit_reached" in FORM_MANAGER
    assert "max_records" in FORM_MANAGER
    assert 'TLE line 1 must start with "1 "' in FORM_MANAGER
    assert "TLE line 2 is missing" in FORM_MANAGER
    assert (
        "Invalid checksum: this TLE line may have a typing or copy-paste mistake. Please re-copy it from the original source"
        in FORM_MANAGER
    )
    assert "Reasons: ${issueSummary}" in FORM_MANAGER
    assert "window.confirm(" not in FORM_MANAGER
    assert "live-tle-skipped-ack" not in FORM_MANAGER
    assert "skipped_accepted" not in FORM_MANAGER
    assert "params.set('payload_id', currentPayload.payload_id);" in FORM_MANAGER


def test_live_category_ui_does_not_depend_on_provider_group():
    n2yo_category_block = FORM_MANAGER.split("function isN2yoUnsupportedCategory(categoryId)", 1)[1].split(
        "function liveSourceInputKey", 1
    )[0]
    assert "provider_group" not in n2yo_category_block
    assert "providerGroup" not in n2yo_category_block


def test_new_project_reset_refreshes_live_source_sections():
    reset_body = PROJECT_MANAGER.split("function resetFormToDefaults()", 1)[1].split("function saveProject", 1)[0]
    assert "updateLiveSourceUi({resetState: true});" in reset_body
    assert "document.querySelector('input[name=\"geo_source\"]:checked')" in reset_body
    assert "geoSourceRadio.dispatchEvent(new Event('change'));" in reset_body
    assert "multibeamEnabled.checked = false;" in reset_body
    assert "updateSettingsVisibility();" in reset_body


def test_digital_link_state_refreshes_on_reset_and_load_without_erasing_values():
    reset_body = PROJECT_MANAGER.split("function resetFormToDefaults()", 1)[1].split("function saveProject", 1)[0]
    assert "updateDigitalLinkVisibility({resetValues: true});" in reset_body
    assert "rf.digital_link === true" in PROJECT_MANAGER
    assert "savedSelection" in PROJECT_MANAGER
    assert "shannon_attenuation_factor" in PROJECT_MANAGER
    assert "overhead_percent" in PROJECT_MANAGER
    assert "updateDigitalLinkVisibility({resetValues: false});" in PROJECT_MANAGER
    populate_body = PROJECT_MANAGER.split("function populateForm(data)", 1)[1].split(
        "function resetFormToDefaults()", 1
    )[0]
    assert populate_body.count("computeMcsInput.value =") == 1
    assert "rf.digital_link === true" in populate_body
    # Review R11-U1: a saved value the control cannot hold is retained verbatim
    # (no String() coercion), and only exact fixed/auto select the control.
    assert "String(rf.mcs_selection)" not in populate_body
    assert "retainSavedRaw(selectionInput, savedSelection)" in populate_body

    visibility_body = FORM_MANAGER.split("function updateDigitalLinkVisibility({resetValues = false} = {})", 1)[1].split(
        "const PFD_LIMIT_PRESETS", 1
    )[0]
    assert "function updateDigitalLinkVisibility({resetValues = false} = {})" in FORM_MANAGER
    assert "if (resetValues)" in visibility_body
    assert "input.disabled = Boolean(" in visibility_body


def test_digital_link_visibility_behavior_preserves_values_when_toggled():
    script = ROOT / "tests" / "js" / "test_digital_link_visibility.js"
    subprocess.run(["node", str(script)], cwd=ROOT, check=True, capture_output=True, text=True)


def test_n2yo_operator_geo_categories_are_blocked_in_live_ui():
    assert "N2YO_UNSUPPORTED_OPERATOR_GEO_CATEGORY_IDS = new Set(['101', '102', '103', '104'])" in FORM_MANAGER
    assert "N2YO_GEO_COMSAT_CATEGORY_IDS = new Set(['100', '101', '102', '103', '104'])" in FORM_MANAGER
    assert "N2YO supports GEO All Active, but not operator-specific GEO subcategories" in FORM_MANAGER
    assert "option.disabled = unsupported;" in FORM_MANAGER
    assert "item.disabled = disabled;" in FORM_MANAGER
    assert "if (item.disabled) return;" in FORM_MANAGER
    assert (
        "isN2yoGeoComsatCategory(getCurrentLiveCategoryId()) ? N2YO_UNSUPPORTED_OPERATOR_GEO_MESSAGE : ''"
        in FORM_MANAGER
    )
    assert "isN2yoUnsupportedCategory(getCurrentLiveCategoryId())" in FORM_MANAGER
    assert "alert(N2YO_UNSUPPORTED_OPERATOR_GEO_MESSAGE)" not in FORM_MANAGER


def test_project_save_uses_versioned_clutter_fields():
    assert "rf_schema_version: 2" in PROJECT_MANAGER
    assert "clutter_mode: clutterSettings.mode" in PROJECT_MANAGER
    assert "clutter: { ...clutterSettings }" in PROJECT_MANAGER
    assert "data.clutter?.percentile" in PROJECT_MANAGER
    assert "clutter_fallback" not in PROJECT_MANAGER


def test_loading_page_shows_prepare_errors_without_spinning_forever():
    assert "({ ok: r.ok, status: r.status, data })" in LOADING_PROGRESS
    assert "if (!ok || data.error)" in LOADING_PROGRESS
    assert "errorEl.textContent = detail" in LOADING_PROGRESS
    assert "spinner.style.display = 'none'" in LOADING_PROGRESS


def test_live_viewers_update_clutter_notices_from_poll_responses():
    assert "function updateClutterNotices(envelope)" in COVERAGE_VIEWER
    assert "window.ClutterNotices?.updateContainer(container, envelope, 'coords')" in COVERAGE_VIEWER
    assert "updateClutterNotices(data.clutter)" in COVERAGE_VIEWER
    assert "updateClutterNotices(pollData.clutter)" in COVERAGE_VIEWER
    assert "updateClutterNotices(envelope)" in POINT_ANALYSIS
    assert "window.ClutterNotices?.updateContainer(container, envelope, 'info')" in POINT_ANALYSIS
    assert "this.updateClutterNotices(this.config.clutter)" in POINT_ANALYSIS
    assert "this.updateClutterNotices(data.clutter)" in POINT_ANALYSIS
    assert "data-clutter-notice-code" in CLUTTER_NOTICES
    assert "js/clutter-notices.js" in COVERAGE_TEMPLATE
    assert "js/clutter-notices.js" in POINT_TEMPLATE
    assert "js/clutter-thresholds.js" in FORM_TEMPLATE
    assert "config.get('clutter', {}).get('notices', [])" not in COVERAGE_TEMPLATE
    assert "config.get('clutter', {}).get('notices', [])" not in POINT_TEMPLATE


def test_clutter_notice_band_uses_server_thresholds_and_no_run_notices():
    assert "const CLUTTER_NOTICE_THRESHOLDS_GHZ" in FORM_TEMPLATE
    assert "function updateClutterNoticeBand()" in FORM_MANAGER
    assert "CLUTTER_NOTICE_THRESHOLDS_GHZ" in FORM_MANAGER
    assert "noticeCodeForFrequency" in CLUTTER_THRESHOLDS
    assert "window.ClutterThresholds.noticeCodeForFrequency(frequency, thresholds)" in FORM_MANAGER
    assert "runNotices" not in FORM_MANAGER


def test_project_save_does_not_resync_clutter_from_disabled_dom_select():
    collect_body = PROJECT_MANAGER.split("function collectFormData()", 1)[1].split(
        "function populateForm", 1
    )[0]
    assert "syncClutterSettingsFromForm();" not in collect_body
    assert "clutter: { ...clutterSettings }" in collect_body
    assert "clutter_mode: clutterSettings.mode" in collect_body


def test_delete_project_confirmation_uses_generic_associated_files_warning():
    assert "This will also delete any associated project files." in PROJECT_MANAGER
    assert "This will also delete any associated replay recording." not in PROJECT_MANAGER


def test_bulk_delete_resets_active_project_only_after_successful_delete():
    assert "function shouldResetActiveProjectAfterBulkDelete" in PROJECT_MANAGER
    assert "deletedFilenames.has(project.filename)" in PROJECT_MANAGER
    assert "shouldResetActiveProjectAfterBulkDelete(currentProjectName, projects, deleted)" in PROJECT_MANAGER
    assert "const deletedNames = new Set(projects.map((project) => project.name));" not in PROJECT_MANAGER
    assert "deletedFilenames.has(currentProjectName)" not in PROJECT_MANAGER


def test_loading_progress_preserves_run_id_from_prepare_response():
    assert "this.completedRunId = config.runId || '';" in LOADING_PROGRESS
    assert "this.completedRunId && data.run_id && data.run_id !== this.completedRunId" in LOADING_PROGRESS
    # The run-id check runs before the redirect, so a mismatch is reported.
    prepare = LOADING_PROGRESS[LOADING_PROGRESS.index("if (data.ready) {"):]
    assert prepare.index("data.run_id !== this.completedRunId") < prepare.index("this.redirectToReady()")
    assert "if (this.completedRunId && !this.hasQueryParam(url, 'run_id'))" in LOADING_PROGRESS
    assert "url = this.withQueryParam(url, 'run_id', this.completedRunId);" in LOADING_PROGRESS
    assert "runId: '{{ run_id }}'" in (ROOT / "templates" / "loading.html").read_text(encoding="utf-8")


def test_project_save_carries_the_explicit_viewer_run_id():
    assert "if (window.currentProjectRunId) formData.run_id = window.currentProjectRunId;" in PROJECT_MANAGER
    assert "window.storeCurrentRunId = function(runId, runToken)" in PROJECT_MANAGER
    # Each viewer hands back its run_token too, which pairs its run with the
    # settings it was started with.
    assert "window.opener.storeCurrentRunId(runId, openedParams.get('run_token'))" in POINT_ANALYSIS
    assert "window.opener.storeCurrentRunId(openedRunId, openedParams.get('run_token'))" in COVERAGE_VIEWER
    assert "window.opener.storeCurrentRunId(openedRunId, openedParams.get('run_token'))" in FOOTPRINT_VIEWER
    assert "window.currentProjectRunId = null;" in FORM_MANAGER
    assert "window.rememberRunConfig(configData)" in FORM_MANAGER


def test_live_viewers_send_run_id_to_followup_routes():
    assert "'/view_poll?_=' + Date.now() + (runId ? '&run_id=' + encodeURIComponent(runId) : '')" in POINT_ANALYSIS
    assert "fetch('/poll' + (runId ? '?run_id=' + encodeURIComponent(runId) : ''))" in COVERAGE_VIEWER
    assert "qs.set('run_id', runId);" in COVERAGE_VIEWER
    assert "fetch('/footprint_poll' + (runId ? '?run_id=' + encodeURIComponent(runId) : ''))" in FOOTPRINT_VIEWER
    assert "qs.set('run_id', runId);" in FOOTPRINT_VIEWER


def test_live_viewers_send_run_id_to_stop_and_log_routes():
    assert (
        "fetch('/stop_point_analysis' + (runId ? '?run_id=' + encodeURIComponent(runId) : ''), { method: 'POST' })"
        in POINT_ANALYSIS
    )
    assert (
        "fetch('/stop_recording' + (runId ? '?run_id=' + encodeURIComponent(runId) : ''), { method: 'POST' })"
        in COVERAGE_VIEWER
    )
    assert (
        "fetch('/stop_footprint_recording' + (runId ? '?run_id=' + encodeURIComponent(runId) : ''), { method: 'POST' })"
        in FOOTPRINT_VIEWER
    )
    assert "link.href = href + separator + 'run_id=' + encodeURIComponent(runId);" in POINT_ANALYSIS
    assert (
        "window.location.href = '/coverage_log' + (runId ? '?run_id=' + encodeURIComponent(runId) : '');"
        in COVERAGE_VIEWER
    )
    assert (
        "window.location.href = '/footprint_log' + (runId ? '?run_id=' + encodeURIComponent(runId) : '');"
        in FOOTPRINT_VIEWER
    )


def test_coverage_playback_resets_to_start_after_forward_completion():
    assert "const durationS = (numTimesteps - 1) * stepS;" in COVERAGE_VIEWER
    assert "function resetPlaybackToStart(clock)" in COVERAGE_VIEWER
    assert "clock.currentTime = clock.startTime.clone();" in COVERAGE_VIEWER
    assert "clock.shouldAnimate = true;" in COVERAGE_VIEWER
    assert "playbackResetAtEnd = true;" in COVERAGE_VIEWER
    assert "fetchAndDisplayTimestep(0);" in COVERAGE_VIEWER
    assert "Cesium.JulianDate.greaterThanOrEquals(clock.currentTime, clock.stopTime)" in COVERAGE_VIEWER


def test_point_ready_page_uses_prepared_first_frame_not_wall_clock():
    cached_branch = SATELLITE_PLANNER.split("if use_cached_data:", 1)[1].split("else:", 1)[0]
    assert 'sat_data = cached["sat_data"]' in cached_branch
    assert "propagate_satellite_positions(_dt.datetime.now" not in cached_branch


def test_ui_does_not_start_duplicate_live_source_sweeper():
    startup_block = SATELLITE_PLANNER.split("APP.secret_key =", 1)[0]
    assert "def _start_live_source_sweeper()" in startup_block
    assert "\n_start_live_source_sweeper()\n" not in startup_block


def test_additional_losses_zero_is_not_replaced_by_default_on_save_or_request():
    assert "Number.isFinite(value) ? value : 2.0" in PROJECT_MANAGER
    assert "parseFloat(document.querySelector('[name=\"additional_losses_db\"]')?.value) || 2.0" not in PROJECT_MANAGER
    assert "Number.isFinite(additionalLossesValue) ? String(additionalLossesValue) : '2.0'" in FORM_MANAGER
    assert "document.querySelector('[name='additional_losses_db']')?.value || '2.0'" not in FORM_MANAGER


def test_point_analysis_access_report_is_available_only_for_orbital_runs():
    assert "const_mode in ('synthetic', 'live')" in POINT_ANALYSIS_TEMPLATE
