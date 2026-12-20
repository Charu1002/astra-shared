import json

import pytest

from astra_shared.param_parsing import RfParamParseError, parse_rf_params
from astra_shared.earth_fixed_validation import (
    EARTH_FIXED_VALIDATION_REGISTRY,
    request_validation_error_envelope,
    validate_b1_cell_entries,
    validate_earth_fixed_request,
    validation_entries_for_codes,
)


BASE = {
    "rf_schema_version": 1,
    "clutter_mode": "disabled",
    "clutter_percentile": 50.0,
}
CELL = {"label": "C1", "lat": 12.5, "lon": 77.25}


def parse(extra=None, **kwargs):
    return parse_rf_params({**BASE, **(extra or {})}, **kwargs)


def errors(extra):
    return parse(extra, collect_errors=True)["rf_param_errors"]


def test_b1_defaults_are_normalized_in_one_place():
    rf = parse()
    assert rf["cells"] == []
    assert rf["cell_lattice"] is None
    assert rf["beam_hopping"] == "off"
    assert rf["illumination_pattern"] == "interleaved"
    assert rf["dwell_s"] == 0.001
    assert rf["rx_pattern"] == "isotropic"


def test_cell_defaults_and_null_values():
    rf = parse(
        {
            "pointing_mode": "earth_fixed",
            "cells": [{"lat": 1, "lon": 2}],
            "cell_lattice": None,
        }
    )
    assert rf["cells"] == [
        {"label": "Cell-1", "lat": 1, "lon": 2, "freq_group": 1, "pol": "A"}
    ]
    assert parse({"cells": None})["cells"] == []
    assert parse({"cells_json": "null"})["cells"] == []
    assert parse({"cells": None, "cells_json": "null"})["cells"] == []
    assert "cells_not_list" not in errors({"cells_json": "null"})
    assert rf["cell_lattice"] is None


def test_non_text_label_keeps_independent_coordinate_entry():
    parsed = parse({"cells": [{"label": 5, "lat": "x", "lon": 20}]}, collect_errors=True)
    entries = validation_entries_for_codes(parsed, parsed["rf_param_errors"])
    assert [entry["code"] for entry in entries if entry["code"] in {
        "cell_label_invalid", "cell_coordinate_invalid"
    }] == ["cell_label_invalid", "cell_coordinate_invalid"]
    assert "cell 1" in entries[0]["message"]
    assert "number" in entries[0]["message"]


def test_bad_dual_pol_skips_dependent_cell_sense_entry():
    parsed = parse({"beam_mode": "multiple", "dual_pol": "true",
                    "cells": [{**CELL, "pol": "B"}]}, collect_errors=True)
    assert "cell_pol_b_requires_dual_pol" not in [
        entry["code"] for entry in validate_b1_cell_entries(parsed)
    ]


def test_bad_reuse_factor_skips_dependent_lattice_pair_entry():
    lattice = {"centre_lat": 0, "centre_lon": 0, "cell_diameter_km": 90,
               "rows": 1, "columns": 1, "colours": 3}
    for n_f in (9, "wrong"):
        parsed = parse({"beam_mode": "multiple", "freq_reuse_factor": n_f,
                        "cell_lattice": lattice}, collect_errors=True,
                       check_cell_lattice=True)
        assert "cell_lattice_colours_invalid" not in parsed["rf_param_errors"]


def test_null_dual_pol_does_not_default_to_false_for_four_colours_two_groups():
    lattice = {"centre_lat": 0, "centre_lon": 0, "cell_diameter_km": 90,
               "rows": 1, "columns": 1, "colours": 4}
    invalid = parse({"beam_mode": "multiple", "freq_reuse_factor": 2,
                     "dual_pol": None, "cell_lattice": lattice},
                    collect_errors=True, check_cell_lattice=True)
    assert "cell_lattice_colours_invalid" not in invalid["rf_param_errors"]
    false = parse({"beam_mode": "multiple", "freq_reuse_factor": 2,
                   "dual_pol": False, "cell_lattice": lattice},
                  collect_errors=True, check_cell_lattice=True)
    assert "cell_lattice_colours_invalid" in false["rf_param_errors"]


def test_repeated_label_has_one_entry_per_label_not_per_repeat():
    cells = [{"label": label, "lat": 0, "lon": 0} for label in ("X", "X", "X", "Y", "Y")]
    parsed = parse({"cells": cells}, collect_errors=True)
    entries = [entry for entry in validate_b1_cell_entries(parsed)
               if entry["code"] == "cell_label_duplicate"]
    assert [entry["label"] for entry in entries] == ["X", "Y"]


