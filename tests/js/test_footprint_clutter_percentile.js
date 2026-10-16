#!/usr/bin/env node

// Execute the production visibility function with a minimal DOM double. This
// protects the Footprint-only percentile behaviour retained from PR #86.
const fs = require('fs');
const assert = require('assert');

const source = fs.readFileSync('static/js/form-manager.js', 'utf8');

function extractFunction(src, name) {
    const start = src.indexOf(`function ${name}(`);
    assert(start >= 0, `missing ${name}`);
    const bodyStart = src.indexOf('{', start);
    let depth = 0;
    for (let i = bodyStart; i < src.length; i += 1) {
        if (src[i] === '{') depth += 1;
        if (src[i] === '}') depth -= 1;
        if (depth === 0) return src.slice(start, i + 1);
    }
    throw new Error(`unterminated ${name}`);
}

function runVisibility(analysisMode) {
    const percentile = { value: '80', disabled: false, style: {} };
    const clutter = { value: 'worldcover_p2108_p833', disabled: false, style: {} };
    const fields = {
        clutter_mode: clutter,
        clutter_percentile: percentile,
        atmospheric_mode: { value: 'enable', disabled: false, style: {} },
        'clutter-mode-field': { style: {} },
        'atmospheric-mode-field': { style: {} },
    };
    const document = {
        getElementById(id) { return fields[id] || null; },
        querySelector(selector) {
            if (selector === 'input[name="const_mode"]:checked') return { value: 'synthetic' };
            if (selector === 'input[name="analysis_mode"]:checked') return { value: analysisMode };
            return null;
        },
        querySelectorAll() { return []; },
    };
    const fn = extractFunction(source, 'updateSettingsVisibility');
    new Function('document', 'window', 'updateFootprintThresholdDefault', 'updateCnReceiverVisibility', `${fn}; updateSettingsVisibility();`)(
        document, {}, () => {}, () => {},
    );
    return { percentile, clutter };
}

let state = runVisibility('footprint');
assert.strictEqual(state.percentile.disabled, true);
assert.strictEqual(state.percentile.value, '80');
assert.strictEqual(state.clutter.value, 'disabled');

state = runVisibility('coverage');
assert.strictEqual(state.percentile.disabled, false);
assert.strictEqual(state.percentile.value, '80');

const expression = source.match(/params\.set\('clutter_percentile', (.*)\);/)[1];
const serialize = new Function('analysisMode', 'document', `return ${expression};`);
const input = { value: '80' };
const document = { querySelector: () => input };
assert.strictEqual(serialize('footprint', document), '');
assert.strictEqual(serialize('coverage', document), '80');

console.log('footprint clutter percentile behavior passed');
