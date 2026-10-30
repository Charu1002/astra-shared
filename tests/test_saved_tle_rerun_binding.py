"""A run's TLEs are the ones it ran with, whoever ran before it (R7-01).

Loading a saved project and rerunning it with its saved TLEs used to leave the
run's session_tles as whatever an earlier run of the same user had stored: the
run state was a deep copy of the user's, and only a fresh fetch replaced the
TLEs. Saving the rerun then archived the earlier run's TLEs as its own (or none,
with the TLE-unavailable warning), and /get_session_tles handed them to the
page. These tests run A with fetched TLEs, then B from saved (or user-supplied)
TLEs through the real loading and compute routes, and check that B's TLEs, and
only B's, reach its state, /get_session_tles and every save of B.
"""

import math

import pytest

import satellite_planner as sp
from tests.test_country_boundary_filter import FIXED_COVERAGE_PARAMS, _bbox_grid, _bounds
from tests.test_footprint_threshold_route import _footprint_result
from tests.test_footprint_threshold_route import _params as _footprint_params
from tests.test_save_project_run_binding import USER, _json, _live_point_params, _project, _save, env  # noqa: F401

CAPTURED_B = "2026-09-01T12:00:00Z"


def _tles(tag: str, count: int = 2) -> list[dict]:
    return [
        {"norad_id": 1000 + i, "satname": f"{tag}-{i}", "line1": f"1 {tag}{i}", "line2": f"2 {tag}{i}"}
        for i in range(count)
    ]


TLES_A = _tles("A", 3)
TLES_B = _tles("B", 2)


def _user_wide():
    # The test client keeps the last request's context, whose g.run_execution
    # makes get_user_state() return that run's state: read the user's own.
    return sp._USER_STATES[USER]


class _FakeSatrec:
    """A LEO circular orbit: enough for the footprint path, which propagates."""

    @classmethod
    def twoline2rv(cls, line1, line2, *_grav):
        return cls()

    def sgp4(self, _jd, _fr):
        r = 6378.137 + 550.0
        return 0, (r, 0.0, 0.0), (0.0, math.sqrt(398600.4418 / r), 0.0)


COVERAGE_LIVE = {
    **{k: v for k, v in FIXED_COVERAGE_PARAMS.items() if k != "prepare"},
    "const_mode": "live",
    "live_constellation": "52",
    "tle_source": "celestrak",
    "max_sats": "10",
    "live_recording_duration_h": "0.5",
}


POINT_LIVE = _live_point_params(
    live_source="category", live_constellation="52", clutter_mode="disabled", clutter_percentile="",
    atmospheric_mode="disable",
)
FOOTPRINT_LIVE = {
    **{k: v for k, v in _footprint_params().items() if k != "prepare"},
    "const_mode": "live",
    "live_constellation": "52",
    "tle_source": "celestrak",
    "max_sats": "10",
    "live_recording_duration_h": "0.5",
}
# mode -> (loading route, compute route, stop route, the run's live query)
MODES = {
    "coverage": ("/globe_loading", "/globe", "/stop_recording", COVERAGE_LIVE),
    "point": ("/view_loading", "/view", "/stop_point_analysis", POINT_LIVE),
    "footprint": ("/footprint_loading", "/footprint", "/stop_footprint_recording", FOOTPRINT_LIVE),
}


@pytest.fixture
def engines(request, monkeypatch):
    client, tmp_path = request.getfixturevalue("env")
    fetched = {"tles": TLES_A, "calls": 0}

    def fetch(*_args, **_kwargs):
        fetched["calls"] += 1
        return None if fetched["tles"] is None else [dict(t) for t in fetched["tles"]]

    monkeypatch.setattr(sp, "Satrec", _FakeSatrec)
    monkeypatch.setattr(sp, "_constellation_fetch_tles_http", fetch)
    monkeypatch.setattr(sp, "build_coverage_grid", lambda *a, **k: (_bbox_grid(), _bounds()))
    monkeypatch.setattr(sp, "load_country_boundary", lambda *a, **k: None)
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: tmp_path / "out")
    monkeypatch.setattr(
        sp,
        "propagate_satellite_positions",
        lambda *a, **k: [{"id": "S1", "name": "S1", "lat": 1.5, "lon": 1.5, "alt_km": 550.0}],
    )
    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(
        sp,
        "_radio_footprint_http",
        lambda satellites, rf_params, threshold_dbm, timestamp_iso, **kw: _footprint_result(
            satellites, threshold_dbm, lambda sat: True
        ),
    )
    monkeypatch.setattr(sp, "_write_all_footprints_csv", lambda *a, **k: None)
    return client, tmp_path, fetched


