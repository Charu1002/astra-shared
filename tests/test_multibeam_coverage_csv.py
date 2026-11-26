"""GEO multi-beam runs write one coverage_grid.csv (spec of 22 Nov 2026, plan v7 §9.2).

Coverage route tests: T1-T4, T6, T9, T12, T13, X2, X4, X6, X9, X10, X13, X14, X16-X18,
X21, X24. Footprint route tests: T5, T6, T16, X20 (T5's save check), X24, X26. CLI run_multibeam_cinr: T6, T7,
X3, X15. Save, load and run folders: T10, X5, X8. Writer: X7, X11. Route-level sat_name of
every coverage run: T17. The T4 rule for the UI writer on four fixed points. The multi-beam engine is stubbed;
satellite positions come from the real GEO path unless a test needs a fixed position. Each test runs in its own projects
folder, so the files checked are the ones the route itself wrote and published.
"""

from __future__ import annotations

import copy
import csv
import json
import math
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import test_save_project_run_binding as save_binding
from astra_shared import live_source_store
from multibeam_coverage_oracle import NEW_HEADER, expected_new_rows, is_masked, legacy_rows
from test_cli import _mock_constellation_geo_positions_http, _mock_multibeam_cinr_http

import cli_config
import cli_engine
import satellite_planner as sp
from cli_config import load_config
from csv_writers import build_multibeam_coverage_points, write_coverage_grid_csv
from engine_client import GridResult

FIXTURES = Path(__file__).resolve().parent / "baselines" / "multibeam_coverage_csv_v1"
LEGACY_COVERAGE = (FIXTURES / "legacy_coverage.csv.txt").read_text(encoding="utf-8")
LEGACY_FOOTPRINT = (FIXTURES / "legacy_footprint.csv.txt").read_text(encoding="utf-8")

BOUNDS = {"min_lat": 11.0, "max_lat": 13.0, "min_lon": 76.0, "max_lon": 78.0}
# Spec T4 (P3-3): no cell of any row holds -999.00 or -999.000000; -1.00 is forbidden
# only in a row without a serving satellite (a served row can hold a real -1.00).
PLACEHOLDERS = ("-999.00", "-999.000000")
NO_SERVING_PLACEHOLDERS = (*PLACEHOLDERS, "-1.00")
ATM = ("atm_total_db", "atm_rain_db", "atm_gas_db", "atm_cloud_db", "atm_scint_db")
BEAM_CELLS = ("serving_beam", "serving_freq_group", "i_dbm", "cinr_db", "serving_beam_pfd_dbw_m2")

# The fixture project (README): GEO-1 at 64 E, three beams over Japan, losses 2.0 / 0.5.
FIXTURE_BEAMS = [
    {"label": "Fukuoka", "target_lat": 33.59, "target_lon": 130.40, "freq_group": 1},
    {"label": "Nagoya", "target_lat": 35.18, "target_lon": 136.91, "freq_group": 2},
    {"label": "Kagoshima", "target_lat": 31.60, "target_lon": 130.55, "freq_group": 1},
]


def coverage_params(**overrides) -> dict:
    params = {
        "const_mode": "geo",
        "analysis_mode": "coverage",
        "geo_source": "manual",
        "geo_satellites_json": json.dumps([{"name": "GEO-1", "lon": 64.0, "inc": 0.0}]),
        "multibeam_enabled": "1",
        "multibeam_json": json.dumps(FIXTURE_BEAMS),
        "freq_reuse_factor": "2",
        "multibeam_bandwidth_mhz": "500",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "eirp": "70",
        "rx_gain": "0",
        "frequency": "12",
        "beamwidth": "3",
        "additional_losses_db": "2.0",
        "polarization_loss_db": "0.5",
        "cov_lat": "33",
        "cov_lon": "134",
        "cov_side": "1000",
        "grid_granularity": "100",
        "min_el_deg": "10",
        "step_s": "60",
        "epoch": "2026-11-23T04:00:00Z",
        "prepare": "1",
    }
    params.update(overrides)
    return params


# --- engine points --------------------------------------------------------------------

_NUMBER_KEYS = {
    "grid_lat": "lat",
    "grid_lon": "lon",
    "distance_km": "distance_km",
    "elevation_deg": "elevation_deg",
    "azimuth_deg": "azimuth_deg",
    "off_axis_deg": "off_axis_deg",
    "fspl_db": "fspl",
    "pattern_db": "pattern_db",
    "clutter_db": "clutter",
    "c_dbm": "c_dbm",
    "i_dbm": "i_dbm",
    "n_dbm": "n_dbm",
    "cinr_db": "cinr_db",
    "received_power_dbm": "rx",
    "cn0_db_hz": "cn0_db_hz",
    "cn_db": "cn_db",
    "g_over_t_db_per_k": "g_over_t_db_per_k",
    "eb_n0_db": "eb_n0_db",
    "ber": "ber",
    "ber_coded": "ber_coded",
    "symbol_rate_baud": "symbol_rate_baud",
    "pfd_ref_bw_hz": "pfd_ref_bw_hz",
    "pfd_dbw_m2": "pfd_dbw_m2",
    "pfd_atm_dbw_m2": "pfd_atm_dbw_m2",
    "pfd_ref_dbw_m2": "pfd_ref_dbw_m2",
    "pfd_limit_dbw_m2": "pfd_limit_dbw_m2",
    "pfd_margin_db": "pfd_margin_db",
    "serving_beam_pfd_dbw_m2": "serving_beam_pfd_dbw_m2",
    "mcs_index": "mcs_index",
    "peak_data_rate_bps": "peak_data_rate_bps",
}
_TEXT_KEYS = {"serving_beam": "serving_beam", "clutter_class": "clutter_class", "modulation": "modulation"}


def engine_points_from_legacy(legacy_text: str) -> list[dict]:
    """The engine points an old multibeam_cinr.csv was written from (README: T2 rebuilds them)."""
    points = []
    for row in legacy_rows(legacy_text):
        point = {
            key: (float(row[column]) if row[column] != "" else None)
            for column, key in _NUMBER_KEYS.items()
            if column in row
        }
        point.update({key: (row[column] or None) for column, key in _TEXT_KEYS.items() if column in row})
        if "clutter_db" not in row:
            # The old Footprint writer left the clutter columns out; the engine sends
            # clutter 0.0 and clutter_class None with clutter off (plan §3.7 E-1, E-3).
            point["clutter"] = 0.0
            point["clutter_class"] = None
        point["serving_freq_group"] = int(row["serving_freq_group"])
        point["pfd_limit_band"] = row["pfd_limit_band"] or None
        per_beam = row["per_beam_pfd_dbw_m2"]
        point["per_beam_pfd_dbw_m2"] = [float(v) for v in per_beam.split(";")] if per_beam else None
        points.append(point)
    return points


def legacy_satellite(legacy_text: str) -> dict:
    """The satellite position the old file holds (one GEO satellite for every row)."""
    first = legacy_rows(legacy_text)[0]
    return {
        "id": "geo-slot-0",
        "canonical_sat_id": "geo-slot-0",
        "name": "GEO-1",
        "lat": float(first["sat_lat"]),
        "lon": float(first["sat_lon"]),
        "alt_km": float(first["sat_alt_km"]),
        "motion": "static_geo",
    }


def served(lat=33.0, lon=134.0, **overrides) -> dict:
    point = {
        "lat": lat,
        "lon": lon,
        "serving_beam": "B1",
        "serving_freq_group": 1,
        "distance_km": 38000.0,
        "elevation_deg": 30.0,
        "azimuth_deg": 250.0,
        "off_axis_deg": 0.5,
        "fspl": 205.6,
        "pattern_db": -0.4,
        "clutter": 0.0,
        "clutter_class": None,
        "c_dbm": -95.12,
        "i_dbm": -110.0,
        "n_dbm": -90.0,
        "cinr_db": 4.88,
        "rx": -95.12,
        "cn0_db_hz": 78.2,
        "cn_db": -5.12,
        "g_over_t_db_per_k": -24.624,
    }
    point.update(overrides)
    return point


def masked(lat=33.0, lon=135.0, elevation_deg=3.0, **overrides) -> dict:
    point = served(
        lat,
        lon,
        elevation_deg=elevation_deg,
        c_dbm=-999.0,
        i_dbm=-999.0,
        cinr_db=-999.0,
        rx=-999.0,
        cn0_db_hz=None,
        cn_db=None,
    )
    point.update(overrides)
    return point


