"""Local fixtures for WP7's separate X04/X05/X08 publication observations."""

import csv
import datetime as dt
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest

SAVED = "Saved-A"
CSV = "coverage_grid.csv"
TIMES = ("2026-11-26T00:00:00Z", "2026-11-26T00:03:00Z", "2026-11-26T00:06:00Z")
SAT = {"id": "sat-C", "name": "sat-C", "lat": 35.0, "lon": 139.0, "alt_km": 550}
BOUNDS = {"west": 138, "east": 140, "south": 34, "north": 36, "latSteps": 1, "lonSteps": 1}


@pytest.fixture
def observation_user(monkeypatch, tmp_path):
    import satellite_planner as sp

    user_id = f"wp7-observation-{uuid4().hex[:8]}"
    projects = tmp_path / "projects"
    monkeypatch.setattr(sp, "BASE_DIR", tmp_path)
    monkeypatch.setattr(sp, "PROJECTS_DIR", projects)
    try:
        with sp.APP.test_client() as client:
            with client.session_transaction() as session:
                session["user"] = {"sub": user_id}
            yield client, user_id, projects / user_id
    finally:
        sp._USER_STATES.pop(user_id, None)


def _seed_coverage(path, index):
    import csv_writers as cw

    path.mkdir(parents=True, exist_ok=True)
    cw.write_coverage_grid_csv(
        [
            {
                "time_iso": TIMES[index],
                "grid": [{"grid_lat": 35, "grid_lon": 139, "sat_id": f"sat-{'ABC'[index]}", "rx_dbm": -90 - index}],
                "bounds": BOUNDS,
            }
        ],
        path / CSV,
        include_doppler=True,
        clutter=None,
    )
    cw.export_manifest_path(path / CSV).write_text(
        json.dumps({"fixture": "ABC"[index], "epoch": TIMES[index]}), encoding="utf-8"
    )
    cw.run_window_path(path / CSV).write_text(
        json.dumps({"start_iso": TIMES[index], "end_iso": TIMES[index]}), encoding="utf-8"
    )


