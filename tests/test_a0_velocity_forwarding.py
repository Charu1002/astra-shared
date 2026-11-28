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
import json
import math

import pytest

import cli_engine
import engine_client
import satellite_planner as sp
from cli_engine import ConstellationState
from engine_client import GridResult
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


# ---- Web GEO Footprint (manual/preset): one full-run engine call (§7.7 item 3) ----

GEO_USER = "geo-footprint-user"


def _geo_velocity_scale(sat_index, tick):
    return 1.0 + 0.1 * sat_index + 0.01 * tick


class GeoEngine:
    """Fake /jobs/geo-constellation, scheduled like the real engine, with knobs for faults."""

    def __init__(self):
        self.calls = []
        self.mutate = None  # function(payload) -> payload
        self.fail = False

    def __call__(self, satellites, duration_h, step_s, epoch_iso, **kwargs):
        self.calls.append(
            {
                "satellites": copy.deepcopy(satellites),
                "duration_h": duration_h,
                "step_s": step_s,
                "epoch_iso": epoch_iso,
            }
        )
        if self.fail:
            return None
        start = dt.datetime.fromisoformat(epoch_iso.replace("Z", "+00:00")).replace(microsecond=0)
        total = int(math.ceil(max(1.0, duration_h * 3600.0) / max(1.0, step_s)))
        payload = []
        for idx, sat in enumerate(satellites):
            lon = math.radians(float(sat["lon"]))
            positions = []
            for k in range(total + 1):
                iso = (start + dt.timedelta(seconds=step_s * k)).isoformat().replace("+00:00", "Z")
                # A slowly inclined orbit: z grows with k so each tick has its own latitude.
                z = 1000.0 * k * (idx + 1)
                # Each satellite and tick has its own velocity, so a swapped or reused state shows.
                velocity = [v * _geo_velocity_scale(idx, k) for v in V_M_S]
                positions += [iso, 42164000.0 * math.cos(lon), 42164000.0 * math.sin(lon), z, *velocity]
            payload.append({"id": sat["name"], "positions": positions})
        result = {
            "period_s": 86164.0905,
            "start_iso": start.isoformat(),
            "sat_payload": payload,
            "plane_meta": [],
            "ring_series": [],
        }
        return self.mutate(result) if self.mutate else result


@pytest.fixture
def geo_route(monkeypatch, tmp_path):
    engine = GeoEngine()
    footprint_calls = []

    def fake_footprint(satellites, rf_params, threshold_dbm, timestamp_iso, **kwargs):
        footprint_calls.append((timestamp_iso, copy.deepcopy(satellites)))
        return {"footprints": [], "clutter_counts": {"total": 0, "data_unavailable": 0}}

    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
    monkeypatch.setattr(sp, "_radio_footprint_http", fake_footprint)
    monkeypatch.setattr(sp, "_write_all_footprints_csv", lambda *a, **k: None)
    monkeypatch.setattr(sp, "_constellation_geo_build_http", engine)

    def run(geo_sats=None, **overrides):
        sp.APP.config["TESTING"] = True
        sp._USER_STATES.pop(GEO_USER, None)
        client = APP.test_client()
        with client.session_transaction() as flask_session:
            flask_session["user"] = {"sub": GEO_USER}
        params = {
            "analysis_mode": "footprint",
            "prepare": "1",
            "const_mode": "geo",
            "geo_source": "manual",
            "geo_satellites_json": json.dumps(geo_sats or [{"name": "GSAT-A", "lon": 83.0, "inc": 2.0}]),
            "eirp_dbw": "70",
            "rx_gain_dbi": "0",
            "frequency_ghz": "12",
            "antenna_model": "gaussian",
            "beamwidth_deg": "4.5",
            "rf_schema_version": "1",
            "clutter_mode": "disabled",
            "rx_power_threshold_dbm": "-110",
            "rx_power_threshold_explicit": "1",
            "epoch": "2026-11-26T00:00:00Z",
            "footprint_duration_h": "0.1",
            "footprint_step_s": "120",
        }
        params.update(overrides)
        params = {k: v for k, v in params.items() if v is not None}
        resp = client.get("/footprint", query_string=params)
        return resp, sp.get_user_state(GEO_USER)

    run.engine = engine
    run.footprints = footprint_calls
    return run


