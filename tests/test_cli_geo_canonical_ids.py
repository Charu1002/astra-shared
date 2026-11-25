"""Canonical GEO ids in CLI coverage runs (spec of 22 Nov 2026, D15 and 5.11).

The CLI asks the constellation engine for GEO positions under the canonical id of
each configured slot, as the GUI does, so a CLI GEO coverage run writes the same
sat_id as the GUI. A response that leaves out a configured satellite or a time
step stops the run (C-3). Plan v7: T14, T16 (CLI cases), T24, X12, X22, X23.
"""

from __future__ import annotations

import csv
import datetime as _dt
import json
from pathlib import Path

import pytest
import satellite_planner as sp
from astra_shared.earth_fixed_validation import EarthFixedRuntimeError
from engine_client import GridResult, RadioValidationError

import cli_engine
from cli_config import load_config

EPOCH = _dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc)
EPOCH_ISO = EPOCH.isoformat()
TWO_SATELLITES = [
    {"name": "INSAT-3DR", "lon": 74.0, "inc": 0.0},
    {"name": "GEO-2", "lon": 83.0, "inc": 0.0},
]
# Four grid points: the fake radio engine serves points 0 and 2 from the first
# satellite it is given, points 1 and 3 from the second.
GRID = [(10.0, 75.0), (10.0, 80.0), (15.0, 75.0), (15.0, 80.0)]


def fake_geo_positions(satellites, epoch_iso, timesteps, client_sat_ids=None, **kwargs):
    """Constellation engine /jobs/geo-positions: one row per satellite, echoing client_sat_id."""
    rows = []
    for index, sat in enumerate(satellites):
        row = {
            "id": sat.get("name", f"SAT-{90000 + index}"),
            "name": sat.get("name", ""),
            "lat": 0.0,
            "lon": float(sat.get("lon", 0.0)),
            "alt_km": 35786.0,
            "vel_x": 0.0,
            "vel_y": 0.0,
            "vel_z": 0.0,
        }
        if client_sat_ids is not None:
            row["client_sat_id"] = client_sat_ids[index]
        rows.append(row)
    return {ts: [dict(row) for row in rows] for ts in timesteps}


def fake_radio_coverage(satellites, rf_params=None, **kwargs):
    """Radio engine /jobs/coverage: each point carries the id and name of the satellite that serves it."""
    points = []
    for index, (lat, lon) in enumerate(GRID):
        sat = satellites[index % len(satellites)]
        points.append(
            {
                "lat": lat,
                "lon": lon,
                "sat_id": sat["id"],
                "sat_name": sat.get("name") or sat["id"],
                "sat_lat": float(sat["lat"]),
                "sat_lon": float(sat["lon"]),
                "sat_alt": float(sat["alt_km"]),
                "distance_km": 36000.0,
                "elevation_deg": 60.0,
                "azimuth_deg": 180.0,
                "off_axis_deg": 1.0,
                "fspl": 205.0,
                "pattern_db": -1.0,
                "clutter": 0.0,
                "rx": -100.0,
                "doppler_hz": 0.0,
            }
        )
    bounds = {"west": 75.0, "east": 80.0, "south": 10.0, "north": 15.0, "latSteps": 2, "lonSteps": 2}
    return GridResult(points, bounds, None, None)


def geo_state(satellites):
    return cli_engine.ConstellationState(
        epoch=EPOCH,
        constellation_params={"mode": "geo", "satellites": satellites, "epoch_iso": EPOCH_ISO},
    )


RF_PARAMS = {"rf_schema_version": 1, "clutter_mode": "disabled", "freq_hz": 12e9, "eirp_dbw": 70.0}
ANALYSIS = {"lat": 12.5, "lon": 77.5, "side_length_km": 600.0, "granularity_km": 300.0, "duration_h": 0, "step_s": 60}


def run_cli_coverage(tmp_path, satellites, monkeypatch, geo_positions=fake_geo_positions):
    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", geo_positions)
    monkeypatch.setattr(cli_engine, "_radio_coverage_http", fake_radio_coverage)
    return cli_engine.run_coverage(geo_state(satellites), {}, RF_PARAMS, ANALYSIS, tmp_path)


