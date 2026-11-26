"""A stand-in for Constellation /jobs/geo-constellation in route tests.

It schedules states like the engine (orbit_propagation.build_geo_constellation):
a whole-second UTC start, then ceil(duration / step) + 1 samples per satellite,
with id = the satellite's name. Each satellite sits still at its longitude slot
on the equator at GEO height, the position the Footprint route used before A0.
"""

import datetime as dt
import math

GEO_RADIUS_M = 42164000.0


def fake_geo_constellation(satellites, duration_h, step_s, epoch_iso, **kwargs):
    start = dt.datetime.fromisoformat(epoch_iso.replace("Z", "+00:00")).astimezone(dt.timezone.utc)
    start = start.replace(microsecond=0)
    step_s = max(1.0, float(step_s))
    total_steps = int(math.ceil(max(1.0, float(duration_h) * 3600.0) / step_s))
    payload = []
    for i, sat in enumerate(satellites):
        lon = math.radians(float(sat.get("lon", 0.0)))
        xyz = (GEO_RADIUS_M * math.cos(lon), GEO_RADIUS_M * math.sin(lon), 0.0)
        positions = []
        for k in range(total_steps + 1):
            iso = (start + dt.timedelta(seconds=step_s * k)).isoformat().replace("+00:00", "Z")
            positions += [iso, *xyz, 0.0, 0.0, 0.0]
        payload.append({"id": sat.get("name", f"GEO-{i + 1}"), "positions": positions})
    return {
        "period_s": 86164.0905,
        "start_iso": start.isoformat(),
        "sat_payload": payload,
        "plane_meta": [],
        "ring_series": [],
    }
