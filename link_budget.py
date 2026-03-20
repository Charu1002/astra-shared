#!/usr/bin/env python3
"""Shared link budget helpers for received power/FSPL calculations."""

from __future__ import annotations

import math

from scipy.special import j1  # Bessel function of first kind, order 1


def fspl_db(distance_m: float, freq_hz: float) -> float:
    """Free-space path loss (dB) using meters and Hz."""
    if distance_m <= 0 or freq_hz <= 0:
        return 0.0
    return 20.0 * math.log10(distance_m) + 20.0 * math.log10(freq_hz) - 147.55


def received_power_dbw(
    distance_m: float, freq_hz: float, tx_dbw: float, tx_gain_dbi: float = 0.0, extra_losses_db: float = 0.0
) -> float:
    """
    Receive power (dBW) using FSPL and optional tx gain / extra losses.
    extra_losses_db can be used for clutter/atmospheric/etc.
    """
    fspl = fspl_db(distance_m, freq_hz)
    return tx_dbw + tx_gain_dbi - fspl - max(0.0, extra_losses_db)


def antenna_pattern_itu_s672_db(
    off_axis_deg: float,
    beamwidth_deg: float,
    max_gain_dbi: float = 30.0,
    ln_db: float = -20.0,
    ellipticity_ratio: float = 1.0,
) -> float:
    """
    ITU-R S.672-4 antenna pattern for FSS spacecraft antennas.

    Returns normalized pattern (0 dB at boresight, negative off-axis).

    Parameters:
    - off_axis_deg: angle away from boresight (deg)
    - beamwidth_deg: 3 dB beamwidth (full beamwidth, NOT half-beamwidth)
    - max_gain_dbi: maximum gain Gm in dBi (affects sidelobe calculations)
    - ln_db: near-in sidelobe level, must be -20 or -25 dB
    - ellipticity_ratio: z = major axis / minor axis (z >= 1, circular when z=1)

    Returns normalized pattern in dB (0 at boresight, negative off-axis).
    """
    psi = abs(off_axis_deg)
    psi_b = max(0.1, beamwidth_deg) / 2.0  # Half of 3 dB beamwidth
    z = max(1.0, ellipticity_ratio)
    gm = max_gain_dbi
    ln = ln_db
    lf = 0.0  # Far sidelobe level fixed at 0 dBi per ITU-R S.672

    # Lookup table for a, b, alpha based on LN
    # alpha = 2 for both cases, b = 6.32 for both cases
    alpha = 2.0
    b = 6.32

    # Compute 'a' based on LN
    log_z = math.log10(z) if z > 1 else 0.0
    if ln <= -25.0:
        a = 2.58 * math.sqrt(max(0.0, 1.0 - 0.8 * log_z))
    else:
        # Default to LN = -20 dB
        a = 2.58 * math.sqrt(max(0.0, 1.0 - log_z))

    # Derived parameters
    x_param = gm + ln + 25.0 * math.log10(b * psi_b) if (b * psi_b) > 0 else gm + ln
    y_param = b * psi_b * (10.0 ** (0.04 * (gm + ln - lf)))
    lb = max(0.0, 15.0 + ln + 0.25 * gm + 5.0 * log_z)

    # Compute absolute gain G(psi) based on region
    if psi <= a * psi_b:
        # Region 1: Main lobe rolloff (extended from 0)
        # G(psi) = Gm - 3*(psi/psi_b)^alpha
        g_abs = gm - 3.0 * ((psi / psi_b) ** alpha) if psi_b > 0 else gm
    elif psi <= 0.5 * b * psi_b:
        # Region 2a: Near sidelobe (sloped)
        # G(psi) = Gm + LN + 20*log10(z)
        g_abs = gm + ln + 20.0 * log_z
    elif psi <= b * psi_b:
        # Region 2b: Near sidelobe (flat)
        # G(psi) = Gm + LN
        g_abs = gm + ln
    elif psi <= y_param:
        # Region 3: Far sidelobe (decay)
        # G(psi) = X - 25*log10(psi)
        g_abs = x_param - 25.0 * math.log10(psi) if psi > 0 else x_param
    elif psi <= 90.0:
        # Region 4a: Far sidelobe (floor)
        # G(psi) = LF
        g_abs = lf
    else:
        # Region 4b: Back lobe (90 < psi <= 180)
        # G(psi) = LB
        g_abs = lb

    # Return normalized pattern: G(psi) - Gm
    # This gives 0 dB at boresight and negative values off-axis
    return g_abs - gm


