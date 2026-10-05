"""KD-ORB-2: the Access Report's analysis window comes from the run itself.

The point CSV holds only rows where a satellite was visible, so its first and
last rows say nothing about when the run started or ended. The server writes
``point_analysis.run.json`` beside the CSV with the window it asked the
engine to sample; the report counts the gaps at both edges of that window --
but only after checking the sidecar belongs to this run and this CSV and
contains every row. Anything else falls back to the visible-row span, which
is what keeps a stale epoch (the -41900 % report) from ever reaching the
coverage maths again.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import sys
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from access_report import (  # noqa: E402
    _compute_system_gaps_from_timestamps,
    _load_config_metadata,
    build_report_context,
    build_timeline_data,
    compute_and_write_csvs,
    compute_csv_binding_for_path,
    compute_summary_statistics,
    parse_point_analysis_csv,
    report_config_sources,
    resolve_analysis_window,
    resolve_step_s,
)
from csv_writers import run_window_path, write_run_window  # noqa: E402

T0 = pd.Timestamp("2026-10-05T12:00:00Z")


def _iso(ts: pd.Timestamp) -> str:
    return ts.isoformat().replace("+00:00", "Z")


def _write_csv(path: Path, rows: list[tuple[pd.Timestamp | str, str]]) -> Path:
    """Minimal point CSV: one (timestamp, sat) per visible row."""
    lines = ["timestamp,sat_id,elevation_deg,received_power_dbm"]
    for ts, sat in rows:
        stamp = ts if isinstance(ts, str) else _iso(ts)
        lines.append(f"{stamp},{sat},20.0,-100.0")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _minutes(*offsets: float, sat: str = "SAT-1", base: pd.Timestamp = T0) -> list:
    return [(base + pd.Timedelta(minutes=m), sat) for m in offsets]


def _write_window(
    csv_path: Path,
    start,
    end,
    *,
    step_s: float = 60.0,
    run_id: str = "run-1",
    const_mode: str = "synthetic",
    binding: dict | None = None,
    config: dict | None = None,
) -> None:
    write_run_window(
        csv_path,
        {
            "run_id": run_id,
            "const_mode": const_mode,
            "start_iso": None if start is None else (start if isinstance(start, str) else _iso(start)),
            "end_iso": None if end is None else (end if isinstance(end, str) else _iso(end)),
            "duration_h": 6.0,
            "step_s": step_s,
            "min_el_deg": 10.0,
            "ground": {"lat": 12.9716, "lon": 77.5946},
            "csv": binding if binding is not None else compute_csv_binding_for_path(csv_path),
            "config": config or {},
        },
    )


def _report(csv_path: Path, **kwargs) -> dict:
    ctx = build_report_context(csv_path, csv_path.parent, **kwargs)
    assert ctx["error"] is None, ctx["error"]
    return ctx


def _gap_tuples(ctx) -> list[tuple[str, str, float]]:
    return [(g["start"], g["end"], g["duration_s"]) for g in ctx["gaps"]]


# ---------------------------------------------------------------------------
# W: window resolution
# ---------------------------------------------------------------------------


def test_w1_stale_epoch_sidecar_is_rejected_and_coverage_stays_in_range(tmp_path):
    """The reported bug: a window ~105 days before the data must not count."""
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1, 2, 10, 11, 12))
    stale = T0 - pd.Timedelta(days=105)
    _write_window(csv, stale, stale + pd.Timedelta(hours=6))

    ctx = _report(csv, expected_run_id="run-1")

    assert ctx["summary"]["window_source"] == "data"
    assert 0.0 <= ctx["summary"]["coverage_pct"] <= 100.0
    assert ctx["summary"]["total_duration_s"] == 12 * 60
    assert max(g["duration_s"] for g in ctx["gaps"]) <= ctx["summary"]["total_duration_s"]
    assert all(pd.Timestamp(g["start"]) >= T0 for g in ctx["gaps"])


def test_w2_no_sidecar_with_stale_last_run_config_uses_data_span_and_true_step(tmp_path):
    """Without a sidecar the shared LastRunConfig can neither move the window
    nor split accesses with its stale 30 s step."""
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1, 2, 3, 10, 11))
    (tmp_path / "LastRunConfig.json").write_text(
        json.dumps(
            {
                "config": {
                    "constellation": {
                        "mode": "synthetic",
                        "synthetic": {"epoch": "2026-06-22T11:30:08Z", "duration_h": 6, "step_s": 30},
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    ctx = build_report_context(csv, tmp_path)  # legacy sources: reads LastRunConfig

    assert ctx["summary"]["window_source"] == "data"
    assert ctx["summary"]["total_duration_s"] == 11 * 60
    assert _gap_tuples(ctx) == [(str(T0 + pd.Timedelta(minutes=3)), str(T0 + pd.Timedelta(minutes=10)), 420.0)]
    assert 0.0 <= ctx["summary"]["coverage_pct"] <= 100.0
    assert ctx["summary"]["total_accesses"] == 2  # a 30 s step would split all of them


def test_w3_real_leading_gap_is_counted(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(40, 41, 42, 43))
    _write_window(csv, T0, T0 + pd.Timedelta(minutes=43))

    ctx = _report(csv, expected_run_id="run-1")

    assert ctx["summary"]["window_source"] == "run"
    assert _gap_tuples(ctx)[0] == (str(T0), str(T0 + pd.Timedelta(minutes=40)), 2400.0)
    assert ctx["summary"]["total_duration_s"] == 43 * 60
    assert ctx["summary"]["coverage_pct"] == pytest.approx(100.0 * 180 / 2580)


def test_w4_real_trailing_gap_is_counted(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1, 2))
    _write_window(csv, T0, T0 + pd.Timedelta(minutes=30))

    ctx = _report(csv, expected_run_id="run-1")

    assert _gap_tuples(ctx)[-1] == (str(T0 + pd.Timedelta(minutes=2)), str(T0 + pd.Timedelta(minutes=30)), 1680.0)
    assert ctx["summary"]["total_duration_s"] == 30 * 60


def test_w5_sub_second_lead_before_the_first_row_is_not_a_gap(tmp_path):
    """Window starts 0.4 s before the first row: under the 1 s noise floor."""
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1, 2, 3))
    _write_window(csv, T0 - pd.Timedelta(seconds=0.4), T0 + pd.Timedelta(minutes=3))

    ctx = _report(csv, expected_run_id="run-1")

    assert ctx["summary"]["window_source"] == "run"
    assert ctx["gaps"] == []


def test_w5_sub_second_tail_after_the_last_row_is_not_a_gap(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1, 2, 3))
    _write_window(csv, T0, T0 + pd.Timedelta(minutes=3, seconds=0.4))

    ctx = _report(csv, expected_run_id="run-1")

    assert ctx["summary"]["window_source"] == "run"
    assert ctx["gaps"] == []


def test_w5_fractional_second_epoch_adds_no_edge_gap(tmp_path):
    """The engine truncates the epoch's microseconds; that is not a gap."""
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1, 2, 3))
    _write_window(csv, "2026-10-05T12:00:00.700Z", T0 + pd.Timedelta(minutes=3))

    ctx = _report(csv, expected_run_id="run-1")

    assert ctx["summary"]["window_source"] == "run"
    assert ctx["gaps"] == []
    assert ctx["summary"]["coverage_pct"] == 100.0


