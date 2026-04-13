#!/usr/bin/env python3
"""
satellite_planner.py

NetSim Astra — Satellite Planning & RF Coverage Studio

Combines functionality from:
- orbit_web_ui.py (Synthetic + Point Analysis)
- orbit_web_ui_live.py (Live + Point Analysis)
- SatelliteCovMovingBeamSynthConst.py (Synthetic + Coverage)
- SatelliteCoverageMovBeamLive.py (Live + Coverage)

Features:
- Constellation Mode: Synthetic (user-defined) or Live (N2YO API)
- Analysis Mode: Point Analysis (RSSI plot) or Coverage Prediction (heatmap)
- RF Parameters: TX power, gain, beamwidth, frequency, antenna model
- ESA WorldCover clutter loss integration

Port: 8000
"""

from __future__ import annotations

import csv
import datetime as _dt
import json
import logging
import math
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
import secrets
from pathlib import Path
from urllib.parse import quote as url_quote

import orjson
import numpy as np
from flask import (
    Flask, Response, jsonify, redirect, render_template,
    request, send_from_directory, session, url_for
)
from flask_compress import Compress


from server_common import (
    CoverageDisplayInfo,
    CONSTELLATION_NAMES,
    ProgressState,
    _BROWSER_GRID_FIELDS,
    _extract_config_snapshot,
    _extract_display_info_from_cache,
    _get_constellation_name,
    _load_last_run_config,
    _render_n2yo_error_page,
    _slim_aoi,
    _slim_grid,
    _write_all_footprints_csv,
    _write_footprint_csv,
    compute_elevation,
    distance_3d,
    fast_json_response,
    haversine_km,
    latlon_to_ecef_coverage,
    sanitize_project_name,
    select_best_satellite,
)

from authlib.integrations.flask_client import OAuth
from functools import wraps
from urllib.parse import urlparse


# SGP4 for orbit propagation
try:
    from sgp4.api import WGS72, Satrec, jday
    from sgp4.propagation import gstime

    HAS_SGP4 = True
except ImportError:
    HAS_SGP4 = False
    print("Warning: sgp4 not installed. Install with: pip install sgp4")

# Resolve paths relative to repository root
BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR
USER_MANUAL_DIR = REPO_ROOT.parent / "astra-docs" / "user"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from config_radio import CLUTTER_CLASS_LABELS, CLUTTER_FALLBACK_DB, CLUTTER_LOSS_DB
from config_ui import (
    DEFAULT_COVERAGE_DURATION_H,
    DEFAULT_COVERAGE_STEP_S,
    DEFAULT_EIRP_DBW,
    DEFAULT_RX_GAIN_DBI,
    GEO_ALTITUDE_KM,
    GEO_PRESETS,
    IMPORT_CONFIG_MAX_BYTES,
    INDIA_STATES,
    PROJECT_DOWNLOAD_BLACKLIST,
    USA_STATES,
    MAX_GRID_POINTS,
    MAX_TIMESTEPS,
    MAX_TOTAL_ROWS,
    PORT,
    WORLDCOVER_DIR,
)
from cli_config import normalize_config, validate_config
from coverage_grid import build_coverage_constellation as _build_cov_constellation
from csv_writers import write_coverage_grid_csv
from link_budget import antenna_pattern_db, azimuth_deg, fspl_db
from orbit_propagation import (
    HAS_SGP4,
)
from orbit_propagation import (
    build_geo_constellation as _build_geo_constellation,
)
from orbit_propagation import (
    build_live_constellation as _build_live_constellation,
)
from orbit_propagation import (
    build_synthetic_constellation as _build_synthetic_constellation,
)
from orbit_propagation import (
    ecef_to_geodetic as _ecef_to_geodetic,
)
from orbit_propagation import (
    format_tle as _format_tle,
)
from orbit_propagation import (
    teme_to_ecef as _teme_to_ecef,
)
from orbit_propagation import (
    teme_vel_to_ecef as _teme_vel_to_ecef,
)
from orbit_propagation import (
    write_rf_log_csv as _write_rf_log_csv,
)

# Settings module (optional - falls back to environment variables for CI)
try:
    from settings import get_cesium_token, get_n2yo_token
except ImportError:
    import os

    def get_cesium_token() -> str:
        return os.environ.get("CESIUM_TOKEN", "")

    def get_n2yo_token() -> str:
        return os.environ.get("N2YO_TOKEN", "")


from worldcover import (
    clear_active_bbox,
    clear_clutter_cache,
    clear_tile_cache,
    clutter_loss_db,
    get_geojson_bounding_box,
    load_country_boundary,
    set_active_bbox,
)

# N2YO API for live satellite tracking
try:
    import n2yo_api
    from n2yo_api import RateLimitError

    HAS_N2YO = True
except ImportError:
    HAS_N2YO = False

    # Define dummy RateLimitError so code doesn't fail when N2YO is not available
    class RateLimitError(Exception):
        """Placeholder for N2YO RateLimitError when module not available."""

        def __init__(self, message: str = ""):
            self.message = message

    print("Warning: n2yo_api module not found. Live satellite tracking disabled.")

# CelesTrak API for live satellite TLEs
try:
    import celestrak_api

    HAS_CELESTRAK = True
except ImportError:
    HAS_CELESTRAK = False
    print("Warning: celestrak_api module not found.")

# N2YO API key for coverage mode
N2YO_KEY = get_n2yo_token() if HAS_N2YO else None

# Vectorized RF calculations (optional - for faster coverage computation)
try:
    from rf_vectorized import build_coverage_grid_multi_sat, build_coverage_grid_vectorized

    HAS_VECTORIZED = True
except ImportError:
    HAS_VECTORIZED = False
    print("Note: rf_vectorized module not found. Using scalar implementation.")

# Footprint computation module
try:
    from footprint_computation import (
        compute_all_footprints,
        compute_multibeam_footprints,
        compute_satellite_footprint,
    )

    HAS_FOOTPRINT = True
except ImportError:
    HAS_FOOTPRINT = False
    print("Note: footprint_computation module not found. Footprint mode disabled.")

# HTTP engine client (Phase 14 migration)
from engine_client import (
    radio_footprint as _radio_footprint_http,
    radio_multibeam_cinr as _radio_multibeam_cinr_http,
    USE_ENGINE_HTTP,
)

# =============================================================================
# Flask App Setup
# =============================================================================

APP = Flask(__name__, template_folder="templates", static_folder="static")

APP.config["COMPRESS_MIN_SIZE"] = 500  # Don't compress tiny responses
Compress(APP)

# MUST be set in environment (service + console must match)
APP.secret_key = os.environ.get("FLASK_SECRET")
if not APP.secret_key:
    raise RuntimeError("FLASK_SECRET environment variable is required")

PUBLIC_SCHEME = os.environ.get("PUBLIC_SCHEME", "https").lower()

DEV_AUTH_BYPASS = os.environ.get("DEV_AUTH_BYPASS", "").strip().lower() in {"1", "true", "yes", "on"}
DEV_BYPASS_USER = {
    "sub": os.environ.get("DEV_AUTH_USER_SUB", "dev-local-user"),
    "preferred_username": os.environ.get("DEV_AUTH_USER_NAME", "localdev"),
    "email": os.environ.get("DEV_AUTH_USER_EMAIL", "localdev@localhost"),
    "name": os.environ.get("DEV_AUTH_USER_DISPLAY", "Local Developer"),
    # Convenience display username used in templates (mirrors manage_server pattern)
    "username": os.environ.get("DEV_AUTH_USER_NAME", "localdev"),
}

# PUBLIC_HOST allows overriding the externally-visible base URL (scheme + host).
# When set, we treat the application as running over HTTP for that host.
PUBLIC_HOST = os.environ.get("PUBLIC_HOST", "").strip()

# Determine the externally visible scheme for redirects and cookies.
if PUBLIC_HOST:
    # If PUBLIC_HOST is provided without a scheme (e.g. "10.0.0.5"),
    # assume HTTP; if a scheme is included ("http://10.0.0.5"), use it.
    if "://" in PUBLIC_HOST:
        _parsed_public = urlparse(PUBLIC_HOST)
        EXTERNAL_SCHEME = (_parsed_public.scheme or "http").lower()
    else:
        EXTERNAL_SCHEME = "http"
elif DEV_AUTH_BYPASS:
    EXTERNAL_SCHEME = "http"
else:
    # Default to PUBLIC_SCHEME (usually "https") when no PUBLIC_HOST override.
    EXTERNAL_SCHEME = PUBLIC_SCHEME

from werkzeug.middleware.proxy_fix import ProxyFix
APP.wsgi_app = ProxyFix(APP.wsgi_app, x_for=1, x_proto=1, x_host=1)

APP.config.update(
    SESSION_COOKIE_NAME="satplan_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=(EXTERNAL_SCHEME == "https"),
    SESSION_COOKIE_SAMESITE="None" if EXTERNAL_SCHEME == "https" else "Lax",
    PREFERRED_URL_SCHEME=EXTERNAL_SCHEME,
)


# ========== Keycloak Config ==========
#KEYCLOAK_BASE = f"{PUBLIC_HOST}/auth"
REALM = "Tetcos"
CLIENT_ID = "heatmap-web"
CLIENT_SECRET = os.environ.get("KC_CLIENT_SECRET")

# KEYCLOAK_PUBLIC_BASE determines where the browser is sent for login.
# Resolution order:
#   1) Explicit KEYCLOAK_PUBLIC_BASE env (highest priority)
#   2) PUBLIC_HOST (same host as UI) with "/auth" suffix
#   3) Default hosted Keycloak at netsim-astra.com
_kc_base_env = os.environ.get("KEYCLOAK_PUBLIC_BASE", "").strip().rstrip("/")
if _kc_base_env:
    KEYCLOAK_PUBLIC_BASE = _kc_base_env
elif PUBLIC_HOST:
    if "://" in PUBLIC_HOST:
        _kc_host = PUBLIC_HOST.rstrip("/")
    else:
        _kc_host = f"http://{PUBLIC_HOST.strip('/')}"
    KEYCLOAK_PUBLIC_BASE = f"{_kc_host}/auth"
else:
    KEYCLOAK_PUBLIC_BASE = "https://auth.netsim-astra.com/auth"

ISSUER = f"{KEYCLOAK_PUBLIC_BASE}/realms/{REALM}"

oauth = OAuth(APP)
if DEV_AUTH_BYPASS:
    print("DEV_AUTH_BYPASS enabled (localhost-only). Keycloak login disabled for local development.", flush=True)
else:
    print("ISSUER USED BY FLASK =", ISSUER, flush=True)
    print("METADATA URL =", f"{ISSUER}/.well-known/openid-configuration", flush=True)
    oauth.register(
        name="keycloak",
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        server_metadata_url=f"{ISSUER}/.well-known/openid-configuration",
        client_kwargs={"scope": "openid profile email"},
    )


def _is_local_request_host() -> bool:
    host = (request.host or "").split(":", 1)[0].lower()
    return host in {"127.0.0.1", "localhost"}


def _dev_auth_bypass_active() -> bool:
    return DEV_AUTH_BYPASS and _is_local_request_host()


@APP.before_request
def _inject_dev_user_for_localhost():
    if not DEV_AUTH_BYPASS:
        return None
    if not _is_local_request_host():
        return "DEV_AUTH_BYPASS is restricted to localhost.", 403
    if "user" not in session:
        session["user"] = dict(DEV_BYPASS_USER)
    return None

def _is_safe_next(url):
    if not url:
        return False
    try:
        cur = urlparse(request.host_url)
        tgt = urlparse(url)
        return tgt.scheme in ("http", "https") and tgt.netloc == cur.netloc
    except Exception:
        return False


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if os.environ.get("TESTING") == "1" or _dev_auth_bypass_active():
            return fn(*args, **kwargs)
        if "user" not in session:
            return redirect(url_for("login", next=request.url))
        return fn(*args, **kwargs)
    return wrapper

@APP.get("/health")
def health():
    return jsonify({"status": "ok", "service": "ui-app"})


@APP.route("/login")
def login():
    next_url = request.args.get("next")
    if _is_safe_next(next_url):
        session["next_url"] = next_url

    if _dev_auth_bypass_active():
        session["user"] = dict(DEV_BYPASS_USER)
        return redirect(session.pop("next_url", None) or "/")

    # OIDC nonce (required by some Authlib versions)
    nonce = secrets.token_urlsafe(16)
    session["oidc_nonce"] = nonce

    # Use externally visible scheme so HTTP deployments work when PUBLIC_HOST is set.
    redirect_uri = url_for("callback", _external=True, _scheme=APP.config.get("PREFERRED_URL_SCHEME", "https"))
    # Force Keycloak to prompt for credentials on each login attempt
    # so that after logout the user must log in again.
    return oauth.keycloak.authorize_redirect(redirect_uri, nonce=nonce, prompt="login")


@APP.route("/callback")
def callback():
    if _dev_auth_bypass_active():
        session["user"] = dict(DEV_BYPASS_USER)
        next_url = session.pop("next_url", None)
        if next_url and _is_safe_next(next_url):
            return redirect(next_url)
        return redirect("/")

    token = oauth.keycloak.authorize_access_token()

    # Fetch user info from Keycloak (simplest; avoids parse_id_token nonce issues)
    userinfo_url = f"{ISSUER}/protocol/openid-connect/userinfo"
    userinfo = oauth.keycloak.get(f"{ISSUER}/protocol/openid-connect/userinfo").json()

    # Derive a display username with fallback for null/empty values
    display_name = (userinfo.get("preferred_username") or userinfo.get("name") or "").strip()
    if not display_name:
        display_name = "Tetcos Local User"

    session["token"] = token
    session["user"] = {
        "sub": userinfo.get("sub"),
        "preferred_username": userinfo.get("preferred_username"),
        "email": userinfo.get("email"),
        "name": userinfo.get("name"),
        "username": display_name,
    }

    next_url = session.pop("next_url", None)
    if next_url and _is_safe_next(next_url):
        return redirect(next_url)
    return redirect("/")


@APP.route("/logout")
def logout():
    # Local dev bypass: just clear and reseed dev user (no Keycloak)
    if _dev_auth_bypass_active():
        session.clear()
        session["user"] = dict(DEV_BYPASS_USER)
        return redirect("/")

    # Production: clear local session and go through the normal login
    # flow again. The login() route will call Keycloak with
    # prompt="login", so the user is forced to re-enter credentials.
    session.clear()
    return redirect(url_for("login"))

CESIUM_TOKEN = get_cesium_token()
CESIUM_LOCAL = REPO_ROOT / "Cesium/Build/Cesium"

# =============================================================================
# Coverage Mode - Global State and Constants
# =============================================================================

# Global constellation state for coverage mode
CONSTELLATION_EPOCH: _dt.datetime | None = None
CONSTELLATION_SATS: list[dict] = []
SIM_START_TIME: _dt.datetime | None = None
COVERAGE_AOI: dict | None = None
PRECOMPUTED_TIMESTEPS: list[dict] = []  # Pre-computed timesteps for synthetic playback

# Live coverage session tracking for continuous RF logging
LIVE_SESSION_ACTIVE: bool = False
LIVE_SESSION_START: _dt.datetime | None = None
LIVE_SESSION_DURATION: float = 0.0  # seconds

# Point analysis live session tracking for continuous RF logging
POINT_ANALYSIS_SESSION_ACTIVE: bool = False
POINT_ANALYSIS_SESSION_START: _dt.datetime | None = None
POINT_ANALYSIS_SESSION_DURATION: float = 0.0  # seconds (max 30 min = 1800s)
POINT_ANALYSIS_GROUND: tuple[float, float] | None = None  # (lat, lon)
POINT_ANALYSIS_RF_PARAMS: dict | None = None  # RF parameters for logging

# Satellite Footprint session tracking
FOOTPRINT_SESSION_ACTIVE: bool = False
FOOTPRINT_SESSION_START: _dt.datetime | None = None
FOOTPRINT_SESSION_DURATION: float = 0.0  # seconds
FOOTPRINT_RX_POWER_THRESHOLD: float = -110.0  # dBm
FOOTPRINT_RF_PARAMS: dict = {}  # RF parameters for footprint computation
PRECOMPUTED_FOOTPRINTS: list[dict] = []  # Pre-computed footprints for synthetic playback
MULTIBEAM_FOOTPRINT_DATA: dict | None = None  # Multibeam footprint data (beam contours + CINR grid)

# Saved TLEs for project reproducibility (populated via /store_project_tles)
# Structure: {"satellites": list[dict], "captured_at": str | None}
SAVED_PROJECT_TLES: dict | None = None

# Session TLEs - raw TLEs from most recent API fetch (for frontend to capture and save with project)
SESSION_TLES: dict | None = None  # {captured_at: str, source: str, satellites: list}

# Flag to indicate we're using a saved epoch for TLE reproducibility
# When True, polling endpoints use CONSTELLATION_EPOCH + elapsed instead of datetime.now()
USING_SAVED_EPOCH: bool = False

# Live session replay: accumulate timesteps during live recording
LIVE_SESSION_TIMESTEPS: list[dict] = []  # Accumulated during live recording for replay
CACHED_POLLING_INTERVAL: float = 5.0  # Store polling interval for replay metadata
REPLAY_BOUNDARY: dict | None = None  # Boundary loaded for replay mode
CACHED_RF_PARAMS: dict = {}  # Store RF settings for replay metadata

# Live footprint replay: accumulate timesteps during live footprint recording
LIVE_FOOTPRINT_TIMESTEPS: list[dict] = []  # Accumulated during live footprint recording
CACHED_FOOTPRINT_POLLING_INTERVAL: float = 5.0  # For footprint replay timing
FOOTPRINT_REPLAY_EPOCH: _dt.datetime | None = None  # Epoch for footprint replay timeline

# Currently active project name (set on save/load, cleared on New Project)
ACTIVE_PROJECT_NAME: str | None = None

# Save operation progress tracking
SAVE_PROGRESS: dict = {
    "active": False,
    "messages": [],
    "complete": False,
    "success": False,
    "error": None,
    "result": None,  # Final response data
}
SAVE_LOCK = threading.Lock()

# Ensure WorldCover directory exists
WORLDCOVER_DIR.mkdir(parents=True, exist_ok=True)

# Projects directory for saving/loading configurations
PROJECTS_DIR = REPO_ROOT / "projects"
PROJECTS_DIR.mkdir(parents=True, exist_ok=True)

LAST_RUN_CONFIG_PATH = BASE_DIR / "LastRunConfig.json"

# Working folder name for unsaved/current outputs under each user's projects
CURRENT_PROJECT_FOLDER = "Current"


def get_user_id() -> str:
    """Return current authenticated user's subject identifier from session.

    Raises RuntimeError when no user in session (should be guarded by @login_required).
    """
    if "user" not in session or not session["user"].get("sub"):
        raise RuntimeError("Unauthenticated")
    return str(session["user"]["sub"])


def get_user_projects_base(user_id: str | None = None) -> Path:
    """Return base projects folder for a given user and ensure it exists."""
    if user_id is None:
        user_id = get_user_id()
    base = PROJECTS_DIR / str(user_id)
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_project_dir(project_name: str, user_id: str | None = None) -> Path:
    """Get project folder path from sanitized name under a user's project base."""
    base = get_user_projects_base(user_id)
    safe = sanitize_project_name(project_name)
    return base / safe


def ensure_project_folder(project_name: str, user_id: str | None = None) -> Path:
    """Create project folder if needed for the specified user, return path."""
    folder = get_project_dir(project_name, user_id)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def resolve_output_dir(project_name: str | None = None) -> Path | None:
    """Return an output directory Path for given project name scoped to current user.

    If `project_name` is None, uses `ACTIVE_PROJECT_NAME`. Returns `None` when
    no project is active or the request is unauthenticated.
    """
    # If an explicit project name is provided, return that project folder (scoped to user)
    if project_name:
        try:
            user_id = get_user_id()
        except RuntimeError:
            return None
        return ensure_project_folder(project_name, user_id=user_id)

    # No explicit project: use active project if set, otherwise use the user's Current folder
    try:
        user_id = get_user_id()
    except RuntimeError:
        return None

    target_name = ACTIVE_PROJECT_NAME if ACTIVE_PROJECT_NAME else CURRENT_PROJECT_FOLDER
    return ensure_project_folder(target_name, user_id=user_id)
    # Always write to the "current" folder for the user, even when a specific project is active, to ensure a consistent location for simulation outputs.
    #return ensure_project_folder(CURRENT_PROJECT_FOLDER, user_id=user_id)


@APP.route("/user_files/<project_name>/<path:filename>")
@login_required
def user_files(project_name: str, filename: str):
    """Serve files from a user's project folder with path traversal protection."""
    try:
        user_id = get_user_id()
    except RuntimeError:
        return redirect(url_for("login", next=request.url))

    folder = get_project_dir(project_name, user_id)
    requested = (folder / filename).resolve()
    if not str(requested).startswith(str(folder.resolve())):
        return "Forbidden", 403
    if not requested.exists():
        return "Not found", 404
    # send_from_directory expects the directory and filename relative to it.
    # Use as_attachment=True so JSON and other files download instead of
    # opening inline in a new tab.
    return send_from_directory(str(folder), filename, as_attachment=True)


# Country boundaries directory
BOUNDARIES_DIR = REPO_ROOT / "data/boundaries"
BOUNDARIES_DIR.mkdir(parents=True, exist_ok=True)

# Country presets for coverage analysis
# Country presets - center coordinates and step size only
# Grid extent is auto-calculated from boundary GeoJSON bbox
COUNTRY_PRESETS = {
    "japan": {"lat": 36.2, "lon": 138.2, "step_km": 25},
    "india": {"lat": 20.5937, "lon": 78.9629, "step_km": 25},
    "usa":{"lat": 39.8283, "lon": -98.5795, "step_km": 50},
}

COUNTRY_DISPLAY_NAMES = {
    "japan": "Japan",
    "india": "India",
    "usa": "USA",
}

# =============================================================================
# Response Slimming, Progress State, display helpers — imported from server_common
# =============================================================================

# Global progress state instance
PROGRESS = ProgressState(
    messages=[],
    complete=False,
    error=None,
    prepared_payload=None,
    prepared_boundary=None,
    prepared_view_data=None,
    message="",
    percent=0,
)


# =============================================================================
# Parameter Parsing Helpers (imported from param_parsing.py)
# =============================================================================
from param_parsing import _get_float, _get_int, _get_str, _parse_eirp, parse_rf_params

# =============================================================================
# TLE Generation and Orbit Propagation - MOVED TO orbit_propagation.py
# =============================================================================
# Functions imported from orbit_propagation.py:
# - _checksum, _format_tle, _teme_to_ecef, _teme_vel_to_ecef, _ecef_to_geodetic
# - _build_synthetic_constellation, _build_live_constellation, _write_rf_log_csv


# =============================================================================
# Coverage Mode - WorldCover Clutter Functions (imported from worldcover.py)
# =============================================================================
# Functions imported from worldcover.py:
# - clutter_loss_db, clear_clutter_cache, clear_tile_cache, load_country_boundary


# =============================================================================
# Coverage Mode - Constellation and Grid Building
# =============================================================================


def build_coverage_constellation(
    planes: int,
    sats_per_plane: int,
    alt_km: float,
    inc_deg: float,
    raan_spacing_deg: float,
    phase_offset_deg: float,
    constellation_pattern: str = "delta",
    epoch: _dt.datetime | None = None,
) -> list[dict]:
    """
    Build constellation with Satrec objects for coverage mode.
    Thin wrapper: delegates to coverage_grid and sets Flask globals.

    Args:
        constellation_pattern: "delta" (RAAN across 360°) or "star" (RAAN across 180°)
        epoch: Optional epoch for TLE generation. If None, uses current time.
    """
    global CONSTELLATION_EPOCH, CONSTELLATION_SATS

    satellites, resolved_epoch = _build_cov_constellation(
        planes,
        sats_per_plane,
        alt_km,
        inc_deg,
        raan_spacing_deg,
        phase_offset_deg,
        progress=lambda msg: PROGRESS.add_message(msg),
        epoch=epoch,
        constellation_pattern=constellation_pattern,
    )
    CONSTELLATION_EPOCH = resolved_epoch
    CONSTELLATION_SATS = satellites
    return satellites


def build_live_coverage_constellation(
    category_id: int,
    max_sats: int,
    tle_source: str = "celestrak",
    preloaded_tles: list[dict] | None = None,
    saved_epoch: _dt.datetime | None = None,
) -> list[dict]:
    """
    Build constellation from live TLEs for coverage mode.
    Fetches TLEs from CelesTrak or N2YO and stores Satrec objects in CONSTELLATION_SATS.

    Args:
        category_id: Satellite category ID (52=Starlink, 53=OneWeb, etc.)
        max_sats: Maximum number of satellites to fetch
        tle_source: TLE provider ("celestrak" or "n2yo")
        preloaded_tles: Optional pre-loaded TLEs from saved project (skips API fetch)
        saved_epoch: Optional epoch from saved project (for TLE reproducibility).
                     When provided, satellites are propagated to this time instead of now().

    Returns:
        List of satellite dicts with Satrec objects
    """
    global CONSTELLATION_EPOCH, CONSTELLATION_SATS, SAVED_PROJECT_TLES, SESSION_TLES

    if not HAS_SGP4:
        PROGRESS.add_message("SGP4 module not available")
        return []

    # Track whether we're using fresh TLEs (for session storage)
    using_fresh_tles = False

    # Use preloaded TLEs if provided (from saved project)
    if preloaded_tles:
        PROGRESS.add_message(f"Using {len(preloaded_tles)} saved TLEs from project file...")
        tles = preloaded_tles[:max_sats]  # Respect max_sats limit
        # Clear SAVED_PROJECT_TLES after use to prevent stale data
        SAVED_PROJECT_TLES = None
    else:
        using_fresh_tles = True
        # Select TLE provider (no automatic fallback - show clear error messages)
        if tle_source == "celestrak":
            if not HAS_CELESTRAK:
                PROGRESS.add_message(
                    "ERROR: CelesTrak module not installed. Please use N2YO or install celestrak_api.py."
                )
                return []
            provider = celestrak_api
            provider_name = "CelesTrak"
        elif tle_source == "n2yo":
            if not HAS_N2YO:
                PROGRESS.add_message("ERROR: N2YO module not installed. Please use CelesTrak or install n2yo_api.py.")
                return []
            # Check for API key
            if not N2YO_KEY:
                PROGRESS.add_message("ERROR: N2YO requires an API key. Configure in Settings or use CelesTrak instead.")
                return []
            provider = n2yo_api
            provider_name = "N2YO"
        else:
            PROGRESS.add_message(f"ERROR: Unknown TLE source: {tle_source}. Use 'celestrak' or 'n2yo'.")
            return []

        # Fetch TLEs
        PROGRESS.add_message(f"Fetching TLEs from {provider_name} (category {category_id}, max {max_sats})...")
        try:
            tles = provider.get_constellation_tles(category_id, limit=max_sats, progress_callback=PROGRESS.add_message)
        except RateLimitError as e:
            PROGRESS.add_message(f"ERROR: {provider_name} rate limited. {e.message}. Wait a few minutes and try again.")
            return []
        except ConnectionError as e:
            PROGRESS.add_message(f"ERROR: Cannot connect to {provider_name}. Check your internet connection. ({e})")
            return []
        except TimeoutError as e:
            PROGRESS.add_message(f"ERROR: {provider_name} request timed out. Try again later. ({e})")
            return []
        except Exception as e:
            error_msg = str(e)
            if "rate" in error_msg.lower() or "limit" in error_msg.lower():
                PROGRESS.add_message(f"ERROR: {provider_name} rate limited. Wait a few minutes and try again.")
            elif "timeout" in error_msg.lower():
                PROGRESS.add_message(f"ERROR: {provider_name} request timed out. Try again later.")
            elif "connection" in error_msg.lower() or "network" in error_msg.lower():
                PROGRESS.add_message(f"ERROR: Cannot connect to {provider_name}. Check your internet connection.")
            else:
                PROGRESS.add_message(f"ERROR: {provider_name} API failed: {e}")
            return []

    if not tles:
        PROGRESS.add_message(f"No TLEs found for category {category_id}")
        return []

    # Store fresh TLEs for frontend to capture and save with project
    if using_fresh_tles:
        SESSION_TLES = {
            "captured_at": _dt.datetime.now(_dt.timezone.utc).isoformat().replace("+00:00", "Z"),
            "source": tle_source,
            "satellites": tles[:max_sats],  # Store only the TLEs we're using
        }
        PROGRESS.add_message(f"Stored {len(SESSION_TLES['satellites'])} TLEs for project reproducibility")

    PROGRESS.add_message(f"{'Using' if preloaded_tles else 'Fetched'} {len(tles)} TLEs, building satellite objects...")

    # Set epoch: use saved_epoch for reproducibility, otherwise current time
    global USING_SAVED_EPOCH
    if saved_epoch:
        epoch = saved_epoch
        USING_SAVED_EPOCH = True
        PROGRESS.add_message(f"Using saved epoch for reproducibility: {epoch.isoformat()}")
    else:
        epoch = _dt.datetime.now(_dt.timezone.utc)
        USING_SAVED_EPOCH = False
    CONSTELLATION_EPOCH = epoch

    # Build Satrec objects
    satellites = []
    for tle_info in tles:
        norad_id = tle_info["norad_id"]
        satname = tle_info["satname"]
        line1 = tle_info["line1"]
        line2 = tle_info["line2"]

        try:
            satrec = Satrec.twoline2rv(line1, line2, WGS72)
        except Exception:
            continue  # Skip satellites with invalid TLEs

        satellites.append(
            {
                "id": satname,
                "satnum": norad_id,
                "satrec": satrec,
                "base_raan_deg": 0.0,  # Not used for live satellites
            }
        )

    CONSTELLATION_SATS = satellites
    PROGRESS.add_message(f"Built {len(satellites)} satellite objects for coverage")
    return satellites


