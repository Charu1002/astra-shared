/**
 * Form Manager - Tab switching, mode toggles, form handling
 * Extracted from templates.py
 */

// Helper function to get the route for a given analysis mode
function getRouteForAnalysisMode(analysisMode) {
    if (analysisMode === 'point') return '/view';
    if (analysisMode === 'coverage') return '/globe';
    if (analysisMode === 'footprint') return '/footprint';
    return '/view'; // Default fallback
}

function getCurrentLiveCategoryId() {
    const raw = document.querySelector('[name="live_constellation"]')?.value;
    const value = Number(raw);
    return Number.isFinite(value) ? value : null;
}

const N2YO_UNSUPPORTED_OPERATOR_GEO_CATEGORY_IDS = new Set(['101', '102', '103', '104']);
const N2YO_GEO_COMSAT_CATEGORY_IDS = new Set(['100', '101', '102', '103', '104']);
const LIVE_GEO_COMSAT_VALUES = new Set(['geo', 'ses', 'intelsat', 'eutelsat', 'telesat', '100', '101', '102', '103', '104']);
const N2YO_UNSUPPORTED_OPERATOR_GEO_MESSAGE = 'N2YO supports GEO All Active, but not operator-specific GEO subcategories. Please use CelesTrak for Intelsat, SES, Eutelsat, and Telesat.';

function setRunButtonDisabled(disabled, reason = '') {
    const button = document.getElementById('runSimBtn');
    if (!button) return;
    button.disabled = disabled;
    if (reason) {
        button.dataset.disabledReason = reason;
    } else {
        delete button.dataset.disabledReason;
    }
}

function restoreSavedConstellationSelection() {
    const select = document.getElementById('live_constellation_select');
    if (!select) return;

    const savedId = select.dataset.pendingValue;
    if (!savedId) {
        if (select.options.length > 0 && !select.value) select.selectedIndex = 0;
        return;
    }

    const match = select.querySelector(`option[value="${CSS.escape(String(savedId))}"]`);
    if (match) {
        select.value = String(savedId);
    } else if (select.options.length > 0) {
        console.warn(`Saved category ID ${savedId} not found in category registry. Defaulting to first option.`);
        select.selectedIndex = 0;
    }
    delete select.dataset.pendingValue;
    syncLiveCategoryPickerFromSelect(select);
}

function getFloatingPickerMenu(picker) {
    return picker?.id ? document.querySelector(`[data-picker-owner="${CSS.escape(picker.id)}"]`) : null;
}

function positionFloatingPickerMenu(picker, menu) {
    const button = picker?.querySelector('button[aria-haspopup="listbox"]');
    if (!button || !menu) return;

    const rect = button.getBoundingClientRect();
    const margin = 8;
    const viewportGap = 12;
    const spaceBelow = window.innerHeight - rect.bottom - viewportGap;
    const spaceAbove = rect.top - viewportGap;
    const openAbove = spaceBelow < 180 && spaceAbove > spaceBelow;
    const maxHeight = Math.max(140, Math.min(320, (openAbove ? spaceAbove : spaceBelow) - margin));

    menu.style.position = 'fixed';
    menu.style.left = `${rect.left}px`;
    menu.style.width = `${rect.width}px`;
    menu.style.maxHeight = `${maxHeight}px`;
    menu.style.top = openAbove ? 'auto' : `${rect.bottom + margin}px`;
    menu.style.bottom = openAbove ? `${window.innerHeight - rect.top + margin}px` : 'auto';
}

function setFloatingPickerOpen(picker, open) {
    if (!picker) return;
    const menu = getFloatingPickerMenu(picker);
    const button = picker.querySelector('button[aria-haspopup="listbox"]');
    picker.classList.toggle('open', open);
    menu?.classList.toggle('open', open);
    button?.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) positionFloatingPickerMenu(picker, menu);
}

function toggleFloatingPicker(picker) {
    setFloatingPickerOpen(picker, !picker.classList.contains('open'));
}

function movePickerMenuToFloatingLayer(picker, menu) {
    if (!picker || !menu) return;
    menu.dataset.pickerOwner = picker.id;
    document.body.appendChild(menu);
}

function pickerContainsEvent(picker, event) {
    const menu = getFloatingPickerMenu(picker);
    return Boolean(picker?.contains(event.target) || menu?.contains(event.target));
}

function repositionOpenFloatingPickers() {
    document.querySelectorAll('.live-category-picker.open, .country-preset-picker.open, .state-preset-picker.open, .city-preset-picker.open').forEach(picker => {
        positionFloatingPickerMenu(picker, getFloatingPickerMenu(picker));
    });
}

function getLiveCategoryOptionRows(select) {
    const rows = [];
    select.querySelectorAll('optgroup').forEach(group => {
        rows.push({ type: 'group', label: group.label });
        group.querySelectorAll('option').forEach(option => {
            rows.push({
                type: 'option',
                label: option.textContent,
                value: option.value,
                group: group.label,
            });
        });
    });
    return rows;
}

function syncLiveCategoryPickerFromSelect(select) {
    const picker = document.getElementById('live_category_picker');
    if (!picker || !select) return;
    const selected = select.selectedOptions[0];
    const label = picker.querySelector('.live-category-picker-label');
    const meta = picker.querySelector('.live-category-picker-meta');
    if (label) label.textContent = selected?.textContent || 'Select constellation';
    if (meta) meta.textContent = selected?.parentElement?.label || '';

    getFloatingPickerMenu(picker)?.querySelectorAll('[data-category-value]').forEach(item => {
        const active = item.dataset.categoryValue === select.value;
        const option = select.querySelector(`option[value="${CSS.escape(item.dataset.categoryValue)}"]`);
        const disabled = Boolean(option?.disabled);
        item.classList.toggle('active', active);
        item.classList.toggle('disabled', disabled);
        item.setAttribute('aria-selected', active ? 'true' : 'false');
        item.setAttribute('aria-disabled', disabled ? 'true' : 'false');
        item.disabled = disabled;
    });
}

function closeLiveCategoryPicker() {
    const picker = document.getElementById('live_category_picker');
    setFloatingPickerOpen(picker, false);
}

function buildLiveCategoryPicker(select) {
    const field = select.closest('.field');
    if (!field || document.getElementById('live_category_picker')) return;

    const picker = document.createElement('div');
    picker.className = 'live-category-picker';
    picker.id = 'live_category_picker';
    picker.innerHTML = `
        <button type="button" class="live-category-picker-button" aria-haspopup="listbox" aria-expanded="false">
            <span>
                <span class="live-category-picker-label">Select constellation</span>
                <span class="live-category-picker-meta"></span>
            </span>
            <span class="live-category-picker-chevron">⌄</span>
        </button>
        <div class="live-category-picker-menu" role="listbox"></div>
    `;

    const menu = picker.querySelector('.live-category-picker-menu');
    movePickerMenuToFloatingLayer(picker, menu);
    getLiveCategoryOptionRows(select).forEach(row => {
        if (row.type === 'group') {
            const header = document.createElement('div');
            header.className = 'live-category-picker-group';
            header.textContent = row.label;
            menu.appendChild(header);
            return;
        }

        const item = document.createElement('button');
        item.type = 'button';
        item.className = 'live-category-picker-option';
        item.dataset.categoryValue = row.value;
        item.setAttribute('role', 'option');
        item.textContent = row.label;
        item.addEventListener('click', () => {
            if (item.disabled) return;
            select.value = row.value;
            select.dispatchEvent(new Event('change', { bubbles: true }));
            syncLiveCategoryPickerFromSelect(select);
            closeLiveCategoryPicker();
        });
        menu.appendChild(item);
    });

    picker.querySelector('.live-category-picker-button').addEventListener('click', () => {
        toggleFloatingPicker(picker);
    });

    field.appendChild(picker);
    select.addEventListener('change', () => syncLiveCategoryPickerFromSelect(select));
    syncLiveCategoryPickerFromSelect(select);
}

function getCityPresetOptionRows(select) {
    const rows = [];
    select.querySelectorAll('optgroup').forEach(group => {
        rows.push({ type: 'group', label: group.label });
        group.querySelectorAll('option').forEach(option => {
            rows.push({
                type: 'option',
                label: option.textContent,
                value: option.value,
                group: group.label,
            });
        });
    });
    return rows;
}

function syncCityPresetPickerFromSelect(select) {
    const picker = document.getElementById('city_preset_picker');
    if (!picker || !select) return;
    const selected = select.selectedOptions[0];
    const groupLabel = selected?.parentElement?.label || '';
    const cityLabel = selected?.textContent || 'Select city';
    const label = picker.querySelector('.city-preset-picker-label');
    if (label) label.textContent = groupLabel ? `${groupLabel} - ${cityLabel}` : cityLabel;

    getFloatingPickerMenu(picker)?.querySelectorAll('[data-city-value]').forEach(item => {
        const active = item.dataset.cityValue === select.value;
        item.classList.toggle('active', active);
        item.setAttribute('aria-selected', active ? 'true' : 'false');
    });
}

function closeCityPresetPicker() {
    const picker = document.getElementById('city_preset_picker');
    setFloatingPickerOpen(picker, false);
}

function getCountryPresetOptions(select) {
    return Array.from(select.options).map(option => ({
        label: option.textContent,
        value: option.value,
    }));
}

function syncCountryPresetPickerFromSelect(select) {
    const picker = document.getElementById('country_preset_picker');
    if (!picker || !select) return;
    const selected = select.selectedOptions[0];
    const label = picker.querySelector('.country-preset-picker-label');
    if (label) label.textContent = selected?.textContent || 'Select country';

    getFloatingPickerMenu(picker)?.querySelectorAll('[data-country-value]').forEach(item => {
        const active = item.dataset.countryValue === select.value;
        item.classList.toggle('active', active);
        item.setAttribute('aria-selected', active ? 'true' : 'false');
    });
}

function closeCountryPresetPicker() {
    const picker = document.getElementById('country_preset_picker');
    setFloatingPickerOpen(picker, false);
}

function getSelectOptionRows(select) {
    return Array.from(select.options).map(option => ({
        label: option.textContent,
        value: option.value,
    }));
}

function renderFlatPresetPickerOptions(select, menu, datasetKey, selectClass, syncFn, closeFn) {
    menu.innerHTML = '';
    getSelectOptionRows(select).forEach(row => {
        const item = document.createElement('button');
        item.type = 'button';
        item.className = selectClass;
        item.dataset[datasetKey] = row.value;
        item.setAttribute('role', 'option');
        item.textContent = row.label;
        item.addEventListener('click', () => {
            select.value = row.value;
            select.dispatchEvent(new Event('change', { bubbles: true }));
            syncFn(select);
            closeFn();
        });
        menu.appendChild(item);
    });
}

function buildCountryPresetPicker(select) {
    const field = select.closest('.field');
    if (!field || document.getElementById('country_preset_picker')) return;

    const picker = document.createElement('div');
    picker.className = 'country-preset-picker';
    picker.id = 'country_preset_picker';
    picker.innerHTML = `
        <button type="button" class="country-preset-picker-button" aria-haspopup="listbox" aria-expanded="false">
            <span class="country-preset-picker-label">Select country</span>
            <span class="country-preset-picker-chevron">⌄</span>
        </button>
        <div class="country-preset-picker-menu" role="listbox"></div>
    `;

    const menu = picker.querySelector('.country-preset-picker-menu');
    movePickerMenuToFloatingLayer(picker, menu);
    renderFlatPresetPickerOptions(select, menu, 'countryValue', 'country-preset-picker-option', syncCountryPresetPickerFromSelect, closeCountryPresetPicker);

    picker.querySelector('.country-preset-picker-button').addEventListener('click', () => {
        toggleFloatingPicker(picker);
    });

    field.appendChild(picker);
    select.addEventListener('change', () => syncCountryPresetPickerFromSelect(select));
    syncCountryPresetPickerFromSelect(select);
}

function syncStatePresetPickerFromSelect(select) {
    const picker = document.getElementById('state_preset_picker');
    if (!picker || !select) return;
    const selected = select.selectedOptions[0];
    const label = picker.querySelector('.state-preset-picker-label');
    if (label) label.textContent = selected?.textContent || 'Select state';

    getFloatingPickerMenu(picker)?.querySelectorAll('[data-state-value]').forEach(item => {
        const active = item.dataset.stateValue === select.value;
        item.classList.toggle('active', active);
        item.setAttribute('aria-selected', active ? 'true' : 'false');
    });
}

function closeStatePresetPicker() {
    const picker = document.getElementById('state_preset_picker');
    setFloatingPickerOpen(picker, false);
}

function refreshStatePresetPickerOptions(select) {
    const picker = document.getElementById('state_preset_picker');
    if (!picker || !select) return;
    const menu = getFloatingPickerMenu(picker);
    if (!menu) return;
    renderFlatPresetPickerOptions(select, menu, 'stateValue', 'state-preset-picker-option', syncStatePresetPickerFromSelect, closeStatePresetPicker);
    syncStatePresetPickerFromSelect(select);
}

function buildStatePresetPicker(select) {
    const field = select.closest('.field');
    if (!field || document.getElementById('state_preset_picker')) return;

    const picker = document.createElement('div');
    picker.className = 'state-preset-picker';
    picker.id = 'state_preset_picker';
    picker.innerHTML = `
        <button type="button" class="state-preset-picker-button" aria-haspopup="listbox" aria-expanded="false">
            <span class="state-preset-picker-label">Select state</span>
            <span class="state-preset-picker-chevron">⌄</span>
        </button>
        <div class="state-preset-picker-menu" role="listbox"></div>
    `;
    const menu = picker.querySelector('.state-preset-picker-menu');
    movePickerMenuToFloatingLayer(picker, menu);

    picker.querySelector('.state-preset-picker-button').addEventListener('click', () => {
        toggleFloatingPicker(picker);
    });

    field.appendChild(picker);
    select.addEventListener('change', () => syncStatePresetPickerFromSelect(select));
    refreshStatePresetPickerOptions(select);
}

function buildCityPresetPicker(select) {
    const field = select.closest('.field');
    if (!field || document.getElementById('city_preset_picker')) return;

    const picker = document.createElement('div');
    picker.className = 'city-preset-picker';
    picker.id = 'city_preset_picker';
    picker.innerHTML = `
        <button type="button" class="city-preset-picker-button" aria-haspopup="listbox" aria-expanded="false">
            <span class="city-preset-picker-label">Select city</span>
            <span class="city-preset-picker-chevron">⌄</span>
        </button>
        <div class="city-preset-picker-menu" role="listbox"></div>
    `;

    const menu = picker.querySelector('.city-preset-picker-menu');
    movePickerMenuToFloatingLayer(picker, menu);
    getCityPresetOptionRows(select).forEach(row => {
        if (row.type === 'group') {
            const header = document.createElement('div');
            header.className = 'city-preset-picker-group';
            header.textContent = row.label;
            menu.appendChild(header);
            return;
        }

        const item = document.createElement('button');
        item.type = 'button';
        item.className = 'city-preset-picker-option';
        item.dataset.cityValue = row.value;
        item.setAttribute('role', 'option');
        item.textContent = row.label;
        item.addEventListener('click', () => {
            select.value = row.value;
            select.dispatchEvent(new Event('change', { bubbles: true }));
            syncCityPresetPickerFromSelect(select);
            closeCityPresetPicker();
        });
        menu.appendChild(item);
    });

    picker.querySelector('.city-preset-picker-button').addEventListener('click', () => {
        toggleFloatingPicker(picker);
    });

    field.appendChild(picker);
    select.addEventListener('change', () => syncCityPresetPickerFromSelect(select));
    syncCityPresetPickerFromSelect(select);
}

function getCoveragePresetType() {
    return normalizeCoveragePresetType(getCoverageAreaMode());
}

function getCoverageAreaMode() {
    return document.querySelector('[name="area_of_interest_mode"]')?.value || 'country_preset';
}

const COVERAGE_PRESET_DEFAULTS = {
    country: { gridGranularityKm: '25', minElevationDeg: '10' },
    city: { gridGranularityKm: '2', minElevationDeg: '10' },
    polygon: { gridGranularityKm: '25', minElevationDeg: '10' },
};
const coveragePresetValues = {
    country: { ...COVERAGE_PRESET_DEFAULTS.country },
    city: { ...COVERAGE_PRESET_DEFAULTS.city },
    polygon: { ...COVERAGE_PRESET_DEFAULTS.polygon },
};
let activeCoveragePresetType = 'country';
let coveragePresetValuesInitialized = false;

function normalizeCoveragePresetType(type) {
    if (type === 'city' || type === 'city_preset') return 'city';
    if (type === 'polygon') return 'polygon';
    return 'country';
}

function getCoverageGridGranularityInput() {
    return document.querySelector('[name="grid_granularity_km"]');
}

function getCoverageMinElevationInput() {
    return document.querySelector('[name="coverage_min_el"]');
}

function applyCoveragePresetGranularity(value) {
    const gridInput = getCoverageGridGranularityInput();
    if (gridInput && value !== undefined && value !== null && value !== '') {
        gridInput.value = value;
        captureCoveragePresetValues(getCoveragePresetType());
    }
}

function captureCoveragePresetValues(type = activeCoveragePresetType) {
    const presetType = normalizeCoveragePresetType(type);
    const gridInput = getCoverageGridGranularityInput();
    const minElevationInput = getCoverageMinElevationInput();
    if (gridInput && gridInput.value !== '') {
        coveragePresetValues[presetType].gridGranularityKm = gridInput.value;
    }
    if (minElevationInput && minElevationInput.value !== '') {
        coveragePresetValues[presetType].minElevationDeg = minElevationInput.value;
    }
}

function restoreCoveragePresetValues(type) {
    const presetType = normalizeCoveragePresetType(type);
    const values = coveragePresetValues[presetType] || COVERAGE_PRESET_DEFAULTS[presetType];
    const gridInput = getCoverageGridGranularityInput();
    const minElevationInput = getCoverageMinElevationInput();
    if (gridInput) {
        gridInput.value = values.gridGranularityKm || COVERAGE_PRESET_DEFAULTS[presetType].gridGranularityKm;
    }
    if (minElevationInput) {
        minElevationInput.value = values.minElevationDeg || COVERAGE_PRESET_DEFAULTS[presetType].minElevationDeg;
    }
}

function readCoveragePresetValue(source, ...keys) {
    if (!source || typeof source !== 'object') return undefined;
    for (const key of keys) {
        if (source[key] !== undefined && source[key] !== null && source[key] !== '') {
            return String(source[key]);
        }
    }
    return undefined;
}

function setCoveragePresetValues(values, activeType = getCoveragePresetType()) {
    const normalizedActiveType = normalizeCoveragePresetType(activeType);
    const hasActiveValue = Boolean(values && typeof values === 'object' && values[normalizedActiveType]);
    if (values && typeof values === 'object') {
        ['country', 'city', 'polygon'].forEach(type => {
            const source = values[type];
            const grid = readCoveragePresetValue(source, 'gridGranularityKm', 'grid_granularity_km', 'granularity_km');
            const minEl = readCoveragePresetValue(source, 'minElevationDeg', 'min_elevation_deg', 'min_el');
            if (grid !== undefined) coveragePresetValues[type].gridGranularityKm = grid;
            if (minEl !== undefined) coveragePresetValues[type].minElevationDeg = minEl;
        });
    }

    activeCoveragePresetType = normalizedActiveType;
    coveragePresetValuesInitialized = true;
    if (hasActiveValue) restoreCoveragePresetValues(activeCoveragePresetType);
    else captureCoveragePresetValues(activeCoveragePresetType);
}

function getCoveragePresetValues() {
    captureCoveragePresetValues(getCoveragePresetType());
    return {
        country: { ...coveragePresetValues.country },
        city: { ...coveragePresetValues.city },
        polygon: { ...coveragePresetValues.polygon },
    };
}

function resetCoveragePresetValues() {
    coveragePresetValues.country = { ...COVERAGE_PRESET_DEFAULTS.country };
    coveragePresetValues.city = { ...COVERAGE_PRESET_DEFAULTS.city };
    coveragePresetValues.polygon = { ...COVERAGE_PRESET_DEFAULTS.polygon };
    activeCoveragePresetType = getCoveragePresetType();
    coveragePresetValuesInitialized = true;
    restoreCoveragePresetValues(activeCoveragePresetType);
}

function updateCoveragePresetTypeVisibility() {
    const mode = getCoverageAreaMode();
    const presetType = normalizeCoveragePresetType(mode);
    if (!coveragePresetValuesInitialized) {
        activeCoveragePresetType = presetType;
        coveragePresetValuesInitialized = true;
        captureCoveragePresetValues(presetType);
        if (presetType === 'city') {
            restoreCoveragePresetValues('city');
        }
    } else if (presetType !== activeCoveragePresetType) {
        captureCoveragePresetValues(activeCoveragePresetType);
        restoreCoveragePresetValues(presetType);
        activeCoveragePresetType = presetType;
    }

    const countryFields = document.getElementById('country-preset-fields');
    const cityFields = document.getElementById('city-preset-fields');
    if (countryFields) countryFields.style.display = mode === 'country_preset' ? '' : 'none';
    if (cityFields) cityFields.style.display = mode === 'city_preset' ? '' : 'none';

    document.querySelectorAll('#country-preset-fields input, #country-preset-fields select').forEach(input => {
        input.disabled = mode !== 'country_preset';
    });
    document.querySelectorAll('#city-preset-fields input, #city-preset-fields select').forEach(input => {
        input.disabled = mode !== 'city_preset';
    });
}

window.syncCityPresetPickerFromSelect = syncCityPresetPickerFromSelect;
window.updateCoveragePresetTypeVisibility = updateCoveragePresetTypeVisibility;
window.getCoveragePresetType = getCoveragePresetType;
window.getCoveragePresetValues = getCoveragePresetValues;
window.setCoveragePresetValues = setCoveragePresetValues;
window.resetCoveragePresetValues = resetCoveragePresetValues;

async function loadLiveCategories() {
    const select = document.getElementById('live_constellation_select');
    if (!select) return;

    try {
        const resp = await fetch('/api/live-categories');
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        const groups = Array.isArray(data.groups) ? data.groups : [];
        if (groups.length === 0) throw new Error('No category groups returned');

        select.innerHTML = '';
        for (const group of groups) {
            const optgroup = document.createElement('optgroup');
            optgroup.label = group.label;

            for (const option of group.options || []) {
                const opt = document.createElement('option');
                opt.value = String(option.id);
                opt.textContent = option.name;
                opt.dataset.providerGroup = option.provider_group;
                optgroup.appendChild(opt);
            }

            select.appendChild(optgroup);
        }

        restoreSavedConstellationSelection();
        select.disabled = false;
        buildLiveCategoryPicker(select);
        updateN2yoCategoryAvailability();
        setRunButtonDisabled(false);
    } catch (err) {
        select.innerHTML = '';
        const errOpt = document.createElement('option');
        errOpt.value = '';
        errOpt.disabled = true;
        errOpt.selected = true;
        errOpt.textContent = 'Failed to load constellations. Reload the page.';
        select.appendChild(errOpt);
        select.disabled = true;
        setRunButtonDisabled(true, 'categories_load_failed');
        console.error('Category load failed:', err);
    }
}

document.addEventListener('DOMContentLoaded', () => {
    if (window.LIVE_SOURCE_SELECTION_V2_ENABLED) {
        loadLiveCategories();
    }
    const citySelect = document.getElementById('city_preset');
    const countrySelect = document.getElementById('country_preset');
    const stateSelect = document.getElementById('state_preset');
    if (countrySelect) buildCountryPresetPicker(countrySelect);
    if (stateSelect) buildStatePresetPicker(stateSelect);
    if (citySelect) buildCityPresetPicker(citySelect);
    [getCoverageGridGranularityInput(), getCoverageMinElevationInput()].forEach(input => {
        input?.addEventListener('input', () => captureCoveragePresetValues(getCoveragePresetType()));
        input?.addEventListener('change', () => captureCoveragePresetValues(getCoveragePresetType()));
    });
    updateCoveragePresetTypeVisibility();
});

