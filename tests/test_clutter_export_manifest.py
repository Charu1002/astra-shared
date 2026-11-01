import ast
import inspect
import json
import textwrap
import time
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from astra_shared.clutter_config import ClutterTally, build_clutter_envelope

import csv_writers
import satellite_planner as sp
from csv_writers import (
    export_manifest_path,
    write_coverage_grid_csv,
    write_multibeam_cinr_csv,
)

RF = {
    "rf_schema_version": 1,
    "clutter_mode": "worldcover_p2108_p833",
    "clutter_percentile": 50,
    "freq_hz": 17.7e9,
}
RF_DISABLED = {
    "rf_schema_version": 1,
    "clutter_mode": "disabled",
    "clutter_percentile": None,
    "freq_hz": 17.7e9,
}


def _timestep(timestamp: str) -> dict:
    return {
        "time_iso": timestamp,
        "grid": [
            {"lat": 12.0, "lon": 77.0, "sat_id": "SAT-1", "clutter": 0.0},
            {"lat": 13.0, "lon": 78.0, "sat_id": "SAT-1", "clutter": 0.0},
        ],
    }


def _read_manifest(csv_path):
    return json.loads(export_manifest_path(csv_path).read_text(encoding="utf-8"))


def test_manifest_append_republishes_accumulated_notice_totals(tmp_path):
    csv_path = tmp_path / "coverage_grid.csv"
    first = ClutterTally(total=2, data_unavailable=1)
    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:00:00Z")],
        csv_path,
        clutter=build_clutter_envelope(RF, first),
    )
    assert _read_manifest(csv_path)["clutter"]["notices"][0]["count"] == 1
    assert _read_manifest(csv_path)["clutter"]["notices"][0]["total"] == 2

    accumulated = ClutterTally(total=4, data_unavailable=1)
    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:01:00Z")],
        csv_path,
        append=True,
        clutter=build_clutter_envelope(RF, accumulated),
    )

    manifest = _read_manifest(csv_path)
    assert manifest["export_schema_version"] == 1
    assert manifest["clutter"]["model"] == "worldcover_p2108_p833"
    assert manifest["clutter"]["percentile"] == 50.0
    assert manifest["clutter"]["notices"][0]["count"] == 1
    assert manifest["clutter"]["notices"][0]["total"] == 4


def test_manifest_append_can_add_first_later_notice(tmp_path):
    csv_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:00:00Z")],
        csv_path,
        clutter=build_clutter_envelope(RF, ClutterTally(total=2)),
    )
    assert _read_manifest(csv_path)["clutter"]["notices"] == []

    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:01:00Z")],
        csv_path,
        append=True,
        clutter=build_clutter_envelope(RF, ClutterTally(total=4, data_unavailable=1)),
    )
    notice = _read_manifest(csv_path)["clutter"]["notices"][0]
    assert (notice["code"], notice["count"], notice["total"]) == (
        "clutter.data_unavailable",
        1,
        4,
    )


def test_overwrite_without_manifest_data_removes_stale_sidecar(tmp_path):
    csv_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:00:00Z")],
        csv_path,
        clutter=build_clutter_envelope(RF, ClutterTally(total=2)),
    )
    assert export_manifest_path(csv_path).exists()

    write_coverage_grid_csv([_timestep("2026-01-01T00:02:00Z")], csv_path)
    assert not export_manifest_path(csv_path).exists()


def test_enabled_overwrite_replaces_disabled_manifest_provenance(tmp_path):
    csv_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:00:00Z")],
        csv_path,
        clutter=build_clutter_envelope(RF_DISABLED, ClutterTally(total=2)),
    )
    assert _read_manifest(csv_path)["clutter"]["model"] == "disabled"

    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:02:00Z")],
        csv_path,
        clutter=build_clutter_envelope(RF, ClutterTally(total=2, data_unavailable=1)),
    )
    clutter = _read_manifest(csv_path)["clutter"]
    assert clutter["model"] == "worldcover_p2108_p833"
    assert clutter["rf_schema_version"] == 1
    assert clutter["percentile"] == 50.0
    assert (clutter["notices"][0]["count"], clutter["notices"][0]["total"]) == (1, 2)


