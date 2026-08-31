"""CLI configuration: loading, validation, parameter extraction."""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from astra_shared.custom_antenna_schema import default_custom_antenna, normalize_custom_antenna
from astra_shared.defaults import (
    CLUTTER_LOSS_DB_MAX,
    CLUTTER_LOSS_DB_MIN,
    VALID_CLUTTER_CLASS_IDS,
)
from astra_shared.param_parsing import parse_rf_params
from astra_shared.worldcover import get_geojson_bounding_box, load_city_boundary, load_country_boundary

REPO_ROOT = Path(__file__).resolve().parent
BOUNDARIES_DIR = next(
    (
        p
        for p in [
            REPO_ROOT.parent / "astra-data" / "data" / "boundaries",
            REPO_ROOT.parent / "data" / "data" / "boundaries",
            REPO_ROOT / "data" / "boundaries",
        ]
        if p.exists()
    ),
    REPO_ROOT / "data" / "boundaries",
)
CUSTOM_ANTENNA_PROJECT_FILENAME = "custom_antenna.json"

REQUIRED_SECTIONS = ("constellation", "rf", "analysis")


def load_config(path: str | Path, overrides: list[str] | None = None) -> dict:
    """Load JSON config and apply --set key=value overrides via dotted paths.

    Args:
        path: Path to JSON config file.
        overrides: List of "dotted.key=value" strings.

    Returns:
        Parsed config dict.
    """
    with open(path, encoding="utf-8") as f:
        config = json.load(f)
    _hydrate_custom_antenna_reference(config, Path(path).parent)

    for ov in overrides or []:
        if "=" not in ov:
            raise ValueError(f"Invalid override (missing '='): {ov}")
        key, value = ov.split("=", 1)
        _set_dotted(config, key.strip(), _auto_cast(value.strip()))

    return config


def _hydrate_custom_antenna_reference(config: dict, project_dir: Path) -> None:
    """Resolve the durable, project-local custom antenna payload when present."""
    rf = config.get("rf")
    if not isinstance(rf, dict) or str(rf.get("antenna_model", "")).lower() != "custom":
        return
    if rf.get("custom_antenna_ref") != CUSTOM_ANTENNA_PROJECT_FILENAME:
        return
    pattern_path = project_dir / CUSTOM_ANTENNA_PROJECT_FILENAME
    if not pattern_path.is_file():
        return
    try:
        with open(pattern_path, encoding="utf-8") as handle:
            rf["custom_antenna"] = json.load(handle)
    except (OSError, json.JSONDecodeError):
        rf["custom_antenna"] = default_custom_antenna()


def normalize_config(config: dict) -> dict:
    """Normalize GUI auto-save config to CLI canonical format (in-place).

    Handles format differences between GUI auto-save and CLI-expected config:
    - Copies multibeam params from constellation.geo → analysis.coverage
    - Converts GEO source "live" to "celestrak"

    Idempotent — safe to call on configs already in CLI format.

    Args:
        config: Config dict to normalize (modified in-place).

    Returns:
        The same config dict (for chaining).
    """
    geo = config.get("constellation", {}).get("geo", {})

    # Gap 1: Copy multibeam params from constellation.geo → analysis.coverage
    cov = config.get("analysis", {}).get("coverage")
    if cov is None and config.get("analysis", {}).get("mode") == "coverage":
        config.setdefault("analysis", {})["coverage"] = {}
        cov = config["analysis"]["coverage"]
    if cov is not None and geo.get("multibeam_enabled") and not cov.get("multibeam_enabled"):
        for key in ("multibeam_enabled", "multibeam_bandwidth_mhz", "freq_reuse_factor", "beams", "cinr_floor_db"):
            if key in geo and key not in cov:
                cov[key] = geo[key]

    # Gap 2: GEO source "live" → "celestrak"
    if geo.get("source") == "live":
        geo["source"] = "celestrak"

    rf = config.get("rf")
    if isinstance(rf, dict):
        antenna_model = str(rf.get("antenna_model", "")).strip().lower()
        if "custom_antenna" in rf:
            rf["custom_antenna"] = normalize_custom_antenna(rf.get("custom_antenna"))
        elif antenna_model == "custom":
            rf["custom_antenna"] = default_custom_antenna()

    return config


