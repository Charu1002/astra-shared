/**
 * Footprint Viewer - Cesium-based satellite footprint visualization
 *
 * Displays per-satellite coverage polygons where received power >= threshold.
 * Supports both pre-computed (synthetic) and live polling modes.
 * Supports multibeam GEO footprints with beam-tessellation CINR heatmap.
 */

// ============================================================================
// Configuration and State
// ============================================================================

const configEl = document.getElementById('footprint-config');
const config = JSON.parse(configEl.dataset.config || '{}');
const CONST_MODE = configEl.dataset.constMode || 'synthetic';
const CESIUM_TOKEN = configEl.dataset.cesiumToken;
const REFRESH_SEC = parseInt(configEl.dataset.refreshSec || '5', 10);
const DURATION_H = parseFloat(configEl.dataset.durationH || '0.25');
const NUM_TIMESTEPS = parseInt(configEl.dataset.numTimesteps || '0', 10);
const RX_THRESHOLD = parseFloat(configEl.dataset.rxThreshold || '-110');
const EPOCH_ISO = configEl.dataset.epochIso || null;
const IS_MULTIBEAM = configEl.dataset.multibeam === 'true';
const openedParams = new URLSearchParams(window.location.search);
const openedRunId = openedParams.get('run_id');
if (openedRunId && window.opener?.storeCurrentRunId) window.opener.storeCurrentRunId(openedRunId, openedParams.get('run_token'));

function positionFootprintPanels() {
    const info = document.getElementById('info');
    const loading = document.getElementById('loading');
    const legend = document.getElementById('legend');
    const toggle = document.getElementById('cinr-toggle');

    if (!info) return;

    const infoRect = info.getBoundingClientRect();

    // Loading panel
    if (loading) {
        loading.style.left = `${infoRect.left}px`;
        loading.style.top = `${infoRect.bottom + 10}px`;
        loading.style.width = `${infoRect.width}px`;
    }

    // Legend panel
    if (legend) {
        let legendTop = infoRect.bottom + 10;

        if (loading && loading.style.display !== 'none') {
            const loadingRect = loading.getBoundingClientRect();
            legendTop = loadingRect.bottom + 10;
        }

        legend.style.left = `${infoRect.left}px`;
        legend.style.top = `${legendTop}px`;
    }
    
    if (legend && toggle) {
        const legendRect = legend.getBoundingClientRect();

        toggle.style.left = `${legendRect.left}px`;
        toggle.style.top = `${legendRect.bottom + 10}px`;
        toggle.style.right = 'auto';
    }

}


positionFootprintPanels();
window.addEventListener('resize', positionFootprintPanels);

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
    lastNumFootprints: 0,
    fetchHistory: [],       // ring buffer: {idx, fetchMs, serverMs, renderMs, ts}

    // Concurrent request tracking
    inFlightCount: 0,
    maxInFlight: 0,

    // Out-of-order tracking
    lastCompletedIndex: -1,
    outOfOrder: 0,

    // Redundant fetch tracking (no cache)
    fetchedIndices: {},     // {idx: count}
    redundantFetches: 0,

    // Tick tracking
    tickCount: 0,
    lastTickTime: 0,
    tickIntervalMs: 0,
    displayedCount: 0,

    // Live poll tracking
    pollCount: 0,
    pollTotalMs: 0,
    pollLastMs: 0,
    pollLastRenderMs: 0,
    pollPending: false,
    pollOverlaps: 0,

    // Issues summary
    guardRejects: 0,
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

