"""U01: UI position producers send WGS84 ECEF metres (A0 plan §7.7 item 1).

The fixed-satellite Point producers, `cli_engine._setup_fixed` and the fixed
branch of `satellite_planner.view`, used to build a 6371 km sphere in km and
multiply by 1000. A0 makes both send WGS84 ECEF metres while keeping the ID,
timestamps, flat [iso, x, y, z, vx, vy, vz] records and zero velocity.

The expected positions come from the WGS84 closed form written out below, not
from astra_shared, so a wrong shared helper cannot pass these tests.
"""

import ast
import datetime as dt
import inspect
import json
import math
import os
import re
import textwrap
from types import SimpleNamespace

os.environ["TESTING"] = "1"

import pytest

import cli_engine
import satellite_planner as sp
from satellite_planner import APP

# WGS84 defining constants (NIMA TR8350.2).
A_M = 6378137.0
F = 1.0 / 298.257223563
E2 = F * (2.0 - F)

EPOCH = "2020-03-15T00:00:00Z"
RF_COLUMNS = ["timestamp", "sat_id", "received_power_dbm"]

# (lat, lon, alt_km): equator, mid-latitude, near-pole, west/south, GEO height.
CASES = [
    (0.0, 0.0, 500.0),
    (45.0, 77.0, 550.0),
    (89.5, -120.0, 1200.0),
    (-33.9, -151.2, 700.0),
    (10.5, 80.25, 35786.0),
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


def sphere_ecef_m(lat_deg, lon_deg, alt_km):
    """The pre-A0 construction, kept only to show the tests tell the two apart."""
    r = (6371.0 + alt_km) * 1000.0
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    return (r * math.cos(lat) * math.cos(lon), r * math.cos(lat) * math.sin(lon), r * math.sin(lat))


def records(positions):
    assert len(positions) % 7 == 0, "flat records are [iso, x, y, z, vx, vy, vz]"
    return [positions[i : i + 7] for i in range(0, len(positions), 7)]


def assert_wgs84_records(positions, lat, lon, alt_km, start, step_s, n_steps):
    expected = wgs84_ecef_m(lat, lon, alt_km * 1000.0)
    rows = records(positions)
    assert len(rows) >= 2 if n_steps is None else len(rows) == n_steps
    for i, row in enumerate(rows):
        assert isinstance(row[0], str)
        assert dt.datetime.fromisoformat(row[0].replace("Z", "+00:00")) == start + dt.timedelta(seconds=i * step_s)
        for got, want in zip(row[1:4], expected):
            assert isinstance(got, float)
            assert got == pytest.approx(want, abs=1e-6)
        assert row[4:7] == [0.0, 0.0, 0.0]


def test_reference_differs_from_the_old_sphere():
    # Guards the tests themselves: at mid-latitude the two models are kilometres apart.
    wgs = wgs84_ecef_m(45.0, 77.0, 550_000.0)
    old = sphere_ecef_m(45.0, 77.0, 550.0)
    assert math.dist(wgs, old) > 1000.0


def test_reference_matches_known_points():
    # Equator/prime meridian is the semi-major axis; the pole is the semi-minor axis.
    assert wgs84_ecef_m(0.0, 0.0, 0.0) == pytest.approx((A_M, 0.0, 0.0), abs=1e-9)
    b = A_M * (1.0 - F)
    assert wgs84_ecef_m(90.0, 0.0, 0.0)[2] == pytest.approx(b, abs=1e-6)
    assert b == pytest.approx(6356752.314245, abs=1e-6)


# ---- CLI: cli_engine._setup_fixed ----


@pytest.mark.parametrize(("lat", "lon", "alt_km"), CASES)
def test_cli_fixed_point_sends_wgs84_ecef_metres(lat, lon, alt_km):
    epoch = dt.datetime(2020, 3, 15, tzinfo=dt.timezone.utc)
    c_params = {"lat": lat, "lon": lon, "alt_km": alt_km, "duration_h": 0.05, "step_s": 60}
    config = {"analysis": {"mode": "point", "point": {}}, "constellation": {"mode": "fixed", "fixed": c_params}}
    assert cli_engine._get_duration_step(config) == (0.05, 60.0)
    state = cli_engine._setup_fixed(config, c_params, epoch, "point", lambda _msg: None)
    step_s, n_steps = 60, 3
    assert [s["id"] for s in state.sat_payload] == ["FIXED_SAT"]
    assert set(state.sat_payload[0]) == {"id", "positions"}
    assert state.start_iso == epoch.isoformat()
    assert_wgs84_records(state.sat_payload[0]["positions"], lat, lon, alt_km, epoch, step_s, n_steps)


@pytest.mark.parametrize("analysis_mode", ["coverage", "footprint"])
def test_cli_fixed_coverage_and_footprint_stay_geographic(analysis_mode):
    # Q2: Coverage and Footprint take the geodetic state, not ECEF.
    epoch = dt.datetime(2020, 3, 15, tzinfo=dt.timezone.utc)
    state = cli_engine._setup_fixed(
        {}, {"lat": 45.0, "lon": 77.0, "alt_km": 550.0}, epoch, analysis_mode, lambda _msg: None
    )
    assert state.satellites == [
        {"id": "FIXED_SAT", "satnum": 99999, "lat": 45.0, "lon": 77.0, "alt_km": 550.0, "is_fixed": True}
    ]
    assert state.sat_payload is None


# ---- Web: the fixed branch of satellite_planner.view ----


def _params(**overrides):
    params = {
        "const_mode": "fixed",
        "epoch": EPOCH,
        "lat": "12.9716",
        "lon": "77.5946",
        "min_el_deg": "10",
        "eirp_dbw": "40",
        "rx_gain_dbi": "30",
        "frequency_ghz": "12",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "clutter_percentile": "50.0",
        "antenna_model": "isotropic",
        "duration_h": "0.05",
        "step_s": "60",
    }
    params.update(overrides)
    return params


def _extract_config(html):
    match = re.search(r"data-config='(.*?)'\s+cesium-token", html) or re.search(r"data-config='(.*?)'", html)
    assert match, "data-config attribute not found in rendered point analysis page"
    return json.loads(match.group(1).replace("&#39;", "'").replace("&amp;", "&"))


@pytest.mark.parametrize(("lat", "lon", "alt_km"), CASES)
def test_web_fixed_point_sends_wgs84_ecef_metres(monkeypatch, lat, lon, alt_km):
    sent = []

    def _rf_log(sat_data, ground_lat_deg, ground_lon_deg, rf_params, **kwargs):
        sent.append(sat_data)
        return {"columns": RF_COLUMNS, "rows": [[EPOCH, "FIXED_SAT", -95.0]]}

    monkeypatch.setattr(sp, "_radio_rf_log_http", _rf_log)
    params = _params(fixed_sat_lat=str(lat), fixed_sat_lon=str(lon), fixed_sat_alt_km=str(alt_km))
    with APP.test_client() as client:
        prepared = client.get("/view", query_string={**params, "prepare": "1"}).get_json()
        assert prepared.get("ready") is True, prepared
        ready = client.get("/view", query_string={**params, "ready": "1", "run_id": prepared["run_id"]})
    assert ready.status_code == 200

    assert len(sent) == 1
    assert [s["id"] for s in sent[0]] == ["FIXED_SAT"]
    positions = sent[0][0]["positions"]
    start = dt.datetime.fromisoformat(positions[0].replace("Z", "+00:00"))
    assert_wgs84_records(positions, lat, lon, alt_km, start, 60, None)

    # The viewer draws the same positions that went to Radio.
    config = _extract_config(ready.data.decode("utf-8"))
    assert [s["id"] for s in config["satellites"]] == ["FIXED_SAT"]
    assert config["satellites"][0]["positions"] == positions


# ---- Source check: neither producer builds the spherical model ----


def _calls(func):
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    return {
        node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    }


def test_cli_fixed_producer_uses_shared_wgs84():
    calls = _calls(cli_engine._setup_fixed)
    assert "geodetic_to_ecef" in calls
    assert "latlon_to_ecef" not in calls


def test_web_fixed_producer_uses_shared_wgs84():
    source = inspect.getsource(sp.view)
    start = source.index('fixed_sat_lat = _get_float(params, "fixed_sat_lat"')
    end = source.index('"id": "FIXED_SAT"', start)
    branch = source[start:end]
    assert "geodetic_to_ecef(" in branch
    assert "latlon_to_ecef(" not in branch


# ---- Propagated sources: Walker, GEO, TLE/live (U01; spec T1 sources, 26 Nov) ----
#
# Batch Point sends the Constellation engine's ECEF metre records to Radio as
# they came (Q2: supplied ECEF stays authoritative there). Coverage and Live
# Point send each satellite's latitude, longitude and height.

ENGINE_FLAT = [
    "2026-11-26T00:00:00Z",
    4123456.789,
    -2345678.901,
    4987654.321,
    -1234.5,
    6543.25,
    789.125,
    "2026-11-26T00:01:00Z",
    4100000.5,
    -2300000.25,
    5000000.125,
    -1200.0,
    6500.5,
    800.75,
]


def _engine_build(**_kwargs):
    return {
        "period_s": 5760.0,
        "start_iso": "2026-11-26T00:00:00Z",
        "sat_payload": [{"id": "SRC-1", "positions": list(ENGINE_FLAT)}],
        "plane_meta": [],
        "ring_series": [],
    }


@pytest.fixture
def wire(monkeypatch):
    """Capture engine requests at the HTTP boundary (engine_client._post_async/_post_sync)."""
    import copy

    import engine_client

    sent = []

    def fake_post(base_url, path, payload, **kwargs):
        sent.append((path, copy.deepcopy(payload)))
        if path == "/jobs/coverage":
            return {"points": [], "bounds": {}}
        return {"columns": ["timestamp", "sat_id"], "rows": []}

    monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(engine_client, "is_radio_available", lambda: True)
    monkeypatch.setattr(engine_client, "_post_async", fake_post)
    monkeypatch.setattr(engine_client, "_post_sync", fake_post)
    monkeypatch.setattr(engine_client, "_rf_to_payload", lambda rf: dict(rf))
    return sent


@pytest.mark.parametrize(
    ("mode", "c_params", "builder"),
    [
        ("synthetic", {"num_planes": 1, "sats_per_plane": 1}, "_constellation_build_http"),
        (
            "geo",
            {"source": "manual", "satellites": [{"name": "SRC-1", "lon": 83.0, "inc": 2.0}]},
            "_constellation_geo_build_http",
        ),
        ("live", {"constellation": 52, "max_sats": 1}, "_constellation_live_build_http"),
    ],
)
def test_cli_point_sends_engine_ecef_records_unchanged(monkeypatch, wire, tmp_path, mode, c_params, builder):
    monkeypatch.setattr(cli_engine, builder, _engine_build)
    c_params = {**c_params, "duration_h": 0.05, "step_s": 60}
    config = {"analysis": {"mode": "point", "point": {}}, "constellation": {"mode": mode, mode: c_params}}
    epoch = dt.datetime(2026, 11, 26, tzinfo=dt.timezone.utc)
    setup = {"synthetic": cli_engine._setup_synthetic, "geo": cli_engine._setup_geo, "live": cli_engine._setup_live}
    state = setup[mode](config, c_params, epoch, "point", lambda _msg: None)
    rf = {"rf_schema_version": 2, "clutter_mode": "disabled", "clutter_percentile": None}
    cli_engine.run_point_analysis(state, config, rf, {"lat": 45.0, "lon": 77.0, "min_el": 10}, tmp_path)

    (body,) = [b for p, b in wire if p == "/jobs/rf-log"]
    assert body["satellites"] == [{"id": "SRC-1", "positions": ENGINE_FLAT}]


@pytest.mark.parametrize(
    ("const_mode", "extra", "builder"),
    [
        ("synthetic", {"num_planes": "1", "sats_per_plane": "1"}, "_constellation_build_http"),
        (
            "geo",
            {"geo_source": "manual", "geo_satellites_json": json.dumps([{"name": "SRC-1", "lon": 83.0, "inc": 2.0}])},
            "_constellation_geo_build_http",
        ),
    ],
)
def test_web_point_sends_engine_ecef_records_unchanged(monkeypatch, const_mode, extra, builder):
    sent = []

    def _rf_log(sat_data, ground_lat_deg, ground_lon_deg, rf_params, **kwargs):
        sent.append(sat_data)
        return {"columns": RF_COLUMNS, "rows": []}

    monkeypatch.setattr(sp, "_radio_rf_log_http", _rf_log)
    monkeypatch.setattr(sp, builder, _engine_build)
    params = _params(const_mode=const_mode, **extra)
    if const_mode == "geo":
        params["duration_h"] = "0.1"  # GEO Point's minimum
    with APP.test_client() as client:
        prepared = client.get("/view", query_string={**params, "prepare": "1"}).get_json()
    assert prepared.get("ready") is True, prepared
    (sat_data,) = sent
    assert [s["positions"] for s in sat_data] == [ENGINE_FLAT]


def test_cli_coverage_sends_the_geographic_state(wire):
    geographic = {
        "id": "SRC-1",
        "name": "SRC-1",
        "lat": 45.0,
        "lon": 77.0,
        "alt_km": 550.0,
        "vel_x": -1234.5,
        "vel_y": 6543.25,
        "vel_z": 789.125,
    }
    iso = dt.datetime(2026, 11, 26, tzinfo=dt.timezone.utc).isoformat()
    state = cli_engine.ConstellationState(precomputed_positions={iso: [dict(geographic)]})
    cli_engine.compute_coverage_timestep(
        state,
        dt.datetime(2026, 11, 26, tzinfo=dt.timezone.utc),
        {},
        {"lat": 45.0, "lon": 77.0, "side_length_km": 200, "granularity_km": 50, "min_el": 10},
        None,
    )
    (body,) = [b for p, b in wire if p == "/jobs/coverage"]
    assert body["satellites"] == [geographic]
    assert not any(k.startswith("ecef") or k == "positions" for k in body["satellites"][0])


@pytest.mark.parametrize(
    ("mode", "endpoint", "alt_km"),
    [
        ("synthetic", "_constellation_positions_http", 550.0),
        ("geo", "_constellation_geo_positions_http", 35786.0),
        ("live", None, 550.0),
    ],
    ids=["walker", "manual-geo", "tle"],
)
def test_web_coverage_sends_each_propagated_geographic_state_in_m_s(monkeypatch, tmp_path, mode, endpoint, alt_km):
    lat, lon = 45.0, 77.0
    velocity = (-1234.5, 6543.25, 789.125)
    geographic = {
        "lat": lat, "lon": lon, "alt_km": alt_km,
        "vel_x": velocity[0], "vel_y": velocity[1], "vel_z": velocity[2],
    }
    producer_calls = []
    sent = []

    def positions(*, timesteps, client_sat_ids, **_kwargs):
        (sat_id,) = client_sat_ids
        producer_calls.append(sat_id)
        state = {"id": sat_id, "name": "WP6 witness", "motion": "propagated", **geographic}
        return {ts: [dict(state)] for ts in timesteps}

    if endpoint:
        monkeypatch.setattr(sp, endpoint, positions)
    else:
        # Exercise the web TLE branch and its km/s -> m/s conversion. Replace
        # the catalog fetch and TEME transformation with deterministic input.
        tle = {"norad_id": 25544, "satname": "WP6 witness", "line1": "L1", "line2": "L2"}
        satrec = SimpleNamespace(error=0, sgp4=lambda *_: (0, (1, 2, 3), (4, 5, 6)))
        monkeypatch.setattr(sp, "_constellation_fetch_tles_http", lambda *_: [tle])
        monkeypatch.setattr(sp, "Satrec", SimpleNamespace(twoline2rv=lambda *_: satrec))

        def earth_relative(*_args):
            producer_calls.append("25544")
            ecef_km = tuple(x / 1000 for x in wgs84_ecef_m(lat, lon, alt_km * 1000))
            return ecef_km, tuple(v / 1000 for v in velocity)

        monkeypatch.setattr(sp, "_teme_state_to_ecef", earth_relative)

    def radio_coverage(*, satellites, **_kwargs):
        sent.append([dict(satellite) for satellite in satellites])
        return sp.GridResult(
            [{"lat": lat, "lon": lon, "rx": -95.0, "sat_id": satellites[0]["id"]}],
            {"south": lat, "north": lat, "west": lon, "east": lon, "latSteps": 1, "lonSteps": 1},
        )

    monkeypatch.setattr(sp, "_radio_coverage_http", radio_coverage)
    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(sp, "BASE_DIR", tmp_path)
    params = _params(
        const_mode=mode,
        analysis_mode="coverage",
        prepare="1",
        num_planes="1",
        sats_per_plane="1",
        geo_source="manual",
        geo_satellites_json=json.dumps([{"name": "WP6 witness", "lon": 77.0, "inc": 48.0}]),
        cov_lat="45",
        cov_lon="77",
        cov_side="20",
        grid_granularity="10",
        duration_h="0.1",
        coverage_duration_h="0.1",
        coverage_step_s="360",
        step_s="360",
    )
    user_id = f"a0-web-coverage-state-{mode}"
    try:
        with APP.test_client() as client:
            with client.session_transaction() as session:
                session["user"] = {"sub": user_id}
            response = client.get("/globe", query_string=params)
    finally:
        sp._USER_STATES.pop(user_id, None)

    assert response.status_code == 200 and response.get_json().get("ready") is True, response.get_json()
    assert producer_calls
    assert sent
    for (satellite,) in sent:
        assert (satellite["lat"], satellite["lon"]) == pytest.approx((lat, lon), abs=1e-6, rel=0)
        # The TLE path converts ECEF back to geodetic. The older Shared inverse
        # differs by a few millimetres at this point, so allow 1 cm for TLE height.
        altitude_tolerance_km = 1e-5 if mode == "live" else 1e-6
        assert satellite["alt_km"] == pytest.approx(alt_km, abs=altitude_tolerance_km, rel=0)
        assert (satellite["vel_x"], satellite["vel_y"], satellite["vel_z"]) == pytest.approx(velocity, abs=1e-9, rel=0)


def test_live_point_sends_the_geographic_state(wire, tmp_path):
    satellites = [
        {
            "id": "SRC-1",
            "name": "SRC-1",
            "lat": 45.0,
            "lon": 77.0,
            "alt_km": 550.0,
            "vel_x": -1234.5,
            "vel_y": 6543.25,
            "vel_z": 789.125,
        }
    ]
    sp.write_point_analysis_live_csv(
        satellites,
        45.0153,
        77.0,
        "2026-11-26T00:00:00Z",
        tmp_path / "point_analysis.csv",
        {"rf_schema_version": 2, "clutter_mode": "disabled", "clutter_percentile": None},
        write=False,
    )
    (body,) = [b for p, b in wire if p == "/utils/point-analysis-bulk"]
    assert body["satellites"] == satellites


# Coverage from each propagated source: run_coverage sends the Constellation engine's
# geographic state, with its m/s velocity, to Radio unchanged (Q2). Fixed is tested above.
COVERAGE_SOURCES = [
    (
        "synthetic",
        {
            "mode": "synthetic",
            "planes": 1,
            "sats_per_plane": 1,
            "alt_km": 550.0,
            "inc_deg": 53.0,
            "raan_spacing_deg": 0.0,
            "phase_offset_deg": 0.0,
            "pattern": "delta",
            "epoch_iso": "2026-11-26T00:00:00+00:00",
        },
        "_constellation_positions_http",
    ),
    (
        "geo",
        {"mode": "geo", "satellites": [{"name": "SRC-1", "lon": 83.0, "inc": 2.0}]},
        "_geo_positions_with_canonical_ids",
    ),
    (
        "live",
        {"mode": "live", "category_id": 52, "max_sats": 1, "tle_source": "celestrak"},
        "_constellation_live_positions_http",
    ),
]


@pytest.mark.parametrize(("source", "c_params", "producer"), COVERAGE_SOURCES, ids=[s[0] for s in COVERAGE_SOURCES])
def test_cli_coverage_from_each_source_sends_the_engine_geographic_state(
    monkeypatch, wire, tmp_path, source, c_params, producer
):
    epoch = dt.datetime(2026, 11, 26, tzinfo=dt.timezone.utc)
    state_row = {
        "id": "SRC-1",
        "name": "SRC-1",
        "lat": 45.0,
        "lon": 77.0,
        "alt_km": 550.0 if source != "geo" else 35786.0,
        "vel_x": -1234.5,
        "vel_y": 6543.25,
        "vel_z": 789.125,
    }
    calls = []

    def fake_producer(*args, **kwargs):
        timesteps = kwargs.get("timesteps") or args[-1]
        calls.append(list(timesteps))
        return {iso: [dict(state_row)] for iso in timesteps}

    monkeypatch.setattr(cli_engine, producer, fake_producer)
    state = cli_engine.ConstellationState(epoch=epoch, source=source, constellation_params=dict(c_params))
    cli_engine.run_coverage(
        state,
        {},
        {"rf_schema_version": 2, "clutter_mode": "disabled", "clutter_percentile": None},
        {
            "lat": 45.0,
            "lon": 77.0,
            "side_length_km": 200,
            "granularity_km": 50,
            "min_el": 10,
            "duration_h": 0.0,
            "step_s": 30,
        },
        tmp_path,
    )

    assert len(calls) == 1
    bodies = [b for p, b in wire if p == "/jobs/coverage"]
    assert bodies and all(b["satellites"] == [state_row] for b in bodies)
    assert not any(k.startswith("ecef") or k == "positions" for k in bodies[0]["satellites"][0])
