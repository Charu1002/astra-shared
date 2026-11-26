"""Phase 3 clutter counts across the engine-to-UI boundary."""

import json
from pathlib import Path

import multibeam_cinr_client
import pytest
from engine_client import GridResult
from progress_state import ProgressState
from satellite_planner import APP
import satellite_planner as sp
from satellite_planner import _record_clutter_grid_result, _run_clutter_envelope

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_grid_result_keeps_counts_without_changing_tuple_unpacking():
    counts = {"total": 2, "data_unavailable": 1, "rasterio_unavailable": False}
    result = GridResult([{"lat": 12.0}], {"min_lat": 12.0}, {"model": "disabled"}, counts)

    points, bounds = result
    assert points == [{"lat": 12.0}]
    assert bounds == {"min_lat": 12.0}
    assert result.clutter_counts == counts


def test_ui_aggregates_two_timestep_tallies_before_building_notice():
    progress = ProgressState()
    for _ in range(2):
        _record_clutter_grid_result(
            progress,
            GridResult([], {}, clutter_counts={"total": 2, "data_unavailable": 1}),
        )

    envelope = _run_clutter_envelope("worldcover_p2108_p833", 50.0, 12e9, progress)
    assert envelope["model"] == "worldcover_p2108_p833"
    assert envelope["rf_schema_version"] == 2
    assert envelope["percentile"] == 50.0
    assert [(notice["code"], notice["count"], notice["total"]) for notice in envelope["notices"]] == [
        ("clutter.data_unavailable", 2, 4)
    ]


def test_ui_tally_merge_ignores_masked_timestep_and_counts_admitted_timestep():
    progress = ProgressState()

    _record_clutter_grid_result(
        progress,
        GridResult([], {}, clutter_counts={"total": 0, "data_unavailable": 0}),
    )
    _record_clutter_grid_result(
        progress,
        GridResult([], {}, clutter_counts={"total": 3, "data_unavailable": 2}),
    )

    envelope = _run_clutter_envelope("worldcover_p2108_p833", 50.0, 12e9, progress)
    assert progress.clutter_tally.total == 3
    assert progress.clutter_tally.data_unavailable == 2
    assert [(notice["code"], notice["count"], notice["total"]) for notice in envelope["notices"]] == [
        ("clutter.data_unavailable", 2, 3)
    ]


def test_ui_tally_merge_preserves_rasterio_unavailable_from_engine_counts():
    progress = ProgressState()

    _record_clutter_grid_result(
        progress,
        GridResult(
            [],
            {},
            clutter_counts={
                "total": 3,
                "data_unavailable": 2,
                "rasterio_unavailable": True,
            },
        ),
    )

    envelope = _run_clutter_envelope("worldcover_p2108_p833", 50.0, 12e9, progress)
    assert progress.clutter_tally.rasterio_unavailable is True
    assert [notice["code"] for notice in envelope["notices"]] == [
        "clutter.rasterio_unavailable"
    ]


def test_form_receives_notice_texts_and_read_only_class_routing():
    with APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": "phase3-form-test"}
        response = client.get("/")

    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "clutter.below_0p5ghz" in html
    assert "Clutter is not modelled below 0.5 GHz" in html
    assert "CLUTTER_NOTICE_THRESHOLDS_GHZ" in html
    assert "Built-up (50)" in html
    assert "Fallback (no data or tile)" in html
    assert 'name="clutter_percentile"' in html