# --- harness --------------------------------------------------------------------------


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Drive /globe prepare for a GEO multi-beam Coverage run with a stubbed engine."""
    projects = tmp_path / "projects"
    monkeypatch.setattr(sp, "PROJECTS_DIR", projects)
    calls = {}

    def _run(user, points, *, positions=None, params=None, counts=None, expect_ready=True):
        engine_grid = [dict(p) for p in points]
        calls["engine_grid"] = engine_grid
        calls["engine_grid_copy"] = copy.deepcopy(engine_grid)

        def fake_engine(**kwargs):
            calls["request"] = kwargs
            return GridResult(engine_grid, dict(BOUNDS), None, counts)

        monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", fake_engine)
        if positions is not None:
            monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *a, **k: [dict(p) for p in positions])
        sp._USER_STATES.pop(user, None)
        with sp.APP.test_client() as client:
            with client.session_transaction() as session:
                session["user"] = {"sub": user}
            response = client.get("/globe", query_string=params or coverage_params())
        body = response.get_json()
        if expect_ready:
            assert response.status_code == 200, body
            assert body.get("ready") is True, body
        current = projects / user / "Current"
        run_dir = current / "runs" / body["run_id"] if body and body.get("run_id") else None
        return {"body": body, "current": current, "run_dir": run_dir, "user": user, **calls}

    return _run


def read_csv(path: Path) -> tuple[list[str], list[dict]]:
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    return rows[0], [dict(zip(rows[0], row)) for row in rows[1:]]


def run_rows(result) -> tuple[list[str], list[dict]]:
    return read_csv(result["run_dir"] / "coverage_grid.csv")


# --- T1-T4, T6: the file and its rows --------------------------------------------------


def test_t1_header_is_appendix_a_and_no_multibeam_cinr_csv_is_written(run):
    result = run("mb-t1", [served(), masked()])

    for folder in (result["current"], result["run_dir"]):
        header, _rows = read_csv(folder / "coverage_grid.csv")
        assert header == NEW_HEADER
        assert {"c_dbm", "pfd_dbw_m2", "per_beam_pfd_dbw_m2"}.isdisjoint(header)
        assert not (folder / "multibeam_cinr.csv").exists()
        assert (folder / "coverage_grid.meta.json").is_file()
    assert any("Wrote coverage_grid.csv (2 rows)" in m for m in sp.get_user_state("mb-t1").progress.messages)


def test_t2_fixture_points_give_the_oracle_rows(run):
    points = engine_points_from_legacy(LEGACY_COVERAGE)
    result = run("mb-t2", points, positions=[legacy_satellite(LEGACY_COVERAGE)])

    header, rows = run_rows(result)
    expected = expected_new_rows(
        LEGACY_COVERAGE,
        sat_id="geo-slot-0",
        sat_name="GEO-1",
        min_el_deg=10.0,
        additional_losses_db=2.0,
        polarization_loss_db=0.5,
    )
    assert header == NEW_HEADER
    assert len(rows) == len(expected) == 39
    for row, want in zip(rows, expected):
        assert row["timestamp"] == "2026-11-23T04:00:00.000Z"
        assert {k: v for k, v in row.items() if k != "timestamp"} == {k: v for k, v in want.items() if k != "timestamp"}
    served_rows = [r for r in rows if r["no_coverage_reason"] == ""]
    assert len(served_rows) == 5
    assert all(r["sat_id"] == "geo-slot-0" and r["sat_name"] == "GEO-1" for r in served_rows)
    assert all(r[c] == "0.00" for r in served_rows for c in ATM)
    assert all(r[c] == "" for r in rows for c in ("doppler_hz", "polygon_id", "polygon_name"))
    assert all(r["effective_granularity_km"] == "" for r in rows)


def test_t3_carrier_power_is_the_received_power(run):
    legacy = legacy_rows(LEGACY_COVERAGE)
    assert all(old["c_dbm"] == old["received_power_dbm"] for old in legacy)

    result = run("mb-t3", engine_points_from_legacy(LEGACY_COVERAGE), positions=[legacy_satellite(LEGACY_COVERAGE)])

    _header, rows = run_rows(result)
    for old, new in zip(legacy, rows):
        assert new["received_power_dbm"] == ("" if is_masked(old) else old["c_dbm"])


def test_t4_masked_rows_follow_appendix_b(run):
    legacy = legacy_rows(LEGACY_COVERAGE)
    result = run("mb-t4", engine_points_from_legacy(LEGACY_COVERAGE), positions=[legacy_satellite(LEGACY_COVERAGE)])

    _header, rows = run_rows(result)
    masked_rows = [r for r in rows if r["no_coverage_reason"]]
    assert len(masked_rows) == sum(is_masked(old) for old in legacy) == 34
    served_row = next(r for r in rows if not r["no_coverage_reason"])
    for row in masked_rows:
        assert row["no_coverage_reason"] == "no_visible_satellite"
        assert row["sat_id"] == "NO_VISIBLE_SAT"
        assert row["timestamp"] == "2026-11-23T04:00:00.000Z"
        for column in (
            "sat_name",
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
            *ATM,
            "received_power_dbm",
            "cn0_db_hz",
            "cn_db",
            "doppler_hz",
            *BEAM_CELLS,
            "mcs_index",
            "peak_data_rate_bps",
        ):
            assert row[column] == "", column
        for column in ("additional_losses_db", "polarization_loss_db", "g_over_t_db_per_k", "n_dbm"):
            assert row[column] == served_row[column], column
    for row in rows:
        if not row["no_coverage_reason"]:
            assert row["cinr_db"] != ""
        forbidden = NO_SERVING_PLACEHOLDERS if row["no_coverage_reason"] else PLACEHOLDERS
        assert not any(cell in forbidden for cell in row.values())


def test_t4_clutter_masked_point_above_the_mask_has_no_finite_link(run):
    result = run("mb-t4-clutter", [served(), masked(elevation_deg=25.0)])

    _header, rows = run_rows(result)
    assert rows[1]["sat_id"] == ""
    assert rows[1]["no_coverage_reason"] == "no_finite_link"
    assert rows[1]["received_power_dbm"] == ""
    assert rows[0]["sat_id"] == "geo-slot-0"


def test_t6_losses_are_the_values_sent_in_every_row(run):
    result = run("mb-t6", [served(), masked()])

    _header, rows = run_rows(result)
    assert result["request"]["additional_losses_db"] == 2.0
    assert result["request"]["polarization_loss_db"] == 0.5
    assert [(r["additional_losses_db"], r["polarization_loss_db"]) for r in rows] == [("2.00", "0.50")] * 2


# --- T9, T12, T13 ---------------------------------------------------------------------


def test_t9_the_engine_grid_and_the_payload_are_not_changed(run):
    result = run("mb-t9", [served(), masked()])

    assert result["engine_grid"] == result["engine_grid_copy"]
    us = sp.get_user_state("mb-t9")
    payload = us.progress.prepared_coverage_by_run[result["body"]["run_id"]]["payload"]
    added = {"sat_name", "no_coverage_reason", "additional_losses_db", "polarization_loss_db", *ATM}
    assert len(payload["grid"]) == 2
    for point, engine_point in zip(payload["grid"], result["engine_grid"]):
        assert added.isdisjoint(point)
        assert point.get("sat_id") != "NO_VISIBLE_SAT"
        # The browser grid has no c_dbm: the pop-up's carrier is the point's rx (rx == c_dbm).
        assert "c_dbm" in engine_point and "c_dbm" not in point
        assert point["rx"] == engine_point["rx"]


def test_t9_footprint_cinr_grid_is_the_engine_grid(footprint):
    result = footprint("fp-t9", [served(), masked()])

    stored = sp.get_user_state("fp-t9").multibeam_footprint_data["cinr_grid"]
    assert stored == result["engine_grid_copy"]


def _stub_preset_clip(monkeypatch, keep):
    """A country preset whose boundary keeps the points `keep` accepts (shapely is not needed)."""
    boundary = {"type": "FeatureCollection", "features": []}
    monkeypatch.setattr(sp, "load_country_boundary", lambda *a, **k: boundary)
    monkeypatch.setattr(sp, "_preset_boundary_shape", lambda *a, **k: "shape")
    clipped = []

    def fake_filter(timesteps, shape, *, label, step_km=None, warn=None):
        assert shape == "shape"
        out = [{**ts, "grid": [p for p in ts["grid"] if keep(p)]} for ts in timesteps]
        clipped.append(out)
        return out, sum(len(ts["grid"]) for ts in out)

    monkeypatch.setattr(sp, "filter_preset_csv_timesteps", fake_filter)
    return clipped


def test_t12_preset_boundary_clips_the_csv_not_the_payload(run, monkeypatch):
    clipped = _stub_preset_clip(monkeypatch, keep=lambda p: p["lon"] < 135.5)
    points = [served(lon=134.0), masked(lon=135.0), served(lon=136.0), masked(lon=137.0)]

    result = run("mb-t12", points, params=coverage_params(country="japan"))

    _header, rows = run_rows(result)
    assert len(clipped) == 1
    assert [r["grid_lon"] for r in rows] == ["134.000000", "135.000000"]
    payload = sp.get_user_state("mb-t12").progress.prepared_coverage_by_run[result["body"]["run_id"]]["payload"]
    assert len(payload["grid"]) == 4


def test_t12_nothing_inside_the_boundary_writes_the_header_only(run, monkeypatch):
    _stub_preset_clip(monkeypatch, keep=lambda p: False)

    result = run("mb-t12-empty", [served(), masked()], params=coverage_params(country="japan"))

    header, rows = run_rows(result)
    assert header == NEW_HEADER
    assert rows == []


def test_t13_beam_label_is_written_as_text(run):
    beams = [{"label": "-Mumbai", "target_lat": 19.07, "target_lon": 72.88, "freq_group": 1}]
    points = [served(serving_beam="-Mumbai"), served(lon=135.0, serving_beam="-Mumbai")]

    result = run("mb-t13", points, params=coverage_params(multibeam_json=json.dumps(beams), freq_reuse_factor="1"))

    _header, rows = run_rows(result)
    assert [r["serving_beam"] for r in rows] == ["'-Mumbai", "'-Mumbai"]


# --- X: ids, epoch, satellite sources --------------------------------------------------


@pytest.mark.parametrize(
    "satellite, sat_id",
    [
        ({"name": "GEO-1", "lon": 64.0, "inc": 0.0}, "geo-slot-0"),
        ({"id": "MY-GEO", "name": "GEO-1", "lon": 64.0, "inc": 0.0}, "MY-GEO"),
    ],
)
def test_x2_sat_id_is_the_canonical_id_never_the_name(run, satellite, sat_id):
    params = coverage_params(geo_satellites_json=json.dumps([satellite]))

    result = run(f"mb-x2-{sat_id}", [served(), masked()], params=params)

    _header, rows = run_rows(result)
    assert rows[0]["sat_id"] == sat_id
    assert rows[0]["sat_name"] == "GEO-1"
    assert rows[1]["sat_id"] == "NO_VISIBLE_SAT"


@pytest.mark.parametrize("name", [None, "", "   "], ids=["no-name", "empty", "spaces"])
def test_t17_multibeam_satellite_without_a_name_writes_its_sat_id_as_sat_name(run, name):
    """Spec D17 (P3-6): a served point whose satellite has no name gets its sat_id in
    sat_name, in a multi-beam file too."""
    satellite = legacy_satellite(LEGACY_COVERAGE)
    if name is None:
        del satellite["name"]
    else:
        satellite["name"] = name

    result = run(f"mb-t17-noname-{len(name or '')}-{name is None}", [served(), masked()], positions=[satellite])

    _header, rows = run_rows(result)
    assert (rows[0]["sat_id"], rows[0]["sat_name"]) == ("geo-slot-0", "geo-slot-0")
    assert (rows[1]["sat_id"], rows[1]["sat_name"]) == ("NO_VISIBLE_SAT", "")


def test_x4_epoch_with_an_offset_is_written_in_utc_and_two_runs_match(run):
    params = coverage_params(epoch="2026-11-23T09:30:00+05:30")

    first = run_rows(run("mb-x4-a", [served(), masked()], params=params))
    second = run_rows(run("mb-x4-b", [served(), masked()], params=params))

    assert [r["timestamp"] for r in first[1]] == ["2026-11-23T04:00:00.000Z"] * 2
    assert first == second


def test_x6_igso_satellite_gets_the_same_header_and_no_doppler(run):
    igso = {
        "id": "geo-slot-0",
        "canonical_sat_id": "geo-slot-0",
        "name": "IGSO-1",
        "lat": 12.5,
        "lon": 64.0,
        "alt_km": 35786.0,
        "vel_x": 0.5,
        "vel_y": -1.2,
        "vel_z": 2.1,
        "inc_deg": 29.0,
        "motion": "propagated",
    }
    params = coverage_params(geo_satellites_json=json.dumps([{"name": "IGSO-1", "lon": 64.0, "inc": 29.0}]))

    result = run("mb-x6", [served(), masked()], positions=[igso], params=params)

    header, rows = run_rows(result)
    assert header == NEW_HEADER
    assert [r["doppler_hz"] for r in rows] == ["", ""]
    assert rows[0]["sat_lat"] == "12.500000"
    assert rows[0]["sat_name"] == "IGSO-1"


def test_x9_single_beam_geo_route_is_unchanged(monkeypatch, tmp_path):
    """Multi-beam off: the single-beam writer path, with Doppler and no beam group."""
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(sp, "_publish_prepared_exports_to_run", lambda *a, **k: None)
    written = []
    real = sp.write_coverage_grid_csv

    def spy(*args, **kwargs):
        written.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(sp, "write_coverage_grid_csv", spy)
    monkeypatch.setattr(
        sp, "_radio_multibeam_cinr_http", lambda **k: pytest.fail("single-beam run reached the multi-beam engine")
    )
    single_beam = [
        {
            "lat": 33.0,
            "lon": 134.0,
            "sat_id": "geo-slot-0",
            "sat_name": "GEO-1",
            "sat_lat": 0.0,
            "sat_lon": 64.0,
            "sat_alt": 35786.0,
            "elevation_deg": 30.0,
            "rx": -95.0,
            "doppler_hz": 0.0,
        }
    ]
    monkeypatch.setattr(sp, "build_coverage_grid", lambda *a, **k: ([dict(p) for p in single_beam], dict(BOUNDS)))
    params = coverage_params(multibeam_enabled="0", duration_h="0")
    params.pop("multibeam_json")

    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": "mb-x9"}
        client.get("/globe", query_string=params)

    assert written, "the single-beam route wrote no coverage_grid.csv"
    assert all(not kwargs.get("include_multibeam") for kwargs in written)
    header, _rows = read_csv(tmp_path / "coverage_grid.csv")
    assert "serving_beam" not in header and "cinr_db" not in header
    assert "sat_name" in header and "doppler_hz" in header
    _header, rows = read_csv(tmp_path / "coverage_grid.csv")
    assert rows[0]["doppler_hz"] == "0.00"
    assert rows[0]["sat_name"] == "GEO-1"


def test_x10_point_without_rx_is_served_with_an_empty_power_cell(run):
    point = served()
    del point["rx"]

    result = run("mb-x10", [point])

    _header, rows = run_rows(result)
    assert rows[0]["sat_id"] == "geo-slot-0"
    assert rows[0]["received_power_dbm"] == ""
    assert rows[0]["no_coverage_reason"] == ""


def test_x13_geo_preset_gives_the_preset_slot_id_and_name(run):
    params = coverage_params(geo_source="preset", geo_preset="india_insat")
    params.pop("geo_satellites_json")

    result = run("mb-x13", [served(), masked()], params=params)

    _header, rows = run_rows(result)
    assert (rows[0]["sat_id"], rows[0]["sat_name"]) == ("geo-slot-0", "INSAT-3DR")


def test_x14_geo_live_gives_the_live_id_and_name(run, monkeypatch):
    live = {
        "id": "41752",
        "canonical_sat_id": "41752",
        "name": "INSAT-3DR",
        "lat": 0.01,
        "lon": 74.0,
        "alt_km": 35786.0,
        "motion": "propagated",
    }
    monkeypatch.setattr(sp, "build_live_coverage_constellation", lambda *a, **k: [dict(live)])
    params = coverage_params(geo_source="live", geo_category="100")
    params.pop("geo_satellites_json")

    result = run("mb-x14", [served(), masked()], positions=[live], params=params)

    _header, rows = run_rows(result)
    assert (rows[0]["sat_id"], rows[0]["sat_name"]) == ("41752", "INSAT-3DR")


# --- X: RF options ---------------------------------------------------------------------


def test_x16_earth_fixed_request_gets_no_earth_fixed_block(run):
    targets = [{"target_id": "T1", "label": "Tokyo", "target_lat": 35.7, "target_lon": 139.7, "target_alt_km": 0.0}]
    params = coverage_params(pointing_mode="earth_fixed", targets_json=json.dumps(targets))

    result = run("mb-x16", [served(), masked()], params=params)

    header, _rows = run_rows(result)
    assert header == NEW_HEADER
    assert "assignment_index" not in header


def test_x17_pfd_off_keeps_the_band_and_invents_no_pfd_cell(run):
    points = [served(pfd_limit_band="ku_fss"), masked(pfd_limit_band="ku_fss")]

    result = run("mb-x17", points, params=coverage_params(compute_pfd="0"))

    _header, rows = run_rows(result)
    assert result["request"]["rf_params"]["compute_pfd"] is False
    pfd_values = (
        "pfd_ref_bw_hz",
        "serving_sat_pfd_dbw_m2",
        "pfd_atm_dbw_m2",
        "pfd_ref_dbw_m2",
        "pfd_limit_dbw_m2",
        "pfd_margin_db",
        "serving_beam_pfd_dbw_m2",
    )
    for row in rows:
        assert row["pfd_limit_band"] == "ku_fss"
        assert all(row[c] == "" for c in pfd_values)


def test_x18_clutter_on_writes_the_engine_values_and_the_manifest_envelope(run):
    points = [served(clutter=3.21, clutter_class=50), masked()]
    params = coverage_params(clutter_mode="worldcover_p2108_p833", clutter_percentile="50")

    result = run("mb-x18", points, params=params, counts={"total": 2, "data_unavailable": 1})

    _header, rows = run_rows(result)
    assert (rows[0]["clutter_db"], rows[0]["clutter_class"]) == ("3.21", "50")
    assert (rows[1]["clutter_db"], rows[1]["clutter_class"]) == ("", "")
    manifest = json.loads((result["run_dir"] / "coverage_grid.meta.json").read_text(encoding="utf-8"))
    assert manifest["clutter"]["model"] == "worldcover_p2108_p833"
    assert [(n["code"], n["count"], n["total"]) for n in manifest["clutter"]["notices"]] == [
        ("clutter.data_unavailable", 1, 2)
    ]


def test_x21_automatic_mcs_leaves_masked_mcs_and_modulation_empty(run):
    points = [
        served(modulation="8PSK", mcs_index=5, peak_data_rate_bps=4e6, symbol_rate_baud=1e6),
        masked(modulation=None, mcs_index=None, peak_data_rate_bps=None, symbol_rate_baud=1e6),
    ]
    params = coverage_params(rf_schema_version="2", digital_link="1", mcs_selection="auto")

    result = run("mb-x21", points, params=params)

    _header, rows = run_rows(result)
    assert result["request"]["rf_params"]["mcs_selection"] == "auto"
    assert (rows[0]["modulation"], rows[0]["mcs_index"], rows[0]["peak_data_rate_bps"]) == ("8PSK", "5", "4000000.0")
    assert (rows[1]["modulation"], rows[1]["mcs_index"], rows[1]["peak_data_rate_bps"]) == ("", "", "")
    assert rows[1]["symbol_rate_baud"] == "1000000.000"


def test_x24_coverage_mask_decides_the_reason(run):
    """The engine is sent mask 15; a point at 12 deg with rx -999 is below it."""
    result = run("mb-x24", [served(), masked(elevation_deg=12.0)], params=coverage_params(min_el_deg="15"))

    _header, rows = run_rows(result)
    assert result["request"]["min_el_deg"] == 15.0
    assert rows[1]["no_coverage_reason"] == "no_visible_satellite"
    assert rows[1]["sat_id"] == "NO_VISIBLE_SAT"
    assert not math.isnan(float(rows[0]["cinr_db"]))


# --- Footprint route: T5, T6, T16, X20, X24 ---------------------------------------------

FOOTPRINTS = [
    {
        "sat_id": "GEO-1",
        "beam_label": "Fukuoka",
        "boundary": [[33.0, 130.0], [34.0, 130.0], [34.0, 131.0]],
        "has_footprint": True,
    }
]


def footprint_params(**overrides) -> dict:
    params = {
        "const_mode": "geo",
        "analysis_mode": "footprint",
        "geo_source": "manual",
        "geo_satellites_json": json.dumps([{"name": "GEO-1", "lon": 64.0, "inc": 0.0}]),
        "multibeam_enabled": "1",
        "multibeam_json": json.dumps(FIXTURE_BEAMS),
        "freq_reuse_factor": "2",
        "multibeam_bandwidth_mhz": "500",
        "rx_power_threshold_dbm": "-100",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "eirp": "70",
        "rx_gain": "0",
        "frequency": "12",
        "antenna_model": "gaussian",
        "beamwidth": "3",
        "additional_losses_db": "2.0",
        "polarization_loss_db": "0.5",
        "prepare": "1",
    }
    params.update(overrides)
    return params


@pytest.fixture
def footprint(monkeypatch, tmp_path):
    """Drive /footprint prepare for a GEO multi-beam run with stubbed engines."""
    projects = tmp_path / "projects"
    monkeypatch.setattr(sp, "PROJECTS_DIR", projects)
    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    calls = {"footprint_engine": 0}

    def _run(user, points, *, params=None, expect_redirect=True):
        engine_grid = [dict(p) for p in points]
        calls["engine_grid"] = engine_grid
        calls["engine_grid_copy"] = copy.deepcopy(engine_grid)

        def fake_footprint(*args, **kwargs):
            calls["footprint_engine"] += 1
            return {"footprints": copy.deepcopy(FOOTPRINTS), "clutter_counts": {"total": 0, "data_unavailable": 0}}

        def fake_cinr(**kwargs):
            calls["request"] = kwargs
            return GridResult(engine_grid, dict(BOUNDS))

        monkeypatch.setattr(sp, "_radio_footprint_http", fake_footprint)
        monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", fake_cinr)
        sp._USER_STATES.pop(user, None)
        client = sp.APP.test_client()
        with client.session_transaction() as session:
            session["user"] = {"sub": user}
        response = client.get("/footprint", query_string=params or footprint_params())
        result = {"response": response, "client": client, "current": projects / user / "Current", **calls}
        if expect_redirect:
            assert response.status_code == 302, response.get_data(as_text=True)
            run_id = parse_qs(urlparse(response.headers["Location"]).query)["run_id"][0]
            result["run_id"] = run_id
            result["run_dir"] = result["current"] / "runs" / run_id
        return result

    return _run


def test_t5_footprint_fixture_points_give_the_oracle_rows(footprint):
    result = footprint("fp-t5", engine_points_from_legacy(LEGACY_FOOTPRINT))

    expected = expected_new_rows(
        LEGACY_FOOTPRINT,
        sat_id="geo-slot-0",
        sat_name="GEO-1",
        min_el_deg=5.0,
        additional_losses_db=2.0,
        polarization_loss_db=0.5,
    )
    for folder in (result["current"], result["run_dir"]):
        header, rows = read_csv(folder / "coverage_grid.csv")
        assert header == NEW_HEADER
        assert not (folder / "multibeam_cinr.csv").exists()
        assert len(rows) == len(expected) == 858
        for row, want in zip(rows, expected):
            assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", row["timestamp"])
            assert {k: v for k, v in row.items() if k != "timestamp"} == {
                k: v for k, v in want.items() if k != "timestamp"
            }
        assert len({row["timestamp"] for row in rows}) == 1
    _header, rows = read_csv(result["run_dir"] / "coverage_grid.csv")
    for old, row in zip(legacy_rows(LEGACY_FOOTPRINT), rows):
        if float(old["elevation_deg"]) >= 5.0:
            assert row["no_coverage_reason"] == "" and row["sat_id"] == "geo-slot-0"
            assert (row["sat_name"], row["clutter_db"]) == ("GEO-1", "0.00")
        else:
            assert row["clutter_db"] == ""
    assert sum(1 for r in rows if not r["no_coverage_reason"]) == 801
    assert (result["run_dir"] / "multibeam_footprint.csv").is_file()
    assert result["engine_grid"] == result["engine_grid_copy"]


def test_t6_footprint_losses_are_the_values_sent_in_every_row(footprint):
    result = footprint("fp-t6", [served(), masked()])

    _header, rows = read_csv(result["run_dir"] / "coverage_grid.csv")
    assert result["request"]["additional_losses_db"] == 2.0
    assert result["request"]["polarization_loss_db"] == 0.5
    assert [(r["additional_losses_db"], r["polarization_loss_db"]) for r in rows] == [("2.00", "0.50")] * 2


def test_t16_footprint_first_satellite_id_of_129_characters_is_refused(footprint):
    satellites = [{"id": "A" * 129, "name": "GEO-1", "lon": 64.0, "inc": 0.0}]
    params = footprint_params(geo_satellites_json=json.dumps(satellites))

    result = footprint("fp-t16", [served()], params=params, expect_redirect=False)

    assert result["response"].status_code == 400
    assert "Invalid satellite id:" in result["response"].get_data(as_text=True)
    assert result["footprint_engine"] == 0
    assert "request" not in result
    assert not list(result["current"].rglob("coverage_grid.csv"))


@pytest.fixture
def save_env(monkeypatch, tmp_path):
    """The Save Project set-up of test_save_project_run_binding.py (its `env` fixture)."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("ASTRA_DATA_DIR", str(data_dir))
    live_source_store.init_schema()
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path / "projects")
    base_dir = tmp_path / "base"
    base_dir.mkdir()
    monkeypatch.setattr(sp, "BASE_DIR", base_dir)
    sp._USER_STATES.pop(save_binding.USER, None)
    sp._RUN_SETTINGS_BY_TOKEN.clear()
    sp._RUN_TOKEN_BY_RUN.clear()
    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": save_binding.USER}
        yield client, tmp_path
    sp._USER_STATES.pop(save_binding.USER, None)


