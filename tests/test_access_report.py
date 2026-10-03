"""Unit tests for access_report.py — Access Report computation module."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pandas as pd
import pytest

from access_report import (
    AccessInterval,
    GapInterval,
    _compute_system_gaps_from_timestamps,
    _load_config_metadata,
    build_report_context,
    build_timeline_data,
    compute_access_intervals,
    compute_and_write_csvs,
    compute_per_satellite_revisit,
    compute_summary_statistics,
    find_output_csv,
    format_access_csv,
    format_gap_csv,
    parse_point_analysis_csv,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def multi_sat_csv(tmp_path: Path) -> Path:
    """Create a multi-satellite point_analysis.csv for testing.

    Timeline (60s steps, 6 timesteps = 300s total):
      T0: SAT-A, SAT-B (2 sats visible)
      T1: SAT-A        (1 sat visible)
      T2:              (0 sats — system gap)
      T3: SAT-B        (1 sat visible)
      T4: SAT-A, SAT-C (2 sats visible)
      T5: SAT-A        (1 sat visible)
    """
    csv_path = tmp_path / "point_analysis.csv"
    rows = [
        "timestamp,sat_id,rank,sat_lat_deg,sat_lon_deg,sat_alt_km,elevation_deg,distance_km,azimuth_deg,off_axis_deg,fspl_db,pattern_db,clutter_db,additional_losses_db,polarization_loss_db,received_power_dbm,doppler_hz",
        "2026-01-01T00:00:00Z,SAT-A,1,10.0,70.0,550.0,30.0,1000.0,180.0,5.0,170.0,-2.0,0.0,2.0,0.0,-100.0,0.0",
        "2026-01-01T00:00:00Z,SAT-B,2,15.0,75.0,550.0,20.0,1200.0,90.0,10.0,172.0,-4.0,0.0,2.0,0.0,-105.0,100.0",
        "2026-01-01T00:01:00Z,SAT-A,1,11.0,71.0,550.0,28.0,1050.0,179.0,6.0,170.5,-2.5,0.0,2.0,0.0,-101.0,50.0",
        # T2 (00:02:00) — no rows = system gap
        "2026-01-01T00:03:00Z,SAT-B,1,16.0,76.0,550.0,22.0,1150.0,88.0,9.0,171.5,-3.5,0.0,2.0,0.0,-104.0,200.0",
        "2026-01-01T00:04:00Z,SAT-A,1,12.0,72.0,550.0,35.0,950.0,175.0,4.0,169.0,-1.5,0.0,2.0,0.0,-98.0,75.0",
        "2026-01-01T00:04:00Z,SAT-C,2,20.0,80.0,550.0,15.0,1400.0,45.0,15.0,175.0,-6.0,0.0,2.0,0.0,-110.0,-50.0",
        "2026-01-01T00:05:00Z,SAT-A,1,13.0,73.0,550.0,32.0,980.0,176.0,5.0,169.5,-2.0,0.0,2.0,0.0,-99.0,60.0",
    ]
    csv_path.write_text("\n".join(rows), encoding="utf-8")
    return csv_path


@pytest.fixture
def single_sat_csv(tmp_path: Path) -> Path:
    """Create a single-satellite CSV (GEO/fixed)."""
    csv_path = tmp_path / "point_analysis.csv"
    rows = [
        "timestamp,sat_id,rank,sat_lat_deg,sat_lon_deg,sat_alt_km,elevation_deg,distance_km,azimuth_deg,off_axis_deg,fspl_db,pattern_db,clutter_db,additional_losses_db,polarization_loss_db,received_power_dbm,doppler_hz",
        "2026-01-01T00:00:00Z,GEO-1,1,0.0,77.0,35786.0,75.0,36000.0,180.0,1.0,205.0,-1.0,0.0,2.0,0.0,-108.0,0.0",
        "2026-01-01T00:01:00Z,GEO-1,1,0.0,77.0,35786.0,75.0,36000.0,180.0,1.0,205.0,-1.0,0.0,2.0,0.0,-108.0,0.0",
        "2026-01-01T00:02:00Z,GEO-1,1,0.0,77.0,35786.0,75.0,36000.0,180.0,1.0,205.0,-1.0,0.0,2.0,0.0,-108.0,0.0",
    ]
    csv_path.write_text("\n".join(rows), encoding="utf-8")
    return csv_path


@pytest.fixture
def empty_csv(tmp_path: Path) -> Path:
    """Create a CSV with header only (no data)."""
    csv_path = tmp_path / "point_analysis.csv"
    csv_path.write_text(
        "timestamp,sat_id,rank,sat_lat_deg,sat_lon_deg,sat_alt_km,elevation_deg,"
        "distance_km,azimuth_deg,off_axis_deg,fspl_db,pattern_db,clutter_db,"
        "additional_losses_db,polarization_loss_db,received_power_dbm,doppler_hz\n",
        encoding="utf-8",
    )
    return csv_path


@pytest.fixture
def config_json(tmp_path: Path) -> Path:
    """Create a config.json in the same directory as CSV."""
    config = {
        "constellation": {
            "mode": "synthetic",
            "synthetic": {
                "num_planes": 3,
                "sats_per_plane": 6,
                "altitude_km": 550,
                "inclination_deg": 53,
                "pattern": "delta",
                "duration_h": 1,
                "step_s": 60,
            },
        },
        "rf": {
            "eirp_dbw": 70,
            "rx_gain_dbi": 0,
            "frequency_ghz": 12.0,
        },
        "analysis": {
            "mode": "point",
            "point": {
                "lat": 12.97,
                "lon": 77.59,
                "min_el": 10,
                "recording_duration_h": 0.5,
            },
        },
    }
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    return config_path


# ---------------------------------------------------------------------------
# Tests: find_output_csv
# ---------------------------------------------------------------------------


class TestFindOutputCsv:
    def test_finds_in_first_candidate(self, tmp_path: Path) -> None:
        d1 = tmp_path / "d1"
        d1.mkdir()
        (d1 / "test.csv").write_text("data")
        assert find_output_csv("test.csv", [d1]) == d1 / "test.csv"

    def test_finds_in_second_candidate(self, tmp_path: Path) -> None:
        d1 = tmp_path / "d1"
        d2 = tmp_path / "d2"
        d1.mkdir()
        d2.mkdir()
        (d2 / "test.csv").write_text("data")
        assert find_output_csv("test.csv", [d1, d2]) == d2 / "test.csv"

    def test_returns_none_when_not_found(self, tmp_path: Path) -> None:
        d1 = tmp_path / "d1"
        d1.mkdir()
        assert find_output_csv("missing.csv", [d1]) is None

    def test_empty_candidates(self) -> None:
        assert find_output_csv("test.csv", []) is None


# ---------------------------------------------------------------------------
# Tests: parse_point_analysis_csv
# ---------------------------------------------------------------------------


class TestParsePointAnalysisCsv:
    def test_parses_multi_sat(self, multi_sat_csv: Path) -> None:
        df = parse_point_analysis_csv(multi_sat_csv)
        assert len(df) == 7
        assert set(df["sat_id"].unique()) == {"SAT-A", "SAT-B", "SAT-C"}
        # Timestamps are parsed as datetime
        assert pd.api.types.is_datetime64_any_dtype(df["timestamp"])

    def test_column_rename(self, multi_sat_csv: Path) -> None:
        """sat_lat_deg and sat_lon_deg should be renamed to sat_lat/sat_lon."""
        df = parse_point_analysis_csv(multi_sat_csv)
        assert "sat_lat" in df.columns
        assert "sat_lon" in df.columns
        assert "sat_lat_deg" not in df.columns

    def test_empty_csv(self, empty_csv: Path) -> None:
        df = parse_point_analysis_csv(empty_csv)
        assert df.empty


# ---------------------------------------------------------------------------
# Tests: compute_access_intervals
# ---------------------------------------------------------------------------


class TestComputeAccessIntervals:
    def test_multi_sat_intervals(self, multi_sat_csv: Path) -> None:
        df = parse_point_analysis_csv(multi_sat_csv)
        accesses = compute_access_intervals(df)

        # SAT-A: T0,T1 (gap at T2,T3) then T4,T5 → 2 intervals
        # SAT-B: T0 (gap at T1,T2) then T3 → 2 intervals
        # SAT-C: T4 only → 1 interval
        # Total: 5 intervals
        assert len(accesses) == 5

        sat_a = [a for a in accesses if a.satellite == "SAT-A"]
        assert len(sat_a) == 2
        assert sat_a[0].duration_s == 60.0  # T0 to T1
        assert sat_a[1].duration_s == 60.0  # T4 to T5

        sat_b = [a for a in accesses if a.satellite == "SAT-B"]
        assert len(sat_b) == 2
        assert sat_b[0].duration_s == 0.0  # T0 only (single timestamp)
        assert sat_b[1].duration_s == 0.0  # T3 only

        sat_c = [a for a in accesses if a.satellite == "SAT-C"]
        assert len(sat_c) == 1
        assert sat_c[0].duration_s == 0.0  # T4 only

    def test_continuous_single_sat(self, single_sat_csv: Path) -> None:
        df = parse_point_analysis_csv(single_sat_csv)
        accesses = compute_access_intervals(df)
        assert len(accesses) == 1
        assert accesses[0].satellite == "GEO-1"
        assert accesses[0].duration_s == 120.0  # 2 minutes

    def test_single_satellite_passes_split_by_missing_visibility_rows(self, tmp_path: Path) -> None:
        """A missing system interval must split one satellite's two passes."""
        csv_path = tmp_path / "point_analysis.csv"
        rows = [
            "timestamp,sat_id",
            "2026-01-01T00:00:00Z,SAT-1",
            "2026-01-01T00:00:10Z,SAT-1",
            "2026-01-01T00:00:20Z,SAT-1",
            # No visible rows from 00:00:30 through 00:09:50.
            "2026-01-01T00:10:00Z,SAT-1",
            "2026-01-01T00:10:10Z,SAT-1",
        ]
        csv_path.write_text("\n".join(rows), encoding="utf-8")

        accesses = compute_access_intervals(parse_point_analysis_csv(csv_path), sampling_step_s=10)

        assert [(a.start, a.end, a.duration_s) for a in accesses] == [
            ("2026-01-01 00:00:00+00:00", "2026-01-01 00:00:20+00:00", 20.0),
            ("2026-01-01 00:10:00+00:00", "2026-01-01 00:10:10+00:00", 10.0),
        ]

    def test_empty_df(self) -> None:
        df = pd.DataFrame(columns=["timestamp", "sat_id"])
        assert compute_access_intervals(df) == []


