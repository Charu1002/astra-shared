"""Access Report computation module for NetSim Astra.

Computes satellite visibility statistics from point_analysis.csv using
Ansys STK-aligned terminology and formulas. No Flask dependency — can be
imported from CLI tools, tests, and other non-web contexts.

Metrics follow Ansys STK Figure of Merit definitions:
- Access intervals: per-satellite contiguous visibility windows
- Gap intervals: system-level periods when zero satellites are visible
- Coverage Time %: fraction of analysis period with >= 1 satellite visible
- Mean/Max Response Time: STK Response Time FOM
- Time Average Gap (TAGap): expected gap duration at a random moment
"""

from __future__ import annotations

import csv
import io
import json
import logging
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from csv_writers import RUN_WINDOW_SCHEMA_VERSION, run_window_path

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class AccessInterval:
    """A single per-satellite visibility window."""

    satellite: str
    start: str  # ISO timestamp
    end: str  # ISO timestamp
    duration_s: float


@dataclass
class GapInterval:
    """A system-level gap (zero satellites visible)."""

    start: str  # ISO timestamp
    end: str  # ISO timestamp
    duration_s: float


@dataclass
class AnalysisWindow:
    """The period the report's statistics are measured over.

    ``source == "run"``: the run's own sampled window, read from the
    ``point_analysis.run.json`` sidecar and checked against the CSV. Gaps at
    the start and end of the run count (KD-ORB-2).

    ``source == "data"``: the span of the CSV's visible rows. No edge gaps --
    used whenever the sidecar is missing, belongs to another run or CSV, or
    does not contain the data.
    """

    start: pd.Timestamp
    end: pd.Timestamp
    step_s: float | None
    source: str

    @property
    def total_s(self) -> float:
        return (self.end - self.start).total_seconds()


# Leading/trailing gaps shorter than this are rounding artefacts of the
# engine's whole-second grid or a live run's microsecond start, not coverage.
_MAX_EDGE_GAP_NOISE_S = 1.0
# How far before the CSV's first row a run window may start and still be
# believed: the engine truncates the epoch's microseconds (orbit_propagation).
_START_TOLERANCE_S = 1.0


# ---------------------------------------------------------------------------
# CSV discovery
# ---------------------------------------------------------------------------


def find_output_csv(filename: str, candidate_dirs: list[Path]) -> Path | None:
    """Search candidate directories for a CSV file, return the first match.

    Args:
        filename: CSV filename to locate (e.g. ``"point_analysis.csv"``).
        candidate_dirs: Ordered list of directories to search.

    Returns:
        Path to the first existing file, or ``None`` if not found.
    """
    for folder in candidate_dirs:
        path = Path(folder) / filename
        if path.exists():
            return path
    return None


# ---------------------------------------------------------------------------
# CSV parsing
# ---------------------------------------------------------------------------


def parse_point_analysis_csv(csv_path: Path) -> pd.DataFrame:
    """Parse a point_analysis.csv into a DataFrame.

    Handles both synthetic and live CSV formats.  The returned DataFrame
    always has at least: ``timestamp``, ``sat_id``, ``elevation_deg``,
    ``received_power_dbm``.

    Args:
        csv_path: Path to the CSV file.

    Returns:
        DataFrame sorted by timestamp then sat_id.
    """
    df = pd.read_csv(csv_path)

    # Normalise column names (some CSVs use sat_lat_deg vs sat_lat etc.)
    rename_map: dict[str, str] = {}
    if "sat_lat_deg" in df.columns and "sat_lat" not in df.columns:
        rename_map["sat_lat_deg"] = "sat_lat"
    if "sat_lon_deg" in df.columns and "sat_lon" not in df.columns:
        rename_map["sat_lon_deg"] = "sat_lon"
    if rename_map:
        df = df.rename(columns=rename_map)

    # Parse timestamps. ISO8601 per element: a live CSV mixes forms (the first
    # row at a saved epoch without microseconds, later polls with them), and
    # inferring one format from the first row rejects the rest.
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, format="ISO8601")
    df = df.sort_values(["timestamp", "sat_id"]).reset_index(drop=True)
    return df


# ---------------------------------------------------------------------------
# Interval detection
# ---------------------------------------------------------------------------


def _infer_sampling_step_seconds(df: pd.DataFrame) -> float | None:
    """Infer the nominal sampling step from timestamps present in the CSV.

    Visibility CSVs omit timestamps at which no satellite is visible, so the
    largest timestamp differences cannot be used as the sampling step. The
    smallest positive difference is the nominal step for the visible data.
    """
    timestamps = sorted(df["timestamp"].dropna().unique())
    if len(timestamps) < 2:
        return None
    deltas = [
        (current - previous).total_seconds()
        for previous, current in zip(timestamps, timestamps[1:])
        if (current - previous).total_seconds() > 0
    ]
    return min(deltas) if deltas else None


