"""Checks of the GEO multi-beam fixtures (spec of 20 Nov 2026, Section 10).

The fixtures are the multibeam_cinr.csv of a Coverage run and of a Footprint run of the
spec's test project, made by the build before this change. T2 and T5 rebuild engine points
from them. These checks keep the fixtures usable:

- the elevation check: no masked row has an elevation text at or above the mask of its run
  (Coverage: the default 10 deg of the Analysis settings; Footprint: 5 deg);
- the project has points below 5 deg and points between 5 and 10 deg;
- the Coverage fixture's c_dbm equals its received_power_dbm in each row (T3, first half);
- the oracle gives one 52-column row per fixture row.
"""

import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from multibeam_coverage_oracle import (
    NEW_HEADER,
    expected_new_rows,
    is_masked,
    legacy_rows,
    masked_rows_at_or_above_mask,
)

FIXTURE_DIR = TESTS_DIR / "baselines" / "multibeam_coverage_csv_v1"
COVERAGE_FIXTURE = FIXTURE_DIR / "legacy_coverage.csv.txt"
FOOTPRINT_FIXTURE = FIXTURE_DIR / "legacy_footprint.csv.txt"
COVERAGE_MASK_DEG = 10.0
FOOTPRINT_MASK_DEG = 5.0


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("fixture", "mask_deg"),
    [(COVERAGE_FIXTURE, COVERAGE_MASK_DEG), (FOOTPRINT_FIXTURE, FOOTPRINT_MASK_DEG)],
    ids=["coverage", "footprint"],
)
def test_no_masked_fixture_row_at_or_above_the_mask(fixture, mask_deg):
    offending = masked_rows_at_or_above_mask(_text(fixture), mask_deg)
    assert offending == [], (
        f"{fixture.name}: masked rows at or above {mask_deg} deg would get no_finite_link; use another grid"
    )


@pytest.mark.parametrize("fixture", [COVERAGE_FIXTURE, FOOTPRINT_FIXTURE], ids=["coverage", "footprint"])
def test_fixture_has_served_and_masked_rows(fixture):
    rows = legacy_rows(_text(fixture))
    assert any(not is_masked(row) for row in rows)
    assert any(is_masked(row) for row in rows)


def test_project_has_points_below_5_and_between_5_and_10_deg():
    elevations = [float(row["elevation_deg"]) for row in legacy_rows(_text(COVERAGE_FIXTURE))]
    assert any(el < 5.0 for el in elevations)
    assert any(5.0 <= el < 10.0 for el in elevations)


def test_footprint_fixture_serves_points_between_5_and_10_deg():
    rows = legacy_rows(_text(FOOTPRINT_FIXTURE))
    assert any(not is_masked(row) and 5.0 <= float(row["elevation_deg"]) < 10.0 for row in rows)


def test_coverage_fixture_has_clutter_columns_and_footprint_fixture_has_none():
    assert "clutter_db" in legacy_rows(_text(COVERAGE_FIXTURE))[0]
    assert "clutter_db" not in legacy_rows(_text(FOOTPRINT_FIXTURE))[0]


def test_coverage_fixture_carrier_equals_received_power():
    for row in legacy_rows(_text(COVERAGE_FIXTURE)):
        assert row["c_dbm"] == row["received_power_dbm"]


@pytest.mark.parametrize(
    ("fixture", "mask_deg"),
    [(COVERAGE_FIXTURE, COVERAGE_MASK_DEG), (FOOTPRINT_FIXTURE, FOOTPRINT_MASK_DEG)],
    ids=["coverage", "footprint"],
)
def test_oracle_gives_one_52_column_row_per_fixture_row(fixture, mask_deg):
    text = _text(fixture)
    expected = expected_new_rows(
        text,
        sat_id="geo-slot-0",
        sat_name="GEO-1",
        min_el_deg=mask_deg,
        additional_losses_db=0.0,
        polarization_loss_db=0.0,
    )
    assert len(expected) == len(legacy_rows(text))
    assert all(list(row) == NEW_HEADER for row in expected)
    assert len(NEW_HEADER) == 52
    for row in expected:
        assert "-999.00" not in row.values()
