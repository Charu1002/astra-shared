/**
 * Heatmap Worker — bilinear interpolation pixel loop off the main thread.
 *
 * Receives: { receivedPowerGrid: Float32Array, latSteps, lonSteps, supersample,
 *             mode: 'rx'|'cinr', scaleMin, scaleMax, cinrFloorDb }
 *   receivedPowerGrid arrives as a transferred buffer (zero-copy from main thread).
 *
 * Posts back: { pixels: Uint8ClampedArray, width, height }
 *   pixels is transferred back (zero-copy to main thread).
 */

function receivedPowerToRgba(v, scaleMin, scaleMax) {
    if (v == null || isNaN(v) || v <= -900) return [128, 128, 128, 128];
    const t = Math.max(0, Math.min(1, (v - scaleMin) / (scaleMax - scaleMin)));
    let r, g, b;
    if (t < 0.5) { r = 255; g = Math.round(t * 2 * 255); b = 0; }
    else { r = Math.round((1 - (t - 0.5) * 2) * 255); g = 255; b = 0; }
    return [r, g, b, 179];
}

function cinrToRgba(v, cinrFloorDb) {
    if (v == null || isNaN(v) || v <= -900) return [128, 128, 128, 128];
    const t = Math.max(0, Math.min(1, (v - cinrFloorDb) / (30 - cinrFloorDb)));
    let r, g, b;
    if      (t < 0.143) { r = 0;   g = 0;   b = Math.round(128 + t / 0.143 * 127); }
    else if (t < 0.286) { const s = (t - 0.143) / 0.143; r = 0;   g = Math.round(s * 255); b = 255; }
    else if (t < 0.5)   { const s = (t - 0.286) / 0.214; r = 0;   g = 255; b = Math.round(255 * (1 - s)); }
    else if (t < 0.714) { const s = (t - 0.5)   / 0.214; r = Math.round(s * 255); g = 255; b = 0; }
    else                { const s = (t - 0.714)  / 0.286; r = 255; g = Math.round(255 * (1 - s)); b = 0; }
    return [r, g, b, 179];
}

self.onmessage = function({ data }) {
    const { receivedPowerGrid, latSteps, lonSteps, supersample, mode, scaleMin, scaleMax, cinrFloorDb } = data;
    const W = (lonSteps - 1) * supersample + 1;
    const H = (latSteps - 1) * supersample + 1;
    const pixels = new Uint8ClampedArray(W * H * 4);

    for (let py = 0; py < H; py++) {
        for (let px = 0; px < W; px++) {
            const gx = px / supersample;
            const gy = py / supersample;
            const x0 = Math.floor(gx);
            const y0 = Math.floor(gy);
            const x1 = Math.min(x0 + 1, lonSteps - 1);
            const y1 = Math.min(y0 + 1, latSteps - 1);
            const tx = gx - x0;
            const ty = gy - y0;
            // Canvas y=0 is north; grid index 0 is south → invert Y
            const iY0 = latSteps - 1 - y0;
            const iY1 = latSteps - 1 - y1;

            const q11 = receivedPowerGrid[iY0 * lonSteps + x0];
            const q21 = receivedPowerGrid[iY0 * lonSteps + x1];
            const q12 = receivedPowerGrid[iY1 * lonSteps + x0];
            const q22 = receivedPowerGrid[iY1 * lonSteps + x1];

            const validCorners = [];
            if (!isNaN(q11) && q11 > -900) validCorners.push(q11);
            if (!isNaN(q21) && q21 > -900) validCorners.push(q21);
            if (!isNaN(q12) && q12 > -900) validCorners.push(q12);
            if (!isNaN(q22) && q22 > -900) validCorners.push(q22);

            let value;
            if (validCorners.length === 0) {
                value = -999;
            } else if (validCorners.length < 4) {
                value = validCorners.reduce((a, b) => a + b, 0) / validCorners.length;
            } else {
                // Full bilinear interpolation
                const r1 = q11 * (1 - tx) + q21 * tx;
                const r2 = q12 * (1 - tx) + q22 * tx;
                value = r1 * (1 - ty) + r2 * ty;
            }

            const color = mode === 'cinr'
                ? cinrToRgba(value, cinrFloorDb)
                : receivedPowerToRgba(value, scaleMin, scaleMax);

            const idx = (py * W + px) * 4;
            pixels[idx]     = color[0];
            pixels[idx + 1] = color[1];
            pixels[idx + 2] = color[2];
            pixels[idx + 3] = color[3];
        }
    }

    self.postMessage({ pixels, width: W, height: H }, [pixels.buffer]);
};