def compute_access_intervals(df: pd.DataFrame, sampling_step_s: float | None = None) -> list[AccessInterval]:
    """Detect per-satellite access (visibility) intervals.

    An access interval is a contiguous run of timestamps where a satellite
    appears in the CSV.  A gap of one or more timesteps means the satellite
    set below the minimum elevation.

    Args:
        df: DataFrame from :func:`parse_point_analysis_csv`.
        sampling_step_s: Nominal CSV sampling step. If omitted, infer it from
            the smallest positive timestamp difference.

    Returns:
        List of :class:`AccessInterval`, sorted by start time then satellite.
    """
    if df.empty:
        return []

    if sampling_step_s is None:
        sampling_step_s = _infer_sampling_step_seconds(df)
    if sampling_step_s is None or sampling_step_s <= 0:
        sampling_step_s = 1.0
    # Allow small timestamp variation, but split when the next visible row is
    # more than one nominal sample interval after the previous visible row.
    gap_threshold_s = sampling_step_s * 1.5

    intervals: list[AccessInterval] = []

    for sat_id, group in df.groupby("sat_id"):
        sat_times = sorted(group["timestamp"].unique())
        if not sat_times:
            continue

        start = sat_times[0]
        prev = sat_times[0]

        for t in sat_times[1:]:
            elapsed_s = (t - prev).total_seconds()
            if elapsed_s > gap_threshold_s:
                # Gap detected — close current interval
                dur = (prev - start).total_seconds()
                intervals.append(
                    AccessInterval(
                        satellite=str(sat_id),
                        start=str(start),
                        end=str(prev),
                        duration_s=dur,
                    )
                )
                start = t
            prev = t

        # Close final interval
        dur = (prev - start).total_seconds()
        intervals.append(
            AccessInterval(
                satellite=str(sat_id),
                start=str(start),
                end=str(prev),
                duration_s=dur,
            )
        )

    intervals.sort(key=lambda a: (a.start, a.satellite))
    return intervals


def compute_gap_intervals(df: pd.DataFrame) -> list[GapInterval]:
    """Detect system-level gaps (periods when zero satellites are visible).

    Gaps at the analysis boundaries are included (STK "optimistic" algorithm —
    measured from the boundary, not extrapolated).

    Args:
        df: DataFrame from :func:`parse_point_analysis_csv`.

    Returns:
        List of :class:`GapInterval`, sorted chronologically.
    """
    if df.empty:
        return []

    sorted_ts = sorted(df["timestamp"].unique())
    if len(sorted_ts) < 2:
        return []

    # Count visible satellites at each timestamp
    vis_counts = df.groupby("timestamp")["sat_id"].nunique()

    gaps: list[GapInterval] = []
    gap_start = None

    for t in sorted_ts:
        count = vis_counts.get(t, 0)
        if count == 0:
            if gap_start is None:
                gap_start = t
        else:
            if gap_start is not None:
                # Previous timestamp was last zero — gap ended at prev ts
                gap_end = prev_t  # noqa: F821 — always set before this branch
                dur = (gap_end - gap_start).total_seconds()
                gaps.append(
                    GapInterval(
                        start=str(gap_start),
                        end=str(gap_end),
                        duration_s=dur,
                    )
                )
                gap_start = None
        prev_t = t  # noqa: F841

    # Handle trailing gap (gap extends to end of analysis)
    if gap_start is not None:
        dur = (sorted_ts[-1] - gap_start).total_seconds()
        gaps.append(
            GapInterval(
                start=str(gap_start),
                end=str(sorted_ts[-1]),
                duration_s=dur,
            )
        )

    return gaps


def _compute_system_gaps_from_timestamps(
    df: pd.DataFrame,
    window: AnalysisWindow | None = None,
    step_s: float | None = None,
) -> tuple[list[GapInterval], list]:
    """Return system-level gaps and sorted unique timestamps.

    The CSV only contains rows for visible satellites, so timestamps where
    *no* row exists represent global gaps.  We detect gaps by finding
    consecutive present timestamps separated by more than one nominal step.

    With a ``window`` whose source is ``"run"``, the stretch from the window
    start to the first visible row, and from the last visible row to the
    window end, are gaps too (KD-ORB-2). A ``"data"`` window adds none.

    ``step_s`` defaults to the window's step, then to the smallest positive
    timestamp difference.
    """
    sorted_ts = sorted(df["timestamp"].unique())
    if not sorted_ts:
        return [], sorted_ts

    if step_s is None and window is not None:
        step_s = window.step_s
    if step_s is None:
        step_s = _infer_sampling_step_seconds(df)

    gaps: list[GapInterval] = []
    edge_gaps = window is not None and window.source == "run"
    min_edge_s = min(_MAX_EDGE_GAP_NOISE_S, step_s / 2.0) if step_s else _MAX_EDGE_GAP_NOISE_S

    if edge_gaps:
        lead_s = (sorted_ts[0] - window.start).total_seconds()
        if lead_s >= min_edge_s:
            gaps.append(GapInterval(start=str(window.start), end=str(sorted_ts[0]), duration_s=lead_s))

    # Gaps: consecutive present timestamps separated by more than one step
    if step_s:
        for i in range(1, len(sorted_ts)):
            delta_s = (sorted_ts[i] - sorted_ts[i - 1]).total_seconds()
            if delta_s > step_s * 1.5:  # Allow 50% tolerance for step jitter
                # Gap spans from the last present timestamp to the next
                gaps.append(
                    GapInterval(
                        start=str(sorted_ts[i - 1]),
                        end=str(sorted_ts[i]),
                        duration_s=delta_s,
                    )
                )

    if edge_gaps:
        trail_s = (window.end - sorted_ts[-1]).total_seconds()
        if trail_s >= min_edge_s:
            gaps.append(GapInterval(start=str(sorted_ts[-1]), end=str(window.end), duration_s=trail_s))

    return gaps, sorted_ts