def _ok(resp):
    assert resp.status_code in (200, 302), resp.get_data(as_text=True)[:400]


def _failed_before_rf(resp, state, run, status, text):
    assert resp.status_code == status, resp.get_data(as_text=True)[:400]
    assert text in resp.get_json()["error"]
    assert state.progress.error and text in state.progress.error
    assert run.footprints == []  # nothing reached Radio
    assert not state.precomputed_footprints


def test_geo_footprint_normalizes_start_and_makes_one_full_run_call(geo_route):
    # A fractional start in +05:30 is 2026-11-26T00:00:00.750Z -> whole second 00:00:00Z.
    resp, state = geo_route(epoch="2026-11-26T05:30:00.750+05:30", footprint_duration_h="0.1", footprint_step_s="120")
    _ok(resp)
    (call,) = geo_route.engine.calls
    start = dt.datetime(2026, 11, 26, tzinfo=dt.timezone.utc)
    assert dt.datetime.fromisoformat(call["epoch_iso"]) == start
    assert (call["duration_h"], call["step_s"]) == (0.1, 120.0)
    labels = [ts for ts, _ in sorted(geo_route.footprints)]
    expected = [(start + dt.timedelta(seconds=120 * i)).isoformat() for i in range(3)]
    assert labels == expected
    assert [f["timestamp"] for f in state.precomputed_footprints] == expected
    assert state.constellation_epoch == start


def test_geo_footprint_sends_each_tick_its_own_state_in_km_s(geo_route):
    sats = [{"name": "GSAT-A", "lon": 83.0, "inc": 2.0}, {"name": "GSAT-B", "lon": 74.0, "inc": 1.0}]
    resp, _ = geo_route(sats)
    _ok(resp)
    by_label = dict(geo_route.footprints)
    assert len(by_label) == 3
    for i, (_label, satellites) in enumerate(sorted(by_label.items())):
        assert [s["id"] for s in satellites] == ["GSAT-A", "GSAT-B"]
        for idx, sat in enumerate(satellites):
            want = tuple(v * _geo_velocity_scale(idx, i) / 1000.0 for v in V_M_S)
            assert _velocity(sat) == _approx(want)
            # The engine moved each satellite between ticks; tick i carries its own latitude.
            lat = math.degrees(math.atan2(1000.0 * i * (idx + 1), 42164000.0))
            assert sat["lat"] == pytest.approx(lat, abs=1e-3)
            assert sat["alt_km"] == pytest.approx(35786.0, abs=10.0)


def test_geo_footprint_outgoing_names_are_the_lookup_keys(geo_route):
    sats = [{"lon": 83.0, "inc": 0.0}, {"name": "Second", "lon": 74.0, "inc": 0.0}]
    resp, _ = geo_route(sats)
    _ok(resp)
    (call,) = geo_route.engine.calls
    assert [s["name"] for s in call["satellites"]] == ["GEO-1", "Second"]  # today's fallback name
    assert [s["id"] for s in geo_route.footprints[0][1]] == ["GEO-1", "Second"]


def test_geo_footprint_accepts_reordered_response_and_surplus_end_state(geo_route):
    def shuffle(result):
        for sat in result["sat_payload"]:
            rows = [sat["positions"][i : i + 7] for i in range(0, len(sat["positions"]), 7)]
            sat["positions"] = [v for row in reversed(rows) for v in row]
        result["sat_payload"].reverse()
        return result

    geo_route.engine.mutate = shuffle
    sats = [{"name": "GSAT-A", "lon": 83.0, "inc": 2.0}, {"name": "GSAT-B", "lon": 74.0, "inc": 1.0}]
    resp, state = geo_route(sats)
    _ok(resp)
    assert len(state.precomputed_footprints) == 3
    for _, satellites in geo_route.footprints:
        assert [s["id"] for s in satellites] == ["GSAT-A", "GSAT-B"]


