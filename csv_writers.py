"""
Pure-I/O CSV writers for NetSim Astra output files.

These functions have **no Flask dependencies**. They can be imported without
triggering Flask app creation, making them usable from CLI tools, tests, and
other non-web contexts.

Extracted from satellite_planner.py.
"""

from __future__ import annotations

import csv
import json
import math
import os
from pathlib import Path

from astra_shared.earth_fixed_time import normalize_simulation_time

EXPORT_MANIFEST_SCHEMA_VERSION = 1
_CLUTTER_UNSET = object()

# Engine sat_id for a coverage point that no satellite sees above the elevation mask.
NO_VISIBLE_SAT_ID = "NO_VISIBLE_SAT"


def export_manifest_path(csv_path: Path) -> Path:
    """Return the Phase 4 sidecar path for an exported CSV."""
    return Path(csv_path).with_suffix(".meta.json")


def write_export_manifest(csv_path: Path, clutter: dict | None) -> Path | None:
    """Atomically replace or remove the sidecar for one CSV export."""
    manifest_path = export_manifest_path(csv_path)
    if clutter is None:
        manifest_path.unlink(missing_ok=True)
        return None

    payload = {
        "export_schema_version": EXPORT_MANIFEST_SCHEMA_VERSION,
        "clutter": clutter,
    }
    tmp_path = manifest_path.with_suffix(manifest_path.suffix + ".tmp")
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(str(tmp_path), str(manifest_path))
    return manifest_path


# KD-ORB-2: the analysis window a point_analysis.csv was sampled over. The CSV
# holds only rows where a satellite was visible, so its own first/last row
# cannot say when the run started or ended; this sidecar records what the
# server actually asked the engine for. It is a sibling of the clutter manifest
# rather than a field inside it, because write_export_manifest(csv, None)
# deletes the manifest and the two have independent lifetimes.
RUN_WINDOW_SCHEMA_VERSION = 1


def run_window_path(csv_path: Path) -> Path:
    """Return the run-window sidecar path for a point-analysis CSV."""
    return Path(csv_path).with_suffix(".run.json")


def write_run_window(csv_path: Path, window: dict | None) -> Path | None:
    """Atomically replace or remove the run-window sidecar for one CSV."""
    sidecar = run_window_path(csv_path)
    if window is None:
        sidecar.unlink(missing_ok=True)
        return None

    payload = {"schema_version": RUN_WINDOW_SCHEMA_VERSION, **window}
    tmp_path = sidecar.with_suffix(sidecar.suffix + ".tmp")
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    with tmp_path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(str(tmp_path), str(sidecar))
    return sidecar

# Single source of truth for footprint CSV column headers.
FOOTPRINT_CSV_COLUMNS = [
    "timestamp",
    "sat_id",
    "sat_name",
    "sat_lat",
    "sat_lon",
    "sat_alt_km",
    "nadir_lat",
    "nadir_lon",
    "footprint_area_km2",
    "nadir_rx_power_dbm",
    "rx_power_threshold_dbm",
]

# Appended after every optional group, so adding it never shifts an existing
# column: a reader indexing C/N by position keeps working. Rows for satellites
# below the threshold are kept with has_footprint=false and area 0, so a run
# where nothing reaches the threshold is visibly that, not an empty file.
FOOTPRINT_STATUS_COLUMNS = ["has_footprint"]

FOOTPRINT_CN_COLUMNS = [
    "cn0_db_hz",
    "cn_db",
    "g_over_t_db_per_k",
]

DIGITAL_LINK_COLUMNS = [
    "modulation",
    "eb_n0_db",
    "ber",
    "ber_coded",
    "symbol_rate_baud",
]

MCS_RESULT_COLUMNS = ["mcs_index", "peak_data_rate_bps"]

# GEO multi-beam runs write coverage_grid.csv with these six columns after the
# antenna-frame block and before the Automatic MCS pair (spec of 20 Nov 2026, D3).
MULTIBEAM_COVERAGE_COLUMNS = [
    "serving_beam",
    "serving_freq_group",
    "i_dbm",
    "n_dbm",
    "cinr_db",
    "serving_beam_pfd_dbw_m2",
]
# The multi-beam engine marks a point it does not evaluate with -999 dBm and
# treats c_dbm > -900 as valid (radio engine multibeam_cinr.py). A received power
# at or below this value is a masked point (spec D16).
MULTIBEAM_MASK_RX_DBM = -900.0
NO_VISIBLE_SATELLITE = "no_visible_satellite"
NO_FINITE_LINK = "no_finite_link"
_ATM_KEYS = ("atm_total_db", "atm_rain_db", "atm_gas_db", "atm_cloud_db", "atm_scint_db")

