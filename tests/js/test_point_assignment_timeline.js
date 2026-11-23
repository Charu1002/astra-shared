'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');

const source = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'point-analysis.js'), 'utf8');
const normalizeIso = source.match(/    normalizeIso\(iso\) \{[\s\S]*?\n    \},/);
const parseTimeline = source.match(/    parsePointAssignmentSeries\(seriesBySat\) \{[\s\S]*?\n    \},/);
const parseRxTimeline = source.match(/    parseRxPowerSeries\(seriesBySat\) \{[\s\S]*?\n    \},/);
const lookup = source.match(/    lookupPointAssignment\(satId\) \{[\s\S]*?\n    \},/);
const lookupRx = source.match(/    lookupRxPowerDbm\(satId\) \{[\s\S]*?\n    \},/);
const label = source.match(/    assignmentLabel\(satId, compact = false\) \{[\s\S]*?\n    \},/);
assert(normalizeIso && parseTimeline && parseRxTimeline && lookup && lookupRx && label, 'timeline methods must exist');

const cesium = {
    JulianDate: {
        toDate: value => new Date(value),
    },
};
const methods = new Function('Cesium', `return ({${normalizeIso[0].trim()}\n${parseTimeline[0].trim()}\n${parseRxTimeline[0].trim()}\n${lookup[0].trim()}\n${lookupRx[0].trim()}\n${label[0].trim()}});`)(cesium);
const parsedTimeline = methods.parsePointAssignmentSeries({
    ' GEO-1 ': [
        ['2020-03-15T00:01:00Z', { serving_target_id: 'T2' }],
        ['not-a-time', { serving_target_id: 'bad' }],
        ['2020-03-15T00:00:00Z', { serving_target_id: 'T1' }],
        ['', { serving_target_id: 'empty' }],
    ],
    'EMPTY': [],
});
assert.deepStrictEqual(parsedTimeline['GEO-1'].map(([timestamp]) => timestamp), [
    Date.parse('2020-03-15T00:00:00Z'),
    Date.parse('2020-03-15T00:01:00Z'),
]);
assert.strictEqual(parsedTimeline.EMPTY, undefined);
const compactTimeline = methods.parsePointAssignmentSeries({
    'GEO-2': [['2020-03-15T00:00:00Z', 'T1', 'Bengaluru', 4.256, false]],
});
assert.deepStrictEqual(compactTimeline['GEO-2'][0][1], {
    serving_target_id: 'T1',
    serving_target: 'Bengaluru',
    steering_deg: 4.256,
    beam_idle: false,
});
const parsedRxTimeline = methods.parseRxPowerSeries({
    ' GEO-1 ': [
        ['2020-03-15T00:01:00Z', -90],
        ['not-a-time', -80],
        ['2020-03-15T00:00:00Z', -100],
        ['2020-03-15T00:00:30Z', null],
        ['2020-03-15T00:00:45Z', ''],
    ],
    EMPTY: [],
});
assert.deepStrictEqual(parsedRxTimeline['GEO-1'], [
    [Date.parse('2020-03-15T00:00:00Z'), -100],
    [Date.parse('2020-03-15T00:01:00Z'), -90],
]);
assert.strictEqual(parsedRxTimeline.EMPTY, undefined);
const viewer = { clock: { currentTime: '2020-03-15T00:00:00Z' } };
const pointAnalysis = {
    ...methods,
    viewer,
    pointAssignmentTimeline: {
        'GEO-1': [
            [Date.parse('2020-03-15T00:00:00Z'), { serving_target_id: '', serving_target: '', steering_deg: null, beam_idle: true }],
            [Date.parse('2020-03-15T00:01:00Z'), { serving_target_id: 'T2', serving_target: 'Mysuru', steering_deg: 4.25, beam_idle: false }],
        ],
    },
    config: {
        stepS: 60,
        pointAssignments: { 'GEO-1': { serving_target_id: 'STALE', steering_deg: 0 } },
        rxPowerSeries: { 'GEO-1': [['2020-03-15T00:00:00Z', -100], ['2020-03-15T00:01:00Z', -90]] },
    },
    rxPowerTimeline: {
        'GEO-1': [[Date.parse('2020-03-15T00:00:00Z'), -100], [Date.parse('2020-03-15T00:01:00Z'), -90]],
    },
};

