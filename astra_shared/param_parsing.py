"""Shared RF parameter parsing helpers used by all Astra services."""

import json
import logging
import math

from .cell_lattice import validate_cell_lattice_inputs
from .earth_fixed_validation import resolve_pointing_mode
from .clutter_config import normalize_clutter_rf
from .custom_antenna_schema import normalize_custom_antenna, resolved_custom_peak
from .defaults import (
    MAX_GAIN_DBI_MIN,
    MAX_GAIN_DBI_MAX,
    ADDITIONAL_LOSSES_DB_MAX,
    ADDITIONAL_LOSSES_DB_MIN,
    DEFAULT_BANDWIDTH_HZ,
    DEFAULT_CODE_RATE,
    DEFAULT_COMPUTE_PFD,
    DEFAULT_EIRP_DBW,
    DEFAULT_MODULATION,
    DEFAULT_PFD_LIMIT_BAND,
    DEFAULT_PFD_REF_BW_HZ,
    DEFAULT_RX_GAIN_DBI,
    DEFAULT_SYSTEM_NOISE_TEMP_K,
    POLARIZATION_LOSS_DB_MAX,
    POLARIZATION_LOSS_DB_MIN,
)
from .rf_schema import (
    DEFAULT_OVERHEAD_PERCENT,
    DEFAULT_SHANNON_ATTENUATION_FACTOR,
    RfConfigError,
    RfKeyError,
    RfParamParseError,
    convert_rf_block,
    parse_bool_value,
)

logger = logging.getLogger(__name__)

MODULATIONS = {"BPSK", "QPSK", "OQPSK", "8PSK", "16QAM", "64QAM", "256QAM"}
VALID_CODE_RATES = (
    1.0 / 4.0,
    1.0 / 3.0,
    2.0 / 5.0,
    1.0 / 2.0,
    3.0 / 5.0,
    2.0 / 3.0,
    3.0 / 4.0,
    4.0 / 5.0,
    5.0 / 6.0,
    8.0 / 9.0,
    9.0 / 10.0,
    1.0,
)
VALID_CODE_RATE_LABELS = "1/4, 1/3, 2/5, 1/2, 3/5, 2/3, 3/4, 4/5, 5/6, 8/9, 9/10, 1"
# TX antenna peak gain limits in dBi (astra-shared#82). ITU-R S.672 keeps the
# 10 dBi minimum: its far sidelobe level L_F is fixed at 0 dBi, so below 10 dBi
# the far sidelobes come within 10 dB of boresight, and rise above boresight
# once the peak gain is below 0 dBi.
S672_MAX_GAIN_DBI_MIN = 10.0
CUSTOM_PFD_LIMIT_MIN_DBW_M2 = -200.0
CUSTOM_PFD_LIMIT_MAX_DBW_M2 = 0.0
PFD_LIMIT_PRESETS = {
    "S-2500-2690-FSS": {"l0": -136.0, "l25": -125.0, "ref_bw_hz": 1.0e6},
    "C-3400-4200-GSO": {"l0": -152.0, "l25": -142.0, "ref_bw_hz": 4.0e3},
    "C-4500-4800-FSS": {"l0": -152.0, "l25": -142.0, "ref_bw_hz": 4.0e3},
    "C-5150-5216-FSS": {"l0": -164.0, "l25": -164.0, "ref_bw_hz": 4.0e3},
    "C-6700-6825-FSS": {"l0": -137.0, "l25": -127.0, "ref_bw_hz": 1.0e6},
    "C-6825-7075-FSS": {
        "conjunctive": [
            {"l0": -154.0, "l25": -144.0, "ref_bw_hz": 4.0e3},
            {"l0": -134.0, "l25": -124.0, "ref_bw_hz": 1.0e6},
        ],
    },
    "X-7250-7900-FSS": {"l0": -152.0, "l25": -142.0, "ref_bw_hz": 4.0e3},
    "Ku-10700-11700-GSO": {"l0": -150.0, "l25": -140.0, "ref_bw_hz": 4.0e3},
    "Ku-10700-11700-NGSO-normal": {"l0": -126.0, "l25": -116.0, "ref_bw_hz": 1.0e6},
    "Ka-17700-19300-GSO-or-old-NGSO": {"l0": -115.0, "l25": -105.0, "ref_bw_hz": 1.0e6},
    "Ka-19300-19700-FSS": {"l0": -115.0, "l25": -105.0, "ref_bw_hz": 1.0e6},
    "Ka-27500-27501-FSS": {"l0": -115.0, "l25": -105.0, "ref_bw_hz": 1.0e6},
    "Q-37500-40000-NGSO": {
        "l0": -120.0,
        "l25": -105.0,
        "ref_bw_hz": 1.0e6,
        "slope": 0.75,
    },
    "Q-37500-40000-GSO": {"ref_bw_hz": 1.0e6, "shape": "q_gso_127"},
    "Q-40000-40500-FSS": {"l0": -115.0, "l25": -105.0, "ref_bw_hz": 1.0e6},
    "Q-40500-42000-NGSO": {"l0": -115.0, "l25": -105.0, "ref_bw_hz": 1.0e6},
    "Q-40500-42000-GSO": {"ref_bw_hz": 1.0e6, "shape": "q_gso_120"},
    "Q-42000-42500-NGSO": {
        "l0": -120.0,
        "l25": -105.0,
        "ref_bw_hz": 1.0e6,
        "slope": 0.75,
    },
    "Q-42000-42500-GSO": {"ref_bw_hz": 1.0e6, "shape": "q_gso_127"},
}


# Numeric RF inputs parsed below, including legacy aliases.  These are checked
# before clamping so NaN, infinity, and conversion overflow cannot become a
# plausible default or range endpoint.  Keep generic parsing helpers unchanged:
# they also serve non-RF UI inputs that intentionally use their defaults.
_RF_FLOAT_FIELDS = (
    "frequency_ghz",
    "frequency",
    "freq_hz",
    "frequency_hz",
    "eirp",
    "eirp_dbw",
    "tx_power",
    "tx_gain",
    "tx_power_dbw",
    "tx_gain_dbi",
    "rx_gain_dbi",
    "rx_gain",
    "beamwidth_deg",
    "beamwidth",
    "aperture_radius_wl",
    "aperture_radius_m",
    "system_noise_temp_k",
    "bandwidth_mhz",
    "bandwidth_hz",
    "max_gain_dbi",
    "ln_db",
    "ellipticity_ratio",
    "spacing_wl",
    "element_exponent",
    "num_elements_x",
    "num_elements_y",
    "availability_percent",
    "additional_losses_db",
    "polarization_loss_db",
    "min_elevation_deg",
    "min_el_deg",
)

