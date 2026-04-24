"""
Vectorized RF calculations using NumPy.
Drop-in replacement for scalar functions in link_budget.py and satellite_planner.py

Provides 10-12x speedup over scalar Python implementation by using
NumPy's vectorized operations instead of Python loops.
"""
from collections.abc import Callable

import numpy as np
from scipy.special import j1  # For Bessel antenna model

# ============================================================
# Atmospheric Loss Cache (Persistent Across Timesteps)
# ============================================================
# Cache for ITU-R P.618 atmospheric loss calculations.
# Key: (lat_rounded, lon_rounded, elevation_rounded)
# The cache is invalidated when RF parameters change.

_ATM_CACHE: dict = {}
_ATM_CACHE_FREQ_HZ: float = 0.0
_ATM_CACHE_AVAIL: float = 0.0
_ATM_CACHE_DIAM: float = 0.0


def clear_atmospheric_cache() -> None:
    """Clear the atmospheric loss cache. Call when starting a new simulation."""
    global _ATM_CACHE
    _ATM_CACHE = {}


def _get_or_init_atm_cache(freq_hz: float, availability_percent: float, antenna_diameter_m: float) -> dict:
    """
    Get the atmospheric cache, clearing it if RF parameters have changed.

    Args:
        freq_hz: Frequency in Hz
        availability_percent: Link availability percentage (e.g., 99.0)
        antenna_diameter_m: Antenna diameter in meters

    Returns:
        Reference to the module-level cache dictionary
    """
    global _ATM_CACHE, _ATM_CACHE_FREQ_HZ, _ATM_CACHE_AVAIL, _ATM_CACHE_DIAM

    # Check if parameters changed - if so, clear cache
    if (freq_hz != _ATM_CACHE_FREQ_HZ or
        availability_percent != _ATM_CACHE_AVAIL or
        antenna_diameter_m != _ATM_CACHE_DIAM):
        _ATM_CACHE = {}
        _ATM_CACHE_FREQ_HZ = freq_hz
        _ATM_CACHE_AVAIL = availability_percent
        _ATM_CACHE_DIAM = antenna_diameter_m

    return _ATM_CACHE


# ============================================================
# Coordinate Transformations
# ============================================================

def latlon_to_ecef_vec(lat_deg, lon_deg, alt_km=0.0):
    """
    Vectorized lat/lon to ECEF conversion using spherical Earth model.

    Args:
        lat_deg: array (N,) of latitudes in degrees
        lon_deg: array (N,) of longitudes in degrees
        alt_km: scalar or array, altitude in km above Earth surface

    Returns:
        x, y, z: arrays (N,) of ECEF coordinates in km
    """
    R = 6371.0 + alt_km
    lat_rad = np.radians(lat_deg)
    lon_rad = np.radians(lon_deg)
    cos_lat = np.cos(lat_rad)

    x = R * cos_lat * np.cos(lon_rad)
    y = R * cos_lat * np.sin(lon_rad)
    z = R * np.sin(lat_rad)
    return x, y, z


def distance_3d_vec(x1, y1, z1, x2, y2, z2):
    """
    Vectorized 3D Euclidean distance calculation.

    Args:
        x1, y1, z1: arrays (N,) or scalars for first point(s)
        x2, y2, z2: arrays (N,) or scalars for second point(s)

    Returns:
        array (N,) of distances in same units as input
    """
    return np.sqrt((x1 - x2)**2 + (y1 - y2)**2 + (z1 - z2)**2)


# ============================================================
# Link Budget Functions
# ============================================================

def fspl_db_vec(distance_m, freq_hz):
    """
    Vectorized Free Space Path Loss calculation.

    FSPL = 20*log10(d) + 20*log10(f) - 147.55
    where d is in meters and f is in Hz.

    Args:
        distance_m: array (N,) of distances in meters
        freq_hz: scalar frequency in Hz

    Returns:
        array (N,) of FSPL values in dB
    """
    # Handle zero/negative distances to avoid log errors
    distance_m = np.maximum(distance_m, 1.0)
    return 20.0 * np.log10(distance_m) + 20.0 * np.log10(freq_hz) - 147.55


def off_axis_angle_vec(sat_x, sat_y, sat_z, ground_x, ground_y, ground_z,
                       center_x, center_y, center_z):
    """
    Vectorized off-axis angle calculation.

    Computes the angle between the satellite-to-ground vector and
    the satellite-to-beam-center (boresight) vector.

    Args:
        sat_x, sat_y, sat_z: scalars, satellite ECEF position in km
        ground_x, ground_y, ground_z: arrays (N,), ground point ECEF positions in km
        center_x, center_y, center_z: scalars, beam center ECEF position in km

    Returns:
        array (N,) of off-axis angles in degrees
    """
    # Vector from satellite to ground points
    vt_x = ground_x - sat_x
    vt_y = ground_y - sat_y
    vt_z = ground_z - sat_z

    # Vector from satellite to beam center (boresight direction)
    vb_x = center_x - sat_x
    vb_y = center_y - sat_y
    vb_z = center_z - sat_z

    # Dot product
    dot = vt_x * vb_x + vt_y * vb_y + vt_z * vb_z

    # Magnitudes
    mag_t = np.sqrt(vt_x**2 + vt_y**2 + vt_z**2)
    mag_b = np.sqrt(vb_x**2 + vb_y**2 + vb_z**2)

    # Cosine of angle (clipped to [-1, 1] to handle numerical errors)
    cos_ang = np.clip(dot / (mag_t * mag_b + 1e-10), -1.0, 1.0)

    return np.degrees(np.arccos(cos_ang))


