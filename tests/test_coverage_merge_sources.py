"""R7-02 / R7-05: Coverage results reach every consumer through the plan's
merge protocol (plan §5.4).

- The merge helper takes only normalized CoverageMergeChunkV2 chunks, built by
  one named adapter per source (engine result, UI temporal timestep, live poll
  timestep, replay timestep) with merge-local chunk ids.
- Polygon Coverage keeps each engine component as a source chunk and merges
  their assignment tables into one polygon-run envelope, remapping every
  component-local assignment_index, instead of dropping the envelope.
- Temporal assembly, live polling, replay save/load, the viewer bootstrap,
  /timestep and the CSV are given a series only once it merges.
"""

from __future__ import annotations

import copy
import json
import re
import shutil
import tempfile
from pathlib import Path

import pytest
from flask import session

import satellite_planner as sp
from satellite_planner import normalize_simulation_time

USER = "coverage-merge-sources-user"
CONFLICT = ["conflicting_coverage_assignment_chunk"]
T0 = "2026-01-01T00:00:00.000Z"
SATS = [
    {"id": "SAT-1", "canonical_sat_id": "SAT-1", "name": "SAT-1", "lat": 12.5, "lon": 78.0, "alt_km": 550.0},
    {"id": "SAT-2", "canonical_sat_id": "SAT-2", "name": "SAT-2", "lat": 12.5, "lon": 83.0, "alt_km": 550.0},
]
TARGETS = {"SAT-1": ("T1", "Target 1", 0, 12.1, 76.1), "SAT-2": ("T2", "Target 2", 1, 12.2, 84.2)}


def _assignment(sat_id: str, index: int, time: str, steering: float = 5.0) -> dict:
    target_id, label, target_index, lat, lon = TARGETS[sat_id]
    return {
        "assignment_index": index, "sat_id": sat_id, "time": time, "pointing_mode": "earth_fixed",
        "beam_idle": False, "beam_idle_reason": "", "serving_target_id": target_id, "serving_target": label,
        "serving_target_index": target_index, "target_lat": lat, "target_lon": lon, "target_alt_km": 0.0,
        "target_x_km": 1000.0 + target_index, "target_y_km": 2000.0, "target_z_km": 3000.0,
        "steering_deg": steering, "target_elevation_deg": 45.0, "in_field_of_regard": True,
    }


def _no_serving(row: int, col: int, lat: float, lon: float, time: str) -> dict:
    cell = {
        "row": row, "col": col, "lat": lat, "lon": lon, "time": time, "assignment_index": -1,
        "pointing_mode": "earth_fixed", "serving_satellite_present": False, "serving_beam_idle": False,
        "no_coverage_reason": "no_visible_satellite",
    }
    cell.update({key: None for key in sp._COVERAGE_NO_SERVING_NULL_KEYS})
    return cell


def _served(row: int, col: int, lat: float, lon: float, record: dict, rx: float) -> dict:
    cell = {
        "row": row, "col": col, "lat": lat, "lon": lon, "time": record["time"], "rx_dbm": rx,
        "assignment_index": record["assignment_index"], "pointing_mode": "earth_fixed",
        "serving_satellite_present": True, "serving_beam_idle": False, "no_coverage_reason": None,
    }
    cell.update({key: record[key] for key in sp._COVERAGE_COVERED_SERVING_KEYS})
    return cell


def fake_engine_result(bbox, satellites, coverage_time, coverage_result_id, *, reverse=False, steering=5.0,
                       config_hash=None) -> dict:
    """A v2 Earth-fixed engine result for a 2x2 grid over `bbox`: one
    assignment row per satellite, in `satellites` order or reversed, so a
    component's local assignment_index values can differ from its siblings'."""
    west, south, east, north = bbox
    time = normalize_simulation_time(coverage_time)[0]
    order = [sat["id"] for sat in satellites]
    if reverse:
        order.reverse()
    table = [_assignment(sat_id, index, time, steering if sat_id == "SAT-1" else 5.0) for index, sat_id in enumerate(order)]
    by_sat = {record["sat_id"]: record for record in table}
    lats, lons = [south + 0.25, north - 0.25], [west + 0.25, east - 0.25]
    cells = []
    for row in range(2):
        for col in range(2):
            if (row, col) == (1, 1) or not order:
                cells.append(_no_serving(row, col, lats[row], lons[col], time))
            else:
                sat_id = "SAT-1" if col == 0 else "SAT-2"
                cells.append(_served(row, col, lats[row], lons[col], by_sat[sat_id], -80.0 - row - col))
    bounds = {"west": west, "south": south, "east": east, "north": north, "latSteps": 2, "lonSteps": 2,
              "latStep": (north - south) / 2, "lonStep": (east - west) / 2}
    return {
        "result_schema_version": 2,
        "coverage_config_hash": config_hash or f"cfg-{west}-{south}",
        "coverage_result_id": coverage_result_id,
        "coverage_time": time,
        "pointing_mode": "earth_fixed",
        "satellite_order": order,
        "points": cells,
        "bounds": bounds,
        "num_points": len(cells),
        "coverage": {"assignment_table": table, "grid_points": cells},
    }


