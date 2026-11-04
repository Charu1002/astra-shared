# Automatic MCS Version 1 regression fixtures

These inputs preserve the seven compatibility cases required by Spec V5
Section 8.7 and Plan V6.1 Section 4. They are intentionally unconverted.

1. `01_point_fixed_v1.json`: point, Digital Link on, QPSK 1/2, legacy 1 Mbps.
2. `02_coverage_fixed_v1.json`: coverage, Digital Link on, 16QAM 3/4.
3. `03_geo_multibeam_fixed_v1.json`: GEO multibeam, Digital Link on.
4. `04_link_off_v1.json`: Digital Link off.
5. `05_unversioned_old_clutter.json`: fixture 1 without an RF version and with old clutter keys.
6. `06_point_project_v1.zip`: project ZIP containing fixture 1 as `config.json`.
7. `07_live_coverage_replay_v1/`: live coverage project and recorded replay using fixture 2 RF settings.

Do not normalize these files in place. Tests load/import them as Version 1 and
assert that the feature build performs the in-memory conversion.
