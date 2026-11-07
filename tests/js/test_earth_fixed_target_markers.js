'use strict';

const assert = require('assert');
const fs = require('fs');
const path = require('path');

const jsDir = path.join(__dirname, '..', '..', 'static', 'js');
const read = name => fs.readFileSync(path.join(jsDir, name), 'utf8').replace(/\r\n/g, '\n');
const coverageSource = read('coverage-viewer.js');
const helperSource = read('cesium-helpers.js');

const Cesium = {
    Cartesian3: { fromDegrees(lon, lat, height) { return { lon, lat, height }; } },
    Color: { LIME: 'lime', RED: 'red', WHITE: 'white', BLACK: 'black' },
    LabelStyle: { FILL_AND_OUTLINE: 'fill-and-outline' },
    VerticalOrigin: { BOTTOM: 'bottom', TOP: 'top' },
    Cartesian2: class Cartesian2 { constructor(x, y) { this.x = x; this.y = y; } },
};
const localStorage = { getItem() { return 'fill'; } };
const CesiumHelpers = new Function('Cesium', 'localStorage', `${helperSource}\nreturn CesiumHelpers;`)(
    Cesium,
    { getItem: () => null },
);
const CesiumHelpersFill = new Function('Cesium', 'localStorage', `${helperSource}\nreturn CesiumHelpers;`)(
    { ...Cesium, LabelStyle: { ...Cesium.LabelStyle, FILL: 'fill' } },
    localStorage,
);

function makeViewer() {
    const entities = [];
    const viewer = {
        entities: { add(entity) { entities.push(entity); return entity; } },
        scene: { renderRequests: 0, requestRender() { this.renderRequests += 1; } },
    };
    return { viewer, entities };
}

// Helper behaviour
{
    const { viewer, entities } = makeViewer();
    CesiumHelpers.createEarthFixedTargetMarkers(viewer, [
        { target_id: 'T1', label: 'Bengaluru', target_lat: 12.9716, target_lon: 77.5946 },
        { target_id: 'bad', label: 'Bad', target_lat: 'not-a-number', target_lon: 0 },
        { target_id: 'T2', target_lat: 28.6139, target_lon: 77.2090, target_alt_km: 0.5 },
    ]);
    assert.strictEqual(entities.length, 2, 'skips non-numeric targets');
    assert.deepStrictEqual(entities.map(e => e.id), ['earth_fixed_target_0', 'earth_fixed_target_1'], 'ids count only rendered targets');
    assert.deepStrictEqual(entities[0].position, { lon: 77.5946, lat: 12.9716, height: 0 });
    assert.strictEqual(entities[0].label.text, 'Bengaluru');
    assert.strictEqual(entities[1].label.text, 'T2', 'falls back to target_id');
    assert.strictEqual(entities[1].position.height, 500, 'altitude km -> metres');
    assert.strictEqual(entities[0].point.color, 'lime');
    assert.strictEqual(entities[0].point.pixelSize, 12, 'target pin matches the 12 px ground station');
    assert.strictEqual(entities[0].point.disableDepthTestDistance, 100000);
    assert.strictEqual(entities[0].label.disableDepthTestDistance, 100000);
    assert.strictEqual(entities[0].label.style, 'fill-and-outline');
    assert.strictEqual(entities[0].label.verticalOrigin, 'bottom');
    assert.strictEqual(viewer.scene.renderRequests, 1);
}

// Stored label style is honored
{
    const { viewer, entities } = makeViewer();
    CesiumHelpersFill.createEarthFixedTargetMarkers(viewer, [{ label: 'A', target_lat: 1, target_lon: 2 }]);
    assert.strictEqual(entities[0].label.style, 'fill', 'pin label honors cesium_labelRenderMode=fill');
    assert.strictEqual(entities[0].label.outlineWidth, 0);
}

// Target at the ground station: label moves below the pin, clear of "Ground Station"
{
    const { viewer, entities } = makeViewer();
    CesiumHelpers.createEarthFixedTargetMarkers(viewer, [
        { label: 'Rx', target_lat: 10, target_lon: 20 },
        { label: 'Far', target_lat: 11, target_lon: 20 },
    ], 10, 20);
    assert.strictEqual(entities[0].label.verticalOrigin, 'top');
    assert.strictEqual(entities[0].label.pixelOffset.y, 12);
    assert.strictEqual(entities[1].label.verticalOrigin, 'bottom');
    // A pin a few metres from the receiver (typed-in coordinates) also moves its label.
    const near = makeViewer();
    CesiumHelpers.createEarthFixedTargetMarkers(near.viewer, [
        { label: 'Near', target_lat: 10.00005, target_lon: 20 },
        { label: 'Point0001', target_lat: 10, target_lon: 20.0001 },
        { label: 'Apart', target_lat: 10.01, target_lon: 20 },
    ], 10, 20);
    assert.strictEqual(near.entities[0].label.verticalOrigin, 'top');
    assert.strictEqual(near.entities[1].label.verticalOrigin, 'top', 'a 0.0001 deg offset is still "at the receiver"');
    assert.strictEqual(near.entities[2].label.verticalOrigin, 'bottom');
    const gs = makeViewer();
    CesiumHelpers.createGroundStation(gs.viewer, 10, 20);
    assert.strictEqual(gs.entities[0].point.pixelSize, 12);
    assert.strictEqual(gs.entities[0].point.color, 'red');
    assert.strictEqual(gs.entities[0].label.pixelOffset.y, -20, 'ground station label stays above');
}

// Coverage viewer wiring
assert(/if \(aoi\.pointing_mode === 'earth_fixed'\) \{\s*CesiumHelpers\.createEarthFixedTargetMarkers\(viewer, aoi\.targets\);/.test(coverageSource),
    'Earth-Fixed mode renders the AOI targets');
assert(/text: beam\.label[\s\S]*?\.\.\.CesiumHelpers\.getLabelStyleOverrides\(\)/.test(coverageSource),
    'multibeam labels use the stored style override');

// Every viewer that draws outlined labels honors the stored label style
for (const name of ['coverage-viewer.js', 'point-analysis.js', 'footprint-viewer.js']) {
    const source = read(name);
    const outlined = (source.match(/LabelStyle\.FILL_AND_OUTLINE/g) || []).length;
    const overridden = (source.match(/\.\.\.CesiumHelpers\.getLabelStyleOverrides\(\)/g) || []).length;
    assert(outlined > 0 && overridden === outlined, `${name}: every FILL_AND_OUTLINE label spreads getLabelStyleOverrides() (${overridden}/${outlined})`);
}

console.log('test_earth_fixed_target_markers: ok');