def _stored(result: dict) -> dict:
    """The stored-timestep shape of an engine result (UI temporal / live / replay)."""
    return {
        "time_iso": result["coverage_time"], "grid": result["points"], "bounds": result["bounds"],
        "satellites": copy.deepcopy(SATS),
        **{key: result[key] for key in ("result_schema_version", "coverage_config_hash", "coverage_result_id",
                                         "coverage_time", "pointing_mode", "satellite_order")},
        "assignment_table": result["coverage"]["assignment_table"],
    }


# --- adapters and the normalized-only helper -------------------------------------


def test_each_source_adapts_to_one_normalized_shape():
    engine = fake_engine_result((76, 12, 77, 13), SATS, T0, "run-1")
    chunks = sp.adapt_coverage_merge_chunks(
        [("engine", engine), ("ui_temporal", _stored(engine)), ("live_poll", _stored(engine)), ("replay", _stored(engine))]
    )
    assert [chunk["source_kind"] for chunk in chunks] == ["engine", "ui_temporal", "live_poll", "replay"]
    assert [chunk["chunk_id"] for chunk in chunks] == [f"merge-chunk-{i:06d}" for i in range(4)]
    for chunk in chunks:
        assert set(chunk) == sp._COVERAGE_MERGE_CHUNK_KEYS
        assert chunk["grid_points"] == engine["points"] and chunk["assignment_table"] == engine["coverage"]["assignment_table"]
        assert chunk["satellite_order"] == ["SAT-1", "SAT-2"] and chunk["coverage_time"] == T0
    # The engine count is mapped; a stored timestep has none, and none is synthesized.
    assert chunks[0]["summary"]["num_points"] == 4
    assert all(chunk["summary"]["num_points"] is None for chunk in chunks[1:])
    merged, errors = sp.merge_coverage_assignment_chunks(chunks)
    assert errors == [] and merged["num_points"] == 4


def test_the_helper_refuses_anything_but_normalized_chunks():
    engine = fake_engine_result((76, 12, 77, 13), SATS, T0, "run-1")
    assert sp.merge_coverage_assignment_chunks([engine]) == (None, CONFLICT)
    assert sp.merge_coverage_assignment_chunks([_stored(engine)]) == (None, CONFLICT)
    (chunk,) = sp.adapt_coverage_merge_chunks([("engine", engine)])
    assert sp.merge_coverage_assignment_chunks([{**chunk, "grid": []}]) == (None, CONFLICT)
    assert sp.merge_coverage_assignment_chunks([{**chunk, "source_kind": "browser"}]) == (None, CONFLICT)
    # Two chunks with one merge-local id would share remap entries.
    assert sp.merge_coverage_assignment_chunks([chunk, dict(chunk)]) == (None, CONFLICT)


@pytest.mark.parametrize(
    "kind, mutate",
    [
        ("engine", lambda r: r.update(grid=r["points"])),  # a stored alias on an engine result
        ("engine", lambda r: r["coverage"].update(grid_points=[])),  # points and grid_points disagree
        ("engine", lambda r: r.update(assignment_table=[])),  # top-level and nested tables disagree
        ("ui_temporal", lambda r: r.update(points=[])),  # browser satellites beside the grid
        ("live_poll", lambda r: r.update(coverage={"grid_points": r["grid"]})),  # an engine block in a stored timestep
        ("replay", lambda r: r.pop("grid")),
        ("replay", lambda r: r.update(assignment_table=None)),
    ],
)
def test_a_mixed_or_missing_alias_is_refused_by_its_adapter(kind, mutate):
    engine = fake_engine_result((76, 12, 77, 13), SATS, T0, "run-1")
    raw = copy.deepcopy(engine if kind == "engine" else _stored(engine))
    mutate(raw)
    assert sp.merge_coverage_sources([(kind, raw)]) == (None, CONFLICT)


