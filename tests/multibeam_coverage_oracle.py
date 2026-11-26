"""Reference rows for coverage_grid.csv of a GEO multi-beam run (spec of 20 Nov 2026, T2/T5).

The oracle turns the rows of an old multibeam_cinr.csv fixture into the rows the new
writer must produce. It applies the column table of spec Section 5.2 (Table "Columns of
coverage_grid.csv for a GEO multi-beam run") and the masked-row rules of spec Section 5.5
by column name. It does not import csv_writers, so a bug in the writer cannot hide in the
reference.

A legacy row is masked when its received_power_dbm is -999.00 (the old writer's
placeholder). Its reason is no_visible_satellite when its elevation is below the mask of
its run, else no_finite_link (spec Section 7). The old Footprint file has no clutter
columns; its served rows get clutter_db 0.00 and an empty clutter_class (spec Section 10).

timestamp is not compared (the old Coverage file wrote the wall-clock time); the oracle
returns None for it.
"""

from __future__ import annotations

import csv
import io

NO_VISIBLE_SAT = "NO_VISIBLE_SAT"
LEGACY_MASKED_POWER = "-999.00"

# Spec Appendix / plan Appendix A: the 52 columns, in file order.
NEW_HEADER = [
    "timestamp",
    "sat_id",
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
    "doppler_hz",
    "modulation",
    "eb_n0_db",
    "ber",
    "ber_coded",
    "symbol_rate_baud",
    "pfd_limit_band",
    "pfd_ref_bw_hz",
    "serving_sat_pfd_dbw_m2",
    "pfd_atm_dbw_m2",
    "pfd_ref_dbw_m2",
    "pfd_limit_dbw_m2",
    "pfd_margin_db",
    "polygon_id",
    "polygon_name",
    "effective_granularity_km",
    "serving_beam",
    "serving_freq_group",
    "i_dbm",
    "n_dbm",
    "cinr_db",
    "serving_beam_pfd_dbw_m2",
    "mcs_index",
    "peak_data_rate_bps",
]

ATM_COLUMNS = ("atm_total_db", "atm_rain_db", "atm_gas_db", "atm_cloud_db", "atm_scint_db")

# Copied from the legacy row at a served point, empty at a masked point.
_SERVED_ONLY = (
    "sat_lat",
    "sat_lon",
    "sat_alt_km",
    "distance_km",
    "elevation_deg",
    "azimuth_deg",
    "off_axis_deg",
    "fspl_db",
    "pattern_db",
    "received_power_dbm",
    "cn0_db_hz",
    "cn_db",
    "serving_freq_group",
    "cinr_db",
    "serving_beam_pfd_dbw_m2",
)

# Copied from the legacy row at every point (settings cells, and engine cells that the
# fixture leaves empty at a masked point).
_ALWAYS = (
    "grid_lat",
    "grid_lon",
    "g_over_t_db_per_k",
    "modulation",
    "eb_n0_db",
    "ber",
    "ber_coded",
    "symbol_rate_baud",
    "pfd_limit_band",
    "pfd_ref_bw_hz",
    "pfd_atm_dbw_m2",
    "pfd_ref_dbw_m2",
    "pfd_limit_dbw_m2",
    "pfd_margin_db",
    "n_dbm",
    "mcs_index",
    "peak_data_rate_bps",
)

_ALWAYS_EMPTY = ("doppler_hz", "polygon_id", "polygon_name", "effective_granularity_km")

# Spec D12: the prefixes that make a spreadsheet read a cell as a formula.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitized(text: str) -> str:
    return "'" + text if text.startswith(_FORMULA_PREFIXES) else text


def legacy_rows(legacy_text: str) -> list[dict[str, str]]:
    """Rows of an old multibeam_cinr.csv, keyed by column name."""
    return list(csv.DictReader(io.StringIO(legacy_text)))


def is_masked(legacy_row: dict[str, str]) -> bool:
    return legacy_row["received_power_dbm"] == LEGACY_MASKED_POWER


def masked_rows_at_or_above_mask(legacy_text: str, min_el_deg: float) -> list[dict[str, str]]:
    """Elevation check (spec Section 10): masked rows whose elevation text is >= the mask.

    The fixture holds the elevation with two decimals. A masked row at or above the mask
    would get no_finite_link from the reason rule, so the fixture must have none.
    """
    return [row for row in legacy_rows(legacy_text) if is_masked(row) and float(row["elevation_deg"]) >= min_el_deg]


def expected_new_rows(
    legacy_text: str,
    *,
    sat_id: str,
    sat_name: str,
    min_el_deg: float,
    additional_losses_db: float,
    polarization_loss_db: float,
) -> list[dict[str, str | None]]:
    """The coverage_grid.csv rows for the points of an old multibeam_cinr.csv fixture."""
    expected = []
    for old in legacy_rows(legacy_text):
        masked = is_masked(old)
        new: dict[str, str | None] = dict.fromkeys(NEW_HEADER, "")
        new["timestamp"] = None
        for column in _ALWAYS:
            new[column] = old[column]
        new["additional_losses_db"] = f"{additional_losses_db:.2f}"
        new["polarization_loss_db"] = f"{polarization_loss_db:.2f}"
        # serving_sat_pfd_dbw_m2 is the old pfd_dbw_m2 (spec D4); the fixture leaves it
        # empty at a masked point, as spec Appendix B requires.
        new["serving_sat_pfd_dbw_m2"] = old["pfd_dbw_m2"]
        for column in _ALWAYS_EMPTY:
            new[column] = ""

        if masked:
            below_mask = float(old["elevation_deg"]) < min_el_deg
            new["sat_id"] = NO_VISIBLE_SAT if below_mask else ""
            new["no_coverage_reason"] = "no_visible_satellite" if below_mask else "no_finite_link"
            # sat_name, served-only cells, clutter, atm, serving_beam and i_dbm stay empty.
        else:
            new["sat_id"] = sat_id
            new["sat_name"] = sat_name
            for column in _SERVED_ONLY:
                new[column] = old[column]
            if "clutter_db" in old:
                new["clutter_db"] = old["clutter_db"]
                new["clutter_class"] = old["clutter_class"]
            else:  # Footprint fixture: no clutter columns; clutter disabled gives 0.
                new["clutter_db"] = "0.00"
                new["clutter_class"] = ""
            for column in ATM_COLUMNS:
                new[column] = "0.00"
            new["serving_beam"] = _sanitized(old["serving_beam"])
            new["i_dbm"] = "" if float(old["i_dbm"]) <= -900 else old["i_dbm"]
        expected.append(new)
    return expected
