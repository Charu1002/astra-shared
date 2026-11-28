"""
tests/test_engine_client.py

Unit tests for engine_client.py.
Uses unittest.mock to avoid needing real engine services.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest
import requests
from astra_shared.clutter_config import ClutterConfigError

import engine_client
from engine_client import (
    LIVE_CATEGORY_GROUPS,
    _post_async,
    _rf_to_payload,
    constellation_access_report,
    constellation_pass_analysis,
    is_constellation_available,
    is_radio_available,
    radio_coverage,
    radio_footprint,
    radio_multibeam_cinr,
    radio_point_analysis,
    radio_point_analysis_bulk,
    radio_rf_log,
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
        resp.raise_for_status.side_effect = requests.HTTPError(response=resp)
    else:
        resp.raise_for_status.return_value = None
    return resp


def _versioned_rf(**fields):
    return {"rf_schema_version": 1, "clutter_mode": "disabled", **fields}


def _unversioned_rf(**fields):
    return {"rf_schema_version": 1, **fields}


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


def test_fallback_live_category_registry_does_not_expose_provider_group():
    ids = []
    for group in LIVE_CATEGORY_GROUPS:
        for option in group["options"]:
            ids.append(option["id"])
            assert set(option) == {"id", "name"}

    assert set(ids) == {52, 53, 15, 20, 21, 22, 100, 101, 102, 103, 104, 3, 18}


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
        with patch.object(requests.Session, "post") as mock_post:
            result = radio_footprint([], _versioned_rf(), -100.0, "2024-01-01T00:00:00")
            assert isinstance(result, dict)
            assert result.get("error") == "Radio engine HTTP routing is disabled"
            mock_post.assert_not_called()


def test_radio_coverage_reraises_clutter_config_error_without_engine_failure(monkeypatch):
    failures = []
    monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(engine_client, "is_radio_available", lambda: True)
    monkeypatch.setattr(engine_client, "record_engine_failure", lambda *args: failures.append(args))

    with pytest.raises(ClutterConfigError, match="clutter_mode"):
        radio_coverage([], _unversioned_rf())

    assert failures == []

    def test_radio_multibeam_cinr_returns_none(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", False)
        with patch.object(requests.Session, "post") as mock_post:
            result = radio_multibeam_cinr(0.0, 0.0, 550.0, [], {})
            assert result is None
            mock_post.assert_not_called()

    def test_radio_point_analysis_returns_none(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", False)
        with patch.object(requests.Session, "post") as mock_post:
            result = radio_point_analysis({"lat": 0, "lon": 0})
            assert result is None
            mock_post.assert_not_called()

    def test_radio_coverage_returns_none(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", False)
        with patch.object(requests.Session, "post") as mock_post:
            result = radio_coverage([], {})
            assert result is None
            mock_post.assert_not_called()

    def test_constellation_pass_analysis_returns_none(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", False)
        with patch.object(requests.Session, "post") as mock_post:
            result = constellation_pass_analysis({})
            assert result is None
            mock_post.assert_not_called()

    def test_constellation_access_report_returns_none(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", False)
        with patch.object(requests.Session, "post") as mock_post:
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
        post_resp, status_resp, result_resp = _async_sequence(job_id, {"footprints": expected_footprints})
        # radio_footprint calls is_radio_available() first, so the health GET must
        # be the first entry in the requests.get side_effect sequence.
        health_resp = _mock_response({"status": "ok"})

        with (
            patch.object(requests.Session, "post", return_value=post_resp),
            patch.object(requests.Session, "get", side_effect=[health_resp, status_resp, result_resp]),
        ):
            result = radio_footprint(
                satellites=[{"id": "1", "lat": 10.0, "lon": 20.0, "alt_km": 550.0}],
                rf_params=_versioned_rf(freq_hz=12e9, eirp_dbw=70.0),
                rx_power_threshold_dbm=-100.0,
                timestamp_iso="2024-01-01T00:00:00",
            )

        # radio_footprint returns the full engine response dict, not just the list.
        assert result.get("footprints") == expected_footprints

    def test_radio_footprint_request_error_returns_error_dict(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        health_resp = _mock_response({"status": "ok"})

        with (
            patch.object(requests.Session, "get", return_value=health_resp),
            patch.object(requests.Session, "post", side_effect=requests.ConnectionError("refused")),
        ):
            result = radio_footprint([], _versioned_rf(), -100.0, "2024-01-01T00:00:00")

        assert isinstance(result, dict)
        assert "error" in result

    def test_radio_footprint_http_500_returns_error_dict(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        health_resp = _mock_response({"status": "ok"})
        err_resp = _mock_response({}, status_code=500, ok=False)

        with (
            patch.object(requests.Session, "get", return_value=health_resp),
            patch.object(requests.Session, "post", return_value=err_resp),
        ):
            result = radio_footprint([], _versioned_rf(), -100.0, "2024-01-01T00:00:00")

        assert isinstance(result, dict)
        assert "error" in result


# ---------------------------------------------------------------------------
# Tests: radio_multibeam_cinr
# ---------------------------------------------------------------------------


class TestRadioMultibeamCinr:
    def test_radio_multibeam_cinr_defaults_to_ten_degree_mask(self, monkeypatch):
        """A caller without a mask must send the approved 10 degree default."""
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)
        captured_payload = {}

        def fake_post(url, json=None, **kwargs):
            captured_payload.update(json or {})
            return _mock_response({"id": "default-mask-job"})

        status_resp = _mock_response({"status": "COMPLETED", "result_ready": True, "progress_percent": 100})
        result_resp = _mock_response({"points": [], "bounds": {}})
        with (
            patch.object(requests.Session, "post", side_effect=fake_post),
            patch.object(requests.Session, "get", side_effect=[status_resp, result_resp]),
        ):
            radio_multibeam_cinr(0.0, 13.0, 35786.0, [{"target_lat": 0.0, "target_lon": 13.0}], _versioned_rf())

        assert captured_payload["min_el_deg"] == 10.0

    @pytest.mark.parametrize("min_el_deg", [0.0, 15.0, 37.5])
    def test_radio_multibeam_cinr_sends_minimum_elevation(self, monkeypatch, min_el_deg):
        """The selected multibeam elevation threshold must reach the engine."""
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)

        captured_payload = {}

        def fake_post(url, json=None, **kwargs):
            captured_payload.update(json or {})
            return _mock_response({"id": "min-el-job"})

        status_resp = _mock_response({"status": "COMPLETED", "result_ready": True, "progress_percent": 100})
        result_resp = _mock_response({"points": [], "bounds": {}})

        with (
            patch.object(requests.Session, "post", side_effect=fake_post),
            patch.object(requests.Session, "get", side_effect=[status_resp, result_resp]),
        ):
            radio_multibeam_cinr(
                sat_lat=0.0,
                sat_lon=13.0,
                sat_alt_km=35786.0,
                beams=[{"target_lat": 0.0, "target_lon": 13.0}],
                rf_params=_versioned_rf(),
                min_el_deg=min_el_deg,
            )

        assert captured_payload["min_el_deg"] == min_el_deg

    def test_radio_multibeam_cinr_success(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)

        job_id = "cinr-job-1"
        expected_points = [{"lat": 10.0, "lon": 20.0, "cinr_db": 15.0}]
        expected_bounds = {"lat_min": 0, "lat_max": 20, "lon_min": 10, "lon_max": 30}

        post_resp, status_resp, result_resp = _async_sequence(
            job_id, {"points": expected_points, "bounds": expected_bounds}
        )

        with (
            patch.object(requests.Session, "post", return_value=post_resp),
            patch.object(requests.Session, "get", side_effect=[status_resp, result_resp]),
        ):
            result = radio_multibeam_cinr(
                sat_lat=0.0,
                sat_lon=0.0,
                sat_alt_km=35786.0,
                beams=[{"lat": 10.0, "lon": 20.0}],
                rf_params=_versioned_rf(),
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
        with patch.object(requests.Session, "post", return_value=err_resp):
            result = radio_multibeam_cinr(0.0, 0.0, 550.0, [], _versioned_rf())

        assert result is None


# ---------------------------------------------------------------------------
# Tests: radio_point_analysis
# ---------------------------------------------------------------------------


class TestRadioPointAnalysis:
    def test_radio_point_analysis_success(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)

        expected = {"snr_db": 12.5, "eirp_dbw": 70.0}
        post_resp = _mock_response(expected)

        with patch.object(requests.Session, "post", return_value=post_resp):
            result = radio_point_analysis({"lat": 45.0, "lon": -90.0})

        assert result == expected

    def test_radio_point_analysis_failure_returns_none(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)

        with patch.object(requests.Session, "post", side_effect=requests.Timeout("timed out")):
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
        points = [{"lat": 10.0, "lon": 20.0, "rx": -80.0, "sat_id": "GEO"}]
        expected_bounds = {"west": 0.0, "south": -10.0, "east": 40.0, "north": 30.0}
        result_data = {"points": points, "bounds": expected_bounds}
        post_resp, status_resp, result_resp = _async_sequence(job_id, result_data)

        with (
            patch.object(requests.Session, "post", return_value=post_resp),
            patch.object(requests.Session, "get", side_effect=[status_resp, result_resp]),
        ):
            result = radio_coverage(
                satellites=[{"lat": 0.0, "lon": 0.0, "alt_km": 550.0}],
                rf_params=_versioned_rf(freq_hz=12e9),
                center_lat=10.0,
                center_lon=20.0,
                span_km=500.0,
                step_km=50.0,
            )

        assert result is not None
        pts, bounds = result
        assert pts == points
        assert bounds["south"] == -10.0


# ---------------------------------------------------------------------------
# Tests: constellation_pass_analysis
# ---------------------------------------------------------------------------


class TestConstellationPassAnalysis:
    def test_constellation_pass_analysis_success(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)

        expected = {"passes": [{"rise": "12:00", "set": "12:10"}]}
        post_resp = _mock_response(expected)

        with patch.object(requests.Session, "post", return_value=post_resp):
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

        with (
            patch.object(requests.Session, "post", return_value=post_resp),
            patch.object(requests.Session, "get", side_effect=[status_resp, result_resp]),
        ):
            result = constellation_access_report({"walker": "53/53/1"})

        assert result == expected


# ---------------------------------------------------------------------------
# Tests: health checks
# ---------------------------------------------------------------------------


class TestHealthChecks:
    def test_is_radio_available_true(self):
        ok_resp = _mock_response({"status": "ok"})
        with patch.object(requests.Session, "get", return_value=ok_resp):
            assert is_radio_available() is True

    def test_is_radio_available_false_connection_error(self):
        with patch.object(requests.Session, "get", side_effect=requests.ConnectionError("refused")):
            assert is_radio_available() is False

    def test_is_radio_available_false_bad_json(self):
        bad_resp = _mock_response({"status": "degraded"})
        with patch.object(requests.Session, "get", return_value=bad_resp):
            assert is_radio_available() is False

    def test_is_constellation_available_true(self):
        ok_resp = _mock_response({"status": "ok"})
        with patch.object(requests.Session, "get", return_value=ok_resp):
            assert is_constellation_available() is True

    def test_is_constellation_available_false(self):
        with patch.object(requests.Session, "get", side_effect=requests.ConnectionError("refused")):
            assert is_constellation_available() is False


def test_constellation_geo_positions_timeout_is_runtime_failure(monkeypatch):
    monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)

    with patch.object(requests.Session, "post", side_effect=requests.Timeout("slow")):
        with pytest.raises(engine_client.RadioRuntimeError) as exc:
            engine_client.constellation_geo_positions(
                [{"name": "GEO", "lon": 0.0}],
                "2026-01-01T00:00:00Z",
                ["2026-01-01T00:00:00Z"],
                client_sat_ids=["geo-slot-0"],
            )

    assert exc.value.codes == ["coverage_propagation_failed"]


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
            "system_noise_temp_k": 333.0,
            "bandwidth_hz": 123_000_000.0,
        }
        payload = _rf_to_payload(_versioned_rf(**rf_params))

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
        assert payload["system_noise_temp_k"] == 333.0
        assert payload["bandwidth_hz"] == 123_000_000.0
        assert "min_el_deg" not in payload
        assert "min_elevation_deg" not in payload

    def test_rf_to_payload_defaults(self):
        """Versioned rf_params should produce sensible defaults."""
        payload = _rf_to_payload(_versioned_rf())
        assert payload["eirp_dbw"] == 70.0
        assert abs(payload["frequency_ghz"] - 12.0) < 1e-6
        assert payload["antenna_model"] == "gaussian"
        assert payload["system_noise_temp_k"] == 290.0
        assert payload["bandwidth_hz"] is None

    def test_invalid_custom_antenna_is_rejected(self):
        with pytest.raises(ValueError, match="requires a valid custom_antenna payload"):
            _rf_to_payload(
                _versioned_rf(
                    **{
                        "antenna_model": "custom",
                        "custom_antenna": {
                            "validation": {
                                "is_valid": False,
                                "errors": ["no_pattern_loaded"],
                                "warnings": [],
                            }
                        },
                    }
                )
            )

    def test_valid_custom_antenna_is_preserved(self):
        custom_antenna = {
            "validation": {
                "is_valid": True,
                "errors": [],
                "warnings": [],
            }
        }

        payload = _rf_to_payload(
            _versioned_rf(
                **{
                    "antenna_model": "custom",
                    "custom_antenna": custom_antenna,
                }
            )
        )

        assert payload["antenna_model"] == "custom"
        assert payload["custom_antenna"] == custom_antenna

    def test_rf_to_payload_preserves_point_analysis_boundary_values(self):
        payload = _rf_to_payload(
            _versioned_rf(
                **{
                    "freq_hz": 42e9,
                    "min_el_deg": 30.0,
                    "atmospheric_mode": "itu_p618",
                    "availability_percent": 99.9,
                }
            )
        )

        assert payload["frequency_ghz"] == 42.0
        assert payload["min_el_deg"] == 30.0
        assert payload["atmospheric_mode"] == "itu_p618"
        assert payload["availability_percent"] == 99.9


# ---------------------------------------------------------------------------
# Tests: point analysis / RF log RF payload conversion
# ---------------------------------------------------------------------------


class TestPointAnalysisRfPayloadConversion:
    def test_point_analysis_bulk_sends_frequency_ghz_not_canonical_freq_hz(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)

        captured_payload = {}

        def fake_post(url, json=None, **kw):
            captured_payload.update(json or {})
            return _mock_response({"columns": [], "rows": []})

        health_resp = _mock_response({"status": "ok"})
        with (
            patch.object(requests.Session, "get", return_value=health_resp),
            patch.object(requests.Session, "post", side_effect=fake_post),
        ):
            radio_point_analysis_bulk(
                satellites=[],
                ground_lat_deg=12.0,
                ground_lon_deg=77.0,
                rf_params=_versioned_rf(freq_hz=42e9, min_el_deg=25.0),
            )

        rf_payload = captured_payload["rf_params"]
        assert rf_payload["frequency_ghz"] == 42.0
        assert "freq_hz" not in rf_payload
        assert rf_payload["min_el_deg"] == 25.0

    def test_rf_log_sends_frequency_ghz_not_canonical_freq_hz(self, monkeypatch):
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)

        captured_payload = {}

        def fake_post(url, json=None, **kw):
            captured_payload.update(json or {})
            return _mock_response({"id": "rf-log-job"})

        health_resp = _mock_response({"status": "ok"})
        status_resp = _mock_response({"status": "COMPLETED", "result_ready": True, "progress_percent": 100})
        result_resp = _mock_response({"columns": [], "rows": []})
        with (
            patch.object(requests.Session, "get", side_effect=[health_resp, status_resp, result_resp]),
            patch.object(requests.Session, "post", side_effect=fake_post),
        ):
            radio_rf_log(
                sat_data=[],
                ground_lat_deg=12.0,
                ground_lon_deg=77.0,
                rf_params=_versioned_rf(
                    **{
                        "freq_hz": 42e9,
                        "min_el_deg": 25.0,
                        "atmospheric_mode": "itu_p618",
                        "availability_percent": 99.9,
                    }
                ),
            )

        rf_payload = captured_payload["rf_params"]
        assert rf_payload["frequency_ghz"] == 42.0
        assert "freq_hz" not in rf_payload
        assert rf_payload["min_el_deg"] == 25.0
        assert rf_payload["atmospheric_mode"] == "itu_p618"
        assert captured_payload["availability_percent"] == 99.9


# ---------------------------------------------------------------------------
# Tests: _post_async timeout
# ---------------------------------------------------------------------------


class TestPostAsyncTimeout:
    def test_post_async_cancelled_raises_runtime_error(self, monkeypatch):
        """When _job_cancel is set, _post_async stops polling and raises RuntimeError."""
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)
        engine_client._job_cancel().set()  # pre-cancel so loop exits immediately

        job_id = "slow-job"
        post_resp = _mock_response({"id": job_id})
        running_resp = _mock_response({"status": "RUNNING", "progress_percent": 10})

        with (
            patch.object(requests.Session, "post", return_value=post_resp),
            patch.object(requests.Session, "get", return_value=running_resp),
            patch("time.monotonic", return_value=0.0),
            patch("time.sleep", return_value=None),
        ):
            with pytest.raises(RuntimeError, match="cancelled"):
                _post_async(
                    "http://localhost:8010",
                    "/jobs/footprint",
                    {},
                    max_wait=1,
                    poll_interval=0.0,
                )

    def test_post_async_sets_waiting_status_after_max_wait(self, monkeypatch):
        """After max_wait elapsed, _engine_status shows type='waiting' with elapsed time."""
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)
        engine_client.reset_http_retries()

        job_id = "slow-job"
        post_resp = _mock_response({"id": job_id})
        running_resp = _mock_response({"status": "RUNNING", "progress_percent": 10})

        # Set _job_cancel after first poll so the loop exits after one iteration
        def mock_get(*args, **kwargs):
            engine_client._job_cancel().set()
            return running_resp

        with (
            patch.object(requests.Session, "post", return_value=post_resp),
            patch.object(requests.Session, "get", side_effect=mock_get),
            # start=0.0, then elapsed call returns 200.0 (well past max_wait=1)
            patch("time.monotonic", side_effect=[0.0] + [200.0] * 10),
            patch("time.sleep", return_value=None),
        ):
            with pytest.raises(RuntimeError, match="cancelled"):
                _post_async(
                    "http://localhost:8010",
                    "/jobs/footprint",
                    {},
                    max_wait=1,
                    poll_interval=0.0,
                )

        status = engine_client._engine_status()
        assert status["type"] == "waiting"
        assert status["elapsed"] == 200


# ---------------------------------------------------------------------------
# Tests: _rf_to_payload CN params (system_noise_temp_k, bandwidth_hz)
# ---------------------------------------------------------------------------


class TestRfToPayloadCnParams:
    """Plan §9: _rf_to_payload includes system_noise_temp_k and bandwidth_hz."""

    def test_cn_params_present_with_explicit_values(self):
        """Both CN keys must appear in the payload when explicitly supplied."""
        rf_params = {
            "system_noise_temp_k": 350.0,
            "bandwidth_hz": 50e6,
        }
        payload = _rf_to_payload(_versioned_rf(**rf_params))

        assert "system_noise_temp_k" in payload, "system_noise_temp_k must be in payload"
        assert "bandwidth_hz" in payload, "bandwidth_hz must be in payload"
        assert payload["system_noise_temp_k"] == 350.0
        assert payload["bandwidth_hz"] == 50e6

    def test_cn_params_default_noise_temp_is_290(self):
        """When system_noise_temp_k is absent, default must be 290.0 K."""
        payload = _rf_to_payload(_versioned_rf())
        assert "system_noise_temp_k" in payload
        assert payload["system_noise_temp_k"] == 290.0

    def test_cn_params_bandwidth_hz_none_when_absent(self):
        """When bandwidth_hz is absent, payload must contain the key with value None."""
        payload = _rf_to_payload(_versioned_rf())
        assert "bandwidth_hz" in payload
        assert payload["bandwidth_hz"] is None

    def test_cn_params_non_default_noise_temp_value_matches(self):
        """The numeric value must match what was passed in, not always be 290."""
        rf_params = {"system_noise_temp_k": 420.0}
        payload = _rf_to_payload(_versioned_rf(**rf_params))
        assert payload["system_noise_temp_k"] == 420.0, (
            "Expected 420.0 but got default 290.0 — value not forwarded correctly"
        )


# ---------------------------------------------------------------------------
# Tests: radio_multibeam_cinr payload key names for CN params
# ---------------------------------------------------------------------------


class TestRadioMultibeamCinrCnPayload:
    """Plan §9: radio_multibeam_cinr sends system_noise_temp_k (not noise_temp_k) and bandwidth_hz."""

    def test_multibeam_cinr_sends_system_noise_temp_k_not_noise_temp_k(self, monkeypatch):
        """Payload must use canonical key system_noise_temp_k with the caller's value."""
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)

        captured_payload = {}

        def fake_post(url, json=None, **kw):
            captured_payload.update(json or {})
            return _mock_response({"id": "job-cn-1"})

        status_resp = _mock_response({"status": "COMPLETED", "result_ready": True, "progress_percent": 100})
        result_resp = _mock_response({"points": [], "bounds": {}})

        with (
            patch.object(requests.Session, "post", side_effect=fake_post),
            patch.object(requests.Session, "get", side_effect=[status_resp, result_resp]),
        ):
            radio_multibeam_cinr(
                sat_lat=0.0,
                sat_lon=0.0,
                sat_alt_km=35786.0,
                beams=[],
                rf_params=_versioned_rf(),
                system_noise_temp_k=375.0,
                bandwidth_hz=25e6,
            )

        assert "system_noise_temp_k" in captured_payload, "Payload must contain system_noise_temp_k"
        assert "noise_temp_k" not in captured_payload, "Payload must not emit deprecated noise_temp_k"
        assert captured_payload["system_noise_temp_k"] == 375.0, (
            f"Expected 375.0, got {captured_payload.get('system_noise_temp_k')}"
        )
        assert "bandwidth_hz" in captured_payload
        assert captured_payload["bandwidth_hz"] == 25e6

    def test_multibeam_cinr_bandwidth_hz_none_when_not_provided(self, monkeypatch):
        """When no bandwidth_hz is given, payload bandwidth_hz must be None."""
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)

        captured_payload = {}

        def fake_post(url, json=None, **kw):
            captured_payload.update(json or {})
            return _mock_response({"id": "job-cn-2"})

        status_resp = _mock_response({"status": "COMPLETED", "result_ready": True, "progress_percent": 100})
        result_resp = _mock_response({"points": [], "bounds": {}})

        with (
            patch.object(requests.Session, "post", side_effect=fake_post),
            patch.object(requests.Session, "get", side_effect=[status_resp, result_resp]),
        ):
            radio_multibeam_cinr(
                sat_lat=0.0,
                sat_lon=0.0,
                sat_alt_km=35786.0,
                beams=[],
                rf_params=_versioned_rf(),
            )

        assert captured_payload.get("bandwidth_hz") is None

    def test_multibeam_cinr_legacy_noise_temp_arg_maps_to_canonical_key(self, monkeypatch):
        """Older callers may pass noise_temp_k, but emitted payload must stay canonical."""
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)

        captured_payload = {}

        def fake_post(url, json=None, **kw):
            captured_payload.update(json or {})
            return _mock_response({"id": "job-legacy-noise-temp"})

        status_resp = _mock_response({"status": "COMPLETED", "result_ready": True, "progress_percent": 100})
        result_resp = _mock_response({"points": [], "bounds": {}})

        with (
            patch.object(requests.Session, "post", side_effect=fake_post),
            patch.object(requests.Session, "get", side_effect=[status_resp, result_resp]),
        ):
            radio_multibeam_cinr(
                sat_lat=0.0,
                sat_lon=0.0,
                sat_alt_km=35786.0,
                beams=[],
                rf_params=_versioned_rf(),
                noise_temp_k=365.0,
            )

        assert captured_payload["system_noise_temp_k"] == 365.0
        assert captured_payload["rf"]["system_noise_temp_k"] == 365.0
        assert "noise_temp_k" not in captured_payload