def test_a_v2_chunk_must_carry_its_own_coverage_time():
    stored = _stored(fake_engine_result((76, 12, 77, 13), SATS, T0, "run-1"))
    stored.pop("coverage_time")  # time_iso alone is not read in its place
    assert sp.merge_coverage_sources([("ui_temporal", stored)]) == (None, ["coverage_time_invalid"])


def test_a_source_chunk_id_is_kept_apart_from_the_merge_local_id():
    engine = fake_engine_result((76, 12, 77, 13), SATS, T0, "run-1")
    first, second = copy.deepcopy(engine), copy.deepcopy(engine)
    first["chunk_id"] = second["chunk_id"] = "poll-7"  # repeated after a save/load
    chunks = sp.adapt_coverage_merge_chunks([("engine", first), ("engine", second)])
    assert [chunk["source_chunk_id"] for chunk in chunks] == ["poll-7", "poll-7"]
    assert len({chunk["chunk_id"] for chunk in chunks}) == 2
    merged, errors = sp.merge_coverage_assignment_chunks(chunks)
    assert errors == [] and len(merged["coverage"]["assignment_table"]) == 2


def test_a_large_chunk_is_validated_without_building_a_canonical_copy_per_row(monkeypatch):
    calls = []
    real = sp._coverage_merge_equality_value

    def counting(key, value):
        calls.append(key)
        return real(key, value)

    monkeypatch.setattr(sp, "_coverage_merge_equality_value", counting)
    engine = fake_engine_result((76, 12, 77, 13), SATS, T0, "run-1")
    assert sp.merge_coverage_sources([("engine", engine)])[1] == []
    # Only the covered cells' serving fields are compared, not every field of every row.
    assert len(calls) <= 2 * len(sp._COVERAGE_COVERED_SERVING_KEYS) * 3 + 50


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 10**400])
def test_a_non_finite_or_oversized_number_is_still_refused(value):
    engine = fake_engine_result((76, 12, 77, 13), SATS, T0, "run-1")
    engine["points"][0]["cn_db"] = value
    assert sp.merge_coverage_sources([("engine", engine)]) == (None, CONFLICT)


# --- polygon: components become one polygon-run envelope --------------------------

REGIONS = [
    {
        "id": "poly-a", "name": "A", "step_km": 10.0, "requested_step_km": 10.0,
        "geojson": {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [[[76, 12], [81, 12], [81, 13], [76, 12]]]}},
        "components": [
            {"bbox": (76.0, 12.0, 77.0, 13.0), "center_lat": 12.5, "center_lon": 76.5, "step_km": 10.0, "requested_step_km": 10.0},
            {"bbox": (80.0, 12.0, 81.0, 13.0), "center_lat": 12.5, "center_lon": 80.5, "step_km": 10.0, "requested_step_km": 10.0},
        ],
    },
    {
        "id": "poly-b", "name": "B", "step_km": 10.0, "requested_step_km": 10.0,
        "geojson": {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [[[84, 12], [85, 12], [85, 13], [84, 12]]]}},
        "components": [
            {"bbox": (84.0, 12.0, 85.0, 13.0), "center_lat": 12.5, "center_lon": 84.5, "step_km": 10.0, "requested_step_km": 10.0},
        ],
    },
]


@pytest.fixture
def polygon_engine(monkeypatch):
    """The engine stand-in and the shapely-backed geometry the polygon paths
    call (the polygon shape filter keeps every point here)."""
    state = {"calls": [], "disagree": False}

    def build(center_lat, center_lon, step_km, *, satellites=None, bbox=None, coverage_time=None,
              coverage_result_id=None, pointing_mode="nadir", return_envelope=False, **_kwargs):
        assert pointing_mode == "earth_fixed" and return_envelope
        state["calls"].append(bbox)
        # The second component of polygon A lists the satellites the other way
        # round, so its rows' local assignment_index values point at the
        # other satellite in a sibling's table.
        reverse = bbox[0] == 80.0
        steering = 7.0 if state["disagree"] and reverse else 5.0
        return fake_engine_result(bbox, satellites, coverage_time, coverage_result_id, reverse=reverse, steering=steering)

    monkeypatch.setattr(sp, "build_coverage_grid", build)
    _patch_polygon_geometry(monkeypatch)
    return state


