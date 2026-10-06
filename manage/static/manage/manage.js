/* manage.js — NetSim Astra Management Dashboard */
'use strict';

// ── CSRF ──────────────────────────────────────────────────────────────────────
const CSRF = () => document.querySelector('meta[name="csrf-token"]').content;

// ── State ─────────────────────────────────────────────────────────────────────
let _deploying = false;
let _currentHead = '';
let _lastGoodHash = null;
let _confirmCallback = null;
let _configuredBranch = '';
let _offBranch = [];   // repos on a named branch other than the configured one

// ── DOM helpers ───────────────────────────────────────────────────────────────
const el  = id => document.getElementById(id);

// Body shared by pull / restart / rollback: the "Clear service logs" option.
const actionBody = (extra = {}) => JSON.stringify({
  clear_logs: el('opt-clear-logs') ? el('opt-clear-logs').checked : true,
  ...extra,
});
const show = id => el(id).classList.add('visible');
const hide = id => el(id).classList.remove('visible');

function setDeploying(on) {
  _deploying = on;
  ['btn-pull', 'btn-restart', 'btn-rollback-lkg', 'btn-nginx-timeout'].forEach(id => {
    const b = el(id);
    if (!b) return;
    b.disabled = on;
    b.classList.toggle('loading', on);
  });
  document.querySelectorAll('.btn-rollback-row').forEach(b => { b.disabled = on; });
  if (el('opt-branch')) el('opt-branch').disabled = on;
}

// ── Branch field ──────────────────────────────────────────────────────────────
// Same name as the configured branch: pull it. Any other name: every repo is
// switched to it, then pulled (the server checks it exists on origin first).
const BRANCH_RE = /^[A-Za-z0-9][A-Za-z0-9._\/-]{0,99}$/;
const branchValue = () => (el('opt-branch') ? el('opt-branch').value.trim() : _configuredBranch);

function updatePullLabel() {
  const b = branchValue();
  el('btn-pull-label').textContent =
    !b || b === _configuredBranch ? `Pull Latest from ${_configuredBranch}` : `Switch to ${b} & Pull`;
}

async function refreshBranches() {
  const { ok, data } = await apiFetch('/manage/api/branches');
  if (!ok) return;
  const list = el('branch-list');
  list.replaceChildren(...(data.branches || []).map(name => {
    const o = document.createElement('option');
    o.value = name;
    return o;
  }));
}

function onPullClick() {
  if (_deploying) return;
  const b = branchValue();
  if (!b || !BRANCH_RE.test(b) || b.includes('..') || b.endsWith('.lock')) {
    renderBannerOnly('error', `✗ Not a valid branch name: ${b || '(empty)'}`);
    return;
  }
  if (b === _configuredBranch) {
    if (!_offBranch.length) {
      pullLatest(null);
      return;
    }
    const rows = _offBranch
      .map(r => `<li><code>${esc(r.repo)}</code> is on <code>${esc(r.branch)}</code></li>`)
      .join('');
    openConfirmModal(
      'Confirm Branch Switch',
      `These repos are not on <code>${esc(_configuredBranch)}</code>:
       <ul>${rows}</ul>
       Pull Latest will switch them to <code>${esc(_configuredBranch)}</code>, then pull,
       and restart the services.`,
      `Yes, Switch to ${_configuredBranch}`,
      () => pullLatest(null),
    );
    return;
  }
  openConfirmModal(
    'Confirm Branch Switch',
    `Every repo will be switched from <code>${esc(_configuredBranch)}</code> to
     <code>${esc(b)}</code> and pulled, then the services restart.
     <br><br>
     All customers on this server move to <code>${esc(b)}</code>. If the health check
     fails, the previous version is restored automatically and the branch is not changed.`,
    `Yes, Switch to ${b}`,
    () => pullLatest(b),
  );
}

// ── Fetch wrapper ─────────────────────────────────────────────────────────────
async function apiFetch(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'X-CSRF-Token': CSRF(), 'Content-Type': 'application/json', ...opts.headers },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok, status: res.status, data };
}