def antenna_pattern_phased_array_db(
    psi_deg: float,
    phi_deg: float = 0.0,
    num_elements_x: int = 8,
    num_elements_y: int = 8,
    spacing_wl: float = 0.5,
    element_exponent: float = 1.3,
    max_gain_dbi: float = 30.0,
) -> float:
    """
    Uniform rectangular phased array antenna pattern (normalized to 0 dB at boresight).

    Computes the array factor for a planar array with uniform amplitude weights
    and a cosine element pattern for scan loss.

    Args:
        psi_deg: Off-boresight angle in degrees (0° = boresight/nadir)
        phi_deg: Azimuth angle in antenna frame in degrees (0° = along-track)
        num_elements_x: Number of elements in X (along-track) direction
        num_elements_y: Number of elements in Y (cross-track) direction
        spacing_wl: Element spacing in wavelengths (default 0.5 = half-wavelength)
        element_exponent: Cosine exponent for element pattern (default 1.3)
        max_gain_dbi: Maximum antenna gain in dBi (determines pattern floor)

    Returns:
        Normalized pattern in dB (0 at boresight, negative off-axis)
    """
    # Handle boresight case
    if abs(psi_deg) < 1e-6:
        return 0.0

    psi_rad = math.radians(psi_deg)
    phi_rad = math.radians(phi_deg)

    # Direction cosines (relative to boresight, no steering)
    sin_psi = math.sin(psi_rad)
    u = sin_psi * math.cos(phi_rad)  # Along-track direction cosine
    v = sin_psi * math.sin(phi_rad)  # Cross-track direction cosine

    # Element spacing in radians (k * d = 2 * pi * d/lambda)
    kd = 2.0 * math.pi * spacing_wl

    # Array factor phase terms
    psi_x = kd * u  # Phase progression in X
    psi_y = kd * v  # Phase progression in Y

    # Compute array factors using closed-form sinc-like formula
    # AF = sin(N * psi / 2) / (N * sin(psi / 2))
    def array_factor(n_elements: int, psi: float) -> float:
        """Compute normalized array factor for uniform linear array."""
        if n_elements <= 1:
            return 1.0
        half_psi = psi / 2.0
        # Handle small angles to avoid division by zero
        if abs(half_psi) < 1e-10:
            return 1.0
        numerator = math.sin(n_elements * half_psi)
        denominator = n_elements * math.sin(half_psi)
        if abs(denominator) < 1e-10:
            return 1.0
        return numerator / denominator

    af_x = array_factor(num_elements_x, psi_x)
    af_y = array_factor(num_elements_y, psi_y)

    # Combined array factor (separable for rectangular array)
    af_total = af_x * af_y

    # Array factor in dB (use dynamic floor)
    if abs(af_total) < 1e-10:
        af_db = -max_gain_dbi  # Deep null (dynamic floor)
    else:
        af_db = 20.0 * math.log10(abs(af_total))

    # Element pattern: cosine taper for scan loss (use dynamic floor)
    # G_element = cos(psi)^n
    cos_psi = math.cos(psi_rad)
    if cos_psi <= 0:
        # Behind the array (psi > 90 degrees)
        element_db = -max_gain_dbi
    else:
        element_db = element_exponent * 10.0 * math.log10(cos_psi)

    # Total pattern (array factor + element pattern)
    total_db = af_db + element_db

    # Floor at -max_gain_dbi (dynamic floor based on antenna gain)
    return max(-max_gain_dbi, total_db)


