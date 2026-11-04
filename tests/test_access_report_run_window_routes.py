"""KD-ORB-2 end to end: a prepared point run writes its own window and its
Access Report uses it -- even with a stale app-global LastRunConfig.json in
place, which is exactly how the -41900 % report happened.

The engines are mocked: the constellation call records the epoch it was
sent, and the radio call returns rows from a few minutes after the epoch, so
a correct report shows a leading gap starting exactly at the run's epoch.
"""

import html
import json
import os
import re

os.environ["TESTING"] = "1"

import pandas as pd
import pytest

import satellite_planner as sp
from satellite_planner import APP

STALE_EPOCH = "2026-06-22T11:30:08Z"
COLUMNS = ["timestamp", "sat_id", "elevation_deg", "received_power_dbm"]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "BASE_DIR", tmp_path)
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path / "projects")
    sp._USER_STATES.pop(str(sp.DEV_BYPASS_USER["sub"]), None)
    (tmp_path / "LastRunConfig.json").write_text(
        json.dumps(
            {
                "config": {
                    "constellation": {
                        "mode": "synthetic",
                        "synthetic": {"epoch": STALE_EPOCH, "duration_h": 6, "step_s": 30},
                    },
                    "rf": {"frequency_ghz": 99.0, "pfd_l0_dbw_m2": -999.0, "pfd_limit_band": "stale"},
                }
            }
        ),
        encoding="utf-8",
    )
    sent = {}

    def build(**kwargs):
        sent["epoch_iso"] = kwargs["epoch_iso"]
        start = pd.Timestamp(kwargs["epoch_iso"]).tz_convert("UTC").floor("s")
        sent["start"] = start
        return {
            "period_s": 5760.0,
            "start_iso": start.isoformat(),
            "sat_payload": [{"id": "SAT-1", "positions": [start.isoformat(), 0.0, 0.0, 6928000.0, 0.0, 7500.0, 0.0]}],
            "plane_meta": [{"base_raan_deg": 0.0}],
            "ring_series": [],
        }

    def rf_log(sat_data, lat, lon, rf_params, **kwargs):
        start = sent["start"]
        rows = [[(start + pd.Timedelta(minutes=m)).isoformat().replace("+00:00", "Z"), "SAT-1", 20.0, -100.0]
                for m in (3, 4, 5)]
        return {"columns": COLUMNS, "rows": rows}

    monkeypatch.setattr(sp, "_constellation_build_http", build)
    monkeypatch.setattr(sp, "_radio_rf_log_http", rf_log)
    return tmp_path, sent


def _params(**overrides):
    params = {
        "const_mode": "synthetic",
        "epoch": "2026-10-05T10:00:00+05:30",
        "lat": "12.9716",
        "lon": "77.5946",
        "min_el_deg": "10",
        "eirp_dbw": "40",
        "rx_gain_dbi": "30",
        "frequency_ghz": "12",
        "antenna_model": "isotropic",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "clutter_percentile": "",
        "duration_h": "0.25",
        "step_s": "60",
    }
    params.update(overrides)
    return params


def _summary(page: str) -> dict:
    match = re.search(r"data-summary='(.*?)'", page)
    assert match, "summary not rendered"
    return json.loads(html.unescape(match.group(1)))


def _gaps(page: str) -> list:
    return json.loads(html.unescape(re.search(r"data-gaps='(.*?)'", page).group(1)))