function updateDebugOverlay(overlay) {
    if (!ANIM_DEBUG || !overlay) return;
    const m = debugMetrics;
    const avgFetch = m.fetchCount > 0 ? (m.fetchTotalMs / m.fetchCount).toFixed(1) : '—';
    const networkMs = Math.max(0, m.lastFetchMs - m.lastServerMs - m.lastRenderMs);

    const issueColor = (m.outOfOrder + m.pollOverlaps + m.redundantFetches) > 0 ? '#ff4444' : '#33ff33';

    overlay.innerHTML = `
<div style="display:flex;justify-content:space-between;margin-bottom:4px">
  <b style="color:#00bcd4">ANIM-DEBUG (footprint)</b>
  <span style="cursor:pointer;color:#888" onclick="this.parentElement.parentElement.remove()" title="Close">[X]</span>
</div>
<hr style="border-color:rgba(51,255,51,0.2);margin:4px 0">
<b>FETCHES</b> ${m.fetchCount} of ${NUM_TIMESTEPS || '?'} total
  Avg: ${avgFetch}ms | Last: ${m.lastFetchMs.toFixed(1)}ms | ${m.fetchMinMs === Infinity ? '—' : m.fetchMinMs.toFixed(1)}/${m.fetchMaxMs.toFixed(1)}ms
  Server: ${m.lastServerMs.toFixed(1)}ms | Network: ${networkMs.toFixed(1)}ms | Render: ${m.lastRenderMs.toFixed(1)}ms
  Payload: ${(m.lastPayloadBytes / 1024).toFixed(0)}KB (${m.lastNumFootprints} footprints)
<hr style="border-color:rgba(51,255,51,0.2);margin:4px 0">
<b>PLAYBACK</b>
  Ticks: ${m.tickCount} | Interval: ${m.tickIntervalMs.toFixed(1)}ms
  Displayed: ${m.displayedCount} | No cache (re-fetches every timestep)
<hr style="border-color:rgba(51,255,51,0.2);margin:4px 0">
<b style="color:${issueColor}">ISSUES</b>
  Out-of-order: ${m.outOfOrder}
  Max in-flight: ${m.maxInFlight}
  Redundant fetches: ${m.redundantFetches}
  Poll overlaps: ${m.pollOverlaps}
${m.pollCount > 0 ? `<hr style="border-color:rgba(51,255,51,0.2);margin:4px 0">
<b>LIVE POLL</b>
  Polls: ${m.pollCount} | Avg: ${(m.pollTotalMs / m.pollCount).toFixed(1)}ms | Last: ${m.pollLastMs.toFixed(1)}ms
  Render: ${m.pollLastRenderMs.toFixed(1)}ms` : ''}`;
}

// Multibeam data from config (embedded by template)
const multibeamConfig = config.multibeam_config || null;
const beamFootprints = config.beam_footprints || null;
const cinrGrid = config.cinr_grid || null;
const cinrBounds = config.cinr_bounds || null;

function updateClutterNotices(envelope) {
    const container = document.getElementById('clutter-notices');
    window.ClutterNotices?.updateContainer(container, envelope, 'coords');
}

function updateFootprintWarning(message) {
    const container = document.getElementById('footprint-warning');
    if (!container) return;
    container.textContent = message || '';
    container.style.display = message ? '' : 'none';
}

updateFootprintWarning(config.footprint_warning);

updateClutterNotices(config.clutter);

// Frequency group colors (matching coverage-viewer.js)
const FREQ_GROUP_COLORS = ['#4e79a7', '#e15759', '#76b7b2', '#f28e2b'];

// Satellite colors (distinct palette)
const SAT_COLORS = [
    Cesium.Color.fromCssColorString('#26c6da'),  // Cyan
    Cesium.Color.fromCssColorString('#ff9800'),  // Orange
    Cesium.Color.fromCssColorString('#9c27b0'),  // Purple
    Cesium.Color.fromCssColorString('#4caf50'),  // Green
    Cesium.Color.fromCssColorString('#f44336'),  // Red
    Cesium.Color.fromCssColorString('#2196f3'),  // Blue
    Cesium.Color.fromCssColorString('#ffeb3b'),  // Yellow
    Cesium.Color.fromCssColorString('#e91e63'),  // Pink
    Cesium.Color.fromCssColorString('#00bcd4'),  // Teal
    Cesium.Color.fromCssColorString('#ff5722'),  // Deep Orange
];

// State
let viewer = null;
let footprintEntities = {};  // keyed by sat_id for in-place updates
let satelliteEntities = {};  // keyed by sat_id for in-place updates
let currentTimestepIndex = 0;
let playbackInterval = null;
let sessionActive = true;
let satColorMap = {};  // Maps sat_id to color index
let tessellationLayer = null;  // Beam tessellation imagery layer
let rxHeatmapLayer = null;     // Rx power imagery layer (multibeam toggle)
let displayMode = 'cinr';      // 'cinr' or 'rx' (multibeam toggle state)

// ============================================================================
// Initialization
// ============================================================================

Cesium.Ion.defaultAccessToken = CESIUM_TOKEN;

viewer = new Cesium.Viewer('cesiumContainer', {
    baseLayerPicker: true,
    geocoder: false,
    homeButton: false,
    sceneModePicker: false,
    navigationHelpButton: false,
    animation: true,
    timeline: true,
    fullscreenButton: false,
    selectionIndicator: true,
    infoBox: false,
    baseLayerPicker: true,
});
CesiumHelpers.fixLabelRendering(viewer);

// Limit playback speed range to prevent desync at high speeds
// Positive values only - Cesium creates negative equivalents automatically
viewer.animation.viewModel.setShuttleRingTicks([0.5, 1, 2, 5, 10, 15, 20]);

// Label diagnostics (Ctrl+Shift+D to toggle panel)
CesiumHelpers.initLabelDiagnostics(viewer);

