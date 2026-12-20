"""Validation primitives shared by earth-fixed request boundaries."""

from __future__ import annotations

import math
import re
from decimal import Decimal


def resolve_pointing_mode(raw: dict) -> tuple[object, str | None, str | None]:
    """Resolve key presence before interpreting a stored pointing token."""
    if "pointing_mode" not in raw:
        return None, "nadir", None
    token = raw["pointing_mode"]
    if isinstance(token, str):
        normalized = token.strip().lower()
        if normalized in {"nadir", "earth_moving", "earth-moving"}:
            return token, "nadir", None
        if normalized in {"earth_fixed", "earth-fixed", "targeted"}:
            return token, "earth_fixed", None
        if normalized == "lattice_hold":
            return token, None, "pointing_mode_lattice_hold_unsupported"
    return token, None, "invalid_pointing_mode"


def earth_fixed_list_kind(rf_params: dict | None) -> str | None:
    """Classify the normalized Earth-fixed ground list.

    A list counts only when it is non-empty.  JSON ``null`` therefore behaves
    like an empty list.  Malformed non-list values are deliberately treated as
    empty here: the shared parser's typed row must refuse them before a caller
    branches on this discriminator.
    """
    rf = rf_params or {}
    if rf.get("pointing_mode") != "earth_fixed":
        return None
    targets = rf.get("targets")
    cells = rf.get("cells")
    has_targets = bool(
        max(
            rf.get("_raw_targets_count", 0),
            len(targets) if isinstance(targets, list) else 0,
        )
    )
    has_cells = bool(
        max(rf.get("_raw_cells_count", 0), len(cells) if isinstance(cells, list) else 0)
    )
    if has_targets and has_cells:
        return "both"
    if has_targets:
        return "targets"
    if has_cells:
        return "cells"
    return None


def earth_fixed_beams_mode(rf_params: dict | None) -> bool:
    """C-15's effective beam mode, independent of the selected ground list."""
    rf = rf_params or {}
    if rf.get("pointing_mode") != "earth_fixed":
        return False
    raw_mode = rf.get("beam_mode")
    mode = (
        raw_mode.strip().lower()
        if isinstance(raw_mode, str)
        else ("single" if raw_mode is None else raw_mode)
    )
    if mode == "multiple":
        return True
    return (
        mode == "single"
        and isinstance(rf.get("cells"), list)
        and bool(rf["cells"])
        and not (isinstance(rf.get("targets"), list) and rf["targets"])
    )


def _normalized_beam_mode(rf_params: dict) -> object:
    raw = rf_params.get("beam_mode")
    return raw.strip().lower() if isinstance(raw, str) else raw


