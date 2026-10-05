"""Time Series Plot data helpers for NetSim Astra."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from access_report import _load_config_metadata, parse_point_analysis_csv


def build_time_series_context(
    csv_path: Path,
    base_dir: Path,
    *,
    sources: list[Path] | None = None,
    expected_run_id: str | None = None,
) -> dict:
    """Build template data for the Time Series Plot page.

    ``sources`` and ``expected_run_id`` are forwarded to the config loader;
    the routes pass the run's own sources and id, so the PFD limits never
    come from a shared LastRunConfig or from another run's sidecar.
    """
    csv_path = Path(csv_path)
    base_dir = Path(base_dir)

    try:
        df = parse_point_analysis_csv(csv_path)
    except Exception as exc:
        return {"error": f"Failed to read point_analysis.csv: {exc}"}

    if df.empty:
        return {"error": "No satellites were visible during the simulation."}

    # Before ranking: a sidecar's binding describes every row of the CSV.
    config = _load_config_metadata(csv_path, base_dir, sources=sources, expected_run_id=expected_run_id, df=df)
    df = _rank_one_rows(df)
    return {
        "received_power_series": build_metric_time_series_data(
            df,
            column="received_power_dbm",
            title="Received Power Time Series",
            y_label="dBm",
            unavailable_message="Received power data is not available for this run.",
        ),
        "cn_series": build_cn_time_series_data(df),
        "pfd_analysis": build_pfd_analysis_data(df, config),
        "error": None,
    }


def build_metric_time_series_data(
    df: pd.DataFrame,
    *,
    column: str,
    title: str,
    y_label: str,
    unavailable_message: str,
) -> dict:
    """Build one metric time-series from point-analysis rows."""
    if df.empty or column not in df.columns:
        return _empty_metric_series(title, y_label, unavailable_message)

    work = _rank_one_rows(df)
    work[column] = pd.to_numeric(work[column], errors="coerce")
    work = work[work[column].notna()].copy()
    if work.empty:
        return _empty_metric_series(title, y_label, unavailable_message)

    sorted_ts = sorted(work["timestamp"].unique())
    t_start = sorted_ts[0]
    t_end = sorted_ts[-1]
    total_s = max((t_end - t_start).total_seconds(), 1e-9)

    points = []
    for _, row in work.sort_values(["timestamp", "sat_id"]).iterrows():
        ts = row["timestamp"]
        points.append(
            {
                "time_frac": (ts - t_start).total_seconds() / total_s,
                "time_iso": str(ts),
                "sat": str(row.get("sat_id", "")),
                "value": _num_or_none(row.get(column)),
            }
        )

    return {
        "available": True,
        "message": "",
        "title": title,
        "y_label": y_label,
        "points": points,
    }


def build_cn_time_series_data(df: pd.DataFrame) -> dict:
    """Build C/N time-series data, falling back to C/N0 when C/N is absent."""
    if "cn_db" in df.columns and pd.to_numeric(df["cn_db"], errors="coerce").notna().any():
        return build_metric_time_series_data(
            df,
            column="cn_db",
            title="C/N Time Series",
            y_label="dB",
            unavailable_message="C/N data is not available for this run.",
        )

    if "cn0_db_hz" in df.columns and pd.to_numeric(df["cn0_db_hz"], errors="coerce").notna().any():
        series = build_metric_time_series_data(
            df,
            column="cn0_db_hz",
            title="C/N0 Time Series",
            y_label="dB-Hz",
            unavailable_message="C/N data is not available for this run.",
        )
        if series["available"]:
            series["message"] = "C/N was not available, so C/N0 is shown."
        return series

    return _empty_metric_series("C/N Time Series", "dB", "C/N data is not available for this run.")


def _empty_metric_series(title: str, y_label: str, message: str) -> dict:
    return {
        "available": False,
        "message": message,
        "title": title,
        "y_label": y_label,
        "points": [],
    }


def build_pfd_analysis_data(df: pd.DataFrame, config: dict | None = None) -> dict:
    """Build PFD time-series and mask-overlay data."""
    if df.empty or "pfd_dbw_m2" not in df.columns:
        return _empty_pfd_analysis()

    work = _rank_one_rows(df)
    numeric_cols = [
        "pfd_dbw_m2",
        "pfd_ref_dbw_m2",
        "pfd_limit_dbw_m2",
        "pfd_margin_db",
        "elevation_deg",
    ]
    for col in numeric_cols:
        if col in work.columns:
            work[col] = pd.to_numeric(work[col], errors="coerce")

    work = work[work["pfd_dbw_m2"].notna()].copy()
    if work.empty:
        return _empty_pfd_analysis()

    sorted_ts = sorted(work["timestamp"].unique())
    t_start = sorted_ts[0]
    t_end = sorted_ts[-1]
    total_s = max((t_end - t_start).total_seconds(), 1e-9)
    has_limit = bool("pfd_limit_dbw_m2" in work.columns and work["pfd_limit_dbw_m2"].notna().any())

    time_series = []
    for _, row in work.sort_values(["timestamp", "sat_id"]).iterrows():
        ts = row["timestamp"]
        pfd_margin = row.get("pfd_margin_db")
        time_series.append(
            {
                "time_frac": (ts - t_start).total_seconds() / total_s,
                "time_iso": str(ts),
                "sat": str(row.get("sat_id", "")),
                "pfd": _num_or_none(row.get("pfd_dbw_m2")),
                "pfd_ref": _num_or_none(row.get("pfd_ref_dbw_m2")),
                "limit": _num_or_none(row.get("pfd_limit_dbw_m2")),
                "margin": _num_or_none(pfd_margin),
                "exceeded": bool(pd.notna(pfd_margin) and float(pfd_margin) < 0),
            }
        )

    mask_points = []
    if "elevation_deg" in work.columns:
        for _, row in work[work["elevation_deg"].notna()].iterrows():
            pfd_ref = row.get("pfd_ref_dbw_m2")
            if pd.isna(pfd_ref):
                pfd_ref = row.get("pfd_dbw_m2")
            pfd_margin = row.get("pfd_margin_db")
            mask_points.append(
                {
                    "elevation": _num_or_none(row.get("elevation_deg")),
                    "pfd_ref": _num_or_none(pfd_ref),
                    "pfd": _num_or_none(row.get("pfd_dbw_m2")),
                    "limit": _num_or_none(row.get("pfd_limit_dbw_m2")),
                    "margin": _num_or_none(pfd_margin),
                    "sat": str(row.get("sat_id", "")),
                    "time_iso": str(row.get("timestamp")),
                    "exceeded": bool(pd.notna(pfd_margin) and float(pfd_margin) < 0),
                }
            )

    l0, l25, shape = _pfd_limit_values(work, config or {})
    limit_line = []
    if l0 is not None and l25 is not None:
        for deg in range(0, 91):
            limit_line.append({"elevation": deg, "limit": _pfd_limit_at_angle(deg, l0, l25, shape)})

    return {
        "available": True,
        "message": "" if has_limit else "No PFD limit band was selected, so limit and margin are not shown.",
        "time_series": time_series,
        "mask_points": mask_points,
        "limit_line": limit_line,
        "has_limit": has_limit,
    }


def _empty_pfd_analysis() -> dict:
    return {
        "available": False,
        "message": "PFD data is not available for this run.",
        "time_series": [],
        "mask_points": [],
        "limit_line": [],
        "has_limit": False,
    }


def _rank_one_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Keep the best satellite row per timestamp when rank data is present."""
    if df.empty or "rank" not in df.columns:
        return df.copy()

    work = df.copy()
    rank = pd.to_numeric(work["rank"], errors="coerce")
    work = work[rank == 1].copy()
    return work


