import json
import os
import uuid
from io import BytesIO

os.environ["TESTING"] = "1"

import pytest
from click.testing import CliRunner

import satellite_planner as sp
from cli import satplan
from satellite_planner import APP


def _query_params(**overrides):
    params = {
        "const_mode": "synthetic",
        "epoch": "2026-01-01T00:00:00Z",
        "lat": "12.9716",
        "lon": "77.5946",
        "min_el_deg": "10",
        "eirp_dbw": "40",
        "rx_gain_dbi": "30",
        "frequency_ghz": "12",
        "antenna_model": "isotropic",
        "rf_schema_version": "1",
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": "100",
        "duration_h": "0.1",
        "step_s": "60",
    }
    params.update(overrides)
    return params


def _cli_config():
    return {
        "constellation": {
            "mode": "synthetic",
            "synthetic": {
                "num_planes": 1,
                "sats_per_plane": 1,
                "altitude_km": 550,
                "inclination_deg": 53,
                "raan_spacing": 0,
                "phase_offset": 0,
                "pattern": "delta",
                "epoch": "2026-01-01T00:00:00Z",
                "duration_h": 0.05,
                "step_s": 60,
            },
        },
        "rf": {
            "frequency_ghz": 12,
            "eirp_dbw": 70,
            "rx_gain_dbi": 0,
            "beamwidth_deg": 4.5,
            "antenna_model": "gaussian",
            "rf_schema_version": 1,
            "clutter_mode": "worldcover_p2108_p833",
            "clutter_percentile": 100,
            "additional_losses_db": 0,
            "polarization_loss_db": 0,
        },
        "analysis": {
            "mode": "point",
            "point": {"lat": 12.9716, "lon": 77.5946, "min_el": 10},
        },
    }


def _project_config_with_old_aoi_clutter():
    config = _valid_project_config()
    config["rf"]["clutter_percentile"] = 50
    config["name"] = "Phase3WriteValidationProject"
    config["analysis"] = {
        "mode": "coverage",
        "coverage": {"clutter": {"clutter_enable": True}},
    }
    return config


def _valid_project_config():
    config = _cli_config()
    config["rf"].update(
        {
            "rf_schema_version": 2,
            "digital_link": False,
            "mcs_selection": "fixed",
            "modulation": "QPSK",
            "code_rate": 1,
            "shannon_attenuation_factor": 0.6,
            "overhead_percent": 0,
        }
    )
    config["name"] = "Phase3ValidWriteProject"
    config["rf"]["clutter_percentile"] = 50
    config["analysis"] = {
        "mode": "coverage",
        "coverage": {"clutter": {"clutter_mode": "disabled", "clutter_percentile": None}},
    }
    return config


def test_gui_routes_reject_bad_clutter_percentile_by_name():
    cases = [
        ("/view", _query_params()),
        ("/globe", _query_params(area_of_interest_mode="country_preset")),
        ("/footprint", _query_params(rx_power_threshold_dbm="-130")),
    ]
    with APP.test_client() as client:
        for path, params in cases:
            response = client.get(path, query_string={**params, "prepare": "1"})
            assert response.status_code == 422, path
            body = response.get_json()
            assert body["error"] == "invalid_clutter_config"
            assert "clutter_percentile" in body["detail"]


def test_cli_bad_clutter_config_exits_as_config_error(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(_cli_config()), encoding="utf-8")

    result = CliRunner().invoke(satplan, ["run", str(config_path), "-o", str(tmp_path / "out")])

    assert result.exit_code == 1
    assert "Config error:" in result.stderr
    assert "clutter_percentile" in result.stderr


def test_load_project_rejects_invalid_top_level_clutter(tmp_path):
    project_name = "Phase3InvalidClutterProject"
    project_dir = sp.get_project_dir(project_name, user_id="dev-local-user")
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "config.json").write_text(
        json.dumps(
            {
                "name": project_name,
                "rf": {
                    "rf_schema_version": 1,
                    "clutter_mode": "disabled",
                    "clutter_percentile": None,
                },
                "clutter": {"mode": "enable", "percentile": 50},
                "constellation": {"mode": "synthetic"},
                "analysis": {"mode": "coverage", "coverage": {"polygons": []}},
            }
        ),
        encoding="utf-8",
    )

    try:
        with APP.test_client() as client:
            response = client.get(f"/load_project/{project_name}")
        assert response.status_code == 422
        assert "clutter_mode" in response.get_json()["error"]
    finally:
        if project_dir.exists():
            import shutil

            shutil.rmtree(project_dir)


