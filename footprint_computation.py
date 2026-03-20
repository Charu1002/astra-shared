#!/usr/bin/env python3
"""
Satellite footprint boundary computation.

Computes the instantaneous coverage polygon for each satellite where
received power >= threshold. Uses binary search to find the boundary
at each azimuth angle.

Footprint shows theoretical maximum coverage (excludes clutter/atmospheric losses).
"""

from __future__ import annotations

import math
from typing import Callable

from link_budget import antenna_frame_angles, antenna_pattern_db, fspl_db, off_axis_deg

# Earth radius in km
EARTH_RADIUS_KM = 6371.0

# Number of azimuth steps for polygon (36 = 10 degrees per step)
NUM_AZIMUTH_STEPS = 36

# Binary search parameters
MAX_BINARY_ITERATIONS = 15
DISTANCE_TOLERANCE_KM = 1.0  # Stop when uncertainty is below this


def latlon_to_ecef(lat_deg: float, lon_deg: float, alt_km: float = 0.0) -> tuple[float, float, float]:
    """Convert geodetic to simple spherical ECEF (km)."""
    R = EARTH_RADIUS_KM + alt_km
    lat_rad = math.radians(lat_deg)
    lon_rad = math.radians(lon_deg)
    x = R * math.cos(lat_rad) * math.cos(lon_rad)
    y = R * math.cos(lat_rad) * math.sin(lon_rad)
    z = R * math.sin(lat_rad)
    return x, y, z


def ecef_to_latlon(x: float, y: float, z: float) -> tuple[float, float]:
    """Convert ECEF (km) to geodetic (lat_deg, lon_deg). Ignores altitude."""
    lon_rad = math.atan2(y, x)
    lat_rad = math.atan2(z, math.sqrt(x * x + y * y))
    return math.degrees(lat_rad), math.degrees(lon_rad)


def destination_point(lat_deg: float, lon_deg: float, distance_km: float, bearing_deg: float) -> tuple[float, float]:
    """
    Calculate destination point given start point, distance, and bearing.
    Uses spherical Earth approximation.

    Args:
        lat_deg: Starting latitude in degrees
        lon_deg: Starting longitude in degrees
        distance_km: Distance to travel in km
        bearing_deg: Bearing in degrees (0=North, 90=East)

    Returns:
        (lat_deg, lon_deg) of destination point
    """
    lat1 = math.radians(lat_deg)
    lon1 = math.radians(lon_deg)
    bearing = math.radians(bearing_deg)

    # Angular distance
    delta = distance_km / EARTH_RADIUS_KM

    lat2 = math.asin(math.sin(lat1) * math.cos(delta) + math.cos(lat1) * math.sin(delta) * math.cos(bearing))

    lon2 = lon1 + math.atan2(
        math.sin(bearing) * math.sin(delta) * math.cos(lat1), math.cos(delta) - math.sin(lat1) * math.sin(lat2)
    )

    return math.degrees(lat2), math.degrees(lon2)


