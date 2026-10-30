"""
E2E tests for in-depth validation of Bessel and ITU-R S.672 antenna patterns.

Tests flow through the full system:
1. Submit parameters via HTTP (simulating GUI)
2. Server computes coverage grid and generates CSV
3. Test reads CSV and validates pattern_db against expected formulas

USAGE:
    1. Start the server first:
       python satellite_planner.py

    2. Run the tests:
       pytest tests/e2e/test_antenna_pattern_validation.py -v

Validates:
1. Bessel pattern formula: 10*log10((2*J1(x)/x)^2) where x = k*a*sin(theta)
2. ITU-R S.672 6-region piecewise formula
3. Pattern values in CSV match expected formulas based on off_axis_deg
"""

import io
import math
import socket
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import requests
from scipy.special import j1

# Get project root
PROJECT_ROOT = Path(__file__).parent.parent.parent
# Legacy app-root location of older servers; csv_cleanup only removes a stale copy.
CSV_PATH = PROJECT_ROOT / "coverage_grid.csv"

# Server configuration
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8001
BASE_URL = f"http://{SERVER_HOST}:{SERVER_PORT}"

# Speed of light
C = 299792458.0


# =============================================================================
# Helper Functions
# =============================================================================


def is_server_running() -> bool:
    """Check if the server is running on the expected port."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(2)
            return s.connect_ex((SERVER_HOST, SERVER_PORT)) == 0
    except Exception:
        return False


def compute_bessel_pattern_reference(
    off_axis_deg: float, freq_hz: float, aperture_radius_m: float, max_gain_dbi: float = 30.0
) -> float:
    """
    Compute expected Bessel pattern value for a single off-axis angle.

    Formula: pattern_db = 10*log10(4*(J1(x)/x)^2), with no floor. Returns the
    -100 dB guard for |theta| > 90 deg and for a linear gain of 0, as the radio
    engine does. max_gain_dbi is not used; it stays for the call interface.
    """
    if abs(off_axis_deg) > 90.0:
        return -100.0
    if abs(off_axis_deg) < 1e-6:
        return 0.0  # Boresight

    k = 2.0 * np.pi * freq_hz / C
    theta_rad = np.radians(off_axis_deg)
    x = k * aperture_radius_m * np.sin(theta_rad)

    if abs(x) < 1e-10:
        return 0.0

    bessel_term = j1(x) / x
    normalized_gain = 4.0 * (bessel_term**2)

    if normalized_gain > 0.0:
        return 10.0 * np.log10(normalized_gain)
    return -100.0


def compute_itu_s672_pattern_reference(
    off_axis_deg: float,
    beamwidth_deg: float,
    max_gain_dbi: float = 30.0,
    ln_db: float = -20.0,
    ellipticity_ratio: float = 1.0,
) -> float:
    """
    Compute expected ITU-R S.672-4 pattern value for a single off-axis angle.

    Returns normalized pattern (0 dB at boresight).
    """
    psi = abs(off_axis_deg)
    psi_b = max(0.1, beamwidth_deg) / 2.0
    z = max(1.0, ellipticity_ratio)
    gm = max_gain_dbi
    ln = ln_db
    lf = 0.0

    alpha = 2.0
    b = 6.32

    log_z = math.log10(z) if z > 1 else 0.0
    if ln <= -25.0:
        a = 2.58 * math.sqrt(max(0.0, 1.0 - 0.8 * log_z))
    else:
        a = 2.58 * math.sqrt(max(0.0, 1.0 - log_z))

    x_param = gm + ln + 25.0 * math.log10(b * psi_b) if (b * psi_b) > 0 else gm + ln
    y_param = b * psi_b * (10.0 ** (0.04 * (gm + ln - lf)))
    lb = max(0.0, 15.0 + ln + 0.25 * gm + 5.0 * log_z)

    # Determine region and compute gain
    if psi <= a * psi_b:
        g_abs = gm - 3.0 * ((psi / psi_b) ** alpha)
    elif psi <= 0.5 * b * psi_b:
        g_abs = gm + ln + 20.0 * log_z
    elif psi <= b * psi_b:
        g_abs = gm + ln
    elif psi <= y_param:
        g_abs = x_param - 25.0 * math.log10(max(psi, 1e-10))
    elif psi <= 90.0:
        g_abs = lf
    else:
        g_abs = lb

    return g_abs - gm


def run_coverage_simulation(params: dict, timeout: int = 180) -> pd.DataFrame:
    """
    Submit coverage prediction via HTTP and read back that run's own CSV.

    /globe?prepare=1 computes synchronously and returns the run_id; the run's
    coverage_grid.csv is then served by /coverage_log?run_id=<run_id>, which
    never falls back to another run's output. The test does not search the
    projects folder, so a CSV written by another process cannot supply its data.

    Returns DataFrame with coverage grid data.
    """
    # Default parameters - use constellation that guarantees coverage
    full_params = {
        "const_mode": "synthetic",
        "analysis_mode": "coverage",
        # Constellation - denser for guaranteed coverage at any epoch
        "num_planes": 6,
        "sats_per_plane": 22,
        "altitude_km": 550,
        "inclination_deg": 53,
        "raan_spacing": 0,
        "phase_offset": 0,
        # Fixed epoch for reproducibility
        "epoch": "2026-01-15T12:00:00Z",
        # Coverage area - coarser grid for faster tests
        "cov_lat": 35.6762,  # Tokyo
        "cov_lon": 139.6503,
        "cov_side": 500,  # 500 km side to capture overhead passes
        "grid_granularity": 10,  # 10 km spacing
        "min_el_deg": 10,
        # RF defaults
        "eirp": 70.0,
        "rx_gain": 0.0,
        "frequency": 12.0,
        "antenna_model": "gaussian",
        "beamwidth": 3.0,
        "aperture_radius_wl": 10,
        "rf_schema_version": 1,
        "clutter_mode": "disabled",
        # ITU-R S.672 defaults
        "max_gain_dbi": 30.0,
        "ln_db": -20.0,
        "ellipticity_ratio": 1.0,
        # Temporal - 2 hours with 30s steps to capture overhead passes
        "coverage_duration_h": 2.0,
        "coverage_step_s": 30,
        "time_mult": 1,
        "refresh_sec": 5,
        "country": "",
    }
    full_params.update(params)

    # Trigger computation via HTTP
    full_params["prepare"] = "1"

    try:
        with requests.Session() as session:
            response = session.get(f"{BASE_URL}/globe", params=full_params, timeout=timeout)
            response.raise_for_status()
            payload = response.json()
            run_id = payload.get("run_id") if isinstance(payload, dict) else None
            if not run_id or not payload.get("ready"):
                pytest.fail(f"Coverage preparation did not return a ready run_id: {payload!r}")

            csv_response = session.get(f"{BASE_URL}/coverage_log", params={"run_id": run_id}, timeout=60)
    except (requests.RequestException, ValueError) as e:
        pytest.fail(f"Request failed: {e}")

    if csv_response.status_code != 200:
        pytest.fail(f"coverage_grid.csv of run {run_id} not available: HTTP {csv_response.status_code}")

    # Parse CSV
    try:
        df = pd.read_csv(io.StringIO(csv_response.text))
        if df.empty:
            pytest.fail("CSV file is empty")

        # Filter out points with no visible satellite
        df_visible = df[df["sat_id"] != "NO_VISIBLE_SAT"]
        if len(df_visible) == 0:
            pytest.fail("No grid points with visible satellites")

        return df_visible
    except Exception as e:
        pytest.fail(f"Failed to parse CSV: {e}")


# =============================================================================
# Test Fixtures
# =============================================================================


@pytest.fixture(scope="module")
def ensure_server(flask_server):
    """Ensure Flask server is running."""
    if not is_server_running():
        pytest.skip("Flask server not running. Start it manually with:\n  python satellite_planner.py")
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


# =============================================================================
# Bessel Pattern Tests
# =============================================================================


class TestBesselPatternValidation:
    """
    Validate Bessel antenna pattern via full HTTP → CSV flow.

    For each grid point in the CSV, verify that pattern_db matches
    the expected Bessel formula: 10*log10((2*J1(x)/x)^2)
    """

    FREQ_GHZ = 12.0
    FREQ_HZ = 12.0e9
    BEAMWIDTH_DEG = 3.0

    @pytest.mark.parametrize("aperture_wl", [5.0, 10.0, 20.0])
    def test_bessel_formula_in_csv(self, ensure_server, csv_cleanup, aperture_wl):
        """
        Validate Bessel pattern_db in CSV matches formula.

        For each row in CSV:
        1. Read off_axis_deg (the writer rounds it to 0.01 deg)
        2. Skip the row if the reference at the logged angle is below -50 dB
        3. Evaluate the reference at 11 angles over the rounding bin
           [off_axis - 0.005, off_axis + 0.005] deg
        4. Check that pattern_db lies between the minimum and the maximum of
           these values, with GAIN_ROUNDING_DB of margin

        Without the -Gmax floor, rows between -30 and -50 dB sit on the steep
        flanks of the nulls, where the angle rounding alone moves the gain by
        more than a fixed tolerance. The end points alone do not give the range,
        because a bin can contain a null or a peak.
        """
        ANGLE_ROUNDING_DEG = 0.005
        BIN_SAMPLES = 11
        GAIN_ROUNDING_DB = 0.01

        # Calculate aperture in meters
        wavelength_m = C / self.FREQ_HZ
        aperture_m = aperture_wl * wavelength_m

        # Run simulation via HTTP - short duration for formula validation
        df = run_coverage_simulation(
            {
                "antenna_model": "bessel",
                "aperture_radius_wl": aperture_wl,
                "frequency": self.FREQ_GHZ,
                "beamwidth": self.BEAMWIDTH_DEG,
                "cov_side": 60,
                "grid_granularity": 5,
                "coverage_duration_h": 0.02,  # Formula validation doesn't need overhead passes
                "coverage_step_s": 60,
            }
        )

        # Validate each row in CSV
        errors = []
        compared = 0
        for idx, row in df.iterrows():
            off_axis = row["off_axis_deg"]
            actual_pattern = row["pattern_db"]

            # Compute expected pattern from formula at the logged angle
            expected_pattern = compute_bessel_pattern_reference(off_axis, self.FREQ_HZ, aperture_m)

            # Skip deep nulls; the radio-engine unit tests cover the deep values
            if expected_pattern < -50:
                continue
            compared += 1

            # Range of the reference over the 0.01 deg rounding bin of the logged angle
            bin_values = [
                compute_bessel_pattern_reference(angle, self.FREQ_HZ, aperture_m)
                for angle in np.linspace(off_axis - ANGLE_ROUNDING_DEG, off_axis + ANGLE_ROUNDING_DEG, BIN_SAMPLES)
            ]
            low = min(bin_values) - GAIN_ROUNDING_DB
            high = max(bin_values) + GAIN_ROUNDING_DB
            if not low <= actual_pattern <= high:
                errors.append(
                    f"Row {idx}: off_axis={off_axis:.2f} deg, "
                    f"expected {low:.2f} to {high:.2f} dB over the rounding bin, actual={actual_pattern:.2f} dB"
                )

        if compared == 0:
            pytest.skip(
                f"No row compared at {aperture_wl} WL: all {len(df)} rows are below the -50 dB skip "
                "(every satellite is far off-axis at this epoch)"
            )

        assert not errors, f"Bessel pattern errors in CSV (aperture={aperture_wl} WL, {len(df)} points):\n" + "\n".join(
            errors[:20]
        )

    def test_bessel_first_null_in_csv(self, ensure_server, csv_cleanup):
        """
        Verify Bessel first null appears at expected off-axis angle in CSV.

        First null of 2*J1(x)/x occurs at x = 3.832
        """
        APERTURE_WL = 10.0
        wavelength_m = C / self.FREQ_HZ
        aperture_m = APERTURE_WL * wavelength_m
        k = 2.0 * np.pi * self.FREQ_HZ / C

        # Calculate expected first null angle
        x_first_null = 3.832
        sin_theta = x_first_null / (k * aperture_m)

        if sin_theta > 1.0:
            pytest.skip("First null outside visible range")

        expected_null_deg = np.degrees(np.arcsin(sin_theta))

        # Run simulation via HTTP
        df = run_coverage_simulation(
            {
                "antenna_model": "bessel",
                "aperture_radius_wl": APERTURE_WL,
                "frequency": self.FREQ_GHZ,
                "beamwidth": self.BEAMWIDTH_DEG,
                "cov_side": 100,  # Larger to capture null
                "grid_granularity": 5,
            }
        )

        # Find minimum pattern in region around expected null
        near_null = df[(df["off_axis_deg"] > expected_null_deg * 0.7) & (df["off_axis_deg"] < expected_null_deg * 1.3)]

        if len(near_null) < 3:
            pytest.skip("Insufficient points near expected null")

        # Find angle at minimum pattern
        min_idx = near_null["pattern_db"].idxmin()
        actual_null_deg = near_null.loc[min_idx, "off_axis_deg"]

        tolerance_deg = max(0.2, expected_null_deg * 0.1)

        assert abs(actual_null_deg - expected_null_deg) < tolerance_deg, (
            f"First null at {actual_null_deg:.2f} deg in CSV, expected {expected_null_deg:.2f} deg"
        )

    def test_bessel_sidelobe_in_csv(self, ensure_server, csv_cleanup):
        """
        Verify Bessel first sidelobe level in CSV is ~-17.6 dB.
        """
        APERTURE_WL = 10.0
        wavelength_m = C / self.FREQ_HZ
        aperture_m = APERTURE_WL * wavelength_m
        k = 2.0 * np.pi * self.FREQ_HZ / C

        # First sidelobe is between first null (x=3.832) and second null (x=7.016)
        first_null_deg = np.degrees(np.arcsin(3.832 / (k * aperture_m)))
        second_null_deg = np.degrees(np.arcsin(7.016 / (k * aperture_m)))

        # Run simulation via HTTP
        df = run_coverage_simulation(
            {
                "antenna_model": "bessel",
                "aperture_radius_wl": APERTURE_WL,
                "frequency": self.FREQ_GHZ,
                "beamwidth": self.BEAMWIDTH_DEG,
                "cov_side": 160,  # Larger to capture sidelobe
                "grid_granularity": 5,
            }
        )

        # Find max pattern in sidelobe region
        sidelobe_region = df[(df["off_axis_deg"] > first_null_deg * 1.1) & (df["off_axis_deg"] < second_null_deg * 0.9)]

        if len(sidelobe_region) < 3:
            pytest.skip("Insufficient points in sidelobe region")

        first_sidelobe_level = sidelobe_region["pattern_db"].max()

        EXPECTED_FIRST_SIDELOBE = -17.6
        TOLERANCE_DB = 1.5

        assert abs(first_sidelobe_level - EXPECTED_FIRST_SIDELOBE) < TOLERANCE_DB, (
            f"First sidelobe in CSV at {first_sidelobe_level:.2f} dB, expected ~{EXPECTED_FIRST_SIDELOBE} dB"
        )


# =============================================================================
# ITU-R S.672 Pattern Tests
# =============================================================================


class TestITUS672PatternValidation:
    """
    Validate ITU-R S.672-4 antenna pattern via full HTTP → CSV flow.

    For each grid point in the CSV, verify that pattern_db matches
    the expected ITU 6-region piecewise formula.
    """

    BEAMWIDTH_DEG = 3.0
    MAX_GAIN_DBI = 30.0
    FREQ_GHZ = 12.0

    # Parameter matrix
    ITU_PARAM_MATRIX = [
        {"ln_db": -20.0, "ellipticity_ratio": 1.0, "name": "LN=-20_z=1.0"},
        {"ln_db": -20.0, "ellipticity_ratio": 1.5, "name": "LN=-20_z=1.5"},
        {"ln_db": -25.0, "ellipticity_ratio": 1.0, "name": "LN=-25_z=1.0"},
        {"ln_db": -25.0, "ellipticity_ratio": 1.5, "name": "LN=-25_z=1.5"},
    ]

    @pytest.mark.parametrize("itu_params", ITU_PARAM_MATRIX, ids=lambda p: p["name"])
    def test_itu_s672_formula_in_csv(self, ensure_server, csv_cleanup, itu_params):
        """
        Validate ITU-R S.672 pattern_db in CSV matches formula.

        For each row in CSV:
        1. Read off_axis_deg
        2. Compute expected pattern using ITU 6-region formula
        3. Compare against actual pattern_db in CSV

        Tolerance: 0.5 dB for main lobe, 1.5 dB for sidelobes
        """
        ln_db = itu_params["ln_db"]
        z = itu_params["ellipticity_ratio"]

        # Run simulation via HTTP - short duration to avoid boundary edge cases
        df = run_coverage_simulation(
            {
                "antenna_model": "itu_s672",
                "beamwidth": self.BEAMWIDTH_DEG,
                "max_gain_dbi": self.MAX_GAIN_DBI,
                "ln_db": ln_db,
                "ellipticity_ratio": z,
                "frequency": self.FREQ_GHZ,
                "cov_side": 100,
                "grid_granularity": 5,
                "coverage_duration_h": 0.02,  # Short duration - formula validation doesn't need overhead passes
                "coverage_step_s": 60,
            }
        )

        # Calculate region boundary for adaptive tolerance
        psi_b = self.BEAMWIDTH_DEG / 2.0
        log_z = math.log10(z) if z > 1 else 0.0
        a = 2.58 * math.sqrt(max(0.0, 1.0 - log_z)) if ln_db > -25 else 2.58 * math.sqrt(max(0.0, 1.0 - 0.8 * log_z))

        # Validate each row in CSV
        errors = []
        for idx, row in df.iterrows():
            off_axis = row["off_axis_deg"]
            actual_pattern = row["pattern_db"]

            # Compute expected pattern from formula
            expected_pattern = compute_itu_s672_pattern_reference(
                off_axis, self.BEAMWIDTH_DEG, self.MAX_GAIN_DBI, ln_db, z
            )

            # Adaptive tolerance: tighter for main lobe
            tolerance = 0.5 if off_axis <= a * psi_b else 1.5

            diff = abs(actual_pattern - expected_pattern)
            if diff > tolerance:
                errors.append(
                    f"Row {idx}: off_axis={off_axis:.2f} deg, "
                    f"expected={expected_pattern:.2f} dB, actual={actual_pattern:.2f} dB, "
                    f"diff={diff:.2f} dB"
                )

        assert not errors, f"ITU-R S.672 pattern errors in CSV ({itu_params['name']}, {len(df)} points):\n" + "\n".join(
            errors[:20]
        )

    def test_itu_s672_main_lobe_rolloff_in_csv(self, ensure_server, csv_cleanup):
        """
        Verify main lobe in CSV follows G = Gm - 3*(psi/psi_b)^2.

        At psi = psi_b (half-beamwidth), pattern should be -3 dB.
        """
        # Run simulation via HTTP - use large coverage area for overhead pass capture
        df = run_coverage_simulation(
            {
                "antenna_model": "itu_s672",
                "beamwidth": self.BEAMWIDTH_DEG,
                "max_gain_dbi": self.MAX_GAIN_DBI,
                "ln_db": -20.0,
                "ellipticity_ratio": 1.0,
                "frequency": self.FREQ_GHZ,
            }
        )

        psi_b = self.BEAMWIDTH_DEG / 2.0

        # Find points near half-beamwidth
        near_half_bw = df[(df["off_axis_deg"] > psi_b * 0.8) & (df["off_axis_deg"] < psi_b * 1.2)]

        if len(near_half_bw) < 3:
            pytest.skip("Insufficient points near half-beamwidth")

        # Find closest point to psi_b
        closest_idx = (near_half_bw["off_axis_deg"] - psi_b).abs().idxmin()
        actual_pattern = near_half_bw.loc[closest_idx, "pattern_db"]
        actual_angle = near_half_bw.loc[closest_idx, "off_axis_deg"]

        assert abs(actual_pattern - (-3.0)) < 0.5, (
            f"At half-beamwidth ({actual_angle:.2f} deg) in CSV: pattern = {actual_pattern:.2f} dB, expected -3 dB"
        )

    def test_itu_s672_far_sidelobe_floor_in_csv(self, ensure_server, csv_cleanup):
        """
        Verify ITU-R S.672 pattern reaches floor level in far sidelobe region.

        In Region 4a (large off-axis angles), the pattern should be at LF level.
        With Gm=30 dBi and LF=0 dBi, normalized pattern should be -30 dB.

        Note: E2E tests typically observe large off-axis angles because each
        grid point selects the best satellite, which may not have its beam
        pointed at the coverage area.
        """
        # Short duration - far sidelobe test doesn't need overhead passes
        df = run_coverage_simulation(
            {
                "antenna_model": "itu_s672",
                "beamwidth": self.BEAMWIDTH_DEG,
                "max_gain_dbi": self.MAX_GAIN_DBI,
                "ln_db": -20.0,
                "ellipticity_ratio": 1.0,
                "frequency": self.FREQ_GHZ,
                "cov_side": 100,
                "grid_granularity": 5,
                "coverage_duration_h": 0.02,
                "coverage_step_s": 60,
            }
        )

        # Check that we have points in far sidelobe region (> 20 degrees)
        # This is Region 4a where pattern = LF - Gm = 0 - 30 = -30 dB
        far_sidelobe = df[df["off_axis_deg"] > 20.0]

        if len(far_sidelobe) < 3:
            pytest.skip("Insufficient points in far sidelobe region (>20 deg)")

        # All points in far sidelobe should be at floor level (-30 dB normalized)
        expected_floor = -self.MAX_GAIN_DBI  # 0 - 30 = -30 dB
        actual_mean = far_sidelobe["pattern_db"].mean()

        assert abs(actual_mean - expected_floor) < 1.0, (
            f"Far sidelobe pattern in CSV: avg={actual_mean:.1f} dB, expected floor at {expected_floor:.1f} dB"
        )


# =============================================================================
# Run-bound CSV (no server needed)
# =============================================================================


class _FakeResponse:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._json


class _FakeSession:
    """Stands in for the UI server: /globe prepares run_id, /coverage_log serves per-run CSVs."""

    def __init__(self, run_id, csvs):
        self.run_id = run_id
        self.csvs = csvs  # run_id -> CSV text
        self.requested_run_ids = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, params=None, timeout=None):
        if url.endswith("/globe"):
            return _FakeResponse(json_data={"ready": True, "run_id": self.run_id})
        self.requested_run_ids.append(params["run_id"])
        text = self.csvs.get(params["run_id"])
        return _FakeResponse(404) if text is None else _FakeResponse(text=text)


UNRELATED_CSV = "sat_id,off_axis_deg,pattern_db\nPL-1-SAT-1,0.0,0.0\nPL-1-SAT-1,0.0,0.0\n"
OWN_CSV = "sat_id,off_axis_deg,pattern_db\nPL-2-SAT-2,3.2,-17.5\n"


class TestRunBoundCsv:
    """R2-5: the test must read the CSV of the run it requested, never another run's."""

    @pytest.fixture(autouse=True)
    def ensure_server_healthy(self):
        """Override the e2e conftest fixture: these tests use a fake server."""
        yield

    def test_reads_csv_of_requested_run(self, monkeypatch):
        fake = _FakeSession("run-mine", {"run-mine": OWN_CSV, "run-other": UNRELATED_CSV})
        monkeypatch.setattr(requests, "Session", lambda: fake)
        df = run_coverage_simulation({})
        assert fake.requested_run_ids == ["run-mine"]
        assert df["sat_id"].tolist() == ["PL-2-SAT-2"]

    def test_skips_when_no_row_is_compared(self, monkeypatch):
        """A CSV whose rows all fall below the -50 dB skip must report SKIPPED, not a vacuous PASS."""
        far_off_axis = "sat_id,off_axis_deg,pattern_db\n" + "PL-1-SAT-1,55.0,-80.0\n" * 5
        fake = _FakeSession("run-mine", {"run-mine": far_off_axis})
        monkeypatch.setattr(requests, "Session", lambda: fake)
        with pytest.raises(pytest.skip.Exception, match="No row compared"):
            TestBesselPatternValidation().test_bessel_formula_in_csv(None, None, 20.0)

    def test_fails_when_requested_run_has_no_csv_even_if_another_run_does(self, monkeypatch):
        fake = _FakeSession("run-mine", {"run-other": UNRELATED_CSV})
        monkeypatch.setattr(requests, "Session", lambda: fake)
        with pytest.raises(pytest.fail.Exception, match="run-mine"):
            run_coverage_simulation({})
        assert fake.requested_run_ids == ["run-mine"]
