"""G08 Coverage receipt (A1C-50), field map revision 4: request_sha256.

request_sha256 is the SHA-256 of the exact request bytes. The expected values
are the field map's revision 4 samples (request_sha256_v4_reference.py), which
serialise the body as the UI client sends it: compact JSON, UTF-8.
"""

import copy
import hashlib
import json

import pytest

from astra_shared.coverage_receipt import (
    COVERAGE_RECEIPT_FIELDS,
    COVERAGE_RECEIPT_SCHEMA,
    build_coverage_receipt,
    coverage_request_sha256,
)

A = {
    "center_lat": 12.97,
    "center_lon": 77.59,
    "span_km": 20.0,
    "step_km": 10.0,
    "satellites": [
        {"id": "PL-1-SAT-1", "name": "PL-1-SAT-1", "lat": 12.50, "lon": 77.40, "alt_km": 550.0},
        {"id": "PL-1-SAT-2", "name": "PL-1-SAT-2", "lat": 13.40, "lon": 77.90, "alt_km": 550.0},
    ],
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


def _bytes(request) -> bytes:
    return json.dumps(request, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _variant(**changes):
    request = copy.deepcopy(A)
    for path, value in changes.items():
        keys = path.split("__")
        node = request
        for key in keys[:-1]:
            node = node[int(key)] if key.isdigit() else node[key]
        node[keys[-1]] = value
    return request


A_SHA = "a8bcbff249fb6142ee05026f2a2d82160badea0a94b4c387cf9bb5a8541a20d7"

# (case, request bytes, expected) from request_sha256_v4_reference_output.txt.
VECTORS = [
    ("A", _bytes(A), A_SHA),
    ("A_sat1_name", _bytes(_variant(satellites__0__name="Sat One")), "f948220b951b0cd051f062e0b37134ff5c99296f5443d27c45191f95b6dc789c"),
    ("A_sat1_lat_plus_0.001", _bytes(_variant(satellites__0__lat=12.501)), "6b389c60cdba208120e67f8c22bdc1605d7a55c46d53efa7ea273dd2279e3bd4"),
    ("A_tx_23", _bytes(_variant(rf__tx_power_dbw=23.0)), "7b6ae61d5a6aec033534c0293e67ca53c12355dd3180383e35a4d8b2a9edb0f2"),
    ("A_time_sub_ms", _bytes(_variant(coverage_time="2026-12-09T06:00:00.000100Z")), "8a7c50df467731303343c4b95d2e8ab7231092b1ee92b35c66da8c21360e2352"),
    ("A_other_client_request_id", _bytes(_variant(client_request_id="5a2e8d77-1b04-4f2c-a6e9-3e0b9f41c3d4")), "d14ba0a94e5ac8b69f8b742a77278c4d7e8380853c44105aaf7cf32cac4c10f4"),
    ("A_same_content_pretty_printed", json.dumps(A, indent=2).encode("utf-8"), "d42bb542eb2e9867d4be299d7348ea89e3262270c5e79d005134e3e20dfdcc76"),
]


@pytest.mark.parametrize("case, body, expected", VECTORS, ids=[v[0] for v in VECTORS])
def test_request_sha256_matches_the_field_map_samples(case, body, expected):
    assert coverage_request_sha256(body) == expected


def test_request_sha256_is_the_plain_sha256_of_the_bytes():
    body = _bytes(A)
    assert coverage_request_sha256(body) == hashlib.sha256(body).hexdigest()
    assert coverage_request_sha256(bytearray(body)) == coverage_request_sha256(memoryview(body)) == A_SHA


def test_the_same_bytes_give_the_same_hash_a_retry():
    assert coverage_request_sha256(_bytes(copy.deepcopy(A))) == coverage_request_sha256(_bytes(A))


def test_any_change_to_the_bytes_gives_another_hash_client_request_id_included():
    other_submission = _bytes(_variant(client_request_id="5a2e8d77-1b04-4f2c-a6e9-3e0b9f41c3d4"))
    reordered = _bytes({"client_request_id": A["client_request_id"], **{k: v for k, v in A.items() if k != "client_request_id"}})
    one_space = _bytes(A).replace(b'"span_km":20.0', b'"span_km": 20.0')
    hashes = {coverage_request_sha256(body) for body in (_bytes(A), other_submission, reordered, one_space)}
    assert len(hashes) == 4


def test_the_receipt_has_the_six_fields_from_the_bytes():
    body = _bytes(_variant(coverage_time="2026-12-09T06:00:00.000100Z"))
    receipt = build_coverage_receipt(body, job_id="job-1", route="/jobs/coverage")
    assert tuple(receipt) == COVERAGE_RECEIPT_FIELDS
    assert receipt == {
        "receipt_schema": COVERAGE_RECEIPT_SCHEMA,
        "job_id": "job-1",
        "route": "/jobs/coverage",
        "client_request_id": A["client_request_id"],
        "evaluated_time": "2026-12-09T06:00:00.000100Z",  # SQ-60: as sent, not normalised
        "request_sha256": "8a7c50df467731303343c4b95d2e8ab7231092b1ee92b35c66da8c21360e2352",
    }
    assert COVERAGE_RECEIPT_SCHEMA == "coverage_receipt_v4"


def test_the_client_and_radio_build_equal_receipts_from_the_same_bytes():
    sent = _bytes(A)
    received = bytes(sent)
    assert build_coverage_receipt(sent, job_id="j", route="/jobs/coverage") == build_coverage_receipt(
        received, job_id="j", route="/jobs/coverage"
    )


def test_a_body_changed_on_the_way_gives_another_receipt():
    sent = _bytes(A)
    received = sent.replace(b'"name":"PL-1-SAT-1"', b'"name":"PL-1-SAT-9"')
    client = build_coverage_receipt(sent, job_id="j", route="/jobs/coverage")
    radio = build_coverage_receipt(received, job_id="j", route="/jobs/coverage")
    assert [field for field in COVERAGE_RECEIPT_FIELDS if client[field] != radio[field]] == ["request_sha256"]


def test_text_is_refused_so_both_sides_hash_bytes():
    with pytest.raises(TypeError):
        coverage_request_sha256(_bytes(A).decode("utf-8"))
    with pytest.raises(TypeError):
        build_coverage_receipt(A, job_id="j", route="/jobs/coverage")


def test_the_builder_refuses_a_text_body():
    """#127 P3-1: the same JSON as text is refused, not encoded and hashed."""
    with pytest.raises(TypeError):
        build_coverage_receipt(_bytes(A).decode("utf-8"), job_id="j", route="/jobs/coverage")


@pytest.mark.parametrize("missing", ["client_request_id", "coverage_time"])
def test_a_walker_request_without_its_ids_gets_no_receipt(missing):
    body = copy.deepcopy(A)
    del body[missing]
    with pytest.raises(ValueError, match=missing):
        build_coverage_receipt(_bytes(body), job_id="j", route="/jobs/coverage")


@pytest.mark.parametrize("value", ["", None], ids=["empty", "null"])
@pytest.mark.parametrize("field", ["client_request_id", "coverage_time"])
def test_a_walker_request_with_an_empty_or_null_id_gets_no_receipt(field, value):
    """#127 P3-2: the key being present isn't enough; the error names the field."""
    body = {**copy.deepcopy(A), field: value}
    with pytest.raises(ValueError, match=field):
        build_coverage_receipt(_bytes(body), job_id="j", route="/jobs/coverage")


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b""])
def test_a_body_that_is_not_a_json_object_gets_no_receipt(body):
    with pytest.raises(ValueError):
        build_coverage_receipt(body, job_id="j", route="/jobs/coverage")


def test_the_receipt_hashes_the_bytes_as_they_are_not_a_reserialised_body():
    """A body in any other form (here pretty-printed) is hashed as it is: the
    receipt's request_sha256 is the hash of those bytes, not of the body parsed
    and written again."""
    pretty = json.dumps(A, indent=2).encode("utf-8")
    receipt = build_coverage_receipt(pretty, job_id="j", route="/jobs/coverage")
    assert receipt["request_sha256"] == "d42bb542eb2e9867d4be299d7348ea89e3262270c5e79d005134e3e20dfdcc76"
