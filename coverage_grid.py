#!/usr/bin/env python3
"""
coverage_grid.py

Coverage grid computation and satellite selection for link budget analysis.

Functions for building coverage grids, computing elevation angles,
selecting optimal satellites, and calculating link budgets.
"""

from __future__ import annotations

import datetime as _dt
import math
from typing import Callable, Optional

from link_budget import fspl_db

# SGP4 for orbit propagation (optional)
try:
    from sgp4.api import WGS72, Satrec, jday

    HAS_SGP4 = True
except ImportError:
    HAS_SGP4 = False

# Import orbit propagation functions
try:
    from orbit_propagation import (
        ecef_to_geodetic,
        format_tle,
        teme_to_ecef,
    )

    HAS_ORBIT = True
except ImportError:
    HAS_ORBIT = False


# Type alias for progress callback
ProgressCallback = Optional[Callable[[str], None]]


# =============================================================================
# Coordinate Helpers
# =============================================================================


def latlon_to_ecef(lat_deg: float, lon_deg: float, alt_km: float = 0.0) -> tuple[float, float, float]:
    """
    Convert lat/lon/alt to ECEF coordinates (km).

    Args:
        lat_deg: Latitude in degrees
        lon_deg: Longitude in degrees
        alt_km: Altitude in kilometers

    Returns:
        Tuple of (x, y, z) ECEF coordinates in km
    """
    R = 6371.0 + alt_km
    lat_rad = math.radians(lat_deg)
    lon_rad = math.radians(lon_deg)
    x = R * math.cos(lat_rad) * math.cos(lon_rad)
    y = R * math.cos(lat_rad) * math.sin(lon_rad)
    z = R * math.sin(lat_rad)
    return x, y, z