_RF_UNIT_SCALES = {
    "frequency_ghz": 1.0e9,
    "frequency": 1.0e9,
    "bandwidth_mhz": 1.0e6,
}

_RF_INVALID_CODES = {key: f"{key}_invalid" for key in _RF_FLOAT_FIELDS}


def _active_bandwidth_key(params: dict) -> str | None:
    if params.get("bandwidth_mhz") not in (None, "", "null"):
        return "bandwidth_mhz"
    if params.get("bandwidth_hz") not in (None, "", "null"):
        return "bandwidth_hz"
    return None


def _reject_nonfinite_rf_inputs(
    params: dict, *, defer_keys: frozenset[str] = frozenset()
) -> None:
    """Raise a field-specific error for a non-finite RF input."""
    active_bandwidth_key = _active_bandwidth_key(params)
    for key in _RF_FLOAT_FIELDS:
        if key in defer_keys or key == active_bandwidth_key:
            # The dedicated parser owns the existing field-specific semantics:
            # bandwidth must say "positive finite", and Earth-Fixed elevation
            # errors must be collected with the rest of that request's errors.
            continue
        raw = params.get(key)
        if raw is None or raw == "":
            continue
        try:
            value = float(raw)
        except OverflowError as exc:
            raise RfKeyError(
                f"{key} must be a finite number",
                key=key,
                code=_RF_INVALID_CODES[key],
            ) from exc
        except (TypeError, ValueError):
            # Preserve each field parser's existing malformed-text policy.
            continue
        if not math.isfinite(value) or not math.isfinite(
            value * _RF_UNIT_SCALES.get(key, 1.0)
        ):
            raise RfKeyError(
                f"{key} must be a finite number",
                key=key,
                code=_RF_INVALID_CODES[key],
            )


def _get_float(
    params: dict,
    key: str,
    default: float,
    min_val: float | None = None,
    max_val: float | None = None,
) -> float:
    """Parse a float parameter with optional clamping."""
    raw_value = params.get(key, default)
    if raw_value in (None, ""):
        raw_value = default
    try:
        value = float(raw_value)
    except (TypeError, ValueError):
        value = default
    if min_val is not None:
        value = max(min_val, value)
    if max_val is not None:
        value = min(max_val, value)
    return value


def _get_float_pair(
    params: dict,
    key: str,
    default: float,
    min_val: float | None = None,
    max_val: float | None = None,
) -> tuple[float, float]:
    """Parse a finite float once and return its requested and clamped values.

    The requested value is the finite value supplied by the user (or the
    default when the input is absent or invalid).  Keeping it alongside the
    clamped value lets callers report an adjustment without parsing the input
    a second time.
    """
    raw_value = params.get(key, default)
    if raw_value in (None, ""):
        raw_value = default
    try:
        requested = float(raw_value)
    except (TypeError, ValueError):
        requested = float(default)
    if not math.isfinite(requested):
        requested = float(default)

    value = requested
    if min_val is not None:
        value = max(min_val, value)
    if max_val is not None:
        value = min(max_val, value)
    return requested, value


def _get_int(
    params: dict,
    key: str,
    default: int,
    min_val: int | None = None,
    max_val: int | None = None,
) -> int:
    """Parse an integer parameter with optional clamping."""
    raw_value = params.get(key, default)
    if raw_value in (None, ""):
        raw_value = default
    try:
        value = int(float(raw_value))
    except (TypeError, ValueError):
        value = default
    if min_val is not None:
        value = max(min_val, value)
    if max_val is not None:
        value = min(max_val, value)
    return value


def _get_str(params: dict, key: str, default: str) -> str:
    """Parse a string parameter."""
    raw_value = params.get(key, default)
    if raw_value is None:
        raw_value = default
    return str(raw_value).strip()


def _parse_eirp(params: dict) -> float:
    """Parse EIRP, supporting both new (eirp_dbw) and legacy (tx_power + tx_gain) formats."""
    if "eirp" in params:
        return _get_float(params, "eirp", DEFAULT_EIRP_DBW)
    if "eirp_dbw" in params:
        return _get_float(params, "eirp_dbw", DEFAULT_EIRP_DBW)
    if "tx_power" in params and "tx_gain" in params:
        return _get_float(params, "tx_power", 40.0) + _get_float(
            params, "tx_gain", 30.0
        )
    if "tx_power_dbw" in params and "tx_gain_dbi" in params:
        return _get_float(params, "tx_power_dbw", 40.0) + _get_float(
            params, "tx_gain_dbi", 30.0
        )
    return DEFAULT_EIRP_DBW


def _parse_custom_antenna_payload(params: dict) -> dict:
    raw = params.get("custom_antenna")
    if raw is None or raw == "" or raw == "null":
        return normalize_custom_antenna(None)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return normalize_custom_antenna(None)
    return normalize_custom_antenna(raw)


def _normalize_antenna_model(value: str | None) -> str:
    model = str(value or "gaussian").strip().lower()
    allowed = {"gaussian", "bessel", "itu_s672", "phased_array", "custom"}
    return model if model in allowed else "gaussian"


def _parse_max_gain_dbi(params: dict, antenna_model: str) -> float:
    min_val = S672_MAX_GAIN_DBI_MIN if antenna_model == "itu_s672" else MAX_GAIN_DBI_MIN
    return _get_float(
        params, "max_gain_dbi", 30.0, min_val=min_val, max_val=MAX_GAIN_DBI_MAX
    )


def _parse_modulation(params: dict) -> str:
    raw = params.get("modulation")
    if raw in (None, ""):
        raw = DEFAULT_MODULATION
    modulation = str(raw or DEFAULT_MODULATION).strip().upper()
    if modulation not in MODULATIONS:
        raise RfKeyError(
            f"Unsupported modulation: {modulation}",
            key="modulation",
            code="invalid_modulation",
        )
    return modulation


def _parse_code_rate(params: dict) -> float:
    raw = params.get("code_rate", DEFAULT_CODE_RATE)
    if raw in (None, "", "null"):
        return DEFAULT_CODE_RATE
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise RfKeyError(
            f"code_rate must be one of: {VALID_CODE_RATE_LABELS}",
            key="code_rate",
            code="code_rate_invalid",
        ) from exc
    if not any(
        math.isclose(value, allowed, rel_tol=0.0, abs_tol=1.0e-9)
        for allowed in VALID_CODE_RATES
    ):
        raise RfKeyError(
            f"code_rate must be one of: {VALID_CODE_RATE_LABELS}",
            key="code_rate",
            code="code_rate_invalid",
        )
    return value


def _parse_bool(params: dict, key: str, default: bool) -> bool:
    return parse_bool_value(params.get(key, default), default)


