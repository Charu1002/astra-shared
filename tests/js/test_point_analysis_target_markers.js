'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');

const repo = path.join(__dirname, '..', '..');
const norm = text => text.replace(/\r\n/g, '\n');
const source = norm(fs.readFileSync(path.join(repo, 'static', 'js', 'point-analysis.js'), 'utf8'));

// The Python side (replay save/load/viewer payload) is covered by tests/test_replay_earth_fixed_pins.py.

// --- init(): guard, helper call, and order relative to the red ground station ---
const initStart = source.indexOf('\n    init() {');
assert(initStart >= 0, 'point-analysis init() is missing');
const initEnd = source.indexOf('\n    },\n', initStart);
const initBody = source.slice(initStart, initEnd);
const guard = initBody.indexOf("if (this.config.pointingMode === 'earth_fixed')");
const targets = initBody.indexOf('CesiumHelpers.createEarthFixedTargetMarkers(');
const ground = initBody.indexOf('CesiumHelpers.createGroundStation(');
assert(guard >= 0 && targets > guard, 'target pins are only created inside the Earth-Fixed guard');
assert(ground > targets, 'ground station is created after the targets so the red marker stays on top');
assert(/createEarthFixedTargetMarkers\(\s*this\.viewer,\s*this\.config\.targets,\s*this\.config\.groundLat,\s*this\.config\.groundLon\)/.test(initBody),
    'init passes the viewer, targets and ground station to the helper');

// Run the guarded block against a mock to prove the call really happens only for Earth-Fixed.
const block = initBody.slice(guard, ground);
function runInit(pointingMode) {
    const calls = [];
    const helpers = { createEarthFixedTargetMarkers: (...args) => calls.push(args) };
    new Function('CesiumHelpers', `${block}`).call(
        { config: { pointingMode, targets: [{ t: 1 }], groundLat: 1, groundLon: 2 }, viewer: 'v' },
        helpers,
    );
    return calls;
}
assert.deepStrictEqual(runInit('earth_fixed'), [['v', [{ t: 1 }], 1, 2]]);
assert.deepStrictEqual(runInit('nadir'), []);

console.log('test_point_analysis_target_markers: ok');
