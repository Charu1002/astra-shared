/* logs.js — NetSim Astra Service Log Viewer */
'use strict';

const el = id => document.getElementById(id);

const AUTO_REFRESH_MS = 5000;
let _autoTimer = null;
let _fetching = false;

// ── Rendering ─────────────────────────────────────────────────────────────────

function stateBadgeClass(state) {
  if (state === 'RUNNING') return 'badge badge-ok';
  if (state === 'STOPPED') return 'badge badge-stopped';
  if (state === 'N/A' || state === 'UNKNOWN') return 'badge badge-muted';
  return 'badge badge-behind'; // transitional states: START_PENDING, STOP_PENDING…
}

function buildPane(streamName, stream) {
  const pane = document.createElement('div');
  pane.className = 'log-pane';

  const title = document.createElement('div');
  title.className = 'log-pane-title';
  const left = document.createElement('span');
  left.textContent = streamName;
  title.appendChild(left);
  if (stream.file) {
    const right = document.createElement('span');
    right.className = 'log-pane-file';
    right.title = stream.file;
    right.textContent = stream.file;
    title.appendChild(right);
  }
  pane.appendChild(title);

  const pre = document.createElement('pre');
  if (stream.error) {
    pre.classList.add('empty');
    pre.textContent = stream.error;
  } else if (!stream.lines.length) {
    pre.classList.add('empty');
    pre.textContent = '(empty)';
  } else {
    pre.textContent = stream.lines.join('\n');
  }
  pane.appendChild(pre);
  return pane;
}

function render(data) {
  const root = el('services');
  root.textContent = '';

  for (const svc of data.services) {
    const card = document.createElement('div');
    card.className = 'card';

    const head = document.createElement('div');
    head.className = 'service-head';

    const name = document.createElement('span');
    name.className = 'service-name';
    name.textContent = svc.label;
    head.appendChild(name);

    if (svc.service_name) {
      const svcName = document.createElement('span');
      svcName.className = 'service-file';
      svcName.textContent = svc.service_name;
      head.appendChild(svcName);
    }

    const badge = document.createElement('span');
    badge.className = stateBadgeClass(svc.service_state);
    badge.textContent = svc.service_state;
    head.appendChild(badge);

    card.appendChild(head);

    const panes = document.createElement('div');
    panes.className = 'log-panes';
    panes.appendChild(buildPane('stdout', svc.stdout));
    panes.appendChild(buildPane('stderr', svc.stderr));
    card.appendChild(panes);

    root.appendChild(card);
  }

  // Show the newest lines (bottom of each pane)
  root.querySelectorAll('.log-pane pre').forEach(p => { p.scrollTop = p.scrollHeight; });
}

// ── Fetch ─────────────────────────────────────────────────────────────────────

async function refreshLogs() {
  if (_fetching) return;
  _fetching = true;
  try {
    const lines = el('lines-select').value;
    const res = await fetch(`/manage/api/service-logs?lines=${encodeURIComponent(lines)}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    el('logs-error').classList.remove('visible');
    render(data);
    el('logs-updated').textContent = `Updated ${new Date().toLocaleTimeString()}`;
  } catch (err) {
    const banner = el('logs-error');
    banner.textContent = `Failed to load logs: ${err.message}`;
    banner.classList.add('visible');
  } finally {
    _fetching = false;
  }
}

// ── Auto-refresh ──────────────────────────────────────────────────────────────

function setAutoRefresh(on) {
  if (_autoTimer) { clearInterval(_autoTimer); _autoTimer = null; }
  if (on) _autoTimer = setInterval(refreshLogs, AUTO_REFRESH_MS);
}

// ── Init ──────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  el('btn-refresh').addEventListener('click', refreshLogs);
  el('lines-select').addEventListener('change', refreshLogs);
  el('chk-auto').addEventListener('change', e => setAutoRefresh(e.target.checked));
  refreshLogs();
  setAutoRefresh(el('chk-auto').checked);
});