def test_x20_footprint_save_keeps_coverage_grid_csv_and_its_manifest(save_env, monkeypatch):
    """T5 (spec P3-5) and X20: Save Project copies the Footprint run's coverage_grid.csv and
    its manifest coverage_grid.meta.json (D14) from its run folder."""
    client, tmp_path = save_env
    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(
        sp, "_radio_footprint_http", lambda *a, **k: {"footprints": copy.deepcopy(FOOTPRINTS), "clutter_counts": {}}
    )
    monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", lambda **k: GridResult([served(), masked()], dict(BOUNDS)))
    response = client.get("/footprint", query_string=footprint_params())
    assert response.status_code == 302, response.get_data(as_text=True)
    run_id = parse_qs(urlparse(response.headers["Location"]).query)["run_id"][0]
    save_binding._reserve(run_id, "footprint", save_binding._run_state("A", save_binding.EPOCH_A, 3.0, 41.0))

    save_binding._save(client, save_binding._payload("fp-x20-project", "footprint", run_id=run_id))

    project = save_binding._project(tmp_path, "fp-x20-project")
    header, rows = read_csv(project / "coverage_grid.csv")
    assert header == NEW_HEADER
    assert [r["sat_id"] for r in rows] == ["geo-slot-0", "NO_VISIBLE_SAT"]
    assert (project / "coverage_grid.meta.json").is_file()
    assert not (project / "multibeam_cinr.csv").exists()


