"""Confirms write_coverage_grid_csv() writes polygon_id/polygon_name/
effective_granularity_km columns correctly for polygon-mode runs, and leaves
them empty for non-polygon runs."""

import csv
from pathlib import Path

from csv_writers import write_coverage_grid_csv


def _grid_point(**overrides):
    base = {
        "sat_id": "SAT-1",
        "grid_lat": 12.9,
        "grid_lon": 77.5,
        "sat_lat": 0.0,
        "sat_lon": 83.0,
        "sat_alt": 35786.0,
        "rx": -85.0,
    }
    base.update(overrides)
    return base


def test_polygon_columns_populated_for_polygon_mode(tmp_path: Path):
    timesteps = [
        {
            "time_iso": "2026-07-13T00:00:00Z",
            "grid": [
                _grid_point(polygon_id="poly-1", polygon_name="Bengaluru_Region"),
                _grid_point(polygon_id="poly-2", polygon_name="Chennai_Region", grid_lat=13.08, grid_lon=80.27),
            ],
        }
    ]
    out_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(timesteps, out_path)

    with open(out_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    assert len(rows) == 2
    assert rows[0]["polygon_id"] == "poly-1"
    assert rows[0]["polygon_name"] == "Bengaluru_Region"
    assert rows[1]["polygon_id"] == "poly-2"
    assert rows[1]["polygon_name"] == "Chennai_Region"


def test_polygon_columns_empty_for_country_preset_mode(tmp_path: Path):
    # Existing (non-polygon) call sites never set polygon_id/polygon_name on grid
    # points — confirm the columns still exist but are blank, not that the row
    # shape changes only for polygon runs.
    timesteps = [{"time_iso": "2026-07-13T00:00:00Z", "grid": [_grid_point()]}]
    out_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(timesteps, out_path)

    with open(out_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    assert rows[0]["polygon_id"] == ""
    assert rows[0]["polygon_name"] == ""
    assert rows[0]["sat_id"] == "SAT-1"  # sanity check remaining columns unaffected


def test_polygon_columns_are_appended_at_the_end_not_mid_row(tmp_path: Path):
    # N2: these columns used to be inserted right after "timestamp",
    # shifting every other column (sat_id onward) right by two positions for
    # EVERY run, polygon or not — breaking any positional (index-based)
    # consumer of this CSV. They must be the last headers now, so every
    # pre-existing column keeps its original index unconditionally.
    timesteps = [
        {
            "time_iso": "2026-07-13T00:00:00Z",
            "grid": [_grid_point(polygon_id="poly-1", polygon_name="Bengaluru_Region")],
        }
    ]
    out_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(timesteps, out_path)

    with open(out_path, newline="", encoding="utf-8") as f:
        header = next(csv.reader(f))

    assert header[0] == "timestamp"
    assert header[1] == "sat_id"  # not shifted by polygon columns anymore
    # V3-02 keeps the polygon fields together, while Automatic MCS appends its
    # two result columns after every pre-existing column.
    assert header[-5:] == [
        "polygon_id",
        "polygon_name",
        "effective_granularity_km",
        "mcs_index",
        "peak_data_rate_bps",
    ]


def test_polygon_id_is_sanitized_against_formula_injection(tmp_path: Path):
    # N3: polygon_name already gets this guard (CR-06); polygon_id was
    # writing pt.get("polygon_id", "") raw, bypassing it even though it's
    # just as attacker-reachable (e.g. via an imported config.json).
    timesteps = [
        {
            "time_iso": "2026-07-13T00:00:00Z",
            "grid": [_grid_point(polygon_id='=HYPERLINK("http://evil","x")', polygon_name="+cmd|' /C calc'!A0")],
        }
    ]
    out_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(timesteps, out_path)

    with open(out_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    assert rows[0]["polygon_id"].startswith("'=")
    assert rows[0]["polygon_name"].startswith("'+")


def test_explicit_none_in_core_numeric_columns_does_not_crash(tmp_path: Path):
    # N6: pt.get(key, 0)'s fallback only ever applied when the key was
    # MISSING -- a key explicitly present but set to None returned None
    # straight through, and f"{None:.2f}" raises TypeError. Not currently
    # reachable in practice, but latent, and the adjacent cn0_db_hz/cn_db/
    # g_over_t_db_per_k columns already guarded the identical case.
    timesteps = [
        {
            "time_iso": "2026-07-13T00:00:00Z",
            "grid": [
                _grid_point(
                    distance_km=None,
                    elevation_deg=None,
                    azimuth_deg=None,
                    off_axis_deg=None,
                    fspl=None,
                    pattern_db=None,
                    clutter=None,
                    additional_losses_db=None,
                    polarization_loss_db=None,
                    sat_lat=None,
                    sat_lon=None,
                    sat_alt=None,
                    rx=None,
                )
            ],
        }
    ]
    out_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(timesteps, out_path)  # must not raise

    with open(out_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    # §7.4: a null measurement is a BLANK cell, not a plausible numeric 0.00.
    assert rows[0]["distance_km"] == ""
    assert rows[0]["received_power_dbm"] == ""


def test_nan_and_infinity_in_core_numeric_columns_fall_back_to_default(tmp_path: Path):
    # format(float('nan'), '.2f') doesn't raise like format(None, '.2f')
    # does -- it silently returns the literal string "nan"/"inf", which
    # would land in the CSV looking like a plausible number instead of an
    # obviously-missing one. Not currently reachable from any known call
    # site (same caveat as the None case above), but a degenerate upstream
    # RF computation producing a NaN/Inf shouldn't corrupt the output file.
    timesteps = [
        {
            "time_iso": "2026-07-13T00:00:00Z",
            "grid": [
                _grid_point(
                    distance_km=float("nan"),
                    rx=float("inf"),
                    sat_alt=float("-inf"),
                )
            ],
        }
    ]
    out_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(timesteps, out_path)  # must not raise, must not write "nan"/"inf"

    with open(out_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    # §7.4: non-finite measurements are BLANK cells, never "nan"/"inf"/"0.00".
    assert rows[0]["distance_km"] == ""
    assert rows[0]["received_power_dbm"] == ""
    assert rows[0]["sat_alt_km"] == ""


def test_effective_granularity_km_populated_for_polygon_mode_empty_otherwise(tmp_path: Path):
    # V3-02: distinct from the polygon's requested granularity_km — this is
    # the step_km a run actually used (after budget-coarsening/min-points-
    # refinement), so a saved CSV can be trusted to record what really
    # produced its own rows, not just what was originally requested.
    timesteps = [
        {
            "time_iso": "2026-07-13T00:00:00Z",
            "grid": [
                _grid_point(
                    polygon_id="poly-1",
                    polygon_name="Bengaluru_Region",
                    effective_granularity_km=3.5,
                ),
                _grid_point(),  # non-polygon run: no polygon_id/name/granularity at all
            ],
        }
    ]
    out_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(timesteps, out_path)

    with open(out_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    assert rows[0]["effective_granularity_km"] == "3.5000"
    assert rows[1]["effective_granularity_km"] == ""


def test_leading_tab_and_cr_are_also_neutralized(tmp_path: Path):
    # N15: OWASP's CSV-injection guidance also lists a leading TAB/CR
    # alongside = + - @ -- both were missing from the guard originally.
    timesteps = [
        {
            "time_iso": "2026-07-13T00:00:00Z",
            "grid": [_grid_point(polygon_id="\t=cmd", polygon_name="\rcmd")],
        }
    ]
    out_path = tmp_path / "coverage_grid.csv"
    write_coverage_grid_csv(timesteps, out_path)

    with open(out_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    assert rows[0]["polygon_id"].startswith("'\t")
    assert rows[0]["polygon_name"].startswith("'\r")