// ── Status refresh ─────────────────────────────────────────────────────────────
async function refreshStatus() {
  const { ok, data } = await apiFetch('/manage/api/status');
  if (!ok) return;

  _currentHead = data.commit_hash || '';

  // Branch badge
  el('status-branch').textContent = data.branch || '—';

  // Configured branch: after a successful switch the field shows the new one.
  if (data.target_branch && data.target_branch !== _configuredBranch) {
    _configuredBranch = data.target_branch;
    if (el('opt-branch')) el('opt-branch').value = _configuredBranch;
  }
  _offBranch = Array.isArray(data.off_branch) ? data.off_branch : [];
  updatePullLabel();

  // State badge
  const badgeEl = el('status-badge');
  badgeEl.className = 'badge';
  if (data.is_dirty) {
    badgeEl.classList.add('badge-dirty');
    badgeEl.textContent = 'Uncommitted changes';
  } else if (data.commits_behind > 0) {
    badgeEl.classList.add('badge-behind');
    badgeEl.textContent = `${data.commits_behind} commit${data.commits_behind !== 1 ? 's' : ''} behind`;
  } else {
    badgeEl.classList.add('badge-ok');
    badgeEl.textContent = 'Up to date';
  }

  // Commit detail
  el('status-hash').textContent    = (data.short_hash || '').slice(0, 8);
  el('status-msg').textContent     = data.commit_msg  || '';
  el('status-author').textContent  = data.author      || '';
  el('status-date').textContent    = data.date        ? data.date.slice(0, 16) : '';
}

// ── Log refresh ───────────────────────────────────────────────────────────────
async function refreshLog() {
  const { ok, data } = await apiFetch('/manage/api/log');
  if (!ok || !Array.isArray(data)) return;

  const tbody = el('log-tbody');
  tbody.innerHTML = '';

  data.forEach(entry => {
    const isHead = entry.hash === _currentHead;
    const tr = document.createElement('tr');
    if (isHead) tr.className = 'current-row';

    tr.innerHTML = `
      <td class="col-hash">${esc(entry.short_hash)}</td>
      <td class="col-subject" title="${esc(entry.subject)}">${esc(entry.subject)}</td>
      <td class="col-author">${esc(entry.author)}</td>
      <td class="col-date">${esc((entry.date || '').slice(0, 16))}</td>
      <td class="col-action">
        <button class="btn btn-secondary btn-sm btn-rollback-row"
                data-hash="${esc(entry.hash)}"
                data-short-hash="${esc(entry.short_hash)}"
                data-subject="${esc(entry.subject)}"
                ${isHead ? 'disabled title="Already at this commit"' : ''}>
          Rollback
        </button>
      </td>`;
    tbody.appendChild(tr);
  });

  if (_deploying) {
    document.querySelectorAll('.btn-rollback-row').forEach(b => { b.disabled = true; });
  }
}

// ── Last-Good refresh ─────────────────────────────────────────────────────────
async function refreshLastGood() {
  const { ok, data } = await apiFetch('/manage/api/last_good');
  if (!ok) return;

  _lastGoodHash = data.commit_hash || null;

  const panel = el('lkg-panel');
  if (!_lastGoodHash) {
    panel.classList.add('hidden');
    return;
  }

  panel.classList.remove('hidden');
  el('lkg-hash').textContent = (data.short_hash || _lastGoodHash.slice(0, 8));
  el('lkg-msg').textContent  = data.commit_msg  || '';
  el('lkg-ts').textContent   = data.ts          ? data.ts.replace('T', ' ').slice(0, 19) + ' UTC' : '';
  el('lkg-user').textContent = data.user        || '';
}

