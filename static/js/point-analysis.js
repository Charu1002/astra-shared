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
    liveCnTotals: null,
    cnMetricKeys: ['cn0_db_hz', 'cn_db', 'g_over_t_db_per_k'],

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
        this.upVec = Cesium.Cartesian3.normalize(this.groundCart, new Cesium.Cartesian3());

        // Configure clock based on mode
        if (isSyntheticMode) {
            this.configureClockSynthetic();
        } else {
            this.configureClockLive();
        }

        // Create ground station marker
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
        if (this.config.constMode === 'live') {
            this.liveCnTotals = this.createCnTotals();
            this.addCnMetricsToLiveMean(this.config.cnMetrics);
            this.renderCnMetrics(this.getLiveMeanCnMetrics());
        } else {
            this.renderCnMetrics(this.config.cnMetrics);
        }
    },

    formatCnMetric(metric, unit) {
        if (!metric || !metric.count || metric.mean === null || metric.mean === undefined || isNaN(metric.mean)) {
            return 'N/A';
        }
        return `${metric.mean.toFixed(2)} ${unit}`;
    },

    renderCnMetrics(metrics) {
        const el = document.getElementById('point-cn-metrics');
        if (!el || !metrics) return;
        const hasAnyMetric = this.cnMetricKeys.some(key => metrics[key]);
        if (!hasAnyMetric) {
            el.style.display = 'none';
            return;
        }
        el.innerHTML = `
            <div class="cn-metric" title="Mean C/N0 across visible rows">
                <div class="cn-label">C/N0</div>
                <div class="cn-value">${this.formatCnMetric(metrics.cn0_db_hz, 'dB-Hz')}</div>
            </div>
            <div class="cn-metric" title="Mean C/N across visible rows">
                <div class="cn-label">C/N</div>
                <div class="cn-value">${this.formatCnMetric(metrics.cn_db, 'dB')}</div>
            </div>
            <div class="cn-metric" title="Mean G/T across visible rows">
                <div class="cn-label">G/T</div>
                <div class="cn-value">${this.formatCnMetric(metrics.g_over_t_db_per_k, 'dB/K')}</div>
            </div>
        `;
        el.style.display = '';
    },

    createCnTotals() {
        const totals = {};
        this.cnMetricKeys.forEach(key => {
            totals[key] = { sum: 0, count: 0, min: null, max: null };
        });
        return totals;
    },

    addCnMetricsToLiveMean(metrics) {
        if (!metrics || !this.liveCnTotals) return false;
        let changed = false;
        this.cnMetricKeys.forEach(key => {
            const metric = metrics[key];
            if (!metric || !metric.count || metric.mean === null || metric.mean === undefined || isNaN(metric.mean)) {
                return;
            }
            const count = Number(metric.count);
            const mean = Number(metric.mean);
            if (!isFinite(count) || count <= 0 || !isFinite(mean)) return;

            const total = this.liveCnTotals[key];
            total.sum += mean * count;
            total.count += count;
            const minValue = Number.isFinite(Number(metric.min)) ? Number(metric.min) : mean;
            const maxValue = Number.isFinite(Number(metric.max)) ? Number(metric.max) : mean;
            total.min = total.min === null ? minValue : Math.min(total.min, minValue);
            total.max = total.max === null ? maxValue : Math.max(total.max, maxValue);
            changed = true;
        });
        return changed;
    },

    getLiveMeanCnMetrics() {
        if (!this.liveCnTotals) return {};
        const metrics = {};
        this.cnMetricKeys.forEach(key => {
            const total = this.liveCnTotals[key];
            metrics[key] = total.count
                ? {
                    min: total.min,
                    mean: total.sum / total.count,
                    max: total.max,
                    count: total.count,
                }
                : null;
        });
        return metrics;
    },

    updateCnMetrics(metrics) {
        if (this.config.constMode === 'live') {
            if (this.addCnMetricsToLiveMean(metrics)) {
                this.renderCnMetrics(this.getLiveMeanCnMetrics());
            }
            return;
        }
        this.renderCnMetrics(metrics);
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
        if (Cesium.JulianDate.equalsEpsilon(start, stop, 1)) {
            const extendedStop = Cesium.JulianDate.addHours(start, 1, new Cesium.JulianDate());
            this.viewer.clock.stopTime = extendedStop;
            this.viewer.clock.shouldAnimate = false;
        } else {
            this.viewer.clock.stopTime = stop.clone();
            this.viewer.clock.shouldAnimate = true;
        }
        this.viewer.clock.clockRange = Cesium.ClockRange.LOOP_STOP;
        this.viewer.clock.multiplier = 30;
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
     * Calculate received power from satellite position
     * @param {Cesium.Cartesian3} satPos
     * @returns {number|null}
     */
    calcReceivedPower(satPos) {
        return CesiumHelpers.calcReceivedPower(satPos, this.groundCart, {
            freqHz: this.config.freqHz,
            txGainDbi: this.config.txGainDbi,
            txDbw: this.config.txDbw,
            txBwDeg: this.config.txBwDeg,
            rxGainDbi: this.config.rxGainDbi,
            additionalLossesDb: this.config.additionalLossesDb,
            polarizationLossDb: this.config.polarizationLossDb,
        });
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

            satProps.push({id: sat.id, prop: prop});
            if (this.DEBUG_SATELLITES && idx < 3) {
                console.log(`${sat.id}: ${sampleCount} samples added`);
            }

            const color = CesiumHelpers.getSatelliteColor(idx, satellites.length);
            const satName = sat.id || sat.name || `SAT-${idx+1}`;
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

            // Link line with RSSI label (using CallbackProperty for animation)
            this.addAnimatedLinkLine(prop, idx);
        });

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
     * Add animated link line for synthetic mode
     * @param {Cesium.SampledPositionProperty} prop
     * @param {number} idx
     */
    addAnimatedLinkLine(prop, idx) {
        const self = this;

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
            return Cesium.Cartesian3.midpoint(self.groundCart, satPos, new Cesium.Cartesian3());
        }, false);

        const linkText = new Cesium.CallbackProperty(() => {
            const satPos = prop.getValue(self.viewer.clock.currentTime);
            const elev = self.calcElevDeg(satPos);
            if (elev === null || elev < self.config.minElDeg || !satPos) return "";
            const receivedPower = self.calcReceivedPower(satPos);
            return receivedPower !== null ? `Rx Power: ${(receivedPower + 30).toFixed(1)} dBm` : "";
        }, false);

        this.viewer.entities.add({
            position: linkMid,
            polyline: { positions: linkPos, width: 2, material: Cesium.Color.LIME.withAlpha(0.7) },
            label: {
                text: linkText,
                font: '11px sans-serif',
                fillColor: Cesium.Color.LIME,
                showBackground: true,
                backgroundColor: Cesium.Color.BLACK.withAlpha(0.6),
                pixelOffset: new Cesium.Cartesian2(0, -10),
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
            const resp = await fetch('/get_session_tles');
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
        let bestReceivedPower = -Infinity;
        let bestSatEntry = null;
        let bestSatPos = null;

        this.satEntities.forEach(entry => {
            const sat = entry.sat;
            const satCart = Cesium.Cartesian3.fromDegrees(sat.lon, sat.lat, sat.alt_km * 1000);
            const elev = this.calcElevDeg(satCart);
            if (elev !== null && elev >= this.config.minElDeg) {
                const receivedPower = this.calcReceivedPower(satCart);
                if (receivedPower !== null && receivedPower > bestReceivedPower) {
                    bestReceivedPower = receivedPower;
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
            this.receivedPowerLabelEntity.label.text = `Rx Power: ${(bestReceivedPower + 30).toFixed(1)} dBm`;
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
        fetch('/stop_point_analysis', { method: 'POST' })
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

        fetch('/view_poll?_=' + Date.now())
            .then(r => r.json())
            .then(data => {
                if (this.DEBUG_SATELLITES) {
                    console.log('[Poll] Received', data.satellites ? data.satellites.length : 0, 'satellites at', data.time_iso);
                }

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
                    const entry = this.satEntities.find(e => e.sat.name === newSat.name);
                    if (entry) {
                        const newPos = Cesium.Cartesian3.fromDegrees(newSat.lon, newSat.lat, newSat.alt_km * 1000);
                        entry.entity.position = newPos;
                        entry.sat = newSat;
                    }
                });

                // Update link to best satellite
                this.updateLiveDisplay();

                // Update recording status
                this.updateRecordingUI('Recording', data.elapsed_seconds, data.duration_seconds);
                this.updateCnMetrics(data.cn_metrics || data.cnMetrics);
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