def test_w6_last_sample_past_nominal_end_is_absorbed(tmp_path):
    """D not a multiple of the step: the engine's last sample lands after
    start + D. The window widens to it -- no row outside, no negative gap."""
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1, 2, 3))
    end = T0 + pd.Timedelta(seconds=150)  # last sample at 180 s
    _write_window(csv, T0, end)

    ctx = _report(csv, expected_run_id="run-1")

    assert ctx["summary"]["window_source"] == "run"
    assert ctx["summary"]["total_duration_s"] == 180.0
    assert ctx["gaps"] == []
    assert all(0.0 <= b["end_frac"] <= 1.0 for b in ctx["timeline"]["bars"])


@pytest.mark.parametrize(
    "start, end",
    [
        (T0 + pd.Timedelta(minutes=5), T0 + pd.Timedelta(hours=1)),  # starts after the first row
        (T0 - pd.Timedelta(hours=2), T0 - pd.Timedelta(hours=1)),  # ends before the data
    ],
)
def test_w7_window_that_does_not_contain_the_data_is_rejected(tmp_path, start, end):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1, 2, 30))
    _write_window(csv, start, end)

    ctx = _report(csv, expected_run_id="run-1")

    assert ctx["summary"]["window_source"] == "data"
    assert ctx["summary"]["total_duration_s"] == 30 * 60


def test_w8_live_window_closed_at_last_poll_counts_trailing_gap(tmp_path):
    """Live: the end is the last poll, so the last ten polls seeing nothing
    show as a trailing gap; a first row with microseconds has no leading gap."""
    first = pd.Timestamp("2026-10-05T12:00:00.412345Z")
    rows = [(first + pd.Timedelta(seconds=5 * i), "SAT-1") for i in range(5)]
    csv = _write_csv(tmp_path / "point_analysis.csv", [(_iso(t), s) for t, s in rows])
    last_poll = first + pd.Timedelta(seconds=5 * 14)
    _write_window(csv, first, last_poll, step_s=5.0, const_mode="live")

    ctx = _report(csv, expected_run_id="run-1")

    assert ctx["summary"]["window_source"] == "run"
    assert ctx["gaps"][0]["start"] == str(first + pd.Timedelta(seconds=20))
    assert ctx["gaps"][0]["duration_s"] == pytest.approx(50.0)
    assert all(pd.Timestamp(g["start"]) >= first for g in ctx["gaps"])
    assert len(ctx["gaps"]) == 1


