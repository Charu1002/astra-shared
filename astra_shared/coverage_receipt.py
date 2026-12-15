"""G08 Coverage receipt (A1C-50), field map revision 4: one receipt builder.

Radio and the UI call the same function, so a Coverage job's receipt and the
client's check of it are computed the same way on both sides.

- ``coverage_request_sha256(request_bytes)`` is the SHA-256 of the exact bytes
  of the ``/jobs/coverage`` request body (64 lowercase hex). Nothing is parsed,
  defaulted or normalised first: every field is covered, as sent.
- ``build_coverage_receipt(request_bytes, job_id=..., route=...)`` returns the
  six receipt fields. Radio calls it with the bytes it received, at admission;
  the client calls it with the bytes it sent and the 202's ``id``, and compares
  the two receipts field by field.

``client_request_id`` is in the request body, so ``request_sha256`` covers it:
the same bytes (a retry) give the same hash, and any change to the bytes,
``client_request_id`` included, gives a different one.
"""

from __future__ import annotations

import hashlib
import json

COVERAGE_RECEIPT_SCHEMA = "coverage_receipt_v4"
COVERAGE_RECEIPT_FIELDS = (
    "receipt_schema",
    "job_id",
    "route",
    "client_request_id",
    "evaluated_time",
    "request_sha256",
)


def _as_bytes(request_bytes) -> bytes:
    """The body as bytes. Text is refused: hashing it would need an encoding
    the two sides might not share."""
    if isinstance(request_bytes, (bytes, bytearray, memoryview)):
        return bytes(request_bytes)
    raise TypeError("the request body must be the bytes sent or received, not text or an object")


def coverage_request_sha256(request_bytes) -> str:
    """SHA-256 of the exact request bytes, 64 lowercase hex (field map rev 4, 2.1)."""
    return hashlib.sha256(_as_bytes(request_bytes)).hexdigest()


def build_coverage_receipt(request_bytes, *, job_id: str, route: str) -> dict:
    """The receipt of a Walker Coverage job (field map rev 4, section 2).

    ``client_request_id`` and ``evaluated_time`` are read from the same bytes
    the hash covers; ``evaluated_time`` is ``coverage_time`` exactly as sent
    (SQ-60). A Walker request must carry both, so a body without them, or one
    that is not a JSON object, raises ValueError: Radio refuses such a request
    before building a receipt.
    """
    data = _as_bytes(request_bytes)
    try:
        body = json.loads(data)
    except ValueError as exc:
        raise ValueError("the request body is not JSON") from exc
    if not isinstance(body, dict):
        raise ValueError("the request body is not a JSON object")
    for field in ("client_request_id", "coverage_time"):
        if not isinstance(body.get(field), str) or not body[field]:
            raise ValueError(f"a Walker Coverage request must carry {field}")
    return {
        "receipt_schema": COVERAGE_RECEIPT_SCHEMA,
        "job_id": job_id,
        "route": route,
        "client_request_id": body["client_request_id"],
        "evaluated_time": body["coverage_time"],
        "request_sha256": hashlib.sha256(data).hexdigest(),
    }
