'use strict';

// Coverage click pop-up: the serving-satellite line shows the CSV `sat_id`, and
// the satellite name in brackets only when it differs from that id (Issue #139).
// Runs the viewer's real helpers, pulled out of coverage-viewer.js.

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const repo = path.join(__dirname, '..', '..');
const source = fs.readFileSync(path.join(repo, 'static', 'js', 'coverage-viewer.js'), 'utf8').replace(/\r\n/g, '\n');

function extractFunction(name) {
    const start = source.indexOf(`function ${name}(`);
    assert(start >= 0, `coverage-viewer.js has no function ${name}`);
    let depth = 0;
    for (let i = source.indexOf('{', start); i < source.length; i += 1) {
        if (source[i] === '{') depth += 1;
        if (source[i] === '}') {
            depth -= 1;
            if (depth === 0) return source.slice(start, i + 1);
        }
    }
    throw new Error(`unbalanced braces in ${name}`);
}

const context = vm.createContext({});
vm.runInContext(`${extractFunction('escapeHtml')}\n${extractFunction('satelliteDisplayLabel')}`, context);
const label = (id, satellite) => context.satelliteDisplayLabel(id, satellite);

// Walker: the canonical id is the engine name, so it is shown once.
assert.strictEqual(label('PL-17-SAT-3', { name: 'PL-17-SAT-3' }), 'PL-17-SAT-3');
// Live (TLE): NORAD id, then the TLE name.
assert.strictEqual(label('44968', { name: 'STARLINK-1090' }), '44968 (STARLINK-1090)');
// GEO and Fixed keep their bracket (their ids are decided separately).
assert.strictEqual(label('geo-slot-0', { name: 'INSAT-3DR' }), 'geo-slot-0 (INSAT-3DR)');
assert.strictEqual(label('fixed-0', { name: 'FIXED_SAT' }), 'fixed-0 (FIXED_SAT)');
// Whitespace around either value does not produce a duplicate bracket.
assert.strictEqual(label(' PL-1-SAT-1 ', { name: 'PL-1-SAT-1  ' }), 'PL-1-SAT-1');
// No satellite record, or no name: the id alone.
assert.strictEqual(label('PL-2-SAT-4', null), 'PL-2-SAT-4');
assert.strictEqual(label('PL-2-SAT-4', { name: '' }), 'PL-2-SAT-4');
// A numeric id is shown, not dropped.
assert.strictEqual(label(44968, { name: 'STARLINK-1090' }), '44968 (STARLINK-1090)');
// No id: nothing to show.
assert.strictEqual(label('', { name: 'GEO-1' }), '');
assert.strictEqual(label(undefined, { name: 'GEO-1' }), '');
// Both values are escaped.
assert.strictEqual(label('<b>x</b>', { name: 'a&"b' }), '&lt;b&gt;x&lt;/b&gt; (a&amp;&quot;b)');

// The pop-up line uses the helper (not its own copy of the bracket rule).
assert(/\$\{satLabel\}: \$\{satelliteDisplayLabel\(displayedSatId, satellite\)\}/.test(source),
    'the serving-satellite line builds its text with satelliteDisplayLabel');

// The multibeam pop-up escapes the satellite name, the beam and the frequency group.
assert(source.includes('Satellite: ${escapeHtml(satelliteName)}'),
    'the multibeam Satellite line escapes the satellite name');
assert(source.includes("Beam: ${escapeHtml(nearest.serving_beam)} (G${escapeHtml(nearest.serving_freq_group || '?')})"),
    'the multibeam Beam line escapes the beam and the frequency group');

console.log('test_coverage_satellite_label: ok');