def antenna_frame_angles_vec(sat_x, sat_y, sat_z, sat_vx, sat_vy, sat_vz,
                              ground_x, ground_y, ground_z):
    """
    Vectorized antenna frame angle calculation.

    Computes both the off-boresight angle (psi) and azimuth angle (phi) in the
    satellite's LVLH (Local Vertical Local Horizontal) antenna reference frame.

    The LVLH frame is defined as:
        +Z = nadir (toward Earth center)
        +X = along-track (velocity projected perpendicular to Z)
        +Y = cross-track (Z × X, completes right-hand system)

    For zero-velocity satellites (e.g., fixed satellite mode for testing):
        +X = local North (geographic North projected onto local horizontal plane)
        +Y = local East (completes right-hand system)
    This follows the NED (North-East-Down) convention commonly used for
    geostationary satellites in orbit-normal mode.

    Args:
        sat_x, sat_y, sat_z: scalars, satellite ECEF position in km
        sat_vx, sat_vy, sat_vz: scalars, satellite ECEF velocity in km/s
            (can be zero for fixed/stationary satellites)
        ground_x, ground_y, ground_z: arrays (N,), ground point ECEF positions in km

    Returns:
        (psi_deg, phi_deg): tuple of arrays (N,)
        - psi_deg: Off-boresight angles in degrees (0° = nadir/boresight)
        - phi_deg: Azimuth angles in antenna frame in degrees
            For moving satellites: 0° = along-track/+X, 90° = cross-track/+Y
            For stationary satellites: 0° = North, 90° = East
    """
    # Satellite distance from Earth center
    sat_mag = np.sqrt(sat_x**2 + sat_y**2 + sat_z**2)

    # Z-axis: nadir direction (toward Earth center)
    z_x = -sat_x / sat_mag
    z_y = -sat_y / sat_mag
    z_z = -sat_z / sat_mag

    # Project velocity perpendicular to Z to get along-track direction
    v_dot_z = sat_vx * z_x + sat_vy * z_y + sat_vz * z_z
    x_x = sat_vx - v_dot_z * z_x
    x_y = sat_vy - v_dot_z * z_y
    x_z = sat_vz - v_dot_z * z_z

    # Normalize X-axis
    x_mag = np.sqrt(x_x**2 + x_y**2 + x_z**2)
    if x_mag < 1e-10:
        # Degenerate case: zero velocity or velocity parallel to nadir
        # Use local North direction (NED convention) instead of arbitrary ECEF +X
        # This provides a physically meaningful, reproducible frame orientation
        # for fixed/stationary satellites or geostationary orbit-normal mode.
        #
        # Local North = geographic North pole direction projected onto local
        # horizontal plane (perpendicular to nadir).
        # North pole unit vector in ECEF: (0, 0, 1)
        # Project perpendicular to Z (nadir): N_local = N_pole - (N_pole · Z) * Z
        north_dot_z = z_z  # Since N_pole = (0, 0, 1), dot product is just z_z
        x_x = 0.0 - north_dot_z * z_x  # = -z_z * z_x
        x_y = 0.0 - north_dot_z * z_y  # = -z_z * z_y
        x_z = 1.0 - north_dot_z * z_z  # = 1 - z_z²

        x_mag = np.sqrt(x_x**2 + x_y**2 + x_z**2)
        if x_mag < 1e-10:
            # Satellite directly over North/South pole - local North undefined
            # Fall back to ECEF +X direction
            x_x, x_y, x_z = 1.0, 0.0, 0.0
            x_mag = 1.0
    x_x /= x_mag
    x_y /= x_mag
    x_z /= x_mag

    # Y-axis: cross-track (Z × X)
    y_x = z_y * x_z - z_z * x_y
    y_y = z_z * x_x - z_x * x_z
    y_z = z_x * x_y - z_y * x_x

    # Vector from satellite to ground points
    dx = ground_x - sat_x
    dy = ground_y - sat_y
    dz = ground_z - sat_z

    # Normalize target directions
    d_mag = np.sqrt(dx**2 + dy**2 + dz**2)
    d_mag = np.maximum(d_mag, 1e-10)  # Avoid division by zero
    dx = dx / d_mag
    dy = dy / d_mag
    dz = dz / d_mag

    # Off-boresight angle: angle between target direction and +Z (nadir)
    cos_psi = dx * z_x + dy * z_y + dz * z_z
    cos_psi = np.clip(cos_psi, -1.0, 1.0)
    psi_deg = np.degrees(np.arccos(cos_psi))

    # Azimuth in antenna frame: angle from +X axis in the X-Y plane
    d_dot_x = dx * x_x + dy * x_y + dz * x_z
    d_dot_y = dx * y_x + dy * y_y + dz * y_z

    phi_deg = np.degrees(np.arctan2(d_dot_y, d_dot_x))

    return psi_deg, phi_deg


def antenna_pattern_gaussian_vec(off_axis_deg, beamwidth_deg, max_gain_dbi=30.0):
    """
    Vectorized normalized Gaussian antenna pattern.

    Returns relative pattern in dB:
    - 0 dB at boresight (off_axis = 0)
    - Negative values off-axis
    - Floor at -max_gain_dbi (dynamic floor based on antenna gain)

    Args:
        off_axis_deg: array (N,) of off-axis angles in degrees
        beamwidth_deg: scalar 3dB beamwidth in degrees
        max_gain_dbi: scalar maximum antenna gain in dBi (determines pattern floor)

    Returns:
        array (N,) of pattern values in dB (0 at boresight)
    """
    rolloff = 12.0 * (off_axis_deg / beamwidth_deg) ** 2
    return np.maximum(-max_gain_dbi, -rolloff)


def antenna_gain_gaussian_vec(off_axis_deg, peak_gain_dbi, beamwidth_deg, max_gain_dbi=30.0):
    """
    Vectorized Gaussian antenna gain (peak_gain + pattern).

    Args:
        off_axis_deg: array (N,) of off-axis angles in degrees
        peak_gain_dbi: scalar peak gain in dBi at boresight
        beamwidth_deg: scalar 3dB beamwidth in degrees
        max_gain_dbi: scalar maximum antenna gain in dBi (determines pattern floor)

    Returns:
        array (N,) of antenna gain values in dBi
    """
    pattern = antenna_pattern_gaussian_vec(off_axis_deg, beamwidth_deg, max_gain_dbi)
    return peak_gain_dbi + pattern


def antenna_pattern_bessel_vec(off_axis_deg, beamwidth_deg, freq_hz, aperture_m=1.0, max_gain_dbi=30.0):
    """
    Vectorized normalized Bessel antenna pattern (TR 38.811).

    Returns relative pattern in dB:
    - 0 dB at boresight (off_axis = 0)
    - Negative values off-axis with realistic sidelobes
    - Floor at -max_gain_dbi (dynamic floor based on antenna gain)

    Uses the Bessel J1 function for realistic sidelobe modeling.
    scipy.special.j1 is already vectorized.

    Args:
        off_axis_deg: array (N,) of off-axis angles in degrees
        beamwidth_deg: scalar (for API compatibility, not used in Bessel)
        freq_hz: scalar frequency in Hz
        aperture_m: scalar aperture radius in meters
        max_gain_dbi: scalar maximum antenna gain in dBi (determines pattern floor)

    Returns:
        array (N,) of pattern values in dB (0 at boresight)
    """
    c = 299792458.0  # Speed of light in m/s
    k = 2.0 * np.pi * freq_hz / c
    theta_rad = np.radians(off_axis_deg)
    x = k * aperture_m * np.sin(theta_rad)

    # Handle x=0 (on-axis) to avoid division by zero
    # Correct Bessel pattern: (2 * J1(x) / x)^2
    # At x=0: limit is 1.0, so pattern = 0 dB (boresight)
    with np.errstate(divide='ignore', invalid='ignore'):
        bessel_term = np.where(np.abs(x) < 1e-10, 1.0, 2.0 * j1(x) / x)

    # bessel_term already includes factor of 2, so just square it
    normalized_gain = bessel_term ** 2
    pattern = 10.0 * np.log10(np.maximum(normalized_gain, 1e-10))
    # Apply dynamic floor based on max antenna gain
    return np.maximum(-max_gain_dbi, pattern)