def _multibeam_prepare_params() -> dict:
    return {
        "const_mode": "geo",
        "analysis_mode": "coverage",
        "geo_source": "manual",
        "geo_satellites_json": json.dumps(
            [{"id": "GEO-1", "name": "GEO-1", "lat": 0.0, "lon": 77.0, "alt_km": 35786.0}]
        ),
        "multibeam_enabled": "1",
        "multibeam_json": json.dumps([{"label": "B1", "target_lat": 12.0, "target_lon": 77.0, "freq_group": 1}]),
        "freq_reuse_factor": "1",
        "rf_schema_version": "1",
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": "50",
        "eirp": "70",
        "rx_gain": "0",
        "frequency": "12",
        "antenna_model": "gaussian",
        "beamwidth": "3",
        "cov_lat": "12",
        "cov_lon": "77",
        "cov_side": "10",
        "grid_granularity": "10",
        "min_el_deg": "0",
        "step_s": "60",
        "prepare": "1",
    }


def _multibeam_grid_result() -> GridResult:
    return GridResult(
        [
            {
                "lat": 12.0,
                "lon": 77.0,
                "sat_id": "GEO-1",
                "beam_id": "B1",
                "cinr_db": 12.0,
            }
        ],
        {"min_lat": 12.0, "max_lat": 12.0, "min_lon": 77.0, "max_lon": 77.0},
        clutter_counts={"total": 4, "data_unavailable": 2},
    )


def _assert_multibeam_prepare_notice(response) -> None:
    assert response.status_code == 200
    body = response.get_json()
    assert body["ready"] is True
    assert [(notice["code"], notice["count"], notice["total"]) for notice in body["clutter"]["notices"]] == [
        ("clutter.data_unavailable", 2, 4)
    ]


def _assert_multibeam_csv_envelope(written):
    """The multi-beam coverage_grid.csv is written once, with the run's clutter envelope."""
    assert len(written) == 1
    kwargs = written[0]
    assert kwargs["include_multibeam"] is True
    assert kwargs["include_doppler"] is True
    assert [(notice["code"], notice["count"], notice["total"]) for notice in kwargs["clutter"]["notices"]] == [
        ("clutter.data_unavailable", 2, 4)
    ]


def test_multibeam_http_records_clutter_counts(monkeypatch):
    def fake_http_grid(**kwargs):
        sp.get_user_state("phase3-multibeam-http").progress.reset()
        return _multibeam_grid_result()

    monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", fake_http_grid)
    monkeypatch.setattr(
        multibeam_cinr_client,
        "compute_multibeam_cinr_grid",
        lambda **kwargs: pytest.fail("fallback should not run when HTTP returns a grid"),
    )
    written = []
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda *args, **kwargs: written.append(kwargs))
    monkeypatch.setattr(sp, "_publish_prepared_exports_to_run", lambda *args, **kwargs: None)

    with APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": "phase3-multibeam-http"}
        response = client.get("/globe", query_string=_multibeam_prepare_params())

    _assert_multibeam_prepare_notice(response)
    _assert_multibeam_csv_envelope(written)


def test_multibeam_fallback_records_clutter_counts(monkeypatch):
    def fake_multibeam_grid(**kwargs):
        sp.get_user_state("phase3-multibeam-fallback").progress.reset()
        return _multibeam_grid_result()

    monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", lambda **kwargs: None)
    monkeypatch.setattr(multibeam_cinr_client, "compute_multibeam_cinr_grid", fake_multibeam_grid)
    written = []
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda *args, **kwargs: written.append(kwargs))
    monkeypatch.setattr(sp, "_publish_prepared_exports_to_run", lambda *args, **kwargs: None)

    with APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": "phase3-multibeam-fallback"}
        response = client.get("/globe", query_string=_multibeam_prepare_params())

    _assert_multibeam_prepare_notice(response)
    _assert_multibeam_csv_envelope(written)


def test_multibeam_prepare_uses_run_scoped_clutter_recorder():
    source = (REPO_ROOT / "satellite_planner.py").read_text(encoding="utf-8")
    start = source.index("# Multibeam CINR branch")
    end = source.index("# Write CSV", start)
    multibeam_prepare = source[start:end]

    assert multibeam_prepare.count("_record_coverage_run_clutter_result(") == 2
    assert "_record_clutter_grid_result(" not in multibeam_prepare
