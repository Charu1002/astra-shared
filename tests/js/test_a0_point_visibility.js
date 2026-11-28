'use strict';

// U02 (A0 plan §7.7 item 6): the Point viewer measures elevation from the WGS84
// ellipsoid normal, and Live Point's power estimate aims at geocentric nadir.
//
// Runs the production cesium-helpers.js and point-analysis.js, including
// PointAnalysis.init() and the link callbacks, against a small Cesium stand-in
// whose geometry is WGS84. The expected geometry below is built separately
// (geodetic East-North-Up from the latitude), so it does not reuse the
// stand-in's surface normal. The same cases run in real Cesium in WP7.

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.join(__dirname, '..', '..');
const A = 6378137.0;
const F = 1 / 298.257223563;
const E2 = F * (2 - F);
const B = A * (1 - F);
const RAD = Math.PI / 180;

// ---- Reference WGS84 geometry (independent of the stand-in) ----

function geodeticToEcef(latDeg, lonDeg, h) {
    const lat = latDeg * RAD;
    const lon = lonDeg * RAD;
    const n = A / Math.sqrt(1 - E2 * Math.sin(lat) ** 2);
    return [
        (n + h) * Math.cos(lat) * Math.cos(lon),
        (n + h) * Math.cos(lat) * Math.sin(lon),
        (n * (1 - E2) + h) * Math.sin(lat),
    ];
}

function ecefToGeodetic(x, y, z) {
    const p = Math.hypot(x, y);
    const lon = Math.atan2(y, x);
    let lat = Math.atan2(z, p * (1 - E2));
    for (let i = 0; i < 20; i++) {
        const n = A / Math.sqrt(1 - E2 * Math.sin(lat) ** 2);
        const h = p / Math.cos(lat) - n;
        lat = Math.atan2(z, p * (1 - E2 * n / (n + h)));
    }
    const n = A / Math.sqrt(1 - E2 * Math.sin(lat) ** 2);
    return { lat: lat / RAD, lon: lon / RAD, h: p / Math.cos(lat) - n };
}

// A satellite at the given WGS84 elevation and azimuth from a ground point.
function satAt(groundLat, groundLon, elDeg, azDeg, rangeM) {
    const lat = groundLat * RAD;
    const lon = groundLon * RAD;
    const east = [-Math.sin(lon), Math.cos(lon), 0];
    const north = [-Math.sin(lat) * Math.cos(lon), -Math.sin(lat) * Math.sin(lon), Math.cos(lat)];
    const up = [Math.cos(lat) * Math.cos(lon), Math.cos(lat) * Math.sin(lon), Math.sin(lat)];
    const el = elDeg * RAD;
    const az = azDeg * RAD;
    const g = geodeticToEcef(groundLat, groundLon, 0);
    const d = [0, 1, 2].map(i => rangeM * (Math.cos(el) * (Math.sin(az) * east[i] + Math.cos(az) * north[i])
        + Math.sin(el) * up[i]));
    return [g[0] + d[0], g[1] + d[1], g[2] + d[2]];
}

// ---- Cesium stand-in: just what the viewer uses, with WGS84 geometry ----

class Cartesian3 {
    constructor(x = 0, y = 0, z = 0) { this.x = x; this.y = y; this.z = z; }
    static set(r, x, y, z) { r = r || new Cartesian3(); r.x = x; r.y = y; r.z = z; return r; }
    static subtract(a, b, r) { return Cartesian3.set(r, a.x - b.x, a.y - b.y, a.z - b.z); }
    static negate(a, r) { return Cartesian3.set(r, -a.x, -a.y, -a.z); }
    static magnitude(a) { return Math.hypot(a.x, a.y, a.z); }
    static distance(a, b) { return Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z); }
    static dot(a, b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
    static normalize(a, r) { const m = Cartesian3.magnitude(a); return Cartesian3.set(r, a.x / m, a.y / m, a.z / m); }
    static angleBetween(a, b) {
        const c = [a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x];
        return Math.atan2(Math.hypot(...c), Cartesian3.dot(a, b));
    }
    static midpoint(a, b, r) { return Cartesian3.set(r, (a.x + b.x) / 2, (a.y + b.y) / 2, (a.z + b.z) / 2); }
    static lerp(a, b, t, r) {
        return Cartesian3.set(r, a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t, a.z + (b.z - a.z) * t);
    }
    static fromDegrees(lon, lat, h = 0) { return new Cartesian3(...geodeticToEcef(lat, lon, h)); }
}

let surfaceNormalCalls = 0;
const Ellipsoid = {
    WGS84: {
        // Cesium's definition: the gradient of the ellipsoid surface, normalized.
        geodeticSurfaceNormal(p, r) {
            surfaceNormalCalls++;
            return Cartesian3.normalize(new Cartesian3(p.x / (A * A), p.y / (A * A), p.z / (B * B)), r);
        },
    },
};