def antenna_pattern_itu_s672_vec(
    off_axis_deg,
    beamwidth_deg,
    max_gain_dbi=30.0,
    ln_db=-20.0,
    ellipticity_ratio=1.0
):
    """
    Vectorized ITU-R S.672-4 antenna pattern for FSS spacecraft antennas.

    Returns relative pattern in dB:
    - 0 dB at boresight (off_axis = 0)
    - Negative values off-axis following ITU-R S.672 regions

    Args:
        off_axis_deg: array (N,) of off-axis angles in degrees
        beamwidth_deg: scalar 3dB beamwidth in degrees (full beamwidth)
        max_gain_dbi: scalar maximum gain Gm in dBi (affects sidelobe calculations)
        ln_db: scalar near-in sidelobe level (-20 or -25 dB)
        ellipticity_ratio: scalar z = major/minor axis (z >= 1, circular when z=1)

    Returns:
        array (N,) of pattern values in dB (0 at boresight)
    """
    psi = np.abs(off_axis_deg)
    psi_b = max(0.1, beamwidth_deg) / 2.0  # Half of 3 dB beamwidth
    z = max(1.0, ellipticity_ratio)
    gm = max_gain_dbi
    ln = ln_db
    lf = 0.0  # Far sidelobe level fixed at 0 dBi per ITU-R S.672

    # Lookup table for a, b, alpha based on LN
    alpha = 2.0
    b = 6.32

    # Compute 'a' based on LN
    log_z = np.log10(z) if z > 1 else 0.0
    if ln <= -25.0:
        a = 2.58 * np.sqrt(max(0.0, 1.0 - 0.8 * log_z))
    else:
        # Default to LN = -20 dB
        a = 2.58 * np.sqrt(max(0.0, 1.0 - log_z))

    # Derived parameters
    x_param = gm + ln + 25.0 * np.log10(b * psi_b) if (b * psi_b) > 0 else gm + ln
    y_param = b * psi_b * (10.0 ** (0.04 * (gm + ln - lf)))
    lb = max(0.0, 15.0 + ln + 0.25 * gm + 5.0 * log_z)

    # Initialize output array
    g_abs = np.zeros_like(psi, dtype=np.float64)

    # Region 1: Main lobe rolloff (0 <= psi <= a*psi_b)
    # G(psi) = Gm - 3*(psi/psi_b)^alpha
    mask1 = psi <= a * psi_b
    g_abs[mask1] = gm - 3.0 * ((psi[mask1] / psi_b) ** alpha)

    # Region 2a: Near sidelobe (sloped) (a*psi_b < psi <= 0.5*b*psi_b)
    # G(psi) = Gm + LN + 20*log10(z)
    mask2a = (psi > a * psi_b) & (psi <= 0.5 * b * psi_b)
    g_abs[mask2a] = gm + ln + 20.0 * log_z

    # Region 2b: Near sidelobe (flat) (0.5*b*psi_b < psi <= b*psi_b)
    # G(psi) = Gm + LN
    mask2b = (psi > 0.5 * b * psi_b) & (psi <= b * psi_b)
    g_abs[mask2b] = gm + ln

    # Region 3: Far sidelobe (decay) (b*psi_b < psi <= Y)
    # G(psi) = X - 25*log10(psi)
    mask3 = (psi > b * psi_b) & (psi <= y_param)
    with np.errstate(divide='ignore', invalid='ignore'):
        g_abs[mask3] = x_param - 25.0 * np.log10(np.maximum(psi[mask3], 1e-10))

    # Region 4a: Far sidelobe (floor) (Y < psi <= 90)
    # G(psi) = LF
    mask4a = (psi > y_param) & (psi <= 90.0)
    g_abs[mask4a] = lf

    # Region 4b: Back lobe (90 < psi <= 180)
    # G(psi) = LB
    mask4b = psi > 90.0
    g_abs[mask4b] = lb

    # Return normalized pattern: G(psi) - Gm
    # This gives 0 dB at boresight and negative values off-axis
    return g_abs - gm


def antenna_pattern_phased_array_vec(
    psi_deg, phi_deg,
    num_elements_x=8, num_elements_y=8,
    spacing_wl=0.5, element_exponent=1.3,
    max_gain_dbi=30.0
):
    """
    Vectorized uniform rectangular phased array antenna pattern.

    Args:
        psi_deg: array (N,) of off-boresight angles in degrees
        phi_deg: array (N,) of azimuth angles in antenna frame in degrees
        num_elements_x: Number of elements in X (along-track) direction
        num_elements_y: Number of elements in Y (cross-track) direction
        spacing_wl: Element spacing in wavelengths
        element_exponent: Cosine exponent for element pattern
        max_gain_dbi: scalar maximum antenna gain in dBi (determines pattern floor)

    Returns:
        array (N,) of normalized pattern gains in dB (0 at boresight)
    """
    psi_deg = np.asarray(psi_deg, dtype=np.float64)
    phi_deg = np.asarray(phi_deg, dtype=np.float64)

    psi_rad = np.radians(psi_deg)
    phi_rad = np.radians(phi_deg)

    # Direction cosines
    sin_psi = np.sin(psi_rad)
    u = sin_psi * np.cos(phi_rad)  # Along-track
    v = sin_psi * np.sin(phi_rad)  # Cross-track

    # Element spacing phase (k * d = 2 * pi * d/lambda)
    kd = 2.0 * np.pi * spacing_wl

    # Array factor phase terms
    psi_x = kd * u
    psi_y = kd * v

    # Compute array factors
    def array_factor_vec(n_elements, psi_arr):
        """Vectorized array factor for uniform linear array."""
        if n_elements <= 1:
            return np.ones_like(psi_arr)
        half_psi = psi_arr / 2.0
        # Handle small angles
        small_angle = np.abs(half_psi) < 1e-10
        # Compute for non-small angles
        numerator = np.sin(n_elements * half_psi)
        denominator = n_elements * np.sin(half_psi)
        # Avoid division by zero
        denominator = np.where(np.abs(denominator) < 1e-10, 1e-10, denominator)
        af = numerator / denominator
        # For small angles, AF = 1
        af = np.where(small_angle, 1.0, af)
        return af

    af_x = array_factor_vec(num_elements_x, psi_x)
    af_y = array_factor_vec(num_elements_y, psi_y)

    # Combined array factor
    af_total = af_x * af_y

    # Array factor in dB (use dynamic floor)
    af_abs = np.abs(af_total)
    af_db = np.where(af_abs < 1e-10, -max_gain_dbi, 20.0 * np.log10(af_abs))

    # Element pattern: cosine taper (use dynamic floor)
    cos_psi = np.cos(psi_rad)
    # Behind array (psi > 90) gets floor value
    element_db = np.where(
        cos_psi <= 0,
        -max_gain_dbi,
        element_exponent * 10.0 * np.log10(np.maximum(cos_psi, 1e-10))
    )

    # Total pattern
    total_db = af_db + element_db

    # Floor at -max_gain_dbi (dynamic floor based on antenna gain)
    return np.maximum(total_db, -max_gain_dbi)


