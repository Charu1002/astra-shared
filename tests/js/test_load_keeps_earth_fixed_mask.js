// R7-07: a loaded project keeps the Earth-fixed minimum elevation the run used.
//
// Runs the real populateForm() (project-manager.js) on the config a run-bound
// save writes, then the real control sync (form-manager.js's
// syncEarthFixedMinElevationDefault, which copies the Point/Coverage minimum
// elevation into the mask unless the user set it), and reads the value the run
// query sends: form-manager.js sets min_elevation_deg from this same input.
'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const jsDir = path.join(__dirname, '..', '..', 'static', 'js');
const projectManager = fs.readFileSync(path.join(jsDir, 'project-manager.js'), 'utf8');
const formManager = fs.readFileSync(path.join(jsDir, 'form-manager.js'), 'utf8');

// The sync function, taken verbatim from form-manager.js.
const syncMatch = formManager.match(/function syncEarthFixedMinElevationDefault\(\) \{[\s\S]*?\n\}/);
assert.ok(syncMatch, 'syncEarthFixedMinElevationDefault not found in form-manager.js');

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
    vm.runInContext(syncMatch[0], context);
    // The page's control sync, which populateForm() runs through
    // updateEarthFixedControls() and the analysis-mode controls run again later.
    vm.runInContext('window.updateEarthFixedControls = syncEarthFixedMinElevationDefault;', context);
    // A page helper from another script that only redraws the mode summary.
    vm.runInContext('updateModeSummary = () => {};', context);
    // The Point analysis radio is the checked one.
    element('input[name="analysis_mode"]:checked').value = 'point';
    return { context, element };
}

function loadAndRerun(rf) {
    const { context, element } = makeContext();
    context.__data = {
        // As every form-saved project carries it (collectFormData always saves
        // geo.multibeam_enabled).
        constellation: { mode: 'live', live: { source: 'category' }, geo: { multibeam_enabled: false } },
        analysis: { mode: 'point', point: { lat: 28.6, lon: 77.2, min_el: 10 } },
        rf: { pointing_mode: 'earth_fixed', ...rf },
    };
    vm.runInContext('populateForm(globalThis.__data); syncEarthFixedMinElevationDefault();', context);
    // form-manager.js: params.set('min_elevation_deg', document.querySelector('[name="min_elevation_deg"]')?.value || '')
    return String(element('[name="min_elevation_deg"]').value);
}

// 1. What a run-bound save now writes for a run with an explicit 25 against a
//    Point minimum of 10: the rerun sends 25, not the automatic 10.
assert.strictEqual(loadAndRerun({ min_elevation_deg: 25, min_elevation_user_set: true }), '25');

// 2. The config the old reconstruction wrote (25 with the flag false): control
//    sync replaced the mask with the automatic value -- the bug R7-07 fixes.
assert.strictEqual(loadAndRerun({ min_elevation_deg: 25, min_elevation_user_set: false }), '10');

// 3. A mask equal to the run's minimum elevation, saved as automatic, reruns
//    with the same value: the automatic copy reproduces it.
assert.strictEqual(loadAndRerun({ min_elevation_deg: 10, min_elevation_user_set: false }), '10');

console.log('test_load_keeps_earth_fixed_mask: ok');
