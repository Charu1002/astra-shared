/**
 * Project Manager - Save/Load project configurations
 * Extracted from templates.py
 */

// =====================================================================
// Epoch Helpers
// =====================================================================

function getCurrentEpochIsoString() {
    const now = new Date();
    return now.toISOString().split('.')[0] + 'Z';
}

function syncEpochInputTitle() {
    const epochInput = document.querySelector('[name="epoch"]');
    if (!epochInput) return;
    const value = epochInput.value?.trim();
    epochInput.title = value ? `Full Epoch (UTC): ${value}` : 'Full Epoch (UTC)';
}

function setEpochInputToCurrent(force = false) {
    const epochInput = document.querySelector('[name="epoch"]');
    if (!epochInput) return null;
    const existing = epochInput.value?.trim();
    if (!force && existing) {
        syncEpochInputTitle();
        return existing;
    }
    const isoNow = getCurrentEpochIsoString();
    epochInput.value = isoNow;
    syncEpochInputTitle();
    if (force) {
        epochInput.dispatchEvent(new Event('change', { bubbles: true }));
    }
    return isoNow;
}

function formatProjectTimestamp(value) {
    const raw = String(value ?? "").trim();
    if (!raw) return "";

    const parsed = new Date(raw);
    if (!Number.isNaN(parsed.getTime())) {
        const pad = (value) => String(value).padStart(2, "0");
        const day = pad(parsed.getDate());
        const month = pad(parsed.getMonth() + 1);
        const year = parsed.getFullYear();
        const hours = pad(parsed.getHours());
        const minutes = pad(parsed.getMinutes());
        return `${day}-${month}-${year} ${hours}:${minutes}`;
    }

    return raw;
}

// =====================================================================
// Form Data Collection/Population
// =====================================================================

function getLiveSourceInputText(liveSource) {
    if (liveSource === 'tle_list') {
        return document.getElementById('live_tle_text')?.value || '';
    }
    if (liveSource === 'ids_names') {
        return document.getElementById('live_ids_names_text')?.value || '';
    }
    return '';
}

function reconstructLiveSourceInputText(savedTles, liveSource) {
    if (typeof savedTles?.input_text === 'string' && savedTles.input_text.trim()) {
        return savedTles.input_text;
    }
    const satellites = Array.isArray(savedTles?.satellites) ? savedTles.satellites : [];
    if (liveSource === 'ids_names') {
        return satellites
            .map(sat => sat?.norad_id ?? sat?.sat_id ?? '')
            .filter(value => value !== '')
            .join('\n');
    }
    if (liveSource === 'tle_list') {
        return satellites
            .map(sat => [sat?.satname || sat?.name || '', sat?.line1 || '', sat?.line2 || ''].filter(Boolean).join('\n'))
            .filter(Boolean)
            .join('\n');
    }
    return '';
}

function restoreLiveSourceInput(savedTles, liveSource) {
    const inputText = reconstructLiveSourceInputText(savedTles, liveSource);
    if (!inputText) return;
    const textareaId = liveSource === 'ids_names' ? 'live_ids_names_text' : liveSource === 'tle_list' ? 'live_tle_text' : '';
    const textarea = textareaId ? document.getElementById(textareaId) : null;
    if (textarea) {
        textarea.value = inputText;
    }
}

const clutterSettings = { mode: 'disabled', percentile: 50 };

function syncClutterSettingsFromForm() {
    const modeInput = document.querySelector('[name="clutter_mode"]');
    const percentileInput = document.querySelector('[name="clutter_percentile"]');
    if (modeInput) clutterSettings.mode = modeInput.value;
    if (percentileInput && percentileInput.value !== '') {
        clutterSettings.percentile = Number(percentileInput.value);
    }
}

document.querySelector('[name="clutter_mode"]')?.addEventListener('change', syncClutterSettingsFromForm);
document.querySelector('[name="clutter_percentile"]')?.addEventListener('input', syncClutterSettingsFromForm);

function handleUnavailableLiveSourceV2(live) {
    const liveSourceSelect = document.getElementById('live_source_select');
    if (!liveSourceSelect && ['tle_list', 'ids_names'].includes(live.source)) {
        window.currentProjectTles = live.saved_tles || null;
        const runButton = document.getElementById('runSimBtn');
        if (runButton) {
            runButton.disabled = true;
            runButton.dataset.disabledReason = 'live_source_selection_v2_disabled';
        }
        const warningEl = document.getElementById('tle-warning');
        if (warningEl) {
            warningEl.textContent = 'This project uses a source mode that requires LIVE_SOURCE_SELECTION_V2. Contact your administrator to enable it.';
            warningEl.style.display = '';
        }
        return true;
    }
    return false;
}

// Review R11-U1: a saved α/OH value that is not a plain finite JSON number is
// kept verbatim, with its JSON type, until the user edits the field, so Save
// writes back exactly what was loaded.  JSON has no non-finite number
// (JSON.stringify(Infinity) is "null", which the server reads as absent), so a
// non-finite number is kept as its text, which the parser still rejects.
function retainSavedRaw(input, original) {
    const value = typeof original === 'number' && !Number.isFinite(original) ? String(original) : original;
    input.dataset.savedRawValue = typeof value === 'string' ? value : JSON.stringify(value);
    input.dataset.savedRawJson = JSON.stringify(value);
}

// The saved decimal text the browser runs.  It follows the shared parser's
// Python float() for ASCII text: surrounding whitespace, a sign, "1.", ".5" and
// single underscores between digits; hexadecimal, "inf" and "nan" are rejected,
// as there.  It is deliberately narrower in one respect: only ASCII digits are
// accepted.  float() also reads other Unicode decimal digits (for example
// Arabic-Indic), which JavaScript cannot convert; such a value is still kept
// verbatim on Save, but the browser blocks the run until the field is edited.
const SAVED_NUMBER_TEXT = /^\s*[+-]?(?:\d(?:_?\d)*(?:\.(?:\d(?:_?\d)*)?)?|\.\d(?:_?\d)*)(?:[eE][+-]?\d(?:_?\d)*)?\s*$/;

// The number the shared parser reads from a retained saved value, or NaN when it
// rejects it.  The string "null" means the default, as in the parser.
function savedRawNumber(original, fallback) {
    if (original === 'null') return fallback;
    if (typeof original !== 'string' || !SAVED_NUMBER_TEXT.test(original)) return NaN;
    return Number(original.trim().replace(/_/g, ''));
}

function clearSavedRaw(input) {
    delete input.dataset.savedRawValue;
    delete input.dataset.savedRawJson;
}

function savedRawOriginal(input) {
    const json = input?.dataset?.savedRawJson;
    if (json !== undefined) {
        try {
            return JSON.parse(json);
        } catch (error) {
            return input.dataset.savedRawValue;
        }
    }
    return input?.dataset?.savedRawValue;
}

function savedNumberOrRaw(input, fallback) {
    const original = savedRawOriginal(input);
    if (original !== undefined) return original;
    const raw = input?.value?.trim() ?? '';
    if (raw === '') return fallback;
    const number = Number(raw);
    return Number.isFinite(number) ? number : raw;
}

function collectFormData() {
    const epochInput = document.querySelector('[name="epoch"]');
    const epochValue = epochInput?.value?.trim();
    const constMode = document.querySelector('input[name="const_mode"]:checked')?.value || 'synthetic';
    const analysisMode = document.querySelector('input[name="analysis_mode"]:checked')?.value || 'coverage';

    // Build live section with optional saved TLEs
    const liveSource = document.getElementById('live_source_select')?.value || 'category';
    const liveData = {
        source: liveSource,
        constellation: parseInt(document.querySelector('[name="live_constellation"]')?.value || 52),
        tle_source: document.querySelector('[name="tle_source"]')?.value || 'celestrak',
        max_sats: parseInt(document.querySelector('[name="max_sats"]')?.value || 200),
        polling_interval_s: parseFloat(document.querySelector('[name="polling_interval_s"]')?.value || 5)
    };

    // Include saved TLEs if checkbox is checked and TLEs are available
    const saveTlesCheckbox = document.getElementById('save_tles_checkbox');
    if (constMode === 'live' && saveTlesCheckbox?.checked && window.currentProjectTles) {
        liveData.saved_tles = {
            source: liveSource,
            provider: window.currentProjectTles.provider || window.currentProjectTles.tle_source || (liveSource === 'ids_names' ? 'celestrak' : 'user_tle'),
            captured_at: window.currentProjectTles.captured_at || new Date().toISOString(),
            scenario_epoch: window.currentProjectTles.scenario_epoch || epochValue || getCurrentEpochIsoString(),
            satellites: window.currentProjectTles.satellites || [],
            validation_summary: window.currentProjectTles.validation_summary || {},
            ambiguity_decisions: window.currentProjectTles.ambiguity_decisions || [],
            input_text: getLiveSourceInputText(liveSource),
            input_key: window.currentProjectTles.input_key || ''
        };
    }

    const antennaModel = document.querySelector('[name="antenna_model"]')?.value || 'gaussian';
    const customAntennaForSave = antennaModel === 'custom' && window.customAntennaData
        ? window.customAntennaData
        : undefined;

    const data = {
        schema_version: 2,
        clutter: { ...clutterSettings },
        constellation: {
            mode: constMode,
            synthetic: {
                num_planes: parseInt(document.querySelector('[name="num_planes"]')?.value || 6),
                sats_per_plane: parseInt(document.querySelector('[name="sats_per_plane"]')?.value || 11),
                altitude_km: parseFloat(document.querySelector('[name="altitude_km"]')?.value || 550),
                inclination_deg: parseFloat(document.querySelector('[name="inclination_deg"]')?.value || 53),
                raan_spacing: parseFloat(document.querySelector('[name="raan_spacing"]')?.value || 0),
                phase_offset: parseFloat(document.querySelector('[name="phase_offset"]')?.value || 0),
                pattern: document.querySelector('[name="constellation_pattern"]')?.value || 'delta',
                duration_h: parseFloat(document.querySelector('[name="duration_h"]')?.value || 2),
                step_s: parseFloat(document.querySelector('[name="step_s"]')?.value || 60),
                epoch: epochValue || getCurrentEpochIsoString()
            },
            live: liveData,
            fixed: {
                lat: parseFloat(document.querySelector('[name="fixed_sat_lat"]')?.value || 0),
                lon: parseFloat(document.querySelector('[name="fixed_sat_lon"]')?.value || 0),
                alt_km: parseFloat(document.querySelector('[name="fixed_sat_alt_km"]')?.value || 35786)
            },
            geo: {
                source: document.querySelector('input[name="geo_source"]:checked')?.value || 'manual',
                preset: document.querySelector('[name="geo_preset"]')?.value || 'india_insat',
                category: parseInt(document.querySelector('[name="geo_category"]')?.value || 100),
                max_sats: parseInt(document.querySelector('[name="max_geo_sats"]')?.value || 50),
                satellites: JSON.parse(document.getElementById('geo_satellites_json')?.value || '[]'),
                duration_h: parseFloat(document.querySelector('[name="geo_duration_h"]')?.value || 1),
                step_s: parseFloat(document.querySelector('[name="geo_step_s"]')?.value || 300),
                multibeam_enabled: document.getElementById('multibeam_enabled')?.checked || false,
                multibeam_bandwidth_mhz: parseFloat(document.querySelector('[name="multibeam_bandwidth_mhz"]')?.value || 500),
                freq_reuse_factor: parseInt(document.getElementById('freq_reuse_factor')?.value || 3),
                cinr_floor_db: parseFloat(document.getElementById('cinr_floor_db')?.value || '-5'),
                beams: JSON.parse(document.getElementById('multibeam_json')?.value || '[]')
            }
        },
        rf: {
            tx_power_dbw: parseFloat(document.querySelector('[name="tx_power_dbw"]')?.value || 40),
            max_gain_dbi: parseFloat(document.querySelector('[name="max_gain_dbi"]')?.value || 30),
            eirp_dbw: parseFloat(document.querySelector('[name="eirp_dbw"]')?.value || 50),
            rx_gain_dbi: parseFloat(document.querySelector('[name="rx_gain_dbi"]')?.value || 0),
            system_noise_temp_k: parseFloat(document.querySelector('[name="system_noise_temp_k"]')?.value || 290),
            bandwidth_mhz: (() => {
                const raw = document.querySelector('[name="bandwidth_mhz"]')?.value;
                const parsed = raw ? parseFloat(raw) : 10;
                return Number.isFinite(parsed) && parsed > 0 ? parsed : 10;
            })(),
            frequency_band: document.querySelector('[name="frequency_band"]')?.value || 'ku',
            frequency_ghz: parseFloat(document.querySelector('[name="frequency_ghz"]')?.value || 17.7),
            antenna_model: antennaModel,
            pointing_mode: document.querySelector('[name="pointing_mode"]')?.value || 'nadir',
            assignment_rule: document.querySelector('[name="assignment_rule"]')?.value || 'highest_elevation',
            max_steer_deg: parseFloat(document.querySelector('[name="max_steer_deg"]')?.value || 60),
            targets: typeof window.readEarthFixedTargets === 'function' ? window.readEarthFixedTargets() : [],
            beamwidth_deg: parseFloat(document.querySelector('[name="beamwidth_deg"]')?.value || 3),
            aperture_radius_wl: parseFloat(document.querySelector('[name="aperture_radius_wl"]')?.value || 10),
            // ITU-R S.672 parameters (ln_db and ellipticity_ratio)
            ln_db: parseFloat(document.querySelector('[name="ln_db"]')?.value || -20),
            ellipticity_ratio: parseFloat(document.querySelector('[name="ellipticity_ratio"]')?.value || 1.0),
            // Phased array parameters
            num_elements_x: parseInt(document.querySelector('[name="num_elements_x"]')?.value || 8),
            num_elements_y: parseInt(document.querySelector('[name="num_elements_y"]')?.value || 8),
            spacing_wl: parseFloat(document.querySelector('[name="spacing_wl"]')?.value || 0.5),
            element_exponent: parseFloat(document.querySelector('[name="element_exponent"]')?.value || 1.3),
            rf_schema_version: 2,
            clutter_mode: clutterSettings.mode,
            clutter_percentile: clutterSettings.percentile,
            // ITU-R P.618 atmospheric parameters
            atmospheric_mode: document.querySelector('[name="atmospheric_mode"]')?.value || 'disable',
            availability_percent: parseFloat(document.querySelector('[name="availability_percent"]')?.value || 99.0),
            // Additional losses
            additional_losses_db: (() => {
                const value = parseFloat(document.querySelector('[name="additional_losses_db"]')?.value);
                return Number.isFinite(value) ? value : 2.0;
            })(),
            polarization_loss_db: parseFloat(document.querySelector('[name="polarization_loss_db"]')?.value) || 0.0,
            digital_link: (document.querySelector('[name="compute_mcs"]')?.value || 'false') === 'true',
            mcs_selection: (() => {
                const input = document.querySelector('[name="mcs_selection"]');
                const original = savedRawOriginal(input);
                return original !== undefined ? original : (input?.value || 'fixed');
            })(),
            modulation: document.querySelector('[name="modulation"]')?.value || 'QPSK',
            code_rate: (() => {
                const raw = document.querySelector('[name="code_rate"]')?.value?.trim() || '';
                return raw === '' ? 1.0 : parseFloat(raw);
            })(),
            shannon_attenuation_factor: (() => {
                const input = document.querySelector('[name="shannon_attenuation_factor"]');
                return savedNumberOrRaw(input, 0.6);
            })(),
            overhead_percent: (() => {
                const input = document.querySelector('[name="overhead_percent"]');
                return savedNumberOrRaw(input, 0);
            })(),
            compute_pfd: (document.querySelector('[name="compute_pfd"]')?.value || 'true') !== 'false',
            pfd_limit_band: (() => {
                if (typeof updatePfdVisibility === 'function') {
                    updatePfdVisibility();
                }
                const raw = document.querySelector('[name="pfd_limit_band"]')?.value || 'none';
                if (typeof resolvePfdLimitBandSelection === 'function') {
                    return resolvePfdLimitBandSelection(raw).band;
                }
                return raw === 'none' ? null : raw;
            })(),
            pfd_ref_bw_hz: (() => {
                const raw = document.querySelector('[name="pfd_ref_bw_hz"]')?.value?.trim() || '';
                return (raw === '' ? 1.0 : parseFloat(raw)) * 1.0e6;
            })(),
            pfd_l0_dbw_m2: (() => {
                const raw = document.querySelector('[name="pfd_l0_dbw_m2"]')?.value?.trim() || '';
                return raw === '' ? null : parseFloat(raw);
            })(),
            pfd_l25_dbw_m2: (() => {
                const raw = document.querySelector('[name="pfd_l25_dbw_m2"]')?.value?.trim() || '';
                return raw === '' ? null : parseFloat(raw);
            })(),
        },
        analysis: {
            mode: analysisMode,
            point: {
                lat: parseFloat(document.querySelector('[name="point_lat"]')?.value || 0),
                lon: parseFloat(document.querySelector('[name="point_lon"]')?.value || 0),
                min_el: parseFloat(document.querySelector('[name="point_min_el"]')?.value || 10),
                recording_duration_h: parseFloat(document.querySelector('[name="point_recording_duration_h"]')?.value || 0.5)
            },
            coverage: {
                // Polygon-Based Coverage Prediction: area_of_interest_mode selects
                // between the legacy country/state fields below and the
                // polygons[] list (populated by polygon-drawing.js's hidden
                // coverage_polygons_json field — each entry is the metadata-only
                // shape from _polygon_entry_public(), including geojson_file, which
                // _do_save_project uses to copy the polygon's geometry file from the
                // user's Current folder into the saved project folder).
                area_of_interest_mode: document.querySelector('[name="area_of_interest_mode"]')?.value || 'country_preset',
                polygons: JSON.parse(document.getElementById('coverage_polygons_json')?.value || '[]'),
                lat: parseFloat(document.querySelector('[name="coverage_lat"]')?.value || 0),
                lon: parseFloat(document.querySelector('[name="coverage_lon"]')?.value || 0),
                preset_type: typeof window.getCoveragePresetType === 'function'
                    ? window.getCoveragePresetType()
                    : 'country',
                country_preset: document.getElementById('country_preset')?.value || '',
                state_preset: document.getElementById('state_preset')?.value || '',
                city_preset: document.getElementById('city_preset')?.value || 'india/bengaluru',
                coverage_preset_values: typeof window.getCoveragePresetValues === 'function'
                    ? window.getCoveragePresetValues()
                    : undefined,
                side_length_km: parseFloat(document.querySelector('[name="coverage_side_km"]')?.value || 500),
                granularity_km: parseFloat(document.querySelector('[name="grid_granularity_km"]')?.value || 25),
                min_el: parseFloat(document.querySelector('[name="coverage_min_el"]')?.value || 10),
                time_multiplier: parseFloat(document.querySelector('[name="time_multiplier"]')?.value || 18),
                refresh_sec: parseFloat(document.querySelector('[name="refresh_sec"]')?.value || 5),
                duration_h: parseFloat(document.querySelector('[name="coverage_duration_h"]')?.value || 2),
                step_s: parseFloat(document.querySelector('[name="coverage_step_s"]')?.value || 60),
                recording_duration_h: parseFloat(document.querySelector('[name="live_recording_duration_h"]')?.value || 0.5),
                // Multibeam params (also in constellation.geo for backward compat)
                multibeam_enabled: document.getElementById('multibeam_enabled')?.checked || false,
                multibeam_bandwidth_mhz: parseFloat(document.querySelector('[name="multibeam_bandwidth_mhz"]')?.value || 500),
                freq_reuse_factor: parseInt(document.getElementById('freq_reuse_factor')?.value || 3),
                cinr_floor_db: parseFloat(document.getElementById('cinr_floor_db')?.value || '-5'),
                beams: JSON.parse(document.getElementById('multibeam_json')?.value || '[]')
            },
            footprint: {
                rx_power_threshold_dbm: parseFloat(document.querySelector('[name="rx_power_threshold_dbm"]')?.value || -110),
                // Save always writes a threshold, so whether the user chose it has
                // to be recorded separately; load relies on this flag.
                rx_power_threshold_user_set: document.querySelector('[name="rx_power_threshold_dbm"]')?.dataset.userEdited === '1',
                duration_h: parseFloat(document.querySelector('[name="footprint_duration_h"]')?.value || 0.25),
                step_s: parseFloat(document.querySelector('[name="footprint_step_s"]')?.value || 30),
                recording_duration_h: parseFloat(document.querySelector('[name="footprint_recording_duration_h"]')?.value || 0.5)
            }
        }
    };
    if (customAntennaForSave) {
        data.rf.custom_antenna = customAntennaForSave;
    }
    return data;
}

