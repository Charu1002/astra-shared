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
const savedNumberLine = source.split(/\r?\n/).find(line => line.startsWith('const SAVED_NUMBER_TEXT'));
const rawHelpers = [savedNumberLine, ...['retainSavedRaw', 'clearSavedRaw', 'savedRawNumber', 'savedRawOriginal', 'savedNumberOrRaw']
    .map(extractTopLevel)].join('\n');
const context = {
    document,
    updateDigitalLinkVisibility() {},
    updatePfdVisibility() {},
};
vm.runInNewContext(`${rawHelpers}; this.savedNumberOrRaw = savedNumberOrRaw; this.retainSavedRaw = retainSavedRaw; this.clearSavedRaw = clearSavedRaw; this.savedRawOriginal = savedRawOriginal; this.savedRawNumber = savedRawNumber;`, context);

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
for (const [saved, expected] of [['0x1', '0x1'], ['0x10', '0x10'], ['0b1', '0b1'], ['٠.٦', '٠.٦'],
                                  ['Infinity', 'Infinity'], [[0.6], [0.6]], [{a: 1}, {a: 1}], [true, true],
                                  // Review R12: an integer lexeme beyond the float range decodes to
                                  // Infinity; it must not be saved as null (the server default).
                                  [Infinity, 'Infinity'], [-Infinity, '-Infinity']]) {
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
// Review R12: a string the parser accepts is shown as its number but saved back
// verbatim, as a string; the same string is what the run sends.
for (const [saved, shown] of [[' 0.6', '0.6'], ['+0.5', '0.5'], ['1.', '1'], ['1_0', '10'], ['null', '0.6'], ['14', '14']]) {
    load({digital_link: true, mcs_selection: 'auto', shannon_attenuation_factor: saved});
    assert.equal(controls.shannon_attenuation_factor.value, shown, `alpha ${JSON.stringify(saved)}`);
    assert.strictEqual(savedNumberOrRaw(controls.shannon_attenuation_factor, 0.6), saved);
}
// Valid JSON numbers still load into the controls and clear any retained raw value.
load({digital_link: true, mcs_selection: 'auto', shannon_attenuation_factor: 1e-3, overhead_percent: 14});
assert.equal(controls.shannon_attenuation_factor.value, '0.001');
assert.equal(controls.overhead_percent.value, '14');
assert.equal(controls.mcs_selection.value, 'auto');
assert.equal(controls.shannon_attenuation_factor.dataset.savedRawJson, undefined);
assert.strictEqual(savedNumberOrRaw(controls.overhead_percent, 0), 14);
// Editing the field clears the retained value (the form-manager.js listener
// deletes both markers); the edited number is then saved as a number.
load({digital_link: true, mcs_selection: 'auto', shannon_attenuation_factor: '0x1'});
delete controls.shannon_attenuation_factor.dataset.savedRawValue;
delete controls.shannon_attenuation_factor.dataset.savedRawJson;
controls.shannon_attenuation_factor.value = '0.7';
assert.strictEqual(savedNumberOrRaw(controls.shannon_attenuation_factor, 0.6), 0.7);

const importMessageContext = {};
vm.runInNewContext(
    `${extractTopLevel('importResultMessageArgs')}; this.importResultMessageArgs = importResultMessageArgs;`,
    importMessageContext,
);
assert.deepEqual(
    importMessageContext.importResultMessageArgs({
        custom_antenna_message: 'Custom Antenna pattern missing.',
        rf_conversion_notice: 'RF configuration converted.',
    }),
    ['Custom Antenna pattern missing. RF configuration converted.', true, true, false],
);
assert.deepEqual(
    importMessageContext.importResultMessageArgs({rf_conversion_notice: 'RF configuration converted.'}),
    ['Project imported. Run simulation to generate results. RF configuration converted.', false, true, true],
);
assert.deepEqual(
    importMessageContext.importResultMessageArgs({}),
    ['Project imported. Run simulation to generate results.', false, false, false],
);

async function loadedMessage(data) {
    const messages = [];
    const projectNameInput = element('');
    const loadProject = new Function(
        'fetch', 'document', 'showProjectMessage', 'populateForm', 'collectFormData',
        'updateProjectDisplay', 'showSaveOverlay', 'hideSaveOverlay', 'console',
        `let currentProjectName = ''; let savedFormState = ''; function forgetCurrentRun() {} ${extractFunction('loadProject')}; return loadProject;`,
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
    // D-1: the restore warning comes first and the conversion notice after it.
    assert.equal(
        converted[0],
        'Loaded: Converted — One polygon could not be restored. — RF configuration converted to Version 2.',
    );
    assert.deepEqual(converted.slice(1), [true, true, false]);

    // A Custom Antenna restore warning also keeps the message red.
    const antennaConverted = await loadedMessage({
        name: 'Converted',
        rf_conversion_notice: 'RF configuration converted to Version 2.',
        custom_antenna_restore_warning: 'The Custom Antenna pattern could not be loaded.',
    });
    assert.equal(
        antennaConverted[0],
        'Loaded: Converted — The Custom Antenna pattern could not be loaded. — RF configuration converted to Version 2.',
    );
    assert.deepEqual(antennaConverted.slice(1), [true, true, false]);

    const conversionOnly = await loadedMessage({
        name: 'Converted',
        rf_conversion_notice: 'RF configuration converted to Version 2.',
    });
    assert.deepEqual(conversionOnly.slice(1), [false, true, true]);

    const current = await loadedMessage({name: 'Current'});
    assert.equal(current[0], 'Loaded: Current');

    console.log('digital link load notices passed');
})();

const messageClasses = new Set();
const messageElement = {
    textContent: '', className: '', children: [], _hideTimer: null,
    classList: {
        add(name) { messageClasses.add(name); },
        remove(name) { messageClasses.delete(name); },
        contains(name) { return messageClasses.has(name); },
    },
    appendChild(child) { this.children.push(child); return child; },
};
const messageDocument = {
    getElementById(id) { return id === 'projectMessage' ? messageElement : null; },
    createElement() {
        return {
            className: '', type: '', textContent: '', attributes: {}, listeners: {},
            setAttribute(name, value) { this.attributes[name] = value; },
            addEventListener(name, listener) { this.listeners[name] = listener; },
        };
    },
};
const messageContext = {document: messageDocument, clearTimeout() {}, setTimeout() { return 1; }};
vm.runInNewContext(
    `${extractFunction('dismissProjectMessage')}\n${extractFunction('showProjectMessage')}; this.showProjectMessage = showProjectMessage;`,
    messageContext,
);
messageContext.showProjectMessage('Converted project', false, true, true);
assert.equal(messageElement.className, 'project-message show info');
assert.equal(messageElement.classList.contains('persistent'), true);
assert.equal(messageElement.children.length, 1);
assert.equal(messageElement.children[0].attributes['aria-label'], 'Close message');
messageElement.children[0].listeners.click();
assert.equal(messageElement.className, 'project-message');
assert.equal(messageElement.textContent, '');
messageContext.showProjectMessage('Restore warning', true, true, false);
assert.equal(messageElement.className, 'project-message show error');
assert.equal(messageElement.classList.contains('persistent'), true);
assert.equal(messageElement.children.length, 2);
messageElement.children[1].listeners.click();
assert.equal(messageElement.className, 'project-message');
assert.equal(messageElement.textContent, '');
const dismissContext = {clearTimeout() {}};
vm.runInNewContext(`${extractFunction('dismissProjectMessage')}; this.dismissProjectMessage = dismissProjectMessage;`, dismissContext);
const persistentMessage = {
    className: 'project-message show info', textContent: 'Converted project', _hideTimer: null,
    classList: {contains(name) { return name === 'persistent'; }},
};
dismissContext.dismissProjectMessage(persistentMessage);
assert.equal(persistentMessage.textContent, 'Converted project');
dismissContext.dismissProjectMessage(persistentMessage, true);
assert.equal(persistentMessage.className, 'project-message');
assert.equal(persistentMessage.textContent, '');
console.log('persistent information notice can be dismissed');

console.log('digital link project load behavior passed');
