#!/usr/bin/env python3
"""
config_radio.py

Configuration constants for the Radio engine (astra-radio-engine).
Covers WorldCover clutter configuration, RF parameter fallback defaults,
and ITU-R atmospheric model settings.

Fallback policy:
  DEFAULT_EIRP_DBW and DEFAULT_RX_GAIN_DBI are used only when the caller
  does not supply a value. In the split architecture the UI must always
  send explicit values; these fallbacks guard against missing fields and
  are the authoritative RF defaults for the engine.

  WORLDCOVER_DIR is read from the WORLDCOVER_DIR environment variable so
  the path can differ between dev, staging, and production containers
  without changing code.
"""

from __future__ import annotations

import os
from pathlib import Path

# =============================================================================
# RF Link Budget Fallback Defaults
# Also defined in config_ui.py for form pre-population.
# The Radio engine applies these only when a field is absent from the request.
# =============================================================================

DEFAULT_EIRP_DBW = 70.0       # EIRP = TX Power + TX Gain (40 + 30 dBW)
DEFAULT_RX_GAIN_DBI = 0.0     # Isotropic receiver by default

# =============================================================================
# ITU-R P.618 Atmospheric Model Defaults
# =============================================================================

DEFAULT_ATMOSPHERIC_LOSS_ENABLED = False
DEFAULT_AVAILABILITY_PERCENT = 99.0

# Frequency band atmospheric impact notes (informational / API documentation)
ATMOSPHERIC_IMPACT_NOTES: dict[str, str] = {
    "L-band": "Minimal atmospheric loss (<0.5 dB)",
    "S-band": "Minimal atmospheric loss (<0.5 dB)",
    "X-band": "Moderate rain attenuation (1-5 dB)",
    "Ku-band": "Significant rain attenuation (5-15 dB)",
    "Ka-band": "High rain attenuation (10-30 dB)",
    "Q/V-band": "Very high rain attenuation (>20 dB)",
}

# =============================================================================
# WorldCover Clutter Configuration
# =============================================================================

# Tile directory — override via WORLDCOVER_DIR env var in container deployments
WORLDCOVER_DIR = Path(os.environ.get("WORLDCOVER_DIR", str(Path(__file__).parent / "data/worldcover")))

# S3 base URL for downloading ESA WorldCover tiles on demand
WORLDCOVER_S3_BASE = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map"

# Clutter loss per WorldCover land cover class (dB)
CLUTTER_LOSS_DB: dict[int, float] = {
    10: 3.0,   # Tree cover
    20: 2.0,   # Shrubland
    30: 1.0,   # Grassland
    40: 1.5,   # Cropland
    50: 8.0,   # Built-up
    60: 0.5,   # Bare / sparse vegetation
    70: 0.5,   # Snow & ice
    80: 0.5,   # Permanent water bodies
    90: 2.0,   # Herbaceous wetland
    95: 0.0,   # Mangroves
    100: 0.0,  # Moss & lichen
}

# Fallback clutter loss when land cover class is unknown or tile unavailable
CLUTTER_FALLBACK_DB = 3.0

# Human-readable labels for WorldCover land cover classes
CLUTTER_CLASS_LABELS: dict[int, str] = {
    10: "Tree cover",
    20: "Shrubland",
    30: "Grassland",
    40: "Cropland",
    50: "Built-up",
    60: "Bare / sparse vegetation",
    70: "Snow & ice",
    80: "Permanent water bodies",
    90: "Herbaceous wetland",
    95: "Mangroves",
    100: "Moss & lichen",
}

# Valid WorldCover class IDs — derived from CLUTTER_LOSS_DB, used for input validation
VALID_CLUTTER_CLASS_IDS = frozenset(CLUTTER_LOSS_DB.keys())
