#!/usr/bin/env python3
"""
Unit tests for live coverage session tracking functionality.

Tests the session state management for continuous RF logging
during live satellite coverage mode.

Multi-user note: per-session state now lives on the per-user ``UserState``
(see ``progress_state.UserState``) keyed by the authenticated user's ``sub``,
not on module-level globals. Each test seeds a Flask session for ``USER_ID``
and reads/writes state via ``sp.get_user_state(USER_ID)``.
"""

import datetime as dt
import inspect
import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from astra_shared import live_source_store
from flask import session

# Import the Flask app for testing
import satellite_planner as sp
from progress_state import UserState

# Authenticated subject used by every test client below.
USER_ID = "test-user"
ISS_L1 = "1 25544U 98067A   24168.55834491  .00016717  00000+0  30443-3 0  9998"
ISS_L2 = "2 25544  51.6416  16.4891 0005051 113.7533  12.0918 15.49515343457566"


def _make_client():
    """Return a test client with a seeded session and a fresh UserState."""
    sp.APP.config["TESTING"] = True
    sp._USER_STATES.pop(USER_ID, None)
    client = sp.APP.test_client()
    with client.session_transaction() as session:
        session["user"] = {"sub": USER_ID}
    return client


class TestLiveSessionGlobals:
    """Tests for live session state on the per-user UserState."""

    def test_coverage_snapshot_preserves_sgp4_satellites(self):
        from sgp4.api import Satrec

        us = UserState()
        satrec = Satrec.twoline2rv(ISS_L1, ISS_L2)
        us.constellation_sats = [{"id": "ISS", "satrec": satrec}]
        us.coverage_aoi = {"clutter_percentile": 50}
        snapshot = sp._capture_coverage_run_state(us)
        us.constellation_sats[0]["id"] = "OTHER"
        us.coverage_aoi["clutter_percentile"] = 80
        sp._restore_coverage_run_state(us, snapshot)
        assert us.constellation_sats[0]["id"] == "ISS"
        assert us.constellation_sats[0]["satrec"] is satrec
        assert us.coverage_aoi["clutter_percentile"] == 50
        us.constellation_sats[0]["id"] = "CHANGED"
        assert snapshot["constellation_sats"][0]["id"] == "ISS"

    def test_initial_state_inactive(self):
        """Verify a fresh UserState is inactive."""
        us = UserState()

        assert us.live_session_active is False
        assert us.live_session_start is None
        assert us.live_session_duration == 0.0

    def test_session_activation(self):
        """Test session can be activated with proper values."""
        us = UserState()
        us.live_session_active = True
        us.live_session_start = dt.datetime.now(dt.timezone.utc)
        us.live_session_duration = 3600.0  # 1 hour

        assert us.live_session_active is True
        assert us.live_session_start is not None
        assert us.live_session_duration == 3600.0

    def test_coverage_run_tallies_are_isolated(self):
        """Coverage grid accounting must stay attached to its run id."""
        us = UserState()

        sp._begin_coverage_run_clutter_tally(us.progress, "run-a")
        sp._record_clutter_grid_result(
            us.progress,
            SimpleNamespace(clutter_counts={"total": 3, "data_unavailable": 0}),
        )

        sp._begin_coverage_run_clutter_tally(us.progress, "run-b")
        sp._record_clutter_grid_result(
            us.progress,
            SimpleNamespace(clutter_counts={"total": 11, "data_unavailable": 0}),
        )

        assert sp._get_coverage_run_clutter_tally(us.progress, "run-a").total == 3
        assert sp._get_coverage_run_clutter_tally(us.progress, "run-b").total == 11

    def test_coverage_prepared_runs_keep_separate_payloads(self):
        """A/B coverage tabs must retrieve their own prepared payload."""
        us = UserState()
        cache = us.progress.prepared_coverage_by_run

        sp._store_prepared_run(us, cache, "run-a", {"clutter_percentile": "50"}, "coverage", {"payload": {"id": "a"}})
        sp._store_prepared_run(us, cache, "run-b", {"clutter_percentile": "80"}, "coverage", {"payload": {"id": "b"}})

        prepared_a, error_a = sp._get_prepared_run(
            cache, "run-a", {"clutter_percentile": "50"}, "coverage"
        )
        prepared_b, error_b = sp._get_prepared_run(
            cache, "run-b", {"clutter_percentile": "80"}, "coverage"
        )

        assert error_a is None and error_b is None
        assert prepared_a["payload"]["id"] == "a"
        assert prepared_b["payload"]["id"] == "b"

    def test_session_deactivation(self):
        """Test session can be deactivated."""
        us = UserState()
        us.live_session_active = True
        us.live_session_start = dt.datetime.now(dt.timezone.utc)

        # Deactivate
        us.live_session_active = False

        assert us.live_session_active is False
        # START should remain for elapsed time calculation
        assert us.live_session_start is not None


class TestStopRecordingEndpoint:
    """Tests for the /stop_recording endpoint."""

    @pytest.fixture
    def client(self):
        """Create an authenticated test client with a fresh UserState."""
        with _make_client() as client:
            yield client

    def test_stop_recording_deactivates_session(self, client):
        """Test that POST /stop_recording sets live_session_active to False."""
        # Setup: activate session
        us = sp.get_user_state(USER_ID)
        us.live_session_active = True
        us.live_session_start = dt.datetime.now(dt.timezone.utc)
        us.live_session_duration = 3600.0

        # Call endpoint
        response = client.post("/stop_recording")

        assert response.status_code == 200
        assert sp.get_user_state(USER_ID).live_session_active is False

    def test_stop_recording_returns_elapsed_time(self, client):
        """Test that stop_recording returns elapsed seconds."""
        # Setup: activate session 10 seconds ago
        us = sp.get_user_state(USER_ID)
        us.live_session_active = True
        us.live_session_start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=10)
        us.live_session_duration = 3600.0

        response = client.post("/stop_recording")
        data = json.loads(response.data)

        assert data["stopped"] is True
        assert data["elapsed_seconds"] >= 10  # At least 10 seconds

    def test_stop_recording_when_already_stopped(self, client):
        """Test stop_recording when session is already inactive."""
        us = sp.get_user_state(USER_ID)
        us.live_session_active = False
        us.live_session_start = None

        response = client.post("/stop_recording")
        data = json.loads(response.data)

        assert response.status_code == 200
        assert data["stopped"] is True
        assert data["was_active"] is False


