/**
 * Coverage Viewer - Main JavaScript for coverage prediction visualization
 * Handles both synthetic (pre-computed playback) and live (polling) modes
 */

(function() {
    'use strict';

    const openedParams = new URLSearchParams(window.location.search);
    const openedRunId = openedParams.get('run_id');
    if (openedRunId && window.opener?.storeCurrentRunId) {
        window.opener.storeCurrentRunId(openedRunId, openedParams.get('run_token'));
    }

    // === Animation Debug Instrumentation ===
    // Activated via ?debug=animation URL parameter. Zero overhead when disabled.
    const ANIM_DEBUG = new URLSearchParams(window.location.search).get('debug') === 'animation';

    const METRICS_HISTORY_MAX = 500; // Ring buffer limit
    const HEATMAP_SUPERSAMPLE = 2; // 4 = smoother but 4× slower canvas generation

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

    function updateClutterNotices(envelope) {
        const container = document.getElementById('clutter-notices');
        window.ClutterNotices?.updateContainer(container, envelope, 'coords');
    }

    function addNumberMetric(lines, label, value, digits, suffix) {
        if (value !== null && value !== undefined) {
            lines.push(`<div class="coords">${label}: ${formatFixed(value, digits, suffix)}</div>`);
        }
    }

    function addDigitalLinkMetrics(lines, point) {
        addTextMetric(lines, 'Modulation', point.modulation);
        if (point.peak_data_rate_bps !== null && point.peak_data_rate_bps !== undefined) {
            lines.push(`<div class="coords">Data Rate: ${formatRate(point.peak_data_rate_bps, 'bps')}</div>`);
        }
        addNumberMetric(lines, 'Eb/N0', point.eb_n0_db, RF_DECIMALS, ' dB');
    }

    function hideClickInfo() {
        const panel = document.getElementById('click-info');
        if (panel) {
            panel.style.display = 'none';
            panel.innerHTML = '';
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
    updateClutterNotices(data.clutter);
    const constMode = configEl.dataset.constMode;
    const cesiumToken = configEl.dataset.cesiumToken;
    const refreshSec = parseInt(configEl.dataset.refreshSec, 10) || 5;

    // Multibeam CINR mode detection
    const isMultibeam = configEl.dataset.multibeam === 'true';
    const multibeamConfig = data.multibeam_config || null;
    const cinrFloorDb = (multibeamConfig && multibeamConfig.cinr_floor_db !== undefined)
        ? multibeamConfig.cinr_floor_db : -5;
    let displayMode = isMultibeam ? 'cinr' : 'rx';
    // Render mode is deliberately independent from the RF metric.
    let renderMode = 'interpolated';
    const RF_DECIMALS = 2;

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
        requestRenderMode: true,
        maximumRenderTimeChange: Infinity,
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

    if (aoi.pointing_mode === 'earth_fixed') {
        CesiumHelpers.createEarthFixedTargetMarkers(viewer, aoi.targets);
    }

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
    // Render results actually on the globe, one entry per imagery layer: {result, grid}.
    // The click handler selects against exactly these, so a location with no displayed
    // layer reports nothing (GA-152) — including after a declined render.
    let committedLayers = [];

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
    async function renderAllPolygonHeatmaps() {
        if (!latestPolygonBuckets || latestPolygonBuckets.length === 0) return;
        // Every invocation supersedes the previous one — a newer timestep, live poll or
        // toggle alike. The request key carries no data identity, so without a fresh
        // generation two timesteps of one polygon were indistinguishable and a slow
        // earlier render could land on top of the newer frame (CR-12).
        const generation = ++_renderGeneration;
        const staged = [];
        const failures = [];
        const renderedBounds = [];
        for (const bucket of latestPolygonBuckets) {
            const regionBoundary = bucket.boundary || polygonBoundariesById.get(bucket.id) || boundary;
            const parts = (bucket.components && bucket.components.length)
                ? bucket.components
                : [{ grid: bucket.grid, bounds: bucket.bounds }];
            for (let k = 0; k < parts.length; k++) {
                const grid = parts[k].grid || [];
                const bounds = parts[k].bounds || {};
                if (!grid.length || bounds.west === undefined) continue;
                const request = makeRenderRequest(grid, bounds, regionBoundary, generation, {
                    source: `polygon:${bucket.id || ''}:${k}`,
                    interpSupersample: POLYGON_INTERP_SUPERSAMPLE,
                });
                let result;
                try {
                    result = await HeatmapGenerator.renderRequest(request);
                } catch (error) {
                    console.error('[renderAllPolygonHeatmaps] Render failed for polygon:', bucket.name, error);
                    result = { status: 'degraded', reason: 'render_failed', details: String(error) };
                }
                if (generation !== _renderGeneration) return;   // superseded while awaiting
                if (result.status === 'ok' || result.status === 'compatibility') {
                    staged.push({ result, grid });
                    renderedBounds.push(bounds);
                } else {
                    failures.push(result);
                }
            }
        }
        // Commit every region together, so no frame mixes two timesteps or two modes.
        clearPolygonImageryLayers();
        const committed = [];
        for (const entry of staged) {
            try {
                const rb = entry.result.renderBounds;
                const provider = new CanvasImageryProvider({
                    canvas: entry.result.canvas,
                    rectangle: Cesium.Rectangle.fromDegrees(rb.west, rb.south, rb.east, rb.north),
                });
                const layer = viewer.imageryLayers.addImageryProvider(provider);
                layer.alpha = 0.65;
                _applyRenderModeFilters(layer);
                polygonImageryLayers.push(layer);
                committed.push(entry);
            } catch (e) {
                console.error('[renderAllPolygonHeatmaps] Failed to create imagery layer:', e);
            }
        }
        committedLayers = committed;
        showRenderNotice(failures);
        updateSpacingNotice(renderedBounds);
        viewer.scene.requestRender();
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
            const covPct = Number.isFinite(aggregate.coverage_percent)
                ? `${aggregate.coverage_percent.toFixed(0)}%` : 'n/a';
            statsEl.textContent =
                `${aggregate.polygon_count} polygon(s), ${aggregate.total_points.toLocaleString()} points | `
                + `Mean Rx: ${meanRx} | Coverage: ${covPct}`;
        }
    }
    const assignmentTable = data.coverage?.assignment_table || data.assignment_table || [];
    // The initial coverage render payload sends satellite positions under
    // `points` (with canonical_sat_id stamped), while /timestep responses use
    // `satellites`. Fall back to `points` so a single-timestep earth-fixed run
    // still resolves the serving satellite name on first load.
    const canonicalSatellites = Array.isArray(data.satellites)
        ? data.satellites
        : (Array.isArray(data.points) ? data.points : []);

    const epochIso = data.epoch_iso || null;
    const stepS = data.step_s || 60;
    const numTimesteps = data.num_timesteps || 0;


    // Fly to coverage area. Polygon-Based Coverage Prediction has no single
    // lat/lon/side_length_km (aoi is empty for it) — derive the fly-to target
    // from the union bounding box of every drawn/imported polygon (and each
    // MultiPolygon part) instead, or the camera would fly to (0,0) / "null
    // island" for every polygon run.
    let lat = aoi.lat || 0;
    let lon = aoi.lon || 0;
    let sideLengthKm = aoi.side_length_km || 1000;
    if (polygonsMeta && polygonsMeta.length > 0) {
        let west = Infinity, south = Infinity, east = -Infinity, north = -Infinity;
        polygonsMeta.forEach((p) => {
            const boundsList = (p.components && p.components.length)
                ? p.components.map((c) => c.bounds).filter(Boolean)
                : [p.bounds].filter(Boolean);
            boundsList.forEach((b) => {
                if (b.west === undefined) return;
                west = Math.min(west, b.west);
                south = Math.min(south, b.south);
                east = Math.max(east, b.east);
                north = Math.max(north, b.north);
            });
        });
        if (west !== Infinity) {
            lat = (north + south) / 2;
            lon = (west + east) / 2;
            const latSpanKm = (north - south) * 111;
            const lonSpanKm = (east - west) * 111 * Math.cos(lat * Math.PI / 180);
            sideLengthKm = Math.max(latSpanKm, lonSpanKm, 50);
        }
    }
    function resolveAssignment(point) {
        if (!point) return null;
        const index = Number(point.assignment_index);
        return Number.isInteger(index) && index >= 0 ? (assignmentTable[index] || null) : null;
    }

    function resolveSatellite(point, assignment) {
        const satId = String(assignment?.sat_id || point?.sat_id || '').trim();
        if (!satId) return null;
        const byCanonicalId = canonicalSatellites.find(sat => String(sat?.canonical_sat_id || '').trim() === satId);
        if (byCanonicalId) return byCanonicalId;
        return canonicalSatellites.find(sat => !sat?.canonical_sat_id && String(sat?.id || '').trim() === satId) || null;
    }
    // Walker satellites carry two names: the engine name `PL-17-SAT-3` (1-based)
    // and the canonical Coverage id `walker-plane-16-sat-2` (0-based), which is
    // what the Coverage CSV writes as `sat_id`. The canonical id must not change
    // (it feeds coverage_config_hash, the RF-log offline_config_key and saved
    // replays) and the PL- string is a real id elsewhere (Point Analysis), so
    // only the label rendered in this viewer is changed: show the canonical id,
    // so the screen matches the CSV. The click pop-up also shows the
    // satellite name in brackets for non-Walker satellites.
    const WALKER_CANONICAL_ID_RE = /^walker-plane-\d+-sat-\d+$/;
    function isWalkerCanonicalId(id) {
        return WALKER_CANONICAL_ID_RE.test(String(id || '').trim());
    }
    // Text for a satellite's 3D label: the same id the Coverage CSV writes as
    // `sat_id` (walker-plane-N-sat-M, NORAD id for live/TLE, geo-slot-N, ...),
    // so the screen matches the file. Falls back to the name only when a
    // satellite has no id.
    // Live poll / timestep rows can carry only the display name as their `id`
    // (engine live path), while the initial payload (`canonicalSatellites`) holds
    // the canonical id the CSV and the click pop-up use. So when a row's id is
    // just its name, look the satellite up in the initial list by name.
    function satelliteLabelText(sat, fallbackId) {
        const rawId = String(sat?.canonical_sat_id || sat?.id || '').trim();
        const name = String(sat?.name || '').trim();
        if (name && (!rawId || rawId === name)) {
            const known = canonicalSatellites.find(
                c => c?.canonical_sat_id && String(c.name || '').trim() === name
            );
            if (known) return String(known.canonical_sat_id).trim();
        }
        return rawId || name || fallbackId;
    }
    // HTML for the "Best Sat" line of the click pop-up.
    function satelliteDisplayLabel(canonicalId, satellite) {
        const id = String(canonicalId || '').trim();
        if (!id) return '';
        if (isWalkerCanonicalId(id)) return escapeHtml(id);
        const name = String(satellite?.name || '').trim();
        return name && name !== id ? `${escapeHtml(id)} (${escapeHtml(name)})` : escapeHtml(id);
    }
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
    let _activeProvider = null;         // CanvasImageryProvider currently in use
    let _currentLayerBounds = null;     // raw bounds {west,south,east,north} of the active layer

    function _boundsEqual(b1, b2) {
        if (!b1 || !b2) return false;
        return b1.west === b2.west && b1.south === b2.south &&
               b1.east === b2.east && b1.north === b2.north;
    }

    function _applyRenderModeFilters(layer) {
        if (!layer) return;
        const grid = renderMode === 'grid_actual';
        layer.magnificationFilter = grid ? Cesium.TextureMagnificationFilter.NEAREST : Cesium.TextureMagnificationFilter.LINEAR;
        layer.minificationFilter = grid ? Cesium.TextureMinificationFilter.NEAREST : Cesium.TextureMinificationFilter.LINEAR;
    }

    // Satellite entities (billboards)
    let satEntities = {};

    // Timestep caching for playback
    const timestepCache = {};           // {index: timestepData}
    const pendingFetches = new Map();   // idx → Promise — stores in-flight fetches so callers can await them
    // Dynamic LRU cap: target ≤25% of device memory, max 200 MB, assuming ~8 MB/timestep.
    // navigator.deviceMemory is in GB (Chrome/Edge); fallback 4 GB on unsupported browsers.
    const _estMbPerTimestep = 8;
    const _targetMb = Math.min(200, (navigator.deviceMemory || 4) * 1024 * 0.25);
    const MAX_CACHED_TIMESTEPS = Math.max(20, Math.floor(_targetMb / _estMbPerTimestep));

    // NOTE: Satellite trajectory interpolation has been disabled to keep satellites
    // synchronized with heatmap updates. Both now update at discrete timestep boundaries.
    // The following variables and functions are no longer used but kept for reference:
    // - satPositionProperties, trajectoriesLoaded, useInterpolatedSatellites
    // - initializeTrajectories(), createInterpolatedSatellites()

    // Bumped on every render start and on every display-mode change. An async render
    // captures it before awaiting and drops its result if the value moved — otherwise a
    // worker result for the previous mode can land after the user has switched and
    // overwrite the newer render.
    let _renderGeneration = 0;
    // Legacy Interpolated supersampling, kept per path so Interpolated pixels stay
    // byte-identical to the pre-feature raster (GA-023): single-region rendering used
    // HEATMAP_SUPERSAMPLE, the multi-polygon path used 4. Grid mode derives its own
    // subdivision from the clipping tolerance (GA-066) and ignores both.
    const POLYGON_INTERP_SUPERSAMPLE = 4;
    const KM_PER_DEG_LAT = 110.574;   // the backend's lat_km_to_deg inverse

    // One immutable limits bag for every render entry point.
    function currentRenderLimits() {
        // The GPU texture limit lives on Cesium's static ContextLimits, populated when the
        // viewer's WebGL context is created. (scene.context has no maximumTextureSize —
        // reading it always fell back to 16384, whatever the GPU supports.)
        const reported = Cesium.ContextLimits && Cesium.ContextLimits.maximumTextureSize;
        return Object.freeze({
            maxTextureSize: Number.isSafeInteger(reported) && reported > 0 ? reported : 4096,
            maxRasterBytes: 256 * 1024 * 1024,
            syncRasterPixelBudget: 262144,
        });
    }

    function makeRenderRequest(grid, bounds, boundaryGeoJson, generation,
        { source = 'single', preferWorker = false, interpSupersample = HEATMAP_SUPERSAMPLE } = {}) {
        const spec = displayModeSpec(displayMode);
        return {
            grid, bounds, boundary: boundaryGeoJson, mode: renderMode,
            supersample: interpSupersample,
            dataField: spec.dataField, colorFunc: spec.colorFunc,
            workerOpts: spec.workerMode ? { mode: spec.workerMode, scaleMin, scaleMax, cinrFloorDb } : null,
            preferWorker,
            limits: currentRenderLimits(),
            requestKey: [renderMode, displayMode, scaleMin, scaleMax, generation, source].join('|'),
            renderGeneration: generation,
        };
    }

    // One notice for every render path, cleared by the next render that has nothing to
    // report — whichever mode it is in.
    function showRenderNotice(failures, context = '') {
        const list = (failures || []).filter(Boolean);
        let notice = document.getElementById('coverage-grid-notice');
        if (!list.length) {
            if (notice) {
                notice.textContent = '';
                notice.style.display = 'none';
            }
            return;
        }
        if (!notice) {
            notice = document.createElement('div');
            notice.id = 'coverage-grid-notice';
            notice.setAttribute('role', 'status');
            document.body.appendChild(notice);
        }
        const what = renderMode === 'grid_actual' ? 'Grid (Actual Values)' : 'Interpolated';
        const reasons = [...new Set(list.map((r) => String(r.reason || 'render_failed').replaceAll('_', ' ')))];
        const scope = list.length > 1 ? ` (${list.length} regions)` : '';
        const when = context ? ` (${context})` : '';
        notice.textContent = `${what} cannot render this data${when}${scope}: ${reasons.join('; ')}`;
        notice.style.display = 'block';
    }

    // GA-014: where the effective spacing differs from the requested one, say so.
    function updateSpacingNotice(boundsList) {
        const legend = document.getElementById('legend');
        if (!legend) return;
        const adjusted = (boundsList || []).filter((b) => b && b.spacingWasAdjusted === true &&
            Number.isFinite(b.requestedStepKm) && Number.isFinite(b.effectiveLatStepDeg) &&
            Number.isFinite(b.effectiveLonStepDeg));
        let note = document.getElementById('coverage-spacing-note');
        if (!adjusted.length) {
            if (note) note.remove();
            return;
        }
        if (!note) {
            note = document.createElement('div');
            note.id = 'coverage-spacing-note';
            note.className = 'coverage-legend-note';
            legend.appendChild(note);
        }
        const describe = (b) => `requested ${b.requestedStepKm.toFixed(2)} km, effective `
            + `${(b.effectiveLatStepDeg * KM_PER_DEG_LAT).toFixed(2)} km `
            + `(${b.effectiveLatStepDeg.toFixed(4)}\u00B0 lat \u00D7 ${b.effectiveLonStepDeg.toFixed(4)}\u00B0 lon)`;
        const unique = [...new Set(adjusted.map(describe))];
        note.textContent = `Grid spacing adjusted: ${unique.slice(0, 3).join('; ')}`
            + (unique.length > 3 ? ` (+${unique.length - 3} more)` : '');
    }

    // Single source of truth for "what does this display mode render, and how".
    //
    // Both the synchronous layer update and the async playback path need this mapping.
    function displayModeSpec(mode) {
        switch (mode) {
            case 'cinr':
                return {
                    dataField: 'cinr_db',
                    colorFunc: (v) => HeatmapGenerator.cinrToRgba(v, cinrFloorDb),
                    workerMode: 'cinr',
                };
            default: // 'rx'
                return {
                    dataField: null,
                    colorFunc: (v) => HeatmapGenerator.receivedPowerToRgba(v, scaleMin, scaleMax),
                    workerMode: 'rx',
                };
        }
    }

    // Put a rendered canvas on the globe as THE single-region imagery layer.
    function commitLayerCanvas(canvas, bounds) {
        if (imageryLayer && _activeProvider && _boundsEqual(_currentLayerBounds, bounds)) {
            // Same bounds: reuse provider — skips CanvasImageryProvider + GeographicTilingScheme construction
            // Remove without destroying so the provider (and its pooled objects) stay alive.
            // Cesium will call requestImage() on re-add, picking up the updated _canvas.
            try {
                viewer.imageryLayers.remove(imageryLayer, false);
                _activeProvider._canvas = canvas;
                _activeProvider._tileWidth = canvas.width;
                _activeProvider._tileHeight = canvas.height;
                imageryLayer = viewer.imageryLayers.addImageryProvider(_activeProvider);
                imageryLayer.alpha = 0.65;
                _applyRenderModeFilters(imageryLayer);
                viewer.scene.requestRender();
                return;
            } catch (e) {
                console.error('[commitLayerCanvas] Error updating layer in-place:', e);
            }
        }
        // First render or bounds changed: destroy old layer and create fresh provider
        removeActiveLayer();
        try {
            const provider = new CanvasImageryProvider({
                canvas,
                rectangle: Cesium.Rectangle.fromDegrees(bounds.west, bounds.south, bounds.east, bounds.north),
            });
            // Add as imagery layer (draped on terrain) with lower alpha for better terrain visibility
            imageryLayer = viewer.imageryLayers.addImageryProvider(provider);
            imageryLayer.alpha = 0.65;
            _applyRenderModeFilters(imageryLayer);
            _activeProvider = provider;
            _currentLayerBounds = { west: bounds.west, south: bounds.south, east: bounds.east, north: bounds.north };
            viewer.scene.requestRender();
        } catch (e) {
            console.error('[commitLayerCanvas] Failed to create imagery layer:', e);
        }
    }

    function removeActiveLayer() {
        if (imageryLayer) {
            try {
                viewer.imageryLayers.remove(imageryLayer, true);
            } catch (e) {
                console.warn('[removeActiveLayer] Error removing layer:', e);
            }
        }
        imageryLayer = null;
        _activeProvider = null;
        _currentLayerBounds = null;
        viewer.scene.requestRender();
    }

    // Commit one render result for the single-region view. A declined render removes the
    // layer rather than leaving the previous mode's or timestep's imagery under a label
    // that no longer describes it (A-35: nothing is rendered, and the condition is reported).
    function commitSingleResult(result, grid, bounds, context = '') {
        if (result && (result.status === 'ok' || result.status === 'compatibility')) {
            commitLayerCanvas(result.canvas, result.renderBounds);
            committedLayers = [{ result, grid }];
            showRenderNotice([]);
            updateSpacingNotice([bounds]);
        } else {
            removeActiveLayer();
            committedLayers = [];
            hideClickInfo();
            showRenderNotice([result || { reason: 'render_failed' }], context);
            updateSpacingNotice([]);
        }
    }

    // Render the single-region view in the current mode and commit it when it lands —
    // unless something newer has started meanwhile. Both modes go through the one
    // pipeline (plan §3A), so the Interpolated layer is registered on the actual grid
    // axis (GA-025) and the Grid layer on the edge-extended one (GA-051).
    function updateHeatmapLayer(grid, bounds, { preferWorker = false } = {}) {
        if (!grid || grid.length === 0 || !bounds) return Promise.resolve(null);
        if (typeof HeatmapGenerator === 'undefined') {
            console.error('[updateHeatmapLayer] HeatmapGenerator not loaded');
            return Promise.resolve(null);
        }
        const generation = ++_renderGeneration;
        const request = makeRenderRequest(grid, bounds, boundary, generation, { preferWorker });
        return HeatmapGenerator.renderRequest(request).then((result) => result, (error) => {
            console.error('[updateHeatmapLayer] Render failed:', error);
            return { status: 'degraded', reason: 'render_failed', details: String(error) };
        }).then((result) => {
            if (generation !== _renderGeneration) return null;   // superseded
            commitSingleResult(result, grid, bounds);
            return result;
        });
    }

    // Re-render whatever is loaded, in the current modes. Toggles and scale changes use
    // this: it renders once, through one path. (The toggle handlers used to call both the
    // polygon and the single-region renderer, and the single one twice.)
    function rerenderCurrent() {
        hideClickInfo();
        if (polygonsMeta && polygonsMeta.length > 0) return renderAllPolygonHeatmaps();
        return updateHeatmapLayer(currentGrid, currentBounds);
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
        `;
        document.body.appendChild(toggleDiv);

        toggleDiv.querySelectorAll('input[name="display_mode"]').forEach(radio => {
            radio.addEventListener('change', function() {
                displayMode = this.value;
                // rerenderCurrent() starts a new render generation, so any in-flight render
                // for the previous metric is discarded when it lands.
                rerenderCurrent();
                updateLegendForDisplayMode();
            });
        });
        updateLegendForDisplayMode();
    }

    function createRenderModeToggle() {
        const toggleDiv = document.createElement('div');
        toggleDiv.id = 'coverage-render-toggle';
        toggleDiv.className = constMode === 'live'
            ? 'coverage-render-toggle--live'
            : '';
        toggleDiv.innerHTML = `
            <span class="coverage-render-label">View</span>
            <label><input type="radio" name="render_mode" value="interpolated" checked> <span>Interpolated</span></label>
            <label><input type="radio" name="render_mode" value="grid_actual"> <span>Grid (Actual Values)</span></label>
        `;
        document.body.appendChild(toggleDiv);
        toggleDiv.querySelectorAll('input[name="render_mode"]').forEach((radio) => {
            radio.addEventListener('change', function() {
                renderMode = this.value;
                // A mode switch only re-renders the already-loaded data; it never fetches RF
                // data (A-16), and its new generation discards any in-flight render (A-21).
                rerenderCurrent();
            });
        });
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
                satEntities[satId] = createSatelliteEntity(satId, position, satelliteLabelText(sat, satId), style);
            }
        });

        // Remove satellites that are no longer in the list
        Object.keys(satEntities).forEach(id => {
            if (!validSatIds.has(id)) {
                viewer.entities.remove(satEntities[id]);
                delete satEntities[id];
            }
        });

        // requestRenderMode is on, so the scene only repaints when asked. Entity
        // position assignment above uses a constant Cartesian3, and whether Cesium
        // auto-requests a render for that is version-dependent — so ask explicitly.
        // This matters most on the live poll path, where satellites move while the
        // coverage grid is unchanged and no heatmap update fires to request one.
        viewer.scene.requestRender();
    }

    // Click handler for grid info
    const clickInfo = document.getElementById('click-info');
    const handler = new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas);

    handler.setInputAction(function(movement) {
        const cartesian = viewer.camera.pickEllipsoid(movement.position, viewer.scene.globe.ellipsoid);
        if (!cartesian) {
            hideClickInfo();
            return;
        }
        const cartographic = Cesium.Cartographic.fromCartesian(cartesian);
        handleSelectionAt(Cesium.Math.toDegrees(cartographic.latitude), Cesium.Math.toDegrees(cartographic.longitude));
    }, Cesium.ScreenSpaceEventType.LEFT_CLICK);

    // Resolve a selection against every layer actually on the globe, topmost first, with
    // the generator's pure resolver (GA-150 – GA-159) — so selection and rendering share
    // one boundary decision in both modes (GA-154). Exposed on window for the browser
    // tests, the same way __coverageViewer is: a synthetic canvas click cannot target a
    // chosen latitude and longitude.
    function handleSelectionAt(clickLat, clickLon) {
        for (let k = committedLayers.length - 1; k >= 0; k--) {
            const { result, grid } = committedLayers[k];
            const selection = HeatmapGenerator.resolveSelection(result, grid, clickLat, clickLon);
            if (selection.kind === 'point') {
                showPointInfo(selection.point);
                return selection;
            }
            if (selection.kind === 'no_data') {
                showNoDataInfo(selection);
                return selection;
            }
        }
        hideClickInfo();
        return { kind: 'none' };
    }
    window.__coverageSelectAt = handleSelectionAt;

    // Test/diagnostic view of what is on the globe — read-only.
    window.__coverageRenderState = () => ({
        renderMode,
        displayMode,
        committed: committedLayers.map(({ result, grid }) => ({
            firstValue: grid.length ? HeatmapGenerator.pointValue(grid[0], null) : null,
            pointCount: grid.length,
            status: result.status,
            mode: result.mode,
            renderBounds: result.renderBounds,
            rasterWidth: result.rasterWidth,
            rasterHeight: result.rasterHeight,
            route: result.route,
            compatibilityReason: result.compatibilityReason || null,
            hasMembership: Boolean(result.insideBoundary),
        })),
        loadedGridJson: JSON.stringify(currentGrid),
        loadedBoundsJson: JSON.stringify(currentBounds),
        notice: (document.getElementById('coverage-grid-notice') || {}).textContent || '',
        spacingNote: (document.getElementById('coverage-spacing-note') || {}).textContent || '',
    });

    function presentClickInfo(lines) {
        clickInfo.innerHTML = lines.join('');
        const closeBtn = clickInfo.querySelector('.click-info-close');
        if (closeBtn) {
            closeBtn.addEventListener('click', function(e) {
                e.preventDefault();
                e.stopPropagation();
                hideClickInfo();
            });
        }
        clickInfo.style.display = 'block';
    }

    function clickInfoHeader(title) {
        return `<div class="click-info-header"><div class="metrics">${title}</div><button type="button" class="click-info-close" aria-label="Close link analysis panel" title="Close">&times;</button></div>`;
    }

    // GA-155: a position the payload never computed — distinct from "no coverage".
    function showNoDataInfo(selection) {
        presentClickInfo([
            clickInfoHeader('Grid Cell'),
            `<div class="coords">Lat: ${selection.lat.toFixed(4)}, Lon: ${selection.lon.toFixed(4)}</div>`,
            '<div class="coords">No result available</div>',
        ]);
    }

    // GA-101 vs GA-155: a computed sentinel (<= -900) is "No coverage"; "No result
    // available" is reserved for positions that were never computed.
    function formatRxPower(value) {
        return value > -900 ? `${value.toFixed(RF_DECIMALS)} dBm` : 'No coverage';
    }

    function showPointInfo(nearest) {
        const isSingleSat = constMode === 'fixed' || isMultibeam;
        // Same alias rules as the heatmap — this was the third copy of the expression and
        // still tested `!== undefined`, so a point with `rssi: null, rx: -108` rendered
        // -108 on the map but reported "N/A" in the panel.
        const rxPowerVal = HeatmapGenerator.pointValue(nearest, null);

        // Build info panel HTML
        const lines = [];

        if (isMultibeam) {
            // Multibeam CINR click info
            const title = 'Multibeam CINR Analysis';
            const satelliteName = multibeamConfig?.satellite_name || multibeamConfig?.satellite_id || 'GEO-1';
            lines.push(clickInfoHeader(title));
            lines.push(`<div class="coords">Lat: ${nearest.lat.toFixed(4)}, Lon: ${nearest.lon.toFixed(4)}</div>`);
            lines.push(`<div class="coords">Satellite: ${satelliteName}</div>`);
            if (nearest.serving_beam) {
                lines.push(`<div class="coords">Beam: ${nearest.serving_beam} (G${nearest.serving_freq_group || '?'})</div>`);
            }
            const cinrVal = nearest.cinr_db;
            const hasCinr = cinrVal !== null && cinrVal !== undefined && !isNaN(cinrVal) && cinrVal > -900;
            lines.push(`<div class="coords">CINR: ${hasCinr ? cinrVal.toFixed(RF_DECIMALS) + ' dB' : 'N/A'}</div>`);
            const cVal = nearest.c_dbm;
            const hasC = cVal !== null && cVal !== undefined && !isNaN(cVal) && cVal > -900;
            lines.push(`<div class="coords">C (carrier): ${hasC ? cVal.toFixed(RF_DECIMALS) + ' dBm' : 'N/A'}</div>`);
            const iVal = nearest.i_dbm;
            const hasI = iVal !== null && iVal !== undefined && !isNaN(iVal) && iVal > -900;
            lines.push(`<div class="coords">I (interference): ${hasI ? iVal.toFixed(RF_DECIMALS) + ' dBm' : 'None'}</div>`);
            if (Number.isFinite(nearest.n_dbm)) {
                lines.push(`<div class="coords">N (noise): ${nearest.n_dbm.toFixed(RF_DECIMALS)} dBm</div>`);
            }
            lines.push(`<div class="coords">Rx Power: ${formatRxPower(rxPowerVal)}</div>`);
            const cnValMb = nearest.cn_db;
            const hasCnMb = cnValMb !== null && cnValMb !== undefined && !isNaN(cnValMb);
            lines.push(`<div class="coords">C/N: ${hasCnMb ? cnValMb.toFixed(RF_DECIMALS) + ' dB' : 'N/A'}</div>`);
            addDigitalLinkMetrics(lines, nearest);
        } else {
            // Standard coverage click info
            const title = isSingleSat ? 'Satellite Link Analysis' : 'Best Satellite Link Analysis';
            const satLabel = isSingleSat ? 'Satellite' : 'Best Sat';
            lines.push(clickInfoHeader(title));
            lines.push(`<div class="coords">Lat: ${nearest.lat.toFixed(4)}, Lon: ${nearest.lon.toFixed(4)}</div>`);
            // Earth-fixed: resolve the serving assignment/satellite by canonical id and
            // show the pointing/serving-target metadata. Nadir points lack these fields,
            // so addTextMetric/addNumberMetric skip them.
            const assignment = resolveAssignment(nearest) || nearest;
            const satellite = resolveSatellite(nearest, assignment);
            const displayedSatId = assignment.sat_id || nearest.sat_id || satellite?.id;
            if (displayedSatId) {
                lines.push(`<div class="coords">${satLabel}: ${satelliteDisplayLabel(displayedSatId, satellite)}</div>`);
            }
            addTextMetric(lines, 'Pointing mode', assignment.pointing_mode);
            addTextMetric(lines, 'Serving target ID', assignment.serving_target_id);
            addTextMetric(lines, 'Serving target', assignment.serving_target);
            addNumberMetric(lines, 'Steering angle', assignment.steering_deg ?? assignment.steering_angle_deg, 2, ' deg');
            addNumberMetric(lines, 'Target elevation', assignment.target_elevation_deg, 2, ' deg');
            if (assignment.beam_idle !== undefined) addTextMetric(lines, 'Beam idle', assignment.beam_idle ? 'Yes' : 'No');
            // "In Field of Regard" is deliberately not shown: in Coverage it is "Yes" on every
            // served cell (already evident from the serving target and steering above) and
            // blank on every unserved cell. The no-coverage reason below explains unserved cells.
            addTextMetric(lines, 'No coverage reason', assignment.no_coverage_reason || assignment.beam_idle_reason);
            lines.push(`<div class="coords">Rx Power: ${formatRxPower(rxPowerVal)}</div>`);
            const cnVal = nearest.cn_db;
            const hasCn = cnVal !== null && cnVal !== undefined && !isNaN(cnVal);
            lines.push(`<div class="coords">C/N: ${hasCn ? cnVal.toFixed(RF_DECIMALS) + ' dB' : 'N/A'}</div>`);
            addDigitalLinkMetrics(lines, nearest);
        }

        // Optional metrics - only show when finite. A no-coverage earth-fixed
        // cell carries elevation_deg/distance_km = null (not undefined), so a
        // presence-only guard would let null.toFixed() throw on the common case
        // of clicking an uncovered cell (R8-16).
        if (Number.isFinite(nearest.elevation_deg)) {
            lines.push(`<div class="coords">Elevation: ${nearest.elevation_deg.toFixed(1)}\u00B0</div>`);
        }
        if (Number.isFinite(nearest.distance_km)) {
            lines.push(`<div class="coords">Distance: ${nearest.distance_km.toFixed(0)} km</div>`);
        }
        // Loss metrics are RF values too (GA-156) - only show if enabled (value > 0)
        if (nearest.atm_total_db > 0) {
            lines.push(`<div class="coords">Atmospheric: ${nearest.atm_total_db.toFixed(RF_DECIMALS)} dB</div>`);
        }
        if (nearest.polarization_loss_db > 0) {
            lines.push(`<div class="coords">Polarization Loss: ${nearest.polarization_loss_db.toFixed(RF_DECIMALS)} dB</div>`);
        }
        presentClickInfo(lines);
    }

    document.addEventListener('keydown', function(e) {
        if (e.key === 'Escape') {
            hideClickInfo();
        }
    });

    document.addEventListener('pointerdown', function(e) {
        const panel = document.getElementById('click-info');
        if (!panel || panel.style.display === 'none' || panel.contains(e.target)) {
            return;
        }
        hideClickInfo();
    });

    // Access-order (true LRU) eviction for the timestep cache.
    //
    // This used to sort by timestep NUMBER and evict the lowest non-zero index, which made
    // backward scrubbing self-defeating: with the cache full around index 200, fetching
    // index 5 inserted it and then immediately evicted it as the new lowest key, so
    // fetchAndCacheTimestep returned undefined for a timestep it had just fetched. The
    // display then never advanced and the next tick refetched it, looping. Special-casing
    // index 0 hid the symptom only at index 0.
    //
    // Invariant: never evict what was just requested.
    const _cacheAccessOrder = [];   // least-recently-used first

    function touchCacheEntry(idx) {
        const at = _cacheAccessOrder.indexOf(idx);
        if (at !== -1) _cacheAccessOrder.splice(at, 1);
        _cacheAccessOrder.push(idx);
    }

    function maybePruneCache(protectIdx = null) {
        while (_cacheAccessOrder.length > MAX_CACHED_TIMESTEPS) {
            // Find the least-recently-used entry that is not the one we just touched.
            const victimAt = _cacheAccessOrder.findIndex(k => k !== protectIdx);
            if (victimAt === -1) break;   // everything is protected; nothing to do
            const victim = _cacheAccessOrder.splice(victimAt, 1)[0];
            delete timestepCache[victim];
        }
    }

    // A /timestep fetch that fails (non-OK response, or a network/JSON error)
    // must put playback into a visible, terminal state and STOP the fetch loop,
    // not be logged and swallowed while the viewer silently re-requests the same
    // index on every clock tick (R9-04). The R8-18 `throw` alone did not achieve
    // this: the catch two lines below turned it back into a resolved `undefined`,
    // which Promise.all reads as success and the display code reads as "no data,
    // keep the previous frame".
    let timestepFetchFailed = false;
    function reportTimestepFetchFailure(idx, err) {
        timestepFetchFailed = true;
        // Pause playback so the clock tick stops re-requesting the failed frame.
        try { if (viewer && viewer.clock) viewer.clock.shouldAnimate = false; } catch (_) { /* no clock */ }
        let notice = document.getElementById('coverage-timestep-error');
        if (!notice) {
            notice = document.createElement('div');
            notice.id = 'coverage-timestep-error';
            notice.setAttribute('role', 'alert');
            document.body.appendChild(notice);
        }
        const detail = err && err.message ? err.message : String(err);
        notice.textContent = `Playback stopped: timestep ${idx} could not be loaded (${detail}). Reload the page to retry.`;
        notice.style.display = 'block';
    }

    /**
     * Fetch and cache a timestep with race condition prevention
     */
    async function fetchAndCacheTimestep(idx) {
        if (timestepCache[idx]) {
            if (ANIM_DEBUG) debugMetrics.cacheHits++;
            touchCacheEntry(idx);   // a hit is an access — keeps hot entries alive
            return timestepCache[idx];
        }
        // Once a terminal fetch failure has been reported, do not keep issuing
        // network requests for uncached timesteps — that unbounded refetch is
        // exactly what R9-04 closes. Return the (absent) cache entry, no fetch.
        if (timestepFetchFailed) return timestepCache[idx];
        // Return the in-progress promise so callers can await the same fetch — not stale undefined
        if (pendingFetches.has(idx)) {
            return pendingFetches.get(idx);
        }
        if (ANIM_DEBUG) {
            debugMetrics.cacheMisses++;
            if (debugMetrics.fetchedIndices.has(idx)) {
                debugMetrics.redundantFetches++;
                debugLog('CACHE', `Redundant fetch for index ${idx}`);
            }
            debugMetrics.fetchedIndices.add(idx);
        }
        if (ANIM_DEBUG && pendingFetches.size + 1 > debugMetrics.maxInFlight) {
            debugMetrics.maxInFlight = pendingFetches.size + 1;
        }
        const fetchPromise = (async () => {
        try {
            // run_id is required: /timestep/ on the server calls
            // _restore_new_live_run_from_request(), which rebuilds the entire user state
            // (satrecs, epoch, AOI, cached RF params) from it. Dropping it makes a
            // live/TLE-import run return an empty-timesteps 400 that looks like a cache bug.
            //
            // No compact=1: the compact payload is deferred to its own PR — it drops PFD
            // and click-panel fields and assumes every timestep shares timestep 0's geometry.
            const runId = new URLSearchParams(window.location.search).get('run_id');
            const qs = new URLSearchParams();
            if (ANIM_DEBUG) qs.set('timing', '1');
            if (runId) qs.set('run_id', runId);
            const query = qs.toString();
            const fetchUrl = `/timestep/${idx}${query ? '?' + query : ''}`;
            const t0 = ANIM_DEBUG ? performance.now() : 0;
            const resp = await fetch(fetchUrl);
            // A non-OK /timestep (e.g. 400 when the run state is gone, or 409/500)
            // must not be swallowed into a silent frozen frame — raise so the
            // catch below halts playback and surfaces it instead of returning
            // undefined and stalling on the prior frame (R8-18/R9-04). Pull the
            // structured server error (typed envelope or {error}) so the operator
            // sees the actual code — e.g. coverage_assignment_merge_failed — not
            // just the HTTP status (R10-04).
            if (!resp.ok) {
                let serverCode = '';
                try {
                    const body = await resp.json();
                    const first = (body && Array.isArray(body.errors)) ? body.errors[0] : null;
                    serverCode = (first && (first.code || first.message)) || (body && body.error) || '';
                } catch (_) { /* non-JSON or empty error body */ }
                const suffix = serverCode ? ` — ${serverCode}` : '';
                throw new Error(`timestep ${idx} fetch failed: HTTP ${resp.status}${suffix}`);
            }
            {
                const data = await resp.json();
                timestepCache[idx] = data;
                touchCacheEntry(idx);
                // Protect the entry we just fetched — evicting it here is what broke
                // backward scrubbing, since the function then returns undefined below.
                maybePruneCache(idx);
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
            // Surface the failure and halt playback/refetch instead of resolving
            // undefined as if the fetch had succeeded (R9-04).
            reportTimestepFetchFailure(idx, e);
        } finally {
            pendingFetches.delete(idx);
        }
        return timestepCache[idx];
        })(); // end fetchPromise IIFE
        pendingFetches.set(idx, fetchPromise);
        return fetchPromise;
    }

    /**
     * Ensure both timesteps are cached, with prefetching
     */
    async function ensureTimestepsCached(idx0, idx1) {
        const promises = [];
        // Mark the timesteps we are about to use as most-recently-used BEFORE awaiting.
        // A cached hit never reaches fetchAndCacheTimestep, so without this it is never
        // touched: it can sit at the LRU end and be evicted by the prune that runs when
        // the adjacent fetch below lands — dropping the very frame being displayed and
        // forcing an immediate refetch.
        if (timestepCache[idx0]) touchCacheEntry(idx0);
        if (idx1 !== idx0 && timestepCache[idx1]) touchCacheEntry(idx1);

        // fetchAndCacheTimestep now returns the in-progress promise when already pending,
        // so we don't need the !pendingFetches.has() guard here — dedup is handled inside.
        if (!timestepCache[idx0]) {
            promises.push(fetchAndCacheTimestep(idx0));
        }
        if (idx1 !== idx0 && !timestepCache[idx1]) {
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
        updateHeatmapLayer(currentGrid, currentBounds);
    }
    updateAllSatellites(points, null);
    createDisplayModeToggle();
    createRenderModeToggle();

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
        touchCacheEntry(0);
    }

    // === MODE-SPECIFIC LOGIC ===

    // Download handlers are installed unconditionally, outside the mode-selection
    // branches below. They used to be assigned inside the final `else` (live polling),
    // while the template block that calls them renders only when const_mode != 'live' --
    // exact inverse conditions. So fixed, playback, single-timestep synthetic/replay and
    // GEO multibeam rendered links to functions that were never defined, and the CSV
    // links that worked before Phase 4 stopped working (PH4-02). Polling and Stop stay
    // mode-specific; these must not.
    // A reloaded (replay) viewer has no run_id; it carries the saved project's name
    // instead, so the download is that project's complete CSV, not Current's.
    window.openCoverageLog = function() {
        const search = new URLSearchParams(window.location.search);
        const runId = search.get('run_id');
        const project = runId ? null : search.get('project');
        if (project) {
            window.location.href = '/coverage_log?project=' + encodeURIComponent(project);
            return;
        }
        window.location.href = '/coverage_log' + (runId ? '?run_id=' + encodeURIComponent(runId) : '');
    };

    window.openCoverageManifest = function() {
        const search = new URLSearchParams(window.location.search);
        const runId = search.get('run_id');
        const project = runId ? null : search.get('project');
        window.location.href = '/coverage_log?download=manifest'
            + (runId ? '&run_id=' + encodeURIComponent(runId) : '')
            + (project ? '&project=' + encodeURIComponent(project) : '');
    };

    window.openMultibeamLog = function(manifest) {
        const runId = new URLSearchParams(window.location.search).get('run_id');
        const params = new URLSearchParams();
        if (manifest) params.set('download', 'manifest');
        if (runId) params.set('run_id', runId);
        const query = params.toString();
        window.location.href = '/multibeam_log' + (query ? '?' + query : '');
    };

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
                        ...CesiumHelpers.getLabelStyleOverrides(),
                    },
                });
            });
            // requestRenderMode: these markers are added once and would otherwise not
            // appear until some other event happened to trigger a repaint.
            viewer.scene.requestRender();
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
            let scheduledRaf = false;
            let renderGen = -1;   // set once the render starts; -1 means "never started"

            try {
                await ensureTimestepsCached(index, Math.min(index + 1, numTimesteps - 1));
                const ts = timestepCache[index];

                if (ts && (ts.grid || ts.polygons)) {
                    const renderT0 = ANIM_DEBUG ? performance.now() : 0;

                    if (ts.polygons) {
                        latestPolygonBuckets = ts.polygons;
                        renderAllPolygonHeatmaps();

                        // Update satellites from timestep data (synchronized with heatmap)
                        if (ts.satellites && ts.satellites.length > 0) {
                            updateAllSatellites(ts.satellites, null);
                        }

                        if (ANIM_DEBUG) {
                            debugMetrics.lastRenderMs = performance.now() - renderT0;
                            debugMetrics.displayedCount++;
                        }
                    } else {
                        currentGrid = ts.grid;
                        currentBounds = ts.bounds || currentBounds;
                        // Render off the main thread where possible while we still have async
                        // context, then commit inside the RAF to keep GPU work on the frame boundary.
                        // Render-generation token: capture before awaiting, re-check after. A mode
                        // switch (or a newer timestep) while the render is in flight must not be
                        // overwritten by the result that was already in flight.
                        renderGen = ++_renderGeneration;
                        const frameGrid = currentGrid;
                        const frameBounds = currentBounds;
                        const request = makeRenderRequest(frameGrid, frameBounds, boundary, renderGen,
                            { source: 'playback', preferWorker: true });
                        let result;
                        try {
                            result = await HeatmapGenerator.renderRequest(request);
                        } catch (error) {
                            console.error('[playback] Render failed:', error);
                            result = { status: 'degraded', reason: 'render_failed', details: String(error) };
                        }
                        if (renderGen !== _renderGeneration) {
                            // Superseded while awaiting — drop this result silently.
                            return;
                        }
                        scheduledRaf = true;
                        requestAnimationFrame(() => {
                            if (renderGen !== _renderGeneration) {
                                isFetching = false;
                                return;
                            }
                            // A declined frame removes the layer and reports — it never falls
                            // through to a second render, and never leaves the previous
                            // timestep's imagery under the new timestep's clock.
                            commitSingleResult(result, frameGrid, frameBounds, `Step ${index + 1} / ${numTimesteps}`);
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
                            lastDisplayedIndex = index;
                            isFetching = false;
                        });
                    }
                }
            } finally {
                // Only release lock here if no RAF was scheduled (error path, no grid data, or
                // the render was superseded). Only advance lastDisplayedIndex if this render
                // actually reached the screen — a superseded render must not claim the index,
                // or the next tick will skip re-rendering it in the newly selected mode.
                if (!scheduledRaf) {
                    const superseded = renderGen !== -1 && renderGen !== _renderGeneration;
                    if (!superseded && timestepCache[index] && (timestepCache[index].grid || timestepCache[index].polygons)) {
                        lastDisplayedIndex = index;
                    }
                    isFetching = false;
                }
            }
        }

        // Sliding-window prefetcher: keep the next PREFETCH_AHEAD timesteps cached ahead of
        // the current playback position. Replaces the old eager full-prefetch which saturated
        // CPU and consumed ~800 MB heap. Now caps at ~PREFETCH_AHEAD * payloadSize (~40 MB).
        const PREFETCH_AHEAD = 5;

        function prefetchWindow(currentIdx) {
            const limit = Math.min(currentIdx + PREFETCH_AHEAD, numTimesteps - 1);
            for (let i = currentIdx + 1; i <= limit; i++) {
                if (!timestepCache[i] && !pendingFetches.has(i)) {
                    fetchAndCacheTimestep(i); // fire-and-forget
                }
            }
            if (ANIM_DEBUG && !debugMetrics.prefetchDone) {
                if (Object.keys(timestepCache).length >= numTimesteps) {
                    debugMetrics.prefetchDone = true;
                    debugLog('PREFETCH', `Window complete: ${Object.keys(timestepCache).length}/${numTimesteps} cached`);
                }
            }
        }

        // Initialize playback with discrete satellite updates (synchronized with heatmap)
        (async function initPlayback() {
            // Configure Cesium clock for timeline widget (without satellite interpolation)
            if (epochIso && numTimesteps > 1) {
                const startTime = Cesium.JulianDate.fromIso8601(epochIso);
                const durationS = (numTimesteps - 1) * stepS;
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
            let playbackResetAtEnd = false;

            function resetPlaybackToStart(clock) {
                clock.currentTime = clock.startTime.clone();
                clock.shouldAnimate = true;
                playbackResetAtEnd = true;
                lastDisplayedIndex = -1;
                const timestepEl = document.getElementById('timestep-display');
                if (timestepEl) {
                    timestepEl.textContent = `Step 1 / ${numTimesteps}`;
                }
                fetchAndDisplayTimestep(0);
                prefetchWindow(0);
            }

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

                if (currentIndex < numTimesteps - 1) {
                    playbackResetAtEnd = false;
                }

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
                // Always advance the prefetch window, even if this tick didn't change the display index
                prefetchWindow(currentIndex);

                if (
                    !playbackResetAtEnd &&
                    clock.multiplier > 0 &&
                    currentIndex === numTimesteps - 1 &&
                    Cesium.JulianDate.greaterThanOrEquals(clock.currentTime, clock.stopTime)
                ) {
                    resetPlaybackToStart(clock);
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

            // Seed the initial lookahead window (timesteps 1–PREFETCH_AHEAD)
            prefetchWindow(0);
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
        const stoppedMessageEl = document.getElementById('stopped-message');

        if (constMode === 'live' && recordingPanel) {
            recordingPanel.style.display = 'block';
            totalDurationEl.textContent = formatElapsed(durationS);
        }

        let sessionActive = true;
        let latestPollSequence = 0;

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

        function showStopped(finalTime, message = '') {
            if (recordingPanel) recordingPanel.style.display = 'none';
            if (stoppedPanel) {
                stoppedPanel.style.display = 'block';
                if (finalTimeEl) finalTimeEl.textContent = finalTime;
                if (stoppedMessageEl) {
                    stoppedMessageEl.textContent = message;
                    stoppedMessageEl.style.display = message ? 'block' : 'none';
                }
            }
        }

        async function poll() {
            const pollStartTime = Date.now();
            const pollT0 = ANIM_DEBUG ? performance.now() : 0;
            const pollSequence = ++latestPollSequence;

            try {
                const runId = new URLSearchParams(window.location.search).get('run_id');
                const resp = await fetch('/poll' + (runId ? '?run_id=' + encodeURIComponent(runId) : ''));
                const pollData = await resp.json();
                if (pollSequence !== latestPollSequence) return;

                updateClutterNotices(pollData.clutter);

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
                    showStopped(formatElapsed(pollData.elapsed_seconds || 0), pollData.error);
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
        rerenderCurrent();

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
            hideClickInfo();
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
