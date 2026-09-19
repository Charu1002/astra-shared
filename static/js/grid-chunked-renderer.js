/* Yielding fallback for Grid (Actual Values): the main-thread raster route used where
 * no Worker is available, where the Worker cannot mask (no OffscreenCanvas), or where
 * the colouring is a page-realm function that cannot cross into a Worker.
 *
 * It paints through the caller's `paintRows` — HeatmapGenerator.paintGridRows, the
 * same painter the synchronous route uses — a block of cell rows at a time, yielding
 * to the event loop between blocks so a large raster does not freeze the page.
 * Returns a RasterStageResult (plan v2.7 §3A.4); the caller applies the boundary clip.
 */
const GridChunkedRenderer = {
    // Roughly this many pixels are painted between yields.
    PIXELS_PER_CHUNK: 262144,

    async render({ dims, sLon, sLat, paintRows, requestKey = null, renderGeneration = null }) {
        try {
            const width = dims.lonSteps * sLon;
            const height = dims.latSteps * sLat;
            const pixels = new Uint8ClampedArray(width * height * 4);
            const pixelsPerCellRow = Math.max(1, width * sLat);
            const rowsPerChunk = Math.max(1, Math.floor(this.PIXELS_PER_CHUNK / pixelsPerCellRow));
            for (let rowFrom = 0; rowFrom < dims.latSteps; rowFrom += rowsPerChunk) {
                paintRows(pixels, rowFrom, Math.min(dims.latSteps, rowFrom + rowsPerChunk));
                if (rowFrom + rowsPerChunk < dims.latSteps) {
                    await new Promise((resolve) => setTimeout(resolve, 0));
                }
            }
            return { ok: true, pixels, width, height, sLon, sLat, insideBoundary: null, requestKey, renderGeneration };
        } catch (error) {
            return {
                ok: false, reason: 'raster_allocation_failed',
                details: String(error && error.message || error), requestKey, renderGeneration,
            };
        }
    },
};
