"""Tests for CLI polygon-AOI parity (cli_config._hydrate_polygon_files,
cli_config.build_polygon_regions, cli_engine.run_polygon_coverage).

Mirrors test_cli.py's structure and mocking conventions: fast config-level
tests need no engine; the integration test mocks cli_engine._radio_coverage_http
and the constellation-engine HTTP calls so the whole run_batch() pipeline runs
without a live engine.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from cli_config import build_polygon_regions, load_config, validate_config
from config_ui import MAX_GRID_POINTS
from polygon_geometry import estimate_point_count

SQUARE_A = {
    "type": "Feature",
    "properties": {"name": "RegionA"},
    "geometry": {
        "type": "Polygon",
        "coordinates": [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]],
    },
}

SQUARE_B = {
    "type": "Feature",
    "properties": {"name": "RegionB"},
    "geometry": {
        "type": "Polygon",
        "coordinates": [[[10.0, 10.0], [11.0, 10.0], [11.0, 11.0], [10.0, 11.0], [10.0, 10.0]]],
    },
}

# Overlaps SQUARE_A's right half ([0.5,0]-[1.5,1]).
SQUARE_A_OVERLAP = {
    "type": "Feature",
    "properties": {"name": "RegionA"},
    "geometry": {
        "type": "Polygon",
        "coordinates": [[[0.5, 0.0], [1.5, 0.0], [1.5, 1.0], [0.5, 1.0], [0.5, 0.0]]],
    },
}

TOO_SMALL = {
    "type": "Feature",
    "properties": {"name": "Tiny"},
    "geometry": {
        "type": "Polygon",
        # ~11m x 11m at the equator — far below MIN_POLYGON_AREA_KM2.
        "coordinates": [[[0.0, 0.0], [0.0001, 0.0], [0.0001, 0.0001], [0.0, 0.0001], [0.0, 0.0]]],
    },
}


def _write_geojson(path: Path, geojson: dict) -> None:
    path.write_text(json.dumps(geojson), encoding="utf-8")


def _base_config(polygon_files: list[str], **coverage_overrides) -> dict:
    coverage: dict = {
        "polygon_files": polygon_files,
        "min_el": 10,
        "duration_h": 0.01,
        "step_s": 60,
    }
    coverage.update(coverage_overrides)
    return {
        "constellation": {
            "mode": "synthetic",
            "synthetic": {
                "num_planes": 2,
                "sats_per_plane": 2,
                "altitude_km": 550,
                "inclination_deg": 53,
                "raan_spacing": 180,
                "phase_offset": 0,
                "pattern": "delta",
                "epoch": "2025-01-15T12:00",
                "duration_h": 0.01,
                "step_s": 60,
            },
        },
        "rf": {
            "frequency_ghz": 12,
            "eirp_dbw": 70,
            "rx_gain_dbi": 0,
            "beamwidth_deg": 4.5,
            "antenna_model": "gaussian",
            "rf_schema_version": 1,
            "clutter_mode": "disabled",
            "clutter_percentile": None,
            "additional_losses_db": 0,
            "polarization_loss_db": 0,
        },
        "analysis": {"mode": "coverage", "coverage": coverage},
    }


# ---------------------------------------------------------------------------
# Config-level: hydration + validation (no engine)
# ---------------------------------------------------------------------------


class TestPolygonConfigHydration:
    def test_load_config_hydrates_single_polygon_file(self, tmp_path: Path):
        _write_geojson(tmp_path / "a.geojson", SQUARE_A)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["a.geojson"])), encoding="utf-8")

        config = load_config(cfg_path)
        polygons = config["analysis"]["coverage"]["polygons"]

        assert len(polygons) == 1
        assert polygons[0]["name"] == "RegionA"
        assert "id" in polygons[0] and polygons[0]["id"]
        assert polygons[0]["area_km2"] > 0
        assert polygons[0]["geojson"]["properties"]["name"] == "RegionA"

    def test_polygon_id_is_reproducible_across_separate_loads(self, tmp_path: Path):
        # GAP-V4-04: polygon_id used to be uuid.uuid4() -- a fresh random
        # value every load, making CSV output impossible to diff/join across
        # two runs of the exact same config. Now derived deterministically
        # from (file, index-within-file), so the same config always
        # produces the same id.
        _write_geojson(tmp_path / "a.geojson", SQUARE_A)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["a.geojson"])), encoding="utf-8")

        first_id = load_config(cfg_path)["analysis"]["coverage"]["polygons"][0]["id"]
        second_id = load_config(cfg_path)["analysis"]["coverage"]["polygons"][0]["id"]
        assert first_id == second_id

    def test_set_override_for_granularity_km_reaches_hydrated_polygons(self, tmp_path: Path):
        # N10: _hydrate_polygon_files() used to run BEFORE --set overrides
        # were applied, baking each polygon's own granularity_km in from the
        # config file's original (un-overridden) value -- a later
        # `--set analysis.coverage.granularity_km=X` landed in the config
        # correctly but had zero effect on the already-hydrated polygons.
        _write_geojson(tmp_path / "a.geojson", SQUARE_A)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["a.geojson"])), encoding="utf-8")

        config = load_config(cfg_path, overrides=["analysis.coverage.granularity_km=7.5"])
        polygons = config["analysis"]["coverage"]["polygons"]

        assert config["analysis"]["coverage"]["granularity_km"] == 7.5
        assert polygons[0]["granularity_km"] == 7.5

    def test_oversized_polygon_file_is_rejected_before_being_read_into_memory(self, tmp_path: Path, monkeypatch):
        # N5: parse_geojson_upload() already enforces MAX_UPLOAD_BYTES, but
        # only after being handed the fully-read bytes -- file_path.read_bytes()
        # itself already paid the memory cost by then. A config pointing at a
        # multi-GB file would OOM on read_bytes() before that check ever ran.
        # Fixed by stat()-ing the file size first. Proven here two ways: the
        # right error surfaces, AND read_bytes() is never actually called.
        import cli_config

        big_path = tmp_path / "huge.geojson"
        # Not valid JSON -- proves the size check runs before any attempt to
        # read/parse the content, not just before a successful parse.
        with open(big_path, "wb") as f:
            f.seek(cli_config.MAX_UPLOAD_BYTES + 1)
            f.write(b"\0")

        read_bytes_called = []
        original_read_bytes = Path.read_bytes

        def _tracking_read_bytes(self):
            read_bytes_called.append(self)
            return original_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", _tracking_read_bytes)

        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["huge.geojson"])), encoding="utf-8")

        with pytest.raises(ValueError, match="too large"):
            load_config(cfg_path)

        assert read_bytes_called == [], "read_bytes() was called on an oversized file -- size check ran too late"

    def test_polygon_ids_differ_for_different_features_in_one_file(self, tmp_path: Path):
        fc = {"type": "FeatureCollection", "features": [SQUARE_A, SQUARE_B]}
        _write_geojson(tmp_path / "fc.geojson", fc)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["fc.geojson"])), encoding="utf-8")

        polygons = load_config(cfg_path)["analysis"]["coverage"]["polygons"]
        ids = [p["id"] for p in polygons]
        assert len(ids) == len(set(ids)) == 2

    def test_polygon_files_rejects_path_traversal(self, tmp_path: Path):
        # N11: project_dir / rel_path alone gives no confinement -- pathlib's
        # `/` discards the left operand when the right is absolute, and a
        # relative "../" resolves outside project_dir just as easily.
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        outside_secret = tmp_path / "outside.geojson"
        _write_geojson(outside_secret, SQUARE_A)
        cfg_path = project_dir / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["../outside.geojson"])), encoding="utf-8")

        with pytest.raises(ValueError, match="escapes the project directory"):
            load_config(cfg_path)

    def test_polygon_files_rejects_absolute_path(self, tmp_path: Path):
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        outside_secret = tmp_path / "outside.geojson"
        _write_geojson(outside_secret, SQUARE_A)
        cfg_path = project_dir / "config.json"
        cfg_path.write_text(json.dumps(_base_config([str(outside_secret)])), encoding="utf-8")

        with pytest.raises(ValueError, match="escapes the project directory"):
            load_config(cfg_path)

    def test_load_config_splits_feature_collection(self, tmp_path: Path):
        fc = {"type": "FeatureCollection", "features": [SQUARE_A, SQUARE_B]}
        _write_geojson(tmp_path / "fc.geojson", fc)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["fc.geojson"])), encoding="utf-8")

        config = load_config(cfg_path)
        polygons = config["analysis"]["coverage"]["polygons"]

        assert {p["name"] for p in polygons} == {"RegionA", "RegionB"}

    def test_load_config_multiple_polygon_files(self, tmp_path: Path):
        _write_geojson(tmp_path / "a.geojson", SQUARE_A)
        _write_geojson(tmp_path / "b.geojson", SQUARE_B)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["a.geojson", "b.geojson"])), encoding="utf-8")

        config = load_config(cfg_path)
        polygons = config["analysis"]["coverage"]["polygons"]

        assert {p["name"] for p in polygons} == {"RegionA", "RegionB"}
        assert len({p["id"] for p in polygons}) == 2  # distinct ids

    def test_load_config_missing_polygon_file_raises(self, tmp_path: Path):
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["missing.geojson"])), encoding="utf-8")

        with pytest.raises(FileNotFoundError):
            load_config(cfg_path)

    def test_load_config_invalid_geometry_raises_value_error(self, tmp_path: Path):
        _write_geojson(tmp_path / "tiny.geojson", TOO_SMALL)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["tiny.geojson"])), encoding="utf-8")

        with pytest.raises(ValueError, match="Tiny"):
            load_config(cfg_path)

    def test_load_config_clips_overlapping_polygons_and_dedupes_names(self, tmp_path: Path):
        _write_geojson(tmp_path / "a.geojson", SQUARE_A)
        _write_geojson(tmp_path / "a_overlap.geojson", SQUARE_A_OVERLAP)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["a.geojson", "a_overlap.geojson"])), encoding="utf-8")

        config = load_config(cfg_path)
        polygons = config["analysis"]["coverage"]["polygons"]

        assert len(polygons) == 2
        names = [p["name"] for p in polygons]
        assert names[0] == "RegionA"
        assert names[1] == "RegionA (2)"  # deduped, same source name
        # The second polygon (first-wins clip) should have lost area to overlap
        # with the first — its area is smaller than a full unclipped copy of A.
        assert polygons[1]["area_km2"] < polygons[0]["area_km2"]

        # GAP-V4-05: the GUI warns when overlap-clipping discards area; the
        # CLI used to do the identical clip with no message at all, so a
        # config's own geometry could describe more area than actually got
        # simulated with zero indication anywhere.
        warnings = config["analysis"]["coverage"].get("polygon_hydration_warnings", [])
        assert any("overlaps" in w and "clipped" in w for w in warnings), warnings
        assert any("km²" in w for w in warnings), warnings

    def test_load_config_reports_self_intersection_repair_warning(self, tmp_path: Path):
        # CODE-05: the CLI performed self-intersection repair with NO
        # warning at all (the GUI already reported it, quantified per this
        # same session's earlier fix). Mirrors the GUI regression test's
        # spike fixture.
        spike_square = {
            "type": "Feature",
            "properties": {"name": "Spiky"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [[0, 0], [10, 0], [10, 10], [5, 10], [5, 10.001], [5.001, 10], [0, 10], [0, 0]]
                ],
            },
        }
        _write_geojson(tmp_path / "spiky.geojson", spike_square)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["spiky.geojson"])), encoding="utf-8")

        config = load_config(cfg_path)
        warnings = config["analysis"]["coverage"].get("polygon_hydration_warnings", [])
        assert any("self-intersecting" in w.lower() for w in warnings), warnings
        assert any("km²" in w for w in warnings), warnings

    def test_load_config_no_hydration_warnings_key_when_nothing_to_report(self, tmp_path: Path):
        _write_geojson(tmp_path / "a.geojson", SQUARE_A)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["a.geojson"])), encoding="utf-8")

        config = load_config(cfg_path)
        assert "polygon_hydration_warnings" not in config["analysis"]["coverage"]

    def test_validate_config_rejects_polygon_plus_multibeam(self, tmp_path: Path):
        _write_geojson(tmp_path / "a.geojson", SQUARE_A)
        cfg_path = tmp_path / "config.json"
        config = _base_config(["a.geojson"], multibeam_enabled=True, beams=[], freq_reuse_factor=1)
        cfg_path.write_text(json.dumps(config), encoding="utf-8")

        loaded = load_config(cfg_path)
        errors = validate_config(loaded)

        assert any("polygon_files" in e and "multibeam" in e for e in errors)

    def test_run_batch_rejects_polygon_plus_multibeam_even_without_validate_config(self, tmp_path: Path):
        # N9: validate_config() rejects this combination, but run_batch()
        # itself must too -- it's a public function any caller can invoke
        # directly against an unvalidated config, and before this fix the
        # multibeam branch ran first and silently never looked at
        # analysis_params["polygons"] at all, dropping the polygon AOI with
        # no error. Deliberately skips validate_config() here to prove the
        # defense-in-depth actually works standalone, not just as a second
        # copy of the same check that's never reached on its own.
        from cli_engine import run_batch

        _write_geojson(tmp_path / "a.geojson", SQUARE_A)
        cfg_path = tmp_path / "config.json"
        config = _base_config(["a.geojson"], multibeam_enabled=True, beams=[], freq_reuse_factor=1)
        cfg_path.write_text(json.dumps(config), encoding="utf-8")

        loaded = load_config(cfg_path)  # NOT passed through validate_config()

        with pytest.raises(ValueError, match="multibeam"):
            run_batch(loaded, tmp_path / "output")

    def test_run_batch_rejects_bad_granularity_km_even_without_validate_config(self, tmp_path: Path):
        # Same class of gap as the polygon+multibeam test above: N4's
        # granularity_km range check lives in validate_config(), which
        # run_batch() doesn't require its caller to have run. Without its
        # own copy of the check, a non-positive value reaches
        # refine_for_min_points() and returns its 0.001 km floor
        # immediately (a 1-metre grid over the whole AOI) instead of being
        # rejected up front.
        from cli_engine import run_batch

        _write_geojson(tmp_path / "a.geojson", SQUARE_A)
        cfg_path = tmp_path / "config.json"
        config = _base_config(["a.geojson"], granularity_km=-1)
        cfg_path.write_text(json.dumps(config), encoding="utf-8")

        loaded = load_config(cfg_path)  # NOT passed through validate_config()

        with pytest.raises(ValueError, match="granularity_km"):
            run_batch(loaded, tmp_path / "output")


class TestBuildPolygonRegions:
    def test_build_polygon_regions_shape(self, tmp_path: Path):
        _write_geojson(tmp_path / "a.geojson", SQUARE_A)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["a.geojson"])), encoding="utf-8")
        config = load_config(cfg_path)

        regions, error = build_polygon_regions(config["analysis"]["coverage"]["polygons"])

        assert error is None
        assert len(regions) == 1
        region = regions[0]
        assert region["name"] == "RegionA"
        assert region["bbox"] == pytest.approx((0.0, 0.0, 1.0, 1.0))
        assert region["center_lat"] == pytest.approx(0.5)
        assert region["center_lon"] == pytest.approx(0.5)
        assert len(region["components"]) == 1
        assert region["step_km"] > 0

    def test_build_polygon_regions_empty_list_errors(self):
        regions, error = build_polygon_regions([])
        assert regions == []
        assert error is not None

    def test_build_polygon_regions_scales_combined_budget_across_all_polygons(self, tmp_path: Path):
        # N6: no CLI test exercised coarsen_polygons_to_budget()'s CLI port at
        # all -- the 11 pre-existing CLI polygon tests are route-level
        # (single small polygon, well under MAX_GRID_POINTS). Two large
        # squares (~333km side each), non-overlapping, both requesting a fine
        # 1km granularity via the global coverage.granularity_km override:
        # each alone would need ~333^2 ~= 110,889 raw points, ~221,778
        # combined -- over 10x MAX_GRID_POINTS (20,000). Proves the budget is
        # shared across every polygon (both get coarsened together, not one
        # region silently absorbing the whole cut).
        square_a = {
            "type": "Feature",
            "properties": {"name": "Big_A"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[0.0, 0.0], [3.0, 0.0], [3.0, 3.0], [0.0, 3.0], [0.0, 0.0]]],
            },
        }
        square_b = {
            "type": "Feature",
            "properties": {"name": "Big_B"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[10.0, 10.0], [13.0, 10.0], [13.0, 13.0], [10.0, 13.0], [10.0, 10.0]]],
            },
        }
        _write_geojson(tmp_path / "a.geojson", square_a)
        _write_geojson(tmp_path / "b.geojson", square_b)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(
            json.dumps(_base_config(["a.geojson", "b.geojson"], granularity_km=1)), encoding="utf-8"
        )
        config = load_config(cfg_path)

        regions, error = build_polygon_regions(config["analysis"]["coverage"]["polygons"])

        assert error is None
        assert len(regions) == 2
        region_a, region_b = regions
        # Both requested step_km=1 going in; coarsening must have scaled BOTH
        # up (a per-region budget would only have touched one).
        assert region_a["step_km"] > 1.0
        assert region_b["step_km"] > 1.0
        # Same size/shape polygons should be scaled by essentially the same
        # factor -- confirms the cut is shared proportionally, not applied
        # arbitrarily to whichever region happens first in the list.
        assert region_a["step_km"] == pytest.approx(region_b["step_km"], rel=0.05)
        total_points = sum(
            estimate_point_count(comp["bbox"], comp["step_km"], comp["center_lat"])
            for region in regions
            for comp in region["components"]
        )
        # Coarsening scales a continuous step_km to hit a discrete point-grid
        # target -- allow a small margin for the resulting rounding rather
        # than requiring it land under budget exactly.
        assert total_points <= MAX_GRID_POINTS * 1.05


# ---------------------------------------------------------------------------
# Integration: full run_batch() pipeline with a mocked radio/constellation engine
# ---------------------------------------------------------------------------


def _mock_constellation_build_http(
    planes, sats_per_plane, alt_km, inc_deg, raan_spacing_deg, phase_spacing_deg,
    duration_h, step_s, epoch_iso, pattern="delta", **kwargs,
):
    return {
        "period_s": 5760.0,
        "start_iso": epoch_iso,
        "sat_payload": [{"id": "PL-1-SAT-1", "base_raan_deg": 0.0, "positions": [epoch_iso, 0.0, 0.0, 6928000.0, 0.0, 7500.0, 0.0]}],
        "plane_meta": [{"base_raan_deg": 0.0}],
        "ring_series": [],
    }


def _mock_constellation_positions_http(
    planes, sats_per_plane, alt_km, inc_deg, raan_spacing_deg, phase_offset_deg, pattern, epoch_iso, timesteps, **kwargs
):
    positions = [
        {"id": "PL-1-SAT-1", "name": "PL-1-SAT-1", "lat": 35.0, "lon": 120.0, "alt_km": alt_km, "vel_x": 7500.0, "vel_y": 0.0, "vel_z": 0.0}
    ]
    return dict.fromkeys(timesteps, positions)


def _mock_radio_coverage_http_in_and_out(satellites, rf_params, **kwargs):
    """Always returns one point inside RegionA's [0,0]-[1,1] square and one
    far outside it, regardless of the requested bbox/center — lets tests
    assert filter_points_to_shape() is actually clipping to the true shape,
    not just the component's bbox."""
    sat = satellites[0] if satellites else {}
    base = {
        "sat_id": sat.get("id", "SAT0"),
        "sat_lat": float(sat.get("lat", 0.0)),
        "sat_lon": float(sat.get("lon", 0.0)),
        "sat_alt": float(sat.get("alt_km", 550.0)),
        "distance_km": 600.0,
        "elevation_deg": 70.0,
        "azimuth_deg": 180.0,
        "off_axis_deg": 2.0,
        "fspl": 169.0,
        "pattern_db": -2.0,
        "clutter": 0.0,
        "rx": -95.0,
        "doppler_hz": 1000.0,
        "atm_total_db": 0.0,
        "atm_rain_db": 0.0,
        "atm_gas_db": 0.0,
        "atm_cloud_db": 0.0,
        "atm_scint_db": 0.0,
        "additional_losses_db": 0.0,
        "polarization_loss_db": 0.0,
    }
    points = [
        {**base, "lat": 0.5, "lon": 0.5},  # inside RegionA
        {**base, "lat": 50.0, "lon": 50.0},  # nowhere near any configured polygon
    ]
    bounds = {"west": 0.0, "south": 0.0, "east": 1.0, "north": 1.0, "latSteps": 1, "lonSteps": 1}
    return points, bounds