class JulianDate {
    constructor(ms = 0) { this.ms = ms; }
    clone() { return new JulianDate(this.ms); }
    static fromIso8601(iso) { return new JulianDate(Date.parse(iso)); }
    static now() { return new JulianDate(Date.now()); }
    static equalsEpsilon(a, b, s) { return Math.abs(a.ms - b.ms) <= s * 1000; }
    static addHours(a, h) { return new JulianDate(a.ms + h * 3600000); }
    static secondsDifference(a, b) { return (a.ms - b.ms) / 1000; }
}

class SampledPositionProperty {
    constructor() { this.samples = []; }
    addSample(t, p) { this.samples.push([t, p]); }
    getValue(t) {
        let best = null;
        this.samples.forEach(([st, p]) => { if (st.ms <= t.ms || !best) best = p; });
        return best;
    }
}

class CallbackProperty { constructor(cb) { this.callback = cb; } }
const color = { withAlpha: () => color };

function makeCesium() {
    return {
        Cartesian3, Ellipsoid, JulianDate, SampledPositionProperty, CallbackProperty,
        Cartesian2: class { constructor(x, y) { this.x = x; this.y = y; } },
        Cartographic: {
            fromCartesian(p) {
                const g = ecefToGeodetic(p.x, p.y, p.z);
                return { latitude: g.lat * RAD, longitude: g.lon * RAD, height: g.h };
            },
        },
        Math: {
            toDegrees: r => r / RAD,
            clamp: (v, lo, hi) => Math.min(hi, Math.max(lo, v)),
        },
        Color: { fromHsl: () => color, BLACK: color, LIME: color, ORANGE: color, RED: color, WHITE: color },
        LabelStyle: { FILL: 0, FILL_AND_OUTLINE: 2 },
        ClockRange: { LOOP_STOP: 2 },
        ArcType: { NONE: 0 },
        Ion: {},
        Viewer: class {
            constructor() {
                this.entities = { list: [], add: e => (this.entities.list.push(e), e) };
                this.clock = { currentTime: new JulianDate(0) };
                this.scene = { globe: {} };
                this.camera = { flyTo() {} };
                this.timeline = null;
            }
        },
    };
}

// ---- Load the production scripts into one browser-like context ----

function loadViewer(config, fetchImpl) {
    const context = {
        console: { log() {}, error: console.error, warn: console.warn },
        Cesium: makeCesium(),
        localStorage: { getItem: () => null },
        URLSearchParams,
        setTimeout: () => 0,
        fetch: fetchImpl || (() => Promise.resolve({ ok: false, json: () => Promise.resolve({}) })),
        alert() {},
        Date,
    };
    context.window = { location: { search: '' }, devicePixelRatio: 1, opener: null };
    context.document = {
        getElementById: id => (id === 'point-config' ? { dataset: { config: JSON.stringify(config) } } : null),
        addEventListener() {},
    };
    vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(ROOT, 'static/js/cesium-helpers.js'), 'utf8'), context);
    // The diagnostics panel needs a WebGL canvas and has no part in visibility.
    vm.runInContext('CesiumHelpers.initLabelDiagnostics = () => {};', context);
    vm.runInContext(fs.readFileSync(path.join(ROOT, 'static/js/point-analysis.js'), 'utf8'), context);
    const pa = vm.runInContext('PointAnalysis', context);
    pa.init();
    return { pa, context };
}

const GROUND = { lat: 45.0, lon: 10.0 };
const RANGE_M = 1800e3;
const EPOCH = '2026-11-26T00:00:00Z';

function baseConfig(constMode, satellites, minElDeg = 10) {
    return {
        constMode, satellites, minElDeg,
        groundLat: GROUND.lat, groundLon: GROUND.lon,
        startIso: EPOCH, stepS: 60, altKm: 550, maxDurationS: 600,
        freqHz: 12e9, txDbw: 0, txGainDbi: 40, txBwDeg: 3, rxGainDbi: 30,
        additionalLossesDb: 0, polarizationLossDb: 0,
        pointingMode: 'nadir', targets: [], rxPowerSeries: {}, satelliteRx: {},
    };
}

function flatRecords(id, ecef) {
    return { id, name: id, positions: [EPOCH, ...ecef, 0, 0, 0] };
}

function liveSat(id, ecef) {
    const g = ecefToGeodetic(...ecef);
    return { id, name: id, lat: g.lat, lon: g.lon, alt_km: g.h / 1000 };
}

// Azimuth 180° (south) at 9.9° and azimuth 0° (north) at 10.1°: here the radial
// Up tilts about 0.19° toward the equator, so a radial build gets both wrong.
const LOW = { elDeg: 9.9, azDeg: 180 };
const HIGH = { elDeg: 10.1, azDeg: 0 };