@contextmanager
def _record_observation(tmp_path, scenario, directories):
    report = {"scenario": scenario, "before": _snapshot(tmp_path / "before", directories)}
    try:
        yield report
    finally:
        report["after"] = _snapshot(tmp_path / "after", directories)
        (tmp_path / "observation.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def _snapshot(destination, directories):
    files = {}
    for label, directory in directories.items():
        dest = destination / label
        dest.mkdir(parents=True)
        files[label] = {}
        for path in sorted(directory.glob("*")):
            if path.is_file():
                data = path.read_bytes()
                (dest / path.name).write_bytes(data)
                files[label][path.name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    return files


@pytest.mark.e2e
@pytest.mark.parametrize("scenario", ["rejected", "filesystem-error", "partial-delete"])
def test_x04_current_clear_observation(observation_user, monkeypatch, tmp_path, scenario):
    import satellite_planner as sp

    client, _, user_dir = observation_user
    saved, current = user_dir / SAVED, user_dir / "Current"
    _seed_coverage(saved, 0)
    _seed_coverage(current, 1)

    unlink = Path.unlink
    iterdir = Path.iterdir
    hits = []

    def fail_one(path, *args, **kwargs):
        if path == current / CSV:
            hits.append(path.name)
            raise PermissionError("WP7 X04 partial clear")
        return unlink(path, *args, **kwargs)

    def fail_listing(path):
        if path == current:
            hits.append(path.name)
            raise OSError("WP7 X04 directory read")
        return iterdir(path)

    def refuse_user():
        hits.append("current-user")
        raise RuntimeError("WP7 X04 rejected clear")

    with _record_observation(tmp_path, scenario, {"saved": saved, "current": current}) as report:
        with monkeypatch.context() as fault:
            if scenario == "rejected":
                fault.setattr(sp, "get_user_id", refuse_user)
            elif scenario == "filesystem-error":
                fault.setattr(Path, "iterdir", fail_listing)
            else:
                fault.setattr(Path, "unlink", fail_one)
            response = client.post("/clear_current")

        assert hits, "clear never reached the selected fault"
        report["clear"] = {"status": response.status_code, "body": response.get_json()}
        report["current_files_after_clear"] = sorted(p.name for p in current.iterdir())


@pytest.mark.e2e
@pytest.mark.parametrize("sidecar", ["manifest", "run-window"])
def test_x08_save_copy_observation(observation_user, monkeypatch, tmp_path, sidecar):
    import csv_writers as cw
    import satellite_planner as sp

    client, user_id, user_dir = observation_user
    saved, current = user_dir / SAVED, user_dir / "Current"
    exports = tmp_path / "run-C-snapshot"
    _seed_coverage(saved, 0)
    _seed_coverage(current, 1)
    _seed_coverage(exports, 2)

    csv_bytes = (exports / CSV).read_bytes()
    failing_path = (cw.export_manifest_path if sidecar == "manifest" else cw.run_window_path)(exports / CSV)
    copy2 = sp.shutil.copy2
    hits = []

    def fail_sidecar_copy(src, dst, *args, **kwargs):
        if Path(src) == failing_path and Path(dst).parent == saved:
            assert (saved / CSV).read_bytes() == csv_bytes, "fault must occur after the CSV copy"
            hits.append(Path(dst).name)
            raise OSError(f"WP7 X08 {sidecar} copy")
        return copy2(src, dst, *args, **kwargs)

    with _record_observation(
        tmp_path, f"save-{sidecar}", {"saved": saved, "current": current, "exports": exports}
    ) as report:
        with monkeypatch.context() as fault:
            fault.setattr(sp.shutil, "copy2", fail_sidecar_copy)
            sp._do_save_project(
                {
                    "name": SAVED,
                    "rf": {"rf_schema_version": 1, "clutter_mode": "disabled"},
                    "constellation": {"mode": "fixed"},
                    "analysis": {"mode": "coverage", "coverage": {}},
                },
                user_id=user_id,
                run_binding={"run_id": "run-C", "replay": None, "exports_dir": exports, "warnings": []},
            )

        assert hits, "save never reached the selected fault"
        response = client.get("/save_progress")
        report["save_progress"] = {"status": response.status_code, "body": response.get_json()}


@pytest.mark.e2e
@pytest.mark.parametrize("scenario", ["wrong-run", "wrong-header", "reordered-header", "old-input", "interrupted"])
def test_x05_live_coverage_append_observation(observation_user, monkeypatch, tmp_path, scenario):
    import csv_writers as cw
    import satellite_planner as sp

    client, user_id, user_dir = observation_user
    saved, current = user_dir / SAVED, user_dir / "Current"
    run_dir = current / "runs" / "run-C"
    _seed_coverage(saved, 0)
    _seed_coverage(current, 1)
    _seed_coverage(run_dir, {"wrong-run": 1, "old-input": 0}.get(scenario, 2))

    if scenario in ("wrong-header", "reordered-header"):
        csv_path = run_dir / CSV
        with csv_path.open(newline="", encoding="utf-8") as stream:
            rows = list(csv.reader(stream))
        if scenario == "wrong-header":
            rows[0][0] = "unexpected_column"
        else:
            rows[0][:2] = reversed(rows[0][:2])
        with csv_path.open("w", newline="", encoding="utf-8") as stream:
            csv.writer(stream).writerows(rows)

    us = sp.get_user_state(user_id)
    us.coverage_aoi = {
        "lat": 35.0,
        "lon": 139.0,
        "side_length_km": 200,
        "bbox": None,
        "step_km": 50,
        "min_el_deg": 10,
        "time_multiplier": 1,
        "refresh_sec": 5,
        "beamwidth_deg": 4.5,
        "frequency_hz": 12e9,
        "const_mode": "live",
        "area_of_interest_mode": "manual",
        "category_id": 52,
        "duration_h": 1.0,
        "pointing_mode": "nadir",
    }
    us.sim_start_time = us.constellation_epoch = dt.datetime.fromisoformat(TIMES[2])
    us.live_session_active = True
    us.live_session_start = dt.datetime.now(dt.timezone.utc)
    us.live_session_duration = 3600
    monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *a, **k: [dict(SAT)])
    monkeypatch.setattr(
        sp,
        "build_coverage_grid",
        lambda *a, **k: ([{"grid_lat": 35, "grid_lon": 139, "rx_dbm": -94, "sat_id": SAT["id"]}], dict(BOUNDS)),
    )
    monkeypatch.setattr(sp, "resolve_run_output_dir", lambda *a, **k: run_dir)
    hits = []
    appends = []

    def record_append(timesteps, *args, **kwargs):
        appends.append(timesteps)
        return cw.write_coverage_grid_csv(timesteps, *args, **kwargs)

    monkeypatch.setattr(sp, "write_coverage_grid_csv", record_append)

    def interrupt_manifest(path, _clutter):
        assert path == run_dir / CSV
        hits.append(path.name)
        raise OSError("WP7 X05 interruption after writing CSV rows")

    with _record_observation(
        tmp_path, f"append-{scenario}", {"saved": saved, "current": current, "run": run_dir}
    ) as report:
        report["replay_before"] = sp._jsonable(us.live_session_timesteps)
        with monkeypatch.context() as fault:
            if scenario == "interrupted":
                fault.setattr(cw, "write_export_manifest", interrupt_manifest)
            response = client.get("/poll")

        assert response.is_json, "Coverage poll must reach the web caller"
        assert len(appends) == 1, "Coverage poll never reached the CSV append"
        if scenario == "interrupted":
            assert hits, "the poll did not reach the write interruption"
        body = response.get_json()
        report["poll"] = {
            "status": response.status_code,
            "session_active": body.get("session_active"),
            "error": body.get("error"),
        }
        report["replay_after"] = sp._jsonable(us.live_session_timesteps)


@pytest.mark.e2e
@pytest.mark.parametrize("scenario", ["before-first-tick", "valid-empty", "worker-failed"])
def test_x08_cli_footprint_outcome(monkeypatch, tmp_path, scenario):
    from click.testing import CliRunner

    import cli_engine
    from cli import satplan

    stages = []
    constellation = {"mode": "fixed", "fixed": {"lat": 45, "lon": 30, "alt_km": 550}}
    if scenario == "before-first-tick":
        constellation = {
            "mode": "synthetic",
            "synthetic": {"num_planes": 1, "sats_per_plane": 1, "altitude_km": 550, "inclination_deg": 53},
        }

        def begin_constellation(**kwargs):
            stages.append("constellation-build")
            return {"sat_payload": [], "start_iso": kwargs["epoch_iso"], "period_s": 0}

        def fail_prepropagation(**_kwargs):
            stages.append("prepropagation")
            return None

        monkeypatch.setattr(cli_engine, "_constellation_build_http", begin_constellation)
        monkeypatch.setattr(cli_engine, "_constellation_positions_http", fail_prepropagation)

    def footprint(*_args):
        stages.append("radio-footprint")
        if scenario == "worker-failed":
            return {"error": "WP7 X08 Radio worker failed"}
        return {"footprints": []}

    monkeypatch.setattr(cli_engine, "_radio_footprint_http", footprint)
    config = tmp_path / "project.json"
    config.write_text(
        json.dumps(
            {
                "epoch": TIMES[2],
                "constellation": constellation,
                "analysis": {"mode": "footprint", "footprint": {"duration_h": 0.1, "step_s": 360}},
                "rf": {"rf_schema_version": 1, "frequency_ghz": 12, "clutter_mode": "disabled"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    outputs = tmp_path / "outputs"
    with _record_observation(tmp_path, scenario, {"outputs": outputs}) as report:
        result = CliRunner().invoke(satplan, ["run", str(config), "--output-dir", str(outputs)])
        report["cli"] = {"exit": result.exit_code, "output": result.output, "stages": stages}
        expected = ["constellation-build", "prepropagation"] if scenario == "before-first-tick" else ["radio-footprint"]
        assert stages == expected, result.output


@pytest.mark.e2e
@pytest.mark.parametrize("scenario", ["valid-empty", "worker-failed"])
def test_x08_web_footprint_outcome(observation_user, monkeypatch, tmp_path, scenario):
    import satellite_planner as sp

    client, _, user_dir = observation_user
    outputs = tmp_path / "footprint-output"
    outputs.mkdir()
    calls = []

    def footprint(satellites, _rf, _threshold, timestamp, **_kwargs):
        calls.append({"timestamp": timestamp, "ids": [sat["id"] for sat in satellites]})
        if scenario == "worker-failed":
            return {"error": "WP7 X08 Radio worker failed"}
        return {"footprints": []}

    monkeypatch.setattr(sp, "resolve_output_dir", lambda: outputs)
    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(sp, "_radio_footprint_http", footprint)
    params = {
        "analysis_mode": "footprint",
        "prepare": "1",
        "const_mode": "fixed",
        "fixed_sat_lat": 45,
        "fixed_sat_lon": 30,
        "fixed_sat_alt_km": 550,
        "eirp_dbw": 50,
        "frequency_ghz": 12,
        "rf_schema_version": 1,
        "clutter_mode": "disabled",
        "epoch": TIMES[2],
        "footprint_duration_h": 0.1,
        "footprint_step_s": 360,
    }
    with _record_observation(tmp_path, scenario, {"outputs": outputs, "current": user_dir / "Current"}) as report:
        response = client.get("/footprint", query_string=params, headers={"X-Astra-Loading-Prepare": "1"})
        report["web"] = {"status": response.status_code, "body": response.get_json(silent=True), "calls": calls}
        assert len(calls) == 1, response.get_data(as_text=True)[:400]
