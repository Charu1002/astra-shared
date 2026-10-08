#!/usr/bin/env node

// Footprint Rx threshold default (bug 9 / PR #81): run the production functions
// from form-manager.js and project-manager.js against a small DOM double.
//
// The threshold follows the mode (-115 dBm for GEO, -110 otherwise) until the
// user chooses a value. "Chosen" is a flag, not a value: a typed -110 is kept,
// and since save always writes a threshold, a loaded project is explicit only
// if it recorded the flag (legacy projects: -110/-115 count as defaults).
const fs = require('fs');
const assert = require('assert');

const fm = fs.readFileSync('static/js/form-manager.js', 'utf8').replace(/\r\n/g, '\n');
const pm = fs.readFileSync('static/js/project-manager.js', 'utf8').replace(/\r\n/g, '\n');

function extractFn(src, name) {
    const start = src.indexOf(`function ${name}(`);
    assert(start >= 0, `missing ${name}`);
    const end = src.indexOf('\n}\n', start);
    return src.slice(start, end + 3);
}
function between(src, startMarker, endMarker) {
    const s = src.indexOf(startMarker);
    assert(s >= 0, `missing ${startMarker}`);
    const e = src.indexOf(endMarker, s);
    assert(e >= 0, `missing end ${endMarker}`);
    return src.slice(s, e + endMarker.length);
}

const constLine = fm.match(/const LIVE_GEO_COMSAT_VALUES = .*\n/)[0];
const inputListener = between(fm, `document.querySelector('[name="rx_power_threshold_dbm"]')?.addEventListener('input'`, '\n});\n');
const fpLoad = between(extractFn(pm, 'populateForm'), '    const fp = data.analysis?.footprint || {};', '\n    if (fp.duration_h');
const populateFootprint = `function populateFootprint(data) {\n${fpLoad.replace(/\n    if \(fp\.duration_h$/, '')}\n}`;
const reset = extractFn(pm, 'resetFormToDefaults');
// The app's own change listeners for the live source and category selects.
const sourceListener = between(fm, "document.getElementById('live_source_select')?.addEventListener('change'", '\n});\n');
const categoryListener = between(fm, `document.querySelector('[name="live_constellation"]')?.addEventListener('change'`, '\n});\n');
// The exact expressions the app uses to save the flag and send it with a run.
const saveExpr = pm.match(/rx_power_threshold_user_set: (.*),\n/)[1];
const sendExpr = fm.match(/params\.set\('rx_power_threshold_explicit', (.*)\);\n/)[1];

class Ev { constructor(type) { this.type = type; } }
class El {
    constructor(props) { Object.assign(this, { listeners: {}, dataset: {}, style: {}, tagName: 'INPUT' }, props); }
    addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
    dispatchEvent(ev) { ev.target = this; (this.listeners[ev.type] || []).forEach(f => f(ev)); }
    closest() { return null; }
}