def test_system_gaps_include_configured_leading_and_trailing_window_edges():
    timestamps = pd.to_datetime(
        ["2026-01-01T00:01:00Z", "2026-01-01T00:02:00Z"], utc=True
    )
    df = pd.DataFrame({"timestamp": timestamps, "sat_id": ["SAT-1", "SAT-1"]})

    gaps, _ = _compute_system_gaps_from_timestamps(
        df,
        analysis_start="2026-01-01T00:00:00Z",
        analysis_end="2026-01-01T00:03:00Z",
    )

    assert [(gap.start, gap.end, gap.duration_s) for gap in gaps] == [
        ("2026-01-01 00:00:00+00:00", "2026-01-01 00:01:00+00:00", 60.0),
        ("2026-01-01 00:02:00+00:00", "2026-01-01 00:03:00+00:00", 60.0),
    ]


# ---------------------------------------------------------------------------
# Tests: compute_gap_intervals / _compute_system_gaps_from_timestamps
# ---------------------------------------------------------------------------


class TestComputeGapIntervals:
    def test_system_gaps(self, multi_sat_csv: Path) -> None:
        """T2 (00:02:00) has no visible satellites → 1 gap from T1 to T3."""
        df = parse_point_analysis_csv(multi_sat_csv)
        gaps, _ = _compute_system_gaps_from_timestamps(df)
        assert len(gaps) == 1
        assert gaps[0].duration_s == 120.0  # T1 (00:01) to T3 (00:03)

    def test_no_gaps_continuous(self, single_sat_csv: Path) -> None:
        df = parse_point_analysis_csv(single_sat_csv)
        gaps, _ = _compute_system_gaps_from_timestamps(df)
        assert len(gaps) == 0

    def test_empty_df(self) -> None:
        df = pd.DataFrame(columns=["timestamp", "sat_id"])
        gaps, _ = _compute_system_gaps_from_timestamps(df)
        assert len(gaps) == 0