def test_candidate_multiplicity_tally_is_not_expanded_in_manifest(tmp_path, monkeypatch):
    csv_path = tmp_path / "point_analysis.csv"
    engine_result = {
        "columns": ["sat_id", "clutter_db"],
        "rows": [["SAT-1", 0.0], ["SAT-2", 0.0], ["SAT-3", 0.0]],
        "clutter_counts": {"total": 1, "data_unavailable": 1},
    }
    monkeypatch.setattr(sp, "_radio_point_analysis_bulk", lambda *_args, **_kwargs: engine_result)
    sp.write_point_analysis_live_csv(
        satellites=[{"id": "SAT-1"}, {"id": "SAT-2"}, {"id": "SAT-3"}],
        ground_lat=12.0,
        ground_lon=77.0,
        time_iso="2026-01-01T00:00:00Z",
        out_path=csv_path,
        rf_params=RF,
        append=False,
        clutter_tally=ClutterTally(),
    )
    notice = _read_manifest(csv_path)["clutter"]["notices"][0]
    assert (notice["count"], notice["total"]) == (1, 1)

    sp.write_point_analysis_live_csv(
        satellites=[{"id": "SAT-1"}, {"id": "SAT-2"}, {"id": "SAT-3"}],
        ground_lat=12.0,
        ground_lon=77.0,
        time_iso="2026-01-01T00:01:00Z",
        out_path=csv_path,
        rf_params=RF,
        append=True,
        clutter_tally=ClutterTally(total=1, data_unavailable=1),
    )
    notice = _read_manifest(csv_path)["clutter"]["notices"][0]
    assert (notice["count"], notice["total"]) == (2, 2)


def test_coverage_append_without_clutter_envelope_is_rejected(tmp_path):
    csv_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:00:00Z")],
        csv_path,
        clutter=build_clutter_envelope(RF, ClutterTally(total=2)),
    )

    try:
        write_coverage_grid_csv([_timestep("2026-01-01T00:01:00Z")], csv_path, append=True)
    except ValueError as exc:
        assert "requires a clutter envelope" in str(exc)
    else:
        raise AssertionError("append without clutter envelope must fail")

    assert _read_manifest(csv_path)["clutter"]["model"] == "worldcover_p2108_p833"


def test_point_live_append_uses_accumulated_tally(monkeypatch, tmp_path):
    csv_path = tmp_path / "point_analysis.csv"
    monkeypatch.setattr(
        sp,
        "_radio_point_analysis_bulk",
        lambda *_args, **_kwargs: {
            "columns": ["sat_id", "clutter_db"],
            "rows": [["SAT-1", 0.0]],
            "clutter_counts": {"total": 2, "data_unavailable": 0},
        },
    )

    sp.write_point_analysis_live_csv(
        satellites=[],
        ground_lat=12.0,
        ground_lon=77.0,
        time_iso="2026-01-01T00:01:00Z",
        out_path=csv_path,
        rf_params=RF,
        clutter_tally=ClutterTally(total=2, data_unavailable=1),
    )

    notice = _read_manifest(csv_path)["clutter"]["notices"][0]
    assert (notice["count"], notice["total"]) == (1, 4)


def test_multibeam_writer_publishes_matching_manifest(tmp_path):
    csv_path = tmp_path / "multibeam_cinr.csv"
    envelope = build_clutter_envelope(RF, ClutterTally(total=3, data_unavailable=1))

    write_multibeam_cinr_csv(
        grid=[],
        timestamp_iso="2026-01-01T00:00:00Z",
        sat_info={},
        beams=[],
        freq_reuse_factor=1,
        bandwidth_mhz=10.0,
        out_path=csv_path,
        clutter=envelope,
    )

    assert _read_manifest(csv_path)["clutter"] == envelope


