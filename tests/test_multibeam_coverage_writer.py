"""coverage_grid.csv for GEO multi-beam runs: writer flag and point builder.

Spec of 20 Nov 2026 (one coverage CSV for GEO multi-beam runs), plan v6 W1-W13,
W15, W16, T15, T21. The writer is csv_writers.write_coverage_grid_csv with
include_multibeam=True; the points come from build_multibeam_coverage_points().
"""

import copy
import csv
import json
import math
from pathlib import Path

import pytest

import csv_writers
from csv_writers import (
    MULTIBEAM_COVERAGE_COLUMNS,
    build_multibeam_coverage_points,
    export_manifest_path,
    write_coverage_grid_csv,
)

# The single-beam GEO header with doppler_hz and no antenna-frame block (46 names).
SINGLE_BEAM_HEADER = [
    "timestamp",
    "sat_id",
    "sat_name",
    "grid_lat",
    "grid_lon",
    "sat_lat",
    "sat_lon",
    "sat_alt_km",
    "distance_km",
    "elevation_deg",
    "azimuth_deg",
    "off_axis_deg",
    "no_coverage_reason",
    "fspl_db",
    "pattern_db",
    "clutter_db",
    "clutter_class",
    "atm_total_db",
    "atm_rain_db",
    "atm_gas_db",
    "atm_cloud_db",
    "atm_scint_db",
    "additional_losses_db",
    "polarization_loss_db",
    "received_power_dbm",
    "cn0_db_hz",
    "cn_db",
    "g_over_t_db_per_k",
    "doppler_hz",
    "modulation",
    "eb_n0_db",
    "ber",
    "ber_coded",
    "symbol_rate_baud",
    "pfd_limit_band",
    "pfd_ref_bw_hz",
    "serving_sat_pfd_dbw_m2",
    "pfd_atm_dbw_m2",
    "pfd_ref_dbw_m2",
    "pfd_limit_dbw_m2",
    "pfd_margin_db",
    "polygon_id",
    "polygon_name",
    "effective_granularity_km",
    "mcs_index",
    "peak_data_rate_bps",
]
BEAM_GROUP = [
    "serving_beam",
    "serving_freq_group",
    "i_dbm",
    "n_dbm",
    "cinr_db",
    "serving_beam_pfd_dbw_m2",
]
MULTIBEAM_HEADER = SINGLE_BEAM_HEADER[:44] + BEAM_GROUP + SINGLE_BEAM_HEADER[44:]
ATM = ("atm_total_db", "atm_rain_db", "atm_gas_db", "atm_cloud_db", "atm_scint_db")
SAT = {"lat": 0.007159, "lon": 63.96186, "alt_km": 35785.48, "name": "GEO-1"}
TIME = "2026-11-23T03:34:26Z"


def engine_point(**overrides):
    """A served point as the multi-beam engine returns it."""
    point = {
        "lat": 32.012767,
        "lon": 131.220761,
        "serving_beam": "Kagoshima",
        "serving_freq_group": 1,
        "distance_km": 40159.42,
        "elevation_deg": 14.0,
        "azimuth_deg": 255.05,
        "off_axis_deg": 0.05,
        "fspl": 209.49,
        "pattern_db": -0.004,
        "c_dbm": -111.99,
        "i_dbm": -112.03,
        "n_dbm": -90.0,
        "cinr_db": -22.02,
        "rx": -111.99,
        "cn0_db_hz": 61.989,
        "cn_db": -21.99,
        "g_over_t_db_per_k": -24.624,
        "clutter": 0.0,
        "clutter_class": None,
        "pfd_dbw_m2": -140.1234,
        "serving_beam_pfd_dbw_m2": -141.5678,
        "per_beam_pfd_dbw_m2": [-141.5678, -150.0],
        "mcs_index": None,
        "peak_data_rate_bps": None,
    }
    point.update(overrides)
    return point


def masked_point(elevation_deg=3.2, **overrides):
    """A point the engine does not evaluate: -999 placeholders, no link values."""
    point = engine_point(
        elevation_deg=elevation_deg,
        c_dbm=-999.0,
        i_dbm=-999.0,
        cinr_db=-999.0,
        rx=-999.0,
        cn0_db_hz=None,
        cn_db=None,
        pfd_dbw_m2=None,
        serving_beam_pfd_dbw_m2=None,
    )
    point.update(overrides)
    return point


