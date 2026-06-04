#!/usr/bin/env python3
"""
Unit tests for live coverage session tracking functionality.

Tests the session state management for continuous RF logging
during live satellite coverage mode.
"""

import datetime as dt
import json
from unittest.mock import patch

import pytest

# Import the Flask app for testing
import satellite_planner as sp


class TestLiveSessionGlobals:
    """Tests for live session global state variables."""

    def test_initial_state_inactive(self):
        """Verify session is inactive at startup."""
        # Reset globals to initial state
        sp.LIVE_SESSION_ACTIVE = False
        sp.LIVE_SESSION_START = None
        sp.LIVE_SESSION_DURATION = 0.0

        assert sp.LIVE_SESSION_ACTIVE is False
        assert sp.LIVE_SESSION_START is None
        assert sp.LIVE_SESSION_DURATION == 0.0

    def test_session_activation(self):
        """Test session can be activated with proper values."""
        sp.LIVE_SESSION_ACTIVE = True
        sp.LIVE_SESSION_START = dt.datetime.now(dt.timezone.utc)
        sp.LIVE_SESSION_DURATION = 3600.0  # 1 hour

        assert sp.LIVE_SESSION_ACTIVE is True
        assert sp.LIVE_SESSION_START is not None
        assert sp.LIVE_SESSION_DURATION == 3600.0

    def test_session_deactivation(self):
        """Test session can be deactivated."""
        sp.LIVE_SESSION_ACTIVE = True
        sp.LIVE_SESSION_START = dt.datetime.now(dt.timezone.utc)

        # Deactivate
        sp.LIVE_SESSION_ACTIVE = False

        assert sp.LIVE_SESSION_ACTIVE is False
        # START should remain for elapsed time calculation
        assert sp.LIVE_SESSION_START is not None


class TestStopRecordingEndpoint:
    """Tests for the /stop_recording endpoint."""

    @pytest.fixture
    def client(self):
        """Create test client."""
        sp.APP.config["TESTING"] = True
        with sp.APP.test_client() as client:
            yield client

    def test_stop_recording_deactivates_session(self, client):
        """Test that POST /stop_recording sets LIVE_SESSION_ACTIVE to False."""
        # Setup: activate session
        sp.LIVE_SESSION_ACTIVE = True
        sp.LIVE_SESSION_START = dt.datetime.now(dt.timezone.utc)
        sp.LIVE_SESSION_DURATION = 3600.0

        # Call endpoint
        response = client.post("/stop_recording")

        assert response.status_code == 200
        assert sp.LIVE_SESSION_ACTIVE is False

    def test_stop_recording_returns_elapsed_time(self, client):
        """Test that stop_recording returns elapsed seconds."""
        # Setup: activate session 10 seconds ago
        sp.LIVE_SESSION_ACTIVE = True
        sp.LIVE_SESSION_START = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=10)
        sp.LIVE_SESSION_DURATION = 3600.0

        response = client.post("/stop_recording")
        data = json.loads(response.data)

        assert data["stopped"] is True
        assert data["elapsed_seconds"] >= 10  # At least 10 seconds

    def test_stop_recording_when_already_stopped(self, client):
        """Test stop_recording when session is already inactive."""
        sp.LIVE_SESSION_ACTIVE = False
        sp.LIVE_SESSION_START = None

        response = client.post("/stop_recording")
        data = json.loads(response.data)

        assert response.status_code == 200
        assert data["stopped"] is True
        assert data["was_active"] is False


