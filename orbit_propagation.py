#!/usr/bin/env python3
"""
orbit_propagation.py

TLE generation, coordinate transformations, and constellation building.

Functions:
- checksum(), format_tle() - Generate synthetic TLE lines
- teme_to_ecef(), teme_vel_to_ecef(), ecef_to_geodetic() - Coordinate transforms
- build_synthetic_constellation() - Build Walker constellation from orbital parameters
- build_live_constellation() - Build constellation from live N2YO TLEs
"""

from __future__ import annotations

import csv
import datetime as _dt
import math
from pathlib import Path
from typing import Callable

# SGP4 for orbit propagation (optional)
try:
    from sgp4.api import WGS72, Satrec, jday
    from sgp4.propagation import gstime

    HAS_SGP4 = True
except ImportError:
    HAS_SGP4 = False

# TLE providers for live satellite tracking (optional)
try:
    import n2yo_api
    from n2yo_api import RateLimitError

    HAS_N2YO = True
except ImportError:
    HAS_N2YO = False

try:
    import celestrak_api

    HAS_CELESTRAK = True
except ImportError:
    HAS_CELESTRAK = False

# =============================================================================
# TLE Generation
# =============================================================================


def checksum(line: str) -> str:
    """Calculate TLE line checksum."""
    total = 0
    for c in line:
        if c.isdigit():
            total += int(c)
        elif c == "-":
            total += 1
    return str(total % 10)


def format_tle(
    satnum: int,
    epoch: _dt.datetime,
    inc_deg: float,
    raan_deg: float,
    mean_anom_deg: float,
    mean_motion_rev_per_day: float,
) -> tuple[str, str]:
    """
    Generate synthetic TLE lines for a satellite.

    Args:
        satnum: Satellite catalog number
        epoch: TLE epoch datetime
        inc_deg: Inclination in degrees
        raan_deg: Right ascension of ascending node in degrees
        mean_anom_deg: Mean anomaly in degrees
        mean_motion_rev_per_day: Mean motion in revolutions per day

    Returns:
        Tuple of (line1, line2) TLE strings
    """
    epoch = epoch.replace(tzinfo=_dt.timezone.utc)
    year = epoch.year % 100
    day_of_year = (epoch - _dt.datetime(epoch.year, 1, 1, tzinfo=_dt.timezone.utc)).total_seconds() / 86400.0 + 1
    epoch_field = f"{year:02d}{day_of_year:012.8f}"
    satnum_str = f"{satnum:05d}"
    line1_core = f"1 {satnum_str}U 24001A   {epoch_field}  .00000000  00000-0  00000-0 0  999"
    line1 = line1_core + checksum(line1_core)

    ecc_str = "0000000"
    argp = 0.0
    mean_motion = mean_motion_rev_per_day
    rev_num = 0
    line2_core = f"2 {satnum_str} {inc_deg:8.4f} {raan_deg:8.4f} {ecc_str} {argp:8.4f} {mean_anom_deg:8.4f} {mean_motion:11.8f} {rev_num:05d}"
    line2 = line2_core + checksum(line2_core)
    return line1, line2


# =============================================================================
# Coordinate Transformations
# =============================================================================


def latlon_to_ecef(lat_deg: float, lon_deg: float, alt_km: float = 0.0) -> tuple[float, float, float]:
    """Convert lat/lon/altitude to ECEF Cartesian coordinates (km), spherical Earth."""
    R = 6371.0 + alt_km
    lat_rad = math.radians(lat_deg)
    lon_rad = math.radians(lon_deg)
    x = R * math.cos(lat_rad) * math.cos(lon_rad)
    y = R * math.cos(lat_rad) * math.sin(lon_rad)
    z = R * math.sin(lat_rad)
    return x, y, z