def test_w8_live_window_without_end_uses_data_span(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1, 2))
    _write_window(csv, T0 - pd.Timedelta(minutes=10), None, const_mode="live")

    ctx = _report(csv, expected_run_id="run-1")

    assert ctx["summary"]["window_source"] == "data"
    assert ctx["gaps"] == []


@pytest.mark.parametrize(
    "rows, start, end",
    [
        (_minutes(40, 41, 42, 43), T0, T0 + pd.Timedelta(minutes=43)),  # W3
        (_minutes(0, 1, 2), T0, T0 + pd.Timedelta(minutes=30)),  # W4
        (_minutes(0, 1, 2, 3), T0, T0 + pd.Timedelta(seconds=150)),  # W6
        (_minutes(0, 1, 5, 6), None, None),  # data span
    ],
)
def test_w9_report_timeline_and_saved_csvs_agree(tmp_path, rows, start, end):
    csv = _write_csv(tmp_path / "point_analysis.csv", rows)
    if start is not None:
        _write_window(csv, start, end)

    ctx = _report(csv)
    out = tmp_path / "out"
    compute_and_write_csvs(csv, out)
    saved = pd.read_csv(out / "gap_intervals.csv")

    assert [(r.start, r.end, round(r.duration_s, 1)) for r in saved.itertuples()] == [
        (g["start"], g["end"], round(g["duration_s"], 1)) for g in ctx["gaps"]
    ]
    assert ctx["timeline"]["duration_s"] == pytest.approx(ctx["summary"]["total_duration_s"])


@pytest.mark.parametrize(
    "rows, start, end",
    [
        (_minutes(0, 1, 2, 10, 11), T0 - pd.Timedelta(days=105), T0 - pd.Timedelta(days=105, hours=-6)),
        (_minutes(40, 41, 42, 43), T0, T0 + pd.Timedelta(minutes=43)),
        (_minutes(0, 1, 2), T0, T0 + pd.Timedelta(minutes=30)),
        (_minutes(0, 1, 2, 3), T0, T0 + pd.Timedelta(seconds=150)),
        (_minutes(0, 1, 2, 3), "2026-10-05T12:00:00.700Z", T0 + pd.Timedelta(minutes=3)),
    ],
)
def test_w10_every_timeline_fraction_is_inside_the_axis(tmp_path, rows, start, end):
    csv = _write_csv(tmp_path / "point_analysis.csv", rows)
    _write_window(csv, start, end)

    tl = _report(csv)["timeline"]

    fracs = [b["start_frac"] for b in tl["bars"]] + [b["end_frac"] for b in tl["bars"]]
    fracs += [c["time_frac"] for c in tl["sim_count"]]
    assert fracs and all(0.0 <= f <= 1.0 for f in fracs)


def test_w11_gaps_longer_than_the_window_are_clamped_with_a_warning(caplog):
    from access_report import GapInterval

    gaps = [GapInterval(start="a", end="b", duration_s=500.0)]
    with caplog.at_level(logging.WARNING, logger="access_report"):
        stats = compute_summary_statistics([], gaps, 100.0)

    assert stats["coverage_pct"] == 0.0
    assert "clamping" in caplog.text


def test_w12_sidecar_from_another_run_is_ignored(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(40, 41, 42))
    _write_window(csv, T0, T0 + pd.Timedelta(minutes=42), run_id="other-run")

    ctx = _report(csv, expected_run_id="run-1")

    assert ctx["summary"]["window_source"] == "data"


def test_w13_single_visible_sample_inside_a_run_window_is_a_report(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(30))
    _write_window(csv, T0, T0 + pd.Timedelta(minutes=60))

    ctx = _report(csv, expected_run_id="run-1")

    assert ctx["summary"]["window_source"] == "run"
    assert [g["duration_s"] for g in ctx["gaps"]] == [1800.0, 1800.0]
    assert ctx["summary"]["coverage_pct"] == 0.0


def test_w13_single_sample_without_window_still_reports_insufficient_data(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(30))

    assert "Insufficient data" in build_report_context(csv, tmp_path)["error"]


