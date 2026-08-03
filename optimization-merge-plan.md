# Merge Plan: `Optimization` → `main`

**Date:** 2026-08-03 (rev 9 — geometry-by-token consistency, length invariant, scope split)
**Feature branch:** `Optimization`
**Repos with real work:** `astra-ui-app` only
**Status:** ⛔ **Do not execute rev 1.** Merge recommendation in §2; payload successor design in §9.

**Predecessor document:** [`CesiumRenderingSlowness.md`](../CesiumRenderingSlowness.md) (2026-06-25,
repo root) — the root-cause analysis and 10-fix plan that the `Optimization` branch implements. This
merge plan assesses that branch against today's `main`; **§9 supersedes its Fix 4** (compact payload)
and completes its Fix 7 step 3.

---

## 1. Scope: only one repo actually needs a merge

`Optimization` exists in 4 of the 7 sub-repos, but in three of them it has **zero unique commits** —
the branch tip is a plain ancestor of `main`, an abandoned bookmark from 2026-06-29.

| Repo | `main..Optimization` | `Optimization..main` | Action |
|---|---|---|---|
| `astra-shared` | 0 commits | 17 | Nothing to merge — delete the branch |
| `astra-radio-engine` | 0 commits | 10 | Nothing to merge — delete the branch |
| `astra-constellation-engine` | 0 commits | 6 | Nothing to merge — delete the branch |
| **`astra-ui-app`** | **7 commits** | **36** | **Real merge — everything below** |

Verified with `git merge-base --is-ancestor Optimization main` (true for all three).

Seven commits, all 2026-06-30, branched from `2bf097d` (2026-06-27); six files, +481/−197:

```
26ea354 Cesium coverage map rendering optimizations
2d1bad0 Fix6: dynamic MAX_CACHED_TIMESTEPS based on device memory
c464411 Fix5: replace eager full-prefetch with sliding-window prefetcher
92d04cc Optimization Fix4+Fix1: compact payload + Web Worker pixel loop
f71d368 Fix slider scrub: pendingFetches Set→Map so in-flight fetches are awaitable
936e828 Fix slider scrub broken on long sessions: protect timestep-0 from LRU eviction
615fc58 Fix _baseLatLonGrid never seeded: t0 pre-loaded, not fetched
```

### The core hazard

`Optimization` was cut **before** two `main` features and is unaware of both:

- `f582de4` (2026-07-08) — **PFD heat map + time series.** Added seven `pfd_*` fields to
  `_BROWSER_GRID_FIELDS`, `pfdToRgba()` / `pfdMarginToRgba()`, and the `pfd` / `pfd_margin` display
  modes. Critically, main's `createDisplayModeToggle()` (coverage-viewer.js:457-483) is a **standalone
  function**, not confined to the multibeam branch — so PFD is selectable **during playback**.
- `b66fdef` (2026-07-15) — **TLE import / `run_id` live-run restore.** `/timestep/` on `main` calls
  `_restore_new_live_run_from_request(us, "coverage")`, which rebuilds the entire user state from the
  `run_id` query parameter.

Both of `Optimization`'s headline features — the compact payload and the worker pixel loop — encode
"the grid carries `rx` and `cinr_db`, and nothing else varies." That is now false in both directions.

---

## 2. ⭐ Revised recommendation: split the merge

Rev 1 treated this as "merge with three conflict resolutions." Review showed that is wrong: the
**compact payload** alone is the root of **six** defects — **S1, S2, S3, S6, S10 and the
cache-staleness finding (§4a)** — and the **worker** carries a seventh (S4). Fixing all of them at
once means writing a significant amount of new, CI-unverified code in the highest-risk area of the
app.

**Recommendation: land the low-risk optimizations now; defer the compact payload to its own PR.**

| Optimization | Commit(s) | Needs compact? | Verdict — **conditional on** |
|---|---|---|---|
| Worker pixel loop | `92d04cc` (part) | No | **Land** — blocked on **S4** (mode chain + generation token) and **S7** (`requestRenderMode` audit) |
| Sliding-window prefetch | `c464411` | No | **Land** — unconditional |
| Dynamic LRU cap | `2d1bad0` | No | **Land** — blocked on **S8**; the cap is meaningless while eviction is index-ordered rather than access-ordered |
| `pendingFetches` Set→Map | `f71d368` | No | **Land** — unconditional |
| Direct-index grid extraction | `26ea354` | No | **Land** — blocked on **T3 + T3b** (both loops) and **S9** (click axes; the binary-search click path ships in this same commit) |
| `requestRenderMode` + `requestRender()` | `26ea354` | No | **Land** — blocked on **S7**. Changes a global rendering invariant all of main's newer code was written without; not optional cleanup |
| **Compact payload** | `92d04cc` (part), `936e828`, `615fc58` | — | **Defer to §9** |

> **Corrected in rev 6.** Rev 2–5 said deferring compact left "only S4 and T3b" as must-fixes. That
> predates S7, S8 and S9, which are **pre-existing branch defects, not compact-related** — deferring
> the payload does nothing for them. The authoritative must-fix set is the one in §8:
> **T1, T2, T3, T3b, S4, S7, S8, S9.**

Deferring compact eliminates **S1, S2, S3, S6, S10 and the cache-staleness finding (§4a) outright**.
Note the split is at **code level, not commit level** — `92d04cc` contains both the compact payload and
the worker, so it cannot be dropped wholesale.

Concretely, to defer: never request `compact=1` client-side, drop the `_baseLatLonGrid` machinery
(`615fc58`) as dead code, and **delete the server's `want_compact` branch and `_compact_grid_arrays`
helper outright**.

> ⚠️ **Corrected in rev 4.** Rev 2 said to leave the server branch "in place but unreachable." That was
> wrong: `/timestep/<idx>?compact=1` is reachable by **any authenticated caller** — the route is
> `@login_required`, not internal — and the endpoint docstring actively advertises the parameter. Not
> calling it from our own client does not make it unreachable, so S1/S2/S3/S6/S10 would still ship as
> live defects behind a documented query parameter. Remove the code, or gate it behind a
> default-off flag that **rejects** the request rather than silently serving the lossy payload.

`936e828`'s timestep-0 eviction guard must **not** simply be kept as harmless — see S8, which shows it
papers over a more general bug.

**Deferring is not dropping.** The payload problem is real and severe on slow links — at today's
format a 120-timestep run is **~2.06 GB gzipped, ~58 min at 5 Mbps** (§9.1). **§9 is the successor
design** and should be scheduled as its own PR alongside this merge, not left open-ended.

§4 documents what landing compact *now* would require instead. **If you'd rather do that, every item
in §4 is mandatory, not optional.**

---

## 3. Conflicts and defects

`git merge-tree` dry run: **3 text conflicts, 2 files.** `satellite_planner.py` and `server_common.py`
auto-merge cleanly — which is exactly the problem for the S-items.

### 3a. Text conflicts — git will show you these