def _patch_polygon_geometry(monkeypatch):
    monkeypatch.setattr(sp, "polygon_parts_lonlat", lambda geojson: [[[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 0.0)]]])
    monkeypatch.setattr(sp, "filter_points_to_shape", lambda points, parts, shape=None: list(points))
    monkeypatch.setattr(sp, "area_km2_multipart", lambda parts: 1.0)
    monkeypatch.setattr(sp, "buffered_multipart_shape", lambda parts: None)
    monkeypatch.setattr(sp, "load_polygon_geojson", lambda key, user_id=None: REGIONS[0]["geojson"])


@pytest.fixture
def polygon_http_engine(monkeypatch):
    """The radio engine as the UI sees it over HTTP. Inside the engine
    `points` and `coverage.grid_points` are one list; the JSON body decodes
    them into two equal lists. Only the HTTP call is replaced, so the real
    build_coverage_grid runs."""
    state = {"calls": []}

    def radio(*_args, satellites=None, bbox=None, coverage_time=None, coverage_result_id=None, **_kwargs):
        state["calls"].append(bbox)
        decoded = json.loads(json.dumps(
            fake_engine_result(bbox, satellites, coverage_time, coverage_result_id, reverse=bbox[0] == 80.0)
        ))
        assert decoded["points"] == decoded["coverage"]["grid_points"]
        assert decoded["points"] is not decoded["coverage"]["grid_points"]
        return decoded

    monkeypatch.setattr(sp, "_radio_coverage_http", radio)
    _patch_polygon_geometry(monkeypatch)
    return state


def _every_row(ts: dict):
    yield from ts.get("grid") or []
    for polygon in ts.get("polygons") or []:
        yield from polygon.get("grid") or []
        for component in polygon.get("components") or []:
            yield from component.get("grid") or []


def assert_every_index_resolves(ts: dict, table: list[dict] | None = None):
    """Every nonnegative assignment_index names the row of its own serving
    satellite in the one table the timestep (or response) carries."""
    table = ts["assignment_table"] if table is None else table
    assert [record["assignment_index"] for record in table] == list(range(len(table)))
    checked = 0
    for row in _every_row(ts):
        index = row["assignment_index"]
        if index < 0:
            continue
        record = table[index]
        assert record["sat_id"] == row["sat_id"], (row, record)
        assert record["serving_target_id"] == row["serving_target_id"]
        checked += 1
    assert checked > 0


def _snapshot(polygon_engine_state, result_id="poly-run-1", grid_kwargs=None):
    envelope: dict = {}
    with sp.APP.test_request_context("/"):
        session["user"] = {"sub": USER}
        bucket, flat, _aggregate = sp._compute_polygon_snapshot(
            copy.deepcopy(REGIONS), copy.deepcopy(SATS), grid_kwargs or {}, 10.0, user_id=USER, pointing_mode="earth_fixed",
            targets=[], coverage_time=T0, coverage_result_id=result_id, configured_satellite_manifest=[],
            coverage_envelope=envelope,
        )
    return {"time_iso": T0, "grid": flat, "bounds": bucket[0]["bounds"], "polygons": bucket, **envelope}


def test_a_polygon_snapshot_carries_one_envelope_every_row_resolves_against(polygon_engine):
    ts = _snapshot(polygon_engine)
    assert len(polygon_engine["calls"]) == 3  # one engine call per component
    assert ts["result_schema_version"] == 2 and ts["coverage_result_id"] == "poly-run-1"
    assert ts["pointing_mode"] == "earth_fixed" and ts["coverage_time"] == T0
    assert ts["satellite_order"] == ["SAT-1", "SAT-2"]
    assert [record["sat_id"] for record in ts["assignment_table"]] == ["SAT-1", "SAT-2"]
    assert_every_index_resolves(ts)
    # The reversed component's SAT-1 rows were local index 1; they are 0 now.
    reversed_component = ts["polygons"][0]["components"][1]["grid"]
    assert {row["assignment_index"] for row in reversed_component if row["sat_id"] == "SAT-1"} == {0}
    assert sp.coverage_series_merge_errors([ts], "ui_temporal") == []