# ---------------------------------------------------------------------------
# Tests: radio_coverage payload includes CN params
# ---------------------------------------------------------------------------


class TestRadioCoverageCnPayload:
    """Plan §9: radio_coverage payload includes system_noise_temp_k and bandwidth_hz via _rf_to_payload."""

    def test_coverage_payload_includes_cn_params(self, monkeypatch):
        """rf dict inside coverage payload must contain system_noise_temp_k and bandwidth_hz."""
        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)

        captured_payload = {}

        def fake_post(url, json=None, **kw):
            captured_payload.update(json or {})
            return _mock_response({"id": "cov-cn-job"})

        status_resp = _mock_response({"status": "COMPLETED", "result_ready": True, "progress_percent": 100})
        result_resp = _mock_response({"points": [], "bounds": {}})

        with (
            patch.object(requests.Session, "post", side_effect=fake_post),
            patch.object(requests.Session, "get", side_effect=[status_resp, result_resp]),
        ):
            radio_coverage(
                satellites=[{"lat": 0.0, "lon": 0.0, "alt_km": 550.0}],
                rf_params=_versioned_rf(system_noise_temp_k=310.0, bandwidth_hz=10e6),
            )

        rf_payload = captured_payload.get("rf", {})
        assert "system_noise_temp_k" in rf_payload, "Coverage rf payload must include system_noise_temp_k"
        assert rf_payload["system_noise_temp_k"] == 310.0
        assert rf_payload.get("bandwidth_hz") == 10e6


