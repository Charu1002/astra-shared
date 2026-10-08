const CSRF = document.querySelector('meta[name="csrf-token"]').content;
let rows = [], sortKey = 'days_since', sortDesc = true;

function fmtBytes(n) {
  if (!n) return '0 B';
  const u = ['B','KB','MB','GB','TB'];
  let i = 0, v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return v.toFixed(i === 0 ? 0 : 1) + ' ' + u[i];
}

function fmtDate(iso) { return iso ? iso.replace('T', ' ').replace('Z', '') : '—'; }

// Every value on this page comes from user accounts -- usernames and emails
// are IdP claims a user may be able to edit -- so rows are built with DOM
// nodes and textContent only, never by concatenating HTML. That includes the
// buttons: their handlers are closures, not onclick attributes (an attribute
// is HTML-decoded before it runs, so escaping quotes inside it is not enough).
function node(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text !== undefined && text !== null) e.textContent = String(text);
  return e;
}

function idleCell(d) {
  if (d === null || d === undefined) return node('span', 'sub', 'unknown');
  const days = Number(d);
  return node('span', days >= 180 ? 'dormant-bad' : days >= 90 ? 'dormant-warn' : '', days);
}

function td(className, ...children) {
  const cell = node('td', className);
  children.forEach(c => cell.appendChild(typeof c === 'string' ? document.createTextNode(c) : c));
  return cell;
}

function userRow(r) {
  const who = td('');
  who.appendChild(r.username ? document.createTextNode(String(r.username)) : node('em', '', 'unknown'));
  if (r.orphaned) who.appendChild(node('span', 'orphan-tag', 'no record'));
  if (r.email) who.appendChild(node('div', 'sub', r.email));
  who.appendChild(node('div', 'sub', r.sub));

  const exportBtn = node('button', 'btn btn-secondary btn-sm', 'Export');
  exportBtn.addEventListener('click', () => exportUser(r.sub));
  const deleteBtn = node('button', 'btn btn-danger btn-sm', 'Delete');
  deleteBtn.addEventListener('click', () => deleteUser(r.sub, r.username || ''));
  const actions = node('div', 'row-actions');
  actions.appendChild(exportBtn);
  actions.appendChild(deleteBtn);

  const tr = node('tr');
  [
    who,
    td('', fmtDate(r.last_activity)),
    td('num', idleCell(r.days_since)),
    td('num', String(Number(r.login_count) || 0)),
    td('num', String(Number(r.projects) || 0)),
    td('num', fmtBytes(r.bytes)),
    td('', actions),
  ].forEach(cell => tr.appendChild(cell));
  return tr;
}

function render() {
  const onlyDormant = document.getElementById('only-dormant').checked;
  let view = rows.slice();
  if (onlyDormant) view = view.filter(r => r.days_since !== null && r.days_since >= 90);

  view.sort((a, b) => {
    let x = a[sortKey], y = b[sortKey];
    if (x === null || x === undefined) x = sortDesc ? -1 : Infinity;
    if (y === null || y === undefined) y = sortDesc ? -1 : Infinity;
    if (typeof x === 'string') return sortDesc ? y.localeCompare(x) : x.localeCompare(y);
    return sortDesc ? y - x : x - y;
  });

  const body = document.getElementById('users-body');
  body.replaceChildren(...view.map(userRow));
  if (!view.length) {
    const empty = node('td', '', 'No user data folders found.');
    empty.colSpan = 7;
    const tr = node('tr');
    tr.appendChild(empty);
    body.appendChild(tr);
  }

  const bytes = view.reduce((s, r) => s + r.bytes, 0);
  document.getElementById('totals').textContent =
    view.length + ' user' + (view.length === 1 ? '' : 's') + ' · ' + fmtBytes(bytes) + ' total';
}

async function load() {
  document.getElementById('totals').textContent = 'Loading…';
  const res = await fetch('/manage/api/users');
  if (!res.ok) { document.getElementById('totals').textContent = 'Failed to load users.'; return; }
  rows = (await res.json()).users;
  render();
}

function exportUser(sub) { window.location = '/manage/api/users/' + encodeURIComponent(sub) + '/export'; }

async function deleteUser(sub, username) {
  const who = username ? username + ' (' + sub + ')' : sub;
  // The id must be typed back: this is irreversible and there is no backup.
  const typed = prompt(
    'Permanently delete all stored data for ' + who + '?\n\n' +
    'This cannot be undone and there is no backup to restore from.\n' +
    'The account itself is not removed.\n\n' +
    'Type the user id to confirm:\n' + sub
  );
  if (typed === null) return;

  const res = await fetch('/manage/api/users/' + encodeURIComponent(sub) + '/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': CSRF },
    body: JSON.stringify({ confirm: typed.trim(), username: username || '' })
  });
  const body = await res.json();
  if (!res.ok) { alert(body.error || 'Deletion failed.'); return; }
  alert('Deleted ' + body.deleted.files + ' file(s), ' + fmtBytes(body.deleted.bytes) + '.');
  load();
}

document.getElementById('btn-refresh').addEventListener('click', load);
document.getElementById('only-dormant').addEventListener('change', render);
document.querySelectorAll('th[data-sort]').forEach(th => {
  th.addEventListener('click', () => {
    const key = th.dataset.sort;
    if (key === sortKey) { sortDesc = !sortDesc; } else { sortKey = key; sortDesc = true; }
    render();
  });
});
load();