def compute_elevation(
    obs_lat: float, obs_lon: float, sat_lat: float, sat_lon: float,
    sat_alt_km: float, obs_alt_km: float = 0.0,
) -> float:
    """Compute elevation angle in degrees from observer to satellite nadir."""
    obs_lat_rad = math.radians(obs_lat)
    obs_lon_rad = math.radians(obs_lon)
    sat_lat_rad = math.radians(sat_lat)
    sat_lon_rad = math.radians(sat_lon)
    dlon = sat_lon_rad - obs_lon_rad
    d_sigma = math.acos(max(-1.0, min(1.0,
        math.sin(obs_lat_rad) * math.sin(sat_lat_rad)
        + math.cos(obs_lat_rad) * math.cos(sat_lat_rad) * math.cos(dlon),
    )))
    R = 6371.0
    R_obs = R + obs_alt_km
    Rs = R + sat_alt_km
    slant_km = math.sqrt(Rs**2 + R_obs**2 - 2 * Rs * R_obs * math.cos(d_sigma))
    try:
        return math.degrees(math.asin((Rs * math.cos(d_sigma) - R_obs) / slant_km))
    except Exception:
        return 0.0


def teme_to_ecef(x: float, y: float, z: float, jd: float) -> tuple[float, float, float]:
    """
    Convert TEME (True Equator Mean Equinox) coordinates to ECEF.

    Args:
        x, y, z: TEME position in kilometers
        jd: Julian date

    Returns:
        Tuple of (x, y, z) ECEF coordinates in kilometers
    """
    if not HAS_SGP4:
        raise RuntimeError("SGP4 module required for coordinate transforms")
    theta = gstime(jd)
    cos_t = math.cos(theta)
    sin_t = math.sin(theta)
    xe = cos_t * x + sin_t * y
    ye = -sin_t * x + cos_t * y
    ze = z
    return xe, ye, ze


def teme_vel_to_ecef(vx: float, vy: float, vz: float, jd: float) -> tuple[float, float, float]:
    """
    Convert TEME velocity to ECEF velocity.

    Args:
        vx, vy, vz: TEME velocity in km/s
        jd: Julian date

    Returns:
        Tuple of (vx, vy, vz) ECEF velocity in km/s
    """
    if not HAS_SGP4:
        raise RuntimeError("SGP4 module required for coordinate transforms")
    theta = gstime(jd)
    cos_t = math.cos(theta)
    sin_t = math.sin(theta)
    vxe = cos_t * vx + sin_t * vy
    vye = -sin_t * vx + cos_t * vy
    vze = vz
    return vxe, vye, vze


def ecef_to_geodetic(x: float, y: float, z: float) -> tuple[float, float, float]:
    """
    Convert ECEF coordinates to geodetic (lat, lon, alt).

    Uses WGS84 reference ellipsoid.

    Args:
        x, y, z: ECEF position in meters

    Returns:
        Tuple of (latitude_deg, longitude_deg, altitude_m)
    """
    a = 6378137.0  # WGS84 semi-major axis
    e2 = 6.69437999014e-3
    b = a * math.sqrt(1 - e2)
    ep2 = (a * a - b * b) / (b * b)
    p = math.sqrt(x * x + y * y)
    if p == 0:
        lon = 0.0
    else:
        lon = math.atan2(y, x)
    theta = math.atan2(z * a, p * b)
    st = math.sin(theta)
    ct = math.cos(theta)
    lat = math.atan2(z + ep2 * b * st * st * st, p - e2 * a * ct * ct * ct)
    sin_lat = math.sin(lat)
    n = a / math.sqrt(1 - e2 * sin_lat * sin_lat)
    alt = p / math.cos(lat) - n
    return math.degrees(lat), math.degrees(lon), alt


# =============================================================================
# Constellation Building
# =============================================================================


