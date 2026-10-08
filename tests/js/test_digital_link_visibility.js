#!/usr/bin/env node

// Execute the production updateDigitalLinkVisibility function with a small DOM
// double. This checks behavior without depending on a browser or jsdom.
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const source = fs.readFileSync('static/js/form-manager.js', 'utf8');
const functionSource = source.split('function updateDigitalLinkVisibility', 2)[1]
    .split('\nconst PFD_LIMIT_PRESETS', 1)[0];

const inputs = {
    compute_mcs: { value: 'true' },
    data_rate_bps: { value: '5000000', disabled: false, setCustomValidity(value) { this.validity = value; } },
    modulation: { value: '8PSK', disabled: false },
    code_rate: { value: '0.75', disabled: false, setCustomValidity(value) { this.validity = value; } },
};
const dependentFields = [
    { style: { display: '' }, querySelectorAll: () => [inputs.data_rate_bps] },
    { style: { display: '' }, querySelectorAll: () => [inputs.modulation] },
    { style: { display: '' }, querySelectorAll: () => [inputs.code_rate] },
];

const document = {
    getElementById(id) { return id === 'compute_mcs' ? inputs.compute_mcs : null; },
    querySelector(selector) {
        if (selector === '.digital-link-dependent') return dependentFields[0];
        const match = selector.match(/^\[name="([^"]+)"\]$/);
        return match ? inputs[match[1]] : null;
    },
    querySelectorAll(selector) {
        return selector === '.digital-link-dependent' ? dependentFields : [];
    },
};

const context = { document };
vm.runInNewContext(`function updateDigitalLinkVisibility${functionSource}`, context);

context.updateDigitalLinkVisibility();
inputs.compute_mcs.value = 'false';
context.updateDigitalLinkVisibility();
assert.equal(inputs.data_rate_bps.value, '5000000');
assert.equal(inputs.modulation.value, '8PSK');
assert.equal(inputs.code_rate.value, '0.75');
assert.equal(inputs.data_rate_bps.disabled, true);
assert.equal(inputs.modulation.disabled, true);
assert.equal(inputs.code_rate.disabled, true);

inputs.compute_mcs.value = 'true';
context.updateDigitalLinkVisibility();
assert.equal(inputs.data_rate_bps.value, '5000000');
assert.equal(inputs.modulation.value, '8PSK');
assert.equal(inputs.code_rate.value, '0.75');
assert.equal(inputs.data_rate_bps.disabled, false);
assert.equal(inputs.modulation.disabled, false);
assert.equal(inputs.code_rate.disabled, false);

inputs.compute_mcs.value = 'false';
context.updateDigitalLinkVisibility({ resetValues: true });
assert.equal(inputs.data_rate_bps.value, '1000000');
assert.equal(inputs.modulation.value, 'QPSK');
assert.equal(inputs.code_rate.value, '1');

console.log('digital link visibility behavior passed');
