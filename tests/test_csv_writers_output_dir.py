"""Test that write_multibeam_cinr_csv and write_multibeam_footprint_csv respect output_dir."""

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from csv_writers import write_multibeam_cinr_csv, write_multibeam_footprint_csv


SAMPLE_GRID_POINT = {
    "lat": 12.0,
    "lon": 77.0,
    "serving_beam": "B1",
    "serving_freq_group": 1,
    "distance_km": 35786.0,
    "elevation_deg": 45.0,
    "azimuth_deg": 180.0,
    "off_axis_deg": 2.0,
    "fspl": 190.0,
    "pattern_db": -3.0,
    "clutter": 0.0,
    "c_dbm": -80.0,
    "i_dbm": -100.0,
    "n_dbm": -110.0,
    "cinr_db": 15.0,
    "rx": -85.0,
}

SAMPLE_BEAM_FOOTPRINT = {
    "timestamp": "2025-01-01T00:00:00Z",
    "beam_label": "B1",
    "freq_group": 1,
    "target_lat": 12.0,
    "target_lon": 77.0,
    "footprint_area_km2": 50000,
    "peak_rx_power_dbm": -75.0,
}


class TestMultibeamCinrOutputDir:
    def test_default_writes_to_out_path(self, tmp_path):
        out_path = tmp_path / "multibeam_cinr.csv"
        write_multibeam_cinr_csv(
            [SAMPLE_GRID_POINT],
            "2025-01-01T00:00:00Z",
            {"lat": 0.0, "lon": 77.0, "alt_km": 35786.0},
            [{"label": "B1"}],
            1,
            100.0,
            out_path,
        )
        assert out_path.exists()
        lines = out_path.read_text(encoding="utf-8").strip().split("\n")
        assert len(lines) == 2  # header + 1 data row

    def test_output_dir_redirects_write(self, tmp_path):
        default_dir = tmp_path / "default"
        default_dir.mkdir()
        redirect_dir = tmp_path / "user_scoped"
        # Don't create redirect_dir — writer should mkdir

        out_path = default_dir / "multibeam_cinr.csv"
        write_multibeam_cinr_csv(
            [SAMPLE_GRID_POINT],
            "2025-01-01T00:00:00Z",
            {"lat": 0.0, "lon": 77.0, "alt_km": 35786.0},
            [{"label": "B1"}],
            1,
            100.0,
            out_path,
            output_dir=redirect_dir,
        )
        # File should exist in redirect_dir, NOT in default_dir
        assert (redirect_dir / "multibeam_cinr.csv").exists()
        assert not (default_dir / "multibeam_cinr.csv").exists()


class TestMultibeamFootprintOutputDir:
    def test_default_writes_to_out_path(self, tmp_path):
        out_path = tmp_path / "multibeam_footprint.csv"
        write_multibeam_footprint_csv(
            [SAMPLE_BEAM_FOOTPRINT],
            {"lat": 0.0, "lon": 77.0, "alt_km": 35786.0},
            -100.0,
            out_path,
        )
        assert out_path.exists()
        lines = out_path.read_text(encoding="utf-8").strip().split("\n")
        assert len(lines) == 2

    def test_output_dir_redirects_write(self, tmp_path):
        default_dir = tmp_path / "default"
        default_dir.mkdir()
        redirect_dir = tmp_path / "user_scoped"

        out_path = default_dir / "multibeam_footprint.csv"
        write_multibeam_footprint_csv(
            [SAMPLE_BEAM_FOOTPRINT],
            {"lat": 0.0, "lon": 77.0, "alt_km": 35786.0},
            -100.0,
            out_path,
            output_dir=redirect_dir,
        )
        assert (redirect_dir / "multibeam_footprint.csv").exists()
        assert not (default_dir / "multibeam_footprint.csv").exists()
