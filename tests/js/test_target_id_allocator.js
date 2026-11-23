#!/usr/bin/env node

// Earth-Fixed target ids must always allocate, whatever ids a project or CSV
// brings in (review round 2, R2-2). Above 2^53, n + 1 === n, so a counter
// without a safe-integer check stops moving and the allocation loop never ends.
// setEarthFixedTargets() had its own loop that retried target-<i+1> forever when
// that id was taken. Each case runs the production code under a vm timeout, so a
// freeze fails the test instead of hanging CI.
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const source = fs.readFileSync('static/js/form-manager.js', 'utf8').replace(/\r\n/g, '\n');
const allocatorSource = 'let earthFixedTargets = [];' + source
    .split('\nlet earthFixedTargets = [];', 2)[1]
    .split('\nfunction escapeEarthFixedTargetHtml', 1)[0];
const setTargetsSource = 'function setEarthFixedTargets' + source
    .split('\nfunction setEarthFixedTargets', 2)[1]
    .split('\nfunction addEarthFixedTarget', 1)[0];

const TIMEOUT_MS = 2000;

function load() {
    const context = { calls: [] };
    vm.runInNewContext(
        `${allocatorSource}
        ${setTargetsSource}
        let targetSelection = { reset() {} };
        function clearImportBoxes() {}
        function renderEarthFixedTargets() {}
        globalThis.getTargets = () => earthFixedTargets;
        globalThis.allocate = allocateEarthFixedTargetId;
        globalThis.remember = rememberEarthFixedTargetId;
        globalThis.setTargets = setEarthFixedTargets;`,
        context,
    );
    return context;
}

// Run code in the context; a freeze throws ERR_SCRIPT_EXECUTION_TIMEOUT.
function run(context, code, label) {
    try {
        // Through JSON, so arrays from the vm compare with deepStrictEqual.
        return JSON.parse(JSON.stringify(vm.runInContext(code, context, { timeout: TIMEOUT_MS })));
    } catch (err) {
        if (err.code === 'ERR_SCRIPT_EXECUTION_TIMEOUT') assert.fail(`${label}: froze (no result in ${TIMEOUT_MS} ms)`);
        throw err;
    }
}

function allocateAfter(ids, count, label) {
    const context = load();
    context.ids = ids;
    context.count = count;
    return run(context, `ids.forEach(remember); Array.from({length: count}, () => allocate())`, label);
}

function assertNewIds(existing, allocated, label) {
    assert.strictEqual(new Set(allocated).size, allocated.length, `${label}: allocated ids repeat`);
    allocated.forEach(id => {
        assert.ok(!existing.includes(id), `${label}: reused ${id}`);
        assert.match(id, /^target-\d+$/, label);
        assert.ok(Number.isSafeInteger(Number(id.slice(7))), `${label}: ${id} is not a safe integer`);
    });
}

// An id of 2^53 - 1 followed by two Adds (the review's case).
{
    const existing = ['target-9007199254740991'];
    assertNewIds(existing, allocateAfter(existing, 2, '2^53 - 1'), '2^53 - 1');
}

// The review's file: three ids at the edge plus one empty target_id. A check
// only on entry still froze here.
{
    const existing = ['target-9007199254740990', 'target-9007199254740991', 'target-9007199254740992'];
    assertNewIds(existing, allocateAfter(existing, 1, 'edge file'), 'edge file');
}

// Ids found by the reviewer: a timestamp-like id, and k below 2^53 (froze on
// the 4th allocation).
for (const id of ['target-20251122093000123', 'target-9007199254740989']) {
    assertNewIds([id], allocateAfter([id], 5, id), id);
}

// Small ids still continue the sequence as before.
assert.deepStrictEqual(allocateAfter(['target-3'], 2, 'small'), ['target-4', 'target-5']);
assert.deepStrictEqual(allocateAfter(['target-1000000000000000'], 1, 'large safe'), ['target-1000000000000001']);

// The counter takes the last safe id, then restarts from 1 and skips ids
// already taken.
assert.deepStrictEqual(
    allocateAfter(['target-1', 'target-2', 'target-9007199254740990'], 2, 'restart skips'),
    ['target-9007199254740991', 'target-3'],
);

// setEarthFixedTargets: an empty id whose fallback target-<i+1> is taken
// froze Load Project on main. It now takes a fresh id from the allocator.
{
    const context = load();
    const ids = run(context, `setTargets([{target_id: 'target-2'}, {target_id: ''}]); getTargets().map(t => t.target_id)`, 'load empty id');
    assert.strictEqual(ids[0], 'target-2');
    assert.ok(ids[1] && ids[1] !== 'target-2', ids);
}

// Repeated and empty ids next to edge ids: every id unique, explicit ids kept.
{
    const context = load();
    const ids = run(
        context,
        `setTargets([
            {target_id: 'target-9007199254740991'}, {target_id: 'target-1'}, {target_id: 'target-1'},
            {target_id: ''}, {}, {target_id: 'target-9007199254740992'}
        ]); getTargets().map(t => t.target_id)`,
        'load mixed',
    );
    assert.strictEqual(ids.length, 6);
    assert.strictEqual(new Set(ids).size, 6, ids);
    assert.deepStrictEqual([ids[0], ids[1], ids[5]], ['target-9007199254740991', 'target-1', 'target-9007199254740992']);
    // A later Add still allocates.
    const next = run(context, 'allocate()', 'add after load');
    assert.ok(!ids.includes(next), next);
}

console.log('test_target_id_allocator.js: all passed');
