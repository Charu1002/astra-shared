"""U04a unit: UI writer mapping against a recorded Radio response (A0 plan v7 §10.3 P07 / U04a, §9 WP6).

``tests/fixtures/A0_P07_radio_response_983a603.json`` holds 12 requests that Radio's app answered
in process (Coverage, rf-log / Batch Point, Footprint), recorded from Radio ``983a603`` with Shared
``50c8519``. It is a recording, not an oracle: this test checks that the UI's own mapping and
writers put each recorded value in the right CSV column, and nothing about the physics. U04b
compares fresh exports with the independent full-precision oracle.

The transport (``engine_client._post_async``) is the only stub. The client mapping, the CLI
timestep functions and the real writers run.
"""

import csv
import datetime as dt
import hashlib
import json
import types
from pathlib import Path

import pytest

import cli_engine
import csv_writers
import engine_client

FIXTURE = Path(__file__).parent / "fixtures" / "A0_P07_radio_response_983a603.json"
FIXTURE_SHA256 = "ee06c8aab3b14b6ce4fbc599c835c505f3b299751ed48e673f05a1da92da6f7d"
RADIO_COMMIT = "983a6031c4c43dd73b9ab6dc37b8e288ec8545fe"
SHARED_COMMIT = "50c851931979bd13e67991f19e9f07be73650908"

COVERAGE_IDS = [
    "coverage-alpha-wins",
    "coverage-bravo-wins",
    "coverage-pfd-on",
    "coverage-pfd-off",
    "coverage-earth-fixed",
    "coverage-digital-fixed",
    "coverage-digital-auto",
]
POINT_IDS = ["rf-log-two-winners", "rf-log-null-velocity", "rf-log-earth-fixed", "rf-log-digital-auto"]

