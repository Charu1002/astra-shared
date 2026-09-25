import json
import os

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
        assert body["error"] == "invalid_clutter_config"
        assert "rf_schema_version" in body["detail"]
    finally:
        if project_dir.exists():
            import shutil

            shutil.rmtree(project_dir)


def test_saved_aoi_rejects_old_clutter_fields():
    with pytest.raises(sp.ClutterConfigError, match="old clutter fields"):
        sp._validate_saved_aoi_clutter({"clutter_enable": True})


def test_antenna_pattern_payload_carries_disabled_versioned_clutter(monkeypatch):
    captured = {}

    def fake_radio_antenna_pattern(payload):
        captured.update(payload)
        return {"angles": [0], "gains": [0.0]}

    monkeypatch.setattr(sp, "_radio_antenna_pattern", fake_radio_antenna_pattern)

    html = sp._render_antenna_pattern({"model": "gaussian", "freq": "12"})

    assert "Radio engine unavailable" not in html
    assert captured["rf_schema_version"] == 1
    assert captured["clutter_mode"] == "disabled"
    assert captured["clutter_percentile"] is None
