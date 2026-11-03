#!/usr/bin/env node

const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const source = fs.readFileSync('static/js/project-manager.js', 'utf8');
const rfStart = source.indexOf('    // RF params');
const rfEnd = source.indexOf('    // Backward compatibility:', rfStart);
const rfBlock = source.slice(source.indexOf('\n', rfStart) + 1, rfEnd);

function element(value = '') {
    return {value, dataset: {}, options: []};
}
const controls = {
    compute_mcs: element('false'),
    mcs_selection: element('fixed'),
    modulation: element('QPSK'),
    code_rate: element('1'),
    shannon_attenuation_factor: element('0.6'),
    overhead_percent: element('0'),
    compute_pfd: element('false'),
    pfd_limit_band: element('auto'),
    pfd_ref_bw_hz: element('1'),
    pfd_l0_dbw_m2: element(''),
    pfd_l25_dbw_m2: element(''),
    tx_power_dbw: element(''),
    max_gain_dbi: element(''),
};
controls.code_rate.options = ['1', '0.5', '0.75'].map(value => ({value}));

const document = {
    querySelector(selector) {
        const match = selector.match(/^\[name="([^"]+)"\]$/);
        return match ? (controls[match[1]] || element()) : null;
    },
};
function extractTopLevel(name) {
    const start = source.indexOf(`function ${name}(`);
    assert.notEqual(start, -1, `${name} must exist`);
    let depth = 0;
    let opened = false;
    for (let index = source.indexOf('{', start); index < source.length; index += 1) {
        if (source[index] === '{') { depth += 1; opened = true; }
        if (source[index] === '}') depth -= 1;
        if (opened && depth === 0) return source.slice(start, index + 1);
    }
    throw new Error(`Could not extract ${name}`);
}
const validNumberLine = source.split(/\r?\n/).find(line => line.startsWith('const VALID_NUMBER_TEXT'));
const rawHelpers = [validNumberLine, ...['retainSavedRaw', 'clearSavedRaw', 'savedRawOriginal', 'savedNumberOrRaw']
    .map(extractTopLevel)].join('\n');
const context = {
    document,
    updateDigitalLinkVisibility() {},
    updatePfdVisibility() {},
};
vm.runInNewContext(`${rawHelpers}; this.savedNumberOrRaw = savedNumberOrRaw; this.retainSavedRaw = retainSavedRaw; this.clearSavedRaw = clearSavedRaw; this.savedRawOriginal = savedRawOriginal; this.VALID_NUMBER_TEXT = VALID_NUMBER_TEXT;`, context);

function load(rf) {
    context.data = {rf};
    vm.runInNewContext(`(() => { ${rfBlock} })()`, context);
}

load({
    digital_link: true,
    mcs_selection: 'auto',
    modulation: '16QAM',
    code_rate: 0.75,
    shannon_attenuation_factor: 0.73,
    overhead_percent: 14,
});
assert.equal(controls.compute_mcs.value, 'true');
assert.equal(controls.mcs_selection.value, 'auto');
assert.equal(controls.shannon_attenuation_factor.value, '0.73');
assert.equal(controls.overhead_percent.value, '14');

// A following converted Version 1 project omits alpha and overhead. Every
// control must reset instead of inheriting the previous project's values.
load({digital_link: true, mcs_selection: 'fixed', modulation: 'QPSK', code_rate: 0.5});
assert.equal(controls.mcs_selection.value, 'fixed');
assert.equal(controls.shannon_attenuation_factor.value, '0.6');
assert.equal(controls.overhead_percent.value, '0');

load({digital_link: false, mcs_selection: 'adaptive'});
assert.equal(controls.mcs_selection.value, '');
assert.equal(controls.mcs_selection.dataset.savedRawValue, 'adaptive');