STALE_POLYGON = {"id": "0b6f8a2e-4c1d-4f7a-9e2b-1a2b3c4d5e6f", "name": "Area", "results_stale": True}


def stale_warnings(progress):
    return [m for m in progress.get("messages", []) if "may not reflect" in m]


def test_x26_footprint_save_gives_no_polygon_stale_warning(save_env, monkeypatch):
    """Review C-2: a multi-beam Footprint run saves a coverage_grid.csv but records no
    polygons, so an edited Coverage polygon must not warn about that file."""
    client, tmp_path = save_env
    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(
        sp, "_radio_footprint_http", lambda *a, **k: {"footprints": copy.deepcopy(FOOTPRINTS), "clutter_counts": {}}
    )
    monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", lambda **k: GridResult([served(), masked()], dict(BOUNDS)))
    response = client.get("/footprint", query_string=footprint_params())
    assert response.status_code == 302, response.get_data(as_text=True)
    run_id = parse_qs(urlparse(response.headers["Location"]).query)["run_id"][0]
    save_binding._reserve(run_id, "footprint", save_binding._run_state("A", save_binding.EPOCH_A, 3.0, 41.0))
    sp.get_user_state(save_binding.USER).coverage_polygons = [dict(STALE_POLYGON)]

    _response, progress = save_binding._save(
        client, save_binding._payload("fp-x26-project", "footprint", run_id=run_id)
    )

    assert (save_binding._project(tmp_path, "fp-x26-project") / "coverage_grid.csv").is_file()
    assert stale_warnings(progress) == []