document.addEventListener('click', (event) => {
    const picker = document.getElementById('live_category_picker');
    if (picker && !pickerContainsEvent(picker, event)) {
        closeLiveCategoryPicker();
    }
    const cityPicker = document.getElementById('city_preset_picker');
    if (cityPicker && !pickerContainsEvent(cityPicker, event)) {
        closeCityPresetPicker();
    }
    const countryPicker = document.getElementById('country_preset_picker');
    if (countryPicker && !pickerContainsEvent(countryPicker, event)) {
        closeCountryPresetPicker();
    }
    const statePicker = document.getElementById('state_preset_picker');
    if (statePicker && !pickerContainsEvent(statePicker, event)) {
        closeStatePresetPicker();
    }
});

window.addEventListener('resize', repositionOpenFloatingPickers);
window.addEventListener('scroll', repositionOpenFloatingPickers, true);

document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('compute_mcs')?.addEventListener('change', updateDigitalLinkVisibility);
    document.getElementById('mcs_selection')?.addEventListener('change', event => {
        delete event.target.dataset.savedRawValue;
        delete event.target.dataset.savedRawJson;
        updateDigitalLinkVisibility();
    });
    document.querySelector('[name="shannon_attenuation_factor"]')?.addEventListener('input', event => {
        delete event.target.dataset.savedRawValue;
        delete event.target.dataset.savedRawJson;
        updateMcsThresholds();
    });
    document.querySelector('[name="overhead_percent"]')?.addEventListener('input', event => {
        delete event.target.dataset.savedRawValue;
        delete event.target.dataset.savedRawJson;
    });
    updateDigitalLinkVisibility();
    document.getElementById('compute_pfd')?.addEventListener('change', updatePfdVisibility);
    document.getElementById('pfd_limit_band')?.addEventListener('change', updatePfdVisibility);
    document.querySelector('[name="frequency_ghz"]')?.addEventListener('input', updatePfdVisibility);
    document.querySelector('[name="frequency_ghz"]')?.addEventListener('change', updatePfdVisibility);
    updatePfdVisibility();
});

function getLiveSourceMode() {
    return document.getElementById('live_source_select')?.value || 'category';
}

function setLiveTleStatus(message, isError = false) {
    const el = document.getElementById('live-tle-status');
    if (!el) return;
    el.textContent = message || '';
    el.style.display = message ? '' : 'none';
    el.classList.toggle('tle-status-error', Boolean(isError));
}

function friendlyIdsNamesLookupError(message, status = null) {
    const raw = String(message || '');
    if (status === 403 || /\b403\b/.test(raw) || /forbidden/i.test(raw)) {
        return 'Satellite lookup is currently blocked by the external data provider. Please try again later or use TLE List mode.';
    }
    return raw || 'Satellite lookup failed. Please try again later or use TLE List mode.';
}

function tokenizeLiveIdsNames(text) {
    const tokens = [];
    String(text || '').split(/[,;\n]+/).forEach(part => {
        const token = part.trim();
        if (!token) return;
        const pieces = token.split(/\s+/);
        if (pieces.length > 1 && pieces.every(piece => /^\d+$/.test(piece))) {
            tokens.push(...pieces);
        } else {
            tokens.push(token);
        }
    });
    return tokens;
}

function countDuplicateResolvedInputs(resolved) {
    return (resolved?.resolved || []).filter(item => item?.duplicate_of !== undefined && item?.duplicate_of !== null).length;
}

function summarizeListDetails(items, formatter, limit = 3, separator = ', ') {
    const values = (items || []).map(formatter).filter(Boolean);
    if (!values.length) return '';
    const shown = values.slice(0, limit).join(separator);
    const remaining = values.length - limit;
    return remaining > 0 ? `${shown} and ${remaining} more` : shown;
}

function getTleSkippedReference(item) {
    const lineRange = item?.start_line && item?.end_line && item.start_line !== item.end_line
        ? `lines ${item.start_line}-${item.end_line}`
        : item?.start_line
            ? `line ${item.start_line}`
            : '';
    const satName = String(item?.satname || '').trim();
    return satName && !/^[12]\s/.test(satName) ? satName : lineRange;
}

function getTleSkippedIssueLabel(reason) {
    const raw = String(reason || '').trim();
    if (/exactly 69 characters/i.test(raw)) {
        return 'Line length must be 69 characters';
    }
    if (/start with '1 ' and '2 '|start with 1 and 2/i.test(raw)) {
        return 'TLE lines must start with "1 " and "2 "';
    }
    if (/missing tle line 2|expected tle line 2/i.test(raw)) {
        return 'TLE line 2 is missing';
    }
    if (/expected tle line 1|missing tle line 1/i.test(raw)) {
        return 'TLE line 1 must start with "1 "';
    }
    if (/checksum/i.test(raw)) {
        return 'Invalid checksum: this TLE line may have a typing or copy-paste mistake. Please re-copy it from the original source';
    }
    if (/catalog ids differ/i.test(raw)) {
        return 'TLE line catalog IDs must match';
    }
    if (/duplicate/i.test(raw)) {
        return 'Duplicate TLE record';
    }
    return raw || 'TLE format issue';
}

function summarizeTleSkippedByIssue(skipped) {
    const issueMap = new Map();
    (skipped || []).forEach(item => {
        const issue = getTleSkippedIssueLabel(item?.reason);
        if (!issueMap.has(issue)) issueMap.set(issue, []);
        const reference = getTleSkippedReference(item);
        if (reference) issueMap.get(issue).push(reference);
    });

    return Array.from(issueMap.entries())
        .map(([issue, references]) => {
            const limit = references.length <= 5 ? 5 : 3;
            const details = summarizeListDetails(references, value => value, limit);
            return details ? `${issue}: ${details}.` : `${issue}.`;
        })
        .join(' ');
}

function getIdsNamesUnmatchedReason(item) {
    const rawReason = String(item?.error || '').trim();
    if (rawReason === 'catalog_unavailable') {
        return 'Satellite name lookup is unavailable';
    }
    if (/no tle found/i.test(rawReason)) {
        return 'No TLE found';
    }
    if (/celestrak|provider|forbidden|http|connection/i.test(rawReason)) {
        return 'Could not fetch satellite data from CelesTrak';
    }
    return 'No matching satellite';
}

function formatIdsNamesUnmatchedItem(item) {
    const token = item?.token || '';
    const reason = getIdsNamesUnmatchedReason(item);
    return token ? `${token} - ${reason}` : reason;
}

function summarizeIdsNamesUnmatchedByReason(unmatchedItems) {
    const reasonMap = new Map();
    (unmatchedItems || []).forEach(item => {
        const reason = getIdsNamesUnmatchedReason(item);
        if (!reasonMap.has(reason)) reasonMap.set(reason, []);
        const token = String(item?.token || '').trim();
        if (token) reasonMap.get(reason).push(token);
    });

    return Array.from(reasonMap.entries())
        .map(([reason, tokens]) => {
            const limit = tokens.length <= 5 ? 5 : 3;
            const examples = summarizeListDetails(tokens, value => value, limit, ', ');
            return examples ? `Reason: ${reason}. Examples: ${examples}.` : `Reason: ${reason}.`;
        })
        .join(' ');
}

function formatIdsNamesConfirmedStatus(count, duplicateCount = 0, unmatchedItems = []) {
    const satLabel = count === 1 ? 'satellite' : 'satellites';
    let message = `Confirmed ${count} unique ${satLabel}.`;
    const unmatchedCount = Array.isArray(unmatchedItems) ? unmatchedItems.length : Number(unmatchedItems || 0);
    if (unmatchedCount > 0) {
        const inputLabel = unmatchedCount === 1 ? 'input' : 'inputs';
        message += ` ${unmatchedCount} ${inputLabel} could not be matched.`;
        if (Array.isArray(unmatchedItems)) {
            const details = summarizeIdsNamesUnmatchedByReason(unmatchedItems);
            if (details) message += ` ${details}`;
        }
    }
    if (duplicateCount > 0) {
        const duplicateLabel = duplicateCount === 1 ? 'duplicate input was' : 'duplicate inputs were';
        message += ` ${duplicateCount} ${duplicateLabel} skipped.`;
    }
    return message;
}

function formatTleValidationStatus(data) {
    const validCount = data.summary?.valid_count || data.satellites?.length || 0;
    const skipped = data.skipped || [];
    const skippedCount = data.summary?.skipped_count || skipped.length || 0;
    const limitReached = Boolean(data.summary?.limit_reached);
    const maxRecords = data.summary?.max_records || 500;
    if (limitReached && validCount >= maxRecords) {
        let message = `${maxRecords} satellites validated successfully.`;
        if (skippedCount > 0) {
            message += ` ${skippedCount} ${skippedCount === 1 ? 'record was' : 'records were'} skipped before reaching the limit.`;
            const issueSummary = summarizeTleSkippedByIssue(skipped);
            if (issueSummary) message += ` Reasons: ${issueSummary}`;
        }
        message += ` Validation stopped after ${maxRecords} valid satellites because that is the maximum supported. Any remaining TLE records in the file were not checked.`;
        return message;
    }
    let message = `Validated ${validCount} satellites${skippedCount ? `, ${skippedCount} skipped` : ''}.`;
    if (skippedCount > 0) {
        const issueSummary = summarizeTleSkippedByIssue(skipped);
        if (issueSummary) message += ` ${issueSummary}`;
    }
    return message;
}

function getTleSourceMode() {
    return document.querySelector('[name="tle_source"]')?.value || 'celestrak';
}

function isN2yoUnsupportedCategory(categoryId) {
    return getTleSourceMode() === 'n2yo'
        && N2YO_UNSUPPORTED_OPERATOR_GEO_CATEGORY_IDS.has(String(categoryId));
}

function isN2yoGeoComsatCategory(categoryId) {
    return getTleSourceMode() === 'n2yo'
        && N2YO_GEO_COMSAT_CATEGORY_IDS.has(String(categoryId));
}

function updateN2yoCategoryAvailability() {
    const select = document.querySelector('[name="live_constellation"]');
    if (!select) return;

    const usingN2yo = getTleSourceMode() === 'n2yo';
    select.querySelectorAll('option').forEach(option => {
        const unsupported = usingN2yo && N2YO_UNSUPPORTED_OPERATOR_GEO_CATEGORY_IDS.has(String(option.value));
        option.disabled = unsupported;
        option.title = unsupported ? N2YO_UNSUPPORTED_OPERATOR_GEO_MESSAGE : '';
    });

    if (select.selectedOptions[0]?.disabled) {
        const fallback = Array.from(select.options).find(option => !option.disabled);
        if (fallback) select.value = fallback.value;
    }

    syncLiveCategoryPickerFromSelect(select);
    if (getLiveSourceMode() === 'category') {
        setLiveTleStatus(isN2yoGeoComsatCategory(getCurrentLiveCategoryId()) ? N2YO_UNSUPPORTED_OPERATOR_GEO_MESSAGE : '');
    }
}

function liveSourceInputKey(source = getLiveSourceMode()) {
    if (source === 'tle_list') {
        return `tle_list:${document.getElementById('live_tle_text')?.value || ''}`;
    }
    if (source === 'ids_names') {
        return `ids_names:${tokenizeLiveIdsNames(document.getElementById('live_ids_names_text')?.value || '').join('|')}`;
    }
    return 'category';
}

function getLiveStateBucket(name) {
    const key = `live${name}BySource`;
    if (!window[key] || typeof window[key] !== 'object') {
        window[key] = {};
    }
    return window[key];
}

function setFinalValidationStatus(source, message) {
    getLiveStateBucket('ValidationStatuses')[source] = {
        input_key: liveSourceInputKey(source),
        message
    };
    if (getLiveSourceMode() === source) {
        setLiveTleStatus(message);
    }
}

function getFinalValidationStatus(source = getLiveSourceMode()) {
    const status = getLiveStateBucket('ValidationStatuses')[source];
    if (!status || status.input_key !== liveSourceInputKey(source)) return null;
    return status;
}

function restoreFinalValidationStatus(source = getLiveSourceMode()) {
    const finalStatus = getFinalValidationStatus(source);
    if (finalStatus?.message) return finalStatus.message;

    const currentPayload = getValidatedLivePayload(source);
    if (!currentPayload?.payload_id || currentPayload.input_key !== liveSourceInputKey(source)) return '';

    const saved = getCurrentProjectTlesForSource(source);
    if (!saved?.satellites?.length) return '';

    if (source === 'tle_list') {
        const message = formatTleValidationStatus({
            satellites: saved.satellites,
            summary: saved.validation_summary || {valid_count: saved.satellites.length},
            skipped: saved.validation_summary?.skipped || []
        });
        setFinalValidationStatus(source, message);
        return message;
    }

    if (source === 'ids_names') {
        const message = formatIdsNamesConfirmedStatus(saved.satellites.length);
        setFinalValidationStatus(source, message);
        return message;
    }

    return '';
}

function setValidatedLivePayload(source, payload) {
    const bucket = getLiveStateBucket('ValidatedPayloads');
    bucket[source] = payload;
    window.liveValidatedPayload = payload;
}

function getValidatedLivePayload(source = getLiveSourceMode()) {
    const current = window.liveValidatedPayload;
    if (current?.source === source) return current;
    const cached = getLiveStateBucket('ValidatedPayloads')[source] || null;
    window.liveValidatedPayload = cached;
    return cached;
}

function setLiveResolvedDraft(source, draft) {
    const bucket = getLiveStateBucket('ResolvedDrafts');
    if (draft) {
        bucket[source] = draft;
    } else {
        delete bucket[source];
    }
    window.liveResolvedDraft = draft;
}

function getLiveResolvedDraft(source = getLiveSourceMode()) {
    const current = window.liveResolvedDraft;
    if (current?.source === source) return current;
    const cached = getLiveStateBucket('ResolvedDrafts')[source] || null;
    window.liveResolvedDraft = cached;
    return cached;
}

function setCurrentProjectTlesForSource(source, tles) {
    const bucket = getLiveStateBucket('ProjectTles');
    bucket[source] = tles;
    window.currentProjectTles = tles;
}

function getCurrentProjectTlesForSource(source = getLiveSourceMode()) {
    const current = window.currentProjectTles;
    if (current?.source === source) return current;
    if (current?.satellites?.length && !current.source && source === 'category') return current;
    const cached = getLiveStateBucket('ProjectTles')[source] || null;
    window.currentProjectTles = cached;
    return cached;
}

function clearLiveAmbiguityPanel() {
    const ambiguityPanel = document.getElementById('live-ambiguity-panel');
    if (!ambiguityPanel) return;
    ambiguityPanel.innerHTML = '';
    ambiguityPanel.style.display = 'none';
}

function clearValidatedLiveSourcePayload(source = getLiveSourceMode()) {
    delete getLiveStateBucket('ValidatedPayloads')[source];
    delete getLiveStateBucket('ResolvedDrafts')[source];
    delete getLiveStateBucket('ProjectTles')[source];
    delete getLiveStateBucket('ValidationStatuses')[source];
    if (window.liveValidatedPayload?.source === source) {
        window.liveValidatedPayload = null;
    }
    if (window.liveResolvedDraft?.source === source) {
        window.liveResolvedDraft = null;
    }
    if (window.currentProjectTles?.source === source) {
        window.currentProjectTles = null;
    }
}

function updateLiveSourceUi({resetState = true} = {}) {
    const source = getLiveSourceMode();
    const isCategory = source === 'category';
    document.getElementById('live-category-fields')?.style.setProperty('display', isCategory ? '' : 'none');
    document.getElementById('live-tle-list-fields')?.style.setProperty('display', source === 'tle_list' ? '' : 'none');
    document.getElementById('live-ids-names-fields')?.style.setProperty('display', source === 'ids_names' ? '' : 'none');
    if (resetState) {
        window.liveValidatedPayload = getLiveStateBucket('ValidatedPayloads')[source] || null;
        window.liveResolvedDraft = getLiveStateBucket('ResolvedDrafts')[source] || null;
        const currentTles = window.currentProjectTles;
        if (currentTles?.source === source) {
            getLiveStateBucket('ProjectTles')[source] = currentTles;
        }
        window.currentProjectTles = getLiveStateBucket('ProjectTles')[source] || null;
        if (window.currentProjectTles?.satellites?.length && typeof updateTleStatusDisplay === 'function') {
            updateTleStatusDisplay(window.currentProjectTles);
        }
        setLiveTleStatus(restoreFinalValidationStatus(source));
        clearLiveAmbiguityPanel();
    } else if (source === 'category') {
        setLiveTleStatus('');
        clearLiveAmbiguityPanel();
    }
}

document.getElementById('live_source_select')?.addEventListener('change', () => {
    updateLiveSourceUi({resetState: true});
    updateN2yoCategoryAvailability();
    updateFootprintThresholdDefault();
});
document.querySelector('[name="tle_source"]')?.addEventListener('change', () => updateN2yoCategoryAvailability());
document.querySelector('[name="live_constellation"]')?.addEventListener('change', () => {
    updateN2yoCategoryAvailability();
    updateFootprintThresholdDefault();
});
document.getElementById('live_tle_file')?.addEventListener('change', async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (!lower.endsWith('.tle') && !lower.endsWith('.txt')) {
        setLiveTleStatus('Only .tle and .txt files are supported.', true);
        event.target.value = '';
        return;
    }
    const text = await file.text();
    const textarea = document.getElementById('live_tle_text');
    if (textarea) textarea.value = text;
    clearValidatedLiveSourcePayload('tle_list');
    clearLiveAmbiguityPanel();
    setLiveTleStatus(`Loaded ${file.name}.`);
});
document.getElementById('live_tle_text')?.addEventListener('input', () => {
    clearValidatedLiveSourcePayload('tle_list');
    clearLiveAmbiguityPanel();
    setLiveTleStatus('');
});
document.getElementById('live_ids_names_text')?.addEventListener('input', () => {
    clearValidatedLiveSourcePayload('ids_names');
    clearLiveAmbiguityPanel();
    setLiveTleStatus('');
});
updateLiveSourceUi({resetState: false});

function getRunScenarioEpoch() {
    const raw = document.querySelector('[name="epoch"]')?.value?.trim();
    if (raw) return raw;
    if (typeof getCurrentEpochIsoString === 'function') return getCurrentEpochIsoString();
    return new Date().toISOString().split('.')[0] + 'Z';
}

function renderAmbiguityChoices(ambiguous) {
    const panel = document.getElementById('live-ambiguity-panel');
    if (!panel) return;
    panel.innerHTML = '';
    if (!ambiguous?.length) {
        panel.style.display = 'none';
        return;
    }
    ambiguous.forEach(item => {
        const wrapper = document.createElement('div');
        wrapper.className = 'live-ambiguity-item';
        const label = document.createElement('label');
        label.textContent = `${item.token}:`;
        const select = document.createElement('select');
        select.dataset.tokenIndex = String(item.token_index);
        (item.candidates || []).forEach(candidate => {
            const option = document.createElement('option');
            option.value = String(candidate.norad_id);
            option.textContent = `${candidate.satname} (${candidate.norad_id})`;
            select.appendChild(option);
        });
        wrapper.appendChild(label);
        wrapper.appendChild(select);
        panel.appendChild(wrapper);
    });
    panel.style.display = '';
}

function collectAmbiguityChoices() {
    return Array.from(document.querySelectorAll('#live-ambiguity-panel select[data-token-index]')).map(select => ({
        token_index: Number(select.dataset.tokenIndex),
        selected_norad_id: select.value
    }));
}

function looksLikeTleText(text) {
    const lines = String(text || '').split(/\r?\n/).map(line => line.trim()).filter(Boolean);
    return lines.some(line => /^1\s+[A-Z0-9]{5}[A-Z]?\s+/i.test(line) || /^2\s+[A-Z0-9]{5}\s+/i.test(line));
}

async function validateTleListInput({forRun = false, params = null} = {}) {
    const source = 'tle_list';
    const inputKey = liveSourceInputKey(source);
    const cachedPayload = getValidatedLivePayload(source);
    if (cachedPayload?.input_key === inputKey && cachedPayload.payload_id) {
        if (params) params.set('payload_id', cachedPayload.payload_id);
        if (!forRun) {
            const finalStatus = getFinalValidationStatus(source);
            setLiveTleStatus(finalStatus?.message || 'Already validated. Using previously validated TLE records.');
        }
        return true;
    }
    const tleText = document.getElementById('live_tle_text')?.value || '';
    if (!tleText.trim()) {
        setLiveTleStatus('Paste TLE records or upload a TLE file.', true);
        return false;
    }
    setLiveTleStatus('Validating TLE records...');
    const response = await fetch('/api/live-tles/validate', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({tle_text: tleText, source})
    });
    const data = await response.json();
    if (!response.ok || !data.success) {
        setLiveTleStatus(data?.error?.message || 'TLE validation failed.', true);
        return false;
    }
    const validationSummary = {...(data.summary || {}), skipped: data.skipped || []};
    setValidatedLivePayload(source, {
        source,
        input_key: inputKey,
        payload_id: data.payload_id,
        validation_summary: validationSummary
    });
    if (params) params.set('payload_id', data.payload_id);
    setCurrentProjectTlesForSource(source, {
        source,
        provider: 'user_tle',
        captured_at: new Date().toISOString(),
        scenario_epoch: params?.get('scenario_epoch') || getRunScenarioEpoch(),
        satellites: data.satellites || [],
        validation_summary: validationSummary,
        ambiguity_decisions: [],
        input_key: inputKey
    });
    setFinalValidationStatus(source, formatTleValidationStatus(data));
    return true;
}