def doppler_hz_vec(sat_x, sat_y, sat_z, sat_vx, sat_vy, sat_vz,
                   gnd_x, gnd_y, gnd_z, freq_hz):
    """
    Vectorized Doppler frequency shift calculation.

    Args:
        sat_x, sat_y, sat_z: Satellite ECEF position in km (scalars)
        sat_vx, sat_vy, sat_vz: Satellite ECEF velocity in m/s (scalars)
        gnd_x, gnd_y, gnd_z: Ground point ECEF positions in km (arrays)
        freq_hz: Carrier frequency in Hz (scalar)

    Returns:
        array (N,) of Doppler shifts in Hz
    """
    c_light = 299792458.0  # Speed of light in m/s

    # Convert satellite position from km to m for consistency with velocity
    sat_x_m = sat_x * 1000.0
    sat_y_m = sat_y * 1000.0
    sat_z_m = sat_z * 1000.0

    # Convert ground positions from km to m
    gnd_x_m = gnd_x * 1000.0
    gnd_y_m = gnd_y * 1000.0
    gnd_z_m = gnd_z * 1000.0

    # Vector from ground to satellite (in meters)
    dx = sat_x_m - gnd_x_m
    dy = sat_y_m - gnd_y_m
    dz = sat_z_m - gnd_z_m

    rng = np.sqrt(dx**2 + dy**2 + dz**2)
    rng = np.maximum(rng, 1.0)  # Avoid division by zero

    # Unit vector from ground to satellite
    ux = dx / rng
    uy = dy / rng
    uz = dz / rng

    # Radial velocity (negative = approaching)
    v_radial = -(sat_vx * ux + sat_vy * uy + sat_vz * uz)

    return (v_radial / c_light) * freq_hz


# ============================================================
# Grid Generation
# ============================================================

def generate_grid_arrays(center_lat, center_lon, span_km, step_km):
    """
    Generate grid coordinate arrays.

    Creates a rectangular grid centered on (center_lat, center_lon)
    extending span_km in each direction with step_km resolution.

    Args:
        center_lat: Grid center latitude in degrees
        center_lon: Grid center longitude in degrees
        span_km: Half-width of grid in km (total width = 2 * span_km)
        step_km: Grid step size in km

    Returns:
        lat_arr: 1D array of all grid point latitudes
        lon_arr: 1D array of all grid point longitudes
        bounds: dict with grid metadata (west, south, east, north, latSteps, lonSteps)
    """
    # Convert km to degrees (approximate)
    lat_km_to_deg = 1.0 / 110.574
    lon_km_to_deg = 1.0 / (111.320 * np.cos(np.radians(center_lat)))

    lat_start = center_lat - span_km * lat_km_to_deg
    lat_end = center_lat + span_km * lat_km_to_deg
    lon_start = center_lon - span_km * lon_km_to_deg
    lon_end = center_lon + span_km * lon_km_to_deg

    lat_1d = np.arange(lat_start, lat_end + step_km * lat_km_to_deg * 0.5,
                       step_km * lat_km_to_deg)
    lon_1d = np.arange(lon_start, lon_end + step_km * lon_km_to_deg * 0.5,
                       step_km * lon_km_to_deg)

    # Create meshgrid and flatten to 1D arrays
    lon_grid, lat_grid = np.meshgrid(lon_1d, lat_1d)
    lat_arr = lat_grid.ravel()
    lon_arr = lon_grid.ravel()

    # Calculate step sizes in degrees for frontend heatmap rendering
    lat_step_deg = step_km * lat_km_to_deg
    lon_step_deg = step_km * lon_km_to_deg

    bounds = {
        "west": float(lon_start),
        "south": float(lat_start),
        "east": float(lon_end),
        "north": float(lat_end),
        "latSteps": len(lat_1d),
        "lonSteps": len(lon_1d),
        "latStep": float(lat_step_deg),
        "lonStep": float(lon_step_deg),
    }

    return lat_arr, lon_arr, bounds


def generate_grid_arrays_from_bbox(bbox, step_km):
    """
    Generate grid coordinate arrays from a bounding box.

    Creates a rectangular grid covering the given bounding box with step_km resolution.

    Args:
        bbox: Tuple of (min_lon, min_lat, max_lon, max_lat) in degrees
        step_km: Grid step size in km

    Returns:
        lat_arr: 1D array of all grid point latitudes
        lon_arr: 1D array of all grid point longitudes
        bounds: dict with grid metadata (west, south, east, north, latSteps, lonSteps)
    """
    min_lon, min_lat, max_lon, max_lat = bbox

    # Calculate center for longitude conversion
    center_lat = (min_lat + max_lat) / 2.0

    # Convert km to degrees (approximate)
    lat_km_to_deg = 1.0 / 110.574
    lon_km_to_deg = 1.0 / (111.320 * np.cos(np.radians(center_lat)) + 1e-9)

    lat_step_deg = step_km * lat_km_to_deg
    lon_step_deg = step_km * lon_km_to_deg

    lat_1d = np.arange(min_lat, max_lat + lat_step_deg * 0.5, lat_step_deg)
    lon_1d = np.arange(min_lon, max_lon + lon_step_deg * 0.5, lon_step_deg)

    # Create meshgrid and flatten to 1D arrays
    lon_grid, lat_grid = np.meshgrid(lon_1d, lat_1d)
    lat_arr = lat_grid.ravel()
    lon_arr = lon_grid.ravel()

    bounds = {
        "west": float(min_lon),
        "south": float(min_lat),
        "east": float(max_lon),
        "north": float(max_lat),
        "latSteps": len(lat_1d),
        "lonSteps": len(lon_1d),
        "latStep": float(lat_step_deg),
        "lonStep": float(lon_step_deg),
    }

    return lat_arr, lon_arr, bounds


# ============================================================
# Main Grid Computation
# ============================================================

