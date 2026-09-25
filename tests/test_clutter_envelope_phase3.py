"""Phase 3 clutter counts across the engine-to-UI boundary."""

from pathlib import Path

from engine_client import GridResult
from progress_state import ProgressState
from satellite_planner import APP
from satellite_planner import _record_clutter_grid_result, _run_clutter_envelope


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
    assert envelope["rf_schema_version"] == 1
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


def test_multibeam_fallback_records_clutter_counts():
    source = (Path(__file__).resolve().parents[1] / "satellite_planner.py").read_text(encoding="utf-8")
    assert "_fallback_cinr = _compute_cinr(" in source
    assert "_record_clutter_grid_result(us.progress, _fallback_cinr)" in source
