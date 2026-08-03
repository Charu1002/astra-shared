"""Timestep payload size benchmark — evidence for optimization-merge-plan.md §9.

Imports _BROWSER_GRID_FIELDS from server_common so the field set cannot drift
from the real contract. Models spatially smooth RF (real coverage data is
smooth; random data understates every compression ratio) and includes a
realistic fraction of no-data points, so the missing-value encoding required by
§9.3 is actually exercised.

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

STR_FIELDS = {"pfd_limit_band", "modulation", "sat_id", "serving_beam", "serving_freq_group"}
INT_FIELDS = {"serving_beam_idx"}
GEOMETRY = {"lat", "lon"}

# Numeric metrics the heatmap can render — the field= allowlist (§9.3).
# rx/rssi/rx_dbm are aliases; the server coalesces them behind canonical "rx".
RENDERABLE = {"rx", "cinr_db", "pfd_dbw_m2", "pfd_margin_db"}
# Precedence MUST match main's render/click paths (heatmap-generator.js:287,
# coverage-viewer.js:417,596), which prefer rssi. Optimization's server-side
# _compact_grid_arrays inverts this to rx-first — see S10.
RX_ALIASES = ("rssi", "rx", "rx_dbm")

# int16 wire encoding (§9.3): -32768 is reserved as NO-DATA, never a real value.
NODATA_I16 = -32768
I16_MIN, I16_MAX = -32767, 32767
SCALE = 100

NODATA_FRACTION = 0.12  # share of points with no serving satellite

BANDS = ["Ku-band", "Ka-band", "C-band"]
MODS = ["QPSK", "8PSK", "16APSK", "32APSK"]
SATS = [f"STARLINK-{i}" for i in range(1, 61)]


def encode_i16(values: list, scale: int = SCALE) -> str:
    """Quantise to int16 with a reserved NO-DATA sentinel. Rejects overflow.

    `scale` must match the column descriptor. Dictionary-index columns pass
    scale=1 — scaling an index would decode to the wrong table entry.
    """
    out = []
    for v in values:
        if v is None or (isinstance(v, float) and math.isnan(v)) or v == -999:
            out.append(NODATA_I16)
            continue
        q = int(round(v * scale))
        if not (I16_MIN <= q <= I16_MAX):
            raise ValueError(f"value {v} overflows int16 at scale {scale} — needs per-column scale")
        out.append(q)
    return base64.b64encode(struct.pack(f"<{len(out)}h", *out)).decode()


def build_fields(lat_steps: int, lon_steps: int) -> dict:
    n = lat_steps * lon_steps
    all_fields = sorted(_BROWSER_GRID_FIELDS)
    num_fields = [f for f in all_fields if f not in STR_FIELDS and f not in INT_FIELDS]

    # Deterministic no-data mask: a contiguous-ish patch, as a coverage gap is.
    nodata = [((i * 7919) % 1000) / 1000.0 < NODATA_FRACTION for i in range(n)]

    # Realistic magnitudes. The wide-range ones overflow int16 at scale 100 and
    # must take the float32 fallback rather than being clamped.
    WIDE = {"data_rate_bps": (5.0e8, 2.0e8), "symbol_rate_baud": (5.0e7, 2.0e7),
            "pfd_ref_bw_hz": (4.0e6, 1.0e6), "cn0_db_hz": (75.0, 10.0)}

    fields: dict[str, list] = {}
    for k, f in enumerate(num_fields):
        base, amp, seed = -100 + k * 3, 20, k * 5
        if f in WIDE:
            base, amp = WIDE[f]
        col = []
        for i in range(lat_steps):
            for j in range(lon_steps):
                idx = i * lon_steps + j
                if nodata[idx] and f not in GEOMETRY:
                    col.append(None)  # _slim_grid keeps the key with a null value
                else:
                    col.append(round(base + amp * math.sin((i + seed) / 40.0)
                                     * math.cos((j + seed) / 37.0), 6))
        fields[f] = col

    fields["lat"] = [round(10.0 + (i // lon_steps) * 0.01, 6) for i in range(n)]
    fields["lon"] = [round(70.0 + (i % lon_steps) * 0.01, 6) for i in range(n)]

    beam = [((i // lon_steps) // 80 * 4 + (i % lon_steps) // 80) % 16 for i in range(n)]
    fields["serving_beam_idx"] = [None if nodata[i] else beam[i] for i in range(n)]
    fields["sat_id"] = ["NO_VISIBLE_SAT" if nodata[i]
                        else SATS[((i // lon_steps) // 40 * 8 + (i % lon_steps) // 40) % 60]
                        for i in range(n)]
    fields["serving_beam"] = [None if nodata[i] else f"beam-{beam[i]}" for i in range(n)]
    fields["pfd_limit_band"] = [BANDS[0]] * n
    fields["modulation"] = [None if nodata[i]
                            else MODS[min(3, int(abs(fields["cinr_db"][i] or 0) / 40))]
                            for i in range(n)]
    fields["serving_freq_group"] = [None if nodata[i] else ["A", "B", "C"][beam[i] % 3]
                                    for i in range(n)]
    return fields, nodata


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

    fields, nodata = build_fields(side, side)
    all_fields = sorted(_BROWSER_GRID_FIELDS)
    varying = [f for f in all_fields if f not in GEOMETRY]
    grid = [{f: fields[f][i] for f in all_fields} for i in range(n)]

    print(f"\n_BROWSER_GRID_FIELDS: {len(all_fields)} fields "
          f"({len(varying)} varying, {len(GEOMETRY)} geometry)")
    print(f"grid: {n:,} points ({side}x{side}), {sum(nodata):,} no-data "
          f"({100*sum(nodata)/n:.0f}%), run: {steps} timesteps\n")

    meta = {
        "time_iso": "2026-01-01T12:00:07Z",
        "bounds": {"west": 70.0, "south": 10.0, "east": 73.16, "north": 13.16,
                   "latSteps": side, "lonSteps": side, "latStep": 0.01, "lonStep": 0.01},
        "satellites": [{"id": f"SAT-{i}", "lat": 1.0, "lon": 2.0, "alt_km": 550.0}
                       for i in range(60)],
    }

    # --- bootstrap options. boot_has_values: does t0 also carry rendering values? ---
    full_t0 = gz(dumps({"index": 0, "grid": grid, **meta}))
    geom_only = gz(dumps({"format": "geometry", "geometry_token": "sha256:" + "0" * 64,
                          "point_count": n, "lat": fields["lat"], "lon": fields["lon"],
                          "bounds": meta["bounds"]}))

    # (name, per_step_gz, bootstrap_gz, boot_has_values)
    per: list[tuple[str, int, int, bool]] = []

    per.append(("Current (_slim_grid, all fields/point)",
                gz(dumps({"index": 7, "grid": grid, **meta})), 0, True))

    per.append(("Optimization compact (rx+cinr) *LOSSY*",
                gz(dumps({"format": "compact", "index": 7,
                          "rx": fields["rx"], "cinr_db": fields["cinr_db"]})),
                full_t0, True))

    cols = {f: fields[f] for f in varying}
    per.append(("Columnar, ALL varying fields",
                gz(dumps({"cols": cols, **meta})), geom_only, False))

    # Fully decodable: every column carries its own dtype/scale descriptor, and
    # dictionary-encoded string columns ship their table. Without these the
    # payload is un-decodable and the size is meaningless.
    cols_q, descriptors, tables = {}, {}, {}
    for f in varying:
        src = fields[f]
        if f in STR_FIELDS:
            tbl = sorted({v for v in src if v is not None})
            idx = {v: i for i, v in enumerate(tbl)}
            tables[f] = tbl
            # scale=1: an index must survive the round trip unscaled.
            cols_q[f] = encode_i16([None if v is None else idx[v] for v in src], scale=1)
            descriptors[f] = {"dtype": "int16", "scale": 1, "dict": True, "nodata": NODATA_I16}
        else:
            try:
                cols_q[f] = encode_i16(src)
                descriptors[f] = {"dtype": "int16", "scale": SCALE, "nodata": NODATA_I16}
            except ValueError:
                # Range does not fit int16 — fall back to float32, never clamp.
                cols_q[f] = base64.b64encode(
                    struct.pack(f"<{n}f", *[float("nan") if v is None else float(v) for v in src])
                ).decode()
                descriptors[f] = {"dtype": "float32", "scale": 1, "nodata": "nan"}
    f32 = sorted(k for k, d in descriptors.items() if d["dtype"] == "float32")

    # Prove the payload is decodable: round-trip every column back to source.
    # A size claim for a format nothing can decode is meaningless.
    for f, blob in cols_q.items():
        d = descriptors[f]
        buf = base64.b64decode(blob)
        if d["dtype"] == "float32":
            got = list(struct.unpack(f"<{n}f", buf))
            got = [None if math.isnan(v) else v for v in got]
        else:
            raw = struct.unpack(f"<{n}h", buf)
            got = [None if q == NODATA_I16 else q / d["scale"] for q in raw]
            if d.get("dict"):
                got = [None if q is None else tables[f][int(q)] for q in got]
        src = fields[f]
        for i in (0, n // 3, n // 2, n - 1):
            exp, act = src[i], got[i]
            if exp is None or exp == -999:
                assert act is None, f"{f}[{i}]: no-data lost -> {act!r}"
            elif isinstance(exp, str):
                assert act == exp, f"{f}[{i}]: {act!r} != {exp!r} (dict scale bug?)"
            else:
                # int16: absolute tolerance of one quantisation step.
                # float32: ~7 significant digits, so relative tolerance.
                tol = (abs(exp) * 1e-6) if d["dtype"] == "float32" else (1.0 / d["scale"])
                assert act is not None and abs(act - exp) <= tol, \
                    f"{f}[{i}]: {act!r} != {exp!r} (tol {tol})"

    per.append(("Columnar + int16/base64, ALL fields",
                gz(dumps({"cols": cols_q, "columns": descriptors, "tables": tables, **meta})),
                geom_only, False))

    p1 = gz(dumps({"format": "column", "index": 7, "field": "rx",
                   "geometry_token": "sha256:" + "0" * 64, "nodata": None,
                   **meta, "values": fields["rx"]}))
    per.append(("§9 Phase 1 — 1 column + metadata, JSON", p1, geom_only, False))

    p2 = gz(dumps({"format": "column", "index": 7, "field": "rx",
                   "geometry_token": "sha256:" + "0" * 64,
                   "dtype": "int16", "scale": SCALE, "nodata": NODATA_I16,
                   **meta, "values": encode_i16(fields["rx"])}))
    per.append(("§9 Phase 2 — 1 column + metadata, int16", p2, geom_only, False))

    print(f"bootstrap: full grid {mb(full_t0)} (carries t0 values) | "
          f"geometry-only {mb(geom_only)} (no values -> needs {steps} column responses)\n")
    print(f"{'format':<42} {'per-step':>11} {'bootstrap':>11} {'RUN TOTAL':>12} {'vs now':>8}")
    print("-" * 90)
    base_total = per[0][1] * steps
    totals = []
    for name, g, boot, boot_vals in per:
        # A bootstrap carrying t0's values covers one timestep; one without does not.
        total = boot + g * (steps - 1 if boot_vals and boot else steps)
        totals.append((name, total))
        print(f"{name:<42} {mb(g):>11} {mb(boot):>11} {mb(total):>12} {base_total/total:>7.1f}x")

    print(f"\n{'format':<42} {'@ 5 Mbps':>11} {'@ 20 Mbps':>11}   (run total, gzipped)")
    print("-" * 78)
    for name, total in totals:
        bits = total * 8
        print(f"{name:<42} {bits/5e6:>9.0f} s {bits/20e6:>9.0f} s")

    print(f"\nall-fields int16 row round-trips cleanly: {len(descriptors)} column descriptors, "
          f"{len(tables)} dict tables, {len(f32)} float32 fallback ({', '.join(f32) or 'none'})")
    print(f"\nfield= allowlist ({len(RENDERABLE)} canonical metrics): {', '.join(sorted(RENDERABLE))}")
    print(f"  'rx' coalesces server-side: {' -> '.join(RX_ALIASES)}  (matches main's render path)")
    # Everything not in RENDERABLE is a 400 — including the raw rx aliases
    # (rssi, rx_dbm), which are reachable only through canonical "rx", and the
    # geometry fields, which are served by /geometry/<token>, not field=.
    rejected = sorted(set(all_fields) - RENDERABLE)
    assert len(rejected) == len(all_fields) - len(RENDERABLE)
    print(f"rejected with 400 ({len(rejected)}): {', '.join(rejected)}")
    print(f"  incl. raw aliases {', '.join(a for a in RX_ALIASES if a not in RENDERABLE)} "
          f"and geometry {', '.join(sorted(GEOMETRY))}")
    print(f"\nno-data encoding: Phase 1 JSON null (client -> NaN, never 0); "
          f"Phase 2 int16 {NODATA_I16} reserved")
    print(f"  -999 * {SCALE} = {-999*SCALE} overflows int16 -> must encode as NO-DATA, not clamp")


if __name__ == "__main__":
    main()