def build(grid, min_el_deg=10.0):
    return build_multibeam_coverage_points(
        grid,
        sat_id="geo-slot-0",
        sat_name="GEO-1",
        sat=SAT,
        min_el_deg=min_el_deg,
        additional_losses_db=2.0,
        polarization_loss_db=0.5,
    )


def write(tmp_path, points, name="coverage_grid.csv", **kwargs):
    kwargs.setdefault("include_multibeam", True)
    out = tmp_path / name
    write_coverage_grid_csv([{"time_iso": TIME, "grid": points}], out, **kwargs)
    return out


def read(path: Path):
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    return rows[0], [dict(zip(rows[0], row)) for row in rows[1:]]


# --- W1-W4: header -------------------------------------------------------------


def test_w1_header_is_the_single_beam_header_with_the_beam_group_before_mcs(tmp_path):
    header, _ = read(write(tmp_path, build([engine_point()])))
    assert header == MULTIBEAM_HEADER
    assert len(header) == 52
    assert MULTIBEAM_COVERAGE_COLUMNS == BEAM_GROUP
    assert "c_dbm" not in header and "per_beam_pfd_dbw_m2" not in header and "pfd_dbw_m2" not in header


def test_w2_beam_group_follows_the_antenna_frame_block(tmp_path):
    point = engine_point(antenna_psi_deg=1.0, antenna_phi_deg=2.0)
    header, _ = read(write(tmp_path, build([point])))
    assert header[-13:] == [
        "polygon_id",
        "polygon_name",
        "effective_granularity_km",
        "antenna_psi_deg",
        "antenna_phi_deg",
        *BEAM_GROUP,
        "mcs_index",
        "peak_data_rate_bps",
    ]


def test_w3_empty_grid_gets_the_beam_group_only_with_the_flag(tmp_path):
    header, rows = read(write(tmp_path, [], name="with_flag.csv"))
    assert header == MULTIBEAM_HEADER and rows == []
    header, rows = read(write(tmp_path, [], name="without_flag.csv", include_multibeam=False))
    assert header == SINGLE_BEAM_HEADER and rows == []


def test_w4_no_timesteps_writes_no_file(tmp_path):
    out = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv([], out, include_multibeam=True)
    assert not out.exists()


# --- W5-W8: cells --------------------------------------------------------------


def test_w5_beam_cell_texts(tmp_path):
    _, rows = read(write(tmp_path, build([engine_point(serving_freq_group=12)])))
    row = rows[0]
    assert row["serving_beam"] == "Kagoshima"
    assert row["serving_freq_group"] == "12"
    assert row["i_dbm"] == "-112.03"
    assert row["n_dbm"] == "-90.00"
    assert row["cinr_db"] == "-22.02"
    assert row["serving_beam_pfd_dbw_m2"] == "-141.568"
    assert row["received_power_dbm"] == "-111.99"


@pytest.mark.parametrize("i_dbm", [-999.0, -900.0, None, math.nan], ids=["-999", "-900", "None", "NaN"])
def test_w5_i_dbm_is_empty_without_an_interferer(tmp_path, i_dbm):
    _, rows = read(write(tmp_path, build([engine_point(i_dbm=i_dbm)])))
    assert rows[0]["i_dbm"] == ""
    assert rows[0]["cinr_db"] == "-22.02"


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "\t", "\r"])
def test_w5_beam_labels_are_sanitized(tmp_path, prefix):
    _, rows = read(write(tmp_path, build([engine_point(serving_beam=f"{prefix}Beam")])))
    assert rows[0]["serving_beam"] == f"'{prefix}Beam"


def test_w5_serving_freq_group_one(tmp_path):
    _, rows = read(write(tmp_path, build([engine_point(serving_freq_group=1)])))
    assert rows[0]["serving_freq_group"] == "1"


@pytest.mark.parametrize(
    ("elevation", "sat_id", "reason"),
    [(3.2, "NO_VISIBLE_SAT", "no_visible_satellite"), (12.0, "", "no_finite_link")],
    ids=["below-mask", "above-mask"],
)
def test_w6_masked_row_keeps_only_the_noise_beam_cell(tmp_path, elevation, sat_id, reason):
    _, rows = read(write(tmp_path, build([masked_point(elevation_deg=elevation)])))
    row = rows[0]
    assert (row["sat_id"], row["sat_name"], row["no_coverage_reason"]) == (sat_id, "", reason)
    assert [row[c] for c in BEAM_GROUP] == ["", "", "", "-90.00", "", ""]