def test_list_participation_and_counts_use_sent_rows_before_filtering():
    parsed = parse({"pointing_mode": "earth_fixed", "targets": [
        {"label": "T", "target_lat": 0, "target_lon": 0}],
        "cells": [False]}, collect_errors=True)
    codes = validate_earth_fixed_request(parsed, analysis_mode="coverage")
    assert "earth_fixed_targets_and_cells" in codes
    assert "cells_required" not in codes
    rendered = validation_entries_for_codes(parsed, codes)
    both = next(item for item in rendered if item["code"] == "earth_fixed_targets_and_cells")
    assert "1 targets and 1 cells" in both["message"]
    # The target table has no Clear all button (ui #226): the message names
    # the buttons that clear it. The form shows the same text.
    assert "(Select all, then Delete selected, in the target table)" in both["message"]
    assert "Clear all" not in both["message"]


def test_oversized_earth_moving_list_keeps_mode_entry_and_raw_count():
    parsed = parse({"pointing_mode": "earth_moving",
                    "cells": [{"lat": 0, "lon": 0}] * 1001}, collect_errors=True)
    codes = validate_earth_fixed_request(parsed, analysis_mode="coverage")
    assert "cells_require_earth_fixed" in codes
    entry = next(item for item in validation_entries_for_codes(parsed, codes)
                 if item["code"] == "cells_require_earth_fixed")
    assert "got 1001 cells" in entry["message"]


def test_cells_json_decodes_and_agrees_with_native_cells():
    rf = parse(
        {
            "pointing_mode": "earth_fixed",
            "cells": [CELL],
            "cells_json": json.dumps([CELL]),
        }
    )
    assert rf["cells"][0]["label"] == "C1"
    assert rf["cells"][0]["freq_group"] == 1
    assert "conflicting_cells_sources" not in rf.get("rf_param_errors", [])


@pytest.mark.parametrize("value", ["bad", 3, {"lat": 0}, True])
def test_cells_must_be_a_list_without_raising_in_collect_mode(value):
    assert "cells_not_list" in errors({"cells": value})


@pytest.mark.parametrize("value", ["x", True, None, float("inf"), 10**400])
def test_cell_coordinate_type_is_strict_and_overflow_safe(value):
    codes = errors({"cells": [{"lat": value, "lon": value}]})
    assert "cell_coordinate_invalid" in codes


def test_cell_row_and_label_errors_are_typed():
    assert "cell_not_object" in errors({"cells": ["not an object"]})
    assert "cell_label_invalid" in errors(
        {"cells": [{"label": 7, "lat": 0, "lon": 0}]}
    )
    assert "cell_label_duplicate" in errors(
        {
            "cells": [
                {"label": "same", "lat": 0, "lon": 0},
                {"label": "same", "lat": 1, "lon": 1},
            ]
        }
    )


def test_cells_sources_use_strict_json_equality():
    native = [{**CELL, "freq_group": True}]
    encoded = [{**CELL, "freq_group": 1}]
    assert "conflicting_cells_sources" in errors(
        {"cells": native, "cells_json": json.dumps(encoded)}
    )


def test_cells_sources_compare_raw_json_before_normalization():
    native = [{**CELL, "freq_group": 1}]
    assert "conflicting_cells_sources" not in errors(
        {"cells": native, "cells_json": json.dumps([{**CELL, "freq_group": 1.0}])}
    )
    assert "conflicting_cells_sources" in errors(
        {"cells": [{**CELL, "lat": "bad"}], "cells_json": json.dumps(native)}
    )


def test_raw_two_list_presence_survives_bad_rows():
    parsed = parse(
        {
            "pointing_mode": "earth_fixed",
            "targets": [{"target_id": "T1", "target_lat": "bad", "target_lon": 0}],
            "cells": [{"lat": "bad", "lon": 1}],
        },
        collect_errors=True,
    )
    assert "earth_fixed_targets_and_cells" in parsed["rf_param_errors"]


def test_malformed_cells_json_and_lattice_are_typed():
    assert "invalid_cells_json" in errors({"cells_json": "not json"})


def test_deeply_nested_cells_json_is_a_typed_refusal():
    nested = "[" * 10_000 + "0" + "]" * 10_000
    assert "invalid_cells_json" in errors({"cells_json": nested})


def test_multiple_token_variant_is_canonical_for_cell_readers():
    rf = parse({"beam_mode": " Multiple ", "pointing_mode": "earth_fixed",
                "cells": [CELL]}, collect_errors=True)
    assert rf["beam_mode"] == "multiple"