# ---------------------------------------------------------------------------
# Tests: compute_summary_statistics (STK formula verification)
# ---------------------------------------------------------------------------


class TestComputeSummaryStatistics:
    def test_stk_formulas(self) -> None:
        """Verify TAGap and Response Time with known values.

        T=100, gaps=[5, 10, 15] → total gap=30, covered=70
        TAGap = (25 + 100 + 225) / 100 = 3.5
        MeanResponseTime = TAGap / 2 = 1.75
        MaxResponseTime = 15
        CoverageTime% = 70%
        """
        accesses = [
            AccessInterval("S1", "t0", "t1", 20.0),
            AccessInterval("S2", "t1", "t2", 30.0),
            AccessInterval("S1", "t2", "t3", 20.0),
        ]
        gaps = [
            GapInterval("g0", "g1", 5.0),
            GapInterval("g1", "g2", 10.0),
            GapInterval("g2", "g3", 15.0),
        ]
        stats = compute_summary_statistics(accesses, gaps, 100.0)

        assert stats["total_accesses"] == 3
        assert stats["coverage_pct"] == pytest.approx(70.0)
        assert stats["time_avg_gap_s"] == pytest.approx(3.5)
        assert stats["mean_response_time_s"] == pytest.approx(1.75)
        assert stats["max_response_time_s"] == pytest.approx(15.0)
        assert stats["num_gaps"] == 3
        assert stats["gap_duration_min_s"] == pytest.approx(5.0)
        assert stats["gap_duration_mean_s"] == pytest.approx(10.0)
        assert stats["gap_duration_max_s"] == pytest.approx(15.0)

    def test_no_gaps(self) -> None:
        """100% coverage → all gap metrics are 0."""
        accesses = [AccessInterval("S1", "t0", "t1", 100.0)]
        gaps = []
        stats = compute_summary_statistics(accesses, gaps, 100.0)
        assert stats["coverage_pct"] == pytest.approx(100.0)
        assert stats["num_gaps"] == 0
        assert stats["time_avg_gap_s"] == pytest.approx(0.0)
        assert stats["mean_response_time_s"] == pytest.approx(0.0)

    def test_no_accesses(self) -> None:
        """0% coverage."""
        accesses = []
        gaps = [GapInterval("g0", "g1", 100.0)]
        stats = compute_summary_statistics(accesses, gaps, 100.0)
        assert stats["coverage_pct"] == pytest.approx(0.0)
        assert stats["total_accesses"] == 0