def read_rows(path: Path):
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def ids_by_point(rows):
    return {(float(r["grid_lat"]), float(r["grid_lon"])): (r["sat_id"], r["sat_name"]) for r in rows}


# --- X12: the helper -------------------------------------------------------------


def test_x12_helper_gives_each_row_its_canonical_id_and_keeps_the_name(monkeypatch):
    sent = {}

    def geo_positions(**kwargs):
        sent.update(kwargs)
        return fake_geo_positions(**kwargs)

    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", geo_positions)
    p = {"satellites": TWO_SATELLITES, "epoch_iso": EPOCH_ISO}
    result = cli_engine._geo_positions_with_canonical_ids(p, [EPOCH_ISO])
    assert sent["client_sat_ids"] == ["geo-slot-0", "geo-slot-1"]
    rows = result[EPOCH_ISO]
    assert [(r["id"], r["canonical_sat_id"], r["name"]) for r in rows] == [
        ("geo-slot-0", "geo-slot-0", "INSAT-3DR"),
        ("geo-slot-1", "geo-slot-1", "GEO-2"),
    ]


@pytest.mark.parametrize(
    "client_ids",
    [["geo-slot-0", "geo-slot-7"], ["geo-slot-0", None], ["geo-slot-0", "geo-slot-0"]],
    ids=["foreign", "missing", "duplicate"],
)
def test_x12_helper_rejects_a_row_that_does_not_match_the_configured_satellites(monkeypatch, client_ids):
    def geo_positions(satellites, epoch_iso, timesteps, **kwargs):
        rows = fake_geo_positions(satellites, epoch_iso, timesteps)[timesteps[0]]
        for row, client_id in zip(rows, client_ids):
            if client_id is not None:
                row["client_sat_id"] = client_id
        return {timesteps[0]: rows}

    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", geo_positions)
    with pytest.raises(RuntimeError, match="does not match the configured satellites"):
        cli_engine._geo_positions_with_canonical_ids(
            {"satellites": TWO_SATELLITES, "epoch_iso": EPOCH_ISO}, [EPOCH_ISO]
        )


def test_x12_a_dropped_slot_stops_the_run_instead_of_renumbering(monkeypatch):
    """C-3: slot 0 missing must not let slot 1 stand in for it."""

    def geo_positions(**kwargs):
        rows = fake_geo_positions(**kwargs)
        return {ts: value[1:] for ts, value in rows.items()}

    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", geo_positions)
    with pytest.raises(EarthFixedRuntimeError) as excinfo:
        cli_engine._geo_positions_with_canonical_ids(
            {"satellites": TWO_SATELLITES, "epoch_iso": EPOCH_ISO}, [EPOCH_ISO]
        )
    assert excinfo.value.code == "coverage_propagation_failed"
    assert EPOCH_ISO in str(excinfo.value)
    assert "'geo-slot-0'" in str(excinfo.value)
    assert "geo-slot-1" not in str(excinfo.value)


def test_x12_helper_passes_through_an_unavailable_engine(monkeypatch):
    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", lambda **kwargs: None)
    assert (
        cli_engine._geo_positions_with_canonical_ids(
            {"satellites": TWO_SATELLITES, "epoch_iso": EPOCH_ISO}, [EPOCH_ISO]
        )
        is None
    )


# --- T14: the GUI route and the CLI give the same ids -------------------------------


def _gui_coverage_points(monkeypatch, tmp_path):
    written = []
    monkeypatch.setattr(sp, "_constellation_geo_positions_http", fake_geo_positions)
    monkeypatch.setattr(sp, "_radio_coverage_http", fake_radio_coverage)
    monkeypatch.setattr(sp, "load_country_boundary", lambda *a, **k: None)
    monkeypatch.setattr(sp, "load_city_boundary", lambda *a, **k: None)
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda ts, *a, **k: written.extend(ts))
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: tmp_path)
    monkeypatch.setattr(sp, "_publish_prepared_exports_to_run", lambda *a, **k: None)
    params = {
        "const_mode": "geo",
        "analysis_mode": "coverage",
        "prepare": "1",
        "country": "japan",
        "geo_source": "manual",
        "geo_satellites_json": json.dumps(TWO_SATELLITES),
        "epoch": EPOCH_ISO,
        "cov_lat": "12.5",
        "cov_lon": "77.5",
        "cov_side": "600",
        "grid_granularity": "300",
        "min_el_deg": "0",
        "step_s": "60",
        "duration_h": "0.01",
        "frequency": "12",
        "eirp": "70",
        "rx_gain": "0",
        "beamwidth": "3",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
    }
    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": "t14-geo-ids"}
        response = client.get("/globe", query_string=params)
    body = response.get_json()
    assert response.status_code == 200, body
    assert body.get("ready") is True, body
    return [point for ts in written for point in ts["grid"]]


