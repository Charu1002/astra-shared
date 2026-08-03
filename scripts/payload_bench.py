"""Timestep payload size benchmark — evidence for optimization-merge-plan.md §9.

Imports _BROWSER_GRID_FIELDS from server_common so the field set cannot drift
from the real contract. Models spatially smooth RF (real coverage data is
smooth; random data understates every compression ratio).

Run:  python scripts/payload_bench.py [--points 100000] [--timesteps 120]
"""
from __future__ import annotations

import argparse
import base64
import gzip
import math
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from server_common import _BROWSER_GRID_FIELDS  # noqa: E402

try:
    import orjson
    dumps = orjson.dumps
except ImportError:  # pragma: no cover - orjson is in requirements
    import json
    def dumps(o):
        return json.dumps(o, separators=(",", ":")).encode()

# Fields whose values are strings rather than numbers.
STR_FIELDS = {"pfd_limit_band", "modulation", "sat_id", "serving_beam", "serving_freq_group"}
INT_FIELDS = {"serving_beam_idx"}
GEOMETRY = {"lat", "lon"}

# Numeric metrics the heatmap can actually render — the field= allowlist (§9.3).
RENDERABLE = {"rx", "rssi", "rx_dbm", "cinr_db", "pfd_dbw_m2", "pfd_margin_db"}

BANDS = ["Ku-band", "Ka-band", "C-band"]
MODS = ["QPSK", "8PSK", "16APSK", "32APSK"]
SATS = [f"STARLINK-{i}" for i in range(1, 61)]