def test_viewer_templates_do_not_offer_the_sidecar():
    """The 2026-10-16 decision, kept as a guard rather than as the delivery test."""
    template_dir = Path(__file__).resolve().parents[1] / "templates"
    templates = {
        name: (template_dir / name).read_text(encoding="utf-8")
        for name in ("point_analysis.html", "coverage_viewer.html", "footprint_viewer.html")
    }

    for name, template in templates.items():
        assert "Clutter Manifest" not in template, name
        assert "download=manifest" not in template, name
        assert "openMultibeamLog(true)" not in template, name

    assert "pointManifestLink" not in templates["point_analysis.html"]
    assert "openCoverageManifest()" not in templates["coverage_viewer.html"]


def test_saved_project_download_delivers_the_csv_and_its_sidecar_together(tmp_path, monkeypatch):
    """Spec section 9: Project Save and download deliver matching clutter provenance."""
    user = "manifest-delivery"
    projects_root = tmp_path / "projects"
    # Project Save copies the exports of the run it is bound to, from its run folder.
    current = projects_root / user / sp.CURRENT_PROJECT_FOLDER / "runs" / "delivery-run"
    current.mkdir(parents=True)
    monkeypatch.setattr(sp, "PROJECTS_DIR", projects_root)

    envelope = {
        "model": "worldcover_p2108_p833",
        "rf_schema_version": 2,
        "percentile": 80.0,
        "notices": [],
    }
    (current / "coverage_grid.csv").write_text(
        "time_iso,sat_id,clutter_db\n2026-01-01T00:00:00Z,SAT-1,4.43\n", encoding="utf-8"
    )
    csv_writers.write_export_manifest(current / "coverage_grid.csv", envelope)

    settings = {
        "constellation": {"mode": "synthetic"},
        "analysis": {"mode": "point"},
        "rf": {
            "rf_schema_version": 1,
            "clutter_mode": "worldcover_p2108_p833",
            "clutter_percentile": 80.0,
        },
    }
    # The save binds to a run the server knows, with the inputs its loading
    # route recorded (R6-01/R6-02).
    from progress_state import RunExecution, UserState

    us = sp.get_user_state(user)
    execution = RunExecution(run_id="delivery-run", user_id=user, analysis_mode="point", state=UserState())
    execution.run_inputs = {
        "schema": "run_inputs_v1", "run_id": "delivery-run", "user_id": user, "analysis_mode": "point",
        "params": {"analysis_mode": "point"},
    }
    with us.run_registry_lock:
        us.run_registry["delivery-run"] = execution
    sp._record_run_settings_for_run(user, "delivery-run", settings)

    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": user}

        saved = client.post(
            "/save_project",
            json={
                "name": "DeliveryCheck",
                "run_id": "delivery-run",
                "constellation": {"mode": "synthetic"},
                "rf": {
                    "rf_schema_version": 2,
                    "clutter_mode": "worldcover_p2108_p833",
                    "clutter_percentile": 80.0,
                    "digital_link": False,
                    "mcs_selection": "fixed",
                    "modulation": "QPSK",
                    "code_rate": 1,
                    "shannon_attenuation_factor": 0.6,
                    "overhead_percent": 0,
                },
            },
        )
        assert saved.status_code == 200, saved.get_json()
        # The save runs in a background thread; wait for its progress response.
        deadline = time.monotonic() + 10
        state = {}
        while time.monotonic() < deadline:
            state = client.get("/save_progress").get_json() or {}
            if state.get("complete") or state.get("error"):
                break
            time.sleep(0.05)
        assert not state.get("error"), state
        assert state.get("complete"), state

        resp = client.post(
            "/user_files/DeliveryCheck/download_zip",
            json={"filenames": ["coverage_grid.csv"]},
        )

    assert resp.status_code == 200, resp.get_json()
    with zipfile.ZipFile(BytesIO(resp.data)) as archive:
        assert sorted(archive.namelist()) == ["coverage_grid.csv", "coverage_grid.meta.json"]
        delivered = json.loads(archive.read("coverage_grid.meta.json").decode("utf-8"))
        assert delivered["clutter"]["model"] == "worldcover_p2108_p833"
        assert delivered["clutter"]["rf_schema_version"] == 2
        assert delivered["clutter"]["percentile"] == 80.0
        assert archive.read("coverage_grid.csv").decode("utf-8").startswith(
            "time_iso,sat_id,clutter_db"
        )


