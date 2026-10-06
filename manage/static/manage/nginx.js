/* nginx.js — NetSim Astra nginx page: app hostnames + read-only nginx.conf */
'use strict';

const el = id => document.getElementById(id);
const CSRF = () => document.querySelector('meta[name="csrf-token"]').content;

// Same rule as valid_hostname() in manage_server.py; the server checks again.
const HOST_RE = /^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$/;

let _busy = false;
let _currentHosts = [];
let _confirmCallback = null;

async function apiFetch(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'X-CSRF-Token': CSRF(), 'Content-Type': 'application/json', ...opts.headers },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok, status: res.status, data };
}

function banner(type, msg) {
  const b = el('result-banner');
  b.className = `banner ${type} visible`;
  b.textContent = msg;
}

function setBusy(on) {
  _busy = on;
  document.querySelectorAll('#btn-host-add, .btn-host-remove').forEach(b => {
    b.disabled = on;
  });
  el('btn-host-add').classList.toggle('loading', on);
  el('host-input').disabled = on;
}

function renderSteps(steps) {
  const list = el('step-list');
  list.replaceChildren(...(steps || []).map(step => {
    const li = document.createElement('li');
    li.className = 'step-item';
    const icon = document.createElement('span');
    icon.className = `step-icon ${step.success ? 'ok' : 'fail'}`;
    icon.textContent = step.success ? '✓' : '✗';
    const name = document.createElement('span');
    name.className = 'step-name';
    name.textContent = step.name;
    li.append(icon, name);
    if (step.message) {
      const msg = document.createElement('span');
      msg.className = 'step-message';
      msg.textContent = step.message;
      li.appendChild(msg);
    }
    return li;
  }));
  el('progress-panel').classList.toggle('visible', list.children.length > 0);
}

// ── Hostnames ─────────────────────────────────────────────────────────────────

// The page's data comes from one call (/manage is rate-limited by nginx), and
// an add or remove returns it fresh, so an edit costs a single request.
async function refreshPage() {
  const { ok, status, data } = await apiFetch('/manage/api/nginx/page');
  if (!ok) {
    const why = status === 503 ? 'too many requests — wait a minute and refresh' : `HTTP ${status}`;
    renderHosts({ message: data.error || `Could not load the page (${why})` });
    renderConf({ message: 'Could not load nginx.conf' });
    return;
  }
  renderPage(data);
}

function renderPage(state) {
  _currentHosts = state.current_hosts || [];
  renderHosts(state.hostnames || {});
  renderConf(state.conf || {});
}

function renderHosts(data) {
  const list = el('host-list');
  const blocks = el('host-blocks');
  if (data.state !== 'ok') {
    const li = document.createElement('li');
    li.className = 'log-loading-inline';
    li.textContent = data.message || 'Could not read the hostnames';
    list.replaceChildren(li);
    blocks.textContent = '';
    return;
  }
  const items = data.hostnames.map(name => {
    const li = document.createElement('li');
    li.className = 'host-item';
    const label = document.createElement('code');
    label.textContent = name;
    li.appendChild(label);
    if (_currentHosts.includes(name)) {
      const tag = document.createElement('span');
      tag.className = 'badge badge-muted';
      tag.textContent = 'this page';
      li.appendChild(tag);
    } else {
      const btn = document.createElement('button');
      btn.className = 'btn btn-secondary btn-sm btn-host-remove';
      btn.textContent = 'Remove';
      btn.dataset.name = name;
      btn.disabled = _busy;
      li.appendChild(btn);
    }
    return li;
  });
  // Catch-all or pattern names (e.g. "_", "~^www\.") are shown but edited by hand.
  (data.patterns || []).forEach(name => {
    const li = document.createElement('li');
    li.className = 'host-item';
    const label = document.createElement('code');
    label.textContent = name;
    const tag = document.createElement('span');
    tag.className = 'badge badge-muted';
    tag.textContent = 'pattern — edit by hand';
    li.append(label, tag);
    items.push(li);
  });
  list.replaceChildren(...items);
  blocks.textContent = 'Edits apply to: ' + data.blocks
    .map(b => `server block line ${b.line} (listen ${b.listen}, ${b.app ? 'app' : 'same names only'})`)
    .join('; ');
}