// Configure timeline for synthetic and replay modes
if (CONST_MODE !== 'live' && NUM_TIMESTEPS > 0 && !IS_MULTIBEAM) {
    const startTime = EPOCH_ISO
        ? Cesium.JulianDate.fromIso8601(EPOCH_ISO)
        : Cesium.JulianDate.now();
    const stepS = config.step_s || 30;
    const totalSeconds = NUM_TIMESTEPS * stepS;
    const endTime = Cesium.JulianDate.addSeconds(startTime, totalSeconds, new Cesium.JulianDate());

    viewer.clock.startTime = startTime;
    viewer.clock.stopTime = endTime;
    viewer.clock.currentTime = startTime;
    viewer.clock.clockRange = Cesium.ClockRange.LOOP_STOP;
    // Set default multiplier: 5x for replay (matches coverage), 1x for synthetic
    viewer.clock.multiplier = (CONST_MODE === 'replay') ? 5 : 1;
    viewer.clock.shouldAnimate = true;

    viewer.timeline.zoomTo(startTime, endTime);

    // Listen for clock changes
    viewer.clock.onTick.addEventListener(onClockTick);
}

// Ensure globe is visible even without imagery tiles (prevent all-black globe)
viewer.scene.globe.enableLighting = false;

// Hide loading indicator
//document.getElementById('loading').style.display = 'none';

// Hide animation and timeline widgets in live mode (real-time, no playback)
if (CONST_MODE === 'live') {
    viewer.animation.container.style.display = 'none';
    viewer.timeline.container.style.display = 'none';
}

// ============================================================================
// Footprint Rendering
// ============================================================================

function getColorForSatellite(satId) {
    if (!(satId in satColorMap)) {
        satColorMap[satId] = Object.keys(satColorMap).length % SAT_COLORS.length;
    }
    return SAT_COLORS[satColorMap[satId]];
}

/**
 * Update satellite markers in-place to avoid visual desync.
 * Creates new entities only for satellites not yet tracked.
 */
function updateSatellites(satellites) {
    if (!satellites) return;
    const validIds = new Set();

    satellites.forEach(sat => {
        const satId = sat.id;
        validIds.add(satId);
        const newPos = Cesium.Cartesian3.fromDegrees(sat.lon, sat.lat, sat.alt_km * 1000);

        if (satelliteEntities[satId]) {
            // Update existing - just change position
            satelliteEntities[satId].position = newPos;
        } else {
            // Create new entity
            const color = getColorForSatellite(satId);
            satelliteEntities[satId] = viewer.entities.add({
                position: newPos,
                point: {
                    pixelSize: 8,
                    color: color,
                    outlineColor: Cesium.Color.WHITE,
                    outlineWidth: 1,
                },
                label: {
                    text: sat.name || sat.id,
                    font: '11px sans-serif',
                    fillColor: Cesium.Color.WHITE,
                    outlineColor: Cesium.Color.BLACK,
                    outlineWidth: 2,
                    style: Cesium.LabelStyle.FILL_AND_OUTLINE,
                    verticalOrigin: Cesium.VerticalOrigin.BOTTOM,
                    pixelOffset: new Cesium.Cartesian2(0, -12),
                    scale: 0.8,
                    ...CesiumHelpers.getLabelStyleOverrides(),
                },
            });
        }
    });

    // Remove stale satellites (check both string and numeric ID forms)
    Object.keys(satelliteEntities).forEach(id => {
        if (!validIds.has(id) && !validIds.has(Number(id))) {
            viewer.entities.remove(satelliteEntities[id]);
            delete satelliteEntities[id];
        }
    });
}

/**
 * Update footprint polygons in-place to avoid visual desync.
 * Uses PolygonHierarchy wrapper for explicit Cesium compatibility.
 */
function updateFootprints(footprints) {
    if (!footprints) return;
    const validIds = new Set();

    footprints.forEach(fp => {
        if (!fp.has_footprint || !fp.boundary || fp.boundary.length < 3) return;

        const satId = fp.sat_id || fp.beam_id || fp.beam_label || fp.label;
        if (!satId) return;
        validIds.add(satId);

        // Convert boundary to flat array [lon, lat, lon, lat, ...]
        const positions = [];
        fp.boundary.forEach(pt => {
            positions.push(pt[1]);  // lon
            positions.push(pt[0]);  // lat
        });

        // Use PolygonHierarchy wrapper for explicit Cesium compatibility
        const hierarchy = new Cesium.PolygonHierarchy(
            Cesium.Cartesian3.fromDegreesArray(positions)
        );

        if (footprintEntities[satId]) {
            // Update existing polygon hierarchy
            footprintEntities[satId].polygon.hierarchy = hierarchy;
        } else {
            // Create new entity
            const color = getColorForSatellite(satId);
            footprintEntities[satId] = viewer.entities.add({
                polygon: {
                    hierarchy: hierarchy,
                    material: color.withAlpha(0.3),
                    outline: true,
                    outlineColor: color.withAlpha(0.8),
                    outlineWidth: 2,
                    height: 0,  // Ground level - required for outlines
                },
            });
        }
    });

    // Remove stale footprints (check both string and numeric ID forms)
    Object.keys(footprintEntities).forEach(id => {
        if (!validIds.has(id) && !validIds.has(Number(id))) {
            viewer.entities.remove(footprintEntities[id]);
            delete footprintEntities[id];
        }
    });
}