def _start(client, mode: str = "coverage", **extra) -> str:
    loading, compute, _stop, live = MODES[mode]
    query = {**live, **extra}
    assert client.get(loading, query_string=query).status_code == 200
    run_id = _user_wide().current_run_id
    response = client.get(
        compute,
        query_string={**query, "prepare": "1", "run_id": run_id},
        headers={"X-Astra-Loading-Prepare": "1"},
    )
    body = response.get_json()
    assert response.status_code == 200 and body.get("ready") is True, (response.status_code, body)
    return run_id


def _start_coverage(client, **extra) -> str:
    return _start(client, "coverage", **extra)


def _stop(client, mode: str, run_id: str) -> None:
    response = client.post(MODES[mode][2], query_string={"run_id": run_id})
    assert response.status_code == 200, response.get_json()


def _start_coverage_on_the_user_state(client, **extra) -> None:
    """A run without a run id (main's per-user flow) computes on the user-wide
    state, so its TLEs are what the next run's state is copied from."""
    response = client.get("/globe", query_string={**COVERAGE_LIVE, **extra, "prepare": "1"})
    assert response.get_json().get("ready") is True, response.get_json()


def _store_saved_tles(client, tles=TLES_B, category_id=52, tle_source="celestrak"):
    response = client.post(
        "/store_project_tles",
        json={"tles": tles, "captured_at": CAPTURED_B, "category_id": category_id, "tle_source": tle_source},
    )
    assert response.get_json()["success"] is True


def _run_state(run_id: str):
    with _user_wide().run_registry_lock:
        return _user_wide().run_registry[run_id].state