# ---------------------------------------------------------------------------
# Analysis window (KD-ORB-2)
# ---------------------------------------------------------------------------


def _parse_timestamp(value) -> pd.Timestamp | None:
    """Return a UTC timestamp for a stored value, or None if unavailable.

    A naive value is UTC; an aware one is converted, never relabelled.
    """
    if value in (None, ""):
        return None
    try:
        timestamp = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(timestamp):
        return None
    if timestamp.tzinfo is None:
        return timestamp.tz_localize("UTC")
    return timestamp.tz_convert("UTC")


def compute_csv_binding(df: pd.DataFrame) -> dict | None:
    """Identify the CSV a run-window sidecar describes.

    Row count plus the earliest and latest parsed instants. Writer and reader
    both call this on the parsed DataFrame, so the comparison never depends
    on how a timestamp happened to be written (offset, naive, microseconds)
    or on row order.
    """
    if df is None or df.empty:
        return None
    return {
        "rows": int(len(df)),
        "first_ts": df["timestamp"].min().isoformat(),
        "last_ts": df["timestamp"].max().isoformat(),
    }


def compute_csv_binding_for_rows(columns, rows) -> dict | None:
    """compute_csv_binding() for rows about to be written, without re-reading
    the file -- another preparation may already have replaced it in Current.
    None when there is no visible row (the sidecar then has nothing to bind)."""
    if not rows or not columns or "timestamp" not in columns:
        return None
    try:
        df = pd.DataFrame(list(rows), columns=list(columns))
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, format="ISO8601")
    except (TypeError, ValueError) as exc:
        logger.warning("Could not bind run window to the written rows: %s", exc)
        return None
    return compute_csv_binding(df)


def compute_csv_binding_for_path(csv_path: Path) -> dict | None:
    """compute_csv_binding() for a CSV on disk; None if it cannot be parsed."""
    try:
        return compute_csv_binding(parse_point_analysis_csv(Path(csv_path)))
    except Exception as exc:  # malformed / error-text CSV: no binding, no window
        logger.warning("Could not bind run window to %s: %s", csv_path, exc)
        return None


def _binding_matches(stored, df: pd.DataFrame) -> bool:
    if not isinstance(stored, dict):
        return False
    actual = compute_csv_binding(df)
    if actual is None:
        return False
    try:
        if int(stored.get("rows")) != actual["rows"]:
            return False
    except (TypeError, ValueError):
        return False
    for key in ("first_ts", "last_ts"):
        stored_ts = _parse_timestamp(stored.get(key))
        if stored_ts is None or stored_ts != _parse_timestamp(actual[key]):
            return False
    return True


def _run_window_provenance(sidecar: dict, df: pd.DataFrame, expected_run_id: str | None) -> str | None:
    """Why a sidecar does not belong to this run and CSV, or None if it does.

    One check for both of a sidecar's uses -- its window and its settings --
    so a sidecar rejected as another run's window can never still supply
    that run's frequency or PFD limits. An open live seed (no end yet, so no
    binding yet) is this run's by its run_id alone; any binding that is
    present must match.
    """
    if expected_run_id is not None and str(sidecar.get("run_id") or "") != str(expected_run_id):
        return "run window belongs to another run"
    stored = sidecar.get("csv")
    if stored is None:
        open_live_seed = sidecar.get("const_mode") == "live" and not sidecar.get("end_iso")
        return None if open_live_seed else "run window describes a different CSV"
    if not _binding_matches(stored, df):
        return "run window describes a different CSV"
    return None


