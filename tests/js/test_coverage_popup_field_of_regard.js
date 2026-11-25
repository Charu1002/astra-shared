#!/usr/bin/env node

// Issue #137: the Coverage click pop-up must not show "In Field of Regard".
//
// In Coverage the value is true on every served cell and null on every unserved
// cell, so the line is either redundant ("Yes") or absent. This runs the real
// showPointInfo() and the helpers it calls, pulled out of coverage-viewer.js,
// in a vm context and reads back the lines the pop-up would display.
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const source = fs.readFileSync('static/js/coverage-viewer.js', 'utf8').replace(/\r\n/g, '\n');

// A function starts at "    function <name>(" and ends at the next "\n    }".
function extractFunction(name) {
    const start = source.indexOf(`    function ${name}(`);
    assert.ok(start >= 0, `function ${name} not found in coverage-viewer.js`);
    const end = source.indexOf('\n    }', start);
    assert.ok(end > start, `end of function ${name} not found`);
    return source.slice(start, end + '\n    }'.length);
}

const NAMES = [
    'hasFiniteNumber', 'escapeHtml', 'formatFixed', 'formatRate',
    'addTextMetric', 'addNumberMetric', 'addDigitalLinkMetrics',
    'resolveAssignment', 'resolveSatellite', 'satelliteDisplayLabel', 'clickInfoHeader',
    'formatRxPower', 'showPointInfo',
];

let shown = [];
const context = {
    constMode: 'fixed',
    isMultibeam: false,
    multibeamConfig: null,
    RF_DECIMALS: 2,
    assignmentTable: [],
    canonicalSatellites: [],
    HeatmapGenerator: { pointValue: (point) => (point.rx_power_dbm ?? -999) },
    presentClickInfo: (lines) => { shown = lines; },
    Math, Number, String,
};
vm.createContext(context);
vm.runInContext(NAMES.map(extractFunction).join('\n'), context);

function popupText(point, { multibeam = false } = {}) {
    context.isMultibeam = multibeam;
    shown = [];
    context.showPointInfo(point);
    return shown.map(line => line.replace(/<[^>]*>/g, '')).join('\n');
}

const SERVED_RECORD = {
    sat_id: 'fixed-0',
    pointing_mode: 'earth_fixed',
    serving_target_id: 'T1',
    serving_target: 'Bengaluru',
    steering_deg: 12.5,
    target_elevation_deg: 45.0,
    beam_idle: false,
    in_field_of_regard: true,
};

// 1. Served cell: the serving target and steering are shown, the field of regard is not.
context.assignmentTable = [SERVED_RECORD];
let text = popupText({ lat: 12.9, lon: 77.5, assignment_index: 0, sat_id: 'fixed-0',
                       in_field_of_regard: true, rx_power_dbm: -100, cn_db: 10 });
assert.ok(text.includes('Serving target: Bengaluru'), text);
assert.ok(text.includes('Steering angle: 12.50 deg'), text);
assert.ok(!/field of regard/i.test(text), `served cell still shows the field of regard:\n${text}`);

// 2. A false value (what a stale or idle record holds) must not bring the line back.
context.assignmentTable = [{ ...SERVED_RECORD, in_field_of_regard: false }];
text = popupText({ lat: 12.9, lon: 77.5, assignment_index: 0, sat_id: 'fixed-0', rx_power_dbm: -100 });
assert.ok(!/field of regard/i.test(text), `false value shows the field of regard:\n${text}`);

// 3. Unserved cell: only the no-coverage reason explains it; no field-of-regard
//    line and no "Beam idle" line (an unserved cell has no beam_idle key).
context.assignmentTable = [SERVED_RECORD];
text = popupText({ lat: 12.9, lon: 77.5, assignment_index: -1, in_field_of_regard: null,
                   no_coverage_reason: 'beam_idle', rx_power_dbm: -999 });
assert.ok(text.includes('No coverage reason: beam_idle'), text);
assert.ok(!/field of regard/i.test(text), `unserved cell shows the field of regard:\n${text}`);
assert.ok(!text.includes('Beam idle:'), `unserved cell shows a Beam idle line:\n${text}`);

// 4. Nadir cell: no Earth-fixed lines at all.
context.constMode = 'walker';
context.assignmentTable = [];
text = popupText({ lat: 12.9, lon: 77.5, in_field_of_regard: null, sat_id: 'sat-1', rx_power_dbm: -100 });
assert.ok(text.includes('Best Satellite Link Analysis'), text);
assert.ok(!/field of regard/i.test(text), text);
assert.ok(!text.includes('Serving target'), text);

// 5. Multibeam pop-up is a separate branch and is unaffected. The browser grid has no
//    c_dbm (spec of 20 Nov 2026): "C (carrier)" is the point's rx, and the panel has
//    no separate "Rx Power" line.
context.constMode = 'geo';
text = popupText({ lat: 12.9, lon: 77.5, cinr_db: 7.5, rx: -90, rx_power_dbm: -90 }, { multibeam: true });
assert.ok(text.includes('Multibeam CINR Analysis'), text);
assert.ok(text.includes('CINR: 7.50 dB'), text);
assert.ok(text.includes('C (carrier): -90.00 dBm'), text);
assert.ok(!text.includes('Rx Power'), `multibeam pop-up still shows Rx Power:\n${text}`);
assert.ok(!/field of regard/i.test(text), text);

// 6. A masked multi-beam point (rx -999) shows no carrier value.
text = popupText({ lat: 12.9, lon: 77.5, cinr_db: -999, rx: -999, rx_power_dbm: -999 }, { multibeam: true });
assert.ok(text.includes('C (carrier): N/A'), text);

console.log('coverage pop-up field-of-regard checks passed');