async function resolveIdsNamesInput({forRun = false, params = null, forceRefresh = false} = {}) {
    const source = 'ids_names';
    const inputKey = liveSourceInputKey(source);
    const cachedPayload = getValidatedLivePayload(source);
    if (!forceRefresh && cachedPayload?.input_key === inputKey && cachedPayload.payload_id) {
        if (params) params.set('payload_id', cachedPayload.payload_id);
        if (!forRun) {
            const finalStatus = getFinalValidationStatus(source);
            setLiveTleStatus(finalStatus?.message || 'Already validated. Using previously validated satellite set.');
        }
        return true;
    }
    const rawText = document.getElementById('live_ids_names_text')?.value || '';
    if (looksLikeTleText(rawText)) {
        clearLiveAmbiguityPanel();
        setLiveTleStatus('This looks like TLE data. Please use TLE List mode.', true);
        return false;
    }
    const tokens = tokenizeLiveIdsNames(rawText);
    if (tokens.length === 0) {
        setLiveTleStatus('Enter at least one NORAD ID or satellite name.', true);
        return false;
    }
    if (tokens.length > 500) {
        setLiveTleStatus('Maximum 500 IDs/names are allowed.', true);
        return false;
    }
    const cachedDraft = getLiveResolvedDraft(source);
    if (!forceRefresh && cachedDraft?.input_key === inputKey) {
        const confirmResponse = await fetch('/api/live-tles/confirm', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({resolution_id: cachedDraft.resolution_id, choices: collectAmbiguityChoices()})
        });
        const confirmed = await confirmResponse.json();
        if (!confirmResponse.ok || !confirmed.success) {
            setLiveTleStatus(confirmed?.error?.message || 'Satellite confirmation failed.', true);
            return false;
        }
        setValidatedLivePayload(source, {source, input_key: inputKey, payload_id: confirmed.payload_id});
        setLiveResolvedDraft(source, null);
        if (params) params.set('payload_id', confirmed.payload_id);
        setCurrentProjectTlesForSource(source, {
            source,
            provider: 'celestrak',
            captured_at: new Date().toISOString(),
            scenario_epoch: params?.get('scenario_epoch') || getRunScenarioEpoch(),
            satellites: confirmed.satellites || [],
            ambiguity_decisions: confirmed.ambiguity_decisions || [],
            input_key: inputKey
        });
        setFinalValidationStatus(source, formatIdsNamesConfirmedStatus(
            confirmed.satellites?.length || 0,
            cachedDraft.duplicate_count || 0,
            cachedDraft.unmatched || cachedDraft.unmatched_count || 0
        ));
        return true;
    }
    setLiveTleStatus('Validating IDs / Names...');
    const resolveResponse = await fetch('/api/live-tles/resolve', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({tokens})
    });
    const resolved = await resolveResponse.json();
    if (!resolveResponse.ok || !resolved.success) {
        setLiveTleStatus(
            friendlyIdsNamesLookupError(resolved?.error?.message || 'Satellite resolution failed.', resolveResponse.status),
            true
        );
        return false;
    }
    if ((resolved.resolved?.length || 0) === 0 && (resolved.ambiguous?.length || 0) === 0) {
        setLiveTleStatus('No matching satellites found. Enter one NORAD ID or satellite name per line.', true);
        return false;
    }
    renderAmbiguityChoices(resolved.ambiguous || []);
    const duplicateCount = countDuplicateResolvedInputs(resolved);
    setLiveResolvedDraft(source, {
        source,
        input_key: inputKey,
        resolution_id: resolved.resolution_id,
        duplicate_count: duplicateCount,
        unmatched_count: resolved.unresolved?.length || 0,
        unmatched: resolved.unresolved || []
    });
    if (!forRun && (resolved.ambiguous?.length || 0) > 0) {
        setLiveTleStatus(`Resolved ${resolved.resolved?.length || 0} exact match(es). Choose ambiguous matches, then click Validate IDs again.`);
        return true;
    }
    if ((resolved.ambiguous || []).some(item => item.too_many_matches)) {
        setLiveTleStatus('Some names have too many matches. Enter a more specific name.', true);
        return false;
    }
    const confirmResponse = await fetch('/api/live-tles/confirm', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({resolution_id: resolved.resolution_id, choices: collectAmbiguityChoices()})
    });
    const confirmed = await confirmResponse.json();
    if (!confirmResponse.ok || !confirmed.success) {
        setLiveTleStatus(confirmed?.error?.message || 'Satellite confirmation failed.', true);
        return false;
    }
    setValidatedLivePayload(source, {source, input_key: inputKey, payload_id: confirmed.payload_id});
    if (params) params.set('payload_id', confirmed.payload_id);
    setCurrentProjectTlesForSource(source, {
        source,
        provider: 'celestrak',
        captured_at: new Date().toISOString(),
        scenario_epoch: params?.get('scenario_epoch') || getRunScenarioEpoch(),
        satellites: confirmed.satellites || [],
        ambiguity_decisions: confirmed.ambiguity_decisions || [],
        input_key: inputKey
    });
    setFinalValidationStatus(source, formatIdsNamesConfirmedStatus(
        confirmed.satellites?.length || 0,
        duplicateCount,
        resolved.unresolved || []
    ));
    return true;
}

document.getElementById('validate_tle_list_btn')?.addEventListener('click', () => {
    validateTleListInput().catch(err => setLiveTleStatus(String(err), true));
});
document.getElementById('validate_ids_names_btn')?.addEventListener('click', () => {
    resolveIdsNamesInput().catch(err => setLiveTleStatus(friendlyIdsNamesLookupError(err), true));
});

// The run lists that used to travel in the viewer URL (astra-shared#49). Long
// lists made the URL exceed nginx's 8 KB limit (HTTP 414 above ~100 GEO
// satellites), so, as TLE import does, they are uploaded first and the URL
// carries only run_list_id. Keep in sync with RUN_LIST_FIELDS in
// satellite_planner.py.
const RUN_LIST_FIELDS = {
    geo_satellites_json: 'geo_satellites',
    multibeam_json: 'multibeam_beams',
    targets_json: 'targets',
};

async function ensureRunListsForRun(params) {
    // Beams are used only by Manual GEO with Multibeam on. Otherwise a stale beam
    // list would make every GEO run depend on the upload, and more than 100 left
    // in the form would refuse a single-beam run.
    if (params.get('multibeam_enabled') !== '1' || params.get('geo_source') !== 'manual') {
        params.delete('multibeam_json');
    }
    // Delete empty lists rather than skip them: any list key left in the URL turns
    // off the server's 410 for a missing record (_run_lists_missing_response).
    Object.keys(RUN_LIST_FIELDS).forEach(key => {
        const value = (params.get(key) ?? '').trim();
        if (params.has(key) && (value === '' || value === '[]')) params.delete(key);
    });
    const keys = Object.keys(RUN_LIST_FIELDS).filter(key => params.has(key));
    if (!keys.length) return true;
    const body = {};
    try {
        keys.forEach(key => { body[RUN_LIST_FIELDS[key]] = JSON.parse(params.get(key) || '[]'); });
    } catch (err) {
        alert('The run could not start.\nThe satellite or target list could not be read.');
        return false;
    }
    try {
        const response = await fetch('/api/run-lists/store', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        // An nginx error page is HTML, so json() throws and the catch reports it.
        const data = await response.json();
        if (!response.ok || !data.success || !data.run_list_id) {
            const errors = Array.isArray(data.errors) && data.errors.length ? data.errors : [data.error];
            throw new Error(errors.filter(Boolean).join('\n'));
        }
        keys.forEach(key => params.delete(key));
        params.set('run_list_id', data.run_list_id);
        return true;
    } catch (err) {
        const detail = err instanceof SyntaxError ? '' : (err && err.message);
        alert('The run could not start.\n' + (detail || 'The satellite or target list could not be sent to the server.'));
        return false;
    }
}

async function ensureLivePayloadForRun(params) {
    const source = getLiveSourceMode();
    if (source === 'category') return true;

    params.set('live_source', source);
    if (!params.get('scenario_epoch')) {
        params.set('scenario_epoch', getRunScenarioEpoch());
    }
    params.delete('max_sats');

    const saved = getCurrentProjectTlesForSource(source);
    const inputKey = liveSourceInputKey(source);
    const hasUserInput = inputKey !== `${source}:`;
    const useFreshTles = document.getElementById('use_fresh_tles')?.checked;
    if (source === 'ids_names' && useFreshTles) {
        return resolveIdsNamesInput({forRun: true, params, forceRefresh: true});
    }
    const canRestoreSavedExactSet = saved?.satellites?.length
        && saved.source === source
        && (!hasUserInput || !saved.input_key || saved.input_key === inputKey);
    if (canRestoreSavedExactSet) {
        const response = await fetch('/api/live-tles/restore-from-saved', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({saved_tles: saved, live_source: source})
        });
        const data = await response.json();
        if (!response.ok || !data.success) {
            setLiveTleStatus(data?.error?.message || 'Saved TLE restore failed.', true);
            return false;
        }
        setValidatedLivePayload(source, {source, input_key: inputKey, payload_id: data.payload_id});
        setCurrentProjectTlesForSource(source, saved);
        params.set('payload_id', data.payload_id);
        return true;
    }

    const currentPayload = getValidatedLivePayload(source);
    if (currentPayload?.source === source && currentPayload.input_key === inputKey && currentPayload.payload_id) {
        params.set('payload_id', currentPayload.payload_id);
        return true;
    }

    setLiveTleStatus(
        source === 'tle_list'
            ? 'Please validate TLEs before running Point/Coverage/Footprint Analysis.'
            : 'Please validate NORAD IDs / Names before running Point/Coverage/Footprint Analysis.',
        true
    );
    return false;
}

// Tab switching (sidebar navigation)
document.querySelectorAll('.nav-item[data-tab]').forEach(nav => {
    nav.addEventListener('click', () => {
        document.querySelectorAll('.nav-item[data-tab]').forEach(n => n.classList.remove('active'));
        document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
        nav.classList.add('active');
        document.getElementById('tab-' + nav.dataset.tab).classList.add('active');
    });
});

// Mode option toggle (constellation)
document.querySelectorAll('input[name="const_mode"]').forEach(radio => {
    radio.addEventListener('change', () => {
        document.querySelectorAll('#tab-constellation .mode-option').forEach(opt => {
            opt.classList.toggle('selected', opt.querySelector('input').checked);
        });
        const constMode = document.querySelector('input[name="const_mode"]:checked').value;
        const isSynthetic = constMode === 'synthetic';
        const isLive = constMode === 'live';
        const isFixed = constMode === 'fixed';
        const isGeo = constMode === 'geo';
        document.getElementById('synthetic-fields').classList.toggle('active', isSynthetic);
        document.getElementById('live-fields').classList.toggle('active', isLive);
        document.getElementById('fixed-fields').classList.toggle('active', isFixed);
        document.getElementById('geo-fields')?.classList.toggle('active', isGeo);
        updateSettingsVisibility();
        updatePfdVisibility();
        updateModeSummary();
    });
});

// Mode option toggle (analysis)
document.querySelectorAll('input[name="analysis_mode"]').forEach(radio => {
    radio.addEventListener('change', () => {
        document.querySelectorAll('#tab-analysis .mode-option').forEach(opt => {
            opt.classList.toggle('selected', opt.querySelector('input').checked);
        });
        const analysisMode = document.querySelector('input[name="analysis_mode"]:checked').value;
        document.getElementById('point-fields').classList.toggle('active', analysisMode === 'point');
        document.getElementById('coverage-fields').classList.toggle('active', analysisMode === 'coverage');
        document.getElementById('footprint-fields')?.classList.toggle('active', analysisMode === 'footprint');
        updateSettingsVisibility();
        updateModeSummary();
        updateFootprintWarnings();
    });
});

// Update settings visibility based on constellation mode AND analysis mode
function isMultibeamOverlayEnabled() {
    const constMode = document.querySelector('input[name="const_mode"]:checked')?.value;
    const analysisMode = document.querySelector('input[name="analysis_mode"]:checked')?.value;
    const geoSource = document.querySelector('input[name="geo_source"]:checked')?.value || 'manual';
    const multibeamEnabled = document.getElementById('multibeam_enabled')?.checked || false;
    return constMode === 'geo' && analysisMode === 'footprint' && geoSource === 'manual' && multibeamEnabled;
}

function isPureFootprintMode() {
    const analysisMode = document.querySelector('input[name="analysis_mode"]:checked')?.value;
    return analysisMode === 'footprint' && !isMultibeamOverlayEnabled();
}

function shouldUseGeoFootprintThresholdDefault() {
    const analysisMode = document.querySelector('input[name="analysis_mode"]:checked')?.value;
    const constMode = document.querySelector('input[name="const_mode"]:checked')?.value;
    const liveSelect = document.querySelector('[name="live_constellation"]');
    const liveValue = String(liveSelect?.value || '').toLowerCase();
    const liveGroup = String(liveSelect?.selectedOptions?.[0]?.parentElement?.label || '').toLowerCase();
    // Only the category source names a GEO group up front. For TLE lists and
    // ID/name sources the server decides from the satellites' altitude.
    const liveGeoComsat = constMode === 'live'
        && getLiveSourceMode() === 'category'
        && (LIVE_GEO_COMSAT_VALUES.has(liveValue) || liveGroup === 'geo comsat');
    return analysisMode === 'footprint' && (constMode === 'geo' || liveGeoComsat);
}

function updateFootprintThresholdDefault() {
    const thresholdInput = document.querySelector('[name="rx_power_threshold_dbm"]');
    if (!thresholdInput || thresholdInput.dataset.userEdited === '1') return;

    const targetDefault = shouldUseGeoFootprintThresholdDefault() ? '-115' : '-110';
    const currentValue = String(thresholdInput.value || '').trim();
    if (currentValue === '' || currentValue === '-110' || currentValue === '-115') {
        thresholdInput.value = targetDefault;
    }
}

document.querySelector('[name="rx_power_threshold_dbm"]')?.addEventListener('input', event => {
    event.target.dataset.userEdited = '1';
});

function getRfLossLimits() {
    if (typeof RF_LOSS_LIMITS !== 'undefined') {
        return RF_LOSS_LIMITS;
    }
    return {
        additional_losses_db: { min: 0, max: 20 },
        polarization_loss_db: { min: 0, max: 10 },
    };
}

function updateClutterNoticeBand() {
    const band = document.getElementById('clutter-notice-band');
    if (!band) return;
    const mode = document.querySelector('[name="clutter_mode"]')?.value;
    const analysisMode = document.querySelector('input[name="analysis_mode"]:checked')?.value;
    if (mode !== 'worldcover_p2108_p833' || analysisMode === 'footprint') {
        band.replaceChildren();
        band.hidden = true;
        return;
    }
    const frequency = Number(document.querySelector('[name="frequency_ghz"]')?.value);
    const thresholds = typeof CLUTTER_NOTICE_THRESHOLDS_GHZ !== 'undefined' ? CLUTTER_NOTICE_THRESHOLDS_GHZ : {};
    const frequencyCode = window.ClutterThresholds.noticeCodeForFrequency(frequency, thresholds);
    const notices = frequencyCode ? [CLUTTER_NOTICE_TEXTS[frequencyCode]] : [];
    band.replaceChildren(...notices.map(message => {
        const line = document.createElement('div');
        line.textContent = message;
        return line;
    }));
    band.hidden = notices.length === 0;
}

document.querySelector('[name="frequency_ghz"]')?.addEventListener('input', () => updateClutterNoticeBand());
document.querySelector('[name="clutter_mode"]')?.addEventListener('change', () => updateClutterNoticeBand());
document.querySelectorAll('input[name="analysis_mode"]').forEach(input => {
    input.addEventListener('change', () => updateClutterNoticeBand());
});
updateClutterNoticeBand();

function validateNumberInRange(input, label, min, max) {
    if (!input) return true;
    input.setCustomValidity('');
    const raw = input.value?.trim() || '';
    const value = parseFloat(raw);
    if (!raw || !Number.isFinite(value)) {
        input.setCustomValidity(`${label} must be a number.`);
        input.reportValidity();
        input.focus();
        return false;
    }
    if (value < min || value > max) {
        input.setCustomValidity(`Please enter a valid value between ${min} and ${max}.`);
        input.reportValidity();
        input.focus();
        return false;
    }
    return true;
}

// Keep in sync with satellite_planner.MAX_TOTAL_SATELLITES.
const MAX_TOTAL_SATELLITES = 10000;

function validateTotalSatelliteCount() {
    const numPlanesInput = document.querySelector('[name="num_planes"]');
    const satsPerPlaneInput = document.querySelector('[name="sats_per_plane"]');
    if (!numPlanesInput || !satsPerPlaneInput) return true;

    numPlanesInput.setCustomValidity('');
    satsPerPlaneInput.setCustomValidity('');

    const numPlanes = parseInt(numPlanesInput.value, 10) || 0;
    const satsPerPlane = parseInt(satsPerPlaneInput.value, 10) || 0;
    const total = numPlanes * satsPerPlane;

    if (total > MAX_TOTAL_SATELLITES) {
        const message = `Total satellites (${total}) exceeds the maximum supported total of ` +
            `${MAX_TOTAL_SATELLITES}. Reduce the number of planes or satellites per plane.`;
        satsPerPlaneInput.setCustomValidity(message);
        satsPerPlaneInput.reportValidity();
        satsPerPlaneInput.focus();
        return false;
    }
    return true;
}

// ITU-R S.672 keeps the 10 dBi TX gain minimum (astra-shared#82). Keep in sync
// with astra_shared.param_parsing.S672_MAX_GAIN_DBI_MIN.
const S672_MAX_GAIN_DBI_MIN = 10;
const TX_GAIN_RANGE_MESSAGE = 'TX Antenna Gain must be between −10 and 60 dBi.';
const TX_GAIN_S672_RANGE_MESSAGE = 'TX Antenna Gain must be between 10 and 60 dBi for the ITU-R S.672 model.';

function setNativeRangeValidationMessage(input) {
    if (!input?.validity) return;

    if (!input.validity.rangeUnderflow && !input.validity.rangeOverflow) return;

    if (input.name === 'max_gain_dbi') {
        // The native min/max is the general −10 to 60 dBi range. For S.672 name
        // its own range, so the message does not suggest that 0 dBi is allowed.
        const model = document.getElementById('antenna_model')?.value;
        input.setCustomValidity(model === 'itu_s672' ? TX_GAIN_S672_RANGE_MESSAGE : TX_GAIN_RANGE_MESSAGE);
        return;
    }

    const min = input.getAttribute('min');
    const max = input.getAttribute('max');
    if (min !== null && max !== null) {
        input.setCustomValidity(`Please enter a valid value between ${min} and ${max}.`);
    } else if (min !== null) {
        input.setCustomValidity(`Please enter a valid value greater than or equal to ${min}.`);
    } else if (max !== null) {
        input.setCustomValidity(`Please enter a valid value less than or equal to ${max}.`);
    }
}

function setNativeStepValidationMessage(input) {
    if (!input?.validity?.stepMismatch) return;

    const min = input.getAttribute('min');
    const max = input.getAttribute('max');
    if (input.getAttribute('step') === '1' && min !== null && max !== null) {
        input.setCustomValidity(`Please enter an integer value between ${min} and ${max}.`);
    }
}

function setTxGainModelValidationMessage(input) {
    if (input?.name !== 'max_gain_dbi' || input.validationMessage) return;

    const model = document.getElementById('antenna_model')?.value;
    const value = parseFloat(input.value);
    if (model === 'itu_s672' && Number.isFinite(value) && value < S672_MAX_GAIN_DBI_MIN) {
        input.setCustomValidity(TX_GAIN_S672_RANGE_MESSAGE);
    }
}

function validateNativeInput(input) {
    if (!input) return true;
    input.setCustomValidity('');
    setNativeRangeValidationMessage(input);
    setNativeStepValidationMessage(input);
    setTxGainModelValidationMessage(input);
    if (input.checkValidity()) return true;
    input.reportValidity();
    input.focus();
    return false;
}

function validateNativeInputs(selectors) {
    for (const selector of selectors) {
        if (!validateNativeInput(document.querySelector(selector))) {
            return false;
        }
    }
    return true;
}

function validateAntennaParameterInputs() {
    const model = document.getElementById('antenna_model')?.value || 'gaussian';
    const selectors = [
        '[name="frequency_ghz"]',
        '[name="tx_power_dbw"]',
        '[name="max_gain_dbi"]',
        '[name="rx_gain_dbi"]',
    ];

    if (model !== 'custom') {
        selectors.push('[name="beamwidth_deg"]');
    }
    if (model === 'bessel') {
        selectors.push('[name="aperture_radius_wl"]');
    } else if (model === 'itu_s672') {
        selectors.push('[name="ellipticity_ratio"]');
    } else if (model === 'phased_array') {
        selectors.push(
            '[name="num_elements_x"]',
            '[name="num_elements_y"]',
            '[name="spacing_wl"]',
            '[name="element_exponent"]'
        );
    }

    return validateNativeInputs(selectors);
}

function validateAnalysisParameterInputs(analysisMode) {
    if (analysisMode === 'point') {
        const selectors = [
            '[name="point_lat"]',
            '[name="point_lon"]',
            '[name="point_min_el"]',
        ];
        const constMode = document.querySelector('input[name="const_mode"]:checked')?.value;
        if (constMode === 'geo') {
            selectors.push('[name="geo_duration_h"]', '[name="geo_step_s"]');
        }
        return validateNativeInputs(selectors);
    }
    if (analysisMode === 'coverage') {
        return validateNativeInputs([
            '[name="coverage_lat"]',
            '[name="coverage_lon"]',
            '[name="coverage_side_km"]',
            '[name="grid_granularity_km"]',
            '[name="coverage_min_el"]',
            '[name="coverage_duration_h"]',
            '[name="coverage_step_s"]'
        ]);
    }
    if (analysisMode === 'footprint') {
        return validateNativeInputs([
            '[name="rx_power_threshold_dbm"]',
            '[name="footprint_duration_h"]',
            '[name="footprint_step_s"]'
        ]);
    }
    return true;
}

function validateEarthFixedControls(analysisMode) {
    const pointingMode = document.querySelector('[name="pointing_mode"]')?.value || 'nadir';
    if (pointingMode !== 'earth_fixed') return true;

    const antennaModel = document.querySelector('[name="antenna_model"]')?.value;
    if (antennaModel === 'phased_array') {
        alert('Earth-fixed pointing is not available with the phased-array antenna model.');
        return false;
    }
    if (analysisMode !== 'point' && analysisMode !== 'coverage') {
        alert('Earth-fixed pointing is available only for Point and Coverage analysis.');
        return false;
    }
    if (document.getElementById('multibeam_enabled')?.checked) {
        alert('Earth-fixed pointing is not available with multibeam analysis.');
        return false;
    }
    const maxSteer = parseFloat(document.querySelector('[name="max_steer_deg"]')?.value || '');
    if (!Number.isFinite(maxSteer) || maxSteer < 0 || maxSteer > 90) {
        alert('Max steering angle must be between 0 and 90 degrees.');
        return false;
    }
    const targets = readEarthFixedTargets();
    if (!targets.length) {
        alert('Add at least one earth-fixed target before running the analysis.');
        return false;
    }
    if (targets.length > MAX_EARTH_FIXED_TARGETS) {
        const extra = targets.length - MAX_EARTH_FIXED_TARGETS;
        alert(`The run has ${targets.length.toLocaleString('en-US')} Earth-Fixed targets. ` +
            `The maximum is ${MAX_EARTH_FIXED_TARGETS.toLocaleString('en-US')}. Remove ${extra.toLocaleString('en-US')} before running.`);
        return false;
    }
    const ids = new Set();
    for (const target of targets) {
        if (!target.target_id || ids.has(target.target_id)) {
            alert('Earth-fixed target IDs must be unique.');
            return false;
        }
        ids.add(target.target_id);
        const lat = Number(target.target_lat);
        const lon = Number(target.target_lon);
        if (target.target_lat === '' || target.target_lon === '' || !Number.isFinite(lat) || lat < -90 || lat > 90 || !Number.isFinite(lon) || lon < -180 || lon > 180) {
            alert(`Target ${target.target_id} must have latitude/longitude within valid bounds.`);
            return false;
        }
    }
    return true;
}

function validateRfLossInputs() {
    const limits = getRfLossLimits();

    if (!validateNumberInRange(
        document.querySelector('[name="additional_losses_db"]'),
        'Additional losses',
        limits.additional_losses_db.min,
        limits.additional_losses_db.max
    )) {
        return false;
    }

    if (!validateNumberInRange(
        document.querySelector('[name="polarization_loss_db"]'),
        'Polarization loss',
        limits.polarization_loss_db.min,
        limits.polarization_loss_db.max
    )) {
        return false;
    }

    return true;
}

function validateCnReceiverInputs() {
    if (isPureFootprintMode()) return true;

    const noiseInput = document.querySelector('[name="system_noise_temp_k"]');
    const bandwidthInput = document.querySelector('[name="bandwidth_mhz"]');
    const noiseRaw = noiseInput?.value?.trim() || '';
    const noiseValue = parseFloat(noiseRaw);
    const bandwidthRaw = bandwidthInput?.value?.trim() || '';

    if (noiseInput) noiseInput.setCustomValidity('');
    if (bandwidthInput) bandwidthInput.setCustomValidity('');

    if (!noiseRaw || !Number.isFinite(noiseValue) || noiseValue < 10 || noiseValue > 10000) {
        if (noiseInput) {
            noiseInput.setCustomValidity('Please enter a valid value between 10 and 10000 K.');
            noiseInput.reportValidity();
            noiseInput.focus();
        } else {
            alert('System noise temperature must be between 10 and 10000 K.');
        }
        return false;
    }

    const bandwidthValue = parseFloat(bandwidthRaw);
    if (!bandwidthRaw || !Number.isFinite(bandwidthValue) || bandwidthValue <= 0) {
        if (bandwidthInput) {
            bandwidthInput.setCustomValidity('Bandwidth must be greater than 0 MHz.');
            bandwidthInput.reportValidity();
            bandwidthInput.focus();
        } else {
            alert('Bandwidth must be greater than 0 MHz.');
        }
        return false;
    }

    return true;
}