| # | File | `main` side | `Optimization` side | Resolution |
|---|---|---|---|---|
| **T1** | `coverage-viewer.js` ~L351 | `let dataField/colorFunc` chain covering `cinr`, `pfd`, `pfd_margin`; hardcoded supersample `4` | IIFE returning the canvas; `HEATMAP_SUPERSAMPLE`; only `cinr`, gated on `isMultibeam` | Take **Optimization's structure**, re-apply **main's full display-mode chain**. ⚠️ This fixes `updateHeatmapLayer` **only** — see S4 for the playback path. |
| **T2** | `coverage-viewer.js` ~L797 | `URLSearchParams` carrying `run_id` + `timing` | String concat adding `compact=1`; **no `run_id`** | Keep main's `URLSearchParams` builder. If compact is deferred (§2), the `compact=1` half simply goes away. |
| **T3** | `heatmap-generator.js` ~L301 | Adds the `-999` sentinel rule | Direct integer loop (faster); **no null/NaN guard** | Keep **Optimization's indexing**, re-apply **main's `-999` rule**. |

`cachedGridIndex` already existed at the merge base — main did not add it. Main's only change in that
hunk is the `-999` rule, so the two sides compose cleanly.

Main's guard is `!== undefined && !== null && !isNaN(...)`; Optimization's is `!== undefined` alone.
Both weak cases are real: `_slim_grid` filters on *key membership*, so a `None` metric survives as a
null value, while `build_na_grid` points omit the key entirely. **Keep main's full three-part guard.**

#### T3/T3b also cover the **alias fallback**, not just the named metric *(added rev 8, P1)*

Main's three-part guard protects the `dataField` branch. The **`else` branch — the Rx alias
fallback — is separately broken on both sides and must be fixed by the same edit**:

```js
: (pt.rssi !== undefined ? pt.rssi : (pt.rx !== undefined ? pt.rx : pt.rx_dbm));
```

`!== undefined` is the only test, so a point with **`rssi: null, rx: -108`** selects `null` — and
`null` in a `Float32Array` becomes **`0`**, which passes the worker's `!isNaN(q) && q > -900` check
and paints a confident mid-scale colour over a point that has a perfectly good `rx` value. This is
`_slim_grid`'s normal output whenever the producer emitted `rssi: None`, so it is not hypothetical.

**Required in both extraction loops** (`generate()` ~L301 and `generateAsync()` L357-361): select the
first alias that is **present, non-null and finite**, in main's order **`rssi → rx → rx_dbm`**; if
none qualify, emit `-999`. Rev 7 recorded this problem but assigned the fix only to §9's future
canonical endpoint — the merged full-grid path needs it too, and that path ships first. Gate **G4**.

### 3b. T3b — the second extraction loop *(review finding, P1)*

T3 only covers `generate()`. `Optimization` adds a **second** extraction loop inside `generateAsync()`
at `heatmap-generator.js:357-361`, outside the conflict region, so git flags nothing:

```js
receivedPowerGrid[i] = dataField && pt[dataField] !== undefined
    ? pt[dataField]
    : (pt.rssi !== undefined ? pt.rssi : (pt.rx !== undefined ? pt.rx : pt.rx_dbm));
```

`receivedPowerGrid` is a `Float32Array`. Assigning `null` coerces to **`0`**, not `NaN` — and `0` sails
through the worker's `!isNaN(q) && q > -900` validity check, producing a confident mid-scale colour for
a metric that has no data. (`undefined` → `NaN` is handled correctly; `null` is the dangerous case, and
it is the common one — satellite-less points carry `cn_db`/`pfd_dbw_m2` as `None`.)

**Apply the full null/NaN guard and the `-999` rule in both loops.**

### 3c. S4 — the worker renders the wrong metric *(review finding, P1)*

**Rev 1 called this a verified non-issue. That was wrong.** It is a P1 defect.

I confirmed `generateAsync()` falls back to the sync path when `workerOpts` is null — but never checked
the call site. The playback block at `coverage-viewer.js:850-855` **always** passes a `workerOpts`
object literal, never null:

```js
const isCinr = isMultibeam && displayMode === 'cinr';
const dataField = isCinr ? 'cinr_db' : null;
const workerOpts = { mode: isCinr ? 'cinr' : 'rx', scaleMin, scaleMax, cinrFloorDb };
```

The playback branch (`coverage-viewer.js:809`) is in an `else if` chain with `if (isMultibeam)`
(L726) — **mutually exclusive**. So during playback `isCinr` is *always* false, `mode` is *always*
`'rx'`, and `dataField` is *always* null. Post-merge, selecting PFD during playback renders **received
power** under a PFD legend — not blank, but plausible and wrong, which is worse.

Required fix:
- Give the playback block its **own full mode chain** mirroring T1 (`cinr` / `pfd` / `pfd_margin` / `rx`).
- Pass `workerOpts = null` for `pfd` / `pfd_margin` so they take the sync path with a real `colorFunc`
  (the worker cannot receive functions).
- Add a **render-generation token**: increment on every mode change, capture before `await
  generateAsync(...)`, discard the result if the token moved. Without it an in-flight worker result
  from the old mode can land after a mode switch and overwrite the new render.

### 3d. Silent semantic defects — auto-merge clean, break at runtime

All five are consequences of the compact payload and **disappear entirely if §2 is adopted.**

| # | Where | Problem |
|---|---|---|
| **S1** | `server_common.py::_compact_grid_arrays` | Emits only `rx` + `cinr_db`; every PFD field dropped. |
| **S2** | `coverage-viewer.js` compact expansion | Rebuilds `{lat, lon, rx, cinr_db}` only — same omission client-side. |
| **S3** | `coverage-viewer.js` `_baseLatLonGrid` | Assumes every timestep shares timestep 0's geometry — false, see §5. |
| **S6** | compact expansion *(review finding, P2)* | Also drops `sat_id`, `cn_db`, `elevation_deg`, `distance_km`, digital-link metrics, losses and PFD detail — **all consumed by the click-info panel**. So even in Rx/CINR mode, clicking any point on a timestep > 0 shows incomplete data. Independent of display mode. |
| **S10** | `server_common.py::_compact_grid_arrays` *(rev 7)* | Reads `rx` **before** `rssi`, inverting main's precedence (`rssi → rx → rx_dbm` at `heatmap-generator.js:287`, `coverage-viewer.js:417`/`:596`). Any point carrying both keys renders a **different Rx value** on the compact path than on the full path. Fix is §4e. |

**S6 is a known deviation from the branch's own design.** `CesiumRenderingSlowness.md` Fix 4 (L341-350)
specified a compact payload carrying `sat_id` indices plus a `sat_table`, precisely so per-point
identity survived. The shipped `_compact_grid_arrays` emits only `rx` + `cinr_db` — a subset of its own
spec. The gap is not an oversight the merge introduces; it is unfinished work being merged.

It also reaches further than rendering. Fix 8 (click binary search) landed at
`coverage-viewer.js:466-502`, and `grid2D_points = grid` (L356) means the click handler indexes
**directly into the compact-expanded grid** via `grid2D_points[latIdx * lonSteps + lonIdx]`. So clicks
depend on the same dense row-major geometry as S3 — the §5 geometry-identity guard must cover the
click path, not just the heatmap.

The client requests `?compact=1` unconditionally for every `idx > 0`, so S1/S2 blank out PFD from
timestep 1 onward while timestep 0 renders fine — easy to misread as a physics bug.

### 3d-bis. S8 — the "LRU" cache is not an LRU; backward scrubbing still breaks *(review finding, P1)*