def test_huge_lattice_dimensions_keep_refusal_message_bounded():
    lattice = {
        "centre_lat": 0, "centre_lon": 0, "cell_diameter_km": 1,
        "rows": 10**300, "columns": 10**300, "colours": 1,
    }
    rf = parse({"cell_lattice": lattice}, collect_errors=True, check_cell_lattice=True)
    entries = validation_entries_for_codes(rf, rf["rf_param_errors"])
    message = next(item["message"] for item in entries if item["code"] == "cell_lattice_too_many")
    assert len(message) < 200
    assert "cell_lattice_not_object" in parse(
        {"cell_lattice": "2x4"}, collect_errors=True, check_cell_lattice=True
    )["rf_param_errors"]


def test_engine_parser_ignores_stale_editor_lattice():
    for lattice in ({"rows": "bad"}, "bad"):
        parsed = parse({"cell_lattice": lattice}, collect_errors=True)
        assert not any(code.startswith("cell_lattice_") for code in parsed["rf_param_errors"])


def test_lattice_fields_are_validated_in_order_without_silent_normalization():
    parsed = parse(
        {
            "beam_mode": "multiple",
            "freq_reuse_factor": 2,
            "dual_pol": False,
            "cell_lattice": {
                "centre_lat": 81,
                "centre_lon": 181,
                "cell_diameter_km": 0,
                "rows": "4",
                "columns": 8,
                "colours": 4,
            },
        },
        collect_errors=True,
        check_cell_lattice=True,
    )
    assert parsed["rf_param_errors"] == [
        "cell_lattice_centre_lat_out_of_range",
        "cell_lattice_input_invalid",
        "cell_lattice_colours_invalid",
    ]
    assert [entry["occurrence"]["key"] for entry in parsed["rf_param_error_entries"]] == [
        "centre_lat",
        "centre_lon",
        "cell_diameter_km",
        "rows",
        "colours",
    ]


def test_lattice_dimension_limit_keeps_independent_product_and_pole_errors():
    parsed = parse(
        {
            "beam_mode": "single",
            "cell_lattice": {
                "centre_lat": 0,
                "centre_lon": 0,
                "cell_diameter_km": 90,
                "rows": 1001,
                "columns": 2,
                "colours": 1,
            },
        },
        collect_errors=True,
        check_cell_lattice=True,
    )
    assert parsed["rf_param_errors"] == [
        "cell_lattice_row_out_of_range",
        "cell_lattice_too_many",
        "cell_lattice_input_invalid",
    ]


@pytest.mark.parametrize("rows,columns", [(1001, 2.5), (2.5, 1001)])
def test_lattice_fractional_dimension_never_produces_a_rounded_product(rows, columns):
    parsed = parse(
        {"beam_mode": "single", "cell_lattice": {
            "centre_lat": 0, "centre_lon": 0, "cell_diameter_km": 50,
            "rows": rows, "columns": columns, "colours": 1,
        }},
        collect_errors=True, check_cell_lattice=True,
    )
    codes = parsed["rf_param_errors"]
    assert "cell_lattice_too_many" not in codes
    assert "cell_lattice_input_invalid" in codes


def test_lattice_huge_integer_dimensions_never_iterate_or_raise():
    parsed = parse(
        {
            "beam_mode": "single",
            "cell_lattice": {
                "centre_lat": 0,
                "centre_lon": 0,
                "cell_diameter_km": 90,
                "rows": 10**400,
                "columns": 1,
                "colours": 1,
            },
        },
        collect_errors=True,
        check_cell_lattice=True,
    )
    assert parsed["rf_param_errors"] == ["cell_lattice_input_invalid"]


def test_lattice_product_uses_integer_count_when_float_product_overflows():
    lattice = {
        "centre_lat": 0, "centre_lon": 0, "cell_diameter_km": 1,
        "rows": 1e308, "columns": 10, "colours": 1,
    }
    parsed = parse({"cell_lattice": lattice}, collect_errors=True, check_cell_lattice=True)
    count = next(entry for entry in parsed["rf_param_error_entries"]
                 if entry["code"] == "cell_lattice_too_many")
    assert isinstance(count["count"], int)
    assert count["count"] == int(lattice["rows"]) * 10


@pytest.mark.parametrize(
    "value", ["0.002", True, None, [], float("inf"), 10**400, 0, -1, 86_400.1]
)
def test_dwell_s_requires_a_finite_in_range_json_number(value):
    assert "dwell_s_invalid" in errors({"dwell_s": value})


@pytest.mark.parametrize("value", [5e-324, 0.002, 86_400])
def test_dwell_s_accepts_finite_numbers_at_frozen_bounds(value):
    assert parse({"dwell_s": value})["dwell_s"] == value