def _parse_mcs_selection(params: dict) -> str:
    raw = params.get("mcs_selection", "fixed")
    if raw in (None, "", "null"):
        return "fixed"
    # Plan v6.1 section 2.1: exact match, no case folding or trimming.  The
    # browser applies the same rule, so a saved value runs identically everywhere.
    if raw not in ("fixed", "auto"):
        raise RfKeyError(
            "mcs_selection must be fixed or auto",
            key="mcs_selection",
            code="mcs_selection_invalid",
        )
    return raw


def _parse_conditional_number(
    params: dict,
    key: str,
    default: float,
    *,
    used: bool,
    valid,
    error: str,
    code: str,
    json_number_only: bool = False,
) -> float:
    raw = params.get(key, default)
    if json_number_only and key in params and (
        isinstance(raw, bool) or not isinstance(raw, (int, float))
    ):
        raise RfKeyError(error, key=key, code=code)
    if raw in (None, "", "null"):
        raw = default
    if isinstance(raw, bool):
        if used:
            raise RfKeyError(error, key=key, code=code)
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        if used:
            raise RfKeyError(error, key=key, code=code)
        return default
    if not math.isfinite(value) or not valid(value):
        if used:
            raise RfKeyError(error, key=key, code=code)
        # Hidden, unused values remain part of the saved project.  Preserve
        # finite values so a Fixed/link-off replay does not rewrite them.
        if math.isfinite(value):
            return value
        return default
    return value


def _resolve_bandwidth_hz(params: dict) -> float:
    if params.get("bandwidth_mhz") not in (None, "", "null"):
        key = "bandwidth_mhz"
        multiplier = 1.0e6
    elif params.get("bandwidth_hz") not in (None, "", "null"):
        key = "bandwidth_hz"
        multiplier = 1.0
    else:
        return float(DEFAULT_BANDWIDTH_HZ)
    raw = params[key]
    code = "bandwidth_mhz_invalid" if key == "bandwidth_mhz" else "bandwidth_hz_invalid"
    if isinstance(raw, bool):
        raise RfKeyError(
            f"{key} must be a positive finite number",
            key=key,
            code=code,
        )
    try:
        value = float(raw) * multiplier
    except (TypeError, ValueError, OverflowError) as exc:
        raise RfKeyError(
            f"{key} must be a positive finite number",
            key=key,
            code=code,
        ) from exc
    if not math.isfinite(value) or value <= 0:
        raise RfKeyError(
            f"{key} must be a positive finite number",
            key=key,
            code=code,
        )
    return value


def _parse_optional_float(params: dict, key: str) -> float | None:
    raw = params.get(key)
    if raw in (None, "", "null"):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise RfKeyError(
            f"{key} must be finite",
            key=key,
            code="pfd_ref_bw_hz_invalid"
            if key == "pfd_ref_bw_hz"
            else "pfd_custom_limit_invalid",
        ) from exc
    if not math.isfinite(value):
        raise RfKeyError(
            f"{key} must be finite",
            key=key,
            code="pfd_ref_bw_hz_invalid"
            if key == "pfd_ref_bw_hz"
            else "pfd_custom_limit_invalid",
        )
    return value


def _parse_pfd_limit_band(params: dict) -> str | None:
    raw = params.get("pfd_limit_band", DEFAULT_PFD_LIMIT_BAND)
    if raw in (None, "", "null", "none"):
        return None
    band = str(raw).strip()
    if band.lower() == "none":
        return None
    if band not in PFD_LIMIT_PRESETS and band != "custom":
        raise RfKeyError(
            f"Unsupported PFD limit band: {raw}",
            key="pfd_limit_band",
            code="pfd_limit_band_invalid",
        )
    return band


def _validate_custom_pfd_limit(value: float, key: str) -> float:
    if value < CUSTOM_PFD_LIMIT_MIN_DBW_M2 or value > CUSTOM_PFD_LIMIT_MAX_DBW_M2:
        raise RfKeyError(
            f"{key} must be between {CUSTOM_PFD_LIMIT_MIN_DBW_M2:g} "
            f"and {CUSTOM_PFD_LIMIT_MAX_DBW_M2:g} dBW/m^2",
            key=key,
            code="pfd_custom_limit_out_of_range",
        )
    return value


def _pfd_checks_for_band(
    band: str | None,
    custom_l0: float | None = None,
    custom_l25: float | None = None,
    custom_ref_bw_hz: float | None = None,
) -> list[dict]:
    """Return the complete PFD mask definition for downstream callers.

    The legacy scalar fields cannot represent conjunctive or shaped masks, so
    keep those fields for compatibility and expose the complete checks here.
    """
    if band in PFD_LIMIT_PRESETS:
        preset = PFD_LIMIT_PRESETS[band]
        checks = preset.get("conjunctive", [preset])
        return [dict(check) for check in checks]
    if band == "custom" and custom_l0 is not None and custom_l25 is not None:
        return [
            {
                "l0": custom_l0,
                "l25": custom_l25,
                "ref_bw_hz": custom_ref_bw_hz,
            }
        ]
    return []


def _parse_pfd_params(
    params: dict,
) -> tuple[bool, str | None, float | None, float | None, float]:
    compute_pfd = _parse_bool(params, "compute_pfd", DEFAULT_COMPUTE_PFD)
    if not compute_pfd:
        return compute_pfd, None, None, None, DEFAULT_PFD_REF_BW_HZ

    pfd_limit_band = _parse_pfd_limit_band(params)
    pfd_ref_bw_hz = _parse_optional_float(params, "pfd_ref_bw_hz")
    if pfd_ref_bw_hz is None:
        pfd_ref_bw_hz = DEFAULT_PFD_REF_BW_HZ
    if pfd_ref_bw_hz <= 0.0:
        raise RfKeyError(
            "pfd_ref_bw_hz must be greater than 0",
            key="pfd_ref_bw_hz",
            code="pfd_ref_bw_hz_out_of_range",
        )

    if pfd_limit_band in PFD_LIMIT_PRESETS:
        preset = PFD_LIMIT_PRESETS[pfd_limit_band]
        if "conjunctive" in preset:
            preset = preset["conjunctive"][0]
        if "shape" in preset:
            return compute_pfd, pfd_limit_band, None, None, preset["ref_bw_hz"]
        return (
            compute_pfd,
            pfd_limit_band,
            preset["l0"],
            preset["l25"],
            preset["ref_bw_hz"],
        )

    if pfd_limit_band == "custom":
        pfd_l0_dbw_m2 = _parse_optional_float(params, "pfd_l0_dbw_m2")
        pfd_l25_dbw_m2 = _parse_optional_float(params, "pfd_l25_dbw_m2")
        if pfd_l0_dbw_m2 is None or pfd_l25_dbw_m2 is None:
            raise RfKeyError(
                "custom PFD limit requires pfd_l0_dbw_m2 and pfd_l25_dbw_m2",
                key="pfd_limit_band",
                code="pfd_custom_limit_invalid",
            )
        pfd_l0_dbw_m2 = _validate_custom_pfd_limit(pfd_l0_dbw_m2, "pfd_l0_dbw_m2")
        pfd_l25_dbw_m2 = _validate_custom_pfd_limit(pfd_l25_dbw_m2, "pfd_l25_dbw_m2")
        return compute_pfd, pfd_limit_band, pfd_l0_dbw_m2, pfd_l25_dbw_m2, pfd_ref_bw_hz

    return compute_pfd, None, None, None, pfd_ref_bw_hz


