"""Small GEO timeline controls for preparing the WP7 X12 workload."""

import datetime as dt
import json
import time
from urllib.parse import urlsplit

import pytest

START = dt.datetime(2026, 11, 26, tzinfo=dt.timezone.utc)
STEP_S = 180
SATELLITES = [
    {"name": "X12-GEO-A", "lon": 75.0, "inc": 2.0},
    {"name": "X12-GEO-B", "lon": 83.0, "inc": 5.0},
]


@pytest.mark.e2e
@pytest.mark.parametrize("duration_h,produced_count", [(0.100000, 6), (0.100001, 8)])
def test_geo_workload_small_timeline(monkeypatch, tmp_path, duration_h, produced_count):
    import engine_client
    import satellite_planner as sp

    assert engine_client.USE_ENGINE_HTTP, "set USE_ENGINE_HTTP=1 and select the matched Constellation service"
    engine_session = engine_client._session(engine_client.CONSTELLATION_ENGINE_URL)
    report = {
        "duration_h": duration_h,
        "step_s": STEP_S,
        "epoch": START.isoformat(),
        "satellites": SATELLITES,
        "service": engine_client.CONSTELLATION_ENGINE_URL,
        "planned_producer_states": produced_count,
        "planned_receiver_states": 4,
        "producer_states": None,
        "receiver_pairs": [],
        "result_http": [],
    }

    def record_result_response(response, **_kwargs):
        path = urlsplit(response.url).path
        if path.endswith("/result"):
            report["result_http"].append(
                {
                    "path": path,
                    "status": response.status_code,
                    "body_bytes": len(response.content),
                }
            )

    monkeypatch.setitem(engine_session.hooks, "response", [*engine_session.hooks["response"], record_result_response])
    build = sp._constellation_geo_build_http

    def capture_build(**inputs):
        result = build(**inputs)
        if result is not None:
            report["producer_states"] = sum(len(row["positions"]) // 7 for row in result["sat_payload"])
        return result

    monkeypatch.setattr(sp, "_constellation_geo_build_http", capture_build)
    started = time.perf_counter()
    try:
        timeline = sp._geo_footprint_timeline(SATELLITES, START, duration_h, STEP_S)
        report["receiver_pairs"] = [
            [(START + dt.timedelta(seconds=i * STEP_S)).isoformat(), row["id"]]
            for i, step in enumerate(timeline)
            for row in step
        ]
        assert report["producer_states"] == produced_count
        assert report["receiver_pairs"] == [
            [(START + dt.timedelta(seconds=i * STEP_S)).isoformat(), sat["name"]]
            for i in range(2)
            for sat in SATELLITES
        ]
        assert len(report["result_http"]) == 1 and report["result_http"][0]["status"] == 200
        report["outcome"] = "passed"
    except Exception as exc:
        report["outcome"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        report["wall_seconds"] = time.perf_counter() - started
        (tmp_path / "x12-small-timeline.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