def build_synthetic_constellation(
    planes: int,
    sats_per_plane: int,
    alt_km: float,
    inc_deg: float,
    raan_spacing_deg: float,
    phase_spacing_deg: float,
    duration_h: float,
    step_s: float,
    start_dt: _dt.datetime,
    constellation_pattern: str = "delta",
) -> tuple[float, str, list[dict], list[dict], list[dict]]:
    """
    Build a synthetic Walker constellation with SGP4 propagation.

    Args:
        planes: Number of orbital planes (1-10)
        sats_per_plane: Satellites per plane
        alt_km: Orbital altitude in kilometers
        inc_deg: Inclination in degrees
        raan_spacing_deg: RAAN spacing between planes (0 = auto-distribute)
        phase_spacing_deg: Phase offset between planes
        duration_h: Simulation duration in hours
        constellation_pattern: Pattern type - "delta" (evenly distributed) or "star" (all RAAN=0)
        step_s: Time step in seconds
        start_dt: Simulation start datetime

    Returns:
        Tuple of:
        - period: Orbital period in seconds
        - start_iso: Start time ISO string
        - sat_payload: List of satellite data dicts with positions
        - plane_meta: List of plane metadata dicts
        - ring_series: List of orbital ring visualization data
    """
    if not HAS_SGP4:
        return 0.0, "", [], [], []

    mu = 3.986004418e14  # m^3/s^2
    earth_radius_km = 6378.137
    a_km = earth_radius_km + alt_km
    period = 2 * math.pi * math.sqrt((a_km * 1000) ** 3 / mu)
    mean_motion_rev_per_day = 86400.0 / period

    planes = max(1, min(10, int(planes)))
    sats_per_plane = max(1, int(sats_per_plane))
    if constellation_pattern == "star":
        # Walker Star: RAAN distributed across 180 degrees (per MATLAB definition)
        spacing_deg = raan_spacing_deg if raan_spacing_deg > 0 else (180.0 / planes)
    else:
        # Walker Delta: RAAN distributed across 360 degrees
        spacing_deg = raan_spacing_deg if raan_spacing_deg > 0 else (360.0 / planes)
    base_raans = [spacing_deg * i for i in range(planes)]
    phase_spacing_rad = math.radians(phase_spacing_deg)

    duration_s = max(1.0, duration_h * 3600.0)
    step_s = max(1.0, step_s)
    total_steps = int(math.ceil(duration_s / step_s))
    start = start_dt.replace(microsecond=0, tzinfo=_dt.timezone.utc)

    sat_payload = []
    plane_meta = [{"base_raan_deg": r} for r in base_raans]
    ring_series: list[dict] = []
    ring_max_slices = 120
    time_slices = total_steps + 1
    ring_stride = max(1, math.ceil(time_slices / max(1, ring_max_slices)))

    for p_idx, base_raan in enumerate(base_raans):
        ring_slices: list[dict] = []
        for s_idx in range(sats_per_plane):
            satnum = p_idx * sats_per_plane + s_idx + 1
            mean_anom_deg = math.degrees(s_idx * (2 * math.pi / sats_per_plane) + p_idx * phase_spacing_rad) % 360.0
            line1, line2 = format_tle(satnum, start, inc_deg, base_raan, mean_anom_deg, mean_motion_rev_per_day)
            sat = Satrec.twoline2rv(line1, line2, WGS72)
            positions_flat: list = []

            for i in range(total_steps + 1):
                dt = start + _dt.timedelta(seconds=step_s * i)
                jd, fr = jday(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second + dt.microsecond * 1e-6)
                e, r_teme, v_teme = sat.sgp4(jd, fr)
                if e != 0:
                    continue
                xe, ye, ze = teme_to_ecef(r_teme[0], r_teme[1], r_teme[2], jd + fr)
                vxe, vye, vze = teme_vel_to_ecef(v_teme[0], v_teme[1], v_teme[2], jd + fr)
                iso = dt.isoformat().replace("+00:00", "Z")
                positions_flat.extend(
                    [iso, xe * 1000.0, ye * 1000.0, ze * 1000.0, vxe * 1000.0, vye * 1000.0, vze * 1000.0]
                )

                # Ring calculation for first satellite in plane
                if s_idx == 0:
                    rx, ry, rz = r_teme
                    vx, vy, vz = v_teme
                    hx = ry * vz - rz * vy
                    hy = rz * vx - rx * vz
                    hz = rx * vy - ry * vx
                    h_norm = math.sqrt(hx * hx + hy * hy + hz * hz) + 1e-12
                    nx, ny, nz = hx / h_norm, hy / h_norm, hz / h_norm
                    r_norm = math.sqrt(rx * rx + ry * ry + rz * rz) + 1e-12
                    ux, uy, uz = rx / r_norm, ry / r_norm, rz / r_norm
                    wx = ny * uz - nz * uy
                    wy = nz * ux - nx * uz
                    wz = nx * uy - ny * ux
                    w_norm = math.sqrt(wx * wx + wy * wy + wz * wz) + 1e-12
                    wx, wy, wz = wx / w_norm, wy / w_norm, wz / w_norm

                    if (i % ring_stride) == 0 or i == total_steps:
                        radius_m = (earth_radius_km + alt_km) * 1000.0
                        steps_ring = 120
                        pts_ecef: list[list[float]] = []
                        for k in range(steps_ring + 1):
                            theta = 2.0 * math.pi * (k / steps_ring)
                            xt = radius_m * (math.cos(theta) * ux + math.sin(theta) * wx)
                            yt = radius_m * (math.cos(theta) * uy + math.sin(theta) * wy)
                            zt = radius_m * (math.cos(theta) * uz + math.sin(theta) * wz)
                            xe_r, ye_r, ze_r = teme_to_ecef(xt / 1000.0, yt / 1000.0, zt / 1000.0, jd + fr)
                            pts_ecef.append([xe_r * 1000.0, ye_r * 1000.0, ze_r * 1000.0])
                        ring_slices.append({"t": iso, "positions": pts_ecef})

            sat_payload.append(
                {"id": f"PL-{p_idx + 1}-SAT-{s_idx + 1}", "base_raan_deg": base_raan, "positions": positions_flat}
            )
        ring_series.append({"base_raan_deg": base_raan, "slices": ring_slices})

    return period, start.isoformat().replace("+00:00", "Z"), sat_payload, plane_meta, ring_series


