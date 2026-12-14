"""MB-D68 (L5913): the PFD reference bandwidth row for Earth-fixed Cells.

Spec Section 11.2 and Table 17: on the Multiple beams card in Earth-fixed
beams mode, a beam takes the group of its cell. With two or more groups
occupied by cells and compute_pfd true, a run whose largest PFD reference
bandwidth is above the beams' bandwidth is refused before it starts, with one
entry per beam and no other entry. With every cell in one group it proceeds.
"""

from __future__ import annotations

import copy

import pytest

from astra_shared.earth_fixed_validation import (
    largest_pfd_reference_bandwidth_hz,
    request_validation_error_envelope,
    validate_earth_fixed_request,
    validation_entries_for_codes,
)
from astra_shared.param_parsing import parse_rf_params

CODE = "pfd_ref_bw_above_beam_bandwidth"

CELLS_REQUEST = {
    "rf_schema_version": 2,
    "beam_mode": "multiple",
    "antenna_model": "gaussian",
    "beamwidth_deg": 3.0,
    "tx_power_dbw": 20.0,
    "max_gain_dbi": 30.0,
    "rx_gain_dbi": 0.0,
    "freq_hz": 12e9,
    "bandwidth_mhz": 0.1,
    "system_noise_temp_k": 290.0,
    "clutter_mode": "disabled",
    "pointing_mode": "earth_fixed",
    "beam_hopping": "pre_scheduled",
    "illumination_pattern": "interleaved",
    "dwell_s": 0.002,
    "freq_reuse_factor": 2,
    "compute_pfd": True,
    "cells": [
        {"label": "C1", "lat": 0.3, "lon": 0.0, "freq_group": 1},
        {"label": "C2", "lat": 0.0, "lon": 0.3, "freq_group": 2},
    ],
    "beams": [{"label": "B1"}, {}],
}


def _request(**changes):
    request = copy.deepcopy(CELLS_REQUEST)
    request.update(changes)
    return request


def _entries(request, *, analysis_mode="coverage", entry_point="coverage"):
    rf = parse_rf_params(copy.deepcopy(request), collect_errors=True)
    codes = validate_earth_fixed_request(
        rf, analysis_mode=analysis_mode, entry_point=entry_point
    )
    return request_validation_error_envelope(validation_entries_for_codes(rf, codes))[
        "errors"
    ]


def test_two_groups_at_100_khz_against_1_mhz_give_one_entry_per_beam_and_nothing_else():
    entries = _entries(_request())
    assert entries == [
        {
            "code": CODE,
            "message": "beam 1 (B1): bandwidth 100000 Hz is below the PFD reference bandwidth "
            "1000000 Hz. Set bandwidth_mhz to at least 1 MHz.",
            "field": "bandwidth_mhz",
            "category": "request",
            "occurrence": {"beam_index": 1},
        },
        {
            "code": CODE,
            "message": "beam 2 (Beam-2): bandwidth 100000 Hz is below the PFD reference bandwidth "
            "1000000 Hz. Set bandwidth_mhz to at least 1 MHz.",
            "field": "bandwidth_mhz",
            "category": "request",
            "occurrence": {"beam_index": 2},
        },
    ]


def test_every_cell_in_group_1_proceeds():
    request = _request()
    for cell in request["cells"]:
        cell["freq_group"] = 1
    assert _entries(request) == []


def test_two_groups_need_cells_in_them_not_a_reuse_factor_above_one():
    # Nf = 2 with one occupied group: a build that tests Nf > 1 refuses this.
    request = _request(freq_reuse_factor=4)
    for cell in request["cells"]:
        cell["freq_group"] = 3
    assert _entries(request) == []


def test_the_preset_takes_its_largest_check_and_the_action_names_bandwidth_mhz():
    # Spec case: C-6825-7075-FSS, bandwidth_mhz 0.5; pfd_ref_bw_hz holds 4 kHz.
    entries = _entries(_request(bandwidth_mhz=0.5, pfd_limit_band="C-6825-7075-FSS"))
    assert [entry["code"] for entry in entries] == [CODE, CODE]
    for entry in entries:
        assert entry["message"].endswith(
            "is below the PFD reference bandwidth 1000000 Hz. Set bandwidth_mhz to at least 1 MHz."
        )
        assert "bandwidth_hz" not in entry["message"]


def test_a_preset_with_only_4_khz_checks_has_no_entry():
    assert _entries(_request(pfd_limit_band="X-7250-7900-FSS")) == []


def test_the_custom_band_takes_pfd_ref_bw_hz():
    entries = _entries(
        _request(
            pfd_limit_band="custom",
            pfd_l0_dbw_m2=-150.0,
            pfd_l25_dbw_m2=-140.0,
            pfd_ref_bw_hz=4e6,
        )
    )
    assert [entry["code"] for entry in entries] == [CODE, CODE]
    assert (
        "PFD reference bandwidth 4000000 Hz. Set bandwidth_mhz to at least 4 MHz."
        in entries[0]["message"]
    )


def test_a_reference_equal_to_the_bandwidth_proceeds():
    assert _entries(_request(bandwidth_mhz=1.0)) == []


def test_compute_pfd_false_has_no_check():
    assert _entries(_request(compute_pfd=False)) == []


def test_the_single_card_has_no_check():
    request = _request(beam_mode="single")
    request.pop("beams")
    request.pop("freq_reuse_factor")
    assert CODE not in [entry["code"] for entry in _entries(request)]


def test_a_footprint_run_has_no_check():
    assert CODE not in [
        entry["code"] for entry in _entries(_request(), analysis_mode="footprint")
    ]


@pytest.mark.parametrize(
    ("rf", "expected"),
    [
        ({"pfd_limit_band": "C-6825-7075-FSS", "pfd_ref_bw_hz": 4000.0}, 1e6),
        ({"pfd_limit_band": "X-7250-7900-FSS"}, 4000.0),
        ({"pfd_limit_band": "custom", "pfd_ref_bw_hz": 2e6}, 2e6),
        ({"pfd_limit_band": None, "pfd_ref_bw_hz": 1e6}, 1e6),
        ({}, 1e6),
    ],
)
def test_largest_reference_bandwidth(rf, expected):
    assert largest_pfd_reference_bandwidth_hz(rf) == expected


def test_values_are_plain_decimals():
    entries = _entries(
        _request(
            bandwidth_mhz=0.1234567,
            pfd_limit_band="custom",
            pfd_l0_dbw_m2=-150.0,
            pfd_l25_dbw_m2=-140.0,
            pfd_ref_bw_hz=1234567.8,
        )
    )
    assert entries[0]["message"] == (
        "beam 1 (B1): bandwidth 123456.7 Hz is below the PFD reference bandwidth 1234567.8 Hz. "
        "Set bandwidth_mhz to at least 1.2345678 MHz."
    )
