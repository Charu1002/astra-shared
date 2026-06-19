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