def antenna_pattern_db(
    off_axis_deg: float,
    beamwidth_deg: float,
    antenna_model: str = "gaussian",
    aperture_radius_m: float = 1.0,
    freq_hz: float = 12e9,
    max_gain_dbi: float = 30.0,
    ln_db: float = -20.0,
    ellipticity_ratio: float = 1.0,
    # Phased array parameters
    phi_deg: float = 0.0,
    num_elements_x: int = 8,
    num_elements_y: int = 8,
    spacing_wl: float = 0.5,
    element_exponent: float = 1.3,
) -> float:
    """
    Normalized antenna pattern (in dB) - 0 dB at boresight.

    Returns the relative antenna pattern, NOT including peak gain.
    At boresight (off_axis = 0): returns 0 dB
    Off-axis: returns negative values (e.g., -3 dB at half-power point)

    Parameters:
    - off_axis_deg: angle away from boresight (deg)
    - beamwidth_deg: 3 dB beamwidth (HPBW) - used for Gaussian model
    - antenna_model: "gaussian", "bessel", "itu_s672", or "phased_array"
    - aperture_radius_m: antenna aperture radius in meters - used for Bessel model
    - freq_hz: operating frequency in Hz - used for Bessel model
    - max_gain_dbi: maximum gain Gm in dBi - used for ITU-R S.672 model
    - ln_db: near-in sidelobe level (-20 or -25 dB) - used for ITU-R S.672 model
    - ellipticity_ratio: major/minor axis ratio (z >= 1) - used for ITU-R S.672 model
    - phi_deg: azimuth in antenna frame (deg) - used for phased_array model
    - num_elements_x: elements in X direction - used for phased_array model
    - num_elements_y: elements in Y direction - used for phased_array model
    - spacing_wl: element spacing in wavelengths - used for phased_array model
    - element_exponent: cosine exponent for element pattern - used for phased_array model

    Returns normalized pattern in dB (0 at boresight, negative off-axis).
    """
    theta = max(0.0, off_axis_deg)
    model = antenna_model.lower()

    if model == "itu_s672":
        return antenna_pattern_itu_s672_db(
            off_axis_deg=theta,
            beamwidth_deg=beamwidth_deg,
            max_gain_dbi=max_gain_dbi,
            ln_db=ln_db,
            ellipticity_ratio=ellipticity_ratio,
        )
    elif model == "bessel":
        # TR 38.811 Bessel pattern (already normalized to 0 dB at boresight)
        c = 3.0e8  # Speed of light (m/s)

        # Handle boresight case (theta = 0)
        if theta < 1e-6:
            return 0.0

        # Compute wave number and argument
        k = 2.0 * math.pi * freq_hz / c
        theta_rad = math.radians(theta)
        x = k * aperture_radius_m * math.sin(theta_rad)

        # Compute normalized gain using Bessel function
        if abs(x) < 1e-10:
            normalized_gain_linear = 1.0
        else:
            bessel_term = j1(x) / x
            normalized_gain_linear = 4.0 * (bessel_term**2)

        # Convert to dB (0 at boresight, negative off-axis)
        if normalized_gain_linear > 1e-10:
            pattern = 10.0 * math.log10(normalized_gain_linear)
        else:
            pattern = -max_gain_dbi  # Dynamic floor

        # Apply dynamic floor based on max antenna gain
        return max(-max_gain_dbi, pattern)
    elif model == "phased_array":
        return antenna_pattern_phased_array_db(
            psi_deg=theta,
            phi_deg=phi_deg,
            num_elements_x=num_elements_x,
            num_elements_y=num_elements_y,
            spacing_wl=spacing_wl,
            element_exponent=element_exponent,
            max_gain_dbi=max_gain_dbi,
        )
    else:
        # Gaussian model: rolloff from 0 dB at boresight
        bw = max(0.1, beamwidth_deg)
        rolloff = 12.0 * (theta / bw) ** 2
        return max(-max_gain_dbi, -rolloff)  # Dynamic floor based on max antenna gain


def _latlon_to_ecef(lat_deg: float, lon_deg: float, alt_km: float = 0.0) -> tuple[float, float, float]:
    """Convert geodetic to simple spherical ECEF (km)."""
    R = 6371.0 + alt_km
    lat_rad = math.radians(lat_deg)
    lon_rad = math.radians(lon_deg)
    x = R * math.cos(lat_rad) * math.cos(lon_rad)
    y = R * math.cos(lat_rad) * math.sin(lon_rad)
    z = R * math.sin(lat_rad)
    return x, y, z