def test_t14_gui_route_and_cli_run_coverage_give_the_same_ids(monkeypatch, tmp_path):
    gui_points = _gui_coverage_points(monkeypatch, tmp_path)
    gui = {(p["lat"], p["lon"]): (p["sat_id"], p["sat_name"]) for p in gui_points}
    cli = ids_by_point(read_rows(run_cli_coverage(tmp_path, TWO_SATELLITES, monkeypatch)))
    assert cli == gui
    assert set(cli.values()) == {("geo-slot-0", "INSAT-3DR"), ("geo-slot-1", "GEO-2")}


def test_t14_cli_polygon_coverage_gives_the_same_ids(monkeypatch, tmp_path):
    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", fake_geo_positions)
    monkeypatch.setattr(cli_engine, "_radio_coverage_http", fake_radio_coverage)
    monkeypatch.setattr(cli_engine, "filter_points_to_shape", lambda points, *a, **k: points)
    regions = [
        {
            "id": "P1",
            "name": "Area",
            "step_km": 300.0,
            "components": [{"center_lat": 12.5, "center_lon": 77.5, "step_km": 300.0, "bbox": None}],
            "parts": [],
        }
    ]
    monkeypatch.setattr(cli_engine, "build_polygon_regions", lambda *a, **k: (regions, None))
    analysis = {**ANALYSIS, "polygons": [{"id": "P1"}], "min_el": 0}
    out = cli_engine.run_polygon_coverage(geo_state(TWO_SATELLITES), {}, RF_PARAMS, analysis, tmp_path)
    assert set(ids_by_point(read_rows(out)).values()) == {("geo-slot-0", "INSAT-3DR"), ("geo-slot-1", "GEO-2")}


# --- T16 (CLI cases) and X22: configured ids ---------------------------------------


@pytest.mark.parametrize(
    "configured_id", ["S" * 129, "   ", "A\tB", 1.5], ids=["129-chars", "blank", "control", "float"]
)
def test_t16_cli_stops_on_an_invalid_configured_id(monkeypatch, tmp_path, configured_id):
    calls = []
    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", lambda **kwargs: calls.append(kwargs))
    satellites = [{"id": configured_id, "name": "GEO-1", "lon": 77.0}]
    with pytest.raises(ValueError):
        cli_engine.run_coverage(geo_state(satellites), {}, RF_PARAMS, ANALYSIS, tmp_path)
    assert calls == []
    assert not (tmp_path / "coverage_grid.csv").exists()


@pytest.mark.parametrize(
    ("configured_id", "sat_id"),
    [("\tSAT", "SAT"), ("", "geo-slot-0")],
    ids=["leading-tab-trimmed", "empty-uses-slot"],
)
def test_t16_cli_accepts_a_trimmable_or_empty_configured_id(monkeypatch, tmp_path, configured_id, sat_id):
    satellites = [{"id": configured_id, "name": "GEO-1", "lon": 77.0}]
    rows = read_rows(run_cli_coverage(tmp_path, satellites, monkeypatch))
    assert {r["sat_id"] for r in rows} == {sat_id}
    assert {r["sat_name"] for r in rows} == {"GEO-1"}


def test_x22_duplicate_configured_ids_stop_the_run(monkeypatch, tmp_path):
    def geo_positions(satellites, epoch_iso, timesteps, client_sat_ids=None, **kwargs):
        # The constellation engine answers a repeated client_sat_id with 400
        # request_validation_failed / client_sat_id_invalid.
        assert client_sat_ids == ["A", "A"]
        raise RadioValidationError(
            {"error": "request_validation_failed", "errors": [{"code": "client_sat_id_invalid"}]}
        )

    satellites = [{"id": "A", "name": "GEO-1", "lon": 74.0}, {"id": "A", "name": "GEO-2", "lon": 83.0}]
    with pytest.raises(RadioValidationError):
        run_cli_coverage(tmp_path, satellites, monkeypatch, geo_positions=geo_positions)
    assert not (tmp_path / "coverage_grid.csv").exists()