/**
 * Render footprints and satellites by updating in-place.
 * This avoids the visual desync caused by clearing and recreating all entities.
 */
function renderFootprints(footprints, satellites) {
    updateSatellites(satellites);
    updateFootprints(footprints);
}

// ============================================================================
// Multibeam Footprint Rendering
// ============================================================================

/**
 * Create beam tessellation CINR overlay from grid data.
 * Each beam region gets its frequency group color, CINR modulates opacity.
 * @param {Array} grid - CINR grid data with serving_beam_idx per point
 * @param {Object} bounds - {west, south, east, north, latSteps, lonSteps}
 * @param {Array} beams - Beam definitions with freq_group
 * @returns {Cesium.Entity|null} - The overlay entity
 */
function createTessellationOverlay(grid, bounds, beams, cinrFloorDb = -5) {
    if (!grid || !bounds || !beams || typeof HeatmapGenerator === 'undefined') {
        return null;
    }

    // Build beam colors array indexed by beam position
    const beamColors = beams.map(b => {
        const fg = b.freq_group || 1;
        return HeatmapGenerator.parseHexColor(FREQ_GROUP_COLORS[(fg - 1) % FREQ_GROUP_COLORS.length]);
    });

    const canvas = HeatmapGenerator.generateTessellation(grid, bounds, 4, beamColors, cinrFloorDb);

    if (!canvas) return null;

    try {
        const rect = Cesium.Rectangle.fromDegrees(bounds.west, bounds.south, bounds.east, bounds.north);

        const provider = new CanvasImageryProvider({
            canvas: canvas,
            rectangle: rect,
        });

        const layer = viewer.imageryLayers.addImageryProvider(provider);

        return layer;
    } catch (e) {
        console.error('[createTessellationOverlay] Failed to create imagery layer:', e);
        return null;
    }
}

/**
 * Add beam target point markers on the globe, color-coded by frequency group.
 */
function addBeamTargetMarkers(beams) {
    if (!beams) return;

    beams.forEach((beam, idx) => {
        const fg = beam.freq_group || 1;
        const cssColor = FREQ_GROUP_COLORS[(fg - 1) % FREQ_GROUP_COLORS.length];
        const color = Cesium.Color.fromCssColorString(cssColor);

        viewer.entities.add({
            id: `beam_target_${idx}`,
            position: Cesium.Cartesian3.fromDegrees(beam.target_lon, beam.target_lat, 0),
            point: {
                pixelSize: 10,
                color: color.withAlpha(0.9),
                outlineColor: Cesium.Color.WHITE,
                outlineWidth: 2,
            },
            label: {
                text: beam.label || `Beam-${idx + 1}`,
                font: '12px sans-serif',
                fillColor: color,
                outlineColor: Cesium.Color.BLACK,
                outlineWidth: 2,
                style: Cesium.LabelStyle.FILL_AND_OUTLINE,
                verticalOrigin: Cesium.VerticalOrigin.BOTTOM,
                pixelOffset: new Cesium.Cartesian2(0, -12),
                ...CesiumHelpers.getLabelStyleOverrides(),
            },
        });
    });
}

/**
 * Build and show the multibeam legend panel with beam colors and CINR opacity scale.
 */
function showMultibeamLegend(beams, cinrFloorDb = -5) {
    const legend = document.getElementById('legend');
    if (!legend || !beams) return;

    const satelliteName = multibeamConfig?.satellite_name || multibeamConfig?.satellite_id || 'GEO-1';
    let html = `<div class="legend-title">Beam Tessellation</div>
        <div class="legend-item"><span>Satellite: ${satelliteName}</span></div>`;
    beams.forEach((beam, idx) => {
        const fg = beam.freq_group || 1;
        const color = FREQ_GROUP_COLORS[(fg - 1) % FREQ_GROUP_COLORS.length];
        html += `<div class="legend-item">
            <span class="legend-swatch" style="background:${color};"></span>
            <span>${beam.label || 'Beam-' + (idx + 1)} (FR${fg})</span>
        </div>`;
    });

    // CINR opacity scale
    html += `<div class="legend-cinr-scale">
        <div class="legend-title" style="margin-top:10px;">CINR Quality</div>
        <div class="legend-cinr-bar"></div>
        <div class="legend-range">${cinrFloorDb} dB (faint) &rarr; 30 dB (solid)</div>
    </div>`;

    legend.innerHTML = html;
    legend.style.display = 'block';
}