@pytest.mark.parametrize(
    "binding",
    [
        {"rows": 99, "first_ts": "2026-10-05T12:40:00Z", "last_ts": "2026-10-05T12:42:00Z"},
        {"rows": 3, "first_ts": "2026-10-05T12:39:00Z", "last_ts": "2026-10-05T12:42:00Z"},
        None,
    ],
)
def test_w14_sidecar_describing_another_csv_is_ignored(tmp_path, binding):
    """Concurrent preparations share Current: CSV_B beside sidecar_A."""
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(40, 41, 42))
    _write_window(csv, T0, T0 + pd.Timedelta(minutes=42), binding=binding or {"rows": 3})

    ctx = _report(csv, expected_run_id="run-1")

    assert ctx["summary"]["window_source"] == "data"


def test_binding_compares_instants_not_strings(tmp_path):
    """Live rows may carry an offset or microseconds; the same instant matches."""
    csv = _write_csv(
        tmp_path / "point_analysis.csv",
        [("2026-10-05T17:30:00+05:30", "SAT-1"), ("2026-10-05T12:01:00.000000Z", "SAT-1")],
    )
    _write_window(
        csv,
        T0,
        T0 + pd.Timedelta(minutes=5),
        binding={"rows": 2, "first_ts": "2026-10-05T12:00:00+00:00", "last_ts": "2026-10-05T17:31:00+05:30"},
    )

    assert _report(csv)["summary"]["window_source"] == "run"


# ---------------------------------------------------------------------------
# S: sampling step
# ---------------------------------------------------------------------------


def _ts(*seconds: float) -> list:
    return [T0 + pd.Timedelta(seconds=s) for s in seconds]


def test_s1_stale_config_step_is_ignored_in_favour_of_the_data():
    assert resolve_step_s(_ts(0, 60, 120, 600), None, 30) == 60.0


def test_s1_matching_config_step_is_used():
    assert resolve_step_s(_ts(0, 60, 120), None, 60.3) == 60.3


def test_s2_run_step_is_kept_with_sparse_visibility():
    """Deltas 120 s and 300 s are whole multiples of the true 60 s step."""
    assert resolve_step_s(_ts(0, 120, 420), 60.0, None) == 60.0


def test_s3_multiple_tolerance_is_absolute_not_relative_to_the_delta():
    assert resolve_step_s(_ts(0, 6030), 60.0, None) == 6030.0  # 30 s off a multiple: rejected
    assert resolve_step_s(_ts(0, 6001), 60.0, None) == 6001.0  # 1 s off: outside 0.6 s
    assert resolve_step_s(_ts(0, 6000.4), 60.0, None) == 60.0  # 0.4 s off: within 0.6 s


def test_s3_a_delta_shorter_than_half_a_step_is_not_a_multiple():
    """round(0.5 / 60) == 0, and 0.5 s is within 0.6 s of 0 * 60 -- only the
    k >= 1 guard stops a sub-step delta from validating the run step."""
    assert resolve_step_s(_ts(0, 0.5, 60.5), 60.0, None) == 0.5


def test_s_run_step_holds_vacuously_for_a_single_row():
    assert resolve_step_s(_ts(0), 60.0, None) == 60.0


def test_gap_threshold_uses_the_resolved_step_not_the_most_common_delta(tmp_path):
    """Sparse visibility: deltas 120,120,120,60 -- the mode (120) would hide
    the real 60 s-step gaps; the run step finds them."""
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 2, 4, 6, 7))
    _write_window(csv, T0, T0 + pd.Timedelta(minutes=7))

    ctx = _report(csv, expected_run_id="run-1")

    assert ctx["summary"]["num_gaps"] == 3


# ---------------------------------------------------------------------------
# Config sources (P3)
# ---------------------------------------------------------------------------


def test_explicit_sources_never_read_last_run_config(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1))
    (tmp_path / "LastRunConfig.json").write_text(
        json.dumps({"config": {"constellation": {"mode": "synthetic"}}}), encoding="utf-8"
    )

    assert _load_config_metadata(csv, tmp_path, sources=report_config_sources(csv)) == {}


def test_sidecar_config_block_feeds_the_report_header(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1, 2))
    config = {
        "constellation": {
            "mode": "synthetic",
            "synthetic": {"pattern": "delta", "num_planes": 6, "sats_per_plane": 11,
                          "altitude_km": 550, "inclination_deg": 53, "duration_h": 6, "step_s": 60},
        },
        "analysis": {"point": {"lat": 12.9716, "lon": 77.5946, "min_el": 10}},
        "rf": {"frequency_ghz": 12.0, "eirp_dbw": 70.0, "rx_gain_dbi": 0.0},
    }
    _write_window(csv, T0, T0 + pd.Timedelta(minutes=2), config=config)

    meta = _report(csv, sources=report_config_sources(csv))["metadata"]

    assert meta["const_description"] == "Walker Delta: 6 planes x 11 sats, 550 km, 53° inc"
    assert meta["freq_ghz"] == 12.0
    assert meta["ground_lat"] == 12.9716


