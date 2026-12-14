"""G08 Coverage receipt (A1C-50): the shared request identity and receipt builder.

The expected hashes are the G08 field map's revision 3 reference vectors
(request_identity_v1_reference.py, run with Shared 089fd60). A change to any
of them is a change to the receipt contract and needs a new schema name.
"""

import copy
import json

import pytest

from astra_shared.coverage_receipt import (
    COVERAGE_RECEIPT_FIELDS,
    COVERAGE_RECEIPT_SCHEMA,
    build_coverage_receipt,
    coverage_request_identity_v1,
)

SAT1 = {"id": "PL-1-SAT-1", "lat": 12.50, "lon": 77.40, "alt_km": 550.0}
SAT2 = {"id": "PL-1-SAT-2", "lat": 13.40, "lon": 77.90, "alt_km": 550.0}
A = {
    "center_lat": 12.97,
    "center_lon": 77.59,
    "span_km": 20.0,
    "step_km": 10.0,
    "satellites": [copy.deepcopy(SAT1), copy.deepcopy(SAT2)],
    "coverage_time": "2026-12-09T06:00:00.000Z",
    "client_request_id": "0f6b6c1e-3c2a-4b8e-9d41-6a5e2c7f1a10",
    "rf": {
        "rf_schema_version": 2,
        "beam_mode": "single",
        "beams": [{"label": "B1", "scan_theta_deg": 0, "scan_phi_deg": 0}],
        "tx_power_dbw": 20.137,
        "max_gain_dbi": 30,
        "frequency_ghz": 12,
        "antenna_model": "gaussian",
        "beamwidth_deg": 4.5,
        "rx_gain_dbi": 0,
        "system_noise_temp_k": 290,
        "bandwidth_mhz": 20,
        "clutter_mode": "disabled",
        "compute_pfd": False,
    },
}
MANIFEST = [
    {"id": "PL-1-SAT-1", "order_index": 0, "orbit_hash": "o1"},
    {"id": "PL-1-SAT-2", "order_index": 1, "orbit_hash": "o2"},
]
P0_BBOX = [77.50, 12.90, 77.60, 13.00]
T1 = {"target_id": "T1", "target_lat": 12.97, "target_lon": 77.59}


def variant(base=A, **changes):
    request = copy.deepcopy(base)
    for path, value in changes.items():
        keys = path.split("__")
        node = request
        for key in keys[:-1]:
            node = node[int(key)] if key.isdigit() else node[key]
        node[keys[-1]] = value
    return request


def _multiple(pattern_sha256="aa" * 32):
    request = copy.deepcopy(A)
    beam = {"label": "B1", "max_gain_dbi": 30.0, "pattern": "beam_pattern.csv", "scan_theta_deg": 0.0, "scan_phi_deg": 0.0}
    if pattern_sha256 is not None:
        beam["pattern_sha256"] = pattern_sha256
    request["rf"].update(beam_mode="multiple", freq_reuse_factor=3, polarization_scheme="none", dual_pol=False, beams=[beam])
    return request


EF = variant(rf__pointing_mode="earth_fixed", rf__targets=[dict(T1)])