def test_w7_doppler_is_empty_in_every_row(tmp_path):
    _, rows = read(write(tmp_path, build([engine_point(), masked_point()])))
    assert [row["doppler_hz"] for row in rows] == ["", ""]


def test_w8_pfd_fallback_only_with_the_flag(tmp_path):
    point = engine_point(serving_beam_pfd_dbw_m2=None)
    _, rows = read(write(tmp_path, build([point]), name="flag.csv"))
    assert rows[0]["serving_sat_pfd_dbw_m2"] == "-140.123"
    _, rows = read(write(tmp_path, build([point]), name="no_flag.csv", include_multibeam=False))
    assert rows[0]["serving_sat_pfd_dbw_m2"] == ""
    carrying = engine_point(serving_sat_pfd_dbw_m2=-130.0)
    _, rows = read(write(tmp_path, build([carrying]), name="own.csv"))
    assert rows[0]["serving_sat_pfd_dbw_m2"] == "-130.000"


# --- W9-W11: unchanged paths ---------------------------------------------------


def test_w9_without_the_flag_the_header_is_the_single_beam_header(tmp_path):
    single = {"sat_id": "geo-slot-0", "sat_name": "GEO-1", "lat": 1.0, "lon": 2.0, "rx_dbm": -100.0}
    header, _ = read(write(tmp_path, [single], include_multibeam=False))
    assert header == SINGLE_BEAM_HEADER