// ── Render deploy result ──────────────────────────────────────────────────────
function renderResult(result) {
  // Steps
  const stepList = el('step-list');
  stepList.innerHTML = '';
  (result.steps || []).forEach(step => {
    const li = document.createElement('li');
    li.className = 'step-item';

    const iconClass = step.success ? 'ok' : 'fail';
    const iconChar  = step.success ? '✓' : '✗';
    li.innerHTML = `
      <span class="step-icon ${iconClass}">${iconChar}</span>
      <span class="step-name">${esc(step.name)}</span>
      <span class="step-message" title="${esc(step.message)}">${esc(step.message)}</span>`;
    stepList.appendChild(li);
  });
  show('progress-panel');

  // Commit summary
  const from = (result.from_commit || '').slice(0, 8);
  const to   = (result.to_commit   || '').slice(0, 8);
  if (from || to) {
    el('commit-summary').textContent = `${from} → ${to}`;
    show('git-output');
  }

  // Banner
  const banner = el('result-banner');
  banner.className = 'banner';
  banner.classList.add('visible');

  if (result.status === 'success') {
    banner.classList.add('success');
    banner.textContent = result.message
      ? `✓ ${result.message}`
      : `✓ Deployed successfully  (${from} → ${to})`;
  } else if (result.status === 'warning') {
    banner.classList.add('warning');
    banner.textContent = `⚠ ${result.message || 'Deploy completed with auto-rollback.'}`;
  } else if (result.status === 'critical') {
    banner.classList.add('critical');
    banner.textContent = `✗ ${result.message || 'Critical failure — manual intervention required.'}`;
  } else {
    banner.classList.add('error');
    banner.textContent = `✗ Deploy failed. Check steps above.`;
  }
}

// ── Show in-progress steps ────────────────────────────────────────────────────
function renderPending(label) {
  el('step-list').innerHTML = `
    <li class="step-item">
      <span class="step-icon running">
        <svg width="10" height="10" viewBox="0 0 10 10">
          <circle cx="5" cy="5" r="4" fill="none" stroke="currentColor" stroke-width="1.5"
                  stroke-dasharray="6 14" stroke-linecap="round">
            <animateTransform attributeName="transform" type="rotate" from="0 5 5" to="360 5 5" dur=".7s" repeatCount="indefinite"/>
          </circle>
        </svg>
      </span>
      <span class="step-name">${esc(label)}</span>
    </li>`;
  show('progress-panel');
  hide('result-banner');
  hide('git-output');
}

// ── Pull Latest ───────────────────────────────────────────────────────────────
// branch: null to pull the configured branch, or the name to switch to.
// expected_branch lets the server refuse if another admin changed the branch
// after this page loaded, rather than this page switching it back unasked.
async function pullLatest(branch) {
  if (_deploying) return;
  setDeploying(true);
  renderPending('Connecting to server…');

  try {
    const extra = { expected_branch: _configuredBranch };
    if (branch) extra.branch = branch;
    const { ok, status, data } = await apiFetch('/manage/api/pull', { method: 'POST', body: actionBody(extra) });
    if (status === 412) {
      await refreshStatus();
      renderBannerOnly('warning', `⚠ ${data.error || 'The configured branch changed. Reload the page.'}`);
      return;
    }
    if (status === 409) {
      // Another deploy is running (possibly a previous request that timed out in the browser
      // but is still executing on the server). Poll until the lock clears, then refresh.
      renderPending('Deploy already in progress — waiting for it to finish…');
      await _waitForLockRelease();
      await Promise.all([refreshStatus(), refreshLog(), refreshLastGood()]);
      renderBannerOnly('warning', 'A deploy was already running. Page refreshed — check status above.');
      return;
    }
    if (!ok && !data.steps) {
      // Non-JSON response (e.g. nginx 504 gateway timeout): the deploy is still running
      // on the server. Wait for the lock to clear, then refresh status.
      if (status === 504 || status === 502 || status === 0) {
        renderPending('Server is still deploying (gateway timeout) — waiting…');
        await _waitForLockRelease();
        await Promise.all([refreshStatus(), refreshLog(), refreshLastGood()]);
        renderBannerOnly('warning', 'Deploy timed out in browser but may have completed on the server. Check status above.');
      } else {
        renderBannerOnly('error', `✗ Server error: ${data.error || 'Unknown error'}`);
      }
      return;
    }
    renderResult(data);
    await Promise.all([refreshStatus(), refreshLog(), refreshLastGood()]);
  } catch (err) {
    renderBannerOnly('error', `✗ Request failed: ${err.message}`);
  } finally {
    setDeploying(false);
  }
}