def test_publish_prepared_exports_copies_csv_and_sidecar(tmp_path, monkeypatch):
    """PH4-03: a prepared export has to reach the run folder the viewer asks for."""
    run_id = "publish-run"
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: tmp_path)
    (tmp_path / "multibeam_cinr.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    csv_writers.write_export_manifest(
        tmp_path / "multibeam_cinr.csv",
        {"model": "worldcover_p2108_p833", "rf_schema_version": 1, "percentile": 50, "notices": []},
    )

    sp._publish_prepared_exports_to_run(run_id, "multibeam_cinr.csv")

    run_dir = tmp_path / "runs" / run_id
    assert (run_dir / "multibeam_cinr.csv").read_text(encoding="utf-8") == "a,b\n1,2\n"
    published = json.loads((run_dir / "multibeam_cinr.meta.json").read_text(encoding="utf-8"))
    assert published["clutter"]["percentile"] == 50


def test_publish_prepared_exports_removes_a_stale_sidecar_in_the_run_folder(tmp_path, monkeypatch):
    """A new CSV without a sidecar must not inherit the previous run's manifest."""
    run_id = "publish-run"
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: tmp_path)
    run_dir = tmp_path / "runs" / run_id
    run_dir.mkdir(parents=True)
    csv_writers.write_export_manifest(
        run_dir / "coverage_grid.csv",
        {"model": "disabled", "rf_schema_version": 1, "percentile": None, "notices": []},
    )
    (tmp_path / "coverage_grid.csv").write_text("a\n1\n", encoding="utf-8")

    sp._publish_prepared_exports_to_run(run_id, "coverage_grid.csv")

    assert (run_dir / "coverage_grid.csv").is_file()
    assert not (run_dir / "coverage_grid.meta.json").exists()


def test_point_run_seed_copies_the_sidecar_with_the_csv(tmp_path, monkeypatch):
    """PH4-05 relies on the seed carrying both halves into the run folder."""
    run_id = "seed-run"
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: tmp_path)
    (tmp_path / "point_analysis.csv").write_text("t,sat\n1,SAT-1\n", encoding="utf-8")
    csv_writers.write_export_manifest(
        tmp_path / "point_analysis.csv",
        {"model": "worldcover_p2108_p833", "rf_schema_version": 1, "percentile": 80, "notices": []},
    )

    sp._copy_point_analysis_csv_to_run(run_id, seed=True)

    run_dir = tmp_path / "runs" / run_id
    assert (run_dir / "point_analysis.csv").is_file()
    assert json.loads(
        (run_dir / "point_analysis.meta.json").read_text(encoding="utf-8")
    )["clutter"]["percentile"] == 80


PREPARED_EXPORT_WRITERS = {"write_coverage_grid_csv", "write_multibeam_cinr_csv"}
PUBLISH_CALL = "_publish_prepared_exports_to_run"


def _called_name(node) -> str:
    """The bare function name of a call, qualified or not."""
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _is_prepared_write(node) -> bool:
    """A writer call that produces a whole file, i.e. not an append."""
    if not isinstance(node, ast.Call) or _called_name(node) not in PREPARED_EXPORT_WRITERS:
        return False
    return not any(
        kw.arg == "append" and getattr(kw.value, "value", False) is True for kw in node.keywords
    )