function shownLink(entity) {
    const positions = entity.polyline.positions;
    const value = positions instanceof CallbackProperty ? positions.callback() : positions;
    return value.length === 2;
}

// ---- 1. Initialization sets Up from the WGS84 ellipsoid normal ----

{
    surfaceNormalCalls = 0;
    const ecef = satAt(GROUND.lat, GROUND.lon, HIGH.elDeg, HIGH.azDeg, RANGE_M);
    const { pa } = loadViewer(baseConfig('replay', [flatRecords('S', ecef)]));
    assert.strictEqual(surfaceNormalCalls >= 1, true, 'init must call Ellipsoid.WGS84.geodeticSurfaceNormal');
    const up = [Math.cos(GROUND.lat * RAD) * Math.cos(GROUND.lon * RAD),
        Math.cos(GROUND.lat * RAD) * Math.sin(GROUND.lon * RAD), Math.sin(GROUND.lat * RAD)];
    assert.ok(Math.abs(pa.upVec.x - up[0]) < 1e-12 && Math.abs(pa.upVec.y - up[1]) < 1e-12
        && Math.abs(pa.upVec.z - up[2]) < 1e-12, 'Up is the geodetic normal at the ground point');
    for (const c of [LOW, HIGH, { elDeg: 30, azDeg: 75 }, { elDeg: 89, azDeg: 300 }]) {
        const pos = new Cartesian3(...satAt(GROUND.lat, GROUND.lon, c.elDeg, c.azDeg, RANGE_M));
        assert.ok(Math.abs(pa.calcElevDeg(pos) - c.elDeg) < 1e-9, `elevation ${c.elDeg}° at azimuth ${c.azDeg}°`);
    }
}

// ---- 2. Visibility at 9.9° and 10.1° under a 10° mask, live and saved replay ----

function visibleIn(mode, c, minElDeg = 10, useRadialUp = false) {
    const ecef = satAt(GROUND.lat, GROUND.lon, c.elDeg, c.azDeg, RANGE_M);
    const sats = mode === 'live' ? [liveSat('S', ecef)] : [flatRecords('S', ecef)];
    const { pa } = loadViewer(baseConfig(mode, sats, minElDeg));
    if (useRadialUp) {
        pa.upVec = Cartesian3.normalize(pa.groundCart, new Cartesian3());
    }
    if (mode === 'live') {
        pa.updateLiveDisplay();
        return { shown: shownLink(pa.linkEntity), pa };
    }
    const links = pa.viewer.entities.list.filter(e => e.polyline);
    assert.strictEqual(links.length, 1, `${mode} adds one link entity`);
    return { shown: shownLink(links[0]), pa };
}

for (const mode of ['live', 'replay', 'synthetic']) {
    const low = visibleIn(mode, LOW);
    const high = visibleIn(mode, HIGH);
    assert.strictEqual(low.shown, false, `${mode}: no link at 9.9° under a 10° mask`);
    assert.strictEqual(high.shown, true, `${mode}: link at 10.1° under a 10° mask`);
    // Usable RF at the test time: the shown link carries a finite power.
    const sat = high.pa.config.satellites[0];
    const pos = mode === 'live' ? Cartesian3.fromDegrees(sat.lon, sat.lat, sat.alt_km * 1000)
        : new Cartesian3(sat.positions[1], sat.positions[2], sat.positions[3]);
    assert.ok(Number.isFinite(high.pa.getReceivedPowerDbm(sat, pos)), `${mode}: usable power at 10.1°`);
    // With the mask deliberately below 9.9°, the 9.9° satellite links.
    assert.strictEqual(visibleIn(mode, LOW, 9.0).shown, true, `${mode}: 9.9° links when the mask is bypassed`);
    // Negative control: a radial Up gets both cases wrong, so the cases discriminate.
    assert.strictEqual(visibleIn(mode, LOW, 10, true).shown, true, `${mode}: radial Up wrongly shows 9.9°`);
    assert.strictEqual(visibleIn(mode, HIGH, 10, true).shown, false, `${mode}: radial Up wrongly hides 10.1°`);
}

// ---- 3. Live link before Radio power: geocentric nadir picks the satellite ----