function openConfirm(title, bodyNodes, confirmLabel, cb) {
  el('modal-title').textContent = title;
  el('modal-body').replaceChildren(...bodyNodes);
  el('btn-modal-confirm').textContent = confirmLabel;
  _confirmCallback = cb;
  el('modal-overlay').classList.add('visible');
}

function closeModal() {
  el('modal-overlay').classList.remove('visible');
  _confirmCallback = null;
}

function para(...parts) {
  const p = document.createElement('p');
  parts.forEach(part => {
    if (typeof part === 'string') {
      p.appendChild(document.createTextNode(part));
    } else {
      const c = document.createElement('code');
      c.textContent = part.code;
      p.appendChild(c);
    }
  });
  return p;
}

function onAddClick() {
  if (_busy) return;
  const name = el('host-input').value.trim().toLowerCase();
  if (!HOST_RE.test(name)) {
    banner('error', `✗ Not a valid hostname: ${name || '(empty)'} — use e.g. customer.netsim-astra.com`);
    return;
  }
  openConfirm(
    'Add Hostname',
    [
      para('nginx will also serve the app on ', { code: name }, ' and reload.'),
      para('Check first that DNS for it points here and that Keycloak allows ',
           { code: `https://${name}/*` }, ' — otherwise sign-in on it fails.'),
    ],
    'Yes, Add',
    () => changeHost(name, 'add'),
  );
}

function onRemoveClick(name) {
  if (_busy) return;
  openConfirm(
    'Remove Hostname',
    [para('nginx will stop serving the app on ', { code: name }, ' and reload. Anyone using that address loses access.')],
    'Yes, Remove',
    () => changeHost(name, 'remove'),
  );
}

async function changeHost(name, action) {
  if (_busy) return;
  setBusy(true);
  el('result-banner').className = 'banner';
  try {
    const { ok, status, data } = await apiFetch('/manage/api/nginx/hostnames', {
      method: 'POST',
      body: JSON.stringify({ name, action }),
    });
    if (status === 409) {
      banner('warning', '⚠ A deploy or another nginx change is running — try again when it finishes.');
      return;
    }
    if (status === 503 && !data.steps) {
      banner('warning', '⚠ Too many requests to /manage — wait a minute, refresh, then try again.');
      return;
    }
    renderSteps(data.steps);
    if (data.page) renderPage(data.page);
    if (ok && data.status === 'success') {
      banner('success', `✓ ${data.message}`);
      if (action === 'add') el('host-input').value = '';
    } else {
      banner('error', `✗ ${data.message || data.error || 'Request failed'}`);
    }
  } catch (err) {
    banner('error', `✗ Request failed: ${err.message}`);
  } finally {
    setBusy(false);
  }
}

// ── nginx.conf view ───────────────────────────────────────────────────────────

function renderConf(data) {
  const pre = el('conf-text');
  if (data.message || typeof data.text !== 'string') {
    pre.classList.add('empty');
    pre.textContent = data.message || 'Could not read nginx.conf';
    el('conf-meta').textContent = data.conf_path || '—';
    return;
  }
  pre.classList.remove('empty');
  pre.textContent = data.text + (data.truncated ? '\n… (truncated)' : '');
  const when = data.modified ? new Date(data.modified).toLocaleString() : '';
  el('conf-meta').textContent = `${data.conf_path}${when ? ` · modified ${when}` : ''}`;
}

// ── Init ──────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', async () => {
  el('btn-host-add').addEventListener('click', onAddClick);
  el('host-input').addEventListener('keydown', e => { if (e.key === 'Enter') onAddClick(); });
  el('host-list').addEventListener('click', e => {
    const btn = e.target.closest('.btn-host-remove');
    if (btn) onRemoveClick(btn.dataset.name);
  });
  el('btn-conf-refresh').addEventListener('click', refreshPage);
  el('btn-modal-cancel').addEventListener('click', closeModal);
  el('btn-modal-confirm').addEventListener('click', () => {
    const cb = _confirmCallback;
    closeModal();
    if (cb) cb();
  });
  el('modal-overlay').addEventListener('click', e => {
    if (e.target === el('modal-overlay')) closeModal();
  });

  await refreshPage();
});
