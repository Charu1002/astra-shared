"""Issue #161: coverage_grid.csv carries sat_name right after sat_id.

sat_name is the serving satellite's globe label. The radio engine sends it
with every grid point (the satellite's name, or its id when it has none),
which is what the globe draws. sat_id and every other column are unchanged.
"""

import csv
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from csv_writers import write_coverage_grid_csv


def _point(**overrides):
    point = {
        "grid_lat": 12.9,
        "grid_lon": 77.5,
        "sat_lat": 0.0,
        "sat_lon": 77.0,
        "sat_alt": 550.0,
        "rx_dbm": -90.0,
    }
    point.update(overrides)
    return point


def _write(tmp_path, points, **kwargs):
    out_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv([{"time_iso": "2026-11-16T00:00:00Z", "grid": points}], out_path, **kwargs)
    with out_path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
    return reader.fieldnames, rows


def test_sat_name_is_the_column_after_sat_id(tmp_path):
    header, _ = _write(tmp_path, [_point(sat_id="PL-1-SAT-1", sat_name="PL-1-SAT-1")])
    assert header[:4] == ["timestamp", "sat_id", "sat_name", "grid_lat"]


@pytest.mark.parametrize(
    ("sat_id", "sat_name"),
    [
        ("PL-17-SAT-3", "PL-17-SAT-3"),  # Walker: same as the id
        ("45678", "STARLINK-1123"),  # Live (TLE)
        ("geo-slot-0", "INSAT-3DR"),  # GEO, named
        ("geo-slot-0", "GEO-1"),  # GEO, default name
        ("fixed-0", "FIXED_SAT"),  # Fixed
    ],
)
def test_served_row_carries_the_globe_label_and_keeps_its_id(tmp_path, sat_id, sat_name):
    _, rows = _write(tmp_path, [_point(sat_id=sat_id, sat_name=sat_name)])
    assert rows[0]["sat_id"] == sat_id
    assert rows[0]["sat_name"] == sat_name


def test_nadir_point_with_no_visible_satellite_has_an_empty_name(tmp_path):
    # The engine sends sat_name "" for these; build_na_grid sends none.
    _, rows = _write(
        tmp_path,
        [_point(sat_id="NO_VISIBLE_SAT", sat_name=""), _point(sat_id="NO_VISIBLE_SAT")],
    )
    assert [row["sat_id"] for row in rows] == ["NO_VISIBLE_SAT", "NO_VISIBLE_SAT"]  # as today
    assert [row["sat_name"] for row in rows] == ["", ""]


def test_earth_fixed_point_with_no_serving_satellite_has_an_empty_name(tmp_path):
    header, rows = _write(
        tmp_path,
        [
            _point(sat_id="fixed-0", sat_name="FIXED_SAT", pointing_mode="earth_fixed", assignment_index=0),
            _point(
                sat_id=None,
                sat_name="",
                pointing_mode="earth_fixed",
                assignment_index=-1,
                serving_satellite_present=False,
                no_coverage_reason="no_visible_satellite",
            ),
        ],
    )
    served, empty = rows
    assert (served["sat_id"], served["sat_name"]) == ("fixed-0", "FIXED_SAT")
    # Issue #143 rule 1: no satellite above the mask -> NO_VISIBLE_SAT; the name stays empty.
    assert (empty["sat_id"], empty["sat_name"]) == ("NO_VISIBLE_SAT", "")
    # The Earth-fixed block still lands under its own headers after the new column.
    assert header.index("assignment_index") == header.index("off_axis_deg") + 1
    assert served["assignment_index"] == "0"
    assert served["pointing_mode"] == "earth_fixed"
    # No -1 placeholder in the CSV (D-2 of the plan v3 review).
    assert empty["assignment_index"] == ""
    assert empty["no_coverage_reason"] == "no_visible_satellite"
    assert served["fspl_db"] == ""


def test_point_without_sat_name_falls_back_to_its_id(tmp_path):
    # Same fallback as the globe (sat.name || sat.id) for an engine that
    # predates sat_name.
    _, rows = _write(tmp_path, [_point(sat_id="PL-2-SAT-5")])
    assert rows[0]["sat_name"] == "PL-2-SAT-5"


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@"])
def test_sat_name_never_runs_as_a_spreadsheet_formula(tmp_path, prefix):
    name = f'{prefix}HYPERLINK("http://evil","x")'
    _, rows = _write(tmp_path, [_point(sat_id="45678", sat_name=name)])
    assert rows[0]["sat_name"] == "'" + name
    assert rows[0]["sat_id"] == "45678"


def test_other_columns_keep_their_values(tmp_path):
    header, rows = _write(
        tmp_path,
        [_point(sat_id="45678", sat_name="STARLINK-1123", doppler_hz=12.5, elevation_deg=33.333)],
    )
    row = rows[0]
    assert row["grid_lat"] == "12.900000"
    assert row["grid_lon"] == "77.500000"
    assert row["sat_alt_km"] == "550.00"
    assert row["elevation_deg"] == "33.33"
    assert row["received_power_dbm"] == "-90.00"
    assert row["doppler_hz"] == "12.50"
    assert len(row) == len(header)


