"""Multibeam clutter parity: the client half (spec sec 8 item 7, D-6).

`multibeam_cinr_client` computes nothing.  It builds an rf_params dict and
posts it. The only way clutter reaches the run is through the versioned
clutter RF fields in that dict.

These tests start from the client, not from a hand-built payload: a payload
written by hand in a test is exactly the thing that was missing in production.
"""

from __future__ import annotations

from unittest.mock import patch

import engine_client
import multibeam_cinr_client

_BEAMS = [{"label": "B1", "target_lat": 12.0, "target_lon": 77.0, "freq_group": 1}]


def _capture(**clutter_kwargs) -> dict:
    captured: dict = {}

    def fake_http(**kwargs):
        captured.update(kwargs)
        return [], {}

    with patch.object(multibeam_cinr_client, "_radio_multibeam_cinr_http", side_effect=fake_http):
        multibeam_cinr_client.compute_multibeam_cinr_grid(
            sat_lat=0.0,
            sat_lon=77.0,
            sat_alt_km=35786.0,
            beams=_BEAMS,
            **clutter_kwargs,
        )
    return captured


def test_client_sends_the_clutter_configuration():
    captured = _capture(
        clutter_mode="worldcover_p2108_p833",
        clutter_percentile=80.0,
    )
    rf = captured["rf_params"]
    assert rf["rf_schema_version"] == 1
    assert rf["clutter_mode"] == "worldcover_p2108_p833"
    assert rf["clutter_percentile"] == 80.0


def test_client_defaults_to_clutter_disabled():
    rf = _capture()["rf_params"]
    assert rf["rf_schema_version"] == 1
    assert rf["clutter_mode"] == "disabled"
    assert rf["clutter_percentile"] == 50.0


def test_client_does_not_accept_a_local_clutter_callable():
    import inspect

    assert "clutter_func" not in inspect.signature(multibeam_cinr_client.compute_multibeam_cinr_grid).parameters


def test_the_wire_payload_carries_clutter_to_the_engine():
    """The fields must survive the payload builder, not just the client dict."""
    rf = _capture(
        clutter_mode="worldcover_p2108_p833",
        clutter_percentile=80.0,
    )["rf_params"]

    payload = engine_client._rf_to_payload(rf)

    assert payload["rf_schema_version"] == 1
    assert payload["clutter_mode"] == "worldcover_p2108_p833"
    assert payload["clutter_percentile"] == 80.0
