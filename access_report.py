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

    # Parse timestamps
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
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
    analysis_start=None,
    analysis_end=None,
) -> tuple[list[GapInterval], list]:
    """Return system-level gaps and sorted unique timestamps.

    The CSV only contains rows for visible satellites, so timestamps where
    *no* row exists represent global gaps.  We detect gaps by finding
    consecutive present timestamps separated by more than one nominal step.
    """
    sorted_ts = sorted(df["timestamp"].unique())
    if len(sorted_ts) < 2:
        return [], sorted_ts

    # Detect the nominal step from the most-common inter-timestamp delta
    deltas = pd.Series(sorted_ts).diff().dropna()
    if deltas.empty:
        return [], sorted_ts

    step = deltas.mode().iloc[0]
    step_s = step.total_seconds()

    # Gaps: include the configured leading/trailing window edges as well as
    # consecutive present timestamps separated by more than one step.
    gaps: list[GapInterval] = []
    analysis_start = _parse_timestamp(analysis_start)
    analysis_end = _parse_timestamp(analysis_end)
    if analysis_start is not None and analysis_start < sorted_ts[0]:
        gaps.append(
            GapInterval(
                start=str(analysis_start),
                end=str(sorted_ts[0]),
                duration_s=(sorted_ts[0] - analysis_start).total_seconds(),
            )
        )

    for i in range(1, len(sorted_ts)):
        delta_s = (sorted_ts[i] - sorted_ts[i - 1]).total_seconds()
        if delta_s > step_s * 1.5:  # Allow 50% tolerance for step jitter
            # Gap spans from the last present timestamp to the next
            gap_start = sorted_ts[i - 1]
            gap_end = sorted_ts[i]
            gaps.append(
                GapInterval(
                    start=str(gap_start),
                    end=str(gap_end),
                    duration_s=delta_s,
                )
            )

    if analysis_end is not None and analysis_end > sorted_ts[-1]:
        gaps.append(
            GapInterval(
                start=str(sorted_ts[-1]),
                end=str(analysis_end),
                duration_s=(analysis_end - sorted_ts[-1]).total_seconds(),
            )
        )

    return gaps, sorted_ts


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

    # Coverage time
    total_gap_time = sum(gap_durations)
    covered_time = T - total_gap_time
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
    analysis_start=None,
    analysis_end=None,
) -> dict:
    """Build timeline visualization data (Gantt chart + simultaneous count).

    Args:
        df: DataFrame from :func:`parse_point_analysis_csv`.
        gaps: System-level gap intervals.  When provided, zero-count
            entries are injected into ``sim_count`` so the line chart
            drops to zero during coverage gaps.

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
    t_start = _parse_timestamp(analysis_start) or sorted_ts[0]
    t_end = _parse_timestamp(analysis_end) or sorted_ts[-1]
    if t_start > sorted_ts[0] or t_end < sorted_ts[-1]:
        t_start = sorted_ts[0]
        t_end = sorted_ts[-1]
    total_s = max((t_end - t_start).total_seconds(), 1e-9)

    # Per-satellite access bars
    accesses = compute_access_intervals(df)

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


def compute_and_write_csvs(csv_path: Path, output_dir: Path) -> None:
    """Parse point_analysis.csv and write access/gap interval CSVs.

    Args:
        csv_path: Path to point_analysis.csv.
        output_dir: Directory to write access_intervals.csv and gap_intervals.csv.
    """
    try:
        df = parse_point_analysis_csv(csv_path)
        if df.empty:
            return

        accesses = compute_access_intervals(df)
        gaps, _ = _compute_system_gaps_from_timestamps(df)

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


def _load_config_metadata(csv_path: Path, base_dir: Path) -> dict:
    """Load simulation metadata from config JSON files.

    Search order:
    1. ``config.json`` in the same directory as the CSV (saved project)
    2. ``LastRunConfig.json`` at ``base_dir`` (fresh run)
    3. Fallback: empty dict

    Args:
        csv_path: Path to point_analysis.csv.
        base_dir: Application base directory.

    Returns:
        Config dict (or empty dict if unavailable).
    """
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
        meta["analysis_start"] = syn.get("epoch")
    elif const_mode == "live":
        live = const.get("live", {})
        meta["const_description"] = (
            f"Live constellation (cat {live.get('constellation', '?')}), max {live.get('max_sats', '?')} sats"
        )
        analysis = config.get("analysis", {}).get("point", {})
        meta["duration_h"] = analysis.get("recording_duration_h")
        meta["step_s"] = live.get("polling_interval_s")
        meta["analysis_start"] = live.get("scenario_epoch") or live.get("epoch")
    else:
        meta["const_description"] = f"Constellation mode: {const_mode}"
        meta["duration_h"] = None
        meta["step_s"] = None
        meta["analysis_start"] = None

    meta["analysis_start"] = _parse_timestamp(meta.get("analysis_start"))
    try:
        duration_s = float(meta.get("duration_h")) * 3600.0
    except (TypeError, ValueError):
        duration_s = None
    if meta["analysis_start"] is not None and duration_s is not None and duration_s > 0:
        meta["analysis_end"] = meta["analysis_start"] + pd.Timedelta(seconds=duration_s)
        meta["analysis_duration_s"] = duration_s
    else:
        meta["analysis_end"] = None
        meta["analysis_duration_s"] = None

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


def _parse_timestamp(value):
    """Return a UTC timestamp for a configured value, or None if unavailable."""
    if value in (None, ""):
        return None
    try:
        timestamp = pd.Timestamp(value)
        if timestamp.tzinfo is None:
            timestamp = timestamp.tz_localize("UTC")
        else:
            timestamp = timestamp.tz_convert("UTC")
        return timestamp
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Main report builder
# ---------------------------------------------------------------------------


def build_report_context(csv_path: Path, base_dir: Path) -> dict:
    """Build the full report context for the access_report.html template.

    Args:
        csv_path: Path to point_analysis.csv.
        base_dir: Application base directory (for LastRunConfig.json fallback).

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

    sorted_ts = sorted(df["timestamp"].unique())
    if len(sorted_ts) < 2:
        return {"error": "Insufficient data for access analysis (need \u22652 timesteps)."}

    # Load metadata
    config = _load_config_metadata(csv_path, base_dir)
    metadata = _extract_metadata_from_config(config, df)
    analysis_start = metadata.get("analysis_start")
    analysis_end = metadata.get("analysis_end")
    total_duration_s = metadata.get("analysis_duration_s") or (sorted_ts[-1] - sorted_ts[0]).total_seconds()

    # Compute intervals
    accesses = compute_access_intervals(df, sampling_step_s=metadata.get("step_s"))
    gaps, _ = _compute_system_gaps_from_timestamps(
        df,
        analysis_start=analysis_start,
        analysis_end=analysis_end,
    )

    # Summary statistics
    summary = compute_summary_statistics(accesses, gaps, total_duration_s)

    # Max simultaneous satellites
    vis_counts = df.groupby("timestamp")["sat_id"].nunique()
    summary["max_simultaneous"] = int(vis_counts.max()) if not vis_counts.empty else 0

    # Timeline data
    timeline = build_timeline_data(
        df,
        gaps=gaps,
        analysis_start=analysis_start,
        analysis_end=analysis_end,
    )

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