def build_live_constellation(
    category_id: int,
    max_sats: int,
    duration_h: float,
    step_s: float,
    start_dt: _dt.datetime,
    progress_callback: Callable[[str], None] | None = None,
    tle_source: str = "celestrak",
) -> tuple[float, str, list[dict], list[dict], list[dict]]:
    """
    Build constellation data from live TLEs (Celestrak or N2YO).

    Args:
        category_id: Category ID (52=Starlink, 53=OneWeb, etc.)
        max_sats: Maximum number of satellites to fetch
        duration_h: Simulation duration in hours
        step_s: Time step in seconds
        start_dt: Simulation start time
        progress_callback: Optional callback for progress updates
        tle_source: TLE data source ("celestrak" or "n2yo")

    Returns:
        Same format as build_synthetic_constellation():
        (avg_period, start_iso, sat_payload, plane_meta, ring_series)

    Raises:
        RuntimeError: If required modules not available, or API errors
    """
    if not HAS_SGP4:
        raise RuntimeError("SGP4 module not available")

    # Select TLE provider based on source
    if tle_source == "celestrak":
        if not HAS_CELESTRAK:
            raise RuntimeError("Celestrak API module not available")
        provider = celestrak_api
        provider_name = "Celestrak"
    else:
        if not HAS_N2YO:
            raise RuntimeError("N2YO API module not available")
        provider = n2yo_api
        provider_name = "N2YO"

    # Fetch TLEs from selected provider
    print(f"Fetching TLEs from {provider_name} for category {category_id} (max {max_sats})...", end="", flush=True)
    try:
        tles = provider.get_constellation_tles(category_id, limit=max_sats, progress_callback=progress_callback)
    except RateLimitError as e:
        raise RuntimeError(f"N2YO API rate limit: {e.message}. Try again in a few minutes or reduce satellite count.")
    except Exception as e:
        raise RuntimeError(f"{provider_name} API error: {e}")

    if not tles:
        raise RuntimeError(f"No TLEs found for category {category_id}")

    print(f" Fetched {len(tles)} TLEs, propagating orbits...")

    # Prepare time parameters
    duration_s = max(1.0, duration_h * 3600.0)
    step_s = max(1.0, step_s)
    total_steps = int(math.ceil(duration_s / step_s))
    start = start_dt.replace(microsecond=0, tzinfo=_dt.timezone.utc)
    start_iso = start.isoformat().replace("+00:00", "Z")

    sat_payload = []
    total_period = 0.0
    successful_count = 0

    for tle_info in tles:
        norad_id = tle_info["norad_id"]
        satname = tle_info["satname"]
        line1 = tle_info["line1"]
        line2 = tle_info["line2"]

        try:
            sat = Satrec.twoline2rv(line1, line2, WGS72)
        except Exception as e:
            print(f"Warning: Failed to parse TLE for {satname}: {e}")
            continue

        # Calculate orbital period from mean motion
        if sat.no_kozai > 0:
            rev_per_day = sat.no_kozai * 60.0 * 24.0 / (2.0 * math.pi)
            period_s = 86400.0 / rev_per_day
            total_period += period_s

        # Propagate positions
        positions_flat: list = []
        propagation_errors = 0

        for i in range(total_steps + 1):
            dt = start + _dt.timedelta(seconds=step_s * i)
            jd, fr = jday(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second + dt.microsecond * 1e-6)

            e, r_teme, v_teme = sat.sgp4(jd, fr)

            if e != 0:
                propagation_errors += 1
                continue

            xe, ye, ze = teme_to_ecef(r_teme[0], r_teme[1], r_teme[2], jd + fr)
            vxe, vye, vze = teme_vel_to_ecef(v_teme[0], v_teme[1], v_teme[2], jd + fr)

            iso = dt.isoformat().replace("+00:00", "Z")
            positions_flat.extend(
                [iso, xe * 1000.0, ye * 1000.0, ze * 1000.0, vxe * 1000.0, vye * 1000.0, vze * 1000.0]
            )

        if propagation_errors > total_steps * 0.5:
            continue

        if positions_flat:
            sat_payload.append(
                {
                    "id": satname,
                    "norad_id": norad_id,
                    "positions": positions_flat,
                }
            )
            successful_count += 1

    if not sat_payload:
        raise RuntimeError("No satellites could be propagated successfully")

    avg_period = total_period / successful_count if successful_count > 0 else 5400.0
    print(f"Successfully propagated {successful_count} satellites")

    # No plane structure for live satellites
    plane_meta: list[dict] = []
    ring_series: list[dict] = []

    return avg_period, start_iso, sat_payload, plane_meta, ring_series