function populateForm(data) {
    if (typeof window.clearGeoSatellites === 'function') {
        window.clearGeoSatellites();
    }
    if (typeof window.clearBeams === 'function') {
        window.clearBeams();
    }

    // Constellation mode
    const constMode = data.constellation?.mode || 'synthetic';
    const constRadio = document.querySelector(`input[name="const_mode"][value="${constMode}"]`);
    if (constRadio) {
        constRadio.checked = true;
        constRadio.dispatchEvent(new Event('change'));
    }

    // Synthetic params
    const synth = data.constellation?.synthetic || {};
    if (synth.num_planes !== undefined) document.querySelector('[name="num_planes"]').value = synth.num_planes;
    if (synth.sats_per_plane !== undefined) document.querySelector('[name="sats_per_plane"]').value = synth.sats_per_plane;
    if (synth.altitude_km !== undefined) document.querySelector('[name="altitude_km"]').value = synth.altitude_km;
    if (synth.inclination_deg !== undefined) document.querySelector('[name="inclination_deg"]').value = synth.inclination_deg;
    if (synth.raan_spacing !== undefined) document.querySelector('[name="raan_spacing"]').value = synth.raan_spacing;
    if (synth.phase_offset !== undefined) document.querySelector('[name="phase_offset"]').value = synth.phase_offset;
    if (synth.pattern !== undefined) {
        const patternSelect = document.querySelector('[name="constellation_pattern"]');
        if (patternSelect) {
            patternSelect.value = synth.pattern;
            patternSelect.dispatchEvent(new Event('change'));
        }
    }
    if (synth.duration_h !== undefined) document.querySelector('[name="duration_h"]').value = synth.duration_h;
    if (synth.step_s !== undefined) document.querySelector('[name="step_s"]').value = synth.step_s;
    if (synth.epoch !== undefined) {
        document.querySelector('[name="epoch"]').value = synth.epoch;
        syncEpochInputTitle();
    }

    // Live params
    const live = data.constellation?.live || {};
    if (live.source === undefined) live.source = 'category';
    const liveSourceSelect = document.getElementById('live_source_select');
    handleUnavailableLiveSourceV2(live);
    if (liveSourceSelect) {
        liveSourceSelect.value = ['category', 'tle_list', 'ids_names'].includes(live.source) ? live.source : 'category';
        liveSourceSelect.dispatchEvent(new Event('change', { bubbles: true }));
    }
    if (live.constellation !== undefined) {
        const liveSelect = document.querySelector('[name="live_constellation"]');
        if (liveSelect) {
            const wanted = String(live.constellation);
            const hasOption = Boolean(liveSelect.querySelector(`option[value="${CSS.escape(wanted)}"]`));
            if (hasOption) {
                liveSelect.value = wanted;
            } else {
                liveSelect.dataset.pendingValue = wanted;
            }
        }
    }
    if (live.tle_source !== undefined) document.querySelector('[name="tle_source"]').value = live.tle_source;
    if (live.max_sats !== undefined) document.querySelector('[name="max_sats"]').value = live.max_sats;
    if (live.polling_interval_s !== undefined) document.querySelector('[name="polling_interval_s"]').value = live.polling_interval_s;

    // Handle saved TLEs
    if (live.saved_tles && live.saved_tles.satellites && live.saved_tles.satellites.length > 0) {
        window.currentProjectTles = {...live.saved_tles, source: live.saved_tles.source || live.source || 'category'};
        restoreLiveSourceInput(window.currentProjectTles, window.currentProjectTles.source);
        if (typeof setCurrentProjectTlesForSource === 'function' && ['tle_list', 'ids_names'].includes(window.currentProjectTles.source)) {
            setCurrentProjectTlesForSource(window.currentProjectTles.source, window.currentProjectTles);
        }
        updateTleStatusDisplay(live.saved_tles);
    } else {
        window.currentProjectTles = null;
        hideTleStatusDisplay();
    }

    // Handle replay availability (coverage and/or footprint)
    if (data.replay_error) {
        window.replayInfo = null;
        showReplayError(data.replay_error);
    } else if (data.replay_available && data.replay_info) {
        window.replayInfo = data.replay_info;
        window.currentProjectName = data.project_name || data.name;
        showReplayOptions(data.replay_info);
    } else {
        window.replayInfo = null;
        hideReplayOptions();
    }

    // Handle footprint replay availability
    if (data.footprint_replay_available && data.footprint_replay_info) {
        window.footprintReplayInfo = data.footprint_replay_info;
        window.currentProjectName = data.project_name || data.name;
        showFootprintReplayOptions(data.footprint_replay_info);
    } else {
        window.footprintReplayInfo = null;
        hideFootprintReplayOptions();
    }

    // Fixed satellite params
    const fixed = data.constellation?.fixed || {};
    if (fixed.lat !== undefined) document.querySelector('[name="fixed_sat_lat"]').value = fixed.lat;
    if (fixed.lon !== undefined) document.querySelector('[name="fixed_sat_lon"]').value = fixed.lon;
    if (fixed.alt_km !== undefined) document.querySelector('[name="fixed_sat_alt_km"]').value = fixed.alt_km;

    // GEO satellite params
    const geo = data.constellation?.geo || {};
    if (geo.source !== undefined) {
        const geoSourceRadio = document.querySelector(`input[name="geo_source"][value="${geo.source}"]`);
        if (geoSourceRadio) {
            geoSourceRadio.checked = true;
            geoSourceRadio.dispatchEvent(new Event('change'));
        }
    }
    if (geo.preset !== undefined) {
        const presetSelect = document.querySelector('[name="geo_preset"]');
        if (presetSelect) presetSelect.value = geo.preset;
    }
    if (geo.category !== undefined) {
        const catSelect = document.querySelector('[name="geo_category"]');
        if (catSelect) catSelect.value = geo.category;
    }
    if (geo.max_sats !== undefined) {
        const maxSatsInput = document.querySelector('[name="max_geo_sats"]');
        if (maxSatsInput) maxSatsInput.value = geo.max_sats;
    }
    if (Array.isArray(geo.satellites) && geo.satellites.length > 0 && typeof window.setGeoSatellites === 'function') {
        // Replace the list in one step (one render). Every satellite loads, even
        // above the 1,000 cap or with duplicate names; Run then says what to fix.
        window.setGeoSatellites(geo.satellites.map(sat => ({
            name: sat.name || '',
            lon: sat.lon || 0,
            inc: sat.inc || 0,
        })));
    }
    if (geo.duration_h !== undefined) {
        const durInput = document.querySelector('[name="geo_duration_h"]');
        if (durInput) durInput.value = geo.duration_h;
    }
    if (geo.step_s !== undefined) {
        const stepInput = document.querySelector('[name="geo_step_s"]');
        if (stepInput) stepInput.value = geo.step_s;
    }

    // The saved Coverage analysis settings. Declared here, before their first
    // use just below: declared further down (with the rest of the Coverage
    // fields) they were read before initialization, and every project without
    // constellation.geo.multibeam_enabled (any imported CLI config) failed to load.
    const cov = data.analysis?.coverage || {};

    // Multibeam CINR restoration — check constellation.geo first (GUI saves), then analysis.coverage (CLI configs)
    const multibeamSrc = (geo.multibeam_enabled !== undefined) ? geo : (cov || {});
    if (multibeamSrc.multibeam_enabled !== undefined) {
        const cb = document.getElementById('multibeam_enabled');
        if (typeof window.setMultibeamMode === 'function') {
            window.setMultibeamMode(!!multibeamSrc.multibeam_enabled);
        } else if (cb) {
            cb.checked = multibeamSrc.multibeam_enabled;
            const single = document.getElementById('multibeam_single');
            if (single) single.checked = !multibeamSrc.multibeam_enabled;
            const cfg = document.getElementById('multibeam-config');
            if (cfg) cfg.style.display = multibeamSrc.multibeam_enabled ? '' : 'none';
        }
    }
    if (multibeamSrc.multibeam_bandwidth_mhz !== undefined) {
        const bwInput = document.querySelector('[name="multibeam_bandwidth_mhz"]');
        if (bwInput) bwInput.value = multibeamSrc.multibeam_bandwidth_mhz;
    }
    if (multibeamSrc.freq_reuse_factor !== undefined) {
        const frSelect = document.getElementById('freq_reuse_factor');
        if (frSelect) frSelect.value = multibeamSrc.freq_reuse_factor;
    }
    if (multibeamSrc.cinr_floor_db !== undefined) {
        const cinrFloorInput = document.getElementById('cinr_floor_db');
        if (cinrFloorInput) cinrFloorInput.value = multibeamSrc.cinr_floor_db;
    }
    if (Array.isArray(multibeamSrc.beams) && multibeamSrc.beams.length > 0 && typeof window.setBeams === 'function') {
        // One step, one render. addBeam() stopped silently at 100; setBeams
        // keeps the saved list as it is.
        window.setBeams(multibeamSrc.beams.map(beam => ({
            label: beam.label || '',
            target_lat: beam.target_lat || 0,
            target_lon: beam.target_lon || 0,
            freq_group: beam.freq_group || 1,
        })));
    }

    // RF params
    const rf = data.rf || {};
    const computeMcsInput = document.querySelector('[name="compute_mcs"]');
    if (computeMcsInput) computeMcsInput.value = rf.digital_link === true ? 'true' : 'false';
    // Handle new TX Power + Max Gain format
    if (rf.tx_power_dbw !== undefined) {
        document.querySelector('[name="tx_power_dbw"]').value = rf.tx_power_dbw;
    }
    if (rf.max_gain_dbi !== undefined) {
        document.querySelector('[name="max_gain_dbi"]').value = rf.max_gain_dbi;
    }

    const modulationInput = document.querySelector('[name="modulation"]');
    if (modulationInput) modulationInput.value = rf.modulation || 'QPSK';

    const selectionInput = document.querySelector('[name="mcs_selection"]');
    if (selectionInput) {
        const savedSelection = rf.mcs_selection;
        const absent = savedSelection === undefined || savedSelection === null
            || savedSelection === '' || savedSelection === 'null';
        // Exact match only (no case folding, no String() coercion of arrays).
        const valid = absent || savedSelection === 'fixed' || savedSelection === 'auto';
        selectionInput.value = absent ? 'fixed' : (valid ? savedSelection : '');
        if (valid) clearSavedRaw(selectionInput);
        else retainSavedRaw(selectionInput, savedSelection);
    }

    const codeRateInput = document.querySelector('[name="code_rate"]');
    if (codeRateInput) {
        const savedRate = Number(rf.code_rate);
        const matchingOption = Number.isFinite(savedRate)
            ? Array.from(codeRateInput.options).find(option => (
                Math.abs(Number(option.value) - savedRate) < 1.0e-9
            ))
            : null;
        codeRateInput.value = matchingOption ? matchingOption.value : '1';
    }

    const populateSavedNumber = (input, saved, fallbackText) => {
        if (!input) return;
        if (saved === undefined || saved === null || saved === '') {
            input.value = fallbackText;
            clearSavedRaw(input);
            return;
        }
        if (typeof saved === 'number' && Number.isFinite(saved)) {
            input.value = String(saved);
            clearSavedRaw(input);
            return;
        }
        // Anything else (a string, a non-finite number, an array, an object or a
        // Boolean) is retained verbatim, so Save does not change its value or type
        // (review R11-U1).  The control shows the number the parser reads from it,
        // and stays empty when the parser rejects it; the run uses the same rule.
        retainSavedRaw(input, saved);
        const number = savedRawNumber(savedRawOriginal(input), Number(fallbackText));
        input.value = Number.isFinite(number) ? String(number) : '';
    };
    populateSavedNumber(
        document.querySelector('[name="shannon_attenuation_factor"]'),
        rf.shannon_attenuation_factor,
        '0.6',
    );
    populateSavedNumber(document.querySelector('[name="overhead_percent"]'), rf.overhead_percent, '0');

    if (typeof updateDigitalLinkVisibility === 'function') {
        updateDigitalLinkVisibility({resetValues: false});
    }

    if (rf.compute_pfd !== undefined) {
        const computePfdInput = document.querySelector('[name="compute_pfd"]');
        if (computePfdInput) computePfdInput.value = rf.compute_pfd === false ? 'false' : 'true';
    }
    if (rf.pfd_limit_band !== undefined) {
        const bandInput = document.querySelector('[name="pfd_limit_band"]');
        if (bandInput) {
            bandInput.value = rf.pfd_limit_band === 'custom' || !rf.pfd_limit_band ? 'custom' : 'auto';
        }
    }
    if (rf.pfd_ref_bw_hz !== undefined) {
        const refInput = document.querySelector('[name="pfd_ref_bw_hz"]');
        if (refInput) refInput.value = rf.pfd_ref_bw_hz == null ? '1' : rf.pfd_ref_bw_hz / 1.0e6;
    }
    if (rf.pfd_l0_dbw_m2 !== undefined) {
        const l0Input = document.querySelector('[name="pfd_l0_dbw_m2"]');
        if (l0Input) l0Input.value = rf.pfd_l0_dbw_m2 == null ? '' : rf.pfd_l0_dbw_m2;
    }
    if (rf.pfd_l25_dbw_m2 !== undefined) {
        const l25Input = document.querySelector('[name="pfd_l25_dbw_m2"]');
        if (l25Input) l25Input.value = rf.pfd_l25_dbw_m2 == null ? '' : rf.pfd_l25_dbw_m2;
    }
    if (typeof updatePfdVisibility === 'function') {
        updatePfdVisibility();
    }
    // Backward compatibility: if only eirp_dbw is present (old format), derive tx_power
    if (rf.eirp_dbw !== undefined && rf.tx_power_dbw === undefined) {
        // Old format with eirp only - assume default max_gain=30 if not stored
        const maxGain = rf.max_gain_dbi !== undefined ? rf.max_gain_dbi : 30;
        document.querySelector('[name="tx_power_dbw"]').value = rf.eirp_dbw - maxGain;
        document.querySelector('[name="max_gain_dbi"]').value = maxGain;
    }
    // Trigger EIRP recalculation (if updateEirp is available)
    if (typeof updateEirp === 'function') {
        updateEirp();
    } else {
        // Fallback: manually set EIRP
        const txPower = parseFloat(document.querySelector('[name="tx_power_dbw"]').value) || 0;
        const maxGain = parseFloat(document.querySelector('[name="max_gain_dbi"]').value) || 0;
        document.querySelector('[name="eirp_dbw"]').value = (txPower + maxGain).toFixed(1);
    }
    if (rf.rx_gain_dbi !== undefined) document.querySelector('[name="rx_gain_dbi"]').value = rf.rx_gain_dbi;
    if (rf.system_noise_temp_k !== undefined) document.querySelector('[name="system_noise_temp_k"]').value = rf.system_noise_temp_k;
    if (rf.bandwidth_mhz !== undefined && rf.bandwidth_mhz !== null) {
        document.querySelector('[name="bandwidth_mhz"]').value = rf.bandwidth_mhz;
    } else if (rf.bandwidth_hz !== undefined && rf.bandwidth_hz !== null) {
        document.querySelector('[name="bandwidth_mhz"]').value = rf.bandwidth_hz / 1e6;
    }
    if (rf.frequency_band !== undefined) document.querySelector('[name="frequency_band"]').value = rf.frequency_band;
    if (rf.frequency_ghz !== undefined) document.querySelector('[name="frequency_ghz"]').value = rf.frequency_ghz;
    if (rf.antenna_model !== undefined) {
        document.querySelector('[name="antenna_model"]').value = rf.antenna_model;
        document.getElementById('antenna_model').dispatchEvent(new Event('change'));
    }
    // Drop a file chosen earlier but never uploaded: the Pattern File name
    // below shows the opened project's pattern, so Upload must not send that
    // earlier file. (Setting value does not fire 'change'.)
    const customPatternInput = document.getElementById('custom_pattern_file');
    if (customPatternInput) customPatternInput.value = '';
    if (rf.antenna_model === 'custom' && rf.custom_antenna && rf.custom_antenna.enabled === true) {
        window.customAntennaData = rf.custom_antenna;
        window.customAntennaPatternId = null;
        if (typeof renderCustomAntennaUploadStatus === 'function') {
            renderCustomAntennaUploadStatus('Custom pattern loaded from project.');
        }
        if (typeof window.setCustomPatternLoadedName === 'function') {
            window.setCustomPatternLoadedName(rf.custom_antenna_filename || rf.custom_antenna.filename || null);
        }
        if (typeof updateAntennaModelFields === 'function') {
            updateAntennaModelFields('custom');
        }
    } else {
        window.customAntennaData = null;
        window.customAntennaPatternId = null;
        if (typeof window.setCustomPatternLoadedName === 'function') {
            window.setCustomPatternLoadedName(null);
        }
        if (typeof updateAntennaModelFields === 'function') {
            updateAntennaModelFields(rf.antenna_model || 'gaussian');
        }
    }
    if (rf.beamwidth_deg !== undefined) document.querySelector('[name="beamwidth_deg"]').value = rf.beamwidth_deg;
    let pointingMode = rf.pointing_mode;
    if (pointingMode === undefined && rf.antenna_pointing !== undefined) {
        const legacyPointing = String(rf.antenna_pointing).trim().toLowerCase();
        pointingMode = ['targeted', 'earth-fixed', 'earth_fixed'].includes(legacyPointing) ? 'earth_fixed' : 'nadir';
    }
    document.querySelector('[name="pointing_mode"]').value = pointingMode || 'nadir';
    if (rf.assignment_rule !== undefined) document.querySelector('[name="assignment_rule"]').value = rf.assignment_rule;
    if (rf.max_steer_deg !== undefined) document.querySelector('[name="max_steer_deg"]').value = rf.max_steer_deg;
    if (typeof window.setEarthFixedTargets === 'function') {
        let targets = rf.targets;
        if (!Array.isArray(targets) && rf.targets_json) {
            try { targets = JSON.parse(rf.targets_json); } catch (error) { targets = []; }
        }
        // The loaded project starts its own target ID ledger.
        if (typeof window.resetEarthFixedTargetIdLedger === 'function') {
            window.resetEarthFixedTargetIdLedger();
        }
        window.setEarthFixedTargets(targets || []);
    }
    // Earth-fixed uses the Analysis tab min elevation (issue #131). Older
    // project files may hold rf.min_elevation_deg / rf.min_elevation_user_set;
    // they are ignored on load.
    window.updateEarthFixedControls?.();
    if (rf.aperture_radius_wl !== undefined) document.querySelector('[name="aperture_radius_wl"]').value = rf.aperture_radius_wl;
    // ITU-R S.672 parameters
    if (rf.ln_db !== undefined) document.querySelector('[name="ln_db"]').value = rf.ln_db;
    if (typeof updateS672SidelobeHint === 'function') updateS672SidelobeHint();
    if (rf.ellipticity_ratio !== undefined) document.querySelector('[name="ellipticity_ratio"]').value = rf.ellipticity_ratio;
    // Phased array parameters
    if (rf.num_elements_x !== undefined) document.querySelector('[name="num_elements_x"]').value = rf.num_elements_x;
    if (rf.num_elements_y !== undefined) document.querySelector('[name="num_elements_y"]').value = rf.num_elements_y;
    if (rf.spacing_wl !== undefined) document.querySelector('[name="spacing_wl"]').value = rf.spacing_wl;
    if (rf.element_exponent !== undefined) document.querySelector('[name="element_exponent"]').value = rf.element_exponent;
    if (rf.clutter_mode !== undefined) {
        clutterSettings.mode = data.clutter?.mode ?? rf.clutter_mode;
        clutterSettings.percentile = data.clutter?.percentile ?? rf.clutter_percentile ?? 50;
        document.querySelector('[name="clutter_mode"]').value = clutterSettings.mode;
        document.querySelector('[name="clutter_percentile"]').value = clutterSettings.percentile;
        document.getElementById('clutter_mode')?.dispatchEvent(new Event('change'));
    }
    // ITU-R P.618 atmospheric loss. Was never restored at all -- loading a
    // project with Atmospheric Loss disabled left whatever value the SELECT
    // already had from an earlier run in the same page session, silently
    // mismatching the saved config (and whatever the loaded project's
    // simulation results actually used).
    if (rf.atmospheric_mode !== undefined) {
        document.querySelector('[name="atmospheric_mode"]').value = rf.atmospheric_mode;
        // Dispatch change to show/hide the availability_percent field to match.
        document.getElementById('atmospheric_mode')?.dispatchEvent(new Event('change'));
    }
    if (rf.availability_percent !== undefined) {
        const availInput = document.querySelector('[name="availability_percent"]');
        if (availInput) availInput.value = rf.availability_percent;
    }
    // Additional losses
    if (rf.additional_losses_db !== undefined) document.querySelector('[name="additional_losses_db"]').value = rf.additional_losses_db;
    if (rf.polarization_loss_db !== undefined) document.querySelector('[name="polarization_loss_db"]').value = rf.polarization_loss_db;

    // Analysis mode
    const analysisMode = data.analysis?.mode || 'point';
    const analysisRadio = document.querySelector(`input[name="analysis_mode"][value="${analysisMode}"]`);
    if (analysisRadio) {
        analysisRadio.checked = true;
        analysisRadio.dispatchEvent(new Event('change'));
    }

    // Point params
    const point = data.analysis?.point || {};
    if (point.lat !== undefined) document.querySelector('[name="point_lat"]').value = point.lat;
    if (point.lon !== undefined) document.querySelector('[name="point_lon"]').value = point.lon;
    if (point.min_el !== undefined) document.querySelector('[name="point_min_el"]').value = point.min_el;
    if (point.recording_duration_h !== undefined) document.querySelector('[name="point_recording_duration_h"]').value = point.recording_duration_h;

    // Coverage params (cov, declared above)

    // Polygon-Based Coverage Prediction: restore Area of Interest mode and the
    // Polygon List display. Note: this only restores list metadata (name,
    // source, area, granularity) from the saved project — the polygons here
    // reference geojson files in THIS project's folder, not the session's
    // Current folder, so re-entering the draw/edit panel on a loaded polygon
    // isn't wired up yet (see polygon-drawing.js's loadFromProjectMetadata).
    const savedPresetType = cov.preset_type || data.preset_type || 'country';
    const aoiMode = cov.area_of_interest_mode === 'polygon'
        ? 'polygon'
        : (savedPresetType === 'city' ? 'city_preset' : 'country_preset');
    if (typeof window.selectCoverageAreaMode === 'function') {
        window.selectCoverageAreaMode(aoiMode);
    }
    if (Array.isArray(cov.polygons) && window.PolygonDrawing) {
        window.PolygonDrawing.loadFromProjectMetadata(cov.polygons);
    }

    if (cov.lat !== undefined) document.querySelector('[name="coverage_lat"]').value = cov.lat;
    if (cov.lon !== undefined) document.querySelector('[name="coverage_lon"]').value = cov.lon;
    // Restore saved country/state. Prefer top-level keys if present in project config.
    const presetType = savedPresetType;
    if (typeof window.updateCoveragePresetTypeVisibility === 'function') {
        window.updateCoveragePresetTypeVisibility();
    }
    const cityEl = document.getElementById('city_preset');
    const savedCity = data.city || cov.city_preset || 'india/bengaluru';
    if (presetType === 'city' && cityEl) {
        cityEl.value = savedCity;
        cityEl.dispatchEvent(new Event('change'));
        if (typeof window.syncCityPresetPickerFromSelect === 'function') {
            window.syncCityPresetPickerFromSelect(cityEl);
        }
    }
    const savedCountry = data.country || cov.country_preset || '';
    const savedState = data.state || cov.state_preset || '';
    const countryEl = document.getElementById('country_preset');
    const stateEl = document.getElementById('state_preset');
    // Change events fired while restoring a project carry fromProjectLoad so
    // the preset handlers (form-manager.js) skip their async default-granularity
    // update; it would land after the saved granularity below and replace it.
    const projectLoadChange = () => {
        const ev = new Event('change');
        ev.fromProjectLoad = true;
        return ev;
    };
    if (savedCountry) {
        countryEl.value = savedCountry;
        // Dispatch change to populate state list asynchronously
        countryEl.dispatchEvent(projectLoadChange());

        if (savedState) {
            // Poll for the state options to be populated, then set the saved value.
            let tries = 0;
            const maxTries = 30;
            const tid = setInterval(() => {
                tries += 1;
                if (Array.from(stateEl.options).some(o => o.value === String(savedState))) {
                    stateEl.value = String(savedState);
                    clearInterval(tid);
                    return;
                }
            }, 150);
        }
    } 
    else if (cov.country_preset !== undefined) {
        // Old projects saved with the removed "Custom Area" option (empty value)
        // fall back to the first country preset.
        countryEl.selectedIndex = 0;
        countryEl.dispatchEvent(projectLoadChange());
    }
    if (cov.state_preset !== undefined) {
        // If no country preset but state preset exists, set state directly (some old projects)
        document.getElementById('state_preset').value = cov.state_preset;
        document.getElementById('state_preset').dispatchEvent(projectLoadChange());
    }
    if (cov.side_length_km !== undefined) {
        document.querySelector('[name="coverage_side_km"]').value = cov.side_length_km;
    } else if (cov.radius_km !== undefined) {
        // Backward compatibility: old projects stored half-width as "radius"
        document.querySelector('[name="coverage_side_km"]').value = cov.radius_km * 2;
    }
    if (cov.state_preset !== undefined) {
        document.getElementById('state_preset').value = cov.state_preset;
    }
    if (cov.granularity_km !== undefined) document.querySelector('[name="grid_granularity_km"]').value = cov.granularity_km;
    if (cov.min_el !== undefined) document.querySelector('[name="coverage_min_el"]').value = cov.min_el;
    if (typeof window.setCoveragePresetValues === 'function') {
        window.setCoveragePresetValues(cov.coverage_preset_values, presetType);
    }
    if (cov.time_multiplier !== undefined) document.querySelector('[name="time_multiplier"]').value = cov.time_multiplier;
    if (cov.refresh_sec !== undefined) document.querySelector('[name="refresh_sec"]').value = cov.refresh_sec;
    if (cov.duration_h !== undefined) document.querySelector('[name="coverage_duration_h"]').value = cov.duration_h;
    if (cov.step_s !== undefined) document.querySelector('[name="coverage_step_s"]').value = cov.step_s;
    if (cov.recording_duration_h !== undefined) document.querySelector('[name="live_recording_duration_h"]').value = cov.recording_duration_h;

    // Footprint params
    const fp = data.analysis?.footprint || {};
    if (fp.rx_power_threshold_dbm !== undefined) {
        const thresholdEl = document.querySelector('[name="rx_power_threshold_dbm"]');
        if (thresholdEl) {
            thresholdEl.value = fp.rx_power_threshold_dbm;
            // Explicit only if the user chose it. Projects saved before the flag
            // existed: the two automatic defaults (-110, -115) are treated as
            // defaults so they follow the mode; any other value was typed.
            const savedValue = Number(fp.rx_power_threshold_dbm);
            const userSet = fp.rx_power_threshold_user_set !== undefined
                ? fp.rx_power_threshold_user_set === true
                : !(savedValue === -110 || savedValue === -115);
            if (userSet) {
                thresholdEl.dataset.userEdited = '1';
            } else {
                delete thresholdEl.dataset.userEdited;
                if (typeof updateFootprintThresholdDefault === 'function') {
                    updateFootprintThresholdDefault();
                }
            }
        }
    }
    if (fp.duration_h !== undefined) {
        const durEl = document.querySelector('[name="footprint_duration_h"]');
        if (durEl) durEl.value = fp.duration_h;
    }
    if (fp.step_s !== undefined) {
        const stepEl = document.querySelector('[name="footprint_step_s"]');
        if (stepEl) stepEl.value = fp.step_s;
    }
    if (fp.recording_duration_h !== undefined) {
        const recDurEl = document.querySelector('[name="footprint_recording_duration_h"]');
        if (recDurEl) recDurEl.value = fp.recording_duration_h;
    }

    // Re-sync the earth-fixed min elevation now that the analysis mode and the
    // Point/Coverage min elevation are restored (a no-op when the user set it).
    window.updateEarthFixedControls?.();

    updateModeSummary();
    // Update footprint warnings if function exists
    if (typeof updateFootprintWarnings === 'function') {
        updateFootprintWarnings();
    }
}

