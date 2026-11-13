#!/usr/bin/env node

// Keep the two read-only reference tables on the same reusable visual
// component. This source contract intentionally checks the production markup
// and CSS without requiring a browser runtime.
const assert = require('assert');
const fs = require('fs');

const html = fs.readFileSync('templates/form.html', 'utf8');
const css = fs.readFileSync('static/css/form.css', 'utf8');
const baseCss = fs.readFileSync('static/css/base.css', 'utf8');

assert.match(
    html,
    /<details id="mcs-table-details" class="reference-table-panel">/,
    'SE-to-MCS details must use the shared reference-table panel'
);
assert.match(
    html,
    /<div class="reference-table-scroll">\s*<table class="reference-table reference-table--wide" id="mcs-selection-table">/,
    'SE-to-MCS table must preserve its ID inside the shared scroll wrapper'
);
assert.match(
    html,
    /<details id="clutter-routing-details" class="reference-table-panel">/,
    'Clutter Class Routing details must use the shared reference-table panel'
);
assert.match(
    html,
    /<div class="reference-table-scroll">\s*<table class="reference-table">\s*<thead><tr><th>Land Cover Class</,
    'Clutter Class Routing must use the shared table inside the shared scroll wrapper'
);

for (const selector of [
    '.reference-table-panel',
    '.reference-table-panel summary',
    '.reference-table-scroll',
    '.reference-table',
    '.reference-table th',
    '.reference-table td',
    '.reference-table-panel summary:focus-visible',
]) {
    assert.ok(css.includes(selector), `missing shared CSS rule for ${selector}`);
}

assert.match(css, /\.reference-table-panel[\s\S]*var\(--color-/, 'panel must use theme variables');
assert.match(css, /\.reference-table-scroll[\s\S]*overflow-x:\s*auto/, 'narrow layouts must scroll horizontally');
assert.match(
    css,
    /#mcs-table-details\s*\{\s*margin-top:\s*12px;/,
    'SE-to-MCS panel must keep the same top spacing as the routing panel'
);

for (const obsoleteSelector of ['#clutter-values-section', '.clutter-reset-btn', '.clutter-table']) {
    assert.ok(!css.includes(obsoleteSelector), `${obsoleteSelector} must not leave dead table CSS behind`);
}
assert.ok(!baseCss.includes('--clutter-'), 'unused clutter-specific theme variables must be removed');

console.log('reference table consistency contract passed');
