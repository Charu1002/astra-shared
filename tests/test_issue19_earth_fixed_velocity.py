"""Issue #19: the UI's own producers emit the Earth-relative ECEF velocity.

Every velocity here must equal astra_shared.geo_math.teme_state_to_ecef for the
same TLE and instant, which includes the -omega x r term the old
teme_vel_to_ecef dropped (up to ~505 m/s in LEO). Covered producers:
propagate_satellite_positions (m/s), cli_engine.propagate_with_velocity (m/s),
and the live-footprint prepare and poll payloads (km/s). An IGSO fixture is
included because the radio engine's speed check cannot see GEO-family unit
mistakes.
"""

from __future__ import annotations

import datetime as dt
import math
import subprocess
from pathlib import Path

import pytest
from astra_shared.geo_math import geodetic_to_ecef, teme_state_to_ecef
from sgp4.api import WGS72, Satrec, jday

import cli_engine
import satellite_planner

USER_ID = "test-user"
EPOCH = dt.datetime(2026, 10, 30, 6, 37, 0, tzinfo=dt.timezone.utc)

# Synthetic TLEs at 2026-10-30 06:00 UTC: a 550 km / 53 deg LEO and a 55 deg IGSO.
LEO_TLE = (
    "1 00001U 26001A   26303.25000000  .00000000  00000-0  00000-0 0  9990",
    "2 00001  53.0000  40.0000 0000000   0.0000  30.0000 15.05000000    00",
)
IGSO_TLE = (
    "1 00004U 26001A   26303.25000000  .00000000  00000-0  00000-0 0  9990",
    "2 00004  55.0000  75.0000 0000000   0.0000  10.0000  1.00273791    00",
)


def _expected_state_km(tle, when):
    """(r km, v km/s) Earth-relative ECEF at `when`, computed the way the producers must."""
    sat = Satrec.twoline2rv(*tle, WGS72)
    jd, fr = jday(when.year, when.month, when.day, when.hour, when.minute, when.second + when.microsecond * 1e-6)
    err, r, v = sat.sgp4(jd, fr)
    assert err == 0
    return teme_state_to_ecef(r, v, jd + fr)


def _satrec(tle):
    # The producers build Satrec without an explicit gravity model (WGS72 default).
    return Satrec.twoline2rv(*tle)


@pytest.mark.parametrize("tle", [LEO_TLE, IGSO_TLE], ids=["leo", "igso"])
def test_propagate_satellite_positions_velocity_is_earth_relative(tle):
    """Satellites passed explicitly, so the function does not delegate to the engine."""
    sats = [{"id": "S1", "satnum": 1, "satrec": _satrec(tle)}]
    rows = satellite_planner.propagate_satellite_positions(EPOCH, satellites=sats, user_id=USER_ID)
    assert len(rows) == 1
    row = rows[0]
    _, v_expected = _expected_state_km(tle, EPOCH)
    assert math.dist((row["vel_x"], row["vel_y"], row["vel_z"]), [c * 1000.0 for c in v_expected]) <= 1e-6

    # And it is the time derivative of the ECEF position the same function reports.
    half = dt.timedelta(milliseconds=500)
    before = satellite_planner.propagate_satellite_positions(EPOCH - half, satellites=sats, user_id=USER_ID)[0]
    after = satellite_planner.propagate_satellite_positions(EPOCH + half, satellites=sats, user_id=USER_ID)[0]
    fd = tuple(after[k] - before[k] for k in ("ecef_x", "ecef_y", "ecef_z"))  # m over 1 s
    assert math.dist((row["vel_x"], row["vel_y"], row["vel_z"]), fd) <= 0.5


@pytest.mark.parametrize("tle", [LEO_TLE, IGSO_TLE], ids=["leo", "igso"])
def test_cli_propagate_with_velocity_is_earth_relative(tle):
    sats = [{"id": "S1", "satnum": 1, "satrec": _satrec(tle)}]
    row = cli_engine.propagate_with_velocity(sats, EPOCH)[0]
    _, v_expected = _expected_state_km(tle, EPOCH)
    assert math.dist((row["vel_x"], row["vel_y"], row["vel_z"]), [c * 1000.0 for c in v_expected]) <= 1e-6

    half = dt.timedelta(milliseconds=500)

    def ecef_m(when):
        r = cli_engine.propagate_with_velocity(sats, when)[0]
        return geodetic_to_ecef(r["lat"], r["lon"], r["alt_km"] * 1000.0)

    fd = tuple(a - b for a, b in zip(ecef_m(EPOCH + half), ecef_m(EPOCH - half)))
    assert math.dist((row["vel_x"], row["vel_y"], row["vel_z"]), fd) <= 0.5


# ---------------------------------------------------------------- live footprint prepare / poll


def _client():
    satellite_planner.APP.config["TESTING"] = True
    satellite_planner._USER_STATES.pop(USER_ID, None)
    client = satellite_planner.APP.test_client()
    with client.session_transaction() as flask_session:
        flask_session["user"] = {"sub": USER_ID}
    return client