# --- X23: run_footprint keeps its call -----------------------------------------------


def test_x23_cli_footprint_sends_no_client_sat_ids(monkeypatch, tmp_path):
    sent = {}

    def geo_positions(**kwargs):
        sent.update(kwargs)
        return fake_geo_positions(**kwargs)

    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", geo_positions)
    monkeypatch.setattr(
        cli_engine,
        "_radio_footprint_http",
        lambda *a, **k: {"footprints": [], "clutter": None, "clutter_counts": None},
    )
    analysis = {"duration_h": 0, "step_s": 60, "rx_power_threshold_dbm": -120.0}
    cli_engine.run_footprint(geo_state(TWO_SATELLITES), {}, RF_PARAMS, analysis, tmp_path)
    assert sent and "client_sat_ids" not in sent


# --- T24: missing satellite or time step (C-3, spec 5.11) ----------------------------


def without_slot(slot_id):
    """Constellation engine response without the row of one configured slot."""

    def geo_positions(**kwargs):
        rows = fake_geo_positions(**kwargs)
        return {ts: [r for r in value if r.get("client_sat_id") != slot_id] for ts, value in rows.items()}

    return geo_positions


def without_timestep(shape):
    """Response with no rows for the requested time step: the key absent, or an empty list."""

    def geo_positions(**kwargs):
        if shape == "absent":
            return {}
        return {ts: [] for ts in kwargs["timesteps"]}

    return geo_positions


MISSING_CASES = [
    pytest.param(without_slot("geo-slot-1"), ["geo-slot-1"], id="slot-1-missing"),
    pytest.param(without_timestep("absent"), ["geo-slot-0", "geo-slot-1"], id="timestep-absent"),
    pytest.param(without_timestep("empty"), ["geo-slot-0", "geo-slot-1"], id="timestep-empty"),
]


def assert_stopped(excinfo, timestep, missing):
    assert excinfo.value.code == "coverage_propagation_failed"
    message = str(excinfo.value)
    assert timestep in message
    for sat_id in missing:
        assert f"'{sat_id}'" in message


@pytest.mark.parametrize(("geo_positions", "missing"), MISSING_CASES)
def test_t24_cli_coverage_stops_when_a_satellite_or_time_step_is_missing(
    monkeypatch, tmp_path, geo_positions, missing
):
    radio_calls = []
    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", geo_positions)
    monkeypatch.setattr(cli_engine, "_radio_coverage_http", lambda *a, **k: radio_calls.append(k))
    with pytest.raises(EarthFixedRuntimeError) as excinfo:
        cli_engine.run_coverage(geo_state(TWO_SATELLITES), {}, RF_PARAMS, ANALYSIS, tmp_path)
    assert_stopped(excinfo, EPOCH_ISO, missing)
    assert radio_calls == []
    assert not (tmp_path / "coverage_grid.csv").exists()


ANALYSIS_STEPS = {**ANALYSIS, "duration_h": 0.05, "step_s": 60}
LATER_STEP = (EPOCH + _dt.timedelta(seconds=60)).isoformat()


def short_at_the_later_step(shape):
    """Response that is complete at the first time step and short at the second one only."""

    def geo_positions(**kwargs):
        result = fake_geo_positions(**kwargs)
        if shape == "absent":
            del result[LATER_STEP]
        elif shape == "empty":
            result[LATER_STEP] = []
        else:
            result[LATER_STEP] = [r for r in result[LATER_STEP] if r.get("client_sat_id") != "geo-slot-1"]
        return result

    return geo_positions


LATER_STEP_CASES = [
    pytest.param(short_at_the_later_step("absent"), ["geo-slot-0", "geo-slot-1"], id="later-step-absent"),
    pytest.param(short_at_the_later_step("empty"), ["geo-slot-0", "geo-slot-1"], id="later-step-empty"),
    pytest.param(short_at_the_later_step("slot"), ["geo-slot-1"], id="later-step-slot-1-missing"),
]


