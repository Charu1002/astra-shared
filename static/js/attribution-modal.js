(function () {
    'use strict';

    const CREDIT_TEXT = {
        cesium: {
            heading: 'Map and 3D globe:',
            text: 'CesiumJS. (c) Cesium GS, Inc. and contributors. Cesium ion.'
        },
        landCover: {
            heading: 'Land cover:',
            text: '(c) ESA WorldCover project 2021 / Contains modified Copernicus Sentinel data (2021), processed by ESA WorldCover consortium.'
        },
        p2108: {
            heading: 'Built-up clutter model:',
            text: 'Recommendation ITU-R P.2108-1, Section 3.3.'
        },
        p833: {
            heading: 'Vegetation clutter model:',
            text: 'Recommendation ITU-R P.833-10, Section 2.2.2.'
        },
        celestrak: {
            heading: 'Orbital data:',
            text: 'CelesTrak.'
        },
        n2yo: {
            heading: 'Orbital data:',
            text: 'N2YO.'
        }
    };

    function normalizeProvider(provider) {
        const value = String(provider || '').trim().toLowerCase();
        return value === 'celestrak' || value === 'n2yo' ? value : null;
    }

    function buildCredits(options = {}) {
        const credits = [];
        if (options.showCesiumCredit !== false) {
            credits.push(CREDIT_TEXT.cesium);
        }
        if (options.clutterModel === 'worldcover_p2108_p833') {
            credits.push(CREDIT_TEXT.landCover);
            credits.push(CREDIT_TEXT.p2108, CREDIT_TEXT.p833);
        }
        const provider = options.liveDataEnabled === true ? normalizeProvider(options.orbitalProvider) : null;
        if (provider) {
            credits.push(CREDIT_TEXT[provider]);
        }
        return credits;
    }

    function createModal(credits) {
        const backdrop = document.createElement('div');
        backdrop.className = 'attribution-modal-backdrop';
        backdrop.setAttribute('role', 'presentation');

        const modal = document.createElement('div');
        modal.className = 'attribution-modal';
        modal.setAttribute('role', 'dialog');
        modal.setAttribute('aria-modal', 'true');
        modal.setAttribute('aria-labelledby', 'attribution-modal-title');

        const header = document.createElement('div');
        header.className = 'attribution-modal-header';

        const title = document.createElement('h2');
        title.id = 'attribution-modal-title';
        title.className = 'attribution-modal-title';
        title.textContent = 'Data and Third-party Credits';

        const closeBtn = document.createElement('button');
        closeBtn.type = 'button';
        closeBtn.className = 'attribution-modal-close';
        closeBtn.setAttribute('aria-label', 'Close credits');
        closeBtn.textContent = '×';

        const body = document.createElement('ul');
        body.className = 'attribution-modal-body';

        credits.forEach((credit) => {
            const item = document.createElement('li');
            item.className = 'attribution-credit-item';
            item.textContent = `${credit.heading.replace(/:$/, '')}: ${credit.text}`;
            body.appendChild(item);
        });

        header.append(title, closeBtn);
        modal.append(header, body);
        backdrop.appendChild(modal);
        document.body.appendChild(backdrop);

        return {backdrop, modal, closeBtn};
    }

    function initAttributionButton(options = {}) {
        const button = document.querySelector(options.buttonSelector || '[data-attribution-button]');
        if (!button) return null;

        const credits = buildCredits(options);
        const {backdrop, modal, closeBtn} = createModal(credits);

        function openModal() {
            backdrop.classList.add('is-open');
            closeBtn.focus();
        }

        function closeModal() {
            backdrop.classList.remove('is-open');
            button.focus();
        }

        button.addEventListener('click', (event) => {
            event.preventDefault();
            openModal();
        });

        closeBtn.addEventListener('click', closeModal);

        backdrop.addEventListener('click', (event) => {
            if (!modal.contains(event.target)) {
                closeModal();
            }
        });

        document.addEventListener('keydown', (event) => {
            if (event.key === 'Escape' && backdrop.classList.contains('is-open')) {
                closeModal();
            }
        });

        return {openModal, closeModal, credits};
    }

    function placeCreditLinkInCesiumCredits(button) {
        if (!button) return;
        let attempts = 0;
        const maxAttempts = 30;

        function tryPlace() {
            const cesiumCredits = document.querySelector('.cesium-widget-credits');
            if (cesiumCredits && button.parentElement !== cesiumCredits) {
                cesiumCredits.appendChild(button);
                return;
            }
            attempts += 1;
            if (attempts < maxAttempts) {
                window.setTimeout(tryPlace, 250);
            }
        }

        tryPlace();
    }

    function readOptionsFromDataset(configEl) {
        return {
            showCesiumCredit: true,
            clutterModel: configEl?.dataset.clutterModel || 'disabled',
            liveDataEnabled: configEl?.dataset.liveDataEnabled === 'true',
            orbitalProvider: configEl?.dataset.orbitalProvider || null
        };
    }

    window.NetSimAttribution = {
        buildCredits,
        initAttributionButton
    };

    document.addEventListener('DOMContentLoaded', () => {
        const configEl = document.getElementById('point-config')
            || document.getElementById('footprint-config')
            || document.getElementById('coverage-config');
        if (!configEl || !document.querySelector('[data-attribution-button]')) return;
        const button = document.querySelector('[data-attribution-button]');
        initAttributionButton({
            buttonSelector: '[data-attribution-button]',
            ...readOptionsFromDataset(configEl)
        });
        if (button.dataset.attributionPlacement !== 'fixed') {
            placeCreditLinkInCesiumCredits(button);
        }
    });
}());
