"""
Shared fixtures for integration tests.

Provides reusable test data for satellite positions, RF parameters,
and constellations used across integration test modules.
"""

from __future__ import annotations

import datetime

import pytest

# ============================================================
# Satellite Position Fixtures
# ============================================================


@pytest.fixture
def tokyo_satellite() -> dict:
    """Single satellite positioned over Tokyo at 550 km altitude."""
    return {
        "lat": 35.6762,
        "lon": 139.6503,
        "alt_km": 550.0,
        "name": "TOKYO-SAT-1",
    }


@pytest.fixture
def tokyo_satellite_with_velocity() -> dict:
    """
    Satellite over Tokyo with ECEF velocity.

    Velocity represents typical LEO satellite moving roughly northeast.
    Velocity components in m/s (typical LEO: ~7.5 km/s orbital velocity).
    """
    return {
        "lat": 35.6762,
        "lon": 139.6503,
        "alt_km": 550.0,
        "name": "TOKYO-SAT-VEL",
        "vel_x": 3000.0,  # m/s, moving roughly northeast
        "vel_y": 6500.0,  # m/s
        "vel_z": 1500.0,  # m/s
    }


@pytest.fixture
def osaka_satellite() -> dict:
    """Single satellite positioned over Osaka."""
    return {
        "lat": 34.6937,
        "lon": 135.5023,
        "alt_km": 550.0,
        "name": "OSAKA-SAT-1",
    }


@pytest.fixture
def nagoya_satellite() -> dict:
    """Single satellite positioned over Nagoya."""
    return {
        "lat": 35.1815,
        "lon": 136.9066,
        "alt_km": 550.0,
        "name": "NAGOYA-SAT-1",
    }


@pytest.fixture
def three_satellite_constellation(tokyo_satellite, osaka_satellite, nagoya_satellite) -> list[dict]:
    """Three satellites forming a constellation over Japan."""
    return [tokyo_satellite, osaka_satellite, nagoya_satellite]


@pytest.fixture
def low_elevation_satellite() -> dict:
    """Satellite at a position that will have low elevation from Tokyo."""
    return {
        "lat": 10.0,  # Far south
        "lon": 139.6503,
        "alt_km": 550.0,
        "name": "LOW-EL-SAT",
    }


@pytest.fixture
def high_elevation_satellite() -> dict:
    """Satellite directly overhead Tokyo (zenith)."""
    return {
        "lat": 35.6762,
        "lon": 139.6503,
        "alt_km": 550.0,
        "name": "HIGH-EL-SAT",
    }


# ============================================================
# RF Parameter Fixtures
# ============================================================


@pytest.fixture
def standard_rf_params() -> dict:
    """Standard RF parameters for Ku-band LEO satellite."""
    return {
        "eirp_dbw": 70.0,
        "rx_gain_dbi": 0.0,
        "beamwidth_deg": 3.0,
        "freq_hz": 12e9,  # 12 GHz (Ku-band)
        "antenna_model": "gaussian",
        "additional_losses_db": 0.0,
        "polarization_loss_db": 0.0,
    }


@pytest.fixture
def bessel_rf_params() -> dict:
    """RF parameters using Bessel antenna model."""
    return {
        "eirp_dbw": 70.0,
        "rx_gain_dbi": 0.0,
        "beamwidth_deg": 3.0,
        "freq_hz": 12e9,
        "antenna_model": "bessel",
        "aperture_radius_m": 1.0,
        "additional_losses_db": 0.0,
        "polarization_loss_db": 0.0,
    }


@pytest.fixture
def high_frequency_rf_params() -> dict:
    """RF parameters for Ka-band (higher frequency)."""
    return {
        "eirp_dbw": 65.0,
        "rx_gain_dbi": 0.0,
        "beamwidth_deg": 1.5,
        "freq_hz": 28e9,  # 28 GHz (Ka-band)
        "antenna_model": "gaussian",
        "additional_losses_db": 0.0,
        "polarization_loss_db": 0.0,
    }