def build_geo_coverage_constellation(
    satellites: list[dict],
    epoch: _dt.datetime | None = None,
) -> list[dict]:
    """
    Build GEO/IGSO constellation from longitude slot definitions for coverage mode.
    Stores satellites in global CONSTELLATION_SATS for polling.

    Args:
        satellites: List of satellite definitions, each with:
            - lon: Longitude slot in degrees (-180 to 180)
            - inc: Inclination in degrees (0 for true GEO, >0 for IGSO)
            - name: Satellite name/identifier
        epoch: Optional epoch for TLE generation. If None, uses current time.

    Returns:
        List of satellite dicts with Satrec objects
    """
    global CONSTELLATION_EPOCH, CONSTELLATION_SATS

    if not HAS_SGP4:
        return []

    if not satellites:
        PROGRESS.add_message("No GEO satellites defined")
        return []

    if epoch is None:
        epoch = _dt.datetime.now(_dt.timezone.utc)
    CONSTELLATION_EPOCH = epoch

    # GEO mean motion (sidereal day)
    geo_mean_motion = 1.0027379093  # rev/day

    # Calculate GMST at epoch (in degrees) for GEO longitude positioning
    jd_epoch, fr_epoch = jday(
        epoch.year, epoch.month, epoch.day, epoch.hour, epoch.minute, epoch.second + epoch.microsecond * 1e-6
    )
    gmst_rad = gstime(jd_epoch + fr_epoch)
    gmst_deg = math.degrees(gmst_rad)

    constellation_sats = []
    for idx, sat_def in enumerate(satellites):
        lon_deg = float(sat_def.get("lon", 0.0))
        inc_deg = float(sat_def.get("inc", 0.0))
        sat_name = sat_def.get("name", f"GEO-{idx + 1}")

        # Clamp inclination to valid IGSO range (0-15 degrees)
        inc_deg = max(0.0, min(15.0, inc_deg))

        # For GEO satellites: RAAN = desired_longitude + GMST
        # This places the satellite at the correct subsatellite longitude
        raan_deg = (lon_deg + gmst_deg) % 360.0
        mean_anom_deg = 0.0
        satnum = 90000 + idx

        line1, line2 = _format_tle(
            satnum=satnum,
            epoch=epoch,
            inc_deg=inc_deg,
            raan_deg=raan_deg,
            mean_anom_deg=mean_anom_deg,
            mean_motion_rev_per_day=geo_mean_motion,
        )

        try:
            satrec = Satrec.twoline2rv(line1, line2, WGS72)
        except Exception as e:
            PROGRESS.add_message(f"Warning: Failed to create GEO satellite {sat_name}: {e}")
            continue

        constellation_sats.append(
            {
                "id": sat_name,
                "satnum": satnum,
                "satrec": satrec,
                "base_raan_deg": raan_deg,
                "lon_slot": lon_deg,
                "inclination": inc_deg,
            }
        )

    CONSTELLATION_SATS = constellation_sats
    PROGRESS.add_message(f"Built {len(constellation_sats)} GEO satellites for coverage")
    return constellation_sats


def propagate_satellite_positions(sim_time: _dt.datetime, satellites: list[dict] | None = None) -> list[dict]:
    """Propagate all constellation satellites to given simulation time.

    Args:
        sim_time: Target simulation datetime.
        satellites: List of satellite dicts with 'satrec' objects.
            If None, falls back to global CONSTELLATION_SATS.
    """
    sats = satellites if satellites is not None else CONSTELLATION_SATS
    if not sats:
        return []

    # Ensure sim_time is UTC-aware for consistent propagation
    if sim_time.tzinfo is None:
        sim_time = sim_time.replace(tzinfo=_dt.timezone.utc)

    jd, fr = jday(
        sim_time.year,
        sim_time.month,
        sim_time.day,
        sim_time.hour,
        sim_time.minute,
        sim_time.second + sim_time.microsecond * 1e-6,
    )

    results = []
    for sat_info in sats:
        satrec = sat_info["satrec"]
        e, r_teme, v_teme = satrec.sgp4(jd, fr)

        if e != 0:
            continue

        xe, ye, ze = _teme_to_ecef(r_teme[0], r_teme[1], r_teme[2], jd + fr)
        vxe, vye, vze = _teme_vel_to_ecef(v_teme[0], v_teme[1], v_teme[2], jd + fr)
        lat, lon, alt_m = _ecef_to_geodetic(xe * 1000, ye * 1000, ze * 1000)

        results.append(
            {
                "name": sat_info["id"],
                "id": sat_info["satnum"],
                "lat": lat,
                "lon": lon,
                "alt_km": alt_m / 1000.0,
                # ECEF position in meters (for Doppler calculation)
                "ecef_x": xe * 1000.0,
                "ecef_y": ye * 1000.0,
                "ecef_z": ze * 1000.0,
                # ECEF velocity in m/s (for Doppler calculation)
                "vel_x": vxe * 1000.0,
                "vel_y": vye * 1000.0,
                "vel_z": vze * 1000.0,
            }
        )

    return results


def build_coverage_grid(
    center_lat: float,
    center_lon: float,
    step_km: float,
    satellites: list[dict],
    eirp_dbw: float,
    rx_gain_dbi: float,
    beamwidth_deg: float,
    frequency_hz: float,
    radius_km: float | None = None,
    bbox: tuple[float, float, float, float] | None = None,
    aperture_radius_m: float | None = None,
    min_el_deg: float = 10.0,
    silent: bool = False,
    antenna_model: str = "gaussian",
    max_gain_dbi: float = 30.0,
    ln_db: float = -20.0,
    ellipticity_ratio: float = 1.0,
    clutter_enable: bool = True,
    clutter_values: dict[int, float] | None = None,
    clutter_fallback: float | None = None,
    atmospheric_mode: str = "disable",
    availability_percent: float = 99.0,
    aperture_radius_wl: float = 10.0,
    num_elements_x: int = 8,
    num_elements_y: int = 8,
    spacing_wl: float = 0.5,
    element_exponent: float = 1.3,
    additional_losses_db: float = 0.0,
    polarization_loss_db: float = 0.0,
) -> tuple[list[dict], dict]:
    """Build coverage grid with per-point satellite selection.

    Selects the best satellite (highest RSSI) independently for each grid point.
    Uses vectorized NumPy implementation for performance.

    Args:
        center_lat, center_lon: Grid center (used for span-based grid or as fallback)
        step_km: Grid step size in km
        satellites: List of satellite dicts with keys:
            lat, lon, alt_km, and optionally vel_x, vel_y, vel_z
        eirp_dbw: Effective Isotropic Radiated Power in dBW
        rx_gain_dbi: Receiver antenna gain in dBi
        beamwidth_deg, frequency_hz: RF parameters
        radius_km: Half-width of grid in km (for manual/custom mode)
        bbox: Bounding box (min_lon, min_lat, max_lon, max_lat) - overrides radius_km
        aperture_radius_m: Aperture radius in meters (for Bessel model)
        min_el_deg: Minimum elevation angle in degrees
        silent: If True, suppress progress messages (used in temporal mode where
            outer loop reports overall progress)
        antenna_model: Antenna pattern model (gaussian, bessel, or itu_s672)
        max_gain_dbi: Maximum gain for ITU-R S.672 model
        ln_db: Near sidelobe level for ITU-R S.672 model (-20 or -25 dB)
        ellipticity_ratio: Ellipticity ratio (z) for ITU-R S.672 model

    Returns:
        points: List of dicts with lat, lon, sat_id, sat_lat, sat_lon, sat_alt,
            rx (RSSI), and other RF parameters.
        bounds: Dict with grid metadata (west, south, east, north, latSteps, lonSteps)
    """
    if not satellites:
        return [], {}

    if not HAS_VECTORIZED:
        raise RuntimeError("rf_vectorized module required for coverage grid computation")

    # Only report progress if not in silent mode (temporal mode uses outer loop progress)
    if silent:
        progress_cb = None
    else:
        sat_label = "single-sat" if len(satellites) == 1 else f"{len(satellites)} satellites"

        def progress_cb(pct):
            PROGRESS.add_message(f"Building coverage grid ({sat_label})... {pct}%")

    if clutter_enable:
        _cv = clutter_values
        _cf = clutter_fallback

        def clutter_func(lat, lon):
            return clutter_loss_db(lat, lon, 0, loss_table=_cv, fallback_db=_cf)
    else:
        clutter_func = None

    if not silent:
        if clutter_func is not None:
            PROGRESS.add_message("Computing clutter losses (WorldCover)...")
        if atmospheric_mode == "enable":
            PROGRESS.add_message("Atmospheric losses enabled (ITU-R P.618)...")

    return build_coverage_grid_multi_sat(
        satellites=satellites,
        center_lat=center_lat,
        center_lon=center_lon,
        span_km=radius_km if radius_km else 500,
        step_km=step_km,
        bbox=bbox,
        eirp_dbw=eirp_dbw,
        rx_gain_dbi=rx_gain_dbi,
        beamwidth_deg=beamwidth_deg,
        freq_hz=frequency_hz,
        min_el_deg=min_el_deg,
        antenna_model=antenna_model,
        aperture_radius_m=aperture_radius_m,
        clutter_func=clutter_func,
        progress_callback=progress_cb,
        max_gain_dbi=max_gain_dbi,
        ln_db=ln_db,
        ellipticity_ratio=ellipticity_ratio,
        atmospheric_mode=atmospheric_mode,
        availability_percent=availability_percent,
        aperture_radius_wl=aperture_radius_wl,
        num_elements_x=num_elements_x,
        num_elements_y=num_elements_y,
        spacing_wl=spacing_wl,
        element_exponent=element_exponent,
        additional_losses_db=additional_losses_db,
        polarization_loss_db=polarization_loss_db,
    )


def build_na_grid(
    center_lat: float,
    center_lon: float,
    step_km: float,
    radius_km: float | None = None,
    bbox: tuple[float, float, float, float] | None = None,
) -> tuple[list[dict], dict]:
    """
    Build grid with N/A values when no satellite is visible.

    Generates grid coordinates with N/A marker values for RF fields.
    Used to preserve time series continuity when no satellite meets
    minimum elevation criteria.

    N/A Marker Values:
        - sat_id: "NO_VISIBLE_SAT"
        - sat_lat, sat_lon: -999.0, sat_alt: -1.0
        - distance_km: -1
        - elevation_deg, azimuth_deg, off_axis_deg: -999
        - fspl, pattern_db, clutter, doppler_hz: 0
        - rx (received_power): -999
    """
    lat_km_to_deg = 1.0 / 110.574
    lon_km_to_deg = 1.0 / (111.320 * math.cos(math.radians(center_lat)) + 1e-6)

    if bbox is not None:
        lon_start, lat_start, lon_end, lat_end = bbox
    else:
        span_km = radius_km if radius_km else 500
        lat_start = center_lat - span_km * lat_km_to_deg
        lon_start = center_lon - span_km * lon_km_to_deg
        lat_end = center_lat + span_km * lat_km_to_deg
        lon_end = center_lon + span_km * lon_km_to_deg

    lat_steps = int((lat_end - lat_start) / (step_km * lat_km_to_deg)) + 1
    lon_steps = int((lon_end - lon_start) / (step_km * lon_km_to_deg)) + 1

    # Limit to MAX_GRID_POINTS
    total_pts = lat_steps * lon_steps
    if total_pts > MAX_GRID_POINTS:
        original_step = step_km
        area_deg2 = (lat_end - lat_start) * (lon_end - lon_start)
        target_step_deg = math.sqrt(area_deg2 / MAX_GRID_POINTS)
        step_km = max(step_km, target_step_deg / lat_km_to_deg)
        lat_steps = int((lat_end - lat_start) / (step_km * lat_km_to_deg)) + 1
        lon_steps = int((lon_end - lon_start) / (step_km * lon_km_to_deg)) + 1
        new_total = lat_steps * lon_steps
        PROGRESS.add_message(
            f"Grid points ({total_pts:,}) exceeds limit of {MAX_GRID_POINTS:,}. Step size adjusted from {original_step:.2f} km to {step_km:.2f} km ({new_total:,} points)."
        )

    bounds = {
        "west": lon_start,
        "south": lat_start,
        "east": lon_end,
        "north": lat_end,
        "latSteps": lat_steps,
        "lonSteps": lon_steps,
    }

    points = []
    for i in range(lat_steps):
        lat = lat_start + i * step_km * lat_km_to_deg
        for j in range(lon_steps):
            lon = lon_start + j * step_km * lon_km_to_deg
            points.append(
                {
                    "lat": lat,
                    "lon": lon,
                    "sat_id": "NO_VISIBLE_SAT",
                    "sat_lat": -999.0,
                    "sat_lon": -999.0,
                    "sat_alt": -1.0,
                    "distance_km": -1,
                    "elevation_deg": -999,
                    "azimuth_deg": -999,
                    "off_axis_deg": -999,
                    "fspl": 0,
                    "pattern_db": 0,
                    "clutter": 0,
                    "rx": -999,
                    "doppler_hz": 0,
                }
            )
            if len(points) >= MAX_GRID_POINTS:
                return points, bounds

    return points, bounds


def write_point_analysis_live_csv(
    satellites: list[dict],
    ground_lat: float,
    ground_lon: float,
    time_iso: str,
    out_path: Path,
    rf_params: dict,
    append: bool = True,
) -> None:
    """
    Write point analysis data to CSV for live mode polling.

    Logs all visible satellites at each poll with their RF parameters.

    Args:
        satellites: List of satellite dicts from propagate_satellite_positions()
        ground_lat: Ground station latitude in degrees
        ground_lon: Ground station longitude in degrees
        time_iso: ISO 8601 timestamp string
        out_path: Output CSV file path
        rf_params: Dict of RF parameters (from POINT_ANALYSIS_RF_PARAMS)
        append: If True, append to existing file
    """
    min_el_deg = rf_params.get("min_el_deg", 5.0)
    freq_hz = rf_params.get("freq_hz", 12e9)
    eirp_dbw = rf_params.get("eirp_dbw", 70.0)
    rx_gain_dbi = rf_params.get("rx_gain_dbi", 0.0)
    beamwidth_deg = rf_params.get("beamwidth_deg", 4.5)
    antenna_model = rf_params.get("antenna_model", "gaussian")
    aperture_radius_m = rf_params.get("aperture_radius_m", 1.0)
    max_gain_dbi = rf_params.get("max_gain_dbi", 30.0)
    ln_db = rf_params.get("ln_db", -20.0)
    ellipticity_ratio = rf_params.get("ellipticity_ratio", 1.0)
    num_elements_x = rf_params.get("num_elements_x", 8)
    num_elements_y = rf_params.get("num_elements_y", 8)
    spacing_wl = rf_params.get("spacing_wl", 0.5)
    element_exponent = rf_params.get("element_exponent", 1.3)
    clutter_enable = rf_params.get("clutter_enable", False)
    clutter_db = rf_params.get("clutter_db", 0.0)
    additional_losses_db = rf_params.get("additional_losses_db", 0.0)
    polarization_loss_db = rf_params.get("polarization_loss_db", 0.0)
    headers = [
        "timestamp",
        "sat_name",
        "sat_lat",
        "sat_lon",
        "sat_alt_km",
        "elevation_deg",
        "azimuth_deg",
        "distance_km",
        "fspl_db",
        "off_axis_deg",
        "pattern_db",
        "clutter_db",
        "additional_losses_db",
        "polarization_loss_db",
        "received_power_dbm",
    ]

    mode = "a" if append else "w"
    include_header = not append or not out_path.exists()

    with out_path.open(mode, newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if include_header:
            writer.writerow(headers)

        for sat in satellites:
            # Compute elevation angle
            elev = compute_elevation(ground_lat, ground_lon, sat["lat"], sat["lon"], sat["alt_km"])

            # Skip satellites below minimum elevation
            if elev < min_el_deg:
                continue

            # Calculate distance (km)
            earth_radius_km = 6378.137
            obs_lat_rad = math.radians(ground_lat)
            obs_lon_rad = math.radians(ground_lon)
            sat_lat_rad = math.radians(sat["lat"])
            sat_lon_rad = math.radians(sat["lon"])
            sat_alt_km = sat["alt_km"]

            # Observer ECEF
            gx = earth_radius_km * math.cos(obs_lat_rad) * math.cos(obs_lon_rad)
            gy = earth_radius_km * math.cos(obs_lat_rad) * math.sin(obs_lon_rad)
            gz = earth_radius_km * math.sin(obs_lat_rad)

            # Satellite ECEF
            sat_r = earth_radius_km + sat_alt_km
            sx = sat_r * math.cos(sat_lat_rad) * math.cos(sat_lon_rad)
            sy = sat_r * math.cos(sat_lat_rad) * math.sin(sat_lon_rad)
            sz = sat_r * math.sin(sat_lat_rad)

            distance_km = math.sqrt((sx - gx) ** 2 + (sy - gy) ** 2 + (sz - gz) ** 2)

            # FSPL calculation
            distance_m = distance_km * 1000
            fspl = 20 * math.log10(distance_m) + 20 * math.log10(freq_hz) - 147.55

            # Off-axis angle (satellite boresight = nadir)
            # Vector from satellite to subsatellite point (nadir)
            nadir_x = earth_radius_km * math.cos(sat_lat_rad) * math.cos(sat_lon_rad) - sx
            nadir_y = earth_radius_km * math.cos(sat_lat_rad) * math.sin(sat_lon_rad) - sy
            nadir_z = earth_radius_km * math.sin(sat_lat_rad) - sz

            # Vector from satellite to ground station
            tgt_x = gx - sx
            tgt_y = gy - sy
            tgt_z = gz - sz

            # Angle between vectors
            dot = nadir_x * tgt_x + nadir_y * tgt_y + nadir_z * tgt_z
            mag_nadir = math.sqrt(nadir_x**2 + nadir_y**2 + nadir_z**2)
            mag_tgt = math.sqrt(tgt_x**2 + tgt_y**2 + tgt_z**2)
            if mag_nadir > 0 and mag_tgt > 0:
                cos_angle = max(-1.0, min(1.0, dot / (mag_nadir * mag_tgt)))
                off_axis_deg = math.degrees(math.acos(cos_angle))
            else:
                off_axis_deg = 0.0

            # Normalized antenna pattern (dispatches to selected model)
            # Returns 0 dB at boresight, negative off-axis
            pattern_db = antenna_pattern_db(
                off_axis_deg=off_axis_deg,
                beamwidth_deg=beamwidth_deg,
                antenna_model=antenna_model,
                aperture_radius_m=aperture_radius_m,
                freq_hz=freq_hz,
                max_gain_dbi=max_gain_dbi,
                ln_db=ln_db,
                ellipticity_ratio=ellipticity_ratio,
                num_elements_x=num_elements_x,
                num_elements_y=num_elements_y,
                spacing_wl=spacing_wl,
                element_exponent=element_exponent,
            )

            # Azimuth calculation
            az = azimuth_deg(ground_lat, ground_lon, sat["lat"], sat["lon"], sat_alt_km)

            # Clutter loss (only applied if enabled)
            clutter_applied = clutter_db if clutter_enable else 0.0

            # Total additional losses (implementation, pointing, cable, polarization)
            total_additional_losses = additional_losses_db + polarization_loss_db

            # RSSI (dBm) = EIRP (dBW) + RX_Gain (dBi) + pattern_db - FSPL - Clutter - Additional_Losses + 30 (dBW to dBm)
            received_power_dbm = (
                eirp_dbw + rx_gain_dbi + pattern_db - fspl - clutter_applied - total_additional_losses + 30
            )

            writer.writerow(
                [
                    time_iso,
                    sat["name"],
                    f"{sat['lat']:.6f}",
                    f"{sat['lon']:.6f}",
                    f"{sat_alt_km:.2f}",
                    f"{elev:.2f}",
                    f"{az:.2f}",
                    f"{distance_km:.2f}",
                    f"{fspl:.2f}",
                    f"{off_axis_deg:.2f}",
                    f"{pattern_db:.2f}",
                    f"{clutter_applied:.2f}",
                    f"{additional_losses_db:.2f}",
                    f"{polarization_loss_db:.2f}",
                    f"{received_power_dbm:.2f}",
                ]
            )


def compute_temporal_coverage_grid(
    start_time: _dt.datetime,
    duration_h: float,
    step_s: float,
    center_lat: float,
    center_lon: float,
    radius_km: float | None,
    bbox: tuple[float, float, float, float] | None,
    step_km: float,
    min_el_deg: float,
    eirp_dbw: float,
    rx_gain_dbi: float,
    beamwidth_deg: float,
    frequency_hz: float,
    aperture_radius_m: float | None = None,
    antenna_model: str = "gaussian",
    max_gain_dbi: float = 30.0,
    ln_db: float = -20.0,
    ellipticity_ratio: float = 1.0,
    atmospheric_mode: str = "disable",
    availability_percent: float = 99.0,
    aperture_radius_wl: float = 10.0,
    clutter_enable: bool = True,
    clutter_values: dict[int, float] | None = None,
    clutter_fallback: float | None = None,
    num_elements_x: int = 8,
    num_elements_y: int = 8,
    spacing_wl: float = 0.5,
    element_exponent: float = 1.3,
    additional_losses_db: float = 0.0,
    polarization_loss_db: float = 0.0,
    satellites: list[dict] | None = None,
    progress_cb: callable | None = None,
) -> list[dict]:
    """
    Pre-compute coverage grid across multiple timesteps (synthetic mode).

    Args:
        start_time: Simulation start datetime (CONSTELLATION_EPOCH)
        duration_h: Duration in hours
        step_s: Time step in seconds
        center_lat, center_lon: Grid center coordinates
        radius_km: Grid radius (for manual mode) or None
        bbox: Bounding box (min_lon, min_lat, max_lon, max_lat) for boundary mode
        step_km: Grid step size in km
        min_el_deg: Minimum elevation angle
        eirp_dbw, rx_gain_dbi, beamwidth_deg, frequency_hz: RF parameters
        aperture_radius_m: Aperture radius in meters (for Bessel model)
        antenna_model: Antenna pattern model (gaussian, bessel, or itu_s672)
        max_gain_dbi: Maximum gain for ITU-R S.672 model
        ln_db: Near sidelobe level for ITU-R S.672 model (-20 or -25 dB)
        ellipticity_ratio: Ellipticity ratio (z) for ITU-R S.672 model
        satellites: List of satellite dicts with 'satrec' objects.
            If None, falls back to global CONSTELLATION_SATS via propagate_satellite_positions().
        progress_cb: Callback for progress messages (takes a single str argument).
            If None, falls back to global PROGRESS.add_message().

    Returns:
        List of timestep dicts:
        [{
            "time_iso": "2026-01-14T10:00:00Z",
            "sat": {id, name, lat, lon, alt_km},
            "grid": [{lat, lon, rx, ...}, ...],
            "bounds": {...}
        }, ...]

    Raises:
        ValueError: If timestep count exceeds MAX_TIMESTEPS or estimated rows exceed MAX_TOTAL_ROWS
    """

    # Helper: send progress message via callback or global PROGRESS
    def _progress(msg: str) -> None:
        if progress_cb is not None:
            progress_cb(msg)
        else:
            PROGRESS.add_message(msg)

    # 1. Validate inputs
    total_steps = int(math.ceil(duration_h * 3600 / step_s))
    if total_steps > MAX_TIMESTEPS:
        raise ValueError(f"Too many timesteps ({total_steps}). Max: {MAX_TIMESTEPS}")

    # 2. Estimate CSV size
    if bbox:
        lat_span = bbox[3] - bbox[1]
        lon_span = bbox[2] - bbox[0]
        lat_km_to_deg = 1.0 / 110.574
        lon_km_to_deg = 1.0 / (111.320 * math.cos(math.radians(center_lat)) + 1e-6)
        approx_points = int((lat_span / (step_km * lat_km_to_deg)) * (lon_span / (step_km * lon_km_to_deg)))
    else:
        approx_points = int((2 * (radius_km or 500) / step_km) ** 2)

    approx_points = min(approx_points, MAX_GRID_POINTS)
    estimated_rows = approx_points * total_steps

    if estimated_rows > MAX_TOTAL_ROWS:
        raise ValueError(
            f"Estimated CSV too large ({estimated_rows:,} rows). Max: {MAX_TOTAL_ROWS:,}. Reduce grid size or duration."
        )

    _progress(f"Time-series mode: {total_steps} timesteps, est. {estimated_rows:,} CSV rows")

    # Clear atmospheric cache for new simulation (allows cache reuse within this simulation)
    if atmospheric_mode == "enable":
        try:
            from rf_vectorized import clear_atmospheric_cache

            clear_atmospheric_cache()
        except ImportError:
            pass

    if clutter_enable:
        _progress("Clutter losses enabled (WorldCover terrain data)")
    if atmospheric_mode == "enable":
        _progress("Atmospheric attenuation enabled (ITU-R P.618)")

    # 3. Time loop
    timesteps = []
    for i in range(total_steps):
        # Compute simulation time
        sim_time = start_time + _dt.timedelta(seconds=step_s * i)
        time_iso = sim_time.strftime("%Y-%m-%dT%H:%M:%SZ")

        # Propagate satellites to this time
        all_sats = propagate_satellite_positions(sim_time, satellites=satellites)

        if not all_sats:
            # No satellites available - write N/A grid to preserve time series
            _progress(f"No satellites available at t={i} ({time_iso}), writing N/A values")
            grid, bounds = build_na_grid(
                center_lat, center_lon, step_km, radius_km=radius_km if not bbox else None, bbox=bbox
            )
            timesteps.append(
                {
                    "time_iso": time_iso,
                    "grid": grid,
                    "bounds": bounds,
                    "satellites": [],  # No satellites available
                }
            )
            continue

        # Report progress at start of timestep (cleaner than per-grid progress)
        pct = int(100 * i / total_steps)
        _progress(f"Computing timestep {i + 1}/{total_steps}... {pct}%")

        # Build coverage grid for this timestep
        # Pass all satellites - each grid point will select best satellite independently
        grid, bounds = build_coverage_grid(
            center_lat,
            center_lon,
            step_km,
            satellites=all_sats,  # Pass all satellites for per-point selection
            eirp_dbw=eirp_dbw,
            rx_gain_dbi=rx_gain_dbi,
            beamwidth_deg=beamwidth_deg,
            frequency_hz=frequency_hz,
            radius_km=radius_km if not bbox else None,
            bbox=bbox,
            aperture_radius_m=aperture_radius_m,
            min_el_deg=min_el_deg,  # Pass minimum elevation for filtering
            silent=True,  # Suppress per-grid progress, use outer loop progress instead
            antenna_model=antenna_model,
            max_gain_dbi=max_gain_dbi,
            ln_db=ln_db,
            ellipticity_ratio=ellipticity_ratio,
            atmospheric_mode=atmospheric_mode,
            availability_percent=availability_percent,
            aperture_radius_wl=aperture_radius_wl,
            clutter_enable=clutter_enable,
            clutter_values=clutter_values,
            clutter_fallback=clutter_fallback,
            num_elements_x=num_elements_x,
            num_elements_y=num_elements_y,
            spacing_wl=spacing_wl,
            element_exponent=element_exponent,
            additional_losses_db=additional_losses_db,
            polarization_loss_db=polarization_loss_db,
        )

        # Check if any grid point has a visible satellite
        has_visible = any(pt.get("sat_id") != "NO_VISIBLE_SAT" for pt in grid) if grid else False
        if not has_visible:
            _progress(f"No satellite visible at t={i} ({time_iso}), all points N/A")

        # Store timestep (satellite info is per-grid-point in the grid data)
        timesteps.append(
            {
                "time_iso": time_iso,
                "grid": grid,
                "bounds": bounds,
                "satellites": all_sats,  # All satellite positions for visualization
            }
        )

    # Report completion
    _progress(f"Computing timestep {total_steps}/{total_steps}... 100%")
    return timesteps


# =============================================================================
# Coverage Mode - Live Satellite Functions
# =============================================================================


def find_live_satellites_above(
    lat: float, lon: float, alt_m: float = 0.0, radius_deg: int = 90, category_id: int = 52
) -> list[dict]:
    """Use N2YO /above API to find satellites above the observer."""
    if not N2YO_KEY:
        PROGRESS.add_message("N2YO API key not configured")
        return []

    import requests

    PROGRESS.add_message("Querying N2YO API for live satellites...")
    url = f"https://api.n2yo.com/rest/v1/satellite/above/{lat}/{lon}/{alt_m}/{radius_deg}/{category_id}/&apiKey={N2YO_KEY}"

    try:
        resp = requests.get(url, timeout=8)
        resp.raise_for_status()
        data = resp.json()
        sats = data.get("above", [])
        PROGRESS.add_message(f"Found {len(sats)} satellites above observer location")
        return sats
    except Exception as exc:
        PROGRESS.add_message(f"N2YO request failed: {exc}")
        return []


def compute_live_samples(
    lat: float,
    lon: float,
    min_el_deg: float,
    eirp_dbw: float,
    rx_gain_dbi: float,
    frequency_hz: float,
    category_id: int = 52,
) -> list[dict]:
    """Find live satellites and compute their link budget metrics."""
    sats = find_live_satellites_above(lat, lon, radius_deg=int(90 - min_el_deg), category_id=category_id)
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
        clutter = clutter_loss_db(lat, lon)
        # Pattern = 0 for nadir-pointing (assume on-boresight for simplicity)
        rx_power = eirp_dbw + rx_gain_dbi - path_loss - clutter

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


# =============================================================================
# Antenna Pattern Visualization
# =============================================================================


def _render_antenna_pattern(params: dict) -> str:
    """Render antenna pattern plot using Plotly."""
    # Check if Plotly is available
    try:
        import plotly.graph_objs as go
        from plotly.offline import plot
    except ImportError as exc:
        return f"""<html><body style="background:#0a0f1a;color:#e8f0ff;padding:40px;font-family:Arial;">
            <h3 style='color:#ff6b6b;'>Plotly is not installed</h3>
            <p>Install with: <code>pip install plotly</code></p>
            <p>Error: {exc}</p>
        </body></html>"""

    # Parse parameters
    model = (params.get("model") or "gaussian").lower()
    beamwidth = max(0.1, float(params.get("beamwidth", 4.5) or 4.5))
    aperture_wl = max(1.0, float(params.get("aperture_wl", 10.0) or 10.0))
    freq_ghz = max(0.001, float(params.get("freq", 12.0) or 12.0))
    freq_hz = freq_ghz * 1e9

    # ITU-R S.672 parameters
    max_gain_dbi = float(params.get("max_gain_dbi", 30.0) or 30.0)
    ln_db = float(params.get("ln_db", -20.0) or -20.0)
    ellipticity_ratio = max(1.0, float(params.get("ellipticity_ratio", 1.0) or 1.0))

    # Phased array parameters
    num_elements_x = max(1, int(params.get("num_elements_x", 8) or 8))
    num_elements_y = max(1, int(params.get("num_elements_y", 8) or 8))
    spacing_wl = max(0.1, float(params.get("spacing_wl", 0.5) or 0.5))
    element_exponent = max(0.0, float(params.get("element_exponent", 1.3) or 1.3))
    phi_deg = float(params.get("phi_deg", 0.0) or 0.0)

    # Convert aperture from wavelengths to meters
    c = 3.0e8  # speed of light
    wavelength_m = c / freq_hz
    aperture_m = aperture_wl * wavelength_m

    # Compute pattern data using the existing Python function
    # Calculate normalized antenna pattern (0 dB at boresight)
    angles = []
    gains = []
    for theta in range(-90, 91, 1):
        # antenna_pattern_db returns normalized pattern (0 at boresight)
        pattern = antenna_pattern_db(
            off_axis_deg=abs(theta),
            beamwidth_deg=beamwidth,
            antenna_model=model,
            aperture_radius_m=aperture_m,
            freq_hz=freq_hz,
            max_gain_dbi=max_gain_dbi,
            ln_db=ln_db,
            ellipticity_ratio=ellipticity_ratio,
            phi_deg=phi_deg,
            num_elements_x=num_elements_x,
            num_elements_y=num_elements_y,
            spacing_wl=spacing_wl,
            element_exponent=element_exponent,
        )
        angles.append(theta)
        gains.append(round(pattern, 2))

    # Determine display name
    if model == "itu_s672":
        model_display = "ITU-R S.672 (FSS)"
    elif model == "bessel":
        model_display = "Bessel (TR 38.811)"
    elif model == "phased_array":
        model_display = "Phased Array (URA)"
    else:
        model_display = "Gaussian"

    # Build parameter info string
    if model == "itu_s672":
        param_info = f"Model: {model_display} | Beamwidth: {beamwidth} deg | Gm: {max_gain_dbi} dBi | LN: {ln_db} dB | z: {ellipticity_ratio}"
    elif model == "bessel":
        param_info = f"Model: {model_display} | Beamwidth: {beamwidth} deg | Aperture: {aperture_wl} λ | Frequency: {freq_ghz} GHz"
    elif model == "phased_array":
        param_info = f"Model: {model_display} | Elements: {num_elements_x}×{num_elements_y} | Spacing: {spacing_wl}λ | φ={phi_deg}°"
    else:
        param_info = f"Model: {model_display} | Beamwidth: {beamwidth} deg"

    # Create Plotly figure
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=angles,
            y=gains,
            mode="lines+markers",
            name="Antenna Pattern",
            line={"color": "#00d4ff"},
            marker={"size": 4},
        )
    )

    # Add reference lines
    fig.add_hline(
        y=0, line_dash="dash", line_color="#ff6b6b", annotation_text="0 dB (boresight)", annotation_position="top left"
    )
    fig.add_hline(
        y=-3,
        line_dash="dash",
        line_color="#ffd93d",
        annotation_text="-3 dB (half-power)",
        annotation_position="bottom left",
    )

    # Layout with dark theme
    fig.update_layout(
        title=f"Antenna Pattern - {model_display}",
        xaxis_title="Off-boresight angle (deg)",
        yaxis_title="Normalized Gain (dB)",
        template="plotly_dark",
        height=600,
        xaxis={"showgrid": True, "dtick": 15},
        yaxis={"showgrid": True, "dtick": 10},
        margin={"l": 60, "r": 20, "t": 60, "b": 60},
    )

    # Generate self-contained HTML (includes Plotly.js inline)
    div = plot(fig, include_plotlyjs=True, output_type="div")

    html = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Antenna Pattern - {model_display}</title></head>
