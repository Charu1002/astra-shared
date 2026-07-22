/**
 * User Settings - per-user API token overrides.
 */

(function () {
    const cesiumInput = document.getElementById('userCesiumToken');
    const n2yoInput = document.getElementById('userN2yoToken');
    const saveBtn = document.getElementById('saveUserSettingsBtn');
    const resetCesiumBtn = document.getElementById('resetCesiumTokenBtn');
    const resetN2yoBtn = document.getElementById('resetN2yoTokenBtn');
    const statusEl = document.getElementById('userSettingsStatus');
    const cesiumBadge = document.getElementById('cesiumTokenStatusBadge');
    const n2yoBadge = document.getElementById('n2yoTokenStatusBadge');
    const tabButton = document.querySelector('.nav-item[data-tab="user-settings"]');
    let loaded = false;
    let currentEffective = {};

    if (!cesiumInput || !n2yoInput || !saveBtn || !resetCesiumBtn || !resetN2yoBtn) return;

    function setTokenInputsPasswordMode() {
        cesiumInput.type = 'password';
        n2yoInput.type = 'password';
        document.querySelectorAll('.token-visibility-btn[data-target]').forEach(button => {
            button.textContent = 'Show';
        });
    }

    function formatTokenStateMessage(effective = {}) {
        const hasCesium = Boolean(effective.using_user_cesium_token);
        const hasN2yo = Boolean(effective.using_user_n2yo_token);
        if (hasCesium && hasN2yo) {
            return 'Cesium and N2YO tokens are saved in your workspace.';
        }
        if (hasCesium) {
            return 'Cesium token is saved in your workspace. N2YO is using the default token.';
        }
        if (hasN2yo) {
            return 'N2YO token is saved in your workspace. Cesium is using the default token.';
        }
        return 'Using default application tokens.';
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
            ? '<span aria-hidden="true">&#10003;</span> Custom token set'
            : '<span aria-hidden="true">&bull;</span> Using default';
    }

    function updateBadges(effective = {}) {
        currentEffective = effective || {};
        setTokenBadge(cesiumBadge, Boolean(currentEffective.using_user_cesium_token));
        setTokenBadge(n2yoBadge, Boolean(currentEffective.using_user_n2yo_token));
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
        setTokenInputsPasswordMode();

        // Some browsers/password managers autofill password fields shortly after
        // page load. Keep saved user tokens visible in password form, but do not
        // show default/shared fallback tokens in these per-user override fields.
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
            loaded = true;
            setStatus(data.message || formatTokenStateMessage(data.effective));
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
                if (data.settings) applyLoadedSettings(data.settings);
                if (data.effective) updateBadges(data.effective);
                if (data.errors && typeof data.errors === 'object') {
                    const details = Object.entries(data.errors)
                        .map(([key, message]) => `${formatErrorField(key)}: ${message}`)
                        .join(' ');
                    throw new Error(data.message || details || data.error || 'Failed to save settings');
                }
                throw new Error(data.message || data.error || 'Failed to save settings');
            }
            loaded = true;
            setTokenInputsPasswordMode();
            if (data.settings) applyLoadedSettings(data.settings);
            updateBadges(data.effective);
            setStatus(data.message || formatTokenStateMessage(data.effective), data.errors ? 'error' : '');
        } catch (err) {
            setStatus(err.message || 'Failed to save settings', 'error');
        } finally {
            saveBtn.disabled = false;
        }
    }

    async function resetTokenSetting(tokenName, button) {
        button.disabled = true;
        setStatus('Resetting...');
        try {
            const response = await fetch(`/api/user-settings/${tokenName}`, { method: 'DELETE' });
            const data = await response.json();
            if (!response.ok || !data.success) {
                throw new Error(data.error || 'Failed to reset token setting');
            }
            applyLoadedSettings(data.settings || {});
            loaded = true;
            updateBadges(data.effective || {});
            setStatus(data.message || 'Token reset to default.');
        } catch (err) {
            setStatus(err.message || 'Failed to reset token setting', 'error');
        } finally {
            button.disabled = false;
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
    resetCesiumBtn.addEventListener('click', () => resetTokenSetting('cesium', resetCesiumBtn));
    resetN2yoBtn.addEventListener('click', () => resetTokenSetting('n2yo', resetN2yoBtn));
    cesiumInput.addEventListener('input', () => updateBadges(currentEffective));
    n2yoInput.addEventListener('input', () => updateBadges(currentEffective));
    tabButton?.addEventListener('click', () => loadUserSettings());
    document.addEventListener('DOMContentLoaded', () => loadUserSettings());
})();
