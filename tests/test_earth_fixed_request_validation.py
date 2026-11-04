import json

import engine_client
from cli_config import validate_config
from engine_client import _rf_to_payload


def earth_fixed_rf(**extra):
    value = {
        # Main's clutter Phase 3: RF settings are versioned.
        "rf_schema_version": 1,
        "clutter_mode": "disabled",
        "pointing_mode": "earth_fixed",
        "assignment_rule": "highest_elevation",
        "max_steer_deg": 45.0,
        "min_elevation_deg": 10.0,
        "targets": [{"target_id": "t1", "label": "T1", "target_lat": 1.0, "target_lon": 2.0, "target_alt_km": 0.0}],
        "atmospheric_mode": "disable",
        "availability_percent": 99.0,
    }
    value.update(extra)
    return value


def test_rf_payload_keeps_canonical_earth_fixed_fields_and_drops_legacy_alias():
    payload = _rf_to_payload({**earth_fixed_rf(), "freq_hz": 12e9, "targets_json": json.dumps([])})
    assert payload["pointing_mode"] == "earth_fixed"
    assert payload["assignment_rule"] == "highest_elevation"
    assert payload["max_steer_deg"] == 45.0
    assert payload["min_elevation_deg"] == 10.0
    assert payload["targets"][0]["target_id"] == "t1"
    assert "targets_json" not in payload


def test_cli_validation_rejects_earth_fixed_footprint_before_engine():
    config = {
        "constellation": {"mode": "fixed", "fixed": {"lat": 0, "lon": 0, "alt_km": 550}},
        "rf": earth_fixed_rf(),
        "analysis": {"mode": "footprint", "footprint": {}},
    }
    assert any(
        "Earth-fixed pointing is not supported for this analysis mode." in message
        for message in validate_config(config)
    )


def test_cli_validation_rejects_public_debug_reachability():
    config = {
        "constellation": {"mode": "fixed", "fixed": {"lat": 0, "lon": 0, "alt_km": 550}},
        "rf": {**earth_fixed_rf(), "debug_target_reachability": True},
        "analysis": {"mode": "point", "point": {}},
    }
    assert any("Target reachability diagnostics are not public." in message for message in validate_config(config))


def test_radio_coverage_places_fields_inside_nested_rf(monkeypatch):
    captured = {}

    monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(
        engine_client,
        "_post_with_retry",
        lambda *args, **kwargs: captured.setdefault("payload", args[3]) or {"points": [], "bounds": {}},
    )
    engine_client.radio_coverage([], earth_fixed_rf(), return_envelope=True)
    payload = captured["payload"]
    assert payload["rf"]["pointing_mode"] == "earth_fixed"
    assert payload["rf"]["targets"]
    assert "pointing_mode" not in payload
