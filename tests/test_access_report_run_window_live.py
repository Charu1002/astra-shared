"""KD-ORB-2 through the real routes for live, Fixed and GEO point runs.

Live: prepare seeds the run window with the run's simulated start; every
stop path (manual, auto, CSV write error) closes it at the last poll, once.
The fake live writer appends real CSV rows only when told a satellite is
visible, so a run whose first polls see nothing must still report the
leading gap.
"""

import json
import os

os.environ["TESTING"] = "1"

import pandas as pd
import pytest

import satellite_planner as sp
from satellite_planner import APP

SAVED_EPOCH = sp._dt.datetime(2026, 9, 29, 6, 0, 0, tzinfo=sp._dt.timezone.utc)
COLUMNS = ["timestamp", "sat_id", "elevation_deg", "received_power_dbm"]


def _params(**overrides):
    params = {
        "const_mode": "live",
        "live_source": "category",
        "live_constellation": "52",
        "max_sats": "10",
        "tle_source": "celestrak",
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
        "polling_interval_s": "5",
        "live_recording_duration_h": "0.5",
    }
    params.update(overrides)
    return params


@pytest.fixture()
def live(tmp_path, monkeypatch):
    """A live point run whose polls see a satellite only when ``visible`` says so."""
    monkeypatch.setattr(sp, "HAS_SGP4", True)
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
    sp._USER_STATES.pop(str(sp.DEV_BYPASS_USER["sub"]), None)
    state = {"visible": [], "raise": False, "polls": []}

    def build_live(**kwargs):
        us = sp.get_user_state(kwargs["user_id"])
        us.constellation_sats = [{"id": "SAT-1"}]
        us.session_tles = {"source": "category", "satellites": [{"norad_id": 1}]}
        us.constellation_epoch = SAVED_EPOCH
        us.using_saved_epoch = True  # sim time != wall clock: the start must be the sim time
        return [{"id": "SAT-1"}]

    def write_live_csv(**kwargs):
        if state["raise"]:
            raise OSError("locked by Excel")
        path = kwargs["out_path"]
        visible = state["visible"].pop(0) if state["visible"] else False
        if kwargs.get("append") is False or not path.exists():
            path.write_text(",".join(COLUMNS) + "\n", encoding="utf-8")
        if visible:
            with path.open("a", encoding="utf-8") as f:
                f.write(f"{kwargs['time_iso']},SAT-1,20.0,-100.0\n")
        state["polls"].append(kwargs["time_iso"])
        return {"columns": COLUMNS, "rows": [], "clutter_counts": {}}

    monkeypatch.setattr(sp, "build_live_coverage_constellation", build_live)
    monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *_a, **_kw: [{"id": "SAT-1"}])
    monkeypatch.setattr(sp, "write_point_analysis_live_csv", write_live_csv)
    return tmp_path, state


def _prepare(client, state, first_visible=False):
    state["visible"] = [first_visible]
    body = client.get("/view", query_string={**_params(), "prepare": "1"}).get_json()
    assert body.get("ready") is True, body
    return body["run_id"]


def _advance_wall_clock(run_id, seconds=5.0):
    """Make the next poll land ``seconds`` of simulated time after the previous one.

    Live polls are stamped with the saved epoch plus the wall-clock time since the
    session started. Back-to-back test polls are only milliseconds apart, so whether
    an edge gap passes the access report's noise threshold (half the inferred step)
    depended on how long each poll took. Moving the session start back by one
    polling interval keeps the polls 5 s apart, as in a real run.
    """
    us = sp.get_user_state()
    delta = sp._dt.timedelta(seconds=seconds)
    snapshot = us.point_live_sessions_by_run.get(run_id) or {}
    if snapshot.get("point_analysis_session_start") is not None:
        snapshot["point_analysis_session_start"] -= delta
    if us.point_analysis_session_start is not None:
        us.point_analysis_session_start -= delta