def _set_dotted(obj: dict, dotted_key: str, value: Any) -> None:
    """Set a value in a nested dict via a dotted path like 'rf.freq_hz'."""
    parts = dotted_key.split(".")
    for part in parts[:-1]:
        if part not in obj or not isinstance(obj[part], dict):
            obj[part] = {}
        obj = obj[part]
    obj[parts[-1]] = value


def _auto_cast(value: str) -> Any:
    """Cast string value to appropriate Python type."""
    if value.lower() == "true":
        return True
    if value.lower() == "false":
        return False
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        pass
    return value


def validate_config(config: dict) -> list[str]:
    """Check required fields, return list of error messages (empty = valid).

    Args:
        config: Loaded config dict.

    Returns:
        List of error strings; empty if valid.
    """
    errors: list[str] = []

    for section in REQUIRED_SECTIONS:
        if section not in config:
            errors.append(f"Missing required section: '{section}'")

    if "constellation" in config:
        c = config["constellation"]
        mode = c.get("mode")
        if mode not in ("synthetic", "live", "fixed", "geo"):
            errors.append(f"constellation.mode must be one of: synthetic, live, fixed, geo (got '{mode}')")
        if mode == "synthetic" and "synthetic" not in c:
            errors.append("constellation.mode is 'synthetic' but no 'synthetic' section")
        if mode == "live" and "live" not in c:
            errors.append("constellation.mode is 'live' but no 'live' section")
        if mode == "fixed" and "fixed" not in c:
            errors.append("constellation.mode is 'fixed' but no 'fixed' section")
        if mode == "geo" and "geo" not in c:
            errors.append("constellation.mode is 'geo' but no 'geo' section")

    if "analysis" in config:
        a = config["analysis"]
        amode = a.get("mode")
        if amode not in ("point", "coverage", "footprint"):
            errors.append(f"analysis.mode must be one of: point, coverage, footprint (got '{amode}')")
        if amode == "point" and "point" not in a:
            errors.append("analysis.mode is 'point' but no 'point' section")
        if amode == "coverage" and "coverage" not in a:
            errors.append("analysis.mode is 'coverage' but no 'coverage' section")
        if amode == "footprint" and "footprint" not in a:
            errors.append("analysis.mode is 'footprint' but no 'footprint' section")

        if amode == "coverage" and isinstance(a.get("coverage"), dict):
            cov = a["coverage"]
            preset_type = cov.get("preset_type", "country")
            if preset_type not in ("country", "city"):
                errors.append(f"analysis.coverage.preset_type must be one of: country, city (got '{preset_type}')")
            if preset_type == "city" and not cov.get("city_preset"):
                errors.append("analysis.coverage.city_preset is required when preset_type is 'city'")

        # Multibeam CINR validation (sub-mode of coverage)
        if amode == "coverage" and a.get("coverage", {}).get("multibeam_enabled"):
            cov = a["coverage"]
            if config.get("constellation", {}).get("mode") != "geo":
                errors.append(
                    "Multibeam CINR requires constellation.mode = 'geo' "
                    f"(got '{config.get('constellation', {}).get('mode')}')"
                )
            beams = cov.get("beams")
            if not beams or not isinstance(beams, list) or len(beams) == 0:
                errors.append("Multibeam CINR requires a non-empty 'beams' list")
            else:
                for i, beam in enumerate(beams):
                    missing = [k for k in ("target_lat", "target_lon", "freq_group") if k not in beam]
                    if missing:
                        errors.append(f"Beam {i}: missing required fields: {', '.join(missing)}")
            fr = cov.get("freq_reuse_factor", 3)
            if not isinstance(fr, int) or fr < 1 or fr > 4:
                errors.append(f"freq_reuse_factor must be int 1-4 (got {fr!r})")
            bw = cov.get("multibeam_bandwidth_mhz", 500)
            if not isinstance(bw, (int, float)) or bw <= 0:
                errors.append(f"multibeam_bandwidth_mhz must be > 0 (got {bw!r})")
            cinr_floor = cov.get("cinr_floor_db", -5)
            if not isinstance(cinr_floor, (int, float)) or cinr_floor > 0 or cinr_floor < -60:
                errors.append(f"cinr_floor_db must be between -60 and 0 (got {cinr_floor!r})")

    # Custom clutter loss values validation
    rf = config.get("rf", {})
    system_noise_temp_k = rf.get("system_noise_temp_k")
    if system_noise_temp_k is not None:
        if not isinstance(system_noise_temp_k, (int, float)):
            errors.append(
                f"rf.system_noise_temp_k must be a number between 10 and 10000 K (got {type(system_noise_temp_k).__name__})"
            )
        elif not math.isfinite(system_noise_temp_k) or system_noise_temp_k < 10 or system_noise_temp_k > 10000:
            errors.append(f"rf.system_noise_temp_k must be between 10 and 10000 K (got {system_noise_temp_k!r})")

    bandwidth_mhz = rf.get("bandwidth_mhz")
    bandwidth_hz = rf.get("bandwidth_hz")
    if bandwidth_mhz is not None:
        if not isinstance(bandwidth_mhz, (int, float)):
            errors.append(f"rf.bandwidth_mhz must be a number > 0 MHz (got {type(bandwidth_mhz).__name__})")
        elif not math.isfinite(bandwidth_mhz) or bandwidth_mhz <= 0:
            errors.append(f"rf.bandwidth_mhz must be > 0 MHz (got {bandwidth_mhz!r})")
    elif bandwidth_hz is not None:
        if not isinstance(bandwidth_hz, (int, float)):
            errors.append(f"rf.bandwidth_hz must be a number > 0 Hz (got {type(bandwidth_hz).__name__})")
        elif not math.isfinite(bandwidth_hz) or bandwidth_hz <= 0:
            errors.append(f"rf.bandwidth_hz must be > 0 Hz (got {bandwidth_hz!r})")
    modulation = rf.get("modulation", "QPSK")
    valid_modulations = {"BPSK", "QPSK", "OQPSK", "8PSK", "16QAM", "64QAM"}
    if str(modulation).upper() not in valid_modulations:
        errors.append(f"rf.modulation must be one of: {', '.join(sorted(valid_modulations))} (got {modulation!r})")

    data_rate_bps = rf.get("data_rate_bps")
    if data_rate_bps not in (None, "", "null"):
        if not isinstance(data_rate_bps, (int, float)):
            errors.append(f"rf.data_rate_bps must be a number > 0 or null (got {type(data_rate_bps).__name__})")
        elif not math.isfinite(data_rate_bps) or data_rate_bps <= 0:
            errors.append(f"rf.data_rate_bps must be > 0 bps (got {data_rate_bps!r})")

    code_rate = rf.get("code_rate", 1.0)
    valid_code_rates = (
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
    valid_code_rate_labels = "1/4, 1/3, 2/5, 1/2, 3/5, 2/3, 3/4, 4/5, 5/6, 8/9, 9/10, 1"
    if code_rate not in (None, "", "null"):
        if not isinstance(code_rate, (int, float)):
            errors.append(f"rf.code_rate must be one of: {valid_code_rate_labels} (got {type(code_rate).__name__})")
        elif not math.isfinite(code_rate) or not any(
            math.isclose(code_rate, allowed, rel_tol=0.0, abs_tol=1.0e-9) for allowed in valid_code_rates
        ):
            errors.append(f"rf.code_rate must be one of: {valid_code_rate_labels} (got {code_rate!r})")

    compute_pfd = rf.get("compute_pfd", True)
    if not isinstance(compute_pfd, bool):
        errors.append(f"rf.compute_pfd must be boolean (got {type(compute_pfd).__name__})")

    pfd_limit_band = rf.get("pfd_limit_band")
    if pfd_limit_band in ("", "none", "null"):
        pfd_limit_band = None
    valid_pfd_bands = {
        None,
        "S-2500-2690-FSS",
        "C-3400-4200-GSO",
        "C-4500-4800-FSS",
        "C-5150-5216-FSS",
        "C-6700-6825-FSS",
        "C-6825-7075-FSS",
        "X-7250-7900-FSS",
        "Ku-10700-11700-GSO",
        "Ku-10700-11700-NGSO-normal",
        "Ka-17700-19300-GSO-or-old-NGSO",
        "Ka-19300-19700-FSS",
        "Ka-27500-27501-FSS",
        "Q-37500-40000-NGSO",
        "Q-37500-40000-GSO",
        "Q-40000-40500-FSS",
        "Q-40500-42000-NGSO",
        "Q-40500-42000-GSO",
        "Q-42000-42500-NGSO",
        "Q-42000-42500-GSO",
        "custom",
    }
    if pfd_limit_band not in valid_pfd_bands:
        allowed = ", ".join(str(b) for b in sorted(valid_pfd_bands - {None}))
        errors.append(f"rf.pfd_limit_band must be one of: none, {allowed} (got {pfd_limit_band!r})")

    pfd_ref_bw_hz = rf.get("pfd_ref_bw_hz", 1.0e6)
    if pfd_ref_bw_hz not in (None, "", "null"):
        if not isinstance(pfd_ref_bw_hz, (int, float)):
            errors.append(f"rf.pfd_ref_bw_hz must be a number > 0 Hz (got {type(pfd_ref_bw_hz).__name__})")
        elif not math.isfinite(pfd_ref_bw_hz) or pfd_ref_bw_hz <= 0:
            errors.append(f"rf.pfd_ref_bw_hz must be > 0 Hz (got {pfd_ref_bw_hz!r})")

    pfd_l0 = rf.get("pfd_l0_dbw_m2")
    pfd_l25 = rf.get("pfd_l25_dbw_m2")
    custom_pfd_min = -200.0
    custom_pfd_max = 0.0
    if compute_pfd and pfd_limit_band == "custom":
        if pfd_l0 in (None, "", "null"):
            errors.append("rf.pfd_l0_dbw_m2 is required when rf.pfd_limit_band is 'custom'")
        if pfd_l25 in (None, "", "null"):
            errors.append("rf.pfd_l25_dbw_m2 is required when rf.pfd_limit_band is 'custom'")
    for key, value in (("pfd_l0_dbw_m2", pfd_l0), ("pfd_l25_dbw_m2", pfd_l25)):
        if value in (None, "", "null"):
            continue
        if not isinstance(value, (int, float)):
            errors.append(f"rf.{key} must be a number (got {type(value).__name__})")
        elif not math.isfinite(value):
            errors.append(f"rf.{key} must be finite (got {value})")
        elif value < custom_pfd_min or value > custom_pfd_max:
            errors.append(f"rf.{key} must be between {custom_pfd_min:g} and {custom_pfd_max:g} dBW/m^2 (got {value!r})")

    clutter_vals = rf.get("clutter_values")
    if clutter_vals is not None:
        if not isinstance(clutter_vals, dict):
            errors.append(f"rf.clutter_values must be a dict (got {type(clutter_vals).__name__})")
        elif len(clutter_vals) > 15:
            errors.append(f"rf.clutter_values has too many entries ({len(clutter_vals)}), max 15")
        else:
            for k, v in clutter_vals.items():
                try:
                    class_id = int(k)
                except (TypeError, ValueError):
                    errors.append(f"rf.clutter_values key '{k}' is not a valid integer")
                    continue
                if class_id not in VALID_CLUTTER_CLASS_IDS:
                    errors.append(f"rf.clutter_values key {class_id} is not a valid WorldCover class ID")
                if not isinstance(v, (int, float)):
                    errors.append(f"rf.clutter_values[{k}] must be a number (got {type(v).__name__})")
                elif not math.isfinite(v):
                    errors.append(f"rf.clutter_values[{k}] must be finite (got {v})")
                elif v < CLUTTER_LOSS_DB_MIN or v > CLUTTER_LOSS_DB_MAX:
                    errors.append(
                        f"rf.clutter_values[{k}] must be {CLUTTER_LOSS_DB_MIN:g}-{CLUTTER_LOSS_DB_MAX:g} dB (got {v})"
                    )

    clutter_fb = rf.get("clutter_fallback")
    if clutter_fb is not None:
        if not isinstance(clutter_fb, (int, float)):
            errors.append(f"rf.clutter_fallback must be a number (got {type(clutter_fb).__name__})")
        elif not math.isfinite(clutter_fb):
            errors.append(f"rf.clutter_fallback must be finite (got {clutter_fb})")
        elif clutter_fb < CLUTTER_LOSS_DB_MIN or clutter_fb > CLUTTER_LOSS_DB_MAX:
            errors.append(
                f"rf.clutter_fallback must be {CLUTTER_LOSS_DB_MIN:g}-{CLUTTER_LOSS_DB_MAX:g} dB (got {clutter_fb})"
            )

    return errors


def extract_rf_params(config: dict) -> dict:
    """Extract canonical RF parameters from config via parse_rf_params.

    Args:
        config: Full config dict (must contain 'rf' section).

    Returns:
        Canonical RF params dict from parse_rf_params().
    """
    return parse_rf_params(config.get("rf", {}))


def extract_constellation_params(config: dict) -> tuple[str, dict]:
    """Extract constellation mode and its mode-specific config section.

    Args:
        config: Full config dict.

    Returns:
        Tuple of (mode_str, mode_specific_dict).
    """
    c = config["constellation"]
    mode = c["mode"]
    return mode, c.get(mode, {})


def extract_analysis_params(config: dict) -> tuple[str, dict]:
    """Extract analysis mode and its mode-specific config section.

    Args:
        config: Full config dict.

    Returns:
        Tuple of (analysis_mode_str, analysis_specific_dict).
    """
    a = config["analysis"]
    mode = a["mode"]
    return mode, a.get(mode, {})


def resolve_bbox(
    analysis_params: dict,
    progress_cb: Any = None,
) -> tuple[float, float, float, float] | None:
    """Resolve country/state or city preset to a bounding box.

    Checks analysis_params for 'preset_type'. City mode uses 'city_preset';
    country mode uses 'country_preset' and optionally 'state_preset'.

    Args:
        analysis_params: The analysis-mode-specific dict (e.g. config["analysis"]["coverage"]).
        progress_cb: Optional progress callback.

    Returns:
        Bounding box tuple or None.
    """
    preset_type = analysis_params.get("preset_type", "country")
    if preset_type == "city":
        city = analysis_params.get("city_preset", "")
        if not city or city == "none":
            return None
        boundary = load_city_boundary(city, BOUNDARIES_DIR, progress_callback=progress_cb)
    else:
        country = analysis_params.get("country_preset", "")
        if not country or country == "none":
            return None

        state = analysis_params.get("state_preset")
        if state and state.lower() in ("none", ""):
            state = None

        boundary = load_country_boundary(country, BOUNDARIES_DIR, progress_callback=progress_cb, state_code=state)
    if boundary is None:
        return None

    bbox = get_geojson_bounding_box(boundary)
    if not bbox:
        return None

    min_lon, min_lat, max_lon, max_lat = bbox
    padding_lat = (max_lat - min_lat) * 0.05
    padding_lon = (max_lon - min_lon) * 0.05

    return (
        min_lon - padding_lon,
        min_lat - padding_lat,
        max_lon + padding_lon,
        max_lat + padding_lat,
    )


def resolve_epoch(config: dict) -> datetime:
    """Parse constellation epoch from config, falling back to now(UTC).

    Looks in the active constellation mode section for an 'epoch' field
    (ISO 8601 string). Falls back to current UTC time.

    Args:
        config: Full config dict.

    Returns:
        datetime with UTC timezone.
    """
    mode, params = extract_constellation_params(config)
    epoch_str = params.get("epoch", "")
    if epoch_str:
        try:
            dt = datetime.fromisoformat(epoch_str)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except (ValueError, TypeError):
            pass
    return datetime.now(timezone.utc)