def load_run_window(csv_path: Path) -> dict | None:
    """Read the run-window sidecar next to a CSV, or None if absent/invalid."""
    sidecar = run_window_path(Path(csv_path))
    if not sidecar.is_file():
        return None
    try:
        with sidecar.open(encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:  # ValueError: bad JSON or not UTF-8
        logger.warning("Ignoring unreadable run window %s: %s", sidecar, exc)
        return None
    if not isinstance(data, dict) or data.get("schema_version") != RUN_WINDOW_SCHEMA_VERSION:
        logger.warning("Ignoring run window %s with unknown schema", sidecar)
        return None
    return data


def _positive_float(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def resolve_step_s(sorted_ts: list, run_step_s=None, config_step_s=None) -> float | None:
    """Pick the sampling step used to split accesses and detect gaps.

    1. The run window's step, if every visible-row delta is (within 1 % of a
       step) a whole number of steps. Holds vacuously with a single row.
    2. Otherwise a config step, only if it matches the smallest delta to 1 %;
       a stale config step must not split every access.
    3. Otherwise the smallest delta.

    The most-common delta is never used: with sparse visibility it can be a
    multiple of the step, and live polling jitter makes it arbitrary.
    """
    deltas = [
        (current - previous).total_seconds()
        for previous, current in zip(sorted_ts, sorted_ts[1:])
        if (current - previous).total_seconds() > 0
    ]
    run_step = _positive_float(run_step_s)
    if run_step is not None:
        tolerance = 0.01 * run_step
        if all(round(d / run_step) >= 1 and abs(d - round(d / run_step) * run_step) <= tolerance for d in deltas):
            return run_step
    min_delta = min(deltas) if deltas else None
    config_step = _positive_float(config_step_s)
    if config_step is not None and min_delta is not None and abs(config_step - min_delta) <= 0.01 * min_delta:
        return config_step
    if min_delta is not None:
        return min_delta
    return config_step


def resolve_analysis_window(
    csv_path: Path,
    df: pd.DataFrame,
    *,
    expected_run_id: str | None = None,
    config_step_s=None,
) -> AnalysisWindow:
    """Return the window a report over ``df`` is measured on.

    The run's sidecar is believed only when it belongs to the run being
    viewed, describes this exact CSV, has an end (a live run gets one at
    stop), and contains every visible row. Anything else falls back to the
    data span -- which is what made a stale epoch harmless again.
    """
    sorted_ts = sorted(df["timestamp"].unique())
    first, last = sorted_ts[0], sorted_ts[-1]

    def data_window(reason: str | None) -> AnalysisWindow:
        if reason:
            logger.info("Access report uses the data span for %s: %s", csv_path, reason)
        return AnalysisWindow(first, last, resolve_step_s(sorted_ts, None, config_step_s), "data")

    sidecar = load_run_window(csv_path)
    if sidecar is None:
        return data_window(None)
    reason = _run_window_provenance(sidecar, df, expected_run_id)
    if reason:
        return data_window(reason)
    start = _parse_timestamp(sidecar.get("start_iso"))
    end = _parse_timestamp(sidecar.get("end_iso"))
    if start is None or end is None or end < start:
        return data_window("run window has no complete start/end")
    run_step = _positive_float(sidecar.get("step_s"))
    slack_s = run_step or 0.0
    if (start - first).total_seconds() > _START_TOLERANCE_S or (last - end).total_seconds() > slack_s:
        logger.warning(
            "Ignoring run window %s..%s for %s: it does not contain the data %s..%s",
            start, end, csv_path, first, last,
        )
        return data_window(None)

    # The engine's grid can put the last sample up to one step past the
    # nominal end, and truncation can put the first a fraction of a second
    # before the start; widen to cover both so no row is outside the window.
    # A trusted run window's own step is also the near-match candidate: live
    # polling jitter can break the exact-multiple rule, and falling back to
    # whatever config the caller happened to load would let the page and the
    # saved interval CSVs pick different steps for the same run.
    return AnalysisWindow(
        min(start, first),
        max(end, last),
        resolve_step_s(sorted_ts, run_step, run_step if run_step is not None else config_step_s),
        "run",
    )


# ---------------------------------------------------------------------------
# Summary statistics (STK-aligned)
# ---------------------------------------------------------------------------


def compute_summary_statistics(
    accesses: list[AccessInterval],
    gaps: list[GapInterval],
    total_duration_s: float,
) -> dict:
    """Compute STK Figure-of-Merit aligned summary statistics.

    Args:
        accesses: Per-satellite access intervals.
        gaps: System-level gap intervals.
        total_duration_s: Total analysis duration in seconds.

    Returns:
        Dictionary of metric name → value.
    """
    T = max(total_duration_s, 1e-9)  # avoid division by zero

    # Access statistics
    access_durations = [a.duration_s for a in accesses]
    num_accesses = len(accesses)

    if access_durations:
        min_access = min(access_durations)
        max_access = max(access_durations)
        mean_access = sum(access_durations) / len(access_durations)
    else:
        min_access = max_access = mean_access = 0.0

    # Gap statistics
    gap_durations = [g.duration_s for g in gaps]
    num_gaps = len(gaps)

    if gap_durations:
        min_gap = min(gap_durations)
        max_gap = max(gap_durations)
        mean_gap = sum(gap_durations) / len(gap_durations)
    else:
        min_gap = max_gap = mean_gap = 0.0

    # Coverage time. Gaps are measured inside the analysis window, so they can
    # never exceed it; if they do, the window is wrong (the -41900 % report)
    # and the clamp only keeps the tile honest while the warning says why.
    total_gap_time = sum(gap_durations)
    covered_time = T - total_gap_time
    if covered_time < 0 or covered_time > T:
        logger.warning(
            "Coverage out of range (gaps %.1fs over a %.1fs window); clamping", total_gap_time, T
        )
        covered_time = min(max(covered_time, 0.0), T)
    coverage_pct = 100.0 * covered_time / T

    # Time Average Gap: TAGap = sum(gap_i^2) / T
    sum_gap_sq = sum(g**2 for g in gap_durations)
    time_avg_gap = sum_gap_sq / T

    # Response Time (STK definitions)
    mean_response_time = time_avg_gap / 2.0  # TAGap / 2
    max_response_time = max_gap  # longest gap

    return {
        "total_accesses": num_accesses,
        "access_duration_min_s": min_access,
        "access_duration_mean_s": mean_access,
        "access_duration_max_s": max_access,
        "num_gaps": num_gaps,
        "gap_duration_min_s": min_gap,
        "gap_duration_mean_s": mean_gap,
        "gap_duration_max_s": max_gap,
        "coverage_pct": coverage_pct,
        "covered_time_s": covered_time,
        "total_gap_time_s": total_gap_time,
        "time_avg_gap_s": time_avg_gap,
        "mean_response_time_s": mean_response_time,
        "max_response_time_s": max_response_time,
        "total_duration_s": T,
    }


# ---------------------------------------------------------------------------
# Per-satellite revisit
# ---------------------------------------------------------------------------


def compute_per_satellite_revisit(
    accesses: list[AccessInterval],
) -> dict[str, dict]:
    """Compute per-satellite revisit times (time between consecutive passes).

    Args:
        accesses: Per-satellite access intervals.

    Returns:
        Dict mapping satellite ID to ``{"mean_s": float, "max_s": float, "count": int}``.
    """
    from collections import defaultdict

    by_sat: dict[str, list[AccessInterval]] = defaultdict(list)
    for a in accesses:
        by_sat[a.satellite].append(a)

    result: dict[str, dict] = {}
    for sat_id, sat_accesses in sorted(by_sat.items()):
        sat_accesses.sort(key=lambda a: a.start)
        if len(sat_accesses) < 2:
            result[sat_id] = {"mean_s": 0.0, "max_s": 0.0, "count": len(sat_accesses)}
            continue

        revisits = []
        for i in range(1, len(sat_accesses)):
            prev_end = pd.Timestamp(sat_accesses[i - 1].end)
            curr_start = pd.Timestamp(sat_accesses[i].start)
            gap = (curr_start - prev_end).total_seconds()
            revisits.append(gap)

        result[sat_id] = {
            "mean_s": sum(revisits) / len(revisits) if revisits else 0.0,
            "max_s": max(revisits) if revisits else 0.0,
            "count": len(sat_accesses),
        }

    return result


# ---------------------------------------------------------------------------
# Timeline data for visualization
# ---------------------------------------------------------------------------


def build_timeline_data(
    df: pd.DataFrame,
    gaps: list[GapInterval] | None = None,
    window: AnalysisWindow | None = None,
) -> dict:
    """Build timeline visualization data (Gantt chart + simultaneous count).

    Args:
        df: DataFrame from :func:`parse_point_analysis_csv`.
        gaps: System-level gap intervals.  When provided, zero-count
            entries are injected into ``sim_count`` so the line chart
            drops to zero during coverage gaps.
        window: The analysis window from :func:`resolve_analysis_window`.
            The axis spans it, so it matches the summary's T; every row
            lies inside it, so every fraction is within [0, 1]. Defaults to
            the data span.

    Returns:
        Dictionary with keys:
        - ``satellites``: list of satellite IDs (Y-axis labels)
        - ``bars``: list of ``{sat, start_frac, end_frac, start_iso, end_iso, duration_s}``
        - ``sim_count``: list of ``{time_frac, time_iso, count}`` for line chart
        - ``start_iso``: simulation start timestamp
        - ``end_iso``: simulation end timestamp
        - ``duration_s``: total duration
    """
    if df.empty:
        return {
            "satellites": [],
            "bars": [],
            "sim_count": [],
            "start_iso": "",
            "end_iso": "",
            "duration_s": 0,
        }

    sorted_ts = sorted(df["timestamp"].unique())
    t_start = window.start if window is not None else sorted_ts[0]
    t_end = window.end if window is not None else sorted_ts[-1]
    total_s = max((t_end - t_start).total_seconds(), 1e-9)

    # Per-satellite access bars, split on the same step as the summary
    accesses = compute_access_intervals(df, sampling_step_s=window.step_s if window is not None else None)

    # Get unique satellites ordered by first appearance
    sat_order: list[str] = []
    seen: set[str] = set()
    for a in accesses:
        if a.satellite not in seen:
            sat_order.append(a.satellite)
            seen.add(a.satellite)

    bars = []
    for a in accesses:
        s = pd.Timestamp(a.start)
        e = pd.Timestamp(a.end)
        bars.append(
            {
                "sat": a.satellite,
                "start_frac": (s - t_start).total_seconds() / total_s,
                "end_frac": (e - t_start).total_seconds() / total_s,
                "start_iso": a.start,
                "end_iso": a.end,
                "duration_s": a.duration_s,
            }
        )

    # Simultaneous satellite count per timestamp
    vis_counts = df.groupby("timestamp")["sat_id"].nunique()
    sim_count = []
    for t in sorted_ts:
        count = vis_counts.get(t, 0)
        frac = (t - t_start).total_seconds() / total_s
        sim_count.append(
            {
                "time_frac": frac,
                "time_iso": str(t),
                "count": int(count),
            }
        )

    # Max simultaneous (before injecting zeros)
    max_simultaneous = max((c["count"] for c in sim_count), default=0)

    # Inject zero-count entries during system gaps so the chart drops to 0
    if gaps:
        eps_frac = 0.5 / total_s  # half-second offset as fraction
        for g in gaps:
            gs = pd.Timestamp(g.start)
            ge = pd.Timestamp(g.end)
            gap_start_frac = (gs - t_start).total_seconds() / total_s
            gap_end_frac = (ge - t_start).total_seconds() / total_s
            # Zero just after gap start and just before gap end
            sim_count.append(
                {
                    "time_frac": gap_start_frac + eps_frac,
                    "time_iso": str(gs),
                    "count": 0,
                }
            )
            sim_count.append(
                {
                    "time_frac": gap_end_frac - eps_frac,
                    "time_iso": str(ge),
                    "count": 0,
                }
            )
        sim_count.sort(key=lambda x: x["time_frac"])

    return {
        "satellites": sat_order,
        "bars": bars,
        "sim_count": sim_count,
        "start_iso": str(t_start),
        "end_iso": str(t_end),
        "duration_s": total_s,
        "max_simultaneous": max_simultaneous,
    }


# ---------------------------------------------------------------------------
# CSV formatting for download
# ---------------------------------------------------------------------------


def format_access_csv(accesses: list[AccessInterval]) -> str:
    """Format access intervals as a CSV string for download.

    Args:
        accesses: Per-satellite access intervals.

    Returns:
        CSV string with header row.
    """
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["satellite", "start", "end", "duration_s"])
    for a in accesses:
        writer.writerow([a.satellite, a.start, a.end, f"{a.duration_s:.1f}"])
    return buf.getvalue()


def format_gap_csv(gaps: list[GapInterval]) -> str:
    """Format gap intervals as a CSV string for download.

    Args:
        gaps: System-level gap intervals.

    Returns:
        CSV string with header row.
    """
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["start", "end", "duration_s"])
    for g in gaps:
        writer.writerow([g.start, g.end, f"{g.duration_s:.1f}"])
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Auto-save: write CSVs to output directory
# ---------------------------------------------------------------------------