function parseDigitalLinkParams() {
    const digitalLink = (document.getElementById('compute_mcs')?.value || 'false') === 'true';
    const selectionInput = document.querySelector('[name="mcs_selection"]');
    const modulationInput = document.querySelector('[name="modulation"]');
    const codeRateInput = document.querySelector('[name="code_rate"]');
    const alphaInput = document.querySelector('[name="shannon_attenuation_factor"]');
    const overheadInput = document.querySelector('[name="overhead_percent"]');
    const selection = selectionInput?.dataset?.savedRawValue || selectionInput?.value || 'fixed';

    if (selection !== 'fixed' && selection !== 'auto') {
        if (selectionInput) {
            const message = 'mcs_selection must be fixed or auto';
            selectionInput.setCustomValidity(message);
            if (selectionInput.disabled) alert(message);
            else {
                selectionInput.reportValidity();
                selectionInput.focus();
            }
        }
        return null;
    }
    if (selectionInput) selectionInput.setCustomValidity('');

    const codeRate = Number(codeRateInput?.value || 1);
    const alphaRaw = alphaInput?.dataset?.savedRawValue ?? alphaInput?.value ?? '';
    const overheadRaw = overheadInput?.dataset?.savedRawValue ?? overheadInput?.value ?? '';
    // A retained saved value (review R11-U1) is judged by the shared parser's
    // rules (savedRawNumber in project-manager.js), never by JavaScript's wider
    // Number() grammar, and is sent verbatim, so the server reads the saved text.
    const alphaRetained = alphaInput?.dataset?.savedRawValue !== undefined;
    const overheadRetained = overheadInput?.dataset?.savedRawValue !== undefined;
    const retainedNumber = (input, fallback) => (
        typeof savedRawNumber === 'function' && typeof savedRawOriginal === 'function'
            ? savedRawNumber(savedRawOriginal(input), fallback) : NaN
    );
    const alpha = alphaRetained ? retainedNumber(alphaInput, 0.6) : Number(alphaRaw);
    const overhead = overheadRetained ? retainedNumber(overheadInput, 0) : Number(overheadRaw);

    if (digitalLink && selection === 'fixed' && (!Number.isFinite(codeRate) || codeRate <= 0 || codeRate > 1)) {
        if (codeRateInput) {
            codeRateInput.setCustomValidity('Select a valid FEC code rate.');
            codeRateInput.reportValidity();
            codeRateInput.focus();
        }
        return null;
    }
    if (codeRateInput) codeRateInput.setCustomValidity('');

    if (digitalLink && selection === 'auto' && ((!alphaRetained && String(alphaRaw).trim() === '') || !Number.isFinite(alpha) || alpha <= 0 || alpha > 1)) {
        if (alphaInput) {
            alphaInput.setCustomValidity('Shannon Attenuation Factor must satisfy 0 < α ≤ 1.');
            alphaInput.reportValidity();
            alphaInput.focus();
        }
        return null;
    }
    if (alphaInput) alphaInput.setCustomValidity('');

    if (digitalLink && ((!overheadRetained && String(overheadRaw).trim() === '') || !Number.isFinite(overhead) || overhead < 0 || overhead >= 50)) {
        if (overheadInput) {
            overheadInput.setCustomValidity('Overhead (%) must be at least 0 and less than 50.');
            overheadInput.reportValidity();
            overheadInput.focus();
        }
        return null;
    }
    if (overheadInput) overheadInput.setCustomValidity('');

    return {
        digital_link: digitalLink,
        mcs_selection: selection,
        modulation: modulationInput?.value || 'QPSK',
        code_rate: codeRate,
        shannon_attenuation_factor: alphaRetained ? String(alphaRaw) : (String(alphaRaw).trim() || '0.6'),
        overhead_percent: overheadRetained ? String(overheadRaw) : (String(overheadRaw).trim() || '0'),
    };
}

function updateDigitalLinkVisibility({resetValues = false} = {}) {
    const show = (document.getElementById('compute_mcs')?.value || 'false') === 'true';
    const selection = document.querySelector('[name="mcs_selection"]')?.value || 'fixed';
    const modulationInput = document.querySelector('[name="modulation"]');
    const codeRateInput = document.querySelector('[name="code_rate"]');
    const alphaInput = document.querySelector('[name="shannon_attenuation_factor"]');
    const overheadInput = document.querySelector('[name="overhead_percent"]');

    document.querySelectorAll('.digital-link-dependent').forEach(field => {
        field.style.display = show ? '' : 'none';
    });
    document.querySelectorAll('.digital-link-fixed').forEach(field => {
        field.style.display = show && selection === 'fixed' ? '' : 'none';
    });
    document.querySelectorAll('.digital-link-auto').forEach(field => {
        field.style.display = show && selection === 'auto' ? '' : 'none';
    });
    document.querySelectorAll('.digital-link-dependent input, .digital-link-dependent select').forEach(input => {
        const fixedOnly = input.closest('.digital-link-fixed');
        const autoOnly = input.closest('.digital-link-auto');
        input.disabled = Boolean(!show || (fixedOnly && selection !== 'fixed') || (autoOnly && selection !== 'auto'));
    });

    if (resetValues) {
        if (modulationInput) modulationInput.value = 'QPSK';
        if (codeRateInput) codeRateInput.value = '1';
        if (alphaInput) alphaInput.value = '0.6';
        if (overheadInput) overheadInput.value = '0';
    }

    if (!show) {
        if (codeRateInput) codeRateInput.setCustomValidity('');
        if (alphaInput) alphaInput.setCustomValidity('');
        if (overheadInput) overheadInput.setCustomValidity('');
    }
    updateMcsThresholds();
}

function updateMcsThresholds() {
    const alphaInput = document.querySelector('[name="shannon_attenuation_factor"]');
    const alpha = Number(alphaInput?.value);
    const valid = Number.isFinite(alpha) && alpha > 0 && alpha <= 1;
    if (alphaInput) {
        alphaInput.setCustomValidity(valid ? '' : 'Shannon Attenuation Factor must satisfy 0 < α ≤ 1.');
    }
    const current = document.getElementById('mcs-current-alpha');
    if (current) current.textContent = valid ? String(alpha) : '—';
    document.querySelectorAll('#mcs-selection-table tbody tr').forEach(row => {
        const qm = Number(row.dataset.qm);
        const r = Number(row.dataset.r);
        const cell = row.querySelector('.mcs-threshold');
        if (!cell) return;
        if (!valid || !Number.isFinite(qm) || !Number.isFinite(r)) {
            cell.textContent = '';
            return;
        }
        const x = (qm * r / 1024) / alpha;
        const correction = x > 50 ? 0 : 10 * Math.log10(1 - Math.pow(2, -x));
        cell.textContent = (10 * Math.LOG10E * Math.LN2 * x + correction).toFixed(2);
    });
}

const PFD_LIMIT_PRESETS = {
    'S-2500-2690-FSS': { refBwHz: 1000000, l0: -136, l25: -125, minGhz: 2.5, maxGhz: 2.69, auto: true, orbitClasses: ['GSO', 'NGSO'], label: 'S-band 2.500-2.690 GHz FSS' },
    'C-3400-4200-GSO': { refBwHz: 4000, l0: -152, l25: -142, minGhz: 3.4, maxGhz: 4.2, auto: true, orbitClasses: ['GSO'], label: 'C-band 3.400-4.200 GHz GSO FSS' },
    'C-4500-4800-FSS': { refBwHz: 4000, l0: -152, l25: -142, minGhz: 4.5, maxGhz: 4.8, auto: true, orbitClasses: ['GSO', 'NGSO'], label: 'C-band 4.500-4.800 GHz FSS' },
    'C-5150-5216-FSS': { refBwHz: 4000, l0: -164, l25: -164, minGhz: 5.15, maxGhz: 5.216, auto: true, orbitClasses: ['GSO', 'NGSO'], label: 'C-band 5.150-5.216 GHz FSS' },
    'C-6700-6825-FSS': { refBwHz: 1000000, l0: -137, l25: -127, minGhz: 6.7, maxGhz: 6.825, auto: true, orbitClasses: ['GSO', 'NGSO'], label: 'C-band 6.700-6.825 GHz FSS' },
    'C-6825-7075-FSS': { refBwHz: 4000, l0: -154, l25: -144, minGhz: 6.825, maxGhz: 7.075, auto: true, orbitClasses: ['GSO', 'NGSO'], conjunctive: [{ l0: -154, l25: -144, refBwHz: 4000 }, { l0: -134, l25: -124, refBwHz: 1000000 }], label: 'C-band 6.825-7.075 GHz FSS' },
    'X-7250-7900-FSS': { refBwHz: 4000, l0: -152, l25: -142, minGhz: 7.25, maxGhz: 7.9, auto: true, orbitClasses: ['GSO', 'NGSO'], label: 'X-band 7.250-7.900 GHz FSS' },
    'Ku-10700-11700-GSO': { refBwHz: 4000, l0: -150, l25: -140, minGhz: 10.7, maxGhz: 11.7, auto: true, orbitClasses: ['GSO'], label: 'Ku-band 10.700-11.700 GHz GSO FSS' },
    'Ku-10700-11700-NGSO-normal': { refBwHz: 1000000, l0: -126, l25: -116, minGhz: 10.7, maxGhz: 11.7, auto: true, orbitClasses: ['NGSO'], label: 'Ku-band 10.700-11.700 GHz NGSO FSS' },
    'Ka-17700-19300-GSO-or-old-NGSO': { refBwHz: 1000000, l0: -115, l25: -105, minGhz: 17.7, maxGhz: 19.3, auto: true, orbitClasses: ['GSO'], label: 'Ka-band 17.700-19.300 GHz GSO / old NGSO FSS' },
    'Ka-19300-19700-FSS': { refBwHz: 1000000, l0: -115, l25: -105, minGhz: 19.3, maxGhz: 19.7, auto: true, orbitClasses: ['GSO', 'NGSO'], label: 'Ka-band 19.300-19.700 GHz FSS' },
    'Ka-27500-27501-FSS': { refBwHz: 1000000, l0: -115, l25: -105, minGhz: 27.5, maxGhz: 27.501, auto: true, orbitClasses: ['GSO', 'NGSO'], label: 'Ka-band 27.500-27.501 GHz FSS' },
    'Q-37500-40000-NGSO': { refBwHz: 1000000, l0: -120, l25: -105, slope: 0.75, minGhz: 37.5, maxGhz: 40.0, auto: true, orbitClasses: ['NGSO'], label: 'Q-band 37.500-40.000 GHz NGSO FSS' },
    'Q-37500-40000-GSO': { refBwHz: 1000000, l0: -127, l25: -105, shape: 'q_gso_127', minGhz: 37.5, maxGhz: 40.0, auto: true, orbitClasses: ['GSO'], label: 'Q-band 37.500-40.000 GHz GSO FSS' },
    'Q-40000-40500-FSS': { refBwHz: 1000000, l0: -115, l25: -105, minGhz: 40.0, maxGhz: 40.5, auto: true, orbitClasses: ['GSO', 'NGSO'], label: 'Q-band 40.000-40.500 GHz FSS' },
    'Q-40500-42000-NGSO': { refBwHz: 1000000, l0: -115, l25: -105, minGhz: 40.5, maxGhz: 42.0, auto: true, orbitClasses: ['NGSO'], label: 'Q-band 40.500-42.000 GHz NGSO FSS' },
    'Q-40500-42000-GSO': { refBwHz: 1000000, l0: -120, l25: -105, shape: 'q_gso_120', minGhz: 40.5, maxGhz: 42.0, auto: true, orbitClasses: ['GSO'], label: 'Q-band 40.500-42.000 GHz GSO FSS' },
    'Q-42000-42500-NGSO': { refBwHz: 1000000, l0: -120, l25: -105, slope: 0.75, minGhz: 42.0, maxGhz: 42.5, auto: true, orbitClasses: ['NGSO'], label: 'Q-band 42.000-42.500 GHz NGSO FSS' },
    'Q-42000-42500-GSO': { refBwHz: 1000000, l0: -127, l25: -105, shape: 'q_gso_127', minGhz: 42.0, maxGhz: 42.5, auto: true, orbitClasses: ['GSO'], label: 'Q-band 42.000-42.500 GHz GSO FSS' },
};

function hzToMhz(valueHz) {
    return Number(valueHz) / 1.0e6;
}

function getPfdFrequencyGhz() {
    const raw = document.querySelector('[name="frequency_ghz"]')?.value;
    const value = Number(raw);
    return Number.isFinite(value) ? value : null;
}

function getPfdOrbitClass() {
    const constMode = document.querySelector('input[name="const_mode"]:checked')?.value || 'synthetic';
    return constMode === 'geo' ? 'GSO' : 'NGSO';
}

function pfdPresetMatchesFrequencyAndOrbit(preset, frequencyGhz, orbitClass) {
    const orbitClasses = preset.orbitClasses || ['GSO', 'NGSO'];
    if (!orbitClasses.includes(orbitClass)) return false;

    const ranges = preset.matchRanges?.[orbitClass] || [{ minGhz: preset.minGhz, maxGhz: preset.maxGhz }];
    return ranges.some(range => (
        frequencyGhz >= range.minGhz &&
        frequencyGhz <= range.maxGhz
    ));
}

function resolveAutoPfdLimitBand() {
    const frequencyGhz = getPfdFrequencyGhz();
    const orbitClass = getPfdOrbitClass();
    if (frequencyGhz === null) return null;

    for (const [band, preset] of Object.entries(PFD_LIMIT_PRESETS)) {
        if (
            preset.auto &&
            pfdPresetMatchesFrequencyAndOrbit(preset, frequencyGhz, orbitClass)
        ) {
            return band;
        }
    }
    return null;
}

function resolvePfdLimitBandSelection(rawBand) {
    const requestedBand = rawBand || document.getElementById('pfd_limit_band')?.value || 'auto';
    const autoBand = resolveAutoPfdLimitBand();
    let band;
    if (requestedBand === 'auto') {
        band = autoBand || 'custom';
    } else if (requestedBand === 'custom') {
        band = autoBand || 'custom';
    } else if (requestedBand in PFD_LIMIT_PRESETS) {
        band = requestedBand;
    } else {
        band = 'custom';
    }

    return {
        requestedBand,
        autoBand,
        band,
        preset: PFD_LIMIT_PRESETS[band] || null,
    };
}

function setPfdMaskOptions(bandSelect, hasAutoMask, selectedValue) {
    if (!bandSelect) return;
    const options = hasAutoMask
        ? [{ value: 'auto', label: 'Auto' }]
        : [{ value: 'custom', label: 'Custom' }];
    const signature = options.map(opt => opt.value).join('|');
    if (bandSelect.dataset.optionSignature !== signature) {
        bandSelect.innerHTML = '';
        options.forEach(opt => {
            const option = document.createElement('option');
            option.value = opt.value;
            option.textContent = opt.label;
            bandSelect.appendChild(option);
        });
        bandSelect.dataset.optionSignature = signature;
    }
    bandSelect.value = options.some(opt => opt.value === selectedValue) ? selectedValue : options[0].value;
}

function updatePfdVisibility() {
    const computeSelect = document.getElementById('compute_pfd');
    const bandSelect = document.getElementById('pfd_limit_band');
    const refInput = document.getElementById('pfd_ref_bw_hz');
    const l0Input = document.getElementById('pfd_l0_dbw_m2');
    const l25Input = document.getElementById('pfd_l25_dbw_m2');
    const hintEl = document.getElementById('pfd_mask_hint');
    const computeEnabled = (computeSelect?.value || 'true') !== 'false';
    const requestedBand = bandSelect?.value || 'auto';
    const resolved = resolvePfdLimitBandSelection(requestedBand);
    const isCustom = computeEnabled && resolved.band === 'custom';
    const showLimits = computeEnabled;
    const preset = resolved.preset;
    const orbitClass = getPfdOrbitClass();
    const selectedMaskMode = preset ? 'auto' : 'custom';

    setPfdMaskOptions(bandSelect, Boolean(preset), selectedMaskMode);

    document.querySelectorAll('.pfd-dependent, .pfd-limit-value').forEach(field => {
        field.style.display = computeEnabled ? '' : 'none';
        field.querySelectorAll('input, select').forEach(input => {
            input.disabled = !computeEnabled;
        });
    });

    if (refInput) {
        if (preset) {
            refInput.value = String(hzToMhz(preset.refBwHz));
            refInput.readOnly = true;
            refInput.classList.add('readonly-input');
        } else {
            refInput.readOnly = false;
            refInput.classList.remove('readonly-input');
            if (requestedBand === 'auto') {
                refInput.value = '1';
            } else if (!refInput.value) {
                refInput.value = '1';
            }
        }
    }

    if (hintEl) {
        if (!computeEnabled) {
            hintEl.textContent = 'PFD computation is disabled.';
        } else if (preset) {
            hintEl.textContent = `Auto selected ${preset.label} for ${orbitClass}.`;
        } else if (requestedBand === 'auto') {
            hintEl.textContent = `No regulatory mask matches Frequency (GHz) for ${orbitClass}. Enter a custom mask.`;
        } else {
            hintEl.textContent = 'Enter custom L0, L25, and reference bandwidth.';
        }
    }

    document.querySelectorAll('.pfd-limit-value').forEach(field => {
        field.style.display = showLimits ? '' : 'none';
        field.querySelectorAll('input, select').forEach(input => {
            input.disabled = !showLimits;
        });
    });

    if (l0Input && l25Input) {
        if (preset) {
            l0Input.value = String(preset.l0);
            l25Input.value = String(preset.l25);
            l0Input.readOnly = true;
            l25Input.readOnly = true;
            l0Input.classList.add('readonly-input');
            l25Input.classList.add('readonly-input');
        } else {
            l0Input.readOnly = false;
            l25Input.readOnly = false;
            l0Input.classList.remove('readonly-input');
            l25Input.classList.remove('readonly-input');
            if (!isCustom || (requestedBand === 'auto' && !preset)) l0Input.value = '';
            if (!isCustom || (requestedBand === 'auto' && !preset)) l25Input.value = '';
        }
    }
}

function parsePfdParams() {
    updatePfdVisibility();

    const computeSelect = document.getElementById('compute_pfd');
    const bandSelect = document.getElementById('pfd_limit_band');
    const refInput = document.getElementById('pfd_ref_bw_hz');
    const l0Input = document.getElementById('pfd_l0_dbw_m2');
    const l25Input = document.getElementById('pfd_l25_dbw_m2');

    const computePfd = (computeSelect?.value || 'true') !== 'false';
    const rawBand = bandSelect?.value || 'auto';
    const resolved = resolvePfdLimitBandSelection(rawBand);
    const pfdLimitBand = resolved.band;
    const refRaw = refInput?.value?.trim() || '';
    const refBwMhz = refRaw === '' ? 1 : Number(refRaw);
    const refBwHz = refBwMhz * 1.0e6;
    const customPfdMin = -200;
    const customPfdMax = 0;

    [refInput, l0Input, l25Input].forEach(input => input?.setCustomValidity(''));

    if (!computePfd) {
        return {
            compute_pfd: false,
            pfd_limit_band: null,
            pfd_ref_bw_hz: refBwHz,
            pfd_l0_dbw_m2: null,
            pfd_l25_dbw_m2: null,
        };
    }

    if (!Number.isFinite(refBwHz) || refBwHz <= 0) {
        if (refInput) {
            refInput.setCustomValidity('Reference bandwidth must be greater than 0 MHz.');
            refInput.reportValidity();
            refInput.focus();
        }
        return null;
    }

    let pfdL0 = null;
    let pfdL25 = null;
    const preset = resolved.preset;
    if (preset) {
        pfdL0 = preset.l0;
        pfdL25 = preset.l25;
    } else if (pfdLimitBand === 'custom') {
        const l0Raw = l0Input?.value?.trim() || '';
        const l25Raw = l25Input?.value?.trim() || '';
        pfdL0 = l0Raw === '' ? NaN : Number(l0Raw);
        pfdL25 = l25Raw === '' ? NaN : Number(l25Raw);

        if (!Number.isFinite(pfdL0)) {
            if (l0Input) {
                l0Input.setCustomValidity('Custom L0 limit is required.');
                l0Input.reportValidity();
                l0Input.focus();
            }
            return null;
        }
        if (pfdL0 < customPfdMin || pfdL0 > customPfdMax) {
            if (l0Input) {
                l0Input.setCustomValidity('Custom L0 limit must be between -200 and 0 dBW/m².');
                l0Input.reportValidity();
                l0Input.focus();
            }
            return null;
        }
        if (!Number.isFinite(pfdL25)) {
            if (l25Input) {
                l25Input.setCustomValidity('Custom L25 limit is required.');
                l25Input.reportValidity();
                l25Input.focus();
            }
            return null;
        }
        if (pfdL25 < customPfdMin || pfdL25 > customPfdMax) {
            if (l25Input) {
                l25Input.setCustomValidity('Custom L25 limit must be between -200 and 0 dBW/m².');
                l25Input.reportValidity();
                l25Input.focus();
            }
            return null;
        }
    }

    return {
        compute_pfd: computePfd,
        pfd_limit_band: pfdLimitBand,
        pfd_ref_bw_hz: refBwHz,
        pfd_l0_dbw_m2: pfdL0,
        pfd_l25_dbw_m2: pfdL25,
    };
}

function updateCnReceiverVisibility() {
    const hideCnReceiver = isPureFootprintMode();
    document.querySelectorAll('.cn-receiver-field').forEach(field => {
        field.style.display = hideCnReceiver ? 'none' : '';
        field.querySelectorAll('input, select, textarea').forEach(input => {
            input.disabled = hideCnReceiver;
        });
    });
}