@pytest.mark.parametrize(
    ("key", "value", "code"),
    [
        ("beam_hopping", "random", "beam_hopping_invalid"),
        ("illumination_pattern", "random", "illumination_pattern_invalid"),
        ("rx_pattern", "random", "rx_pattern_invalid"),
    ],
)
def test_b1_choice_values_have_typed_errors(key, value, code):
    assert code in errors({key: value})


def test_multiple_beam_default_resolves_to_pre_scheduled():
    rf = parse({"beam_mode": "multiple", "beams": [{}, {}]})
    assert rf["beam_hopping"] == "pre_scheduled"


def test_parked_single_card_beams_do_not_enable_hopping():
    rf = parse({"beam_mode": "single", "beams": [{}, {}]})
    assert rf["beam_hopping"] == "off"


def test_resolved_active_beam_count_overrides_parked_multiple_rows():
    rf = parse(
        {
            "beam_mode": "multiple",
            "beams": [{}, {}],
        },
        active_beam_count=1,
    )
    assert rf["beam_hopping"] == "off"


def test_earth_fixed_cells_satisfy_parser_ground_list_requirement():
    rf = parse({"pointing_mode": "earth_fixed", "cells": [CELL]})
    assert rf["cells"]


def test_cells_without_pointing_mode_keep_the_engine_specific_code():
    parsed = parse({"cells": [CELL]}, collect_errors=True)
    assert parsed["rf_param_errors"] == ["cells_pointing_mode_missing"]


@pytest.mark.parametrize("token", ["", "  ", None, "earth_fixd"])
def test_present_invalid_pointing_mode_is_not_absent_or_earth_moving(token):
    parsed = parse({"pointing_mode": token, "cells": [CELL]}, collect_errors=True)
    codes = validate_earth_fixed_request(parsed, analysis_mode="coverage")
    assert codes.count("invalid_pointing_mode") == 1
    assert "cells_pointing_mode_missing" not in codes
    assert "cells_require_earth_fixed" not in codes


def test_lattice_hold_has_one_release_specific_pointing_entry():
    parsed = parse(
        {"pointing_mode": "lattice_hold", "cells": [CELL]},
        collect_errors=True,
    )
    codes = validate_earth_fixed_request(parsed, analysis_mode="coverage")
    assert "pointing_mode_lattice_hold_unsupported" in codes
    assert "invalid_pointing_mode" not in codes
    assert "cells_require_earth_fixed" not in codes


def test_supported_pointing_alias_uses_earth_fixed_mode():
    parsed = parse({"pointing_mode": " targeted ", "cells": [CELL]})
    assert parsed["pointing_mode"] == "earth_fixed"


@pytest.mark.parametrize("value", ["nearest", "highest_cn"])
def test_cells_use_the_cells_specific_assignment_rule_code(value):
    parsed = parse(
        {
            "pointing_mode": "earth_fixed",
            "assignment_rule": value,
            "cells": [CELL],
        },
        collect_errors=True,
    )
    assert parsed["rf_param_errors"] == [
        "assignment_rule_cells_highest_elevation_only"
    ]


def test_both_lists_hide_the_cells_assignment_rule_code():
    parsed = parse(
        {
            "pointing_mode": "earth_fixed",
            "assignment_rule": "nearest",
            "cells": [CELL],
            "targets": [
                {"target_id": "T1", "target_lat": 0.0, "target_lon": 0.0}
            ],
        },
        collect_errors=True,
    )
    assert "assignment_rule_cells_highest_elevation_only" not in parsed[
        "rf_param_errors"
    ]


def test_coordinate_failures_keep_one_occurrence_per_key():
    parsed = parse(
        {"pointing_mode": "earth_fixed", "cells": [{"lat": "x", "lon": None}]},
        collect_errors=True,
    )
    assert parsed["rf_param_errors"] == ["cell_coordinate_invalid"]
    assert [entry["occurrence"] for entry in parsed["rf_param_error_entries"]] == [
        {"cell_index": 1, "key": "lat"},
        {"cell_index": 1, "key": "lon"},
    ]


def test_later_cell_keeps_original_index_after_bad_coordinate():
    parsed = parse(
        {
            "pointing_mode": "earth_fixed",
            "beam_mode": "multiple",
            "freq_reuse_factor": 2,
            "cells": [
                {"lat": "bad", "lon": 0},
                {"label": "C2", "lat": 1, "lon": 1, "freq_group": 3},
            ],
        },
        collect_errors=True,
    )
    entries = validate_b1_cell_entries(parsed)
    assert {"cell_index": 2, "key": "freq_group"} in [
        entry["occurrence"] for entry in entries
    ]