def test_x26_coverage_save_keeps_the_polygon_stale_warning(save_env):
    """The H9 warning still applies to a Coverage run's coverage_grid.csv."""
    client, tmp_path = save_env
    save_binding._reserve("covS", "coverage", save_binding._run_state("S", save_binding.EPOCH_A, 3.0, 41.0))
    folder = save_binding._run_folder(tmp_path, "covS", "S")
    (folder / "coverage_grid.csv").write_text("scope\nS\n", encoding="utf-8")
    sp.get_user_state(save_binding.USER).coverage_polygons = [dict(STALE_POLYGON)]

    _response, progress = save_binding._save(client, save_binding._payload("cov-x26", "coverage", run_id="covS"))

    assert (save_binding._project(tmp_path, "cov-x26") / "coverage_grid.csv").is_file()
    assert len(stale_warnings(progress)) == 1 and "'Area'" in stale_warnings(progress)[0]


def test_x24_footprint_mask_of_five_gives_no_finite_link_at_twelve_degrees(footprint):
    points = [
        served(),
        masked(elevation_deg=12.0),
        masked(lon=136.0, elevation_deg=4.0),
        masked(lon=137.0, elevation_deg=7.0),  # between the Footprint mask (5) and Coverage's default (10)
    ]
    result = footprint("fp-x24", points)

    _header, rows = read_csv(result["run_dir"] / "coverage_grid.csv")
    assert result["request"]["min_el_deg"] == 5.0
    assert (rows[1]["sat_id"], rows[1]["no_coverage_reason"]) == ("", "no_finite_link")
    assert (rows[2]["sat_id"], rows[2]["no_coverage_reason"]) == ("NO_VISIBLE_SAT", "no_visible_satellite")
    assert (rows[3]["sat_id"], rows[3]["no_coverage_reason"]) == ("", "no_finite_link")


# --- CLI run_multibeam_cinr: T6, T7, X3, X15 ---------------------------------------------

CLI_CONFIG = Path(__file__).resolve().parent / "configs" / "cli" / "multibeam_cinr_india_geo.json"


def run_cli_batch(monkeypatch, tmp_path, config, engine=_mock_multibeam_cinr_http):
    """run_batch with the GEO position and multi-beam engine stubs of test_cli.py."""
    sent = {}

    def capture(*args, **kwargs):
        sent.update(kwargs)
        return engine(*args, **kwargs)

    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", _mock_constellation_geo_positions_http)
    monkeypatch.setattr("multibeam_cinr_client._radio_multibeam_cinr_http", capture)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    return cli_engine.run_batch(config, out_dir), out_dir, sent


def test_t7_cli_multibeam_run_writes_coverage_grid_csv(monkeypatch, tmp_path):
    path, out_dir, _sent = run_cli_batch(monkeypatch, tmp_path, load_config(CLI_CONFIG))

    assert path == out_dir / "coverage_grid.csv"
    assert not (out_dir / "multibeam_cinr.csv").exists()
    header, rows = read_csv(path)
    assert header == NEW_HEADER
    assert [r["serving_beam"] for r in rows] == ["Mumbai", "Delhi", "Bangalore"]
    # The GUI writes the form name of the satellite and its slot id (T2, X2).
    assert {(r["sat_id"], r["sat_name"]) for r in rows} == {("geo-slot-0", "INSAT-4A")}
    assert {r["timestamp"] for r in rows} == {"2025-01-15T12:00:00.000Z"}
    assert (out_dir / "coverage_grid.meta.json").is_file()


def test_t6_cli_losses_are_the_values_sent_in_every_row(monkeypatch, tmp_path):
    config = load_config(CLI_CONFIG)
    config["rf"]["additional_losses_db"] = 2.0
    config["rf"]["polarization_loss_db"] = 0.5

    path, _out_dir, sent = run_cli_batch(monkeypatch, tmp_path, config)

    _header, rows = read_csv(path)
    assert (sent["additional_losses_db"], sent["polarization_loss_db"]) == (2.0, 0.5)
    assert [(r["additional_losses_db"], r["polarization_loss_db"]) for r in rows] == [("2.00", "0.50")] * 3


def _stub_cli_preset_clip(monkeypatch, keep):
    """A CLI country preset whose boundary keeps the points `keep` accepts (no shapely)."""
    boundary = {"type": "FeatureCollection", "features": []}
    monkeypatch.setattr(cli_config, "load_country_boundary", lambda *a, **k: boundary)
    monkeypatch.setattr(cli_engine, "boundary_bbox", lambda b: (70.0, 10.0, 80.0, 30.0))
    monkeypatch.setattr(cli_engine, "preset_boundary_shape", lambda b: "shape")

    def fake_filter(timesteps, shape, *, label, step_km=None, warn=None):
        assert shape == "shape"
        out = [{**ts, "grid": [p for p in ts["grid"] if keep(p)]} for ts in timesteps]
        return out, sum(len(ts["grid"]) for ts in out)

    monkeypatch.setattr(cli_engine, "filter_preset_csv_timesteps", fake_filter)


def test_x3_cli_preset_clips_the_rows(monkeypatch, tmp_path):
    _stub_cli_preset_clip(monkeypatch, keep=lambda p: p["lat"] > 15.0)
    config = load_config(CLI_CONFIG)
    config["analysis"]["coverage"]["country_preset"] = "india"

    path, _out_dir, sent = run_cli_batch(monkeypatch, tmp_path, config)

    _header, rows = read_csv(path)
    assert sent["bbox"] == (70.0, 10.0, 80.0, 30.0)
    assert [r["serving_beam"] for r in rows] == ["Mumbai", "Delhi"]


def test_x3_cli_preset_with_nothing_inside_writes_the_header_only(monkeypatch, tmp_path):
    _stub_cli_preset_clip(monkeypatch, keep=lambda p: False)
    config = load_config(CLI_CONFIG)
    config["analysis"]["coverage"]["country_preset"] = "india"

    path, _out_dir, _sent = run_cli_batch(monkeypatch, tmp_path, config)

    header, rows = read_csv(path)
    assert header == NEW_HEADER
    assert rows == []