// =============== Project Management State ===============
let currentProjectName = null;
let savedFormState = null;
let projectList = [];
let isSaving = false;
let isDeleting = false;

// =============== Confirmation Modal ===============

/**
 * Show a themed confirmation dialog (replaces native confirm())
 * @param {string} title - Dialog title
 * @param {string} message - Dialog message
 * @param {string} okLabel - OK button label
 * @param {string} cancelLabel - Cancel button label
 * @param {boolean} destructive - Use red/destructive style for OK button
 * @returns {Promise<boolean>} true if confirmed, false if cancelled
 */
function showConfirm(title, message, okLabel = 'OK', cancelLabel = 'Cancel', destructive = false) {
    const overlay = document.getElementById('confirmOverlay');
    // Re-entry guard: if modal already visible, reject immediately
    if (overlay.classList.contains('show')) return Promise.resolve(false);

    const titleEl = document.getElementById('confirmTitle');
    const messageEl = document.getElementById('confirmMessage');
    const okBtn = document.getElementById('confirmOk');
    const cancelBtn = document.getElementById('confirmCancel');

    titleEl.textContent = title;
    messageEl.textContent = message;
    okBtn.textContent = okLabel;
    cancelBtn.textContent = cancelLabel;

    if (destructive) {
        okBtn.classList.add('destructive');
    } else {
        okBtn.classList.remove('destructive');
    }

    overlay.classList.add('show');
    cancelBtn.focus();

    return new Promise(resolve => {
        function cleanup() {
            overlay.classList.remove('show');
            okBtn.removeEventListener('click', onOk);
            cancelBtn.removeEventListener('click', onCancel);
            overlay.removeEventListener('click', onOverlay);
            document.removeEventListener('keydown', onKey);
        }
        function onOk() { cleanup(); resolve(true); }
        function onCancel() { cleanup(); resolve(false); }
        function onOverlay(e) {
            if (e.target === overlay) { cleanup(); resolve(false); }
        }
        function onKey(e) {
            if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); cleanup(); resolve(false); }
            if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); cleanup(); resolve(true); }
        }

        okBtn.addEventListener('click', onOk);
        cancelBtn.addEventListener('click', onCancel);
        overlay.addEventListener('click', onOverlay);
        document.addEventListener('keydown', onKey);
    });
}

// =============== Save Progress Overlay ===============

function showSaveOverlay(message) {
    const overlay = document.getElementById('saveOverlay');
    const text = document.getElementById('saveText');
    const progress = document.getElementById('saveProgress');
    if (overlay && text) {
        text.textContent = message || 'Saving project...';
        overlay.classList.add('show');
    }
    // Clear previous progress messages
    if (progress) {
        progress.innerHTML = '';
    }
}

function hideSaveOverlay() {
    const overlay = document.getElementById('saveOverlay');
    if (overlay) {
        overlay.classList.remove('show');
    }
}