def _analyse(csv_path: Path, df: pd.DataFrame, config: dict, expected_run_id: str | None):
    """Window, accesses and gaps for one CSV -- the single computation behind
    both the Access Report page and the saved interval CSVs, so the two can
    only disagree if they are handed different configs."""
    metadata = _extract_metadata_from_config(config, df)
    window = resolve_analysis_window(
        csv_path, df, expected_run_id=expected_run_id, config_step_s=metadata.get("step_s")
    )
    accesses = compute_access_intervals(df, sampling_step_s=window.step_s)
    gaps, _ = _compute_system_gaps_from_timestamps(df, window=window)
    return metadata, window, accesses, gaps


def compute_and_write_csvs(csv_path: Path, output_dir: Path, *, config: dict | None = None) -> None:
    """Parse point_analysis.csv and write access/gap interval CSVs.

    Args:
        csv_path: Path to point_analysis.csv.
        output_dir: Directory to write access_intervals.csv and gap_intervals.csv.
        config: The config the report on this CSV will read. Project save
            passes the config it is about to write as the project's
            config.json, which the saved project's Access Report reads first
            -- so the saved CSVs and the page use the same step.
    """
    try:
        df = parse_point_analysis_csv(csv_path)
        if df.empty:
            return

        _metadata, _window, accesses, gaps = _analyse(Path(csv_path), df, config or {}, None)

        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        access_csv = output_dir / "access_intervals.csv"
        with access_csv.open("w", newline="", encoding="utf-8") as f:
            f.write(format_access_csv(accesses))

        gap_csv = output_dir / "gap_intervals.csv"
        with gap_csv.open("w", newline="", encoding="utf-8") as f:
            f.write(format_gap_csv(gaps))

    except Exception as exc:
        logger.warning("Failed to write access report CSVs: %s", exc)


