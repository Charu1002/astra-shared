/**
 * Cesium Helpers - Shared utilities for Cesium visualization
 * Extracted from satellite_planner.py view() and globe()
 */

const CesiumHelpers = {
    /**
     * Safely parse ISO date string to JulianDate
     * @param {string} iso - ISO 8601 date string
     * @returns {Cesium.JulianDate}
     */
    safeFromIso(iso) {
        try {
            return Cesium.JulianDate.fromIso8601(iso);
        } catch (e) {
            return Cesium.JulianDate.now();
        }
    },

    /**
     * Calculate elevation angle from ground point to satellite
     * @param {Cesium.Cartesian3} satPos - Satellite position in ECEF
     * @param {Cesium.Cartesian3} groundCart - Ground station position in ECEF
     * @param {Cesium.Cartesian3} upVec - Up vector at ground station
     * @returns {number|null} Elevation angle in degrees, or null if invalid
     */
    calcElevDeg(satPos, groundCart, upVec) {
        if (!satPos) return null;
        const diff = Cesium.Cartesian3.subtract(satPos, groundCart, new Cesium.Cartesian3());
        const len = Cesium.Cartesian3.magnitude(diff);
        if (!len) return null;
        const unit = Cesium.Cartesian3.normalize(diff, new Cesium.Cartesian3());
        return Cesium.Math.toDegrees(Math.asin(Cesium.Math.clamp(Cesium.Cartesian3.dot(unit, upVec), -1, 1)));
    },

    /**
     * Calculate received power from satellite position
     * @param {Cesium.Cartesian3} satPos - Satellite position in ECEF
     * @param {Cesium.Cartesian3} groundCart - Ground station position in ECEF
     * @param {Object} rfParams - RF parameters; aimGeocentricNadir aims the
     *     boresight at the Earth's centre instead of the geodetic sub-point
     * @returns {number|null} Received power in dBW, or null if invalid
     */
    calcReceivedPower(satPos, groundCart, rfParams) {
        const dist = Cesium.Cartesian3.distance(groundCart, satPos);
        if (!dist) return null;
        const fspl = 20 * Math.log10(dist) + 20 * Math.log10(rfParams.freqHz) - 147.55;

        // Off-axis calculation
        let gainDb = rfParams.txGainDbi;
        try {
            let boreVec;
            if (rfParams.aimGeocentricNadir) {
                boreVec = Cesium.Cartesian3.negate(satPos, new Cesium.Cartesian3());
            } else {
                const carto = Cesium.Cartographic.fromCartesian(satPos);
                const satLat = Cesium.Math.toDegrees(carto.latitude);
                const satLon = Cesium.Math.toDegrees(carto.longitude);
                const subPt = Cesium.Cartesian3.fromDegrees(satLon, satLat, 0);
                boreVec = Cesium.Cartesian3.subtract(subPt, satPos, new Cesium.Cartesian3());
            }
            const tgtVec = Cesium.Cartesian3.subtract(groundCart, satPos, new Cesium.Cartesian3());
            const offAxis = Cesium.Math.toDegrees(Cesium.Cartesian3.angleBetween(boreVec, tgtVec) || 0);
            gainDb = Math.max(rfParams.txGainDbi - 30, rfParams.txGainDbi - 12 * Math.pow(offAxis / rfParams.txBwDeg, 2));
        } catch (e) {}

        const rxGainDbi = rfParams.rxGainDbi != null ? Number(rfParams.rxGainDbi) : 0;
        const additionalLossesDb = rfParams.additionalLossesDb != null ? Number(rfParams.additionalLossesDb) : 0;
        const polarizationLossDb = rfParams.polarizationLossDb != null ? Number(rfParams.polarizationLossDb) : 0;
        return rfParams.txDbw + gainDb + rxGainDbi - fspl - additionalLossesDb - polarizationLossDb;
    },

    /**
     * Format seconds as mm:ss
     * @param {number} seconds - Time in seconds
     * @returns {string} Formatted time string
     */
    formatTime(seconds) {
        const mins = Math.floor(seconds / 60);
        const secs = Math.floor(seconds % 60);
        return `${mins}:${secs.toString().padStart(2, '0')}`;
    },

    /**
     * Create ground station entity
     * @param {Cesium.Viewer} viewer - Cesium viewer
     * @param {number} lat - Latitude in degrees
     * @param {number} lon - Longitude in degrees
     * @returns {Cesium.Entity}
     */
    createGroundStation(viewer, lat, lon) {
        const groundCart = Cesium.Cartesian3.fromDegrees(lon, lat, 0.0);
        return viewer.entities.add({
            position: groundCart,
            // Same depth-test distance as the Earth-Fixed target pins so the red
            // marker draws over a target placed at the receiver (added last).
            point: { pixelSize: 12, color: Cesium.Color.RED, disableDepthTestDistance: 100000 },
            label: {
                text: 'Ground Station',
                font: '14px sans-serif',
                fillColor: Cesium.Color.WHITE,
                pixelOffset: new Cesium.Cartesian2(0, -20),
            }
        });
    },

    /**
     * Add green Earth-Fixed target pins (shared by Coverage and Point Analysis).
     * Ids are earth_fixed_target_<n>, counting only renderable targets. Targets
     * come from parse_rf_params or a saved replay; this only skips non-numeric
     * coordinates.
     * Call before createGroundStation so the red marker stays on top.
     * A target at the ground station gets its label below the pin so it does
     * not overlap the "Ground Station" label above.
     * @param {Cesium.Viewer} viewer - Cesium viewer
     * @param {Array} targets - [{target_id, label, target_lat, target_lon, target_alt_km}]
     * @param {number} [groundLat] - Ground station latitude (optional)
     * @param {number} [groundLon] - Ground station longitude (optional)
     * @returns {Cesium.Entity[]}
     */
    createEarthFixedTargetMarkers(viewer, targets, groundLat, groundLon) {
        const entities = [];
        let markerIndex = 0;
        (Array.isArray(targets) ? targets : []).forEach(target => {
            const lat = Number(target?.target_lat);
            const lon = Number(target?.target_lon);
            if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;

            const id = `earth_fixed_target_${markerIndex++}`;
            const altitudeKm = Number(target?.target_alt_km);
            const heightM = Number.isFinite(altitudeKm) ? altitudeKm * 1000 : 0;
            // ~110 m tolerance (0.001 deg), so typed-in coordinates next to the
            // receiver also move the label clear of "Ground Station".
            const atGround = Math.abs(lat - Number(groundLat)) <= 1e-3
                && Math.abs(lon - Number(groundLon)) <= 1e-3;
            entities.push(viewer.entities.add({
                id,
                position: Cesium.Cartesian3.fromDegrees(lon, lat, heightM),
                point: {
                    pixelSize: 12,
                    color: Cesium.Color.LIME,
                    disableDepthTestDistance: 100000,
                },
                label: {
                    text: String(target?.label || target?.target_id || `Target ${markerIndex}`),
                    font: '12px sans-serif',
                    fillColor: Cesium.Color.LIME,
                    outlineColor: Cesium.Color.BLACK,
                    outlineWidth: 2,
                    style: Cesium.LabelStyle.FILL_AND_OUTLINE,
                    verticalOrigin: atGround ? Cesium.VerticalOrigin.TOP : Cesium.VerticalOrigin.BOTTOM,
                    pixelOffset: new Cesium.Cartesian2(0, atGround ? 12 : -12),
                    disableDepthTestDistance: 100000,
                    ...CesiumHelpers.getLabelStyleOverrides(),
                },
            }));
        });
        viewer.scene.requestRender();
        return entities;
    },

    /**
     * Get satellite color based on index
     * @param {number} index - Satellite index
     * @param {number} total - Total number of satellites
     * @returns {Cesium.Color}
     */
    getSatelliteColor(index, total) {
        return Cesium.Color.fromHsl(index / total, 0.8, 0.65);
    },

    // ========================================================================
    // Label Style (localStorage-persisted)
    // ========================================================================

    /**
     * Return label style override properties based on the persisted setting.
     * Spread into any label config that normally uses FILL_AND_OUTLINE.
     *   "outline" → {} (no overrides, keep FILL_AND_OUTLINE)
     *   "fill"    → FILL only (no outline, avoids SDF outline artifacts)
     * @returns {Object} Cesium label property overrides
     */
    getLabelStyleOverrides() {
        const mode = localStorage.getItem('cesium_labelRenderMode') || 'outline';
        if (mode === 'fill') {
            return {
                style: Cesium.LabelStyle.FILL,
                outlineWidth: 0,
            };
        }
        return {};
    },

    /**
     * Fix garbled label rendering on displays with fractional devicePixelRatio.
     *
     * CesiumJS renders labels via SDF (Signed Distance Field) with 5-point
     * supersampling using dFdx/dFdy derivatives. On Intel ANGLE/D3D11 at fractional
     * DPR (e.g. 1.25, 1.35 from Windows display scaling), these derivatives return
     * incorrect magnitudes, causing sample offsets to land in wrong glyph regions
     * of the texture atlas — producing characteristic "dots" in fill color.
     *
     * The actual fix is a shader patch in Cesium.js that clamps derivative magnitudes
     * (see Phase 2 in the SDF shader). This function remains as a hook for any
     * additional runtime mitigations and for diagnostic logging.
     *
     * @param {Cesium.Viewer} viewer - Cesium viewer instance
     */
    fixLabelRendering(viewer) {
        const dpr = window.devicePixelRatio;
        if (dpr !== 1.0) {
            console.log(`[CesiumHelpers] Fractional DPR detected: ${dpr} — SDF shader patch active in Cesium.js`);
        }
    },

    // ========================================================================
    // Diagnostics Panel (Ctrl+Shift+D)
    // ========================================================================

    /**
     * Initialize the diagnostics panel (Ctrl+Shift+D to toggle).
     * Provides system info, label style toggle, inspection tools,
     * and label style test buttons. Logs diagnostics to console on init.
     * @param {Cesium.Viewer} viewer - Cesium viewer instance
     */
    initLabelDiagnostics(viewer) {
        if (!viewer) return;

        // ---- Collect system info (comprehensive, from both branches) ----
        function getSystemInfo() {
            const canvas = viewer.scene.canvas;
            const gl = viewer.scene.context._gl || canvas.getContext('webgl2') || canvas.getContext('webgl');
            const debugExt = gl && gl.getExtension('WEBGL_debug_renderer_info');
            const info = {};
            // Display
            info['Device Pixel Ratio'] = window.devicePixelRatio;
            info['Screen'] = `${screen.width} x ${screen.height}`;
            info['Screen Available'] = `${screen.availWidth} x ${screen.availHeight}`;
            info['Color Depth'] = screen.colorDepth;
            // Canvas
            info['Canvas size'] = `${canvas.width} x ${canvas.height}`;
            info['CSS size'] = `${canvas.clientWidth} x ${canvas.clientHeight}`;
            info['Effective Ratio'] = (canvas.width / canvas.clientWidth).toFixed(3);
            // WebGL
            if (debugExt) {
                info['GPU Vendor'] = gl.getParameter(debugExt.UNMASKED_VENDOR_WEBGL);
                info['GPU Renderer'] = gl.getParameter(debugExt.UNMASKED_RENDERER_WEBGL);
            }
            info['GL Version'] = gl ? gl.getParameter(gl.VERSION) : '(no context)';
            info['Max Texture Size'] = gl ? gl.getParameter(gl.MAX_TEXTURE_SIZE) : '(no context)';
            // Cesium scene
            info['Cesium Version'] = Cesium.VERSION || 'unknown';
            info['Resolution Scale'] = viewer.resolutionScale;
            info['useBrowserRecommendedResolution'] = viewer.useBrowserRecommendedResolution;
            info['Scene pixelRatio'] = viewer.scene.pixelRatio;
            info['FXAA enabled'] = viewer.scene.postProcessStages.fxaa.enabled;
            info['High Dynamic Range'] = viewer.scene.highDynamicRange;
            info['MSAA Samples'] = viewer.scene.msaaSamples;
            info['Request Render Mode'] = viewer.scene.requestRenderMode;
            info['Logarithmic Depth Buffer'] = viewer.scene.logarithmicDepthBuffer;
            // CSS on canvas
            info['Canvas imageRendering'] = getComputedStyle(canvas).imageRendering;
            info['Canvas transform'] = getComputedStyle(canvas).transform;
            // User agent
            info['User Agent'] = navigator.userAgent;
            return info;
        }

        // ---- Console log diagnostics (from master) ----
        const sysInfo = getSystemInfo();
        console.log('%c[LabelDiag] Display & GPU Info', 'color: #26c6da; font-weight: bold');
        console.table(sysInfo);

        // Collect label entities info (from master)
        const labelEntities = [];
        viewer.entities.values.forEach(e => {
            if (e.label && e.label.text) {
                const text = e.label.text.getValue ? e.label.text.getValue(Cesium.JulianDate.now()) : e.label.text;
                labelEntities.push({
                    id: e.id,
                    text: text,
                    font: e.label.font && (e.label.font.getValue ? e.label.font.getValue(Cesium.JulianDate.now()) : e.label.font),
                    style: e.label.style && (e.label.style.getValue ? e.label.style.getValue(Cesium.JulianDate.now()) : e.label.style),
                    outlineWidth: e.label.outlineWidth && (e.label.outlineWidth.getValue ? e.label.outlineWidth.getValue(Cesium.JulianDate.now()) : e.label.outlineWidth),
                    scale: e.label.scale && (e.label.scale.getValue ? e.label.scale.getValue(Cesium.JulianDate.now()) : e.label.scale),
                    showBackground: e.label.showBackground && (e.label.showBackground.getValue ? e.label.showBackground.getValue(Cesium.JulianDate.now()) : e.label.showBackground),
                });
            }
        });
        if (labelEntities.length > 0) {
            console.log('%c[LabelDiag] Label entities:', 'color: #26c6da; font-weight: bold');
            console.table(labelEntities);
        }

        // ---- Apply label style to all existing entities (from pranav) ----
        function applyLabelStyle(mode) {
            viewer.entities.values.forEach(e => {
                if (!e.label) return;
                if (mode === 'fill') {
                    e.label.style = Cesium.LabelStyle.FILL;
                    e.label.outlineWidth = 0;
                } else {
                    e.label.style = Cesium.LabelStyle.FILL_AND_OUTLINE;
                    e.label.outlineColor = Cesium.Color.BLACK;
                    e.label.outlineWidth = 2;
                }
            });
        }

        // ---- Set all label properties (from master, for advanced test buttons) ----
        const setAllLabelStyle = (props) => {
            viewer.entities.values.forEach(e => {
                if (e.label && e.label.text) {
                    for (const [k, v] of Object.entries(props)) {
                        e.label[k] = v;
                    }
                }
            });
            viewer.scene.requestRender();
        };

        // ---- Read glyph atlas texture via WebGL (from pranav) ----
        function readAtlasTexture() {
            try {
                const labelCollections = [];

                // Path 1: Default data source
                try {
                    const ds = viewer.dataSourceDisplay.defaultDataSource;
                    if (ds && ds.clustering && ds.clustering._labelCollection) {
                        labelCollections.push({
                            source: 'defaultDataSource.clustering',
                            lc: ds.clustering._labelCollection
                        });
                    }
                } catch (e) { /* ignore */ }

                // Path 2: Scene primitives
                try {
                    const prims = viewer.scene.primitives;
                    for (let i = 0; i < prims.length; i++) {
                        const p = prims.get(i);
                        if (p instanceof Cesium.LabelCollection) {
                            labelCollections.push({ source: `scene.primitives[${i}]`, lc: p });
                        }
                        if (p._primitives) {
                            for (let j = 0; j < p._primitives.length; j++) {
                                if (p._primitives[j] instanceof Cesium.LabelCollection) {
                                    labelCollections.push({ source: `primitives[${i}][${j}]`, lc: p._primitives[j] });
                                }
                            }
                        }
                    }
                } catch (e) { /* ignore */ }

                // Path 3: DataSourceDisplay data sources
                try {
                    const dsd = viewer.dataSourceDisplay;
                    for (let i = 0; i < dsd.dataSources.length; i++) {
                        const ds = dsd.dataSources.get(i);
                        if (ds._entityCluster && ds._entityCluster._labelCollection) {
                            labelCollections.push({
                                source: `dataSources[${i}]._entityCluster`,
                                lc: ds._entityCluster._labelCollection
                            });
                        }
                    }
                } catch (e) { /* ignore */ }

                if (labelCollections.length === 0) {
                    return { error: 'No LabelCollection found. Labels may not be initialized yet.' };
                }

                const results = [];
                for (const { source, lc } of labelCollections) {
                    try {
                        const billboardCol = lc._billboardCollection || lc._glyphBillboardCollection;
                        if (!billboardCol) continue;
                        const atlas = billboardCol._textureAtlas;
                        if (!atlas || !atlas.texture) continue;

                        const tex = atlas.texture;
                        const gl = viewer.scene.context._gl;
                        const rawTex = tex._texture;
                        if (!rawTex) continue;

                        const w = tex.width;
                        const h = tex.height;

                        const fb = gl.createFramebuffer();
                        gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
                        gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, rawTex, 0);

                        const status = gl.checkFramebufferStatus(gl.FRAMEBUFFER);
                        if (status !== gl.FRAMEBUFFER_COMPLETE) {
                            gl.bindFramebuffer(gl.FRAMEBUFFER, null);
                            gl.deleteFramebuffer(fb);
                            results.push({ source, error: `Framebuffer incomplete (status=${status})` });
                            continue;
                        }

                        const pixels = new Uint8Array(w * h * 4);
                        gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
                        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
                        gl.deleteFramebuffer(fb);

                        results.push({ source, pixels, width: w, height: h, labelCount: lc.length });
                    } catch (e) {
                        results.push({ source, error: e.message });
                    }
                }
                return results.length > 0 ? results : { error: 'Could not read any atlas textures.' };
            } catch (e) {
                return { error: e.message };
            }
        }

        // ---- Render atlas pixels onto a canvas (from pranav) ----
        function renderAtlas(atlasData, container) {
            container.innerHTML = '';
            if (atlasData.error) {
                container.textContent = 'Atlas error: ' + atlasData.error;
                return;
            }
            const entries = Array.isArray(atlasData) ? atlasData : [atlasData];
            for (const entry of entries) {
                const header = document.createElement('div');
                header.style.cssText = 'color:#0f0;margin:4px 0;font-weight:bold;';
                header.textContent = 'Source: ' + entry.source;
                container.appendChild(header);

                if (entry.error) {
                    const errDiv = document.createElement('div');
                    errDiv.style.color = '#f66';
                    errDiv.textContent = 'Error: ' + entry.error;
                    container.appendChild(errDiv);
                    continue;
                }

                const info = document.createElement('div');
                info.style.color = '#ccc';
                info.textContent = `Atlas: ${entry.width}x${entry.height}, Labels: ${entry.labelCount}`;
                container.appendChild(info);

                const cvs = document.createElement('canvas');
                cvs.width = entry.width;
                cvs.height = entry.height;
                cvs.style.cssText = 'max-width:100%;border:1px solid #555;margin:4px 0;image-rendering:pixelated;background:#000;';
                const ctx = cvs.getContext('2d');
                const imgData = ctx.createImageData(entry.width, entry.height);

                // WebGL readPixels gives bottom-up; flip vertically
                for (let y = 0; y < entry.height; y++) {
                    const srcRow = (entry.height - 1 - y) * entry.width * 4;
                    const dstRow = y * entry.width * 4;
                    for (let x = 0; x < entry.width * 4; x++) {
                        imgData.data[dstRow + x] = entry.pixels[srcRow + x];
                    }
                }
                ctx.putImageData(imgData, 0, 0);
                container.appendChild(cvs);
            }
        }

        // ---- Pixel Inspector overlay (from pranav) ----
        function openPixelInspector() {
            const sceneCvs = viewer.scene.canvas;
            const dataUrl = sceneCvs.toDataURL('image/png');

            const overlay = document.createElement('div');
            overlay.id = 'diag-pixel-overlay';
            overlay.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;' +
                'background:rgba(0,0,0,0.85);z-index:100001;' +
                'display:flex;flex-direction:column;align-items:center;padding:10px;';

            // Header
            const bar = document.createElement('div');
            bar.style.cssText = 'color:#fff;margin-bottom:8px;font:14px monospace;display:flex;gap:16px;align-items:center;';
            const lbl = document.createElement('span');
            lbl.textContent = 'Pixel Inspector \u2014 hover/click to zoom 8x. ESC to close.';
            const coordSpan = document.createElement('span');
            coordSpan.style.color = '#0f0';
            const closeBtn = document.createElement('button');
            closeBtn.textContent = 'Close';
            closeBtn.style.cssText = 'padding:4px 12px;cursor:pointer;';
            closeBtn.onclick = () => overlay.remove();
            bar.appendChild(lbl);
            bar.appendChild(coordSpan);
            bar.appendChild(closeBtn);
            overlay.appendChild(bar);

            // Main image
            const img = new Image();
            img.src = dataUrl;
            img.style.cssText = 'max-width:90%;max-height:45%;border:1px solid #666;cursor:crosshair;';
            overlay.appendChild(img);

            // Zoomed canvas
            const zoomSize = 256;
            const zoomCvs = document.createElement('canvas');
            zoomCvs.width = zoomSize;
            zoomCvs.height = zoomSize;
            zoomCvs.style.cssText = 'border:1px solid #0f0;margin-top:8px;image-rendering:pixelated;background:#000;';
            overlay.appendChild(zoomCvs);

            // Color readout
            const readout = document.createElement('div');
            readout.style.cssText = 'color:#fff;font:13px monospace;margin-top:4px;';
            readout.textContent = 'Hover over the image to inspect pixels';
            overlay.appendChild(readout);

            img.onload = () => {
                const srcCvs = document.createElement('canvas');
                srcCvs.width = img.naturalWidth;
                srcCvs.height = img.naturalHeight;
                const srcCtx = srcCvs.getContext('2d');
                srcCtx.drawImage(img, 0, 0);

                function doZoom(e) {
                    const rect = img.getBoundingClientRect();
                    const scaleX = img.naturalWidth / rect.width;
                    const scaleY = img.naturalHeight / rect.height;
                    const px = Math.floor((e.clientX - rect.left) * scaleX);
                    const py = Math.floor((e.clientY - rect.top) * scaleY);
                    coordSpan.textContent = '(' + px + ', ' + py + ')';

                    const zCtx = zoomCvs.getContext('2d');
                    zCtx.imageSmoothingEnabled = false;
                    zCtx.clearRect(0, 0, zoomSize, zoomSize);
                    const half = Math.floor(zoomSize / 8 / 2);
                    zCtx.drawImage(srcCvs, px - half, py - half, half * 2, half * 2, 0, 0, zoomSize, zoomSize);

                    const pxData = srcCtx.getImageData(px, py, 1, 1).data;
                    readout.textContent = 'Pixel (' + px + ',' + py + '): R=' + pxData[0] +
                        ' G=' + pxData[1] + ' B=' + pxData[2] + ' A=' + pxData[3] +
                        '  hex=#' + pxData[0].toString(16).padStart(2, '0') +
                        pxData[1].toString(16).padStart(2, '0') +
                        pxData[2].toString(16).padStart(2, '0');
                }
                img.addEventListener('click', doZoom);
                img.addEventListener('mousemove', doZoom);
            };

            function onKey(e) {
                if (e.key === 'Escape') {
                    overlay.remove();
                    document.removeEventListener('keydown', onKey);
                }
            }
            document.addEventListener('keydown', onKey);
            document.body.appendChild(overlay);
        }

        // ---- Build the panel (pranav's advanced panel + master's test buttons) ----
        function buildPanel() {
            const p = document.createElement('div');
            p.id = 'diag-panel';
            p.style.cssText = 'position:fixed;top:10px;right:10px;width:400px;max-height:90vh;' +
                'overflow-y:auto;background:rgba(0,0,0,0.92);color:#e0e0e0;' +
                'border:1px solid #555;border-radius:6px;z-index:100000;' +
                'font:12px monospace;padding:10px;display:none;';

            // Title bar
            const title = document.createElement('div');
            title.style.cssText = 'font-size:14px;font-weight:bold;color:#0f0;margin-bottom:8px;display:flex;justify-content:space-between;';
            title.innerHTML = '<span>Display Diagnostics (Ctrl+Shift+D)</span>';
            const closeX = document.createElement('span');
            closeX.textContent = '\u2715';
            closeX.style.cssText = 'cursor:pointer;color:#f66;font-size:16px;';
            closeX.onclick = () => { p.style.display = 'none'; };
            title.appendChild(closeX);
            p.appendChild(title);

            // ---- System Info ----
            const infoSection = document.createElement('div');
            infoSection.style.cssText = 'margin-bottom:10px;';
            const infoTitle = document.createElement('div');
            infoTitle.style.cssText = 'color:#0af;font-weight:bold;margin-bottom:4px;';
            infoTitle.textContent = 'System Info';
            infoSection.appendChild(infoTitle);

            const infoTable = document.createElement('table');
            infoTable.style.cssText = 'width:100%;border-collapse:collapse;font-size:11px;';
            for (const [key, val] of Object.entries(sysInfo)) {
                const highlight = (key === 'Device Pixel Ratio' && val !== 1) ||
                                  (key === 'Effective Ratio' && parseFloat(val) !== 1) ||
                                  (key === 'FXAA enabled' && val) ||
                                  (key === 'useBrowserRecommendedResolution' && !val);
                const valColor = highlight ? '#ffab40' : '#fff';
                const tr = document.createElement('tr');
                const td1 = document.createElement('td');
                td1.style.cssText = 'color:#aaa;padding:1px 6px 1px 0;white-space:nowrap;';
                td1.textContent = key;
                const td2 = document.createElement('td');
                td2.style.cssText = `color:${valColor};padding:1px 0;word-break:break-all;`;
                td2.textContent = String(val);
                tr.appendChild(td1);
                tr.appendChild(td2);
                infoTable.appendChild(tr);
            }
            infoSection.appendChild(infoTable);
            p.appendChild(infoSection);

            // ---- Display Settings (pranav's localStorage-persisted toggle) ----
            const settingsSection = document.createElement('div');
            settingsSection.style.cssText = 'margin-bottom:10px;';
            const settingsTitle = document.createElement('div');
            settingsTitle.style.cssText = 'color:#0af;font-weight:bold;margin-bottom:4px;';
            settingsTitle.textContent = 'Display Settings';
            settingsSection.appendChild(settingsTitle);

            // Label Style toggle (persisted)
            const labelRow = document.createElement('div');
            labelRow.style.cssText = 'display:flex;align-items:center;gap:8px;margin-bottom:4px;';
            const labelLbl = document.createElement('span');
            labelLbl.style.color = '#ccc';
            labelLbl.textContent = 'Label Style:';
            labelRow.appendChild(labelLbl);

            const currentMode = localStorage.getItem('cesium_labelRenderMode') || 'outline';

            function makeToggleBtn(text, value) {
                const btn = document.createElement('button');
                btn.textContent = text;
                btn.dataset.value = value;
                btn.style.cssText = 'padding:3px 10px;font:11px monospace;cursor:pointer;border-radius:3px;border:1px solid #555;';
                if (currentMode === value) {
                    btn.style.background = '#0a5';
                    btn.style.color = '#fff';
                } else {
                    btn.style.background = '#222';
                    btn.style.color = '#aaa';
                }
                return btn;
            }

            const btnOutline = makeToggleBtn('Outline', 'outline');
            const btnFill = makeToggleBtn('Fill', 'fill');

            function setActive(activeValue) {
                localStorage.setItem('cesium_labelRenderMode', activeValue);
                [btnOutline, btnFill].forEach(b => {
                    if (b.dataset.value === activeValue) {
                        b.style.background = '#0a5';
                        b.style.color = '#fff';
                    } else {
                        b.style.background = '#222';
                        b.style.color = '#aaa';
                    }
                });
                applyLabelStyle(activeValue);
            }

            btnOutline.onclick = () => setActive('outline');
            btnFill.onclick = () => setActive('fill');
            labelRow.appendChild(btnOutline);
            labelRow.appendChild(btnFill);
            settingsSection.appendChild(labelRow);

            const hint = document.createElement('div');
            hint.style.cssText = 'color:#666;font-size:10px;margin-top:2px;';
            hint.textContent = 'Persisted in localStorage. Use "Fill" if labels show black dot artifacts.';
            settingsSection.appendChild(hint);

            p.appendChild(settingsSection);

            // ---- Label Style Tests (from master's advanced test buttons) ----
            const testSection = document.createElement('div');
            testSection.style.cssText = 'margin-bottom:10px;';
            const testTitle = document.createElement('div');
            testTitle.style.cssText = 'color:#0af;font-weight:bold;margin-bottom:4px;';
            testTitle.textContent = 'Label Style Tests';
            testSection.appendChild(testTitle);

            const testBtnRow = document.createElement('div');
            testBtnRow.style.cssText = 'display:flex;flex-wrap:wrap;gap:4px;';

            function makeTestBtn(text, id) {
                const btn = document.createElement('button');
                btn.id = id;
                btn.textContent = text;
                btn.style.cssText = 'font:11px monospace;padding:4px 8px;cursor:pointer;';
                return btn;
            }

            testBtnRow.appendChild(makeTestBtn('FILL only', 'diag-fill-only'));
            testBtnRow.appendChild(makeTestBtn('FILL+OUTLINE', 'diag-fill-outline'));
            testBtnRow.appendChild(makeTestBtn('OUTLINE only', 'diag-outline-only'));
            testBtnRow.appendChild(makeTestBtn('With Background', 'diag-with-bg'));
            testBtnRow.appendChild(makeTestBtn('16px Font', 'diag-larger-font'));
            testBtnRow.appendChild(makeTestBtn('scale=1.0', 'diag-no-scale'));
            testBtnRow.appendChild(makeTestBtn('Toggle FXAA', 'diag-toggle-fxaa'));
            testBtnRow.appendChild(makeTestBtn('Toggle pixelRatio', 'diag-toggle-res'));
            testSection.appendChild(testBtnRow);

            const statusDiv = document.createElement('div');
            statusDiv.id = 'diag-status';
            statusDiv.style.cssText = 'margin-top:6px;color:#aaa;font-size:11px;';
            testSection.appendChild(statusDiv);

            p.appendChild(testSection);

            // ---- Inspection Tools (from pranav) ----
            const toolSection = document.createElement('div');
            toolSection.style.cssText = 'margin-bottom:6px;';
            const toolTitle = document.createElement('div');
            toolTitle.style.cssText = 'color:#0af;font-weight:bold;margin-bottom:4px;';
            toolTitle.textContent = 'Inspection Tools';
            toolSection.appendChild(toolTitle);

            const toolRow = document.createElement('div');
            toolRow.style.cssText = 'display:flex;gap:4px;';

            const atlasBtn = document.createElement('button');
            atlasBtn.style.cssText = 'flex:1;padding:4px 8px;font:11px monospace;cursor:pointer;background:#033;color:#0f0;border:1px solid #066;border-radius:3px;';
            atlasBtn.textContent = 'Show Atlas';
            const atlasContainer = document.createElement('div');
            atlasContainer.style.cssText = 'display:none;margin-top:6px;';
            atlasBtn.onclick = () => {
                viewer.scene.render();
                const data = readAtlasTexture();
                atlasContainer.style.display = 'block';
                renderAtlas(data, atlasContainer);
            };

            const pixelBtn = document.createElement('button');
            pixelBtn.style.cssText = 'flex:1;padding:4px 8px;font:11px monospace;cursor:pointer;background:#330;color:#ff0;border:1px solid #660;border-radius:3px;';
            pixelBtn.textContent = 'Capture & Zoom';
            pixelBtn.onclick = openPixelInspector;

            toolRow.appendChild(atlasBtn);
            toolRow.appendChild(pixelBtn);
            toolSection.appendChild(toolRow);
            toolSection.appendChild(atlasContainer);
            p.appendChild(toolSection);

            document.body.appendChild(p);
            return p;
        }

        const panel = buildPanel();

        // ---- Wire up label style test buttons (from master) ----
        const statusEl = () => document.getElementById('diag-status');

        document.getElementById('diag-fill-only').addEventListener('click', () => {
            setAllLabelStyle({
                style: Cesium.LabelStyle.FILL,
                outlineWidth: 0,
                showBackground: false,
            });
            statusEl().textContent = 'Applied: FILL only (no outline)';
        });

        document.getElementById('diag-fill-outline').addEventListener('click', () => {
            setAllLabelStyle({
                style: Cesium.LabelStyle.FILL_AND_OUTLINE,
                outlineWidth: 2,
                outlineColor: Cesium.Color.BLACK,
                showBackground: false,
            });
            statusEl().textContent = 'Applied: FILL_AND_OUTLINE, outlineWidth=2';
        });

        document.getElementById('diag-outline-only').addEventListener('click', () => {
            setAllLabelStyle({
                style: Cesium.LabelStyle.OUTLINE,
                outlineWidth: 2,
                outlineColor: Cesium.Color.BLACK,
                showBackground: false,
            });
            statusEl().textContent = 'Applied: OUTLINE only';
        });

        document.getElementById('diag-with-bg').addEventListener('click', () => {
            setAllLabelStyle({
                style: Cesium.LabelStyle.FILL,
                outlineWidth: 0,
                showBackground: true,
                backgroundColor: Cesium.Color.BLACK.withAlpha(0.7),
                backgroundPadding: new Cesium.Cartesian2(6, 4),
            });
            statusEl().textContent = 'Applied: FILL + showBackground';
        });

        document.getElementById('diag-larger-font').addEventListener('click', () => {
            setAllLabelStyle({ font: '16px sans-serif' });
            statusEl().textContent = 'Applied: font=16px sans-serif';
        });

        document.getElementById('diag-no-scale').addEventListener('click', () => {
            setAllLabelStyle({ scale: 1.0 });
            statusEl().textContent = 'Applied: scale=1.0';
        });

        document.getElementById('diag-toggle-fxaa').addEventListener('click', () => {
            const fxaa = viewer.scene.postProcessStages.fxaa;
            fxaa.enabled = !fxaa.enabled;
            statusEl().textContent = 'FXAA: ' + (fxaa.enabled ? 'ON' : 'OFF');
        });

        document.getElementById('diag-toggle-res').addEventListener('click', () => {
            const current = viewer.scene.pixelRatio;
            if (current === 1.0) {
                viewer.scene.pixelRatio = window.devicePixelRatio;
                viewer.useBrowserRecommendedResolution = false;
                statusEl().textContent = `pixelRatio set to ${window.devicePixelRatio} (native DPR)`;
            } else {
                viewer.scene.pixelRatio = 1.0;
                viewer.useBrowserRecommendedResolution = true;
                statusEl().textContent = 'pixelRatio set to 1.0 (browser recommended)';
            }
        });

        // Ctrl+Shift+D to toggle
        document.addEventListener('keydown', (e) => {
            if (e.ctrlKey && e.shiftKey && e.key === 'D') {
                e.preventDefault();
                panel.style.display = panel.style.display === 'none' ? 'block' : 'none';
            }
        });

        console.log('%c[LabelDiag] Press Ctrl+Shift+D to toggle diagnostic panel', 'color: #26c6da; font-weight: bold');
        return sysInfo;
    }
};