function updateSaveProgress(messages) {
    const progressEl = document.getElementById('saveProgress');
    const textEl = document.getElementById('saveText');
    if (!progressEl || !messages || messages.length === 0) return;

    // Update progress message list. textContent, not innerHTML: messages
    // include server text built from the user's own input (review 156-G).
    progressEl.replaceChildren(...messages.map(m => {
        const row = document.createElement('div');
        row.className = 'save-progress-msg';
        row.textContent = m;
        return row;
    }));

    // Update main text with latest message
    if (textEl && messages.length > 0) {
        textEl.textContent = messages[messages.length - 1];
    }

    // Auto-scroll to bottom
    progressEl.scrollTop = progressEl.scrollHeight;
}

function pollSaveProgress(projectName) {
    fetch('/save_progress')
        .then(r => r.json())
        .then(data => {
            // Update progress messages
            if (data.messages && data.messages.length > 0) {
                updateSaveProgress(data.messages);
            }

            if (data.complete) {
                if (data.success && data.result) {
                    handleSaveSuccess(data.result, projectName);
                } else {
                    handleSaveError(data.error || 'Save failed');
                }
            } else {
                // Continue polling
                setTimeout(() => pollSaveProgress(projectName), 200);
            }
        })
        .catch(err => {
            console.error('[ProjectManager] Poll error:', err);
            handleSaveError('Connection error: ' + err.message);
        });
}

function handleSaveSuccess(result, projectName) {
    currentProjectName = projectName;
    savedFormState = JSON.stringify(collectFormData());
    updateProjectDisplay();
    // Save warnings (e.g. the Custom Antenna pattern file was not saved) must
    // outlive the progress overlay, which closes right here: keep them on
    // screen, as Open does for its load notices (review 156-G).
    const saveWarnings = (result && Array.isArray(result.warnings)) ? result.warnings.filter(Boolean) : [];
    if (saveWarnings.length > 0) {
        showProjectMessage('Saved: ' + projectName + ' — ' + saveWarnings.join(' — '), true, true);
    } else {
        showProjectMessage('Saved');
    }
    refreshProjectList();
    if (typeof window.refreshProjectManagerPanel === 'function') {
        window.refreshProjectManagerPanel();
    }
    document.getElementById('saveInputWrapper').classList.remove('show');

    // Clean up
    hideSaveOverlay();
    window.removeEventListener('beforeunload', beforeUnloadHandler);
    isSaving = false;
    const saveBtn = document.getElementById('saveConfirmBtn');
    if (saveBtn) saveBtn.disabled = false;
}

function handleSaveError(errorMessage) {
    showProjectMessage(errorMessage || 'Save failed', true);

    // Clean up
    hideSaveOverlay();
    window.removeEventListener('beforeunload', beforeUnloadHandler);
    isSaving = false;
    const saveBtn = document.getElementById('saveConfirmBtn');
    if (saveBtn) saveBtn.disabled = false;
}

function beforeUnloadHandler(e) {
    e.preventDefault();
    e.returnValue = 'Save in progress. Are you sure you want to leave?';
    return e.returnValue;
}

function dismissProjectMessage(msgEl, force = false) {
    if (!force && msgEl.classList.contains('persistent')) return;

    msgEl.className = 'project-message';
    msgEl.textContent = '';

    if (msgEl._hideTimer) {
        clearTimeout(msgEl._hideTimer);
        msgEl._hideTimer = null;
    }
}

function importResultMessageArgs(data) {
    const conversionNotice = data.rf_conversion_notice || '';
    const suffix = conversionNotice ? ` ${conversionNotice}` : '';
    if (data.custom_antenna_message) {
        return [data.custom_antenna_message + suffix, true, true, false];
    }
    return [
        'Project imported. Run simulation to generate results.' + suffix,
        false,
        Boolean(conversionNotice),
        Boolean(conversionNotice),
    ];
}

function showProjectMessage(message, isError = false, persistent = false, isInformation = false) {
    const msgEl = document.getElementById('projectMessage');
    msgEl.textContent = message;

    // Show message with proper class
    msgEl.className = 'project-message show ' + (isInformation ? 'info' : (isError ? 'error' : 'success'));

    // Remove persistent class first
    msgEl.classList.remove('persistent');

    // Clear old timer
    if (msgEl._hideTimer) {
        clearTimeout(msgEl._hideTimer);
    }

    // Keep only truly persistent messages
    if (persistent) {
        msgEl.classList.add('persistent');
        const closeButton = document.createElement('button');
        closeButton.type = 'button';
        closeButton.className = 'project-message-close';
        closeButton.textContent = '×';
        closeButton.setAttribute('aria-label', 'Close message');
        closeButton.addEventListener('click', () => {
            dismissProjectMessage(msgEl, true);
        });
        msgEl.appendChild(closeButton);
        return;
    }

    // Hide message after 8 seconds
    msgEl._hideTimer = setTimeout(() => {
        msgEl.className = 'project-message';
        msgEl.textContent = '';
        msgEl._hideTimer = null;
    }, 5000);
}


// Hide message when typing again
document.getElementById('projectNameInput').addEventListener('input', () => {
    const msgEl = document.getElementById('projectMessage');

    if (!msgEl) return;

    dismissProjectMessage(msgEl);
});

function updateProjectDisplay() {
    const nameEl = document.getElementById('projectDisplayName');
    const unsavedEl = document.getElementById('projectUnsavedIndicator');

    nameEl.textContent = currentProjectName || 'Unsaved';

    // Check if form has changed since last save/load
    const currentState = JSON.stringify(collectFormData());
    const isModified = savedFormState && currentState !== savedFormState;
    unsavedEl.textContent = isModified ? '[modified]' : '';
}

function refreshProjectList() {
    fetch('/list_projects')
        .then(r => r.json())
        .then(data => {
            projectList = data.projects || [];
            updateProjectDropdown();
        })
        .catch(err => console.error('Failed to load projects:', err));
}

function updateProjectDropdown() {
    const dropdown = document.getElementById('projectDropdown');
    if (projectList.length === 0) {
        dropdown.innerHTML = '<div class="project-dropdown-empty">No saved projects</div>';
    } else {
        dropdown.innerHTML = projectList.map(p =>
            `<div class="project-dropdown-item" data-filename="${p.filename}" data-name="${p.name}">
                <span class="project-item-name">${p.name}</span>
                <button type="button" class="project-delete-btn" title="Delete project">
                    <svg viewBox="0 0 24 24"><path d="M6 19c0 1.1.9 2 2 2h8c1.1 0 2-.9 2-2V7H6v12zM19 4h-3.5l-1-1h-5l-1 1H5v2h14V4z"/></svg>
                </button>
            </div>`
        ).join('');

        // Add click handlers for loading
        dropdown.querySelectorAll('.project-item-name').forEach(nameEl => {
            nameEl.addEventListener('click', (e) => {
                const item = e.target.closest('.project-dropdown-item');
                loadProject(item.dataset.filename);
                dropdown.classList.remove('show');
            });
        });

        // Add click handlers for delete buttons
        dropdown.querySelectorAll('.project-delete-btn').forEach(btn => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                const item = e.target.closest('.project-dropdown-item');
                deleteProject(item.dataset.filename, item.dataset.name);
            });
        });
    }
}

function loadProject(filename) {
    console.log('[ProjectManager] Loading project:', filename);
    // Reuse the save progress overlay while opening a project
    if (typeof showSaveOverlay === 'function') {
        showSaveOverlay('Loading project...');
    }

    return fetch('/load_project/' + encodeURIComponent(filename))
        .then(async r => {
            const data = await r.json();
            if (!r.ok) throw new Error(data.error || 'Project could not be loaded');
            return data;
        })
        .then(data => {
            console.log('[ProjectManager] Loaded data:', data);
            console.log('[ProjectManager] replay_available:', data.replay_available);
            console.log('[ProjectManager] replay_info:', data.replay_info);
            forgetCurrentRun();
            populateForm(data);
            currentProjectName = data.name || filename;
            savedFormState = JSON.stringify(collectFormData());
            document.getElementById('projectNameInput').value = currentProjectName;
            updateProjectDisplay();
            // V2-12 (2026-08-10): surface a non-blocking warning when one or
            // more polygons couldn't be restored (missing/unreadable
            // geometry file) — the polygon list itself also visually flags
            // the affected entries (see polygon-drawing.js), this makes the
            // problem visible even without looking closely at that list.
            const loadNotices = [
                data.polygon_restore_warning,
                data.custom_antenna_restore_warning,
                data.rf_conversion_notice,
            ].filter(Boolean);
            if (loadNotices.length > 0) {
                const hasRestoreWarning = Boolean(
                    data.polygon_restore_warning || data.custom_antenna_restore_warning,
                );
                showProjectMessage(
                    'Loaded: ' + currentProjectName + ' — ' + loadNotices.join(' — '),
                    hasRestoreWarning,
                    true,
                    !hasRestoreWarning,
                );
            } else {
                showProjectMessage('Loaded: ' + currentProjectName);
            }
        })
        .catch(err => {
            console.error('[ProjectManager] Load error:', err);
            showProjectMessage(err.message || 'Load failed', true);
        })
        .finally(() => {
            if (typeof hideSaveOverlay === 'function') {
                hideSaveOverlay();
            }
        });
}

/**
 * Delete a project and any associated project files.
 * @param {string} filename - Project filename
 * @param {string} displayName - Display name for confirmation dialog
 */
async function deleteProject(filename, displayName) {
    // Prevent operations while saving or already deleting
    if (isSaving || isDeleting) {
        console.log('[ProjectManager] Operation in progress, ignoring delete');
        return;
    }

    isDeleting = true;

    // Show confirmation dialog
    const confirmed = await showConfirm(
        'Delete Project',
        `Delete "${displayName}"? This will also delete any associated project files.`,
        'Delete', 'Cancel', true
    );
    if (!confirmed) {
        isDeleting = false;
        return;
    }

    // Disable all delete buttons during operation
    document.querySelectorAll('.project-delete-btn').forEach(btn => {
        btn.classList.add('disabled');
    });

    console.log('[ProjectManager] Deleting project:', filename);
    let shouldResetAfterDelete = false;
    fetch('/delete_project/' + encodeURIComponent(filename), {
        method: 'DELETE'
    })
    .then(r => r.json().then(data => ({status: r.status, data})))
    .then(({status, data}) => {
        if (data.success) {
            console.log('[ProjectManager] Deleted files:', data.deleted_files);
            showProjectMessage('Deleted: ' + displayName);

            // If deleted project was currently loaded, reset to new project state.
            // newProject() returns at once while isDeleting is set, so the reset
            // runs in .finally, after isDeleting is cleared (as bulk delete does).
            if (currentProjectName === displayName) shouldResetAfterDelete = true;

            // Refresh the project list
            refreshProjectList();

            // Notify Project Manager panel (if present) to refresh its table
            if (typeof window.refreshProjectManagerPanel === 'function') {
                window.refreshProjectManagerPanel();
            }
        } else {
            console.error('[ProjectManager] Delete error:', data.error);
            showProjectMessage(data.error || 'Delete failed', true);
        }
    })
    .catch(err => {
        console.error('[ProjectManager] Delete request failed:', err);
        showProjectMessage('Delete failed: ' + err.message, true);
    })
    .finally(() => {
        isDeleting = false;
        // Re-enable delete buttons
        document.querySelectorAll('.project-delete-btn').forEach(btn => {
            btn.classList.remove('disabled');
        });
        if (shouldResetAfterDelete) newProject(true); // Skip confirmation since we just deleted
    });
}