def compute_received_power_dbm(
    sat_lat: float,
    sat_lon: float,
    sat_alt_km: float,
    ground_lat: float,
    ground_lon: float,
    rf_params: dict,
    sat_vel_ecef: tuple[float, float, float] = (0.0, 0.0, 0.0),
    beam_target_latlon: tuple[float, float] | None = None,
) -> float:
    """
    Compute received power at a ground point from a satellite.

    Includes: EIRP, RX Gain, FSPL, Antenna Pattern, Additional Losses, Polarization Loss
    Excludes: Clutter Loss, Atmospheric Loss (for theoretical footprint)

    Args:
        sat_lat: Satellite latitude (degrees)
        sat_lon: Satellite longitude (degrees)
        sat_alt_km: Satellite altitude (km)
        ground_lat: Ground point latitude (degrees)
        ground_lon: Ground point longitude (degrees)
        rf_params: RF parameters dict with keys:
            - eirp_dbw: EIRP in dBW
            - rx_gain_dbi: RX antenna gain in dBi
            - freq_hz: Frequency in Hz
            - antenna_model: 'gaussian', 'bessel', 'itu_s672', or 'phased_array'
            - beamwidth_deg: 3dB beamwidth in degrees
            - aperture_radius_m: Aperture radius in meters (for Bessel)
            - max_gain_dbi: Max antenna gain in dBi
            - ln_db, ellipticity_ratio: ITU S.672 params
            - num_elements_x, num_elements_y, spacing_wl, element_exponent: Phased array params
            - additional_losses_db: Additional losses (dB)
            - polarization_loss_db: Polarization mismatch loss (dB)
        sat_vel_ecef: Satellite ECEF velocity (vx, vy, vz).
            Used to build LVLH frame for antenna-frame azimuth (phi).
            Units do not matter — only direction is used (normalized internally).
            Zero velocity uses NED fallback (local North = +X).
        beam_target_latlon: Optional (lat, lon) of beam boresight target on ground.
            When set, off-axis angle is computed relative to this target instead of nadir.
            phi_deg is set to 0 (known limitation for asymmetric phased arrays).

    Returns:
        Received power in dBm
    """
    # Get positions in ECEF (km)
    sat_ecef = latlon_to_ecef(sat_lat, sat_lon, sat_alt_km)
    ground_ecef = latlon_to_ecef(ground_lat, ground_lon, 0.0)

    # Check geometric visibility: satellite must be above ground point's horizon.
    # ground_ecef points radially outward; dot with ground→sat vector > 0 means visible.
    dx = sat_ecef[0] - ground_ecef[0]
    dy = sat_ecef[1] - ground_ecef[1]
    dz = sat_ecef[2] - ground_ecef[2]
    horizon_dot = ground_ecef[0] * dx + ground_ecef[1] * dy + ground_ecef[2] * dz
    if horizon_dot <= 0:
        return -999.0  # Satellite below horizon — no line of sight

    # Calculate distance (km -> m)
    distance_m = math.sqrt(dx * dx + dy * dy + dz * dz) * 1000.0

    if distance_m <= 0:
        return -999.0  # Invalid

    # Extract RF parameters
    eirp_dbw = rf_params.get("eirp_dbw", 50.0)
    rx_gain_dbi = rf_params.get("rx_gain_dbi", 0.0)
    freq_hz = rf_params.get("freq_hz", 12e9)
    antenna_model = rf_params.get("antenna_model", "gaussian")
    beamwidth_deg = rf_params.get("beamwidth_deg", 4.5)
    aperture_radius_m = rf_params.get("aperture_radius_m", 1.0)
    max_gain_dbi = rf_params.get("max_gain_dbi", 30.0)
    ln_db = rf_params.get("ln_db", -20.0)
    ellipticity_ratio = rf_params.get("ellipticity_ratio", 1.0)
    num_elements_x = rf_params.get("num_elements_x", 8)
    num_elements_y = rf_params.get("num_elements_y", 8)
    spacing_wl = rf_params.get("spacing_wl", 0.5)
    element_exponent = rf_params.get("element_exponent", 1.3)
    additional_losses_db = rf_params.get("additional_losses_db", 2.0)
    polarization_loss_db = rf_params.get("polarization_loss_db", 0.0)

    # Compute off-boresight angle (psi) and antenna-frame azimuth (phi)
    if beam_target_latlon is not None:
        # Steered beam: off-axis relative to beam target (not nadir)
        # phi_deg = 0 (same simplification as multibeam_cinr.py)
        off_axis = off_axis_deg(
            sat_lat,
            sat_lon,
            sat_alt_km,
            beam_target_latlon[0],
            beam_target_latlon[1],
            ground_lat,
            ground_lon,
        )
        phi_deg_val = 0.0
    else:
        # Nadir-pointing: use LVLH frame construction
        off_axis, phi_deg_val = antenna_frame_angles(sat_ecef, sat_vel_ecef, ground_ecef)

    # Calculate FSPL
    fspl = fspl_db(distance_m, freq_hz)

    # Calculate antenna pattern gain (normalized, 0 dB at boresight)
    pattern_gain = antenna_pattern_db(
        off_axis_deg=off_axis,
        beamwidth_deg=beamwidth_deg,
        antenna_model=antenna_model,
        aperture_radius_m=aperture_radius_m,
        freq_hz=freq_hz,
        max_gain_dbi=max_gain_dbi,
        ln_db=ln_db,
        ellipticity_ratio=ellipticity_ratio,
        phi_deg=phi_deg_val,
        num_elements_x=num_elements_x,
        num_elements_y=num_elements_y,
        spacing_wl=spacing_wl,
        element_exponent=element_exponent,
    )

    # Calculate received power (dBW)
    # Pr = EIRP + RX_Gain - FSPL + Pattern - Additional_Losses - Polarization_Loss
    rx_power_dbw = eirp_dbw + rx_gain_dbi - fspl + pattern_gain - additional_losses_db - polarization_loss_db

    # Convert to dBm
    return rx_power_dbw + 30.0