# ---------------------------------------------------------------------------
# Tests: per-satellite revisit
# ---------------------------------------------------------------------------


class TestPerSatelliteRevisit:
    def test_revisit_times(self) -> None:
        accesses = [
            AccessInterval("S1", "2026-01-01T00:00:00+00:00", "2026-01-01T00:01:00+00:00", 60.0),
            AccessInterval("S1", "2026-01-01T00:05:00+00:00", "2026-01-01T00:06:00+00:00", 60.0),
            AccessInterval("S1", "2026-01-01T00:08:00+00:00", "2026-01-01T00:09:00+00:00", 60.0),
        ]
        result = compute_per_satellite_revisit(accesses)
        assert "S1" in result
        # Gap between end of 1st (00:01) and start of 2nd (00:05) = 240s
        # Gap between end of 2nd (00:06) and start of 3rd (00:08) = 120s
        assert result["S1"]["mean_s"] == pytest.approx(180.0)
        assert result["S1"]["max_s"] == pytest.approx(240.0)
        assert result["S1"]["count"] == 3

    def test_single_access(self) -> None:
        accesses = [AccessInterval("S1", "t0", "t1", 60.0)]
        result = compute_per_satellite_revisit(accesses)
        assert result["S1"]["mean_s"] == 0.0
        assert result["S1"]["count"] == 1


