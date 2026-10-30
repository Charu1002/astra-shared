// populateForm() loads a project imported from a CLI config.
//
// CLI configs (tests/configs/cli/*.json, accepted by Import Project) carry no
// constellation.geo.multibeam_enabled, so populateForm() falls back to the
// saved Coverage settings for the multibeam fields. It read those settings
// before their declaration and threw "Cannot access 'cov' before
// initialization", so every imported CLI project failed to open.
'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const root = path.join(__dirname, '..', '..');
const source = fs.readFileSync(path.join(root, 'static', 'js', 'project-manager.js'), 'utf8');

function makeContext() {
    const elements = new Map();
    function element(key) {
        if (!elements.has(key)) {
            const target = {
                classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
                style: {}, value: '', checked: false, dataset: {}, options: [],
                addEventListener() {}, dispatchEvent() { return true; }, appendChild() {},
                setAttribute() {}, removeAttribute() {}, closest() { return null; },
                querySelector(sel) { return element(`${key} ${sel}`); }, querySelectorAll() { return []; },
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
            // The form's inputs have id == name (templates/form.html).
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
        // No server: the page's own start-up requests just wait.
        fetch: () => new Promise(() => {}),
    };
    context.window = context;
    context.addEventListener = () => {};
    context.removeEventListener = () => {};
    vm.createContext(context);
    vm.runInContext(source, context);
    // A page helper from another script that only redraws the mode summary.
    vm.runInContext('updateModeSummary = () => {};', context);
    return { context, element };
}

const configDir = path.join(root, 'tests', 'configs', 'cli');
const configs = fs.readdirSync(configDir).filter(name => name.endsWith('.json')).sort();
assert.ok(configs.length > 0, 'no CLI configs found');

for (const name of configs) {
    const data = JSON.parse(fs.readFileSync(path.join(configDir, name), 'utf8'));
    assert.strictEqual(data.constellation?.geo?.multibeam_enabled, undefined, `${name} now sets the field`);
    const { context } = makeContext();
    context.__data = data;
    assert.doesNotThrow(() => vm.runInContext('populateForm(globalThis.__data)', context), name);
}

// The multibeam fallback still reads a CLI config's Coverage settings.
const { context, element } = makeContext();
context.__data = {
    constellation: { mode: 'geo', geo: { source: 'manual' } },
    analysis: { mode: 'coverage', coverage: { multibeam_enabled: true } },
    rf: {},
};
vm.runInContext('populateForm(globalThis.__data)', context);
assert.strictEqual(element('[name="multibeam_enabled"]').checked, true);

console.log(`test_load_imported_cli_project: ok (${configs.length} CLI configs)`);