def test_bad_coordinate_keeps_independent_colour_rows_and_cell_scoped_precedence():
    parsed = parse(
        {
            "pointing_mode": "earth_fixed",
            "beam_mode": "multiple",
            "freq_reuse_factor": 3,
            "dual_pol": False,
            "cells": [
                {"label": "C1", "lat": "12", "lon": 181, "freq_group": 9, "pol": "B"},
                {"label": "C2", "lat": 95, "lon": 0, "freq_group": 9},
            ],
        },
        collect_errors=True,
    )
    entries = validate_b1_cell_entries(parsed)
    occurrences = [(entry["code"], entry["occurrence"]) for entry in entries]
    assert ("cell_lon_out_of_range", {"cell_index": 1, "key": "lon"}) not in occurrences
    assert ("cell_freq_group_invalid", {"cell_index": 1, "key": "freq_group"}) in occurrences
    assert ("cell_pol_b_requires_dual_pol", {"cell_index": 1, "key": "pol"}) in occurrences
    assert ("cell_lat_out_of_range", {"cell_index": 2, "key": "lat"}) in occurrences


def test_absent_nf_defaults_to_three_for_lattice_and_cells():
    lattice = {
        "centre_lat": 0, "centre_lon": 0, "cell_diameter_km": 1,
        "rows": 1.0, "columns": 1.0, "colours": 3.0,
    }
    parsed = parse(
        {"beam_mode": "multiple", "pointing_mode": "earth_fixed",
         "cell_lattice": lattice, "cells": [{**CELL, "freq_group": 5}]},
        collect_errors=True, check_cell_lattice=True,
    )
    assert "cell_lattice_colours_invalid" not in parsed["rf_param_errors"]
    assert "cell_freq_group_invalid" in [
        entry["code"] for entry in validate_b1_cell_entries(parsed)
    ]


def test_coverage_empty_set_is_one_entry_and_malformed_list_hides_it():
    empty = parse({"pointing_mode": "earth_fixed"}, collect_errors=True)
    assert validate_earth_fixed_request(empty, analysis_mode="coverage") == ["cells_required"]
    for bad in ("x", 5, {}, True):
        parsed = parse(
            {"pointing_mode": "earth_fixed", "cells": bad},
            collect_errors=True,
        )
        codes = validate_earth_fixed_request(parsed, analysis_mode="coverage")
        assert "cells_not_list" in codes
        assert "cells_required" not in codes
        assert "earth_fixed_targets_required" not in codes


def test_multiple_nonfinite_tx_keeps_independent_entries():
    base = {
        "pointing_mode": "earth_fixed", "beam_mode": "multiple",
        "cells": [{**CELL, "lat": 95}],
        "tx_power_dbw": 1e400,
        "max_steer_deg": "abc",
    }
    parsed = parse(base, collect_errors=True)
    codes = validate_earth_fixed_request(parsed, analysis_mode="coverage")
    assert "tx_power_dbw_invalid" in codes
    assert "max_steer_deg_invalid" in codes
    assert "cell_lat_out_of_range" in codes
    single = parse({**base, "beam_mode": "single"}, collect_errors=True)
    assert "max_steer_deg_invalid" in validate_earth_fixed_request(
        single, analysis_mode="coverage"
    )


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("shannon_attenuation_factor", 1.5, "shannon_attenuation_factor_invalid"),
        ("overhead_percent", 60, "overhead_percent_invalid"),
        ("shannon_attenuation_factor", True, "shannon_attenuation_factor_invalid"),
        ("overhead_percent", "12", "overhead_percent_invalid"),
    ],
)
def test_cells_hidden_capacity_values_follow_main_when_link_off(field, value, code):
    parsed = parse(
        {"rf_schema_version": 2, "pointing_mode": "earth_fixed", "cells": [CELL],
         "digital_link": False, "mcs_selection": "fixed", field: value},
        collect_errors=True,
    )
    assert code not in parsed["rf_param_errors"]


@pytest.mark.parametrize("value", [None, "", "null"])
def test_cells_alpha_empty_spellings_use_main_default(value):
    parsed = parse({"rf_schema_version": 2, "pointing_mode": "earth_fixed",
                    "cells": [CELL], "digital_link": True,
                    "mcs_selection": "auto", "shannon_attenuation_factor": value},
                   collect_errors=True)
    assert "shannon_attenuation_factor_invalid" not in parsed["rf_param_errors"]


def test_error_messages_substitute_once_and_make_valid_json():
    entry = {
        "code": "cell_coordinate_invalid",
        "occurrence": {"cell_index": 2, "key": "lat"},
        "label": "C<type>",
        "value": float("inf"),
    }
    envelope = request_validation_error_envelope([entry, "cells_required"])
    assert "C<type>" in envelope["errors"][0]["message"]
    assert "non-finite number" in envelope["errors"][0]["message"]
    assert "<mode>" not in envelope["errors"][1]["message"]
    json.dumps(envelope, allow_nan=False)