// Forget the run opened for the previous project (New Project or Load Project):
// a save then writes only the page's settings. The token is replaced by one no
// viewer holds, so a viewer of that run that reports with its token cannot bind
// it; a run started afterwards sets a fresh token.
function forgetCurrentRun() {
    window.currentProjectRunId = null;
    window.currentProjectRunConfig = null;
    latestRunToken = `forgotten-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

/**
 * Create a new project - reset form to defaults
 * @param {boolean} skipConfirmation - Skip unsaved changes confirmation
 */
async function newProject(skipConfirmation = false) {
    // Prevent operations while saving or deleting
    if (isSaving || isDeleting) {
        console.log('[ProjectManager] Operation in progress, ignoring new project');
        return;
    }

    // Check for unsaved changes
    if (!skipConfirmation && savedFormState) {
        const currentState = JSON.stringify(collectFormData());
        if (currentState !== savedFormState) {
            const confirmed = await showConfirm(
                'Unsaved Changes',
                'You have unsaved changes. Discard and create new project?',
                'Discard', 'Cancel'
            );
            if (!confirmed) return;
        }
    }

    console.log('[ProjectManager] Creating new project');

    // Clear backend active project state
    fetch('/clear_active_project', { method: 'POST' })
        .then(r => r.json())
        .then(data => {
            console.log('[ProjectManager] Cleared backend active project:', data);
        })
        .catch(err => {
            console.warn('[ProjectManager] Failed to clear backend state:', err);
        });

    

    // Clear project state
    currentProjectName = null;
    savedFormState = null;
    window.currentProjectTles = null;
    window.replayInfo = null;
    window.footprintReplayInfo = null;
    forgetCurrentRun();

    // Reset form to defaults
    resetFormToDefaults();
    // A new project starts without a custom antenna pattern; drop the one
    // stored server-side in Current too (resetFormToDefaults() only clears
    // the browser copy, since it also runs on page load).
    if (typeof window.clearStoredCustomAntennaPattern === 'function') {
        window.clearStoredCustomAntennaPattern();
    }

    // Update UI
    document.getElementById('projectNameInput').value = '';
    hideTleStatusDisplay();
    hideReplayOptions();
    hideFootprintReplayOptions();
    updateProjectDisplay();

    // Close any open dropdowns
    document.getElementById('saveInputWrapper').classList.remove('show');
    document.getElementById('projectDropdown').classList.remove('show');

    const analysisNav = document.querySelector('.nav-item[data-tab="analysis"]');
    if (analysisNav) {
        analysisNav.click();
    }

    showProjectMessage('New project created');
}

/**
 * Reset all form fields to their HTML default values
 * Uses defaultValue/defaultChecked properties to avoid hardcoding defaults
 */
function resetFormToDefaults() {
    const footprintThreshold = document.querySelector('[name="rx_power_threshold_dbm"]');
    if (footprintThreshold) delete footprintThreshold.dataset.userEdited;

    // Reset all inputs to their HTML default values
    document.querySelectorAll('input, select, textarea').forEach(el => {
        if (el.closest('#tab-user-settings')) return;
        if (el.type === 'radio' || el.type === 'checkbox') {
            el.checked = el.defaultChecked;
        } else if (el.tagName === 'SELECT') {
            // Reset select to first option or defaultSelected
            const defaultOption = el.querySelector('option[selected]');
            if (defaultOption) {
                el.value = defaultOption.value;
            } else if (el.options.length > 0) {
                el.selectedIndex = 0;
            }
        } else {
            el.value = el.defaultValue;
        }
    });

    // A failed project load retains raw invalid values for a useful validation
    // message. A New Project must clear them so they cannot leak into the next
    // project's save or run.
    ["mcs_selection", "shannon_attenuation_factor", "overhead_percent"].forEach(name => {
        const input = document.querySelector(`[name="${name}"]`);
        if (!input) return;
        delete input.dataset.savedRawValue;
        delete input.dataset.savedRawJson;
        input.setCustomValidity?.('');
    });

    if (typeof window.clearGeoSatellites === 'function') {
        window.clearGeoSatellites();
    } else {
        const geoJson = document.getElementById('geo_satellites_json');
        if (geoJson) geoJson.value = '[]';
        const geoList = document.getElementById('geo-satellite-list');
        if (geoList) geoList.innerHTML = '<div class="geo-sat-empty">No satellites defined. Click "+ Add Satellite" to add one.</div>';
    }

    // Clear the target selection and import lines (R2-4, R2-5). The targets
    // themselves are cleared below with the ID ledger (ui #180, issue #142).
    if (typeof window.resetEarthFixedTargetState === 'function') {
        window.resetEarthFixedTargetState();
    }

    if (typeof window.clearBeams === 'function') {
        window.clearBeams();
    } else {
        const beamJson = document.getElementById('multibeam_json');
        if (beamJson) beamJson.value = '[]';
        const beamList = document.getElementById('multibeam-list');
        if (beamList) beamList.innerHTML = '<div class="geo-sat-empty">No beams defined. Click "+ Add Beam" to add one.</div>';
    }

    // Earth-fixed target data lives in form-manager.js rather than form
    // controls, so the generic form reset above cannot clear it.
    // A new project starts its own target ID ledger (issue #142).
    if (typeof window.resetEarthFixedTargetIdLedger === 'function') {
        window.resetEarthFixedTargetIdLedger();
    }
    if (typeof window.setEarthFixedTargets === 'function') {
        window.setEarthFixedTargets([]);
    }

    if (typeof window.clearCustomAntennaData === 'function') {
        window.clearCustomAntennaData();
    }

    // Polygons are session-persisted server-side (unlike the other fields
    // reset above), so leaving them out here would let a fresh project keep
    // the previous project's polygons in the list/globe on next load.
    if (window.PolygonDrawing && typeof window.PolygonDrawing.clearAllPolygons === 'function') {
        window.PolygonDrawing.clearAllPolygons();
    }
    // The generic defaultChecked reset loop above already flips the
    // polygon_source radio back to "draw", but never fires 'change' -- so
    // the toggle's .selected/.active classes and the module's
    // lastPolygonSource tracker would otherwise still show whatever was
    // picked in the previous project. resetPolygonSourceToDraw() applies the
    // same UI update a real click would.
    if (window.PolygonDrawing && typeof window.PolygonDrawing.resetPolygonSourceToDraw === 'function') {
        window.PolygonDrawing.resetPolygonSourceToDraw();
    }

    // Trigger change events for dependent UI updates
    const antennaModel = document.getElementById('antenna_model');
    if (antennaModel) {
        antennaModel.dispatchEvent(new Event('change'));
    }

    const countryPreset = document.getElementById('country_preset');
    if (countryPreset) {
        countryPreset.dispatchEvent(new Event('change'));
    }

    if (typeof window.selectCoverageAreaMode === 'function') {
        window.selectCoverageAreaMode('country_preset');
    }
    if (typeof window.resetCoveragePresetValues === 'function') {
        window.resetCoveragePresetValues();
    }
    if (typeof window.updateCoveragePresetTypeVisibility === 'function') {
        window.updateCoveragePresetTypeVisibility();
    }
    const cityPreset = document.getElementById('city_preset');
    if (cityPreset) {
        cityPreset.value = 'india/bengaluru';
        cityPreset.dispatchEvent(new Event('change'));
        if (typeof window.syncCityPresetPickerFromSelect === 'function') {
            window.syncCityPresetPickerFromSelect(cityPreset);
        }
    }

    const statePreset = document.getElementById('state_preset');
    if (statePreset) {
        statePreset.dispatchEvent(new Event('change'));
    }

    // Reset GEO source sections and dependent controls after restoring defaults.
    const geoSourceRadio = document.querySelector('input[name="geo_source"]:checked');
    if (geoSourceRadio) {
        geoSourceRadio.dispatchEvent(new Event('change'));
    }

    // Trigger constellation mode change to update UI sections
    const constModeRadio = document.querySelector('input[name="const_mode"]:checked');
    if (constModeRadio) {
        constModeRadio.dispatchEvent(new Event('change'));
    }

    // Trigger analysis mode change to update UI sections
    const analysisModeRadio = document.querySelector('input[name="analysis_mode"]:checked');
    if (analysisModeRadio) {
        analysisModeRadio.dispatchEvent(new Event('change'));
    }

    if (typeof updateLiveSourceUi === 'function') {
        updateLiveSourceUi({resetState: true});
    }

    const multibeamEnabled = document.getElementById('multibeam_enabled');
    if (multibeamEnabled) {
        multibeamEnabled.checked = false;
    }
    const multibeamSingle = document.getElementById('multibeam_single');
    if (multibeamSingle) {
        multibeamSingle.checked = true;
    }
    const multibeamConfig = document.getElementById('multibeam-config');
    if (multibeamConfig) {
        multibeamConfig.style.display = 'none';
    }

    if (typeof updateSettingsVisibility === 'function') {
        updateSettingsVisibility();
    }

    if (typeof updateDigitalLinkVisibility === 'function') {
        updateDigitalLinkVisibility({resetValues: true});
    }

    // Update EIRP calculation
    if (typeof updateEirp === 'function') {
        updateEirp();
    }

    // Update mode summary in sidebar
    if (typeof updateModeSummary === 'function') {
        updateModeSummary();
    }

    setEpochInputToCurrent(true);
    console.log('[ProjectManager] Form reset to defaults');
}

function saveProject(name, overwrite = false, options = {}) {
    console.log('[ProjectManager] saveProject called with name:', name);

    // Prevent double-clicks
    if (isSaving) {
        console.log('[ProjectManager] Save already in progress, ignoring');
        return;
    }

    let formData;
    try {
        // Save checks only the lon/inc inputs; the cap and name rules are Run's (R2-1).
        if (typeof window.validateGeoSatellitesForUi === 'function' && !window.validateGeoSatellitesForUi()) {
            return;
        }
        formData = collectFormData();
        console.log('[ProjectManager] Form data collected successfully');
    } catch (err) {
        console.error('[ProjectManager] Error collecting form data:', err);
        showProjectMessage('Error: ' + err.message, true);
        return;
    }
    // A configuration-only save names no run; otherwise the save is bound to
    // the run this page started last, and the server refuses one it cannot bind.
    // A bound save stores the run's results with the settings that run was
    // started with; when the form has changed since, the user chooses between
    // that and saving the current settings without results.
    if (!options.configOnly && window.currentProjectRunId) {
        const runConfig = runConfigForSave(formData);
        if (runConfig) {
            if (!options.runSettingsChosen && runSettingsForCompare(runConfig) !== runSettingsForCompare(formData)) {
                chooseSettingsForChangedRun(name, overwrite, options);
                return;
            }
            formData = runConfig;
        }
    }
    formData.name = name;
    // A run-bound save writes the run's own TLEs when the user asked for them.
    formData.save_tles = !!document.getElementById('save_tles_checkbox')?.checked;
    if (options.configOnly) formData.config_only = true;
    else if (window.currentProjectRunId) formData.run_id = window.currentProjectRunId;
    if (overwrite) formData.overwrite = true;

    // Start save operation
    isSaving = true;
    const saveBtn = document.getElementById('saveConfirmBtn');
    if (saveBtn) saveBtn.disabled = true;

    // Show overlay
    showSaveOverlay('Starting save...');

    // Add beforeunload warning
    window.addEventListener('beforeunload', beforeUnloadHandler);

    console.log('[ProjectManager] Sending save request...');
    fetch('/save_project', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(formData)
    })
    .then(r => {
        console.log('[ProjectManager] Response status:', r.status);
        return r.json().then(data => ({status: r.status, data}));
    })
    .then(async ({status, data}) => {
        console.log('[ProjectManager] Response data:', data);
        if (status === 409 && data.error === 'duplicate') {
            // Clean up before showing confirm dialog
            hideSaveOverlay();
            window.removeEventListener('beforeunload', beforeUnloadHandler);
            isSaving = false;
            if (saveBtn) saveBtn.disabled = false;

            // A single line: the dialog does not render line breaks, so a list of
            // project details ran together and added nothing to the question.
            const ex = data.existing || {};
            // An overwrite removes the old project folder; a save without run
            // results then writes only the settings back. This is the one fact the
            // user needs besides the question, so it stays.
            const savesRunResults = !options.configOnly && !!window.currentProjectRunId;
            const resultsWarning = ex.has_results && !savesRunResults
                ? " This save has no run results, so the existing project's saved results will be deleted."
                : '';

            const confirmed = await showConfirm(
                'Overwrite Project',
                `Project '${name}' already exists.${resultsWarning} Do you want to overwrite it?`,
                'Overwrite', 'Cancel'
            );
            if (confirmed) {
                saveProject(name, true, options);
            }
            return;
        }

        if (data.code === 'save_run_unavailable' || data.code === 'save_run_mismatch') {
            // The run's results cannot be saved with this project: offer to save
            // the configuration on its own rather than leaving the user stuck.
            hideSaveOverlay();
            window.removeEventListener('beforeunload', beforeUnloadHandler);
            isSaving = false;
            if (saveBtn) saveBtn.disabled = false;
            const overwriteWarning = overwrite
                ? " This overwrites the existing project, so its saved results will be deleted."
                : '';
            const saveConfigOnly = await showConfirm(
                'Save Without Results',
                `${data.error} Save the project configuration without run results?${overwriteWarning}`,
                'Save configuration', 'Cancel'
            );
            if (saveConfigOnly) {
                saveProject(name, overwrite, {...options, configOnly: true});
            }
            return;
        }
		
        if (status === 409 && data.error === 'Save already in progress') {
            // Another save is running
            showProjectMessage('Save already in progress', true);
            hideSaveOverlay();
            window.removeEventListener('beforeunload', beforeUnloadHandler);
            isSaving = false;
            if (saveBtn) saveBtn.disabled = false;
            return;
        }

        if (data.started) {
            // Save started in background, begin polling for progress
            console.log('[ProjectManager] Save started, polling for progress...');
            pollSaveProgress(name);
        } else if (data.error) {
            handleSaveError(data.error);
        }
    })
    .catch(err => {
        console.error('[ProjectManager] Save request failed:', err);
        handleSaveError('Save failed: ' + err.message);
    });
}

async function chooseSettingsForChangedRun(name, overwrite, options) {
    const withRunSettings = await showConfirm(
        'Settings Changed Since This Run',
        'The form has changed since the run you last opened was started. '
        + "Save the run's results with the settings it ran with?",
        "Save with run's settings", 'Other options'
    );
    if (withRunSettings) {
        saveProject(name, overwrite, {...options, runSettingsChosen: true});
        return;
    }
    const overwriteWarning = overwrite
        ? " This overwrites the existing project, so its saved results will be deleted."
        : '';
    const configOnly = await showConfirm(
        'Save Without Results',
        `Save the form's current settings without the run's results?${overwriteWarning}`,
        'Save settings only', 'Cancel'
    );
    if (configOnly) {
        saveProject(name, overwrite, {...options, configOnly: true});
    }
}

// =============== Event Handlers ===============

function openSaveProjectInput() {
    const wrapper = document.getElementById('saveInputWrapper');
    const dropdown = document.getElementById('projectDropdown');
    dropdown.classList.remove('show');

    if (currentProjectName) {
        document.getElementById('projectNameInput').value = currentProjectName;
    }
    wrapper.classList.toggle('show');
    if (wrapper.classList.contains('show')) {
        document.getElementById('projectNameInput').focus();
    }
}

function generateDefaultProjectName() {
    const existingNames = new Set(
        projectList
            .map(project => (project.name || '').trim().toLowerCase())
            .filter(Boolean)
    );

    let index = 1;
    let candidate = `Project ${index}`;
    while (existingNames.has(candidate.toLowerCase())) {
        index += 1;
        candidate = `Project ${index}`;
    }

    return candidate;
}

function saveProjectFromShortcut() {
    const wrapper = document.getElementById('saveInputWrapper');
    const projectNameInput = document.getElementById('projectNameInput');

    if (wrapper?.classList.contains('show')) {
        if (!projectNameInput?.value.trim()) {
            projectNameInput.value = generateDefaultProjectName();
        }
        projectNameInput?.focus();
        projectNameInput?.select();
        return;
    }

    if (currentProjectName) {
        saveProject(currentProjectName);
        return;
    }

    if (projectNameInput) {
        projectNameInput.value = generateDefaultProjectName();
    }
    openSaveProjectInput();
}

function runSimulationFromShortcut() {
    document.getElementById('runSimBtn')?.click();
}

// New project button
document.getElementById('newProjectBtn').addEventListener('click', (e) => {
    e.stopPropagation();
    document.getElementById('saveInputWrapper').classList.remove('show');
    document.getElementById('projectDropdown').classList.remove('show');
    newProject();
});

// Keyboard shortcut: Ctrl+Alt+N for New Project
window.addEventListener('keydown', (e) => {
    const isNewProjectShortcut =
        e.ctrlKey &&
        e.altKey &&
        !e.shiftKey &&
        !e.metaKey &&
        (e.key.toLowerCase() === 'n' || e.code === 'KeyN');

    if (isNewProjectShortcut) {
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        newProject();
    }
}, true);

// Keyboard shortcut: Ctrl+S for Save Project
window.addEventListener('keydown', (e) => {
    const isSaveShortcut =
        e.ctrlKey &&
        !e.altKey &&
        !e.shiftKey &&
        !e.metaKey &&
        (e.key.toLowerCase() === 's' || e.code === 'KeyS');

    if (isSaveShortcut) {
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        saveProjectFromShortcut();
    }
}, true);

// Keyboard shortcut: Ctrl+R for Run Simulation
window.addEventListener('keydown', (e) => {
    const isRunShortcut =
        e.ctrlKey &&
        !e.altKey &&
        !e.shiftKey &&
        !e.metaKey &&
        (e.key.toLowerCase() === 'r' || e.code === 'KeyR');

    if (isRunShortcut) {
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation();
        runSimulationFromShortcut();
    }
}, true);

// Save button - show input
document.getElementById('saveProjectBtn').addEventListener('click', (e) => {
    e.stopPropagation();
    openSaveProjectInput();
});

// Save confirm button
document.getElementById('saveConfirmBtn').addEventListener('click', async (e) => {
    e.stopPropagation();
    console.log('[ProjectManager] Save button clicked');
    const name = document.getElementById('projectNameInput').value.trim();
    console.log('[ProjectManager] Project name:', name);

    // ── Project name validation ──────────────────────────────────────
    if (!name) {
        showProjectMessage('Project name is required.', true);
        const input = document.getElementById('projectNameInput');
        input.classList.add('input-error');
        input.focus();
        return;
    }
    if (name.length < 2) {
        showProjectMessage('Name must be at least 2 characters.', true);
        const input = document.getElementById('projectNameInput');
        input.classList.add('input-error');
        input.focus();
        return;
    }
    if (name.length > 80) {
        showProjectMessage('Name must be 80 characters or fewer.', true);
        const input = document.getElementById('projectNameInput');
        input.classList.add('input-error');
        input.focus();
        return;
    }
    // Disallow characters that are invalid in folder/file names across
    // Windows, macOS and Linux:  \ / : * ? " < > |  plus leading/trailing dots
    const INVALID_CHARS = /[\\/:*?"<>|]/;
    if (INVALID_CHARS.test(name)) {
        showProjectMessage('Name contains invalid characters: \\ / : * ? " < > |', true);
        const input = document.getElementById('projectNameInput');
        input.classList.add('input-error');
        input.focus();
        return;
    }
    // Disallow names that are reserved on Windows (CON, PRN, AUX, NUL, COM1-9, LPT1-9)
    const RESERVED = /^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i;
    if (RESERVED.test(name)) {
        showProjectMessage(`"${name}" is a reserved system name. Choose a different name.`, true);
        const input = document.getElementById('projectNameInput');
        input.classList.add('input-error');
        input.focus();
        return;
    }
    // Disallow names that are only dots or spaces
    if (/^[\s.]+$/.test(name)) {
        showProjectMessage('Name cannot consist only of spaces or dots.', true);
        const input = document.getElementById('projectNameInput');
        input.classList.add('input-error');
        input.focus();
        return;
    }
    // ────────────────────────────────────────────────────────────────

    saveProject(name);
});

const epochResetBtn = document.getElementById('epochResetBtn');
if (epochResetBtn) {
    epochResetBtn.addEventListener('click', () => {
        setEpochInputToCurrent(true);
        showProjectMessage('Epoch reset to current time');
    });
}

const epochInput = document.getElementById('epochInput');
if (epochInput) {
    syncEpochInputTitle();
    epochInput.addEventListener('input', syncEpochInputTitle);
    epochInput.addEventListener('change', syncEpochInputTitle);
}

// Enter key in save input
document.getElementById('projectNameInput').addEventListener('keypress', (e) => {
    if (e.key === 'Enter') {
        document.getElementById('saveConfirmBtn').click();
    }
});

// Legacy top-right Load button and dropdown have been removed.

// Logout button - navigate to server logout endpoint
const logoutBtn = document.getElementById('logoutBtn');
if (logoutBtn) {
    logoutBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        // Replace the current history entry so Back doesn't return to
        // the authenticated page after logout.
        e.preventDefault();
        window.location.replace('/logout');
    });
}

// Close dropdowns on outside click
document.addEventListener('click', (e) => {
    if (!e.target.closest('.project-widget')) {
        document.getElementById('saveInputWrapper').classList.remove('show');
        document.getElementById('projectDropdown').classList.remove('show');
    }
});

// Track form changes for unsaved indicator
document.querySelectorAll('input, select').forEach(el => {
    el.addEventListener('change', () => {
        setTimeout(updateProjectDisplay, 50);
    });
});

// Initial load
resetFormToDefaults();
currentProjectName = null;
savedFormState = null;
window.currentProjectTles = null;
window.replayInfo = null;
window.footprintReplayInfo = null;
document.getElementById('projectNameInput').value = '';
hideTleStatusDisplay();
hideReplayOptions();
hideFootprintReplayOptions();
updateProjectDisplay();

refreshProjectList();

// =============== URL Query Parameter Auto-Load ===============
// Supports: /?project=MyProject        (load project into form)
//           /?project=MyProject&autorun (load and auto-submit)
(function() {
    const urlParams = new URLSearchParams(window.location.search);
    const projectName = urlParams.get('project');
    if (projectName) {
        console.log('[ProjectManager] Auto-loading project from URL:', projectName);
        loadProject(projectName).then(() => {
            if (urlParams.has('autorun')) {
                console.log('[ProjectManager] Auto-run triggered from URL');
                const runBtn = document.getElementById('runSimBtn');
                if (runBtn) {
                    runBtn.click();
                }
            }
        });
    }
})();

// =============== Project Manager Panel (Table) ===============

// The following IIFE contains the logic originally in
// project-manager-panel.js, now merged so that a single
// script manages both the top-right project widget and the
// Project Manager tab table.

// Project Manager Tab (Project Storage Manager)
(() => {
    let pmProjects = [];
    let pmSortState = { key: "modified", direction: "desc" };
    const pmSelectedProjects = new Set();
    const PROJECT_MANAGER_LIMIT_MB = 5 * 1024;

    function escapeHtml(value) {
        return String(value ?? "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function formatSizeFromMb(sizeMb) {
        if (!sizeMb || sizeMb <= 0) {
            return "-";
        }

        const KB_PER_MB = 1024;
        const MB_PER_GB = 1024;
        const MB_PER_TB = MB_PER_GB * 1024;

        let value = sizeMb;
        let unit = "MB";

        if (sizeMb < 1) {
            value = sizeMb * KB_PER_MB;
            unit = "KB";
        } else if (sizeMb >= MB_PER_TB) {
            value = sizeMb / MB_PER_TB;
            unit = "TB";
        } else if (sizeMb >= MB_PER_GB) {
            value = sizeMb / MB_PER_GB;
            unit = "GB";
        }

        let formatted;
        if (value >= 100) {
            formatted = Math.round(value).toString();
        } else {
            formatted = value.toFixed(1);
        }
        return `${formatted} ${unit}`;
    }

    function redirectAfterSessionExpired() {
        window.alert("Your session has expired. Please sign in again.");
        const next = encodeURIComponent(window.location.href);
        window.location.href = `/logout?next=${next}`;
    }

    function fetchJson(url, options = {}) {
        const headers = {
            "X-Requested-With": "XMLHttpRequest",
            ...(options.headers || {}),
        };
        return fetch(url, {
            cache: "no-store",
            ...options,
            headers,
        }).then((resp) => {
            if (resp.status === 401) {
                redirectAfterSessionExpired();
                throw new Error("Session expired");
            }
            return resp;
        });
    }

    function initPanel() {
        const table = document.getElementById("pmProjectTable");
        if (!table) {
            return;
        }

        wireSearch();
        wireSort();
        wireDropdowns();
        wireImportButton();
        loadProjects();

        const pmTabButton = document.querySelector('.nav-item[data-tab="project-manager"]');
        if (pmTabButton && !pmTabButton.dataset.pmBound) {
            pmTabButton.dataset.pmBound = "1";
            pmTabButton.addEventListener("click", () => {
                loadProjects();
            });
        }
    }

    function wireImportButton() {
        const btn = document.querySelector(".pm-import-btn");
        if (!btn) return;
        if (btn.dataset.pmImportBound === "1") return;
        btn.dataset.pmImportBound = "1";

        btn.addEventListener("click", () => {
            const input = document.createElement("input");
            input.type = "file";
            input.accept = ".json,application/json,.zip,application/zip";
            input.style.display = "none";

            input.addEventListener("change", () => {
                const file = input.files && input.files[0];
                if (!file) {
                    input.remove();
                    return;
                }
                importConfigFile(file, false);
                input.remove();
            });

            document.body.appendChild(input);
            input.click();
        });
    }

    function importConfigFile(file, overwrite) {
    if (!file) return;

    // Helper: show import-specific inline error below the Import button
    function showImportError(msg) {
        let el = document.getElementById('pmImportError');
        if (!el) {
            el = document.createElement('div');
            el.id = 'pmImportError';
            el.style.cssText = [
                'margin-top:6px',
                'padding:8px 12px',
                'border-radius:6px',
                'font-size:13px',
                'line-height:1.4',
                'background:var(--error-bg, #2d1a1a)',
                'color:var(--error-color, #ff6b6b)',
                'border:1px solid var(--error-border, #7a2a2a)',
                'display:none',
            ].join(';');
            const btn = document.querySelector('.pm-import-btn');
            if (btn && btn.parentNode) btn.parentNode.insertBefore(el, btn.nextSibling);
        }
        el.textContent = msg;
        el.style.display = 'block';
        // Auto-hide after 8 seconds
        clearTimeout(el._hideTimer);
        el._hideTimer = setTimeout(() => { el.style.display = 'none'; }, 8000);
    }

    function clearImportError() {
        const el = document.getElementById('pmImportError');
        if (el) el.style.display = 'none';
    }

    clearImportError();

    const formData = new FormData();
    formData.append("config_file", file);

    const qs = overwrite ? "?overwrite=1" : "";

    fetch("/import_project" + qs, {
        method: "POST",
        body: formData,
    })
        .then((resp) =>
            resp
                .json()
                .catch(() => ({}))
                .then((data) => ({ status: resp.status, data })),
        )
        .then(async ({ status, data }) => {
            if (status === 413) {
                showImportError((data && data.error) || "File too large.");
                return;
            }

            if (status === 409 && data && data.error === "duplicate") {
                if (typeof showConfirm === "function") {
                    const projName = data.name || file.name;
                    const confirmed = await showConfirm(
                        "Import Config",
                        `A project named "${projName}" already exists. Overwrite with imported config?`,
                        "Overwrite",
                        "Cancel",
                        true,
                    );
                    if (confirmed) {
                        importConfigFile(file, true);
                    }
                }
                return;
            }

            if (status === 400) {
                const base = data && data.error ? data.error : "Invalid config";
                const details = data && Array.isArray(data.messages) && data.messages.length > 0
                    ? `: ${data.messages[0]}`
                    : "";
                showImportError(base + details);
                return;
            }

            if (!data || !data.success) {
                const msg = (data && data.error) || "Import failed";
                showImportError(msg);
                return;
            }

            clearImportError();

            if (typeof refreshProjectList === "function") {
                refreshProjectList();
            }
            if (typeof window.refreshProjectManagerPanel === "function") {
                window.refreshProjectManagerPanel();
            }

            if (typeof showProjectMessage === "function") {
                showProjectMessage(...importResultMessageArgs(data));
            }
        })
        .catch((err) => {
            console.error("[ProjectManagerPanel] Import failed:", err);
            showImportError("Import failed: " + err.message);
        });
    }

    function getRows() {
        const tbody = document.querySelector("#pmProjectTable tbody");
        if (!tbody) {
            return [];
        }
        return Array.from(tbody.rows);
    }

    function getVisibleProjectRows() {
        return getRows().filter((row) => row.dataset.projectFilename && row.style.display !== "none");
    }

    function getSelectedProjectDetails() {
        return Array.from(pmSelectedProjects)
            .map((filename) => {
                const project = pmProjects.find((item) => item.filename === filename) || {};
                return {
                    filename,
                    name: project.name || project.filename || filename,
                };
            })
            .filter((project) => project.filename);
    }

    function updateBulkSelectionUi() {
        const selectedCount = pmSelectedProjects.size;
        const summaryEl = document.getElementById("pmBulkDeleteSummary");
        if (summaryEl) {
            summaryEl.textContent = selectedCount > 0
                ? `${selectedCount} project${selectedCount === 1 ? "" : "s"} selected`
                : "No projects selected";
        }

        const bulkDeleteBtn = document.getElementById("pmBulkDeleteBtn");
        if (bulkDeleteBtn) {
            bulkDeleteBtn.disabled = selectedCount === 0 || isSaving || isDeleting;
            bulkDeleteBtn.textContent = selectedCount > 0
                ? `Delete Selected (${selectedCount})`
                : "Delete Selected";
        }

        const selectAll = document.getElementById("pmSelectAllProjects");
        if (!selectAll) return;

        const visibleRows = getVisibleProjectRows();
        const selectedVisibleCount = visibleRows.filter((row) => pmSelectedProjects.has(row.dataset.projectFilename)).length;
        selectAll.disabled = visibleRows.length === 0 || isSaving || isDeleting;
        selectAll.checked = visibleRows.length > 0 && selectedVisibleCount === visibleRows.length;
        selectAll.indeterminate = selectedVisibleCount > 0 && selectedVisibleCount < visibleRows.length;
    }

    function updateProjectCount() {
        const countEl = document.getElementById("pmProjectCount");
        if (!countEl) return;
        countEl.textContent = String(Array.isArray(pmProjects) ? pmProjects.length : 0);
    }

    function computeStorageUsage() {
        const rows = getRows();
        let usedMb = 0;
        for (const row of rows) {
            const sizeCell = row.querySelector("[data-size]");
            if (!sizeCell) continue;
            const value = Number(sizeCell.getAttribute("data-size") || "0");
            if (!Number.isNaN(value)) {
                usedMb += value;
            }
        }

        const limitMb = PROJECT_MANAGER_LIMIT_MB;
        const percent = limitMb > 0 ? Math.min(100, Math.round((usedMb / limitMb) * 100)) : 0;

        return { usedMb, limitMb, percent };
    }

    function updateStorageUsage() {
        const percentEl = document.getElementById("pmStoragePercent");
        const barEl = document.querySelector(".pm-storage-used");
        const usedLabelEl = document.getElementById("pmStorageUsedLabel");
        if (!percentEl || !barEl) return;

        const metrics = computeStorageUsage();
        percentEl.textContent = `${metrics.percent}%`;
        barEl.style.width = `${metrics.percent}%`;

        if (usedLabelEl) {
            usedLabelEl.textContent = formatSizeFromMb(metrics.usedMb);
        }
    }

    function renderProjects() {
        const tbody = document.querySelector("#pmProjectTable tbody");
        if (!tbody) return;

        tbody.innerHTML = "";
        sortProjects();
        updateSortHeaders();

        if (!pmProjects || pmProjects.length === 0) {
            const emptyRow = document.createElement("tr");
            const cell = document.createElement("td");
            cell.colSpan = 9;
            cell.textContent = "No projects found";
            emptyRow.appendChild(cell);
            tbody.appendChild(emptyRow);
            updateProjectCount();
            updateStorageUsage();
            updateBulkSelectionUi();
            return;
        }

        pmProjects.forEach((project, index) => {
            const tr = document.createElement("tr");
            tr.dataset.projectFilename = project.filename || "";
            tr.dataset.matchesSearch = "1";

            const sizeMb = typeof project.size_mb === "number" ? project.size_mb : 0;
            const sizeLabel = formatSizeFromMb(sizeMb);

            const modifiedLabel = formatProjectTimestamp(project.modified_at);

            const downloadable = Array.isArray(project.downloadable) ? project.downloadable : [];

            // Status from config.json is no longer displayed in the Project Manager table.
            // We hardcode a "Load" column with an "Open" link for each project.

            const downloadsHtml = downloadable.length
                ? downloadable
                    .map((item, fileIndex) => {
                        const fname = item && typeof item.filename === "string" ? item.filename : "";
                        if (!fname) return "";
                        const encodedName = encodeURIComponent(fname);
                        // display_name shows a polygon .geojson under its human-readable
                        // name; the actual request still uses fname/encodedName unchanged.
                        const displayName = item && typeof item.display_name === "string" ? item.display_name : fname;
                        const safeLabel = escapeHtml(displayName);
                        const checkboxId = `pm-file-${index}-${fileIndex}`;
                        return `
                            <div class="pm-download-row" data-download-filename="${encodedName}">
                                <input type="checkbox" id="${checkboxId}" class="pm-download-check" value="${encodedName}">
                                <button type="button" class="pm-dropdown-item pm-download-file" data-download-filename="${encodedName}">${safeLabel}</button>
                            </div>
                        `;
                    })
                    .join("") + `
                        <div class="pm-dropdown-footer">
                            <button type="button" class="pm-btn pm-download-zip-btn" disabled>Download ZIP</button>
                        </div>
                    `
                : "<div class=\"pm-dropdown-item\" data-download-disabled=\"1\">No files</div>";
            const displayName = escapeHtml(project.name || project.filename || "(unnamed)");
            const constellationMode = escapeHtml(project.constellation_mode || "-");
            const analysisMode = escapeHtml(project.analysis_mode || "-");
            const projectFilename = escapeHtml(project.filename || "");
            const serialNumber = Number.isInteger(project._pmOriginalIndex) ? project._pmOriginalIndex + 1 : index + 1;
            const isSelected = project.filename && pmSelectedProjects.has(project.filename);

            tr.innerHTML = `
                <td>${serialNumber}</td>
                <td>${displayName}</td>
                <td>${constellationMode}</td>
                <td>${analysisMode}</td>
                <td data-size="${sizeMb}">${sizeLabel}</td>
                <td>${escapeHtml(modifiedLabel)}</td>
                <td>
                    <div class="pm-table-actions">
                        <div class="pm-dropdown">
                            <button type="button" class="pm-btn pm-dropdown-toggle">Download</button>
                            <div class="pm-dropdown-menu">
                                ${downloadsHtml}
                            </div>
                        </div>
                    </div>
                </td>
                <td>
                    <a href="#" class="pm-load-link" title="Open" data-filename="${projectFilename}">Open</a>
                </td>
                <td>
                    <div class="pm-delete-cell">
                        <input type="checkbox" class="pm-project-select" value="${projectFilename}" aria-label="Select ${displayName} for deletion" ${isSelected ? "checked" : ""}>
                        <button type="button" class="project-delete-btn" title="Delete project">
                            <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
                                <path d="M6 19c0 1.1.9 2 2 2h8c1.1 0 2-.9 2-2V7H6v12zM19 4h-3.5l-1-1h-5l-1 1H5v2h14V4z"></path>
                            </svg>
                        </button>
                    </div>
                </td>
            `;

            tbody.appendChild(tr);
        });

        updateProjectCount();
        updateStorageUsage();
        applySearchFilter();
        updateBulkSelectionUi();
        wireDropdowns();
        wireDeleteButtons();
        wireSelectionControls();
        wireBulkDeleteButton();
        wireRowDoubleClick();
        wireLoadLinks();
    }

    function loadProjects() {
        fetchJson("/list_projects", { method: "GET" })
            .then((resp) => resp.ok ? resp.json() : Promise.reject(new Error("HTTP " + resp.status)))
            .then((data) => {
                if (!data || !Array.isArray(data.projects)) {
                    pmProjects = [];
                } else {
                    pmProjects = data.projects.map((project, index) => ({
                        ...project,
                        _pmOriginalIndex: index,
                    }));
                }
                const currentFilenames = new Set(pmProjects.map((project) => project.filename).filter(Boolean));
                for (const filename of Array.from(pmSelectedProjects)) {
                    if (!currentFilenames.has(filename)) {
                        pmSelectedProjects.delete(filename);
                    }
                }
                renderProjects();
            })
            .catch((err) => {
                if (err && err.message === "Session expired") {
                    return;
                }
                pmProjects = [];
                renderProjects();
            });
    }

    window.refreshProjectManagerPanel = function refreshProjectManagerPanel() {
        loadProjects();
    };

    function handleProjectLoad(filename) {
        if (!filename) return;
        if (typeof window.loadProject === "function") {
            const result = window.loadProject(filename);
            if (result && typeof result.then === "function") {
                result
                    .then(() => {
                        const analysisNav = document.querySelector('.nav-item[data-tab="analysis"]');
                        if (analysisNav) {
                            analysisNav.click();
                        }
                    })
                    .catch(() => {
                        // Swallow errors here; loadProject already reports failures.
                    });
            }
        }
    }

    function wireRowDoubleClick() {
        const tbody = document.querySelector("#pmProjectTable tbody");
        if (!tbody) return;
        if (tbody.dataset.pmDblBound === "1") return;
        tbody.dataset.pmDblBound = "1";

        tbody.addEventListener("dblclick", (event) => {
            const row = event.target.closest("tr");
            if (!row || !row.dataset.projectFilename) return;

            if (event.target.closest(".project-delete-btn") || event.target.closest(".pm-dropdown") || event.target.closest(".pm-project-select")) {
                return;
            }

            const filename = row.dataset.projectFilename;
            if (!filename) return;
            handleProjectLoad(filename);
        });
    }

    function wireLoadLinks() {
        const tbody = document.querySelector("#pmProjectTable tbody");
        if (!tbody) return;
        if (tbody.dataset.pmLoadBound === "1") return;
        tbody.dataset.pmLoadBound = "1";

        tbody.addEventListener("click", (event) => {
            const link = event.target.closest(".pm-load-link");
            if (!link || !tbody.contains(link)) return;
            event.preventDefault();

            const row = link.closest("tr");
            if (!row || !row.dataset.projectFilename) return;
            const filename = row.dataset.projectFilename;
            if (!filename) return;

            handleProjectLoad(filename);
        });
    }

    function wireSelectionControls() {
        const tbody = document.querySelector("#pmProjectTable tbody");
        if (tbody && tbody.dataset.pmSelectionBound !== "1") {
            tbody.dataset.pmSelectionBound = "1";
            tbody.addEventListener("change", (event) => {
                const checkbox = event.target.closest(".pm-project-select");
                if (!checkbox || !tbody.contains(checkbox)) return;

                const row = checkbox.closest("tr");
                const filename = row && row.dataset.projectFilename;
                if (!filename) return;

                if (checkbox.checked) {
                    pmSelectedProjects.add(filename);
                } else {
                    pmSelectedProjects.delete(filename);
                }
                updateBulkSelectionUi();
            });
        }

        const selectAll = document.getElementById("pmSelectAllProjects");
        if (selectAll && selectAll.dataset.pmSelectionBound !== "1") {
            selectAll.dataset.pmSelectionBound = "1";
            selectAll.addEventListener("change", () => {
                const shouldSelect = selectAll.checked;
                for (const row of getVisibleProjectRows()) {
                    const filename = row.dataset.projectFilename;
                    const checkbox = row.querySelector(".pm-project-select");
                    if (!filename || !checkbox) continue;

                    checkbox.checked = shouldSelect;
                    if (shouldSelect) {
                        pmSelectedProjects.add(filename);
                    } else {
                        pmSelectedProjects.delete(filename);
                    }
                }
                updateBulkSelectionUi();
            });
        }
    }

    function wireBulkDeleteButton() {
        const btn = document.getElementById("pmBulkDeleteBtn");
        if (btn && btn.dataset.pmBulkDeleteBound !== "1") {
            btn.dataset.pmBulkDeleteBound = "1";
            btn.addEventListener("click", () => {
                deleteSelectedProjects();
            });
        }

    }

    async function deleteSelectedProjects() {
        if (isSaving || isDeleting) {
            return;
        }

        const selected = getSelectedProjectDetails();
        if (!selected.length) {
            updateBulkSelectionUi();
            return;
        }

        await deleteProjectBatch(selected);
    }

    function shouldResetActiveProjectAfterBulkDelete(currentProjectName, projects, deleted) {
        const deletedFilenames = new Set(deleted.map((item) => item && item.name).filter(Boolean));
        const deletedDisplayNames = new Set(
            projects.filter((project) => deletedFilenames.has(project.filename)).map((project) => project.name)
        );
        return Boolean(currentProjectName && deletedDisplayNames.has(currentProjectName));
    }

    async function deleteProjectBatch(projects) {
        // One line: the dialog does not render line breaks.
        const preview = projects.slice(0, 5).map((project) => project.name).join(", ");
        const more = projects.length > 5 ? `, and ${projects.length - 5} more` : "";
        const confirmed = await showConfirm(
            "Delete Selected Projects",
            `Delete ${projects.length} selected project${projects.length === 1 ? "" : "s"}: ${preview}${more}. This will also delete any associated project files.`,
            "Delete",
            "Cancel",
            true
        );
        if (!confirmed) return;

        isDeleting = true;
        let shouldResetAfterDelete = false;
        document.querySelectorAll(".project-delete-btn, .pm-project-select, #pmSelectAllProjects, #pmBulkDeleteBtn").forEach((el) => {
            el.disabled = true;
            el.classList.add("disabled");
        });
        updateBulkSelectionUi();

        fetchJson("/delete_projects", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ names: projects.map((project) => project.filename) }),
        })
            .then((r) => r.json())
            .then((data) => {
                const deleted = Array.isArray(data.deleted) ? data.deleted : [];
                const failed = Array.isArray(data.failed) ? data.failed : [];
                for (const item of deleted) {
                    if (item && item.name) {
                        pmSelectedProjects.delete(item.name);
                    }
                }

                if (shouldResetActiveProjectAfterBulkDelete(currentProjectName, projects, deleted)) {
                    shouldResetAfterDelete = true;
                }

                if (failed.length) {
                    showProjectMessage(`Deleted ${deleted.length} project(s). ${failed.length} failed.`, true);
                    console.error("[ProjectManagerPanel] Bulk delete failures:", failed);
                } else {
                    showProjectMessage(`Deleted ${deleted.length} project(s).`);
                }

                if (typeof refreshProjectList === "function") {
                    refreshProjectList();
                }
                loadProjects();
            })
            .catch((err) => {
                console.error("[ProjectManagerPanel] Bulk delete failed:", err);
                showProjectMessage("Delete failed: " + err.message, true);
            })
            .finally(() => {
                isDeleting = false;
                document.querySelectorAll(".project-delete-btn, .pm-project-select, #pmSelectAllProjects, #pmBulkDeleteBtn").forEach((el) => {
                    el.disabled = false;
                    el.classList.remove("disabled");
                });
                updateBulkSelectionUi();
                if (shouldResetAfterDelete) {
                    newProject(true);
                }
            });
    }

    function wireDeleteButtons() {
        const tbody = document.querySelector("#pmProjectTable tbody");
        if (!tbody) return;
        if (tbody.dataset.pmDeleteBound === "1") return;
        tbody.dataset.pmDeleteBound = "1";

        tbody.addEventListener("click", (event) => {
            const btn = event.target.closest(".project-delete-btn");
            if (!btn || !tbody.contains(btn)) return;

            event.stopPropagation();
            const row = btn.closest("tr");
            if (!row) return;
            const filename = row.dataset.projectFilename;
            if (!filename) return;

            const cells = row.cells;
            const nameCell = cells && cells.length > 1 ? cells[1] : null;
            const displayName = nameCell && nameCell.textContent
                ? nameCell.textContent.trim()
                : filename;

            if (typeof window.deleteProject === "function") {
                window.deleteProject(filename, displayName);
            } else {
                const ok = window.confirm(`Delete "${displayName}"?`);
                if (!ok) return;

                fetch(`/delete_project/${encodeURIComponent(filename)}`, { method: "DELETE" })
                    .then((r) => r.json().then((data) => ({ status: r.status, data })))
                    .then(({ data }) => {
                        if (data && data.success) {
                            loadProjects();
                        }
                    })
                    .catch((err) => {
                        console.error("[ProjectManagerPanel] Delete failed:", err);
                    });
            }
        });
    }

    function applySearchFilter() {
        const input = document.getElementById("pmSearchInput");
        const query = input ? input.value.trim().toLowerCase() : "";

        const rows = getRows();
        let matchCount = 0;

        for (const row of rows) {
            if (!row.dataset.projectFilename) {
                continue;
            }

            const cells = row.cells;
            const nameCell = cells && cells.length > 1 ? cells[1] : null;
            const nameText = nameCell && nameCell.textContent
                ? nameCell.textContent.toLowerCase()
                : "";

            const matches = !query || nameText.includes(query);
            row.style.display = matches ? "" : "none";
            if (matches) {
                matchCount += 1;
            }
        }

        updateBulkSelectionUi();

        const tbody = document.querySelector("#pmProjectTable tbody");
        if (!tbody) return;

        const prevNoResults = tbody.querySelector("tr.pm-no-results-row");
        if (prevNoResults) {
            tbody.removeChild(prevNoResults);
        }

        if (matchCount === 0 && rows.length > 0) {
            const row = document.createElement("tr");
            row.className = "pm-no-results-row";
            const cell = document.createElement("td");
            cell.colSpan = 9;
            cell.textContent = "No matching projects";
            row.appendChild(cell);
            tbody.appendChild(row);
        }
    }

    function wireSearch() {
        const input = document.getElementById("pmSearchInput");
        if (!input) return;

        input.addEventListener("input", () => {
            applySearchFilter();
        });
    }

    function wireSort() {
        const headers = document.querySelectorAll(".pm-sort-header[data-sort-key]");
        headers.forEach((btn) => {
            if (btn.dataset.pmSortBound === "1") return;
            btn.dataset.pmSortBound = "1";
            btn.addEventListener("click", () => {
                const key = btn.getAttribute("data-sort-key");
                if (!key) return;
                const nextDirection = pmSortState.key === key && pmSortState.direction === "asc"
                    ? "desc"
                    : "asc";
                pmSortState = { key, direction: nextDirection };
                renderProjects();
            });
        });
    }

    function sortProjects() {
        if (!Array.isArray(pmProjects) || !pmSortState.key) return;

        const direction = pmSortState.direction === "desc" ? -1 : 1;
        const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

        pmProjects.sort((a, b) => {
            let result = 0;

            if (pmSortState.key === "serial") {
                const aVal = Number.isInteger(a._pmOriginalIndex) ? a._pmOriginalIndex : 0;
                const bVal = Number.isInteger(b._pmOriginalIndex) ? b._pmOriginalIndex : 0;
                result = aVal - bVal;
            } else if (pmSortState.key === "name") {
                const aVal = a.name || a.filename || "";
                const bVal = b.name || b.filename || "";
                result = collator.compare(aVal, bVal);
            } else if (pmSortState.key === "size") {
                const aVal = typeof a.size_mb === "number" ? a.size_mb : Number(a.size_mb || 0);
                const bVal = typeof b.size_mb === "number" ? b.size_mb : Number(b.size_mb || 0);
                result = aVal - bVal;
            } else if (pmSortState.key === "modified") {
                const aVal = Date.parse(a.modified_at || "") || 0;
                const bVal = Date.parse(b.modified_at || "") || 0;
                result = aVal - bVal;
            }

            if (result === 0) {
                const aIndex = Number.isInteger(a._pmOriginalIndex) ? a._pmOriginalIndex : 0;
                const bIndex = Number.isInteger(b._pmOriginalIndex) ? b._pmOriginalIndex : 0;
                result = aIndex - bIndex;
            }

            return result * direction;
        });
    }

    function updateSortHeaders() {
        document.querySelectorAll(".pm-sort-header[data-sort-key]").forEach((btn) => {
            const key = btn.getAttribute("data-sort-key");
            const isActive = key === pmSortState.key;
            btn.classList.toggle("active", isActive);
            btn.setAttribute("aria-sort", isActive ? (pmSortState.direction === "asc" ? "ascending" : "descending") : "none");
            const indicator = btn.querySelector(".pm-sort-indicator");
            if (indicator) {
                indicator.textContent = isActive ? (pmSortState.direction === "asc" ? "^" : "v") : "";
            }
        });
    }

    function wireDropdowns() {
        const dropdownToggles = document.querySelectorAll(".pm-dropdown-toggle");
        if (!dropdownToggles.length) return;

        dropdownToggles.forEach((btn) => {
            if (btn.dataset.pmBound === "1") return;
            btn.dataset.pmBound = "1";

            btn.addEventListener("click", (event) => {
                event.stopPropagation();
                const wrapper = btn.closest(".pm-dropdown");
                if (!wrapper) return;
                const menu = wrapper.querySelector(".pm-dropdown-menu");
                if (!menu) return;
                const isOpen = menu.classList.contains("show");

                // Close any other open menus and reset their inline styles
                document.querySelectorAll(".pm-dropdown-menu.show").forEach((openMenu) => {
                    openMenu.classList.remove("show");
                    openMenu.style.position = "";
                    openMenu.style.top = "";
                    openMenu.style.left = "";
                    openMenu.style.minWidth = "";
                });

                if (!isOpen) {
                    // Show the menu and position it as a fixed overlay so it
                    // is not clipped by the table's scroll container.
                    menu.classList.add("show");

                    const buttonRect = btn.getBoundingClientRect();

                    menu.style.position = "fixed";
                    menu.style.left = `${Math.round(buttonRect.left)}px`;
                    menu.style.minWidth = `${Math.round(buttonRect.width)}px`;

                    // Temporarily set top to compute height, then decide whether
                    // to open below or above the button based on viewport space.
                    menu.style.top = `${Math.round(buttonRect.bottom + 4)}px`;
                    const menuRect = menu.getBoundingClientRect();
                    const viewportHeight = window.innerHeight || document.documentElement.clientHeight || 0;
                    const spaceBelow = viewportHeight - buttonRect.bottom;
                    const spaceAbove = buttonRect.top;

                    let top;
                    if (spaceBelow >= menuRect.height + 8 || spaceBelow >= spaceAbove) {
                        // Open below the button
                        top = buttonRect.bottom + 4;
                    } else {
                        // Open above the button
                        top = buttonRect.top - menuRect.height - 4;
                    }

                    // Clamp within viewport bounds with a small margin
                    const margin = 4;
                    top = Math.max(margin, Math.min(top, viewportHeight - menuRect.height - margin));
                    menu.style.top = `${Math.round(top)}px`;
                }
            });
        });

        if (!document.body.dataset.pmDropdownGlobalBound) {
            document.body.dataset.pmDropdownGlobalBound = "1";
            document.addEventListener("click", () => {
                document.querySelectorAll(".pm-dropdown-menu.show").forEach((openMenu) => {
                    openMenu.classList.remove("show");
                    openMenu.style.position = "";
                    openMenu.style.top = "";
                    openMenu.style.left = "";
                    openMenu.style.minWidth = "";
                });
            });
        }

        document.querySelectorAll(".pm-dropdown-menu").forEach((menu) => {
            if (menu.dataset.pmMenuBound === "1") return;
            menu.dataset.pmMenuBound = "1";
            menu.addEventListener("click", (event) => {
                event.stopPropagation();
            });
        });

        document.querySelectorAll(".pm-download-check").forEach((check) => {
            if (check.dataset.pmCheckBound === "1") return;
            check.dataset.pmCheckBound = "1";
            check.addEventListener("change", () => {
                updateZipButtonState(check.closest(".pm-dropdown-menu"));
            });
        });

        document.querySelectorAll(".pm-download-zip-btn").forEach((btn) => {
            if (btn.dataset.pmZipBound === "1") return;
            btn.dataset.pmZipBound = "1";
            btn.addEventListener("click", () => {
                const row = btn.closest("tr");
                const menu = btn.closest(".pm-dropdown-menu");
                if (!row || !menu) return;
                const projectName = row.dataset.projectFilename;
                const selectedFiles = getSelectedDownloadFiles(menu);
                if (!projectName || selectedFiles.length === 0) return;

                downloadSelectedAsZip(projectName, selectedFiles, btn);
            });
        });

        document.querySelectorAll(".pm-download-file[data-download-filename]").forEach((item) => {
            if (item.dataset.pmBound === "1") return;
            item.dataset.pmBound = "1";

            item.addEventListener("click", (event) => {
                event.stopPropagation();
                const row = item.closest("tr");
                if (!row) return;
                const projectName = row.dataset.projectFilename;
                const encodedFile = item.getAttribute("data-download-filename") || "";
                if (!projectName || !encodedFile) return;

                const url = `/user_files/${encodeURIComponent(projectName)}/${encodedFile}`;
                window.open(url, "_blank");
            });
        });
    }

    function getSelectedDownloadFiles(menu) {
        if (!menu) return [];
        return Array.from(menu.querySelectorAll(".pm-download-check:checked"))
            .map((check) => decodeURIComponent(check.value || ""))
            .filter(Boolean);
    }

    function updateZipButtonState(menu) {
        if (!menu) return;
        const btn = menu.querySelector(".pm-download-zip-btn");
        if (!btn) return;
        const selectedCount = getSelectedDownloadFiles(menu).length;
        btn.disabled = selectedCount === 0;
        btn.textContent = selectedCount > 1 ? `Download ${selectedCount} as ZIP` : "Download ZIP";
    }

    function downloadSelectedAsZip(projectName, filenames, button) {
        const previousText = button.textContent;
        button.disabled = true;
        button.textContent = "Preparing...";

        fetchJson(`/user_files/${encodeURIComponent(projectName)}/download_zip`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ filenames }),
        })
            .then(async (resp) => {
                if (!resp.ok) {
                    const data = await resp.json().catch(() => ({}));
                    throw new Error(data.error || "Zip download failed");
                }
                return resp.blob();
            })
            .then((blob) => {
                const url = URL.createObjectURL(blob);
                const link = document.createElement("a");
                link.href = url;
                link.download = `${projectName || "project"}_files.zip`;
                document.body.appendChild(link);
                link.click();
                link.remove();
                URL.revokeObjectURL(url);
            })
            .catch((err) => {
                if (err && err.message === "Session expired") {
                    return;
                }
                console.error("[ProjectManagerPanel] Zip download failed:", err);
                window.alert(err.message || "Unable to download selected files as ZIP.");
            })
            .finally(() => {
                button.textContent = previousText;
                updateZipButtonState(button.closest(".pm-dropdown-menu"));
            });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", initPanel);
    } else {
        initPanel();
    }
})();

// =============== TLE Status Display Functions ===============

/**
 * Calculate and display the age of saved TLEs
 * @param {Object} savedTles - The saved_tles object from project
 */
function updateTleStatusDisplay(savedTles) {
    const statusEl = document.getElementById('tle-status');
    const optionsEl = document.getElementById('tle-options');
    const warningEl = document.getElementById('tle-warning');

    if (!statusEl || !savedTles?.captured_at) return;

    // Calculate age
    const capturedDate = new Date(savedTles.captured_at);
    const now = new Date();
    const ageMs = now - capturedDate;
    const ageHours = ageMs / (1000 * 60 * 60);

    // Format age string
    let ageStr;
    if (ageHours < 1) {
        const ageMins = Math.floor(ageMs / (1000 * 60));
        ageStr = `${ageMins} minute${ageMins !== 1 ? 's' : ''} ago`;
    } else if (ageHours < 24) {
        const hours = Math.floor(ageHours);
        ageStr = `${hours} hour${hours !== 1 ? 's' : ''} ago`;
    } else {
        const days = Math.floor(ageHours / 24);
        ageStr = `${days} day${days !== 1 ? 's' : ''} ago`;
    }

    // Update status display
    const count = savedTles.satellites?.length || 0;
    statusEl.textContent = `${count} saved TLEs from ${savedTles.provider || savedTles.tle_source || savedTles.source || 'API'} (captured ${ageStr})`;
    statusEl.style.display = '';

    // Show options (use saved vs fetch fresh)
    if (optionsEl) {
        optionsEl.style.display = '';
        const source = savedTles.source || window.currentProjectTles?.source || document.getElementById('live_source_select')?.value || 'category';
        const savedLabel = document.querySelector('label[for="use_saved_tles"] span') || document.querySelector('#use_saved_tles')?.closest('label')?.querySelector('span');
        const freshLabel = document.querySelector('label[for="use_fresh_tles"]') || document.querySelector('#use_fresh_tles')?.closest('label');
        if (savedLabel) {
            savedLabel.textContent = source === 'tle_list'
                ? 'Use saved uploaded TLE file'
                : 'Use saved TLEs (for exact reproducibility)';
        }
        if (freshLabel) {
            freshLabel.style.display = source === 'tle_list' ? 'none' : '';
        }
        // Default to using saved TLEs
        const useSavedRadio = document.getElementById('use_saved_tles');
        if (useSavedRadio) useSavedRadio.checked = true;
    }

    // Show warning if TLEs are stale (>24 hours)
    if (warningEl) {
        if (ageHours > 24) {
            warningEl.textContent = `Warning: TLEs are ${Math.floor(ageHours / 24)} day(s) old. Consider fetching fresh TLEs for accurate positions.`;
            warningEl.style.display = '';
        } else {
            warningEl.style.display = 'none';
        }
    }
}

/**
 * Hide TLE status display when no saved TLEs
 */
function hideTleStatusDisplay() {
    const statusEl = document.getElementById('tle-status');
    const optionsEl = document.getElementById('tle-options');
    const warningEl = document.getElementById('tle-warning');

    if (statusEl) statusEl.style.display = 'none';
    if (optionsEl) optionsEl.style.display = 'none';
    if (warningEl) warningEl.style.display = 'none';
}

/**
 * Show replay options when project has recorded session
 * @param {Object} sessionData - Replay session info from project
 */
function showReplayOptions(sessionData) {
    console.log('[ProjectManager] showReplayOptions called with:', sessionData);
    const container = document.getElementById('replay-options');
    const infoText = document.getElementById('replay-info-text');

    console.log('[ProjectManager] replay-options element:', container);
    console.log('[ProjectManager] replay-info-text element:', infoText);

    if (!container || !infoText) {
        console.error('[ProjectManager] Missing replay UI elements!');
        return;
    }

    // Clear any error state
    container.classList.remove('replay-error');

    // Ensure replay choices are visible
    const choices = container.querySelector('.replay-choices');
    if (choices) choices.style.display = '';

    // Reset section label
    const label = container.querySelector('.section-label');
    if (label) label.textContent = 'Recorded Session Available';

    // Build info text
    const date = new Date(sessionData.epoch_iso);
    const duration = sessionData.num_timesteps * sessionData.step_s;
    const durationMin = Math.round(duration / 60);

    let infoLines = [
        `${sessionData.num_timesteps} timesteps, ${durationMin} min duration`,
        `Recorded: ${date.toLocaleDateString()} ${date.toLocaleTimeString()}`
    ];

    // Add RF settings if available
    const rf = sessionData.rf_settings;
    if (rf) {
        const features = [];
        if (rf.clutter_mode === 'worldcover_p2108_p833') features.push('Clutter');
        if (rf.atmospheric_mode && rf.atmospheric_mode !== 'disable') {
            features.push(`Atm: ${rf.atmospheric_mode}`);
        }
        if (rf.antenna_model) features.push(`Antenna: ${rf.antenna_model}`);
        if (features.length > 0) {
            infoLines.push(`Settings: ${features.join(', ')}`);
        }
    }

    infoText.innerHTML = infoLines.join('<br>');
    container.style.display = 'block';

    // Default to replay mode and lock tabs
    const replayRadio = document.querySelector('input[name="replay_mode"][value="replay"]');
    if (replayRadio) {
        replayRadio.checked = true;
        updateReplayModeTabs('replay');
    }

    // Add event listeners for replay mode changes
    document.querySelectorAll('input[name="replay_mode"]').forEach(radio => {
        radio.addEventListener('change', (e) => {
            updateReplayModeTabs(e.target.value);
        });
    });
}

/**
 * Show error message when replay file is corrupted
 * @param {Object} errorInfo - Error information object
 */
function showReplayError(errorInfo) {
    const container = document.getElementById('replay-options');
    const infoText = document.getElementById('replay-info-text');

    if (!container || !infoText) return;

    // Reset any previous state and add error class
    container.classList.remove('replay-error');
    container.classList.add('replay-error');

    // Show error state
    infoText.innerHTML = `
        <span class="error-icon">&#9888;</span>
        Recording file is corrupted and cannot be played.<br>
        <span class="error-details">${errorInfo.message}</span>
    `;

    // Hide the replay mode radio buttons
    const choices = container.querySelector('.replay-choices');
    if (choices) choices.style.display = 'none';

    // Update section label
    const label = container.querySelector('.section-label');
    if (label) label.textContent = 'Recording Unavailable';

    container.style.display = 'block';

    // Unlock tabs since replay is not available
    updateReplayModeTabs(null);
}

function hideReplayOptions() {
    const container = document.getElementById('replay-options');
    if (container) {
        container.style.display = 'none';
        container.classList.remove('replay-error');
    }
    document.querySelectorAll('input[name="replay_mode"]').forEach(radio => {
        radio.checked = false;
    });

    // Unlock tabs when replay options are hidden
    updateReplayModeTabs(null);
}

/**
 * Update tab locking based on replay mode selection
 * @param {string|null} replayMode - 'replay', 'resimulate', 'fresh', or null to unlock
 */
function updateReplayModeTabs(replayMode) {
    const rfTab = document.querySelector('[data-tab="rf"]');
    const analysisTab = document.querySelector('[data-tab="analysis"]');
    const rfContent = document.getElementById('rf-tab');
    const analysisContent = document.getElementById('analysis-tab');

    // Guard clause - don't break if elements are missing
    if (!rfTab || !analysisTab) return;

    // Only lock tabs if replay options are visible and replay mode is selected
    const replayOptions = document.getElementById('replay-options');
    const shouldLock = replayMode === 'replay' &&
                       replayOptions &&
                       replayOptions.style.display !== 'none';

    if (shouldLock) {
        // Disable tabs
        rfTab.classList.add('disabled');
        analysisTab.classList.add('disabled');
        rfTab.setAttribute('title', 'Parameters locked for replay mode');
        analysisTab.setAttribute('title', 'Parameters locked for replay mode');

        // Add overlay to tab content
        if (rfContent) rfContent.classList.add('locked-for-replay');
        if (analysisContent) analysisContent.classList.add('locked-for-replay');
    } else {
        // Re-enable tabs
        rfTab.classList.remove('disabled');
        analysisTab.classList.remove('disabled');
        rfTab.removeAttribute('title');
        analysisTab.removeAttribute('title');

        if (rfContent) rfContent.classList.remove('locked-for-replay');
        if (analysisContent) analysisContent.classList.remove('locked-for-replay');
    }
}

/**
 * Store TLEs from API response for later saving with project
 * Called from coverage/point analysis viewers after successful TLE fetch
 * @param {Array} tles - Array of TLE objects from API
 * @param {string} source - TLE source (celestrak or n2yo)
 */
window.storeFetchedTles = function(tles, source) {
    if (!tles || tles.length === 0) return;

    const categoryRaw = document.querySelector('[name="live_constellation"]')?.value;
    window.currentProjectTles = {
        captured_at: new Date().toISOString(),
        provider: source,
        source: 'category',
        tle_source: source,
        category_id: categoryRaw ? parseInt(categoryRaw, 10) : null,
        satellites: tles
    };
    console.log(`[ProjectManager] Stored ${tles.length} TLEs for project save`);
};

// The settings each run was started with, by the run_token of the viewer that
// runs it, so a save stores a run's results with that run's own settings and
// not with the form as it is at save time (which may have been edited since).
const runConfigsByToken = new Map();
const RUN_CONFIGS_KEPT = 20;
let latestRunToken = null;
// The pending /remember_run_settings POST of each token, so the caller can let
// it reach the server before the viewer starts the run.
const runSettingsPosts = new Map();

/**
 * Record the settings a run is about to start with and return its run_token,
 * which the caller puts in the viewer's URL. The viewer hands the token back
 * with its run id (storeCurrentRunId), which pairs the two.
 */
window.rememberRunConfig = function(config) {
    const runToken = `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
    let snapshot = null;
    try {
        snapshot = config ? JSON.parse(JSON.stringify(config)) : null;
    } catch (err) {
        console.warn('[ProjectManager] Could not record the run settings:', err);
    }
    runConfigsByToken.set(runToken, snapshot);
    while (runConfigsByToken.size > RUN_CONFIGS_KEPT) {
        runConfigsByToken.delete(runConfigsByToken.keys().next().value);
    }
    latestRunToken = runToken;
    window.currentProjectRunId = null;
    window.currentProjectRunConfig = null;
    // The server keeps them too, by the same token, and a save of the run
    // writes its copy: the browser's may be lost to a reload or overtaken by
    // another viewer before the save.
    if (snapshot && typeof fetch === 'function') {
        let request;
        try {
            request = fetch('/remember_run_settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ run_token: runToken, settings: snapshot })
            });
        } catch (err) {
            request = Promise.reject(err);
        }
        const post = Promise.resolve(request)
            .catch(err => console.warn('[ProjectManager] Could not record the run settings on the server:', err))
            .finally(() => runSettingsPosts.delete(runToken));
        runSettingsPosts.set(runToken, post);
    }
    return runToken;
};