def test_geo_footprint_keeps_40_engine_states_for_39_ticks(geo_route):
    # 6.5 h at 600 s: the engine samples 0..39 (40 states); the viewer schedules 39 ticks.
    resp, state = geo_route(footprint_duration_h="6.5", footprint_step_s="600")
    _ok(resp)
    (call,) = geo_route.engine.calls
    assert call["step_s"] == 600.0
    states = geo_route.engine(**call)["sat_payload"][0]["positions"]
    assert len(states) // 7 == 40
    assert len(geo_route.footprints) == 39 == len(state.precomputed_footprints)
    labels = sorted(ts for ts, _ in geo_route.footprints)
    assert (
        labels[-1] == (dt.datetime(2026, 11, 26, tzinfo=dt.timezone.utc) + dt.timedelta(seconds=600 * 38)).isoformat()
    )


def test_geo_footprint_keeps_a_valid_fractional_step(geo_route):
    resp, state = geo_route(footprint_duration_h="0.01", footprint_step_s="10.5")
    _ok(resp)
    assert geo_route.engine.calls[0]["step_s"] == 10.5
    start = dt.datetime(2026, 11, 26, tzinfo=dt.timezone.utc)
    assert [f["timestamp"] for f in state.precomputed_footprints] == [
        (start + dt.timedelta(seconds=10.5 * i)).isoformat() for i in range(3)
    ]


def test_geo_footprint_omitted_duration_keeps_the_quarter_hour_default(geo_route):
    resp, state = geo_route(footprint_duration_h=None, footprint_step_s="300")
    _ok(resp)
    assert geo_route.engine.calls[0]["duration_h"] == 0.25
    assert len(state.precomputed_footprints) == 3


@pytest.mark.parametrize(
    "field, value",
    [
        ("footprint_duration_h", "0"),
        ("footprint_duration_h", "0.0"),
        ("footprint_duration_h", "-1"),
        ("footprint_duration_h", "nan"),
        ("footprint_duration_h", "inf"),
        ("footprint_duration_h", "abc"),
        ("footprint_duration_h", ""),
        ("footprint_step_s", "0"),
        ("footprint_step_s", "0.5"),
        ("footprint_step_s", "nan"),
        ("footprint_step_s", "-inf"),
        ("footprint_step_s", "x"),
    ],
)
def test_geo_footprint_rejects_invalid_explicit_timing_before_dispatch(geo_route, field, value):
    resp, state = geo_route(**{field: value})
    assert resp.status_code == 400, resp.get_data(as_text=True)[:300]
    assert "Footprint" in resp.get_json()["error"]
    assert geo_route.engine.calls == [] and geo_route.footprints == []


def test_geo_footprint_rejects_fallback_id_collision_before_dispatch(geo_route):
    sats = [{"lon": 83.0, "inc": 0.0}, {"name": "GEO-1", "lon": 74.0, "inc": 0.0}]
    resp, state = geo_route(sats)
    assert resp.status_code == 400
    assert "GEO-1" in resp.get_json()["error"]
    assert geo_route.engine.calls == [] and geo_route.footprints == []


def test_geo_footprint_fails_visibly_when_the_engine_fails(geo_route):
    geo_route.engine.fail = True
    resp, state = geo_route()
    _failed_before_rf(resp, state, geo_route, 503, "did not return GEO positions")


def _drop_row(sat_index, row_index):
    def mutate(result):
        flat = result["sat_payload"][sat_index]["positions"]
        del flat[row_index * 7 : row_index * 7 + 7]
        return result

    return mutate


def test_geo_footprint_fails_on_a_missing_intermediate_state(geo_route):
    # Two satellites; GSAT-B has no state at the middle tick.
    geo_route.engine.mutate = _drop_row(1, 1)
    sats = [{"name": "GSAT-A", "lon": 83.0, "inc": 2.0}, {"name": "GSAT-B", "lon": 74.0, "inc": 1.0}]
    resp, state = geo_route(sats)
    _failed_before_rf(resp, state, geo_route, 502, "no state for GEO satellite 'GSAT-B'")


