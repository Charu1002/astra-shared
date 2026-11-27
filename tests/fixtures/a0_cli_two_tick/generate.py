"""Generate the frozen two-tick CLI fixture (A0 plan v7 §10.1, "Frozen two-tick CLI candidate", H3).

Writes, next to this file:
  config.json      the CLI Point project (1 plane x 12 Walker delta, 550 km, 53 deg, RAAN spacing and
                   phase offset 0, observer -19 deg / 53 deg, 120 s step, 2026-10-30 06:00Z, 0.03 h;
                   no mask in Analysis or RF, so the effective mask is the 10 deg default)
  states.json      the 24 states (12 satellites x 2 ticks) the delivered CLI producer returns, each with
                   its elevation from an independent WGS84 closed form (not astra_shared)
  expected.json    the IDs, UTC pairs and admitted Point rows per mask (10 / 5 / 0 deg), and the
                   separate 0.067 h Coverage schedule with its two ticks
  provenance.json  the command, the producing commits (UI, Constellation, Shared) and each file's SHA-256

Run from the astra-ui-app root against the matched Constellation service:
    USE_ENGINE_HTTP=1 CONSTELLATION_ENGINE_URL=... ENGINE_SECRET_TOKEN=... \
    python tests/fixtures/a0_cli_two_tick/generate.py --constellation-commit <sha> --shared-commit <sha>

The run stops, writing nothing, if the producer does not return exactly 24 states at the two pinned UTCs,
or if the plan's pinned elevations (plane 1 / slot 8 about 7.000064 deg at 06:00Z, plane 1 / slot 7 about
13.394406 deg at 06:02Z) or its admission statements do not hold. The archived planning digests
(config 19a050ae..., states e2c27f1f...) are for comparison only.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))

A_M = 6378137.0
F = 1.0 / 298.257223563
E2 = F * (2.0 - F)

OBSERVER = (-19.0, 53.0, 0.0)
T0, T1 = "2026-10-30T06:00:00Z", "2026-10-30T06:02:00Z"
PINNED = {("T0", 7): 7.000064, ("T1", 6): 13.394406}  # (tick, 0-based slot in plane 1): elevation, deg
PINNED_TOL_DEG = 5e-6
MASKS = [10.0, 5.0, 0.0]

CONFIG = {
    "constellation": {
        "mode": "synthetic",
        "synthetic": {
            "num_planes": 1,
            "sats_per_plane": 12,
            "altitude_km": 550,
            "inclination_deg": 53,
            "raan_spacing": 0,
            "phase_offset": 0,
            "pattern": "delta",
            "epoch": "2026-10-30T06:00:00Z",
            "duration_h": 0.03,
            "step_s": 120,
        },
    },
    "rf": {
        "frequency_ghz": 12,
        "eirp_dbw": 50,
        "rx_gain_dbi": 30,
        "beamwidth_deg": 120,
        "antenna_model": "gaussian",
        "rf_schema_version": 1,
        "clutter_mode": "disabled",
        "clutter_percentile": None,
        "additional_losses_db": 0,
        "polarization_loss_db": 0,
    },
    "analysis": {"mode": "point", "point": {"lat": OBSERVER[0], "lon": OBSERVER[1]}},
}
COVERAGE_SCHEDULE = {"duration_h": 0.067, "step_s": 120}


def wgs84_ecef_m(lat_deg, lon_deg, h_m):
    lat, lon = math.radians(lat_deg), math.radians(lon_deg)
    n = A_M / math.sqrt(1.0 - E2 * math.sin(lat) ** 2)
    return (
        (n + h_m) * math.cos(lat) * math.cos(lon),
        (n + h_m) * math.cos(lat) * math.sin(lon),
        (n * (1.0 - E2) + h_m) * math.sin(lat),
    )


def elevation_deg(sat_m):
    lat, lon = math.radians(OBSERVER[0]), math.radians(OBSERVER[1])
    up = (math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat))  # geodetic normal
    g = wgs84_ecef_m(*OBSERVER)
    d = [s - o for s, o in zip(sat_m, g)]
    rng = math.sqrt(sum(c * c for c in d))
    return math.degrees(math.asin(sum(a * b for a, b in zip(d, up)) / rng))


def utc(value):
    return (
        dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        .astimezone(dt.timezone.utc)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def dump(obj):
    return (json.dumps(obj, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def git_sha(path):
    try:
        return subprocess.check_output(["git", "-C", str(path), "rev-parse", "HEAD"], text=True).strip()
    except Exception:
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--constellation-commit", required=True)
    parser.add_argument("--shared-commit", required=True)
    args = parser.parse_args()

    import astra_shared

    import cli_engine
    import engine_client

    if not engine_client.USE_ENGINE_HTTP:
        sys.exit("USE_ENGINE_HTTP=1 is required: the states must come from the Constellation service")

    state = cli_engine.setup_constellation(json.loads(json.dumps(CONFIG)), "point", print)
    states = []
    for slot, sat in enumerate(state.sat_payload):
        flat = sat["positions"]
        for i in range(0, len(flat), 7):
            iso, x, y, z, vx, vy, vz = flat[i : i + 7]
            states.append(
                {
                    "sat_id": sat["id"],
                    "plane": 1,
                    "slot_index": slot,
                    "utc": utc(iso),
                    "ecef_m": [x, y, z],
                    "vel_mps": [vx, vy, vz],
                    "elevation_deg": elevation_deg((x, y, z)),
                }
            )

    if len(state.sat_payload) != 12 or len(states) != 24 or sorted({s["utc"] for s in states}) != [T0, T1]:
        sys.exit(
            f"expected 12 satellites x 2 ticks at {T0}, {T1}; got {len(states)} states at {sorted({s['utc'] for s in states})}"
        )
    for (tick, slot), want in PINNED.items():
        (got,) = [s for s in states if s["slot_index"] == slot and s["utc"] == {"T0": T0, "T1": T1}[tick]]
        if abs(got["elevation_deg"] - want) > PINNED_TOL_DEG:
            sys.exit(f"slot {slot + 1} at {tick}: elevation {got['elevation_deg']:.6f}, plan pins {want}")

    admitted = {
        str(mask): sorted([s["utc"], s["sat_id"]] for s in states if s["elevation_deg"] >= mask) for mask in MASKS
    }
    slot8_t0 = [T0, next(s["sat_id"] for s in states if s["slot_index"] == 7)]
    slot7_t1 = [T1, next(s["sat_id"] for s in states if s["slot_index"] == 6)]
    if admitted["10.0"] != [slot7_t1]:
        sys.exit(f"10 deg must admit only plane 1 / slot 7 at {T1}; got {admitted['10.0']}")
    if slot8_t0 not in admitted["5.0"] or slot7_t1 not in admitted["5.0"]:
        sys.exit(f"5 deg must admit both stated rows; got {admitted['5.0']}")

    expected = {
        "observer": {"lat_deg": OBSERVER[0], "lon_deg": OBSERVER[1], "h_m": OBSERVER[2]},
        "utc_pairs": [T0, T1],
        "ids_by_slot": {str(s["slot_index"] + 1): s["sat_id"] for s in states if s["utc"] == T0},
        "default_mask_deg": 10.0,
        "point_admitted_rows_by_mask": admitted,
        "stated_rows": {"slot8_at_t0": slot8_t0, "slot7_at_t1": slot7_t1},
        "coverage_schedule": {**COVERAGE_SCHEDULE, "ticks": [T0, T1]},
    }

    files = {"config.json": dump(CONFIG), "states.json": dump(states), "expected.json": dump(expected)}
    provenance = {
        "command": " ".join([Path(sys.executable).name, *sys.argv]),
        "ui_commit": git_sha(ROOT),
        "constellation_commit": args.constellation_commit,
        "constellation_url": engine_client.CONSTELLATION_ENGINE_URL,
        "shared_commit": args.shared_commit,
        "astra_shared_file": astra_shared.__file__,
        "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        "generated_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "archived_planning_digests_for_comparison": {"config": "19a050ae...", "states": "e2c27f1f..."},
    }
    files["provenance.json"] = dump(provenance)
    for name, data in files.items():
        (HERE / name).write_bytes(data)
    print("ok", {name: provenance["sha256"].get(name) for name in files})


if __name__ == "__main__":
    main()