class TestPollSessionTracking:
    """Tests for session tracking in the /poll endpoint."""

    @pytest.fixture
    def client(self):
        """Create test client."""
        sp.APP.config["TESTING"] = True
        with sp.APP.test_client() as client:
            yield client

    def test_poll_returns_session_status_for_live_mode(self, client):
        """Test that /poll returns session_active for live mode."""
        # Setup coverage AOI for live mode
        sp.COVERAGE_AOI = {
            "lat": 35.0,
            "lon": 139.0,
            "side_length_km": 1000,
            "bbox": None,
            "step_km": 50,
            "min_el_deg": 10,
            "time_multiplier": 1.0,
            "refresh_sec": 5,
            "tx_power_dbw": 10,
            "tx_gain_dbi": 30,
            "beamwidth_deg": 4.5,
            "frequency_hz": 12e9,
            "const_mode": "live",
            "category_id": 52,
            "duration_h": 1.0,
        }
        sp.SIM_START_TIME = dt.datetime.now(dt.timezone.utc)
        sp.LIVE_SESSION_ACTIVE = True
        sp.LIVE_SESSION_START = dt.datetime.now(dt.timezone.utc)
        sp.LIVE_SESSION_DURATION = 3600.0

        # Mock propagate_satellite_positions with a sample satellite
        mock_sat = [
            {
                "id": 12345,
                "name": "TEST-SAT",
                "lat": 35.5,
                "lon": 139.5,
                "alt_km": 550,
                "elevation": 45.0,
                "azimuth": 180.0,
                "distance_km": 600.0,
            }
        ]

        def _fake_coverage(satellites, rf_params, **kwargs):
            return [
                {
                    "lat": 35.0,
                    "lon": 139.0,
                    "rx": -90.0,
                    "sat_id": "TEST-SAT",
                    "sat_lat": 35.5,
                    "sat_lon": 139.5,
                    "sat_alt": 550.0,
                    "distance_km": 600.0,
                    "elevation_deg": 45.0,
                    "azimuth_deg": 180.0,
                    "off_axis_deg": 2.0,
                    "fspl": 169.0,
                    "pattern_db": -2.0,
                    "clutter": 0.0,
                    "doppler_hz": 0.0,
                    "atm_total_db": 0.0,
                    "atm_rain_db": 0.0,
                    "atm_gas_db": 0.0,
                    "atm_cloud_db": 0.0,
                    "atm_scint_db": 0.0,
                    "additional_losses_db": 0.0,
                    "polarization_loss_db": 0.0,
                }
            ], {}

        with (
            patch.object(sp, "propagate_satellite_positions", return_value=mock_sat),
            patch.object(sp, "_radio_coverage_http", side_effect=_fake_coverage),
        ):
            response = client.get("/poll")

        data = json.loads(response.data)

        # Should include session tracking fields for live mode
        assert "session_active" in data
        assert "elapsed_seconds" in data
        assert "duration_seconds" in data

    def test_poll_auto_stops_when_duration_exceeded(self, client):
        """Test that /poll auto-stops session when duration is exceeded."""
        # Setup: session started 2 hours ago with 1 hour duration
        sp.COVERAGE_AOI = {
            "lat": 35.0,
            "lon": 139.0,
            "side_length_km": 1000,
            "bbox": None,
            "step_km": 50,
            "min_el_deg": 10,
            "time_multiplier": 1.0,
            "refresh_sec": 5,
            "tx_power_dbw": 10,
            "tx_gain_dbi": 30,
            "beamwidth_deg": 4.5,
            "frequency_hz": 12e9,
            "const_mode": "live",
            "category_id": 52,
            "duration_h": 1.0,
        }
        sp.SIM_START_TIME = dt.datetime.now(dt.timezone.utc)
        sp.LIVE_SESSION_ACTIVE = True
        sp.LIVE_SESSION_START = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)
        sp.LIVE_SESSION_DURATION = 3600.0  # 1 hour

        with patch.object(sp, "compute_live_samples", return_value=[]):
            client.get("/poll")

        # Session should have been auto-stopped
        assert sp.LIVE_SESSION_ACTIVE is False

    def test_poll_returns_none_for_synthetic_mode(self, client):
        """Test that /poll returns None for session fields in synthetic mode."""
        sp.COVERAGE_AOI = {
            "lat": 35.0,
            "lon": 139.0,
            "side_length_km": 1000,
            "bbox": None,
            "step_km": 50,
            "min_el_deg": 10,
            "time_multiplier": 18.0,
            "refresh_sec": 1,
            "tx_power_dbw": 10,
            "tx_gain_dbi": 30,
            "beamwidth_deg": 4.5,
            "frequency_hz": 12e9,
            "const_mode": "synthetic",
            "category_id": 52,
            "duration_h": 1.0,
        }
        sp.SIM_START_TIME = dt.datetime.now(dt.timezone.utc)
        sp.CONSTELLATION_EPOCH = dt.datetime.now(dt.timezone.utc)
        sp.CONSTELLATION_SATS = []

        with patch.object(sp, "propagate_satellite_positions", return_value=[]):
            response = client.get("/poll")

        data = json.loads(response.data)

        # Session fields should be None for synthetic mode
        assert data.get("session_active") is None
        assert data.get("elapsed_seconds") is None


