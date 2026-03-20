#!/usr/bin/env python3
"""
E2E tests for satellite pass duration validation.

Validates that observed satellite pass durations from point_analysis.csv
do not exceed the theoretical maximum based on orbital mechanics.

Theoretical maximum pass duration formula:
- For satellite at altitude h with minimum elevation theta_min:
- alpha_max = arccos((R * cos(theta_min)) / (R + h)) - theta_min
- T_max = 2 * alpha_max / omega
- where omega = sqrt(GM / a^3) and a = R + h

Example: For h=550km, theta_min=10 deg:
- alpha_max = arccos(6371*cos(10)/(6371+550)) - 10 = 15 deg
- Orbital period = 5730s (95.5 min)
- T_max = 5730 * (30/360) = 477 seconds (7.9 minutes)

USAGE:
    pytest tests/e2e/test_pass_duration_validation.py -v
"""
import csv
import math
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import pytest
from playwright.sync_api import Page

from .helpers import run_synthetic_point_analysis, verify_csv_structure

# =============================================================================
# Constants
# =============================================================================

# Physical constants
EARTH_RADIUS_KM = 6371.0
GM = 3.986004418e14  # m^3/s^2 (Earth gravitational parameter)

# Test configuration for Bangalore ground station
BANGALORE_LAT = 12.9716
BANGALORE_LON = 77.5946

# Point analysis CSV columns
POINT_ANALYSIS_COLUMNS = [
    "timestamp",
    "sat_id",
    "rank",
    "sat_lat_deg",
    "sat_lon_deg",
    "sat_alt_km",
    "elevation_deg",
    "distance_km",
    "azimuth_deg",
    "off_axis_deg",
    "fspl_db",
    "pattern_db",
    "received_power_dbm",
]


# =============================================================================
# Data Types
# =============================================================================


class SatellitePass(NamedTuple):
    """Represents a single satellite pass over the ground station."""

    sat_id: str
    start_time: datetime
    end_time: datetime
    duration_seconds: float
    max_elevation_deg: float
    num_samples: int


# =============================================================================
# Theoretical Pass Duration Calculation
# =============================================================================


def calculate_theoretical_max_pass_duration(
    altitude_km: float,
    min_elevation_deg: float,
) -> float:
    """
    Calculate the theoretical maximum pass duration for a LEO satellite.

    This is the maximum time a satellite can be visible above the minimum
    elevation angle, occurring when the satellite passes directly overhead.

    Args:
        altitude_km: Satellite orbital altitude in kilometers
        min_elevation_deg: Minimum elevation angle in degrees

    Returns:
        Maximum pass duration in seconds

    Formula derivation:
        1. The geocentric angle from ground to satellite at min elevation:
           cos(rho + theta) = R/(R+h) where rho is Earth central angle
           Solving: alpha_max = arccos((R*cos(theta))/(R+h)) - theta

        2. For overhead pass, satellite traverses 2*alpha_max

        3. Angular velocity: omega = sqrt(GM/a^3) where a = R+h

        4. Time = 2*alpha_max / omega
    """
    R = EARTH_RADIUS_KM * 1000  # Convert to meters
    h = altitude_km * 1000  # Convert to meters
    a = R + h  # Semi-major axis (circular orbit)

    theta_rad = math.radians(min_elevation_deg)

    # Calculate maximum geocentric angle of visibility
    # At minimum elevation, the satellite is at the horizon edge of visibility
    cos_rho_plus_theta = R * math.cos(theta_rad) / a

    # Ensure valid acos input
    if cos_rho_plus_theta > 1.0:
        cos_rho_plus_theta = 1.0
    elif cos_rho_plus_theta < -1.0:
        cos_rho_plus_theta = -1.0

    rho_plus_theta = math.acos(cos_rho_plus_theta)
    alpha_max = rho_plus_theta - theta_rad  # Maximum Earth central angle

    # Orbital angular velocity (mean motion)
    omega = math.sqrt(GM / (a**3))  # rad/s

    # Maximum pass duration for overhead pass (traverses 2*alpha_max)
    t_max = 2 * alpha_max / omega

    return t_max


