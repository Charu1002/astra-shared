"""Multibeam clutter parity: the client half (spec sec 8 item 7, D-6).

`multibeam_cinr_client` computes nothing.  It builds an rf_params dict and
posts it.  So a clutter callable handed to it can never be applied, and the
only way clutter reaches the run is as fields in that dict.  Before this
change the dict had no clutter key at all, so every multibeam request over
HTTP asked for clutter to be off, whatever the user had selected, and the
engine-side fix alone left the grid at 0 dB.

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
        clutter_enable=True,
        clutter_values={"50": 12.5},
        clutter_fallback=3.0,
    )
    rf = captured["rf_params"]
    assert rf["clutter_enable"] is True
    assert rf["clutter_values"] == {"50": 12.5}
    assert rf["clutter_fallback"] == 3.0


def test_client_defaults_to_clutter_disabled():
    rf = _capture()["rf_params"]
    assert rf["clutter_enable"] is False


def test_a_callable_alone_does_not_enable_clutter():
    """The regression that made HTTP multibeam silently uncluttered.

    A caller that passes only clutter_func gets a request with clutter off.
    That is the honest outcome — the callable cannot cross HTTP — and it must
    stay visible in the request rather than look enabled.
    """
    rf = _capture(clutter_func=lambda lat, lon, elevation_deg=None: (12.5, "Built-up"))["rf_params"]
    assert rf["clutter_enable"] is False


def test_the_wire_payload_carries_clutter_to_the_engine():
    """The fields must survive the payload builder, not just the client dict."""
    rf = _capture(
        clutter_enable=True,
        clutter_values={"50": 12.5},
        clutter_fallback=3.0,
    )["rf_params"]

    payload = engine_client._rf_to_payload(rf)

    assert payload["clutter_enable"] is True
    assert payload["clutter_values"] == {"50": 12.5}
    assert payload["clutter_fallback"] == 3.0