def test_typed_entries_render_counts_and_follow_table_order():
    parsed = parse(
        {"pointing_mode": "earth_fixed", "cells": [CELL],
         "targets": [{"target_id": "T1", "target_lat": 0, "target_lon": 0}],
         "dwell_s": 0},
        collect_errors=True,
    )
    codes = validate_earth_fixed_request(parsed, analysis_mode="coverage")
    entries = validation_entries_for_codes(parsed, codes)
    assert entries[0]["code"] == "earth_fixed_targets_and_cells"
    assert "1 targets and 1 cells" in entries[0]["message"]
    assert all("<" not in entry["message"] for entry in entries)


def test_rendered_cell_entries_survive_request_envelope_without_losing_context():
    parsed = parse(
        {"pointing_mode": "earth_fixed", "beam_mode": "multiple",
         "cells": [
             {"label": "C1", "lat": 95, "lon": 0},
             {"label": "C2", "lat": 96, "lon": 0},
         ]},
        collect_errors=True,
    )
    codes = validate_earth_fixed_request(parsed, analysis_mode="coverage")
    entries = validation_entries_for_codes(parsed, codes)
    envelope = request_validation_error_envelope(entries)
    latitude_entries = [item for item in envelope["errors"] if item["code"] == "cell_lat_out_of_range"]
    assert [item["occurrence"]["cell_index"] for item in latitude_entries] == [1, 2]
    assert "C1" in latitude_entries[0]["message"] and "95" in latitude_entries[0]["message"]
    assert "C2" in latitude_entries[1]["message"] and "96" in latitude_entries[1]["message"]
    json.dumps(envelope, allow_nan=False)


def test_multiple_earth_fixed_targets_need_cells_but_single_targets_do_not():
    rf = {"pointing_mode": "earth_fixed", "beam_mode": "multiple",
          "targets": [{"label": "T1", "lat": 0, "lon": 0}], "cells": []}
    codes = validate_earth_fixed_request(rf, analysis_mode="coverage")
    assert "earth_fixed_multiple_requires_cells" in codes
    assert "cells_required" not in codes
    detail = validation_entries_for_codes(rf, codes)
    assert "1 targets and no cells" in next(
        item["message"] for item in detail
        if item["code"] == "earth_fixed_multiple_requires_cells"
    )
    assert "earth_fixed_multiple_requires_cells" not in validate_earth_fixed_request(
        {**rf, "beam_mode": "single"}, analysis_mode="coverage"
    )


def test_multiple_earth_fixed_beam_keys_make_one_colour_and_one_bandwidth_entry():
    rf = parse({
        "pointing_mode": "earth_fixed", "beam_mode": "multiple",
        "cells": [CELL],
        "beams": [
            {"label": "B1", "freq_group": 1, "pol": "A", "bandwidth_hz": 1e6},
            {"label": "B2", "pol": "B"},
        ],
    }, collect_errors=True)
    codes = validate_earth_fixed_request(rf, analysis_mode="coverage")
    entries = validation_entries_for_codes(rf, codes)
    assert [e["code"] for e in entries if e["code"].startswith("earth_fixed_beam_")] == [
        "earth_fixed_beam_colour_not_used",
        "earth_fixed_beam_colour_not_used",
        "earth_fixed_beam_bandwidth_not_used",
    ]
    assert any("beam 2 (B2)" in e["message"] for e in entries)
    assert not any(e["code"].startswith("earth_fixed_beam_") for e in
                   validation_entries_for_codes(
                       {**rf, "beam_mode": "single"},
                       validate_earth_fixed_request({**rf, "beam_mode": "single"}, analysis_mode="coverage"),
                   ))


