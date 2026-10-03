(function(root) {
    'use strict';

    function escapeHtml(value) {
        return String(value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function renderItems(envelope, className) {
        if (!envelope || !Array.isArray(envelope.notices)) return '';
        return envelope.notices.map((notice) => {
            const code = escapeHtml(notice.code || '');
            const message = escapeHtml(notice.message || notice.code || '');
            return `<div class="${escapeHtml(className)}" role="status" data-clutter-notice-code="${code}">${message}</div>`;
        }).join('');
    }

    function updateContainer(container, envelope, className) {
        if (!container || !envelope || !Array.isArray(envelope.notices)) return;
        container.innerHTML = renderItems(envelope, className);
        container.style.display = envelope.notices.length ? '' : 'none';
    }

    const api = { escapeHtml, renderItems, updateContainer };

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = api;
    }
    root.ClutterNotices = api;
})(typeof window !== 'undefined' ? window : globalThis);