# =============================================================================
# GEO/IGSO Constellation Building
# =============================================================================

# GEO orbital constants (duplicated from config.py to avoid circular import)
_GEO_ALTITUDE_KM = 35786.0
_GEO_MEAN_MOTION = 1.0027379093  # Sidereal day in rev/day


def build_geo_constellation(
    satellites: list[dict],
    duration_h: float,
    step_s: float,
    start_dt: _dt.datetime,
) -> tuple[float, str, list[dict], list[dict], list[dict]]:
    """
    Build a GEO/IGSO constellation from longitude slot definitions.

    GEO satellites are at fixed longitude positions at 35,786 km altitude.
    IGSO satellites have the same altitude but non-zero inclination, causing
    them to trace a figure-8 pattern over their ground track.

    Args:
        satellites: List of satellite definitions, each with:
            - lon: Longitude slot in degrees (-180 to 180)
            - inc: Inclination in degrees (0 for true GEO, >0 for IGSO)
            - name: Satellite name/identifier
        duration_h: Simulation duration in hours
        step_s: Time step in seconds
        start_dt: Simulation start datetime

    Returns:
        Tuple of:
        - period: Orbital period in seconds (~86164s for sidereal day)
        - start_iso: Start time ISO string
        - sat_payload: List of satellite data dicts with positions
        - plane_meta: Empty list (GEO satellites don't have orbital planes)
        - ring_series: Empty list (GEO doesn't need orbital ring visualization)
    """
    if not HAS_SGP4:
        return 0.0, "", [], [], []

    if not satellites:
        return 0.0, "", [], [], []

    # GEO orbital period (sidereal day)
    period = 86164.0905  # seconds (23h 56m 4.0905s)

    duration_s = max(1.0, duration_h * 3600.0)
    step_s = max(1.0, step_s)
    total_steps = int(math.ceil(duration_s / step_s))
    start = start_dt.replace(microsecond=0, tzinfo=_dt.timezone.utc)
    start_iso = start.isoformat().replace("+00:00", "Z")

    sat_payload = []

    for idx, sat_def in enumerate(satellites):
        lon_deg = float(sat_def.get("lon", 0.0))
        inc_deg = float(sat_def.get("inc", 0.0))
        sat_name = sat_def.get("name", f"GEO-{idx + 1}")

        # Clamp inclination to valid IGSO range (0-15 degrees)
        inc_deg = max(0.0, min(15.0, inc_deg))

        # For GEO satellites, we need to calculate RAAN based on desired longitude
        # The subsatellite longitude = RAAN - GMST + mean_anomaly (for circular orbit)
        # So: RAAN = desired_longitude + GMST - mean_anomaly
        # For simplicity, we set mean_anomaly = 0, so RAAN = desired_longitude + GMST

        # Calculate GMST at epoch (in degrees)
        jd_epoch, fr_epoch = jday(
            start.year, start.month, start.day, start.hour, start.minute, start.second + start.microsecond * 1e-6
        )
        gmst_rad = gstime(jd_epoch + fr_epoch)
        gmst_deg = math.degrees(gmst_rad)

        # RAAN = longitude + GMST (to place satellite at desired longitude)
        raan_deg = (lon_deg + gmst_deg) % 360.0

        # Mean anomaly starts at 0 for GEO
        mean_anom_deg = 0.0

        satnum = 90000 + idx  # Use 90000+ range for synthetic GEO

        line1, line2 = format_tle(
            satnum=satnum,
            epoch=start,
            inc_deg=inc_deg,
            raan_deg=raan_deg,
            mean_anom_deg=mean_anom_deg,
            mean_motion_rev_per_day=_GEO_MEAN_MOTION,
        )

        try:
            sat = Satrec.twoline2rv(line1, line2, WGS72)
        except Exception as e:
            print(f"Warning: Failed to create GEO satellite {sat_name}: {e}")
            continue

        positions_flat: list = []

        for i in range(total_steps + 1):
            dt = start + _dt.timedelta(seconds=step_s * i)
            jd, fr = jday(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second + dt.microsecond * 1e-6)

            e, r_teme, v_teme = sat.sgp4(jd, fr)

            if e != 0:
                continue

            xe, ye, ze = teme_to_ecef(r_teme[0], r_teme[1], r_teme[2], jd + fr)
            vxe, vye, vze = teme_vel_to_ecef(v_teme[0], v_teme[1], v_teme[2], jd + fr)

            iso = dt.isoformat().replace("+00:00", "Z")
            positions_flat.extend(
                [iso, xe * 1000.0, ye * 1000.0, ze * 1000.0, vxe * 1000.0, vye * 1000.0, vze * 1000.0]
            )

        if positions_flat:
            sat_payload.append(
                {
                    "id": sat_name,
                    "lon_slot": lon_deg,
                    "inclination": inc_deg,
                    "positions": positions_flat,
                }
            )

    # GEO satellites don't have plane structure or orbital rings
    plane_meta: list[dict] = []
    ring_series: list[dict] = []

    return period, start_iso, sat_payload, plane_meta, ring_series