function updateSettingsVisibility() {
    const constMode = document.querySelector('input[name="const_mode"]:checked')?.value;
    const analysisMode = document.querySelector('input[name="analysis_mode"]:checked')?.value;
    const isSynthetic = constMode === 'synthetic';
    const isLive = constMode === 'live';
    const isFixed = constMode === 'fixed';
    const isGeo = constMode === 'geo';
    const isCoverage = analysisMode === 'coverage';
    const isFootprint = analysisMode === 'footprint';
    const showSyntheticCoverage = (isSynthetic || isGeo) && isCoverage;
    const showSyntheticFootprint = (isSynthetic || isGeo) && isFootprint;

    // Synthetic-only settings (only shown for Synthetic + Coverage)
    const syntheticPlayback = document.getElementById('synthetic-playback-settings');
    const syntheticComputation = document.getElementById('synthetic-computation-settings');
    if (syntheticPlayback) syntheticPlayback.style.display = showSyntheticCoverage ? '' : 'none';
    if (syntheticComputation) syntheticComputation.style.display = showSyntheticCoverage ? '' : 'none';

    // GEO Coverage uses the visible coverage timing fields, but has a longer
    // supported cadence than Synthetic Coverage.
    const coverageStep = document.querySelector('[name="coverage_step_s"]');
    if (coverageStep) {
        const geoCoverage = isGeo && isCoverage;
        coverageStep.min = geoCoverage ? '60' : '10';
        coverageStep.max = geoCoverage ? '3600' : '600';
        if (geoCoverage && Number(coverageStep.value) < 60) {
            coverageStep.value = '60';
        }
    }

    // Simulation Time duration/step fields (only for Synthetic + Point Analysis)
    // Hidden for Coverage/Footprint modes since they use their own duration settings
    // Also hidden for Fixed mode (static snapshot, no temporal simulation)
    const simTimeDuration = document.getElementById('simulation-time-duration');
    if (simTimeDuration) simTimeDuration.style.display = isSynthetic && !isCoverage && !isFootprint ? '' : 'none';

    // GEO Simulation Time (only for GEO + Point Analysis, hidden for Coverage/Footprint)
    const geoSimTime = document.getElementById('geo-simulation-time');
    if (geoSimTime) geoSimTime.style.display = isGeo && !isCoverage && !isFootprint ? '' : 'none';

    // Live-only recording settings for Coverage (shown for Live + Coverage)
    const liveRecording = document.getElementById('live-recording-settings');
    if (liveRecording) liveRecording.style.display = isLive && isCoverage ? '' : 'none';

    // Live-only recording settings for Point Analysis (shown for Live + Point)
    const livePointRecording = document.getElementById('live-point-recording-settings');
    if (livePointRecording) livePointRecording.style.display = isLive && analysisMode === 'point' ? '' : 'none';

    // Footprint mode settings visibility
    const footprintSyntheticSettings = document.getElementById('footprint-synthetic-settings');
    const footprintLiveSettings = document.getElementById('footprint-live-settings');
    if (footprintSyntheticSettings) {
        footprintSyntheticSettings.style.display = (isSynthetic || isGeo || isFixed) && isFootprint ? '' : 'none';
    }
    if (footprintLiveSettings) {
        footprintLiveSettings.style.display = isLive && isFootprint ? '' : 'none';
    }
    const replayOptionsContainer = document.getElementById('replay-options');
    if (replayOptionsContainer) {
        const hasLoadedReplay = Boolean(window.currentProjectName && window.replayInfo);
        replayOptionsContainer.style.display = isLive && !isFootprint && hasLoadedReplay ? 'block' : 'none';
    }
    const footprintReplayOptionsContainer = document.getElementById('footprint-replay-options');
    if (footprintReplayOptionsContainer) {
        const hasLoadedFootprintReplay = Boolean(window.currentProjectName && window.footprintReplayInfo);
        footprintReplayOptionsContainer.style.display = isLive && isFootprint && hasLoadedFootprintReplay ? 'block' : 'none';
        if (!isLive || !isFootprint || !hasLoadedFootprintReplay) {
            document.querySelectorAll('input[name="footprint_replay_mode"]').forEach(radio => {
                radio.checked = false;
            });
        } else if (!document.querySelector('input[name="footprint_replay_mode"]:checked')) {
            const replayRadio = document.querySelector('input[name="footprint_replay_mode"][value="replay"]');
            if (replayRadio) replayRadio.checked = true;
        }
    }

    // Multibeam CINR section (only for GEO + Coverage + Manual source)
    const multibeamSection = document.getElementById('multibeam-section');
    if (multibeamSection) {
        const geoSource = document.querySelector('input[name="geo_source"]:checked')?.value || 'manual';
        const showMultibeam = isGeo && (isCoverage || isFootprint) && geoSource === 'manual';
        multibeamSection.style.display = showMultibeam ? '' : 'none';
        // If hidden, uncheck multibeam to avoid stale state
        if (!showMultibeam) {
            setMultibeamMode(false);
        }
    }

    updateFootprintThresholdDefault();
    updateCnReceiverVisibility();

    // Footprint uses theoretical maximum coverage, so these loss controls do
    // not apply in that mode.
    const clutterModeField = document.getElementById('clutter-mode-field');
    const atmosphericModeField = document.getElementById('atmospheric-mode-field');
    const clutterSelect = document.getElementById('clutter_mode');
    const clutterPercentile = document.getElementById('clutter_percentile');
    const atmSelect = document.getElementById('atmospheric_mode');
    if (clutterModeField) clutterModeField.style.display = '';
    if (atmosphericModeField) atmosphericModeField.style.display = '';
    if (clutterSelect) {
        if (isFootprint) clutterSelect.value = 'disabled';
        clutterSelect.disabled = isFootprint;
        clutterSelect.style.opacity = isFootprint ? '0.5' : '';
        clutterSelect.style.cursor = isFootprint ? 'not-allowed' : '';
    }
    if (clutterPercentile) {
        clutterPercentile.disabled = isFootprint;
        clutterPercentile.style.opacity = isFootprint ? '0.5' : '';
        clutterPercentile.style.cursor = isFootprint ? 'not-allowed' : '';
    }
    if (atmSelect && isFootprint) {
        atmSelect.value = 'disable';
    }

    // Atmospheric loss settings (not available for Live mode - too slow for real-time polling)
    const atmNotice = document.getElementById('atmospheric-disabled-notice');
    const footprintLossesNotice = document.getElementById('footprint-losses-disabled-notice');
    const availField = document.getElementById('availability_percent');
    if (footprintLossesNotice) {
        footprintLossesNotice.style.display = isFootprint ? '' : 'none';
    }
    if (atmSelect && atmNotice) {
        if (isFootprint) {
            atmSelect.disabled = true;
            atmSelect.value = 'disable';
            atmSelect.style.opacity = '0.5';
            atmSelect.style.cursor = 'not-allowed';
            if (availField) {
                availField.disabled = true;
                availField.style.opacity = '';
            }
            document.getElementById('availability-field').style.display = 'none';
            atmNotice.style.display = 'none';
        } else if (isLive) {
            // Disable controls and show notice
            atmSelect.disabled = true;
            atmSelect.value = 'disable';
            atmSelect.style.opacity = '0.5';
            atmSelect.style.cursor = 'not-allowed';
            if (availField) {
                availField.disabled = true;
                availField.style.opacity = '0.5';
            }
            document.getElementById('availability-field').style.display = 'none';
            atmNotice.style.display = '';
        } else {
            // Enable controls and hide notice
            atmSelect.disabled = false;
            atmSelect.style.opacity = '';
            atmSelect.style.cursor = '';
            if (availField) {
                availField.disabled = false;
                availField.style.opacity = '';
            }
            atmNotice.style.display = 'none';
        }
    }
}

// Initialize settings visibility on page load
updateSettingsVisibility();

// Update footprint mode warnings based on RF settings and analysis mode
function updateFootprintWarnings() {
    const analysisMode = document.querySelector('input[name="analysis_mode"]:checked')?.value;
    const isFootprint = analysisMode === 'footprint';

    const lossWarning = document.getElementById('footprint-loss-warning');
    const sidelobeWarning = document.getElementById('footprint-sidelobe-warning');

    if (!isFootprint) {
        if (lossWarning) lossWarning.style.display = 'none';
        if (sidelobeWarning) sidelobeWarning.style.display = 'none';
        return;
    }

    // Check if clutter or atmospheric are enabled
    const usesWorldCoverClutter = document.querySelector('[name="clutter_mode"]')?.value === 'worldcover_p2108_p833';
    const atmEnabled = document.querySelector('[name="atmospheric_mode"]')?.value === 'enable';
    if (lossWarning) {
        lossWarning.style.display = (usesWorldCoverClutter || atmEnabled) ? '' : 'none';
    }

    // Check if antenna model has nulls (Bessel, phased_array)
    const antennaModel = document.querySelector('[name="antenna_model"]')?.value || 'gaussian';
    const hasSidelobes = ['bessel', 'phased_array'].includes(antennaModel.toLowerCase());
    if (sidelobeWarning) {
        sidelobeWarning.style.display = hasSidelobes ? '' : 'none';
    }
}

// Update footprint warnings when RF settings change
document.querySelector('[name="clutter_mode"]')?.addEventListener('change', updateFootprintWarnings);
document.querySelector('[name="atmospheric_mode"]')?.addEventListener('change', updateFootprintWarnings);
document.getElementById('antenna_model')?.addEventListener('change', updateFootprintWarnings);

// Constellation pattern toggle (Walker Delta vs Star)
document.getElementById('constellation_pattern')?.addEventListener('change', (e) => {
    const pattern = e.target.value;
    const raanField = document.getElementById('raan-spacing-field');
    const hintDelta = document.getElementById('pattern-hint-delta');
    const hintStar = document.getElementById('pattern-hint-star');

    if (pattern === 'star') {
        // Hide RAAN spacing for Star pattern (all planes share RAAN=0)
        if (raanField) raanField.style.display = 'none';
        if (hintDelta) hintDelta.style.display = 'none';
        if (hintStar) hintStar.style.display = '';
    } else {
        // Show RAAN spacing for Delta pattern
        if (raanField) raanField.style.display = '';
        if (hintDelta) hintDelta.style.display = '';
        if (hintStar) hintStar.style.display = 'none';
    }
});

window.customAntennaData = window.customAntennaData || null;
window.customAntennaPatternId = window.customAntennaPatternId || null;
let isUploadingCustomAntenna = false;

function customAntennaCsrfHeaders(headers = {}) {
    const token = document.querySelector('meta[name="custom-antenna-csrf-token"]')?.content;
    return token ? {...headers, 'X-CSRF-Token': token} : headers;
}

function isCustomAntennaReady() {
    const payload = window.customAntennaData;
    return !!(payload && payload.enabled === true && payload.validation && payload.validation.is_valid === true);
}

function renderCustomAntennaUploadStatus(message, isError = false) {
    const statusEl = document.getElementById('custom-upload-status');
    if (!statusEl) return;
    statusEl.textContent = message || '';
    statusEl.style.color = isError ? '#d32f2f' : '#5a6478';
}

async function parseCustomAntennaJsonResponse(response) {
    const contentType = response.headers.get('content-type') || '';
    if (contentType.includes('application/json')) {
        return response.json();
    }

    const text = await response.text();
    const detail = text.trim().startsWith('<')
        ? 'Server returned an HTML page instead of JSON. Please sign in again and retry.'
        : (text.trim() || `Request failed with HTTP ${response.status}.`);
    return {
        success: false,
        error: {
            code: response.status === 401 ? 'session_expired' : 'non_json_response',
            message: response.status === 401 ? 'Session expired. Please sign in again.' : detail
        }
    };
}

function discardCustomAntennaPattern() {
    window.customAntennaData = null;
    window.customAntennaPatternId = null;
    setCustomPatternLoadedName(null);
}

// Pattern File's file-name text. Script cannot fill in a file input, so the
// browser's own text would say "No file chosen" after an Open even though a
// pattern is loaded; the native input is hidden and this text is shown
// instead: the loaded pattern's original file name (after an upload or an
// Open), the file just chosen (not uploaded yet), or "No file chosen".
function setCustomPatternLoadedName(filename) {
    const el = document.getElementById('custom_pattern_loaded_name');
    if (!el) return;
    el.textContent = filename || 'No file chosen';
    el.title = filename || '';
}

function updateCustomModelStatusNote(model) {
    const customModelNote = document.getElementById('custom-model-note');
    const customModelNoteHint = customModelNote?.querySelector('.field-hint');
    if (customModelNote) customModelNote.style.display = model === 'custom' ? '' : 'none';
    if (customModelNoteHint && model === 'custom') {
        customModelNoteHint.textContent = isCustomAntennaReady()
            ? 'Custom pattern loaded and ready for simulation.'
            : 'Load a custom .csv or .ffd pattern with a complete rectangular psi/phi grid.';
    }
}

// The uploaded pattern file is kept server-side in Current. Remove it only on
// an explicit user action (the Clear button, New Project) -- not from
// clearCustomAntennaData(), which also runs on every page load via
// resetFormToDefaults() and must not delete the user's stored pattern.
function clearStoredCustomAntennaPattern() {
    return fetch('/api/custom_antenna/clear', {method: 'POST', headers: customAntennaCsrfHeaders()})
        .catch(err => console.warn('[Form Manager] custom antenna clear failed:', err));
}

function clearCustomAntennaData() {
    discardCustomAntennaPattern();
    const input = document.getElementById('custom_pattern_file');
    if (input) input.value = '';
    renderCustomAntennaUploadStatus('Custom pattern cleared.');
    updateCustomModelStatusNote(document.querySelector('[name="antenna_model"]')?.value || 'gaussian');
}

async function ensureCustomAntennaPatternId() {
    if (window.customAntennaPatternId) return window.customAntennaPatternId;
    if (!isCustomAntennaReady()) return null;
    renderCustomAntennaUploadStatus('Preparing custom pattern for viewer...');
    const response = await fetch('/api/custom_antenna/store_viewer_payload', {
        method: 'POST',
        headers: customAntennaCsrfHeaders({'Content-Type': 'application/json'}),
        body: JSON.stringify({custom_antenna: window.customAntennaData})
    });
    const data = await parseCustomAntennaJsonResponse(response);
    if (!response.ok || !data.success || !data.custom_pattern_id) {
        const err = data?.error;
        throw new Error(err?.message || err?.code || 'store_failed');
    }
    window.customAntennaPatternId = data.custom_pattern_id;
    renderCustomAntennaUploadStatus('Custom pattern loaded and ready.');
    return window.customAntennaPatternId;
}

async function uploadCustomAntennaPattern() {
    if (isUploadingCustomAntenna) return;
    const input = document.getElementById('custom_pattern_file');
    const uploadBtn = document.getElementById('custom_pattern_upload_btn');
    const file = input?.files?.[0];
    if (!file) {
        renderCustomAntennaUploadStatus('Choose a .csv or .ffd pattern file first.', true);
        return;
    }
    const lower = file.name.toLowerCase();
    const endpoint = lower.endsWith('.ffd') ? '/api/custom_antenna/upload_ffd' : '/api/custom_antenna/upload_csv';
    if (!lower.endsWith('.csv') && !lower.endsWith('.ffd')) {
        renderCustomAntennaUploadStatus('Only .csv and .ffd pattern files are supported.', true);
        return;
    }

    const body = new FormData();
    body.append('pattern_file', file);
    const freqHz = (parseFloat(document.querySelector('[name="frequency_ghz"]')?.value || '17.7') || 17.7) * 1e9;
    body.append('frequency_hz', String(freqHz));
    renderCustomAntennaUploadStatus('Uploading custom pattern...');
    isUploadingCustomAntenna = true;
    if (uploadBtn) uploadBtn.disabled = true;
    try {
        const response = await fetch(endpoint, {method: 'POST', headers: customAntennaCsrfHeaders(), body});
        const data = await parseCustomAntennaJsonResponse(response);
        if (!response.ok || !data.success) {
            const err = data?.error;
            discardCustomAntennaPattern();
            setCustomPatternLoadedName(file.name);  // still chosen; Upload can be retried
            renderCustomAntennaUploadStatus(err?.message || err?.code || 'Custom pattern upload failed.', true);
            updateCustomModelStatusNote('custom');
            return;
        }
        window.customAntennaData = data.custom_antenna;
        window.customAntennaPatternId = data.custom_pattern_id || null;
        const summary = data.summary || {};
        setCustomPatternLoadedName(
            (data.pattern_file && data.pattern_file.custom_antenna_filename) || summary.filename || file.name
        );
        renderCustomAntennaUploadStatus(
            `Loaded ${summary.filename || file.name}: psi=${summary.num_psi || 0}, phi=${summary.num_phi || 0}`
        );
        updateCustomModelStatusNote('custom');
    } finally {
        isUploadingCustomAntenna = false;
        if (uploadBtn) uploadBtn.disabled = false;
    }
}

function updateAntennaModelFields(model) {
    const beamwidthField = document.getElementById('beamwidth-field');
    if (beamwidthField) beamwidthField.style.display = model === 'custom' ? 'none' : '';
    // Bessel-specific field
    document.getElementById('aperture-field').style.display =
        model === 'bessel' ? '' : 'none';
    // ITU-R S.672-specific fields (max-gain-field removed - now always visible in Link Budget)
    document.getElementById('ln-field').style.display =
        model === 'itu_s672' ? '' : 'none';
    document.getElementById('ellipticity-field').style.display =
        model === 'itu_s672' ? '' : 'none';
    // Phased array-specific fields
    document.getElementById('elements-x-field').style.display =
        model === 'phased_array' ? '' : 'none';
    document.getElementById('elements-y-field').style.display =
        model === 'phased_array' ? '' : 'none';
    document.getElementById('spacing-field').style.display =
        model === 'phased_array' ? '' : 'none';
    document.getElementById('element-exponent-field').style.display =
        model === 'phased_array' ? '' : 'none';
    const customUploadField = document.getElementById('custom-upload-field');
    if (customUploadField) customUploadField.style.display = model === 'custom' ? '' : 'none';
    updateCustomModelStatusNote(model);
    updateS672SidelobeHint();
    if (model === 'custom') {
        renderCustomAntennaUploadStatus(
            isCustomAntennaReady() ? 'Custom pattern loaded and ready.' : 'No valid custom pattern loaded yet.'
        );
    }
}

// Non-blocking note for ITU-R S.672: L_F is fixed at 0 dBi, so the near
// sidelobes (Gm + LN) fall below the far sidelobes when Gm + LN < 0.
function updateS672SidelobeHint() {
    const hint = document.getElementById('s672_sidelobe_hint');
    if (!hint) return;
    const model = document.getElementById('antenna_model')?.value;
    const gain = parseFloat(document.getElementById('max_gain_dbi')?.value);
    const ln = parseFloat(document.querySelector('[name="ln_db"]')?.value);
    const nearSidelobeDbi = gain + ln;
    const show = model === 'itu_s672' && Number.isFinite(nearSidelobeDbi) && nearSidelobeDbi < 0;
    hint.hidden = !show;
    hint.textContent = show
        ? `Near sidelobes (Gm + LN = ${nearSidelobeDbi.toFixed(1)} dBi) are below the 0 dBi far sidelobes.`
        : '';
}

// Antenna model toggle
document.getElementById('antenna_model').addEventListener('change', (e) => {
    updateAntennaModelFields(e.target.value);
});
document.getElementById('max_gain_dbi').addEventListener('input', updateS672SidelobeHint);
document.querySelector('[name="ln_db"]')?.addEventListener('change', updateS672SidelobeHint);

let earthFixedTargets = [];
const retiredEarthFixedTargetIds = new Set();
let nextEarthFixedTargetNumber = 1;

// The next target number, or 1 once it would pass Number.MAX_SAFE_INTEGER.
// Above 2^53, n + 1 === n, so an unchecked counter stops moving and the
// allocation loop never ends (review round 2, R2-2). The retired set is finite,
// so the loop always ends after a restart.
function nextTargetNumberAfter(n) {
    return Number.isSafeInteger(n + 1) ? n + 1 : 1;
}

function resetEarthFixedTargetIdLedger() {
    retiredEarthFixedTargetIds.clear();
    nextEarthFixedTargetNumber = 1;
}

function allocateEarthFixedTargetId() {
    while (retiredEarthFixedTargetIds.has(`target-${nextEarthFixedTargetNumber}`)) {
        nextEarthFixedTargetNumber = nextTargetNumberAfter(nextEarthFixedTargetNumber);
    }
    const id = `target-${nextEarthFixedTargetNumber}`;
    retiredEarthFixedTargetIds.add(id);
    nextEarthFixedTargetNumber = nextTargetNumberAfter(nextEarthFixedTargetNumber);
    return id;
}

function rememberEarthFixedTargetId(targetId) {
    const id = String(targetId || '').trim();
    if (!id) return;
    retiredEarthFixedTargetIds.add(id);
    const match = /^target-(\d+)$/.exec(id);
    if (!match) return;
    // An id at or near 2^53 is only retired; the counter stays a safe integer.
    const next = Number(match[1]) + 1;
    if (Number.isSafeInteger(next)) nextEarthFixedTargetNumber = Math.max(nextEarthFixedTargetNumber, next);
}

function escapeEarthFixedTargetHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[char]));
}

function syncEarthFixedTargetsJson() {
    const jsonEl = document.getElementById('targets_json');
    if (jsonEl) jsonEl.value = JSON.stringify(earthFixedTargets);
}

// Ceiling on Earth-Fixed targets in one run (astra-ui-app#157, decision D8).
// Keep in sync with MAX_EARTH_FIXED_TARGETS in astra_shared/param_parsing.py.
const MAX_EARTH_FIXED_TARGETS = 1000;
const TARGET_CAP_MESSAGE = `Maximum of ${MAX_EARTH_FIXED_TARGETS.toLocaleString('en-US')} targets reached.`;
let targetSelection = null;  // created below, after the table's listeners

function showTargetMessage(message) {
    const el = document.getElementById('target-message');
    if (!el) return;
    el.textContent = message || '';
    el.hidden = !message;
}

function renderEarthFixedTargets() {
    const body = document.getElementById('earth-fixed-targets-body');
    const empty = document.getElementById('earth-fixed-targets-empty');
    if (!body) return;
    const addBtn = document.getElementById('add-earth-fixed-target');
    const full = earthFixedTargets.length >= MAX_EARTH_FIXED_TARGETS;
    if (addBtn) {
        addBtn.disabled = full;
        addBtn.title = full ? TARGET_CAP_MESSAGE : '';
    }
    showTargetMessage(full ? TARGET_CAP_MESSAGE : '');
    body.innerHTML = earthFixedTargets.map((target, index) => `
        <tr data-target-id="${escapeEarthFixedTargetHtml(target.target_id)}">
            <td><input type="checkbox" class="bulk-row-check" data-bulk-select aria-label="Select target ${index + 1}"${targetSelection?.isSelected(target.target_id) ? ' checked' : ''}></td>
            <td><code>${escapeEarthFixedTargetHtml(target.target_id)}</code></td>
            <td><input type="text" data-target-field="label" value="${escapeEarthFixedTargetHtml(target.label)}" aria-label="Target label"></td>
            <td><input type="number" data-target-field="target_lat" value="${escapeEarthFixedTargetHtml(target.target_lat)}" min="-90" max="90" step="any" aria-label="Target latitude"></td>
            <td><input type="number" data-target-field="target_lon" value="${escapeEarthFixedTargetHtml(target.target_lon)}" min="-180" max="180" step="any" aria-label="Target longitude"></td>
            <td><button type="button" class="geo-sat-remove" data-remove-target title="Remove target" aria-label="Remove target">&times;</button></td>
        </tr>
    `).join('');
    if (empty) empty.style.display = earthFixedTargets.length ? 'none' : '';
    syncEarthFixedTargetsJson();
    targetSelection?.update();
}

function readEarthFixedTargets() {
    return earthFixedTargets.map(target => ({
        ...target,
        target_lat: target.target_lat === '' ? '' : Number(target.target_lat),
        target_lon: target.target_lon === '' ? '' : Number(target.target_lon),
        target_alt_km: 0,
    }));
}

function setEarthFixedTargets(targets) {
    earthFixedTargets = [];
    const list = Array.isArray(targets) ? targets : [];
    // Retire every explicit id first, so a generated one repeats none of them.
    list.forEach(target => rememberEarthFixedTargetId(target?.target_id));
    const used = new Set();
    list.forEach(source => {
        const target = source && typeof source === 'object' ? source : {};
        let targetId = String(target.target_id || '').trim();
        // Empty or repeated id: take a fresh one from the allocator. The old
        // retry of target-<i+1> looped forever when that id was taken (R2-2).
        if (!targetId || used.has(targetId)) targetId = allocateEarthFixedTargetId();
        used.add(targetId);
        earthFixedTargets.push({
            target_id: targetId,
            label: String(target.label || targetId),
            target_lat: target.target_lat ?? 0,
            target_lon: target.target_lon ?? 0,
            target_alt_km: target.target_alt_km ?? 0,
        });
    });
    targetSelection?.reset();
    clearImportBoxes('target');
    renderEarthFixedTargets();
}

function addEarthFixedTarget() {
    if (earthFixedTargets.length >= MAX_EARTH_FIXED_TARGETS) {
        showTargetMessage(TARGET_CAP_MESSAGE);
        return false;
    }
    const targetId = allocateEarthFixedTargetId();
    earthFixedTargets.push({target_id: targetId, label: `Target ${targetId.slice(7)}`, target_lat: 0, target_lon: 0, target_alt_km: 0});
    renderEarthFixedTargets();
    return true;
}

// Remove many targets at once. Like the single remove, deleted IDs are
// retired so a new target never reuses one.
function removeEarthFixedTargets(ids) {
    const drop = new Set(ids.map(String));
    drop.forEach(id => retiredEarthFixedTargetIds.add(id));
    earthFixedTargets = earthFixedTargets.filter(item => !drop.has(String(item.target_id)));
    clearImportBoxes('target');
    renderEarthFixedTargets();
}

document.getElementById('add-earth-fixed-target')?.addEventListener('click', addEarthFixedTarget);
document.getElementById('earth-fixed-targets-body')?.addEventListener('input', event => {
    const row = event.target.closest('tr[data-target-id]');
    const field = event.target.dataset.targetField;
    if (!row || !field) return;
    const target = earthFixedTargets.find(item => item.target_id === row.dataset.targetId);
    if (!target) return;
    target[field] = field === 'label' ? event.target.value : event.target.value;
    syncEarthFixedTargetsJson();
});
document.getElementById('earth-fixed-targets-body')?.addEventListener('click', event => {
    const button = event.target.closest('[data-remove-target]');
    const row = button?.closest('tr[data-target-id]');
    if (!row) return;
    retiredEarthFixedTargetIds.add(row.dataset.targetId);
    earthFixedTargets = earthFixedTargets.filter(item => item.target_id !== row.dataset.targetId);
    renderEarthFixedTargets();
});