/**
 * Resolves once the settings recorded for runToken have reached the server
 * (or failed to), or after timeoutMs, whichever is first; never rejects.
 */
window.whenRunSettingsRecorded = function(runToken, timeoutMs = 3000) {
    const post = runSettingsPosts.get(runToken);
    if (!post) return Promise.resolve();
    return Promise.race([post, new Promise(resolve => setTimeout(resolve, timeoutMs))]);
};

window.storeCurrentRunId = function(runId, runToken) {
    if (typeof runId !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(runId)) return;
    if (runToken && latestRunToken !== null) {
        // Only the run this page started last is the one a save names: a slower
        // or reloaded viewer of an earlier run must not take its place.
        if (runToken !== latestRunToken) return;
        window.currentProjectRunId = runId;
        window.currentProjectRunConfig = runConfigsByToken.get(runToken) || null;
        return;
    }
    // A viewer this page did not start with a token (or a page reloaded since):
    // its run is saved as before, with the form's settings.
    window.currentProjectRunId = runId;
    window.currentProjectRunConfig = null;
};

/**
 * Record the form's settings for a viewer this page opens without
 * openViewerWithConfig (a replay) and return its run_token as a query
 * parameter, starting with sep ('?' or '&').
 */
function runTokenQuery(sep) {
    let config = null;
    try {
        config = collectFormData();
    } catch (err) {
        console.warn('[ProjectManager] Could not read the form for the run settings:', err);
    }
    return `${sep}run_token=${encodeURIComponent(window.rememberRunConfig(config))}`;
}
window.runTokenQuery = runTokenQuery;

