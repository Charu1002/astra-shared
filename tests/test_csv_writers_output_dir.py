"""Test that write_multibeam_cinr_csv and write_multibeam_footprint_csv respect output_dir."""

import csv
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from csv_writers import (
    write_all_footprints_csv,
    write_coverage_grid_csv,
    write_footprint_csv,
    write_multibeam_cinr_csv,
    write_multibeam_footprint_csv,
)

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
    "clutter_class": "Tree cover",
    "c_dbm": -80.0,
    "i_dbm": -100.0,
    "n_dbm": -110.0,
    "cinr_db": 15.0,
    "rx_dbm": -85.0,
    "cn0_db_hz": 92.5,
    "cn_db": 17.1,
    "g_over_t_db_per_k": -24.6,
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

SAMPLE_FOOTPRINT = {
    "sat_id": "GEO-1",
    "sat_name": "GEO-1",
    "sat_lat": 0.0,
    "sat_lon": 56.0,
    "sat_alt_km": 35786.0,
    "nadir_lat": 0.0,
    "nadir_lon": 56.0,
    "footprint_area_km2": 5998131,
    "nadir_rx_power_dbm": -107.11,
    "rx_power_threshold_dbm": -110.0,
    "has_footprint": True,
    "cn0_db_hz": 80.123,
    "cn_db": 23.456,
    "g_over_t_db_per_k": -10.789,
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
        assert "cn0_db_hz,cn_db,g_over_t_db_per_k" in lines[0]
        with out_path.open(newline="", encoding="utf-8") as f:
            row = next(csv.DictReader(f))

        assert row["received_power_dbm"] == "-85.00"
        assert row["clutter_class"] == "Tree cover"
        assert row["cn0_db_hz"] == "92.500"
        assert row["cn_db"] == "17.100"
        assert row["g_over_t_db_per_k"] == "-24.600"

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

    def test_footprint_multibeam_cinr_omits_unused_loss_columns(self, tmp_path):
        out_path = tmp_path / "multibeam_cinr.csv"
        write_multibeam_cinr_csv(
            [SAMPLE_GRID_POINT],
            "2025-01-01T00:00:00Z",
            {"lat": 0.0, "lon": 77.0, "alt_km": 35786.0},
            [{"label": "B1"}],
            1,
            100.0,
            out_path,
            include_clutter_column=False,
        )
        with out_path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            assert "clutter_db" not in reader.fieldnames
            assert "clutter_class" not in reader.fieldnames
            assert "atmospheric_loss_db" not in reader.fieldnames
            assert "pfd_atm_dbw_m2" in reader.fieldnames
            row = next(reader)

        assert row["c_dbm"] == "-80.00"
        assert row["cinr_db"] == "15.00"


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
        assert "cn0_db_hz" not in lines[0]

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


class TestFootprintCsvCnColumns:
    def test_default_footprint_csv_keeps_original_columns(self, tmp_path):
        out_path = tmp_path / "satellite_footprint.csv"
        write_footprint_csv([SAMPLE_FOOTPRINT], "2026-05-25T00:00:00Z", out_path)
        lines = out_path.read_text(encoding="utf-8").strip().split("\n")
        assert "cn0_db_hz" not in lines[0]
        assert lines[0].strip().endswith("rx_power_threshold_dbm,has_footprint")
        assert lines[1].strip().endswith("-110.0,true")

    def test_footprint_csv_writes_no_footprint_rows(self, tmp_path):
        out_path = tmp_path / "satellite_footprint.csv"
        no_footprint = {**SAMPLE_FOOTPRINT, "footprint_area_km2": 0, "has_footprint": False}
        write_footprint_csv([no_footprint], "2026-05-25T00:00:00Z", out_path)
        rows = list(csv.DictReader(out_path.open(newline="", encoding="utf-8")))
        assert len(rows) == 1
        assert rows[0]["footprint_area_km2"] == "0"
        assert rows[0]["nadir_rx_power_dbm"] == "-107.11"
        assert rows[0]["has_footprint"] == "false"

    def test_all_footprints_csv_keeps_no_footprint_rows(self, tmp_path):
        """The precompute writer is the main footprint CSV path; a run where a
        satellite never reaches the threshold must show it, not drop it."""
        out_path = tmp_path / "satellite_footprint.csv"
        below = {**SAMPLE_FOOTPRINT, "sat_id": "GEO-2", "footprint_area_km2": 0, "has_footprint": False}
        write_all_footprints_csv(
            [
                {"timestamp": "2026-05-25T00:00:00Z", "footprints": [SAMPLE_FOOTPRINT, below]},
                {"timestamp": "2026-05-25T00:05:00Z", "footprints": [below]},
            ],
            out_path,
        )
        rows = list(csv.DictReader(out_path.open(newline="", encoding="utf-8")))
        assert [(r["sat_id"], r["has_footprint"]) for r in rows] == [
            (SAMPLE_FOOTPRINT["sat_id"], "true"),
            ("GEO-2", "false"),
            ("GEO-2", "false"),
        ]
        assert list(rows[0].keys())[-1] == "has_footprint"

    def test_footprint_csv_writes_cn_columns_when_enabled(self, tmp_path):
        out_path = tmp_path / "satellite_footprint.csv"
        write_footprint_csv(
            [SAMPLE_FOOTPRINT],
            "2026-05-25T00:00:00Z",
            out_path,
            include_cn_columns=True,
        )
        lines = out_path.read_text(encoding="utf-8").strip().split("\n")
        assert lines[0].strip().endswith("rx_power_threshold_dbm,cn0_db_hz,cn_db,g_over_t_db_per_k,has_footprint")
        assert lines[1].strip().endswith("-110.0,80.123,23.456,-10.789,true")

    def test_all_footprints_csv_writes_cn_columns_when_enabled(self, tmp_path):
        out_path = tmp_path / "satellite_footprint.csv"
        write_all_footprints_csv(
            [{"timestamp": "2026-05-25T00:00:00Z", "footprints": [SAMPLE_FOOTPRINT]}],
            out_path,
            include_cn_columns=True,
        )
        lines = out_path.read_text(encoding="utf-8").strip().split("\n")
        assert lines[0].strip().endswith("rx_power_threshold_dbm,cn0_db_hz,cn_db,g_over_t_db_per_k,has_footprint")
        assert lines[1].strip().endswith("-110.0,80.123,23.456,-10.789,true")


class TestCoverageGridCsv:
    def test_phased_array_angles_are_written_when_present(self, tmp_path):
        out_path = tmp_path / "coverage_grid.csv"
        write_coverage_grid_csv(
            [
                {
                    "time_iso": "2025-01-01T00:00:00Z",
                    "grid": [
                        {
                            **SAMPLE_GRID_POINT,
                            "sat_id": "SAT-1",
                            "sat_lat": 1.0,
                            "sat_lon": 2.0,
                            "sat_alt": 550.0,
                            "antenna_psi_deg": 12.345,
                            "antenna_phi_deg": -67.89,
                        }
                    ],
                }
            ],
            out_path,
            include_doppler=False,
        )

        with out_path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            assert "antenna_psi_deg" in reader.fieldnames
            assert "antenna_phi_deg" in reader.fieldnames
            row = next(reader)

        assert row["antenna_psi_deg"] == "12.35"
        assert row["antenna_phi_deg"] == "-67.89"

    def test_uses_rx_dbm_fallback_and_writes_cn_columns(self, tmp_path):
        out_path = tmp_path / "coverage_grid.csv"
        write_coverage_grid_csv(
            [
                {
                    "time_iso": "2025-01-01T00:00:00Z",
                    "grid": [
                        {
                            "lat": 12.0,
                            "lon": 77.0,
                            "rx_dbm": -88.25,
                            "clutter_class": "Built-up",
                            "cn0_db_hz": 91.2,
                            "cn_db": None,
                            "g_over_t_db_per_k": -24.6,
                        }
                    ],
                }
            ],
            out_path,
            include_doppler=False,
        )
        lines = out_path.read_text(encoding="utf-8").strip().split("\n")
        assert "received_power_dbm,cn0_db_hz,cn_db,g_over_t_db_per_k" in lines[0]
        with out_path.open(newline="", encoding="utf-8") as f:
            row = next(csv.DictReader(f))

        assert row["received_power_dbm"] == "-88.25"
        assert row["clutter_class"] == "Built-up"
        assert row["cn0_db_hz"] == "91.200"
        assert row["cn_db"] == ""
        assert row["g_over_t_db_per_k"] == "-24.600"

    def test_coverage_pfd_column_is_named_serving_sat_pfd(self, tmp_path):
        out_path = tmp_path / "coverage_grid.csv"
        write_coverage_grid_csv(
            [
                {
                    "time_iso": "2025-01-01T00:00:00Z",
                    "grid": [
                        {
                            "lat": 12.0,
                            "lon": 77.0,
                            "rx_dbm": -88.25,
                            "serving_sat_pfd_dbw_m2": -95.734,
                        }
                    ],
                }
            ],
            out_path,
            include_doppler=False,
        )

        with out_path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            assert "serving_sat_pfd_dbw_m2" in reader.fieldnames
            assert "pfd_dbw_m2" not in reader.fieldnames
            row = next(reader)

        assert row["serving_sat_pfd_dbw_m2"] == "-95.734"

    def test_coverage_csv_uses_canonical_sat_id_not_display_name(self, tmp_path):
        # §7.4 shared Coverage CSV contract: the sat_id column carries the
        # canonical id, never the display name (duplicate names must not replace
        # stable ids).
        out_path = tmp_path / "coverage_grid.csv"
        write_coverage_grid_csv(
            [
                {
                    "time_iso": "2025-01-01T00:00:00Z",
                    "grid": [
                        {
                            "lat": 12.0,
                            "lon": 77.0,
                            "sat_id": "PL-4-SAT-1",
                            "sat_name": "Display name for PL-4-SAT-1",
                            "rx_dbm": -88.25,
                        }
                    ],
                }
            ],
            out_path,
            include_doppler=False,
        )

        with out_path.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            row = next(reader)

        assert reader.fieldnames[1:4] == ["sat_id", "sat_name", "grid_lat"]
        assert row["sat_id"] == "PL-4-SAT-1"
        assert row["sat_name"] == "Display name for PL-4-SAT-1"

    def test_earth_fixed_coverage_csv_uses_millisecond_timestamp(self, tmp_path):
        out_path = tmp_path / "coverage_grid.csv"
        write_coverage_grid_csv(
            [
                {
                    "time_iso": "2026-09-11T04:27:47.000Z",
                    "grid": [
                        {
                            "lat": 12.0,
                            "lon": 77.0,
                            "pointing_mode": "earth_fixed",
                            "rx_dbm": -88.25,
                        }
                    ],
                }
            ],
            out_path,
            include_doppler=False,
        )

        with out_path.open(newline="", encoding="utf-8") as f:
            row = next(csv.DictReader(f))

        assert row["timestamp"] == "2026-09-11T04:27:47.000Z"


class TestMultibeamCinrCnBlankSentinel:
    """Plan §9: multibeam CSV cn_db cell must be blank (empty string) when None, never 'nan'/'None'/'0.00'."""

    def test_cn_db_blank_when_none(self, tmp_path):
        """When cn_db is None (no bandwidth), the CSV cell must be empty string."""
        point_no_bw = {
            **SAMPLE_GRID_POINT,
            "cn_db": None,  # Override: bandwidth absent
        }
        out_path = tmp_path / "multibeam_cinr_nobw.csv"
        write_multibeam_cinr_csv(
            [point_no_bw],
            "2025-01-01T00:00:00Z",
            {"lat": 0.0, "lon": 77.0, "alt_km": 35786.0},
            [{"label": "B1"}],
            1,
            100.0,
            out_path,
        )
        lines = out_path.read_text(encoding="utf-8").strip().split("\n")
        data_row = lines[1].strip()
        cells = data_row.split(",")
        # Find cn_db column index from header
        header_cells = lines[0].strip().split(",")
        cn_db_idx = header_cells.index("cn_db")
        cn_db_cell = cells[cn_db_idx]
        assert cn_db_cell == "", f"Expected empty string for absent cn_db, got {cn_db_cell!r}"
        assert cn_db_cell != "nan", "Sentinel must never be 'nan'"
        assert cn_db_cell != "None", "Sentinel must never be 'None'"
        assert cn_db_cell != "0.00", "Sentinel must never be '0.00'"

    def test_cn0_and_g_over_t_present_when_cn_db_absent(self, tmp_path):
        """C/N0 and G/T must still be written even when cn_db is None."""
        point_no_bw = {**SAMPLE_GRID_POINT, "cn_db": None}
        out_path = tmp_path / "multibeam_cinr_partial.csv"
        write_multibeam_cinr_csv(
            [point_no_bw],
            "2025-01-01T00:00:00Z",
            {"lat": 0.0, "lon": 77.0, "alt_km": 35786.0},
            [{"label": "B1"}],
            1,
            100.0,
            out_path,
        )
        lines = out_path.read_text(encoding="utf-8").strip().split("\n")
        data_row = lines[1].strip()
        # cn0_db_hz (92.5) and g_over_t_db_per_k (-24.6) should appear
        assert "92.500" in data_row
        assert "-24.600" in data_row

    def test_coverage_cn_db_blank_when_none(self, tmp_path):
        """Coverage CSV cn_db cell must also be blank when value is None."""
        out_path = tmp_path / "coverage_nobw.csv"
        write_coverage_grid_csv(
            [
                {
                    "time_iso": "2025-01-01T00:00:00Z",
                    "grid": [
                        {
                            "lat": 10.0,
                            "lon": 77.0,
                            "rx_dbm": -90.0,
                            "cn0_db_hz": 88.0,
                            "cn_db": None,
                            "g_over_t_db_per_k": -25.0,
                        }
                    ],
                }
            ],
            out_path,
            include_doppler=False,
        )
        lines = out_path.read_text(encoding="utf-8").strip().split("\n")
        header_cells = lines[0].strip().split(",")
        data_cells = lines[1].strip().split(",")
        cn_db_idx = header_cells.index("cn_db")
        assert data_cells[cn_db_idx] == "", (
            f"Coverage cn_db must be empty string when None, got {data_cells[cn_db_idx]!r}"
        )