class TestPollSessionTracking:
    """Tests for session tracking in the /poll endpoint."""

    @pytest.fixture
    def client(self):
        """Create an authenticated test client with a fresh UserState."""
        with _make_client() as client:
            yield client

    def test_poll_returns_session_status_for_live_mode(self, client):
        """Test that /poll returns session_active for live mode."""
        # Setup coverage AOI for live mode
        us = sp.get_user_state(USER_ID)
        us.coverage_aoi = {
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
        us.sim_start_time = dt.datetime.now(dt.timezone.utc)
        us.live_session_active = True
        us.live_session_start = dt.datetime.now(dt.timezone.utc)
        us.live_session_duration = 3600.0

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

    def test_poll_clutter_tally_survives_progress_reset(self, client, tmp_path):
        """A reset during poll compute must not move counts to the shared tally."""
        us = sp.get_user_state(USER_ID)
        run_id = "coverage-reset-run"
        us.coverage_aoi = {
            "lat": 35.0,
            "lon": 139.0,
            "side_length_km": 1000,
            "bbox": None,
            "step_km": 50,
            "min_el_deg": 10,
            "time_multiplier": 1.0,
            "refresh_sec": 5,
            "beamwidth_deg": 4.5,
            "frequency_hz": 12e9,
            "const_mode": "live",
            "area_of_interest_mode": "manual",
            "category_id": 52,
            "duration_h": 1.0,
            "clutter_mode": "worldcover_p2108_p833",
            "clutter_percentile": 50,
        }
        us.sim_start_time = dt.datetime.now(dt.timezone.utc)
        us.constellation_epoch = dt.datetime.now(dt.timezone.utc)
        us.live_session_active = True
        us.live_session_start = dt.datetime.now(dt.timezone.utc)
        us.live_session_duration = 3600.0
        us.progress.clutter_tally.total = 900
        us.progress.clutter_tally.data_unavailable = 800
        us.progress.coverage_clutter_tally_by_run[run_id] = sp.ClutterTally.from_dict(
            {"total": 2, "data_unavailable": 2}
        )
        sp._store_prepared_run(
            us,
            us.progress.prepared_coverage_by_run,
            run_id,
            {"run_id": run_id},
            "coverage",
            {"payload": {}, "state": sp._capture_coverage_run_state(us)},
        )

        mock_sat = [
            {
                "id": "TEST-SAT",
                "name": "TEST-SAT",
                "lat": 35.5,
                "lon": 139.5,
                "alt_km": 550,
            }
        ]

        def _coverage_after_reset(**_kwargs):
            us.progress.reset()
            return sp.GridResult(
                [{"lat": 35.0, "lon": 139.0, "rx": -90.0, "sat_id": "TEST-SAT"}],
                {},
                clutter=None,
                clutter_counts={"total": 1, "data_unavailable": 1},
            )

        run_dir = tmp_path / run_id
        with (
            patch.object(sp, "propagate_satellite_positions", return_value=mock_sat),
            patch.object(sp, "_radio_coverage_http", side_effect=_coverage_after_reset),
            patch.object(sp, "resolve_run_output_dir", return_value=run_dir),
        ):
            response = client.get(f"/poll?run_id={run_id}")

        assert response.status_code == 200
        notices = response.get_json()["clutter"]["notices"]
        data_unavailable = [
            notice for notice in notices if notice["code"] == "clutter.data_unavailable"
        ][0]
        assert data_unavailable["count"] == 3
        assert data_unavailable["total"] == 3
        assert us.progress.clutter_tally.total == 0
        manifest = json.loads((run_dir / "coverage_grid.meta.json").read_text(encoding="utf-8"))
        manifest_notice = next(
            notice
            for notice in manifest["clutter"]["notices"]
            if notice["code"] == "clutter.data_unavailable"
        )
        assert (manifest_notice["count"], manifest_notice["total"]) == (3, 3)

    def test_poll_auto_stops_when_duration_exceeded(self, client):
        """Test that /poll auto-stops session when duration is exceeded."""
        # Setup: session started 2 hours ago with 1 hour duration
        us = sp.get_user_state(USER_ID)
        us.coverage_aoi = {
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
        us.sim_start_time = dt.datetime.now(dt.timezone.utc)
        us.live_session_active = True
        us.live_session_start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=2)
        us.live_session_duration = 3600.0  # 1 hour

        with (
            patch.object(sp, "propagate_satellite_positions", return_value=[]),
            patch.object(sp, "_radio_coverage_http", return_value=([], {})),
        ):
            client.get("/poll")

        # Session should have been auto-stopped
        assert sp.get_user_state(USER_ID).live_session_active is False

    def test_poll_returns_none_for_synthetic_mode(self, client):
        """Test that /poll returns None for session fields in synthetic mode."""
        us = sp.get_user_state(USER_ID)
        us.coverage_aoi = {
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
        us.sim_start_time = dt.datetime.now(dt.timezone.utc)
        us.constellation_epoch = dt.datetime.now(dt.timezone.utc)
        us.constellation_sats = []

        with patch.object(sp, "propagate_satellite_positions", return_value=[]):
            response = client.get("/poll")

        data = json.loads(response.data)

        # Session fields should be None for synthetic mode
        assert data.get("session_active") is None
        assert data.get("elapsed_seconds") is None


class TestCoverageCSVLogging:
    """Tests for coverage CSV logging behavior."""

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
            sp.write_coverage_grid_csv(
                timesteps2,
                temp_path,
                append=True,
                clutter={"model": "disabled", "rf_schema_version": 1, "percentile": None, "notices": []},
            )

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
        """Create an authenticated test client with a fresh UserState."""
        with _make_client() as client:
            yield client

    def test_view_poll_returns_cn_metrics_when_bandwidth_provided(self, client):
        us = sp.get_user_state(USER_ID)
        us.constellation_sats = [{"id": "SAT-A"}]
        us.point_analysis_session_active = True
        us.point_analysis_session_start = dt.datetime.now(dt.timezone.utc)
        us.point_analysis_session_duration = 1800.0
        us.point_analysis_ground = (12.97, 77.59)
        us.point_analysis_rf_params = {
            "system_noise_temp_k": 345.0,
            "bandwidth_hz": 25e6,
        }
        us.using_saved_epoch = False
        us.constellation_epoch = None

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

    def test_view_poll_returns_cn_metrics_with_cn_db_absent(self, client):
        us = sp.get_user_state(USER_ID)
        us.constellation_sats = [{"id": "SAT-A"}]
        us.point_analysis_session_active = True
        us.point_analysis_session_start = dt.datetime.now(dt.timezone.utc)
        us.point_analysis_session_duration = 1800.0
        us.point_analysis_ground = (12.97, 77.59)
        us.point_analysis_rf_params = {"system_noise_temp_k": 345.0, "bandwidth_hz": None}
        us.using_saved_epoch = False
        us.constellation_epoch = None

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

    def test_view_poll_keeps_clutter_tallies_isolated_by_run_id(self, client):
        us = sp.get_user_state(USER_ID)
        us.progress.clutter_tally.total = 900
        us.progress.clutter_tally.data_unavailable = 800
        session_start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)
        run_ids = {}

        for label, percentile, tally in (
            ("a", 50, {"total": 5, "data_unavailable": 2}),
            ("b", 80, {"total": 20, "data_unavailable": 9}),
        ):
            run_ids[label] = live_source_store.store_run(
                {
                    "kind": "live_source_selection_v2",
                    # Ownership is required exactly (Earth-fixed run binding).
                    "user_id": USER_ID,
                    "analysis_mode": "point",
                    "live_source": "tle_list",
                    "provider": "user_tle",
                    "scenario_epoch": "2026-07-09T05:42:30Z",
                    "using_saved_epoch": False,
                    "sim_start_time": session_start.isoformat(),
                    "satellites": [{"norad_id": 25544, "satname": "ISS", "line1": ISS_L1, "line2": ISS_L2}],
                    "point_analysis": {
                        "session_active": True,
                        "session_start": session_start.isoformat(),
                        "session_duration": 1800,
                        "ground": [12.97, 77.59],
                        "rf_params": {
                            "freq_hz": 12e9,
                            "rf_schema_version": 1,
                            "clutter_mode": "worldcover_p2108_p833",
                            "clutter_percentile": percentile,
                        },
                        "timesteps": [],
                        "clutter_tally": tally,
                    },
                    "coverage": {},
                    "footprint": {},
                    "cached_rf_params": {},
                    "session_tles": {},
                }
            )

        def point_result(**kwargs):
            percentile = kwargs["rf_params"]["clutter_percentile"]
            count = 1 if percentile == 50 else 2
            return {
                "columns": ["timestamp", "sat_id", "cn_db"],
                "rows": [["2026-01-01T00:00:00Z", "SAT-A", 18.2]],
                "clutter_counts": {"total": count, "data_unavailable": count},
            }

        with (
            patch.object(sp, "propagate_satellite_positions", return_value=[]),
            patch.object(sp, "write_point_analysis_live_csv", side_effect=point_result),
        ):
            results = {}
            for label in ("a", "b"):
                response = client.get(f"/view_poll?run_id={run_ids[label]}")
                assert response.status_code == 200
                notices = json.loads(response.data)["clutter"]["notices"]
                results[(label, len([key for key in results if key[0] == label]))] = next(
                    notice for notice in notices if notice["code"] == "clutter.data_unavailable"
                )
            restored_state = UserState()
            with patch.object(sp, "get_user_state", return_value=restored_state):
                response = client.get(f"/view_poll?run_id={run_ids['a']}")
            assert response.status_code == 200
            notices = json.loads(response.data)["clutter"]["notices"]
            results[("a", 1)] = next(
                notice for notice in notices if notice["code"] == "clutter.data_unavailable"
            )

        assert (results[("a", 0)]["count"], results[("a", 0)]["total"]) == (3, 6)
        assert (results[("b", 0)]["count"], results[("b", 0)]["total"]) == (11, 22)
        assert (results[("a", 1)]["count"], results[("a", 1)]["total"]) == (4, 7)

    def test_category_live_poll_accumulates_without_stored_live_run(self, client):
        us = sp.get_user_state(USER_ID)
        us.constellation_sats = [{"id": "SAT-A"}]
        us.point_analysis_session_active = True
        us.point_analysis_session_start = dt.datetime.now(dt.timezone.utc)
        us.point_analysis_session_duration = 1800.0
        us.point_analysis_ground = (12.97, 77.59)
        us.point_analysis_rf_params = {
            "freq_hz": 12e9,
            "rf_schema_version": 1,
            "clutter_mode": "worldcover_p2108_p833",
            "clutter_percentile": 50,
        }
        run_id = uuid.uuid4().hex
        sp._capture_point_live_session(us, run_id)

        with (
            patch.object(sp, "propagate_satellite_positions", return_value=[]),
            patch.object(
                sp,
                "write_point_analysis_live_csv",
                return_value={
                    "columns": ["timestamp", "sat_id", "cn_db"],
                    "rows": [],
                    "clutter_counts": {"total": 1, "data_unavailable": 1},
                },
            ),
        ):
            first = client.get(f"/view_poll?run_id={run_id}")
            second = client.get(f"/view_poll?run_id={run_id}")

        assert live_source_store.retrieve_run(run_id) is None
        first_notice = next(
            notice for notice in json.loads(first.data)["clutter"]["notices"]
            if notice["code"] == "clutter.data_unavailable"
        )
        second_notice = next(
            notice for notice in json.loads(second.data)["clutter"]["notices"]
            if notice["code"] == "clutter.data_unavailable"
        )
        assert (first_notice["count"], first_notice["total"]) == (1, 1)
        assert (second_notice["count"], second_notice["total"]) == (2, 2)

    def test_prepared_view_eviction_does_not_reset_live_run_tally(self, client):
        us = sp.get_user_state(USER_ID)
        us.constellation_sats = [{"id": "SAT-A"}]
        us.point_analysis_session_active = True
        us.point_analysis_session_start = dt.datetime.now(dt.timezone.utc)
        us.point_analysis_session_duration = 1800.0
        us.point_analysis_ground = (12.97, 77.59)
        us.point_analysis_rf_params = {
            "freq_hz": 12e9,
            "rf_schema_version": 1,
            "clutter_mode": "worldcover_p2108_p833",
            "clutter_percentile": 50,
        }
        run_id = "run-a"
        sp._capture_point_live_session(us, run_id)
        us.progress.prepared_view_data_by_run[run_id] = {"fingerprint": "run-a"}
        us.progress.point_clutter_tally_by_run[run_id] = sp.ClutterTally.from_dict(
            {"total": 5, "data_unavailable": 2}
        )

        with (
            patch.object(sp, "propagate_satellite_positions", return_value=[]),
            patch.object(
                sp,
                "write_point_analysis_live_csv",
                return_value={
                    "columns": ["timestamp", "sat_id", "cn_db"],
                    "rows": [],
                    "clutter_counts": {"total": 1, "data_unavailable": 1},
                },
            ),
        ):
            first = client.get(f"/view_poll?run_id={run_id}")
            for index in range(5):
                us.progress.prepared_view_data_by_run[f"other-run-{index}"] = {
                    "fingerprint": f"other-run-{index}"
                }
            sp._trim_prepared_point_view_cache(us)
            second = client.get(f"/view_poll?run_id={run_id}")

        assert run_id not in us.progress.prepared_view_data_by_run
        first_notice = next(
            notice for notice in json.loads(first.data)["clutter"]["notices"]
            if notice["code"] == "clutter.data_unavailable"
        )
        second_notice = next(
            notice for notice in json.loads(second.data)["clutter"]["notices"]
            if notice["code"] == "clutter.data_unavailable"
        )
        assert (first_notice["count"], first_notice["total"]) == (3, 6)
        assert (second_notice["count"], second_notice["total"]) == (4, 7)

    def test_pruning_keeps_active_and_in_flight_run_output(self, client, monkeypatch, tmp_path):
        us = sp.get_user_state(USER_ID)
        active_run_id = "active-run"
        in_flight_run_id = "in-flight-run"
        retained_run_id = "retained-run"
        stale_run_id = "stale-run"
        runs_dir = tmp_path / "runs"

        for run_id, content in {
            active_run_id: "timestamp,sat_id\nold-row,SAT-A\n",
            in_flight_run_id: "timestamp,sat_id\nin-flight,SAT-B\n",
            retained_run_id: "timestamp,sat_id\nretained,SAT-D\n",
            stale_run_id: "timestamp,sat_id\nstale,SAT-C\n",
        }.items():
            run_dir = runs_dir / run_id
            run_dir.mkdir(parents=True)
            (run_dir / "point_analysis.csv").write_text(content, encoding="utf-8")

        # The prune also spares any folder written to within
        # RUN_OUTPUT_IDLE_GRACE_SECONDS, which is how live coverage and footprint
        # runs -- registered in none of the point dictionaries -- keep their
        # folders while their polls are still appending (PH3-50). Age *every*
        # fixture: the stale one so it is eligible for pruning at all, and the
        # other three so that what keeps them is the keep-set this test is named
        # for rather than the fact that the fixture was just written.
        idle = time.time() - sp.RUN_OUTPUT_IDLE_GRACE_SECONDS - 60
        for run_id in (active_run_id, in_flight_run_id, retained_run_id, stale_run_id):
            run_dir = runs_dir / run_id
            for entry in run_dir.iterdir():
                os.utime(entry, (idle, idle))
            os.utime(run_dir, (idle, idle))

        us.constellation_sats = [{"id": "SAT-A"}]
        us.point_analysis_session_active = True
        us.point_analysis_session_start = dt.datetime.now(dt.timezone.utc)
        us.point_analysis_session_duration = 1800.0
        us.point_analysis_ground = (12.97, 77.59)
        us.point_analysis_rf_params = {"freq_hz": 12e9, "clutter_mode": "disabled"}
        sp._capture_point_live_session(us, active_run_id)
        us.progress.point_preparations_by_run[in_flight_run_id] = {"complete": False}
        us.progress.prepared_view_data_by_run[active_run_id] = {"fingerprint": active_run_id}
        us.progress.prepared_view_data_by_run[retained_run_id] = {"fingerprint": retained_run_id}
        for index in range(4):
            us.progress.prepared_view_data_by_run[f"new-run-{index}"] = {"fingerprint": f"new-run-{index}"}

        monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
        sp._trim_prepared_point_view_cache(us)

        assert active_run_id not in us.progress.prepared_view_data_by_run
        assert (runs_dir / active_run_id / "point_analysis.csv").read_text(encoding="utf-8") == (
            "timestamp,sat_id\nold-row,SAT-A\n"
        )
        assert (runs_dir / in_flight_run_id).is_dir()
        assert (runs_dir / retained_run_id).is_dir()
        assert not (runs_dir / stale_run_id).exists()
        assert client.get(f"/rf_log?run_id={stale_run_id}").status_code == 404

    def test_category_live_polls_restore_their_own_run_configuration(self, client, monkeypatch, tmp_path):
        us = sp.get_user_state(USER_ID)
        configurations = {
            "run-a": {"sat_id": "SAT-A", "ground": (11.0, 21.0), "percentile": 50},
            "run-b": {"sat_id": "SAT-B", "ground": (22.0, 32.0), "percentile": 80},
        }
        for run_id, config in configurations.items():
            us.constellation_sats = [{"id": config["sat_id"]}]
            us.point_analysis_session_active = True
            us.point_analysis_session_start = dt.datetime.now(dt.timezone.utc)
            us.point_analysis_session_duration = 1800.0
            us.point_analysis_ground = config["ground"]
            us.point_analysis_rf_params = {
                "freq_hz": 12e9,
                "rf_schema_version": 1,
                "clutter_mode": "worldcover_p2108_p833",
                "clutter_percentile": config["percentile"],
            }
            sp._capture_point_live_session(us, run_id)

        observed = []

        def propagate(_sim_time, user_id=None, pointing_mode=None):
            return [{"id": sp.get_user_state(user_id).constellation_sats[0]["id"]}]

        def write_live_csv(**kwargs):
            rf_params = kwargs["rf_params"]
            marker = int(rf_params["clutter_percentile"])
            observed.append((kwargs["satellites"][0]["id"], kwargs["ground_lat"], kwargs["ground_lon"], marker, kwargs["out_path"].parent.name))
            return {
                "columns": ["timestamp", "sat_id", "cn_db"],
                "rows": [["2026-01-01T00:00:00Z", kwargs["satellites"][0]["id"], 18.2]],
                "clutter_counts": {"total": 1, "data_unavailable": 1},
            }

        monkeypatch.setattr(sp, "propagate_satellite_positions", propagate)
        monkeypatch.setattr(sp, "write_point_analysis_live_csv", write_live_csv)
        monkeypatch.setattr(sp, "resolve_run_output_dir", lambda run_id: tmp_path / run_id)

        poll_notices = []
        for run_id in ("run-a", "run-b", "run-a"):
            response = client.get(f"/view_poll?run_id={run_id}")
            assert response.status_code == 200
            assert response.get_json()["satellites"][0]["id"] == configurations[run_id]["sat_id"]
            poll_notices.append(
                next(
                    notice
                    for notice in response.get_json()["clutter"]["notices"]
                    if notice["code"] == "clutter.data_unavailable"
                )
            )

        assert observed == [
            ("SAT-A", 11.0, 21.0, 50, "run-a"),
            ("SAT-B", 22.0, 32.0, 80, "run-b"),
            ("SAT-A", 11.0, 21.0, 50, "run-a"),
        ]
        assert [(notice["count"], notice["total"]) for notice in poll_notices] == [
            (1, 1),
            (1, 1),
            (2, 2),
        ]

    def test_live_session_cache_eviction_uses_recent_access(self):
        us = UserState()
        us.constellation_sats = [{"id": "SAT-A"}]
        sp._capture_point_live_session(us, "run-a")
        for run_id in ("run-0", "run-1", "run-2", "run-3"):
            us.constellation_sats = [{"id": run_id}]
            sp._capture_point_live_session(us, run_id)

        assert sp._restore_point_live_session(us, "run-a") is True
        us.constellation_sats = [{"id": "run-new"}]
        sp._capture_point_live_session(us, "run-new")

        assert len(us.point_live_sessions_by_run) == 5
        assert "run-a" in us.point_live_sessions_by_run
        assert "run-0" not in us.point_live_sessions_by_run

    def test_stop_persists_inactive_category_run_and_keeps_replay_timesteps(self, client, monkeypatch):
        us = sp.get_user_state(USER_ID)
        us.constellation_sats = [{"id": "SAT-A"}]
        us.point_analysis_session_active = True
        us.point_analysis_session_start = dt.datetime.now(dt.timezone.utc)
        us.point_analysis_session_duration = 1800.0
        us.point_analysis_ground = (12.0, 77.0)
        us.point_analysis_rf_params = {"freq_hz": 12e9, "clutter_mode": "disabled"}
        us.live_point_analysis_timesteps = [{"time_iso": "t1", "points": [{"id": "SAT-A"}]}]
        run_id = "category-stop-run"
        sp._capture_point_live_session(us, run_id)
        writes = []
        monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *_a, **_kw: [{"id": "SAT-A"}])
        monkeypatch.setattr(
            sp,
            "write_point_analysis_live_csv",
            lambda **kwargs: writes.append(kwargs) or {"columns": [], "rows": [], "clutter_counts": {"total": 1}},
        )

        stopped = client.post(f"/stop_point_analysis?run_id={run_id}").get_json()
        saved_snapshot = us.point_live_sessions_by_run[run_id]
        first_poll = client.get(f"/view_poll?run_id={run_id}").get_json()
        stopped_again = client.post(f"/stop_point_analysis?run_id={run_id}").get_json()

        assert stopped["stopped"] and stopped["was_active"]
        assert stopped["replay_available"] is True
        assert saved_snapshot["point_analysis_session_active"] is False
        assert saved_snapshot["precomputed_point_analysis_timesteps"] == [
            {"time_iso": "t1", "points": [{"id": "SAT-A"}]}
        ]
        assert first_poll["session_active"] is False
        assert writes == []
        assert stopped_again["was_active"] is False
        assert stopped_again["replay_available"] is True

    def test_poll_started_before_stop_cannot_write_after_stop(self, client, monkeypatch):
        us = sp.get_user_state(USER_ID)
        us.constellation_sats = [{"id": "SAT-A"}]
        us.point_analysis_session_active = True
        us.point_analysis_session_start = dt.datetime.now(dt.timezone.utc)
        us.point_analysis_session_duration = 1800.0
        us.point_analysis_ground = (12.0, 77.0)
        us.point_analysis_rf_params = {"freq_hz": 12e9, "clutter_mode": "disabled"}
        run_id = "category-poll-stop-run"
        sp._capture_point_live_session(us, run_id)
        propagation_entered = threading.Event()
        release_poll = threading.Event()
        writes = []

        def propagate(*_args, **_kwargs):
            propagation_entered.set()
            assert release_poll.wait(5), "test did not release the poll"
            return [{"id": "SAT-A"}]

        monkeypatch.setattr(sp, "propagate_satellite_positions", propagate)
        monkeypatch.setattr(
            sp,
            "write_point_analysis_live_csv",
            lambda **kwargs: writes.append(kwargs) or {"columns": [], "rows": [], "clutter_counts": {}},
        )
        poll_client = sp.APP.test_client()
        stop_client = sp.APP.test_client()
        for test_client in (poll_client, stop_client):
            with test_client.session_transaction() as flask_session:
                flask_session["user"] = {"sub": USER_ID}

        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as pool:
            poll_future = pool.submit(poll_client.get, f"/view_poll?run_id={run_id}")
            assert propagation_entered.wait(5), "poll did not enter propagation"
            stop_future = pool.submit(stop_client.post, f"/stop_point_analysis?run_id={run_id}")
            time.sleep(0.05)
            release_poll.set()
            poll_response = poll_future.result(timeout=5)
            stop_response = stop_future.result(timeout=5)

        assert poll_response.status_code == stop_response.status_code == 200
        assert len(writes) == 1
        assert us.point_live_sessions_by_run[run_id]["point_analysis_session_active"] is False
        poll_after_stop = client.get(f"/view_poll?run_id={run_id}").get_json()
        assert poll_after_stop["session_active"] is False
        assert len(writes) == 1

    def test_overlapping_point_polls_are_serialized_per_user(self, monkeypatch, tmp_path):
        sp._USER_STATES.pop(USER_ID, None)
        us = sp.get_user_state(USER_ID)
        for run_id, sat_id, ground, percentile in (
            ("run-a", "SAT-A", (11.0, 21.0), 50),
            ("run-b", "SAT-B", (22.0, 32.0), 80),
        ):
            us.constellation_sats = [{"id": sat_id}]
            us.point_analysis_session_active = True
            us.point_analysis_session_start = dt.datetime.now(dt.timezone.utc)
            us.point_analysis_session_duration = 1800.0
            us.point_analysis_ground = ground
            us.point_analysis_rf_params = {
                "freq_hz": 12e9,
                "clutter_mode": "worldcover_p2108_p833",
                "clutter_percentile": percentile,
            }
            sp._capture_point_live_session(us, run_id)

        a_inside = threading.Event()
        release_a = threading.Event()
        b_started = threading.Event()
        observed = []

        def propagate(_sim_time, user_id=None, pointing_mode=None):
            state = sp.get_user_state(user_id)
            if state.constellation_sats[0]["id"] == "SAT-A":
                a_inside.set()
                assert release_a.wait(5), "test did not release run A"
            return [{"id": state.constellation_sats[0]["id"]}]

        def write_live_csv(**kwargs):
            observed.append((
                kwargs["satellites"][0]["id"],
                kwargs["ground_lat"],
                kwargs["ground_lon"],
                kwargs["rf_params"]["clutter_percentile"],
                kwargs["out_path"].parent.name,
            ))
            return {"columns": [], "rows": [], "clutter_counts": {"total": 1}}

        monkeypatch.setattr(sp, "propagate_satellite_positions", propagate)
        monkeypatch.setattr(sp, "write_point_analysis_live_csv", write_live_csv)
        monkeypatch.setattr(sp, "resolve_run_output_dir", lambda run_id: tmp_path / run_id)
        client_a = sp.APP.test_client()
        client_b = sp.APP.test_client()
        for test_client in (client_a, client_b):
            with test_client.session_transaction() as flask_session:
                flask_session["user"] = {"sub": USER_ID}

        def poll_a():
            return client_a.get("/view_poll?run_id=run-a")

        def poll_b():
            b_started.set()
            return client_b.get("/view_poll?run_id=run-b")

        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as pool:
            future_a = pool.submit(poll_a)
            assert a_inside.wait(5), "run A did not reach the propagation barrier"
            future_b = pool.submit(poll_b)
            assert b_started.wait(5)
            time.sleep(0.05)
            release_a.set()
            response_a = future_a.result(timeout=5)
            response_b = future_b.result(timeout=5)

        assert response_a.status_code == response_b.status_code == 200
        assert observed == [
            ("SAT-A", 11.0, 21.0, 50, "run-a"),
            ("SAT-B", 22.0, 32.0, 80, "run-b"),
        ]
        assert response_a.get_json()["satellites"] == [{"id": "SAT-A"}]
        assert response_b.get_json()["satellites"] == [{"id": "SAT-B"}]
        assert response_a.get_json()["clutter"]["percentile"] == 50.0
        assert response_b.get_json()["clutter"]["percentile"] == 80.0
        assert us.point_live_sessions_by_run["run-a"]["point_analysis_ground"] == (11.0, 21.0)
        assert us.point_live_sessions_by_run["run-b"]["point_analysis_ground"] == (22.0, 32.0)

    def test_stopping_one_point_run_leaves_another_run_active(self, client, monkeypatch):
        us = sp.get_user_state(USER_ID)
        for run_id, sat_id, ground in (
            ("run-a", "SAT-A", (11.0, 21.0)),
            ("run-b", "SAT-B", (22.0, 32.0)),
        ):
            us.constellation_sats = [{"id": sat_id}]
            us.point_analysis_session_active = True
            us.point_analysis_session_start = dt.datetime.now(dt.timezone.utc)
            us.point_analysis_session_duration = 1800.0
            us.point_analysis_ground = ground
            us.point_analysis_rf_params = {"freq_hz": 12e9, "clutter_mode": "disabled"}
            sp._capture_point_live_session(us, run_id)

        monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *_a, **_kw: [{"id": "SAT-B"}])
        writes = []
        monkeypatch.setattr(
            sp,
            "write_point_analysis_live_csv",
            lambda **kwargs: writes.append(kwargs) or {"columns": [], "rows": [], "clutter_counts": {}},
        )
        stopped = client.post("/stop_point_analysis?run_id=run-a")
        poll_b = client.get("/view_poll?run_id=run-b")

        assert stopped.status_code == 200
        assert poll_b.status_code == 200
        assert poll_b.get_json()["session_active"] is True
        assert writes[0]["satellites"] == [{"id": "SAT-B"}]
        assert writes[0]["ground_lat"] == 22.0

    def test_view_poll_rejects_unknown_run_id(self, client, monkeypatch):
        us = sp.get_user_state(USER_ID)
        us.constellation_sats = [{"id": "CURRENT-SESSION-SAT"}]
        monkeypatch.setattr(
            sp,
            "propagate_satellite_positions",
            lambda *_args, **_kwargs: pytest.fail("unknown run must not use the current session"),
        )
        response = client.get("/view_poll?run_id=unknown-run")
        assert response.status_code == 404
        assert response.get_json()["error"] == "Unknown or expired point-analysis run_id"

    def test_stop_point_analysis_rejects_unknown_run_id_without_stopping_current_session(self, client):
        us = sp.get_user_state(USER_ID)
        us.constellation_sats = [{"id": "CURRENT-SESSION-SAT"}]
        us.point_analysis_session_active = True

        response = client.post("/stop_point_analysis?run_id=unknown-run")

        assert response.status_code == 404
        assert response.get_json()["error"] == "Unknown or expired point-analysis run_id"
        assert us.point_analysis_session_active is True

    def test_view_poll_without_run_id_keeps_a_separate_cumulative_tally(self, client):
        us = sp.get_user_state(USER_ID)
        us.constellation_sats = [{"id": "SAT-A"}]
        us.point_analysis_session_active = True
        us.point_analysis_session_start = dt.datetime.now(dt.timezone.utc)
        us.point_analysis_session_duration = 1800.0
        us.point_analysis_ground = (12.97, 77.59)
        us.point_analysis_rf_params = {
            "freq_hz": 12e9,
            "rf_schema_version": 1,
            "clutter_mode": "worldcover_p2108_p833",
            "clutter_percentile": 50,
        }
        us.progress.clutter_tally.total = 900
        us.progress.clutter_tally.data_unavailable = 800

        with (
            patch.object(sp, "propagate_satellite_positions", return_value=[]),
            patch.object(
                sp,
                "write_point_analysis_live_csv",
                return_value={
                    "columns": ["timestamp", "sat_id", "cn_db"],
                    "rows": [],
                    "clutter_counts": {"total": 1, "data_unavailable": 1},
                },
            ),
        ):
            first = client.get("/view_poll")
            second = client.get("/view_poll")

        first_notice = next(
            notice for notice in json.loads(first.data)["clutter"]["notices"]
            if notice["code"] == "clutter.data_unavailable"
        )
        second_notice = next(
            notice for notice in json.loads(second.data)["clutter"]["notices"]
            if notice["code"] == "clutter.data_unavailable"
        )
        assert (first_notice["count"], first_notice["total"]) == (1, 1)
        assert (second_notice["count"], second_notice["total"]) == (2, 2)


