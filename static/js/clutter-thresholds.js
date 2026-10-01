(function(root) {
    'use strict';

    function noticeCodeForFrequency(frequencyGhz, thresholds) {
        const frequency = Number(frequencyGhz);
        const minModelGhz = Number(thresholds && thresholds.min_model_ghz);
        const interimMaxGhz = Number(thresholds && thresholds.interim_max_ghz);
        const maxModelGhz = Number(thresholds && thresholds.max_model_ghz);
        if (!Number.isFinite(frequency)) return null;
        if (Number.isFinite(minModelGhz) && frequency < minModelGhz) return 'clutter.below_0p5ghz';
        if (Number.isFinite(maxModelGhz) && frequency > maxModelGhz) return 'clutter.above_100ghz';
        if (Number.isFinite(interimMaxGhz) && frequency < interimMaxGhz) return 'clutter.interim_sub10ghz';
        return null;
    }

    const api = { noticeCodeForFrequency };

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = api;
    }
    root.ClutterThresholds = api;
})(typeof window !== 'undefined' ? window : globalThis);