def off_axis_deg(
    tx_lat_deg: float,
    tx_lon_deg: float,
    tx_alt_km: float,
    beam_center_lat_deg: float,
    beam_center_lon_deg: float,
    ground_lat_deg: float,
    ground_lon_deg: float,
    ground_alt_km: float = 0.0,
) -> float:
    """
    Angle (deg) between TX->beam-center and TX->ground vectors.
    Assumes TX boresight points to the beam center (e.g., nadir).

    Args:
        ground_alt_km: Ground station altitude in km (default 0 for sea level)
    """
    tx = _latlon_to_ecef(tx_lat_deg, tx_lon_deg, tx_alt_km)
    beam = _latlon_to_ecef(beam_center_lat_deg, beam_center_lon_deg, 0.0)
    tgt = _latlon_to_ecef(ground_lat_deg, ground_lon_deg, ground_alt_km)
    v_beam = (beam[0] - tx[0], beam[1] - tx[1], beam[2] - tx[2])
    v_tgt = (tgt[0] - tx[0], tgt[1] - tx[1], tgt[2] - tx[2])
    dot = v_beam[0] * v_tgt[0] + v_beam[1] * v_tgt[1] + v_beam[2] * v_tgt[2]
    mag_b = math.sqrt(v_beam[0] ** 2 + v_beam[1] ** 2 + v_beam[2] ** 2) + 1e-9
    mag_t = math.sqrt(v_tgt[0] ** 2 + v_tgt[1] ** 2 + v_tgt[2] ** 2) + 1e-9
    cos_ang = max(-1.0, min(1.0, dot / (mag_b * mag_t)))
    return math.degrees(math.acos(cos_ang))


def azimuth_deg(
    ground_lat_deg: float,
    ground_lon_deg: float,
    sat_lat_deg: float,
    sat_lon_deg: float,
    sat_alt_km: float,
    ground_alt_km: float = 0.0,
) -> float:
    """
    Azimuth angle (deg) from ground point to satellite.
    Measured clockwise from North: 0=N, 90=E, 180=S, 270=W.

    Uses ENU (East-North-Up) frame at the ground point.

    Args:
        ground_alt_km: Ground station altitude in km (default 0 for sea level)
    """
    # Ground point in ECEF
    gnd = _latlon_to_ecef(ground_lat_deg, ground_lon_deg, ground_alt_km)
    # Satellite in ECEF
    sat = _latlon_to_ecef(sat_lat_deg, sat_lon_deg, sat_alt_km)

    # Vector from ground to satellite
    dx = sat[0] - gnd[0]
    dy = sat[1] - gnd[1]
    dz = sat[2] - gnd[2]

    # ENU unit vectors at ground point
    lat_rad = math.radians(ground_lat_deg)
    lon_rad = math.radians(ground_lon_deg)
    sin_lat = math.sin(lat_rad)
    cos_lat = math.cos(lat_rad)
    sin_lon = math.sin(lon_rad)
    cos_lon = math.cos(lon_rad)

    # East: [-sin(lon), cos(lon), 0]
    east = -sin_lon * dx + cos_lon * dy
    # North: [-sin(lat)*cos(lon), -sin(lat)*sin(lon), cos(lat)]
    north = -sin_lat * cos_lon * dx - sin_lat * sin_lon * dy + cos_lat * dz

    # Azimuth: angle from North, clockwise positive
    az_rad = math.atan2(east, north)
    az_deg = math.degrees(az_rad)
    if az_deg < 0:
        az_deg += 360.0
    return az_deg