# =============================================================================
# Coverage Constellation (Walker, for CLI coverage mode)
# =============================================================================


def build_coverage_constellation(
    planes: int,
    sats_per_plane: int,
    alt_km: float,
    inc_deg: float,
    raan_spacing_deg: float,
    phase_offset_deg: float,
    progress=None,
    epoch: _dt.datetime | None = None,
    constellation_pattern: str = "delta",
) -> tuple[list[dict], _dt.datetime]:
    """Build a Walker constellation with Satrec objects for coverage grid computation."""
    def log(msg: str) -> None:
        if progress:
            progress(msg)

    if not HAS_SGP4:
        return [], _dt.datetime.now(_dt.timezone.utc)

    if epoch is None:
        epoch = _dt.datetime.now(_dt.timezone.utc)

    mu = 3.986004418e14
    earth_radius_km = 6378.137
    a_km = earth_radius_km + alt_km
    period_s = 2 * math.pi * math.sqrt((a_km * 1000) ** 3 / mu)
    mean_motion = 86400.0 / period_s

    if constellation_pattern == "star":
        raan_spacing = raan_spacing_deg if raan_spacing_deg > 0 else (180.0 / max(1, planes))
    else:
        raan_spacing = raan_spacing_deg if raan_spacing_deg > 0 else (360.0 / max(1, planes))

    satellites = []
    for p_idx in range(planes):
        base_raan = raan_spacing * p_idx
        for s_idx in range(sats_per_plane):
            satnum = p_idx * sats_per_plane + s_idx + 1
            mean_anom = (s_idx * 360.0 / sats_per_plane + p_idx * phase_offset_deg) % 360.0
            line1, line2 = format_tle(satnum, epoch, inc_deg, base_raan, mean_anom, mean_motion)
            satrec = Satrec.twoline2rv(line1, line2, WGS72)
            satellites.append({
                "id": f"PL-{p_idx + 1}-SAT-{s_idx + 1}",
                "satnum": satnum,
                "satrec": satrec,
                "base_raan_deg": base_raan,
            })

    log(f"Created {len(satellites)} satellites ({planes} planes x {sats_per_plane} sats)")
    log(f"Altitude: {alt_km} km, Inclination: {inc_deg}°, Period: {period_s / 60:.1f} min")
    return satellites, epoch

