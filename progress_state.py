#!/usr/bin/env python3
"""
progress_state.py

Progress tracking for long-running coverage computation operations.
"""

from __future__ import annotations

import datetime as _dt
import threading
import time
from dataclasses import dataclass, field

from astra_shared.clutter_config import ClutterTally


@dataclass
class ProgressState:
    """
    Encapsulates progress tracking state for coverage computation.

    Attributes:
        messages: List of progress messages
        complete: Whether the operation is complete
        error: Error message if operation failed
        prepared_payload: Cached payload data for coverage display
        prepared_boundary: Cached boundary data for coverage display
    """

    messages: list[str] = field(default_factory=list)
    complete: bool = False
    error: str | None = None
    prepared_payload: dict | None = None
    prepared_boundary: dict | None = None
    prepared_coverage_by_run: dict[str, dict] = field(default_factory=dict)
    prepared_footprint_by_run: dict[str, dict] = field(default_factory=dict)
    prepared_view_data_by_run: dict[str, dict] = field(default_factory=dict)
    coverage_preparations_by_run: dict[str, dict] = field(default_factory=dict)
    footprint_preparations_by_run: dict[str, dict] = field(default_factory=dict)
    coverage_clutter_tally_by_run: dict[str, ClutterTally] = field(default_factory=dict)
    coverage_clutter_tally_target: ClutterTally | None = None
    point_clutter_tally_by_run: dict[str, ClutterTally] = field(default_factory=dict)
    point_clutter_tally_without_run_id: ClutterTally = field(default_factory=ClutterTally)
    point_preparations_by_run: dict[str, dict] = field(default_factory=dict)
    point_preparations_lock: threading.RLock = field(default_factory=threading.RLock)
    clutter_tally: ClutterTally = field(default_factory=ClutterTally)
    clutter_tally_lock: threading.Lock = field(default_factory=threading.Lock)

    def add_message(self, msg: str) -> None:
        """Add a progress message and print to console."""
        self.messages.append(msg)
        print(msg)

    def reset(self) -> None:
        """Reset all progress state for a new operation."""
        self.messages.clear()
        self.complete = False
        self.error = None
        self.prepared_payload = None
        self.prepared_boundary = None
        with self.clutter_tally_lock:
            self.point_clutter_tally_without_run_id = ClutterTally()
            self.clutter_tally = ClutterTally()
            self.coverage_clutter_tally_target = None

    def to_dict(self, retry_status: dict | None = None) -> dict:
        """Convert to dictionary for JSON response."""
        d: dict = {
            "messages": self.messages.copy(),
            "complete": self.complete,
            "error": self.error,
            "retry": retry_status or {"active": False},
        }
        return d


@dataclass
class RunExecution:
    """Process-local execution state for one user-owned preparation run."""

    run_id: str
    user_id: str
    analysis_mode: str
    state: UserState | None = None
    progress: ProgressState = field(default_factory=ProgressState)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    radio_engine_jobs: set[str] = field(default_factory=set)
    prepared_config: dict | None = None
    # The run's inputs as its loading route recorded them (R6-01); also
    # written to run_inputs.json in the run folder.
    run_inputs: dict | None = None
    lock: threading.RLock = field(default_factory=threading.RLock)
    compute_in_flight: bool = False
    state_version: int = 0
    lifecycle_generation: int = 0
    lifecycle_state: str = "active"
    failure: dict | None = None
    snapshot_version: int | None = None
    snapshot_generation: int | None = None
    persisted: bool = False
    durable_failure: bool = False
    # The Point CSV projection is healed once when a persisted run is first
    # restored in this process (startup/backstop), not on every poll.
    point_projection_repaired: bool = False
    last_touched: float = field(default_factory=time.monotonic)


