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
