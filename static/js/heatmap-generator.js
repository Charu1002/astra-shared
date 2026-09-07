/**
 * Heatmap Generator - Canvas-based heatmap with bilinear interpolation
 * Creates smooth color gradients from discrete received power grid data
 */
const HeatmapGenerator = {
    canvas: null,
    ctx: null,
    DEFAULT_RX_MIN: -130,
    DEFAULT_RX_MAX: -60,

    // Web Worker for off-thread pixel loop. Lazy-initialized on first generate() call.
    // undefined = not yet initialized; null = unavailable on this browser.
    _worker: undefined,
    _workerBusy: false,

    _getWorker() {
        if (this._worker === undefined) {
            try {
                this._worker = typeof Worker !== 'undefined'
                    ? new Worker('/static/js/heatmap-worker.js')
                    : null;
                if (this._worker) {
                    this._worker.onerror = (e) => {
                        console.warn('[HeatmapGenerator] Worker error:', e.message);
                        this._worker = null;
                    };
                }
            } catch (e) {
                console.warn('[HeatmapGenerator] Worker unavailable:', e.message);
                this._worker = null;
            }
        }
        return this._worker;
    },

    _renderInWorker(receivedPowerGrid, latSteps, lonSteps, supersample, workerOpts) {
        const worker = this._getWorker();
        return new Promise((resolve, reject) => {
            const onMsg = ({ data }) => {
                worker.removeEventListener('message', onMsg);
                worker.removeEventListener('error', onErr);
                this._workerBusy = false;
                resolve(data);
            };
            const onErr = (e) => {
                worker.removeEventListener('message', onMsg);
                worker.removeEventListener('error', onErr);
                this._workerBusy = false;
                reject(e);
            };
            worker.addEventListener('message', onMsg);
            worker.addEventListener('error', onErr);
            this._workerBusy = true;
            // Always clone before transfer — receivedPowerGrid may be a cached typed array
            const toSend = receivedPowerGrid.slice();
            worker.postMessage(
                { receivedPowerGrid: toSend, latSteps, lonSteps, supersample, ...workerOpts },
                [toSend.buffer]
            );
        });
    },

    /**
     * Initialize canvas for heatmap rendering
     * @param {number} width - Canvas width in pixels
     * @param {number} height - Canvas height in pixels
     */
    init(width, height) {
        this.canvas = document.createElement('canvas');
        this.canvas.width = width;
        this.canvas.height = height;
        this.ctx = this.canvas.getContext('2d', { willReadFrequently: true });
    },

    /**
     * Convert received power value to RGBA color
     * Red (minPower) -> Yellow (midpoint) -> Green (maxPower)
     * Gray for no coverage (received power <= -900)
     * @param {number} receivedPower - Received power in dBm
     * @param {number} [minPower] - Min scale bound in dBm (default DEFAULT_RX_MIN)
     * @param {number} [maxPower] - Max scale bound in dBm (default DEFAULT_RX_MAX)
     * @returns {object} {r, g, b, a} values 0-255
     */
    receivedPowerToRgba(receivedPower, minPower, maxPower) {
        // Handle null, undefined, NaN, and sentinel value (-999)
        if (receivedPower === null || receivedPower === undefined || isNaN(receivedPower) || receivedPower <= -900) {
            return { r: 128, g: 128, b: 128, a: 128 }; // semi-transparent gray
        }

        const min = (minPower !== undefined) ? minPower : this.DEFAULT_RX_MIN;
        const max = (maxPower !== undefined) ? maxPower : this.DEFAULT_RX_MAX;
        const t = Math.max(0, Math.min(1, (receivedPower - min) / (max - min)));

        let r, g, b;
        if (t < 0.5) {
            // Red to Yellow
            r = 255;
            g = Math.round(t * 2 * 255);
            b = 0;
        } else {
            // Yellow to Green
            r = Math.round((1.0 - (t - 0.5) * 2) * 255);
            g = 255;
            b = 0;
        }

        return { r, g, b, a: 179 }; // alpha ~0.7
    },

    /**
     * Convert CINR value to RGBA color
     * Blue (minCinr) -> Cyan -> Green -> Yellow -> Red (30 dB)
     * Gray for no coverage (CINR <= -900)
     * @param {number} cinrDb - CINR in dB
     * @param {number} [minCinr=-5] - Minimum CINR floor in dB
     * @returns {object} {r, g, b, a} values 0-255
     */
    cinrToRgba(cinrDb, minCinr = -5) {
        if (cinrDb === null || cinrDb === undefined || isNaN(cinrDb) || cinrDb <= -900) {
            return { r: 128, g: 128, b: 128, a: 128 };
        }

        const maxCinr = 30;
        const t = Math.max(0, Math.min(1, (cinrDb - minCinr) / (maxCinr - minCinr)));

        let r, g, b;
        if (t < 0.143) {
            // Deep Blue to Blue
            r = 0; g = 0; b = Math.round(128 + t / 0.143 * 127);
        } else if (t < 0.286) {
            // Blue to Cyan
            const s = (t - 0.143) / 0.143;
            r = 0; g = Math.round(s * 255); b = 255;
        } else if (t < 0.5) {
            // Cyan to Green
            const s = (t - 0.286) / 0.214;
            r = 0; g = 255; b = Math.round(255 * (1 - s));
        } else if (t < 0.714) {
            // Green to Yellow
            const s = (t - 0.5) / 0.214;
            r = Math.round(s * 255); g = 255; b = 0;
        } else {
            // Yellow to Red
            const s = (t - 0.714) / 0.286;
            r = 255; g = Math.round(255 * (1 - s)); b = 0;
        }

        return { r, g, b, a: 179 };
    },

    /**
     * Bilinear interpolation between four corner values
     * @param {number} q11 - Value at (0,0) - bottom-left
     * @param {number} q21 - Value at (1,0) - bottom-right
     * @param {number} q12 - Value at (0,1) - top-left
     * @param {number} q22 - Value at (1,1) - top-right
     * @param {number} tx - X interpolation factor [0,1]
     * @param {number} ty - Y interpolation factor [0,1]
     * @returns {number} Interpolated value
     */
    bilinearInterpolate(q11, q21, q12, q22, tx, ty) {
        const r1 = q11 * (1 - tx) + q21 * tx;
        const r2 = q12 * (1 - tx) + q22 * tx;
        return r1 * (1 - ty) + r2 * ty;
    },

    /**
     * Apply boundary mask using GPU-accelerated canvas compositing
     * Much faster than per-pixel polygon checking
     * @param {Object} boundary - GeoJSON FeatureCollection
     * @param {Object} bounds - {west, south, east, north}
     */
    applyBoundaryMask(boundary, bounds) {
        if (!boundary || !boundary.features || boundary.features.length === 0) {
            return;
        }

        const width = this.canvas.width;
        const height = this.canvas.height;
        const latRange = bounds.north - bounds.south;
        const lonRange = bounds.east - bounds.west;

        // Create mask canvas
        const maskCanvas = document.createElement('canvas');
        maskCanvas.width = width;
        maskCanvas.height = height;
        const maskCtx = maskCanvas.getContext('2d');

        // Fill mask canvas with the boundary polygon(s)
        maskCtx.fillStyle = 'white';

        for (const feature of boundary.features) {
            if (!feature.geometry) continue;

            const geomType = feature.geometry.type;
            let polygons = [];

            if (geomType === 'Polygon') {
                polygons = [feature.geometry.coordinates];
            } else if (geomType === 'MultiPolygon') {
                polygons = feature.geometry.coordinates;
            } else {
                continue;
            }

            for (const poly of polygons) {
                if (!poly || !poly[0] || poly[0].length < 3) continue;

                // Add every ring (poly[0] = outer boundary, poly[1+] = interior
                // rings / holes) as its own subpath within ONE path, then fill
                // with the 'evenodd' rule — this punches a real hole for each
                // interior ring regardless of its winding direction, instead of
                // silently ignoring every ring but the outer one.
                maskCtx.beginPath();
                for (const ring of poly) {
                    if (!ring || ring.length < 3) continue;
                    let first = true;
                    for (const coord of ring) {
                        const lon = coord[0];
                        const lat = coord[1];
                        // Convert geo coords to pixel coords
                        const px = ((lon - bounds.west) / lonRange) * (width - 1);
                        const py = ((bounds.north - lat) / latRange) * (height - 1);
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

        // Apply mask using GPU-accelerated compositing
        this.ctx.globalCompositeOperation = 'destination-in';
        this.ctx.drawImage(maskCanvas, 0, 0);
        this.ctx.globalCompositeOperation = 'source-over';
    },

    // Render-path instrumentation. `lastPath` is the observable signal gate G7 checks:
    // worker success is otherwise silent, so its absence cannot be distinguished from
    // the sync path having run. Inspect via HeatmapGenerator.stats in the console.
    stats: { workerRenders: 0, syncRenders: 0, workerFailures: 0, lastPath: null, lastRenderMs: 0 },

    /**
     * Extract the renderable value for one grid point.
     *
     * Single source of truth for generate() and generateAsync() — the two used to
     * carry separate copies of this expression and had drifted apart.
     *
     * Two rules, both load-bearing:
     *  - A named metric must NOT fall back to Rx. Missing metric data is no coverage,
     *    so it returns the -999 sentinel.
     *  - The Rx alias fallback must skip null as well as undefined. `rssi: null` with a
     *    valid `rx` used to select null, and null in a Float32Array becomes 0 — which
     *    passes the worker's `q > -900` check and paints a confident mid-scale colour
     *    over a point that had a perfectly good reading.
     *
     * Alias order matches the click and info-panel paths in coverage-viewer.js: rssi first.
     *
     * @param {Object} pt - grid point
     * @param {string|null} dataField - named metric, or null for Rx power
     * @returns {number} value, or -999 for no data
     */
    pointValue(pt, dataField = null) {
        // Number.isFinite, not !isNaN: isNaN(Infinity) is false, so !isNaN would accept
        // ±Infinity as a valid reading. The engine masks points with -inf before
        // converting to the -999 sentinel, so an infinity reaching here is no data.
        if (!pt) return -999;
        if (dataField) {
            const v = pt[dataField];
            return Number.isFinite(v) ? v : -999;
        }
        for (const key of ['rssi', 'rx', 'rx_dbm']) {
            const v = pt[key];
            if (Number.isFinite(v)) return v;
        }
        return -999;
    },

    /**
     * Generate heatmap canvas from grid data with bilinear interpolation
     * @param {Array} grid - Array of {lat, lon, rx} objects
     * @param {Object} bounds - {west, south, east, north, latSteps, lonSteps}
     * @param {number} supersample - Pixel multiplier for smoothness (default 4)
     * @param {Object} boundary - Optional GeoJSON boundary for masking
     * @returns {HTMLCanvasElement|null} - Canvas with rendered heatmap
     */
    generate(grid, bounds, supersample = 4, boundary = null, dataField = null, colorFunc = null) {
        const startTime = performance.now();

        if (!grid || grid.length === 0 || !bounds) {
            console.warn('[HeatmapGenerator] No grid data provided');
            return null;
        }

        const latSteps = bounds.latSteps || Math.ceil(Math.sqrt(grid.length));
        const lonSteps = bounds.lonSteps || latSteps;

        // Build 2D array of received power values
        // Grid is organized as: lat varies slower (outer), lon varies faster (inner)
        const receivedPowerGrid = new Float32Array(latSteps * lonSteps);
        receivedPowerGrid.fill(NaN);

        // Reuse cached grid index if dimensions AND geographic extent match (grid
        // positions are stable across timesteps for the SAME region). Keying only
        // on latSteps/lonSteps (dimensions alone, as this used to) is not enough:
        // Polygon-Based Coverage Prediction can call generate() for several
        // DIFFERENT regions back to back in one renderAllPolygonHeatmaps() pass,
        // and two different regions very commonly share the same grid dimensions
        // (same granularity / similarly-sized draws). A dimensions-only cache hit
        // then reuses region A's lat/lon->index map for region B's coordinates,
        // every lookup misses (region B's coordinates aren't keys in region A's
        // map), the whole grid stays NaN, and region B silently renders as "no
        // coverage" — this was the root cause of "only the first polygon renders,
        // the others disappear" (2026-07-14).
        const gridIndexKey = `${latSteps}x${lonSteps}@${bounds.west},${bounds.south},${bounds.east},${bounds.north}`;
        let latIndex, lonIndex;
        let gridIndexCached = false;
        if (this.cachedGridIndex && this.cachedGridIndex.key === gridIndexKey) {
            latIndex = this.cachedGridIndex.latIndex;
            lonIndex = this.cachedGridIndex.lonIndex;
            gridIndexCached = true;
        } else {
            // Sort grid points and build index mapping
            const latValues = [...new Set(grid.map(p => p.lat))].sort((a, b) => a - b);
            const lonValues = [...new Set(grid.map(p => p.lon))].sort((a, b) => a - b);

            // Create lookup maps for fast indexing
            latIndex = new Map(latValues.map((v, i) => [v.toFixed(6), i]));
            lonIndex = new Map(lonValues.map((v, i) => [v.toFixed(6), i]));

            this.cachedGridIndex = { key: gridIndexKey, latIndex, lonIndex };
        }

        // Populate the 2D array
        for (const pt of grid) {
            const latIdx = latIndex.get(pt.lat.toFixed(6));
            const lonIdx = lonIndex.get(pt.lon.toFixed(6));
            if (latIdx !== undefined && lonIdx !== undefined) {
                // Named metrics must not fall back to Rx; missing metric data is no coverage.
                const fieldValue = dataField ? pt[dataField] : undefined;
                const receivedPower = dataField
                    ? (
                        fieldValue !== undefined && fieldValue !== null && !isNaN(fieldValue)
                            ? fieldValue
                            : -999
                    )
                    : (pt.rssi !== undefined ? pt.rssi : (pt.rx !== undefined ? pt.rx : pt.rx_dbm));
                receivedPowerGrid[latIdx * lonSteps + lonIdx] = receivedPower;
            }
        // Grid is ordered: lat varies slowly (outer index), lon varies fast (inner index).
        // Direct integer index — no Map lookups, no toFixed string allocations.
        for (let i = 0; i < grid.length && i < latSteps * lonSteps; i++) {
            receivedPowerGrid[i] = this.pointValue(grid[i], dataField);
        }

        // Canvas size with supersampling
        const canvasWidth = (lonSteps - 1) * supersample + 1;
        const canvasHeight = (latSteps - 1) * supersample + 1;
        this.init(canvasWidth, canvasHeight);

        const imageData = this.ctx.createImageData(canvasWidth, canvasHeight);
        const data = imageData.data;

        // For each pixel, perform bilinear interpolation (no boundary check here)
        for (let py = 0; py < canvasHeight; py++) {
            for (let px = 0; px < canvasWidth; px++) {
                // Map pixel to grid coordinates
                const gx = px / supersample;
                const gy = py / supersample;

                const x0 = Math.floor(gx);
                const y0 = Math.floor(gy);
                const x1 = Math.min(x0 + 1, lonSteps - 1);
                const y1 = Math.min(y0 + 1, latSteps - 1);

                const tx = gx - x0;
                const ty = gy - y0;

                // Get corner values
                // Note: Canvas y=0 is top, but our grid has lat increasing upward
                // So we need to invert the y coordinate
                const invertY0 = latSteps - 1 - y0;
                const invertY1 = latSteps - 1 - y1;

                const q11 = receivedPowerGrid[invertY0 * lonSteps + x0]; // bottom-left in canvas = top-left in geo
                const q21 = receivedPowerGrid[invertY0 * lonSteps + x1]; // bottom-right
                const q12 = receivedPowerGrid[invertY1 * lonSteps + x0]; // top-left in canvas = bottom-left in geo
                const q22 = receivedPowerGrid[invertY1 * lonSteps + x1]; // top-right

                // Interpolate received power
                let receivedPower;
                const validCorners = [q11, q21, q12, q22].filter(v => !isNaN(v) && v > -900);

                if (validCorners.length === 0) {
                    // All corners are invalid - no coverage
                    receivedPower = -999;
                } else if (validCorners.length < 4) {
                    // Some corners invalid - use average of valid corners (nearest-neighbor fallback)
                    receivedPower = validCorners.reduce((a, b) => a + b, 0) / validCorners.length;
                } else {
                    // All corners valid - full bilinear interpolation
                    receivedPower = this.bilinearInterpolate(q11, q21, q12, q22, tx, ty);
                }

                const color = colorFunc ? colorFunc(receivedPower) : this.receivedPowerToRgba(receivedPower);
                const idx = (py * canvasWidth + px) * 4;
                data[idx] = color.r;
                data[idx + 1] = color.g;
                data[idx + 2] = color.b;
                data[idx + 3] = color.a;
            }
        }

        this.ctx.putImageData(imageData, 0, 0);

        // Apply boundary mask using GPU-accelerated compositing (much faster than per-pixel check)
        if (boundary) {
            this.applyBoundaryMask(boundary, bounds);
        }

        const elapsed = performance.now() - startTime;
        console.log(`[HeatmapGenerator] Generated ${canvasWidth}x${canvasHeight} canvas in ${elapsed.toFixed(1)}ms`);
        return this.canvas;
    },

    /**
     * Async variant of generate() — runs the pixel loop in a Web Worker when available,
     * falling back to the synchronous implementation on older browsers.
     * Returns a Promise<HTMLCanvasElement|null>.
     *
     * Use this for playback / timestep rendering where jank is most noticeable.
     * A custom colorFunc is not supported via worker path (falls back to sync).
     */
    // workerOpts: { mode: 'rx'|'cinr', scaleMin, scaleMax, cinrFloorDb }
    // Required to use the worker path — carries color params that can't cross thread boundaries as functions.
    async generateAsync(grid, bounds, supersample = 4, boundary = null, dataField = null, colorFunc = null, workerOpts = null) {
        const latSteps = bounds.latSteps || Math.ceil(Math.sqrt(grid.length));
        const lonSteps = bounds.lonSteps || latSteps;

        if (workerOpts && !this._workerBusy && this._getWorker()) {
            const receivedPowerGrid = new Float32Array(latSteps * lonSteps);
            receivedPowerGrid.fill(NaN);
            // Same extraction rules as generate() — see pointValue().
            for (let i = 0; i < grid.length && i < latSteps * lonSteps; i++) {
                receivedPowerGrid[i] = this.pointValue(grid[i], dataField);
            }
            const t0 = performance.now();
            try {
                const { pixels, width, height } = await this._renderInWorker(
                    receivedPowerGrid, latSteps, lonSteps, supersample, workerOpts
                );
                this.init(width, height);
                const imageData = this.ctx.createImageData(width, height);
                imageData.data.set(pixels);
                this.ctx.putImageData(imageData, 0, 0);
                if (boundary) this.applyBoundaryMask(boundary, bounds);
                // Observable proof the worker path ran. Without this, the only
                // [HeatmapGenerator] timing line comes from the SYNC generate(), so
                // seeing one proved the worker had NOT been used. Gate G7 depends on this.
                this.stats.workerRenders++;
                this.stats.lastPath = 'worker';
                this.stats.lastRenderMs = performance.now() - t0;
                console.log(`[HeatmapGenerator] Worker rendered ${width}x${height} in `
                    + `${this.stats.lastRenderMs.toFixed(1)}ms (mode=${workerOpts.mode})`);
                return this.canvas;
            } catch (e) {
                this.stats.workerFailures++;
                console.warn('[HeatmapGenerator] Worker render failed, falling back:', e.message);
            }
        }
        // Synchronous fallback (also used when workerOpts is null or worker unavailable)
        this.stats.syncRenders++;
        this.stats.lastPath = 'sync';
        return this.generate(grid, bounds, supersample, boundary, dataField, colorFunc);
    },

    /**
     * Parse a CSS hex color string to {r, g, b}
     * @param {string} hex - Color string like '#4e79a7' or '#abc'
     * @returns {object} {r, g, b} values 0-255
     */
    parseHexColor(hex) {
        let h = hex.replace('#', '');
        if (h.length === 3) {
            h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
        }
        return {
            r: parseInt(h.substring(0, 2), 16),
            g: parseInt(h.substring(2, 4), 16),
            b: parseInt(h.substring(4, 6), 16),
        };
    },

    /**
     * Generate beam-tessellation CINR heatmap canvas.
     * Uses nearest-neighbor for serving_beam (sharp Voronoi boundaries)
     * and bilinear interpolation for CINR (smooth gradients within each beam).
     * @param {Array} grid - Array of {lat, lon, cinr_db, serving_beam_idx} objects
     * @param {Object} bounds - {west, south, east, north, latSteps, lonSteps}
     * @param {number} supersample - Pixel multiplier for smoothness (default 4)
     * @param {Array} beamColors - Array of {r, g, b} per beam index
     * @returns {HTMLCanvasElement|null} - Canvas with rendered tessellation
     */
    generateTessellation(grid, bounds, supersample = 4, beamColors = [], cinrFloorDb = -5) {
        const startTime = performance.now();

        if (!grid || grid.length === 0 || !bounds) {
            console.warn('[HeatmapGenerator] No grid data for tessellation');
            return null;
        }

        const latSteps = bounds.latSteps || Math.ceil(Math.sqrt(grid.length));
        const lonSteps = bounds.lonSteps || latSteps;

        // Build parallel 2D arrays: CINR (Float32) and serving beam index (Int32)
        const cinrValues = new Float32Array(latSteps * lonSteps);
        const beamValues = new Int32Array(latSteps * lonSteps);
        cinrValues.fill(NaN);
        beamValues.fill(-1);

        // Reuse cached grid index if dimensions AND geographic extent match — see
        // the matching note in generate() above for why dimensions alone aren't
        // a safe cache key across different regions.
        const gridIndexKey = `${latSteps}x${lonSteps}@${bounds.west},${bounds.south},${bounds.east},${bounds.north}`;
        let latIndex, lonIndex;
        if (this.cachedGridIndex && this.cachedGridIndex.key === gridIndexKey) {
            latIndex = this.cachedGridIndex.latIndex;
            lonIndex = this.cachedGridIndex.lonIndex;
        } else {
            // Sort and index grid points
            const latValues = [...new Set(grid.map(p => p.lat))].sort((a, b) => a - b);
            const lonValues = [...new Set(grid.map(p => p.lon))].sort((a, b) => a - b);
            latIndex = new Map(latValues.map((v, i) => [v.toFixed(6), i]));
            lonIndex = new Map(lonValues.map((v, i) => [v.toFixed(6), i]));

            this.cachedGridIndex = { key: gridIndexKey, latIndex, lonIndex };
        }

        for (const pt of grid) {
            const latIdx = latIndex.get(pt.lat.toFixed(6));
            const lonIdx = lonIndex.get(pt.lon.toFixed(6));
            if (latIdx !== undefined && lonIdx !== undefined) {
                const idx = latIdx * lonSteps + lonIdx;
                if (idx >= 0 && idx < latSteps * lonSteps) {
                    cinrValues[idx] = pt.cinr_db !== undefined ? pt.cinr_db : NaN;
                    beamValues[idx] = pt.serving_beam_idx !== undefined ? pt.serving_beam_idx : -1;
                }
            }
        // Grid is ordered: lat varies slowly (outer index), lon varies fast (inner index).
        for (let i = 0; i < grid.length && i < latSteps * lonSteps; i++) {
            const pt = grid[i];
            cinrValues[i] = pt.cinr_db !== undefined ? pt.cinr_db : NaN;
            beamValues[i] = pt.serving_beam_idx !== undefined ? pt.serving_beam_idx : -1;
        }

        // Canvas size with supersampling
        const canvasWidth = (lonSteps - 1) * supersample + 1;
        const canvasHeight = (latSteps - 1) * supersample + 1;
        this.init(canvasWidth, canvasHeight);

        const imageData = this.ctx.createImageData(canvasWidth, canvasHeight);
        const data = imageData.data;

        for (let py = 0; py < canvasHeight; py++) {
            for (let px = 0; px < canvasWidth; px++) {
                const gx = px / supersample;
                const gy = py / supersample;

                const x0 = Math.floor(gx);
                const y0 = Math.floor(gy);
                const x1 = Math.min(x0 + 1, lonSteps - 1);
                const y1 = Math.min(y0 + 1, latSteps - 1);

                const tx = gx - x0;
                const ty = gy - y0;

                // Y-axis inversion: canvas y=0 is top (north), grid index 0 is south
                const invertY0 = latSteps - 1 - y0;
                const invertY1 = latSteps - 1 - y1;

                // Nearest-neighbor for beam index (sharp tessellation boundaries)
                const nearX = Math.max(0, Math.min(lonSteps - 1, Math.round(gx)));
                const nearY = Math.max(0, Math.min(latSteps - 1, Math.round(gy)));
                const invertNearY = latSteps - 1 - nearY;
                const beamIdx = beamValues[invertNearY * lonSteps + nearX];

                // Skip if no serving beam
                if (beamIdx < 0) continue;

                // Get CINR from 4 corners for bilinear interpolation
                const c11 = cinrValues[invertY0 * lonSteps + x0];
                const c21 = cinrValues[invertY0 * lonSteps + x1];
                const c12 = cinrValues[invertY1 * lonSteps + x0];
                const c22 = cinrValues[invertY1 * lonSteps + x1];

                // Get beam indices at 4 corners to detect beam boundaries
                const b11 = beamValues[invertY0 * lonSteps + x0];
                const b21 = beamValues[invertY0 * lonSteps + x1];
                const b12 = beamValues[invertY1 * lonSteps + x0];
                const b22 = beamValues[invertY1 * lonSteps + x1];

                let cinr;
                const allSameBeam = (b11 === b21 && b21 === b12 && b12 === b22 && b11 >= 0);

                if (allSameBeam) {
                    // All corners same beam: safe to bilinear interpolate CINR
                    const validCorners = [c11, c21, c12, c22].filter(v => !isNaN(v) && v > -900);
                    if (validCorners.length === 0) {
                        continue; // No valid CINR data
                    } else if (validCorners.length < 4) {
                        cinr = validCorners.reduce((a, b) => a + b, 0) / validCorners.length;
                    } else {
                        cinr = this.bilinearInterpolate(c11, c21, c12, c22, tx, ty);
                    }
                } else {
                    // Beam boundary: use nearest-neighbor CINR to avoid cross-beam blending
                    cinr = cinrValues[invertNearY * lonSteps + nearX];
                }

                // Skip sentinel or below-threshold CINR
                if (isNaN(cinr) || cinr <= -900 || cinr < cinrFloorDb) continue;

                // Map CINR to opacity: cinrFloorDb → alpha 60, 30 dB → alpha 179
                const t = Math.max(0, Math.min(1, (cinr - cinrFloorDb) / (30 - cinrFloorDb)));
                const alpha = Math.round(60 + t * 119);

                // Get beam base color
                const color = beamIdx < beamColors.length
                    ? beamColors[beamIdx]
                    : { r: 128, g: 128, b: 128 };

                const idx = (py * canvasWidth + px) * 4;
                data[idx] = color.r;
                data[idx + 1] = color.g;
                data[idx + 2] = color.b;
                data[idx + 3] = alpha;
            }
        }

        this.ctx.putImageData(imageData, 0, 0);

        const elapsed = performance.now() - startTime;
        console.log(`[HeatmapGenerator] Generated tessellation ${canvasWidth}x${canvasHeight} in ${elapsed.toFixed(1)}ms`);
        return this.canvas;
    }
};

/**
 * Custom CesiumJS ImageryProvider that passes an HTMLCanvasElement directly
 * to the WebGL texture upload, bypassing the PNG encode/decode round-trip
 * of SingleTileImageryProvider + toDataURL().
 *
 * CesiumJS 1.135.0 accepts HTMLCanvasElement as a valid ImageryTypes return
 * value from requestImage(), so the canvas pixels go straight to the GPU.
 */
class CanvasImageryProvider {
    constructor(options) {
        this._canvas = options.canvas;
        this._rectangle = options.rectangle || Cesium.Rectangle.MAX_VALUE;
        this._tilingScheme = new Cesium.GeographicTilingScheme({
            rectangle: this._rectangle,
            numberOfLevelZeroTilesX: 1,
            numberOfLevelZeroTilesY: 1,
        });
        this._tileWidth = options.canvas.width;
        this._tileHeight = options.canvas.height;
        this._errorEvent = new Cesium.Event();
        this._credit = options.credit || undefined;
    }
    get rectangle() { return this._rectangle; }
    get tileWidth() { return this._tileWidth; }
    get tileHeight() { return this._tileHeight; }
    get maximumLevel() { return 0; }
    get minimumLevel() { return 0; }
    get tilingScheme() { return this._tilingScheme; }
    get tileDiscardPolicy() { return undefined; }
    get errorEvent() { return this._errorEvent; }
    get credit() { return this._credit; }
    get proxy() { return undefined; }
    get hasAlphaChannel() { return true; }
    getTileCredits() { return undefined; }
    requestImage() { return Promise.resolve(this._canvas); }
    pickFeatures() { return undefined; }
}