@dataclass
class UserState:
    # Progress
    progress: ProgressState = field(default_factory=ProgressState)
    save_progress: dict = field(default_factory=lambda: {
        "active": False, "messages": [], "complete": False,
        "success": False, "error": None, "result": None,
    })
    save_lock: threading.Lock = field(default_factory=threading.Lock)

    engine_cancel_event: threading.Event = field(default_factory=threading.Event)
    radio_engine_jobs: set[str] = field(default_factory=set)
    run_registry: dict[str, RunExecution] = field(default_factory=dict)
    run_registry_lock: threading.RLock = field(default_factory=threading.RLock)
    current_run_id: str | None = None

    # Constellation
    constellation_epoch: _dt.datetime | None = None
    constellation_sats: list = field(default_factory=list)
    constellation_params: dict | None = None
    using_saved_epoch: bool = False

    # Coverage
    coverage_aoi: dict | None = None
    # Polygon-Based Coverage Prediction: session-scoped list of polygon metadata
    # entries (id, name, source, geojson_file, granularity_km, area_km2, ...).
    # Deliberately its own field rather than a key inside coverage_aoi, since
    # coverage_aoi is only populated once a run starts (see satellite_planner.py
    # around the AOI-parsing block) — polygons must be drawable/saveable on the
    # form page before any run has happened. The actual GeoJSON geometry is never
    # stored here; it lives on disk (see get_polygon_geojson_path in
    # satellite_planner.py) and is loaded on demand.
    coverage_polygons: list = field(default_factory=list)
    sim_start_time: _dt.datetime | None = None
    precomputed_timesteps: list = field(default_factory=list)
    replay_boundary: dict | None = None
    cached_polling_interval: float = 5.0
    cached_rf_params: dict = field(default_factory=dict)
    active_project_name: str | None = None

    # Live session (coverage)
    live_session_active: bool = False
    live_session_start: _dt.datetime | None = None
    live_session_duration: float = 0.0
    live_session_timesteps: list = field(default_factory=list)
    live_session_boundary_warning_sent: bool = False
    live_coverage_result_id: str | None = None
    live_configured_satellite_manifest: list = field(default_factory=list)

    # Point analysis
    point_analysis_session_active: bool = False
    point_analysis_session_start: _dt.datetime | None = None
    point_analysis_session_duration: float = 0.0
    point_analysis_ground: tuple | None = None
    point_analysis_rf_params: dict | None = None
    # The live run's Access Report window, minus its end and CSV binding
    # (added at stop). Per run: serialised in the run record, never trusted
    # from another tab's session (KD-ORB-2).
    point_analysis_run_window: dict | None = None
    precomputed_point_analysis_timesteps: list = field(default_factory=list)
    live_point_analysis_timesteps: list = field(default_factory=list)
    live_point_analysis_csv_rows: list = field(default_factory=list)
    live_point_analysis_projection_keys: set[str] = field(default_factory=set)
    # Run-local live Point handover state: per-satellite prior accepted serving
    # context ({sat_id: {previous_serving_target_id, previous_serving_target}})
    # and the last accepted millisecond instant (for out-of-order rejection).
    point_handover_state: dict = field(default_factory=dict)
    last_point_analysis_instant_ms: int | None = None
    # Semantic-content hash of the last accepted Point sample, to tell an exact
    # same-millisecond retry from a genuine collision (different content).
    last_point_analysis_semantic_hash: str | None = None
    point_live_sessions_by_run: dict[str, dict] = field(default_factory=dict)
    point_live_session_lock: threading.RLock = field(default_factory=threading.RLock)

    # Footprint
    footprint_session_active: bool = False
    footprint_session_start: _dt.datetime | None = None
    footprint_session_duration: float = 0.0
    footprint_rx_power_threshold: float = -110.0
    # Key of the last no-footprint warning logged for the live footprint
    # session (which satellites, which threshold), so a poll every few seconds
    # logs it when it changes, not every time.
    footprint_last_warning: tuple | None = None
    footprint_rf_params: dict = field(default_factory=dict)
    precomputed_footprints: list = field(default_factory=list)
    live_footprint_timesteps: list = field(default_factory=list)
    cached_footprint_polling_interval: float = 5.0
    footprint_replay_epoch: _dt.datetime | None = None
    multibeam_footprint_data: dict | None = None

    # TLEs
    saved_project_tles: dict | None = None
    session_tles: dict | None = None

    # Registry housekeeping
    last_access: float = 0.0

def create_progress_state() -> ProgressState:
    """Factory function to create a new ProgressState instance."""
    return ProgressState()