(async () => {
    // Both at 550 km on one meridian. The ground point is the geocentric nadir of
    // S45 (0.0153° north of it) and the geodetic sub-point of S45b. 1° beam, 12 GHz.
    const s45 = geodeticToEcef(45.0, GROUND.lon, 550e3);
    const groundLat = ecefToGeodeticNadirLat(s45);
    const s45b = geodeticToEcef(groundLat, GROUND.lon, 550e3);
    assert.ok(Math.abs(groundLat - 45.0153) < 0.0005, `geocentric nadir of a 45° satellite is ${groundLat}`);

    const satellites = [liveSat('S45', s45), liveSat('S45b', s45b)];
    const config = { ...baseConfig('live', satellites, 10), groundLat, txBwDeg: 1.0 };
    let pollData = null;
    const fetchImpl = url => Promise.resolve({
        ok: true,
        json: () => Promise.resolve(String(url).startsWith('/view_poll') ? pollData : {}),
    });
    const { pa, context } = loadViewer(config, fetchImpl);

    const linkTo = () => {
        const p = pa.linkEntity.polyline.positions;
        assert.strictEqual(p.length, 2, 'a live link is shown');
        const d45 = Cartesian3.distance(p[1], Cartesian3.fromDegrees(satellites[0].lon, satellites[0].lat, satellites[0].alt_km * 1000));
        const d45b = Cartesian3.distance(p[1], Cartesian3.fromDegrees(satellites[1].lon, satellites[1].lat, satellites[1].alt_km * 1000));
        return d45 < d45b ? 'S45' : 'S45b';
    };

    // First paint, no Radio power: the geocentric-nadir estimate ranks S45 higher.
    assert.strictEqual(pa.satelliteRx === null || Object.keys(pa.satelliteRx).length === 0, true);
    assert.strictEqual(linkTo(), 'S45', 'first paint links the satellite geocentric nadir ranks higher');

    // The sub-point estimate would rank them the other way, so the case discriminates.
    const helpers = vm.runInContext('CesiumHelpers', context);
    const rf = { freqHz: 12e9, txDbw: 0, txGainDbi: 40, txBwDeg: 1.0, rxGainDbi: 30 };
    const pos = s => Cartesian3.fromDegrees(s.lon, s.lat, s.alt_km * 1000);
    const sub = satellites.map(s => helpers.calcReceivedPower(pos(s), pa.groundCart, rf));
    const geo = satellites.map(s => helpers.calcReceivedPower(pos(s), pa.groundCart, { ...rf, aimGeocentricNadir: true }));
    assert.ok(sub[1] > sub[0], 'sub-point aim ranks S45b higher');
    assert.ok(geo[0] > geo[1], 'geocentric aim ranks S45 higher');

    // Saved replay has no recorded power series. It must still use the sub-point estimate.
    const replaySat = flatRecords('S45', s45);
    const replayConfig = { ...baseConfig('replay', [replaySat], 10), groundLat, txBwDeg: 1.0 };
    const { pa: replay } = loadViewer(replayConfig);
    const replayDbm = replay.getReceivedPowerDbm(replaySat, new Cartesian3(...s45));
    assert.ok(Math.abs(sub[0] - geo[0]) > 0.3, 'the replay fixture separates the two aims');
    assert.ok(Math.abs(replayDbm - (sub[0] + 30)) <= 1e-6, 'saved replay uses the sub-point estimate');

    // A poll with Radio power that ranks S45b higher moves the link to S45b.
    pollData = {
        session_active: true, elapsed_seconds: 60, duration_seconds: 600,
        satellites, satellite_rx: { S45: -95.0, S45b: -90.0 },
    };
    pa.pollPositions();
    for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r));
    assert.strictEqual(linkTo(), 'S45b', 'the link follows Radio power once it arrives');

    // A poll that lacks one satellite's power (§7.7 item 6): that satellite keeps the
    // geocentric-nadir estimate, not the sub-point one, and the other keeps Radio's value.
    pollData = {
        session_active: true, elapsed_seconds: 120, duration_seconds: 600,
        satellites, satellite_rx: { S45b: -95.0 },
    };
    pa.pollPositions();
    for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r));
    assert.strictEqual(pa.getReceivedPowerDbm(satellites[1], pos(satellites[1])), -95.0, 'Radio power is kept where it exists');
    const missing = pa.getReceivedPowerDbm(satellites[0], pos(satellites[0]));
    // The estimate is in dBW; the viewer shows dBm.
    assert.ok(Math.abs(missing - (geo[0] + 30)) < 1e-9, 'a satellite without Radio power uses the geocentric-nadir estimate');
    assert.ok(Math.abs(missing - (sub[0] + 30)) > 1e-3, 'not the sub-point estimate');

    console.log('test_a0_point_visibility: ok');
})().catch(err => {
    console.error(err);
    process.exit(1);
});

// Geodetic latitude where the line from a satellite to the Earth's centre meets the ellipsoid.
function ecefToGeodeticNadirLat(sat) {
    const [x, y, z] = sat;
    const r = Math.hypot(x, y, z);
    const u = [x / r, y / r, z / r];
    const t = 1 / Math.sqrt((u[0] ** 2 + u[1] ** 2) / (A * A) + u[2] ** 2 / (B * B));
    return ecefToGeodetic(u[0] * t, u[1] * t, u[2] * t).lat;
}
