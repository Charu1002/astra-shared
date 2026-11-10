"""Tests for the UI multibeam CINR compatibility wrapper."""

from __future__ import annotations

from unittest.mock import patch

import multibeam_cinr_client


def test_legacy_noise_temp_k_alias_flows_to_system_noise_temp_k() -> None:
    captured = {}

    def fake_radio_multibeam_cinr(**kwargs):
        captured.update(kwargs)
        return [], {}

    with patch.object(multibeam_cinr_client, "_radio_multibeam_cinr_http", side_effect=fake_radio_multibeam_cinr):
        multibeam_cinr_client.compute_multibeam_cinr_grid(
            sat_lat=0.0,
            sat_lon=77.0,
            sat_alt_km=35786.0,
            beams=[{"label": "B1", "target_lat": 12.0, "target_lon": 77.0, "freq_group": 1}],
            noise_temp_k=366.0,
            bandwidth_hz=25e6,
        )

    assert captured["system_noise_temp_k"] == 366.0
    assert captured["rf_params"]["system_noise_temp_k"] == 366.0
    assert captured["bandwidth_hz"] == 25e6
    assert captured["rf_params"]["bandwidth_hz"] == 25e6


def test_client_defaults_to_ten_degree_mask() -> None:
    captured = {}

    def fake_radio_multibeam_cinr(**kwargs):
        captured.update(kwargs)
        return [], {}

    with patch.object(multibeam_cinr_client, "_radio_multibeam_cinr_http", side_effect=fake_radio_multibeam_cinr):
        multibeam_cinr_client.compute_multibeam_cinr_grid(
            sat_lat=0.0,
            sat_lon=77.0,
            sat_alt_km=35786.0,
            beams=[{"label": "B1", "target_lat": 12.0, "target_lon": 77.0, "freq_group": 1}],
        )

    assert captured["min_el_deg"] == 10.0