/**
 * Create Rx power bilinear-interpolated heatmap overlay from CINR grid data.
 * Uses the 'rx' field in each grid point (same data, different visualization).
 * @param {Array} grid - CINR grid data (each point has 'rx' field)
 * @param {Object} bounds - {west, south, east, north, latSteps, lonSteps}
 * @returns {Cesium.ImageryLayer|null} - The imagery layer
 */
function beamFootprintsToGeoJson(footprints) {
    const features = (footprints || [])
        .filter(fp => fp.has_footprint && Array.isArray(fp.boundary) && fp.boundary.length >= 3)
        .map(fp => {
            const ring = fp.boundary.map(pt => [pt[1], pt[0]]);
            const first = ring[0];
            const last = ring[ring.length - 1];
            if (first && last && (first[0] !== last[0] || first[1] !== last[1])) {
                ring.push([...first]);
            }
            return {
                type: 'Feature',
                properties: {
                    beam_label: fp.beam_label || fp.beam_id || fp.label || '',
                },
                geometry: {
                    type: 'Polygon',
                    coordinates: [ring],
                },
            };
        });

    return features.length > 0 ? { type: 'FeatureCollection', features } : null;
}

function createRxHeatmapOverlay(grid, bounds, footprints = null) {
    if (!grid || !bounds || typeof HeatmapGenerator === 'undefined') {
        return null;
    }

    // Mask grid: set rx = -999 for points below the footprint Rx threshold.
    // This makes the Rx heatmap match the beam footprint contour shape
    // instead of filling the entire rectangular bounding box.
    const maskedGrid = grid.map(pt => {
        const rx = pt.rx !== undefined ? pt.rx : pt.rssi;
        if (rx === undefined || rx === null || isNaN(rx) || rx < RX_THRESHOLD) {
            return { ...pt, rx: -999 };
        }
        return pt;
    });

    // Fully transparent for sentinels so masked areas are invisible
    const rxColorFunc = (v) => {
        if (v === null || v === undefined || isNaN(v) || v <= -900) {
            return { r: 0, g: 0, b: 0, a: 0 };
        }
        return HeatmapGenerator.receivedPowerToRgba(v);
    };

    const footprintMask = beamFootprintsToGeoJson(footprints);
    const canvas = HeatmapGenerator.generate(maskedGrid, bounds, 4, footprintMask, null, rxColorFunc);
    if (!canvas) return null;

    try {
        const rect = Cesium.Rectangle.fromDegrees(bounds.west, bounds.south, bounds.east, bounds.north);
        const provider = new CanvasImageryProvider({
            canvas: canvas,
            rectangle: rect,
        });
        const layer = viewer.imageryLayers.addImageryProvider(provider);
        return layer;
    } catch (e) {
        console.error('[createRxHeatmapOverlay] Failed to create imagery layer:', e);
        return null;
    }
}

/**
 * Switch between CINR tessellation and Rx power heatmap display modes.
 * Toggles layer visibility and updates legend.
 * @param {string} mode - 'cinr' or 'rx'
 * @param {Array} beams - Beam definitions (for CINR legend)
 * @param {number} cinrFloorDb - CINR floor value
 */
function switchDisplayMode(mode, beams, cinrFloorDb) {
    displayMode = mode;

    if (mode === 'cinr') {
        // Show tessellation, hide Rx heatmap
        if (tessellationLayer) tessellationLayer.show = true;
        if (rxHeatmapLayer) rxHeatmapLayer.show = false;
        showMultibeamLegend(beams, cinrFloorDb);
    } else {
        // Show Rx heatmap, hide tessellation
        if (tessellationLayer) tessellationLayer.show = false;
        // Lazy-create Rx heatmap on first switch
        if (!rxHeatmapLayer && cinrGrid && cinrBounds) {
            rxHeatmapLayer = createRxHeatmapOverlay(cinrGrid, cinrBounds, beamFootprints);
        }
        if (rxHeatmapLayer) rxHeatmapLayer.show = true;
        showRxPowerLegend();
    }
}

/**
 * Show Rx power legend (gradient bar with dBm range).
 * Replaces CINR legend content when in Rx display mode.
 */
function showRxPowerLegend() {
    const legend = document.getElementById('legend');
    if (!legend) return;

    legend.innerHTML = `
        <div class="legend-title">Rx Power</div>
        <div class="bar" style="height:12px;border-radius:2px;margin:4px 0;background:linear-gradient(to right,#ff0000,#ffff00,#00ff00);"></div>
        <div class="legend-range">-130 dBm (red) to -60 dBm (green)</div>
    `;
    legend.style.display = 'block';
}