def _footprint_params():
    return {
        "analysis_mode": "footprint",
        "prepare": "1",
        "eirp_dbw": "70",
        "rx_gain_dbi": "0",
        "frequency_ghz": "17.7",
        "antenna_model": "gaussian",
        "beamwidth_deg": "4.5",
        "additional_losses_db": "2",
        "polarization_loss_db": "0",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "footprint_duration_h": "0.25",
        "footprint_step_s": "300",
        "const_mode": "live",
        "live_constellation": "100",
        "live_source": "category",
        "rx_power_threshold_dbm": "-110",
        "rx_power_threshold_explicit": "1",
    }


@pytest.fixture
def captured_footprints(monkeypatch, tmp_path):
    """Record every satellite payload and timestamp sent to the radio footprint job."""
    calls = []

    def fake_footprint(satellites, rf_params, threshold_dbm, timestamp_iso, **kwargs):
        calls.append({"satellites": [dict(s) for s in satellites], "timestamp": timestamp_iso})
        return {"footprints": [], "clutter_counts": {"total": 0, "data_unavailable": 0}}

    tles = [
        {"norad_id": "1", "satname": "LEO", "line1": LEO_TLE[0], "line2": LEO_TLE[1]},
        {"norad_id": "4", "satname": "IGSO", "line1": IGSO_TLE[0], "line2": IGSO_TLE[1]},
    ]
    monkeypatch.setattr(satellite_planner, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(satellite_planner, "resolve_output_dir", lambda: tmp_path)
    monkeypatch.setattr(satellite_planner, "resolve_run_output_dir", lambda run_id=None: None)
    monkeypatch.setattr(satellite_planner, "_radio_footprint_http", fake_footprint)
    monkeypatch.setattr(satellite_planner, "_write_all_footprints_csv", lambda *a, **k: None)
    monkeypatch.setattr(satellite_planner, "_write_footprint_csv", lambda *a, **k: None)
    monkeypatch.setattr(satellite_planner, "_constellation_fetch_tles_http", lambda *a, **k: tles)
    return calls


_TLE_BY_NAME = {"LEO": LEO_TLE, "IGSO": IGSO_TLE}


def _assert_payload_is_earth_relative_km_s(call):
    when = dt.datetime.fromisoformat(call["timestamp"])
    assert {s["name"] for s in call["satellites"]} == set(_TLE_BY_NAME)
    for sat in call["satellites"]:
        _, v_expected = _expected_state_km(_TLE_BY_NAME[sat["name"]], when)
        sent = (sat["vel_x"], sat["vel_y"], sat["vel_z"])
        assert math.dist(sent, v_expected) <= 1e-9, sat["name"]  # km/s, Earth-relative


def test_live_footprint_prepare_and_poll_send_earth_relative_km_s(captured_footprints):
    client = _client()
    response = client.get("/footprint", query_string=_footprint_params())
    # A successful prepare redirects to the ready view.
    assert response.status_code in (200, 302), response.get_data(as_text=True)[:500]
    assert len(captured_footprints) == 1
    prepare_call = captured_footprints[0]
    _assert_payload_is_earth_relative_km_s(prepare_call)

    # Poll at the same instant: pin the epoch and freeze elapsed time. The poll
    # computes epoch + wall-clock elapsed, so using_saved_epoch alone does not pin it.
    us = satellite_planner.get_user_state(USER_ID)
    us.constellation_epoch = dt.datetime.fromisoformat(prepare_call["timestamp"])
    us.using_saved_epoch = True
    us.footprint_session_start = None
    us.footprint_session_active = True
    response = client.get("/footprint_poll")
    assert response.status_code == 200, response.get_data(as_text=True)[:500]
    assert len(captured_footprints) == 2
    poll_call = captured_footprints[1]
    assert poll_call["timestamp"] == prepare_call["timestamp"]
    _assert_payload_is_earth_relative_km_s(poll_call)

    by_name = {s["name"]: s for s in prepare_call["satellites"]}
    for sat in poll_call["satellites"]:
        p = by_name[sat["name"]]
        assert (sat["vel_x"], sat["vel_y"], sat["vel_z"]) == (p["vel_x"], p["vel_y"], p["vel_z"])


# ---------------------------------------------------------------- old API is gone from this repo


def test_no_teme_vel_to_ecef_left_in_python_sources():
    """Whole-word gate: also catches the multi-line `from ... import (\\n teme_vel_to_ecef as _x,\\n)` form."""
    repo = Path(__file__).resolve().parents[1]
    try:
        out = subprocess.run(
            ["git", "grep", "-n", "-w", "teme_vel_to_ecef", "--", "*.py", ":!tests/test_issue19_earth_fixed_velocity.py"],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        pytest.skip("git not available")
    if out.returncode not in (0, 1):
        pytest.skip(f"git grep unavailable: {out.stderr.strip()}")
    assert out.stdout.strip() == "", out.stdout
