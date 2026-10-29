"""
E2E tests for RF output validation via coverage_grid.csv parsing.

Tests run HTTP requests against the Flask server, wait for CSV generation,
then validate RF calculations against known formulas.

USAGE:
    1. Start the server manually first (if not already running):
       set PYTHONIOENCODING=utf-8
       python satellite_planner.py

    2. Run the tests:
       pytest tests/e2e/test_coverage_rf_validation.py -v

    OR run all E2E tests:
       pytest tests/e2e/ -v

Validates:
1. FSPL formula: 20*log10(d_m) + 20*log10(f_hz) - 147.55
2. Received Power formula: EIRP + pattern + rx_gain - fspl - clutter + 30
3. Gaussian antenna pattern: max(-30, -12*(theta/BW)^2)
4. Bessel antenna pattern: 10*log10(4*(J1(x)/x)^2)
5. Best satellite selection (highest Received Power per grid point)
6. Distance-elevation geometric consistency
"""

import socket
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import requests

# Get project root (tests/e2e -> project root)
PROJECT_ROOT = Path(__file__).parent.parent.parent
CSV_PATH = PROJECT_ROOT / "coverage_grid.csv"

# Server configuration - use same as conftest.py
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8001
BASE_URL = f"http://{SERVER_HOST}:{SERVER_PORT}"


def coverage_csv_candidates() -> list[Path]:
    """Return all possible coverage_grid.csv locations, newest first.

    The app now writes simulation outputs to the authenticated user's
    projects/<user>/Current folder instead of the app root. Keep the legacy root
    path as a fallback for older servers.
    """
    candidates = [CSV_PATH]
    projects_dir = PROJECT_ROOT / "projects"
    if projects_dir.exists():
        candidates.extend(projects_dir.glob("*/Current/coverage_grid.csv"))
    return sorted((p for p in candidates if p.exists()), key=lambda p: p.stat().st_mtime, reverse=True)


