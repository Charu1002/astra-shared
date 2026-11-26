"""CLI coverage and multibeam CINR filter their CSV rows to the preset boundary
(PR #101 review, P1-2), through the same helper as the web app."""

import datetime as dt
from pathlib import Path

import pytest

import cli_config
import cli_engine
from engine_client import GridResult

# A 2x2 degree square. Of the 4 x 4 whole-degree grid, exactly the four points
# at lat/lon 1 and 2 fall inside it.
SQUARE = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[0.5, 0.5], [2.5, 0.5], [2.5, 2.5], [0.5, 2.5], [0.5, 0.5]]],
            },
        }
    ],
}
INSIDE = {(1.0, 1.0), (1.0, 2.0), (2.0, 1.0), (2.0, 2.0)}
SLIVER = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[1.2, 1.2], [1.4, 1.2], [1.4, 1.4], [1.2, 1.4], [1.2, 1.2]]],
            },
        }
    ],
}
EPOCH = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
RF_PARAMS = {"rf_schema_version": 1, "clutter_mode": "disabled", "freq_hz": 12e9, "eirp_dbw": 70.0}


def _bbox_grid(**extra):
    return [{"lat": float(lat), "lon": float(lon), "rx": -90.0, **extra} for lat in range(4) for lon in range(4)]


def _points(grid):
    return {(p["lat"], p["lon"]) for p in grid}


def _stub_boundary(monkeypatch, boundary):
    loaded = []

    def load(*args, **kwargs):
        loaded.append((args, kwargs))
        return boundary

    monkeypatch.setattr(cli_config, "load_country_boundary", load)
    monkeypatch.setattr(cli_config, "load_city_boundary", load)
    return loaded


def _run_coverage(monkeypatch, tmp_path, analysis_params, n_steps=2):
    engine_bboxes = []
    written = []
    messages = []

    def fake_coverage(*args, **kwargs):
        engine_bboxes.append(kwargs.get("bbox"))
        return GridResult(_bbox_grid(), {}, None, {"total": 16, "data_unavailable": 0})

    monkeypatch.setattr(cli_engine, "_radio_coverage_http", fake_coverage)
    monkeypatch.setattr(cli_engine, "write_coverage_grid_csv", lambda ts, out, **k: written.extend(ts))
    positions = [{"id": "SAT", "lat": 1.5, "lon": 1.5, "alt_km": 550.0}]
    state = cli_engine.ConstellationState(
        epoch=EPOCH,
        precomputed_positions={(EPOCH + dt.timedelta(seconds=i)).isoformat(): positions for i in range(n_steps)},
    )
    params = {"duration_h": n_steps / 3600, "step_s": 1, "granularity_km": 25, **analysis_params}
    cli_engine.run_coverage(state, {}, RF_PARAMS, params, tmp_path, progress_cb=messages.append)
    return written, engine_bboxes, messages


def test_cli_coverage_csv_keeps_only_points_inside_the_country_boundary(monkeypatch, tmp_path: Path):
    loaded = _stub_boundary(monkeypatch, SQUARE)

    written, engine_bboxes, messages = _run_coverage(monkeypatch, tmp_path, {"country_preset": "japan"})

    assert len(written) == 2
    assert all(_points(ts["grid"]) == INSIDE for ts in written)
    # One load serves both the engine bbox and the CSV filter.
    assert len(loaded) == 1
    assert engine_bboxes == [cli_config.boundary_bbox(SQUARE)] * 2
    assert any("(8 rows)" in m for m in messages)


def test_cli_coverage_csv_filters_a_city_preset(monkeypatch, tmp_path: Path):
    _stub_boundary(monkeypatch, SQUARE)

    written, _bboxes, _messages = _run_coverage(
        monkeypatch, tmp_path, {"preset_type": "city", "city_preset": "japan/tokyo"}
    )

    assert all(_points(ts["grid"]) == INSIDE for ts in written)


def test_cli_coverage_without_a_preset_writes_the_whole_grid(monkeypatch, tmp_path: Path):
    _stub_boundary(monkeypatch, SQUARE)

    written, engine_bboxes, messages = _run_coverage(monkeypatch, tmp_path, {"lat": 1.5, "lon": 1.5})

    assert all(len(ts["grid"]) == 16 for ts in written)
    assert engine_bboxes == [None, None]
    assert not any(m.startswith("Warning:") for m in messages)


def test_cli_coverage_warns_when_no_point_is_inside(monkeypatch, tmp_path: Path):
    _stub_boundary(monkeypatch, SLIVER)

    written, _bboxes, messages = _run_coverage(
        monkeypatch, tmp_path, {"country_preset": "india", "state_preset": "chandigarh"}
    )

    assert all(ts["grid"] == [] for ts in written)
    warnings = [m for m in messages if m.startswith("Warning:")]
    assert len(warnings) == 1
    assert "Chandigarh, India" in warnings[0]
    assert "finer granularity" in warnings[0]


def test_cli_coverage_warns_when_the_filter_cannot_be_applied(monkeypatch, tmp_path: Path):
    _stub_boundary(monkeypatch, SQUARE)
    monkeypatch.setattr(cli_engine, "preset_boundary_shape", lambda boundary: None)

    written, _bboxes, messages = _run_coverage(monkeypatch, tmp_path, {"country_preset": "japan"})

    assert all(len(ts["grid"]) == 16 for ts in written)
    assert any("could not be applied" in m for m in messages)


