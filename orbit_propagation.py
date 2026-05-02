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