def compute_footprint_boundary(
    sat_lat: float,
    sat_lon: float,
    sat_alt_km: float,
    rf_params: dict,
    rx_power_threshold_dbm: float,
    progress_cb: Callable[[str, int], None] | None = None,
    sat_vel_ecef: tuple[float, float, float] = (0.0, 0.0, 0.0),
    beam_target_latlon: tuple[float, float] | None = None,
) -> list[tuple[float, float]]:
    """
    Compute the footprint boundary polygon for a satellite.

    Uses binary search at each azimuth angle to find where received power
    equals the threshold.

    Args:
        sat_lat: Satellite latitude (degrees)
        sat_lon: Satellite longitude (degrees)
        sat_alt_km: Satellite altitude (km)
        rf_params: RF parameters dict
        rx_power_threshold_dbm: Received power threshold defining boundary
        progress_cb: Optional callback for progress updates
        sat_vel_ecef: Satellite ECEF velocity (vx, vy, vz) in km/s
        beam_target_latlon: Optional (lat, lon) of beam boresight target.
            When set, sweeps azimuths from the beam target (not nadir) and
            checks peak power at beam target instead of nadir.

    Returns:
        List of (lat, lon) tuples forming the boundary polygon (36 vertices)
        Returns empty list if no valid footprint (peak power < threshold)
    """
    # Validate altitude - negative values indicate decayed satellite or propagation error
    if sat_alt_km <= 0:
        return []

    # Determine the center point: beam target (steered) or nadir
    if beam_target_latlon is not None:
        center_lat, center_lon = beam_target_latlon
    else:
        center_lat, center_lon = sat_lat, sat_lon

    # Check if peak point (center) has power >= threshold
    peak_power = compute_received_power_dbm(
        sat_lat,
        sat_lon,
        sat_alt_km,
        center_lat,
        center_lon,
        rf_params,
        sat_vel_ecef,
        beam_target_latlon=beam_target_latlon,
    )

    if peak_power < rx_power_threshold_dbm:
        # No coverage even at peak point
        return []

    boundary_points = []

    # Maximum ground arc distance: full diameter of satellite's visible hemisphere
    # For GEO (~18,000 km), LEO (~5,000 km) — correct for all orbits
    max_ground_km = 2 * EARTH_RADIUS_KM * math.acos(EARTH_RADIUS_KM / (EARTH_RADIUS_KM + sat_alt_km))

    for i in range(NUM_AZIMUTH_STEPS):
        azimuth_deg = i * (360.0 / NUM_AZIMUTH_STEPS)

        # Binary search to find boundary distance from center
        dist_min = 0.0
        dist_max = max_ground_km

        # First, verify that dist_max has power below threshold
        far_lat, far_lon = destination_point(center_lat, center_lon, dist_max, azimuth_deg)
        far_power = compute_received_power_dbm(
            sat_lat,
            sat_lon,
            sat_alt_km,
            far_lat,
            far_lon,
            rf_params,
            sat_vel_ecef,
            beam_target_latlon=beam_target_latlon,
        )

        if far_power >= rx_power_threshold_dbm:
            # Footprint extends to max distance - use that as boundary
            boundary_points.append((far_lat, far_lon))
            continue

        # Binary search
        for _ in range(MAX_BINARY_ITERATIONS):
            if dist_max - dist_min < DISTANCE_TOLERANCE_KM:
                break

            mid_dist = (dist_min + dist_max) / 2.0
            mid_lat, mid_lon = destination_point(center_lat, center_lon, mid_dist, azimuth_deg)
            mid_power = compute_received_power_dbm(
                sat_lat,
                sat_lon,
                sat_alt_km,
                mid_lat,
                mid_lon,
                rf_params,
                sat_vel_ecef,
                beam_target_latlon=beam_target_latlon,
            )

            if mid_power >= rx_power_threshold_dbm:
                dist_min = mid_dist
            else:
                dist_max = mid_dist

        # Use midpoint of final bracket
        final_dist = (dist_min + dist_max) / 2.0
        final_lat, final_lon = destination_point(center_lat, center_lon, final_dist, azimuth_deg)
        boundary_points.append((final_lat, final_lon))

    return boundary_points