targetSelection = createBulkSelection({
    prefix: 'target',
    listEl: document.getElementById('earth-fixed-targets-body'),
    rowSelector: 'tr[data-target-id]',
    rowId: row => row.dataset.targetId,
    getIds: () => earthFixedTargets.map(target => target.target_id),
    removeIds: removeEarthFixedTargets,
    itemLabel: 'targets',
});
window.removeEarthFixedTargets = removeEarthFixedTargets;

// Clear the target selection and import lines (R2-4, R2-5). Since ui #180,
// New Project also clears the targets themselves (setEarthFixedTargets([]),
// which resets both again); this keeps the reset safe if that ever changes,
// so a selection can never keep "Delete selected (N)" live on unticked rows.
window.resetEarthFixedTargetState = function () {
    targetSelection?.reset();
    clearImportBoxes('target');
    renderEarthFixedTargets();
};

// CSV import for Earth-Fixed targets (astra-ui-app#157). target_id is compared
// exactly, as the server compares it; an empty one gets a generated ID that
// repeats neither an ID in the file nor a deleted one. Labels may repeat (D9).
async function importEarthFixedTargetsCsv(file) {
    return importCsvList({
        file,
        columns: [
            { key: 'target_id', type: 'text', unique: 'exact', optionalColumn: true },
            { key: 'label', type: 'text', optionalColumn: true },
            { key: 'target_lat', type: 'number', required: true, min: -90, max: 90 },
            { key: 'target_lon', type: 'number', required: true, min: -180, max: 180 },
        ],
        maxRows: MAX_EARTH_FIXED_TARGETS,
        itemLabel: 'targets',
        currentCount: earthFixedTargets.length,
        errorsEl: document.getElementById('target-import-errors'),
        statusEl: document.getElementById('target-import-status'),
        toItems: rows => {
            rows.forEach(({ values }) => { if (values.target_id) rememberEarthFixedTargetId(values.target_id); });
            return rows.map(({ values }) => {
                const targetId = values.target_id || allocateEarthFixedTargetId();
                return {
                    target_id: targetId,
                    label: values.label || targetId,
                    target_lat: values.target_lat,
                    target_lon: values.target_lon,
                    target_alt_km: 0,
                };
            });
        },
        apply: setEarthFixedTargets,
    });
}
window.importEarthFixedTargetsCsv = importEarthFixedTargetsCsv;

document.getElementById('target-import-btn')?.addEventListener('click', () => {
    document.getElementById('target-import-file')?.click();
});
document.getElementById('target-import-file')?.addEventListener('change', async event => {
    const input = event.target;
    try {
        if (input.files && input.files[0]) await importEarthFixedTargetsCsv(input.files[0]);
    } finally {
        input.value = '';
    }
});

function updateEarthFixedControls() {
    const mode = document.getElementById('pointing_mode')?.value || 'nadir';
    const earthFixed = mode === 'earth_fixed';
    const analysisMode = document.querySelector('input[name="analysis_mode"]:checked')?.value || 'coverage';
    const multibeam = document.getElementById('multibeam_enabled')?.checked || false;
    const supportsEarthFixed = (analysisMode === 'point' || analysisMode === 'coverage') && !multibeam;
    const showEarthFixed = earthFixed && supportsEarthFixed;
    ['assignment-rule-field', 'max-steer-field'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.style.display = showEarthFixed ? '' : 'none';
    });
    const targetsField = document.getElementById('earth-fixed-targets-field');
    if (targetsField) targetsField.style.display = showEarthFixed ? '' : 'none';
    const phased = document.querySelector('#antenna_model option[value="phased_array"]');
    if (phased) {
        phased.disabled = earthFixed;
        if (earthFixed && document.getElementById('antenna_model').value === 'phased_array') {
            document.getElementById('antenna_model').value = 'gaussian';
            document.getElementById('antenna_model').dispatchEvent(new Event('change'));
        }
    }
}

document.getElementById('pointing_mode')?.addEventListener('change', updateEarthFixedControls);
document.querySelectorAll('input[name="analysis_mode"]').forEach(input => input.addEventListener('change', updateEarthFixedControls));
window.readEarthFixedTargets = readEarthFixedTargets;
window.resetEarthFixedTargetIdLedger = resetEarthFixedTargetIdLedger;
window.setEarthFixedTargets = setEarthFixedTargets;
window.renderEarthFixedTargets = renderEarthFixedTargets;
window.updateEarthFixedControls = updateEarthFixedControls;
updateEarthFixedControls();

document.getElementById('custom_pattern_upload_btn')?.addEventListener('click', () => {
    uploadCustomAntennaPattern().catch(err => renderCustomAntennaUploadStatus(String(err), true));
});
document.getElementById('custom_pattern_file')?.addEventListener('change', (event) => {
    discardCustomAntennaPattern();
    setCustomPatternLoadedName(event.target.files?.[0]?.name || null);
    renderCustomAntennaUploadStatus('Upload the selected custom pattern before running simulation.');
    updateCustomModelStatusNote(document.querySelector('[name="antenna_model"]')?.value || 'gaussian');
});
document.getElementById('custom_pattern_clear_btn')?.addEventListener('click', () => {
    clearCustomAntennaData();
    clearStoredCustomAntennaPattern();
});
window.isCustomAntennaReady = isCustomAntennaReady;
window.renderCustomAntennaUploadStatus = renderCustomAntennaUploadStatus;
window.updateAntennaModelFields = updateAntennaModelFields;
window.clearCustomAntennaData = clearCustomAntennaData;
window.clearStoredCustomAntennaPattern = clearStoredCustomAntennaPattern;
window.setCustomPatternLoadedName = setCustomPatternLoadedName;
updateAntennaModelFields(document.getElementById('antenna_model')?.value || 'gaussian');

// EIRP auto-calculation from TX Power + Max Antenna Gain
function updateEirp() {
    const txPower = parseFloat(document.getElementById('tx_power_dbw').value) || 0;
    const maxGain = parseFloat(document.getElementById('max_gain_dbi').value) || 0;
    document.getElementById('eirp_dbw').value = (txPower + maxGain).toFixed(1);
}

// Attach EIRP update listeners
document.getElementById('tx_power_dbw').addEventListener('input', updateEirp);
document.getElementById('max_gain_dbi').addEventListener('input', updateEirp);

// Initialize EIRP on page load
updateEirp();

// Atmospheric mode toggle - show/hide availability field
document.getElementById('atmospheric_mode').addEventListener('change', (e) => {
    const analysisMode = document.querySelector('input[name="analysis_mode"]:checked')?.value;
    if (analysisMode === 'footprint') {
        e.target.value = 'disable';
        document.getElementById('availability-field').style.display = 'none';
        return;
    }
    const isEnabled = e.target.value === 'enable';
    document.getElementById('availability-field').style.display = isEnabled ? '' : 'none';
});

// Open antenna pattern viewer in new tab
async function openPatternViewer() {
    const model = document.getElementById('antenna_model').value;
    if (!validateAntennaParameterInputs()) {
        return;
    }
    if (model === 'custom' && !isCustomAntennaReady()) {
        renderCustomAntennaUploadStatus('Load a valid custom pattern before opening the viewer.', true);
        return;
    }
    const beamwidth = document.querySelector('[name="beamwidth_deg"]').value || '4.5';
    const apertureWl = document.querySelector('[name="aperture_radius_wl"]').value || '10';
    const freq = document.querySelector('[name="frequency_ghz"]').value || '17.7';
    // ITU-R S.672 parameters
    const maxGain = document.querySelector('[name="max_gain_dbi"]')?.value || '30';
    const lnDb = document.querySelector('[name="ln_db"]')?.value || '-20';
    const ellipticity = document.querySelector('[name="ellipticity_ratio"]')?.value || '1.0';
    // Phased array parameters
    const numElementsX = document.querySelector('[name="num_elements_x"]')?.value || '8';
    const numElementsY = document.querySelector('[name="num_elements_y"]')?.value || '8';
    const spacingWl = document.querySelector('[name="spacing_wl"]')?.value || '0.5';
    const elementExponent = document.querySelector('[name="element_exponent"]')?.value || '1.3';

    let url = `/antenna_pattern?model=${encodeURIComponent(model)}&beamwidth=${beamwidth}&aperture_wl=${apertureWl}&freq=${freq}`;
    if (model !== 'custom') {
        // Pass the TX antenna gain used by the run. The engine uses it for the Gaussian
        // floor and the S.672 pattern; the viewer uses it for the y-axis range of the
        // Bessel and Phased Array plots.
        url += `&max_gain_dbi=${maxGain}`;
    }
    if (model === 'itu_s672') {
        url += `&ln_db=${lnDb}&ellipticity_ratio=${ellipticity}`;
    } else if (model === 'phased_array') {
        url += `&num_elements_x=${numElementsX}&num_elements_y=${numElementsY}&spacing_wl=${spacingWl}&element_exponent=${elementExponent}`;
    } else if (model === 'custom') {
        try {
            const patternId = await ensureCustomAntennaPatternId();
            if (!patternId) {
                renderCustomAntennaUploadStatus('Load a valid custom pattern before opening the viewer.', true);
                return;
            }
            url += `&custom_pattern_id=${encodeURIComponent(patternId)}`;
        } catch (err) {
            renderCustomAntennaUploadStatus(`Failed to prepare custom pattern for viewer: ${err}`, true);
            return;
        }
    }
    window.open(url, '_blank');
}

// Frequency band change handler
document.getElementById('frequency_band').addEventListener('change', (e) => {
    const bandDefaults = {
        'L': 1.5,
        'S': 2.5,
        'C': 4.0,
        'X': 11.0,
        'Ku': 17.7,
        'K': 23.0,
        'Ka': 27.0,
        'QV': 42.0
    };
    const freq = bandDefaults[e.target.value];
    if (freq) {
        document.querySelector('[name="frequency_ghz"]').value = freq;
        updatePfdVisibility();
    }
});

// Country preset handler
document.getElementById('country_preset').addEventListener('change', (e) => {
    const stateField = document.getElementById('state-field');
    const stateSelect = document.getElementById('state_preset');

    // Show/hide state dropdown based on country (supports India and USA)
    if (e.target.value === 'india' || e.target.value === 'usa') {
        stateField.style.display = '';
        // Fetch states list for selected country
        fetch('/states/' + encodeURIComponent(e.target.value))
            .then(r => r.json())
            .then(states => {
                const defaultLabel = e.target.value === 'india' ? '-- All India --' : '-- All USA --';
                stateSelect.innerHTML = `<option value="">${defaultLabel}</option>`;
                states.forEach(s => {
                    stateSelect.innerHTML += `<option value="${s.id}">${s.name}</option>`;
                });
                refreshStatePresetPickerOptions(stateSelect);
            });
    } else {
        stateField.style.display = 'none';
        stateSelect.value = '';
        syncStatePresetPickerFromSelect(stateSelect);
        closeStatePresetPicker();
    }

    // Update center/step from country preset (radius no longer needed for countries)
    if (e.target.value) {
        fetch('/country_preset/' + e.target.value)
            .then(r => r.json())
            .then(data => {
                if (data.lat) document.querySelector('[name="coverage_lat"]').value = data.lat;
                if (data.lon) document.querySelector('[name="coverage_lon"]').value = data.lon;
                // A project load restores its own granularity; the preset
                // default must not replace it (project-manager.js).
                if (getCoveragePresetType() === 'country' && !e.fromProjectLoad) {
                    applyCoveragePresetGranularity(data.granularity_km ?? data.step_km);
                }
            });
    }
});

// One mode selector controls the area source. Country, city, and polygon keep
// their own resolution/elevation values; polygon grid resolution stays on each
// individual polygon row rather than being shared with preset modes.
function selectCoverageAreaMode(mode) {
    const normalizedMode = ['country_preset', 'city_preset', 'polygon'].includes(mode)
        ? mode : 'country_preset';
    const previousType = normalizeCoveragePresetType(getCoverageAreaMode());
    captureCoveragePresetValues(previousType);

    const modeInput = document.querySelector('[name="area_of_interest_mode"]');
    if (modeInput) modeInput.value = normalizedMode;
    document.querySelectorAll('.aoi-mode-option').forEach((button) => {
        button.classList.toggle('selected', button.dataset.aoiMode === normalizedMode);
    });
    document.getElementById('legacy-aoi-fields')?.classList.toggle('active', normalizedMode !== 'polygon');
    document.getElementById('polygon-aoi-section')?.classList.toggle('active', normalizedMode === 'polygon');
    const gridField = document.getElementById('coverage-grid-granularity-field');
    if (gridField) gridField.style.display = normalizedMode === 'polygon' ? 'none' : '';

    const nextType = normalizeCoveragePresetType(normalizedMode);
    if (nextType !== previousType) {
        restoreCoveragePresetValues(nextType);
        activeCoveragePresetType = nextType;
        coveragePresetValuesInitialized = true;
    }
    updateCoveragePresetTypeVisibility();
    if (normalizedMode === 'polygon') window.PolygonDrawing?.refreshPolygonListFromServer();
}

window.selectCoverageAreaMode = selectCoverageAreaMode;
document.querySelectorAll('.aoi-mode-option').forEach((button) => {
    button.addEventListener('click', () => selectCoverageAreaMode(button.dataset.aoiMode));
});

// State preset handler (country-aware)
document.getElementById('state_preset').addEventListener('change', (e) => {
    const country = document.getElementById('country_preset')?.value || 'india';
    if (e.target.value) {
        fetch('/state_preset/' + encodeURIComponent(country) + '/' + encodeURIComponent(e.target.value))
            .then(r => r.json())
            .then(data => {
                if (data.lat) document.querySelector('[name="coverage_lat"]').value = data.lat;
                if (data.lon) document.querySelector('[name="coverage_lon"]').value = data.lon;
                if (getCoveragePresetType() === 'country' && !e.fromProjectLoad) {
                    applyCoveragePresetGranularity(data.granularity_km ?? data.step_km);
                }
            });
    }
});

// Update mode summary
function updateModeSummary() {
    const constMode = document.querySelector('input[name="const_mode"]:checked').value;
    const analysisMode = document.querySelector('input[name="analysis_mode"]:checked').value;
    let constLabel;
    if (constMode === 'synthetic') constLabel = 'Synthetic Constellation';
    else if (constMode === 'live') constLabel = 'Live Satellites';
    else if (constMode === 'fixed') constLabel = 'Single Fixed Satellite';
    else if (constMode === 'geo') constLabel = 'GEO/IGSO Satellites';
    else constLabel = 'Unknown';
    let analysisLabel;
    if (analysisMode === 'point') analysisLabel = 'Point Analysis';
    else if (analysisMode === 'coverage') analysisLabel = 'Coverage';
    else if (analysisMode === 'footprint') analysisLabel = 'Footprint';
    else analysisLabel = 'Unknown';
    document.getElementById('mode-summary').textContent = constLabel + ' + ' + analysisLabel;
}

async function storeLastRunConfigSnapshot() {
    if (typeof collectFormData !== 'function') {
        console.warn('[Form Manager] collectFormData is not available, cannot store last run config');
        return null;
    }

    let config;
    try {
        config = collectFormData();
    } catch (err) {
        console.error('[Form Manager] Failed to collect form data for last run config:', err);
        return null;
    }

    try {
        const response = await fetch('/store_last_run_config', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(config)
        });

        if (!response.ok) {
            const errText = await response.text();
            throw new Error(errText || 'Failed to store last run config');
        }

        return config;
    } catch (err) {
        console.warn('[Form Manager] Error while storing last run config:', err);
        return config || null;
    }
}

