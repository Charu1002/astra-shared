"""Footprint Rx threshold default and no-footprint warning, through /footprint.

The browser always sends rx_power_threshold_dbm (the field is required), so its
presence cannot mean "the user chose it". The form also sends
rx_power_threshold_explicit=1/0; when it is 0 the server applies its own
default -- -115 dBm for GEO, and for Live mode -115 when the satellites sit at
GEO altitude, which only the server can tell. API callers without the flag
keep the old meaning (a non-blank value is explicit).
"""

import html
import json
import math
import re

import pytest
from geo_engine_stub import fake_geo_constellation

import satellite_planner
from satellite_planner import APP

USER_ID = "test-user"
GEO_ALT_KM = 35786.0
LEO_ALT_KM = 550.0


def _client():
    satellite_planner.APP.config["TESTING"] = True
    satellite_planner._USER_STATES.pop(USER_ID, None)
    client = APP.test_client()
    with client.session_transaction() as flask_session:
        flask_session["user"] = {"sub": USER_ID}
    return client


def _params(**overrides):
    params = {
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
    }
    params.update(overrides)
    return params


GEO_MANUAL = {
    "const_mode": "geo",
    "geo_source": "manual",
    "geo_satellites_json": json.dumps([{"name": "GEO-1", "lon": 83.0, "inc": 0.0}]),
}


class _FakeSatrec:
    """SGP4 stand-in: a TLE whose line1 says GEO or LEO sits at that radius."""

    def __init__(self, alt_km):
        self.alt_km = alt_km

    @classmethod
    def twoline2rv(cls, line1, _line2):
        return cls(GEO_ALT_KM if "GEO" in line1 else LEO_ALT_KM)

    def sgp4(self, _jd, _fr):
        r = 6378.137 + self.alt_km
        return 0, (r, 0.0, 0.0), (0.0, math.sqrt(398600.4418 / r), 0.0)


def _tles(*kinds):
    return [{"norad_id": f"{k}-{i}", "satname": f"{k}-{i}", "line1": k, "line2": k} for i, k in enumerate(kinds)]


def _footprint_result(satellites, threshold_dbm, covered):
    return {
        "footprints": [
            {
                "sat_id": sat.get("id", "SAT"),
                "sat_name": sat.get("name", "SAT"),
                "sat_lat": 0.0,
                "sat_lon": 83.0,
                "sat_alt_km": sat.get("alt_km", GEO_ALT_KM),
                "nadir_lat": 0.0,
                "nadir_lon": 83.0,
                "footprint_area_km2": 1.0 if covered(sat) else 0.0,
                "nadir_rx_power_dbm": -110.48,
                "rx_power_threshold_dbm": float(threshold_dbm),
                "boundary": [[0.0, 83.0], [1.0, 83.0], [0.0, 84.0]] if covered(sat) else [],
                "has_footprint": covered(sat),
            }
            for sat in satellites
        ],
        "clutter_counts": {"total": 0, "data_unavailable": 0},
    }