# ---------------------------------------------------------------------------
# Tests: CSV formatting
# ---------------------------------------------------------------------------


class TestCsvFormatting:
    def test_access_csv_format(self) -> None:
        accesses = [
            AccessInterval("SAT-A", "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z", 60.0),
        ]
        result = format_access_csv(accesses)
        reader = csv.reader(io.StringIO(result))
        rows = list(reader)
        assert rows[0] == ["satellite", "start", "end", "duration_s"]
        assert rows[1][0] == "SAT-A"
        assert rows[1][3] == "60.0"

    def test_gap_csv_format(self) -> None:
        gaps = [GapInterval("2026-01-01T00:02:00Z", "2026-01-01T00:03:00Z", 60.0)]
        result = format_gap_csv(gaps)
        reader = csv.reader(io.StringIO(result))
        rows = list(reader)
        assert rows[0] == ["start", "end", "duration_s"]
        assert rows[1][2] == "60.0"


# ---------------------------------------------------------------------------
# Tests: compute_and_write_csvs
# ---------------------------------------------------------------------------


class TestComputeAndWriteCsvs:
    def test_writes_both_csvs(self, multi_sat_csv: Path, tmp_path: Path) -> None:
        out_dir = tmp_path / "output"
        compute_and_write_csvs(multi_sat_csv, out_dir)
        assert (out_dir / "access_intervals.csv").exists()
        assert (out_dir / "gap_intervals.csv").exists()

    def test_writes_single_sat(self, single_sat_csv: Path, tmp_path: Path) -> None:
        out_dir = tmp_path / "output"
        compute_and_write_csvs(single_sat_csv, out_dir)
        assert (out_dir / "access_intervals.csv").exists()
        assert (out_dir / "gap_intervals.csv").exists()

    def test_skips_empty(self, empty_csv: Path, tmp_path: Path) -> None:
        out_dir = tmp_path / "output"
        compute_and_write_csvs(empty_csv, out_dir)
        assert not (out_dir / "access_intervals.csv").exists()


# ---------------------------------------------------------------------------
# Tests: metadata loading
# ---------------------------------------------------------------------------


class TestMetadataLoading:
    def test_loads_project_config(self, multi_sat_csv: Path, config_json: Path) -> None:
        config = _load_config_metadata(multi_sat_csv, multi_sat_csv.parent)
        assert config.get("constellation", {}).get("mode") == "synthetic"

    def test_loads_last_run_config(self, multi_sat_csv: Path, tmp_path: Path) -> None:
        last_run = tmp_path / "LastRunConfig.json"
        last_run.write_text(
            json.dumps(
                {
                    "config": {
                        "constellation": {"mode": "live"},
                        "rf": {"frequency_ghz": 14.0},
                        "analysis": {"point": {"lat": 10.0, "lon": 70.0, "min_el": 5}},
                    }
                }
            ),
            encoding="utf-8",
        )
        # CSV is not in tmp_path so config.json won't be found there
        sub = tmp_path / "sub"
        sub.mkdir()
        csv_path = sub / "point_analysis.csv"
        import shutil

        shutil.copy2(str(multi_sat_csv), str(csv_path))
        config = _load_config_metadata(csv_path, tmp_path)
        assert config.get("constellation", {}).get("mode") == "live"

    def test_fallback_empty(self, multi_sat_csv: Path, tmp_path: Path) -> None:
        sub = tmp_path / "sub"
        sub.mkdir()
        csv_path = sub / "point_analysis.csv"
        import shutil

        shutil.copy2(str(multi_sat_csv), str(csv_path))
        config = _load_config_metadata(csv_path, sub)
        assert config == {}


# ---------------------------------------------------------------------------
# Tests: build_report_context (integration)
# ---------------------------------------------------------------------------