function stableJson(value) {
    if (Array.isArray(value)) return `[${value.map(stableJson).join(',')}]`;
    if (value && typeof value === 'object') {
        return `{${Object.keys(value).filter(key => value[key] !== undefined).sort()
            .map(key => `${JSON.stringify(key)}:${stableJson(value[key])}`).join(',')}}`;
    }
    return JSON.stringify(value === undefined ? null : value);
}

// The run's settings for comparison with the form: the live TLEs are captured
// while the run plays, after it started, so they are not a setting it ran with.
function runSettingsForCompare(config) {
    const copy = JSON.parse(JSON.stringify(config || {}));
    if (copy.constellation && copy.constellation.live) delete copy.constellation.live.saved_tles;
    return stableJson(copy);
}

/**
 * What a save of a bound run writes as its configuration: the run's own
 * settings, with the live TLEs captured during the run (from the form) when
 * the run was a live one. null when the run's settings are not known.
 */
function runConfigForSave(formData) {
    const runConfig = window.currentProjectRunConfig;
    if (!runConfig) return null;
    const config = JSON.parse(JSON.stringify(runConfig));
    const savedTles = formData?.constellation?.live?.saved_tles;
    if (config.constellation?.live) {
        delete config.constellation.live.saved_tles;
        if (config.constellation.mode === 'live' && formData?.constellation?.mode === 'live' && savedTles) {
            config.constellation.live.saved_tles = savedTles;
        }
    }
    return config;
}

