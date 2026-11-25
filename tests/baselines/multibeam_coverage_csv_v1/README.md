# GEO multi-beam fixtures: one coverage CSV (spec of 20 Nov 2026)

These two files are the `multibeam_cinr.csv` that the build before this change writes
for the test project of the spec (Section 10). Tests T2 and T5 rebuild engine points from
their rows; `tests/multibeam_coverage_oracle.py` turns the same rows into the expected
`coverage_grid.csv` rows. Do not edit or normalize them.

| File | Run | Mask |
|---|---|---|
| `legacy_coverage.csv.txt` | Coverage | 10 deg (Analysis default) |
| `legacy_footprint.csv.txt` | Footprint | 5 deg |

They are saved as `.csv.txt` because `.gitignore` ignores `*.csv`.

## How they were made

- Build: astra-ui-app `feat/multibeam-coverage-csv` at `9e51ecf` (ui #172 on #154),
  astra-radio-engine `main` `d8ed9db`, astra-constellation-engine `main` `ed642bf`. On that
  ui commit, `write_multibeam_cinr_csv` and `satellite_planner.py` are the same as on
  `main` `0930033` (#154 and #172 change only the single-beam writer), so these files are
  what `main` writes.
- Project: GEO, manual entry, one satellite `GEO-1` at 64 deg E, inclination 0, no id.
  Multi-beam on, bandwidth 500 MHz, FR2, CINR floor -5 dB, three target beams: `Fukuoka`
  (33.59, 130.40, G1), `Nagoya` (35.18, 136.91, G2), `Kagoshima` (31.60, 130.55, G1).
  Gaussian antenna (default), clutter off, atmospheric loss off, additional losses 2.0 dB,
  polarization loss 0.5 dB, other RF settings at their defaults. Area: country preset Japan,
  grid granularity 100 km, minimum elevation 10 deg. Footprint: Rx power threshold -100 dBm
  (above the beam peak, so the CINR grid is the beam targets +- 1 deg at 25 km).
- Downloaded from the GUI on 23 November 2026: the Coverage run's and the Footprint run's
  `multibeam_cinr.csv`, renamed as above.

## Checks

- **Elevation check (spec Section 10).** No masked row has an elevation text at or above
  the mask of its run: Coverage 0 of 34 masked rows, Footprint 0 of 57.
  `tests/test_multibeam_coverage_fixtures.py` repeats this check.
- **Points below 5 deg and between 5 and 10 deg.** Coverage: 25 points below 5 deg, 9
  between 5 and 10 deg, 5 served (39 rows). Footprint: 57 below 5 deg (masked), 578 between 5 and 10 deg, 223 at 10 deg
  or above (858 rows, 801 served). Nagoya is alone in G2: its 260 served Footprint rows have
  no interferer (`i_dbm` -999.00 in the old file).
- **Converter comparison (plan v6 Section 9.1 step 4).**
  `convert-multibeam-cinr-14Nov2026.py IN OUT --sat-id geo-slot-0 --sat-name GEO-1` on each
  fixture, compared with the oracle by column name. Expected differences: the five `atm_*` cells of
  served rows and the two loss cells of every row (the converter leaves them empty).
  Other differences: none for the Coverage file (39 rows). For the Footprint file
  (858 rows) the converter also leaves `clutter_db` of served rows empty, where the oracle
  writes 0.00 (the old Footprint file has no clutter columns, spec Section 10); no other
  difference.
