#!/usr/bin/env node

// astra-shared#82: run the production TX antenna gain validation, EIRP and
// ITU-R S.672 sidelobe note functions with a small DOM double. The input's
// min and max come from form.html, so the double checks the shipped range.
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const source = fs.readFileSync('static/js/form-manager.js', 'utf8');
const template = fs.readFileSync('templates/form.html', 'utf8');

function extract(start, end) {
    const from = source.indexOf(start);
    assert.ok(from >= 0, `missing ${start}`);
    const to = source.indexOf(end, from);
    assert.ok(to > from, `missing ${end} after ${start}`);
    return source.slice(from, to);
}

const validationSource = extract('const S672_MAX_GAIN_DBI_MIN', 'function validateNativeInputs(');
const eirpSource = extract('function updateEirp()', '\n// Attach EIRP update listeners');
const hintSource = extract('function updateS672SidelobeHint()', '\n// Antenna model toggle');

const gainTag = template.match(/<input[^>]*name="max_gain_dbi"[^>]*>/)[0];
const attr = name => gainTag.match(new RegExp(`\\s${name}="([^"]*)"`))[1];

function makeNumberInput(name, value, attrs) {
    return {
        name,
        value,
        customMessage: '',
        reported: false,
        focused: false,
        getAttribute(key) { return key in attrs ? attrs[key] : null; },
        get validity() {
            const number = parseFloat(this.value);
            return {
                rangeUnderflow: attrs.min !== undefined && number < parseFloat(attrs.min),
                rangeOverflow: attrs.max !== undefined && number > parseFloat(attrs.max),
                stepMismatch: false,
            };
        },
        get validationMessage() {
            if (this.customMessage) return this.customMessage;
            const v = this.validity;
            return v.rangeUnderflow || v.rangeOverflow ? 'native range message' : '';
        },
        setCustomValidity(message) { this.customMessage = message; },
        checkValidity() { return this.validationMessage === ''; },
        reportValidity() { this.reported = true; },
        focus() { this.focused = true; },
    };
}

const elements = {
    antenna_model: { value: 'gaussian' },
    max_gain_dbi: makeNumberInput('max_gain_dbi', '30', { min: attr('min'), max: attr('max'), step: attr('step') }),
    tx_power_dbw: { value: '40' },
    eirp_dbw: { value: '' },
    ln_db: { value: '-20' },
    s672_sidelobe_hint: { hidden: true, textContent: '' },
};
const document = {
    getElementById(id) { return elements[id] || null; },
    querySelector(selector) {
        const match = selector.match(/^\[name="([^"]+)"\]$/);
        return match ? elements[match[1]] || null : null;
    },
};

const context = { document };
vm.runInNewContext(`${validationSource}\n${eirpSource}\n${hintSource}\n` +
    'this.validateNativeInput = validateNativeInput; this.updateEirp = updateEirp; ' +
    'this.updateS672SidelobeHint = updateS672SidelobeHint;', context);

const gain = elements.max_gain_dbi;
const RANGE_MESSAGE = 'TX Antenna Gain must be between −10 and 60 dBi.';
const S672_MESSAGE = 'TX Antenna Gain must be between 10 and 60 dBi for the ITU-R S.672 model.';

function validate(model, value) {
    elements.antenna_model.value = model;
    gain.value = value;
    gain.reported = false;
    const ok = context.validateNativeInput(gain);
    return { ok, message: gain.customMessage, reported: gain.reported };
}

// Issue test 1: the form accepts -10 dBi and rejects -10.1 dBi with the new message.
assert.deepStrictEqual(validate('gaussian', '-10'), { ok: true, message: '', reported: false });
assert.deepStrictEqual(validate('gaussian', '-10.1'), { ok: false, message: RANGE_MESSAGE, reported: true });
assert.deepStrictEqual(validate('gaussian', '60'), { ok: true, message: '', reported: false });
assert.deepStrictEqual(validate('gaussian', '60.1'), { ok: false, message: RANGE_MESSAGE, reported: true });
for (const model of ['bessel', 'phased_array', 'custom']) {
    assert.strictEqual(validate(model, '-10').ok, true, model);
    assert.strictEqual(validate(model, '6.6').ok, true, model);
}

// ITU-R S.672 keeps the 10 dBi minimum. Outside the native -10 to 60 dBi range
// (both bounds) the message still names the S.672 range, not -10 to 60.
assert.deepStrictEqual(validate('itu_s672', '9.9'), { ok: false, message: S672_MESSAGE, reported: true });
assert.deepStrictEqual(validate('itu_s672', '-10'), { ok: false, message: S672_MESSAGE, reported: true });
assert.deepStrictEqual(validate('itu_s672', '-10.1'), { ok: false, message: S672_MESSAGE, reported: true });
assert.deepStrictEqual(validate('itu_s672', '60.1'), { ok: false, message: S672_MESSAGE, reported: true });
assert.deepStrictEqual(validate('itu_s672', '10'), { ok: true, message: '', reported: false });
assert.deepStrictEqual(validate('itu_s672', '60'), { ok: true, message: '', reported: false });
// The other models keep the general message at both bounds.
for (const model of ['bessel', 'phased_array', 'custom']) {
    assert.strictEqual(validate(model, '-10.1').message, RANGE_MESSAGE, model);
    assert.strictEqual(validate(model, '60.1').message, RANGE_MESSAGE, model);
}
// After an S.672 out-of-range message, a model change brings back the general one.
assert.deepStrictEqual(validate('gaussian', '60.1'), { ok: false, message: RANGE_MESSAGE, reported: true });
// The S.672 message clears once the model changes.
assert.deepStrictEqual(validate('gaussian', '6.6'), { ok: true, message: '', reported: false });

// Issue test 5: EIRP = TX power + TX antenna gain, 14.5 dBW + 6.6 dBi = 21.1 dBW.
elements.tx_power_dbw.value = '14.5';
gain.value = '6.6';
context.updateEirp();
assert.strictEqual(elements.eirp_dbw.value, '21.1');
gain.value = '-10';
context.updateEirp();
assert.strictEqual(elements.eirp_dbw.value, '4.5');

// Non-blocking S.672 note when Gm + LN < 0 dBi.
const hint = elements.s672_sidelobe_hint;
elements.antenna_model.value = 'itu_s672';
gain.value = '10';
elements.ln_db.value = '-20';
context.updateS672SidelobeHint();
assert.strictEqual(hint.hidden, false);
assert.strictEqual(hint.textContent,
    'Near sidelobes (Gm + LN = -10.0 dBi) are below the 0 dBi far sidelobes.');
gain.value = '20';
context.updateS672SidelobeHint();
assert.strictEqual(hint.hidden, true);
assert.strictEqual(hint.textContent, '');
elements.ln_db.value = '-25';
context.updateS672SidelobeHint();
assert.strictEqual(hint.hidden, false);
elements.antenna_model.value = 'gaussian';
gain.value = '-10';
context.updateS672SidelobeHint();
assert.strictEqual(hint.hidden, true);

console.log('test_tx_antenna_gain_validation.js: ok');