def build_coverage_grid_vectorized(
    sat_lat, sat_lon, sat_alt_km,
    sat_vel_x=None, sat_vel_y=None, sat_vel_z=None,
    center_lat=None, center_lon=None, span_km=None, step_km=None,
    eirp_dbw=None, rx_gain_dbi=None, beamwidth_deg=None, freq_hz=None,
    antenna_model="gaussian",
    clutter_func=None,
    progress_callback=None,
    beam_center_lat=None,
    beam_center_lon=None,
    bbox=None,
    aperture_radius_m=None,
    max_gain_dbi=30.0,
    ln_db=-20.0,
    ellipticity_ratio=1.0,
    # Phased array parameters
    num_elements_x=8,
    num_elements_y=8,
    spacing_wl=0.5,
    element_exponent=1.3,
    # Additional losses
    additional_losses_db=0.0,
    polarization_loss_db=0.0,
):
    """
    Vectorized coverage grid computation.

    Computes RSSI for all grid points using vectorized NumPy operations.
    Approximately 10x faster than scalar Python implementation.

    Args:
        sat_lat, sat_lon, sat_alt_km: Satellite position (degrees, degrees, km)
        center_lat, center_lon: Grid center (user's area of interest)
        span_km: Half-width of grid in km (ignored if bbox is provided)
        step_km: Grid step size in km
        eirp_dbw: Effective Isotropic Radiated Power in dBW
        rx_gain_dbi: Receiver antenna gain in dBi
        beamwidth_deg: 3dB beamwidth in degrees
        freq_hz: Frequency in Hz
        antenna_model: "gaussian" or "bessel"
        clutter_func: Optional function(lat, lon) -> clutter_db for terrain loss
        progress_callback: Optional function(percent) for progress updates
        beam_center_lat, beam_center_lon: Beam boresight center (defaults to sat nadir)
        bbox: Optional (min_lon, min_lat, max_lon, max_lat) - overrides center/span
        aperture_radius_m: Aperture radius in meters (for Bessel model)

    Returns:
        points: list of dicts with keys (lat, lon, fspl, pattern_db, rx, clutter)
        bounds: dict with grid metadata
    """
    # 1. Generate grid coordinate arrays
    if bbox is not None:
        lat_arr, lon_arr, bounds = generate_grid_arrays_from_bbox(bbox, step_km)
    else:
        lat_arr, lon_arr, bounds = generate_grid_arrays(
            center_lat, center_lon, span_km, step_km
        )
    n_points = len(lat_arr)

    if progress_callback:
        progress_callback(5)

    # 2. Convert all coordinates to ECEF (vectorized)
    gnd_x, gnd_y, gnd_z = latlon_to_ecef_vec(lat_arr, lon_arr, 0.0)

    # Satellite position (single point)
    sat_xyz = latlon_to_ecef_vec(
        np.array([sat_lat]), np.array([sat_lon]), sat_alt_km
    )
    sat_x, sat_y, sat_z = sat_xyz[0][0], sat_xyz[1][0], sat_xyz[2][0]

    # Beam center position (nadir-pointing: use satellite position if not specified)
    beam_lat = beam_center_lat if beam_center_lat is not None else sat_lat
    beam_lon = beam_center_lon if beam_center_lon is not None else sat_lon
    ctr_xyz = latlon_to_ecef_vec(
        np.array([beam_lat]), np.array([beam_lon]), 0.0
    )
    ctr_x, ctr_y, ctr_z = ctr_xyz[0][0], ctr_xyz[1][0], ctr_xyz[2][0]

    if progress_callback:
        progress_callback(15)

    # 3. Calculate slant range (vectorized)
    slant_km = distance_3d_vec(gnd_x, gnd_y, gnd_z, sat_x, sat_y, sat_z)

    # 4. Calculate FSPL (vectorized)
    fspl_arr = fspl_db_vec(slant_km * 1000.0, freq_hz)

    if progress_callback:
        progress_callback(30)

    # 5. Calculate off-axis angles (vectorized)
    off_axis_arr = off_axis_angle_vec(
        sat_x, sat_y, sat_z,
        gnd_x, gnd_y, gnd_z,
        ctr_x, ctr_y, ctr_z
    )

    if progress_callback:
        progress_callback(50)

    # 6. Calculate normalized antenna pattern (vectorized)
    if antenna_model == "itu_s672":
        pattern_arr = antenna_pattern_itu_s672_vec(
            off_axis_arr, beamwidth_deg, max_gain_dbi, ln_db, ellipticity_ratio
        )
    elif antenna_model == "bessel":
        aperture = aperture_radius_m if aperture_radius_m else 1.0
        pattern_arr = antenna_pattern_bessel_vec(
            off_axis_arr, beamwidth_deg, freq_hz, aperture, max_gain_dbi
        )
    elif antenna_model == "phased_array":
        # Phased array needs both psi and phi angles
        # Check if velocity is available for proper LVLH frame
        if sat_vel_x is not None and sat_vel_y is not None and sat_vel_z is not None:
            psi_arr, phi_arr = antenna_frame_angles_vec(
                sat_x, sat_y, sat_z,
                sat_vel_x, sat_vel_y, sat_vel_z,
                gnd_x, gnd_y, gnd_z
            )
        else:
            # Fallback: use off_axis as psi, assume phi=0 (no velocity info)
            psi_arr = off_axis_arr
            phi_arr = np.zeros_like(off_axis_arr)
        pattern_arr = antenna_pattern_phased_array_vec(
            psi_arr, phi_arr,
            num_elements_x, num_elements_y,
            spacing_wl, element_exponent,
            max_gain_dbi
        )
    else:
        pattern_arr = antenna_pattern_gaussian_vec(
            off_axis_arr, beamwidth_deg, max_gain_dbi
        )

    if progress_callback:
        progress_callback(65)

    # 7. Calculate clutter loss (still sequential if provided - I/O bound)
    if clutter_func is not None:
        clutter_arr = np.zeros(n_points, dtype=np.float64)
        for i in range(n_points):
            clutter_arr[i] = clutter_func(lat_arr[i], lon_arr[i])
            if progress_callback and i > 0 and i % 500 == 0:
                progress_callback(65 + int(25 * i / n_points))
    else:
        clutter_arr = np.zeros(n_points, dtype=np.float64)

    if progress_callback:
        progress_callback(90)

    # 8. Calculate received power (vectorized)
    # Received Power = EIRP + Pattern + Rx_Gain - FSPL - Clutter - Additional_Losses - Polarization_Loss
    total_additional_losses = additional_losses_db + polarization_loss_db
    received_power_dbw = eirp_dbw + pattern_arr + rx_gain_dbi - fspl_arr - clutter_arr - total_additional_losses
    received_power_dbm = received_power_dbw + 30.0  # Convert dBW to dBm

    # 8b. Calculate elevation and azimuth for CSV export (vectorized)
    # Pass observer altitude for accurate calculation
    elevation_arr = compute_elevation_vec(lat_arr, lon_arr, sat_lat, sat_lon, sat_alt_km, 0.0)
    azimuth_arr = compute_azimuth_vec(lat_arr, lon_arr, sat_lat, sat_lon, sat_alt_km, 0.0)

    # 8c. Calculate Doppler shift (vectorized)
    if sat_vel_x is not None and sat_vel_y is not None and sat_vel_z is not None:
        doppler_arr = doppler_hz_vec(
            sat_x, sat_y, sat_z,
            sat_vel_x, sat_vel_y, sat_vel_z,
            gnd_x, gnd_y, gnd_z,
            freq_hz
        )
    else:
        doppler_arr = np.zeros(n_points, dtype=np.float64)

    # 9. Convert to list of dicts for compatibility with existing code
    points = []
    for i in range(n_points):
        points.append({
            "lat": float(lat_arr[i]),
            "lon": float(lon_arr[i]),
            "fspl": float(fspl_arr[i]),
            "pattern_db": float(pattern_arr[i]),
            "rx": float(received_power_dbm[i]),
            "clutter": float(clutter_arr[i]),
            "distance_km": float(slant_km[i]),
            "off_axis_deg": float(off_axis_arr[i]),
            "elevation_deg": float(elevation_arr[i]),
            "azimuth_deg": float(azimuth_arr[i]),
            "doppler_hz": float(doppler_arr[i]),
            "additional_losses_db": float(additional_losses_db),
            "polarization_loss_db": float(polarization_loss_db),
        })

    if progress_callback:
        progress_callback(100)

    return points, bounds