# ---------------------------------------------------------------------------
# Metadata loading
# ---------------------------------------------------------------------------


def _read_config_source(path: Path, *, df: pd.DataFrame | None = None, expected_run_id: str | None = None) -> dict:
    """Read one config source; {} if absent or unusable.

    A project config.json is the config itself. A run-window sidecar carries
    its config under ``"config"``, and it is used only when the sidecar
    passes the same provenance check as its window (schema, run_id, CSV
    binding) -- another run's sidecar must not supply this run's settings.
    """
    path = Path(path)
    if path.name.endswith(".run.json"):
        csv_path = path.with_name(path.name[: -len(".run.json")] + ".csv")
        sidecar = load_run_window(csv_path)
        if sidecar is None:
            return {}
        if df is None:
            try:
                df = parse_point_analysis_csv(csv_path)
            except Exception as exc:
                logger.warning("Ignoring run window settings for unreadable %s: %s", csv_path, exc)
                return {}
        reason = _run_window_provenance(sidecar, df, expected_run_id)
        if reason:
            logger.info("Ignoring run window settings in %s: %s", path, reason)
            return {}
        inner = sidecar.get("config")
        return inner if isinstance(inner, dict) else {}
    if not path.is_file():
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:  # ValueError: bad JSON or not UTF-8
        logger.warning("Failed to read %s: %s", path.name, exc)
        return {}
    return data if isinstance(data, dict) else {}