def test_x15_cli_geo_preset_multibeam_writes_the_preset_slot(monkeypatch, tmp_path):
    config = load_config(CLI_CONFIG)
    config["constellation"]["geo"] = {"source": "preset", "preset": "india_insat", "epoch": "2025-01-15T12:00"}

    path, _out_dir, _sent = run_cli_batch(monkeypatch, tmp_path, config)

    _header, rows = read_csv(path)
    assert {(r["sat_id"], r["sat_name"]) for r in rows} == {("geo-slot-0", "INSAT-3DR")}


def test_x15_cli_celestrak_multibeam_raises_and_writes_no_file(monkeypatch, tmp_path):
    config = load_config(CLI_CONFIG)
    config["constellation"]["geo"] = {"source": "celestrak", "category": 100, "epoch": "2025-01-15T12:00"}

    with pytest.raises(RuntimeError, match="No satellite positions"):
        run_cli_batch(monkeypatch, tmp_path, config)

    assert list((tmp_path / "out").iterdir()) == []


def test_x24_cli_mask_of_the_config_decides_the_reason(monkeypatch, tmp_path):
    """The config's mask (5 deg) is sent and decides the reason of a masked point at 7 deg."""

    def engine(*args, **kwargs):
        return [served(), masked(elevation_deg=7.0), masked(lon=136.0, elevation_deg=3.0)], {}

    path, _out_dir, sent = run_cli_batch(monkeypatch, tmp_path, load_config(CLI_CONFIG), engine=engine)

    _header, rows = read_csv(path)
    assert sent["min_el_deg"] == 5.0
    assert [(r["sat_id"], r["no_coverage_reason"]) for r in rows] == [
        ("geo-slot-0", ""),
        ("", "no_finite_link"),
        ("NO_VISIBLE_SAT", "no_visible_satellite"),
    ]


# --- Save, load and run folders: T10, X5, X8 ----------------------------------------------


def test_t10_coverage_save_keeps_coverage_grid_csv_and_an_old_project_still_loads(save_env, monkeypatch):
    client, tmp_path = save_env
    monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", lambda **k: GridResult([served(), masked()], dict(BOUNDS)))
    body = client.get("/globe", query_string=coverage_params()).get_json()
    assert body.get("ready") is True, body
    save_binding._reserve(body["run_id"], "coverage", save_binding._run_state("A", save_binding.EPOCH_A, 3.0, 41.0))

    save_binding._save(client, save_binding._payload("mb-t10-project", "coverage", run_id=body["run_id"]))

    project = save_binding._project(tmp_path, "mb-t10-project")
    header, rows = read_csv(project / "coverage_grid.csv")
    assert header == NEW_HEADER
    assert [r["sat_id"] for r in rows] == ["geo-slot-0", "NO_VISIBLE_SAT"]
    assert (project / "coverage_grid.meta.json").is_file()
    assert not (project / "multibeam_cinr.csv").exists()

    # A project saved before this change keeps its multibeam_cinr.csv; it still loads and
    # the load changes no byte of it.
    old = save_binding._project(tmp_path, "mb-t10-old")
    old.mkdir(parents=True)
    (old / "config.json").write_bytes((project / "config.json").read_bytes())
    legacy = LEGACY_COVERAGE.encode("utf-8")
    (old / "multibeam_cinr.csv").write_bytes(legacy)
    response = client.get("/load_project/mb-t10-old")
    assert response.status_code == 200, response.get_json()
    assert (old / "multibeam_cinr.csv").read_bytes() == legacy


def test_x5_two_users_runs_keep_their_own_files(run):
    first = run("mb-x5-a", [served(lon=134.0)])
    second = run("mb-x5-b", [served(lon=135.0), masked(lon=136.0)])

    _header, rows_a = run_rows(first)
    _header, rows_b = run_rows(second)
    assert [r["grid_lon"] for r in rows_a] == ["134.000000"]
    assert [r["grid_lon"] for r in rows_b] == ["135.000000", "136.000000"]
    assert first["run_dir"] != second["run_dir"]
    assert read_csv(first["current"] / "coverage_grid.csv")[1] == rows_a
    assert read_csv(second["current"] / "coverage_grid.csv")[1] == rows_b


def test_x8_a_folder_holding_only_multibeam_cinr_csv_has_no_results(save_env):
    client, tmp_path = save_env
    project = save_binding._project(tmp_path, "mb-x8-old")
    project.mkdir(parents=True)
    (project / "config.json").write_text(json.dumps({"analysis": {"mode": "coverage"}}), encoding="utf-8")
    (project / "multibeam_cinr.csv").write_text(LEGACY_COVERAGE, encoding="utf-8")

    assert sp._project_has_saved_results(project) is False
    response = client.post("/save_project", json=save_binding._payload("mb-x8-old"))
    assert response.status_code == 409
    assert response.get_json()["existing"]["has_results"] is False


def test_viewers_link_the_multibeam_csv_through_coverage_log():
    """The viewers' CSV links (P1, P2 run them in a browser) name /coverage_log, never /multibeam_log."""
    root = Path(__file__).resolve().parents[1]
    sources = {
        path.name: path.read_text(encoding="utf-8")
        for path in [*(root / "static" / "js").glob("*.js"), *(root / "templates").glob("*.html")]
    }
    assert [name for name, text in sources.items() if "multibeam_log" in text] == []
    assert (
        'onclick="openMultibeamLog(false); return false;">Open Coverage CSV in Excel<'
        in sources["coverage_viewer.html"]
    )
    assert (
        'onclick="openMultibeamLog(false); return false;">Open Coverage Grid CSV<' in sources["footprint_viewer.html"]
    )
    footprint_js = sources["footprint-viewer.js"]
    body = footprint_js[footprint_js.index("function openMultibeamLog(manifest) {") :]
    body = body[: body.index("\n}\n")]
    assert "'/coverage_log'" in body and "params.set('run_id', runId)" in body
    assert "params.set('download', 'manifest')" in body

    # Coverage viewer (review C-1): the multi-beam link must reuse the run-scoped
    # Coverage helpers. A plain '/coverage_log' would drop run_id and serve Current's
    # file, which can be another run's grid.
    coverage_js = sources["coverage-viewer.js"]
    body = coverage_js[coverage_js.index("window.openMultibeamLog = function(manifest) {") :]
    body = body[: body.index("\n    };\n")]
    assert " ".join(body.split()) == (
        "window.openMultibeamLog = function(manifest) { if (manifest) { window.openCoverageManifest(); }"
        " else { window.openCoverageLog(); }"
    )
    for helper in ("window.openCoverageLog = function() {", "window.openCoverageManifest = function() {"):
        helper_body = coverage_js[coverage_js.index(helper) :]
        helper_body = helper_body[: helper_body.index("\n    };\n")]
        assert "search.get('run_id')" in helper_body and "encodeURIComponent(runId)" in helper_body


# --- T17: sat_id and sat_name of each GUI coverage run, at route level ------------------

T17_CELLS = [(12.0, 77.0), (12.0, 78.0), (13.0, 77.0), (13.0, 78.0)]


def fake_radio_coverage(satellites, rf_params=None, **kwargs):
    """Radio engine /jobs/coverage: sat_id from canonical_sat_id, else id, else name; sat_name
    from name first (plan §3.4 K-4). The last cell has no serving satellite."""
    points = []
    for index, (lat, lon) in enumerate(T17_CELLS[:-1]):
        sat = satellites[index % len(satellites)]
        sat_id = sat.get("canonical_sat_id") or sat.get("id") or sat.get("name")
        points.append(
            {
                "lat": lat,
                "lon": lon,
                "sat_id": sat_id,
                "sat_name": sat.get("name") or sat_id,
                "sat_lat": float(sat["lat"]),
                "sat_lon": float(sat["lon"]),
                "sat_alt": float(sat["alt_km"]),
                "elevation_deg": 60.0,
                "rx": -100.0,
            }
        )
    lat, lon = T17_CELLS[-1]
    points.append(
        {
            "lat": lat,
            "lon": lon,
            "sat_id": "NO_VISIBLE_SAT",
            "sat_name": None,
            "no_coverage_reason": "no_visible_satellite",
            "rx": -999.0,
        }
    )
    bounds = {"west": 77.0, "east": 78.0, "south": 12.0, "north": 13.0, "latSteps": 2, "lonSteps": 2}
    return GridResult(points, bounds, None, None)


def _walker_positions(*, planes, sats_per_plane, timesteps, client_sat_ids, **kwargs):
    """Constellation engine Walker positions: one row per slot, echoing client_sat_id."""
    rows = [
        {
            "id": sat_id,
            "name": sat_id,
            "client_sat_id": sat_id,
            "lat": 12.0,
            "lon": 77.0 + i,
            "alt_km": 550.0,
            "vel_x": 7.0,
            "vel_y": 0.0,
            "vel_z": 0.0,
        }
        for i, sat_id in enumerate(client_sat_ids)
    ]
    return {ts: [dict(r) for r in rows] for ts in timesteps}