def antenna_frame_angles(
    sat_ecef: tuple[float, float, float],
    sat_vel_ecef: tuple[float, float, float],
    target_ecef: tuple[float, float, float],
) -> tuple[float, float]:
    """
    Compute target direction in the satellite's antenna reference frame (LVLH).

    For a nadir-pointing antenna, returns both the off-boresight angle (psi)
    and the azimuth angle (phi) in the antenna's local coordinate system.

    The LVLH (Local Vertical Local Horizontal) frame is defined as:
        +Z = nadir (toward Earth center)
        +X = along-track (velocity projected perpendicular to Z)
        +Y = cross-track (Z × X, completes right-hand system)

    Args:
        sat_ecef: Satellite position (x, y, z) in km (ECEF)
        sat_vel_ecef: Satellite velocity (vx, vy, vz) in km/s (ECEF)
        target_ecef: Target point position (x, y, z) in km (ECEF)

    Returns:
        (psi_deg, phi_deg) where:
        - psi_deg: Off-boresight angle in degrees (0° = nadir/boresight)
        - phi_deg: Azimuth in antenna frame in degrees (0° = along-track/+X,
                   90° = cross-track/+Y, measured counter-clockwise looking
                   from satellite toward Earth)
    """
    # Satellite position
    sx, sy, sz = sat_ecef
    sat_mag = math.sqrt(sx * sx + sy * sy + sz * sz)

    # Z-axis: nadir direction (toward Earth center)
    # Note: This is geocentric nadir (spherical Earth approximation)
    z_x = -sx / sat_mag
    z_y = -sy / sat_mag
    z_z = -sz / sat_mag

    # Velocity vector
    vx, vy, vz = sat_vel_ecef

    # Project velocity perpendicular to Z to get along-track direction
    # v_perp = v - (v · z) * z
    v_dot_z = vx * z_x + vy * z_y + vz * z_z
    x_x = vx - v_dot_z * z_x
    x_y = vy - v_dot_z * z_y
    x_z = vz - v_dot_z * z_z

    # Normalize X-axis
    x_mag = math.sqrt(x_x * x_x + x_y * x_y + x_z * x_z)
    if x_mag < 1e-10:
        # Zero velocity or velocity parallel to nadir (fixed/GEO satellites).
        # Use local North (NED convention): project geographic North pole onto
        # the local horizontal plane perpendicular to nadir.
        # North pole in ECEF: (0, 0, 1). Project perpendicular to Z (nadir).
        north_dot_z = z_z  # (0,0,1) · (z_x, z_y, z_z)
        x_x = -north_dot_z * z_x
        x_y = -north_dot_z * z_y
        x_z = 1.0 - north_dot_z * z_z
        x_mag = math.sqrt(x_x * x_x + x_y * x_y + x_z * x_z)
        if x_mag < 1e-10:
            # Satellite directly over North/South pole — local North undefined.
            # Fall back to ECEF +X direction.
            x_x, x_y, x_z = 1.0, 0.0, 0.0
            x_mag = 1.0
    x_x /= x_mag
    x_y /= x_mag
    x_z /= x_mag

    # Y-axis: cross-track (Z × X)
    y_x = z_y * x_z - z_z * x_y
    y_y = z_z * x_x - z_x * x_z
    y_z = z_x * x_y - z_y * x_x

    # Vector from satellite to target
    tx, ty, tz = target_ecef
    dx = tx - sx
    dy = ty - sy
    dz = tz - sz

    # Normalize target direction
    d_mag = math.sqrt(dx * dx + dy * dy + dz * dz)
    if d_mag < 1e-10:
        # Target is at satellite position
        return 0.0, 0.0
    dx /= d_mag
    dy /= d_mag
    dz /= d_mag

    # Off-boresight angle: angle between target direction and +Z (nadir)
    cos_psi = dx * z_x + dy * z_y + dz * z_z
    cos_psi = max(-1.0, min(1.0, cos_psi))  # Clamp for numerical stability
    psi_deg = math.degrees(math.acos(cos_psi))

    # Azimuth in antenna frame: angle from +X axis in the X-Y plane
    # Project target onto the X-Y plane (perpendicular to boresight/Z)
    d_dot_x = dx * x_x + dy * x_y + dz * x_z
    d_dot_y = dx * y_x + dy * y_y + dz * y_z

    phi_rad = math.atan2(d_dot_y, d_dot_x)
    phi_deg = math.degrees(phi_rad)

    return psi_deg, phi_deg