`maybePruneCache()` (`coverage-viewer.js:590-598`) sorts cache keys by **index number**, not access
time, and evicts the lowest non-zero indices:

```js
const keys = Object.keys(timestepCache).map(Number).sort((a, b) => a - b);
const evictable = keys.filter(k => k !== 0);
const toRemove = evictable.slice(0, keys.length - MAX_CACHED_TIMESTEPS);
```

Once the cache has filled around later timesteps, scrubbing **backwards** is self-defeating. With the
cap at 25 and the cache holding `{0, 176…200}`, fetching index 5 inserts it (L643), calls
`maybePruneCache()` immediately (L644), and index 5 — now the lowest non-zero key — is the first thing
evicted. `fetchAndCacheTimestep` then hits `return timestepCache[idx]` (L666) and **returns `undefined`
for a timestep it just successfully fetched**. `fetchAndDisplayTimestep` sees no `ts.grid`, renders
nothing, and does not advance `lastDisplayedIndex`, so the next tick refetches and evicts again —
a stall that persists for as long as you stay at that index.

This is the general form of the bug `936e828` ("Fix slider scrub broken on long sessions") claimed to
fix. That commit special-cased index 0 only, which hides the symptom at the one index most likely to be
tested and leaves every other backward scrub broken. **The branch's own fix is incomplete.**

Fix: implement real access-order eviction (track last-touch per index), or exclude the
requested/displayed window from eviction. Either way the invariant must be *"never evict what was just
asked for."* Gate G3.

### 3d-ter. S9 — click binary search reconstructs axes by even division *(review finding, P2)*

`buildGrid2DArrays()` (`coverage-viewer.js:363-372`) rebuilds the lat/lon axes the click handler
binary-searches by **evenly dividing the bounds**:

```js
const latStep = (currentBounds.north - currentBounds.south) / (latSteps - 1 || 1);
grid2D_lat[i] = currentBounds.south + i * latStep;
```

The engine does not generate coordinates that way. It uses
`np.arange(lat_start, lat_end + step*0.5, step)` (`rf_vectorized.py:318-321`), so the final coordinate
is `lat_start + (latSteps-1)*step`, which need **not** equal the advertised `north`. Whenever the span
is not an exact multiple of the step, the reconstructed axis drifts from the real grid — the error
accumulating toward the north/east edge — and the binary search can select an **adjacent** grid point.
The click panel then reports a neighbouring point's values as if they were the clicked location.

This is **independent of the compact-geometry problem in §5**: it misfires on a perfectly dense,
engine-produced grid. It is also gratuitous — the engine already emits `latStep`/`lonStep` in `bounds`
(`rf_vectorized.py:327-336`) and the client ignores them in favour of recomputing.

**Fix — derive the axes from actual grid coordinates.** *(tightened in rev 5.)* Rev 4 offered
`bounds.latStep`/`bounds.lonStep` "or better, actual grid points" as if equivalent. They are not, and
the `bounds.latStep` route must not be taken:

- **`build_na_grid` emits no `latStep`/`lonStep` at all.** Its `bounds` dict
  (`satellite_planner.py:2089-2096`) carries only `west`/`south`/`east`/`north`/`latSteps`/`lonSteps`.
  On a satellite-less timestep the fields simply do not exist, so the fallback silently reverts to
  even division — the exact bug being fixed.
- **Truncated grids contradict their own bounds** (§5), so any axis derived from `bounds` rather than
  from data can describe rows that were never sent.

Require the axes to be built from the grid points' own `lat`/`lon` values, with an explicit safe
fallback when a row is incomplete (fall back to the O(N) nearest-point scan rather than a
reconstructed axis — correct and slow beats fast and wrong on a path that only runs per click).
Gate G9 must verify the **selected point**, not merely that fields are present.

### 3e. S7 — `requestRenderMode: true` *(from CesiumRenderingSlowness.md Fix 10)*

`Optimization` enables `requestRenderMode: true` at `coverage-viewer.js:174`. Cesium then repaints
**only on demand**, and `viewer.scene.requestRender()` appears in exactly three places — all inside the
heatmap-layer functions (L293, L321, L340).

Two exposures:

- **Satellite-only updates.** `updateAllSatellites` (L431) never calls `requestRender()`. At the live
  poll site (L1078-1083) it sits **outside** the grid-changed block that owns the RAF + heatmap update
  (L1063-1076), so a poll that moves satellites without changing the grid has no render trigger of its
  own. L449 mutates `satEntities[id].position` directly with a constant `Cartesian3` — whether Cesium
  auto-requests a render for that is version-dependent and a documented gray area, so this must be
  **tested, not reasoned about**.
- **Everything `main` added since.** PFD heatmap/legend and TLE import were written against
  always-on rendering and never call `requestRender()`. Any scene mutation they perform outside the
  three patched functions is a candidate for a silently missing repaint.

This is not a merge conflict — it auto-merges — but it changes a global rendering invariant that all
of main's newer code was written without. Gate G11.

### 3f. DECIDED? — `HEATMAP_SUPERSAMPLE` 4 → 2 *(from CesiumRenderingSlowness.md Fix 9)*

`Optimization` introduces `const HEATMAP_SUPERSAMPLE = 2` (`coverage-viewer.js:14`), replacing main's
hardcoded `4`. Rev 1 and rev 2 said "take Optimization's `HEATMAP_SUPERSAMPLE`" in T1 without noting
that **this halves the supersample factor and quarters canvas pixel count** — a deliberate
sharpness-for-speed trade from the design doc, not a mechanical rename.

It is the single cheapest win in the whole branch (4× fewer loop iterations, one line) and the doc
argues the difference is imperceptible at normal zoom, visible only when zoomed far in. But it is a
**visual quality change that would otherwise arrive silently through a conflict resolution** — same
class as the `config_ui.py` limits. Flagging for an explicit call; default to adopting `2`.

### 3g. DECIDED — `config_ui.py`: adopt Optimization's raised limits

**Decision (2026-08-03): keep Optimization's values** — `MAX_GRID_POINTS` 100,000, `MAX_TIMESTEPS`
10,000, `MAX_TOTAL_ROWS` 100,000,000. No merge action needed; `config_ui.py` is touched only on the
Optimization side, so git takes these automatically.

Two consequences:

1. **Gate G8 must run at `MAX_GRID_POINTS=100,000`.** That constant feeds `build_na_grid`'s step
   derivation (`sqrt(area_deg2 / MAX_GRID_POINTS)`, satellite_planner.py:2080), so raising it 5×
   changes N/A-timestep geometry — the path §5 runs through.
2. **`MAX_TOTAL_ROWS` no longer binds before RAM does.** It is validated as a *CSV size* estimate
   (L2418-2424) but is also the only thing transitively bounding `us.precomputed_timesteps`, which
   holds the **full unslimmed** grid per timestep in per-user memory (`_slim_grid` runs at serve time).
   At 100M a run can pass validation and then OOM mid-computation, replacing a clean "Reduce grid size
   or duration" `ValueError` with a crash. All three are `os.environ.get` defaults — set
   `MAX_TOTAL_ROWS` per-host to match available RAM.

   > ⚠️ **Promoted to a pre-merge checklist item in rev 4** *(review finding, P2)*. Rev 2 filed this as
   > a later follow-up. There is no fully automatic deploy — no watchtower or auto-pull exists in the
   > repo, and CI only publishes `ghcr.io/netsimastra/astra-ui-app:latest` on `main`. **But there is a
   > one-click path:** `manage/manage_server.py` exposes a **"Pull Latest"** action that runs
   > `git pull origin <branch>` across all repos (engines first, UI last) and restarts services
   > (`manage_server.py:9, 140, 711`). A routine operator click would ship the 100M default to
   > production, and the operator gets no signal that an env override is now required.
   >
   > **Before merging:** either record and apply the host's `MAX_TOTAL_ROWS` override, or keep main's
   > safer code default and raise it per-host instead. Do not merge the raised default with an unset
   > host.