// ============================================================================
// Playback Control (Synthetic Mode)
// ============================================================================

function onClockTick(clock) {
    if (CONST_MODE === 'live' || IS_MULTIBEAM) return;

    if (ANIM_DEBUG) {
        const now = performance.now();
        if (debugMetrics.lastTickTime > 0) {
            debugMetrics.tickIntervalMs = now - debugMetrics.lastTickTime;
        }
        debugMetrics.lastTickTime = now;
        debugMetrics.tickCount++;
    }

    const stepS = config.step_s || 30;
    const elapsedSeconds = Cesium.JulianDate.secondsDifference(clock.currentTime, clock.startTime);
    const newIndex = Math.floor(elapsedSeconds / stepS);

    if (newIndex !== currentTimestepIndex && newIndex >= 0 && newIndex < NUM_TIMESTEPS) {
        currentTimestepIndex = newIndex;
        loadTimestep(newIndex);
    }
}

function loadTimestep(index) {
    if (index < 0 || index >= NUM_TIMESTEPS) return;

    if (ANIM_DEBUG) {
        debugMetrics.inFlightCount++;
        if (debugMetrics.inFlightCount > debugMetrics.maxInFlight) {
            debugMetrics.maxInFlight = debugMetrics.inFlightCount;
        }
        // Track redundant fetches (no cache exists)
        if (!debugMetrics.fetchedIndices[index]) {
            debugMetrics.fetchedIndices[index] = 0;
        }
        debugMetrics.fetchedIndices[index]++;
        if (debugMetrics.fetchedIndices[index] > 1) {
            debugMetrics.redundantFetches++;
            debugLog('CACHE', `Redundant fetch for index ${index} (fetch #${debugMetrics.fetchedIndices[index]})`);
        }
    }

    const runId = new URLSearchParams(window.location.search).get('run_id');
    const qs = new URLSearchParams();
    if (ANIM_DEBUG) qs.set('timing', '1');
    if (runId) qs.set('run_id', runId);
    const query = qs.toString();
    const fetchUrl = `/footprint_timestep/${index}${query ? '?' + query : ''}`;
    const t0 = ANIM_DEBUG ? performance.now() : 0;

    fetch(fetchUrl)
        .then(r => r.json())
        .then(data => {
            if (ANIM_DEBUG) {
                debugMetrics.inFlightCount--;
                const fetchMs = performance.now() - t0;
                debugMetrics.fetchCount++;
                debugMetrics.fetchTotalMs += fetchMs;
                debugMetrics.lastFetchMs = fetchMs;
                if (fetchMs < debugMetrics.fetchMinMs) debugMetrics.fetchMinMs = fetchMs;
                if (fetchMs > debugMetrics.fetchMaxMs) debugMetrics.fetchMaxMs = fetchMs;
                debugMetrics.lastServerMs = data._server_time_ms || 0;
                debugMetrics.lastPayloadBytes = JSON.stringify(data).length;
                debugMetrics.lastNumFootprints = data._num_footprints || (data.footprints ? data.footprints.length : 0);

                // Detect out-of-order responses
                if (debugMetrics.lastCompletedIndex > index) {
                    debugMetrics.outOfOrder++;
                    debugLog('ORDER', `Out-of-order: response for ${index} arrived after ${debugMetrics.lastCompletedIndex}`);
                }
                debugMetrics.lastCompletedIndex = index;

                pushRingBuffer(debugMetrics.fetchHistory, {
                    idx: index, fetchMs, serverMs: data._server_time_ms || 0, ts: Date.now(),
                });
                debugLog('FETCH', `idx=${index} fetch=${fetchMs.toFixed(1)}ms server=${(data._server_time_ms || 0).toFixed(1)}ms footprints=${debugMetrics.lastNumFootprints}`);
            }

            if (data.error) {
                console.error('[Footprint] Error loading timestep:', data.error);
                return;
            }

            updateClutterNotices(data.clutter);
            updateFootprintWarning(data.footprint_warning);

            const renderT0 = ANIM_DEBUG ? performance.now() : 0;
            renderFootprints(data.footprints || [], data.satellites || []);
            if (ANIM_DEBUG) {
                debugMetrics.lastRenderMs = performance.now() - renderT0;
                debugMetrics.displayedCount++;
            }
        })
        .catch(err => {
            if (ANIM_DEBUG) debugMetrics.inFlightCount--;
            console.error('[Footprint] Failed to load timestep:', err);
        });
}

// ============================================================================
// Live Polling Mode
// ============================================================================