COVERAGE_PFD_COLUMNS = [
    "pfd_limit_band",
    "pfd_ref_bw_hz",
    "serving_sat_pfd_dbw_m2",
    "pfd_atm_dbw_m2",
    "pfd_ref_dbw_m2",
    "pfd_limit_dbw_m2",
    "pfd_margin_db",
]

ANTENNA_FRAME_COLUMNS = ["antenna_psi_deg", "antenna_phi_deg"]


# Excel/Sheets treat a cell starting with one of these as a formula, not text.
# polygon_name/polygon_id are user/import-controlled and land directly in a
# CSV column, so neutralize them here (defense in depth — this runs
# regardless of whatever validation happened upstream in
# polygon_geometry.validate_polygon_name / sanitize_imported_polygon_name).
#
# N15: OWASP's CSV-injection guidance also lists a leading TAB (0x09) and CR
# (0x0D) alongside = + - @ -- both missing here originally. This guard is the
# LAST line of defense for these two specifically: polygon_geometry's own
# _CONTROL_CHAR_RE (validate_polygon_name / is_safe_polygon_filename_component)
# deliberately allows TAB/LF/CR through upstream (they're not filesystem- or
# display-unsafe the way other control characters are), so nothing before
# this point would ever catch a leading TAB/CR either.
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_field(value: str) -> str:
    text = str(value) if value is not None else ""
    if text.startswith(_CSV_FORMULA_PREFIXES):
        return "'" + text
    return text


# User-supplied text columns in engine Point/RF-log rows (earth-fixed target
# labels and ids). Numeric cells are never touched: a legitimate "-12.34"
# must stay a number.
_POINT_CSV_TEXT_COLUMNS = frozenset(
    {
        "sat_id",
        "sat_name",
        "serving_target_id",
        "serving_target",
        "previous_serving_target_id",
        "previous_serving_target",
    }
)


def sanitize_point_csv_rows(columns, rows) -> list:
    """Return engine Point/RF-log rows with user-text columns formula-escaped."""
    indexes = [i for i, name in enumerate(columns or []) if name in _POINT_CSV_TEXT_COLUMNS]
    if not indexes:
        return list(rows or [])
    sanitized = []
    for row in rows or []:
        row = list(row)
        for i in indexes:
            if i < len(row) and isinstance(row[i], str):
                row[i] = _sanitize_csv_field(row[i])
        sanitized.append(row)
    return sanitized


def _fmt_or_default(value, default, fmt: str) -> str:
    """Format `value` (falling back to `default` when it's None), same
    contract as the f"{pt.get(key, default):.2f}" pattern this replaces —
    N6: that pattern's fallback only ever applied when the key was MISSING;
    an explicit None (pt.get(key, default) returns None straight through
    when the key IS present but set to None) raised a TypeError out of the
    f-string's :.2f formatting instead. Not currently reachable (every real
    caller sets these numeric fields to an actual number or a sentinel like
    -999, never None), but latent, and the adjacent cn0_db_hz/cn_db/
    g_over_t_db_per_k columns already guard the identical case — this aligns
    the rest of the row with that same protection instead of leaving it as
    the odd one out.

    Also falls back to `default` for NaN/Infinity — format(float('nan'), fmt)
    doesn't raise, it silently writes the literal string "nan"/"inf" into the
    CSV cell instead of a plausible-looking number. Not currently reachable
    from any known call site (same caveat as the None case above), but a
    degenerate upstream RF computation could produce one."""
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        value = default
    return format(value, fmt)


def _format_optional_number(value, fmt: str) -> str:
    if value is None or value == "":
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return ""
    if fmt == "d":
        return str(int(number)) if number.is_integer() else ""
    return format(number, fmt)


def _normalized_csv_timestamp(value: str) -> str:
    normalized, error = normalize_simulation_time(value)
    return normalized if not error and normalized is not None else str(value or "")


def _append_digital_link_cells(row: list, data: dict) -> None:
    ber_coded = data.get("ber_coded")
    modulation = data.get("modulation")
    row.extend(
        [
            "" if modulation is None else str(modulation),
            _format_optional_number(data.get("eb_n0_db"), ".3f"),
            _format_optional_number(data.get("ber"), ".6e"),
            _format_optional_number(ber_coded, ".6e"),
            _format_optional_number(data.get("symbol_rate_baud"), ".3f"),
        ]
    )


def _append_mcs_result_cells(row: list, data: dict) -> None:
    row.extend(
        [
            _format_optional_number(data.get("mcs_index"), ".0f"),
            _format_optional_number(data.get("peak_data_rate_bps"), ".1f"),
        ]
    )


