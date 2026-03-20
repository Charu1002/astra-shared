"""Shared parameter parsing helpers for RF and general parameters.

Used by satellite_planner.py route handlers and (future) CLI engine.
"""

import json
import math

from config_radio import DEFAULT_EIRP_DBW, DEFAULT_RX_GAIN_DBI, VALID_CLUTTER_CLASS_IDS

# =============================================================================
# Generic Parsing Helpers
# =============================================================================


def _get_float(
    params: dict, key: str, default: float, min_val: float | None = None, max_val: float | None = None
) -> float:
    """Parse a float parameter with optional clamping."""
    try:
        value = float(params.get(key, default) or default)
    except (TypeError, ValueError):
        value = default
    if min_val is not None:
        value = max(min_val, value)
    if max_val is not None:
        value = min(max_val, value)
    return value


def _get_int(params: dict, key: str, default: int, min_val: int | None = None, max_val: int | None = None) -> int:
    """Parse an integer parameter with optional clamping."""
    try:
        value = int(float(params.get(key, default) or default))
    except (TypeError, ValueError):
        value = default
    if min_val is not None:
        value = max(min_val, value)
    if max_val is not None:
        value = min(max_val, value)
    return value


def _get_str(params: dict, key: str, default: str) -> str:
    """Parse a string parameter."""
    return str(params.get(key, default) or default).strip()


def _parse_clutter_values(params: dict) -> dict[int, float] | None:
    """Parse user-supplied clutter loss overrides per WorldCover class.

    Accepts JSON string (from URLSearchParams), dict (from project/CLI config),
    or None/empty. Returns validated dict mapping class IDs to loss values, or
    None if no overrides are provided or input is invalid.

    Args:
        params: Parameter dict from form, config, or project file.

    Returns:
        Dict mapping WorldCover class IDs to loss values (dB), or None.
    """
    raw = params.get("clutter_values")
    if raw is None or raw == "" or raw == "null":
        return None

    # Parse JSON string from form submission
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return None

    if not isinstance(raw, dict):
        return None

    # Limit size to prevent abuse
    if len(raw) > 15:
        return None

    result: dict[int, float] = {}
    for key, val in raw.items():
        # Convert key to int
        try:
            class_id = int(key)
        except (TypeError, ValueError):
            continue
        # Reject unknown class IDs
        if class_id not in VALID_CLUTTER_CLASS_IDS:
            continue
        # Validate value
        try:
            fval = float(val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(fval):
            continue
        result[class_id] = max(0.0, min(30.0, fval))

    return result if result else None


def _parse_clutter_fallback(params: dict) -> float | None:
    """Parse user-supplied clutter fallback value.

    Args:
        params: Parameter dict from form, config, or project file.

    Returns:
        Fallback loss value (dB) clamped to 0-30, or None for default.
    """
    raw = params.get("clutter_fallback")
    if raw is None or raw == "" or raw == "null":
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return max(0.0, min(30.0, val))


def _parse_clutter_enable(params: dict) -> bool:
    """Parse clutter from 'clutter_mode' (string) or 'clutter_enable' (bool).

    Supports both GUI format (clutter_mode: "enable"/"disable") and
    programmatic format (clutter_enable: true/false).

    Args:
        params: Parameter dict from form, config, or project file.

    Returns:
        True if clutter should be enabled.
    """
    if "clutter_mode" in params:
        return _get_str(params, "clutter_mode", "disable").lower() == "enable"
    if "clutter_enable" in params:
        val = params["clutter_enable"]
        if isinstance(val, bool):
            return val
        return str(val).lower() in ("true", "1", "enable")
    return False


def _parse_eirp(params: dict) -> float:
    """
    Parse EIRP from parameters, supporting both new and legacy formats.

    Supports:
    - New format: 'eirp' or 'eirp_dbw' parameter
    - Legacy format: 'tx_power' + 'tx_gain' or 'tx_power_dbw' + 'tx_gain_dbi'
    """
    # Try new EIRP format first
    if "eirp" in params:
        return _get_float(params, "eirp", DEFAULT_EIRP_DBW)
    if "eirp_dbw" in params:
        return _get_float(params, "eirp_dbw", DEFAULT_EIRP_DBW)

    # Try legacy tx_power + tx_gain format
    if "tx_power" in params and "tx_gain" in params:
        tx_power = _get_float(params, "tx_power", 40.0)
        tx_gain = _get_float(params, "tx_gain", 30.0)
        return tx_power + tx_gain
    if "tx_power_dbw" in params and "tx_gain_dbi" in params:
        tx_power = _get_float(params, "tx_power_dbw", 40.0)
        tx_gain = _get_float(params, "tx_gain_dbi", 30.0)
        return tx_power + tx_gain

    return DEFAULT_EIRP_DBW


# =============================================================================
# Unified RF Parameter Parsing
# =============================================================================


def parse_rf_params(params: dict) -> dict:
    """Parse RF parameters from any source (form args, config.json, project file).

    Returns a canonical dict with all RF parameters. Callers use the subset
    they need — unused keys are harmless.

    Args:
        params: Dictionary of parameter key-value pairs (request.args, config dict, etc.)

    Returns:
        Dict with canonical RF parameter names and validated values.
    """
    freq_ghz = _get_float(params, "frequency_ghz", _get_float(params, "frequency", 12.0), min_val=0.001)
    freq_hz = freq_ghz * 1e9
    aperture_radius_wl = _get_float(params, "aperture_radius_wl", 10.0, min_val=1.0)
    wavelength_m = 3.0e8 / freq_hz
    aperture_radius_m = aperture_radius_wl * wavelength_m

    return {
        "eirp_dbw": _parse_eirp(params),
        "rx_gain_dbi": _get_float(params, "rx_gain_dbi", _get_float(params, "rx_gain", DEFAULT_RX_GAIN_DBI)),
        "freq_hz": freq_hz,
        "antenna_model": _get_str(params, "antenna_model", "gaussian").lower(),
        "beamwidth_deg": _get_float(params, "beamwidth_deg", _get_float(params, "beamwidth", 4.5), min_val=0.1),
        "aperture_radius_wl": aperture_radius_wl,
        "aperture_radius_m": aperture_radius_m,
        "max_gain_dbi": _get_float(params, "max_gain_dbi", 30.0, min_val=10.0, max_val=60.0),
        "ln_db": _get_float(params, "ln_db", -20.0),
        "ellipticity_ratio": _get_float(params, "ellipticity_ratio", 1.0, min_val=1.0, max_val=3.0),
        # Phased array parameters
        "num_elements_x": _get_int(params, "num_elements_x", 8, min_val=1, max_val=64),
        "num_elements_y": _get_int(params, "num_elements_y", 8, min_val=1, max_val=64),
        "spacing_wl": _get_float(params, "spacing_wl", 0.5, min_val=0.1, max_val=2.0),
        "element_exponent": _get_float(params, "element_exponent", 1.3, min_val=0.0, max_val=3.0),
        # Clutter and atmospheric
        "clutter_enable": _parse_clutter_enable(params),
        "clutter_values": _parse_clutter_values(params),
        "clutter_fallback": _parse_clutter_fallback(params),
        "atmospheric_mode": _get_str(params, "atmospheric_mode", "disable").lower(),
        "availability_percent": _get_float(params, "availability_percent", 99.0, min_val=90.0, max_val=99.999),
        # Additional losses
        "additional_losses_db": _get_float(params, "additional_losses_db", 2.0, min_val=0.0, max_val=20.0),
        "polarization_loss_db": _get_float(params, "polarization_loss_db", 0.0, min_val=0.0, max_val=10.0),
    }