class TestNewLiveRunState:
    @pytest.fixture
    def client(self, monkeypatch):
        data_dir = Path(sp.BASE_DIR) / ".pytest-tmp" / f"ui-live-run-{uuid.uuid4().hex}"
        data_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("ASTRA_DATA_DIR", str(data_dir))
        live_source_store.init_schema()
        with _make_client() as client:
            yield client

    def test_store_new_live_run_marks_payload_consumed(self, client):
        payload = {
            "source": "tle_list",
            "provider": "user_tle",
            "satellites": [{"norad_id": 25544, "satname": "ISS", "line1": "1 X", "line2": "2 X"}],
        }
        payload_id = live_source_store.store_payload("tle_list", payload)
        us = sp.get_user_state(USER_ID)
        us.constellation_epoch = dt.datetime(2026, 6, 12, 10, 0, tzinfo=dt.timezone.utc)
        us.using_saved_epoch = True
        us.sim_start_time = dt.datetime(2026, 6, 12, 10, 1, tzinfo=dt.timezone.utc)
        us.session_tles = {"source": "tle_list", "satellites": payload["satellites"]}

        with sp.APP.test_request_context(f"/view?const_mode=live&live_source=tle_list&payload_id={payload_id}"):
            session["user"] = {"sub": USER_ID}
            run_id = sp._store_new_live_run(
                {"const_mode": "live", "live_source": "tle_list", "payload_id": payload_id},
                {**payload, "_payload_id": payload_id},
                us,
                "point",
            )

        assert run_id
        assert live_source_store.retrieve_run(run_id)["payload_id"] == payload_id
        assert live_source_store.retrieve_payload(payload_id) is None
        assert live_source_store.retrieve_payload(payload_id, include_consumed=True) is not None

    def test_restore_new_live_run_rebuilds_user_state(self, client):
        run = {
            "kind": "live_source_selection_v2",
            "analysis_mode": "point",
            "user_id": USER_ID,
            "live_source": "tle_list",
            "payload_id": "payload-1",
            "provider": "user_tle",
            "scenario_epoch": "2026-06-12T10:00:00Z",
            "using_saved_epoch": True,
            "sim_start_time": "2026-06-12T10:01:00Z",
            "satellites": [{"norad_id": 25544, "satname": "ISS", "line1": "1 X", "line2": "2 X"}],
            "point_analysis": {"session_active": True, "session_start": "2026-06-12T10:01:00Z", "session_duration": 30},
            "coverage": {},
            "footprint": {},
            "cached_rf_params": {
                "frequency_hz": 12e9,
                "rf_schema_version": 2,
                "clutter_mode": "disabled",
                "clutter_percentile": None,
                "digital_link": False,
                "mcs_selection": "fixed",
                "modulation": "QPSK",
                "code_rate": 1,
                "shannon_attenuation_factor": 0.6,
                "overhead_percent": 0,
            },
            "session_tles": {"source": "tle_list", "satellites": []},
        }
        run_id = live_source_store.store_run(run)
        us = sp.get_user_state(USER_ID)
        us.constellation_epoch = None

        with sp.APP.test_request_context(f"/view_poll?run_id={run_id}"):
            session["user"] = {"sub": USER_ID}
            restored_id, restored = sp._restore_new_live_run_from_request(us, "point")

        assert restored_id == run_id
        assert restored["payload_id"] == "payload-1"
        assert us.constellation_epoch == dt.datetime(2026, 6, 12, 10, 0, tzinfo=dt.timezone.utc)
        assert us.point_analysis_session_active is True

    def test_get_session_tles_reads_run_without_restoring_point_state(self, client):
        us = sp.get_user_state(USER_ID)
        us.point_analysis_ground = (12.9, 77.6)
        us.point_analysis_rf_params = {
            "freq_hz": 12e9,
            "rf_schema_version": 1,
            "clutter_mode": "worldcover_p2108_p833",
            "clutter_percentile": 50,
        }
        us.session_tles = {"source": "current-session", "satellites": [{"norad_id": 1}]}
        run = {
            "kind": "live_source_selection_v2",
            # Ownership is required exactly (Earth-fixed run binding); the run
            # must be owned by the authenticated caller.
            "user_id": USER_ID,
            "analysis_mode": "point",
            "live_source": "tle_list",
            "payload_id": "payload-1",
            "provider": "user_tle",
            "scenario_epoch": "2026-06-12T10:00:00Z",
            "using_saved_epoch": True,
            "sim_start_time": "2026-06-12T10:01:00Z",
            "satellites": [{"norad_id": 25544, "satname": "ISS", "line1": "1 X", "line2": "2 X"}],
            "point_analysis": {
                "session_active": True,
                "session_start": "2026-06-12T10:01:00Z",
                "session_duration": 30,
                "ground": [19.0, 73.0],
                "rf_params": {
                    "freq_hz": 12e9,
                    "rf_schema_version": 1,
                    "clutter_mode": "worldcover_p2108_p833",
                    "clutter_percentile": 80,
                },
            },
            "coverage": {},
            "footprint": {},
            "cached_rf_params": {},
            "session_tles": {
                "source": "tle_list",
                "category_id": "cat-a",
                "satellites": [{"norad_id": 25544, "satname": "ISS"}],
            },
        }
        run_id = live_source_store.store_run(run)

        response = client.get(f"/get_session_tles?run_id={run_id}")
        data = response.get_json()

        assert response.status_code == 200
        assert data["source"] == "tle_list"
        assert data["category_id"] == "cat-a"
        assert data["count"] == 1
        assert us.point_analysis_ground == (12.9, 77.6)
        assert us.point_analysis_rf_params["clutter_percentile"] == 50
        assert us.session_tles["source"] == "current-session"

    def test_live_run_restore_routes_are_serialized(self):
        expected_endpoints = {
            "view",
            "globe",
            "poll",
            "get_timestep",
            "stop_recording",
            "view_poll",
            "stop_point_analysis",
            "footprint",
            "footprint_poll",
            "footprint_timestep",
            "stop_footprint_recording",
        }
        restoring_endpoints = set()
        unlocked_endpoints = []

        for rule in sp.APP.url_map.iter_rules():
            view_func = sp.APP.view_functions[rule.endpoint]
            source = inspect.getsource(inspect.unwrap(view_func))
            if "_restore_new_live_run_from_request(" not in source:
                continue
            restoring_endpoints.add(rule.endpoint)
            if not getattr(view_func, "_serializes_point_live_state", False):
                unlocked_endpoints.append(rule.endpoint)

        assert expected_endpoints <= restoring_endpoints
        assert unlocked_endpoints == []

    def test_saved_replay_epoch_uses_scenario_epoch_not_captured_at(self):
        epoch = sp._resolve_scenario_epoch(
            {},
            saved_tles={
                "captured_at": "2026-06-12T09:59:00Z",
                "scenario_epoch": "2026-06-12T10:00:00Z",
            },
            is_saved_replay=True,
        )

        assert epoch == dt.datetime(2026, 6, 12, 10, 0, tzinfo=dt.timezone.utc)

    def test_retrieve_run_does_not_touch_fresh_expiry(self, client):
        run_id = live_source_store.store_run(
            {
                "kind": "live_source_selection_v2",
                "analysis_mode": "point",
                "live_source": "tle_list",
                "payload_id": "payload-1",
                "satellites": [],
            }
        )

        db_path = live_source_store.get_db_path()
        with sqlite3.connect(str(db_path)) as conn:
            before = conn.execute("SELECT expires_at FROM live_runs WHERE run_id = ?", (run_id,)).fetchone()[0]

        assert live_source_store.retrieve_run(run_id) is not None

        with sqlite3.connect(str(db_path)) as conn:
            after = conn.execute("SELECT expires_at FROM live_runs WHERE run_id = ?", (run_id,)).fetchone()[0]

        assert after == before

    def test_retrieve_run_touches_expiry_without_exceeding_24h_hard_cap(self, client, monkeypatch):
        start = dt.datetime(2026, 7, 9, 0, 0, tzinfo=dt.timezone.utc)
        monkeypatch.setattr(live_source_store, "utc_now", lambda: start)
        run_id = live_source_store.store_run(
            {
                "kind": "live_source_selection_v2",
                "analysis_mode": "point",
                "live_source": "tle_list",
                "payload_id": "payload-1",
                "satellites": [],
            }
        )

        monkeypatch.setattr(live_source_store, "utc_now", lambda: start + dt.timedelta(minutes=10))
        assert live_source_store.retrieve_run(run_id) is not None

        db_path = live_source_store.get_db_path()
        with sqlite3.connect(str(db_path)) as conn:
            row = conn.execute(
                "SELECT expires_at, hard_expires_at FROM live_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()

        assert row[0] == "2026-07-09T00:40:00Z"
        assert row[1] == "2026-07-10T00:00:00Z"

        with sqlite3.connect(str(db_path)) as conn:
            conn.execute(
                "UPDATE live_runs SET expires_at = ? WHERE run_id = ?",
                ("2026-07-09T23:55:00Z", run_id),
            )

        monkeypatch.setattr(live_source_store, "utc_now", lambda: start + dt.timedelta(hours=23, minutes=40))
        assert live_source_store.retrieve_run(run_id) is not None

        with sqlite3.connect(str(db_path)) as conn:
            final_expiry = conn.execute("SELECT expires_at FROM live_runs WHERE run_id = ?", (run_id,)).fetchone()[0]

        assert final_expiry == "2026-07-10T00:00:00Z"

    @pytest.mark.parametrize(
        ("live_source", "provider"),
        [
            ("tle_list", "user_tle"),
            ("ids_names", "celestrak"),
        ],
    )
    def test_new_live_run_restores_across_isolated_clients_without_user_state(
        self, client, monkeypatch, live_source, provider
    ):
        payload = {
            "source": live_source,
            "provider": provider,
            "satellites": [{"norad_id": 25544, "satname": "ISS", "line1": ISS_L1, "line2": ISS_L2}],
        }
        payload_id = live_source_store.store_payload(live_source, payload)
        session_start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=1)
        tab_a_state = sp.get_user_state(USER_ID)
        tab_a_state.constellation_epoch = dt.datetime(2026, 7, 9, 5, 42, 30, tzinfo=dt.timezone.utc)
        tab_a_state.using_saved_epoch = True
        tab_a_state.sim_start_time = session_start
        tab_a_state.point_analysis_session_active = True
        tab_a_state.point_analysis_session_start = session_start
        tab_a_state.point_analysis_session_duration = 1800.0
        tab_a_state.point_analysis_ground = (12.9716, 77.5946)
        tab_a_state.point_analysis_rf_params = {
            "min_el_deg": 10,
            "freq_hz": 12e9,
            "rf_schema_version": 1,
            "clutter_mode": "disabled",
            "clutter_percentile": None,
        }
        tab_a_state.session_tles = {"source": live_source, "provider": provider, "satellites": payload["satellites"]}

        with sp.APP.test_request_context(f"/view?const_mode=live&live_source={live_source}&payload_id={payload_id}"):
            session["user"] = {"sub": USER_ID}
            run_id = sp._store_new_live_run(
                {"const_mode": "live", "live_source": live_source, "payload_id": payload_id},
                {**payload, "_payload_id": payload_id},
                tab_a_state,
                "point",
            )

        assert run_id

        tab_b_client = sp.APP.test_client()
        with tab_b_client.session_transaction() as tab_b_session:
            tab_b_session["user"] = {"sub": USER_ID}

        tab_b_state = UserState()
        assert tab_b_state.constellation_epoch is None
        assert tab_b_state.constellation_sats == []

        class GuardedUserStates(dict):
            def __getitem__(self, key):
                raise AssertionError("_USER_STATES must not be read during run_id restore")

            def get(self, key, default=None):
                raise AssertionError("_USER_STATES must not be read during run_id restore")

            def __contains__(self, key):
                raise AssertionError("_USER_STATES must not be read during run_id restore")

            def setdefault(self, key, default=None):
                raise AssertionError("_USER_STATES must not be mutated during run_id restore")

        monkeypatch.setattr(sp, "_USER_STATES", GuardedUserStates())
        monkeypatch.setattr(sp, "get_user_state", lambda user_id=None: tab_b_state)

        response = tab_b_client.get(f"/view_poll?run_id={run_id}")
        data = json.loads(response.data)

        assert response.status_code == 200
        assert len(data["satellites"]) == 1
        assert tab_b_state.constellation_epoch == dt.datetime(2026, 7, 9, 5, 42, 30, tzinfo=dt.timezone.utc)
        assert tab_b_state.point_analysis_session_active is True
        assert tab_b_state.point_analysis_ground == (12.9716, 77.5946)
        assert tab_b_state.point_analysis_rf_params["freq_hz"] == 12e9
        assert tab_b_state.session_tles["source"] == live_source
        assert len(tab_b_state.constellation_sats) == 1
        assert tab_b_state.constellation_sats[0]["norad_id"] == 25544

    @pytest.mark.parametrize(
        ("endpoint", "analysis_mode", "state_key"),
        [
            ("/stop_point_analysis", "point", "point_analysis"),
            ("/stop_recording", "coverage", "coverage"),
            ("/stop_footprint_recording", "footprint", "footprint"),
        ],
    )
    def test_stop_endpoint_updates_requested_live_run(self, client, endpoint, analysis_mode, state_key):
        session_start = "2026-07-09T05:42:31Z"
        run = {
            "kind": "live_source_selection_v2",
            "analysis_mode": analysis_mode,
            # Ownership is now required exactly (a missing user_id is not a
            # wildcard); the run must be owned by the authenticated caller.
            "user_id": USER_ID,
            "live_source": "tle_list",
            "payload_id": "payload-1",
            "provider": "user_tle",
            "scenario_epoch": "2026-07-09T05:42:30Z",
            "using_saved_epoch": True,
            "sim_start_time": session_start,
            "satellites": [{"norad_id": 25544, "satname": "ISS", "line1": ISS_L1, "line2": ISS_L2}],
            "coverage_aoi": {},
            "point_analysis": {
                "session_active": analysis_mode == "point",
                "session_start": session_start,
                "session_duration": 1800,
            },
            "coverage": {
                "session_active": analysis_mode == "coverage",
                "session_start": session_start,
                "session_duration": 1800,
            },
            "footprint": {
                "session_active": analysis_mode == "footprint",
                "session_start": session_start,
                "session_duration": 1800,
                "rf_params": {},
                "rx_power_threshold": -110,
            },
            "cached_rf_params": {},
            "session_tles": {"source": "tle_list", "provider": "user_tle", "satellites": []},
        }
        run_id = live_source_store.store_run(run)

        sp._USER_STATES.pop(USER_ID, None)
        response = client.post(f"{endpoint}?run_id={run_id}")

        assert response.status_code == 200
        updated = live_source_store.retrieve_run(run_id)
        assert updated[state_key]["session_active"] is False

    @pytest.mark.parametrize("stored_user_id", ["another-user", None])
    def test_foreign_or_unowned_run_is_rejected(self, client, stored_user_id):
        # Ownership requires EXACT user-id equality; a run owned by another user
        # OR carrying no user_id must NOT be bindable by the authenticated caller
        # (a missing user_id is not a legacy wildcard).
        run = {
            "kind": "live_source_selection_v2",
            "analysis_mode": "point",
            "live_source": "tle_list",
            "payload_id": "payload-x",
            "point_analysis": {"session_active": True, "session_start": "2026-07-09T05:42:31Z", "session_duration": 1800},
            "coverage": {},
            "footprint": {},
        }
        if stored_user_id is not None:
            run["user_id"] = stored_user_id
        run_id = live_source_store.store_run(run)
        sp._USER_STATES.pop(USER_ID, None)
        response = client.post(f"/stop_point_analysis?run_id={run_id}")
        assert response.status_code == 404

    def test_resolve_run_output_dir_scopes_new_live_logs(self, client, tmp_path, monkeypatch):
        monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)

        run_dir = sp.resolve_run_output_dir("abc-123")

        assert run_dir == tmp_path / "runs" / "abc-123"
        assert run_dir.exists()
        assert sp.resolve_run_output_dir(None) == tmp_path

    def test_footprint_poll_uses_safe_satellite_name_fallback(self, client, monkeypatch):
        us = sp.get_user_state(USER_ID)
        us.footprint_session_active = True
        us.footprint_session_start = dt.datetime.now(dt.timezone.utc)
        us.footprint_session_duration = 1800.0
        us.constellation_sats = [{"id": "SAT-A", "lat": 12.0, "lon": 77.0, "alt_km": 550.0}]
        us.footprint_rf_params = {}
        us.footprint_rx_power_threshold = -110.0
        us.cached_rf_params = {}

        monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(sp, "_radio_footprint_http", lambda *args, **kwargs: {"footprints": []})
        monkeypatch.setattr(sp, "_write_footprint_csv", lambda *args, **kwargs: None)
        monkeypatch.setattr(sp, "resolve_run_output_dir", lambda run_id=None: None)

        response = client.get("/footprint_poll")

        assert response.status_code == 200
        data = response.get_json()
        assert data["satellites"][0]["id"] == "SAT-A"
        assert data["satellites"][0]["name"] == "SAT-A"