def _window(tmp_path, run_id):
    path = tmp_path / "runs" / run_id / "point_analysis.run.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def test_live_stop_closes_window_at_last_poll_and_counts_leading_gap(live):
    tmp_path, state = live
    with APP.test_client() as client:
        run_id = _prepare(client, state, first_visible=False)  # nothing in view at the start
        seed = sp.get_user_state().point_analysis_run_window
        assert seed is not None and seed["start_iso"] == "2026-09-29T06:00:00Z"
        state["visible"] = [False, True, True, False]
        for _ in range(4):
            _advance_wall_clock(run_id)
            assert client.get(f"/view_poll?run_id={run_id}").status_code == 200
        assert client.post(f"/stop_point_analysis?run_id={run_id}").status_code == 200
        closed = _window(tmp_path, run_id)

        assert closed is not None, "a live run that started with nothing visible must still get a window"
        assert closed["start_iso"] == "2026-09-29T06:00:00Z"
        assert closed["end_iso"] == state["polls"][-1]
        assert closed["csv"]["rows"] == 2

        # A second stop (another tab) leaves the closed window alone.
        assert client.post(f"/stop_point_analysis?run_id={run_id}").status_code == 200
        assert _window(tmp_path, run_id) == closed

        page = client.get("/access_report", query_string={"run_id": run_id}).data.decode("utf-8")
    import html as _html
    import re

    summary = json.loads(_html.unescape(re.search(r"data-summary='(.*?)'", page).group(1)))
    gaps = json.loads(_html.unescape(re.search(r"data-gaps='(.*?)'", page).group(1)))
    assert summary["window_source"] == "run"
    assert pd.Timestamp(gaps[0]["start"]) == pd.Timestamp("2026-09-29T06:00:00Z")
    assert pd.Timestamp(gaps[-1]["end"]) == pd.Timestamp(state["polls"][-1])


def test_live_auto_stop_closes_window_at_the_previous_poll(live):
    tmp_path, state = live
    with APP.test_client() as client:
        run_id = _prepare(client, state, first_visible=True)
        state["visible"] = [True, True]
        for _ in range(2):
            client.get(f"/view_poll?run_id={run_id}")
        last_written = state["polls"][-1]
        us = sp.get_user_state()
        us.point_live_sessions_by_run[run_id]["point_analysis_session_duration"] = 0.0
        client.get(f"/view_poll?run_id={run_id}")  # auto-stops: writes no row

    closed = _window(tmp_path, run_id)
    assert closed is not None
    assert closed["end_iso"] == last_written


def test_live_write_error_closes_window(live):
    tmp_path, state = live
    with APP.test_client() as client:
        run_id = _prepare(client, state, first_visible=True)
        state["visible"] = [True]
        client.get(f"/view_poll?run_id={run_id}")
        last_written = state["polls"][-1]
        state["raise"] = True
        body = client.get(f"/view_poll?run_id={run_id}").get_json()

    assert body["error"]
    assert _window(tmp_path, run_id)["end_iso"] == last_written


def test_stop_of_a_run_that_is_no_longer_recording_writes_nothing(live):
    """Only the stop that ends recording closes the window; a stop on a run
    already inactive (and never closed, e.g. its close could not read the
    CSV) must not invent an end."""
    tmp_path, state = live
    with APP.test_client() as client:
        run_id = _prepare(client, state, first_visible=True)
        sp.get_user_state().point_live_sessions_by_run[run_id]["point_analysis_session_active"] = False
        client.post(f"/stop_point_analysis?run_id={run_id}")

    assert _window(tmp_path, run_id) is None or _window(tmp_path, run_id).get("end_iso") is None


def test_failed_live_prepare_leaves_no_older_window_in_current(live):
    tmp_path, state = live
    with APP.test_client() as client:
        _prepare(client, state, first_visible=True)
        assert (tmp_path / "point_analysis.run.json").exists()
        state["raise"] = True
        try:
            client.get("/view", query_string={**_params(), "prepare": "1"})
        except OSError:
            pass  # TESTING propagates the writer's exception; the file state is what matters

    assert not (tmp_path / "point_analysis.run.json").exists()


def test_p8e_ready_render_does_not_move_the_live_start(live):
    """Today a live ready render takes the cached branch and skips the live
    block entirely; this guards a future change that re-runs it (new initial
    time) or captures the session there -- stop must still write the
    prepare-time start, which is the run folder's first row."""
    tmp_path, state = live
    with APP.test_client() as client:
        run_id = _prepare(client, state, first_visible=True)
        first_row = pd.read_csv(tmp_path / "runs" / run_id / "point_analysis.csv")["timestamp"].iloc[0]
        sp.get_user_state().constellation_epoch = SAVED_EPOCH + sp._dt.timedelta(hours=1)
        state["visible"] = [True]
        ready = client.get("/view", query_string={**_params(), "ready": "1", "run_id": run_id})
        assert ready.status_code == 200
        state["visible"] = [True]
        client.get(f"/view_poll?run_id={run_id}")
        client.post(f"/stop_point_analysis?run_id={run_id}")

    closed = _window(tmp_path, run_id)
    assert pd.Timestamp(closed["start_iso"]) == pd.Timestamp(first_row)