function startLivePolling() {
    if (CONST_MODE !== 'live') return;

    // Initial poll
    pollFootprints();

    // Set up polling interval
    playbackInterval = setInterval(pollFootprints, REFRESH_SEC * 1000);

    // Capture session TLEs for project reproducibility
    captureSessionTles();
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
            console.log(`[FootprintViewer] Sent ${data.satellites.length} TLEs to form page`);
        }
    } catch (e) {
        console.log('[FootprintViewer] Could not capture session TLEs:', e.message);
    }
}

function pollFootprints() {
    if (!sessionActive) return;

    if (ANIM_DEBUG) {
        if (debugMetrics.pollPending) {
            debugMetrics.pollOverlaps++;
            debugLog('POLL', `Overlap detected! Previous poll still pending (overlap #${debugMetrics.pollOverlaps})`);
        }
        debugMetrics.pollPending = true;
    }

    const pollT0 = ANIM_DEBUG ? performance.now() : 0;

    const runId = new URLSearchParams(window.location.search).get('run_id');
    fetch('/footprint_poll' + (runId ? '?run_id=' + encodeURIComponent(runId) : ''))
        .then(r => r.json())
        .then(data => {
            if (ANIM_DEBUG) {
                const pollMs = performance.now() - pollT0;
                debugMetrics.pollPending = false;
                debugMetrics.pollCount++;
                debugMetrics.pollTotalMs += pollMs;
                debugMetrics.pollLastMs = pollMs;
                debugLog('POLL', `poll=${pollMs.toFixed(1)}ms`);
            }

            if (!data.session_active) {
                sessionActive = false;
                showStoppedPanel(data.elapsed_seconds || 0);
                if (playbackInterval) {
                    clearInterval(playbackInterval);
                    playbackInterval = null;
                }
                return;
            }

            // Update recording timer
            updateRecordingTimer(data.elapsed_seconds || 0);
            updateClutterNotices(data.clutter);
            updateFootprintWarning(data.footprint_warning);

            // Render footprints
            const renderT0 = ANIM_DEBUG ? performance.now() : 0;
            renderFootprints(data.footprints || [], data.satellites || []);
            if (ANIM_DEBUG) {
                debugMetrics.pollLastRenderMs = performance.now() - renderT0;
            }
        })
        .catch(err => {
            if (ANIM_DEBUG) debugMetrics.pollPending = false;
            console.error('[Footprint] Poll error:', err);
        });
}

function updateRecordingTimer(elapsedSec) {
    const elapsedEl = document.getElementById('elapsed-time');
    const totalEl = document.getElementById('total-duration');

    if (elapsedEl) {
        elapsedEl.textContent = formatTime(elapsedSec);
    }
    if (totalEl) {
        totalEl.textContent = formatTime(DURATION_H * 3600);
    }
}

function formatTime(seconds) {
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    const s = Math.floor(seconds % 60);
    return `${h.toString().padStart(2, '0')}:${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`;
}

function showStoppedPanel(elapsedSec) {
    const recordingPanel = document.getElementById('recording-panel');
    const stoppedPanel = document.getElementById('stopped-panel');
    const finalTime = document.getElementById('final-time');

    if (recordingPanel) recordingPanel.style.display = 'none';
    if (stoppedPanel) stoppedPanel.style.display = 'flex';
    if (finalTime) finalTime.textContent = formatTime(elapsedSec);
}

// ============================================================================
// User Actions
// ============================================================================

function stopRecording() {
    const runId = new URLSearchParams(window.location.search).get('run_id');
    fetch('/stop_footprint_recording' + (runId ? '?run_id=' + encodeURIComponent(runId) : ''), { method: 'POST' })
        .then(r => r.json())
        .then(() => {
            sessionActive = false;
            const elapsedEl = document.getElementById('elapsed-time');
            const elapsed = elapsedEl ? parseTimeString(elapsedEl.textContent) : 0;
            showStoppedPanel(elapsed);
            if (playbackInterval) {
                clearInterval(playbackInterval);
                playbackInterval = null;
            }
        })
        .catch(err => {
            console.error('[Footprint] Stop error:', err);
        });
}

function parseTimeString(timeStr) {
    const parts = timeStr.split(':').map(Number);
    return (parts[0] || 0) * 3600 + (parts[1] || 0) * 60 + (parts[2] || 0);
}

function openFootprintLog() {
    const runId = new URLSearchParams(window.location.search).get('run_id');
    window.location.href = '/footprint_log' + (runId ? '?run_id=' + encodeURIComponent(runId) : '');
}

function openMultibeamLog(manifest) {
    const runId = new URLSearchParams(window.location.search).get('run_id');
    const params = new URLSearchParams();
    if (manifest) params.set('download', 'manifest');
    if (runId) params.set('run_id', runId);
    const query = params.toString();
    window.location.href = '/multibeam_log' + (query ? '?' + query : '');
}