class TestCoverageCSVLogging:
    """Tests for coverage CSV logging behavior."""

    @pytest.fixture
    def client(self):
        """Create test client."""
        sp.APP.config["TESTING"] = True
        with sp.APP.test_client() as client:
            yield client

    def test_write_coverage_grid_csv_append_mode(self):
        """Test that write_coverage_grid_csv supports append mode."""
        import tempfile
        from pathlib import Path

        # Create temp file
        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            temp_path = Path(f.name)

        try:
            # Write initial data
            timesteps1 = [
                {
                    "time_iso": "2024-01-01T00:00:00Z",
                    "sat": {"name": "SAT1", "lat": 35.0, "lon": 139.0, "alt_km": 550},
                    "grid": [
                        {
                            "lat": 35.0,
                            "lon": 139.0,
                            "distance_km": 600,
                            "elevation_deg": 45,
                            "azimuth_deg": 180,
                            "off_axis_deg": 5,
                            "fspl": 180,
                            "gain": 25,
                            "clutter": 2,
                            "rx": -100,
                            "doppler": 1000,
                        }
                    ],
                }
            ]
            sp.write_coverage_grid_csv(timesteps1, temp_path, append=False)

            # Append more data
            timesteps2 = [
                {
                    "time_iso": "2024-01-01T00:01:00Z",
                    "sat": {"name": "SAT1", "lat": 35.1, "lon": 139.1, "alt_km": 550},
                    "grid": [
                        {
                            "lat": 35.0,
                            "lon": 139.0,
                            "distance_km": 605,
                            "elevation_deg": 44,
                            "azimuth_deg": 181,
                            "off_axis_deg": 6,
                            "fspl": 181,
                            "gain": 24,
                            "clutter": 2,
                            "rx": -101,
                            "doppler": 1100,
                        }
                    ],
                }
            ]
            sp.write_coverage_grid_csv(timesteps2, temp_path, append=True)

            # Verify file has both entries (header + 2 data rows)
            with open(temp_path) as f:
                lines = f.readlines()
            assert len(lines) == 3  # 1 header + 2 data rows

        finally:
            temp_path.unlink()


