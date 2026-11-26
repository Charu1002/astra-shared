/**
 * Point Analysis Viewer - Cesium visualization for satellite link analysis
 * Extracted from satellite_planner.py view()
 */

const PointAnalysis = {
    viewer: null,
    config: null,
    groundCart: null,
    upVec: null,
    satEntities: [],
    linkEntity: null,
    receivedPowerLabelEntity: null,
    sessionActive: true,
    DEBUG_SATELLITES: false,
    satelliteRx: null,
    pointAssignmentTimeline: {},
    rxPowerTimeline: {},

    updateClutterNotices(envelope) {
        const container = document.getElementById('clutter-notices');
        window.ClutterNotices?.updateContainer(container, envelope, 'info');
    },

    /**
     * Initialize the point analysis viewer
     */
    init() {
        // Read configuration from data attribute
        const configEl = document.getElementById('point-config');
        if (!configEl || !configEl.dataset.config) {
            console.error('Point analysis config not found');
            return;
        }

        try {
            this.config = JSON.parse(configEl.dataset.config);
        } catch (e) {
            console.error('Failed to parse point analysis config:', e);
            return;
        }
        this.pointAssignmentTimeline = this.parsePointAssignmentSeries(this.config.pointAssignmentSeries);
        this.rxPowerTimeline = this.parseRxPowerSeries(this.config.rxPowerSeries);
        this.updateClutterNotices(this.config.clutter);
        this.updateRunScopedLinks();
        const openedParams = new URLSearchParams(window.location.search);
        const runId = openedParams.get('run_id');
        if (runId && window.opener?.storeCurrentRunId) window.opener.storeCurrentRunId(runId, openedParams.get('run_token'));

        // Set Cesium token
        if (this.config.cesiumToken) {
            Cesium.Ion.defaultAccessToken = this.config.cesiumToken;
        }

        // Initialize viewer
        const isSyntheticMode = this.config.constMode !== 'live';
        this.viewer = new Cesium.Viewer('cesiumContainer', {
            timeline: isSyntheticMode,
            animation: isSyntheticMode,
            baseLayerPicker: true,
            geocoder: false,
            sceneModePicker: true,
            navigationHelpButton: false,
            infoBox: false,
            selectionIndicator: false,
        });
        this.viewer.scene.globe.enableLighting = false;
        CesiumHelpers.fixLabelRendering(this.viewer);
        CesiumHelpers.initLabelDiagnostics(this.viewer);

        // Set up ground station
        this.groundCart = Cesium.Cartesian3.fromDegrees(this.config.groundLon, this.config.groundLat, 0.0);
        // Elevation is measured from the WGS84 ellipsoid normal, as Radio does.
        this.upVec = Cesium.Ellipsoid.WGS84.geodeticSurfaceNormal(this.groundCart, new Cesium.Cartesian3());

        // Configure clock based on mode
        if (isSyntheticMode) {
            this.configureClockSynthetic();
        } else {
            this.configureClockLive();
        }

        if (this.config.pointingMode === 'earth_fixed') {
            CesiumHelpers.createEarthFixedTargetMarkers(
                this.viewer, this.config.targets, this.config.groundLat, this.config.groundLon);
        }
        // Render the ground station after Earth-Fixed targets so its red marker
        // stays on top when a target uses the receiver's coordinates.
        CesiumHelpers.createGroundStation(this.viewer, this.config.groundLat, this.config.groundLon);

        // Initialize satellites based on mode
        if (isSyntheticMode) {
            this.initSyntheticMode();
        } else {
            this.initLiveMode();
        }

        // Add orbital plane rings (for synthetic mode only)
        if (isSyntheticMode && this.config.planeMeta && this.config.ringSeries) {
            this.addOrbitalPlaneRings();
        }

        // Fly to ground station
        this.viewer.camera.flyTo({
            destination: Cesium.Cartesian3.fromDegrees(
                this.config.groundLon,
                this.config.groundLat,
                this.config.altKm * 3000
            ),
            duration: 2,
        });

        // Initialize diagnostics panel (Ctrl+Shift+D)
        CesiumHelpers.initLabelDiagnostics(this.viewer);
        if (this.config.constMode === 'live' && this.config.satelliteRx) {
            this.satelliteRx = { ...this.config.satelliteRx };
        }
    },

    updateRunScopedLinks() {
        const runId = new URLSearchParams(window.location.search).get('run_id');
        if (!runId) return;
        const links = [
            ['pointLogLink', '/rf_log?project=current'],
            ['pointManifestLink', '/rf_log?project=current&download=manifest'],
            ['accessReportHref', '/access_report'],
            ['timeSeriesHref', '/time_series_plot'],
        ];
        links.forEach(([id, href]) => {
            const link = document.getElementById(id);
            if (!link) return;
            const separator = href.includes('?') ? '&' : '?';
            link.href = href + separator + 'run_id=' + encodeURIComponent(runId);
        });
    },

    /**
     * Configure Cesium clock for synthetic mode (pre-computed positions)
     */
    configureClockSynthetic() {
        const start = CesiumHelpers.safeFromIso(this.config.startIso || new Date().toISOString());
        const lastIso = this.findLastIso();
        const stop = CesiumHelpers.safeFromIso(lastIso || new Date(Date.now() + 3600000).toISOString());

        this.viewer.clock.startTime = start.clone();
        this.viewer.clock.currentTime = start.clone();

        // Guard against degenerate clock (start == stop) which causes infinite loop
        let finalStop;
        if (Cesium.JulianDate.equalsEpsilon(start, stop, 1)) {
            finalStop = Cesium.JulianDate.addHours(start, 1, new Cesium.JulianDate());
            this.viewer.clock.stopTime = finalStop;
            this.viewer.clock.shouldAnimate = false;
        } else {
            finalStop = stop.clone();
            this.viewer.clock.stopTime = finalStop;
            this.viewer.clock.shouldAnimate = true;
        }
        this.viewer.clock.clockRange = Cesium.ClockRange.LOOP_STOP;
        this.viewer.clock.multiplier = 30;

        // veeresh (2026-09-22): the clock's currentTime (the Animation
        // widget's digital label) was already correct, but the Timeline
        // widget's own visible calendar range is separate state Cesium never
        // auto-syncs to the clock -- without this, the timeline bar kept
        // showing wherever it defaulted (today), even though the label and
        // the actual propagated satellite positions used the right epoch.
        // coverage-viewer.js and footprint-viewer.js already do this; this
        // was the one viewer missing it.
        if (this.viewer.timeline) {
            this.viewer.timeline.zoomTo(start, finalStop);
        }
    },

    /**
     * Configure Cesium clock for live mode (real-time)
     */
    configureClockLive() {
        this.viewer.clock.currentTime = Cesium.JulianDate.now();
        this.viewer.clock.shouldAnimate = false;
    },

    /**
     * Find the last ISO timestamp in the satellite data
     * @returns {string|null}
     */
    findLastIso() {
        if (!this.config.satellites || !this.config.satellites.length) return null;
        const pos = this.config.satellites[0].positions;
        if (!pos) return null;
        for (let i = pos.length - 7; i >= 0; i -= 7) {
            if (typeof pos[i] === 'string' && pos[i].length) return pos[i];
        }
        return null;
    },

    /**
     * Calculate elevation angle to satellite
     * @param {Cesium.Cartesian3} satPos
     * @returns {number|null}
     */
    calcElevDeg(satPos) {
        return CesiumHelpers.calcElevDeg(satPos, this.groundCart, this.upVec);
    },

    /**
     * Normalize ISO timestamp for lookup against CSV rows.
     * @param {string} iso
     * @returns {string}
     */
    normalizeIso(iso) {
        return String(iso || '').replace('+00:00', 'Z');
    },

    parsePointAssignmentSeries(seriesBySat) {
        const timeline = {};
        Object.entries(seriesBySat || {}).forEach(([satId, series]) => {
            const parsed = (series || [])
                .map(row => {
                    const [iso, targetId, targetName, steeringDeg, beamIdle] = row || [];
                    // Server rows are [iso, targetId, targetName, steeringDeg, beamIdle].
                    // Older [iso, assignmentObject] rows still parse. Idle rows have no
                    // target and must be kept, so this never filters on the target.
                    const assignment = targetId && typeof targetId === 'object'
                        ? targetId
                        : {
                            serving_target_id: targetId,
                            serving_target: targetName,
                            steering_deg: steeringDeg,
                            beam_idle: beamIdle,
                        };
                    return [Date.parse(this.normalizeIso(iso)), assignment];
                })
                .filter(([timestamp, assignment]) => Number.isFinite(timestamp) && assignment)
                .sort((a, b) => a[0] - b[0]);
            if (parsed.length) timeline[String(satId).trim()] = parsed;
        });
        return timeline;
    },

    parseRxPowerSeries(seriesBySat) {
        const timeline = {};
        Object.entries(seriesBySat || {}).forEach(([satId, series]) => {
            const parsed = (series || [])
                .map(([iso, rxDbm]) => [Date.parse(this.normalizeIso(iso)), rxDbm])
                .filter(([timestamp, rxDbm]) => (
                    Number.isFinite(timestamp)
                    && rxDbm !== null
                    && rxDbm !== undefined
                    && rxDbm !== ''
                    && Number.isFinite(Number(rxDbm))
                ))
                .map(([timestamp, rxDbm]) => [timestamp, Number(rxDbm)])
                .sort((a, b) => a[0] - b[0]);
            if (parsed.length) timeline[String(satId).trim()] = parsed;
        });
        return timeline;
    },

    /**
     * Look up received power (dBm) from backend CSV series for a satellite at the current time.
     * @param {string} satId
     * @returns {number|null}
     */
    lookupRxPowerDbm(satId) {
        const timeline = this.rxPowerTimeline?.[satId]
            || this.rxPowerTimeline?.[String(satId).trim()];
        if (!timeline?.length || !this.viewer) return null;

        const currentMs = Cesium.JulianDate.toDate(this.viewer.clock.currentTime).getTime();
        let low = 0;
        let high = timeline.length;
        while (low < high) {
            const mid = (low + high) >> 1;
            if (timeline[mid][0] <= currentMs) low = mid + 1;
            else high = mid;
        }
        // Clamp before the first sample so restored views still show their initial state.
        if (low === 0) return timeline[0][1];
        const held = timeline[low - 1];
        const stepMs = Number(this.config?.stepS) * 1000;
        // More than one step after the held row is a gap between passes: show the
        // next pass's first CSV value, not the previous pass's last one.
        if (low < timeline.length && Number.isFinite(stepMs) && stepMs > 0
            && currentMs - held[0] > stepMs) return timeline[low][1];
        return held[1];
    },

    lookupPointAssignment(satId) {
        const timeline = this.pointAssignmentTimeline?.[satId] || this.pointAssignmentTimeline?.[String(satId).trim()];
        if (!timeline?.length || !this.viewer) return null;
        const currentMs = Cesium.JulianDate.toDate(this.viewer.clock.currentTime).getTime();
        let low = 0;
        let high = timeline.length;
        while (low < high) {
            const mid = (low + high) >> 1;
            if (timeline[mid][0] <= currentMs) low = mid + 1;
            else high = mid;
        }
        if (low === 0) return timeline[0][1];
        if (low === timeline.length) return timeline[timeline.length - 1][1];
        const held = timeline[low - 1];
        const stepMs = Number(this.config?.stepS) * 1000;
        // A gap between passes shows the next pass's first row (see lookupRxPowerDbm).
        if (Number.isFinite(stepMs) && stepMs > 0 && currentMs - held[0] > stepMs) return timeline[low][1];
        return held[1];
    },

    assignmentLabel(satId, compact = false) {
        const normalizedSatId = String(satId).trim();
        const hasTimeline = Boolean(this.pointAssignmentTimeline?.[normalizedSatId]?.length);
        const assignment = (hasTimeline ? this.lookupPointAssignment(normalizedSatId) : null)
            || (!hasTimeline && (this.config.pointAssignments?.[normalizedSatId]
                || this.config.pointAssignments?.[satId]));
        if (!assignment) return '';
        const lines = [];
        const { serving_target_id: targetId, serving_target: targetName } = assignment;
        if (compact) {
            const target = targetName && targetId && targetName !== targetId
                ? `${targetName} (${targetId})`
                : targetName || targetId;
            if (target) lines.push(`Target: ${target}`);
        } else {
            if (targetId) lines.push(`Target ID: ${targetId}`);
            if (targetName) lines.push(`Target: ${targetName}`);
        }
        const hasSteering = assignment.steering_deg !== null
            && assignment.steering_deg !== undefined
            && assignment.steering_deg !== '';
        const steeringDeg = Number(assignment.steering_deg);
        if (hasSteering && Number.isFinite(steeringDeg)) lines.push(`Steering: ${steeringDeg.toFixed(2)} deg`);
        if (compact) {
            if (assignment.beam_idle === true || Number(assignment.beam_idle) === 1 || String(assignment.beam_idle).toLowerCase() === 'true') lines.push('Beam idle');
            return lines.join('\n');
        }
        if (assignment.in_field_of_regard !== null && assignment.in_field_of_regard !== undefined) lines.push(`In Field of Regard: ${assignment.in_field_of_regard}`);
        if (assignment.beam_idle !== null && assignment.beam_idle !== undefined) lines.push(`Beam idle: ${assignment.beam_idle}`);
        if (assignment.assignment_changed !== null && assignment.assignment_changed !== undefined) lines.push(`Assignment changed: ${assignment.assignment_changed}`);
        if (assignment.previous_serving_target) lines.push(`Previous target: ${assignment.previous_serving_target}`);
        if (assignment.assignment_reason) lines.push(`Reason: ${assignment.assignment_reason}`);
        return lines.join('\n');
    },

    /**
     * Resolve satellite id/name for backend Rx lookup.
     * @param {Object} sat
     * @returns {string}
     */
    resolveSatKey(sat) {
        return String(sat?.id || sat?.name || '');
    },

    /**
     * Get received power in dBm using backend CSV values when available.
     * @param {Object} sat
     * @param {Cesium.Cartesian3} satPos
     * @returns {number|null}
     */
    getLiveRxDbm(sat) {
        const keys = [sat?.id, sat?.name].filter(Boolean).map(String);
        for (let i = 0; i < keys.length; i++) {
            const liveRx = this.satelliteRx?.[keys[i]];
            if (liveRx !== undefined && liveRx !== null && !isNaN(liveRx)) {
                return liveRx;
            }
        }
        return null;
    },

    getReceivedPowerDbm(sat, satPos) {
        if (this.config.constMode === 'live') {
            const liveRx = this.getLiveRxDbm(sat);
            if (liveRx !== null) {
                return liveRx;
            }
        } else {
            const keys = [sat?.id, sat?.name].filter(Boolean).map(String);
            for (let i = 0; i < keys.length; i++) {
                const seriesRx = this.lookupRxPowerDbm(keys[i]);
                if (seriesRx !== null && seriesRx !== undefined && !isNaN(seriesRx)) {
                    return seriesRx;
                }
            }
        }

        const rxDbw = CesiumHelpers.calcReceivedPower(satPos, this.groundCart, {
            freqHz: this.config.freqHz,
            txGainDbi: this.config.txGainDbi,
            txDbw: this.config.txDbw,
            txBwDeg: this.config.txBwDeg,
            rxGainDbi: this.config.rxGainDbi,
            additionalLossesDb: this.config.additionalLossesDb,
            polarizationLossDb: this.config.polarizationLossDb,
            // Live Point ranks satellites by this estimate until Radio's power
            // arrives, so it aims at geocentric nadir like Radio. Replay keeps
            // the sub-point aim.
            aimGeocentricNadir: this.config.constMode === 'live',
        });
        return rxDbw !== null ? rxDbw + 30 : null;
    },

    /**
     * Initialize synthetic mode with pre-computed positions
     */
    initSyntheticMode() {
        const satellites = this.config.satellites;
        const satProps = [];

        satellites.forEach((sat, idx) => {
            const prop = new Cesium.SampledPositionProperty();
            let sampleCount = 0;

            // Position data is stored as flat array: [iso, x, y, z, vx, vy, vz, ...]
            for (let i = 0; i < sat.positions.length; i += 7) {
                const iso = sat.positions[i];
                if (typeof iso !== 'string') continue;
                try {
                    const t = CesiumHelpers.safeFromIso(iso);
                    prop.addSample(t, new Cesium.Cartesian3(sat.positions[i+1], sat.positions[i+2], sat.positions[i+3]));
                    sampleCount++;
                } catch (e) {}
            }

            satProps.push({id: sat.id, sat: sat, prop: prop});
            if (this.DEBUG_SATELLITES && idx < 3) {
                console.log(`${sat.id}: ${sampleCount} samples added`);
            }

            const color = CesiumHelpers.getSatelliteColor(idx, satellites.length);
            const satName = sat.name || sat.id || `SAT-${idx+1}`;
            this.viewer.entities.add({
                position: prop,
                point: { pixelSize: 8, color: color.withAlpha(0.9) },
                label: {
                    text: satName,
                    font: '12px sans-serif',
                    fillColor: color,
                    outlineColor: Cesium.Color.BLACK,
                    outlineWidth: 2,
                    style: Cesium.LabelStyle.FILL_AND_OUTLINE,
                    pixelOffset: new Cesium.Cartesian2(0, -12),
                    ...CesiumHelpers.getLabelStyleOverrides(),
                },
            });

            // Replay should match live point analysis: one best satellite link.
            if (this.config.constMode !== 'replay') {
                this.addAnimatedLinkLine(prop, idx, sat);
            }
        });

        if (this.config.constMode === 'replay') {
            this.addReplayBestLinkLine(satProps);
        }

        // Debug: check elevations after 1 second
        if (this.DEBUG_SATELLITES) {
            setTimeout(() => {
                console.log('=== SYNTHETIC MODE DEBUG ===');
                console.log('Satellites:', satellites.length);
                let visibleCount = 0;
                satProps.slice(0, 10).forEach(sp => {
                    const pos = sp.prop.getValue(this.viewer.clock.currentTime);
                    if (pos) {
                        const elev = this.calcElevDeg(pos);
                        console.log(`${sp.id}: elev=${elev !== null ? elev.toFixed(1) : 'null'} deg`);
                        if (elev !== null && elev >= this.config.minElDeg) visibleCount++;
                    }
                });
                console.log(`Visible: ${visibleCount}/${satProps.length}`);
            }, 1000);
        }
    },

    /**
     * Add one animated replay link to the best visible satellite.
     * Live point analysis shows a single green link, so replay follows the same behavior.
     * @param {Array<{sat:Object, prop:Cesium.SampledPositionProperty}>} satProps
     */
    addReplayBestLinkLine(satProps) {
        const self = this;

        function getBestVisibleSatellite() {
            let best = null;
            let bestRx = -Infinity;

            satProps.forEach(entry => {
                const satPos = entry.prop.getValue(self.viewer.clock.currentTime);
                if (!satPos) return;
                const elev = self.calcElevDeg(satPos);
                if (elev === null || elev < self.config.minElDeg) return;

                const rx = self.getReceivedPowerDbm(entry.sat, satPos);
                if (rx !== null && rx !== undefined && !isNaN(rx) && rx > bestRx) {
                    bestRx = rx;
                    best = { sat: entry.sat, satPos, rx };
                }
            });

            return best;
        }

        const linkPos = new Cesium.CallbackProperty(() => {
            const best = getBestVisibleSatellite();
            return best ? [self.groundCart, best.satPos] : [];
        }, false);

        const linkMid = new Cesium.CallbackProperty(() => {
            const best = getBestVisibleSatellite();
            return best ? Cesium.Cartesian3.midpoint(self.groundCart, best.satPos, new Cesium.Cartesian3()) : undefined;
        }, false);

        const linkText = new Cesium.CallbackProperty(() => {
            const best = getBestVisibleSatellite();
            if (!best) return '';
            const satName = best.sat.name || best.sat.id || 'Satellite';
            const assignment = self.assignmentLabel(best.sat.id || best.sat.name);
            return `${satName}: ${best.rx.toFixed(1)} dBm${assignment ? `\n${assignment}` : ''}`;
        }, false);

        this.viewer.entities.add({
            position: linkMid,
            polyline: {
                positions: linkPos,
                width: 2,
                material: Cesium.Color.LIME.withAlpha(0.7),
            },
            label: {
                text: linkText,
                font: '11px sans-serif',
                fillColor: Cesium.Color.LIME,
                showBackground: true,
                backgroundColor: Cesium.Color.BLACK.withAlpha(0.6),
                pixelOffset: new Cesium.Cartesian2(0, -10),
            },
        });
    },

    /**
     * Add animated link line for synthetic mode
     * @param {Cesium.SampledPositionProperty} prop
     * @param {number} idx
     * @param {Object} sat
     */
    addAnimatedLinkLine(prop, idx, sat) {
        const self = this;
        const linkColor = CesiumHelpers.getSatelliteColor(idx, this.config.satellites.length);
        const satName = sat.name || sat.id || `SAT-${idx + 1}`;
        // Leave a row of screen space for each multiline Earth-fixed label.
        const labelSpacing = this.config.pointingMode === 'earth_fixed' ? 54 : 18;

        const linkPos = new Cesium.CallbackProperty(() => {
            const satPos = prop.getValue(self.viewer.clock.currentTime);
            const elev = self.calcElevDeg(satPos);
            if (elev === null || elev < self.config.minElDeg) return [];
            return [self.groundCart, satPos];
        }, false);

        const linkMid = new Cesium.CallbackProperty(() => {
            const satPos = prop.getValue(self.viewer.clock.currentTime);
            const elev = self.calcElevDeg(satPos);
            if (elev === null || elev < self.config.minElDeg || !satPos) return undefined;
            return Cesium.Cartesian3.lerp(self.groundCart, satPos, 0.8, new Cesium.Cartesian3());
        }, false);

        const linkText = new Cesium.CallbackProperty(() => {
            const satPos = prop.getValue(self.viewer.clock.currentTime);
            const elev = self.calcElevDeg(satPos);
            if (elev === null || elev < self.config.minElDeg || !satPos) return "";
            const assignment = self.assignmentLabel(sat.id || sat.name, true);
            if (assignment === 'Beam idle') return `${satName}: Beam idle`;
            const receivedPowerDbm = self.getReceivedPowerDbm(sat, satPos);
            if (receivedPowerDbm === null) return "";
            return `${satName}: ${receivedPowerDbm.toFixed(1)} dBm${assignment ? `\n${assignment}` : ''}`;
        }, false);

        this.viewer.entities.add({
            position: linkMid,
            polyline: { positions: linkPos, width: 2, material: linkColor.withAlpha(0.7) },
            label: {
                text: linkText,
                font: '11px sans-serif',
                fillColor: linkColor,
                showBackground: true,
                backgroundColor: Cesium.Color.BLACK.withAlpha(0.6),
                pixelOffset: new Cesium.Cartesian2(0, -10 - (idx % 5) * labelSpacing),
            }
        });
    },

    /**
     * Initialize live mode with real-time polling
     */
    initLiveMode() {
        const satellites = this.config.satellites;

        // Create satellite entities with initial positions
        satellites.forEach((sat, idx) => {
            const satCart = Cesium.Cartesian3.fromDegrees(sat.lon, sat.lat, sat.alt_km * 1000);
            const color = CesiumHelpers.getSatelliteColor(idx, satellites.length);

            const satName = sat.name || sat.id || `SAT-${idx+1}`;
            const entity = this.viewer.entities.add({
                position: satCart,
                point: { pixelSize: 8, color: color.withAlpha(0.9) },
                label: {
                    text: satName,
                    font: '12px sans-serif',
                    fillColor: color,
                    outlineColor: Cesium.Color.BLACK,
                    outlineWidth: 2,
                    style: Cesium.LabelStyle.FILL_AND_OUTLINE,
                    pixelOffset: new Cesium.Cartesian2(0, -12),
                    ...CesiumHelpers.getLabelStyleOverrides(),
                },
            });
            this.satEntities.push({ entity, sat, color });
        });

        // Create link line entity (will be updated on each poll)
        this.linkEntity = this.viewer.entities.add({
            polyline: {
                positions: [],
                width: 2,
                material: Cesium.Color.LIME.withAlpha(0.7),
            },
        });

        // Create received power label entity
        this.receivedPowerLabelEntity = this.viewer.entities.add({
            position: this.groundCart,
            label: {
                text: '',
                font: '11px sans-serif',
                fillColor: Cesium.Color.LIME,
                showBackground: true,
                backgroundColor: Cesium.Color.BLACK.withAlpha(0.6),
                pixelOffset: new Cesium.Cartesian2(0, -30),
            },
        });

        // Initial display update
        this.updateLiveDisplay();

        // Start polling
        const pollIntervalMs = this.config.stepS * 1000;
        console.log(`[Live Mode] Starting polling (interval: ${this.config.stepS}s, max duration: ${this.config.maxDurationS}s)...`);
        setTimeout(() => this.pollPositions(), pollIntervalMs);

        // Capture session TLEs for project reproducibility
        this.captureSessionTles();
    },

    /**
     * Capture session TLEs and send back to form page for saving with project
     */
    async captureSessionTles() {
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
                console.log(`[PointAnalysis] Sent ${data.satellites.length} TLEs to form page`);
            }
        } catch (e) {
            console.log('[PointAnalysis] Could not capture session TLEs:', e.message);
        }
    },

    /**
     * Update display for live mode (find best satellite and update link)
     */
    updateLiveDisplay() {
        let bestReceivedPowerDbm = -Infinity;
        let bestSatEntry = null;
        let bestSatPos = null;

        this.satEntities.forEach(entry => {
            const sat = entry.sat;
            const satCart = Cesium.Cartesian3.fromDegrees(sat.lon, sat.lat, sat.alt_km * 1000);
            const elev = this.calcElevDeg(satCart);
            if (elev !== null && elev >= this.config.minElDeg) {
                const receivedPowerDbm = this.getReceivedPowerDbm(sat, satCart);
                if (receivedPowerDbm !== null && receivedPowerDbm > bestReceivedPowerDbm) {
                    bestReceivedPowerDbm = receivedPowerDbm;
                    bestSatEntry = entry;
                    bestSatPos = satCart;
                }
            }
        });

        // Update link line and received power label
        if (bestSatEntry && bestSatPos) {
            this.linkEntity.polyline.positions = [this.groundCart, bestSatPos];
            const midPos = Cesium.Cartesian3.midpoint(this.groundCart, bestSatPos, new Cesium.Cartesian3());
            this.receivedPowerLabelEntity.position = midPos;
            const assignment = this.assignmentLabel(bestSatEntry.sat.id || bestSatEntry.sat.name);
            this.receivedPowerLabelEntity.label.text = `Rx Power: ${bestReceivedPowerDbm.toFixed(1)} dBm${assignment ? `\n${assignment}` : ''}`;
        } else {
            this.linkEntity.polyline.positions = [];
            this.receivedPowerLabelEntity.label.text = '';
        }
    },

    /**
     * Update recording status UI
     */
    updateRecordingUI(status, elapsedS, durationS) {
        const panel = document.getElementById('recordingPanel');
        const statusEl = document.getElementById('recordingStatus');
        const elapsedEl = document.getElementById('elapsedTime');
        const stopBtn = document.getElementById('stopBtn');

        if (statusEl) statusEl.textContent = status;
        if (elapsedEl) elapsedEl.textContent = CesiumHelpers.formatTime(elapsedS || 0);

        if (status !== 'Recording') {
            if (panel) panel.classList.add('stopped');
            if (stopBtn) stopBtn.disabled = true;
            // Show Access Report link after recording stops
            var arLink = document.getElementById('accessReportLink');
            if (arLink) arLink.style.display = '';
        }
    },

    /**
     * Show error message
     */
    showError(message) {
        const errorEl = document.getElementById('errorMessage');
        if (errorEl) {
            errorEl.textContent = message;
            errorEl.style.display = 'block';
        }
        alert('Recording stopped: ' + message);
    },

    /**
     * Stop recording (called from UI)
     */
    stopRecording() {
        if (!this.sessionActive) return;
        const runId = new URLSearchParams(window.location.search).get('run_id');
        fetch('/stop_point_analysis' + (runId ? '?run_id=' + encodeURIComponent(runId) : ''), { method: 'POST' })
            .then(r => r.json())
            .then(data => {
                this.sessionActive = false;
                this.updateRecordingUI('Stopped', data.elapsed_seconds, this.config.maxDurationS);
                console.log('[Live Mode] Recording stopped manually');
            })
            .catch(err => console.error('Stop error:', err));
    },

    /**
     * Poll for position updates (live mode)
     */
    pollPositions() {
        if (!this.sessionActive) return;

        const params = new URLSearchParams(window.location.search);
        const runId = params.get('run_id');
        const pollUrl = '/view_poll?_=' + Date.now() + (runId ? '&run_id=' + encodeURIComponent(runId) : '');
        fetch(pollUrl)
            .then(r => r.json())
            .then(data => {
                if (this.DEBUG_SATELLITES) {
                    console.log('[Poll] Received', data.satellites ? data.satellites.length : 0, 'satellites at', data.time_iso);
                }

                this.updateClutterNotices(data.clutter);

                // Check for write error (e.g., file locked by Excel)
                if (data.error) {
                    this.sessionActive = false;
                    this.showError(data.error);
                    this.updateRecordingUI('Error', data.elapsed_seconds, data.duration_seconds);
                    return;
                }

                // Check if session ended (duration limit or manual stop)
                if (!data.session_active) {
                    this.sessionActive = false;
                    console.log('[Live Mode] Session ended');
                    this.updateRecordingUI('Stopped', data.elapsed_seconds, data.duration_seconds);
                    return;
                }

                // Update satellite positions
                data.satellites.forEach(newSat => {
                    const entry = this.satEntities.find(e =>
                        (e.sat.name && newSat.name && e.sat.name === newSat.name) ||
                        (e.sat.id && newSat.id && String(e.sat.id) === String(newSat.id))
                    );
                    if (entry) {
                        const newPos = Cesium.Cartesian3.fromDegrees(newSat.lon, newSat.lat, newSat.alt_km * 1000);
                        entry.entity.position = newPos;
                        entry.sat = newSat;
                    }
                });

                if (data.satellite_rx) {
                    this.satelliteRx = data.satellite_rx;
                }

                // Update link to best satellite
                this.updateLiveDisplay();

                // Update recording status
                this.updateRecordingUI('Recording', data.elapsed_seconds, data.duration_seconds);
            })
            .catch(err => {
                console.error('[Poll] Network error:', err);
            })
            .finally(() => {
                if (this.sessionActive) {
                    setTimeout(() => this.pollPositions(), this.config.stepS * 1000);
                }
            });
    },

    /**
     * Add orbital plane rings (synthetic mode only)
     */
    addOrbitalPlaneRings() {
        const self = this;

        this.config.planeMeta.forEach(p => {
            const series = this.config.ringSeries.find(r => r.base_raan_deg === p.base_raan_deg);
            if (!series || !series.slices.length) return;

            const ringPos = new Cesium.CallbackProperty(() => {
                const now = self.viewer.clock.currentTime;
                let best = series.slices[0];
                let bestDiff = Infinity;
                series.slices.forEach(s => {
                    try {
                        const diff = Math.abs(Cesium.JulianDate.secondsDifference(CesiumHelpers.safeFromIso(s.t), now));
                        if (diff < bestDiff) { bestDiff = diff; best = s; }
                    } catch (e) {}
                });
                return best.positions.map(p => new Cesium.Cartesian3(p[0], p[1], p[2]));
            }, false);

            self.viewer.entities.add({
                polyline: {
                    positions: ringPos,
                    width: 2,
                    material: Cesium.Color.ORANGE.withAlpha(0.8),
                    arcType: Cesium.ArcType.NONE,
                }
            });
        });
    }
};

// Initialize when DOM is ready
document.addEventListener('DOMContentLoaded', () => {
    PointAnalysis.init();
});

// Expose stopRecording globally for onclick handler
window.stopRecording = function() {
    PointAnalysis.stopRecording();
};
