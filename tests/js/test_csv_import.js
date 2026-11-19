#!/usr/bin/env node

// csv-import.js is the only check in the browser on imported GEO/IGSO
// satellites, beams and Earth-Fixed targets (astra-shared#49, astra-ui-app#133,
// #157). It exports through module.exports, so it runs here without a browser.
const assert = require('assert');
const { parseCsvTable, formatCsvErrors, checkCsvFile, CSV_MAX_BYTES } = require('../../static/js/csv-import.js');

const GEO = [
    { key: 'name', type: 'text', unique: 'casefold' },
    { key: 'lon', type: 'number', required: true, min: -180, max: 180 },
    { key: 'inc', type: 'number', required: true, min: 0, max: 90 },
];
const FREQ_GROUP = { key: 'freq_group', type: 'number', integer: true, min: 1, max: 3, optionalColumn: true };
const TARGETS = [
    { key: 'target_id', type: 'text', unique: 'exact', optionalColumn: true },
    { key: 'label', type: 'text', optionalColumn: true },
    { key: 'target_lat', type: 'number', required: true, min: -90, max: 90 },
    { key: 'target_lon', type: 'number', required: true, min: -180, max: 180 },
];
const messages = result => result.errors.map(error => [error.row, error.message]);

// A valid file: header in any order, case and spacing; Excel's BOM; CRLF;
// quoted values with commas and "" escapes.
let result = parseCsvTable('﻿INC, Lon ,name\r\n0,74,"Sat ""A"", one"\r\n29,55,IGSO-1\r\n', GEO);
assert.deepStrictEqual(result.errors, []);
assert.deepStrictEqual(result.rows, [
    { row: 2, values: { inc: 0, lon: 74, name: 'Sat "A", one' } },
    { row: 3, values: { inc: 29, lon: 55, name: 'IGSO-1' } },
]);

// Blank lines are skipped but counted, so row numbers are spreadsheet rows
// with the header as row 1 (D2).
result = parseCsvTable('name,lon,inc\n\nA,1,0\n,,\nB,2,0\n', GEO);
assert.deepStrictEqual(result.rows.map(row => row.row), [3, 5]);

// Header problems.
assert.deepStrictEqual(messages(parseCsvTable('name,lon\nA,1\n', GEO)), [[1, 'column "inc" is missing.']]);
assert.deepStrictEqual(messages(parseCsvTable('name,lon,inc,alt\nA,1,0,5\n', GEO)),
    [[1, 'unknown column "alt". Expected: name, lon, inc.']]);
assert.deepStrictEqual(messages(parseCsvTable('name,lon,lon,inc\nA,1,1,0\n', GEO)), [[1, 'column "lon" appears twice.']]);
assert.deepStrictEqual(messages(parseCsvTable('name;lon;inc\nA;1;0\n', GEO)),
    [[1, 'unknown column "name;lon;inc". Expected: name, lon, inc.'],
     [1, 'column "name" is missing.'], [1, 'column "lon" is missing.'], [1, 'column "inc" is missing.']]);
assert.deepStrictEqual(messages(parseCsvTable('', GEO)), [[1, 'the first row must be the header: name,lon,inc.']]);
assert.deepStrictEqual(messages(parseCsvTable('name,lon,inc\n', GEO, { itemLabel: 'satellites' })),
    [[null, 'the file has no satellites.']]);

// An optional column may be left out of the file.
assert.deepStrictEqual(parseCsvTable('target_lat,target_lon\n1,2\n', TARGETS).errors, []);
assert.deepStrictEqual(parseCsvTable('label,target_lat,target_lon\nA,1,2\n', [{ key: 'label', type: 'text' },
    TARGETS[2], TARGETS[3], FREQ_GROUP]).errors, []);

// Cells: plain decimals only, ranges, required cells, whole numbers.
assert.deepStrictEqual(messages(parseCsvTable('name,lon,inc\nA,12abc,0\n', GEO)), [[2, 'lon must be a number (value: 12abc).']]);
assert.deepStrictEqual(messages(parseCsvTable('name,lon,inc\nA,200,0\n', GEO)),
    [[2, 'lon must be between -180 and 180 (value: 200).']]);
assert.deepStrictEqual(messages(parseCsvTable('name,lon,inc\nA,10,91\n', GEO)),
    [[2, 'inc must be between 0 and 90 (value: 91).']]);
