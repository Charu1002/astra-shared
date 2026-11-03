#!/usr/bin/env node

// Execute the production updateDigitalLinkVisibility function with a small DOM
// double. This checks behavior without depending on a browser or jsdom.
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const source = fs.readFileSync('static/js/form-manager.js', 'utf8');
const parseSource = source.split('function parseDigitalLinkParams', 2)[1]
    .split('\nfunction updateDigitalLinkVisibility', 1)[0];
const functionSource = source.split('function updateDigitalLinkVisibility', 2)[1]
    .split('\nconst PFD_LIMIT_PRESETS', 1)[0];

function makeInput(value, mode = null) {
    return {
        value, disabled: false, dataset: {},
        setCustomValidity(message) { this.validity = message; },
        reportValidity() { return false; },
        focus() {},
        closest(selector) {
            if (selector === '.digital-link-fixed') return mode === 'fixed' ? {} : null;
            if (selector === '.digital-link-auto') return mode === 'auto' ? {} : null;
            return null;
        },
    };
}
const inputs = {
    compute_mcs: makeInput('true'),
    mcs_selection: makeInput('fixed'),
    modulation: makeInput('8PSK', 'fixed'),
    code_rate: makeInput('0.75', 'fixed'),
    shannon_attenuation_factor: makeInput('0.73', 'auto'),
    overhead_percent: makeInput('17'),
};
const dependentFields = [{style: {}}, {style: {}}, {style: {}}, {style: {}}];
const fixedFields = [{style: {}}, {style: {}}];
const autoFields = [{style: {}}, {style: {}}];
const currentAlpha = {textContent: ''};
const thresholdCells = [{textContent: ''}, {textContent: ''}];
const tableRows = [
    {dataset: {qm: '2', r: '120'}, querySelector: () => thresholdCells[0]},
    {dataset: {qm: '8', r: '948'}, querySelector: () => thresholdCells[1]},
];

const document = {
    getElementById(id) { return id === 'mcs-current-alpha' ? currentAlpha : (inputs[id] || null); },
    querySelector(selector) {
        const match = selector.match(/^\[name="([^"]+)"\]$/);
        return match ? inputs[match[1]] : null;
    },
    querySelectorAll(selector) {
        if (selector === '.digital-link-dependent') return dependentFields;
        if (selector === '.digital-link-fixed') return fixedFields;
        if (selector === '.digital-link-auto') return autoFields;
        if (selector === '.digital-link-dependent input, .digital-link-dependent select') return Object.values(inputs).slice(1);
        if (selector === '#mcs-selection-table tbody tr') return tableRows;
        return [];
    },
};

const context = { document, Math };
vm.runInNewContext(`function updateDigitalLinkVisibility${functionSource}`, context);

context.updateDigitalLinkVisibility();
assert.equal(inputs.modulation.disabled, false);
assert.equal(inputs.shannon_attenuation_factor.disabled, true);
inputs.mcs_selection.value = 'auto';
context.updateDigitalLinkVisibility();
assert.equal(inputs.modulation.disabled, true);
assert.equal(inputs.shannon_attenuation_factor.disabled, false);

inputs.compute_mcs.value = 'false';
context.updateDigitalLinkVisibility();
assert.equal(inputs.modulation.value, '8PSK');
assert.equal(inputs.code_rate.value, '0.75');
assert.equal(inputs.shannon_attenuation_factor.value, '0.73');
assert.equal(inputs.overhead_percent.value, '17');
context.updateDigitalLinkVisibility({resetValues: true});
assert.equal(inputs.modulation.value, 'QPSK');
assert.equal(inputs.code_rate.value, '1');
assert.equal(inputs.shannon_attenuation_factor.value, '0.6');
assert.equal(inputs.overhead_percent.value, '0');

inputs.shannon_attenuation_factor.value = '0.001';
context.updateMcsThresholds();
assert.ok(thresholdCells.every(cell => Number.isFinite(Number(cell.textContent))));
assert.ok(thresholdCells.every(cell => /^-?\d+\.\d{2}$/.test(cell.textContent)));
inputs.shannon_attenuation_factor.value = 'invalid';
context.updateMcsThresholds();
assert.ok(thresholdCells.every(cell => cell.textContent === ''));
assert.equal(inputs.shannon_attenuation_factor.validity, 'shannon_attenuation_factor must be in (0, 1]');

console.log('digital link visibility behavior passed');

const parseInputs = {
    compute_mcs: makeInput('true'),
    mcs_selection: makeInput('fixed'),
    modulation: makeInput('QPSK'),
    code_rate: makeInput('1'),
    shannon_attenuation_factor: makeInput(''),
    overhead_percent: makeInput('0'),
};
parseInputs.shannon_attenuation_factor.dataset.savedRawValue = 'abc';
const parseDocument = {
    getElementById(id) { return parseInputs[id] || null; },
    querySelector(selector) {
        const match = selector.match(/^\[name="([^"]+)"\]$/);
        return match ? parseInputs[match[1]] : null;
    },
};
const parseContext = {document: parseDocument, Number, String, alert() {}};
vm.runInNewContext(`function parseDigitalLinkParams${parseSource}`, parseContext);
parseInputs.mcs_selection.value = 'auto';
assert.equal(parseContext.parseDigitalLinkParams(), null);
assert.equal(parseInputs.shannon_attenuation_factor.validity, 'shannon_attenuation_factor must be in (0, 1]');

// Review R11-U1: a retained raw value blocks the run when its field is used,
// even if JavaScript's wider numeric grammar would accept it ("0x1" -> 1).
parseInputs.shannon_attenuation_factor.dataset.savedRawValue = '0x1';
parseInputs.shannon_attenuation_factor.validity = '';
assert.equal(parseContext.parseDigitalLinkParams(), null);
assert.equal(parseInputs.shannon_attenuation_factor.validity, 'shannon_attenuation_factor must be in (0, 1]');
// Unused (Fixed mode) it is kept and does not block the run.
parseInputs.mcs_selection.value = 'fixed';
const fixedParams = parseContext.parseDigitalLinkParams();
assert.notEqual(fixedParams, null);
assert.equal(fixedParams.shannon_attenuation_factor, '0x1');
// A retained overhead blocks a link-on run.
parseInputs.overhead_percent.dataset.savedRawValue = '0x10';
assert.equal(parseContext.parseDigitalLinkParams(), null);
assert.equal(parseInputs.overhead_percent.validity, 'overhead_percent must be in [0, 50)');
// A retained array-valued mode blocks the run with the link on or off.
delete parseInputs.overhead_percent.dataset.savedRawValue;
parseInputs.mcs_selection.dataset.savedRawValue = '["auto"]';
assert.equal(parseContext.parseDigitalLinkParams(), null);
console.log('digital link retained raw values block the run');