def test_geo_footprint_fails_on_an_equal_count_duplicate_key(geo_route):
    def relabel(result):
        result["sat_payload"][1]["id"] = "GSAT-A"  # same count, B's states now claim to be A's
        return result

    geo_route.engine.mutate = relabel
    sats = [{"name": "GSAT-A", "lon": 83.0, "inc": 2.0}, {"name": "GSAT-B", "lon": 74.0, "inc": 1.0}]
    resp, state = geo_route(sats)
    _failed_before_rf(resp, state, geo_route, 502, "twice")


def test_geo_footprint_rejects_an_extra_in_run_duplicate_with_all_pairs_present(geo_route):
    def repeat_second_tick(result):
        # With 0.1 h at 120 s there are three required ticks per satellite.
        for satellite in result["sat_payload"]:
            del satellite["positions"][3 * 7 :]
        flat = result["sat_payload"][0]["positions"]
        duplicate = flat[7:14]
        duplicate[1] += 1000.0
        flat[14:14] = duplicate
        return result

    geo_route.engine.mutate = repeat_second_tick
    sats = [{"name": "GSAT-A", "lon": 83.0, "inc": 2.0}, {"name": "GSAT-B", "lon": 74.0, "inc": 1.0}]
    resp, state = geo_route(sats)
    _failed_before_rf(resp, state, geo_route, 502, "returned 'GSAT-A' twice at 2026-11-26T00:02:00")


def test_geo_footprint_fails_on_an_equal_count_wrong_key(geo_route):
    def rename(result):
        result["sat_payload"][1]["id"] = "GSAT-C"
        return result

    geo_route.engine.mutate = rename
    sats = [{"name": "GSAT-A", "lon": 83.0, "inc": 2.0}, {"name": "GSAT-B", "lon": 74.0, "inc": 1.0}]
    resp, state = geo_route(sats)
    _failed_before_rf(resp, state, geo_route, 502, "unknown GEO satellite 'GSAT-C'")


def test_geo_footprint_fails_on_a_state_off_the_schedule(geo_route):
    def shift(result):
        flat = result["sat_payload"][0]["positions"]
        flat[7] = "2026-11-26T00:01:00Z"  # tick 1 is 00:02:00
        return result

    geo_route.engine.mutate = shift
    resp, state = geo_route()
    _failed_before_rf(resp, state, geo_route, 502, "not a run time step")


# One engine state is a timestamp and six finite numbers; anything else fails the run
# before a Footprint request instead of reaching Radio as a NaN or impossible satellite.
@pytest.mark.parametrize(
    ("column", "value"),
    [
        (1, float("nan")),  # x
        (2, float("inf")),  # y
        (3, float("-inf")),  # z
        (4, float("nan")),  # vx
        (5, float("inf")),  # vy
        (6, float("nan")),  # vz
        (1, "nan"),
        (1, True),  # a bool is not a coordinate (plan 6.1.1)
        (6, False),
        (2, None),
        pytest.param(1, 10**400, id="coordinate-overflow"),
        pytest.param(0, None, id="missing-timestamp"),
        pytest.param(0, 123, id="numeric-timestamp"),
        pytest.param(0, "0001-01-01T00:00:00+01:00", id="timestamp-overflow"),
    ],
)
def test_geo_footprint_fails_on_a_non_finite_or_bool_state_component(geo_route, column, value):
    def corrupt(result):
        result["sat_payload"][0]["positions"][7 + column] = value  # the middle tick's state
        return result

    geo_route.engine.mutate = corrupt
    resp, state = geo_route()
    _failed_before_rf(resp, state, geo_route, 502, "invalid state for 'GSAT-A'")


