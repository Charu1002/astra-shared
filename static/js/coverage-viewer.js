/**
 * Coverage Viewer - Main JavaScript for coverage prediction visualization
 * Handles both synthetic (pre-computed playback) and live (polling) modes
 */

(function() {
    'use strict';

    // === Animation Debug Instrumentation ===
    // Activated via ?debug=animation URL parameter. Zero overhead when disabled.
    const ANIM_DEBUG = new URLSearchParams(window.location.search).get('debug') === 'animation';

    const METRICS_HISTORY_MAX = 500; // Ring buffer limit

    const debugMetrics = ANIM_DEBUG ? {
        // Fetch tracking
        fetchCount: 0,
        fetchTotalMs: 0,
        fetchMinMs: Infinity,
        fetchMaxMs: 0,
        lastFetchMs: 0,
        lastServerMs: 0,
        lastRenderMs: 0,
        lastPayloadBytes: 0,
        lastGridPoints: 0,
        fetchHistory: [],       // ring buffer: {idx, fetchMs, serverMs, renderMs, ts}

        // Skip / guard tracking
        guardRejects: 0,
        guardRejectHistory: [],  // ring buffer: {idx, ts}

        // Cache tracking
        cacheHits: 0,
        cacheMisses: 0,
        redundantFetches: 0,
        fetchedIndices: new Set(),

        // Tick tracking
        tickCount: 0,
        lastTickTime: 0,
        tickIntervalMs: 0,
        lastTickIndex: -1,
        skippedIndices: 0,
        displayedCount: 0,

        // Prefetch tracking
        prefetchDone: false,

        // Live poll tracking
        pollCount: 0,
        pollTotalMs: 0,
        pollLastMs: 0,
        pollLastRenderMs: 0,
        stalePolls: 0,
        lastPollGrid: null,

        // Issues
        maxInFlight: 0,
        outOfOrder: 0,
        pollOverlaps: 0,
    } : null;

    function debugLog(category, msg, data) {
        if (!ANIM_DEBUG) return;
        if (data !== undefined) {
            console.log(`[ANIM-DEBUG][${category}] ${msg}`, data);
        } else {
            console.log(`[ANIM-DEBUG][${category}] ${msg}`);
        }
    }

    function pushRingBuffer(arr, item) {
        arr.push(item);
        if (arr.length > METRICS_HISTORY_MAX) arr.shift();
    }

    function hasFiniteNumber(value) {
        return value !== null && value !== undefined && Number.isFinite(Number(value));
    }

    function escapeHtml(value) {
        return String(value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function formatFixed(value, digits, suffix) {
        return hasFiniteNumber(value) ? `${Number(value).toFixed(digits)}${suffix || ''}` : 'N/A';
    }

    function formatSci(value) {
        return hasFiniteNumber(value) ? Number(value).toExponential(3) : 'N/A';
    }

    function formatRate(value, unit) {
        if (!hasFiniteNumber(value)) return 'N/A';
        const absValue = Math.abs(Number(value));
        if (absValue >= 1e9) return `${(Number(value) / 1e9).toFixed(3)} G${unit}`;
        if (absValue >= 1e6) return `${(Number(value) / 1e6).toFixed(3)} M${unit}`;
        if (absValue >= 1e3) return `${(Number(value) / 1e3).toFixed(3)} k${unit}`;
        return `${Number(value).toFixed(3)} ${unit}`;
    }

    function addTextMetric(lines, label, value) {
        if (value !== null && value !== undefined && value !== '') {
            lines.push(`<div class="coords">${label}: ${escapeHtml(value)}</div>`);
        }
    }

    function addNumberMetric(lines, label, value, digits, suffix) {
        if (value !== null && value !== undefined) {
            lines.push(`<div class="coords">${label}: ${formatFixed(value, digits, suffix)}</div>`);
        }
    }

    function addDigitalLinkMetrics(lines, point) {
        addTextMetric(lines, 'Modulation', point.modulation);
        addNumberMetric(lines, 'Code Rate', point.code_rate, 3, '');
        if (point.data_rate_bps !== null && point.data_rate_bps !== undefined) {
            lines.push(`<div class="coords">Data Rate: ${formatRate(point.data_rate_bps, 'bps')}</div>`);
        }
        if (point.symbol_rate_baud !== null && point.symbol_rate_baud !== undefined) {
            lines.push(`<div class="coords">Symbol Rate: ${formatRate(point.symbol_rate_baud, 'baud')}</div>`);
        }
        addNumberMetric(lines, 'Eb/N0', point.eb_n0_db, 1, ' dB');
        if (point.ber !== null && point.ber !== undefined) {
            lines.push(`<div class="coords">BER: ${formatSci(point.ber)}</div>`);
        }
        const codedBer = point.ber_coded !== undefined ? point.ber_coded : point.ber_coded_approx;
        if (codedBer !== null && codedBer !== undefined) {
            lines.push(`<div class="coords">Coded BER: ${formatSci(codedBer)}</div>`);
        }
    }

    function addPfdMetrics(lines, point) {
        const pfdLimitBand = point.pfd_limit_band;
        if (pfdLimitBand !== 'none') {
            addTextMetric(lines, 'PFD Limit Band', pfdLimitBand);
        }
        if (point.pfd_ref_bw_hz !== null && point.pfd_ref_bw_hz !== undefined) {
            lines.push(`<div class="coords">PFD Ref BW: ${formatRate(point.pfd_ref_bw_hz, 'Hz')}</div>`);
        }
        addNumberMetric(lines, 'PFD', point.pfd_dbw_m2, 3, ' dBW/m\u00B2');
        addNumberMetric(lines, 'Atmospheric PFD', point.pfd_atm_dbw_m2, 3, ' dBW/m\u00B2');
        addNumberMetric(lines, 'Spectral PFD', point.pfd_ref_dbw_m2, 3, ' dBW/m\u00B2');
        if (point.pfd_limit_dbw_m2 !== null && point.pfd_limit_dbw_m2 !== undefined) {
            lines.push(`<div class="coords">PFD Limit: ${formatFixed(point.pfd_limit_dbw_m2, 3, ' dBW/m\u00B2')}</div>`);
        } else if (point.pfd_dbw_m2 !== null && point.pfd_dbw_m2 !== undefined) {
            lines.push('<div class="coords">PFD Limit: No limit selected</div>');
        }
        if (point.pfd_margin_db !== null && point.pfd_margin_db !== undefined) {
            lines.push(`<div class="coords">PFD Margin: ${formatFixed(point.pfd_margin_db, 3, ' dB')}</div>`);
        }
    }

    function createDebugOverlay() {
        const overlay = document.createElement('div');
        overlay.id = 'anim-debug-overlay';
        overlay.style.cssText = [
            'position:fixed', 'bottom:10px', 'right:10px', 'z-index:99999',
            'width:340px', 'max-height:420px', 'overflow-y:auto',
            'background:rgba(0,0,0,0.85)', 'color:#33ff33',
            'font:11px/1.4 "Consolas","Courier New",monospace',
            'padding:10px', 'border-radius:6px',
            'border:1px solid rgba(51,255,51,0.3)',
            'pointer-events:auto', 'user-select:text',
        ].join(';');
        document.body.appendChild(overlay);
        return overlay;
    }

    function updateDebugOverlay(overlay, numTimesteps) {
        if (!ANIM_DEBUG || !overlay) return;
        const m = debugMetrics;
        const avgFetch = m.fetchCount > 0 ? (m.fetchTotalMs / m.fetchCount).toFixed(1) : '—';
        const cachedCount = typeof timestepCache !== 'undefined' ? Object.keys(timestepCache).length : 0;
        const pendingCount = typeof pendingFetches !== 'undefined' ? pendingFetches.size : 0;
        const totalDisplayed = m.displayedCount;
        const totalRequested = totalDisplayed + m.guardRejects;
        const skipPct = totalRequested > 0 ? ((m.guardRejects / totalRequested) * 100).toFixed(0) : '0';

        const issueColor = (m.guardRejects + m.outOfOrder + m.pollOverlaps) > 0 ? '#ff4444' : '#33ff33';

        overlay.innerHTML = `
<div style="display:flex;justify-content:space-between;margin-bottom:4px">
  <b style="color:#00bcd4">ANIM-DEBUG (coverage)</b>
  <span style="cursor:pointer;color:#888" onclick="this.parentElement.parentElement.remove()" title="Close">[X]</span>
</div>
<hr style="border-color:rgba(51,255,51,0.2);margin:4px 0">
<b>FETCHES</b> ${m.fetchCount} of ${numTimesteps || '?'} total
  Avg: ${avgFetch}ms | Last: ${m.lastFetchMs.toFixed(1)}ms | ${m.fetchMinMs === Infinity ? '—' : m.fetchMinMs.toFixed(1)}/${m.fetchMaxMs.toFixed(1)}ms
  Server: ${m.lastServerMs.toFixed(1)}ms | Network: ${Math.max(0, m.lastFetchMs - m.lastServerMs - m.lastRenderMs).toFixed(1)}ms | Render: ${m.lastRenderMs.toFixed(1)}ms
  Payload: ${(m.lastPayloadBytes / 1024).toFixed(0)}KB (${m.lastGridPoints} grid pts)
<hr style="border-color:rgba(51,255,51,0.2);margin:4px 0">
<b>PLAYBACK</b>
  Ticks: ${m.tickCount} | Interval: ${m.tickIntervalMs.toFixed(1)}ms
  Displayed: ${totalDisplayed} | Skipped: ${m.guardRejects} (${skipPct}%)
<hr style="border-color:rgba(51,255,51,0.2);margin:4px 0">
<b>CACHE / PREFETCH</b>
  Hits: ${m.cacheHits} | Misses: ${m.cacheMisses} | Redundant: ${m.redundantFetches}
  Cached: ${cachedCount}/${numTimesteps || '?'} | Pending: ${pendingCount} | Prefetch: ${m.prefetchDone ? 'done' : 'in progress'}
<hr style="border-color:rgba(51,255,51,0.2);margin:4px 0">
<b style="color:${issueColor}">ISSUES</b>
  Guard rejects: ${m.guardRejects}
  Out-of-order: ${m.outOfOrder}
  Max in-flight: ${m.maxInFlight}
  Poll overlaps: ${m.pollOverlaps}
${m.pollCount > 0 ? `<hr style="border-color:rgba(51,255,51,0.2);margin:4px 0">
<b>LIVE POLL</b>
  Polls: ${m.pollCount} | Avg: ${(m.pollTotalMs / m.pollCount).toFixed(1)}ms | Last: ${m.pollLastMs.toFixed(1)}ms
  Render: ${m.pollLastRenderMs.toFixed(1)}ms | Stale: ${m.stalePolls}` : ''}`;
    }

    // Read configuration from data attribute
    const configEl = document.getElementById('coverage-config');
    if (!configEl) {
        console.error('Coverage config element not found');
        return;
    }

    const data = JSON.parse(configEl.dataset.config);
    const constMode = configEl.dataset.constMode;
    const cesiumToken = configEl.dataset.cesiumToken;
    const refreshSec = parseInt(configEl.dataset.refreshSec, 10) || 5;

    // Multibeam CINR mode detection
    const isMultibeam = configEl.dataset.multibeam === 'true';
    const multibeamConfig = data.multibeam_config || null;
    const cinrFloorDb = (multibeamConfig && multibeamConfig.cinr_floor_db !== undefined)
        ? multibeamConfig.cinr_floor_db : -5;
    let displayMode = isMultibeam ? 'cinr' : 'rx';

    // Configurable Rx power color scale bounds
    let scaleMin = HeatmapGenerator.DEFAULT_RX_MIN;
    let scaleMax = HeatmapGenerator.DEFAULT_RX_MAX;

    // Initialize Cesium
    Cesium.Ion.defaultAccessToken = cesiumToken;

    const viewer = new Cesium.Viewer('cesiumContainer', {
        animation: true,   // Enable animation widget for smooth playback
        timeline: true,    // Enable timeline widget for scrubbing
        baseLayerPicker: true,
        fullscreenButton: false,
        homeButton: false,
        sceneModePicker: false,
        navigationHelpButton: false,
        geocoder: false,
        infoBox: false,
        selectionIndicator: false,
        shouldAnimate: false,  // Start paused
    });
    viewer.scene.globe.enableLighting = false;
    CesiumHelpers.fixLabelRendering(viewer);

    // Test-only hook: `viewer` is otherwise a module-local const with no way
    // for Playwright to inspect rendered state (e.g. imagery layer count for
    // the multi-polygon "all regions render at once" behavior).
    window.__coverageViewer = viewer;

    // Limit playback speed range to prevent heatmap desync at high speeds
    // Positive values only - Cesium creates negative equivalents automatically
    viewer.animation.viewModel.setShuttleRingTicks([0.5, 1, 2, 5, 10, 15, 20]);

    // Parse payload data
    const points = data.points || [];
    const aoi = data.aoi || {};

    // Polygon-Based Coverage Prediction: when present, data.polygons is a list of
    // {id, name, boundary, grid, bounds} — one entry per user-drawn/imported
    // polygon region, each computed and masked independently. The legacy flat
    // grid/bounds/boundary fields are still populated (as the first polygon's
    // data) for any code path that doesn't know about multi-polygon mode.
    const polygonsMeta = data.polygons || null;
    // Holds the latest timestep's full per-polygon bucket array (from the initial
    // payload or the most recent /timestep/<idx> fetch) so re-rendering all
    // regions together doesn't need a server round-trip.
    let latestPolygonBuckets = polygonsMeta;
    let polygonImageryLayers = [];  // one imagery layer per simultaneously-rendered region

    // /timestep/<idx> responses omit "boundary" per polygon (it's static, sent
    // once here in the initial payload) — cache each region's own boundary by
    // id so later timesteps can still mask correctly. Without this, every
    // region's mask fell back to the single shared `boundary` variable below,
    // which only ever holds the FIRST region's shape — every other region got
    // masked against a boundary that doesn't overlap its own canvas at all,
    // wiping it to fully transparent. This was "heatmap disappearing from the
    // second polygon after [timestep] refresh" (2026-07-14).
    const polygonBoundariesById = new Map((polygonsMeta || []).map((p) => [p.id, p.boundary]));

    let currentGrid = data.grid || [];
    let currentBounds = data.bounds || {};
    let boundary = data.boundary || null;

    function clearPolygonImageryLayers() {
        polygonImageryLayers.forEach((layer) => {
            try {
                viewer.imageryLayers.remove(layer, true);
            } catch (e) {
                console.warn('[renderAllPolygonHeatmaps] Error removing layer:', e);
            }
        });
        polygonImageryLayers = [];
    }

    // Render every polygon region's heatmap on the globe simultaneously — no
    // per-region selector, everything the run computed is visible at once. Each
    // region gets its own imagery layer PER CONNECTED COMPONENT (V2-05) — a
    // MultiPolygon's parts (e.g. distant islands) each get their own
    // independent canvas/rectangle instead of one canvas spanning the empty
    // space between them, which would misalign the renderer's row/col
    // indexing (see backend's _compute_polygon_snapshot() docstring) and
    // waste the point budget on that empty space. Masked to the region's
    // full boundary either way — a component's canvas only ever covers its
    // own rectangle, so masking against the fuller multi-part boundary is
    // correct (a no-op for area outside this component's own extent).
    // Falls back to the region's own single grid/bounds when "components" is
    // absent (older replay sessions saved before this field existed).
    // Click-to-inspect is pooled across every region's (merged) points.
    function renderAllPolygonHeatmaps() {
        if (!latestPolygonBuckets || latestPolygonBuckets.length === 0) return;
        clearPolygonImageryLayers();
        const allPoints = [];
        latestPolygonBuckets.forEach((bucket) => {
            allPoints.push(...(bucket.grid || []));
            const regionBoundary = bucket.boundary || polygonBoundariesById.get(bucket.id) || boundary;
            const parts = (bucket.components && bucket.components.length)
                ? bucket.components
                : [{ grid: bucket.grid, bounds: bucket.bounds }];
            parts.forEach((part) => {
                const grid = part.grid || [];
                const bounds = part.bounds || {};
                if (!grid.length || bounds.west === undefined) return;
                const canvas = buildHeatmapCanvas(grid, bounds, regionBoundary);
                if (!canvas) return;
                try {
                    const provider = new CanvasImageryProvider({
                        canvas: canvas,
                        rectangle: Cesium.Rectangle.fromDegrees(bounds.west, bounds.south, bounds.east, bounds.north),
                    });
                    const layer = viewer.imageryLayers.addImageryProvider(provider);
                    layer.alpha = 0.65;
                    polygonImageryLayers.push(layer);
                } catch (e) {
                    console.error('[renderAllPolygonHeatmaps] Failed to create imagery layer for polygon:', bucket.name, e);
                }
            });
        });
        grid2D_points = allPoints;
    }

    // Show the aggregate-stats readout inside #polygon-panel (see
    // coverage_viewer.html). Informational only — every region already
    // renders on the globe via renderAllPolygonHeatmaps(), there is nothing to
    // switch between. Used to also list every region's name, but a multi-part
    // import (one polygon entry per part, all sharing the same generated
    // fallback name) could flood that list with dozens of duplicate entries —
    // removed 2026-08-26 at Veeresh's request.
    function showPolygonPanel(aggregate) {
        const panel = document.getElementById('polygon-panel');
        const statsEl = document.getElementById('polygon-aggregate-stats');
        if (!panel) return;
        panel.style.display = '';

        if (statsEl && aggregate) {
            const meanRx = aggregate.mean_rx_dbm !== null && aggregate.mean_rx_dbm !== undefined
                ? `${aggregate.mean_rx_dbm.toFixed(1)} dBm` : 'n/a';
            const covPct = aggregate.coverage_percent !== undefined
                ? `${aggregate.coverage_percent.toFixed(0)}%` : 'n/a';
            statsEl.textContent =
                `${aggregate.polygon_count} polygon(s), ${aggregate.total_points.toLocaleString()} points | `
                + `Mean Rx: ${meanRx} | Coverage: ${covPct}`;
        }
    }

    const epochIso = data.epoch_iso || null;
    const stepS = data.step_s || 60;
    const numTimesteps = data.num_timesteps || 0;

    // Grid for click detection (2D arrays)
    let grid2D_lat = null;
    let grid2D_lon = null;
    let grid2D_receivedPower = null;
    let grid2D_points = null;

    // Fly to coverage area
    const lat = aoi.lat || 0;
    const lon = aoi.lon || 0;
    const sideLengthKm = aoi.side_length_km || 1000;
    // Calculate viewing altitude based on satellite altitude and coverage size
    const altKm = data.altKm || 550;  // Default to 550km if not set
    let flyAltitude;
    // Coverage-based altitude: 3x coverage side length (good for viewing the entire coverage area)
    const coverageBasedAlt = sideLengthKm * 3 * 1000;
    if (altKm > 30000) {
        // GEO satellites: use coverage-based altitude (view the footprint, not the satellite)
        // Camera at ~2000-5000 km is good for viewing GEO footprint over a region
        flyAltitude = Math.max(coverageBasedAlt, 2000 * 1000);
    } else {
        // LEO/MEO: use smaller of satellite-based or coverage-based altitude
        // This ensures we can see the coverage area properly even for small areas
        const satBasedAlt = altKm * 3000;
        flyAltitude = Math.min(satBasedAlt, Math.max(coverageBasedAlt, 500 * 1000));  // At least 500km
    }
    console.log('[CoverageViewer] Flying to:', lat, lon, 'altitude:', flyAltitude, 'altKm:', altKm);
    viewer.camera.flyTo({
        destination: Cesium.Cartesian3.fromDegrees(lon, lat, flyAltitude),
        duration: 1.5,
    });

    // Initialize label diagnostics panel (Ctrl+Shift+D to toggle panel)
    CesiumHelpers.initLabelDiagnostics(viewer);

    // Heatmap layer (ImageryLayer with interpolated canvas)
    let imageryLayer = null;

    // Satellite entities (billboards)
    let satEntities = {};

    // Timestep caching for playback
    const timestepCache = {};           // {index: timestepData}
    const pendingFetches = new Set();   // Track in-flight fetches
    const MAX_CACHED_TIMESTEPS = 100;   // LRU limit for memory management

    // NOTE: Satellite trajectory interpolation has been disabled to keep satellites
    // synchronized with heatmap updates. Both now update at discrete timestep boundaries.
    // The following variables and functions are no longer used but kept for reference:
    // - satPositionProperties, trajectoriesLoaded, useInterpolatedSatellites
    // - initializeTrajectories(), createInterpolatedSatellites()

    // Build a bilinear-interpolated heatmap canvas for one grid/bounds/boundary
    // combination. Shared by the single-region path (updateHeatmapLayer) and the
    // multi-polygon path (renderAllPolygonHeatmaps), which each mask against a
    // different boundary per region rather than one shared one.
    function buildHeatmapCanvas(grid, bounds, boundaryGeoJson) {
        if (typeof HeatmapGenerator === 'undefined') {
            console.error('[buildHeatmapCanvas] HeatmapGenerator not loaded');
            return null;
        }
        let dataField = null;
        let colorFunc = (v) => HeatmapGenerator.receivedPowerToRgba(v, scaleMin, scaleMax);
        if (displayMode === 'cinr') {
            dataField = 'cinr_db';
            colorFunc = (v) => HeatmapGenerator.cinrToRgba(v, cinrFloorDb);
        } else if (displayMode === 'pfd') {
            dataField = 'pfd_dbw_m2';
            colorFunc = (v) => HeatmapGenerator.pfdToRgba(v);
        } else if (displayMode === 'pfd_margin') {
            dataField = 'pfd_margin_db';
            colorFunc = (v) => HeatmapGenerator.pfdMarginToRgba(v);
        }
        return HeatmapGenerator.generate(grid, bounds, 4, boundaryGeoJson, dataField, colorFunc);
    }

    // Build heatmap layer from grid data using Canvas bilinear interpolation
    // (single-region path: country/state preset mode, and legacy callers).
    function updateHeatmapLayer(grid, bounds) {
        // Remove ALL existing heatmap imagery layers first
        if (imageryLayer) {
            try {
                viewer.imageryLayers.remove(imageryLayer, true); // true = destroy
            } catch (e) {
                console.warn('[updateHeatmapLayer] Error removing old layer:', e);
            }
            imageryLayer = null;
        }

        if (!grid || grid.length === 0 || !bounds) return;

        const canvas = buildHeatmapCanvas(grid, bounds, boundary);
        if (!canvas) {
            console.warn('[updateHeatmapLayer] Failed to generate heatmap canvas');
            return;
        }

        // Create imagery provider from canvas
        try {
            const provider = new CanvasImageryProvider({
                canvas: canvas,
                rectangle: Cesium.Rectangle.fromDegrees(
                    bounds.west,
                    bounds.south,
                    bounds.east,
                    bounds.north
                ),
            });

            // Add as imagery layer (draped on terrain) with lower alpha for better terrain visibility
            imageryLayer = viewer.imageryLayers.addImageryProvider(provider);
            imageryLayer.alpha = 0.65;

        } catch (e) {
            console.error('[updateHeatmapLayer] Failed to create imagery layer:', e);
        }
    }

    // Build 2D arrays for click detection - O(n) optimized version
    // The grid from backend is already ordered (lat varies slowly, lon varies fast)
    function buildGrid2DArrays(grid, latSteps, lonSteps) {
        if (!grid || grid.length === 0) return;

        // Store grid reference for click detection
        grid2D_points = grid;

        // Build lat/lon arrays from bounds (grid is ordered, so we can calculate from bounds)
        grid2D_lat = new Float32Array(latSteps);
        grid2D_lon = new Float32Array(lonSteps);

        if (currentBounds.south !== undefined && currentBounds.north !== undefined) {
            const latStep = (currentBounds.north - currentBounds.south) / (latSteps - 1 || 1);
            const lonStep = (currentBounds.east - currentBounds.west) / (lonSteps - 1 || 1);

            for (let i = 0; i < latSteps; i++) {
                grid2D_lat[i] = currentBounds.south + i * latStep;
            }
            for (let j = 0; j < lonSteps; j++) {
                grid2D_lon[j] = currentBounds.west + j * lonStep;
            }
        }

        // Build received power 2D array using direct indexing (grid is ordered: lat slow, lon fast)
        grid2D_receivedPower = new Float32Array(latSteps * lonSteps);
        grid2D_receivedPower.fill(NaN);
        const n = Math.min(grid.length, latSteps * lonSteps);
        for (let i = 0; i < n; i++) {
            const pt = grid[i];
            const receivedPower = pt.rssi !== undefined ? pt.rssi : (pt.rx !== undefined ? pt.rx : (pt.rx_dbm !== undefined ? pt.rx_dbm : -999));
            grid2D_receivedPower[i] = receivedPower;
        }
    }

    // Satellite color from index
    function getSatColor(idx) {
        const colors = ['#ff6384', '#36a2eb', '#cc65fe', '#ffce56', '#2ecc71', '#e74c3c', '#9b59b6', '#1abc9c'];
        return colors[idx % colors.length];
    }

    function updateLegendForDisplayMode() {
        const legendBar = document.getElementById('legend-bar');
        const legendLabel = document.getElementById('legend-label');
        const legendRange = document.getElementById('legend-range');
        const scaleControls = document.getElementById('scale-controls');

        if (displayMode === 'cinr') {
            if (legendBar) legendBar.style.background = 'linear-gradient(to right, #0000ff, #00ffff, #00ff00, #ffff00, #ff0000)';
            if (legendLabel) legendLabel.textContent = 'CINR (dB)';
            if (legendRange) legendRange.textContent = `${cinrFloorDb} dB (blue) to 30 dB (red)`;
            if (scaleControls) scaleControls.style.display = 'none';
        } else if (displayMode === 'pfd') {
            if (legendBar) legendBar.style.background = 'linear-gradient(to right, #ff0000, #ffff00, #00ff00)';
            if (legendLabel) legendLabel.textContent = 'PFD (dBW/m\u00B2)';
            if (legendRange) legendRange.textContent = '-150 dBW/m\u00B2 (low) to -80 dBW/m\u00B2 (high)';
            if (scaleControls) scaleControls.style.display = 'none';
        } else if (displayMode === 'pfd_margin') {
            if (legendBar) legendBar.style.background = 'linear-gradient(to right, #dc2828, #ffaa00, #ffeb50, #28b45a)';
            if (legendLabel) legendLabel.textContent = 'PFD Margin (dB)';
            if (legendRange) legendRange.textContent = '< 0 dB exceeded, 0-3 low, 3-10 moderate, > 10 good';
            if (scaleControls) scaleControls.style.display = 'none';
        } else {
            if (legendBar) legendBar.style.background = 'linear-gradient(to right, #ff0000, #ffff00, #00ff00)';
            if (legendLabel) legendLabel.textContent = 'Rx (dBm)';
            if (legendRange) legendRange.textContent = `${scaleMin} dBm (red) to ${scaleMax} dBm (green)`;
            if (scaleControls) scaleControls.style.display = '';
        }
    }

    function createDisplayModeToggle() {
        const toggleDiv = document.createElement('div');
        toggleDiv.id = 'coverage-display-toggle';
        toggleDiv.className = constMode === 'live'
            ? 'coverage-display-toggle coverage-display-toggle--live'
            : 'coverage-display-toggle';
        const cinrOption = isMultibeam
            ? '<label><input type="radio" name="display_mode" value="cinr" checked> <span>CINR (dB)</span></label>'
            : '';
        const rxChecked = isMultibeam ? '' : ' checked';
        toggleDiv.innerHTML = `
            ${cinrOption}
            <label><input type="radio" name="display_mode" value="rx"${rxChecked}> <span>Rx Power (dBm)</span></label>
            <label><input type="radio" name="display_mode" value="pfd"> <span>PFD (dBW/m\u00B2)</span></label>
            <label><input type="radio" name="display_mode" value="pfd_margin"> <span>PFD Margin (dB)</span></label>
        `;
        document.body.appendChild(toggleDiv);

        toggleDiv.querySelectorAll('input[name="display_mode"]').forEach(radio => {
            radio.addEventListener('change', function() {
                displayMode = this.value;
                if (polygonsMeta && polygonsMeta.length > 0) {
                    renderAllPolygonHeatmaps();
                } else {
                    updateHeatmapLayer(currentGrid, currentBounds);
                }
                updateLegendForDisplayMode();
            });
        });
        updateLegendForDisplayMode();
    }

    // Get satellite styling parameters based on altitude (GEO vs LEO/MEO)
    function getSatelliteStyle(altKm, colorIdx) {
        const isGeo = altKm > 30000;
        const color = getSatColor(colorIdx);
        return {
            pointSize: isGeo ? 12 : 8,
            fontSize: isGeo ? '14px sans-serif' : '10px sans-serif',
            scaleNear: isGeo ? 1e7 : 1e6,
            scaleFar: isGeo ? 1e8 : 5e7,
            color: color
        };
    }

    // Create a satellite entity with consistent styling
    function createSatelliteEntity(satId, position, name, style) {
        return viewer.entities.add({
            id: satId,
            position: position,
            point: {
                pixelSize: style.pointSize,
                color: Cesium.Color.fromCssColorString(style.color).withAlpha(0.9),
                scaleByDistance: new Cesium.NearFarScalar(style.scaleNear, 1.5, style.scaleFar, 0.5),
            },
            label: {
                text: name,
                font: style.fontSize,
                fillColor: Cesium.Color.fromCssColorString(style.color),
                outlineColor: Cesium.Color.BLACK,
                outlineWidth: 2,
                style: Cesium.LabelStyle.FILL_AND_OUTLINE,
                verticalOrigin: Cesium.VerticalOrigin.BOTTOM,
                pixelOffset: new Cesium.Cartesian2(0, -14),
                scaleByDistance: new Cesium.NearFarScalar(style.scaleNear, 1.2, style.scaleFar, 0.4),
                ...CesiumHelpers.getLabelStyleOverrides(),
            },
        });
    }

    // Update all satellite positions
    function updateAllSatellites(satellites, simTime) {
        const validSatIds = new Set();

        satellites.forEach((sat, idx) => {
            const satId = String(sat.id || sat.name || `sat_${idx}`);
            validSatIds.add(satId);

            const satLon = sat.lon;
            const satLat = sat.lat;
            const satAlt = sat.alt_km;

            if (satLon === undefined || satLat === undefined || satAlt === undefined) {
                return;
            }

            const position = Cesium.Cartesian3.fromDegrees(satLon, satLat, satAlt * 1000);

            if (satEntities[satId]) {
                satEntities[satId].position = position;
            } else {
                const style = getSatelliteStyle(satAlt, idx);
                satEntities[satId] = createSatelliteEntity(satId, position, sat.name || satId, style);
            }
        });

        // Remove satellites that are no longer in the list
        Object.keys(satEntities).forEach(id => {
            if (!validSatIds.has(id)) {
                viewer.entities.remove(satEntities[id]);
                delete satEntities[id];
            }
        });
    }

    // Click handler for grid info
    const clickInfo = document.getElementById('click-info');
    const handler = new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas);

    handler.setInputAction(function(movement) {
        const cartesian = viewer.camera.pickEllipsoid(movement.position, viewer.scene.globe.ellipsoid);
        if (!cartesian) {
            clickInfo.style.display = 'none';
            return;
        }

        const cartographic = Cesium.Cartographic.fromCartesian(cartesian);
        const clickLat = Cesium.Math.toDegrees(cartographic.latitude);
        const clickLon = Cesium.Math.toDegrees(cartographic.longitude);

        if (!grid2D_points || grid2D_points.length === 0) {
            clickInfo.style.display = 'none';
            return;
        }

        let nearest = null;
        let minDist = Infinity;
        for (const pt of grid2D_points) {
            const dlat = pt.lat - clickLat;
            const dlon = pt.lon - clickLon;
            const dist = dlat * dlat + dlon * dlon;
            if (dist < minDist) {
                minDist = dist;
                nearest = pt;
            }
        }

        if (!nearest || minDist >= 0.5) {
            clickInfo.style.display = 'none';
            return;
        }

        const isSingleSat = constMode === 'fixed' || isMultibeam;
        const rxPowerVal = nearest.rssi !== undefined ? nearest.rssi : (nearest.rx !== undefined ? nearest.rx : nearest.rx_dbm);
        const hasValidRx = rxPowerVal !== null && rxPowerVal !== undefined && !isNaN(rxPowerVal);

        // Build info panel HTML
        const lines = [];

        if (isMultibeam) {
            // Multibeam CINR click info
            const title = 'Multibeam CINR Analysis';
            const satelliteName = multibeamConfig?.satellite_name || multibeamConfig?.satellite_id || 'GEO-1';
            lines.push(`<div class="metrics">${title}</div>`);
            lines.push(`<div class="coords">Lat: ${nearest.lat.toFixed(4)}, Lon: ${nearest.lon.toFixed(4)}</div>`);
            lines.push(`<div class="coords">Satellite: ${satelliteName}</div>`);
            if (nearest.serving_beam) {
                lines.push(`<div class="coords">Beam: ${nearest.serving_beam} (G${nearest.serving_freq_group || '?'})</div>`);
            }
            const cinrVal = nearest.cinr_db;
            const hasCinr = cinrVal !== null && cinrVal !== undefined && !isNaN(cinrVal) && cinrVal > -900;
            lines.push(`<div class="coords">CINR: ${hasCinr ? cinrVal.toFixed(1) + ' dB' : 'N/A'}</div>`);
            const cVal = nearest.c_dbm;
            const hasC = cVal !== null && cVal !== undefined && !isNaN(cVal) && cVal > -900;
            lines.push(`<div class="coords">C (carrier): ${hasC ? cVal.toFixed(1) + ' dBm' : 'N/A'}</div>`);
            const iVal = nearest.i_dbm;
            const hasI = iVal !== null && iVal !== undefined && !isNaN(iVal) && iVal > -900;
            lines.push(`<div class="coords">I (interference): ${hasI ? iVal.toFixed(1) + ' dBm' : 'None'}</div>`);
            if (nearest.n_dbm !== undefined) {
                lines.push(`<div class="coords">N (noise): ${nearest.n_dbm.toFixed(1)} dBm</div>`);
            }
            lines.push(`<div class="coords">Rx Power: ${hasValidRx ? rxPowerVal.toFixed(1) + ' dBm' : 'N/A'}</div>`);
            const cnValMb = nearest.cn_db;
            const hasCnMb = cnValMb !== null && cnValMb !== undefined && !isNaN(cnValMb);
            lines.push(`<div class="coords">C/N: ${hasCnMb ? cnValMb.toFixed(1) + ' dB' : 'N/A'}</div>`);
            addDigitalLinkMetrics(lines, nearest);
        } else {
            // Standard coverage click info
            const title = isSingleSat ? 'Satellite Link Analysis' : 'Best Satellite Link Analysis';
            const satLabel = isSingleSat ? 'Satellite' : 'Best Sat';
            lines.push(`<div class="metrics">${title}</div>`);
            lines.push(`<div class="coords">Lat: ${nearest.lat.toFixed(4)}, Lon: ${nearest.lon.toFixed(4)}</div>`);
            if (nearest.sat_id) {
                lines.push(`<div class="coords">${satLabel}: ${nearest.sat_id}</div>`);
            }
            lines.push(`<div class="coords">Rx Power: ${hasValidRx ? rxPowerVal.toFixed(1) + ' dBm' : 'N/A'}</div>`);
            const cnVal = nearest.cn_db;
            const hasCn = cnVal !== null && cnVal !== undefined && !isNaN(cnVal);
            lines.push(`<div class="coords">C/N: ${hasCn ? cnVal.toFixed(1) + ' dB' : 'N/A'}</div>`);
            addDigitalLinkMetrics(lines, nearest);
        }

        // Optional metrics - only show if defined
        if (nearest.elevation_deg !== undefined) {
            lines.push(`<div class="coords">Elevation: ${nearest.elevation_deg.toFixed(1)}\u00B0</div>`);
        }
        if (nearest.distance_km !== undefined) {
            lines.push(`<div class="coords">Distance: ${nearest.distance_km.toFixed(0)} km</div>`);
        }
        if (nearest.pattern_db != null) {
            lines.push(`<div class="coords">Antenna Gain: ${nearest.pattern_db.toFixed(1)} dB</div>`);
        }
        if (nearest.clutter != null && !isMultibeam) {
            lines.push(`<div class="coords">Clutter: ${nearest.clutter.toFixed(1)} dB</div>`);
        }
        // Loss metrics - only show if enabled (value > 0)
        if (nearest.atm_total_db > 0) {
            lines.push(`<div class="coords">Atmospheric: ${nearest.atm_total_db.toFixed(1)} dB</div>`);
        }
        if (nearest.additional_losses_db > 0) {
            lines.push(`<div class="coords">Additional Losses: ${nearest.additional_losses_db.toFixed(1)} dB</div>`);
        }
        if (nearest.polarization_loss_db > 0) {
            lines.push(`<div class="coords">Polarization Loss: ${nearest.polarization_loss_db.toFixed(1)} dB</div>`);
        }
        addPfdMetrics(lines, nearest);

        clickInfo.innerHTML = lines.join('');
        clickInfo.style.display = 'block';
    }, Cesium.ScreenSpaceEventType.LEFT_CLICK);

    // LRU cache eviction for timestep cache
    function maybePruneCache() {
        const keys = Object.keys(timestepCache).map(Number).sort((a, b) => a - b);
        if (keys.length > MAX_CACHED_TIMESTEPS) {
            const toRemove = keys.slice(0, keys.length - MAX_CACHED_TIMESTEPS);
            toRemove.forEach(k => delete timestepCache[k]);
        }
    }

    /**
     * Fetch and cache a timestep with race condition prevention
     */
    async function fetchAndCacheTimestep(idx) {
        if (timestepCache[idx]) {
            if (ANIM_DEBUG) debugMetrics.cacheHits++;
            return timestepCache[idx];
        }
        if (pendingFetches.has(idx)) {
            return timestepCache[idx];
        }
        if (ANIM_DEBUG) {
            debugMetrics.cacheMisses++;
            if (debugMetrics.fetchedIndices.has(idx)) {
                debugMetrics.redundantFetches++;
                debugLog('CACHE', `Redundant fetch for index ${idx}`);
            }
            debugMetrics.fetchedIndices.add(idx);
        }
        pendingFetches.add(idx);
        if (ANIM_DEBUG && pendingFetches.size > debugMetrics.maxInFlight) {
            debugMetrics.maxInFlight = pendingFetches.size;
        }
        try {
            const runId = new URLSearchParams(window.location.search).get('run_id');
            const qs = new URLSearchParams();
            if (ANIM_DEBUG) qs.set('timing', '1');
            if (runId) qs.set('run_id', runId);
            const query = qs.toString();
            const fetchUrl = `/timestep/${idx}${query ? '?' + query : ''}`;
            const t0 = ANIM_DEBUG ? performance.now() : 0;
            const resp = await fetch(fetchUrl);
            if (resp.ok) {
                const data = await resp.json();
                timestepCache[idx] = data;
                maybePruneCache();
                if (ANIM_DEBUG) {
                    const fetchMs = performance.now() - t0;
                    debugMetrics.fetchCount++;
                    debugMetrics.fetchTotalMs += fetchMs;
                    debugMetrics.lastFetchMs = fetchMs;
                    if (fetchMs < debugMetrics.fetchMinMs) debugMetrics.fetchMinMs = fetchMs;
                    if (fetchMs > debugMetrics.fetchMaxMs) debugMetrics.fetchMaxMs = fetchMs;
                    debugMetrics.lastServerMs = data._server_time_ms || 0;
                    debugMetrics.lastPayloadBytes = JSON.stringify(data).length;
                    debugMetrics.lastGridPoints = data._grid_points || (data.grid ? data.grid.length : 0);
                    pushRingBuffer(debugMetrics.fetchHistory, {
                        idx, fetchMs, serverMs: data._server_time_ms || 0, ts: Date.now(),
                    });
                    debugLog('FETCH', `idx=${idx} fetch=${fetchMs.toFixed(1)}ms server=${(data._server_time_ms || 0).toFixed(1)}ms pts=${debugMetrics.lastGridPoints}`);
                }
            }
        } catch (e) {
            console.error('[fetchAndCacheTimestep] Error:', e);
        } finally {
            pendingFetches.delete(idx);
        }
        return timestepCache[idx];
    }

    /**
     * Ensure both timesteps are cached, with prefetching
     */
    async function ensureTimestepsCached(idx0, idx1) {
        const promises = [];
        if (!timestepCache[idx0] && !pendingFetches.has(idx0)) {
            promises.push(fetchAndCacheTimestep(idx0));
        }
        if (idx1 !== idx0 && !timestepCache[idx1] && !pendingFetches.has(idx1)) {
            promises.push(fetchAndCacheTimestep(idx1));
        }
        // Prefetch next timestep (fire and forget)
        if (idx1 + 1 < numTimesteps && !timestepCache[idx1 + 1] && !pendingFetches.has(idx1 + 1)) {
            fetchAndCacheTimestep(idx1 + 1);
        }
        await Promise.all(promises);
    }

    // Format elapsed time
    function formatElapsed(seconds) {
        const h = Math.floor(seconds / 3600);
        const m = Math.floor((seconds % 3600) / 60);
        const s = Math.floor(seconds % 60);
        return `${h.toString().padStart(2, '0')}:${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`;
    }

    // Build initial grid arrays and heatmap. Polygon mode renders every region
    // at once (renderAllPolygonHeatmaps); everything else keeps the single
    // bbox/boundary path this app has always used.
    if (polygonsMeta && polygonsMeta.length > 0) {
        renderAllPolygonHeatmaps();
    } else {
        const latSteps = currentBounds.latSteps || Math.sqrt(currentGrid.length);
        const lonSteps = currentBounds.lonSteps || latSteps;
        buildGrid2DArrays(currentGrid, latSteps, lonSteps);
        updateHeatmapLayer(currentGrid, currentBounds);
    }
    updateAllSatellites(points, null);
    createDisplayModeToggle();

    // Seed timestep cache with embedded payload data to avoid redundant /timestep/0 fetch.
    // The initial payload contains identical data to what /timestep/0 would return.
    // Shape must match /timestep/<idx> response: {grid, bounds, satellites, polygons?}
    if ((constMode === 'synthetic' || constMode === 'replay') && numTimesteps > 1) {
        timestepCache[0] = {
            grid: currentGrid,
            bounds: currentBounds,
            satellites: points,  // embedded "points" = timestep "satellites"
            polygons: polygonsMeta || undefined,
        };
    }

    // Polygon-Based Coverage Prediction: aggregate-stats + region-name readout
    // when the run covered one or more polygons. Every region's heatmap already
    // rendered above via renderAllPolygonHeatmaps() — this panel is informational.
    if (polygonsMeta && polygonsMeta.length > 0) {
        showPolygonPanel(data.aggregate || null);
    }

    // === MODE-SPECIFIC LOGIC ===

    if (isMultibeam) {
        // ==================== MULTIBEAM CINR MODE (STATIC) ====================
        // GEO + multibeam: single timestep, no time progression
        document.getElementById('loading').style.display = 'none';
        viewer.animation.container.style.display = 'none';
        viewer.timeline.container.style.display = 'none';
        // Hide Rx scale controls in CINR mode (shown when user toggles to Rx)
        const scaleCtrl = document.getElementById('scale-controls');
        if (scaleCtrl) scaleCtrl.style.display = 'none';

        // Frequency group colors for beam markers
        const FREQ_GROUP_COLORS = ['#4e79a7', '#e15759', '#76b7b2', '#f28e2b'];

        // Add beam target markers on the globe
        if (multibeamConfig && multibeamConfig.beams) {
            multibeamConfig.beams.forEach((beam, idx) => {
                const fg = beam.freq_group || 1;
                const color = FREQ_GROUP_COLORS[(fg - 1) % FREQ_GROUP_COLORS.length];
                viewer.entities.add({
                    id: `beam_target_${idx}`,
                    position: Cesium.Cartesian3.fromDegrees(beam.target_lon, beam.target_lat, 0),
                    point: {
                        pixelSize: 10,
                        color: Cesium.Color.fromCssColorString(color).withAlpha(0.9),
                        outlineColor: Cesium.Color.WHITE,
                        outlineWidth: 2,
                    },
                    label: {
                        text: beam.label || `Beam-${idx + 1}`,
                        font: '12px sans-serif',
                        fillColor: Cesium.Color.fromCssColorString(color),
                        outlineColor: Cesium.Color.BLACK,
                        outlineWidth: 2,
                        style: Cesium.LabelStyle.FILL_AND_OUTLINE,
                        verticalOrigin: Cesium.VerticalOrigin.BOTTOM,
                        pixelOffset: new Cesium.Cartesian2(0, -12),
                    },
                });
            });
        }

    } else if (constMode === 'fixed') {
        // ==================== FIXED SATELLITE MODE (STATIC) ====================
        // Single snapshot, no time progression
        // Hide loading indicator
        document.getElementById('loading').style.display = 'none';
        // Hide Cesium animation/timeline widgets (no time progression)
        viewer.animation.container.style.display = 'none';
        viewer.timeline.container.style.display = 'none';
        // No playback panel or polling needed for fixed mode
    } else if ((constMode === 'synthetic' || constMode === 'replay') && numTimesteps > 1) {
        // ==================== SYNTHETIC/REPLAY MODE (PLAYBACK) ====================
        // Both heatmap and satellites update at discrete timestep boundaries (synchronized)
        // This ensures coverage always matches satellite positions visually

        let lastDisplayedIndex = -1;
        let isFetching = false;

        // Fetch and display heatmap for a specific timestep
        async function fetchAndDisplayTimestep(index) {
            if (isFetching) {
                if (ANIM_DEBUG) {
                    debugMetrics.guardRejects++;
                    pushRingBuffer(debugMetrics.guardRejectHistory, { idx: index, ts: Date.now() });
                    debugLog('GUARD', `Rejected index ${index} (isFetching=true)`);
                }
                return;
            }
            isFetching = true;

            try {
                await ensureTimestepsCached(index, Math.min(index + 1, numTimesteps - 1));
                const ts = timestepCache[index];

                if (ts && (ts.grid || ts.polygons)) {
                    const renderT0 = ANIM_DEBUG ? performance.now() : 0;

                    if (ts.polygons) {
                        latestPolygonBuckets = ts.polygons;
                        renderAllPolygonHeatmaps();
                    } else {
                        currentGrid = ts.grid;
                        currentBounds = ts.bounds || currentBounds;
                        const latSteps = currentBounds.latSteps || Math.sqrt(currentGrid.length);
                        const lonSteps = currentBounds.lonSteps || latSteps;
                        buildGrid2DArrays(currentGrid, latSteps, lonSteps);
                        updateHeatmapLayer(currentGrid, currentBounds);
                    }

                    if (ANIM_DEBUG) {
                        debugMetrics.lastRenderMs = performance.now() - renderT0;
                    }

                    // Update satellites from timestep data (synchronized with heatmap)
                    if (ts.satellites && ts.satellites.length > 0) {
                        updateAllSatellites(ts.satellites, null);
                    }

                    if (ANIM_DEBUG) {
                        debugMetrics.displayedCount++;
                    }
                }
            } finally {
                lastDisplayedIndex = index;
                isFetching = false;
            }
        }

        // Background prefetcher: fetch all remaining timesteps in batches after initial render
        function startBackgroundPrefetch() {
            const BATCH_SIZE = 4;  // concurrent fetches per batch
            let nextIdx = 1;       // timestep 0 already cached from initial payload

            function prefetchBatch() {
                if (nextIdx >= numTimesteps) {
                    if (ANIM_DEBUG && !debugMetrics.prefetchDone) {
                        debugMetrics.prefetchDone = true;
                        debugLog('PREFETCH', `Complete: ${Object.keys(timestepCache).length}/${numTimesteps} cached`);
                    }
                    return;
                }

                const promises = [];
                for (let i = 0; i < BATCH_SIZE && nextIdx < numTimesteps; i++, nextIdx++) {
                    if (!timestepCache[nextIdx] && !pendingFetches.has(nextIdx)) {
                        promises.push(fetchAndCacheTimestep(nextIdx));
                    }
                }

                if (promises.length > 0) {
                    Promise.all(promises).then(() => {
                        if (window.requestIdleCallback) {
                            requestIdleCallback(prefetchBatch);
                        } else {
                            setTimeout(prefetchBatch, 100);
                        }
                    });
                } else {
                    // All were already cached/pending, skip ahead
                    if (window.requestIdleCallback) {
                        requestIdleCallback(prefetchBatch);
                    } else {
                        setTimeout(prefetchBatch, 50);
                    }
                }
            }

            // Start after a short delay to let initial render complete
            setTimeout(prefetchBatch, 500);
        }

        // Initialize playback with discrete satellite updates (synchronized with heatmap)
        (async function initPlayback() {
            // Configure Cesium clock for timeline widget (without satellite interpolation)
            if (epochIso && numTimesteps > 1) {
                const startTime = Cesium.JulianDate.fromIso8601(epochIso);
                const durationS = numTimesteps * stepS;
                const stopTime = Cesium.JulianDate.addSeconds(startTime, durationS, new Cesium.JulianDate());

                viewer.clock.startTime = startTime.clone();
                viewer.clock.stopTime = stopTime.clone();
                viewer.clock.currentTime = startTime.clone();
                viewer.clock.clockRange = Cesium.ClockRange.CLAMPED;
                viewer.clock.multiplier = 5;
                viewer.clock.shouldAnimate = true;

                viewer.timeline.zoomTo(startTime, stopTime);
            } else {
                viewer.animation.container.style.display = 'none';
                viewer.timeline.container.style.display = 'none';
            }

            // Clock tick listener - updates heatmap AND satellites when timestep changes
            viewer.clock.onTick.addEventListener(function(clock) {
                if (!epochIso) return;

                if (ANIM_DEBUG) {
                    const now = performance.now();
                    if (debugMetrics.lastTickTime > 0) {
                        debugMetrics.tickIntervalMs = now - debugMetrics.lastTickTime;
                    }
                    debugMetrics.lastTickTime = now;
                    debugMetrics.tickCount++;
                }

                const startTime = Cesium.JulianDate.fromIso8601(epochIso);
                const elapsed = Cesium.JulianDate.secondsDifference(clock.currentTime, startTime);
                const clampedElapsed = Math.max(0, elapsed);
                const currentIndex = Math.min(Math.floor(clampedElapsed / stepS), numTimesteps - 1);

                const timestepEl = document.getElementById('timestep-display');
                if (timestepEl) {
                    timestepEl.textContent = `Step ${currentIndex + 1} / ${numTimesteps}`;
                }

                if (currentIndex !== lastDisplayedIndex) {
                    if (ANIM_DEBUG) {
                        const jump = Math.abs(currentIndex - debugMetrics.lastTickIndex);
                        if (debugMetrics.lastTickIndex >= 0 && jump > 1) {
                            const skipped = jump - 1;
                            debugMetrics.skippedIndices += skipped;
                            debugLog('TICK', `Jumped ${jump} indices: ${debugMetrics.lastTickIndex} -> ${currentIndex} (${skipped} intermediate skipped)`);
                        }
                        debugMetrics.lastTickIndex = currentIndex;
                    }
                    fetchAndDisplayTimestep(currentIndex);
                }
            });

            // Timeline scrubbing prefetch
            if (viewer.timeline) {
                viewer.timeline.addEventListener('settime', function(e) {
                    if (!epochIso) return;
                    const startTime = Cesium.JulianDate.fromIso8601(epochIso);
                    const elapsed = Cesium.JulianDate.secondsDifference(e.timeJulian, startTime);
                    const targetIdx = Math.max(0, Math.floor(elapsed / stepS));
                    for (let i = Math.max(0, targetIdx - 2); i < Math.min(numTimesteps, targetIdx + 3); i++) {
                        fetchAndCacheTimestep(i);
                    }
                });
            }

            // Timestep 0 is already rendered from embedded payload
            // and pre-seeded in timestepCache[0]. Just mark it as displayed.
            lastDisplayedIndex = 0;

            // Start background prefetch of all remaining timesteps
            startBackgroundPrefetch();
        })();

    } else if (constMode === 'synthetic' || constMode === 'replay') {
        // ==================== SYNTHETIC/REPLAY, SINGLE TIMESTEP (STATIC) ====================
        // A short coverage_duration_h relative to coverage_step_s can legitimately
        // produce only one timestep (numTimesteps <= 1, so the playback branch
        // above didn't match). Without this branch, control fell through to the
        // LIVE MODE (POLLING) branch below purely because constMode wasn't
        // checked there — starting a `/poll` loop for a synthetic run. `/poll`
        // only knows the legacy single-region AOI (us.coverage_aoi.bbox), so for
        // a polygon-mode run its first tick (after refreshSec, "Refresh Time")
        // stomped the correctly-rendered multi-polygon heatmap with a stale/
        // wrong single-region one. Synthetic/replay never needs polling — the
        // one timestep is already rendered from the embedded initial payload.
        document.getElementById('loading').style.display = 'none';
        viewer.animation.container.style.display = 'none';
        viewer.timeline.container.style.display = 'none';

    } else {
        // ==================== LIVE MODE (POLLING) ====================
        // Hide Cesium animation/timeline widgets (live mode uses polling, not playback)
        viewer.animation.container.style.display = 'none';
        viewer.timeline.container.style.display = 'none';

        const durationH = parseFloat(configEl.dataset.durationH) || 1.0;
        const durationS = durationH * 3600;

        const recordingPanel = document.getElementById('recording-panel');
        const stoppedPanel = document.getElementById('stopped-panel');
        const elapsedTimeEl = document.getElementById('elapsed-time');
        const totalDurationEl = document.getElementById('total-duration');
        const finalTimeEl = document.getElementById('final-time');

        if (constMode === 'live' && recordingPanel) {
            recordingPanel.style.display = 'block';
            totalDurationEl.textContent = formatElapsed(durationS);
        }

        let sessionActive = true;

        // Stop recording function (global)
        window.stopRecording = async function() {
            try {
                const runId = new URLSearchParams(window.location.search).get('run_id');
                await fetch('/stop_recording' + (runId ? '?run_id=' + encodeURIComponent(runId) : ''), { method: 'POST' });
                sessionActive = false;
                showStopped(elapsedTimeEl.textContent);
            } catch (e) {
                console.error('Stop recording error:', e);
            }
        };

        // Open coverage log function (global)
        window.openCoverageLog = function() {
            const runId = new URLSearchParams(window.location.search).get('run_id');
            window.location.href = '/coverage_log' + (runId ? '?run_id=' + encodeURIComponent(runId) : '');
        };

        function showStopped(finalTime) {
            if (recordingPanel) recordingPanel.style.display = 'none';
            if (stoppedPanel) {
                stoppedPanel.style.display = 'block';
                if (finalTimeEl) finalTimeEl.textContent = finalTime;
            }
        }

        async function poll() {
            const pollStartTime = Date.now();
            const pollT0 = ANIM_DEBUG ? performance.now() : 0;

            try {
                const runId = new URLSearchParams(window.location.search).get('run_id');
                const resp = await fetch('/poll' + (runId ? '?run_id=' + encodeURIComponent(runId) : ''));
                const pollData = await resp.json();

                if (pollData.polygons && pollData.polygons.length > 0) {
                    // Polygon-Based Coverage Prediction: Live mode polling for a
                    // polygon AOI — render every region simultaneously, same as
                    // the synthetic/replay timestep path.
                    latestPolygonBuckets = pollData.polygons;
                    const renderT0 = ANIM_DEBUG ? performance.now() : 0;
                    requestAnimationFrame(() => {
                        renderAllPolygonHeatmaps();
                        if (ANIM_DEBUG) {
                            debugMetrics.pollLastRenderMs = performance.now() - renderT0;
                        }
                    });
                    if (pollData.aggregate) {
                        showPolygonPanel(pollData.aggregate);
                    }
                } else if (pollData.grid && pollData.grid.length > 0) {
                    // Detect stale response (grid unchanged)
                    if (ANIM_DEBUG) {
                        const firstGridPoint = pollData.grid[0] || {};
                        const firstRx = firstGridPoint.rx !== undefined ? firstGridPoint.rx : firstGridPoint.rx_dbm;
                        const gridKey = pollData.grid.length + '_' + firstRx;
                        if (debugMetrics.lastPollGrid === gridKey) {
                            debugMetrics.stalePolls++;
                            debugLog('POLL', 'Stale response (grid unchanged)');
                        }
                        debugMetrics.lastPollGrid = gridKey;
                    }

                    currentGrid = pollData.grid;
                    currentBounds = pollData.bounds || currentBounds;
                    const latSteps = currentBounds.latSteps || Math.sqrt(currentGrid.length);
                    const lonSteps = currentBounds.lonSteps || latSteps;
                    buildGrid2DArrays(currentGrid, latSteps, lonSteps);
                    // Use requestAnimationFrame to allow UI events to process
                    const renderT0 = ANIM_DEBUG ? performance.now() : 0;
                    requestAnimationFrame(() => {
                        updateHeatmapLayer(currentGrid, currentBounds);
                        if (ANIM_DEBUG) {
                            debugMetrics.pollLastRenderMs = performance.now() - renderT0;
                        }
                    });
                }

                if (pollData.points && pollData.points.length > 0) {
                    console.log('[Poll] Received satellites:', pollData.points.length, pollData.points[0]);
                    updateAllSatellites(pollData.points, pollData.sim_time_iso);
                } else {
                    console.log('[Poll] No satellites in response, points:', pollData.points);
                }

                // Update elapsed time for live mode
                if (constMode === 'live' && pollData.elapsed_seconds !== null && pollData.elapsed_seconds !== undefined) {
                    if (elapsedTimeEl) {
                        elapsedTimeEl.textContent = formatElapsed(pollData.elapsed_seconds);
                    }
                }

                // Check session status
                if (pollData.session_active === false && sessionActive) {
                    sessionActive = false;
                    showStopped(formatElapsed(pollData.elapsed_seconds || 0));
                }

                // Check for errors (e.g., CSV locked)
                if (pollData.error) {
                    console.error('Poll error:', pollData.error);
                    showStopped(formatElapsed(pollData.elapsed_seconds || 0));
                    sessionActive = false;
                }
            } catch (e) {
                console.error('Poll error:', e);
            }

            if (ANIM_DEBUG) {
                const pollMs = performance.now() - pollT0;
                debugMetrics.pollCount++;
                debugMetrics.pollTotalMs += pollMs;
                debugMetrics.pollLastMs = pollMs;
                debugLog('POLL', `poll=${pollMs.toFixed(1)}ms`);
            }

            // Schedule next poll to maintain fixed interval from start
            // This ensures consistent polling regardless of request duration
            if (sessionActive || constMode !== 'live') {
                const elapsed = Date.now() - pollStartTime;
                const nextDelay = Math.max(100, (refreshSec * 1000) - elapsed);
                setTimeout(poll, nextDelay);
            }
        }

        poll();

        // Capture session TLEs for project reproducibility (live mode only)
        if (constMode === 'live') {
            captureSessionTles();
        }
    }

    // Fetch session TLEs and send back to form page for saving with project
    async function captureSessionTles() {
        try {
            const runId = new URLSearchParams(window.location.search).get('run_id');
            const resp = await fetch('/get_session_tles' + (runId ? '?run_id=' + encodeURIComponent(runId) : ''));
            if (!resp.ok) return;

            const data = await resp.json();
            if (!data.success || !data.satellites || data.satellites.length === 0) {
                return;
            }

            // Send TLEs back to opener (form page) for saving with project
            if (window.opener && window.opener.storeFetchedTles) {
                window.opener.storeFetchedTles(data.satellites, data.source);
                console.log(`[CoverageViewer] Sent ${data.satellites.length} TLEs to form page`);
            }
        } catch (e) {
            console.log('[CoverageViewer] Could not capture session TLEs:', e.message);
        }
    }

    // === SCALE CONTROLS ===
    // Apply user-specified min/max to the Rx power color scale
    function applyScale() {
        const minInput = document.getElementById('scale-min');
        const maxInput = document.getElementById('scale-max');
        if (!minInput || !maxInput) return;

        let minVal = parseFloat(minInput.value);
        let maxVal = parseFloat(maxInput.value);

        // Validation helper: flash border red briefly
        function flashError(el) {
            el.style.borderColor = '#e74c3c';
            setTimeout(() => { el.style.borderColor = '#555'; }, 800);
        }

        // Check for NaN
        if (isNaN(minVal)) { flashError(minInput); return; }
        if (isNaN(maxVal)) { flashError(maxInput); return; }

        // Clamp to reasonable absolute bounds
        minVal = Math.max(-250, Math.min(50, minVal));
        maxVal = Math.max(-250, Math.min(50, maxVal));

        // Min must be strictly less than Max with at least 1 dBm gap
        if (minVal >= maxVal || (maxVal - minVal) < 1) {
            flashError(minInput);
            flashError(maxInput);
            return;
        }

        // Update inputs to clamped values
        minInput.value = minVal;
        maxInput.value = maxVal;

        scaleMin = minVal;
        scaleMax = maxVal;
        if (polygonsMeta && polygonsMeta.length > 0) {
            renderAllPolygonHeatmaps();
        } else {
            updateHeatmapLayer(currentGrid, currentBounds);
        }

        const legendRange = document.getElementById('legend-range');
        if (legendRange && displayMode === 'rx') {
            legendRange.textContent = `${scaleMin} dBm (red) to ${scaleMax} dBm (green)`;
        }
    }

    // Wire up scale control event handlers
    const scaleApplyBtn = document.getElementById('scale-apply');
    const scaleResetBtn = document.getElementById('scale-reset');
    const scaleMinInput = document.getElementById('scale-min');
    const scaleMaxInput = document.getElementById('scale-max');

    if (scaleApplyBtn) {
        scaleApplyBtn.addEventListener('click', applyScale);
    }
    if (scaleResetBtn) {
        scaleResetBtn.addEventListener('click', function() {
            if (scaleMinInput) scaleMinInput.value = HeatmapGenerator.DEFAULT_RX_MIN;
            if (scaleMaxInput) scaleMaxInput.value = HeatmapGenerator.DEFAULT_RX_MAX;
            applyScale();
        });
    }
    if (scaleMinInput) {
        scaleMinInput.addEventListener('keydown', function(e) {
            if (e.key === 'Enter') applyScale();
        });
    }
    if (scaleMaxInput) {
        scaleMaxInput.addEventListener('keydown', function(e) {
            if (e.key === 'Enter') applyScale();
        });
    }

    // Initialize debug overlay (only when ?debug=animation is set)
    if (ANIM_DEBUG) {
        const debugOverlay = createDebugOverlay();
        setInterval(() => updateDebugOverlay(debugOverlay, numTimesteps), 500);
        debugLog('INIT', `Animation debug active. Mode=${constMode}, timesteps=${numTimesteps}, stepS=${stepS}`);
    }
})();