function setup({ liveCategory = '52', liveSource = 'category' } = {}) {
    const radios = [];
    const radio = (name, value, checked) => {
        const r = new El({ type: 'radio', name, value, checked, defaultChecked: checked });
        radios.push(r);
        return r;
    };
    ['coverage', 'point', 'footprint'].forEach(v => radio('analysis_mode', v, v === 'coverage'));
    ['synthetic', 'live', 'geo', 'fixed'].forEach(v => radio('const_mode', v, v === 'synthetic'));
    ['manual', 'preset', 'live'].forEach(v => radio('geo_source', v, v === 'manual'));
    const threshold = new El({ name: 'rx_power_threshold_dbm', value: '-110', defaultValue: '-110', type: 'number' });
    const groups = { 'LEO Broadband': ['52', '53'], 'GNSS': ['20'], 'GEO Comsat': ['100', '101', '102', '103', '104'] };
    const options = [];
    for (const [label, ids] of Object.entries(groups)) for (const id of ids) options.push({ value: id, parentElement: { label } });
    const select = new El({ name: 'live_constellation', tagName: 'SELECT', options, _v: liveCategory, querySelector: () => null });
    Object.defineProperty(select, 'value', { get() { return this._v; }, set(v) { this._v = String(v); } });
    Object.defineProperty(select, 'selectedOptions', { get() { return options.filter(o => o.value === this._v); } });
    const sourceSelect = new El({ id: 'live_source_select', tagName: 'SELECT', value: liveSource, querySelector: () => null });
    const all = [...radios, threshold, select];
    const document = {
        getElementById: id => (id === 'live_source_select' ? sourceSelect : null),
        querySelector: s => {
            let m = s.match(/^input\[name="([^"]+)"\]:checked$/);
            if (m) return radios.find(r => r.name === m[1] && r.checked) || null;
            m = s.match(/\[name="([^"]+)"\]/);
            if (m) return all.find(e => e.name === m[1]) || null;
            return null;
        },
        querySelectorAll: () => all,
    };
    const code = [
        constLine,
        extractFn(fm, 'getLiveSourceMode'),
        extractFn(fm, 'shouldUseGeoFootprintThresholdDefault'),
        extractFn(fm, 'updateFootprintThresholdDefault'),
        inputListener,
        sourceListener,
        categoryListener,
        populateFootprint,
        reset,
        `function savedFlag() { return ${saveExpr}; }`,
        `function sentFlag() { const thresholdInput = document.querySelector('[name="rx_power_threshold_dbm"]'); return ${sendExpr}; }`,
        'return { updateFootprintThresholdDefault, populateFootprint, resetFormToDefaults, savedFlag, sentFlag };',
    ].join('\n');
    const stubs = 'function setEpochInputToCurrent(){}\nfunction updateLiveSourceUi(){}\nfunction hideTleStatusDisplay(){}\nfunction updateN2yoCategoryAvailability(){}\n';
    const quiet = { log() {}, warn() {}, error: console.error };
    const api = new Function('document', 'window', 'Event', 'console', stubs + code)(document, {}, Ev, quiet);
    // As in form-manager.js: every mode change re-applies the default.
    radios.forEach(r => r.addEventListener('change', () => api.updateFootprintThresholdDefault()));
    api.resetFormToDefaults();
    const click = (name, value) => {
        radios.filter(r => r.name === name).forEach(r => { r.checked = r.value === value; });
        radios.find(r => r.name === name && r.value === value).dispatchEvent(new Ev('change'));
    };
    const type = v => { threshold.value = v; threshold.dispatchEvent(new Ev('input')); };
    return { api, threshold, select, sourceSelect, click, type };
}

let n = 0;
function check(name, got, want) {
    assert.strictEqual(String(got), String(want), `${name}: got ${got}, want ${want}`);
    n += 1;
}

// Mode-following default
let t = setup();
t.click('const_mode', 'geo'); t.click('analysis_mode', 'footprint');
check('manual GEO footprint defaults to -115', t.threshold.value, '-115');
check('an untouched default is not sent as explicit', t.api.sentFlag(), '0');
check('an untouched default is saved as not user-set', t.api.savedFlag(), false);
t.click('const_mode', 'synthetic');
check('back to synthetic follows to -110', t.threshold.value, '-110');

// A typed value is kept, whatever it is
for (const v of ['-110', '-115', '-100']) {
    t = setup();
    t.click('const_mode', 'geo'); t.click('analysis_mode', 'footprint');
    t.type(v);
    t.click('analysis_mode', 'coverage'); t.click('analysis_mode', 'footprint'); t.click('const_mode', 'synthetic');
    check(`typed ${v} survives mode changes`, t.threshold.value, v);
    check(`typed ${v} is sent as explicit`, t.api.sentFlag(), '1');
    check(`typed ${v} is saved as user-set`, t.api.savedFlag(), true);
}

// New Project clears the choice
t = setup();
t.click('const_mode', 'geo'); t.click('analysis_mode', 'footprint'); t.type('-120');
t.api.resetFormToDefaults();
t.click('const_mode', 'geo'); t.click('analysis_mode', 'footprint');
check('New Project after a typed value: GEO default again', t.threshold.value, '-115');
check('New Project clears the flag', t.api.sentFlag(), '0');