@pytest.mark.parametrize("positions", [42, True, {}, None])
def test_geo_footprint_refuses_positions_that_are_not_an_array(geo_route, positions):
    def corrupt(result):
        result["sat_payload"][0]["positions"] = positions
        return result

    geo_route.engine.mutate = corrupt
    resp, state = geo_route()
    _failed_before_rf(resp, state, geo_route, 502, "malformed positions for 'GSAT-A'")


def test_geo_footprint_fails_on_a_state_at_the_earth_centre(geo_route):
    def origin(result):
        flat = result["sat_payload"][0]["positions"]
        flat[8:11] = [0.0, 0.0, 0.0]
        return result

    geo_route.engine.mutate = origin
    resp, state = geo_route()
    _failed_before_rf(resp, state, geo_route, 502, "invalid state for 'GSAT-A'")


@pytest.mark.parametrize("blank", [None, "", "   "], ids=["null", "empty", "spaces"])
def test_geo_footprint_a_blank_or_null_name_takes_the_fallback_id(geo_route, blank):
    sats = [{"name": blank, "lon": 83.0, "inc": 0.0}, {"name": "Second", "lon": 74.0, "inc": 0.0}]
    resp, _ = geo_route(sats)
    _ok(resp)
    (call,) = geo_route.engine.calls
    assert [s["name"] for s in call["satellites"]] == ["GEO-1", "Second"]
    assert [s["id"] for s in geo_route.footprints[0][1]] == ["GEO-1", "Second"]


def test_geo_footprint_a_blank_name_colliding_with_an_explicit_one_is_refused(geo_route):
    sats = [{"name": "", "lon": 83.0, "inc": 0.0}, {"name": "GEO-1", "lon": 74.0, "inc": 0.0}]
    resp, _ = geo_route(sats)
    assert resp.status_code == 400 and geo_route.engine.calls == []


# The legacy GEO multi-beam Footprint is one instant and uses neither the duration nor the
# step (spec D-D), so an invalid value there is not refused; a beam-less multi-beam run
# reaches the ordinary timeline, which refuses it.
@pytest.fixture
def multibeam_route(geo_route, monkeypatch):
    monkeypatch.setattr(
        sp,
        "_radio_multibeam_cinr_http",
        lambda **kwargs: GridResult(
            [{"lat": 12.0, "lon": 77.0, "cinr_db": 10.0}],
            {"min_lat": 11.0, "max_lat": 13.0, "min_lon": 76.0, "max_lon": 78.0},
        ),
    )
    monkeypatch.setattr("csv_writers.write_multibeam_footprint_csv", lambda *a, **k: None)
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda *a, **k: None)
    monkeypatch.setattr(
        sp,
        "_radio_footprint_http",
        lambda *a, **k: {"footprints": [], "clutter_counts": {"total": 0, "data_unavailable": 0}},
    )
    return geo_route


BEAMS = json.dumps([{"label": "B1", "target_lat": 12.0, "target_lon": 77.0}])


@pytest.mark.parametrize(("field", "value"), [("footprint_duration_h", "0"), ("footprint_step_s", "0.5")])
def test_legacy_geo_multibeam_footprint_ignores_an_invalid_unused_timing(multibeam_route, field, value):
    resp, _ = multibeam_route(multibeam_enabled="1", multibeam_json=BEAMS, **{field: value})
    assert resp.status_code in (200, 302), resp.get_data(as_text=True)[:300]
    assert multibeam_route.engine.calls == []  # no timeline request


def test_legacy_geo_multibeam_footprint_uses_current_utc_with_a_historical_epoch(multibeam_route, monkeypatch):
    timestamps = []
    real_stub = sp._radio_footprint_http

    def record_timestamp(satellites, rf_params, threshold_dbm, timestamp_iso, **kwargs):
        timestamps.append(dt.datetime.fromisoformat(timestamp_iso))
        return real_stub(satellites, rf_params, threshold_dbm, timestamp_iso, **kwargs)

    monkeypatch.setattr(sp, "_radio_footprint_http", record_timestamp)
    before = dt.datetime.now(dt.timezone.utc)
    resp, _ = multibeam_route(multibeam_enabled="1", multibeam_json=BEAMS, epoch="2000-01-01T00:00:00Z")
    after = dt.datetime.now(dt.timezone.utc)
    _ok(resp)
    (timestamp,) = timestamps
    assert before <= timestamp <= after
    assert multibeam_route.engine.calls == []