@pytest.mark.parametrize(("geo_positions", "missing"), LATER_STEP_CASES)
def test_t24_cli_coverage_stops_when_only_a_later_time_step_is_short(monkeypatch, tmp_path, geo_positions, missing):
    radio_calls = []
    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", geo_positions)
    monkeypatch.setattr(cli_engine, "_radio_coverage_http", lambda *a, **k: radio_calls.append(k))
    with pytest.raises(EarthFixedRuntimeError) as excinfo:
        cli_engine.run_coverage(geo_state(TWO_SATELLITES), {}, RF_PARAMS, ANALYSIS_STEPS, tmp_path)
    assert_stopped(excinfo, LATER_STEP, missing)
    assert EPOCH_ISO not in str(excinfo.value)
    assert radio_calls == []
    assert not (tmp_path / "coverage_grid.csv").exists()


def test_t24_cli_coverage_with_every_time_step_still_writes_each_step(monkeypatch, tmp_path):
    """Guard for the later-step cases: a complete multi-step response writes every time step."""
    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", fake_geo_positions)
    monkeypatch.setattr(cli_engine, "_radio_coverage_http", fake_radio_coverage)
    out = cli_engine.run_coverage(geo_state(TWO_SATELLITES), {}, RF_PARAMS, ANALYSIS_STEPS, tmp_path)
    rows = read_rows(out)
    assert len(rows) == 3 * len(GRID)
    assert {r["sat_id"] for r in rows} == {"geo-slot-0", "geo-slot-1"}


def test_t24_cli_polygon_coverage_stops_when_a_satellite_is_missing(monkeypatch, tmp_path):
    """Spec b07df90 T24: the polygon run stops too."""
    radio_calls = []
    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", without_slot("geo-slot-1"))
    monkeypatch.setattr(cli_engine, "_radio_coverage_http", lambda *a, **k: radio_calls.append(k))
    monkeypatch.setattr(cli_engine, "filter_points_to_shape", lambda points, *a, **k: points)
    regions = [
        {
            "id": "P1",
            "name": "Area",
            "step_km": 300.0,
            "components": [{"center_lat": 12.5, "center_lon": 77.5, "step_km": 300.0, "bbox": None}],
            "parts": [],
        }
    ]
    monkeypatch.setattr(cli_engine, "build_polygon_regions", lambda *a, **k: (regions, None))
    analysis = {**ANALYSIS, "polygons": [{"id": "P1"}], "min_el": 0}
    with pytest.raises(EarthFixedRuntimeError) as excinfo:
        cli_engine.run_polygon_coverage(geo_state(TWO_SATELLITES), {}, RF_PARAMS, analysis, tmp_path)
    assert_stopped(excinfo, EPOCH_ISO, ["geo-slot-1"])
    assert radio_calls == []
    assert not (tmp_path / "coverage_grid.csv").exists()


MULTIBEAM_CONFIG = Path(__file__).resolve().parent / "configs" / "cli" / "multibeam_cinr_india_geo.json"


@pytest.mark.parametrize(("geo_positions", "missing"), MISSING_CASES)
def test_t24_cli_multibeam_stops_when_a_satellite_or_time_step_is_missing(
    monkeypatch, tmp_path, geo_positions, missing
):
    config = load_config(MULTIBEAM_CONFIG)
    config["constellation"]["geo"]["satellites"] = [dict(sat) for sat in TWO_SATELLITES]
    radio_calls = []
    monkeypatch.setattr(cli_engine, "_constellation_geo_positions_http", geo_positions)
    monkeypatch.setattr(
        "multibeam_cinr_client._radio_multibeam_cinr_http", lambda *a, **k: radio_calls.append(k)
    )
    with pytest.raises(EarthFixedRuntimeError) as excinfo:
        cli_engine.run_batch(config, tmp_path)
    assert_stopped(excinfo, "2025-01-15T12:00:00", missing)
    assert radio_calls == []
    assert not (tmp_path / "coverage_grid.csv").exists()


def test_t24_cli_coverage_with_every_satellite_still_writes_the_file(monkeypatch, tmp_path):
    rows = read_rows(run_cli_coverage(tmp_path, TWO_SATELLITES, monkeypatch))
    assert {r["sat_id"] for r in rows} == {"geo-slot-0", "geo-slot-1"}