def _csv_names(node) -> set[str]:
    """Every *.csv literal anywhere in a call's arguments."""
    return {
        child.value
        for child in ast.walk(node)
        if isinstance(child, ast.Constant)
        and isinstance(child.value, str)
        and child.value.endswith(".csv")
    }


def _statement_blocks(tree):
    """Every statement list in the tree, so a producer can be paired within its own."""
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if isinstance(block, list) and block and isinstance(block[0], ast.stmt):
                yield block


def test_every_prepared_export_is_published_beside_its_producer():
    """PH4-03: each prepared export must be published, in its own branch, by name.

    Preparation writes through resolve_output_dir() while a run-scoped download refuses
    to leave the run folder, so a producer without a matching publish hands the viewer a
    404. Counting calls per route is not enough -- that is how the footprint route's
    CINR export was missed, and a count cannot tell a publish that moved to the wrong
    branch, named the wrong CSV, or was handed a literal instead of the run id.
    """
    expected_run_id = {"globe": "coverage_run_id", "footprint": "footprint_run_id"}
    seen_producers = 0
    for route in (sp.globe, sp.footprint):
        name = route.__name__
        tree = ast.parse(textwrap.dedent(inspect.getsource(route)))
        for block in _statement_blocks(tree):
            writes = [
                node
                for stmt in block
                for node in ast.walk(stmt)
                if _is_prepared_write(node)
            ]
            if not writes:
                continue
            publishes = [
                node
                for stmt in block
                for node in ast.walk(stmt)
                if isinstance(node, ast.Call) and _called_name(node) == PUBLISH_CALL
            ]
            for write in writes:
                seen_producers += 1
                written = _csv_names(write)
                assert written, (name, "a prepared writer with no CSV name to check")
                matching = [p for p in publishes if _csv_names(p) & written]
                assert matching, (
                    f"{name}: {sorted(written)} is written here with no "
                    f"{PUBLISH_CALL} naming it in the same block"
                )
                for publish in matching:
                    assert publish.args, (name, "publish called with no run id")
                    run_arg = publish.args[0]
                    assert isinstance(run_arg, ast.Name), (
                        f"{name}: {sorted(written)} is published with a literal run id, "
                        f"not the run's own id"
                    )
                    assert run_arg.id == expected_run_id[name], (
                        name,
                        run_arg.id,
                        expected_run_id[name],
                    )

    # A floor, so deleting a producer and its publish together cannot pass silently.
    assert seen_producers >= 6, seen_producers


def test_live_point_preparation_seeds_the_run_folder(tmp_path, monkeypatch):
    """PH4-05: the live gate itself, not just the helper it calls.

    Reverting the gate to Phase 3's `seed=const_mode != "live"` leaves the first poll
    appending to an empty file while the manifest counts the preparation sample too.
    """
    captured: dict = {}
    real = sp._copy_point_analysis_csv_to_run

    def spy(run_id, *, seed):
        captured["seed"] = seed
        return real(run_id, seed=seed)

    monkeypatch.setattr(sp, "_copy_point_analysis_csv_to_run", spy)
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(sp, "HAS_SGP4", True)

    def build_live(**kwargs):
        state = sp.get_user_state(kwargs["user_id"])
        state.constellation_sats = [{"id": "SAT-1"}]
        state.session_tles = {"source": "category", "satellites": [{"norad_id": 123}]}
        state.constellation_epoch = sp._dt.datetime(2026, 1, 1, tzinfo=sp._dt.timezone.utc)
        return [{"id": "SAT-1"}]

    monkeypatch.setattr(sp, "build_live_coverage_constellation", build_live)
    monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *_a, **_kw: [{"id": "SAT-1"}])
    monkeypatch.setattr(
        sp,
        "write_point_analysis_live_csv",
        lambda **kwargs: {
            "columns": ["timestamp", "sat_id"],
            "rows": [["2026-01-01T00:00:00Z", "SAT-1"]],
            "clutter_counts": {"total": 1, "data_unavailable": 1},
        },
    )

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
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": "80",
        "antenna_model": "isotropic",
        "duration_h": "0.1",
        "step_s": "60",
        "polling_interval_s": "5",
        "live_recording_duration_h": "0.5",
    }
    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": "ph405-gate"}
        prepared = client.get("/view", query_string={**params, "prepare": "1"}).get_json()

    assert prepared["ready"] is True, prepared
    assert captured["seed"] is True, "a live preparation that wrote its CSV must seed the run folder"