# Recorded Radio coverage key -> coverage_grid.csv header (the writer renames some of them).
COVERAGE_NUMERIC = {
    "lat": "grid_lat",
    "lon": "grid_lon",
    "sat_lat": "sat_lat",
    "sat_lon": "sat_lon",
    "sat_alt": "sat_alt_km",
    "distance_km": "distance_km",
    "elevation_deg": "elevation_deg",
    "azimuth_deg": "azimuth_deg",
    "off_axis_deg": "off_axis_deg",
    "fspl": "fspl_db",
    "pattern_db": "pattern_db",
    "clutter": "clutter_db",
    "atm_total_db": "atm_total_db",
    "atm_rain_db": "atm_rain_db",
    "atm_gas_db": "atm_gas_db",
    "atm_cloud_db": "atm_cloud_db",
    "atm_scint_db": "atm_scint_db",
    "additional_losses_db": "additional_losses_db",
    "polarization_loss_db": "polarization_loss_db",
    "rx_dbm": "received_power_dbm",
    "cn0_db_hz": "cn0_db_hz",
    "cn_db": "cn_db",
    "g_over_t_db_per_k": "g_over_t_db_per_k",
    "doppler_hz": "doppler_hz",
    "eb_n0_db": "eb_n0_db",
    "symbol_rate_baud": "symbol_rate_baud",
    "pfd_ref_bw_hz": "pfd_ref_bw_hz",
    "serving_sat_pfd_dbw_m2": "serving_sat_pfd_dbw_m2",
    "pfd_atm_dbw_m2": "pfd_atm_dbw_m2",
    "pfd_ref_dbw_m2": "pfd_ref_dbw_m2",
    "pfd_limit_dbw_m2": "pfd_limit_dbw_m2",
    "pfd_margin_db": "pfd_margin_db",
    "mcs_index": "mcs_index",
    "peak_data_rate_bps": "peak_data_rate_bps",
}
COVERAGE_TEXT = {
    "sat_id": "sat_id",
    "sat_name": "sat_name",
    "clutter_class": "clutter_class",
    "no_coverage_reason": "no_coverage_reason",
    "modulation": "modulation",
    "pfd_limit_band": "pfd_limit_band",
}
COVERAGE_HEADER = [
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
EARTH_FIXED_COLUMNS = [
    "assignment_index",
    "pointing_mode",
    "serving_target_id",
    "serving_target",
    "serving_target_index",
    "target_lat",
    "target_lon",
    "target_alt_km",
    "steering_deg",
    "target_elevation_deg",
    "in_for",
    "serving_satellite_present",
    "serving_beam_idle",
]
# BER cells are written in scientific notation; compared relatively.
COVERAGE_BER = {"ber": "ber", "ber_coded": "ber_coded"}


@pytest.fixture(scope="module")
def recording():
    raw = FIXTURE.read_bytes()
    # Line endings are normalised first: a Windows checkout may turn the file's LF into CRLF.
    digest = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
    assert digest == FIXTURE_SHA256, "fixture changed: re-record and update the SHA-256"
    data = json.loads(raw)
    return {"provenance": data["provenance"], "cases": {c["id"]: c for c in data["cases"]}}


@pytest.fixture
def radio(monkeypatch, recording):
    """Answer the next Radio call with a recorded case's result. Only the transport is replaced."""
    current: dict = {}

    def fake_post_async(url, path, payload, **_kwargs):
        assert path == current["case"]["route"], (path, current["case"]["route"])
        current["sent"] = payload
        return current["case"]["result"]

    monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(engine_client, "is_radio_available", lambda *a, **k: True)
    monkeypatch.setattr(engine_client, "_post_async", fake_post_async)

    def use(case_id):
        current["case"] = recording["cases"][case_id]
        return current

    return use


def _read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _close(cell, expected, tol):
    if expected is None:
        return cell == ""
    return cell != "" and abs(float(cell) - float(expected)) <= tol


def test_fixture_provenance(recording):
    prov = recording["provenance"]
    assert prov["radio_commit"] == RADIO_COMMIT
    assert prov["shared_commit"] == SHARED_COMMIT
    assert prov["shared_install"]["vcs_info"]["commit_id"] == SHARED_COMMIT
    assert sorted(recording["cases"]) == sorted(COVERAGE_IDS + POINT_IDS + ["footprint-centre"])
    for case in recording["cases"].values():
        assert case["http_status"] == 202 and case["job_status"] == "COMPLETED"


def _coverage_rows(radio, case_id, tmp_path, *, first_doppler_hz=None):
    current = radio(case_id)
    case = current["case"]
    if first_doppler_hz is not None:
        result = case["result"]
        first, *rest = result["points"]
        case = {**case, "result": {**result, "points": [{**first, "doppler_hz": first_doppler_hz}, *rest]}}
        current["case"] = case
    iso = "2026-11-27T06:00:00+00:00"
    state = types.SimpleNamespace(precomputed_positions={iso: [{"id": s["id"]} for s in case["request"]["satellites"]]})
    timestep = cli_engine.compute_coverage_timestep(
        state,
        dt.datetime.fromisoformat(iso),
        case["request"]["rf"],
        {"lat": 45.0, "lon": 30.0, "side_length_km": 200.0, "granularity_km": 50.0},
        None,
    )
    out = tmp_path / "coverage_grid.csv"
    csv_writers.write_coverage_grid_csv([timestep], out)
    return case, _read_csv(out)


def _key(lat, lon):
    return (round(float(lat), 5), round(float(lon), 5))


@pytest.mark.parametrize("case_id", COVERAGE_IDS)
def test_coverage_writer_maps_every_recorded_field(radio, tmp_path, case_id):
    case, rows = _coverage_rows(radio, case_id, tmp_path)
    recorded = case["result"]["points"]
    assert len(recorded) == 25 and len(rows) == 25
    for row, point in zip(rows, recorded, strict=True):
        assert _key(row["grid_lat"], row["grid_lon"]) == _key(point["lat"], point["lon"])
        assert row["timestamp"] == "2026-11-27T06:00:00.000Z"
        for src, header in COVERAGE_NUMERIC.items():
            assert _close(row[header], point.get(src), 0.0051), (case_id, src, row[header], point.get(src))
        for src, header in COVERAGE_TEXT.items():
            assert row[header] == ("" if point.get(src) is None else str(point[src])), (case_id, src)
        for src, header in COVERAGE_BER.items():
            expected = point.get(src)
            assert (
                (row[header] == "") if expected is None else abs(float(row[header]) - expected) <= abs(expected) * 1e-5
            )


def test_coverage_second_listed_satellite_wins_and_keeps_its_name(radio, tmp_path):
    _case, alpha = _coverage_rows(radio, "coverage-alpha-wins", tmp_path)
    assert {r["sat_id"] for r in alpha} == {"A0-ALPHA"}
    assert {r["sat_name"] for r in alpha} == {"Alpha (near in case 1)"}
    _case, bravo = _coverage_rows(radio, "coverage-bravo-wins", tmp_path)
    assert {r["sat_id"] for r in bravo} == {"A0-BRAVO"}
    assert {r["sat_name"] for r in bravo} == {"Bravo (near in case 2)"}
    centre = next(r for r in bravo if _key(r["grid_lat"], r["grid_lon"]) == (45.0, 30.0))
    assert abs(float(centre["received_power_dbm"]) - (-66.31)) < 0.01


def test_coverage_pfd_on_fills_and_off_blanks_the_pfd_cells(radio, tmp_path):
    _case, on = _coverage_rows(radio, "coverage-pfd-on", tmp_path)
    _case, off = _coverage_rows(radio, "coverage-pfd-off", tmp_path)
    for header in ("pfd_limit_dbw_m2", "pfd_margin_db", "pfd_ref_dbw_m2", "pfd_limit_band"):
        assert all(r[header] != "" for r in on), header
    for header in ("pfd_limit_dbw_m2", "pfd_margin_db", "pfd_ref_dbw_m2"):
        assert all(r[header] == "" for r in off), header


def test_coverage_digital_link_cells(radio, tmp_path):
    _case, fixed = _coverage_rows(radio, "coverage-digital-fixed", tmp_path)
    _case, auto = _coverage_rows(radio, "coverage-digital-auto", tmp_path)
    assert {r["modulation"] for r in fixed} == {"QPSK"}
    assert all(r["mcs_index"] == "" for r in fixed)
    assert {r["mcs_index"] for r in auto} == {"27"}
    assert {r["modulation"] for r in auto} == {"256QAM"}


def test_coverage_earth_fixed_points_still_map(radio, tmp_path):
    case, rows = _coverage_rows(radio, "coverage-earth-fixed", tmp_path)
    assert case["result"]["pointing_mode"] == "earth_fixed"
    assert {r["sat_id"] for r in rows} == {p["sat_id"] for p in case["result"]["points"]}
    centre = next(r for r in rows if _key(r["grid_lat"], r["grid_lon"]) == (45.0, 30.0))
    assert centre["assignment_index"] == "0" and centre["pointing_mode"] == "earth_fixed"
    assert centre["serving_target_id"] == "TGT-1" and centre["serving_target"] == "Target one"
    assert centre["serving_target_index"] == "0"
    assert centre["in_for"] == "true" and centre["serving_satellite_present"] == "true"
    for row, point in zip(rows, case["result"]["points"], strict=True):
        for key in ("target_lat", "target_lon", "target_alt_km", "steering_deg", "target_elevation_deg"):
            assert _close(row[key], point[key], 0.0051), (key, row[key], point[key])


@pytest.mark.parametrize("case_id", POINT_IDS)
def test_point_batch_csv_equals_the_recorded_rows(radio, tmp_path, case_id):
    current = radio(case_id)
    case = current["case"]
    request = case["request"]
    state = cli_engine.ConstellationState(sat_payload=request["satellites"])
    out = cli_engine.run_point_analysis(
        state,
        {},
        request["rf_params"],
        {"lat": request["ground_lat_deg"], "lon": request["ground_lon_deg"], "min_el": 10.0},
        tmp_path,
    )
    with open(out, newline="", encoding="utf-8") as fh:
        written = list(csv.reader(fh))
    recorded = case["result"]
    assert written[0] == recorded["columns"]
    # csv writes None as an empty cell and every other value as its text; nothing is reformatted.
    assert written[1:] == [["" if cell is None else str(cell) for cell in row] for row in recorded["rows"]]
    assert current["sent"]["satellites"] == request["satellites"]


def test_point_two_winners_rank_one_changes_between_timesteps(radio, tmp_path):
    case = radio("rf-log-two-winners")["case"]
    rows = case["result"]["rows"]
    columns = case["result"]["columns"]
    first = {
        r[columns.index("timestamp")]: r[columns.index("sat_id")] for r in rows if int(r[columns.index("rank")]) == 1
    }
    assert sorted(first.values()) == ["A0-ALPHA", "A0-BRAVO"]
    assert list(first.values()) == ["A0-ALPHA", "A0-BRAVO"]


def test_point_null_velocity_row_has_power_and_blank_doppler(radio, tmp_path):
    case = radio("rf-log-null-velocity")["case"]
    columns = case["result"]["columns"]
    row = case["result"]["rows"][0]
    assert row[columns.index("received_power_dbm")] != ""
    assert row[columns.index("doppler_hz")] == ""


def test_footprint_writer_maps_the_wgs84_nadir_centre(radio, tmp_path):
    current = radio("footprint-centre")
    case = current["case"]
    iso = "2026-11-27T06:00:00+00:00"
    sat = case["request"]["satellites"][0]
    state = types.SimpleNamespace(precomputed_positions={iso: [dict(sat)]})
    timestep = cli_engine.compute_footprint_timestep(
        state, dt.datetime.fromisoformat(iso), case["request"]["rf"], case["request"]["rx_power_threshold_dbm"]
    )
    out = tmp_path / "footprints.csv"
    csv_writers.write_footprint_csv(timestep["footprints"], timestep["timestamp"], out)
    (row,) = _read_csv(out)
    fp = case["result"]["footprints"][0]
    assert row["sat_id"] == "A0-FP" and row["sat_name"] == "Footprint 45N"
    assert abs(float(row["nadir_lat"]) - fp["nadir_lat"]) < 5e-7
    assert abs(float(row["nadir_lat"]) - 45.0153) < 5e-5  # the radial hit, not the sub-satellite latitude
    assert abs(float(row["nadir_lon"]) - fp["nadir_lon"]) < 5e-7
    assert abs(float(row["nadir_rx_power_dbm"]) - fp["nadir_rx_power_dbm"]) < 0.0051
    assert float(row["footprint_area_km2"]) == round(fp["footprint_area_km2"])
    assert float(row["rx_power_threshold_dbm"]) == -110.0
    assert row["has_footprint"] == "true"


@pytest.mark.parametrize("case_id", COVERAGE_IDS)
def test_coverage_header_is_the_same_ordered_list_for_every_setting(radio, tmp_path, case_id):
    """PFD on or off, Digital Link fixed or Auto: the ordered columns do not change.

    EarthFixed adds its own block of columns before ``no_coverage_reason``, as the writer has always done.
    """
    _case, rows = _coverage_rows(radio, case_id, tmp_path)
    expected = list(COVERAGE_HEADER)
    if case_id == "coverage-earth-fixed":
        at = expected.index("no_coverage_reason")
        expected[at:at] = EARTH_FIXED_COLUMNS
    assert list(rows[0].keys()) == expected


def test_coverage_writer_blanks_a_non_finite_doppler_with_computable_power(radio, tmp_path):
    case = radio("coverage-alpha-wins")["case"]
    points = [dict(p) for p in case["result"]["points"][:3]]
    for point, doppler in zip(points, (float("nan"), float("inf"), None)):
        point["doppler_hz"] = doppler
    out = tmp_path / "coverage_grid.csv"
    csv_writers.write_coverage_grid_csv([{"time_iso": "2026-11-27T06:00:00+00:00", "grid": points}], out)
    rows = _read_csv(out)
    assert [r["doppler_hz"] for r in rows] == ["", "", ""]
    assert all(r["received_power_dbm"] != "" for r in rows)


def test_coverage_writer_keeps_nonzero_signed_doppler(radio, tmp_path):
    _case, rows = _coverage_rows(radio, "coverage-alpha-wins", tmp_path, first_doppler_hz=-123.45)
    assert rows[0]["doppler_hz"] == "-123.45"