def _num_or_none(value) -> float | None:
    if pd.isna(value):
        return None
    return float(value)


def _pfd_limit_values(df: pd.DataFrame, config: dict) -> tuple[float | None, float | None, str | None]:
    rf = config.get("rf", {}) if isinstance(config, dict) else {}
    band = None
    if "pfd_limit_band" in df.columns:
        bands = [b for b in df["pfd_limit_band"].dropna().unique().tolist() if b and b != "none"]
        if bands:
            band = str(bands[0])
    band = band or rf.get("pfd_limit_band")

    presets = {
        "S-2500-2690-FSS": (-136.0, -125.0),
        "C-3400-4200-GSO": (-152.0, -142.0),
        "C-4500-4800-FSS": (-152.0, -142.0),
        "C-5150-5216-FSS": (-164.0, -164.0),
        "C-6700-6825-FSS": (-137.0, -127.0),
        "C-6825-7075-FSS": (-154.0, -144.0),
        "X-7250-7900-FSS": (-152.0, -142.0),
        "Ku-10700-11700-GSO": (-150.0, -140.0),
        "Ku-10700-11700-NGSO-normal": (-126.0, -116.0),
        "Ka-17700-19300-GSO-or-old-NGSO": (-115.0, -105.0),
        "Ka-19300-19700-FSS": (-115.0, -105.0),
        "Ka-27500-27501-FSS": (-115.0, -105.0),
        "Q-37500-40000-NGSO": (-120.0, -105.0),
        "Q-37500-40000-GSO": (-127.0, -105.0),
        "Q-40000-40500-FSS": (-115.0, -105.0),
        "Q-40500-42000-NGSO": (-115.0, -105.0),
        "Q-40500-42000-GSO": (-120.0, -105.0),
        "Q-42000-42500-NGSO": (-120.0, -105.0),
        "Q-42000-42500-GSO": (-127.0, -105.0),
    }
    if band in presets:
        shapes = {
            "Q-37500-40000-GSO": "q_gso_127",
            "Q-40500-42000-GSO": "q_gso_120",
            "Q-42000-42500-GSO": "q_gso_127",
        }
        l0, l25 = presets[band]
        return l0, l25, shapes.get(band)

    l0 = rf.get("pfd_l0_dbw_m2")
    l25 = rf.get("pfd_l25_dbw_m2")
    try:
        return (
            float(l0) if l0 is not None else None,
            float(l25) if l25 is not None else None,
            None,
        )
    except (TypeError, ValueError):
        return None, None, None


def _pfd_limit_at_angle(
    elevation_deg: float,
    l0: float,
    l25: float,
    shape: str | None = None,
) -> float:
    d = min(max(float(elevation_deg), 0.0), 90.0)
    if shape == "q_gso_127":
        if d <= 5.0:
            return -127.0
        if d <= 20.0:
            return -127.0 + (4.0 / 3.0) * (d - 5.0)
        if d <= 25.0:
            return -107.0 + 0.4 * (d - 20.0)
        return -105.0
    if shape == "q_gso_120":
        if d <= 5.0:
            return -120.0
        if d <= 15.0:
            return -120.0 + (d - 5.0)
        if d <= 25.0:
            return -110.0 + 0.5 * (d - 15.0)
        return -105.0
    if elevation_deg <= 5.0:
        return float(l0)
    if elevation_deg >= 25.0:
        return float(l25)
    return float(l0 + ((l25 - l0) / 20.0) * (elevation_deg - 5.0))