def test_project_download_delivers_csv_and_sidecar_together(tmp_path, monkeypatch):
    """PR86: Project Manager download is the paired provenance-delivery path."""
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path)
    user = "zip-pairing"
    folder = tmp_path / user / "DemoProject"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"name": "DemoProject"}), encoding="utf-8")
    (folder / "coverage_grid.csv").write_text("time_iso\n2026-01-01\n", encoding="utf-8")
    csv_writers.write_export_manifest(
        folder / "coverage_grid.csv",
        {"model": "worldcover_p2108_p833", "rf_schema_version": 1, "percentile": 50, "notices": []},
    )

    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": user}
        resp = client.post(
            "/user_files/DemoProject/download_zip", json={"filenames": ["coverage_grid.csv"]}
        )

    assert resp.status_code == 200, resp.get_json()
    archive = zipfile.ZipFile(BytesIO(resp.data))
    names = sorted(archive.namelist())
    assert names == ["coverage_grid.csv", "coverage_grid.meta.json"]
    assert archive.read("coverage_grid.csv").decode("utf-8").splitlines() == ["time_iso", "2026-01-01"]
    manifest = json.loads(archive.read("coverage_grid.meta.json"))
    assert manifest["clutter"] == {
        "model": "worldcover_p2108_p833",
        "rf_schema_version": 1,
        "percentile": 50,
        "notices": [],
    }


def test_coverage_viewer_installs_download_handlers_outside_the_mode_branches():
    """PH4-02: the handlers must not live in one arm of the mode chain.

    The template block that calls them renders only when const_mode != 'live', so an
    assignment inside the live branch means every mode that renders the links has them
    undefined -- including the two CSV links that worked before Phase 4.
    """
    repo_root = Path(__file__).resolve().parents[1]
    source = (repo_root / "static" / "js" / "coverage-viewer.js").read_text(encoding="utf-8")
    lines = source.splitlines()
    chain_start = next(
        i for i, line in enumerate(lines) if line.strip().startswith("} else if (constMode === 'fixed')")
    )
    chain_open = next(
        i
        for i in range(chain_start, -1, -1)
        if lines[i].strip().startswith("if (") and len(lines[i]) - len(lines[i].lstrip()) == 4
    )
    for handler in ("window.openCoverageLog", "window.openCoverageManifest", "window.openMultibeamLog"):
        assigned_at = [i for i, line in enumerate(lines) if line.strip().startswith(handler + " =")]
        assert assigned_at, handler
        for index in assigned_at:
            assert index < chain_open, (
                f"{handler} is assigned at line {index + 1}, inside the mode-selection chain "
                f"that starts at line {chain_open + 1}"
            )


def test_publish_without_a_run_id_keeps_the_source_sidecar(tmp_path, monkeypatch):
    """A falsy run id makes resolve_run_output_dir() return the output dir itself.

    Publishing would then clear and copy a file onto itself, losing the user's own
    manifest -- the one thing the atomic rewrite was meant to rule out.
    """
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: tmp_path)
    csv_path = tmp_path / "coverage_grid.csv"
    csv_path.write_text("a\n1\n", encoding="utf-8")
    csv_writers.write_export_manifest(
        csv_path,
        {"model": "worldcover_p2108_p833", "rf_schema_version": 1, "percentile": 50, "notices": []},
    )

    for run_id in ("", None):
        sp._publish_prepared_exports_to_run(run_id, "coverage_grid.csv")

        assert csv_path.read_text(encoding="utf-8") == "a\n1\n"
        assert csv_writers.export_manifest_path(csv_path).is_file(), run_id