def compute_footprint_area_km2(boundary_points: list[tuple[float, float]]) -> float:
    """
    Compute approximate footprint area in km^2 using spherical polygon area.

    Uses the spherical excess formula for polygon area on a sphere.

    Args:
        boundary_points: List of (lat, lon) tuples forming closed polygon

    Returns:
        Area in km^2
    """
    if len(boundary_points) < 3:
        return 0.0

    # Convert to radians
    points_rad = [(math.radians(lat), math.radians(lon)) for lat, lon in boundary_points]

    # Calculate spherical excess (Girard's theorem)
    n = len(points_rad)
    total_angle = 0.0

    for i in range(n):
        # Get three consecutive points
        lat1, lon1 = points_rad[i]
        lat2, lon2 = points_rad[(i + 1) % n]
        lat3, lon3 = points_rad[(i + 2) % n]

        # Calculate angle at point 2 using spherical law of cosines
        # This is an approximation for small polygons
        cos_a = math.sin(lat1) * math.sin(lat2) + math.cos(lat1) * math.cos(lat2) * math.cos(lon2 - lon1)
        cos_b = math.sin(lat2) * math.sin(lat3) + math.cos(lat2) * math.cos(lat3) * math.cos(lon3 - lon2)
        cos_c = math.sin(lat1) * math.sin(lat3) + math.cos(lat1) * math.cos(lat3) * math.cos(lon3 - lon1)

        # Clamp to avoid numerical issues
        cos_a = max(-1.0, min(1.0, cos_a))
        cos_b = max(-1.0, min(1.0, cos_b))
        cos_c = max(-1.0, min(1.0, cos_c))

        a = math.acos(cos_a)
        b = math.acos(cos_b)
        c = math.acos(cos_c)

        # Semi-perimeter
        s = (a + b + c) / 2.0

        if s > 0 and a > 0 and b > 0:
            # Spherical excess using L'Huilier's theorem
            tan_e4 = math.sqrt(
                max(0.0, math.tan(s / 2) * math.tan((s - a) / 2) * math.tan((s - b) / 2) * math.tan((s - c) / 2))
            )
            excess = 4 * math.atan(tan_e4)
            total_angle += excess

    # Area = R^2 * spherical_excess
    # But the formula above sums triangle excesses, need simpler approach
    # Use simpler shoelace formula with local projection for approximation

    # Alternative: Use Gauss-Green formula on the sphere
    # This is a simplified approximation using average latitude for projection
    avg_lat = sum(lat for lat, _ in boundary_points) / len(boundary_points)
    cos_lat = math.cos(math.radians(avg_lat))

    # Shoelace formula with latitude correction
    area = 0.0
    for i in range(n):
        lat1, lon1 = boundary_points[i]
        lat2, lon2 = boundary_points[(i + 1) % n]
        # Convert to local km coordinates
        x1 = lon1 * cos_lat * 111.32  # km per degree longitude at equator * cos(lat)
        y1 = lat1 * 110.574  # km per degree latitude
        x2 = lon2 * cos_lat * 111.32
        y2 = lat2 * 110.574
        area += x1 * y2 - x2 * y1

    return abs(area) / 2.0


