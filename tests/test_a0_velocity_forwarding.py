"""U05a: satellite velocity reaches Radio in the unit each request declares (A0 plan §7.7 items 2, 4, 5).

Radio's contract (radio-api.yaml, vel_x): Earth-relative ECEF velocity in m/s
for Coverage, Point Analysis and RF-log requests, and in km/s for Footprint.
The Constellation engine and local SGP4 give m/s. So:

- Point (rf-log), Coverage and Live Point forward the m/s values unchanged;
- CLI Footprint converts m/s to km/s exactly once (it used to send m/s as km/s);
- web Footprint already converts once while parsing; that stays;
- fixed satellites keep the zero-velocity sentinel.

Each case captures the request at the engine-client boundary (`_post_async`),
so the check covers the producer, any rebuild and the HTTP wrapper.
The velocity is asymmetric so a swapped or dropped component shows.
"""

import copy
import datetime as dt
import math

import pytest

import cli_engine
import engine_client
import satellite_planner as sp
from cli_engine import ConstellationState
from satellite_planner import APP

EPOCH = dt.datetime(2026, 11, 26, tzinfo=dt.timezone.utc)
ISO = EPOCH.isoformat()
V_M_S = (7000.0, -1234.5, 250.25)
V_KM_S = (7.0, -1.2345, 0.25025)


def _state(vel=V_M_S):
    return {
        "id": "SAT-1",
        "name": "SAT-1",
        "lat": 45.0,
        "lon": 77.0,
        "alt_km": 550.0,
        "vel_x": vel[0],
        "vel_y": vel[1],
        "vel_z": vel[2],
    }


@pytest.fixture
def wire(monkeypatch):
    """Capture every engine request at the HTTP boundary."""
    sent = []
    results = {
        "/jobs/footprint": {"footprints": []},
        "/jobs/coverage": {"points": [], "bounds": {}},
        "/jobs/rf-log": {"columns": ["timestamp", "sat_id"], "rows": []},
    }

    def fake_post_async(base_url, path, payload, **kwargs):
        sent.append((path, copy.deepcopy(payload)))
        return copy.deepcopy(results[path])

    monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(engine_client, "is_radio_available", lambda: True)
    monkeypatch.setattr(engine_client, "_post_async", fake_post_async)
    # The RF block is not what these tests check.
    monkeypatch.setattr(engine_client, "_rf_to_payload", lambda rf: dict(rf))
    return sent


def _only(sent, path):
    bodies = [body for p, body in sent if p == path]
    assert len(bodies) == 1, (path, [p for p, _ in sent])
    return bodies[0]


def _velocity(sat):
    return (sat["vel_x"], sat["vel_y"], sat["vel_z"])


def _approx(values):
    return pytest.approx(values, rel=1e-15, abs=0.0)


# ---- CLI Footprint: m/s -> km/s exactly once ----


def test_cli_footprint_converts_engine_states_once(wire):
    precomputed = {ISO: [_state()]}
    state = ConstellationState(precomputed_positions=copy.deepcopy(precomputed))
    cli_engine.compute_footprint_timestep(state, EPOCH, {"antenna_model": "gaussian"}, -110.0)

    (sat,) = _only(wire, "/jobs/footprint")["satellites"]
    assert _velocity(sat) == _approx(V_KM_S)
    # Magnitude preserved: 7.1101... km/s, not 7110 km/s and not 0.0071 km/s.
    assert math.hypot(*_velocity(sat)) == pytest.approx(math.hypot(*V_M_S) / 1000.0, rel=1e-15)
    # The stored run states stay in m/s, so a second timestep is not divided again.
    assert state.precomputed_positions == precomputed


def test_cli_footprint_second_call_does_not_divide_again(wire):
    state = ConstellationState(precomputed_positions={ISO: [_state()]})
    cli_engine.compute_footprint_timestep(state, EPOCH, {}, -110.0)
    cli_engine.compute_footprint_timestep(state, EPOCH, {}, -110.0)
    bodies = [body for p, body in wire if p == "/jobs/footprint"]
    assert [_velocity(b["satellites"][0]) for b in bodies] == [_approx(V_KM_S), _approx(V_KM_S)]


def test_cli_footprint_converts_local_propagation_once(wire, monkeypatch):
    # Live/TLE runs propagate locally; propagate_with_velocity returns m/s.
    monkeypatch.setattr(cli_engine, "propagate_with_velocity", lambda sats, t: [_state()])
    state = ConstellationState(satellites=[{"id": "SAT-1", "satrec": object()}])
    cli_engine.compute_footprint_timestep(state, EPOCH, {}, -110.0)
    (sat,) = _only(wire, "/jobs/footprint")["satellites"]
    assert _velocity(sat) == _approx(V_KM_S)


