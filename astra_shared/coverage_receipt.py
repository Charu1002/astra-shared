"""G08 Coverage receipt (A1C-50): one request identity and one receipt builder.

Radio and the UI call these same two functions, so a Coverage job's receipt and
the client's check of it are computed the same way on both sides. The interface
is fixed (I-2); the fields that go into the hash follow the G08 field map,
revision 3 (updated 14 Dec), and change only through a new schema name.

- ``coverage_request_identity_v1(request)`` hashes the Coverage request body as
  received (before any time normalisation, SQ-60) into ``"sha256:<64 hex>"``.
- ``build_coverage_receipt(request, job_id=..., route=...)`` returns the six
  receipt fields Radio adds to every owner-checked status of the job.

``client_request_id`` is in the receipt but not in the identity: it tells two
submissions of the same request apart, while ``request_identity`` proves Radio
accepted the same request content.
"""

from __future__ import annotations

import copy
import hashlib
from typing import Any

from astra_shared.coverage_identity import (
    build_earth_fixed_rf_identity_v1,
    canonical_coverage_sat_id,
    canonical_json,
)
from astra_shared.param_parsing import parse_rf_params

COVERAGE_REQUEST_IDENTITY_SCHEMA = "coverage_request_identity_v1"
COVERAGE_RECEIPT_SCHEMA = "coverage_receipt_v3"
COVERAGE_RECEIPT_FIELDS = (
    "receipt_schema",
    "job_id",
    "route",
    "client_request_id",
    "evaluated_time",
    "request_identity",
)

# The Walker card and Cells keys of the RF block, hashed as sent.
_CARD_KEYS = ("beam_mode", "beams", "tx_power_dbw", "freq_reuse_factor", "polarization_scheme", "dual_pol", "beam_lattice")
_CELLS_KEYS = ("cells", "beam_hopping", "illumination_pattern", "dwell_s")
# Radio keeps only these keys of a configured-satellite manifest row.
_MANIFEST_KEYS = ("id", "order_index", "orbit_hash", "tle_line1_hash", "tle_line2_hash")
# Radio's Coverage defaults (rf_vectorized: sat.get("alt_km", 500.0); span when none is sent).
_COVERAGE_ALT_DEFAULT_KM = 500.0
_COVERAGE_SPAN_DEFAULT_KM = 500.0


def _canonical(value: Any) -> Any:
    """Keys as text, private (``_``-prefixed) keys dropped, tuples as lists."""
    if isinstance(value, dict):
        return {str(k): _canonical(v) for k, v in value.items() if not str(k).startswith("_")}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    return value


def _number(value: Any) -> float | None:
    return None if value is None else float(value)


def _satellite_state(satellites: list) -> list[dict]:
    """The ordered state Radio evaluates: Radio's canonical id, the position it
    reads (``sat_lat``/``sat_lon`` before ``lat``/``lon``, ``alt_km`` with Radio's
    500 km default) and the velocity (null when any component is missing)."""
    state = []
    for index, sat in enumerate(satellites):
        vel = tuple(sat.get(k) for k in ("vel_x", "vel_y", "vel_z"))
        state.append(
            {
                "id": canonical_coverage_sat_id(sat, source="runtime_snapshot", order_index=index),
                "lat": _number(sat.get("sat_lat", sat.get("lat"))),
                "lon": _number(sat.get("sat_lon", sat.get("lon"))),
                "alt_km": _number(sat.get("alt_km", _COVERAGE_ALT_DEFAULT_KM)),
                "vel": None if any(c is None for c in vel) else [float(c) for c in vel],
            }
        )
    return state


def _manifest(manifest: list | None) -> list[dict] | None:
    """Radio's normalisation: only the schema keys, ordered by ``order_index``."""
    if manifest is None:
        return None
    rows = [{k: row[k] for k in _MANIFEST_KEYS if k in row} for row in manifest]
    return sorted(rows, key=lambda row: row["order_index"])


def _geometry(request: dict) -> dict:
    """The effective grid, as Radio's ``coverage_config_hash`` states it: in bbox
    mode centre and span are null (ignored if sent); in centre-span mode bbox is
    null and a missing span is Radio's 500 km default."""
    bbox = request.get("bbox")
    if bbox is not None:
        return {
            "mode": "bbox",
            "center_lat": None,
            "center_lon": None,
            "span_km": None,
            "bbox": [float(v) for v in bbox],
            "step_km": float(request["step_km"]),
        }
    span = request.get("span_km")
    return {
        "mode": "center_span",
        "center_lat": float(request["center_lat"]),
        "center_lon": float(request["center_lon"]),
        "span_km": _COVERAGE_SPAN_DEFAULT_KM if span is None else float(span),
        "bbox": None,
        "step_km": float(request["step_km"]),
    }


def coverage_request_identity_v1(request: dict) -> str:
    """``"sha256:"`` + the SHA-256 of the canonical request identity (field map §2.1).

    ``request`` is the ``/jobs/coverage`` body as received. ``coverage_time`` is
    hashed exactly as sent (SQ-60), so call this before any time normalisation.
    The caller refuses a Walker request without ``coverage_time`` first
    (``coverage_time_invalid``); a missing one raises ``KeyError`` here.
    """
    rf = request["rf"]
    parsed = parse_rf_params(copy.deepcopy(rf), path_default_min_elevation_deg=10.0, collect_errors=True)
    earth_fixed = parsed.get("pointing_mode", "nadir") == "earth_fixed"
    payload = {
        "schema": COVERAGE_REQUEST_IDENTITY_SCHEMA,
        "rf": build_earth_fixed_rf_identity_v1(parsed),
        "walker_card": {k: _canonical(rf[k]) for k in _CARD_KEYS if k in rf},
        "geometry": _geometry(request),
        "evaluated_time": request["coverage_time"],
        "satellites": _satellite_state(request.get("satellites") or []),
        "configured_satellite_manifest": _manifest(request.get("configured_satellite_manifest")),
        "targets": _canonical(parsed.get("targets") or []) if earth_fixed else None,
        "cells": {k: _canonical(rf.get(k)) for k in _CELLS_KEYS} if "cells" in rf else None,
    }
    return "sha256:" + hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def build_coverage_receipt(request: dict, *, job_id: str, route: str) -> dict:
    """The receipt Radio returns in every owner-checked status of a Coverage job
    (field map §2), ``FAILED`` included. Built once, at admission, from the
    request body as received. The client builds the same dict from the request
    it sent and kept, with the 202's ``id`` and the route it posted to, and
    compares the two field by field."""
    return {
        "receipt_schema": COVERAGE_RECEIPT_SCHEMA,
        "job_id": job_id,
        "route": route,
        "client_request_id": request.get("client_request_id"),
        "evaluated_time": request["coverage_time"],
        "request_identity": coverage_request_identity_v1(request),
    }