def calculate_orbital_period(altitude_km: float) -> float:
    """
    Calculate orbital period for circular orbit.

    Args:
        altitude_km: Orbital altitude in kilometers

    Returns:
        Orbital period in seconds
    """
    R = EARTH_RADIUS_KM * 1000
    h = altitude_km * 1000
    a = R + h

    period = 2 * math.pi * math.sqrt(a**3 / GM)
    return period


# =============================================================================
# Pass Detection from CSV
# =============================================================================


def parse_point_analysis_csv(csv_path: Path) -> list[dict]:
    """
    Parse point_analysis.csv into list of row dictionaries.

    Args:
        csv_path: Path to point_analysis.csv

    Returns:
        List of row dictionaries with parsed values
    """
    rows = []
    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            # Handle ISO format with or without Z suffix
            ts = row["timestamp"]
            if ts.endswith("Z"):
                ts = ts[:-1] + "+00:00"
            elif "+" not in ts and "-" not in ts[10:]:
                # No timezone info, treat as UTC
                pass

            try:
                timestamp = datetime.fromisoformat(ts)
            except ValueError:
                # Fallback for non-standard formats
                timestamp = datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")

            parsed = {
                "timestamp": timestamp,
                "sat_id": row["sat_id"],
                "elevation_deg": float(row["elevation_deg"]),
                "sat_alt_km": float(row["sat_alt_km"]),
                "rank": int(row["rank"]),
            }
            rows.append(parsed)
    return rows


def detect_satellite_passes(
    rows: list[dict],
    step_s: float,
    gap_threshold_factor: float = 2.5,
) -> list[SatellitePass]:
    """
    Detect individual satellite passes from point analysis data.

    A pass is a continuous period where a satellite is visible (in the CSV).
    Passes are separated by gaps larger than gap_threshold_factor * step_s.

    Args:
        rows: Parsed CSV rows sorted by timestamp
        step_s: Simulation time step in seconds
        gap_threshold_factor: Factor to determine pass separation

    Returns:
        List of detected SatellitePass objects
    """
    if not rows:
        return []

    # Group rows by satellite ID
    sat_observations: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        sat_observations[row["sat_id"]].append(row)

    passes = []
    gap_threshold = gap_threshold_factor * step_s

    for sat_id, observations in sat_observations.items():
        # Sort observations by timestamp
        observations.sort(key=lambda x: x["timestamp"])

        if not observations:
            continue

        # Detect passes by finding gaps in visibility
        current_pass_start = observations[0]["timestamp"]
        current_pass_elevations = [observations[0]["elevation_deg"]]
        prev_time = observations[0]["timestamp"]

        for i in range(1, len(observations)):
            obs = observations[i]
            time_gap = (obs["timestamp"] - prev_time).total_seconds()

            if time_gap > gap_threshold:
                # End of current pass, start new pass
                sat_pass = SatellitePass(
                    sat_id=sat_id,
                    start_time=current_pass_start,
                    end_time=prev_time,
                    duration_seconds=(prev_time - current_pass_start).total_seconds(),
                    max_elevation_deg=max(current_pass_elevations),
                    num_samples=len(current_pass_elevations),
                )
                passes.append(sat_pass)

                # Start new pass
                current_pass_start = obs["timestamp"]
                current_pass_elevations = [obs["elevation_deg"]]
            else:
                current_pass_elevations.append(obs["elevation_deg"])

            prev_time = obs["timestamp"]

        # Add final pass
        if current_pass_elevations:
            sat_pass = SatellitePass(
                sat_id=sat_id,
                start_time=current_pass_start,
                end_time=prev_time,
                duration_seconds=(prev_time - current_pass_start).total_seconds(),
                max_elevation_deg=max(current_pass_elevations),
                num_samples=len(current_pass_elevations),
            )
            passes.append(sat_pass)

    return passes