def test_multiple_earth_fixed_beams_compare_pattern_gain_and_scan_in_order():
    rf = parse({
        "pointing_mode": "earth_fixed", "beam_mode": "multiple", "cells": [CELL],
        "beams": [
            {"label": "B1", "pattern": "same", "max_gain_dbi": 32.000,
             "pattern_table": {"psi_deg": [0], "phi_deg": [0], "gain_dbi": [[0]]}},
            {"label": "B2", "pattern": "same", "max_gain_dbi": 32.008,
             "pattern_table": {"psi_deg": [0], "phi_deg": [0], "gain_dbi": [[0]]}},
            {"label": "B3", "pattern": "other", "max_gain_dbi": 40,
             "pattern_table": {"psi_deg": [0], "phi_deg": [0], "gain_dbi": [[-1]]}},
            {"label": "B4", "pattern": "same", "max_gain_dbi": 32.02,
             "pattern_table": {"psi_deg": [0], "phi_deg": [0], "gain_dbi": [[0]]}},
            {"label": "B5", "pattern": "same", "max_gain_dbi": 32,
             "scan_state_deg": 2,
             "pattern_table": {"psi_deg": [0], "phi_deg": [0], "gain_dbi": [[0]]}},
        ],
    }, collect_errors=True)
    entries = validation_entries_for_codes(
        rf, validate_earth_fixed_request(rf, analysis_mode="coverage")
    )
    mismatch = [e for e in entries if e["code"] == "earth_fixed_beam_pattern_mismatch"]
    assert [e["occurrence"]["beam_index"] for e in mismatch] == [3, 4, 5]
    assert [f"differs in {field}" in e["message"] for e, field in zip(
        mismatch, ("pattern", "max_gain_dbi", "scan_state_deg")
    )] == [True, True, True]


@pytest.mark.parametrize("second,expected", [
    (20.009999, False), (20.01, False), (30.01, False),
    (20.010001, True), (20.02, True),
])
def test_earth_fixed_beam_gain_tolerance_is_inclusive(second, expected):
    first = 30 if second == 30.01 else 20
    rf = parse({
        "pointing_mode": "earth_fixed", "beam_mode": "multiple", "cells": [CELL],
        "beams": [{"label": "B1", "max_gain_dbi": first},
                  {"label": "B2", "max_gain_dbi": second}],
    }, collect_errors=True)
    entries = validation_entries_for_codes(
        rf, validate_earth_fixed_request(rf, analysis_mode="coverage")
    )
    assert any(entry["code"] == "earth_fixed_beam_pattern_mismatch" for entry in entries) is expected


@pytest.mark.parametrize("label,shown", [("C1", "C1"), (5, "Cell-1")])
def test_typed_cell_coordinate_message_omits_cell_prefix(label, shown):
    rf = parse({
        "pointing_mode": "earth_fixed", "cells": [{**CELL, "label": label, "lat": "x"}],
    }, collect_errors=True)
    entries = validation_entries_for_codes(
        rf, validate_earth_fixed_request(rf, analysis_mode="coverage")
    )
    message = next(entry["message"] for entry in entries
                   if entry["code"] == "cell_coordinate_invalid")
    assert message.startswith(f"{shown}: lat must be a number in degrees"), message


def test_cli_earth_fixed_coverage_message_names_form_path():
    rf = parse({"pointing_mode": "earth_fixed", "cells": [CELL]}, collect_errors=True)
    entries = validation_entries_for_codes(
        rf, validate_earth_fixed_request(rf, analysis_mode="coverage", entry_point="ui_cli")
    )
    message = next(entry["message"] for entry in entries
                   if entry["code"] == "earth_fixed_analysis_mode_unsupported")
    assert message == (
        "Earth-fixed Coverage runs from the form in this release. "
        "The CLI runs Nadir and Earth-moving Coverage. Run this file from the form."
    )


def test_null_frequency_reuse_skips_dependent_cell_and_lattice_bounds():
    cell = {**CELL, "freq_group": 4}
    base = {"pointing_mode": "earth_fixed", "beam_mode": "multiple",
            "cells": [cell]}
    null_rf = parse({**base, "freq_reuse_factor": None}, collect_errors=True)
    null_entries = validation_entries_for_codes(
        null_rf, validate_earth_fixed_request(null_rf, analysis_mode="coverage")
    )
    assert not any(entry["code"] == "cell_freq_group_invalid"
                   for entry in null_entries)
    default_rf = parse(base, collect_errors=True)
    default_entries = validation_entries_for_codes(
        default_rf, validate_earth_fixed_request(default_rf, analysis_mode="coverage")
    )
    assert any(entry["code"] == "cell_freq_group_invalid"
               for entry in default_entries)

    lattice = {"centre_lat": 0, "centre_lon": 0,
               "cell_diameter_km": 50, "rows": 2, "columns": 2, "colours": 4}
    null_lattice = parse({**base, "freq_reuse_factor": None,
                          "cell_lattice": lattice}, collect_errors=True,
                         check_cell_lattice=True)
    assert "cell_lattice_colours_invalid" not in null_lattice["rf_param_errors"]
    default_lattice = parse({**base, "cell_lattice": lattice},
                            collect_errors=True, check_cell_lattice=True)
    assert "cell_lattice_colours_invalid" in default_lattice["rf_param_errors"]