def test_load_project_preserves_disabled_clutter_percentile():
    project_name = "Phase3DisabledPercentileProject"
    project_dir = sp.get_project_dir(project_name, user_id="dev-local-user")
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "config.json").write_text(
        json.dumps(
            {
                "name": project_name,
                "rf": {
                    "rf_schema_version": 1,
                    "clutter_mode": "disabled",
                    "clutter_percentile": 80.0,
                },
                "clutter": {"mode": "disabled", "percentile": 80.0},
                "constellation": {"mode": "synthetic"},
                "analysis": {"mode": "coverage", "coverage": {"polygons": []}},
            }
        ),
        encoding="utf-8",
    )

    try:
        with APP.test_client() as client:
            response = client.get(f"/load_project/{project_name}")
        assert response.status_code == 200
        body = response.get_json()
        assert body["rf"]["clutter_mode"] == "disabled"
        assert body["rf"]["clutter_percentile"] == 80.0
        assert body["clutter"] == {"mode": "disabled", "percentile": 80.0}
    finally:
        if project_dir.exists():
            import shutil

            shutil.rmtree(project_dir)


def test_load_project_upgrades_legacy_top_level_rf():
    project_name = "Phase3LegacyRfProject"
    project_dir = sp.get_project_dir(project_name, user_id="dev-local-user")
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "config.json").write_text(
        json.dumps(
            {
                "name": project_name,
                "rf": {
                    "frequency_ghz": 12,
                    "clutter_enable": True,
                    "clutter_values": {"50": 8.0},
                    "clutter_fallback": 0,
                    "clutter_percentile": 80.0,
                },
                "constellation": {"mode": "synthetic"},
                "analysis": {"mode": "point", "point": {"lat": 12.9716, "lon": 77.5946, "min_el": 10}},
            }
        ),
        encoding="utf-8",
    )

    try:
        with APP.test_client() as client:
            response = client.get(f"/load_project/{project_name}")
        assert response.status_code == 200
        rf = response.get_json()["rf"]
        assert rf["rf_schema_version"] == 2
        assert rf["digital_link"] is False
        assert rf["clutter_mode"] == "worldcover_p2108_p833"
        assert rf["clutter_percentile"] == 80.0
        assert "clutter_enable" not in rf
        assert "clutter_values" not in rf
    finally:
        if project_dir.exists():
            import shutil

            shutil.rmtree(project_dir)


def test_legacy_shared_link_upgrades_clutter_query_on_loading_page():
    params = _query_params()
    params.pop("rf_schema_version")
    params.pop("clutter_mode")
    params["clutter_enable"] = "on"

    with APP.test_client() as client:
        response = client.get("/view_loading", query_string=params)

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "rf_schema_version=1" in body
    assert "clutter_mode=worldcover_p2108_p833" in body
    assert "clutter_percentile=99.999" in body
    assert "clutter_enable" not in body


def test_load_project_restores_disabled_percentile_type_without_defaulting_invalid_values():
    numeric = sp._load_saved_clutter_fields({"mode": "disabled", "percentile": "80.5"})
    invalid = sp._load_saved_clutter_fields({"mode": "disabled", "percentile": "bad"})

    assert numeric["clutter_percentile"] == 80.5
    assert invalid["clutter_percentile"] == "bad"


def test_load_replay_rejects_unversioned_rf_settings():
    project_name = "Phase3InvalidReplayProject"
    project_dir = sp.get_project_dir(project_name, user_id="dev-local-user")
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "replay.json").write_text(
        json.dumps({"timesteps": [], "rf_settings": {"clutter_enable": True}}),
        encoding="utf-8",
    )

    try:
        with APP.test_client() as client:
            response = client.post(f"/load_replay/{project_name}")
        assert response.status_code == 422
        body = response.get_json()
        assert "rf_schema_version" in body["error"]
        assert body["key"] == "rf_schema_version"
        assert body["error_code"] == "rf_schema_version_invalid"
    finally:
        if project_dir.exists():
            import shutil

            shutil.rmtree(project_dir)


def test_saved_aoi_rejects_old_clutter_fields():
    with pytest.raises(sp.ClutterConfigError, match="old clutter fields"):
        sp._validate_saved_aoi_clutter({"clutter_enable": True})


def test_save_run_config_rejects_old_clutter_fields():
    with APP.test_client() as client:
        response = client.post("/save_run_config", json=_project_config_with_old_aoi_clutter())

    assert response.status_code == 422
    assert "old clutter fields" in response.get_json()["error"]