@pytest.mark.parametrize(("field", "value"), [("footprint_duration_h", "0"), ("footprint_step_s", "0.5")])
def test_beamless_geo_multibeam_footprint_still_refuses_an_invalid_timing(multibeam_route, field, value):
    resp, _ = multibeam_route(multibeam_enabled="1", multibeam_json="[]", **{field: value})
    assert resp.status_code == 400, resp.get_data(as_text=True)[:300]
    assert "Footprint" in resp.get_json()["error"]
    assert multibeam_route.engine.calls == []


# Only the documented end-of-window sample may follow the last tick: on the step grid,
# once per satellite, not past the window's end.
def _append_state(offset_s):
    def mutate(result):
        flat = result["sat_payload"][0]["positions"]
        first = dt.datetime.fromisoformat(flat[0].replace("Z", "+00:00"))
        iso = (first + dt.timedelta(seconds=offset_s)).isoformat().replace("+00:00", "Z")
        flat.extend([iso, *flat[-6:]])
        return result

    return mutate


def test_geo_footprint_fails_on_a_duplicated_end_sample(geo_route):
    # 0.1 h at 120 s: ticks 0..2; the engine's one end sample is at 360 s. A second one is a duplicate.
    geo_route.engine.mutate = _append_state(360)
    resp, state = geo_route()
    assert resp.status_code == 502 and "twice" in resp.get_json()["error"]
    assert geo_route.footprints == []


def test_geo_footprint_fails_on_an_off_grid_state_after_the_last_tick(geo_route):
    geo_route.engine.mutate = _append_state(401)
    resp, state = geo_route()
    assert resp.status_code == 502 and "not a run time step" in resp.get_json()["error"]


def test_geo_footprint_fails_on_a_state_past_the_end_of_the_window(geo_route):
    geo_route.engine.mutate = _append_state(960)  # on the 120 s grid, but 600 s after the end
    resp, state = geo_route()
    assert resp.status_code == 502 and "not a run time step" in resp.get_json()["error"]


@pytest.mark.parametrize(("duration_h", "step_s"), [("0.14", "24"), ("0.1", "120"), ("6.5", "600")])
def test_geo_footprint_accepts_the_engines_own_end_sample(geo_route, duration_h, step_s):
    # The engine samples k = 0..ceil(duration / step). At 0.14 h and 24 s that is
    # ceil(21.000000000000004) = 22 in floating point, so its last sample is at 528 s.
    # It is a documented surplus end sample and the run must go on (plan 7.7 item 3).
    resp, state = geo_route(footprint_duration_h=duration_h, footprint_step_s=step_s)
    _ok(resp)
    assert len(state.precomputed_footprints) == max(1, int(float(duration_h) * 3600 / float(step_s)))


def test_geo_footprint_engine_failure_message_names_the_real_cause(geo_route):
    geo_route.engine.fail = True
    resp, _ = geo_route()
    assert "the engine call failed" in resp.get_json()["error"]
    assert "USE_ENGINE_HTTP" not in resp.get_json()["error"]


# ---- CLI Footprint: the saved mask aliases are parsed, then discarded (plan 6.5) ----


@pytest.mark.parametrize("rf", [{"min_el_deg": 20.0, "min_elevation_deg": 20.0}, {"min_el_deg": 10.0}, {}])
def test_cli_footprint_sends_no_elevation_mask(wire, rf):
    state = ConstellationState(precomputed_positions={ISO: [_state()]})
    cli_engine.compute_footprint_timestep(state, EPOCH, {"antenna_model": "gaussian", **rf}, -110.0)

    body = _only(wire, "/jobs/footprint")
    assert "min_el_deg" not in str(body) and "min_elevation_deg" not in str(body)