// Run Simulation button
const runBtn = document.getElementById('runSimBtn');
if (runBtn) {
    runBtn.addEventListener('click', async () => {
        if (runBtn.disabled) {
            // A previous click is still finishing (loading a replay, saving TLEs,
            // or opening the viewer tab) -- ignore a rapid repeat click instead of
            // kicking off a second /clear_current + simulation run on top of it.
            return;
        }
        setRunButtonDisabled(true, 'run_in_progress');
        try {
        console.log('[Form Manager] Run button clicked');

        const constModeEl = document.querySelector('input[name="const_mode"]:checked');
        const analysisModeEl = document.querySelector('input[name="analysis_mode"]:checked');

        if (!constModeEl || !analysisModeEl) {
            console.error('[Form Manager] Mode radio buttons not found');
            alert('Error: Could not determine simulation mode. Please refresh the page.');
            return;
        }

        const constMode = constModeEl.value;
        const analysisMode = analysisModeEl.value;
        console.log('[Form Manager] Mode:', constMode, '+', analysisMode);

        if (!validateAntennaParameterInputs() || !validateAnalysisParameterInputs(analysisMode) || !validateEarthFixedControls(analysisMode)) {
            return;
        }

        if (constMode === 'synthetic' && !validateNativeInputs(['[name="num_planes"]', '[name="sats_per_plane"]'])) {
            return;
        }

        if (constMode === 'fixed' && !validateNativeInputs([
            '[name="fixed_sat_lat"]',
            '[name="fixed_sat_lon"]',
            '[name="fixed_sat_alt_km"]'
        ])) {
            return;
        }

        if (constMode === 'synthetic' && !validateTotalSatelliteCount()) {
            return;
        }

        if (constMode === 'live' && getLiveSourceMode() === 'category' && isN2yoUnsupportedCategory(getCurrentLiveCategoryId())) {
            setLiveTleStatus(N2YO_UNSUPPORTED_OPERATOR_GEO_MESSAGE, true);
            return;
        }

        if (constMode === 'geo' && !validateGeoSatellitesForUi({ forRun: true })) {
            return;
        }

        if (!validateRfLossInputs()) {
            return;
        }

        if (!validateCnReceiverInputs()) {
            return;
        }

        // Check for replay mode (only applicable for live coverage projects with recorded sessions)
        const replayModeEl = document.querySelector('input[name="replay_mode"]:checked');
        const replayMode = replayModeEl ? replayModeEl.value : null;
        const replayOptionsVisible = Boolean(
            window.currentProjectName &&
            window.replayInfo &&
            document.getElementById('replay-options')?.style.display !== 'none'
        );

        if (replayOptionsVisible && replayMode === 'replay' && window.replayInfo && window.currentProjectName) {
            console.log('[Form Manager] Replay mode selected, loading recorded session...');

            // Load replay data from .replay.json file
            await fetch(`/load_replay/${encodeURIComponent(window.currentProjectName)}`, {
                method: 'POST'
            })
                .then(r => r.json())
                .then(data => {
                    if (!data.success) {
                        alert('Failed to load replay data: ' + (data.error || 'Unknown error'));
                        return;
                    }
                    console.log(`[Form Manager] Loaded ${data.loaded} replay timesteps, opening viewer...`);

                    // Open viewer with replay flag - uses /timestep/<idx> like synthetic mode
                    const params = new URLSearchParams();
                    params.set('replay_mode', '1');
                    params.set('num_timesteps', window.replayInfo.num_timesteps);
                    params.set('epoch_iso', window.replayInfo.epoch_iso);
                    params.set('step_s', window.replayInfo.step_s);
                    // Include coverage bounds if available
                    if (window.replayInfo.bounds) {
                        params.set('replay_bounds', JSON.stringify(window.replayInfo.bounds));
                    }
                    const analysisType = data.analysis_type || window.replayInfo.analysis_type || 'coverage';
                    const replayRoute = analysisType === 'live_point' ? '/view'
                        : analysisType === 'footprint' ? '/footprint'
                            : '/globe';
                    // The replay viewer has no run_id; name the project so its CSV download
                    // is this project's complete file rather than the Current folder's.
                    if (replayRoute === '/globe') params.set('project', window.currentProjectName);
                    if (analysisType === 'live_point') {
                        const pointCtx = data.analysis_context?.point || window.replayInfo.analysis_context?.point || {};
                        params.set('lat', pointCtx.lat ?? document.querySelector('[name="point_lat"]')?.value ?? '0');
                        params.set('lon', pointCtx.lon ?? document.querySelector('[name="point_lon"]')?.value ?? '0');
                        params.set('min_el_deg', pointCtx.min_el ?? document.querySelector('[name="point_min_el"]')?.value ?? '10');
                    }
                    const replayToken = typeof window.runTokenQuery === 'function' ? window.runTokenQuery('&') : '';
                    window.open(replayRoute + '?' + params.toString() + replayToken, '_blank');
                })
                .catch(err => {
                    console.error('[Form Manager] Failed to load replay data:', err);
                    alert('Failed to load replay data: ' + err.message);
                });
            return; // Don't continue with normal submission
        }

        // Check for footprint replay mode
        const fpReplayModeEl = document.querySelector('input[name="footprint_replay_mode"]:checked');
        const fpReplayMode = fpReplayModeEl ? fpReplayModeEl.value : null;
        const fpReplayOptionsVisible = Boolean(
            window.currentProjectName &&
            window.footprintReplayInfo &&
            document.getElementById('footprint-replay-options')?.style.display !== 'none'
        );

        if (fpReplayOptionsVisible && fpReplayMode === 'replay' && window.footprintReplayInfo && window.currentProjectName) {
            console.log('[Form Manager] Footprint replay mode selected, loading recorded session...');

            await fetch(`/load_footprint_replay/${encodeURIComponent(window.currentProjectName)}`, {
                method: 'POST'
            })
                .then(r => r.json())
                .then(data => {
                    if (!data.success) {
                        alert('Failed to load footprint replay: ' + (data.error || 'Unknown error'));
                        return;
                    }
                    console.log(`[Form Manager] Loaded ${data.num_timesteps} footprint replay timesteps, opening viewer...`);
                    const footprintToken = typeof window.runTokenQuery === 'function' ? window.runTokenQuery('&') : '';
                    window.open('/footprint?replay_mode=1' + footprintToken, '_blank');
                })
                .catch(err => {
                    console.error('[Form Manager] Failed to load footprint replay:', err);
                    alert('Failed to load footprint replay: ' + err.message);
                });
            return; // Don't continue with normal submission
        }

        storeLastRunConfigSnapshot();

        // Collect all form data
        const params = new URLSearchParams();
        params.set('const_mode', constMode);
        params.set('analysis_mode', analysisMode);

        // Constellation parameters
        if (constMode === 'synthetic') {
            params.set('num_planes', document.querySelector('[name="num_planes"]').value);
            params.set('sats_per_plane', document.querySelector('[name="sats_per_plane"]').value);
            params.set('altitude_km', document.querySelector('[name="altitude_km"]').value);
            params.set('inclination_deg', document.querySelector('[name="inclination_deg"]').value);
            params.set('raan_spacing', document.querySelector('[name="raan_spacing"]').value);
            params.set('phase_offset', document.querySelector('[name="phase_offset"]').value);
            params.set('constellation_pattern', document.querySelector('[name="constellation_pattern"]')?.value || 'delta');
            params.set('duration_h', document.querySelector('[name="duration_h"]').value);
            params.set('step_s', document.querySelector('[name="step_s"]').value);
            params.set('epoch', document.querySelector('[name="epoch"]').value);
        } else if (constMode === 'live') {
            params.set('live_constellation', document.querySelector('[name="live_constellation"]').value);
            params.set('tle_source', document.querySelector('[name="tle_source"]').value);
            params.set('max_sats', document.querySelector('[name="max_sats"]').value);
            params.set('polling_interval_s', document.querySelector('[name="polling_interval_s"]').value);
        } else if (constMode === 'fixed') {
            // Fixed satellite mode: single stationary satellite at specified coordinates
            params.set('fixed_sat_lat', document.querySelector('[name="fixed_sat_lat"]').value);
            params.set('fixed_sat_lon', document.querySelector('[name="fixed_sat_lon"]').value);
            params.set('fixed_sat_alt_km', document.querySelector('[name="fixed_sat_alt_km"]').value);
        } else if (constMode === 'geo') {
            // GEO/IGSO mode
            const geoSource = document.querySelector('input[name="geo_source"]:checked')?.value || 'manual';
            params.set('geo_source', geoSource);

            if (geoSource === 'manual') {
                syncGeoSatellitesFromDom();
                params.set('geo_satellites_json', document.getElementById('geo_satellites_json')?.value || '[]');
            } else if (geoSource === 'preset') {
                params.set('geo_preset', document.querySelector('[name="geo_preset"]')?.value || 'india_insat');
            } else if (geoSource === 'live') {
                params.set('geo_category', document.querySelector('[name="geo_category"]')?.value || '100');
                params.set('max_geo_sats', document.querySelector('[name="max_geo_sats"]')?.value || '50');
            }

            // GEO simulation time parameters
            params.set('duration_h', document.querySelector('[name="geo_duration_h"]')?.value || '1');
            params.set('step_s', document.querySelector('[name="geo_step_s"]')?.value || '300');

            // Multibeam CINR parameters
            params.set('multibeam_enabled', document.getElementById('multibeam_enabled')?.checked ? '1' : '0');
            params.set('multibeam_bandwidth_mhz', document.querySelector('[name="multibeam_bandwidth_mhz"]')?.value || '500');
            params.set('freq_reuse_factor', document.getElementById('freq_reuse_factor')?.value || '3');
            params.set('cinr_floor_db', document.getElementById('cinr_floor_db')?.value || '-5');
            params.set('multibeam_json', document.getElementById('multibeam_json')?.value || '[]');
        }

        // RF parameters
        params.set('eirp', document.querySelector('[name="eirp_dbw"]').value);
        params.set('rx_gain', document.querySelector('[name="rx_gain_dbi"]').value);
        if (!isPureFootprintMode()) {
            params.set('system_noise_temp_k', document.querySelector('[name="system_noise_temp_k"]')?.value || '290');
            const bandwidthMhz = parseFloat(document.querySelector('[name="bandwidth_mhz"]')?.value || '10');
            if (Number.isFinite(bandwidthMhz) && bandwidthMhz > 0) {
                params.set('bandwidth_hz', String(bandwidthMhz * 1e6));
            }
            const digitalLink = parseDigitalLinkParams();
            if (!digitalLink) return;

            params.set('digital_link', String(digitalLink.digital_link));
            params.set('mcs_selection', digitalLink.mcs_selection);
            params.set('modulation', digitalLink.modulation);
            params.set('code_rate', String(digitalLink.code_rate));
            params.set('shannon_attenuation_factor', String(digitalLink.shannon_attenuation_factor));
            params.set('overhead_percent', String(digitalLink.overhead_percent));

            const pfdParams = parsePfdParams();
            if (!pfdParams) return;
            params.set('compute_pfd', String(pfdParams.compute_pfd));
            params.set('pfd_limit_band', pfdParams.pfd_limit_band || 'none');
            params.set('pfd_ref_bw_hz', String(pfdParams.pfd_ref_bw_hz));
            if (pfdParams.pfd_l0_dbw_m2 !== null) {
                params.set('pfd_l0_dbw_m2', String(pfdParams.pfd_l0_dbw_m2));
            }
            if (pfdParams.pfd_l25_dbw_m2 !== null) {
                params.set('pfd_l25_dbw_m2', String(pfdParams.pfd_l25_dbw_m2));
            }
        }
        params.set('frequency_ghz', document.querySelector('[name="frequency_ghz"]').value);
        const selectedAntennaModel = document.querySelector('[name="antenna_model"]').value;
        params.set('antenna_model', selectedAntennaModel);
        if (selectedAntennaModel === 'custom') {
            if (!isCustomAntennaReady()) {
                renderCustomAntennaUploadStatus('Please upload a valid custom antenna CSV or FFD file before running simulation.', true);
                return;
            }
            try {
                const patternId = await ensureCustomAntennaPatternId();
                if (!patternId) {
                    renderCustomAntennaUploadStatus('Please upload a valid custom antenna CSV or FFD file before running simulation.', true);
                    return;
                }
                params.set('custom_pattern_id', patternId);
            } catch (err) {
                renderCustomAntennaUploadStatus(`Failed to prepare custom pattern for viewer: ${err}`, true);
                return;
            }
        }
        params.set('num_beams', document.querySelector('[name="num_beams"]').value);
        const pointingMode = document.querySelector('[name="pointing_mode"]')?.value || 'nadir';
        params.set('pointing_mode', pointingMode);
        if (pointingMode === 'earth_fixed') {
            params.set('assignment_rule', document.querySelector('[name="assignment_rule"]')?.value || 'highest_elevation');
            params.set('max_steer_deg', document.querySelector('[name="max_steer_deg"]')?.value || '60');
            params.set('targets_json', JSON.stringify(readEarthFixedTargets()));
        } else {
            params.delete('assignment_rule');
            params.delete('max_steer_deg');
            params.delete('targets_json');
        }
        params.set('beamwidth_deg', document.querySelector('[name="beamwidth_deg"]').value);
        params.set('aperture_radius_wl', document.querySelector('[name="aperture_radius_wl"]').value);
        // ITU-R S.672 parameters
        params.set('max_gain_dbi', document.querySelector('[name="max_gain_dbi"]')?.value || '30');
        params.set('ln_db', document.querySelector('[name="ln_db"]')?.value || '-20');
        params.set('ellipticity_ratio', document.querySelector('[name="ellipticity_ratio"]')?.value || '1.0');
        // Phased array parameters
        params.set('num_elements_x', document.querySelector('[name="num_elements_x"]')?.value || '8');
        params.set('num_elements_y', document.querySelector('[name="num_elements_y"]')?.value || '8');
        params.set('spacing_wl', document.querySelector('[name="spacing_wl"]')?.value || '0.5');
        params.set('element_exponent', document.querySelector('[name="element_exponent"]')?.value || '1.3');
        params.set('rf_schema_version', '2');
        params.set('clutter_mode', analysisMode === 'footprint' ? 'disabled' : document.querySelector('[name="clutter_mode"]').value);
        params.set('clutter_percentile', analysisMode === 'footprint' ? '' : (document.querySelector('[name="clutter_percentile"]')?.value || '50.0'));
        // ITU-R P.618 atmospheric loss parameters
        params.set('atmospheric_mode', analysisMode === 'footprint' ? 'disable' : document.querySelector('[name="atmospheric_mode"]').value);
        params.set('availability_percent', document.querySelector('[name="availability_percent"]').value);
        // Additional losses
        const additionalLossesInput = document.querySelector('[name="additional_losses_db"]');
        const additionalLossesValue = parseFloat(additionalLossesInput?.value);
        params.set(
            'additional_losses_db',
            Number.isFinite(additionalLossesValue) ? String(additionalLossesValue) : '2.0'
        );
        params.set('polarization_loss_db', document.querySelector('[name="polarization_loss_db"]')?.value || '0.0');

        // Analysis parameters
        if (analysisMode === 'point') {
            params.set('lat', document.querySelector('[name="point_lat"]').value);
            params.set('lon', document.querySelector('[name="point_lon"]').value);
            params.set('min_el_deg', document.querySelector('[name="point_min_el"]').value);
            // Live mode recording duration for point analysis
            if (constMode === 'live') {
                params.set('live_recording_duration_h', document.querySelector('[name="point_recording_duration_h"]').value);
            }
        } else if (analysisMode === 'coverage') {
            params.set('cov_lat', document.querySelector('[name="coverage_lat"]').value);
            params.set('cov_lon', document.querySelector('[name="coverage_lon"]').value);
            params.set('cov_side', document.querySelector('[name="coverage_side_km"]').value);
            params.set('grid_granularity', document.querySelector('[name="grid_granularity_km"]').value);
            params.set('min_el_deg', document.querySelector('[name="coverage_min_el"]').value);
            // Temporal/recording parameters depend on constellation mode
            if (constMode === 'synthetic') {
                params.set('time_mult', document.querySelector('[name="time_multiplier"]').value);
                params.set('refresh_sec', document.querySelector('[name="refresh_sec"]').value);
                params.set('coverage_duration_h', document.querySelector('[name="coverage_duration_h"]').value);
                params.set('coverage_step_s', document.querySelector('[name="coverage_step_s"]').value);
            } else if (constMode === 'geo') {
                params.set('time_mult', document.querySelector('[name="time_multiplier"]').value);
                params.set('refresh_sec', document.querySelector('[name="refresh_sec"]').value);
                params.set('duration_h', document.querySelector('[name="coverage_duration_h"]').value);
                params.set('step_s', document.querySelector('[name="coverage_step_s"]').value);
            } else {
                // Live mode: recording duration
                params.set('live_recording_duration_h', document.querySelector('[name="live_recording_duration_h"]').value);
            }
            // Polygon-Based Coverage Prediction: area_of_interest_mode tells the
            // backend whether to use the country/state boundary below or the
            // session's saved polygon list (read server-side from
            // us.coverage_polygons — the geometry itself never needs to travel
            // through this query string, only the mode flag).
            const selectedAoiMode = getCoverageAreaMode();
            const aoiMode = selectedAoiMode === 'polygon' ? 'polygon' : 'country_preset';
            params.set('area_of_interest_mode', aoiMode);
            if (aoiMode === 'polygon') {
                const savedPolygons = JSON.parse(document.getElementById('coverage_polygons_json')?.value || '[]');
                if (savedPolygons.length === 0) {
                    alert('No polygons defined. Draw or import at least one polygon before running the simulation.');
                    return;
                }
                // Polygon AOI works for Synthetic, Fixed, Live, and GEO — the one
                // incompatible combination is Multibeam CINR, which targets
                // explicit beam-pointing positions rather than an area of
                // interest (matches the server-side check in globe()).
                const multibeamEnabled = document.getElementById('multibeam_enabled')?.checked || false;
                if (constMode === 'geo' && multibeamEnabled) {
                    alert('Polygon-based coverage prediction does not support Spot Beams mode. Switch back to Country Preset, or disable Multibeam.');
                    return;
                }
            }

            const presetType = getCoveragePresetType();
            params.set('preset_type', presetType);
            if (presetType === 'city') {
                params.set('city', document.getElementById('city_preset')?.value || 'india/bengaluru');
            } else {
                const countryVal = document.getElementById('country_preset').value;
                params.set('country', countryVal);
                // Include state parameter for countries that support state presets (India, USA)
                if (countryVal === 'india' || countryVal === 'usa') {
                    params.set('state', document.getElementById('state_preset').value);
                }
            }
        } else if (analysisMode === 'footprint') {
        // Footprint mode parameters
            const thresholdInput = document.querySelector('[name="rx_power_threshold_dbm"]');
            params.set('rx_power_threshold_dbm', thresholdInput.value);
            // The field is required, so its presence says nothing. Tell the server
            // whether the user chose it; if not, the server applies its own
            // default, including the Live GEO rule that needs the satellites.
            params.set('rx_power_threshold_explicit', thresholdInput.dataset.userEdited === '1' ? '1' : '0');
            // Temporal/recording parameters depend on constellation mode
            if (constMode === 'synthetic' || constMode === 'geo' || constMode === 'fixed') {
                params.set('footprint_duration_h', document.querySelector('[name="footprint_duration_h"]').value);
                params.set('footprint_step_s', document.querySelector('[name="footprint_step_s"]').value);
            } else {
                // Live mode: recording duration
                params.set('live_recording_duration_h', document.querySelector('[name="footprint_recording_duration_h"]').value);
            }
        }

        if (constMode === 'live' && replayOptionsVisible && replayMode === 'resimulate' && window.replayInfo?.epoch_iso) {
            params.set('scenario_epoch', window.replayInfo.epoch_iso);
            params.set('epoch', window.replayInfo.epoch_iso);
        }
        if (constMode === 'live' && fpReplayOptionsVisible && fpReplayMode === 'resimulate' && window.footprintReplayInfo?.epoch_iso) {
            params.set('scenario_epoch', window.footprintReplayInfo.epoch_iso);
            params.set('epoch', window.footprintReplayInfo.epoch_iso);
        }

        if (constMode === 'live' && !(await ensureLivePayloadForRun(params))) {
            return;
        }

        // Every constellation mode: Earth-Fixed targets work with all of them.
        if (!(await ensureRunListsForRun(params))) {
            return;
        }

        // Skip saved TLEs when the active live analysis explicitly starts fresh.
        const startsFreshLiveSession =
            (replayOptionsVisible && replayMode === 'fresh') ||
            (analysisMode === 'footprint' && fpReplayOptionsVisible && fpReplayMode === 'fresh');
        const useSavedTles = startsFreshLiveSession ? false :
            (window.shouldUseSavedTles && window.shouldUseSavedTles());
        if (constMode === 'live' && getLiveSourceMode() === 'category' && useSavedTles) {
            const savedTlesData = window.getSavedTlesWithMetadata();
            if (savedTlesData && savedTlesData.satellites.length > 0) {
                // Pre-load TLEs to backend before opening viewer
                // Include captured_at as metadata; propagation uses scenario_epoch/resolved epoch.
                console.log('[Form Manager] Pre-loading saved TLEs to backend...');
                await fetch('/store_project_tles', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        tles: savedTlesData.satellites,
                        captured_at: savedTlesData.captured_at,
                        category_id: savedTlesData.category_id,
                        tle_source: savedTlesData.tle_source
                    })
                })
                    .then(r => r.json())
                    .then(data => {
                        if (data.success) {
                            console.log(`[Form Manager] Stored ${data.count} TLEs, opening viewer...`);
                            params.set('use_saved_tles', '1');
                        }
                        // Open viewer (with or without saved TLEs flag)
                        const route = getRouteForAnalysisMode(analysisMode);
                        return openViewerWithConfig(route, params);
                    })
                    .catch(err => {
                        console.error('[Form Manager] Failed to store TLEs:', err);
                        // Continue without saved TLEs
                        const route = getRouteForAnalysisMode(analysisMode);
                        return openViewerWithConfig(route, params);
                    });
                return; // Don't open window here, will be opened in promise handler
            }
        }

        // Open appropriate viewer (default path)
        const route = getRouteForAnalysisMode(analysisMode);
        await openViewerWithConfig(route, params);
        } finally {
            setRunButtonDisabled(false);
        }
    });
}

/**
 * Auto-save of form config, then open viewer immediately. Returns a promise
 * that resolves once the viewer tab has actually been opened (config save
 * itself stays fire-and-forget) -- callers await this so the Run Simulation
 * button isn't re-enabled, and a repeat click can't fire a second
 * /clear_current + run, until this one has actually gotten a tab open.
 */
function openViewerWithConfig(route, params) {
    const configData = collectFormData();
    // A save during this preparation must not reuse a previous viewer's output.
    window.currentProjectRunId = null;
    // The run_token pairs the viewer's run with the settings it is started
    // with, so a later save stores the run's results with them.
    const runToken = typeof window.rememberRunConfig === 'function'
        ? window.rememberRunConfig(configData)
        : `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
    params.set('run_token', runToken);
    // The run's settings reach the server before its viewer starts the run, so
    // the run is linked to them when it is reserved (never rejects; bounded).
    const settingsRecorded = typeof window.whenRunSettingsRecorded === 'function'
        ? window.whenRunSettingsRecorded(runToken)
        : Promise.resolve();
    // Clear user's Current folder of old CSV/JSON files before running
    const cleared = fetch('/clear_current', { method: 'POST' })
        .then(r => r.json())
        .then(data => {
            if (data && data.success) {
                console.log('[Form Manager] Cleared Current folder:', data.deleted_files || []);
            } else {
                console.warn('[Form Manager] clear_current returned error:', data && data.error);
            }
        })
        .catch(err => console.warn('[Form Manager] Failed to clear Current folder:', err));
    return Promise.all([cleared, settingsRecorded])
        .finally(() => {
            // Fire-and-forget auto-save of form config, then open viewer immediately.
            fetch('/save_run_config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                // usage_event marks this as a real Run Simulation for usage logging (run path only)
                body: JSON.stringify({ ...configData, usage_event: 'run_simulation' })
            })
                .then(r => r.json())
                .then(data => {
                    if (data.success) {
                        console.log('[Form Manager] Auto-saved config.json');
                    } else {
                        console.warn('[Form Manager] Config auto-save failed:', data.error);
                    }
                })
                .catch(err => console.warn('[Form Manager] Config auto-save failed:', err));

            // Fire-and-forget: open viewer immediately, don't wait for save
            window.open(route + '?' + params.toString(), '_blank');
        });
}

// =============================================================================
// GEO Mode Functionality
// =============================================================================

// GEO source toggle (manual/preset/live)
document.querySelectorAll('input[name="geo_source"]').forEach(radio => {
    radio.addEventListener('change', () => {
        document.querySelectorAll('.geo-source-option').forEach(opt => {
            opt.classList.toggle('selected', opt.querySelector('input').checked);
        });
        const geoSource = document.querySelector('input[name="geo_source"]:checked').value;
        document.getElementById('geo-manual-fields')?.classList.toggle('active', geoSource === 'manual');
        document.getElementById('geo-preset-fields')?.classList.toggle('active', geoSource === 'preset');
        document.getElementById('geo-live-fields')?.classList.toggle('active', geoSource === 'live');

        // Update preset info if preset mode selected
        if (geoSource === 'preset') {
            updateGeoPresetInfo();
        }

        // Refresh multibeam visibility (only available for manual source)
        updateSettingsVisibility();
    });
});

// GEO preset change handler
document.getElementById('geo_preset')?.addEventListener('change', () => {
    updateGeoPresetInfo();
});

// Update GEO preset info display
function updateGeoPresetInfo() {
    const presetInfoEl = document.getElementById('geo-preset-info');
    if (!presetInfoEl) return;

    const presetKey = document.getElementById('geo_preset')?.value;
    if (!presetKey) {
        presetInfoEl.innerHTML = '';
        return;
    }

    // Fetch preset info from server
    fetch(`/geo_preset_info/${presetKey}`)
        .then(r => r.json())
        .then(data => {
            if (data.error) {
                presetInfoEl.innerHTML = `<div class="preset-error">${data.error}</div>`;
                return;
            }
            let html = `<div class="preset-name">${data.name}</div>`;
            if (data.description) {
                html += `<div class="preset-desc">${data.description}</div>`;
            }
            html += `<div class="preset-sats">${data.satellites.length} satellites:</div>`;
            html += '<ul class="preset-sat-list">';
            data.satellites.forEach(sat => {
                html += `<li>${sat.name}: ${sat.lon}°E, inc ${sat.inc}°</li>`;
            });
            html += '</ul>';
            presetInfoEl.innerHTML = html;
        })
        .catch(err => {
            presetInfoEl.innerHTML = `<div class="preset-error">Failed to load preset info</div>`;
        });
}

// ──── Bulk selection toolbar (astra-shared#49 Step 5; reused for beams and targets) ────

/**
 * Select all / Delete selected (N) / Clear all for one list.
 * config: { prefix, listEl, rowSelector, rowId(rowEl), getIds(), removeIds(ids), itemLabel }
 * Rows carry a checkbox with [data-bulk-select]; the list's render calls
 * isSelected(id) for it and update() afterwards. Ticking a box never
 * re-renders, so a 1,000-row list stays responsive.
 */
function createBulkSelection(config) {
    const selected = new Set();
    const toolbar = document.getElementById(`${config.prefix}-bulk-toolbar`);
    const selectAll = document.getElementById(`${config.prefix}-select-all`);
    const deleteBtn = document.getElementById(`${config.prefix}-delete-selected`);
    const clearBtn = document.getElementById(`${config.prefix}-clear-all`);
    // The app's own dialog (project-manager.js); the form avoids native dialogs.
    // Without it, nothing is deleted.
    const confirmAsync = (title, message, ok) => (typeof window.showConfirm === 'function'
        ? window.showConfirm(title, message, ok, 'Cancel', true)
        : Promise.resolve(false));

    function update() {
        const ids = config.getIds().map(String);
        const present = new Set(ids);
        [...selected].forEach(id => { if (!present.has(id)) selected.delete(id); });
        const count = selected.size;
        if (toolbar) toolbar.hidden = ids.length === 0;
        if (deleteBtn) {
            deleteBtn.textContent = `Delete selected (${count.toLocaleString('en-US')})`;
            deleteBtn.disabled = count === 0;
        }
        if (selectAll) {
            selectAll.checked = ids.length > 0 && count === ids.length;
            selectAll.indeterminate = count > 0 && count < ids.length;
        }
    }

    config.listEl?.addEventListener('change', event => {
        const box = event.target.closest('[data-bulk-select]');
        const row = box?.closest(config.rowSelector);
        if (!row) return;
        const id = String(config.rowId(row));
        if (box.checked) selected.add(id); else selected.delete(id);
        update();
    });

    selectAll?.addEventListener('change', () => {
        selected.clear();
        if (selectAll.checked) config.getIds().forEach(id => selected.add(String(id)));
        config.listEl?.querySelectorAll('[data-bulk-select]').forEach(box => { box.checked = selectAll.checked; });
        update();
    });

    deleteBtn?.addEventListener('click', async () => {
        const ids = [...selected];
        if (!ids.length) return;
        if (ids.length > 1) {
            const ok = await confirmAsync(`Delete ${config.itemLabel}?`,
                `Delete ${ids.length.toLocaleString('en-US')} selected ${config.itemLabel}?`, 'Delete');
            if (!ok) return;
        }
        selected.clear();
        config.removeIds(ids);
    });

    clearBtn?.addEventListener('click', async () => {
        const ids = config.getIds().map(String);
        if (!ids.length) return;
        const ok = await confirmAsync(`Clear all ${config.itemLabel}?`,
            `Delete all ${ids.length.toLocaleString('en-US')} ${config.itemLabel}?`, 'Clear all');
        if (!ok) return;
        selected.clear();
        config.removeIds(ids);
    });

    return {
        isSelected: id => selected.has(String(id)),
        reset() { selected.clear(); update(); },
        update,
    };
}

// GEO satellite list management
let geoSatellites = [];
let geoSatIdCounter = 0;
let geoSelection = null;  // created below, after the list's listeners

// Ceiling on one GEO/IGSO satellite list (astra-shared#49, decision D7). Keep
// in sync with MAX_GEO_SATELLITES in satellite_planner.py.
const MAX_GEO_SATELLITES = 1000;
const GEO_SAT_CAP_MESSAGE = `Maximum of ${MAX_GEO_SATELLITES.toLocaleString('en-US')} GEO/IGSO satellites reached.`;

// Decision D5: names must be unique after trimming spaces and ignoring case,
// and may not be empty. Longitudes and inclinations may repeat.
const geoNameKey = name => String(name ?? '').trim().toLowerCase();

// used: a Set of geoNameKey values. The returned name is added to it.
function nextFreeGeoName(used) {
    let n = used.size + 1;
    while (used.has(geoNameKey(`GEO-${n}`))) n++;
    used.add(geoNameKey(`GEO-${n}`));
    return `GEO-${n}`;
}

// The names (as typed) that are empty or used more than once, in list order.
function duplicateGeoNames(list) {
    const seen = new Set();
    const dups = new Set();
    let hasEmpty = false;
    list.forEach(sat => {
        const key = geoNameKey(sat.name);
        if (!key) { hasEmpty = true; return; }
        if (seen.has(key)) dups.add(String(sat.name).trim());
        seen.add(key);
    });
    return { dups: [...dups], hasEmpty };
}

function escapeGeoSatHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[char]));
}

function showGeoSatMessage(message) {
    const el = document.getElementById('geo-sat-message');
    if (!el) return;
    el.textContent = message || '';
    el.hidden = !message;
}

// Replace the whole list at once: one render and one JSON write, so loading a
// project or importing a file stays fast at the cap (the old add-one-at-a-time
// loop re-rendered after every satellite and took ~14 s for 1,000).
function setGeoSatellites(list) {
    geoSatIdCounter = 0;
    const source = Array.isArray(list) ? list : [];
    // An empty name gets the next free GEO-n, as the CSV import does, so a
    // hand-edited or CLI project without names runs without retyping (R2-6).
    // Repeated names are kept; Run says which to change.
    const used = new Set(source.map(sat => geoNameKey(sat?.name)).filter(Boolean));
    geoSatellites = source.map(sat => ({
        id: geoSatIdCounter++,
        name: String(sat?.name ?? '').trim() || nextFreeGeoName(used),
        lon: Number(sat?.lon) || 0,
        inc: Number(sat?.inc) || 0,
    }));
    showGeoSatMessage('');
    clearImportBoxes('geo');
    geoSelection?.reset();  // ids are reassigned
    renderGeoSatelliteList();
    updateGeoSatellitesJson();
}

// Remove many satellites with one filter, one render and one JSON write.
function removeGeoSatellites(ids) {
    syncGeoSatellitesFromDom();
    const drop = new Set(ids.map(String));
    geoSatellites = geoSatellites.filter(sat => !drop.has(String(sat.id)));
    showGeoSatMessage('');
    clearImportBoxes('geo');
    renderGeoSatelliteList();
    updateGeoSatellitesJson();
}

function addGeoSatellite(name = '', lon = 0, inc = 0) {
    if (geoSatellites.length >= MAX_GEO_SATELLITES) {
        showGeoSatMessage(GEO_SAT_CAP_MESSAGE);
        return false;
    }
    const id = geoSatIdCounter++;
    geoSatellites.push({ id, name, lon, inc });
    renderGeoSatelliteList();
    updateGeoSatellitesJson();
    return true;
}

function removeGeoSatellite(id) {
    geoSatellites = geoSatellites.filter(sat => sat.id !== id);
    showGeoSatMessage('');
    renderGeoSatelliteList();
    updateGeoSatellitesJson();
}

function updateGeoSatellite(id, field, value) {
    const sat = geoSatellites.find(s => s.id === id);
    if (!sat) return true;
    if (field === 'name') {
        const name = String(value ?? '').trim();
        const key = geoNameKey(name);
        const clash = key && geoSatellites.find(s => s.id !== id && geoNameKey(s.name) === key);
        if (!key || clash) {
            showGeoSatMessage(!key
                ? 'A satellite name is required.'
                : `The name "${name}" is already used by satellite #${geoSatellites.indexOf(clash) + 1}. Names must be unique.`);
            return false;
        }
        sat.name = name;
        showGeoSatMessage('');
    } else {
        sat[field] = parseFloat(value) || 0;
    }
    updateGeoSatellitesJson();
    return true;
}