def test_a_polygon_snapshot_merges_when_the_engine_result_arrives_over_http(polygon_http_engine):
    """The polygon paths tag every cell of a component's `points` with its
    polygon id, name and granularity. A decoded engine result also carries the
    grid as `coverage.grid_points`; if that stayed a separate list it would no
    longer match `points`, and every Earth-fixed polygon component would be
    refused as conflicting_coverage_assignment_chunk."""
    # build_coverage_grid itself runs here, so it needs the RF arguments the
    # routes pass; the stand-in engine ignores their values.
    rf = {"eirp_dbw": 40.0, "rx_gain_dbi": 30.0, "beamwidth_deg": 3.0, "frequency_hz": 12.0e9}
    ts = _snapshot(polygon_http_engine, grid_kwargs=rf)
    assert len(polygon_http_engine["calls"]) == 3  # one engine call per component
    assert ts["result_schema_version"] == 2 and ts["pointing_mode"] == "earth_fixed"
    assert_every_index_resolves(ts)
    assert sp.coverage_series_merge_errors([ts], "ui_temporal") == []


def test_an_engine_result_whose_two_grids_really_differ_is_still_a_conflict():
    """Only lists that are equal are made one; a real disagreement between
    `points` and `coverage.grid_points` is left for the merge to refuse."""
    result = json.loads(json.dumps(
        fake_engine_result((0.0, 0.0, 1.0, 1.0), SATS, T0, "run-1")
    ))
    result["coverage"]["grid_points"][0]["rx_dbm"] = -1.0
    assert sp._share_engine_grid_points(result)["coverage"]["grid_points"] is not result["points"]
    _merged, errors = sp.merge_coverage_sources([("engine", result)])
    assert errors == CONFLICT


def test_polygon_components_that_disagree_on_an_assignment_are_a_conflict(polygon_engine):
    polygon_engine["disagree"] = True
    with pytest.raises(sp.CoverageMergeError) as exc:
        _snapshot(polygon_engine)
    assert exc.value.codes == CONFLICT


def test_a_polygon_runs_config_hash_is_stable_and_names_its_components(polygon_engine):
    first, second = _snapshot(polygon_engine), _snapshot(polygon_engine)
    assert first["coverage_config_hash"] == second["coverage_config_hash"]
    assert first["coverage_config_hash"] not in {"cfg-76.0-12.0", "cfg-80.0-12.0", "cfg-84.0-12.0"}


def test_a_stored_polygon_timestep_with_a_dangling_index_does_not_merge(polygon_engine):
    ts = _snapshot(polygon_engine)
    ts["polygons"][1]["components"][0]["grid"][0]["assignment_index"] = 5
    assert sp.coverage_series_merge_errors([ts], "replay") == CONFLICT
    flat_only = _snapshot(polygon_engine)
    flat_only["grid"] = copy.deepcopy(flat_only["grid"])
    flat_only["grid"][0]["assignment_index"] = 1  # the flattened row names the other satellite
    assert sp.coverage_series_merge_errors([flat_only], "replay") == CONFLICT


def test_a_live_polygon_poll_merges_only_with_the_same_run(polygon_engine):
    first = _snapshot(polygon_engine)
    later = _snapshot(polygon_engine)
    for key, value in (("coverage_time", "2026-01-01T00:00:05.000Z"), ("time_iso", "2026-01-01T00:00:05.000Z")):
        later[key] = value
    for row in _every_row(later):
        row["time"] = "2026-01-01T00:00:05.000Z"
    for record in later["assignment_table"]:
        record["time"] = "2026-01-01T00:00:05.000Z"
    assert sp.coverage_poll_merge_errors([first], later) == []
    other_run = copy.deepcopy(later)
    other_run["coverage_result_id"] = "another-run"
    assert sp.coverage_poll_merge_errors([first], other_run) == CONFLICT


# --- routes: temporal polygon run through /timestep, CSV, viewer, replay ---------------