# ============================================================
# Grid Configuration Fixtures
# ============================================================


@pytest.fixture
def small_grid_config() -> dict:
    """Small grid for fast testing (100 km span, 10 km step = ~121 points)."""
    return {
        "center_lat": 35.6762,
        "center_lon": 139.6503,
        "span_km": 50.0,
        "step_km": 10.0,
    }


@pytest.fixture
def medium_grid_config() -> dict:
    """Medium grid for comprehensive testing (~400 points)."""
    return {
        "center_lat": 35.6762,
        "center_lon": 139.6503,
        "span_km": 100.0,
        "step_km": 10.0,
    }


@pytest.fixture
def japan_bbox() -> tuple[float, float, float, float]:
    """Bounding box for Japan region (min_lon, min_lat, max_lon, max_lat)."""
    return (135.0, 33.0, 141.0, 37.0)


@pytest.fixture
def small_bbox() -> tuple[float, float, float, float]:
    """Small bounding box for quick tests."""
    return (139.0, 35.0, 140.0, 36.0)


# ============================================================
# Clutter Function Fixtures
# ============================================================


@pytest.fixture
def mock_clutter_func():
    """
    Mock clutter function that returns different values based on location.

    Also tracks call count to verify optimization (clutter computed once per point).
    """
    call_count = [0]

    def clutter(lat: float, lon: float) -> float:
        call_count[0] += 1
        # Urban area (high clutter) around Tokyo
        if 35.5 < lat < 35.8 and 139.5 < lon < 139.8:
            return 8.0  # Built-up area
        # Suburban
        elif 35.0 < lat < 36.0 and 139.0 < lon < 140.0:
            return 3.0  # Tree cover
        # Rural
        return 1.0  # Grassland

    clutter.call_count = call_count
    return clutter


@pytest.fixture
def uniform_clutter_func():
    """Clutter function returning constant value."""

    def clutter(lat: float, lon: float) -> float:
        return 2.0

    return clutter


@pytest.fixture
def zero_clutter_func():
    """Clutter function returning zero (no clutter)."""

    def clutter(lat: float, lon: float) -> float:
        return 0.0

    return clutter


# ============================================================
# TLE Fixtures for Live Constellation Tests
# ============================================================


@pytest.fixture
def sample_starlink_tles() -> list[dict]:
    """
    Pre-captured TLE data for testing live constellation building.

    These are synthetic TLEs that match Starlink orbital parameters
    (53 deg inclination, ~550 km altitude).
    """
    # Epoch: 2024-01-01 00:00:00 UTC
    return [
        {
            "norad_id": 44238,
            "satname": "STARLINK-24",
            "line1": "1 44238U 19029D   24001.00000000  .00000000  00000-0  00000-0 0  9991",
            "line2": "2 44238  53.0510  10.0000 0001500  90.0000 270.0000 15.05000000 00017",
        },
        {
            "norad_id": 44239,
            "satname": "STARLINK-25",
            "line1": "1 44239U 19029E   24001.00000000  .00000000  00000-0  00000-0 0  9998",
            "line2": "2 44239  53.0510  10.0000 0001500  90.0000 300.0000 15.05000000 00014",
        },
        {
            "norad_id": 44240,
            "satname": "STARLINK-26",
            "line1": "1 44240U 19029F   24001.00000000  .00000000  00000-0  00000-0 0  9999",
            "line2": "2 44240  53.0510  10.0000 0001500  90.0000 330.0000 15.05000000 00011",
        },
        {
            "norad_id": 44241,
            "satname": "STARLINK-27",
            "line1": "1 44241U 19029G   24001.00000000  .00000000  00000-0  00000-0 0  9997",
            "line2": "2 44241  53.0510 130.0000 0001500  90.0000 270.0000 15.05000000 00010",
        },
        {
            "norad_id": 44242,
            "satname": "STARLINK-28",
            "line1": "1 44242U 19029H   24001.00000000  .00000000  00000-0  00000-0 0  9994",
            "line2": "2 44242  53.0510 130.0000 0001500  90.0000 300.0000 15.05000000 00019",
        },
    ]


