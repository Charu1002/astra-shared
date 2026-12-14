from astra_shared.earth_fixed_validation import (
    EARTH_FIXED_VALIDATION_REGISTRY,
    EarthFixedRuntimeError,
    EarthFixedValidationError,
    earth_fixed_runtime_error_envelope,
    validation_error_detail,
    request_validation_error_envelope,
    get_highest_cn_availability,
    validate_earth_fixed_request,
)


def earth_fixed(**overrides):
    value = {
        "pointing_mode": "earth_fixed",
        "assignment_rule": "highest_elevation",
        "targets": [{"target_id": "t1", "label": "T1", "target_lat": 0.0, "target_lon": 0.0, "target_alt_km": 0.0}],
    }
    value.update(overrides)
    return value


def test_registry_contains_metadata_for_each_known_code():
    assert EARTH_FIXED_VALIDATION_REGISTRY
    for code, meta in EARTH_FIXED_VALIDATION_REGISTRY.items():
        assert meta["message"]
        assert meta["field"] is not None
        assert meta["category"]


def test_validation_error_has_stable_codes_and_request_envelope():
    exc = EarthFixedValidationError(["invalid_pointing_mode", "invalid_pointing_mode"])
    assert exc.codes == ["invalid_pointing_mode"]
    envelope = request_validation_error_envelope(exc.codes)
    assert envelope["error"] == "request_validation_failed"
    assert envelope["errors"][0]["code"] == "invalid_pointing_mode"
    assert envelope["errors"][0]["category"] == "request"


def test_occurrence_entries_survive_exception_and_render_exact_context():
    entries = [
        {
            "code": "cell_coordinate_invalid",
            "occurrence": {"cell_index": 1, "key": "lat"},
            "label": "C1",
            "value": "x",
        },
        {
            "code": "cell_coordinate_invalid",
            "occurrence": {"cell_index": 2, "key": "lat"},
            "label": "C2",
            "value": None,
        },
    ]
    exc = EarthFixedValidationError(entries)
    assert exc.codes == ["cell_coordinate_invalid", "cell_coordinate_invalid"]
    envelope = request_validation_error_envelope(exc.entries)
    assert [item["occurrence"]["cell_index"] for item in envelope["errors"]] == [1, 2]
    assert envelope["errors"][0]["message"] == (
        "C1: lat must be a number in degrees (got string). "
        "Set lat to a number."
    )


def test_auto_mcs_rf_errors_identify_the_saved_rf_key():
    envelope = request_validation_error_envelope(
        ["shannon_attenuation_factor_invalid", "overhead_percent_invalid"]
    )
    assert [detail["field"] for detail in envelope["errors"]] == [
        "shannon_attenuation_factor",
        "overhead_percent",
    ]
    assert all(detail["category"] == "request" for detail in envelope["errors"])


def test_unknown_validation_code_uses_safe_metadata_fallback():
    detail = request_validation_error_envelope(["unknown_code"])["errors"][0]
    assert detail["message"] == "Validation failed."
    assert detail["category"] == "internal"


def test_disabled_highest_cn_sources_are_available_without_adapters():
    result = get_highest_cn_availability("point", earth_fixed(assignment_rule="highest_cn"))
    assert result["clutter_loss"]["available"]
    assert result["atmospheric_loss"]["available"]


def test_static_point_highest_cn_atmosphere_is_rejected():
    errors = validate_earth_fixed_request(
        earth_fixed(assignment_rule="highest_cn", atmospheric_mode="enable"),
        entry_point="live_point_bulk",
    )
    assert errors == ["highest_cn_atmosphere_unavailable"]


def test_disabled_nadir_does_not_validate_stale_earth_fixed_fields():
    assert validate_earth_fixed_request({"pointing_mode": "nadir", "assignment_rule": "highest_cn", "atmospheric_mode": "enable"}) == []


def test_versioned_clutter_mode_drives_highest_cn_clutter_requirement():
    # Main's clutter Phase 3 replaced clutter_enable with clutter_mode; the
    # highest-C/N clutter source must follow clutter_mode, not the old flag.
    enabled = get_highest_cn_availability(
        "scalar_point", earth_fixed(assignment_rule="highest_cn", clutter_mode="worldcover_p2108_p833")
    )
    assert enabled["clutter_loss"]["enabled"] is True
    disabled = get_highest_cn_availability(
        "scalar_point", earth_fixed(assignment_rule="highest_cn", clutter_mode="disabled")
    )
    assert disabled["clutter_loss"]["enabled"] is False


POINT_TIME_COLLISION_MESSAGE = "Point Analysis snapshots conflict at the same millisecond."


def test_point_time_collision_is_a_runtime_failure():
    """Must-catch (#122): two Point snapshots at the same millisecond are a
    runtime failure of the run, not a request error. The code keeps its
    timestamp field and message; only the category is runtime."""
    assert EARTH_FIXED_VALIDATION_REGISTRY["point_time_collision"] == {
        "field": "timestamp",
        "category": "runtime",
        "message": POINT_TIME_COLLISION_MESSAGE,
    }
    assert validation_error_detail("point_time_collision") == {
        "code": "point_time_collision",
        "message": POINT_TIME_COLLISION_MESSAGE,
        "field": "timestamp",
        "category": "runtime",
    }


def test_point_time_collision_runtime_envelope():
    """The envelope Radio returns for the collision carries the runtime
    category, the code, the timestamp field and the registry message."""
    envelope = earth_fixed_runtime_error_envelope(EarthFixedRuntimeError("point_time_collision"))
    assert envelope == {
        "error": "earth_fixed_runtime_failed",
        "errors": [
            {
                "code": "point_time_collision",
                "message": POINT_TIME_COLLISION_MESSAGE,
                "field": "timestamp",
                "category": "runtime",
            }
        ],
    }


def test_point_time_collision_leaves_the_other_categories_unchanged():
    """Control: the change moves only point_time_collision. The trajectory
    collision stays runtime and a neighbouring Point code stays request."""
    assert EARTH_FIXED_VALIDATION_REGISTRY["trajectory_time_collision"]["category"] == "runtime"
    assert EARTH_FIXED_VALIDATION_REGISTRY["coverage_time_required"]["category"] == "request"