RF_SETTINGS = {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": None}
TARGETS_JSON = json.dumps([
    {"target_id": "T1", "label": "Target 1", "target_lat": 12.1, "target_lon": 76.1},
    {"target_id": "T2", "label": "Target 2", "target_lat": 12.2, "target_lon": 84.2},
])


def _ef_synthetic_params(**extra):
    return {
        "const_mode": "synthetic", "analysis_mode": "coverage", "num_planes": "1", "sats_per_plane": "2",
        "altitude_km": "550", "inclination_deg": "53", "cov_lat": "12.5", "cov_lon": "80", "cov_side": "100",
        "grid_granularity": "10", "min_el_deg": "10", "coverage_duration_h": str(2 * 60 / 3600),
        "coverage_step_s": "60", "frequency": "12", "eirp": "70", "rx_gain": "0", "beamwidth": "3",
        "rf_schema_version": "1", "clutter_mode": "disabled", "clutter_percentile": "50",
        "pointing_mode": "earth_fixed", "targets_json": TARGETS_JSON, "assignment_rule": "highest_elevation",
        "max_steer_deg": "60", "min_elevation_deg": "10", **extra,
    }


@pytest.fixture
def route_env(monkeypatch, polygon_engine):
    folder = Path(tempfile.mkdtemp(prefix="astra-merge-sources-"))
    written: list[dict] = []
    monkeypatch.setattr(sp, "PROJECTS_DIR", folder / "projects")
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: folder)
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda timesteps, *a, **k: written.extend(copy.deepcopy(timesteps)))
    monkeypatch.setattr(sp, "_build_polygon_regions", lambda us, user_id, emit_progress=True: (copy.deepcopy(REGIONS), None))
    monkeypatch.setattr(sp, "_polygon_regions_union_bbox", lambda regions: ((76.0, 12.0, 85.0, 13.0), 12.5, 80.5, 900.0))
    monkeypatch.setattr(sp, "_propagate_satellite_positions_batch", lambda sim_times, **k: [copy.deepcopy(SATS) for _ in sim_times])
    monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *a, **k: copy.deepcopy(SATS))
    sp._USER_STATES.pop(USER, None)
    with sp.APP.test_client() as client:
        with client.session_transaction() as sess:
            sess["user"] = {"sub": USER}
        yield client, written, polygon_engine
    sp._USER_STATES.pop(USER, None)
    shutil.rmtree(folder, ignore_errors=True)


def _run(client, params):
    loading = client.get("/globe_loading", query_string=params).get_data(as_text=True)
    run_id = re.search(r"runId: '([^']+)'", loading).group(1)
    return run_id, client.get("/globe", query_string={**params, "prepare": "1", "run_id": run_id})


def _viewer_config(client, params, run_id) -> dict:
    html = client.get("/globe", query_string={**params, "ready": "1", "run_id": run_id}).get_data(as_text=True)
    match = re.search(r"data-config='(.*?)'", html, re.S)
    assert match, html[:500]
    return json.loads(match.group(1).replace("&#39;", "'").replace("&quot;", '"').replace("&amp;", "&"))


def test_a_temporal_polygon_run_resolves_in_timestep_csv_and_viewer(route_env):
    client, written, _engine = route_env
    params = _ef_synthetic_params(area_of_interest_mode="polygon")
    run_id, prepared = _run(client, params)
    assert prepared.status_code == 200 and prepared.get_json().get("ready") is True, prepared.get_json()

    assert len(written) >= 2
    timesteps = [client.get(f"/timestep/{i}?run_id={run_id}").get_json() for i in range(len(written))]
    hashes = set()
    for ts in timesteps:
        assert ts["result_schema_version"] == 2, ts
        assert_every_index_resolves(ts)
        hashes.add((ts["coverage_config_hash"], ts["coverage_result_id"]))
    assert len(hashes) == 1  # one polygon-run identity across the series

    # The CSV gets the same timesteps, each row resolving against its own table.
    assert [ts["time_iso"] for ts in written] == [ts["time_iso"] for ts in timesteps]
    for csv_ts in written:
        assert_every_index_resolves(csv_ts)

    config = _viewer_config(client, params, run_id)
    assert config["result_schema_version"] == 2
    assert_every_index_resolves(config, config["assignment_table"])


def test_a_polygon_replay_resolves_after_save_and_load_and_a_corrupt_one_is_refused(route_env):
    client, _written, _engine = route_env
    params = _ef_synthetic_params(area_of_interest_mode="polygon")
    run_id, prepared = _run(client, params)
    assert prepared.get_json().get("ready") is True, prepared.get_json()
    us = sp._USER_STATES[USER]
    with us.run_registry_lock:
        stored = copy.deepcopy(us.run_registry[run_id].state.precomputed_timesteps)

    project = sp.PROJECTS_DIR / USER / "replayed"
    project.mkdir(parents=True)
    (project / "replay.json").write_text(json.dumps({"analysis_type": "coverage", "timesteps": stored, "rf_settings": RF_SETTINGS}), encoding="utf-8")
    loaded = client.post("/load_replay/replayed")
    assert loaded.status_code == 200, loaded.get_json()
    viewer = client.get("/globe", query_string={"replay_mode": "1"})
    assert viewer.status_code == 200
    first = client.get("/timestep/0").get_json()
    assert_every_index_resolves(first)

    corrupt = copy.deepcopy(stored)
    corrupt[1]["polygons"][0]["components"][1]["grid"][0]["assignment_index"] = 9
    (project / "replay.json").write_text(json.dumps({"analysis_type": "coverage", "timesteps": corrupt, "rf_settings": RF_SETTINGS}), encoding="utf-8")
    refused = client.post("/load_replay/replayed")
    assert refused.status_code == 500
    assert refused.get_json()["error"] == "coverage_assignment_merge_failed"
    assert refused.get_json()["errors"][0]["code"] == CONFLICT[0]
    # The earlier, valid replay is still the one installed.
    assert sp.coverage_series_merge_errors(sp._USER_STATES[USER].precomputed_timesteps, "replay") == []