@pytest.fixture
def engine(monkeypatch, tmp_path):
    """Fake radio and constellation engines; records every threshold sent."""
    state = {"thresholds": [], "covered": lambda sat: True}

    def fake_footprint(satellites, rf_params, threshold_dbm, timestamp_iso, **kwargs):
        state["thresholds"].append(float(threshold_dbm))
        return _footprint_result(satellites, threshold_dbm, state["covered"])

    monkeypatch.setattr(satellite_planner, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(satellite_planner, "resolve_output_dir", lambda: tmp_path)
    monkeypatch.setattr(satellite_planner, "_radio_footprint_http", fake_footprint)
    monkeypatch.setattr(satellite_planner, "_write_all_footprints_csv", lambda *args, **kwargs: None)
    monkeypatch.setattr(satellite_planner, "Satrec", _FakeSatrec)
    monkeypatch.setattr(satellite_planner, "_constellation_fetch_tles_http", lambda *a, **k: state["tles"])
    # Ordinary manual/preset GEO Footprint now propagates its satellites (A0 §7.7 item 3).
    monkeypatch.setattr(satellite_planner, "_constellation_geo_build_http", fake_geo_constellation)
    state["tles"] = _tles("GEO")
    return state


def _messages():
    return list(satellite_planner.get_user_state(USER_ID).progress.messages)


def _warnings():
    return [m for m in _messages() if "[Footprint] Warning" in str(m)]


# ---------------------------------------------------------------------------
# Which threshold reaches the engine
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case, overrides, want",
    [
        # Browser-shaped requests: the value is always present, the flag decides.
        ("GEO manual, untouched -110", {**GEO_MANUAL, "rx_power_threshold_dbm": "-110", "rx_power_threshold_explicit": "0"}, -115.0),
        ("GEO manual, user chose -110", {**GEO_MANUAL, "rx_power_threshold_dbm": "-110", "rx_power_threshold_explicit": "1"}, -110.0),
        ("GEO manual, user chose -100", {**GEO_MANUAL, "rx_power_threshold_dbm": "-100", "rx_power_threshold_explicit": "1"}, -100.0),
        ("GEO preset, untouched -110", {"const_mode": "geo", "geo_source": "preset", "geo_preset": "india_insat",
                                         "rx_power_threshold_dbm": "-110", "rx_power_threshold_explicit": "0"}, -115.0),
        ("synthetic, untouched -115", {"const_mode": "synthetic", "num_planes": "1", "sats_per_plane": "1",
                                        "rx_power_threshold_dbm": "-115", "rx_power_threshold_explicit": "0"}, -110.0),
        ("fixed at GEO altitude, untouched", {"const_mode": "fixed", "fixed_sat_lat": "0", "fixed_sat_lon": "83",
                                               "fixed_sat_alt_km": "35786", "rx_power_threshold_dbm": "-110",
                                               "rx_power_threshold_explicit": "0"}, -110.0),
        # API callers that predate the flag
        ("API GEO, no value", {**GEO_MANUAL}, -115.0),
        ("API GEO, value -100", {**GEO_MANUAL, "rx_power_threshold_dbm": "-100"}, -100.0),
        ("API GEO, blank value", {**GEO_MANUAL, "rx_power_threshold_dbm": ""}, -115.0),
    ],
)
def test_threshold_sent_to_the_engine(engine, monkeypatch, case, overrides, want):
    def fake_build(**kwargs):
        return {
            "sat_payload": [{"id": "SAT-1", "positions": ["2026-01-01T00:00:00Z", 42164000.0, 0.0, 0.0, 0, 0, 0]}],
            "plane_meta": [],
            "ring_series": [],
        }

    monkeypatch.setattr(satellite_planner, "_constellation_build_http", lambda **k: fake_build())
    resp = _client().get("/footprint", query_string=_params(**overrides))

    assert resp.status_code == 302, case
    assert engine["thresholds"] and set(engine["thresholds"]) == {want}, (case, engine["thresholds"])


def test_loading_prepare_returns_json_without_consuming_ready_route(engine):
    client = _client()
    resp = client.get(
        "/footprint",
        query_string=_params(
            const_mode="fixed",
            fixed_sat_lat="0",
            fixed_sat_lon="83",
            fixed_sat_alt_km="550",
            rx_power_threshold_dbm="-110",
            rx_power_threshold_explicit="0",
            run_id="footprint-run-json",
        ),
        headers={"X-Astra-Loading-Prepare": "1"},
    )

    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload == {"ready": True, "run_id": "footprint-run-json"}
    prepared = satellite_planner.get_user_state(USER_ID).progress.prepared_footprint_by_run
    assert "footprint-run-json" in prepared


@pytest.mark.parametrize(
    "kinds, explicit, value, want",
    [
        (("GEO", "GEO"), "0", "-110", -115.0),  # GEO Comsat category: altitude rule applies
        (("LEO", "LEO"), "0", "-115", -110.0),  # LEO category
        (("GEO", "GEO"), "1", "-110", -110.0),  # the user's choice wins
    ],
)
def test_live_mode_default_follows_satellite_altitude(engine, kinds, explicit, value, want):
    engine["tles"] = _tles(*kinds)
    resp = _client().get(
        "/footprint",
        query_string=_params(
            const_mode="live", live_constellation="100", live_source="category",
            rx_power_threshold_dbm=value, rx_power_threshold_explicit=explicit,
        ),
    )

    assert resp.status_code == 302
    assert engine["thresholds"] == [want]


# ---------------------------------------------------------------------------
# No-footprint warning
# ---------------------------------------------------------------------------


def _viewer_config(client, prepare_response):
    page = client.get(prepare_response.headers["Location"]).data.decode("utf-8")
    match = re.search(r"data-config='(.*?)'", page, re.S)
    assert match, "viewer config not rendered"
    return json.loads(html.unescape(match.group(1)))


def test_precompute_warning_reaches_progress_and_viewer(engine):
    engine["covered"] = lambda sat: False
    client = _client()

    resp = client.get("/footprint", query_string=_params(**GEO_MANUAL, rx_power_threshold_dbm="-110",
                                                          rx_power_threshold_explicit="1"))

    warnings = _warnings()
    assert len(warnings) == 1
    assert "No satellite reaches -110.0 dBm (best nadir -110.48 dBm)" in str(warnings[0])
    config = _viewer_config(client, resp)
    assert config["footprint_warning"].startswith("No satellite reaches -110.0 dBm")