def _normalize_pointing_mode(value: str | None) -> tuple[str, str | None]:
    if value is None or value == "":
        return "nadir", None
    normalized = {
        "nadir": "nadir",
        "earth_moving": "nadir",
        "earth-moving": "nadir",
        "earth_fixed": "earth_fixed",
        "earth-fixed": "earth_fixed",
        "targeted": "earth_fixed",
    }.get(str(value).strip().lower())
    return (normalized, None) if normalized else ("nadir", "invalid_pointing_mode")


def _normalize_assignment_rule(value: str | None) -> tuple[str, str | None]:
    if value is None or value == "":
        return "highest_elevation", None
    normalized = str(value).strip().lower()
    if normalized in {"highest_elevation", "highest_cn"}:
        return normalized, None
    return "highest_elevation", "invalid_assignment_rule"


def _parse_bounded_float(
    params: dict,
    key: str,
    default: float,
    min_val: float,
    max_val: float,
    error_prefix: str,
) -> tuple[float, str | None]:
    raw = params.get(key)
    if raw is None or raw == "":
        return default, None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return default, f"{error_prefix}_invalid"
    if not math.isfinite(value):
        return default, f"{error_prefix}_invalid"
    if value < min_val or value > max_val:
        return default, f"{error_prefix}_out_of_range"
    return value, None


def _parse_min_elevation_deg(params: dict, default: float) -> tuple[float, str | None]:
    key = (
        "min_elevation_deg"
        if params.get("min_elevation_deg") not in (None, "")
        else "min_el_deg"
    )
    return _parse_bounded_float(params, key, default, 0.0, 90.0, key)


# Ceiling on Earth-Fixed targets in one run (astra-shared#49 / astra-ui-app#157,
# decision D8). One rule for the GUI, the engines and the CLI batch tool; the
# UI form and its run-list upload use the same number.
MAX_EARTH_FIXED_TARGETS = 1_000
MAX_EARTH_FIXED_CELLS = 1_000


def _strict_json_equal(left, right) -> bool:
    """JSON equality that keeps booleans distinct from numbers."""
    if (
        isinstance(left, (int, float))
        and not isinstance(left, bool)
        and isinstance(right, (int, float))
        and not isinstance(right, bool)
    ):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _strict_json_equal(left[key], right[key]) for key in left
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _strict_json_equal(a, b) for a, b in zip(left, right)
        )
    return left == right


def _finite_json_number(value) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if math.isfinite(float(value)) else None
    except OverflowError:
        return None


def _raw_ground_list_nonempty(params: dict, key: str) -> bool:
    """Check source presence before malformed rows can disappear in normalization."""
    encoded = params.get(f"{key}_json")
    if encoded not in (None, ""):
        try:
            selected = json.loads(encoded) if isinstance(encoded, str) else encoded
        except (TypeError, ValueError, RecursionError):
            if key != "targets":
                return False
            selected = params.get(key)
        if key == "targets" and not isinstance(selected, list):
            selected = params.get(key)
    else:
        selected = params.get(key)
    return isinstance(selected, list) and bool(selected)


def _raw_ground_list_count(params: dict, key: str) -> int:
    """Count sent rows before invalid members are removed by normalization."""
    encoded = params.get(f"{key}_json")
    if encoded not in (None, ""):
        try:
            selected = json.loads(encoded) if isinstance(encoded, str) else encoded
        except (TypeError, ValueError, RecursionError):
            if key != "targets":
                return 0
            selected = params.get(key)
        if key == "targets" and not isinstance(selected, list):
            selected = params.get(key)
    else:
        selected = params.get(key)
    return len(selected) if isinstance(selected, list) else 0


def _cell_error_entry(
    code: str,
    *,
    cell_index: int | None = None,
    key: str | None = None,
    value: object = None,
    **context,
) -> dict:
    occurrence = {}
    if cell_index is not None:
        occurrence["cell_index"] = cell_index
    if key is not None:
        occurrence["key"] = key
    return {"code": code, "occurrence": occurrence, "value": value, **context}


def _canonicalize_cells(
    params: dict, errors: list[str], error_entries: list[dict]
) -> tuple[list[dict], bool, list[int]]:
    """Decode cells without raising, returning rows and raw non-empty presence."""
    sources = []
    if "cells_json" in params and params.get("cells_json") not in (None, ""):
        try:
            decoded = params["cells_json"]
            decoded = json.loads(decoded) if isinstance(decoded, str) else decoded
            sources.append([] if decoded is None else decoded)
        except (TypeError, ValueError, RecursionError, json.JSONDecodeError):
            errors.append("invalid_cells_json")
            return [], False, []
    if "cells" in params:
        # JSON null is the empty cell list.
        sources.append([] if params.get("cells") is None else params.get("cells"))

    if len(sources) == 2 and not _strict_json_equal(sources[0], sources[1]):
        errors.append("conflicting_cells_sources")

    canonical_sources: list[tuple[list[dict], list[int]]] = []
    raw_nonempty = bool(sources and isinstance(sources[0], list) and sources[0])
    # Raw equality has already been checked. Validate the selected source once
    # so supplying the same list twice cannot duplicate its occurrences.
    for source in sources[:1]:
        if not isinstance(source, list):
            errors.append("cells_not_list")
            error_entries.append(_cell_error_entry("cells_not_list", value=source))
            continue
        if len(source) > MAX_EARTH_FIXED_CELLS:
            errors.append("cells_too_many")
            error_entries.append(_cell_error_entry("cells_too_many", value=len(source)))
        canonical: list[dict] = []
        source_indices: list[int] = []
        labels: set[str] = set()
        duplicated_labels: set[str] = set()
        for index, row in enumerate(source, start=1):
            if not isinstance(row, dict):
                errors.append("cell_not_object")
                error_entries.append(
                    _cell_error_entry(
                        "cell_not_object", cell_index=index, value=row
                    )
                )
                continue
            raw_label = row.get("label")
            if raw_label is None or raw_label == "":
                label = f"Cell-{index}"
            elif isinstance(raw_label, str):
                label = raw_label
            else:
                errors.append("cell_label_invalid")
                error_entries.append(
                    _cell_error_entry(
                        "cell_label_invalid",
                        cell_index=index,
                        key="label",
                        value=raw_label,
                    )
                )
                # Keep checking this row's independent fields. A synthetic
                # label is only for their messages, not duplicate detection.
                label = f"Cell-{index}"
            if isinstance(raw_label, (str, type(None))) and label in labels and label not in duplicated_labels:
                errors.append("cell_label_duplicate")
                error_entries.append(
                    _cell_error_entry(
                        "cell_label_duplicate",
                        cell_index=index,
                        key="label",
                        value=label,
                        label=label,
                    )
                )
                duplicated_labels.add(label)
            if isinstance(raw_label, (str, type(None))):
                labels.add(label)

            lat = _finite_json_number(row.get("lat"))
            lon = _finite_json_number(row.get("lon"))
            if lat is None:
                errors.append("cell_coordinate_invalid")
                error_entries.append(
                    _cell_error_entry(
                        "cell_coordinate_invalid",
                        cell_index=index,
                        key="lat",
                        value=row.get("lat"),
                        label=label,
                        value_present="lat" in row,
                    )
                )
            if lon is None:
                errors.append("cell_coordinate_invalid")
                error_entries.append(
                    _cell_error_entry(
                        "cell_coordinate_invalid",
                        cell_index=index,
                        key="lon",
                        value=row.get("lon"),
                        label=label,
                        value_present="lon" in row,
                    )
                )
            # Keep malformed rows for the independent colour and mode checks.
            # Their coordinate errors remain in error_entries.
            canonical.append(
                {
                    "label": label,
                    "lat": lat,
                    "lon": lon,
                    "freq_group": row.get("freq_group", 1),
                    "pol": row.get("pol", "A"),
                }
            )
            source_indices.append(index)
        canonical_sources.append((canonical, source_indices))

    canonical, indices = canonical_sources[0] if canonical_sources else ([], [])
    return canonical, raw_nonempty, indices