def test_publish_survives_a_sidecar_that_is_not_a_manifest(tmp_path, monkeypatch):
    """A hand-edited sidecar must not turn a preparation into a 500.

    The CSV is still published; the export is left unidentified, which is the safe end.
    """
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: tmp_path)
    csv_path = tmp_path / "coverage_grid.csv"
    csv_path.write_text("a\n1\n", encoding="utf-8")
    manifest_path = csv_writers.export_manifest_path(csv_path)

    for body in ("[1, 2, 3]", '"a string"', "null", "{not json at all"):
        manifest_path.write_text(body, encoding="utf-8")

        sp._publish_prepared_exports_to_run("odd-sidecar-run", "coverage_grid.csv")

        run_dir = tmp_path / "runs" / "odd-sidecar-run"
        assert (run_dir / "coverage_grid.csv").is_file(), body
        assert not (run_dir / "coverage_grid.meta.json").exists(), body


def _zip_project(tmp_path, monkeypatch, user: str = "zip-containment"):
    """A project folder plus a client ready to post to the zip route."""
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path)
    folder = tmp_path / user / "DemoProject"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(json.dumps({"name": "DemoProject"}), encoding="utf-8")
    (folder / "coverage_grid.csv").write_text("time_iso\n2026-01-01\n", encoding="utf-8")
    return folder


def test_project_zip_pairing_refuses_a_sidecar_that_escapes_the_project(tmp_path, monkeypatch):
    """A symlinked sidecar must not ride into the archive on the CSV's ticket.

    An explicitly requested member is resolved and checked against the project folder.
    The paired sidecar has to clear the same check: Path.is_file() and ZipFile.write()
    both follow links, so a sidecar pointing outside would otherwise be read through and
    archived under an in-project name (CP4R2-01).
    """
    outside = tmp_path / "outside-the-project.json"
    outside.write_text(json.dumps({"secret": "not for the archive"}), encoding="utf-8")
    folder = _zip_project(tmp_path, monkeypatch)
    link = folder / "coverage_grid.meta.json"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are not available in this environment")

    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": "zip-containment"}
        resp = client.post(
            "/user_files/DemoProject/download_zip", json={"filenames": ["coverage_grid.csv"]}
        )

    assert resp.status_code == 200, resp.get_json()
    archive = zipfile.ZipFile(BytesIO(resp.data))
    assert archive.namelist() == ["coverage_grid.csv"]
    assert b"not for the archive" not in resp.data


def test_project_zip_pairing_still_includes_an_ordinary_sidecar(tmp_path, monkeypatch):
    """The boundary check must not cost the pairing it was added around."""
    folder = _zip_project(tmp_path, monkeypatch, user="zip-ordinary")
    csv_writers.write_export_manifest(
        folder / "coverage_grid.csv",
        {"model": "worldcover_p2108_p833", "rf_schema_version": 1, "percentile": 50, "notices": []},
    )

    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": "zip-ordinary"}
        csv_only = client.post(
            "/user_files/DemoProject/download_zip", json={"filenames": ["coverage_grid.csv"]}
        )
        both = client.post(
            "/user_files/DemoProject/download_zip",
            json={"filenames": ["coverage_grid.csv", "coverage_grid.meta.json"]},
        )

    expected = ["coverage_grid.csv", "coverage_grid.meta.json"]
    assert sorted(zipfile.ZipFile(BytesIO(csv_only.data)).namelist()) == expected
    # ticking both must not duplicate an entry
    assert sorted(zipfile.ZipFile(BytesIO(both.data)).namelist()) == expected