def _saved_tles(client, tmp_path, name: str, run_id: str, mode: str) -> dict | None:
    body = {
        "name": name,
        "run_id": run_id,
        "save_tles": True,
        "constellation": {"mode": "live", "live": {"source": "category", "saved_tles": {"satellites": TLES_A}}},
        "analysis": {"mode": mode},
        "rf": {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": None},
    }
    response, progress = _save(client, body)
    assert response.status_code == 200, response.get_json()
    live = _json(_project(tmp_path, name) / "config.json")["constellation"]["live"]
    return live.get("saved_tles"), progress


def _names(tles: list[dict] | None) -> list[str]:
    return [t["satname"] for t in tles or []]


@pytest.mark.parametrize("mode", ["coverage", "point", "footprint"])
def test_a_saved_tle_rerun_after_a_fetched_run_is_bound_to_its_own_tles(engines, mode):
    client, tmp_path, fetched = engines
    run_a = _start(client, mode)
    assert _names(_run_state(run_a).session_tles["satellites"]) == _names(TLES_A)

    _store_saved_tles(client)
    calls = fetched["calls"]
    run_b = _start(client, mode, use_saved_tles="1")
    assert fetched["calls"] == calls  # B ran from the saved TLEs, not a fetch

    session_tles = _run_state(run_b).session_tles
    assert _names(session_tles["satellites"]) == _names(TLES_B)
    assert session_tles["captured_at"] == CAPTURED_B
    assert session_tles["category_id"] == 52 and session_tles["tle_source"] == "celestrak"

    served = client.get("/get_session_tles", query_string={"run_id": run_b, "analysis": mode}).get_json()
    assert _names(served["satellites"]) == _names(TLES_B)

    saved, progress = _saved_tles(client, tmp_path, f"{mode}-b", run_b, mode)
    assert _names(saved["satellites"]) == _names(TLES_B)
    assert saved["captured_at"] == CAPTURED_B and saved["category_id"] == 52
    assert sp.SAVE_RUN_TLES_UNAVAILABLE_WARNING not in progress["messages"]

    # Stopping B does not change which TLEs it saves; A still saves its own.
    _stop(client, mode, run_b)
    saved, _ = _saved_tles(client, tmp_path, f"{mode}-b-stopped", run_b, mode)
    assert _names(saved["satellites"]) == _names(TLES_B)
    saved, _ = _saved_tles(client, tmp_path, f"{mode}-a", run_a, mode)
    assert _names(saved["satellites"]) == _names(TLES_A)


@pytest.mark.parametrize("earlier", ["isolated run", "user-wide run"])
def test_b_never_saves_an_earlier_runs_tles(engines, earlier):
    client, tmp_path, _ = engines
    if earlier == "isolated run":
        _start_coverage(client)
    else:
        _start_coverage_on_the_user_state(client)
        assert _names(_user_wide().session_tles["satellites"]) == _names(TLES_A)
    _store_saved_tles(client)
    run_b = _start_coverage(client, use_saved_tles="1")
    assert _names(_run_state(run_b).session_tles["satellites"]) == _names(TLES_B)
    saved, _ = _saved_tles(client, tmp_path, "b-after-" + earlier.split()[0], run_b, "coverage")
    assert _names(saved["satellites"]) == _names(TLES_B)


def test_a_saved_tle_rerun_as_the_users_first_run_still_has_its_tles(engines):
    # No earlier run: the base had no TLEs to copy, and B used to save none.
    client, tmp_path, _ = engines
    _store_saved_tles(client)
    run_b = _start_coverage(client, use_saved_tles="1")
    saved, progress = _saved_tles(client, tmp_path, "first-b", run_b, "coverage")
    assert _names(saved["satellites"]) == _names(TLES_B)
    assert sp.SAVE_RUN_TLES_UNAVAILABLE_WARNING not in progress["messages"]


def test_a_fetched_run_after_a_saved_tle_run_saves_what_it_fetched(engines):
    client, tmp_path, fetched = engines
    _store_saved_tles(client)
    _start_coverage(client, use_saved_tles="1")
    fetched["tles"] = _tles("C", 2)
    run_c = _start_coverage(client)
    saved, _ = _saved_tles(client, tmp_path, "fetched-c", run_c, "coverage")
    assert _names(saved["satellites"]) == ["C-0", "C-1"]


def test_saved_tles_the_run_ignores_are_not_its_tles(engines):
    # Saved TLEs of another category are ignored and the run fetches: it saves
    # what it fetched, never the ignored saved set.
    client, tmp_path, fetched = engines
    _store_saved_tles(client, category_id=7)
    fetched["tles"] = _tles("D", 2)
    run_d = _start_coverage(client, use_saved_tles="1")
    saved, _ = _saved_tles(client, tmp_path, "ignored", run_d, "coverage")
    assert _names(saved["satellites"]) == ["D-0", "D-1"]


def test_a_failed_fetch_leaves_the_run_without_an_earlier_runs_tles(engines, monkeypatch):
    client, _tmp_path, fetched = engines
    _start_coverage_on_the_user_state(client)
    fetched["tles"] = None
    query = {**COVERAGE_LIVE}
    assert client.get("/globe_loading", query_string=query).status_code == 200
    run_e = _user_wide().current_run_id
    client.get("/globe", query_string={**query, "prepare": "1", "run_id": run_e})
    assert _run_state(run_e).session_tles is None


PAYLOAD_TLES = _tles("P", 2)
_POINT_COLUMNS = ["sat_id", "sat_name", "rx_power_dbm", "serving_target_id", "serving_target", "beam_idle"]


@pytest.fixture
def payload_engine(engines, monkeypatch):
    """A validated tle_list payload (a durable live_source_selection_v2 run)."""
    import engine_client

    payload = {"source": "tle_list", "provider": "user_tle", "satellites": PAYLOAD_TLES}
    monkeypatch.setattr(sp, "get_live_source_selection_enabled", lambda: True)
    monkeypatch.setattr(engine_client, "live_tles_payload", lambda _payload_id: {"payload": payload})
    monkeypatch.setattr(
        sp,
        "_radio_point_analysis_bulk",
        lambda *a, **k: {"columns": list(_POINT_COLUMNS), "rows": [["S1", "S1", -100.0, "T1", "T", False]]},
    )
    return engines


@pytest.mark.parametrize("earlier", ["isolated run", "user-wide run"])
def test_a_payload_run_saves_its_payload_tles_before_and_after_a_restart(payload_engine, earlier):
    client, tmp_path, _ = payload_engine
    if earlier == "isolated run":
        _start(client, "point")
    else:
        response = client.get("/view", query_string={**POINT_LIVE, "prepare": "1"})
        assert response.get_json().get("ready") is True, response.get_json()
        assert _names(_user_wide().session_tles["satellites"]) == _names(TLES_A)

    run_p = _start(client, "point", live_source="tle_list", payload_id="payload-p")
    session_tles = _run_state(run_p).session_tles
    assert _names(session_tles["satellites"]) == _names(PAYLOAD_TLES)
    assert (session_tles["provider"], session_tles["source"]) == ("user_tle", "tle_list")
    # The durable record a restart restores from holds the same TLEs.
    from astra_shared import live_source_store

    record = live_source_store.retrieve_run(run_p)
    assert _names(record["session_tles"]["satellites"]) == _names(PAYLOAD_TLES)

    saved, _ = _saved_tles(client, tmp_path, "payload-p", run_p, "point")
    assert _names(saved["satellites"]) == _names(PAYLOAD_TLES)

    # A restart: nothing of the run in memory; the save reads its record.
    _stop(client, "point", run_p)
    with _user_wide().run_registry_lock:
        _user_wide().run_registry.clear()
    saved, progress = _saved_tles(client, tmp_path, "payload-p-restarted", run_p, "point")
    assert _names(saved["satellites"]) == _names(PAYLOAD_TLES)
    assert sp.SAVE_RUN_TLES_UNAVAILABLE_WARNING not in progress["messages"]
