"""
Multibeam CINR (Carrier-to-Interference-plus-Noise Ratio) computation.

Thin HTTP wrapper — delegates all computation to the radio engine via
engine_client.radio_multibeam_cinr.  The radio engine owns the vectorized
implementation; this module preserves the same public interface so callers
in satellite_planner.py and cli_engine.py need no changes.
"""

from __future__ import annotations

from engine_client import radio_multibeam_cinr as _radio_multibeam_cinr_http


def compute_multibeam_cinr_grid(
    sat_lat: float,
    sat_lon: float,
    sat_alt_km: float,
    beams: list[dict],
    freq_reuse_factor: int = 3,
    bandwidth_mhz: float = 500.0,
    noise_temp_k: float = 290.0,
    system_noise_temp_k: float | None = None,
    bandwidth_hz: float | None = None,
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
    clutter_enable: bool = False,
    clutter_values: dict | None = None,
    clutter_fallback: float | None = None,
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
    custom_antenna=None,
    modulation: str = "QPSK",
    data_rate_bps: float | None = None,
    code_rate: float = 1.0,
    compute_pfd: bool = True,
    pfd_limit_band: str | None = None,
    pfd_ref_bw_hz: float | None = 1.0e6,
    pfd_l0_dbw_m2: float | None = None,
    pfd_l25_dbw_m2: float | None = None,
    progress_callback=None,
) -> tuple[list[dict], dict]:
    """Compute CINR grid by delegating to the radio engine over HTTP.

    Clutter is computed by the engine, from the clutter_* arguments below.  It
    is NOT computed from clutter_func: this module sends a request and never
    evaluates anything locally, so a callable cannot cross the wire.  Passing
    clutter_func alone leaves clutter at 0 dB, which is the parity defect D-6.
    clutter_func is accepted only so existing callers keep working, and is
    removed in plan v7 Phase 3 together with the field names below.
    """
    if not beams:
        return [], {}
    if system_noise_temp_k is None:
        system_noise_temp_k = noise_temp_k

    rf_params = {
        "eirp_dbw": eirp_dbw,
        "rx_gain_dbi": rx_gain_dbi,
        "beamwidth_deg": beamwidth_deg,
        "freq_hz": freq_hz,
        "antenna_model": antenna_model,
        "max_gain_dbi": max_gain_dbi,
        "ln_db": ln_db,
        "ellipticity_ratio": ellipticity_ratio,
        "aperture_radius_m": aperture_radius_m,
        "num_elements_x": num_elements_x,
        "num_elements_y": num_elements_y,
        "spacing_wl": spacing_wl,
        "element_exponent": element_exponent,
        "additional_losses_db": additional_losses_db,
        "polarization_loss_db": polarization_loss_db,
        "system_noise_temp_k": system_noise_temp_k,
        "bandwidth_hz": bandwidth_hz,
        "custom_antenna": custom_antenna,
        "modulation": modulation,
        "data_rate_bps": data_rate_bps,
        "code_rate": code_rate,
        "compute_pfd": compute_pfd,
        "pfd_limit_band": pfd_limit_band,
        "pfd_ref_bw_hz": pfd_ref_bw_hz,
        "pfd_l0_dbw_m2": pfd_l0_dbw_m2,
        "pfd_l25_dbw_m2": pfd_l25_dbw_m2,
        "clutter_enable": bool(clutter_enable),
        "clutter_values": clutter_values,
        "clutter_fallback": clutter_fallback,
    }

    result = _radio_multibeam_cinr_http(
        sat_lat=sat_lat,
        sat_lon=sat_lon,
        sat_alt_km=sat_alt_km,
        beams=beams,
        rf_params=rf_params,
        freq_reuse_factor=freq_reuse_factor,
        bandwidth_mhz=bandwidth_mhz,
        noise_temp_k=system_noise_temp_k,
        system_noise_temp_k=system_noise_temp_k,
        bandwidth_hz=bandwidth_hz,
        center_lat=center_lat,
        center_lon=center_lon,
        span_km=span_km,
        step_km=step_km,
        bbox=bbox,
        min_el_deg=min_el_deg,
        additional_losses_db=additional_losses_db,
        polarization_loss_db=polarization_loss_db,
        custom_antenna=custom_antenna,
        modulation=rf_params.get("modulation", "QPSK"),
        data_rate_bps=rf_params.get("data_rate_bps"),
        code_rate=rf_params.get("code_rate", 1.0),
        progress_callback=progress_callback,
    )

    if result is None:
        raise RuntimeError("Multibeam CINR requires the radio engine (USE_ENGINE_HTTP=1 with engine running)")

    return result