def _parse_cell_lattice(
    params: dict, errors: list[str], *, check_cell_lattice: bool
) -> object:
    if "cell_lattice" not in params or params.get("cell_lattice") is None:
        return None
    value = params.get("cell_lattice")
    if not isinstance(value, dict):
        if check_cell_lattice:
            errors.append("cell_lattice_not_object")
            return None
        # The editor owns this metadata. Engine requests carry it unchanged,
        # including stale values, and never validate it at this boundary.
        return value
    return dict(value)


def _parse_dwell_s(params: dict, errors: list[str]) -> float:
    if "dwell_s" not in params:
        return 0.001
    raw = params.get("dwell_s")
    value = _finite_json_number(raw)
    if value is None:
        errors.append("dwell_s_invalid")
        return 0.001
    value_f = float(value)
    if value_f <= 0.0 or value_f > 86_400.0:
        errors.append("dwell_s_invalid")
        return 0.001
    return value_f


def _default_beam_hopping(
    params: dict, active_beam_count: int | None = None
) -> str:
    beam_mode = str(params.get("beam_mode", "single")).strip().lower()
    if beam_mode != "multiple":
        return "off"
    active_count = active_beam_count
    if not isinstance(active_count, int) or isinstance(active_count, bool):
        beams = params.get("beams")
        active_count = len(beams) if isinstance(beams, list) else 0
    return "pre_scheduled" if active_count > 1 else "off"


def _parse_b1_choice(
    params: dict,
    key: str,
    default: str,
    accepted: set[str],
    errors: list[str],
) -> str:
    value = params.get(key, default)
    if not isinstance(value, str) or value not in accepted:
        errors.append(f"{key}_invalid")
        return default
    return value


def _canonicalize_targets(params: dict, errors: list[str]) -> list[dict]:
    """Decode and normalize the two supported target input representations."""
    sources = []
    if "targets_json" in params and params.get("targets_json") not in (None, ""):
        try:
            decoded = params["targets_json"]
            decoded = json.loads(decoded) if isinstance(decoded, str) else decoded
        except (TypeError, ValueError, RecursionError, json.JSONDecodeError):
            errors.append("invalid_targets_json")
        else:
            if isinstance(decoded, list):
                sources.append(decoded)
            else:
                errors.append("targets_not_list")
    if "targets" in params and params.get("targets") is not None:
        sources.append(params.get("targets"))

    canonical_sources = []
    source_errors = []
    for source in sources:
        row_errors = []
        if not isinstance(source, list):
            row_errors.append("targets_not_list")
            canonical_sources.append([])
            source_errors.append(row_errors)
            continue
        if len(source) > MAX_EARTH_FIXED_TARGETS:
            # One error for the whole list, not one per row.
            row_errors.append("targets_too_many")
            canonical_sources.append([])
            source_errors.append(row_errors)
            continue
        used_ids: set[str] = set()
        canonical = []
        for index, row in enumerate(source):
            if not isinstance(row, dict):
                row_errors.append("target_not_object")
                continue
            raw_target_id = row.get("target_id")
            # Treat an explicit JSON null as "not supplied" (auto-generate), not as
            # the literal string "None"; an explicit empty string is still a blank error.
            target_id_supplied = "target_id" in row and raw_target_id is not None
            target_id = str(raw_target_id).strip() if raw_target_id is not None else ""
            if target_id_supplied and not target_id:
                row_errors.append("target_id_blank")
                continue
            if not target_id:
                next_id = index + 1
                target_id = f"target-{next_id}"
                while target_id in used_ids:
                    next_id += 1
                    target_id = f"target-{next_id}"
            if target_id in used_ids:
                row_errors.append("target_id_duplicate")
                continue
            used_ids.add(target_id)
            label = (
                str(row.get("label") or f"Target-{index + 1}").strip()
                or f"Target-{index + 1}"
            )
            # One conversion per field, so each error names its own field.
            try:
                lat = float(row.get("target_lat"))
            except (TypeError, ValueError, OverflowError):
                row_errors.append("target_lat_invalid")
                continue
            try:
                lon = float(row.get("target_lon"))
            except (TypeError, ValueError, OverflowError):
                row_errors.append("target_lon_invalid")
                continue
            try:
                alt = float(row.get("target_alt_km", 0.0) or 0.0)
            except (TypeError, ValueError, OverflowError):
                row_errors.append("target_altitude_unsupported")
                continue
            if not math.isfinite(lat) or not -90.0 <= lat <= 90.0:
                row_errors.append(
                    "target_lat_out_of_range"
                    if math.isfinite(lat)
                    else "target_lat_invalid"
                )
                continue
            if not math.isfinite(lon) or not -180.0 <= lon <= 180.0:
                row_errors.append(
                    "target_lon_out_of_range"
                    if math.isfinite(lon)
                    else "target_lon_invalid"
                )
                continue
            if not math.isfinite(alt) or alt != 0.0:
                row_errors.append("target_altitude_unsupported")
                continue
            canonical.append(
                {
                    "target_id": target_id,
                    "label": label,
                    "target_lat": lat,
                    "target_lon": lon,
                    "target_alt_km": 0.0,
                }
            )
        canonical_sources.append(canonical)
        source_errors.append(row_errors)

    if source_errors:
        errors.extend(source_errors[0])
    if len(sources) == 2 and (
        source_errors[0] or source_errors[1]
        or not _strict_json_equal(canonical_sources[0], canonical_sources[1])
    ):
        errors.append("conflicting_targets_sources")

    return canonical_sources[0] if canonical_sources else []