# ---------------------------------------------------------------------------
# G09 (A0 plan §6.4): the wrapper x stage table
#
# One case per cell of the §6.4 table: what each Radio wrapper returns or raises at
# each failure stage, with the exact HTTP calls it makes (the health call counts).
# A change to a cell is a reviewed code change, so this pins the delivered behaviour.
# ---------------------------------------------------------------------------

from astra_shared.rf_schema import RfConfigError  # noqa: E402

from engine_client import (  # noqa: E402
    EngineInputError,
    RadioRuntimeError,
    RadioValidationError,
    radio_antenna_pattern,
    radio_atmospheric_attenuation,
)

HEALTH = ("GET", "/health")
STATUS = ("GET", "/jobs/j1/status")
RESULT = ("GET", "/jobs/j1/result")
RUNTIME_BODY = {
    "error": "earth_fixed_runtime_failed",
    "errors": [{"code": "coverage_propagation_failed", "field": None, "message": "x"}],
}
D = "D"  # {"error": "Radio engine request failed", "detail": str(exc)}


class _Resp:
    def __init__(self, status_code: int = 200, body=None):
        self.status_code = status_code
        self.ok = status_code < 400
        self._body = {} if body is None else body

    def json(self):
        return self._body

    def raise_for_status(self):
        if not self.ok:
            raise requests.HTTPError(f"{self.status_code} error", response=self)