def test_project_config_json_wins_over_the_sidecar(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1))
    (tmp_path / "config.json").write_text(json.dumps({"rf": {"frequency_ghz": 20.0}}), encoding="utf-8")
    _write_window(csv, T0, T0 + pd.Timedelta(minutes=1), config={"rf": {"frequency_ghz": 12.0}})

    config = _load_config_metadata(csv, tmp_path, sources=report_config_sources(csv))

    assert config["rf"]["frequency_ghz"] == 20.0


def test_p11_time_series_context_forwards_sources(tmp_path):
    from time_series_plot import build_time_series_context

    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1))
    with patch("time_series_plot._load_config_metadata", return_value={}) as loader:
        build_time_series_context(csv, tmp_path, sources=[tmp_path / "x.json"])
        build_time_series_context(csv, tmp_path)

    assert loader.call_args_list[0].kwargs["sources"] == [tmp_path / "x.json"]
    assert loader.call_args_list[1].kwargs["sources"] is None
    assert len(loader.call_args_list[0].kwargs["df"]) == 2  # every row, before rank-one filtering


# ---------------------------------------------------------------------------
# Sidecar writer
# ---------------------------------------------------------------------------


def test_write_run_window_round_trips_and_none_removes(tmp_path):
    csv = tmp_path / "point_analysis.csv"
    write_run_window(csv, {"run_id": "r"})
    assert json.loads(run_window_path(csv).read_text(encoding="utf-8")) == {"schema_version": 1, "run_id": "r"}
    assert run_window_path(csv).name == "point_analysis.run.json"

    write_run_window(csv, None)
    assert not run_window_path(csv).exists()


def test_unknown_schema_is_ignored(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(40, 41))
    _write_window(csv, T0, T0 + pd.Timedelta(hours=1))  # otherwise valid, incl. binding
    data = json.loads(run_window_path(csv).read_text(encoding="utf-8"))
    assert _report(csv)["summary"]["window_source"] == "run"
    data["schema_version"] = 2
    run_window_path(csv).write_text(json.dumps(data), encoding="utf-8")

    assert _report(csv)["summary"]["window_source"] == "data"


def test_unreadable_sidecar_is_ignored_not_a_500(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1))
    run_window_path(csv).write_bytes(bytes([0xFF, 0xFE]) + b" not utf-8 " + bytes([0x81]))

    ctx = _report(csv, sources=report_config_sources(csv))

    assert ctx["summary"]["window_source"] == "data"


def test_timeline_bars_split_on_the_run_step_like_the_summary(tmp_path):
    """Sparse 120 s deltas with a 60 s run step: three separate accesses in
    the summary, so three bars -- not one merged bar from an inferred step."""
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 2, 4))
    _write_window(csv, T0, T0 + pd.Timedelta(minutes=4))

    ctx = _report(csv)

    assert ctx["summary"]["total_accesses"] == 3
    assert len(ctx["timeline"]["bars"]) == 3


def test_report_config_sources_prefer_the_sidecar_over_the_client_snapshot(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1))
    snapshot = tmp_path / "Current" / "config.json"
    assert report_config_sources(csv, snapshot) == [tmp_path / "config.json", run_window_path(csv), snapshot]
    assert report_config_sources(csv, tmp_path / "config.json") == [tmp_path / "config.json", run_window_path(csv)]


def test_compute_system_gaps_without_window_uses_the_smallest_delta_not_the_mode():
    """Deltas 120,120,120,60: the mode (120) would report no gaps at all."""
    df = pd.DataFrame({"timestamp": pd.to_datetime(_ts(0, 120, 240, 360, 420)), "sat_id": "S"})
    gaps, _ = _compute_system_gaps_from_timestamps(df)
    assert [g.duration_s for g in gaps] == [120.0, 120.0, 120.0]


def test_resolve_analysis_window_widens_to_cover_every_row(tmp_path):
    csv = _write_csv(tmp_path / "point_analysis.csv", [("2026-10-05T11:59:59.500Z", "S"), (_iso(T0 + pd.Timedelta(minutes=3)), "S")])
    _write_window(csv, T0, T0 + pd.Timedelta(seconds=150))
    df = parse_point_analysis_csv(csv)

    window = resolve_analysis_window(csv, df)

    assert window.source == "run"
    assert window.start == df["timestamp"].min()
    assert window.end == df["timestamp"].max()
    assert build_timeline_data(df, window=window)["duration_s"] == pytest.approx(window.total_s)


# ---------------------------------------------------------------------------
# Server side: writing, publishing, closing (satellite_planner)
# ---------------------------------------------------------------------------