EARTH_FIXED_COLUMNS = [
    "assignment_index", "pointing_mode", "serving_target_id", "serving_target",
    "serving_target_index", "target_lat", "target_lon", "target_alt_km",
    "steering_deg", "target_elevation_deg", "in_for", "serving_satellite_present",
    "serving_beam_idle",
]


def _earth_fixed_served(**overrides):
    return _point(
        sat_id="PL-1-SAT-1",
        sat_name="PL-1-SAT-1",
        distance_km=1200.0,
        elevation_deg=40.0,
        azimuth_deg=120.0,
        off_axis_deg=4.25,
        fspl=180.5,
        assignment_index=2,
        pointing_mode="earth_fixed",
        serving_target_id="T-1",
        serving_target="Delhi",
        serving_target_index=3,
        target_lat=28.6,
        target_lon=77.2,
        target_alt_km=0.2,
        steering_deg=12.5,
        target_elevation_deg=55.0,
        in_field_of_regard=True,
        serving_satellite_present=True,
        serving_beam_idle=False,
        **overrides,
    )


def test_earth_fixed_served_row_has_every_cell_under_its_own_header(tmp_path):
    """W17: with sat_name in the row, the Earth-fixed cells still line up with their header."""
    header, rows = _write(tmp_path, [_earth_fixed_served()])
    row = rows[0]
    assert len(row) == len(header)
    assert (row["sat_id"], row["sat_name"]) == ("PL-1-SAT-1", "PL-1-SAT-1")
    assert row["off_axis_deg"] == "4.25"
    assert row["assignment_index"] == "2"
    assert row["pointing_mode"] == "earth_fixed"
    assert row["serving_target_id"] == "T-1"
    assert row["serving_target"] == "Delhi"
    assert row["serving_target_index"] == "3"
    assert row["target_lat"] == "28.600000"
    assert row["target_lon"] == "77.200000"
    assert row["target_alt_km"] == "0.200"
    assert row["steering_deg"] == "12.500"
    assert row["target_elevation_deg"] == "55.000"
    assert row["in_for"] == "true"
    assert row["serving_satellite_present"] == "true"
    assert row["serving_beam_idle"] == "false"
    assert row["no_coverage_reason"] == ""
    assert row["fspl_db"] == "180.50"


@pytest.mark.parametrize(
    "point",
    [
        # Earth-moving, no satellite above the mask
        {"sat_id": "NO_VISIBLE_SAT", "no_coverage_reason": "no_visible_satellite"},
        # Earth-moving, a satellite is visible but there is no finite link
        {"sat_id": "NO_VISIBLE_SAT", "no_coverage_reason": "no_finite_link"},
        # Earth-fixed, a satellite is visible but no active beam serves the point
        {
            "sat_id": None,
            "pointing_mode": "earth_fixed",
            "assignment_index": -1,
            "serving_satellite_present": False,
            "no_coverage_reason": "beam_idle",
        },
    ],
    ids=["no_visible_satellite", "no_finite_link", "beam_idle"],
)
def test_sat_name_is_empty_for_every_reason_without_a_serving_satellite(tmp_path, point):
    """W18: the name is empty on every row without a serving satellite, even if the point carries one."""
    _, rows = _write(tmp_path, [_point(sat_name="GEO-1", **point)])
    row = rows[0]
    assert row["sat_name"] == ""
    assert row["no_coverage_reason"] == point["no_coverage_reason"]


def test_walker_earth_fixed_header_has_59_columns_in_the_spec_order(tmp_path):
    """T19: 59 columns; sat_name 3rd; no_coverage_reason after the 13 Earth-fixed columns, before fspl_db.
    Each row without a serving satellite has an empty assignment_index (D19; spec 3f99fb7, P3-4)."""
    unserved = [
        _point(
            sat_id=None,
            sat_name="PL-1-SAT-1",
            pointing_mode="earth_fixed",
            assignment_index=-1,
            serving_satellite_present=False,
            no_coverage_reason="beam_idle",
        ),
        _point(
            sat_id="NO_VISIBLE_SAT",
            pointing_mode="earth_fixed",
            assignment_index=-1,
            serving_satellite_present=False,
            no_coverage_reason="no_visible_satellite",
        ),
    ]
    header, rows = _write(tmp_path, [_earth_fixed_served(), *unserved])
    assert len(header) == 59
    assert header[2] == "sat_name"
    reason_at = header.index("no_coverage_reason")
    assert header[reason_at - len(EARTH_FIXED_COLUMNS):reason_at] == EARTH_FIXED_COLUMNS
    assert header[reason_at + 1] == "fspl_db"
    assert {row["pointing_mode"] for row in rows} == {"earth_fixed"}
    assert rows[0]["sat_name"] == rows[0]["sat_id"]  # Walker: the name is the id
    assert rows[0]["assignment_index"] == "2"
    for row in rows[1:]:
        assert row["no_coverage_reason"] in ("beam_idle", "no_visible_satellite")
        assert (row["assignment_index"], row["sat_name"]) == ("", "")