async function _waitForLockRelease(maxWaitMs = 300000, pollMs = 5000) {
  const deadline = Date.now() + maxWaitMs;
  while (Date.now() < deadline) {
    await new Promise(r => setTimeout(r, pollMs));
    try {
      const { ok, data } = await apiFetch('/manage/api/lock-status');
      if (ok && !data.locked) return;
    } catch (_) { /* ignore, keep polling */ }
  }
}

// ── Rollback to Last Good (one click) ─────────────────────────────────────────
async function rollbackToLastGood() {
  if (_deploying || !_lastGoodHash) return;
  const lkgMsg = el('lkg-msg').textContent;
  confirmRollback(_lastGoodHash, _lastGoodHash.slice(0, 8), lkgMsg);
}

// ── Confirmation modal (shared by rollback and restart) ───────────────────────
function openConfirmModal(title, bodyHTML, confirmLabel, cb) {
  el('modal-title').textContent       = title;
  el('modal-body').innerHTML          = bodyHTML;
  el('btn-modal-confirm').textContent = confirmLabel;
  _confirmCallback = cb;
  el('modal-overlay').classList.add('visible');
}

// ── Rollback to specific hash ─────────────────────────────────────────────────
function confirmRollback(hash, shortHash, subject) {
  if (_deploying) return;
  openConfirmModal(
    'Confirm Rollback',
    `Roll back to commit <code>${esc(shortHash)}</code>:<br>
     <em>${esc(subject)}</em>
     <br><br>
     The service will be stopped, the commit checked out, the service restarted, and a health
     check will run. Auto-rollback is triggered automatically if the health check fails.`,
    'Yes, Roll Back',
    () => doRollback(hash),
  );
}

// ── Restart services (no git pull) ────────────────────────────────────────────
function confirmRestart() {
  if (_deploying) return;
  openConfirmModal(
    'Confirm Restart',
    `All managed services (UI + engines) will be stopped and started again at the
     <strong>current</strong> code version — no git pull is performed.
     <br><br>
     Users will see a brief outage while the services come back up.`,
    'Yes, Restart',
    doRestart,
  );
}

async function doRestart() {
  if (_deploying) return;
  setDeploying(true);
  renderPending('Restarting services…');

  try {
    const { ok, status, data } = await apiFetch('/manage/api/restart', { method: 'POST', body: actionBody() });
    if (status === 409) {
      renderBannerOnly('error', '✗ Another deploy is already in progress. Try again shortly.');
      return;
    }
    if (!ok && !data.steps) {
      renderBannerOnly('error', `✗ Server error: ${data.error || 'Unknown error'}`);
      return;
    }
    renderResult(data);
    await refreshStatus();
  } catch (err) {
    renderBannerOnly('error', `✗ Request failed: ${err.message}`);
  } finally {
    setDeploying(false);
  }
}

// ── nginx app timeout ─────────────────────────────────────────────────────────
async function refreshNginx() {
  const badge = el('nginx-badge');
  const detail = el('nginx-detail');
  const btn = el('btn-nginx-timeout');
  if (!badge) return;
  const { ok, data } = await apiFetch('/manage/api/nginx');
  badge.className = 'badge';
  btn.classList.add('hidden');
  if (!ok) {
    badge.classList.add('badge-muted');
    badge.textContent = 'Unknown';
    detail.textContent = data.error || 'Could not read the nginx status';
    return;
  }
  detail.textContent = data.message || '';
  detail.title = data.conf_path || '';
  if (data.state === 'ok') {
    badge.classList.add('badge-ok');
    badge.textContent = `App timeout ≥ ${data.target_s}s`;
  } else if (data.state === 'needs_fix') {
    badge.classList.add('badge-behind');
    badge.textContent = `App timeout below ${data.target_s}s`;
    btn.classList.remove('hidden');
  } else {
    badge.classList.add('badge-stopped');
    badge.textContent = 'Cannot check';
  }
}