assert.strictEqual(pointAnalysis.assignmentLabel('GEO-1', true), 'Beam idle');
viewer.clock.currentTime = '2020-03-15T00:01:00Z';
assert.strictEqual(pointAnalysis.assignmentLabel('GEO-1', true), 'Target: Mysuru (T2)\nSteering: 4.25 deg');
viewer.clock.currentTime = '2020-03-15T00:00:30Z';
assert.strictEqual(pointAnalysis.lookupPointAssignment('GEO-1').serving_target_id, '');
viewer.clock.currentTime = '2020-03-15T00:00:31Z';
assert.strictEqual(pointAnalysis.lookupPointAssignment('GEO-1').serving_target_id, '');
pointAnalysis.pointAssignmentTimeline['GEO-5'] = [
    [Date.parse('2020-03-15T00:00:00Z'),
        { serving_target_id: 'T1', serving_target: 'Bengaluru', steering_deg: 1, beam_idle: false }],
    [Date.parse('2020-03-15T00:10:00Z'),
        { serving_target_id: 'T3', serving_target: 'Hubli', steering_deg: 8, beam_idle: false }],
];
// In a gap between passes (more than one 60 s step after the held row), show the
// next pass's first row, not the previous pass's last one.
viewer.clock.currentTime = '2020-03-15T00:05:00Z';
assert.strictEqual(pointAnalysis.lookupPointAssignment('GEO-5').serving_target_id, 'T3');
assert.strictEqual(pointAnalysis.assignmentLabel('GEO-5', true), 'Target: Hubli (T3)\nSteering: 8.00 deg');
// Within one step of the held row, the held row stays.
viewer.clock.currentTime = '2020-03-15T00:01:00Z';
assert.strictEqual(pointAnalysis.lookupPointAssignment('GEO-5').serving_target_id, 'T1');
viewer.clock.currentTime = '2019-03-15T00:00:00Z';
assert.strictEqual(pointAnalysis.lookupPointAssignment('GEO-1').serving_target_id, '');
viewer.clock.currentTime = '2021-03-15T00:00:00Z';
assert.strictEqual(pointAnalysis.lookupPointAssignment('GEO-1').serving_target_id, 'T2');
assert.strictEqual(pointAnalysis.lookupPointAssignment('UNKNOWN'), null);
viewer.clock.currentTime = '2020-03-15T00:00:31Z';
assert.strictEqual(pointAnalysis.lookupRxPowerDbm('GEO-1'), -100);
pointAnalysis.rxPowerTimeline['GEO-5'] = [
    [Date.parse('2020-03-15T00:00:00Z'), -100],
    [Date.parse('2020-03-15T00:10:00Z'), -90],
];
viewer.clock.currentTime = '2020-03-15T00:05:00Z';
assert.strictEqual(pointAnalysis.lookupRxPowerDbm('GEO-5'), -90);
viewer.clock.currentTime = '2020-03-15T00:01:00Z';
assert.strictEqual(pointAnalysis.lookupRxPowerDbm('GEO-5'), -100);
viewer.clock.currentTime = '2019-03-15T00:00:00Z';
assert.strictEqual(pointAnalysis.lookupRxPowerDbm('GEO-1'), -100);
viewer.clock.currentTime = '2020-03-15T00:01:00Z';
assert.strictEqual(pointAnalysis.lookupRxPowerDbm('GEO-1'), -90);
// After a satellite's last sample, the Rx lookup holds it (and never reads past the end).
viewer.clock.currentTime = '2021-03-15T00:00:00Z';
assert.strictEqual(pointAnalysis.lookupRxPowerDbm('GEO-1'), -90);

// Idle rows in the server's list shape (no target, no steering, beam_idle true) must
// survive the parser and show "Beam idle", whether the target is null or ''.
const serverRows = methods.parsePointAssignmentSeries({
    'GEO-6': [
        ['2020-03-15T00:00:00+00:00', 'T1', 'Bengaluru', 2.46, false],
        ['2020-03-15T00:01:00+00:00', null, null, null, true],
        ['2020-03-15T00:02:00+00:00', '', '', null, true],
        ['2020-03-15T00:03:00+00:00', 'T2', 'Mysuru', 4.25, false],
    ],
});
assert.strictEqual(serverRows['GEO-6'].length, 4);
pointAnalysis.pointAssignmentTimeline['GEO-6'] = serverRows['GEO-6'];
viewer.clock.currentTime = '2020-03-15T00:00:30Z';
assert.strictEqual(pointAnalysis.assignmentLabel('GEO-6', true), 'Target: Bengaluru (T1)\nSteering: 2.46 deg');
viewer.clock.currentTime = '2020-03-15T00:01:30Z';
assert.strictEqual(pointAnalysis.assignmentLabel('GEO-6', true), 'Beam idle');
viewer.clock.currentTime = '2020-03-15T00:02:30Z';
assert.strictEqual(pointAnalysis.assignmentLabel('GEO-6', true), 'Beam idle');
viewer.clock.currentTime = '2020-03-15T00:03:00Z';
assert.strictEqual(pointAnalysis.assignmentLabel('GEO-6', true), 'Target: Mysuru (T2)\nSteering: 4.25 deg');

pointAnalysis.pointAssignmentTimeline['GEO-2'] = [];
assert.strictEqual(pointAnalysis.lookupPointAssignment('GEO-2'), null);

pointAnalysis.pointAssignmentTimeline['GEO-3'] = [[Date.parse('2020-03-15T00:00:00Z'), { steering_deg: 'not-a-number', beam_idle: false }]];
assert.strictEqual(pointAnalysis.assignmentLabel('GEO-3', true), '');
pointAnalysis.pointAssignmentTimeline['GEO-4'] = [[Date.parse('2020-03-15T00:00:00Z'), { serving_target_id: 'T4', steering_deg: 1.5, beam_idle: false }]];
assert.strictEqual(pointAnalysis.assignmentLabel('GEO-4', true), 'Target: T4\nSteering: 1.50 deg');

console.log('test_point_assignment_timeline: ok');