class TestBuildReportContext:
    def test_full_report(self, multi_sat_csv: Path, config_json: Path) -> None:
        ctx = build_report_context(multi_sat_csv, multi_sat_csv.parent)
        assert ctx["error"] is None
        assert ctx["summary"]["total_accesses"] == 5
        assert ctx["summary"]["num_gaps"] == 1
        assert ctx["summary"]["max_simultaneous"] > 0
        assert len(ctx["accesses"]) == 5
        assert len(ctx["gaps"]) == 1
        assert "SAT-A" in ctx["access_csv"]
        assert ctx["metadata"]["num_satellites"] == 3

    def test_empty_csv_error(self, empty_csv: Path) -> None:
        ctx = build_report_context(empty_csv, empty_csv.parent)
        assert ctx["error"] is not None
        assert "No satellites" in ctx["error"]

    def test_single_timestamp_error(self, tmp_path: Path) -> None:
        csv_path = tmp_path / "point_analysis.csv"
        rows = [
            "timestamp,sat_id,rank,sat_lat_deg,sat_lon_deg,sat_alt_km,elevation_deg,distance_km,azimuth_deg,off_axis_deg,fspl_db,pattern_db,clutter_db,additional_losses_db,polarization_loss_db,received_power_dbm,doppler_hz",
            "2026-01-01T00:00:00Z,SAT-A,1,10.0,70.0,550.0,30.0,1000.0,180.0,5.0,170.0,-2.0,0.0,2.0,0.0,-100.0,0.0",
        ]
        csv_path.write_text("\n".join(rows), encoding="utf-8")
        ctx = build_report_context(csv_path, tmp_path)
        assert ctx["error"] is not None
        assert "Insufficient" in ctx["error"]


# ---------------------------------------------------------------------------
# Tests: timeline data
# ---------------------------------------------------------------------------


class TestBuildTimelineData:
    def test_timeline_structure(self, multi_sat_csv: Path) -> None:
        df = parse_point_analysis_csv(multi_sat_csv)
        tl = build_timeline_data(df)
        assert "satellites" in tl
        assert "bars" in tl
        assert "sim_count" in tl
        assert len(tl["satellites"]) == 3
        assert tl["duration_s"] == 300.0
        assert tl["max_simultaneous"] == 2

    def test_empty_df(self) -> None:
        df = pd.DataFrame(columns=["timestamp", "sat_id"])
        tl = build_timeline_data(df)
        assert tl["satellites"] == []
        assert tl["bars"] == []


# ---------------------------------------------------------------------------
# Tests: Phase 4 — Access Report compatibility with widened CN CSV
# ---------------------------------------------------------------------------

CN_HEADER = (
    "timestamp,sat_id,rank,sat_lat_deg,sat_lon_deg,sat_alt_km,"
    "elevation_deg,distance_km,azimuth_deg,off_axis_deg,fspl_db,"
    "pattern_db,clutter_db,additional_losses_db,polarization_loss_db,"
    "received_power_dbm,cn0_db_hz,cn_db,g_over_t_db_per_k,doppler_hz"
)