# =============================================================================
# Unified RF Parameter Parsing
# =============================================================================


def _parse_rf_params(
    params: dict,
    *,
    path_default_min_elevation_deg: float = 5.0,
    attach_earth_fixed_errors: bool = False,
    active_beam_count: int | None = None,
    check_cell_lattice: bool = False,
    coverage_run: bool = False,
) -> dict:
    """Parse RF parameters from any source into a canonical dict.

    Accepts form args, config.json, project files, or HTTP request bodies.
    Callers use the subset they need � unused keys are harmless.
    """
    params, _conversion = convert_rf_block(params)
    stored_pointing_mode, effective_pointing_mode, pointing_error = (
        resolve_pointing_mode(params)
    )
    pointing_mode = effective_pointing_mode or "nadir"
    _reject_nonfinite_rf_inputs(
        params,
        defer_keys=(
            frozenset({"min_elevation_deg", "min_el_deg"})
            if pointing_mode == "earth_fixed"
            else frozenset()
        ),
    )

    if params.get("frequency_ghz") not in (None, "") or params.get("frequency") not in (
        None,
        "",
    ):
        freq_ghz = _get_float(
            params,
            "frequency_ghz",
            _get_float(params, "frequency", 12.0),
            min_val=0.001,
        )
        freq_hz = freq_ghz * 1e9
    else:
        freq_hz = _get_float(
            params, "freq_hz", _get_float(params, "frequency_hz", 12.0e9), min_val=1.0e6
        )

    wavelength_m = 3.0e8 / freq_hz
    aperture_radius_m_raw = params.get("aperture_radius_m")
    if aperture_radius_m_raw in (None, ""):
        aperture_radius_wl = _get_float(params, "aperture_radius_wl", 10.0, min_val=1.0)
        aperture_radius_m = aperture_radius_wl * wavelength_m
    else:
        aperture_radius_m = _get_float(
            params, "aperture_radius_m", 10.0 * wavelength_m, min_val=0.0
        )
        aperture_radius_wl = aperture_radius_m / wavelength_m
    system_noise_temp_k = _get_float(
        params,
        "system_noise_temp_k",
        DEFAULT_SYSTEM_NOISE_TEMP_K,
        min_val=10.0,
        max_val=10000.0,
    )

    bandwidth_hz = _resolve_bandwidth_hz(params)

    logger.debug(
        "[RF] noise_temp_k=%s bandwidth_hz=%s cn_enabled=%s",
        system_noise_temp_k,
        bandwidth_hz,
        bandwidth_hz is not None,
    )

    antenna_model = _normalize_antenna_model(
        _get_str(params, "antenna_model", "gaussian")
    )

    earth_fixed_errors: list[str] = []
    b1_errors: list[str] = []
    b1_error_entries: list[dict] = []
    cells, raw_cells_nonempty, cell_source_indices = _canonicalize_cells(
        params, b1_errors, b1_error_entries
    )
    cell_lattice = _parse_cell_lattice(
        params, b1_errors, check_cell_lattice=check_cell_lattice
    )
    if check_cell_lattice and isinstance(cell_lattice, dict):
        lattice_entries = validate_cell_lattice_inputs(
            cell_lattice,
            # A present JSON null is a failed Part I N_f row; only an absent
            # key takes the default of three.
            n_f=("null" if "freq_reuse_factor" in params
                 and params["freq_reuse_factor"] is None
                 else params.get("freq_reuse_factor", 3)),
            dual_pol=params.get("dual_pol", False),
            single_card=str(params.get("beam_mode", "single")).strip().lower() != "multiple",
        )
        b1_error_entries.extend(lattice_entries)
        b1_errors.extend(entry["code"] for entry in lattice_entries)
    dwell_s = _parse_dwell_s(params, b1_errors)
    if "dwell_s_invalid" in b1_errors:
        b1_error_entries.append(
            _cell_error_entry("dwell_s_invalid", key="dwell_s", value=params.get("dwell_s"))
        )
    beam_hopping = _parse_b1_choice(
        params,
        "beam_hopping",
        _default_beam_hopping(params, active_beam_count),
        {"off", "pre_scheduled"},
        b1_errors,
    )
    illumination_pattern = _parse_b1_choice(
        params,
        "illumination_pattern",
        "interleaved",
        {"interleaved", "consecutive"},
        b1_errors,
    )
    rx_pattern = _parse_b1_choice(
        params,
        "rx_pattern",
        "isotropic",
        {"isotropic", "s465"},
        b1_errors,
    )
    for key in ("beam_hopping", "illumination_pattern", "rx_pattern"):
        if f"{key}_invalid" in b1_errors:
            b1_error_entries.append(
                _cell_error_entry(f"{key}_invalid", key=key, value=params.get(key))
            )
    if pointing_error:
        earth_fixed_errors.append(pointing_error)
        b1_error_entries.append(
            _cell_error_entry(
                pointing_error, key="pointing_mode", value=stored_pointing_mode
            )
        )
    assignment_rule, assignment_error = _normalize_assignment_rule(
        params.get("assignment_rule")
    )
    if assignment_error and not raw_cells_nonempty:
        earth_fixed_errors.append(assignment_error)
    max_steer_deg, max_steer_error = _parse_bounded_float(
        params, "max_steer_deg", 60.0, 0.0, 90.0, "max_steer_deg"
    )
    if max_steer_error:
        earth_fixed_errors.append(max_steer_error)
    min_elevation_deg, min_elevation_error = _parse_min_elevation_deg(
        params, float(path_default_min_elevation_deg)
    )
    if min_elevation_error:
        earth_fixed_errors.append(min_elevation_error)
    for elevation_key in ("min_elevation_deg", "min_el_deg"):
        if params.get(elevation_key) not in (None, ""):
            _, alias_error = _parse_bounded_float(
                params,
                elevation_key,
                float(path_default_min_elevation_deg),
                0.0,
                90.0,
                elevation_key,
            )
            if alias_error and alias_error not in earth_fixed_errors:
                earth_fixed_errors.append(alias_error)
    if "debug_target_reachability" in params:
        earth_fixed_errors.append("debug_target_reachability_not_public")
    targets = _canonicalize_targets(params, earth_fixed_errors)
    raw_targets_nonempty = _raw_ground_list_nonempty(params, "targets")
    if pointing_mode == "earth_fixed" and raw_targets_nonempty and raw_cells_nonempty:
        b1_errors.append("earth_fixed_targets_and_cells")
    raw_assignment_rule = params.get("assignment_rule", "highest_elevation")
    if (
        raw_cells_nonempty
        and not raw_targets_nonempty
        and raw_assignment_rule != "highest_elevation"
    ):
        b1_errors.append("assignment_rule_cells_highest_elevation_only")
        b1_error_entries.append(
            _cell_error_entry(
                "assignment_rule_cells_highest_elevation_only",
                key="assignment_rule",
                value=raw_assignment_rule,
            )
        )
    if raw_cells_nonempty and "pointing_mode" not in params:
        b1_errors.append("cells_pointing_mode_missing")
        b1_error_entries.append(
            _cell_error_entry("cells_pointing_mode_missing", key="pointing_mode")
        )
    if (pointing_mode == "earth_fixed" and not targets and not raw_cells_nonempty
            and "conflicting_targets_sources" not in earth_fixed_errors
            and "conflicting_cells_sources" not in b1_errors
            and not (str(params.get("beam_mode", "single")).strip().lower() == "multiple" and raw_targets_nonempty)):
        earth_fixed_errors.append("earth_fixed_targets_required")
    if pointing_mode == "earth_fixed" and antenna_model == "phased_array":
        earth_fixed_errors.append("earth_fixed_phased_array_unsupported")
    if pointing_mode != "earth_fixed" and not pointing_error:
        earth_fixed_errors = []
        min_elevation_deg = _get_float(
            params,
            "min_elevation_deg"
            if params.get("min_elevation_deg") not in (None, "")
            else "min_el_deg",
            float(path_default_min_elevation_deg),
            min_val=0.0,
            max_val=90.0,
        )

    digital_link = _parse_bool(params, "digital_link", False)
    mcs_selection = _parse_mcs_selection(params)
    # MB-D46/MB-D231: a Coverage run in Earth-fixed beams mode with cells
    # computes capacity_bps from both keys whatever the digital-link setting,
    # so it checks both. Every other run keeps the digital-link rule.
    computes_cell_capacity = (
        coverage_run and pointing_mode == "earth_fixed" and raw_cells_nonempty
    )
    shannon_attenuation_factor = _parse_conditional_number(
        params,
        "shannon_attenuation_factor",
        DEFAULT_SHANNON_ATTENUATION_FACTOR,
        used=computes_cell_capacity or (digital_link and mcs_selection == "auto"),
        valid=lambda value: 0 < value <= 1,
        error="shannon_attenuation_factor must be in (0, 1]",
        code="shannon_attenuation_factor_invalid",
    )
    overhead_percent = _parse_conditional_number(
        params,
        "overhead_percent",
        DEFAULT_OVERHEAD_PERCENT,
        used=computes_cell_capacity or digital_link,
        valid=lambda value: 0 <= value < 50,
        error="overhead_percent must be in [0, 50)",
        code="overhead_percent_invalid",
    )
    modulation = _parse_modulation(params)
    code_rate = _parse_code_rate(params)
    compute_pfd, pfd_limit_band, pfd_l0_dbw_m2, pfd_l25_dbw_m2, pfd_ref_bw_hz = (
        _parse_pfd_params(params)
    )
    pfd_checks = _pfd_checks_for_band(
        pfd_limit_band,
        pfd_l0_dbw_m2,
        pfd_l25_dbw_m2,
        pfd_ref_bw_hz,
    )

    clutter_rf = normalize_clutter_rf(params)

    parsed = {
        "eirp_dbw": _parse_eirp(params),
        "rx_gain_dbi": _get_float(
            params, "rx_gain_dbi", _get_float(params, "rx_gain", DEFAULT_RX_GAIN_DBI)
        ),
        "freq_hz": freq_hz,
        "antenna_model": antenna_model,
        "custom_antenna": _parse_custom_antenna_payload(params),
        "beamwidth_deg": _get_float(
            params, "beamwidth_deg", _get_float(params, "beamwidth", 4.5), min_val=0.1
        ),
        "aperture_radius_wl": aperture_radius_wl,
        "aperture_radius_m": aperture_radius_m,
        "max_gain_dbi": _parse_max_gain_dbi(params, antenna_model),
        "ln_db": _get_float(params, "ln_db", -20.0),
        "ellipticity_ratio": _get_float(
            params, "ellipticity_ratio", 1.0, min_val=1.0, max_val=3.0
        ),
        "num_elements_x": _get_int(params, "num_elements_x", 8, min_val=1, max_val=64),
        "num_elements_y": _get_int(params, "num_elements_y", 8, min_val=1, max_val=64),
        "spacing_wl": _get_float(params, "spacing_wl", 0.5, min_val=0.1, max_val=2.0),
        "element_exponent": _get_float(
            params, "element_exponent", 1.3, min_val=0.0, max_val=3.0
        ),
        "rf_schema_version": clutter_rf["rf_schema_version"],
        "clutter_mode": clutter_rf["clutter_mode"],
        "clutter_percentile": clutter_rf["clutter_percentile"],
        "atmospheric_mode": _get_str(params, "atmospheric_mode", "disable").lower(),
        "availability_percent": _get_float(
            params, "availability_percent", 99.0, min_val=90.0, max_val=99.999
        ),
        "additional_losses_db": _get_float(
            params,
            "additional_losses_db",
            2.0,
            min_val=ADDITIONAL_LOSSES_DB_MIN,
            max_val=ADDITIONAL_LOSSES_DB_MAX,
        ),
        "polarization_loss_db": _get_float(
            params,
            "polarization_loss_db",
            0.0,
            min_val=POLARIZATION_LOSS_DB_MIN,
            max_val=POLARIZATION_LOSS_DB_MAX,
        ),
        "system_noise_temp_k": system_noise_temp_k,
        "bandwidth_hz": bandwidth_hz,
        "digital_link": digital_link,
        "mcs_selection": mcs_selection,
        "modulation": modulation,
        "code_rate": code_rate,
        "shannon_attenuation_factor": shannon_attenuation_factor,
        "overhead_percent": overhead_percent,
        "compute_pfd": compute_pfd,
        "pfd_limit_band": pfd_limit_band,
        "pfd_ref_bw_hz": pfd_ref_bw_hz,
        "pfd_l0_dbw_m2": pfd_l0_dbw_m2,
        "pfd_l25_dbw_m2": pfd_l25_dbw_m2,
        "pfd_checks": pfd_checks,
        "min_el_deg": min_elevation_deg,
        "min_elevation_deg": min_elevation_deg,
        "pointing_mode": pointing_mode,
        "_pointing_mode_error": pointing_error,
        "beam_mode": (params["beam_mode"].strip().lower()
                      if isinstance(params.get("beam_mode"), str)
                      else params.get("beam_mode")),
        "beams": params.get("beams"),
        "freq_reuse_factor": params.get("freq_reuse_factor"),
        "_raw_freq_reuse_factor_present": "freq_reuse_factor" in params,
        "dual_pol": params.get("dual_pol"),
        "_raw_dual_pol_present": "dual_pol" in params,
        "assignment_rule": assignment_rule,
        "max_steer_deg": max_steer_deg,
        "targets": targets,
        "cells": cells,
        "_raw_targets_count": _raw_ground_list_count(params, "targets"),
        "_raw_cells_count": _raw_ground_list_count(params, "cells"),
        "_raw_targets_source_present": "targets" in params or "targets_json" in params,
        "_cell_source_indices": cell_source_indices,
        "cell_lattice": cell_lattice,
        "beam_hopping": beam_hopping,
        "illumination_pattern": illumination_pattern,
        "dwell_s": dwell_s,
        "rx_pattern": rx_pattern,
    }
    # Legacy projects infer per-beam mode from a row pattern when the
    # selector is absent, as the CLI does when hydrating those rows.
    mode = params.get("beam_pattern")
    beams = params.get("beams")
    legacy_rows = isinstance(beams, list) and any(
        isinstance(row, dict) and isinstance(row.get("pattern"), str) and row["pattern"].strip()
        for row in beams
    )
    per_beam_patterns = parsed["beam_mode"] == "multiple" and (
        str(mode).strip().lower() == "per_beam" or (mode is None and legacy_rows)
    )
    if antenna_model == "custom" and not per_beam_patterns:
        parsed["max_gain_dbi"] = resolved_custom_peak(
            parsed["custom_antenna"], parsed["max_gain_dbi"]
        )
    all_structured_errors = list(dict.fromkeys(b1_errors + earth_fixed_errors))
    if all_structured_errors:
        if attach_earth_fixed_errors:
            # Collect mode retains valid rows and reports the structured errors.
            parsed["_earth_fixed_errors"] = all_structured_errors
            parsed["_b1_error_entries"] = b1_error_entries
            return parsed
        raise RfParamParseError(
            "Invalid RF request parameters",
            codes=all_structured_errors,
            entries=b1_error_entries,
        )
    return parsed