---

## 4. What landing compact *now* would require

Only relevant if you reject §2. All of these are mandatory together.

- **4a. Cache invalidation on mode change** *(review finding, P1)*. `timestepCache` is keyed by index
  alone and `fetchAndCacheTimestep` returns any hit without a mode check
  (`coverage-viewer.js:603-607`). The sliding-window prefetcher fills the cache under the *current*
  mode, and main's mode-change handler only calls `updateHeatmapLayer(currentGrid, currentBounds)` —
  it never refetches. So a display-mode guard on the *request* is not sufficient: entries cached
  during Rx playback are served back after switching to PFD and stay blank. Either key the cache by
  payload capability, or drop compact entries **and cancel/ignore in-flight `pendingFetches`** on mode
  change.
- **4b. Full field coverage** — extend `_compact_grid_arrays` and the client expansion to every
  time-varying `_BROWSER_GRID_FIELDS` entry, or fetch click-panel detail on demand for the clicked
  point only, or explicitly accept and document the S6 regression.
- **4c. Geometry identity, not just shape** *(review finding, P2)* — see §5.
- **4d. Keep the compact contract and `_BROWSER_GRID_FIELDS` in sync** — there is currently nothing
  preventing the next added field from silently repeating S1. A test asserting the two agree would
  close the class of bug rather than this instance.
- **4e. Fix S10 — the Rx alias precedence inversion** *(added rev 8)*. `_compact_grid_arrays` reads
  `rx` before `rssi`, while every client site prefers `rssi` (§9.3). Any point carrying both keys
  renders a **different value** on the compact path than on the full path. Align the helper to
  `rssi → rx → rx_dbm`, skipping `null` as well as absent, and add a test comparing compact and full
  output for a point with both keys populated and differing.

---

## 5. Grid density — verified, with one real exception

**The row-major assumption holds for the engine path.** `astra-radio-engine/rf_vectorized.py:318-321`
builds coordinates with `np.meshgrid(lon_1d, lat_1d)` + C-order `.ravel()`, so
`index == latIdx * lonSteps + lonIdx` exactly, and `bounds.latSteps`/`lonSteps` are `len()` of those
same arrays (L327-336) — `latSteps * lonSteps == len(points)` by construction. The emit loops do not
sort, filter or `continue`; masked points are kept with `-999` sentinels. `_slim_grid` preserves order
and length. **T3/T3b's fast indexing is safe for any single engine-produced timestep.**

### The exception: `build_na_grid` (satellite_planner.py:2050-2125)

When a timestep has no visible satellites, astra-ui-app synthesises the grid locally
(`satellite_planner.py:2461-2470`) rather than calling the engine. These timesteps are **interleaved
with normal ones in the same run**, and:

- **Different geometry.** `build_na_grid` uses `int((lat_end - lat_start) / (step_km * lat_km_to_deg)) + 1`
  (L2072-2073); the engine uses `np.arange(start, stop + step*0.5, step)`. These can differ by a cell,
  giving a different `latSteps`/`lonSteps` and point count.
- **Mid-row truncation.** `if len(points) >= MAX_GRID_POINTS: return points, bounds` (L2122-2123) can
  cut mid-row while `bounds` (built at L2089-2096, before the loop) still advertises full dimensions.
  The auto-adjust above (L2077-2087) never re-checks `new_total <= MAX_GRID_POINTS`.
- **Empty case.** No satellites at all → `([], {})`: empty grid *and* empty bounds, so
  `bounds.latSteps` is absent rather than zero.

### Why this breaks S3

The compact design seeds `_baseLatLonGrid` once from timestep 0 and reuses it positionally forever:

```js
data.grid = _baseLatLonGrid.map((pt, i) => {
    const expanded = { lat: pt.lat, lon: pt.lon, rx: rxArr[i] };
```

A satellite-less timestep mid-run misaligns lat/lon against the sample array. Worst case is timestep 0
itself being satellite-less — then every later timestep is misaligned. This is a **pre-existing defect
in the branch**, not one the merge creates, but it ships with the merge.

**Guard — and it must be geometry identity, not shape** *(review finding, P2)*. Rev 1 proposed
`grid.length === bounds.latSteps * bounds.lonSteps` plus an array-length match. That is necessary but
**not sufficient**: two grids can share dimensions and still sit at different coordinates or step
sizes, which is precisely what `build_na_grid`'s independent `step_km` can produce.

The server must emit a **geometry token** hashed from the ordered actual coordinates plus the point
count (never recomputed from `bounds` — §9.3), and the client merges positionally only against the
geometry that token identifies.

> **Do not implement this as "compare against timestep 0, else refetch full"** *(rev 9)*. That is the
> shape §9 originally took and it collapses in this very scenario: if timestep 0 is satellite-less,
> its geometry differs from every engine timestep and *every* one falls back to a full grid. Keep a
> **token → geometry map** and fetch an unseen geometry (~0.01 MB) instead. Full fallback is for a
> failed geometry fetch, not for ordinary variation. Same rule for compact if it lands and for §9.

### Follow-on ticket

`build_na_grid`'s mid-row truncation produces a grid that contradicts its own `bounds`. Latent,
independent of this merge, worth its own ticket.

---

## 6. CI will not catch any of this

`.github/workflows/ci.yml` runs `pytest tests/ --ignore=tests/e2e --ignore=tests/integration`.

- Every item above is in **JavaScript or the rendering path**. There are **no JS tests** in this repo.
- `tests/e2e/test_timestep_endpoint.py` — the one suite exercising `/timestep/` — is **excluded from
  CI** and needs a live server plus Playwright.

**A green CI badge on this PR carries close to zero signal.** The manual gates are the gate.

---

## 7. Verification gates

Automated (necessary, far from sufficient):

- [ ] `python -m pytest tests/ --ignore=tests/e2e --ignore=tests/integration -v` — matches CI
- [ ] `python -m pytest tests/e2e/test_timestep_endpoint.py -v` — **not run by CI; run by hand**

### Manual — playback gates

⚠️ *Corrected from rev 1 (review finding, P2).* Rev 1 said "for each of `rx`, `cinr`, `pfd`,
`pfd_margin`, scrub the slider." **CINR is not reachable from playback.** The CINR toggle exists only
inside `if (isMultibeam)` (coverage-viewer.js:726-799), and the playback branch (L809) is in a
mutually exclusive `else if`. Multibeam is a static single-snapshot path that never calls
`generateAsync()`. Running these gates "in CINR mode" is not possible — do not report it as passed.

**Playback modes to test: `rx`, `pfd`, `pfd_margin`.**

- [ ] **G1.** Scrub the full timeline in each playback mode. *Watch PFD at timestep > 0 — S1/S2 blank
      it, and S4 renders Rx power under a PFD legend.*
