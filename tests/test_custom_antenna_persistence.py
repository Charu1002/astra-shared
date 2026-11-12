#!/usr/bin/env python3

from pathlib import Path

from astra_shared.custom_antenna_schema import default_custom_antenna

import satellite_planner as sp
from satellite_planner import (
    CUSTOM_ANTENNA_PROJECT_FILENAME,
    _normalize_project_custom_antenna_payload,
)


def _write_legacy_project_pattern(config: dict, project_dir: Path) -> None:
    """Lay out a project the way releases before 2026-11-11 saved it: the
    parsed payload in custom_antenna.json, referenced from config.json.
    Nothing writes this layout any more; it must still be readable."""
    import json

    rf = config["rf"]
    (project_dir / CUSTOM_ANTENNA_PROJECT_FILENAME).write_text(json.dumps(rf["custom_antenna"]), encoding="utf-8")
    rf["custom_antenna_ref"] = CUSTOM_ANTENNA_PROJECT_FILENAME
    rf["custom_antenna"] = default_custom_antenna()


def test_project_manager_persistence_key_path_is_rf_custom_antenna_contract():
    js = Path("static/js/project-manager.js").read_text(encoding="utf-8")
    assert "const antennaModel = document.querySelector('[name=\"antenna_model\"]')?.value || 'gaussian';" in js
    assert "const customAntennaForSave = antennaModel === 'custom' && window.customAntennaData" in js
    assert "data.rf.custom_antenna = customAntennaForSave;" in js
    assert "window.customAntennaData = rf.custom_antenna;" in js


def test_footprint_request_keeps_custom_antenna_payload():
    source = Path("satellite_planner.py").read_text(encoding="utf-8")

    assert '"custom_antenna": rf["custom_antenna"],' in source


def test_project_manager_save_helper_defaults_custom_payload_for_non_custom_models():
    js = Path("static/js/project-manager.js").read_text(encoding="utf-8")
    assert "const customAntennaForSave = antennaModel === 'custom' && window.customAntennaData" in js
    assert "if (customAntennaForSave)" in js
    assert "window.customAntennaData = null;" in js


def test_server_normalization_resets_custom_payload_for_non_custom_models():
    config = {
        "rf": {
            "antenna_model": "gaussian",
            "custom_antenna": {
                "enabled": True,
                "source_format": "csv",
                "filename": "large.csv",
                "frequency_hz": 12_000_000_000,
                "psi_deg": [0, 1],
                "phi_deg": [0, 90],
                "gain_dbi": [[1, 1], [0, 0]],
                "validation": {"is_valid": True, "errors": [], "warnings": []},
            },
        }
    }

    normalized = _normalize_project_custom_antenna_payload(config)
    assert normalized["rf"]["custom_antenna"] == default_custom_antenna()


def test_server_normalization_keeps_custom_model_payload_inline():
    config = {
        "rf": {
            "antenna_model": "custom",
            "custom_antenna": {
                "enabled": True,
                "source_format": "csv",
                "frequency_hz": "12000000000",
                "psi_deg": [0, 30],
                "phi_deg": [0, 90],
                "gain_dbi": [[10, 9], [8, 7]],
            },
        }
    }

    normalized = _normalize_project_custom_antenna_payload(config)
    payload = normalized["rf"]["custom_antenna"]
    assert payload["enabled"] is True
    assert payload["frequency_hz"] == 12_000_000_000.0
    assert payload["validation"]["is_valid"] is True


def test_server_normalization_keeps_realistic_large_custom_pattern():
    psi = [float(v) for v in range(40)]
    phi = [float(v * 10) for v in range(36)]
    gain = [[float(-(i + j)) for j in range(len(phi))] for i in range(len(psi))]
    config = {
        "rf": {
            "antenna_model": "custom",
            "custom_antenna": {
                "enabled": True,
                "source_format": "csv",
                "frequency_hz": 12_000_000_000,
                "psi_deg": psi,
                "phi_deg": phi,
                "gain_dbi": gain,
            },
        }
    }

    normalized = _normalize_project_custom_antenna_payload(config)
    payload = normalized["rf"]["custom_antenna"]
    assert payload["validation"]["is_valid"] is True
    assert len(payload["psi_deg"]) == 40
    assert len(payload["phi_deg"]) == 36
    assert len(payload["gain_dbi"]) == 40
    assert len(payload["gain_dbi"][0]) == 36


def test_legacy_project_json_pattern_still_hydrates(tmp_path):
    config = {
        "rf": {
            "antenna_model": "custom",
            "custom_antenna": {
                "enabled": True,
                "source_format": "csv",
                "frequency_hz": 12_000_000_000,
                "psi_deg": [0, 30],
                "phi_deg": [0, 90],
                "gain_dbi": [[10, 9], [8, 7]],
            },
        }
    }

    _write_legacy_project_pattern(config, tmp_path)

    _normalize_project_custom_antenna_payload(config, hydrate=True, project_dir=tmp_path)
    assert config["rf"]["custom_antenna"]["validation"]["is_valid"] is True
    assert config["rf"]["custom_antenna"]["gain_dbi"] == [[10.0, 9.0], [8.0, 7.0]]


def test_current_coverage_params_hydrate_external_custom_pattern(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path)
    user_id = "dev-local-user"
    current_dir = tmp_path / user_id / "Current"
    current_dir.mkdir(parents=True)

    valid_pattern = {
        "enabled": True,
        "source_format": "csv",
        "frequency_hz": 12_000_000_000,
        "psi_deg": [0, 30],
        "phi_deg": [0, 90],
        "gain_dbi": [[10, 9], [8, 7]],
    }
    config = {
        "rf": {
            "antenna_model": "custom",
            "custom_antenna": default_custom_antenna(),
            "custom_antenna_ref": CUSTOM_ANTENNA_PROJECT_FILENAME,
        }
    }
    (current_dir / "config.json").write_text(__import__("json").dumps(config), encoding="utf-8")
    (current_dir / CUSTOM_ANTENNA_PROJECT_FILENAME).write_text(
        __import__("json").dumps(valid_pattern),
        encoding="utf-8",
    )

    params = sp._hydrate_current_custom_antenna_params(
        {"antenna_model": "custom"},
        user_id=user_id,
    )

    assert params["custom_antenna"]["validation"]["is_valid"] is True
    assert params["custom_antenna"]["gain_dbi"] == [[10.0, 9.0], [8.0, 7.0]]


def test_legacy_project_json_large_pattern_still_hydrates(tmp_path):
    psi = [float(value) for value in range(200)]
    phi = [float(value) for value in range(360)]
    gain = [[float(-(row + column) / 10.0) for column in range(360)] for row in range(200)]
    config = {
        "rf": {
            "antenna_model": "custom",
            "custom_antenna": {
                "enabled": True,
                "source_format": "csv",
                "frequency_hz": 12_000_000_000,
                "psi_deg": psi,
                "phi_deg": phi,
                "gain_dbi": gain,
            },
        }
    }

    _write_legacy_project_pattern(config, tmp_path)

    _normalize_project_custom_antenna_payload(config, hydrate=True, project_dir=tmp_path)
    restored = config["rf"]["custom_antenna"]
    assert restored["validation"]["is_valid"] is True
    assert len(restored["psi_deg"]) == 200
    assert len(restored["phi_deg"]) == 360
    assert len(restored["gain_dbi"]) == 200
