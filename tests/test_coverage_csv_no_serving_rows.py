"""Coverage CSV writes rows with no serving satellite in one format in both pointing modes (issue #143)."""

import csv
from pathlib import Path

from csv_writers import write_coverage_grid_csv

BLANK_COLUMNS = (
    "sat_lat",
    "sat_lon",
    "sat_alt_km",
    "distance_km",
    "elevation_deg",
    "azimuth_deg",
    "off_axis_deg",
    "fspl_db",
    "pattern_db",
    "clutter_db",
    "clutter_class",
    "atm_total_db",
    "atm_rain_db",
    "atm_gas_db",
    "atm_cloud_db",
    "atm_scint_db",
    "received_power_dbm",
    "cn0_db_hz",
    "cn_db",
    "doppler_hz",
)
SHARED_COLUMNS = (
    "timestamp",
    "sat_id",
    "grid_lat",
    "grid_lon",
    *BLANK_COLUMNS,
    "no_coverage_reason",
    "additional_losses_db",
    "polarization_loss_db",
    "g_over_t_db_per_k",
)
CONFIG = {"additional_losses_db": 1.5, "polarization_loss_db": 3.0, "g_over_t_db_per_k": -10.25}
TIME = "2026-01-01T00:00:00.000Z"


def _earth_moving_unserved(**overrides):
    """An Earth-moving point as the engine emits it: placeholders in the JSON."""
    point = {
        "lat": 1.0,
        "lon": 2.0,
        "sat_id": "NO_VISIBLE_SAT",
        "sat_lat": -999.0,
        "sat_lon": -999.0,
        "sat_alt": -1.0,
        "distance_km": -1.0,
        "elevation_deg": -999.0,
        "azimuth_deg": -999.0,
        "off_axis_deg": -999.0,
        "fspl": 0.0,
        "pattern_db": 0.0,
        "clutter": 0.0,
        "clutter_class": "urban",
        "atm_total_db": 0.0,
        "atm_rain_db": 0.0,
        "atm_gas_db": 0.0,
        "atm_cloud_db": 0.0,
        "atm_scint_db": 0.0,
        "rx_dbm": -999.0,
        "sat_name": "GEO-1",
        "cn0_db_hz": None,
        "cn_db": None,
        "doppler_hz": 0.0,
        "no_coverage_reason": "no_visible_satellite",
        **CONFIG,
    }
    point.update(overrides)
    return point


def _earth_fixed_unserved(reason):
    return {
        "lat": 1.0,
        "lon": 2.0,
        "sat_id": None,
        "sat_lat": None,
        "sat_lon": None,
        "sat_alt": None,
        "sat_name": "GEO-1",
        "clutter": 0.0,
        "clutter_class": "urban",
        "assignment_index": -1,
        "pointing_mode": "earth_fixed",
        "serving_satellite_present": False,
        "serving_beam_idle": False,
        "no_coverage_reason": reason,
        **CONFIG,
    }


def _write(tmp_path: Path, name: str, points: list[dict]) -> tuple[list[str], list[dict]]:
    out = tmp_path / name
    write_coverage_grid_csv([{"time_iso": TIME, "grid": points}], out)
    with out.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return list(reader.fieldnames), list(reader)


def test_no_visible_satellite_rows_match_in_both_modes(tmp_path):
    _, (moving,) = _write(tmp_path, "moving.csv", [_earth_moving_unserved()])
    _, (fixed,) = _write(tmp_path, "fixed.csv", [_earth_fixed_unserved("no_visible_satellite")])

    assert {c: moving[c] for c in SHARED_COLUMNS} == {c: fixed[c] for c in SHARED_COLUMNS}
    assert moving["sat_id"] == "NO_VISIBLE_SAT"
    assert moving["no_coverage_reason"] == "no_visible_satellite"
    assert all(moving[c] == "" for c in BLANK_COLUMNS)
    assert (moving["additional_losses_db"], moving["polarization_loss_db"]) == ("1.50", "3.00")
    assert moving["g_over_t_db_per_k"] == "-10.250"
    # No -1 placeholder in the assignment column (spec D19).
    assert fixed["assignment_index"] == ""
    # Issue #161: no name without a serving satellite.
    assert (moving["sat_name"], fixed["sat_name"]) == ("", "")