def test_cli_coverage_clutter_sidecar_is_unchanged_by_the_filter(monkeypatch, tmp_path: Path):
    """The sidecar's clutter totals come from the engine's per-timestep tally
    over the computed grid; filtering the rows must not change them."""
    _stub_boundary(monkeypatch, SQUARE)
    captured = {}
    monkeypatch.setattr(
        cli_engine,
        "_radio_coverage_http",
        lambda *a, **k: GridResult(_bbox_grid(), {}, None, {"total": 16, "data_unavailable": 3}),
    )
    monkeypatch.setattr(cli_engine, "write_coverage_grid_csv", lambda ts, out, **k: captured.update(k))
    state = cli_engine.ConstellationState(
        epoch=EPOCH,
        precomputed_positions={EPOCH.isoformat(): [{"id": "SAT", "lat": 1.5, "lon": 1.5, "alt_km": 550.0}]},
    )
    rf = {**RF_PARAMS, "clutter_mode": "worldcover_p2108_p833", "clutter_percentile": 50.0}

    cli_engine.run_coverage(state, {}, rf, {"duration_h": 1 / 3600, "step_s": 1, "country_preset": "japan"}, tmp_path)

    notice = next(n for n in captured["clutter"]["notices"] if n["code"] == "clutter.data_unavailable")
    assert (notice["count"], notice["total"]) == (3, 16)


def _run_multibeam(monkeypatch, tmp_path, analysis_params):
    captured = {}
    messages = []

    def fake_multibeam(*args, **kwargs):
        captured["bbox"] = kwargs.get("bbox")
        return GridResult(_bbox_grid(cinr_db=12.0, cn_db=13.0), {}, None, {"total": 16, "data_unavailable": 0})

    def capture(timesteps, *args, **kwargs):
        captured["grid"] = timesteps[0]["grid"]
        captured["kwargs"] = kwargs

    monkeypatch.setattr("multibeam_cinr_client.compute_multibeam_cinr_grid", fake_multibeam)
    monkeypatch.setattr(
        cli_engine,
        "_constellation_geo_positions_http",
        lambda satellites, epoch_iso, timesteps, **kwargs: {
            timesteps[0]: [
                {
                    "name": "GEO",
                    "lat": 0.0,
                    "lon": 1.5,
                    "alt_km": 35786.0,
                    **({"client_sat_id": kwargs["client_sat_ids"][0]} if kwargs.get("client_sat_ids") else {}),
                }
            ]
        },
    )
    monkeypatch.setattr(cli_engine, "write_coverage_grid_csv", capture)
    state = cli_engine.ConstellationState(
        epoch=EPOCH,
        constellation_params={
            "mode": "geo",
            "satellites": [{"name": "GEO", "lon": 1.5}],
            "epoch_iso": EPOCH.isoformat(),
        },
    )
    params = {
        "beams": [{"label": "B1", "target_lat": 1.5, "target_lon": 1.5, "freq_group": 1}],
        "freq_reuse_factor": 1,
        "granularity_km": 25.0,
        **analysis_params,
    }
    cli_engine.run_multibeam_cinr(state, {}, RF_PARAMS, params, tmp_path, progress_cb=messages.append)
    return captured, messages


def test_cli_multibeam_csv_keeps_only_points_inside_the_boundary(monkeypatch, tmp_path: Path):
    _stub_boundary(monkeypatch, SQUARE)

    captured, messages = _run_multibeam(monkeypatch, tmp_path, {"country_preset": "india"})

    assert _points(captured["grid"]) == INSIDE
    assert captured["bbox"] == cli_config.boundary_bbox(SQUARE)
    assert captured["kwargs"]["include_multibeam"] is True
    assert any("(4 rows)" in m for m in messages)


def test_cli_multibeam_without_a_preset_writes_the_whole_grid(monkeypatch, tmp_path: Path):
    _stub_boundary(monkeypatch, SQUARE)

    captured, _messages = _run_multibeam(monkeypatch, tmp_path, {"lat": 1.5, "lon": 1.5, "side_length_km": 300})

    assert len(captured["grid"]) == 16
    assert captured["bbox"] is None


def test_resolve_bbox_still_returns_the_padded_boundary_bbox(monkeypatch):
    _stub_boundary(monkeypatch, SQUARE)

    assert cli_config.resolve_bbox({"country_preset": "japan"}) == pytest.approx((0.4, 0.4, 2.6, 2.6))
    assert cli_config.resolve_bbox({"country_preset": "none"}) is None


@pytest.mark.parametrize(
    ("south", "north", "expected"),
    [
        (89.0, 90.0, (-0.05, 88.95, 1.05, 90.0)),
        (-90.0, -89.0, (-0.05, -90.0, 1.05, -88.95)),
    ],
    ids=["north-pole", "south-pole"],
)
def test_boundary_bbox_clamps_padded_latitude_at_the_poles(south, north, expected):
    boundary = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[0.0, south], [1.0, south], [1.0, north], [0.0, north], [0.0, south]]],
                },
            }
        ],
    }

    assert cli_config.boundary_bbox(boundary) == pytest.approx(expected)


@pytest.mark.parametrize("boundary", [{}, []])
def test_boundary_bbox_ignores_empty_or_malformed_boundary_values(boundary):
    assert cli_config.boundary_bbox(boundary) is None
