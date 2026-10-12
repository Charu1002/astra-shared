/**
 * Loading Progress - Polls for progress updates and redirects when complete
 * Extracted from satellite_planner.py view_loading/globe_loading
 */

const LoadingProgress = {
    targetUrl: null,
    progressEndpoint: null,
    lastMsgCount: 0,
    _retryCancelling: false,
    completedRunId: '',

    /**
     * Initialize the loading progress handler.
     * @param {Object} config - Configuration object
     * @param {string} config.targetUrl - URL to redirect to when complete
     * @param {string} config.progressEndpoint - URL to poll for progress
     */
    init(config) {
        this.targetUrl = config.targetUrl;
        this.progressEndpoint = config.progressEndpoint;
        this.lastMsgCount = 0;
        this._retryCancelling = false;
        this.completedRunId = config.runId || '';

        // Wire up the cancel button
        const btn = document.getElementById('btn-cancel-retry');
        if (btn) {
            btn.addEventListener('click', () => this.cancelRetry());
        }

        // Start preparation
        this.startPreparation();

        // Start polling for progress
        this.updateProgress();
    },

    cancelRetry() {
        if (this._retryCancelling) return;
        this._retryCancelling = true;
        const btn = document.getElementById('btn-cancel-retry');
        if (btn) { btn.textContent = 'Cancelling…'; btn.disabled = true; }
        fetch('/cancel_retry', { method: 'POST' })
            .catch(() => {});
    },

    updateRetryPanel(retry) {
        const panel = document.getElementById('retry-panel');
        const msg = document.getElementById('retry-msg');
        if (!panel || !msg) return;
        if (retry && retry.active) {
            const title = document.getElementById('retry-panel-title');
            let text = '';
            if (retry.type === 'retry') {
                if (title) title.textContent = '⚠ Engine unreachable';
                const wait = retry.wait_remaining || 0;
                const attempt = retry.attempt || 0;
                const max = retry.max || 10;
                text = `Attempt ${attempt} of ${max} — retrying in ${wait}s…`;
            } else if (retry.type === 'waiting') {
                if (title) title.textContent = '⏳ Computation in progress';
                const elapsed = retry.elapsed || 0;
                const mins = Math.floor(elapsed / 60);
                const secs = elapsed % 60;
                const t = mins > 0 ? `${mins}m ${secs}s` : `${secs}s`;
                text = `Large area — ${t} elapsed. Still computing on engine. Click Stop to fall back to local processing.`;
            }
            msg.textContent = text;
            panel.style.display = 'block';
        } else {
            panel.style.display = 'none';
            this._retryCancelling = false;
            const btn = document.getElementById('btn-cancel-retry');
            if (btn) { btn.textContent = 'Stop'; btn.disabled = false; }
        }
    },

    /**
     * Log a message to the progress display
     */
    logMessage(msg) {
        const log = document.getElementById('progress');
        if (log) {
            const div = document.createElement('div');
            div.className = 'msg';
            div.textContent = msg;
            log.appendChild(div);
            log.scrollTop = log.scrollHeight;
        }
    },

    /**
     * Start the data preparation by fetching the target URL with prepare=1
     */
    startPreparation() {
        fetch(this.prepareUrl(), {
            redirect: 'manual',
            headers: { 'X-Astra-Loading-Prepare': '1' },
        })
            .then(r => {
                if (r.type === 'opaqueredirect' || (r.status >= 300 && r.status < 400)) {
                    return null;
                }
                return r.json().then(data => ({ ok: r.ok, status: r.status, data }));
            })
            .then(result => {
                if (!result) return;
                const { ok, status, data } = result;
                if (!ok || data.error) {
                    const detail = data.detail || data.error || `Request failed with status ${status}`;
                    const errorEl = document.getElementById('error');
                    if (errorEl) {
                        errorEl.textContent = detail;
                        errorEl.style.display = 'block';
                    }
                    const spinner = document.getElementById('spinner');
                    if (spinner) spinner.style.display = 'none';
                    return;
                }
                if (data.ready) {
                    if (this.completedRunId && data.run_id && data.run_id !== this.completedRunId) {
                        this.showError('Preparation returned a different run ID. Please reload the form.');
                        return;
                    }
                    if (!this.completedRunId && data.run_id) this.completedRunId = data.run_id;
                    window.location.href = this.readyUrl();
                }
            })
            .catch((err) => console.error('[Loading] startPreparation error:', err));
    },

    prepareUrl() {
        const [path, query = ''] = this.targetUrl.split('?');
        const params = new URLSearchParams(query);
        params.set('prepare', '1');
        const prepareQuery = params.toString();
        return prepareQuery ? `${path}?${prepareQuery}` : `${path}?prepare=1`;
    },

    readyUrl() {
        const [path, query = ''] = this.targetUrl.split('?');
        const params = new URLSearchParams(query);
        params.delete('prepare');
        params.set('ready', '1');
        if (this.completedRunId && !params.has('run_id')) {
            params.set('run_id', this.completedRunId);
        }
        const readyQuery = params.toString();
        return readyQuery ? `${path}?${readyQuery}` : `${path}?ready=1`;
    },

    showError(message) {
        const error = document.getElementById('error');
        if (error) {
            error.textContent = message;
            error.style.display = 'block';
        }
        const spinner = document.getElementById('spinner');
        if (spinner) spinner.style.display = 'none';
    },

    /**
     * Poll for progress updates
     */
    updateProgress() {
        fetch(this.progressEndpoint)
            .then(r => r.json())
            .then(data => {
                const log = document.getElementById('progress');
                if (data.messages && data.messages.length > this.lastMsgCount) {
                    log.innerHTML = data.messages.map(m => '<div class="msg">' + this.escapeHtml(m) + '</div>').join('');
                    log.scrollTop = log.scrollHeight;
                    this.lastMsgCount = data.messages.length;
                }
                this.updateRetryPanel(data.retry);
                if (data.error) {
                    document.getElementById('error').textContent = data.error;
                    document.getElementById('error').style.display = 'block';
                    document.getElementById('spinner').style.display = 'none';
                } else if (data.complete) {
                    if (this.completedRunId && data.run_id !== this.completedRunId) {
                        this.showError('Preparation completed without a matching run ID. Please reload the form.');
                    } else {
                        window.location.href = this.readyUrl();
                    }
                } else {
                    setTimeout(() => this.updateProgress(), 300);
                }
            })
            .catch(() => setTimeout(() => this.updateProgress(), 500));
    },

    /**
     * Escape HTML to prevent XSS
     * @param {string} text - Text to escape
     * @returns {string} Escaped text
     */
    escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }
};