def cells_run_cost_dwell_count(rf_params: dict | None) -> int:
    """N_dwell for the Coverage run-cost row (spec L5959, L6584-6600, MB-D64 (2)).

    The largest possible dwell count of a Cells run, per satellite and timestep:
    with a cycle, ceil(cells / beams) on the Multiple card and the number of
    cells on the Single card (one beam); without a cycle, 1. It counts every
    Cell of the run as parsed (from ``cells`` or ``cells_json``), reachable or
    not. The cycle is the parsed ``beam_hopping``, which already carries
    Shared's default (spec L11728); an invalid value counts as no cycle, as its
    own row refuses the request. A request that is not a Cells run gives 1.
    """
    rf = rf_params or {}
    if resolve_pointing_mode(rf)[1] != "earth_fixed":
        return 1
    cells = rf.get("cells")
    if not isinstance(cells, list) or not cells:
        return 1
    errors = rf.get("parser_errors") or ()
    if rf.get("beam_hopping") != "pre_scheduled" or "beam_hopping_invalid" in errors:
        return 1
    if _normalized_beam_mode(rf) != "multiple":
        return len(cells)
    beams = rf.get("beams")
    n_beams = len(beams) if isinstance(beams, list) else 0
    if n_beams < 1:
        return 1
    return -(-len(cells) // n_beams)


def occupied_cell_group_count(rf_params: dict | None) -> int:
    """Count frequency groups occupied by valid Cells for the PFD reference row.

    The parser keeps malformed Cell fields so validation can report every
    applicable entry.  They must not inflate the PFD group count or erase
    groups contributed by valid rows.
    """
    rf = rf_params or {}
    cells = rf.get("cells")
    if not isinstance(cells, list):
        return 0
    single_card = _normalized_beam_mode(rf) != "multiple"
    n_f = 1 if single_card else rf.get("freq_reuse_factor", 3)
    if n_f is None and not rf.get("_raw_freq_reuse_factor_present"):
        n_f = 3
    if (
        isinstance(n_f, bool)
        or not isinstance(n_f, (int, float))
        or not math.isfinite(n_f)
        or int(n_f) != n_f
        or not 1 <= n_f <= 8
    ):
        return 0
    groups: set[int] = set()
    for cell in cells:
        if not isinstance(cell, dict):
            continue
        if any(
            isinstance(cell.get(axis), bool)
            or not isinstance(cell.get(axis), (int, float))
            or not math.isfinite(cell[axis])
            or not low <= cell[axis] <= high
            for axis, low, high in (("lat", -90, 90), ("lon", -180, 180))
        ):
            continue
        group = 1 if single_card else cell.get("freq_group", 1)
        if (
            isinstance(group, bool)
            or not isinstance(group, (int, float))
            or not math.isfinite(group)
            or int(group) != group
            or not 1 <= group <= n_f
        ):
            continue
        groups.add(int(group))
    return len(groups)


def clutter_scoring_enabled(rf_params: dict | None) -> bool:
    """True when the versioned clutter model is switched on for this request.

    Clutter is configured by ``clutter_mode`` (rf_schema_version 1); the old
    ``clutter_enable`` flag is rejected by ``normalize_clutter_rf`` and must not
    be used to decide whether highest-C/N scoring needs a clutter source.
    """
    mode = (rf_params or {}).get("clutter_mode")
    return mode not in (None, "", "disabled")


def _validation_meta(field: str | None, category: str, message: str) -> dict:
    return {"field": field, "category": category, "message": message}


_VALIDATION_MESSAGES = {
    "invalid_pointing_mode": (
        "pointing_mode",
        "pointing_mode: expected earth_moving or earth_fixed (got <value>). Set pointing_mode to earth_moving or earth_fixed.",
    ),
    "pointing_mode_lattice_hold_unsupported": (
        "pointing_mode",
        "pointing_mode: lattice_hold is not in this release, use earth_moving or earth_fixed",
    ),
    "pointing_mode_invalid": (
        "pointing_mode",
        "Antenna pointing must be nadir or earth_fixed.",
    ),
    "invalid_assignment_rule": (
        "assignment_rule",
        "Assignment rule must be highest_elevation or highest_cn.",
    ),
    "assignment_rule_invalid": (
        "assignment_rule",
        "Assignment rule must be highest_elevation or highest_cn.",
    ),
    "max_steer_deg_invalid": (
        "max_steer_deg",
        "Max steering angle must be a finite number from 0 to 90 degrees.",
    ),
    "max_steer_deg_out_of_range": (
        "max_steer_deg",
        "Max steering angle must be from 0 to 90 degrees.",
    ),
    "min_elevation_deg_invalid": (
        "min_elevation_deg",
        "Minimum elevation angle must be a finite number from 0 to 90 degrees.",
    ),
    "min_elevation_deg_out_of_range": (
        "min_elevation_deg",
        "Minimum elevation angle must be from 0 to 90 degrees.",
    ),
    "min_el_deg_invalid": (
        "min_el_deg",
        "Minimum elevation angle must be a finite number from 0 to 90 degrees.",
    ),
    "min_el_deg_out_of_range": (
        "min_el_deg",
        "Minimum elevation angle must be from 0 to 90 degrees.",
    ),
    "targets_json_invalid": ("targets_json", "Targets JSON is malformed."),
    "invalid_targets_json": ("targets_json", "Targets JSON is malformed."),
    "targets_invalid": ("targets", "Targets must be a list."),
    "targets_not_list": ("targets", "Targets must be a list."),
    "targets_too_many": (
        "targets",
        "A run can have at most 1,000 Earth-Fixed targets.",
    ),
    "target_invalid": ("targets", "Each target must be an object."),
    "target_not_object": ("targets", "Each target must be an object."),
    "target_id_invalid": ("target_id", "Target ID must not be blank."),
    "target_id_blank": ("target_id", "Target ID must not be blank."),
    "target_id_duplicate": ("target_id", "Target IDs must be unique."),
    "target_coordinates_invalid": (
        "targets",
        "Target coordinates must be finite numbers.",
    ),
    "target_lat_invalid": ("target_lat", "Target latitude is invalid."),
    "target_lat_out_of_range": (
        "target_lat",
        "Target latitude must be from -90 to 90 degrees.",
    ),
    "target_lon_invalid": ("target_lon", "Target longitude is invalid."),
    "target_lon_out_of_range": (
        "target_lon",
        "Target longitude must be from -180 to 180 degrees.",
    ),
    "target_altitude_unsupported": (
        "target_alt_km",
        "Target altitude must be 0 km in Phase 1.",
    ),
    "conflicting_targets_sources": (
        "targets",
        "Targets JSON and targets list disagree.",
    ),
    "invalid_cells_json": ("cells", "Cells JSON is malformed."),
    "cells_not_list": (
        "cells",
        "cells: expected a list of cells (got <type>). Give cells as a list of objects with lat and lon.",
    ),
    "cells_too_many": (
        "cells",
        "cells: at most 1000 cells, got <count>. Remove cells until the list holds 1000 or fewer.",
    ),
    "cell_not_object": (
        "cells",
        "cell <n>: expected an object with lat and lon (got <type>). Give each cell as an object.",
    ),
    "cell_label_invalid": (
        "cells",
        "cell <n>: label must be text (got <type>). Set label to a text.",
    ),
    "cell_label_duplicate": (
        "cells",
        "cells: duplicate label <label>, and each cell needs its own label. Give each cell a different label.",
    ),
    "cell_coordinate_invalid": (
        "cells",
        "<label>: <field> must be a number in degrees (got <type>). Set <field> to a number.",
    ),
    "cell_lat_out_of_range": (
        "cells",
        "cell <label>: lat must be from -90 to 90 degrees (got <value>). Set lat to a value from -90 to 90.",
    ),
    "cell_lon_out_of_range": (
        "cells",
        "cell <label>: lon must be from -180 to 180 degrees (got <value>). Set lon to a value from -180 to 180.",
    ),
    "cell_freq_group_invalid": (
        "cells",
        "cell <label>: freq_group must be in [1, <Nf>] (got <value>). Set a group from 1 to <Nf>.",
    ),
    "cell_pol_invalid": (
        "cells",
        "cell <label>: pol must be A or B (got <value>). Set pol to A or B.",
    ),
    "cell_pol_b_requires_dual_pol": (
        "cells",
        "cell <label>: pol is B, but dual polarization is off. Set pol to A.",
    ),
    "conflicting_cells_sources": (
        "cells",
        "Cells JSON and cells list disagree.",
    ),
    "cell_lattice_not_object": (
        "cell_lattice",
        "Cell lattice settings must be an object.",
    ),
    "cell_lattice_centre_lat_out_of_range": (
        "cell_lattice",
        "cell_lattice: the centre latitude must be within 80 degrees of the equator (got <value>). Set centre_lat to a value from -80 to 80.",
    ),
    "cell_lattice_row_out_of_range": (
        "cell_lattice",
        "cell_lattice: the outer row lies at latitude <lat> degrees, and each row must lie within 90 degrees of the equator. Use fewer rows or a smaller cell diameter.",
    ),
    "cell_lattice_too_many": (
        "cell_lattice",
        "cell_lattice: <rows> rows x <columns> columns give <count> cells, and the limit is 1000 cells. Use fewer rows or columns.",
    ),
    "cell_lattice_input_invalid": (
        "cell_lattice",
        "cell_lattice: <field> must be <range> (got <value>). Set <field> to <range>.",
    ),
    "cell_lattice_colours_invalid": (
        "cell_lattice",
        "cell_lattice.colours: the generator accepts 1, 3, or 4 colours, at most <Nf>, or 4 colours with 2 groups and dual polarization (got <value>). Set colours to one of these values.",
    ),
    "dwell_s_invalid": (
        "dwell_s",
        "dwell_s must be a finite number of seconds above 0 and at most 86400 (got <value>). Set a dwell time above 0 s and at most 86400 s.",
    ),
    "earth_fixed_targets_and_cells": (
        "cells",
        "pointing_mode: earth_fixed takes one list, and this project has <targets> targets and <cells> cells. On the Single beam card, clear the targets (Select all, then Delete selected, in the target table) or the cells (Clear Cells).",
    ),
    "earth_fixed_multiple_requires_cells": (
        "pointing_mode",
        "pointing_mode: Earth-fixed beams on the Multiple beams card use cells, and this project has <targets> targets and no cells. Targets run on the Single beam card only. Select the Single beam card.",
    ),
    "earth_fixed_beam_colour_not_used": (
        "beams",
        "beam <n> (<label>): freq_group and pol are not used in Earth-fixed mode, because each beam takes the colour of its cell. Remove them.",
    ),
    "earth_fixed_beam_bandwidth_not_used": (
        "beams",
        "beam <n> (<label>): bandwidth_hz is not used in Earth-fixed mode, because all beams use one bandwidth, bandwidth_mhz. Remove it.",
    ),
    "pfd_ref_bw_above_beam_bandwidth": (
        "bandwidth_mhz",
        "beam <n> (<label>): bandwidth <Bb> Hz is below the PFD reference bandwidth <value> Hz. Set bandwidth_mhz to at least <mhz> MHz.",
    ),
    "earth_fixed_beam_pattern_mismatch": (
        "beams",
        "beam <n> (<label>): in Earth-fixed beams mode each beam needs the pattern, max_gain_dbi and scan_state_deg of beam 1 in this release. Beam <n> differs in <field>. Give each beam the values of beam 1.",
    ),
    "cells_require_earth_fixed": (
        "pointing_mode",
        "pointing_mode: earth_moving needs an empty cell set, got <count> cells. Clear the cells to use earth_moving.",
    ),
    "cells_pointing_mode_missing": (
        "pointing_mode",
        "pointing_mode: a request with cells needs pointing_mode earth_fixed, and this request has no pointing_mode. Set pointing_mode to earth_fixed.",
    ),
    "cells_required": (
        "cells",
        "cells: the <mode> mode needs at least one cell, and the cell list is empty. Add a cell to the list.",
    ),
    "cells_point_analysis_unsupported": (
        "analysis_mode",
        "Point Analysis with cells is not available in this release. Cells run in Coverage. Clear the cells, or run Coverage.",
    ),
    "cells_coverage_worker_unavailable": (
        "cells",
        "Cells Coverage is unavailable until the Radio cells worker is installed.",
    ),
    "request_body_invalid_json": (
        "body",
        "The request body must be a JSON object.",
    ),
    "earth_fixed_footprint_unsupported": (
        "analysis_mode",
        "Earth-fixed pointing is not supported for this analysis_mode, which takes earth_moving pointing only. Set pointing_mode to earth_moving.",
    ),
    "assignment_rule_cells_highest_elevation_only": (
        "assignment_rule",
        "assignment_rule: expected highest_elevation with cells (got <value>). Set assignment_rule to highest_elevation.",
    ),
    "beam_hopping_invalid": (
        "beam_hopping",
        "beam_hopping: expected off or pre_scheduled (got <value>). Set beam_hopping to off or pre_scheduled.",
    ),
    "illumination_pattern_invalid": (
        "illumination_pattern",
        "illumination_pattern: expected consecutive or interleaved (got <value>). Set illumination_pattern to consecutive or interleaved.",
    ),
    "rx_pattern_invalid": (
        "rx_pattern",
        "rx_pattern: expected isotropic (got <value>). Set rx_pattern to isotropic.",
    ),
    "rx_pattern_s465_unsupported": (
        "rx_pattern",
        "rx_pattern: this release uses an isotropic receive antenna, and s465 is not available. Remove rx_pattern or set it to isotropic.",
    ),
    "targets_required": (
        "targets",
        "Earth-fixed pointing requires at least one target.",
    ),
    "earth_fixed_targets_required": (
        "targets",
        "Earth-fixed pointing requires at least one target.",
    ),
    "earth_fixed_analysis_mode_unsupported": (
        "analysis_mode",
        "Earth-fixed Coverage runs from the form in this release. The CLI runs Nadir and Earth-moving Coverage. Run this file from the form.",
    ),
    "earth_fixed_phased_array_unsupported": (
        "antenna_model",
        "Earth-fixed pointing is not supported with phased_array.",
    ),
    "debug_target_reachability_not_public": (
        "debug_target_reachability",
        "Target reachability diagnostics are not public.",
    ),
    "invalid_modulation": (
        "modulation",
        "Modulation must be one of BPSK, QPSK, OQPSK, 8PSK, 16QAM, 64QAM or 256QAM.",
    ),
    "mcs_selection_invalid": (
        "mcs_selection",
        "mcs_selection must be fixed or auto (lower case).",
    ),
    "digital_link_not_v1_key": (
        "digital_link",
        "digital_link is not valid for RF Schema Version 1.",
    ),
    "mcs_selection_not_v1_key": (
        "mcs_selection",
        "mcs_selection is not valid for RF Schema Version 1.",
    ),
    "shannon_attenuation_factor_not_v1_key": (
        "shannon_attenuation_factor",
        "shannon_attenuation_factor is not valid for RF Schema Version 1.",
    ),
    "overhead_percent_not_v1_key": (
        "overhead_percent",
        "overhead_percent is not valid for RF Schema Version 1.",
    ),
    "shannon_attenuation_factor_invalid": (
        "shannon_attenuation_factor",
        "Shannon attenuation factor must be a finite number in (0, 1].",
    ),
    "overhead_percent_invalid": (
        "overhead_percent",
        "Overhead must be a finite percentage where 0 <= OH < 50.",
    ),
    "data_rate_bps_not_v2_key": (
        "data_rate_bps",
        "data_rate_bps is not valid for RF Schema Version 2.",
    ),
    "rf_schema_version_invalid": ("rf_schema_version", "RF schema version is invalid."),
    "rf_schema_version_not_v2": (
        "rf_schema_version",
        "Saved RF configuration must use Schema Version 2.",
    ),
    "code_rate_invalid": (
        "code_rate",
        "Code rate must be one of 1/4, 1/3, 2/5, 1/2, 3/5, 2/3, 3/4, 4/5, 5/6, 8/9, 9/10 or 1.",
    ),
    "bandwidth_mhz_invalid": (
        "bandwidth_mhz",
        "Bandwidth must be a positive finite number.",
    ),
    "bandwidth_hz_invalid": (
        "bandwidth_hz",
        "Bandwidth must be a positive finite number.",
    ),
    "pfd_limit_band_invalid": (
        "pfd_limit_band",
        "PFD limit band is not a supported preset or custom.",
    ),
    "pfd_ref_bw_hz_invalid": (
        "pfd_ref_bw_hz",
        "PFD reference bandwidth must be a number.",
    ),
    "pfd_ref_bw_hz_out_of_range": (
        "pfd_ref_bw_hz",
        "PFD reference bandwidth must be a finite number greater than 0.",
    ),
    "pfd_custom_limit_invalid": (
        "pfd_limit_band",
        "A custom PFD limit needs numeric L0 and L25 values.",
    ),
    "pfd_custom_limit_out_of_range": (
        "pfd_limit_band",
        "Custom PFD limits L0 and L25 must be from -200 to 0 dBW/m^2.",
    ),
    "coverage_rf_null": ("rf", "Coverage RF configuration must be an object."),
    "coverage_rf_not_object": ("rf", "Coverage RF configuration must be an object."),
    "multibeam_rf_not_object": ("rf", "Multibeam RF configuration must be an object."),
    "multibeam_top_level_min_elevation_with_rf": (
        "min_elevation_deg",
        "Send the multibeam mask as top-level min_el_deg or inside rf, not as a top-level min_elevation_deg next to rf.",
    ),
    "coverage_top_level_pointing_alias": (
        "rf",
        "Coverage earth-fixed pointing fields must be nested under rf.",
    ),
    "coverage_result_id_invalid": (
        "coverage_result_id",
        "Coverage result ID is invalid.",
    ),
    "configured_satellite_manifest_invalid": (
        "configured_satellite_manifest",
        "Configured satellite manifest is invalid.",
    ),
    "client_sat_id_invalid": ("client_sat_id", "Client satellite identity is invalid."),
    "scalar_ground_lat_missing": (
        "ground_lat",
        "Scalar point ground latitude is required.",
    ),
    "scalar_ground_lon_missing": (
        "ground_lon",
        "Scalar point ground longitude is required.",
    ),
    "scalar_ground_lat_invalid": (
        "ground_lat",
        "Scalar point ground latitude is invalid.",
    ),
    "scalar_ground_lon_invalid": (
        "ground_lon",
        "Scalar point ground longitude is invalid.",
    ),
    "scalar_ground_lat_out_of_range": (
        "ground_lat",
        "Scalar point ground latitude is out of range.",
    ),
    "scalar_ground_lon_out_of_range": (
        "ground_lon",
        "Scalar point ground longitude is out of range.",
    ),
    "point_satellite_identity_invalid": (
        "satellites",
        "Point Analysis satellites need stable unique IDs.",
    ),
    "point_satellites_not_list": ("satellites", "Satellites must be a list."),
    "point_satellite_not_object": ("satellites", "Each satellite must be an object."),
    "point_request_not_object": ("body", "The request body must be a JSON object."),
    "point_satellite_position_conflict": (
        "satellites",
        "A satellite's lat/lon and sat_lat/sat_lon disagree.",
    ),
    "point_satellite_value_invalid": (
        "satellites",
        "A satellite's lat, lon, alt_km and vel_x/vel_y/vel_z must be finite numbers.",
    ),
    "point_rf_params_not_object": ("rf_params", "rf_params must be a JSON object."),
    "point_handover_context_invalid": (
        "handover_context_by_sat_id",
        "handover_context_by_sat_id must be an object whose entries are objects.",
    ),
    "rf_log_satellites_required": (
        "satellites",
        "RF log needs a non-empty list of satellites.",
    ),
    "rf_log_positions_not_list": (
        "satellites.positions",
        "Each RF-log satellite positions value must be an array.",
    ),
    "point_observer_required": (
        "ground_lat_deg",
        "Observer ground_lat_deg and ground_lon_deg are required.",
    ),
    "point_ground_lat_deg_invalid": (
        "ground_lat_deg",
        "Observer ground_lat_deg must be a finite number.",
    ),
    "point_ground_lon_deg_invalid": (
        "ground_lon_deg",
        "Observer ground_lon_deg must be a finite number.",
    ),
    "point_ground_lat_deg_out_of_range": (
        "ground_lat_deg",
        "Observer ground_lat_deg must be from -90 to 90 degrees.",
    ),
    "point_ground_lon_deg_out_of_range": (
        "ground_lon_deg",
        "Observer ground_lon_deg must be from -180 to 180 degrees.",
    ),
    "point_time_collision": (
        "timestamp",
        "Point Analysis snapshots conflict at the same millisecond.",
    ),
    "coverage_time_required": ("coverage_time", "Coverage time is required."),
    "coverage_time_invalid": ("coverage_time", "Coverage time is invalid."),
    "highest_cn_atmosphere_unavailable": (
        "atmospheric_mode",
        "Atmospheric scoring is unavailable for highest C/N.",
    ),
    "highest_cn_clutter_unavailable": (
        "clutter_mode",
        "Clutter scoring is unavailable for highest C/N.",
    ),
    "highest_cn_adapter_error": (
        "assignment_rule",
        "Highest C/N scoring adapter failed.",
    ),
    "highest_cn_probe_unavailable": (
        "assignment_rule",
        "Highest C/N scoring probe is unavailable.",
    ),
    "highest_cn_runtime_loss_unavailable": (
        "assignment_rule",
        "A runtime loss source failed during highest C/N scoring.",
    ),
    "conflicting_coverage_assignment_chunk": (
        "coverage.assignment_table",
        "Stored Coverage chunks disagree for the same time and satellite.",
    ),
    "coverage_propagation_failed": (
        "satellites",
        "A configured satellite could not be propagated for this run.",
    ),
    "trajectory_time_collision": (
        "timestamp",
        "Trajectory samples conflict at the same millisecond.",
    ),
    "trajectory_sample_invalid": (
        "sample",
        "A trajectory sample has an invalid position or timestamp.",
    ),
}

# RF parser errors are reported through the request-validation envelope by
# every engine route.  Keep the registry field-specific for the RF inputs that
# otherwise use legacy defaults or clamping.
for _rf_field in (
    "frequency_ghz",
    "frequency",
    "freq_hz",
    "frequency_hz",
    "eirp",
    "eirp_dbw",
    "tx_power",
    "tx_gain",
    "tx_power_dbw",
    "tx_gain_dbi",
    "rx_gain_dbi",
    "rx_gain",
    "beamwidth_deg",
    "beamwidth",
    "aperture_radius_wl",
    "aperture_radius_m",
    "system_noise_temp_k",
    "bandwidth_mhz",
    "bandwidth_hz",
    "max_gain_dbi",
    "ln_db",
    "ellipticity_ratio",
    "spacing_wl",
    "element_exponent",
    "num_elements_x",
    "num_elements_y",
    "availability_percent",
    "additional_losses_db",
    "polarization_loss_db",
    "min_elevation_deg",
    "min_el_deg",
):
    _VALIDATION_MESSAGES.setdefault(
        f"{_rf_field}_invalid", (_rf_field, f"{_rf_field} must be a finite number.")
    )
EARTH_FIXED_VALIDATION_REGISTRY = {
    code: _validation_meta(
        field,
        "runtime"
        if code
        in {
            "trajectory_time_collision",
            "trajectory_sample_invalid",
            "point_time_collision",
            "coverage_propagation_failed",
            "highest_cn_runtime_loss_unavailable",
        }
        else "request",
        message,
    )
    for code, (field, message) in _VALIDATION_MESSAGES.items()
}
EARTH_FIXED_VALIDATION_REGISTRY["conflicting_coverage_assignment_chunk"]["category"] = (
    "cache_replay"
)
EARTH_FIXED_VALIDATION_REGISTRY["earth_fixed_footprint_unsupported"]["run_only"] = True
EARTH_FIXED_VALIDATION_REGISTRY["earth_fixed_beam_pattern_mismatch"]["run_only"] = True
# These rows describe a Run or CLI evaluation. Import and the shared Open/Save
# gate retain malformed structure checks, but do not evaluate parked Cells or
# editor-only lattice settings. The GUI Load subset is enforced by the UI.
for _run_only_code in (
    "cell_label_duplicate",
    "cell_lat_out_of_range",
    "cell_lon_out_of_range",
    "cells_too_many",
    "cell_freq_group_invalid",
    "cell_pol_invalid",
    "cell_lattice_centre_lat_out_of_range",
    "cell_lattice_row_out_of_range",
    "cell_lattice_too_many",
    "cell_lattice_input_invalid",
    "cell_lattice_colours_invalid",
    "invalid_pointing_mode",
    "pointing_mode_lattice_hold_unsupported",
    "cells_pointing_mode_missing",
    "rx_pattern_invalid",
    "pfd_ref_bw_above_beam_bandwidth",
    "beam_hopping_invalid",
    "illumination_pattern_invalid",
    "dwell_s_invalid",
    "earth_fixed_multiple_requires_cells",
    "rx_pattern_s465_unsupported",
    "assignment_rule_cells_highest_elevation_only",
    "cells_required",
    "earth_fixed_targets_required",
    "cells_point_analysis_unsupported",
    "earth_fixed_analysis_mode_unsupported",
    "shannon_attenuation_factor_invalid",
    "overhead_percent_invalid",
):
    EARTH_FIXED_VALIDATION_REGISTRY[_run_only_code]["run_only"] = True

# The spec's table order for B1 rows. Codes without a row retain parser order
# ahead of these; existing Part I producers keep their own ordered list.
_B1_TABLE_ORDER = {
    "pfd_ref_bw_above_beam_bandwidth": 5913,
    "invalid_pointing_mode": 5921,
    "pointing_mode_lattice_hold_unsupported": 5923,
    "earth_fixed_phased_array_unsupported": 5927,
    "earth_fixed_targets_and_cells": 5931,
    "earth_fixed_multiple_requires_cells": 5933,
    "assignment_rule_cells_highest_elevation_only": 5935,
    "cells_required": 5939,
    "earth_fixed_targets_required": 5939,
    "cells_require_earth_fixed": 5941,
    "cells_pointing_mode_missing": 5943,
    "earth_fixed_footprint_unsupported": 5945,
    "cells_point_analysis_unsupported": 5947,
    "earth_fixed_analysis_mode_unsupported": 5949,
    "invalid_cells_json": 5951,
    "conflicting_cells_sources": 5951,
    "cells_not_list": 5951,
    "cell_not_object": 5953,
    "cell_coordinate_invalid": 5955,
    "cells_too_many": 5957,
    "cell_lattice_centre_lat_out_of_range": 5965,
    "cell_lattice_row_out_of_range": 5966,
    "cell_lattice_too_many": 5967,
    "cell_lattice_input_invalid": 5968,
    "cell_lattice_colours_invalid": 5988,
    "cell_lat_out_of_range": 5970,
    "cell_lon_out_of_range": 5970,
    "cell_label_duplicate": 5891,
    "cell_label_invalid": 5891,
    "tx_power_dbw_invalid": 5901,
    "max_steer_deg_invalid": 5907,
    "max_steer_deg_out_of_range": 5907,
    "cell_freq_group_invalid": 5986,
    "cell_pol_invalid": 5986,
    "cell_pol_b_requires_dual_pol": 5986,
    "earth_fixed_beam_colour_not_used": 5990,
    "earth_fixed_beam_bandwidth_not_used": 5990,
    "earth_fixed_beam_pattern_mismatch": 5992,
    "rx_pattern_invalid": 5994,
    "rx_pattern_s465_unsupported": 5996,
    "beam_hopping_invalid": 5998,
    "illumination_pattern_invalid": 6000,
    "dwell_s_invalid": 6004,
    "shannon_attenuation_factor_invalid": 6002,
    "overhead_percent_invalid": 6002,
}
EARTH_FIXED_VALIDATION_MESSAGES = {
    code: meta["message"] for code, meta in EARTH_FIXED_VALIDATION_REGISTRY.items()
}
EARTH_FIXED_VALIDATION_FIELDS = {
    code: meta["field"] for code, meta in EARTH_FIXED_VALIDATION_REGISTRY.items()
}


def dedupe_preserving_order(codes):
    return list(dict.fromkeys(code for code in codes if code))


def _json_type_name(value, *, present: bool = True) -> str:
    if not present:
        return "absent"
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, (int, float)):
        try:
            if not math.isfinite(float(value)):
                return "non-finite number"
        except OverflowError:
            return "non-finite number"
        return "number"
    return type(value).__name__