function confirmNginxTimeout() {
  if (_deploying) return;
  openConfirmModal(
    'Set nginx app timeout',
    `nginx.conf will be backed up, <code>proxy_read_timeout 300s</code> set on the
     location that forwards to the app, the result checked with <code>nginx -t</code>,
     and nginx reloaded. Nothing else in the file changes.
     <br><br>
     A reload does not drop connections and the services are not restarted. If the
     check or the reload fails, the original file is put back.`,
    'Yes, Set Timeout',
    doNginxTimeout,
  );
}

async function doNginxTimeout() {
  if (_deploying) return;
  setDeploying(true);
  renderPending('Updating nginx…');
  try {
    const { ok, status, data } = await apiFetch('/manage/api/nginx/fix-timeout', { method: 'POST' });
    if (status === 409) {
      renderBannerOnly('error', '✗ Another deploy is already in progress. Try again shortly.');
      return;
    }
    if (!ok && !data.steps) {
      renderBannerOnly('error', `✗ Server error: ${data.error || 'Unknown error'}`);
      return;
    }
    renderResult(data);
    if (data.status !== 'success') el('result-banner').textContent = `✗ ${data.message || 'nginx update failed'}`;
  } catch (err) {
    renderBannerOnly('error', `✗ Request failed: ${err.message}`);
  } finally {
    setDeploying(false);
    await refreshNginx();
  }
}

function closeModal() {
  el('modal-overlay').classList.remove('visible');
  _confirmCallback = null;
}

function confirmOk() {
  const callback = _confirmCallback;
  closeModal();
  if (callback) callback();
}

async function doRollback(hash) {
  if (_deploying) return;
  setDeploying(true);
  renderPending('Initiating rollback…');

  try {
    const body = actionBody({ commit: hash });
    const { ok, status, data } = await apiFetch('/manage/api/rollback', { method: 'POST', body });
    if (status === 409) {
      renderBannerOnly('error', '✗ Another deploy is already in progress. Try again shortly.');
      return;
    }
    if (status === 400) {
      renderBannerOnly('error', `✗ ${data.error || 'Invalid commit hash.'}`);
      return;
    }
    renderResult(data);
    await Promise.all([refreshStatus(), refreshLog(), refreshLastGood()]);
  } catch (err) {
    renderBannerOnly('error', `✗ Request failed: ${err.message}`);
  } finally {
    setDeploying(false);
  }
}

// ── Helpers ───────────────────────────────────────────────────────────────────
function renderBannerOnly(type, msg) {
  el('step-list').innerHTML = '';
  hide('progress-panel');
  const banner = el('result-banner');
  banner.className = `banner ${type} visible`;
  banner.textContent = msg;
}

function esc(s) {
  return String(s || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

// ── Init ──────────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', async () => {
  // Static button bindings (no inline onclick — required for CSP)
  _configuredBranch = el('opt-branch').dataset.configured || '';
  el('btn-pull').addEventListener('click', onPullClick);
  el('opt-branch').addEventListener('input', updatePullLabel);
  el('btn-restart').addEventListener('click', confirmRestart);
  el('btn-nginx-timeout').addEventListener('click', confirmNginxTimeout);
  el('btn-rollback-lkg').addEventListener('click', rollbackToLastGood);
  el('btn-modal-cancel').addEventListener('click', closeModal);
  el('btn-modal-confirm').addEventListener('click', confirmOk);

  // Close modal on overlay background click
  el('modal-overlay').addEventListener('click', e => {
    if (e.target === el('modal-overlay')) closeModal();
  });

  // Event delegation for dynamically-created rollback buttons in the log table
  el('log-tbody').addEventListener('click', e => {
    const btn = e.target.closest('.btn-rollback-row');
    if (!btn) return;
    confirmRollback(btn.dataset.hash, btn.dataset.shortHash, btn.dataset.subject);
  });

  // Load all panels
  await refreshStatus();
  await Promise.all([refreshLog(), refreshLastGood(), refreshNginx(), refreshBranches()]);
});