# =============================================================================
# Test Classes
# =============================================================================


class TestTheoreticalPassDuration:
    """Unit tests for the theoretical pass duration calculation."""

    def test_550km_10deg_elevation(self):
        """
        Verify theoretical max pass duration for 550km altitude, 10 deg min elevation.

        Expected: approximately 476 seconds (7.9 minutes)

        Formula derivation:
        - Earth central angle at min elevation: arccos(R*cos(θ)/(R+h)) - θ ≈ 15°
        - For overhead pass, satellite traverses 2×15° = 30° of geocentric angle
        - Orbital period at 550km: ~95.5 min (5730s)
        - Pass duration: 5730 × (30/360) ≈ 477 seconds
        """
        t_max = calculate_theoretical_max_pass_duration(
            altitude_km=550,
            min_elevation_deg=10,
        )

        # Should be approximately 476 seconds (allow 5% tolerance)
        assert 450 < t_max < 500, f"Expected ~476s, got {t_max:.1f}s"

    def test_higher_min_elevation_shorter_pass(self):
        """Higher minimum elevation should result in shorter max pass duration."""
        t_10deg = calculate_theoretical_max_pass_duration(550, 10)
        t_30deg = calculate_theoretical_max_pass_duration(550, 30)
        t_60deg = calculate_theoretical_max_pass_duration(550, 60)

        assert t_30deg < t_10deg, "30 deg should have shorter pass than 10 deg"
        assert t_60deg < t_30deg, "60 deg should have shorter pass than 30 deg"

    def test_higher_altitude_longer_pass(self):
        """Higher altitude should result in longer max pass duration."""
        t_350km = calculate_theoretical_max_pass_duration(350, 10)
        t_550km = calculate_theoretical_max_pass_duration(550, 10)
        t_1200km = calculate_theoretical_max_pass_duration(1200, 10)

        assert t_550km > t_350km, "550km should have longer pass than 350km"
        assert t_1200km > t_550km, "1200km should have longer pass than 550km"

    def test_orbital_period_calculation(self):
        """Verify orbital period calculation for known altitudes."""
        # ISS at ~400km: period ~92 minutes
        period_400 = calculate_orbital_period(400)
        assert 5400 < period_400 < 5700, f"Expected ~5520s for 400km, got {period_400:.0f}s"

        # Starlink at 550km: period ~95.5 minutes
        period_550 = calculate_orbital_period(550)
        assert 5700 < period_550 < 5850, f"Expected ~5760s for 550km, got {period_550:.0f}s"