def test_partial_coverage_names_the_satellites_without_a_footprint(engine):
    two_geo = {**GEO_MANUAL, "geo_satellites_json": json.dumps(
        [{"name": "GEO-1", "lon": 83.0, "inc": 0.0}, {"name": "GEO-2", "lon": 74.0, "inc": 0.0}])}
    engine["covered"] = lambda sat: "1" in str(sat.get("name", sat.get("id")))

    _client().get("/footprint", query_string=_params(**two_geo))

    assert any("1 of 2 satellites never reach -115.0 dBm" in str(m) for m in _warnings())


def test_no_warning_when_every_satellite_has_a_footprint(engine):
    _client().get("/footprint", query_string=_params(**GEO_MANUAL))

    assert _warnings() == []


def test_live_poll_logs_the_warning_once_but_returns_it_every_time(engine):
    engine["covered"] = lambda sat: False
    client = _client()
    client.get("/footprint", query_string=_params(const_mode="live", live_constellation="100",
                                                  live_source="category", rx_power_threshold_explicit="0"))
    assert len(_warnings()) == 1

    bodies = [client.get("/footprint_poll").get_json() for _ in range(3)]

    assert all(b.get("footprint_warning", "").startswith("No satellite reaches") for b in bodies)
    assert len(_warnings()) == 1  # not one more per poll

    engine["covered"] = lambda sat: True
    assert client.get("/footprint_poll").get_json().get("footprint_warning") is None
    engine["covered"] = lambda sat: False
    client.get("/footprint_poll")
    assert len(_warnings()) == 2  # it came back after clearing: logged again


def test_replay_uses_each_timesteps_own_warning(engine):
    client = _client()
    us = satellite_planner.get_user_state(USER_ID)
    footprint = _footprint_result([{"id": "GEO-1", "name": "GEO-1"}], -115.0, lambda sat: True)["footprints"]
    us.precomputed_footprints = [
        {"timestamp": "2026-01-01T00:00:00Z", "footprints": footprint, "satellites": [], "footprint_warning": None},
        {"timestamp": "2026-01-01T00:05:00Z", "footprints": footprint, "satellites": []},
    ]
    us.cached_rf_params = {"footprint_warning": "run-level warning"}
    us.footprint_rx_power_threshold = -115.0

    covered = client.get("/footprint_timestep/0").get_json()
    precomputed = client.get("/footprint_timestep/1").get_json()

    assert covered["footprint_warning"] is None  # a covered live timestep stays clean
    assert precomputed["footprint_warning"] == "run-level warning"  # no own key: run level


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _cli_state(source, **params):
    import cli_engine

    return cli_engine.ConstellationState(source=source, constellation_params=params or None)


@pytest.mark.parametrize(
    "source, params, want",
    [
        ("geo", {}, -115.0),
        ("live", {"category_id": 100}, -115.0),
        ("live", {"category_id": "104"}, -115.0),
        ("live", {"category_id": 52}, -110.0),
        ("synthetic", {}, -110.0),
        ("fixed", {}, -110.0),
    ],
)
def test_cli_footprint_default(source, params, want):
    import cli_engine

    assert cli_engine._cli_footprint_default_dbm(_cli_state(source, **params)) == want


def test_cli_warning_survives_a_missing_nadir_power(monkeypatch, tmp_path):
    import cli_engine

    logs = []
    monkeypatch.setattr(cli_engine, "write_all_footprints_csv", lambda *a, **k: None)
    monkeypatch.setattr(cli_engine, "aggregate_clutter_timesteps", lambda *a, **k: None)
    monkeypatch.setattr(cli_engine, "_log_clutter_notices", lambda *a, **k: None)
    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", lambda *a, **k: {}, raising=False)
    monkeypatch.setattr(
        cli_engine,
        "compute_footprint_timestep",
        lambda *a, **k: {"footprints": [{"has_footprint": False, "nadir_rx_power_dbm": None}]},
    )

    cli_engine.run_footprint(_cli_state("geo"), {}, {}, {"duration_h": 0.01, "step_s": 30}, tmp_path,
                             progress_cb=logs.append)

    assert any("no satellite reaches -115.0 dBm; lower the threshold" in m for m in logs), logs


# ---------------------------------------------------------------------------
# Re-review follow-ups (908ca3d review)
# ---------------------------------------------------------------------------