def doppler_hz(
    sat_ecef: tuple[float, float, float],
    sat_vel: tuple[float, float, float],
    ground_ecef: tuple[float, float, float],
    freq_hz: float,
) -> float:
    """
    Calculate Doppler frequency shift from satellite velocity.

    Args:
        sat_ecef: Satellite ECEF position (x, y, z) in meters
        sat_vel: Satellite ECEF velocity (vx, vy, vz) in m/s
        ground_ecef: Ground point ECEF position (x, y, z) in meters
        freq_hz: Carrier frequency in Hz

    Returns:
        Doppler shift in Hz (positive = approaching, negative = receding)
    """
    c_light = 299792458.0  # Speed of light in m/s

    # Vector from ground to satellite
    dx = sat_ecef[0] - ground_ecef[0]
    dy = sat_ecef[1] - ground_ecef[1]
    dz = sat_ecef[2] - ground_ecef[2]

    rng = math.sqrt(dx * dx + dy * dy + dz * dz)
    if rng <= 0:
        return 0.0

    # Unit vector from ground to satellite
    ux, uy, uz = dx / rng, dy / rng, dz / rng

    # Radial velocity (negative = approaching)
    v_radial = -(sat_vel[0] * ux + sat_vel[1] * uy + sat_vel[2] * uz)

    return (v_radial / c_light) * freq_hz


def derive_antenna_diameter_m(
    freq_hz: float,
    beamwidth_deg: float,
    aperture_radius_wl: float,
    antenna_model: str,
) -> float:
    """
    Derive physical antenna diameter from existing RF parameters.

    For Bessel model: uses aperture_radius_wl (aperture radius in wavelengths)
    For Gaussian/ITU: approximates from beamwidth using D ≈ 70λ/θ

    Args:
        freq_hz: Operating frequency in Hz
        beamwidth_deg: 3 dB beamwidth in degrees
        aperture_radius_wl: Aperture radius in wavelengths (used for Bessel)
        antenna_model: "gaussian", "bessel", or "itu_s672"

    Returns:
        Estimated antenna diameter in meters
    """
    c = 3.0e8  # speed of light (m/s)
    wavelength = c / freq_hz

    if antenna_model.lower() == "bessel":
        # Aperture radius is in wavelengths, diameter = 2 * radius * wavelength
        return 2.0 * aperture_radius_wl * wavelength
    else:
        # Approximate: D ≈ 70 * lambda / beamwidth (in degrees)
        # This is a common approximation for parabolic antennas
        return 70.0 * wavelength / max(0.1, beamwidth_deg)


def atmospheric_attenuation_db(
    lat_deg: float,
    lon_deg: float,
    freq_hz: float,
    elevation_deg: float,
    availability_percent: float = 99.0,
    antenna_diameter_m: float = 1.0,
) -> dict:
    """
    Calculate atmospheric attenuation using ITU-R P.618.

    Computes total atmospheric loss including:
    - Rain attenuation (ITU-R P.618 + P.837/P.838/P.839)
    - Gaseous absorption (ITU-R P.676)
    - Cloud attenuation (ITU-R P.840)
    - Tropospheric scintillation (ITU-R P.618)

    Args:
        lat_deg: Ground station latitude (degrees)
        lon_deg: Ground station longitude (degrees)
        freq_hz: Frequency (Hz)
        elevation_deg: Elevation angle to satellite (degrees)
        availability_percent: Link availability target (e.g., 99.0 for 99%)
            - 99.0% → design for 1% worst conditions (moderate rain)
            - 99.9% → design for 0.1% worst conditions (heavy rain)
        antenna_diameter_m: Ground antenna diameter (m) for scintillation
            (derive using derive_antenna_diameter_m())

    Returns:
        dict with keys: total_db, rain_db, gas_db, cloud_db, scint_db
        All values are positive (losses to be subtracted from link budget)

    Note:
        - Returns 0 for all components if elevation < 5 deg (ITU limitation)
        - Location is used to look up local rainfall statistics from ITU climate maps
    """
    try:
        import itur
    except ImportError:
        # itur not installed - return zeros
        return {
            "total_db": 0.0,
            "rain_db": 0.0,
            "gas_db": 0.0,
            "cloud_db": 0.0,
            "scint_db": 0.0,
        }

    # ITU-R P.618 not valid below 5 deg elevation
    if elevation_deg < 5.0:
        return {
            "total_db": 0.0,
            "rain_db": 0.0,
            "gas_db": 0.0,
            "cloud_db": 0.0,
            "scint_db": 0.0,
        }

    # Convert units for itur library
    f = (freq_hz / 1e9) * itur.u.GHz
    D = antenna_diameter_m * itur.u.m
    # Convert availability to exceedance percentage (p = 100 - availability)
    p = 100.0 - availability_percent

    # Clamp p to valid range (0.001% to 50%)
    p = max(0.001, min(50.0, p))

    try:
        A_g, A_c, A_r, A_s, A_t = itur.atmospheric_attenuation_slant_path(
            lat_deg, lon_deg, f, elevation_deg, p, D, return_contributions=True
        )

        return {
            "total_db": float(A_t.value),
            "rain_db": float(A_r.value),
            "gas_db": float(A_g.value),
            "cloud_db": float(A_c.value),
            "scint_db": float(A_s.value),
        }
    except Exception:
        # Fallback if itur fails (e.g., location outside map data)
        return {
            "total_db": 0.0,
            "rain_db": 0.0,
            "gas_db": 0.0,
            "cloud_db": 0.0,
            "scint_db": 0.0,
        }


