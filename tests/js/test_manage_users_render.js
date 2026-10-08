#!/usr/bin/env node

// /manage/users renders user accounts whose usernames and emails are IdP
// claims a user may be able to edit. Run the page's real script against a DOM
// double and feed it hostile values: they must only ever become text, never
// markup or script, and the row buttons must pass the raw values through.
const fs = require('fs');
const assert = require('assert');

const page = fs.readFileSync('manage/templates/manage/users.html', 'utf8');
const script = page.slice(page.indexOf('<script>') + '<script>'.length, page.indexOf('</script>'));

class Text {
    constructor(text) { this.nodeType = 3; this.textContent = String(text); }
}
class Element {
    constructor(tag) {
        this.tagName = tag.toUpperCase();
        this.children = [];
        this.className = '';
        this.listeners = {};
        this._text = '';
    }
    appendChild(child) { this.children.push(child); return child; }
    replaceChildren(...nodes) { this.children = nodes; }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    click() { (this.listeners.click || []).forEach(fn => fn()); }
    set textContent(v) { this.children = []; this._text = String(v); }
    get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
    set innerHTML(_v) { throw new Error(`innerHTML assigned on <${this.tagName.toLowerCase()}>`); }
    set onclick(_v) { throw new Error('onclick handler assigned'); }
}

function walk(n, fn) { fn(n); (n.children || []).forEach(c => walk(c, fn)); }

const EVIL_NAME = '<img src=x onerror="alert(1)">';
const EVIL_EMAIL = '<script>alert(2)</script>@example.com';
const EVIL_SUB = 'sub-&quot;);alert(3);//';
const users = [
    { sub: EVIL_SUB, username: EVIL_NAME, email: EVIL_EMAIL, days_since: 200, login_count: 3,
      projects: 2, bytes: 1024, last_activity: '2026-10-01T00:00:00Z', orphaned: false },
    { sub: 'sub-orphan', username: '', email: '', days_since: null, login_count: 0,
      projects: 0, bytes: 0, last_activity: null, orphaned: true },
];

const elements = {
    'users-body': new Element('tbody'),
    'totals': new Element('div'),
    'only-dormant': Object.assign(new Element('input'), { checked: false }),
    'btn-refresh': new Element('button'),
};
const document = {
    getElementById: id => elements[id],
    querySelector: () => ({ content: 'csrf' }),
    querySelectorAll: () => [],
    createElement: tag => new Element(tag),
    createTextNode: text => new Text(text),
};
const calls = [];
const window = {};
Object.defineProperty(window, 'location', { set(v) { calls.push(['export', v]); } });
const sandbox = {
    document,
    window,
    fetch: async (url, opts) => {
        calls.push(['fetch', url, opts && opts.body]);
        return { ok: true, json: async () => (url === '/manage/api/users' ? { users } : { deleted: { files: 0, bytes: 0 } }) };
    },
    prompt: () => { calls.push(['prompt']); return EVIL_SUB; },
    alert: () => {},
};

(async () => {
    new Function(...Object.keys(sandbox), script)(...Object.values(sandbox));
    await new Promise(r => setTimeout(r, 0));

    const body = elements['users-body'];
    assert.strictEqual(body.children.length, 2, 'one row per user');

    // Hostile values appear verbatim as text...
    const text = body.textContent;
    for (const v of [EVIL_NAME, EVIL_EMAIL, EVIL_SUB]) assert(text.includes(v), `missing text ${v}`);
    // ...and only ever as text: no element the page did not create itself.
    const tags = new Set();
    walk(body, n => { if (n.tagName) tags.add(n.tagName); });
    assert.deepStrictEqual([...tags].sort(), ['BUTTON', 'DIV', 'EM', 'SPAN', 'TBODY', 'TD', 'TR'].sort());

    // The buttons pass the raw values, unescaped and unbroken.
    const buttons = [];
    walk(body.children[0], n => { if (n.tagName === 'BUTTON') buttons.push(n); });
    assert.deepStrictEqual(buttons.map(b => b.textContent), ['Export', 'Delete']);
    buttons[0].click();
    assert.deepStrictEqual(calls.find(c => c[0] === 'export'),
        ['export', '/manage/api/users/' + encodeURIComponent(EVIL_SUB) + '/export']);
    buttons[1].click();
    await new Promise(r => setTimeout(r, 0));
    const del = calls.find(c => c[0] === 'fetch' && c[1].endsWith('/delete'));
    assert(del, 'delete request sent');
    assert.strictEqual(del[1], '/manage/api/users/' + encodeURIComponent(EVIL_SUB) + '/delete');
    assert.deepStrictEqual(JSON.parse(del[2]), { confirm: EVIL_SUB, username: EVIL_NAME });

    // Orphan row: placeholder and tag, no stray values.
    const orphan = body.children[1].textContent;
    assert(orphan.includes('unknown') && orphan.includes('no record') && orphan.includes('sub-orphan'));

    // Empty list renders the placeholder row.
    elements['only-dormant'].checked = true;
    users.length = 0;
    elements['btn-refresh'].click();
    await new Promise(r => setTimeout(r, 0));
    assert.strictEqual(body.textContent, 'No user data folders found.');

    console.log('manage users render: hostile values rendered as text only');
})().catch(err => { console.error(err); process.exit(1); });