def test_engine_ignores_stale_lattice_metadata_but_editor_checks_it():
    rf = {"pointing_mode": "earth_fixed", "cells": [CELL],
          "cell_lattice": {"rows": "4"}}
    assert parse(rf)["cell_lattice"] == {"rows": "4"}
    assert parse({**rf, "cell_lattice": "stale"})["cell_lattice"] == "stale"
    assert "cell_lattice_input_invalid" in parse(
        rf, collect_errors=True, check_cell_lattice=True
    )["rf_param_errors"]


def test_cell_range_precedes_dwell_and_pointing_precedes_dwell():
    parsed = parse(
        {"pointing_mode": "earth_fixed", "cells": [{**CELL, "lat": 95}],
         "dwell_s": 0}, collect_errors=True,
    )
    codes = validate_earth_fixed_request(parsed, analysis_mode="coverage")
    entries = validation_entries_for_codes(parsed, codes)
    assert [entry["code"] for entry in entries].index("cell_lat_out_of_range") < [
        entry["code"] for entry in entries
    ].index("dwell_s_invalid")


def test_normal_exception_codes_preserve_repeated_coordinates():
    with pytest.raises(RfParamParseError) as caught:
        parse({"pointing_mode": "earth_fixed", "cells": [{"lat": None, "lon": None}]})
    assert caught.value.codes.count("cell_coordinate_invalid") == 2
    assert len(caught.value.entries) == 2


def test_non_collect_mode_raises_the_same_typed_code():
    with pytest.raises(RfParamParseError) as caught:
        parse({"dwell_s": "0.002"})
    assert caught.value.codes == ["dwell_s_invalid"]


def test_import_classifies_parked_cell_rows_without_hiding_malformed_structure():
    run_only = (
        "cell_lat_out_of_range", "cell_label_duplicate", "cells_too_many",
        "dwell_s_invalid", "cell_lattice_input_invalid", "cells_required",
        "earth_fixed_targets_required", "shannon_attenuation_factor_invalid",
        "overhead_percent_invalid",
    )
    import_rows = (
        "earth_fixed_targets_and_cells", "cells_require_earth_fixed",
        "cell_not_object", "cell_coordinate_invalid", "cell_label_invalid",
        "cell_pol_b_requires_dual_pol", "earth_fixed_phased_array_unsupported",
    )
    assert all(EARTH_FIXED_VALIDATION_REGISTRY[code].get("run_only") for code in run_only)
    assert all(not EARTH_FIXED_VALIDATION_REGISTRY[code].get("run_only") for code in import_rows)


def test_cell_cap_does_not_hide_independent_malformed_row():
    rows = [dict(CELL, label=f"C{index}") for index in range(1, 1002)]
    rows[4] = None
    parsed = parse({"pointing_mode": "earth_fixed", "cells": rows}, collect_errors=True)
    entries = validation_entries_for_codes(
        parsed, validate_earth_fixed_request(parsed, analysis_mode="coverage")
    )
    assert any(entry["code"] == "cells_too_many" for entry in entries)
    assert any(entry["code"] == "cell_not_object" and entry["occurrence"]["cell_index"] == 5
               for entry in entries)


def test_earth_moving_oversized_raw_cells_keeps_mode_entry_and_count():
    rows = [dict(CELL, label=f"C{index}") for index in range(1, 1002)]
    parsed = parse({"pointing_mode": "earth_moving", "cells": rows}, collect_errors=True)
    entries = validation_entries_for_codes(
        parsed, validate_earth_fixed_request(parsed, analysis_mode="coverage")
    )
    mode = next(entry for entry in entries if entry["code"] == "cells_require_earth_fixed")
    assert "1001 cells" in mode["message"]
    assert any(entry["code"] == "cells_too_many" for entry in entries)


def test_malformed_target_still_counts_as_targets_not_empty_set():
    parsed = parse({"pointing_mode": "earth_fixed", "beam_mode": "single",
                    "targets": [{"label": "T1", "target_lat": "x", "target_lon": 0}]},
                   collect_errors=True)
    codes = validate_earth_fixed_request(parsed, analysis_mode="coverage")
    assert "target_lat_invalid" in codes
    assert "earth_fixed_targets_required" in codes
    assert "cells_required" not in codes


def test_duplicate_label_precedes_numbered_max_steer_range():
    parsed = parse(dict(pointing_mode="earth_fixed", beam_mode="multiple",
                        cells=[CELL, CELL], max_steer_deg=95), collect_errors=True)
    entries = validation_entries_for_codes(parsed, validate_earth_fixed_request(parsed, analysis_mode="coverage"))
    assert [e["code"] for e in entries] == ["cell_label_duplicate", "max_steer_deg_out_of_range"]
