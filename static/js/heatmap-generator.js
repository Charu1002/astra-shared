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
                if (!data || data.ok === undefined) {
                    reject(new Error('Worker returned a non-RasterStageResult payload'));
                    return;
                }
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
     * Rasterise a GeoJSON boundary into a mask canvas of the given size.
     *
     * `mapping` says how the raster relates to `bounds` on each axis:
     *  - 'cell'  — Grid mode: the raster covers the rectangle edge to edge, so a
     *              coordinate maps with `* width` (pixel edges on the rectangle).
     *  - 'point' — Interpolated mode: the first and last pixel CENTRES sit on the
     *              rectangle edges, so a coordinate maps with `* (width - 1)`.
     *              An axis with a single pixel has no second centre to span, so it
     *              is mapped cell-wise: that one pixel represents the whole extent
     *              GA-027 gave it. (Point mapping there would collapse the polygon
     *              onto a line and mask the only row away.)
     *
     * Every ring of a polygon is one subpath of one path filled 'evenodd', so
     * interior rings are holes regardless of winding (GA-063).
     * Returns the mask canvas, or null when there is nothing to rasterise.
     */
    _rasteriseBoundaryMask(boundary, bounds, width, height, mapping) {
        if (!boundary || !Array.isArray(boundary.features) || boundary.features.length === 0) return null;
        const latRange = bounds.north - bounds.south;
        const lonRange = bounds.east - bounds.west;
        if (!Number.isFinite(latRange) || !Number.isFinite(lonRange) || latRange <= 0 || lonRange <= 0) return null;
        const xScale = mapping === 'point' && width > 1 ? width - 1 : width;
        const yScale = mapping === 'point' && height > 1 ? height - 1 : height;

        const maskCanvas = document.createElement('canvas');
        maskCanvas.width = width;
        maskCanvas.height = height;
        const maskCtx = maskCanvas.getContext('2d', { willReadFrequently: true });
        maskCtx.fillStyle = 'white';

        for (const feature of boundary.features) {
            if (!feature || !feature.geometry) continue;
            const geomType = feature.geometry.type;
            let polygons;
            if (geomType === 'Polygon') polygons = [feature.geometry.coordinates];
            else if (geomType === 'MultiPolygon') polygons = feature.geometry.coordinates;
            else continue;

            for (const poly of polygons) {
                if (!poly || !poly[0] || poly[0].length < 3) continue;
                maskCtx.beginPath();
                for (const ring of poly) {
                    if (!ring || ring.length < 3) continue;
                    let first = true;
                    for (const coord of ring) {
                        const px = ((coord[0] - bounds.west) / lonRange) * xScale;
                        const py = ((bounds.north - coord[1]) / latRange) * yScale;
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
        return maskCanvas;
    },

    /**
     * Boundary membership per raster pixel: 1 where the mask texel has alpha >= 128
     * (GA-159), else 0. Decided on the mask as rasterised, before any compositing,
     * so it is independent of the colour alpha — a transparent no-data cell inside
     * the AOI is still inside.
     */
    _membershipFromMask(maskCanvas) {
        const width = maskCanvas.width;
        const height = maskCanvas.height;
        const maskPixels = maskCanvas.getContext('2d', { willReadFrequently: true })
            .getImageData(0, 0, width, height).data;
        const membership = new Uint8Array(width * height);
        for (let i = 0; i < membership.length; i++) {
            membership[i] = maskPixels[i * 4 + 3] >= 128 ? 1 : 0;
        }
        return membership;
    },

    /**
     * Anti-aliased boundary mask for the canvas currently in `this.canvas`
     * (Interpolated mode, and the legacy `generate()` entry point).
     *
     * Composites with 'destination-in', so edge pixels keep partial alpha — the
     * anti-aliased fill GA-026 requires Interpolated mode to keep. Also records the
     * membership buffer on `this.insideBoundary` and returns it.
     *
     * @param {Object} boundary - GeoJSON FeatureCollection
     * @param {Object} bounds - {west, south, east, north} the raster is drawn into
     * @param {'point'|'cell'} mapping - see _rasteriseBoundaryMask()
     */
    applyBoundaryMask(boundary, bounds, mapping = 'point') {
        this.insideBoundary = null;
        const maskCanvas = this._rasteriseBoundaryMask(boundary, bounds, this.canvas.width, this.canvas.height,
            mapping === true ? 'cell' : mapping === false ? 'point' : mapping);
        if (!maskCanvas) return null;
        this.insideBoundary = this._membershipFromMask(maskCanvas);
        this.ctx.globalCompositeOperation = 'destination-in';
        this.ctx.drawImage(maskCanvas, 0, 0);
        this.ctx.globalCompositeOperation = 'source-over';
        return this.insideBoundary;
    },

    // Render-path instrumentation. `lastPath` is the observable signal gate G7 checks:
    // worker success is otherwise silent, so its absence cannot be distinguished from
    // the sync path having run. Inspect via HeatmapGenerator.stats in the console.
    stats: { workerRenders: 0, syncRenders: 0, workerFailures: 0, chunkedRenders: 0, lastPath: null, lastRenderMs: 0 },

    // ---------------------------------------------------------------------------------
    // Render pipeline (plan v2.7 §3A). One public entry point, renderRequest(), serves
    // both display modes. Everything before the raster stage is allocation-free, so a
    // malformed payload becomes a named result rather than a browser allocation failure.
    // ---------------------------------------------------------------------------------

    /** GA-062: the clipped edge must lie within this fraction of the cell dimension, per axis. */
    GRID_CLIP_TOLERANCE: 0.10,

    /**
     * Allowance, in pixels, for the rasteriser's coverage estimate differing from an
     * exact half-pixel decision. Chromium/Skia computes anti-aliased coverage on a
     * sub-pixel grid, so a pixel the polygon covers by exactly 50 % can land either
     * side of alpha 128. The allowance is part of the stated model below and is what
     * the A-12 measurement verifies.
     */
    GRID_CLIP_RASTER_ALLOWANCE_PX: 0.1,

    /**
     * Peak live bytes per raster pixel on the Grid path: RGBA pixels (4) + the committed
     * canvas (4) + the mask canvas (4) + the mask readback (4) + membership (1).
     * Admission budgets the peak, not the final canvas.
     */
    GRID_PEAK_BYTES_PER_PIXEL: 17,

    /** §3.4 axis-uniformity tolerance: |actual - (first + i·step)| <= ABS + REL·|step|. */
    AXIS_EPS_ABS: 1e-7,
    AXIS_EPS_REL: 1e-5,

    /** GA-102: never-computed cells are fully transparent. */
    TRANSPARENT: Object.freeze({ r: 0, g: 0, b: 0, a: 0 }),

    /**
     * GA-066: the Grid subdivision factor, derived from the GA-062 tolerance and stated
     * per axis.
     *
     * Model: boundary membership is decided per mask pixel at alpha >= 128, i.e. by
     * whether the polygon covers at least half of that pixel. For a straight edge that
     * is the pixel-centre test, so along either axis — measured at pixel-centre rows and
     * columns — the displayed edge lies within 0.5 px of the true edge, plus the
     * rasteriser allowance. With S pixels per cell on an axis, the error on that axis is
     * at most (0.5 + allowance) / S of the cell dimension. S is therefore the smallest
     * integer with (0.5 + allowance) / S <= tolerance.
     *
     * The two axes use the same tolerance, so today they resolve to the same S — but
     * both are carried separately through admission, the Worker and the chunker so a
     * per-axis tolerance changes one line.
     */
    gridSubdivision(tolerance = this.GRID_CLIP_TOLERANCE, allowancePx = this.GRID_CLIP_RASTER_ALLOWANCE_PX) {
        const perAxis = Math.ceil((0.5 + allowancePx) / tolerance - 1e-9);
        return {
            sLon: perAxis,
            sLat: perAxis,
            tolerance,
            allowancePx,
            model: 'alpha>=128 per mask pixel; edge error <= (0.5 + allowance) px per axis',
        };
    },

    resolveDimensions(bounds, pointCount) {
        const validAxis = (n) => Number.isSafeInteger(n) && n > 0;
        const latSteps = bounds && bounds.latSteps;
        const lonSteps = bounds && bounds.lonSteps;
        if (validAxis(latSteps) && validAxis(lonSteps) && latSteps <= Math.floor(Number.MAX_SAFE_INTEGER / lonSteps)) {
            return { latSteps, lonSteps, declared: true };
        }
        if (validAxis(latSteps) && validAxis(lonSteps)) {
            const side = Math.max(1, Math.ceil(Math.sqrt(Math.max(1, pointCount))));
            return { latSteps: side, lonSteps: side, declared: false };
        }
        if (validAxis(latSteps)) {
            return { latSteps, lonSteps: Math.max(1, Math.ceil(pointCount / latSteps)), declared: false };
        }
        if (validAxis(lonSteps)) {
            return { latSteps: Math.max(1, Math.ceil(pointCount / lonSteps)), lonSteps, declared: false };
        }
        const side = Math.max(1, Math.ceil(Math.sqrt(Math.max(1, pointCount))));
        return { latSteps: side, lonSteps: side, declared: false };
    },

    hasFiniteAdvertisedBounds(bounds) {
        return Boolean(bounds) && ['west', 'east', 'south', 'north']
            .every((key) => Number.isFinite(bounds[key]));
    },

    /**
     * Keep GeoJSON parsing out of the pre-admission render path.  A supplied
     * boundary which has no usable Polygon is a Grid-mode error; treating it
     * as "no boundary" would leak a rectangular raster outside the AOI.
     */
    inspectBoundary(boundary) {
        if (boundary == null) return { kind: 'absent', parts: null };
        const features = boundary.type === 'FeatureCollection' ? boundary.features
            : boundary.type === 'Feature' ? [boundary] : [{ geometry: boundary }];
        if (!Array.isArray(features) || features.length === 0) return { kind: 'absent', parts: null };
        const parts = features.filter((feature) => {
            const geometry = feature && feature.geometry;
            return geometry && (geometry.type === 'Polygon' || geometry.type === 'MultiPolygon') &&
                Array.isArray(geometry.coordinates) && geometry.coordinates.length > 0;
        });
        return parts.length
            ? { kind: 'renderable', parts, featureCollection: { type: 'FeatureCollection', features: parts } }
            : { kind: 'unrenderable', parts: null };
    },

    /**
     * Grid-mode resource admission, before any payload-sized allocation.
     *
     * Tries the GA-066 subdivision first. With a renderable boundary that is also the
     * floor: rendering at a coarser S would miss GA-062, so the render declines
     * explicitly instead (GA-064, `clip_fidelity_unavailable`). With no boundary there
     * is no clipping accuracy to meet (GA-065), so S may drop to 1 to fit the limits.
     */
    admitGridRaster(dims, boundaryRenderable, limits = {}) {
        const target = this.gridSubdivision();
        const positiveInt = (v) => Number.isSafeInteger(v) && v > 0;
        const maxTextureSize = positiveInt(limits.maxTextureSize) ? limits.maxTextureSize : 16384;
        const maxRasterBytes = positiveInt(limits.maxRasterBytes) ? limits.maxRasterBytes : 256 * 1024 * 1024;
        const fits = (s) => {
            const width = dims.lonSteps * s;
            const height = dims.latSteps * s;
            if (!Number.isSafeInteger(width) || !Number.isSafeInteger(height) || width < 1 || height < 1) return 'dimensions';
            if (width > maxTextureSize || height > maxTextureSize) return 'dimensions';
            const bytes = width * height * this.GRID_PEAK_BYTES_PER_PIXEL;
            if (!Number.isSafeInteger(bytes) || bytes > maxRasterBytes) return 'memory';
            return null;
        };
        const floor = boundaryRenderable ? target.sLon : 1;
        for (let s = target.sLon; s >= floor; s--) {
            if (fits(s) === null) {
                return {
                    ok: true, sLon: s, sLat: s, cellPixels: s,
                    width: dims.lonSteps * s, height: dims.latSteps * s,
                    targetSubdivision: target.sLon, meetsClipTolerance: s >= target.sLon,
                };
            }
        }
        const atOne = fits(1);
        if (atOne === 'dimensions') return { ok: false, reason: 'raster_dimensions_unsupported' };
        if (atOne === 'memory') return { ok: false, reason: 'raster_memory_unsupported' };
        return { ok: false, reason: 'clip_fidelity_unavailable' };
    },

    scanAxisSummary(grid, dims) {
        const first = grid[0];
        const lastLonIndex = dims.lonSteps - 1;
        const lastLatIndex = (dims.latSteps - 1) * dims.lonSteps;
        const finitePoint = (p) => Boolean(p) && Number.isFinite(p.lat) && Number.isFinite(p.lon);
        let coordinatesUsable = Array.isArray(grid) && grid.length > 0;
        let anyLatitudeOutsideLegalRange = false;
        let anyLongitudeOutsideLegalRange = false;
        for (const point of grid) {
            if (!finitePoint(point)) coordinatesUsable = false;
            else {
                anyLatitudeOutsideLegalRange ||= point.lat < -90 || point.lat > 90;
                anyLongitudeOutsideLegalRange ||= point.lon < -180 || point.lon > 180;
            }
        }
        // Index 1 of each AXIS, not of the array: longitude's is linear index 1 only
        // when a row has two points; latitude's is linear index lonSteps only when
        // there are two rows. (With lonSteps === 1, grid[1] is the next ROW's point.)
        const secondLonPoint = dims.lonSteps > 1 ? grid[1] : undefined;
        const secondLatPoint = dims.latSteps > 1 ? grid[dims.lonSteps] : undefined;
        const monotonic = coordinatesUsable && grid.every((point, i) => {
            if (i === 0) return true;
            const prev = grid[i - 1];
            const sameRow = Math.floor(i / dims.lonSteps) === Math.floor((i - 1) / dims.lonSteps);
            return sameRow ? point.lon > prev.lon : point.lat > prev.lat;
        });
        return {
            points: grid, coordinatesUsable, anyLatitudeOutsideLegalRange, anyLongitudeOutsideLegalRange,
            firstLat: first && first.lat, firstLon: first && first.lon,
            lastLat: finitePoint(grid[lastLatIndex]) ? grid[lastLatIndex].lat : undefined,
            lastLon: finitePoint(grid[lastLonIndex]) ? grid[lastLonIndex].lon : undefined,
            lastLatPresent: finitePoint(grid[lastLatIndex]), lastLonPresent: finitePoint(grid[lastLonIndex]),
            secondLat: finitePoint(secondLatPoint) ? secondLatPoint.lat : undefined,
            secondLon: finitePoint(secondLonPoint) ? secondLonPoint.lon : undefined,
            secondLatPresent: finitePoint(secondLatPoint), secondLonPresent: finitePoint(secondLonPoint),
            axesMonotonic: monotonic,
            isRowMajorPrefix: Array.isArray(grid) && grid.length <= dims.latSteps * dims.lonSteps,
        };
    },

    resolveEffectiveSpacing(bounds, dims, axes) {
        const positive = (value) => Number.isFinite(value) && value > 0;
        const currentSchema = bounds && bounds.boundsSchemaVersion != null;
        const metaLat = bounds && bounds.effectiveLatStepDeg;
        const metaLon = bounds && bounds.effectiveLonStepDeg;
        if (positive(metaLat) && positive(metaLon)) return { latStep: metaLat, lonStep: metaLon, source: 'metadata' };
        // GA-017: a payload declaring a schema version whose effective* fields are
        // absent or invalid is a producer-contract failure, never a fallback.
        if (currentSchema) return { latStep: NaN, lonStep: NaN, source: 'invalid_current_metadata' };
        let latStep = axes.secondLatPresent ? Math.abs(axes.secondLat - axes.firstLat) : NaN;
        let lonStep = axes.secondLonPresent ? Math.abs(axes.secondLon - axes.firstLon) : NaN;
        let source = 'coordinates';
        const centreLat = () => {
            if (Number.isFinite(axes.lastLat)) return (axes.firstLat + axes.lastLat) / 2;
            if (Number.isFinite(latStep) && dims.latSteps > 1) return (axes.firstLat + axes.firstLat + (dims.latSteps - 1) * latStep) / 2;
            return axes.firstLat;
        };
        const kmPerDegLat = 110.574;
        const lonKmAtLat = () => 111.320 * Math.cos((centreLat() * Math.PI) / 180) + 1e-6;
        if (dims.latSteps === 1 && !positive(latStep) && positive(lonStep)) {
            latStep = lonStep * lonKmAtLat() / kmPerDegLat;
            source = 'coordinate_ratio';
        }
        if (dims.lonSteps === 1 && !positive(lonStep) && positive(latStep)) {
            lonStep = latStep * kmPerDegLat / lonKmAtLat();
            source = 'coordinate_ratio';
        }
        return { latStep, lonStep, source };
    },

    /**
     * Payload-shape rules, evaluated in precedence order: ordering, then spacing, then
     * uniformity — each test is the next one's precondition.
     *
     * The uniformity test is §3.4's positional test applied verbatim, over the indices
     * the payload actually has: it walks the payload's own length and uses each
     * point's DECLARED (row, col) in `first + i·step`, so a truncated prefix is neither
     * read past nor judged against renumbered positions.
     */
    validateGridShape(dims, axes, spacing) {
        if (!axes.isRowMajorPrefix || !axes.axesMonotonic) return { ok: false, reason: 'non_row_major_prefix' };
        if (!Number.isFinite(spacing.latStep) || spacing.latStep <= 0 || !Number.isFinite(spacing.lonStep) || spacing.lonStep <= 0) {
            return { ok: false, reason: 'spacing_unresolvable' };
        }
        const eps = (step) => this.AXIS_EPS_ABS + this.AXIS_EPS_REL * Math.abs(step);
        for (let index = 0; index < axes.points.length; index++) {
            const row = Math.floor(index / dims.lonSteps);
            const col = index % dims.lonSteps;
            const point = axes.points[index];
            if (Math.abs(point.lat - (axes.firstLat + row * spacing.latStep)) > eps(spacing.latStep) ||
                Math.abs(point.lon - (axes.firstLon + col * spacing.lonStep)) > eps(spacing.lonStep)) {
                return { ok: false, reason: 'nonuniform_axis' };
            }
        }
        return { ok: true, reason: null };
    },

    /**
     * The first-to-last actual grid-point rectangle (GA-025), with GA-029's declared
     * endpoints and GA-027's full-cell extent on a single-point axis.
     *
     * Spacing is only needed where it is actually used — to reconstruct a truncated
     * endpoint or to give a single-point axis its extent — so a complete,
     * non-degenerate axis registers even when spacing cannot be resolved.
     * Returns null when registration is impossible (the GA-028 population).
     */
    buildPointBounds(dims, axes, spacing) {
        if (!axes.coordinatesUsable) return null;
        const axisEnd = (first, last, lastPresent, steps, step) => {
            if (steps === 1) return first;
            if (lastPresent) return last;
            return Number.isFinite(step) && step > 0 ? first + (steps - 1) * step : NaN;
        };
        const latLast = axisEnd(axes.firstLat, axes.lastLat, axes.lastLatPresent, dims.latSteps, spacing.latStep);
        const lonLast = axisEnd(axes.firstLon, axes.lastLon, axes.lastLonPresent, dims.lonSteps, spacing.lonStep);
        if (!Number.isFinite(latLast) || !Number.isFinite(lonLast)) return null;
        // On a single-point axis, a symmetric half-cell (GA-027), reduced symmetrically
        // to stay inside the legal range (A-52/A-53), or one-sided and inward when the
        // point sits exactly on the limit (A-54).
        const degenerateExtent = (first, step, limit) => {
            if (!(Number.isFinite(step) && step > 0)) return null;
            if (first >= limit) return [Math.max(-limit, first - step / 2), limit];
            if (first <= -limit) return [-limit, Math.min(limit, first + step / 2)];
            const half = Math.min(step / 2, limit - Math.abs(first));
            return [first - half, first + half];
        };
        const latExtent = dims.latSteps === 1 ? degenerateExtent(axes.firstLat, spacing.latStep, 90) : [axes.firstLat, latLast];
        const lonExtent = dims.lonSteps === 1 ? degenerateExtent(axes.firstLon, spacing.lonStep, 180) : [axes.firstLon, lonLast];
        if (!latExtent || !lonExtent) return null;
        return { west: lonExtent[0], south: latExtent[0], east: lonExtent[1], north: latExtent[1] };
    },

    buildGeometry(dims, axes, spacing) {
        if (!axes.coordinatesUsable || !Number.isFinite(spacing.latStep) || !Number.isFinite(spacing.lonStep)) {
            return { gridUsable: false, gridDegradedReason: 'spacing_unresolvable', registeredBounds: null, pointBounds: null };
        }
        const latLast = axes.lastLatPresent ? axes.lastLat : axes.firstLat + (dims.latSteps - 1) * spacing.latStep;
        const lonLast = axes.lastLonPresent ? axes.lastLon : axes.firstLon + (dims.lonSteps - 1) * spacing.lonStep;
        const pointBounds = this.buildPointBounds(dims, axes, spacing);
        const registeredBounds = {
            west: axes.firstLon - spacing.lonStep / 2, south: axes.firstLat - spacing.latStep / 2,
            east: lonLast + spacing.lonStep / 2, north: latLast + spacing.latStep / 2,
        };
        // A single-row (single-column) grid has no polar (antimeridian) row to crop:
        // its one cell takes the reduced extent both modes share (A-52 – A-54).
        if (pointBounds && dims.latSteps === 1 && (registeredBounds.south < -90 || registeredBounds.north > 90)) {
            registeredBounds.south = pointBounds.south;
            registeredBounds.north = pointBounds.north;
        }
        if (pointBounds && dims.lonSteps === 1 && (registeredBounds.west < -180 || registeredBounds.east > 180)) {
            registeredBounds.west = pointBounds.west;
            registeredBounds.east = pointBounds.east;
        }
        return {
            gridUsable: true,
            gridDegradedReason: null,
            registeredBounds,
            pointBounds,
            firstLat: axes.firstLat, firstLon: axes.firstLon, latSteps: dims.latSteps, lonSteps: dims.lonSteps,
            latStep: spacing.latStep, lonStep: spacing.lonStep,
        };
    },

    resolvePolarCrop(geometry, admission) {
        const b = geometry && geometry.registeredBounds;
        const latStep = geometry && geometry.latStep;
        const latSteps = geometry && geometry.latSteps;
        const firstLat = geometry && geometry.firstLat;
        const sLat = admission && (admission.sLat || admission.cellPixels);
        if (!b || latSteps <= 1 || !Number.isFinite(latStep) || !Number.isFinite(firstLat) ||
            !Number.isSafeInteger(sLat) || sLat < 1) {
            return null;
        }
        const lastLat = firstLat + (latSteps - 1) * latStep;
        let cropNorthRows = 0;
        let cropSouthRows = 0;
        if (b.north > 90) {
            const fNorth = (90 - (lastLat - latStep / 2)) / latStep;
            const keepNorth = Math.max(0, Math.min(sLat, Math.floor(fNorth * sLat)));
            cropNorthRows = sLat - keepNorth;
        }
        if (b.south < -90) {
            const fSouth = ((firstLat + latStep / 2) - (-90)) / latStep;
            const keepSouth = Math.max(0, Math.min(sLat, Math.floor(fSouth * sLat)));
            cropSouthRows = sLat - keepSouth;
        }
        if (cropNorthRows === 0 && cropSouthRows === 0) return null;
        const rowDegrees = latStep / sLat;
        const croppedHeight = admission.height - cropNorthRows - cropSouthRows;
        if (croppedHeight < 1) return null;
        return {
            renderBounds: {
                ...b,
                north: b.north - cropNorthRows * rowDegrees,
                south: b.south + cropSouthRows * rowDegrees,
            },
            croppedHeight,
            cropNorthRows,
            cropSouthRows,
        };
    },

    /**
     * Crop north-at-top Grid pixels to the legal latitude range.  The exact
     * same rows are removed from the source-membership buffer so click
     * ownership cannot disagree with the displayed imagery.
     */
    cropPolarRaster(canvas, insideBoundary, bounds, crop = null) {
        if (!canvas || !bounds || !crop) {
            return { canvas, insideBoundary, renderBounds: bounds };
        }
        const cropNorthRows = crop.cropNorthRows;
        const cropSouthRows = crop.cropSouthRows;
        const height = canvas.height - cropNorthRows - cropSouthRows;
        if (!Number.isSafeInteger(height) || height < 1 || height !== crop.croppedHeight) return null;
        const cropped = document.createElement('canvas');
        cropped.width = canvas.width;
        cropped.height = height;
        const ctx = cropped.getContext('2d', { willReadFrequently: true });
        ctx.drawImage(canvas, 0, cropNorthRows, canvas.width, height, 0, 0, canvas.width, height);
        let membership = null;
        if (insideBoundary) {
            membership = new Uint8Array(canvas.width * height);
            membership.set(insideBoundary.subarray(cropNorthRows * canvas.width,
                (cropNorthRows + height) * canvas.width));
        }
        return {
            canvas: cropped,
            insideBoundary: membership,
            renderBounds: crop.renderBounds,
        };
    },

    /**
     * Single public entry point for both display modes.
     *
     * Resolves to exactly one of:
     *   {status: 'ok' | 'compatibility', mode, canvas, renderBounds, insideBoundary, selection, ...}
     *   {status: 'degraded', mode, reason, details?}
     * and echoes `requestKey` / `renderGeneration` on every result, so the caller can
     * discard a superseded one. It rejects only on a programmer error.
     *
     * `supersample` and `preferWorker` apply to Interpolated mode only; Grid mode derives
     * its own subdivision (GA-066) and chooses its route from the admitted raster size.
     */
    async renderRequest(request) {
        const { grid, bounds, mode = 'interpolated', boundary = null } = request;
        const identity = {};
        if (request.requestKey != null) identity.requestKey = request.requestKey;
        if (request.renderGeneration != null) identity.renderGeneration = request.renderGeneration;
        const degraded = (reason, details = null) => {
            const result = { status: 'degraded', mode, reason };
            if (details != null) result.details = details;
            return Object.assign(result, identity);
        };
        if (mode !== 'grid_actual' && mode !== 'interpolated') return degraded('unknown_mode');
        if (!Array.isArray(grid) || grid.length === 0 || !this.hasFiniteAdvertisedBounds(bounds)) {
            return degraded('invalid_payload');
        }
        const dims = this.resolveDimensions(bounds, grid.length);
        const axes = this.scanAxisSummary(grid, dims);
        const spacing = this.resolveEffectiveSpacing(bounds, dims, axes);
        const validation = this.validateGridShape(dims, axes, spacing);
        const boundaryPlan = this.inspectBoundary(boundary);
        const prepared = { request, grid, bounds, dims, axes, spacing, validation, boundaryPlan, identity, degraded };
        return mode === 'grid_actual' ? this._renderGridActual(prepared) : this._renderInterpolated(prepared);
    },

    // --- Grid (Actual Values) --------------------------------------------------------

    async _renderGridActual(prepared) {
        const { request, grid, bounds, dims, axes, spacing, validation, boundaryPlan, identity, degraded } = prepared;
        const limits = request.limits || {};
        if (!dims.declared) return degraded('invalid_dimensions');
        if (grid.length > dims.latSteps * dims.lonSteps) return degraded('point_count_exceeds_dimensions');
        if (bounds.west < -180 || bounds.east > 180 || bounds.south < -90 || bounds.north > 90) {
            return degraded('gross_aoi_unsupported');
        }
        if (!axes.coordinatesUsable) return degraded('invalid_coordinates');
        if (axes.anyLatitudeOutsideLegalRange) return degraded('grid_point_outside_pole');
        if (axes.anyLongitudeOutsideLegalRange) return degraded('antimeridian_unsupported');
        if (spacing.source === 'invalid_current_metadata') {
            return degraded('spacing_metadata_invalid',
                'bounds declare a schema version but effectiveLatStepDeg / effectiveLonStepDeg are missing or invalid');
        }
        if (!validation.ok) return degraded(validation.reason);
        if (boundaryPlan.kind === 'unrenderable') return degraded('boundary_unrenderable');
        const geometry = this.buildGeometry(dims, axes, spacing);
        if (!geometry.gridUsable) return degraded(geometry.gridDegradedReason);
        if (geometry.registeredBounds.west < -180 || geometry.registeredBounds.east > 180) {
            return degraded('antimeridian_unsupported');
        }
        const boundaryRenderable = boundaryPlan.kind === 'renderable';
        const admission = this.admitGridRaster(dims, boundaryRenderable, limits);
        if (!admission.ok) return degraded(admission.reason);
        const crop = this.resolvePolarCrop(geometry, admission);

        // First allocation. Never-computed cells stay NaN (GA-102).
        const values = this.buildGridValues(grid, dims, request.dataField || null);
        const colour = this.gridCellColour(request.colorFunc ||
            ((value) => this.receivedPowerToRgba(value)));
        const boundaryFc = boundaryRenderable ? boundaryPlan.featureCollection : null;

        let stage = null;
        const syncBudget = Number.isSafeInteger(limits.syncRasterPixelBudget) ? limits.syncRasterPixelBudget : 262144;
        if (admission.width * admission.height <= syncBudget) {
            stage = this._gridStageSync(values, dims, admission, colour, boundaryFc, geometry.registeredBounds, identity);
            this.stats.syncRenders++;
            this.stats.lastPath = 'sync-grid';
        } else {
            if (request.workerOpts && !this._workerBusy && this._getWorker()) {
                try {
                    stage = await this._renderInWorker(values, dims.latSteps, dims.lonSteps, admission.sLon, {
                        ...request.workerOpts,
                        gridActual: true,
                        sLon: admission.sLon,
                        sLat: admission.sLat,
                        boundary: boundaryFc,
                        boundaryBounds: geometry.registeredBounds,
                        requestKey: request.requestKey,
                        renderGeneration: request.renderGeneration,
                    });
                    if (stage.ok) {
                        this.stats.workerRenders++;
                        this.stats.lastPath = 'worker-grid';
                    } else if (stage.reason === 'worker_capability_unavailable') {
                        // "Worker alone" capability row (plan §3.7.3): no OffscreenCanvas
                        // for the mask. A routing miss, not a failure — use the chunker.
                        stage = null;
                    }
                } catch (error) {
                    this.stats.workerFailures++;
                    stage = null;   // transport failure: the yielding chunker is the fallback
                }
            }
            if (!stage) {
                stage = await this._gridStageChunked(values, dims, admission, colour, boundaryFc,
                    geometry.registeredBounds, request);
                this.stats.chunkedRenders++;
                this.stats.lastPath = 'chunked-grid';
            }
        }
        // Absent identity echoes as absent: compare null-normalised, so a request with no
        // key is not mistaken for a mismatch with one whose key is ''.
        const sameIdentity = (a, b) => (a ?? null) === (b ?? null);
        if (!sameIdentity(stage.requestKey, request.requestKey) || !sameIdentity(stage.renderGeneration, request.renderGeneration)) {
            return degraded('render_identity_mismatch', 'Raster stage returned identity for a different request');
        }
        if (!stage.ok) return degraded(stage.reason || 'raster_stage_failed', stage.details);

        this.init(stage.width, stage.height);
        const imageData = this.ctx.createImageData(stage.width, stage.height);
        imageData.data.set(stage.pixels);
        this.ctx.putImageData(imageData, 0, 0);
        const cropped = this.cropPolarRaster(this.canvas, stage.insideBoundary || null, geometry.registeredBounds, crop);
        if (!cropped) return degraded('polar_crop_empty');
        this.canvas = cropped.canvas;
        this.insideBoundary = cropped.insideBoundary;
        return Object.assign({
            status: 'ok',
            mode: 'grid_actual',
            canvas: cropped.canvas,
            renderBounds: cropped.renderBounds,
            insideBoundary: cropped.insideBoundary,
            maskMapping: 'cell',
            rasterWidth: cropped.canvas.width,
            rasterHeight: cropped.canvas.height,
            sLon: admission.sLon,
            sLat: admission.sLat,
            geometry,
            dims,
            spacing,
            route: this.stats.lastPath,
            selection: {
                kind: 'grid',
                dims,
                gridLength: grid.length,
                registeredBounds: geometry.registeredBounds,
                firstLat: geometry.firstLat,
                firstLon: geometry.firstLon,
                latStep: geometry.latStep,
                lonStep: geometry.lonStep,
            },
        }, identity);
    },

    /** Value array for Grid mode: NaN marks a never-computed position (GA-102). */
    buildGridValues(grid, dims, dataField) {
        const values = new Float32Array(dims.latSteps * dims.lonSteps);
        values.fill(NaN);
        const n = Math.min(grid.length, values.length);
        for (let i = 0; i < n; i++) values[i] = this.pointValue(grid[i], dataField);
        return values;
    },

    /** Grid colour: never-computed is transparent; everything else is the metric's colour. */
    gridCellColour(colorFunc) {
        return (value) => (Number.isNaN(value) ? this.TRANSPARENT : colorFunc(value));
    },

    /**
     * Paint Grid rows [rowFrom, rowTo) of the north-at-top raster: one colour lookup
     * per cell, filled into its sLon × sLat block. Row index is the raster's cell row
     * (0 = northernmost), so row r shows latitude row latSteps - 1 - r (A-06).
     */
    paintGridRows(pixels, values, dims, sLon, sLat, colour, rowFrom = 0, rowTo = dims.latSteps) {
        const width = dims.lonSteps * sLon;
        for (let cellRow = rowFrom; cellRow < rowTo; cellRow++) {
            const latRow = dims.latSteps - 1 - cellRow;
            for (let col = 0; col < dims.lonSteps; col++) {
                const c = colour(values[latRow * dims.lonSteps + col]);
                for (let dy = 0; dy < sLat; dy++) {
                    let o = ((cellRow * sLat + dy) * width + col * sLon) * 4;
                    for (let dx = 0; dx < sLon; dx++, o += 4) {
                        pixels[o] = c.r;
                        pixels[o + 1] = c.g;
                        pixels[o + 2] = c.b;
                        pixels[o + 3] = c.a;
                    }
                }
            }
        }
    },

    /**
     * Grid clip, binarised: pixels outside the boundary become fully transparent and
     * pixels inside keep their colour (GA-061). The same rule is applied by the Worker,
     * so every route produces the same image (plan §6.10 item 20).
     */
    _gridMembership(boundaryFc, registeredBounds, width, height) {
        if (!boundaryFc) return null;
        const maskCanvas = this._rasteriseBoundaryMask(boundaryFc, registeredBounds, width, height, 'cell');
        if (!maskCanvas) return new Uint8Array(width * height);   // nothing inside
        return this._membershipFromMask(maskCanvas);
    },

    applyMembershipToPixels(pixels, membership) {
        if (!membership) return;
        for (let i = 0; i < membership.length; i++) {
            if (membership[i] !== 1) pixels[i * 4 + 3] = 0;
        }
    },

    _gridStageSync(values, dims, admission, colour, boundaryFc, registeredBounds, identity) {
        try {
            const pixels = new Uint8ClampedArray(admission.width * admission.height * 4);
            this.paintGridRows(pixels, values, dims, admission.sLon, admission.sLat, colour);
            const membership = this._gridMembership(boundaryFc, registeredBounds, admission.width, admission.height);
            this.applyMembershipToPixels(pixels, membership);
            return Object.assign({
                ok: true, pixels, width: admission.width, height: admission.height,
                sLon: admission.sLon, sLat: admission.sLat, insideBoundary: membership,
            }, { requestKey: identity.requestKey, renderGeneration: identity.renderGeneration });
        } catch (error) {
            return {
                ok: false, reason: 'raster_allocation_failed', details: String(error && error.message || error),
                requestKey: identity.requestKey, renderGeneration: identity.renderGeneration,
            };
        }
    },

    async _gridStageChunked(values, dims, admission, colour, boundaryFc, registeredBounds, request) {
        if (typeof GridChunkedRenderer === 'undefined') {
            // Without the yielding renderer, render synchronously rather than fail.
            return this._gridStageSync(values, dims, admission, colour, boundaryFc, registeredBounds,
                { requestKey: request.requestKey, renderGeneration: request.renderGeneration });
        }
        const stage = await GridChunkedRenderer.render({
            values, dims, sLon: admission.sLon, sLat: admission.sLat, colour,
            paintRows: (pixels, rowFrom, rowTo) =>
                this.paintGridRows(pixels, values, dims, admission.sLon, admission.sLat, colour, rowFrom, rowTo),
            requestKey: request.requestKey, renderGeneration: request.renderGeneration,
        });
        if (!stage.ok) return stage;
        const membership = this._gridMembership(boundaryFc, registeredBounds, stage.width, stage.height);
        this.applyMembershipToPixels(stage.pixels, membership);
        stage.insideBoundary = membership;
        return stage;
    },

    // --- Interpolated ----------------------------------------------------------------

    /**
     * GA-025 – GA-029 registration for Interpolated mode, or the reason it is
     * impossible — in which case GA-028's compatibility path renders on the advertised
     * extent. Only the conditions that make the actual-axis rectangle unconstructible
     * or meaningless route to compatibility: a non-uniform axis still has true
     * positional extrema, so it registers normally (§6.2).
     */
    resolveInterpolatedRegistration(dims, axes, spacing, validation) {
        if (!dims.declared) return { ok: false, reason: 'dimensions_inferred' };
        if (!axes.coordinatesUsable) return { ok: false, reason: 'coordinates_unusable' };
        if (axes.anyLatitudeOutsideLegalRange || axes.anyLongitudeOutsideLegalRange) {
            return { ok: false, reason: 'coordinates_outside_legal_range' };
        }
        if (!axes.isRowMajorPrefix || !axes.axesMonotonic || validation.reason === 'non_row_major_prefix') {
            return { ok: false, reason: 'ordering_unverifiable' };
        }
        const pointBounds = this.buildPointBounds(dims, axes, spacing);
        if (!pointBounds) return { ok: false, reason: 'spacing_unresolvable' };
        return { ok: true, pointBounds };
    },

    /** Value array for Interpolated mode — the legacy extraction, unchanged (GA-023). */
    buildInterpolatedValues(grid, dims, dataField) {
        const values = new Float32Array(dims.latSteps * dims.lonSteps);
        values.fill(NaN);
        for (let i = 0; i < grid.length && i < dims.latSteps * dims.lonSteps; i++) {
            values[i] = this.pointValue(grid[i], dataField);
        }
        return values;
    },

    /**
     * The legacy bilinear pixel loop, moved here unchanged so both entry points share
     * one copy. Raster is point-aligned: (lonSteps - 1)·S + 1 by (latSteps - 1)·S + 1.
     */
    paintInterpolated(values, latSteps, lonSteps, supersample, colorFunc) {
        const canvasWidth = (lonSteps - 1) * supersample + 1;
        const canvasHeight = (latSteps - 1) * supersample + 1;
        const data = new Uint8ClampedArray(canvasWidth * canvasHeight * 4);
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

                // Canvas y=0 is top, but the grid has lat increasing upward, so invert y.
                const invertY0 = latSteps - 1 - y0;
                const invertY1 = latSteps - 1 - y1;

                const q11 = values[invertY0 * lonSteps + x0];
                const q21 = values[invertY0 * lonSteps + x1];
                const q12 = values[invertY1 * lonSteps + x0];
                const q22 = values[invertY1 * lonSteps + x1];

                let receivedPower;
                const validCorners = [q11, q21, q12, q22].filter(v => !isNaN(v) && v > -900);

                if (validCorners.length === 0) {
                    receivedPower = -999;
                } else if (validCorners.length < 4) {
                    // Some corners invalid - use average of valid corners (nearest-neighbor fallback)
                    receivedPower = validCorners.reduce((a, b) => a + b, 0) / validCorners.length;
                } else {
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
        return { pixels: data, width: canvasWidth, height: canvasHeight };
    },

    async _renderInterpolated(prepared) {
        const { request, grid, bounds, dims, axes, spacing, validation, boundaryPlan, identity, degraded } = prepared;
        const supersample = Math.max(1, Math.floor(Number(request.supersample) || 4));
        const registration = this.resolveInterpolatedRegistration(dims, axes, spacing, validation);
        const advertised = { west: bounds.west, south: bounds.south, east: bounds.east, north: bounds.north };
        const renderBounds = registration.ok ? registration.pointBounds : advertised;
        const values = this.buildInterpolatedValues(grid, dims, request.dataField || null);

        let stage = null;
        if (request.preferWorker && request.workerOpts && !this._workerBusy && this._getWorker()) {
            try {
                const t0 = performance.now();
                const result = await this._renderInWorker(values, dims.latSteps, dims.lonSteps, supersample, {
                    ...request.workerOpts,
                    gridActual: false,
                    requestKey: request.requestKey,
                    renderGeneration: request.renderGeneration,
                });
                if (result.ok) {
                    stage = result;
                    this.stats.workerRenders++;
                    this.stats.lastPath = 'worker';
                    this.stats.lastRenderMs = performance.now() - t0;
                }
            } catch (error) {
                this.stats.workerFailures++;
            }
        }
        if (!stage) {
            try {
                stage = this.paintInterpolated(values, dims.latSteps, dims.lonSteps, supersample, request.colorFunc || null);
            } catch (error) {
                return degraded('raster_allocation_failed', String(error && error.message || error));
            }
            this.stats.syncRenders++;
            this.stats.lastPath = 'sync';
        }

        this.init(stage.width, stage.height);
        const imageData = this.ctx.createImageData(stage.width, stage.height);
        imageData.data.set(stage.pixels);
        this.ctx.putImageData(imageData, 0, 0);
        // GA-026: the mask is anchored on the same rectangle as the raster, point-aligned
        // and anti-aliased. On the compatibility path that rectangle is the advertised
        // extent — exactly as before this feature.
        const insideBoundary = boundaryPlan.kind === 'renderable'
            ? this.applyBoundaryMask(boundaryPlan.featureCollection, renderBounds, 'point')
            : null;

        const dense = grid.length >= dims.latSteps * dims.lonSteps;
        let lat1d = null;
        let lon1d = null;
        if (registration.ok && dense) {
            // Search axes from the ACTUAL coordinates (np.arange need not end on the
            // advertised edge), so a click resolves to the true nearest point.
            lat1d = new Float64Array(dims.latSteps);
            lon1d = new Float64Array(dims.lonSteps);
            for (let i = 0; i < dims.latSteps; i++) lat1d[i] = grid[i * dims.lonSteps].lat;
            for (let j = 0; j < dims.lonSteps; j++) lon1d[j] = grid[j].lon;
        }
        const result = {
            status: registration.ok ? 'ok' : 'compatibility',
            mode: 'interpolated',
            canvas: this.canvas,
            renderBounds,
            insideBoundary,
            maskMapping: 'point',
            rasterWidth: stage.width,
            rasterHeight: stage.height,
            supersample,
            dims,
            spacing,
            route: this.stats.lastPath,
            selection: {
                kind: 'interpolated',
                registration: registration.ok ? 'registered' : 'storage',
                dims,
                gridLength: grid.length,
                lat1d,
                lon1d,
                firstLat: axes.firstLat,
                firstLon: axes.firstLon,
                latStep: spacing.latStep,
                lonStep: spacing.lonStep,
                supersample,
            },
        };
        if (!registration.ok) result.compatibilityReason = registration.reason;
        return Object.assign(result, identity);
    },

    // --- Selection (GA-150 – GA-159) -------------------------------------------------

    /**
     * What a click at (lat, lon) selects on a committed render result. Pure — no DOM —
     * so the viewer and the tests share one implementation.
     *
     * Returns one of:
     *   {kind: 'none'}                       report nothing (GA-152)
     *   {kind: 'point', index, point}        report this grid point (GA-150/151)
     *   {kind: 'no_data', row, col, lat, lon}  "no result available" (GA-155)
     */
    resolveSelection(result, grid, lat, lon) {
        const none = { kind: 'none' };
        if (!result || !result.selection || !Array.isArray(grid) ||
            (result.status !== 'ok' && result.status !== 'compatibility') ||
            !Number.isFinite(lat) || !Number.isFinite(lon)) {
            return none;
        }
        return result.selection.kind === 'grid'
            ? this._selectGridCell(result, grid, lat, lon)
            : this._selectInterpolatedSample(result, grid, lat, lon);
    },

    _selectGridCell(result, grid, lat, lon) {
        const none = { kind: 'none' };
        const s = result.selection;
        const rb = result.renderBounds;
        // Outside the displayed (edge-extended, polar-cropped) rectangle: no cell.
        if (!(lon >= rb.west && lon <= rb.east && lat >= rb.south && lat <= rb.north)) return none;
        // GA-159: membership from the source mask texel nearest the cursor.
        if (result.insideBoundary && !this._cellTexelInside(result, lat, lon)) return none;
        // GA-150: cell ownership on the registered axis — the cell's own point, not a
        // nearest-point search.
        const reg = s.registeredBounds;
        const clampIndex = (i, n) => Math.min(n - 1, Math.max(0, i));
        const col = clampIndex(Math.floor((lon - reg.west) / (reg.east - reg.west) * s.dims.lonSteps), s.dims.lonSteps);
        const row = clampIndex(Math.floor((lat - reg.south) / (reg.north - reg.south) * s.dims.latSteps), s.dims.latSteps);
        const index = row * s.dims.lonSteps + col;
        if (index >= grid.length) {
            return {
                kind: 'no_data', row, col,
                lat: s.firstLat + row * s.latStep, lon: s.firstLon + col * s.lonStep,
            };
        }
        return { kind: 'point', index, point: grid[index] };
    },

    _cellTexelInside(result, lat, lon) {
        const rb = result.renderBounds;
        const w = result.rasterWidth;
        const h = result.rasterHeight;
        const x = Math.min(w - 1, Math.max(0, Math.floor((lon - rb.west) / (rb.east - rb.west) * w)));
        const y = Math.min(h - 1, Math.max(0, Math.floor((rb.north - lat) / (rb.north - rb.south) * h)));
        return result.insideBoundary[y * w + x] === 1;
    },

    /** Nearest texel to the cursor on a point-aligned raster (GA-159).
     *
     * Plan §3.8's margin branch: when selection has already resolved to a
     * grid point within the half-cell gate, but the cursor lies just outside
     * the first/last displayed Interpolated texel, use that resolved point's
     * mask texel. This keeps boundary behaviour consistent with the
     * no-boundary half-cell gate at the edge of the actual axis.
     */
    _pointTexelInside(result, lat, lon, fallbackIndex = null) {
        const b = result.renderBounds;
        const w = result.rasterWidth;
        const h = result.rasterHeight;
        // A single-pixel axis represents the whole extent GA-027 gave it.
        const x = w <= 1 ? 0 : Math.round((lon - b.west) / (b.east - b.west) * (w - 1));
        const y = h <= 1 ? 0 : Math.round((b.north - lat) / (b.north - b.south) * (h - 1));
        if (x < 0 || x >= w || y < 0 || y >= h) {
            return Number.isInteger(fallbackIndex) ? this._storageTexelInside(result, fallbackIndex) : false;
        }
        return result.insideBoundary[y * w + x] === 1;
    },

    /** GA-158: membership by the sample's storage position in the value array. */
    _storageTexelInside(result, index) {
        const s = result.selection;
        const row = Math.floor(index / s.dims.lonSteps);
        const col = index % s.dims.lonSteps;
        if (row >= s.dims.latSteps) return false;
        const x = col * s.supersample;
        const y = (s.dims.latSteps - 1 - row) * s.supersample;
        if (x >= result.rasterWidth || y >= result.rasterHeight) return false;
        return result.insideBoundary[y * result.rasterWidth + x] === 1;
    },

    _nearestIndex(sorted, target) {
        let lo = 0;
        let hi = sorted.length - 1;
        while (lo < hi) {
            const mid = (lo + hi) >> 1;
            if (sorted[mid] < target) lo = mid + 1;
            else hi = mid;
        }
        if (lo > 0 && Math.abs(sorted[lo - 1] - target) < Math.abs(sorted[lo] - target)) return lo - 1;
        return lo;
    },

    _selectInterpolatedSample(result, grid, lat, lon) {
        const none = { kind: 'none' };
        const s = result.selection;
        let index = -1;
        if (s.lat1d && s.lon1d) {
            index = this._nearestIndex(s.lat1d, lat) * s.dims.lonSteps + this._nearestIndex(s.lon1d, lon);
        } else {
            let best = Infinity;
            for (let i = 0; i < grid.length; i++) {
                const p = grid[i];
                if (!p || !Number.isFinite(p.lat) || !Number.isFinite(p.lon)) continue;
                const d = (p.lat - lat) * (p.lat - lat) + (p.lon - lon) * (p.lon - lon);
                if (d < best) { best = d; index = i; }
            }
        }
        const point = index >= 0 ? grid[index] : null;
        const hasSpacing = Number.isFinite(s.latStep) && s.latStep > 0 && Number.isFinite(s.lonStep) && s.lonStep > 0;
        let withinGate = false;
        if (point) {
            const dlat = point.lat - lat;
            const dlon = point.lon - lon;
            // GA-153 when the effective cell is known; otherwise GA-157's pre-existing
            // fixed threshold, so selection is not removed where the data cannot support it.
            withinGate = hasSpacing
                ? Math.abs(dlat) <= s.latStep / 2 && Math.abs(dlon) <= s.lonStep / 2
                : dlat * dlat + dlon * dlon < 0.5;
        }
        const registered = s.registration === 'registered';
        if (!withinGate) {
            // GA-155: a declared position the payload never reached reports "no result
            // available" — not nothing, and not a neighbour's value.
            if (registered && hasSpacing) {
                const row = Math.round((lat - s.firstLat) / s.latStep);
                const col = Math.round((lon - s.firstLon) / s.lonStep);
                if (row >= 0 && row < s.dims.latSteps && col >= 0 && col < s.dims.lonSteps &&
                    row * s.dims.lonSteps + col >= s.gridLength &&
                    (!result.insideBoundary || this._pointTexelInside(result, lat, lon, row * s.dims.lonSteps + col))) {
                    return {
                        kind: 'no_data', row, col,
                        lat: s.firstLat + row * s.latStep, lon: s.firstLon + col * s.lonStep,
                    };
                }
            }
            return none;
        }
        if (result.insideBoundary) {
            const inside = registered ? this._pointTexelInside(result, lat, lon, index) : this._storageTexelInside(result, index);
            if (!inside) return none;
        }
        return { kind: 'point', index, point };
    },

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
     * Legacy entry point: Interpolated raster on the ADVERTISED rectangle, mask on the
     * same. The viewer now renders through renderRequest(); this remains for direct
     * callers and shares its pixel loop, so the two cannot drift.
     *
     * Dimensions come from resolveDimensions() (GA-018/019): an invalid declared value
     * — a numeric string, a fraction, a negative — never reaches the allocator.
     *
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

        const dims = this.resolveDimensions(bounds, grid.length);
        const values = this.buildInterpolatedValues(grid, dims, dataField);
        const { pixels, width, height } = this.paintInterpolated(values, dims.latSteps, dims.lonSteps, supersample, colorFunc);
        this.init(width, height);
        const imageData = this.ctx.createImageData(width, height);
        imageData.data.set(pixels);
        this.ctx.putImageData(imageData, 0, 0);

        if (boundary) {
            this.applyBoundaryMask(boundary, bounds, 'point');
        }

        const elapsed = performance.now() - startTime;
        console.log(`[HeatmapGenerator] Generated ${width}x${height} canvas in ${elapsed.toFixed(1)}ms`);
        return this.canvas;
    },

    /**
     * Async variant of generate() — runs the pixel loop in a Web Worker when available,
     * falling back to the synchronous implementation on older browsers.
     * Returns a Promise<HTMLCanvasElement|null>.
     *
     * A custom colorFunc is not supported via worker path (falls back to sync).
     */
    // workerOpts: { mode: 'rx'|'cinr', scaleMin, scaleMax, cinrFloorDb }
    // Required to use the worker path — carries color params that can't cross thread boundaries as functions.
    async generateAsync(grid, bounds, supersample = 4, boundary = null, dataField = null, colorFunc = null, workerOpts = null) {
        if (!grid || grid.length === 0 || !bounds) return null;
        const dims = this.resolveDimensions(bounds, grid.length);

        if (workerOpts && !this._workerBusy && this._getWorker()) {
            const receivedPowerGrid = this.buildInterpolatedValues(grid, dims, dataField);
            const t0 = performance.now();
            try {
                const { pixels, width, height, ok, reason, details } = await this._renderInWorker(
                    receivedPowerGrid, dims.latSteps, dims.lonSteps, supersample, workerOpts
                );
                if (!ok) throw new Error(details || reason || 'Worker raster stage failed');
                this.init(width, height);
                const imageData = this.ctx.createImageData(width, height);
                imageData.data.set(pixels);
                this.ctx.putImageData(imageData, 0, 0);
                if (boundary) this.applyBoundaryMask(boundary, bounds, 'point');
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
