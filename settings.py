"""
settings.py

Single import point for tokens/keys. Prefers settings_private.py, then env vars,
then settings_template.py defaults.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

try:
    from flask import has_request_context, session
except Exception:  # pragma: no cover - Flask may be unavailable in CLI-only contexts.
    has_request_context = None
    session = None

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


def _read_user_settings() -> dict:
    """Read per-user token overrides from projects/<user_id>/UserSettings.json."""
    if has_request_context is None or session is None or not has_request_context():
        return {}

    user = session.get("user") if isinstance(session.get("user"), dict) else {}
    user_id = str(user.get("sub") or "").strip()
    if not user_id:
        return {}

    projects_dir = Path(__file__).resolve().parent / "projects"
    settings_path = (projects_dir / user_id / "UserSettings.json").resolve()
    try:
        settings_path.relative_to(projects_dir.resolve())
    except ValueError:
        return {}

    try:
        with settings_path.open(encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}

    return data if isinstance(data, dict) else {}


def _get_user_token(*keys: str) -> str:
    settings = _read_user_settings()
    for key in keys:
        token = _clean_token(str(settings.get(key) or ""))
        if token:
            return token
    return ""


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
    return _clean_token(
        _get_user_token("CESIUM_TOKEN")
        or os.getenv("CESIUM_TOKEN")
        or _PRV_CESIUM_TOKEN
        or _TPL_CESIUM_TOKEN
        or _CESIUM_ION_DEFAULT
    )


def get_n2yo_token() -> str:
    return _clean_token(
        _get_user_token("N2YO_TOKEN", "N2YO_API_KEY")
        or os.getenv("N2YO_API_KEY")
        or _PRV_N2YO
        or _TPL_N2YO
        or "W2GVDQ-N873EJ-SFWH4Z-5LKN"
    )


def get_live_source_selection_enabled() -> bool:
    """Return False only when the expanded live source UI is explicitly disabled."""
    return os.getenv("LIVE_SOURCE_SELECTION_V2", "1").lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