def _geo_positions(*, satellites, timesteps, client_sat_ids, **kwargs):
    """Constellation engine GEO positions: id and name are the form name (default GEO-<i+1>)."""
    rows = []
    for i, sat in enumerate(satellites):
        name = sat.get("name") or f"GEO-{i + 1}"
        rows.append(
            {
                "id": name,
                "name": name,
                "client_sat_id": client_sat_ids[i],
                "lat": 0.0,
                "lon": float(sat["lon"]),
                "alt_km": 35786.0,
                "vel_x": 0.0,
                "vel_y": 0.0,
                "vel_z": 0.0,
            }
        )
    return {ts: [dict(r) for r in rows] for ts in timesteps}


T17_BASE = {
    "analysis_mode": "coverage",
    "prepare": "1",
    "epoch": "2026-11-23T04:00:00Z",
    "cov_lat": "12.5",
    "cov_lon": "77.5",
    "cov_side": "200",
    "grid_granularity": "100",
    "min_el_deg": "10",
    "step_s": "60",
    "duration_h": "0",
    "frequency": "12",
    "eirp": "70",
    "rx_gain": "0",
    "beamwidth": "3",
    "rf_schema_version": "1",
    "clutter_mode": "disabled",
}

LIVE_ROWS = [
    {"id": "41752", "canonical_sat_id": "41752", "name": "INSAT-3DR", "lat": 0.0, "lon": 74.0, "alt_km": 35786.0},
    {"id": "40332", "canonical_sat_id": "40332", "name": "IRNSS-1D", "lat": 1.0, "lon": 111.75, "alt_km": 35786.0},
]


def _t17_params(mode):
    if mode == "walker":
        return {
            **T17_BASE,
            "const_mode": "synthetic",
            "num_planes": "1",
            "sats_per_plane": "2",
            "altitude_km": "550",
            "inclination_deg": "53",
        }
    if mode == "live":
        return {**T17_BASE, "const_mode": "live", "category": "100", "max_sats": "2"}
    if mode == "geo":
        # One named satellite, one left to the form's default name (GEO-2).
        satellites = [{"name": "INSAT-3DR", "lon": 74.0, "inc": 0.0}, {"name": "GEO-2", "lon": 83.0, "inc": 0.0}]
        return {**T17_BASE, "const_mode": "geo", "geo_source": "manual", "geo_satellites_json": json.dumps(satellites)}
    return {
        **T17_BASE,
        "const_mode": "fixed",
        "fixed_sat_lat": "0",
        "fixed_sat_lon": "77.5",
        "fixed_sat_alt_km": "35786",
    }


T17_EXPECTED = {
    "walker": {("PL-1-SAT-1", "PL-1-SAT-1"), ("PL-1-SAT-2", "PL-1-SAT-2")},
    "live": {("41752", "INSAT-3DR"), ("40332", "IRNSS-1D")},
    "geo": {("geo-slot-0", "INSAT-3DR"), ("geo-slot-1", "GEO-2")},
    "fixed": {("fixed-0", "FIXED_SAT")},
}


@pytest.mark.parametrize("mode", ["walker", "live", "geo", "fixed"])
def test_t17_gui_coverage_routes_write_the_spec_id_and_name_pairs(monkeypatch, tmp_path, mode):
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(sp, "_radio_coverage_http", fake_radio_coverage)
    monkeypatch.setattr(sp, "_constellation_positions_http", _walker_positions)
    monkeypatch.setattr(sp, "_constellation_geo_positions_http", _geo_positions)
    if mode == "live":
        monkeypatch.setattr(sp, "build_live_coverage_constellation", lambda *a, **k: [dict(r) for r in LIVE_ROWS])
        monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *a, **k: [dict(r) for r in LIVE_ROWS])
    user = f"t17-{mode}"
    sp._USER_STATES.pop(user, None)
    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": user}
        response = client.get("/globe", query_string=_t17_params(mode))
    body = response.get_json()
    assert response.status_code == 200, body
    assert body.get("ready") is True, body

    _header, rows = read_csv(tmp_path / "projects" / user / "Current" / "runs" / body["run_id"] / "coverage_grid.csv")
    served = [r for r in rows if not r["no_coverage_reason"]]
    unserved = [r for r in rows if r["no_coverage_reason"]]
    assert {(r["sat_id"], r["sat_name"]) for r in served} == T17_EXPECTED[mode]
    assert unserved, "the stubbed engine returns one cell without a serving satellite"
    assert {(r["sat_id"], r["sat_name"]) for r in unserved} == {("NO_VISIBLE_SAT", "")}


# --- The T4 rule for the UI writer, on four fixed points ---------------------------------
#
# A served point (more than six decimals in the coordinates, more than three in C/N, a
# whole-number power, non-zero losses, a timestamp that does not end in Z), a point below
# the mask, a clutter-masked point and an Earth-fixed point without a serving satellite.
# Each row is compared with its expected text by column name; the rows without a serving
# satellite hold empty cells and no placeholder (spec T4, D19).

T4_RULE_TIME = "2026-11-23T04:00:00+00:00"  # does not end in Z: the writer normalizes it

T4_RULE_POINTS = [
    {  # served: > 6 decimal coordinates, > 3 decimal C/N, a whole-number power, non-zero losses
        "lat": 12.3456789,
        "lon": 77.1234567,
        "sat_id": "geo-slot-0",
        "sat_name": "GEO-1",
        "sat_lat": 0.0012345,
        "sat_lon": 83.0,
        "sat_alt": 35786.0,
        "distance_km": 37012.3456,
        "elevation_deg": 61.2345,
        "azimuth_deg": 201.987,
        "off_axis_deg": 1.23456,
        "fspl": 205.4321,
        "pattern_db": -1.2345,
        "clutter": 0.4567,
        "clutter_class": "urban",
        "atm_total_db": 0.3456,
        "atm_rain_db": 0.1,
        "atm_gas_db": 0.2,
        "atm_cloud_db": 0.0456,
        "atm_scint_db": 0.0,
        "additional_losses_db": 2.0,
        "polarization_loss_db": 0.5,
        "rx": -100.0,
        "cn0_db_hz": 76.54321,
        "cn_db": 12.34567,
        "g_over_t_db_per_k": -24.62412,
        "doppler_hz": 0.0,
        "modulation": "QPSK",
        "code_rate": 0.5,
        "eb_n0_db": 9.87654,
        "ber": 1.234567e-06,
        "ber_coded": 2.5e-09,
        "symbol_rate_baud": 1000000.0,
        "pfd_limit_band": "ku_fss",
        "pfd_ref_bw_hz": 4000.0,
        "serving_sat_pfd_dbw_m2": -140.12345,
        "pfd_atm_dbw_m2": -140.4,
        "pfd_ref_dbw_m2": -150.5,
        "pfd_limit_dbw_m2": -148.0,
        "pfd_margin_db": -2.5,
        "mcs_index": 5,
        "peak_data_rate_bps": 4000000.0,
    },
    {  # below the mask: the engine's placeholders (radio #67)
        "lat": 12.5,
        "lon": 77.5,
        "sat_id": "NO_VISIBLE_SAT",
        "sat_name": "GEO-1",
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
        "additional_losses_db": 2.0,
        "polarization_loss_db": 0.5,
        "rx": -999.0,
        "cn0_db_hz": None,
        "cn_db": None,
        "g_over_t_db_per_k": -24.62412,
        "doppler_hz": 0.0,
        "modulation": "QPSK",
        "symbol_rate_baud": 1000000.0,
        "pfd_limit_band": "ku_fss",
        "pfd_ref_bw_hz": 4000.0,
        "no_coverage_reason": "no_visible_satellite",
    },
    {  # clutter-masked: above the mask, rejected by clutter
        "lat": 12.75,
        "lon": 77.75,
        "sat_id": "NO_VISIBLE_SAT",
        "sat_name": "GEO-1",
        "sat_lat": 0.0012345,
        "sat_lon": 83.0,
        "sat_alt": 35786.0,
        "distance_km": 37000.0,
        "elevation_deg": 35.0,
        "azimuth_deg": 200.0,
        "off_axis_deg": 1.0,
        "fspl": 205.0,
        "pattern_db": -1.0,
        "clutter": 45.0,
        "clutter_class": "urban",
        "additional_losses_db": 2.0,
        "polarization_loss_db": 0.5,
        "rx": -999.0,
        "g_over_t_db_per_k": -24.62412,
        "modulation": "QPSK",
        "symbol_rate_baud": 1000000.0,
        "pfd_limit_band": "ku_fss",
        "pfd_ref_bw_hz": 4000.0,
        "no_coverage_reason": "no_finite_link",
    },
    {  # Earth-fixed, no serving satellite
        "lat": 13.0,
        "lon": 78.0,
        "sat_id": None,
        "sat_name": "GEO-1",
        "assignment_index": -1,
        "pointing_mode": "earth_fixed",
        "serving_satellite_present": False,
        "serving_beam_idle": False,
        "no_coverage_reason": "beam_idle",
        "clutter": 0.0,
        "clutter_class": "urban",
        "additional_losses_db": 2.0,
        "polarization_loss_db": 0.5,
        "g_over_t_db_per_k": -24.62412,
        "modulation": "QPSK",
        "symbol_rate_baud": 1000000.0,
        "pfd_limit_band": "ku_fss",
        "pfd_ref_bw_hz": 4000.0,
    },
]