def atmospheric_attenuation_db_vectorized(
    lat_arr,
    lon_arr,
    freq_hz: float,
    elevation_arr,
    availability_percent: float = 99.0,
    antenna_diameter_m: float = 1.0,
) -> dict:
    """
    Vectorized ITU-R P.618 atmospheric attenuation calculation.

    Computes atmospheric losses for multiple grid points in a single call,
    which is significantly faster than calling the scalar version in a loop.

    Args:
        lat_arr: Array of ground station latitudes (degrees)
        lon_arr: Array of ground station longitudes (degrees)
        freq_hz: Frequency (Hz) - scalar
        elevation_arr: Array of elevation angles to satellite (degrees)
        availability_percent: Link availability target (e.g., 99.0 for 99%)
        antenna_diameter_m: Ground antenna diameter (m) for scintillation

    Returns:
        dict with numpy arrays: total_db, rain_db, gas_db, cloud_db, scint_db
        All values are positive (losses to be subtracted from link budget)

    Note:
        - All input arrays must have the same length
        - Points with elevation < 5 deg should be filtered before calling
        - The itur library handles vectorized inputs natively
    """
    import numpy as np

    try:
        import itur
    except ImportError:
        # itur not installed - return zeros
        n = len(lat_arr) if hasattr(lat_arr, "__len__") else 1
        zeros = np.zeros(n, dtype=np.float64)
        return {
            "total_db": zeros,
            "rain_db": zeros,
            "gas_db": zeros,
            "cloud_db": zeros,
            "scint_db": zeros,
        }

    # Handle empty arrays
    n = len(lat_arr) if hasattr(lat_arr, "__len__") else 1
    if n == 0:
        zeros = np.zeros(0, dtype=np.float64)
        return {
            "total_db": zeros,
            "rain_db": zeros,
            "gas_db": zeros,
            "cloud_db": zeros,
            "scint_db": zeros,
        }

    # Convert units for itur library
    f = (freq_hz / 1e9) * itur.u.GHz
    D = antenna_diameter_m * itur.u.m
    # Convert availability to exceedance percentage (p = 100 - availability)
    p = 100.0 - availability_percent
    # Clamp p to valid range (0.001% to 50%)
    p = max(0.001, min(50.0, p))

    try:
        # Single vectorized call to itur
        A_g, A_c, A_r, A_s, A_t = itur.atmospheric_attenuation_slant_path(
            lat_arr, lon_arr, f, elevation_arr, p, D, return_contributions=True
        )

        return {
            "total_db": np.asarray(A_t.value, dtype=np.float64),
            "rain_db": np.asarray(A_r.value, dtype=np.float64),
            "gas_db": np.asarray(A_g.value, dtype=np.float64),
            "cloud_db": np.asarray(A_c.value, dtype=np.float64),
            "scint_db": np.asarray(A_s.value, dtype=np.float64),
        }
    except Exception as e:
        # Fallback if itur fails
        print(f"[Atmospheric] Vectorized call failed: {e}, returning zeros")
        zeros = np.zeros(n, dtype=np.float64)
        return {
            "total_db": zeros,
            "rain_db": zeros,
            "gas_db": zeros,
            "cloud_db": zeros,
            "scint_db": zeros,
        }
