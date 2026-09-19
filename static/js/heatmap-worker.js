/**
 * Heatmap Worker — raster-stage pixel loop off the main thread.
 *
 * Receives: { receivedPowerGrid: Float32Array, latSteps, lonSteps, supersample,
 *             mode: 'rx'|'cinr', scaleMin, scaleMax, cinrFloorDb,
 *             gridActual, sLon, sLat, boundary, boundaryBounds, requestKey, renderGeneration }
 *   receivedPowerGrid arrives as a transferred buffer (zero-copy from main thread).
 *
 * Posts back a RasterStageResult (plan v2.7 §3A.4):
 *   success: { ok: true, pixels: Uint8ClampedArray, width, height,
 *              sLon, sLat, insideBoundary, requestKey, renderGeneration }
 *   failure: { ok: false, reason, details, requestKey, renderGeneration }
 *   pixels is transferred back (zero-copy to main thread).
 *
 * Grid (Actual Values) rules, identical to the main-thread routes so every route
 * produces the same image:
 *   - NaN is a never-computed position and renders fully transparent (GA-102);
 *   - one colour lookup per cell, filled into its sLon x sLat block;
 *   - the boundary clip is binarised: a pixel whose mask texel has alpha >= 128 keeps
 *     its colour, every other pixel becomes transparent (GA-061, GA-159).
 * Masking needs OffscreenCanvas. Without it the worker reports
 * reason 'worker_capability_unavailable' — a routing miss the caller answers with the
 * main-thread chunked renderer, not a failure.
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

function gridMembership(width, height, bounds, boundary) {
    const membership = new Uint8Array(width * height);   // all outside until proven inside
    const latRange = bounds ? bounds.north - bounds.south : NaN;
    const lonRange = bounds ? bounds.east - bounds.west : NaN;
    if (!Number.isFinite(latRange) || !Number.isFinite(lonRange) || latRange <= 0 || lonRange <= 0) {
        return membership;
    }
    const maskCanvas = new OffscreenCanvas(width, height);
    const maskCtx = maskCanvas.getContext('2d', { willReadFrequently: true });
    maskCtx.fillStyle = 'white';
    for (const feature of boundary.features) {
        if (!feature || !feature.geometry) continue;
        const geomType = feature.geometry.type;
        const polygons = geomType === 'Polygon'
            ? [feature.geometry.coordinates]
            : geomType === 'MultiPolygon'
                ? feature.geometry.coordinates
                : [];
        for (const poly of polygons) {
            if (!poly || !poly[0] || poly[0].length < 3) continue;
            maskCtx.beginPath();
            for (const ring of poly) {
                if (!ring || ring.length < 3) continue;
                let first = true;
                for (const coord of ring) {
                    // Cell-aligned mapping: the raster covers the rectangle edge to edge.
                    const px = ((coord[0] - bounds.west) / lonRange) * width;
                    const py = ((bounds.north - coord[1]) / latRange) * height;
                    if (first) {
                        maskCtx.moveTo(px, py);
                        first = false;
                    } else {
                        maskCtx.lineTo(px, py);
                    }
                }
                maskCtx.closePath();
            }
            maskCtx.fill('evenodd');
        }
    }
    const maskPixels = maskCtx.getImageData(0, 0, width, height).data;
    for (let i = 0; i < membership.length; i++) {
        membership[i] = maskPixels[i * 4 + 3] >= 128 ? 1 : 0;
    }
    return membership;
}

function renderGridActual(values, latSteps, lonSteps, sLon, sLat, colour) {
    const W = lonSteps * sLon;
    const H = latSteps * sLat;
    const pixels = new Uint8ClampedArray(W * H * 4);
    for (let cellRow = 0; cellRow < latSteps; cellRow++) {
        const latRow = latSteps - 1 - cellRow;          // raster row 0 is the northernmost
        for (let col = 0; col < lonSteps; col++) {
            const c = colour(values[latRow * lonSteps + col]);
            for (let dy = 0; dy < sLat; dy++) {
                let o = ((cellRow * sLat + dy) * W + col * sLon) * 4;
                for (let dx = 0; dx < sLon; dx++, o += 4) {
                    pixels[o] = c[0]; pixels[o + 1] = c[1]; pixels[o + 2] = c[2]; pixels[o + 3] = c[3];
                }
            }
        }
    }
    return { pixels, W, H };
}

const TRANSPARENT = [0, 0, 0, 0];

self.onmessage = function({ data }) {
    const {
        receivedPowerGrid,
        latSteps,
        lonSteps,
        supersample,
        mode,
        scaleMin,
        scaleMax,
        cinrFloorDb,
        gridActual = false,
        sLon: sLonIn = null,
        sLat: sLatIn = null,
        boundary = null,
        boundaryBounds = null,
        requestKey = null,
        renderGeneration = null,
    } = data;

    try {
        if (gridActual) {
            const sLon = Math.max(1, Math.floor(Number(sLonIn || supersample) || 1));
            const sLat = Math.max(1, Math.floor(Number(sLatIn || supersample) || 1));
            const hasBoundary = Boolean(boundary && boundary.features && boundary.features.length);
            if (hasBoundary && typeof OffscreenCanvas === 'undefined') {
                self.postMessage({
                    ok: false,
                    reason: 'worker_capability_unavailable',
                    details: 'OffscreenCanvas unavailable for the worker boundary mask',
                    requestKey,
                    renderGeneration,
                });
                return;
            }
            const colour = (value) => {
                if (Number.isNaN(value)) return TRANSPARENT;
                return mode === 'cinr' ? cinrToRgba(value, cinrFloorDb) : receivedPowerToRgba(value, scaleMin, scaleMax);
            };
            const { pixels, W, H } = renderGridActual(receivedPowerGrid, latSteps, lonSteps, sLon, sLat, colour);
            let insideBoundary = null;
            if (hasBoundary) {
                insideBoundary = gridMembership(W, H, boundaryBounds, boundary);
                for (let i = 0; i < insideBoundary.length; i++) {
                    if (insideBoundary[i] !== 1) pixels[i * 4 + 3] = 0;
                }
            }
            const response = { ok: true, pixels, width: W, height: H, sLon, sLat, insideBoundary, requestKey, renderGeneration };
            self.postMessage(response, insideBoundary ? [pixels.buffer, insideBoundary.buffer] : [pixels.buffer]);
            return;
        }

        // Interpolated: the legacy bilinear loop, unchanged (GA-023).
        const sLon = Math.max(1, Math.floor(Number(supersample) || 1));
        const sLat = sLon;
        const W = (lonSteps - 1) * sLon + 1;
        const H = (latSteps - 1) * sLat + 1;
        const pixels = new Uint8ClampedArray(W * H * 4);

    for (let py = 0; py < H; py++) {
        for (let px = 0; px < W; px++) {
            const gx = px / sLon;
            const gy = py / sLat;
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

        self.postMessage({
            ok: true,
            pixels,
            width: W,
            height: H,
            sLon,
            sLat,
            insideBoundary: null,
            requestKey,
            renderGeneration,
        }, [pixels.buffer]);
    } catch (error) {
        self.postMessage({
            ok: false,
            reason: 'raster_allocation_failed',
            details: String(error && error.message ? error.message : error),
            requestKey,
            renderGeneration,
        });
    }
};
