"""
settings.py

Single import point for tokens/keys. Prefers settings_private.py, then env vars,
then settings_template.py defaults.
"""

from __future__ import annotations

import os

_CESIUM_ION_DEFAULT = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJqdGkiOiJhN2VkNDM5ZS1jMDk0LTQ3NDItOTM5ZS00MzU3M2M1MTc2ZTkiLCJpZCI6MjU5LCJpYXQiOjE3NjIxODg4MDB9."
    "ZZG574sONzeHxsX8HJMaL_ZiGA3dh_HrOxL7DrKRcd4"
)


def _clean_token(value: str) -> str:
    """Normalize placeholder/empty tokens to an empty string."""
    if not value:
        return ""
    value = value.strip()
    if value.upper().startswith("REPLACE_WITH_CESIUM_TOKEN"):
        return ""
    return value


# Load template defaults
try:
    from settings_template import CESIUM_TOKEN as _TPL_CESIUM_TOKEN
    from settings_template import N2YO_API_KEY as _TPL_N2YO
except Exception:
    _TPL_CESIUM_TOKEN = ""
    _TPL_N2YO = ""

# Load private overrides
try:
    from settings_private import CESIUM_TOKEN as _PRV_CESIUM_TOKEN
    from settings_private import N2YO_API_KEY as _PRV_N2YO
except Exception:
    _PRV_CESIUM_TOKEN = ""
    _PRV_N2YO = ""


def get_cesium_token() -> str:
    return _clean_token(os.getenv("CESIUM_TOKEN") or _PRV_CESIUM_TOKEN or _TPL_CESIUM_TOKEN or _CESIUM_ION_DEFAULT)


def get_n2yo_token() -> str:
    return _clean_token(os.getenv("N2YO_API_KEY") or _PRV_N2YO or _TPL_N2YO or "W2GVDQ-N873EJ-SFWH4Z-5LKN")


def get_live_source_selection_enabled() -> bool:
    """Return False only when the expanded live source UI is explicitly disabled."""
    return os.getenv("LIVE_SOURCE_SELECTION_V2", "1").lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