def _display_value(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    try:
        return str(value)
    except ValueError:
        return "integer too large to display"


def _display_count(value) -> str:
    shown = _display_value(value)
    return shown if len(shown) <= 32 else f"{shown[:32]}…"


def _render_validation_message(template: str, context: dict) -> str:
    occurrence = context.get("occurrence", {})
    replacements = {
        "label": context.get("label", f"Cell-{occurrence.get('cell_index', 1)}"),
        "field": context.get("field_name", occurrence.get("key", "value")),
        "type": context.get(
            "json_type",
            _json_type_name(
                context.get("value"),
                present=context.get("value_present", True),
            ),
        ),
        "value": _display_value(context.get("value")),
        "Nf": context.get("n_f", "?"),
        "count": _display_count(context.get("count", context.get("value", "?"))),
        "n": occurrence.get("cell_index", context.get("n", "?")),
        "rows": _display_count(context.get("rows", "?")),
        "columns": _display_count(context.get("columns", "?")),
        "lat": context.get("lat", "?"),
        "range": context.get("range", "the accepted range"),
        "mode": context.get("mode", "earth_fixed"),
        "targets": context.get("targets", "?"),
        "cells": context.get("cells", "?"),
        "Bb": context.get("bb_hz", "?"),
        "mhz": context.get("mhz", "?"),
    }
    # Substitute against the original template in one pass: a label such as
    # "C<type>" must remain literal after it replaces <label>.
    return re.sub(
        r"<([A-Za-z]+)>",
        lambda match: str(replacements.get(match.group(1), match.group(0))),
        template,
    )


def validation_error_detail(code: str, context: dict | None = None) -> dict:
    meta = EARTH_FIXED_VALIDATION_REGISTRY.get(code, {})
    template = meta.get("message", "Validation failed.")
    return {
        "code": code,
        "message": _render_validation_message(template, context or {}),
        "field": meta.get("field"),
        "category": meta.get("category", "internal"),
    }


def request_validation_error_envelope(codes: list[str | dict]) -> dict:
    errors = []
    seen = set()
    for item in codes:
        if isinstance(item, dict):
            code = item.get("code")
            occurrence = item.get("occurrence", {})
            marker = (code, tuple(sorted(occurrence.items())))
            if not code or marker in seen:
                continue
            seen.add(marker)
            # Callers may supply a fully rendered entry from
            # validation_entries_for_codes(). Rendering it again would lose
            # the original label/value context and insert defaults instead.
            if isinstance(item.get("message"), str):
                detail = {
                    "code": code,
                    "message": item["message"],
                    "field": item.get("field"),
                    "category": item.get("category"),
                }
            else:
                detail = validation_error_detail(code, item)
            if occurrence:
                detail["occurrence"] = occurrence
            errors.append(detail)
            continue
        marker = (item, ())
        if not item or marker in seen:
            continue
        seen.add(marker)
        errors.append(validation_error_detail(item))
    return {
        "error": "request_validation_failed",
        "errors": errors,
    }


def validation_entries_for_codes(rf_params: dict, codes: list[str]) -> list[dict]:
    """Build the ordered B1 refusal entries without changing legacy code APIs."""
    candidates = (
        validate_b1_cell_entries(rf_params)
        + validate_b1_beam_entries(rf_params)
        + validate_b1_pfd_reference_entries(rf_params)
    )
    by_code: dict[str, list[dict]] = {}
    for entry in candidates:
        by_code.setdefault(entry["code"], []).append(entry)
    ordered: list[tuple[int, int, dict]] = []
    ordinal = 0
    for code in dict.fromkeys(codes):
        contexts = by_code.get(code) or [{}]
        for context in contexts:
            if code == "earth_fixed_targets_and_cells" and not context:
                context = {
                    "targets": rf_params.get(
                        "_raw_targets_count", len(rf_params.get("targets") or [])
                    ),
                    "cells": rf_params.get(
                        "_raw_cells_count", len(rf_params.get("cells") or [])
                    ),
                }
            elif code == "earth_fixed_multiple_requires_cells" and not context:
                context = {
                    "targets": rf_params.get(
                        "_raw_targets_count", len(rf_params.get("targets") or [])
                    )
                }
            elif code == "cells_required" and not context:
                context = {"mode": rf_params.get("pointing_mode", "nadir")}
            if code == "cells_require_earth_fixed":
                context = {
                    **context,
                    "count": rf_params.get(
                        "_raw_cells_count", len(rf_params.get("cells") or [])
                    ),
                    "mode": rf_params.get("pointing_mode", "nadir"),
                }
            detail = validation_error_detail(code, context)
            occurrence = context.get("occurrence")
            if occurrence:
                detail["occurrence"] = occurrence
            row_order = _B1_TABLE_ORDER.get(code, 0)
            if (
                code == "tx_power_dbw_invalid"
                and _normalized_beam_mode(rf_params) != "multiple"
            ):
                row_order = 0  # Single keeps the pre-B1 refusal order.
            ordered.append((row_order, ordinal, detail))
            ordinal += 1
    ordered.sort(key=lambda item: (item[0], item[1]))
    seen: set[tuple] = set()
    result: list[dict] = []
    for _, _, detail in ordered:
        marker = (
            detail["code"],
            tuple(sorted(detail.get("occurrence", {}).items())),
        )
        if marker not in seen:
            seen.add(marker)
            result.append(detail)
    return result


class EarthFixedValidationError(ValueError):
    """Stable validation error for direct/in-process earth-fixed callers."""

    def __init__(self, codes: list[str | dict] | tuple[str | dict, ...]):
        items = list(codes)
        if any(isinstance(item, dict) for item in items):
            self.entries = [item for item in items if isinstance(item, dict)]
            represented = [entry["code"] for entry in self.entries]
            represented_set = set(represented)
            self.codes = represented + [
                item
                for item in dict.fromkeys(
                    item for item in items if isinstance(item, str)
                )
                if item not in represented_set
            ]
        else:
            self.entries = []
            self.codes = list(dict.fromkeys(items))
        super().__init__(", ".join(self.codes))


class EarthFixedRuntimeError(RuntimeError):
    """A typed runtime availability failure during earth-fixed scoring."""

    def __init__(
        self,
        code: str,
        detail: str | None = None,
        *,
        message: str | None = None,
        field: str | None = None,
    ):
        self.code = code
        self.field = field
        self.detail = detail or message or code
        super().__init__(self.detail)


def earth_fixed_runtime_error_envelope(exc: EarthFixedRuntimeError) -> dict:
    meta = EARTH_FIXED_VALIDATION_REGISTRY.get(exc.code, {})
    return {
        "error": "earth_fixed_runtime_failed",
        "errors": [
            {
                "code": exc.code,
                "message": str(exc)
                if str(exc) != exc.code
                else meta.get("message", "Run failed."),
                "field": exc.field if exc.field is not None else meta.get("field"),
                "category": meta.get("category", "runtime"),
            }
        ],
    }


# Prepared states that prove there is no candidate-target scoring work, so a
# probe-dependent loss source has nothing to probe (plan §4.5/§6.4). Coverage has
# no observer; Point (RF-log and live/bulk) classifies against the observer's
# visibility mask.
_NO_PROBE_STATUSES_BY_ENTRY_POINT = {
    "coverage": frozenset({"empty_satellites", "visible_no_reachable_target"}),
    "live_point_bulk": frozenset(
        {"no_visible_snapshot", "visible_no_reachable_target"}
    ),
    "rf_log": frozenset({"no_visible_snapshot", "visible_no_reachable_target"}),
}

_MALFORMED_CELL_CODES = frozenset(
    {
        "invalid_cells_json",
        "cells_not_list",
        "cells_too_many",
        "cell_not_object",
        "cell_label_invalid",
        "cell_label_duplicate",
        "cell_coordinate_invalid",
        "conflicting_cells_sources",
    }
)


def validate_b1_beam_entries(rf_params: dict) -> list[dict]:
    """Return one colour and one bandwidth entry per forbidden beam row."""
    if not (
        rf_params.get("pointing_mode") == "earth_fixed"
        and _normalized_beam_mode(rf_params) == "multiple"
    ):
        return []
    beams = rf_params.get("beams")
    if not isinstance(beams, list):
        return []
    entries = []
    for index, beam in enumerate(beams, 1):
        if not isinstance(beam, dict):
            continue
        context = {
            "occurrence": {"beam_index": index},
            "label": beam.get("label", f"Beam-{index}"),
            "n": index,
        }
        if "freq_group" in beam or "pol" in beam:
            entries.append({"code": "earth_fixed_beam_colour_not_used", **context})
        if "bandwidth_hz" in beam:
            entries.append({"code": "earth_fixed_beam_bandwidth_not_used", **context})
        if index > 1 and isinstance(beams[0], dict):
            field = compare_b1_beam_pattern(beams[0], beam, rf_params)
            if field is not None:
                entries.append(
                    {
                        "code": "earth_fixed_beam_pattern_mismatch",
                        **context,
                        "field_name": field,
                    }
                )
    return entries


def _plain_decimal(value) -> str:
    """A plain decimal with no exponent and no trailing zeros (Table 17 notes)."""
    text = format(Decimal(str(value)).normalize(), "f")
    return text


def largest_pfd_reference_bandwidth_hz(rf_params: dict) -> float | None:
    """The run's largest PFD reference bandwidth (spec Section 11.2).

    A preset takes the largest reference bandwidth of its checks, not
    pfd_ref_bw_hz, which holds the first check's (4 kHz for C-6825-7075-FSS).
    The custom band and a run with no mask take pfd_ref_bw_hz, 1 MHz by default.
    """
    from astra_shared.param_parsing import PFD_LIMIT_PRESETS

    band = rf_params.get("pfd_limit_band")
    if band in PFD_LIMIT_PRESETS:
        preset = PFD_LIMIT_PRESETS[band]
        widths = [check.get("ref_bw_hz") for check in preset.get("conjunctive", [preset])]
    else:
        widths = [rf_params.get("pfd_ref_bw_hz", 1e6)]
    numbers = [
        float(width)
        for width in widths
        if isinstance(width, (int, float))
        and not isinstance(width, bool)
        and math.isfinite(width)
        and width > 0
    ]
    return max(numbers) if numbers else None


def validate_b1_pfd_reference_entries(rf_params: dict) -> list[dict]:
    """MB-D68 (L5913): one entry per beam below the run's PFD reference bandwidth.

    In Earth-fixed beams mode on the Multiple beams card, a beam takes the group
    of its cell, so the distinct freq_group values of the cells count. With two
    or more groups and compute_pfd true, one group's value referred to a wider
    window under-reports the flux, so the run is refused before it starts. All
    beams use one bandwidth here, bandwidth_mhz, so the action names that key.
    """
    if not (
        rf_params.get("pointing_mode") == "earth_fixed"
        and _normalized_beam_mode(rf_params) == "multiple"
        and rf_params.get("compute_pfd") is True
    ):
        return []
    cells = rf_params.get("cells")
    beams = rf_params.get("beams")
    if not isinstance(cells, list) or not isinstance(beams, list):
        return []
    if occupied_cell_group_count(rf_params) < 2:
        return []
    reference = largest_pfd_reference_bandwidth_hz(rf_params)
    bandwidth = rf_params.get("bandwidth_hz")
    if (
        reference is None
        or not isinstance(bandwidth, (int, float))
        or isinstance(bandwidth, bool)
        or not math.isfinite(bandwidth)
        or not bandwidth < reference
    ):
        return []
    shown = {
        "value": _plain_decimal(reference),
        "bb_hz": _plain_decimal(bandwidth),
        "mhz": _plain_decimal(Decimal(str(reference)) / Decimal(1_000_000)),
    }
    return [
        {
            "code": "pfd_ref_bw_above_beam_bandwidth",
            "occurrence": {"beam_index": index},
            "label": beam.get("label", f"Beam-{index}") if isinstance(beam, dict) else f"Beam-{index}",
            "n": index,
            **shown,
        }
        for index, beam in enumerate(beams, 1)
    ]


def _comparable_beam_number(value: object, lower: str, upper: str) -> Decimal | None:
    """Use submitted decimal spellings and leave invalid values to their own row."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (ValueError, OverflowError):
        return None
    return (
        number
        if number.is_finite() and Decimal(lower) <= number <= Decimal(upper)
        else None
    )


def _resolved_beam_gain(beam: dict, rf_params: dict) -> Decimal | None:
    peak = beam.get("pattern_peak_gain_dbi")
    if peak is not None:
        comparable_peak = _comparable_beam_number(peak, "-1000", "100")
        if comparable_peak is not None:
            return comparable_peak
    minimum = "10" if rf_params.get("antenna_model") == "itu_s672" else "-10"
    return _comparable_beam_number(
        beam.get("max_gain_dbi", rf_params.get("max_gain_dbi")), minimum, "60"
    )


def _comparable_pattern_table(beam: dict):
    table = beam.get("pattern_table")
    if table is None:
        return None
    if not isinstance(table, dict):
        return Ellipsis  # The table's own validation row handles this value.
    return {
        key: value
        for key, value in table.items()
        if key in {"psi_deg", "phi_deg", "gain_dbi"}
    }


def compare_b1_beam_pattern(first: dict, beam: dict, rf_params: dict) -> str | None:
    """Name the first eligible R1 difference from the resolved beam-1 pattern."""
    if "pattern_table" in first or "pattern_table" in beam:
        first_table = _comparable_pattern_table(first)
        table = _comparable_pattern_table(beam)
        if Ellipsis not in (first_table, table) and first_table != table:
            return "pattern"

    first_gain = _resolved_beam_gain(first, rf_params)
    gain = _resolved_beam_gain(beam, rf_params)
    if first_gain is not None and gain is not None:
        if abs(first_gain - gain) > Decimal("0.01"):
            return "max_gain_dbi"

    first_scan = _comparable_beam_number(first.get("scan_state_deg", 0), "0", "90")
    scan = _comparable_beam_number(beam.get("scan_state_deg", 0), "0", "90")
    if first_scan is not None and scan is not None and first_scan != scan:
        return "scan_state_deg"
    return None


def validate_b1_cell_entries(rf_params: dict) -> list[dict]:
    """Return occurrence-aware B1 cell-row failures.

    The legacy validator still returns stable codes.  B1 callers that render a
    refusal use these entries so two cells (or two keys of one cell) survive to
    the typed envelope instead of being collapsed by code-level deduplication.
    """
    entries = list(rf_params.get("rf_param_error_entries", []))
    cells = rf_params.get("cells")
    if not isinstance(cells, list):
        return entries

    multiple_card = _normalized_beam_mode(rf_params) == "multiple"
    n_f = rf_params.get("freq_reuse_factor")
    if n_f is None and not rf_params.get("_raw_freq_reuse_factor_present"):
        n_f = 3
    n_f_valid = (
        isinstance(n_f, (int, float))
        and not isinstance(n_f, bool)
        and 1 <= n_f <= 8
        and int(n_f) == n_f
    )

    source_indices = rf_params.get("_cell_source_indices", [])
    for position, cell in enumerate(cells, start=1):
        if not isinstance(cell, dict):
            continue
        index = (
            source_indices[position - 1]
            if position <= len(source_indices)
            else position
        )
        label = cell.get("label", f"Cell-{index}")
        lat = cell.get("lat")
        lon = cell.get("lon")
        coordinates_well_typed = all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
            for value in (lat, lon)
        )
        if coordinates_well_typed:
            if lat < -90.0 or lat > 90.0:
                entries.append(
                    {
                        "code": "cell_lat_out_of_range",
                        "occurrence": {"cell_index": index, "key": "lat"},
                        "label": label,
                        "value": lat,
                    }
                )
        if coordinates_well_typed:
            if lon < -180.0 or lon > 180.0:
                entries.append(
                    {
                        "code": "cell_lon_out_of_range",
                        "occurrence": {"cell_index": index, "key": "lon"},
                        "label": label,
                        "value": lon,
                    }
                )
        if not multiple_card:
            continue
        group = cell.get("freq_group", 1)
        try:
            group_value = float(group)
        except (OverflowError, TypeError, ValueError):
            group_value = math.nan
        group_valid = (
            not isinstance(group, bool)
            and isinstance(group, (int, float))
            and math.isfinite(group_value)
            and group_value.is_integer()
            and group_value >= 1
            and (not n_f_valid or group_value <= n_f)
        )
        if not group_valid:
            entries.append(
                {
                    "code": "cell_freq_group_invalid",
                    "occurrence": {"cell_index": index, "key": "freq_group"},
                    "label": label,
                    "value": group,
                    "n_f": int(n_f) if n_f_valid else 3,
                }
            )
        pol = cell.get("pol", "A")
        if not isinstance(pol, str) or pol not in {"A", "B"}:
            entries.append(
                {
                    "code": "cell_pol_invalid",
                    "occurrence": {"cell_index": index, "key": "pol"},
                    "label": label,
                    "value": pol,
                }
            )
        elif pol == "B" and (
            rf_params.get("dual_pol") is False
            or (
                rf_params.get("dual_pol") is None
                and not rf_params.get("_raw_dual_pol_present")
            )
        ):
            entries.append(
                {
                    "code": "cell_pol_b_requires_dual_pol",
                    "occurrence": {"cell_index": index, "key": "pol"},
                    "label": label,
                    "value": pol,
                }
            )
    return entries


def validate_earth_fixed_request(
    rf_params: dict,
    *,
    analysis_mode: str = "point",
    entry_point: str = "radio_engine",
    antenna_model: str | None = None,
    fallback_target: dict | None = None,
    candidate_loss_adapters: dict | None = None,
    candidate_loss_probe: tuple[dict, dict] | None = None,
    candidate_loss_probe_status: str = "not_applicable",
    probe_dynamic_adapters: bool = False,
) -> list[str]:
    """Return stable request errors for the Section 1 contract."""
    errors = list(rf_params.get("rf_param_errors", []))
    cell_codes = [entry["code"] for entry in validate_b1_cell_entries(rf_params)]
    pointing_error = rf_params.get("_pointing_mode_error")
    if pointing_error is None:
        _, resolved_mode, pointing_error = resolve_pointing_mode(rf_params)
    else:
        resolved_mode = None
    pointing_mode = resolved_mode or rf_params.get("pointing_mode", "nadir")
    if pointing_error and pointing_error not in errors:
        errors.append(pointing_error)
    if pointing_mode != "earth_fixed":
        if (
            not pointing_error
            and "cells_pointing_mode_missing" not in errors
            and max(
                rf_params.get("_raw_cells_count", 0),
                len(rf_params.get("cells") or [])
                if isinstance(rf_params.get("cells"), list)
                else 0,
            )
        ):
            errors.append("cells_require_earth_fixed")
        errors.extend(cell_codes)
        if rf_params.get("rx_pattern") == "s465":
            errors.append("rx_pattern_s465_unsupported")
        return list(dict.fromkeys(errors))
    list_kind = earth_fixed_list_kind(rf_params)
    if list_kind == "both" and "cells_not_list" not in errors:
        errors = [
            code
            for code in errors
            if code
            not in {
                "assignment_rule_cells_highest_elevation_only",
                "cells_point_analysis_unsupported",
            }
        ]
        errors.append("earth_fixed_targets_and_cells")
    elif (
        list_kind == "targets"
        and _normalized_beam_mode(rf_params) == "multiple"
        and "cells_not_list" not in errors
        and "invalid_cells_json" not in errors
    ):
        errors.append("earth_fixed_multiple_requires_cells")
    errors.extend(entry["code"] for entry in validate_b1_beam_entries(rf_params))
    if analysis_mode in {"footprint", "multibeam"}:
        # Import does not apply the Footprint Run row. A both-lists file must
        # therefore keep its independent list refusal at this boundary.
        hidden_list_codes = {
            "earth_fixed_targets_required",
            "cells_required",
            "rx_pattern_s465_unsupported",
        }
        if entry_point != "ui_import":
            hidden_list_codes.add("earth_fixed_targets_and_cells")
        errors = [code for code in errors if code not in hidden_list_codes]
        errors.append("earth_fixed_footprint_unsupported")
        if rf_params.get("rx_pattern") == "s465":
            errors.append("rx_pattern_s465_unsupported")
        errors.extend(cell_codes)
        return list(dict.fromkeys(errors))
    # [rev3: REV2-03] Earth-fixed Coverage through the UI CLI has no configured
    # manifest / client_sat_id / coverage_result_id wiring (deferred to Phase 2,
    # see plan section 13 item 0) and must be rejected at this boundary. The web
    # UI and the HTTP batch CLI (entry_point="coverage"/"batch") are unaffected.
    if entry_point == "ui_cli" and analysis_mode == "coverage":
        errors.append("earth_fixed_analysis_mode_unsupported")
    if (
        str(antenna_model or rf_params.get("antenna_model", "")).lower()
        == "phased_array"
    ):
        errors.append("earth_fixed_phased_array_unsupported")
    if list_kind == "cells" and analysis_mode in {"point", "rf_log", "point_bulk"}:
        errors.append("cells_point_analysis_unsupported")
    has_malformed_cells = any(code in _MALFORMED_CELL_CODES for code in errors)
    has_targets = earth_fixed_list_kind(rf_params) in {"targets", "both"}
    bad_targets = any(code.startswith("target_") or code in {"targets_not_list", "invalid_targets_json"} for code in errors)
    if (analysis_mode == "coverage" or has_malformed_cells) and not has_targets and not bad_targets:
        # The parser retains its legacy empty-target code for compatibility;
        # the Coverage boundary renders the one Cells empty-set row instead.
        errors = [
            code
            for code in errors
            if code not in {"earth_fixed_targets_required", "targets_required"}
        ]
    if (
        list_kind is None
        and fallback_target is None
        and not has_malformed_cells
        and "conflicting_targets_sources" not in errors
    ):
        errors.append(
            "cells_required"
            if analysis_mode == "coverage" and not has_targets and not bad_targets
            else "earth_fixed_targets_required"
        )
    if list_kind == "cells" and rf_params.get("assignment_rule") != "highest_elevation":
        errors.append("assignment_rule_cells_highest_elevation_only")
    # MB-D68 (L5913): after the Footprint return above, so a Footprint run has no check.
    errors.extend(
        entry["code"] for entry in validate_b1_pfd_reference_entries(rf_params)
    )
    errors.extend(cell_codes)
    if rf_params.get("rx_pattern") == "s465":
        errors.append("rx_pattern_s465_unsupported")
    if list_kind != "cells" and rf_params.get("assignment_rule") == "highest_cn":
        availability = get_highest_cn_availability(
            entry_point,
            rf_params,
            candidate_loss_adapters=candidate_loss_adapters,
            candidate_loss_probe=candidate_loss_probe,
            candidate_loss_probe_status=candidate_loss_probe_status,
            probe_dynamic_adapters=probe_dynamic_adapters,
        )
        for key, source in availability.items():
            if not source["available"]:
                # A no-work snapshot (no satellites / no reachable target) means a
                # dynamic loss source simply had nothing to probe — skip only those
                # probe-dependent sources (clutter). Atmosphere is STATICALLY
                # unsupported for highest C/N and must be rejected regardless of
                # work availability, so never suppress it here.
                if (
                    key != "atmospheric_loss"
                    and candidate_loss_probe_status
                    in _NO_PROBE_STATUSES_BY_ENTRY_POINT.get(entry_point, ())
                ):
                    continue
                errors.append(source["error_code"])
    return dedupe_preserving_order(errors)


def get_highest_cn_availability(
    entry_point: str,
    rf_params: dict,
    *,
    candidate_loss_adapters: dict | None = None,
    candidate_loss_probe: tuple[dict, dict] | None = None,
    candidate_loss_probe_status: str = "not_applicable",
    probe_dynamic_adapters: bool = False,
) -> dict:
    """Describe whether optional candidate loss sources can score a target."""
    result = {}
    adapters = candidate_loss_adapters or {}
    for key, enabled, code in (
        (
            "atmospheric_loss",
            str(rf_params.get("atmospheric_mode", "disable")).lower() == "enable",
            "highest_cn_atmosphere_unavailable",
        ),
        (
            "clutter_loss",
            clutter_scoring_enabled(rf_params),
            "highest_cn_clutter_unavailable",
        ),
    ):
        if not enabled:
            result[key] = {
                "enabled": False,
                "available": True,
                "source": "0 dB; disabled",
                "error_code": None,
                "dynamic_probe_required": False,
            }
            continue
        adapter = adapters.get(key)
        # Atmosphere is not a Phase-1 highest-C/N candidate scorer. Clutter is
        # engine-local and may be constructed only after the portable preflight.
        static_unavailable = (
            entry_point in {"scalar_point", "live_point_bulk", "coverage"}
            and key == "atmospheric_loss"
        ) or entry_point == "scalar_point"
        available = (
            False
            if static_unavailable
            else (adapter is not None or not probe_dynamic_adapters)
        )
        if probe_dynamic_adapters and available:
            if adapter is None or candidate_loss_probe is None:
                available = False
            else:
                try:
                    loss, adapter_error = adapter(*candidate_loss_probe, rf_params)
                    available = (
                        adapter_error is None
                        and loss is not None
                        and math.isfinite(float(loss))
                    )
                except Exception:
                    available = False
        result[key] = {
            "enabled": True,
            "available": available,
            "source": (
                "candidate_loss_adapter"
                if probe_dynamic_adapters and available
                else "dynamic_validation_required"
                if available
                else "unavailable"
            ),
            "error_code": None if available else code,
            "dynamic_probe_required": bool(available and not probe_dynamic_adapters),
        }
    return result
