"""MB-D78: one Cells deal for Radio and the UI."""

import pytest

from astra_shared.cell_deal import cell_beam_labels, cells_deal, resolve_cells_schedule


@pytest.mark.parametrize(
    ("mode", "beams", "expected"),
    [
        ("single", [{"label": "Ignored"}], ["1"]),
        ("multiple", [{"label": "A"}, {"label": "B"}], ["A", "B"]),
        ("multiple", [{}, {}], ["1", "2"]),
        ("Multiple", [{"label": "A"}, {}], ["A", "2"]),
        (None, [], ["1"]),
        ("", [], ["1"]),
        (" Multiple ", [{"label": "A"}, {}], ["A", "2"]),
    ],
)
def test_cells_beam_labels_follow_card_and_admitted_order(mode, beams, expected):
    assert cell_beam_labels(beams, mode) == expected


@pytest.mark.parametrize(
    ("rf", "n_beams", "expected"),
    [
        ({}, 1, ("off", "interleaved")),
        ({}, 8, ("pre_scheduled", "interleaved")),
        (
            {"beam_hopping": "off", "illumination_pattern": "consecutive"},
            8,
            ("off", "consecutive"),
        ),
    ],
)
def test_resolved_schedule_has_one_home(rf, n_beams, expected):
    assert resolve_cells_schedule(rf, n_beams) == expected


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("hopping", ["off", "pre_scheduled"])
@pytest.mark.parametrize("pattern", ["consecutive", "interleaved"])
def test_steering_tie_uses_lower_cell_index(reverse, hopping, pattern):
    ranked = [{"cell_index": 1, "steer_deg": 4.0}, {"cell_index": 2, "steer_deg": 4.0}]
    if reverse:
        ranked.reverse()
    assert cells_deal(ranked, 2, hopping, pattern) == [[1, 2]]


@pytest.mark.parametrize(
    ("hopping", "pattern", "expected"),
    [
        ("off", "consecutive", [[2, 1]]),
        ("off", "interleaved", [[2, 1]]),
        ("pre_scheduled", "consecutive", [[2, 1], [3, None]]),
        ("pre_scheduled", "interleaved", [[3, 1], [2, None]]),
    ],
)
def test_rank_deal_and_steering_order(hopping, pattern, expected):
    ranked = [
        {"cell_index": 1, "steer_deg": 30.0},
        {"cell_index": 2, "steer_deg": 10.0},
        {"cell_index": 3, "steer_deg": 5.0},
    ]
    assert cells_deal(ranked, 2, hopping, pattern) == expected


@pytest.mark.parametrize("hopping", ["off", "pre_scheduled"])
@pytest.mark.parametrize("pattern", ["consecutive", "interleaved"])
def test_more_beams_than_cells_and_empty_cells(hopping, pattern):
    ranked = [{"cell_index": 2, "steer_deg": 1.0}]
    assert cells_deal(ranked, 3, hopping, pattern) == [[2, None, None]]
    assert cells_deal([], 3, hopping, pattern) == [[None, None, None]]
