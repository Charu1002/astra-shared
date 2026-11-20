'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');

const source = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', 'point-analysis.js'), 'utf8');
const methodMatch = source.match(/    addAnimatedLinkLine\(prop, idx, sat\) \{[\s\S]*?\n    \},/);
assert(methodMatch, 'animated link method must exist');

class Cartesian3 {
    constructor() {}
    static lerp(start, end, amount, result) {
        result.amount = amount;
        return result;
    }
}
class CallbackProperty {
    constructor(callback) { this.callback = callback; }
}
class Cartesian2 {
    constructor(x, y) { this.x = x; this.y = y; }
}

const Cesium = { Cartesian3, CallbackProperty, Cartesian2, Color: { BLACK: { withAlpha: alpha => ({ alpha }) } } };
const color = { withAlpha: alpha => ({ color, alpha }) };
const CesiumHelpers = { getSatelliteColor: () => color };
const addAnimatedLinkLine = new Function('Cesium', 'CesiumHelpers', `return ({${methodMatch[0].trim()}}).addAnimatedLinkLine;`)(Cesium, CesiumHelpers);

let entity;
let assignmentCall = 0;
const pointAnalysis = {
    config: { satellites: [{}, {}], pointingMode: 'earth_fixed', minElDeg: 0 },
    viewer: { clock: { currentTime: 'now' }, entities: { add: value => (entity = value) } },
    groundCart: { ground: true },
    calcElevDeg: () => 45,
    getReceivedPowerDbm: () => -110.25,
    assignmentLabel: () => `Target: T${++assignmentCall}`,
};
const prop = { getValue: () => ({ satellite: true }) };

addAnimatedLinkLine.call(pointAnalysis, prop, 1, { id: 'SAT-2', name: 'GSAT-2' });
assert.strictEqual(entity.polyline.material.color, color);
assert.strictEqual(entity.polyline.material.alpha, 0.7);
assert.strictEqual(entity.label.fillColor, color);
assert.strictEqual(entity.label.pixelOffset.y, -64);
assert.strictEqual(entity.position.callback().amount, 0.8);
assert.strictEqual(entity.label.text.callback(), 'GSAT-2: -110.3 dBm\nTarget: T1');
assert.strictEqual(entity.label.text.callback(), 'GSAT-2: -110.3 dBm\nTarget: T2');

pointAnalysis.calcElevDeg = () => -1;
assert.strictEqual(entity.label.text.callback(), '');
pointAnalysis.calcElevDeg = () => 45;
pointAnalysis.getReceivedPowerDbm = () => null;
assert.strictEqual(entity.label.text.callback(), '');
pointAnalysis.assignmentLabel = () => 'Beam idle';
assert.strictEqual(entity.label.text.callback(), 'GSAT-2: Beam idle');

console.log('test_point_analysis_link_label_behavior: ok');