# ============================================================
# Known Value Fixtures for Verification
# ============================================================


@pytest.fixture
def known_fspl_550km_12ghz() -> float:
    """
    Known FSPL value at 550 km distance, 12 GHz.

    FSPL = 20*log10(550000m) + 20*log10(12e9) - 147.55
         = 20*5.7404 + 20*10.0792 - 147.55
         = 114.81 + 201.58 - 147.55
         = 168.84 dB
    """
    return 168.84


@pytest.fixture
def orbital_period_550km() -> float:
    """
    Known orbital period for 550 km altitude.

    T = 2*pi*sqrt(a^3/mu)
    Using WGS84 semi-major axis: a = 6378.137 + 550 = 6928.137 km
    mu = 3.986004418e14 m^3/s^2
    T = 2*pi*sqrt((6.928137e6)^3 / 3.986e14)
    T ~= 5739 seconds = 95.65 minutes
    """
    return 5739.0


# ============================================================
# Epoch and Time Fixtures
# ============================================================


@pytest.fixture
def test_epoch() -> datetime.datetime:
    """Standard test epoch (2024-01-01 00:00:00 UTC)."""
    return datetime.datetime(2024, 1, 1, 0, 0, 0, tzinfo=datetime.timezone.utc)


@pytest.fixture
def test_duration_h() -> float:
    """Standard test duration in hours."""
    return 0.5  # 30 minutes


@pytest.fixture
def test_step_s() -> float:
    """Standard test time step in seconds."""
    return 60.0  # 1 minute


# ============================================================
# Utility Functions
# ============================================================


def assert_grid_point_valid(point: dict, require_satellite: bool = True) -> None:
    """Assert that a grid point has all required fields with valid values."""
    required_fields = [
        "grid_lat",
        "grid_lon",
        "fspl",
        "pattern_db",
        "rx",
        "clutter",
        "distance_km",
        "off_axis_deg",
        "elevation_deg",
        "azimuth_deg",
    ]

    for field in required_fields:
        assert field in point, f"Missing required field: {field}"

    # Validate ranges
    assert -90.0 <= point["grid_lat"] <= 90.0, f"Invalid latitude: {point['grid_lat']}"
    assert -180.0 <= point["grid_lon"] <= 180.0, f"Invalid longitude: {point['grid_lon']}"

    if require_satellite and point.get("sat_id") != "NO_VISIBLE_SAT":
        assert point["fspl"] > 0, f"FSPL should be positive: {point['fspl']}"
        assert point["distance_km"] > 0, f"Distance should be positive: {point['distance_km']}"
        assert 0 <= point["azimuth_deg"] <= 360, f"Invalid azimuth: {point['azimuth_deg']}"


def assert_received_power_formula(
    point: dict,
    eirp_dbw: float,
    rx_gain_dbi: float,
    additional_losses_db: float = 0.0,
    polarization_loss_db: float = 0.0,
    tolerance: float = 0.01,
) -> None:
    """
    Assert received power follows the link budget formula.

    Received Power[dBm] = EIRP[dBW] + Pattern[dB] + Rx_Gain[dBi] - FSPL[dB] - Clutter[dB]
                        - Additional_Losses[dB] - Polarization_Loss[dB] + 30
    """
    expected_received_power = (
        eirp_dbw
        + point["pattern_db"]
        + rx_gain_dbi
        - point["fspl"]
        - point["clutter"]
        - additional_losses_db
        - polarization_loss_db
        + 30.0
    )

    assert abs(point["rx"] - expected_received_power) < tolerance, (
        f"Received power mismatch: expected {expected_received_power:.2f}, got {point['rx']:.2f}"
    )
