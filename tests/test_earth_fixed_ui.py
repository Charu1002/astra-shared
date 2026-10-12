from astra_shared.earth_fixed_validation import validate_earth_fixed_request


def test_ui_validation_does_not_normalize_unsupported_earth_fixed_mode():
    errors = validate_earth_fixed_request(
        {"pointing_mode": "earth_fixed", "targets": [{"target_id": "T1", "target_lat": 0, "target_lon": 0}]},
        analysis_mode="footprint",
    )
    assert "earth_fixed_analysis_mode_unsupported" in errors