function updateGeoAddButton() {
    const button = document.getElementById('add-geo-sat-btn');
    if (!button) return;
    const full = geoSatellites.length >= MAX_GEO_SATELLITES;
    button.disabled = full;
    button.title = full ? GEO_SAT_CAP_MESSAGE : '';
    if (full) showGeoSatMessage(GEO_SAT_CAP_MESSAGE);
}

function renderGeoSatelliteList() {
    const listEl = document.getElementById('geo-satellite-list');
    if (!listEl) return;
    updateGeoAddButton();

    if (geoSatellites.length === 0) {
        listEl.innerHTML = '<div class="geo-sat-empty">No satellites defined. Click "+ Add Satellite" to add one.</div>';
        geoSelection?.update();
        return;
    }

    // Names come from users and files, so every value is escaped. Events are
    // handled by one delegated listener (below), not inline handlers.
    listEl.innerHTML = geoSatellites.map((sat, index) => `
        <div class="geo-sat-entry geo-satellite-entry" data-id="${sat.id}">
            <input type="checkbox" class="bulk-row-check" data-bulk-select aria-label="Select satellite ${index + 1}"${geoSelection?.isSelected(sat.id) ? ' checked' : ''}>
            <div class="geo-sat-num">#${index + 1}</div>
            <div class="geo-sat-fields">
                <input type="text" class="geo-sat-name" placeholder="Name" value="${escapeGeoSatHtml(sat.name)}"
                       data-geo-field="name" aria-label="Satellite name">
                <div class="geo-sat-field">
                    <label>Lon (°E)</label>
                    <input type="number" class="geo-sat-lon" value="${escapeGeoSatHtml(sat.lon)}" step="any" min="-180" max="180" required
                           data-geo-field="lon">
                </div>
                <div class="geo-sat-field">
                    <label>Inc (°)</label>
                    <input type="number" class="geo-sat-inc" value="${escapeGeoSatHtml(sat.inc)}" step="any" min="0" max="90" required
                           data-geo-field="inc">
                </div>
            </div>
            <button type="button" class="geo-sat-remove" data-geo-remove title="Remove satellite" aria-label="Remove satellite">&times;</button>
        </div>`).join('');
    geoSelection?.update();
}

document.getElementById('geo-satellite-list')?.addEventListener('change', event => {
    const input = event.target.closest('[data-geo-field]');
    const entry = input?.closest('.geo-satellite-entry');
    if (!entry) return;
    const id = parseInt(entry.dataset.id, 10);
    const accepted = updateGeoSatellite(id, input.dataset.geoField, input.value);
    // Rejected: put the previous name back. Accepted: show the stored, trimmed
    // name, so a later sync from the page cannot bring the spaces back (R2-3).
    if (input.dataset.geoField === 'name') {
        const sat = geoSatellites.find(s => s.id === id);
        if (sat && (!accepted || input.value !== sat.name)) input.value = sat.name;
    }
});

document.getElementById('geo-satellite-list')?.addEventListener('click', event => {
    const entry = event.target.closest('[data-geo-remove]')?.closest('.geo-satellite-entry');
    if (entry) removeGeoSatellite(parseInt(entry.dataset.id, 10));
});

geoSelection = createBulkSelection({
    prefix: 'geo',
    listEl: document.getElementById('geo-satellite-list'),
    rowSelector: '.geo-satellite-entry',
    rowId: row => row.dataset.id,
    getIds: () => geoSatellites.map(sat => sat.id),
    removeIds: removeGeoSatellites,
    itemLabel: 'satellites',
});
window.removeGeoSatellites = removeGeoSatellites;

function syncGeoSatellitesFromDom() {
    document.querySelectorAll('#geo-satellite-list .geo-satellite-entry').forEach((entry) => {
        const id = parseInt(entry.dataset.id, 10);
        const sat = geoSatellites.find(s => s.id === id);
        if (!sat) return;
        const nameEl = entry.querySelector('.geo-sat-name');
        const lonEl = entry.querySelector('.geo-sat-lon');
        const incEl = entry.querySelector('.geo-sat-inc');
        if (nameEl) sat.name = nameEl.value.trim();
        if (lonEl) sat.lon = parseFloat(lonEl.value) || 0;
        if (incEl) sat.inc = parseFloat(incEl.value) || 0;
    });
    updateGeoSatellitesJson();
}

// Save uses the checks it had before #168: the lon/inc inputs. The 1,000 cap and
// the D5 name rules apply at Run only (forRun), in GEO mode. A project keeps
// its GEO list in every mode, and Save must not be refused over a list the user
// cannot see (review round 2, R2-1). The server likewise judges saves as before.
function validateGeoSatellitesForUi({ forRun = false } = {}) {
    const geoSource = document.querySelector('input[name="geo_source"]:checked')?.value || 'manual';
    if (geoSource !== 'manual') return true;

    const satelliteInputs = document.querySelectorAll(
        '#geo-satellite-list .geo-sat-lon, #geo-satellite-list .geo-sat-inc'
    );
    for (const input of satelliteInputs) {
        if (!validateNativeInput(input)) return false;
    }

    syncGeoSatellitesFromDom();
    if (!forRun) return true;
    if (geoSatellites.length > MAX_GEO_SATELLITES) {
        const extra = geoSatellites.length - MAX_GEO_SATELLITES;
        alert(`The GEO/IGSO list has ${geoSatellites.length.toLocaleString('en-US')} satellites. ` +
            `The maximum is ${MAX_GEO_SATELLITES.toLocaleString('en-US')}. Remove ${extra.toLocaleString('en-US')} before running.`);
        return false;
    }
    // D5. Covers older projects saved with duplicate or empty names.
    const { dups, hasEmpty } = duplicateGeoNames(geoSatellites);
    if (hasEmpty || dups.length) {
        const parts = [];
        if (hasEmpty) parts.push('Every satellite needs a name.');
        if (dups.length) parts.push(`These names are used more than once: ${dups.join(', ')}.`);
        alert(`${parts.join(' ')} Satellite names must be unique. Change them before running.`);
        return false;
    }
    return true;
}

function updateGeoSatellitesJson() {
    const jsonEl = document.getElementById('geo_satellites_json');
    if (jsonEl) {
        // Names are required (D5), so there is no GEO-<id> fallback that could
        // clash with a typed name.
        const satsForJson = geoSatellites.map(sat => ({
            name: sat.name,
            lon: sat.lon,
            inc: sat.inc
        }));
        jsonEl.value = JSON.stringify(satsForJson);
    }
}

// Export GEO functions and state for global access
window.addGeoSatellite = addGeoSatellite;
window.setGeoSatellites = setGeoSatellites;
window.removeGeoSatellite = removeGeoSatellite;
window.updateGeoSatellite = updateGeoSatellite;
window.validateGeoSatellitesForUi = validateGeoSatellitesForUi;
window.MAX_GEO_SATELLITES = MAX_GEO_SATELLITES;
// A getter, so readers always see the current list: the array is replaced on
// every remove and set, and a plain assignment went stale after the first one.
Object.defineProperty(window, 'geoSatellites', {
    configurable: true,
    get: () => geoSatellites,
});

// Helper to clear and reload satellites
window.clearGeoSatellites = function () {
    setGeoSatellites([]);
};

// ──── CSV import (astra-shared#49 Step 4; reused for beams and targets) ────

function showImportBox(el, lines) {
    if (!el) return;
    el.replaceChildren(...lines.map(line => {
        const div = document.createElement('div');
        div.textContent = line;  // values come from the file
        return div;
    }));
    el.hidden = !lines.length;
}

// Hide one list's import status and error lines ('geo', 'beam' or 'target').
// Called whenever the list is replaced, loaded, reset or bulk-deleted, so an
// "Imported N ..." line never describes a list that has since changed (R2-5).
// importCsvList writes its status after apply(), so a fresh import keeps its line.
function clearImportBoxes(prefix) {
    showImportBox(document.getElementById(`${prefix}-import-errors`), []);
    showImportBox(document.getElementById(`${prefix}-import-status`), []);
}

/**
 * Read one CSV file into a list, all or nothing.
 * config: { file, columns, maxRows, itemLabel, currentCount, errorsEl, statusEl,
 *           toItems(rows) -> items, apply(items) }
 * The list changes only when the whole file is valid and, for a non-empty
 * list, the user confirms the replacement (decisions D2-D6).
 */
async function importCsvList(config) {
    const { file, errorsEl, statusEl, itemLabel } = config;
    showImportBox(errorsEl, []);
    showImportBox(statusEl, []);
    const fileError = window.checkCsvFile(file);
    if (fileError) {
        showImportBox(errorsEl, [`Could not import. The list was not changed.`, fileError]);
        return false;
    }
    let text;
    try {
        text = await file.text();
    } catch (err) {
        showImportBox(errorsEl, [`Could not read ${file.name}. The list was not changed.`]);
        return false;
    }
    const { rows, errors } = window.parseCsvTable(text, config.columns, { maxRows: config.maxRows, itemLabel });
    if (errors.length) {
        showImportBox(errorsEl, [`Could not import ${file.name}. The list was not changed.`, ...window.formatCsvErrors(errors)]);
        return false;
    }
    const items = config.toItems(rows);
    if (config.currentCount > 0) {
        // The app's own dialog (project-manager.js); without it nothing is replaced.
        const confirm = typeof window.showConfirm === 'function'
            ? window.showConfirm
            : () => Promise.resolve(false);
        const ok = await confirm(
            `Replace ${itemLabel}?`,
            `Replace ${config.currentCount.toLocaleString('en-US')} ${itemLabel} with ` +
                `${items.length.toLocaleString('en-US')} from ${file.name}?`,
            'Replace', 'Cancel', true
        );
        if (!ok) return false;
    }
    config.apply(items);
    showImportBox(statusEl, [`Imported ${items.length.toLocaleString('en-US')} ${itemLabel} from ${file.name}.`]);
    return true;
}

const GEO_CSV_COLUMNS = [
    { key: 'name', type: 'text', unique: 'casefold' },  // empty cells get the next free GEO-n
    { key: 'lon', type: 'number', required: true, min: -180, max: 180 },
    { key: 'inc', type: 'number', required: true, min: 0, max: 90 },
];

async function importGeoSatellitesCsv(file) {
    syncGeoSatellitesFromDom();
    return importCsvList({
        file,
        columns: GEO_CSV_COLUMNS,
        maxRows: MAX_GEO_SATELLITES,
        itemLabel: 'satellites',
        currentCount: geoSatellites.length,
        errorsEl: document.getElementById('geo-import-errors'),
        statusEl: document.getElementById('geo-import-status'),
        toItems: rows => {
            const used = new Set(rows.map(r => geoNameKey(r.values.name)).filter(Boolean));
            return rows.map(({ values }) => ({
                name: values.name || nextFreeGeoName(used),
                lon: values.lon,
                inc: values.inc,
            }));
        },
        apply: setGeoSatellites,
    });
}
window.importGeoSatellitesCsv = importGeoSatellitesCsv;

document.getElementById('geo-import-btn')?.addEventListener('click', () => {
    document.getElementById('geo-import-file')?.click();
});
document.getElementById('geo-import-file')?.addEventListener('change', async event => {
    const input = event.target;
    try {
        if (input.files && input.files[0]) await importGeoSatellitesCsv(input.files[0]);
    } finally {
        input.value = '';  // so the same, corrected file can be picked again
    }
});

// Add GEO satellite button handler. The new name skips every name in use, so a
// delete followed by an add cannot repeat one (D5).
document.getElementById('add-geo-sat-btn')?.addEventListener('click', () => {
    syncGeoSatellitesFromDom();
    const used = new Set(geoSatellites.map(sat => geoNameKey(sat.name)));
    addGeoSatellite(nextFreeGeoName(used), 0, 0);
});

// Initialize GEO satellite list with one default entry
document.addEventListener('DOMContentLoaded', () => {
    if (document.getElementById('geo-satellite-list') && geoSatellites.length === 0) {
        // Don't auto-add satellite - let user add manually
        renderGeoSatelliteList();
    }
});

// ──── Multibeam CINR Beam Management ────

let multibeamBeams = [];
let beamIdCounter = 0;
let beamSelection = null;  // created below, after the list's listeners
const MAX_BEAMS = 100;

// Frequency group colors for visual distinction
const FREQ_GROUP_COLORS = ['#4e79a7', '#e15759', '#76b7b2', '#f28e2b'];

const currentReuseFactor = () => parseInt(document.getElementById('freq_reuse_factor')?.value) || 3;

function addBeam(label = '', targetLat = 0, targetLon = 0, freqGroup = 1) {
    if (multibeamBeams.length >= MAX_BEAMS) return;
    const id = beamIdCounter++;
    multibeamBeams.push({ id, label, target_lat: targetLat, target_lon: targetLon, freq_group: freqGroup });
    renderBeamList();
    updateBeamsJson();
}

// Replace the whole beam list: one render and one JSON write (project load, CSV import).
function setBeams(list) {
    beamIdCounter = 0;
    multibeamBeams = (Array.isArray(list) ? list : []).map(beam => ({
        id: beamIdCounter++,
        label: String(beam?.label ?? ''),
        target_lat: Number(beam?.target_lat) || 0,
        target_lon: Number(beam?.target_lon) || 0,
        freq_group: parseInt(beam?.freq_group) || 1,
    }));
    beamSelection?.reset();
    clearImportBoxes('beam');
    renderBeamList();
    updateBeamsJson();
}

function removeBeam(id) {
    multibeamBeams = multibeamBeams.filter(b => b.id !== id);
    renderBeamList();
    updateBeamsJson();
}

function removeBeams(ids) {
    const drop = new Set(ids.map(String));
    multibeamBeams = multibeamBeams.filter(beam => !drop.has(String(beam.id)));
    clearImportBoxes('beam');
    renderBeamList();
    updateBeamsJson();
}

function updateBeam(id, field, value) {
    const beam = multibeamBeams.find(b => b.id === id);
    if (beam) {
        if (field === 'label') {
            beam.label = value;
        } else if (field === 'freq_group') {
            beam.freq_group = parseInt(value) || 1;
        } else {
            beam[field] = parseFloat(value) || 0;
        }
        updateBeamsJson();
    }
}

function renderBeamList() {
    const listEl = document.getElementById('multibeam-list');
    if (!listEl) return;

    const fr = parseInt(document.getElementById('freq_reuse_factor')?.value) || 3;

    const addBtn = document.getElementById('add-beam-btn');
    if (addBtn) {
        addBtn.disabled = multibeamBeams.length >= MAX_BEAMS;
        addBtn.title = addBtn.disabled ? `Maximum of ${MAX_BEAMS} beams reached.` : '';
    }

    if (multibeamBeams.length === 0) {
        listEl.innerHTML = '<div class="geo-sat-empty">No beams defined. Click "+ Add Beam" to add one.</div>';
        beamSelection?.update();
        return;
    }

    let html = '';
    multibeamBeams.forEach((beam, index) => {
        // Clamp freq_group to current FR factor
        if (beam.freq_group > fr) {
            beam.freq_group = ((beam.freq_group - 1) % fr) + 1;
            updateBeamsJson();
        }

        // Build freq group options
        let fgOptions = '';
        for (let g = 1; g <= fr; g++) {
            fgOptions += `<option value="${g}" ${beam.freq_group === g ? 'selected' : ''}>G${g}</option>`;
        }

        const groupColor = FREQ_GROUP_COLORS[(beam.freq_group - 1) % FREQ_GROUP_COLORS.length];

        html += `
        <div class="geo-sat-entry multibeam-entry" data-id="${beam.id}" style="border-left: 3px solid ${groupColor};">
            <input type="checkbox" class="bulk-row-check" data-bulk-select aria-label="Select beam ${index + 1}"${beamSelection?.isSelected(beam.id) ? ' checked' : ''}>
            <div class="geo-sat-num">#${index + 1}</div>
            <div class="geo-sat-fields">
                <input type="text" class="geo-sat-name" placeholder="Label" value="${escapeGeoSatHtml(beam.label)}"
                       data-beam-field="label" aria-label="Beam label">
                <div class="geo-sat-field">
                    <label>Lat (°)</label>
                    <input type="number" value="${escapeGeoSatHtml(beam.target_lat)}" step="any" min="-90" max="90"
                           data-beam-field="target_lat">
                </div>
                <div class="geo-sat-field">
                    <label>Lon (°)</label>
                    <input type="number" value="${escapeGeoSatHtml(beam.target_lon)}" step="any" min="-180" max="180"
                           data-beam-field="target_lon">
                </div>
                <div class="geo-sat-field">
                    <label>Freq</label>
                    <select data-beam-field="freq_group">
                        ${fgOptions}
                    </select>
                </div>
            </div>
            <button type="button" class="geo-sat-remove" data-beam-remove title="Remove beam" aria-label="Remove beam">&times;</button>
        </div>`;
    });
    listEl.innerHTML = html;
    beamSelection?.update();
}

// One delegated listener per event, instead of inline handlers on every row.
document.getElementById('multibeam-list')?.addEventListener('change', event => {
    const input = event.target.closest('[data-beam-field]');
    const entry = input?.closest('.multibeam-entry');
    if (!entry) return;
    updateBeam(parseInt(entry.dataset.id, 10), input.dataset.beamField, input.value);
    if (input.dataset.beamField === 'freq_group') renderBeamList();  // the row's group colour
});

document.getElementById('multibeam-list')?.addEventListener('click', event => {
    const entry = event.target.closest('[data-beam-remove]')?.closest('.multibeam-entry');
    if (entry) removeBeam(parseInt(entry.dataset.id, 10));
});

beamSelection = createBulkSelection({
    prefix: 'beam',
    listEl: document.getElementById('multibeam-list'),
    rowSelector: '.multibeam-entry',
    rowId: row => row.dataset.id,
    getIds: () => multibeamBeams.map(beam => beam.id),
    removeIds: removeBeams,
    itemLabel: 'beams',
});

// CSV import for beams (astra-ui-app#133). freq_group is checked against the
// current reuse factor and never clamped; an empty or absent freq_group gets
// the round-robin group that + Add Beam would give.
async function importBeamsCsv(file) {
    const fr = currentReuseFactor();
    return importCsvList({
        file,
        columns: [
            { key: 'label', type: 'text' },
            { key: 'target_lat', type: 'number', required: true, min: -90, max: 90 },
            { key: 'target_lon', type: 'number', required: true, min: -180, max: 180 },
            { key: 'freq_group', type: 'number', integer: true, min: 1, max: fr, optionalColumn: true },
        ],
        maxRows: MAX_BEAMS,
        itemLabel: 'beams',
        currentCount: multibeamBeams.length,
        errorsEl: document.getElementById('beam-import-errors'),
        statusEl: document.getElementById('beam-import-status'),
        toItems: rows => rows.map(({ values }, index) => ({
            label: values.label || `Beam-${index + 1}`,
            target_lat: values.target_lat,
            target_lon: values.target_lon,
            freq_group: values.freq_group ?? ((index % fr) + 1),
        })),
        apply: setBeams,
    });
}
window.importBeamsCsv = importBeamsCsv;

document.getElementById('beam-import-btn')?.addEventListener('click', () => {
    document.getElementById('beam-import-file')?.click();
});
document.getElementById('beam-import-file')?.addEventListener('change', async event => {
    const input = event.target;
    try {
        if (input.files && input.files[0]) await importBeamsCsv(input.files[0]);
    } finally {
        input.value = '';
    }
});

function updateBeamsJson() {
    const jsonEl = document.getElementById('multibeam_json');
    if (jsonEl) {
        const beamsForJson = multibeamBeams.map(b => ({
            label: b.label || `Beam-${b.id + 1}`,
            target_lat: b.target_lat,
            target_lon: b.target_lon,
            freq_group: b.freq_group,
        }));
        jsonEl.value = JSON.stringify(beamsForJson);
    }
}

// Export beam functions for global access (project-manager)
window.addBeam = addBeam;
window.setBeams = setBeams;
window.removeBeam = removeBeam;
window.removeBeams = removeBeams;
window.updateBeam = updateBeam;

window.clearBeams = function () {
    setBeams([]);
};

// Beam mode radios: "Single beam" (#multibeam_single, value 0) and
// "Multibeam" (#multibeam_enabled, value 1). Everything else still reads
// #multibeam_enabled.checked, so it behaves like the old checkbox.
function setMultibeamMode(enabled) {
    const multi = document.getElementById('multibeam_enabled');
    const single = document.getElementById('multibeam_single');
    if (multi) multi.checked = !!enabled;
    if (single) single.checked = !enabled;
    const cfg = document.getElementById('multibeam-config');
    if (cfg) cfg.style.display = enabled ? '' : 'none';
}
window.setMultibeamMode = setMultibeamMode;

document.querySelectorAll('input[name="multibeam_enabled"]').forEach(radio => {
    radio.addEventListener('change', () => {
        setMultibeamMode(document.getElementById('multibeam_enabled')?.checked || false);
        updateCnReceiverVisibility();
        updateEarthFixedControls();
    });
});

// FR change handler - re-render beam list to update freq group dropdowns
document.getElementById('freq_reuse_factor')?.addEventListener('change', () => {
    renderBeamList();
});

// Add Beam button handler
document.getElementById('add-beam-btn')?.addEventListener('click', () => {
    const fr = parseInt(document.getElementById('freq_reuse_factor')?.value) || 3;
    // Default new beam: assign to next group round-robin
    const nextGroup = (multibeamBeams.length % fr) + 1;
    addBeam('Beam-' + (multibeamBeams.length + 1), 0, 0, nextGroup);
});