# (case, request, expected) from request_identity_v1_reference_output_rev3.txt.
VECTORS = [
    ("A", A, "209f4fdacb2f7c52c431a5087c409fd5ec3e1f4e485ad66a2a85c823a9880396"),
    ("A_min_el_10_explicit", variant(rf__min_elevation_deg=10), "209f4fdacb2f7c52c431a5087c409fd5ec3e1f4e485ad66a2a85c823a9880396"),
    ("A_tx_23", variant(rf__tx_power_dbw=23.0), "e32c6acc3c53e07c87c772018fe323eb8ae2508a1b61a4a26fc189bc1b96b4c9"),
    ("A_time_sub_ms", variant(coverage_time="2026-12-09T06:00:00.000100Z"), "731fd63c3024bde021cbb1276fc3bcd28c8f12874c553d896d41b7e4afdc5a41"),
    ("A_other_client_request_id", variant(client_request_id="5a2e8d77-1b04-4f2c-a6e9-3e0b9f41c3d4"), "209f4fdacb2f7c52c431a5087c409fd5ec3e1f4e485ad66a2a85c823a9880396"),
    ("A_sat1_lat_plus_0.001", variant(satellites__0__lat=12.501), "f06fde06209fb5367bb7720da4dff8d95caf79a113144acae5229e11ea88abba"),
    ("A_sat1_alt_plus_0.1km", variant(satellites__0__alt_km=550.1), "bddfa9c7e221470a29774653879c73adec3db4e597b4ed41c008dcf901c82e3e"),
    ("A_sats_swapped", variant(satellites=[copy.deepcopy(SAT2), copy.deepcopy(SAT1)]), "1d88f55ac92777e065462d5b08efb396a0f8fd325fcaec170cb985a158bf44fb"),
    ("A_sat1_velocity_added", variant(satellites__0__vel_x=7.0, satellites__0__vel_y=0.0, satellites__0__vel_z=0.0), "4c0be5e82cb06028a26ee4c0493943154f4e704f4b357deda8435e6d78d3daf8"),
    ("A_with_manifest", variant(configured_satellite_manifest=copy.deepcopy(MANIFEST)), "11043849036a30ef616da83fc37fb32e0622a8740492076af3c74461b6724969"),
    ("A_with_manifest_rows_reordered", variant(configured_satellite_manifest=list(reversed(copy.deepcopy(MANIFEST)))), "11043849036a30ef616da83fc37fb32e0622a8740492076af3c74461b6724969"),
    ("A_with_manifest_orbit_hash_changed", variant(variant(configured_satellite_manifest=copy.deepcopy(MANIFEST)), configured_satellite_manifest__1__orbit_hash="o2x"), "c7253b54c33e9f108e98a6f0d3d8ed1efe859471cae5264b257bd9b5b54af8dc"),
    ("A_span_omitted", variant(span_km=None), "11785668ebecd4ea19c3ce523756880d9e064fca783fe8f3e360fc24b25095c3"),
    ("A_span_500_explicit", variant(span_km=500.0), "11785668ebecd4ea19c3ce523756880d9e064fca783fe8f3e360fc24b25095c3"),
    ("P0_bbox", variant(bbox=P0_BBOX), "05b44a03c6e335113e876c00edf151ce64b3820fde78cf9597e2099a362cfc34"),
    ("P0_bbox_with_other_center_span_sent", variant(variant(bbox=P0_BBOX), center_lat=0.0, center_lon=0.0, span_km=999.0), "05b44a03c6e335113e876c00edf151ce64b3820fde78cf9597e2099a362cfc34"),
    ("J2_piece1", variant(bbox=[77.70, 12.80, 77.85, 12.95]), "35c6376cd0030809fd961215805473c6027ed47c6b1aab6ffc03c8094c58d0d8"),
    ("EF_targets_T1", EF, "15ce47509c2a41965ddd7d32d64fe8c1b3209305f88bcecd868520c8045edc0f"),
    ("EF_targets_T1_moved", variant(EF, rf__targets=[dict(T1, target_lat=12.98)]), "d2abaf41190e0f2699b404d5f0b55c493f096660dc3652aaf26afc6a576534c8"),
    ("EF_targets_as_targets_json", variant(EF, rf__targets=None, rf__targets_json=json.dumps([T1])), "15ce47509c2a41965ddd7d32d64fe8c1b3209305f88bcecd868520c8045edc0f"),
    ("M_pattern_file_v1", _multiple("aa" * 32), "0a301ad45ee949e6d7c0ba61eff754584a1adf958e0ed6535bb8a66dc1fe21a0"),
    ("M_pattern_file_v2_same_name", _multiple("bb" * 32), "0adb5e3d5a4398830f441ebcbbfa5cae13969bd36b073e4cf39fed6423eb7e8c"),
    ("M_filename_only", _multiple(None), "c59562ea964e1504be4fafb13aff562c3d9c558ed0b49490e21a781ab3039bbe"),
]


@pytest.mark.parametrize("case, request_body, expected", VECTORS, ids=[v[0] for v in VECTORS])
def test_identity_matches_the_field_map_reference_vectors(case, request_body, expected):
    assert coverage_request_identity_v1(request_body) == "sha256:" + expected


def test_alt_km_omitted_and_radios_500_km_default_hash_the_same():
    omitted = variant(satellites=[{k: v for k, v in s.items() if k != "alt_km"} for s in A["satellites"]])
    explicit = variant(satellites=[{**s, "alt_km": 500.0} for s in A["satellites"]])
    expected = "sha256:92f3ba8fc20a3ec58584b0ee62192fe5291ee61fc3aa84ca4d00ed278845ecce"
    assert coverage_request_identity_v1(omitted) == coverage_request_identity_v1(explicit) == expected


def test_sat_lat_and_sat_lon_win_over_lat_and_lon_as_radio_reads_them():
    both = variant(satellites=[{**s, "sat_lat": s["lat"], "sat_lon": s["lon"], "lat": 0.0, "lon": 0.0} for s in A["satellites"]])
    assert coverage_request_identity_v1(both) == coverage_request_identity_v1(A)


def test_identity_does_not_change_the_request():
    body = copy.deepcopy(EF)
    coverage_request_identity_v1(body)
    assert body == EF


def test_receipt_has_the_six_fields_with_the_time_as_received():
    body = variant(coverage_time="2026-12-09T06:00:00.000100Z")
    receipt = build_coverage_receipt(body, job_id="job-1", route="/jobs/coverage")
    assert tuple(receipt) == COVERAGE_RECEIPT_FIELDS
    assert receipt == {
        "receipt_schema": COVERAGE_RECEIPT_SCHEMA,
        "job_id": "job-1",
        "route": "/jobs/coverage",
        "client_request_id": body["client_request_id"],
        "evaluated_time": "2026-12-09T06:00:00.000100Z",
        "request_identity": "sha256:731fd63c3024bde021cbb1276fc3bcd28c8f12874c553d896d41b7e4afdc5a41",
    }
    assert COVERAGE_RECEIPT_SCHEMA == "coverage_receipt_v3"


def test_two_submissions_of_one_request_differ_only_in_client_request_id():
    first = build_coverage_receipt(A, job_id="job-1", route="/jobs/coverage")
    second = build_coverage_receipt(
        variant(client_request_id="5a2e8d77-1b04-4f2c-a6e9-3e0b9f41c3d4"), job_id="job-1", route="/jobs/coverage"
    )
    assert first["request_identity"] == second["request_identity"]
    assert first["client_request_id"] != second["client_request_id"]


def test_a_request_without_coverage_time_is_not_hashed():
    body = copy.deepcopy(A)
    del body["coverage_time"]
    with pytest.raises(KeyError):
        coverage_request_identity_v1(body)
