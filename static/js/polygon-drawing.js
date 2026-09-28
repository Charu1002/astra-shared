/**
 * polygon-drawing.js
 *
 * Frontend for Polygon-Based Coverage Prediction: the "Create / Edit on Globe"
 * draw panel, the read-only Import preview, and the Polygon List.
 *
 * Talks to the backend routes added in satellite_planner.py:
 *   POST /polygon/validate   - validate a vertex ring before saving
 *   POST /polygon/save       - persist a newly drawn polygon
 *   PUT  /polygon/<id>       - rename / re-granularize / replace vertex geometry
 *   DELETE /polygon/<id>     - remove a polygon
 *   GET  /polygon/<id>       - fetch a polygon's full GeoJSON (edit / preview)
 *   GET  /polygon/list       - list current session polygons (metadata only)
 *   POST /polygon/import     - upload + parse + validate a GeoJSON file
 *
 * Cesium itself is lazy-loaded on first "Load Globe" click — form.html does not
 * include Cesium.js by default, unlike the dedicated coverage/footprint/point
 * viewer pages which always need it.
 */

(function () {
    'use strict';

    // ---- Module state ----
    let cesiumViewer = null;
    let clickHandler = null;
    let vertexPositions = [];      // Cesium.Cartesian3[] — vertices placed so far
    let vertexEntities = [];       // point entities, one per vertex
    let dynamicPolygonEntity = null;
    let dynamicOutlineEntity = null;
    let isArmed = false;           // true while the draw tool is actively placing vertices
    let editingPolygonId = null;   // null => drawing a fresh polygon; else editing this id in place
    let previewEntities = [];      // read-only entities for the Import preview
    // Import-preview entities, ALSO indexed by polygon id (on top of the flat
    // previewEntities list above) so a single imported polygon's shape can be
    // removed on delete without wiping every other import preview on the
    // globe — see removeImportPreviewEntity()/deletePolygon().
    let importPreviewEntitiesById = {};
    let panelMode = null;          // 'draw' | 'preview'
    // Bumped by every openDrawPanel()/closeDrawPanel() call — lets an in-flight
    // openDrawPanel() (its refreshCfg/ensureCesiumLoaded chain can take several
    // seconds on first load) detect that it's been superseded by a close (e.g.
    // switching the Draw/Import source toggle before Cesium finished loading)
    // and skip creating a viewer nobody asked for anymore, instead of leaving
    // one alive with the panel visually closed.
    let panelGeneration = 0;
    // Static (non-interactive) outlines for already-saved polygons, shown while
    // the draw panel is open so they don't disappear once Finish is clicked —
    // clearDrawingState() only ever removed the in-progress cyan entities, it
    // never added anything persistent in their place. Keyed by polygon id so a
    // single polygon's preview can be swapped out on edit/delete.
    let savedPolygonEntities = {};

    let polygons = [];             // client-side mirror of GET /polygon/list

    // Tracks the currently-active polygon_source radio ('draw' | 'import') so
    // the source-toggle handler can tell an actual switch apart from a no-op
    // click, and revert the radio if the user cancels the clear-on-switch
    // warning below. Matches the template's hardcoded default-checked value.
    let lastPolygonSource = 'draw';

    // Per-polygon request generation counter for updatePolygonGranularity()
    // (see its own comment) — guards against two in-flight PUT requests for
    // the same polygon (e.g. rapid spinner-arrow clicks on the granularity
    // input) resolving out of order.
    const _granularityRequestGen = new Map();

    // Fallback only: the value baked into the page at initial load. Used if
    // /polygon/cesium_config can't be reached (offline/error) — otherwise
    // liveCfg (fetched fresh on every panel open, see refreshCfg()) wins,
    // since this dataset copy goes stale the moment the effective token
    // changes without a full page reload (e.g. a Settings save).
    function cfg() {
        const el = document.getElementById('polygon-draw-config');
        return {
            baseUrl: el?.dataset.cesiumBaseUrl || '/cesium/',
            token: el?.dataset.cesiumToken || '',
        };
    }

    let liveCfg = null;

    // Re-fetches the Cesium base URL/token at request time, same as the
    // post-simulation globe routes do on every navigation. Called each time
    // the draw panel opens so a token saved in Settings takes effect without
    // requiring a full page reload.
    function refreshCfg() {
        return fetch('/polygon/cesium_config')
            .then((r) => (r.ok ? r.json() : Promise.reject(new Error('bad response'))))
            .then((body) => {
                liveCfg = { baseUrl: body.cesiumBaseUrl || '/cesium/', token: body.cesiumToken || '' };
            })
            .catch((err) => {
                console.warn('[polygon-drawing] Failed to refresh Cesium config, using page-load fallback:', err);
                liveCfg = null;
            });
    }

    function currentCfg() {
        return liveCfg || cfg();
    }

    // ---- Cesium lazy loading ----
    function ensureCesiumLoaded() {
        if (window.Cesium) return Promise.resolve();
        if (window.__polygonCesiumLoadPromise) return window.__polygonCesiumLoadPromise;

        const { baseUrl } = currentCfg();
        window.__polygonCesiumLoadPromise = new Promise((resolve, reject) => {
            const cssLink = document.createElement('link');
            cssLink.rel = 'stylesheet';
            cssLink.href = baseUrl + 'Widgets/widgets.css';
            document.head.appendChild(cssLink);

            const script = document.createElement('script');
            script.src = baseUrl + 'Cesium.js';
            script.onload = () => resolve();
            script.onerror = () => reject(new Error('Failed to load Cesium from ' + baseUrl));
            document.head.appendChild(script);
        });
        return window.__polygonCesiumLoadPromise;
    }

    // Zoom palette (cesium-navigation-es6, vendored under static/js/vendor/) --
    // loaded the same lazy way as Cesium itself, right after it, since the
    // plugin's UMD factory reads window.Cesium at script-execution time.
    function ensureCesiumNavigationLoaded() {
        if (window.CesiumNavigation) return Promise.resolve();
        if (window.__polygonCesiumNavLoadPromise) return window.__polygonCesiumNavLoadPromise;

        window.__polygonCesiumNavLoadPromise = new Promise((resolve, reject) => {
            const cssLink = document.createElement('link');
            cssLink.rel = 'stylesheet';
            cssLink.href = '/static/js/vendor/cesium-navigation/cesium-navigation.css';
            document.head.appendChild(cssLink);

            const script = document.createElement('script');
            script.src = '/static/js/vendor/cesium-navigation/CesiumNavigation.umd.js';
            script.onload = () => resolve();
            script.onerror = () => reject(new Error('Failed to load cesium-navigation'));
            document.head.appendChild(script);
        });
        return window.__polygonCesiumNavLoadPromise;
    }

    // ---- Panel open/close ----
    function openDrawPanel(mode) {
        const myGeneration = ++panelGeneration;
        panelMode = mode || 'draw';
        const panel = document.getElementById('polygonDrawPanel');
        const toolbar = document.getElementById('polygonDrawToolbar');
        if (!panel) return Promise.reject(new Error('polygonDrawPanel not found'));
        panel.classList.add('open');
        setStatus(panelMode === 'draw' ? 'Loading globe…' : 'Loading preview…');

        return refreshCfg()
            .then(ensureCesiumLoaded)
            .then(ensureCesiumNavigationLoaded)
            .then(() => {
                // Superseded by a close (e.g. the Draw/Import source toggle) or a
                // newer open while Cesium was still loading — don't resurrect a
                // viewer for a panel that's already been torn down.
                if (myGeneration !== panelGeneration) return;
                initViewer();
                if (panelMode === 'draw') {
                    setStatus('Click "Draw Polygon" to begin.');
                    if (toolbar) toolbar.style.display = '';
                    renderAllSavedPolygonPreviews();
                } else {
                    setStatus('Preview — read only, not editable.');
                    if (toolbar) toolbar.style.display = 'none';
                }
            })
            .catch((err) => {
                console.error('[polygon-drawing] Failed to open globe panel:', err);
                setStatus('Failed to load globe. Check your Cesium token in Settings.');
                throw err;
            });
    }

    // ---- Ring/hole geometry helpers (shared by saved-preview and import-preview) ----
    function ringLonLatToPositionsArray(ring) {
        const positions = [];
        ring.forEach(([lon, lat]) => { positions.push(lon, lat); });
        return positions;
    }

    // One Cesium.PolygonHierarchy per part of a GeoJSON geometry — Polygon has
    // a single part (its own coordinates array), MultiPolygon has one part per
    // member. Within a part, ring index 0 is the outer boundary and any
    // further rings are interior rings (holes), rendered as actual holes via
    // PolygonHierarchy's holes argument rather than being dropped.
    function polygonHierarchiesFromGeometry(geom) {
        if (!geom) return [];
        const parts = geom.type === 'MultiPolygon' ? geom.coordinates : [geom.coordinates];
        const hierarchies = [];
        (parts || []).forEach((part) => {
            if (!part || !part[0] || part[0].length < 3) return;
            const outerPositions = window.Cesium.Cartesian3.fromDegreesArray(ringLonLatToPositionsArray(part[0]));
            const holes = part.slice(1)
                .filter((hole) => hole && hole.length >= 3)
                .map((hole) => new window.Cesium.PolygonHierarchy(
                    window.Cesium.Cartesian3.fromDegreesArray(ringLonLatToPositionsArray(hole))
                ));
            hierarchies.push(new window.Cesium.PolygonHierarchy(outerPositions, holes));
        });
        return hierarchies;
    }

    // ---- Saved-polygon static previews (draw panel only) ----
    // Distinct from the read-only Import preview (orange, see renderImportPreview)
    // and the live in-progress drawing (cyan CallbackProperty entities) — these
    // are already-saved polygons rendered as plain static shapes so they stay
    // visible on the globe while the user draws/edits others in the same panel.
    function renderSavedPolygonPreview(polygon, geojson) {
        if (!cesiumViewer || !geojson || !geojson.geometry) return;
        removeSavedPolygonPreview(polygon.id);
        const entities = polygonHierarchiesFromGeometry(geojson.geometry).map((hierarchy) =>
            cesiumViewer.entities.add({
                polygon: {
                    hierarchy,
                    material: window.Cesium.Color.LIME.withAlpha(0.25),
                    outline: true,
                    outlineColor: window.Cesium.Color.LIME,
                    outlineWidth: 2,
                    height: 0,
                },
            })
        );
        savedPolygonEntities[polygon.id] = entities;
    }

    function removeSavedPolygonPreview(polygonId) {
        const entities = savedPolygonEntities[polygonId];
        if (!entities) return;
        entities.forEach((e) => cesiumViewer && cesiumViewer.entities.remove(e));
        delete savedPolygonEntities[polygonId];
    }

    function clearAllSavedPolygonPreviews() {
        Object.keys(savedPolygonEntities).forEach(removeSavedPolygonPreview);
    }

    // Fetch and render every polygon in the session's list, skipping whichever
    // one is currently being edited (its vertices are shown live instead — see
    // editPolygon()) and any id in excludeIds (used by renderImportPreview()
    // to avoid double-rendering the batch it's about to add its own
    // read-only/orange entities for). Called whenever the draw panel opens.
    // Returns a Promise that resolves once every fetch has settled, so a
    // caller that needs the entities to actually exist first (e.g.
    // renderImportPreview()'s camera flyTo) can wait on it instead of racing
    // these per-polygon fetches.
    function renderAllSavedPolygonPreviews(excludeIds) {
        const exclude = excludeIds || new Set();
        clearAllSavedPolygonPreviews();
        const targets = polygons.filter((p) => p.id !== editingPolygonId && !exclude.has(p.id));
        return Promise.all(
            targets.map((p) =>
                fetch('/polygon/' + encodeURIComponent(p.id))
                    .then((r) => r.json())
                    .then((body) => {
                        if (body.geojson) renderSavedPolygonPreview(p, body.geojson);
                    })
                    .catch((err) => console.error('[polygon-drawing] Failed to load preview for', p.id, err))
            )
        );
    }

    function closeDrawPanel() {
        panelGeneration++; // invalidate any in-flight openDrawPanel() from before this close
        disarmDrawTool();
        clearDrawingState();
        clearPreviewEntities();
        clearAllSavedPolygonPreviews();
        if (cesiumViewer) {
            cesiumViewer.destroy();
            cesiumViewer = null;
        }
        clickHandler = null;
        const panel = document.getElementById('polygonDrawPanel');
        if (panel) panel.classList.remove('open');
        editingPolygonId = null;
        panelMode = null;
    }

    function initViewer() {
        if (cesiumViewer) return;
        const { token } = currentCfg();
        window.Cesium.Ion.defaultAccessToken = token;

        // Lightweight viewer for drawing/preview — no animation/timeline widgets,
        // unlike coverage-viewer.js's results viewer (those are specific to
        // scrubbing through a computed heatmap, not relevant here).
        cesiumViewer = new window.Cesium.Viewer('polygonCesiumContainer', {
            animation: false,
            timeline: false,
            baseLayerPicker: true,
            fullscreenButton: false,
            homeButton: true,
            sceneModePicker: false,
            navigationHelpButton: false,
            geocoder: false,
            infoBox: false,
            selectionIndicator: false,
        });
        cesiumViewer.scene.globe.enableLighting = false;
        if (window.CesiumHelpers && typeof window.CesiumHelpers.fixLabelRendering === 'function') {
            window.CesiumHelpers.fixLabelRendering(cesiumViewer);
        }

        // Zoom palette: +/- controls only (no compass/distance-legend) for
        // this drawing/preview globe, matching the earlier scoped request.
        // cesium-navigation-es6 is a constructor, not a Viewer.extend() mixin
        // -- new CesiumNavigation(viewer, options) is its documented usage.
        if (window.CesiumNavigation) {
            new window.CesiumNavigation(cesiumViewer, {
                enableZoomControls: true,
                enableCompass: false,
                enableDistanceLegend: false,
            });
        }

        clickHandler = new window.Cesium.ScreenSpaceEventHandler(cesiumViewer.scene.canvas);
    }

    // ---- Draw tool (vertex placement + drag-to-move) ----
    let draggedVertexIndex = null; // null when no drag is in progress

    function armDrawTool() {
        if (!cesiumViewer || isArmed) return;
        isArmed = true;
        setStatus('Click on the globe to place vertices, or drag an existing vertex to move it. Click Finish when done.', true);
        toggleToolbarButtons({ arm: false, finish: true, undo: true, cancel: true });
        clickHandler.setInputAction(onGlobeClick, window.Cesium.ScreenSpaceEventType.LEFT_CLICK);
        clickHandler.setInputAction(onVertexDragStart, window.Cesium.ScreenSpaceEventType.LEFT_DOWN);
        clickHandler.setInputAction(onVertexDragMove, window.Cesium.ScreenSpaceEventType.MOUSE_MOVE);
        clickHandler.setInputAction(onVertexDragEnd, window.Cesium.ScreenSpaceEventType.LEFT_UP);
    }

    function disarmDrawTool() {
        isArmed = false;
        if (clickHandler) {
            clickHandler.removeInputAction(window.Cesium.ScreenSpaceEventType.LEFT_CLICK);
            clickHandler.removeInputAction(window.Cesium.ScreenSpaceEventType.LEFT_DOWN);
            clickHandler.removeInputAction(window.Cesium.ScreenSpaceEventType.MOUSE_MOVE);
            clickHandler.removeInputAction(window.Cesium.ScreenSpaceEventType.LEFT_UP);
        }
        endVertexDrag();
        toggleToolbarButtons({ arm: true, finish: false, undo: false, cancel: false });
    }

    // Returns the index into vertexEntities/vertexPositions of the vertex
    // point under `position` (screen coords), or -1 if none is there.
    function pickVertexIndex(position) {
        if (!cesiumViewer) return -1;
        const picked = cesiumViewer.scene.pick(position);
        if (!picked || !picked.id) return -1;
        return vertexEntities.indexOf(picked.id);
    }

    function onVertexDragStart(movement) {
        const index = pickVertexIndex(movement.position);
        if (index === -1) return;
        draggedVertexIndex = index;
        // Suppress camera orbit/pan/zoom while dragging a vertex — otherwise
        // the same left-drag gesture also spins the globe underneath it.
        cesiumViewer.scene.screenSpaceCameraController.enableInputs = false;
        cesiumViewer.scene.canvas.style.cursor = 'grabbing';
    }

    function onVertexDragMove(movement) {
        if (draggedVertexIndex === null) {
            // Not dragging — just hint via cursor that a vertex under the
            // pointer can be picked up, so the affordance is discoverable.
            if (cesiumViewer) {
                const hoverIndex = pickVertexIndex(movement.endPosition);
                cesiumViewer.scene.canvas.style.cursor = hoverIndex === -1 ? '' : 'grab';
            }
            return;
        }
        if (draggedVertexIndex >= vertexPositions.length) { endVertexDrag(); return; }

        const cartesian = cesiumViewer.camera.pickEllipsoid(movement.endPosition, cesiumViewer.scene.globe.ellipsoid);
        if (!cartesian) return;
        // Mutate in place (not reassign) — updateDynamicShape()'s CallbackProperty
        // closures read the live vertexPositions array reference every frame.
        vertexPositions[draggedVertexIndex] = cartesian;
        vertexEntities[draggedVertexIndex].position = cartesian;
    }

    function onVertexDragEnd() {
        endVertexDrag();
    }

    function endVertexDrag() {
        if (draggedVertexIndex === null) return;
        draggedVertexIndex = null;
        if (cesiumViewer) {
            cesiumViewer.scene.screenSpaceCameraController.enableInputs = true;
            cesiumViewer.scene.canvas.style.cursor = '';
        }
    }

    function toggleToolbarButtons({ arm, finish, undo, cancel }) {
        const set = (id, visible) => {
            const el = document.getElementById(id);
            if (el) el.style.display = visible ? '' : 'none';
        };
        set('polygonArmBtn', arm);
        set('polygonFinishBtn', finish);
        set('polygonUndoBtn', undo);
        set('polygonCancelBtn', cancel);
    }

    function onGlobeClick(movement) {
        // A click that lands on an existing vertex is for dragging it, not
        // for placing a new one on top of it.
        if (pickVertexIndex(movement.position) !== -1) return;
        const cartesian = cesiumViewer.camera.pickEllipsoid(movement.position, cesiumViewer.scene.globe.ellipsoid);
        if (!cartesian) return;
        addVertex(cartesian);
    }

    function addVertex(cartesian) {
        vertexPositions.push(cartesian);
        const entity = cesiumViewer.entities.add({
            position: cartesian,
            point: {
                pixelSize: 8,
                color: window.Cesium.Color.CYAN,
                outlineColor: window.Cesium.Color.BLACK,
                outlineWidth: 1,
                disableDepthTestDistance: Number.POSITIVE_INFINITY,
            },
        });
        vertexEntities.push(entity);
        updateDynamicShape();
        const n = vertexPositions.length;
        setStatus(`${n} ${vertexWord(n)} placed. Click Finish when done (minimum 3).`, true);
    }

    function vertexWord(n) {
        return n === 1 ? 'vertex' : 'vertices';
    }

    function undoLastVertex() {
        if (vertexPositions.length === 0) return;
        endVertexDrag();
        vertexPositions.pop();
        const entity = vertexEntities.pop();
        if (entity && cesiumViewer) cesiumViewer.entities.remove(entity);
        rebuildDynamicShape();
        const n = vertexPositions.length;
        setStatus(n > 0 ? `${n} ${vertexWord(n)} placed. Click Finish when done (minimum 3).`
            : 'Click on the globe to place vertices.', true);
    }

    function updateDynamicShape() {
        if (vertexPositions.length >= 2 && !dynamicOutlineEntity) {
            dynamicOutlineEntity = cesiumViewer.entities.add({
                polyline: {
                    positions: new window.Cesium.CallbackProperty(() => vertexPositions, false),
                    width: 2,
                    material: window.Cesium.Color.CYAN,
                    clampToGround: true,
                },
            });
        }
        if (vertexPositions.length >= 3 && !dynamicPolygonEntity) {
            dynamicPolygonEntity = cesiumViewer.entities.add({
                polygon: {
                    hierarchy: new window.Cesium.CallbackProperty(
                        () => new window.Cesium.PolygonHierarchy(vertexPositions), false
                    ),
                    material: window.Cesium.Color.CYAN.withAlpha(0.25),
                },
            });
        }
    }

    // Undo can drop below the 2/3-vertex thresholds that create the dynamic
    // shapes — rebuild from scratch so a removed outline/fill doesn't linger.
    function rebuildDynamicShape() {
        if (dynamicPolygonEntity) { cesiumViewer.entities.remove(dynamicPolygonEntity); dynamicPolygonEntity = null; }
        if (dynamicOutlineEntity) { cesiumViewer.entities.remove(dynamicOutlineEntity); dynamicOutlineEntity = null; }
        updateDynamicShape();
    }

    function clearDrawingState() {
        endVertexDrag();
        vertexPositions = [];
        vertexEntities.forEach((e) => cesiumViewer && cesiumViewer.entities.remove(e));
        vertexEntities = [];
        if (dynamicPolygonEntity) { cesiumViewer && cesiumViewer.entities.remove(dynamicPolygonEntity); dynamicPolygonEntity = null; }
        if (dynamicOutlineEntity) { cesiumViewer && cesiumViewer.entities.remove(dynamicOutlineEntity); dynamicOutlineEntity = null; }
        hideErrors();
        hideWarnings();
        hideNamePrompt();
    }

    function cancelDrawing() {
        disarmDrawTool();
        clearDrawingState();
        // If this was an in-place edit, its static preview was excluded from
        // renderAllSavedPolygonPreviews() (the live vertices stood in for it) —
        // restore it now that editing stopped without a save.
        const cancelledEditId = editingPolygonId;
        editingPolygonId = null;
        if (cancelledEditId) {
            const entry = polygons.find((p) => p.id === cancelledEditId);
            if (entry) {
                fetch('/polygon/' + encodeURIComponent(cancelledEditId))
                    .then((r) => r.json())
                    .then((body) => {
                        if (body.geojson) renderSavedPolygonPreview(entry, body.geojson);
                    })
                    .catch((err) => console.error('[polygon-drawing] Failed to restore preview after cancel:', err));
            }
        }
        setStatus('Click "Draw Polygon" to begin.');
    }

    // ---- Finish / Save ----
    function cartesianToLonLat(cartesian) {
        const carto = window.Cesium.Cartographic.fromCartesian(cartesian);
        return [
            Number(window.Cesium.Math.toDegrees(carto.longitude).toFixed(8)),
            Number(window.Cesium.Math.toDegrees(carto.latitude).toFixed(8)),
        ];
    }

    function finishPolygon() {
        if (vertexPositions.length < 3) {
            showErrors(['A polygon must contain at least three vertices before it can be saved.']);
            return;
        }
        const coords = vertexPositions.map(cartesianToLonLat);

        // Finish implicitly closes the ring (last vertex connects back to the
        // first) — Google-Earth-style, rather than requiring the user to click
        // the starting vertex again. See the developer guide's note on why this
        // replaces the original spec draft's "double-click to close" affordance.
        const first = coords[0];
        const last = coords[coords.length - 1];
        if (first[0] !== last[0] || first[1] !== last[1]) {
            coords.push([first[0], first[1]]);
        }

        validateCoords(coords).then((result) => {
            if (!result.valid) {
                showErrors(result.errors);
                return;
            }
            hideErrors();
            if (editingPolygonId) {
                updatePolygonGeometry(editingPolygonId, coords);
            } else {
                showNamePrompt(`Polygon_${polygons.length + 1}`, (name) => savePolygon(name, coords));
            }
        });
    }

    // ---- Inline polygon-name entry (replaces window.prompt) ----
    let pendingNameCallback = null;

    function showNamePrompt(defaultName, onSave) {
        const row = document.getElementById('polygonNameRow');
        const input = document.getElementById('polygonNameInput');
        if (!row || !input) {
            // Fallback if the markup isn't present for some reason.
            const name = window.prompt('Enter a name for this polygon:', defaultName);
            if (name && name.trim()) onSave(name.trim());
            return;
        }
        pendingNameCallback = onSave;
        input.value = defaultName;
        input.disabled = false;
        setNamePromptError('');
        row.style.display = 'flex';
        input.focus();
        input.select();
    }

    function hideNamePrompt() {
        const row = document.getElementById('polygonNameRow');
        if (row) row.style.display = 'none';
        setNamePromptError('');
        pendingNameCallback = null;
    }

    function setNamePromptError(text) {
        const errEl = document.getElementById('polygonNameError');
        const input = document.getElementById('polygonNameInput');
        if (errEl) errEl.textContent = text || '';
        if (input) input.classList.toggle('has-error', !!text);
    }

    // Called by savePolygon() when the server rejects the name (too long,
    // control characters, etc.) — keeps the prompt open with the offending
    // text still in the box, rather than silently discarding it like the
    // old window.prompt() flow effectively did on any failure.
    function reportNamePromptError(message) {
        const input = document.getElementById('polygonNameInput');
        if (input) { input.disabled = false; input.focus(); }
        setNamePromptError(message);
    }

    function confirmNamePrompt() {
        const input = document.getElementById('polygonNameInput');
        const name = input ? input.value.trim() : '';
        const callback = pendingNameCallback;
        if (!callback) return;
        if (!name) { setNamePromptError('Polygon name is required.'); return; }
        setNamePromptError('');
        input.disabled = true;
        callback(name);
    }

    function validateCoords(coords) {
        return fetch('/polygon/validate', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ coords, is_import: false }),
        }).then((r) => r.json());
    }

    function savePolygon(name, coords) {
        fetch('/polygon/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name, coords }),
        })
            .then((r) => r.json().then((body) => ({ ok: r.ok, body })))
            .then(({ ok, body }) => {
                if (!ok) {
                    const errors = body.errors || [body.error || 'Failed to save polygon.'];
                    reportNamePromptError(errors.join(' '));
                    return;
                }
                polygons.push(body.polygon);
                renderPolygonList();
                updatePolygonsHiddenField();
                disarmDrawTool();
                clearDrawingState();
                renderSavedPolygonPreview(body.polygon, body.geojson);
                let msg = `Saved "${body.polygon.name}". Click "Draw Polygon" to add another.`;
                if (body.warnings && body.warnings.length) msg += ' ' + body.warnings.join(' ');
                setStatus(msg);
            })
            .catch(() => reportNamePromptError('Failed to save polygon — check your connection and try again.'));
    }

    function updatePolygonGeometry(polygonId, coords) {
        fetch('/polygon/' + encodeURIComponent(polygonId), {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ coords }),
        })
            .then((r) => r.json().then((body) => ({ ok: r.ok, body })))
            .then(({ ok, body }) => {
                if (!ok) {
                    showErrors(body.errors || [body.error || 'Failed to update polygon.']);
                    return;
                }
                const idx = polygons.findIndex((p) => p.id === polygonId);
                if (idx !== -1) polygons[idx] = body.polygon;
                renderPolygonList();
                updatePolygonsHiddenField();
                disarmDrawTool();
                clearDrawingState();
                editingPolygonId = null;
                // Prefer the server's echoed geojson: if the edit overlapped
                // another polygon, it was clipped to a non-overlapping
                // remainder (C1/H4) that differs from the coords just sent —
                // only fall back to reconstructing from `coords` if the
                // response has no geometry for some reason.
                renderSavedPolygonPreview(
                    body.polygon,
                    body.geojson || {
                        type: 'Feature',
                        properties: { name: body.polygon.name },
                        geometry: { type: 'Polygon', coordinates: [coords] },
                    }
                );
                let msg = `Updated "${body.polygon.name}".`;
                if (body.warnings && body.warnings.length) msg += ' ' + body.warnings.join(' ');
                setStatus(msg);
            })
            .catch(() => showErrors(['Failed to update polygon — check your connection and try again.']));
    }

    // ---- Load-for-edit ----
    function editPolygon(polygonId) {
        const entry = polygons.find((p) => p.id === polygonId);
        if (entry && entry.source === 'import') {
            console.error('[polygon-drawing] editPolygon called for an imported polygon (not allowed):', polygonId);
            return;
        }
        editingPolygonId = polygonId;
        openDrawPanel('draw')
            .then(() => fetch('/polygon/' + encodeURIComponent(polygonId)).then((r) => r.json()))
            .then((body) => {
                if (!body.geojson) {
                    setStatus('Could not load polygon geometry for editing.');
                    return;
                }
                // CODE-03: the draw tool only ever edits a single simple ring.
                // A saved polygon that was clipped against another overlapping
                // one (C1/H4) can come back as a MultiPolygon, or a Polygon
                // with holes — reading only coordinates[0] silently dropped
                // every other part/hole, and for a MultiPolygon fed ring
                // arrays into Cartesian3.fromDegrees as if they were [lon,lat]
                // pairs (NaN). Refuse rather than corrupt the shape.
                const geometry = body.geojson.geometry;
                const isComplexShape = geometry.type === 'MultiPolygon'
                    || (geometry.type === 'Polygon' && geometry.coordinates.length > 1);
                if (isComplexShape) {
                    editingPolygonId = null;
                    setStatus(
                        `"${body.polygon.name}" was trimmed against another overlapping polygon and now has a `
                        + 'shape (multiple parts and/or a hole) that can\'t be edited directly. Delete and redraw '
                        + 'it instead.'
                    );
                    return;
                }
                clearDrawingState();
                const ring = (geometry.coordinates[0] || []).slice(0, -1); // drop the closing duplicate
                ring.forEach(([lon, lat]) => addVertex(window.Cesium.Cartesian3.fromDegrees(lon, lat)));
                armDrawTool();
                setStatus(`Editing "${body.polygon.name}". Add/remove vertices, then Finish to save changes.`, true);
                if (ring.length) {
                    cesiumViewer.camera.flyTo({
                        destination: window.Cesium.Cartesian3.fromDegrees(ring[0][0], ring[0][1], 500000),
                    });
                }
            })
            .catch((err) => console.error('[polygon-drawing] editPolygon failed:', err));
    }

    // ---- Import preview (read-only) ----
    function clearPreviewEntities() {
        previewEntities.forEach((e) => cesiumViewer && cesiumViewer.entities.remove(e));
        previewEntities = [];
        importPreviewEntitiesById = {};
    }

    // Removes just one imported polygon's preview shape (all its ring/part
    // entities) without touching any other import preview still on the globe.
    // No-op for a drawn polygon's id (those live in savedPolygonEntities
    // instead) — deletePolygon() calls both removal functions unconditionally.
    function removeImportPreviewEntity(polygonId) {
        const entities = importPreviewEntitiesById[polygonId];
        if (!entities) return;
        entities.forEach((e) => cesiumViewer && cesiumViewer.entities.remove(e));
        delete importPreviewEntitiesById[polygonId];
        previewEntities = previewEntities.filter((e) => !entities.includes(e));
    }

    function renderImportPreview(importedPolygons) {
        openDrawPanel('preview').then(() => {
            // openDrawPanel('preview') deliberately skips
            // renderAllSavedPolygonPreviews() itself (that's 'draw' mode's
            // job) — without calling it here too, entering Import (which
            // resets the globe via closeDrawPanel() on the source-toggle
            // switch) never showed anything except whatever THIS import call
            // adds, so every already-saved polygon (drawn, or imported in an
            // earlier panel session) silently vanished from the globe even
            // though it was still saved and still in the list. Excludes this
            // batch's own ids so they aren't rendered twice (once lime here,
            // once orange below).
            const justImportedIds = new Set(
                importedPolygons.map((item) => item.polygon && item.polygon.id).filter(Boolean)
            );
            return renderAllSavedPolygonPreviews(justImportedIds).then(() => {
            // Do NOT clearPreviewEntities() here — this renders read-only
            // previews cumulatively across every import call in the session
            // (each import produces new geometry, never re-imports an
            // existing id), so a 2nd/3rd import must ADD to, not replace,
            // whatever earlier imports already put on the globe. Entities
            // are only cleared on panel close (closeDrawPanel).
            importedPolygons.forEach((item) => {
                // Same styling as renderSavedPolygonPreview()'s drawn-polygon
                // color — imported and drawn polygons now look identical on
                // the globe (previously imported ones were orange), per
                // veeresh's request.
                const entities = polygonHierarchiesFromGeometry(item.geojson.geometry).map((hierarchy) =>
                    cesiumViewer.entities.add({
                        polygon: {
                            hierarchy,
                            material: window.Cesium.Color.LIME.withAlpha(0.25),
                            outline: true,
                            outlineColor: window.Cesium.Color.LIME,
                            outlineWidth: 2,
                            height: 0,
                        },
                    })
                );
                previewEntities.push(...entities);
                if (item.polygon && item.polygon.id) {
                    importPreviewEntitiesById[item.polygon.id] = entities;
                }
            });

            // Frame EVERY polygon-shaped entity currently on the globe, not just
            // this batch's first ring — a 2nd/3rd import used to fly to only the
            // newest shape's location, which could easily push an earlier
            // import (still present, never removed — see the cumulative-preview
            // comment above) outside the visible frame. Looked identical to "the
            // old one got removed from the globe" even though it was still
            // there, just off-camera. viewer.flyTo() on the whole collection
            // computes the right camera position to frame all of them.
            const framedEntities = cesiumViewer.entities.values.filter((e) => !!e.polygon);
            if (framedEntities.length) {
                cesiumViewer.flyTo(framedEntities);
            }
            });
        });
    }

    // ---- Import ----
    // confirmLargeImport: set on the resubmit after the user accepts the
    // CR-11 confirm() prompt below — tells the server to actually commit an
    // import that would push the polygon list past the recommended cap,
    // instead of returning needs_confirmation again.
    function importPolygonFile(file, confirmLargeImport) {
        if (!file) return;
        const formData = new FormData();
        formData.append('file', file);
        if (confirmLargeImport) formData.append('confirm', '1');
        setImportStatus('Importing…');
        fetch('/polygon/import', { method: 'POST', body: formData })
            .then((r) => r.json().then((body) => ({ ok: r.ok, body })))
            .then(({ ok, body }) => {
                if (!ok) {
                    setImportStatus((body.errors || [body.error || 'Import failed.']).join(' '));
                    return;
                }
                if (body.needs_confirmation) {
                    // Validation already ran server-side — import_count/projected_total
                    // are the real, final numbers this import would add, not an estimate.
                    const proceed = window.confirm(
                        `This import adds ${body.import_count} polygon${body.import_count === 1 ? '' : 's'}, `
                        + `bringing the list to ${body.projected_total} `
                        + `(recommended max ${body.max_recommended}). The polygon list and `
                        + 'per-run outputs may become harder to manage. Import anyway?'
                    );
                    if (proceed) {
                        importPolygonFile(file, true);
                    } else {
                        setImportStatus('Import cancelled.');
                    }
                    return;
                }
                (body.polygons || []).forEach((item) => polygons.push(item.polygon));
                renderPolygonList();
                updatePolygonsHiddenField();
                const count = (body.polygons || []).length;
                let msg = `Imported ${count} polygon${count === 1 ? '' : 's'}.`;
                if (body.warnings && body.warnings.length) msg += ' ' + body.warnings.join(' ');
                setImportStatus(msg);
                renderImportPreview(body.polygons || []);
            })
            .catch(() => setImportStatus('Import failed — check your connection and try again.'));
    }

    // ---- Polygon List ----
    // Populate the Polygon List display from a loaded project's saved metadata
    // (analysis.coverage.polygons in config.json). Display-only for now — the
    // polygons here reference geojson files in that PROJECT's folder, not the
    // session's Current folder, so Edit/re-drawing them isn't wired up yet
    // (would need the backend to copy those files back into Current on load;
    // flagged as a follow-up, see the developer guide's note on load_project
    // hydration). Delete/rename here would also be misleading until that lands,
    // so list rows sourced this way intentionally are not re-validated against
    // the live session until the user starts a fresh draw/import.
    function loadFromProjectMetadata(projectPolygons) {
        polygons = Array.isArray(projectPolygons) ? projectPolygons.slice() : [];
        renderPolygonList();
        updatePolygonsHiddenField();
    }

    function refreshPolygonListFromServer() {
        return fetch('/polygon/list')
            .then((r) => r.json())
            .then((body) => {
                polygons = body.polygons || [];
                renderPolygonList();
                updatePolygonsHiddenField();
            })
            .catch((err) => console.error('[polygon-drawing] refreshPolygonListFromServer failed:', err));
    }

    // Polygon grid granularity belongs to each polygon row below. It must not
    // alter the country or city preset grid setting.
    function syncGridGranularityField() {
        // Kept because renderPolygonList() calls it after every mutation. The
        // preset grid control is hidden in Polygon mode, never overwritten.
    }

    function releaseGridGranularityField() {
        // Compatibility hook for existing callers; no shared field is disabled.
    }

    function renderPolygonList() {
        syncGridGranularityField();
        const listEl = document.getElementById('polygon-list');
        if (!listEl) return;
        if (polygons.length === 0) {
            listEl.innerHTML = '<div class="polygon-list-empty">No polygons yet. Draw or import one to get started.</div>';
            return;
        }
        listEl.innerHTML = polygons.map((p) => {
            // V2-12 (2026-08-10): geojson_available is only ever present on
            // entries loaded from a project's saved metadata
            // (loadFromProjectMetadata) — normal session polygons from
            // /polygon/list never carry this field, so check === false
            // specifically, not just falsy, to avoid flagging every
            // ordinary polygon as unavailable.
            const unavailable = p.geojson_available === false;
            // min/max mirror MIN_GRANULARITY_KM/MAX_GRANULARITY_KM in
            // polygon_geometry.py — keep in sync if those spec constants change.
            const granularityInputHtml = `Grid granularity: <input type="number" class="polygon-granularity-input" `
                + `min="0.25" max="25" step="0.25" value="${p.granularity_km ?? ''}" `
                + `title="Grid granularity for this polygon (km) — overrides the auto-suggested value" `
                + `onchange="PolygonDrawing.updatePolygonGranularity('${escapeJsAttr(p.id)}', this.value)"> km`
                + (p.granularity_auto_suggested === false
                    ? ''
                    : ` <span class="polygon-granularity-auto" title="Auto-suggested from this polygon's area">(auto)</span>`);
            const metaHtml = unavailable
                ? `<span class="polygon-list-warning" title="This polygon's saved geometry file is missing or unreadable. It will not be included if you run a simulation.">&#9888; Geometry unavailable</span>`
                : `${p.source === 'import' ? 'Imported' : 'Drawn'} &middot; ${formatArea(p.area_km2)} &middot; ${granularityInputHtml}`;
            return `
            <div class="polygon-list-entry${unavailable ? ' polygon-list-entry-unavailable' : ''}" data-id="${escapeHtml(p.id)}">
                <div class="polygon-list-icon${p.source === 'import' ? ' imported' : ''}"></div>
                <div class="polygon-list-main">
                    <div class="polygon-list-name" data-name-display="${escapeHtml(p.id)}">${escapeHtml(p.name)}</div>
                    <div class="polygon-list-meta">${metaHtml}</div>
                </div>
                <div class="polygon-list-actions">
                    ${(p.source === 'import' || unavailable) ? '' : `<button type="button" class="polygon-list-action-btn" title="Edit vertices" onclick="PolygonDrawing.editPolygon('${escapeJsAttr(p.id)}')">&#9998;</button>`}
                    <button type="button" class="polygon-list-action-btn" title="Rename" onclick="PolygonDrawing.renamePolygon('${escapeJsAttr(p.id)}')">Aa</button>
                    <button type="button" class="polygon-list-action-btn remove" title="Delete" onclick="PolygonDrawing.deletePolygon('${escapeJsAttr(p.id)}')">&times;</button>
                </div>
            </div>`;
        }).join('');
    }

    function formatArea(areaKm2) {
        if (areaKm2 === undefined || areaKm2 === null) return '';
        return areaKm2 >= 100 ? `${Math.round(areaKm2).toLocaleString()} km²` : `${areaKm2.toFixed(1)} km²`;
    }

    // Per-polygon granularity edit (Polygon List row) — PUT /polygon/<id>
    // already supports {granularity_km}: validates, clamps to
    // [MIN_GRANULARITY_KM, MAX_GRANULARITY_KM], marks results_stale, clears
    // granularity_auto_suggested, and 409s while a Live session is polling
    // (same lock geometry/rename edits already get). This just wires the UI
    // to it — each polygon keeps its own value; the shared Grid Granularity
    // field stays disabled/summary-only (see syncGridGranularityField()).
    function updatePolygonGranularity(polygonId, value) {
        const step = parseFloat(value);
        if (!Number.isFinite(step)) {
            renderPolygonList(); // revert the input to the last-known-good value
            return;
        }
        // Two edits to the SAME polygon in flight at once (e.g. clicking the
        // number input's spinner arrows twice before the first request
        // resolves) can have their responses arrive out of order --
        // whichever resolves last would otherwise win regardless of which
        // one reflects the value currently shown in the input. Only the
        // response matching the most recently issued request for this
        // polygon is applied; an older one is silently dropped (the newer
        // request's own resolution owns the final state).
        const gen = (_granularityRequestGen.get(polygonId) || 0) + 1;
        _granularityRequestGen.set(polygonId, gen);
        fetch('/polygon/' + encodeURIComponent(polygonId), {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ granularity_km: step }),
        })
            .then((r) => r.json().then((body) => ({ ok: r.ok, body })))
            .then(({ ok, body }) => {
                if (_granularityRequestGen.get(polygonId) !== gen) return;
                if (!ok) {
                    setStatus((body.errors || [body.error || 'Failed to update granularity.']).join(' '));
                    renderPolygonList();
                    return;
                }
                const idx = polygons.findIndex((p) => p.id === polygonId);
                if (idx !== -1) polygons[idx] = body.polygon;
                renderPolygonList();
                updatePolygonsHiddenField();
            })
            .catch(() => {
                if (_granularityRequestGen.get(polygonId) !== gen) return;
                setStatus('Failed to update granularity — check your connection and try again.');
                renderPolygonList();
            });
    }

    function escapeHtml(str) {
        // CR-01/CODE-08: this needs to be safe inside a double-quoted HTML
        // ATTRIBUTE value (data-id="...", data-name-display="..."), not just
        // element text content. The previous textContent/innerHTML-round-trip
        // implementation only escapes &, <, > — HTML text-node serialization
        // never needs to escape quote characters, since they're only special
        // inside an attribute-value delimiter, not a text run. p.id/p.name
        // can come from a re-imported project's config.json (attacker-
        // controlled, see is_safe_polygon_filename_component's docstring on
        // the Python side) — an unescaped '"' there broke out of the
        // attribute and injected arbitrary markup. Escape explicitly so this
        // is correct in both contexts.
        return String(str == null ? '' : str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function escapeJs(str) {
        return String(str == null ? '' : str).replace(/[\\'"]/g, '\\$&');
    }

    // For interpolating into a single-quoted JS string literal that itself
    // sits inside an HTML attribute (onclick="...('${...}')"): escapeJs
    // protects the JS string's own quote delimiter, but the *attribute's*
    // delimiter is HTML syntax, parsed before any JS — a raw '"' surviving
    // into the attribute still breaks out regardless of JS escaping. Apply
    // escapeHtml() to escapeJs()'s output so both layers are protected; the
    // browser HTML-decodes the attribute first (recovering escapeJs's
    // backslash-escapes), then the JS engine parses the resulting string.
    function escapeJsAttr(str) {
        return escapeHtml(escapeJs(str));
    }

    function renamePolygon(polygonId) {
        const entry = polygons.find((p) => p.id === polygonId);
        if (!entry) return;
        const selector = `.polygon-list-name[data-name-display="${CSS.escape(polygonId)}"]`;
        const nameEl = document.querySelector(selector);
        if (!nameEl || nameEl.querySelector('input')) return;

        const originalName = entry.name;
        nameEl.textContent = '';

        const input = document.createElement('input');
        input.type = 'text';
        input.className = 'polygon-list-name-input';
        input.value = originalName;
        input.maxLength = 120;
        nameEl.appendChild(input);

        const errorEl = document.createElement('div');
        errorEl.className = 'polygon-list-name-error';
        nameEl.appendChild(errorEl);

        input.focus();
        input.select();

        // `done` latches the row as finished (committed or cancelled).
        // `submitting` additionally guards against re-entrancy from
        // input.disabled = true synchronously firing a blur event, which
        // would otherwise call attemptCommit() a second time mid-request.
        let done = false;
        let submitting = false;

        const cancel = () => {
            if (done) return;
            done = true;
            renderPolygonList();
        };

        const attemptCommit = () => {
            if (done || submitting) return;
            const newName = input.value.trim();
            if (!newName || newName === originalName) { cancel(); return; }

            submitting = true;
            errorEl.textContent = '';
            input.disabled = true;
            fetch('/polygon/' + encodeURIComponent(polygonId), {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ name: newName }),
            })
                .then((r) => r.json().then((body) => ({ ok: r.ok, body })))
                .then(({ ok, body }) => {
                    submitting = false;
                    if (done) return;
                    if (!ok) {
                        input.disabled = false;
                        errorEl.textContent = (body.errors && body.errors[0]) || body.error || 'Failed to rename polygon.';
                        input.focus();
                        return;
                    }
                    done = true;
                    if (body.polygon) {
                        const idx = polygons.findIndex((p) => p.id === polygonId);
                        if (idx !== -1) polygons[idx] = body.polygon;
                    }
                    updatePolygonsHiddenField();
                    renderPolygonList();
                })
                .catch(() => {
                    submitting = false;
                    if (done) return;
                    input.disabled = false;
                    errorEl.textContent = 'Failed to rename polygon — check your connection and try again.';
                    input.focus();
                });
        };

        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') { e.preventDefault(); attemptCommit(); }
            else if (e.key === 'Escape') { e.preventDefault(); cancel(); }
        });
        input.addEventListener('blur', () => {
            // Deferred so a click that toggles focus elsewhere on the row
            // (e.g. re-focusing after a failed attempt) doesn't race this.
            setTimeout(() => { if (document.activeElement !== input) attemptCommit(); }, 0);
        });
    }

    async function deletePolygon(polygonId) {
        const entry = polygons.find((p) => p.id === polygonId);
        const displayName = entry ? entry.name : 'this polygon';

        const confirmed = typeof showConfirm === 'function'
            ? await showConfirm(
                'Delete Polygon',
                `Delete "${displayName}"?\n\nThis cannot be undone.`,
                'Delete', 'Cancel', true
            )
            : window.confirm(`Delete "${displayName}"? This cannot be undone.`);
        if (!confirmed) return;

        fetch('/polygon/' + encodeURIComponent(polygonId), { method: 'DELETE' })
            .then((r) => r.json().then((body) => ({ ok: r.ok, status: r.status, body })))
            .then(({ ok, status, body }) => {
                // CODE-02: a 409 (Live-lock, see polygon_detail's DELETE
                // handler) was previously parsed and the row removed from the
                // UI anyway — the server keeps computing the polygon while
                // the UI claims it's gone. Only update local state on success.
                if (!ok) {
                    const msg = (body && body.error) || (status === 409
                        ? 'Cannot delete polygons while a Live session is actively polling them. Stop the Live session first.'
                        : 'Failed to delete polygon.');
                    setStatus(msg);
                    return;
                }
                polygons = polygons.filter((p) => p.id !== polygonId);
                renderPolygonList();
                updatePolygonsHiddenField();
                removeSavedPolygonPreview(polygonId);
                removeImportPreviewEntity(polygonId);
                if (editingPolygonId === polygonId) cancelDrawing();
            })
            .catch(() => setStatus('Failed to delete polygon — check your connection and try again.'));
    }

    // Deletes every polygon in the current session (server-side, best-effort)
    // and wipes the client-side list/globe state to match. Used when
    // switching between the Draw Polygon and Import Polygon tabs, which is
    // not a safe place to leave stale entries: the two sources produce
    // different kinds of polygons (editable vs. read-only-imported) and
    // silently carrying one source's polygons into the other tab is the bug
    // this exists to fix. A polygon that fails to delete (e.g. 409 because a
    // Live session is polling it, same lock deletePolygon() already respects)
    // is left in place server-side but still dropped from the visible
    // list/globe here, consistent with how a stale/unreachable entry is
    // already treated elsewhere in this file.
    async function clearAllPolygons() {
        const ids = polygons.map((p) => p.id);
        await Promise.all(
            ids.map((id) =>
                fetch('/polygon/' + encodeURIComponent(id), { method: 'DELETE' }).catch(() => null)
            )
        );
        polygons = [];
        editingPolygonId = null;
        clearAllSavedPolygonPreviews();
        clearPreviewEntities();
        renderPolygonList();
        updatePolygonsHiddenField();
    }

    function updatePolygonsHiddenField() {
        const el = document.getElementById('coverage_polygons_json');
        if (el) el.value = JSON.stringify(polygons);
    }

    // ---- Status / error / warning helpers ----
    function setStatus(text, active) {
        const el = document.getElementById('polygonDrawStatus');
        if (!el) return;
        el.textContent = text;
        el.classList.toggle('active', !!active);
    }

    function setImportStatus(text) {
        const el = document.getElementById('polygonImportStatus');
        if (el) el.textContent = text;
    }

    function showErrors(errors) {
        const el = document.getElementById('polygonDrawErrors');
        if (!el) return;
        el.textContent = errors.join('\n');
        el.classList.add('visible');
    }

    function hideErrors() {
        const el = document.getElementById('polygonDrawErrors');
        if (!el) return;
        el.textContent = '';
        el.classList.remove('visible');
    }

    function hideWarnings() {
        const el = document.getElementById('polygonDrawWarnings');
        if (!el) return;
        el.textContent = '';
        el.classList.remove('visible');
    }

    // ---- Public API (used by inline onclick handlers on dynamically rendered
    // list rows, and by form-manager.js's AOI-mode toggle) ----
    window.PolygonDrawing = {
        openDrawPanel,
        closeDrawPanel,
        armDrawTool,
        finishPolygon,
        undoLastVertex,
        cancelDrawing,
        editPolygon,
        renamePolygon,
        deletePolygon,
        clearAllPolygons,
        resetPolygonSourceToDraw,
        importPolygonFile,
        refreshPolygonListFromServer,
        loadFromProjectMetadata,
        releaseGridGranularityField,
        updatePolygonGranularity,
        // Test-only: total polygon-shaped entities on the draw panel's globe
        // (saved-preview outlines + any in-progress dynamic shape), so E2E tests
        // can confirm previously-saved polygons stay visible while drawing more.
        _debugPolygonEntityCount: () =>
            cesiumViewer ? cesiumViewer.entities.values.filter((e) => !!e.polygon).length : -1,
        // Test-only: current in-progress vertex ring as [lon, lat] pairs, so
        // E2E tests can confirm a drag actually moved the intended vertex
        // (and only that one) without needing to drive real screen-pixel
        // assertions against the WebGL canvas.
        _debugVertexLonLat: () => vertexPositions.map(cartesianToLonLat),
        // Test-only: whether a given [lon, lat] point currently falls inside the
        // camera's computed view rectangle, so E2E tests can confirm an earlier
        // import/saved polygon is still actually framed on screen (not just
        // present as an entity) after a later import's camera flyTo.
        _debugIsLonLatInView: (lon, lat) => {
            if (!cesiumViewer) return null;
            const rect = cesiumViewer.camera.computeViewRectangle();
            if (!rect) return null;
            const lonRad = window.Cesium.Math.toRadians(lon);
            const latRad = window.Cesium.Math.toRadians(lat);
            return (
                lonRad >= rect.west && lonRad <= rect.east
                && latRad >= rect.south && latRad <= rect.north
            );
        },
    };

    // ---- Static button wiring + polygon-source toggle ----
    document.addEventListener('DOMContentLoaded', () => {
        renderPolygonList();

        document.getElementById('polygonLoadGlobeBtn')?.addEventListener('click', () => openDrawPanel('draw'));
        document.getElementById('polygonArmBtn')?.addEventListener('click', armDrawTool);
        document.getElementById('polygonFinishBtn')?.addEventListener('click', finishPolygon);
        document.getElementById('polygonUndoBtn')?.addEventListener('click', undoLastVertex);
        document.getElementById('polygonCancelBtn')?.addEventListener('click', cancelDrawing);
        document.getElementById('polygonCloseGlobeBtn')?.addEventListener('click', closeDrawPanel);

        document.getElementById('polygonNameSaveBtn')?.addEventListener('click', confirmNamePrompt);
        document.getElementById('polygonNameCancelBtn')?.addEventListener('click', hideNamePrompt);
        document.getElementById('polygonNameInput')?.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') { e.preventDefault(); confirmNamePrompt(); }
            else if (e.key === 'Escape') { e.preventDefault(); hideNamePrompt(); }
        });

        document.getElementById('polygonImportBtn')?.addEventListener('click', () => {
            const fileInput = document.getElementById('polygonImportFile');
            const file = fileInput?.files && fileInput.files[0];
            if (!file) {
                setImportStatus('Choose a GeoJSON file first.');
                return;
            }
            importPolygonFile(file);
        });

        // Clear button: resets the file picker only (matches Custom Pattern's
        // Clear behavior) -- it doesn't remove any polygon already imported
        // into the list/globe, which stays available via the polygon list's
        // own per-entry delete.
        document.getElementById('polygonImportClearBtn')?.addEventListener('click', () => {
            const fileInput = document.getElementById('polygonImportFile');
            if (fileInput) fileInput.value = '';
            setImportStatus('Cleared.');
        });

        // Draw Polygon / Import Polygon / Manual Coordinates toggle
        document.querySelectorAll('input[name="polygon_source"]').forEach((radio) => {
            radio.addEventListener('change', async (e) => {
                const source = e.target.value;
                const previousSource = lastPolygonSource;

                // Draw and Import polygons aren't interchangeable (one is
                // editable, the other read-only-imported) — carrying either
                // set into the other tab silently is the bug being fixed
                // here, so a real switch with existing polygons always warns
                // and clears rather than leaving stale entries behind.
                if (source !== previousSource && polygons.length > 0) {
                    const confirmed = typeof showConfirm === 'function'
                        ? await showConfirm(
                            'Switch Polygon Source',
                            'Switching between Draw Polygon and Import Polygon clears all current '
                                + `polygon${polygons.length > 1 ? 's' : ''} on the globe.\n\nThis cannot be undone. Continue?`,
                            'Switch & Clear', 'Cancel', true
                        )
                        : window.confirm('Switching source will clear all current polygons. Continue?');
                    if (!confirmed) {
                        // Revert the radio the browser already checked before
                        // this 'change' event fired.
                        const prevRadio = document.querySelector(
                            `input[name="polygon_source"][value="${previousSource}"]`
                        );
                        if (prevRadio) prevRadio.checked = true;
                        return;
                    }
                    await clearAllPolygons();
                }

                applyPolygonSource(source);
            });
        });
    });

    // Applies a polygon_source value to the radio inputs, the toggle's
    // visual state, and the panel it drives — shared by the toggle's own
    // 'change' handler above and resetPolygonSourceToDraw() below, so a
    // programmatic reset (e.g. New Project) can't drift from what a real
    // click does.
    function applyPolygonSource(source) {
        lastPolygonSource = source;
        document.querySelectorAll('input[name="polygon_source"]').forEach((radio) => {
            radio.checked = radio.value === source;
        });
        document.querySelectorAll('.polygon-source-option').forEach((opt) => {
            opt.classList.toggle('selected', opt.querySelector('input').checked);
        });
        document.getElementById('polygon-draw-fields')?.classList.toggle('active', source === 'draw');
        document.getElementById('polygon-import-fields')?.classList.toggle('active', source === 'import');
        // Switching source resets the shared globe panel rather than leaving
        // it in a stale draw/preview state.
        closeDrawPanel();
        // A previously-chosen file (and any leftover "Imported N polygons" /
        // error status from it) stuck around across a source switch — a
        // <input type="file"> keeps its selection until explicitly cleared,
        // so switching away and back to Import Polygon still showed the old
        // filename and would silently re-import the same stale File object
        // if the user clicked Import again without re-choosing.
        const fileInput = document.getElementById('polygonImportFile');
        if (fileInput) fileInput.value = '';
        setImportStatus('');
    }

    // Programmatic reset to the default source (Draw Polygon), for callers
    // like New Project that need the toggle's DOM/visual state and
    // lastPolygonSource back in sync with the template's default rather than
    // just relying on the generic defaultChecked reset loop in
    // project-manager.js, which flips the radio's checked attribute but
    // never fires 'change' — so the .selected/.active classes and
    // lastPolygonSource would otherwise still show whatever was picked
    // before the reset.
    function resetPolygonSourceToDraw() {
        applyPolygonSource('draw');
    }
})();
