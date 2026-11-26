#!/usr/bin/env node

// ensureRunListsForRun() is the browser half of the HTTP 414 fix
// (astra-shared#49, Step 1): before the viewer opens, the satellite, beam and
// target lists are uploaded and the run URL carries only run_list_id. Run the
// production function with fetch and alert stubbed.
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const source = fs.readFileSync('static/js/form-manager.js', 'utf8');
const functionSource = source.split('const RUN_LIST_FIELDS', 2)[1]
    .split('\nasync function ensureLivePayloadForRun', 1)[0];

const ID = 'a'.repeat(32);
const SATS = JSON.stringify([{ name: 'G', lon: 1, inc: 0 }]);
const BEAMS = JSON.stringify([{ label: 'B', target_lat: 1, target_lon: 1, freq_group: 1 }]);
const TARGETS = JSON.stringify([{ target_id: 't-1', label: 'T', target_lat: 1, target_lon: 1, target_alt_km: 0 }]);

function load(respond) {
    const context = { URLSearchParams, alerts: [], calls: [] };
    context.alert = message => context.alerts.push(message);
    context.fetch = async (url, options) => {
        context.calls.push({ url, options, body: JSON.parse(options.body) });
        return respond(context);
    };
    vm.runInNewContext(`const RUN_LIST_FIELDS${functionSource}`, context);
    return context;
}

const reply = (status, data) => () => ({ ok: status < 400, status, json: async () => data });
const stored = reply(200, { success: true, run_list_id: ID });

(async () => {
    // 200: the lists leave the URL and run_list_id goes in.
    let context = load(stored);
    let params = new URLSearchParams({ const_mode: 'geo', geo_source: 'manual', geo_satellites_json: SATS, targets_json: TARGETS });
    assert.strictEqual(await context.ensureRunListsForRun(params), true);
    assert.strictEqual(context.calls.length, 1);
    assert.strictEqual(context.calls[0].url, '/api/run-lists/store');
    assert.strictEqual(context.calls[0].options.method, 'POST');
    assert.deepStrictEqual(context.calls[0].body, { geo_satellites: JSON.parse(SATS), targets: JSON.parse(TARGETS) });
    assert.strictEqual(params.get('run_list_id'), ID);
    assert.strictEqual(params.has('geo_satellites_json'), false);
    assert.strictEqual(params.has('targets_json'), false);
    assert.strictEqual(params.get('const_mode'), 'geo');
    assert.deepStrictEqual(context.alerts, []);

    // Beams go only with Manual GEO and Multibeam on.
    context = load(stored);
    params = new URLSearchParams({ geo_source: 'manual', geo_satellites_json: SATS, multibeam_enabled: '1', multibeam_json: BEAMS });
    await context.ensureRunListsForRun(params);
    assert.deepStrictEqual(context.calls[0].body.multibeam_beams, JSON.parse(BEAMS));
    assert.strictEqual(params.has('multibeam_json'), false);

    context = load(stored);
    params = new URLSearchParams({ geo_source: 'manual', geo_satellites_json: SATS, multibeam_enabled: '0', multibeam_json: BEAMS });
    await context.ensureRunListsForRun(params);
    assert.deepStrictEqual(Object.keys(context.calls[0].body), ['geo_satellites']);
    assert.strictEqual(params.has('multibeam_json'), false);

    // A Preset run with a stale beam list uploads nothing and keeps the old URL shape.
    context = load(stored);
    params = new URLSearchParams({ const_mode: 'geo', geo_source: 'preset', multibeam_enabled: '1', multibeam_json: BEAMS });
    assert.strictEqual(await context.ensureRunListsForRun(params), true);
    assert.strictEqual(context.calls.length, 0);
    assert.strictEqual(params.has('multibeam_json'), false);
    assert.strictEqual(params.has('run_list_id'), false);

    // Empty lists are deleted, not sent: a list key left in the URL would turn
    // off the server's 410 for a missing record.
    context = load(stored);
    params = new URLSearchParams({ geo_source: 'manual', geo_satellites_json: '[]', targets_json: ' ', multibeam_json: '[]' });
    assert.strictEqual(await context.ensureRunListsForRun(params), true);
    assert.strictEqual(context.calls.length, 0);
    assert.deepStrictEqual([...params.keys()], ['geo_source']);

    // No lists at all: nothing to upload.
    context = load(stored);
    params = new URLSearchParams({ const_mode: 'synthetic' });
    assert.strictEqual(await context.ensureRunListsForRun(params), true);
    assert.strictEqual(context.calls.length, 0);
    assert.strictEqual(params.toString(), 'const_mode=synthetic');

    // Failures alert, return false and leave params unchanged, so no viewer opens.
    const failures = [
        ['400 with errors', () => reply(400, { success: false, errors: ['First problem.', 'Second problem.'] }),
            'The run could not start.\nFirst problem.\nSecond problem.'],
        ['500 with error', () => reply(500, { success: false, error: 'Server failed.' }),
            'The run could not start.\nServer failed.'],
        ['200 without an id', () => reply(200, { success: true }),
            'The run could not start.\nThe satellite or target list could not be sent to the server.'],
        // An nginx error page is HTML. Its parse error must come from the
        // function's own realm to meet its instanceof SyntaxError check.
        ['HTML error page', () => ctx => ({ ok: false, status: 414, json: () => vm.runInNewContext('JSON.parse("<html>")', ctx) }),
            'The run could not start.\nThe satellite or target list could not be sent to the server.'],
        ['network error', () => () => { throw new Error('Failed to fetch'); },
            'The run could not start.\nFailed to fetch'],
    ];
    for (const [name, makeResponse, expected] of failures) {
        context = load(makeResponse());
        params = new URLSearchParams({ geo_source: 'manual', geo_satellites_json: SATS });
        const before = params.toString();
        assert.strictEqual(await context.ensureRunListsForRun(params), false, name);
        assert.deepStrictEqual(context.alerts, [expected], name);
        assert.strictEqual(params.toString(), before, name);
    }

    // A list that is not valid JSON is never sent.
    context = load(stored);
    params = new URLSearchParams({ geo_source: 'manual', geo_satellites_json: '{bad' });
    assert.strictEqual(await context.ensureRunListsForRun(params), false);
    assert.strictEqual(context.calls.length, 0);
    assert.deepStrictEqual(context.alerts, ['The run could not start.\nThe satellite or target list could not be read.']);

    console.log('test_run_list_upload.js: all checks passed');
})().catch(error => {
    console.error(error);
    process.exit(1);
});