@pytest.mark.e2e
class TestPassDurationValidation:
    """
    E2E tests validating satellite pass durations against theoretical limits.
    """

    def test_passes_do_not_exceed_theoretical_maximum(
        self,
        page: Page,
        base_url: str,
        project_root: Path,
        csv_cleanup,
    ):
        """
        Validate that no observed pass exceeds the theoretical maximum duration.

        Test configuration:
        - Ground station: Bangalore (12.97 N, 77.59 E)
        - Constellation: Walker Star, 6 planes x 10 sats, 550km, 53 deg inclination
        - Simulation: 6 hours duration, 30 second step
        - Minimum elevation: 10 degrees

        Validation:
        - All passes should be <= theoretical max + 10% tolerance
        - Tolerance accounts for:
          - Discrete time sampling (step size)
          - Ground station not at equator
          - Non-overhead passes
        """
        ALTITUDE_KM = 550
        MIN_EL_DEG = 10
        DURATION_H = 6.0
        STEP_S = 30
        TOLERANCE = 0.10  # 10% tolerance

        # Calculate theoretical maximum
        t_max_theoretical = calculate_theoretical_max_pass_duration(ALTITUDE_KM, MIN_EL_DEG)
        t_max_with_tolerance = t_max_theoretical * (1 + TOLERANCE)

        # Run simulation
        result_page = run_synthetic_point_analysis(
            page,
            base_url,
            num_planes="6",
            sats_per_plane="10",
            altitude_km=str(ALTITUDE_KM),
            inclination_deg="53",  # Higher than Bangalore latitude for visibility
            duration_h=str(DURATION_H),
            step_s=str(STEP_S),
            point_lat=str(BANGALORE_LAT),
            point_lon=str(BANGALORE_LON),
            min_el=str(MIN_EL_DEG),
        )
        result_page.wait_for_load_state("networkidle", timeout=180000)

        # Verify CSV was created
        csv_path = project_root / "point_analysis.csv"
        assert csv_path.exists(), "point_analysis.csv was not created"

        # Verify CSV structure
        success, message = verify_csv_structure(csv_path, POINT_ANALYSIS_COLUMNS)
        assert success, message

        # Parse CSV and detect passes
        rows = parse_point_analysis_csv(csv_path)
        assert len(rows) > 0, "No data rows in CSV"

        passes = detect_satellite_passes(rows, STEP_S)
        assert len(passes) > 0, "No satellite passes detected"

        # Validate pass durations
        violations = []
        for sat_pass in passes:
            # Only validate passes with enough samples (exclude partial passes at boundaries)
            if sat_pass.num_samples < 3:
                continue

            if sat_pass.duration_seconds > t_max_with_tolerance:
                violations.append(
                    f"{sat_pass.sat_id}: duration={sat_pass.duration_seconds:.1f}s "
                    f"(max allowed={t_max_with_tolerance:.1f}s, "
                    f"max_el={sat_pass.max_elevation_deg:.1f} deg)"
                )

        assert not violations, (
            f"Pass duration violations (theoretical max={t_max_theoretical:.1f}s, "
            f"tolerance={TOLERANCE*100:.0f}%):\n" + "\n".join(violations)
        )

        # Log pass statistics for debugging
        durations = [p.duration_seconds for p in passes if p.num_samples >= 3]
        if durations:
            print("\nPass duration statistics:")
            print(f"  Theoretical max: {t_max_theoretical:.1f}s")
            print(f"  Observed passes: {len(durations)}")
            print(f"  Min duration: {min(durations):.1f}s")
            print(f"  Max duration: {max(durations):.1f}s")
            print(f"  Avg duration: {sum(durations)/len(durations):.1f}s")

    def test_pass_duration_with_higher_min_elevation(
        self,
        page: Page,
        base_url: str,
        project_root: Path,
        csv_cleanup,
    ):
        """
        Validate pass durations with higher minimum elevation (30 deg).

        Higher min elevation should result in shorter passes.
        """
        ALTITUDE_KM = 550
        MIN_EL_DEG = 30
        DURATION_H = 4.0
        STEP_S = 30
        TOLERANCE = 0.10

        t_max_theoretical = calculate_theoretical_max_pass_duration(ALTITUDE_KM, MIN_EL_DEG)
        t_max_with_tolerance = t_max_theoretical * (1 + TOLERANCE)

        result_page = run_synthetic_point_analysis(
            page,
            base_url,
            num_planes="6",
            sats_per_plane="10",
            altitude_km=str(ALTITUDE_KM),
            inclination_deg="53",
            duration_h=str(DURATION_H),
            step_s=str(STEP_S),
            point_lat=str(BANGALORE_LAT),
            point_lon=str(BANGALORE_LON),
            min_el=str(MIN_EL_DEG),
        )
        result_page.wait_for_load_state("networkidle", timeout=120000)

        csv_path = project_root / "point_analysis.csv"
        assert csv_path.exists(), "point_analysis.csv was not created"

        rows = parse_point_analysis_csv(csv_path)
        passes = detect_satellite_passes(rows, STEP_S)

        # Validate no pass exceeds theoretical maximum
        violations = []
        for sat_pass in passes:
            if sat_pass.num_samples < 3:
                continue
            if sat_pass.duration_seconds > t_max_with_tolerance:
                violations.append(
                    f"{sat_pass.sat_id}: {sat_pass.duration_seconds:.1f}s > {t_max_with_tolerance:.1f}s"
                )

        assert not violations, "Pass duration violations:\n" + "\n".join(violations)