class _ScriptedSession:
    """Answers each (method, path) from a script and records every call."""

    def __init__(self, script):
        self.script = script
        self.calls: list[tuple[str, str]] = []

    def _answer(self, method, url):
        path = "/" + url.split("://", 1)[-1].split("/", 1)[1]
        self.calls.append((method, path))
        answer = self.script(method, path)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def post(self, url, **_kwargs):
        return self._answer("POST", url)

    def get(self, url, **_kwargs):
        return self._answer("GET", url)


@pytest.fixture
def scripted(monkeypatch):
    """Install a scripted session; return a function that sets the script."""
    holder = {}
    monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(engine_client, "_session", lambda base_url: holder["session"])
    monkeypatch.setattr(engine_client, "time", MagicMock(monotonic=lambda: 0.0, sleep=lambda s: None))
    monkeypatch.setattr(engine_client, "_interruptible_sleep", lambda *a, **k: False)

    def install(script):
        holder["session"] = _ScriptedSession(script)
        return holder["session"]

    return install


SAT = {"id": "S1", "name": "S1", "lat": 0.0, "lon": 77.0, "alt_km": 550.0}
RF = {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": None}
BAD_RF = {"rf_schema_version": 99}  # local RfConfigError before any request
WRAPPERS = {
    "coverage": (lambda rf: radio_coverage([SAT], rf), "/jobs/coverage", False),
    "multibeam": (
        lambda rf: radio_multibeam_cinr(0.0, 77.0, 35786.0, [{"target_lat": 12.0, "target_lon": 77.0}], rf),
        "/jobs/multibeam-cinr",
        False,
    ),
    "scalar_point": (lambda rf: radio_point_analysis({"rf": rf}), "/jobs/point-analysis", False),
    "atmospheric": (
        lambda rf: radio_atmospheric_attenuation([0.0], [0.0], [30.0], 12e9),
        "/utils/atmospheric-attenuation",
        True,
    ),
    "rf_log": (lambda rf: radio_rf_log([{"id": "S1", "positions": []}], 0.0, 0.0, rf), "/jobs/rf-log", True),
    "bulk_point": (lambda rf: radio_point_analysis_bulk([SAT], 0.0, 0.0, rf), "/utils/point-analysis-bulk", True),
    "footprint": (lambda rf: radio_footprint([SAT], rf, -130.0, "2026-01-01T00:00:00Z"), "/jobs/footprint", True),
    "antenna_pattern": (lambda rf: radio_antenna_pattern(rf), "/utils/antenna-pattern", True),
}
ASYNC = {"coverage", "multibeam", "rf_log", "footprint"}
# Ten retries after the original POST by default. Honour configured test runs.
EXPECTED_COVERAGE_ATTEMPTS = int(os.environ.get("ENGINE_HTTP_MAX_RETRIES", "10")) + 1


def _script(path: str, *, submit=None, status=None, result=None):
    """A script: /health ok; the submit, status and result answers as given."""

    def script(method, request_path):
        if request_path == "/health":
            return _Resp(200, {"status": "ok"})
        if method == "POST" and request_path == path:
            return submit if submit is not None else _Resp(200, {"id": "j1"})
        if request_path == "/jobs/j1/status":
            return status
        if request_path == "/jobs/j1/result":
            return result
        raise AssertionError(f"unexpected call {method} {request_path}")

    return script


def _run(scripted, name, rf=RF):
    call, path, _health = WRAPPERS[name]
    session = scripted(_script(path, **_STAGE))
    try:
        outcome = call(rf)
    except BaseException as exc:  # noqa: BLE001 - the outcome under test
        outcome = exc
    return outcome, session.calls


def _check(outcome, calls, expected_outcome, expected_calls):
    if isinstance(expected_outcome, type):
        assert isinstance(outcome, expected_outcome), outcome
    elif expected_outcome == D:
        assert isinstance(outcome, dict) and outcome["error"] == "Radio engine request failed", outcome
        assert outcome["detail"]
    else:
        assert outcome is expected_outcome, outcome
    assert calls == expected_calls


def _prefix(name):
    _call, path, health = WRAPPERS[name]
    return ([HEALTH] if health else []), ("POST", path)


_STAGE: dict = {}


def _stage(**answers):
    _STAGE.clear()
    _STAGE.update(answers)


# Column 1: local config error. "—" for the three wrappers that send no parsed RF block.
LOCAL = {
    "coverage": (RfConfigError, []),
    "multibeam": (RfConfigError, []),
    "rf_log": (RfConfigError, [HEALTH]),
    "bulk_point": (RfConfigError, [HEALTH]),
    "footprint": (RfConfigError, [HEALTH]),
}


@pytest.mark.parametrize("name", list(LOCAL))
def test_g09_local_config_error_raises_before_any_request(scripted, name):
    _stage()
    outcome, calls = _run(scripted, name, rf=BAD_RF)
    _check(outcome, calls, *LOCAL[name])


@pytest.mark.parametrize("name", list(LOCAL))
def test_g09_local_clutter_error_raises_before_any_request(scripted, name):
    _stage()
    outcome, calls = _run(scripted, name, rf={"rf_schema_version": 1, "clutter_mode": "bogus"})
    _check(outcome, calls, ClutterConfigError, LOCAL[name][1])


# Column 2: untyped 400/422 at submit.
UNTYPED_SUBMIT = {
    "coverage": None,
    "multibeam": None,
    "scalar_point": None,
    "atmospheric": None,
    "rf_log": D,
    "bulk_point": D,
    "footprint": D,
    "antenna_pattern": D,
}


@pytest.mark.parametrize("status_code", [400, 422])
@pytest.mark.parametrize("name", list(WRAPPERS))
def test_g09_untyped_submit_rejection(scripted, name, status_code):
    _stage(submit=_Resp(status_code, {"error": "invalid_rf_config", "detail": "flat"}))
    outcome, calls = _run(scripted, name)
    health, post = _prefix(name)
    _check(outcome, calls, UNTYPED_SUBMIT[name], [*health, post])


# Column 3: typed 400 at submit, for every wrapper.
TYPED = [
    (400, "invalid_numeric_input", EngineInputError),
    (422, "invalid_numeric_input", EngineInputError),
    (400, "invalid_custom_antenna", EngineInputError),
    (422, "invalid_custom_antenna", EngineInputError),
    (400, "request_validation_failed", RadioValidationError),
    (400, "invalid_clutter_config", ClutterConfigError),
]


@pytest.mark.parametrize(("status_code", "code", "cls"), TYPED)
@pytest.mark.parametrize("name", list(WRAPPERS))
def test_g09_typed_submit_rejection_raises(scripted, name, status_code, code, cls):
    body = {"error": code, "detail": "named field", "errors": [{"code": "eirp_invalid", "field": "eirp"}]}
    _stage(submit=_Resp(status_code, body))
    outcome, calls = _run(scripted, name)
    health, post = _prefix(name)
    _check(outcome, calls, cls, [*health, post])
    if cls is EngineInputError:
        assert outcome.envelope["error"] == code
        assert outcome.status_code == status_code
    elif cls is RadioValidationError:
        assert outcome.codes == ["eirp_invalid"]
        assert not isinstance(outcome, EngineInputError)


# Column 4: a generic FAILED job (no runtime envelope); the client then fetches
# /result, which carries Radio's typed 500.
GENERIC_FAILED = {
    "coverage": RadioRuntimeError,
    "multibeam": None,
    "rf_log": RadioRuntimeError,
    "footprint": D,
}


@pytest.mark.parametrize("name", list(GENERIC_FAILED))
def test_g09_generic_failed_job_reads_the_result(scripted, name):
    _stage(status=_Resp(200, {"status": "FAILED"}), result=_Resp(500, RUNTIME_BODY))
    outcome, calls = _run(scripted, name)
    health, post = _prefix(name)
    _check(outcome, calls, GENERIC_FAILED[name], [*health, post, STATUS, RESULT])
    if GENERIC_FAILED[name] is RadioRuntimeError:
        assert outcome.codes == ["coverage_propagation_failed"]


def test_g09_untyped_failed_job_is_a_generic_job_failure(scripted):
    # FAILED with an untyped /result: the client names a generic job failure.
    _stage(status=_Resp(200, {"status": "FAILED"}), result=_Resp(500, {"error": "boom"}))
    outcome, calls = _run(scripted, "coverage")
    assert isinstance(outcome, RadioRuntimeError) and outcome.codes == ["engine_job_failed"]
    assert calls == [("POST", "/jobs/coverage"), STATUS, RESULT]


@pytest.mark.parametrize("name", sorted(ASYNC))
def test_g09_failed_status_with_validation_raises_without_reading_result(scripted, name):
    envelope = {
        "error": "request_validation_failed",
        "status": 422,
        "errors": [{"code": "eirp_invalid", "field": "eirp"}],
    }
    _stage(
        status=_Resp(200, {"status": "FAILED", "error_envelope": envelope}),
        result=_Resp(400, {"error": "invalid_numeric_input", "detail": "different error on result"}),
    )
    outcome, calls = _run(scripted, name)
    health, post = _prefix(name)
    assert type(outcome) is RadioValidationError, outcome
    assert outcome.codes == ["eirp_invalid"]
    assert calls == [*health, post, STATUS]


@pytest.mark.parametrize("name", sorted(ASYNC))
def test_g09_failed_status_with_flat_numeric_result_raises_input_error(scripted, name):
    _stage(
        status=_Resp(200, {"status": "FAILED"}),
        result=_Resp(400, {"error": "invalid_numeric_input", "detail": "non-finite numeric field"}),
    )
    outcome, calls = _run(scripted, name)
    health, post = _prefix(name)
    assert type(outcome) is EngineInputError, outcome
    assert outcome.envelope["error"] == "invalid_numeric_input"
    assert outcome.status_code == 400
    assert calls == [*health, post, STATUS, RESULT]


# Column 5: the status or result GET fails.
GET_FAILS = {"coverage": None, "multibeam": None, "rf_log": D, "footprint": D}


@pytest.mark.parametrize("name", list(GET_FAILS))
@pytest.mark.parametrize("where", ["status", "result"])
def test_g09_status_or_result_http_error(scripted, name, where):
    if where == "status":
        _stage(status=_Resp(500, {"error": "boom"}))
    else:
        _stage(status=_Resp(200, {"status": "COMPLETED", "result_ready": True}), result=_Resp(500, {"error": "boom"}))
    outcome, calls = _run(scripted, name)
    health, post = _prefix(name)
    tail = [STATUS] if where == "status" else [STATUS, RESULT]
    _check(outcome, calls, GET_FAILS[name], [*health, post, *tail])


@pytest.mark.parametrize("name", list(GET_FAILS))
@pytest.mark.parametrize("exc", [requests.exceptions.ConnectionError, requests.exceptions.Timeout])
@pytest.mark.parametrize("where", ["status", "result"])
def test_g09_status_or_result_connection_failure(scripted, name, exc, where):
    if where == "status":
        _stage(status=exc("down"))
        tail = [STATUS]
    else:
        _stage(status=_Resp(200, {"status": "COMPLETED", "result_ready": True}), result=exc("down"))
        tail = [STATUS, RESULT]
    outcome, calls = _run(scripted, name)
    health, post = _prefix(name)
    if name == "coverage":
        _check(outcome, calls, None, [post, *tail] * EXPECTED_COVERAGE_ATTEMPTS)
    else:
        _check(outcome, calls, GET_FAILS[name], [*health, post, *tail])


# Column 6: a typed runtime failure. Async: the EarthFixedRuntimeError envelope on
# /status, before any /result call. Sync: Radio's typed 500 body.
TYPED_RUNTIME = {
    "coverage": RadioRuntimeError,
    "multibeam": None,
    "scalar_point": None,
    "atmospheric": None,
    "rf_log": RadioRuntimeError,
    "bulk_point": RadioRuntimeError,
    "footprint": D,
    "antenna_pattern": D,
}


@pytest.mark.parametrize("name", list(TYPED_RUNTIME))
def test_g09_typed_runtime_failure(scripted, name):
    health, post = _prefix(name)
    if name in ASYNC:
        _stage(status=_Resp(200, {"status": "FAILED", "error_envelope": RUNTIME_BODY}))
        expected_calls = [*health, post, STATUS]
    else:
        _stage(submit=_Resp(500, RUNTIME_BODY))
        expected_calls = [*health, post]
    outcome, calls = _run(scripted, name)
    _check(outcome, calls, TYPED_RUNTIME[name], expected_calls)


# Column 7: a transport error, or an untyped (flat) 5xx, at submit.
TRANSPORT = {
    "coverage": None,
    "multibeam": None,
    "scalar_point": None,
    "atmospheric": None,
    "rf_log": D,
    "bulk_point": D,
    "footprint": D,
    "antenna_pattern": D,
}


@pytest.mark.parametrize("name", list(TRANSPORT))
@pytest.mark.parametrize("exc", [requests.exceptions.ConnectionError, requests.exceptions.Timeout])
def test_g09_transport_error_at_submit(scripted, name, exc):
    _stage(submit=exc("down"))
    outcome, calls = _run(scripted, name)
    health, post = _prefix(name)
    posts = EXPECTED_COVERAGE_ATTEMPTS if name == "coverage" else 1
    _check(outcome, calls, TRANSPORT[name], [*health, *[post] * posts])


@pytest.mark.parametrize("name", list(TRANSPORT))
def test_g09_flat_5xx_at_submit(scripted, name):
    _stage(submit=_Resp(500, {"error": "proxy error"}))
    outcome, calls = _run(scripted, name)
    health, post = _prefix(name)
    _check(outcome, calls, TRANSPORT[name], [*health, post])


def test_g09_multibeam_client_turns_none_into_a_runtime_error(monkeypatch):
    import multibeam_cinr_client

    monkeypatch.setattr(multibeam_cinr_client, "_radio_multibeam_cinr_http", lambda **kwargs: None)
    with pytest.raises(RuntimeError, match="requires the radio engine"):
        multibeam_cinr_client.compute_multibeam_cinr_grid(
            0.0, 77.0, 35786.0, [{"target_lat": 12.0, "target_lon": 77.0}]
        )