def test_w10_append_writes_the_header_once_and_keeps_the_manifest(tmp_path):
    out = tmp_path / "coverage_grid.csv"
    envelope = {"mode": "disabled"}
    for _ in range(2):
        write_coverage_grid_csv(
            [{"time_iso": TIME, "grid": build([engine_point()])}],
            out,
            append=True,
            clutter=envelope,
            include_multibeam=True,
        )
    with out.open(newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows[0] == MULTIBEAM_HEADER
    assert len(rows) == 3 and rows.count(MULTIBEAM_HEADER) == 1
    assert export_manifest_path(out).exists()


def test_w11_clutter_envelope_writes_the_manifest_and_none_removes_it(tmp_path):
    out = write(tmp_path, build([engine_point()]), clutter={"mode": "disabled"})
    manifest = export_manifest_path(out)
    assert manifest.exists()
    assert json.loads(manifest.read_text(encoding="utf-8"))
    write(tmp_path, build([engine_point()]), clutter=None)
    assert not manifest.exists()


# --- W12, W13, W16: builder ----------------------------------------------------


def test_w12_builder_copies_and_never_changes_the_engine_points():
    grid = [engine_point(), masked_point()]
    before = copy.deepcopy(grid)
    points = build(grid)
    assert grid == before
    assert all(new is not old for new, old in zip(points, grid))
    served, masked = points
    assert {k: served[k] for k in ("sat_id", "sat_name", "sat_lat", "sat_lon", "sat_alt")} == {
        "sat_id": "geo-slot-0",
        "sat_name": "GEO-1",
        "sat_lat": SAT["lat"],
        "sat_lon": SAT["lon"],
        "sat_alt": SAT["alt_km"],
    }
    assert (served["additional_losses_db"], served["polarization_loss_db"]) == (2.0, 0.5)
    assert (masked["additional_losses_db"], masked["polarization_loss_db"]) == (2.0, 0.5)
    assert (masked["sat_id"], masked["no_coverage_reason"]) == ("NO_VISIBLE_SAT", "no_visible_satellite")
    assert "doppler_hz" not in served and "doppler_hz" not in masked
    # No placeholder key on the masked copy: it keeps the engine's -999 in rx.
    assert set(masked) - set(grid[1]) == {
        "additional_losses_db",
        "polarization_loss_db",
        "sat_id",
        "no_coverage_reason",
    }
    assert masked["rx"] == -999.0


def test_w12_written_masked_row_has_no_placeholder(tmp_path):
    _, rows = read(write(tmp_path, build([masked_point()])))
    assert "-999.00" not in rows[0].values()
    assert "-999" not in ",".join(rows[0].values())


@pytest.mark.parametrize(
    ("rx", "masked"),
    [(-900.0, True), (-899.99, False), (-999.0, True)],
    ids=["-900", "-899.99", "-999"],
)
def test_w13_mask_threshold(rx, masked):
    point = build([engine_point(rx=rx)])[0]
    assert (point["sat_id"] == "NO_VISIBLE_SAT") is masked


@pytest.mark.parametrize(
    "rx",
    ["missing", None, math.nan, True, "bad"],
    ids=["missing", "None", "NaN", "True", "text"],
)
def test_w13_power_that_is_not_a_real_number_is_served_with_an_empty_cell(tmp_path, rx):
    point = engine_point()
    if rx == "missing":
        del point["rx"]
    else:
        point["rx"] = rx
    _, rows = read(write(tmp_path, build([point])))
    row = rows[0]
    assert row["sat_id"] == "geo-slot-0"
    assert row["received_power_dbm"] == ""
    assert row["no_coverage_reason"] == ""


def test_w13_rx_dbm_wins_over_rx():
    assert build([engine_point(rx_dbm=-999.0, rx=-100.0)])[0]["sat_id"] == "NO_VISIBLE_SAT"
    assert build([engine_point(rx_dbm=-100.0, rx=-999.0)])[0]["sat_id"] == "geo-slot-0"


@pytest.mark.parametrize(
    ("elevation", "reason"),
    [
        (4.99, "no_visible_satellite"),
        (5.00, "no_finite_link"),
        (5.01, "no_finite_link"),
        (None, "no_visible_satellite"),
        (math.nan, "no_visible_satellite"),
    ],
    ids=["4.99", "5.00", "5.01", "None", "NaN"],
)
def test_w16_reason_of_a_masked_point(elevation, reason):
    point = build([masked_point(elevation_deg=elevation)], min_el_deg=5.0)[0]
    assert point["no_coverage_reason"] == reason
    assert point["sat_id"] == "NO_VISIBLE_SAT"


def test_w16_reason_comes_from_the_engine_point_which_stays_unchanged():
    """The outcome only (review C-6): the reason follows the engine's elevation, and
    the engine point keeps its own values."""
    point = masked_point(elevation_deg=7.0)
    original = copy.deepcopy(point)
    row = build([point], min_el_deg=5.0)[0]
    assert (row["sat_id"], row["no_coverage_reason"]) == ("NO_VISIBLE_SAT", "no_finite_link")
    assert point == original


# --- C-9: an rx_dbm that is not a number --------------------------------------


@pytest.mark.parametrize("rx_dbm", [None, "bad", True, math.nan], ids=["None", "text", "bool", "NaN"])
def test_c9_an_rx_dbm_that_is_not_a_number_lets_rx_decide(tmp_path, rx_dbm):
    """Review C-9: rx_dbm wins over rx only when it is a real number."""
    masked = masked_point(elevation_deg=2.0, rx_dbm=rx_dbm)
    served = engine_point(rx_dbm=rx_dbm)
    _header, rows = read(write(tmp_path, build([masked, served])))
    assert (rows[0]["sat_id"], rows[0]["no_coverage_reason"]) == ("NO_VISIBLE_SAT", "no_visible_satellite")
    assert rows[0]["cinr_db"] == "" and "-999.00" not in rows[0].values()
    assert (rows[1]["sat_id"], rows[1]["no_coverage_reason"]) == ("geo-slot-0", "")
    assert rows[1]["cinr_db"] == "-22.02"


@pytest.mark.parametrize("rx_dbm", [None, "bad", True, math.nan], ids=["None", "text", "bool", "NaN"])
def test_b2_the_power_cell_follows_the_rule_of_the_mask(tmp_path, rx_dbm):
    point = engine_point(rx_dbm=rx_dbm, rx=-80.0)
    _header, rows = read(write(tmp_path, build([point])))
    assert (rows[0]["sat_id"], rows[0]["received_power_dbm"]) == ("geo-slot-0", "-80.00")


def test_b2_the_builder_leaves_the_engine_point_unchanged():
    """Review B-2: the non-real rx_dbm is dropped from the copy only, not from the engine point."""
    point = engine_point(rx_dbm=None, rx=-80.0)
    (row,) = build([point])
    assert "rx_dbm" not in row and row["rx"] == -80.0
    assert point["rx_dbm"] is None and point["rx"] == -80.0


def test_c9_a_real_rx_dbm_still_wins_over_rx(tmp_path):
    point = engine_point(rx_dbm=-80.0, rx=-999.0)
    _header, rows = read(write(tmp_path, build([point])))
    assert (rows[0]["sat_id"], rows[0]["received_power_dbm"]) == ("geo-slot-0", "-80.00")


# --- C-5: odd values in the beam cells -----------------------------------------


@pytest.mark.parametrize(
    ("overrides", "cells"),
    [
        ({}, ("1", "-90.00", "-22.02")),
        ({"n_dbm": True, "cinr_db": True, "serving_freq_group": True}, ("", "", "")),
        ({"n_dbm": "x", "cinr_db": "=1+1", "serving_freq_group": "2"}, ("", "", "")),
        ({"n_dbm": -999.0, "cinr_db": math.inf, "serving_freq_group": 2.5}, ("", "", "")),
        ({"n_dbm": 10**400, "cinr_db": 10**400, "serving_freq_group": 10**400}, ("", "", "")),
        ({"serving_freq_group": 3.0}, ("3", "-90.00", "-22.02")),
    ],
    ids=["engine-values", "bool", "text", "placeholder-inf-fraction", "overflow", "integer-float"],
)
def test_c5_beam_cells_take_real_numbers_only(tmp_path, overrides, cells):
    """Review C-5: serving_freq_group, n_dbm and cinr_db write a real number or nothing."""
    _header, rows = read(write(tmp_path, build([engine_point(**overrides)])))
    assert (rows[0]["serving_freq_group"], rows[0]["n_dbm"], rows[0]["cinr_db"]) == cells


def test_c5_masked_row_drops_a_placeholder_noise_power(tmp_path):
    _header, rows = read(write(tmp_path, build([masked_point(n_dbm=-999.0)])))
    assert rows[0]["n_dbm"] == ""


# --- W15: MCS pair -------------------------------------------------------------


@pytest.mark.parametrize(
    ("mcs", "expected"),
    [((5, 4e6), ["5", "4000000.0"]), ((None, 0.0), ["", "0.0"]), ((None, None), ["", ""])],
    ids=["value", "no-mcs-zero-rate", "none"],
)
def test_w15_mcs_pair_stays_last(tmp_path, mcs, expected):
    point = engine_point(mcs_index=mcs[0], peak_data_rate_bps=mcs[1])
    header, rows = read(write(tmp_path, build([point])))
    assert header[-2:] == ["mcs_index", "peak_data_rate_bps"]
    assert [rows[0]["mcs_index"], rows[0]["peak_data_rate_bps"]] == expected


def test_w15_masked_row_has_empty_mcs_cells(tmp_path):
    _, rows = read(write(tmp_path, build([masked_point()])))
    assert [rows[0]["mcs_index"], rows[0]["peak_data_rate_bps"]] == ["", ""]


# --- T15, T21 ------------------------------------------------------------------


def test_t15_point_without_rx_is_served_under_the_canonical_id(tmp_path):
    point = engine_point()
    del point["rx"]
    _, rows = read(write(tmp_path, build([point])))
    row = rows[0]
    assert row["sat_id"] == "geo-slot-0" and row["sat_name"] == "GEO-1"
    assert row["received_power_dbm"] == ""
    assert row["elevation_deg"] == "14.00" and row["serving_beam"] == "Kagoshima"
    assert "NO_VISIBLE_SAT" not in row.values()


def test_t21_atmospheric_cells(tmp_path):
    carrying = engine_point(atm_total_db=1.25)
    _, rows = read(write(tmp_path, build([engine_point(), masked_point(), carrying])))
    served, masked, kept = rows
    assert [served[c] for c in ATM] == ["0.00"] * 5
    assert [masked[c] for c in ATM] == [""] * 5
    assert kept["atm_total_db"] == "1.25"
    assert [kept[c] for c in ATM[1:]] == ["0.00"] * 4


def test_w14_the_retired_multibeam_writer_is_gone():
    """S4: GEO multi-beam runs write coverage_grid.csv; the old writer and its helpers are deleted."""
    for name in (
        "write_multibeam_cinr_csv",
        "PFD_COLUMNS",
        "MULTIBEAM_PFD_COLUMNS",
        "_append_pfd_cells",
        "_format_optional_number_list",
    ):
        assert not hasattr(csv_writers, name), name