# ============================================================
# Utility Functions
# ============================================================

def compute_elevation_vec(obs_lat, obs_lon, sat_lat, sat_lon, sat_alt_km, obs_alt_km=0.0):
    """
    Vectorized elevation angle calculation.

    Args:
        obs_lat, obs_lon: Observer position in degrees (scalars or arrays)
        sat_lat, sat_lon: Satellite nadir position in degrees (scalars or arrays)
        sat_alt_km: Satellite altitude in km (scalar or array)
        obs_alt_km: Observer altitude in km (scalar or array, default 0 for sea level)

    Returns:
        Elevation angle in degrees
    """
    R = 6371.0  # Earth radius in km
    R_obs = R + obs_alt_km  # Observer radius from Earth center
    Rs = R + sat_alt_km

    obs_lat_rad = np.radians(obs_lat)
    obs_lon_rad = np.radians(obs_lon)
    sat_lat_rad = np.radians(sat_lat)
    sat_lon_rad = np.radians(sat_lon)

    dlon = sat_lon_rad - obs_lon_rad

    # Central angle using spherical law of cosines
    cos_d_sigma = (np.sin(obs_lat_rad) * np.sin(sat_lat_rad) +
                   np.cos(obs_lat_rad) * np.cos(sat_lat_rad) * np.cos(dlon))
    cos_d_sigma = np.clip(cos_d_sigma, -1.0, 1.0)
    d_sigma = np.arccos(cos_d_sigma)

    # Slant range (using observer altitude)
    slant_km = np.sqrt(Rs**2 + R_obs**2 - 2 * Rs * R_obs * np.cos(d_sigma))

    # Elevation angle (using observer altitude)
    sin_el = (Rs * np.cos(d_sigma) - R_obs) / slant_km
    sin_el = np.clip(sin_el, -1.0, 1.0)
    el_deg = np.degrees(np.arcsin(sin_el))

    return el_deg


def compute_azimuth_vec(gnd_lat, gnd_lon, sat_lat, sat_lon, sat_alt_km, gnd_alt_km=0.0):
    """
    Vectorized azimuth angle calculation from ground to satellite.

    Args:
        gnd_lat, gnd_lon: Ground point(s) in degrees (arrays)
        sat_lat, sat_lon: Satellite nadir in degrees (scalars)
        sat_alt_km: Satellite altitude in km (scalar)
        gnd_alt_km: Ground altitude in km (scalar or array, default 0 for sea level)

    Returns:
        Azimuth angle in degrees (0=N, 90=E, 180=S, 270=W)
    """
    # Convert ground and satellite to ECEF
    gnd_x, gnd_y, gnd_z = latlon_to_ecef_vec(gnd_lat, gnd_lon, gnd_alt_km)
    sat_xyz = latlon_to_ecef_vec(np.array([sat_lat]), np.array([sat_lon]), sat_alt_km)
    sat_x, sat_y, sat_z = sat_xyz[0][0], sat_xyz[1][0], sat_xyz[2][0]

    # Vector from ground to satellite
    dx = sat_x - gnd_x
    dy = sat_y - gnd_y
    dz = sat_z - gnd_z

    # ENU vectors at each ground point
    lat_rad = np.radians(gnd_lat)
    lon_rad = np.radians(gnd_lon)
    sin_lat = np.sin(lat_rad)
    cos_lat = np.cos(lat_rad)
    sin_lon = np.sin(lon_rad)
    cos_lon = np.cos(lon_rad)

    # East: [-sin(lon), cos(lon), 0]
    east = -sin_lon * dx + cos_lon * dy
    # North: [-sin(lat)*cos(lon), -sin(lat)*sin(lon), cos(lat)]
    north = -sin_lat * cos_lon * dx - sin_lat * sin_lon * dy + cos_lat * dz

    # Azimuth: angle from North, clockwise positive
    az_rad = np.arctan2(east, north)
    az_deg = np.degrees(az_rad)
    az_deg = np.where(az_deg < 0, az_deg + 360.0, az_deg)

    return az_deg


def haversine_km_vec(lat1, lon1, lat2, lon2):
    """
    Vectorized Haversine distance calculation.

    Args:
        lat1, lon1: First point(s) in degrees
        lat2, lon2: Second point(s) in degrees

    Returns:
        Distance in km
    """
    R = 6371.0  # Earth radius in km

    lat1_rad = np.radians(lat1)
    lat2_rad = np.radians(lat2)
    dlat = np.radians(lat2 - lat1)
    dlon = np.radians(lon2 - lon1)

    a = (np.sin(dlat / 2)**2 +
         np.cos(lat1_rad) * np.cos(lat2_rad) * np.sin(dlon / 2)**2)
    return 2 * R * np.arcsin(np.sqrt(a))


# ============================================================
# Multi-Satellite Grid Computation
# ============================================================