def build_fields(lat_steps: int, lon_steps: int) -> dict:
    n = lat_steps * lon_steps
    all_fields = sorted(_BROWSER_GRID_FIELDS)
    num_fields = [f for f in all_fields if f not in STR_FIELDS and f not in INT_FIELDS]

    fields: dict[str, list] = {}
    for k, f in enumerate(num_fields):
        base, amp, seed = -100 + k * 3, 20, k * 5
        col = []
        for i in range(lat_steps):
            for j in range(lon_steps):
                col.append(round(base + amp * math.sin((i + seed) / 40.0) * math.cos((j + seed) / 37.0), 6))
        fields[f] = col

    fields["lat"] = [round(10.0 + (i // lon_steps) * 0.01, 6) for i in range(n)]
    fields["lon"] = [round(70.0 + (i % lon_steps) * 0.01, 6) for i in range(n)]

    beam = [((i // lon_steps) // 80 * 4 + (i % lon_steps) // 80) % 16 for i in range(n)]
    fields["serving_beam_idx"] = beam
    fields["sat_id"] = [SATS[((i // lon_steps) // 40 * 8 + (i % lon_steps) // 40) % 60] for i in range(n)]
    fields["serving_beam"] = [f"beam-{b}" for b in beam]
    fields["pfd_limit_band"] = [BANDS[0]] * n
    fields["modulation"] = [MODS[min(3, int(abs(fields["cinr_db"][i]) / 40))] for i in range(n)]
    fields["serving_freq_group"] = [["A", "B", "C"][b % 3] for b in beam]
    return fields


def gz(b: bytes) -> int:
    return len(gzip.compress(b, 6))


def mb(n: int) -> str:
    return f"{n / 1_048_576:8.2f} MB"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--points", type=int, default=100_000)
    ap.add_argument("--timesteps", type=int, default=120)
    args = ap.parse_args()

    side = int(math.isqrt(args.points))
    n = side * side
    steps = args.timesteps

    fields = build_fields(side, side)
    all_fields = sorted(_BROWSER_GRID_FIELDS)
    varying = [f for f in all_fields if f not in GEOMETRY]
    grid = [{f: fields[f][i] for f in all_fields} for i in range(n)]

    print(f"\n_BROWSER_GRID_FIELDS: {len(all_fields)} fields "
          f"({len(varying)} varying, {len(GEOMETRY)} geometry)")
    print(f"grid: {n:,} points ({side}x{side}), run: {steps} timesteps, spatially smooth RF\n")

    # --- bootstrap options (timestep 0) ---
    full_t0 = gz(dumps({"index": 0, "grid": grid, "bounds": {}, "satellites": []}))
    geom_only = gz(dumps({"format": "geometry", "geometry_token": "sha256:...",
                          "lat": fields["lat"], "lon": fields["lon"], "bounds": {}}))

    # --- per-timestep formats ---
    per: list[tuple[str, int, int]] = []  # (name, gz_bytes, bootstrap_gz)

    cur = gz(dumps({"index": 7, "grid": grid, "bounds": {}, "satellites": []}))
    per.append(("Current (_slim_grid, all fields/point)", cur, 0))

    shipped = gz(dumps({"format": "compact", "index": 7,
                        "rx": fields["rx"], "cinr_db": fields["cinr_db"]}))
    per.append(("Optimization compact (rx+cinr) *LOSSY*", shipped, full_t0))

    cols = {f: fields[f] for f in varying}
    per.append(("Columnar, ALL varying fields", gz(dumps({"cols": cols})), geom_only))

    cols_q = {}
    for f in varying:
        src = fields[f]
        if f in STR_FIELDS:
            tbl = sorted(set(src))
            idx = {v: i for i, v in enumerate(tbl)}
            q = [idx[v] for v in src]
        elif f in INT_FIELDS:
            q = [int(v) for v in src]
        else:
            q = [max(-32768, min(32767, int(v * 100))) for v in src]
        cols_q[f] = base64.b64encode(struct.pack(f"<{n}h", *q)).decode()
    per.append(("Columnar + int16/base64, ALL fields",
                gz(dumps({"cols": cols_q, "scale": 100})), geom_only))

    # §9 Phase 1 — full contract: one column + playback metadata
    p1 = gz(dumps({
        "format": "column", "index": 7, "field": "rx", "geometry_token": "sha256:...",
        "time_iso": "2026-01-01T12:00:07Z",
        "bounds": {"west": 70.0, "south": 10.0, "east": 73.16, "north": 13.16,
                   "latSteps": side, "lonSteps": side, "latStep": 0.01, "lonStep": 0.01},
        "satellites": [{"id": f"SAT-{i}", "lat": 1.0, "lon": 2.0, "alt_km": 550.0}
                       for i in range(60)],
        "values": fields["rx"],
    }))
    per.append(("§9 Phase 1 — 1 column + metadata, JSON", p1, geom_only))

    q = [max(-32768, min(32767, int(v * 100))) for v in fields["rx"]]
    p2 = gz(dumps({
        "format": "column", "index": 7, "field": "rx", "geometry_token": "sha256:...",
        "scale": 100, "dtype": "int16",
        "time_iso": "2026-01-01T12:00:07Z",
        "bounds": {"west": 70.0, "south": 10.0, "east": 73.16, "north": 13.16,
                   "latSteps": side, "lonSteps": side, "latStep": 0.01, "lonStep": 0.01},
        "satellites": [{"id": f"SAT-{i}", "lat": 1.0, "lon": 2.0, "alt_km": 550.0}
                       for i in range(60)],
        "values": base64.b64encode(struct.pack(f"<{n}h", *q)).decode(),
    }))
    per.append(("§9 Phase 2 — 1 column + metadata, int16", p2, geom_only))

    print(f"bootstrap (timestep 0): full grid {mb(full_t0)} | geometry-only {mb(geom_only)}\n")
    print(f"{'format':<42} {'per-step':>11} {'bootstrap':>11} {'RUN TOTAL':>12} {'vs now':>8}")
    print("-" * 90)
    base_total = per[0][1] * steps
    for name, g, boot in per:
        total = boot + g * (steps - 1) if boot else g * steps
        print(f"{name:<42} {mb(g):>11} {mb(boot):>11} {mb(total):>12} {base_total/total:>7.1f}x")

    print(f"\n{'format':<42} {'@ 5 Mbps':>11} {'@ 20 Mbps':>11}   (run total, gzipped)")
    print("-" * 78)
    for name, g, boot in per:
        total = boot + g * (steps - 1) if boot else g * steps
        bits = total * 8
        print(f"{name:<42} {bits/5e6:>9.0f} s {bits/20e6:>9.0f} s")

    print(f"\nfield= allowlist ({len(RENDERABLE)} renderable numeric metrics): "
          f"{', '.join(sorted(RENDERABLE))}")
    non_render = sorted(set(all_fields) - RENDERABLE - GEOMETRY)
    print(f"rejected with 400 ({len(non_render)}): {', '.join(non_render)}")


if __name__ == "__main__":
    main()
