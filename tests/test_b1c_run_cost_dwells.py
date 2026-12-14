"""MB-D64 (2): the dwell count of the Coverage run-cost row for Cells runs.

Spec L5959 and L6584-6600: the run-cost row caps points x beams x N_dwell per
satellite and timestep. N_dwell is the largest possible dwell count:
ceil(cells / beams) with a cycle on the Multiple card, the number of cells with
a cycle on the Single card, and 1 without a cycle. Every Cell of the run counts,
reachable or not. The cycle is the parsed beam_hopping, with Shared's default
(spec L11728); an invalid value counts as no cycle.
"""

from __future__ import annotations

import copy
import json

import pytest

from astra_shared.earth_fixed_validation import cells_run_cost_dwell_count
from astra_shared.param_parsing import parse_rf_params

MULTIPLE = {
    "rf_schema_version": 2,
    "beam_mode": "multiple",
    "antenna_model": "gaussian",
    "beamwidth_deg": 3.0,
    "tx_power_dbw": 20.0,
    "max_gain_dbi": 30.0,
    "rx_gain_dbi": 0.0,
    "freq_hz": 12e9,
    "bandwidth_mhz": 20.0,
    "system_noise_temp_k": 290.0,
    "clutter_mode": "disabled",
    "pointing_mode": "earth_fixed",
    "illumination_pattern": "interleaved",
    "dwell_s": 0.002,
    "freq_reuse_factor": 1,
    "compute_pfd": False,
}


def _cells(count, *, start_lat=0.0):
    return [
        {
            "label": f"C{index + 1}",
            "lat": start_lat + 0.2 * (index // 40),
            "lon": 0.2 * (index % 40),
            "freq_group": 1,
        }
        for index in range(count)
    ]


def _beams(count):
    return [{"label": f"B{index + 1}"} for index in range(count)]


def _multiple(cells, beams, **changes):
    raw = copy.deepcopy(MULTIPLE)
    raw.update(cells=_cells(cells), beams=_beams(beams), **changes)
    return raw


def _single(cells, **changes):
    raw = copy.deepcopy(MULTIPLE)
    for key in ("beam_mode", "tx_power_dbw", "freq_reuse_factor"):
        raw.pop(key)
    raw.update(eirp_dbw=60.0, cells=_cells(cells), **changes)
    return raw


def _dwells(raw):
    return cells_run_cost_dwell_count(
        parse_rf_params(copy.deepcopy(raw), collect_errors=True)
    )


def _without(raw, key):
    raw = copy.deepcopy(raw)
    raw.pop(key, None)
    return raw


@pytest.mark.parametrize(
    "raw,expected",
    [
        # The review case: 81 Cells on 20 beams with a cycle gives 5 dwells.
        (_multiple(81, 20, beam_hopping="pre_scheduled"), 5),
        (_multiple(80, 10, beam_hopping="pre_scheduled"), 8),
        (_multiple(80, 20, beam_hopping="pre_scheduled"), 4),
        (_multiple(1, 20, beam_hopping="pre_scheduled"), 1),
        # Without a cycle every Cells run has one dwell.
        (_multiple(81, 20, beam_hopping="off"), 1),
        # No beam_hopping key: a cycle with more than one beam, none with one beam.
        (_without(_multiple(81, 20), "beam_hopping"), 5),
        (_without(_multiple(81, 1), "beam_hopping"), 1),
        # A stored cycle wins even when the Multiple card has only one beam.
        (_multiple(7, 1, beam_hopping="pre_scheduled"), 7),
        # The Single card is one beam: each Cell is its own dwell with a cycle.
        (_single(7, beam_mode="single", beam_hopping="pre_scheduled"), 7),
        # A saved Multiple-card beam list is ignored after switching to Single.
        (
            _single(
                7,
                beam_mode="single",
                beam_hopping="pre_scheduled",
                beams=_beams(8),
            ),
            7,
        ),
        (_single(7, beam_hopping="pre_scheduled"), 7),
        (_single(1000), 1),
        (_single(1000, beam_mode="single"), 1),
        # A hand-built Earth-moving request with Cells has no Cells run cost.
        (
            _multiple(7, 1, pointing_mode="earth_moving", beam_hopping="pre_scheduled"),
            1,
        ),
        # An invalid beam_hopping counts as no cycle.
        (_multiple(81, 20, beam_hopping="weird"), 1),
        # Any casing the parser admits as multiple.
        (_multiple(81, 20, beam_hopping="pre_scheduled", beam_mode=" MULTIPLE "), 5),
    ],
    ids=[
        "81x20-cycle",
        "80x10-cycle",
        "80x20-cycle",
        "1x20-cycle",
        "81x20-off",
        "81x20-no-key",
        "81x1-no-key",
        "multiple-one-beam-stored-cycle",
        "single-7-cycle",
        "single-stored-eight-beam-list",
        "no-mode-7-cycle",
        "no-mode-1000-no-key",
        "single-1000-no-key",
        "earth-moving-with-cells",
        "invalid-hopping",
        "casing",
    ],
)
def test_run_cost_dwell_count(raw, expected):
    assert _dwells(raw) == expected


def test_cells_json_counts_like_cells():
    raw = _multiple(81, 20, beam_hopping="pre_scheduled")
    as_json = _without(raw, "cells")
    as_json["cells_json"] = json.dumps(raw["cells"])
    assert _dwells(as_json) == _dwells(raw) == 5


def test_every_cell_counts_reachable_or_not():
    near = _multiple(40, 20, beam_hopping="pre_scheduled")
    with_far = copy.deepcopy(near)
    with_far["cells"] += [
        dict(cell, label=f"F{cell['label']}", lat=70.0) for cell in _cells(41)
    ]
    assert _dwells(near) == 2
    assert _dwells(with_far) == 5


def test_a_request_without_cells_counts_one_dwell():
    raw = _without(_multiple(0, 20, beam_hopping="pre_scheduled"), "cells")
    raw["targets"] = [{"id": "T1", "lat": 0.0, "lon": 0.0}]
    assert _dwells(raw) == 1
    assert cells_run_cost_dwell_count(None) == 1
    assert cells_run_cost_dwell_count({}) == 1


def test_a_hand_built_mapping_reads_the_card_in_any_casing():
    rf = {
        "pointing_mode": "earth_fixed",
        "beam_mode": " Multiple ",
        "beam_hopping": "pre_scheduled",
        "cells": [{}] * 5,
        "beams": [{}, {}],
    }
    assert cells_run_cost_dwell_count(rf) == 3