function extractFunction(name) {
    const start = source.indexOf(`function ${name}(`);
    assert.notEqual(start, -1, `${name} must exist`);
    let depth = 0;
    let opened = false;
    for (let index = source.indexOf('{', start); index < source.length; index += 1) {
        if (source[index] === '{') { depth += 1; opened = true; }
        if (source[index] === '}') depth -= 1;
        if (opened && depth === 0) return source.slice(start, index + 1);
    }
    throw new Error(`Could not extract ${name}`);
}

const savedNumberOrRaw = context.savedNumberOrRaw;
assert.strictEqual(savedNumberOrRaw(element('0.73'), 0.6), 0.73);
assert.strictEqual(savedNumberOrRaw(element('14'), 0), 14);
const invalidAlpha = element('0.6');
invalidAlpha.dataset.savedRawValue = 'abc';
assert.strictEqual(savedNumberOrRaw(invalidAlpha, 0.6), 'abc');

// Review R11-U1: invalid imported values survive load and Save unchanged, with
// their JSON type, instead of being converted into valid settings.
for (const [saved, expected] of [['0x1', '0x1'], ['0x10', '0x10'], ['0b1', '0b1'], [' 0.6', ' 0.6'],
                                  ['Infinity', 'Infinity'], [[0.6], [0.6]], [{a: 1}, {a: 1}], [true, true]]) {
    load({digital_link: true, mcs_selection: 'auto', shannon_attenuation_factor: saved, overhead_percent: saved});
    assert.equal(controls.shannon_attenuation_factor.value, '', `alpha ${JSON.stringify(saved)} must not be shown as valid`);
    // JSON comparison: values built inside the vm context have their own prototypes.
    assert.equal(JSON.stringify(savedNumberOrRaw(controls.shannon_attenuation_factor, 0.6)), JSON.stringify(expected));
    assert.equal(JSON.stringify(savedNumberOrRaw(controls.overhead_percent, 0)), JSON.stringify(expected));
}
for (const saved of [['auto'], ['fixed'], 'Auto', ' auto', 1, {}]) {
    load({digital_link: false, mcs_selection: saved});
    assert.equal(controls.mcs_selection.value, '', `mode ${JSON.stringify(saved)} must not select a valid option`);
    assert.equal(JSON.stringify(context.savedRawOriginal(controls.mcs_selection)), JSON.stringify(saved));
}
// Valid values still load into the controls and clear any retained raw value.
load({digital_link: true, mcs_selection: 'auto', shannon_attenuation_factor: 1e-3, overhead_percent: '14'});
assert.equal(controls.shannon_attenuation_factor.value, '0.001');
assert.equal(controls.overhead_percent.value, '14');
assert.equal(controls.mcs_selection.value, 'auto');
assert.equal(controls.shannon_attenuation_factor.dataset.savedRawJson, undefined);
assert.strictEqual(savedNumberOrRaw(controls.overhead_percent, 0), 14);

async function loadedMessage(data) {
    const messages = [];
    const projectNameInput = element('');
    const loadProject = new Function(
        'fetch', 'document', 'showProjectMessage', 'populateForm', 'collectFormData',
        'updateProjectDisplay', 'showSaveOverlay', 'hideSaveOverlay', 'console',
        `let currentProjectName = ''; let savedFormState = ''; ${extractFunction('loadProject')}; return loadProject;`,
    )(
        async () => ({ok: true, json: async () => data}),
        {getElementById: () => projectNameInput},
        (...args) => messages.push(args),
        () => {}, () => ({}), () => {}, () => {}, () => {},
        {log() {}, error() {}},
    );
    await loadProject('fixture.json');
    return messages.at(-1);
}

(async () => {
    const converted = await loadedMessage({
        name: 'Converted',
        rf_conversion_notice: 'RF configuration converted to Version 2.',
        polygon_restore_warning: 'One polygon could not be restored.',
    });
    assert.match(converted[0], /RF configuration converted to Version 2/);
    assert.match(converted[0], /One polygon could not be restored/);

    const current = await loadedMessage({name: 'Current'});
    assert.equal(current[0], 'Loaded: Current');

    console.log('digital link load notices passed');
})();

console.log('digital link project load behavior passed');