assert.deepStrictEqual(messages(parseCsvTable('name,lon,inc\nA,,0\n', GEO)), [[2, 'lon is required.']]);
assert.strictEqual(parseCsvTable('name,lon,inc\nA,1e1,-0\n', GEO).rows[0].values.lon, 10);
assert.strictEqual(parseCsvTable('name,lon,inc\nA,.5,0\n', GEO).rows[0].values.lon, 0.5);
assert.deepStrictEqual(messages(parseCsvTable('label,target_lat,target_lon,freq_group\nA,1,1,1.5\n',
    [{ key: 'label', type: 'text' }, TARGETS[2], TARGETS[3], FREQ_GROUP])),
    [[2, 'freq_group must be a whole number (value: 1.5).']]);
assert.deepStrictEqual(messages(parseCsvTable('label,target_lat,target_lon,freq_group\nA,1,1,4\n',
    [{ key: 'label', type: 'text' }, TARGETS[2], TARGETS[3], FREQ_GROUP])),
    [[2, 'freq_group must be between 1 and 3 (value: 4).']]);
assert.strictEqual(parseCsvTable('name,lon,inc\n,1,0\n', GEO).rows[0].values.name, '');  // filled in later

// Long values are shortened in messages.
assert.deepStrictEqual(messages(parseCsvTable(`name,lon,inc\nA,${'9'.repeat(50)}x,0\n`, GEO)),
    [[2, `lon must be a number (value: ${'9'.repeat(40)}...).`]]);

// Uniqueness: names ignore case and surrounding spaces (D5); target IDs are exact (D9).
assert.deepStrictEqual(messages(parseCsvTable('name,lon,inc\nGEO-7,1,0\nX,2,0\n geo-7 ,3,0\n', GEO)),
    [[4, 'name geo-7 is already used in row 2.']]);
assert.deepStrictEqual(parseCsvTable('target_id,label,target_lat,target_lon\nA,Same,1,1\na,Same,2,2\n', TARGETS).errors, []);
assert.deepStrictEqual(messages(parseCsvTable('target_id,target_lat,target_lon\nA,1,1\nA,2,2\n', TARGETS)),
    [[3, 'target_id A is already used in row 2.']]);

// Row shape and quoting.
assert.deepStrictEqual(messages(parseCsvTable('name,lon,inc\nA,1\n', GEO)), [[2, 'this row has 2 values; the header has 3.']]);
assert.deepStrictEqual(messages(parseCsvTable('name,lon,inc\n"A,1,0\n', GEO)), [[2, 'a quoted value is not closed.']]);

// Over the limit: one message for the whole file.
assert.deepStrictEqual(messages(parseCsvTable('name,lon,inc\nA,1,0\nB,2,0\nC,3,0\n', GEO, { maxRows: 2, itemLabel: 'satellites' })),
    [[null, 'the file has 3 satellites. The maximum is 2.']]);
assert.deepStrictEqual(parseCsvTable('name,lon,inc\nA,1,0\nB,2,0\n', GEO, { maxRows: 2 }).errors, []);

// All or nothing (D2): one bad row means no rows, and every bad row is reported.
result = parseCsvTable('name,lon,inc\nA,1,0\nB,999,0\nC,1,abc\n', GEO);
assert.deepStrictEqual(result.rows, []);
assert.deepStrictEqual(result.errors.map(error => error.row), [3, 4]);

// formatCsvErrors: the first 50, then "and N more." (D6).
const many = parseCsvTable('name,lon,inc\n' + Array.from({ length: 120 }, (_, i) => `S${i},999,0`).join('\n'), GEO);
const lines = formatCsvErrors(many.errors);
assert.strictEqual(lines.length, 51);
assert.strictEqual(lines[0], 'Row 2: lon must be between -180 and 180 (value: 999).');
assert.strictEqual(lines[50], 'and 70 more.');
assert.deepStrictEqual(formatCsvErrors(many.errors.slice(0, 50)).length, 50);
assert.deepStrictEqual(formatCsvErrors([{ row: null, message: 'the file has no satellites.' }]), ['The file has no satellites.']);

// checkCsvFile (D4).
assert.strictEqual(checkCsvFile({ name: 'a.csv', size: 10 }), null);
assert.strictEqual(checkCsvFile({ name: 'A.CSV', size: CSV_MAX_BYTES }), null);
assert.strictEqual(checkCsvFile({ name: 'a.txt', size: 10 }), 'a.txt is not a .csv file.');
assert.strictEqual(checkCsvFile({ name: 'a.csv', size: CSV_MAX_BYTES + 1 }), 'a.csv is larger than 2 MB.');
assert.strictEqual(checkCsvFile({ name: 'a.csv', size: 0 }), 'a.csv is empty.');
assert.strictEqual(checkCsvFile(null), 'No file was chosen.');

console.log('test_csv_import.js: all checks passed');