# ---------------------------------------------------------------------------
# Synthetic / Fixed / GEO write paths
# ---------------------------------------------------------------------------


def _synthetic_params(**overrides):
    params = _params(
        const_mode="synthetic",
        epoch="2026-10-05T04:30:00Z",
        duration_h="0.25",
        step_s="60",
        num_planes="1",
        sats_per_plane="1",
    )
    params.update(overrides)
    return params


@pytest.fixture()
def engines(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
    sp._USER_STATES.pop(str(sp.DEV_BYPASS_USER["sub"]), None)
    calls = {"rf_error": False}

    def payload(start_iso):
        return {
            "period_s": 5760.0,
            "start_iso": start_iso,
            "sat_payload": [{"id": "SAT-1", "positions": [start_iso, 0.0, 0.0, 6928000.0, 0.0, 7500.0, 0.0]}],
            "plane_meta": [],
            "ring_series": [],
        }

    def build(**kwargs):
        calls["synthetic_epoch"] = kwargs["epoch_iso"]
        return payload(kwargs["epoch_iso"])

    def geo_build(**kwargs):
        calls["geo_epoch"] = kwargs["epoch_iso"]
        return payload(kwargs["epoch_iso"])

    def rf_log(sat_data, lat, lon, rf, **kwargs):
        if calls["rf_error"]:
            return {"error": "radio down"}
        first = sat_data[0]["positions"][0]
        start = pd.Timestamp(first).tz_convert("UTC") if pd.Timestamp(first).tzinfo else pd.Timestamp(first, tz="UTC")
        rows = [[(start + pd.Timedelta(minutes=m)).isoformat(), "SAT-1", 20.0, -100.0] for m in (2, 3)]
        return {"columns": COLUMNS, "rows": rows}

    monkeypatch.setattr(sp, "_constellation_build_http", build)
    monkeypatch.setattr(sp, "_constellation_geo_build_http", geo_build)
    monkeypatch.setattr(sp, "_radio_rf_log_http", rf_log)
    return tmp_path, calls


def test_p10_fixed_window_ends_on_its_last_grid_sample(engines):
    tmp_path, calls = engines
    with APP.test_client() as client:
        body = client.get(
            "/view",
            query_string={**_synthetic_params(const_mode="fixed", fixed_sat_lat="10", fixed_sat_lon="80"), "prepare": "1"},
        ).get_json()
    window = _window(tmp_path, body["run_id"])
    start, end = pd.Timestamp(window["start_iso"]), pd.Timestamp(window["end_iso"])
    assert (end - start).total_seconds() == (15 - 1) * 60  # n_steps = 15, last sample at (n-1)*step


def test_p1_failed_prepare_after_a_good_one_leaves_no_window_in_current(engines):
    tmp_path, calls = engines
    with APP.test_client() as client:
        client.get("/view", query_string={**_synthetic_params(), "prepare": "1"})
        assert (tmp_path / "point_analysis.run.json").exists()
        calls["rf_error"] = True
        client.get("/view", query_string={**_synthetic_params(), "prepare": "1"})

    assert not (tmp_path / "point_analysis.run.json").exists()


def test_p5_clear_current_removes_the_window(engines):
    tmp_path, calls = engines
    with APP.test_client() as client:
        client.get("/view", query_string={**_synthetic_params(), "prepare": "1"})
        assert (tmp_path / "point_analysis.run.json").exists()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(sp, "get_project_dir", lambda *_a, **_k: tmp_path)
            assert client.post("/clear_current").status_code == 200

    assert not (tmp_path / "point_analysis.run.json").exists()


def test_u1_geo_offset_epoch_reaches_the_engine_converted(engines):
    tmp_path, calls = engines
    params = _synthetic_params(const_mode="geo", geo_source="manual", epoch="2026-10-05T10:00:00+05:30")
    params["geo_satellites_json"] = json.dumps([{"name": "GEO-1", "lon": 74.0, "inc": 0.0}])
    with APP.test_client() as client:
        body = client.get("/view", query_string={**params, "prepare": "1"}).get_json()

    assert pd.Timestamp(calls["geo_epoch"]) == pd.Timestamp("2026-10-05T04:30:00Z")
    assert calls["geo_epoch"].endswith("+00:00")
    assert _window(tmp_path, body["run_id"])["start_iso"] == "2026-10-05T04:30:00Z"


def test_w12_route_ignores_a_window_written_for_another_run(engines):
    import html as _html
    import re

    tmp_path, calls = engines
    with APP.test_client() as client:
        body = client.get("/view", query_string={**_synthetic_params(), "prepare": "1"}).get_json()
        sidecar = tmp_path / "runs" / body["run_id"] / "point_analysis.run.json"
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        data["run_id"] = "someone-else"
        sidecar.write_text(json.dumps(data), encoding="utf-8")
        page = client.get("/access_report", query_string={"run_id": body["run_id"]}).data.decode("utf-8")

    summary = json.loads(_html.unescape(re.search(r"data-summary='(.*?)'", page).group(1)))
    assert summary["window_source"] == "data"


def test_synthetic_window_records_the_step_sent_to_the_engine(engines):
    tmp_path, calls = engines
    with APP.test_client() as client:
        body = client.get("/view", query_string={**_synthetic_params(step_s="30"), "prepare": "1"}).get_json()

    window = _window(tmp_path, body["run_id"])
    assert window["step_s"] == 30.0
    assert window["duration_h"] == 0.25
    assert "csv" in window and window["csv"]["rows"] == 2


def test_geo_live_window_starts_at_the_engines_sampled_instant(engines, monkeypatch):
    """The GEO-live engine call uses its own now(); the window must take the
    start the engine echoes, not the UI's start_dt."""
    tmp_path, calls = engines
    echoed = "2026-01-01T00:00:00+00:00"

    def live_build(**kwargs):
        return {
            "period_s": 86164.0,
            "start_iso": echoed,
            "sat_payload": [{"id": "GEO-1", "positions": [echoed, 42164000.0, 0.0, 0.0, 0.0, 0.0, 0.0]}],
            "plane_meta": [],
            "ring_series": [],
        }

    monkeypatch.setattr(sp, "_constellation_live_build_http", live_build)
    params = _synthetic_params(const_mode="geo", geo_source="live", geo_category="100", max_geo_sats="5")
    with APP.test_client() as client:
        body = client.get("/view", query_string={**params, "prepare": "1"}).get_json()
    assert body.get("ready") is True, body

    window = _window(tmp_path, body["run_id"])
    assert window["start_iso"] == "2026-01-01T00:00:00Z"
    assert window["end_iso"] == "2026-01-01T00:15:00Z"


def test_rev1_cross_tab_prepare_a_then_b_then_stop_a_keeps_as_start(live):
    """Prepare A, prepare B (B's seed now in the shared UserState), stop A:
    A's closed window carries A's simulated start, from A's own record."""
    tmp_path, state = live
    with APP.test_client() as client:
        run_a = _prepare(client, state, first_visible=True)
        start_a = sp.get_user_state().point_analysis_run_window["start_iso"]

        def build_live_b(**kwargs):
            us = sp.get_user_state(kwargs["user_id"])
            us.constellation_sats = [{"id": "SAT-1"}]
            us.session_tles = {"source": "category", "satellites": [{"norad_id": 1}]}
            us.constellation_epoch = SAVED_EPOCH + sp._dt.timedelta(days=3)
            us.using_saved_epoch = True
            return [{"id": "SAT-1"}]

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(sp, "build_live_coverage_constellation", build_live_b)
            run_b = _prepare(client, state, first_visible=True)
        assert sp.get_user_state().point_analysis_run_window["run_id"] == run_b

        state["visible"] = [True]
        client.get(f"/view_poll?run_id={run_a}")
        client.post(f"/stop_point_analysis?run_id={run_a}")

    closed = _window(tmp_path, run_a)
    assert closed["start_iso"] == start_a == "2026-09-29T06:00:00Z"
    assert closed["run_id"] == run_a
