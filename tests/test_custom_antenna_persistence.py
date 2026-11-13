#!/usr/bin/env python3

import json
from pathlib import Path

from astra_shared.custom_antenna_schema import default_custom_antenna

import satellite_planner as sp
from custom_antenna_store import LEGACY_CUSTOM_ANTENNA_JSON
from satellite_planner import _normalize_project_custom_antenna_payload


def _write_legacy_project_pattern(config: dict, project_dir: Path) -> None:
    """Lay out a project the way releases before 2026-11-11 saved it: the
    parsed payload in custom_antenna.json, referenced from config.json.
    Nothing reads or writes this layout any more (Issue #149)."""
    rf = config["rf"]
    (project_dir / LEGACY_CUSTOM_ANTENNA_JSON).write_text(json.dumps(rf["custom_antenna"]), encoding="utf-8")
    rf["custom_antenna_ref"] = LEGACY_CUSTOM_ANTENNA_JSON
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


def _valid_inline_pattern() -> dict:
    return {
        "enabled": True,
        "source_format": "csv",
        "frequency_hz": 12_000_000_000,
        "psi_deg": [0, 30],
        "phi_deg": [0, 90],
        "gain_dbi": [[10, 9], [8, 7]],
    }


def test_legacy_project_json_pattern_is_not_restored(tmp_path):
    # Issue #149, "Compatibility": the older custom_antenna.json format is not
    # read. Open reports the pattern as not restored instead.
    config = {"rf": {"antenna_model": "custom", "custom_antenna": _valid_inline_pattern()}}
    _write_legacy_project_pattern(config, tmp_path)

    problems: list[str] = []
    _normalize_project_custom_antenna_payload(config, hydrate=True, project_dir=tmp_path, problems=problems)
    assert config["rf"]["custom_antenna"] == default_custom_antenna()
    assert problems == [sp.CUSTOM_ANTENNA_NO_PATTERN_FILE_REASON]


def test_inline_payload_without_a_reference_is_not_restored(tmp_path):
    # A pattern written inline in config.json, with no reference, is not
    # trusted on Open either (config.json is untrusted on the import path).
    config = {"rf": {"antenna_model": "custom", "custom_antenna": _valid_inline_pattern()}}

    problems: list[str] = []
    _normalize_project_custom_antenna_payload(config, hydrate=True, project_dir=tmp_path, problems=problems)
    assert config["rf"]["custom_antenna"] == default_custom_antenna()
    assert problems == [sp.CUSTOM_ANTENNA_NO_PATTERN_FILE_REASON]


def test_current_params_ignore_a_legacy_json_pattern(tmp_path, monkeypatch):
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path)
    user_id = "dev-local-user"
    current_dir = tmp_path / user_id / "Current"
    current_dir.mkdir(parents=True)
    config = {
        "rf": {
            "antenna_model": "custom",
            "custom_antenna": default_custom_antenna(),
            "custom_antenna_ref": LEGACY_CUSTOM_ANTENNA_JSON,
        }
    }
    (current_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")
    (current_dir / LEGACY_CUSTOM_ANTENNA_JSON).write_text(json.dumps(_valid_inline_pattern()), encoding="utf-8")

    params = sp._hydrate_current_custom_antenna_params({"antenna_model": "custom"}, user_id=user_id)

    assert "custom_antenna" not in params or not params["custom_antenna"].get("enabled")