def is_server_running() -> bool:
    """Check if the server is running on the expected port."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(2)
            return s.connect_ex((SERVER_HOST, SERVER_PORT)) == 0
    except Exception:
        return False


def wait_for_csv(since: float, timeout: int = 120) -> Path | None:
    """Poll until a fresh coverage CSV exists and has content."""
    start = time.time()
    while time.time() - start < timeout:
        for filepath in coverage_csv_candidates():
            if filepath.stat().st_mtime >= since and filepath.stat().st_size > 100:
                # Wait a bit more to ensure file is fully written
                time.sleep(1)
                return filepath
        time.sleep(2)
    return None


def wait_for_progress_complete(base_url: str, timeout: int = 180) -> bool:
    """Poll /globe_progress endpoint until computation is complete."""
    start = time.time()
    while time.time() - start < timeout:
        try:
            resp = requests.get(f"{base_url}/globe_progress", timeout=5)
            if resp.status_code == 200:
                data = resp.json()
                pct = data.get("percent", 0)
                if pct >= 100:
                    return True
                if data.get("error"):
                    raise RuntimeError(f"Progress error: {data['error']}")
            # Also check if CSV already exists (computation may have completed)
            if coverage_csv_candidates():
                return True
        except requests.RequestException:
            pass
        time.sleep(2)
    return False


def run_coverage_simulation(params: dict, timeout: int = 120) -> pd.DataFrame:
    """
    Submit coverage prediction form and wait for CSV.

    Args:
        params: Form parameters to send
        timeout: Max wait time in seconds

    Returns:
        DataFrame with coverage grid data
    """
    # Clean up legacy root CSV if present; Current-folder outputs are selected
    # by fresh mtime instead of deleting other users' files.
    if CSV_PATH.exists():
        try:
            CSV_PATH.unlink()
        except PermissionError:
            pytest.skip("Cannot delete existing CSV (file may be open)")

    # Build full parameter set with defaults
    # Use larger constellation to ensure coverage at any time
    full_params = {
        "const_mode": "synthetic",
        "analysis_mode": "coverage",
        # Constellation defaults - enough sats for reliable coverage
        "num_planes": 6,
        "sats_per_plane": 22,
        "altitude_km": 550,
        "inclination_deg": 53,
        "raan_spacing": 0,
        "phase_offset": 0,
        # Coverage area defaults
        "cov_lat": 35.6762,
        "cov_lon": 139.6503,
        "cov_side": 400,
        "grid_granularity": 25,
        "min_el_deg": 10,
        # RF defaults
        "eirp": 70.0,
        "rx_gain": 0.0,
        "frequency": 12.0,  # GHz
        "antenna_model": "gaussian",
        "beamwidth": 3.0,
        "aperture_radius_wl": 10,
        "rf_schema_version": 1,
        "clutter_mode": "disabled",
        # Temporal defaults (minimal for testing)
        "coverage_duration_h": 0.05,  # 3 minutes
        "coverage_step_s": 60,
        "time_mult": 1,
        "refresh_sec": 5,
        # Country preset (empty = use cov_lat/cov_lon)
        "country": "",
    }
    full_params.update(params)

    # Call /globe?prepare=1 to trigger computation directly
    full_params["prepare"] = "1"
    url = f"{BASE_URL}/globe"
    run_started_at = time.time()
    try:
        # Trigger computation (this may take a while)
        response = requests.get(url, params=full_params, timeout=timeout)
        response.raise_for_status()

        # Wait for CSV to be written (computation happens during the request)
        # Use longer timeout for back-to-back simulations
        csv_path = wait_for_csv(run_started_at, timeout=60)
        if csv_path is None:
            pytest.fail("CSV file not created in app root or any user's Current folder")

    except requests.RequestException as e:
        pytest.fail(f"Request failed: {e}")

    # Parse and return CSV
    try:
        df = pd.read_csv(csv_path)
        if df.empty:
            pytest.fail("CSV file is empty")

        # Filter out points with no visible satellite
        df_visible = df[df["sat_id"] != "NO_VISIBLE_SAT"]
        if len(df_visible) == 0:
            pytest.fail("No grid points with visible satellites - try larger constellation")

        return df_visible
    except Exception as e:
        pytest.fail(f"Failed to parse CSV: {e}")


# =============================================================================
# Test Fixtures
# =============================================================================


@pytest.fixture(scope="module")
def ensure_server(flask_server):
    """
    Ensure Flask server is running.

    Uses flask_server fixture from conftest.py which either:
    - Uses an already-running server (dev mode)
    - Starts a new server subprocess

    If server cannot be started, tests will be skipped.
    """
    # Check if server is accessible
    if not is_server_running():
        pytest.skip(
            "Flask server not running. Start it manually with:\n"
            "  set PYTHONIOENCODING=utf-8 && python satellite_planner.py"
        )
    yield


@pytest.fixture
def csv_cleanup():
    """Clean up CSV files before and after test."""
    if CSV_PATH.exists():
        try:
            CSV_PATH.unlink()
        except PermissionError:
            pass
    yield
    # Keep CSV after test for debugging


# =============================================================================
# Test 1: FSPL Formula Validation
# =============================================================================


class TestFSPLFormula:
    """Verify Free-Space Path Loss matches the standard formula."""

    def test_fspl_matches_formula(self, ensure_server, csv_cleanup):
        """
        FSPL should equal: 20*log10(d_m) + 20*log10(f_hz) - 147.55

        Tolerance: 0.1 dB (accounts for floating point precision)
        """
        FREQ_GHZ = 12.0
        FREQ_HZ = FREQ_GHZ * 1e9

        df = run_coverage_simulation(
            {
                "cov_lat": 35.6762,
                "cov_lon": 139.6503,
                "cov_side": 200,
                "grid_granularity": 25,
                "frequency": FREQ_GHZ,
            }
        )

        errors = []
        for idx, row in df.iterrows():
            distance_m = row["distance_km"] * 1000
            expected_fspl = 20 * np.log10(distance_m) + 20 * np.log10(FREQ_HZ) - 147.55
            actual_fspl = row["fspl_db"]

            if abs(actual_fspl - expected_fspl) > 0.1:
                errors.append(
                    f"Row {idx}: FSPL mismatch at ({row['lat']:.2f}, {row['lon']:.2f}): "
                    f"expected {expected_fspl:.2f} dB, got {actual_fspl:.2f} dB"
                )

        assert not errors, "FSPL formula errors:\n" + "\n".join(errors[:10])

    def test_fspl_increases_with_distance(self, ensure_server, csv_cleanup):
        """
        FSPL should increase with distance (6 dB per doubling of distance).
        """
        df = run_coverage_simulation(
            {
                "cov_side": 600,  # Larger area for distance variation
                "grid_granularity": 50,
            }
        )

        # Sort by distance and check FSPL trend
        df_sorted = df.sort_values("distance_km")

        # Compare first and last quartiles
        n = len(df_sorted)
        near_avg_fspl = df_sorted.head(n // 4)["fspl_db"].mean()
        far_avg_fspl = df_sorted.tail(n // 4)["fspl_db"].mean()

        assert far_avg_fspl > near_avg_fspl, (
            f"FSPL should increase with distance: near={near_avg_fspl:.2f}, far={far_avg_fspl:.2f}"
        )


# =============================================================================
# Test 2: Received Power Formula Validation
# =============================================================================


class TestReceivedPowerFormula:
    """Verify Received Power calculation matches the link budget equation."""

    def test_received_power_matches_formula(self, ensure_server, csv_cleanup):
        """
        Received Power should equal: EIRP + pattern + rx_gain - fspl - clutter + 30

        The +30 converts dBW to dBm.
        Tolerance: 0.1 dB
        """
        EIRP_DBW = 70.0
        RX_GAIN_DBI = 0.0

        df = run_coverage_simulation(
            {
                "eirp": EIRP_DBW,
                "rx_gain": RX_GAIN_DBI,
                "clutter_mode": "disabled",  # Zero clutter for clean test
                "additional_losses_db": 0.0,  # Explicitly zero for clean formula test
                "polarization_loss_db": 0.0,
            }
        )

        # Additional losses explicitly set to 0 for clean formula validation
        ADDITIONAL_LOSSES_DB = 0.0
        POLARIZATION_LOSS_DB = 0.0

        errors = []
        for idx, row in df.iterrows():
            expected_received_power = (
                EIRP_DBW
                + row["pattern_db"]
                + RX_GAIN_DBI
                - row["fspl_db"]
                - row["clutter_db"]
                - ADDITIONAL_LOSSES_DB
                - POLARIZATION_LOSS_DB
                + 30  # dBW to dBm conversion
            )
            actual_received_power = row["received_power_dbm"]

            if abs(actual_received_power - expected_received_power) > 0.1:
                errors.append(
                    f"Row {idx}: Received Power mismatch: expected {expected_received_power:.2f}, got {actual_received_power:.2f}"
                )

        assert not errors, "Received Power formula errors:\n" + "\n".join(errors[:10])

    def test_received_power_increases_with_eirp(self, ensure_server, csv_cleanup):
        """Higher EIRP should result in higher Received Power."""
        # Run with low EIRP
        df_low = run_coverage_simulation(
            {
                "eirp": 60.0,
                "cov_side": 100,
                "grid_granularity": 25,
            }
        )
        avg_rx_power_low = df_low["received_power_dbm"].mean()

        # Clean CSV for second run and wait for server to stabilize
        if CSV_PATH.exists():
            CSV_PATH.unlink()
        time.sleep(2)  # Allow server to finish any cleanup

        # Run with high EIRP
        df_high = run_coverage_simulation(
            {
                "eirp": 80.0,
                "cov_side": 100,
                "grid_granularity": 25,
            }
        )
        avg_rx_power_high = df_high["received_power_dbm"].mean()

        # 20 dB EIRP increase should give ~20 dB Received Power increase
        rx_power_diff = avg_rx_power_high - avg_rx_power_low
        assert 15 < rx_power_diff < 25, (
            f"20 dB EIRP increase should give ~20 dB Received Power increase, got {rx_power_diff:.2f} dB"
        )


# =============================================================================
# Test 3: Gaussian Antenna Pattern Validation
# =============================================================================


class TestGaussianPattern:
    """Verify Gaussian antenna pattern calculation."""

    def test_gaussian_pattern_formula(self, ensure_server, csv_cleanup):
        """
        Gaussian pattern should equal: max(-30, -12*(theta/BW)^2)

        Where theta is off-axis angle and BW is 3dB beamwidth.
        """
        BEAMWIDTH = 3.0

        df = run_coverage_simulation(
            {
                "antenna_model": "gaussian",
                "beamwidth": BEAMWIDTH,
                "cov_side": 600,  # Wide area for various off-axis angles
                "grid_granularity": 30,
            }
        )

        errors = []
        for idx, row in df.iterrows():
            theta = row["off_axis_deg"]
            expected_pattern = max(-30.0, -12 * (theta / BEAMWIDTH) ** 2)
            actual_pattern = row["pattern_db"]

            if abs(actual_pattern - expected_pattern) > 0.2:
                errors.append(
                    f"Row {idx}: Pattern mismatch at theta={theta:.2f}°: "
                    f"expected {expected_pattern:.2f}, got {actual_pattern:.2f}"
                )

        assert not errors, "Gaussian pattern errors:\n" + "\n".join(errors[:10])

    def test_pattern_decreases_with_off_axis(self, ensure_server, csv_cleanup):
        """Pattern gain should decrease as off-axis angle increases (or be at floor)."""
        df = run_coverage_simulation(
            {
                "antenna_model": "gaussian",
                "beamwidth": 3.0,
            }
        )

        # Compare pattern at different off-axis angles
        # Points with smaller off-axis should have higher (less negative) pattern gain
        # OR all points might be at the -30 dB floor if coverage area is far from nadir
        median_off_axis = df["off_axis_deg"].median()
        near_axis = df[df["off_axis_deg"] < median_off_axis]
        far_axis = df[df["off_axis_deg"] >= median_off_axis]

        if not near_axis.empty and not far_axis.empty:
            near_pattern_avg = near_axis["pattern_db"].mean()
            far_pattern_avg = far_axis["pattern_db"].mean()

            # Either near > far (expected decrease) OR both at floor (-30 dB)
            at_floor = near_pattern_avg <= -29.9 and far_pattern_avg <= -29.9
            pattern_decreases = near_pattern_avg >= far_pattern_avg

            assert at_floor or pattern_decreases, (
                f"Pattern should decrease with off-axis or be at floor: near={near_pattern_avg:.2f}, far={far_pattern_avg:.2f}"
            )

    def test_pattern_floor_at_minus_30(self, ensure_server, csv_cleanup):
        """Gaussian pattern should have floor at -30 dB."""
        df = run_coverage_simulation(
            {
                "antenna_model": "gaussian",
                "beamwidth": 3.0,
                "cov_side": 1000,  # Very wide area
                "grid_granularity": 50,
            }
        )

        # All pattern values should be >= -30 dB
        min_pattern = df["pattern_db"].min()
        assert min_pattern >= -30.5, f"Pattern floor should be -30 dB, got {min_pattern:.2f} dB"


# =============================================================================
# Test 4: Bessel Antenna Pattern Validation
# =============================================================================


class TestBesselPattern:
    """Verify Bessel antenna pattern calculation."""

    def test_bessel_pattern_formula(self, ensure_server, csv_cleanup):
        """
        Verify Bessel pattern matches: 10*log10(4*(J1(x)/x)^2)
        where x = k * aperture * sin(off_axis)

        Takes 10 random rows above -30 dB and validates formula.
        """
        from scipy.special import j1

        APERTURE_WL = 10.0
        FREQ_GHZ = 12.0
        FREQ_HZ = FREQ_GHZ * 1e9
        c = 299792458.0
        MAX_GAIN_DBI = 90.0  # parse_rf_params limits this to 60 dBi; the Bessel pattern has no floor

        # Aperture in meters = wavelengths * wavelength
        wavelength_m = c / FREQ_HZ
        aperture_m = APERTURE_WL * wavelength_m
        k = 2 * np.pi * FREQ_HZ / c

        df = run_coverage_simulation(
            {
                "antenna_model": "bessel",
                "aperture_radius_wl": APERTURE_WL,
                "frequency": FREQ_GHZ,
                "max_gain_dbi": MAX_GAIN_DBI,
                "cov_side": 600,
                "grid_granularity": 30,
            }
        )

        # Keep rows above -30 dB and drop placeholder values. Below -30 dB the rows sit on
        # the steep flanks of the nulls, where the 0.01 deg angle rounding moves the gain
        # by more than the 2 dB tolerance.
        df_valid = df[(df["pattern_db"] > -30.0) & (df["pattern_db"] < 1)]

        if len(df_valid) < 10:
            pytest.skip(f"Not enough valid points ({len(df_valid)})")

        # Sample 10 random rows
        sample = df_valid.sample(n=min(10, len(df_valid)), random_state=42)

        errors = []
        for _idx, row in sample.iterrows():
            theta_rad = np.radians(row["off_axis_deg"])
            x = k * aperture_m * np.sin(theta_rad)

            if abs(x) < 1e-10:
                expected = 0.0  # Boresight
            else:
                # Formula: 10*log10(4*(J1(x)/x)^2) = 10*log10((2*J1(x)/x)^2)
                bessel_term = 2.0 * j1(x) / x
                expected = 10.0 * np.log10(bessel_term**2)

            actual = row["pattern_db"]

            # Bessel sidelobes oscillate rapidly - allow 2 dB tolerance
            if abs(actual - expected) > 2.0:
                errors.append(f"off_axis={row['off_axis_deg']:.2f}°: expected {expected:.2f} dB, got {actual:.2f} dB")

        assert not errors, "Bessel pattern formula errors:\n" + "\n".join(errors)

    def test_bessel_pattern_values(self, ensure_server, csv_cleanup):
        """Bessel pattern should produce valid gain values."""
        df = run_coverage_simulation(
            {
                "antenna_model": "bessel",
                "beamwidth": 3.0,
                "aperture_radius_wl": 10,
            }
        )

        # All pattern values should be finite and <= 0 (normalized to boresight)
        assert df["pattern_db"].notna().all(), "Pattern contains NaN values"
        assert (df["pattern_db"] <= 0.1).all(), (
            f"Pattern should be <= 0 dB (normalized), max={df['pattern_db'].max():.2f}"
        )


# =============================================================================
# Test 5: Best Satellite Selection
# =============================================================================


class TestSatelliteSelection:
    """Verify that the best satellite is selected per grid point."""

    def test_received_power_in_reasonable_range(self, ensure_server, csv_cleanup):
        """Received Power values should be in expected LEO range."""
        # Use default constellation size (6 planes x 22 sats) for reliable coverage
        df = run_coverage_simulation(
            {
                "cov_side": 400,
                "grid_granularity": 30,
            }
        )

        # LEO Received Power typically -120 to -80 dBm
        min_rx_power = df["received_power_dbm"].min()
        max_rx_power = df["received_power_dbm"].max()

        assert min_rx_power > -150, f"Received Power too low: {min_rx_power:.2f} dBm"
        assert max_rx_power < -30, f"Received Power too high: {max_rx_power:.2f} dBm"

    def test_elevation_above_minimum(self, ensure_server, csv_cleanup):
        """All selected satellites should have elevation >= min_el."""
        MIN_EL = 15.0

        df = run_coverage_simulation(
            {
                "min_el_deg": MIN_EL,
                "cov_side": 300,
                "grid_granularity": 25,
            }
        )

        min_elevation = df["elevation_deg"].min()
        assert min_elevation >= MIN_EL - 0.1, f"Elevation {min_elevation:.2f}° is below minimum {MIN_EL}°"


# =============================================================================
# Test 6: Distance-Elevation Consistency
# =============================================================================


class TestGeometricConsistency:
    """Verify distance and elevation are geometrically consistent."""

    def test_distance_bounds(self, ensure_server, csv_cleanup):
        """Distance should be between altitude and max slant range."""
        ALT_KM = 550

        df = run_coverage_simulation(
            {
                "altitude_km": ALT_KM,
                "cov_side": 400,
                "grid_granularity": 30,
            }
        )

        min_distance = df["distance_km"].min()
        max_distance = df["distance_km"].max()

        # Minimum distance is altitude (satellite directly overhead)
        assert min_distance >= ALT_KM * 0.95, f"Distance {min_distance:.2f} km is less than altitude {ALT_KM} km"

        # Maximum distance for 10° elevation at 550km is ~1800km
        assert max_distance < 3000, f"Distance {max_distance:.2f} km exceeds reasonable maximum"

    def test_high_elevation_short_distance(self, ensure_server, csv_cleanup):
        """High elevation should correlate with shorter distance."""
        df = run_coverage_simulation(
            {
                "cov_side": 400,
                "grid_granularity": 25,
            }
        )

        # Points with elevation > 60° should have distance < 800km
        high_el = df[df["elevation_deg"] > 60]
        if not high_el.empty:
            max_dist_high_el = high_el["distance_km"].max()
            assert max_dist_high_el < 900, (
                f"High elevation ({high_el['elevation_deg'].max():.1f}°) has large distance ({max_dist_high_el:.1f} km)"
            )

    def test_azimuth_range(self, ensure_server, csv_cleanup):
        """Azimuth should be in range [0, 360)."""
        df = run_coverage_simulation(
            {
                "cov_side": 300,
                "grid_granularity": 25,
            }
        )

        min_az = df["azimuth_deg"].min()
        max_az = df["azimuth_deg"].max()

        assert min_az >= 0, f"Azimuth {min_az:.2f}° is negative"
        assert max_az < 360, f"Azimuth {max_az:.2f}° is >= 360"


# =============================================================================
# Integration Tests
# =============================================================================


class TestEndToEnd:
    """Full end-to-end integration tests."""

    def test_complete_coverage_workflow(self, ensure_server, csv_cleanup):
        """Run a complete coverage prediction and validate all outputs."""
        EIRP = 70.0
        RX_GAIN = 0.0
        FREQ_GHZ = 12.0
        BEAMWIDTH = 3.0

        df = run_coverage_simulation(
            {
                # Use default large constellation (6x22=132 sats)
                "eirp": EIRP,
                "rx_gain": RX_GAIN,
                "frequency": FREQ_GHZ,
                "antenna_model": "gaussian",
                "beamwidth": BEAMWIDTH,
                "clutter_mode": "disabled",
                "cov_side": 200,
                "grid_granularity": 25,
                "additional_losses_db": 0.0,  # Explicitly zero for clean formula test
                "polarization_loss_db": 0.0,
            }
        )

        # Verify all expected columns exist (including new loss columns)
        expected_cols = [
            "timestamp",
            "sat_id",
            "grid_lat",
            "grid_lon",
            "sat_lat",
            "sat_lon",
            "sat_alt_km",
            "distance_km",
            "elevation_deg",
            "azimuth_deg",
            "off_axis_deg",
            "fspl_db",
            "pattern_db",
            "clutter_db",
            "clutter_class",
            "additional_losses_db",
            "polarization_loss_db",
            "received_power_dbm",
        ]
        for col in expected_cols:
            assert col in df.columns, f"Missing column: {col}"

        # Verify data integrity
        assert len(df) > 0, "No data rows"
        assert df["sat_id"].notna().all(), "Missing satellite IDs"
        assert (df["distance_km"] > 0).all(), "Invalid distances"
        assert (df["elevation_deg"] >= 0).all(), "Negative elevations"

        # Verify Received Power formula for every row
        # Additional losses set to 0 for backward compatibility with existing tests
        ADDITIONAL_LOSSES_DB = 0.0
        POLARIZATION_LOSS_DB = 0.0
        freq_hz = FREQ_GHZ * 1e9
        for _, row in df.iterrows():
            # Verify FSPL
            expected_fspl = 20 * np.log10(row["distance_km"] * 1000) + 20 * np.log10(freq_hz) - 147.55
            assert abs(row["fspl_db"] - expected_fspl) < 0.1

            # Verify Received Power
            expected_received_power = (
                EIRP
                + row["pattern_db"]
                + RX_GAIN
                - row["fspl_db"]
                - row["clutter_db"]
                - ADDITIONAL_LOSSES_DB
                - POLARIZATION_LOSS_DB
                + 30
            )
            assert abs(row["received_power_dbm"] - expected_received_power) < 0.1