def test_a_temporal_run_whose_timesteps_do_not_merge_fails_before_its_csv(route_env, monkeypatch):
    client, written, engine = route_env
    calls = {"n": 0}

    def build(center_lat, center_lon, step_km, *, satellites=None, bbox=None, coverage_time=None,
              coverage_result_id=None, **_kwargs):
        calls["n"] += 1
        # The second timestep claims another configuration: not one series.
        config_hash = "cfg-a" if coverage_time.startswith("2") and calls["n"] == 1 else f"cfg-{calls['n']}"
        return fake_engine_result(bbox or (76.0, 12.0, 77.0, 13.0), satellites, coverage_time, coverage_result_id,
                                  config_hash=config_hash)

    monkeypatch.setattr(sp, "build_coverage_grid", build)
    monkeypatch.setenv("RADIO_ENGINE_WORKERS", "1")
    params = _ef_synthetic_params(cov_lat="12.5", cov_lon="76.5")
    run_id, prepared = _run(client, params)
    assert prepared.status_code == 500
    assert prepared.get_json()["error"] == "coverage_assignment_merge_failed"
    assert written == []
    # The run failed with the merge envelope; nothing of it is readable as a series.
    failed = client.get(f"/timestep/0?run_id={run_id}")
    assert failed.status_code in {404, 500}


# --- the other series consumers: live /poll, Save Project, replay viewer --------------


def test_a_live_poll_that_does_not_merge_fails_before_anything_is_kept(monkeypatch, tmp_path):
    from tests import test_live_coverage_csv_single_write as live

    sp.APP.config["TESTING"] = True
    sp._USER_STATES.pop(live.USER_ID, None)
    with sp.APP.test_client() as client:
        with client.session_transaction() as sess:
            sess["user"] = {"sub": live.USER_ID}
        us = live._start_live_recording("earth_fixed")
        live._stub_engine(monkeypatch)
        appended = live._capture_appends(monkeypatch, tmp_path)
        assert client.get("/poll").status_code == 200

        real_build = sp.build_coverage_grid

        def another_configuration(*args, **kwargs):
            result = real_build(*args, **kwargs)
            result["coverage_config_hash"] = "hash-2"  # not this session's series
            return result

        monkeypatch.setattr(sp, "build_coverage_grid", another_configuration)
        refused = client.get("/poll")
    sp._USER_STATES.pop(live.USER_ID, None)

    assert refused.status_code == 500
    assert refused.get_json()["error"] == "coverage_assignment_merge_failed"
    assert len(us.live_session_timesteps) == 1  # nothing appended
    assert len(appended) == 1  # and no CSV row for it


def test_a_coverage_run_whose_timesteps_do_not_merge_is_not_saved_with_its_results():
    from tests import test_save_project_run_binding as save

    first = _stored(fake_engine_result((76, 12, 77, 13), SATS, T0, "live-1"))
    second = _stored(fake_engine_result((76, 12, 77, 13), SATS, "2026-01-01T00:00:05.000Z", "live-2"))
    for ts in (first, second):
        for row in ts["grid"]:
            row["time"] = ts["coverage_time"]
        for record in ts["assignment_table"]:
            record["time"] = ts["coverage_time"]
    data_dir = Path(tempfile.mkdtemp(prefix="astra-merge-save-"))
    try:
        import os

        from astra_shared import live_source_store

        os.environ["ASTRA_DATA_DIR"] = str(data_dir / "data")
        (data_dir / "data").mkdir()
        live_source_store.init_schema()
        original = sp.PROJECTS_DIR
        sp.PROJECTS_DIR = data_dir / "projects"
        sp._USER_STATES.pop(save.USER, None)
        with sp.APP.test_client() as client:
            with client.session_transaction() as sess:
                sess["user"] = {"sub": save.USER}
            state = save._run_state("A", save.EPOCH_A, 3.0, 41.0)
            state.live_session_timesteps = [first, second]
            save._run_folder(data_dir, "runCov", "A")
            save._reserve("runCov", "coverage", state)
            response, _progress = save._save(client, save._payload("not-merging", mode="coverage", run_id="runCov"))
    finally:
        sp.PROJECTS_DIR = original
        sp._USER_STATES.pop(save.USER, None)
        os.environ.pop("ASTRA_DATA_DIR", None)
        shutil.rmtree(data_dir, ignore_errors=True)

    assert response.status_code == 409
    body = response.get_json()
    assert body["code"] == "coverage_assignment_merge_failed"
    assert body["errors"][0]["code"] == CONFLICT[0]


