#!/usr/bin/env node

// Issue #142: New Project and Load Project reset the target ID ledger before
// replacing the list; a replacement within a project keeps that ledger.
'use strict';

const assert = require('assert');
const fs = require('fs');

const source = fs.readFileSync('static/js/form-manager.js', 'utf8').replace(/\r\n/g, '\n');
const start = source.indexOf('let earthFixedTargets = [];');
const end = source.indexOf('function updateEarthFixedControls()', start);
assert(start >= 0 && end >= 0, 'could not find Earth-fixed target implementation');
const implementation = source.slice(start, end);

class Element {
    constructor() {
        this.innerHTML = '';
        this.value = '';
        this.style = {};
        this.listeners = {};
    }
    addEventListener(type, listener) {
        (this.listeners[type] ||= []).push(listener);
    }
}

function createTargetsApi() {
    const elements = {
        'earth-fixed-targets-body': new Element(),
        'earth-fixed-targets-empty': new Element(),
        targets_json: new Element(),
        'add-earth-fixed-target': new Element(),
    };
    const document = { getElementById: id => elements[id] || null };
    // clearImportBoxes() is defined further down form-manager.js, outside this slice.
    const api = new Function('document', 'createBulkSelection', 'setEarthFixedStatus', 'window', 'clearImportBoxes',
        `${implementation}\nreturn { resetEarthFixedTargetIdLedger, setEarthFixedTargets, addEarthFixedTarget, readEarthFixedTargets };`,
    )(document, () => ({ isSelected: () => false, update() {}, reset() {} }), () => {}, {}, () => {});
    return { ...api, elements };
}

function ids(api) {
    return api.readEarthFixedTargets().map(target => target.target_id);
}

// New Project resets the ledger before replacing the list. Its first fresh
// target must be target-1, not an ID inherited from the previous project.
{
    const api = createTargetsApi();
    api.setEarthFixedTargets([1, 2, 3, 4].map(number => ({ target_id: `target-${number}` })));
    api.resetEarthFixedTargetIdLedger();
    api.setEarthFixedTargets([]);
    api.addEarthFixedTarget();
    assert.deepStrictEqual(ids(api), ['target-1']);
}

// Loading a project must discard the previous project's ledger before
// reserving the IDs in the project being loaded.
{
    const api = createTargetsApi();
    api.setEarthFixedTargets([{ target_id: 'target-8' }]);
    api.resetEarthFixedTargetIdLedger();
    api.setEarthFixedTargets([{ target_id: 'target-1' }]);
    api.addEarthFixedTarget();
    assert.deepStrictEqual(ids(api), ['target-1', 'target-2']);
}

// A deletion in one project must still retire that ID for the remainder of
// that project, because CSV records identify targets by their target_id.
{
    const api = createTargetsApi();
    api.setEarthFixedTargets([]);
    api.addEarthFixedTarget();
    api.addEarthFixedTarget();
    const row = { dataset: { targetId: 'target-2' } };
    const button = { closest: selector => selector === 'tr[data-target-id]' ? row : null };
    const target = { closest: selector => selector === '[data-remove-target]' ? button : null };
    api.elements['earth-fixed-targets-body'].listeners.click[0]({ target });
    api.addEarthFixedTarget();
    assert.deepStrictEqual(ids(api), ['target-1', 'target-3']);
}

// CSV import's in-project Replace may update the list, but it must not forget
// IDs retired earlier in that same project.
{
    const api = createTargetsApi();
    api.addEarthFixedTarget();
    api.addEarthFixedTarget();
    api.addEarthFixedTarget();
    const row = { dataset: { targetId: 'target-3' } };
    const button = { closest: selector => selector === 'tr[data-target-id]' ? row : null };
    const target = { closest: selector => selector === '[data-remove-target]' ? button : null };
    api.elements['earth-fixed-targets-body'].listeners.click[0]({ target });
    api.setEarthFixedTargets([{ target_id: 'target-1' }, { target_id: 'target-2' }]);
    api.addEarthFixedTarget();
    assert.deepStrictEqual(ids(api), ['target-1', 'target-2', 'target-4']);
}

console.log('test_earth_fixed_target_project_reset: ok');
