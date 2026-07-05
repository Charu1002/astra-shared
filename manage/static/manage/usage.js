/* usage.js — NetSim Astra Usage Log Viewer */
'use strict';

const el = id => document.getElementById(id);

function esc(s) {
  const d = document.createElement('div');
  d.textContent = s == null ? '' : String(s);
  return d.innerHTML;
}

function currentRange() {
  return el('range-select').value || 'today';
}

// ── Rendering ─────────────────────────────────────────────────────────────────

function badge(text, cls) {
  const span = document.createElement('span');
  span.className = 'badge ' + (cls || 'badge-muted');
  span.textContent = text;
  return span;
}

function renderSummary(summary, meta) {
  const root = el('usage-summary');
  root.textContent = '';
  if (!summary) return;

  const tiles = [
    ['Total runs', summary.total_runs],
    ['Unique users', summary.unique_users],
  ];
  for (const [label, val] of tiles) {
    const t = document.createElement('div');
    t.className = 'usage-stat';
    t.innerHTML = `<span class="usage-stat-val">${esc(val)}</span><span class="usage-stat-label">${esc(label)}</span>`;
    root.appendChild(t);
  }

  const groups = [
    ['By analysis', summary.by_analysis_mode],
    ['By constellation', summary.by_constellation_type],
  ];
  for (const [label, obj] of groups) {
    const t = document.createElement('div');
    t.className = 'usage-stat usage-stat-group';
    const head = document.createElement('span');
    head.className = 'usage-stat-label';
    head.textContent = label;
    t.appendChild(head);
    const chips = document.createElement('div');
    chips.className = 'usage-chips';
    const entries = Object.entries(obj || {});
    if (!entries.length) {
      chips.appendChild(badge('—', 'badge-muted'));
    } else {
      for (const [k, v] of entries) chips.appendChild(badge(`${k}: ${v}`, 'badge-ok'));
    }
    t.appendChild(chips);
    root.appendChild(t);
  }

  const tz = meta && meta.tz ? ` · times shown in ${esc(meta.tz)}` : '';
  el('usage-note').innerHTML =
    (meta && meta.truncated
      ? `Showing newest ${esc(meta.rows)} of ${esc(meta.total)} runs (capped). Download for the full range.`
      : `Showing all ${esc(meta.total)} runs in range.`) + tz;
}

function detailsCell(jsonStr) {
  const td = document.createElement('td');
  td.className = 'usage-details';
  if (!jsonStr) { td.textContent = '—'; return td; }
  let obj;
  try { obj = JSON.parse(jsonStr); } catch (e) { td.textContent = jsonStr; return td; }
  for (const [k, v] of Object.entries(obj)) {
    const chip = document.createElement('span');
    chip.className = 'kv-chip';
    chip.textContent = `${k}: ${v}`;
    td.appendChild(chip);
  }
  return td;
}

function localTime(iso) {
  const d = new Date(iso);
  return isNaN(d.getTime()) ? iso : d.toLocaleString();
}

function renderRows(rows) {
  const tb = el('usage-tbody');
  tb.textContent = '';
  if (!rows.length) {
    tb.innerHTML = '<tr><td colspan="12" class="usage-empty">No runs in the selected range.</td></tr>';
    return;
  }
  for (const r of rows) {
    const tr = document.createElement('tr');

    const time = document.createElement('td');
    time.className = 'col-date';
    time.textContent = localTime(r.time);
    tr.appendChild(time);

    const rid = document.createElement('td');
    rid.className = 'col-hash';
    rid.textContent = r.run_id;
    tr.appendChild(rid);

    const user = document.createElement('td');
    user.className = 'col-author';
    user.textContent = r.user_name;
    tr.appendChild(user);

    const ct = document.createElement('td');
    ct.appendChild(badge(r.constellation_type || '—', 'badge-branch'));
    tr.appendChild(ct);

    const am = document.createElement('td');
    am.appendChild(badge(r.analysis_mode || '—', 'badge-ok'));
    tr.appendChild(am);

    for (const key of ['num_satellites_configured', 'num_planes', 'freq_ghz', 'eirp_dbw', 'bandwidth_mhz', 'rx_gain_dbi']) {
      const td = document.createElement('td');
      td.textContent = (r[key] === '' || r[key] == null) ? '—' : r[key];
      tr.appendChild(td);
    }

    tr.appendChild(detailsCell(r.details));
    tb.appendChild(tr);
  }
}

// ── Fetch ─────────────────────────────────────────────────────────────────────

let _fetching = false;

async function refresh() {
  if (_fetching) return;
  _fetching = true;
  const range = currentRange();
  el('btn-download').setAttribute('href', `/manage/api/usage?range=${encodeURIComponent(range)}&download=csv`);
  try {
    const res = await fetch(`/manage/api/usage?range=${encodeURIComponent(range)}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    el('usage-error').classList.remove('visible');
    renderSummary(data.summary, {
      tz: data.tz, truncated: data.truncated, total: data.total, rows: data.rows.length,
    });
    renderRows(data.rows);
    el('usage-updated').textContent = `Updated ${new Date().toLocaleTimeString()}`;
  } catch (err) {
    const banner = el('usage-error');
    banner.textContent = `Failed to load usage log: ${err.message}`;
    banner.classList.add('visible');
  } finally {
    _fetching = false;
  }
}

// ── Init ──────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  el('btn-refresh').addEventListener('click', refresh);
  el('range-select').addEventListener('change', refresh);
  refresh();
});