# The project settings the page records for each run it starts (R6-01); a
# save of the run writes these, not the form sent with the save.
_RUN_SETTINGS = {
    "constellation": {"mode": "synthetic"},
    "analysis": {"mode": "point"},
    "rf": {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": 50},
}


def _prepare(client, **overrides) -> str:
    body = client.get("/view", query_string={**_params(**overrides), "prepare": "1"}).get_json()
    assert body.get("ready") is True, body
    return body["run_id"]


def test_acceptance_run_scoped_report_uses_the_run_window_despite_stale_last_run_config(env):
    tmp_path, sent = env
    with APP.test_client() as client:
        run_id = _prepare(client)
        page = client.get("/access_report", query_string={"run_id": run_id}).data.decode("utf-8")

    summary = _summary(page)
    assert summary["window_source"] == "run"
    assert 0.0 <= summary["coverage_pct"] <= 100.0
    assert summary["total_duration_s"] == pytest.approx(15 * 60)
    gaps = _gaps(page)
    assert pd.Timestamp(gaps[0]["start"]) == pd.Timestamp("2026-10-05T04:30:00Z")  # the run's own epoch
    assert gaps[0]["duration_s"] == pytest.approx(180.0)
    assert "99.0" not in page  # header did not come from the stale file


def test_u1_offset_epoch_reaches_the_engine_converted_and_matches_the_window(env):
    tmp_path, sent = env
    with APP.test_client() as client:
        run_id = _prepare(client)

    assert pd.Timestamp(sent["epoch_iso"]) == pd.Timestamp("2026-10-05T04:30:00Z")
    assert sent["epoch_iso"].endswith("+00:00")
    run_csv = next((tmp_path / "projects").rglob(f"runs/{run_id}/point_analysis.csv"))
    window = json.loads(run_csv.with_suffix(".run.json").read_text(encoding="utf-8"))
    assert window["start_iso"] == "2026-10-05T04:30:00Z"
    assert window["end_iso"] == "2026-10-05T04:45:00Z"
    assert window["run_id"] == run_id
    assert window["csv"]["rows"] == 3


def test_p1_engine_error_leaves_no_window(env, monkeypatch):
    tmp_path, sent = env
    monkeypatch.setattr(sp, "_radio_rf_log_http", lambda *a, **k: {"error": "radio down"})
    with APP.test_client() as client:
        client.get("/view", query_string={**_params(), "prepare": "1"})

    assert not list((tmp_path / "projects").rglob("*.run.json"))


def test_p6_two_runs_each_use_their_own_window(env):
    tmp_path, sent = env
    with APP.test_client() as client:
        run_a = _prepare(client, epoch="2026-10-05T04:30:00Z")
        run_b = _prepare(client, epoch="2026-10-07T00:00:00Z")
        page_a = client.get("/access_report", query_string={"run_id": run_a}).data.decode("utf-8")
        page_b = client.get("/access_report", query_string={"run_id": run_b}).data.decode("utf-8")

    assert pd.Timestamp(_gaps(page_a)[0]["start"]) == pd.Timestamp("2026-10-05T04:30:00Z")
    assert pd.Timestamp(_gaps(page_b)[0]["start"]) == pd.Timestamp("2026-10-07T00:00:00Z")


def test_p7_time_series_plot_never_reads_the_shared_last_run_config(env, monkeypatch):
    import time_series_plot

    tmp_path, sent = env
    seen = {}
    real = time_series_plot.build_pfd_analysis_data

    def spy(df, config):
        seen["config"] = config
        return real(df, config)

    monkeypatch.setattr(time_series_plot, "build_pfd_analysis_data", spy)
    with APP.test_client() as client:
        run_id = _prepare(client)
        assert client.get("/time_series_plot", query_string={"run_id": run_id}).status_code == 200

    assert seen["config"].get("rf", {}).get("pfd_limit_band") != "stale"
    assert seen["config"]["rf"]["frequency_ghz"] == pytest.approx(12.0)


def test_no_run_id_report_ignores_base_dir_csv_for_a_logged_in_user(env):
    tmp_path, sent = env
    (tmp_path / "point_analysis.csv").write_text(
        "timestamp,sat_id,elevation_deg,received_power_dbm\n2026-10-05T00:00:00Z,S,20,-100\n", encoding="utf-8"
    )
    with APP.test_client() as client:
        resp = client.get("/access_report")

    assert resp.status_code == 404


def _save(client, name, run_id, overwrite=False):
    import time

    from progress_state import RunExecution

    # A save binds to a run the server knows, with the inputs its loading
    # route recorded (R6-01/R6-02); register this prepared run as reserved.
    user = str(sp.DEV_BYPASS_USER["sub"])
    us = sp.get_user_state(user)
    with us.run_registry_lock:
        execution = us.run_registry.setdefault(
            run_id, RunExecution(run_id=run_id, user_id=user, analysis_mode="point", state=us)
        )
    execution.run_inputs = {
        "schema": "run_inputs_v1", "run_id": run_id, "user_id": user, "analysis_mode": "point",
        "params": {"analysis_mode": "point"},
    }
    sp._record_run_settings_for_run(user, run_id, _RUN_SETTINGS)

    response = client.post(
        "/save_project",
        json={
            "name": name,
            "run_id": run_id,
            "overwrite": overwrite,
            "constellation": {"mode": "synthetic"},
            "rf": {
                "rf_schema_version": 2,
                "clutter_mode": "disabled",
                "clutter_percentile": 50,
                "digital_link": False,
                "mcs_selection": "fixed",
                "modulation": "QPSK",
                "code_rate": 1,
                "shannon_attenuation_factor": 0.6,
                "overhead_percent": 0,
            },
        },
    )
    assert response.status_code == 200, response.get_json()
    deadline = time.time() + 10
    while time.time() < deadline:
        state = client.get("/save_progress").get_json() or {}
        if state.get("complete") or state.get("error"):
            break
        time.sleep(0.05)


def test_p3_project_save_copies_the_window_from_the_csvs_own_run(env):
    tmp_path, sent = env
    with APP.test_client() as client:
        run_a = _prepare(client, epoch="2026-10-05T04:30:00Z")
        _prepare(client, epoch="2026-10-07T00:00:00Z")  # Current now holds run B
        _save(client, "kdorb2", run_a)
        project = next((tmp_path / "projects").rglob("kdorb2"))
        window = json.loads((project / "point_analysis.run.json").read_text(encoding="utf-8"))
        assert window["run_id"] == run_a
        gaps = pd.read_csv(project / "gap_intervals.csv")
        assert pd.Timestamp(gaps.iloc[0]["start"]) == pd.Timestamp("2026-10-05T04:30:00Z")

        # P4: a downloaded project carries the window with its CSV
        import io
        import zipfile

        resp = client.post("/user_files/kdorb2/download_zip", json={"filenames": ["point_analysis.csv"]})
        assert resp.status_code == 200
        names = zipfile.ZipFile(io.BytesIO(resp.data)).namelist()
    assert any(n.endswith("point_analysis.run.json") for n in names), names


def test_project_resave_from_a_source_without_a_window_removes_the_old_one(env):
    tmp_path, sent = env
    with APP.test_client() as client:
        run_id = _prepare(client, epoch="2026-10-05T04:30:00Z")
        _save(client, "kdorb2", run_id)
        project = next((tmp_path / "projects").rglob("kdorb2"))
        assert (project / "point_analysis.run.json").exists()

        run_window = next((tmp_path / "projects").rglob(f"runs/{run_id}/point_analysis.run.json"))
        run_window.unlink()
        _save(client, "kdorb2", run_id, overwrite=True)

    assert not (project / "point_analysis.run.json").exists()


def test_rev1_time_series_route_ignores_another_runs_sidecar_settings(env, monkeypatch):
    import time_series_plot

    tmp_path, sent = env
    seen = {}
    monkeypatch.setattr(time_series_plot, "build_pfd_analysis_data", lambda df, config: seen.setdefault("config", config))
    with APP.test_client() as client:
        run_id = _prepare(client)
        sidecar = next((tmp_path / "projects").rglob(f"runs/{run_id}/point_analysis.run.json"))
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        data["run_id"] = "someone-else"
        sidecar.write_text(json.dumps(data), encoding="utf-8")
        assert client.get("/time_series_plot", query_string={"run_id": run_id}).status_code == 200

    assert seen["config"] == {}


def test_rev1_project_save_hands_the_saved_config_to_the_exporter(env, monkeypatch):
    import access_report

    tmp_path, sent = env
    calls = []
    real = access_report.compute_and_write_csvs
    monkeypatch.setattr(
        access_report, "compute_and_write_csvs", lambda *a, **k: (calls.append(k), real(*a, **k))[1]
    )
    with APP.test_client() as client:
        run_id = _prepare(client)
        _save(client, "kdorb2", run_id)

    assert calls and calls[0]["config"]["constellation"]["mode"] == "synthetic"
    assert calls[0]["config"]["rf"]["rf_schema_version"] == 2