def test_store_last_run_config_rejects_old_clutter_fields():
    with APP.test_client() as client:
        response = client.post("/store_last_run_config", json=_project_config_with_old_aoi_clutter())

    assert response.status_code == 422
    assert "old clutter fields" in response.get_json()["error"]


def test_autosave_routes_accept_valid_versioned_clutter(monkeypatch, tmp_path):
    monkeypatch.setattr(sp, "get_project_dir", lambda name, user_id=None: tmp_path / name)
    config = _valid_project_config()

    with APP.test_client() as client:
        save_response = client.post("/save_run_config", json=config)
        last_response = client.post("/store_last_run_config", json=config)

    assert save_response.status_code == 200
    assert save_response.get_json()["success"] is True
    assert (tmp_path / sp.CURRENT_PROJECT_FOLDER / "config.json").exists()
    assert last_response.status_code == 200
    assert last_response.get_json()["success"] is True
    last_run = json.loads((tmp_path / sp.CURRENT_PROJECT_FOLDER / "LastRunConfig.json").read_text())
    assert last_run["config"]["rf"]["clutter_mode"] == "worldcover_p2108_p833"


def test_autosave_routes_reject_unversioned_rf_blocks():
    config = _valid_project_config()
    config["rf"] = {"frequency_ghz": 12}

    with APP.test_client() as client:
        save_response = client.post("/save_run_config", json=config)
        last_response = client.post("/store_last_run_config", json=config)

    assert save_response.status_code == 422
    assert "rf_schema_version is required" in save_response.get_json()["error"]
    assert last_response.status_code == 422
    assert "rf_schema_version is required" in last_response.get_json()["error"]


def test_rejected_save_run_config_is_not_logged(monkeypatch):
    logged = []
    monkeypatch.setattr(sp.usage_log, "log_run", lambda *args, **kwargs: logged.append((args, kwargs)))
    config = _project_config_with_old_aoi_clutter()
    config["usage_event"] = "run_simulation"

    with APP.test_client() as client:
        response = client.post("/save_run_config", json=config)

    assert response.status_code == 422
    assert logged == []


def test_import_project_upgrades_legacy_top_level_rf():
    payload = _valid_project_config()
    project_name = "Phase3LegacyImportProject"
    payload["name"] = project_name
    payload["rf"] = {
        "frequency_ghz": 12,
        "clutter_mode": "disable",
        "clutter_values": {"50": 8.0},
        "clutter_fallback": 0,
    }
    project_dir = sp.get_project_dir(project_name, user_id="dev-local-user")
    body = BytesIO(json.dumps(payload).encode("utf-8"))

    try:
        with APP.test_client() as client:
            response = client.post(
                "/import_project?overwrite=1",
                data={"config_file": (body, "project.json")},
                content_type="multipart/form-data",
            )

        assert response.status_code == 200
        stored = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))
        rf = stored["rf"]
        assert rf["rf_schema_version"] == 2
        assert rf["digital_link"] is False
        assert rf["clutter_mode"] == "disabled"
        assert rf["clutter_percentile"] == 50.0
        assert "clutter_values" not in rf
        assert "clutter_fallback" not in rf
    finally:
        if project_dir.exists():
            import shutil

            shutil.rmtree(project_dir)


def test_import_project_accepts_old_clutter_fields_for_compatibility():
    payload = _project_config_with_old_aoi_clutter()
    payload["name"] = f"Phase3OldClutterImport-{uuid.uuid4().hex}"
    body = BytesIO(json.dumps(payload).encode("utf-8"))
    project_dir = sp.get_project_dir(payload["name"], user_id="dev-local-user")

    try:
        with APP.test_client() as client:
            response = client.post(
                "/import_project",
                data={"config_file": (body, "project.json")},
                content_type="multipart/form-data",
            )

        assert response.status_code == 200
        stored = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))
        assert stored["rf"]["rf_schema_version"] == 2
        assert stored["analysis"]["coverage"]["clutter"]["clutter_enable"] is True
    finally:
        if project_dir.exists():
            import shutil

            shutil.rmtree(project_dir)


def test_antenna_pattern_payload_carries_disabled_versioned_clutter(monkeypatch):
    captured = {}

    def fake_radio_antenna_pattern(payload):
        captured.update(payload)
        return {"angles": [0], "gains": [0.0]}

    monkeypatch.setattr(sp, "_radio_antenna_pattern", fake_radio_antenna_pattern)

    html = sp._render_antenna_pattern({"model": "gaussian", "freq": "12"})

    assert "Radio engine unavailable" not in html
    assert captured["rf_schema_version"] == 2
    assert captured["clutter_mode"] == "disabled"
    assert captured["clutter_percentile"] is None