_PFD_KEYS = frozenset(
    {
        "compute_pfd",
        "pfd_limit_band",
        "pfd_ref_bw_hz",
        "pfd_l0_dbw_m2",
        "pfd_l25_dbw_m2",
    }
)
# A bad bandwidth key masks the other one only when both are present; drop both
# so the unused alias is not reported as a second, false error.
_COLLECT_RETRY_DROP = {
    "bandwidth_mhz": ("bandwidth_mhz", "bandwidth_hz"),
    "bandwidth_hz": ("bandwidth_mhz", "bandwidth_hz"),
}


def parse_rf_params(
    params: dict,
    *,
    path_default_min_elevation_deg: float = 5.0,
    collect_errors: bool = False,
    active_beam_count: int | None = None,
    check_cell_lattice: bool = False,
    coverage_run: bool = False,
) -> dict:
    """Parse RF parameters and optionally collect key-specific parser errors.

    Normal callers keep the existing exception-based API.  Collected callers
    receive a complete, safe RF dictionary plus ``parser_errors`` so that a
    route can report every invalid key in one typed validation envelope.

    ``coverage_run`` says only whether the caller runs a Coverage analysis.
    With it set, an Earth-fixed request with a non-empty cell list computes
    ``capacity_bps``, so ``shannon_attenuation_factor`` and
    ``overhead_percent`` are checked in every digital-link mode (MB-D46,
    MB-D231). Every other request keeps the digital-link rule.
    """
    if not collect_errors:
        return _parse_rf_params(
            params,
            path_default_min_elevation_deg=path_default_min_elevation_deg,
            active_beam_count=active_beam_count,
            check_cell_lattice=check_cell_lattice,
            coverage_run=coverage_run,
        )

    working = dict(params)
    parser_errors: list[str] = []
    for _ in range(32):
        try:
            parsed = _parse_rf_params(
                working,
                path_default_min_elevation_deg=path_default_min_elevation_deg,
                attach_earth_fixed_errors=True,
                active_beam_count=active_beam_count,
                check_cell_lattice=check_cell_lattice,
                coverage_run=coverage_run,
            )
        except RfKeyError as exc:
            parser_errors.extend(
                code for code in exc.codes if code not in parser_errors
            )
            # Retry only after dropping the key-specific bad value.  Never drop
            # Earth-Fixed inputs: their errors are attached, not raised (R8-S1).
            for key in _COLLECT_RETRY_DROP.get(exc.key, (exc.key,)):
                working.pop(key, None)
            if exc.key in _PFD_KEYS:
                # Parse PFD once: a second pass without the bad key would add a
                # false "requires both limits" error.
                working["compute_pfd"] = False
            continue
        except RfParamParseError as exc:
            # A non key-specific parse error cannot be retried meaningfully.
            parser_errors.extend(
                code for code in exc.codes if code not in parser_errors
            )
            break
        except RfConfigError:
            # RF validation exposed through request parsing must always name a
            # field.  Do not turn a future non-key-specific programming error
            # into a generic, un-actionable route response.
            raise
        else:
            earth_fixed_errors = parsed.pop("_earth_fixed_errors", [])
            b1_error_entries = parsed.pop("_b1_error_entries", [])
            all_errors = list(dict.fromkeys(parser_errors + earth_fixed_errors))
            # Keep the Earth-Fixed parser's established public key while also
            # exposing the clearer name used by the Automatic MCS route.
            parsed["rf_param_errors"] = all_errors
            parsed["parser_errors"] = all_errors
            parsed["rf_param_error_entries"] = b1_error_entries
            return parsed

    if not parser_errors:
        raise RuntimeError(
            "RF parser collection exhausted without a key-specific error"
        )

    # A collected request error still returns a normalized RF dictionary, but
    # only together with the concrete key-specific codes that caused it.
    fallback = _parse_rf_params(
        {"rf_schema_version": 2, "clutter_mode": "disabled"},
        path_default_min_elevation_deg=path_default_min_elevation_deg,
        active_beam_count=active_beam_count,
        check_cell_lattice=check_cell_lattice,
    )
    fallback["rf_param_errors"] = parser_errors
    fallback["parser_errors"] = parser_errors
    fallback["rf_param_error_entries"] = []
    return fallback