def _append_coverage_pfd_cells(row: list, data: dict) -> None:
    band = data.get("pfd_limit_band")
    row.extend(
        [
            "" if band is None else str(band),
            _format_optional_number(data.get("pfd_ref_bw_hz"), ".3f"),
            _format_optional_number(data.get("serving_sat_pfd_dbw_m2"), ".3f"),
            _format_optional_number(data.get("pfd_atm_dbw_m2"), ".3f"),
            _format_optional_number(data.get("pfd_ref_dbw_m2"), ".3f"),
            _format_optional_number(data.get("pfd_limit_dbw_m2"), ".3f"),
            _format_optional_number(data.get("pfd_margin_db"), ".3f"),
        ]
    )


def _footprint_headers(include_cn_columns: bool = False) -> list[str]:
    headers = list(FOOTPRINT_CSV_COLUMNS)
    if include_cn_columns:
        headers.extend(FOOTPRINT_CN_COLUMNS)
    headers.extend(FOOTPRINT_STATUS_COLUMNS)
    return headers


def _append_footprint_cn_cells(row: list, fp: dict) -> None:
    cn0_db_hz = fp.get("cn0_db_hz")
    cn_db = fp.get("cn_db")
    g_over_t = fp.get("g_over_t_db_per_k")
    row.extend(
        [
            f"{cn0_db_hz:.3f}" if cn0_db_hz is not None else "",
            f"{cn_db:.3f}" if cn_db is not None else "",
            f"{g_over_t:.3f}" if g_over_t is not None else "",
        ]
    )


def _coverage_sat_name(pt: dict) -> str:
    """Return the sanitized globe label of a Coverage row's serving satellite.

    The radio engine sends ``sat_name`` with every grid point: the name the UI
    gave the satellite, or its id when it has none, which is also what the
    globe draws (``sat.name || sat.id``). A row with no serving satellite
    (``NO_VISIBLE_SAT``) has an empty name. A point without ``sat_name`` (an
    older engine) falls back to its id, as the globe does.
    """
    sat_id = pt.get("sat_id")
    if sat_id is None or str(sat_id).strip() in ("", NO_VISIBLE_SAT_ID):
        return ""
    name = pt.get("sat_name")
    if name is None or str(name).strip() == "":
        name = sat_id
    return _sanitize_csv_field(name)