@pytest.fixture
def widened_cn_csv(tmp_path: Path) -> Path:
    """point_analysis.csv widened with cn0_db_hz, cn_db, g_over_t_db_per_k columns.

    Mirrors the multi_sat_csv fixture timeline but includes CN columns.
    One row has a blank cn_db (bandwidth absent) to exercise the sentinel rule.
    """
    csv_path = tmp_path / "point_analysis_widened.csv"
    rows = [
        CN_HEADER,
        # T0: SAT-A (cn_db present)
        "2026-01-01T00:00:00Z,SAT-A,1,10.0,70.0,550.0,30.0,1000.0,180.0,5.0,170.0,-2.0,0.0,2.0,0.0,-100.0,92.5,17.1,-24.6,0.0",
        # T0: SAT-B (cn_db blank — bandwidth absent)
        "2026-01-01T00:00:00Z,SAT-B,2,15.0,75.0,550.0,20.0,1200.0,90.0,10.0,172.0,-4.0,0.0,2.0,0.0,-105.0,91.0,,-25.0,100.0",
        # T1: SAT-A
        "2026-01-01T00:01:00Z,SAT-A,1,11.0,71.0,550.0,28.0,1050.0,179.0,6.0,170.5,-2.5,0.0,2.0,0.0,-101.0,92.1,16.9,-24.7,50.0",
        # T2 gap (no row)
        # T3: SAT-B
        "2026-01-01T00:03:00Z,SAT-B,1,16.0,76.0,550.0,22.0,1150.0,88.0,9.0,171.5,-3.5,0.0,2.0,0.0,-104.0,90.8,,-25.2,200.0",
        # T4: SAT-A, SAT-C
        "2026-01-01T00:04:00Z,SAT-A,1,12.0,72.0,550.0,35.0,950.0,175.0,4.0,169.0,-1.5,0.0,2.0,0.0,-98.0,93.0,17.5,-24.1,75.0",
        "2026-01-01T00:04:00Z,SAT-C,2,20.0,80.0,550.0,15.0,1400.0,45.0,15.0,175.0,-6.0,0.0,2.0,0.0,-110.0,89.5,14.0,-26.0,-50.0",
        # T5: SAT-A
        "2026-01-01T00:05:00Z,SAT-A,1,13.0,73.0,550.0,32.0,980.0,176.0,5.0,169.5,-2.0,0.0,2.0,0.0,-99.0,92.8,17.3,-24.3,60.0",
    ]
    csv_path.write_text("\n".join(rows), encoding="utf-8")
    return csv_path


class TestAccessReportWithWidenedCnCsv:
    """Plan Phase 4 — widened CSV with CN columns must not break access report."""

    def test_parse_widened_csv_succeeds(self, widened_cn_csv: Path) -> None:
        """parse_point_analysis_csv() must succeed on a CSV with extra CN columns."""
        df = parse_point_analysis_csv(widened_cn_csv)
        assert not df.empty
        assert "sat_id" in df.columns
        assert "timestamp" in df.columns

    def test_parse_widened_csv_returns_correct_row_count(self, widened_cn_csv: Path) -> None:
        """All data rows must be loaded (7 rows, same as multi_sat_csv)."""
        df = parse_point_analysis_csv(widened_cn_csv)
        assert len(df) == 7

    def test_compute_access_intervals_unchanged_with_cn_columns(
        self, multi_sat_csv: Path, widened_cn_csv: Path
    ) -> None:
        """Access intervals computed from widened CSV must match those from narrow CSV."""
        narrow_intervals = compute_access_intervals(parse_point_analysis_csv(multi_sat_csv))
        df_wide = parse_point_analysis_csv(widened_cn_csv)
        intervals = compute_access_intervals(df_wide)
        assert intervals == narrow_intervals

        sat_ids = {iv.satellite for iv in intervals}
        assert "SAT-A" in sat_ids
        assert "SAT-B" in sat_ids
        # SAT-A is visible at T0+T1, then gap at T2+T3, then T4+T5 → two intervals
        sat_a = [iv for iv in intervals if iv.satellite == "SAT-A"]
        assert len(sat_a) == 2

    def test_build_report_context_succeeds_with_cn_columns(self, widened_cn_csv: Path, tmp_path: Path) -> None:
        """build_report_context() must complete without exception."""
        ctx = build_report_context(widened_cn_csv, tmp_path)
        assert ctx.get("error") is None
        assert ctx["summary"]["total_accesses"] == 5

    def test_blank_cn_db_row_does_not_raise(self, widened_cn_csv: Path) -> None:
        """Rows with blank cn_db (bandwidth absent) must not cause any error during parsing."""
        # Simply ensuring no exception is raised when the widened CSV is loaded.
        df = parse_point_analysis_csv(widened_cn_csv)
        assert len(compute_access_intervals(df)) == 5
        assert df["cn_db"].isna().any()
        # The blank cn_db cell (SAT-B rows) must not appear in sat_id / timestamp columns
        assert "SAT-B" in df["sat_id"].values