- [ ] **G2.** Scrub backwards and jump randomly — exercises the prefetcher and LRU eviction.
- [ ] **G3.** **(rewritten for S8.)** Run well past `MAX_CACHED_TIMESTEPS` (≥20, more on a
      high-memory device) so eviction fires, then scrub back to an **arbitrary old non-zero** timestep
      — e.g. index 5 while the cache sits around 200. It must render and *stay* rendered. Scrubbing
      back to index 0 is **not** sufficient: `936e828` special-cases 0, so testing only 0 passes a
      broken cache. Confirm no refetch/evict loop (watch the `ANIM_DEBUG` fetch counter for the same
      index climbing).
- [ ] **G4.** Confirm missing/masked samples render as **no coverage** (grey), not a plausible colour —
      the T3/T3b `-999` rule. Exercise **all four** no-data inputs: `null`, **absent key**, `NaN`, and
      `-999`. The `null` case is the one that matters most: `Float32Array` coerces it to `0`, which
      passes the worker's `!isNaN(q) && q > -900` validity check. (Same vectors gate §9's column
      decode — see §9.3.)
- [ ] **G4b.** **Null alias, valid sibling** *(added rev 8)*. A point with **`rssi: null, rx: -108`**
      must render **−108 dBm**, not grey and not mid-scale. This is the alias-fallback half of T3/T3b
      and it fails *differently* from G4: the data is present and valid, merely under the second
      alias. Test in both loops — sync (`generate`) and worker (`generateAsync`) — since only the
      worker path exhibits the `Float32Array` null→0 coercion.
- [ ] **G5.** A live/TLE-import run carrying a `run_id`, exercised through `/timestep/` — T2 cover.
- [ ] **G6.** Switch display mode *mid-playback* and confirm the heat map changes metric immediately
      and correctly — covers S4's generation token and, if compact was kept, 4a's cache staleness.
- [ ] **G7.** ⚠️ **Blocked until instrumentation exists (review finding, P2).** The proposed check —
      "look for `[HeatmapGenerator]` console timings" — **proves the opposite** of what it claims. That
      message is logged only by the synchronous `generate()` (`heatmap-generator.js`, end of
      `generate`); the worker success path in `generateAsync()` returns `this.canvas` with **no log at
      all**. Seeing the timing line means the worker did *not* run. Add explicit worker
      start/success instrumentation (or another observable signal — a counter in `debugMetrics`, a
      `performance.mark`) **before** using G7 as a gate. Only then: confirm the worker is engaged for
      `rx` and that `pfd`/`pfd_margin` take the sync path without errors.
- [ ] **G8.** **Satellite-less timestep (§5 / S3).** Build a run where at least one timestep has no
      visible satellites so `build_na_grid` fires mid-run; scrub across it and confirm the map stays
      spatially aligned. Repeat with **timestep 0 itself** satellite-less. Run at
      `MAX_GRID_POINTS=100,000` (§3g).
- [ ] **G9.** **Click-info panel — presence *and* correctness** *(review findings, P2)*.
      (a) **S6:** click points on timestep 0 **and** on a later timestep; confirm `sat_id`, C/N,
      elevation, distance, losses and PFD detail are all present and equivalent. Fails in Rx mode too,
      not just PFD.
      (b) **S9:** verify the **selected point is the right one**, not merely that fields are
      populated — click a point with a distinctive value near the **north/east edge** (where the
      even-division axis error is largest) and confirm the reported `lat`/`lon` match the clicked
      location. Field presence alone cannot detect an off-by-one neighbour.

- [ ] **G11.** **`requestRenderMode` (§3e / S7).** With `requestRenderMode: true`, confirm the scene
      repaints for every mutation, not just heatmap swaps: (a) **live mode** — satellites move on poll
      while the grid is unchanged (L1078-1083 has no `requestRender()`); (b) **TLE import** — imported
      entities appear without needing a camera nudge; (c) **PFD legend/mode switch**; (d) camera-idle
      scrub. A frozen or stale scene that unfreezes when you drag the camera is the signature failure.

### Static (separate from playback)

- [ ] **G10.** Multibeam CINR snapshot renders correctly — covers T1's `cinr` branch and
      `generateTessellation`. Static path only; no scrubbing.

---

## 8. Recommended sequence

```
1. Delete the three stale Optimization branches (astra-shared,
   astra-radio-engine, astra-constellation-engine).
2. Merge in astra-ui-app on an integration branch:
     - T1  (updateHeatmapLayer full mode chain)
     - T2  (keep run_id)
     - T3  + T3b (null/NaN guard + -999 in BOTH extraction loops)
     - S4  (playback mode chain, workerOpts=null for PFD, generation token)
     - S7  (audit requestRender() coverage for satellite-only updates
            and for main's PFD/TLE paths)
     - S8  (real access-order eviction; never evict what was just asked for)
     - S9  (build click axes from ACTUAL grid coordinates; the
            bounds.latStep/lonStep route is rejected — build_na_grid
            emits neither. Fall back to the O(N) scan on short rows.)
     - Defer compact per §2: never request compact=1, drop _baseLatLonGrid,
       and DELETE the server want_compact branch + _compact_grid_arrays.
       Leaving it "unreachable" does not work — it is reachable by any
       authenticated caller.
   Decide §3f (HEATMAP_SUPERSAMPLE 4->2) explicitly; default adopt 2.
   config_ui.py needs no action — Optimization's limits are adopted.
2b. PRE-MERGE: record/apply the host MAX_TOTAL_ROWS override (§3g), or
   keep main's safer default. "Pull Latest" in manage_server.py is a
   one-click deploy.
2c. PRE-MERGE: add worker instrumentation, else G7 cannot be evaluated.
3. Run gates G1-G11 by hand. CI is not the gate here.
   G1 (PFD in playback), G4 (null metric) and G11 (requestRenderMode)
   catch silent wrong-output failures; G3 (backward scrub to an
   arbitrary old index) catches S8.
4. PR -> main.
5. Schedule §9 Phase 1 as its own PR — the payload problem is real
   (~2.06 GB gzipped per 120-step run today) and deferral is not a fix.
6. Follow-ups: build_na_grid truncation (§5); MAX_TOTAL_ROWS
   per-host (§3g); §9 Phase 2 only if Phase 1 still hurts.
```

If §2 is rejected and compact lands now, insert **S1, S2, S3, S6 and S10** plus all of §4 (including
**4e**) at step 2, and add G9 and the compact half of G6 to the blocking set.

---

## 9. ⭐ Payload redesign — supersedes `CesiumRenderingSlowness.md` Fix 4