def distance_3d(p1: tuple[float, float, float], p2: tuple[float, float, float]) -> float:
    """Calculate 3D Euclidean distance between two points."""
    return math.sqrt((p1[0] - p2[0]) ** 2 + (p1[1] - p2[1]) ** 2 + (p1[2] - p2[2]) ** 2)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Calculate great-circle distance between two points in km.

    Args:
        lat1, lon1: First point coordinates in degrees
        lat2, lon2: Second point coordinates in degrees

    Returns:
        Distance in kilometers
    """
    R = 6371.0
    lat1_rad, lat2_rad = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1_rad) * math.cos(lat2_rad) * math.sin(dlon / 2) ** 2
    return 2 * R * math.asin(math.sqrt(a))


def compute_elevation(
    obs_lat: float, obs_lon: float, sat_lat: float, sat_lon: float, sat_alt_km: float, obs_alt_km: float = 0.0
) -> float:
    """
    Compute elevation angle from observer to satellite.

    Args:
        obs_lat, obs_lon: Observer coordinates in degrees
        sat_lat, sat_lon: Satellite sub-point coordinates in degrees
        sat_alt_km: Satellite altitude in km
        obs_alt_km: Observer altitude in km (default 0 for sea level)

    Returns:
        Elevation angle in degrees
    """
    obs_lat_rad = math.radians(obs_lat)
    obs_lon_rad = math.radians(obs_lon)
    sat_lat_rad = math.radians(sat_lat)
    sat_lon_rad = math.radians(sat_lon)

    dlon = sat_lon_rad - obs_lon_rad
    d_sigma = math.acos(
        max(
            -1.0,
            min(
                1.0,
                math.sin(obs_lat_rad) * math.sin(sat_lat_rad)
                + math.cos(obs_lat_rad) * math.cos(sat_lat_rad) * math.cos(dlon),
            ),
        )
    )

    R = 6371.0
    R_obs = R + obs_alt_km  # Observer radius from Earth center
    Rs = R + sat_alt_km
    slant_km = math.sqrt(Rs**2 + R_obs**2 - 2 * Rs * R_obs * math.cos(d_sigma))

    try:
        el = math.degrees(math.asin((Rs * math.cos(d_sigma) - R_obs) / slant_km))
    except Exception:
        el = 0.0
    return el


# =============================================================================
# Constellation Building
# =============================================================================


def build_coverage_constellation(
    planes: int,
    sats_per_plane: int,
    alt_km: float,
    inc_deg: float,
    raan_spacing_deg: float,
    phase_offset_deg: float,
    progress: ProgressCallback = None,
    epoch: _dt.datetime | None = None,
    constellation_pattern: str = "delta",
) -> tuple[list[dict], _dt.datetime]:
    """
    Build constellation with Satrec objects for coverage mode.

    Args:
        planes: Number of orbital planes
        sats_per_plane: Satellites per plane
        alt_km: Orbital altitude in km
        inc_deg: Inclination in degrees
        raan_spacing_deg: RAAN spacing (0 = auto)
        phase_offset_deg: Phase offset between planes
        progress: Optional progress callback
        epoch: Optional fixed epoch (defaults to now UTC)
        constellation_pattern: "delta" (RAAN across 360°) or "star" (RAAN across 180°)

    Returns:
        Tuple of (satellites list, epoch datetime)
    """

    def log(msg: str) -> None:
        if progress:
            progress(msg)

    if not HAS_SGP4 or not HAS_ORBIT:
        return [], _dt.datetime.now(_dt.timezone.utc)

    if epoch is None:
        epoch = _dt.datetime.now(_dt.timezone.utc)

    # Calculate mean motion from altitude
    mu = 3.986004418e14
    earth_radius_km = 6378.137
    a_km = earth_radius_km + alt_km
    period_s = 2 * math.pi * math.sqrt((a_km * 1000) ** 3 / mu)
    mean_motion = 86400.0 / period_s

    if constellation_pattern == "star":
        # Walker Star: RAAN distributed across 180 degrees
        raan_spacing = raan_spacing_deg if raan_spacing_deg > 0 else (180.0 / max(1, planes))
    else:
        # Walker Delta: RAAN distributed across 360 degrees
        raan_spacing = raan_spacing_deg if raan_spacing_deg > 0 else (360.0 / max(1, planes))

    satellites = []
    for p_idx in range(planes):
        base_raan = raan_spacing * p_idx
        for s_idx in range(sats_per_plane):
            satnum = p_idx * sats_per_plane + s_idx + 1
            mean_anom = (s_idx * 360.0 / sats_per_plane + p_idx * phase_offset_deg) % 360.0

            line1, line2 = format_tle(satnum, epoch, inc_deg, base_raan, mean_anom, mean_motion)
            satrec = Satrec.twoline2rv(line1, line2, WGS72)

            sat_name = f"PL-{p_idx + 1}-SAT-{s_idx + 1}"

            satellites.append(
                {
                    "id": sat_name,
                    "satnum": satnum,
                    "satrec": satrec,
                    "base_raan_deg": base_raan,
                }
            )

    log(f"Created {len(satellites)} satellites ({planes} planes x {sats_per_plane} sats)")
    log(f"Altitude: {alt_km} km, Inclination: {inc_deg}°, Period: {period_s / 60:.1f} min")

    return satellites, epoch


def propagate_satellite_positions(satellites: list[dict], sim_time: _dt.datetime) -> list[dict]:
    """
    Propagate all constellation satellites to given simulation time.

    Args:
        satellites: List of satellite dicts with 'satrec' objects
        sim_time: Target simulation datetime

    Returns:
        List of satellite position dicts
    """
    if not satellites or not HAS_SGP4 or not HAS_ORBIT:
        return []

    jd, fr = jday(
        sim_time.year,
        sim_time.month,
        sim_time.day,
        sim_time.hour,
        sim_time.minute,
        sim_time.second + sim_time.microsecond * 1e-6,
    )

    results = []
    for sat_info in satellites:
        satrec = sat_info.get("satrec")
        if not satrec:
            continue

        e, r_teme, v_teme = satrec.sgp4(jd, fr)

        if e != 0:
            continue

        xe, ye, ze = teme_to_ecef(r_teme[0], r_teme[1], r_teme[2], jd + fr)
        lat, lon, alt_m = ecef_to_geodetic(xe * 1000, ye * 1000, ze * 1000)

        results.append(
            {
                "name": sat_info["id"],
                "id": sat_info["satnum"],
                "lat": lat,
                "lon": lon,
                "alt_km": alt_m / 1000.0,
            }
        )

    return results


# =============================================================================
# Satellite Selection
# =============================================================================


def select_best_satellite(
    satellites: list[dict],
    target_lat: float,
    target_lon: float,
    min_el_deg: float = 0.0,
    progress: ProgressCallback = None,
) -> dict | None:
    """
    Select satellite whose nadir is closest to target AND is visible.

    Args:
        satellites: List of satellite position dicts
        target_lat, target_lon: Target coordinates in degrees
        min_el_deg: Minimum elevation angle
        progress: Optional progress callback

    Returns:
        Best satellite dict or None
    """
    if not satellites:
        return None

    best_sat = None
    best_dist = float("inf")

    for sat in satellites:
        nadir_lat = sat.get("lat", 0)
        nadir_lon = sat.get("lon", 0)
        sat_alt = sat.get("alt_km", 550)

        el = compute_elevation(target_lat, target_lon, nadir_lat, nadir_lon, sat_alt)
        if el < min_el_deg:
            continue

        sat["el"] = el
        dist = haversine_km(target_lat, target_lon, nadir_lat, nadir_lon)
        if dist < best_dist:
            best_dist = dist
            best_sat = sat

    if best_sat and progress:
        progress(f"Selected satellite: {best_sat.get('name', 'Unknown')} - nadir {best_dist:.0f} km from center")

    return best_sat


# =============================================================================
# Live Satellite Functions
# =============================================================================


def find_live_satellites_above(
    lat: float,
    lon: float,
    n2yo_key: str,
    alt_m: float = 0.0,
    radius_deg: int = 90,
    category_id: int = 52,
    progress: ProgressCallback = None,
) -> list[dict]:
    """
    Use N2YO /above API to find satellites above the observer.

    Args:
        lat, lon: Observer coordinates in degrees
        n2yo_key: N2YO API key
        alt_m: Observer altitude in meters
        radius_deg: Search radius in degrees
        category_id: N2YO category ID
        progress: Optional progress callback

    Returns:
        List of satellite dicts from N2YO API
    """

    def log(msg: str) -> None:
        if progress:
            progress(msg)

    if not n2yo_key:
        log("N2YO API key not configured")
        return []

    import requests

    log("Querying N2YO API for live satellites...")
    url = f"https://api.n2yo.com/rest/v1/satellite/above/{lat}/{lon}/{alt_m}/{radius_deg}/{category_id}/&apiKey={n2yo_key}"

    try:
        resp = requests.get(url, timeout=8)
        resp.raise_for_status()
        data = resp.json()
        sats = data.get("above", [])
        log(f"Found {len(sats)} satellites above observer location")
        return sats
    except Exception as exc:
        log(f"N2YO request failed: {exc}")
        return []


def compute_live_samples(
    lat: float,
    lon: float,
    n2yo_key: str,
    min_el_deg: float,
    tx_power_dbw: float,
    tx_gain_dbi: float,
    frequency_hz: float,
    category_id: int = 52,
    clutter_func: Callable[[float, float], float] | None = None,
    progress: ProgressCallback = None,
) -> list[dict]:
    """
    Find live satellites and compute their link budget metrics.

    Args:
        lat, lon: Observer coordinates in degrees
        n2yo_key: N2YO API key
        min_el_deg: Minimum elevation angle
        tx_power_dbw: Transmit power in dBW
        tx_gain_dbi: Antenna gain in dBi
        frequency_hz: Frequency in Hz
        category_id: N2YO category ID
        clutter_func: Function(lat, lon) -> clutter_loss_db
        progress: Optional progress callback

    Returns:
        List of satellite link budget dicts
    """
    sats = find_live_satellites_above(
        lat, lon, n2yo_key, radius_deg=int(90 - min_el_deg), category_id=category_id, progress=progress
    )
    points = []

    for sat in sats:
        # N2YO API returns satname/satid/satlat/satlng/satalt natively
        name = sat.get("satname", "SAT")
        satid = sat.get("satid")
        az = sat.get("az")
        el = sat.get("el")
        alt_km = sat.get("satalt", 550)
        sat_lat = sat.get("satlat", lat)
        sat_lon = sat.get("satlng", lon)

        # Calculate slant range if elevation not provided
        if el is None:
            el = compute_elevation(lat, lon, sat_lat, sat_lon, alt_km)

        if el < min_el_deg:
            continue

        slant_km = alt_km / math.sin(math.radians(max(el, 1)))
        path_loss = fspl_db(slant_km * 1000, frequency_hz)

        if clutter_func:
            clutter = clutter_func(lat, lon)
        else:
            clutter = 0.0

        rx_power = tx_power_dbw + tx_gain_dbi - path_loss - clutter

        points.append(
            {
                "name": name,
                "id": satid,
                "az": az,
                "el": el,
                "rx_dbw": rx_power,
                "clutter_db": clutter,
                "loss_db": path_loss,
                "lat": sat_lat,
                "lon": sat_lon,
                "alt_km": alt_km,
            }
        )

    return points
