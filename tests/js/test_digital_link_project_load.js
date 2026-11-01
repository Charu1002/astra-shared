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
const context = {
    document,
    updateDigitalLinkVisibility() {},
    updatePfdVisibility() {},
};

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

console.log('digital link project load behavior passed');