def _real_number(value) -> float | None:
    """The value as a float when it is a finite int or float (not a bool), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:  # an int too large for a float, e.g. 10**400
        return None
    return number if math.isfinite(number) else None


def _beam_number(value, fmt: str) -> str:
    """A beam cell from a real number only: a bool, text, None or a non-finite
    value gives an empty cell (review C-5). fmt "d" writes an integer value as
    integer text and anything else as an empty cell."""
    number = _real_number(value)
    if number is None:
        return ""
    if fmt == "d":
        return str(int(number)) if number.is_integer() else ""
    return format(number, fmt)


def _multibeam_masked(pt: dict) -> bool:
    """True when a multi-beam engine point is masked: its received power is a real
    number at or below MULTIBEAM_MASK_RX_DBM (spec D16). A real rx_dbm wins over
    rx; an rx_dbm that is not a real number counts as absent, so rx decides
    (review C-9)."""
    number = _real_number(pt.get("rx_dbm"))
    if number is None:
        number = _real_number(pt.get("rx"))
    return number is not None and number <= MULTIBEAM_MASK_RX_DBM


def _multibeam_cells(pt: dict, no_serving: bool) -> list[str]:
    """The six beam cells of a coverage_grid.csv row of a GEO multi-beam run."""
    # The noise power is a real value far above the mask (about -87 dBm); a bool,
    # text or a placeholder at or below MULTIBEAM_MASK_RX_DBM is an empty cell (C-5).
    noise = _real_number(pt.get("n_dbm"))
    n_dbm = f"{noise:.2f}" if noise is not None and noise > MULTIBEAM_MASK_RX_DBM else ""
    if no_serving:
        # A row without a serving satellite keeps only the noise power (P-22).
        return ["", "", "", n_dbm, "", ""]
    i_dbm = _real_number(pt.get("i_dbm"))
    beam = pt.get("serving_beam")
    return [
        "" if beam is None else _sanitize_csv_field(str(beam)),
        _beam_number(pt.get("serving_freq_group"), "d"),
        # The engine writes -999 dBm when no beam shares the frequency group:
        # an empty cell, not a placeholder (spec D5).
        f"{i_dbm:.2f}" if i_dbm is not None and i_dbm > MULTIBEAM_MASK_RX_DBM else "",
        n_dbm,
        _beam_number(pt.get("cinr_db"), ".2f"),
        _format_optional_number(pt.get("serving_beam_pfd_dbw_m2"), ".3f"),
    ]


def build_multibeam_coverage_points(
    grid: list[dict],
    *,
    sat_id: str,
    sat_name: str,
    sat: dict,
    min_el_deg: float,
    additional_losses_db: float,
    polarization_loss_db: float,
) -> list[dict]:
    """Turn multi-beam engine points into coverage_grid.csv writer points.

    Returns a new list of new dicts; the engine points are not changed. Every copy
    gets the two loss values. An rx_dbm that is not a real number is dropped from
    the copy, so the mask and the received-power cell both take rx (review C-9,
    B-2); an rx that is not a real number becomes None, so the writer leaves its
    cell empty (P-6). A served copy gets
    the satellite's id, name and position, and 0.0 for each atmospheric key the
    point does not carry (P-4). A masked copy gets sat_id NO_VISIBLE_SAT and a
    no_coverage_reason: no_finite_link when the engine's elevation is a finite
    number at or above min_el_deg, else no_visible_satellite (P-18). The builder
    never sets doppler_hz and raises nothing for the content of a point.
    """
    points = []
    for point in grid:
        row = dict(point)
        masked = _multibeam_masked(point)
        if masked:
            elevation = _real_number(point.get("elevation_deg"))
            reason = NO_FINITE_LINK if elevation is not None and elevation >= min_el_deg else NO_VISIBLE_SATELLITE
        row["additional_losses_db"] = float(additional_losses_db)
        row["polarization_loss_db"] = float(polarization_loss_db)
        # A non-real rx_dbm counts as absent (C-9): drop it from the copy, so the
        # received-power cell takes rx as the mask does (B-2).
        if "rx_dbm" in row and _real_number(row["rx_dbm"]) is None:
            del row["rx_dbm"]
        if "rx" in row and _real_number(row["rx"]) is None:
            row["rx"] = None
        if masked:
            row["sat_id"] = NO_VISIBLE_SAT_ID
            row["no_coverage_reason"] = reason
        else:
            row["sat_id"] = sat_id
            row["sat_name"] = sat_name
            row["sat_lat"] = sat.get("lat")
            row["sat_lon"] = sat.get("lon")
            row["sat_alt"] = sat.get("alt_km")
            for key in _ATM_KEYS:
                row.setdefault(key, 0.0)
        points.append(row)
    return points


def write_coverage_grid_csv(
    timesteps: list[dict] | dict,
    out_path: Path,
    append: bool = False,
    include_doppler: bool = True,
    output_dir: Path | None = None,
    clutter: dict | None | object = _CLUTTER_UNSET,
    include_multibeam: bool = False,
) -> None:
    """
    Write coverage grid data to CSV in RF log format (temporal format).

    Each grid point contains its own satellite info (sat_id, sat_name, sat_lat,
    sat_lon, sat_alt) since each point independently selects the best satellite.

    Issue #161: sat_name sits right after sat_id. It is the satellite's globe
    label (equal to sat_id for Walker, the TLE name for Live, the GEO name, or
    FIXED_SAT) and is empty when no satellite serves the point. sat_id is
    unchanged and stays the key that links this file to the others.

    Polygon-Based Coverage Prediction: each grid point dict may carry
    "polygon_id", "polygon_name", and "effective_granularity_km" (set by the
    multi-polygon computation loop when area_of_interest_mode == "polygon").
    These are written out as their own columns, empty for non-polygon
    (country/state/custom-area) runs. Per veeresh's clarification, this is
    deliberately a column addition to the single existing CSV rather than a
    per-polygon file/writer.

    N2 (2026-08-28, revised 2026-11 for Issues #161 and #143): column
    positions are not fixed. Two columns sit mid-row on purpose: sat_name
    right after sat_id (Issue #161) and no_coverage_reason right before
    fspl_db (Issue #143); each moves every later column one place. Other new
    columns, such as polygon_id/polygon_name/effective_granularity_km, are
    appended after the RF/PFD/digital-link columns, and the Automatic MCS
    pair stays last. Read this CSV by header name, not by column index.

    V3-02 (2026-08-28): effective_granularity_km is the step_km this point's
    polygon was ACTUALLY sampled at, which can differ from the polygon's
    requested granularity_km after budget-coarsening/min-points-refinement
    (see _build_polygon_regions()) — without it, a saved CSV had no record
    of the spacing that actually produced its own data.

    Args:
        timesteps: List of timestep dicts, each containing:
            - time_iso: ISO 8601 timestamp string
            - grid: List of grid point dicts from build_coverage_grid()
        out_path: Output CSV file path
        append: If True, append to existing file (skip header if file exists)
        include_doppler: If True, include doppler_hz column (synthetic mode).
                         If False, exclude it (live mode has no velocity data).
        output_dir: If provided, write to this directory instead of out_path's directory.
        clutter: Run-scoped clutter envelope for the sidecar manifest. Append
                 calls must provide it so an older sidecar cannot be removed.
        include_multibeam: GEO multi-beam run (spec of 20 Nov 2026). Adds the six
                 MULTIBEAM_COVERAGE_COLUMNS after the antenna-frame block and
                 before the Automatic MCS pair, also for an empty grid, and
                 writes pfd_dbw_m2 as serving_sat_pfd_dbw_m2 when a point has
                 only the former. Build the points with
                 build_multibeam_coverage_points().
    """
    if isinstance(timesteps, dict):
        result = timesteps
        points = result.get("points")
        if points is None and isinstance(result.get("coverage"), dict):
            points = result["coverage"].get("grid_points", [])
        points = points or []
        if result.get("coverage_times"):
            grouped = {str(value): [] for value in sorted(set(result["coverage_times"]))}
            for point in points:
                timestamp = point.get("time")
                if timestamp is None or str(timestamp) not in grouped:
                    # Every merged sample must belong to exactly one declared
                    # canonical time; a stray time is a data error, not a silent
                    # drop (same rule as the batch CLI writer).
                    raise ValueError(f"merged coverage point time {timestamp!r} is not in coverage_times")
                grouped[str(timestamp)].append(point)
            timesteps = [
                {"time_iso": timestamp, "coverage_time": timestamp, "grid": grouped[timestamp]}
                for timestamp in grouped
            ]
        else:
            timestamp = result.get("coverage_time", "")
            timesteps = [{"time_iso": timestamp, "coverage_time": timestamp, "grid": points}]
    if not timesteps:
        return

    earth_fixed = any(
        point.get("pointing_mode") == "earth_fixed"
        for timestep in timesteps
        for point in timestep.get("grid", [])
    )
    headers = [
        "timestamp",
        "sat_id",
        # Issue #161: the globe label of the serving satellite, right after its
        # id. sat_id stays the key between files; sat_name is for reading.
        "sat_name",
        "grid_lat",
        "grid_lon",
        "sat_lat",
        "sat_lon",
        "sat_alt_km",
        "distance_km",
        "elevation_deg",
        "azimuth_deg",
        "off_axis_deg",
        "no_coverage_reason",
        "fspl_db",
        "pattern_db",
        "clutter_db",
        "clutter_class",
        "atm_total_db",
        "atm_rain_db",
        "atm_gas_db",
        "atm_cloud_db",
        "atm_scint_db",
        "additional_losses_db",
        "polarization_loss_db",
        "received_power_dbm",
        "cn0_db_hz",
        "cn_db",
        "g_over_t_db_per_k",
    ]
    # no_coverage_reason is shared by both pointing modes; the Earth-fixed block goes
    # directly before it, so the Earth-fixed column order is unchanged (issue #143).
    # The rows insert their Earth-fixed cells at this same index, so a column added
    # before no_coverage_reason (such as sat_name) keeps the header and rows aligned.
    earth_fixed_insert_at = headers.index("no_coverage_reason")
    if earth_fixed:
        headers[earth_fixed_insert_at:earth_fixed_insert_at] = [
            "assignment_index", "pointing_mode", "serving_target_id", "serving_target",
            "serving_target_index", "target_lat", "target_lon", "target_alt_km",
            "steering_deg", "target_elevation_deg", "in_for", "serving_satellite_present",
            "serving_beam_idle",
        ]
    if include_doppler:
        headers.append("doppler_hz")
    headers.extend(DIGITAL_LINK_COLUMNS)
    headers.extend(COVERAGE_PFD_COLUMNS)
    # N2: appended after the RF/PFD/digital-link columns, as new columns are
    # unless the docstring above names a mid-row position (sat_name,
    # no_coverage_reason). Readers use header names, not indices.
    # V3-02: effective_granularity_km is the step_km actually used to sample
    # this point — can differ from the polygon's requested granularity_km
    # after budget-coarsening/min-points-refinement. Appended alongside
    # polygon_id/polygon_name under the same rule (N2).
    headers.extend(["polygon_id", "polygon_name", "effective_granularity_km"])

    # The radio engine adds these fields only for phased-array results. Keep
    # them absent for other antenna models so their CSV schema is unchanged.
    include_antenna_frame = any(
        key in point
        for timestep in timesteps
        for point in timestep.get("grid", [])
        for key in ANTENNA_FRAME_COLUMNS
    )
    if include_antenna_frame:
        headers.extend(ANTENNA_FRAME_COLUMNS)
    if include_multibeam:
        headers.extend(MULTIBEAM_COVERAGE_COLUMNS)
    headers.extend(MCS_RESULT_COLUMNS)

    final_path = Path(out_path)
    if output_dir is not None:
        final_path = Path(output_dir) / Path(out_path).name

    final_path.parent.mkdir(parents=True, exist_ok=True)

    def _write_rows(writer: csv.writer) -> None:
        for ts in timesteps:
            # Earth-fixed producers normalize coverage_time before handing
            # timesteps to this pure-I/O writer, matching Point CSV output.
            time_iso = _normalized_csv_timestamp(ts.get("coverage_time") or ts.get("time_iso", ""))
            grid = ts.get("grid", [])

            for pt in grid:
                assignment_index = pt.get("assignment_index")
                # Issue #143: rows with no serving satellite use one format in both
                # pointing modes. Earth-moving rows carry sat_id NO_VISIBLE_SAT and
                # -999/-1/0 placeholders in the JSON; Earth-fixed rows carry
                # serving_satellite_present false. Satellite and link cells are blank,
                # and no_coverage_reason says why (a row without one, such as the empty
                # grid from build_na_grid(), has no visible satellite).
                no_serving = (
                    assignment_index == -1
                    or pt.get("serving_satellite_present") is False
                    or pt.get("sat_id") == NO_VISIBLE_SAT_ID
                )
                no_coverage_reason = (pt.get("no_coverage_reason") or "no_visible_satellite") if no_serving else ""
                if no_serving:
                    sat_id = NO_VISIBLE_SAT_ID if no_coverage_reason == "no_visible_satellite" else ""
                else:
                    # Canonical id only — never the display name (duplicate names must
                    # not replace stable ids), per §7.4 shared Coverage CSV contract.
                    sat_id = _sanitize_csv_field(pt.get("sat_id", ""))

                # Issue #161: empty on every row without a serving satellite.
                sat_name = "" if no_serving else _coverage_sat_name(pt)

                def _link_cell(key, fmt, pt=pt, no_serving=no_serving):
                    return "" if no_serving else _format_optional_number(pt.get(key), fmt)

                rx_dbm = pt.get("rx_dbm") if "rx_dbm" in pt else pt.get("rx")
                cn0_db_hz = None if no_serving else pt.get("cn0_db_hz")
                cn_db = None if no_serving else pt.get("cn_db")
                g_over_t = pt.get("g_over_t_db_per_k")
                lat = pt.get("grid_lat")
                if lat is None:
                    lat = pt.get("lat")
                lon = pt.get("grid_lon")
                if lon is None:
                    lon = pt.get("lon")
                row = [
                    time_iso,
                    sat_id,
                    sat_name,
                    _fmt_or_default(lat, 0, ".6f"),
                    _fmt_or_default(lon, 0, ".6f"),
                    _link_cell("sat_lat", ".6f"),
                    _link_cell("sat_lon", ".6f"),
                    _link_cell("sat_alt", ".2f"),
                    _link_cell("distance_km", ".2f"),
                    _link_cell("elevation_deg", ".2f"),
                    _link_cell("azimuth_deg", ".2f"),
                    _link_cell("off_axis_deg", ".2f"),
                    no_coverage_reason,
                    _link_cell("fspl", ".2f"),
                    _link_cell("pattern_db", ".2f"),
                    _link_cell("clutter", ".2f"),
                    "" if no_serving or pt.get("clutter_class") is None else str(pt["clutter_class"]),
                    _link_cell("atm_total_db", ".2f"),
                    _link_cell("atm_rain_db", ".2f"),
                    _link_cell("atm_gas_db", ".2f"),
                    _link_cell("atm_cloud_db", ".2f"),
                    _link_cell("atm_scint_db", ".2f"),
                    _format_optional_number(pt.get("additional_losses_db"), ".2f"),
                    _format_optional_number(pt.get("polarization_loss_db"), ".2f"),
                    "" if no_serving else _format_optional_number(rx_dbm, ".2f"),
                    f"{cn0_db_hz:.3f}" if cn0_db_hz is not None else "",
                    f"{cn_db:.3f}" if cn_db is not None else "",
                    f"{g_over_t:.3f}" if g_over_t is not None else "",
                ]
                if earth_fixed:
                    row[earth_fixed_insert_at:earth_fixed_insert_at] = [
                        # A row with no serving satellite has no assignment: empty cell, no -1
                        # placeholder (issue #143, spec D19).
                        "" if no_serving else ("" if assignment_index is None else str(assignment_index)),
                        pt.get("pointing_mode", ""),
                        "" if no_serving else _sanitize_csv_field(pt.get("serving_target_id", "")),
                        "" if no_serving else _sanitize_csv_field(pt.get("serving_target", "")),
                        "" if no_serving else _format_optional_number(pt.get("serving_target_index"), "d"),
                        "" if no_serving else _format_optional_number(pt.get("target_lat"), ".6f"),
                        "" if no_serving else _format_optional_number(pt.get("target_lon"), ".6f"),
                        "" if no_serving else _format_optional_number(pt.get("target_alt_km"), ".3f"),
                        "" if no_serving else _format_optional_number(pt.get("steering_deg"), ".3f"),
                        "" if no_serving else _format_optional_number(pt.get("target_elevation_deg"), ".3f"),
                        "" if pt.get("in_field_of_regard") is None else str(bool(pt["in_field_of_regard"])).lower(),
                        "" if pt.get("serving_satellite_present") is None else str(bool(pt["serving_satellite_present"])).lower(),
                        "" if pt.get("serving_beam_idle") is None else str(bool(pt["serving_beam_idle"])).lower(),
                    ]
                if include_doppler:
                    row.append(_link_cell("doppler_hz", ".2f"))
                _append_digital_link_cells(row, pt)
                if include_multibeam and "serving_sat_pfd_dbw_m2" not in pt and "pfd_dbw_m2" in pt:
                    # The multi-beam engine names the serving-satellite PFD pfd_dbw_m2 (P-3).
                    _append_coverage_pfd_cells(row, {**pt, "serving_sat_pfd_dbw_m2": pt["pfd_dbw_m2"]})
                else:
                    _append_coverage_pfd_cells(row, pt)
                # N2/N3: appended after the RF/PFD/digital-link cells (N2 rule
                # in the docstring) and both fields
                # sanitized against spreadsheet-formula injection —
                # polygon_id previously bypassed the guard polygon_name
                # already had, even though it's just as attacker-reachable
                # (e.g. via an imported config.json).
                row.append(_sanitize_csv_field(pt.get("polygon_id", "")))
                row.append(_sanitize_csv_field(pt.get("polygon_name", "")))
                effective_granularity_km = pt.get("effective_granularity_km")
                row.append(f"{effective_granularity_km:.4f}" if effective_granularity_km is not None else "")
                if include_antenna_frame:
                    row.extend(
                        ["", ""]
                        if no_serving
                        else [
                            _fmt_or_default(pt.get("antenna_psi_deg"), 0, ".2f"),
                            _fmt_or_default(pt.get("antenna_phi_deg"), 0, ".2f"),
                        ]
                    )
                if include_multibeam:
                    row.extend(_multibeam_cells(pt, no_serving))
                _append_mcs_result_cells(row, pt)
                writer.writerow(row)

    if append:
        if clutter is _CLUTTER_UNSET:
            raise ValueError("coverage CSV append requires a clutter envelope")
        include_header = not final_path.exists()
        with final_path.open("a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if include_header:
                writer.writerow(headers)
            _write_rows(writer)
        write_export_manifest(final_path, clutter)
        return

    tmp_path = final_path.parent / (final_path.name + ".tmp")
    with tmp_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        _write_rows(writer)
    os.replace(str(tmp_path), str(final_path))
    write_export_manifest(final_path, None if clutter is _CLUTTER_UNSET else clutter)


def write_footprint_csv(
    footprints: list[dict],
    timestamp_iso: str,
    csv_path: Path,
    mode: str = "w",
    output_dir: Path | None = None,
    include_cn_columns: bool = False,
) -> None:
    """
    Write footprint data to CSV file.

    Args:
        footprints: List of footprint dicts from compute_satellite_footprint().
        timestamp_iso: ISO 8601 timestamp string for all rows.
        csv_path: Output CSV file path.
        mode: File open mode ('w' for overwrite, 'a' for append).
        output_dir: If provided, write to this directory instead of csv_path's directory.
    """
    final_path = Path(csv_path)
    if output_dir is not None:
        final_path = Path(output_dir) / Path(csv_path).name

    final_path.parent.mkdir(parents=True, exist_ok=True)

    def _write_rows(writer: csv.writer) -> None:
        for fp in footprints:
            row = [
                timestamp_iso,
                _sanitize_csv_field(fp["sat_id"]),
                _sanitize_csv_field(fp["sat_name"]),
                f"{fp['sat_lat']:.6f}",
                f"{fp['sat_lon']:.6f}",
                f"{fp['sat_alt_km']:.2f}",
                f"{fp['nadir_lat']:.6f}",
                f"{fp['nadir_lon']:.6f}",
                f"{fp['footprint_area_km2']:.0f}",
                f"{fp['nadir_rx_power_dbm']:.2f}",
                f"{fp['rx_power_threshold_dbm']:.1f}",
            ]
            if include_cn_columns:
                _append_footprint_cn_cells(row, fp)
            row.append("true" if fp.get("has_footprint", False) else "false")
            writer.writerow(row)

    if mode == "a":
        include_header = not final_path.exists()
        with final_path.open("a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if include_header:
                writer.writerow(_footprint_headers(include_cn_columns))
            _write_rows(writer)
        return

    tmp_path = final_path.parent / (final_path.name + ".tmp")
    with tmp_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(_footprint_headers(include_cn_columns))
        _write_rows(writer)
    os.replace(str(tmp_path), str(final_path))


def write_multibeam_footprint_csv(
    beam_footprints: list[dict],
    sat_info: dict,
    rx_power_threshold_dbm: float,
    out_path: Path,
    output_dir: Path | None = None,
) -> None:
    """
    Write multibeam footprint summary data to CSV.

    Args:
        beam_footprints: List of per-beam footprint dicts from compute_multibeam_footprints().
        sat_info: Satellite dict with lat, lon, alt_km.
        rx_power_threshold_dbm: Threshold used for boundary computation.
        out_path: Output CSV file path.
    """
    headers = [
        "timestamp",
        "beam_label",
        "freq_group",
        "target_lat",
        "target_lon",
        "sat_lat",
        "sat_lon",
        "sat_alt_km",
        "footprint_area_km2",
        "peak_rx_power_dbm",
        "rx_power_threshold_dbm",
    ]

    sat_lat = sat_info.get("lat", 0.0)
    sat_lon = sat_info.get("lon", 0.0)
    sat_alt = sat_info.get("alt_km", 0.0)

    final_path = Path(out_path)
    if output_dir is not None:
        final_path = Path(output_dir) / Path(out_path).name
    final_path.parent.mkdir(parents=True, exist_ok=True)

    with final_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(headers)

        for bf in beam_footprints:
            writer.writerow(
                [
                    bf.get("timestamp", ""),
                    bf.get("beam_label", ""),
                    bf.get("freq_group", 0),
                    f"{bf.get('target_lat', 0):.6f}",
                    f"{bf.get('target_lon', 0):.6f}",
                    f"{sat_lat:.6f}",
                    f"{sat_lon:.6f}",
                    f"{sat_alt:.2f}",
                    f"{bf.get('footprint_area_km2', 0):.0f}",
                    f"{bf.get('peak_rx_power_dbm', 0):.2f}",
                    f"{rx_power_threshold_dbm:.1f}",
                ]
            )


def write_all_footprints_csv(
    timesteps: list[dict],
    csv_path: Path,
    output_dir: Path | None = None,
    include_cn_columns: bool = False,
) -> None:
    """
    Write all pre-computed footprints to CSV.

    Args:
        timesteps: List of timestep dicts, each containing:
            - timestamp: ISO 8601 timestamp string
            - footprints: List of footprint dicts
        csv_path: Output CSV file path.
        output_dir: If provided, write to this directory instead of csv_path's directory.
    """
    final_path = Path(csv_path)
    if output_dir is not None:
        final_path = Path(output_dir) / Path(csv_path).name
    final_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = final_path.parent / (final_path.name + ".tmp")

    with tmp_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(_footprint_headers(include_cn_columns))

        for ts in timesteps:
            timestamp = ts.get("timestamp", "")
            for fp in ts.get("footprints", []):
                row = [
                    timestamp,
                    _sanitize_csv_field(fp["sat_id"]),
                    _sanitize_csv_field(fp["sat_name"]),
                    f"{fp['sat_lat']:.6f}",
                    f"{fp['sat_lon']:.6f}",
                    f"{fp['sat_alt_km']:.2f}",
                    f"{fp['nadir_lat']:.6f}",
                    f"{fp['nadir_lon']:.6f}",
                    f"{fp['footprint_area_km2']:.0f}",
                    f"{fp['nadir_rx_power_dbm']:.2f}",
                    f"{fp['rx_power_threshold_dbm']:.1f}",
                ]
                if include_cn_columns:
                    _append_footprint_cn_cells(row, fp)
                row.append("true" if fp.get("has_footprint", False) else "false")
                writer.writerow(row)

    os.replace(str(tmp_path), str(final_path))