class TestPointAnalysisViewPollCnMetrics:
    """Plan Phase 6: live /view_poll must return point-analysis C/N metrics."""

    @pytest.fixture
    def client(self):
        sp.APP.config["TESTING"] = True
        with sp.APP.test_client() as client:
            yield client

    def test_view_poll_returns_cn_metrics_when_bandwidth_provided(self, client):
        original_state = {
            "CONSTELLATION_SATS": sp.CONSTELLATION_SATS,
            "POINT_ANALYSIS_SESSION_ACTIVE": sp.POINT_ANALYSIS_SESSION_ACTIVE,
            "POINT_ANALYSIS_SESSION_START": sp.POINT_ANALYSIS_SESSION_START,
            "POINT_ANALYSIS_SESSION_DURATION": sp.POINT_ANALYSIS_SESSION_DURATION,
            "POINT_ANALYSIS_GROUND": sp.POINT_ANALYSIS_GROUND,
            "POINT_ANALYSIS_RF_PARAMS": sp.POINT_ANALYSIS_RF_PARAMS,
            "USING_SAVED_EPOCH": sp.USING_SAVED_EPOCH,
            "CONSTELLATION_EPOCH": sp.CONSTELLATION_EPOCH,
        }
        try:
            sp.CONSTELLATION_SATS = [{"id": "SAT-A"}]
            sp.POINT_ANALYSIS_SESSION_ACTIVE = True
            sp.POINT_ANALYSIS_SESSION_START = dt.datetime.now(dt.timezone.utc)
            sp.POINT_ANALYSIS_SESSION_DURATION = 1800.0
            sp.POINT_ANALYSIS_GROUND = (12.97, 77.59)
            sp.POINT_ANALYSIS_RF_PARAMS = {
                "system_noise_temp_k": 345.0,
                "bandwidth_hz": 25e6,
            }
            sp.USING_SAVED_EPOCH = False
            sp.CONSTELLATION_EPOCH = None

            mock_positions = [{"id": "SAT-A", "name": "SAT-A", "lat": 13.0, "lon": 77.6, "alt_km": 550.0}]
            point_result = {
                "columns": ["timestamp", "sat_id", "cn0_db_hz", "cn_db", "g_over_t_db_per_k"],
                "rows": [["2026-01-01T00:00:00Z", "SAT-A", 92.5, 18.2, -24.6]],
            }

            with (
                patch.object(sp, "propagate_satellite_positions", return_value=mock_positions),
                patch.object(sp, "write_point_analysis_live_csv", return_value=point_result),
            ):
                response = client.get("/view_poll")

            assert response.status_code == 200
            data = json.loads(response.data)
            metrics = data["cn_metrics"]
            assert metrics["cn0_db_hz"]["mean"] == pytest.approx(92.5)
            assert metrics["cn_db"]["mean"] == pytest.approx(18.2)
            assert metrics["g_over_t_db_per_k"]["mean"] == pytest.approx(-24.6)
        finally:
            for name, value in original_state.items():
                setattr(sp, name, value)

    def test_view_poll_returns_cn_metrics_with_cn_db_absent(self, client):
        original_state = {
            "CONSTELLATION_SATS": sp.CONSTELLATION_SATS,
            "POINT_ANALYSIS_SESSION_ACTIVE": sp.POINT_ANALYSIS_SESSION_ACTIVE,
            "POINT_ANALYSIS_SESSION_START": sp.POINT_ANALYSIS_SESSION_START,
            "POINT_ANALYSIS_SESSION_DURATION": sp.POINT_ANALYSIS_SESSION_DURATION,
            "POINT_ANALYSIS_GROUND": sp.POINT_ANALYSIS_GROUND,
            "POINT_ANALYSIS_RF_PARAMS": sp.POINT_ANALYSIS_RF_PARAMS,
            "USING_SAVED_EPOCH": sp.USING_SAVED_EPOCH,
            "CONSTELLATION_EPOCH": sp.CONSTELLATION_EPOCH,
        }
        try:
            sp.CONSTELLATION_SATS = [{"id": "SAT-A"}]
            sp.POINT_ANALYSIS_SESSION_ACTIVE = True
            sp.POINT_ANALYSIS_SESSION_START = dt.datetime.now(dt.timezone.utc)
            sp.POINT_ANALYSIS_SESSION_DURATION = 1800.0
            sp.POINT_ANALYSIS_GROUND = (12.97, 77.59)
            sp.POINT_ANALYSIS_RF_PARAMS = {"system_noise_temp_k": 345.0, "bandwidth_hz": None}
            sp.USING_SAVED_EPOCH = False
            sp.CONSTELLATION_EPOCH = None

            point_result = {
                "columns": ["timestamp", "sat_id", "cn0_db_hz", "cn_db", "g_over_t_db_per_k"],
                "rows": [["2026-01-01T00:00:00Z", "SAT-A", 92.5, "", -24.6]],
            }

            with (
                patch.object(sp, "propagate_satellite_positions", return_value=[]),
                patch.object(sp, "write_point_analysis_live_csv", return_value=point_result),
            ):
                response = client.get("/view_poll")

            data = json.loads(response.data)
            metrics = data["cn_metrics"]
            assert metrics["cn0_db_hz"]["mean"] == pytest.approx(92.5)
            assert metrics["cn_db"] is None
            assert metrics["g_over_t_db_per_k"]["mean"] == pytest.approx(-24.6)
        finally:
            for name, value in original_state.items():
                setattr(sp, name, value)