def test_sat_id_is_blank_when_a_satellite_is_visible(tmp_path):
    _, (idle,) = _write(tmp_path, "fixed.csv", [_earth_fixed_unserved("beam_idle")])
    _, (no_link,) = _write(tmp_path, "moving.csv", [_earth_moving_unserved(no_coverage_reason="no_finite_link")])
    assert (idle["sat_id"], idle["no_coverage_reason"]) == ("", "beam_idle")
    assert idle["assignment_index"] == ""
    assert (idle["sat_name"], no_link["sat_name"]) == ("", "")
    assert (no_link["sat_id"], no_link["no_coverage_reason"]) == ("", "no_finite_link")
    assert all(no_link[c] == "" for c in BLANK_COLUMNS)


def test_row_without_a_reason_has_no_visible_satellite(tmp_path):
    """The empty grid from build_na_grid() carries no reason."""
    point = _earth_moving_unserved()
    del point["no_coverage_reason"]
    _, (row,) = _write(tmp_path, "na.csv", [point])
    assert (row["sat_id"], row["no_coverage_reason"]) == ("NO_VISIBLE_SAT", "no_visible_satellite")


def test_served_row_keeps_zero_values_and_has_no_reason(tmp_path):
    served = {
        "lat": 1.0,
        "lon": 2.0,
        "sat_id": "SAT-1",
        "sat_lat": 3.0,
        "elevation_deg": 0.0,
        "azimuth_deg": 0.0,
        "doppler_hz": 0.0,
        "rx_dbm": -90.5,
    }
    _, (row,) = _write(tmp_path, "served.csv", [served])
    assert row["sat_id"] == "SAT-1"
    assert (row["elevation_deg"], row["azimuth_deg"], row["doppler_hz"]) == ("0.00", "0.00", "0.00")
    assert row["received_power_dbm"] == "-90.50"
    assert row["no_coverage_reason"] == ""


def test_no_coverage_reason_sits_before_fspl_in_both_modes(tmp_path):
    moving_header, _ = _write(tmp_path, "moving.csv", [_earth_moving_unserved()])
    fixed_header, _ = _write(tmp_path, "fixed.csv", [_earth_fixed_unserved("beam_idle")])

    for header in (moving_header, fixed_header):
        assert header.index("no_coverage_reason") + 1 == header.index("fspl_db")
    assert moving_header[moving_header.index("off_axis_deg") + 1] == "no_coverage_reason"
    # The Earth-fixed block ends with serving_beam_idle, directly before the shared column.
    assert fixed_header[fixed_header.index("no_coverage_reason") - 1] == "serving_beam_idle"
    assert fixed_header.count("no_coverage_reason") == 1


def test_earth_fixed_cells_line_up_with_their_header(tmp_path):
    """The Earth-fixed cells go into each row at the header's own index (issue #143)."""
    served = {
        "lat": 1.0,
        "lon": 2.0,
        "sat_id": "SAT-1",
        "sat_lat": 3.0,
        "off_axis_deg": 4.25,
        "fspl": 180.5,
        "clutter_class": "urban",
        "assignment_index": 0,
        "pointing_mode": "earth_fixed",
        "serving_target_id": "T-1",
        "serving_satellite_present": True,
        "serving_beam_idle": False,
    }
    out = tmp_path / "fixed_served.csv"
    write_coverage_grid_csv([{"time_iso": TIME, "grid": [served]}], out)
    with out.open(newline="", encoding="utf-8") as f:
        header, row = list(csv.reader(f))
    assert len(row) == len(header)
    cells = dict(zip(header, row))
    assert cells["off_axis_deg"] == "4.25"
    assert cells["assignment_index"] == "0"
    assert cells["pointing_mode"] == "earth_fixed"
    assert cells["serving_target_id"] == "T-1"
    assert cells["serving_satellite_present"] == "true"
    assert cells["serving_beam_idle"] == "false"
    assert cells["no_coverage_reason"] == ""
    assert cells["fspl_db"] == "180.50"
    assert cells["clutter_class"] == "urban"