@pytest.fixture()
def sp():
    sys.modules.setdefault("settings", type(sys)("settings"))
    import satellite_planner

    return satellite_planner


def test_publish_carries_the_window_only_for_the_same_run(sp, tmp_path):
    current = tmp_path / "Current"
    run_dir = current / "runs" / "run-1"
    run_dir.mkdir(parents=True)
    csv = _write_csv(current / "point_analysis.csv", _minutes(0, 1))
    dst = run_dir / "point_analysis.csv"

    with patch.object(sp, "resolve_output_dir", return_value=current), patch.object(
        sp, "resolve_run_output_dir", return_value=run_dir
    ):
        _write_window(csv, T0, T0 + pd.Timedelta(minutes=1), run_id="run-1")
        sp._publish_prepared_exports_to_run("run-1", "point_analysis.csv")
        assert json.loads(run_window_path(dst).read_text(encoding="utf-8"))["run_id"] == "run-1"

        _write_window(csv, T0, T0 + pd.Timedelta(minutes=1), run_id="run-2")
        sp._publish_prepared_exports_to_run("run-1", "point_analysis.csv")
        assert not run_window_path(dst).exists()  # cleared, not left stale

        # A manifest that fails to re-emit must not leave the old window behind.
        _write_window(csv, T0, T0 + pd.Timedelta(minutes=1), run_id="run-1")
        sp._publish_prepared_exports_to_run("run-1", "point_analysis.csv")
        (current / "point_analysis.meta.json").write_text("[1]", encoding="utf-8")
        _write_window(csv, T0, T0 + pd.Timedelta(minutes=1), run_id="run-1")
        sp._publish_prepared_exports_to_run("run-1", "point_analysis.csv")
        assert not run_window_path(dst).exists()


def _live_us(sp, run_id: str, start: dt.datetime, polls: list[dt.datetime]):
    us = sp.UserState()
    us.point_analysis_run_window = {
        "run_id": run_id,
        "const_mode": "live",
        "start_iso": sp._dt_to_z(start),
        "duration_h": 0.5,
        "step_s": 5.0,
        "min_el_deg": 10.0,
        "ground": {"lat": 0.0, "lon": 0.0},
        "config": {},
    }
    us.live_point_analysis_timesteps = [{"time_iso": sp._dt_to_z(p)} for p in polls]
    return us


def _live_run_folder(tmp_path, run_id: str, start: dt.datetime) -> Path:
    run_dir = tmp_path / "runs" / run_id
    run_dir.mkdir(parents=True)
    _write_csv(run_dir / "point_analysis.csv", [(pd.Timestamp(start), "SAT-1"), (pd.Timestamp(start) + pd.Timedelta(seconds=5), "SAT-1")])
    return run_dir


def test_p8_stop_closes_the_live_window_at_the_last_poll(sp, tmp_path):
    start = dt.datetime(2026, 10, 5, 12, 0, 0, 412000, tzinfo=dt.timezone.utc)
    run_dir = _live_run_folder(tmp_path, "run-1", start)
    polls = [start + dt.timedelta(seconds=5 * i) for i in range(12)]
    us = _live_us(sp, "run-1", start, polls)

    with patch.object(sp, "resolve_run_output_dir", return_value=run_dir):
        sp._close_live_point_run_window(us, "run-1")

    window = json.loads(run_window_path(run_dir / "point_analysis.csv").read_text(encoding="utf-8"))
    assert window["end_iso"] == sp._dt_to_z(polls[-1])
    assert window["start_iso"] == sp._dt_to_z(start)
    assert window["csv"]["rows"] == 2
    ctx = _report(run_dir / "point_analysis.csv", expected_run_id="run-1")
    assert ctx["summary"]["window_source"] == "run"
    assert ctx["gaps"][-1]["duration_s"] == pytest.approx(50.0)  # polls 2..11 saw nothing


def test_p8c_second_stop_never_overwrites_a_closed_window(sp, tmp_path):
    start = dt.datetime(2026, 10, 5, 12, 0, tzinfo=dt.timezone.utc)
    run_dir = _live_run_folder(tmp_path, "run-1", start)
    us = _live_us(sp, "run-1", start, [start + dt.timedelta(seconds=5 * i) for i in range(6)])

    with patch.object(sp, "resolve_run_output_dir", return_value=run_dir):
        sp._close_live_point_run_window(us, "run-1")
        first = run_window_path(run_dir / "point_analysis.csv").read_text(encoding="utf-8")
        us.live_point_analysis_timesteps = [{"time_iso": sp._dt_to_z(start)}]
        sp._close_live_point_run_window(us, "run-1")

    assert run_window_path(run_dir / "point_analysis.csv").read_text(encoding="utf-8") == first


