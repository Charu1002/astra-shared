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
viewer.clock.currentTime = '2020-03-15T00:05:00Z';
assert.strictEqual(pointAnalysis.lookupPointAssignment('GEO-5'), null);
assert.strictEqual(pointAnalysis.assignmentLabel('GEO-5', true), '');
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
assert.strictEqual(pointAnalysis.lookupRxPowerDbm('GEO-5'), null);
viewer.clock.currentTime = '2019-03-15T00:00:00Z';
assert.strictEqual(pointAnalysis.lookupRxPowerDbm('GEO-1'), -100);
viewer.clock.currentTime = '2020-03-15T00:01:00Z';
assert.strictEqual(pointAnalysis.lookupRxPowerDbm('GEO-1'), -90);

pointAnalysis.pointAssignmentTimeline['GEO-2'] = [];
assert.strictEqual(pointAnalysis.lookupPointAssignment('GEO-2'), null);

pointAnalysis.pointAssignmentTimeline['GEO-3'] = [[Date.parse('2020-03-15T00:00:00Z'), { steering_deg: 'not-a-number', beam_idle: false }]];
assert.strictEqual(pointAnalysis.assignmentLabel('GEO-3', true), '');
pointAnalysis.pointAssignmentTimeline['GEO-4'] = [[Date.parse('2020-03-15T00:00:00Z'), { serving_target_id: 'T4', steering_deg: 1.5, beam_idle: false }]];
assert.strictEqual(pointAnalysis.assignmentLabel('GEO-4', true), 'Target: T4\nSteering: 1.50 deg');

console.log('test_point_assignment_timeline: ok');