def test_the_replay_viewer_is_not_built_from_a_series_that_does_not_merge(monkeypatch):
    first = _stored(fake_engine_result((76, 12, 77, 13), SATS, T0, "replay-1"))
    clash = copy.deepcopy(first)
    clash["grid"][0]["rx_dbm"] = -10.0  # the same time and cell, different content
    sp._USER_STATES.pop(USER, None)
    with sp.APP.test_client() as client:
        with client.session_transaction() as sess:
            sess["user"] = {"sub": USER}
        client.get("/")  # creates the user state
        sp.get_user_state(USER).precomputed_timesteps = [first, clash]
        refused = client.get("/globe", query_string={"replay_mode": "1"})
        sp.get_user_state(USER).precomputed_timesteps = [first]
        shown = client.get("/globe", query_string={"replay_mode": "1"})
    sp._USER_STATES.pop(USER, None)

    assert refused.status_code == 500
    assert refused.get_json()["error"] == "coverage_assignment_merge_failed"
    assert shown.status_code == 200
    html = shown.get_data(as_text=True)
    assert "assignment_table" in html  # the first frame's envelope reaches the viewer


def test_a_live_polygon_session_polls_one_mergeable_series_through_the_route(polygon_engine, monkeypatch, tmp_path):
    # R7-02 + R7-05 at the route: every live polygon poll carries the
    # polygon-run envelope, its rows (stored, returned and written to the CSV)
    # resolve against it, and a poll whose components disagree fails the run
    # before anything is kept.
    from tests import test_live_coverage_csv_single_write as live

    monkeypatch.setattr(sp, "_build_polygon_regions", lambda us, user_id, emit_progress=True: (copy.deepcopy(REGIONS), None))
    monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *a, **k: copy.deepcopy(SATS))
    sp.APP.config["TESTING"] = True
    sp._USER_STATES.pop(live.USER_ID, None)
    with sp.APP.test_client() as client:
        with client.session_transaction() as sess:
            sess["user"] = {"sub": live.USER_ID}
        us = live._start_live_recording("earth_fixed")
        us.coverage_aoi["area_of_interest_mode"] = "polygon"
        # A live run's manifest, built from its TLEs when the session started
        # (without one, /poll mints a new session result id on every poll).
        us.live_configured_satellite_manifest = [
            {"id": sat["id"], "order_index": index, "tle_line1_hash": "a" * 64, "tle_line2_hash": "b" * 64}
            for index, sat in enumerate(SATS)
        ]
        appended = live._capture_appends(monkeypatch, tmp_path)

        responses = [client.get("/poll") for _ in range(2)]
        stored = list(us.live_session_timesteps)
        polygon_engine["disagree"] = True
        refused = client.get("/poll")
    sp._USER_STATES.pop(live.USER_ID, None)

    for response in responses:
        assert response.status_code == 200, response.get_json()
        body = response.get_json()
        assert body["result_schema_version"] == 2 and body["polygons"], body.keys()
        assert_every_index_resolves(body)
    assert len(stored) == 2
    assert len({(ts["coverage_config_hash"], ts["coverage_result_id"]) for ts in stored}) == 1
    for ts in stored:
        assert ts["coverage_result_id"] == "live-session-1"
        assert_every_index_resolves(ts)
    assert sp.coverage_series_merge_errors(stored, "live_poll") == []
    assert len(appended) == 2
    for csv_ts in appended:
        assert_every_index_resolves(csv_ts)

    assert refused.status_code == 500
    assert refused.get_json()["error"] == "coverage_assignment_merge_failed"
    assert len(us.live_session_timesteps) == 2 and len(appended) == 2
