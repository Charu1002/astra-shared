from engine_client import _rf_to_payload


def test_coverage_payload_preserves_non_default_rf_values():
    payload = _rf_to_payload(
        {
            # Main's clutter Phase 3: RF settings are versioned.
            "rf_schema_version": 1,
            "clutter_mode": "disabled",
            "pointing_mode": "earth_fixed",
            "min_elevation_deg": 22.0,
            "atmospheric_mode": "enable",
            "availability_percent": 97.0,
            "aperture_radius_wl": 17.0,
        }
    )
    assert payload["min_elevation_deg"] == 22.0
    assert payload["atmospheric_mode"] == "enable"
    assert payload["availability_percent"] == 97.0
    assert payload["aperture_radius_wl"] == 17.0