// Loading a project: the saved flag decides
t = setup();
t.click('const_mode', 'geo'); t.click('geo_source', 'preset'); t.click('analysis_mode', 'coverage');
t.api.populateFootprint({ analysis: { footprint: { rx_power_threshold_dbm: -110, rx_power_threshold_user_set: false } } });
t.click('analysis_mode', 'footprint');
check('GEO preset project with an untouched -110 -> Footprint gets -115 (the PR #81 P1)', t.threshold.value, '-115');

t = setup();
t.click('const_mode', 'geo'); t.click('analysis_mode', 'footprint');
t.api.populateFootprint({ analysis: { footprint: { rx_power_threshold_dbm: -110, rx_power_threshold_user_set: true } } });
t.click('analysis_mode', 'coverage'); t.click('analysis_mode', 'footprint');
check('a project whose user chose -110 keeps it', t.threshold.value, '-110');
check('...and sends it as explicit', t.api.sentFlag(), '1');

t = setup();
t.click('analysis_mode', 'footprint');
t.api.populateFootprint({ analysis: { footprint: { rx_power_threshold_dbm: -110, rx_power_threshold_user_set: false } } });
t.click('const_mode', 'geo');
check('LEO footprint project -> switch to GEO gets -115', t.threshold.value, '-115');

t = setup();
t.click('const_mode', 'geo'); t.click('analysis_mode', 'footprint');
t.api.populateFootprint({ analysis: { footprint: { rx_power_threshold_dbm: -115, rx_power_threshold_user_set: false } } });
t.click('const_mode', 'synthetic');
check('GEO project with the auto -115 -> synthetic gets -110', t.threshold.value, '-110');

// Legacy projects (saved before the flag existed)
t = setup();
t.click('const_mode', 'geo'); t.click('analysis_mode', 'coverage');
t.api.populateFootprint({ analysis: { footprint: { rx_power_threshold_dbm: -110 } } });
t.click('analysis_mode', 'footprint');
check('legacy -110 is a default: GEO footprint gets -115', t.threshold.value, '-115');

t = setup();
t.click('const_mode', 'geo'); t.click('analysis_mode', 'footprint');
t.api.populateFootprint({ analysis: { footprint: { rx_power_threshold_dbm: -120 } } });
t.click('const_mode', 'synthetic');
check('legacy -120 was typed: kept', t.threshold.value, '-120');
check('...and sent as explicit', t.api.sentFlag(), '1');

t = setup();
t.click('const_mode', 'geo'); t.click('analysis_mode', 'footprint');
t.api.populateFootprint({ analysis: { footprint: { rx_power_threshold_dbm: -110 } } });
check('loading applies the default for the loaded mode at once', t.threshold.value, '-115');

// Live constellation mode
for (const [category, want] of [['100', '-115'], ['104', '-115'], ['52', '-110'], ['20', '-110']]) {
    t = setup({ liveCategory: category });
    t.click('const_mode', 'live'); t.click('analysis_mode', 'footprint');
    check(`live category ${category}`, t.threshold.value, want);
}
t = setup({ liveCategory: '52' });
t.click('const_mode', 'live'); t.click('analysis_mode', 'footprint');
t.select.value = '100'; t.select.dispatchEvent(new Ev('change'));
check('live category change 52 -> 100 updates', t.threshold.value, '-115');
t = setup({ liveCategory: '100', liveSource: 'tle_list' });
t.click('const_mode', 'live'); t.click('analysis_mode', 'footprint');
check('TLE-list source: the hidden category is ignored (server decides by altitude)', t.threshold.value, '-110');
check('...and the value is not sent as explicit', t.api.sentFlag(), '0');
t.sourceSelect.value = 'category'; t.sourceSelect.dispatchEvent(new Ev('change'));
check('switching the live source back to category re-applies the GEO default', t.threshold.value, '-115');

t = setup({ liveCategory: '100' });
t.click('const_mode', 'live'); t.click('analysis_mode', 'footprint');
t.select.value = '52'; t.select.dispatchEvent(new Ev('change'));
check('live category change 100 -> 52 reverts to -110', t.threshold.value, '-110');

console.log(`footprint threshold default: ${n} checks passed`);
