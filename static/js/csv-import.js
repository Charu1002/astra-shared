/**
 * CSV import for the form's lists (astra-shared#49, astra-ui-app#133, #157).
 *
 * parseCsvTable(text, columns, options) reads a whole file and either returns
 * every row or reports every problem; callers import nothing when there is any
 * error, so a file is never partly imported. Row numbers are spreadsheet rows,
 * with the header as row 1 (decision D2).
 *
 * No page dependencies: it is exported on window and, when loaded by node,
 * through module.exports.
 */
(function (root) {
    'use strict';

    // Numbers must be plain decimals. parseFloat would read "12abc" as 12.
    const NUMBER_RE = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;

    /** Split CSV text into records of raw cells (RFC 4180 quoting). */
    function tokenizeCsv(text) {
        const records = [];
        let record = [];
        let cell = '';
        let quoted = false;
        let i = 0;
        const src = String(text ?? '').replace(/^﻿/, '');  // Excel's CSV UTF-8 byte order mark
        while (i < src.length) {
            const ch = src[i];
            if (quoted) {
                if (ch === '"') {
                    if (src[i + 1] === '"') { cell += '"'; i += 2; continue; }
                    quoted = false; i += 1; continue;
                }
                cell += ch; i += 1; continue;
            }
            if (ch === '"' && cell === '') { quoted = true; i += 1; continue; }
            if (ch === ',') { record.push(cell); cell = ''; i += 1; continue; }
            if (ch === '\r' || ch === '\n') {
                record.push(cell); records.push(record); record = []; cell = '';
                i += (ch === '\r' && src[i + 1] === '\n') ? 2 : 1;
                continue;
            }
            cell += ch; i += 1;
        }
        if (quoted) return { records, unterminatedAt: records.length + 1 };
        if (cell !== '' || record.length) { record.push(cell); records.push(record); }
        return { records, unterminatedAt: null };
    }

    const isBlankRecord = record => record.every(value => value.trim() === '');

    function formatValue(value) {
        const text = String(value);
        return text.length > 40 ? `${text.slice(0, 40)}...` : text;
    }

    /**
     * columns: [{ key, type: 'text'|'number', required, optionalColumn,
     *             min, max, integer, unique: 'casefold'|'exact' }]
     *   required       the cell may not be empty
     *   optionalColumn the column may be left out of the file
     * options: { maxRows, itemLabel ('satellites') }
     * returns { rows: [{ row, values }], errors: [{ row, column, message }] }
     */
    function parseCsvTable(text, columns, options = {}) {
        const errors = [];
        const rows = [];
        const itemLabel = options.itemLabel || 'rows';
        const { records, unterminatedAt } = tokenizeCsv(text);
        if (unterminatedAt) {
            errors.push({ row: unterminatedAt, column: null, message: 'a quoted value is not closed.' });
            return { rows, errors };
        }
        if (!records.length || isBlankRecord(records[0])) {
            errors.push({ row: 1, column: null, message: `the first row must be the header: ${columns.map(c => c.key).join(',')}.` });
            return { rows, errors };
        }

        // Header: any order, matched ignoring case and surrounding spaces.
        const header = records[0].map(name => name.trim().toLowerCase());
        const known = new Map(columns.map(column => [column.key.toLowerCase(), column]));
        const seen = new Set();
        header.forEach(name => {
            if (!known.has(name)) {
                errors.push({ row: 1, column: name, message: `unknown column "${formatValue(name)}". Expected: ${columns.map(c => c.key).join(', ')}.` });
            } else if (seen.has(name)) {
                errors.push({ row: 1, column: name, message: `column "${name}" appears twice.` });
            }
            seen.add(name);
        });
        columns.forEach(column => {
            if (!column.optionalColumn && !seen.has(column.key.toLowerCase())) {
                errors.push({ row: 1, column: column.key, message: `column "${column.key}" is missing.` });
            }
        });
        if (errors.length) return { rows, errors };

        const dataRecords = [];
        records.slice(1).forEach((record, index) => {
            if (!isBlankRecord(record)) dataRecords.push({ row: index + 2, record });
        });
        if (!dataRecords.length) {
            errors.push({ row: null, column: null, message: `the file has no ${itemLabel}.` });
            return { rows, errors };
        }
        if (options.maxRows && dataRecords.length > options.maxRows) {
            // One message for the whole file; row errors would bury it.
            errors.push({
                row: null,
                column: null,
                message: `the file has ${dataRecords.length.toLocaleString('en-US')} ${itemLabel}. ` +
                    `The maximum is ${options.maxRows.toLocaleString('en-US')}.`,
            });
            return { rows, errors };
        }

        const firstUse = new Map(columns.filter(c => c.unique).map(c => [c.key, new Map()]));
        dataRecords.forEach(({ row, record }) => {
            if (record.length !== header.length) {
                errors.push({ row, column: null, message: `this row has ${record.length} values; the header has ${header.length}.` });
                return;
            }
            const values = {};
            let rowOk = true;
            header.forEach((name, index) => {
                const column = known.get(name);
                const raw = record[index].trim();
                if (raw === '') {
                    if (column.required) {
                        errors.push({ row, column: column.key, message: `${column.key} is required.` });
                        rowOk = false;
                    }
                    values[column.key] = column.type === 'number' ? null : '';
                    return;
                }
                if (column.type === 'number') {
                    const number = NUMBER_RE.test(raw) ? Number(raw) : NaN;
                    if (!Number.isFinite(number) || (column.integer && !Number.isInteger(number))) {
                        const kind = column.integer ? 'a whole number' : 'a number';
                        errors.push({ row, column: column.key, message: `${column.key} must be ${kind} (value: ${formatValue(raw)}).` });
                        rowOk = false;
                        return;
                    }
                    if ((column.min !== undefined && number < column.min) || (column.max !== undefined && number > column.max)) {
                        errors.push({ row, column: column.key, message: `${column.key} must be between ${column.min} and ${column.max} (value: ${formatValue(raw)}).` });
                        rowOk = false;
                        return;
                    }
                    values[column.key] = number;
                    return;
                }
                values[column.key] = raw;
                if (column.unique) {
                    const key = column.unique === 'exact' ? raw : raw.toLowerCase();
                    const used = firstUse.get(column.key);
                    if (used.has(key)) {
                        errors.push({ row, column: column.key, message: `${column.key} ${formatValue(raw)} is already used in row ${used.get(key)}.` });
                        rowOk = false;
                    } else {
                        used.set(key, row);
                    }
                }
            });
            if (rowOk) rows.push({ row, values });
        });
        return errors.length ? { rows: [], errors } : { rows, errors };
    }

    /** Error lines for display: the first `limit`, then "and N more." (decision D6). */
    function formatCsvErrors(errors, limit = 50) {
        const lines = errors.slice(0, limit).map(error => {
            const message = error.message.charAt(0).toUpperCase() + error.message.slice(1);
            return error.row ? `Row ${error.row}: ${error.message}` : message;
        });
        if (errors.length > limit) lines.push(`and ${(errors.length - limit).toLocaleString('en-US')} more.`);
        return lines;
    }

    // Decision D4. Checked before the file is read.
    const CSV_MAX_BYTES = 2 * 1024 * 1024;

    /** Returns an error message, or null when the file may be read. */
    function checkCsvFile(file) {
        if (!file) return 'No file was chosen.';
        if (!/\.csv$/i.test(file.name || '')) return `${file.name} is not a .csv file.`;
        if (file.size > CSV_MAX_BYTES) return `${file.name} is larger than 2 MB.`;
        if (file.size === 0) return `${file.name} is empty.`;
        return null;
    }

    const api = { parseCsvTable, formatCsvErrors, checkCsvFile, tokenizeCsv, CSV_MAX_BYTES };
    Object.assign(root, api);
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
