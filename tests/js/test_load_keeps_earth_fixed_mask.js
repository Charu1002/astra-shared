// Issue #131: Earth-fixed has one minimum elevation, the Analysis tab's
// "Min Elevation (deg)". The RF Parameters "Min elevation angle" field, its
// copy function and its save/load are gone.
//
// Runs the real populateForm() (project-manager.js) on an old Earth-fixed
// project that still holds rf.min_elevation_deg, and checks the form sources
// for the request the run sends (form-manager.js) and the fields the page
// shows (templates/form.html).
'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const root = path.join(__dirname, '..', '..');
const jsDir = path.join(root, 'static', 'js');
const projectManager = fs.readFileSync(path.join(jsDir, 'project-manager.js'), 'utf8');
const formManager = fs.readFileSync(path.join(jsDir, 'form-manager.js'), 'utf8');
const formHtml = fs.readFileSync(path.join(root, 'templates', 'form.html'), 'utf8');

function makeContext() {
    // Persistent elements: the same selector always returns the same element,
    // so values and dataset flags written by populateForm stay put.
    const elements = new Map();
    function element(key) {
        if (!elements.has(key)) {
            const target = {
                classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
                style: {}, value: '', checked: false, disabled: false, textContent: '', innerHTML: '', dataset: {},
                options: [], children: [],
                addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
                appendChild() {}, removeChild() {}, setAttribute() {}, removeAttribute() {}, getAttribute() { return null; },
                focus() {}, click() {}, closest() { return null; },
                querySelector(sel) { return element(`${key} ${sel}`); },
                querySelectorAll() { return []; },
            };
            elements.set(key, new Proxy(target, {
                get(t, prop) { return prop in t ? t[prop] : undefined; },
                set(t, prop, value) { t[prop] = value; return true; },
            }));
        }
        return elements.get(key);
    }
    const context = {
        console: { log() {}, warn() {}, error() {} },
        setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {},
        document: {
            // The form's inputs have id == name (templates/form.html), so an id and its
            // [name=...] selector are the one element, as on the page.
            getElementById: id => element(`[name="${id}"]`),
            querySelector: sel => element(sel),
            querySelectorAll: () => [],
            addEventListener() {},
            createElement: () => element(`new-${Math.random()}`),
            body: element('body'),
        },
        Event: class { constructor(type) { this.type = type; } },
        CustomEvent: class { constructor(type) { this.type = type; } },
        URLSearchParams, URL,
        location: { search: '', href: 'http://localhost/' },
        history: { replaceState() {} },
        localStorage: { getItem() { return null; }, setItem() {} },
        // No server: the page's own start-up requests (the project list) just wait.
        fetch: () => new Promise(() => {}),
    };
    context.window = context;
    context.addEventListener = () => {};
    context.removeEventListener = () => {};
    vm.createContext(context);
    vm.runInContext(projectManager, context);
    // form-manager.js's control sync only shows/hides the Earth-fixed fields;
    // it no longer touches any minimum elevation (issue #131).
    vm.runInContext('window.updateEarthFixedControls = () => {};', context);
    // A page helper from another script that only redraws the mode summary.
    vm.runInContext('updateModeSummary = () => {};', context);
    // The Point analysis radio is the checked one.
    element('input[name="analysis_mode"]:checked').value = 'point';
    return { context, element };
}

function loadProject(mode, minEl, rf) {
    const { context, element } = makeContext();
    element('input[name="analysis_mode"]:checked').value = mode;
    context.__data = {
        // As every form-saved project carries it (collectFormData always saves
        // geo.multibeam_enabled).
        constellation: { mode: 'live', live: { source: 'category' }, geo: { multibeam_enabled: false } },
        analysis: { mode, [mode]: { lat: 28.6, lon: 77.2, min_el: minEl } },
        rf: { pointing_mode: 'earth_fixed', ...rf },
    };
    vm.runInContext('populateForm(globalThis.__data);', context);
    return element;
}

// Load: an old project's rf.min_elevation_deg is ignored; the Analysis value loads.
for (const mode of ['point', 'coverage']) {
    const element = loadProject(mode, 10, { min_elevation_deg: 25, min_elevation_user_set: true });
    assert.strictEqual(String(element(`[name="${mode}_min_el"]`).value), '10');
    assert.strictEqual(element('[name="min_elevation_deg"]').value, '', 'populateForm wrote the removed RF field');
}

// Issue #142: a successful Project Load resets the prior project's target ID
// ledger before it replaces the target list. The window API must be exported.
{
    const { context } = makeContext();
    const calls = [];
    context.resetEarthFixedTargetIdLedger = () => calls.push('reset');
    context.setEarthFixedTargets = targets => calls.push(['set', targets]);
    context.__data = {
        constellation: { mode: 'live', live: { source: 'category' }, geo: { multibeam_enabled: false } },
        analysis: { mode: 'point', point: { lat: 28.6, lon: 77.2, min_el: 10 } },
        rf: {},
    };
    vm.runInContext('populateForm(globalThis.__data);', context);
    assert.strictEqual(JSON.stringify(calls), '["reset",["set",[]]]');
}
assert.ok(/window\.resetEarthFixedTargetIdLedger\s*=\s*resetEarthFixedTargetIdLedger/.test(formManager),
    'form-manager.js does not export resetEarthFixedTargetIdLedger');

// Source checks (secondary; the rendered form is tested in
// tests/test_earth_fixed_analysis_min_elevation.py).
// T4: RF Parameters shows no minimum elevation field, in any mode.
assert.ok(!/name="min_elevation_deg"/.test(formHtml), 'form.html still has the RF min_elevation_deg input');
assert.ok(!/id="min-elevation-field"/.test(formHtml), 'form.html still has min-elevation-field');
assert.ok(!/Min elevation angle/.test(formHtml), 'form.html still has the "Min elevation angle" label');
// The Analysis fields say they also limit Earth-fixed target assignment.
for (const name of ['point_min_el', 'coverage_min_el']) {
    const re = new RegExp(`name="${name}"[^>]*>\\s*<div class="field-hint">In Earth-fixed mode, this value also limits target assignment\\.</div>`);
    assert.ok(re.test(formHtml), `${name} has no Earth-fixed hint`);
}

// T1/T2: the run request carries no RF min_elevation_deg; the engine mask is
// min_el_deg, read from the Analysis input when the run starts, so a later
// edit of the Analysis value (after selecting Earth-fixed) is what is sent.
assert.ok(!/params\.(set|append)\(\s*['"`]min_elevation_deg['"`]/.test(formManager),
    'form-manager.js still sends min_elevation_deg');
assert.ok(!/syncEarthFixedMinElevationDefault/.test(formManager), 'the RF copy function is still in form-manager.js');
assert.ok(/params\.set\('min_el_deg', document\.querySelector\('\[name="point_min_el"\]'\)\.value\)/.test(formManager));
assert.ok(/params\.set\('min_el_deg', document\.querySelector\('\[name="coverage_min_el"\]'\)\.value\)/.test(formManager));

// Save: collectFormData no longer writes rf.min_elevation_deg / rf.min_elevation_user_set.
assert.ok(!/min_elevation_deg:/.test(projectManager), 'project-manager.js still saves rf.min_elevation_deg');
assert.ok(!/min_elevation_user_set:/.test(projectManager), 'project-manager.js still saves rf.min_elevation_user_set');

console.log('test_load_keeps_earth_fixed_mask: ok');