def test_cli_footprint_fixed_satellite_keeps_zero_velocity(wire):
    fixed = cli_engine._setup_fixed({}, {"lat": 10.0, "lon": 80.0, "alt_km": 550.0}, EPOCH, "footprint", print)
    cli_engine.compute_footprint_timestep(fixed, EPOCH, {}, -110.0)
    (sat,) = _only(wire, "/jobs/footprint")["satellites"]
    assert _velocity(sat) == (0.0, 0.0, 0.0)
    assert (sat["lat"], sat["lon"], sat["alt_km"]) == (10.0, 80.0, 550.0)


def test_propagate_with_velocity_reports_m_s():
    # The conversion above is right only if the local propagator gives m/s.
    class _Satrec:
        def sgp4(self, jd, fr):
            r = 6378.137 + 550.0
            return 0, (r, 0.0, 0.0), (0.0, 7.6, 0.0)  # km, km/s (TEME)

    (row,) = cli_engine.propagate_with_velocity([{"id": "S", "satrec": _Satrec()}], EPOCH)
    speed = math.hypot(row["vel_x"], row["vel_y"], row["vel_z"])
    assert 7000.0 < speed < 8000.0  # Earth-relative, m/s


# ---- CLI Coverage and Point: m/s forwarded unchanged ----


def test_cli_coverage_forwards_m_s_unchanged(wire):
    state = ConstellationState(precomputed_positions={ISO: [_state()]})
    cli_engine.compute_coverage_timestep(
        state,
        EPOCH,
        {},
        {"lat": 45.0, "lon": 77.0, "side_length_km": 200, "granularity_km": 50, "min_el": 10},
        None,
    )
    (sat,) = _only(wire, "/jobs/coverage")["satellites"]
    assert _velocity(sat) == V_M_S


def test_cli_point_forwards_m_s_unchanged(wire, tmp_path):
    flat = [ISO, 4000000.0, 3000000.0, 4500000.0, *V_M_S]
    state = ConstellationState(sat_payload=[{"id": "SAT-1", "positions": list(flat)}])
    rf = {"rf_schema_version": 2, "clutter_mode": "disabled", "clutter_percentile": None}
    cli_engine.run_point_analysis(state, {}, rf, {"lat": 45.0, "lon": 77.0, "min_el": 10}, tmp_path)
    (sat,) = _only(wire, "/jobs/rf-log")["satellites"]
    assert sat["positions"] == flat


# ---- Web Footprint: the parser's single conversion stays ----


def test_web_footprint_converts_engine_states_once(monkeypatch, tmp_path):
    sent = []

    def fake_footprint(satellites, rf_params, threshold_dbm, timestamp_iso, **kwargs):
        sent.append(copy.deepcopy(satellites))
        return {"footprints": [], "clutter_counts": {"total": 0, "data_unavailable": 0}}

    def fake_build(**kwargs):
        positions = []
        for i in range(2):
            iso = (EPOCH + dt.timedelta(seconds=300 * i)).isoformat().replace("+00:00", "Z")
            positions += [iso, 4000000.0, 3000000.0, 4500000.0, *V_M_S]
        return {"sat_payload": [{"id": "SAT-1", "positions": positions}], "plane_meta": [], "ring_series": []}

    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
    monkeypatch.setattr(sp, "_radio_footprint_http", fake_footprint)
    monkeypatch.setattr(sp, "_write_all_footprints_csv", lambda *a, **k: None)
    monkeypatch.setattr(sp, "_constellation_build_http", fake_build)

    sp.APP.config["TESTING"] = True
    sp._USER_STATES.pop("velocity-user", None)
    client = APP.test_client()
    with client.session_transaction() as flask_session:
        flask_session["user"] = {"sub": "velocity-user"}
    resp = client.get(
        "/footprint",
        query_string={
            "analysis_mode": "footprint",
            "prepare": "1",
            "const_mode": "synthetic",
            "num_planes": "1",
            "sats_per_plane": "1",
            "eirp_dbw": "70",
            "rx_gain_dbi": "0",
            "frequency_ghz": "12",
            "antenna_model": "gaussian",
            "beamwidth_deg": "4.5",
            "rf_schema_version": "1",
            "clutter_mode": "disabled",
            "footprint_duration_h": "0.1",
            "footprint_step_s": "300",
            "rx_power_threshold_dbm": "-110",
        },
    )
    assert resp.status_code in (200, 302), resp.data[:300]
    assert sent, "no footprint request was made"
    for satellites in sent:
        assert [_velocity(s) for s in satellites] == [_approx(V_KM_S)]
