"""
Multibeam CINR (Carrier-to-Interference-plus-Noise Ratio) computation.

Computes CINR heatmap for a single GEO satellite with multiple beams
and configurable frequency reuse (FR1-FR4).

Each beam is pointed at a target (lat, lon) on the ground.
Beams in the same frequency group interfere with each other.
"""

from __future__ import annotations

import numpy as np

from rf_vectorized import (
    antenna_pattern_bessel_vec,
    antenna_pattern_gaussian_vec,
    antenna_pattern_itu_s672_vec,
    antenna_pattern_phased_array_vec,
    compute_azimuth_vec,
    compute_elevation_vec,
    distance_3d_vec,
    fspl_db_vec,
    generate_grid_arrays,
    generate_grid_arrays_from_bbox,
    latlon_to_ecef_vec,
    off_axis_angle_vec,
)

# Boltzmann constant (J/K)
K_BOLTZMANN = 1.380649e-23


def compute_multibeam_cinr_grid(
    sat_lat: float,
    sat_lon: float,
    sat_alt_km: float,
    beams: list[dict],
    freq_reuse_factor: int = 3,
    bandwidth_mhz: float = 500.0,
    noise_temp_k: float = 290.0,
    center_lat: float = 0.0,
    center_lon: float = 0.0,
    span_km: float | None = None,
    step_km: float = 25.0,
    bbox: tuple[float, float, float, float] | None = None,
    eirp_dbw: float = 70.0,
    rx_gain_dbi: float = 0.0,
    beamwidth_deg: float = 4.5,
    freq_hz: float = 12e9,
    antenna_model: str = "gaussian",
    min_el_deg: float = 5.0,
    clutter_func=None,
    max_gain_dbi: float = 30.0,
    ln_db: float = -20.0,
    ellipticity_ratio: float = 1.0,
    aperture_radius_m: float | None = None,
    num_elements_x: int = 8,
    num_elements_y: int = 8,
    spacing_wl: float = 0.5,
    element_exponent: float = 1.3,
    additional_losses_db: float = 0.0,
    polarization_loss_db: float = 0.0,
    progress_callback=None,
) -> tuple[list[dict], dict]:
    """
    Compute CINR grid for a multibeam GEO satellite.

    For each grid point:
    1. Compute Rx power from every beam (different off-axis for each beam boresight).
    2. Serving beam = beam with highest Rx power.
    3. C = serving beam Rx power (linear mW).
    4. I = sum of Rx from non-serving beams in same frequency group (linear mW).
    5. N = kTB (thermal noise) in mW.
    6. CINR = 10*log10(C / (I + N)).

    Args:
        sat_lat, sat_lon, sat_alt_km: Satellite position.
        beams: List of beam dicts, each with:
            - target_lat, target_lon: Beam boresight target on ground.
            - label: Beam name/label.
            - freq_group: Frequency group (1-based).
        freq_reuse_factor: Number of frequency groups (1-4).
        bandwidth_mhz: Total system bandwidth in MHz.
        noise_temp_k: System noise temperature in Kelvin.
        center_lat, center_lon: Grid center.
        span_km: Half-width of grid in km (ignored if bbox provided).
        step_km: Grid step size in km.
        bbox: Optional bounding box (min_lon, min_lat, max_lon, max_lat).
        eirp_dbw: EIRP in dBW.
        rx_gain_dbi: Receiver antenna gain in dBi.
        beamwidth_deg: 3dB beamwidth in degrees.
        freq_hz: Frequency in Hz.
        antenna_model: Antenna pattern model name.
        min_el_deg: Minimum elevation angle for coverage.
        clutter_func: Optional clutter loss function(lat, lon) -> dB.
        max_gain_dbi: Maximum antenna gain in dBi.
        Additional antenna model params...
        additional_losses_db: Additional system losses in dB.
        polarization_loss_db: Polarization mismatch loss in dB.
        progress_callback: Optional progress function(percent).

    Returns:
        (grid_points, bounds) where grid_points is a list of dicts with CINR data.
    """
    if not beams:
        return [], {}

    n_beams = len(beams)

    # 1. Generate grid
    if bbox is not None:
        lat_arr, lon_arr, bounds = generate_grid_arrays_from_bbox(bbox, step_km)
    else:
        lat_arr, lon_arr, bounds = generate_grid_arrays(center_lat, center_lon, span_km or 500.0, step_km)
    n_points = len(lat_arr)

    if progress_callback:
        progress_callback(5)

    # 2. ECEF coordinates
    gnd_x, gnd_y, gnd_z = latlon_to_ecef_vec(lat_arr, lon_arr, 0.0)

    sat_xyz = latlon_to_ecef_vec(np.array([sat_lat]), np.array([sat_lon]), sat_alt_km)
    sat_x, sat_y, sat_z = sat_xyz[0][0], sat_xyz[1][0], sat_xyz[2][0]

    if progress_callback:
        progress_callback(10)

    # 3. Shared geometry: slant range, FSPL, elevation, azimuth (same sat for all beams)
    slant_km = distance_3d_vec(gnd_x, gnd_y, gnd_z, sat_x, sat_y, sat_z)
    fspl_arr = fspl_db_vec(slant_km * 1000.0, freq_hz)
    elevation_arr = compute_elevation_vec(lat_arr, lon_arr, sat_lat, sat_lon, sat_alt_km, 0.0)
    azimuth_arr = compute_azimuth_vec(lat_arr, lon_arr, sat_lat, sat_lon, sat_alt_km, 0.0)

    # 4. Clutter (once per grid point)
    if clutter_func is not None:
        clutter_arr = np.zeros(n_points, dtype=np.float64)
        for i in range(n_points):
            clutter_arr[i] = clutter_func(lat_arr[i], lon_arr[i])
    else:
        clutter_arr = np.zeros(n_points, dtype=np.float64)

    if progress_callback:
        progress_callback(25)

    # 5. Compute Rx power per beam -> rx_matrix[n_beams, n_points] in dBm
    total_additional = additional_losses_db + polarization_loss_db
    rx_matrix_dbm = np.full((n_beams, n_points), -999.0, dtype=np.float64)
    pattern_matrix = np.zeros((n_beams, n_points), dtype=np.float64)
    off_axis_matrix = np.zeros((n_beams, n_points), dtype=np.float64)

    for b_idx, beam in enumerate(beams):
        target_lat = float(beam.get("target_lat", 0.0))
        target_lon = float(beam.get("target_lon", 0.0))

        # Beam center ECEF (on ground)
        ctr_xyz = latlon_to_ecef_vec(np.array([target_lat]), np.array([target_lon]), 0.0)
        ctr_x, ctr_y, ctr_z = ctr_xyz[0][0], ctr_xyz[1][0], ctr_xyz[2][0]

        # Off-axis angle from this beam's boresight
        off_axis_arr = off_axis_angle_vec(
            sat_x,
            sat_y,
            sat_z,
            gnd_x,
            gnd_y,
            gnd_z,
            ctr_x,
            ctr_y,
            ctr_z,
        )
        off_axis_matrix[b_idx] = off_axis_arr

        # Antenna pattern (beam-specific)
        if antenna_model == "itu_s672":
            pattern_arr = antenna_pattern_itu_s672_vec(
                off_axis_arr, beamwidth_deg, max_gain_dbi, ln_db, ellipticity_ratio
            )
        elif antenna_model == "bessel":
            aperture = aperture_radius_m if aperture_radius_m else 1.0
            pattern_arr = antenna_pattern_bessel_vec(off_axis_arr, beamwidth_deg, freq_hz, aperture, max_gain_dbi)
        elif antenna_model == "phased_array":
            # For GEO multibeam, use off-axis as psi, phi=0 (no velocity)
            psi_arr = off_axis_arr
            phi_arr = np.zeros_like(off_axis_arr)
            pattern_arr = antenna_pattern_phased_array_vec(
                psi_arr,
                phi_arr,
                num_elements_x,
                num_elements_y,
                spacing_wl,
                element_exponent,
                max_gain_dbi,
            )
        else:
            pattern_arr = antenna_pattern_gaussian_vec(off_axis_arr, beamwidth_deg, max_gain_dbi)

        pattern_matrix[b_idx] = pattern_arr

        # Rx power (dBW) = EIRP + pattern + rx_gain - FSPL - clutter - losses
        rx_dbw = eirp_dbw + pattern_arr + rx_gain_dbi - fspl_arr - clutter_arr - total_additional
        rx_matrix_dbm[b_idx] = rx_dbw + 30.0  # dBW to dBm

        if progress_callback:
            progress_callback(25 + int(50 * (b_idx + 1) / n_beams))

    # 6. Apply elevation mask
    below_horizon = elevation_arr < min_el_deg
    rx_matrix_dbm[:, below_horizon] = -999.0

    # 7. Serving beam selection (highest Rx per point)
    serving_beam_idx = np.argmax(rx_matrix_dbm, axis=0)  # shape (n_points,)
    c_dbm = rx_matrix_dbm[serving_beam_idx, np.arange(n_points)]

    # 8. Convert to linear mW for interference sum
    # Protect against -999 sentinel: leave as very small linear value
    rx_mw = np.where(
        rx_matrix_dbm > -900,
        np.power(10.0, rx_matrix_dbm / 10.0),
        0.0,
    )

    # 9. Frequency group for each beam
    freq_groups = np.array([int(beam.get("freq_group", 1)) for beam in beams])

    # Serving beam's frequency group per point
    serving_freq_group = freq_groups[serving_beam_idx]

    # 10. Compute interference: sum of co-frequency non-serving beams
    c_mw = np.where(c_dbm > -900, np.power(10.0, c_dbm / 10.0), 0.0)
    i_mw = np.zeros(n_points, dtype=np.float64)

    for b_idx in range(n_beams):
        # Mask: this beam is co-frequency with serving beam AND not the serving beam
        co_freq_mask = (freq_groups[b_idx] == serving_freq_group) & (b_idx != serving_beam_idx)
        i_mw += np.where(co_freq_mask, rx_mw[b_idx], 0.0)

    # 11. Noise power: N = kTB (watts) -> convert to mW
    # Per-beam bandwidth = total bandwidth / freq_reuse_factor
    bw_hz = (bandwidth_mhz * 1e6) / max(1, freq_reuse_factor)
    n_watts = K_BOLTZMANN * noise_temp_k * bw_hz
    n_mw = n_watts * 1000.0  # W to mW

    # N in dBm for output
    n_dbm_scalar = 10.0 * np.log10(n_mw) if n_mw > 0 else -999.0

    # 12. CINR computation
    denominator = i_mw + n_mw
    # Where C is valid (above horizon), compute CINR
    valid = c_dbm > -900
    cinr_db = np.full(n_points, -999.0, dtype=np.float64)
    cinr_db[valid] = 10.0 * np.log10(np.maximum(c_mw[valid], 1e-30) / np.maximum(denominator[valid], 1e-30))

    # I in dBm for output
    i_dbm = np.full(n_points, -999.0, dtype=np.float64)
    with np.errstate(divide="ignore"):
        i_dbm[valid] = np.where(
            i_mw[valid] > 0,
            10.0 * np.log10(np.maximum(i_mw[valid], 1e-30)),
            -999.0,
        )

    if progress_callback:
        progress_callback(90)

    # 13. Build output dicts
    points = []
    for i in range(n_points):
        b_idx = int(serving_beam_idx[i])
        beam = beams[b_idx]
        points.append(
            {
                "lat": float(lat_arr[i]),
                "lon": float(lon_arr[i]),
                "cinr_db": float(cinr_db[i]),
                "rx": float(c_dbm[i]),  # For Rx power toggle (compatible with heatmap)
                "c_dbm": float(c_dbm[i]),
                "i_dbm": float(i_dbm[i]),
                "n_dbm": float(n_dbm_scalar),
                "serving_beam": beam.get("label", f"Beam-{b_idx + 1}"),
                "serving_beam_idx": b_idx,
                "serving_freq_group": int(serving_freq_group[i]),
                "fspl": float(fspl_arr[i]),
                "pattern_db": float(pattern_matrix[b_idx, i]),
                "off_axis_deg": float(off_axis_matrix[b_idx, i]),
                "elevation_deg": float(elevation_arr[i]),
                "azimuth_deg": float(azimuth_arr[i]),
                "distance_km": float(slant_km[i]),
                "clutter": float(clutter_arr[i]),
            }
        )

    if progress_callback:
        progress_callback(100)

    return points, bounds
