/**
 * HeatmapGenerator.pointValue — value-extraction rules for the coverage heatmap.
 *
 * Covers the logic behind manual gates G4 (no-data inputs) and G4b (null alias with a
 * valid sibling) from optimization-merge-plan.md, added by PR #47. Those gates still
 * need a browser to confirm what is painted; this pins the decision function feeding them.
 *
 * Run:  node tests/js/test_point_value.js
 * No dependencies — plain node, no test framework.
 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const SRC = path.join(__dirname, '..', '..', 'static', 'js', 'heatmap-generator.js');
const ctx = { console, performance: { now: () => 0 }, self: {}, document: undefined, Worker: undefined };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(SRC, 'utf8') + ';globalThis.__HG = HeatmapGenerator;', ctx);
const HG = ctx.__HG;

let fail = 0;
function eq(name, got, want) {
    const ok = Object.is(got, want);
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}  (got ${got}, want ${want})`);
    if (!ok) fail++;
}

console.log('G4 - named metric: every no-data input yields the -999 sentinel');
eq('null metric',           HG.pointValue({ pfd_dbw_m2: null, rx: -108 }, 'pfd_dbw_m2'), -999);
eq('absent metric key',     HG.pointValue({ rx: -108 }, 'pfd_dbw_m2'), -999);
eq('NaN metric',            HG.pointValue({ pfd_dbw_m2: NaN, rx: -108 }, 'pfd_dbw_m2'), -999);
eq('-999 metric stays',     HG.pointValue({ pfd_dbw_m2: -999 }, 'pfd_dbw_m2'), -999);
eq('Infinity metric',       HG.pointValue({ pfd_dbw_m2: Infinity }, 'pfd_dbw_m2'), -999);
eq('-Infinity metric',      HG.pointValue({ pfd_dbw_m2: -Infinity }, 'pfd_dbw_m2'), -999);

console.log('\nG4 - a named metric must NOT silently fall back to Rx');
eq('no Rx fallback',        HG.pointValue({ pfd_dbw_m2: null, rssi: -95 }, 'pfd_dbw_m2'), -999);
eq('valid metric passes',   HG.pointValue({ pfd_dbw_m2: -131.4, rssi: -95 }, 'pfd_dbw_m2'), -131.4);

console.log('\nG4b - Rx alias fallback, matching main order: rssi -> rx -> rx_dbm');
eq('rssi wins when valid',  HG.pointValue({ rssi: -95, rx: -108 }, null), -95);
eq('null rssi -> rx',       HG.pointValue({ rssi: null, rx: -108 }, null), -108);
eq('absent rssi -> rx',     HG.pointValue({ rx: -108 }, null), -108);
eq('NaN rssi -> rx',        HG.pointValue({ rssi: NaN, rx: -108 }, null), -108);
eq('-Infinity rssi -> rx',  HG.pointValue({ rssi: -Infinity, rx: -108 }, null), -108);
eq('null rssi+rx -> dbm',   HG.pointValue({ rssi: null, rx: null, rx_dbm: -112 }, null), -112);
eq('all null -> -999',      HG.pointValue({ rssi: null, rx: null, rx_dbm: null }, null), -999);
eq('empty point -> -999',   HG.pointValue({}, null), -999);
eq('undefined pt -> -999',  HG.pointValue(undefined, null), -999);

console.log('\nWhy null must never reach the typed array');
const a = new Float32Array(1);
a[0] = null;
console.log(`  null assigned to a Float32Array becomes ${a[0]}, which passes the`);
console.log(`  worker's "!isNaN(q) && q > -900" validity check and paints a real colour.`);
const b = new Float32Array(1);
b[0] = HG.pointValue({ rssi: null, rx: null }, null);
eq('sentinel is rejected by q > -900', b[0] > -900, false);

console.log(fail ? `\n${fail} FAILED` : '\nall pointValue checks passed');
process.exit(fail ? 1 : 0);