def test_p8b_another_runs_seed_is_never_used(sp, tmp_path):
    """Shared UserState holds run B's seed when run A is stopped: A gets nothing
    rather than B's start."""
    start = dt.datetime(2026, 10, 5, 12, 0, tzinfo=dt.timezone.utc)
    run_dir = _live_run_folder(tmp_path, "run-A", start)
    us = _live_us(sp, "run-B", start - dt.timedelta(days=3), [start + dt.timedelta(seconds=5)])

    with patch.object(sp, "resolve_run_output_dir", return_value=run_dir):
        sp._close_live_point_run_window(us, "run-A")

    assert not run_window_path(run_dir / "point_analysis.csv").exists()


def test_p8d_run_window_seed_round_trips_through_the_run_record(sp):
    us = sp.UserState()
    us.point_analysis_run_window = {"run_id": "run-1", "start_iso": "2026-10-05T12:00:00.412Z"}
    with sp.APP.test_request_context("/view_poll?run_id=run-1"), patch.object(sp, "get_user_id", return_value="u"):
        record = sp._new_live_run_record({}, {}, us, "point", run_id="run-1")
        assert record["point_analysis"]["run_window"] == us.point_analysis_run_window

        other = sp.UserState()
        other.point_analysis_run_window = {"run_id": "someone-else"}
        with patch.object(sp, "_retrieve_live_run", return_value=record):
            sp._restore_new_live_run_from_request(other, "point")
        assert other.point_analysis_run_window == us.point_analysis_run_window

        legacy = json.loads(json.dumps(record))
        legacy["point_analysis"].pop("run_window")
        with patch.object(sp, "_retrieve_live_run", return_value=legacy):
            sp._restore_new_live_run_from_request(other, "point")
        assert other.point_analysis_run_window is None


def test_p8d_live_session_snapshot_carries_the_seed(sp):
    us = sp.UserState()
    us.point_analysis_run_window = {"run_id": "run-1"}
    sp._capture_point_live_session(us, "run-1")
    us.point_analysis_run_window = {"run_id": "run-2"}

    assert sp._restore_point_live_session(us, "run-1")
    assert us.point_analysis_run_window == {"run_id": "run-1"}


def test_p9_cli_point_analysis_removes_a_stale_window(tmp_path):
    import cli_engine

    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1))
    _write_window(csv, T0, T0 + pd.Timedelta(minutes=1))
    state = type("S", (), {"sat_payload": [{"id": "x"}]})()
    with patch.object(cli_engine, "_radio_rf_log_http", return_value={"error": "boom"}):
        cli_engine.run_point_analysis(state, {}, {}, {}, tmp_path)

    assert not run_window_path(csv).exists()


def test_to_utc_treats_naive_as_utc_and_converts_aware(sp):
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    assert sp._to_utc(dt.datetime(2026, 10, 5, 10, 0)) == dt.datetime(2026, 10, 5, 10, 0, tzinfo=dt.timezone.utc)
    assert sp._to_utc(dt.datetime(2026, 10, 5, 10, 0, tzinfo=ist)) == dt.datetime(
        2026, 10, 5, 4, 30, tzinfo=dt.timezone.utc
    )


def test_parse_live_epoch_never_reads_a_naive_value_as_host_local(sp, monkeypatch):
    """Platform-independent: a naive astimezone() call -- the server-local
    trap -- raises here, so it cannot pass just because the host is on UTC."""
    import types

    class _NoNaiveAstimezone(dt.datetime):
        def astimezone(self, tz=None):
            if self.tzinfo is None:
                raise AssertionError("naive datetime read as server-local time")
            return super().astimezone(tz)

    monkeypatch.setattr(
        sp, "_dt", types.SimpleNamespace(datetime=_NoNaiveAstimezone, timezone=dt.timezone, timedelta=dt.timedelta)
    )
    assert sp._parse_live_epoch("2026-10-05T10:00:00") == dt.datetime(2026, 10, 5, 10, 0, tzinfo=dt.timezone.utc)
    assert sp._parse_live_epoch("2026-10-05T10:00:00+05:30") == dt.datetime(2026, 10, 5, 4, 30, tzinfo=dt.timezone.utc)


# ---------------------------------------------------------------------------
# Codex rev1: a rejected sidecar supplies neither window nor settings (F1);
# page and saved CSVs agree under live jitter (F2)
# ---------------------------------------------------------------------------

_FOREIGN_CONFIG = {"rf": {"frequency_ghz": 99, "pfd_l0_dbw_m2": -999, "pfd_l25_dbw_m2": -998}}