class TestPolygonCoverageBatchRun:
    @pytest.mark.parametrize("analysis_min_el", [None, ""])
    def test_run_batch_defaults_blank_analysis_mask_to_ten_degrees(self, tmp_path: Path, analysis_min_el: None | str):
        from cli_engine import run_batch
        from engine_client import _rf_to_payload

        _write_geojson(tmp_path / "a.geojson", SQUARE_A)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["a.geojson"], min_el=analysis_min_el)), encoding="utf-8")
        config = load_config(cfg_path)
        captured: list[float] = []

        def capture_coverage(satellites, rf_params, **kwargs):
            captured.append(_rf_to_payload(rf_params)["min_elevation_deg"])
            return _mock_radio_coverage_http_in_and_out(satellites, rf_params, **kwargs)

        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._radio_coverage_http", side_effect=capture_coverage),
        ):
            run_batch(config, tmp_path / "out")

        assert captured
        assert all(value == 10.0 for value in captured)

    def test_run_batch_filters_points_outside_shape(self, tmp_path: Path):
        from cli_engine import run_batch

        _write_geojson(tmp_path / "a.geojson", SQUARE_A)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["a.geojson"])), encoding="utf-8")
        config = load_config(cfg_path)

        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._radio_coverage_http", side_effect=_mock_radio_coverage_http_in_and_out),
        ):
            result_path = run_batch(config, tmp_path / "out")

        assert result_path.exists()
        with result_path.open("r", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))

        assert len(rows) >= 1
        for row in rows:
            assert row["polygon_id"] == config["analysis"]["coverage"]["polygons"][0]["id"]
            assert row["polygon_name"] == "RegionA"
            # Only the in-shape point should have survived filter_points_to_shape().
            assert float(row["grid_lat"]) == pytest.approx(0.5)
            assert float(row["grid_lon"]) == pytest.approx(0.5)

    def test_run_batch_multi_polygon_tags_rows_distinctly(self, tmp_path: Path):
        from cli_engine import run_batch

        _write_geojson(tmp_path / "a.geojson", SQUARE_A)
        _write_geojson(tmp_path / "b.geojson", SQUARE_B)
        cfg_path = tmp_path / "config.json"
        cfg_path.write_text(json.dumps(_base_config(["a.geojson", "b.geojson"])), encoding="utf-8")
        config = load_config(cfg_path)

        def _mock_radio_coverage(satellites, rf_params, center_lat, center_lon, **kwargs):
            # Return one point at the requested component's own center — inside
            # whichever polygon's own bbox is currently being sampled.
            sat = satellites[0] if satellites else {}
            point = {
                "lat": center_lat,
                "lon": center_lon,
                "sat_id": sat.get("id", "SAT0"),
                "sat_lat": float(sat.get("lat", 0.0)),
                "sat_lon": float(sat.get("lon", 0.0)),
                "sat_alt": float(sat.get("alt_km", 550.0)),
                "distance_km": 600.0,
                "elevation_deg": 70.0,
                "azimuth_deg": 180.0,
                "off_axis_deg": 2.0,
                "fspl": 169.0,
                "pattern_db": -2.0,
                "clutter": 0.0,
                "rx": -95.0,
                "doppler_hz": 1000.0,
                "atm_total_db": 0.0,
                "atm_rain_db": 0.0,
                "atm_gas_db": 0.0,
                "atm_cloud_db": 0.0,
                "atm_scint_db": 0.0,
                "additional_losses_db": 0.0,
                "polarization_loss_db": 0.0,
            }
            bounds = {"west": center_lon - 1, "south": center_lat - 1, "east": center_lon + 1, "north": center_lat + 1, "latSteps": 1, "lonSteps": 1}
            return [point], bounds

        with (
            patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
            patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
            patch("cli_engine._radio_coverage_http", side_effect=_mock_radio_coverage),
        ):
            result_path = run_batch(config, tmp_path / "out")

        with result_path.open("r", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))

        names = {row["polygon_name"] for row in rows}
        assert names == {"RegionA", "RegionB"}
        ids = {row["polygon_name"]: row["polygon_id"] for row in rows}
        assert ids["RegionA"] != ids["RegionB"]
