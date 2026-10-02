import json
from pathlib import Path

from astra_shared.clutter_config import ClutterTally, build_clutter_envelope

import satellite_planner as sp
from csv_writers import (
    export_manifest_path,
    write_coverage_grid_csv,
    write_multibeam_cinr_csv,
)

RF = {
    "rf_schema_version": 1,
    "clutter_mode": "worldcover_p2108_p833",
    "clutter_percentile": 50,
    "freq_hz": 17.7e9,
}
RF_DISABLED = {
    "rf_schema_version": 1,
    "clutter_mode": "disabled",
    "clutter_percentile": None,
    "freq_hz": 17.7e9,
}


def _timestep(timestamp: str) -> dict:
    return {
        "time_iso": timestamp,
        "grid": [
            {"lat": 12.0, "lon": 77.0, "sat_id": "SAT-1", "clutter": 0.0},
            {"lat": 13.0, "lon": 78.0, "sat_id": "SAT-1", "clutter": 0.0},
        ],
    }


def _read_manifest(csv_path):
    return json.loads(export_manifest_path(csv_path).read_text(encoding="utf-8"))


def test_manifest_append_republishes_accumulated_notice_totals(tmp_path):
    csv_path = tmp_path / "coverage_grid.csv"
    first = ClutterTally(total=2, data_unavailable=1)
    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:00:00Z")],
        csv_path,
        clutter=build_clutter_envelope(RF, first),
    )
    assert _read_manifest(csv_path)["clutter"]["notices"][0]["count"] == 1
    assert _read_manifest(csv_path)["clutter"]["notices"][0]["total"] == 2

    accumulated = ClutterTally(total=4, data_unavailable=1)
    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:01:00Z")],
        csv_path,
        append=True,
        clutter=build_clutter_envelope(RF, accumulated),
    )

    manifest = _read_manifest(csv_path)
    assert manifest["export_schema_version"] == 1
    assert manifest["clutter"]["model"] == "worldcover_p2108_p833"
    assert manifest["clutter"]["percentile"] == 50.0
    assert manifest["clutter"]["notices"][0]["count"] == 1
    assert manifest["clutter"]["notices"][0]["total"] == 4


def test_manifest_append_can_add_first_later_notice(tmp_path):
    csv_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:00:00Z")],
        csv_path,
        clutter=build_clutter_envelope(RF, ClutterTally(total=2)),
    )
    assert _read_manifest(csv_path)["clutter"]["notices"] == []

    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:01:00Z")],
        csv_path,
        append=True,
        clutter=build_clutter_envelope(RF, ClutterTally(total=4, data_unavailable=1)),
    )
    notice = _read_manifest(csv_path)["clutter"]["notices"][0]
    assert (notice["code"], notice["count"], notice["total"]) == (
        "clutter.data_unavailable",
        1,
        4,
    )


def test_overwrite_without_manifest_data_removes_stale_sidecar(tmp_path):
    csv_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:00:00Z")],
        csv_path,
        clutter=build_clutter_envelope(RF, ClutterTally(total=2)),
    )
    assert export_manifest_path(csv_path).exists()

    write_coverage_grid_csv([_timestep("2026-01-01T00:02:00Z")], csv_path)
    assert not export_manifest_path(csv_path).exists()


def test_enabled_overwrite_replaces_disabled_manifest_provenance(tmp_path):
    csv_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:00:00Z")],
        csv_path,
        clutter=build_clutter_envelope(RF_DISABLED, ClutterTally(total=2)),
    )
    assert _read_manifest(csv_path)["clutter"]["model"] == "disabled"

    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:02:00Z")],
        csv_path,
        clutter=build_clutter_envelope(RF, ClutterTally(total=2, data_unavailable=1)),
    )
    clutter = _read_manifest(csv_path)["clutter"]
    assert clutter["model"] == "worldcover_p2108_p833"
    assert clutter["rf_schema_version"] == 1
    assert clutter["percentile"] == 50.0
    assert (clutter["notices"][0]["count"], clutter["notices"][0]["total"]) == (1, 2)