@pytest.mark.e2e
class TestPassCharacteristics:
    """Tests for pass characteristics and patterns."""

    def test_multiple_passes_detected(
        self,
        page: Page,
        base_url: str,
        project_root: Path,
        csv_cleanup,
    ):
        """
        Verify that multiple passes are detected over a multi-hour simulation.

        With a 60-satellite Walker constellation over 6 hours,
        there should be multiple passes over Bangalore.
        """
        DURATION_H = 6.0
        STEP_S = 60

        result_page = run_synthetic_point_analysis(
            page,
            base_url,
            num_planes="6",
            sats_per_plane="10",
            altitude_km="550",
            inclination_deg="53",
            duration_h=str(DURATION_H),
            step_s=str(STEP_S),
            point_lat=str(BANGALORE_LAT),
            point_lon=str(BANGALORE_LON),
            min_el="10",
        )
        result_page.wait_for_load_state("networkidle", timeout=180000)

        csv_path = project_root / "point_analysis.csv"
        rows = parse_point_analysis_csv(csv_path)
        passes = detect_satellite_passes(rows, STEP_S)

        # Filter to complete passes (not truncated at simulation boundaries)
        complete_passes = [p for p in passes if p.num_samples >= 3]

        # With 60 satellites over 6 hours, expect at least 10 passes
        assert len(complete_passes) >= 10, (
            f"Expected at least 10 passes, got {len(complete_passes)}"
        )

    def test_pass_max_elevation_correlation(
        self,
        page: Page,
        base_url: str,
        project_root: Path,
        csv_cleanup,
    ):
        """
        Verify correlation between pass duration and maximum elevation.

        Higher elevation passes (more overhead) should generally be longer.
        """
        DURATION_H = 4.0
        STEP_S = 30

        result_page = run_synthetic_point_analysis(
            page,
            base_url,
            num_planes="6",
            sats_per_plane="10",
            altitude_km="550",
            inclination_deg="53",
            duration_h=str(DURATION_H),
            step_s=str(STEP_S),
            point_lat=str(BANGALORE_LAT),
            point_lon=str(BANGALORE_LON),
            min_el="10",
        )
        result_page.wait_for_load_state("networkidle", timeout=120000)

        csv_path = project_root / "point_analysis.csv"
        rows = parse_point_analysis_csv(csv_path)
        passes = detect_satellite_passes(rows, STEP_S)

        complete_passes = [p for p in passes if p.num_samples >= 3]

        if len(complete_passes) < 4:
            pytest.skip("Not enough passes for correlation analysis")

        # Split into high-elevation and low-elevation passes
        elevations = [p.max_elevation_deg for p in complete_passes]
        median_el = sorted(elevations)[len(elevations) // 2]

        high_el_passes = [p for p in complete_passes if p.max_elevation_deg >= median_el]
        low_el_passes = [p for p in complete_passes if p.max_elevation_deg < median_el]

        if high_el_passes and low_el_passes:
            avg_high_duration = sum(p.duration_seconds for p in high_el_passes) / len(
                high_el_passes
            )
            avg_low_duration = sum(p.duration_seconds for p in low_el_passes) / len(
                low_el_passes
            )

            # High elevation passes should be longer (or at least not shorter)
            assert avg_high_duration >= avg_low_duration * 0.8, (
                f"High elevation passes ({avg_high_duration:.1f}s avg) should not be "
                f"significantly shorter than low elevation passes ({avg_low_duration:.1f}s avg)"
            )
