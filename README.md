# astra-ui-app
NetSim Astra UI — Flask web layer, CesiumJS frontend, API adapters

Runs on port **5000**. Delegates radio computations to `astra-radio-engine` (port 8010)
via HTTP. Falls back to in-process computation if the engine is unreachable and the user
does not cancel.

---

## Quick start

```bash
pip install -r requirements.txt
python satellite_planner.py
```

---

## CLI (batch mode)

`cli.py` runs a single analysis from a JSON config file, without the web UI:

```bash
python cli.py run <config.json> [--output-dir DIR] [--set key.path=value] [--mode point|coverage|footprint]
```

A config has three top-level sections: `constellation` (`synthetic`/`live`/`fixed`/`geo`), `rf`,
and `analysis` (`mode` + a mode-specific section — `point`, `coverage`, or `footprint`). See
`tests/configs/cli/*.json` for worked examples. `--set` overrides a value via a dotted path, e.g.
`--set rf.frequency_ghz=14`.

### Coverage AOI: rectangular vs. polygon

`analysis.coverage` accepts one of three ways to define the area of interest:

- **Rectangular** — `lat`, `lon`, `side_length_km`, `granularity_km` (a square grid centered on a point).
- **Country/state preset** — `country_preset` (+ optional `state_preset`), resolved to a bounding box.
- **Polygon(s)** — `polygon_files`: a list of `.geojson` file paths, resolved relative to the config
  file's own directory. Takes precedence over the rectangular/preset options when present.

```json
"analysis": {
    "mode": "coverage",
    "coverage": {
        "polygon_files": ["aoi/service_area.geojson", "aoi/exclusion_zone.geojson"],
        "min_el": 10,
        "duration_h": 0.25,
        "step_s": 30
    }
}
```

Each polygon file is parsed the same way the GUI's polygon import does: a `FeatureCollection`
imports one polygon per feature (not merged), self-intersections are auto-repaired, winding order
is corrected, and a polygon that overlaps an earlier one in the same `polygon_files` list is clipped
to its non-overlapping remainder ("first wins") — a malformed or invalid polygon fails at config-load
time with a clear error, before any engine call. Every polygon gets its own row-level tagging in the
output CSV (`polygon_id`, `polygon_name` columns) and, unless overridden, its own auto-suggested grid
granularity based on its area; set `coverage.granularity_km` to apply one granularity to every
polygon in the run instead. Grid points are sampled per connected component and clipped to the
polygon's true shape (not just its bounding box), and every polygon's point budget is coarsened
together against a single combined cap, so one large AOI doesn't starve a smaller one in the same run.

Polygon AOI is not supported together with `multibeam_enabled` (multibeam's grid is keyed off a
single rectangular center/span, not a polygon shape) — `cli.py run` rejects that combination at
config-validation time.

---

## Environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `ENGINE_BASE_URL` | `http://localhost:8010` | Radio engine base URL |
| `ENGINE_HTTP_TIMEOUT` | `30` | Per-request HTTP timeout (seconds) |
| `ENGINE_POLL_INTERVAL` | `0.2` | How often to poll job status (seconds) |
| `ENGINE_POLL_MAX_WAIT` | `120` | Seconds before showing "still computing" panel |
| `ENGINE_HTTP_MAX_RETRIES` | `10` | Max reconnect attempts when engine is unreachable |
| `ENGINE_HTTP_RETRY_INTERVAL` | `120` | Seconds between reconnect attempts |

### ENGINE_POLL_MAX_WAIT vs ENGINE_HTTP_MAX_RETRIES

These cover two different failure modes:

- **Engine unreachable** (connection refused) — `ENGINE_HTTP_MAX_RETRIES` controls how many
  times the UI retries the initial connection, waiting `ENGINE_HTTP_RETRY_INTERVAL` between
  attempts. The loading page shows an amber panel with a countdown and a **Stop** button.
  Total wait: `MAX_RETRIES × RETRY_INTERVAL` (default 10 × 120s = 20 min).

- **Engine running, computation slow** (large coverage area) — after `ENGINE_POLL_MAX_WAIT`
  seconds the loading page shows an amber "still computing" panel with elapsed time. Polling
  continues indefinitely until the job finishes or the user clicks **Stop**. Clicking Stop
  cancels the HTTP job and falls back to in-process computation.