// Expose to global scope for HTML onclick
window.stopRecording = stopRecording;
window.openFootprintLog = openFootprintLog;

// ============================================================================
// Startup
// ============================================================================

if (IS_MULTIBEAM) {
    // ==================== MULTIBEAM FOOTPRINT MODE (STATIC GEO) ====================
    // Hide animation/timeline (single GEO timestep)
    viewer.animation.container.style.display = 'none';
    viewer.timeline.container.style.display = 'none';
    // Stop the clock to prevent onClockTick from firing
    viewer.clock.shouldAnimate = false;

    // Extract CINR floor from config (default -5 dB for backward compatibility)
    const cinrFloorDb = (multibeamConfig && multibeamConfig.cinr_floor_db !== undefined)
        ? multibeamConfig.cinr_floor_db : -5;

    // Create beam tessellation CINR overlay (always visible)
    if (cinrGrid && cinrBounds && multibeamConfig && multibeamConfig.beams) {
        tessellationLayer = createTessellationOverlay(cinrGrid, cinrBounds, multibeamConfig.beams, cinrFloorDb);
    }

    // Add beam target markers and legend
    if (multibeamConfig && multibeamConfig.beams) {
        addBeamTargetMarkers(multibeamConfig.beams);
        showMultibeamLegend(multibeamConfig.beams, cinrFloorDb);
        positionFootprintPanels();
    }

    // Draw per-beam footprint polygons. Multibeam footprints are keyed by
    // beam_label rather than sat_id, so updateFootprints handles both shapes.
    updateFootprints(beamFootprints || []);

    // CINR / Rx Power toggle (styled via footprint.css #cinr-toggle)
    if (multibeamConfig && multibeamConfig.beams) {
        const toggleDiv = document.createElement('div');
        toggleDiv.id = 'cinr-toggle';
        toggleDiv.innerHTML = `
            <label><input type="radio" name="display_mode" value="cinr" checked> <span>CINR (dB)</span></label>
            <label><input type="radio" name="display_mode" value="rx"> <span>Rx Power (dBm)</span></label>
        `;
        document.body.appendChild(toggleDiv);
        positionFootprintPanels(); 

        toggleDiv.querySelectorAll('input[name="display_mode"]').forEach(radio => {
            radio.addEventListener('change', function() {
                switchDisplayMode(this.value, multibeamConfig.beams, cinrFloorDb);

                positionFootprintPanels();
            });
        });
    }

    // Update satellite marker from embedded config (avoids /footprint_timestep/0 fetch)
    updateSatellites(config.satellites || []);

    // Fly camera to beam target area
    if (multibeamConfig && multibeamConfig.beams && multibeamConfig.beams.length > 0) {
        const beams = multibeamConfig.beams;
        const avgLat = beams.reduce((s, b) => s + b.target_lat, 0) / beams.length;
        const avgLon = beams.reduce((s, b) => s + b.target_lon, 0) / beams.length;
        // Compute span of beam targets to determine altitude
        const latSpan = Math.max(...beams.map(b => b.target_lat)) - Math.min(...beams.map(b => b.target_lat));
        const lonSpan = Math.max(...beams.map(b => b.target_lon)) - Math.min(...beams.map(b => b.target_lon));
        const maxSpan = Math.max(latSpan, lonSpan, 5);  // At least 5° span
        const flyAlt = maxSpan * 111000 * 3;  // ~3x the span in meters
        viewer.camera.flyTo({
            destination: Cesium.Cartesian3.fromDegrees(avgLon, avgLat, flyAlt),
            duration: 1.5,
        });
    }

    console.log(`[Footprint Viewer] Multibeam tessellation mode: ${cinrGrid ? cinrGrid.length : 0} grid points`);

} else if (CONST_MODE === 'live') {
    startLivePolling();
} else if (CONST_MODE !== 'live' && NUM_TIMESTEPS > 0) {
    loadTimestep(0);
}

console.log(`[Footprint Viewer] Initialized: mode=${CONST_MODE}, timesteps=${NUM_TIMESTEPS}, threshold=${RX_THRESHOLD} dBm, multibeam=${IS_MULTIBEAM}`);

positionFootprintPanels();
// Initialize debug overlay (only when ?debug=animation is set)
if (ANIM_DEBUG) {
    const debugOverlay = createDebugOverlay();
    setInterval(() => updateDebugOverlay(debugOverlay), 500);
    debugLog('INIT', `Animation debug active. Mode=${CONST_MODE}, timesteps=${NUM_TIMESTEPS}, refreshSec=${REFRESH_SEC}`);
}