_T4_RULE_NO_SERVING = {
    "sat_name": "",
    "sat_lat": "",
    "sat_lon": "",
    "sat_alt_km": "",
    "distance_km": "",
    "elevation_deg": "",
    "azimuth_deg": "",
    "off_axis_deg": "",
    "fspl_db": "",
    "pattern_db": "",
    "clutter_db": "",
    "clutter_class": "",
    "atm_total_db": "",
    "atm_rain_db": "",
    "atm_gas_db": "",
    "atm_cloud_db": "",
    "atm_scint_db": "",
    "additional_losses_db": "2.00",
    "polarization_loss_db": "0.50",
    "received_power_dbm": "",
    "cn0_db_hz": "",
    "cn_db": "",
    "g_over_t_db_per_k": "-24.624",
    "doppler_hz": "",
    "modulation": "QPSK",
    "eb_n0_db": "",
    "ber": "",
    "ber_coded": "",
    "symbol_rate_baud": "1000000.000",
    "pfd_limit_band": "ku_fss",
    "pfd_ref_bw_hz": "4000.000",
    "serving_sat_pfd_dbw_m2": "",
    "pfd_atm_dbw_m2": "",
    "pfd_ref_dbw_m2": "",
    "pfd_limit_dbw_m2": "",
    "pfd_margin_db": "",
    "mcs_index": "",
    "peak_data_rate_bps": "",
}

# The expected text of each row, by column name.
T4_RULE_EXPECTED = [
    {
        "timestamp": "2026-11-23T04:00:00.000Z",
        "sat_id": "geo-slot-0",
        "sat_name": "GEO-1",
        "grid_lat": "12.345679",
        "grid_lon": "77.123457",
        "sat_lat": "0.001234",
        "sat_lon": "83.000000",
        "sat_alt_km": "35786.00",
        "distance_km": "37012.35",
        "elevation_deg": "61.23",
        "azimuth_deg": "201.99",
        "off_axis_deg": "1.23",
        "no_coverage_reason": "",
        "fspl_db": "205.43",
        "pattern_db": "-1.23",
        "clutter_db": "0.46",
        "clutter_class": "urban",
        "atm_total_db": "0.35",
        "atm_rain_db": "0.10",
        "atm_gas_db": "0.20",
        "atm_cloud_db": "0.05",
        "atm_scint_db": "0.00",
        "additional_losses_db": "2.00",
        "polarization_loss_db": "0.50",
        "received_power_dbm": "-100.00",
        "cn0_db_hz": "76.543",
        "cn_db": "12.346",
        "g_over_t_db_per_k": "-24.624",
        "doppler_hz": "0.00",
        "modulation": "QPSK",
        "eb_n0_db": "9.877",
        "ber": "1.234567e-06",
        "ber_coded": "2.500000e-09",
        "symbol_rate_baud": "1000000.000",
        "pfd_limit_band": "ku_fss",
        "pfd_ref_bw_hz": "4000.000",
        "serving_sat_pfd_dbw_m2": "-140.123",
        "pfd_atm_dbw_m2": "-140.400",
        "pfd_ref_dbw_m2": "-150.500",
        "pfd_limit_dbw_m2": "-148.000",
        "pfd_margin_db": "-2.500",
        "mcs_index": "5",
        "peak_data_rate_bps": "4000000.0",
    },
    {
        **_T4_RULE_NO_SERVING,
        "timestamp": "2026-11-23T04:00:00.000Z",
        "sat_id": "NO_VISIBLE_SAT",
        "grid_lat": "12.500000",
        "grid_lon": "77.500000",
        "no_coverage_reason": "no_visible_satellite",
    },
    {
        **_T4_RULE_NO_SERVING,
        "timestamp": "2026-11-23T04:00:00.000Z",
        "sat_id": "",
        "grid_lat": "12.750000",
        "grid_lon": "77.750000",
        "no_coverage_reason": "no_finite_link",
    },
    {
        **_T4_RULE_NO_SERVING,
        "timestamp": "2026-11-23T04:00:00.000Z",
        "sat_id": "",
        "grid_lat": "13.000000",
        "grid_lon": "78.000000",
        "no_coverage_reason": "beam_idle",
        # The Earth-fixed block is compared on this point only.
        "assignment_index": "",
        "pointing_mode": "earth_fixed",
        "serving_target_id": "",
        "serving_target": "",
        "serving_target_index": "",
        "target_lat": "",
        "target_lon": "",
        "target_alt_km": "",
        "steering_deg": "",
        "target_elevation_deg": "",
        "in_for": "",
        "serving_satellite_present": "false",
        "serving_beam_idle": "false",
    },
]
# The columns the expected rows leave out: the polygon columns, empty in each row.
T4_RULE_UNCHECKED = ("polygon_id", "polygon_name", "effective_granularity_km")


def _t4_rule_rows(tmp_path, points):
    out = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv([{"time_iso": T4_RULE_TIME, "grid": copy.deepcopy(points)}], out)
    return read_csv(out)


def test_t4_rule_ui_writer_gives_the_expected_cells_on_four_fixed_points(tmp_path):
    header, rows = _t4_rule_rows(tmp_path, T4_RULE_POINTS)

    assert len(rows) == len(T4_RULE_EXPECTED) == 4
    for row, expected in zip(rows, T4_RULE_EXPECTED):
        assert {column: row[column] for column in expected} == expected
    # Every column but the polygon ones is checked (the Earth-fixed block on the
    # Earth-fixed point only).
    compared = set().union(*T4_RULE_EXPECTED)
    assert set(header) - compared == set(T4_RULE_UNCHECKED)
    for row in rows[1:]:
        assert not {"-999.00", "-999.000000", "-1.00", "-1", "0.00"} & {
            row[c] for c in _T4_RULE_NO_SERVING if c not in ("additional_losses_db", "polarization_loss_db")
        }


@pytest.mark.parametrize("blank_name", ["   ", "\t", None])
def test_d17_served_point_with_a_blank_name_gets_its_sat_id(tmp_path, blank_name):
    point = {**T4_RULE_POINTS[0], "sat_name": blank_name}

    _header, (row,) = _t4_rule_rows(tmp_path, [point])

    assert row["sat_name"] == "geo-slot-0"


# --- X7, X11: the writer path at scale and on a failed replace ----------------------------


def test_x7_a_hundred_thousand_points_are_built_and_written_within_30_s(tmp_path):
    grid = [
        served(lat=-50.0 + (i // 400) * 0.4, lon=-180.0 + (i % 400) * 0.9) if i % 3 else masked(lat=0.0, lon=float(i))
        for i in range(100_000)
    ]
    start = time.perf_counter()
    points = build_multibeam_coverage_points(
        grid,
        sat_id="geo-slot-0",
        sat_name="GEO-1",
        sat={"lat": 0.0, "lon": 64.0, "alt_km": 35786.0},
        min_el_deg=10.0,
        additional_losses_db=2.0,
        polarization_loss_db=0.5,
    )
    write_coverage_grid_csv(
        [{"time_iso": "2026-11-23T04:00:00Z", "grid": points}], tmp_path / "coverage_grid.csv", include_multibeam=True
    )
    elapsed = time.perf_counter() - start

    assert elapsed < 30.0, elapsed
    with (tmp_path / "coverage_grid.csv").open(encoding="utf-8") as handle:
        assert sum(1 for _ in handle) == 100_001


def test_x11_a_failed_replace_keeps_the_old_current_file(tmp_path, monkeypatch):
    out = tmp_path / "coverage_grid.csv"
    out.write_bytes(b"old,file\r\n1,2\r\n")
    points = build_multibeam_coverage_points(
        [served(), masked()],
        sat_id="geo-slot-0",
        sat_name="GEO-1",
        sat={"lat": 0.0, "lon": 64.0, "alt_km": 35786.0},
        min_el_deg=10.0,
        additional_losses_db=2.0,
        polarization_loss_db=0.5,
    )

    def failing_replace(src, dst):
        raise OSError("file is open in another program")

    monkeypatch.setattr("csv_writers.os.replace", failing_replace)
    with pytest.raises(OSError, match="another program"):
        write_coverage_grid_csv([{"time_iso": "2026-11-23T04:00:00Z", "grid": points}], out, include_multibeam=True)

    assert out.read_bytes() == b"old,file\r\n1,2\r\n"