<body style="background:#0a0f1a;color:#e8f0ff;font-family:'Segoe UI',Arial,sans-serif;padding:12px;">
  <div style="text-align:center;margin-bottom:10px;font-size:14px;">
    {param_info}
  </div>
  {div}
</body>
</html>"""
    return html


# =============================================================================
# Flask Routes
# =============================================================================


@APP.route("/")
@login_required
def index():
    """Main form page."""
    return render_template("form.html", config={
        "CLUTTER_LOSS_DB": CLUTTER_LOSS_DB,
        "CLUTTER_CLASS_LABELS": CLUTTER_CLASS_LABELS,
        "CLUTTER_FALLBACK_DB": CLUTTER_FALLBACK_DB,
    })


@APP.route("/view")
@login_required
def view():
    """Point analysis viewer (Cesium + RSSI plot)."""
    params = request.args.to_dict()

    # Check for SGP4
    if not HAS_SGP4:
        return "<html><body><h3 style='color:red;'>SGP4 not installed. Run: pip install sgp4</h3></body></html>"

    # Parse parameters
    const_mode = params.get("const_mode", "synthetic")
    params.get("analysis_mode", "point")
    prepare_mode = params.get("prepare") == "1"
    ready_mode = params.get("ready") == "1"

    # For live satellite mode, redirect to loading page unless in prepare/ready mode
    if const_mode == "live" and not prepare_mode and not ready_mode:
        query_params = {k: v for k, v in params.items() if k not in ["prepare", "ready"]}
        query_string = "&".join(f"{k}={v}" for k, v in query_params.items())
        return redirect(f"/view_loading?{query_string}")

    # Reset progress for new preparation
    if prepare_mode:
        PROGRESS.reset()
        PROGRESS.add_message("Starting point analysis...")

    # RF parameters (common to both modes)
    rf = parse_rf_params(params)
    eirp_dbw = rf["eirp_dbw"]
    rx_gain_dbi = rf["rx_gain_dbi"]
    tx_bw_deg = rf["beamwidth_deg"]
    freq_hz = rf["freq_hz"]
    freq_ghz = freq_hz / 1e9
    antenna_model = rf["antenna_model"]
    aperture_radius_m = rf["aperture_radius_m"]
    max_gain_dbi = rf["max_gain_dbi"]
    ln_db = rf["ln_db"]
    ellipticity_ratio = rf["ellipticity_ratio"]
    point_clutter_enable = rf["clutter_enable"]
    additional_losses_db = rf["additional_losses_db"]
    polarization_loss_db = rf["polarization_loss_db"]

    # Ground point parameters
    point_lat = _get_float(params, "lat", 12.9716)
    point_lon = _get_float(params, "lon", 77.5946)
    min_el_deg = _get_float(params, "min_el_deg", 10.0, min_val=0.0, max_val=90.0)

    # Time parameters (different for synthetic vs live mode)
    if const_mode == "live":
        # Live mode: polling interval and recording duration
        polling_interval_s = _get_float(params, "polling_interval_s", 5.0, min_val=5.0, max_val=60.0)
        duration_h = _get_float(params, "live_recording_duration_h", 0.5, min_val=0.1, max_val=2.0)
        step_s = polling_interval_s
    else:
        # Synthetic mode: simulation duration and time step
        duration_h = _get_float(params, "duration_h", 6.0, min_val=0.1, max_val=48.0)
        step_s = _get_float(params, "step_s", 60.0, min_val=1.0, max_val=600.0)
    start_dt = _dt.datetime.now(_dt.timezone.utc)

    # Check if we can use cached data (skip computation in ready mode)
    use_cached_data = ready_mode and PROGRESS.prepared_view_data is not None

    # Build constellation based on mode
    if const_mode == "live":
        # Live satellite mode
        category_id = _get_int(params, "live_constellation", 52)
        tle_source = _get_str(params, "tle_source", "celestrak")
        max_sats = _get_int(params, "max_sats", 100, min_val=10, max_val=500)
        constellation_name = _get_constellation_name(category_id)

        # Use cached data if available
        if use_cached_data:
            cached = PROGRESS.prepared_view_data
            period = cached["period"]
            start_iso = cached["start_iso"]
            plane_meta = cached["plane_meta"]
            ring_series = cached["ring_series"]
            constellation_name = cached["constellation_name"]
            alt_km = cached["alt_km"]
            inc_deg = cached["inc_deg"]
            num_planes = cached["num_planes"]
            sats_per_plane = cached["sats_per_plane"]
            # For live mode, re-propagate to current time (positions may be stale)
            # CONSTELLATION_SATS was populated during prepare phase
            sat_data = propagate_satellite_positions(_dt.datetime.now(_dt.timezone.utc))
        else:
            # Fetch live satellites with progress updates
            if prepare_mode:
                PROGRESS.add_message(f"Mode: Live {constellation_name} satellites")

            # Fetch TLEs and store in CONSTELLATION_SATS for polling
            # (reuses coverage constellation infrastructure)
            # Check if using saved TLEs from project
            use_saved_tles = params.get("use_saved_tles") == "1" and SAVED_PROJECT_TLES

            # Parse saved epoch for reproducibility
            saved_epoch = None
            preloaded_tles = None
            if use_saved_tles:
                preloaded_tles = SAVED_PROJECT_TLES.get("satellites")
                captured_at_str = SAVED_PROJECT_TLES.get("captured_at")
                if captured_at_str:
                    try:
                        saved_epoch = _dt.datetime.fromisoformat(captured_at_str.replace("Z", "+00:00"))
                    except (ValueError, TypeError):
                        pass  # Use current time if parsing fails

            try:
                satellites = build_live_coverage_constellation(
                    category_id=category_id,
                    max_sats=max_sats,
                    tle_source=tle_source,
                    preloaded_tles=preloaded_tles,
                    saved_epoch=saved_epoch,
                )
            except Exception as e:
                if prepare_mode:
                    PROGRESS.error = str(e)
                    PROGRESS.complete = True
                    return jsonify({"ready": False, "error": str(e)})
                source_name = "Celestrak" if tle_source == "celestrak" else "N2YO"
                return f"""<html><body style="background:#0c1220;color:#e8f0ff;padding:40px;font-family:Arial;">
                <h3 style='color:#ff6b6b;'>Failed to fetch live satellites from {source_name}</h3>
                <p>{str(e)}</p>
                <p>Possible causes:</p>
                <ul>
                    <li>Network connectivity issues</li>
                    <li>TLE provider temporarily unavailable</li>
                    {"<li>N2YO API rate limit exceeded (wait a few minutes)</li>" if tle_source == "n2yo" else ""}
                    {"<li>N2YO API key not configured in settings.py</li>" if tle_source == "n2yo" else ""}
                </ul>
                <p>Try switching to {"Celestrak" if tle_source == "n2yo" else "N2YO"} as an alternative.</p>
                <p><a href="/" style="color:#26c6da;">Back to form</a></p>
                </body></html>"""

            if not satellites:
                if prepare_mode:
                    PROGRESS.error = "No satellites found"
                    PROGRESS.complete = True
                    return jsonify({"ready": False, "error": "No satellites found"})
                return "<html><body><h3 style='color:red;'>No satellites found. Check constellation selection.</h3></body></html>"

            # Propagate to appropriate time for initial display (live mode uses polling)
            # For TLE reproducibility: use saved epoch if available, otherwise current time
            if USING_SAVED_EPOCH and CONSTELLATION_EPOCH:
                initial_sim_time = CONSTELLATION_EPOCH
                print(f"[PrepareView] Using saved epoch for initial propagation: {initial_sim_time.isoformat()}")
            else:
                initial_sim_time = _dt.datetime.now(_dt.timezone.utc)
            initial_positions = propagate_satellite_positions(initial_sim_time)

            if prepare_mode:
                PROGRESS.add_message(f"Fetched {len(satellites)} satellites")

            # For live mode, we don't pre-compute trajectories
            # JavaScript will poll /view_poll for real-time updates
            # Use initial_sim_time for CSV timestamp (matches propagation time for reproducibility)
            start_iso = initial_sim_time.isoformat().replace("+00:00", "Z")
            period = 5400.0  # Approximate period for display
            sat_data = initial_positions  # Current positions only
            plane_meta = []
            ring_series = []

            alt_km = 550  # Approximate for display
            inc_deg = 53
            num_planes = 1
            sats_per_plane = len(satellites)

            # Initialize live session tracking for CSV logging
            global POINT_ANALYSIS_SESSION_ACTIVE, POINT_ANALYSIS_SESSION_START
            global POINT_ANALYSIS_SESSION_DURATION, POINT_ANALYSIS_GROUND, POINT_ANALYSIS_RF_PARAMS

            # Compute clutter for ground station (once - ground doesn't move)
            live_clutter_db = 0.0
            if point_clutter_enable:
                live_clutter_db = clutter_loss_db(
                    point_lat, point_lon, 0,
                    loss_table=rf.get("clutter_values"),
                    fallback_db=rf.get("clutter_fallback"),
                )

            # Use recording duration (already capped at 2h from form)
            POINT_ANALYSIS_SESSION_DURATION = duration_h * 3600.0
            POINT_ANALYSIS_SESSION_ACTIVE = True
            POINT_ANALYSIS_SESSION_START = _dt.datetime.now(_dt.timezone.utc)
            POINT_ANALYSIS_GROUND = (point_lat, point_lon)
            POINT_ANALYSIS_RF_PARAMS = {
                "min_el_deg": min_el_deg,
                "freq_hz": freq_hz,
                "eirp_dbw": eirp_dbw,
                "rx_gain_dbi": rx_gain_dbi,
                "beamwidth_deg": tx_bw_deg,
                "clutter_enable": point_clutter_enable,
                "clutter_db": live_clutter_db,
                "additional_losses_db": additional_losses_db,
                "polarization_loss_db": polarization_loss_db,
                "antenna_model": antenna_model,
                "aperture_radius_m": aperture_radius_m,
                "max_gain_dbi": max_gain_dbi,
                "ln_db": ln_db,
                "ellipticity_ratio": ellipticity_ratio,
                "num_elements_x": rf["num_elements_x"],
                "num_elements_y": rf["num_elements_y"],
                "spacing_wl": rf["spacing_wl"],
                "element_exponent": rf["element_exponent"],
            }

            # Write initial CSV with header (new file)
            out_dir = resolve_output_dir()
            out_path = (out_dir / "point_analysis.csv") if out_dir is not None else (BASE_DIR / "point_analysis.csv")
            write_point_analysis_live_csv(
                satellites=initial_positions,
                ground_lat=point_lat,
                ground_lon=point_lon,
                time_iso=start_iso,
                out_path=out_path,
                rf_params=POINT_ANALYSIS_RF_PARAMS,
                append=False,  # Start fresh file
            )

            if prepare_mode:
                PROGRESS.add_message(f"Live session started (max {duration_h * 60:.0f} min)")
    elif const_mode == "fixed":
        # Fixed satellite mode: single stationary satellite at specified position
        fixed_sat_lat = _get_float(params, "fixed_sat_lat", 0.0)
        fixed_sat_lon = _get_float(params, "fixed_sat_lon", 0.0)
        fixed_sat_alt_km = _get_float(params, "fixed_sat_alt_km", 500.0, min_val=100.0, max_val=40000.0)
        constellation_name = "Fixed"

        if prepare_mode:
            PROGRESS.add_message(
                f"Mode: Fixed satellite at ({fixed_sat_lat:.4f}, {fixed_sat_lon:.4f}, {fixed_sat_alt_km:.0f} km)"
            )

        # Create single fixed satellite (no TLE propagation)
        start_iso = _dt.datetime.now(_dt.timezone.utc).isoformat().replace("+00:00", "Z")
        period = 0.0  # No orbital period for fixed satellite

        # Convert geodetic to ECEF coordinates (in meters for RF log compatibility)
        sat_x_km, sat_y_km, sat_z_km = latlon_to_ecef_coverage(fixed_sat_lat, fixed_sat_lon, fixed_sat_alt_km)
        sat_x_m = sat_x_km * 1000.0
        sat_y_m = sat_y_km * 1000.0
        sat_z_m = sat_z_km * 1000.0

        # Build sat_data with positions array format (compatible with _write_rf_log_csv)
        # positions array format: [iso, x, y, z, vx, vy, vz] for each timestep
        # Generate multiple timesteps (same position) so Cesium has a valid timeline
        n_steps = max(1, int(duration_h * 3600 / step_s))
        fixed_positions: list = []
        for i in range(n_steps):
            sim_time = start_dt + _dt.timedelta(seconds=i * step_s)
            fixed_positions.extend(
                [sim_time.isoformat().replace("+00:00", "Z"), sat_x_m, sat_y_m, sat_z_m, 0.0, 0.0, 0.0]
            )
        start_iso = fixed_positions[0]  # Use first timestep ISO as start_iso

        sat_data = [
            {
                "id": "FIXED_SAT",
                "positions": fixed_positions,
            }
        ]
        plane_meta = []
        ring_series = []
        alt_km = fixed_sat_alt_km
        inc_deg = 0.0
        num_planes = 1
        sats_per_plane = 1
    elif const_mode == "geo":
        # GEO/IGSO constellation mode
        geo_source = _get_str(params, "geo_source", "manual")  # manual, preset, or live
        constellation_name = "GEO"
        alt_km = GEO_ALTITUDE_KM

        # Build satellite list based on source
        geo_satellites = []

        if geo_source == "preset":
            # Load from preset
            preset_key = _get_str(params, "geo_preset", "india_insat")
            preset = GEO_PRESETS.get(preset_key)
            if preset:
                geo_satellites = preset["satellites"]
                constellation_name = preset["name"]
                if prepare_mode:
                    PROGRESS.add_message(f"Mode: GEO preset '{preset['name']}' ({len(geo_satellites)} satellites)")
            else:
                if prepare_mode:
                    PROGRESS.add_message(f"Mode: GEO preset '{preset_key}' not found, using empty constellation")

        elif geo_source == "live":
            # Fetch live GEO TLEs from CelesTrak
            geo_category_id = _get_int(params, "geo_category", 100)  # 100 = all GEO
            max_geo_sats = _get_int(params, "max_geo_sats", 50, min_val=1, max_val=200)

            if prepare_mode:
                PROGRESS.add_message(f"Fetching live GEO TLEs (category {geo_category_id})...")

            # Use live constellation builder for GEO TLEs
            try:
                period, start_iso, sat_data, plane_meta, ring_series = _build_live_constellation(
                    category_id=geo_category_id,
                    max_sats=max_geo_sats,
                    duration_h=duration_h,
                    step_s=step_s,
                    start_dt=_dt.datetime.now(_dt.timezone.utc),
                    progress_callback=lambda msg: PROGRESS.add_message(msg) if prepare_mode else None,
                    tle_source="celestrak",
                )
                inc_deg = 0.0
                num_planes = 1
                sats_per_plane = len(sat_data) if sat_data else 0
                constellation_name = f"GEO Live ({sats_per_plane} sats)"
                # Skip the normal GEO build below since we used live TLEs
                geo_satellites = []  # Empty to skip manual build
            except Exception as e:
                if prepare_mode:
                    PROGRESS.error = f"Failed to fetch GEO TLEs: {e}"
                    PROGRESS.complete = True
                    return jsonify({"ready": False, "error": str(e)})
                return f"<html><body><h3 style='color:red;'>Failed to fetch GEO TLEs: {e}</h3></body></html>"

        else:
            # Manual: parse satellite list from form
            geo_sats_json = _get_str(params, "geo_satellites_json", "[]")
            try:
                geo_satellites = json.loads(geo_sats_json)
            except json.JSONDecodeError:
                geo_satellites = []

            if prepare_mode:
                PROGRESS.add_message(f"Mode: GEO manual ({len(geo_satellites)} satellites)")

        # Build constellation for manual/preset sources
        if geo_satellites:
            epoch_raw = _get_str(params, "epoch", "")
            try:
                start_dt = (
                    _dt.datetime.fromisoformat(epoch_raw.replace("Z", "+00:00"))
                    if epoch_raw
                    else _dt.datetime.now(_dt.timezone.utc)
                )
            except ValueError:
                start_dt = _dt.datetime.now(_dt.timezone.utc)

            period, start_iso, sat_data, plane_meta, ring_series = _build_geo_constellation(
                satellites=geo_satellites,
                duration_h=duration_h,
                step_s=step_s,
                start_dt=start_dt,
            )
            inc_deg = 0.0
            num_planes = 1
            sats_per_plane = len(sat_data) if sat_data else 0

    else:
        # Synthetic constellation mode
        num_planes = _get_int(params, "num_planes", 6, min_val=1, max_val=100)
        sats_per_plane = _get_int(params, "sats_per_plane", 11, min_val=1, max_val=360)
        alt_km = _get_float(params, "altitude_km", 550.0, min_val=100.0, max_val=36000.0)
        inc_deg = _get_float(params, "inclination_deg", 53.0)
        raan_spacing = _get_float(params, "raan_spacing", 0.0, min_val=0.0, max_val=360.0)
        phase_offset = _get_float(params, "phase_offset", 0.0)
        constellation_pattern = _get_str(params, "constellation_pattern", "delta")
        constellation_name = "Synthetic"

        epoch_raw = _get_str(params, "epoch", "")
        try:
            start_dt = (
                _dt.datetime.fromisoformat(epoch_raw.replace("Z", "+00:00"))
                if epoch_raw
                else _dt.datetime.now(_dt.timezone.utc)
            )
        except ValueError:
            start_dt = _dt.datetime.now(_dt.timezone.utc)

        period, start_iso, sat_data, plane_meta, ring_series = _build_synthetic_constellation(
            planes=num_planes,
            sats_per_plane=sats_per_plane,
            alt_km=alt_km,
            inc_deg=inc_deg,
            raan_spacing_deg=raan_spacing,
            phase_spacing_deg=phase_offset,
            duration_h=duration_h,
            step_s=step_s,
            start_dt=start_dt,
            constellation_pattern=constellation_pattern,
        )

    if not sat_data:
        if prepare_mode:
            PROGRESS.error = "Failed to build constellation"
            PROGRESS.complete = True
            return jsonify({"ready": False, "error": "Failed to build constellation"})
        return "<html><body><h3 style='color:red;'>Failed to build constellation. Check parameters.</h3></body></html>"

    # Write RF log (only for synthetic mode - live mode logs on each poll)
    if const_mode != "live":
        rf_log_csv = BASE_DIR / "point_analysis.csv"
        out_dir = resolve_output_dir()
        if out_dir is not None:
            rf_log_csv = out_dir / "point_analysis.csv"
        # Create clutter function for point analysis (ground station doesn't move)
        point_clutter_func = None
        if point_clutter_enable:
            _pcv = rf.get("clutter_values")
            _pcf = rf.get("clutter_fallback")

            def point_clutter_func(lat: float, lon: float) -> float:
                return clutter_loss_db(lat, lon, 0, loss_table=_pcv, fallback_db=_pcf)

        point_rf = {**rf, "min_el_deg": min_el_deg, "clutter_enable": point_clutter_enable}
        _write_rf_log_csv(
            sat_data, point_lat, point_lon, rf_log_csv, rf_params=point_rf, clutter_func=point_clutter_func
        )

    # Cache data and return JSON for prepare mode (live satellites only)
    if prepare_mode and const_mode == "live":
        PROGRESS.prepared_view_data = {
            "period": period,
            "start_iso": start_iso,
            "sat_data": sat_data,
            "plane_meta": plane_meta,
            "ring_series": ring_series,
            "constellation_name": constellation_name,
            "alt_km": alt_km,
            "inc_deg": inc_deg,
            "num_planes": num_planes,
            "sats_per_plane": sats_per_plane,
        }
        PROGRESS.complete = True
        PROGRESS.add_message("Ready! Loading visualization...")
        return jsonify({"ready": True})

    # Cesium paths - use the /cesium/ route which serves from CESIUM_LOCAL
    cesium_base_url = "/cesium/"
    cesium_token = CESIUM_TOKEN or ""

    # Prepare constellation info for display
    if const_mode == "live":
        const_info_html = (
            f'<span class="stat">{constellation_name}</span><span class="stat">{len(sat_data)} satellites</span>'
        )
    elif const_mode == "fixed":
        # fixed_sat_lat and fixed_sat_lon are defined in the Fixed mode branch above
        const_info_html = f'<span class="stat">Fixed Satellite</span><span class="stat">({fixed_sat_lat:.2f}, {fixed_sat_lon:.2f})</span><span class="stat">{alt_km:.0f} km</span>'
    elif const_mode == "geo":
        const_info_html = f'<span class="stat">{constellation_name}</span><span class="stat">{len(sat_data)} GEO satellites</span><span class="stat">{alt_km:.0f} km</span>'
    else:
        const_info_html = f'<span class="stat">{num_planes} planes</span><span class="stat">{sats_per_plane} sats/plane</span><span class="stat">{alt_km:.0f} km</span><span class="stat">{inc_deg:.1f}&deg; inc</span>'

    # Build config for JavaScript
    js_config = {
        "satellites": sat_data,
        "planeMeta": plane_meta,
        "ringSeries": ring_series,
        "groundLat": point_lat,
        "groundLon": point_lon,
        "minElDeg": min_el_deg,
        "eirpDbw": eirp_dbw,
        "rxGainDbi": rx_gain_dbi,
        "txBwDeg": tx_bw_deg,
        "freqHz": freq_hz,
        "txDbw": 0,  # Treat EIRP as effective gain from 0 dBW source
        "txGainDbi": eirp_dbw,
        "antennaModel": antenna_model,
        "apertureRadiusM": aperture_radius_m,
        # ITU-R S.672 parameters
        "maxGainDbi": max_gain_dbi,
        "lnDb": ln_db,
        "ellipticityRatio": ellipticity_ratio,
        "altKm": alt_km,
        "durationH": duration_h,
        "startIso": start_iso,
        "constMode": const_mode,
        "stepS": step_s,
        "maxDurationS": duration_h * 3600,
        "cesiumToken": cesium_token,
    }

    return render_template(
        "point_analysis.html",
        cesium_base_url=cesium_base_url,
        const_mode=const_mode,
        const_info_html=const_info_html,
        point_lat=point_lat,
        point_lon=point_lon,
        min_el_deg=min_el_deg,
        eirp_dbw=eirp_dbw,
        rx_gain_dbi=rx_gain_dbi,
        freq_ghz=freq_ghz,
        duration_h=duration_h,
        config=js_config,
    )


@APP.route("/view_progress")
def view_progress() -> str:
    """Return current progress messages for point analysis loading page."""
    return jsonify(PROGRESS.to_dict())


@APP.route("/view_loading")
@login_required
def view_loading():
    """Show loading page for point analysis with live satellites."""
    # Reset progress to prevent stale 'complete' from previous run
    PROGRESS.reset()

    params = request.args.to_dict()
    # URL-encode parameter values to prevent XSS attacks
    query_string = "&".join(f"{k}={url_quote(str(v), safe='')}" for k, v in params.items())

    return render_template(
        "loading.html",
        title="Loading Point Analysis...",
        heading="Preparing Point Analysis",
        target_url=f"/view?{query_string}",
        progress_endpoint="/view_progress",
    )


@APP.route("/globe")
def globe():
    """Coverage viewer (Cesium + heatmap)."""
    global \
        COVERAGE_AOI, \
        SIM_START_TIME, \
        LIVE_SESSION_ACTIVE, \
        LIVE_SESSION_START, \
        LIVE_SESSION_DURATION, \
        PRECOMPUTED_TIMESTEPS, \
        REPLAY_BOUNDARY

    params = request.args.to_dict()
    prepare_mode = params.get("prepare") == "1"
    ready_mode = params.get("ready") == "1"

    # Check for replay mode (skip normal preparation, use pre-loaded PRECOMPUTED_TIMESTEPS)
    if params.get("replay_mode") == "1":
        if not PRECOMPUTED_TIMESTEPS:
            return "No replay data loaded. Please load a project with recorded session first.", 400

        # Build minimal payload for replay from first timestep
        first_ts = PRECOMPUTED_TIMESTEPS[0] if PRECOMPUTED_TIMESTEPS else {}
        epoch_iso = params.get("epoch_iso") or (CONSTELLATION_EPOCH.isoformat() if CONSTELLATION_EPOCH else None)
        step_s = float(params.get("step_s", 5))

        # Extract bounds from first timestep for camera positioning
        replay_bounds = first_ts.get("bounds", {})
        center_lat = (replay_bounds.get("south", 0) + replay_bounds.get("north", 0)) / 2
        center_lon = (replay_bounds.get("west", 0) + replay_bounds.get("east", 0)) / 2
        # Estimate side length from bounds
        lat_span = abs(replay_bounds.get("north", 0) - replay_bounds.get("south", 0))
        lon_span = abs(replay_bounds.get("east", 0) - replay_bounds.get("west", 0))
        side_length_km = max(lat_span, lon_span) * 111  # Rough km per degree

        payload = {
            "aoi": {
                "time_multiplier": 1,  # Real-time playback for replay
                "lat": center_lat,
                "lon": center_lon,
                "side_length_km": side_length_km,
            },
            "points": first_ts.get("satellites", []),
            "grid": _slim_grid(first_ts.get("grid", [])),
            "bounds": replay_bounds,
            "boundary": REPLAY_BOUNDARY,  # Country/state boundary for heatmap masking
            "epoch_iso": epoch_iso,
            "step_s": step_s,
            "num_timesteps": len(PRECOMPUTED_TIMESTEPS),
        }

        print(
            f"[Globe] Replay mode: {len(PRECOMPUTED_TIMESTEPS)} timesteps loaded, "
            f"center=({center_lat:.2f}, {center_lon:.2f})"
        )

        return render_template(
            "coverage_viewer.html",
            cesium_base_url="/cesium/",
            cesium_token=CESIUM_TOKEN,
            config=payload,
            const_mode="replay",  # New mode for frontend
            constellation_name="Replay Session",
            center_lat=center_lat,
            center_lon=center_lon,
            side_length_km=side_length_km,
            num_planes=0,
            sats_per_plane=0,
            alt_km=0,
            refresh_sec=1,  # Fast refresh for playback
            duration_h=0,
            country_name="Recorded Session",
            state_name="",
        )

    # If neither prepare nor ready, redirect to loading page
    if not prepare_mode and not ready_mode:
        query_params = {k: v for k, v in params.items() if k not in ["prepare", "ready"]}
        query_string = "&".join(f"{k}={v}" for k, v in query_params.items())
        return redirect(f"/globe_loading?{query_string}")

    # Check if we can use cached data (skip computation in ready mode)
    use_cached_data = ready_mode and PROGRESS.prepared_payload is not None

    # Reset progress for new preparation
    if prepare_mode:
        PROGRESS.reset()
        PROGRESS.add_message("Starting coverage prediction...")

    # Parse country/state for display names (needed in both cached and computed paths)
    country = _get_str(params, "country", "").lower()
    state = _get_str(params, "state", "").lower()

    # Use cached data if available (skip all heavy computation)
    if use_cached_data:
        payload = PROGRESS.prepared_payload
        boundary = PROGRESS.prepared_boundary
        info = _extract_display_info_from_cache(payload)
        constellation_name = info.constellation_name
        center_lat = info.center_lat
        center_lon = info.center_lon
        side_length_km = info.side_length_km
        num_planes = info.num_planes
        sats_per_plane = info.sats_per_plane
        alt_km = info.alt_km
        refresh_sec = info.refresh_sec
        const_mode = info.const_mode
        # Get duration_h from COVERAGE_AOI for live session tracking
        duration_h = COVERAGE_AOI.get("duration_h", 1.0) if COVERAGE_AOI else 1.0
    else:
        # Full computation path
        const_mode = _get_str(params, "const_mode", "synthetic").lower()

        # Clear caches from previous runs to avoid resource exhaustion
        clear_tile_cache()
        clear_clutter_cache()

        # Parse coverage parameters
        center_lat = _get_float(params, "cov_lat", 36.2)
        center_lon = _get_float(params, "cov_lon", 138.2)
        side_length_km = _get_float(params, "cov_side", 1000.0, min_val=20.0, max_val=10000.0)
        span_km = side_length_km / 2  # Half-width for grid generation
        step_km = _get_float(params, "grid_granularity", 25.0, min_val=0.25, max_val=100.0)
        min_el_deg = _get_float(params, "min_el_deg", 10.0, min_val=0.0, max_val=90.0)

        # Temporal coverage parameters depend on mode
        if const_mode == "live":
            # Live mode: polling interval and recording duration
            refresh_sec = _get_int(params, "polling_interval_s", 5, min_val=5, max_val=60)
            duration_h = _get_float(params, "live_recording_duration_h", 0.5, min_val=0.1, max_val=2.0)
            step_s = 60  # Not used in live mode (no pre-computation)
            time_multiplier = 1.0  # Not used in live mode (real-time)
        else:
            # Synthetic mode: UI refresh, pre-computation duration and step, time multiplier
            time_multiplier = _get_float(params, "time_mult", 18.0, min_val=1.0, max_val=100.0)
            refresh_sec = _get_int(params, "refresh_sec", 5, min_val=1, max_val=60)
            duration_h = _get_float(
                params, "coverage_duration_h", DEFAULT_COVERAGE_DURATION_H, min_val=0.1, max_val=24.0
            )
            step_s = _get_int(params, "coverage_step_s", DEFAULT_COVERAGE_STEP_S, min_val=10, max_val=600)

        # Load country or state boundary for masking
        if country:
            boundary = load_country_boundary(
                country, BOUNDARIES_DIR, PROGRESS.add_message, state_code=state if state else None
            )
        else:
            boundary = None

        # Set active bounding box for clutter tile optimization and grid generation
        coverage_bbox = None  # Will be set if boundary is loaded
        if boundary:
            bbox = get_geojson_bounding_box(boundary)
            # Add 5% padding to bbox
            padding_lat = (bbox[3] - bbox[1]) * 0.05
            padding_lon = (bbox[2] - bbox[0]) * 0.05
            coverage_bbox = (
                bbox[0] - padding_lon,  # min_lon
                bbox[1] - padding_lat,  # min_lat
                bbox[2] + padding_lon,  # max_lon
                bbox[3] + padding_lat,  # max_lat
            )
            # Calculate center from bbox
            center_lat = (coverage_bbox[1] + coverage_bbox[3]) / 2.0
            center_lon = (coverage_bbox[0] + coverage_bbox[2]) / 2.0
            set_active_bbox(coverage_bbox)
            PROGRESS.add_message(
                f"Using boundary bbox: {bbox[1]:.2f}°N to {bbox[3]:.2f}°N, {bbox[0]:.2f}°E to {bbox[2]:.2f}°E"
            )
        else:
            clear_active_bbox()

        # RF parameters
        rf = parse_rf_params(params)
        eirp_dbw = rf["eirp_dbw"]
        rx_gain_dbi = rf["rx_gain_dbi"]
        beamwidth_deg = rf["beamwidth_deg"]
        frequency_hz = rf["freq_hz"]  # globe uses frequency_hz as local name
        antenna_model = rf["antenna_model"]
        aperture_radius_wl = rf["aperture_radius_wl"]
        aperture_radius_m = rf["aperture_radius_m"]
        max_gain_dbi = rf["max_gain_dbi"]
        ln_db = rf["ln_db"]
        ellipticity_ratio = rf["ellipticity_ratio"]
        num_elements_x = rf["num_elements_x"]
        num_elements_y = rf["num_elements_y"]
        spacing_wl = rf["spacing_wl"]
        element_exponent = rf["element_exponent"]
        atmospheric_mode = rf["atmospheric_mode"]
        availability_percent = rf["availability_percent"]
        clutter_enable = rf["clutter_enable"]
        additional_losses_db = rf["additional_losses_db"]
        polarization_loss_db = rf["polarization_loss_db"]
        # Disable atmospheric calculations for live mode (too slow for real-time polling)
        if const_mode == "live":
            atmospheric_mode = "disable"

        # Build constellation based on mode
        num_planes = 0
        sats_per_plane = 0
        alt_km = 550.0
        category_id = 52  # Default to Starlink
        constellation_name = "Starlink"
        tle_source = "celestrak"
        max_sats = 100
        fixed_sat = None  # Will be set for fixed satellite mode

        if const_mode == "fixed":
            # Fixed satellite mode: single satellite at specified position (for deterministic testing)
            fixed_sat_lat = _get_float(params, "fixed_sat_lat", 0.0)
            fixed_sat_lon = _get_float(params, "fixed_sat_lon", 0.0)
            fixed_sat_alt_km = _get_float(params, "fixed_sat_alt_km", 500.0, min_val=100.0, max_val=40000.0)
            alt_km = fixed_sat_alt_km
            constellation_name = "Fixed"
            PROGRESS.add_message(
                f"Mode: Fixed satellite at ({fixed_sat_lat:.4f}, {fixed_sat_lon:.4f}, {fixed_sat_alt_km:.0f} km)"
            )
            # Create fixed satellite dict (no constellation building needed)
            fixed_sat = {
                "id": "FIXED_SAT",
                "name": "FIXED_SAT",
                "lat": fixed_sat_lat,
                "lon": fixed_sat_lon,
                "alt_km": fixed_sat_alt_km,
                # No velocity for fixed satellite (stationary for test purposes)
                "vel_x": 0.0,
                "vel_y": 0.0,
                "vel_z": 0.0,
            }
        elif const_mode == "live":
            # Live mode: fetch TLEs and build constellation
            category_id = _get_int(params, "live_constellation", 52)
            tle_source = _get_str(params, "tle_source", "celestrak")
            max_sats = _get_int(params, "max_sats", 100, min_val=10, max_val=500)
            constellation_name = _get_constellation_name(category_id)
            PROGRESS.add_message(f"Mode: Live {constellation_name} satellites (via {tle_source.title()})")

            # Check if using saved TLEs from project
            use_saved_tles = params.get("use_saved_tles") == "1" and SAVED_PROJECT_TLES

            # Parse saved epoch for reproducibility
            saved_epoch = None
            preloaded_tles = None
            if use_saved_tles:
                preloaded_tles = SAVED_PROJECT_TLES.get("satellites")
                captured_at_str = SAVED_PROJECT_TLES.get("captured_at")
                if captured_at_str:
                    try:
                        saved_epoch = _dt.datetime.fromisoformat(captured_at_str.replace("Z", "+00:00"))
                    except (ValueError, TypeError):
                        pass  # Use current time if parsing fails

            # Build satellite constellation from TLEs
            build_live_coverage_constellation(
                category_id, max_sats, tle_source, preloaded_tles=preloaded_tles, saved_epoch=saved_epoch
            )
        elif const_mode == "geo":
            # GEO/IGSO constellation mode for coverage
            geo_source = _get_str(params, "geo_source", "manual")
            alt_km = GEO_ALTITUDE_KM
            constellation_name = "GEO"

            geo_satellites = []

            if geo_source == "preset":
                preset_key = _get_str(params, "geo_preset", "india_insat")
                preset = GEO_PRESETS.get(preset_key)
                if preset:
                    geo_satellites = preset["satellites"]
                    constellation_name = preset["name"]
                    PROGRESS.add_message(f"Mode: GEO preset '{preset['name']}' ({len(geo_satellites)} satellites)")

            elif geo_source == "live":
                geo_category_id = _get_int(params, "geo_category", 100)
                max_geo_sats = _get_int(params, "max_geo_sats", 50, min_val=1, max_val=200)
                PROGRESS.add_message(f"Fetching live GEO TLEs (category {geo_category_id})...")
                # Use live constellation builder for coverage
                build_live_coverage_constellation(geo_category_id, max_geo_sats, "celestrak")
                constellation_name = "GEO Live"

            else:
                # Manual: parse satellite list from form
                geo_sats_json = _get_str(params, "geo_satellites_json", "[]")
                try:
                    geo_satellites = json.loads(geo_sats_json)
                except json.JSONDecodeError:
                    geo_satellites = []
                PROGRESS.add_message(f"Mode: GEO manual ({len(geo_satellites)} satellites)")

            # Build GEO constellation for manual/preset sources (coverage uses global COVERAGE_SATELLITES)
            if geo_satellites and geo_source != "live":
                epoch_raw = _get_str(params, "epoch", "")
                try:
                    start_dt = (
                        _dt.datetime.fromisoformat(epoch_raw.replace("Z", "+00:00"))
                        if epoch_raw
                        else _dt.datetime.now(_dt.timezone.utc)
                    )
                except ValueError:
                    start_dt = _dt.datetime.now(_dt.timezone.utc)

                # Build GEO satellites for coverage (stores in global COVERAGE_SATELLITES)
                build_geo_coverage_constellation(geo_satellites, start_dt)

            num_planes = 1
            sats_per_plane = len(geo_satellites) if geo_satellites else 0

            # Multibeam CINR parameters (GEO + Coverage + Manual only)
            multibeam_enabled = _get_str(params, "multibeam_enabled", "0") == "1"
            if multibeam_enabled:
                multibeam_json_str = _get_str(params, "multibeam_json", "[]")
                try:
                    multibeam_beams = json.loads(multibeam_json_str)
                except json.JSONDecodeError:
                    multibeam_beams = []
                multibeam_bandwidth_mhz = _get_float(
                    params, "multibeam_bandwidth_mhz", 500.0, min_val=1.0, max_val=10000.0
                )
                freq_reuse_factor = _get_int(params, "freq_reuse_factor", 3, min_val=1, max_val=4)
                cinr_floor_db = _get_float(params, "cinr_floor_db", -5.0, min_val=-60.0, max_val=0.0)
                PROGRESS.add_message(
                    f"Multibeam CINR: {len(multibeam_beams)} beams, FR{freq_reuse_factor}, {multibeam_bandwidth_mhz:.0f} MHz"
                )

        else:
            # Synthetic constellation
            num_planes = _get_int(params, "num_planes", 6, min_val=1, max_val=100)
            sats_per_plane = _get_int(params, "sats_per_plane", 11, min_val=1, max_val=360)
            alt_km = _get_float(params, "altitude_km", 550.0, min_val=100.0, max_val=36000.0)
            inc_deg = _get_float(params, "inclination_deg", 53.0)
            raan_spacing = _get_float(params, "raan_spacing", 0.0, min_val=0.0, max_val=360.0)
            phase_offset = _get_float(params, "phase_offset", 0.0)
            constellation_pattern = _get_str(params, "constellation_pattern", "delta")
            constellation_name = "Synthetic"

            # Parse epoch for reproducible simulations
            epoch_raw = _get_str(params, "epoch", "")
            try:
                synth_epoch = _dt.datetime.fromisoformat(epoch_raw.replace("Z", "+00:00")) if epoch_raw else None
                # Ensure epoch is UTC-aware
                if synth_epoch is not None and synth_epoch.tzinfo is None:
                    synth_epoch = synth_epoch.replace(tzinfo=_dt.timezone.utc)
            except ValueError:
                synth_epoch = None

            PROGRESS.add_message("Building synthetic constellation...")
            build_coverage_constellation(
                num_planes,
                sats_per_plane,
                alt_km,
                inc_deg,
                raan_spacing,
                phase_offset,
                constellation_pattern,
                epoch=synth_epoch,
            )

        # Store AOI for polling
        COVERAGE_AOI = {
            "lat": center_lat,
            "lon": center_lon,
            "side_length_km": side_length_km,
            "bbox": coverage_bbox,  # None for manual mode, (min_lon, min_lat, max_lon, max_lat) for boundary mode
            "step_km": step_km,
            "min_el_deg": min_el_deg,
            "time_multiplier": time_multiplier,
            "refresh_sec": refresh_sec,
            "eirp_dbw": eirp_dbw,
            "rx_gain_dbi": rx_gain_dbi,
            "beamwidth_deg": beamwidth_deg,
            "frequency_hz": frequency_hz,
            "antenna_model": antenna_model,
            "aperture_radius_m": aperture_radius_m,
            "max_gain_dbi": max_gain_dbi,
            "ln_db": ln_db,
            "ellipticity_ratio": ellipticity_ratio,
            "planes": num_planes,
            "sats_per_plane": sats_per_plane,
            "altitude_km": alt_km,
            "const_mode": const_mode,
            "category_id": category_id,
            "constellation_name": constellation_name,
            "country": country,
            "state": state,
            "duration_h": duration_h,
            "step_s": step_s,
            "tle_source": tle_source,
            "max_sats": max_sats,
            # ITU-R P.618 atmospheric loss parameters
            "atmospheric_mode": atmospheric_mode,
            "availability_percent": availability_percent,
            "aperture_radius_wl": aperture_radius_wl,
            "clutter_enable": clutter_enable,
            "clutter_values": rf.get("clutter_values"),
            "clutter_fallback": rf.get("clutter_fallback"),
            # Phased array parameters
            "num_elements_x": num_elements_x,
            "num_elements_y": num_elements_y,
            "spacing_wl": spacing_wl,
            "element_exponent": element_exponent,
            # Additional losses
            "additional_losses_db": additional_losses_db,
            "polarization_loss_db": polarization_loss_db,
        }
        SIM_START_TIME = _dt.datetime.now(_dt.timezone.utc)

        # Initialize live session tracking for continuous RF logging
        if const_mode == "live":
            global LIVE_SESSION_TIMESTEPS, CACHED_POLLING_INTERVAL, CACHED_RF_PARAMS
            LIVE_SESSION_ACTIVE = True
            LIVE_SESSION_START = _dt.datetime.now(_dt.timezone.utc)
            LIVE_SESSION_DURATION = duration_h * 3600.0  # Convert hours to seconds
            # Clear previous session data and cache settings for replay
            LIVE_SESSION_TIMESTEPS = []
            CACHED_POLLING_INTERVAL = refresh_sec  # In /globe, polling interval is stored in refresh_sec
            CACHED_RF_PARAMS = {
                "clutter_enable": clutter_enable,
                "clutter_values": rf.get("clutter_values"),
                "clutter_fallback": rf.get("clutter_fallback"),
                "atmospheric_mode": atmospheric_mode,
                "antenna_model": antenna_model,
                "frequency_hz": frequency_hz,
                "eirp_dbw": eirp_dbw,
                "rx_gain_dbi": rx_gain_dbi,
                "beamwidth_deg": beamwidth_deg,
                "additional_losses_db": additional_losses_db,
                "polarization_loss_db": polarization_loss_db,
            }
            PROGRESS.add_message(f"Live session started (duration: {duration_h}h)")
            # Clear atmospheric cache for new live session
            if atmospheric_mode == "enable":
                try:
                    from rf_vectorized import clear_atmospheric_cache

                    clear_atmospheric_cache()
                except ImportError:
                    pass
        else:
            LIVE_SESSION_ACTIVE = False

        # Multibeam CINR branch (GEO + Coverage + multibeam_enabled)
        # This computes a single-timestep CINR grid and skips the normal temporal flow.
        if const_mode == "geo" and locals().get("multibeam_enabled") and locals().get("multibeam_beams"):
            from csv_writers import write_multibeam_cinr_csv
            from multibeam_cinr import compute_multibeam_cinr_grid as _compute_cinr

            # Get satellite position: propagate GEO constellation to get first sat
            all_sats = propagate_satellite_positions(CONSTELLATION_EPOCH or _dt.datetime.now(_dt.timezone.utc))
            if not all_sats:
                PROGRESS.error = "No satellite position available for multibeam CINR"
                return jsonify({"ready": False, "error": PROGRESS.error})
            if len(all_sats) > 1:
                PROGRESS.add_message(
                    f"WARNING: Multibeam uses first satellite only ({all_sats[0].get('name', 'GEO-1')})"
                )
            sat = all_sats[0]

            if not multibeam_beams:
                PROGRESS.error = "Multibeam enabled but no beams defined"
                return jsonify({"ready": False, "error": PROGRESS.error})

            # Clutter function
            if clutter_enable:
                _mb_cv = rf.get("clutter_values")
                _mb_cf = rf.get("clutter_fallback")

                def _mb_clutter(lat, lon):
                    return clutter_loss_db(lat, lon, 0, loss_table=_mb_cv, fallback_db=_mb_cf)
            else:
                _mb_clutter = None

            PROGRESS.add_message(f"Computing multibeam CINR grid ({len(multibeam_beams)} beams)...")
            _http_cinr = _radio_multibeam_cinr_http(
                sat_lat=sat["lat"],
                sat_lon=sat["lon"],
                sat_alt_km=sat["alt_km"],
                beams=multibeam_beams,
                rf_params={},
                freq_reuse_factor=freq_reuse_factor,
                bandwidth_mhz=multibeam_bandwidth_mhz,
                center_lat=center_lat,
                center_lon=center_lon,
                span_km=span_km if not coverage_bbox else None,
                step_km=step_km,
                bbox=coverage_bbox,
                eirp_dbw=eirp_dbw,
                rx_gain_dbi=rx_gain_dbi,
                beamwidth_deg=beamwidth_deg,
                freq_hz=frequency_hz,
                antenna_model=antenna_model,
                min_el_deg=min_el_deg,
                max_gain_dbi=max_gain_dbi,
                ln_db=ln_db,
                ellipticity_ratio=ellipticity_ratio,
                aperture_radius_m=aperture_radius_m,
                num_elements_x=num_elements_x,
                num_elements_y=num_elements_y,
                spacing_wl=spacing_wl,
                element_exponent=element_exponent,
                additional_losses_db=additional_losses_db,
                polarization_loss_db=polarization_loss_db,
            )
            if _http_cinr is not None:
                grid, bounds = _http_cinr
            else:
                grid, bounds = _compute_cinr(
                    sat_lat=sat["lat"],
                    sat_lon=sat["lon"],
                    sat_alt_km=sat["alt_km"],
                    beams=multibeam_beams,
                    freq_reuse_factor=freq_reuse_factor,
                    bandwidth_mhz=multibeam_bandwidth_mhz,
                    center_lat=center_lat,
                    center_lon=center_lon,
                    span_km=span_km if not coverage_bbox else None,
                    step_km=step_km,
                    bbox=coverage_bbox,
                    eirp_dbw=eirp_dbw,
                    rx_gain_dbi=rx_gain_dbi,
                    beamwidth_deg=beamwidth_deg,
                    freq_hz=frequency_hz,
                    antenna_model=antenna_model,
                    min_el_deg=min_el_deg,
                    clutter_func=_mb_clutter,
                    max_gain_dbi=max_gain_dbi,
                    ln_db=ln_db,
                    ellipticity_ratio=ellipticity_ratio,
                    aperture_radius_m=aperture_radius_m,
                    num_elements_x=num_elements_x,
                    num_elements_y=num_elements_y,
                    spacing_wl=spacing_wl,
                    element_exponent=element_exponent,
                    additional_losses_db=additional_losses_db,
                    polarization_loss_db=polarization_loss_db,
                )
            PROGRESS.add_message(f"CINR grid complete: {len(grid)} points")

            # Write CSV
            now_iso = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            out_dir = resolve_output_dir()
            write_multibeam_cinr_csv(
                grid,
                now_iso,
                sat,
                multibeam_beams,
                freq_reuse_factor,
                multibeam_bandwidth_mhz,
                BASE_DIR / "multibeam_cinr.csv",
                output_dir=out_dir,
            )
            PROGRESS.add_message("Wrote multibeam_cinr.csv")

            # Build payload (static single-timestep, like fixed mode)
            # Slim grid and AOI to remove fields only needed for CSV (already written above)
            payload = {
                "aoi": _slim_aoi(COVERAGE_AOI),
                "points": all_sats,
                "grid": _slim_grid(grid),
                "bounds": bounds,
                "boundary": boundary,
                "altKm": alt_km,
                "multibeam": True,
                "multibeam_config": {
                    "beams": multibeam_beams,
                    "freq_reuse_factor": freq_reuse_factor,
                    "bandwidth_mhz": multibeam_bandwidth_mhz,
                    "num_beams": len(multibeam_beams),
                    "cinr_floor_db": cinr_floor_db,
                },
            }

            if prepare_mode:
                PROGRESS.prepared_payload = payload
                PROGRESS.prepared_boundary = boundary
                PROGRESS.complete = True
                PROGRESS.add_message("Ready! Loading visualization...")
                return jsonify({"ready": True})

            country_name = COUNTRY_DISPLAY_NAMES.get(country, "") if country else ""
            state_name = INDIA_STATES.get(state, {}).get("name", "") if state else ""

            return render_template(
                "coverage_viewer.html",
                cesium_base_url="/cesium/",
                cesium_token=CESIUM_TOKEN,
                config=payload,
                const_mode=const_mode,
                constellation_name=constellation_name,
                center_lat=center_lat,
                center_lon=center_lon,
                side_length_km=side_length_km,
                num_planes=num_planes,
                sats_per_plane=sats_per_plane,
                alt_km=alt_km,
                refresh_sec=refresh_sec,
                duration_h=duration_h,
                country_name=country_name,
                state_name=state_name,
                multibeam=True,
                cinr_floor_db=cinr_floor_db,
            )

        # Initial satellite positions and grid
        if const_mode == "fixed":
            # Fixed satellite mode: single satellite at specified position (deterministic testing)
            all_sats = [fixed_sat]
            PROGRESS.add_message(
                f"Using fixed satellite at ({fixed_sat['lat']:.4f}, {fixed_sat['lon']:.4f}, {fixed_sat['alt_km']:.0f} km)"
            )
            PROGRESS.add_message(f"Building coverage grid ({side_length_km:.0f} km side, {step_km:.0f} km step)...")

            # Build coverage grid with the fixed satellite
            grid, bounds = build_coverage_grid(
                center_lat,
                center_lon,
                step_km,
                satellites=all_sats,
                eirp_dbw=eirp_dbw,
                rx_gain_dbi=rx_gain_dbi,
                beamwidth_deg=beamwidth_deg,
                frequency_hz=frequency_hz,
                radius_km=span_km if not coverage_bbox else None,
                bbox=coverage_bbox,
                aperture_radius_m=aperture_radius_m,
                min_el_deg=min_el_deg,
                antenna_model=antenna_model,
                max_gain_dbi=max_gain_dbi,
                ln_db=ln_db,
                ellipticity_ratio=ellipticity_ratio,
                clutter_enable=clutter_enable,
                clutter_values=rf.get("clutter_values"),
                clutter_fallback=rf.get("clutter_fallback"),
                atmospheric_mode=atmospheric_mode,
                availability_percent=availability_percent,
                aperture_radius_wl=aperture_radius_wl,
                num_elements_x=num_elements_x,
                num_elements_y=num_elements_y,
                spacing_wl=spacing_wl,
                element_exponent=element_exponent,
                additional_losses_db=additional_losses_db,
                polarization_loss_db=polarization_loss_db,
            )

            PROGRESS.add_message(f"Grid complete: {len(grid)} points calculated")
            # Debug logging
            print(f"[DEBUG] Fixed mode grid bounds: {bounds}")
            if grid:
                print(f"[DEBUG] First point: grid_lat={grid[0].get('grid_lat')}, grid_lon={grid[0].get('grid_lon')}")
                print(f"[DEBUG] Last point: grid_lat={grid[-1].get('grid_lat')}, grid_lon={grid[-1].get('grid_lon')}")

            # Write single timestep to CSV
            now_iso = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            timesteps = [{"time_iso": now_iso, "grid": grid}]
            out_dir = resolve_output_dir()
            write_coverage_grid_csv(timesteps, BASE_DIR / "coverage_grid.csv", include_doppler=True, output_dir=out_dir)
            PROGRESS.add_message("Wrote coverage_grid.csv (single snapshot for fixed satellite)")

        elif const_mode == "live":
            # Propagate TLE-based satellites to appropriate time
            # For TLE reproducibility: use saved epoch if available, otherwise current time
            if USING_SAVED_EPOCH and CONSTELLATION_EPOCH:
                sim_time = CONSTELLATION_EPOCH
                print(f"[PrepareGlobe] Using saved epoch for initial propagation: {sim_time.isoformat()}")
            else:
                sim_time = _dt.datetime.now(_dt.timezone.utc)
            all_sats = propagate_satellite_positions(sim_time)
            PROGRESS.add_message(f"Propagated {len(all_sats)} satellites for coverage...")

            if coverage_bbox:
                bbox_width_km = (coverage_bbox[2] - coverage_bbox[0]) * 111.320 * math.cos(math.radians(center_lat))
                bbox_height_km = (coverage_bbox[3] - coverage_bbox[1]) * 110.574
                PROGRESS.add_message(
                    f"Building coverage grid ({bbox_width_km:.0f} x {bbox_height_km:.0f} km, {step_km:.0f} km step)..."
                )
            else:
                PROGRESS.add_message(f"Building coverage grid ({side_length_km:.0f} km side, {step_km:.0f} km step)...")

            if not all_sats:
                # No visible satellites - write N/A grid
                PROGRESS.add_message("WARNING: No satellites visible above minimum elevation, writing N/A values")
                grid, bounds = build_na_grid(
                    center_lat,
                    center_lon,
                    step_km,
                    radius_km=span_km if not coverage_bbox else None,
                    bbox=coverage_bbox,
                )
            else:
                # Build coverage grid with per-point satellite selection
                grid, bounds = build_coverage_grid(
                    center_lat,
                    center_lon,
                    step_km,
                    satellites=all_sats,
                    eirp_dbw=eirp_dbw,
                    rx_gain_dbi=rx_gain_dbi,
                    beamwidth_deg=beamwidth_deg,
                    frequency_hz=frequency_hz,
                    radius_km=span_km if not coverage_bbox else None,
                    bbox=coverage_bbox,
                    min_el_deg=min_el_deg,
                    antenna_model=antenna_model,
                    max_gain_dbi=max_gain_dbi,
                    ln_db=ln_db,
                    ellipticity_ratio=ellipticity_ratio,
                    clutter_enable=clutter_enable,
                    clutter_values=rf.get("clutter_values"),
                    clutter_fallback=rf.get("clutter_fallback"),
                    atmospheric_mode=atmospheric_mode,
                    availability_percent=availability_percent,
                    aperture_radius_wl=aperture_radius_wl,
                    num_elements_x=num_elements_x,
                    num_elements_y=num_elements_y,
                    spacing_wl=spacing_wl,
                    element_exponent=element_exponent,
                    additional_losses_db=additional_losses_db,
                    polarization_loss_db=polarization_loss_db,
                )

            PROGRESS.add_message(f"Grid complete: {len(grid)} points calculated")
            # Debug logging for grid size issue
            print(f"[DEBUG] Grid bounds: {bounds}")
            if grid:
                print(f"[DEBUG] First point: grid_lat={grid[0].get('grid_lat')}, grid_lon={grid[0].get('grid_lon')}")
                print(f"[DEBUG] Last point: grid_lat={grid[-1].get('grid_lat')}, grid_lon={grid[-1].get('grid_lon')}")

            # Write initial timestep to CSV (starts fresh file, polls will append)
            # Now using TLE-based propagation which provides velocity data for doppler
            # Use sim_time for CSV timestamp (matches propagation time for reproducibility)
            sim_time_iso = sim_time.strftime("%Y-%m-%dT%H:%M:%SZ")
            timesteps = [{"time_iso": sim_time_iso, "grid": grid}]
            out_dir = resolve_output_dir()
            write_coverage_grid_csv(timesteps, BASE_DIR / "coverage_grid.csv", include_doppler=True, output_dir=out_dir)
            PROGRESS.add_message("Started coverage_grid.csv (continuous logging enabled)")

        else:
            # Synthetic mode: Pre-compute temporal coverage grid
            PROGRESS.add_message("Computing temporal coverage grid (synthetic mode)...")

            try:
                timesteps = compute_temporal_coverage_grid(
                    start_time=CONSTELLATION_EPOCH,
                    duration_h=duration_h,
                    step_s=step_s,
                    center_lat=center_lat,
                    center_lon=center_lon,
                    radius_km=span_km if not coverage_bbox else None,
                    bbox=coverage_bbox,
                    step_km=step_km,
                    min_el_deg=min_el_deg,
                    eirp_dbw=eirp_dbw,
                    rx_gain_dbi=rx_gain_dbi,
                    beamwidth_deg=beamwidth_deg,
                    frequency_hz=frequency_hz,
                    aperture_radius_m=aperture_radius_m,
                    antenna_model=antenna_model,
                    max_gain_dbi=max_gain_dbi,
                    ln_db=ln_db,
                    ellipticity_ratio=ellipticity_ratio,
                    atmospheric_mode=atmospheric_mode,
                    availability_percent=availability_percent,
                    aperture_radius_wl=aperture_radius_wl,
                    clutter_enable=clutter_enable,
                    clutter_values=rf.get("clutter_values"),
                    clutter_fallback=rf.get("clutter_fallback"),
                    num_elements_x=num_elements_x,
                    num_elements_y=num_elements_y,
                    spacing_wl=spacing_wl,
                    element_exponent=element_exponent,
                    additional_losses_db=additional_losses_db,
                    polarization_loss_db=polarization_loss_db,
                )
            except ValueError as e:
                PROGRESS.error = str(e)
                return jsonify({"ready": False, "error": str(e)})

            if not timesteps:
                PROGRESS.error = "No visible satellites during specified time range"
                return jsonify({"ready": False, "error": PROGRESS.error})

            # Write full temporal CSV
            PROGRESS.add_message("Writing coverage data to CSV...")
            out_dir = resolve_output_dir()
            write_coverage_grid_csv(timesteps, BASE_DIR / "coverage_grid.csv", output_dir=out_dir)
            total_rows = sum(len(ts.get("grid", [])) for ts in timesteps)
            PROGRESS.add_message(f"Wrote {len(timesteps)} timesteps ({total_rows:,} rows) to coverage_grid.csv")

            # Use first timestep for visualization
            first_ts = timesteps[0]
            grid = first_ts.get("grid", [])
            bounds = first_ts.get("bounds", {})

            # Get all satellite positions from first timestep for display
            PROGRESS.add_message("Preparing satellite positions...")
            all_sats = propagate_satellite_positions(CONSTELLATION_EPOCH)

            PROGRESS.add_message(f"Grid complete: {len(grid)} points calculated (first timestep)")

        # Build payload (no best_sat_id since each grid point selects its own satellite)
        # Slim grid and AOI to remove fields only needed for CSV (already written above)
        payload = {
            "aoi": _slim_aoi(COVERAGE_AOI),
            "points": all_sats,
            "grid": _slim_grid(grid),
            "bounds": bounds,
            "boundary": boundary,
            "altKm": alt_km,  # Satellite altitude for camera positioning
        }

        # For synthetic mode: store timesteps globally for lazy loading (NOT in payload - too large!)
        if const_mode == "synthetic" and timesteps and len(timesteps) > 1:
            PRECOMPUTED_TIMESTEPS = timesteps  # Store for /timestep/<index> endpoint
            # Only send metadata to frontend (not the full timesteps array)
            payload["epoch_iso"] = CONSTELLATION_EPOCH.isoformat() if CONSTELLATION_EPOCH else None
            payload["step_s"] = step_s
            payload["num_timesteps"] = len(timesteps)

        # If in prepare mode, cache payload and return JSON
        if prepare_mode:
            PROGRESS.prepared_payload = payload
            PROGRESS.prepared_boundary = boundary
            PROGRESS.complete = True
            PROGRESS.add_message("Ready! Loading visualization...")
            return jsonify({"ready": True})

    # Get display names for overlay
    country_name = COUNTRY_DISPLAY_NAMES.get(country, "") if country else ""
    state_name = INDIA_STATES.get(state, {}).get("name", "") if state else ""

    # Detect multibeam from payload (set by multibeam branch during prepare phase)
    is_multibeam = payload.get("multibeam", False) if payload else False
    cached_cinr_floor = payload.get("multibeam_config", {}).get("cinr_floor_db", -5) if payload else -5

    # Render using Jinja2 template
    return render_template(
        "coverage_viewer.html",
        cesium_base_url="/cesium/",
        cesium_token=CESIUM_TOKEN,
        config=payload,
        const_mode=const_mode,
        constellation_name=constellation_name,
        center_lat=center_lat,
        center_lon=center_lon,
        side_length_km=side_length_km,
        num_planes=num_planes,
        sats_per_plane=sats_per_plane,
        alt_km=alt_km,
        refresh_sec=refresh_sec,
        duration_h=duration_h,
        country_name=country_name,
        state_name=state_name,
        multibeam=is_multibeam,
        cinr_floor_db=cached_cinr_floor,
    )


@APP.route("/poll")
def poll():
    """Real-time coverage updates (AJAX) - uses accelerated simulation time for synthetic, real-time for live."""
    global SIM_START_TIME, LIVE_SESSION_ACTIVE, LIVE_SESSION_TIMESTEPS, PRECOMPUTED_TIMESTEPS

    if not COVERAGE_AOI or not SIM_START_TIME:
        return jsonify({"points": [], "grid": [], "bounds": {}})

    # Check live session status and auto-stop if duration exceeded
    elapsed_seconds = 0.0
    if LIVE_SESSION_START:
        elapsed_seconds = (_dt.datetime.now(_dt.timezone.utc) - LIVE_SESSION_START).total_seconds()
        if LIVE_SESSION_ACTIVE and elapsed_seconds >= LIVE_SESSION_DURATION:
            LIVE_SESSION_ACTIVE = False
            print(f"[Poll] Live session auto-stopped after {elapsed_seconds:.1f}s")
            # Transfer accumulated timesteps for replay on auto-expire
            num_ts = len(LIVE_SESSION_TIMESTEPS)
            if num_ts > 0:
                PRECOMPUTED_TIMESTEPS = LIVE_SESSION_TIMESTEPS.copy()
                LIVE_SESSION_TIMESTEPS = []
                print(f"[Poll] Transferred {num_ts} timesteps for replay")

    try:
        lat = float(COVERAGE_AOI.get("lat", 0))
        lon = float(COVERAGE_AOI.get("lon", 0))
        side_length_km = COVERAGE_AOI.get("side_length_km")
        if side_length_km is not None:
            side_length_km = float(side_length_km)
            span_km = side_length_km / 2
        else:
            span_km = None
        coverage_bbox = COVERAGE_AOI.get("bbox")  # None or (min_lon, min_lat, max_lon, max_lat)
        step_km = float(COVERAGE_AOI.get("step_km", 25))
        min_el_deg = float(COVERAGE_AOI.get("min_el_deg", 10))
        time_multiplier = float(COVERAGE_AOI.get("time_multiplier", 18.0))
        eirp_dbw = float(COVERAGE_AOI.get("eirp_dbw", DEFAULT_EIRP_DBW))
        rx_gain_dbi = float(COVERAGE_AOI.get("rx_gain_dbi", DEFAULT_RX_GAIN_DBI))
        beamwidth_deg = float(COVERAGE_AOI.get("beamwidth_deg", 4.5))
        frequency_hz = float(COVERAGE_AOI.get("frequency_hz", 12e9))
        antenna_model = COVERAGE_AOI.get("antenna_model", "gaussian")
        aperture_radius_m = COVERAGE_AOI.get("aperture_radius_m")
        if aperture_radius_m is not None:
            aperture_radius_m = float(aperture_radius_m)
        max_gain_dbi = float(COVERAGE_AOI.get("max_gain_dbi", 30.0))
        ln_db = float(COVERAGE_AOI.get("ln_db", -20.0))
        ellipticity_ratio = float(COVERAGE_AOI.get("ellipticity_ratio", 1.0))
        const_mode = COVERAGE_AOI.get("const_mode", "synthetic")
        _category_id = int(COVERAGE_AOI.get("category_id", 52))  # noqa: F841
        # ITU-R P.618 atmospheric loss parameters
        atmospheric_mode = COVERAGE_AOI.get("atmospheric_mode", "disable")
        availability_percent = float(COVERAGE_AOI.get("availability_percent", 99.0))
        aperture_radius_wl = float(COVERAGE_AOI.get("aperture_radius_wl", 10.0))
        clutter_enable = COVERAGE_AOI.get("clutter_enable", True)
        clutter_values = COVERAGE_AOI.get("clutter_values")
        clutter_fallback = COVERAGE_AOI.get("clutter_fallback")
        # Phased array parameters
        num_elements_x = int(COVERAGE_AOI.get("num_elements_x", 8))
        num_elements_y = int(COVERAGE_AOI.get("num_elements_y", 8))
        spacing_wl = float(COVERAGE_AOI.get("spacing_wl", 0.5))
        element_exponent = float(COVERAGE_AOI.get("element_exponent", 1.3))
        # Additional losses
        additional_losses_db = float(COVERAGE_AOI.get("additional_losses_db", 2.0))
        polarization_loss_db = float(COVERAGE_AOI.get("polarization_loss_db", 0.0))
    except Exception as e:
        print(f"[Poll] Error parsing AOI: {e}")
        return jsonify({"points": [], "grid": [], "bounds": {}})

    wall_clock_now = _dt.datetime.now(_dt.timezone.utc)

    if const_mode == "live":
        # Live mode: propagate TLE-based satellites
        # For TLE reproducibility: use deterministic time when USING_SAVED_EPOCH is True
        if USING_SAVED_EPOCH and CONSTELLATION_EPOCH and SIM_START_TIME:
            real_elapsed = (wall_clock_now - SIM_START_TIME).total_seconds()
            sim_time = CONSTELLATION_EPOCH + _dt.timedelta(seconds=real_elapsed)
            print(f"[Poll] Live mode (saved epoch) - Elapsed: {real_elapsed:.1f}s, Sim time: {sim_time.isoformat()}")
        else:
            sim_time = wall_clock_now
            print(f"[Poll] Live mode - Propagated to {sim_time.isoformat()}")
        all_sats = propagate_satellite_positions(sim_time)
    else:
        # Synthetic mode: calculate accelerated simulation time
        if not CONSTELLATION_EPOCH:
            return jsonify({"points": [], "grid": [], "bounds": {}})

        real_elapsed = (wall_clock_now - SIM_START_TIME).total_seconds()
        sim_elapsed = real_elapsed * time_multiplier
        sim_time = CONSTELLATION_EPOCH + _dt.timedelta(seconds=sim_elapsed)

        print(
            f"[Poll] Synthetic mode - Real elapsed: {real_elapsed:.1f}s, Sim elapsed: {sim_elapsed:.1f}s ({sim_elapsed / 60:.1f} min)"
        )

        all_sats = propagate_satellite_positions(sim_time)

    if not all_sats:
        print(
            f"[Poll] WARNING: No satellites returned! CONSTELLATION_SATS has {len(CONSTELLATION_SATS)} entries, CONSTELLATION_EPOCH={CONSTELLATION_EPOCH}"
        )
        return jsonify({"points": [], "grid": [], "bounds": {}})

    # Debug: log satellite positions for GEO
    if const_mode == "geo":
        for sat in all_sats[:3]:  # Log first 3 satellites max
            print(
                f"[Poll] GEO Sat: name={sat.get('name')}, lat={sat.get('lat'):.2f}, lon={sat.get('lon'):.2f}, alt={sat.get('alt_km'):.0f}km"
            )

    # Build coverage grid with per-point satellite selection
    grid, bounds = build_coverage_grid(
        lat,
        lon,
        step_km,
        satellites=all_sats,  # Pass all satellites for per-point selection
        eirp_dbw=eirp_dbw,
        rx_gain_dbi=rx_gain_dbi,
        beamwidth_deg=beamwidth_deg,
        frequency_hz=frequency_hz,
        radius_km=span_km if not coverage_bbox else None,
        bbox=coverage_bbox,
        min_el_deg=min_el_deg,
        antenna_model=antenna_model,
        aperture_radius_m=aperture_radius_m,
        max_gain_dbi=max_gain_dbi,
        ln_db=ln_db,
        ellipticity_ratio=ellipticity_ratio,
        clutter_enable=clutter_enable,
        clutter_values=clutter_values,
        clutter_fallback=clutter_fallback,
        atmospheric_mode=atmospheric_mode,
        availability_percent=availability_percent,
        aperture_radius_wl=aperture_radius_wl,
        num_elements_x=num_elements_x,
        num_elements_y=num_elements_y,
        spacing_wl=spacing_wl,
        element_exponent=element_exponent,
        additional_losses_db=additional_losses_db,
        polarization_loss_db=polarization_loss_db,
    )

    # Append to CSV if live session is active (now includes doppler since we use TLE propagation)
    # Use sim_time for CSV timestamp (matches propagation time for reproducibility)
    write_error = None
    if const_mode == "live" and LIVE_SESSION_ACTIVE:
        sim_time_iso = sim_time.strftime("%Y-%m-%dT%H:%M:%SZ")
        timestep = {"time_iso": sim_time_iso, "grid": grid}
        try:
            out_dir = resolve_output_dir()
            write_coverage_grid_csv([timestep], BASE_DIR / "coverage_grid.csv", append=True, include_doppler=True, output_dir=out_dir)
        except (OSError, PermissionError) as e:
            # File locked (e.g., opened in Excel) - stop session
            LIVE_SESSION_ACTIVE = False
            write_error = f"Cannot write to CSV (file may be open in another application): {e}"
            print(f"[Poll] Write error, session stopped: {e}")

        # Accumulate timestep for replay (use /timestep field names for compatibility)
        # Note: 'satellites' matches /timestep/<idx> response format, 'points' is /poll format
        LIVE_SESSION_TIMESTEPS.append(
            {
                "time_iso": sim_time_iso,
                "grid": grid,
                "bounds": {
                    "west": bounds.get("west", bounds.get("minLon")),
                    "south": bounds.get("south", bounds.get("minLat")),
                    "east": bounds.get("east", bounds.get("maxLon")),
                    "north": bounds.get("north", bounds.get("maxLat")),
                    "latSteps": bounds.get("latSteps"),
                    "lonSteps": bounds.get("lonSteps"),
                },
                "satellites": all_sats,  # Use 'satellites' to match /timestep format
            }
        )

    return jsonify(
        {
            "points": all_sats,
            "grid": _slim_grid(grid),
            "bounds": bounds,
            "sim_time_iso": sim_time.isoformat(),
            "session_active": LIVE_SESSION_ACTIVE if const_mode == "live" else None,
            "elapsed_seconds": elapsed_seconds if const_mode == "live" else None,
            "duration_seconds": LIVE_SESSION_DURATION if const_mode == "live" else None,
            "error": write_error,
        }
    )


@APP.route("/timestep/<int:index>")
def get_timestep(index: int):
    """Return a specific pre-computed timestep by index (for synthetic + coverage playback)."""
    global PRECOMPUTED_TIMESTEPS

    want_timing = request.args.get("timing") == "1"
    t0 = time.perf_counter() if want_timing else None

    if not PRECOMPUTED_TIMESTEPS:
        return jsonify({"error": "No pre-computed timesteps available"}), 404

    if index < 0 or index >= len(PRECOMPUTED_TIMESTEPS):
        return jsonify({"error": f"Index {index} out of range (0-{len(PRECOMPUTED_TIMESTEPS) - 1})"}), 400

    ts = PRECOMPUTED_TIMESTEPS[index]
    grid = _slim_grid(ts.get("grid", []))
    result = {
        "index": index,
        "time_iso": ts.get("time_iso"),
        "grid": grid,
        "bounds": ts.get("bounds", {}),
        "satellites": ts.get("satellites", []),
    }
    if want_timing:
        result["_server_time_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        result["_grid_points"] = len(grid)
    return fast_json_response(result)


@APP.route("/trajectories")
def get_trajectories():
    """Return satellite trajectory data for all timesteps (lightweight - no grid data).

    Used by coverage-viewer.js for smooth Cesium interpolation.
    Returns position samples that Cesium's SampledPositionProperty can interpolate.
    """
    global PRECOMPUTED_TIMESTEPS, CONSTELLATION_EPOCH

    if not PRECOMPUTED_TIMESTEPS:
        return jsonify({"error": "No pre-computed timesteps available"}), 404

    # Get step_s from first timestep metadata or default
    step_s = 60
    if PRECOMPUTED_TIMESTEPS:
        first_ts = PRECOMPUTED_TIMESTEPS[0]
        step_s = first_ts.get("step_s", 60)

    trajectories = {}  # {sat_id: {name, positions: [{t, lat, lon, alt}, ...]}}

    for idx, ts in enumerate(PRECOMPUTED_TIMESTEPS):
        time_offset_s = idx * step_s
        for sat in ts.get("satellites", []):
            sat_id = str(sat.get("name") or sat.get("id") or f"sat_{idx}")
            if sat_id not in trajectories:
                trajectories[sat_id] = {"name": sat.get("name", sat_id), "positions": []}

            lat = sat.get("lat")
            lon = sat.get("lon")
            alt = sat.get("alt_km")

            if lat is not None and lon is not None and alt is not None:
                trajectories[sat_id]["positions"].append(
                    {
                        "t": time_offset_s,
                        "lat": lat,
                        "lon": lon,
                        "alt": alt,
                    }
                )

    return jsonify(
        {
            "trajectories": trajectories,
            "num_timesteps": len(PRECOMPUTED_TIMESTEPS),
            "step_s": step_s,
            "epoch_iso": CONSTELLATION_EPOCH.isoformat() if CONSTELLATION_EPOCH else None,
            "duration_s": len(PRECOMPUTED_TIMESTEPS) * step_s,
        }
    )


@APP.route("/reset_timesteps", methods=["POST"])
def reset_timesteps():
    """Reset pre-computed and live session timesteps (for testing purposes)."""
    global PRECOMPUTED_TIMESTEPS, LIVE_SESSION_TIMESTEPS
    global LIVE_FOOTPRINT_TIMESTEPS, PRECOMPUTED_FOOTPRINTS, FOOTPRINT_REPLAY_EPOCH
    global CACHED_FOOTPRINT_POLLING_INTERVAL
    PRECOMPUTED_TIMESTEPS = []
    LIVE_SESSION_TIMESTEPS = []
    LIVE_FOOTPRINT_TIMESTEPS = []
    PRECOMPUTED_FOOTPRINTS = []
    FOOTPRINT_REPLAY_EPOCH = None
    CACHED_FOOTPRINT_POLLING_INTERVAL = 5.0
    return jsonify({"status": "ok", "message": "Timesteps cleared"})


@APP.route("/stop_recording", methods=["POST"])
def stop_recording():
    """Stop live coverage recording session."""
    global LIVE_SESSION_ACTIVE, PRECOMPUTED_TIMESTEPS, LIVE_SESSION_TIMESTEPS

    elapsed_seconds = 0.0
    if LIVE_SESSION_START:
        elapsed_seconds = (_dt.datetime.now(_dt.timezone.utc) - LIVE_SESSION_START).total_seconds()

    was_active = LIVE_SESSION_ACTIVE
    LIVE_SESSION_ACTIVE = False

    # Transfer accumulated timesteps to precomputed format for immediate replay
    num_timesteps = len(LIVE_SESSION_TIMESTEPS)
    if num_timesteps > 0:
        PRECOMPUTED_TIMESTEPS = LIVE_SESSION_TIMESTEPS.copy()
        LIVE_SESSION_TIMESTEPS = []
        print(f"[Stop] Transferred {num_timesteps} timesteps to PRECOMPUTED_TIMESTEPS for replay")

    if was_active:
        print(f"[Stop] Live session stopped manually after {elapsed_seconds:.1f}s")

    return jsonify(
        {
            "stopped": True,
            "was_active": was_active,
            "elapsed_seconds": elapsed_seconds,
            "num_timesteps": num_timesteps,
            "replay_available": num_timesteps > 0,
        }
    )


@APP.route("/view_poll")
def view_poll():
    """Real-time satellite position updates for point analysis (live mode).

    Returns current satellite positions propagated from TLEs stored in CONSTELLATION_SATS.
    Called periodically by JavaScript in live point analysis mode.
    Also logs data to CSV if session is active.

    For TLE reproducibility: when USING_SAVED_EPOCH is True, satellite positions are
    calculated using CONSTELLATION_EPOCH + elapsed_time instead of datetime.now().
    This ensures identical positions when replaying a saved project.
    """
    global POINT_ANALYSIS_SESSION_ACTIVE

    if not CONSTELLATION_SATS:
        return jsonify({"satellites": [], "time_iso": "", "session_active": False})

    wall_clock_now = _dt.datetime.now(_dt.timezone.utc)

    # For TLE reproducibility: use deterministic time based on elapsed since session start
    if USING_SAVED_EPOCH and CONSTELLATION_EPOCH and POINT_ANALYSIS_SESSION_START:
        elapsed = (wall_clock_now - POINT_ANALYSIS_SESSION_START).total_seconds()
        sim_time = CONSTELLATION_EPOCH + _dt.timedelta(seconds=elapsed)
    else:
        sim_time = wall_clock_now

    positions = propagate_satellite_positions(sim_time)
    now = sim_time  # Use sim_time for timestamps in CSV and response

    # Check session status and auto-stop if duration exceeded
    # Use wall clock time for session duration (not sim_time)
    elapsed_seconds = 0.0
    write_error = None

    if POINT_ANALYSIS_SESSION_START:
        elapsed_seconds = (wall_clock_now - POINT_ANALYSIS_SESSION_START).total_seconds()
        if POINT_ANALYSIS_SESSION_ACTIVE and elapsed_seconds >= POINT_ANALYSIS_SESSION_DURATION:
            POINT_ANALYSIS_SESSION_ACTIVE = False
            print(f"[ViewPoll] Session auto-stopped after {elapsed_seconds:.1f}s (duration limit)")

    # Log to CSV if session is active
    if POINT_ANALYSIS_SESSION_ACTIVE and POINT_ANALYSIS_GROUND and POINT_ANALYSIS_RF_PARAMS:
        try:
            out_dir = resolve_output_dir()
            out_path = (out_dir / "point_analysis.csv") if out_dir is not None else (BASE_DIR / "point_analysis.csv")
            write_point_analysis_live_csv(
                satellites=positions,
                ground_lat=POINT_ANALYSIS_GROUND[0],
                ground_lon=POINT_ANALYSIS_GROUND[1],
                time_iso=now.isoformat().replace("+00:00", "Z"),
                out_path=out_path,
                rf_params=POINT_ANALYSIS_RF_PARAMS,
            )
        except (OSError, PermissionError) as e:
            # File locked (e.g., opened in Excel) - stop session
            POINT_ANALYSIS_SESSION_ACTIVE = False
            write_error = f"Cannot write to CSV (file may be open in another application): {e}"
            print(f"[ViewPoll] Write error, session stopped: {e}")

    return jsonify(
        {
            "satellites": positions,
            "time_iso": now.isoformat().replace("+00:00", "Z"),
            "session_active": POINT_ANALYSIS_SESSION_ACTIVE,
            "elapsed_seconds": elapsed_seconds,
            "duration_seconds": POINT_ANALYSIS_SESSION_DURATION,
            "error": write_error,
        }
    )


@APP.route("/stop_point_analysis", methods=["POST"])
def stop_point_analysis():
    """Stop live point analysis recording session."""
    global POINT_ANALYSIS_SESSION_ACTIVE

    elapsed_seconds = 0.0
    if POINT_ANALYSIS_SESSION_START:
        elapsed_seconds = (_dt.datetime.now(_dt.timezone.utc) - POINT_ANALYSIS_SESSION_START).total_seconds()

    was_active = POINT_ANALYSIS_SESSION_ACTIVE
    POINT_ANALYSIS_SESSION_ACTIVE = False

    if was_active:
        print(f"[StopPointAnalysis] Session stopped manually after {elapsed_seconds:.1f}s")

    return jsonify(
        {
            "stopped": True,
            "was_active": was_active,
            "elapsed_seconds": elapsed_seconds,
        }
    )


@APP.route("/clear_active_project", methods=["POST"])
def clear_active_project():
    """Clear active project (called when user clicks New Project)."""
    global ACTIVE_PROJECT_NAME
    ACTIVE_PROJECT_NAME = None
    return jsonify({"success": True})


@APP.route("/store_project_tles", methods=["POST"])
def store_project_tles():
    """
    Store TLEs from a loaded project for use in simulation.
    Called by frontend before running simulation with saved TLEs.

    Expects JSON with:
    - tles: Array of TLE objects
    - captured_at: ISO timestamp when TLEs were originally captured (for reproducibility)
    """
    global SAVED_PROJECT_TLES

    try:
        data = request.get_json()
        if not data:
            return jsonify({"success": False, "error": "No JSON data provided"}), 400

        tles = data.get("tles", [])
        if not tles:
            return jsonify({"success": False, "error": "No TLEs provided"}), 400

        # Extract captured_at timestamp for reproducibility
        captured_at = data.get("captured_at")

        # Validate TLE structure
        valid_tles = []
        for tle in tles:
            if all(k in tle for k in ("norad_id", "satname", "line1", "line2")):
                valid_tles.append(tle)

        if not valid_tles:
            return jsonify({"success": False, "error": "No valid TLEs found"}), 400

        # Store TLEs with metadata
        SAVED_PROJECT_TLES = {
            "satellites": valid_tles,
            "captured_at": captured_at,
        }
        print(
            f"[StoreProjectTLEs] Stored {len(valid_tles)} TLEs for project reproducibility (captured_at: {captured_at})"
        )

        return jsonify(
            {
                "success": True,
                "count": len(valid_tles),
                "captured_at": captured_at,
            }
        )

    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@APP.route("/get_session_tles")
def get_session_tles():
    """
    Get TLEs from the most recent API fetch.
    Called by frontend after a successful live simulation start to capture
    TLEs for saving with the project.
    """
    if SESSION_TLES is None:
        return jsonify({"success": False, "error": "No session TLEs available"}), 404

    return jsonify(
        {
            "success": True,
            "captured_at": SESSION_TLES.get("captured_at"),
            "source": SESSION_TLES.get("source"),
            "count": len(SESSION_TLES.get("satellites", [])),
            "satellites": SESSION_TLES.get("satellites", []),
        }
    )


@APP.route("/globe_progress")
def globe_progress() -> str:
    """Return current progress messages for loading page."""
    return jsonify(PROGRESS.to_dict())


@APP.route("/globe_loading")
def globe_loading():
    """Show loading page for coverage prediction with progress updates."""
    # Reset progress to prevent stale 'complete' from previous run
    PROGRESS.reset()

    # Store params in query string for the actual globe request
    params = request.args.to_dict()
    # URL-encode parameter values to prevent XSS attacks
    query_string = "&".join(f"{k}={url_quote(str(v), safe='')}" for k, v in params.items())

    return render_template(
        "loading.html",
        title="Loading Coverage...",
        heading="Preparing Coverage Prediction",
        target_url=f"/globe?{query_string}",
        progress_endpoint="/globe_progress",
    )


@APP.route("/rf_log")
def rf_log():
    """Open point analysis CSV. Check project folder first, fall back to BASE_DIR."""
    # Determine preferred output directory (active project or user's Current folder)
    out_dir = None
    try:
        out_dir = resolve_output_dir()
    except Exception:
        out_dir = None

    candidates = []
    if out_dir is not None:
        candidates.append(out_dir)
    # Also allow Active project explicit folder as candidate
    if ACTIVE_PROJECT_NAME:
        try:
            candidates.insert(0, get_project_dir(ACTIVE_PROJECT_NAME, user_id=get_user_id()))
        except RuntimeError:
            pass  # No authenticated user; skip user-scoped path

    # Finally fall back to BASE_DIR
    candidates.append(BASE_DIR)

    filename = "point_analysis.csv"
    for folder in candidates:
        path = Path(folder) / filename
        if path.exists():
            # send file as download from the folder
            return send_from_directory(str(Path(folder)), filename, as_attachment=True)

    return ("Point analysis file not found. Run a simulation first.", 404)


@APP.route("/access_report")
def access_report():
    """Access Report page — satellite visibility statistics from point_analysis.csv."""
    from access_report import build_report_context, find_output_csv

    out_dir = None
    try:
        out_dir = resolve_output_dir()
    except Exception:
        out_dir = None

    candidates: list[Path] = []
    if out_dir is not None:
        candidates.append(out_dir)
    if ACTIVE_PROJECT_NAME:
        try:
            candidates.insert(0, get_project_dir(ACTIVE_PROJECT_NAME, user_id=get_user_id()))
        except RuntimeError:
            pass
    candidates.append(BASE_DIR)

    csv_path = find_output_csv("point_analysis.csv", candidates)
    if csv_path is None:
        return ("Point analysis not found. Run a simulation first.", 404)

    download = request.args.get("download")
    context = build_report_context(csv_path, BASE_DIR)

    if download == "access_csv":
        return Response(
            context.get("access_csv", ""),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=access_intervals.csv"},
        )
    if download == "gap_csv":
        return Response(
            context.get("gap_csv", ""),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=gap_intervals.csv"},
        )

    return render_template("access_report.html", **context)


@APP.route("/coverage_log")
def coverage_log():
    """Open coverage predictions CSV. Check project folder first, fall back to BASE_DIR."""
    # Use same candidate lookup as rf_log
    out_dir = None
    try:
        out_dir = resolve_output_dir()
    except Exception:
        out_dir = None

    candidates = []
    if out_dir is not None:
        candidates.append(out_dir)
    if ACTIVE_PROJECT_NAME:
        try:
            candidates.insert(0, get_project_dir(ACTIVE_PROJECT_NAME, user_id=get_user_id()))
        except RuntimeError:
            pass  # No authenticated user; skip user-scoped path
    candidates.append(BASE_DIR)

    filename = "coverage_grid.csv"
    for folder in candidates:
        path = Path(folder) / filename
        if path.exists():
            return send_from_directory(str(Path(folder)), filename, as_attachment=True)

    return ("Coverage predictions not available. Run coverage prediction first.", 404)


@APP.route("/multibeam_log")
def multibeam_log():
    """Open multibeam CINR CSV."""
    # Use same candidate lookup as other logs (user Current/project folder, then BASE_DIR)
    out_dir = None
    try:
        out_dir = resolve_output_dir()
    except Exception:
        out_dir = None

    candidates = []
    if out_dir is not None:
        candidates.append(out_dir)
    if ACTIVE_PROJECT_NAME:
        try:
            candidates.insert(0, get_project_dir(ACTIVE_PROJECT_NAME, user_id=get_user_id()))
        except RuntimeError:
            pass  # No authenticated user; skip user-scoped path
    candidates.append(BASE_DIR)

    filename = "multibeam_cinr.csv"
    for folder in candidates:
        path = Path(folder) / filename
        if path.exists():
            return send_from_directory(str(Path(folder)), filename, as_attachment=True)

    return ("Multibeam CINR data not available. Run multibeam analysis first.", 404)


@APP.route("/country_preset/<name>")
def country_preset(name):
    """Get country preset coordinates."""
    return jsonify(COUNTRY_PRESETS.get(name, {}))


@APP.route("/states/<country>")
def get_states(country):
    """Get list of states for a country."""
    if country == "india":
        # Return sorted list of states with id and name
        states = [{"id": k, "name": v["name"]} for k, v in sorted(INDIA_STATES.items(), key=lambda x: x[1]["name"])]
        return jsonify(states)
    if country == "usa":
        states = [{"id": k, "name": v["name"]} for k, v in sorted(USA_STATES.items(), key=lambda x: x[1]["name"])]
        return jsonify(states)
    return jsonify([])


@APP.route("/state_preset/<country>/<state>")
def state_preset(country, state):
    """Get state preset coordinates."""
    if country == "india":
        return jsonify(INDIA_STATES.get(state, {}))
    if country == "usa":
        return jsonify(USA_STATES.get(state, {}))
    return jsonify({})


@APP.route("/geo_preset_info/<preset_key>")
def geo_preset_info(preset_key):
    """Get GEO preset information."""
    preset = GEO_PRESETS.get(preset_key)
    if preset:
        return jsonify(
            {
                "name": preset.get("name", preset_key),
                "description": preset.get("description", ""),
                "satellites": preset.get("satellites", []),
            }
        )
    return jsonify({"error": f"Preset '{preset_key}' not found"})


@APP.route("/antenna_pattern")
def antenna_pattern():
    """Render antenna pattern visualization."""
    params = request.args.to_dict()
    return _render_antenna_pattern(params)


# =============================================================================
# Project Save/Load Routes
# =============================================================================


@APP.route("/list_projects")
def list_projects():
    """List all saved projects (folder-based structure)."""
    projects = []

    try:
        user_id = get_user_id()
        project_root = get_user_projects_base(user_id)
    except RuntimeError:
        # Fallback for unauthenticated contexts (e.g., CLI tooling)
        user_id = None
        project_root = PROJECTS_DIR

    # Helper to enumerate downloadable files inside a project folder.
    # Currently exposes only top-level files (non-recursive) to keep the
    # dropdown concise and predictable for users. Filenames listed in
    # PROJECT_DOWNLOAD_BLACKLIST are excluded.
    def _compute_downloadables(folder: Path) -> list[dict]:
        items: list[dict] = []
        try:
            for entry in folder.iterdir():
                if not entry.is_file():
                    continue
                if entry.name in PROJECT_DOWNLOAD_BLACKLIST:
                    continue
                items.append({"filename": entry.name})
        except OSError:
            return []
        # Keep a stable, sorted order for UI
        items.sort(key=lambda x: x.get("filename", ""))
        return items

    # Scan for project folders containing config.json within the user's project root
    for config_file in project_root.glob("*/config.json"):
        project_dir = config_file.parent
        try:
            with open(config_file, encoding="utf-8") as fp:
                data = json.load(fp)
            status = data.get("status") or "READY"
            raw_size = data.get("size_mb", 0.0)
            try:
                size_mb = float(raw_size)
            except (TypeError, ValueError):
                size_mb = 0.0
            downloadable = _compute_downloadables(project_dir)
            projects.append(
                {
                    "filename": project_dir.name,
                    "name": data.get("name", project_dir.name),
                    "modified_at": data.get("modified_at", ""),
                    "constellation_mode": data.get("constellation", {}).get("mode", "synthetic"),
                    "analysis_mode": data.get("analysis", {}).get("mode", "point"),
                    "status": status,
                    "size_mb": size_mb,
                    "downloadable": downloadable,
                }
            )
        except (json.JSONDecodeError, KeyError, OSError):
            continue

    # Sort by modification date, most recent first
    projects.sort(key=lambda x: x.get("modified_at", ""), reverse=True)
    return jsonify({"projects": projects})



@APP.route("/store_last_run_config", methods=["POST"])
def store_last_run_config():
    """Persist the latest run configuration for later comparison."""
    data = request.get_json()
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid configuration payload"}), 400

    snapshot = _extract_config_snapshot(data) or {}
    payload = {
        "saved_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "config": snapshot,
    }

    # Persist in user's Current folder when possible, otherwise use global path
    try:
        out_dir = resolve_output_dir()
    except Exception:
        out_dir = None

    target_path = (out_dir / "LastRunConfig.json") if out_dir is not None else LAST_RUN_CONFIG_PATH
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with open(target_path, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, indent=2)
        return jsonify({"success": True})
    except OSError as exc:
        logging.exception("Failed to write LastRunConfig.json to %s", target_path)
        return jsonify({"error": f"Failed to store last run config: {exc}"}), 500


def _do_save_project(data: dict, user_id: str | None = None) -> None:
    """Background save operation with progress updates."""
    global SAVE_PROGRESS, ACTIVE_PROJECT_NAME

    def update_progress(msg: str):
        with SAVE_LOCK:
            SAVE_PROGRESS["messages"].append(msg)
            print(f"[Save] {msg}")

    def _atomic_write_config(status: str) -> None:
        """Best-effort atomic write of config.json with a given status.

        Writes to a temporary file then renames it into place. Falls back
        silently on errors so that a failed status update never breaks
        the main save flow.
        """
        try:
            # Use the latest view of data and just override status
            payload = dict(data)
            payload["status"] = status

            tmp_path = config_path.with_suffix(".json.tmp")
            final_path = config_path
            tmp_path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            tmp_path.replace(final_path)
        except Exception as e:  # noqa: BLE001
            print(f"[Save] Warning: Failed to update config status to {status}: {e}")

    try:
        project_name = data.get("name", "").strip()
        safe_name = sanitize_project_name(project_name)
        if user_id:
            project_dir = get_project_dir(project_name, user_id=user_id)
        else:
            project_dir = PROJECTS_DIR / safe_name
        config_path = project_dir / "config.json"
        update_progress("Creating project folder...")
        project_dir.mkdir(parents=True, exist_ok=True)

        # Add metadata
        now = _dt.datetime.now(_dt.timezone.utc).isoformat()
        data["version"] = "1.0"
        data["modified_at"] = now
        if not config_path.exists():
            data["created_at"] = now

        # Check for recorded session to save as replay.json in project folder
        # Snapshot with list() for thread safety; fall back to PRECOMPUTED_*
        # in case recording was already stopped (LIVE_* cleared).
        timesteps_src = list(LIVE_SESSION_TIMESTEPS or PRECOMPUTED_TIMESTEPS)
        if timesteps_src:
            num_timesteps = len(timesteps_src)
            update_progress(f"Writing replay data ({num_timesteps} timesteps)...")
            replay_path = project_dir / "replay.json"
            replay_data = {
                "version": "1.0",
                "timesteps": timesteps_src,
                "epoch_iso": CONSTELLATION_EPOCH.isoformat() if CONSTELLATION_EPOCH else None,
                "step_s": CACHED_POLLING_INTERVAL,
                "num_timesteps": num_timesteps,
                "saved_at": now,
                # Store country/state for boundary loading during replay
                "country": COVERAGE_AOI.get("country") if COVERAGE_AOI else None,
                "state": COVERAGE_AOI.get("state") if COVERAGE_AOI else None,
                # Store RF settings used during recording for reference
                "rf_settings": {
                    "clutter_enabled": CACHED_RF_PARAMS.get("clutter_enable", False),
                    "atmospheric_mode": CACHED_RF_PARAMS.get("atmospheric_mode", "disable"),
                    "antenna_model": CACHED_RF_PARAMS.get("antenna_model", "gaussian"),
                    "frequency_hz": CACHED_RF_PARAMS.get("frequency_hz") or CACHED_RF_PARAMS.get("freq_hz"),
                    "eirp_dbw": CACHED_RF_PARAMS.get("eirp_dbw"),
                },
            }
            try:
                with open(replay_path, "w", encoding="utf-8") as f:
                    json.dump(replay_data, f)
                data["has_replay"] = True
            except OSError as e:
                # Log but don't fail the main save
                print(f"Warning: Failed to save replay file: {e}")
                data["has_replay"] = False
        else:
            data["has_replay"] = False

        # Save footprint replay if available
        # Snapshot with list() for thread safety; fall back to PRECOMPUTED_*
        footprints_src = list(LIVE_FOOTPRINT_TIMESTEPS or PRECOMPUTED_FOOTPRINTS)
        if footprints_src:
            num_fp_timesteps = len(footprints_src)
            update_progress(f"Writing footprint replay data ({num_fp_timesteps} timesteps)...")
            footprint_replay_path = project_dir / "footprint_replay.json"
            footprint_replay_data = {
                "version": "1.0",
                "timesteps": footprints_src,
                "epoch_iso": CONSTELLATION_EPOCH.isoformat() if CONSTELLATION_EPOCH else None,
                "step_s": CACHED_FOOTPRINT_POLLING_INTERVAL,
                "num_timesteps": num_fp_timesteps,
                "saved_at": now,
                "rx_power_threshold_dbm": FOOTPRINT_RX_POWER_THRESHOLD,
                "rf_settings": FOOTPRINT_RF_PARAMS,
            }
            try:
                with open(footprint_replay_path, "w", encoding="utf-8") as f:
                    json.dump(footprint_replay_data, f)
                data["has_footprint_replay"] = True
            except (OSError, TypeError, ValueError) as e:
                print(f"Warning: Failed to save footprint replay file: {e}")
                data["has_footprint_replay"] = False
        else:
            data["has_footprint_replay"] = False

        # Copy CSVs from the user's Current folder into the saved project folder.
        # If a file isn't present in Current, fall back to BASE_DIR.
        # Clear any existing files in the saved project folder so overwrites
        # replace previous outputs instead of leaving stale files behind.
        

        csv_files_copied = []
        for csv_name in [
            "point_analysis.csv",
            "coverage_grid.csv",
            "satellite_footprint.csv",
            "multibeam_cinr.csv",
            "multibeam_footprint.csv",
        ]:
            src_csv = None
            if user_id:
                try:
                    current_folder = get_project_dir(CURRENT_PROJECT_FOLDER, user_id=user_id)
                    candidate = current_folder / csv_name
                    if candidate.exists():
                        src_csv = candidate
                except Exception:
                    src_csv = None

            # Fallback to BASE_DIR if not present in Current
            if src_csv is None:
                candidate = BASE_DIR / csv_name
                if candidate.exists():
                    src_csv = candidate

            if src_csv is not None and src_csv.exists():
                update_progress(f"Copying {csv_name}...")
                dst_csv = project_dir / csv_name
                try:
                    shutil.copy2(str(src_csv), str(dst_csv))
                    csv_files_copied.append(csv_name)
                except OSError as e:
                    print(f"Warning: Failed to copy {csv_name}: {e}")

        # Also copy LastRunConfig.json from Current (or global) if present
        try:
            last_src = None
            if user_id:
                current_folder = get_project_dir(CURRENT_PROJECT_FOLDER, user_id=user_id)
                candidate = current_folder / "LastRunConfig.json"
                if candidate.exists():
                    last_src = candidate
            if last_src is None:
                candidate = LAST_RUN_CONFIG_PATH
                if candidate.exists():
                    last_src = candidate

            if last_src is not None and last_src.exists():
                update_progress("Copying LastRunConfig.json...")
                try:
                    shutil.copy2(str(last_src), str(project_dir / "LastRunConfig.json"))
                    csv_files_copied.append("LastRunConfig.json")
                except OSError as e:
                    print(f"Warning: Failed to copy LastRunConfig.json: {e}")
        except Exception:
            pass

        # Generate access report CSVs if point_analysis.csv was copied
        if "point_analysis.csv" in csv_files_copied:
            const_mode = data.get("constellation", {}).get("mode", "")
            if const_mode in ("synthetic", "live"):
                try:
                    from access_report import compute_and_write_csvs
                    update_progress("Generating access report CSVs...")
                    compute_and_write_csvs(project_dir / "point_analysis.csv", project_dir)
                except Exception as e:
                    print(f"Warning: Failed to generate access report CSVs: {e}")

        # Compute total project size (in MB) based on all files in the folder
        try:
            total_bytes = 0
            for path in project_dir.rglob("*"):
                if path.is_file():
                    try:
                        total_bytes += path.stat().st_size
                    except OSError:
                        continue
            data["size_mb"] = round(total_bytes / (1024 * 1024), 3) if total_bytes > 0 else 0.0
        except OSError as e:
            print(f"Warning: Failed to compute project size for {project_dir}: {e}")
            data["size_mb"] = 0.0

        # Finalize config with computed size and mark project as READY
        update_progress("Writing configuration...")
        _atomic_write_config("READY")

        # Set active project name
        ACTIVE_PROJECT_NAME = safe_name

        update_progress("Done")

        with SAVE_LOCK:
            SAVE_PROGRESS["complete"] = True
            SAVE_PROGRESS["success"] = True
            SAVE_PROGRESS["result"] = {
                "success": True,
                "filename": safe_name,
                "message": f"Project '{project_name}' saved",
                "csv_files_copied": csv_files_copied,
            }

    except Exception as e:  # noqa: BLE001
        # Mark project as FAILED if we have enough context to do so.
        try:
            if "config_path" in locals():
                _atomic_write_config("FAILED")
        except Exception:
            # Never let status update mask the original error
            pass
        with SAVE_LOCK:
            SAVE_PROGRESS["messages"].append(f"Error: {str(e)}")
            SAVE_PROGRESS["complete"] = True
            SAVE_PROGRESS["success"] = False
            SAVE_PROGRESS["error"] = str(e)


@APP.route("/save_progress")
def save_progress():
    """Return current save operation progress."""
    with SAVE_LOCK:
        return jsonify(SAVE_PROGRESS.copy())


@APP.route("/save_run_config", methods=["POST"])
def save_run_config():
    """Auto-save run configuration to root directory alongside CSVs."""
    data = request.get_json()
    if not data:
        return jsonify({"error": "No data provided"}), 400

    data["auto_saved"] = True
    data["saved_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat()

    config_path = BASE_DIR / "config.json"
    try:
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        return jsonify({"success": True})
    except OSError as e:
        print(f"[Run Config] Failed to write config.json: {e}")
        return jsonify({"error": str(e)}), 500


@APP.route("/save_project", methods=["POST"])
def save_project():
    """Save current configuration as a project in folder structure.

    Uses background thread for long operations (replay data can be large).
    Frontend polls /save_progress for real-time status updates.
    """
    global SAVE_PROGRESS

    data = request.get_json()
    if not data:
        return jsonify({"error": "No data provided"}), 400

    project_name = data.get("name", "").strip()
    if not project_name:
        return jsonify({"error": "Project name is required"}), 400

    # Determine user scope for project operations
    try:
        current_user_id = get_user_id()
    except RuntimeError:
        current_user_id = None

    # Sanitize project name for folder
    safe_name = sanitize_project_name(project_name)
    if not safe_name:
        return jsonify({"error": "Invalid project name"}), 400

    # Get project directory path (scoped to current user when available)
    if current_user_id:
        project_dir = get_project_dir(project_name, user_id=current_user_id)
    else:
        project_dir = PROJECTS_DIR / safe_name

    # SECURITY: Prevent path traversal
    if not project_dir.resolve().is_relative_to(PROJECTS_DIR.resolve()):
        return jsonify({"error": "Invalid project path"}), 400

    config_path = project_dir / "config.json"

    # Check for duplicates if not explicitly overwriting
    overwrite = data.get("overwrite", False)
    if project_dir.exists() and config_path.exists() and not overwrite:
        return jsonify(
            {"error": "duplicate", "message": f"Project '{project_name}' already exists", "filename": safe_name}
        ), 409

    # Check if a save is already in progress
    with SAVE_LOCK:
        if SAVE_PROGRESS["active"] and not SAVE_PROGRESS["complete"]:
            return jsonify({"error": "Save already in progress"}), 409

        # Reset progress state for new save
        SAVE_PROGRESS = {
            "active": True,
            "messages": [],
            "complete": False,
            "success": False,
            "error": None,
            "result": None,
        }

    # Start background save thread
    save_thread = threading.Thread(target=_do_save_project, args=(data, current_user_id), daemon=True)
    save_thread.start()

    # Return immediately - frontend will poll /save_progress
    return jsonify({"started": True, "message": "Save started"})


@APP.route("/import_project", methods=["POST"])
@login_required
def import_project():
    """Import a project from a validated JSON config file.

    Expects multipart/form-data with a single field 'config_file'. The
    JSON payload is validated via cli_config.validate_config(), and on
    success a new project folder is created containing only config.json.
    """

    file = request.files.get("config_file")
    if file is None or not file.filename:
        return jsonify({"error": "No file provided"}), 400

    filename = file.filename
    if not filename.lower().endswith(".json"):
        return jsonify({"error": "Only .json config files are supported"}), 400

    # Read into memory (configs are small) and enforce max size limit
    try:
        raw_bytes = file.read()
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": f"Failed to read upload: {exc}"}), 400

    if not raw_bytes:
        return jsonify({"error": "Empty config file"}), 400

    if len(raw_bytes) > IMPORT_CONFIG_MAX_BYTES:
        return jsonify({"error": "Config file too large (max 200 KB)"}), 413

    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return jsonify({"error": "Malformed JSON", "details": str(exc)}), 400

    if not isinstance(payload, dict):
        return jsonify({"error": "Config must be a JSON object"}), 400

    # Normalize GUI/CLI differences then validate schema
    normalize_config(payload)
    errors = validate_config(payload)
    if errors:
        return jsonify({"error": "Invalid config", "messages": errors}), 400

    # Project name extraction + sanitization
    raw_name = str(payload.get("name", "")).strip()
    if not raw_name:
        return jsonify({"error": "Invalid config: missing 'name' field"}), 400

    safe_name = sanitize_project_name(raw_name)
    if not safe_name:
        return jsonify({"error": "Invalid project name"}), 400
    if len(safe_name) > 128:
        return jsonify({"error": "Project name too long"}), 400

    # Determine user-scoped project directory
    try:
        current_user_id = get_user_id()
        project_dir = get_project_dir(raw_name, user_id=current_user_id)
    except RuntimeError:
        current_user_id = None
        project_dir = PROJECTS_DIR / safe_name

    # SECURITY: Prevent path traversal
    if not project_dir.resolve().is_relative_to(PROJECTS_DIR.resolve()):
        return jsonify({"error": "Invalid project path"}), 400

    config_path = project_dir / "config.json"

    # Duplicate check with optional overwrite toggle
    overwrite_flag = request.args.get("overwrite", "0").lower() in {"1", "true", "yes"}
    if project_dir.exists() and config_path.exists() and not overwrite_flag:
        return jsonify({"error": "duplicate", "name": safe_name}), 409

    try:
        # Ensure project folder exists; on overwrite we now preserve any
        # existing files in the saved project path.
        project_dir.mkdir(parents=True, exist_ok=True)

        # Attach basic metadata expected by /list_projects and viewers
        now_iso = _dt.datetime.now(_dt.timezone.utc).isoformat()
        payload.setdefault("version", "1.0")
        payload.setdefault("name", raw_name)
        payload["modified_at"] = now_iso
        if not config_path.exists():
            payload.setdefault("created_at", now_iso)
        payload.setdefault("status", "READY")
        payload.setdefault("size_mb", 0.0)

        tmp_path = config_path.with_suffix(".json.tmp")
        with open(tmp_path, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, indent=2)
        tmp_path.replace(config_path)
    except OSError as exc:
        logging.exception("Failed to import project '%s'", safe_name)
        return jsonify({"error": "Failed to create project", "details": str(exc)}), 500

    return jsonify({"success": True, "name": safe_name})


@APP.route("/load_project/<name>")
def load_project(name):
    """Load a saved project configuration from folder structure."""
    global ACTIVE_PROJECT_NAME

    # Sanitize name
    safe_name = sanitize_project_name(name)
    if not safe_name:
        return jsonify({"error": "Invalid project name"}), 400

    try:
        project_dir = get_project_dir(name, user_id=get_user_id())
    except RuntimeError:
        project_dir = PROJECTS_DIR / safe_name
    config_path = project_dir / "config.json"

    # SECURITY: Prevent path traversal
    if not project_dir.resolve().is_relative_to(PROJECTS_DIR.resolve()):
        return jsonify({"error": "Invalid project path"}), 400

    if not config_path.exists():
        return jsonify({"error": f"Project '{name}' not found"}), 404

    try:
        with open(config_path, encoding="utf-8") as f:
            data = json.load(f)

        # Check if replay file exists in project folder
        replay_path = project_dir / "replay.json"

        if replay_path.exists():
            try:
                with open(replay_path, encoding="utf-8") as f:
                    replay_meta = json.load(f)
                data["replay_available"] = True
                data["replay_info"] = {
                    "num_timesteps": replay_meta.get("num_timesteps"),
                    "epoch_iso": replay_meta.get("epoch_iso"),
                    "step_s": replay_meta.get("step_s"),
                    "saved_at": replay_meta.get("saved_at"),
                    "rf_settings": replay_meta.get("rf_settings", {}),
                }
                print(f"[Load] Found replay file with {replay_meta.get('num_timesteps')} timesteps")
            except json.JSONDecodeError as e:
                print(f"[Load] Warning: Corrupted replay file: {e}")
                data["replay_available"] = False
                data["replay_error"] = {
                    "type": "corrupted",
                    "message": f"JSON parse error at line {e.lineno}, column {e.colno}",
                    "details": str(e.msg),
                }
            except OSError as e:
                print(f"[Load] Warning: Could not read replay file: {e}")
                data["replay_available"] = False
                data["replay_error"] = {"type": "read_error", "message": f"Could not read file: {e}"}
        else:
            data["replay_available"] = False

        # Check for footprint replay file in project folder
        footprint_replay_path = project_dir / "footprint_replay.json"
        if footprint_replay_path.exists():
            try:
                with open(footprint_replay_path, encoding="utf-8") as f:
                    fp_replay_meta = json.load(f)
                data["footprint_replay_available"] = True
                data["footprint_replay_info"] = {
                    "num_timesteps": fp_replay_meta.get("num_timesteps"),
                    "epoch_iso": fp_replay_meta.get("epoch_iso"),
                    "step_s": fp_replay_meta.get("step_s"),
                    "rx_power_threshold_dbm": fp_replay_meta.get("rx_power_threshold_dbm"),
                    "saved_at": fp_replay_meta.get("saved_at"),
                    "rf_settings": fp_replay_meta.get("rf_settings", {}),
                }
                print(f"[Load] Found footprint replay file with {fp_replay_meta.get('num_timesteps')} timesteps")
            except json.JSONDecodeError as e:
                print(f"[Load] Warning: Corrupted footprint replay file: {e}")
                data["footprint_replay_available"] = False
                data["footprint_replay_error"] = {
                    "type": "corrupted",
                    "message": f"JSON parse error at line {e.lineno}, column {e.colno}",
                    "details": str(e.msg),
                }
            except OSError as e:
                print(f"[Load] Warning: Could not read footprint replay file: {e}")
                data["footprint_replay_available"] = False
                data["footprint_replay_error"] = {
                    "type": "read_error",
                    "message": f"Could not read file: {e}",
                }
        else:
            data["footprint_replay_available"] = False

        # Include project name for replay loading
        data["project_name"] = safe_name

        # Set active project name
        ACTIVE_PROJECT_NAME = safe_name

        return jsonify(data)
    except json.JSONDecodeError:
        return jsonify({"error": "Invalid project file format"}), 400
    except OSError as e:
        return jsonify({"error": f"Failed to load: {str(e)}"}), 500


@APP.route("/delete_project/<name>", methods=["DELETE", "POST"])
def delete_project(name):
    """Delete a project folder and all its contents."""
    global ACTIVE_PROJECT_NAME

    # Sanitize name
    safe_name = sanitize_project_name(name)

    # SECURITY: Validate not empty after sanitization
    if not safe_name:
        return jsonify({"error": "Invalid project name"}), 400

    try:
        project_dir = get_project_dir(name, user_id=get_user_id())
    except RuntimeError:
        project_dir = PROJECTS_DIR / safe_name

    # SECURITY: Prevent path traversal - verify inside PROJECTS_DIR
    if not project_dir.resolve().is_relative_to(PROJECTS_DIR.resolve()):
        return jsonify({"error": "Invalid project path"}), 400

    if not project_dir.exists():
        return jsonify({"error": f"Project '{name}' not found"}), 404

    try:
        # List files being deleted for response
        deleted_files = [f.name for f in project_dir.iterdir() if f.is_file()]

        # Delete entire project folder
        # On Windows (especially with OneDrive), use native rd command
        # which handles folder locks better than Python's shutil.rmtree
        if sys.platform == "win32":
            # Use rd /s /q for recursive quiet deletion
            result = subprocess.run(["cmd", "/c", "rd", "/s", "/q", str(project_dir)], capture_output=True, text=True)
            if result.returncode != 0 and project_dir.exists():
                # Fallback to shutil if rd fails but folder still exists
                shutil.rmtree(project_dir)
        else:
            shutil.rmtree(project_dir)

        # Clear active project if it matches
        if ACTIVE_PROJECT_NAME == safe_name:
            ACTIVE_PROJECT_NAME = None

        return jsonify({"success": True, "deleted_files": deleted_files, "deleted_folder": safe_name})
    except OSError as e:
        return jsonify({"error": f"Failed to delete: {str(e)}"}), 500


@APP.route("/cesium/<path:filename>")
def serve_cesium(filename):
    """Serve Cesium static files."""
    return send_from_directory(str(CESIUM_LOCAL), filename)


@APP.route("/clear_current", methods=["POST"])
@login_required
def clear_current():
    """Clear CSV/JSON output files from the current working folder for the logged-in user.

    This deletes only files with .csv or .json extensions inside the user's
    `projects/<user_id>/Current/` folder and returns a list of deleted files.
    """
    try:
        user_id = get_user_id()
    except RuntimeError:
        return jsonify({"error": "Unauthenticated"}), 403

    current_dir = get_project_dir(CURRENT_PROJECT_FOLDER, user_id=user_id)
    # Ensure directory exists
    current_dir.mkdir(parents=True, exist_ok=True)

    deleted_files: list[str] = []
    try:
        for p in current_dir.iterdir():
            if not p.is_file():
                continue
            if p.suffix.lower() in {".csv", ".json"}:
                try:
                    p.unlink()
                    deleted_files.append(p.name)
                except OSError:
                    logging.exception("Failed to delete file in Current folder: %s", p)
        return jsonify({"success": True, "deleted_files": deleted_files})
    except OSError as e:
        return jsonify({"error": f"Failed to clear Current folder: {str(e)}"}), 500


@APP.route("/docs/user-manual")
def serve_user_manual():
    """Serve the User Manual PDF."""
    return send_from_directory(str(USER_MANUAL_DIR), "User-Manual.pdf")


@APP.route("/load_replay/<name>", methods=["POST"])
def load_replay(name):
    """Load replay timesteps from folder/replay.json into PRECOMPUTED_TIMESTEPS."""
    global PRECOMPUTED_TIMESTEPS, CONSTELLATION_EPOCH, REPLAY_BOUNDARY

    safe_name = sanitize_project_name(name)
    if not safe_name:
        return jsonify({"error": "Invalid project name"}), 400

    try:
        project_dir = get_project_dir(name, user_id=get_user_id())
    except RuntimeError:
        project_dir = PROJECTS_DIR / safe_name
    replay_path = project_dir / "replay.json"

    # SECURITY: Prevent path traversal
    if not project_dir.resolve().is_relative_to(PROJECTS_DIR.resolve()):
        return jsonify({"error": "Invalid project path"}), 400

    if not replay_path.exists():
        return jsonify({"error": "Replay file not found"}), 404

    try:
        with open(replay_path, encoding="utf-8") as f:
            data = json.load(f)

        PRECOMPUTED_TIMESTEPS = data.get("timesteps", [])

        epoch_str = data.get("epoch_iso")
        if epoch_str:
            CONSTELLATION_EPOCH = _dt.datetime.fromisoformat(epoch_str.replace("Z", "+00:00"))

        # Load boundary for masking based on saved country/state
        country = data.get("country")
        state = data.get("state")
        REPLAY_BOUNDARY = None
        if country:
            try:
                REPLAY_BOUNDARY = load_country_boundary(
                    country,
                    BOUNDARIES_DIR,
                    lambda msg: print(f"[LoadReplay] {msg}"),
                    state_code=state if state else None,
                )
                print(f"[LoadReplay] Loaded boundary for {country}" + (f"/{state}" if state else ""))
            except Exception as e:
                print(f"[LoadReplay] Warning: Could not load boundary: {e}")

        print(f"[LoadReplay] Loaded {len(PRECOMPUTED_TIMESTEPS)} timesteps from {replay_path}")

        return jsonify(
            {
                "success": True,
                "loaded": len(PRECOMPUTED_TIMESTEPS),
                "epoch_iso": epoch_str,
                "step_s": data.get("step_s"),
                "country": country,
                "state": state,
            }
        )
    except json.JSONDecodeError:
        return jsonify({"error": "Invalid replay file format"}), 400
    except OSError as e:
        return jsonify({"error": f"Failed to load: {str(e)}"}), 500


@APP.route("/load_footprint_replay/<name>", methods=["POST"])
def load_footprint_replay(name: str):
    """Load footprint replay timesteps into PRECOMPUTED_FOOTPRINTS."""
    global PRECOMPUTED_FOOTPRINTS, FOOTPRINT_RX_POWER_THRESHOLD, FOOTPRINT_RF_PARAMS
    global CACHED_FOOTPRINT_POLLING_INTERVAL, FOOTPRINT_REPLAY_EPOCH

    safe_name = sanitize_project_name(name)
    if not safe_name:
        return jsonify({"error": "Invalid project name"}), 400

    try:
        project_dir = get_project_dir(name, user_id=get_user_id())
    except RuntimeError:
        project_dir = PROJECTS_DIR / safe_name
    replay_path = project_dir / "footprint_replay.json"

    # SECURITY: Prevent path traversal
    if not project_dir.resolve().is_relative_to(PROJECTS_DIR.resolve()):
        return jsonify({"error": "Invalid project path"}), 400

    if not replay_path.exists():
        return jsonify({"error": "Footprint replay file not found"}), 404

    try:
        with open(replay_path, encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        return jsonify({"error": f"Corrupted replay file: {e}"}), 400

    PRECOMPUTED_FOOTPRINTS = data.get("timesteps", [])
    FOOTPRINT_RX_POWER_THRESHOLD = data.get("rx_power_threshold_dbm", -110.0)
    FOOTPRINT_RF_PARAMS = data.get("rf_settings", {})
    CACHED_FOOTPRINT_POLLING_INTERVAL = data.get("step_s", 5)

    epoch_str = data.get("epoch_iso")
    if epoch_str:
        FOOTPRINT_REPLAY_EPOCH = _dt.datetime.fromisoformat(epoch_str.replace("Z", "+00:00"))
    else:
        FOOTPRINT_REPLAY_EPOCH = None

    print(f"[LoadFootprintReplay] Loaded {len(PRECOMPUTED_FOOTPRINTS)} timesteps from {replay_path}")

    return jsonify(
        {
            "success": True,
            "num_timesteps": len(PRECOMPUTED_FOOTPRINTS),
            "step_s": data.get("step_s", 5),
        }
    )


# =============================================================================
# Satellite Footprint Mode Routes
# =============================================================================


@APP.route("/footprint_loading")
def footprint_loading():
    """Loading screen for footprint computation."""
    # Reset progress to prevent stale 'complete' from previous run
    PROGRESS.reset()

    # Store params in query string for the actual footprint request
    params = request.args.to_dict()
    params["prepare"] = "1"  # Add prepare flag
    # URL-encode parameter values to prevent XSS attacks
    query_string = "&".join(f"{k}={url_quote(str(v), safe='')}" for k, v in params.items())

    return render_template(
        "loading.html",
        title="Footprint",
        heading="Computing Satellite Footprints",
        target_url=f"/footprint?{query_string}",
        progress_endpoint="/footprint_progress",
    )


@APP.route("/footprint_progress")
def footprint_progress():
    """Return progress of footprint computation."""
    return jsonify(PROGRESS.to_dict())


@APP.route("/footprint")
def footprint():
    """Satellite footprint viewer - shows coverage polygons for each satellite."""
    global FOOTPRINT_SESSION_ACTIVE, FOOTPRINT_SESSION_START, FOOTPRINT_SESSION_DURATION
    global FOOTPRINT_RX_POWER_THRESHOLD, FOOTPRINT_RF_PARAMS
    global PRECOMPUTED_FOOTPRINTS, PRECOMPUTED_TIMESTEPS
    global CONSTELLATION_EPOCH, CONSTELLATION_SATS, SIM_START_TIME
    global SAVED_PROJECT_TLES, SESSION_TLES, USING_SAVED_EPOCH
    global CACHED_RF_PARAMS, MULTIBEAM_FOOTPRINT_DATA
    global LIVE_FOOTPRINT_TIMESTEPS, CACHED_FOOTPRINT_POLLING_INTERVAL, FOOTPRINT_REPLAY_EPOCH

    if not HAS_FOOTPRINT:
        return "Footprint module not available", 500

    params = request.args

    # Check for replay mode FIRST (before ready check)
    if params.get("replay_mode") == "1":
        if not PRECOMPUTED_FOOTPRINTS:
            return "No footprint replay data loaded. Please load a project with recorded footprint session first.", 400

        step_s = CACHED_FOOTPRINT_POLLING_INTERVAL
        epoch_iso = FOOTPRINT_REPLAY_EPOCH.isoformat() if FOOTPRINT_REPLAY_EPOCH else None

        return render_template(
            "footprint_viewer.html",
            config={**FOOTPRINT_RF_PARAMS, "step_s": step_s},
            cesium_token=CESIUM_TOKEN,
            cesium_base_url="/cesium/",
            const_mode="replay",
            constellation_name="Footprint Replay",
            refresh_sec=step_s,
            duration_h=0,
            num_timesteps=len(PRECOMPUTED_FOOTPRINTS),
            rx_power_threshold_dbm=FOOTPRINT_RX_POWER_THRESHOLD,
            epoch_iso=epoch_iso,
        )

    # Check for ready mode (data already prepared)
    if params.get("ready") == "1":
        is_multibeam = CACHED_RF_PARAMS.get("multibeam", False)
        config = {**CACHED_RF_PARAMS}
        if is_multibeam and MULTIBEAM_FOOTPRINT_DATA:
            config.update(MULTIBEAM_FOOTPRINT_DATA)
        return render_template(
            "footprint_viewer.html",
            config=config,
            cesium_token=CESIUM_TOKEN,
            cesium_base_url="/cesium/",
            const_mode=CACHED_RF_PARAMS.get("const_mode", "synthetic"),
            constellation_name=CACHED_RF_PARAMS.get("constellation_name", "Constellation"),
            refresh_sec=CACHED_RF_PARAMS.get("refresh_sec", 5),
            duration_h=CACHED_RF_PARAMS.get("duration_h", 0.25),
            num_timesteps=len(PRECOMPUTED_FOOTPRINTS),
            rx_power_threshold_dbm=FOOTPRINT_RX_POWER_THRESHOLD,
            multibeam=is_multibeam,
        )

    # Check for prepare mode
    if params.get("prepare") != "1":
        # Redirect to loading page
        return redirect("/footprint_loading?" + request.query_string.decode())

    # Parse parameters
    const_mode = params.get("const_mode", "synthetic")
    PROGRESS.reset()
    print(f"[DEBUG] /footprint prepare: const_mode={const_mode}", flush=True)
    PROGRESS.add_message("[Footprint] Initializing...")

    # RF parameters
    rf = parse_rf_params(params)
    rf_params = {
        "eirp_dbw": rf["eirp_dbw"],
        "rx_gain_dbi": rf["rx_gain_dbi"],
        "freq_hz": rf["freq_hz"],
        "antenna_model": rf["antenna_model"],
        "beamwidth_deg": rf["beamwidth_deg"],
        "aperture_radius_m": rf["aperture_radius_m"],
        "max_gain_dbi": rf["max_gain_dbi"],
        "ln_db": rf["ln_db"],
        "ellipticity_ratio": rf["ellipticity_ratio"],
        "num_elements_x": rf["num_elements_x"],
        "num_elements_y": rf["num_elements_y"],
        "spacing_wl": rf["spacing_wl"],
        "element_exponent": rf["element_exponent"],
        "additional_losses_db": rf["additional_losses_db"],
        "polarization_loss_db": rf["polarization_loss_db"],
    }

    # Footprint specific
    rx_power_threshold_dbm = _get_float(params, "rx_power_threshold_dbm", -110.0)
    FOOTPRINT_RX_POWER_THRESHOLD = rx_power_threshold_dbm
    FOOTPRINT_RF_PARAMS = rf_params

    def progress_cb(msg, pct=None):
        """Progress callback that updates both console and browser."""
        PROGRESS.add_message(f"[Footprint] {msg}")

    # Build constellation based on mode
    if const_mode == "live":
        # Live mode
        PROGRESS.add_message("[Footprint] Fetching live satellite TLEs...")

        category_id = int(params.get("live_constellation", 52))
        max_sats = int(params.get("max_sats", 100))
        tle_source = params.get("tle_source", "celestrak")
        recording_duration_h = float(params.get("live_recording_duration_h", 0.5))

        # Check for saved TLEs
        use_saved_tles = params.get("use_saved_tles") == "1" and SAVED_PROJECT_TLES
        if use_saved_tles and SAVED_PROJECT_TLES:
            tles = SAVED_PROJECT_TLES.get("satellites", [])[:max_sats]
            captured_at = SAVED_PROJECT_TLES.get("captured_at")
            if captured_at:
                CONSTELLATION_EPOCH = _dt.datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
                USING_SAVED_EPOCH = True
            constellation_name = f"Saved TLEs ({len(tles)} sats)"
        else:
            # Fetch from API
            USING_SAVED_EPOCH = False
            if tle_source == "celestrak" and HAS_CELESTRAK:
                tles = celestrak_api.get_constellation_tles(category_id, max_sats, progress_cb)
            elif HAS_N2YO:
                tles = n2yo_api.get_constellation_tles(category_id, max_sats, progress_cb)
            else:
                return "No TLE source available", 500

            CONSTELLATION_EPOCH = _dt.datetime.now(_dt.timezone.utc)
            constellation_name = f"Live ({len(tles)} sats)"

            # Store for reproducibility
            SESSION_TLES = {
                "captured_at": CONSTELLATION_EPOCH.isoformat(),
                "source": tle_source,
                "satellites": tles,
            }

        # Initialize live session
        FOOTPRINT_SESSION_ACTIVE = True
        FOOTPRINT_SESSION_START = _dt.datetime.now(_dt.timezone.utc)
        FOOTPRINT_SESSION_DURATION = recording_duration_h * 3600
        SIM_START_TIME = CONSTELLATION_EPOCH

        # Initialize footprint replay accumulator
        LIVE_FOOTPRINT_TIMESTEPS = []
        CACHED_FOOTPRINT_POLLING_INTERVAL = int(params.get("polling_interval_s", 5))
        FOOTPRINT_REPLAY_EPOCH = CONSTELLATION_EPOCH

        # Propagate satellites to current time
        now = CONSTELLATION_EPOCH if USING_SAVED_EPOCH else _dt.datetime.now(_dt.timezone.utc)
        satellites = []
        for tle in tles:
            satrec = Satrec.twoline2rv(tle["line1"], tle["line2"])
            jd, fr = jday(now.year, now.month, now.day, now.hour, now.minute, now.second + now.microsecond / 1e6)
            error, r, v = satrec.sgp4(jd, fr)
            if error == 0:
                r_ecef = _teme_to_ecef(r[0], r[1], r[2], jd + fr)
                v_ecef = _teme_vel_to_ecef(v[0], v[1], v[2], jd + fr)
                # r_ecef is in km, _ecef_to_geodetic expects meters
                lat, lon, alt_m = _ecef_to_geodetic(r_ecef[0] * 1000, r_ecef[1] * 1000, r_ecef[2] * 1000)
                satellites.append(
                    {
                        "id": tle.get("norad_id", tle.get("satname", "Unknown")),
                        "name": tle.get("satname", tle.get("norad_id", "Unknown")),
                        "lat": lat,
                        "lon": lon,
                        "alt_km": alt_m / 1000,
                        "satrec": satrec,
                        "vel_x": v_ecef[0],  # km/s
                        "vel_y": v_ecef[1],
                        "vel_z": v_ecef[2],
                    }
                )

        CONSTELLATION_SATS = satellites

        # Compute initial footprints
        PROGRESS.add_message("[Footprint] Computing initial footprints...")
        timestamp_iso = now.isoformat()
        _http_result = _radio_footprint_http(
            satellites, rf_params, rx_power_threshold_dbm, timestamp_iso,
            progress_cb=progress_cb,
        )
        if _http_result is not None:
            footprints = _http_result
        else:
            footprints = compute_all_footprints(satellites, rf_params, rx_power_threshold_dbm, timestamp_iso, progress_cb)

        # Store for initial display
        PRECOMPUTED_FOOTPRINTS = [
            {
                "timestamp": timestamp_iso,
                "footprints": footprints,
                "satellites": [
                    {"id": s["id"], "name": s["name"], "lat": s["lat"], "lon": s["lon"], "alt_km": s["alt_km"]}
                    for s in satellites
                ],
            }
        ]

        # Write initial CSV
        _write_footprint_csv(footprints, timestamp_iso, mode="w", output_dir=resolve_output_dir())

        CACHED_RF_PARAMS = {
            **rf_params,
            "const_mode": const_mode,
            "constellation_name": constellation_name,
            "refresh_sec": int(params.get("polling_interval_s", 5)),
            "duration_h": recording_duration_h,
        }

    else:
        # Synthetic/Fixed/GEO mode - pre-compute all timesteps
        duration_h = float(params.get("footprint_duration_h", 0.25))
        step_s = float(params.get("footprint_step_s", 30))

        # Shared state for modes that propagate orbits (synthetic, GEO live)
        const_data = {"timesteps": []}
        sat_data = None

        if const_mode == "fixed":
            # Fixed satellite
            sat_lat = float(params.get("fixed_sat_lat", 0))
            sat_lon = float(params.get("fixed_sat_lon", 0))
            sat_alt_km = float(params.get("fixed_sat_alt_km", 500))
            constellation_name = "Fixed Satellite"

            satellites = [
                {
                    "id": "FIXED-1",
                    "name": "Fixed Satellite",
                    "lat": sat_lat,
                    "lon": sat_lon,
                    "alt_km": sat_alt_km,
                    "vel_x": 0.0,
                    "vel_y": 0.0,
                    "vel_z": 0.0,
                }
            ]
            CONSTELLATION_EPOCH = _dt.datetime.now(_dt.timezone.utc)

        elif const_mode == "geo":
            # GEO satellites
            geo_source = params.get("geo_source", "manual")
            PROGRESS.add_message("[Footprint] Building GEO constellation...")

            if geo_source == "manual":
                geo_json = params.get("geo_satellites_json", "[]")
                geo_sats = json.loads(geo_json) if geo_json else []
            elif geo_source == "preset":
                preset_key = params.get("geo_preset", "india_insat")
                preset = GEO_PRESETS.get(preset_key, {})
                geo_sats = preset.get("satellites", [])
            elif geo_source == "live":
                geo_category_id = _get_int(params, "geo_category", 100)
                max_geo_sats = _get_int(params, "max_geo_sats", 50, min_val=1, max_val=200)
                PROGRESS.add_message(f"[Footprint] Fetching live GEO TLEs (category {geo_category_id})...")
                try:
                    period, start_iso, sat_data, plane_meta, ring_series = _build_live_constellation(
                        category_id=geo_category_id,
                        max_sats=max_geo_sats,
                        duration_h=duration_h,
                        step_s=step_s,
                        start_dt=_dt.datetime.now(_dt.timezone.utc),
                        progress_callback=lambda msg: PROGRESS.add_message(msg),
                        tle_source="celestrak",
                    )
                    geo_sats = []  # Skip manual satellite building below
                    constellation_name = f"GEO Live ({len(sat_data)} sats)"
                    CONSTELLATION_EPOCH = _dt.datetime.now(_dt.timezone.utc)
                except Exception as e:
                    PROGRESS.error = f"Failed to fetch GEO TLEs: {e}"
                    PROGRESS.complete = True
                    return redirect("/footprint?ready=1")
            else:
                geo_sats = []

            satellites = []
            for i, gs in enumerate(geo_sats):
                sat_lon = float(gs.get("lon", 0))
                sat_name = gs.get("name", f"GEO-{i + 1}")
                satellites.append(
                    {
                        "id": sat_name,
                        "name": sat_name,
                        "lat": 0.0,  # GEO latitude is ~0
                        "lon": sat_lon,
                        "alt_km": GEO_ALTITUDE_KM,
                        "vel_x": 0.0,  # GEO ~stationary in ECEF
                        "vel_y": 0.0,
                        "vel_z": 0.0,
                    }
                )
            if geo_source != "live":
                constellation_name = f"GEO ({len(satellites)} sats)"
                CONSTELLATION_EPOCH = _dt.datetime.now(_dt.timezone.utc)

            # --- Multibeam footprint branch (GEO + manual only) ---
            multibeam_enabled = False
            multibeam_beams = []
            if geo_source == "manual":
                multibeam_enabled = _get_str(params, "multibeam_enabled", "0") == "1"
                if multibeam_enabled:
                    multibeam_beams = json.loads(_get_str(params, "multibeam_json", "[]"))

            if multibeam_enabled and multibeam_beams and satellites:
                multibeam_bandwidth_mhz = _get_float(params, "multibeam_bandwidth_mhz", 500.0)
                freq_reuse_factor = _get_int(params, "freq_reuse_factor", 3, min_val=1, max_val=4)
                cinr_floor_db = _get_float(params, "cinr_floor_db", -5.0, min_val=-60.0, max_val=0.0)

                # Use first GEO satellite for multibeam
                sat = satellites[0]
                sat_lat_mb = sat["lat"]
                sat_lon_mb = sat["lon"]
                sat_alt_mb = sat["alt_km"]
                timestamp_iso = CONSTELLATION_EPOCH.isoformat()

                # 1. Compute per-beam footprint contours
                PROGRESS.add_message(f"[Footprint] Computing multibeam footprints ({len(multibeam_beams)} beams)...")
                beam_footprints = compute_multibeam_footprints(
                    sat_lat_mb,
                    sat_lon_mb,
                    sat_alt_mb,
                    multibeam_beams,
                    rf_params,
                    rx_power_threshold_dbm,
                    timestamp_iso,
                    progress_cb,
                )

                # 2. Auto-derive bounding box from all beam footprint boundaries (+1° padding)
                all_lats = []
                all_lons = []
                for bf in beam_footprints:
                    for pt in bf.get("boundary", []):
                        all_lats.append(pt[0])
                        all_lons.append(pt[1])
                # Also include beam targets
                for beam in multibeam_beams:
                    all_lats.append(float(beam.get("target_lat", 0)))
                    all_lons.append(float(beam.get("target_lon", 0)))

                cinr_grid = None
                cinr_bounds = None
                if all_lats and all_lons:
                    padding = 1.0
                    bbox = (
                        min(all_lons) - padding,
                        min(all_lats) - padding,
                        max(all_lons) + padding,
                        max(all_lats) + padding,
                    )

                    # 3. Compute CINR overlay
                    PROGRESS.add_message("[Footprint] Computing CINR overlay...")
                    from multibeam_cinr import compute_multibeam_cinr_grid as _compute_cinr_fp

                    _http_cinr_fp = _radio_multibeam_cinr_http(
                        sat_lat=sat_lat_mb,
                        sat_lon=sat_lon_mb,
                        sat_alt_km=sat_alt_mb,
                        beams=multibeam_beams,
                        rf_params={},
                        freq_reuse_factor=freq_reuse_factor,
                        bandwidth_mhz=multibeam_bandwidth_mhz,
                        bbox=bbox,
                        step_km=25.0,
                        eirp_dbw=rf_params.get("eirp_dbw", 70.0),
                        rx_gain_dbi=rf_params.get("rx_gain_dbi", 0.0),
                        beamwidth_deg=rf_params.get("beamwidth_deg", 4.5),
                        freq_hz=rf_params.get("freq_hz", 12e9),
                        antenna_model=rf_params.get("antenna_model", "gaussian"),
                        min_el_deg=5.0,
                        max_gain_dbi=rf_params.get("max_gain_dbi", 30.0),
                        ln_db=rf_params.get("ln_db", -20.0),
                        ellipticity_ratio=rf_params.get("ellipticity_ratio", 1.0),
                        aperture_radius_m=rf_params.get("aperture_radius_m", 1.0),
                        num_elements_x=rf_params.get("num_elements_x", 8),
                        num_elements_y=rf_params.get("num_elements_y", 8),
                        spacing_wl=rf_params.get("spacing_wl", 0.5),
                        element_exponent=rf_params.get("element_exponent", 1.3),
                        additional_losses_db=rf_params.get("additional_losses_db", 0.0),
                        polarization_loss_db=rf_params.get("polarization_loss_db", 0.0),
                        progress_callback=lambda pct: PROGRESS.add_message(f"[Footprint] CINR: {pct}%"),
                    )
                    if _http_cinr_fp is not None:
                        cinr_grid, cinr_bounds = _http_cinr_fp
                    else:
                        cinr_grid, cinr_bounds = _compute_cinr_fp(
                            sat_lat_mb,
                            sat_lon_mb,
                            sat_alt_mb,
                            multibeam_beams,
                            freq_reuse_factor=freq_reuse_factor,
                            bandwidth_mhz=multibeam_bandwidth_mhz,
                            bbox=bbox,
                            step_km=25.0,
                            eirp_dbw=rf_params.get("eirp_dbw", 70.0),
                            rx_gain_dbi=rf_params.get("rx_gain_dbi", 0.0),
                            beamwidth_deg=rf_params.get("beamwidth_deg", 4.5),
                            freq_hz=rf_params.get("freq_hz", 12e9),
                            antenna_model=rf_params.get("antenna_model", "gaussian"),
                            min_el_deg=5.0,
                            max_gain_dbi=rf_params.get("max_gain_dbi", 30.0),
                            ln_db=rf_params.get("ln_db", -20.0),
                            ellipticity_ratio=rf_params.get("ellipticity_ratio", 1.0),
                            aperture_radius_m=rf_params.get("aperture_radius_m", 1.0),
                            num_elements_x=rf_params.get("num_elements_x", 8),
                            num_elements_y=rf_params.get("num_elements_y", 8),
                            spacing_wl=rf_params.get("spacing_wl", 0.5),
                            element_exponent=rf_params.get("element_exponent", 1.3),
                            additional_losses_db=rf_params.get("additional_losses_db", 0.0),
                            polarization_loss_db=rf_params.get("polarization_loss_db", 0.0),
                            progress_callback=lambda pct: PROGRESS.add_message(f"[Footprint] CINR: {pct}%"),
                        )

                # 4. Write multibeam_footprint.csv
                PROGRESS.add_message("[Footprint] Writing multibeam_footprint.csv...")
                from csv_writers import write_multibeam_footprint_csv

                out_dir = resolve_output_dir()
                write_multibeam_footprint_csv(
                    beam_footprints,
                    {"lat": sat_lat_mb, "lon": sat_lon_mb, "alt_km": sat_alt_mb},
                    rx_power_threshold_dbm,
                    REPO_ROOT / "multibeam_footprint.csv",
                    output_dir=out_dir,
                )

                # 4b. Write per-grid-point CINR data to multibeam_cinr.csv
                if cinr_grid:
                    PROGRESS.add_message("[Footprint] Writing multibeam_cinr.csv...")
                    from csv_writers import write_multibeam_cinr_csv

                    write_multibeam_cinr_csv(
                        cinr_grid,
                        timestamp_iso,
                        sat,
                        multibeam_beams,
                        freq_reuse_factor,
                        multibeam_bandwidth_mhz,
                        REPO_ROOT / "multibeam_cinr.csv",
                        output_dir=out_dir,
                    )

                # 5. Store data in dedicated global
                MULTIBEAM_FOOTPRINT_DATA = {
                    "beam_footprints": beam_footprints,
                    "cinr_grid": cinr_grid,
                    "cinr_bounds": cinr_bounds,
                    "multibeam_config": {
                        "beams": multibeam_beams,
                        "freq_reuse_factor": freq_reuse_factor,
                        "bandwidth_mhz": multibeam_bandwidth_mhz,
                        "cinr_floor_db": cinr_floor_db,
                    },
                    "satellites": [
                        {
                            "id": sat["id"],
                            "name": sat["name"],
                            "lat": sat["lat"],
                            "lon": sat["lon"],
                            "alt_km": sat["alt_km"],
                        }
                    ],
                }

                # 6. Create single-timestep entry for the viewer
                PRECOMPUTED_FOOTPRINTS = [
                    {
                        "timestamp": timestamp_iso,
                        "footprints": [],  # Multibeam uses beam_footprints instead
                        "satellites": [
                            {
                                "id": sat["id"],
                                "name": sat["name"],
                                "lat": sat["lat"],
                                "lon": sat["lon"],
                                "alt_km": sat["alt_km"],
                            }
                        ],
                        "multibeam": True,
                        "beam_footprints": beam_footprints,
                    }
                ]

                SIM_START_TIME = CONSTELLATION_EPOCH
                CONSTELLATION_SATS = satellites

                CACHED_RF_PARAMS = {
                    **rf_params,
                    "const_mode": const_mode,
                    "constellation_name": constellation_name,
                    "refresh_sec": 5,
                    "duration_h": duration_h,
                    "step_s": step_s,
                    "multibeam": True,
                }

                PROGRESS.add_message(f"[Footprint] Multibeam complete - {len(beam_footprints)} beam footprints")
                PROGRESS.complete = True
                return redirect("/footprint?ready=1")

        else:
            # Synthetic constellation
            num_planes = _get_int(params, "num_planes", 6, min_val=1, max_val=100)
            sats_per_plane = _get_int(params, "sats_per_plane", 11, min_val=1, max_val=360)
            alt_km = _get_float(params, "altitude_km", 550.0, min_val=100.0, max_val=36000.0)
            inc_deg = _get_float(params, "inclination_deg", 53.0)
            raan_spacing = _get_float(params, "raan_spacing", 0.0, min_val=0.0, max_val=360.0)
            phase_offset = _get_float(params, "phase_offset", 0.0)
            pattern = _get_str(params, "constellation_pattern", "delta")

            epoch_str = params.get("epoch", "")
            if epoch_str:
                CONSTELLATION_EPOCH = _dt.datetime.fromisoformat(epoch_str.replace("Z", "+00:00"))
            else:
                CONSTELLATION_EPOCH = _dt.datetime.now(_dt.timezone.utc)

            # Build constellation
            PROGRESS.add_message("[Footprint] Building synthetic constellation...")
            period, start_iso, sat_data, plane_meta, ring_series = _build_synthetic_constellation(
                planes=num_planes,
                sats_per_plane=sats_per_plane,
                alt_km=alt_km,
                inc_deg=inc_deg,
                raan_spacing_deg=raan_spacing,
                phase_spacing_deg=phase_offset,
                duration_h=duration_h,
                step_s=step_s,
                start_dt=CONSTELLATION_EPOCH,
                constellation_pattern=pattern,
            )

            constellation_name = f"{num_planes}p x {sats_per_plane}s @ {alt_km}km"

        # Parse propagated orbit data into per-timestep satellite positions
        # (used by synthetic and GEO live; skipped for fixed/manual/preset GEO)
        if sat_data and sat_data[0]["positions"]:
            # sat_data contains per-satellite position arrays over time
            # positions is flat: [iso, xe, ye, ze, vxe, vye, vze, ...] with 7 values per timestep
            positions_per_ts = 7
            num_positions = len(sat_data[0]["positions"])
            num_ts = num_positions // positions_per_ts

            for ts_idx in range(num_ts):
                ts_sats = []
                for sat in sat_data:
                    base_idx = ts_idx * positions_per_ts
                    # Format: [iso, xe, ye, ze, vxe, vye, vze]
                    xe = sat["positions"][base_idx + 1]  # x in meters
                    ye = sat["positions"][base_idx + 2]  # y in meters
                    ze = sat["positions"][base_idx + 3]  # z in meters
                    vxe = sat["positions"][base_idx + 4]  # vx in m/s
                    vye = sat["positions"][base_idx + 5]  # vy in m/s
                    vze = sat["positions"][base_idx + 6]  # vz in m/s
                    lat, lon, alt_m = _ecef_to_geodetic(xe, ye, ze)
                    alt_km_pos = alt_m / 1000.0
                    ts_sats.append(
                        {
                            "id": sat["id"],
                            "name": sat["id"],  # Use id as name
                            "lat": lat,
                            "lon": lon,
                            "alt_km": alt_km_pos,
                            "vel_x": vxe / 1000.0,  # m/s -> km/s
                            "vel_y": vye / 1000.0,
                            "vel_z": vze / 1000.0,
                        }
                    )
                const_data["timesteps"].append({"satellites": ts_sats})

            # Extract satellite info from first timestep
            if const_data.get("timesteps"):
                first_ts = const_data["timesteps"][0]
                satellites = [
                    {
                        "id": s["id"],
                        "name": s["name"],
                        "lat": s["lat"],
                        "lon": s["lon"],
                        "alt_km": s["alt_km"],
                        "vel_x": s.get("vel_x", 0.0),
                        "vel_y": s.get("vel_y", 0.0),
                        "vel_z": s.get("vel_z", 0.0),
                    }
                    for s in first_ts.get("satellites", [])
                ]
            else:
                satellites = []

        SIM_START_TIME = CONSTELLATION_EPOCH
        CONSTELLATION_SATS = satellites

        # Pre-compute footprints for all timesteps
        PRECOMPUTED_FOOTPRINTS = []
        num_timesteps = int(duration_h * 3600 / step_s)
        num_sats = len(satellites)
        PROGRESS.add_message(f"[Footprint] Pre-computing {num_timesteps} timesteps for {num_sats} satellites...")

        for ts_idx in range(num_timesteps):
            sim_time = CONSTELLATION_EPOCH + _dt.timedelta(seconds=ts_idx * step_s)
            timestamp_iso = sim_time.isoformat()

            # Log progress every timestep (or every few for large counts)
            if num_timesteps <= 20 or (ts_idx + 1) % max(1, num_timesteps // 10) == 0 or ts_idx == 0:
                PROGRESS.add_message(f"[Footprint] Computing timestep {ts_idx + 1}/{num_timesteps}...")

            # Get satellite positions from pre-computed data (synthetic, GEO live)
            if const_data.get("timesteps") and ts_idx < len(const_data["timesteps"]):
                ts_sats = const_data["timesteps"][ts_idx].get("satellites", [])
                current_sats = [
                    {
                        "id": s["id"],
                        "name": s["name"],
                        "lat": s["lat"],
                        "lon": s["lon"],
                        "alt_km": s["alt_km"],
                        "vel_x": s.get("vel_x", 0.0),
                        "vel_y": s.get("vel_y", 0.0),
                        "vel_z": s.get("vel_z", 0.0),
                    }
                    for s in ts_sats
                ]
            else:
                current_sats = satellites

            _http_result = _radio_footprint_http(
                current_sats, rf_params, rx_power_threshold_dbm, timestamp_iso,
                progress_cb=progress_cb,
            )
            if _http_result is not None:
                footprints = _http_result
            else:
                footprints = compute_all_footprints(
                    current_sats, rf_params, rx_power_threshold_dbm, timestamp_iso, progress_cb
                )

            PRECOMPUTED_FOOTPRINTS.append(
                {
                    "timestamp": timestamp_iso,
                    "footprints": footprints,
                    "satellites": current_sats,
                }
            )

        # Write CSV
        PROGRESS.add_message("[Footprint] Writing satellite_footprint.csv...")
        _write_all_footprints_csv(PRECOMPUTED_FOOTPRINTS, output_dir=resolve_output_dir())

        CACHED_RF_PARAMS = {
            **rf_params,
            "const_mode": const_mode,
            "constellation_name": constellation_name,
            "refresh_sec": 5,
            "duration_h": duration_h,
            "step_s": step_s,
        }

    num_sats = len(CONSTELLATION_SATS) if CONSTELLATION_SATS else 0
    num_ts = len(PRECOMPUTED_FOOTPRINTS) if PRECOMPUTED_FOOTPRINTS else 0
    PROGRESS.add_message(f"[Footprint] Complete - {num_ts} timesteps, {num_sats} satellites ready")
    PROGRESS.complete = True

    return redirect("/footprint?ready=1")


@APP.route("/footprint_poll")
def footprint_poll():
    """Poll endpoint for live footprint updates."""
    global FOOTPRINT_SESSION_ACTIVE, PRECOMPUTED_FOOTPRINTS, LIVE_FOOTPRINT_TIMESTEPS

    if not HAS_FOOTPRINT:
        return jsonify({"error": "Footprint module not available"}), 500

    # Check session status
    if not FOOTPRINT_SESSION_ACTIVE:
        return jsonify(
            {
                "session_active": False,
                "footprints": [],
                "satellites": [],
            }
        )

    # Check if session expired
    if FOOTPRINT_SESSION_START:
        elapsed = (_dt.datetime.now(_dt.timezone.utc) - FOOTPRINT_SESSION_START).total_seconds()
        if elapsed >= FOOTPRINT_SESSION_DURATION:
            FOOTPRINT_SESSION_ACTIVE = False
            # Transfer accumulated timesteps for replay on auto-expire
            num_ts = len(LIVE_FOOTPRINT_TIMESTEPS)
            if num_ts > 0:
                PRECOMPUTED_FOOTPRINTS = LIVE_FOOTPRINT_TIMESTEPS.copy()
                LIVE_FOOTPRINT_TIMESTEPS = []
                print(f"[FootprintPoll] Auto-expire: transferred {num_ts} timesteps for replay")
            return jsonify(
                {
                    "session_active": False,
                    "elapsed_seconds": elapsed,
                    "footprints": [],
                    "satellites": [],
                    "replay_available": num_ts > 0,
                    "num_timesteps": num_ts,
                }
            )
    else:
        elapsed = 0.0

    # Propagate satellites to current time
    now = (
        CONSTELLATION_EPOCH + _dt.timedelta(seconds=elapsed)
        if USING_SAVED_EPOCH
        else _dt.datetime.now(_dt.timezone.utc)
    )
    timestamp_iso = now.isoformat()

    satellites = []
    for sat in CONSTELLATION_SATS:
        satrec = sat.get("satrec")
        if satrec:
            jd, fr = jday(now.year, now.month, now.day, now.hour, now.minute, now.second + now.microsecond / 1e6)
            error, r, v = satrec.sgp4(jd, fr)
            if error == 0:
                r_ecef = _teme_to_ecef(r[0], r[1], r[2], jd + fr)
                v_ecef = _teme_vel_to_ecef(v[0], v[1], v[2], jd + fr)
                # r_ecef is in km, _ecef_to_geodetic expects meters
                lat, lon, alt_m = _ecef_to_geodetic(r_ecef[0] * 1000, r_ecef[1] * 1000, r_ecef[2] * 1000)
                satellites.append(
                    {
                        "id": sat["id"],
                        "name": sat["name"],
                        "lat": lat,
                        "lon": lon,
                        "alt_km": alt_m / 1000,
                        "vel_x": v_ecef[0],  # km/s
                        "vel_y": v_ecef[1],
                        "vel_z": v_ecef[2],
                    }
                )
        else:
            # Fixed satellite — zero velocity triggers NED fallback
            satellites.append(
                {
                    "id": sat["id"],
                    "name": sat["name"],
                    "lat": sat["lat"],
                    "lon": sat["lon"],
                    "alt_km": sat["alt_km"],
                    "vel_x": 0.0,
                    "vel_y": 0.0,
                    "vel_z": 0.0,
                }
            )

    # Compute footprints
    _http_result = _radio_footprint_http(
        satellites, FOOTPRINT_RF_PARAMS, FOOTPRINT_RX_POWER_THRESHOLD, timestamp_iso,
        progress_cb=None,
    )
    if _http_result is not None:
        footprints = _http_result
    else:
        footprints = compute_all_footprints(satellites, FOOTPRINT_RF_PARAMS, FOOTPRINT_RX_POWER_THRESHOLD, timestamp_iso)

    # Write to CSV
    _write_footprint_csv(footprints, timestamp_iso, mode="a", output_dir=resolve_output_dir())

    # Accumulate timestep for replay
    LIVE_FOOTPRINT_TIMESTEPS.append(
        {
            "timestamp": timestamp_iso,
            "footprints": footprints,
            "satellites": satellites,
        }
    )

    # Format response
    response_footprints = []
    for fp in footprints:
        response_footprints.append(
            {
                "sat_id": fp["sat_id"],
                "boundary": fp["boundary"],
                "nadir_lat": fp["nadir_lat"],
                "nadir_lon": fp["nadir_lon"],
                "area_km2": fp["footprint_area_km2"],
                "nadir_rx_power_dbm": fp["nadir_rx_power_dbm"],
                "has_footprint": fp["has_footprint"],
            }
        )

    return jsonify(
        {
            "session_active": FOOTPRINT_SESSION_ACTIVE,
            "elapsed_seconds": elapsed,
            "timestamp": timestamp_iso,
            "satellites": satellites,
            "footprints": response_footprints,
            "rx_power_threshold_dbm": FOOTPRINT_RX_POWER_THRESHOLD,
        }
    )


@APP.route("/footprint_timestep/<int:index>")
def footprint_timestep(index: int):
    """Return pre-computed footprint data for a specific timestep."""
    want_timing = request.args.get("timing") == "1"
    t0 = time.perf_counter() if want_timing else None

    if not PRECOMPUTED_FOOTPRINTS or index < 0 or index >= len(PRECOMPUTED_FOOTPRINTS):
        return jsonify({"error": "Invalid timestep index"}), 404

    ts = PRECOMPUTED_FOOTPRINTS[index]

    # Multibeam timestep: return beam_footprints instead of regular footprints
    if ts.get("multibeam"):
        result = {
            "timestamp": ts.get("timestamp"),
            "satellites": ts.get("satellites", []),
            "footprints": [],
            "beam_footprints": ts.get("beam_footprints", []),
            "multibeam": True,
            "rx_power_threshold_dbm": FOOTPRINT_RX_POWER_THRESHOLD,
        }
        if want_timing:
            result["_server_time_ms"] = round((time.perf_counter() - t0) * 1000, 2)
            result["_num_footprints"] = len(ts.get("beam_footprints", []))
        return fast_json_response(result)

    # Format footprints for response
    response_footprints = []
    for fp in ts.get("footprints", []):
        response_footprints.append(
            {
                "sat_id": fp["sat_id"],
                "boundary": fp["boundary"],
                "nadir_lat": fp["nadir_lat"],
                "nadir_lon": fp["nadir_lon"],
                "area_km2": fp["footprint_area_km2"],
                "nadir_rx_power_dbm": fp["nadir_rx_power_dbm"],
                "has_footprint": fp["has_footprint"],
            }
        )

    result = {
        "timestamp": ts.get("timestamp"),
        "satellites": ts.get("satellites", []),
        "footprints": response_footprints,
        "rx_power_threshold_dbm": FOOTPRINT_RX_POWER_THRESHOLD,
    }
    if want_timing:
        result["_server_time_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        result["_num_footprints"] = len(response_footprints)
    return fast_json_response(result)


@APP.route("/stop_footprint_recording", methods=["POST"])
def stop_footprint_recording():
    """Stop live footprint recording session."""
    global FOOTPRINT_SESSION_ACTIVE, PRECOMPUTED_FOOTPRINTS, LIVE_FOOTPRINT_TIMESTEPS

    elapsed_seconds = 0.0
    if FOOTPRINT_SESSION_START:
        elapsed_seconds = (_dt.datetime.now(_dt.timezone.utc) - FOOTPRINT_SESSION_START).total_seconds()

    was_active = FOOTPRINT_SESSION_ACTIVE
    FOOTPRINT_SESSION_ACTIVE = False

    # Transfer accumulated timesteps for immediate replay
    num_timesteps = len(LIVE_FOOTPRINT_TIMESTEPS)
    if num_timesteps > 0:
        PRECOMPUTED_FOOTPRINTS = LIVE_FOOTPRINT_TIMESTEPS.copy()
        LIVE_FOOTPRINT_TIMESTEPS = []
        print(f"[StopFootprint] Transferred {num_timesteps} timesteps for replay")

    if was_active:
        print(f"[StopFootprint] Live footprint session stopped after {elapsed_seconds:.1f}s")

    return jsonify(
        {
            "stopped": True,
            "was_active": was_active,
            "elapsed_seconds": elapsed_seconds,
            "num_timesteps": num_timesteps,
            "replay_available": num_timesteps > 0,
        }
    )


@APP.route("/footprint_log")
def footprint_log():
    """Open the footprint CSV file in default application."""
    # Serve footprint CSV as downloadable attachment from user's Current/project folder or fallback
    out_dir = None
    try:
        out_dir = resolve_output_dir()
    except Exception:
        out_dir = None

    candidates = []
    if out_dir is not None:
        candidates.append(out_dir)
    if ACTIVE_PROJECT_NAME:
        try:
            candidates.insert(0, get_project_dir(ACTIVE_PROJECT_NAME, user_id=get_user_id()))
        except RuntimeError:
            pass  # No authenticated user; skip user-scoped path
    candidates.append(REPO_ROOT)

    filename = "satellite_footprint.csv"
    for folder in candidates:
        path = Path(folder) / filename
        logging.debug("[footprint_log] Checking %s", path)
        if path.exists():
            logging.info("[footprint_log] Serving %s", path)
            return send_from_directory(str(Path(folder)), filename, as_attachment=True)

    return ("File not found", 404)


@APP.route("/multibeam_footprint_log")
def multibeam_footprint_log():
    """Open multibeam footprint CSV."""
    # Try user's Current/project folder first, then REPO_ROOT
    out_dir = None
    try:
        out_dir = resolve_output_dir()
    except Exception:
        out_dir = None

    candidates = []
    if out_dir is not None:
        candidates.append(out_dir)
    if ACTIVE_PROJECT_NAME:
        try:
            candidates.insert(0, get_project_dir(ACTIVE_PROJECT_NAME, user_id=get_user_id()))
        except RuntimeError:
            pass  # No authenticated user; skip user-scoped path
    candidates.append(REPO_ROOT)

    filename = "multibeam_footprint.csv"
    for folder in candidates:
        path = Path(folder) / filename
        if path.exists():
            return send_from_directory(str(Path(folder)), filename, as_attachment=True)

    return ("Multibeam footprint data not available. Run multibeam footprint analysis first.", 404)


# =============================================================================
# Main Entry Point
# =============================================================================


def main():
    """Start the server."""
    # Suppress Flask/Werkzeug default startup messages
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    APP.logger.warning("KC client_id=%s", os.environ.get("KC_CLIENT_ID"))
    APP.logger.warning("KC client_secret present? %s", bool(os.environ.get("KC_CLIENT_SECRET")))
    APP.logger.warning("Issuer=%s", os.environ.get("KC_ISSUER"))

    url = f"http://127.0.0.1:{PORT}"
    print("+-------------------------------------------------+")
    print("|  NetSim Astra                                   |")
    print("|  Satellite Planning & RF Coverage Studio         |")
    print(f"|  Running at: {url:<34}|")
    print("|  Press Ctrl+C to quit                           |")
    print("+-------------------------------------------------+")
    print("test")  # For testing log capture

    def open_browser():
        time.sleep(1.0)
        webbrowser.open(f"{url}/")

    threading.Thread(target=open_browser, daemon=True).start()
    APP.run(host="127.0.0.1", port=PORT, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
