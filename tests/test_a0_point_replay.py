"""U02 unit: saved Point replay rebuilds display positions with WGS84 (A0 plan §7.7 item 6).

A saved Point run stores each satellite's latitude, longitude and altitude. The
replay page used to rebuild the drawn positions on the 6371 km sphere; it now
uses WGS84 ECEF metres. The recorded values, the saved files and the project
stay as they were, and opening the replay calls no engine.

The run goes through the real routes: Save Project, /load_replay, /view.
Expected positions come from the WGS84 closed form below, not astra_shared.
"""

import copy
import html
import json
import math
import re

import pytest
from test_save_project_run_binding import (  # noqa: F401  (env is a fixture)
    EPOCH_A,
    RF,
    _base,
    _json,
    _payload,
    _project,
    _reserve,
    _run_folder,
    _run_state,
    _save,
    env,
)

import satellite_planner as sp

A_M = 6378137.0
F = 1.0 / 298.257223563
E2 = F * (2.0 - F)

T0 = "2026-10-05T04:30:00Z"
T1 = "2026-10-05T04:30:05Z"
# Recorded satellite states at two instants: mid-latitude LEO, near-pole, GEO height.
RECORDED = [
    {
        "time_iso": T0,
        "satellites": [
            {"id": "SAT-A", "name": "Alpha", "lat": 45.0, "lon": 77.0, "alt_km": 550.0, "rx_power_dbm": -101.25},
            {"id": "SAT-B", "name": "Bravo", "lat": 89.5, "lon": -120.0, "alt_km": 1200.0, "rx_power_dbm": -110.5},
        ],
    },
    {
        "time_iso": T1,
        "satellites": [
            {"id": "SAT-A", "name": "Alpha", "lat": 45.03, "lon": 77.04, "alt_km": 550.0, "rx_power_dbm": -101.0},
            {"id": "SAT-G", "name": "Geo", "lat": 0.0, "lon": 83.0, "alt_km": 35786.0, "rx_power_dbm": -120.0},
        ],
    },
]


def wgs84_ecef_m(lat_deg, lon_deg, h_m):
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    n = A_M / math.sqrt(1.0 - E2 * math.sin(lat) ** 2)
    return (
        (n + h_m) * math.cos(lat) * math.cos(lon),
        (n + h_m) * math.cos(lat) * math.sin(lon),
        (n * (1.0 - E2) + h_m) * math.sin(lat),
    )


def _data_config(response):
    assert response.status_code == 200, response.data[:400]
    match = re.search(r"data-config='([^']*)'", response.data.decode("utf-8", "replace"))
    assert match, "page has no data-config"
    return json.loads(html.unescape(match.group(1)))


@pytest.fixture
def no_engines(monkeypatch):
    calls = []

    def _refuse(name):
        def _call(*args, **kwargs):
            calls.append(name)
            raise AssertionError(f"replay must not call {name}")

        return _call

    for name in dir(sp):
        if name.startswith(("_radio_", "_constellation_")) and name.endswith("_http") and callable(getattr(sp, name)):
            monkeypatch.setattr(sp, name, _refuse(name))
    return calls


def _saved_point_project(env, name):  # noqa: F811
    client, tmp_path = env
    st = _run_state("A", EPOCH_A, 5.0, 41.0)
    st.precomputed_point_analysis_timesteps = copy.deepcopy(RECORDED)
    st.cached_rf_params = {**RF, "eirp_dbw": 41.0, "frequency_hz": 12e9, "pointing_mode": "nadir", "targets": []}
    _run_folder(tmp_path, "run-" + name, "A")
    _reserve("run-" + name, "point", st)
    resp, _ = _save(client, _payload(name, "point", run_id="run-" + name))
    assert resp.status_code == 200, resp.get_json()
    return _project(tmp_path, name)


def _snapshot(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def test_point_replay_draws_recorded_states_at_wgs84_positions(env, no_engines):  # noqa: F811
    client, _ = env
    project = _saved_point_project(env, "wgs84-replay")
    saved_files = _snapshot(project)
    assert json.loads(saved_files["replay.json"])  # the project really has a replay

    loaded = client.post("/load_replay/wgs84-replay").get_json()
    assert loaded.get("success"), loaded
    recorded_after_load = copy.deepcopy(_base().precomputed_point_analysis_timesteps)
    assert recorded_after_load == RECORDED

    config = _data_config(client.get("/view?replay_mode=1&lat=45.0153&lon=77&min_el_deg=10&step_s=5"))
    assert config["constMode"] == "replay"

    by_id = {s["id"]: s for s in config["satellites"]}
    assert set(by_id) == {"SAT-A", "SAT-B", "SAT-G"}
    for step in RECORDED:
        for rec in step["satellites"]:
            positions = by_id[rec["id"]]["positions"]
            rows = [positions[i : i + 7] for i in range(0, len(positions), 7)]
            (row,) = [r for r in rows if r[0] == step["time_iso"]]
            expected = wgs84_ecef_m(rec["lat"], rec["lon"], rec["alt_km"] * 1000.0)
            for got, want in zip(row[1:4], expected):
                assert got == pytest.approx(want, abs=1e-6)
            assert row[4:7] == [0.0, 0.0, 0.0]
    assert by_id["SAT-A"]["name"] == "Alpha"

    # The recorded states, the saved files and the run record are untouched.
    assert _base().precomputed_point_analysis_timesteps == RECORDED
    assert _snapshot(project) == saved_files
    assert no_engines == []


def test_replay_positions_differ_from_the_old_sphere():
    # Guards the test: at the recorded mid-latitude state the sphere is kilometres off.
    lat, lon, alt_km = 45.0, 77.0, 550.0
    r = (6371.0 + alt_km) * 1000.0
    sphere = (
        r * math.cos(math.radians(lat)) * math.cos(math.radians(lon)),
        r * math.cos(math.radians(lat)) * math.sin(math.radians(lon)),
        r * math.sin(math.radians(lat)),
    )
    assert math.dist(wgs84_ecef_m(lat, lon, alt_km * 1000.0), sphere) > 1000.0


def test_point_viewer_no_longer_imports_the_sphere_helper():
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(sp))
    names = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "astra_shared.geo_math"
        for alias in node.names
    }
    assert "geodetic_to_ecef" in names
    assert "latlon_to_ecef" not in names
