"""
tests/test_engine_client.py

Unit tests for engine_client.py.
Uses unittest.mock to avoid needing real engine services.
"""
from __future__ import annotations

import json
import time
import unittest
from unittest.mock import MagicMock, patch, call

import pytest
import requests

import engine_client
from engine_client import (
    _rf_to_payload,
    _post_async,
    radio_footprint,
    radio_multibeam_cinr,
    radio_point_analysis,
    radio_coverage,
    constellation_pass_analysis,
    constellation_access_report,
    is_radio_available,
    is_constellation_available,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _mock_response(json_data: dict, status_code: int = 200, ok: bool = True):
    """Build a mock requests.Response."""
    resp = MagicMock()
    resp.status_code = status_code
    resp.ok = ok
    resp.json.return_value = json_data
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(
            response=resp
        )
    else:
        resp.raise_for_status.return_value = None
    return resp


def _async_sequence(job_id: str, result_data: dict):
    """
    Return a list of mock responses for a typical async job sequence:
      POST -> {"id": job_id}
      GET status -> {"status": "COMPLETED", "result_ready": True}
      GET result -> result_data
    """
    post_resp = _mock_response({"id": job_id})
    status_resp = _mock_response({"status": "COMPLETED", "result_ready": True, "progress_percent": 100})
    result_resp = _mock_response(result_data)
    return post_resp, status_resp, result_resp


# ---------------------------------------------------------------------------
# Tests: USE_ENGINE_HTTP=False (default) → all return None without HTTP
# ---------------------------------------------------------------------------

class TestUseEngineHttpFalse:
    """When USE_ENGINE_HTTP is False, most client functions return None immediately.

    Exception: radio_footprint always returns a dict (either results or an error
    description), so when disabled it returns an error dict instead of None.
    """

    def test_radio_footprint_disabled_returns_error_dict(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", False)
        with patch("requests.post") as mock_post:
            result = radio_footprint([], {}, -100.0, "2024-01-01T00:00:00")
            assert isinstance(result, dict)
            assert result.get("error") == "Radio engine HTTP routing is disabled"
            mock_post.assert_not_called()

    def test_radio_multibeam_cinr_returns_none(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", False)
        with patch("requests.post") as mock_post:
            result = radio_multibeam_cinr(0.0, 0.0, 550.0, [], {})
            assert result is None
            mock_post.assert_not_called()

    def test_radio_point_analysis_returns_none(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", False)
        with patch("requests.post") as mock_post:
            result = radio_point_analysis({"lat": 0, "lon": 0})
            assert result is None
            mock_post.assert_not_called()

    def test_radio_coverage_returns_none(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", False)
        with patch("requests.post") as mock_post:
            result = radio_coverage([], {})
            assert result is None
            mock_post.assert_not_called()

    def test_constellation_pass_analysis_returns_none(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", False)
        with patch("requests.post") as mock_post:
            result = constellation_pass_analysis({})
            assert result is None
            mock_post.assert_not_called()

    def test_constellation_access_report_returns_none(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", False)
        with patch("requests.post") as mock_post:
            result = constellation_access_report({})
            assert result is None
            mock_post.assert_not_called()


# ---------------------------------------------------------------------------
# Tests: radio_footprint
# ---------------------------------------------------------------------------

class TestRadioFootprint:

    def test_radio_footprint_success(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)

        job_id = "fp-job-1"
        expected_footprints = [{"sat_id": "1", "contour": [[0, 0], [1, 1]]}]
        post_resp, status_resp, result_resp = _async_sequence(
            job_id, {"footprints": expected_footprints}
        )
        # radio_footprint calls is_radio_available() first, so the health GET must
        # be the first entry in the requests.get side_effect sequence.
        health_resp = _mock_response({"status": "ok"})

        with patch("requests.post", return_value=post_resp), \
             patch("requests.get", side_effect=[health_resp, status_resp, result_resp]):
            result = radio_footprint(
                satellites=[{"id": "1", "lat": 10.0, "lon": 20.0, "alt_km": 550.0}],
                rf_params={"freq_hz": 12e9, "eirp_dbw": 70.0},
                rx_power_threshold_dbm=-100.0,
                timestamp_iso="2024-01-01T00:00:00",
            )

        # radio_footprint returns the full engine response dict, not just the list.
        assert result.get("footprints") == expected_footprints

    def test_radio_footprint_request_error_returns_error_dict(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        health_resp = _mock_response({"status": "ok"})

        with patch("requests.get", return_value=health_resp), \
             patch("requests.post", side_effect=requests.ConnectionError("refused")):
            result = radio_footprint([], {}, -100.0, "2024-01-01T00:00:00")

        assert isinstance(result, dict)
        assert "error" in result

    def test_radio_footprint_http_500_returns_error_dict(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        health_resp = _mock_response({"status": "ok"})
        err_resp = _mock_response({}, status_code=500, ok=False)

        with patch("requests.get", return_value=health_resp), \
             patch("requests.post", return_value=err_resp):
            result = radio_footprint([], {}, -100.0, "2024-01-01T00:00:00")

        assert isinstance(result, dict)
        assert "error" in result


# ---------------------------------------------------------------------------
# Tests: radio_multibeam_cinr
# ---------------------------------------------------------------------------

class TestRadioMultibeamCinr:

    def test_radio_multibeam_cinr_success(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)

        job_id = "cinr-job-1"
        expected_points = [{"lat": 10.0, "lon": 20.0, "cinr_db": 15.0}]
        expected_bounds = {"lat_min": 0, "lat_max": 20, "lon_min": 10, "lon_max": 30}

        post_resp, status_resp, result_resp = _async_sequence(
            job_id, {"points": expected_points, "bounds": expected_bounds}
        )

        with patch("requests.post", return_value=post_resp), \
             patch("requests.get", side_effect=[status_resp, result_resp]):
            result = radio_multibeam_cinr(
                sat_lat=0.0, sat_lon=0.0, sat_alt_km=35786.0,
                beams=[{"lat": 10.0, "lon": 20.0}],
                rf_params={},
                eirp_dbw=70.0,
                freq_hz=12e9,
                antenna_model="gaussian",
                beamwidth_deg=4.5,
            )

        assert result is not None
        points, bounds = result
        assert points == expected_points
        assert bounds == expected_bounds

    def test_radio_multibeam_cinr_failure_returns_none(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)

        err_resp = _mock_response({}, status_code=500, ok=False)
        with patch("requests.post", return_value=err_resp):
            result = radio_multibeam_cinr(0.0, 0.0, 550.0, [], {})

        assert result is None


# ---------------------------------------------------------------------------
# Tests: radio_point_analysis
# ---------------------------------------------------------------------------

class TestRadioPointAnalysis:

    def test_radio_point_analysis_success(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)

        expected = {"snr_db": 12.5, "eirp_dbw": 70.0}
        post_resp = _mock_response(expected)

        with patch("requests.post", return_value=post_resp):
            result = radio_point_analysis({"lat": 45.0, "lon": -90.0})

        assert result == expected

    def test_radio_point_analysis_failure_returns_none(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)

        with patch("requests.post", side_effect=requests.Timeout("timed out")):
            result = radio_point_analysis({"lat": 45.0, "lon": -90.0})

        assert result is None


# ---------------------------------------------------------------------------
# Tests: radio_coverage
# ---------------------------------------------------------------------------

class TestRadioCoverage:

    def test_radio_coverage_success(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)

        job_id = "cov-job-1"
        points = [{"lat": 10.0, "lon": 20.0, "snr_db": 8.0}]
        result_data = {
            "points": points,
            "bounds_lat_min": -10.0,
            "bounds_lat_max": 30.0,
            "bounds_lon_min": 0.0,
            "bounds_lon_max": 40.0,
        }
        post_resp, status_resp, result_resp = _async_sequence(job_id, result_data)

        with patch("requests.post", return_value=post_resp), \
             patch("requests.get", side_effect=[status_resp, result_resp]):
            result = radio_coverage(
                satellites=[{"lat": 0.0, "lon": 0.0, "alt_km": 550.0}],
                rf_params={"freq_hz": 12e9},
                center_lat=10.0, center_lon=20.0,
                span_km=500.0, step_km=50.0,
            )

        assert result is not None
        pts, bounds = result
        assert pts == points
        assert bounds["bounds_lat_min"] == -10.0


# ---------------------------------------------------------------------------
# Tests: constellation_pass_analysis
# ---------------------------------------------------------------------------

class TestConstellationPassAnalysis:

    def test_constellation_pass_analysis_success(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)

        expected = {"passes": [{"rise": "12:00", "set": "12:10"}]}
        post_resp = _mock_response(expected)

        with patch("requests.post", return_value=post_resp):
            result = constellation_pass_analysis({"gs_lat": 45.0, "gs_lon": -90.0})

        assert result == expected


# ---------------------------------------------------------------------------
# Tests: constellation_access_report
# ---------------------------------------------------------------------------

class TestConstellationAccessReport:

    def test_constellation_access_report_success(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)

        job_id = "acc-job-1"
        expected = {"report": {"total_passes": 42, "coverage_pct": 95.0}}
        post_resp, status_resp, result_resp = _async_sequence(job_id, expected)

        with patch("requests.post", return_value=post_resp), \
             patch("requests.get", side_effect=[status_resp, result_resp]):
            result = constellation_access_report({"walker": "53/53/1"})

        assert result == expected


# ---------------------------------------------------------------------------
# Tests: health checks
# ---------------------------------------------------------------------------

class TestHealthChecks:

    def test_is_radio_available_true(self):
        ok_resp = _mock_response({"status": "ok"})
        with patch("requests.get", return_value=ok_resp):
            assert is_radio_available() is True

    def test_is_radio_available_false_connection_error(self):
        with patch("requests.get", side_effect=requests.ConnectionError("refused")):
            assert is_radio_available() is False

    def test_is_radio_available_false_bad_json(self):
        bad_resp = _mock_response({"status": "degraded"})
        with patch("requests.get", return_value=bad_resp):
            assert is_radio_available() is False

    def test_is_constellation_available_true(self):
        ok_resp = _mock_response({"status": "ok"})
        with patch("requests.get", return_value=ok_resp):
            assert is_constellation_available() is True

    def test_is_constellation_available_false(self):
        with patch("requests.get", side_effect=requests.ConnectionError("refused")):
            assert is_constellation_available() is False


# ---------------------------------------------------------------------------
# Tests: _rf_to_payload key mapping
# ---------------------------------------------------------------------------

class TestRfToPayload:

    def test_rf_to_payload_mapping(self):
        rf_params = {
            "eirp_dbw": 75.0,
            "rx_gain_dbi": 5.0,
            "freq_hz": 20e9,
            "antenna_model": "phased_array",
            "beamwidth_deg": 2.0,
            "max_gain_dbi": 35.0,
            "ln_db": -25.0,
            "ellipticity_ratio": 1.2,
            "aperture_radius_m": 0.5,
            "num_elements_x": 16,
            "num_elements_y": 16,
            "spacing_wl": 0.6,
            "element_exponent": 1.5,
            "additional_losses_db": 1.0,
            "polarization_loss_db": 0.5,
        }
        payload = _rf_to_payload(rf_params)

        assert payload["eirp_dbw"] == 75.0
        assert payload["rx_gain_dbi"] == 5.0
        assert abs(payload["frequency_ghz"] - 20.0) < 1e-6
        assert payload["antenna_model"] == "phased_array"
        assert payload["beamwidth_deg"] == 2.0
        assert payload["max_gain_dbi"] == 35.0
        assert payload["ln_db"] == -25.0
        assert payload["ellipticity_ratio"] == 1.2
        assert payload["aperture_radius_m"] == 0.5
        assert payload["num_elements_x"] == 16
        assert payload["num_elements_y"] == 16
        assert payload["spacing_wl"] == 0.6
        assert payload["element_exponent"] == 1.5
        assert payload["additional_losses_db"] == 1.0
        assert payload["polarization_loss_db"] == 0.5

    def test_rf_to_payload_defaults(self):
        """Empty rf_params should produce sensible defaults."""
        payload = _rf_to_payload({})
        assert payload["eirp_dbw"] == 70.0
        assert abs(payload["frequency_ghz"] - 12.0) < 1e-6
        assert payload["antenna_model"] == "gaussian"


# ---------------------------------------------------------------------------
# Tests: _post_async timeout
# ---------------------------------------------------------------------------

class TestPostAsyncTimeout:

    def test_post_async_timeout(self, monkeypatch):
        """When polling never completes, _post_async raises TimeoutError."""
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)

        job_id = "timeout-job"
        post_resp = _mock_response({"id": job_id})
        # Always return RUNNING status
        running_resp = _mock_response({"status": "RUNNING", "progress_percent": 10})

        with patch("requests.post", return_value=post_resp), \
             patch("requests.get", return_value=running_resp), \
             patch("time.monotonic", side_effect=[0.0, 200.0, 200.0]):
            with pytest.raises(TimeoutError):
                _post_async(
                    "http://localhost:8010",
                    "/jobs/footprint",
                    {},
                    max_wait=0.001,
                    poll_interval=0.0,
                )