def compute_satellite_footprint(
    sat_id: str,
    sat_name: str,
    sat_lat: float,
    sat_lon: float,
    sat_alt_km: float,
    rf_params: dict,
    rx_power_threshold_dbm: float,
    timestamp_iso: str,
    progress_cb: Callable[[str, int], None] | None = None,
    sat_vel_ecef: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> dict:
    """
    Compute complete footprint data for a satellite.

    Args:
        sat_id: Satellite identifier
        sat_name: Satellite name
        sat_lat: Satellite latitude (degrees)
        sat_lon: Satellite longitude (degrees)
        sat_alt_km: Satellite altitude (km)
        rf_params: RF parameters dict
        rx_power_threshold_dbm: Received power threshold
        timestamp_iso: ISO format timestamp
        progress_cb: Optional progress callback
        sat_vel_ecef: Satellite ECEF velocity (vx, vy, vz) in km/s

    Returns:
        Dict with:
            - sat_id, sat_name
            - sat_lat, sat_lon, sat_alt_km
            - nadir_lat, nadir_lon (sub-satellite point)
            - boundary: list of (lat, lon) tuples
            - footprint_area_km2
            - nadir_rx_power_dbm
            - rx_power_threshold_dbm
            - timestamp
            - has_footprint: bool
    """
    # Nadir point is directly below satellite
    nadir_lat = sat_lat
    nadir_lon = sat_lon

    # Compute nadir power
    nadir_power = compute_received_power_dbm(
        sat_lat, sat_lon, sat_alt_km, nadir_lat, nadir_lon, rf_params, sat_vel_ecef
    )

    # Compute boundary
    boundary = compute_footprint_boundary(
        sat_lat, sat_lon, sat_alt_km, rf_params, rx_power_threshold_dbm, progress_cb, sat_vel_ecef
    )

    # Compute area
    area_km2 = compute_footprint_area_km2(boundary) if boundary else 0.0

    return {
        "sat_id": sat_id,
        "sat_name": sat_name,
        "sat_lat": sat_lat,
        "sat_lon": sat_lon,
        "sat_alt_km": sat_alt_km,
        "nadir_lat": nadir_lat,
        "nadir_lon": nadir_lon,
        "boundary": boundary,
        "footprint_area_km2": area_km2,
        "nadir_rx_power_dbm": nadir_power,
        "rx_power_threshold_dbm": rx_power_threshold_dbm,
        "timestamp": timestamp_iso,
        "has_footprint": len(boundary) > 0,
    }


def compute_all_footprints(
    satellites: list[dict],
    rf_params: dict,
    rx_power_threshold_dbm: float,
    timestamp_iso: str,
    progress_cb: Callable[[str, int], None] | None = None,
) -> list[dict]:
    """
    Compute footprints for all satellites.

    Args:
        satellites: List of satellite dicts with 'id', 'name', 'lat', 'lon', 'alt_km',
            and optionally 'vel_x', 'vel_y', 'vel_z' (ECEF velocity).
            Units do not matter (km/s or m/s) — only direction is used (vectors
            are normalized internally). Zero velocity uses NED fallback.
        rf_params: RF parameters dict
        rx_power_threshold_dbm: Received power threshold
        timestamp_iso: ISO format timestamp
        progress_cb: Optional progress callback

    Returns:
        List of footprint dicts (one per satellite)
    """
    footprints = []
    total = len(satellites)

    for i, sat in enumerate(satellites):
        if progress_cb:
            progress_cb(f"Computing footprint for {sat.get('name', sat.get('id'))}...", int(100 * i / total))

        # Extract ECEF velocity (km/s). Defaults to zero (NED fallback).
        vel_ecef = (
            sat.get("vel_x", 0.0),
            sat.get("vel_y", 0.0),
            sat.get("vel_z", 0.0),
        )

        footprint = compute_satellite_footprint(
            sat_id=sat.get("id", str(i)),
            sat_name=sat.get("name", f"Sat-{i}"),
            sat_lat=sat.get("lat", 0.0),
            sat_lon=sat.get("lon", 0.0),
            sat_alt_km=sat.get("alt_km", 550.0),
            rf_params=rf_params,
            rx_power_threshold_dbm=rx_power_threshold_dbm,
            timestamp_iso=timestamp_iso,
            progress_cb=None,  # Don't pass nested progress
            sat_vel_ecef=vel_ecef,
        )
        footprints.append(footprint)

    if progress_cb:
        progress_cb("Footprint computation complete", 100)

    return footprints


def compute_multibeam_footprints(
    sat_lat: float,
    sat_lon: float,
    sat_alt_km: float,
    beams: list[dict],
    rf_params: dict,
    rx_power_threshold_dbm: float,
    timestamp_iso: str,
    progress_cb: Callable[[str, int], None] | None = None,
) -> list[dict]:
    """
    Compute individual footprint contours for each beam of a multibeam GEO satellite.

    Each beam gets its own footprint polygon centered on its target (lat, lon).

    Args:
        sat_lat: Satellite latitude (degrees)
        sat_lon: Satellite longitude (degrees)
        sat_alt_km: Satellite altitude (km)
        beams: List of beam dicts, each with:
            - target_lat: Beam boresight target latitude
            - target_lon: Beam boresight target longitude
            - freq_group: Frequency group (1-based)
            - label: Beam name/label
        rf_params: RF parameters dict
        rx_power_threshold_dbm: Received power threshold defining boundary
        timestamp_iso: ISO format timestamp
        progress_cb: Optional progress callback(msg, pct)

    Returns:
        List of dicts per beam with: beam_label, freq_group, target_lat, target_lon,
        boundary, footprint_area_km2, peak_rx_power_dbm, has_footprint
    """
    if not beams:
        return []

    results = []
    total = len(beams)

    for i, beam in enumerate(beams):
        target_lat = float(beam.get("target_lat", 0.0))
        target_lon = float(beam.get("target_lon", 0.0))
        label = beam.get("label", f"Beam-{i + 1}")
        freq_group = int(beam.get("freq_group", 1))

        if progress_cb:
            progress_cb(f"Computing footprint for {label}...", int(100 * i / total))

        beam_target = (target_lat, target_lon)

        # Compute peak power at beam target
        peak_power = compute_received_power_dbm(
            sat_lat,
            sat_lon,
            sat_alt_km,
            target_lat,
            target_lon,
            rf_params,
            beam_target_latlon=beam_target,
        )

        # Compute boundary
        boundary = compute_footprint_boundary(
            sat_lat,
            sat_lon,
            sat_alt_km,
            rf_params,
            rx_power_threshold_dbm,
            beam_target_latlon=beam_target,
        )

        area_km2 = compute_footprint_area_km2(boundary) if boundary else 0.0

        results.append(
            {
                "beam_label": label,
                "freq_group": freq_group,
                "target_lat": target_lat,
                "target_lon": target_lon,
                "boundary": boundary,
                "footprint_area_km2": area_km2,
                "peak_rx_power_dbm": peak_power,
                "has_footprint": len(boundary) > 0,
                "timestamp": timestamp_iso,
            }
        )

    if progress_cb:
        progress_cb("Multibeam footprint computation complete", 100)

    return results


if __name__ == "__main__":
    # Test the footprint computation

    # Test RF parameters (typical LEO satellite)
    rf_params = {
        "eirp_dbw": 50.0,
        "rx_gain_dbi": 0.0,
        "freq_hz": 12e9,
        "antenna_model": "gaussian",
        "beamwidth_deg": 4.5,
        "max_gain_dbi": 30.0,
        "additional_losses_db": 2.0,
        "polarization_loss_db": 0.0,
    }

    # Test satellite position
    sat_lat = 20.0
    sat_lon = 80.0
    sat_alt_km = 550.0

    # Compute footprint
    footprint = compute_satellite_footprint(
        sat_id="TEST-1",
        sat_name="Test Satellite",
        sat_lat=sat_lat,
        sat_lon=sat_lon,
        sat_alt_km=sat_alt_km,
        rf_params=rf_params,
        rx_power_threshold_dbm=-110.0,
        timestamp_iso="2025-01-01T00:00:00Z",
    )

    print(f"Satellite: {footprint['sat_name']}")
    print(f"Position: ({footprint['sat_lat']}, {footprint['sat_lon']}) @ {footprint['sat_alt_km']} km")
    print(f"Nadir Power: {footprint['nadir_rx_power_dbm']:.2f} dBm")
    print(f"Has Footprint: {footprint['has_footprint']}")
    print(f"Footprint Area: {footprint['footprint_area_km2']:.0f} km^2")
    print(f"Boundary Points: {len(footprint['boundary'])}")

    if footprint["boundary"]:
        print("\nFirst 5 boundary points:")
        for i, (lat, lon) in enumerate(footprint["boundary"][:5]):
            print(f"  {i}: ({lat:.4f}, {lon:.4f})")
