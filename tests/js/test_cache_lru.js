/**
 * Timestep cache eviction — access-order (LRU), not index-order.
 *
 * Covers the logic behind manual gate G3. The cache in coverage-viewer.js used to sort
 * by timestep NUMBER and evict the lowest non-zero index, which made backward scrubbing
 * self-defeating: with the cache full around index 200, fetching index 5 inserted it and
 * then immediately evicted it as the new lowest key, so the fetch returned undefined for
 * a timestep it had just retrieved. Special-casing index 0 hid this at index 0 only.
 *
 * The functions below mirror touchCacheEntry / maybePruneCache / ensureTimestepsCached.
 * Keep them in sync if that logic changes.
 *
 * Run:  node tests/js/test_cache_lru.js
 */
const MAX_CACHED_TIMESTEPS = 25;

const timestepCache = {};
const _cacheAccessOrder = [];   // least-recently-used first

function touchCacheEntry(idx) {
    const at = _cacheAccessOrder.indexOf(idx);
    if (at !== -1) _cacheAccessOrder.splice(at, 1);
    _cacheAccessOrder.push(idx);
}

function maybePruneCache(protectIdx = null) {
    while (_cacheAccessOrder.length > MAX_CACHED_TIMESTEPS) {
        const victimAt = _cacheAccessOrder.findIndex(k => k !== protectIdx);
        if (victimAt === -1) break;
        const victim = _cacheAccessOrder.splice(victimAt, 1)[0];
        delete timestepCache[victim];
    }
}

function insert(idx) {                    // fetchAndCacheTimestep success path
    timestepCache[idx] = { grid: [idx] };
    touchCacheEntry(idx);
    maybePruneCache(idx);
    return timestepCache[idx];
}

function ensureTimestepsCached(idx0, idx1) {
    // Touch cached hits before awaiting: they never reach fetchAndCacheTimestep, so
    // without this they can sit at the LRU end and be evicted by the prune triggered
    // by the adjacent fetch — dropping the frame currently being displayed.
    if (timestepCache[idx0]) touchCacheEntry(idx0);
    if (idx1 !== idx0 && timestepCache[idx1]) touchCacheEntry(idx1);
    if (!timestepCache[idx0]) insert(idx0);
    if (idx1 !== idx0 && !timestepCache[idx1]) insert(idx1);
}

let fail = 0;
const check = (name, cond) => {
    console.log(`  ${cond ? 'PASS' : 'FAIL'}  ${name}`);
    if (!cond) fail++;
};

// Play forward to 200; each tick displays i and preloads i+1.
for (let i = 0; i <= 200; i++) ensureTimestepsCached(i, Math.min(i + 1, 200));
check('cache respects the cap', _cacheAccessOrder.length <= MAX_CACHED_TIMESTEPS);
check('recent indices retained', timestepCache[200] !== undefined);

console.log('\nG3 - scrub back to an arbitrary OLD NON-ZERO index');
ensureTimestepsCached(5, 6);
check('index 5 survives its own fetch', timestepCache[5] !== undefined);
check('index 5 is usable, not undefined', timestepCache[5] && timestepCache[5].grid[0] === 5);

let refetches = 0;
for (let t = 0; t < 5; t++) {
    if (!timestepCache[5]) refetches++;
    ensureTimestepsCached(5, 6);
}
check('no refetch/evict loop while parked on index 5', refetches === 0);

console.log('\nDisplayed frame survives pruning caused by the adjacent prefetch');
ensureTimestepsCached(50, 51);
for (let i = 52; i < 52 + MAX_CACHED_TIMESTEPS - 2; i++) insert(i);
ensureTimestepsCached(50, 51);
check('displayed index still cached', timestepCache[50] !== undefined);

console.log('\nContrast: the old index-ordered eviction reproduces the bug');
const legacy = {};
for (let i = 176; i <= 200; i++) legacy[i] = 1;
legacy[0] = 1;
legacy[5] = 1;                                   // scrub back to 5
const keys = Object.keys(legacy).map(Number).sort((a, b) => a - b);
if (keys.length > MAX_CACHED_TIMESTEPS) {
    const evictable = keys.filter(k => k !== 0);  // index 0 special-cased, as before
    evictable.slice(0, keys.length - MAX_CACHED_TIMESTEPS).forEach(k => delete legacy[k]);
}
check('legacy eviction DID drop index 5', legacy[5] === undefined);

console.log(fail ? `\n${fail} FAILED` : '\nall cache checks passed');
process.exit(fail ? 1 : 0);