@pytest.mark.parametrize("case", ["other_run", "other_csv", "unknown_schema"])
def test_rev1_f1_rejected_sidecar_supplies_no_settings(tmp_path, case):
    from time_series_plot import build_time_series_context

    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1, 2))
    _write_window(
        csv,
        T0,
        T0 + pd.Timedelta(hours=6),
        run_id="run-B" if case == "other_run" else "run-A",
        binding={"rows": 99} if case == "other_csv" else None,
        config=_FOREIGN_CONFIG,
    )
    if case == "unknown_schema":
        data = json.loads(run_window_path(csv).read_text(encoding="utf-8"))
        data["schema_version"] = 2
        run_window_path(csv).write_text(json.dumps(data), encoding="utf-8")
    sources = report_config_sources(csv)

    ctx = _report(csv, sources=sources, expected_run_id="run-A")
    assert ctx["summary"]["window_source"] == "data"
    assert ctx["metadata"]["freq_ghz"] is None
    assert _load_config_metadata(csv, tmp_path, sources=sources, expected_run_id="run-A") == {}

    with patch("time_series_plot.build_pfd_analysis_data", side_effect=lambda df, config: config) as pfd:
        build_time_series_context(csv, tmp_path, sources=sources, expected_run_id="run-A")
    assert pfd.call_args.args[1] == {}


def test_rev1_f1_trusted_sidecar_still_supplies_settings(tmp_path):
    from time_series_plot import build_time_series_context

    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1, 2))
    _write_window(csv, T0, T0 + pd.Timedelta(hours=6), run_id="run-A", config=_FOREIGN_CONFIG)
    sources = report_config_sources(csv)

    assert _report(csv, sources=sources, expected_run_id="run-A")["metadata"]["freq_ghz"] == 99
    with patch("time_series_plot.build_pfd_analysis_data", side_effect=lambda df, config: config) as pfd:
        build_time_series_context(csv, tmp_path, sources=sources, expected_run_id="run-A")
    assert pfd.call_args.args[1]["rf"]["pfd_l0_dbw_m2"] == -999


def test_rev1_f1_open_live_seed_settings_are_this_runs(tmp_path):
    """An open live seed has no end and no binding yet -- by design; its
    settings are still the running run's own."""
    csv = _write_csv(tmp_path / "point_analysis.csv", _minutes(0, 1))
    write_run_window(
        csv,
        {"run_id": "run-A", "const_mode": "live", "start_iso": _iso(T0), "end_iso": None,
         "step_s": 5.0, "csv": None, "config": _FOREIGN_CONFIG},
    )

    config = _load_config_metadata(csv, tmp_path, sources=report_config_sources(csv), expected_run_id="run-A")
    assert config == _FOREIGN_CONFIG


def test_rev1_f2_page_and_saved_csvs_agree_under_live_jitter(tmp_path):
    """Visible rows at 0, 5.02, 12.53 s with a 5 s nominal step: 7.51 s breaks
    the exact-multiple rule, so the near-match fallback decides. Page and
    saved CSVs must pick the same step whatever config each was handed."""
    seconds = [0, 5.02, 12.53]
    csv = _write_csv(tmp_path / "point_analysis.csv", [(T0 + pd.Timedelta(seconds=s), "SAT-1") for s in seconds])
    _write_window(
        csv, T0, T0 + pd.Timedelta(seconds=12.53), step_s=5.0, run_id="run-A", const_mode="live",
        config={"constellation": {"mode": "live", "live": {"polling_interval_s": 5}}},
    )

    ctx = _report(csv, sources=report_config_sources(csv), expected_run_id="run-A")
    for config in (None, {}, {"constellation": {"mode": "live", "live": {"polling_interval_s": 5}}}):
        out = tmp_path / f"out-{len(str(config))}"
        compute_and_write_csvs(csv, out, config=config)
        saved_gaps = pd.read_csv(out / "gap_intervals.csv")
        saved_accesses = pd.read_csv(out / "access_intervals.csv")
        assert len(saved_gaps) == len(ctx["gaps"]) == 1
        assert len(saved_accesses) == len(ctx["accesses"]) == 2


def test_rev1_f2_data_span_exporter_uses_the_config_it_is_given(tmp_path):
    """No sidecar: the saved project's page reads the project config.json
    first, and project save hands that same config to the exporter."""
    seconds = [0, 5.02, 12.53]
    csv = _write_csv(tmp_path / "point_analysis.csv", [(T0 + pd.Timedelta(seconds=s), "SAT-1") for s in seconds])
    config = {"constellation": {"mode": "live", "live": {"polling_interval_s": 5}}}
    (tmp_path / "config.json").write_text(json.dumps(config), encoding="utf-8")

    ctx = _report(csv, sources=report_config_sources(csv))
    compute_and_write_csvs(csv, tmp_path / "out", config=config)

    assert len(pd.read_csv(tmp_path / "out" / "gap_intervals.csv")) == len(ctx["gaps"]) == 1
