from cli_config import extract_rf_params, validate_config


def _earth_fixed_coverage_config():
    return {
        "constellation": {"mode": "fixed", "fixed": {"lat": 0, "lon": 0, "alt_km": 550}},
        "analysis": {"mode": "coverage", "coverage": {}},
        "rf": {
            # Main's clutter Phase 3: RF settings are versioned.
            "rf_schema_version": 1,
            "clutter_mode": "disabled",
            "pointing_mode": "earth_fixed",
            "targets_json": '[{"target_id":"T1","label":"T1","target_lat":1,"target_lon":2}]',
        },
    }


def test_cli_coverage_uses_ten_degree_default_and_canonical_targets():
    config = _earth_fixed_coverage_config()
    rf = extract_rf_params(config)
    assert rf["min_elevation_deg"] == 10.0
    assert rf["targets"][0]["target_id"] == "T1"


def test_cli_rejects_earth_fixed_coverage_deferred_to_phase_2():
    # [rev3: REV2-03] Earth-fixed Coverage through the UI CLI has no configured
    # manifest / client_sat_id / coverage_result_id wiring and is deferred to
    # Phase 2 (plan section 1 item 6 / section 13 item 0); it must be rejected
    # at the UI CLI validation boundary rather than running.
    config = _earth_fixed_coverage_config()
    assert any(
        "Earth-fixed pointing is not supported for this analysis mode." in message
        for message in validate_config(config)
    )


def test_cli_nadir_coverage_still_runs():
    config = _earth_fixed_coverage_config()
    config["rf"]["pointing_mode"] = "nadir"
    assert "earth_fixed_analysis_mode_unsupported" not in validate_config(config)


def test_cli_earth_fixed_point_still_runs():
    config = _earth_fixed_coverage_config()
    config["analysis"] = {"mode": "point", "point": {}}
    assert "earth_fixed_analysis_mode_unsupported" not in validate_config(config)