def test_candidate_multiplicity_tally_is_not_expanded_in_manifest(tmp_path, monkeypatch):
    csv_path = tmp_path / "point_analysis.csv"
    engine_result = {
        "columns": ["sat_id", "clutter_db"],
        "rows": [["SAT-1", 0.0], ["SAT-2", 0.0], ["SAT-3", 0.0]],
        "clutter_counts": {"total": 1, "data_unavailable": 1},
    }
    monkeypatch.setattr(sp, "_radio_point_analysis_bulk", lambda *_args, **_kwargs: engine_result)
    sp.write_point_analysis_live_csv(
        satellites=[{"id": "SAT-1"}, {"id": "SAT-2"}, {"id": "SAT-3"}],
        ground_lat=12.0,
        ground_lon=77.0,
        time_iso="2026-01-01T00:00:00Z",
        out_path=csv_path,
        rf_params=RF,
        append=False,
        clutter_tally=ClutterTally(),
    )
    notice = _read_manifest(csv_path)["clutter"]["notices"][0]
    assert (notice["count"], notice["total"]) == (1, 1)

    sp.write_point_analysis_live_csv(
        satellites=[{"id": "SAT-1"}, {"id": "SAT-2"}, {"id": "SAT-3"}],
        ground_lat=12.0,
        ground_lon=77.0,
        time_iso="2026-01-01T00:01:00Z",
        out_path=csv_path,
        rf_params=RF,
        append=True,
        clutter_tally=ClutterTally(total=1, data_unavailable=1),
    )
    notice = _read_manifest(csv_path)["clutter"]["notices"][0]
    assert (notice["count"], notice["total"]) == (2, 2)


def test_coverage_append_without_clutter_envelope_is_rejected(tmp_path):
    csv_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(
        [_timestep("2026-01-01T00:00:00Z")],
        csv_path,
        clutter=build_clutter_envelope(RF, ClutterTally(total=2)),
    )

    try:
        write_coverage_grid_csv([_timestep("2026-01-01T00:01:00Z")], csv_path, append=True)
    except ValueError as exc:
        assert "requires a clutter envelope" in str(exc)
    else:
        raise AssertionError("append without clutter envelope must fail")

    assert _read_manifest(csv_path)["clutter"]["model"] == "worldcover_p2108_p833"


def test_point_live_append_uses_accumulated_tally(monkeypatch, tmp_path):
    csv_path = tmp_path / "point_analysis.csv"
    monkeypatch.setattr(
        sp,
        "_radio_point_analysis_bulk",
        lambda *_args, **_kwargs: {
            "columns": ["sat_id", "clutter_db"],
            "rows": [["SAT-1", 0.0]],
            "clutter_counts": {"total": 2, "data_unavailable": 0},
        },
    )

    sp.write_point_analysis_live_csv(
        satellites=[],
        ground_lat=12.0,
        ground_lon=77.0,
        time_iso="2026-01-01T00:01:00Z",
        out_path=csv_path,
        rf_params=RF,
        clutter_tally=ClutterTally(total=2, data_unavailable=1),
    )

    notice = _read_manifest(csv_path)["clutter"]["notices"][0]
    assert (notice["count"], notice["total"]) == (1, 4)


def test_multibeam_writer_publishes_matching_manifest(tmp_path):
    csv_path = tmp_path / "multibeam_cinr.csv"
    envelope = build_clutter_envelope(RF, ClutterTally(total=3, data_unavailable=1))

    write_multibeam_cinr_csv(
        grid=[],
        timestamp_iso="2026-01-01T00:00:00Z",
        sat_info={},
        beams=[],
        freq_reuse_factor=1,
        bandwidth_mhz=10.0,
        out_path=csv_path,
        clutter=envelope,
    )

    assert _read_manifest(csv_path)["clutter"] == envelope


def test_live_coverage_stopped_panel_exposes_manifest_download():
    template = (Path(__file__).resolve().parents[1] / "templates" / "coverage_viewer.html").read_text(
        encoding="utf-8"
    )

    stopped_panel = template.split('<div id="stopped-panel">', 1)[1].split("{% endif %}", 1)[0]
    assert 'id="open-coverage-manifest-btn"' in stopped_panel
    assert "openCoverageManifest()" in stopped_panel