> **Predecessor:** [`CesiumRenderingSlowness.md`](../CesiumRenderingSlowness.md) §"Fix 4 – Slim
> per-timestep payload" (P1). That fix is what `Optimization` shipped as the compact payload; §3d/§4
> document why it fails. This section replaces it. It also completes **Fix 7 step 3** ("after Fix 4,
> `grid` becomes a `Float32Array` of RF values directly") and preserves the intent of Fix 4 step 1's
> `sat_table` idea, which the shipped code dropped.

### 9.1 Measurements

> **Reproduce:** `python scripts/payload_bench.py` (added rev 5). It imports `_BROWSER_GRID_FIELDS`
> from `server_common` so the field set cannot drift from the real contract. `--points` and
> `--timesteps` are configurable.

Benchmarked at ~100k points on **spatially smooth** synthetic RF (real coverage data is smooth; random
data understates every compression figure). Gzip is already active — `Compress(APP)` at
`satellite_planner.py:275`, `COMPRESS_MIN_SIZE=500` — so the predecessor doc's 8–12 MB and ~1 GB
figures are *uncompressed*. All numbers below are gzipped wire size, `_BROWSER_GRID_FIELDS` = **38
fields** (36 varying + `lat`/`lon`).

**Run totals include the timestep-0 bootstrap** *(corrected in rev 5 — rev 3/4 omitted it)*. Every
format that sends only values needs the geometry first. Two bootstrap options:

Modelled with a realistic **12% no-data** share (points with no serving satellite), so the
missing-value encoding above is exercised rather than assumed.

| Bootstrap | Gzipped | Carries t0 values? |
|---|---|---|
| Full `_slim_grid` at t0 (today) | 17.16 MB | **Yes** — covers one timestep; what Optimization's compact depends on |
| **Geometry-only** (`lat`/`lon` + token + count) | **0.01 MB** | **No** — a 120-step run needs geometry **plus 120** column responses |

*(Run totals account for that difference — corrected rev 6; rev 5 charged every format `steps-1`
responses, undercounting the geometry-only rows by one column, ~0.4 MB.)*

| Format | Per step | Bootstrap | **120-step run** | vs today | @ 5 Mbps |
|---|---|---|---|---|---|
| Current (`_slim_grid`, 38 fields/pt) | 17.16 MB | — | 2060 MB | 1.0× | ~58 min |
| Columnar, **all** varying fields | 12.60 MB | 0.01 MB | 1512 MB | 1.4× | ~42 min |
| Columnar + int16/base64, **all** fields | 5.30 MB | 0.01 MB | 636 MB | 3.2× | ~18 min |
| Optimization's compact (rx + cinr) | 0.78 MB | 17.16 MB | 110 MB | 18.6× | ~3 min |
| **§9 Phase 1 — 1 column + metadata, JSON** | **0.39 MB** | **0.01 MB** | **46.7 MB** | **44.1×** | **~78 s** |
| **§9 Phase 2 — 1 column + metadata, int16** | **0.16 MB** | **0.01 MB** | **18.9 MB** | **108.9×** | **~32 s** |

The **all-fields int16 row is a decodable wire format**, not a size experiment *(fixed rev 7)*: it
carries 36 per-column `{dtype, scale, nodata}` descriptors and 5 dictionary tables for the string
columns, and three fields (`data_rate_bps`, `symbol_rate_baud`, `pfd_ref_bw_hz`) take the `float32`
fallback because they overflow int16. Rev 6's version omitted descriptors and tables and applied one
global scale, so its 4.78 MB was not a payload anything could decode.

Two things the bootstrap correction reveals:

- **Optimization's compact is 18.6×, not 20.8×** — it *requires* the full 17 MB t0 grid, because
  `_baseLatLonGrid` is seeded from it. The bootstrap is load-bearing for that design, not incidental.
- **§9 is unaffected**, because a geometry-only bootstrap costs 0.01 MB. Phase 1 lands at 46.7 MB
  rather than the ~63 MB it would cost if it kept today's full-grid bootstrap. **Specifying the
  geometry-only bootstrap is therefore part of the design, not an optimisation** — see §9.3.
- The per-step figures carry the **complete** playback contract (time, bounds, satellites, token,
  nodata), not a bare column, and the difference is under 1%. **The metadata is free.**

### 9.2 The finding that drives the design

**Columnar encoding is not the lever.** The intuition that removing 100,000 repetitions of the key
names would dominate is wrong once gzip is in the picture — gzip already collapses repeated keys
almost perfectly, so field-complete columnar buys only **1.4×**. Even binary-encoding every field
reaches just 3.2×.

There is no encoding clever enough to keep all 38 fields and reach a good number. **The win comes from
not sending data.** Optimization's 18.6× is entirely "drop 36 of 38 fields" — which is precisely why
it broke PFD (S1/S2) and the click panel (S6). The lesson is not "compact was too aggressive"; it is
that it dropped fields *implicitly* instead of *by request*.

### 9.3 Design: split the endpoint by consumer

The two consumers want opposite shapes, and one endpoint serves neither well:

- **Rendering** needs **one field, for every point** — whichever metric is selected. Not two. One.
- **The click panel** needs **all 38 fields, for one point**.

```
GET /geometry/<token>?run_id=<rid>                 -> lat/lon for that token  (~0.01 MB)
GET /timestep/<idx>?field=<metric>&run_id=<rid>    -> one column + metadata   (~0.42 MB)
GET /timestep/<idx>/point/<i>?run_id=<rid>         -> full 38-field record    (~1 KB)
```

> ⚠️ **Geometry is fetched *by token*, not "once from timestep 0"** *(corrected rev 8, P1)*.
> Rev 5–7 specified a single `/timestep/0/geometry` bootstrap with a **full-grid fallback** whenever a
> later token differed. That turns §5's correctness guard into a **bandwidth cliff**: if timestep 0 is
> satellite-less, its `build_na_grid` geometry differs from every engine-produced timestep, so *every
> normal timestep* would fall back to a 17 MB full grid — **worse than doing nothing**, and it fires
> in exactly the S3 worst case the guard exists to catch.
>
> Instead: the client keeps a **map of token → geometry** and fetches any unseen token on demand.
> A run mixing engine and N/A geometries costs one extra **~0.01 MB** fetch per distinct geometry —
> typically two for a whole run — instead of 120 full grids. Full-grid fallback is then reserved for
> genuine errors (missing token, empty `bounds`), not for normal geometry variation.

**Complete Phase 1 response contract** *(added rev 5 — rev 3/4 showed only the values array, which if
implemented literally would update the heatmap while satellite entities froze and TLE restore broke)*:

```jsonc
{
  "format": "column",
  "index": 7,
  "field": "pfd_dbw_m2",          // echoed back — the client asserts it matches what it asked for
  "geometry_token": "sha256:…",   // selects the cached geometry; fetch /geometry/<token> if unseen
  "point_count": 99856,           // MUST equal values.length — see the length invariant below
  "time_iso": "2026-01-01T12:00:07Z",   // required: playback clock
  "bounds": { "west":…, "south":…, "east":…, "north":…,
              "latSteps":…, "lonSteps":…, "latStep":…, "lonStep":… },
  "satellites": [ { "id":…, "lat":…, "lon":…, "alt_km":… }, … ],  // required: entity positions
  "nodata": null,                 // Phase 1: null. Phase 2: -32768 (int16 reserved)
  "values": [ -131.4, null, … ]   // Phase 2: base64 int16 + "dtype"/"scale"
}
```

#### Column-length invariant — validate before caching or rendering *(added rev 9)*

The geometry carries a point count; nothing so far *required* the column to agree with it. Check both,
before the response enters the cache or reaches the worker:

1. **`values.length === geometry.point_count`** for the token in hand. Mismatch ⇒ reject the response
   and refetch; never render a column against a geometry of a different size.
2. **`point_count === bounds.latSteps × bounds.lonSteps`** before taking the rectangular
   positional fast path. If it does not hold, the grid is **truncated or sparse** — take the safe
   incomplete-grid path (coordinate lookup) instead.

Check 2 is the direct guard for the truncation class in §5: `build_na_grid` can return a mid-row
`MAX_GRID_POINTS` cut while its `bounds` still advertise full dimensions, so agreeing dimensions are
an assertion to test, not a fact to assume.

#### Missing-value encoding — mandatory, not an edge case *(added rev 6)*

Rev 5 left this undefined, which silently recreates **T3b**. It is not rare: ~12% of points in a
typical scene have no serving satellite, and named metrics arrive as `null` (`_slim_grid` keeps the key
with a null value), as an **absent key** (`build_na_grid` omits them entirely), or as the `-999`
sentinel.

| Phase | No-data on the wire | Client decode |
|---|---|---|
| **1** (JSON) | `null` | → **`NaN`**, never `0`. `new Float32Array(json)` maps `null`→`0`, which the worker's `!isNaN(q) && q > -900` check passes — a confident mid-scale colour for a point with no data. Convert explicitly. |
| **2** (int16) | `-32768`, **reserved** — never a real value | → `NaN` |

**The int16 rule, stated once** *(rev 7 — rev 6 said "clamp to ±32767" in this table and "raise, never
clamp" in the text; the clamp wording was wrong)*:

1. `-32768` is **reserved** for no-data. Never emitted for a real measurement.
2. Valid encoded values occupy **`[-32767, +32767]`**.
3. A value that does not fit that range after scaling is an **error, not a clamp** — the encoder
   raises, and the column falls back to `float32`. **Clamping is never correct**, because it maps an
   out-of-range value onto a legitimate-looking one.

**`-999 × 100 = -99900` overflows int16.** Clamping it (as a naive encoder does) yields `-32768`, which
decodes to **`-327.68 dBm` — a plausible reading, not a sentinel.** The encoder must map `null` /
`NaN` / `-999` to the reserved value and **raise on any other overflow** rather than clamp; a field
whose range does not fit needs its own scale or a `float32` column.

Test vectors for all four inputs — `null`, missing key, `NaN`, `-999` — are required; they must all
render as no-data (grey), matching gate **G4**.

#### Point-detail response — needs the same staleness guard *(added rev 7)*

Rev 5/6 defined only the column contract, leaving `/timestep/<idx>/point/<i>` unspecified. Because it
is asynchronous and playback keeps advancing, a click issued at timestep 7 can resolve **after** the
display has moved to timestep 8, populating the panel with the wrong timestep's values — the same
class of race as S4's worker result, and just as silent.

```jsonc
{
  "index": 7,                     // echoed — the timestep this record belongs to
  "point_index": 41235,           // echoed — the grid slot requested
  "geometry_token": "sha256:…",   // echoed — the geometry it was resolved against
  "lat": 12.53, "lon": 77.61,     // for S9: assert against the clicked location
  "values": { …all 38 fields… }
}
```

The client **discards the response unless `index`, `point_index` and `geometry_token` all still match
the currently displayed generation.** Same discipline as S4's render-generation token: an in-flight
result that arrives after its context has changed must be dropped, never displayed. Returning `lat`
and `lon` also lets gate G9(b) verify the selected point rather than trusting the index arithmetic.

#### `rx` is an alias set, not a field *(added rev 6)*

The render path treats `rssi`, `rx`, `rx_dbm` as interchangeable
(`pt.rssi ?? pt.rx ?? pt.rx_dbm`), and which one is populated varies with the producer — replay and
legacy runs differ. Allowlisting all three does not tell the client which exists, so `field=rx` could
return a **mostly-null column** that renders as an empty map with no error.

Resolve server-side: **`field=rx` is canonical and coalesces `rssi → rx → rx_dbm` per point.** The
aliases are not separately requestable. If the coalesce yields no data for a point, that is genuine
no-data and encodes as above — never a null column standing in for "wrong alias requested."

> ⚠️ **Precedence corrected in rev 7 — and it exposes S10.** Rev 6 specified `rx → rssi → rx_dbm`,
> which does **not** match main. Every client site prefers **`rssi` first**:
> `heatmap-generator.js:287`, `coverage-viewer.js:417` (click) and `:596` (info panel). Getting this
> backwards silently changes the displayed value wherever both keys exist and differ.
>
> **S10 (new, P2): `Optimization`'s own `_compact_grid_arrays` already inverts main's precedence** —
> it reads `pt.get("rx")` first, then `rssi`, then `rx_dbm`. So the shipped compact payload renders a
> *different Rx value* than the full path for any point carrying both keys. Another silent
> wrong-value defect in the same family as S1/S2/S4, independent of §9. Deferring compact (§2) avoids
> it; landing compact requires fixing it.
>
> The two also differ on **nulls**: the client tests `!== undefined`, so a `null` `rssi` is *used*
> (then coerced to `0` in a `Float32Array` — T3b again), whereas the server tests `is None` and falls
> through. The canonical coalesce must skip `null` **and** `undefined`, matching neither implementation
> exactly. Test a point with `rssi: null, rx: -108`.

#### Geometry token — hash the coordinates, not the bounds *(tightened rev 6)*

"Hash of the grid definition" was ambiguous enough to be implemented from `bounds`, which is **exactly
the insufficient check §5 rejects** — `build_na_grid` can produce matching bounds with different
coordinates, and truncated grids contradict their own bounds.

Define it as a hash over the **ordered actual coordinates plus the point count**, using a canonical
server-side byte encoding (e.g. `sha256` of `struct.pack('<Q', n)` followed by little-endian
`float64` `lat`/`lon` pairs in grid order). It must be computed from the same array the values are
derived from — never recomputed from `bounds`/`latSteps`/`lonSteps`.

Non-negotiable elements, each tied to a defect this plan already records:

| Element | Why it must be in the contract |
|---|---|
| `time_iso` | Playback clock. Omit it and the timeline desyncs from the heatmap. |
| `satellites` | `updateAllSatellites` is driven per timestep (`coverage-viewer.js:872`). **Omit it and the heatmap animates while satellites sit still.** |
| `bounds` (incl. `latStep`/`lonStep`) | Layer rectangle + axis construction. Note S9: the client must still build click axes from real coordinates, not from these. |
| `run_id` on **every** request | `main`'s `/timestep/` calls `_restore_new_live_run_from_request`; without it the whole user state fails to restore (T2). |
| `field` echoed | Lets the client assert it received the metric it asked for — makes S1/S2 detectable rather than silent. |
| `geometry_token` | The S3 guard. Positional merge only when it matches. |
| Auth | All three routes stay `@login_required`, same as `/timestep/` today. |

This is **smaller than the shipped compact** (one column, not two) while being strictly more correct:

| Defect | How the design removes it |
|---|---|
| **S1 / S2** (PFD dropped) | You request the metric you are displaying. A field you named explicitly cannot be silently omitted. |
| **S6** (click panel gutted) | Click fetches the complete record on demand; playback never carries it. |
| **Cache staleness** (§4a) | Cache key becomes `(index, field)`. A mode switch cannot serve the wrong column. |
| **S3** (geometry misalignment) | Server emits a **geometry token** (hash of the ordered coordinates + point count). Merge positionally against the **cached geometry for that token**; fetch `/geometry/<token>` if unseen (~0.01 MB). Full-grid fallback only if that fetch fails — never for ordinary geometry variation. |
| **Contract rot** (§4d) | No hardcoded *payload* field list to fall behind `_BROWSER_GRID_FIELDS`. But see the allowlist below — `field=` is untrusted input and does need validation. |

**`field=` requires an explicit allowlist** *(added rev 5)*. Rev 3/4 claimed there was "nothing to keep
in sync," which overlooked input validation. `field=` is a caller-controlled string selecting a
server-side key; unvalidated it would let any authenticated caller pull **CSV-only or internal fields**
that `_BROWSER_GRID_FIELDS` deliberately withholds, or request a string column
(`sat_id`, `modulation`, `serving_beam`) the renderer cannot consume.

Accept only **canonical numeric metrics the heatmap can actually render** — four:

```
rx  (coalesces rssi -> rx -> rx_dbm),  cinr_db,  pfd_dbw_m2,  pfd_margin_db
```

Everything else — the other 30 fields in `_BROWSER_GRID_FIELDS`, the raw `rssi`/`rx_dbm` aliases, and
anything outside the set — returns **400**, never an empty column or a silent fallback to `rx`.
`scripts/payload_bench.py` prints both lists so the allowlist and the field contract can be diffed. A
test asserting `RENDERABLE ⊆ _BROWSER_GRID_FIELDS` keeps them honest.

**The underlying principle.** The shipped compact was *implicitly* "rx + cinr_db, on timestep 0's
geometry", with nothing in the payload recording either fact — which is exactly why both failures were
silent. Make the format state **what it carries** and **which geometry it applies to**, and both
failure classes become structurally impossible rather than merely unlikely.

### 9.4 Secondary benefits

- **Prefetch cost drops ~40×**, so the sliding-window prefetcher and the dynamic LRU cap (`2d1bad0`)
  hold far more timesteps in the same heap — addressing the ~800 MB heap in the predecessor doc's
  Issue 5.
- **Client heap improves sharply** — the browser holds one `Float32Array` per cached timestep instead
  of ~100k objects, which is what makes S8's cache cap generous rather than tight.

> ⚠️ **Correction (rev 5).** Rev 3/4 claimed this also improved **server** memory and addressed the
> §3g `MAX_TOTAL_ROWS` concern. **That was wrong.** `us.precomputed_timesteps` still holds every full,
> unslimmed grid in per-user process memory; `_slim_grid` and any new encoding run at *serve* time, so
> changing the response format alters bandwidth and client heap only. **§3g is untouched by §9** and
> still needs the host-level `MAX_TOTAL_ROWS` override. Server memory improves only if timestep
> *storage* is redesigned — a separate piece of work (stream to disk, store columnar arrays instead of
> dicts, or evict server-side), explicitly out of scope here.
- **Eliminates the per-point object scan.** The column can be stored directly as a `Float32Array` and
  handed to `heatmap-worker.js` without walking 100k dicts to extract one field. This is Fix 7 step 3,
  finally reachable.

  > ⚠️ **Corrected in rev 6.** Rev 3–5 called this "zero-copy to the worker." It is not.
  > `_renderInWorker()` does `const toSend = receivedPowerGrid.slice()` before `postMessage`
  > (`heatmap-generator.js:55`, comment: *"Always clone before transfer — receivedPowerGrid may be a
  > cached typed array"*), and that clone is **necessary**: transferring the cached array would detach
  > it and destroy the main-thread copy. The saving is the removed object scan, not the copy. Genuine
  > zero-copy would need worker-owned caching or a `SharedArrayBuffer` (which carries
  > cross-origin-isolation requirements) — out of scope for §9.

### 9.5 Phasing

**Phase 0 — geometry by token.** `GET /geometry/<token>` returning `lat`/`lon` plus the point count,
replacing today's embedded full-grid t0. **0.01 MB each**, cached client-side in a token → geometry
map and fetched on first sight of any unseen token. A prerequisite, not an optimisation: without it
Phase 1 still pays the 17 MB bootstrap and lands at ~63 MB rather than 46.7 MB. It carries **no
values**, so a 120-step run needs geometry **plus 120** column responses. A run mixing engine and
`build_na_grid` geometries fetches two geometries, not two full grids — see the §9.3 warning.

**Phase 1 — one active column + full playback metadata (§9.3), plain JSON floats.** 44.1×;
2060 MB → **46.7 MB** per 120-step run, **~78 s** at 5 Mbps instead of ~58 min. No binary encoding, no
precision questions — but the **`null` → `NaN` decode is mandatory from day one**, not a Phase 2
concern. Ship Phase 0 + 1 together.

**Phase 2 — int16 + base64.** A further 2.5× (→ **18.9 MB**, **~32 s** at 5 Mbps; 108.9× overall). Deliberately
deferred, because the encoding has two traps:

- **`-32768` reserved as NO-DATA; valid range `[-32767, 32767]`; overflow raises.** `-999 × 100`
  overflows int16, and a clamping encoder maps it to exactly `-32768`, decoding as a plausible
  `-327.68 dBm`. See the three-point rule in §9.3 — **never clamp**.
**Product scope is only the four canonical metrics** *(clarified rev 9)*. `rx`, `cinr_db`,
`pfd_dbw_m2` and `pfd_margin_db` are all dB/dBm scale and fit int16 at 0.01 precision comfortably, so
**production Phase 2 needs no wide-field handling at all** — the endpoint rejects `data_rate_bps` and
friends with a 400 (§9.3). Quantization only ever affects rendering; the click path fetches full
precision.

> Per-column `float32` fallback belongs to the **experimental all-fields row** in §9.1, not to the
> product endpoint. `scripts/payload_bench.py` implements it there because that row encodes all 36
> varying fields, three of which (`data_rate_bps`, `symbol_rate_baud`, `pfd_ref_bw_hz`) overflow
> int16. Rev 7/8 stated this under Phase 2 and blurred the two scopes. The encoder must still
> **raise rather than clamp** on any overflow — that rule is universal, even though the product path
> should never hit it.

Do this only if Phase 1 still hurts on the slowest target link.

### 9.6 Caveats

- Figures come from **synthetic** smooth data. Real ratios will differ; the ordering and
  order-of-magnitude are the load-bearing part, not the exact percentages. Re-measure on a real run
  before committing to Phase 2.
- This is more work than the shipped compact — but comparable to §4's cost to fix that compact
  properly, and it lands somewhere strictly better.
- **Benchmark now lives in the repo**: `scripts/payload_bench.py` *(added rev 5; previously it existed
  only in a session scratchpad, so the ratios were unverifiable)*. It imports `_BROWSER_GRID_FIELDS`
  directly, so it cannot drift from the contract — rev 3/4 quoted "37 fields" against an actual 38.
  The stated ratios are unaffected (the original script did enumerate all 38), but the label was wrong.
  The file is currently **uncommitted**.
- Phase 2's `int16` encoding needs **per-column** scale/dtype: `data_rate_bps`, `symbol_rate_baud`
  and `pfd_ref_bw_hz` overflow int16. Only the four canonical metrics ever cross the wire as columns, and all four are dB-
  or dBm-scale, so Phase 2 is safe for them — but the encoder must reject rather than silently wrap.