def test_live_poll_does_not_relog_when_only_the_nadir_figure_drifts(engine, monkeypatch):
    """The dedup key is which satellites and which threshold, not the text,
    whose best-nadir figure changes a little on every poll."""
    engine["covered"] = lambda sat: False
    client = _client()
    client.get("/footprint", query_string=_params(const_mode="live", live_constellation="100",
                                                  live_source="category", rx_power_threshold_explicit="0"))
    drift = {"dbm": -110.48}

    def drifting(satellites, rf_params, threshold_dbm, timestamp_iso, **kwargs):
        drift["dbm"] += 0.01
        result = _footprint_result(satellites, threshold_dbm, lambda sat: False)
        for fp in result["footprints"]:
            fp["nadir_rx_power_dbm"] = drift["dbm"]
        return result

    monkeypatch.setattr(satellite_planner, "_radio_footprint_http", drifting)
    texts = {client.get("/footprint_poll").get_json()["footprint_warning"] for _ in range(4)}

    assert len(texts) == 4  # the figure really did change each poll
    assert len(_warnings()) == 1  # but it was logged once


def test_live_partial_warning_says_now_not_never(engine):
    engine["tles"] = _tles("GEO", "LEO")
    engine["covered"] = lambda sat: str(sat.get("id", "")).startswith("LEO")
    client = _client()
    client.get("/footprint", query_string=_params(const_mode="live", live_constellation="100",
                                                  live_source="category", rx_power_threshold_explicit="1",
                                                  rx_power_threshold_dbm="-110"))

    body = client.get("/footprint_poll").get_json()

    assert body["footprint_warning"].startswith("1 of 2 satellites are below -110.0 dBm")


def test_best_nadir_is_taken_from_the_satellites_without_a_footprint():
    footprints = [
        {"sat_id": "LEO-1", "has_footprint": True, "nadir_rx_power_dbm": -90.0},
        {"sat_id": "GEO-1", "has_footprint": False, "nadir_rx_power_dbm": -111.0},
        {"sat_id": "GEO-2", "has_footprint": False, "nadir_rx_power_dbm": -112.5},
    ]

    warning = satellite_planner._footprint_no_coverage_warning(footprints, -110.0)

    assert warning.startswith("2 of 3 satellites never reach -110.0 dBm (best nadir -111.00 dBm)")


def test_api_blank_threshold_in_live_mode_uses_the_altitude_rule(engine):
    """No flag and a blank value is not a choice (N11): the Live GEO rule applies."""
    engine["tles"] = _tles("GEO", "GEO")
    _client().get("/footprint", query_string=_params(const_mode="live", live_constellation="52",
                                                     live_source="category", rx_power_threshold_dbm=""))

    assert engine["thresholds"] == [-115.0]


def test_replay_of_an_older_recording_shows_its_own_warning_not_the_last_runs(engine, monkeypatch, tmp_path):
    client = _client()
    us = satellite_planner.get_user_state(USER_ID)
    us.cached_rf_params = {"footprint_warning": "No satellite reaches -110.0 dBm (from another run)"}
    project = tmp_path / "proj"
    project.mkdir()
    covered = _footprint_result([{"id": "GEO-1", "name": "GEO-1"}], -115.0, lambda sat: True)["footprints"]
    (project / "footprint_replay.json").write_text(json.dumps({
        "timesteps": [{"timestamp": "2026-01-01T00:00:00Z", "footprints": covered, "satellites": []}],  # no warning key
        "rx_power_threshold_dbm": -115.0,
        "rf_settings": {"rf_schema_version": 1, "clutter_mode": "disabled"},
        "step_s": 5,
    }), encoding="utf-8")
    monkeypatch.setattr(satellite_planner, "get_project_dir", lambda *a, **k: project)
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)

    assert client.post("/load_footprint_replay/proj").status_code == 200
    assert client.get("/footprint_timestep/0").get_json()["footprint_warning"] is None


@pytest.mark.parametrize(
    "analysis, want",
    [
        ({"rx_power_threshold_dbm": -110, "rx_power_threshold_user_set": False}, -115.0),  # saved default
        ({"rx_power_threshold_dbm": -110, "rx_power_threshold_user_set": True}, -110.0),  # user chose it
        ({"rx_power_threshold_dbm": -100}, -100.0),  # older project / hand-written config
        ({}, -115.0),
    ],
)
def test_cli_honours_the_saved_user_set_flag(monkeypatch, tmp_path, analysis, want):
    import cli_engine

    seen = []
    monkeypatch.setattr(cli_engine, "write_all_footprints_csv", lambda *a, **k: None)
    monkeypatch.setattr(cli_engine, "aggregate_clutter_timesteps", lambda *a, **k: None)
    monkeypatch.setattr(cli_engine, "_log_clutter_notices", lambda *a, **k: None)
    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", lambda *a, **k: {}, raising=False)
    monkeypatch.setattr(
        cli_engine,
        "compute_footprint_timestep",
        lambda state, sim_time, rf, threshold: seen.append(threshold) or {"footprints": []},
    )

    cli_engine.run_footprint(_cli_state("geo"), {}, {}, {**analysis, "duration_h": 0.01, "step_s": 30}, tmp_path)

    assert seen and set(seen) == {want}