def build_coverage_grid_multi_sat(
    satellites: list[dict],
    center_lat: float,
    center_lon: float,
    span_km: float | None = None,
    step_km: float = 10.0,
    bbox: tuple[float, float, float, float] | None = None,
    eirp_dbw: float = 70.0,
    rx_gain_dbi: float = 0.0,
    beamwidth_deg: float = 3.0,
    freq_hz: float = 12e9,
    min_el_deg: float = 10.0,
    antenna_model: str = "gaussian",
    aperture_radius_m: float | None = None,
    clutter_func: Callable | None = None,
    progress_callback: Callable | None = None,
    max_gain_dbi: float = 30.0,
    ln_db: float = -20.0,
    ellipticity_ratio: float = 1.0,
    atmospheric_mode: str = "disable",
    availability_percent: float = 99.0,
    aperture_radius_wl: float = 10.0,
    num_elements_x: int = 8,
    num_elements_y: int = 8,
    spacing_wl: float = 0.5,
    element_exponent: float = 1.3,
    # Additional losses
    additional_losses_db: float = 0.0,
    polarization_loss_db: float = 0.0,
) -> tuple[list[dict], dict]:
    """
    Vectorized coverage grid with per-grid-point satellite selection.

    For each grid point, selects the satellite that provides the highest RSSI.
    Clutter is pre-computed once and reused for all satellites (critical optimization).

    Args:
        satellites: List of satellite dicts with keys:
            - lat, lon, alt_km: position (degrees, degrees, km)
            - name or id: identifier
            - vel_x, vel_y, vel_z: velocity in m/s (optional, for Doppler)
        center_lat, center_lon: Grid center (for span-based grid)
        span_km: Half-width of grid in km (ignored if bbox provided)
        step_km: Grid step size in km
        bbox: Optional (min_lon, min_lat, max_lon, max_lat) - overrides center/span
        eirp_dbw: Effective Isotropic Radiated Power in dBW
        rx_gain_dbi: Receiver antenna gain in dBi
        beamwidth_deg: 3dB beamwidth in degrees
        freq_hz: Frequency in Hz
        min_el_deg: Minimum elevation angle in degrees
        antenna_model: "gaussian", "bessel", "itu_s672", or "phased_array"
        aperture_radius_m: Aperture radius in meters (for Bessel model)
        clutter_func: Optional function(lat, lon) -> clutter_db
        progress_callback: Optional function(percent) for progress updates
        atmospheric_mode: "enable" or "disable" for ITU-R P.618 atmospheric losses
        availability_percent: Link availability target (e.g., 99.0 for 99%)
        aperture_radius_wl: Aperture radius in wavelengths (for antenna diameter derivation)
        num_elements_x: Number of elements in X (along-track) for phased_array model
        num_elements_y: Number of elements in Y (cross-track) for phased_array model
        spacing_wl: Element spacing in wavelengths for phased_array model
        element_exponent: Cosine element pattern exponent for phased_array model

    Returns:
        points: list of dicts with keys:
            lat, lon, sat_id, sat_lat, sat_lon, sat_alt,
            fspl, pattern_db, rx, clutter, distance_km, off_axis_deg,
            elevation_deg, azimuth_deg, doppler_hz,
            atm_total_db, atm_rain_db, atm_gas_db, atm_cloud_db, atm_scint_db
        bounds: dict with grid metadata
    """
    if not satellites:
        return [], {}

    # 1. Generate grid coordinate arrays (ONCE)
    if bbox is not None:
        lat_arr, lon_arr, bounds = generate_grid_arrays_from_bbox(bbox, step_km)
    else:
        lat_arr, lon_arr, bounds = generate_grid_arrays(
            center_lat, center_lon, span_km or 500.0, step_km
        )
    n_points = len(lat_arr)

    if progress_callback:
        progress_callback(5)

    # 2. Convert grid to ECEF (ONCE)
    gnd_x, gnd_y, gnd_z = latlon_to_ecef_vec(lat_arr, lon_arr, 0.0)

    if progress_callback:
        progress_callback(10)

    # 3. Pre-compute clutter for all grid points (ONCE - critical optimization!)
    if clutter_func is not None:
        clutter_arr = np.zeros(n_points, dtype=np.float64)
        for i in range(n_points):
            clutter_arr[i] = clutter_func(lat_arr[i], lon_arr[i])
            if progress_callback and i > 0 and i % 500 == 0:
                progress_callback(10 + int(40 * i / n_points))
    else:
        clutter_arr = np.zeros(n_points, dtype=np.float64)

    if progress_callback:
        progress_callback(50)

    # 4. Initialize tracking arrays for best satellite per point
    best_received_power = np.full(n_points, -np.inf, dtype=np.float64)
    best_sat_idx = np.full(n_points, -1, dtype=np.int32)
    best_fspl = np.zeros(n_points, dtype=np.float64)
    best_pattern = np.zeros(n_points, dtype=np.float64)
    best_distance = np.zeros(n_points, dtype=np.float64)
    best_off_axis = np.zeros(n_points, dtype=np.float64)
    best_elevation = np.zeros(n_points, dtype=np.float64)
    best_azimuth = np.zeros(n_points, dtype=np.float64)
    best_doppler = np.zeros(n_points, dtype=np.float64)

    n_sats = len(satellites)

    # 5. Loop through satellites
    for s_idx, sat in enumerate(satellites):
        sat_lat = sat.get("lat", 0.0)
        sat_lon = sat.get("lon", 0.0)
        sat_alt = sat.get("alt_km", 500.0)

        # Quick filter: skip if center elevation is way below threshold
        center_el = compute_elevation_vec(
            np.array([center_lat]), np.array([center_lon]),
            sat_lat, sat_lon, sat_alt
        )[0]
        if center_el < min_el_deg - 10.0:
            continue

        # Compute satellite ECEF position
        sat_xyz = latlon_to_ecef_vec(
            np.array([sat_lat]), np.array([sat_lon]), sat_alt
        )
        sat_x, sat_y, sat_z = sat_xyz[0][0], sat_xyz[1][0], sat_xyz[2][0]

        # Extract satellite velocity (needed for phased array and Doppler)
        vel_x = sat.get("vel_x")
        vel_y = sat.get("vel_y")
        vel_z = sat.get("vel_z")

        # Beam center = nadir (sub-satellite point)
        ctr_xyz = latlon_to_ecef_vec(
            np.array([sat_lat]), np.array([sat_lon]), 0.0
        )
        ctr_x, ctr_y, ctr_z = ctr_xyz[0][0], ctr_xyz[1][0], ctr_xyz[2][0]

        # Vectorized: slant range
        slant_km = distance_3d_vec(gnd_x, gnd_y, gnd_z, sat_x, sat_y, sat_z)

        # Vectorized: FSPL
        fspl_arr = fspl_db_vec(slant_km * 1000.0, freq_hz)

        # Vectorized: off-axis angle
        off_axis_arr = off_axis_angle_vec(
            sat_x, sat_y, sat_z,
            gnd_x, gnd_y, gnd_z,
            ctr_x, ctr_y, ctr_z
        )

        # Vectorized: antenna pattern
        if antenna_model == "itu_s672":
            pattern_arr = antenna_pattern_itu_s672_vec(
                off_axis_arr, beamwidth_deg, max_gain_dbi, ln_db, ellipticity_ratio
            )
        elif antenna_model == "bessel":
            aperture = aperture_radius_m if aperture_radius_m else 1.0
            pattern_arr = antenna_pattern_bessel_vec(
                off_axis_arr, beamwidth_deg, freq_hz, aperture, max_gain_dbi
            )
        elif antenna_model == "phased_array":
            # Phased array requires (psi, phi) in antenna frame
            if vel_x is not None and vel_y is not None and vel_z is not None:
                psi_arr, phi_arr = antenna_frame_angles_vec(
                    sat_x, sat_y, sat_z,
                    vel_x, vel_y, vel_z,
                    gnd_x, gnd_y, gnd_z
                )
            else:
                # Fallback: use off-axis as psi, phi=0
                psi_arr = off_axis_arr
                phi_arr = np.zeros_like(off_axis_arr)
            pattern_arr = antenna_pattern_phased_array_vec(
                psi_arr, phi_arr,
                num_elements_x, num_elements_y,
                spacing_wl, element_exponent,
                max_gain_dbi
            )
        else:
            pattern_arr = antenna_pattern_gaussian_vec(off_axis_arr, beamwidth_deg, max_gain_dbi)

        # Vectorized: elevation angle (using observer altitude)
        elevation_arr = compute_elevation_vec(lat_arr, lon_arr, sat_lat, sat_lon, sat_alt, 0.0)

        # Vectorized: azimuth angle (using observer altitude)
        azimuth_arr = compute_azimuth_vec(lat_arr, lon_arr, sat_lat, sat_lon, sat_alt, 0.0)

        # Vectorized: Doppler shift (velocity already extracted above)
        if vel_x is not None and vel_y is not None and vel_z is not None:
            doppler_arr = doppler_hz_vec(
                sat_x, sat_y, sat_z,
                vel_x, vel_y, vel_z,
                gnd_x, gnd_y, gnd_z,
                freq_hz
            )
        else:
            doppler_arr = np.zeros(n_points, dtype=np.float64)

        # Compute received power: EIRP + pattern + rx_gain - FSPL - clutter - additional_losses - polarization_loss
        total_additional_losses = additional_losses_db + polarization_loss_db
        received_power_arr = eirp_dbw + pattern_arr + rx_gain_dbi - fspl_arr - clutter_arr - total_additional_losses

        # Apply elevation mask: points below min_el get -inf received power
        received_power_arr = np.where(elevation_arr >= min_el_deg, received_power_arr, -np.inf)

        # Update best arrays where this satellite provides higher received power
        better = received_power_arr > best_received_power
        best_received_power = np.where(better, received_power_arr, best_received_power)
        best_sat_idx = np.where(better, s_idx, best_sat_idx)
        best_fspl = np.where(better, fspl_arr, best_fspl)
        best_pattern = np.where(better, pattern_arr, best_pattern)
        best_distance = np.where(better, slant_km, best_distance)
        best_off_axis = np.where(better, off_axis_arr, best_off_axis)
        best_elevation = np.where(better, elevation_arr, best_elevation)
        best_azimuth = np.where(better, azimuth_arr, best_azimuth)
        best_doppler = np.where(better, doppler_arr, best_doppler)

        # Progress update
        if progress_callback:
            progress_callback(50 + int(45 * (s_idx + 1) / n_sats))

    # 6. Compute atmospheric losses if enabled (using best satellite's elevation)
    atm_total_arr = np.zeros(n_points, dtype=np.float64)
    atm_rain_arr = np.zeros(n_points, dtype=np.float64)
    atm_gas_arr = np.zeros(n_points, dtype=np.float64)
    atm_cloud_arr = np.zeros(n_points, dtype=np.float64)
    atm_scint_arr = np.zeros(n_points, dtype=np.float64)

    if atmospheric_mode == "enable":
        if progress_callback:
            progress_callback(96)
        try:
            from engine_client import radio_atmospheric_attenuation

            print("[Atmospheric] Computing ITU-R P.618 atmospheric losses via radio engine...")

            # Derive antenna diameter from RF params (inlined — pure math, no import needed)
            _c = 3.0e8
            _wl = _c / freq_hz
            if antenna_model.lower() == "bessel":
                antenna_diameter_m = 2.0 * aperture_radius_wl * _wl
            else:
                antenna_diameter_m = 70.0 * _wl / max(0.1, beamwidth_deg)

            # Build valid mask (ITU-R P.618 requires elevation >= 5 deg)
            valid_mask = (best_elevation >= 5.0) & (best_elevation > -900)
            n_valid = int(np.sum(valid_mask))
            print(f"[Atmospheric] {n_valid} grid points with valid elevation (>= 5 deg)")

            if n_valid > 0:
                atm_result = radio_atmospheric_attenuation(
                    lat_arr=lat_arr[valid_mask],
                    lon_arr=lon_arr[valid_mask],
                    elevation_arr=best_elevation[valid_mask],
                    freq_hz=freq_hz,
                    availability_percent=availability_percent,
                    antenna_diameter_m=antenna_diameter_m,
                )

                if atm_result is not None:
                    atm_total_arr[valid_mask] = np.asarray(atm_result['total_db'], dtype=np.float64)
                    atm_rain_arr[valid_mask]  = np.asarray(atm_result['rain_db'],  dtype=np.float64)
                    atm_gas_arr[valid_mask]   = np.asarray(atm_result['gas_db'],   dtype=np.float64)
                    atm_cloud_arr[valid_mask] = np.asarray(atm_result['cloud_db'], dtype=np.float64)
                    atm_scint_arr[valid_mask] = np.asarray(atm_result['scint_db'], dtype=np.float64)
                else:
                    print("[Atmospheric] WARNING: radio engine unavailable, skipping atmospheric losses")

            print(f"[Atmospheric] Complete ({n_valid} points processed)")
            if progress_callback:
                progress_callback(98)

            # Subtract atmospheric loss from received power (before dBW to dBm conversion)
            best_received_power = best_received_power - atm_total_arr
        except Exception as e:
            print(f"[Atmospheric] ERROR: {e}, skipping atmospheric losses")

    # 7. Build output list with per-point satellite info
    # Convert received power from dBW to dBm
    best_received_power_dbm = best_received_power + 30.0

    # Replace -inf with sentinel values for JSON compatibility
    # (-inf is not valid JSON)
    best_received_power_dbm = np.where(np.isinf(best_received_power_dbm), -999.0, best_received_power_dbm)
    best_fspl = np.where(np.isinf(best_fspl), 0.0, best_fspl)
    best_pattern = np.where(np.isinf(best_pattern), 0.0, best_pattern)
    best_distance = np.where(np.isinf(best_distance), -1.0, best_distance)
    best_off_axis = np.where(np.isinf(best_off_axis), -999.0, best_off_axis)
    best_elevation = np.where(np.isinf(best_elevation), -999.0, best_elevation)
    best_azimuth = np.where(np.isinf(best_azimuth), -999.0, best_azimuth)
    best_doppler = np.where(np.isinf(best_doppler), 0.0, best_doppler)

    points = []
    for i in range(n_points):
        s_idx = best_sat_idx[i]
        if s_idx >= 0:
            sat = satellites[s_idx]
            sat_id = sat.get("name") or sat.get("id") or str(sat.get("norad_id", s_idx))
            sat_lat = sat.get("lat", 0.0)
            sat_lon = sat.get("lon", 0.0)
            sat_alt = sat.get("alt_km", 0.0)
        else:
            # No satellite visible for this point
            sat_id = "NO_VISIBLE_SAT"
            sat_lat, sat_lon, sat_alt = -999.0, -999.0, -1.0

        points.append({
            "lat": float(lat_arr[i]),
            "lon": float(lon_arr[i]),
            "sat_id": sat_id,
            "sat_lat": float(sat_lat),
            "sat_lon": float(sat_lon),
            "sat_alt": float(sat_alt),
            "fspl": float(best_fspl[i]),
            "pattern_db": float(best_pattern[i]),
            "rx": float(best_received_power_dbm[i]),
            "clutter": float(clutter_arr[i]),
            "distance_km": float(best_distance[i]),
            "off_axis_deg": float(best_off_axis[i]),
            "elevation_deg": float(best_elevation[i]),
            "azimuth_deg": float(best_azimuth[i]),
            "doppler_hz": float(best_doppler[i]),
            "atm_total_db": float(atm_total_arr[i]),
            "atm_rain_db": float(atm_rain_arr[i]),
            "atm_gas_db": float(atm_gas_arr[i]),
            "atm_cloud_db": float(atm_cloud_arr[i]),
            "atm_scint_db": float(atm_scint_arr[i]),
            "additional_losses_db": float(additional_losses_db),
            "polarization_loss_db": float(polarization_loss_db),
        })

    if progress_callback:
        progress_callback(100)

    return points, bounds
