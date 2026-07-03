/**
 * User Settings - per-user API token overrides.
 */

(function () {
    const cesiumInput = document.getElementById('userCesiumToken');
    const n2yoInput = document.getElementById('userN2yoToken');
    const saveBtn = document.getElementById('saveUserSettingsBtn');
    const resetBtn = document.getElementById('resetUserSettingsBtn');
    const statusEl = document.getElementById('userSettingsStatus');
    const storageNoteEl = document.getElementById('settingsStorageNote');
    const cesiumBadge = document.getElementById('cesiumTokenStatusBadge');
    const n2yoBadge = document.getElementById('n2yoTokenStatusBadge');
    const tabButton = document.querySelector('.nav-item[data-tab="user-settings"]');
    let loaded = false;

    if (!cesiumInput || !n2yoInput || !saveBtn || !resetBtn) return;

    function hasUserToken(effective = {}) {
        return Boolean(effective.using_user_cesium_token || effective.using_user_n2yo_token);
    }

    function updateStorageNote(effective = {}) {
        if (!storageNoteEl) return;
        storageNoteEl.textContent = hasUserToken(effective)
            ? 'User tokens are stored locally in your workspace.'
            : 'Using default application tokens.';
    }

    function setStatus(message, kind = '') {
        if (!statusEl) return;
        statusEl.textContent = message || '';
        statusEl.classList.toggle('success', kind === 'success');
        statusEl.classList.toggle('error', kind === 'error');
    }

    function setTokenBadge(badge, custom) {
        if (!badge) return;
        badge.classList.toggle('token-status-custom', Boolean(custom));
        badge.classList.toggle('token-status-default', !custom);
        badge.innerHTML = custom
            ? '<span aria-hidden="true">✓</span> Custom token set'
            : '<span aria-hidden="true">●</span> Using default';
    }

    function updateBadges(effective = {}) {
        setTokenBadge(cesiumBadge, Boolean(effective.using_user_cesium_token || cesiumInput.value.trim()));
        setTokenBadge(n2yoBadge, Boolean(effective.using_user_n2yo_token || n2yoInput.value.trim()));
    }

    function formatErrorField(key) {
        if (key === 'CESIUM_TOKEN') return 'Cesium token';
        if (key === 'N2YO_TOKEN') return 'N2YO API key';
        return key;
    }

    function applyLoadedSettings(settings) {
        const cesiumValue = settings?.CESIUM_TOKEN || '';
        const n2yoValue = settings?.N2YO_TOKEN || '';
        cesiumInput.value = cesiumValue;
        n2yoInput.value = n2yoValue;

        // Some browsers/password managers autofill password fields shortly after
        // page load. Re-apply the server-provided blank values so refresh behaves
        // like a new project and does not expose saved/default tokens in the UI.
        setTimeout(() => {
            if (!cesiumValue) cesiumInput.value = '';
            if (!n2yoValue) n2yoInput.value = '';
        }, 250);
    }

    async function loadUserSettings(force = false) {
        if (loaded && !force) return;
        setStatus('Loading...');
        try {
            const response = await fetch('/api/user-settings');
            const data = await response.json();
            if (!response.ok || !data.success) {
                throw new Error(data.error || 'Failed to load settings');
            }
            applyLoadedSettings(data.settings);
            updateBadges(data.effective);
            updateStorageNote(data.effective);
            loaded = true;
            setStatus(hasUserToken(data.effective) ? 'Saved tokens are active.' : '');
        } catch (err) {
            setStatus(err.message || 'Failed to load settings', 'error');
        }
    }

    async function saveUserSettings() {
        saveBtn.disabled = true;
        setStatus('Saving...');
        try {
            const response = await fetch('/api/user-settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    CESIUM_TOKEN: cesiumInput.value,
                    N2YO_TOKEN: n2yoInput.value,
                }),
            });
            const data = await response.json();
            if (!response.ok || !data.success) {
                if (data.errors && typeof data.errors === 'object') {
                    const details = Object.entries(data.errors)
                        .map(([key, message]) => `${formatErrorField(key)}: ${message}`)
                        .join(' ');
                    throw new Error(details || data.error || 'Failed to save settings');
                }
                throw new Error(data.error || 'Failed to save settings');
            }
            loaded = true;
            updateBadges(data.effective);
            updateStorageNote(data.effective);
            setStatus('Settings saved.', 'success');
        } catch (err) {
            setStatus(err.message || 'Failed to save settings', 'error');
        } finally {
            saveBtn.disabled = false;
        }
    }

    async function resetUserSettings() {
        resetBtn.disabled = true;
        setStatus('Resetting...');
        try {
            const response = await fetch('/api/user-settings', { method: 'DELETE' });
            const data = await response.json();
            if (!response.ok || !data.success) {
                throw new Error(data.error || 'Failed to reset settings');
            }
            cesiumInput.value = '';
            n2yoInput.value = '';
            await loadUserSettings(true);
            loaded = true;
            updateBadges({});
            updateStorageNote({});
            setStatus('Saved tokens reset.', 'success');
        } catch (err) {
            setStatus(err.message || 'Failed to reset settings', 'error');
        } finally {
            resetBtn.disabled = false;
        }
    }

    document.querySelectorAll('.token-visibility-btn[data-target]').forEach(button => {
        button.addEventListener('click', () => {
            const input = document.getElementById(button.dataset.target);
            if (!input) return;
            const show = input.type === 'password';
            input.type = show ? 'text' : 'password';
            button.textContent = show ? 'Hide' : 'Show';
        });
    });

    saveBtn.addEventListener('click', saveUserSettings);
    resetBtn.addEventListener('click', resetUserSettings);
    cesiumInput.addEventListener('input', () => updateBadges({}));
    n2yoInput.addEventListener('input', () => updateBadges({}));
    tabButton?.addEventListener('click', () => loadUserSettings());
    document.addEventListener('DOMContentLoaded', () => loadUserSettings());
})();