/**
 * Check if we should use saved TLEs for simulation
 * @returns {boolean}
 */
window.shouldUseSavedTles = function() {
    const useSavedRadio = document.getElementById('use_saved_tles');
    if (!useSavedRadio?.checked || !window.currentProjectTles?.satellites?.length) {
        return false;
    }

    const liveSource = document.getElementById('live_source_select')?.value || 'category';
    if (liveSource === 'tle_list' || liveSource === 'ids_names') {
        return window.currentProjectTles.source === liveSource;
    }

    const selectedCategory = parseInt(document.querySelector('[name="live_constellation"]')?.value || '', 10);
    const savedCategory = parseInt(window.currentProjectTles.category_id ?? window.currentProjectTles.constellation ?? '', 10);
    if (!Number.isFinite(savedCategory)) {
        console.warn('[ProjectManager] Ignoring saved TLEs without category metadata; fetching fresh TLEs.');
        return false;
    }
    if (Number.isFinite(selectedCategory) && savedCategory !== selectedCategory) {
        console.warn(`[ProjectManager] Ignoring saved TLEs for category ${savedCategory}; selected category is ${selectedCategory}.`);
        return false;
    }

    const selectedSource = document.querySelector('[name="tle_source"]')?.value || 'celestrak';
    const savedSource = window.currentProjectTles.tle_source || window.currentProjectTles.provider || window.currentProjectTles.source;
    if (savedSource && savedSource !== selectedSource) {
        console.warn(`[ProjectManager] Ignoring saved TLEs from ${savedSource}; selected source is ${selectedSource}.`);
        return false;
    }

    return true;
};

/**
 * Get saved TLEs for pre-loading
 * @returns {Array|null}
 */
window.getSavedTles = function() {
    if (window.shouldUseSavedTles()) {
        return window.currentProjectTles.satellites;
    }
    return null;
};

/**
 * Get saved TLEs with metadata (including captured_at timestamp)
 * Used for TLE reproducibility metadata. Propagation uses scenario_epoch
 * or the resolved scenario epoch, never captured_at.
 * @returns {Object|null} {satellites: Array, captured_at: string} or null
 */
window.getSavedTlesWithMetadata = function() {
    if (window.shouldUseSavedTles()) {
        return {
            satellites: window.currentProjectTles.satellites,
            captured_at: window.currentProjectTles.captured_at,
            category_id: window.currentProjectTles.category_id ?? window.currentProjectTles.constellation ?? null,
            tle_source: window.currentProjectTles.tle_source || window.currentProjectTles.provider || window.currentProjectTles.source || null
        };
    }
    return null;
};

// =============== Footprint Replay Functions ===============

/**
 * Show footprint replay options when project has recorded footprint session
 * @param {Object} sessionData - Footprint replay session info
 */
function showFootprintReplayOptions(sessionData) {
    console.log('[ProjectManager] showFootprintReplayOptions called with:', sessionData);
    const container = document.getElementById('footprint-replay-options');
    const infoText = document.getElementById('footprint-replay-info-text');

    if (!container || !infoText) {
        console.warn('[ProjectManager] Footprint replay UI elements not found');
        return;
    }

    const date = new Date(sessionData.epoch_iso);
    const duration = sessionData.num_timesteps * sessionData.step_s;
    const durationMin = Math.round(duration / 60);

    let infoLines = [
        `${sessionData.num_timesteps} timesteps, ${durationMin} min duration`,
        `Recorded: ${date.toLocaleDateString()} ${date.toLocaleTimeString()}`,
        `Rx Threshold: ${sessionData.rx_power_threshold_dbm} dBm`
    ];

    infoText.innerHTML = infoLines.join('<br>');
    const constMode = document.querySelector('input[name="const_mode"]:checked')?.value;
    const analysisMode = document.querySelector('input[name="analysis_mode"]:checked')?.value;
    const shouldShow = constMode === 'live' && analysisMode === 'footprint';
    container.style.display = shouldShow ? 'block' : 'none';

    // Default to replay mode
    const replayRadio = document.querySelector('input[name="footprint_replay_mode"][value="replay"]');
    if (replayRadio && shouldShow) {
        replayRadio.checked = true;
    } else {
        document.querySelectorAll('input[name="footprint_replay_mode"]').forEach(radio => {
            radio.checked = false;
        });
    }
}

/**
 * Hide footprint replay options
 */
function hideFootprintReplayOptions() {
    const container = document.getElementById('footprint-replay-options');
    if (container) {
        container.style.display = 'none';
    }
    document.querySelectorAll('input[name="footprint_replay_mode"]').forEach(radio => {
        radio.checked = false;
    });
}

/**
 * Load footprint replay data and open viewer
 * @param {string} projectName - Project name to load replay from
 */
function loadFootprintReplay(projectName) {
    console.log('[ProjectManager] Loading footprint replay for:', projectName);

    fetch(`/load_footprint_replay/${encodeURIComponent(projectName)}`, {
        method: 'POST'
    })
    .then(r => r.json())
    .then(data => {
        if (data.success) {
            console.log(`[ProjectManager] Loaded ${data.num_timesteps} footprint replay timesteps`);
            window.open(`/footprint?replay_mode=1${runTokenQuery('&')}`, '_blank');
        } else {
            alert('Failed to load footprint replay: ' + (data.error || 'Unknown error'));
        }
    })
    .catch(err => {
        console.error('[ProjectManager] Footprint replay load error:', err);
        alert('Failed to load footprint replay: ' + err.message);
    });
}
const input = document.getElementById('projectNameInput');

input.addEventListener('input', () => {
    input.classList.remove('input-error');
});
// Expose footprint replay functions
window.loadFootprintReplay = loadFootprintReplay;
