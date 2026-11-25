"""A GUI GEO run stops when the engine leaves out a configured satellite (C-3).

Coverage CSV spec of 22 Nov 2026 (3f99fb7), section 5.11 "Missing satellite or time
step in the engine response" and the known issue "Missing satellite in a GUI
multi-beam run": a GEO run requires every configured satellite at each time step,
whatever the pointing mode. Before this change the GUI multi-beam run evaluated the
first satellite that came back, so a missing geo-slot-0 gave beams of geo-slot-1.
Walker and live runs in nadir pointing keep their tolerance of a dropped satellite.
"""

from __future__ import annotations

import json

import pytest

import satellite_planner as sp
from engine_client import GridResult

EPOCH_ISO = "2026-01-01T00:00:00+00:00"
TWO_GEO = [{"name": "INSAT-3DR", "lon": 74.0, "inc": 0.0}, {"name": "GEO-2", "lon": 83.0, "inc": 0.0}]
BOUNDS = {"west": 76.0, "east": 78.0, "south": 11.0, "north": 13.0, "latSteps": 1, "lonSteps": 1}


def geo_rows(satellites, timesteps, client_sat_ids):
    rows = [
        {
            "id": sat["name"],
            "name": sat["name"],
            "lat": 0.0,
            "lon": float(sat["lon"]),
            "alt_km": 35786.0,
            "vel_x": 0.0,
            "vel_y": 0.0,
            "vel_z": 0.0,
            "client_sat_id": client_sat_ids[index],
        }
        for index, sat in enumerate(satellites)
    ]
    return {ts: [dict(row) for row in rows] for ts in timesteps}


def without_slot(slot_id):
    def geo_positions(satellites, epoch_iso, timesteps, client_sat_ids=None, **kwargs):
        rows = geo_rows(satellites, timesteps, client_sat_ids)
        return {ts: [r for r in value if r["client_sat_id"] != slot_id] for ts, value in rows.items()}

    return geo_positions


def no_rows_for_the_time_step(satellites, epoch_iso, timesteps, client_sat_ids=None, **kwargs):
    return {}


def multibeam_params(**overrides):
    params = {
        "const_mode": "geo",
        "analysis_mode": "coverage",
        "prepare": "1",
        "geo_source": "manual",
        "geo_satellites_json": json.dumps(TWO_GEO),
        "epoch": EPOCH_ISO,
        "multibeam_enabled": "1",
        "multibeam_json": json.dumps([{"label": "B1", "target_lat": 12.0, "target_lon": 77.0, "freq_group": 1}]),
        "freq_reuse_factor": "1",
        "multibeam_bandwidth_mhz": "500",
        "cov_lat": "12",
        "cov_lon": "77",
        "cov_side": "200",
        "grid_granularity": "100",
        "min_el_deg": "10",
        "duration_h": "0.1",
        "step_s": "60",
        "frequency": "12",
        "eirp": "70",
        "rx_gain": "0",
        "beamwidth": "3",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
    }
    params.update(overrides)
    return params


def run_globe(monkeypatch, tmp_path, user, params):
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(sp, "load_country_boundary", lambda *a, **k: None)
    monkeypatch.setattr(sp, "load_city_boundary", lambda *a, **k: None)
    sp._USER_STATES.pop(user, None)
    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": user}
        response = client.get("/globe", query_string=params)
    sp._USER_STATES.pop(user, None)
    return response


def written_grid_files(tmp_path):
    return sorted(p.name for p in tmp_path.rglob("*.csv") if p.name in {"coverage_grid.csv", "multibeam_cinr.csv"})


@pytest.mark.parametrize(
    ("geo_positions", "missing"),
    [
        pytest.param(without_slot("geo-slot-0"), ["geo-slot-0"], id="slot-0-missing"),
        pytest.param(no_rows_for_the_time_step, ["geo-slot-0", "geo-slot-1"], id="time-step-without-rows"),
    ],
)
def test_gui_geo_multibeam_run_stops_when_a_configured_satellite_is_missing(
    monkeypatch, tmp_path, geo_positions, missing
):
    engine_calls = []
    monkeypatch.setattr(sp, "_constellation_geo_positions_http", geo_positions)
    monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", lambda **kwargs: engine_calls.append(kwargs))

    response = run_globe(monkeypatch, tmp_path, "c3-gui-multibeam", multibeam_params())

    body = response.get_json()
    assert response.status_code == 500, body
    (error,) = body["errors"]
    assert error["code"] == "coverage_propagation_failed"
    for sat_id in missing:
        assert sat_id in error["message"]
    # The run stopped before the CINR engine: no beam of another satellite, no file.
    assert engine_calls == []
    assert written_grid_files(tmp_path) == []


def test_gui_geo_multibeam_run_with_every_satellite_evaluates_slot_zero(monkeypatch, tmp_path):
    evaluated = []

    def fake_multibeam(**kwargs):
        evaluated.append(kwargs)
        return GridResult([], dict(BOUNDS))

    monkeypatch.setattr(
        sp,
        "_constellation_geo_positions_http",
        lambda satellites, epoch_iso, timesteps, client_sat_ids=None, **k: geo_rows(
            satellites, timesteps, client_sat_ids
        ),
    )
    monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", fake_multibeam)

    response = run_globe(monkeypatch, tmp_path, "c3-gui-multibeam-ok", multibeam_params())

    assert response.status_code == 200, response.get_json()
    (request,) = evaluated
    assert request["sat_lon"] == 74.0  # geo-slot-0 (INSAT-3DR), the first configured satellite


def test_walker_nadir_run_keeps_its_tolerance_of_a_dropped_satellite(monkeypatch, tmp_path):
    """The GEO rule does not reach Walker runs: in nadir pointing a dropped satellite
    is still tolerated, as before."""

    def walker_positions(*, timesteps, client_sat_ids=None, **kwargs):
        rows = [
            {
                "id": sat_id,
                "client_sat_id": sat_id,
                "lat": 10.0,
                "lon": 70.0 + index,
                "alt_km": 550.0,
                "vel_x": 7.5,
                "vel_y": 0.0,
                "vel_z": 0.0,
            }
            for index, sat_id in enumerate(client_sat_ids)
        ]
        return dict.fromkeys(timesteps, rows[1:])  # the first satellite is dropped

    monkeypatch.setattr(sp, "_constellation_positions_http", walker_positions)
    sp._USER_STATES.pop("c3-walker", None)
    us = sp.get_user_state("c3-walker")
    us.constellation_params = {
        "mode": "synthetic",
        "planes": 1,
        "sats_per_plane": 2,
        "alt_km": 550.0,
        "inc_deg": 53.0,
        "raan_spacing_deg": 0.0,
        "phase_offset_deg": 0.0,
        "pattern": "walker",
        "epoch_iso": EPOCH_ISO,
    }
    try:
        rows = sp.propagate_satellite_positions(
            sp._dt.datetime.fromisoformat(EPOCH_ISO), user_id="c3-walker", pointing_mode="nadir"
        )
    finally:
        sp._USER_STATES.pop("c3-walker", None)
    assert len(rows) == 1