def report_config_sources(csv_path: Path, fallback_config: Path | None = None) -> list[Path]:
    """Config sources for a report on ``csv_path`` that never leave its run.

    The CSV's own folder first (a saved project's config.json), then the
    server-written config inside the CSV's own run-window sidecar, then an
    optional caller-chosen fallback (a user's own Current/config.json, which
    is the client's form snapshot). Never the app-global LastRunConfig.json,
    which belongs to no particular run.
    """
    csv_path = Path(csv_path)
    own_config = csv_path.parent / "config.json"
    sources = [own_config, run_window_path(csv_path)]
    if fallback_config is not None and Path(fallback_config) != own_config:
        sources.append(Path(fallback_config))
    return sources


def _load_config_metadata(
    csv_path: Path,
    base_dir: Path,
    *,
    sources: list[Path] | None = None,
    expected_run_id: str | None = None,
    df: pd.DataFrame | None = None,
) -> dict:
    """Load simulation metadata from config JSON files.

    With ``sources``, the first of those files that yields a config wins and
    nothing else is consulted (see :func:`report_config_sources`).

    Without it (legacy / no-user dev path), the search order is:
    1. ``config.json`` in the same directory as the CSV (saved project)
    2. ``LastRunConfig.json`` at ``base_dir`` (fresh run)
    3. Fallback: empty dict

    Args:
        csv_path: Path to point_analysis.csv.
        base_dir: Application base directory.
        sources: Explicit, ordered config files to try instead.
        expected_run_id: The run being viewed, for a sidecar source.
        df: The parsed CSV, for a sidecar source's binding check.

    Returns:
        Config dict (or empty dict if unavailable).
    """
    if sources is not None:
        for source in sources:
            config = _read_config_source(source, df=df, expected_run_id=expected_run_id)
            if config:
                return config
        return {}

    # 1. Project config.json next to CSV
    project_config = csv_path.parent / "config.json"
    if project_config.exists():
        try:
            with open(project_config, encoding="utf-8") as f:
                data = json.load(f)
            # Project config.json stores the config at top level
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read project config.json: %s", exc)

    # 2. LastRunConfig.json at base_dir
    last_run = base_dir / "LastRunConfig.json"
    if last_run.exists():
        try:
            with open(last_run, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                if "config" in data and isinstance(data["config"], dict):
                    return data["config"]
                return data
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to read LastRunConfig.json: %s", exc)

    return {}


def _extract_metadata_from_config(config: dict, df: pd.DataFrame) -> dict:
    """Extract display metadata from config and CSV data.

    Args:
        config: Configuration dict (from config.json or LastRunConfig.json).
        df: Parsed DataFrame.

    Returns:
        Metadata dict for template rendering.
    """
    meta: dict = {"config_available": bool(config)}

    # Ground station
    point_cfg = config.get("analysis", {}).get("point", {})
    meta["ground_lat"] = point_cfg.get("lat")
    meta["ground_lon"] = point_cfg.get("lon")
    meta["min_el_deg"] = point_cfg.get("min_el")

    # Constellation info
    const = config.get("constellation", {})
    const_mode = const.get("mode", "unknown")
    meta["const_mode"] = const_mode

    if const_mode == "synthetic":
        syn = const.get("synthetic", {})
        meta["const_description"] = (
            f"Walker {syn.get('pattern', 'delta').title()}: "
            f"{syn.get('num_planes', '?')} planes x "
            f"{syn.get('sats_per_plane', '?')} sats, "
            f"{syn.get('altitude_km', '?')} km, "
            f"{syn.get('inclination_deg', '?')}\u00b0 inc"
        )
        meta["duration_h"] = syn.get("duration_h")
        meta["step_s"] = syn.get("step_s")
    elif const_mode == "live":
        live = const.get("live", {})
        meta["const_description"] = (
            f"Live constellation (cat {live.get('constellation', '?')}), max {live.get('max_sats', '?')} sats"
        )
        analysis = config.get("analysis", {}).get("point", {})
        meta["duration_h"] = analysis.get("recording_duration_h")
        meta["step_s"] = live.get("polling_interval_s")
    else:
        meta["const_description"] = f"Constellation mode: {const_mode}"
        meta["duration_h"] = None
        meta["step_s"] = None

    # RF parameters
    rf = config.get("rf", {})
    meta["freq_ghz"] = rf.get("frequency_ghz")
    meta["eirp_dbw"] = rf.get("eirp_dbw")
    meta["rx_gain_dbi"] = rf.get("rx_gain_dbi")

    # Derive from CSV if config missing
    if df is not None and not df.empty:
        sorted_ts = sorted(df["timestamp"].unique())
        meta["actual_start"] = str(sorted_ts[0])
        meta["actual_end"] = str(sorted_ts[-1])
        meta["actual_duration_s"] = (sorted_ts[-1] - sorted_ts[0]).total_seconds()
        meta["num_satellites"] = df["sat_id"].nunique()
        meta["num_timesteps"] = len(sorted_ts)
        meta["satellite_ids"] = sorted(df["sat_id"].unique().tolist())
    else:
        meta["actual_start"] = meta["actual_end"] = ""
        meta["actual_duration_s"] = 0
        meta["num_satellites"] = 0
        meta["num_timesteps"] = 0
        meta["satellite_ids"] = []

    return meta


# ---------------------------------------------------------------------------
# Main report builder
# ---------------------------------------------------------------------------


def build_report_context(
    csv_path: Path,
    base_dir: Path,
    *,
    sources: list[Path] | None = None,
    expected_run_id: str | None = None,
) -> dict:
    """Build the full report context for the access_report.html template.

    Args:
        csv_path: Path to point_analysis.csv.
        base_dir: Application base directory (for LastRunConfig.json fallback).
        sources: Explicit config sources (see :func:`_load_config_metadata`).
        expected_run_id: The run being viewed; a run-window sidecar written
            for any other run is ignored.

    Returns:
        Dictionary containing all template variables:
        - ``metadata``: simulation metadata
        - ``summary``: STK-aligned summary statistics
        - ``accesses``: list of AccessInterval dicts
        - ``gaps``: list of GapInterval dicts
        - ``timeline``: timeline visualization data
        - ``access_csv``: CSV string for access intervals download
        - ``gap_csv``: CSV string for gap intervals download
        - ``error``: error message (if any)
    """
    csv_path = Path(csv_path)
    base_dir = Path(base_dir)

    # Parse CSV
    try:
        df = parse_point_analysis_csv(csv_path)
    except Exception as exc:
        return {"error": f"Failed to read point_analysis.csv: {exc}"}

    if df.empty:
        return {"error": "No satellites were visible during the simulation."}

    # Load metadata
    config = _load_config_metadata(
        csv_path, base_dir, sources=sources, expected_run_id=expected_run_id, df=df
    )

    # The window every statistic below is measured over (KD-ORB-2)
    metadata, window, accesses, gaps = _analyse(csv_path, df, config, expected_run_id)

    # With only the data to go on, one timestamp has no span to measure. A
    # run window still does: a single visible sample inside a known run.
    sorted_ts = sorted(df["timestamp"].unique())
    if window.source == "data" and len(sorted_ts) < 2:
        return {"error": "Insufficient data for access analysis (need \u22652 timesteps)."}

    # Summary statistics
    summary = compute_summary_statistics(accesses, gaps, window.total_s)
    summary["window_source"] = window.source
    summary["window_start"] = str(window.start)
    summary["window_end"] = str(window.end)

    # Max simultaneous satellites
    vis_counts = df.groupby("timestamp")["sat_id"].nunique()
    summary["max_simultaneous"] = int(vis_counts.max()) if not vis_counts.empty else 0

    # Timeline data
    timeline = build_timeline_data(df, gaps=gaps, window=window)

    # CSV strings for download
    access_csv = format_access_csv(accesses)
    gap_csv = format_gap_csv(gaps)

    # Convert dataclass lists to dicts for Jinja2/JSON serialization
    accesses_dicts = [
        {"satellite": a.satellite, "start": a.start, "end": a.end, "duration_s": a.duration_s} for a in accesses
    ]
    gaps_dicts = [{"start": g.start, "end": g.end, "duration_s": g.duration_s} for g in gaps]

    return {
        "metadata": metadata,
        "summary": summary,
        "accesses": accesses_dicts,
        "gaps": gaps_dicts,
        "timeline": timeline,
        "access_csv": access_csv,
        "gap_csv": gap_csv,
        "error": None,
    }
