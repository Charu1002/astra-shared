#!/usr/bin/env python3
"""
satellite_planner.py

NetSim Astra  Satellite Planning & RF Coverage Studio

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

import base64
import concurrent.futures as _cf
import copy
import csv
import datetime as _dt
import hashlib
import html
import io
import json
import logging
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
import zipfile
from collections import OrderedDict, deque
from functools import wraps
from io import BytesIO
from pathlib import Path
from urllib.parse import quote as url_quote
from urllib.parse import urlencode, urlparse

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)

import numpy as np
import orjson
from authlib.integrations.flask_client import OAuth
from flask import (
    Flask,
    Response,
    abort,
    after_this_request,
    g,
    has_app_context,
    has_request_context,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from flask_compress import Compress
from markupsafe import Markup
from werkzeug.datastructures import ImmutableMultiDict

from server_common import (
    _BROWSER_GRID_FIELDS,
    CONSTELLATION_NAMES,
    CoverageDisplayInfo,
    ProgressState,
    _extract_config_snapshot,
    _extract_display_info_from_cache,
    _get_constellation_name,
    _load_last_run_config,
    _render_n2yo_error_page,
    _slim_aoi,
    _slim_grid,
    _write_all_footprints_csv,
    _write_footprint_csv,
    fast_json_response,
    sanitize_project_name,
)

# SGP4 for orbit propagation
try:
    from sgp4.api import SGP4_ERRORS, WGS72, Satrec, jday
    from sgp4.propagation import gstime

    HAS_SGP4 = True
except ImportError:
    HAS_SGP4 = False
    print("Warning: sgp4 not installed. Install with: pip install sgp4")

# Resolve paths relative to repository root
BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR
USER_MANUAL_DIR = next(
    (
        p
        for p in [
            REPO_ROOT.parent / "astra-docs" / "user",
            REPO_ROOT.parent / "docs" / "user",
        ]
        if p.exists()
    ),
    REPO_ROOT.parent / "astra-docs" / "user",
)
LEGAL_DOCS_DIR = USER_MANUAL_DIR / "legal"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# astra-shared contains link_budget and geo_math used by all services
_SHARED = REPO_ROOT.parent / "astra-shared"
if str(_SHARED) not in sys.path:
    sys.path.insert(0, str(_SHARED))

from astra_shared import live_source_store
from astra_shared.clutter import CLASS_TO_BRANCH, ClutterBranch
from astra_shared.clutter_config import (
    CLUTTER_MODE_DISABLED,
    CLUTTER_MODE_WORLDCOVER,
    CLUTTER_NOTICE_TEXTS,
    CLUTTER_NOTICE_THRESHOLDS_GHZ,
    OLD_CLUTTER_FIELDS,
    RF_SCHEMA_VERSION,
    ClutterConfigError,
    ClutterTally,
    build_clutter_config,
    build_clutter_envelope,
    normalize_clutter_rf,
)
from astra_shared.coverage_identity import (
    build_earth_fixed_rf_identity_v1,
    build_fixed_manifest,
    build_geo_manifest,
    build_tle_manifest,
    build_walker_manifest,
    canonical_coverage_cell_key,
    canonical_coverage_sat_id,
    canonical_orbit_hash,
)
from astra_shared.custom_antenna_csv_parser import CustomAntennaCsvError, parse_custom_antenna_csv_text
from astra_shared.custom_antenna_errors import CustomAntennaErrorCode, build_error_payload
from astra_shared.custom_antenna_ffd_parser import CustomAntennaFfdError, parse_custom_antenna_ffd_text
from astra_shared.custom_antenna_schema import default_custom_antenna, normalize_custom_antenna
from astra_shared.defaults import (
    ADDITIONAL_LOSSES_DB_MAX,
    ADDITIONAL_LOSSES_DB_MIN,
    CLUTTER_CLASS_LABELS,
    CLUTTER_PERCENTILE_INPUT_MAX,
    POLARIZATION_LOSS_DB_MAX,
    POLARIZATION_LOSS_DB_MIN,
)
from astra_shared.earth_fixed_time import normalize_simulation_time, parse_simulation_time_instant
from astra_shared.earth_fixed_validation import (
    EarthFixedRuntimeError,
    earth_fixed_runtime_error_envelope,
    request_validation_error_envelope,
    validation_error_detail,
)
from astra_shared.geo_math import geodetic_to_ecef
from astra_shared.geo_math import (
    ecef_to_geodetic as _ecef_to_geodetic,
)
from astra_shared.geo_math import (
    teme_state_to_ecef as _teme_state_to_ecef,
)
from astra_shared.mcs_table import MCS_TABLE, MCS_TABLE_VERSION
from astra_shared.param_parsing import RfParamParseError
from astra_shared.rf_schema import (
    RfConfigError,
    RfKeyError,
    complete_saved_rf_keys,
    convert_rf_block,
    parse_bool_value,
)

import usage_log
from cli_config import analysis_min_elevation, boundary_bbox, normalize_config, validate_config
from custom_antenna_store import (
    CUSTOM_ANTENNA_META_NAME,
    CUSTOM_ANTENNA_PATTERN_NAMES,
    CUSTOM_ANTENNA_REF_BY_FORMAT,
    CUSTOM_ANTENNA_UPLOAD_MAX_BYTES,
    LEGACY_CUSTOM_ANTENNA_JSON,
    clear_custom_antenna_pattern,
    copy_custom_antenna_pattern,
    is_pattern_ref,
    load_custom_antenna_pattern,
    read_custom_antenna_meta,
    read_custom_antenna_source,
    validate_custom_antenna_meta,
    write_custom_antenna_pattern,
    write_custom_antenna_source,
)
from custom_antenna_store import META_KEYS as CUSTOM_ANTENNA_META_KEYS
from custom_antenna_store import meta_from_rf as custom_antenna_meta_from_rf
from config_ui import (
    CITY_PRESET_GROUPS,
    CITY_PRESETS,
    DEFAULT_COVERAGE_DURATION_H,
    DEFAULT_COVERAGE_STEP_S,
    DEFAULT_EIRP_DBW,
    DEFAULT_RX_GAIN_DBI,
    GEO_ALTITUDE_KM,
    GEO_PRESETS,
    IMPORT_CONFIG_MAX_BYTES,
    IMPORT_PROJECT_ZIP_CONTENT_MAX_BYTES,
    IMPORT_PROJECT_ZIP_MAX_ENTRIES,
    INDIA_STATES,
    MAX_GRID_POINTS,
    MAX_TIMESTEPS,
    MAX_TOTAL_ROWS,
    PORT,
    PROJECT_DOWNLOAD_BLACKLIST,
    USA_STATES,
    WORLDCOVER_DIR,
)
from csv_writers import (
    EXPORT_MANIFEST_SCHEMA_VERSION,
    build_multibeam_coverage_points,
    export_manifest_path,
    run_window_path,
    sanitize_point_csv_rows,
    write_coverage_grid_csv,
    write_export_manifest,
    write_run_window,
)
from engine_client import (
    EngineInputError,
    RadioValidationError,
    bind_engine_cancel_event,
    engine_failures,
    get_retry_status,
)
from engine_client import constellation_build as _constellation_build_http
from engine_client import constellation_coverage_positions as _constellation_positions_http
from engine_client import constellation_fetch_tles as _constellation_fetch_tles_http
from engine_client import constellation_geo_build as _constellation_geo_build_http
from engine_client import constellation_geo_positions as _constellation_geo_positions_http
from engine_client import constellation_live_build as _constellation_live_build_http
from engine_client import constellation_live_positions as _constellation_live_positions_http
from engine_client import (
    radio_antenna_pattern as _radio_antenna_pattern,
)
from engine_client import (
    radio_point_analysis_bulk as _radio_point_analysis_bulk,
)
from engine_client import radio_rf_log as _radio_rf_log_http
from polygon_geometry import (
    MAX_GRANULARITY_KM,
    MAX_POLYGON_LIST_SIZE,
    MIN_GRANULARITY_KM,
    MIN_POLYGON_AREA_KM2,
    PresetBoundaryFilterError,
    aggregate_polygon_stats,
    area_km2_multipart,
    buffered_multipart_shape,
    clip_against_existing,
    coarsen_polygons_to_budget,
    component_area_ratio,
    dedupe_polygon_filename_stem,
    dedupe_polygon_name,
    estimate_point_count,
    filter_points_to_shape,
    filter_preset_csv_timesteps,
    find_all_overlapping_polygon_ids,
    find_overlapping_polygon,
    fix_winding_order_multipart,
    is_safe_polygon_filename_component,
    points_inside_preset_shape,
    preset_boundary_shape,
    refine_for_min_points,
    repair_self_intersections_multipart,
    sanitize_imported_polygon_name,
    sanitize_polygon_filename_stem,
    suggest_grid_granularity_km,
    validate_multipart_polygon,
    validate_polygon_geometry,
    validate_polygon_name,
)
from polygon_geometry import (
    geometry_from_parts as _geometry_from_parts,
)
from polygon_geometry import (
    rewrite_geometry_coordinates as _rewrite_geometry_coordinates,
)
from polygon_import import MAX_UPLOAD_BYTES, PolygonImportError, parse_geojson_upload, polygon_parts_lonlat

# Settings module (optional - falls back to environment variables for CI)
try:
    from settings import get_cesium_token, get_live_source_selection_enabled, get_n2yo_token
except ImportError:
    import os

    def get_cesium_token() -> str:
        return os.environ.get("CESIUM_TOKEN", "")

    def get_n2yo_token() -> str:
        return os.environ.get("N2YO_API_KEY", "")

    def get_live_source_selection_enabled() -> bool:
        return os.environ.get("LIVE_SOURCE_SELECTION_V2", "1").lower() not in {
            "0",
            "false",
            "no",
            "off",
        }


CESIUM_TOKEN = get_cesium_token()
N2YO_KEY = get_n2yo_token()

import threading as _threading

from astra_shared.worldcover import (
    clear_clutter_cache,
    clear_tile_cache,
    get_geojson_bounding_box,
    load_city_boundary,
    load_country_boundary,
)

from engine_client import (
    CONSTELLATION_ENGINE_URL,
    USE_ENGINE_HTTP,
    GridResult,
    is_constellation_available,
)
from engine_client import (
    radio_coverage as _radio_coverage_http,
)
from engine_client import (
    radio_footprint as _radio_footprint_http,
)
from engine_client import (
    radio_multibeam_cinr as _radio_multibeam_cinr_http,
)
from progress_state import RunExecution, UserState

_USER_STATES: dict[str, UserState] = {}
_USER_STATES_LOCK = _threading.Lock()
_USER_STATE_TTL_S = float(os.environ.get("UI_USER_STATE_TTL_S", "3600"))
_USER_STATE_MAX = int(os.environ.get("UI_USER_STATE_MAX", "256"))


def _evict_user_states_locked(now: float | None = None) -> None:
    """Drop stale per-user state. Caller must hold _USER_STATES_LOCK."""
    now = time.time() if now is None else now
    stale = [
        user_id
        for user_id, state in _USER_STATES.items()
        if state.last_access and now - state.last_access > _USER_STATE_TTL_S
    ]
    for user_id in stale:
        _USER_STATES.pop(user_id, None)

    overflow = len(_USER_STATES) - _USER_STATE_MAX
    if overflow > 0:
        oldest = sorted(
            _USER_STATES,
            key=lambda user_id: _USER_STATES[user_id].last_access or 0.0,
        )
        for user_id in oldest[:overflow]:
            _USER_STATES.pop(user_id, None)


# =============================================================================
# Flask App Setup
# =============================================================================

APP = Flask(__name__, template_folder="templates", static_folder="static")


class RunBindingError(LookupError):
    """Raised when a run id is absent, foreign, expired, or mode-mismatched."""


class LiveRunConflict(RuntimeError):
    """A benign, retryable CAS conflict on a live run (a concurrent poll won).

    Subclasses RuntimeError so existing ``except RuntimeError`` sites keep their
    old behaviour, while the compute guard and error handler can single it out
    to avoid marking the run failed or returning a spurious 500 on what is only
    a lost race that self-heals on the next poll.
    """


@APP.errorhandler(RunBindingError)
def handle_run_binding_error(exc):
    return jsonify({"error": "run_not_found", "detail": str(exc)}), 404


@APP.errorhandler(LiveRunConflict)
def handle_live_run_conflict(exc):
    return jsonify({"conflict": True, "retryable": True, "detail": str(exc)}), 409


@APP.errorhandler(EarthFixedRuntimeError)
def handle_earth_fixed_runtime_error(exc):
    # UI-owned propagation-completeness and other Earth-fixed runtime failures
    # must reach clients as the exact typed JSON envelope with HTTP 500, the same
    # shape /trajectories and the assignment path already build by hand.
    return jsonify(_envelope_for_pointing_mode(earth_fixed_runtime_error_envelope(exc), _current_pointing_mode())), 500


def _earth_fixed_failed_response(run_failure, run_id):
    """Failed-run replay returns the EXACT stored error_envelope with HTTP 500
    (plan §6.5), falling back to the legacy wrapper only if no envelope was
    stored (older records)."""
    envelope = run_failure.get("error_envelope") if isinstance(run_failure, dict) else None
    if envelope:
        return jsonify(envelope), 500
    return jsonify({"error": "earth_fixed_run_failed", "run_id": run_id, "run_failure": run_failure}), 500


APP.config["COMPRESS_MIN_SIZE"] = 500  # Don't compress tiny responses
Compress(APP)
live_source_store.init_schema()


def _start_live_source_sweeper() -> None:
    def _loop() -> None:
        while True:
            try:
                live_source_store.sweep_expired()
            except Exception:
                APP.logger.exception("live source store sweep failed")
            time.sleep(300)

    thread = threading.Thread(target=_loop, name="live-source-store-sweeper", daemon=True)
    thread.start()


# The constellation engine owns shared-store sweeping. Running a second sweeper
# in the UI creates avoidable SQLite writer contention during live polling.

# MUST be set in environment (service + console must match)
APP.secret_key = os.environ.get("FLASK_SECRET")
if not APP.secret_key:
    raise RuntimeError("FLASK_SECRET environment variable is required")

PUBLIC_SCHEME = os.environ.get("PUBLIC_SCHEME", "https").lower()

# CUSTOM_ANTENNA_UPLOAD_MAX_BYTES now lives in custom_antenna_store (imported
# above) so the upload, the stored-file readers and the CLI share one cap.
CUSTOM_ANTENNA_VIEWER_TTL_S = 30 * 60
CUSTOM_ANTENNA_VIEWER_CACHE_MAX_ENTRIES = 128
CUSTOM_ANTENNA_VIEWER_CACHE_MAX_DISK_ENTRIES = 256
CUSTOM_ANTENNA_RATE_LIMIT_COUNT = int(os.environ.get("CUSTOM_ANTENNA_RATE_LIMIT_COUNT", "10"))
CUSTOM_ANTENNA_RATE_LIMIT_WINDOW_S = int(os.environ.get("CUSTOM_ANTENNA_RATE_LIMIT_WINDOW_S", "60"))
CUSTOM_ANTENNA_VIEWER_CACHE: OrderedDict[str, dict] = OrderedDict()
_CUSTOM_ANTENNA_RATE_WINDOWS: dict[str, deque[float]] = {}
_CUSTOM_ANTENNA_RATE_LOCK = threading.Lock()
CUSTOM_ANTENNA_VIEWER_CACHE_DIRNAME = "_custom_antenna_cache"
_CUSTOM_ANTENNA_HANDLE_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_CUSTOM_ANTENNA_CSRF_SESSION_KEY = "custom_antenna_csrf_token"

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
# It must carry an explicit scheme. An earlier version assumed "http" when the
# scheme was missing, which silently dropped the Secure attribute from the
# session cookie and generated http:// OIDC redirect URIs -- while deploy.ps1
# was passing PUBLIC_SCHEME=https that nothing read.
PUBLIC_HOST = os.environ.get("PUBLIC_HOST", "").strip()

# Determine the externally visible scheme for redirects and cookies.
if PUBLIC_HOST:
    if "://" not in PUBLIC_HOST:
        raise RuntimeError(
            "PUBLIC_HOST must include an explicit scheme, e.g. "
            f"https://astra.example.com (got {PUBLIC_HOST!r}). "
            "Use http:// only for local development."
        )
    _parsed_public = urlparse(PUBLIC_HOST)
    EXTERNAL_SCHEME = (_parsed_public.scheme or PUBLIC_SCHEME).lower()
elif DEV_AUTH_BYPASS:
    EXTERNAL_SCHEME = "http"
else:
    # Default to PUBLIC_SCHEME (usually "https") when no PUBLIC_HOST override.
    EXTERNAL_SCHEME = PUBLIC_SCHEME

from werkzeug.middleware.proxy_fix import ProxyFix

APP.wsgi_app = ProxyFix(APP.wsgi_app, x_for=1, x_proto=1, x_host=1)

# Session timeouts (SEC-013, control 1.06). Defaults deliberately match the
# Keycloak realm -- ssoSessionIdleTimeout 1800s and ssoSessionMaxLifespan
# 36000s -- so the application and the identity provider expire a session at
# the same point rather than one silently outliving the other.
SESSION_IDLE_MINUTES = int(os.environ.get("SESSION_IDLE_MINUTES", "30"))
SESSION_ABSOLUTE_HOURS = int(os.environ.get("SESSION_ABSOLUTE_HOURS", "10"))

APP.config.update(
    SESSION_COOKIE_NAME="satplan_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=(EXTERNAL_SCHEME == "https"),
    SESSION_COOKIE_SAMESITE="None" if EXTERNAL_SCHEME == "https" else "Lax",
    PREFERRED_URL_SCHEME=EXTERNAL_SCHEME,
    # Idle timeout. Flask refreshes the cookie expiry on each request for a
    # permanent session, so this expires only after a period of inactivity.
    PERMANENT_SESSION_LIFETIME=_dt.timedelta(minutes=SESSION_IDLE_MINUTES),
    SESSION_REFRESH_EACH_REQUEST=True,
    # Global request-body limit (SEC-015). nginx enforces client_max_body_size
    # in front of this, but that only protects requests that arrive through
    # nginx: the service listens on 8000 and anything reaching it directly --
    # loopback, a misconfigured proxy, a container port mapping -- was
    # previously unbounded. Matched to the nginx value so the two agree; if one
    # is raised, raise both.
    #
    # veeresh (2026-09-30): raised from 10 MB to 500 MB to allow a project zip
    # (Download ZIP / /import_project) that bundles a real coverage run's CSV
    # output, which can legitimately run into the hundreds of MB. SEC-015's
    # protection is kept intact -- still a hard, finite cap, not removed.
    # IMPORTANT: nginx's own client_max_body_size must be raised to match (it
    # currently isn't, in this repo's ToolConfig/nginx_*.conf) or nginx will
    # reject a >10 MB body before it ever reaches this app.
    MAX_CONTENT_LENGTH=int(os.environ.get("MAX_CONTENT_LENGTH_BYTES", str(500 * 1024 * 1024))),
)


@APP.errorhandler(413)
def _request_entity_too_large(_err):
    """Answer an oversized upload without a stack trace or a raw exception."""
    limit_mb = (APP.config.get("MAX_CONTENT_LENGTH") or 0) // (1024 * 1024)
    if request.path == "/import_project":
        message = (
            f"Upload is too large (max {limit_mb} MB). Try excluding large CSV output files when "
            "downloading/zipping the project -- import only needs config.json and the polygon "
            ".geojson files to restore it."
        )
    else:
        message = f"Upload is too large. The maximum request size is {limit_mb} MB."
    if request.path.startswith("/api/") or request.path == "/import_project" or request.is_json:
        return jsonify({"error": message}), 413
    return message, 413


# ========== Keycloak Config ==========
# KEYCLOAK_BASE = f"{PUBLIC_HOST}/auth"
#
# Realm and client identity are configuration, not source (SEC-034, F-14).
# These were hardcoded, so provisioning a customer with their own realm meant
# editing this file on their server -- a per-customer source modification that
# a `git pull` from the management console silently reverts, taking the
# customer's login with it.
#
# The defaults preserve the existing TETCOS deployment exactly, so nothing
# changes for an environment that sets none of these.
REALM = os.environ.get("KC_REALM", "Tetcos")
CLIENT_ID = os.environ.get("KC_CLIENT_ID", "heatmap-web")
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
def _enforce_absolute_session_lifetime():
    """Expire a session a fixed period after authentication, however active.

    The idle timeout is handled by PERMANENT_SESSION_LIFETIME, which Flask
    refreshes on every request -- so on its own a user who keeps clicking is
    never logged out. This is the second half of SEC-013: an absolute cap
    measured from the moment of authentication, which activity cannot extend.

    Sessions predating this change carry no auth_time. They are stamped on
    first sight rather than rejected, so deploying it does not log everyone out;
    they then expire normally from that point.
    """
    if _dev_auth_bypass_active() or _test_bypass_active():
        return None
    if "user" not in session:
        return None

    now = time.time()
    started = session.get("auth_time")
    if not started:
        session["auth_time"] = now
        return None

    if now - float(started) > SESSION_ABSOLUTE_HOURS * 3600:
        session.clear()
        is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
        if request.path.startswith("/api/") or request.is_json or is_ajax:
            return jsonify({"error": "Session expired. Please sign in again."}), 401
        return redirect(url_for("login", next=request.url))
    return None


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


def _test_bypass_active() -> bool:
    """True when an in-process test harness has enabled the test bypass.

    Keyed on Flask's app config, which only a test harness sets, rather than on a
    process environment variable. The previous form -- os.environ["TESTING"] == "1"
    -- disabled authentication, CSRF and rate limiting for the whole process with
    **no host restriction**, unlike DEV_AUTH_BYPASS which is confined to loopback.
    A production host that happened to carry TESTING=1 served every @login_required
    route unauthenticated.

    Out-of-process tests (tests/e2e launches the app as a subprocess) cannot set
    app config, and use DEV_AUTH_BYPASS instead -- which is host-restricted.
    """
    return bool(APP.config.get("TESTING"))


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if _test_bypass_active() or _dev_auth_bypass_active():
            return fn(*args, **kwargs)
        if "user" not in session:
            is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
            if request.path.startswith("/api/") or request.is_json or is_ajax:
                return jsonify({"error": "Session expired. Please sign in again."}), 401
            return redirect(url_for("login", next=request.url))
        return fn(*args, **kwargs)

    return wrapper


@APP.errorhandler(RfParamParseError)
def _handle_rf_param_parse_error(exc):
    if isinstance(exc, RfKeyError):
        return _handle_rf_config_error(exc)
    return jsonify(request_validation_error_envelope(exc.codes)), 400


@APP.errorhandler(RadioValidationError)
def _handle_radio_validation_error(exc):
    return jsonify(exc.envelope), 400


@APP.errorhandler(EngineInputError)
def _handle_engine_input_error(exc):
    return jsonify(exc.envelope), exc.status_code


@APP.errorhandler(ClutterConfigError)
def _handle_clutter_config_error(exc):
    return jsonify({"error": "invalid_clutter_config", "detail": str(exc)}), 422


@APP.errorhandler(RfConfigError)
def _handle_rf_config_error(exc):
    return jsonify(_rf_error_payload(exc)), 422


def _rf_error_payload(exc: RfConfigError) -> dict[str, str]:
    """Serialize RF validation failures without losing the invalid field."""

    body = {"error": str(exc)}
    if isinstance(exc, RfKeyError):
        # Saved projects may contain values accepted by older releases. When
        # execution later rejects one, identify the exact browser field.
        body["key"] = exc.key
        body["error_code"] = exc.codes[0]
    return body


@APP.get("/health")
def health():
    """Liveness, plus whether the compute engines are actually being used.

    The engine client falls back to in-process computation whenever an HTTP
    call fails, so the application keeps working with a completely broken
    engine -- just slower, and with no outward sign. Publishing the last
    failure here means "are the engines being used?" can be answered without
    reading stderr on the host, which is what it took on 10 August 2026.

    status stays "ok" while the application is serving. A failed engine is
    degradation, not an outage, and deploy.ps1 waits on this endpoint during
    provisioning -- failing it here would block a deployment over a condition
    the fallback is designed to survive.
    """
    body = {"status": "ok", "service": "ui-app"}
    failures = engine_failures()
    if failures:
        body["engines"] = {
            "degraded": True,
            "detail": failures,
            "note": (
                "Engine calls are failing and falling back to in-process "
                "computation. Results stay correct; runs are slower."
            ),
        }
    return jsonify(body)


@APP.route("/login")
def login():
    next_url = request.args.get("next")
    if _is_safe_next(next_url):
        session["next_url"] = next_url

    if _dev_auth_bypass_active():
        session["user"] = dict(DEV_BYPASS_USER)
        return redirect(session.pop("next_url", None) or "/")

    # OIDC nonce. Authlib persists this against the OAuth state and checks it in
    # authorize_access_token(); the application does not validate it itself.
    # It is deliberately not stored in the session -- an unread session key here
    # previously read as "the nonce is never validated" and produced an incorrect
    # defect disclosure in the security questionnaire (control 5.04).
    nonce = secrets.token_urlsafe(16)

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

    # authorize_access_token() has already validated the ID Token -- signature,
    # issuer, audience, expiry and nonce -- and placed its claims here. These are
    # the authoritative identity for the session; the UserInfo endpoint is a
    # second, separate request and is not a substitute for them.
    id_claims = token.get("userinfo") or {}
    id_sub = id_claims.get("sub")
    if not id_sub:
        APP.logger.warning("OIDC callback rejected: no validated ID Token subject")
        abort(401)

    # UserInfo still supplies the profile fields, which the ID Token need not carry.
    userinfo = oauth.keycloak.get(f"{ISSUER}/protocol/openid-connect/userinfo").json()

    # OIDC Core 5.3.2: the UserInfo subject MUST match the ID Token subject.
    # Without this the session identity comes from an unvalidated response body.
    if userinfo.get("sub") != id_sub:
        APP.logger.warning("OIDC callback rejected: UserInfo subject does not match ID Token subject")
        abort(401)

    # Derive a display username with fallback for null/empty values
    display_name = (userinfo.get("preferred_username") or userinfo.get("name") or "").strip()
    if not display_name:
        display_name = "Tetcos Local User"

    # Idle timeout applies only to a permanent session; auth_time is the anchor
    # for the absolute cap enforced in _enforce_absolute_session_lifetime().
    session.permanent = True
    session["auth_time"] = time.time()

    # The OIDC token is NOT stored. Flask's session is a client-side signed
    # cookie, so anything put here is serialised into Set-Cookie on every
    # response. The full authlib token dict -- access_token, refresh_token,
    # id_token and userinfo, three JWTs -- added several KB to every response
    # and nothing ever read it back: logout clears the session and redirects
    # rather than calling end-session, and no other route touched it.
    #
    # It broke coverage and footprint on 10 August 2026. Those modes redirect
    # /globe -> /globe_loading carrying a ~1.7k query string in Location, and
    # Location plus this cookie overflowed nginx's page-sized header buffer:
    # "upstream sent too big header", surfacing as 502. Point analysis passes
    # a handful of parameters, fit inside the buffer, and kept working --
    # which is what made it look like an engine fault.
    #
    # SESSION_REFRESH_EACH_REQUEST (SEC-013) turned this from intermittent
    # into constant, since Set-Cookie now rides every response rather than
    # only the ones that modify the session. That flag has to stay for the
    # idle timeout to be an idle timeout, so the cookie is what shrinks.
    #
    # nginx's buffers were raised as well. Both were needed: the buffer stops
    # a long query string alone from overflowing, this stops the cookie from
    # spending the budget before the query string arrives.
    #
    # If a future change needs the id_token -- RP-initiated logout is the
    # likely one -- store that single field, as manage_server.py does, not
    # the whole dict.
    session["user"] = {
        # Bound to the validated ID Token, not to the UserInfo response.
        "sub": id_sub,
        "preferred_username": userinfo.get("preferred_username"),
        "email": userinfo.get("email"),
        "name": userinfo.get("name"),
        "username": display_name,
    }

    # Stamp the account record for the management console's user page
    # (SEC-031). Best-effort by design -- see record_account_login.
    record_account_login(session["user"])

    next_url = session.pop("next_url", None)
    if next_url and _is_safe_next(next_url):
        return redirect(next_url)
    return redirect("/")


@APP.route("/logout")
def logout():
    user_id = session.get("user", {}).get("sub")
    next_url = request.args.get("next")
    if user_id:
        with _USER_STATES_LOCK:
            _USER_STATES.pop(str(user_id), None)

    # Local dev bypass: just clear and reseed dev user (no Keycloak)
    if _dev_auth_bypass_active():
        session.clear()
        session["user"] = dict(DEV_BYPASS_USER)
        return redirect("/")

    # Production: clear local session and go through the normal login
    # flow again. The login() route will call Keycloak with
    # prompt="login", so the user is forced to re-enter credentials.
    session.clear()
    if _is_safe_next(next_url):
        return redirect(url_for("login", next=next_url))
    return redirect(url_for("login"))


CESIUM_TOKEN = get_cesium_token()
CESIUM_LOCAL = REPO_ROOT / "Cesium/Build/Cesium"

# Ensure WorldCover directory exists
WORLDCOVER_DIR.mkdir(parents=True, exist_ok=True)

# Projects directory for saving/loading configurations
PROJECTS_DIR = REPO_ROOT / "projects"
PROJECTS_DIR.mkdir(parents=True, exist_ok=True)

# Working folder name for unsaved/current outputs under each user's projects
CURRENT_PROJECT_FOLDER = "Current"
USER_SETTINGS_FILENAME = "UserSettings.json"

# Account record read by the management console's user page (SEC-031). Written
# at login so deprovisioning decisions can be made from real dates rather than
# from Keycloak's event log, which expires after 30 days -- exactly the window
# that makes a dormant account invisible.
ACCOUNT_RECORD_FILENAME = "account.json"

# Project folders are directories at the same level as these files, so a project
# named "account.json" or "UserSettings.json" would collide with them. Reserved
# so it cannot happen. (The duplicate assignment previously here was a no-op.)
RESERVED_PROJECT_NAMES = {
    CURRENT_PROJECT_FOLDER.lower(),
    USER_SETTINGS_FILENAME.lower(),
    ACCOUNT_RECORD_FILENAME.lower(),
}


def _filesystem_error(message: str, exc: BaseException, status: int = 500):
    """Return a generic error carrying a correlation id, and log the detail.

    OSError messages carry the path that failed -- for example
    "[Errno 13] Permission denied: /app/ui/projects/<subject>/Mission/config.json".
    Returning that to the browser discloses the server's directory layout, the
    deployment root and another user's subject identifier, to anyone who can
    provoke a file error (SEC-015, F-8).

    The correlation id is the point: the user gets something to quote, and the
    detail stays in the server log where it is useful and not disclosed.
    """
    ref = uuid.uuid4().hex[:12]
    APP.logger.error("[%s] %s", ref, message, exc_info=exc)
    return jsonify({"error": f"{message}. Reference: {ref}"}), status


def summarise_user_data(user_id: str) -> dict:
    """Return project count, file count and total bytes for one user's folder."""
    base = PROJECTS_DIR / str(user_id)
    if not base.is_dir():
        return {"projects": 0, "files": 0, "bytes": 0}

    total = 0
    files = 0
    for path in base.rglob("*"):
        if path.is_file():
            try:
                total += path.stat().st_size
                files += 1
            except OSError:
                # A file removed mid-walk should not fail the whole summary.
                continue
    projects = sum(1 for p in base.iterdir() if p.is_dir())
    return {"projects": projects, "files": files, "bytes": total}


def build_user_data_archive(user_id: str, *, redact_settings: bool) -> io.BytesIO:
    """Zip one user's folder into memory and return the buffer.

    Built in memory rather than to a temp file deliberately. On Windows
    send_file still holds the handle when after_this_request fires, so the
    temp-file version leaked one zip per export -- silently, into the system
    temp directory, indefinitely. An in-memory buffer has nothing to clean up.

    The cost is holding one compressed copy in RAM. Project folders are CSV and
    JSON, so that is modest; if exports ever grow large enough to matter the fix
    is a streaming zip, not a return to temp files.

    redact_settings controls UserSettings.json, which holds third-party API
    tokens in plaintext. A user exporting their own data gets their own tokens
    back -- theirs to have. An administrator exporting someone else's data must
    not, or a data-portability feature becomes a credential-harvesting one. The
    file is replaced with a note rather than dropped, so the export does not
    silently look complete when it is not.
    """
    base = PROJECTS_DIR / str(user_id)
    buffer = io.BytesIO()

    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        if base.is_dir():
            for path in sorted(base.rglob("*")):
                if not path.is_file():
                    continue
                arcname = path.relative_to(base).as_posix()
                if redact_settings and path.name == USER_SETTINGS_FILENAME:
                    archive.writestr(
                        arcname + ".REDACTED.txt",
                        "This file holds the user's own third-party API tokens and is "
                        "deliberately excluded from an administrator-initiated export.\n"
                        "The user can export it themselves from within the application.\n",
                    )
                    continue
                try:
                    archive.write(path, arcname)
                except OSError:
                    # A file removed mid-archive must not fail the whole export.
                    APP.logger.warning("Skipped unreadable file in export: %s", arcname)

    buffer.seek(0)
    return buffer


def delete_user_data(user_id: str) -> dict:
    """Delete one user's project data. Returns what was removed.

    Removes the contents of projects/<sub>/ and the directory itself. The
    account is untouched: this is data deletion, not deprovisioning, so the user
    can sign in again and start clean. Summarised before deletion so the audit
    record can state what was actually destroyed rather than merely that a
    delete was requested.
    """
    base = PROJECTS_DIR / str(user_id)
    summary = summarise_user_data(user_id)
    if base.is_dir():
        shutil.rmtree(base, ignore_errors=False)
    with _USER_STATES_LOCK:
        _USER_STATES.pop(str(user_id), None)
    return summary


def get_user_state(user_id: str | None = None) -> UserState:
    """Return (creating if needed) the UserState for the current or given user."""
    if user_id is None:
        user_id = get_user_id()  # raises RuntimeError if unauthenticated
    execution = getattr(g, "run_execution", None) if has_app_context() else None
    if execution is not None and execution.user_id == str(user_id) and execution.state is not None:
        return execution.state
    now = time.time()
    with _USER_STATES_LOCK:
        _evict_user_states_locked(now)
        if user_id not in _USER_STATES:
            _USER_STATES[user_id] = UserState()
        user_state = _USER_STATES[user_id]
        user_state.last_access = now
    bind_engine_cancel_event(user_state.engine_cancel_event)
    return user_state


def _new_run_state(base: UserState) -> UserState:
    """Copy user configuration into an isolated run working set."""
    state = UserState()
    # User-scoped objects that legitimately span every run of one user; share
    # them by reference. The run_registry and its lock in particular MUST be the
    # same objects so the commit path (_update_new_live_run) finds the
    # RunExecution and its captured snapshot version (a fresh default here left
    # the CAS inert and let concurrent live commits silently overwrite).
    user_wide_fields = {
        "run_registry",
        "run_registry_lock",
        "current_run_id",
        "save_lock",
        "point_live_session_lock",
        "last_access",
    }
    # Run-local operational objects that must be OWNED by the reserving
    # RunExecution, never sourced from the user-wide base (that aliases
    # interleaved runs: progress on the wrong tab, cross-run cancel/job cleanup).
    # Leave them as the fresh per-run defaults here; _activate_execution_run
    # rebinds them to the owning RunExecution's authoritative objects.
    run_local_fields = {"progress", "engine_cancel_event", "radio_engine_jobs"}
    # The TLEs a run used are set by the run itself when it builds its
    # constellation (or restores its record); a copy of the base's would be an
    # earlier, unrelated run's TLEs that a save then archives as this run's (R7-01).
    run_owned_fields = {"session_tles"}
    for name in UserState.__dataclass_fields__:
        if name in user_wide_fields:
            setattr(state, name, getattr(base, name))
            continue
        if name in run_local_fields or name in run_owned_fields:
            continue
        value = getattr(base, name)
        try:
            setattr(state, name, copy.deepcopy(value))
        except (TypeError, ValueError):
            setattr(state, name, copy.copy(value))
    return state


def _activate_execution_run(execution: RunExecution) -> UserState:
    if execution.state is None:
        execution.state = UserState()
    # The activated run-local state must reference the RunExecution's OWN
    # operational objects so route code reached via get_user_state()->
    # execution.state and the RunExecution share one authoritative progress /
    # cancel-event / owned-job set. Binding these here (rather than sourcing them
    # from the user-wide base in _new_run_state) is what keeps interleaved runs
    # from aliasing each other's progress, cancellation, and job cleanup.
    execution.state.progress = execution.progress
    execution.state.engine_cancel_event = execution.cancel_event
    execution.state.radio_engine_jobs = execution.radio_engine_jobs
    g.run_execution = execution
    return execution.state


def _reap_reserved_runs(us: UserState, *, max_idle_s: float = 1800.0) -> None:
    now = time.monotonic()
    with us.run_registry_lock:
        for run_id, execution in list(us.run_registry.items()):
            if execution.persisted or execution.compute_in_flight:
                continue
            if now - execution.last_touched >= max_idle_s:
                us.run_registry.pop(run_id, None)


_USER_WIDE_PROGRESS_REGISTRIES = (
    "point_preparations_by_run",
    "coverage_preparations_by_run",
    "footprint_preparations_by_run",
    "point_preparations_lock",
)


def _share_user_progress_registries(progress, base_progress) -> None:
    """Point a run's own progress at the user's preparation-status registries.

    Each Earth-fixed run owns its progress messages, but main's per-run
    preparation statuses are looked up by run id across requests, so every
    progress object of one user shares the same registry dicts (and lock).
    """
    if progress is base_progress:
        return
    for name in _USER_WIDE_PROGRESS_REGISTRIES:
        setattr(progress, name, getattr(base_progress, name))


def _reserve_execution_run(us: UserState, analysis_mode: str) -> RunExecution:
    """Reserve process-local state before a preparation route mutates UserState."""
    _reap_reserved_runs(us)
    execution = RunExecution(
        run_id=uuid.uuid4().hex,
        user_id=get_user_id(),
        analysis_mode=analysis_mode,
        state=_new_run_state(us),
        durable_failure=request.args.get("const_mode") == "live",
    )
    # The viewer's URL carries the run_token its page posted the run's settings
    # under; link the two so a save of this run writes those settings (R6-01).
    _link_run_token(execution.user_id, execution.run_id, request.args.get("run_token"))
    _share_user_progress_registries(execution.progress, us.progress)
    with us.run_registry_lock:
        us.run_registry[execution.run_id] = execution
        us.current_run_id = execution.run_id
    us.progress = execution.progress
    us.engine_cancel_event = execution.cancel_event
    us.radio_engine_jobs = execution.radio_engine_jobs
    bind_engine_cancel_event(execution.cancel_event)
    _activate_execution_run(execution)
    return execution


def _bind_execution_run(us: UserState, run_id: str | None, analysis_mode: str) -> RunExecution | None:
    if not run_id:
        return None
    current = getattr(g, "run_execution", None) if has_app_context() else None
    if current is not None and current.run_id == str(run_id):
        if current.user_id != get_user_id() or current.analysis_mode != analysis_mode:
            raise RunBindingError("missing, foreign, or mismatched run id")
        return current
    with us.run_registry_lock:
        execution = us.run_registry.get(str(run_id))
    if execution is None:
        stored = live_source_store.retrieve_run(str(run_id))
        if not stored or stored.get("kind") != "live_source_selection_v2":
            # Not a persisted live run: a run id from main's per-user
            # preparation/live-session bookkeeping (or an unknown id). Bind it to
            # the caller's OWN user-wide state, exactly as main does; the route
            # then answers an unknown id with its own 404/410 message.
            return _bind_user_state_run(us, str(run_id), analysis_mode)
        # Ownership requires EXACT user-id equality; a missing user_id is NOT a
        # legacy wildcard (a migrated/malformed row must not attach to whoever
        # supplies its run id).
        if not stored or stored.get("user_id") != get_user_id() or stored.get("analysis_mode") != analysis_mode:
            raise RunBindingError("missing, foreign, or mismatched run id")
        candidate = RunExecution(
            run_id=str(run_id),
            user_id=get_user_id(),
            analysis_mode=analysis_mode,
            state_version=int(stored.get("_state_version", 0)),
            lifecycle_generation=int(stored.get("_lifecycle_generation", 0)),
            lifecycle_state=str(stored.get("_lifecycle_state", "active")),
            failure=stored.get("run_failure"),
            persisted=True,
            # A persisted live_source_selection_v2 run is a live run: its failure
            # must be recorded durably even when this process re-binds it from a
            # poll route that carries no const_mode argument.
            durable_failure=True,
            state=_new_run_state(us),
        )
        _share_user_progress_registries(candidate.progress, us.progress)
        with us.run_registry_lock:
            execution = us.run_registry.setdefault(str(run_id), candidate)
        if execution.user_id != get_user_id() or execution.analysis_mode != analysis_mode:
            raise RunBindingError("missing, foreign, or mismatched run id")
        execution.last_touched = time.monotonic()
    us.current_run_id = execution.run_id
    us.progress = execution.progress
    us.engine_cancel_event = execution.cancel_event
    us.radio_engine_jobs = execution.radio_engine_jobs
    bind_engine_cancel_event(execution.cancel_event)
    _activate_execution_run(execution)
    return execution


def _user_wide_state(us: UserState) -> UserState:
    """The caller's user-wide UserState (not an isolated run copy)."""
    with _USER_STATES_LOCK:
        return _USER_STATES.get(get_user_id(), us)


def _bind_user_state_run(us: UserState, run_id: str, analysis_mode: str) -> RunExecution:
    """Bind a non-persisted run id to the caller's user-wide state (main semantics).

    Main keys preparations, prepared views, clutter tallies and in-memory live
    sessions by run id inside the user's own UserState/progress. Such ids are
    not Earth-fixed reserved runs, so they share the user-wide objects instead of
    an isolated copy. The execution is transient (not registered): ownership is
    inherent because it only ever reaches the caller's own state.
    """
    base = _user_wide_state(us)
    execution = RunExecution(
        run_id=run_id,
        user_id=get_user_id(),
        analysis_mode=analysis_mode,
        state=base,
        progress=base.progress,
        cancel_event=base.engine_cancel_event,
        radio_engine_jobs=base.radio_engine_jobs,
    )
    # Marks a main-style run: its state lives in the store/user state, not in
    # an isolated Earth-fixed reservation.
    execution.user_state_run = True
    if has_request_context():
        # As for a reserved run, the page's run_token names this run's settings.
        _link_run_token(execution.user_id, run_id, request.args.get("run_token"))
    base.current_run_id = run_id
    bind_engine_cancel_event(execution.cancel_event)
    _activate_execution_run(execution)
    return execution


def _tag_failed_timestep_index(exc: BaseException, index: int) -> None:
    """Record which timestep failed on the exception (innermost tag wins)."""
    if getattr(exc, "failed_timestep_index", None) is None:
        try:
            exc.failed_timestep_index = int(index)
        except (AttributeError, TypeError, ValueError):
            pass


def _settle_timestep_failure(
    future_to_index: dict, results: list, failed_index: int, exc: BaseException
) -> BaseException:
    """Called when timestep `failed_index` raised `exc` in a parallel temporal run.

    Waits for the earlier timesteps (they may still be running), stores each one
    that succeeded in `results`, and returns the exception of the lowest failing
    timestep, tagged with its index. The unbroken run of finished timesteps before
    it is attached as `completed_timesteps`, so the caller can keep them readable
    after the run fails (REV4-05).
    """
    first_exc, first_index = exc, failed_index
    for earlier_future, earlier_index in sorted(future_to_index.items(), key=lambda item: item[1]):
        if earlier_index >= first_index:
            break
        if results[earlier_index] is not None:
            continue
        try:
            _, timestep = earlier_future.result()
        except Exception as earlier_exc:
            first_exc, first_index = earlier_exc, earlier_index
            break
        results[earlier_index] = timestep
    _tag_failed_timestep_index(first_exc, first_index)
    try:
        first_exc.completed_timesteps = list(results[:first_index])
    except AttributeError:
        pass
    return first_exc


def _failed_timestep_index(exc: BaseException, us: UserState, analysis_mode: str, live: bool) -> int | None:
    """earth_fixed_run_failure_v1.failed_timestep_index: the index the compute
    tagged on the exception (temporal runs), else for a live run the index of
    the sample being added (each poll rolls its own timestep back on failure, so
    that is the count of committed samples). None when unknown."""
    tagged = getattr(exc, "failed_timestep_index", None)
    if isinstance(tagged, int) and not isinstance(tagged, bool) and tagged >= 0:
        return tagged
    if not live:
        return None
    try:
        series = {
            "point": us.live_point_analysis_timesteps,
            "coverage": us.live_session_timesteps,
            "footprint": us.live_footprint_timesteps,
        }.get(analysis_mode)
        return len(series) if isinstance(series, list) else None
    except Exception:
        return None


def _note_request_pointing_mode(pointing_mode: str | None) -> None:
    """Remember the pointing mode of the request being served (for error labelling)."""
    if pointing_mode and has_request_context():
        g.pointing_mode = pointing_mode


def _current_pointing_mode() -> str | None:
    return getattr(g, "pointing_mode", None) if has_request_context() else None


def _envelope_for_pointing_mode(envelope: dict, pointing_mode: str | None) -> dict:
    """Top-level label of a runtime-failure envelope follows the run's pointing
    mode: an explicitly nadir run reports ``runtime_failed``; Earth-fixed (and an
    unknown mode) keep ``earth_fixed_runtime_failed``. Only the label changes."""
    if (
        pointing_mode == "nadir"
        and isinstance(envelope, dict)
        and envelope.get("error") == "earth_fixed_runtime_failed"
    ):
        return {**envelope, "error": "runtime_failed"}
    return envelope


def _run_pointing_mode(execution, analysis_mode: str, us: UserState) -> str | None:
    """Pointing mode of the run being recorded, or None when it is not known."""
    state = getattr(execution, "state", None) or us
    try:
        if analysis_mode == "point":
            source = getattr(state, "point_analysis_rf_params", None)
        else:
            source = getattr(state, "coverage_aoi", None)
        mode = (source or {}).get("pointing_mode")
    except Exception:
        return None
    return mode if isinstance(mode, str) else None


def _record_run_failure(execution, exc: BaseException, analysis_mode: str, us: UserState) -> None:
    """Record `exc` as the run's failure (earth_fixed_run_failure_v1) and move the
    run to the failed state; durable runs persist it. Does nothing when the run is
    no longer active. Used by _run_compute_guard and by routes that report a
    failure themselves instead of raising it."""
    with execution.lock:
        lifecycle_state = execution.lifecycle_state
    if lifecycle_state != "active":
        return
    error_codes = getattr(exc, "codes", None)
    failure_code = getattr(exc, "code", None)
    if not failure_code and isinstance(error_codes, (list, tuple)) and error_codes:
        failure_code = error_codes[0]
    # Capture the EXACT original error envelope so failed routes can
    # replay it deterministically rather than only a reduced summary.
    error_envelope = None
    exc_payload = exc.args[0] if getattr(exc, "args", None) else None
    if isinstance(exc, RfKeyError):
        # RfKeyError is both a saved-configuration and a typed request error.
        # It has a .code, but it must remain a field-specific validation
        # envelope rather than being misclassified as an Earth-Fixed runtime
        # failure.
        error_envelope = request_validation_error_envelope(exc.codes)
    elif isinstance(exc, CoverageMergeError):
        error_envelope = coverage_assignment_merge_error_envelope(exc.codes)
    elif isinstance(exc, RadioValidationError):
        error_envelope = exc.envelope
    elif isinstance(exc_payload, dict) and exc_payload.get("error"):
        error_envelope = exc_payload
    elif getattr(exc, "code", None) is not None:
        try:
            error_envelope = earth_fixed_runtime_error_envelope(exc)
        except Exception:
            error_envelope = None
    elif isinstance(error_codes, (list, tuple)) and error_codes:
        try:
            error_envelope = request_validation_error_envelope(list(error_codes))
        except Exception:
            error_envelope = None
    if error_envelope is None:
        # Always materialize a non-null envelope, even for a generic
        # exception, so the stored failure can be replayed exactly.
        try:
            error_envelope = earth_fixed_runtime_error_envelope(
                EarthFixedRuntimeError(failure_code or "run_compute_failed", detail=str(exc))
            )
        except Exception:
            error_envelope = {
                "error": "earth_fixed_runtime_failed",
                "errors": [
                    {
                        "code": failure_code or "run_compute_failed",
                        "message": str(exc),
                        "field": getattr(exc, "field", None),
                        "category": "runtime",
                    }
                ],
            }
    # Every path above (typed, wrapped, generic) is labelled by the run's mode.
    error_envelope = _envelope_for_pointing_mode(
        error_envelope, _run_pointing_mode(execution, analysis_mode, us) or _current_pointing_mode()
    )
    failure = {
        "schema": "earth_fixed_run_failure_v1",
        "code": failure_code or "run_compute_failed",
        "message": str(exc),
        "field": getattr(exc, "field", None),
        "error_envelope": error_envelope,
        # Fine-grained operation (live_point / live_coverage /
        # temporal_coverage / ...), not just the coarse analysis mode.
        "failed_operation": (f"live_{analysis_mode}" if execution.durable_failure else f"temporal_{analysis_mode}"),
        "failed_at": normalize_simulation_time(_dt.datetime.now(_dt.timezone.utc))[0],
        # The run's own state holds its timesteps (an isolated copy
        # for a reserved/persisted run, the user-wide state otherwise).
        "failed_timestep_index": _failed_timestep_index(
            exc, getattr(execution, "state", None) or us, analysis_mode, bool(execution.durable_failure)
        ),
    }
    if execution.durable_failure and not execution.persisted:
        # First failure before any persistence: a SINGLE atomic INSERT
        # already in the failed terminal state (no active-then-fail
        # window that a crash could leave as an empty active run).
        live_source_store.store_run(
            {
                "kind": "live_source_selection_v2",
                "analysis_mode": analysis_mode,
                "user_id": execution.user_id,
                "_lifecycle_state": "failed",
                "_lifecycle_generation": 1,
                "run_failure": failure,
            },
            run_id=execution.run_id,
        )
        execution.persisted = True
        failed = True
    else:
        failed = live_source_store.fail_run(execution.run_id, failure) if execution.durable_failure else True
    with execution.lock:
        if failed:
            execution.failure = failure
            execution.lifecycle_state = "failed"
        else:
            current = live_source_store.retrieve_run(execution.run_id) or {}
            execution.failure = current.get("run_failure")
            execution.lifecycle_state = current.get("_lifecycle_state", execution.lifecycle_state)


# The query keys a run's prepare/ready request adds to the run's own inputs.
_RUN_REQUEST_CONTROL_KEYS = ("run_id", "prepare", "ready")


def _pin_run_request_to_recorded_inputs(execution: RunExecution | None) -> None:
    """Make a run's prepare and ready requests compute from the inputs its
    loading route recorded (R6-01), not from their own query string.

    The loading page requests the run's target URL, which carries the same
    parameters the loading route recorded; this keeps a request whose query
    was changed after the run started (by hand or otherwise) from computing a
    run that its recorded inputs, and so a saved project, do not describe.
    Only the control keys come from the request itself. A run with no recorded
    inputs is left as it is: a save of it is refused anyway.
    """
    if execution is None:
        return
    args = request.args
    if args.get("prepare") != "1" and args.get("ready") != "1":
        return
    record, _ = _read_run_inputs(execution.run_id, execution)
    if not isinstance(record, dict) or str(record.get("run_id")) != str(execution.run_id):
        return
    pinned = {str(key): value for key, value in record["params"].items()}
    for key in _RUN_REQUEST_CONTROL_KEYS:
        if key in args:
            pinned[key] = args.get(key)
    request.args = ImmutableMultiDict(pinned)


def _run_lists_missing_response():
    """A prepare or ready request whose URL names a run_list_id must get its lists
    from the run's recorded inputs (see store_run_lists). If the pin found no
    record, answer 410 rather than computing a run with no lists, which would
    report a misleading "No satellites defined" or "targets required"."""
    args = request.args
    if args.get("prepare") != "1" and args.get("ready") != "1":
        return None
    if not args.get("run_list_id") or any(key in args for key in RUN_LIST_FIELDS):
        return None
    if request.headers.get("X-Astra-Loading-Prepare") == "1":
        return jsonify({"error": RUN_LIST_UNAVAILABLE_MESSAGE, "code": "run_lists_unavailable"}), 410
    return _ready_run_error_page(
        RUN_LIST_UNAVAILABLE_MESSAGE, 410, title="Run unavailable", heading="This run could not start"
    )


def _run_compute_guard(analysis_mode: str):
    """Serialize one run's compute phase while allowing stop/cancel requests through."""

    def decorator(handler):
        @wraps(handler)
        def guarded(*args, **kwargs):
            run_id = request.args.get("run_id")
            us = get_user_state()
            if run_id:
                execution = _bind_execution_run(us, run_id, analysis_mode)
            else:
                # No run id: main's per-user semantics on the user-wide state;
                # a prepare request mints its run id from this execution.
                execution = _bind_user_state_run(us, uuid.uuid4().hex, analysis_mode)
            if run_id:
                _pin_run_request_to_recorded_inputs(execution)
            # Also covers a prepare/ready request without run_id: it has no
            # record to restore from, so its lists are missing too.
            missing_lists = _run_lists_missing_response()
            if missing_lists is not None:
                return missing_lists
            while True:
                with execution.lock:
                    stored = live_source_store.retrieve_run(execution.run_id) if execution.persisted else None
                    if execution.persisted and stored is None:
                        return jsonify({"error": "run_not_found", "run_id": execution.run_id}), 404
                    if stored is not None:
                        execution.state_version = int(stored.get("_state_version", execution.state_version))
                        execution.lifecycle_generation = int(
                            stored.get("_lifecycle_generation", execution.lifecycle_generation)
                        )
                        execution.lifecycle_state = str(stored.get("_lifecycle_state", execution.lifecycle_state))
                        execution.failure = stored.get("run_failure") or execution.failure
                    if execution.lifecycle_state == "failed":
                        return _earth_fixed_failed_response(execution.failure, execution.run_id)
                    if execution.lifecycle_state != "active":
                        return jsonify({"error": "run_not_available", "run_id": execution.run_id}), 409
                    if not execution.compute_in_flight:
                        execution.snapshot_version = int(stored.get("_state_version", 0)) if stored else 0
                        execution.snapshot_generation = int(stored.get("_lifecycle_generation", 0)) if stored else 0
                        execution.compute_in_flight = True
                        execution.last_touched = time.monotonic()
                        break
                    execution.last_touched = time.monotonic()
                time.sleep(0.05)
            try:
                return handler(*args, **kwargs)
            except LiveRunConflict:
                # A benign, retryable CAS conflict (a concurrent poll won the
                # race). Do NOT mark the run failed or 500 it; the errorhandler
                # returns a 409 and the client re-polls. The finally block below
                # still clears the in-flight snapshot state.
                raise
            except Exception as exc:
                _record_run_failure(execution, exc, analysis_mode, us)
                raise
            finally:
                with execution.lock:
                    execution.compute_in_flight = False
                    execution.snapshot_version = None
                    execution.snapshot_generation = None
                    execution.last_touched = time.monotonic()

        return guarded

    return decorator


def get_user_id() -> str:
    """Return current authenticated user's subject identifier from session.

    Raises RuntimeError when no user in session (should be guarded by @login_required).
    """
    if "user" not in session or not session["user"].get("sub"):
        if _test_bypass_active():
            return str(DEV_BYPASS_USER["sub"])
        raise RuntimeError("Unauthenticated")
    return str(session["user"]["sub"])


def _serialize_point_live_state(fn):
    """Keep live-run restore routes from interleaving shared UserState."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        user_state = get_user_state(get_user_id())
        with user_state.point_live_session_lock:
            return fn(*args, **kwargs)

    wrapper._serializes_point_live_state = True
    return wrapper


def _register_preparation_status(us: UserState, preparations_by_run: dict[str, dict], run_id: str) -> None:
    with us.progress.point_preparations_lock:
        preparations_by_run.pop(run_id, None)
        preparations_by_run[run_id] = {
            "complete": False,
            "error": None,
            "run_id": run_id,
        }
        while len(preparations_by_run) > 5:
            preparations_by_run.pop(next(iter(preparations_by_run)))


def _get_preparation_status(us: UserState, preparations_by_run: dict[str, dict], run_id: str) -> dict | None:
    with us.progress.point_preparations_lock:
        status = preparations_by_run.pop(run_id, None)
        if status is not None:
            preparations_by_run[run_id] = status
            return dict(status)
        return None


def _finish_preparation_status(
    us: UserState, preparations_by_run: dict[str, dict], run_id: str, *, error: str | None = None
) -> None:
    with us.progress.point_preparations_lock:
        status = preparations_by_run.get(run_id)
        if status is not None:
            status["error"] = error
            status["run_id"] = run_id
            status["complete"] = True


def _register_point_preparation(us: UserState, run_id: str) -> None:
    _register_preparation_status(us, us.progress.point_preparations_by_run, run_id)


def _get_point_preparation_status(us: UserState, run_id: str) -> dict | None:
    return _get_preparation_status(us, us.progress.point_preparations_by_run, run_id)


def _finish_point_preparation(us: UserState, run_id: str, *, error: str | None = None) -> None:
    _finish_preparation_status(us, us.progress.point_preparations_by_run, run_id, error=error)


def _register_coverage_preparation(us: UserState, run_id: str) -> None:
    _register_preparation_status(us, us.progress.coverage_preparations_by_run, run_id)


def _get_coverage_preparation_status(us: UserState, run_id: str) -> dict | None:
    return _get_preparation_status(us, us.progress.coverage_preparations_by_run, run_id)


def _finish_coverage_preparation(us: UserState, run_id: str, *, error: str | None = None) -> None:
    _finish_preparation_status(us, us.progress.coverage_preparations_by_run, run_id, error=error)


def _register_footprint_preparation(us: UserState, run_id: str) -> None:
    _register_preparation_status(us, us.progress.footprint_preparations_by_run, run_id)


def _get_footprint_preparation_status(us: UserState, run_id: str) -> dict | None:
    return _get_preparation_status(us, us.progress.footprint_preparations_by_run, run_id)


def _finish_footprint_preparation(us: UserState, run_id: str, *, error: str | None = None) -> None:
    _finish_preparation_status(us, us.progress.footprint_preparations_by_run, run_id, error=error)


def _current_user_id_or_none() -> str | None:
    """Return the current user's subject identifier, or None when unauthenticated.

    Used for ownership tagging where the caller must not raise -- the guard is
    @login_required on the route, this is the binding of the record to the user.
    """
    try:
        return get_user_id()
    except RuntimeError:
        return None


def _last_run_config_path() -> Path:
    """Return per-user LastRunConfig path under their Current folder."""
    try:
        user_id = get_user_id()
        return get_project_dir(CURRENT_PROJECT_FOLDER, user_id) / "LastRunConfig.json"
    except RuntimeError:
        return BASE_DIR / "LastRunConfig.json"  # unauthenticated fallback (dev only)


def get_user_projects_base(user_id: str | None = None) -> Path:
    """Return base projects folder for a given user and ensure it exists."""
    if user_id is None:
        user_id = get_user_id()
    base = PROJECTS_DIR / str(user_id)
    base.mkdir(parents=True, exist_ok=True)  # idempotent, fast after first call
    return base


def get_user_settings_path(user_id: str | None = None) -> Path:
    """Return the per-user settings JSON path."""
    return get_user_projects_base(user_id) / USER_SETTINGS_FILENAME


def get_account_record_path(user_id: str | None = None) -> Path:
    """Return the per-user account-record path."""
    return get_user_projects_base(user_id) / ACCOUNT_RECORD_FILENAME


def record_account_login(user: dict) -> None:
    """Stamp the user's account record at login. Never raises into the caller.

    The management console's user page reads these to show who owns each project
    folder and how long it has been dormant, so an administrator can decide what
    to delete (SEC-031). Deletion is a human decision here; there is no
    automatic expiry, which is why the dates have to be trustworthy.

    Deliberately written by the application rather than read from Keycloak. The
    realm expires login events after 30 days, so a user idle longer than that
    has no login event left -- and dormant accounts are precisely the ones the
    page exists to surface. A file on disk has no such horizon, and it keeps the
    console free of any dependency on the identity provider, which matters once
    a customer federates to their own (5.08).

    Failure is logged and swallowed. A full disk or a permissions fault must not
    stop anyone signing in.
    """
    sub = (user or {}).get("sub")
    if not sub:
        return

    try:
        path = get_account_record_path(str(sub))

        existing = {}
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8")) or {}
            except (OSError, ValueError):
                # A corrupt record is replaced rather than allowed to block the
                # write; losing a login count matters less than losing the date.
                existing = {}

        now = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        record = {
            "sub": str(sub),
            "username": user.get("preferred_username") or user.get("username") or "",
            "email": user.get("email") or "",
            "name": user.get("name") or "",
            # Timestamps live in the file, not in its mtime: a restore from
            # backup or a file copy rewrites mtime and would silently make a
            # dormant account look active.
            "first_seen": existing.get("first_seen") or now,
            "last_login": now,
            "login_count": int(existing.get("login_count") or 0) + 1,
        }

        # Atomic: a crash mid-write must not leave truncated JSON for the
        # console to parse on every page load.
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(record, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        APP.logger.warning("Failed to write account record for %s", sub, exc_info=True)


def _custom_antenna_csrf_token() -> str:
    token = session.get(_CUSTOM_ANTENNA_CSRF_SESSION_KEY)
    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        session[_CUSTOM_ANTENNA_CSRF_SESSION_KEY] = token
    return token


def custom_antenna_csrf_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if _test_bypass_active() or _dev_auth_bypass_active():
            return fn(*args, **kwargs)
        expected = session.get(_CUSTOM_ANTENNA_CSRF_SESSION_KEY)
        supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
        if not expected or not supplied or not secrets.compare_digest(str(expected), str(supplied)):
            return jsonify(build_error_payload(code="csrf_invalid", message="Invalid CSRF token.")), 403
        return fn(*args, **kwargs)

    return wrapper


def _custom_antenna_rate_identity() -> str:
    try:
        return f"user:{get_user_id()}"
    except RuntimeError:
        return f"ip:{request.remote_addr or 'unknown'}"


def custom_antenna_rate_limited(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if _test_bypass_active():
            return fn(*args, **kwargs)
        now = time.monotonic()
        cutoff = now - CUSTOM_ANTENNA_RATE_LIMIT_WINDOW_S
        identity = _custom_antenna_rate_identity()
        with _CUSTOM_ANTENNA_RATE_LOCK:
            expired = [key for key, window in _CUSTOM_ANTENNA_RATE_WINDOWS.items() if not window or window[-1] < cutoff]
            for key in expired:
                _CUSTOM_ANTENNA_RATE_WINDOWS.pop(key, None)
            window = _CUSTOM_ANTENNA_RATE_WINDOWS.setdefault(identity, deque())
            while window and window[0] < cutoff:
                window.popleft()
            if len(window) >= CUSTOM_ANTENNA_RATE_LIMIT_COUNT:
                return jsonify(
                    build_error_payload(code="rate_limited", message="Too many custom antenna requests.")
                ), 429
            window.append(now)
        return fn(*args, **kwargs)

    return wrapper


def _custom_antenna_error_response(
    *,
    code: str,
    message: str,
    status: int,
    detail: str | None = None,
    line_no: int | None = None,
    filename: str | None = None,
    source_format: str | None = None,
):
    return (
        jsonify(
            build_error_payload(
                code=code,
                message=message,
                detail=detail,
                line_no=line_no,
                filename=filename,
                source_format=source_format,
            )
        ),
        status,
    )


def _read_custom_pattern_upload(expected_suffixes: set[str]):
    file = request.files.get("pattern_file")
    if file is None or not file.filename:
        return None, _custom_antenna_error_response(
            code=CustomAntennaErrorCode.MISSING_FILE,
            message="No custom antenna pattern file was uploaded.",
            status=400,
        )

    filename = Path(file.filename).name
    if Path(filename).suffix.lower() not in expected_suffixes:
        return None, _custom_antenna_error_response(
            code=CustomAntennaErrorCode.INVALID_EXTENSION,
            message="Unsupported custom antenna pattern file extension.",
            status=415,
            filename=filename,
        )

    try:
        raw = file.read(CUSTOM_ANTENNA_UPLOAD_MAX_BYTES + 1)
    except Exception as exc:  # noqa: BLE001
        return None, _custom_antenna_error_response(
            code=CustomAntennaErrorCode.READ_FAILED,
            message="Could not read custom antenna pattern file.",
            detail=str(exc),
            status=400,
            filename=filename,
        )

    if not raw:
        return None, _custom_antenna_error_response(
            code=CustomAntennaErrorCode.EMPTY_FILE,
            message="Custom antenna pattern file is empty.",
            status=400,
            filename=filename,
        )
    if len(raw) > CUSTOM_ANTENNA_UPLOAD_MAX_BYTES:
        return None, _custom_antenna_error_response(
            code=CustomAntennaErrorCode.FILE_TOO_LARGE,
            message="Custom antenna pattern file is too large.",
            status=413,
            filename=filename,
        )

    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, _custom_antenna_error_response(
            code=CustomAntennaErrorCode.INVALID_ENCODING,
            message="Custom antenna pattern file must be UTF-8 text.",
            status=400,
            filename=filename,
        )
    return (filename, text, raw), None


def _custom_antenna_summary(payload: dict, filename: str) -> dict:
    psi = payload.get("psi_deg") or []
    phi = payload.get("phi_deg") or []
    return {
        "filename": filename,
        "source_format": payload.get("source_format"),
        "num_psi": len(psi),
        "num_phi": len(phi),
        "num_cells": len(psi) * len(phi),
        "frequency_hz": payload.get("frequency_hz"),
        "is_valid": bool(payload.get("validation", {}).get("is_valid")),
    }


def _custom_antenna_viewer_cache_dir() -> Path:
    cache_dir = PROJECTS_DIR / CUSTOM_ANTENNA_VIEWER_CACHE_DIRNAME
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def _custom_antenna_viewer_cache_path(handle: str) -> Path:
    return _custom_antenna_viewer_cache_dir() / f"{handle}.json"


def _cleanup_custom_antenna_viewer_cache() -> None:
    now = time.time()
    while len(CUSTOM_ANTENNA_VIEWER_CACHE) > CUSTOM_ANTENNA_VIEWER_CACHE_MAX_ENTRIES:
        CUSTOM_ANTENNA_VIEWER_CACHE.popitem(last=False)
    for key in list(CUSTOM_ANTENNA_VIEWER_CACHE.keys()):
        if now - float(CUSTOM_ANTENNA_VIEWER_CACHE[key].get("created_at", 0.0)) > CUSTOM_ANTENNA_VIEWER_TTL_S:
            CUSTOM_ANTENNA_VIEWER_CACHE.pop(key, None)

    try:
        files = sorted(
            _custom_antenna_viewer_cache_dir().glob("*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return
    for path in files[CUSTOM_ANTENNA_VIEWER_CACHE_MAX_DISK_ENTRIES:]:
        try:
            path.unlink()
        except OSError:
            pass
    cutoff = now - CUSTOM_ANTENNA_VIEWER_TTL_S
    for path in files:
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass


def _store_custom_antenna_viewer_payload(payload: dict) -> str:
    normalized = normalize_custom_antenna(payload)
    handle = secrets.token_urlsafe(24)
    record = {
        "created_at": time.time(),
        "owner": _current_user_id_or_none(),
        "custom_antenna": normalized,
    }
    CUSTOM_ANTENNA_VIEWER_CACHE[handle] = record
    CUSTOM_ANTENNA_VIEWER_CACHE.move_to_end(handle)
    try:
        with open(_custom_antenna_viewer_cache_path(handle), "w", encoding="utf-8") as fp:
            json.dump(record, fp)
    except OSError:
        APP.logger.warning("Failed to persist custom antenna viewer cache entry", exc_info=True)
    _cleanup_custom_antenna_viewer_cache()
    return handle


def _get_custom_antenna_viewer_payload(handle: str | None) -> dict | None:
    if not handle or not _CUSTOM_ANTENNA_HANDLE_RE.match(str(handle)):
        return None
    record = CUSTOM_ANTENNA_VIEWER_CACHE.get(handle)
    if record is None:
        try:
            with open(_custom_antenna_viewer_cache_path(handle), encoding="utf-8") as fp:
                record = json.load(fp)
        except (OSError, json.JSONDecodeError):
            return None
    if time.time() - float(record.get("created_at", 0.0)) > CUSTOM_ANTENNA_VIEWER_TTL_S:
        CUSTOM_ANTENNA_VIEWER_CACHE.pop(handle, None)
        return None
    # Ownership binding: an unguessable handle is not an access control. A record
    # is readable only by the user who created it. Entries written before this
    # check existed carry no owner and are rejected; they expire within the TTL.
    if record.get("owner") != _current_user_id_or_none():
        return None
    CUSTOM_ANTENNA_VIEWER_CACHE[handle] = record
    CUSTOM_ANTENNA_VIEWER_CACHE.move_to_end(handle)
    return normalize_custom_antenna(record.get("custom_antenna"))


def _resolve_custom_antenna_viewer_params(params) -> dict:
    resolved = dict(params)
    handle = resolved.get("custom_pattern_id")
    payload = _get_custom_antenna_viewer_payload(handle)
    if payload is not None:
        resolved["custom_antenna"] = payload
    resolved.pop("custom_pattern_id", None)
    return resolved


def _slim_loading_query_params(params) -> dict:
    slim = dict(params)
    slim.pop("custom_antenna", None)
    return slim


def _legacy_clutter_enabled(block: dict) -> bool:
    if "clutter_mode" in block:
        value = block["clutter_mode"]
    elif "clutter_enable" in block:
        value = block["clutter_enable"]
    elif "clutter_enabled" in block:
        value = block["clutter_enabled"]
    else:
        return False
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized == CLUTTER_MODE_WORLDCOVER:
        return True
    if normalized in {"true", "1", "yes", "on", "enable", "enabled"}:
        return True
    if normalized in {"false", "0", "no", "off", "disable", "disabled"}:
        return False
    raise ClutterConfigError(f"unsupported old clutter boolean {value!r}")


def _upgrade_legacy_rf_settings_for_read(block: dict | None) -> dict:
    """Upgrade old saved/shared-link RF settings at read boundaries only."""
    if not isinstance(block, dict):
        return {}
    upgraded = dict(block)
    if "rf_schema_version" in upgraded:
        return upgraded
    enabled = _legacy_clutter_enabled(upgraded)
    for field in OLD_CLUTTER_FIELDS:
        upgraded.pop(field, None)
    upgraded["rf_schema_version"] = 1
    upgraded["clutter_mode"] = CLUTTER_MODE_WORLDCOVER if enabled else CLUTTER_MODE_DISABLED
    if upgraded.get("clutter_percentile") in (None, ""):
        upgraded["clutter_percentile"] = 50.0
    elif enabled:
        try:
            percentile = float(upgraded["clutter_percentile"])
        except (TypeError, ValueError):
            pass
        else:
            if math.isfinite(percentile) and percentile >= 100.0:
                upgraded["clutter_percentile"] = CLUTTER_PERCENTILE_INPUT_MAX
    normalize_clutter_rf(upgraded)
    return upgraded


def _current_custom_antenna_dir(user_id: str | None = None) -> Path:
    if user_id:
        return get_project_dir(CURRENT_PROJECT_FOLDER, user_id=user_id)
    try:
        return get_project_dir(CURRENT_PROJECT_FOLDER, user_id=get_user_id())
    except RuntimeError:
        return PROJECTS_DIR / CURRENT_PROJECT_FOLDER


def _load_current_custom_antenna_payload(user_id: str | None = None) -> dict | None:
    """The pattern stored in the user's Current folder, parsed.

    veeresh (2026-11-11): Current holds the uploaded source file
    (custom_antenna.csv/.ffd + custom_antenna_meta.json, written by the upload
    routes), parsed again here with the recorded inputs. The older
    custom_antenna.json format is not read (Issue #149, "Compatibility").
    """
    current_dir = _current_custom_antenna_dir(user_id)
    meta = read_custom_antenna_meta(current_dir)
    if meta is None:
        return None
    payload, _reason = load_custom_antenna_pattern(current_dir, meta)
    return payload


def _custom_antenna_payload_is_valid(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    normalized = normalize_custom_antenna(payload)
    return bool(normalized.get("enabled") and normalized.get("validation", {}).get("is_valid"))


# Why a custom-antenna config has no pattern to restore: no reference, the
# older custom_antenna.json reference, or only an inline rf.custom_antenna.
CUSTOM_ANTENNA_NO_PATTERN_FILE_REASON = "the project does not include a pattern file"


def _normalize_project_custom_antenna_payload(
    config: dict,
    *,
    hydrate: bool = False,
    project_dir: Path | None = None,
    problems: list[str] | None = None,
) -> dict:
    """Normalize rf.custom_antenna; with hydrate=True, resolve it from the
    pattern file the config references in `project_dir`.

    veeresh (2026-11-11): with hydrate=True the pattern comes only from the
    custom_antenna.csv/.ffd file the config references, parsed with the
    config's recorded filename and frequency_hz. Anything else -- the older
    custom_antenna.json reference, no reference, or an inline
    rf.custom_antenna (config.json is untrusted on the import path) -- is not
    restored (Issue #149, "Compatibility"). When hydration leaves no valid
    pattern, the reason is appended to `problems` if the caller passed a list.
    """
    rf = config.setdefault("rf", {})
    if not isinstance(rf, dict):
        rf = {}
        config["rf"] = rf

    antenna_model = str(rf.get("antenna_model") or "gaussian").strip().lower()
    if antenna_model != "custom":
        rf["custom_antenna"] = default_custom_antenna()
        for key in CUSTOM_ANTENNA_META_KEYS:
            rf.pop(key, None)
        return config

    payload = normalize_custom_antenna(rf.get("custom_antenna"))
    if hydrate:
        ref = rf.get("custom_antenna_ref")
        if not is_pattern_ref(ref):
            payload, reason = default_custom_antenna(), CUSTOM_ANTENNA_NO_PATTERN_FILE_REASON
        elif project_dir is None:
            payload, reason = default_custom_antenna(), "no project folder to read the pattern file from"
        else:
            loaded, reason = load_custom_antenna_pattern(project_dir, custom_antenna_meta_from_rf(rf))
            payload = loaded if loaded is not None else default_custom_antenna()
        if reason and problems is not None:
            problems.append(reason)

    rf["custom_antenna"] = payload
    return config


def _is_custom_antenna_config(config: dict) -> bool:
    rf = config.get("rf") if isinstance(config, dict) else None
    return isinstance(rf, dict) and str(rf.get("antenna_model") or "").strip().lower() == "custom"


def _reset_saved_custom_antenna_fields(config: dict) -> dict:
    """Drop the pattern fields a request supplied: on disk rf.custom_antenna is
    always the default (the pattern lives in its file), and the ref/filename/
    frequency keys are only ever set by the server from a stored file."""
    rf = config.setdefault("rf", {})
    if not isinstance(rf, dict):
        rf = {}
        config["rf"] = rf
    rf["custom_antenna"] = default_custom_antenna()
    for key in CUSTOM_ANTENNA_META_KEYS:
        rf.pop(key, None)
    return rf


def _current_custom_antenna_source(user_id: str | None = None) -> tuple[dict | None, dict | None, str]:
    """The pattern stored in Current as a source record (meta + text), its
    parsed payload, or a reason it is not available."""
    current_dir = _current_custom_antenna_dir(user_id)
    meta = read_custom_antenna_meta(current_dir)
    if meta is None:
        return None, None, "no pattern file has been uploaded"
    source, payload, reason = read_custom_antenna_source(current_dir, meta)
    return source, payload, reason or ""


def _project_save_custom_antenna_source(data: dict, run_binding: dict | None, user_id: str | None) -> dict | None:
    """Which stored pattern a Save Project writes, or None.

    Run-bound save: the run's own copy (record["custom_antenna_source"]). A
    run recorded before that copy existed falls back to Current's file only
    if it parses to exactly the payload the run used.

    Configuration-only save (review 156-A, step 1): Current's stored file,
    but only when it parses to the pattern the page shows. Current is one
    folder per account, so another tab or device, a file chosen but not
    uploaded, or a rejected upload can leave it holding a different pattern.
    data["rf"]["custom_antenna"] (the page's pattern) is only compared here,
    never written; the browser must keep sending it.
    """
    if not _is_custom_antenna_config(data):
        return None
    run_inputs = (run_binding or {}).get("inputs")
    try:
        if isinstance(run_inputs, dict):
            source = run_inputs.get("custom_antenna_source")
            if isinstance(source, dict):
                return source
            run_payload = run_inputs.get("custom_antenna")
            if not isinstance(run_payload, dict):
                return None
            run_payload = normalize_custom_antenna(run_payload)
            current_source, current_payload, _ = _current_custom_antenna_source(user_id)
            if current_source is not None and run_payload == current_payload:
                return current_source
            return None
        page_payload = normalize_custom_antenna((data.get("rf") or {}).get("custom_antenna"))
        if not _custom_antenna_payload_is_valid(page_payload):
            return None
        current_source, current_payload, _ = _current_custom_antenna_source(user_id)
        if current_source is not None and current_payload == page_payload:
            return current_source
        return None
    except OSError:
        logging.exception("Could not read the stored custom antenna pattern for save")
        return None


def _existing_project_custom_antenna_source(project_dir: Path) -> tuple[dict | None, dict | None]:
    """(source, payload) of the pattern a saved project already holds, read
    through its own config.json reference, or (None, None).

    Review 156-A, step 2: read before an overwrite removes the folder, so a
    save whose pattern is the project's own keeps it even when Current no
    longer holds it (another tab changed Current).
    """
    try:
        with open(project_dir / "config.json", encoding="utf-8") as fp:
            config = json.load(fp)
    except (OSError, ValueError):
        return None, None
    rf = config.get("rf") if isinstance(config, dict) else None
    if not isinstance(rf, dict) or str(rf.get("antenna_model") or "").strip().lower() != "custom":
        return None, None
    if not is_pattern_ref(rf.get("custom_antenna_ref")):
        return None, None
    try:
        source, payload, _reason = read_custom_antenna_source(project_dir, custom_antenna_meta_from_rf(rf))
    except OSError:
        logging.exception("Could not read the overwritten project's custom antenna pattern")
        return None, None
    return source, payload


def _save_project_custom_antenna_pattern(config: dict, project_dir: Path, source: dict | None) -> str | None:
    """Write a project's custom antenna pattern (replaces the old
    _externalize_project_custom_antenna_payload, which wrote the parsed
    payload as custom_antenna.json).

    veeresh (2026-11-11): `source` is a server-side record -- the run's own
    copy, Current's stored file, or the overwritten project's own file --
    never the pattern the browser sent. Its text is parsed again before it is
    written (write_custom_antenna_source). On success the pattern file is
    written to project_dir and rf gets custom_antenna_ref/_filename/
    _frequency_hz with the default payload; otherwise rf gets no reference
    and the returned warning says why. Non-custom configs just get the
    fields cleared.
    """
    rf = _reset_saved_custom_antenna_fields(config)
    if str(rf.get("antenna_model") or "").strip().lower() != "custom":
        return None
    reason = "no pattern file is available"
    if source is not None:
        meta, reason = write_custom_antenna_source(project_dir, source, write_meta=False)
        if meta is not None:
            rf.update(meta)
            return None
    return (
        f"Warning: the Custom Antenna pattern file was not saved ({reason}). "
        "Upload the pattern CSV or FFD file again, then save the project."
    )


def _restore_custom_antenna_pattern_to_current(data: dict, project_dir: Path, problems: list[str]) -> None:
    """On Open: make Current's stored pattern match the opened project.

    veeresh (2026-11-11): runs, autosave and later saves read the pattern
    from Current, so Open must put the project's pattern file there --
    otherwise an opened-then-rerun/resaved project has no pattern, or worse,
    silently keeps the previously opened project's one. Current's pattern is
    always cleared first; then the project's custom_antenna.csv/.ffd (already
    parsed successfully by _normalize_project_custom_antenna_payload) is
    copied in. A project without such a file (including one that references
    the older custom_antenna.json) is reported as not restored.

    Any reason the pattern could not be restored becomes
    data["custom_antenna_restore_warning"] for the Open message.
    """
    rf = data.get("rf") if isinstance(data.get("rf"), dict) else {}
    is_custom = str(rf.get("antenna_model") or "").strip().lower() == "custom"
    try:
        current_dir = _current_custom_antenna_dir()
        clear_custom_antenna_pattern(current_dir)
        if is_custom and is_pattern_ref(rf.get("custom_antenna_ref")) and not problems:
            _meta, reason = copy_custom_antenna_pattern(project_dir, current_dir, custom_antenna_meta_from_rf(rf))
            if reason:
                problems.append(reason)
    except OSError as exc:
        logging.exception("Failed to restore custom antenna pattern to Current on project load")
        problems.append(f"could not copy the pattern file to the working folder ({exc.strerror or exc})")
    if is_custom and problems:
        data["custom_antenna_restore_warning"] = (
            f"The Custom Antenna pattern could not be loaded ({problems[0]}). "
            "Upload the pattern CSV or FFD file again."
        )


def _hydrate_current_custom_antenna_params(params: dict, *, user_id: str | None = None) -> dict:
    hydrated = dict(params)
    if str(hydrated.get("antenna_model") or "").strip().lower() != "custom":
        return hydrated
    if _custom_antenna_payload_is_valid(hydrated.get("custom_antenna")):
        return hydrated

    direct_payload = _load_current_custom_antenna_payload(user_id)
    if direct_payload is not None:
        hydrated["custom_antenna"] = direct_payload
        return hydrated

    try:
        current_dir = _current_custom_antenna_dir(user_id)
        with open(current_dir / "config.json", encoding="utf-8") as fp:
            config = json.load(fp)
    except (OSError, json.JSONDecodeError):
        return hydrated

    if not isinstance(config, dict):
        return hydrated

    _normalize_project_custom_antenna_payload(config, hydrate=True, project_dir=current_dir)
    payload = config.get("rf", {}).get("custom_antenna")
    if _custom_antenna_payload_is_valid(payload):
        hydrated["custom_antenna"] = payload
    return hydrated


def _sanitize_user_token(value) -> str:
    """Normalize UI token input before storing it in UserSettings.json."""
    token = str(value or "").strip()
    if len(token) > 4096:
        raise ValueError("Token is too long")
    return token


def _decode_base64url_json(segment: str) -> dict:
    padding = "=" * (-len(segment) % 4)
    raw = base64.urlsafe_b64decode((segment + padding).encode("ascii"))
    data = json.loads(raw.decode("utf-8"))
    return data if isinstance(data, dict) else {}


CESIUM_TOKEN_INVALID_MESSAGE = "Invalid Cesium token. Please enter a valid Cesium ion access token."


def _validate_cesium_token_format(token: str) -> str | None:
    parts = token.split(".")
    if len(parts) != 3 or any(not part for part in parts):
        return CESIUM_TOKEN_INVALID_MESSAGE
    try:
        header = _decode_base64url_json(parts[0])
        payload = _decode_base64url_json(parts[1])
    except Exception:
        return CESIUM_TOKEN_INVALID_MESSAGE
    if header.get("typ") != "JWT":
        return CESIUM_TOKEN_INVALID_MESSAGE
    if not payload.get("id") and not payload.get("jti"):
        return CESIUM_TOKEN_INVALID_MESSAGE
    return None


def _validate_n2yo_token_format(token: str) -> str | None:
    parts = token.split("-")
    if len(parts) != 4 or [len(part) for part in parts] != [6, 6, 6, 4]:
        return "N2YO API key should look like XXXXYY-XXXXYY-XXXXYY-XXXX."
    if not all(part.isalnum() and part.upper() == part for part in parts):
        return "N2YO API key should contain only uppercase letters, numbers, and hyphens."
    return None


def _validate_cesium_token_online(token: str) -> str | None:
    try:
        import requests

        response = requests.get(
            "https://api.cesium.com/v1/assets/1/endpoint",
            params={"access_token": token},
            timeout=6,
        )
    except Exception as exc:
        return f"Could not validate Cesium token online: {exc}"

    if response.status_code in {401, 403}:
        return CESIUM_TOKEN_INVALID_MESSAGE
    if response.status_code == 404:
        return CESIUM_TOKEN_INVALID_MESSAGE
    if response.status_code >= 400:
        return CESIUM_TOKEN_INVALID_MESSAGE

    try:
        payload = response.json()
    except ValueError:
        return CESIUM_TOKEN_INVALID_MESSAGE
    if not isinstance(payload, dict) or not payload.get("url"):
        return CESIUM_TOKEN_INVALID_MESSAGE
    return None


def _validate_n2yo_token_online(token: str) -> str | None:
    try:
        import requests

        response = requests.get(
            "https://api.n2yo.com/rest/v1/satellite/above/0/0/0/1/52/",
            params={"apiKey": token},
            timeout=6,
        )
    except Exception as exc:
        return f"Could not validate N2YO API key online: {exc}"

    if response.status_code in {401, 403}:
        return "N2YO rejected this API key."
    if response.status_code >= 400:
        return f"N2YO validation failed with HTTP {response.status_code}."

    try:
        payload = response.json()
    except ValueError:
        return "N2YO validation did not return JSON."

    if isinstance(payload, dict) and payload.get("error"):
        return f"N2YO rejected this API key: {payload.get('error')}"
    if not isinstance(payload, dict) or "info" not in payload:
        return "N2YO validation response did not include expected account/API info."
    return None


def _validate_user_tokens(cesium_token: str, n2yo_token: str) -> dict[str, str]:
    errors: dict[str, str] = {}
    if cesium_token:
        errors["CESIUM_TOKEN"] = _validate_cesium_token_format(cesium_token) or _validate_cesium_token_online(
            cesium_token
        )
        if errors["CESIUM_TOKEN"] is None:
            errors.pop("CESIUM_TOKEN")
    if n2yo_token:
        errors["N2YO_TOKEN"] = _validate_n2yo_token_format(n2yo_token) or _validate_n2yo_token_online(n2yo_token)
        if errors["N2YO_TOKEN"] is None:
            errors.pop("N2YO_TOKEN")
    return errors


def _load_user_settings(user_id: str | None = None) -> dict:
    path = get_user_settings_path(user_id)
    try:
        with path.open(encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError):
        logging.exception("Failed to read user settings: %s", path)
        return {}
    return data if isinstance(data, dict) else {}


def _write_user_settings(settings_data: dict, user_id: str | None = None) -> None:
    path = get_user_settings_path(user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        json.dump(settings_data, fh, indent=2, sort_keys=True)
        fh.write("\n")
    tmp_path.replace(path)


def _refresh_runtime_tokens() -> None:
    """Refresh module-level token caches after per-user settings change."""
    global CESIUM_TOKEN, N2YO_KEY
    CESIUM_TOKEN = get_cesium_token()
    N2YO_KEY = get_n2yo_token()


def _current_cesium_token() -> str:
    """Resolve the Cesium token for the active request/user."""
    return get_cesium_token() or ""


def _current_n2yo_token() -> str:
    """Resolve the N2YO token for the active request/user."""
    return get_n2yo_token() or ""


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


def get_polygon_geojson_path(
    file_stem: str, project_name: str = CURRENT_PROJECT_FOLDER, user_id: str | None = None
) -> Path:
    """Path to a polygon's GeoJSON file: projects/{user_id}/{project_name}/{file_stem}.geojson.

    Polygon-Based Coverage Prediction stores each polygon's geometry as its own
    file rather than inline in config.json (same treatment as coverage_grid.csv,
    replay.json etc.) — see get_project_dir/ensure_project_folder above for the
    established convention this follows.

    veeresh (2026-09-30): `file_stem` is NOT necessarily a polygon id. In the
    live Current/ folder it's the polygon's sanitized/deduped NAME
    (sanitize_polygon_filename_stem, dedupe_polygon_filename_stem — see
    _polygon_geojson_key for looking this up from an id); in an archived
    saved-project folder it's still the id, unchanged (see
    is_safe_polygon_filename_component's docstring for why that one case
    stays id-only). Callers must pass whichever is correct for the folder
    they're targeting — never assume id == filename.
    """
    return get_project_dir(project_name, user_id=user_id) / f"{file_stem}.geojson"


def save_polygon_geojson(
    file_stem: str, geojson: dict, project_name: str = CURRENT_PROJECT_FOLDER, user_id: str | None = None
) -> Path:
    """Write a polygon's GeoJSON to disk, creating the containing folder if needed."""
    path = get_polygon_geojson_path(file_stem, project_name=project_name, user_id=user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(geojson, f)
    return path


def load_polygon_geojson(
    file_stem: str, project_name: str = CURRENT_PROJECT_FOLDER, user_id: str | None = None
) -> dict | None:
    """Read a polygon's GeoJSON back from disk. Returns None if the file is missing/unreadable."""
    path = get_polygon_geojson_path(file_stem, project_name=project_name, user_id=user_id)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def delete_polygon_geojson(
    file_stem: str, project_name: str = CURRENT_PROJECT_FOLDER, user_id: str | None = None
) -> None:
    """Remove a polygon's GeoJSON file, if present. Silent no-op if already gone."""
    path = get_polygon_geojson_path(file_stem, project_name=project_name, user_id=user_id)
    try:
        path.unlink()
    except OSError:
        pass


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

    # target_name = ACTIVE_PROJECT_NAME if ACTIVE_PROJECT_NAME else CURRENT_PROJECT_FOLDER
    # return ensure_project_folder(target_name, user_id=user_id)
    # Always write to the "current" folder for the user, even when a specific project is active, to ensure a consistent location for simulation outputs.
    return ensure_project_folder(CURRENT_PROJECT_FOLDER, user_id=user_id)


def resolve_run_output_dir(run_id: str | None = None, *, create: bool = True) -> Path | None:
    """Return a per-run output folder when a new live-source run_id is present."""
    out_dir = resolve_output_dir()
    if out_dir is None or not run_id:
        return out_dir
    safe_run_id = re.sub(r"[^A-Za-z0-9_-]", "", str(run_id))[:64]
    if not safe_run_id:
        return None
    run_dir = out_dir / "runs" / safe_run_id
    if create:
        run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def _publish_prepared_exports_to_run(run_id: str | None, *csv_names: str) -> None:
    """Copy a prepared export and its sidecar into the run folder the viewer will ask for.

    Preparation writes through resolve_output_dir() (the user's Current folder), while a
    run-scoped download resolves resolve_run_output_dir(run_id, create=False) and
    deliberately refuses to fall back to Current -- that refusal is what keeps one run
    from serving another's output. Without this publish step the two never meet and a
    just-prepared run's own CSV and manifest both 404 (PH4-03). Publishing is the right
    side to fix: restoring a Current fallback in the download would reopen the leak.
    """
    output_dir = resolve_output_dir()
    run_output_dir = resolve_run_output_dir(run_id)
    if output_dir is None or run_output_dir is None:
        return
    if run_output_dir == output_dir:
        # resolve_run_output_dir() falls back to the output directory itself when the
        # run id is empty. Publishing would then mean copying a file onto itself, and
        # the clear-then-write below would remove the user's own sidecar first. No
        # current caller can arrive without an id; this keeps the next one safe.
        logging.warning("Skipping run output publish: no run id for %s", ", ".join(csv_names))
        return
    for csv_name in csv_names:
        src_csv = output_dir / csv_name
        if not src_csv.is_file():
            continue
        src_manifest = export_manifest_path(src_csv)
        try:
            # Clear the destination sidecar first. If anything below fails, the run
            # folder is left with a CSV and no manifest -- unidentified, which is the
            # safe end -- rather than a CSV beside the previous run's manifest.
            write_export_manifest(run_output_dir / src_csv.name, None)
            write_run_window(run_output_dir / src_csv.name, None)
            shutil.copy2(src_csv, run_output_dir / src_csv.name)
            if src_manifest.is_file():
                # Re-emit rather than copy, so the destination is written through the
                # same tmp-then-replace path as every other sidecar and a partial write
                # cannot leave a truncated manifest to be believed.
                with src_manifest.open(encoding="utf-8") as handle:
                    payload = json.load(handle)
                if not isinstance(payload, dict):
                    # Valid JSON, but not a manifest. Leave the CSV unidentified rather
                    # than failing the preparation that produced it.
                    raise ValueError(f"{src_manifest.name} is not a manifest object")
                write_export_manifest(run_output_dir / src_csv.name, payload.get("clutter"))
            _publish_run_window(src_csv, run_output_dir / src_csv.name, run_id)
        except (OSError, ValueError, TypeError, AttributeError, json.JSONDecodeError) as exc:
            logging.warning("Could not publish %s into run %s: %s", csv_name, run_id, exc)


def _publish_run_window(src_csv: Path, dst_csv: Path, run_id: str) -> None:
    """Carry a CSV's run-window sidecar into the run folder with it (KD-ORB-2).

    The caller has already cleared the destination, beside the manifest and
    before the CSV copy, so a failure anywhere leaves the run on the data span
    rather than beside an older window. Re-emitted only when the window was
    written for this run: Current is shared by a user's concurrent
    preparations, and a window from another one must not be believed here.
    """
    src_window = run_window_path(src_csv)
    if not src_window.is_file():
        return
    with src_window.open(encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict) or str(payload.get("run_id") or "") != str(run_id):
        return
    payload.pop("schema_version", None)
    write_run_window(dst_csv, payload)


def _to_utc(value: _dt.datetime) -> _dt.datetime:
    """A naive datetime is UTC; an aware one is converted, never relabelled."""
    if value.tzinfo is None:
        return value.replace(tzinfo=_dt.timezone.utc)
    return value.astimezone(_dt.timezone.utc)


def _point_run_window(
    *,
    run_id: str | None,
    const_mode: str,
    start: _dt.datetime,
    end: _dt.datetime | None,
    duration_h: float,
    step_s: float,
    min_el_deg: float,
    ground: tuple[float, float],
    config: dict,
    binding: dict | None,
) -> dict:
    """Build the run-window sidecar for a point CSV.

    ``start``/``end`` are the window the server asked the engine to sample,
    not the CSV's visible rows. ``config`` is the server-resolved subset in
    the shape access_report._extract_metadata_from_config reads, so the
    report header and Time Series PFD limits never need LastRunConfig.json.
    ``binding`` ties the window to this exact file; without one (no visible
    row yet) the report cannot use the window, but a live run's seed still
    can, and gets its binding when it stops.
    """
    return {
        "run_id": str(run_id or ""),
        "const_mode": const_mode,
        "start_iso": _dt_to_z(start),
        "end_iso": _dt_to_z(end),
        "duration_h": float(duration_h),
        "step_s": float(step_s),
        "min_el_deg": float(min_el_deg),
        "ground": {"lat": float(ground[0]), "lon": float(ground[1])},
        "csv": binding,
        "config": _jsonable(config),
    }


def _live_point_run_window_config(us: UserState, category_id, max_sats) -> dict:
    """Config block of a live point run's window, from the session's own state."""
    ground = us.point_analysis_ground or (None, None)
    rf_params = us.point_analysis_rf_params or {}
    return {
        "constellation": {
            "mode": "live",
            "live": {
                "constellation": category_id,
                "max_sats": max_sats,
                "polling_interval_s": us.cached_polling_interval,
            },
        },
        "analysis": {
            "point": {
                "lat": ground[0],
                "lon": ground[1],
                "min_el": rf_params.get("min_el_deg"),
                "recording_duration_h": (us.point_analysis_session_duration or 0.0) / 3600.0,
            }
        },
        "rf": _point_run_window_rf(rf_params),
    }


def _mark_point_csv_repair_needed(us: UserState, run_id: str | None) -> None:
    """Let the run's next restore re-run the Point CSV repair (after a CSV write
    failed, SQLite can hold rows the CSV is missing)."""
    if not run_id:
        return
    with us.run_registry_lock:
        execution = us.run_registry.get(run_id)
    if execution is not None:
        execution.point_projection_repaired = False


def _close_live_point_run_window(us: UserState, run_id: str | None) -> None:
    """Give a stopped live point run its end, so its report counts edge gaps.

    The end is the last *poll* -- not the last visible row, which would make
    the window the data span and hide a trailing gap. Written into the run
    folder view_poll appends to, from the window seed stored with this run's
    record, and only once: a window that already has an end is never
    replaced (a second stop from another tab must not shorten it).
    """
    seed = us.point_analysis_run_window
    if not run_id or not isinstance(seed, dict) or not us.live_point_analysis_timesteps:
        return
    if str(seed.get("run_id") or "") != str(run_id):
        return
    run_dir = resolve_run_output_dir(run_id, create=False)
    if run_dir is None or not run_dir.is_dir():
        return
    csv_path = run_dir / "point_analysis.csv"
    if not csv_path.is_file():
        return
    existing = run_window_path(csv_path)
    if existing.is_file():
        try:
            with existing.open(encoding="utf-8") as handle:
                current = json.load(handle)
            if isinstance(current, dict) and current.get("end_iso"):
                return
        except (OSError, ValueError):
            pass
    end = _parse_run_dt(us.live_point_analysis_timesteps[-1].get("time_iso"))
    if end is None:
        return
    from access_report import compute_csv_binding_for_path

    # Read from disk: a live CSV is appended poll by poll. Stop and view_poll
    # share _serialize_point_live_state, so no append lands mid-read; if one
    # ever did, the binding would not match and the report would only fall
    # back to the data span.
    binding = compute_csv_binding_for_path(csv_path)
    if binding is None:
        return
    try:
        write_run_window(csv_path, {**seed, "end_iso": _dt_to_z(end), "csv": binding})
    except OSError as exc:
        logging.warning("Could not close the run window for %s: %s", run_id, exc)


def _display_number(value):
    """550.0 -> 550, so the report header reads as the form did."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    return int(number) if number.is_integer() else number


def _point_run_window_rf(rf_params: dict) -> dict:
    """The RF fields the report header and Time Series PFD panel read."""
    freq_hz = rf_params.get("freq_hz") or rf_params.get("frequency_hz")
    return {
        "frequency_ghz": (float(freq_hz) / 1e9) if freq_hz else None,
        "eirp_dbw": rf_params.get("eirp_dbw"),
        "rx_gain_dbi": rf_params.get("rx_gain_dbi"),
        "pfd_limit_band": rf_params.get("pfd_limit_band"),
        "pfd_l0_dbw_m2": rf_params.get("pfd_l0_dbw_m2"),
        "pfd_l25_dbw_m2": rf_params.get("pfd_l25_dbw_m2"),
    }


def _copy_point_analysis_csv_to_run(run_id: str | None, *, seed: bool) -> None:
    """Seed a prepared run from the point CSV it just produced."""
    if not seed:
        return
    _publish_prepared_exports_to_run(run_id, "point_analysis.csv")


def _run_output_keep_set(us: UserState) -> set[str]:
    """Return run ids whose output folders are still in active use."""
    with us.progress.point_preparations_lock:
        in_flight = set(us.progress.point_preparations_by_run)
    return set(us.progress.prepared_view_data_by_run) | set(us.point_live_sessions_by_run) | in_flight


# The bounds every live mode clamps its poll cadence and recording duration to:
# point in view(), coverage in globe(), footprint in footprint(), and the live-run
# restore path. Named here so the run-output grace below can be derived from the
# ceiling rather than restated next to it.
LIVE_POLL_INTERVAL_DEFAULT_S = 5
LIVE_POLL_INTERVAL_MIN_S = 5
LIVE_POLL_INTERVAL_MAX_S = 60
LIVE_RECORDING_DURATION_DEFAULT_H = 0.5
LIVE_RECORDING_DURATION_MIN_H = 0.1
LIVE_RECORDING_DURATION_MAX_H = 2.0

# A live poll writes one timestep per interval, so a folder idle for many times
# the longest interval any live mode can be configured with has no poll still
# appending to it. Derived rather than written out, so raising the cadence ceiling
# cannot leave this behind: that pairing is the whole basis of PH3-50's guard.
RUN_OUTPUT_IDLE_GRACE_SECONDS = 60 * LIVE_POLL_INTERVAL_MAX_S


def _clamp_restored_session_duration(raw: object) -> float:
    """Seconds a restored live recording may still run for.

    A record minted before the duration bounds existed can carry a multi-hour
    session -- footprint read live_recording_duration_h straight from the query
    string -- and that window is what bounds the residual exposure
    _run_output_is_active() appeals to. Zero means "no session", so it is kept.
    """
    try:
        seconds = float(raw or 0.0)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not seconds > 0.0:  # also rejects NaN, which min() would pass through
        return 0.0
    return min(seconds, LIVE_RECORDING_DURATION_MAX_H * 3600.0)


def _run_output_last_write(run_dir: Path) -> float | None:
    """Newest mtime in a run folder, or None when it cannot be read.

    The directory's own mtime is part of the max deliberately, so that a folder
    resolve_run_output_dir(create=True) has just made but nothing has appended to
    yet still counts as recent. It also covers a folder whose only file was seeded
    by _copy_point_analysis_csv_to_run()'s copy2(), which propagates the source
    CSV's older mtime.
    """
    try:
        newest = run_dir.stat().st_mtime
        for entry in run_dir.iterdir():
            try:
                newest = max(newest, entry.stat().st_mtime)
            except OSError:
                continue
    except OSError:
        return None
    return newest


def _run_output_is_active(run_dir: Path, now: float) -> bool:
    """Whether a run folder was written to recently enough to still be in use.

    _run_output_keep_set() only knows the point-analysis dictionaries, but live
    coverage (poll()) and live footprint (footprint_poll()) append a timestep at
    a time into runs/<run_id>/ as well and register in none of them. Write
    recency covers all three modes without a registry, and it reads the folder
    itself rather than an id, so it is also unaffected by the sanitising
    resolve_run_output_dir() applies to folder names.

    Deliberately not a live_source_store lookup: retrieve_run() slides the run
    TTL, so probing from the prune would renew the record of a run that has
    stopped and keep its folder until the 24 h hard cap -- and nothing else
    removes these folders (clear_current() skips directories).

    An unreadable folder counts as active: losing rows from a recording in
    progress is worse than leaving a directory until the next eviction. A future
    mtime -- a corrected clock, a restored snapshot -- keeps the folder for the
    same reason, and does so for as long as the clock trails it. Clamping the age
    at zero would not change that; treating an implausible timestamp as stale
    would put an in-progress recording at risk to reclaim one directory.

    Note the clamps bound the interval a live poll is *scheduled* at, which is
    not quite the same as the folder being written to. A viewer whose device
    sleeps, or a run whose propagation keeps returning nothing (poll() returns
    before the append when the satellite list is empty), can leave a live run's
    folder idle for longer than the grace. The exposure is a pruned prefix on
    resume, it needs an eviction inside that same window, and it is bounded by
    the 2 h duration clamp -- strictly better than the unconditional loss this
    replaces.
    """
    newest = _run_output_last_write(run_dir)
    if newest is None:
        return True
    return (now - newest) < RUN_OUTPUT_IDLE_GRACE_SECONDS


def _prune_run_output_dirs(us: UserState, output_dir: Path | None = None) -> None:
    """Best-effort removal of inactive per-run output folders.

    A live session may outlast its prepared-view cache entry, so its folder is
    retained independently of the prepared-view LRU -- for point analysis via
    _run_output_keep_set(), and for every live analysis mode via
    _run_output_is_active().
    """
    output_dir = output_dir or resolve_output_dir()
    if output_dir is None:
        return
    runs_dir = output_dir / "runs"
    if not runs_dir.is_dir():
        return

    keep = _run_output_keep_set(us)
    now = time.time()
    for run_dir in runs_dir.iterdir():
        if not run_dir.is_dir() or run_dir.name in keep:
            continue
        if _run_output_is_active(run_dir, now):
            continue
        try:
            shutil.rmtree(run_dir)
        except OSError as exc:
            logging.warning("Could not prune inactive run output %s: %s", run_dir, exc)


def _capture_point_live_session(us: UserState, run_id: str) -> None:
    us.point_live_sessions_by_run.pop(run_id, None)
    us.point_live_sessions_by_run[run_id] = {
        "constellation_sats": [dict(sat) for sat in us.constellation_sats],
        "constellation_epoch": us.constellation_epoch,
        "using_saved_epoch": us.using_saved_epoch,
        "sim_start_time": us.sim_start_time,
        "cached_rf_params": copy.deepcopy(us.cached_rf_params),
        "session_tles": copy.deepcopy(us.session_tles),
        "point_analysis_session_active": us.point_analysis_session_active,
        "point_analysis_session_start": us.point_analysis_session_start,
        "point_analysis_session_duration": us.point_analysis_session_duration,
        "point_analysis_ground": us.point_analysis_ground,
        "point_analysis_rf_params": copy.deepcopy(us.point_analysis_rf_params),
        "live_point_analysis_timesteps": copy.deepcopy(us.live_point_analysis_timesteps),
        "precomputed_point_analysis_timesteps": copy.deepcopy(us.precomputed_point_analysis_timesteps),
        "point_analysis_run_window": copy.deepcopy(us.point_analysis_run_window),
        # Earth-fixed run-local continuity: handover context, accepted instant,
        # semantic hash and the CSV projection belong to THIS run only.
        "live_point_analysis_csv_rows": copy.deepcopy(us.live_point_analysis_csv_rows),
        "live_point_analysis_projection_keys": set(us.live_point_analysis_projection_keys),
        "point_handover_state": copy.deepcopy(us.point_handover_state),
        "last_point_analysis_instant_ms": us.last_point_analysis_instant_ms,
        "last_point_analysis_semantic_hash": us.last_point_analysis_semantic_hash,
        "cached_polling_interval": us.cached_polling_interval,
    }
    while len(us.point_live_sessions_by_run) > 5:
        us.point_live_sessions_by_run.pop(next(iter(us.point_live_sessions_by_run)))


def _restore_point_live_session(us: UserState, run_id: str) -> bool:
    snapshot = us.point_live_sessions_by_run.pop(run_id, None)
    if snapshot is None:
        return False
    us.point_live_sessions_by_run[run_id] = snapshot
    us.constellation_sats = [dict(sat) for sat in snapshot["constellation_sats"]]
    us.constellation_epoch = snapshot["constellation_epoch"]
    us.using_saved_epoch = snapshot["using_saved_epoch"]
    us.sim_start_time = snapshot["sim_start_time"]
    us.cached_rf_params = copy.deepcopy(snapshot["cached_rf_params"])
    us.session_tles = copy.deepcopy(snapshot["session_tles"])
    us.point_analysis_session_active = snapshot["point_analysis_session_active"]
    us.point_analysis_session_start = snapshot["point_analysis_session_start"]
    us.point_analysis_session_duration = snapshot["point_analysis_session_duration"]
    us.point_analysis_ground = snapshot["point_analysis_ground"]
    us.point_analysis_rf_params = copy.deepcopy(snapshot["point_analysis_rf_params"])
    us.live_point_analysis_timesteps = copy.deepcopy(snapshot["live_point_analysis_timesteps"])
    us.precomputed_point_analysis_timesteps = copy.deepcopy(snapshot.get("precomputed_point_analysis_timesteps", []))
    us.point_analysis_run_window = copy.deepcopy(snapshot.get("point_analysis_run_window"))
    us.live_point_analysis_csv_rows = copy.deepcopy(snapshot.get("live_point_analysis_csv_rows", []))
    us.live_point_analysis_projection_keys = set(snapshot.get("live_point_analysis_projection_keys", set()))
    us.point_handover_state = copy.deepcopy(snapshot.get("point_handover_state", {}))
    us.last_point_analysis_instant_ms = snapshot.get("last_point_analysis_instant_ms")
    us.last_point_analysis_semantic_hash = snapshot.get("last_point_analysis_semantic_hash")
    us.cached_polling_interval = snapshot.get("cached_polling_interval", us.cached_polling_interval)
    return True


def _remove_stale_last_run_config_from_current() -> None:
    """Remove LastRunConfig.json from the user's Current folder.

    Simulation outputs use live form params; a stale snapshot in Current can
    confuse debugging and may be locked by Excel on Windows.
    """
    try:
        out_dir = resolve_output_dir()
        if out_dir is None:
            return
        stale = out_dir / "LastRunConfig.json"
        if stale.exists():
            stale.unlink()
    except OSError as exc:
        logging.warning("Could not remove stale LastRunConfig.json from Current: %s", exc)


def _polygon_geojson_display_names_from_config(config: dict) -> dict[str, str]:
    """Map each polygon's actual archived filename ("{id}.geojson") to a
    human-readable display filename ("{sanitized name}.geojson"), from an
    already-parsed project config dict.

    veeresh (2026-09-30): used ONLY for what's shown/served to the user --
    the Project Manager's download list, ZIP arcnames, single-file download
    names -- and (inverted) for matching an uploaded project zip's geometry
    files back to the polygon they belong to on /import_project. Never for
    the actual on-disk path: the archived project folder stays id-based
    ("{id}.geojson", see is_safe_polygon_filename_component's docstring for
    why); this just presents/recognizes a friendlier name at the boundary,
    the same way Current/'s live filename already does.
    """
    polygons = config.get("analysis", {}).get("coverage", {}).get("polygons", [])
    if not isinstance(polygons, list):
        return {}
    display_names: dict[str, str] = {}
    used_stems: list[str] = []
    for poly in polygons:
        if not isinstance(poly, dict):
            continue
        geojson_file = poly.get("geojson_file")
        if not isinstance(geojson_file, str):
            continue
        stem = dedupe_polygon_filename_stem(sanitize_polygon_filename_stem(poly.get("name") or "Polygon"), used_stems)
        used_stems.append(stem)
        display_names[geojson_file] = f"{stem}.geojson"
    return display_names


def _project_polygon_geojson_display_names(project_dir: Path) -> dict[str, str]:
    """Same as _polygon_geojson_display_names_from_config, reading the config
    from a saved project's own config.json on disk."""
    try:
        with open(project_dir / "config.json", encoding="utf-8") as fp:
            config = json.load(fp)
    except (OSError, json.JSONDecodeError):
        return {}
    return _polygon_geojson_display_names_from_config(config)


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
    try:
        requested.relative_to(folder.resolve())
    except ValueError:
        return "Forbidden", 403
    if not requested.exists():
        return "Not found", 404
    # send_from_directory expects the directory and filename relative to it.
    # Use as_attachment=True so JSON and other files download instead of
    # opening inline in a new tab. download_name presents a polygon .geojson
    # under its human-readable name (see _project_polygon_geojson_display_
    # names) without touching the actual id-based on-disk path.
    display_names = _project_polygon_geojson_display_names(folder)
    return send_from_directory(
        str(folder), filename, as_attachment=True, download_name=display_names.get(filename, filename)
    )


def _project_config_custom_antenna_ref(config_path: Path) -> str | None:
    """The pattern file a saved config.json references (one of the two fixed
    names), or None for a non-custom or unreadable config."""
    try:
        with open(config_path, encoding="utf-8") as fp:
            config = json.load(fp)
    except (OSError, ValueError):
        return None
    rf = config.get("rf") if isinstance(config, dict) else None
    if not isinstance(rf, dict) or str(rf.get("antenna_model") or "").strip().lower() != "custom":
        return None
    ref = rf.get("custom_antenna_ref")
    return ref if is_pattern_ref(ref) else None


@APP.route("/user_files/<project_name>/download_zip", methods=["POST"])
@login_required
def user_files_zip(project_name: str):
    """Download selected top-level project files as a zip archive."""
    try:
        user_id = get_user_id()
    except RuntimeError:
        return jsonify({"error": "Unauthenticated"}), 401

    data = request.get_json(silent=True) or {}
    filenames = data.get("filenames")
    if not isinstance(filenames, list):
        return jsonify({"error": "filenames must be a list"}), 400

    folder = get_project_dir(project_name, user_id)
    folder_resolved = folder.resolve()
    selected_files: list[tuple[Path, str]] = []
    seen: set[str] = set()

    def _contained_project_file(filename: str) -> Path | None:
        """Resolve one project member, or None when it is not a file inside the project.

        Every member goes through this -- the names the client ticked and the sidecars
        paired with them alike. Path.is_file() and ZipFile.write() both follow symbolic
        links, so a member that resolves outside the project would otherwise be read
        through and archived under an in-project name.
        """
        if not filename or filename in PROJECT_DOWNLOAD_BLACKLIST:
            return None
        if Path(filename).name != filename:
            return None
        candidate = (folder / filename).resolve()
        try:
            candidate.relative_to(folder_resolved)
        except ValueError:
            return None
        return candidate if candidate.is_file() else None

    for raw_name in filenames:
        if not isinstance(raw_name, str):
            continue
        filename = raw_name.strip()
        if not filename or filename in seen:
            continue
        seen.add(filename)

        requested = _contained_project_file(filename)
        if requested is not None:
            selected_files.append((requested, filename))

    # A CSV's clutter sidecar travels with it. The dedicated download routes pair them
    # via ?download=manifest; here the client sends a list of ticked names, and a user
    # who ticks only the CSV would otherwise receive the indistinguishable export the
    # sidecar exists to prevent (PH4-01). Pairing server-side keeps every client honest
    # and stays additive -- nothing is removed and no CSV-only caller changes. The paired
    # name is validated exactly as a ticked one is, so pairing cannot admit a member that
    # an explicit request would refuse.
    for csv_path, _selected_name in list(selected_files):
        if csv_path.suffix.lower() != ".csv":
            continue
        # The run-window sidecar (KD-ORB-2) pairs the same way, so a downloaded
        # project reproduces the Access Report it was saved with.
        for sidecar_name in (export_manifest_path(csv_path).name, run_window_path(csv_path).name):
            if sidecar_name in seen:
                continue
            seen.add(sidecar_name)
            sidecar_path = _contained_project_file(sidecar_name)
            if sidecar_path is not None:
                selected_files.append((sidecar_path, sidecar_name))

    # veeresh (2026-11-13), review 156-I / Issue #149 item 5: config.json
    # travels with the Custom Antenna pattern file its rf.custom_antenna_ref
    # names, so a ZIP of config.json alone imports with its pattern. Only the
    # two fixed names qualify, validated like a ticked member.
    config_entry = next((path for path, name in selected_files if name == "config.json"), None)
    if config_entry is not None:
        pattern_name = _project_config_custom_antenna_ref(config_entry)
        if pattern_name is not None and pattern_name not in seen:
            seen.add(pattern_name)
            pattern_path = _contained_project_file(pattern_name)
            if pattern_path is not None:
                selected_files.append((pattern_path, pattern_name))

    if not selected_files:
        return jsonify({"error": "No downloadable files selected"}), 400

    display_names = _project_polygon_geojson_display_names(folder)
    zip_buffer = BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for file_path, archive_name in selected_files:
            archive.write(file_path, arcname=display_names.get(archive_name, archive_name))

    zip_buffer.seek(0)
    zip_name = f"{sanitize_project_name(project_name) or 'project'}_files.zip"
    return send_file(
        zip_buffer,
        mimetype="application/zip",
        as_attachment=True,
        download_name=zip_name,
    )


# Country boundaries directory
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
    REPO_ROOT.parent / "astra-data" / "data" / "boundaries",
)
BOUNDARIES_DIR.mkdir(parents=True, exist_ok=True)

# Country presets for coverage analysis
# Country presets - center coordinates and step size only
# Grid extent is auto-calculated from boundary GeoJSON bbox
COUNTRY_PRESETS = {
    "japan": {"lat": 36.2, "lon": 138.2, "step_km": 25},
    "india": {"lat": 20.5937, "lon": 78.9629, "step_km": 25},
    "usa": {"lat": 39.8283, "lon": -98.5795, "step_km": 50},
    "chile": {"lat": -35.6751, "lon": -71.5430, "step_km": 25},
    "indonesia": {"lat": -0.7893, "lon": 113.9213, "step_km": 25},
    "philippines": {"lat": 12.8797, "lon": 121.7740, "step_km": 25},
    "brazil": {"lat": -14.2350, "lon": -51.9253, "step_km": 50},
}

COUNTRY_DISPLAY_NAMES = {
    "japan": "Japan",
    "india": "India",
    "usa": "USA",
    "chile": "Chile",
    "indonesia": "Indonesia",
    "philippines": "Philippines",
    "brazil": "Brazil",
}


def _city_preset_label(city_preset: str | None) -> str:
    if not city_preset:
        return ""
    preset = CITY_PRESETS.get(city_preset)
    if preset:
        return f"{preset['group_label']} - {preset['name']}"
    parts = [p for p in str(city_preset).replace("\\", "/").split("/") if p]
    if len(parts) == 2:
        group, city = parts
        return f"{group.replace('_', ' ').title()} - {city.replace('_', ' ').replace(' city', '').title()}"
    return str(city_preset)


# =============================================================================
# Parameter Parsing Helpers (imported from param_parsing.py)
# =============================================================================
from astra_shared.param_parsing import _get_float, _get_float_pair, _get_int, _get_str, _parse_eirp, parse_rf_params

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
    user_id: str | None = None,
) -> list[dict]:
    """Store Walker constellation params for coverage mode — positions fetched from CONST engine per timestep."""
    us = get_user_state(user_id)

    resolved_epoch = epoch or _dt.datetime.now(_dt.timezone.utc)
    us.constellation_epoch = _to_utc(resolved_epoch)
    us.constellation_params = {
        "planes": planes,
        "sats_per_plane": sats_per_plane,
        "alt_km": alt_km,
        "inc_deg": inc_deg,
        "raan_spacing_deg": raan_spacing_deg,
        "phase_offset_deg": phase_offset_deg,
        "pattern": constellation_pattern,
        "epoch_iso": resolved_epoch.isoformat(),
    }
    us.constellation_sats = []  # No Satrec objects — CONST engine handles propagation
    n = planes * sats_per_plane
    us.progress.add_message(f"Walker constellation: {planes} planes × {sats_per_plane} sats = {n} total")
    return []


def _preloaded_session_tles(tles: list[dict], origin: dict | None) -> dict | None:
    """The session_tles of a run that starts from TLEs it was handed (a saved
    project's TLEs or a validated live-source payload) rather than fetched:
    exactly those TLEs, with the metadata of where they came from (R7-01).
    Without an origin the run cannot say what the TLEs are, so it has none."""
    if not isinstance(origin, dict):
        return None
    satellites = copy.deepcopy([tle for tle in tles if isinstance(tle, dict)])
    if not satellites:
        return None
    session_tles = {key: copy.deepcopy(value) for key, value in origin.items() if value is not None}
    session_tles["satellites"] = satellites
    return session_tles


def _saved_project_tles_origin(saved_project_tles: dict | None) -> dict | None:
    """Where a saved project's TLEs came from, as the run's session_tles record it."""
    if not isinstance(saved_project_tles, dict):
        return None
    tle_source = saved_project_tles.get("tle_source")
    return {
        "captured_at": saved_project_tles.get("captured_at"),
        "provider": tle_source,
        "source": "category",
        "tle_source": tle_source,
        "category_id": saved_project_tles.get("category_id"),
    }


def _live_payload_tles_origin(payload: dict | None, live_source: str) -> dict | None:
    """Where a validated live-source payload's TLEs came from (the same shape a
    persisted record's own TLEs are read back with, _record_session_tles)."""
    if not isinstance(payload, dict):
        return None
    return {
        "provider": payload.get("provider"),
        "source": live_source,
        "tle_source": live_source,
    }


def _live_tle_load_error(live_source: str, validated_tle_count: int, constellation_name: str, category_id: int) -> str:
    """Return the actionable error for an empty live-TLE constellation."""
    if not HAS_SGP4:
        return "SGP4 is not installed on the server."
    if live_source in {"tle_list", "ids_names"} or validated_tle_count:
        return f"None of the {validated_tle_count} validated TLE records could be propagated."
    return (
        f"No satellites loaded for {constellation_name} (category {category_id}). "
        "TLE fetch may have failed; check constellation engine logs."
    )


def build_live_coverage_constellation(
    category_id: int,
    max_sats: int,
    tle_source: str = "celestrak",
    preloaded_tles: list[dict] | None = None,
    saved_epoch: _dt.datetime | None = None,
    user_id: str | None = None,
    preloaded_origin: dict | None = None,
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
        preloaded_origin: Where preloaded_tles came from; recorded with them as
                    this run's session_tles.

    Returns:
        List of satellite dicts with Satrec objects
    """
    us = get_user_state(user_id)
    # This run's TLEs are exactly the ones this build uses, set below once they
    # are known. Never keep a copy an earlier run left in the state (R7-01): a
    # build that fails or is handed TLEs of unknown origin has none.
    us.session_tles = None

    if not HAS_SGP4:
        us.progress.add_message("SGP4 module not available")
        return []

    # Track whether we're using fresh TLEs (for session storage)
    using_fresh_tles = False

    # Use preloaded TLEs if provided (from saved project)
    if preloaded_tles:
        us.progress.add_message(f"Using {len(preloaded_tles)} saved TLEs from project file...")
        tles = list(preloaded_tles)
        us.saved_project_tles = None
    else:
        using_fresh_tles = True
        us.progress.add_message(f"Fetching TLEs from constellation engine (category {category_id}, max {max_sats})...")
        tles = _constellation_fetch_tles_http(category_id, max_sats, tle_source)
        if tles is None:
            if not is_constellation_available():
                us.progress.add_message(
                    f"ERROR: Constellation engine not reachable at {CONSTELLATION_ENGINE_URL}. Ensure it is running."
                )
            else:
                us.progress.add_message(
                    f"ERROR: TLE fetch failed for category {category_id} via {tle_source}. "
                    "CelesTrak/provider may be temporarily unavailable"
                )
            return []

    if not tles:
        us.progress.add_message(f"No TLEs found for category {category_id}")
        return []

    # Store fresh TLEs for frontend to capture and save with project
    if using_fresh_tles:
        us.session_tles = {
            "captured_at": _dt.datetime.now(_dt.timezone.utc).isoformat().replace("+00:00", "Z"),
            "provider": tle_source,
            "source": "category",
            "tle_source": tle_source,
            "category_id": category_id,
            "satellites": tles[:max_sats],  # Store only the TLEs we're using
        }
        us.progress.add_message(f"Stored {len(us.session_tles['satellites'])} TLEs for project reproducibility")
    else:
        us.session_tles = _preloaded_session_tles(tles, preloaded_origin)

    us.progress.add_message(
        f"{'Using' if preloaded_tles else 'Fetched'} {len(tles)} TLEs, building satellite objects..."
    )

    # Set epoch: use saved_epoch for reproducibility, otherwise current time
    if saved_epoch:
        epoch = saved_epoch
        us.using_saved_epoch = True
        us.progress.add_message(f"Using saved epoch for reproducibility: {epoch.isoformat()}")
    else:
        epoch = _dt.datetime.now(_dt.timezone.utc)
        us.using_saved_epoch = False
    us.constellation_epoch = _to_utc(epoch)

    # Build Satrec objects
    satellites = []
    skipped_records = 0
    first_skipped_norad_id = None
    first_skip_reason = None
    for tle_info in tles:
        norad_id = tle_info["norad_id"]
        satname = tle_info["satname"]
        line1 = tle_info["line1"]
        line2 = tle_info["line2"]

        try:
            satrec = Satrec.twoline2rv(line1, line2, WGS72)
        except Exception as exc:
            skip_reason = (str(exc).strip().splitlines() or [exc.__class__.__name__])[0]
        else:
            error_code = getattr(satrec, "error", 0)
            skip_reason = SGP4_ERRORS.get(error_code, f"SGP4 error {error_code}") if error_code else None

        if skip_reason is not None:
            skipped_records += 1
            if first_skipped_norad_id is None:
                first_skipped_norad_id = norad_id
                first_skip_reason = skip_reason
            continue

        canonical_id = canonical_coverage_sat_id(
            {"norad_id": norad_id, "name": satname}, source="tle", order_index=len(satellites)
        )
        satellites.append(
            {
                "id": canonical_id,
                "canonical_sat_id": canonical_id,
                "name": satname,
                "satnum": norad_id,
                "satrec": satrec,
                "base_raan_deg": 0.0,  # Not used for live satellites
            }
        )

    if skipped_records:
        record_word = "record" if skipped_records == 1 else "records"
        skip_message = (
            f"{skipped_records} {record_word} skipped during TLE propagation "
            f"(first NORAD ID: {first_skipped_norad_id}; reason: {first_skip_reason})."
        )
        us.progress.add_message(skip_message)
        APP.logger.warning(skip_message)

    us.constellation_sats = satellites
    us.constellation_params = None
    us.progress.add_message(f"Built {len(satellites)} satellite objects for coverage")
    return satellites


def build_geo_coverage_constellation(
    satellites: list[dict],
    epoch: _dt.datetime | None = None,
    user_id: str | None = None,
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
    us = get_user_state(user_id)

    validation_errors = validate_geo_satellite_definitions(satellites)
    if validation_errors:
        us.progress.error = validation_errors[0]
        for msg in validation_errors:
            us.progress.add_message(msg)
        return []

    if not satellites:
        us.progress.add_message("No GEO satellites defined")
        return []

    if epoch is None:
        epoch = _dt.datetime.now(_dt.timezone.utc)
    us.constellation_epoch = _to_utc(epoch)

    # Store params — positions fetched per-poll from constellation engine
    us.constellation_params = {
        "mode": "geo",
        "satellites": satellites,
        "epoch_iso": epoch.isoformat(),
    }

    static_sats = []
    for i, sat_def in enumerate(satellites):
        try:
            sat_lon = float(sat_def.get("lon", 0.0))
            sat_inc = float(sat_def.get("inc", 0.0))
        except (TypeError, ValueError):
            continue
        sat_name = sat_def.get("name", f"GEO-{i + 1}")
        canonical_id = canonical_coverage_sat_id(sat_def, source="geo", slot_index=i, order_index=i)
        static_sats.append(
            {
                "id": canonical_id,
                "canonical_sat_id": canonical_id,
                "name": sat_name,
                "lat": 0.0,
                "lon": sat_lon,
                "alt_km": GEO_ALTITUDE_KM,
                "vel_x": 0.0,
                "vel_y": 0.0,
                "vel_z": 0.0,
                "inc_deg": sat_inc,
                "motion": "static_geo" if abs(sat_inc) < 1.0e-12 else "propagated",
            }
        )

    us.constellation_sats = static_sats
    n = len(satellites)
    us.progress.add_message(f"GEO constellation: {n} satellite(s), positions via CONST engine (static fallback ready)")
    return static_sats


# Ceiling on total satellite count across every constellation mode (Walker
# planes x sats_per_plane, or GEO manual/preset satellite list length) --
# veeresh (2026-09-18): num_planes/sats_per_plane were each independently
# clamped but their PRODUCT was never checked, so a request could silently
# ask for up to 100 x 360 = 36,000 satellites with no validation, and
# engine_client.py's constellation-build polling has no timeout, so an
# oversized request hangs instead of failing fast. Decision: hard-block
# (400) rather than warn-and-allow, unlike the polygon-overlap pattern.
MAX_TOTAL_SATELLITES = 10_000


def _total_satellite_count_error(total: int) -> str | None:
    """Return an error message if `total` exceeds MAX_TOTAL_SATELLITES, else None."""
    if total > MAX_TOTAL_SATELLITES:
        return (
            f"Requested constellation has {total} satellites, which exceeds the "
            f"maximum supported total of {MAX_TOTAL_SATELLITES}. Reduce the number "
            "of planes/satellites per plane (or GEO satellites) and try again."
        )
    return None


# Ceiling on one GEO/IGSO satellite list (astra-shared#49, decision D7). It
# covers Manual Entry runs, the run-list upload, Save Project and presets --
# everything that validates a GEO list here. Live GEO has its own 1-200 limit
# (max_geo_sats) and Walker keeps MAX_TOTAL_SATELLITES. Keep in sync with
# MAX_GEO_SATELLITES in static/js/form-manager.js.
MAX_GEO_SATELLITES = 1_000


def validate_geo_satellite_definitions(satellites: list[dict] | None) -> list[str]:
    """Validate manually defined GEO/IGSO longitude slots."""
    errors: list[str] = []
    count = len(satellites or [])
    if count > MAX_GEO_SATELLITES:
        # One message for the whole list, not one per row of an oversized list.
        return [f"The GEO/IGSO list has {count:,} satellites. The maximum is {MAX_GEO_SATELLITES:,}."]
    total_error = _total_satellite_count_error(count)
    if total_error:
        errors.append(total_error)
    for i, sat_def in enumerate(satellites or []):
        label = str(sat_def.get("name") or f"GEO-{i + 1}").strip() or f"GEO-{i + 1}"
        try:
            sat_lon = float(sat_def.get("lon"))
        except (TypeError, ValueError):
            errors.append(f"{label}: longitude must be a number between -180 and +180 degrees.")
            sat_lon = None
        if sat_lon is not None and not -180.0 <= sat_lon <= 180.0:
            errors.append(f"{label}: longitude must be between -180 and +180 degrees.")

        try:
            sat_inc = float(sat_def.get("inc", 0.0))
        except (TypeError, ValueError):
            errors.append(f"{label}: inclination must be a number between 0 and 90 degrees.")
            sat_inc = None
        if sat_inc is not None and not 0.0 <= sat_inc <= 90.0:
            errors.append(f"{label}: inclination must be between 0 and 90 degrees.")
    return errors


def _geo_name_errors(satellites: list[dict] | None) -> list[str]:
    """Decision D5 (astra-shared#49): every GEO/IGSO satellite needs a name, and
    no two names may match after trimming spaces and ignoring case. Longitudes
    and inclinations may repeat. Only the run-list upload applies this, so old
    run URLs and saved projects are judged as before."""
    seen: dict[str, int] = {}
    errors: list[str] = []
    for index, sat in enumerate(satellites or [], start=1):
        name = str(sat.get("name") or "").strip()
        if not name:
            errors.append(f"Satellite {index}: a name is required.")
            continue
        # lower(), not casefold(): it matches the form's toLowerCase(), so a name
        # the form accepts is never refused here (for example "Straße" / "STRASSE").
        key = name.lower()
        if key in seen:
            errors.append(f"Satellite {index}: the name {name!r} is already used by satellite {seen[key]}.")
        else:
            seen[key] = index
    return errors


class GeoFootprintStateError(Exception):
    """The GEO Footprint run cannot be built from the engine's states."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def _geo_footprint_timing(params) -> tuple[float, float]:
    """Duration (h) and step (s) of an ordinary GEO Footprint run (A0 plan §7.7 item 3).

    An omitted value keeps today's default (0.25 h, 30 s). A given value must be a
    finite number: the duration above zero, the step at least one second (a
    fractional step is kept). Raises GeoFootprintStateError(400) otherwise.
    """
    values = {}
    for key, default, label in (
        ("footprint_duration_h", 0.25, "Footprint duration"),
        ("footprint_step_s", 30.0, "Footprint time step"),
    ):
        raw = params.get(key)
        if raw is None:
            values[key] = default
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            raise GeoFootprintStateError(f"{label} must be a number (got {raw!r}).", 400) from None
        if not math.isfinite(value):
            raise GeoFootprintStateError(f"{label} must be a finite number (got {raw!r}).", 400)
        values[key] = value
    duration_h, step_s = values["footprint_duration_h"], values["footprint_step_s"]
    if duration_h <= 0.0:
        raise GeoFootprintStateError(f"Footprint duration must be greater than 0 hours (got {duration_h:g}).", 400)
    if step_s < 1.0:
        raise GeoFootprintStateError(f"Footprint time step must be at least 1 second (got {step_s:g}).", 400)
    return duration_h, step_s


def _footprint_tick_count(duration_h: float, step_s: float) -> int:
    """Number of Footprint ticks the viewer schedules for a run."""
    return max(1, int(duration_h * 3600 / step_s))


def _geo_footprint_keys(geo_sats: list[dict]) -> list[str]:
    """Today's Footprint id for each GEO definition; refuse two that resolve alike.

    A missing, null or blank name takes the GEO-<n> fallback, as the GEO definition
    check labels it (plan 7.7 item 3); any other name is kept exactly as sent.
    """
    keys = []
    for i, gs in enumerate(geo_sats):
        raw = gs.get("name")
        name = "" if raw is None else str(raw)
        keys.append(name if name.strip() else f"GEO-{i + 1}")
    seen: dict[str, int] = {}
    for i, key in enumerate(keys, start=1):
        if key in seen:
            raise GeoFootprintStateError(
                f"GEO satellites {seen[key]} and {i} both resolve to the id {key!r}; give each a distinct name.", 400
            )
        seen[key] = i
    return keys


def _parse_state_instant(iso: object) -> _dt.datetime:
    if not isinstance(iso, str) or not iso:
        raise ValueError("missing timestamp")
    return _to_utc(_dt.datetime.fromisoformat(iso.replace("Z", "+00:00")))


def _geo_footprint_timeline(
    geo_sats: list[dict], start: _dt.datetime, duration_h: float, step_s: float
) -> list[list[dict]]:
    """Per-tick satellite states for an ordinary manual/preset GEO Footprint run.

    One /jobs/geo-constellation call covers the whole run. Each tick needs exactly
    one state for each configured satellite at exactly its UTC instant, in any
    order; states after the last tick are allowed (the engine samples the end of
    the window too). A missing, duplicate or unknown state, or a failed call,
    raises GeoFootprintStateError before any RF request. Velocity is converted
    once from the engine's m/s to the Footprint request's km/s.
    """
    keys = _geo_footprint_keys(geo_sats)
    outgoing = [{**gs, "name": key} for gs, key in zip(geo_sats, keys)]
    result = _constellation_geo_build_http(
        satellites=outgoing,
        duration_h=duration_h,
        step_s=step_s,
        epoch_iso=start.isoformat(),
    )
    if not isinstance(result, dict) or not isinstance(result.get("sat_payload"), list):
        reason = "the engine call failed" if USE_ENGINE_HTTP else "USE_ENGINE_HTTP=1 required"
        raise GeoFootprintStateError(f"Constellation engine did not return GEO positions ({reason}).", 503)

    ticks = [start + _dt.timedelta(seconds=i * step_s) for i in range(_footprint_tick_count(duration_h, step_s))]
    tick_index = {t: i for i, t in enumerate(ticks)}
    states: dict[tuple[str, int], dict] = {}
    surplus: set[tuple[str, _dt.datetime]] = set()
    # The engine samples k = 0..ceil(duration / step) with its own 1 s floors
    # (orbit_propagation.py, GEO build). Count the end samples the same way, with no
    # tolerance: 0.14 h at 24 s is 21.000000000000004 steps in floating point, and the
    # engine's last sample at 528 s is a documented surplus end sample (plan 7.7 item 3).
    engine_last = math.ceil(max(1.0, duration_h * 3600.0) / max(1.0, step_s))
    end_samples = {
        start + _dt.timedelta(seconds=k * step_s) for k in range(len(ticks), max(len(ticks), engine_last) + 1)
    }

    def _is_end_sample(instant: _dt.datetime) -> bool:
        return instant in end_samples

    wanted = set(keys)
    for sat in result["sat_payload"]:
        sat_id = str(sat.get("id")) if isinstance(sat, dict) and sat.get("id") is not None else None
        if sat_id not in wanted:
            raise GeoFootprintStateError(f"Constellation engine returned an unknown GEO satellite {sat_id!r}.")
        flat = sat.get("positions") or []
        if len(flat) % 7:
            raise GeoFootprintStateError(f"Constellation engine returned malformed positions for {sat_id!r}.")
        for base in range(0, len(flat), 7):
            try:
                instant = _parse_state_instant(flat[base])
                if any(isinstance(v, bool) for v in flat[base + 1 : base + 7]):
                    raise ValueError("bool in state")
                xe, ye, ze, vxe, vye, vze = (float(v) for v in flat[base + 1 : base + 7])
                # A state is six finite numbers and a position away from Earth's
                # centre; NaN, infinity or the origin would reach Radio as a
                # NaN or impossible satellite position.
                if not all(math.isfinite(v) for v in (xe, ye, ze, vxe, vye, vze)) or (xe, ye, ze) == (0.0, 0.0, 0.0):
                    raise ValueError("non-finite or zero state")
            except (TypeError, ValueError):
                raise GeoFootprintStateError(
                    f"Constellation engine returned an invalid state for {sat_id!r}."
                ) from None
            index = tick_index.get(instant)
            if index is None:
                if instant > ticks[-1] and _is_end_sample(instant):
                    # The engine's end-of-window sample: on the step grid, once per
                    # satellite, never past the end of the window.
                    if (sat_id, instant) in surplus:
                        raise GeoFootprintStateError(
                            f"Constellation engine returned {sat_id!r} twice at {instant.isoformat()}."
                        )
                    surplus.add((sat_id, instant))
                    continue
                raise GeoFootprintStateError(
                    f"Constellation engine returned {sat_id!r} at {flat[base]}, which is not a run time step."
                )
            if (sat_id, index) in states:
                raise GeoFootprintStateError(
                    f"Constellation engine returned {sat_id!r} twice at {ticks[index].isoformat()}."
                )
            lat, lon, alt_m = _ecef_to_geodetic(xe, ye, ze)
            states[(sat_id, index)] = {
                "id": sat_id,
                "name": sat_id,
                "lat": lat,
                "lon": lon,
                "alt_km": alt_m / 1000.0,
                "vel_x": vxe / 1000.0,  # m/s -> km/s, once
                "vel_y": vye / 1000.0,
                "vel_z": vze / 1000.0,
            }

    missing = [(key, ticks[i]) for i in range(len(ticks)) for key in keys if (key, i) not in states]
    if missing:
        key, instant = missing[0]
        raise GeoFootprintStateError(
            f"Constellation engine returned no state for GEO satellite {key!r} at {instant.isoformat()} "
            f"({len(missing)} missing in all)."
        )
    return [[states[(key, i)] for key in keys] for i in range(len(ticks))]


def _parse_multibeam_beams(params) -> list[dict]:
    """Parse multibeam beam definitions from request parameters."""
    multibeam_json_str = _get_str(params, "multibeam_json", "[]")
    try:
        beams = json.loads(multibeam_json_str)
    except json.JSONDecodeError:
        return []
    return beams if isinstance(beams, list) else []


def _repair_geo_satellite_names_for_multibeam(
    satellites: list[dict] | None,
    beams: list[dict] | None,
) -> list[dict]:
    """Undo accidental beam-label leakage into GEO satellite names."""
    beam_labels = {
        str(beam.get("label") or "").strip()
        for beam in beams or []
        if isinstance(beam, dict) and str(beam.get("label") or "").strip()
    }
    repaired: list[dict] = []
    for index, sat in enumerate(satellites or []):
        if not isinstance(sat, dict):
            continue
        item = dict(sat)
        name = str(item.get("name") or "").strip()
        if name in beam_labels or re.fullmatch(r"Beam-\d+", name, flags=re.IGNORECASE):
            item["name"] = f"GEO-{index + 1}"
        repaired.append(item)
    return repaired


def _clutter_is_enabled(mode: object) -> bool:
    return _clutter_fields(mode)["clutter_mode"] == CLUTTER_MODE_WORLDCOVER


def _clutter_fields(mode: object, percentile: object = 50.0) -> dict:
    return normalize_clutter_rf(
        {
            "rf_schema_version": RF_SCHEMA_VERSION,
            "clutter_mode": mode or CLUTTER_MODE_DISABLED,
            "clutter_percentile": percentile,
        }
    )


def _restore_disabled_clutter_percentile(raw_percentile: object) -> object:
    if raw_percentile in (None, "") or isinstance(raw_percentile, bool):
        return raw_percentile
    try:
        percentile = float(raw_percentile)
    except (TypeError, ValueError):
        return raw_percentile
    return percentile if math.isfinite(percentile) else raw_percentile


def _load_saved_clutter_fields(block: dict | None) -> dict:
    if not isinstance(block, dict):
        raise ClutterConfigError("saved clutter settings must be an object")
    if "mode" in block:
        mode = block.get("mode")
    elif "clutter_mode" in block:
        mode = block.get("clutter_mode")
    else:
        raise ClutterConfigError("clutter_mode is required in saved clutter settings")
    raw_percentile = block.get("percentile", block.get("clutter_percentile", ""))
    normalized = normalize_clutter_rf(
        {
            "rf_schema_version": RF_SCHEMA_VERSION,
            "clutter_mode": mode,
            "clutter_percentile": raw_percentile,
        }
    )
    if normalized["clutter_mode"] == CLUTTER_MODE_DISABLED and raw_percentile not in (None, ""):
        normalized["clutter_percentile"] = _restore_disabled_clutter_percentile(raw_percentile)
    return normalized


def _load_saved_rf_settings(
    block: dict | None,
    *,
    label: str = "rf_settings",
    upgrade_legacy: bool = False,
    return_conversion: bool = False,
) -> dict | tuple[dict, object]:
    if not isinstance(block, dict) or not block:
        raise ClutterConfigError(f"{label} must include versioned clutter settings")
    if upgrade_legacy:
        block = _upgrade_legacy_rf_settings_for_read(block)
    converted, conversion = convert_rf_block(block)
    completed = complete_saved_rf_keys(converted)
    normalized = normalize_clutter_rf(completed)
    restored = dict(completed)
    restored.update(normalized)
    if normalized["clutter_mode"] == CLUTTER_MODE_DISABLED and "clutter_percentile" in completed:
        restored["clutter_percentile"] = _restore_disabled_clutter_percentile(completed.get("clutter_percentile"))
    restored = _json_safe_rf_values(restored)
    if return_conversion:
        return restored, conversion
    return restored


def _validate_saved_aoi_clutter(block: dict | None) -> None:
    if not isinstance(block, dict):
        return
    old_fields = sorted(field for field in OLD_CLUTTER_FIELDS if field in block)
    if old_fields:
        raise ClutterConfigError("old clutter fields are not accepted in saved AOI settings: " + ", ".join(old_fields))
    if {"clutter_percentile", "percentile", "mode"}.intersection(block) and "clutter_mode" not in block:
        raise ClutterConfigError("clutter_mode is required in saved AOI settings")
    if "clutter_mode" in block:
        _load_saved_clutter_fields(block)


def _validate_project_rf_on_write(data: dict) -> None:
    """Validate versioned RF/clutter blocks before persisting project data."""
    rf = data.get("rf")
    if isinstance(rf, dict) and rf:
        _load_saved_rf_settings(rf, label="rf")
    analysis = data.get("analysis")
    if isinstance(analysis, dict):
        for mode in ("point", "coverage", "footprint"):
            block = analysis.get(mode)
            if isinstance(block, dict):
                _validate_saved_aoi_clutter(block.get("clutter"))


_STALE_BROWSER_SAVE_ERROR = "This page is from an older Astra version. Reload the page and save again."
_RF_CONVERSION_NOTICE = (
    "This project is in an earlier file format. Astra converted it. The data rate now follows the modulation, "
    "the code rate, and the bandwidth, so Eb/N0 and BER change. Save the project to update it to the current format."
)
_RF_IMPORT_NOTICE = _RF_CONVERSION_NOTICE.rsplit("Save the project to update it to the current format.", 1)[0] + (
    "Astra saved it in the current format."
)


def _complete_browser_saved_rf(data: dict) -> None:
    rf = data.get("rf")
    if not isinstance(rf, dict) or not rf:
        return
    raw_version = rf.get("rf_schema_version")
    try:
        version = int(raw_version)
    except (TypeError, ValueError):
        version = None
    # A run-bound save may originate from an older Version 1 view URL.  Its
    # RF block is replaced with the server-recorded run inputs immediately
    # after this check, where it is converted before persistence.  Keep the
    # stale-page guard for ordinary browser saves, which have no authoritative
    # run snapshot to repair them.
    if version == 1 and not data.get("run_id"):
        raise RfConfigError(_STALE_BROWSER_SAVE_ERROR)
    data["rf"] = complete_saved_rf_keys(rf)


_RF_BOOLEAN_KEYS = frozenset({"digital_link", "compute_pfd"})


def _is_browser_unsafe_number(value) -> bool:
    """A number the browser cannot read back: non-finite, or beyond the float range.

    An integer lexeme beyond the float range is strict JSON, but the browser
    decodes it to Infinity and would save it back as null (review R12).
    """
    if isinstance(value, bool):
        return False
    if isinstance(value, float):
        return not math.isfinite(value)
    return isinstance(value, int) and abs(value) > sys.float_info.max


def _json_safe_value(value):
    """Return ``value`` with every unsafe number, at any depth, as its text.

    Containers keep their structure and type, so an invalid saved value stays
    invalid (a one-element array is not collapsed into a scalar).
    """
    if isinstance(value, dict):
        return {key: _json_safe_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe_value(item) for item in value]
    if not _is_browser_unsafe_number(value):
        return value
    if isinstance(value, float):
        return "NaN" if math.isnan(value) else ("Infinity" if value > 0 else "-Infinity")
    return str(value)


def _json_safe_rf_values(rf: dict) -> dict:
    """Replace browser-unsafe RF numbers with their JSON-safe text (review R11-U2).

    JSON has no Infinity/NaN, and the browser cannot parse a response that holds
    them.  The text form stays invalid for the parser, so a run that uses the
    value still reports the key, and the user can correct it after loading.
    Nested arrays and objects are converted too (review R12).
    """
    safe = {}
    for key, value in rf.items():
        if key in _RF_BOOLEAN_KEYS and _is_browser_unsafe_number(value):
            # Keep the parser's reading of the flag (any non-zero number is on).
            safe[key] = parse_bool_value(value, False)
        else:
            safe[key] = _json_safe_value(value)
    return safe


def _upgrade_imported_project_rf_settings(data: dict):
    rf = data.get("rf")
    if isinstance(rf, dict) and rf:
        stamped = _upgrade_legacy_rf_settings_for_read(rf)
        converted, conversion = convert_rf_block(stamped)
        data["rf"] = _json_safe_rf_values(complete_saved_rf_keys(converted))
        return conversion
    return None


_DEFERRED_IMPORT_RF_ERROR_CODES = {
    "shannon_attenuation_factor_invalid",
    "overhead_percent_invalid",
    # Import is intentionally tolerant of RF values that an older project
    # saved.  The next Run validates the complete Version 2 block and returns
    # the field-specific error instead of making the project un-importable.
    "mcs_selection_invalid",
}

_DEFERRED_IMPORT_RF_ERROR_PREFIXES = tuple(
    f"rf.{key}:"
    for key in (
        "shannon_attenuation_factor",
        "overhead_percent",
        "mcs_selection",
    )
)


def _import_validation_errors(payload: dict) -> list[str]:
    """Keep old alpha/overhead values importable; validate them at run start."""
    # validate_config can report the same parser error through both the RF
    # block and the route-level compatibility checks.  Preserve order while
    # returning each user-facing error only once.
    errors = []
    seen = set()
    for error in validate_config(payload):
        if (
            error in _DEFERRED_IMPORT_RF_ERROR_CODES
            or error.startswith(_DEFERRED_IMPORT_RF_ERROR_PREFIXES)
            or error in seen
        ):
            continue
        seen.add(error)
        errors.append(error)
    # Open restores Coverage polygons even for a Point or Footprint project.
    # A malformed inactive section cannot supply that metadata.
    analysis = payload.get("analysis", {})
    coverage = analysis.get("coverage")
    if analysis.get("mode") != "coverage" and coverage and not isinstance(coverage, dict):
        errors.append(f"analysis.coverage must be an object (got {type(coverage).__name__})")
    return errors


def _record_clutter_grid_result(progress, result) -> None:
    with progress.clutter_tally_lock:
        target = getattr(progress, "coverage_clutter_tally_target", None) or progress.clutter_tally
        target.merge(ClutterTally.from_dict(getattr(result, "clutter_counts", None)))


def _record_clutter_job_result(progress, result: dict | None) -> None:
    if result:
        with progress.clutter_tally_lock:
            target = getattr(progress, "coverage_clutter_tally_target", None) or progress.clutter_tally
            target.merge(ClutterTally.from_dict(result.get("clutter_counts")))


def _trim_point_run_clutter_tallies(progress, preserve_run_id: str) -> None:
    while len(progress.point_clutter_tally_by_run) > 5:
        oldest_run_id = next(run_id for run_id in progress.point_clutter_tally_by_run if run_id != preserve_run_id)
        progress.point_clutter_tally_by_run.pop(oldest_run_id)


def _trim_prepared_point_view_cache(us: UserState) -> None:
    progress = us.progress
    evicted = False
    while len(progress.prepared_view_data_by_run) > 5:
        oldest_run_id = next(iter(progress.prepared_view_data_by_run))
        progress.prepared_view_data_by_run.pop(oldest_run_id)
        evicted = True
    if evicted:
        _prune_run_output_dirs(us)


def _trim_prepared_run_cache(us: UserState, cache: dict[str, dict]) -> None:
    evicted = False
    while len(cache) > 5:
        cache.pop(next(iter(cache)))
        evicted = True
    if evicted:
        _prune_run_output_dirs(us)


def _prepared_run_fingerprint(params: dict, analysis_mode: str) -> str:
    relevant_params = {key: value for key, value in params.items() if key not in {"prepare", "ready"}}
    custom_antenna = relevant_params.get("custom_antenna")
    if custom_antenna is not None:
        canonical_pattern = json.dumps(
            custom_antenna,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
        relevant_params["custom_antenna"] = {
            "sha256": hashlib.sha256(canonical_pattern).hexdigest(),
        }
    return json.dumps(
        {"analysis_mode": analysis_mode, "params": relevant_params},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _store_prepared_run(
    us: UserState,
    cache: dict[str, dict],
    run_id: str,
    params: dict,
    analysis_mode: str,
    entry: dict,
) -> None:
    entry["fingerprint"] = _prepared_run_fingerprint(params, analysis_mode)
    cache.pop(run_id, None)
    cache[run_id] = entry
    _trim_prepared_run_cache(us, cache)


def _log_prepared_run_cache_miss(cache: dict[str, dict], run_id: str, params: dict, analysis_mode: str) -> None:
    details = {
        "analysis_mode": analysis_mode,
        "requested_run_id": run_id,
        "cache_size": len(cache),
        "cache_keys": list(cache.keys()),
        "request_fingerprint": _prepared_run_fingerprint(params, analysis_mode),
    }
    if has_request_context():
        user = session.get("user") or {}
        details.update(
            {
                "path": request.path,
                "query_keys": sorted(request.args.keys()),
                "session_user": user.get("sub"),
            }
        )
    logging.warning("Prepared %s run missing from cache: %s", analysis_mode, details)


def _get_prepared_run(
    cache: dict[str, dict],
    run_id: str,
    params: dict,
    analysis_mode: str,
) -> tuple[dict | None, Response | None]:
    if not run_id:
        return None, _ready_run_error_page(
            f"{analysis_mode.title()} needs a prepared run id. Please start it from the form again.",
            400,
            title=f"{analysis_mode.title()} unavailable",
            heading=f"{analysis_mode.title()} needs to be prepared again",
        )
    prepared = cache.get(run_id)
    if prepared is None:
        _log_prepared_run_cache_miss(cache, run_id, params, analysis_mode)
        return None, _ready_run_error_page(
            f"This {analysis_mode} preparation has expired. Please start it from the form again.",
            410,
            title=f"{analysis_mode.title()} unavailable",
            heading=f"{analysis_mode.title()} needs to be prepared again",
        )
    fingerprint = _prepared_run_fingerprint(params, analysis_mode)
    if prepared.get("fingerprint") != fingerprint:
        return None, _ready_run_error_page(
            f"This {analysis_mode} URL no longer matches its prepared run. Please start a new run from the form.",
            409,
            title=f"{analysis_mode.title()} unavailable",
            heading=f"{analysis_mode.title()} needs to be prepared again",
        )
    cache.pop(run_id)
    cache[run_id] = prepared
    return prepared, None


def _trim_coverage_run_clutter_tallies(progress, preserve_run_id: str) -> None:
    while len(progress.coverage_clutter_tally_by_run) > 5:
        oldest_run_id = next(run_id for run_id in progress.coverage_clutter_tally_by_run if run_id != preserve_run_id)
        progress.coverage_clutter_tally_by_run.pop(oldest_run_id)


def _record_coverage_run_clutter_result(progress, run_id: str | None, result) -> ClutterTally:
    with progress.clutter_tally_lock:
        if run_id:
            tally = progress.coverage_clutter_tally_by_run.pop(run_id, ClutterTally())
            progress.coverage_clutter_tally_by_run[run_id] = tally
            _trim_coverage_run_clutter_tallies(progress, run_id)
        else:
            tally = progress.clutter_tally
        tally.merge(ClutterTally.from_dict(getattr(result, "clutter_counts", None)))
        return ClutterTally.from_dict(tally.to_dict())


def _get_coverage_run_clutter_tally(progress, run_id: str | None) -> ClutterTally:
    with progress.clutter_tally_lock:
        if not run_id:
            return ClutterTally.from_dict(progress.clutter_tally.to_dict())
        tally = progress.coverage_clutter_tally_by_run.pop(run_id, ClutterTally())
        progress.coverage_clutter_tally_by_run[run_id] = tally
        _trim_coverage_run_clutter_tallies(progress, run_id)
        return ClutterTally.from_dict(tally.to_dict())


def _begin_coverage_run_clutter_tally(progress, run_id: str | None) -> None:
    """Route grid-result accounting to the selected coverage run."""
    with progress.clutter_tally_lock:
        if run_id:
            tally = progress.coverage_clutter_tally_by_run.pop(run_id, ClutterTally())
            progress.coverage_clutter_tally_by_run[run_id] = tally
            _trim_coverage_run_clutter_tallies(progress, run_id)
            progress.coverage_clutter_tally_target = tally
        else:
            progress.coverage_clutter_tally_target = None


_COVERAGE_RUN_STATE_FIELDS = (
    "coverage_aoi",
    "constellation_sats",
    "constellation_epoch",
    "using_saved_epoch",
    "sim_start_time",
    "cached_rf_params",
    "live_session_active",
    "live_session_start",
    "live_session_duration",
    "live_session_timesteps",
    "live_session_boundary_warning_sent",
    "cached_polling_interval",
    "precomputed_timesteps",
)


def _capture_coverage_run_state(us: UserState) -> dict:
    return {
        name: [dict(sat) for sat in us.constellation_sats]
        if name == "constellation_sats"
        else copy.deepcopy(getattr(us, name))
        for name in _COVERAGE_RUN_STATE_FIELDS
    }


def _restore_coverage_run_state(us: UserState, state: dict | None) -> None:
    if not state:
        return
    for name in _COVERAGE_RUN_STATE_FIELDS:
        if name in state:
            value = [dict(sat) for sat in state[name]] if name == "constellation_sats" else copy.deepcopy(state[name])
            setattr(us, name, value)


def _record_point_run_clutter_result(progress, run_id: str | None, result: dict | None) -> ClutterTally:
    with progress.clutter_tally_lock:
        if run_id:
            tally = progress.point_clutter_tally_by_run.pop(run_id, ClutterTally())
            progress.point_clutter_tally_by_run[run_id] = tally
        else:
            tally = progress.point_clutter_tally_without_run_id
        if run_id:
            _trim_point_run_clutter_tallies(progress, run_id)
        if result:
            tally.merge(ClutterTally.from_dict(result.get("clutter_counts")))
        return ClutterTally.from_dict(tally.to_dict())


def _get_point_run_clutter_tally(progress, run_id: str | None) -> ClutterTally:
    with progress.clutter_tally_lock:
        if not run_id:
            return ClutterTally.from_dict(progress.point_clutter_tally_without_run_id.to_dict())
        tally = progress.point_clutter_tally_by_run.pop(run_id, ClutterTally())
        progress.point_clutter_tally_by_run[run_id] = tally
        _trim_point_run_clutter_tallies(progress, run_id)
        return ClutterTally.from_dict(tally.to_dict())


def _run_clutter_envelope_from_tally(
    mode: object,
    percentile: object,
    frequency_hz: float,
    tally: ClutterTally,
) -> dict:
    return build_clutter_envelope(
        {**_clutter_fields(mode, percentile), "freq_hz": frequency_hz},
        tally,
    )


def _run_clutter_envelope(mode: object, percentile: object, frequency_hz: float, progress) -> dict:
    with progress.clutter_tally_lock:
        return _run_clutter_envelope_from_tally(
            mode,
            percentile,
            frequency_hz,
            progress.clutter_tally,
        )


def _point_view_cache_fingerprint(params: dict, rf: dict, const_mode: str) -> str:
    relevant_params = {key: value for key, value in params.items() if key not in {"prepare", "ready", "run_id"}}
    return json.dumps(
        {"const_mode": const_mode, "params": relevant_params, "rf": rf},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _ready_run_error_page(
    message: str,
    status: int,
    *,
    title: str = "Point Analysis unavailable",
    heading: str = "Point Analysis needs to be prepared again",
):
    # Messages can quote user input (e.g. the Analysis min elevation), so all
    # three strings are escaped: this page is plain text, never markup (#170).
    title = html.escape(str(title))
    heading = html.escape(str(heading))
    message = html.escape(str(message))
    return Response(
        "<!doctype html><html lang='en'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{title}</title>"
        "<main style='font:16px system-ui,sans-serif;max-width:38rem;margin:12vh auto;padding:1.5rem'>"
        f"<h1 style='font-size:1.4rem'>{heading}</h1>"
        f"<p>{message}</p><p><a href='/'>Return to the Point Analysis form</a></p></main></html>",
        status=status,
        mimetype="text/html",
    )


def _legal_doc_filename(*candidates: str) -> str:
    """Resolve legal document filenames case-insensitively for Windows/dev parity."""
    if not LEGAL_DOCS_DIR.exists():
        return candidates[0]
    by_lower = {path.name.lower(): path.name for path in LEGAL_DOCS_DIR.iterdir() if path.is_file()}
    for candidate in candidates:
        resolved = by_lower.get(candidate.lower())
        if resolved:
            return resolved
    return candidates[0]


def _parse_legal_attribution_sections(text: str) -> list[dict[str, object]]:
    sections: list[dict[str, str | Markup]] = []
    current_title: str | None = None
    current_lines: list[str] = []
    title_re = re.compile(r"^\d+\.\s+(.+)$")

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        match = title_re.match(line)
        if match:
            if current_title is not None:
                body = "\n".join(current_lines).strip()
                sections.append({"title": current_title, "body": body, "body_html": _legal_body_to_html(body)})
            current_title = match.group(1).strip()
            current_lines = []
            continue
        if current_title is not None and set(line.strip()) == {"="}:
            continue
        if current_title is None:
            if line.strip():
                current_title = "Third-party notices"
                current_lines = [line]
            continue
        current_lines.append(line)

    if current_title is not None:
        body = "\n".join(current_lines).strip()
        sections.append({"title": current_title, "body": body, "body_html": _legal_body_to_html(body)})
    return sections


def _linkify_legal_text(text: str) -> str:
    escaped = html.escape(text, quote=True)
    url_re = re.compile(r"https?://[^\s<]+")

    def repl(match: re.Match[str]) -> str:
        url = match.group(0)
        trailing = ""
        while url and url[-1] in ".,);":
            trailing = url[-1] + trailing
            url = url[:-1]
        return f'<a href="{url}" target="_blank" rel="noopener">{url}</a>{trailing}'

    return url_re.sub(repl, escaped)


def _paragraphs_to_html(text: str) -> str:
    chunks = [chunk for chunk in re.split(r"\n\s*\n", text.strip()) if chunk.strip()]
    return "".join(f"<p>{_linkify_legal_text(chunk).replace(chr(10), '<br>')}</p>" for chunk in chunks)


def _component_table_to_html(lines: list[str]) -> str:
    rows: list[tuple[str, str]] = []
    for line in lines:
        if not line.strip() or set(line.strip()) == {"-"} or line.strip().lower().startswith("component"):
            continue
        match = re.match(r"^\s*(\S+)\s{2,}(.+?)\s*$", line)
        if match:
            rows.append((match.group(1), match.group(2)))
    if not rows:
        return ""

    row_html = "".join(
        f"<tr><td>{html.escape(component, quote=True)}</td><td>{html.escape(licence, quote=True)}</td></tr>"
        for component, licence in rows
    )
    return (
        '<div class="legal-table-wrap">'
        '<table class="legal-component-table">'
        "<thead><tr><th>Component</th><th>Licence</th></tr></thead>"
        f"<tbody>{row_html}</tbody>"
        "</table>"
        "</div>"
    )


def _legal_body_to_html(body: str) -> Markup:
    lines = body.splitlines()
    table_start = None
    for idx, line in enumerate(lines):
        if re.match(r"^\s*Component\s+Licen[cs]e\s*$", line):
            table_start = idx
            break

    if table_start is None:
        return Markup(_paragraphs_to_html(body))

    table_end = table_start
    while table_end < len(lines) and lines[table_end].strip():
        table_end += 1

    before = "\n".join(lines[:table_start]).strip()
    table_lines = lines[table_start:table_end]
    after = "\n".join(lines[table_end:]).strip()
    html_parts = [
        _paragraphs_to_html(before) if before else "",
        _component_table_to_html(table_lines),
        _paragraphs_to_html(after) if after else "",
    ]
    return Markup("".join(html_parts))


def _normalize_orbital_provider(value: object) -> str | None:
    provider = str(value or "").strip().lower()
    if provider in {"celestrak", "n2yo"}:
        return provider
    return None


def _build_attribution_context(config: dict | None = None, const_mode: str | None = None) -> dict:
    """Build viewer credit flags from the simulation state."""
    config = config or {}
    mode = str(const_mode or config.get("const_mode") or config.get("constMode") or "").strip().lower()
    clutter_model = _clutter_fields(config.get("clutter_mode"))["clutter_mode"]
    provider = _normalize_orbital_provider(config.get("tle_source") or config.get("orbital_provider"))
    live_data_enabled = mode in {"live", "geo"} and provider is not None
    return {
        "show_cesium_credit": True,
        "clutter_model": clutter_model,
        "live_data_enabled": live_data_enabled,
        "orbital_provider": provider if live_data_enabled else None,
    }


def propagate_satellite_positions(
    sim_time: _dt.datetime,
    satellites: list[dict] | None = None,
    user_id: str | None = None,
    pointing_mode: str | None = None,
) -> list[dict]:  # noqa: C901
    """Propagate all constellation satellites to given simulation time.

    Args:
        sim_time: Target simulation datetime.
        satellites: List of satellite dicts with 'satrec' objects.
            If None, falls back to global CONSTELLATION_SATS.
        pointing_mode: "nadir" tolerates satellites the engine could not
            propagate (decayed/bad TLE), as before Earth-fixed existed;
            "earth_fixed" (or None) requires every configured satellite.
            A GEO run always requires every configured satellite, whatever
            the pointing mode: a missing slot stops the run instead of
            letting another satellite stand in for it (coverage CSV spec
            5.11, decision C-3).
    """
    require_complete = pointing_mode != "nadir"
    _note_request_pointing_mode(pointing_mode)
    us = get_user_state(user_id)
    # Synthetic/GEO mode: delegate to constellation engine
    if satellites is None and us.constellation_params is not None:
        if sim_time.tzinfo is None:
            sim_time = sim_time.replace(tzinfo=_dt.timezone.utc)
        ts_iso = sim_time.isoformat()
        p = us.constellation_params
        if p.get("mode") == "geo":
            result = _constellation_geo_positions_http(
                satellites=p["satellites"],
                epoch_iso=p["epoch_iso"],
                timesteps=[ts_iso],
                client_sat_ids=[
                    canonical_coverage_sat_id(sat, source="geo", slot_index=index, order_index=index)
                    for index, sat in enumerate(p["satellites"])
                ],
            )
        elif p.get("mode") == "live":
            result = _constellation_live_positions_http(
                category_id=p["category_id"],
                max_sats=p["max_sats"],
                tle_source=p.get("tle_source", "celestrak"),
                timesteps=[ts_iso],
            )
        else:
            result = _constellation_positions_http(
                planes=p["planes"],
                sats_per_plane=p["sats_per_plane"],
                alt_km=p["alt_km"],
                inc_deg=p["inc_deg"],
                raan_spacing_deg=p["raan_spacing_deg"],
                phase_offset_deg=p["phase_offset_deg"],
                pattern=p["pattern"],
                epoch_iso=p["epoch_iso"],
                timesteps=[ts_iso],
                client_sat_ids=[
                    canonical_coverage_sat_id(
                        {"plane_index": plane, "sat_index": slot},
                        source="walker",
                        order_index=plane * p["sats_per_plane"] + slot,
                    )
                    for plane in range(p["planes"])
                    for slot in range(p["sats_per_plane"])
                ],
            )
        if result is not None:
            rows = result.get(ts_iso, [])
            if p.get("mode") == "geo":
                expected = [
                    canonical_coverage_sat_id(sat, source="geo", slot_index=i, order_index=i)
                    for i, sat in enumerate(p.get("satellites", []))
                ]
            elif p.get("mode") not in {"live"}:
                expected = [
                    canonical_coverage_sat_id(
                        {"plane_index": plane, "sat_index": slot},
                        source="walker",
                        order_index=plane * p["sats_per_plane"] + slot,
                    )
                    for plane in range(p["planes"])
                    for slot in range(p["sats_per_plane"])
                ]
            else:
                expected = None
            return _validate_coverage_propagation_rows(
                rows,
                expected_ids=expected,
                moving_source=p.get("mode") != "geo",
                require_complete=require_complete or p.get("mode") == "geo",
            )
        if p.get("mode") == "geo" and us.constellation_sats:
            rows = list(us.constellation_sats)
            if any(row.get("motion") != "static_geo" for row in rows):
                raise EarthFixedRuntimeError(
                    "coverage_propagation_failed",
                    detail="Static fallback is not valid for inclined GEO/IGSO satellites.",
                )
            return _validate_coverage_propagation_rows(
                rows, expected_ids=[row.get("canonical_sat_id") for row in rows], moving_source=False
            )
        # Fall through to local propagation if engine unavailable

    sats = satellites if satellites is not None else us.constellation_sats
    if not sats:
        return []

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
        satrec = sat_info.get("satrec")
        if not satrec:
            continue
        e, r_teme, v_teme = satrec.sgp4(jd, fr)
        if e != 0:
            continue

        # Earth-relative ECEF velocity (Issue #19): includes the -omega x r term.
        (xe, ye, ze), (vxe, vye, vze) = _teme_state_to_ecef(r_teme, v_teme, jd + fr)
        lat, lon, alt_m = _ecef_to_geodetic(xe * 1000, ye * 1000, ze * 1000)

        results.append(
            {
                "name": sat_info.get("name", sat_info["id"]),
                "id": sat_info.get("canonical_sat_id", sat_info["id"]),
                "canonical_sat_id": sat_info.get("canonical_sat_id", sat_info["id"]),
                "source_sat_id": sat_info.get("satnum"),
                "lat": lat,
                "lon": lon,
                "alt_km": alt_m / 1000.0,
                "ecef_x": xe * 1000.0,
                "ecef_y": ye * 1000.0,
                "ecef_z": ze * 1000.0,
                "vel_x": vxe * 1000.0,
                "vel_y": vye * 1000.0,
                "vel_z": vze * 1000.0,
                "motion": "propagated",
            }
        )

    expected_ids = [str(sat.get("canonical_sat_id") or sat.get("id") or sat.get("satnum")) for sat in sats]
    return _validate_coverage_propagation_rows(
        results, expected_ids=expected_ids, moving_source=True, require_complete=require_complete
    )


def _validate_coverage_propagation_rows(
    rows: list[dict],
    *,
    expected_ids: list[str] | None,
    moving_source: bool,
    require_complete: bool = True,
) -> list[dict]:
    """Validate one propagated timestep before it reaches Coverage visibility/RF code.

    Identity, coordinate and velocity checks always run. ``require_complete``
    (Earth-fixed) additionally fails when a configured satellite is missing;
    nadir passes False and skips such satellites, as it always has.
    """
    if not isinstance(rows, list):
        raise EarthFixedRuntimeError("coverage_propagation_failed", detail="Propagation returned a non-list result.")
    expected = set(expected_ids or [])
    seen = set()
    validated = []
    for row in rows:
        if not isinstance(row, dict):
            raise EarthFixedRuntimeError(
                "coverage_propagation_failed", detail="Propagation returned a malformed satellite row."
            )
        raw_sat_id = row.get("canonical_sat_id") or row.get("client_sat_id") or row.get("id")
        if not isinstance(raw_sat_id, str) or not raw_sat_id.strip():
            raise EarthFixedRuntimeError(
                "coverage_propagation_failed", detail="Propagation returned a missing or duplicate satellite identity."
            )
        sat_id = raw_sat_id.strip()
        if sat_id in seen:
            raise EarthFixedRuntimeError(
                "coverage_propagation_failed", detail="Propagation returned a missing or duplicate satellite identity."
            )
        if expected and sat_id not in expected:
            raise EarthFixedRuntimeError(
                "coverage_propagation_failed", detail=f"Propagation returned foreign satellite {sat_id!r}."
            )
        seen.add(sat_id)
        try:
            lat, lon, alt = float(row["lat"]), float(row["lon"]), float(row["alt_km"])
        except (KeyError, TypeError, ValueError) as exc:
            raise EarthFixedRuntimeError(
                "coverage_propagation_failed", detail="Propagation returned invalid coordinates."
            ) from exc
        if (
            not all(math.isfinite(value) for value in (lat, lon, alt))
            or not (-90.0 <= lat <= 90.0)
            or not (-180.0 <= lon <= 180.0)
            or not (0.0 < alt <= 40000.0)
        ):
            raise EarthFixedRuntimeError(
                "coverage_propagation_failed", detail="Propagation returned coordinates outside physical ranges."
            )
        velocity_keys = ("vel_x", "vel_y", "vel_z")
        present = [key in row and row[key] is not None for key in velocity_keys]
        if any(present) and not all(present):
            raise EarthFixedRuntimeError(
                "coverage_propagation_failed", detail="Propagation returned a partial velocity vector."
            )
        motion = row.get("motion", "propagated" if moving_source else "static_geo")
        if motion not in {"propagated", "static_geo"}:
            raise EarthFixedRuntimeError(
                "coverage_propagation_failed", detail="Propagation returned an unknown motion classification."
            )
        if all(present):
            velocity = tuple(float(row[key]) for key in velocity_keys)
            if not all(math.isfinite(value) for value in velocity):
                raise EarthFixedRuntimeError(
                    "coverage_propagation_failed", detail="Propagation returned a non-finite velocity vector."
                )
            if motion == "static_geo" and any(abs(value) > 1.0e-9 for value in velocity):
                raise EarthFixedRuntimeError(
                    "coverage_propagation_failed", detail="Static GEO fallback cannot carry motion."
                )
            if motion == "propagated" and moving_source and all(abs(value) <= 1.0e-9 for value in velocity):
                raise EarthFixedRuntimeError(
                    "coverage_propagation_failed", detail="Moving propagation returned zero velocity."
                )
        elif moving_source or motion == "propagated":
            raise EarthFixedRuntimeError("coverage_propagation_failed", detail="Moving propagation omitted velocity.")
        prepared = dict(row)
        prepared["canonical_sat_id"] = sat_id
        prepared["id"] = sat_id
        prepared["motion"] = motion
        validated.append(prepared)
    if require_complete and expected and seen != expected:
        missing = sorted(expected - seen)
        raise EarthFixedRuntimeError(
            "coverage_propagation_failed", detail=f"Propagation omitted configured satellites: {missing}"
        )
    return validated


def _propagate_satellite_positions_batch(
    sim_times: list[_dt.datetime],
    satellites: list[dict] | None = None,
    progress_cb: callable | None = None,
    user_id: str | None = None,
    pointing_mode: str | None = None,
) -> list[list[dict]]:
    """Propagate all requested timesteps, using engine batch endpoints when available."""
    us = get_user_state(user_id)
    require_complete = pointing_mode != "nadir"
    _note_request_pointing_mode(pointing_mode)
    if not sim_times:
        return []

    if satellites is None and us.constellation_params is not None:
        normalized_times = [t.replace(tzinfo=_dt.timezone.utc) if t.tzinfo is None else t for t in sim_times]
        ts_isos = [t.isoformat() for t in normalized_times]
        p = us.constellation_params

        if p.get("mode") == "geo":
            result = _constellation_geo_positions_http(
                satellites=p["satellites"],
                epoch_iso=p["epoch_iso"],
                timesteps=ts_isos,
                progress_cb=progress_cb,
                client_sat_ids=[
                    canonical_coverage_sat_id(sat, source="geo", slot_index=index, order_index=index)
                    for index, sat in enumerate(p["satellites"])
                ],
            )
            if result is not None:
                expected = [
                    canonical_coverage_sat_id(sat, source="geo", slot_index=index, order_index=index)
                    for index, sat in enumerate(p["satellites"])
                ]
                return [
                    _validate_coverage_propagation_rows(
                        result.get(ts_iso, []), expected_ids=expected, moving_source=False
                    )
                    for ts_iso in ts_isos
                ]
            if us.constellation_sats:
                if any(row.get("motion") != "static_geo" for row in us.constellation_sats):
                    raise EarthFixedRuntimeError(
                        "coverage_propagation_failed",
                        detail="Static fallback is not valid for inclined GEO/IGSO satellites.",
                    )
                expected = [row.get("canonical_sat_id") for row in us.constellation_sats]
                return [
                    _validate_coverage_propagation_rows(
                        list(us.constellation_sats), expected_ids=expected, moving_source=False
                    )
                    for _ in ts_isos
                ]
        elif p.get("mode") == "live":
            result = _constellation_live_positions_http(
                category_id=p["category_id"],
                max_sats=p["max_sats"],
                tle_source=p.get("tle_source", "celestrak"),
                timesteps=ts_isos,
                progress_cb=progress_cb,
            )
        else:
            result = _constellation_positions_http(
                planes=p["planes"],
                sats_per_plane=p["sats_per_plane"],
                alt_km=p["alt_km"],
                inc_deg=p["inc_deg"],
                raan_spacing_deg=p["raan_spacing_deg"],
                phase_offset_deg=p["phase_offset_deg"],
                pattern=p["pattern"],
                epoch_iso=p["epoch_iso"],
                timesteps=ts_isos,
                progress_cb=progress_cb,
                client_sat_ids=[
                    canonical_coverage_sat_id(
                        {"plane_index": plane, "sat_index": slot},
                        source="walker",
                        order_index=plane * p["sats_per_plane"] + slot,
                    )
                    for plane in range(p["planes"])
                    for slot in range(p["sats_per_plane"])
                ],
            )
        if result is not None:
            expected = None
            if p.get("mode") not in {"live", "geo"}:
                expected = [
                    canonical_coverage_sat_id(
                        {"plane_index": plane, "sat_index": slot},
                        source="walker",
                        order_index=plane * p["sats_per_plane"] + slot,
                    )
                    for plane in range(p["planes"])
                    for slot in range(p["sats_per_plane"])
                ]
            return [
                _validate_coverage_propagation_rows(
                    result.get(ts_iso, []), expected_ids=expected, moving_source=True, require_complete=require_complete
                )
                for ts_iso in ts_isos
            ]

    return [
        propagate_satellite_positions(t, satellites=satellites, user_id=user_id, pointing_mode=pointing_mode)
        for t in sim_times
    ]


# Keys of the coverage-grid `bounds` schema that carry or depend on its version (GA-016).
# Every forwarder copies these when present and never materialises one that is absent.
BOUNDS_SCHEMA_KEYS = (
    "effectiveLatStepDeg",
    "effectiveLonStepDeg",
    "requestedStepKm",
    "spacingWasAdjusted",
    "boundsSchemaVersion",
)

# build_na_grid() is a producer in its own right, so it declares the version itself.
BOUNDS_SCHEMA_VERSION = 2


def _forward_live_bounds(bounds: dict) -> dict:
    """The bounds a live-replay timestep stores (GA-012: a forwarding path).

    Canonicalises the geographic core keys — the minLon/minLat/maxLon/maxLat aliases
    predate this feature and every consumer relies on the mapping — and copies the
    spacing-schema fields when the source carried them. It never materialises one the
    source lacked (GA-016), so a legacy payload stays legacy.
    """
    forwarded = {
        "west": bounds.get("west", bounds.get("minLon")),
        "south": bounds.get("south", bounds.get("minLat")),
        "east": bounds.get("east", bounds.get("maxLon")),
        "north": bounds.get("north", bounds.get("maxLat")),
        "latSteps": bounds.get("latSteps"),
        "lonSteps": bounds.get("lonSteps"),
    }
    forwarded.update({key: bounds[key] for key in BOUNDS_SCHEMA_KEYS if key in bounds})
    return forwarded


def _annotate_requested_spacing(bounds: dict, effective_step_km: float, requested_step_km: float) -> dict:
    """GA-015: add requestedStepKm / spacingWasAdjusted to a CURRENT producer's bounds.

    The schema version is the producer's to declare (GA-016): rf_vectorized's grid
    generators and build_na_grid() stamp it beside the effective* fields they emit.
    This function only annotates bounds that already declare it. Bounds from an older
    engine that predates the fields stay legacy — the client then resolves spacing from
    the coordinates — rather than being relabelled as a current payload that is missing
    its mandatory fields, which the client must (GA-017) reject.

    `requested_step_km` is THIS grid's request, before any clamping or coarsening — for
    a polygon component, the component's own granularity, not the form's global one.
    """
    if not bounds or bounds.get("boundsSchemaVersion") is None:
        return bounds
    try:
        requested = float(requested_step_km)
        effective = float(effective_step_km)
    except (TypeError, ValueError):
        return bounds
    if not math.isfinite(requested) or not math.isfinite(effective):
        return bounds

    annotated = dict(bounds)
    annotated.update(
        {
            "requestedStepKm": requested,
            # Exact comparison (GA-015): one parse of one input, so any difference is real.
            "spacingWasAdjusted": effective != requested,
        }
    )
    return annotated


def _aoi_requested_step_km(us, step_km: float) -> float:
    """The single-AOI run's requested granularity, as parsed once in globe()."""
    aoi = us.coverage_aoi or {}
    return aoi.get("requested_step_km", step_km)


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
    rf_schema_version: int = RF_SCHEMA_VERSION,
    clutter_mode: str = CLUTTER_MODE_DISABLED,
    clutter_percentile: float | None = 50.0,
    atmospheric_mode: str = "disable",
    availability_percent: float = 99.0,
    aperture_radius_wl: float = 10.0,
    num_elements_x: int = 8,
    num_elements_y: int = 8,
    spacing_wl: float = 0.5,
    element_exponent: float = 1.3,
    additional_losses_db: float = 0.0,
    polarization_loss_db: float = 0.0,
    system_noise_temp_k: float = 290.0,
    bandwidth_hz: float | None = None,
    digital_link: bool = False,
    mcs_selection: str = "fixed",
    modulation: str = "QPSK",
    code_rate: float = 1.0,
    shannon_attenuation_factor: float = 0.6,
    overhead_percent: float = 0.0,
    compute_pfd: bool = True,
    pfd_limit_band: str | None = None,
    pfd_ref_bw_hz: float | None = 1.0e6,
    pfd_l0_dbw_m2: float | None = None,
    pfd_l25_dbw_m2: float | None = None,
    custom_antenna: dict | None = None,
    user_id: str | None = None,
    requested_step_km: float | None = None,
    coverage_time: str | None = None,
    coverage_result_id: str | None = None,
    configured_satellite_manifest: list[dict] | None = None,
    return_envelope: bool = False,
    pointing_mode: str = "nadir",
    targets: list[dict] | None = None,
    assignment_rule: str = "highest_elevation",
    max_steer_deg: float = 60.0,
    coverage_run_id: str | None = None,
) -> tuple[list[dict], dict] | dict:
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
    us = get_user_state(user_id)
    # Legacy tuple callers keep the old empty result. New v2 callers must let
    # the radio engine build the requested grid with explicit no-coverage rows.
    if not satellites and not return_envelope:
        return [], {}

    if not silent:
        sat_label = "single-sat" if len(satellites) == 1 else f"{len(satellites)} satellites"
        us.progress.add_message(f"Building coverage grid ({sat_label})...")
        if _clutter_is_enabled(clutter_mode):
            us.progress.add_message("Computing clutter losses (WorldCover)...")
        if atmospheric_mode == "enable":
            us.progress.add_message("Atmospheric losses enabled (ITU-R P.618)...")

    rf_params = {
        "eirp_dbw": eirp_dbw,
        "rx_gain_dbi": rx_gain_dbi,
        "beamwidth_deg": beamwidth_deg,
        "freq_hz": frequency_hz,
        "antenna_model": antenna_model,
        "custom_antenna": custom_antenna,
        "max_gain_dbi": max_gain_dbi,
        "ln_db": ln_db,
        "ellipticity_ratio": ellipticity_ratio,
        "aperture_radius_m": aperture_radius_m,
        "aperture_radius_wl": aperture_radius_wl,
        "num_elements_x": num_elements_x,
        "num_elements_y": num_elements_y,
        "spacing_wl": spacing_wl,
        "element_exponent": element_exponent,
        "additional_losses_db": additional_losses_db,
        "polarization_loss_db": polarization_loss_db,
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
        "pointing_mode": pointing_mode,
        "min_elevation_deg": min_el_deg,
        "atmospheric_mode": atmospheric_mode,
        "availability_percent": availability_percent,
        "targets": targets or [],
        "assignment_rule": assignment_rule,
        "max_steer_deg": max_steer_deg,
        **normalize_clutter_rf(
            {
                "rf_schema_version": rf_schema_version,
                "clutter_mode": clutter_mode,
                "clutter_percentile": clutter_percentile,
            }
        ),
    }

    def _progress_cb(pct_or_msg, stage=None):
        if not silent:
            if isinstance(pct_or_msg, str):
                us.progress.add_message(pct_or_msg)
            elif stage:
                us.progress.add_message(stage)
            else:
                us.progress.add_message(f"Building coverage grid... {pct_or_msg}%")

    result = _radio_coverage_http(
        satellites=satellites,
        rf_params=rf_params,
        center_lat=center_lat,
        center_lon=center_lon,
        span_km=radius_km if radius_km else 500,
        step_km=step_km,
        bbox=bbox,
        min_el_deg=min_el_deg,
        atmospheric_mode=atmospheric_mode,
        availability_percent=availability_percent,
        aperture_radius_wl=aperture_radius_wl,
        progress_cb=_progress_cb,
        cancel_event=us.engine_cancel_event,
        owned_job_ids=us.radio_engine_jobs,
        coverage_time=coverage_time,
        coverage_result_id=coverage_result_id,
        configured_satellite_manifest=configured_satellite_manifest,
        return_envelope=return_envelope,
    )
    if result is None:
        raise RuntimeError("Coverage grid requires the radio engine (USE_ENGINE_HTTP=1 with engine running)")
    # Record this run's clutter counts for both result shapes: the legacy
    # GridResult tuple carries them as attributes, the v2 Earth-fixed envelope
    # as keys.
    clutter_source = (
        GridResult([], {}, result.get("clutter"), result.get("clutter_counts")) if isinstance(result, dict) else result
    )
    if coverage_run_id:
        _record_coverage_run_clutter_result(us.progress, coverage_run_id, clutter_source)
    else:
        _record_clutter_grid_result(us.progress, clutter_source)
    # The engine does not coarsen, so the effective step is the one sent. With no explicit
    # request, the step this caller asked for is the request.
    requested = step_km if requested_step_km is None else requested_step_km
    if return_envelope:
        # v2 Earth-fixed envelope: preserve the full dictionary (assignment_table,
        # serving order, propagation metadata, point rows) so merge/persist/display
        # receive it intact. Only enrich the bounds sub-dict with requested-vs-effective
        # spacing, exactly as the legacy tuple path does — without restructuring the
        # envelope or collapsing it to a tuple (which would ValueError on unpack).
        if isinstance(result, dict) and isinstance(result.get("bounds"), dict):
            result["bounds"] = _annotate_requested_spacing(result["bounds"], step_km, requested)
        return _share_engine_grid_points(result) if isinstance(result, dict) else result
    points, bounds = result
    return GridResult(
        points,
        _annotate_requested_spacing(bounds, step_km, requested),
        getattr(result, "clutter", None),
        getattr(result, "clutter_counts", None),
    )


def _share_engine_grid_points(result: dict) -> dict:
    """Keep one list for the engine envelope's grid.

    The engine reports its grid twice, as top-level ``points`` and as
    ``coverage.grid_points``: one list inside the engine. Over HTTP the JSON
    body decodes them into two equal lists, so a caller that adds fields to the
    ``points`` rows (the polygon paths tag every cell with its polygon) leaves
    ``coverage.grid_points`` behind, and the merge's "both views must agree"
    check then refuses every Earth-fixed polygon component. Equal lists are made
    one list again; lists that already differ are left alone, so the merge still
    reports that disagreement as a conflict."""
    coverage = result.get("coverage")
    points = result.get("points")
    if isinstance(coverage, dict) and isinstance(points, list):
        inner = coverage.get("grid_points")
        if inner is not points and inner == points:
            coverage["grid_points"] = points
    return result


def _coverage_result_parts(result: tuple[list[dict], dict] | dict, pointing_mode: str) -> tuple[list[dict], dict, dict]:
    """Normalize legacy tuple and Earth-fixed envelope results for UI routes."""
    if pointing_mode == "earth_fixed":
        metadata = {
            "result_schema_version": result.get("result_schema_version", 2),
            "coverage_config_hash": result.get("coverage_config_hash"),
            "coverage_result_id": result.get("coverage_result_id"),
            "coverage_time": result.get("coverage_time"),
            "pointing_mode": result.get("pointing_mode", pointing_mode),
            "satellite_order": result.get("satellite_order", []),
            "assignment_table": result.get("coverage", {}).get("assignment_table", []),
        }
        return result.get("points", []), result.get("bounds", {}), metadata
    points, bounds = result
    return points, bounds, {}


def _configured_coverage_manifest(
    us: UserState, epoch: _dt.datetime, snapshots: list[dict] | None = None
) -> list[dict]:
    """Build the source-specific manifest used by Earth-fixed Coverage requests."""
    params = us.constellation_params or {}
    if params.get("mode") == "geo":
        return build_geo_manifest(params.get("satellites", []), epoch)
    if all(
        key in params
        for key in ("planes", "sats_per_plane", "alt_km", "inc_deg", "raan_spacing_deg", "phase_offset_deg", "pattern")
    ):
        return build_walker_manifest(
            params["planes"],
            params["sats_per_plane"],
            params["alt_km"],
            params["inc_deg"],
            params["raan_spacing_deg"],
            params["phase_offset_deg"],
            params["pattern"],
            epoch,
        )
    first_snapshot = snapshots[0] if snapshots else []
    return [
        {
            "id": canonical_coverage_sat_id(sat, source="runtime_snapshot", order_index=index),
            "order_index": index,
            "orbit_hash": canonical_orbit_hash(
                {
                    "id": canonical_coverage_sat_id(sat, source="runtime_snapshot", order_index=index),
                    "name": sat.get("name"),
                    "alt_km": sat.get("alt_km"),
                }
            ),
        }
        for index, sat in enumerate(first_snapshot)
    ]


def _engine_coverage_axes(
    center_lat: float,
    center_lon: float,
    step_km: float,
    span_km: float,
    bbox: tuple[float, float, float, float] | None,
) -> tuple[list[float], list[float], dict]:
    """The latitude/longitude axes and bounds the radio engine samples for a Coverage tick.

    A0 plan §7.7 item 8: an N/A tick (no satellite) must use the same axes, sampling
    bounds and coarsening as a served tick. A served tick's grid is built by the engine
    from the step sent (the engine does not coarsen), with
    ``rf_vectorized.generate_grid_arrays_from_bbox`` when a bbox is sent and
    ``rf_vectorized.generate_grid_arrays`` otherwise (radio #71). This reproduces both,
    including numpy's ``arange`` half-step endpoint rule, so the two ticks agree.
    """
    # Radio's /jobs/coverage worker samples at no less than 1 km
    # (``step_km = max(step_km, 1.0)`` in app._compute_prepared_coverage_grid), so a
    # finer step sent by the form is sampled at 1 km on a served tick; do the same here.
    step_km = max(float(step_km), 1.0)
    lat_km_to_deg = 1.0 / 110.574
    if bbox is not None:
        lon_start, lat_start, lon_end, lat_end = bbox
        mid_lat = (lat_start + lat_end) / 2.0
        lon_km_to_deg = 1.0 / (111.320 * np.cos(np.radians(mid_lat)) + 1e-9)
        lat_step_deg = step_km * lat_km_to_deg
        lon_step_deg = step_km * lon_km_to_deg
        lat_1d = np.arange(lat_start, lat_end + lat_step_deg * 0.5, lat_step_deg)
        lon_1d = np.arange(lon_start, lon_end + lon_step_deg * 0.5, lon_step_deg)
        lat_1d = np.clip(lat_1d, -90.0, 90.0)
        south, north = float(lat_start), float(lat_end)
    else:
        raw_lon_km_to_deg = 1.0 / (111.320 * np.cos(np.radians(center_lat)))
        # Near a pole, cap the longitude conversion at one complete world wrap.
        capped_lon_span = span_km > 0 and raw_lon_km_to_deg > 180.0 / span_km
        lon_km_to_deg = min(raw_lon_km_to_deg, 180.0 / span_km) if span_km > 0 else raw_lon_km_to_deg
        lat_start = center_lat - span_km * lat_km_to_deg
        lat_end = center_lat + span_km * lat_km_to_deg
        lon_start = center_lon - span_km * lon_km_to_deg
        lon_end = center_lon + span_km * lon_km_to_deg
        lat_step_deg = step_km * lat_km_to_deg
        lon_step_deg = step_km * lon_km_to_deg
        lat_1d = np.arange(lat_start, lat_end + lat_step_deg * 0.5, lat_step_deg)
        lon_1d = np.arange(lon_start, lon_end + lon_step_deg * 0.5, lon_step_deg)
        # Rows beyond a pole are not distinct ground points: drop them, snapping only
        # float representations of the pole itself.
        keep_lat = (lat_1d >= -90.0 - 1e-9) & (lat_1d <= 90.0 + 1e-9)
        lat_1d = np.clip(lat_1d[keep_lat], -90.0, 90.0)
        if lat_1d.size == 0:
            lat_1d = np.array([float(center_lat)])
        # The endpoints of a capped full-world span name the same meridian.
        if capped_lon_span and lon_1d.size > 1 and abs(lon_1d[-1] - lon_1d[0] - 360.0) < 1e-9:
            lon_1d = lon_1d[:-1]
        south = float(lat_start) if lat_start >= -90.0 else float(lat_1d[0])
        north = float(lat_end) if lat_end <= 90.0 else float(lat_1d[-1])
        if south > north:
            north = float(lat_1d[-1])

    bounds = {
        "west": float(lon_start),
        "south": south,
        "east": float(lon_end),
        "north": north,
        "latSteps": len(lat_1d),
        "lonSteps": len(lon_1d),
        "effectiveLatStepDeg": float(lat_step_deg),
        "effectiveLonStepDeg": float(lon_step_deg),
        "boundsSchemaVersion": BOUNDS_SCHEMA_VERSION,
        # Deprecated aliases retained for legacy consumers.
        "latStep": float(lat_step_deg),
        "lonStep": float(lon_step_deg),
    }
    return [float(v) for v in lat_1d], [float(v) for v in lon_1d], bounds


def build_na_grid(
    center_lat: float,
    center_lon: float,
    step_km: float,
    radius_km: float | None = None,
    bbox: tuple[float, float, float, float] | None = None,
    user_id: str | None = None,
    requested_step_km: float | None = None,
) -> tuple[list[dict], dict]:
    """
    Build grid with N/A values when no satellite is visible.

    Generates grid coordinates with N/A marker values for RF fields.
    Used to preserve time series continuity when no satellite meets
    minimum elevation criteria. The axes and bounds are the ones the radio
    engine samples for a served tick with the same inputs (A0 plan §7.7 item 8),
    so a served-to-N/A transition keeps the grid. Like the engine, it does not
    coarsen: the step is the one a served tick would send.

    N/A Marker Values:
        - sat_id: "NO_VISIBLE_SAT"
        - sat_lat, sat_lon: -999.0, sat_alt: -1.0
        - distance_km: -1
        - elevation_deg, azimuth_deg, off_axis_deg: -999
        - fspl, pattern_db, clutter, doppler_hz: 0
        - rx (received_power): -999
    """
    requested_for_grid = step_km if requested_step_km is None else requested_step_km
    lat_values, lon_values, bounds = _engine_coverage_axes(
        center_lat, center_lon, step_km, radius_km if radius_km else 500, bbox
    )

    points = []
    for lat in lat_values:
        for lon in lon_values:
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

    return points, _annotate_requested_spacing(bounds, step_km, requested_for_grid)


def write_point_analysis_live_csv(
    satellites: list[dict],
    ground_lat: float,
    ground_lon: float,
    time_iso: str,
    out_path: Path,
    rf_params: dict,
    append: bool = True,
    projection_keys: set[str] | None = None,
    projection_key_prefix: str | None = None,
    write: bool = True,
    result: dict | None = None,
    handover_context_by_sat_id: dict | None = None,
    clutter_tally: ClutterTally | None = None,
) -> dict | None:
    """
    Write point analysis data to CSV for live mode polling.

    Logs all visible satellites at each poll with their RF parameters.
    RF metrics are computed by the radio engine via POST /utils/point-analysis-bulk.

    Args:
        satellites: List of satellite dicts from propagate_satellite_positions()
        ground_lat: Ground station latitude in degrees
        ground_lon: Ground station longitude in degrees
        time_iso: ISO 8601 timestamp string
        out_path: Output CSV file path
        rf_params: Dict of RF parameters
        append: If True, append to existing file
    """
    _result = (
        result
        if result is not None
        else _radio_point_analysis_bulk(
            satellites,
            ground_lat,
            ground_lon,
            rf_params,
            handover_context_by_sat_id=handover_context_by_sat_id,
        )
    )
    if "error" in _result:
        return  # silently skip — error already logged by engine_client

    if not write:
        return _result

    return _write_point_analysis_csv_rows(
        _result,
        time_iso,
        out_path,
        rf_params,
        append=append,
        projection_keys=projection_keys,
        projection_key_prefix=projection_key_prefix,
        clutter_tally=clutter_tally,
    )


def _write_point_analysis_csv_rows(
    _result: dict,
    time_iso: str,
    out_path: Path,
    rf_params: dict,
    append: bool = True,
    projection_keys: set[str] | None = None,
    projection_key_prefix: str | None = None,
    clutter_tally: ClutterTally | None = None,
) -> dict:
    """Append one point-analysis result to the run CSV and its export manifest.

    Split out so a live poll computes its sample once (write=False) and writes
    the rows only after the run commit succeeds, without recomputing.
    """
    import csv as _csv

    out_path.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    # An empty file (a header write that failed) gets its header too.
    include_header = not append or not out_path.exists() or out_path.stat().st_size == 0
    with out_path.open(mode, newline="", encoding="utf-8") as f:
        writer = _csv.writer(f)
        if include_header:
            writer.writerow(["timestamp"] + _result["columns"])
        sat_id_index = _result["columns"].index("sat_id") if "sat_id" in _result["columns"] else None
        written_keys: set[str] = set()
        for raw_row, row in zip(_result["rows"], sanitize_point_csv_rows(_result["columns"], _result["rows"])):
            if projection_keys is not None and projection_key_prefix is not None and sat_id_index is not None:
                # Key on the engine's raw sat_id (as the durable projection rows do),
                # not the formula-escaped CSV cell, or a retry would not match.
                key = f"{projection_key_prefix}:{str(raw_row[sat_id_index]).strip()}:{_pointing_config_hash(rf_params)}"
                if key in projection_keys or key in written_keys:
                    continue
                written_keys.add(key)
            writer.writerow([normalize_simulation_time(time_iso)[0] or time_iso] + row)
    # Register the keys only after the file is written and closed, so a failed or
    # partial write never leaves a row marked as written.
    if projection_keys is not None:
        projection_keys.update(written_keys)
    manifest_tally = ClutterTally.from_dict(clutter_tally.to_dict() if clutter_tally else None)
    manifest_tally.merge(ClutterTally.from_dict(_result.get("clutter_counts")))
    write_export_manifest(
        out_path,
        _run_clutter_envelope_from_tally(
            rf_params.get("clutter_mode", CLUTTER_MODE_DISABLED),
            rf_params.get("clutter_percentile"),
            rf_params.get("freq_hz", 0.0),
            manifest_tally,
        ),
    )
    return _result


def _pointing_config_hash(rf_params: dict) -> str:
    # Structured point/rf/targets payload (plan §6.5): the `rf` block is the ONE
    # shared canonical earth_fixed_rf_identity_v1 (same builder as Coverage's
    # coverage_config_hash), so arbitrary transport fields cannot affect identity
    # and the three config identities cannot drift. A point-location or target
    # edit still resets the handover key.
    rf_params = rf_params or {}
    payload = {
        "schema": "earth_fixed_pointing_config_hash_v1",
        "point": {"lat": rf_params.get("point_lat"), "lon": rf_params.get("point_lon")},
        "rf": build_earth_fixed_rf_identity_v1(rf_params),
        "targets": rf_params.get("targets", []),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def _point_projection_rows(run_id: str, time_iso: str, rf_params: dict, result: dict) -> list[dict]:
    """Build durable per-satellite Point projection records before CSV output."""
    columns = result.get("columns") or []
    sat_id_index = columns.index("sat_id") if "sat_id" in columns else None
    if sat_id_index is None:
        return []
    config_hash = _pointing_config_hash(rf_params)
    # Key on the millisecond-normalized instant so two samples that are the same
    # instant but differ in sub-millisecond spelling/format resolve to one key
    # (idempotency/collision correctness), not two.
    key_time = normalize_simulation_time(time_iso)[0] or time_iso
    records = []
    for row in result.get("rows") or []:
        if sat_id_index >= len(row):
            continue
        sat_id = str(row[sat_id_index]).strip()
        if not sat_id:
            continue
        records.append(
            {
                "key": f"{run_id}:{key_time}:{sat_id}:{config_hash}",
                "time_iso": time_iso,
                "columns": columns,
                "row": row,
            }
        )
    return records


# Transition decoration and merge-local fields are not Point semantic content
# (plan §2.8, the same set as the radio engine's point_semantic_content_v1): a
# retry computed after its own commit advanced the handover state must still
# match, so these are left out of every comparison.
_POINT_SEMANTIC_EXCLUDED_COLUMNS = frozenset(
    {
        "timestamp",
        "time_iso",
        "assignment_index",
        "assignment_changed",
        "previous_serving_target_id",
        "previous_serving_target",
        "transition_type",
        "assignment_reason",
    }
)


def _canonical_point_semantic_value(value):
    """Canonical form of one Point cell for semantic comparison (as the engine's
    point_semantic_content_v1): numbers, and numeric text as the live CSV
    formats them, compare at 12 significant digits with -0.0 == 0.0 and stable
    non-finite tokens; other text compares as written."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        lowered = text.lower()
        if lowered in {"true", "false"}:
            return lowered == "true"
        try:
            number = float(text)
        except ValueError:
            return text
    else:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return str(value)
    if math.isnan(number):
        return "nan"
    if math.isinf(number):
        return "inf" if number > 0 else "-inf"
    if number == 0.0:
        return 0.0
    return float(format(number, ".12g"))


def _point_semantic_record(columns: list, row: list) -> dict:
    """The semantic content of one per-satellite Point row."""
    return {
        str(column): _canonical_point_semantic_value(row[index] if index < len(row) else None)
        for index, column in enumerate(columns)
        if str(column) not in _POINT_SEMANTIC_EXCLUDED_COLUMNS
    }


def _point_semantic_records(run_id: str, time_iso: str, rf_params: dict, result: dict) -> dict[str, dict]:
    """Per-satellite records of one Point sample, keyed by the four-part durable
    projection key (run, instant, sat_id, pointing config) -- the identity the
    R6-08 retry/collision decision is made on."""
    return {
        record["key"]: _point_semantic_record(record["columns"], record["row"])
        for record in _point_projection_rows(run_id, time_iso, rf_params, result or {})
    }


def _point_semantic_content_hash(result: dict) -> str | None:
    """Hash of a Point sample's full per-satellite semantic content (every
    column except transition decoration, canonicalized), independent of
    transport and timestamp. None for an empty sample."""
    columns = (result or {}).get("columns") or []
    rows = (result or {}).get("rows") or []
    if not columns or not rows or "sat_id" not in columns:
        return None
    sat_index = columns.index("sat_id")
    records = sorted(
        (str(row[sat_index]).strip() if sat_index < len(row) else "", _point_semantic_record(columns, row))
        for row in rows
    )
    return hashlib.sha256(json.dumps(records, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def _stored_point_semantic_records(us, run_id: str, time_iso: str, rf_params: dict) -> tuple[dict[str, dict], bool]:
    """The per-satellite Point records already accepted for this run at this
    millisecond: the durable projection rows when the run has them, and the
    rows this process accepted. Returns (records, known): known is False only
    when the durable store could not be read and this process holds no sample
    at the instant, so the caller falls back to the run's semantic hash."""
    key_time = normalize_simulation_time(time_iso)[0] or time_iso
    prefix = f"{run_id}:{key_time}:"
    records: dict[str, dict] = {}
    known = False
    if run_id:
        try:
            durable = live_source_store.retrieve_point_projection_rows(run_id)
        except Exception as exc:  # pragma: no cover - logged and degraded
            APP.logger.warning("Point retry check could not read run %s: %s", run_id, exc)
            durable = None
        if durable is not None:
            known = True
            for record in durable:
                key = record.get("key") if isinstance(record, dict) else None
                if isinstance(key, str) and key.startswith(prefix):
                    records[key] = _point_semantic_record(record.get("columns") or [], record.get("row") or [])
    for sample in us.live_point_analysis_csv_rows or []:
        sample_time = normalize_simulation_time(sample.get("time_iso"))[0]
        if sample_time != key_time:
            continue
        known = True
        for key, record in _point_semantic_records(run_id, sample["time_iso"], rf_params, sample).items():
            records.setdefault(key, record)
    # An accepted empty sample leaves no rows, so a readable store with no row
    # at this instant is itself the record of an empty sample.
    return records, known


def _classify_point_same_instant(us, run_id: str, time_iso: str, rf_params: dict, result: dict) -> str:
    """'retry' or 'collision' for a Point sample at the instant of the last
    accepted one (plan §6.5 rule 3), decided per satellite (R6-08): an exact
    retry has the same four-part keys with the same semantic content; any key
    added, missing or different is a collision."""
    current = _point_semantic_records(run_id, time_iso, rf_params, result)
    stored, known = _stored_point_semantic_records(us, run_id, time_iso, rf_params)
    if not known:
        current_hash = _point_semantic_content_hash(result) if result else None
        return "retry" if current_hash == us.last_point_analysis_semantic_hash else "collision"
    if current.keys() != stored.keys():
        return "collision"
    return "retry" if all(current[key] == stored[key] for key in current) else "collision"


def _build_point_handover_context(result: dict) -> dict:
    """Map each satellite's CURRENT accepted serving target into the prior-serving
    context to hand back on the NEXT live Point poll, so the engine evaluates
    stay/switch/idle transitions instead of independent initial selections."""
    columns = (result or {}).get("columns") or []
    try:
        sat_idx = columns.index("sat_id")
    except ValueError:
        return {}
    tgt_id_idx = columns.index("serving_target_id") if "serving_target_id" in columns else None
    tgt_label_idx = columns.index("serving_target") if "serving_target" in columns else None
    idle_idx = columns.index("beam_idle") if "beam_idle" in columns else None
    if tgt_id_idx is None:
        return {}
    context = {}
    for row in result.get("rows") or []:
        if sat_idx >= len(row) or tgt_id_idx >= len(row):
            continue
        sat_id = str(row[sat_idx]).strip()
        if not sat_id:
            continue
        # Record EVERY accepted satellite's current state, including idle beams —
        # dropping idle rows loses the fact that the prior state was idle, so the
        # next idle->assigned transition would wrongly read as "initial" instead
        # of "became_assigned" (and assigned->idle could never be "became_idle").
        context[sat_id] = {
            "previous_serving_target_id": row[tgt_id_idx] or None,
            "previous_serving_target": (
                row[tgt_label_idx] if tgt_label_idx is not None and tgt_label_idx < len(row) else None
            ),
            # The engine CSV row carries the flag as the text "true"/"false";
            # bool("false") would be True, so read the value, not its truthiness.
            "previous_beam_idle": (
                str(row[idle_idx]).strip().lower() == "true" if idle_idx is not None and idle_idx < len(row) else False
            ),
        }
    return context


# Per-satellite handover state value shape (see _build_point_handover_context).
# These three fields are the engine's prior-serving context.
_POINT_HANDOVER_STATE_FIELDS = {
    "previous_serving_target_id": (str, type(None)),
    "previous_serving_target": (str, type(None)),
    "previous_beam_idle": (bool,),
}
# Plan §6.5 per-key bookkeeping stored beside the context: the accepted sample's
# time, that satellite's semantic-content hash, and its transition metadata.
# Optional so a record persisted before these fields existed still restores.
_POINT_HANDOVER_VALUE_FIELDS = {
    "last_time": (str,),
    "last_semantic_content_hash": (str, type(None)),
    "last_transition_metadata": (dict, type(None)),
}
_POINT_TRANSITION_METADATA_FIELDS = (
    "transition_type",
    "assignment_changed",
    "previous_serving_target_id",
    "previous_serving_target",
)
# The engine's transition types (radio rf_log); a restored record naming any
# other is malformed.
_POINT_TRANSITION_TYPES = frozenset({"initial", "same_target", "target_changed", "became_assigned", "became_idle"})
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
_POINT_HANDOVER_KEY_FIELDS = ("user_or_session_id", "run_id", "pointing_config_hash", "sat_id")


def _point_handover_value_by_sat_id(result: dict, time_iso: str) -> dict:
    """The handover context for each satellite of an accepted sample, plus the
    §6.5 per-key last_time / last_semantic_content_hash / last_transition_metadata."""
    context = _build_point_handover_context(result)
    columns = (result or {}).get("columns") or []
    if not context or "sat_id" not in columns:
        return context
    sat_idx = columns.index("sat_id")
    for row in result.get("rows") or []:
        if sat_idx >= len(row):
            continue
        sat_id = str(row[sat_idx]).strip()
        if sat_id not in context:
            continue
        metadata = {}
        for field in _POINT_TRANSITION_METADATA_FIELDS:
            index = columns.index(field) if field in columns else None
            value = row[index] if index is not None and index < len(row) else None
            if field == "assignment_changed" and value is not None:
                value = str(value).strip().lower() == "true"
            elif value in ("",):
                value = None
            elif value is not None:
                # Ids and labels are text; the restore validation requires it.
                value = str(value)
            metadata[field] = value
        context[sat_id] = {
            **context[sat_id],
            # Stored as the accepted sample's own time text, matching the
            # projection rows' time_iso; every reader (the record-key validation
            # and the exact-retry overlay) normalizes it before comparing, so the
            # stored spelling need not be pre-canonicalized (R8-05: not a
            # functional defect — the canonical-equality invariant holds on read).
            "last_time": str(time_iso),
            "last_semantic_content_hash": _point_semantic_content_hash({"columns": columns, "rows": [row]}),
            "last_transition_metadata": metadata if any(v is not None for v in metadata.values()) else None,
        }
    return context


def _point_handover_scope(run_id: str | None, rf_params: dict | None) -> tuple[str, str, str]:
    """First three parts of the plan §6.5 handover key:
    (user_or_session_id, run_id, pointing_config_hash). sat_id is the fourth."""
    return (str(get_user_id() or ""), str(run_id or ""), _pointing_config_hash(rf_params or {}))


def _keyed_point_handover_state(scope: tuple[str, str, str], context_by_sat_id: dict) -> dict:
    """Key a per-satellite handover context by the full four-part key."""
    return {(*scope, sat_id): dict(state) for sat_id, state in (context_by_sat_id or {}).items()}


def _point_handover_context_for_scope(state: dict, scope: tuple[str, str, str]) -> dict | None:
    """The {sat_id: context} the engine needs, taken only from records that
    belong to this user, run and pointing configuration. Only the engine's
    prior-serving fields are sent, not the per-key bookkeeping."""
    context = {
        key[3]: {field: value[field] for field in _POINT_HANDOVER_STATE_FIELDS if field in value}
        for key, value in (state or {}).items()
        if isinstance(key, tuple) and len(key) == 4 and key[:3] == scope
    }
    return context or None


def _rekey_point_handover_state_scope(
    state: dict, old_scope: tuple[str, str, str], new_scope: tuple[str, str, str]
) -> dict:
    """Move restored legacy records onto the normalized RF scope.

    Version-1 live recordings were keyed with the Version-1 RF hash.  Loading
    them converts the RF block to Version 2 before the next poll, so retaining
    the old hash would make the restored state disappear on that poll.
    """
    return {
        (*new_scope, key[3]): value
        for key, value in (state or {}).items()
        if isinstance(key, tuple) and len(key) == 4 and key[:3] == old_scope
    }


def _serialize_point_handover_state(state: dict) -> list[dict]:
    """Persist the tuple-keyed map as a sorted array of records (REV1-02):
    a tuple dict key is not JSON-serializable."""
    records = [
        {**dict(zip(_POINT_HANDOVER_KEY_FIELDS, key)), "state": _jsonable(value)}
        for key, value in (state or {}).items()
        if isinstance(key, tuple) and len(key) == 4
    ]
    return sorted(records, key=lambda record: tuple(record[field] for field in _POINT_HANDOVER_KEY_FIELDS))


def _point_handover_record_key(record) -> tuple[str, str, str, str] | None:
    if not isinstance(record, dict):
        return None
    key = tuple(record.get(field) for field in _POINT_HANDOVER_KEY_FIELDS)
    if not all(isinstance(part, str) for part in key) or not all(key[1:]):
        return None
    state = record.get("state")
    if not isinstance(state, dict) or not set(_POINT_HANDOVER_STATE_FIELDS) <= set(state):
        return None
    if set(state) - set(_POINT_HANDOVER_STATE_FIELDS) - set(_POINT_HANDOVER_VALUE_FIELDS):
        return None
    if not all(isinstance(state[field], types) for field, types in _POINT_HANDOVER_STATE_FIELDS.items()):
        return None
    if not all(
        isinstance(state[field], types) for field, types in _POINT_HANDOVER_VALUE_FIELDS.items() if field in state
    ):
        return None
    # The §6.5 bookkeeping is checked for what it is, not only its type (R7-06):
    # a right-typed but malformed value would otherwise be installed and later
    # decide a retry or render as a transition.
    if "last_time" in state and normalize_simulation_time(state["last_time"])[0] is None:
        return None
    content_hash = state.get("last_semantic_content_hash")
    if content_hash is not None and not _SHA256_HEX.fullmatch(content_hash):
        return None
    if not _valid_point_transition_metadata(state.get("last_transition_metadata")):
        return None
    return key


def _valid_point_transition_metadata(metadata) -> bool:
    """A stored last_transition_metadata: None, or the per-satellite transition
    fields _point_handover_value_by_sat_id records, each of its own type, with
    at least one set (an all-None set is stored as None)."""
    if metadata is None:
        return True
    # Require exactly the four transition fields (all present), not just a
    # non-empty subset: the producer always writes all four, and a partial
    # record would otherwise be installed and overlaid onto an exact retry with
    # silent nulls for the missing fields (R8-05).
    if not isinstance(metadata, dict) or set(metadata) != set(_POINT_TRANSITION_METADATA_FIELDS):
        return False
    # The producer always writes a real transition enum and a real boolean for
    # every row (_point_handover_value_by_sat_id stores None only when ALL four
    # values are None, which this four-key record is not). A restored record
    # with transition_type absent/None or assignment_changed non-boolean is
    # therefore semantically impossible; reject it rather than overlay a
    # half-specified transition onto an exact retry (R9-03).
    if metadata.get("transition_type") not in _POINT_TRANSITION_TYPES:
        return False
    if not isinstance(metadata.get("assignment_changed"), bool):
        return False
    for field in ("previous_serving_target_id", "previous_serving_target"):
        if not isinstance(metadata.get(field), (str, type(None))):
            return False
    return True


def _overlay_persisted_transition_metadata(
    result: dict | None, state: dict, scope: tuple[str, str, str], time_iso: str
) -> None:
    """Give an exact same-instant retry each satellite's transition as it was
    stored when the sample was accepted (plan §6.5 rule 3, R7-06), instead of
    the one recomputed now: the handover context has since moved on to that
    sample, so a recomputation reads e.g. target_changed as same_target.
    Only records accepted at this same instant are used."""
    columns = (result or {}).get("columns") or []
    if "sat_id" not in columns:
        return
    key_time = normalize_simulation_time(time_iso)[0]
    sat_index = columns.index("sat_id")
    indices = {field: columns.index(field) for field in _POINT_TRANSITION_METADATA_FIELDS if field in columns}
    for row in result.get("rows") or []:
        if sat_index >= len(row):
            continue
        record = (state or {}).get((*scope, str(row[sat_index]).strip()))
        if not isinstance(record, dict) or normalize_simulation_time(record.get("last_time"))[0] != key_time:
            continue
        metadata = record.get("last_transition_metadata")
        if not isinstance(metadata, dict):
            continue
        for field, index in indices.items():
            if index < len(row):
                row[index] = metadata.get(field)


def _restore_point_handover_state(records, scope: tuple[str, str, str]) -> dict:
    """Rebuild the handover map from its persisted array (REV1-02 / REV2-07).

    Malformed records, records for another user/run/pointing configuration, and
    every record of a duplicated four-part key are discarded (those satellites
    restart at transition_type="initial"); unrelated valid records survive.
    The whole array is validated before anything is returned, so the caller
    installs the result in one assignment.
    """
    if not isinstance(records, list):
        return {}
    candidates: dict[tuple[str, str, str, str], dict] = {}
    seen: dict[tuple[str, str, str, str], int] = {}
    rejected = 0
    for record in records:
        key = _point_handover_record_key(record)
        if key is None or key[:3] != scope:
            rejected += 1
            continue
        seen[key] = seen.get(key, 0) + 1
        candidates[key] = dict(record["state"])
    duplicated = {key for key, count in seen.items() if count > 1}
    if rejected or duplicated:
        APP.logger.warning(
            "Point handover restore dropped %d malformed/foreign record(s) and %d duplicated key(s)",
            rejected,
            len(duplicated),
        )
    return {key: state for key, state in candidates.items() if key not in duplicated}


def _repair_point_csv_projection(
    run_id: str, stored_rows: list[dict], *, pointing_config_hash: str | None = None
) -> bool:
    """Rebuild a missing Point CSV projection from persisted RF rows; return True
    when it wrote anything.

    Rows are deduplicated on (instant, sat_id, pointing_config_hash), matching
    the durable projection key. Durable rows carry their hash in their key; the
    run's in-memory rows and the rows already in the run-scoped CSV (which has
    no hash column) belong to this run, so they carry the run's hash. Written
    rows use the canonical millisecond timestamp, like the live CSV writer.
    """
    durable_rows = live_source_store.retrieve_point_projection_rows(run_id)
    durable_hashes = {
        str(item.get("key")).rsplit(":", 1)[-1]
        for item in durable_rows
        if isinstance(item.get("key"), str) and ":" in item["key"]
    }
    run_hash = pointing_config_hash
    if run_hash is not None and durable_hashes and run_hash not in durable_hashes:
        # The run's hash should always appear in its own durable keys. If it
        # does not, do not guess: fall back to (instant, sat_id), which cannot
        # write a second copy of a row.
        APP.logger.warning("Point CSV repair for %s: run hash not among durable keys; deduping without it", run_id)
        run_hash = None

    def _row_hash(item) -> str | None:
        if run_hash is None:
            return None
        key = item.get("key")
        return key.rsplit(":", 1)[-1] if isinstance(key, str) and ":" in key else run_hash

    def _norm_ts(value):
        # The canonical millisecond instant: alternate spellings of one instant
        # match the durable projection key (keyed on the normalized instant), and
        # repaired rows are written in the same form as the live CSV writer's.
        return normalize_simulation_time(value)[0] or str(value or "")

    # Rows grouped by time in first-seen order (the run's rows, then durable
    # rows; a durable row joins its time's group), each with its hash.
    groups: dict[str, dict] = {}
    for item in stored_rows or []:
        group = groups.setdefault(
            str(item.get("time_iso")),
            {"time_iso": item.get("time_iso"), "columns": item.get("columns", []), "rows": []},
        )
        group["rows"].extend((row, run_hash) for row in item.get("rows") or [])
    for item in durable_rows:
        group = groups.setdefault(
            str(item.get("time_iso")),
            {"time_iso": item.get("time_iso"), "columns": item.get("columns", []), "rows": []},
        )
        columns = group.get("columns") or item.get("columns", [])
        row = item.get("row", [])
        row_hash = _row_hash(item)
        sat_id_index = list(columns).index("sat_id") if "sat_id" in columns else None
        if sat_id_index is not None:
            sat_id = str(row[sat_id_index]).strip() if sat_id_index < len(row) else ""
            if any(
                sat_id_index < len(other) and str(other[sat_id_index]).strip() == sat_id and other_hash == row_hash
                for other, other_hash in group["rows"]
            ):
                continue
        group["rows"].append((row, row_hash))
    entries = [
        (group["time_iso"], group.get("columns") or [], row, row_hash)
        for group in groups.values()
        for row, row_hash in group["rows"]
    ]
    if not groups:
        return False
    out_dir = resolve_run_output_dir(run_id)
    if out_dir is None:
        return False
    out_path = out_dir / "point_analysis.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    first_columns = list(next(iter(groups.values())).get("columns") or [])
    sat_id_index = first_columns.index("sat_id") if "sat_id" in first_columns else None

    if not out_path.exists():
        written: set[tuple] = set()
        with out_path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(["timestamp"] + first_columns)
            for time_iso, columns, row, row_hash in entries:
                for clean in sanitize_point_csv_rows(columns or first_columns, [row]):
                    if sat_id_index is not None:
                        identity = (
                            _norm_ts(time_iso),
                            str(clean[sat_id_index]).strip() if sat_id_index < len(clean) else "",
                            row_hash,
                        )
                        if identity in written:
                            continue
                        written.add(identity)
                    writer.writerow([_norm_ts(time_iso)] + clean)
        return True

    with out_path.open("r", newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        existing = {
            (_norm_ts(row.get("timestamp", "")), str(row.get("sat_id", "")).strip(), run_hash) for row in reader
        }
    if sat_id_index is None:
        return False
    if _rewrite_damaged_point_csv(out_path, first_columns, sat_id_index, entries, run_hash, _norm_ts):
        return True
    missing: list[list] = []
    for time_iso, columns, row, row_hash in entries:
        timestamp = str(time_iso or "")
        for clean in sanitize_point_csv_rows(columns or first_columns, [row]):
            identity = (
                _norm_ts(timestamp),
                str(clean[sat_id_index]).strip() if sat_id_index < len(clean) else "",
                row_hash,
            )
            if identity in existing:
                continue
            missing.append([_norm_ts(timestamp)] + clean)
            existing.add(identity)
    if not missing:
        # Nothing to add: the file is not opened for writing, so a complete CSV
        # that is open in another program (Excel locks it) still reads fine.
        return False
    with out_path.open("a", newline="", encoding="utf-8") as stream:
        csv.writer(stream).writerows(missing)
    return True


def _point_manifest_is_current(csv_path: Path, clutter: dict) -> bool:
    """True when the CSV's export manifest already holds exactly this content, so
    the repair can skip rewriting it (an unchanged manifest open elsewhere is
    then never a reason to refuse a read)."""
    expected = json.loads(json.dumps({"export_schema_version": EXPORT_MANIFEST_SCHEMA_VERSION, "clutter": clutter}))
    try:
        current = json.loads(export_manifest_path(csv_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return current == expected


def _repair_point_run_csv(run_id: str, point: dict, rf_params: dict) -> bool:
    """Repair a stored Point run's CSV from SQLite (rows SQLite holds but the CSV
    lacks), then refresh the CSV's export manifest from the run's stored clutter
    tally, as the live writer does on every write.

    The manifest is refreshed whenever the run's CSV exists, not only when rows
    were written: a write whose rows landed but whose manifest failed leaves no
    rows to repair, and its manifest must still be healed. The stored tally is
    the one the live writer's manifest was built from, so an up-to-date manifest
    is rewritten unchanged.

    Returns False when the CSV or manifest could not be written (e.g. it is open
    in Excel), so the caller can try again later; SQLite still holds the rows.
    Files that are already complete are only read, never rewritten.
    """
    try:
        _repair_point_csv_projection(
            run_id,
            point.get("csv_rows") or [],
            pointing_config_hash=_pointing_config_hash(rf_params),
        )
        out_dir = resolve_run_output_dir(run_id, create=False)
        if out_dir is not None and (out_dir / "point_analysis.csv").is_file():
            csv_path = out_dir / "point_analysis.csv"
            clutter = _run_clutter_envelope_from_tally(
                rf_params.get("clutter_mode", CLUTTER_MODE_DISABLED),
                rf_params.get("clutter_percentile"),
                rf_params.get("freq_hz", 0.0),
                ClutterTally.from_dict(point.get("clutter_tally")),
            )
            if not _point_manifest_is_current(csv_path, clutter):
                write_export_manifest(csv_path, clutter)
    except OSError as exc:
        APP.logger.warning("Point CSV repair for %s deferred: %s", run_id, exc)
        return False
    return True


POINT_CSV_REPAIR_PENDING_MESSAGE = (
    "This run's Point Analysis CSV is missing rows or its manifest is out of date, and it "
    "could not be fixed right now (it may be open in another program). Close it and try again."
)


def _repair_point_run_locked(run_id: str) -> bool:
    """Before anything reads a run's Point CSV (a report, the CSV or manifest
    download, a project save -- all through _snapshot_run_exports), rebuild rows
    SQLite holds but the CSV lacks (after a CSV write failure stopped the
    session, or after a restart) and heal its manifest. The user's own stored
    Point runs only.

    The caller holds point_live_session_lock, so no poll can commit between the
    read of the run and the rewrite of its CSV and manifest. Returns True when
    the files can be read (repaired, or not one of the user's stored Point runs)
    and False when the repair could not finish; raises when the run's record
    cannot be read."""
    # Read the store directly, not through _retrieve_live_run, which turns a
    # store error into "no such run": a run whose record cannot be read must
    # not be served as if it had nothing to repair.
    run = live_source_store.retrieve_run(run_id) if run_id else None
    if not run or run.get("kind") != "live_source_selection_v2":
        return True
    if run.get("analysis_mode") != "point" or str(run.get("user_id") or "") != get_user_id():
        return True
    point = run.get("point_analysis") or {}
    point_rf = point.get("rf_params")
    rf_params = _load_saved_rf_settings(point_rf, label="point_analysis.rf_params") if point_rf else {}
    return _repair_point_run_csv(run_id, point, rf_params)


def _mark_point_csv_repair_pending(run_id: str) -> None:
    try:
        _mark_point_csv_repair_needed(get_user_state(), run_id)
    except Exception as exc:
        APP.logger.warning("Could not mark Point CSV of %s for repair: %s", run_id, exc)


# Every export a run folder can hold; Save Project copies these from the run.
RUN_SCOPED_EXPORT_NAMES = (
    "point_analysis.csv",
    "coverage_grid.csv",
    "satellite_footprint.csv",
    "multibeam_footprint.csv",
)


def _snapshot_run_exports(run_id: str, csv_names, extra_names=()) -> tuple[bool, Path | None]:
    """Repair a run's Point CSV and copy the run's exports, all under one lock.

    Live polls append to a run's CSVs and replace their manifests while holding
    point_live_session_lock. Taking it here before the run is read, repairing
    from that one record, and copying each CSV with its manifest and run window
    before releasing it gives the caller files from a single generation; the
    caller then serves or copies the snapshot after the lock is released.

    Returns (True, folder) with the copies (only the files the run has), or
    (False, None) when the repair or the copy could not finish; the run then
    stays marked for repair and the caller must not serve or copy anything.
    The caller removes the folder when done.
    """
    snapshot_dir = None
    try:
        with get_user_state().point_live_session_lock:
            if _repair_point_run_locked(run_id):
                snapshot_dir = Path(tempfile.mkdtemp(prefix="astra-run-snapshot-"))
                out_dir = resolve_run_output_dir(run_id, create=False)
                if out_dir is not None and out_dir.is_dir():
                    for csv_name in csv_names:
                        src_csv = out_dir / csv_name
                        # Each file on its own: the manifest download serves a
                        # manifest even when its CSV is not there.
                        for src in (src_csv, export_manifest_path(src_csv), run_window_path(src_csv)):
                            if src.is_file():
                                shutil.copy2(str(src), str(snapshot_dir / src.name))
                    for name in extra_names:
                        if (out_dir / name).is_file():
                            shutil.copy2(str(out_dir / name), str(snapshot_dir / name))
                return True, snapshot_dir
    except Exception as exc:
        APP.logger.warning("Snapshot of run %s exports failed: %s", run_id, exc)
    if snapshot_dir is not None:
        shutil.rmtree(snapshot_dir, ignore_errors=True)
    _mark_point_csv_repair_pending(run_id)
    return False, None


def _remove_run_snapshot_after_request(snapshot_dir: Path) -> None:
    """Remove a snapshot folder when this request ends (also on an error)."""
    g.setdefault("run_export_snapshots", []).append(snapshot_dir)


@APP.teardown_request
def _remove_run_export_snapshots(_exc=None):
    for snapshot_dir in g.pop("run_export_snapshots", []):
        shutil.rmtree(snapshot_dir, ignore_errors=True)


class _RunSnapshotFile(io.BufferedReader):
    """A snapshot file that removes its snapshot folder when it is closed.

    send_file streams a file straight through to the server, which closes the
    file -- not the Flask response -- when the download ends, so the cleanup
    belongs to the file itself (and, being after the close, works on Windows).
    """

    def __init__(self, path: Path, snapshot_dir: Path):
        super().__init__(io.FileIO(str(path), "rb"))
        self._snapshot_dir = snapshot_dir

    def close(self):
        try:
            super().close()
        finally:
            shutil.rmtree(self._snapshot_dir, ignore_errors=True)


def _send_run_snapshot_file(snapshot_dir: Path, filename: str, not_found):
    """Send one file of a run snapshot as an attachment, then remove the snapshot."""
    # Backstop for a response whose body is never read: the folder also goes
    # when the request ends (a file still open then stays readable on POSIX,
    # and on Windows is removed by its own close instead).
    _remove_run_snapshot_after_request(snapshot_dir)
    path = snapshot_dir / filename
    if not path.is_file():
        return not_found
    return send_file(_RunSnapshotFile(path, snapshot_dir), as_attachment=True, download_name=filename)


def _rewrite_damaged_point_csv(
    out_path: Path, first_columns: list, sat_id_index: int, entries: list, run_hash, norm_ts
) -> bool:
    """Rewrite the run's Point CSV when a row in it is damaged; return True if it did.

    A row is damaged when it has the wrong number of fields (a write cut off part
    way) or when its (instant, sat_id) matches a sample the run holds but its values
    differ. Matching on the key alone would treat such a row as present. The file
    is rebuilt in place: good rows are kept in order, damaged ones are replaced by
    the stored sample, and missing samples are appended. A missing, cut-off or
    wrong header is damage too (rows appended under it would stay unreadable):
    the file is rebuilt from the stored samples alone, under the run's header.
    None of its old lines are kept, because without the right header a line's
    values cannot be matched to columns (a reordered header would put them
    under the wrong names); every line of a live Point run's CSV is a stored
    sample, so nothing is lost. The rebuild goes through a temporary file and
    os.replace, so a failed rewrite leaves the old file in place.
    """
    header = ["timestamp"] + [str(column) for column in first_columns]
    expected: dict[tuple, list[str]] = {}
    for time_iso, columns, row, row_hash in entries:
        for clean in sanitize_point_csv_rows(columns or first_columns, [row]):
            identity = (
                norm_ts(str(time_iso or "")),
                str(clean[sat_id_index]).strip() if sat_id_index < len(clean) else "",
                row_hash,
            )
            expected.setdefault(identity, ["" if value is None else str(value) for value in clean])
    with out_path.open("r", newline="", encoding="utf-8") as stream:
        file_rows = [line for line in csv.reader(stream) if line]
    header_damaged = not file_rows or file_rows[0] != header

    def _identity(line: list[str]) -> tuple:
        return (norm_ts(line[0]), line[1 + sat_id_index].strip(), run_hash)

    damaged = header_damaged or any(
        len(line) != len(header) or expected.get(_identity(line), line[1:]) != line[1:] for line in file_rows[1:]
    )
    if not damaged:
        return False
    rewritten = [header]
    done: set[tuple] = set()
    for line in [] if header_damaged else file_rows[1:]:
        if len(line) != len(header):
            continue  # cut off part way; the sample is written again below
        identity = _identity(line)
        if identity in expected:
            if identity in done:
                continue
            if line[1:] == expected[identity]:
                rewritten.append(line)  # a good row is kept exactly as it is
            else:
                rewritten.append([norm_ts(line[0])] + expected[identity])
            done.add(identity)
        else:
            rewritten.append(line)
    for time_iso, columns, row, row_hash in entries:
        timestamp = str(time_iso or "")
        for clean in sanitize_point_csv_rows(columns or first_columns, [row]):
            identity = (
                norm_ts(timestamp),
                str(clean[sat_id_index]).strip() if sat_id_index < len(clean) else "",
                row_hash,
            )
            if identity in done:
                continue
            rewritten.append([norm_ts(timestamp)] + clean)
            done.add(identity)
    tmp_path = out_path.with_name(out_path.name + ".repair-tmp")
    try:
        with tmp_path.open("w", newline="", encoding="utf-8") as stream:
            csv.writer(stream).writerows(rewritten)
        os.replace(tmp_path, out_path)
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
    APP.logger.warning("Point CSV %s was damaged; rewrote it from the stored samples", out_path)
    return True


def _to_float_or_none(value) -> float | None:
    try:
        if value in (None, ""):
            return None
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _validate_cn_rf_inputs(params: dict) -> list[str]:
    """Validate optional C/N RF inputs without silently clamping bad user values."""
    errors = []

    raw_noise = params.get("system_noise_temp_k")
    if raw_noise not in (None, ""):
        noise = _to_float_or_none(raw_noise)
        if noise is None or noise < 10.0 or noise > 10000.0:
            errors.append("System noise temperature must be between 10 and 10000 K.")

    raw_bandwidth_mhz = params.get("bandwidth_mhz")
    raw_bandwidth_hz = params.get("bandwidth_hz")
    if raw_bandwidth_mhz not in (None, "", "null"):
        bandwidth_mhz = _to_float_or_none(raw_bandwidth_mhz)
        if bandwidth_mhz is None or bandwidth_mhz <= 0.0:
            errors.append("Bandwidth must be greater than 0 MHz.")
    elif raw_bandwidth_hz not in (None, "", "null"):
        bandwidth_hz = _to_float_or_none(raw_bandwidth_hz)
        if bandwidth_hz is None or bandwidth_hz <= 0.0:
            errors.append("Bandwidth must be greater than 0 MHz.")

    # Keep browser-side numeric checks for their existing wording. Route
    # handlers collect shared-parser errors separately so every invalid RF
    # setting can be returned in the standard typed envelope.

    return errors


def _validate_geo_point_timing(params: dict) -> str | None:
    """Validate GEO Point Analysis timing without silently clamping the step."""
    step_s = _to_float_or_none(params.get("step_s"))
    if step_s is None or not 60.0 <= step_s <= 3600.0:
        return "GEO Point Analysis step must be between 60 and 3600 seconds."

    duration_h = _to_float_or_none(params.get("duration_h"))
    if duration_h is None or not 0.1 <= duration_h <= 48.0:
        return "GEO Point Analysis duration must be between 0.1 and 48 hours."

    total_steps = int(math.ceil(duration_h * 3600.0 / step_s))
    if total_steps > MAX_TIMESTEPS:
        return f"Too many timesteps ({total_steps}). Max: {MAX_TIMESTEPS}"
    return None


def _validate_geo_coverage_timing(params: dict) -> str | None:
    """Validate GEO Coverage timing without silently clamping the step."""
    step_s = _to_float_or_none(params.get("step_s"))
    if step_s is None or not 60.0 <= step_s <= 3600.0:
        return "GEO Coverage time step must be between 60 and 3600 seconds."
    return None


def _validate_point_ground_params(params: dict) -> str | None:
    """Validate the Point Analysis ground point before any run starts. The radio
    engine rejects an observer outside these ranges, so an out-of-range value
    gets this message instead of a failed run. An absent or blank value keeps
    the form default, as the parser below does."""
    lat = params.get("lat")
    if lat not in (None, ""):
        lat = _to_float_or_none(lat)
        if lat is None or not -90.0 <= lat <= 90.0:
            return "Point latitude must be between -90 and 90 degrees."

    lon = params.get("lon")
    if lon not in (None, ""):
        lon = _to_float_or_none(lon)
        if lon is None or not -180.0 <= lon <= 180.0:
            return "Point longitude must be between -180 and 180 degrees."
    return None


def _validate_analysis_min_elevation(params: dict, analysis_mode: str) -> str | None:
    """Validate the Analysis "Min Elevation (deg)" (min_el_deg) before a run.

    It is the run's one elevation mask (issue #131): satellite visibility, and
    Earth-fixed target assignment. An invalid value is rejected with the same
    message as the CLI (cli_config.analysis_min_elevation), not clamped; a
    missing or blank value keeps the 10 deg default.
    """
    try:
        analysis_min_elevation(params.get("min_el_deg"), f"analysis.{analysis_mode}.min_el")
    except ValueError as exc:
        return str(exc)
    return None


def _validate_fixed_satellite_params(params: dict) -> str | None:
    """Validate fixed-satellite coordinates before Point Analysis or Footprint."""
    lat = _to_float_or_none(params.get("fixed_sat_lat", 0.0))
    if lat is None or not -90.0 <= lat <= 90.0:
        return "Fixed satellite latitude must be between -90 and 90 degrees."

    lon = _to_float_or_none(params.get("fixed_sat_lon", 0.0))
    if lon is None or not -180.0 <= lon <= 180.0:
        return "Fixed satellite longitude must be between -180 and 180 degrees."

    alt_km = _to_float_or_none(params.get("fixed_sat_alt_km", 500.0))
    if alt_km is None or not 100.0 <= alt_km <= 40000.0:
        return "Fixed satellite altitude must be between 100 and 40000 km."
    return None


def _reject_invalid_cn_rf_inputs(params: dict):
    try:
        parsed = parse_rf_params(params, collect_errors=True)
    except ClutterConfigError:
        # The established clutter handler remains responsible for this
        # separate legacy validation contract.
        parsed = None
    if isinstance(parsed, dict):
        codes = parsed.get("parser_errors", [])
        if codes:
            return jsonify(request_validation_error_envelope(codes)), 422

    errors = _validate_cn_rf_inputs(params)
    if not errors:
        return None
    return (
        jsonify(
            {
                "error": "Invalid RF parameters",
                "detail": " ".join(errors),
                "errors": errors,
            }
        ),
        400,
    )


def _attach_footprint_cn_metrics(footprints: list[dict], rf_params: dict) -> None:
    """Attach C/N metrics to footprint rows from the nadir received power."""
    system_noise_temp_k = _to_float_or_none(rf_params.get("system_noise_temp_k"))
    rx_gain_dbi = _to_float_or_none(rf_params.get("rx_gain_dbi"))
    bandwidth_hz = _to_float_or_none(rf_params.get("bandwidth_hz"))
    if system_noise_temp_k is None or system_noise_temp_k <= 0:
        return

    g_over_t = None
    if rx_gain_dbi is not None:
        g_over_t = rx_gain_dbi - 10.0 * math.log10(system_noise_temp_k)

    for fp in footprints:
        rx_power_dbm = _to_float_or_none(fp.get("nadir_rx_power_dbm"))
        if rx_power_dbm is None:
            continue
        carrier_dbw = rx_power_dbm - 30.0
        cn0_db_hz = carrier_dbw + 228.6 - 10.0 * math.log10(system_noise_temp_k)
        fp["cn0_db_hz"] = cn0_db_hz
        fp["cn_db"] = cn0_db_hz - 10.0 * math.log10(bandwidth_hz) if bandwidth_hz and bandwidth_hz > 0 else None
        fp["g_over_t_db_per_k"] = g_over_t


def _median_satellite_altitude_km(satellites: list[dict]) -> float | None:
    alts = []
    for sat in satellites or []:
        alt = _to_float_or_none(sat.get("alt_km"))
        if alt is not None:
            alts.append(alt)
    if not alts:
        return None
    alts.sort()
    mid = len(alts) // 2
    if len(alts) % 2:
        return alts[mid]
    return (alts[mid - 1] + alts[mid]) / 2.0


def _footprint_threshold_default_dbm(const_mode: str, satellites: list[dict] | None = None) -> float:
    """Default GEO-like footprint threshold without treating fixed-GEO as GEO mode."""
    if const_mode == "geo":
        return -115.0
    if const_mode == "live":
        median_alt_km = _median_satellite_altitude_km(satellites or [])
        if median_alt_km is not None and median_alt_km > 30000.0:
            return -115.0
    return -110.0


def _footprint_threshold_is_explicit(params) -> bool:
    """Whether the request's footprint threshold was chosen by the user.

    The form field is required, so its mere presence says nothing: the browser
    sends rx_power_threshold_explicit=1 only when the user typed the value or a
    saved project recorded it as user-set. Otherwise the server's default
    applies -- including the Live GEO altitude rule, which needs the
    satellites and so can only run here. API callers that predate the flag
    keep the old meaning: a non-blank value is explicit.
    """
    flag = params.get("rx_power_threshold_explicit")
    if flag is not None:
        # The form sends exactly "1" or "0"; anything else is "not chosen".
        return str(flag).strip() == "1"
    return str(params.get("rx_power_threshold_dbm", "")).strip() != ""


def _footprint_missing_sats(footprints: list[dict]) -> tuple[set, set]:
    """(all satellite ids, ids with no footprint at any of the given timesteps)."""
    sats = {fp.get("sat_id") for fp in footprints or []}
    covered = {fp.get("sat_id") for fp in footprints or [] if fp.get("has_footprint")}
    return sats, sats - covered


def _footprint_warning_key(footprints: list[dict], threshold_dbm: float):
    """What a warning is about, without its drifting best-nadir figure.

    The live poll logs a warning only when this changes, so a satellite whose
    nadir power moves by a hundredth of a dB each poll does not re-log it.
    """
    sats, missing = _footprint_missing_sats(footprints)
    if not missing:
        return None
    return (missing == sats, frozenset(missing), round(float(threshold_dbm), 1))


def _footprint_no_coverage_warning(
    footprints: list[dict], threshold_dbm: float, *, single_timestep: bool = False
) -> str | None:
    """Explain an all- or partly-empty footprint result, or None.

    Satellites are counted by id across every timestep given, so a satellite
    that reaches the threshold at any time counts as covered. A partial
    result matters for mixed fleets (GEO with LEO under one threshold), where
    the GEO satellites can silently have no footprint at all. A live poll
    passes one timestep, so its partial wording says "now", not "never".
    """
    if not footprints:
        return None
    sats, missing = _footprint_missing_sats(footprints)
    if not missing:
        return None
    powers = [_to_float_or_none(fp.get("nadir_rx_power_dbm")) for fp in footprints if fp.get("sat_id") in missing]
    best = max((p for p in powers if p is not None), default=None)
    best_text = f" (best nadir {best:.2f} dBm)" if best is not None else ""
    advice = "lower the threshold or raise EIRP / Rx gain."
    if missing == sats:
        return f"No satellite reaches {threshold_dbm:.1f} dBm{best_text}; {advice}"
    verb = "are below" if single_timestep else "never reach"
    return f"{len(missing)} of {len(sats)} satellites {verb} {threshold_dbm:.1f} dBm{best_text}; {advice}"


def _footprint_timesteps_no_coverage_warning(timesteps: list[dict], threshold_dbm: float) -> str | None:
    footprints = [fp for ts in timesteps or [] for fp in ts.get("footprints", [])]
    return _footprint_no_coverage_warning(footprints, threshold_dbm)


def summarize_point_cn_metrics(columns: list[str] | None, rows: list[list] | None) -> dict:
    """Summarize point-analysis C/N columns for the viewer overlay."""
    if not columns or not rows:
        return {}
    metrics = {}
    for key in ("cn0_db_hz", "cn_db", "g_over_t_db_per_k"):
        if key not in columns:
            metrics[key] = None
            continue
        idx = columns.index(key)
        values = []
        for row in rows:
            if idx < len(row):
                value = _to_float_or_none(row[idx])
                if value is not None:
                    values.append(value)
        metrics[key] = (
            {"min": min(values), "mean": sum(values) / len(values), "max": max(values), "count": len(values)}
            if values
            else None
        )
    return metrics


def summarize_point_assignments(columns: list[str] | None, rows: list[list] | None) -> dict:
    """Return the first earth-fixed assignment metadata row for each satellite."""
    if not columns or not rows or "sat_id" not in columns or "serving_target_id" not in columns:
        return {}
    indices = {
        name: columns.index(name)
        for name in (
            "sat_id",
            "serving_target_id",
            "serving_target",
            "steering_deg",
            "in_field_of_regard",
            "beam_idle",
            "assignment_changed",
            "previous_serving_target",
            "assignment_reason",
        )
        if name in columns
    }
    assignments = {}
    for row in rows:
        sat_id = str(row[indices["sat_id"]]).strip() if indices["sat_id"] < len(row) else ""
        if not sat_id or sat_id in assignments:
            continue
        assignments[sat_id] = {
            key: row[index] if index < len(row) else None for key, index in indices.items() if key != "sat_id"
        }
    return assignments


def _build_point_assignment_series(columns: list[str] | None, rows: list[list] | None) -> dict[str, list[list]]:
    """Build compact per-satellite assignment rows for clock-synced labels."""
    if not columns or not rows or "timestamp" not in columns or "sat_id" not in columns:
        return {}
    assignment_fields = ("serving_target_id", "serving_target", "steering_deg", "beam_idle")
    indices = {name: columns.index(name) for name in assignment_fields if name in columns}
    if not indices:
        return {}
    ts_idx, sat_idx = columns.index("timestamp"), columns.index("sat_id")
    series: dict[str, list[list]] = {}
    for row in rows:
        if max(ts_idx, sat_idx, *indices.values()) >= len(row):
            continue
        sat_id, timestamp = str(row[sat_idx]).strip(), str(row[ts_idx])
        if not sat_id or not timestamp:
            continue
        steering = _to_float_or_none(row[indices["steering_deg"]]) if "steering_deg" in indices else None
        if steering is not None:
            steering = round(steering, 2)
        series.setdefault(sat_id, []).append([
            timestamp,
            row[indices["serving_target_id"]] if "serving_target_id" in indices else None,
            row[indices["serving_target"]] if "serving_target" in indices else None,
            steering,
            row[indices["beam_idle"]] if "beam_idle" in indices else None,
        ])
    for entries in series.values():
        entries.sort(key=lambda item: item[0])
    return series


def _build_rx_power_series(columns: list[str] | None, rows: list[list] | None) -> dict[str, list[list]]:
    """Build per-satellite [timestamp, rx_dbm] series from point-analysis CSV rows."""
    if not columns or not rows:
        return {}
    try:
        ts_idx = columns.index("timestamp")
        sat_idx = columns.index("sat_id")
        rx_idx = columns.index("received_power_dbm")
    except ValueError:
        return {}
    series: dict[str, list[list]] = {}
    for row in rows:
        if max(ts_idx, sat_idx, rx_idx) >= len(row):
            continue
        sat_id = str(row[sat_idx]).strip()
        ts = str(row[ts_idx])
        rx = _to_float_or_none(row[rx_idx])
        if rx is None:
            continue
        series.setdefault(sat_id, []).append([ts, rx])
    for sat_id in series:
        series[sat_id].sort(key=lambda item: item[0])
    return series


def _rx_power_series_from_result(result: dict | None) -> dict[str, list[list]]:
    """rx power series from a radio-engine RF-log result, {} for an error result."""
    if not isinstance(result, dict) or "columns" not in result:
        return {}
    return _build_rx_power_series(result.get("columns"), result.get("rows"))


def _extract_satellite_rx_map(columns: list[str] | None, rows: list[list] | None) -> dict[str, float]:
    """Map satellite id to received power (dBm) for a single poll snapshot."""
    if not columns or not rows:
        return {}
    try:
        sat_idx = columns.index("sat_id")
        rx_idx = columns.index("received_power_dbm")
    except ValueError:
        return {}
    rx_map: dict[str, float] = {}
    for row in rows:
        if max(sat_idx, rx_idx) >= len(row):
            continue
        sat_id = str(row[sat_idx])
        rx = _to_float_or_none(row[rx_idx])
        if rx is not None:
            rx_map[sat_id] = rx
    return rx_map


def _filter_country_grid_points(grid: list[dict], boundary: dict | None) -> list[dict]:
    """Keep rectangular country/city grid samples inside the loaded boundary.

    Builds the shape from `boundary` on every call, so it is for one-off use
    (tests, sweep_presets.py). Run code goes through _preset_csv_timesteps(),
    which builds the shape once per preset. Returns the grid unchanged when no
    shape can be built or the containment test fails.
    """
    if not boundary or not grid:
        return grid
    shape = preset_boundary_shape(boundary)
    if shape is None:
        return grid
    try:
        return points_inside_preset_shape(grid, shape)
    except Exception:
        return grid


# Prepared preset shapes, keyed by boundaries dir + preset. The boundary files
# do not change while the process runs, and building a shape costs up to ~3 s
# (London), so /globe and /poll build each preset's shape once instead of once
# per timestep or per poll (PR #101 review, P2-1). Bounded because a large
# state's shape holds its whole boundary.
_PRESET_SHAPE_CACHE: OrderedDict[tuple, object] = OrderedDict()
_PRESET_SHAPE_CACHE_LOCK = threading.Lock()
_PRESET_SHAPE_CACHE_MAX = 16


def _preset_key(preset_type: str | None, country: str | None, state: str | None, city: str | None) -> tuple | None:
    """The preset that load_city_boundary()/load_country_boundary() is asked
    for, in the same form and with the same precedence as /globe and /poll
    (a city preset needs a city; otherwise the country/state is used); None
    when the run has no preset boundary."""
    if str(preset_type or "country").lower() == "city" and city:
        return ("city", str(city))
    if not country:
        return None
    return ("country", str(country), str(state) if state else "")


def _preset_label(preset_type: str | None, country: str | None, state: str | None, city: str | None) -> str:
    key = _preset_key(preset_type, country, state, city)
    if key is None:
        return "preset"
    if key[0] == "city":
        return _city_preset_label(key[1]) or key[1]
    name = COUNTRY_DISPLAY_NAMES.get(key[1], key[1].replace("_", " ").title())
    return f"{key[2].replace('_', ' ').title()}, {name}" if key[2] else name


def _load_preset_boundary(preset_type, country, state, city) -> dict | None:
    key = _preset_key(preset_type, country, state, city)
    if key is None:
        return None
    if key[0] == "city":
        return load_city_boundary(key[1], BOUNDARIES_DIR, lambda _msg: None)
    return load_country_boundary(key[1], BOUNDARIES_DIR, lambda _msg: None, state_code=key[2] or None)


def _preset_boundary_shape(preset_type, country, state, city, boundary: dict | None = None):
    """The cached prepared shape for a preset, or None if the preset has no
    boundary or no usable shape. `boundary` is the already-loaded boundary
    when the caller has one; on a cache miss without it the file is loaded
    here. Never raises."""
    key = _preset_key(preset_type, country, state, city)
    if key is None:
        return None
    cache_key = (str(BOUNDARIES_DIR), *key)
    with _PRESET_SHAPE_CACHE_LOCK:
        if cache_key in _PRESET_SHAPE_CACHE:
            _PRESET_SHAPE_CACHE.move_to_end(cache_key)
            return _PRESET_SHAPE_CACHE[cache_key]
    try:
        if boundary is None:
            boundary = _load_preset_boundary(preset_type, country, state, city)
        shape = preset_boundary_shape(boundary)
    except Exception:
        APP.logger.exception("Could not build the boundary shape for preset %s", key)
        return None
    if shape is not None:
        with _PRESET_SHAPE_CACHE_LOCK:
            _PRESET_SHAPE_CACHE[cache_key] = shape
            _PRESET_SHAPE_CACHE.move_to_end(cache_key)
            while len(_PRESET_SHAPE_CACHE) > _PRESET_SHAPE_CACHE_MAX:
                _PRESET_SHAPE_CACHE.popitem(last=False)
    return shape


def _preset_csv_timesteps(
    timesteps: list[dict],
    boundary: dict | None,
    preset: tuple,
    *,
    step_km: float | None = None,
    warn=None,
) -> tuple[list[dict], int]:
    """The timesteps a country/state/city preset run writes to its CSV, and
    the number of rows they hold.

    Only the CSV copy is filtered to the boundary; the timesteps passed in
    keep the full row-major grid that the heatmap, /timestep/<idx> and
    replay.json need. With no boundary (polygon mode, or no preset) the
    timesteps are returned as they are. `preset` is
    (preset_type, country, state, city).
    """
    if not boundary:
        return timesteps, sum(len(ts.get("grid") or []) for ts in timesteps)
    shape = _preset_boundary_shape(*preset, boundary=boundary)
    return filter_preset_csv_timesteps(
        timesteps,
        shape,
        label=_preset_label(*preset),
        step_km=step_km,
        warn=warn,
    )


def _valid_coverage_assignment_record(record: dict, pointing_mode: str) -> bool:
    """Validate assignment-table semantics before replay or merge dereference."""
    if record.get("pointing_mode") != pointing_mode:
        return False
    if not isinstance(record.get("beam_idle"), bool):
        return False
    if pointing_mode == "nadir":
        return (
            record["beam_idle"] is False
            and record.get("beam_idle_reason") in (None, "")
            and record.get("serving_target_id") is None
            and record.get("serving_target") is None
            and record.get("serving_target_index") is None
            and record.get("target_lat") is None
            and record.get("target_lon") is None
            and record.get("target_alt_km") is None
            and record.get("steering_deg") == 0.0
            and record.get("target_elevation_deg") is None
            and record.get("in_field_of_regard") is None
        )
    if record["beam_idle"]:
        return (
            record.get("beam_idle_reason")
            in {
                "no_targets_configured",
                "no_reachable_target",
                "outside_steering_limit",
                "below_elevation_mask",
                "no_finite_cn_score",
            }
            and record.get("serving_target_id") is None
            and record.get("serving_target") is None
            and record.get("serving_target_index") is None
            and record.get("target_lat") is None
            and record.get("target_lon") is None
            and record.get("target_alt_km") is None
            and record.get("steering_deg") is None
            and record.get("target_elevation_deg") is None
            and record.get("in_field_of_regard") is False
        )
    numeric_fields = (
        "target_lat",
        "target_lon",
        "target_alt_km",
        "target_x_km",
        "target_y_km",
        "target_z_km",
        "steering_deg",
        "target_elevation_deg",
    )
    return (
        isinstance(record.get("serving_target_id"), str)
        and bool(record["serving_target_id"].strip())
        # Require the display label too (part of the v2 serving row schema).
        and isinstance(record.get("serving_target"), str)
        and bool(record["serving_target"].strip())
        # Exclude bool for the index (isinstance(True, int) is True in Python),
        # mirroring the assignment_index guard in the merge loop.
        and not isinstance(record.get("serving_target_index"), bool)
        and isinstance(record.get("serving_target_index"), int)
        and record.get("serving_target_index") >= 0
        and record.get("beam_idle_reason") in (None, "")
        and record.get("in_field_of_regard") is True
        # Finite geodetic AND ECEF coordinates plus steering/elevation.
        and all(
            isinstance(record.get(field), (int, float))
            and not isinstance(record.get(field), bool)
            and math.isfinite(float(record[field]))
            for field in numeric_fields
        )
    )


# Plan §5.4: envelope identity keys a chunk may carry (presence AND value must
# match across a merge), transport/cache fields that are never content, and the
# serving fields every covered grid cell must carry and agree on.
_COVERAGE_ENVELOPE_IDENTITY_KEYS = frozenset({"run_id", "project_result_id", "saved_result_id"})
_COVERAGE_TRANSPORT_FIELDS = frozenset(
    {"chunk_id", "source_chunk_id", "poll_id", "cache_key", "run_id", "user_or_session_id", "sequence", "seq"}
)
_COVERAGE_COVERED_SERVING_KEYS = (
    "sat_id",
    "serving_target_id",
    "serving_target",
    "serving_target_index",
    "target_lat",
    "target_lon",
    "target_alt_km",
    "steering_deg",
    "target_elevation_deg",
)
# Every field the engine (rf_vectorized.build_coverage_grid_multi_sat) nulls on
# a cell with no serving satellite: the satellite, the serving target and every
# link/PFD value. A stored or merged no-serving cell must carry none of them.
_COVERAGE_NO_SERVING_NULL_KEYS = (
    "sat_id",
    "sat_lat",
    "sat_lon",
    "sat_alt",
    "distance_km",
    "elevation_deg",
    "azimuth_deg",
    "off_axis_deg",
    "fspl",
    "pattern_db",
    "rx_dbm",
    "cn0_db_hz",
    "cn_db",
    "eb_n0_db",
    "ber",
    "ber_coded",
    "doppler_hz",
    # Modulation, code rate, and symbol rate are RF settings, not link
    # results.  The engine deliberately keeps them on an uncovered link-on
    # cell (Fixed modulation and B are still meaningful).  Only the MCS
    # result fields must be absent without a serving satellite.
    "mcs_index",
    "peak_data_rate_bps",
    "atm_total_db",
    "atm_rain_db",
    "atm_gas_db",
    "atm_cloud_db",
    "atm_scint_db",
    "serving_sat_pfd_dbw_m2",
    "pfd_atm_dbw_m2",
    "pfd_ref_dbw_m2",
    "pfd_limit_dbw_m2",
    "pfd_margin_db",
    "serving_target_id",
    "serving_target",
    "serving_target_index",
    "target_lat",
    "target_lon",
    "target_alt_km",
    "steering_deg",
    "target_elevation_deg",
    "in_field_of_regard",
)
_COVERAGE_GEO_FIELDS = frozenset(
    {
        "lat",
        "lon",
        "grid_lat",
        "grid_lon",
        "sat_lat",
        "sat_lon",
        "target_lat",
        "target_lon",
        "west",
        "south",
        "east",
        "north",
        "latStep",
        "lonStep",
        "effectiveLatStepDeg",
        "effectiveLonStepDeg",
    }
)
_COVERAGE_LINK_SUFFIXES = ("_db", "_dbm", "_dbw_m2", "_db_hz", "_db_per_k", "_bps", "_baud")
_COVERAGE_LINK_FIELDS = frozenset({"rx_dbm", "rx", "fspl", "clutter"})


class _NonFiniteMergeValue(ValueError):
    pass


def _coverage_merge_equality_value(key, value):
    """Merge-output quantization for equality only (plan §5.4): -0.0 == 0.0,
    non-finite rejected, angular/geographic 9 dp, dB/link/rate 6 dp, other
    computed floats 9 significant digits. Output rows keep their values."""
    if isinstance(value, dict):
        return {
            k: _coverage_merge_equality_value(k, v) for k, v in value.items() if k not in _COVERAGE_TRANSPORT_FIELDS
        }
    if isinstance(value, (list, tuple)):
        return [_coverage_merge_equality_value(key, item) for item in value]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return value
    number = float(value)
    if not math.isfinite(number):
        raise _NonFiniteMergeValue(key)
    if number == 0.0:
        return 0.0
    name = str(key)
    if name in _COVERAGE_GEO_FIELDS or name.endswith("_deg"):
        return round(number, 9)
    if name in _COVERAGE_LINK_FIELDS or name.endswith(_COVERAGE_LINK_SUFFIXES):
        return round(number, 6)
    return float(format(number, ".9g"))


def _coverage_envelope_identity(raw: dict) -> tuple | None:
    """Allowlisted envelope identity of a chunk (run_id / project_result_id /
    saved_result_id), read from a nested envelope_identity and from the chunk's
    top level, where a source payload carries them. None when a value is
    malformed, a nested key is outside the allowlist, or the two places disagree."""
    envelope = raw.get("envelope_identity")
    if envelope is not None and (not isinstance(envelope, dict) or set(envelope) - _COVERAGE_ENVELOPE_IDENTITY_KEYS):
        return None
    values = dict(envelope or {})
    for key in _COVERAGE_ENVELOPE_IDENTITY_KEYS:
        if raw.get(key) is None:
            continue
        if key in values and values[key] != raw[key]:
            return None
        values[key] = raw[key]
    normalized = []
    for key in sorted(values):
        value = values[key]
        if not isinstance(value, str) or not value.strip():
            return None
        normalized.append((key, value.strip()))
    return tuple(normalized)


# Plan §5.4 merge-input sources, each with its own named adapter below.
COVERAGE_CHUNK_SOURCE_KINDS = ("engine", "ui_temporal", "live_poll", "replay")
# Every key of a normalized CoverageMergeChunkV2 (plan §5.4).
_COVERAGE_MERGE_CHUNK_KEYS = frozenset(
    {
        "source_kind",
        "chunk_id",
        "source_chunk_id",
        "result_schema_version",
        "coverage_config_hash",
        "coverage_result_id",
        "coverage_time",
        "coverage_time_instant",
        "pointing_mode",
        "grid_points",
        "assignment_table",
        "bounds",
        "satellite_order",
        "envelope_identity",
        "summary",
    }
)
_COVERAGE_MERGE_SUMMARY_KEYS = ("num_points", "rx_power_min_dbm", "rx_power_max_dbm", "rx_power_mean_dbm")


class CoverageMergeError(ValueError):
    """A Coverage chunk or series that cannot be merged; carries registry codes."""

    def __init__(self, codes: list[str]):
        super().__init__(codes[0] if codes else "conflicting_coverage_assignment_chunk")
        self.codes = list(codes) or ["conflicting_coverage_assignment_chunk"]


def _merge_chunk_time(raw: dict) -> tuple[str, _dt.datetime]:
    """A v2 chunk's canonical coverage_time and its millisecond instant. A new
    v2 chunk must carry coverage_time itself (plan §5.4): time_iso/timestamp
    are not read in its place."""
    value = raw.get("coverage_time")
    instant, error = parse_simulation_time_instant(value)
    if error or instant is None:
        raise CoverageMergeError(["coverage_time_invalid"])
    return normalize_simulation_time(value)[0], instant


def _merge_chunk_identity(raw: dict) -> dict:
    identity = _coverage_envelope_identity(raw)
    if identity is None:
        raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
    return dict(identity)


def _merge_chunk_list(value) -> list:
    if not isinstance(value, list):
        raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
    return value


def coverage_merge_chunk_from_engine(raw: dict, *, source_chunk_id: str | None = None) -> dict:
    """CoverageMergeChunkV2 from a radio /jobs/coverage result (plan §5.4).

    The grid is the top-level `points` (or the nested `coverage.grid_points`;
    when both are given they must be the same list), the assignment table is
    `coverage.assignment_table` (or a top-level `assignment_table`; again both
    must agree), and `satellite_order`, `bounds`, `coverage_time` and the
    identity come from the top level. A `grid` key is a stored-timestep alias
    and is refused here rather than guessed at. Container shapes only: the
    merge validates every row."""
    if not isinstance(raw, dict) or "grid" in raw:
        raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
    nested = raw.get("coverage")
    if nested is not None and not isinstance(nested, dict):
        raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
    nested = nested or {}

    def _one(top_key: str, nested_key: str):
        top, inner = raw.get(top_key), nested.get(nested_key)
        if top is not None and inner is not None and top is not inner and top != inner:
            raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
        return _merge_chunk_list(top if top is not None else inner)

    canonical_time, instant = _merge_chunk_time(raw)
    schema_version = raw.get("result_schema_version", nested.get("result_schema_version"))
    summary_source = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
    return {
        "source_kind": "engine",
        "chunk_id": None,
        "source_chunk_id": source_chunk_id,
        "result_schema_version": schema_version,
        "coverage_config_hash": raw.get("coverage_config_hash"),
        "coverage_result_id": raw.get("coverage_result_id"),
        "coverage_time": canonical_time,
        "coverage_time_instant": instant,
        "pointing_mode": raw.get("pointing_mode"),
        "grid_points": _one("points", "grid_points"),
        "assignment_table": _one("assignment_table", "assignment_table"),
        "bounds": raw.get("bounds"),
        "satellite_order": raw.get("satellite_order"),
        "envelope_identity": _merge_chunk_identity(raw),
        "summary": {key: raw[key] if key in raw else summary_source.get(key) for key in _COVERAGE_MERGE_SUMMARY_KEYS},
    }


def coverage_merge_chunk_from_timestep(raw: dict, source_kind: str, *, source_chunk_id: str | None = None) -> dict:
    """CoverageMergeChunkV2 from a stored Coverage timestep (plan §5.4): a UI
    temporal timestep, a live poll's accumulated timestep, or a replay /
    save / load timestep. All three store the grid as top-level `grid` beside
    `assignment_table`, `satellite_order`, `bounds`, `coverage_time` and the
    identity; `satellites` stays on the timestep. A top-level `points` (in a
    browser payload, satellite positions) or a nested engine `coverage`
    block is a mixed alias and is refused. The count and RF summaries are not
    stored per timestep, so they are None, never synthesized."""
    if source_kind not in {"ui_temporal", "live_poll", "replay"}:
        raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
    if not isinstance(raw, dict) or "points" in raw or "coverage" in raw:
        raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
    canonical_time, instant = _merge_chunk_time(raw)
    return {
        "source_kind": source_kind,
        "chunk_id": None,
        "source_chunk_id": source_chunk_id,
        "result_schema_version": raw.get("result_schema_version"),
        "coverage_config_hash": raw.get("coverage_config_hash"),
        "coverage_result_id": raw.get("coverage_result_id"),
        "coverage_time": canonical_time,
        "coverage_time_instant": instant,
        "pointing_mode": raw.get("pointing_mode"),
        "grid_points": _merge_chunk_list(raw.get("grid")),
        "assignment_table": _merge_chunk_list(raw.get("assignment_table")),
        "bounds": raw.get("bounds"),
        "satellite_order": raw.get("satellite_order"),
        "envelope_identity": _merge_chunk_identity(raw),
        "summary": dict.fromkeys(_COVERAGE_MERGE_SUMMARY_KEYS),
    }


def adapt_coverage_merge_chunks(sources: list[tuple[str, dict]]) -> list[dict]:
    """Adapt (source_kind, raw) pairs to CoverageMergeChunkV2 and give each a
    merge-local chunk_id from its position in the input (plan §5.4). A
    source's own job / poll / segment id is kept only as source_chunk_id:
    it may be missing or repeated after save/load, so it never keys a remap."""
    chunks = []
    for index, source in enumerate(sources or []):
        if not isinstance(source, (tuple, list)) or len(source) != 2:
            raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
        kind, raw = source
        source_id = raw.get("chunk_id") if isinstance(raw, dict) and isinstance(raw.get("chunk_id"), str) else None
        if kind == "engine":
            chunk = coverage_merge_chunk_from_engine(raw, source_chunk_id=source_id)
        elif (
            kind == "replay" and isinstance(raw, dict) and ("points" in raw or "coverage" in raw) and "grid" not in raw
        ):
            # The plan's adapter table permits a replay row to be in engine-result
            # shape (top-level points / nested coverage) as well as stored-timestep
            # shape; dispatch an engine-shaped imported replay to the engine
            # adapter. A row mixing grid WITH engine aliases still falls to the
            # timestep adapter, which refuses it as a mixed alias (R8-04).
            chunk = coverage_merge_chunk_from_engine(raw, source_chunk_id=source_id)
        else:
            chunk = coverage_merge_chunk_from_timestep(raw, kind, source_chunk_id=source_id)
        chunk["chunk_id"] = f"merge-chunk-{index:06d}"
        chunks.append(chunk)
    return chunks


def merge_coverage_sources(sources: list[tuple[str, dict]]) -> tuple[dict | None, list[str]]:
    """Adapt each (source_kind, raw) and merge them: the one entry point for
    callers holding engine results or stored timesteps."""
    try:
        chunks = adapt_coverage_merge_chunks(sources)
    except CoverageMergeError as exc:
        return None, exc.codes
    return merge_coverage_assignment_chunks(chunks)


def coverage_assignment_merge_error_envelope(codes: list[str]) -> dict:
    """The stored-result merge failure envelope (plan §5.4), distinct from a
    request_validation_failed: the stored results disagree, the request did not."""
    unique = list(dict.fromkeys(codes or ["conflicting_coverage_assignment_chunk"]))
    return {"error": "coverage_assignment_merge_failed", "errors": [validation_error_detail(code) for code in unique]}


@APP.errorhandler(CoverageMergeError)
def handle_coverage_merge_error(exc):
    # A producer whose results do not merge (e.g. polygon components that
    # disagree) answers with the merge envelope, never a partial table.
    return jsonify(coverage_assignment_merge_error_envelope(exc.codes)), 500


def _contains_non_finite(value) -> bool:
    """Whether a stored row holds a number the merge cannot compare: NaN, an
    infinity, or an integer beyond the double range. The same values
    _coverage_merge_equality_value() refuses, found without building the
    canonical copy it builds (that copy was most of a large merge's time)."""
    kind = type(value)
    if kind is float:
        return not math.isfinite(value)
    if kind is int:
        return abs(value) > sys.float_info.max
    if kind is dict:
        return any(_contains_non_finite(item) for item in value.values())
    if kind is list or kind is tuple:
        return any(_contains_non_finite(item) for item in value)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return not math.isfinite(float(value))
    except OverflowError:
        return True


def _normalized_merge_chunk(chunk) -> bool:
    return (
        isinstance(chunk, dict)
        and set(chunk) == _COVERAGE_MERGE_CHUNK_KEYS
        and chunk["source_kind"] in COVERAGE_CHUNK_SOURCE_KINDS
        and isinstance(chunk["chunk_id"], str)
        and bool(chunk["chunk_id"])
        and isinstance(chunk["envelope_identity"], dict)
        and isinstance(chunk["summary"], dict)
        and set(chunk["summary"]) == set(_COVERAGE_MERGE_SUMMARY_KEYS)
    )


def merge_coverage_assignment_chunks(chunks: list[dict]) -> tuple[dict | None, list[str]]:
    """Merge normalized CoverageMergeChunkV2 chunks (plan §5.4) by time,
    assignment, and grid cell. The only input is the adapters' normalized
    shape (adapt_coverage_merge_chunks / merge_coverage_sources); a raw engine
    result or stored timestep is refused, so no source alias is guessed here."""
    if not isinstance(chunks, list) or not chunks:
        return None, ["conflicting_coverage_assignment_chunk"]
    if not all(_normalized_merge_chunk(chunk) for chunk in chunks):
        return None, ["conflicting_coverage_assignment_chunk"]
    if len({chunk["chunk_id"] for chunk in chunks}) != len(chunks):
        return None, ["conflicting_coverage_assignment_chunk"]
    normalized = []
    identity = None
    for raw in chunks:
        chunk_id = raw["chunk_id"]
        points = raw["grid_points"]
        assignments = raw["assignment_table"]
        if not isinstance(points, list) or not isinstance(assignments, list):
            return None, ["conflicting_coverage_assignment_chunk"]
        instant, time_error = parse_simulation_time_instant(raw["coverage_time"])
        if time_error or instant is None:
            return None, ["coverage_time_invalid"]
        if instant != raw["coverage_time_instant"]:
            return None, ["conflicting_coverage_assignment_chunk"]
        canonical_time = normalize_simulation_time(raw["coverage_time"])[0]
        config_hash = raw["coverage_config_hash"]
        result_id = raw["coverage_result_id"]
        mode = raw["pointing_mode"]
        order = raw["satellite_order"]
        # Require explicit v2 schema on every merge input (plan §5.4): a v1 /
        # missing-schema chunk is not a merge input and must not be upgraded.
        if raw["result_schema_version"] != 2:
            return None, ["conflicting_coverage_assignment_chunk"]
        if not config_hash or not result_id or mode not in {"nadir", "earth_fixed"} or not isinstance(order, list):
            return None, ["conflicting_coverage_assignment_chunk"]
        envelope_identity = _coverage_envelope_identity({"envelope_identity": raw["envelope_identity"]})
        if envelope_identity is None:
            return None, ["conflicting_coverage_assignment_chunk"]
        # Allowlisted envelope identity (run_id / project_result_id /
        # saved_result_id) is part of the series identity: a key present in one
        # chunk and absent in another is a conflict, not a wildcard.
        current_identity = (config_hash, result_id, mode, envelope_identity)
        if identity is None:
            identity = current_identity
        elif identity != current_identity:
            return None, ["conflicting_coverage_assignment_chunk"]
        local_assignments = {}
        seen_sat_ids: set[str] = set()
        for record in assignments:
            if (
                not isinstance(record, dict)
                or isinstance(record.get("assignment_index"), bool)
                or not isinstance(record.get("assignment_index"), int)
                or record["assignment_index"] < 0
            ):
                return None, ["conflicting_coverage_assignment_chunk"]
            sat_id = record.get("sat_id")
            # local_assignments is keyed by integer assignment_index, so the real
            # duplicate-satellite check must use a sat_id set (comparing a str to
            # int keys never matched).
            if (
                not isinstance(sat_id, str)
                or not sat_id.strip()
                or record["assignment_index"] in local_assignments
                or sat_id.strip() in seen_sat_ids
            ):
                return None, ["conflicting_coverage_assignment_chunk"]
            seen_sat_ids.add(sat_id.strip())
            if record.get("pointing_mode") != mode:
                return None, ["conflicting_coverage_assignment_chunk"]
            # Reject giant-integer / non-finite values FIRST: _contains_non_finite
            # handles an integer beyond the double range, whereas
            # _valid_coverage_assignment_record's math.isfinite(float(x)) would
            # raise OverflowError on it and escape the merge's (None, codes)
            # contract as a 500 (R8-09).
            if _contains_non_finite(record):
                return None, ["conflicting_coverage_assignment_chunk"]
            if not _valid_coverage_assignment_record(record, mode):
                return None, ["conflicting_coverage_assignment_chunk"]
            assignment_instant, assignment_error = parse_simulation_time_instant(record.get("time"))
            if assignment_error or assignment_instant != instant:
                return None, ["coverage_time_invalid" if assignment_error else "conflicting_coverage_assignment_chunk"]
            local_assignments[record["assignment_index"]] = dict(record, sat_id=sat_id.strip(), time=canonical_time)
        if (
            any(not isinstance(value, str) or not value.strip() for value in order)
            or len(order) != len(set(order))
            or set(order) != {record["sat_id"] for record in local_assignments.values()}
        ):
            return None, ["conflicting_coverage_assignment_chunk"]
        cell_rows = []
        bounds = raw["bounds"] if raw["bounds"] is not None else {}
        # Validate bounds shape BEFORE any grid row is inspected: a non-dict
        # truthy bounds would otherwise raise AttributeError outside the
        # (None, error_codes) contract, and lat/lon steps must be non-bool
        # non-negative ints (int(True) must not be accepted as a dimension).
        if not isinstance(bounds, dict):
            return None, ["conflicting_coverage_assignment_chunk"]
        _lat_steps = bounds.get("lat_steps", bounds.get("latSteps"))
        _lon_steps = bounds.get("lon_steps", bounds.get("lonSteps"))
        if (
            isinstance(_lat_steps, bool)
            or isinstance(_lon_steps, bool)
            or not isinstance(_lat_steps, int)
            or not isinstance(_lon_steps, int)
            or _lat_steps < 0
            or _lon_steps < 0
        ):
            return None, ["conflicting_coverage_assignment_chunk"]
        # The geographic extents must be present finite numbers (a NaN/inf or a
        # missing edge would silently corrupt the declared coverage area).
        for _edge in ("west", "south", "east", "north"):
            _v = bounds.get(_edge)
            # _contains_non_finite covers NaN/inf AND an int beyond the double
            # range, without the float() that would raise OverflowError on a
            # giant int and escape as a 500 (R8-09).
            if not isinstance(_v, (int, float)) or isinstance(_v, bool) or _contains_non_finite(_v):
                return None, ["conflicting_coverage_assignment_chunk"]
        for point in points or []:
            if not isinstance(point, dict):
                return None, ["conflicting_coverage_assignment_chunk"]
            # Older point rows omit pointing_mode; the envelope already fixes
            # the mode for those rows. If the row carries it, it must agree.
            if point.get("pointing_mode") not in (None, mode):
                return None, ["conflicting_coverage_assignment_chunk"]
            if _contains_non_finite(point):
                return None, ["conflicting_coverage_assignment_chunk"]
            # A grid point carrying its own time must agree with the chunk's
            # canonical instant before it is overwritten (plan §2.8 rule 6).
            if point.get("time") not in (None, ""):
                point_instant, point_time_error = parse_simulation_time_instant(point.get("time"))
                if point_time_error or point_instant != instant:
                    return None, [
                        "coverage_time_invalid" if point_time_error else "conflicting_coverage_assignment_chunk"
                    ]
            try:
                cell = canonical_coverage_cell_key(point, bounds)
            except (KeyError, TypeError, ValueError):
                return None, ["conflicting_coverage_assignment_chunk"]
            assignment_index = point.get("assignment_index", -1)
            if (
                isinstance(assignment_index, bool)
                or not isinstance(assignment_index, int)
                or assignment_index < -1
                or (assignment_index >= 0 and assignment_index not in local_assignments)
            ):
                return None, ["conflicting_coverage_assignment_chunk"]
            if assignment_index >= 0:
                assignment = local_assignments[assignment_index]
                if (
                    assignment.get("beam_idle")
                    or point.get("serving_satellite_present") is not True
                    or point.get("serving_beam_idle") is not False
                ):
                    return None, ["conflicting_coverage_assignment_chunk"]
                if point.get("no_coverage_reason") not in (None, ""):
                    return None, ["conflicting_coverage_assignment_chunk"]
                # A covered cell must CARRY its serving fields and agree with its
                # assignment row; an absent field is not a pass.
                try:
                    for key in _COVERAGE_COVERED_SERVING_KEYS:
                        if key not in point or _coverage_merge_equality_value(
                            key, point.get(key)
                        ) != _coverage_merge_equality_value(key, assignment.get(key)):
                            return None, ["conflicting_coverage_assignment_chunk"]
                except _NonFiniteMergeValue:
                    return None, ["conflicting_coverage_assignment_chunk"]
            else:
                if point.get("serving_satellite_present") is not False or point.get("serving_beam_idle") is not False:
                    return None, ["conflicting_coverage_assignment_chunk"]
                if point.get("no_coverage_reason") not in {"no_visible_satellite", "beam_idle", "no_finite_link"}:
                    return None, ["conflicting_coverage_assignment_chunk"]
                # A cell nobody serves carries no serving satellite, target or
                # link value: every field the engine nulls must be null (R6-07).
                if any(point.get(key) not in (None, "") for key in _COVERAGE_NO_SERVING_NULL_KEYS):
                    return None, ["conflicting_coverage_assignment_chunk"]
            row = dict(point)
            row["time"] = canonical_time
            cell_rows.append((cell, assignment_index, row))
        # Dense-grid enforcement: a v2 chunk must be a complete, unique grid.
        # Require resolvable step counts, reject duplicate cells within the chunk,
        # and require exactly lat_steps*lon_steps distinct cells. This rejects an
        # incomplete single chunk and disjoint spatial partitions (each partial),
        # which the plain (time, cell) union below would otherwise accept silently.
        lat_steps = bounds.get("lat_steps", bounds.get("latSteps"))
        lon_steps = bounds.get("lon_steps", bounds.get("lonSteps"))
        if lat_steps is None or lon_steps is None:
            return None, ["conflicting_coverage_assignment_chunk"]
        try:
            lat_count, lon_count = int(lat_steps), int(lon_steps)
        except (TypeError, ValueError):
            return None, ["conflicting_coverage_assignment_chunk"]
        # A structurally empty grid (0 rows or 0 columns, so no cells) is allowed.
        expected_cells = lat_count * lon_count
        chunk_cells = [cell for cell, _idx, _row in cell_rows]
        unique_cells = set(chunk_cells)
        if (
            lat_count < 0
            or lon_count < 0
            or len(chunk_cells) != len(unique_cells)
            or len(unique_cells) != expected_cells
        ):
            return None, ["conflicting_coverage_assignment_chunk"]
        # A chunk whose adapter mapped an engine num_points must agree with the
        # grid length (compared only when present; never synthesized).
        _summary_np = raw["summary"].get("num_points")
        if _summary_np is not None:
            if isinstance(_summary_np, bool) or not isinstance(_summary_np, int) or _summary_np != len(cell_rows):
                return None, ["conflicting_coverage_assignment_chunk"]
        normalized.append(
            {
                "chunk": chunk_id,
                "time": canonical_time,
                "instant": instant,
                "mode": mode,
                "order": order,
                "assignments": local_assignments,
                "cells": cell_rows,
                "bounds": bounds,
            }
        )

    # Every chunk sharing one canonical time must present the identical complete
    # cell set, so a same-time partition cannot merge as a union of subsets.
    cells_by_time: dict[str, set] = {}
    order_by_time: dict[str, list] = {}
    for item in normalized:
        chunk_cell_set = {cell for cell, _idx, _row in item["cells"]}
        existing_cells = cells_by_time.get(item["time"])
        if existing_cells is None:
            cells_by_time[item["time"]] = chunk_cell_set
            order_by_time[item["time"]] = item["order"]
        else:
            if existing_cells != chunk_cell_set:
                return None, ["conflicting_coverage_assignment_chunk"]
            # Same-time duplicate chunks must ALSO present the identical
            # normalized satellite_order, not silently let the first win.
            if order_by_time.get(item["time"]) != item["order"]:
                return None, ["conflicting_coverage_assignment_chunk"]

    # Cross-chunk dedupe compares canonical content: transport/cache fields
    # removed and the merge-output numeric quantization applied, so harmless
    # last-ULP recomputation or -0.0 differences are not false conflicts. The
    # emitted rows keep their values (minus transport fields).
    # Canonical content is computed only when two chunks actually share a key,
    # so a single chunk is never rejected by the equality rules.
    def _same_content(first: dict, second: dict, *, ignore: tuple[str, ...] = ()) -> bool:
        def _content(record):
            return _coverage_merge_equality_value(None, {k: v for k, v in record.items() if k not in ignore})

        return _content(first) == _content(second)

    assignment_by_key = {}
    assignment_remap = {}
    try:
        for item in normalized:
            for old_index, record in item["assignments"].items():
                key = (item["time"], record["sat_id"])
                existing = assignment_by_key.get(key)
                if existing is not None and not _same_content(existing["record"], record, ignore=("assignment_index",)):
                    return None, ["conflicting_coverage_assignment_chunk"]
                if existing is None:
                    existing = {
                        "record": {
                            name: value for name, value in record.items() if name not in _COVERAGE_TRANSPORT_FIELDS
                        },
                        "index": len(assignment_by_key),
                    }
                    assignment_by_key[key] = existing
                assignment_remap[(item["chunk"], old_index)] = existing["index"]

        merged_points = {}
        for item in normalized:
            for cell, old_index, point in item["cells"]:
                key = (item["time"], cell)
                row = {name: value for name, value in point.items() if name not in _COVERAGE_TRANSPORT_FIELDS}
                row["assignment_index"] = -1 if old_index == -1 else assignment_remap[(item["chunk"], old_index)]
                existing = merged_points.get(key)
                if existing is not None and not _same_content(existing, row):
                    return None, ["conflicting_coverage_assignment_chunk"]
                merged_points.setdefault(key, row)
    except _NonFiniteMergeValue:
        return None, ["conflicting_coverage_assignment_chunk"]

    # Assignment-table order is ascending time, then the per-time satellite
    # computation order (rank), then sat_id (plan §5.4 rule 4) — not plain sat_id.
    # order_by_time was built (with same-time conflict checking) above.
    def _assignment_sort_key(value):
        rec_time = value["record"]["time"]
        sat = value["record"]["sat_id"]
        order = order_by_time.get(rec_time, [])
        rank = order.index(sat) if sat in order else len(order)
        return (rec_time, rank, sat)

    assignments_out = []
    ordered_assignments = sorted(assignment_by_key.values(), key=_assignment_sort_key)
    remap = {value["index"]: index for index, value in enumerate(ordered_assignments)}
    for index, value in enumerate(ordered_assignments):
        record = dict(value["record"])
        record["assignment_index"] = index
        assignments_out.append(record)
    for point in merged_points.values():
        if point["assignment_index"] >= 0:
            point["assignment_index"] = remap[point["assignment_index"]]
    points_out = [merged_points[key] for key in sorted(merged_points, key=lambda key: (key[0], key[1]))]
    first = normalized[0]
    bounds_by_time = {}
    try:
        for item in normalized:
            existing_bounds = bounds_by_time.get(item["time"])
            if existing_bounds is not None and _coverage_merge_equality_value(
                None, existing_bounds
            ) != _coverage_merge_equality_value(None, item["bounds"]):
                return None, ["conflicting_coverage_assignment_chunk"]
            bounds_by_time.setdefault(item["time"], item["bounds"])
    except _NonFiniteMergeValue:
        return None, ["conflicting_coverage_assignment_chunk"]

    # Recompute the merged summaries over finite received-power values (plan §5.4
    # CoverageMergedEnvelopeV2); all three are None when no finite value exists.
    # Use rx_dbm; fall back to legacy rx ONLY for a row with no rx_dbm key
    # (never mix both for one row).
    def _row_rx(p):
        v = p.get("rx_dbm") if "rx_dbm" in p else p.get("rx")
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) else None

    rx_values = [float(v) for v in (_row_rx(p) for p in points_out) if v is not None]
    merged = {
        "result_schema_version": 2,
        "result_kind": "coverage_merged_timeseries_v2",
        "coverage_config_hash": identity[0],
        "coverage_result_id": identity[1],
        # coverage_times replaces the ambiguous scalar coverage_time, and
        # bounds_by_time replaces the scalar bounds (plan §7.5 / §2.8 rule 7);
        # the scalar fields are intentionally omitted from the merged envelope.
        # The exact schema has NO top-level satellite_order (meaningless for a
        # multi-time series) and NO top-level assignment_table (rows live only
        # under coverage.assignment_table).
        "coverage_times": sorted({item["time"] for item in normalized}),
        "pointing_mode": first["mode"],
        "points": points_out,
        "num_points": len(points_out),
        "rx_power_min_dbm": min(rx_values) if rx_values else None,
        "rx_power_max_dbm": max(rx_values) if rx_values else None,
        "rx_power_mean_dbm": (sum(rx_values) / len(rx_values)) if rx_values else None,
        "bounds_by_time": bounds_by_time,
        "coverage": {"assignment_table": assignments_out, "grid_points": points_out},
    }
    return merged, []


# The per-timestep envelope a stored v2 Coverage timestep carries at its top
# level (UI temporal, live poll, replay; and a polygon timestep's merged one).
COVERAGE_TIMESTEP_ENVELOPE_KEYS = (
    "result_schema_version",
    "coverage_config_hash",
    "coverage_result_id",
    "coverage_time",
    "pointing_mode",
    "satellite_order",
    "assignment_table",
)


def _polygon_geometry_digest(polygon_regions) -> str:
    """A stable digest of the polygon boundaries that define the public filtered
    grid. Folded into the polygon-run coverage_config_hash so two shapes with
    the same connected-component bboxes/spacing but different interiors (hence
    different filtered public cells) get different hashes, as the plan requires
    output-affecting geometry to (R8-02)."""
    regions = [
        {"id": region.get("id"), "step_km": region.get("step_km"), "geojson": region.get("geojson")}
        for region in (polygon_regions or [])
    ]
    return hashlib.sha256(
        json.dumps(
            {"schema": "polygon_boundary_v1", "regions": regions},
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
    ).hexdigest()


def _polygon_coverage_envelope(component_sources: list[tuple[str, dict]], polygon_digest: str | None = None) -> dict:
    """One polygon-run v2 envelope for a timestep computed as several grids
    (R7-02): one engine Coverage call per connected component of every
    polygon region, each its own dense grid with its own assignment table
    and component-local assignment_index values.

    Each component stays an explicit source chunk: it is adapted to
    CoverageMergeChunkV2 and validated alone (its cells are a different grid
    from its siblings', so same-time components are never merged into one
    cell set). Their assignment tables -- one row per satellite, the same
    satellites and targets at the same instant -- are then merged by sat_id
    under the run's one coverage_result_id; two components that disagree on a
    satellite's assignment are a conflict. Every component grid row's
    assignment_index is remapped IN PLACE to the merged table, so the flat
    grid, each region's grid and each component's grid (the same row
    objects) all resolve against the one table the timestep carries. The
    polygon run's coverage_config_hash is the hash of its components' hashes
    in region/component order (each covers its own grid), stable across the
    run's timesteps. Raises CoverageMergeError."""
    chunks = adapt_coverage_merge_chunks(component_sources)
    if not chunks:
        raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
    for chunk in chunks:
        _merged, errors = merge_coverage_assignment_chunks([chunk])
        if errors:
            raise CoverageMergeError(errors)
    first = chunks[0]
    shared = (
        "coverage_result_id",
        "pointing_mode",
        "coverage_time_instant",
        "envelope_identity",
        "result_schema_version",
    )
    for chunk in chunks[1:]:
        if any(chunk[key] != first[key] for key in shared):
            raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
    canonical_time = first["coverage_time"]
    order: list[str] = []
    rows_by_sat: dict[str, dict] = {}
    try:
        for chunk in chunks:
            for sat_id in chunk["satellite_order"]:
                if sat_id.strip() not in order:
                    order.append(sat_id.strip())
            for record in chunk["assignment_table"]:
                sat_id = record["sat_id"].strip()
                content = {
                    key: value
                    for key, value in record.items()
                    if key not in _COVERAGE_TRANSPORT_FIELDS and key != "assignment_index"
                }
                content.update(sat_id=sat_id, time=canonical_time)
                existing = rows_by_sat.get(sat_id)
                if existing is None:
                    rows_by_sat[sat_id] = content
                elif _coverage_merge_equality_value(None, existing) != _coverage_merge_equality_value(None, content):
                    raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
    except _NonFiniteMergeValue:
        raise CoverageMergeError(["conflicting_coverage_assignment_chunk"]) from None
    if set(order) != set(rows_by_sat):
        raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
    index_of = {sat_id: index for index, sat_id in enumerate(order)}
    table = [{**rows_by_sat[sat_id], "assignment_index": index_of[sat_id]} for sat_id in order]
    for chunk in chunks:
        local_sat = {record["assignment_index"]: record["sat_id"].strip() for record in chunk["assignment_table"]}
        for row in chunk["grid_points"]:
            old_index = row.get("assignment_index", -1)
            if old_index >= 0:
                row["assignment_index"] = index_of[local_sat[old_index]]
    config_hash = hashlib.sha256(
        json.dumps(
            {
                "schema": "polygon_coverage_config_hash_v1",
                "components": [chunk["coverage_config_hash"] for chunk in chunks],
                "polygon_boundary": polygon_digest,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return {
        "result_schema_version": 2,
        "coverage_config_hash": config_hash,
        "coverage_result_id": first["coverage_result_id"],
        "coverage_time": canonical_time,
        "pointing_mode": first["pointing_mode"],
        "satellite_order": order,
        "assignment_table": table,
    }


def _is_v2_coverage_timestep(ts) -> bool:
    return isinstance(ts, dict) and (ts.get("result_schema_version") == 2 or ts.get("assignment_table") is not None)


def _polygon_component_sources(ts: dict, source_kind: str) -> list[tuple[tuple, tuple[str, dict]]]:
    """A stored polygon timestep's components as stored-timestep sources, keyed
    by (polygon id, component index): each component grid with the
    timestep's polygon-run envelope (R7-02)."""
    envelope = {key: ts.get(key) for key in COVERAGE_TIMESTEP_ENVELOPE_KEYS}
    sources = []
    for polygon in ts.get("polygons") or []:
        if not isinstance(polygon, dict):
            raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
        components = polygon.get("components")
        if not isinstance(components, list) or not components:
            raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
        for index, component in enumerate(components):
            if not isinstance(component, dict):
                raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
            chunk = {**envelope, "grid": component.get("grid"), "bounds": component.get("bounds")}
            sources.append(((polygon.get("id"), index), (source_kind, chunk)))
    if not sources:
        raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
    return sources


def _polygon_flat_grid_errors(ts: dict) -> list[str]:
    """The flattened polygon grid (CSV / aggregate rows) against the timestep's
    one table: every nonnegative assignment_index resolves, and the row's
    serving fields are its assignment's."""
    table = ts.get("assignment_table")
    if not isinstance(table, list):
        return ["conflicting_coverage_assignment_chunk"]
    by_index = {
        record.get("assignment_index"): record
        for record in table
        if isinstance(record, dict) and isinstance(record.get("assignment_index"), int)
    }
    try:
        for point in ts.get("grid") or []:
            index = point.get("assignment_index", -1) if isinstance(point, dict) else None
            if isinstance(index, bool) or not isinstance(index, int) or index < -1:
                return ["conflicting_coverage_assignment_chunk"]
            if index == -1:
                continue
            record = by_index.get(index)
            if record is None or any(
                _coverage_merge_equality_value(key, point.get(key))
                != _coverage_merge_equality_value(key, record.get(key))
                for key in _COVERAGE_COVERED_SERVING_KEYS
            ):
                return ["conflicting_coverage_assignment_chunk"]
    except _NonFiniteMergeValue:
        return ["conflicting_coverage_assignment_chunk"]
    return []


def coverage_series_merge_errors(timesteps: list[dict], source_kind: str) -> list[str]:
    """Route an assembled Coverage series through the merge (R7-05): every
    stored v2 timestep adapted to CoverageMergeChunkV2 and merged as one
    series, so identity, same-time duplicates, assignment completeness and
    every grid row's assignment_index are checked together. A series with
    no v2 timestep is legacy (nadir runs) and has nothing to merge; a series
    mixing legacy and v2 timesteps is a conflict. A polygon series is merged
    per component across its timesteps (a component's cells are one dense
    grid at every time; sibling components are different grids), and each
    timestep's flattened grid is checked against its one table. Returns the
    merge's registry codes, [] when the series merges."""
    timesteps = list(timesteps or [])
    v2_flags = [_is_v2_coverage_timestep(ts) for ts in timesteps]
    if not any(v2_flags):
        return []
    if not all(v2_flags):
        return ["conflicting_coverage_assignment_chunk"]
    polygon_flags = [bool(ts.get("polygons")) for ts in timesteps]
    if not any(polygon_flags):
        _merged, errors = merge_coverage_sources([(source_kind, ts) for ts in timesteps])
        return errors
    if not all(polygon_flags):
        return ["conflicting_coverage_assignment_chunk"]
    groups: dict[tuple, list] = {}
    keys = None
    try:
        for ts in timesteps:
            errors = _polygon_flat_grid_errors(ts)
            if errors:
                return errors
            component_sources = _polygon_component_sources(ts, source_kind)
            timestep_keys = [key for key, _source in component_sources]
            if keys is None:
                keys = timestep_keys
            elif timestep_keys != keys:
                return ["conflicting_coverage_assignment_chunk"]
            for key, source in component_sources:
                groups.setdefault(key, []).append(source)
    except CoverageMergeError as exc:
        return exc.codes
    for sources in groups.values():
        _merged, errors = merge_coverage_sources(sources)
        if errors:
            return errors
    return []


def _require_coverage_series_merges(timesteps: list[dict], source_kind: str) -> None:
    """Raise CoverageMergeError when an assembled series does not merge, before
    any consumer (CSV, viewer payload, replay) is given it."""
    errors = coverage_series_merge_errors(timesteps, source_kind)
    if errors:
        raise CoverageMergeError(errors)


def coverage_poll_merge_errors(series: list[dict], timestep: dict) -> list[str]:
    """The merge check for one more live poll timestep (R7-05) without
    re-merging the whole session every poll: a timestep at a new instant can
    only conflict with the series' identity (checked against the first
    timestep) or with timesteps at its own instant, so it is merged with
    exactly those."""
    series = list(series or [])
    if not series:
        return coverage_series_merge_errors([timestep], "live_poll")
    anchors = [series[0]]
    new_time = normalize_simulation_time((timestep or {}).get("coverage_time"))[0]
    if new_time is not None:
        anchors.extend(
            ts
            for ts in series[1:]
            if isinstance(ts, dict) and normalize_simulation_time(ts.get("coverage_time"))[0] == new_time
        )
    return coverage_series_merge_errors([*anchors, timestep], "live_poll")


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
    rf_schema_version: int = RF_SCHEMA_VERSION,
    clutter_mode: str = CLUTTER_MODE_DISABLED,
    clutter_percentile: float | None = 50.0,
    num_elements_x: int = 8,
    num_elements_y: int = 8,
    spacing_wl: float = 0.5,
    element_exponent: float = 1.3,
    additional_losses_db: float = 0.0,
    polarization_loss_db: float = 0.0,
    system_noise_temp_k: float = 290.0,
    bandwidth_hz: float | None = None,
    digital_link: bool = False,
    mcs_selection: str = "fixed",
    modulation: str = "QPSK",
    code_rate: float = 1.0,
    shannon_attenuation_factor: float = 0.6,
    overhead_percent: float = 0.0,
    compute_pfd: bool = True,
    pfd_limit_band: str | None = None,
    pfd_ref_bw_hz: float | None = 1.0e6,
    pfd_l0_dbw_m2: float | None = None,
    pfd_l25_dbw_m2: float | None = None,
    custom_antenna: dict | None = None,
    satellites: list[dict] | None = None,
    progress_cb: callable | None = None,
    user_id: str | None = None,
    precomputed_sat_snapshots: list[list[dict]] | None = None,
    requested_step_km: float | None = None,
    coverage_result_id: str | None = None,
    configured_satellite_manifest: list[dict] | None = None,
    pointing_mode: str = "nadir",
    targets: list[dict] | None = None,
    assignment_rule: str = "highest_elevation",
    max_steer_deg: float = 60.0,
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
        precomputed_sat_snapshots: Optional pre-propagated per-timestep satellite
            positions (same shape step 3 below would produce), for a caller that
            needs to run this function multiple times against the same sim_times
            (e.g. once per polygon component) — satellite positions don't depend
            on which AOI is being sampled, so propagating/fetching them once and
            passing the result here avoids redundant engine round-trips per call.
            Must correspond to the exact same start_time/duration_h/step_s this
            call would otherwise compute sim_times from.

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
        us = get_user_state(user_id)
        if progress_cb is not None:
            progress_cb(msg)
        else:
            us.progress.add_message(msg)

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

    if _clutter_is_enabled(clutter_mode):
        _progress("Clutter losses enabled (WorldCover terrain data)")
    if atmospheric_mode == "enable":
        _progress("Atmospheric attenuation enabled (ITU-R P.618)")

    # 3. Propagate all satellite snapshots up front. Engine-backed synthetic/GEO/live
    # modes can do this in one request instead of one request per timestep.
    sim_times = [start_time + _dt.timedelta(seconds=step_s * i) for i in range(total_steps)]
    if precomputed_sat_snapshots is not None:
        sat_snapshots = precomputed_sat_snapshots
    else:
        _progress(f"Propagating satellite positions for {total_steps} timestep(s)...")
        sat_snapshots = _propagate_satellite_positions_batch(
            sim_times,
            satellites=satellites,
            progress_cb=lambda msg: _progress(f"Propagating satellite positions: {msg}"),
            user_id=user_id,
            pointing_mode=pointing_mode,
        )

    temporal_result_id = coverage_result_id or str(uuid.uuid4())
    if configured_satellite_manifest is None and pointing_mode == "earth_fixed":
        configured_satellite_manifest = _configured_coverage_manifest(
            get_user_state(user_id), start_time, sat_snapshots
        )

    # 4. Compute RF coverage for each timestep in parallel. Each timestep is
    # independent and the radio engine already runs the heavy RF work out of process.
    try:
        default_workers = min(16, max(8, (os.cpu_count() or 8)))
        configured_workers = int(os.environ.get("RADIO_ENGINE_WORKERS", str(default_workers)))
    except ValueError:
        configured_workers = min(16, max(8, (os.cpu_count() or 8)))
    max_workers = max(1, min(total_steps, configured_workers))
    completed = 0
    completed_lock = threading.Lock()
    _progress(f"Computing {total_steps} coverage timestep(s) with up to {max_workers} parallel worker(s)...")

    def _compute_one_timestep(i: int) -> tuple[int, dict]:
        sim_time = sim_times[i]
        time_iso = sim_time.strftime("%Y-%m-%dT%H:%M:%SZ")
        if pointing_mode == "earth_fixed":
            time_iso = normalize_simulation_time(time_iso)[0] or time_iso
        all_sats = sat_snapshots[i] if i < len(sat_snapshots) else []

        if not all_sats and pointing_mode != "earth_fixed":
            # No satellites available (nadir): write N/A grid to preserve time series.
            # Earth-fixed falls through to build_coverage_grid, which emits the v2
            # empty-satellite grid (assignment_index=-1) instead of legacy N/A sentinels.
            grid, bounds = build_na_grid(
                center_lat,
                center_lon,
                step_km,
                radius_km=radius_km if not bbox else None,
                bbox=bbox,
                user_id=user_id,
                requested_step_km=requested_step_km,
            )
            return i, {
                "time_iso": time_iso,
                "grid": grid,
                "bounds": bounds,
                "satellites": [],
            }

        # Build coverage grid for this timestep
        # Pass all satellites - each grid point will select best satellite independently
        coverage = build_coverage_grid(
            center_lat,
            center_lon,
            step_km,
            requested_step_km=requested_step_km,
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
            rf_schema_version=rf_schema_version,
            clutter_mode=clutter_mode,
            clutter_percentile=clutter_percentile,
            num_elements_x=num_elements_x,
            num_elements_y=num_elements_y,
            spacing_wl=spacing_wl,
            element_exponent=element_exponent,
            additional_losses_db=additional_losses_db,
            polarization_loss_db=polarization_loss_db,
            system_noise_temp_k=system_noise_temp_k,
            bandwidth_hz=bandwidth_hz,
            digital_link=digital_link,
            mcs_selection=mcs_selection,
            modulation=modulation,
            code_rate=code_rate,
            shannon_attenuation_factor=shannon_attenuation_factor,
            overhead_percent=overhead_percent,
            compute_pfd=compute_pfd,
            pfd_limit_band=pfd_limit_band,
            pfd_ref_bw_hz=pfd_ref_bw_hz,
            pfd_l0_dbw_m2=pfd_l0_dbw_m2,
            pfd_l25_dbw_m2=pfd_l25_dbw_m2,
            custom_antenna=custom_antenna,
            user_id=user_id,
            coverage_time=time_iso,
            coverage_result_id=temporal_result_id if pointing_mode == "earth_fixed" else None,
            configured_satellite_manifest=configured_satellite_manifest,
            return_envelope=pointing_mode == "earth_fixed",
            pointing_mode=pointing_mode,
            targets=targets,
            assignment_rule=assignment_rule,
            max_steer_deg=max_steer_deg,
        )

        if pointing_mode == "earth_fixed":
            grid = coverage.get("points", [])
            bounds = coverage.get("bounds", {})
        else:
            grid, bounds = coverage

        # Check if any grid point has a visible satellite
        has_visible = any(pt.get("sat_id") != "NO_VISIBLE_SAT" for pt in grid) if grid else False
        if not has_visible:
            _progress(f"No satellite visible at t={i} ({time_iso}), all points N/A")

        # Store timestep (satellite info is per-grid-point in the grid data)
        timestep = {
            "time_iso": time_iso,
            "grid": grid,
            "bounds": bounds,
            "satellites": all_sats,
            # Carry the mode so the payload's coverage_metadata (which pulls
            # "pointing_mode" from the first timestep) can reach the viewer.
            "pointing_mode": pointing_mode,
        }
        if pointing_mode == "earth_fixed":
            timestep.update(
                {
                    "result_schema_version": coverage.get("result_schema_version", 2),
                    "coverage_config_hash": coverage.get("coverage_config_hash"),
                    "coverage_result_id": coverage.get("coverage_result_id", temporal_result_id),
                    "coverage_time": coverage.get("coverage_time", time_iso),
                    "satellite_order": coverage.get("satellite_order", []),
                    "assignment_table": coverage.get("coverage", {}).get("assignment_table", []),
                }
            )
        return i, timestep

    timesteps: list[dict | None] = [None] * total_steps
    with _cf.ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_to_index = {pool.submit(_compute_one_timestep, i): i for i in range(total_steps)}
        for future in _cf.as_completed(future_to_index):
            try:
                i, timestep = future.result()
            except Exception as exc:
                raise _settle_timestep_failure(future_to_index, timesteps, future_to_index[future], exc)
            timesteps[i] = timestep
            with completed_lock:
                completed += 1
                pct = int(100 * completed / total_steps)
            _progress(f"Computing timestep {completed}/{total_steps}... {pct}%")

    # Report completion
    _progress(f"Computing timestep {total_steps}/{total_steps}... 100%")
    return [ts for ts in timesteps if ts is not None]


# =============================================================================
# Coverage Mode - Live Satellite Functions
# =============================================================================


def find_live_satellites_above(
    lat: float, lon: float, alt_m: float = 0.0, radius_deg: int = 90, category_id: int = 52
) -> list[dict]:
    """Use N2YO /above API to find satellites above the observer."""
    us = get_user_state()
    n2yo_key = _current_n2yo_token()
    if not n2yo_key:
        us.progress.add_message("N2YO API key not configured")
        return []

    import requests

    us.progress.add_message("Querying N2YO API for live satellites...")
    url = f"https://api.n2yo.com/rest/v1/satellite/above/{lat}/{lon}/{alt_m}/{radius_deg}/{category_id}/&apiKey={n2yo_key}"

    try:
        resp = requests.get(url, timeout=8)
        resp.raise_for_status()
        data = resp.json()
        sats = data.get("above", [])
        us.progress.add_message(f"Found {len(sats)} satellites above observer location")
        return sats
    except Exception as exc:
        us.progress.add_message(f"N2YO request failed: {exc}")
        return []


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
            <p>Error: {html.escape(str(exc))}</p>
        </body></html>"""

    # Parse parameters
    model = (params.get("model") or "gaussian").lower()
    beamwidth = _get_float(params, "beamwidth", 4.5, min_val=0.1, max_val=45.0)
    aperture_wl = _get_float(params, "aperture_wl", 10.0, min_val=1.0, max_val=100.0)
    freq_ghz = max(0.001, float(params.get("freq", 12.0) or 12.0))
    freq_hz = freq_ghz * 1e9

    # ITU-R S.672 parameters. Same limits as astra_shared parse_rf_params: -10 to
    # 60 dBi, with S.672 keeping its 10 dBi minimum (astra-shared#82).
    max_gain_min_dbi = 10.0 if model == "itu_s672" else -10.0
    max_gain_dbi = _get_float(params, "max_gain_dbi", 30.0, min_val=max_gain_min_dbi, max_val=60.0)
    ln_db = float(params.get("ln_db", -20.0) or -20.0)
    ellipticity_ratio = _get_float(params, "ellipticity_ratio", 1.0, min_val=1.0, max_val=3.0)

    # Phased array parameters
    num_elements_x = _get_int(params, "num_elements_x", 8, min_val=1, max_val=64)
    num_elements_y = _get_int(params, "num_elements_y", 8, min_val=1, max_val=64)
    spacing_wl = _get_float(params, "spacing_wl", 0.5, min_val=0.1, max_val=2.0)
    element_exponent = _get_float(params, "element_exponent", 1.3, min_val=0.0, max_val=3.0)
    phi_deg = float(params.get("phi_deg", 0.0) or 0.0)

    # Convert aperture from wavelengths to meters
    c = 3.0e8  # speed of light
    wavelength_m = c / freq_hz
    aperture_m = aperture_wl * wavelength_m

    radio_payload = {
        "rf_schema_version": RF_SCHEMA_VERSION,
        "clutter_mode": CLUTTER_MODE_DISABLED,
        "clutter_percentile": None,
        "antenna_model": model,
        "beamwidth_deg": beamwidth,
        "aperture_radius_m": aperture_m,
        "frequency_ghz": freq_ghz,
        "max_gain_dbi": max_gain_dbi,
        "ln_db": ln_db,
        "ellipticity_ratio": ellipticity_ratio,
        "phi_deg": phi_deg,
        "num_elements_x": num_elements_x,
        "num_elements_y": num_elements_y,
        "spacing_wl": spacing_wl,
        "element_exponent": element_exponent,
    }
    if model == "custom":
        radio_payload["custom_antenna"] = params.get("custom_antenna")

    # Fetch pattern data from radio engine. Typed input/configuration errors
    # are user-facing validation feedback, not an engine outage.
    try:
        _ap_result = _radio_antenna_pattern(radio_payload)
    except (RadioValidationError, ClutterConfigError, RfConfigError) as exc:
        envelope = getattr(exc, "envelope", None) or {}
        errors = envelope.get("errors") or []
        text = (errors[0].get("message") if errors else None) or envelope.get("detail") or str(exc)
        text = html.escape(str(text))
        return f"""<html><body style="background:#0a0f1a;color:#e8f0ff;padding:40px;font-family:Arial;">
            <h3 style='color:#ff6b6b;'>Invalid antenna parameters</h3>
            <p>{text}</p>
        </body></html>"""
    if "error" in _ap_result:
        return f"""<html><body style="background:#0a0f1a;color:#e8f0ff;padding:40px;font-family:Arial;">
            <h3 style='color:#ff6b6b;'>Radio engine unavailable</h3>
            <p>{html.escape(str(_ap_result["error"]))}</p>
            <p>{html.escape(str(_ap_result.get("detail", "")))}</p>
        </body></html>"""
    angles = _ap_result["angles"]
    gains = _ap_result["gains"]

    # Determine display name
    if model == "itu_s672":
        model_display = "ITU-R S.672 (FSS)"
    elif model == "bessel":
        model_display = "Bessel (TR 38.811)"
    elif model == "phased_array":
        model_display = "Phased Array (URA)"
    elif model == "custom":
        model_display = "Custom Pattern"
    else:
        model_display = "Gaussian"

    # Build parameter info string
    if model == "itu_s672":
        param_info = f"Model: {model_display} | Beamwidth: {beamwidth} deg | Gm: {max_gain_dbi} dBi | LN: {ln_db} dB | z: {ellipticity_ratio}"
    elif model == "bessel":
        param_info = f"Model: {model_display} | Beamwidth: {beamwidth} deg | Aperture: {aperture_wl} λ | Frequency: {freq_ghz} GHz"
    elif model == "phased_array":
        param_info = f"Model: {model_display} | Elements: {num_elements_x}×{num_elements_y} | Spacing: {spacing_wl}λ | φ={phi_deg}°"
    elif model == "custom":
        param_info = f"Model: {model_display}"
    else:
        param_info = f"Model: {model_display} | Beamwidth: {beamwidth} deg"

    # Create Plotly figure
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=angles,
            y=gains,
            mode="lines",
            name="Antenna Pattern",
            line={"color": "#00d4ff"},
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

    yaxis_cfg = {"showgrid": True, "dtick": 10}
    if model in ("bessel", "phased_array"):
        # Display limit only: -40 dBi absolute.
        yaxis_cfg["range"] = [-(max_gain_dbi + 40.0), 5.0]

    # Layout with dark theme
    fig.update_layout(
        title=f"Antenna Pattern - {model_display}",
        xaxis_title="Off-boresight angle (deg)",
        yaxis_title="Normalized Gain (dB)",
        template="plotly_dark",
        height=600,
        xaxis={"showgrid": True, "dtick": 15},
        yaxis=yaxis_cfg,
        margin={"l": 60, "r": 20, "t": 60, "b": 60},
    )

    # Generate self-contained HTML (includes Plotly.js inline)
    div = plot(fig, include_plotlyjs=True, output_type="div")

    page_html = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Antenna Pattern - {model_display}</title></head>
<body style="background:#0a0f1a;color:#e8f0ff;font-family:'Segoe UI',Arial,sans-serif;padding:12px;">
  <div style="text-align:center;margin-bottom:10px;font-size:14px;">
    {param_info}
  </div>
  {div}
</body>
</html>"""
    return page_html


# =============================================================================
# Flask Routes
# =============================================================================


@APP.route("/")
@login_required
def index():
    """Main form page."""
    user_id = get_user_id()
    us = get_user_state(user_id)
    us.active_project_name = None
    # veeresh (2026-09-22): the polygon list must NOT survive a fresh page
    # load (reload, or closing and reopening the browser) -- unlike
    # RF/constellation form parameters, which already always reset to
    # form.html's defaults on every load, the polygon list was the only piece
    # of session state actively re-fetched and re-displayed (via GET
    # /polygon/list on DOMContentLoaded), which made it look like it alone
    # persisted. Clearing it here (a genuine full navigation/reload hits this
    # route) makes both behave the same way. Does not affect Load Project or
    # mid-session polling -- both are AJAX-only and never re-hit this route.
    for entry in us.coverage_polygons:
        delete_polygon_geojson(Path(entry["geojson_file"]).stem, user_id=user_id)
    us.coverage_polygons = []
    return render_template(
        "form.html",
        city_preset_groups=CITY_PRESET_GROUPS,
        live_source_selection_v2_enabled=get_live_source_selection_enabled(),
        custom_antenna_csrf_token=_custom_antenna_csrf_token(),
        cesium_base_url="/cesium/",
        cesium_token=_current_cesium_token(),
        config={
            "CLUTTER_NOTICE_TEXTS": CLUTTER_NOTICE_TEXTS,
            "CLUTTER_NOTICE_THRESHOLDS_GHZ": CLUTTER_NOTICE_THRESHOLDS_GHZ,
            "MCS_TABLE": MCS_TABLE,
            "MCS_TABLE_VERSION": MCS_TABLE_VERSION,
            "CLUTTER_ROUTING_ROWS": [
                {
                    "class_id": class_id,
                    "class_label": label,
                    "model": (
                        "ITU-R P.2108-1 Sec 3.3"
                        if CLASS_TO_BRANCH.get(class_id) == ClutterBranch.P2108
                        else "ITU-R P.833-10 Sec 2.2.2"
                        if CLASS_TO_BRANCH.get(class_id) == ClutterBranch.P833
                        else "None (0 dB)"
                    ),
                }
                for class_id, label in CLUTTER_CLASS_LABELS.items()
            ],
            "RF_LOSS_LIMITS": {
                "additional_losses_db": {
                    "min": ADDITIONAL_LOSSES_DB_MIN,
                    "max": ADDITIONAL_LOSSES_DB_MAX,
                },
                "polarization_loss_db": {
                    "min": POLARIZATION_LOSS_DB_MIN,
                    "max": POLARIZATION_LOSS_DB_MAX,
                },
            },
        },
    )


@APP.get("/api/live-categories")
@login_required
def proxy_live_categories():
    """Same-origin proxy for the constellation engine category registry."""
    from engine_client import fetch_live_categories

    try:
        return jsonify(fetch_live_categories())
    except Exception as exc:
        APP.logger.error("Failed to fetch live categories from engine: %s", exc)
        return jsonify({"error": "categories_unavailable"}), 502


def _proxy_engine_json(fn, *args, **kwargs):
    try:
        return jsonify(fn(*args, **kwargs))
    except RuntimeError as exc:
        return jsonify({"success": False, "error": {"code": "engine_error", "message": str(exc)}}), 502
    except Exception as exc:
        APP.logger.exception("Live TLE proxy failed")
        return jsonify({"success": False, "error": {"code": "proxy_error", "message": str(exc)}}), 500


@APP.post("/api/live-tles/validate")
@login_required
def proxy_live_tles_validate():
    from engine_client import live_tles_validate

    body = request.get_json(silent=True) or {}
    return _proxy_engine_json(
        live_tles_validate,
        str(body.get("tle_text") or ""),
        source=str(body.get("source") or "tle_list"),
        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else None,
    )


@APP.post("/api/live-tles/resolve")
@login_required
def proxy_live_tles_resolve():
    from engine_client import live_tles_resolve

    body = request.get_json(silent=True) or {}
    tokens = body.get("tokens") if isinstance(body.get("tokens"), list) else []
    return _proxy_engine_json(live_tles_resolve, [str(token) for token in tokens])


@APP.post("/api/live-tles/confirm")
@login_required
def proxy_live_tles_confirm():
    from engine_client import live_tles_confirm

    body = request.get_json(silent=True) or {}
    choices = body.get("choices") if isinstance(body.get("choices"), list) else []
    return _proxy_engine_json(live_tles_confirm, str(body.get("resolution_id") or ""), choices)


@APP.get("/api/live-tles/payload/<payload_id>")
@login_required
def proxy_live_tles_payload(payload_id: str):
    from engine_client import live_tles_payload

    # Run lists (store_run_lists) share this payload store. They carry an owner
    # and are only served through the loading routes, so this route refuses them.
    # Only ids this process can see as run lists are refused: TLE payloads still
    # pass even if the engine keeps its store somewhere else.
    stored = live_source_store.retrieve_payload(payload_id, include_consumed=True)
    if stored and stored.get("source") == _RUN_LIST_SOURCE:
        return jsonify({"success": False, "error": {"code": "not_found", "message": "Payload not found."}}), 404
    return _proxy_engine_json(live_tles_payload, payload_id)


@APP.post("/api/live-tles/restore-from-saved")
@login_required
def proxy_live_tles_restore_from_saved():
    from engine_client import live_tles_restore_from_saved

    body = request.get_json(silent=True) or {}
    saved_tles = body.get("saved_tles") if isinstance(body.get("saved_tles"), dict) else {}
    return _proxy_engine_json(live_tles_restore_from_saved, saved_tles, str(body.get("live_source") or ""))


# Run lists (astra-shared#49). A run's GEO satellite, beam and Earth-Fixed
# target lists used to travel in the viewer URL, and nginx's 8 KB request-line
# limit failed runs above about 100 satellites with HTTP 414. As TLE import
# does, the form now uploads the lists first and the URL carries only
# run_list_id. The loading routes copy the lists into the run's recorded
# inputs, which _pin_run_request_to_recorded_inputs() hands to the prepare and
# ready requests, so every existing read site still finds them in the args.
RUN_LIST_FIELDS = {
    "geo_satellites_json": "geo_satellites",
    "multibeam_json": "multibeam_beams",
    "targets_json": "targets",
}
# Decision D8 (astra-ui-app#157). astra-shared owns the rule and applies it on
# every run (astra-shared#94); the upload route checks the same number.
from astra_shared.param_parsing import MAX_EARTH_FIXED_TARGETS
# The form has always stopped at 100 beams (addBeam). The URL used to cap a
# scripted run as well (~60 beams before HTTP 414); with uploads it no longer
# does, so the upload enforces the form's limit.
MAX_MULTIBEAM_BEAMS = 100
_RUN_LIST_SOURCE = "run_lists"
_RUN_LIST_ID_RE = re.compile(r"[0-9a-f]{32}")
RUN_LIST_UNAVAILABLE_MESSAGE = (
    "The satellite or target list for this run is no longer available. Run the simulation again from the form."
)


@APP.post("/api/run-lists/store")
@login_required
def store_run_lists():
    """Validate and store a run's lists; return the run_list_id the run URL carries."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"success": False, "error": "The request body must be a JSON object."}), 400
    lists = {field: body.get(field) for field in RUN_LIST_FIELDS.values()}
    for value in lists.values():
        if value is not None and (not isinstance(value, list) or not all(isinstance(item, dict) for item in value)):
            return jsonify({"success": False, "error": "Satellite, beam and target lists must be JSON arrays of objects."}), 400
    if all(value is None for value in lists.values()):
        return jsonify({"success": False, "error": "No satellite, beam or target list was sent."}), 400
    satellites, beams, targets = lists["geo_satellites"], lists["multibeam_beams"], lists["targets"]
    errors = (validate_geo_satellite_definitions(satellites) or _geo_name_errors(satellites)) if satellites else []
    if beams and len(beams) > MAX_MULTIBEAM_BEAMS:
        errors.append(f"The run has {len(beams):,} beams. The maximum is {MAX_MULTIBEAM_BEAMS}.")
    # Targets: only the count here. parse_rf_params() checks every target on
    # the run itself, so the target rules stay in one place (astra-shared).
    if targets and len(targets) > MAX_EARTH_FIXED_TARGETS:
        errors.append(
            f"The run has {len(targets):,} Earth-Fixed targets. The maximum is {MAX_EARTH_FIXED_TARGETS:,}."
        )
    if errors:
        return jsonify({"success": False, "errors": errors}), 400
    run_list_id = live_source_store.store_payload(_RUN_LIST_SOURCE, {"owner": get_user_id(), **lists})
    return jsonify({"success": True, "run_list_id": run_list_id})


def _with_stored_run_lists(params: dict, user_id: str) -> dict | None:
    """A copy of a loading route's params for the run record, with the lists
    behind its run_list_id restored. The params themselves are not changed:
    they build the loading page's target URL, which must stay short.

    Returns the params unchanged when there is no run_list_id, and None when
    the lists are unknown, expired, or belong to another user."""
    run_list_id = str(params.get("run_list_id") or "")
    if not run_list_id:
        return dict(params)
    stored = (
        live_source_store.retrieve_payload(run_list_id, include_consumed=True)
        if _RUN_LIST_ID_RE.fullmatch(run_list_id)
        else None
    )
    if not stored or stored.get("source") != _RUN_LIST_SOURCE or stored.get("owner") != str(user_id):
        return None
    restored = dict(params)
    for key, field in RUN_LIST_FIELDS.items():
        if stored.get(field) is not None:
            restored[key] = json.dumps(stored[field], separators=(",", ":"))
    return restored


def _run_lists_unavailable_page(title: str, heading: str):
    return _ready_run_error_page(RUN_LIST_UNAVAILABLE_MESSAGE, 410, title=title, heading=heading)


def _parse_live_epoch(value: str | None) -> _dt.datetime | None:
    if not value:
        return None
    try:
        # _to_utc, not a bare astimezone(): that would read a naive epoch as
        # server-local time and shift it by the host's offset.
        return _to_utc(_dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")))
    except (TypeError, ValueError):
        return None


def _resolve_scenario_epoch(
    params: dict,
    payload: dict | None = None,
    saved_tles: dict | None = None,
    is_saved_replay: bool = False,
) -> _dt.datetime:
    saved_candidates = (saved_tles or {}).get("scenario_epoch") if is_saved_replay else None
    for value in (
        params.get("scenario_epoch"),
        saved_candidates,
        (payload or {}).get("scenario_epoch"),
        params.get("epoch"),
    ):
        parsed = _parse_live_epoch(value)
        if parsed is not None:
            return parsed
    APP.logger.warning("scenario_epoch fallback used")
    return _dt.datetime.now(_dt.timezone.utc)


def _load_new_live_payload(params: dict) -> dict | None:
    live_source = str(params.get("live_source") or "category")
    payload_id = str(params.get("payload_id") or "")
    if live_source not in {"tle_list", "ids_names"}:
        return None
    if not get_live_source_selection_enabled():
        raise RuntimeError("This project uses a source mode that requires LIVE_SOURCE_SELECTION_V2.")
    if not payload_id:
        raise RuntimeError("Missing live TLE payload. Validate or restore the satellite set before running.")
    from engine_client import live_tles_payload

    data = live_tles_payload(payload_id)
    payload = data.get("payload") if isinstance(data, dict) else None
    if not isinstance(payload, dict) or not payload.get("satellites"):
        raise RuntimeError("TLE payload was not found or is empty.")
    return payload


def _dt_to_z(value: _dt.datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=_dt.timezone.utc)
    return value.astimezone(_dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_run_dt(value) -> _dt.datetime | None:
    return _parse_live_epoch(value)


def _clean_tle_records(records: list[dict] | None) -> list[dict]:
    cleaned: list[dict] = []
    for item in records or []:
        if not isinstance(item, dict):
            continue
        row = {k: item.get(k) for k in ("norad_id", "satname", "line1", "line2") if k in item}
        if row.get("line1") and row.get("line2"):
            cleaned.append(row)
    return cleaned


def _build_satrecs_from_tles(tles: list[dict]) -> list[dict]:
    if not HAS_SGP4:
        return []
    satellites: list[dict] = []
    for tle in tles or []:
        try:
            satrec = Satrec.twoline2rv(tle["line1"], tle["line2"], WGS72)
        except Exception:
            continue
        satname = str(tle.get("satname") or tle.get("norad_id") or "SAT")
        norad_id = tle.get("norad_id")
        satellites.append(
            {
                "id": satname,
                "name": satname,
                "satnum": norad_id,
                "norad_id": norad_id,
                "satrec": satrec,
                "base_raan_deg": 0.0,
            }
        )
    return satellites


def _satellite_identity(sat: dict, fallback: str = "Unknown") -> tuple[str, str]:
    sat_id = (
        sat.get("id") or sat.get("satname") or sat.get("name") or sat.get("norad_id") or sat.get("satnum") or fallback
    )
    sat_name = (
        sat.get("name") or sat.get("satname") or sat.get("id") or sat.get("norad_id") or sat.get("satnum") or sat_id
    )
    return str(sat_id), str(sat_name)


def _jsonable(value):
    if isinstance(value, _dt.datetime):
        return _dt_to_z(value)
    if isinstance(value, tuple):
        return [_jsonable(v) for v in value]
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    return value


def _new_live_run_enabled(params: dict) -> bool:
    return params.get("const_mode") == "live" and str(params.get("live_source") or "category") in {
        "tle_list",
        "ids_names",
    }


def _new_live_run_record(
    params: dict,
    payload: dict,
    us: UserState,
    analysis_mode: str,
    run_id: str | None = None,
    *,
    point_projection_keys: set[str] | None = None,
) -> dict:
    with us.progress.clutter_tally_lock:
        if run_id and run_id in us.progress.point_clutter_tally_by_run:
            point_clutter_tally = us.progress.point_clutter_tally_by_run[run_id].to_dict()
        else:
            point_clutter_tally = ClutterTally().to_dict()
    return {
        "kind": "live_source_selection_v2",
        "analysis_mode": analysis_mode,
        "user_id": get_user_id(),
        "live_source": str(params.get("live_source") or payload.get("source") or ""),
        "payload_id": str(params.get("payload_id") or payload.get("_payload_id") or ""),
        "provider": payload.get("provider"),
        "scenario_epoch": _dt_to_z(us.constellation_epoch),
        "using_saved_epoch": bool(us.using_saved_epoch),
        "sim_start_time": _dt_to_z(us.sim_start_time),
        "satellites": _clean_tle_records(payload.get("satellites")),
        "coverage_aoi": _jsonable(us.coverage_aoi),
        "point_analysis": {
            "session_active": us.point_analysis_session_active,
            "session_start": _dt_to_z(us.point_analysis_session_start),
            "session_duration": us.point_analysis_session_duration,
            "ground": _jsonable(us.point_analysis_ground),
            "rf_params": _jsonable(us.point_analysis_rf_params),
            "timesteps": _jsonable(us.live_point_analysis_timesteps),
            "csv_rows": _jsonable(us.live_point_analysis_csv_rows),
            "projection_keys": sorted(
                point_projection_keys if point_projection_keys is not None else us.live_point_analysis_projection_keys
            ),
            # Persist the run-local handover state so a restart / reconstructed
            # UserState continues the transition + collision logic instead of
            # treating the first post-restore poll as a brand-new run.
            "handover_state": _serialize_point_handover_state(us.point_handover_state),
            "last_instant_ms": us.last_point_analysis_instant_ms,
            "last_semantic_hash": us.last_point_analysis_semantic_hash,
            "replay_timesteps": _jsonable(us.precomputed_point_analysis_timesteps),
            "clutter_tally": point_clutter_tally,
            "run_window": _jsonable(us.point_analysis_run_window),
        },
        "coverage": {
            "session_active": us.live_session_active,
            "session_start": _dt_to_z(us.live_session_start),
            "session_duration": us.live_session_duration,
            "coverage_result_id": us.live_coverage_result_id,
            "configured_satellite_manifest": _jsonable(us.live_configured_satellite_manifest),
            "timesteps": _jsonable(us.live_session_timesteps),
        },
        "footprint": {
            "session_active": us.footprint_session_active,
            "session_start": _dt_to_z(us.footprint_session_start),
            "session_duration": us.footprint_session_duration,
            "timesteps": _jsonable(us.live_footprint_timesteps),
            "precomputed_footprints": _jsonable(us.precomputed_footprints),
            "rf_params": _jsonable(us.footprint_rf_params),
            "rx_power_threshold": us.footprint_rx_power_threshold,
            "polling_interval": us.cached_footprint_polling_interval,
            "replay_epoch": _dt_to_z(us.footprint_replay_epoch),
        },
        "cached_rf_params": _jsonable(us.cached_rf_params),
        # The replay cadence Save Project writes as step_s for this run.
        "cached_polling_interval": us.cached_polling_interval,
        "session_tles": _jsonable(us.session_tles),
        # The settings the run was started with, which Save Project writes.
        "run_settings": _run_settings_for(get_user_id(), run_id),
    }


def _store_new_live_run(
    params: dict,
    payload: dict | None,
    us: UserState,
    analysis_mode: str,
    run_id: str | None = None,
    *,
    point_projection_rows: list[dict] | None = None,
) -> str | None:
    if not payload or not _new_live_run_enabled(params):
        return None
    if run_id is None:
        reserved = getattr(g, "run_execution", None) if has_app_context() else None
        run_id = (
            reserved.run_id
            if reserved and reserved.user_id == get_user_id() and reserved.analysis_mode == analysis_mode
            else None
        )
    if point_projection_rows:
        # The initial Point sample is stored SQLite-first, like every poll: the
        # record lists its projection keys and the projection rows are inserted
        # in the same transaction as the record (REV4-06).
        projected_keys = set(us.live_point_analysis_projection_keys)
        projected_keys.update(str(row["key"]) for row in point_projection_rows)
        run = _new_live_run_record(params, payload, us, analysis_mode, run_id, point_projection_keys=projected_keys)
        run_id = live_source_store.store_run(run, run_id=run_id, projection_rows=point_projection_rows)
    else:
        run = _new_live_run_record(params, payload, us, analysis_mode, run_id)
        run_id = live_source_store.store_run(run, run_id=run_id)
    with us.run_registry_lock:
        execution = us.run_registry.get(run_id)
        if execution:
            execution.persisted = True
            execution.last_touched = time.monotonic()
    payload_id = run.get("payload_id")
    if payload_id:
        live_source_store.mark_payload_consumed(payload_id, run_id)
    return run_id


def _update_new_live_run(
    run_id: str | None,
    params: dict,
    payload: dict | None,
    us: UserState,
    analysis_mode: str,
    *,
    point_projection_rows: list[dict] | None = None,
) -> str:
    if not run_id or not payload:
        return "skipped"
    current = live_source_store.retrieve_run(run_id)
    if not current:
        # Best effort, as on main: an expired/missing record must not fail the
        # poll. (A persisted run that vanished is already refused with 404 by
        # _run_compute_guard before the route runs.)
        APP.logger.warning("live run update skipped for %s: run is missing or expired", run_id)
        return "skipped"
    with us.run_registry_lock:
        execution = us.run_registry.get(run_id)
    lock = execution.lock if execution else threading.RLock()
    with lock:
        expected_version = (
            execution.snapshot_version
            if execution is not None and execution.snapshot_version is not None
            else int(current.get("_state_version", 0))
        )
        expected_generation = (
            execution.snapshot_generation
            if execution is not None and execution.snapshot_generation is not None
            else int(current.get("_lifecycle_generation", 0))
        )
        if analysis_mode == "point":
            projected_keys = set(us.live_point_analysis_projection_keys)
            # Keys the run already records stay recorded: a commit without rows
            # (e.g. persisting a session stop after a CSV write failure) must not
            # drop the keys of samples SQLite already holds.
            projected_keys.update((current.get("point_analysis") or {}).get("projection_keys") or [])
            projected_keys.update(str(row["key"]) for row in (point_projection_rows or []))
            status = live_source_store.commit_point_run_cas(
                run_id,
                _new_live_run_record(
                    params,
                    payload,
                    us,
                    analysis_mode,
                    run_id,
                    point_projection_keys=projected_keys,
                ),
                expected_version=int(expected_version),
                expected_generation=int(expected_generation),
                projection_rows=point_projection_rows,
            )
        else:
            committed = live_source_store.update_run_cas(
                run_id,
                _new_live_run_record(params, payload, us, analysis_mode, run_id),
                expected_version=expected_version,
                expected_generation=expected_generation,
            )
            status = "committed" if committed else "conflict"
    if status == "conflict":
        raise LiveRunConflict("live run changed or was closed while updating")
    if status == "committed" and execution:
        execution.state_version = int(expected_version) + 1
        if execution.snapshot_version is not None:
            # This request's own commit is the new base for any later commit in the
            # same request (e.g. persisting a session stop after a CSV failure);
            # the old snapshot would make that second commit a false conflict.
            execution.snapshot_version = int(expected_version) + 1
    return status


def _close_new_live_run(
    run_id: str | None, params: dict, payload: dict | None, us: UserState, analysis_mode: str
) -> None:
    """Close a persisted run without version-gating against a concurrent poll."""
    if not run_id or not payload:
        return
    current = live_source_store.retrieve_run(run_id)
    if not current:
        raise RuntimeError("live run is missing or expired")
    with us.run_registry_lock:
        execution = us.run_registry.get(run_id)
    lock = execution.lock if execution else threading.RLock()
    with lock:
        committed = live_source_store.update_run_cas(
            run_id,
            _new_live_run_record(params, payload, us, analysis_mode, run_id),
            expected_version=None,
            expected_generation=int(current.get("_lifecycle_generation", 0)),
            new_lifecycle_state="closed",
            new_lifecycle_generation=int(current.get("_lifecycle_generation", 0)) + 1,
        )
    if not committed:
        raise LiveRunConflict("live run changed or was already closed")
    if execution:
        execution.state_version = int(current.get("_state_version", 0)) + 1
        execution.lifecycle_generation = int(current.get("_lifecycle_generation", 0)) + 1
        execution.lifecycle_state = "closed"


def _run_params_payload(run: dict | None) -> tuple[dict, dict] | tuple[None, None]:
    if not run:
        return None, None
    params = {
        "const_mode": "live",
        "live_source": run.get("live_source"),
        "payload_id": run.get("payload_id"),
    }
    payload = {
        "source": run.get("live_source"),
        "provider": run.get("provider"),
        "_payload_id": run.get("payload_id"),
        "satellites": run.get("satellites") or [],
    }
    return params, payload


def _retrieve_live_run(run_id: str) -> dict | None:
    if not run_id:
        return None
    try:
        run = live_source_store.retrieve_run(run_id)
    except Exception as exc:
        APP.logger.warning("live run retrieve skipped for %s: %s", run_id, exc)
        return None
    if not run or run.get("kind") != "live_source_selection_v2":
        return None
    return run


def _restore_new_live_run_from_request(
    us: UserState, expected_analysis: str | None = None
) -> tuple[str | None, dict | None]:
    run_id = str(request.args.get("run_id") or "")
    if not run_id:
        return None, None
    reserved_execution = getattr(g, "run_execution", None) if has_app_context() else None
    if reserved_execution is not None and reserved_execution.run_id != run_id:
        reserved_execution = None
    if reserved_execution is None:
        with us.run_registry_lock:
            reserved_execution = us.run_registry.get(run_id)
    if (
        reserved_execution is not None
        and not reserved_execution.persisted
        and not getattr(reserved_execution, "user_state_run", False)
    ):
        if expected_analysis and reserved_execution.analysis_mode != expected_analysis:
            raise RunBindingError("run analysis mode mismatch")
        if reserved_execution.lifecycle_state == "failed":
            return run_id, {
                "analysis_mode": reserved_execution.analysis_mode,
                "_lifecycle_state": "failed",
                "run_failure": reserved_execution.failure,
            }
        if reserved_execution.lifecycle_state == "closed":
            raise RunBindingError("run is closed")
        return run_id, None
    run = _retrieve_live_run(run_id)
    if not run:
        # Unknown/expired: the route reports it (main's per-route messages).
        return run_id, None
    # Ownership: a run stamped with another user's id is never restored. The
    # strict binding (_bind_execution_run / _run_compute_guard) also rejects a
    # stored run that carries no user id before any route reaches this point.
    if run.get("user_id") not in (None, get_user_id()):
        raise RunBindingError("foreign live run")
    if expected_analysis and run.get("analysis_mode") != expected_analysis:
        raise RunBindingError("run analysis mode mismatch")
    cached_rf = run.get("cached_rf_params")
    if isinstance(cached_rf, dict) and str(cached_rf.get("rf_schema_version")) == "1":
        return run_id, None
    if run.get("_lifecycle_state") == "closed":
        raise RunBindingError("run is closed")
    restored_execution = _bind_execution_run(us, run_id, expected_analysis or str(run.get("analysis_mode") or "point"))

    # Shared run context (main): satellites, epoch, AOI, cached RF, TLEs.
    us.constellation_sats = _build_satrecs_from_tles(run.get("satellites") or [])
    us.constellation_epoch = _parse_run_dt(run.get("scenario_epoch"))
    us.using_saved_epoch = bool(run.get("using_saved_epoch"))
    us.sim_start_time = _parse_run_dt(run.get("sim_start_time"))
    coverage_aoi = run.get("coverage_aoi")
    _validate_saved_aoi_clutter(coverage_aoi)
    us.coverage_aoi = coverage_aoi
    us.cached_rf_params = _load_saved_rf_settings(cached_rf, label="cached_rf_params") if cached_rf else {}
    us.session_tles = run.get("session_tles")
    if isinstance(run.get("run_settings"), dict) and _run_settings_for(get_user_id(), run_id) is None:
        # Records rebuilt from the restored run keep its settings (R6-01).
        _record_run_settings_for_run(get_user_id(), run_id, run["run_settings"])

    if expected_analysis in {None, "point"}:
        point = run.get("point_analysis") or {}
        us.point_analysis_session_active = bool(point.get("session_active"))
        us.point_analysis_session_start = _parse_run_dt(point.get("session_start"))
        us.point_analysis_session_duration = float(point.get("session_duration") or 0.0)
        ground = point.get("ground")
        us.point_analysis_ground = tuple(ground) if isinstance(ground, list) else ground
        point_rf = point.get("rf_params")
        raw_point_rf = copy.deepcopy(point_rf) if isinstance(point_rf, dict) else None
        us.point_analysis_rf_params = (
            _load_saved_rf_settings(point_rf, label="point_analysis.rf_params") if point_rf else {}
        )
        us.live_point_analysis_timesteps = point.get("timesteps") or []
        us.precomputed_point_analysis_timesteps = point.get("replay_timesteps") or []
        # A record minted before run windows existed has none: clear rather than
        # keep whatever another tab's run left in the shared UserState.
        run_window = point.get("run_window")
        us.point_analysis_run_window = run_window if isinstance(run_window, dict) else None
        with us.progress.clutter_tally_lock:
            us.progress.point_clutter_tally_by_run.setdefault(
                run_id, ClutterTally.from_dict(point.get("clutter_tally"))
            )
            _trim_point_run_clutter_tallies(us.progress, run_id)
        # Earth-fixed run-local state: CSV projection and handover continuity.
        us.live_point_analysis_csv_rows = point.get("csv_rows") or []
        us.live_point_analysis_projection_keys = set(point.get("projection_keys") or [])
        # Restore the handover state so transition/collision logic survives a
        # restart (see the matching persist block in _new_live_run_record).
        current_scope = _point_handover_scope(run_id, us.point_analysis_rf_params)
        us.point_handover_state = _restore_point_handover_state(point.get("handover_state"), current_scope)
        # Version-1 recordings were persisted with a hash of the V1 RF block,
        # while the loaded run now uses the normalized V2 block.  Restore those
        # records once and re-key them to the normalized scope so subsequent
        # polls continue the same handover history.
        if not us.point_handover_state and raw_point_rf:
            legacy_scope = _point_handover_scope(run_id, raw_point_rf)
            if legacy_scope != current_scope:
                legacy_state = _restore_point_handover_state(point.get("handover_state"), legacy_scope)
                us.point_handover_state = _rekey_point_handover_state_scope(legacy_state, legacy_scope, current_scope)
        us.last_point_analysis_instant_ms = point.get("last_instant_ms")
        us.last_point_analysis_semantic_hash = point.get("last_semantic_hash")
        if restored_execution is None or not restored_execution.point_projection_repaired:
            # A locked CSV leaves the run unrepaired, so the next request retries.
            if _repair_point_run_csv(run_id, point, us.point_analysis_rf_params) and restored_execution is not None:
                restored_execution.point_projection_repaired = True

    if expected_analysis in {None, "coverage"}:
        coverage = run.get("coverage") or {}
        us.live_session_active = bool(coverage.get("session_active"))
        us.live_session_start = _parse_run_dt(coverage.get("session_start"))
        us.live_session_duration = float(coverage.get("session_duration") or 0.0)
        us.live_coverage_result_id = coverage.get("coverage_result_id")
        us.live_configured_satellite_manifest = coverage.get("configured_satellite_manifest") or []
        us.live_session_timesteps = coverage.get("timesteps") or []

    if expected_analysis in {None, "footprint"}:
        footprint = run.get("footprint") or {}
        us.footprint_session_active = bool(footprint.get("session_active"))
        us.footprint_session_start = _parse_run_dt(footprint.get("session_start"))
        us.footprint_session_duration = _clamp_restored_session_duration(footprint.get("session_duration"))
        us.live_footprint_timesteps = footprint.get("timesteps") or []
        us.precomputed_footprints = footprint.get("precomputed_footprints") or []
        footprint_rf = footprint.get("rf_params")
        us.footprint_rf_params = (
            _load_saved_rf_settings(footprint_rf, label="footprint.rf_params") if footprint_rf else {}
        )
        us.footprint_rx_power_threshold = float(footprint.get("rx_power_threshold") or us.footprint_rx_power_threshold)
        us.cached_footprint_polling_interval = _get_int(
            footprint,
            "polling_interval",
            LIVE_POLL_INTERVAL_DEFAULT_S,
            min_val=LIVE_POLL_INTERVAL_MIN_S,
            max_val=LIVE_POLL_INTERVAL_MAX_S,
        )
        # A record minted before these bounds existed can carry an out-of-range cadence,
        # and refresh_sec -- not cached_footprint_polling_interval -- is what
        # /footprint?ready=1 renders into data-refresh-sec and the viewer polls at. If
        # the gap between two appends outlasts RUN_OUTPUT_IDLE_GRACE_SECONDS the prune
        # deletes the folder mid-recording, which is PH3-50. Clamp it here; for a live
        # footprint run the prepare path sets the two to the same value anyway.
        if "refresh_sec" in us.cached_rf_params:
            us.cached_rf_params["refresh_sec"] = _get_int(
                us.cached_rf_params,
                "refresh_sec",
                LIVE_POLL_INTERVAL_DEFAULT_S,
                min_val=LIVE_POLL_INTERVAL_MIN_S,
                max_val=LIVE_POLL_INTERVAL_MAX_S,
            )
        # The duration half of the same pair: it is what /footprint?ready=1 renders and
        # what bounds the window the grace's docstring appeals to. Floored, unlike
        # footprint_session_duration above, because this one is a duration *setting*
        # rendered to the viewer rather than a remaining-time budget where zero has to
        # keep meaning "no session". Session end stays server-authoritative either way.
        if "duration_h" in us.cached_rf_params:
            us.cached_rf_params["duration_h"] = _get_float(
                us.cached_rf_params,
                "duration_h",
                LIVE_RECORDING_DURATION_DEFAULT_H,
                min_val=LIVE_RECORDING_DURATION_MIN_H,
                max_val=LIVE_RECORDING_DURATION_MAX_H,
            )
        us.footprint_replay_epoch = _parse_run_dt(footprint.get("replay_epoch"))
    return run_id, run


@APP.route("/api/custom_antenna/store_viewer_payload", methods=["POST"])
@login_required
@custom_antenna_csrf_required
@custom_antenna_rate_limited
def store_custom_antenna_viewer_payload():
    body = request.get_json(silent=True) or {}
    payload = body.get("custom_antenna")
    if not isinstance(payload, dict):
        return _custom_antenna_error_response(
            code=CustomAntennaErrorCode.VIEWER_INVALID_PAYLOAD,
            message="Missing custom antenna payload.",
            status=400,
        )

    normalized = normalize_custom_antenna(payload)
    # veeresh (2026-11-11): viewer cache only. This payload comes from the
    # browser, so it is never written to Current as the user's pattern --
    # only the upload routes store a pattern, as the parsed source file.
    handle = _store_custom_antenna_viewer_payload(normalized)
    return jsonify(
        {
            "success": True,
            "custom_pattern_id": handle,
            "custom_antenna": normalized,
            "summary": _custom_antenna_summary(normalized, normalized.get("filename") or "custom-pattern"),
        }
    )


def _store_uploaded_custom_antenna_pattern(
    source_format: str, raw: bytes, filename: str, frequency_hz, payload: dict
) -> dict | None:
    """Keep an accepted upload's file in Current (custom_antenna.csv or
    custom_antenna.ffd) with its meta record; replaces any earlier pattern.
    `raw` is the uploaded bytes, stored unchanged (a BOM included, review
    156-H; Issue #149 asks for the file "with its content unchanged").

    Only a usable pattern is stored, as with the JSON persistence this
    replaces: a parse can succeed yet be marked invalid (e.g. a CSV sent
    without frequency_hz -> missing_frequency_hz), and storing that would
    replace the user's previous working pattern with an unusable one.

    veeresh (2026-11-11): `frequency_hz` is stored exactly as the request sent
    it to the parser (a string from the form, or None) -- not converted -- so
    parsing the stored file again yields the identical payload. A write
    failure is logged and returns None; the upload route then reports an
    error (review 156-B), since Save and runs read the stored file.
    Returns the meta record, or None if it was not stored.
    """
    if not _custom_antenna_payload_is_valid(payload):
        return None
    try:
        return write_custom_antenna_pattern(
            _current_custom_antenna_dir(),
            CUSTOM_ANTENNA_REF_BY_FORMAT[source_format],
            raw,
            filename=filename,
            frequency_hz=frequency_hz,
        )
    except (OSError, ValueError):
        APP.logger.warning("Failed to store uploaded custom antenna %s pattern", source_format, exc_info=True)
        return None


def _custom_antenna_upload_input_error(source_format: str, filename: str, frequency_hz):
    """Review 156-B: refuse, before parsing, an upload whose file name or
    frequency the store would reject -- otherwise the parse succeeds, the
    pattern cannot be stored, and the page holds a pattern Save never sees.
    Returns an error response, or None."""
    meta_errors = validate_custom_antenna_meta(
        {
            "custom_antenna_ref": CUSTOM_ANTENNA_REF_BY_FORMAT[source_format],
            "custom_antenna_filename": filename,
            "custom_antenna_frequency_hz": frequency_hz,
        }
    )
    if not meta_errors:
        return None
    return _custom_antenna_error_response(
        code="ca_upload_invalid_input",
        message="Custom antenna upload rejected: check the file name and the frequency.",
        detail="; ".join(meta_errors),
        filename=filename,
        source_format=source_format,
        status=422,
    )


def _custom_antenna_upload_response(source_format: str, raw: bytes, filename: str, frequency_hz, payload: dict):
    """Store an accepted upload and build the route's response.

    Review 156-B: a valid pattern the server could not store is an error, not
    a success -- Save and runs read the stored file, not this response. A
    pattern that parsed but is marked invalid (e.g. a CSV with no frequency)
    is not stored and still returns 200 with its validation, as before.
    """
    pattern_file = _store_uploaded_custom_antenna_pattern(source_format, raw, filename, frequency_hz, payload)
    if pattern_file is None and _custom_antenna_payload_is_valid(payload):
        return _custom_antenna_error_response(
            code="ca_upload_store_failed",
            message="The custom antenna pattern could not be stored on the server. Upload it again.",
            filename=filename,
            source_format=source_format,
            status=500,
        )
    handle = _store_custom_antenna_viewer_payload(payload)
    return jsonify(
        {
            "success": True,
            "custom_pattern_id": handle,
            "custom_antenna": payload,
            "summary": _custom_antenna_summary(payload, filename),
            "pattern_file": pattern_file,
        }
    )


@APP.route("/api/custom_antenna/clear", methods=["POST"])
@login_required
@custom_antenna_csrf_required
def clear_custom_antenna_pattern_route():
    """Remove the stored pattern from the user's Current folder (the form's
    Clear button, and a new/reset project), so a later save cannot pick up a
    pattern the user removed."""
    try:
        clear_custom_antenna_pattern(_current_custom_antenna_dir())
    except OSError as exc:
        return _filesystem_error("Failed to clear the custom antenna pattern", exc)
    return jsonify({"success": True})


@APP.route("/api/custom_antenna/upload_csv", methods=["POST"])
@login_required
@custom_antenna_csrf_required
@custom_antenna_rate_limited
def upload_custom_antenna_csv():
    uploaded, error_response = _read_custom_pattern_upload({".csv"})
    if error_response is not None:
        return error_response
    filename, text, raw = uploaded
    frequency_hz = request.form.get("frequency_hz") or request.args.get("frequency_hz")
    input_error = _custom_antenna_upload_input_error("csv", filename, frequency_hz)
    if input_error is not None:
        return input_error
    try:
        payload = parse_custom_antenna_csv_text(text, filename=filename, frequency_hz=frequency_hz)
    except CustomAntennaCsvError as exc:
        return _custom_antenna_error_response(
            code=exc.code,
            message="Custom antenna CSV validation failed.",
            detail=exc.detail or str(exc),
            line_no=exc.line_no,
            filename=filename,
            source_format="csv",
            status=422,
        )

    return _custom_antenna_upload_response("csv", raw, filename, frequency_hz, payload)


@APP.route("/api/custom_antenna/upload_ffd", methods=["POST"])
@login_required
@custom_antenna_csrf_required
@custom_antenna_rate_limited
def upload_custom_antenna_ffd():
    uploaded, error_response = _read_custom_pattern_upload({".ffd"})
    if error_response is not None:
        return error_response
    filename, text, raw = uploaded
    frequency_hz = request.form.get("frequency_hz") or request.args.get("frequency_hz")
    input_error = _custom_antenna_upload_input_error("ffd", filename, frequency_hz)
    if input_error is not None:
        return input_error
    try:
        payload = parse_custom_antenna_ffd_text(text, filename=filename, frequency_hz=frequency_hz)
    except CustomAntennaFfdError as exc:
        return _custom_antenna_error_response(
            code=exc.code,
            message="Custom antenna FFD validation failed.",
            detail=exc.detail or str(exc),
            line_no=exc.line_no,
            filename=filename,
            source_format="ffd",
            status=422,
        )

    return _custom_antenna_upload_response("ffd", raw, filename, frequency_hz, payload)


@APP.route("/view")
@login_required
@_run_compute_guard("point")
@_serialize_point_live_state
def view():
    """Point analysis viewer (Cesium + RSSI plot)."""
    user_id = get_user_id()
    us = get_user_state(user_id)
    execution = _bind_execution_run(us, request.args.get("run_id"), "point")
    execution = execution or getattr(g, "run_execution", None)
    if execution and execution.lifecycle_state == "failed":
        return _earth_fixed_failed_response(execution.failure, execution.run_id)

    params = _upgrade_legacy_rf_settings_for_read(request.args.to_dict())
    # #131: the Analysis min_el_deg is the run's only elevation mask; ignore an
    # RF min_elevation_deg (old run URL or hand-made request), as the CLI does.
    params.pop("min_elevation_deg", None)
    _restore_new_live_run_from_request(us, "point")

    if params.get("replay_mode") == "1":
        point_timesteps = us.precomputed_point_analysis_timesteps
        if not point_timesteps:
            return "No replay data loaded. Please load a project with recorded session first.", 400

        epoch_iso = params.get("epoch_iso") or (us.constellation_epoch.isoformat() if us.constellation_epoch else None)
        step_s = float(params.get("step_s", 5))
        first_ts = point_timesteps[0]
        replay_points = first_ts.get("points") or first_ts.get("satellites") or []
        point_lat = _get_float(params, "lat", 0.0)
        point_lon = _get_float(params, "lon", 0.0)
        min_el_deg = _get_float(params, "min_el_deg", 10.0, min_val=0.0, max_val=90.0)
        eirp_dbw = float(us.cached_rf_params.get("eirp_dbw") or params.get("eirp", 50.0))
        rx_gain_dbi = float(us.cached_rf_params.get("rx_gain_dbi") or params.get("rx_gain", 0.0))
        freq_hz = float(us.cached_rf_params.get("frequency_hz") or us.cached_rf_params.get("freq_hz") or 12e9)
        freq_ghz = freq_hz / 1e9
        system_noise_temp_k = float(us.cached_rf_params.get("system_noise_temp_k") or 290.0)
        g_over_t_db_per_k = rx_gain_dbi - 10.0 * math.log10(system_noise_temp_k)
        replay_pointing_mode = us.cached_rf_params.get("pointing_mode", "nadir")
        replay_targets = us.cached_rf_params.get("targets", [])

        by_sat: dict[str, dict] = {}
        for idx, ts in enumerate(point_timesteps):
            iso = ts.get("time_iso") or ts.get("timestamp") or epoch_iso
            for sat in ts.get("points") or ts.get("satellites") or []:
                sat_name = str(
                    sat.get("name") or sat.get("satname") or sat.get("id") or sat.get("norad_id") or f"SAT-{idx + 1}"
                )
                sat_id = str(sat.get("id") or sat.get("norad_id") or sat_name)
                entry = by_sat.setdefault(
                    sat_id,
                    {
                        "id": sat_id,
                        "name": sat_name,
                        "positions": [],
                    },
                )
                # Display positions only; the recorded lat/lon/alt and RF stay as saved.
                x_m, y_m, z_m = geodetic_to_ecef(
                    float(sat.get("lat", 0.0)),
                    float(sat.get("lon", 0.0)),
                    float(sat.get("alt_km", 0.0)) * 1000.0,
                )
                entry["positions"].extend([iso, x_m, y_m, z_m, 0.0, 0.0, 0.0])

        js_config = {
            "satellites": list(by_sat.values()),
            "planeMeta": [],
            "ringSeries": [],
            "groundLat": point_lat,
            "groundLon": point_lon,
            "minElDeg": min_el_deg,
            "eirpDbw": eirp_dbw,
            "rxGainDbi": rx_gain_dbi,
            "txBwDeg": float(us.cached_rf_params.get("beamwidth_deg") or 3.0),
            "freqHz": freq_hz,
            "txDbw": 0,
            "txGainDbi": eirp_dbw,
            "additionalLossesDb": float(us.cached_rf_params.get("additional_losses_db") or 0.0),
            "polarizationLossDb": float(us.cached_rf_params.get("polarization_loss_db") or 0.0),
            "antennaModel": us.cached_rf_params.get("antenna_model", "gaussian"),
            "apertureRadiusM": 1.0,
            "maxGainDbi": 30.0,
            "lnDb": -20.0,
            "ellipticityRatio": 1.0,
            "altKm": replay_points[0].get("alt_km", 0.0) if replay_points else 0.0,
            "durationH": max(len(point_timesteps) * step_s / 3600.0, step_s / 3600.0),
            "stepS": step_s,
            "startIso": epoch_iso or first_ts.get("time_iso"),
            "constMode": "replay",
            "pointingMode": replay_pointing_mode,
            "targets": replay_targets,
            "cesiumToken": _current_cesium_token(),
            "rxPowerSeries": {},
            "satelliteRx": {},
            "maxDurationS": len(point_timesteps) * step_s,
        }
        return render_template(
            "point_analysis.html",
            cesium_base_url="/cesium/",
            cesium_token=_current_cesium_token(),
            config=js_config,
            const_mode="replay",
            const_info_html=f'<span class="stat">Replay</span><span class="stat">{len(by_sat)} satellites</span>',
            point_lat=point_lat,
            point_lon=point_lon,
            min_el_deg=min_el_deg,
            eirp_dbw=eirp_dbw,
            rx_gain_dbi=rx_gain_dbi,
            freq_ghz=freq_ghz,
            g_over_t_db_per_k=g_over_t_db_per_k,
            duration_h=max(len(point_timesteps) * step_s / 3600.0, step_s / 3600.0),
            attribution_context=_build_attribution_context(us.cached_rf_params, "replay"),
        )

    _http_result = None
    initial_point_result = None
    deferred_initial_csv = None

    # Check for SGP4
    if not HAS_SGP4:
        return "<html><body><h3 style='color:red;'>SGP4 not installed. Run: pip install sgp4</h3></body></html>"

    # Parse parameters
    const_mode = params.get("const_mode", "synthetic")
    geo_source = params.get("geo_source", "manual")
    params.get("analysis_mode", "point")
    prepare_mode = params.get("prepare") == "1"
    ready_mode = params.get("ready") == "1"

    preparation_run_id = ""
    if prepare_mode:
        preparation_run_id = str(params.get("run_id") or (execution.run_id if execution else uuid.uuid4().hex))
        params["run_id"] = preparation_run_id
        _register_point_preparation(us, preparation_run_id)

        @after_this_request
        def _publish_preparation_result(response):
            payload = response.get_json(silent=True)
            error = payload.get("error") if isinstance(payload, dict) else None
            if response.status_code >= 400 or error:
                _finish_point_preparation(
                    us,
                    preparation_run_id,
                    error=error or f"Preparation failed with status {response.status_code}",
                )
            elif isinstance(payload, dict) and payload.get("ready"):
                _finish_point_preparation(us, preparation_run_id)
            elif us.progress.complete:
                _finish_point_preparation(us, preparation_run_id, error=us.progress.error)
            return response

    # Every mode goes through the loading/progress flow, as Coverage does. A
    # direct /view load ran the whole computation inside the page request, so a
    # large Synthetic/GEO run outlasted nginx's proxy_read_timeout and the user
    # got a 504. The loading page survives that: its progress poll still opens
    # the ready page once prepare finishes, and ready renders from the cache.
    if not prepare_mode and not ready_mode:
        query_params = _slim_loading_query_params({k: v for k, v in params.items() if k not in ["prepare", "ready"]})
        query_string = "&".join(f"{k}={url_quote(str(v), safe='')}" for k, v in query_params.items())
        return redirect(f"/view_loading?{query_string}")

    params = _hydrate_current_custom_antenna_params(
        _resolve_custom_antenna_viewer_params(params),
        user_id=user_id,
    )

    # Reset progress for new preparation
    if prepare_mode:
        us.progress.reset()
        us.engine_cancel_event.clear()
        _remove_stale_last_run_config_from_current()
        us.progress.add_message("Starting point analysis...")

    if const_mode == "geo":
        timing_error = _validate_geo_point_timing(params)
        if timing_error:
            us.progress.error = timing_error
            us.progress.complete = True
            if prepare_mode:
                return jsonify({"ready": False, "error": timing_error}), 400
            return _ready_run_error_page(timing_error, 400)

    if const_mode == "fixed":
        fixed_satellite_error = _validate_fixed_satellite_params(params)
        if fixed_satellite_error:
            us.progress.error = fixed_satellite_error
            us.progress.complete = True
            if prepare_mode:
                return jsonify({"ready": False, "error": fixed_satellite_error}), 400
            return _ready_run_error_page(fixed_satellite_error, 400)

    ground_error = _validate_point_ground_params(params)
    if ground_error:
        us.progress.error = ground_error
        us.progress.complete = True
        if prepare_mode:
            return jsonify({"ready": False, "error": ground_error}), 400
        return _ready_run_error_page(ground_error, 400)

    # Before the RF checks, so nadir and Earth-fixed give one error for it.
    min_el_error = _validate_analysis_min_elevation(params, "point")
    if min_el_error:
        us.progress.error = min_el_error
        us.progress.complete = True
        if prepare_mode:
            return jsonify({"ready": False, "error": min_el_error}), 400
        return _ready_run_error_page(min_el_error, 400)

    # RF parameters (common to both modes)
    invalid_rf_response = _reject_invalid_cn_rf_inputs(params)
    if invalid_rf_response is not None:
        return invalid_rf_response
    rf = parse_rf_params(params, path_default_min_elevation_deg=10.0)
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
    point_clutter_mode = rf["clutter_mode"]
    point_clutter_percentile = rf["clutter_percentile"]
    additional_losses_db = rf["additional_losses_db"]
    polarization_loss_db = rf["polarization_loss_db"]
    system_noise_temp_k = rf["system_noise_temp_k"]
    bandwidth_hz = rf["bandwidth_hz"]
    atmospheric_mode = rf.get("atmospheric_mode", "disable")
    availability_percent = rf.get("availability_percent", 99.0)
    digital_link = rf["digital_link"]
    mcs_selection = rf["mcs_selection"]
    modulation = rf["modulation"]
    code_rate = rf["code_rate"]
    shannon_attenuation_factor = rf["shannon_attenuation_factor"]
    overhead_percent = rf["overhead_percent"]
    compute_pfd = rf["compute_pfd"]
    pfd_limit_band = rf["pfd_limit_band"]
    pfd_ref_bw_hz = rf["pfd_ref_bw_hz"]
    pfd_l0_dbw_m2 = rf["pfd_l0_dbw_m2"]
    pfd_l25_dbw_m2 = rf["pfd_l25_dbw_m2"]

    # Ground point parameters
    point_lat = _get_float(params, "lat", 12.9716)
    point_lon = _get_float(params, "lon", 77.5946)
    min_el_deg = _get_float(params, "min_el_deg", 10.0, min_val=0.0, max_val=90.0)

    # Time parameters (different for synthetic vs live mode)
    if const_mode == "live":
        # Live mode: polling interval and recording duration
        polling_interval_s = _get_float(
            params,
            "polling_interval_s",
            float(LIVE_POLL_INTERVAL_DEFAULT_S),
            min_val=float(LIVE_POLL_INTERVAL_MIN_S),
            max_val=float(LIVE_POLL_INTERVAL_MAX_S),
        )
        duration_h = _get_float(
            params,
            "live_recording_duration_h",
            LIVE_RECORDING_DURATION_DEFAULT_H,
            min_val=LIVE_RECORDING_DURATION_MIN_H,
            max_val=LIVE_RECORDING_DURATION_MAX_H,
        )
        step_s = polling_interval_s
    else:
        # Synthetic and GEO simulation duration and time step. GEO validates
        # raw input above before this parser can clamp it.
        duration_h = _get_float(params, "duration_h", 6.0, min_val=0.1, max_val=48.0)
        step_s = _get_float(
            params,
            "step_s",
            60.0,
            min_val=60.0 if const_mode == "geo" else 1.0,
            max_val=3600.0 if const_mode == "geo" else 600.0,
        )
    start_dt = _dt.datetime.now(_dt.timezone.utc)
    # The window the engine is asked to sample, for the Access Report's
    # run-window sidecar (KD-ORB-2). Set only where it is known exactly.
    run_window_start: _dt.datetime | None = None
    run_window_end: _dt.datetime | None = None

    # Check if we can use cached data (skip computation in ready mode)
    view_cache_fingerprint = _point_view_cache_fingerprint(params, rf, const_mode)
    view_run_id = str(params.get("run_id") or "") if ready_mode else ""
    prepared_view_data = us.progress.prepared_view_data_by_run.get(view_run_id)
    if prepared_view_data is not None:
        us.progress.prepared_view_data_by_run.pop(view_run_id)
        us.progress.prepared_view_data_by_run[view_run_id] = prepared_view_data
    use_cached_data = bool(
        ready_mode
        and prepared_view_data
        and prepared_view_data.get("fingerprint") == view_cache_fingerprint
        and prepared_view_data.get("const_mode") == const_mode
    )
    if ready_mode and not view_run_id:
        return _ready_run_error_page("This viewer link is missing its run ID. Start a new preparation.", 400)
    if ready_mode:
        if not prepared_view_data:
            return _ready_run_error_page("This prepared run has expired. Start a new preparation.", 410)
        if not use_cached_data:
            return _ready_run_error_page("The request changed after preparation. Start a new preparation.", 409)
    sat_data = None
    new_live_payload = None
    restored_view = prepared_view_data if use_cached_data and const_mode != "live" else None

    # Build constellation based on mode
    if restored_view is not None:
        period = restored_view["period"]
        start_iso = restored_view["start_iso"]
        sat_data = restored_view["sat_data"]
        plane_meta = restored_view["plane_meta"]
        ring_series = restored_view["ring_series"]
        constellation_name = restored_view["constellation_name"]
        alt_km = restored_view["alt_km"]
        inc_deg = restored_view["inc_deg"]
        num_planes = restored_view["num_planes"]
        sats_per_plane = restored_view["sats_per_plane"]
        fixed_sat_lat = restored_view.get("fixed_sat_lat", 0.0)
        fixed_sat_lon = restored_view.get("fixed_sat_lon", 0.0)
    elif const_mode == "live":
        # Live satellite mode
        category_id = _get_int(params, "live_constellation", 52)
        tle_source = _get_str(params, "tle_source", "celestrak")
        max_sats = _get_int(params, "max_sats", 100, min_val=10, max_val=500)
        live_source = str(params.get("live_source") or "category")
        if live_source in {"tle_list", "ids_names"}:
            try:
                new_live_payload = _load_new_live_payload(params)
                max_sats = len(new_live_payload.get("satellites", []))
                tle_source = new_live_payload.get("provider") or "user_tle"
            except Exception as e:
                if prepare_mode:
                    us.progress.error = str(e)
                    us.progress.complete = True
                    return jsonify({"ready": False, "error": str(e)})
                return f"<html><body><h3 style='color:red;'>{html.escape(str(e))}</h3></body></html>", 400
        constellation_name = _get_constellation_name(category_id)

        # Use cached data if available
        if use_cached_data:
            cached = prepared_view_data
            period = cached["period"]
            start_iso = cached["start_iso"]
            plane_meta = cached["plane_meta"]
            ring_series = cached["ring_series"]
            constellation_name = cached["constellation_name"]
            alt_km = cached["alt_km"]
            inc_deg = cached["inc_deg"]
            num_planes = cached["num_planes"]
            sats_per_plane = cached["sats_per_plane"]
            # Keep the ready-page first frame on the same simulation timestamp
            # prepared during Run. Polling will advance from that same epoch.
            sat_data = cached["sat_data"]
        else:
            # Fetch live satellites with progress updates
            # Fetch TLEs and store in CONSTELLATION_SATS for polling
            # (reuses coverage constellation infrastructure)
            # Check if using saved TLEs from project
            use_saved_tles = params.get("use_saved_tles") == "1" and us.saved_project_tles and new_live_payload is None
            if use_saved_tles:
                saved_category_id = us.saved_project_tles.get("category_id")
                saved_tle_source = us.saved_project_tles.get("tle_source")
                if (
                    saved_category_id is None
                    or int(saved_category_id) != int(category_id)
                    or (saved_tle_source and saved_tle_source != tle_source)
                ):
                    APP.logger.info(
                        "Ignoring saved TLEs for category/source %s/%s; selected %s/%s",
                        saved_category_id,
                        saved_tle_source,
                        category_id,
                        tle_source,
                    )
                    use_saved_tles = False

            # Parse saved epoch for reproducibility
            saved_epoch = None
            preloaded_tles = None
            preloaded_origin = None
            if new_live_payload is not None:
                preloaded_tles = new_live_payload.get("satellites")
                preloaded_origin = _live_payload_tles_origin(new_live_payload, live_source)
                saved_epoch = _resolve_scenario_epoch(params, new_live_payload)
                constellation_name = "User TLEs" if live_source == "tle_list" else "Selected satellites"
            elif use_saved_tles:
                preloaded_tles = us.saved_project_tles.get("satellites")
                preloaded_origin = _saved_project_tles_origin(us.saved_project_tles)
                saved_epoch = _resolve_scenario_epoch(params, saved_tles=us.saved_project_tles, is_saved_replay=True)

            if prepare_mode:
                us.progress.add_message(f"Mode: Live {constellation_name} satellites")

            try:
                satellites = build_live_coverage_constellation(
                    category_id=category_id,
                    max_sats=max_sats,
                    tle_source=tle_source,
                    preloaded_tles=preloaded_tles,
                    saved_epoch=saved_epoch,
                    user_id=user_id,
                    preloaded_origin=preloaded_origin,
                )
            except Exception as e:
                if prepare_mode:
                    us.progress.error = str(e)
                    us.progress.complete = True
                    return jsonify({"ready": False, "error": str(e)})
                source_name = "Celestrak" if tle_source == "celestrak" else "N2YO"
                # Escaped: this exception wraps a live HTTP fetch from CelesTrak
                # or N2YO, so the message can carry third-party response content
                # into a page rendered for an authenticated user. The equivalent
                # handler at :3503 already escapes; this one did not, and there
                # is no CSP to contain the result (SEC-014).
                return f"""<html><body style="background:#0c1220;color:#e8f0ff;padding:40px;font-family:Arial;">
                <h3 style='color:#ff6b6b;'>Failed to fetch live satellites from {source_name}</h3>
                <p>{html.escape(str(e))}</p>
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
                load_error = _live_tle_load_error(
                    live_source,
                    len(preloaded_tles or []),
                    constellation_name,
                    category_id,
                )
                if prepare_mode:
                    us.progress.error = load_error
                    us.progress.complete = True
                    return jsonify({"ready": False, "error": load_error})
                return f"<html><body><h3 style='color:red;'>{html.escape(load_error)}</h3></body></html>"

            # Propagate to appropriate time for initial display (live mode uses polling)
            # For TLE reproducibility: use saved epoch if available, otherwise current time
            if us.using_saved_epoch and us.constellation_epoch:
                initial_sim_time = us.constellation_epoch
                print(f"[PrepareView] Using saved epoch for initial propagation: {initial_sim_time.isoformat()}")
            else:
                initial_sim_time = _dt.datetime.now(_dt.timezone.utc)
            initial_positions = propagate_satellite_positions(
                initial_sim_time, user_id=user_id, pointing_mode=rf.get("pointing_mode", "nadir")
            )

            if prepare_mode:
                us.progress.add_message(f"Fetched {len(satellites)} satellites")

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

            # Use recording duration (already capped at 2h from form)
            us.point_analysis_session_duration = duration_h * 3600.0
            us.point_analysis_session_active = True
            us.point_analysis_session_start = _dt.datetime.now(_dt.timezone.utc)
            us.point_analysis_ground = (point_lat, point_lon)
            us.live_point_analysis_timesteps = []
            us.live_point_analysis_csv_rows = []
            us.live_point_analysis_projection_keys = set()
            # Fresh run: no prior serving context or accepted instant to inherit.
            us.point_handover_state = {}
            us.last_point_analysis_instant_ms = None
            us.cached_polling_interval = step_s
            us.point_analysis_rf_params = {
                "min_el_deg": min_el_deg,
                "min_elevation_deg": rf.get("min_elevation_deg", min_el_deg),
                "freq_hz": freq_hz,
                "eirp_dbw": eirp_dbw,
                "rx_gain_dbi": rx_gain_dbi,
                "beamwidth_deg": tx_bw_deg,
                # Earth-fixed runs carry the atmosphere settings: they are part of
                # the pointing-config hash / handover key and of highest-C/N
                # availability. A nadir live run keeps its existing RF payload
                # (plan §11: nadir numbers are unchanged by this feature).
                # The wavelength-domain aperture is earth-fixed only for the same
                # reason: it is part of earth_fixed_rf_identity_v1, so an aperture
                # change must change the pointing-config hash; it was never on the
                # nadir live payload (the engine uses aperture_radius_m first).
                **(
                    {
                        "atmospheric_mode": rf.get("atmospheric_mode", "disable"),
                        "availability_percent": rf.get("availability_percent", 99.0),
                        "aperture_radius_wl": rf.get("aperture_radius_wl"),
                    }
                    if rf.get("pointing_mode", "nadir") == "earth_fixed"
                    else {}
                ),
                **_clutter_fields(point_clutter_mode, point_clutter_percentile),
                "additional_losses_db": additional_losses_db,
                "polarization_loss_db": polarization_loss_db,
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
                "antenna_model": antenna_model,
                "custom_antenna": rf.get("custom_antenna"),
                "aperture_radius_m": aperture_radius_m,
                "max_gain_dbi": max_gain_dbi,
                "ln_db": ln_db,
                "ellipticity_ratio": ellipticity_ratio,
                "num_elements_x": rf["num_elements_x"],
                "num_elements_y": rf["num_elements_y"],
                "spacing_wl": rf["spacing_wl"],
                "element_exponent": rf["element_exponent"],
                "pointing_mode": rf.get("pointing_mode", "nadir"),
                "targets": rf.get("targets", []),
                "assignment_rule": rf.get("assignment_rule", "highest_elevation"),
                "max_steer_deg": rf.get("max_steer_deg", 60.0),
                # Point location is part of the pointing-config identity (§6.5), so
                # it is hashed via _pointing_config_hash(rf_params); a location edit
                # then resets the handover key.
                "point_lat": point_lat,
                "point_lon": point_lon,
            }
            us.cached_rf_params = dict(us.point_analysis_rf_params)
            us.cached_rf_params["frequency_hz"] = freq_hz

            # Write the initial CSV to the RESERVED run's directory (the same
            # run-scoped path later polls use), not the user-wide Current — two
            # concurrent starts would clobber Current and a no-poll run would
            # leave its only copy there. Fall back to Current only when unreserved.
            _reserved_exec = getattr(g, "run_execution", None) if has_app_context() else None
            _reserved_run_id = (
                _reserved_exec.run_id
                if _reserved_exec is not None and not getattr(_reserved_exec, "user_state_run", False)
                else None
            )
            out_dir = resolve_run_output_dir(_reserved_run_id) if _reserved_run_id else resolve_output_dir()
            out_path = (out_dir / "point_analysis.csv") if out_dir is not None else (BASE_DIR / "point_analysis.csv")
            write_run_window(out_path, None)
            initial_point_tally = _get_point_run_clutter_tally(us.progress, preparation_run_id)
            # A durable live run (prepared tle_list/ids_names run) stores its
            # initial sample SQLite-first, exactly like a poll: compute it here,
            # and write the CSV row only after _store_new_live_run has committed
            # the record and its projection rows (see the prepare block below).
            # Other live runs have no durable record and write it straight away.
            defer_initial_csv = bool(prepare_mode and new_live_payload and _new_live_run_enabled(params))
            initial_point_result = write_point_analysis_live_csv(
                satellites=initial_positions,
                ground_lat=point_lat,
                ground_lon=point_lon,
                time_iso=start_iso,
                out_path=out_path,
                rf_params=us.point_analysis_rf_params,
                append=False,  # Start fresh file
                write=not defer_initial_csv,
                clutter_tally=initial_point_tally,
            )
            if defer_initial_csv:
                deferred_initial_csv = (out_path, start_iso, initial_point_tally)
            _record_point_run_clutter_result(us.progress, preparation_run_id, initial_point_result)
            us.live_point_analysis_timesteps.append(
                {
                    "time_iso": start_iso,
                    "points": initial_positions,
                    "satellites": initial_positions,
                }
            )
            if initial_point_result:
                # Seed the run-local handover state from the initial sample so the
                # FIRST poll continues transitions (same_target / became_idle)
                # instead of re-reporting transition_type="initial", and record the
                # initial sample in the durable csv_rows + handover/instant/hash
                # baseline (persisted in the point_analysis block, restart-safe).
                us.live_point_analysis_csv_rows.append(
                    {
                        "time_iso": start_iso,
                        "columns": initial_point_result.get("columns", []),
                        "rows": initial_point_result.get("rows", []),
                    }
                )
                us.point_handover_state = _keyed_point_handover_state(
                    _point_handover_scope(preparation_run_id, us.point_analysis_rf_params),
                    _point_handover_value_by_sat_id(initial_point_result, start_iso),
                )
                us.last_point_analysis_semantic_hash = _point_semantic_content_hash(initial_point_result)
                _initial_instant, _ = parse_simulation_time_instant(start_iso)
                if _initial_instant is not None:
                    us.last_point_analysis_instant_ms = int(_initial_instant.timestamp() * 1000)
            # Open window: a live run has no end until it is stopped, and the
            # report treats a window without one as the data span. Its start is
            # the simulated instant of the first row (initial_sim_time) -- not
            # the wall clock in point_analysis_session_start; they differ under
            # a saved epoch. The seed rides with the run record (UserState is
            # shared by a user's tabs), so stop closes the right run's window.
            # The seed needs no binding -- nothing may be visible yet, and stop
            # binds the window to the finished CSV.
            live_window = _point_run_window(
                run_id=preparation_run_id,
                const_mode="live",
                start=initial_sim_time,
                end=None,
                duration_h=duration_h,
                step_s=step_s,
                min_el_deg=min_el_deg,
                ground=(point_lat, point_lon),
                config=_live_point_run_window_config(us, category_id, max_sats),
                binding=None,
            )
            us.point_analysis_run_window = {k: v for k, v in live_window.items() if k not in ("csv", "end_iso")}
            write_run_window(out_path, live_window)

            if prepare_mode:
                us.progress.add_message(f"Live session started (max {duration_h * 60:.0f} min)")
    elif const_mode == "fixed":
        # Fixed satellite mode: single stationary satellite at specified position
        fixed_sat_lat = _get_float(params, "fixed_sat_lat", 0.0)
        fixed_sat_lon = _get_float(params, "fixed_sat_lon", 0.0)
        fixed_sat_alt_km = _get_float(params, "fixed_sat_alt_km", 500.0, min_val=100.0, max_val=40000.0)
        constellation_name = "Fixed"

        if prepare_mode:
            us.progress.add_message(
                f"Mode: Fixed satellite at ({fixed_sat_lat:.4f}, {fixed_sat_lon:.4f}, {fixed_sat_alt_km:.0f} km)"
            )

        # Create single fixed satellite (no TLE propagation)
        start_iso = _dt.datetime.now(_dt.timezone.utc).isoformat().replace("+00:00", "Z")
        period = 0.0  # No orbital period for fixed satellite

        # WGS84 ECEF in metres, the batch-Point position unit
        sat_x_m, sat_y_m, sat_z_m = geodetic_to_ecef(fixed_sat_lat, fixed_sat_lon, fixed_sat_alt_km * 1000.0)

        # Build sat_data with positions array format [iso, x, y, z, vx, vy, vz] per timestep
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
        # The grid is start + i*step for i < n_steps, so it ends one step short of
        # start + duration; a window ending there would invent a trailing gap.
        run_window_start = start_dt
        run_window_end = start_dt + _dt.timedelta(seconds=(n_steps - 1) * step_s)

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
                    us.progress.add_message(f"Mode: GEO preset '{preset['name']}' ({len(geo_satellites)} satellites)")
            else:
                if prepare_mode:
                    us.progress.add_message(f"Mode: GEO preset '{preset_key}' not found, using empty constellation")

        elif geo_source == "live":
            # Fetch live GEO TLEs from CelesTrak
            geo_category_id = _get_int(params, "geo_category", 100)  # 100 = all GEO
            max_geo_sats = _get_int(params, "max_geo_sats", 50, min_val=1, max_val=200)

            if prepare_mode:
                us.progress.add_message(f"Fetching live GEO TLEs (category {geo_category_id})...")

            # Use live constellation builder for GEO TLEs
            try:
                _live_result = _constellation_live_build_http(
                    category_id=geo_category_id,
                    max_sats=max_geo_sats,
                    duration_h=duration_h,
                    step_s=step_s,
                    epoch_iso=_dt.datetime.now(_dt.timezone.utc).isoformat(),
                    tle_source="celestrak",
                )
                if _live_result is None:
                    raise RuntimeError("Constellation engine unavailable (USE_ENGINE_HTTP=1 required)")
                period, start_iso, sat_data, plane_meta, ring_series = (
                    _live_result["period_s"],
                    _live_result["start_iso"],
                    _live_result["sat_payload"],
                    _live_result["plane_meta"],
                    _live_result["ring_series"],
                )
                inc_deg = 0.0
                num_planes = 1
                sats_per_plane = len(sat_data) if sat_data else 0
                constellation_name = f"GEO Live ({sats_per_plane} sats)"
                # The engine was called with its own now(), so its echoed start is
                # the instant it sampled from -- the only exact start for the window.
                live_start = _parse_live_epoch(start_iso)
                if live_start is not None:
                    run_window_start = live_start.replace(microsecond=0)
                    run_window_end = run_window_start + _dt.timedelta(seconds=max(1.0, duration_h * 3600.0))
                # Skip the normal GEO build below since we used live TLEs
                geo_satellites = []  # Empty to skip manual build
            except Exception as e:
                if prepare_mode:
                    us.progress.error = f"Failed to fetch GEO TLEs: {e}"
                    us.progress.complete = True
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
                us.progress.add_message(f"Mode: GEO manual ({len(geo_satellites)} satellites)")
                if not geo_satellites:
                    us.progress.error = 'No satellites defined. Click "+ Add Satellite" to add one.'
                    us.progress.complete = True
                    us.progress.add_message(us.progress.error)
                    return jsonify({"ready": False, "error": us.progress.error})

        # Build constellation for manual/preset sources
        if geo_satellites:
            geo_errors = validate_geo_satellite_definitions(geo_satellites)
            if geo_errors:
                us.progress.error = geo_errors[0]
                us.progress.complete = True
                if prepare_mode:
                    return jsonify({"ready": False, "error": geo_errors[0], "validation_errors": geo_errors})
                return f"<html><body><h3 style='color:red;'>{html.escape(str(geo_errors[0]))}</h3></body></html>", 400

            epoch_raw = _get_str(params, "epoch", "")
            try:
                start_dt = (
                    _dt.datetime.fromisoformat(epoch_raw.replace("Z", "+00:00"))
                    if epoch_raw
                    else _dt.datetime.now(_dt.timezone.utc)
                )
            except ValueError:
                start_dt = _dt.datetime.now(_dt.timezone.utc)
            # A naive epoch is UTC; an offset one is converted before it reaches the
            # engine, which would otherwise relabel it (KD-ORB-2).
            start_dt = _to_utc(start_dt)
            run_window_start = start_dt.replace(microsecond=0)
            run_window_end = run_window_start + _dt.timedelta(seconds=max(1.0, duration_h * 3600.0))

            _geo_result = _constellation_geo_build_http(
                satellites=geo_satellites,
                duration_h=duration_h,
                step_s=step_s,
                epoch_iso=start_dt.isoformat(),
            )
            if _geo_result is None:
                # veeresh (2026-09-28, Background_prepare_504_fix_review.md
                # "GEO preset can spin forever"): a bare raise here never sets
                # us.progress.error/complete, so the loading page's poll loop
                # -- which only checks those two fields -- has nothing to
                # detect and polls forever. Mirrors the Synthetic branch
                # (this function, "_result is None" case) and the GEO-live
                # branch's except block, both of which already mark the run
                # failed before returning. Covers GEO preset and GEO manual,
                # since both share this code path.
                us.progress.error = "Constellation engine unavailable (USE_ENGINE_HTTP=1 required)"
                us.progress.complete = True
                if prepare_mode:
                    return jsonify({"ready": False, "error": us.progress.error})
                return (
                    f"<html><body><h3 style='color:red;'>{html.escape(str(us.progress.error))}</h3></body></html>",
                    503,
                )
            period, start_iso, sat_data, plane_meta, ring_series = (
                _geo_result["period_s"],
                _geo_result["start_iso"],
                _geo_result["sat_payload"],
                _geo_result["plane_meta"],
                _geo_result["ring_series"],
            )
            # Use the locally-resolved scenario epoch for the client's clock
            # display, not the engine's own echoed start_iso -- see the
            # matching comment in the Synthetic branch below for why.
            start_iso = start_dt.isoformat().replace("+00:00", "Z")
            us.constellation_epoch = start_dt
            inc_deg = 0.0
            num_planes = 1
            sats_per_plane = len(sat_data) if sat_data else 0

    else:
        # Synthetic constellation mode
        num_planes = _get_int(params, "num_planes", 6, min_val=1, max_val=5000)
        sats_per_plane = _get_int(params, "sats_per_plane", 11, min_val=1, max_val=5000)
        total_sat_error = _total_satellite_count_error(num_planes * sats_per_plane)
        if total_sat_error:
            us.progress.error = total_sat_error
            us.progress.complete = True
            if prepare_mode:
                return jsonify({"ready": False, "error": total_sat_error})
            return f"<html><body><h3 style='color:red;'>{html.escape(str(total_sat_error))}</h3></body></html>", 400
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
        # A naive epoch is UTC; an offset one is converted before it reaches the
        # engine, which would otherwise relabel it (KD-ORB-2).
        start_dt = _to_utc(start_dt)
        run_window_start = start_dt.replace(microsecond=0)
        run_window_end = run_window_start + _dt.timedelta(seconds=max(1.0, duration_h * 3600.0))

        _result = _constellation_build_http(
            planes=num_planes,
            sats_per_plane=sats_per_plane,
            alt_km=alt_km,
            inc_deg=inc_deg,
            raan_spacing_deg=raan_spacing,
            phase_spacing_deg=phase_offset,
            duration_h=duration_h,
            step_s=step_s,
            epoch_iso=start_dt.isoformat(),
            pattern=constellation_pattern,
        )
        if _result is None:
            us.progress.error = "Constellation engine unavailable (USE_ENGINE_HTTP=1 required)"
            us.progress.complete = True
            return jsonify({"ready": False, "error": "Constellation engine unavailable"})
        period, start_iso, sat_data, plane_meta, ring_series = (
            _result["period_s"],
            _result["start_iso"],
            _result["sat_payload"],
            _result["plane_meta"],
            _result["ring_series"],
        )
        # Use the locally-resolved scenario epoch for the client's displayed
        # clock/animation start time, not the engine's own echoed start_iso.
        # veeresh reported: loading a saved Point Analysis case and running it
        # correctly used the saved epoch for the simulation itself, but the
        # animation time scale showed today's date instead. Point Analysis
        # restores matching preparation data by run ID and request fingerprint,
        # so Synthetic/GEO ready renders do not call the constellation engine
        # a second time with the same requested epoch, and the engine's own
        # start_iso field isn't guaranteed to be a faithful echo of that
        # request (it can reflect when that particular call ran instead) even
        # though the satellite positions it returns are still correctly
        # propagated from the requested epoch. start_dt IS that requested
        # epoch, resolved locally and trusted directly, exactly like Coverage
        # already does via us.constellation_epoch for the same purpose.
        start_iso = start_dt.isoformat().replace("+00:00", "Z")
        us.constellation_epoch = start_dt

    if not sat_data:
        if prepare_mode:
            us.progress.error = "Failed to build constellation"
            us.progress.complete = True
            return jsonify({"ready": False, "error": "Failed to build constellation"})
        return "<html><body><h3 style='color:red;'>Failed to build constellation. Check parameters.</h3></body></html>"

    # Write RF log (only for synthetic mode - live mode logs on each poll).
    # A restored ready render skips it: prepare already wrote the CSV.
    if const_mode != "live" and restored_view is None:
        rf_log_csv = BASE_DIR / "point_analysis.csv"
        out_dir = resolve_output_dir()
        if out_dir is not None:
            rf_log_csv = out_dir / "point_analysis.csv"
        point_rf = {
            **rf,
            "min_el_deg": min_el_deg,
            **_clutter_fields(point_clutter_mode, point_clutter_percentile),
            "atmospheric_mode": atmospheric_mode,
            "availability_percent": availability_percent,
        }
        _http_result = _radio_rf_log_http(
            sat_data,
            point_lat,
            point_lon,
            point_rf,
            cancel_event=us.engine_cancel_event,
            owned_job_ids=us.radio_engine_jobs,
        )
        _record_clutter_job_result(us.progress, _http_result)
        point_cn_metrics = {}
        # Removed before the CSV is rewritten: a crash between the two leaves no
        # window at all (the report falls back to the data span), never an old
        # window beside a new CSV.
        write_run_window(rf_log_csv, None)
        if "error" in _http_result:
            with rf_log_csv.open("w", encoding="utf-8") as _f:
                _f.write(_http_result["error"] + "\n")
                if _http_result.get("detail"):
                    _f.write(_http_result["detail"] + "\n")
            write_export_manifest(rf_log_csv, None)
        else:
            point_cn_metrics = summarize_point_cn_metrics(_http_result.get("columns"), _http_result.get("rows"))
            import csv as _csv

            with rf_log_csv.open("w", newline="", encoding="utf-8") as _f:
                _w = _csv.writer(_f)
                _w.writerow(_http_result["columns"])
                _w.writerows(sanitize_point_csv_rows(_http_result["columns"], _http_result["rows"]))
            write_export_manifest(
                rf_log_csv,
                _run_clutter_envelope_from_tally(
                    point_clutter_mode,
                    point_clutter_percentile,
                    point_rf["freq_hz"],
                    ClutterTally.from_dict(_http_result.get("clutter_counts")),
                ),
            )
            if run_window_start is not None and run_window_end is not None:
                constellation_cfg: dict = {"mode": const_mode}
                if const_mode == "synthetic":
                    constellation_cfg["synthetic"] = {
                        "pattern": constellation_pattern,
                        "num_planes": num_planes,
                        "sats_per_plane": sats_per_plane,
                        "altitude_km": _display_number(alt_km),
                        "inclination_deg": _display_number(inc_deg),
                        "duration_h": duration_h,
                        "step_s": step_s,
                    }
                # Bound to the rows written above, not a re-read of the file:
                # another preparation may already have replaced it in Current.
                from access_report import compute_csv_binding_for_rows

                binding = compute_csv_binding_for_rows(_http_result.get("columns"), _http_result.get("rows"))
                write_run_window(
                    rf_log_csv,
                    None
                    if binding is None
                    else _point_run_window(
                        run_id=preparation_run_id,
                        const_mode=const_mode,
                        start=run_window_start,
                        end=run_window_end,
                        duration_h=duration_h,
                        step_s=step_s,
                        min_el_deg=min_el_deg,
                        ground=(point_lat, point_lon),
                        config={
                            "constellation": constellation_cfg,
                            "analysis": {"point": {"lat": point_lat, "lon": point_lon, "min_el": min_el_deg}},
                            "rf": _point_run_window_rf(point_rf),
                        },
                        binding=binding,
                    ),
                )
    # Prepare mode: finish only after CSV/logging is done, then return JSON for loading page.
    if prepare_mode:
        initial_projection_rows = (
            _point_projection_rows(
                preparation_run_id, deferred_initial_csv[1], us.point_analysis_rf_params, initial_point_result
            )
            if deferred_initial_csv is not None and initial_point_result
            else None
        )
        run_id = (
            _store_new_live_run(
                params,
                new_live_payload,
                us,
                "point",
                run_id=preparation_run_id,
                point_projection_rows=initial_projection_rows,
            )
            or preparation_run_id
        )
        initial_csv_written = True
        if deferred_initial_csv is not None and initial_point_result:
            # The record and the initial projection rows are committed; now the
            # CSV row (a crash before this point is healed by the restore repair).
            initial_out_path, initial_time_iso, initial_tally = deferred_initial_csv
            try:
                _write_point_analysis_csv_rows(
                    initial_point_result,
                    initial_time_iso,
                    initial_out_path,
                    us.point_analysis_rf_params,
                    append=False,  # Start fresh file
                    projection_keys=us.live_point_analysis_projection_keys,
                    projection_key_prefix=f"{run_id}:{normalize_simulation_time(initial_time_iso)[0] or initial_time_iso}",
                    clutter_tally=initial_tally,
                )
            except OSError as exc:
                # SQLite already holds the initial sample, so a CSV failure must not
                # fail the run: the run's first restore rebuilds the row.
                APP.logger.warning("Initial Point CSV write for %s failed: %s", run_id, exc)
                initial_csv_written = False
                _mark_point_csv_repair_needed(us, run_id)
        # Seed the run folder from the CSV this preparation just wrote -- live included.
        # Phase 3 skipped live here to stop a run seeding itself from an *earlier* run's
        # top-level CSV; that cannot happen when this preparation wrote the file itself,
        # and skipping it left the live run's output split across two files while the
        # manifest counted both (PH4-05).
        seed_run_csv = (initial_point_result is not None and initial_csv_written) if const_mode == "live" else True
        _copy_point_analysis_csv_to_run(run_id, seed=seed_run_csv)
        point_result = initial_point_result if const_mode == "live" else _http_result
        prepared_tally = ClutterTally.from_dict((point_result or {}).get("clutter_counts"))
        prepared_view_data = {
            "fingerprint": view_cache_fingerprint,
            "const_mode": const_mode,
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
            "clutter_tally": prepared_tally.to_dict(),
            "clutter": _run_clutter_envelope_from_tally(
                point_clutter_mode, point_clutter_percentile, freq_hz, prepared_tally
            ),
        }
        if const_mode != "live":
            # Only the plotted series is kept, not the raw RF rows, which can
            # be large for a big constellation and are already in the CSV.
            prepared_view_data["rx_power_series"] = _rx_power_series_from_result(_http_result)
            if isinstance(_http_result, dict):
                prepared_view_data["point_assignments"] = summarize_point_assignments(
                    _http_result.get("columns"), _http_result.get("rows")
                )
                prepared_view_data["point_assignment_series"] = _build_point_assignment_series(
                    _http_result.get("columns"), _http_result.get("rows")
                )
        if const_mode == "fixed":
            prepared_view_data["fixed_sat_lat"] = fixed_sat_lat
            prepared_view_data["fixed_sat_lon"] = fixed_sat_lon
        us.progress.prepared_view_data_by_run[run_id] = prepared_view_data
        with us.progress.clutter_tally_lock:
            us.progress.point_clutter_tally_by_run[run_id] = ClutterTally.from_dict(prepared_tally.to_dict())
        if const_mode == "live":
            _capture_point_live_session(us, run_id)
        _trim_prepared_point_view_cache(us)
        if new_live_payload:
            _update_new_live_run(run_id, params, new_live_payload, us, "point")
        us.progress.complete = True
        us.progress.add_message("Ready! Loading visualization...")
        response = {"ready": True}
        response["clutter"] = prepared_view_data["clutter"]
        response["run_id"] = run_id
        return jsonify(response)

    # Cesium paths - use the /cesium/ route which serves from CESIUM_LOCAL
    cesium_base_url = "/cesium/"
    cesium_token = _current_cesium_token()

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

    rx_power_series = {}
    satellite_rx_map = {}
    point_assignments = {}
    point_assignment_series = {}
    if restored_view is not None:
        rx_power_series = restored_view.get("rx_power_series") or {}
        point_assignments = restored_view.get("point_assignments") or {}
        point_assignment_series = restored_view.get("point_assignment_series") or {}
    elif const_mode != "live":
        rx_power_series = _rx_power_series_from_result(_http_result)
        if isinstance(_http_result, dict) and "columns" in _http_result:
            point_assignments = summarize_point_assignments(_http_result.get("columns"), _http_result.get("rows"))
            point_assignment_series = _build_point_assignment_series(
                _http_result.get("columns"), _http_result.get("rows")
            )
    elif initial_point_result:
        satellite_rx_map = _extract_satellite_rx_map(
            initial_point_result.get("columns"), initial_point_result.get("rows")
        )
        point_assignments = summarize_point_assignments(
            initial_point_result.get("columns"), initial_point_result.get("rows")
        )

    g_over_t_db_per_k = rx_gain_dbi - 10.0 * math.log10(system_noise_temp_k)

    point_result_for_render = initial_point_result if const_mode == "live" else _http_result
    if ready_mode and use_cached_data:
        point_clutter_envelope = prepared_view_data["clutter"]
    elif point_result_for_render is not None:
        point_clutter_envelope = _run_clutter_envelope_from_tally(
            point_clutter_mode,
            point_clutter_percentile,
            freq_hz,
            ClutterTally.from_dict(point_result_for_render.get("clutter_counts")),
        )
    else:
        point_clutter_envelope = _run_clutter_envelope_from_tally(
            point_clutter_mode, point_clutter_percentile, freq_hz, ClutterTally()
        )

    # Build config for JavaScript
    js_config = {
        "satellites": sat_data,
        "planeMeta": plane_meta,
        "ringSeries": ring_series,
        "groundLat": point_lat,
        "groundLon": point_lon,
        "pointingMode": rf.get("pointing_mode", "nadir"),
        "targets": rf.get("targets", []),
        "minElDeg": min_el_deg,
        "eirpDbw": eirp_dbw,
        "rxGainDbi": rx_gain_dbi,
        "txBwDeg": tx_bw_deg,
        "freqHz": freq_hz,
        "txDbw": 0,  # Treat EIRP as effective gain from 0 dBW source
        "txGainDbi": eirp_dbw,
        "additionalLossesDb": additional_losses_db,
        "polarizationLossDb": polarization_loss_db,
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
        "atmosphericMode": atmospheric_mode,
        "availabilityPercent": availability_percent,
        "systemNoiseTempK": system_noise_temp_k,
        "bandwidthHz": bandwidth_hz,
        "gOverTDbPerK": g_over_t_db_per_k,
        "rxPowerSeries": rx_power_series,
        "satelliteRx": satellite_rx_map,
        "pointAssignments": point_assignments,
        "pointAssignmentSeries": point_assignment_series,
        "clutter": point_clutter_envelope,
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
        g_over_t_db_per_k=g_over_t_db_per_k,
        duration_h=duration_h,
        config=js_config,
        attribution_context=_build_attribution_context(
            {
                "clutter_mode": point_clutter_mode,
                "tle_source": locals().get("tle_source")
                or ("celestrak" if const_mode == "geo" and geo_source == "live" else None),
            },
            const_mode,
        ),
    )


@APP.route("/view_progress")
@login_required
def view_progress() -> str:
    """Return current progress messages for point analysis loading page."""
    us = get_user_state()
    run_id = request.args.get("run_id")
    if not run_id:
        raise RunBindingError("run id is required")
    execution = _bind_execution_run(us, run_id, "point")
    us = get_user_state()
    if execution and execution.lifecycle_state == "failed":
        return _earth_fixed_failed_response(execution.failure, execution.run_id)
    payload = us.progress.to_dict(retry_status=get_retry_status())
    run_id = str(run_id)
    status = _get_point_preparation_status(us, run_id)
    if run_id and status is not None:
        payload["complete"] = bool(status["complete"])
        payload["error"] = status["error"]
        payload["run_id"] = status["run_id"]
    return jsonify(payload)


@APP.route("/cancel_retry", methods=["POST"])
@login_required
def cancel_retry() -> str:
    """Cancel in-progress HTTP engine retries and fall back to in-process."""
    us = get_user_state()
    run_id = request.args.get("run_id")
    if not run_id:
        raise RunBindingError("run id is required")
    analysis = request.args.get("analysis")
    if run_id and not analysis:
        with us.run_registry_lock:
            execution = us.run_registry.get(run_id)
            analysis = execution.analysis_mode if execution else "point"
    execution = _bind_execution_run(us, run_id, analysis or "point")
    us = get_user_state()
    if execution and execution.lifecycle_state == "failed":
        return _earth_fixed_failed_response(execution.failure, execution.run_id)
    us.engine_cancel_event.set()
    return jsonify({"cancelled": True})


@APP.route("/view_loading")
@login_required
@_serialize_point_live_state
def view_loading():
    """Show loading page for point analysis (all non-replay modes)."""
    user_id = get_user_id()
    us = get_user_state(user_id)
    params = _slim_loading_query_params(_upgrade_legacy_rf_settings_for_read(request.args.to_dict()))
    # Restore the run's uploaded lists into its recorded inputs only; params
    # stays short because it builds target_url. Checked before a run is reserved.
    run_inputs = _with_stored_run_lists(params, user_id)
    if run_inputs is None:
        return _run_lists_unavailable_page("Point Analysis unavailable", "Point Analysis could not start")
    execution = _reserve_execution_run(us, "point")
    us = _activate_execution_run(execution)
    # Reset progress to prevent stale 'complete' from previous run
    us.progress.reset()
    us.engine_cancel_event.clear()

    execution.prepared_config = dict(run_inputs)
    _record_run_inputs(execution, run_inputs, us)
    # One run id for both the Earth-fixed run registry and the per-run
    # preparation status, so progress and prepare refer to the same run.
    run_id = execution.run_id
    params["run_id"] = run_id
    _register_point_preparation(us, run_id)
    # URL-encode parameter values to prevent XSS attacks
    query_string = "&".join(f"{k}={url_quote(str(v), safe='')}" for k, v in params.items())

    return render_template(
        "loading.html",
        title="Loading Point Analysis...",
        heading="Preparing Point Analysis",
        target_url=f"/view?{query_string}",
        progress_endpoint=f"/view_progress?run_id={url_quote(run_id, safe='')}",
        run_id=run_id,
    )


def _as_boundary_feature_collection(geojson: dict) -> dict:
    """Normalize a stored polygon's GeoJSON (always a single Feature on disk —
    see save_polygon_geojson/polygon_import.py) into the FeatureCollection shape
    applyBoundaryMask() in heatmap-generator.js requires (it reads
    boundary.features and returns early — a no-op, not an error — for anything
    else, e.g. a bare Feature). Without this, the heatmap silently renders the
    full bbox rectangle instead of being clipped to the drawn shape.
    """
    geojson_type = geojson.get("type")
    if geojson_type == "FeatureCollection":
        return geojson
    if geojson_type == "Feature":
        feature = geojson
    elif geojson_type in {"Polygon", "MultiPolygon"}:
        feature = {"type": "Feature", "properties": {}, "geometry": geojson}
    else:
        raise ValueError(f"Unsupported polygon boundary GeoJSON type: {geojson_type!r}")
    return {"type": "FeatureCollection", "features": [feature]}


def _build_polygon_regions(us, user_id: str | None, emit_progress: bool = True) -> tuple[list[dict], str | None]:
    """Load + bbox + coarsen the current session's polygon list into the
    per-region dicts (id, name, geojson, bbox, center_lat, center_lon,
    step_km, requested_step_km — the latter is the pre-coarsening value,
    step_km is post-coarsening/effective, see V2-04) every polygon-mode
    compute path needs. Factored out of globe_loading()'s
    inline setup so poll() (Live mode) can rebuild the same regions on every
    poll cycle without duplicating this logic — the work here is cheap
    (small-file I/O + arithmetic), unlike the RF grid computation itself, so
    recomputing it per poll is fine.

    Each region also carries "components", used by grid generation and the
    combined MAX_GRID_POINTS budget — the exact shape depends on the
    polygon's source:

    - Drawn polygons: one dict per connected part (len 1 for a plain Polygon
      or a compact MultiPolygon whose parts all fit one grid; len >1 for a
      MultiPolygon produced by overlap-clipping), each with its own
      bbox/center_lat/center_lon/step_km/requested_step_km — see
      _compute_polygon_snapshot()/_compute_polygon_coverage() for why:
      sampling a MultiPolygon of scattered parts (e.g. distant islands) over
      ONE enclosing bbox wastes the point budget on the empty space between
      parts and can under-sample small ones (V2-05).
    - Imported polygons: always exactly one component spanning the whole
      polygon's own bbox, regardless of how many connected parts the
      underlying geometry actually has — computes like a country preset (one
      pass, not one per part). A real-world imported boundary can have many
      parts (e.g. a country file with island/exclave chains), and V2-05's
      per-part accuracy tradeoff made those imports re-run the full temporal
      computation once per part, which was too slow in practice. Requested
      explicitly, trading V2-05's accuracy benefit for imports back for
      speed; drawn polygons keep the per-part behavior since the draw tool
      only ever produces small, simple shapes.

    Either way, the region's own top-level bbox/step_km/requested_step_km
    stay as whole-polygon values (bbox: for _polygon_regions_union_bbox()'s
    camera framing; step_km: a single representative value for the
    requested_granularity_km/effective_granularity_km fields exposed to
    callers, since granularity is a per-polygon UI setting, not a
    per-component one — all of one polygon's components end up at the same
    effective step_km regardless, since coarsen_polygons_to_budget() applies
    one uniform scale factor).

    Returns (polygon_regions, error_message). error_message is None on success;
    callers should surface it and stop rather than proceed with an empty list.
    """
    polygon_entries = list(us.coverage_polygons)
    if not polygon_entries:
        return [], "No polygons defined. Draw or import at least one polygon before running."

    progress_cb = us.progress.add_message if emit_progress else None

    polygon_regions: list[dict] = []
    for entry in polygon_entries:
        geojson = load_polygon_geojson(Path(entry["geojson_file"]).stem, user_id=user_id)
        if geojson is None:
            continue
        p_bbox = get_geojson_bounding_box(geojson)
        p_center_lat = (p_bbox[1] + p_bbox[3]) / 2.0
        p_center_lon = (p_bbox[0] + p_bbox[2]) / 2.0
        p_step_km = entry.get("granularity_km") or suggest_grid_granularity_km(entry.get("area_km2") or 1.0)

        parts = polygon_parts_lonlat(geojson)
        components = []
        if entry.get("source") == "import":
            # Imported polygons compute like a country preset: ONE pass over
            # the whole (possibly multi-part) shape's bounding box, not one
            # per connected part. Requested by Veeresh after V2-05's
            # per-component split turned out to make an imported multi-part
            # boundary (e.g. a country file with many islands/exclaves)
            # re-run the full temporal computation once per part — correct
            # per V2-05's own reasoning (avoids wasting budget on empty space
            # between distant parts, avoids under-sampling small ones), but
            # too slow in practice for real-world imports with many parts.
            # Drawn polygons are unaffected — the draw tool only ever
            # produces a single ring per polygon anyway (aside from
            # overlap-clipping, which can still split one into a
            # MultiPolygon), so this only changes behavior for the case it's
            # meant to change.
            components.append(
                {
                    "bbox": p_bbox,
                    "center_lat": p_center_lat,
                    "center_lon": p_center_lon,
                    "step_km": p_step_km,
                    "requested_step_km": p_step_km,
                    # N1: this component's bbox spans the WHOLE (possibly
                    # scattered multi-part) shape, so the >=3-points check
                    # below needs the real parts to know how much of that
                    # bbox is actually land — see component_area_ratio().
                    "parts": parts,
                }
            )
        else:
            for part in parts:
                c_bbox = get_geojson_bounding_box(_geometry_from_parts([part]))
                components.append(
                    {
                        "bbox": c_bbox,
                        "center_lat": (c_bbox[1] + c_bbox[3]) / 2.0,
                        "center_lon": (c_bbox[0] + c_bbox[2]) / 2.0,
                        "step_km": p_step_km,
                        "requested_step_km": p_step_km,
                        "parts": [part],
                    }
                )

        polygon_regions.append(
            {
                "id": entry["id"],
                "name": entry["name"],
                "geojson": geojson,
                "bbox": p_bbox,
                "center_lat": p_center_lat,
                "center_lon": p_center_lon,
                "step_km": p_step_km,
                # V2-04: kept alongside "step_km" (which coarsen_polygons_to_budget()
                # below may scale up) so callers can expose both the requested and
                # actual/effective granularity used for this run, rather than only
                # ever seeing the coarsened value with no way to tell it changed.
                "requested_step_km": p_step_km,
                "components": components,
            }
        )

    if not polygon_regions:
        return [], "None of the defined polygons have valid saved geometry. Redraw or re-import them."

    # V2-05: combined-total budget across every COMPONENT of every region
    # together, not one entry per region — coarsen_polygons_to_budget() needs
    # no changes for this, it's already generic over "a list of things with
    # bbox/step_km/center_lat." Flattening to per-component means an island
    # nation's budget is driven by its actual islands, not the ocean between
    # them. A separate per-polygon cap at the same MAX_GRID_POINTS value was
    # removed as dead logic: the combined budget already guarantees no single
    # polygon can exceed it either, since any one polygon's count is always
    # <= the sum across all of them.
    flat_components = [
        {**comp, "_region_idx": region_idx}
        for region_idx, region in enumerate(polygon_regions)
        for comp in region["components"]
    ]
    flat_components = coarsen_polygons_to_budget(flat_components, MAX_GRID_POINTS, progress_callback=progress_cb)
    idx = 0
    for region in polygon_regions:
        n = len(region["components"])
        region["components"] = [
            {k: v for k, v in c.items() if k != "_region_idx"} for c in flat_components[idx : idx + n]
        ]
        idx += n
        # Representative value — matches every one of this region's own
        # components, since coarsen_polygons_to_budget() applies one uniform
        # scale factor across the whole flattened list.
        region["step_km"] = region["components"][0]["step_km"]

    # H6/V2-05: guarantee at least 3 sample points per COMPONENT, not just per
    # polygon — a small island could otherwise be coarsened down to 0-2
    # points despite refine_for_min_points() existing for exactly this
    # (previously imported but never actually called anywhere in the compute
    # path). Applied last/after coarsening: the spec promise ("at least three
    # sampling points") is unconditional, so it must win over the combined-
    # budget target, not be undone by it. A polygon's own top-level step_km
    # is deliberately NOT updated here — it stays the post-coarsening,
    # pre-refine representative value; a component-level refinement is a
    # component-level detail, not surfaced in the per-polygon summary fields.
    refined_names: list[str] = []
    still_sparse_names: list[str] = []
    for region in polygon_regions:
        region_refined = False
        region_still_sparse = False
        for comp in region["components"]:
            # N1: ratio the estimate/refine target down to the component's
            # real land area, not its raw bbox — otherwise an imported
            # multi-part shape's one whole-bbox component always looks like
            # it has plenty of points (most of the bbox can be empty space),
            # this check never fires, and filter_points_to_shape() later
            # silently drops every point outside the actual land, leaving
            # 0-2 real sample points with no warning.
            area_ratio = component_area_ratio(comp["bbox"], comp["parts"])
            if estimate_point_count(comp["bbox"], comp["step_km"], comp["center_lat"], area_ratio) < 3:
                # max_raw_points bounds how far this can shrink the step: a
                # near-zero area_ratio (a tiny island inside a whole-country
                # bbox) would otherwise chase the ratio-scaled target down to
                # a multi-million-point raw grid before ever reaching it —
                # trading N1's silent under-sampling for a compute-cost/hang
                # regression. Capped at MAX_GRID_POINTS, matching the scale
                # the combined budget already treats as this run's ceiling.
                comp["step_km"] = refine_for_min_points(
                    comp["bbox"],
                    comp["step_km"],
                    comp["center_lat"],
                    min_points=3,
                    area_ratio=area_ratio,
                    max_raw_points=MAX_GRID_POINTS,
                )
                region_refined = True
                if estimate_point_count(comp["bbox"], comp["step_km"], comp["center_lat"], area_ratio) < 3:
                    region_still_sparse = True
        if region_refined:
            refined_names.append(region["name"])
            # CODE-10: region["step_km"] (-> effective_granularity_km) was set
            # above from components[0]'s post-coarsening, pre-refine value.
            # When refinement kicks in for ANY component, that representative
            # value can now be coarser than what was actually sampled for the
            # refined component(s), understating the resolution used and
            # breaking V2-04 reproducibility. Report the finest (smallest)
            # step_km actually used across this region's components instead —
            # still a single representative number for a per-component mix
            # (documented limitation, see this function's comment above), but
            # one that never claims coarser-than-actual for any part of it.
            region["step_km"] = min(c["step_km"] for c in region["components"])
        if region_still_sparse:
            still_sparse_names.append(region["name"])
    if refined_names and progress_cb:
        progress_cb(
            "Grid refined to ensure at least 3 sampling points for polygon(s) "
            + ", ".join(f"'{n}'" for n in refined_names)
            + "."
        )
    if still_sparse_names and progress_cb:
        # N1: honest fallback for the pathological case max_raw_points caps —
        # a shape so sparse relative to its own bbox that even the finest
        # grid this budget allows can't guarantee 3 real sample points. Was
        # previously silent (coverage would just read near-0%); now at least
        # surfaced so the result isn't mistaken for "correctly computed."
        progress_cb(
            "Polygon(s) "
            + ", ".join(f"'{n}'" for n in still_sparse_names)
            + " have very little area relative to their bounding box; coverage "
            "results for these may be based on fewer than 3 sample points and "
            "could be unreliable."
        )

    # GAP-V4-01: the >=3-points refine above runs AFTER
    # coarsen_polygons_to_budget() and is intentionally allowed to push any
    # given component's step back down (more points) to honor that
    # unconditional spec promise — refinement winning is correct (H6), but
    # nothing previously re-checked the COMBINED total afterward, so
    # refinement could silently push a run back over MAX_GRID_POINTS with no
    # enforcement and no disclosure (distinct from coarsen_polygons_to_budget's
    # own "clamped at MAX_GRANULARITY_KM but still over budget" message, which
    # only covers the pre-refine figure). Soft-cap-by-design stays soft (the
    # min-points guarantee must win), but the final total is now always
    # disclosed when refinement is what pushed it over.
    if refined_names:
        final_total_points = sum(
            estimate_point_count(comp["bbox"], comp["step_km"], comp["center_lat"])
            for region in polygon_regions
            for comp in region["components"]
        )
        if final_total_points > MAX_GRID_POINTS and progress_cb:
            progress_cb(
                f"After refining for minimum sample points, the combined grid is "
                f"{final_total_points:,} points — back over the {MAX_GRID_POINTS:,}-point "
                f"target. This is expected when guaranteeing at least 3 points for a "
                f"small or sparse polygon; reduce the number/size of such polygons to "
                f"bring the total back under budget."
            )

    # V3-02: the requested granularity_km round-trips through project save/
    # load already, but the ACTUAL spacing used for this run (after
    # coarsen_polygons_to_budget()/refine_for_min_points() above may have
    # changed it) previously only ever appeared in live progress/response
    # payloads — reopening a saved project or CSV later couldn't tell what
    # spacing actually produced those results. Written back onto the live
    # us.coverage_polygons entry (same dict objects as polygon_entries above,
    # not a copy) so /polygon/list, Save Project, and the CSV export can all
    # read it from one authoritative place.
    entries_by_id = {e["id"]: e for e in us.coverage_polygons}
    for region in polygon_regions:
        entry = entries_by_id.get(region["id"])
        if entry is not None:
            entry["effective_granularity_km"] = region["step_km"]

    return polygon_regions, None


def _union_bounds(bounds_list: list[dict]) -> dict:
    """Envelope of west/south/east/north across several component bounds
    dicts — used only for a polygon-level "grid"/"bounds" field kept for
    backward compatibility with non-polygon-aware code (see
    _compute_polygon_snapshot()'s docstring) and legacy single-region payload
    fields. Rendering itself never uses this — see each polygon bucket's own
    "components" list, where every component's bounds are real and
    individually correct. latSteps/lonSteps aren't meaningful for a union
    spanning a gap between disjoint parts, so they're omitted."""
    if not bounds_list:
        return {}
    return {
        "west": min(b.get("west", 0) for b in bounds_list),
        "south": min(b.get("south", 0) for b in bounds_list),
        "east": max(b.get("east", 0) for b in bounds_list),
        "north": max(b.get("north", 0) for b in bounds_list),
    }


def _slim_polygon_components(components: list[dict], *, slim: bool = True) -> list[dict]:
    """V2-05: shared shape for the "components" list every response-building
    call site attaches to a polygon bucket entry — one raw grid+bounds+
    granularity dict per connected component, for the renderer to draw as
    independent imagery layers (see renderAllPolygonHeatmaps() in
    coverage-viewer.js). slim=True applies the same _slim_grid() field
    trimming the top-level "grid" already gets at wire-response call sites;
    slim=False (server-side storage, e.g. live_session_timesteps) keeps full
    fidelity, matching whatever the caller already does for its own
    top-level grid."""
    grid_fn = _slim_grid if slim else (lambda g: g)
    return [
        {
            "grid": grid_fn(c.get("grid", [])),
            "bounds": c.get("bounds", {}),
            "requested_granularity_km": c.get("requested_granularity_km"),
            "effective_granularity_km": c.get("effective_granularity_km"),
        }
        for c in (components or [])
    ]


def _mark_polygons_clean(us, polygon_regions: list[dict]) -> None:
    """H9: clear results_stale on every polygon a coverage run just actually
    computed against. results_stale is set True whenever a polygon is
    created, has its geometry edited, or has its granularity_km changed (see
    /polygon/save, /polygon/import, PUT /polygon/<id>) — a save that copies a
    stale coverage_grid.csv alongside a polygon still marked stale means that
    CSV was computed against a since-changed shape or granularity (see
    _do_save_project's stale-polygon warning)."""
    region_ids = {r["id"] for r in polygon_regions}
    for entry in us.coverage_polygons:
        if entry["id"] in region_ids:
            entry["results_stale"] = False


def _polygon_regions_union_bbox(polygon_regions: list[dict]) -> tuple[float, float, float, float, float, float]:
    """(union_bbox, center_lat, center_lon, side_length_km) derived from every
    region's own bbox — used for camera fly-to/display span in globe_loading().
    """
    all_lons = [r["bbox"][0] for r in polygon_regions] + [r["bbox"][2] for r in polygon_regions]
    all_lats = [r["bbox"][1] for r in polygon_regions] + [r["bbox"][3] for r in polygon_regions]
    union_bbox = (min(all_lons), min(all_lats), max(all_lons), max(all_lats))
    center_lat = (union_bbox[1] + union_bbox[3]) / 2.0
    center_lon = (union_bbox[0] + union_bbox[2]) / 2.0
    lat_span_km = (union_bbox[3] - union_bbox[1]) * 110.574
    lon_span_km = (union_bbox[2] - union_bbox[0]) * 111.320 * math.cos(math.radians(center_lat))
    side_length_km = max(lat_span_km, lon_span_km, 20.0)
    return union_bbox, center_lat, center_lon, side_length_km


def _compute_polygon_snapshot(
    polygon_regions: list[dict],
    satellites: list[dict],
    grid_kwargs: dict,
    min_el_deg: float,
    user_id: str | None = None,
    pointing_mode: str = "nadir",
    targets: list[dict] | None = None,
    assignment_rule: str = "highest_elevation",
    max_steer_deg: float = 60.0,
    coverage_time: str | None = None,
    coverage_result_id: str | None = None,
    configured_satellite_manifest: list[dict] | None = None,
    coverage_envelope: dict | None = None,
) -> tuple[list[dict], list[dict], dict]:
    """Single-snapshot (one point in time) per-region grid computation — the
    Fixed/Live/poll() counterpart to _compute_polygon_coverage()'s temporal
    loop below. Calls build_coverage_grid() once per region with whatever
    satellites are currently visible, rather than compute_temporal_coverage_grid()'s
    per-timestep propagation.

    Returns (polygons_bucket, flat_grid, aggregate_stats) — same shapes
    _compute_polygon_coverage() produces per timestep, so the exact same
    frontend rendering path (renderAllPolygonHeatmaps) and CSV writer
    (polygon_id/polygon_name columns) work unchanged regardless of which
    constellation mode produced them.

    V2-05: grid generation runs once per CONNECTED COMPONENT of each region
    (region["components"], see _build_polygon_regions()), not once per
    region — a MultiPolygon's parts are sampled against their own tight
    bboxes instead of one bbox enclosing the whole thing (which would waste
    the point budget on empty space between distant parts and risk
    under-sampling small ones). Each polygon's components are merged back
    into ONE flat grid for that polygon (polygons_bucket[i]["grid"]) so CSV
    tagging/aggregate stats/the legacy single-region fallback fields all stay
    unchanged in shape — only the render-facing payload also gets a new
    "components" list (one raw grid+bounds pair per part), which the
    frontend renders as independent imagery layers (see
    renderAllPolygonHeatmaps() in coverage-viewer.js).

    flat_grid (and therefore CSV rows and aggregate_stats) is filtered to each
    region's actual polygon shape via filter_points_to_shape() — the radio
    engine only knows about each component's rectangular bbox (see
    engine_client.radio_coverage()), so the raw grid always includes
    bbox-corner points outside the drawn boundary. Each component's OWN raw
    grid (polygons_bucket[i]["components"][j]["grid"]) is deliberately left
    unfiltered for the same reason the old single-bbox grid was: the heatmap
    renderer derives its row/column index from the *distinct* lat/lon values
    actually present in the grid it's given, and filtering here could drop an
    entire row/column and silently misalign every point after it. The
    renderer already clips the *display* to the true shape client-side via
    applyBoundaryMask(), so each component's raw grid is exactly what it
    expects — and since each component is now its own independent
    rectangle, there's no cross-component gap for the renderer to
    misinterpret the way a single all-parts bbox grid used to risk.

    Earth-fixed (R7-02): every component's engine result is a v2 envelope
    with its own assignment table and component-local assignment_index
    values. They are kept as explicit source chunks and merged into one
    polygon-run envelope (_polygon_coverage_envelope), which remaps every
    component row's index to that one table; the caller passes a dict as
    coverage_envelope to receive it (raises CoverageMergeError on a conflict).
    """
    polygons_bucket: list[dict] = []
    flat_grid: list[dict] = []
    per_polygon_stats: list[dict] = []
    component_results: list[dict] = []

    for region in polygon_regions:
        region_parts = polygon_parts_lonlat(region["geojson"])
        components_out = []
        merged_region_grid = []
        for comp in region["components"]:
            comp_bbox = comp["bbox"]
            if satellites or pointing_mode == "earth_fixed":
                coverage_result = build_coverage_grid(
                    comp["center_lat"],
                    comp["center_lon"],
                    comp["step_km"],
                    requested_step_km=comp.get("requested_step_km", comp["step_km"]),
                    satellites=satellites,
                    bbox=comp_bbox,
                    min_el_deg=min_el_deg,
                    user_id=user_id,
                    coverage_time=coverage_time,
                    coverage_result_id=coverage_result_id,
                    configured_satellite_manifest=configured_satellite_manifest,
                    return_envelope=pointing_mode == "earth_fixed",
                    pointing_mode=pointing_mode,
                    targets=targets,
                    assignment_rule=assignment_rule,
                    max_steer_deg=max_steer_deg,
                    **grid_kwargs,
                )
                grid, bounds, _ = _coverage_result_parts(coverage_result, pointing_mode)
                if pointing_mode == "earth_fixed":
                    component_results.append(coverage_result)
            else:
                grid, bounds = build_na_grid(
                    comp["center_lat"],
                    comp["center_lon"],
                    comp["step_km"],
                    bbox=comp_bbox,
                    user_id=user_id,
                    requested_step_km=comp.get("requested_step_km", comp["step_km"]),
                )
            for pt in grid:
                pt["polygon_id"] = region["id"]
                pt["polygon_name"] = region["name"]
                pt["effective_granularity_km"] = comp["step_km"]
            components_out.append(
                {
                    "grid": grid,
                    "bounds": bounds,
                    "requested_granularity_km": comp.get("requested_step_km"),
                    "effective_granularity_km": comp["step_km"],
                }
            )
            merged_region_grid.extend(grid)

        polygons_bucket.append(
            {
                "id": region["id"],
                "name": region["name"],
                "boundary": _as_boundary_feature_collection(region["geojson"]),
                "grid": merged_region_grid,
                "bounds": _union_bounds([c["bounds"] for c in components_out]),
                # V2-04: requested vs effective granularity — differ only
                # when coarsen_polygons_to_budget() scaled this polygon's
                # step up to fit the combined MAX_GRID_POINTS budget.
                "requested_granularity_km": region.get("requested_step_km"),
                "effective_granularity_km": region["step_km"],
                "components": components_out,
            }
        )
        region_points = filter_points_to_shape(merged_region_grid, region_parts)
        flat_grid.extend(region_points)
        # H4: area-weighted, not sample-count-weighted — see aggregate_polygon_stats().
        per_polygon_stats.append(
            {
                "area_km2": area_km2_multipart(region_parts),
                "total_points": len(region_points),
                "valid_rx": [
                    pt.get("rx")
                    for pt in region_points
                    if pt.get("rx") is not None and pt.get("sat_id") != "NO_VISIBLE_SAT"
                ],
            }
        )

    if pointing_mode == "earth_fixed":
        # Remaps the shared row objects in place, so flat_grid and every
        # bucket/component grid built above resolve against the one table.
        envelope = _polygon_coverage_envelope(
            [("engine", result) for result in component_results],
            polygon_digest=_polygon_geometry_digest(polygon_regions),
        )
        if coverage_envelope is not None:
            coverage_envelope.update(envelope)
    aggregate = aggregate_polygon_stats(per_polygon_stats)
    return polygons_bucket, flat_grid, aggregate


def _compute_polygon_coverage(
    polygon_regions: list[dict],
    start_time: _dt.datetime,
    duration_h: float,
    step_s: float,
    min_el_deg: float,
    grid_kwargs: dict,
    user_id: str | None = None,
) -> tuple[list[dict], dict]:
    """Run compute_temporal_coverage_grid() once per polygon-component and merge
    the results into a single list of global timesteps, each holding a
    "polygons" bucket (one entry per region: id, name, boundary, grid, bounds,
    components) alongside a flattened "grid" (all regions' points
    concatenated, each tagged with polygon_id/polygon_name) so
    write_coverage_grid_csv() and the legacy single-region payload fields
    keep working unchanged.

    V2-05: the RF/grid COMPUTATION runs once per CONNECTED COMPONENT of each
    region (region["components"], see _build_polygon_regions()), not once per
    region — see _compute_polygon_snapshot()'s matching docstring for why.
    Each region's components' per-timestep grids are merged back into one
    flat grid for that region (CSV/aggregate stats unaffected in shape), plus
    a new per-timestep "components" list (one raw grid+bounds pair per part)
    for the renderer.

    Satellite PROPAGATION, unlike the grid computation, does not depend on
    which component/region is being sampled — the same satellites are in the
    same places at a given timestep regardless of AOI. It used to be re-run
    once per component (a real, previously-flagged bottleneck: a 34-part
    imported MultiPolygon meant 34 redundant propagation round-trips to the
    constellation engine for identical positions). Now propagated once up
    front for the whole run and passed to every component call via
    compute_temporal_coverage_grid()'s precomputed_sat_snapshots.

    Args:
        polygon_regions: list of dicts with id, name, geojson, bbox, center_lat,
            center_lon, step_km, components (see _build_polygon_regions()).
        grid_kwargs: RF/antenna/link parameters shared across all polygons,
            passed straight through to compute_temporal_coverage_grid() (same
            kwargs as the existing single-region call).

    Returns:
        (merged_timesteps, aggregate_stats). Empty list/dict if no polygon
        produced any timesteps (e.g. no visible satellites).

    Each timestep's flattened "grid" (and therefore CSV rows and
    aggregate_stats) is filtered per-region to that region's actual polygon
    shape via filter_points_to_shape() — see _compute_polygon_snapshot()'s
    docstring for why each component's own raw grid is deliberately left
    unfiltered instead (heatmap render-index safety).
    """
    us = get_user_state(user_id)

    # Propagate satellite positions ONCE for the whole run — every component of
    # every region samples the exact same sim_times, and satellite positions
    # don't depend on the AOI being sampled. See this function's docstring.
    total_steps = int(math.ceil(duration_h * 3600 / step_s))
    if total_steps > MAX_TIMESTEPS:
        raise ValueError(f"Too many timesteps ({total_steps}). Max: {MAX_TIMESTEPS}")
    sim_times = [start_time + _dt.timedelta(seconds=step_s * i) for i in range(total_steps)]
    us.progress.add_message(f"Propagating satellite positions for {total_steps} timestep(s)...")
    sat_snapshots = _propagate_satellite_positions_batch(
        sim_times,
        satellites=None,
        progress_cb=lambda msg: us.progress.add_message(f"Propagating satellite positions: {msg}"),
        user_id=user_id,
        pointing_mode=grid_kwargs.get("pointing_mode"),
    )

    # (region, component, ts_list) — one compute call per component, not per
    # region. ts_list's own points carry the PARENT region's polygon_id/name
    # (components aren't separately identified downstream; they're a
    # render/budget-only concept, merged back into one region per timestep
    # immediately below).
    per_component_timesteps: list[tuple[dict, dict, list[dict]]] = []

    for region in polygon_regions:
        n_parts = len(region["components"])
        label = f"'{region['name']}'" + (f" ({n_parts} parts)" if n_parts > 1 else "")
        us.progress.add_message(f"Computing coverage grid for polygon {label}...")
        for comp in region["components"]:
            ts_list = compute_temporal_coverage_grid(
                start_time=start_time,
                duration_h=duration_h,
                step_s=step_s,
                center_lat=comp["center_lat"],
                center_lon=comp["center_lon"],
                radius_km=None,
                bbox=comp["bbox"],
                step_km=comp["step_km"],
                requested_step_km=comp.get("requested_step_km", comp["step_km"]),
                min_el_deg=min_el_deg,
                user_id=user_id,
                precomputed_sat_snapshots=sat_snapshots,
                **grid_kwargs,
            )
            for ts in ts_list:
                for pt in ts.get("grid", []):
                    pt["polygon_id"] = region["id"]
                    pt["polygon_name"] = region["name"]
                    pt["effective_granularity_km"] = comp["step_km"]
            per_component_timesteps.append((region, comp, ts_list))

    if not per_component_timesteps or not per_component_timesteps[0][2]:
        return [], {}

    region_parts = {region["id"]: polygon_parts_lonlat(region["geojson"]) for region in polygon_regions}
    # N12: each region's shape is identical across every timestep of this
    # temporal run — built once here instead of inside the per-timestep loop
    # below, which used to pay for _multipart_shape()+buffer() again on every
    # one of num_steps iterations for no reason (T redundant rebuilds).
    region_shapes = {region_id: buffered_multipart_shape(parts) for region_id, parts in region_parts.items()}

    num_steps = len(per_component_timesteps[0][2])
    merged: list[dict] = []
    # H4: area-weighted aggregate is computed from the first timestep only
    # (same "snapshot" scope the old un-weighted aggregate used — this
    # doesn't change which timestep is summarized, only how it's combined
    # across polygons). See aggregate_polygon_stats().
    first_timestep_per_polygon_stats: list[dict] = []
    for i in range(num_steps):
        time_iso = per_component_timesteps[0][2][i].get("time_iso")
        # Group this timestep's per-component results back under each
        # region, preserving region order (dicts keep insertion order, and
        # a region's first component is always inserted at its original
        # position in per_component_timesteps).
        region_components: dict[str, list[dict]] = {}
        region_lookup: dict[str, dict] = {}
        for region, comp, ts_list in per_component_timesteps:
            ts = ts_list[i] if i < len(ts_list) else {"grid": [], "bounds": {}}
            region_components.setdefault(region["id"], []).append(
                {
                    "grid": ts.get("grid", []),
                    "bounds": ts.get("bounds", {}),
                    "requested_granularity_km": comp.get("requested_step_km"),
                    "effective_granularity_km": comp["step_km"],
                }
            )
            region_lookup[region["id"]] = region

        timestep_envelope = {}
        component_timesteps = [ts_list[i] for _region, _comp, ts_list in per_component_timesteps if i < len(ts_list)]
        if any(_is_v2_coverage_timestep(ts) for ts in component_timesteps):
            # R7-02: the components' v2 envelopes become one polygon-run
            # envelope for this timestep (their assignment indices remapped in
            # place to its one table) instead of being dropped.
            if len(component_timesteps) != len(per_component_timesteps):
                raise CoverageMergeError(["conflicting_coverage_assignment_chunk"])
            timestep_envelope = _polygon_coverage_envelope(
                [
                    ("ui_temporal", {key: ts.get(key) for key in (*COVERAGE_TIMESTEP_ENVELOPE_KEYS, "grid", "bounds")})
                    for ts in component_timesteps
                ],
                polygon_digest=_polygon_geometry_digest(polygon_regions),
            )

        polygons_bucket = []
        flat_grid = []
        for region_id, comps in region_components.items():
            region = region_lookup[region_id]
            merged_region_grid = [pt for c in comps for pt in c["grid"]]
            region_points = filter_points_to_shape(
                merged_region_grid, region_parts[region_id], shape=region_shapes[region_id]
            )
            flat_grid.extend(region_points)
            polygons_bucket.append(
                {
                    "id": region["id"],
                    "name": region["name"],
                    "boundary": _as_boundary_feature_collection(region["geojson"]),
                    "grid": merged_region_grid,
                    "bounds": _union_bounds([c["bounds"] for c in comps]),
                    # V2-04: requested vs effective granularity — see
                    # _compute_polygon_snapshot()'s matching field for why.
                    "requested_granularity_km": region.get("requested_step_km"),
                    "effective_granularity_km": region["step_km"],
                    "components": comps,
                }
            )
            if i == 0:
                first_timestep_per_polygon_stats.append(
                    {
                        "area_km2": area_km2_multipart(region_parts[region_id]),
                        "total_points": len(region_points),
                        "valid_rx": [
                            pt.get("rx")
                            for pt in region_points
                            if pt.get("rx") is not None and pt.get("sat_id") != "NO_VISIBLE_SAT"
                        ],
                    }
                )
        # Satellites were propagated once up front (sat_snapshots, index-aligned
        # with this loop) but never attached to the per-timestep payload below —
        # /timestep/<index> and the frontend playback path both read this
        # "satellites" field (see compute_temporal_coverage_grid()'s own
        # per-timestep dicts for the non-polygon equivalent), so without it every
        # polygon-mode timestep after the first reported zero satellites and the
        # viewer never advanced their positions.
        merged.append(
            {
                "time_iso": time_iso,
                "grid": flat_grid,
                "polygons": polygons_bucket,
                "satellites": sat_snapshots[i] if i < len(sat_snapshots) else [],
                # The polygon-run v2 envelope (Earth-fixed), at the top level as
                # every other stored v2 timestep carries it.
                **timestep_envelope,
            }
        )

    aggregate = aggregate_polygon_stats(first_timestep_per_polygon_stats)
    return merged, aggregate


@APP.route("/globe")
@login_required
@_run_compute_guard("coverage")
@_serialize_point_live_state
def globe():
    """Coverage viewer (Cesium + heatmap)."""

    user_id = get_user_id()
    us = get_user_state(user_id)
    execution = _bind_execution_run(us, request.args.get("run_id"), "coverage")
    # Without a run id the compute guard has already reserved this request's run.
    execution = execution or (getattr(g, "run_execution", None) if has_app_context() else None)
    if execution and execution.lifecycle_state == "failed":
        return _earth_fixed_failed_response(execution.failure, execution.run_id)
    params = _slim_loading_query_params(request.args)
    # #131: the Analysis min_el_deg is the run's only elevation mask; ignore an
    # RF min_elevation_deg (old run URL or hand-made request), as the CLI does.
    params.pop("min_elevation_deg", None)
    _restore_new_live_run_from_request(us, "coverage")
    prepare_mode = params.get("prepare") == "1"
    ready_mode = params.get("ready") == "1"
    coverage_run_id = str(params.get("run_id") or "")
    if prepare_mode:
        coverage_run_id = coverage_run_id or (execution.run_id if execution else uuid.uuid4().hex)
        params["run_id"] = coverage_run_id
        _register_coverage_preparation(us, coverage_run_id)

        @after_this_request
        def _publish_coverage_preparation_result(response):
            payload = response.get_json(silent=True)
            error = payload.get("error") if isinstance(payload, dict) else None
            if response.status_code >= 400 or error:
                _finish_coverage_preparation(
                    us,
                    coverage_run_id,
                    error=error or f"Preparation failed with status {response.status_code}",
                )
            else:
                _finish_coverage_preparation(us, coverage_run_id)
            return response

    # Check for replay mode (skip normal preparation, use pre-loaded PRECOMPUTED_TIMESTEPS)
    if params.get("replay_mode") == "1":
        if not us.precomputed_timesteps:
            return "No replay data loaded. Please load a project with recorded session first.", 400
        # R7-05: the replayed series merges before the viewer is built from it.
        _require_coverage_series_merges(us.precomputed_timesteps, "replay")

        # Build minimal payload for replay from first timestep
        first_ts = us.precomputed_timesteps[0] if us.precomputed_timesteps else {}
        epoch_iso = params.get("epoch_iso") or (us.constellation_epoch.isoformat() if us.constellation_epoch else None)
        step_s = float(params.get("step_s", 5))

        # Extract bounds from first timestep for camera positioning
        replay_bounds = first_ts.get("bounds", {})
        center_lat = (replay_bounds.get("south", 0) + replay_bounds.get("north", 0)) / 2
        center_lon = (replay_bounds.get("west", 0) + replay_bounds.get("east", 0)) / 2
        # Estimate side length from bounds
        lat_span = abs(replay_bounds.get("north", 0) - replay_bounds.get("south", 0))
        lon_span = abs(replay_bounds.get("east", 0) - replay_bounds.get("west", 0))
        side_length_km = max(lat_span, lon_span) * 111  # Rough km per degree
        # /load_replay installed this replay's own RF block into cached_rf_params.
        # coverage_aoi is whatever the last Coverage run left user-wide, so it must
        # not be read here.
        replay_rf = us.cached_rf_params or {}
        replay_pointing_mode = replay_rf.get("pointing_mode") or "nadir"
        replay_targets = replay_rf.get("targets") or []

        payload = {
            "aoi": {
                "time_multiplier": 1,  # Real-time playback for replay
                "lat": center_lat,
                "lon": center_lon,
                "side_length_km": side_length_km,
                "pointing_mode": replay_pointing_mode,
                "targets": replay_targets,
            },
            "points": first_ts.get("satellites", []),
            "grid": _slim_grid(first_ts.get("grid", [])),
            "bounds": replay_bounds,
            "boundary": us.replay_boundary,  # Country/state boundary for heatmap masking
            "epoch_iso": epoch_iso,
            "step_s": step_s,
            "num_timesteps": len(us.precomputed_timesteps),
            # The v2 envelope the first frame's assignment_index values resolve
            # against, as a live or temporal viewer gets it.
            **{key: first_ts[key] for key in COVERAGE_TIMESTEP_ENVELOPE_KEYS if key in first_ts},
        }

        # Polygon-Based Coverage Prediction: a replayed live session's
        # timesteps carry a "polygons" bucket per poll() (boundary omitted
        # there to save memory across a long session, same as /timestep/<idx>)
        # — re-attach each region's boundary here from its saved .geojson file
        # so the initial payload has it (the frontend caches it client-side
        # from here for every later timestep, same pattern as a normal run).
        replay_polygons = first_ts.get("polygons") or []
        if replay_polygons:
            payload["areaOfInterestMode"] = "polygon"
            payload["polygons"] = []
            per_polygon_stats: list[dict] = []
            for p in replay_polygons:
                geojson = load_polygon_geojson(_polygon_geojson_key(us, p["id"]), user_id=get_user_id())
                boundary = _as_boundary_feature_collection(geojson) if geojson else None
                raw_grid = p.get("grid", [])
                payload["polygons"].append(
                    {
                        "id": p["id"],
                        "name": p["name"],
                        "boundary": boundary,
                        "grid": raw_grid,
                        "bounds": p.get("bounds", {}),
                        # V2-04/V2-05: carried through from the live session's
                        # saved per-tick data, if it has it (older sessions
                        # saved before these fields existed won't — falls
                        # back to None/[]).
                        "requested_granularity_km": p.get("requested_granularity_km"),
                        "effective_granularity_km": p.get("effective_granularity_km"),
                        "components": _slim_polygon_components(p.get("components"), slim=False),
                    }
                )
                # H4/H4-de-dup: raw_grid is the unfiltered bbox grid (same
                # convention as elsewhere — see _compute_polygon_snapshot's
                # docstring), so it must be filtered to this polygon's true
                # shape before feeding the aggregate, same as the live/
                # temporal paths already do. This block previously aggregated
                # over the raw, unfiltered points directly — a second bug
                # alongside the un-weighted combine below.
                if geojson:
                    parts = polygon_parts_lonlat(geojson)
                    filtered_points = filter_points_to_shape(raw_grid, parts)
                    per_polygon_stats.append(
                        {
                            "area_km2": area_km2_multipart(parts),
                            "total_points": len(filtered_points),
                            "valid_rx": [
                                pt.get("rx")
                                for pt in filtered_points
                                if pt.get("rx") is not None and pt.get("sat_id") != "NO_VISIBLE_SAT"
                            ],
                        }
                    )
            if payload["polygons"]:
                payload["boundary"] = payload["polygons"][0]["boundary"]
            payload["aggregate"] = aggregate_polygon_stats(per_polygon_stats)

        print(
            f"[Globe] Replay mode: {len(us.precomputed_timesteps)} timesteps loaded, "
            f"center=({center_lat:.2f}, {center_lon:.2f})"
        )

        return render_template(
            "coverage_viewer.html",
            cesium_base_url="/cesium/",
            cesium_token=_current_cesium_token(),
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
            attribution_context=_build_attribution_context(us.cached_rf_params, "replay"),
        )

    # If neither prepare nor ready, redirect to loading page
    if not prepare_mode and not ready_mode:
        query_params = {k: v for k, v in params.items() if k not in ["prepare", "ready"]}
        query_string = "&".join(f"{k}={url_quote(str(v), safe='')}" for k, v in query_params.items())
        return redirect(f"/globe_loading?{query_string}")

    # Canonicalize custom antenna parameters before either preparing or
    # validating a run. The form carries a short-lived custom_pattern_id,
    # while the computation and prepared-run fingerprint use the expanded
    # custom_antenna payload. Both requests must fingerprint the same form.
    params = _hydrate_current_custom_antenna_params(
        _resolve_custom_antenna_viewer_params(params),
        user_id=user_id,
    )

    # Ready renders only the run identified by the URL.  The old single-slot
    # cache let a second tab replace the payload while the first tab still had
    # a valid ready URL.
    prepared_run = None
    if ready_mode:
        prepared_run, ready_error = _get_prepared_run(
            us.progress.prepared_coverage_by_run,
            coverage_run_id,
            params,
            "coverage",
        )
        if ready_error is not None:
            return ready_error
        _restore_coverage_run_state(us, prepared_run.get("state"))
    use_cached_data = prepared_run is not None

    # Reset progress for new preparation
    if prepare_mode:
        us.progress.reset()
        us.engine_cancel_event.clear()
        with us.progress.clutter_tally_lock:
            coverage_tally = ClutterTally()
            us.progress.coverage_clutter_tally_by_run[coverage_run_id] = coverage_tally
            us.progress.coverage_clutter_tally_target = coverage_tally
            _trim_coverage_run_clutter_tallies(us.progress, coverage_run_id)
        _remove_stale_last_run_config_from_current()
        us.progress.add_message("Starting coverage prediction...")

    # Parse coverage preset for display names and boundary loading.
    preset_type = _get_str(params, "preset_type", "country").lower()
    if preset_type not in {"country", "city"}:
        preset_type = "country"
    city = _get_str(params, "city", "").strip()
    country = _get_str(params, "country", "").lower()
    state = _get_str(params, "state", "").lower()

    # Use cached data if available (skip all heavy computation)
    if use_cached_data:
        payload = prepared_run["payload"]
        boundary = prepared_run.get("boundary")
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
        cached_aoi = payload.get("aoi") if payload else {}
        clutter_mode = cached_aoi.get("clutter_mode", CLUTTER_MODE_DISABLED)
        clutter_percentile = cached_aoi.get("clutter_percentile")
        attribution_tle_source = cached_aoi.get("tle_source")
        # Get duration_h from COVERAGE_AOI for live session tracking
        duration_h = cached_aoi.get("duration_h", 1.0)
        # Polygon-Based Coverage Prediction: recover display-only state from the
        # cached payload (the heavy polygon_regions list itself is not cached —
        # only needed during fresh computation — so len() comes from the cached
        # polygons metadata instead).
        area_mode = payload.get("areaOfInterestMode", "country_preset") if payload else "country_preset"
        polygon_regions = payload.get("polygons", []) if (payload and area_mode == "polygon") else []
    else:
        # Full computation path
        const_mode = _get_str(params, "const_mode", "synthetic").lower()
        # This run's timesteps start empty in every mode (fixed, live and GEO
        # multibeam too, not only the temporal paths below), before any branch
        # can return: a run's state is copied from the user's earlier state, so
        # neither a failure nor a mode without timesteps may leave another run's
        # timesteps readable as this run's.
        us.precomputed_timesteps = []

        # Clear caches from previous runs to avoid resource exhaustion
        clear_tile_cache()
        clear_clutter_cache()

        # Parse coverage parameters
        center_lat = _get_float(params, "cov_lat", 36.2)
        center_lon = _get_float(params, "cov_lon", 138.2)
        side_length_km = _get_float(params, "cov_side", 1000.0, min_val=20.0, max_val=10000.0)
        span_km = side_length_km / 2  # Half-width for grid generation
        requested_step_km, step_km = _get_float_pair(params, "grid_granularity", 25.0, min_val=0.25, max_val=100.0)
        # Before the RF checks, so nadir, Earth-fixed and GEO multibeam give
        # one error for it.
        min_el_error = _validate_analysis_min_elevation(params, "coverage")
        if min_el_error:
            us.progress.error = min_el_error
            us.progress.complete = True
            return jsonify({"ready": False, "error": min_el_error}), 400
        min_el_deg = _get_float(params, "min_el_deg", 10.0, min_val=0.0, max_val=90.0)

        # Temporal coverage parameters depend on mode
        if const_mode == "live":
            # Live mode: polling interval and recording duration
            refresh_sec = _get_int(
                params,
                "polling_interval_s",
                LIVE_POLL_INTERVAL_DEFAULT_S,
                min_val=LIVE_POLL_INTERVAL_MIN_S,
                max_val=LIVE_POLL_INTERVAL_MAX_S,
            )
            duration_h = _get_float(
                params,
                "live_recording_duration_h",
                LIVE_RECORDING_DURATION_DEFAULT_H,
                min_val=LIVE_RECORDING_DURATION_MIN_H,
                max_val=LIVE_RECORDING_DURATION_MAX_H,
            )
            step_s = 60  # Not used in live mode (no pre-computation)
            time_multiplier = 1.0  # Not used in live mode (real-time)
        elif const_mode == "geo":
            timing_error = _validate_geo_coverage_timing(params)
            if timing_error:
                us.progress.error = timing_error
                us.progress.complete = True
                return jsonify({"ready": False, "error": timing_error}), 400
            time_multiplier = _get_float(params, "time_mult", 18.0, min_val=1.0, max_val=100.0)
            refresh_sec = _get_int(params, "refresh_sec", 5, min_val=1, max_val=60)
            duration_h = _get_float(params, "duration_h", DEFAULT_COVERAGE_DURATION_H, min_val=0.1, max_val=48.0)
            step_s = _get_int(params, "step_s", DEFAULT_COVERAGE_STEP_S, min_val=60, max_val=3600)
        else:
            # Synthetic mode: UI refresh, pre-computation duration and step, time multiplier
            time_multiplier = _get_float(params, "time_mult", 18.0, min_val=1.0, max_val=100.0)
            refresh_sec = _get_int(params, "refresh_sec", 5, min_val=1, max_val=60)
            duration_h = _get_float(
                params, "coverage_duration_h", DEFAULT_COVERAGE_DURATION_H, min_val=0.1, max_val=24.0
            )
            step_s = _get_int(params, "coverage_step_s", DEFAULT_COVERAGE_STEP_S, min_val=10, max_val=600)

        # Polygon-Based Coverage Prediction: area_of_interest_mode selects between
        # the legacy country/state boundary below and a list of user-drawn/imported
        # polygon regions, each computed independently (see _compute_polygon_coverage).
        area_mode = _get_str(params, "area_of_interest_mode", "country_preset")
        polygon_regions: list[dict] = []

        if area_mode == "polygon":
            polygon_regions, region_error = _build_polygon_regions(us, user_id)
            if region_error:
                us.progress.error = region_error
                us.progress.complete = True
                return jsonify({"ready": False, "error": us.progress.error})

            boundary = None  # legacy single-boundary field unused in polygon mode
            coverage_bbox = None
            _union_bbox, center_lat, center_lon, side_length_km = _polygon_regions_union_bbox(polygon_regions)
            step_km = polygon_regions[0]["step_km"]  # fallback default; each region uses its own step internally
        else:
            # Load country, state, or city boundary for masking.
            if preset_type == "city" and city:
                boundary = load_city_boundary(city, BOUNDARIES_DIR, us.progress.add_message)
                if boundary is None:
                    us.progress.error = f"City boundary not found: {city}"
                    us.progress.complete = True
                    return jsonify({"ready": False, "error": us.progress.error})
            elif country:
                boundary = load_country_boundary(
                    country, BOUNDARIES_DIR, us.progress.add_message, state_code=state if state else None
                )
            else:
                boundary = None

            # Set active bounding box for clutter tile optimization and grid generation
            coverage_bbox = boundary_bbox(boundary)
            if coverage_bbox:
                # Calculate center from bbox
                center_lat = (coverage_bbox[1] + coverage_bbox[3]) / 2.0
                center_lon = (coverage_bbox[0] + coverage_bbox[2]) / 2.0
                us.progress.add_message(
                    f"Using boundary bbox: {coverage_bbox[1]:.2f}°N to {coverage_bbox[3]:.2f}°N, "
                    f"{coverage_bbox[0]:.2f}°E to {coverage_bbox[2]:.2f}°E"
                )
        # RF parameters
        invalid_rf_response = _reject_invalid_cn_rf_inputs(params)
        if invalid_rf_response is not None:
            return invalid_rf_response
        rf = parse_rf_params(params, path_default_min_elevation_deg=10.0)
        if rf.get("pointing_mode", "nadir") == "earth_fixed":
            # Issue #131: one minimum elevation per run, the Analysis tab's
            # min_el_deg. The form no longer sends min_elevation_deg, so the
            # parser falls back to min_el_deg; the parsed value is the one
            # Coverage elevation mask (cell visibility and target assignment).
            # A request's RF min_elevation_deg is ignored at the route (#131),
            # so the parser takes min_el_deg; blank means 10 deg. Nadir keeps
            # the Coverage form value unchanged.
            min_el_deg = float(rf["min_elevation_deg"])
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
        clutter_mode = rf["clutter_mode"]
        clutter_percentile = rf["clutter_percentile"]
        additional_losses_db = rf["additional_losses_db"]
        polarization_loss_db = rf["polarization_loss_db"]
        system_noise_temp_k = rf["system_noise_temp_k"]
        bandwidth_hz = rf["bandwidth_hz"]
        digital_link = rf["digital_link"]
        mcs_selection = rf["mcs_selection"]
        modulation = rf["modulation"]
        code_rate = rf["code_rate"]
        shannon_attenuation_factor = rf["shannon_attenuation_factor"]
        overhead_percent = rf["overhead_percent"]
        compute_pfd = rf["compute_pfd"]
        pfd_limit_band = rf["pfd_limit_band"]
        pfd_ref_bw_hz = rf["pfd_ref_bw_hz"]
        pfd_l0_dbw_m2 = rf["pfd_l0_dbw_m2"]
        pfd_l25_dbw_m2 = rf["pfd_l25_dbw_m2"]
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
        attribution_tle_source = None
        max_sats = 100
        fixed_sat = None  # Will be set for fixed satellite mode
        new_live_payload = None

        if const_mode == "fixed":
            # Fixed satellite mode: single satellite at specified position (for deterministic testing)
            fixed_sat_lat = _get_float(params, "fixed_sat_lat", 0.0)
            fixed_sat_lon = _get_float(params, "fixed_sat_lon", 0.0)
            fixed_sat_alt_km = _get_float(params, "fixed_sat_alt_km", 500.0, min_val=100.0, max_val=40000.0)
            alt_km = fixed_sat_alt_km
            constellation_name = "Fixed"
            us.progress.add_message(
                f"Mode: Fixed satellite at ({fixed_sat_lat:.4f}, {fixed_sat_lon:.4f}, {fixed_sat_alt_km:.0f} km)"
            )
            # Create fixed satellite dict (no constellation building needed)
            fixed_sat = {
                "id": "FIXED_SAT",
                "canonical_sat_id": "fixed-0",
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
            attribution_tle_source = tle_source
            max_sats = _get_int(params, "max_sats", 100, min_val=10, max_val=500)
            live_source = str(params.get("live_source") or "category")
            if live_source in {"tle_list", "ids_names"}:
                try:
                    new_live_payload = _load_new_live_payload(params)
                    max_sats = len(new_live_payload.get("satellites", []))
                    tle_source = new_live_payload.get("provider") or "user_tle"
                    attribution_tle_source = "celestrak" if live_source == "ids_names" else None
                except Exception as e:
                    us.progress.error = str(e)
                    us.progress.complete = True
                    return jsonify({"ready": False, "error": str(e)})
            constellation_name = _get_constellation_name(category_id)
            if live_source == "tle_list":
                constellation_name = "User TLEs"
            elif live_source == "ids_names":
                constellation_name = "Selected satellites"
            us.progress.add_message(f"Mode: Live {constellation_name} satellites (via {tle_source.title()})")

            # Check if using saved TLEs from project
            use_saved_tles = params.get("use_saved_tles") == "1" and us.saved_project_tles and new_live_payload is None
            if use_saved_tles:
                saved_category_id = us.saved_project_tles.get("category_id")
                saved_tle_source = us.saved_project_tles.get("tle_source")
                if (
                    saved_category_id is None
                    or int(saved_category_id) != int(category_id)
                    or (saved_tle_source and saved_tle_source != tle_source)
                ):
                    APP.logger.info(
                        "Ignoring saved TLEs for category/source %s/%s; selected %s/%s",
                        saved_category_id,
                        saved_tle_source,
                        category_id,
                        tle_source,
                    )
                    use_saved_tles = False

            # Parse saved epoch for reproducibility
            saved_epoch = None
            preloaded_tles = None
            preloaded_origin = None
            if new_live_payload is not None:
                preloaded_tles = new_live_payload.get("satellites")
                preloaded_origin = _live_payload_tles_origin(new_live_payload, live_source)
                saved_epoch = _resolve_scenario_epoch(params, new_live_payload)
            elif use_saved_tles:
                preloaded_tles = us.saved_project_tles.get("satellites")
                preloaded_origin = _saved_project_tles_origin(us.saved_project_tles)
                saved_epoch = _resolve_scenario_epoch(params, saved_tles=us.saved_project_tles, is_saved_replay=True)

            # Build satellite constellation from TLEs
            live_sats = build_live_coverage_constellation(
                category_id,
                max_sats,
                tle_source,
                preloaded_tles=preloaded_tles,
                saved_epoch=saved_epoch,
                user_id=user_id,
                preloaded_origin=preloaded_origin,
            )
            if not live_sats and not us.constellation_sats:
                us.progress.error = _live_tle_load_error(
                    live_source,
                    len(preloaded_tles or []),
                    constellation_name,
                    category_id,
                )
                us.progress.complete = True
                return jsonify({"ready": False, "error": us.progress.error})
        elif const_mode == "geo":
            # GEO/IGSO constellation mode for coverage
            geo_source = _get_str(params, "geo_source", "manual")
            alt_km = GEO_ALTITUDE_KM
            constellation_name = "GEO"

            geo_satellites = []
            multibeam_enabled = _get_str(params, "multibeam_enabled", "0") == "1"
            multibeam_beams = _parse_multibeam_beams(params) if multibeam_enabled else []

            if area_mode == "polygon" and multibeam_enabled and multibeam_beams:
                us.progress.error = (
                    "Polygon-based coverage prediction does not support Spot Beams mode — "
                    "multibeam targets explicit beam pointing positions, not an area of interest. "
                    "Switch back to Country Preset, or disable Multibeam."
                )
                us.progress.complete = True
                return jsonify({"ready": False, "error": us.progress.error})

            if geo_source == "preset":
                preset_key = _get_str(params, "geo_preset", "india_insat")
                preset = GEO_PRESETS.get(preset_key)
                if preset:
                    geo_satellites = preset["satellites"]
                    constellation_name = preset["name"]
                    us.progress.add_message(f"Mode: GEO preset '{preset['name']}' ({len(geo_satellites)} satellites)")

            elif geo_source == "live":
                geo_category_id = _get_int(params, "geo_category", 100)
                max_geo_sats = _get_int(params, "max_geo_sats", 50, min_val=1, max_val=200)
                attribution_tle_source = "celestrak"
                us.progress.add_message(f"Fetching live GEO TLEs (category {geo_category_id})...")
                # Use live constellation builder for coverage
                geo_live_sats = build_live_coverage_constellation(
                    geo_category_id,
                    max_geo_sats,
                    "celestrak",
                    user_id=user_id,
                )
                if not geo_live_sats and not us.constellation_sats:
                    us.progress.error = (
                        f"No GEO live satellites loaded for category {geo_category_id}. "
                        "TLE fetch may have failed; check constellation engine logs."
                    )
                    us.progress.complete = True
                    return jsonify({"ready": False, "error": us.progress.error})
                constellation_name = "GEO Live"

            else:
                # Manual: parse satellite list from form
                geo_sats_json = _get_str(params, "geo_satellites_json", "[]")
                try:
                    geo_satellites = json.loads(geo_sats_json)
                except json.JSONDecodeError:
                    geo_satellites = []
                us.progress.add_message(f"Mode: GEO manual ({len(geo_satellites)} satellites)")
                if multibeam_enabled:
                    geo_satellites = _repair_geo_satellite_names_for_multibeam(geo_satellites, multibeam_beams)

            # Build GEO constellation for manual/preset sources
            if geo_source != "live":
                epoch_raw = _get_str(params, "epoch", "")
                try:
                    start_dt = (
                        _dt.datetime.fromisoformat(epoch_raw.replace("Z", "+00:00"))
                        if epoch_raw
                        else _dt.datetime.now(_dt.timezone.utc)
                    )
                except ValueError:
                    start_dt = _dt.datetime.now(_dt.timezone.utc)

                if not geo_satellites:
                    us.progress.error = "No GEO satellites defined. Add at least one satellite."
                    us.progress.complete = True
                    return jsonify({"ready": False, "error": us.progress.error})

                # Populates CONSTELLATION_PARAMS (mode="geo") and CONSTELLATION_EPOCH
                geo_static_sats = build_geo_coverage_constellation(geo_satellites, start_dt, user_id=user_id)
                if not geo_static_sats and us.progress.error:
                    us.progress.complete = True
                    return jsonify({"ready": False, "error": us.progress.error})

            num_planes = 1
            sats_per_plane = len(geo_satellites) if geo_satellites else 0

            # Multibeam CINR parameters (GEO + Coverage + Manual only)
            if multibeam_enabled:
                multibeam_bandwidth_mhz = _get_float(
                    params, "multibeam_bandwidth_mhz", 500.0, min_val=1.0, max_val=10000.0
                )
                freq_reuse_factor = _get_int(params, "freq_reuse_factor", 3, min_val=1, max_val=4)
                cinr_floor_db = _get_float(params, "cinr_floor_db", -5.0, min_val=-60.0, max_val=0.0)
                us.progress.add_message(
                    f"Multibeam CINR: {len(multibeam_beams)} beams, FR{freq_reuse_factor}, {multibeam_bandwidth_mhz:.0f} MHz"
                )

        else:
            # Synthetic constellation
            num_planes = _get_int(params, "num_planes", 6, min_val=1, max_val=5000)
            sats_per_plane = _get_int(params, "sats_per_plane", 11, min_val=1, max_val=5000)
            total_sat_error = _total_satellite_count_error(num_planes * sats_per_plane)
            if total_sat_error:
                us.progress.error = total_sat_error
                us.progress.complete = True
                return jsonify({"ready": False, "error": total_sat_error})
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

            us.progress.add_message("Building synthetic constellation...")
            build_coverage_constellation(
                num_planes,
                sats_per_plane,
                alt_km,
                inc_deg,
                raan_spacing,
                phase_offset,
                constellation_pattern,
                epoch=synth_epoch,
                user_id=user_id,
            )

        # Store AOI for polling
        us.coverage_aoi = {
            "lat": center_lat,
            "lon": center_lon,
            "side_length_km": side_length_km,
            "bbox": coverage_bbox,  # None for manual mode, (min_lon, min_lat, max_lon, max_lat) for boundary mode
            # Polygon-Based Coverage Prediction: lets poll() (Live mode's ongoing
            # updates) know to rebuild polygon_regions and compute per-region
            # instead of the single legacy bbox above.
            "area_of_interest_mode": area_mode,
            "step_km": step_km,
            "requested_step_km": requested_step_km,
            "min_el_deg": min_el_deg,
            "time_multiplier": time_multiplier,
            "refresh_sec": refresh_sec,
            "eirp_dbw": eirp_dbw,
            "rx_gain_dbi": rx_gain_dbi,
            "beamwidth_deg": beamwidth_deg,
            "frequency_hz": frequency_hz,
            "antenna_model": antenna_model,
            "custom_antenna": rf.get("custom_antenna"),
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
            "preset_type": preset_type,
            "city": city if preset_type == "city" else "",
            "duration_h": duration_h,
            "step_s": step_s,
            "tle_source": attribution_tle_source,
            "max_sats": max_sats,
            # ITU-R P.618 atmospheric loss parameters
            "atmospheric_mode": atmospheric_mode,
            "availability_percent": availability_percent,
            "aperture_radius_wl": aperture_radius_wl,
            **_clutter_fields(clutter_mode, clutter_percentile),
            # Phased array parameters
            "num_elements_x": num_elements_x,
            "num_elements_y": num_elements_y,
            "spacing_wl": spacing_wl,
            "element_exponent": element_exponent,
            # Additional losses
            "additional_losses_db": additional_losses_db,
            "polarization_loss_db": polarization_loss_db,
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
            "pointing_mode": rf.get("pointing_mode", "nadir"),
            "targets": rf.get("targets", []),
            "assignment_rule": rf.get("assignment_rule", "highest_elevation"),
            "max_steer_deg": rf.get("max_steer_deg", 60.0),
        }
        us.sim_start_time = _dt.datetime.now(_dt.timezone.utc)

        # Initialize live session tracking for continuous RF logging
        if const_mode == "live":
            us.live_session_active = True
            us.live_session_start = _dt.datetime.now(_dt.timezone.utc)
            us.live_session_duration = duration_h * 3600.0  # Convert hours to seconds
            us.live_coverage_result_id = str(uuid.uuid4())
            us.live_configured_satellite_manifest = []
            # Clear previous session data and cache settings for replay
            us.live_session_timesteps = []
            us.live_session_boundary_warning_sent = False
            us.cached_polling_interval = refresh_sec  # In /globe, polling interval is stored in refresh_sec
            us.cached_rf_params = {
                **_clutter_fields(clutter_mode, clutter_percentile),
                "atmospheric_mode": atmospheric_mode,
                "antenna_model": antenna_model,
                "custom_antenna": rf.get("custom_antenna"),
                "frequency_hz": frequency_hz,
                "eirp_dbw": eirp_dbw,
                "rx_gain_dbi": rx_gain_dbi,
                "beamwidth_deg": beamwidth_deg,
                "additional_losses_db": additional_losses_db,
                "polarization_loss_db": polarization_loss_db,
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
                "pointing_mode": rf.get("pointing_mode", "nadir"),
                "targets": rf.get("targets", []),
            }
            us.progress.add_message(f"Live session started (duration: {duration_h}h)")
        else:
            us.live_session_active = False

        # Multibeam CINR branch (GEO + Coverage + multibeam_enabled)
        # This computes a single-timestep CINR grid and skips the normal temporal flow.
        if const_mode == "geo" and locals().get("multibeam_enabled") and locals().get("multibeam_beams"):
            from multibeam_cinr_client import compute_multibeam_cinr_grid as _compute_cinr

            # One epoch for the satellite position and the CSV timestamp (P-5).
            epoch_dt = _to_utc(us.constellation_epoch or _dt.datetime.now(_dt.timezone.utc))
            # Get satellite position: propagate GEO constellation to get first sat
            all_sats = propagate_satellite_positions(
                epoch_dt,
                user_id=user_id,
                pointing_mode=rf.get("pointing_mode", "nadir"),
            )
            if not all_sats:
                us.progress.error = "No satellite position available for multibeam CINR"
                return jsonify({"ready": False, "error": us.progress.error})
            if len(all_sats) > 1:
                us.progress.add_message(
                    f"WARNING: Multibeam uses first satellite only ({all_sats[0].get('name', 'GEO-1')})"
                )
            sat = all_sats[0]

            if not multibeam_beams:
                us.progress.error = "Multibeam enabled but no beams defined"
                return jsonify({"ready": False, "error": us.progress.error})

            us.progress.add_message(f"Computing multibeam CINR grid ({len(multibeam_beams)} beams)...")
            _http_cinr = _radio_multibeam_cinr_http(
                sat_lat=sat["lat"],
                sat_lon=sat["lon"],
                sat_alt_km=sat["alt_km"],
                beams=multibeam_beams,
                rf_params=rf,
                freq_reuse_factor=freq_reuse_factor,
                bandwidth_mhz=multibeam_bandwidth_mhz,
                system_noise_temp_k=system_noise_temp_k,
                bandwidth_hz=bandwidth_hz,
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
                custom_antenna=rf.get("custom_antenna"),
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
                cancel_event=us.engine_cancel_event,
                owned_job_ids=us.radio_engine_jobs,
            )
            if _http_cinr is not None:
                grid, bounds = _http_cinr
                _record_coverage_run_clutter_result(us.progress, coverage_run_id, _http_cinr)
            else:
                _fallback_cinr = _compute_cinr(
                    sat_lat=sat["lat"],
                    sat_lon=sat["lon"],
                    sat_alt_km=sat["alt_km"],
                    beams=multibeam_beams,
                    freq_reuse_factor=freq_reuse_factor,
                    bandwidth_mhz=multibeam_bandwidth_mhz,
                    system_noise_temp_k=system_noise_temp_k,
                    bandwidth_hz=bandwidth_hz,
                    digital_link=digital_link,
                    mcs_selection=mcs_selection,
                    modulation=modulation,
                    code_rate=code_rate,
                    shannon_attenuation_factor=shannon_attenuation_factor,
                    overhead_percent=overhead_percent,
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
                    clutter_mode=clutter_mode,
                    clutter_percentile=clutter_percentile,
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
                grid, bounds = _fallback_cinr
                _record_coverage_run_clutter_result(us.progress, coverage_run_id, _fallback_cinr)
            # Both branches return engine-produced bounds; annotate once (GA-015).
            bounds = _annotate_requested_spacing(bounds, step_km, requested_step_km)
            us.progress.add_message(f"CINR grid complete: {len(grid)} points")

            # Write coverage_grid.csv (spec of 20 Nov 2026): clip to the preset
            # boundary first, then build writer copies of the clipped points; the
            # engine grid stays as it is for the viewer payload below (P-2).
            out_dir = resolve_output_dir()
            multibeam_csv_timesteps, multibeam_rows = _preset_csv_timesteps(
                [{"time_iso": epoch_dt.isoformat(), "grid": grid}],
                boundary,
                (preset_type, country, state, city),
                step_km=step_km,
                warn=us.progress.add_message,
            )
            multibeam_csv_timesteps = [
                {
                    **timestep,
                    "grid": build_multibeam_coverage_points(
                        timestep["grid"],
                        sat_id=sat["canonical_sat_id"],
                        sat_name=sat.get("name") or sat["canonical_sat_id"],
                        sat=sat,
                        min_el_deg=min_el_deg,
                        additional_losses_db=additional_losses_db,
                        polarization_loss_db=polarization_loss_db,
                    ),
                }
                for timestep in multibeam_csv_timesteps
            ]
            write_coverage_grid_csv(
                multibeam_csv_timesteps,
                BASE_DIR / "coverage_grid.csv",
                include_doppler=True,
                include_multibeam=True,
                output_dir=out_dir,
                clutter=_run_clutter_envelope_from_tally(
                    clutter_mode,
                    clutter_percentile,
                    frequency_hz,
                    _get_coverage_run_clutter_tally(us.progress, coverage_run_id),
                ),
            )
            us.progress.add_message(f"Wrote coverage_grid.csv ({multibeam_rows:,} rows)")
            _publish_prepared_exports_to_run(coverage_run_id, "coverage_grid.csv")

            # Build payload (static single-timestep, like fixed mode)
            # Slim grid and AOI to remove fields only needed for CSV (already written above)
            payload = {
                "aoi": _slim_aoi(us.coverage_aoi),
                "points": all_sats,
                "grid": _slim_grid(grid),
                "bounds": bounds,
                "boundary": boundary,
                "altKm": alt_km,
                "multibeam": True,
                "clutter": _run_clutter_envelope_from_tally(
                    clutter_mode,
                    clutter_percentile,
                    frequency_hz,
                    _get_coverage_run_clutter_tally(us.progress, coverage_run_id),
                ),
                "multibeam_config": {
                    "satellite_name": sat.get("name") or sat.get("id") or "GEO-1",
                    "satellite_id": sat.get("id") or sat.get("name") or "GEO-1",
                    "beams": multibeam_beams,
                    "freq_reuse_factor": freq_reuse_factor,
                    "bandwidth_mhz": multibeam_bandwidth_mhz,
                    "num_beams": len(multibeam_beams),
                    "cinr_floor_db": cinr_floor_db,
                },
            }

            if prepare_mode:
                _store_prepared_run(
                    us,
                    us.progress.prepared_coverage_by_run,
                    coverage_run_id,
                    params,
                    "coverage",
                    {
                        "payload": payload,
                        "boundary": boundary,
                        "state": _capture_coverage_run_state(us),
                    },
                )
                us.progress.coverage_clutter_tally_target = None
                us.progress.complete = True
                us.progress.add_message("Ready! Loading visualization...")
                return jsonify({"ready": True, "clutter": payload["clutter"], "run_id": coverage_run_id})

            country_name = _city_preset_label(city) if preset_type == "city" else COUNTRY_DISPLAY_NAMES.get(country, "")
            state_name = "" if preset_type == "city" else INDIA_STATES.get(state, {}).get("name", "")

            return render_template(
                "coverage_viewer.html",
                cesium_base_url="/cesium/",
                cesium_token=_current_cesium_token(),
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
                attribution_context=_build_attribution_context(
                    {
                        "clutter_mode": clutter_mode,
                        "tle_source": attribution_tle_source,
                    },
                    const_mode,
                ),
            )

        # Shared RF/antenna/link kwargs for the polygon-mode single-snapshot path
        # (_compute_polygon_snapshot) — same parameter set the non-polygon
        # build_coverage_grid() calls below pass inline, factored out once here
        # since Fixed and Live modes both need it.
        _snapshot_grid_kwargs = {
            "eirp_dbw": eirp_dbw,
            "rx_gain_dbi": rx_gain_dbi,
            "beamwidth_deg": beamwidth_deg,
            "frequency_hz": frequency_hz,
            "aperture_radius_m": aperture_radius_m,
            "antenna_model": antenna_model,
            "max_gain_dbi": max_gain_dbi,
            "ln_db": ln_db,
            "ellipticity_ratio": ellipticity_ratio,
            **_clutter_fields(clutter_mode, clutter_percentile),
            "atmospheric_mode": atmospheric_mode,
            "availability_percent": availability_percent,
            "aperture_radius_wl": aperture_radius_wl,
            "num_elements_x": num_elements_x,
            "num_elements_y": num_elements_y,
            "spacing_wl": spacing_wl,
            "element_exponent": element_exponent,
            "additional_losses_db": additional_losses_db,
            "polarization_loss_db": polarization_loss_db,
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
            "custom_antenna": rf.get("custom_antenna"),
        }
        polygons_bucket: list[dict] = []
        aggregate_stats: dict = {}

        # Initial satellite positions and grid
        coverage_metadata = {}
        if const_mode == "fixed":
            # Fixed satellite mode: single satellite at specified position (deterministic testing)
            now_iso = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            all_sats = [fixed_sat]
            us.progress.add_message(
                f"Using fixed satellite at ({fixed_sat['lat']:.4f}, {fixed_sat['lon']:.4f}, {fixed_sat['alt_km']:.0f} km)"
            )

            if area_mode == "polygon":
                us.progress.add_message(f"Building coverage grid(s) for {len(polygon_regions)} polygon region(s)...")
                # V2-06: any failure computing any one of the polygons (e.g.
                # the well-known "Coverage grid requires the radio engine"
                # RuntimeError, not a ValueError) must surface the app's
                # normal clean progress-error response, not an unhandled 500
                # — no partial CSV is ever at risk either way, since nothing
                # is written until every polygon's compute succeeds.
                try:
                    polygons_bucket, grid, aggregate_stats = _compute_polygon_snapshot(
                        polygon_regions,
                        all_sats,
                        _snapshot_grid_kwargs,
                        min_el_deg,
                        user_id=user_id,
                        pointing_mode=rf.get("pointing_mode", "nadir"),
                        targets=rf.get("targets", []),
                        assignment_rule=rf.get("assignment_rule", "highest_elevation"),
                        max_steer_deg=rf.get("max_steer_deg", 60.0),
                        coverage_time=now_iso,
                        coverage_result_id=(
                            str(uuid.uuid4()) if rf.get("pointing_mode", "nadir") == "earth_fixed" else None
                        ),
                        configured_satellite_manifest=(
                            _configured_coverage_manifest(us, us.constellation_epoch)
                            if rf.get("pointing_mode", "nadir") == "earth_fixed"
                            else None
                        ),
                        coverage_envelope=coverage_metadata,
                    )
                except (RfParamParseError, RadioValidationError, EarthFixedRuntimeError, CoverageMergeError):
                    # Typed Earth-fixed runtime/propagation failures reach the
                    # dedicated 500 error handler as the exact envelope.
                    raise
                except Exception as e:
                    us.progress.error = str(e)
                    return jsonify({"ready": False, "error": str(e)})
                bounds = polygons_bucket[0]["bounds"] if polygons_bucket else {}
            else:
                us.progress.add_message(
                    f"Building coverage grid ({side_length_km:.0f} km side, {step_km:.0f} km step)..."
                )
                pointing_mode = rf.get("pointing_mode", "nadir")
                if pointing_mode == "earth_fixed":
                    fixed_result_id = str(uuid.uuid4())
                    fixed_manifest = build_fixed_manifest(
                        fixed_sat["lat"], fixed_sat["lon"], fixed_sat["alt_km"], us.constellation_epoch
                    )
                    coverage_result = build_coverage_grid(
                        center_lat,
                        center_lon,
                        step_km,
                        requested_step_km=requested_step_km,
                        satellites=all_sats,
                        radius_km=span_km if not coverage_bbox else None,
                        bbox=coverage_bbox,
                        min_el_deg=min_el_deg,
                        user_id=user_id,
                        coverage_time=now_iso,
                        coverage_result_id=fixed_result_id,
                        configured_satellite_manifest=fixed_manifest,
                        return_envelope=True,
                        pointing_mode=pointing_mode,
                        targets=rf.get("targets", []),
                        assignment_rule=rf.get("assignment_rule", "highest_elevation"),
                        max_steer_deg=rf.get("max_steer_deg", 60.0),
                        **_snapshot_grid_kwargs,
                    )
                    grid, bounds, coverage_metadata = _coverage_result_parts(coverage_result, pointing_mode)
                    us.coverage_aoi["coverage_result_id"] = fixed_result_id
                    us.coverage_aoi["configured_satellite_manifest"] = fixed_manifest
                else:
                    grid, bounds = build_coverage_grid(
                        center_lat,
                        center_lon,
                        step_km,
                        requested_step_km=requested_step_km,
                        satellites=all_sats,
                        radius_km=span_km if not coverage_bbox else None,
                        bbox=coverage_bbox,
                        min_el_deg=min_el_deg,
                        user_id=user_id,
                        **_snapshot_grid_kwargs,
                    )

            us.progress.add_message(f"Grid complete: {len(grid)} points calculated")
            # Debug logging
            print(f"[DEBUG] Fixed mode grid bounds: {bounds}")
            if grid:
                print(f"[DEBUG] First point: grid_lat={grid[0].get('grid_lat')}, grid_lon={grid[0].get('grid_lon')}")
                print(f"[DEBUG] Last point: grid_lat={grid[-1].get('grid_lat')}, grid_lon={grid[-1].get('grid_lon')}")

            # Write single timestep to CSV
            timesteps = [{"time_iso": now_iso, "grid": grid, "bounds": bounds, **coverage_metadata}]
            # R7-05: the timestep the CSV and viewer get merges first (a
            # polygon one with its components).
            _require_coverage_series_merges(
                [{**timesteps[0], "polygons": polygons_bucket}] if polygons_bucket else timesteps, "ui_temporal"
            )
            csv_timesteps, csv_rows = _preset_csv_timesteps(
                timesteps,
                boundary,
                (preset_type, country, state, city),
                step_km=step_km,
                warn=us.progress.add_message,
            )
            out_dir = resolve_output_dir()
            write_coverage_grid_csv(
                csv_timesteps,
                BASE_DIR / "coverage_grid.csv",
                include_doppler=True,
                output_dir=out_dir,
                clutter=_run_clutter_envelope_from_tally(
                    clutter_mode,
                    clutter_percentile,
                    frequency_hz,
                    _get_coverage_run_clutter_tally(us.progress, coverage_run_id),
                ),
            )
            us.progress.add_message(f"Wrote coverage_grid.csv (single snapshot for fixed satellite, {csv_rows:,} rows)")
            _publish_prepared_exports_to_run(coverage_run_id, "coverage_grid.csv")
            if area_mode == "polygon":
                _mark_polygons_clean(us, polygon_regions)

        elif const_mode == "live":
            # Propagate TLE-based satellites to appropriate time
            # For TLE reproducibility: use saved epoch if available, otherwise current time
            if us.using_saved_epoch and us.constellation_epoch:
                sim_time = us.constellation_epoch
                print(f"[PrepareGlobe] Using saved epoch for initial propagation: {sim_time.isoformat()}")
            else:
                sim_time = _dt.datetime.now(_dt.timezone.utc)
            all_sats = propagate_satellite_positions(
                sim_time, user_id=user_id, pointing_mode=rf.get("pointing_mode", "nadir")
            )
            # The configured TLE manifest identifies Earth-fixed coverage results
            # only (every consumer is earth_fixed-gated, as in /poll).
            if rf.get("pointing_mode", "nadir") == "earth_fixed":
                tle_rows = (us.session_tles or {}).get("satellites") if isinstance(us.session_tles, dict) else None
                if not tle_rows:
                    tle_rows = locals().get("preloaded_tles")
                if tle_rows:
                    us.live_configured_satellite_manifest = build_tle_manifest(tle_rows)
            if rf.get("pointing_mode", "nadir") == "earth_fixed":
                us.coverage_aoi["coverage_result_id"] = us.live_coverage_result_id
                us.coverage_aoi["configured_satellite_manifest"] = us.live_configured_satellite_manifest
            us.progress.add_message(f"Propagated {len(all_sats)} satellites for coverage...")

            if coverage_bbox:
                bbox_width_km = (coverage_bbox[2] - coverage_bbox[0]) * 111.320 * math.cos(math.radians(center_lat))
                bbox_height_km = (coverage_bbox[3] - coverage_bbox[1]) * 110.574
                us.progress.add_message(
                    f"Building coverage grid ({bbox_width_km:.0f} x {bbox_height_km:.0f} km, {step_km:.0f} km step)..."
                )
            else:
                us.progress.add_message(
                    f"Building coverage grid ({side_length_km:.0f} km side, {step_km:.0f} km step)..."
                )

            if area_mode == "polygon":
                us.progress.add_message(f"Building coverage grid(s) for {len(polygon_regions)} polygon region(s)...")
                # V2-06: see the matching comment on the Fixed-mode branch above.
                try:
                    polygons_bucket, grid, aggregate_stats = _compute_polygon_snapshot(
                        polygon_regions,
                        all_sats,
                        _snapshot_grid_kwargs,
                        min_el_deg,
                        user_id=user_id,
                        pointing_mode=rf.get("pointing_mode", "nadir"),
                        targets=rf.get("targets", []),
                        assignment_rule=rf.get("assignment_rule", "highest_elevation"),
                        max_steer_deg=rf.get("max_steer_deg", 60.0),
                        coverage_time=(
                            normalize_simulation_time(sim_time.strftime("%Y-%m-%dT%H:%M:%SZ"))[0]
                            or sim_time.strftime("%Y-%m-%dT%H:%M:%SZ")
                        ),
                        coverage_result_id=(
                            us.live_coverage_result_id if rf.get("pointing_mode", "nadir") == "earth_fixed" else None
                        ),
                        configured_satellite_manifest=(
                            us.live_configured_satellite_manifest
                            if rf.get("pointing_mode", "nadir") == "earth_fixed"
                            else None
                        ),
                        coverage_envelope=coverage_metadata,
                    )
                except (RfParamParseError, RadioValidationError, EarthFixedRuntimeError, CoverageMergeError):
                    # Typed Earth-fixed runtime/propagation failures reach the
                    # dedicated 500 error handler as the exact envelope.
                    raise
                except Exception as e:
                    us.progress.error = str(e)
                    return jsonify({"ready": False, "error": str(e)})
                bounds = polygons_bucket[0]["bounds"] if polygons_bucket else {}
            elif not all_sats and rf.get("pointing_mode", "nadir") != "earth_fixed":
                # No visible satellites (nadir) - write N/A grid. Earth-fixed falls
                # through to build_coverage_grid for the v2 empty-satellite grid.
                us.progress.add_message("WARNING: No satellites visible above minimum elevation, writing N/A values")
                grid, bounds = build_na_grid(
                    center_lat,
                    center_lon,
                    step_km,
                    radius_km=span_km if not coverage_bbox else None,
                    bbox=coverage_bbox,
                    user_id=user_id,
                    requested_step_km=requested_step_km,
                )
            else:
                # Build coverage grid with per-point satellite selection
                coverage_result = build_coverage_grid(
                    center_lat,
                    center_lon,
                    step_km,
                    requested_step_km=requested_step_km,
                    satellites=all_sats,
                    radius_km=span_km if not coverage_bbox else None,
                    bbox=coverage_bbox,
                    min_el_deg=min_el_deg,
                    user_id=user_id,
                    **_snapshot_grid_kwargs,
                    coverage_time=(
                        normalize_simulation_time(sim_time.strftime("%Y-%m-%dT%H:%M:%SZ"))[0]
                        or sim_time.strftime("%Y-%m-%dT%H:%M:%SZ")
                    )
                    if rf.get("pointing_mode", "nadir") == "earth_fixed"
                    else None,
                    coverage_result_id=us.live_coverage_result_id
                    if rf.get("pointing_mode", "nadir") == "earth_fixed"
                    else None,
                    configured_satellite_manifest=us.live_configured_satellite_manifest
                    if rf.get("pointing_mode", "nadir") == "earth_fixed"
                    else None,
                    return_envelope=rf.get("pointing_mode", "nadir") == "earth_fixed",
                    pointing_mode=rf.get("pointing_mode", "nadir"),
                    targets=rf.get("targets", []),
                    assignment_rule=rf.get("assignment_rule", "highest_elevation"),
                    max_steer_deg=rf.get("max_steer_deg", 60.0),
                )
                grid, bounds, coverage_metadata = _coverage_result_parts(
                    coverage_result, rf.get("pointing_mode", "nadir")
                )

            us.progress.add_message(f"Grid complete: {len(grid)} points calculated")
            # Debug logging for grid size issue
            print(f"[DEBUG] Grid bounds: {bounds}")
            if grid:
                print(f"[DEBUG] First point: grid_lat={grid[0].get('grid_lat')}, grid_lon={grid[0].get('grid_lon')}")
                print(f"[DEBUG] Last point: grid_lat={grid[-1].get('grid_lat')}, grid_lon={grid[-1].get('grid_lon')}")

            # Write initial timestep to CSV (starts fresh file, polls will append)
            # Now using TLE-based propagation which provides velocity data for doppler
            # Use sim_time for CSV timestamp (matches propagation time for reproducibility)
            sim_time_iso = sim_time.strftime("%Y-%m-%dT%H:%M:%SZ")
            if rf.get("pointing_mode", "nadir") == "earth_fixed":
                sim_time_iso = normalize_simulation_time(sim_time_iso)[0] or sim_time_iso
            timesteps = [{"time_iso": sim_time_iso, "grid": grid, "bounds": bounds, **coverage_metadata}]
            # R7-05: the live session's first timestep merges before the CSV
            # and the viewer get it (a polygon one with its components).
            _require_coverage_series_merges(
                [{**timesteps[0], "polygons": polygons_bucket}] if polygons_bucket else timesteps, "live_poll"
            )
            csv_timesteps, csv_rows = _preset_csv_timesteps(
                timesteps,
                boundary,
                (preset_type, country, state, city),
                step_km=step_km,
                warn=us.progress.add_message,
            )
            out_dir = resolve_output_dir()
            write_coverage_grid_csv(
                csv_timesteps,
                BASE_DIR / "coverage_grid.csv",
                include_doppler=True,
                output_dir=out_dir,
                clutter=_run_clutter_envelope_from_tally(
                    clutter_mode,
                    clutter_percentile,
                    frequency_hz,
                    _get_coverage_run_clutter_tally(us.progress, coverage_run_id),
                ),
            )
            us.progress.add_message(f"Started coverage_grid.csv ({csv_rows:,} rows, continuous logging enabled)")
            _publish_prepared_exports_to_run(coverage_run_id, "coverage_grid.csv")
            if area_mode == "polygon":
                _mark_polygons_clean(us, polygon_regions)

        elif area_mode == "polygon":
            # Polygon-Based Coverage Prediction: compute each region independently
            # and merge into global timesteps carrying a per-polygon "polygons"
            # bucket (see _compute_polygon_coverage).
            us.progress.add_message(f"Computing temporal coverage grid ({len(polygon_regions)} polygon region(s))...")
            grid_kwargs = {
                "eirp_dbw": eirp_dbw,
                "rx_gain_dbi": rx_gain_dbi,
                "beamwidth_deg": beamwidth_deg,
                "frequency_hz": frequency_hz,
                "aperture_radius_m": aperture_radius_m,
                "antenna_model": antenna_model,
                "max_gain_dbi": max_gain_dbi,
                "ln_db": ln_db,
                "ellipticity_ratio": ellipticity_ratio,
                "atmospheric_mode": atmospheric_mode,
                "availability_percent": availability_percent,
                "aperture_radius_wl": aperture_radius_wl,
                "clutter_mode": clutter_mode,
                "clutter_percentile": clutter_percentile,
                "num_elements_x": num_elements_x,
                "num_elements_y": num_elements_y,
                "spacing_wl": spacing_wl,
                "element_exponent": element_exponent,
                "additional_losses_db": additional_losses_db,
                "polarization_loss_db": polarization_loss_db,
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
                "custom_antenna": rf.get("custom_antenna"),
                # Earth-fixed pointing (nadir runs carry the defaults).
                "pointing_mode": rf.get("pointing_mode", "nadir"),
                "targets": rf.get("targets", []),
                "assignment_rule": rf.get("assignment_rule", "highest_elevation"),
                "max_steer_deg": rf.get("max_steer_deg", 60.0),
                "coverage_result_id": (
                    str(uuid.uuid4()) if rf.get("pointing_mode", "nadir") == "earth_fixed" else None
                ),
                "configured_satellite_manifest": (
                    _configured_coverage_manifest(us, us.constellation_epoch)
                    if rf.get("pointing_mode", "nadir") == "earth_fixed"
                    else None
                ),
            }
            # V2-06: broadened from except ValueError — a per-polygon compute
            # failure isn't guaranteed to be a ValueError (e.g. the radio
            # engine's own RuntimeError), and the narrower catch let those
            # slip through as an unhandled 500 instead of this same clean
            # progress-error response. No partial CSV is at risk either way
            # (write_coverage_grid_csv() only runs after this call returns).
            # This run's timesteps start empty: a run's state is copied from the
            # user's earlier state, so a failure must never leave another run's
            # timesteps readable as this run's.
            us.precomputed_timesteps = []
            try:
                timesteps, aggregate_stats = _compute_polygon_coverage(
                    polygon_regions=polygon_regions,
                    start_time=us.constellation_epoch,
                    duration_h=duration_h,
                    step_s=step_s,
                    min_el_deg=min_el_deg,
                    grid_kwargs=grid_kwargs,
                    user_id=user_id,
                )
            except (RfParamParseError, RadioValidationError, EarthFixedRuntimeError, CoverageMergeError):
                # Typed Earth-fixed runtime/propagation failures reach the
                # dedicated 500 error handler as the exact envelope.
                raise
            except Exception as e:
                us.progress.error = str(e)
                return jsonify({"ready": False, "error": str(e)})

            if not timesteps:
                us.progress.error = "No visible satellites during specified time range"
                return jsonify({"ready": False, "error": us.progress.error})
            # R7-05: the assembled polygon series merges (per component, across
            # its timesteps) before the CSV, the viewer or a replay get it.
            _require_coverage_series_merges(timesteps, "ui_temporal")

            us.progress.add_message("Writing coverage data to CSV...")
            out_dir = resolve_output_dir()
            write_coverage_grid_csv(
                timesteps,
                BASE_DIR / "coverage_grid.csv",
                output_dir=out_dir,
                clutter=_run_clutter_envelope_from_tally(
                    clutter_mode,
                    clutter_percentile,
                    frequency_hz,
                    _get_coverage_run_clutter_tally(us.progress, coverage_run_id),
                ),
            )
            total_rows = sum(len(ts.get("grid", [])) for ts in timesteps)
            us.progress.add_message(f"Wrote {len(timesteps)} timesteps ({total_rows:,} rows) to coverage_grid.csv")
            _publish_prepared_exports_to_run(coverage_run_id, "coverage_grid.csv")
            _mark_polygons_clean(us, polygon_regions)

            first_ts = timesteps[0]
            total_points_first_ts = len(first_ts.get("grid", []))
            # Legacy flat grid/bounds fields must stay paired (same region) for any
            # code path that isn't polygon-aware — use the FIRST polygon's own
            # grid+bounds here, not the flattened all-polygons grid (which would
            # mismatch against a single-region bounds rectangle).
            polygons_bucket = first_ts.get("polygons", [])
            grid = polygons_bucket[0]["grid"] if polygons_bucket else []
            bounds = polygons_bucket[0]["bounds"] if polygons_bucket else {}
            # The polygon-run v2 envelope the viewer resolves every grid row's
            # assignment_index against (R7-02).
            coverage_metadata = {key: first_ts[key] for key in COVERAGE_TIMESTEP_ENVELOPE_KEYS if key in first_ts}

            us.progress.add_message("Preparing satellite positions...")
            all_sats = propagate_satellite_positions(
                us.constellation_epoch, user_id=user_id, pointing_mode=rf.get("pointing_mode", "nadir")
            )

            us.progress.add_message(
                f"Grid complete: {total_points_first_ts} points calculated across {len(polygon_regions)} polygon(s) (first timestep)"
            )

        else:
            # Synthetic mode: Pre-compute temporal coverage grid
            us.progress.add_message("Computing temporal coverage grid (synthetic mode)...")
            temporal_result_id = str(uuid.uuid4()) if rf.get("pointing_mode", "nadir") == "earth_fixed" else None
            temporal_manifest = (
                _configured_coverage_manifest(us, us.constellation_epoch) if temporal_result_id else None
            )

            # This run's timesteps start empty: a run's state is copied from the
            # user's earlier state, so a failure must never leave another run's
            # timesteps readable as this run's.
            us.precomputed_timesteps = []
            try:
                timesteps = compute_temporal_coverage_grid(
                    start_time=us.constellation_epoch,
                    duration_h=duration_h,
                    step_s=step_s,
                    center_lat=center_lat,
                    center_lon=center_lon,
                    radius_km=span_km if not coverage_bbox else None,
                    bbox=coverage_bbox,
                    step_km=step_km,
                    requested_step_km=requested_step_km,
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
                    clutter_mode=clutter_mode,
                    clutter_percentile=clutter_percentile,
                    num_elements_x=num_elements_x,
                    num_elements_y=num_elements_y,
                    spacing_wl=spacing_wl,
                    element_exponent=element_exponent,
                    additional_losses_db=additional_losses_db,
                    polarization_loss_db=polarization_loss_db,
                    system_noise_temp_k=system_noise_temp_k,
                    bandwidth_hz=bandwidth_hz,
                    digital_link=digital_link,
                    mcs_selection=mcs_selection,
                    modulation=modulation,
                    code_rate=code_rate,
                    shannon_attenuation_factor=shannon_attenuation_factor,
                    overhead_percent=overhead_percent,
                    compute_pfd=compute_pfd,
                    pfd_limit_band=pfd_limit_band,
                    pfd_ref_bw_hz=pfd_ref_bw_hz,
                    pfd_l0_dbw_m2=pfd_l0_dbw_m2,
                    pfd_l25_dbw_m2=pfd_l25_dbw_m2,
                    custom_antenna=rf.get("custom_antenna"),
                    user_id=user_id,
                    coverage_result_id=temporal_result_id,
                    configured_satellite_manifest=temporal_manifest,
                    pointing_mode=rf.get("pointing_mode", "nadir"),
                    targets=rf.get("targets", []),
                    assignment_rule=rf.get("assignment_rule", "highest_elevation"),
                    max_steer_deg=rf.get("max_steer_deg", 60.0),
                )
            except (RfParamParseError, RadioValidationError):
                raise
            except ValueError as e:
                us.progress.error = str(e)
                return jsonify({"ready": False, "error": str(e)})
            except Exception as exc:
                # The run fails, but the timesteps finished before the failure
                # stay readable through /timestep (REV4-05); none when it failed
                # at its first timestep.
                us.precomputed_timesteps = list(getattr(exc, "completed_timesteps", None) or [])
                raise

            if not timesteps:
                us.progress.error = "No visible satellites during specified time range"
                return jsonify({"ready": False, "error": us.progress.error})

            if temporal_result_id:
                us.coverage_aoi["coverage_result_id"] = temporal_result_id
                us.coverage_aoi["configured_satellite_manifest"] = temporal_manifest or []
            # R7-05: the assembled series merges before the CSV, the viewer or a
            # replay get it.
            _require_coverage_series_merges(timesteps, "ui_temporal")

            # Write full temporal CSV
            us.progress.add_message("Writing coverage data to CSV...")
            csv_timesteps, total_rows = _preset_csv_timesteps(
                timesteps,
                boundary,
                (preset_type, country, state, city),
                step_km=step_km,
                warn=us.progress.add_message,
            )
            out_dir = resolve_output_dir()
            write_coverage_grid_csv(
                csv_timesteps,
                BASE_DIR / "coverage_grid.csv",
                output_dir=out_dir,
                clutter=_run_clutter_envelope_from_tally(
                    clutter_mode,
                    clutter_percentile,
                    frequency_hz,
                    _get_coverage_run_clutter_tally(us.progress, coverage_run_id),
                ),
            )
            us.progress.add_message(f"Wrote {len(timesteps)} timesteps ({total_rows:,} rows) to coverage_grid.csv")
            _publish_prepared_exports_to_run(coverage_run_id, "coverage_grid.csv")

            # Use first timestep for visualization
            first_ts = timesteps[0]
            grid = first_ts.get("grid", [])
            bounds = first_ts.get("bounds", {})
            coverage_metadata = {
                key: first_ts[key]
                for key in (
                    "result_schema_version",
                    "coverage_config_hash",
                    "coverage_result_id",
                    "coverage_time",
                    "pointing_mode",
                    "satellite_order",
                    "assignment_table",
                )
                if key in first_ts
            }

            # Get all satellite positions from first timestep for display
            us.progress.add_message("Preparing satellite positions...")
            all_sats = propagate_satellite_positions(
                us.constellation_epoch, user_id=user_id, pointing_mode=rf.get("pointing_mode", "nadir")
            )

            us.progress.add_message(f"Grid complete: {len(grid)} points calculated (first timestep)")

        # Build payload (no best_sat_id since each grid point selects its own satellite)
        # Slim grid and AOI to remove fields only needed for CSV (already written above)
        payload = {
            "aoi": _slim_aoi(us.coverage_aoi),
            "points": all_sats,
            "grid": _slim_grid(grid),
            "bounds": bounds,
            "boundary": boundary,
            "altKm": alt_km,  # Satellite altitude for camera positioning
            "clutter": _run_clutter_envelope_from_tally(
                clutter_mode,
                clutter_percentile,
                frequency_hz,
                _get_coverage_run_clutter_tally(us.progress, coverage_run_id),
            ),
        }
        if coverage_metadata:
            payload.update(coverage_metadata)
            payload["time_iso"] = timesteps[0].get("time_iso") if timesteps else None

        if area_mode == "polygon" and polygons_bucket:
            payload["areaOfInterestMode"] = "polygon"
            payload["polygons"] = [
                {
                    "id": p["id"],
                    "name": p["name"],
                    "boundary": p["boundary"],
                    "grid": _slim_grid(p["grid"]),
                    "bounds": p["bounds"],
                    # V2-04: requested vs effective granularity.
                    "requested_granularity_km": p.get("requested_granularity_km"),
                    "effective_granularity_km": p.get("effective_granularity_km"),
                    # V2-05: per-component grid+bounds for the renderer.
                    "components": _slim_polygon_components(p.get("components")),
                }
                for p in polygons_bucket
            ]
            payload["boundary"] = polygons_bucket[0]["boundary"]
            payload["aggregate"] = aggregate_stats

        # For synthetic mode: store timesteps globally for lazy loading (NOT in payload - too large!)
        if const_mode == "synthetic" and timesteps and len(timesteps) > 1:
            us.precomputed_timesteps = timesteps  # Store for /timestep/<index> endpoint
            # Only send metadata to frontend (not the full timesteps array)
            payload["epoch_iso"] = us.constellation_epoch.isoformat() if us.constellation_epoch else None
            payload["step_s"] = step_s
            payload["num_timesteps"] = len(timesteps)

        # If in prepare mode, cache payload and return JSON
        if prepare_mode:
            _store_new_live_run(params, new_live_payload, us, "coverage", run_id=coverage_run_id)
            _store_prepared_run(
                us,
                us.progress.prepared_coverage_by_run,
                coverage_run_id,
                params,
                "coverage",
                {
                    "payload": payload,
                    "boundary": boundary,
                    "state": _capture_coverage_run_state(us),
                },
            )
            us.progress.coverage_clutter_tally_target = None
            us.progress.complete = True
            us.progress.add_message("Ready! Loading visualization...")
            response = {"ready": True}
            response["clutter"] = payload["clutter"]
            response["run_id"] = coverage_run_id
            return jsonify(response)

    # Get display names for overlay
    if area_mode == "polygon" and polygon_regions:
        country_name = f"{len(polygon_regions)} Polygon Region(s)"
        state_name = ""
    else:
        country_name = COUNTRY_DISPLAY_NAMES.get(country, "") if country else ""
        state_name = INDIA_STATES.get(state, {}).get("name", "") if state else ""
    country_name = _city_preset_label(city) if preset_type == "city" else COUNTRY_DISPLAY_NAMES.get(country, "")
    state_name = "" if preset_type == "city" else INDIA_STATES.get(state, {}).get("name", "")

    # Detect multibeam from payload (set by multibeam branch during prepare phase)
    is_multibeam = payload.get("multibeam", False) if payload else False
    cached_cinr_floor = payload.get("multibeam_config", {}).get("cinr_floor_db", -5) if payload else -5

    # Render using Jinja2 template
    return render_template(
        "coverage_viewer.html",
        cesium_base_url="/cesium/",
        cesium_token=_current_cesium_token(),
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
        attribution_context=_build_attribution_context(
            {
                "clutter_mode": clutter_mode,
                "tle_source": attribution_tle_source,
            },
            const_mode,
        ),
    )


@APP.route("/poll")
@login_required
@_run_compute_guard("coverage")
@_serialize_point_live_state
def poll():
    """Real-time coverage updates (AJAX) - uses accelerated simulation time for synthetic, real-time for live."""

    user_id = get_user_id()
    us = get_user_state(user_id)
    run_id, run = _restore_new_live_run_from_request(us, "coverage")
    prepared = us.progress.prepared_coverage_by_run.get(run_id) if run_id else None
    if run_id and prepared is not None:
        _restore_coverage_run_state(us, prepared.get("state"))
    elif run_id and run is None:
        return jsonify({"error": "Unknown or expired coverage run_id"}), 404
    _begin_coverage_run_clutter_tally(us.progress, run_id)
    if not us.coverage_aoi or not us.sim_start_time:
        return jsonify({"points": [], "grid": [], "bounds": {}})

    # Check live session status and auto-stop if duration exceeded
    elapsed_seconds = 0.0
    if us.live_session_start:
        elapsed_seconds = (_dt.datetime.now(_dt.timezone.utc) - us.live_session_start).total_seconds()
        if us.live_session_active and elapsed_seconds >= us.live_session_duration:
            us.live_session_active = False
            print(f"[Poll] Live session auto-stopped after {elapsed_seconds:.1f}s")
            # Transfer accumulated timesteps for replay on auto-expire
            num_ts = len(us.live_session_timesteps)
            if num_ts > 0:
                us.precomputed_timesteps = us.live_session_timesteps.copy()
                us.live_session_timesteps = []
                print(f"[Poll] Transferred {num_ts} timesteps for replay")

    try:
        lat = float(us.coverage_aoi.get("lat", 0))
        lon = float(us.coverage_aoi.get("lon", 0))
        side_length_km = us.coverage_aoi.get("side_length_km")
        if side_length_km is not None:
            side_length_km = float(side_length_km)
            span_km = side_length_km / 2
        else:
            span_km = None
        coverage_bbox = us.coverage_aoi.get("bbox")  # None or (min_lon, min_lat, max_lon, max_lat)
        step_km = float(us.coverage_aoi.get("step_km", 25))
        min_el_deg = float(us.coverage_aoi.get("min_el_deg", 10))
        time_multiplier = float(us.coverage_aoi.get("time_multiplier", 18.0))
        eirp_dbw = float(us.coverage_aoi.get("eirp_dbw", DEFAULT_EIRP_DBW))
        rx_gain_dbi = float(us.coverage_aoi.get("rx_gain_dbi", DEFAULT_RX_GAIN_DBI))
        beamwidth_deg = float(us.coverage_aoi.get("beamwidth_deg", 4.5))
        frequency_hz = float(us.coverage_aoi.get("frequency_hz", 12e9))
        antenna_model = us.coverage_aoi.get("antenna_model", "gaussian")
        pointing_mode = us.coverage_aoi.get("pointing_mode", "nadir")
        targets = us.coverage_aoi.get("targets", [])
        assignment_rule = us.coverage_aoi.get("assignment_rule", "highest_elevation")
        max_steer_deg = float(us.coverage_aoi.get("max_steer_deg", 60.0))
        coverage_result_id = us.live_coverage_result_id or us.coverage_aoi.get("coverage_result_id")
        configured_satellite_manifest = us.live_configured_satellite_manifest or us.coverage_aoi.get(
            "configured_satellite_manifest", []
        )
        aperture_radius_m = us.coverage_aoi.get("aperture_radius_m")
        if aperture_radius_m is not None:
            aperture_radius_m = float(aperture_radius_m)
        max_gain_dbi = float(us.coverage_aoi.get("max_gain_dbi", 30.0))
        ln_db = float(us.coverage_aoi.get("ln_db", -20.0))
        ellipticity_ratio = float(us.coverage_aoi.get("ellipticity_ratio", 1.0))
        const_mode = us.coverage_aoi.get("const_mode", "synthetic")
        area_of_interest_mode = us.coverage_aoi.get("area_of_interest_mode", "country_preset")
        _category_id = int(us.coverage_aoi.get("category_id", 52))  # noqa: F841
        # ITU-R P.618 atmospheric loss parameters
        atmospheric_mode = us.coverage_aoi.get("atmospheric_mode", "disable")
        availability_percent = float(us.coverage_aoi.get("availability_percent", 99.0))
        aperture_radius_wl = float(us.coverage_aoi.get("aperture_radius_wl", 10.0))
        clutter_mode = us.coverage_aoi.get("clutter_mode", CLUTTER_MODE_DISABLED)
        clutter_percentile = us.coverage_aoi.get("clutter_percentile")
        # Phased array parameters
        num_elements_x = int(us.coverage_aoi.get("num_elements_x", 8))
        num_elements_y = int(us.coverage_aoi.get("num_elements_y", 8))
        spacing_wl = float(us.coverage_aoi.get("spacing_wl", 0.5))
        element_exponent = float(us.coverage_aoi.get("element_exponent", 1.3))
        # Additional losses
        additional_losses_db = float(us.coverage_aoi.get("additional_losses_db", 2.0))
        polarization_loss_db = float(us.coverage_aoi.get("polarization_loss_db", 0.0))
        system_noise_temp_k = float(us.coverage_aoi.get("system_noise_temp_k", 290.0))
        bandwidth_hz = us.coverage_aoi.get("bandwidth_hz")
        if bandwidth_hz is not None:
            bandwidth_hz = float(bandwidth_hz)
        digital_link = bool(us.coverage_aoi.get("digital_link", False))
        mcs_selection = str(us.coverage_aoi.get("mcs_selection", "fixed"))
        modulation = us.coverage_aoi.get("modulation", "QPSK")
        code_rate = float(us.coverage_aoi.get("code_rate", 1.0))
        shannon_attenuation_factor = float(us.coverage_aoi.get("shannon_attenuation_factor", 0.6))
        overhead_percent = float(us.coverage_aoi.get("overhead_percent", 0.0))
        compute_pfd = bool(us.coverage_aoi.get("compute_pfd", True))
        pfd_limit_band = us.coverage_aoi.get("pfd_limit_band")
        pfd_ref_bw_hz = us.coverage_aoi.get("pfd_ref_bw_hz", 1.0e6)
        if pfd_ref_bw_hz is not None:
            pfd_ref_bw_hz = float(pfd_ref_bw_hz)
        pfd_l0_dbw_m2 = us.coverage_aoi.get("pfd_l0_dbw_m2")
        if pfd_l0_dbw_m2 is not None:
            pfd_l0_dbw_m2 = float(pfd_l0_dbw_m2)
        pfd_l25_dbw_m2 = us.coverage_aoi.get("pfd_l25_dbw_m2")
        if pfd_l25_dbw_m2 is not None:
            pfd_l25_dbw_m2 = float(pfd_l25_dbw_m2)

        # The preset boundary is only needed to filter the rows a recording live
        # session appends to coverage_grid.csv, so it is resolved there, from
        # the shape cache, rather than read from disk on every poll (P2-1).
        preset = None
        if area_of_interest_mode != "polygon":
            preset = (
                str(us.coverage_aoi.get("preset_type") or "country").lower(),
                us.coverage_aoi.get("country"),
                us.coverage_aoi.get("state"),
                us.coverage_aoi.get("city"),
            )
    except Exception as e:
        print(f"[Poll] Error parsing AOI: {e}")
        return jsonify({"points": [], "grid": [], "bounds": {}})

    wall_clock_now = _dt.datetime.now(_dt.timezone.utc)

    if const_mode == "live":
        # Live mode: propagate TLE-based satellites
        # For TLE reproducibility: use deterministic time when USING_SAVED_EPOCH is True
        if us.using_saved_epoch and us.constellation_epoch and us.sim_start_time:
            real_elapsed = (wall_clock_now - us.sim_start_time).total_seconds()
            sim_time = us.constellation_epoch + _dt.timedelta(seconds=real_elapsed)
            print(f"[Poll] Live mode (saved epoch) - Elapsed: {real_elapsed:.1f}s, Sim time: {sim_time.isoformat()}")
        else:
            sim_time = wall_clock_now
            print(f"[Poll] Live mode - Propagated to {sim_time.isoformat()}")
        all_sats = propagate_satellite_positions(sim_time, user_id=user_id, pointing_mode=pointing_mode)
    else:
        # Synthetic mode: calculate accelerated simulation time
        if not us.constellation_epoch:
            return jsonify({"points": [], "grid": [], "bounds": {}})

        real_elapsed = (wall_clock_now - us.sim_start_time).total_seconds()
        sim_elapsed = real_elapsed * time_multiplier
        sim_time = us.constellation_epoch + _dt.timedelta(seconds=sim_elapsed)

        print(
            f"[Poll] Synthetic mode - Real elapsed: {real_elapsed:.1f}s, Sim elapsed: {sim_elapsed:.1f}s ({sim_elapsed / 60:.1f} min)"
        )

        all_sats = propagate_satellite_positions(sim_time, user_id=user_id, pointing_mode=pointing_mode)

    if not all_sats:
        print(
            f"[Poll] WARNING: No satellites returned! CONSTELLATION_SATS has {len(us.constellation_sats)} entries, CONSTELLATION_EPOCH={us.constellation_epoch}"
        )

    sim_time_iso = sim_time.strftime("%Y-%m-%dT%H:%M:%SZ")
    if pointing_mode == "earth_fixed":
        sim_time_iso = normalize_simulation_time(sim_time_iso)[0] or sim_time_iso

    if pointing_mode == "earth_fixed" and const_mode == "live":
        if not us.live_configured_satellite_manifest:
            tle_rows = (us.session_tles or {}).get("satellites") if isinstance(us.session_tles, dict) else None
            if tle_rows:
                us.live_configured_satellite_manifest = build_tle_manifest(tle_rows)
        if not us.live_coverage_result_id or not us.live_configured_satellite_manifest:
            us.live_coverage_result_id = str(uuid.uuid4())

    # Debug: log satellite positions for GEO
    if const_mode == "geo":
        for sat in all_sats[:3]:  # Log first 3 satellites max
            print(
                f"[Poll] GEO Sat: name={sat.get('name')}, lat={sat.get('lat'):.2f}, lon={sat.get('lon'):.2f}, alt={sat.get('alt_km'):.0f}km"
            )

    polygons_bucket: list[dict] = []
    aggregate_stats: dict = {}
    # Polygon snapshots carry no per-run coverage metadata (same as the initial
    # Fixed/Live polygon payload); the non-polygon branch below overwrites this.
    coverage_metadata: dict = {}

    if area_of_interest_mode == "polygon":
        # Polygon-Based Coverage Prediction: rebuild the region list fresh on
        # every poll (cheap — file I/O + arithmetic, not RF computation, see
        # _build_polygon_regions) and compute one snapshot per region, mirroring
        # _compute_polygon_snapshot's use in Fixed/Live's initial payload.
        polygon_regions, region_error = _build_polygon_regions(us, user_id, emit_progress=False)
        if region_error:
            return jsonify({"points": [], "grid": [], "bounds": {}, "error": region_error})
        grid_kwargs = {
            "eirp_dbw": eirp_dbw,
            "rx_gain_dbi": rx_gain_dbi,
            "beamwidth_deg": beamwidth_deg,
            "frequency_hz": frequency_hz,
            "antenna_model": antenna_model,
            "aperture_radius_m": aperture_radius_m,
            "max_gain_dbi": max_gain_dbi,
            "ln_db": ln_db,
            "ellipticity_ratio": ellipticity_ratio,
            **_clutter_fields(clutter_mode, clutter_percentile),
            "atmospheric_mode": atmospheric_mode,
            "availability_percent": availability_percent,
            "aperture_radius_wl": aperture_radius_wl,
            "num_elements_x": num_elements_x,
            "num_elements_y": num_elements_y,
            "spacing_wl": spacing_wl,
            "element_exponent": element_exponent,
            "additional_losses_db": additional_losses_db,
            "polarization_loss_db": polarization_loss_db,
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
            "custom_antenna": us.coverage_aoi.get("custom_antenna"),
        }
        # V2-06: same clean-error pattern already used for region_error just
        # above — a poll() failure that instead raised uncaught here would
        # 500 the fetch, which the frontend's poll loop can't distinguish
        # from a transient network blip, so it would just keep retrying the
        # same broken request every tick rather than stopping (see the
        # existing "error" field handling in coverage-viewer.js, which stops
        # the session cleanly when it's present).
        try:
            # Forward the Earth-fixed pointing exactly as the non-polygon
            # build_coverage_grid() call below does; without it the snapshot
            # silently fell back to its pointing_mode="nadir" default.
            polygons_bucket, grid, aggregate_stats = _compute_polygon_snapshot(
                polygon_regions,
                all_sats,
                grid_kwargs,
                min_el_deg,
                user_id=user_id,
                pointing_mode=pointing_mode,
                targets=targets,
                assignment_rule=assignment_rule,
                max_steer_deg=max_steer_deg,
                coverage_time=sim_time_iso if pointing_mode == "earth_fixed" else None,
                coverage_result_id=coverage_result_id if pointing_mode == "earth_fixed" else None,
                configured_satellite_manifest=(
                    configured_satellite_manifest if pointing_mode == "earth_fixed" else None
                ),
                coverage_envelope=coverage_metadata,
            )
        except (RfParamParseError, RadioValidationError, EarthFixedRuntimeError, CoverageMergeError):
            # A typed Earth-fixed runtime/propagation failure must reach the
            # dedicated 500 error handler as the exact envelope, not be
            # downgraded to a 200 with an ad-hoc error string.
            raise
        except Exception as e:
            return jsonify({"points": [], "grid": [], "bounds": {}, "error": str(e)})
        bounds = polygons_bucket[0]["bounds"] if polygons_bucket else {}
    else:
        # Build coverage grid with per-point satellite selection
        coverage_result = build_coverage_grid(
            lat,
            lon,
            step_km,
            requested_step_km=_aoi_requested_step_km(us, step_km),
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
            clutter_mode=clutter_mode,
            clutter_percentile=clutter_percentile,
            atmospheric_mode=atmospheric_mode,
            availability_percent=availability_percent,
            aperture_radius_wl=aperture_radius_wl,
            num_elements_x=num_elements_x,
            num_elements_y=num_elements_y,
            spacing_wl=spacing_wl,
            element_exponent=element_exponent,
            additional_losses_db=additional_losses_db,
            polarization_loss_db=polarization_loss_db,
            system_noise_temp_k=system_noise_temp_k,
            bandwidth_hz=bandwidth_hz,
            digital_link=digital_link,
            mcs_selection=mcs_selection,
            modulation=modulation,
            code_rate=code_rate,
            shannon_attenuation_factor=shannon_attenuation_factor,
            overhead_percent=overhead_percent,
            compute_pfd=compute_pfd,
            pfd_limit_band=pfd_limit_band,
            pfd_ref_bw_hz=pfd_ref_bw_hz,
            pfd_l0_dbw_m2=pfd_l0_dbw_m2,
            pfd_l25_dbw_m2=pfd_l25_dbw_m2,
            custom_antenna=us.coverage_aoi.get("custom_antenna"),
            user_id=user_id,
            coverage_time=sim_time_iso if pointing_mode == "earth_fixed" else None,
            coverage_result_id=coverage_result_id if pointing_mode == "earth_fixed" else None,
            configured_satellite_manifest=(configured_satellite_manifest if pointing_mode == "earth_fixed" else None),
            return_envelope=pointing_mode == "earth_fixed",
            pointing_mode=pointing_mode,
            targets=targets,
            assignment_rule=assignment_rule,
            max_steer_deg=max_steer_deg,
            coverage_run_id=run_id,
        )
        grid, bounds, coverage_metadata = _coverage_result_parts(coverage_result, pointing_mode)

    # Append to CSV if live session is active (now includes doppler since we use TLE propagation)
    # Use sim_time for CSV timestamp (matches propagation time for reproducibility)
    write_error = None
    live_poll_committed = False
    if const_mode == "live" and us.live_session_active:
        # sim_time_iso is already normalised for Earth-Fixed runs (above); the
        # CSV timestep keeps the bounds and the Earth-Fixed coverage metadata.
        timestep = {"time_iso": sim_time_iso, "grid": grid, "bounds": bounds, **coverage_metadata}
        if preset is not None and _preset_key(*preset) is not None:
            try:

                def live_boundary_warning(message):
                    if not us.live_session_boundary_warning_sent:
                        us.progress.add_message(message)
                        us.live_session_boundary_warning_sent = True

                csv_timesteps, _rows = filter_preset_csv_timesteps(
                    [timestep],
                    _preset_boundary_shape(*preset),
                    label=_preset_label(*preset),
                    warn=live_boundary_warning,
                    fail_open=False,
                )
                timestep = csv_timesteps[0]
            except PresetBoundaryFilterError as e:
                us.live_session_active = False
                write_error = str(e)
                print(f"[Poll] Boundary filter failed, session stopped: {e}")
            except Exception:
                us.live_session_active = False
                write_error = f"Boundary filter could not be applied for {_preset_label(*preset)}; recording stopped."
                APP.logger.exception("Boundary filter failed during live recording for preset %s", preset)
                print(f"[Poll] {write_error}")
        # The CSV row is written once, after the timestep is committed below.

        # Accumulate timestep for replay (use /timestep field names for compatibility)
        # Note: 'satellites' matches /timestep/<idx> response format, 'points' is /poll format
        live_timestep = {
            "time_iso": sim_time_iso,
            "grid": grid,
            "bounds": _forward_live_bounds(bounds),
            "satellites": all_sats,  # Use 'satellites' to match /timestep format
            **coverage_metadata,
        }
        if area_of_interest_mode == "polygon" and polygons_bucket:
            # So a replayed live session still renders every region — /timestep/<idx>
            # deliberately omits "boundary" per bucket (see get_timestep()); the
            # frontend caches each region's boundary client-side from the initial
            # payload instead (polygonBoundariesById in coverage-viewer.js).
            live_timestep["polygons"] = [
                {
                    "id": p["id"],
                    "name": p["name"],
                    "grid": p["grid"],
                    "bounds": p["bounds"],
                    # V2-04: carried through so a later replay can still show
                    # what granularity actually produced this timestep's grid.
                    "requested_granularity_km": p.get("requested_granularity_km"),
                    "effective_granularity_km": p.get("effective_granularity_km"),
                    # V2-05: full-fidelity (not slimmed) — server-side storage.
                    "components": _slim_polygon_components(p.get("components"), slim=False),
                }
                for p in polygons_bucket
            ]
        # R7-05: the accumulated live series stays one mergeable series. A poll
        # whose timestep does not merge with it fails the run before anything
        # is appended, committed or written to the CSV.
        merge_errors = coverage_poll_merge_errors(us.live_session_timesteps, live_timestep)
        if merge_errors:
            raise CoverageMergeError(merge_errors)
        previous_timestep_count = len(us.live_session_timesteps)
        us.live_session_timesteps.append(live_timestep)
        try:
            params_payload = _run_params_payload(run)
            if params_payload[0] is not None:
                _update_new_live_run(run_id, params_payload[0], params_payload[1], us, "coverage")
                live_poll_committed = True
        except Exception:
            del us.live_session_timesteps[previous_timestep_count:]
            raise

        # One CSV append per poll, after the commit, and only when the preset
        # boundary filter succeeded: a failed filter stops the recording
        # without writing the unfiltered bounding-box rows (#101).
        if write_error is None:
            try:
                out_dir = resolve_run_output_dir(run_id)
                write_coverage_grid_csv(
                    [timestep],
                    BASE_DIR / "coverage_grid.csv",
                    append=True,
                    include_doppler=True,
                    output_dir=out_dir,
                    clutter=_run_clutter_envelope_from_tally(
                        us.coverage_aoi.get("clutter_mode", CLUTTER_MODE_DISABLED),
                        us.coverage_aoi.get("clutter_percentile"),
                        us.coverage_aoi.get("frequency_hz", 0.0),
                        _get_coverage_run_clutter_tally(us.progress, run_id),
                    ),
                )
            except (OSError, PermissionError) as e:
                # File locked (e.g., opened in Excel) - stop session
                us.live_session_active = False
                write_error = f"Cannot write to CSV (file may be open in another application): {e}"
                print(f"[Poll] Write error, session stopped: {e}")
            else:
                if area_of_interest_mode == "polygon":
                    _mark_polygons_clean(us, polygon_regions)

    params_payload = _run_params_payload(run)
    if params_payload[0] is not None and not live_poll_committed:
        _update_new_live_run(run_id, params_payload[0], params_payload[1], us, "coverage")

    response = {
        "points": all_sats,
        "grid": _slim_grid(grid),
        "bounds": bounds,
        "clutter": _run_clutter_envelope_from_tally(
            clutter_mode,
            clutter_percentile,
            frequency_hz,
            _get_coverage_run_clutter_tally(us.progress, run_id),
        ),
        "sim_time_iso": sim_time.isoformat(),
        "session_active": us.live_session_active if const_mode == "live" else None,
        "elapsed_seconds": elapsed_seconds if const_mode == "live" else None,
        "duration_seconds": us.live_session_duration if const_mode == "live" else None,
        "error": write_error,
        **coverage_metadata,
    }
    if area_of_interest_mode == "polygon" and polygons_bucket:
        response["polygons"] = [
            {
                "id": p["id"],
                "name": p["name"],
                "grid": _slim_grid(p["grid"]),
                "bounds": p["bounds"],
                "requested_granularity_km": p.get("requested_granularity_km"),
                "effective_granularity_km": p.get("effective_granularity_km"),
                "components": _slim_polygon_components(p.get("components")),
            }
            for p in polygons_bucket
        ]
        response["aggregate"] = aggregate_stats
    if run_id and prepared is not None:
        prepared["state"] = _capture_coverage_run_state(us)
    us.progress.coverage_clutter_tally_target = None
    return jsonify(response)


@APP.route("/timestep/<int:index>")
@login_required
@_serialize_point_live_state
def get_timestep(index: int):
    """Return a specific pre-computed timestep by index (for synthetic + coverage playback).

    Note: the ?compact=1 variant was deliberately not merged. It emitted only rx and
    cinr_db, silently dropping every PFD and click-panel field; it inverted the Rx alias
    precedence (rx before rssi, where the client prefers rssi); and it required every
    timestep to share timestep 0's geometry, which build_na_grid breaks when a timestep
    has no visible satellites.

    The successor design is a per-metric column endpoint -- one metric column for
    rendering plus a full record fetched on demand for clicks, keyed by a geometry token.
    See optimization-merge-plan.md section 9 (added by PR #47).
    """
    us = get_user_state()
    run_id = request.args.get("run_id")
    if run_id:
        us = _activate_execution_run(_bind_execution_run(us, run_id, "coverage"))
    run_id, run = _restore_new_live_run_from_request(us, "coverage")
    us = get_user_state()
    # Failure precedence applies only to MISSING or later work, not to output
    # already committed before the failure: a failed run must still serve an
    # index that was committed, and only fall through to the failure envelope
    # (which now carries the exact error_envelope in run_failure) for a missing
    # or out-of-range index.
    run_failed = bool(run and run.get("_lifecycle_state") == "failed")

    def _run_failed_timestep_response():
        return _earth_fixed_failed_response(run.get("run_failure") if run else None, run_id)

    want_timing = request.args.get("timing") == "1"
    t0 = time.perf_counter() if want_timing else None

    if not us.precomputed_timesteps:
        if run_failed:
            return _run_failed_timestep_response()
        return jsonify({"error": "No pre-computed timesteps available"}), 404

    if index < 0 or index >= len(us.precomputed_timesteps):
        if run_failed:
            return _run_failed_timestep_response()
        return jsonify({"error": f"Index {index} out of range (0-{len(us.precomputed_timesteps) - 1})"}), 400

    ts = us.precomputed_timesteps[index]
    if _is_v2_coverage_timestep(ts):
        # Every stored kind (temporal, stopped live session, loaded replay)
        # normalizes through the one stored-timestep adapter; a polygon
        # timestep is checked per component against its polygon-run table.
        assignment_errors = coverage_series_merge_errors([ts], "ui_temporal")
        if assignment_errors:
            return jsonify(earth_fixed_runtime_error_envelope(EarthFixedRuntimeError(assignment_errors[0]))), 500
    grid = _slim_grid(ts.get("grid", []))
    result = {
        "index": index,
        "time_iso": ts.get("time_iso"),
        "grid": grid,
        "bounds": ts.get("bounds", {}),
        "satellites": ts.get("satellites", []),
    }
    # Polygon-Based Coverage Prediction: also include the per-polygon bucket
    # (boundary omitted here — it's static and already sent once in the initial
    # payload, same treatment as the legacy single-boundary field).
    if ts.get("polygons"):
        result["polygons"] = [
            {
                "id": p["id"],
                "name": p["name"],
                "grid": _slim_grid(p.get("grid", [])),
                "bounds": p.get("bounds", {}),
                "requested_granularity_km": p.get("requested_granularity_km"),
                "effective_granularity_km": p.get("effective_granularity_km"),
                "components": _slim_polygon_components(p.get("components")),
            }
            for p in ts["polygons"]
        ]
    for key in (
        "result_schema_version",
        "coverage_config_hash",
        "coverage_result_id",
        "coverage_time",
        "pointing_mode",
        "assignment_table",
        "satellite_order",
    ):
        if key in ts:
            result[key] = ts[key]
    if want_timing:
        result["_server_time_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        result["_grid_points"] = len(grid)
    return fast_json_response(result)


@APP.route("/trajectories")
@login_required
def get_trajectories():
    """Return satellite trajectory data for all timesteps (lightweight - no grid data).

    Used by coverage-viewer.js for smooth Cesium interpolation.
    Returns position samples that Cesium's SampledPositionProperty can interpolate.
    """
    us = get_user_state()
    run_id = request.args.get("run_id")
    if run_id:
        _bind_execution_run(us, run_id, "coverage")
        us = get_user_state()
    source_timesteps = us.live_session_timesteps if us.live_session_active else us.precomputed_timesteps
    if not source_timesteps:
        return jsonify({"error": "No pre-computed timesteps available"}), 404

    def trajectory_error(code, message, status):
        return jsonify(earth_fixed_runtime_error_envelope(EarthFixedRuntimeError(code, detail=message))), status

    def sample_time(ts):
        value = ts.get("coverage_time")
        if value is None:
            value = ts.get("time_iso") or ts.get("timestamp")
        if value is None or value == "":
            return None, False
        instant, error = parse_simulation_time_instant(value)
        return instant, error is not None

    def _row_is_v2(ts: dict) -> bool:
        return ts.get("result_schema_version", 1) >= 2 or ts.get("coverage_time") is not None

    parsed_times = []
    any_v2 = False
    for ts in source_timesteps:
        instant, invalid = sample_time(ts)
        parsed_times.append((instant, invalid))
        if _row_is_v2(ts):
            any_v2 = True

    # Legacy vs v2 is a schema/provenance decision, INDEPENDENT of whether any
    # timestamp happened to parse. Deriving it from parse success let an all-v2
    # series whose timestamps are all missing OR all invalid fall through to
    # legacy index spacing instead of raising the typed 422.
    all_legacy = not any_v2
    step_s = float(source_timesteps[0].get("step_s", 60) or 60)
    name_counts = {}
    for ts in source_timesteps:
        timestep_names = {}
        for sat in ts.get("satellites", []):
            if not sat.get("canonical_sat_id") and not sat.get("id") and str(sat.get("name") or "").strip():
                name = str(sat.get("name")).strip()
                timestep_names[name] = timestep_names.get(name, 0) + 1
        for name, count in timestep_names.items():
            name_counts[name] = max(name_counts.get(name, 0), count)

    records = []
    dropped_legacy_samples = 0
    for idx, (ts, (instant, invalid_time)) in enumerate(zip(source_timesteps, parsed_times)):
        row_is_v2 = _row_is_v2(ts)
        if invalid_time:
            # A v2 row with an unparseable timestamp is a typed 422, regardless of
            # whether any OTHER row parsed (the old has_canonical_timestamp gate
            # let an all-invalid v2 series slip through to legacy index spacing).
            if row_is_v2:
                return trajectory_error(
                    "trajectory_sample_invalid", "A timestep has an invalid canonical timestamp.", 422
                )
            if not all_legacy:
                dropped_legacy_samples += len(ts.get("satellites", []))
                continue
        if not all_legacy and instant is None:
            if row_is_v2:
                return trajectory_error(
                    "trajectory_sample_invalid", "A v2 timestep is missing its canonical timestamp.", 422
                )
            dropped_legacy_samples += len(ts.get("satellites", []))
            continue

        for sat in ts.get("satellites", []):
            sat_id = str(sat.get("canonical_sat_id") or sat.get("id") or "").strip()
            name = str(sat.get("name") or "").strip()
            if not sat_id:
                if not all_legacy or not name or name_counts.get(name) != 1:
                    dropped_legacy_samples += 1
                    continue
                sat_id = name
            lat, lon, alt = sat.get("lat"), sat.get("lon"), sat.get("alt_km")
            if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in (lat, lon, alt)):
                return trajectory_error(
                    "trajectory_sample_invalid", "A trajectory sample contains a non-finite position.", 422
                )
            records.append((instant, idx, sat_id, name or sat_id, float(lat), float(lon), float(alt)))

    trajectories = {}
    if all_legacy:
        for _instant, idx, sat_id, name, lat, lon, alt in records:
            trajectory = trajectories.setdefault(sat_id, {"id": sat_id, "name": name, "positions": []})
            trajectory["positions"].append({"t": idx * step_s, "lat": lat, "lon": lon, "alt": alt})
        duration_s = max(0, len(source_timesteps) - 1) * step_s
        epoch_iso = _dt_to_z(us.constellation_epoch) if us.constellation_epoch else None
        return jsonify(
            {
                "trajectories": trajectories,
                "num_timesteps": len(source_timesteps),
                "step_s": step_s,
                "epoch_iso": epoch_iso,
                "duration_s": duration_s,
                "dropped_legacy_samples": dropped_legacy_samples,
            }
        )

    by_satellite = {}
    for instant, _idx, sat_id, name, lat, lon, alt in records:
        by_satellite.setdefault(sat_id, {}).setdefault(instant, (name, round(lat, 9), round(lon, 9), round(alt, 9)))
        existing = by_satellite[sat_id][instant]
        candidate = (name, round(lat, 9), round(lon, 9), round(alt, 9))
        if existing[1:] != candidate[1:]:
            return trajectory_error(
                "trajectory_time_collision", "Two trajectory samples conflict at the same instant.", 409
            )

    instants = sorted({instant for instant, *_ in records})
    epoch = instants[0] if instants else None
    for sat_id, samples in by_satellite.items():
        first_name = next(iter(samples.values()))[0]
        trajectory = {"id": sat_id, "name": first_name, "positions": []}
        for instant in sorted(samples):
            _, lat, lon, alt = samples[instant]
            trajectory["positions"].append({"t": (instant - epoch).total_seconds(), "lat": lat, "lon": lon, "alt": alt})
        trajectories[sat_id] = trajectory

    offsets = [(current - epoch).total_seconds() for current in instants] if epoch else []
    intervals = [round(offsets[i] - offsets[i - 1], 9) for i in range(1, len(offsets))]
    uniform_step = intervals[0] if intervals and all(interval == intervals[0] for interval in intervals) else None
    return jsonify(
        {
            "trajectories": trajectories,
            "num_timesteps": len(instants),
            "step_s": uniform_step,
            "epoch_iso": normalize_simulation_time(epoch)[0] if epoch else None,
            "duration_s": offsets[-1] if offsets else 0,
            "dropped_legacy_samples": dropped_legacy_samples,
        }
    )


@APP.route("/reset_timesteps", methods=["POST"])
@login_required
@_serialize_point_live_state
def reset_timesteps():
    """Reset pre-computed and live session timesteps (for testing purposes)."""
    us = get_user_state()
    us.live_point_analysis_timesteps = []
    us.precomputed_point_analysis_timesteps = []
    us.live_point_analysis_csv_rows = []
    us.live_point_analysis_projection_keys = set()
    us.point_handover_state = {}
    us.last_point_analysis_instant_ms = None
    us.last_point_analysis_semantic_hash = None
    us.precomputed_timesteps = []
    us.live_session_timesteps = []
    us.live_coverage_result_id = None
    us.live_configured_satellite_manifest = []
    us.live_footprint_timesteps = []
    us.precomputed_footprints = []
    us.footprint_replay_epoch = None
    us.cached_footprint_polling_interval = 5.0
    return jsonify({"status": "ok", "message": "Timesteps cleared"})


@APP.route("/stop_recording", methods=["POST"])
@login_required
@_serialize_point_live_state
def stop_recording():
    """Stop live coverage recording session."""
    us = get_user_state()
    run_id_arg = request.args.get("run_id")
    if run_id_arg:
        us = _activate_execution_run(_bind_execution_run(us, run_id_arg, "coverage"))
    run_id, run = _restore_new_live_run_from_request(us, "coverage")
    us = get_user_state()
    if run and run.get("_lifecycle_state") == "failed":
        return _earth_fixed_failed_response(run.get("run_failure"), run_id)

    elapsed_seconds = 0.0
    if us.live_session_start:
        elapsed_seconds = (_dt.datetime.now(_dt.timezone.utc) - us.live_session_start).total_seconds()

    was_active = us.live_session_active
    us.live_session_active = False

    num_timesteps = len(us.live_session_timesteps)

    # Persist the closed run record from the still-populated buffers BEFORE
    # clearing them; _new_live_run_record reads us.live_session_timesteps, so
    # closing after the clear below would write an empty timesteps=[] snapshot
    # that later _restore_new_live_run_from_request replay reads back as blank.
    params_payload = _run_params_payload(run)
    if params_payload[0] is not None:
        _close_new_live_run(run_id, params_payload[0], params_payload[1], us, "coverage")

    # Transfer accumulated timesteps to precomputed format for immediate replay
    if num_timesteps > 0:
        us.precomputed_timesteps = us.live_session_timesteps.copy()
        us.live_session_timesteps = []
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
@login_required
@_run_compute_guard("point")
@_serialize_point_live_state
def view_poll():
    """Real-time satellite position updates for point analysis (live mode).

    Returns current satellite positions propagated from TLEs stored in CONSTELLATION_SATS.
    Called periodically by JavaScript in live point analysis mode.
    Also logs data to CSV if session is active.

    For TLE reproducibility: when USING_SAVED_EPOCH is True, satellite positions are
    calculated using CONSTELLATION_EPOCH + elapsed_time instead of datetime.now().
    This ensures identical positions when replaying a saved project.
    """
    user_id = get_user_id()
    us = get_user_state(user_id)
    run_id, run = _restore_new_live_run_from_request(us, "point")
    if run_id and run is None and not _restore_point_live_session(us, run_id):
        return jsonify({"error": "Unknown or expired point-analysis run_id"}), 404

    if not us.constellation_sats:
        return jsonify({"satellites": [], "time_iso": "", "session_active": False})

    wall_clock_now = _dt.datetime.now(_dt.timezone.utc)

    # For TLE reproducibility: use deterministic time based on elapsed since session start
    if us.using_saved_epoch and us.constellation_epoch and us.point_analysis_session_start:
        elapsed = (wall_clock_now - us.point_analysis_session_start).total_seconds()
        sim_time = us.constellation_epoch + _dt.timedelta(seconds=elapsed)
    else:
        sim_time = wall_clock_now

    positions = propagate_satellite_positions(
        sim_time, user_id=user_id, pointing_mode=(us.point_analysis_rf_params or {}).get("pointing_mode", "nadir")
    )
    now = sim_time  # Use sim_time for timestamps in CSV and response

    # Check session status and auto-stop if duration exceeded
    # Use wall clock time for session duration (not sim_time)
    elapsed_seconds = 0.0
    write_error = None
    cn_metrics = {}
    satellite_rx = {}
    point_clutter_tally = _get_point_run_clutter_tally(us.progress, run_id)

    if us.point_analysis_session_start:
        elapsed_seconds = (wall_clock_now - us.point_analysis_session_start).total_seconds()
        if us.point_analysis_session_active and elapsed_seconds >= us.point_analysis_session_duration:
            us.point_analysis_session_active = False
            print(f"[ViewPoll] Session auto-stopped after {elapsed_seconds:.1f}s (duration limit)")
            # This poll writes no row, so the run ended at the previous poll.
            _close_live_point_run_window(us, run_id)

    # Out-of-order guard: derive this sample's millisecond instant and reject a
    # sample strictly older than the last accepted one (clock skew / replayed
    # poll) instead of persisting a backwards-in-time Point timestep.
    sample_instant_ms = None
    _point_active = us.point_analysis_session_active and us.point_analysis_ground and us.point_analysis_rf_params
    if _point_active:
        _si, _ = parse_simulation_time_instant(now.isoformat().replace("+00:00", "Z"))
        sample_instant_ms = int(_si.timestamp() * 1000) if _si is not None else None
    _last_ms = us.last_point_analysis_instant_ms
    _same_instant = sample_instant_ms is not None and _last_ms is not None and sample_instant_ms == _last_ms
    _older = sample_instant_ms is not None and _last_ms is not None and sample_instant_ms < _last_ms

    # Same-millisecond poll (plan §6.5 rule 3): an exact retry (identical semantic
    # content) is rendered but commits nothing; a DIFFERENT sample at the same
    # instant is a collision — return 409 and mutate no stored state.
    if _point_active and _same_instant:
        _hc = _point_handover_context_for_scope(
            us.point_handover_state, _point_handover_scope(run_id, us.point_analysis_rf_params)
        )
        retry_result = write_point_analysis_live_csv(
            satellites=positions,
            ground_lat=us.point_analysis_ground[0],
            ground_lon=us.point_analysis_ground[1],
            time_iso=now.isoformat().replace("+00:00", "Z"),
            out_path=(resolve_run_output_dir(run_id) / "point_analysis.csv")
            if resolve_run_output_dir(run_id) is not None
            else (BASE_DIR / "point_analysis.csv"),
            rf_params=us.point_analysis_rf_params,
            write=False,
            handover_context_by_sat_id=_hc,
        )
        # An exact retry is proven-identical content at the same millisecond,
        # decided per satellite against the records already accepted for this
        # instant (R6-08): the same four-part keys, each with the same semantic
        # content. Two empty samples are an idempotent retry; anything added,
        # missing or different is the point_time_collision below. This mutates
        # no stored state.
        _is_exact_retry = (
            _classify_point_same_instant(
                us, run_id, now.isoformat().replace("+00:00", "Z"), us.point_analysis_rf_params, retry_result or {}
            )
            == "retry"
        )
        if not _is_exact_retry:
            return jsonify(
                {
                    "error": "point_time_collision",
                    "errors": [validation_error_detail("point_time_collision")],
                }
            ), 409
        _overlay_persisted_transition_metadata(
            retry_result,
            us.point_handover_state,
            _point_handover_scope(run_id, us.point_analysis_rf_params),
            now.isoformat().replace("+00:00", "Z"),
        )
        if retry_result:
            cn_metrics = summarize_point_cn_metrics(retry_result.get("columns"), retry_result.get("rows"))
            satellite_rx = _extract_satellite_rx_map(retry_result.get("columns"), retry_result.get("rows"))

    # Log to CSV if session is active (newer sample or first sample only; an older
    # out-of-order sample is rendered read-only below and commits nothing).
    if _point_active and not _same_instant and not _older:
        try:
            time_iso = now.isoformat().replace("+00:00", "Z")
            key_time_iso = normalize_simulation_time(time_iso)[0] or time_iso
            out_dir = resolve_run_output_dir(run_id)
            out_path = (out_dir / "point_analysis.csv") if out_dir is not None else (BASE_DIR / "point_analysis.csv")
            previous_timestep_count = len(us.live_point_analysis_timesteps)
            previous_csv_count = len(us.live_point_analysis_csv_rows)
            previous_projection_keys = set(us.live_point_analysis_projection_keys)
            # Hand the prior accepted serving context back to the engine so the
            # live series is handover-aware (stay/switch/idle), not a sequence of
            # independent initial selections.
            handover_scope = _point_handover_scope(run_id, us.point_analysis_rf_params)
            handover_context = _point_handover_context_for_scope(us.point_handover_state, handover_scope)
            # The run's tally BEFORE this sample; the manifest adds the sample's
            # own counts on write (main's export-manifest semantics).
            manifest_tally = point_clutter_tally
            point_result = write_point_analysis_live_csv(
                satellites=positions,
                ground_lat=us.point_analysis_ground[0],
                ground_lon=us.point_analysis_ground[1],
                time_iso=time_iso,
                out_path=out_path,
                rf_params=us.point_analysis_rf_params,
                write=False,
                handover_context_by_sat_id=handover_context,
                clutter_tally=point_clutter_tally,
            )
            point_clutter_tally = _record_point_run_clutter_result(us.progress, run_id, point_result)
            us.live_point_analysis_timesteps.append(
                {
                    "time_iso": time_iso,
                    "points": positions,
                    "satellites": positions,
                }
            )
            if point_result:
                us.live_point_analysis_csv_rows.append(
                    {
                        "time_iso": time_iso,
                        "columns": point_result.get("columns", []),
                        "rows": point_result.get("rows", []),
                    }
                )
                cn_metrics = summarize_point_cn_metrics(point_result.get("columns"), point_result.get("rows"))
                satellite_rx = _extract_satellite_rx_map(point_result.get("columns"), point_result.get("rows"))

            params_payload = _run_params_payload(run)
            if params_payload[0] is not None:
                projection_rows = _point_projection_rows(
                    run_id, time_iso, us.point_analysis_rf_params, point_result or {}
                )
                # Install the NEW handover snapshot BEFORE building the SQLite
                # record, so the durable state is committed in the SAME generation
                # as its durable timestep/rows (previously the record captured the
                # PREVIOUS snapshot, leaving durable state one sample behind).
                # Roll it back if the commit does not win.
                _old_handover = us.point_handover_state
                _old_hash = us.last_point_analysis_semantic_hash
                _old_instant = us.last_point_analysis_instant_ms
                if point_result:
                    us.point_handover_state = _keyed_point_handover_state(
                        handover_scope, _point_handover_value_by_sat_id(point_result, time_iso)
                    )
                    us.last_point_analysis_semantic_hash = _point_semantic_content_hash(point_result)
                else:
                    # A falsy (empty/engine-error) result advances the instant too,
                    # so the semantic hash MUST move with it to None; leaving a
                    # stale non-None hash would make an identical empty same-ms
                    # retry compare None != stale -> a spurious 409 during an
                    # engine outage.
                    us.last_point_analysis_semantic_hash = None
                if sample_instant_ms is not None:
                    us.last_point_analysis_instant_ms = sample_instant_ms

                def _restore_prev_handover_state():
                    us.point_handover_state = _old_handover
                    us.last_point_analysis_semantic_hash = _old_hash
                    us.last_point_analysis_instant_ms = _old_instant

                try:
                    commit_status = _update_new_live_run(
                        run_id,
                        params_payload[0],
                        params_payload[1],
                        us,
                        "point",
                        point_projection_rows=projection_rows,
                    )
                except Exception:
                    del us.live_point_analysis_timesteps[previous_timestep_count:]
                    del us.live_point_analysis_csv_rows[previous_csv_count:]
                    us.live_point_analysis_projection_keys = previous_projection_keys
                    _restore_prev_handover_state()
                    raise
                if commit_status == "already_committed":
                    del us.live_point_analysis_timesteps[previous_timestep_count:]
                    del us.live_point_analysis_csv_rows[previous_csv_count:]
                    us.live_point_analysis_projection_keys = previous_projection_keys
                    _restore_prev_handover_state()
                    # Idempotent retry: an earlier attempt may have committed the
                    # durable rows without writing the CSV, so heal it here. The
                    # normal commit writes its own row below; the restore repair
                    # in _restore_new_live_run_from_request() runs once per run,
                    # and again after a CSV write failure.
                    _repair_point_csv_projection(
                        run_id,
                        us.live_point_analysis_csv_rows,
                        pointing_config_hash=_pointing_config_hash(us.point_analysis_rf_params),
                    )
                    # The repair may have written this sample's rows; register their
                    # keys so the normal write below skips them instead of appending
                    # a second copy.
                    us.live_point_analysis_projection_keys.update(row["key"] for row in projection_rows)
                # On "committed" the keys are NOT pre-registered: the writer below
                # adds each key as it writes the row. Pre-registering them made the
                # writer skip every row of a normal committed poll.
                if point_result:
                    _write_point_analysis_csv_rows(
                        point_result,
                        time_iso,
                        out_path,
                        us.point_analysis_rf_params,
                        append=True,
                        projection_keys=us.live_point_analysis_projection_keys,
                        projection_key_prefix=f"{run_id or 'unscoped'}:{key_time_iso}",
                        clutter_tally=manifest_tally,
                    )
            elif point_result:
                _write_point_analysis_csv_rows(
                    point_result,
                    time_iso,
                    out_path,
                    us.point_analysis_rf_params,
                    append=True,
                    projection_keys=us.live_point_analysis_projection_keys,
                    projection_key_prefix=f"{run_id or 'unscoped'}:{key_time_iso}",
                    clutter_tally=manifest_tally,
                )
        except (OSError, PermissionError) as e:
            # File locked (e.g., opened in Excel) - stop session
            us.point_analysis_session_active = False
            write_error = f"Cannot write to CSV (file may be open in another application): {e}"
            _close_live_point_run_window(us, run_id)
            # SQLite may already hold this sample: the next request for the run
            # re-runs the CSV repair instead of leaving the gap until a restart.
            _mark_point_csv_repair_needed(us, run_id)
            print(f"[ViewPoll] Write error, session stopped: {e}")
    elif _point_active and _older:
        # A backwards-in-time (out-of-order) sample is rendered READ-ONLY as
        # transition_type="initial" (plan §6.5 rule 4): compute WITHOUT handover
        # context so the engine yields initial selections (never a history-based
        # same_target/target_changed), persist nothing, and leave stored state
        # unchanged.
        older_result = write_point_analysis_live_csv(
            satellites=positions,
            ground_lat=us.point_analysis_ground[0],
            ground_lon=us.point_analysis_ground[1],
            time_iso=now.isoformat().replace("+00:00", "Z"),
            out_path=(resolve_run_output_dir(run_id) / "point_analysis.csv")
            if resolve_run_output_dir(run_id) is not None
            else (BASE_DIR / "point_analysis.csv"),
            rf_params=us.point_analysis_rf_params,
            write=False,
            handover_context_by_sat_id=None,
        )
        if older_result:
            # Force the read-only initial semantics on every rendered row.
            _cols = older_result.get("columns") or []
            _ti = _cols.index("transition_type") if "transition_type" in _cols else None
            _ci = _cols.index("assignment_changed") if "assignment_changed" in _cols else None
            for _row in older_result.get("rows") or []:
                if _ti is not None and _ti < len(_row):
                    _row[_ti] = "initial"
                if _ci is not None and _ci < len(_row):
                    _row[_ci] = False
            cn_metrics = summarize_point_cn_metrics(older_result.get("columns"), older_result.get("rows"))
            satellite_rx = _extract_satellite_rx_map(older_result.get("columns"), older_result.get("rows"))

    params_payload = _run_params_payload(run)
    if params_payload[0] is not None and not (
        us.point_analysis_session_active and us.point_analysis_ground and us.point_analysis_rf_params
    ):
        _update_new_live_run(run_id, params_payload[0], params_payload[1], us, "point")
    if run_id:
        _capture_point_live_session(us, run_id)

    return jsonify(
        {
            "satellites": positions,
            "time_iso": now.isoformat().replace("+00:00", "Z"),
            "session_active": us.point_analysis_session_active,
            "elapsed_seconds": elapsed_seconds,
            "duration_seconds": us.point_analysis_session_duration,
            "error": write_error,
            "cn_metrics": cn_metrics,
            "satellite_rx": satellite_rx,
            "clutter": _run_clutter_envelope_from_tally(
                us.point_analysis_rf_params.get("clutter_mode", CLUTTER_MODE_DISABLED)
                if us.point_analysis_rf_params
                else CLUTTER_MODE_DISABLED,
                us.point_analysis_rf_params.get("clutter_percentile") if us.point_analysis_rf_params else None,
                us.point_analysis_rf_params.get("freq_hz", 0.0) if us.point_analysis_rf_params else 0.0,
                point_clutter_tally,
            ),
        }
    )


@APP.route("/stop_point_analysis", methods=["POST"])
@login_required
@_serialize_point_live_state
def stop_point_analysis():
    """Stop live point analysis recording session."""
    us = get_user_state()
    run_id_arg = request.args.get("run_id")
    if run_id_arg:
        us = _activate_execution_run(_bind_execution_run(us, run_id_arg, "point"))
    run_id, run = _restore_new_live_run_from_request(us, "point")
    us = get_user_state()
    if run and run.get("_lifecycle_state") == "failed":
        return _earth_fixed_failed_response(run.get("run_failure"), run_id)
    if run_id and run is None and not _restore_point_live_session(us, run_id):
        return jsonify({"error": "Unknown or expired point-analysis run_id"}), 404

    elapsed_seconds = 0.0
    if us.point_analysis_session_start:
        elapsed_seconds = (_dt.datetime.now(_dt.timezone.utc) - us.point_analysis_session_start).total_seconds()

    was_active = us.point_analysis_session_active
    us.point_analysis_session_active = False
    if was_active:
        # Before the timesteps move to replay: the last one is the last poll.
        _close_live_point_run_window(us, run_id)

    num_timesteps = len(us.live_point_analysis_timesteps)

    # Persist the closed run from the still-populated buffers BEFORE clearing
    # them; _new_live_run_record reads us.live_point_analysis_timesteps/csv_rows,
    # so closing after the clear below would persist an empty point track.
    params_payload = _run_params_payload(run)
    if params_payload[0] is not None:
        _close_new_live_run(run_id, params_payload[0], params_payload[1], us, "point")

    if num_timesteps > 0:
        us.precomputed_point_analysis_timesteps = us.live_point_analysis_timesteps.copy()
        us.live_point_analysis_timesteps = []
        us.live_point_analysis_csv_rows = []
        us.live_point_analysis_projection_keys = set()
        us.point_handover_state = {}
        us.last_point_analysis_instant_ms = None
        print(f"[StopPointAnalysis] Transferred {num_timesteps} timesteps to point-analysis replay")
    elif us.precomputed_point_analysis_timesteps:
        num_timesteps = len(us.precomputed_point_analysis_timesteps)

    if was_active:
        print(f"[StopPointAnalysis] Session stopped manually after {elapsed_seconds:.1f}s")

    # The persisted run was already closed above (one CAS write); keep main's
    # in-memory per-run snapshot for replay.
    if run_id:
        _capture_point_live_session(us, run_id)

    return jsonify(
        {
            "stopped": True,
            "was_active": was_active,
            "elapsed_seconds": elapsed_seconds,
            "num_timesteps": num_timesteps,
            "replay_available": bool(us.precomputed_point_analysis_timesteps),
        }
    )


@APP.route("/clear_active_project", methods=["POST"])
@login_required
def clear_active_project():
    """Clear active project (called when user clicks New Project)."""
    us = get_user_state()
    us.active_project_name = None
    return jsonify({"success": True})


@APP.route("/store_project_tles", methods=["POST"])
@login_required
def store_project_tles():
    """
    Store TLEs from a loaded project for use in simulation.
    Called by frontend before running simulation with saved TLEs.

    Expects JSON with:
    - tles: Array of TLE objects
    - captured_at: ISO timestamp when TLEs were originally captured (for reproducibility)
    """
    us = get_user_state()

    try:
        data = request.get_json()
        if not data:
            return jsonify({"success": False, "error": "No JSON data provided"}), 400

        tles = data.get("tles", [])
        if not tles:
            return jsonify({"success": False, "error": "No TLEs provided"}), 400

        # Extract captured_at timestamp for reproducibility
        captured_at = data.get("captured_at")
        category_id = data.get("category_id")
        tle_source = data.get("tle_source")

        # Validate TLE structure
        valid_tles = []
        for tle in tles:
            if all(k in tle for k in ("norad_id", "satname", "line1", "line2")):
                valid_tles.append(tle)

        if not valid_tles:
            return jsonify({"success": False, "error": "No valid TLEs found"}), 400

        # Store TLEs with metadata
        us.saved_project_tles = {
            "satellites": valid_tles,
            "captured_at": captured_at,
            "category_id": category_id,
            "tle_source": tle_source,
        }
        print(
            f"[StoreProjectTLEs] Stored {len(valid_tles)} TLEs for category {category_id} (captured_at: {captured_at})"
        )

        return jsonify(
            {
                "success": True,
                "count": len(valid_tles),
                "captured_at": captured_at,
                "category_id": category_id,
                "tle_source": tle_source,
            }
        )

    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@APP.route("/get_session_tles")
@login_required
def get_session_tles():
    """
    Get TLEs from the most recent API fetch.
    Called by frontend after a successful live simulation start to capture
    TLEs for saving with the project.
    """
    us = get_user_state()
    run_id = str(request.args.get("run_id") or "")
    if run_id:
        # Strict binding first (ownership / analysis mode), then read the run's
        # own TLEs without restoring its point state into the user (main).
        execution = _bind_execution_run(us, run_id, request.args.get("analysis", "point"))
        run = _retrieve_live_run(run_id)
        if run is not None:
            session_tles = run.get("session_tles")
        elif execution is not None and not getattr(execution, "user_state_run", False) and execution.state:
            # A reserved run that has not been persisted yet keeps its TLEs in
            # its isolated run state.
            session_tles = execution.state.session_tles
        else:
            session_tles = None
    else:
        session_tles = us.session_tles
    if session_tles is None:
        return jsonify({"success": False, "error": "No session TLEs available"}), 404

    return jsonify(
        {
            "success": True,
            "captured_at": session_tles.get("captured_at"),
            "source": session_tles.get("source"),
            "tle_source": session_tles.get("source"),
            "category_id": session_tles.get("category_id"),
            "count": len(session_tles.get("satellites", [])),
            "satellites": session_tles.get("satellites", []),
        }
    )


@APP.route("/globe_progress")
@login_required
def globe_progress() -> str:
    """Return current progress messages for loading page."""
    us = get_user_state()
    run_id = request.args.get("run_id")
    if not run_id:
        raise RunBindingError("run id is required")
    execution = _bind_execution_run(us, run_id, "coverage")
    us = get_user_state()
    if execution and execution.lifecycle_state == "failed":
        return _earth_fixed_failed_response(execution.failure, execution.run_id)
    data = us.progress.to_dict()
    if run_id:
        status = _get_coverage_preparation_status(us, str(run_id))
        if status is not None:
            data["complete"] = bool(status["complete"])
            data["error"] = status["error"]
            data["run_id"] = status["run_id"]
        else:
            data["run_id"] = run_id
    data["retry"] = get_retry_status()
    return jsonify(data)


@APP.route("/globe_loading")
@login_required
def globe_loading():
    """Show loading page for coverage prediction with progress updates."""
    us = get_user_state()
    # Store params in query string for the actual globe request
    params = _slim_loading_query_params(request.args)
    # Restore the run's uploaded lists into its recorded inputs only; params
    # stays short because it builds target_url. Checked before a run is reserved.
    run_inputs = _with_stored_run_lists(params, get_user_id())
    if run_inputs is None:
        return _run_lists_unavailable_page("Coverage unavailable", "Coverage could not start")
    execution = _reserve_execution_run(us, "coverage")
    us = _activate_execution_run(execution)
    # Reset progress to prevent stale 'complete' from previous run
    us.progress.reset()
    us.engine_cancel_event.clear()

    execution.prepared_config = dict(run_inputs)
    _record_run_inputs(execution, run_inputs, us)
    # One run id for the run registry and the per-run preparation status.
    params["run_id"] = execution.run_id
    _register_coverage_preparation(us, params["run_id"])
    # URL-encode parameter values to prevent XSS attacks
    query_string = "&".join(f"{k}={url_quote(str(v), safe='')}" for k, v in params.items())

    return render_template(
        "loading.html",
        title="Loading Coverage...",
        heading="Preparing Coverage Prediction",
        target_url=f"/globe?{query_string}",
        progress_endpoint=f"/globe_progress?run_id={url_quote(params['run_id'], safe='')}",
        run_id=params["run_id"],
    )


@APP.route("/rf_log")
@login_required
def rf_log():
    """Open point analysis CSV. Check project folder first, fall back to BASE_DIR."""
    us = get_user_state()
    run_id = request.args.get("run_id")
    # Determine preferred output directory (active project or user's Current folder)
    out_dir = None
    try:
        out_dir = resolve_run_output_dir(run_id, create=False)
    except Exception:
        out_dir = None

    candidates = []
    # Highest priority: Current output folder
    if out_dir is not None:
        candidates.append(out_dir)

    try:
        current_dir = resolve_output_dir()
        if current_dir is not None and all(Path(current_dir) != Path(folder) for folder in candidates):
            candidates.append(current_dir)
    except Exception:
        pass

    # Then active project folder
    if us.active_project_name:
        try:
            active_dir = get_project_dir(us.active_project_name, user_id=get_user_id())

            # Avoid duplicate if same as out_dir
            if out_dir is None or Path(active_dir) != Path(out_dir):
                candidates.append(active_dir)

        except RuntimeError:
            pass

    # Finally BASE_DIR fallback
    candidates.append(BASE_DIR)

    filename = "point_analysis.csv"
    if request.args.get("download") == "manifest":
        filename = export_manifest_path(Path(filename)).name
    if run_id:
        if out_dir is not None and _current_user_id_or_none() is not None:
            # Serve the CSV and manifest only after rows SQLite holds are back in
            # the CSV and the manifest is healed, as the report routes do; never
            # serve them while that repair cannot finish. The file is served from
            # a copy taken under the same lock as the repair, so a poll that
            # appends or replaces the manifest meanwhile cannot change it mid-stream.
            repaired, snapshot_dir = _snapshot_run_exports(run_id, ("point_analysis.csv",))
            if not repaired:
                return (POINT_CSV_REPAIR_PENDING_MESSAGE, 503, {"Retry-After": "5"})
            return _send_run_snapshot_file(snapshot_dir, filename, ("Point analysis file not found for this run.", 404))
        if out_dir is not None and (Path(out_dir) / filename).exists():
            return send_from_directory(str(Path(out_dir)), filename, as_attachment=True)
        return ("Point analysis file not found for this run.", 404)

    for folder in candidates:
        path = Path(folder) / filename
        if path.exists():
            # send file as download from the folder
            return send_from_directory(str(Path(folder)), filename, as_attachment=True)

    return ("Point analysis file not found. Run a simulation first.", 404)


def _resolve_point_report_inputs(us: UserState):
    """Pick the point CSV a report page reads, plus where its config comes from.

    Returns ``(csv_path, sources, expected_run_id, error_response)``.

    A run-scoped request reads only that run's folder: its CSV, and config
    from the run folder or the run-window sidecar the server wrote there
    (KD-ORB-2) -- never another run's, and never the app-global
    LastRunConfig.json, whose stale epoch produced the -41900 % report. A
    logged-in user without a run id gets their Current folder or active
    project; the shared BASE_DIR copies are only for the no-user dev path.
    """
    from access_report import find_output_csv, report_config_sources

    run_id = request.args.get("run_id")
    out_dir = None
    try:
        out_dir = resolve_run_output_dir(run_id, create=False)
    except Exception:
        out_dir = None
    user_id = _current_user_id_or_none()

    candidates: list[Path] = []
    if out_dir is not None:
        candidates.append(out_dir)
    if run_id:
        candidates = candidates[:1]
        if not candidates:
            return None, None, None, ("Point analysis not found for this run.", 404)
        if user_id is not None:
            # The report reads a copy taken under the repair's lock: the CSV and
            # the run window it is read with come from one generation.
            repaired, snapshot_dir = _snapshot_run_exports(run_id, ("point_analysis.csv",), ("config.json",))
            if not repaired:
                return None, None, None, (POINT_CSV_REPAIR_PENDING_MESSAGE, 503, {"Retry-After": "5"})
            _remove_run_snapshot_after_request(snapshot_dir)
            candidates = [snapshot_dir]
    else:
        if us.active_project_name:
            try:
                active_dir = get_project_dir(us.active_project_name, user_id=get_user_id())

                if out_dir is None or Path(active_dir) != Path(out_dir):
                    candidates.append(active_dir)
            except RuntimeError:
                pass
        if user_id is None:
            candidates.append(BASE_DIR)

    csv_path = find_output_csv("point_analysis.csv", candidates)
    if csv_path is None:
        return None, None, None, ("Point analysis not found. Run a simulation first.", 404)

    if user_id is None:
        return csv_path, None, None, None  # legacy search, dev path only
    if run_id:
        return csv_path, report_config_sources(csv_path), run_id, None
    current_config = None
    try:
        current_config = get_project_dir(CURRENT_PROJECT_FOLDER, user_id) / "config.json"
    except RuntimeError:
        current_config = None
    return csv_path, report_config_sources(csv_path, current_config), None, None


@APP.route("/access_report")
@login_required
def access_report():
    """Access Report page — satellite visibility statistics from point_analysis.csv."""
    us = get_user_state()
    from access_report import build_report_context

    csv_path, sources, expected_run_id, error = _resolve_point_report_inputs(us)
    if error is not None:
        return error

    download = request.args.get("download")
    context = build_report_context(csv_path, BASE_DIR, sources=sources, expected_run_id=expected_run_id)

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


@APP.route("/time_series_plot")
@login_required
def time_series_plot():
    """Time Series Plot page from point_analysis.csv."""
    us = get_user_state()
    from time_series_plot import build_time_series_context

    csv_path, sources, expected_run_id, error = _resolve_point_report_inputs(us)
    if error is not None:
        return error

    context = build_time_series_context(csv_path, BASE_DIR, sources=sources, expected_run_id=expected_run_id)
    return render_template("time_series_plot.html", **context)


@APP.route("/coverage_log")
@login_required
def coverage_log():
    """Open coverage predictions CSV. Check project folder first, fall back to BASE_DIR."""
    us = get_user_state()
    run_id = request.args.get("run_id")
    # Use same candidate lookup as rf_log
    out_dir = None
    try:
        out_dir = resolve_run_output_dir(run_id, create=False)
    except Exception:
        out_dir = None

    candidates = []
    if out_dir is not None:
        candidates.append(out_dir)
    # A reloaded (replay) viewer has no run of its own, so without this the lookup
    # below would serve whatever coverage_grid.csv sits in the shared Current folder
    # (often a different, shorter run). It names the saved project it replays, and
    # that project's own complete CSV is the only file served for it.
    project = None if run_id else request.args.get("project")
    if project:
        if not sanitize_project_name(project):
            return ("Invalid project name", 400)
        project_dir = get_project_dir(project, user_id=get_user_id())
        if not project_dir.resolve().is_relative_to(PROJECTS_DIR.resolve()):
            return ("Invalid project path", 400)
        candidates = [project_dir]
    elif run_id:
        candidates = candidates[:1]
    else:
        if us.active_project_name:
            try:
                active_dir = get_project_dir(us.active_project_name, user_id=get_user_id())

                if out_dir is None or Path(active_dir) != Path(out_dir):
                    candidates.append(active_dir)
            except RuntimeError:
                pass

        candidates.append(BASE_DIR)

    filename = "coverage_grid.csv"
    if request.args.get("download") == "manifest":
        filename = export_manifest_path(Path(filename)).name
    for folder in candidates:
        path = Path(folder) / filename
        if path.exists():
            return send_from_directory(str(Path(folder)), filename, as_attachment=True)

    return ("Coverage predictions not available. Run coverage prediction first.", 404)


def _polygon_entry_public(entry: dict) -> dict:
    """Metadata-only view of a polygon entry (no geometry blob) for list/summary
    responses. Includes geojson_file (a filename, not the geometry itself) so the
    frontend can round-trip this exact shape straight into
    analysis.coverage.polygons[] on Save Project (see _do_save_project's polygon
    copy step, which reads poly["id"]/poly["geojson_file"] from that submitted
    config) without needing to know the backend's naming convention -- the
    live Current/ file is named after the polygon (sanitize_polygon_filename_
    stem), the archived project copy stays id-based ("{id}.geojson", see
    is_safe_polygon_filename_component's docstring for why).
    """
    return {
        "id": entry["id"],
        "name": entry["name"],
        "source": entry["source"],
        "geojson_file": entry.get("geojson_file"),
        "granularity_km": entry.get("granularity_km"),
        "granularity_auto_suggested": entry.get("granularity_auto_suggested", True),
        "area_km2": entry.get("area_km2"),
        # V3-02: the step_km actually used by the most recent run that built
        # this polygon's regions (_build_polygon_regions) — can differ from
        # granularity_km above after budget-coarsening/min-points-refinement.
        # None until at least one run has computed it this session.
        "effective_granularity_km": entry.get("effective_granularity_km"),
    }


def _find_polygon_entry(us, polygon_id: str) -> dict | None:
    return next((p for p in us.coverage_polygons if p["id"] == polygon_id), None)


def _existing_polygon_file_stems(us, exclude_id: str | None = None) -> list[str]:
    """Every OTHER live polygon's current filename stem, for deduping a new
    or renamed one's filename against (see dedupe_polygon_filename_stem)."""
    return [
        Path(p["geojson_file"]).stem for p in us.coverage_polygons if p["id"] != exclude_id and p.get("geojson_file")
    ]


def _polygon_geojson_key(us, polygon_id: str) -> str:
    """Return the current on-disk filename stem (no ".geojson") for a
    polygon id. The file is named after the polygon's (sanitized, deduped)
    NAME, not its id, and can change on rename -- callers must never assume
    id == filename. Looked up fresh from the session's own list every time
    rather than cached, since a rename can happen between calls. Falls back
    to the bare id if the entry can't be found (e.g. stale replay data
    referencing an id whose live entry no longer exists) -- load_polygon_
    geojson() already handles the resulting "file not found" as None/skip,
    same as before this lookup existed.
    """
    entry = _find_polygon_entry(us, polygon_id)
    if entry and entry.get("geojson_file"):
        return Path(entry["geojson_file"]).stem
    return polygon_id


def _live_polygon_session_active(us) -> bool:
    """True while a Live session is actively polling polygon-mode coverage.

    poll() (H8) rebuilds every saved polygon's regions from disk on every
    single tick for as long as this is true (_build_polygon_regions(),
    called from poll() via the "area_of_interest_mode" == "polygon" branch)
    — deleting a polygon's .geojson or overwriting it with new geometry out
    from under that loop is a real race (and, for delete, a silent one:
    _build_polygon_regions() just drops the now-missing region instead of
    erroring). granularity_km changes are ALSO gated by this (V2-03,
    2026-08-10) — _build_polygon_regions() feeds every polygon's step_km into
    one shared coarsen_polygons_to_budget() call, so editing one polygon's
    granularity mid-session can silently re-scale every OTHER polygon's step
    size on the very next tick too, not just this one's. Renaming is NOT
    gated: a polygon's id never changes on rename and every CSV row is keyed
    by polygon_id (not just polygon_name), so poll() picking up a new name
    fresh next tick is a real but minor display-label wrinkle, not a broken
    series — locking it would be needlessly restrictive.
    """
    return (
        bool(us.live_session_active)
        and bool(us.coverage_aoi)
        and us.coverage_aoi.get("area_of_interest_mode") == "polygon"
    )


def _load_existing_polygon_parts(
    us, user_id: str | None, exclude_id: str | None = None
) -> list[tuple[str, str, list[list[tuple[float, float]]]]]:
    """(id, name, part_rings) for every saved polygon except exclude_id (used
    when editing a polygon in place, so it isn't checked against its own
    prior geometry) — the candidate set find_overlapping_polygon()/
    find_all_overlapping_polygon_ids() check a new or edited polygon
    against. id is included alongside name (not just name) so H8's
    clipped_against tracking can record stable polygon ids rather than
    names, which can be renamed later."""
    result = []
    for entry in us.coverage_polygons:
        if entry["id"] == exclude_id:
            continue
        geojson = load_polygon_geojson(Path(entry["geojson_file"]).stem, user_id=user_id)
        if geojson is None:
            continue
        result.append((entry["id"], entry["name"], polygon_parts_lonlat(geojson)))
    return result


def _resolve_overlap_or_error(
    parts: list[list[list[tuple[float, float]]]],
    existing: list[tuple[str, str, list[list[list[tuple[float, float]]]]]],
    *,
    is_import: bool,
    candidate_name: str | None = None,
) -> tuple[list[list[list[tuple[float, float]]]] | None, str | None, list[str], tuple | None]:
    """Check a candidate polygon's parts against every other saved polygon.
    Returns (final_parts, warning, clipped_against_ids, error_response) —
    exactly one of (final_parts, error_response) is non-None.

    No overlap: passes the candidate through unchanged (final_parts=parts,
    warning=None, clipped_against_ids=[]). On overlap, clips the candidate to
    its non-overlapping remainder rather than rejecting outright —
    "first-saved wins" (C1/H4): whichever polygon already existed keeps its
    full shape, and this candidate keeps only the area nothing else already
    covers. Only a fully-consumed or now-too-small-to-be-useful remainder is
    still a hard error.

    clipped_against_ids (H8, warn-only reclaim-on-delete) records the id of
    EVERY existing polygon this candidate actually overlapped/lost area to —
    not just the one named in the warning message — so the caller can save
    it on the entry and later warn if any of those polygons gets deleted.
    """
    named_existing = [(name, p) for _, name, p in existing]
    overlap_name = find_overlapping_polygon(parts, named_existing)
    if overlap_name is None:
        return parts, None, [], None

    noun = "imported polygon" if is_import else "polygon"
    id_existing = [(poly_id, p) for poly_id, _, p in existing]
    clipped_against_ids = find_all_overlapping_polygon_ids(parts, id_existing)
    clipped = clip_against_existing(parts, [p for _, p in named_existing])
    if clipped is None:
        return (
            None,
            None,
            [],
            (
                jsonify(
                    {
                        "errors": [
                            f"This {noun} is entirely contained within the already-saved polygon "
                            f"'{overlap_name}'. There is no non-overlapping area left to save."
                        ]
                    }
                ),
                400,
            ),
        )

    if MIN_POLYGON_AREA_KM2 is not None and area_km2_multipart(clipped) < MIN_POLYGON_AREA_KM2:
        return (
            None,
            None,
            [],
            (
                jsonify(
                    {
                        "errors": [
                            f"After excluding the area already covered by '{overlap_name}', the remaining "
                            f"{noun} is too small for coverage analysis. Please draw a larger polygon."
                        ]
                    }
                ),
                400,
            ),
        )

    errors = validate_multipart_polygon(clipped, is_import=is_import)
    if errors:
        return None, None, [], (jsonify({"errors": errors}), 400)

    # veeresh (2026-09-18): reworded to name both polygons and spell out the
    # double-counting rationale, matching the improved wording requested for
    # the client-facing save/import/edit warning.
    subject = f"'{candidate_name}'" if candidate_name else f"This {noun}"
    subject_lower = f"'{candidate_name}'" if candidate_name else f"this {noun}"
    warning = (
        f"{subject} overlaps '{overlap_name}'. To avoid double-counting, the shared area is "
        f"assigned to '{overlap_name}', while {subject_lower} contains only its non-overlapping area."
    )
    return clipped, warning, clipped_against_ids, None


@APP.route("/polygon/validate", methods=["POST"])
@login_required
def polygon_validate():
    """Validate a vertex ring for the Draw/Edit-on-Globe panel or a single
    imported feature. Body: {"coords": [[lon, lat], ...], "is_import": bool}.
    Returns {"valid": bool, "errors": [str, ...]}."""
    body = request.get_json(silent=True) or {}
    try:
        coords = [(float(c[0]), float(c[1])) for c in body.get("coords", [])]
    except (TypeError, ValueError, IndexError):
        return jsonify({"valid": False, "errors": ["One or more vertices contain invalid geographic coordinates."]})

    errors = validate_polygon_geometry(coords, is_import=bool(body.get("is_import", False)))
    return jsonify({"valid": not errors, "errors": errors})


@APP.route("/polygon/save", methods=["POST"])
@login_required
def polygon_save():
    """Persist a drawn polygon: validate, write its GeoJSON to the user's Current
    folder as "<sanitized name>.geojson" (see sanitize_polygon_filename_stem /
    get_polygon_geojson_path), and add a metadata-only entry to the session's
    polygon list. Body: {"name": str, "coords": [[lon,lat],...]}."""
    try:
        user_id = get_user_id()
    except RuntimeError:
        return jsonify({"error": "Unauthenticated"}), 401

    us = get_user_state(user_id)
    body = request.get_json(silent=True) or {}

    name = str(body.get("name", "")).strip()
    name_errors = validate_polygon_name(name)
    if name_errors:
        return jsonify({"errors": name_errors}), 400
    name = dedupe_polygon_name(name, [p["name"] for p in us.coverage_polygons])

    try:
        coords = [(float(c[0]), float(c[1])) for c in body.get("coords", [])]
    except (TypeError, ValueError, IndexError):
        return jsonify({"errors": ["One or more vertices contain invalid geographic coordinates."]}), 400

    errors = validate_polygon_geometry(coords, is_import=False)
    if errors:
        return jsonify({"errors": errors}), 400

    # Soft, non-blocking cap (2026-08-09 decision): 50 is a usability guideline
    # for the polygon list UI, not a hard simulation limit (that's the
    # MAX_GRID_POINTS sampling budget, enforced separately via
    # coarsen_polygons_to_budget) — warn and still allow, don't reject.
    warnings: list[str] = []
    if len(us.coverage_polygons) >= MAX_POLYGON_LIST_SIZE:
        warnings.append(
            f"This simulation now has more than the recommended maximum of "
            f"{MAX_POLYGON_LIST_SIZE} polygons. The polygon list and per-run outputs may "
            f"become harder to manage."
        )

    parts, overlap_warning, clipped_against, error_response = _resolve_overlap_or_error(
        [[coords]], _load_existing_polygon_parts(us, user_id), is_import=False, candidate_name=name
    )
    if error_response is not None:
        return error_response
    if overlap_warning:
        warnings.append(overlap_warning)

    poly_id = str(uuid.uuid4())
    file_stem = dedupe_polygon_filename_stem(sanitize_polygon_filename_stem(name), _existing_polygon_file_stems(us))
    geojson = {
        "type": "Feature",
        "properties": {"name": name},
        "geometry": _geometry_from_parts(parts),
    }
    save_polygon_geojson(file_stem, geojson, user_id=user_id)

    area = area_km2_multipart(parts)
    entry = {
        "id": poly_id,
        "name": name,
        "source": "draw",
        "geojson_file": f"{file_stem}.geojson",
        "granularity_km": suggest_grid_granularity_km(area),
        "granularity_auto_suggested": True,
        "area_km2": area,
        "results_stale": True,
        # H8 (warn-only reclaim-on-delete): every existing polygon this one
        # was clipped against — see _resolve_overlap_or_error()'s docstring.
        "clipped_against": clipped_against,
    }
    us.coverage_polygons.append(entry)

    response = {"id": poly_id, "geojson": geojson, "polygon": _polygon_entry_public(entry)}
    if warnings:
        response["warnings"] = warnings
    return jsonify(response)


@APP.route("/polygon/import", methods=["POST"])
@login_required
def polygon_import():
    """Import polygon(s) from an uploaded GeoJSON file (multipart, field name "file").
    Phase 1 supports GeoJSON only (.geojson/.json) — KML/KMZ are a later phase.

    Whole-file-becomes-one-entry (Veeresh, 2026-08-26 — supersedes the
    2026-08-09 review decision that a FeatureCollection's features each became
    their own separately-named entry): every feature in the uploaded file is
    now merged into a single MultiPolygon and saved as ONE polygon-list entry,
    the same way a country preset is one region regardless of how many
    islands/exclaves it has. This was prompted by a real-world country
    boundary file (e.g. Japan, with its own tiny islands/rocks split out as
    separate features) failing to import at all: the old per-feature semantics
    rejected the ENTIRE import if even one individual feature's own area was
    below MIN_POLYGON_AREA_KM2, even though the country as a whole obviously
    isn't "too small". Merging first means the area check (and every other
    validation check) runs once against the combined whole, and it also
    means _build_polygon_regions() only ever needs a single whole-bbox
    component for this entry (see its docstring), instead of one pass per
    feature. The tradeoff (explicitly accepted): a multi-district file like
    data/boundaries/india/goa.geojson's 2 features now imports as ONE "Goa"
    region instead of 2 individually-renameable ones — split it into separate
    files first if per-part management is needed.
    """
    try:
        user_id = get_user_id()
    except RuntimeError:
        return jsonify({"error": "Unauthenticated"}), 401

    us = get_user_state(user_id)

    # Reject an oversized upload before Werkzeug buffers the multipart body
    # into request.files — request.content_length is the whole request's
    # Content-Length header, a reliable early signal (unlike a FileStorage
    # part's own content_length, which browsers don't always set).
    if request.content_length and request.content_length > MAX_UPLOAD_BYTES:
        return jsonify(
            {
                "errors": [
                    f"The uploaded file is too large. The maximum supported size is "
                    f"{MAX_UPLOAD_BYTES // (1024 * 1024)} MB."
                ]
            }
        ), 400

    upload = request.files.get("file")
    if upload is None or not upload.filename:
        # CODE-09: this endpoint only ever accepts GeoJSON (.geojson/.json) —
        # KML/KMZ get their own distinct rejection below, not accepted here —
        # so pointing users at "GeoJSON, KML, or KMZ" was misleading.
        return jsonify({"errors": ["Unsupported file format. Please import a valid GeoJSON file."]}), 400

    filename = upload.filename.lower()
    if not (filename.endswith(".geojson") or filename.endswith(".json")):
        if filename.endswith(".kml") or filename.endswith(".kmz"):
            return jsonify({"errors": ["KML/KMZ import is not yet supported. Please import a GeoJSON file."]}), 400
        return jsonify({"errors": ["Unsupported file format. Please import a valid GeoJSON file."]}), 400

    try:
        parsed = parse_geojson_upload(upload.read())
    except PolygonImportError as exc:
        return jsonify({"errors": [str(exc)]}), 400
    except (TypeError, ValueError, IndexError):
        # CODE-06: malformed coordinate/ring structure (e.g. a ring entry
        # that isn't a [lon, lat] pair) can reach _count_geometry_rings_and_
        # vertices()/ring-counting inside parse_geojson_upload before any
        # PolygonImportError-wrapped check — treat it the same as any other
        # unparseable file rather than letting it 500.
        return jsonify({"errors": ["Unsupported file format."]}), 400

    if not parsed:
        return jsonify({"errors": ["No valid polygon geometry found in the selected file."]}), 400

    warnings: list[str] = []

    # Every feature's parts are validated and overlap-resolved individually
    # (below), then merged into one combined ring-group list for the single
    # final entry this route now saves (see its docstring). A ring-group's
    # index 0 is its outer boundary, index 1+ are its interior rings (holes).
    #
    # Each feature is still checked/clipped against base_existing PLUS every
    # feature already processed earlier in this same batch (sibling_candidates
    # below) — two overlapping sibling features in one file must clip against
    # each other (earlier-in-file wins, same "first wins" precedence used
    # everywhere else — see _resolve_overlap_or_error) even though they'll end
    # up merged into the same final entry, otherwise both would keep their
    # full, mutually-overlapping shapes in the merged result.
    #
    # Per-feature validation runs with check_area=False: an individual
    # feature (e.g. one tiny islet in a real-world country boundary file) can
    # be well under MIN_POLYGON_AREA_KM2 on its own without the merged whole
    # being anywhere near "too small" — see validate_multipart_polygon's
    # docstring. The area check runs once, directly, on the final merged
    # shape instead, below.
    base_existing = _load_existing_polygon_parts(us, user_id)
    base_existing_ids = {poly_id for poly_id, _, _ in base_existing}
    sibling_candidates: list[tuple[str, str, list[list[list[tuple[float, float]]]]]] = []
    any_self_intersection_repaired = False
    total_self_intersection_discarded_km2 = 0.0
    all_parts: list[list[list[tuple[float, float]]]] = []
    combined_clipped_against: set[str] = set()
    first_name: str | None = None
    for idx, item in enumerate(parsed):
        feature = item["geojson"]
        try:
            parts = polygon_parts_lonlat(feature)
        except (TypeError, ValueError, IndexError):
            # CR-04: a non-numeric or wrong-arity coordinate (e.g. a 1-element
            # or string coordinate pair) raises out of the float(c[0])/float(c[1])
            # conversion — /polygon/save and /polygon/validate already catch
            # this for their own coordinate parsing; the import path needs the
            # same clean 400 instead of an uncaught 500.
            return jsonify(
                {"errors": ["One or more vertices in the imported file contain invalid geographic coordinates."]}
            ), 400

        # Repair minor self-intersections BEFORE winding-order correction and
        # validation — real boundary data (shapefile-to-GeoJSON conversions)
        # occasionally has a single near-zero-area "spike" self-intersection
        # from coordinate-precision snapping during digitization, not a
        # genuinely malformed shape. Auto-repairing this (rather than hard-
        # rejecting) matches the existing winding-order-correction precedent
        # below. A ring's winding direction is meaningless while it's still
        # self-intersecting, so this must run first.
        repaired_parts, was_repaired, discarded_km2 = (
            repair_self_intersections_multipart(parts) if parts else (parts, False, 0.0)
        )
        if was_repaired:
            any_self_intersection_repaired = True
            total_self_intersection_discarded_km2 += discarded_km2
        parts = repaired_parts

        # Winding order is corrected silently (Veeresh, 2026-08-26) — not
        # surfaced as a warning, since it's a purely internal coordinate-order
        # fix with nothing about the shape itself worth a user's attention.
        corrected_parts, _was_corrected = fix_winding_order_multipart(parts) if parts else (parts, False)
        parts = corrected_parts

        errors = validate_multipart_polygon(parts, is_import=True, check_area=False)
        if errors:
            return jsonify({"errors": errors}), 400

        parts, overlap_warning, clipped_ids, error_response = _resolve_overlap_or_error(
            parts, base_existing + sibling_candidates, is_import=True, candidate_name=item.get("name")
        )
        if error_response is not None:
            return error_response
        if overlap_warning:
            warnings.append(overlap_warning)
        # Only clips against a genuinely separate, already-saved polygon are
        # worth H8's reclaim-on-delete tracking — a clip against another
        # sibling in this same batch isn't a clip against a separate entry
        # anymore, since every sibling ends up merged into this one entry.
        combined_clipped_against.update(cid for cid in clipped_ids if cid in base_existing_ids)

        sibling_candidates.append((f"__import_sibling_{idx}__", item["name"], parts))
        all_parts.extend(parts)
        if first_name is None:
            first_name = item["name"]

    if any_self_intersection_repaired:
        # CODE-05: quantify what was actually discarded rather than a
        # generic "repaired automatically" — the common shapefile-precision
        # "spike" case discards a negligible sliver (shows as ~0.00 km^2,
        # itself a useful confirmation that nothing real was lost), but a
        # genuinely multi-lobed self-intersecting ring (corrupt data, a
        # figure-8) silently loses a real second lobe the exact same way,
        # and this is the only signal that would ever surface that.
        warnings.append(
            "Self-intersecting edges were detected in the imported polygon and repaired automatically "
            f"(discarded {total_self_intersection_discarded_km2:.2f} km² of geometry — review the "
            "imported shape if this seems larger than expected)."
        )

    if MIN_POLYGON_AREA_KM2 is not None and area_km2_multipart(all_parts) < MIN_POLYGON_AREA_KM2:
        return jsonify(
            {"errors": ["The selected polygon is too small for coverage analysis. Please draw a larger polygon."]}
        ), 400

    # A single feature (or a bare Polygon/MultiPolygon) keeps its own name,
    # same as before. Multiple features merging into one entry fall back to
    # the uploaded filename instead — no single feature's own name represents
    # the combined whole (e.g. a per-prefecture name would be misleading for
    # a whole-country shape).
    raw_name = first_name if len(parsed) == 1 else Path(upload.filename).stem
    name = sanitize_imported_polygon_name(raw_name)
    name = dedupe_polygon_name(name, [p["name"] for p in us.coverage_polygons])
    file_stem = dedupe_polygon_filename_stem(sanitize_polygon_filename_stem(name), _existing_polygon_file_stems(us))

    poly_id = str(uuid.uuid4())
    feature = {"type": "Feature", "properties": {"name": name}, "geometry": _geometry_from_parts(all_parts)}
    validated: list[tuple[str, str, str, dict, list[list[list[tuple[float, float]]]], list[str]]] = [
        (poly_id, name, file_stem, feature, all_parts, sorted(combined_clipped_against))
    ]

    # CR-11: gate the SAVE phase behind an explicit confirmation once every
    # candidate has already passed full validation (repair/winding-order/
    # overlap-clip) — this is the real, final count an import would add, not
    # an upper bound validation might still shrink. Previously this cap
    # (2026-08-09 decision: 50 is a usability guideline, not a hard limit)
    # was only ever a post-hoc warning shown AFTER the import had already
    # committed — nothing stopped a large FeatureCollection from silently
    # blowing past it. Nothing is written to disk on this response; the
    # client re-submits the identical file with confirm=1 to actually commit.
    projected_total = len(us.coverage_polygons) + len(validated)
    confirm_large_import = request.form.get("confirm") in ("1", "true", "True")
    if projected_total > MAX_POLYGON_LIST_SIZE and not confirm_large_import:
        return jsonify(
            {
                "needs_confirmation": True,
                "import_count": len(validated),
                "current_total": len(us.coverage_polygons),
                "projected_total": projected_total,
                "max_recommended": MAX_POLYGON_LIST_SIZE,
                "warnings": warnings,
            }
        )

    # CR-03: the validate-then-save two-phase design (see the block comment
    # above) only protects against a VALIDATION failure — every feature in
    # `validated` has already passed. A WRITE failure partway through (disk
    # full, permissions, OSError from save_polygon_geojson) previously left
    # files 1..k-1 committed to disk with no matching us.coverage_polygons
    # entries yet, orphaned. Track what's been written so a mid-batch failure
    # can be rolled back (delete the orphaned files, append nothing, return a
    # clean error) rather than leaving a silent partial import — the client
    # saw a 500 either way, but /polygon/list must not show a partial batch.
    saved_entries = []
    new_entries = []
    written_stems: list[str] = []
    try:
        for poly_id, name, file_stem, feature, parts, clipped_against in validated:
            feature = dict(feature)
            feature.setdefault("properties", {})
            feature["properties"] = {**feature["properties"], "name": name}
            # N8: recorded BEFORE the write, not after — save_polygon_geojson()
            # opens the file in "w" mode (truncate/create) before writing its
            # content, so a failure partway through json.dump() (e.g. disk
            # full) still leaves a partially-written file on disk. Appending
            # only on a successful return meant the rollback loop below never
            # saw this specific stem, so its partial file was never cleaned up
            # — every OTHER already-written file got rolled back, but the one
            # that actually failed was the one left orphaned. delete_polygon_
            # geojson() is a silent no-op if nothing was ever created, so
            # recording it unconditionally here is always safe.
            written_stems.append(file_stem)
            save_polygon_geojson(file_stem, feature, user_id=user_id)

            area = area_km2_multipart(parts)
            entry = {
                "id": poly_id,
                "name": name,
                "source": "import",
                "geojson_file": f"{file_stem}.geojson",
                "granularity_km": suggest_grid_granularity_km(area),
                "granularity_auto_suggested": True,
                "area_km2": area,
                "results_stale": True,
                # H8 (warn-only reclaim-on-delete): every already-saved
                # polygon this import's merged shape overlapped/lost area to.
                "clipped_against": clipped_against,
            }
            new_entries.append(entry)
            saved_entries.append({"polygon": _polygon_entry_public(entry), "geojson": feature})
    except OSError:
        logging.exception("Polygon import write phase failed partway through; rolling back")
        for written_stem in written_stems:
            delete_polygon_geojson(written_stem, user_id=user_id)
        return jsonify({"errors": ["Failed to save the imported polygon(s). Please try again."]}), 500

    us.coverage_polygons.extend(new_entries)
    return jsonify({"polygons": saved_entries, "warnings": warnings})


@APP.route("/polygon/cesium_config")
@login_required
def polygon_cesium_config():
    """Fresh Cesium base URL/token for the draw panel, resolved at request time.

    form.html renders its own data-cesium-token once, at initial page load —
    that copy goes stale if the effective token changes later (e.g. a Settings
    save) without a full page reload, since the draw panel never re-navigates.
    The post-simulation globe routes don't have this problem because they're
    freshly rendered on every navigation; this route gives the draw panel the
    same request-time freshness by re-fetching just before Cesium is loaded.
    """
    return jsonify({"cesiumBaseUrl": "/cesium/", "cesiumToken": _current_cesium_token()})


@APP.route("/polygon/list")
@login_required
def polygon_list():
    """List the current session's polygons (metadata only, no geometry)."""
    us = get_user_state()
    return jsonify({"polygons": [_polygon_entry_public(p) for p in us.coverage_polygons]})


@APP.route("/polygon/<polygon_id>", methods=["GET", "PUT", "DELETE"])
@login_required
def polygon_detail(polygon_id):
    """GET: fetch a polygon's full GeoJSON (e.g. to load it into edit mode or
    render an import preview). PUT: rename / update granularity_km / replace the
    vertex geometry (re-validates and overwrites the .geojson file in place, same
    id). DELETE: remove the polygon and its GeoJSON file."""
    try:
        user_id = get_user_id()
    except RuntimeError:
        return jsonify({"error": "Unauthenticated"}), 401

    us = get_user_state(user_id)
    entry = _find_polygon_entry(us, polygon_id)
    if entry is None:
        return jsonify({"error": "Polygon not found"}), 404

    if request.method == "GET":
        geojson = load_polygon_geojson(Path(entry["geojson_file"]).stem, user_id=user_id)
        if geojson is None:
            return jsonify({"error": "Polygon geometry file missing"}), 404
        return jsonify({"polygon": _polygon_entry_public(entry), "geojson": geojson})

    if request.method == "DELETE":
        if _live_polygon_session_active(us):
            return jsonify(
                {
                    "error": "Cannot delete polygons while a Live session is actively polling them. Stop the Live session first."
                }
            ), 409
        # H8, warn-only reclaim-on-delete: clipping is destructive — only the
        # clipped remainder of an overlapping polygon is ever saved, so
        # deleting the polygon it was clipped against does NOT automatically
        # restore that trimmed area (that would need dual raw/effective
        # geometry storage plus recompute-on-delete, a materially bigger
        # feature — see the doc's open-items list). Warn instead, so the loss
        # isn't silent; the user can re-draw/re-import the affected
        # polygon(s) manually to reclaim the area if they want it back.
        reclaim_affected = [
            p["name"]
            for p in us.coverage_polygons
            if p["id"] != polygon_id and polygon_id in p.get("clipped_against", [])
        ]
        file_stem = Path(entry["geojson_file"]).stem
        us.coverage_polygons = [p for p in us.coverage_polygons if p["id"] != polygon_id]
        delete_polygon_geojson(file_stem, user_id=user_id)
        response = {"deleted": True}
        if reclaim_affected:
            response["warnings"] = [
                "Deleting this polygon does not restore area to "
                + ", ".join(f"'{n}'" for n in reclaim_affected)
                + " — they were previously trimmed to avoid overlapping it. Re-draw or re-import "
                "them if you want that area back."
            ]
        return jsonify(response)

    # PUT: rename, update granularity_km, and/or replace the vertex geometry
    # (Load-for-edit mode in the Draw/Edit-on-Globe panel — same polygon id,
    # the .geojson file on disk is re-validated and overwritten in place).
    body = request.get_json(silent=True) or {}
    warnings: list[str] = []
    geojson: dict | None = None

    if "coords" in body:
        if entry["source"] == "import":
            return jsonify(
                {"errors": ["Imported polygons cannot have their geometry edited. Delete and re-import instead."]}
            ), 400
        if _live_polygon_session_active(us):
            return jsonify(
                {
                    "errors": [
                        "Cannot edit polygon geometry while a Live session is actively polling them. Stop the Live session first."
                    ]
                }
            ), 409
        try:
            coords = [(float(c[0]), float(c[1])) for c in body["coords"]]
        except (TypeError, ValueError, IndexError):
            return jsonify({"errors": ["One or more vertices contain invalid geographic coordinates."]}), 400

        errors = validate_polygon_geometry(coords, is_import=False)
        if errors:
            return jsonify({"errors": errors}), 400

        parts, overlap_warning, clipped_against, error_response = _resolve_overlap_or_error(
            [[coords]],
            _load_existing_polygon_parts(us, user_id, exclude_id=polygon_id),
            is_import=False,
            candidate_name=entry["name"],
        )
        if error_response is not None:
            return error_response
        if overlap_warning:
            warnings.append(overlap_warning)

        geojson = {
            "type": "Feature",
            "properties": {"name": entry["name"]},
            "geometry": _geometry_from_parts(parts),
        }
        save_polygon_geojson(Path(entry["geojson_file"]).stem, geojson, user_id=user_id)
        entry["area_km2"] = area_km2_multipart(parts)
        entry["results_stale"] = True
        # H8 (warn-only reclaim-on-delete): fully replaced, not merged — an
        # edit re-checks overlap against the CURRENT full set of other
        # polygons, so the prior clipped_against list (based on the old
        # shape) is no longer accurate either way.
        entry["clipped_against"] = clipped_against
        if entry.get("granularity_auto_suggested", True):
            entry["granularity_km"] = suggest_grid_granularity_km(entry["area_km2"])

    if "name" in body:
        # CR-07/V3-03: renaming used to be considered harmless mid-Live
        # (CSV rows are keyed by polygon_id, not name) — but A1's CSV
        # contract puts polygon_name on every row too, so a rename between
        # poll ticks writes two different names against one id within a
        # single Live series, which splits one region into two for any
        # name-grouping consumer. Same 409 treatment as geometry/granularity.
        if _live_polygon_session_active(us):
            return jsonify(
                {
                    "errors": [
                        "Cannot rename a polygon while a Live session is actively polling them. Stop the Live session first."
                    ]
                }
            ), 409
        new_name = str(body["name"]).strip()
        name_errors = validate_polygon_name(new_name)
        if name_errors:
            return jsonify({"errors": name_errors}), 400
        other_names = [p["name"] for p in us.coverage_polygons if p["id"] != polygon_id]
        entry["name"] = dedupe_polygon_name(new_name, other_names)
        # CODE-01 / GAP-V4-03: keep the saved .geojson's properties.name in
        # sync with the entry — otherwise a renamed polygon's exported/
        # re-loaded geometry (GET .../geojson, project export, a later
        # import round-trip) still carries the old name, disagreeing with
        # the list/CSV. The entry (which drives the UI/CSV) is the canonical
        # source and is already updated above regardless of what happens
        # below — this is a genuine best-effort, not a silent one: a missing/
        # unreadable file or a write failure (disk full, permissions, file
        # locked by another program) is caught and reported back as a
        # warning instead of either silently leaving the file's name stale
        # with no indication, or crashing the whole request with an
        # unhandled 500 after the rename already took effect in memory.
        #
        # veeresh (2026-09-30): the file on disk is now named after the
        # polygon's own name, so a rename also renames the file -- computed
        # fresh via sanitize_polygon_filename_stem() (a total function, never
        # trusts the old geojson_file string, always re-derives from the
        # validated new name) and deduped case-insensitively against every
        # OTHER live polygon's current filename. The new file is written
        # BEFORE the old one is deleted, so a write failure partway through
        # (disk full, etc.) leaves the old file intact instead of losing data.
        old_file_stem = Path(entry["geojson_file"]).stem
        new_file_stem = dedupe_polygon_filename_stem(
            sanitize_polygon_filename_stem(entry["name"]),
            _existing_polygon_file_stems(us, exclude_id=polygon_id),
        )
        try:
            renamed_geojson = load_polygon_geojson(old_file_stem, user_id=user_id)
            if renamed_geojson is None:
                raise OSError("geometry file missing or unreadable")
            renamed_geojson.setdefault("properties", {})
            renamed_geojson["properties"] = {**renamed_geojson["properties"], "name": entry["name"]}
            save_polygon_geojson(new_file_stem, renamed_geojson, user_id=user_id)
            if new_file_stem != old_file_stem:
                delete_polygon_geojson(old_file_stem, user_id=user_id)
            entry["geojson_file"] = f"{new_file_stem}.geojson"
        except OSError:
            warnings.append(
                f"Polygon renamed to '{entry['name']}', but its saved geometry file could not be updated "
                "to match — an exported or re-imported copy of this polygon may still show the old name."
            )
    if "granularity_km" in body:
        if _live_polygon_session_active(us):
            # V2-03: unlike rename, this is NOT harmless mid-Live-session —
            # poll() rebuilds every polygon's regions from disk on every tick
            # via _build_polygon_regions(), which recomputes the *combined*
            # coarsen_polygons_to_budget() scale across every polygon in the
            # session together. A granularity edit to one polygon can
            # therefore silently re-scale every OTHER polygon's step size on
            # the very next tick too, not just this one's.
            return jsonify(
                {
                    "error": "Cannot change polygon grid granularity while a Live session is actively polling them. Stop the Live session first."
                }
            ), 409
        try:
            step = float(body["granularity_km"])
        except (TypeError, ValueError):
            return jsonify({"error": "granularity_km must be a number."}), 400
        step = max(MIN_GRANULARITY_KM, min(MAX_GRANULARITY_KM, step))
        # H9/V2-02: a granularity change alters the next run's sample
        # coordinates/point count exactly like a geometry edit does, so it
        # must mark results stale too — this branch used to be silent here,
        # the one concrete gap H9's original fix missed.
        entry["results_stale"] = True
        entry["granularity_km"] = step
        entry["granularity_auto_suggested"] = False

    response = {"polygon": _polygon_entry_public(entry)}
    if geojson is not None:
        response["geojson"] = geojson
    if warnings:
        response["warnings"] = warnings
    return jsonify(response)


@APP.route("/polygon/suggest_grid/<polygon_id>")
@login_required
def polygon_suggest_grid(polygon_id):
    """Return the spec's area-based suggested grid granularity for a saved polygon."""
    us = get_user_state()
    entry = _find_polygon_entry(us, polygon_id)
    if entry is None:
        return jsonify({"error": "Polygon not found"}), 404
    return jsonify({"suggested_granularity_km": suggest_grid_granularity_km(entry.get("area_km2", 0.0))})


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
@login_required
def antenna_pattern():
    """Render antenna pattern visualization."""
    params = _slim_loading_query_params(request.args)
    params = _resolve_custom_antenna_viewer_params(params)
    hydrate_params = dict(params)
    hydrate_params["antenna_model"] = hydrate_params.get("model", hydrate_params.get("antenna_model"))
    params = _hydrate_current_custom_antenna_params(hydrate_params)
    return _render_antenna_pattern(params)


# =============================================================================
# Project Save/Load Routes
# =============================================================================


@APP.route("/list_projects")
@login_required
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
        # veeresh (2026-09-30): a polygon .geojson's actual on-disk name in an
        # archived project folder stays id-based (unchanged, see
        # _project_polygon_geojson_display_names's docstring) -- display_name
        # is what the Project Manager UI shows/downloads it as instead,
        # without touching the real filename used for the request.
        display_names = _project_polygon_geojson_display_names(folder)
        try:
            for entry in folder.iterdir():
                if not entry.is_file():
                    continue
                if entry.name in PROJECT_DOWNLOAD_BLACKLIST:
                    continue
                items.append({"filename": entry.name, "display_name": display_names.get(entry.name, entry.name)})
        except OSError:
            return []
        # Keep a stable, sorted order for UI
        items.sort(key=lambda x: x.get("filename", ""))
        return items

    # Scan for project folders containing config.json within the user's project root
    for config_file in project_root.glob("*/config.json"):
        project_dir = config_file.parent
        if project_dir.name.lower() in RESERVED_PROJECT_NAMES:
            continue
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
@login_required
def store_last_run_config():
    """Persist the latest run configuration for later comparison."""
    data = request.get_json()
    if not isinstance(data, dict):
        return jsonify({"error": "Invalid configuration payload"}), 400

    snapshot = _extract_config_snapshot(data) or {}
    try:
        _complete_browser_saved_rf(snapshot)
        _validate_project_rf_on_write(snapshot)
    except (ClutterConfigError, RfConfigError) as exc:
        return jsonify(_rf_error_payload(exc)), 422

    payload = {
        "saved_at": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "config": snapshot,
    }

    # Never persist LastRunConfig in Current (CSV working folder). Keep a single
    # diagnostic copy under the app base dir for access-report / e2e tooling.
    _remove_stale_last_run_config_from_current()
    target_path = _last_run_config_path()
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with open(target_path, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, indent=2)
        return jsonify({"success": True})
    except OSError as exc:
        logging.warning("Failed to write LastRunConfig.json to %s: %s", target_path, exc)
        return _filesystem_error("Could not complete the operation", exc, 200)


SAVE_RUN_UNAVAILABLE_MESSAGE = (
    "The results of the run you last opened are no longer available (the run has expired "
    "or is not one of yours), so they cannot be saved with this project."
)
SAVE_NO_RUN_MESSAGE = "No run is linked to this save, so only the project configuration was saved."
SAVE_RUN_UNREADABLE_MESSAGE = "The run's saved record could not be read right now. Try again."
SAVE_RUN_EXPIRED_WARNING = "Warning: this run's replay is no longer in memory, so only its output files were saved."
SAVE_OVERWRITE_RESULTS_REMOVED_WARNING = (
    "Warning: this save has no run results, so the existing project's saved results were removed."
)
SAVE_RUN_TLES_UNAVAILABLE_WARNING = (
    "Warning: this run's TLEs are no longer available, so the project was saved without them."
)

# The project settings each run was started with (R6-01). The page that starts
# a run posts its settings under the run_token it puts in the viewer's URL; the
# run reserved from that URL is linked to the token, so a save of the run writes
# the run's own settings and never the form or TLEs the page holds at save
# time. Bounded per user (as the page keeps its last RUN_CONFIGS_KEPT); a
# persisted run also keeps them in its record.
_RUN_SETTINGS_KEPT_PER_USER = 20
_RUN_TOKENS_KEPT_PER_USER = 50
_RUN_SETTINGS_LOCK = threading.Lock()
_RUN_SETTINGS_BY_TOKEN: dict[str, OrderedDict[str, dict]] = {}
_RUN_TOKEN_BY_RUN: dict[str, OrderedDict[str, str]] = {}
_RUN_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _keep_bounded(stores: dict, user_id: str, key: str, value, limit: int) -> None:
    store = stores.setdefault(str(user_id), OrderedDict())
    store[key] = value
    store.move_to_end(key)
    while len(store) > limit:
        store.popitem(last=False)


def _remember_run_settings(user_id: str, run_token: str, settings: dict) -> None:
    with _RUN_SETTINGS_LOCK:
        _keep_bounded(
            _RUN_SETTINGS_BY_TOKEN, user_id, str(run_token), copy.deepcopy(settings), _RUN_SETTINGS_KEPT_PER_USER
        )


def _link_run_token(user_id: str, run_id: str, run_token) -> None:
    if not isinstance(run_token, str) or not _RUN_TOKEN_RE.fullmatch(run_token):
        return
    with _RUN_SETTINGS_LOCK:
        _keep_bounded(_RUN_TOKEN_BY_RUN, user_id, str(run_id), run_token, _RUN_TOKENS_KEPT_PER_USER)


def _record_run_settings_for_run(user_id: str, run_id: str, settings: dict) -> None:
    """Keep settings for a run id directly: a persisted run's recorded settings
    after a restart, so records rebuilt from the restored run keep them."""
    token = f"run-{run_id}"[:64]
    _remember_run_settings(user_id, token, settings)
    _link_run_token(user_id, run_id, token)


def _run_settings_for(user_id: str | None, run_id: str | None) -> dict | None:
    if not user_id or not run_id:
        return None
    with _RUN_SETTINGS_LOCK:
        token = _RUN_TOKEN_BY_RUN.get(str(user_id), {}).get(str(run_id))
        settings = _RUN_SETTINGS_BY_TOKEN.get(str(user_id), {}).get(token) if token else None
        return copy.deepcopy(settings) if settings is not None else None


SAVE_RUN_COVERAGE_MERGE_FAILED_MESSAGE = (
    "The Coverage results of the run you last opened are inconsistent (its timesteps do not merge into one "
    "series), so they cannot be saved with this project. Save the configuration only, or run it again."
)


class SaveRunRejected(Exception):
    """Save Project refused the run id it was given (R5-01)."""

    def __init__(self, status: int, message: str, code: str | None = None, errors: list[dict] | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code
        self.errors = errors

    def response(self):
        body = {"error": self.message}
        if self.code:
            body["code"] = self.code
        if self.errors:
            body["errors"] = self.errors
        return jsonify(body), self.status


def _field_default(name: str):
    return UserState.__dataclass_fields__[name].default


def _save_replay_from_state(state: UserState, analysis_mode: str) -> dict:
    """What Save Project writes into replay.json / footprint_replay.json, read
    from one state: a run's own isolated state, or (no run id) the user's."""
    if analysis_mode == "coverage":
        timesteps = list(state.live_session_timesteps or state.precomputed_timesteps)
    else:
        timesteps = list(state.live_point_analysis_timesteps or state.precomputed_point_analysis_timesteps)
    return {
        "timesteps": timesteps,
        "constellation_epoch": state.constellation_epoch,
        "polling_interval": state.cached_polling_interval,
        "coverage_aoi": copy.deepcopy(state.coverage_aoi),
        "cached_rf_params": copy.deepcopy(state.cached_rf_params or {}),
        "footprints": list(state.live_footprint_timesteps or state.precomputed_footprints),
        "footprint_polling_interval": state.cached_footprint_polling_interval,
        "footprint_rx_power_threshold": state.footprint_rx_power_threshold,
        "footprint_rf_params": copy.deepcopy(state.footprint_rf_params),
        # The TLEs this run used, which a live save writes as saved_tles (R6-01).
        "session_tles": copy.deepcopy(state.session_tles),
    }


def _save_replay_from_record(run: dict, analysis_mode: str, execution: RunExecution | None) -> dict:
    """The same inputs, read from a persisted live run's record (the durable
    copy every poll and stop commits to)."""
    point = run.get("point_analysis") or {}
    coverage = run.get("coverage") or {}
    footprint = run.get("footprint") or {}
    if analysis_mode == "coverage":
        timesteps = list(coverage.get("timesteps") or [])
    else:
        timesteps = list(point.get("timesteps") or point.get("replay_timesteps") or [])
    polling_interval = run.get("cached_polling_interval")
    if polling_interval is None:
        # A record written before the cadence was stored: the run's own state
        # when this process still holds it, else the default.
        state = execution.state if execution is not None else None
        polling_interval = (
            state.cached_polling_interval if state is not None else _field_default("cached_polling_interval")
        )
    footprint_polling = footprint.get("polling_interval")
    footprint_threshold = footprint.get("rx_power_threshold")
    return {
        "timesteps": timesteps,
        "constellation_epoch": _parse_run_dt(run.get("scenario_epoch")),
        "polling_interval": polling_interval,
        "coverage_aoi": copy.deepcopy(run.get("coverage_aoi")),
        "cached_rf_params": copy.deepcopy(run.get("cached_rf_params") or {}),
        "footprints": list(footprint.get("timesteps") or footprint.get("precomputed_footprints") or []),
        "footprint_polling_interval": (
            footprint_polling if footprint_polling is not None else _field_default("cached_footprint_polling_interval")
        ),
        "footprint_rx_power_threshold": (
            float(footprint_threshold)
            if footprint_threshold is not None
            else _field_default("footprint_rx_power_threshold")
        ),
        "footprint_rf_params": copy.deepcopy(footprint.get("rf_params") or {}),
        "session_tles": copy.deepcopy(run.get("session_tles")) or _record_session_tles(run),
        # A persisted run keeps the settings it was started with in its record,
        # so a save after a restart still has them (R6-01).
        "run_settings": copy.deepcopy(run.get("run_settings")),
    }


def _record_session_tles(run: dict) -> dict | None:
    """The TLEs of a live record that predates its session_tles field."""
    if not run.get("satellites"):
        return None
    return {
        "provider": run.get("provider"),
        "source": run.get("live_source"),
        "tle_source": run.get("live_source"),
        "satellites": copy.deepcopy(run.get("satellites")),
    }


def _save_run_mismatch(run_mode: str, analysis_mode: str) -> SaveRunRejected:
    return SaveRunRejected(
        409,
        f"The run you last opened is a {run_mode} run, but this project is set to {analysis_mode} "
        "analysis, so its results cannot be saved with it.",
        "save_run_mismatch",
    )


def _resolve_save_run_replay(us: UserState, run_id: str, analysis_mode: str) -> tuple[dict | None, list[str]]:
    """Find the run a save names, and read its replay inputs (R5-01).

    In order: a reserved run this process holds (its isolated state); a
    persisted live run (its record; exact owner); main's per-user live session
    (the user's own state). Anything else, another user's run, or a run of
    another analysis mode is refused -- the save never falls back to another
    run's data.
    """
    user_id = get_user_id()
    base = _user_wide_state(us)
    with base.run_registry_lock:
        execution = base.run_registry.get(run_id)
    if execution is not None and not execution.persisted and not getattr(execution, "user_state_run", False):
        if execution.user_id != user_id:
            raise SaveRunRejected(404, SAVE_RUN_UNAVAILABLE_MESSAGE, "save_run_unavailable")
        if execution.analysis_mode != analysis_mode:
            raise _save_run_mismatch(execution.analysis_mode, analysis_mode)
        if execution.state is None:
            return None, [SAVE_RUN_EXPIRED_WARNING]
        replay = _save_replay_from_state(execution.state, analysis_mode)
        replay["run_settings"] = copy.deepcopy(_run_settings_for(user_id, run_id))
        return replay, []
    try:
        stored = live_source_store.retrieve_run(run_id)
    except Exception as exc:
        APP.logger.warning("Save Project could not read run %s: %s", run_id, exc)
        raise SaveRunRejected(503, SAVE_RUN_UNREADABLE_MESSAGE) from exc
    if stored and stored.get("kind") == "live_source_selection_v2":
        # Exact owner, as _bind_execution_run: a row without a user id is no one's.
        if stored.get("user_id") != user_id:
            raise SaveRunRejected(404, SAVE_RUN_UNAVAILABLE_MESSAGE, "save_run_unavailable")
        if stored.get("analysis_mode") != analysis_mode:
            raise _save_run_mismatch(str(stored.get("analysis_mode")), analysis_mode)
        return _save_replay_from_record(stored, analysis_mode, execution), []
    session = base.point_live_sessions_by_run.get(run_id) if analysis_mode == "point" else None
    if session is not None:
        # Main's per-run live session: the run's point data is in the session,
        # the rest of its context in the user's own state (main semantics).
        replay = _save_replay_from_state(base, analysis_mode)
        replay["timesteps"] = list(
            session.get("live_point_analysis_timesteps") or session.get("precomputed_point_analysis_timesteps") or []
        )
        replay["constellation_epoch"] = session.get("constellation_epoch")
        replay["cached_rf_params"] = copy.deepcopy(session.get("cached_rf_params") or {})
        replay["polling_interval"] = session.get("cached_polling_interval", replay["polling_interval"])
        replay["session_tles"] = copy.deepcopy(session.get("session_tles"))
        replay["run_settings"] = copy.deepcopy(_run_settings_for(user_id, run_id))
        return replay, []
    # A run whose output folder alone remains is refused too: files cannot
    # prove the run's mode, cadence or settings (R6-02).
    raise SaveRunRejected(404, SAVE_RUN_UNAVAILABLE_MESSAGE, "save_run_unavailable")


SAVE_RUN_INPUTS_UNAVAILABLE_MESSAGE = (
    "The inputs the run you last opened was started with are not known (it was not started "
    "from this server's Run Simulation page), so its results cannot be saved with them. "
    "Save the configuration alone, or run it again."
)

# ---------------------------------------------------------------------------
# R6-01: the run's own inputs, owned by the server.
#
# The loading route that reserves a run (/view_loading, /globe_loading,
# /footprint_loading) receives every run-dependent form value as a query
# parameter; that request IS what the run computes from. It is recorded here,
# at the run's start, beside the run's outputs (run_inputs.json in the run
# folder, which only the server writes), together with what the run reads
# from server-side stores rather than the query: the custom antenna pattern
# behind custom_pattern_id and the coverage polygons' geometry. Save Project
# writes every run-dependent field of config.json from this record; the page's
# own copy of the form supplies only the fields no run reads.
# ---------------------------------------------------------------------------
RUN_INPUTS_FILENAME = "run_inputs.json"
RUN_INPUTS_POLYGON_DIRNAME = "run_inputs_polygons"
_RUN_INPUTS_SCHEMA = "run_inputs_v1"
_RUN_INPUTS_DROPPED_KEYS = frozenset({"run_token", "run_id", "prepare", "ready"})
_PROJECT_FILE_VERSION = "1.0"
_REPLAY_FILE_VERSION = "1.0"


def _atomic_write_json(path: Path, payload) -> None:
    # Run-scoped folders can be created or replaced while a save/replay is
    # being recorded.  Recreate the immediate parent at the last possible
    # moment so the temporary file is never opened below a stale path.
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the temporary basename short: nested per-user/run paths can be near
    # Windows' legacy MAX_PATH limit, and a full UUID appended to the target
    # filename made the temporary path longer than the final file path.
    for _ in range(4):
        tmp_path = path.with_name(f".{uuid.uuid4().hex[:8]}.tmp")
        try:
            with open(tmp_path, "x", encoding="utf-8") as handle:
                json.dump(payload, handle)
            tmp_path.replace(path)
            return
        except FileExistsError:
            continue
        finally:
            # Also remove a partially written temporary file when JSON
            # serialization or the final replace fails.
            tmp_path.unlink(missing_ok=True)
    raise FileExistsError(f"could not reserve an atomic write path for {path}")


def _snapshot_run_polygons(
    us: UserState,
    run_dir: Path,
    user_id: str | None,
    geometry_out: dict | None = None,
) -> list[dict]:
    """The coverage polygons a run starts with: their metadata, and a copy of
    each polygon's geometry in the run folder (the Current files may be edited
    or deleted after the run)."""
    polygon_dir = run_dir / RUN_INPUTS_POLYGON_DIRNAME
    try:
        polygon_dir.mkdir(parents=True, exist_ok=True)
    except FileNotFoundError:
        # A concurrent run-folder prune can remove the parent after the run
        # was reserved.  The embedded geometry below remains authoritative.
        pass
    entries = []
    for entry in us.coverage_polygons or []:
        poly_id = entry.get("id") if isinstance(entry, dict) else None
        if not is_safe_polygon_filename_component(poly_id):
            continue
        geojson = (
            load_polygon_geojson(Path(entry["geojson_file"]).stem, user_id=user_id)
            if entry.get("geojson_file")
            else None
        )
        if geojson is not None:
            if geometry_out is not None:
                geometry_out[str(poly_id)] = copy.deepcopy(geojson)
            try:
                _atomic_write_json(polygon_dir / f"{poly_id}.geojson", geojson)
            except FileNotFoundError:
                # Save can use geometry_out even if the volatile run folder
                # disappears while the run inputs are being recorded.
                pass
        entries.append(_polygon_entry_public(entry))
    return entries


def _record_run_custom_antenna_source(record: dict, params: dict, user_id: str | None) -> None:
    """Record the pattern file a custom-antenna run used (R6-01 for patterns).

    veeresh (2026-11-11): a run-bound save must write the pattern the run
    used, not whatever Current holds by save time (the user may upload a
    different one after the run). Like the polygons' geometry, the run keeps
    its own copy: Current's file text + ref/filename/frequency_hz, as
    record["custom_antenna_source"].

    Recorded only when Current's file parses to exactly the payload the run
    computes with (the custom_pattern_id payload, when the run has one).
    Anything else records nothing, and its save says so instead of writing a
    file that does not match the run.
    """
    if str(params.get("antenna_model") or "").strip().lower() != "custom":
        return
    try:
        source, payload, _reason = _current_custom_antenna_source(user_id)
    except OSError:
        return
    if source is None:
        return
    run_payload = record.get("custom_antenna")
    if run_payload is not None and normalize_custom_antenna(run_payload) != payload:
        return
    record["custom_antenna_source"] = source
    if run_payload is None:
        record["custom_antenna"] = payload


def _record_run_inputs(execution: RunExecution, params: dict, us: UserState) -> None:
    """Record a run's inputs as its loading route starts it (see above). The
    record is kept on the execution as well, so a run whose folder cannot be
    written in this process can still be saved while the process holds it."""
    record = {
        "schema": _RUN_INPUTS_SCHEMA,
        "run_id": execution.run_id,
        "user_id": execution.user_id,
        "analysis_mode": execution.analysis_mode,
        "params": {str(k): v for k, v in params.items() if k not in _RUN_INPUTS_DROPPED_KEYS},
    }
    try:
        custom_antenna = _get_custom_antenna_viewer_payload(params.get("custom_pattern_id"))
        if custom_antenna is not None:
            record["custom_antenna"] = custom_antenna
        _record_run_custom_antenna_source(record, params, execution.user_id)
        run_dir = resolve_run_output_dir(execution.run_id)
        if run_dir is not None:
            if execution.analysis_mode == "coverage" and record["params"].get("area_of_interest_mode") == "polygon":
                polygon_geojson = {}
                try:
                    record["polygons"] = _snapshot_run_polygons(us, run_dir, execution.user_id, polygon_geojson)
                except FileNotFoundError:
                    # A concurrent run-output prune/replacement can remove the
                    # scoped folder between its creation and the polygon copy.
                    # Recreate the folder and retry once before treating the
                    # run inputs as unavailable.
                    run_dir.mkdir(parents=True, exist_ok=True)
                    record["polygons"] = _snapshot_run_polygons(us, run_dir, execution.user_id, polygon_geojson)
                if polygon_geojson:
                    record["polygon_geojson"] = polygon_geojson
            _atomic_write_json(run_dir / RUN_INPUTS_FILENAME, record)
    except Exception as exc:  # noqa: BLE001 - a failed record only blocks a later run-bound save
        APP.logger.warning("Could not record the inputs of run %s: %s", execution.run_id, exc)
    execution.run_inputs = record


def _read_run_inputs(run_id: str, execution: RunExecution | None = None) -> tuple[dict | None, Path | None]:
    """The inputs recorded for one of the caller's runs, and the folder its
    polygon geometry was copied to. (None, None) when nothing is recorded."""
    run_dir = resolve_run_output_dir(run_id, create=False)
    if run_dir is not None:
        try:
            record = json.loads((run_dir / RUN_INPUTS_FILENAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = None
        if (
            isinstance(record, dict)
            and record.get("schema") == _RUN_INPUTS_SCHEMA
            and str(record.get("run_id")) == str(run_id)
            and record.get("user_id") == get_user_id()
            and isinstance(record.get("params"), dict)
        ):
            return record, run_dir / RUN_INPUTS_POLYGON_DIRNAME
    record = getattr(execution, "run_inputs", None) if execution is not None else None
    if isinstance(record, dict) and record.get("user_id") == get_user_id() and isinstance(record.get("params"), dict):
        return copy.deepcopy(record), (run_dir / RUN_INPUTS_POLYGON_DIRNAME) if run_dir is not None else None
    return None, None


def _input_number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value).strip())
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _input_int(value):
    number = _input_number(value)
    return int(number) if number is not None else None


def _input_text(value):
    if value is None:
        return None
    text = str(value)
    return text if text.strip() != "" else None


def _input_flag(value, true_values=("1", "true")):
    if value is None or str(value).strip() == "":
        return None
    return str(value).strip().lower() in true_values


def _input_json(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _set_config_value(config: dict, path: tuple[str, ...], value) -> None:
    node = config
    for key in path[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = {}
            node[key] = child
        node = child
    node[path[-1]] = value


# Query parameter -> config.json path and type, for the values every analysis
# mode sends (form-manager.js runSimBtn handler -> collectFormData's paths).
_RUN_INPUT_RF_FIELDS = (
    ("eirp", ("rf", "eirp_dbw"), _input_number),
    ("rx_gain", ("rf", "rx_gain_dbi"), _input_number),
    ("frequency_ghz", ("rf", "frequency_ghz"), _input_number),
    ("antenna_model", ("rf", "antenna_model"), _input_text),
    ("pointing_mode", ("rf", "pointing_mode"), _input_text),
    ("beamwidth_deg", ("rf", "beamwidth_deg"), _input_number),
    ("aperture_radius_wl", ("rf", "aperture_radius_wl"), _input_number),
    ("max_gain_dbi", ("rf", "max_gain_dbi"), _input_number),
    ("ln_db", ("rf", "ln_db"), _input_number),
    ("ellipticity_ratio", ("rf", "ellipticity_ratio"), _input_number),
    ("num_elements_x", ("rf", "num_elements_x"), _input_int),
    ("num_elements_y", ("rf", "num_elements_y"), _input_int),
    ("spacing_wl", ("rf", "spacing_wl"), _input_number),
    ("element_exponent", ("rf", "element_exponent"), _input_number),
    ("availability_percent", ("rf", "availability_percent"), _input_number),
    ("additional_losses_db", ("rf", "additional_losses_db"), _input_number),
    ("polarization_loss_db", ("rf", "polarization_loss_db"), _input_number),
)
# Sent only when the pointing mode is earth_fixed.
_RUN_INPUT_EARTH_FIXED_FIELDS = (
    ("assignment_rule", ("rf", "assignment_rule"), _input_text),
    ("max_steer_deg", ("rf", "max_steer_deg"), _input_number),
    ("targets_json", ("rf", "targets"), _input_json),
)
# Sent for every analysis except Footprint (its link-quality block).
_RUN_INPUT_LINK_FIELDS = (
    (
        "digital_link",
        ("rf", "digital_link"),
        lambda v: None if v is None or str(v).strip() == "" else parse_bool_value(v, False),
    ),
    ("mcs_selection", ("rf", "mcs_selection"), _input_text),
    ("system_noise_temp_k", ("rf", "system_noise_temp_k"), _input_number),
    ("modulation", ("rf", "modulation"), _input_text),
    ("code_rate", ("rf", "code_rate"), _input_number),
    ("shannon_attenuation_factor", ("rf", "shannon_attenuation_factor"), _input_number),
    ("overhead_percent", ("rf", "overhead_percent"), _input_number),
    ("compute_pfd", ("rf", "compute_pfd"), lambda v: _input_flag(v, ("true", "1"))),
    ("pfd_ref_bw_hz", ("rf", "pfd_ref_bw_hz"), _input_number),
)
_RUN_INPUT_CONSTELLATION_FIELDS = {
    "synthetic": (
        ("num_planes", ("constellation", "synthetic", "num_planes"), _input_int),
        ("sats_per_plane", ("constellation", "synthetic", "sats_per_plane"), _input_int),
        ("altitude_km", ("constellation", "synthetic", "altitude_km"), _input_number),
        ("inclination_deg", ("constellation", "synthetic", "inclination_deg"), _input_number),
        ("raan_spacing", ("constellation", "synthetic", "raan_spacing"), _input_number),
        ("phase_offset", ("constellation", "synthetic", "phase_offset"), _input_number),
        ("constellation_pattern", ("constellation", "synthetic", "pattern"), _input_text),
        ("duration_h", ("constellation", "synthetic", "duration_h"), _input_number),
        ("step_s", ("constellation", "synthetic", "step_s"), _input_number),
        ("epoch", ("constellation", "synthetic", "epoch"), _input_text),
    ),
    "live": (
        ("live_constellation", ("constellation", "live", "constellation"), _input_int),
        ("tle_source", ("constellation", "live", "tle_source"), _input_text),
        ("max_sats", ("constellation", "live", "max_sats"), _input_int),
        ("polling_interval_s", ("constellation", "live", "polling_interval_s"), _input_number),
    ),
    "fixed": (
        ("fixed_sat_lat", ("constellation", "fixed", "lat"), _input_number),
        ("fixed_sat_lon", ("constellation", "fixed", "lon"), _input_number),
        ("fixed_sat_alt_km", ("constellation", "fixed", "alt_km"), _input_number),
    ),
    "geo": (
        ("geo_source", ("constellation", "geo", "source"), _input_text),
        ("geo_satellites_json", ("constellation", "geo", "satellites"), _input_json),
        ("geo_preset", ("constellation", "geo", "preset"), _input_text),
        ("geo_category", ("constellation", "geo", "category"), _input_int),
        ("max_geo_sats", ("constellation", "geo", "max_sats"), _input_int),
        ("multibeam_enabled", ("constellation", "geo", "multibeam_enabled"), _input_flag),
        ("multibeam_bandwidth_mhz", ("constellation", "geo", "multibeam_bandwidth_mhz"), _input_number),
        ("freq_reuse_factor", ("constellation", "geo", "freq_reuse_factor"), _input_int),
        ("cinr_floor_db", ("constellation", "geo", "cinr_floor_db"), _input_number),
        ("multibeam_json", ("constellation", "geo", "beams"), _input_json),
        # The Coverage copies of the multibeam settings (collectFormData keeps both).
        ("multibeam_enabled", ("analysis", "coverage", "multibeam_enabled"), _input_flag),
        ("multibeam_bandwidth_mhz", ("analysis", "coverage", "multibeam_bandwidth_mhz"), _input_number),
        ("freq_reuse_factor", ("analysis", "coverage", "freq_reuse_factor"), _input_int),
        ("cinr_floor_db", ("analysis", "coverage", "cinr_floor_db"), _input_number),
        ("multibeam_json", ("analysis", "coverage", "beams"), _input_json),
    ),
}
_RUN_INPUT_ANALYSIS_FIELDS = {
    "point": (
        ("lat", ("analysis", "point", "lat"), _input_number),
        ("lon", ("analysis", "point", "lon"), _input_number),
        ("min_el_deg", ("analysis", "point", "min_el"), _input_number),
        ("live_recording_duration_h", ("analysis", "point", "recording_duration_h"), _input_number),
    ),
    "coverage": (
        ("cov_lat", ("analysis", "coverage", "lat"), _input_number),
        ("cov_lon", ("analysis", "coverage", "lon"), _input_number),
        ("cov_side", ("analysis", "coverage", "side_length_km"), _input_number),
        ("grid_granularity", ("analysis", "coverage", "granularity_km"), _input_number),
        ("min_el_deg", ("analysis", "coverage", "min_el"), _input_number),
        ("time_mult", ("analysis", "coverage", "time_multiplier"), _input_number),
        ("refresh_sec", ("analysis", "coverage", "refresh_sec"), _input_number),
        ("coverage_duration_h", ("analysis", "coverage", "duration_h"), _input_number),
        ("coverage_step_s", ("analysis", "coverage", "step_s"), _input_number),
        ("live_recording_duration_h", ("analysis", "coverage", "recording_duration_h"), _input_number),
        ("preset_type", ("analysis", "coverage", "preset_type"), _input_text),
        ("city", ("analysis", "coverage", "city_preset"), _input_text),
        ("country", ("analysis", "coverage", "country_preset"), _input_text),
        ("state", ("analysis", "coverage", "state_preset"), _input_text),
    ),
    "footprint": (
        ("rx_power_threshold_dbm", ("analysis", "footprint", "rx_power_threshold_dbm"), _input_number),
        ("rx_power_threshold_explicit", ("analysis", "footprint", "rx_power_threshold_user_set"), _input_flag),
        ("footprint_duration_h", ("analysis", "footprint", "duration_h"), _input_number),
        ("footprint_step_s", ("analysis", "footprint", "step_s"), _input_number),
        ("live_recording_duration_h", ("analysis", "footprint", "recording_duration_h"), _input_number),
    ),
}


def _config_from_run_inputs(base: dict, record: dict) -> dict:
    """config.json for a run-bound save (R6-01): every run-dependent field is
    the value the run was started with (the server's run_inputs record); the
    rest of `base` (the page's form) supplies only fields no run reads, such
    as other modes' settings and UI choices. A parameter the run did not
    receive leaves the base's value."""
    config = copy.deepcopy(base) if isinstance(base, dict) else {}
    params = record.get("params") or {}
    const_mode = _input_text(params.get("const_mode"))
    analysis_mode = _input_text(params.get("analysis_mode")) or record.get("analysis_mode")

    def apply(fields) -> None:
        for name, path, convert in fields:
            if name in params:
                value = convert(params[name])
                if value is not None:
                    _set_config_value(config, path, value)

    if const_mode:
        _set_config_value(config, ("constellation", "mode"), const_mode)
    if analysis_mode:
        _set_config_value(config, ("analysis", "mode"), analysis_mode)

    constellation_fields = list(_RUN_INPUT_CONSTELLATION_FIELDS.get(const_mode, ()))
    if const_mode == "geo":
        # GEO duration/step: the Coverage form sends its own duration_h/step_s
        # in their place (form-manager.js), the other analyses the GEO ones.
        target = ("analysis", "coverage") if analysis_mode == "coverage" else ("constellation", "geo")
        constellation_fields += [
            ("duration_h", (*target, "duration_h"), _input_number),
            ("step_s", (*target, "step_s"), _input_number),
        ]
    apply(constellation_fields)
    if const_mode == "live":
        # A non-category live source sends live_source and drops max_sats.
        _set_config_value(
            config, ("constellation", "live", "source"), _input_text(params.get("live_source")) or "category"
        )

    apply(_RUN_INPUT_RF_FIELDS)
    if params.get("pointing_mode") == "earth_fixed":
        apply(_RUN_INPUT_EARTH_FIXED_FIELDS)
    if (
        any(name in params for name, _path, _convert in _RUN_INPUT_LINK_FIELDS)
        or "code_rate" in params
        or "data_rate_bps" in params
    ):
        apply(_RUN_INPUT_LINK_FIELDS)
        bandwidth_hz = _input_number(params.get("bandwidth_hz"))
        if bandwidth_hz is not None:
            _set_config_value(config, ("rf", "bandwidth_mhz"), bandwidth_hz / 1e6)
        # Version 2 stores the Digital Link controls, not the legacy
        # data_rate_bps field.  Do not write a null legacy field when a run
        # record has no data-rate value: the shared schema rejects the key even
        # when its value is null.
        rf_config = config.get("rf")
        if isinstance(rf_config, dict):
            rf_config.pop("data_rate_bps", None)
            # Legacy run snapshots did not carry the Version 2 controls.  A
            # legacy rate represented a link only when it was finite and
            # positive; preserve that meaning before saving Version 2.
            if "digital_link" not in params and "data_rate_bps" in params:
                legacy_rate = _input_number(params.get("data_rate_bps"))
                rf_config["digital_link"] = bool(legacy_rate and legacy_rate > 0.0)
        code_rate = _input_number(params.get("code_rate"))
        if code_rate is not None:
            _set_config_value(config, ("rf", "code_rate"), code_rate)
        for name in ("pfd_l0_dbw_m2", "pfd_l25_dbw_m2"):
            _set_config_value(config, ("rf", name), _input_number(params.get(name)))
        band = _input_text(params.get("pfd_limit_band"))
        if band is not None:
            _set_config_value(config, ("rf", "pfd_limit_band"), None if band == "none" else band)
    if analysis_mode != "footprint":
        # Footprint sends clutter and atmosphere forced off; those are not the
        # user's settings, so the base keeps them.
        mode = _input_text(params.get("clutter_mode"))
        if mode is not None:
            percentile = _input_number(params.get("clutter_percentile"))
            _set_config_value(config, ("rf", "clutter_mode"), mode)
            _set_config_value(config, ("clutter", "mode"), mode)
            if percentile is not None:
                _set_config_value(config, ("rf", "clutter_percentile"), percentile)
                _set_config_value(config, ("clutter", "percentile"), percentile)
        atmospheric = _input_text(params.get("atmospheric_mode"))
        if atmospheric is not None:
            _set_config_value(config, ("rf", "atmospheric_mode"), atmospheric)
    # The form derives EIRP from TX power and peak gain (and a loaded project
    # recomputes it that way), so TX power is what reproduces the run's EIRP.
    eirp, peak = _input_number(params.get("eirp")), _input_number(params.get("max_gain_dbi"))
    if eirp is not None and peak is not None:
        _set_config_value(config, ("rf", "tx_power_dbw"), eirp - peak)
    if params.get("antenna_model") == "custom" and isinstance(record.get("custom_antenna"), dict):
        _set_config_value(config, ("rf", "custom_antenna"), copy.deepcopy(record["custom_antenna"]))
    # The pattern file itself is written from record["custom_antenna_source"]
    # by the save thread; drop any page-supplied reference so it cannot stand
    # in for the run's own.
    rf_block = config.get("rf")
    if isinstance(rf_block, dict):
        for key in CUSTOM_ANTENNA_META_KEYS:
            rf_block.pop(key, None)

    apply(_RUN_INPUT_ANALYSIS_FIELDS.get(analysis_mode, ()))
    if analysis_mode == "coverage":
        aoi_mode = _input_text(params.get("area_of_interest_mode"))
        current = _nested_config_value(config, ("analysis", "coverage", "area_of_interest_mode"))
        # The form sends polygon or country_preset; it maps its other area
        # modes onto country_preset, so only a change to or from polygon is a
        # change of the run's area.
        if aoi_mode == "polygon" or (aoi_mode and current == "polygon"):
            _set_config_value(config, ("analysis", "coverage", "area_of_interest_mode"), aoi_mode)
        if aoi_mode == "polygon" and isinstance(record.get("polygons"), list):
            _set_config_value(config, ("analysis", "coverage", "polygons"), copy.deepcopy(record["polygons"]))
    return config


def _nested_config_value(container, path):
    for key in path:
        if not isinstance(container, dict) or key not in container:
            return None
        container = container[key]
    return container


def _bind_save_run(us: UserState, run_id, analysis_mode: str) -> dict:
    """Bind Save Project to the run it names, before the save thread starts.

    Returns an immutable snapshot of that run: its replay inputs and a private
    copy of its exports (CSVs, manifests, run windows), all taken under
    point_live_session_lock so a poll cannot commit between them (R5-01,
    R5-02), and the inputs the run was started with, as the server recorded
    them (R6-01). Raises SaveRunRejected for a malformed, unknown, foreign or
    mode-mismatched run id, a run whose inputs are not recorded, or when the
    run's files cannot be repaired.
    """
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id):
        raise SaveRunRejected(400, "Invalid run id.", "save_run_invalid")
    base = _user_wide_state(us)
    with base.run_registry_lock:
        execution = base.run_registry.get(run_id)
    with get_user_state().point_live_session_lock:
        replay, warnings = _resolve_save_run_replay(us, run_id, analysis_mode)
        inputs, polygon_dir = _read_run_inputs(run_id, execution)
        if inputs is None:
            # Without the run's own inputs the save would pair its results with
            # whatever the page holds: refuse, and let the user save the
            # configuration alone.
            raise SaveRunRejected(404, SAVE_RUN_INPUTS_UNAVAILABLE_MESSAGE, "save_run_unavailable")
        run_mode = inputs.get("analysis_mode") or (inputs.get("params") or {}).get("analysis_mode")
        if run_mode != analysis_mode:
            raise _save_run_mismatch(str(run_mode), analysis_mode)
        repaired, exports_dir = _snapshot_run_exports(run_id, RUN_SCOPED_EXPORT_NAMES)
        if repaired and exports_dir is not None and polygon_dir is not None and Path(polygon_dir).is_dir():
            # The run's polygon geometry, copied with the exports, so the save
            # thread writes the polygons the run used.
            shutil.copytree(polygon_dir, Path(exports_dir) / RUN_INPUTS_POLYGON_DIRNAME, dirs_exist_ok=True)
    if not repaired:
        # Do not save a copy of an incomplete CSV or stale manifest.
        raise SaveRunRejected(503, POINT_CSV_REPAIR_PENDING_MESSAGE)
    if analysis_mode == "coverage" and replay:
        # R7-05: a Coverage replay is saved only as one mergeable series.
        merge_errors = coverage_series_merge_errors(replay.get("timesteps") or [], "live_poll")
        if merge_errors:
            raise SaveRunRejected(
                409,
                SAVE_RUN_COVERAGE_MERGE_FAILED_MESSAGE,
                "coverage_assignment_merge_failed",
                errors=coverage_assignment_merge_error_envelope(merge_errors)["errors"],
            )
    # The page's copy of the form at the run's start, when it reached the
    # server; it supplies only the fields no run reads (see
    # _config_from_run_inputs). The page's form at save time stands in for it.
    polygons = inputs.get("polygons")
    run_state = getattr(execution, "state", None) if execution is not None else None
    if isinstance(polygons, list) and run_state is not None:
        # The granularity the run's grid was built at, set on the run's own
        # polygon entries as it ran.
        built = {p.get("id"): p for p in getattr(run_state, "coverage_polygons", None) or []}
        for poly in polygons:
            if isinstance(poly, dict) and poly.get("id") in built:
                poly["effective_granularity_km"] = built[poly["id"]].get("effective_granularity_km")
    settings = (replay or {}).get("run_settings") or _run_settings_for(get_user_id(), run_id)
    if not isinstance(settings, dict) or (settings.get("analysis") or {}).get("mode") != analysis_mode:
        settings = None
    return {
        "run_id": run_id,
        "replay": replay,
        "exports_dir": exports_dir,
        "warnings": warnings,
        "settings": copy.deepcopy(settings),
        "inputs": inputs,
    }


# Keys of a saved_tles block that describe the user's live-source input rather
# than the TLEs themselves; a run-bound save keeps them from the page's copy.
_SAVED_TLES_INPUT_KEYS = ("validation_summary", "ambiguity_decisions", "input_text", "input_key")
_SAVE_CONTROL_KEYS = ("name", "overwrite", "run_id")


def _run_bound_project_data(data: dict, run_binding: dict, save_tles: bool) -> dict:
    """The project a run-bound save writes (R6-01): every run-dependent field
    from the inputs the server recorded at the run's start, the run's own
    TLEs, and only the save controls (name, overwrite) from the request. The
    page's form -- its copy from the run's start when the server has it, else
    the form sent now -- fills in only the fields no run reads."""
    base = copy.deepcopy(
        run_binding.get("settings")
        if isinstance(run_binding.get("settings"), dict)
        else {key: value for key, value in data.items() if key not in _SAVE_CONTROL_KEYS}
    )
    # A run-bound save reproduces the recorded inputs, not a stale browser
    # form.  Some pre-Version-2 forms still include ``data_rate_bps`` beside a
    # Version-2 RF block.  It is not part of that schema and must not prevent
    # the server from replacing the form's RF controls with the run snapshot.
    browser_rf = base.get("rf")
    if isinstance(browser_rf, dict) and browser_rf.get("rf_schema_version") == 2:
        browser_rf.pop("data_rate_bps", None)
    # A run started from a Version 1 project still has the legacy RF block in
    # its recorded settings.  Normalize that block before applying the
    # run-input overlay so the exporter and the saved project always receive
    # the Version 2 six-key contract.
    _upgrade_imported_project_rf_settings(base)
    project = _config_from_run_inputs(base, run_binding["inputs"])
    # Some legacy run records include data_rate_bps in their input overlay.
    # Convert once more after applying the overlay so that field cannot leak
    # back into the persisted/exporter configuration.
    _upgrade_imported_project_rf_settings(project)
    for key in _SAVE_CONTROL_KEYS:
        if key in data:
            project[key] = data[key]
    constellation = project.get("constellation")
    live = constellation.get("live") if isinstance(constellation, dict) else None
    if not isinstance(live, dict) or constellation.get("mode") != "live":
        # Not a live run: its config has no run TLEs to bind.
        return project
    # The TLEs in the page's copy are whatever the page held, not what the run
    # used; the run's own copy replaces them.
    started_tles = live.pop("saved_tles", None)
    if not save_tles:
        return project
    replay = run_binding.get("replay") or {}
    run_tles = replay.get("session_tles")
    if not isinstance(run_tles, dict) or not run_tles.get("satellites"):
        run_binding["warnings"].append(SAVE_RUN_TLES_UNAVAILABLE_WARNING)
        return project
    started_tles = started_tles if isinstance(started_tles, dict) else {}
    # When the server has no recorded run_settings (settings is None), the page's
    # saved_tles block is the current form's, not the run's start, and the live
    # TLE globals it echoes are shared across concurrent viewers — so its
    # input-echo metadata can belong to another run. Drop those keys in that
    # case; the run's own TLEs below still populate saved_tles (R8-19).
    if not isinstance(run_binding.get("settings"), dict):
        started_tles = {}
    saved_tles = {key: started_tles[key] for key in _SAVED_TLES_INPUT_KEYS if key in started_tles}
    saved_tles["source"] = live.get("source")
    saved_tles.update(copy.deepcopy(run_tles))
    epoch = replay.get("constellation_epoch")
    if not saved_tles.get("scenario_epoch") and isinstance(epoch, _dt.datetime):
        saved_tles["scenario_epoch"] = _dt_to_z(epoch)
    live["saved_tles"] = saved_tles
    return project


def _project_has_saved_results(project_dir: Path) -> bool:
    """Whether a saved project holds run results (a replay or an export) that an
    overwrite without a bound run deletes."""
    names = ("replay.json", "footprint_replay.json", *RUN_SCOPED_EXPORT_NAMES)
    try:
        return any((project_dir / name).is_file() for name in names)
    except OSError:
        return False


def _prepare_replay_rf_settings(block: dict | None) -> dict | None:
    """Return a validated Version 2 RF block for a replay writer.

    Version 1 recordings (including old unversioned records) are converted
    before persistence.  A replay with no RF block still cannot be loaded
    deterministically, so reject it before the caller removes or replaces an
    existing project.
    """
    if not isinstance(block, dict) or not block:
        raise RfConfigError("Replay RF settings are missing or empty.")
    prepared = copy.deepcopy(block)
    if "rf_schema_version" not in prepared:
        # Live runs written while Version 2 was being introduced stored the
        # normalized V2 keys but omitted the version stamp.  Their presence
        # identifies the record as V2; do not misclassify it as a V1 block.
        if any(
            key in prepared
            for key in (
                "digital_link",
                "mcs_selection",
                "shannon_attenuation_factor",
                "overhead_percent",
            )
        ):
            prepared["rf_schema_version"] = RF_SCHEMA_VERSION
        else:
            prepared = _upgrade_legacy_rf_settings_for_read(prepared)
    converted, _conversion = convert_rf_block(prepared)
    return complete_saved_rf_keys(converted)


def _do_save_project(data: dict, user_id: str | None = None, run_binding: dict | None = None) -> None:
    """Background save operation with progress updates.

    run_binding is what the save route bound before starting this thread: the
    selected run's replay inputs and a private copy of its exports. Without a
    run (no run id, or the user chose a configuration-only save) it is None or
    holds neither, and only the configuration is saved: no replay and no CSV,
    and never anything from the user-wide state, Current or BASE_DIR (R5-01).
    """
    us = get_user_state(user_id)

    def update_progress(msg: str):
        with us.save_lock:
            us.save_progress["messages"].append(msg)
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
            try:
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(payload, f, indent=2)
                tmp_path.replace(final_path)
            finally:
                tmp_path.unlink(missing_ok=True)
        except Exception as e:  # noqa: BLE001
            print(f"[Save] Warning: Failed to update config status to {status}: {e}")

    project_folder_created = False
    try:
        data.pop("run_id", None)
        project_name = data.get("name", "").strip()
        safe_name = sanitize_project_name(project_name)
        if user_id:
            project_dir = get_project_dir(project_name, user_id=user_id)
        else:
            project_dir = PROJECTS_DIR / safe_name
        config_path = project_dir / "config.json"
        _normalize_project_custom_antenna_payload(data)

        overwrite = data.get("overwrite", False)
        constellation_mode = data.get("constellation", {}).get("mode", "synthetic")
        analysis_mode = data.get("analysis", {}).get("mode", "point")
        if analysis_mode == "coverage":
            timesteps_src = list(us.live_session_timesteps or us.precomputed_timesteps)
        else:
            timesteps_src = list(us.live_point_analysis_timesteps or us.precomputed_point_analysis_timesteps)
        footprints_src = list(us.live_footprint_timesteps or us.precomputed_footprints)

        # Replay data must come from the run-bound snapshot, never from the
        # user-wide cache. Validate it before removing an existing project so
        # an invalid replay cannot destroy the previous saved project.
        replay_src = run_binding.get("replay") if run_binding is not None else None
        # Warnings the user must act on after the overlay closes (review
        # 156-G): the progress list is gone by then, so they go in the result
        # too. Only the Custom Antenna one for now; the run-binding notes
        # below stay progress-only, as before.
        save_warnings: list[str] = []
        for warning in (run_binding or {}).get("warnings") or []:
            update_progress(warning)
        replay_rf_settings = None
        footprint_replay_rf_settings = None
        if replay_src and constellation_mode == "live" and replay_src.get("timesteps"):
            replay_rf_settings = _prepare_replay_rf_settings(
                replay_src.get("cached_rf_params") or (replay_src.get("run_settings") or {}).get("rf")
            )
            # Earth-Fixed pins: Point Analysis keeps pointing_mode/targets on
            # cached_rf_params, Coverage on coverage_aoi. Write them explicitly so
            # the replay viewers can draw the pins after a load.
            _replay_cached = replay_src.get("cached_rf_params") or {}
            _replay_aoi_src = replay_src.get("coverage_aoi") or {}
            replay_rf_settings["pointing_mode"] = (
                _replay_cached.get("pointing_mode") or _replay_aoi_src.get("pointing_mode") or "nadir"
            )
            replay_rf_settings["targets"] = copy.deepcopy(
                _replay_cached.get("targets") or _replay_aoi_src.get("targets") or []
            )
        elif constellation_mode == "live" and timesteps_src:
            # A save without a run binding is configuration-only.  Do not
            # revive the user-wide replay cache, but make the decision visible
            # to the caller so a stale transient cache is diagnosable.
            update_progress("Skipping replay data: no run-bound replay snapshot is available.")
        if replay_src and analysis_mode == "footprint" and replay_src.get("footprints"):
            footprint_replay_rf_settings = _prepare_replay_rf_settings(
                replay_src.get("footprint_rf_params") or (replay_src.get("run_settings") or {}).get("rf")
            )

        # Review 156-A, step 2: the project's own pattern, read before the
        # overwrite removes it (used below only if it is the pattern saved).
        previous_custom_antenna: tuple[dict | None, dict | None] = (None, None)
        if overwrite and project_dir.exists():
            if _is_custom_antenna_config(data):
                previous_custom_antenna = _existing_project_custom_antenna_source(project_dir)
            update_progress("Overwriting existing project: removing old files...")
            bound = run_binding or {}
            if not (bound.get("exports_dir") or bound.get("replay")) and _project_has_saved_results(project_dir):
                update_progress(SAVE_OVERWRITE_RESULTS_REMOVED_WARNING)
            shutil.rmtree(project_dir)

        update_progress("Creating project folder...")
        project_dir.mkdir(parents=True, exist_ok=True)
        project_folder_created = True

        # Add metadata
        now = _dt.datetime.now(_dt.timezone.utc).isoformat()
        data["version"] = _PROJECT_FILE_VERSION
        data["modified_at"] = now
        if not config_path.exists():
            data["created_at"] = now

        # Save replay only for live constellation mode.
        replay_path = project_dir / "replay.json"

        # The replay comes only from the bound run's own snapshot (its LIVE_*
        # series, else PRECOMPUTED_* once recording was stopped). Without a
        # bound run the save is configuration only.
        timesteps_src = replay_src["timesteps"] if replay_src else []
        if constellation_mode == "live" and timesteps_src:
            num_timesteps = len(timesteps_src)
            update_progress(f"Writing replay data ({num_timesteps} timesteps)...")
            replay_epoch = replay_src["constellation_epoch"]
            replay_aoi = replay_src["coverage_aoi"]
            replay_rf = replay_src["cached_rf_params"]
            replay_data = {
                "version": _REPLAY_FILE_VERSION,
                "analysis_type": "coverage" if analysis_mode == "coverage" else "live_point",
                "timesteps": timesteps_src,
                "epoch_iso": replay_epoch.isoformat() if replay_epoch else None,
                "step_s": replay_src["polling_interval"],
                "num_timesteps": num_timesteps,
                "saved_at": now,
                # Store coverage preset metadata for boundary loading during replay
                "preset_type": replay_aoi.get("preset_type") if replay_aoi else None,
                "city": replay_aoi.get("city") if replay_aoi else None,
                "city_label": _city_preset_label(replay_aoi.get("city")) if replay_aoi else None,
                "country": replay_aoi.get("country") if replay_aoi else None,
                "state": replay_aoi.get("state") if replay_aoi else None,
                "analysis_context": {
                    "point": data.get("analysis", {}).get("point", {}),
                    "coverage": data.get("analysis", {}).get("coverage", {}),
                },
                # The cached parser result is the normalized execution record
                # for both coverage and live-point replays.
                "rf_settings": replay_rf_settings,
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
            if replay_path.exists():
                try:
                    replay_path.unlink()
                except OSError as e:
                    print(f"Warning: Failed to remove stale replay file: {e}")
            data["has_replay"] = False

        # Save footprint replay only for footprint analysis mode.
        footprint_replay_path = project_dir / "footprint_replay.json"

        # From the same snapshot as replay.json; LIVE_* falls back to PRECOMPUTED_*.
        footprints_src = replay_src["footprints"] if replay_src else []
        if analysis_mode == "footprint" and footprints_src and footprint_replay_rf_settings is not None:
            num_fp_timesteps = len(footprints_src)
            update_progress(f"Writing footprint replay data ({num_fp_timesteps} timesteps)...")
            footprint_epoch = replay_src["constellation_epoch"]
            footprint_replay_data = {
                "version": _REPLAY_FILE_VERSION,
                "analysis_type": "footprint",
                "timesteps": footprints_src,
                "epoch_iso": footprint_epoch.isoformat() if footprint_epoch else None,
                "step_s": replay_src["footprint_polling_interval"],
                "num_timesteps": num_fp_timesteps,
                "saved_at": now,
                "rx_power_threshold_dbm": replay_src["footprint_rx_power_threshold"],
                "rf_settings": footprint_replay_rf_settings,
            }
            try:
                with open(footprint_replay_path, "w", encoding="utf-8") as f:
                    json.dump(footprint_replay_data, f)
                data["has_footprint_replay"] = True
            except (OSError, TypeError, ValueError) as e:
                print(f"Warning: Failed to save footprint replay file: {e}")
                data["has_footprint_replay"] = False
        else:
            if footprint_replay_path.exists():
                try:
                    footprint_replay_path.unlink()
                except OSError as e:
                    print(f"Warning: Failed to remove stale footprint replay file: {e}")
            data["has_footprint_replay"] = False

        # A bound run's exports come only from the private copy the route took
        # of that run's folder: never from Current or BASE_DIR, which may hold
        # another run's output. Without a bound run nothing is copied.
        # LastRunConfig.json is the user's latest run's, not any particular
        # run's, so it is never copied either.
        run_exports_dir = run_binding.get("exports_dir") if run_binding is not None else None

        # Clear any existing files in the saved project folder so overwrites
        # replace previous outputs instead of leaving stale files behind.

        csv_files_copied = []
        for csv_name in RUN_SCOPED_EXPORT_NAMES:
            src_csv = None
            if run_exports_dir is not None and (run_exports_dir / csv_name).exists():
                src_csv = run_exports_dir / csv_name

            if src_csv is not None and src_csv.exists():
                update_progress(f"Copying {csv_name}...")
                dst_csv = project_dir / csv_name
                try:
                    shutil.copy2(str(src_csv), str(dst_csv))
                    csv_files_copied.append(csv_name)
                    src_manifest = export_manifest_path(src_csv)
                    dst_manifest = export_manifest_path(dst_csv)
                    if src_manifest.is_file():
                        shutil.copy2(str(src_manifest), str(dst_manifest))
                        csv_files_copied.append(src_manifest.name)
                    else:
                        dst_manifest.unlink(missing_ok=True)
                    # The run window travels only from the folder the CSV came
                    # from; anything else would pair this CSV with another run's.
                    src_window = run_window_path(src_csv)
                    dst_window = run_window_path(dst_csv)
                    if src_window.is_file():
                        shutil.copy2(str(src_window), str(dst_window))
                        csv_files_copied.append(src_window.name)
                    else:
                        dst_window.unlink(missing_ok=True)
                except OSError as e:
                    print(f"Warning: Failed to copy {csv_name}: {e}")

        # Polygon-Based Coverage Prediction: copy each polygon's geometry file
        # from the user's Current folder (live, name-based filename) into the
        # saved project folder as "<id>.geojson" (archived, id-based --
        # unchanged, see is_safe_polygon_filename_component), same treatment
        # as the CSV copy loop above. config.json only ever holds the filename
        # (polygons[].geojson_file) — the geometry itself always lives in this
        # sibling file, in Current during the session and in the project folder
        # once saved.
        #
        # CR-01/CODE-08: `data` here is the request body — client-submitted,
        # not read back from us.coverage_polygons — so poly_id/geojson_file
        # are just as attacker-controlled on this path as on project load.
        # Same fix: reject anything that isn't a bare id
        # (is_safe_polygon_filename_component), and derive the filename as
        # "{id}.geojson" from the validated id rather than trusting the
        # request's own geojson_file string for either the copy source
        # (get_polygon_geojson_path, already id-keyed) or destination.
        server_polygons_by_id = {p["id"]: p for p in us.coverage_polygons}
        polygons_meta = data.get("analysis", {}).get("coverage", {}).get("polygons", [])
        # R6-01: a run-bound save writes the polygons the run used, from the
        # copy taken when the run started, not the Current files (which may
        # have been edited or deleted since).
        run_polygon_dir = None
        run_inputs = (run_binding or {}).get("inputs") or {}
        embedded_polygon_geojson = run_inputs.get("polygon_geojson")
        if run_exports_dir is not None and isinstance(run_inputs.get("polygons"), list):
            run_polygon_dir = Path(run_exports_dir) / RUN_INPUTS_POLYGON_DIRNAME
        for poly in polygons_meta:
            poly_id = poly.get("id")
            if not is_safe_polygon_filename_component(poly_id):
                continue
            geojson_name = f"{poly_id}.geojson"
            # Keep the persisted config.json's geojson_file truthful even if
            # the client submitted something else — this is what actually
            # gets written below, so the saved record shouldn't disagree.
            poly["geojson_file"] = geojson_name
            # V3-02: same treatment for effective_granularity_km — read from
            # server state (us.coverage_polygons, set by
            # _build_polygon_regions() the last time this polygon's regions
            # were actually built) rather than trusting whatever the client's
            # in-memory polygon list happened to submit, which may be stale
            # if the form tab hasn't refreshed its list since the last run.
            server_entry = server_polygons_by_id.get(poly_id)
            if run_polygon_dir is not None:
                # The run's own polygon: its metadata came from the run's record.
                server_entry = None
            elif server_entry is not None:
                poly["effective_granularity_km"] = server_entry.get("effective_granularity_km")
            # veeresh (2026-09-30): Current/'s live file is now named after
            # the polygon's own (server-sanitized, never client-submitted)
            # name, not its id -- server_entry["geojson_file"] is the only
            # trustworthy source of that current filename (it was derived
            # server-side at creation/rename, same trust level as poly_id
            # itself). The archived copy this writes still uses the id-based
            # "{id}.geojson" scheme below, unchanged, so project-load's
            # existing id-only validation never needs to trust a name-shaped
            # string at all.
            src_geojson = None
            if run_polygon_dir is not None:
                if (run_polygon_dir / geojson_name).is_file():
                    src_geojson = run_polygon_dir / geojson_name
                elif isinstance(embedded_polygon_geojson, dict):
                    embedded = embedded_polygon_geojson.get(str(poly_id))
                    if isinstance(embedded, dict):
                        try:
                            _atomic_write_json(project_dir / geojson_name, embedded)
                            src_geojson = project_dir / geojson_name
                        except OSError as e:
                            print(f"Warning: Failed to write embedded {geojson_name}: {e}")
            elif server_entry is not None and server_entry.get("geojson_file"):
                candidate = get_project_dir(CURRENT_PROJECT_FOLDER, user_id=user_id) / server_entry["geojson_file"]
                if candidate.exists():
                    src_geojson = candidate
            if src_geojson is not None:
                update_progress(f"Copying polygon geometry: {geojson_name}...")
                try:
                    shutil.copy2(str(src_geojson), str(project_dir / geojson_name))
                except OSError as e:
                    print(f"Warning: Failed to copy {geojson_name}: {e}")
            else:
                print(f"Warning: Polygon geometry file not found in Current for save: {geojson_name}")

        # H9: a copied coverage_grid.csv reflects whatever polygon shapes and
        # granularity_km were current the last time a simulation actually ran
        # — if any polygon's geometry or granularity has since been edited
        # (results_stale, set by PUT /polygon/<id> and cleared by
        # _mark_polygons_clean on a successful run), that CSV no longer
        # matches the configuration now being saved alongside it. Warn rather
        # than block: this is the same non-blocking pattern C1/H4's overlap
        # warnings already use. Only a Coverage run's grid depends on the
        # polygons: a multi-beam Footprint run also saves a coverage_grid.csv,
        # but records no polygons, so the warning would not apply to it.
        if "coverage_grid.csv" in csv_files_copied and run_polygon_dir is None and analysis_mode == "coverage":
            stale_names = [p["name"] for p in us.coverage_polygons if p.get("results_stale")]
            if stale_names:
                update_progress(
                    "Warning: geometry or grid granularity has changed since the last simulation run for polygon(s) "
                    + ", ".join(f"'{n}'" for n in stale_names)
                    + " — the saved coverage_grid.csv may not reflect the current configuration. Re-run before relying on these results."
                )

        # Generate access report CSVs if point_analysis.csv was copied
        if "point_analysis.csv" in csv_files_copied:
            const_mode = data.get("constellation", {}).get("mode", "")
            if const_mode in ("synthetic", "live"):
                try:
                    from access_report import compute_and_write_csvs

                    update_progress("Generating access report CSVs...")
                    # The config about to become this project's config.json,
                    # which its Access Report reads first: same step, same gaps.
                    compute_and_write_csvs(project_dir / "point_analysis.csv", project_dir, config=data)
                except Exception as e:
                    print(f"Warning: Failed to generate access report CSVs: {e}")

        # Finalize config first, then recompute size so config.json itself is included.
        update_progress("Writing configuration...")
        antenna_source = _project_save_custom_antenna_source(data, run_binding, user_id)
        if antenna_source is None and previous_custom_antenna[0] is not None:
            # data["rf"]["custom_antenna"] is the page's pattern, or, for a
            # run-bound save, the run's own (_config_from_run_inputs).
            # Compared only; the file written is the project's own.
            wanted = normalize_custom_antenna((data.get("rf") or {}).get("custom_antenna"))
            if _custom_antenna_payload_is_valid(wanted) and previous_custom_antenna[1] == wanted:
                antenna_source = previous_custom_antenna[0]
        antenna_warning = _save_project_custom_antenna_pattern(data, project_dir, antenna_source)
        if antenna_warning:
            update_progress(antenna_warning)
            save_warnings.append(antenna_warning)
        _atomic_write_config("READY")

        # Compute total project size (in MB) based on all files in the folder,
        # including the final config.json written just above.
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

        # Persist the updated size value back into config.json for /list_projects.
        _atomic_write_config("READY")

        # Set active project name
        us.active_project_name = safe_name

        update_progress("Done")

        with us.save_lock:
            us.save_progress["complete"] = True
            us.save_progress["success"] = True
            us.save_progress["result"] = {
                "success": True,
                "filename": safe_name,
                "message": f"Project '{project_name}' saved",
                "csv_files_copied": csv_files_copied,
                # Shown after the overlay closes; the progress list is not.
                "warnings": save_warnings,
            }

    except Exception as e:  # noqa: BLE001
        # Mark project as FAILED if we have enough context to do so.
        try:
            # Do not replace an existing config with FAILED when validation
            # rejected replay data before the overwrite removed the project.
            if project_folder_created and "config_path" in locals():
                _atomic_write_config("FAILED")
        except Exception:
            # Never let status update mask the original error
            pass
        with us.save_lock:
            us.save_progress["messages"].append(f"Error: {str(e)}")
            us.save_progress["complete"] = True
            us.save_progress["success"] = False
            us.save_progress["error"] = str(e)
    finally:
        if run_binding is not None and run_binding.get("exports_dir") is not None:
            shutil.rmtree(run_binding["exports_dir"], ignore_errors=True)


@APP.route("/save_progress")
@login_required
def save_progress():
    """Return current save operation progress."""
    us = get_user_state()
    with us.save_lock:
        return jsonify(us.save_progress.copy())


@APP.route("/remember_run_settings", methods=["POST"])
@login_required
def remember_run_settings():
    """Keep the project settings a run is about to start with, by the run_token
    the page puts in the viewer's URL (R6-01). A save of that run writes them."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "No data provided"}), 400
    run_token = data.get("run_token")
    settings = data.get("settings")
    if not isinstance(run_token, str) or not _RUN_TOKEN_RE.fullmatch(run_token) or not isinstance(settings, dict):
        return jsonify({"error": "A run_token and a settings object are required."}), 400
    _remember_run_settings(get_user_id(), run_token, settings)
    return jsonify({"success": True})


@APP.route("/save_run_config", methods=["POST"])
@login_required
def save_run_config():
    """Auto-save run configuration to root directory alongside CSVs."""
    data = request.get_json()
    if not data:
        return jsonify({"error": "No data provided"}), 400

    _normalize_project_custom_antenna_payload(data)
    try:
        # Validate all saved configurations, including run-bound autosaves.
        # The bound run data is validated again after it replaces any stale
        # browser fields below.
        _complete_browser_saved_rf(data)
        _validate_project_rf_on_write(data)
    except (ClutterConfigError, RfConfigError) as exc:
        return jsonify(_rf_error_payload(exc)), 422

    # Usage logging (best-effort, gated on explicit marker so autosave/manual-save/
    # replay reuse of this endpoint cannot overcount as runs). pop() keeps the
    # marker out of the saved config.json.
    if data.pop("usage_event", None) == "run_simulation":
        try:
            _sess_user = session.get("user") or {}
            uname = _sess_user.get("preferred_username") or "unknown"
            usage_log.log_run(
                uname,
                data,
                source_ip=request.remote_addr or "",
                user_sub=_sess_user.get("sub") or "",
            )
        except Exception:
            pass

    data["auto_saved"] = True
    data["saved_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat()

    # Write config.json inside Project/UserID/Current folder
    try:
        try:
            user_id = get_user_id()
            current_dir = get_project_dir(CURRENT_PROJECT_FOLDER, user_id=user_id)
        except Exception:
            # Fallback to global Current if user not authenticated
            current_dir = PROJECTS_DIR / CURRENT_PROJECT_FOLDER
        config_path = current_dir / "config.json"
        current_dir.mkdir(parents=True, exist_ok=True)
        # veeresh (2026-11-11): the pattern file is already in Current (the
        # upload, or Open, put it there) -- record its reference, never the
        # browser's payload or reference, and write no custom_antenna.json.
        rf_block = _reset_saved_custom_antenna_fields(data)
        if _is_custom_antenna_config(data):
            meta = read_custom_antenna_meta(current_dir)
            if meta is not None:
                rf_block.update(meta)
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        return jsonify({"success": True})
    except OSError as e:
        return _filesystem_error("Failed to write the run configuration", e)


@APP.route("/save_project", methods=["POST"])
@login_required
def save_project():
    """Save current configuration as a project in folder structure.

    Uses background thread for long operations (replay data can be large).
    Frontend polls /save_progress for real-time status updates.
    """
    us = get_user_state()

    data = request.get_json()
    if not data:
        return jsonify({"error": "No data provided"}), 400
    # Whether the user asked to keep the run's TLEs (the save TLEs checkbox).
    # A page without the field asks for them by sending saved_tles.
    save_tles = data.pop("save_tles", None)
    if not isinstance(save_tles, bool):
        live = (data.get("constellation") or {}).get("live") if isinstance(data.get("constellation"), dict) else None
        save_tles = isinstance(live, dict) and bool(live.get("saved_tles"))
    _normalize_project_custom_antenna_payload(data)
    # A configuration-only save carries no run results, so a run_id sent with it
    # is irrelevant; drop it before the checks so the stale-page guard and the
    # RF validation always apply (review R7-U1).
    if data.get("config_only") is True:
        data.pop("run_id", None)
    try:
        # A page opened by an older release must reload before a configuration
        # only save.  Silently converting it here could turn Auto MCS off.
        if not data.get("run_id"):
            _complete_browser_saved_rf(data)
            _validate_project_rf_on_write(data)
    except (ClutterConfigError, RfConfigError) as exc:
        return jsonify(_rf_error_payload(exc)), 422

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
    if safe_name.lower() in RESERVED_PROJECT_NAMES:
        return jsonify(
            {"error": "'Current' is reserved for temporary run output. Choose a different project name."}
        ), 400

    constellation = data.get("constellation", {})
    geo_config = constellation.get("geo", {})
    if constellation.get("mode") == "geo" and geo_config.get("source", "manual") == "manual":
        geo_errors = validate_geo_satellite_definitions(geo_config.get("satellites", []))
        if geo_errors:
            return jsonify({"error": geo_errors[0], "validation_errors": geo_errors}), 400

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
        # Read existing project config to surface key details in the overwrite dialog
        existing_details = {}
        try:
            with open(config_path, encoding="utf-8") as _f:
                _existing = json.load(_f)
            _analysis_mode = _existing.get("analysis", {}).get("mode", "—")
            _country = ""
            if _analysis_mode == "coverage":
                _coverage = _existing.get("analysis", {}).get("coverage", {})
                if (_existing.get("preset_type") or _coverage.get("preset_type")) == "city":
                    _country = _city_preset_label(_existing.get("city") or _coverage.get("city_preset"))
                else:
                    _country = _existing.get("country") or _coverage.get("country_preset", "")
            existing_details = {
                "analysis_mode": _analysis_mode,
                "constellation_mode": _existing.get("constellation", {}).get("mode", "—"),
                "modified_at": _existing.get("modified_at", ""),
                "antenna_model": _existing.get("rf", {}).get("antenna_model", ""),
                "country": _country,
            }
        except (OSError, json.JSONDecodeError):
            pass  # If unreadable, dialog will show without details
        # The overwrite dialog warns that a save without run results deletes them.
        existing_details["has_results"] = _project_has_saved_results(project_dir)
        return jsonify(
            {
                "error": "duplicate",
                "message": f"Project '{project_name}' already exists",
                "filename": safe_name,
                "existing": existing_details,
            }
        ), 409

    # Bind the save to the run it names, here in the request where the user and
    # their run are known (and before the save is marked in progress): the
    # thread gets that run's own replay inputs and a private, repaired copy of
    # its exports, never the user-wide state or Current (R5-01). A run id that
    # is malformed, unknown, another user's, or of another analysis mode is
    # refused. "config_only" (the user chose to save without the run's results)
    # and a save that names no run both save the configuration and nothing of
    # any run: there is no fallback to the user-wide state or Current.
    config_only = data.pop("config_only", False) is True
    save_run_id = data.get("run_id")
    run_binding = None
    if config_only or save_run_id in (None, ""):
        data.pop("run_id", None)
        warnings = [] if config_only else [SAVE_NO_RUN_MESSAGE]
        run_binding = {"run_id": None, "replay": None, "exports_dir": None, "warnings": warnings}
    else:
        analysis = data.get("analysis")
        analysis_mode = analysis.get("mode", "point") if isinstance(analysis, dict) else "point"
        try:
            if not current_user_id:
                raise SaveRunRejected(404, SAVE_RUN_UNAVAILABLE_MESSAGE, "save_run_unavailable")
            run_binding = _bind_save_run(us, save_run_id, analysis_mode)
        except SaveRunRejected as exc:
            return exc.response()
        # The project is the run's own settings and TLEs, not the form sent now
        # (R6-01); they were recorded before the run, so check them again here.
        try:
            data = _run_bound_project_data(data, run_binding, save_tles)
        except Exception:
            # _bind_save_run() has already made a private copy of this run's
            # exports.  A failure while deriving the saved configuration must
            # not leave that temporary snapshot behind.
            if run_binding.get("exports_dir") is not None:
                shutil.rmtree(run_binding["exports_dir"], ignore_errors=True)
            raise
        _normalize_project_custom_antenna_payload(data)
        try:
            _validate_project_rf_on_write(data)
        except (ClutterConfigError, RfConfigError) as exc:
            if run_binding.get("exports_dir") is not None:
                shutil.rmtree(run_binding["exports_dir"], ignore_errors=True)
            return jsonify(_rf_error_payload(exc)), 422

    def _release_run_binding():
        if run_binding is not None and run_binding.get("exports_dir") is not None:
            shutil.rmtree(run_binding["exports_dir"], ignore_errors=True)

    # Check if a save is already in progress
    with us.save_lock:
        if us.save_progress["active"] and not us.save_progress["complete"]:
            _release_run_binding()
            return jsonify({"error": "Save already in progress"}), 409

        # Reset progress state for new save
        us.save_progress = {
            "active": True,
            "messages": [],
            "complete": False,
            "success": False,
            "error": None,
            "result": None,
        }

    # Start background save thread
    save_thread = threading.Thread(
        target=_do_save_project, args=(data, current_user_id), kwargs={"run_binding": run_binding}, daemon=True
    )
    try:
        save_thread.start()
    except Exception:
        _release_run_binding()
        raise

    # Return immediately - frontend will poll /save_progress
    return jsonify({"started": True, "message": "Save started"})


_IMPORT_PATTERN_NOT_IN_IMPORT = "not in the import"


def _import_custom_antenna_pattern(
    payload: dict,
    project_dir: Path,
    pattern_bytes_by_name: dict,
    *,
    is_zip: bool,
) -> str | None:
    """Restore an imported project's custom antenna pattern file.

    veeresh (2026-11-11): config.json is untrusted here. The pattern is
    restored only from the zip member that rf.custom_antenna_ref names (one of
    the two fixed names), within CUSTOM_ANTENNA_UPLOAD_MAX_BYTES, decoded as
    UTF-8 and parsed with the same parser as an upload, using the config's
    recorded filename and frequency_hz -- and written only if the parser
    accepts it, byte for byte. A pre-parsed pattern (an inline
    rf.custom_antenna, or an older custom_antenna.json member or reference)
    is not restored (Issue #149, "Compatibility"): the response gives the
    item-7 message, as for a pattern file missing from the import.

    Clears any pattern files already in project_dir first (an overwrite
    import must not leave the previous project's pattern behind), and leaves
    rf with the default payload plus the reference only when the file was
    written. Returns None when restored or not a custom-antenna config;
    otherwise the reason it was not restored.
    """
    clear_custom_antenna_pattern(project_dir)
    rf = payload.get("rf") if isinstance(payload.get("rf"), dict) else None
    is_custom = rf is not None and str(rf.get("antenna_model") or "").strip().lower() == "custom"
    meta = custom_antenna_meta_from_rf(rf) if is_custom else {}
    if rf is not None:
        _reset_saved_custom_antenna_fields(payload)
    if not is_custom:
        return None

    ref = meta.get("custom_antenna_ref")
    if ref is None or ref == LEGACY_CUSTOM_ANTENNA_JSON:
        return _IMPORT_PATTERN_NOT_IN_IMPORT
    meta_errors = validate_custom_antenna_meta(meta)
    if meta_errors:
        return f"the config's pattern reference is invalid: {meta_errors[0]}"
    if not is_zip or ref not in pattern_bytes_by_name:
        return _IMPORT_PATTERN_NOT_IN_IMPORT
    raw = pattern_bytes_by_name[ref]
    if raw is None:
        return f"{ref} is larger than {CUSTOM_ANTENNA_UPLOAD_MAX_BYTES // (1024 * 1024)} MB"
    try:
        # Plain UTF-8, so a BOM survives as U+FEFF and the file is written
        # back byte for byte (the parser still gets it without the BOM).
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return f"{ref} is not UTF-8 text"
    written, reason = write_custom_antenna_source(project_dir, {**meta, "text": text}, write_meta=False)
    if written is None:
        return reason
    payload["rf"].update(written)
    return None


def _import_custom_antenna_message(reason: str) -> str:
    if reason == _IMPORT_PATTERN_NOT_IN_IMPORT:
        return "Imported. The Custom Antenna pattern file was not in the import. Upload the pattern CSV or FFD file again."
    return (
        f"Imported. The Custom Antenna pattern file could not be restored ({reason}). "
        "Upload the pattern CSV or FFD file again."
    )


@APP.route("/import_project", methods=["POST"])
@login_required
def import_project():
    """Import a project from a validated JSON config file, or from a .zip
    project bundle (config.json + polygon .geojson files, matching what the
    Project Manager's Download ZIP produces).

    Expects multipart/form-data with a single field 'config_file' -- either
    file type is accepted under that same field. The config JSON payload is
    validated via cli_config.validate_config() either way; on success a
    project folder is created containing config.json, plus (for a .zip with
    matching geometry) each recognized polygon's .geojson file.

    veeresh (2026-09-30): a .zip here is attacker-controlled input, same as a
    bare config.json always was (CR-01/CODE-08). A geometry member is never
    written under its own uploaded name -- it's matched by the SAME sanitized
    display name the zip's own contents are named with
    (_polygon_geojson_display_names_from_config, inverted), then written
    under its real, permanent archive name ("{id}.geojson") using the SAME
    id-is-UUID-shaped check (is_safe_polygon_filename_component) /load_project
    already applies before trusting anything as a path component. An
    unmatched member (renamed, or belongs to no polygon in this config) is
    silently skipped, not an error -- config + geometry is treated as
    independently-verifiable: a bad/missing geometry file just means that one
    polygon isn't restorable, same as today's existing load-time handling.
    """

    file = request.files.get("config_file")
    if file is None or not file.filename:
        return jsonify({"error": "No file provided"}), 400

    filename = file.filename
    is_zip = filename.lower().endswith(".zip")
    if not (filename.lower().endswith(".json") or is_zip):
        return jsonify({"error": "Only .json config files or .zip project bundles are supported"}), 400

    try:
        raw_bytes = file.read()
    except Exception as exc:  # noqa: BLE001
        return _filesystem_error("Failed to read the uploaded file", exc, 400)

    if not raw_bytes:
        return jsonify({"error": "Empty file"}), 400

    # Populated only for a .zip upload: {member filename -> raw bytes} for
    # every top-level *.geojson entry, matched to a polygon (or discarded)
    # further down once the config itself has been parsed and validated.
    geojson_bytes_by_member_name: dict[str, bytes] = {}
    # Also .zip only: {fixed pattern name -> raw bytes, or None when the
    # member exceeds CUSTOM_ANTENNA_UPLOAD_MAX_BYTES and was not read}.
    pattern_infos: dict = {}
    pattern_bytes_by_name: dict[str, bytes | None] = {}

    if is_zip:
        # No cap on the raw upload's own size here, deliberately: a real
        # coverage run's CSV alone can be hundreds of MB, and Download lets a
        # user bundle it in even though import never reads it -- gating on
        # the wrapper's size would reject perfectly good zips for content
        # this route doesn't even touch. Flask's own MAX_CONTENT_LENGTH
        # (app-wide, see APP.config's setup) already bounds the absolute
        # worst case before this handler ever runs. The real, precise gate is
        # below, counting only what gets read: config.json + *.geojson
        # members.
        try:
            archive = zipfile.ZipFile(BytesIO(raw_bytes))
        except zipfile.BadZipFile:
            return jsonify({"error": "Not a valid zip file"}), 400

        infos = archive.infolist()
        if len(infos) > IMPORT_PROJECT_ZIP_MAX_ENTRIES:
            return jsonify({"error": "Project zip has too many entries"}), 400

        config_info = next((info for info in infos if Path(info.filename).name == "config.json"), None)
        if config_info is None:
            return jsonify({"error": "Zip does not contain a config.json"}), 400

        # Every top-level *.geojson entry -- collected as ZipInfo first (not
        # yet read) so the content-size gate below can be checked against
        # actual claimed sizes before a single byte is decompressed.
        geojson_infos = {}
        for info in infos:
            # Path(info.filename).name == info.filename rejects any entry
            # that isn't a bare top-level filename (no directory traversal
            # via a crafted zip entry path).
            member_name = Path(info.filename).name
            if member_name == info.filename and member_name.lower().endswith(".geojson"):
                geojson_infos[member_name] = info
            # veeresh (2026-11-11): the custom antenna pattern -- only the two
            # fixed names, exact case, as bare top-level members. Which one
            # (if either) is used is decided once config.json is parsed.
            if member_name == info.filename and member_name in CUSTOM_ANTENNA_PATTERN_NAMES:
                pattern_infos[member_name] = info

        # The real size gate: only what /import_project actually reads --
        # config.json plus every candidate .geojson member and pattern file
        # -- counts against it. A bundled CSV/other file the import ignores
        # never does. A pattern member over the upload cap is not read at all
        # (it is reported as not restorable below), so it doesn't count.
        readable_pattern_infos = {
            name: info for name, info in pattern_infos.items() if info.file_size <= CUSTOM_ANTENNA_UPLOAD_MAX_BYTES
        }
        relevant_content_bytes = (
            config_info.file_size
            + sum(info.file_size for info in geojson_infos.values())
            + sum(info.file_size for info in readable_pattern_infos.values())
        )
        if relevant_content_bytes > IMPORT_PROJECT_ZIP_CONTENT_MAX_BYTES:
            return jsonify(
                {
                    "error": "config.json + polygon geometry + antenna pattern in this zip is too large "
                    f"(max {IMPORT_PROJECT_ZIP_CONTENT_MAX_BYTES // (1024 * 1024)} MB)"
                }
            ), 413

        try:
            raw_bytes = archive.read(config_info)
        except (zipfile.BadZipFile, OSError) as exc:
            return _filesystem_error("Failed to read config.json from the zip", exc, 400)

        for member_name, info in geojson_infos.items():
            try:
                geojson_bytes_by_member_name[member_name] = archive.read(info)
            except (zipfile.BadZipFile, OSError):
                continue
        for member_name, info in pattern_infos.items():
            if member_name not in readable_pattern_infos:
                pattern_bytes_by_name[member_name] = None  # present but over the size cap
                continue
            try:
                pattern_bytes_by_name[member_name] = archive.read(info)
            except (zipfile.BadZipFile, OSError):
                continue
    else:
        if len(raw_bytes) > IMPORT_CONFIG_MAX_BYTES:
            return jsonify({"error": "Config file too large (max 200 KB)"}), 413

    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return jsonify({"error": "Malformed JSON", "details": str(exc)}), 400

    if not isinstance(payload, dict):
        return jsonify({"error": "Config must be a JSON object"}), 400

    # Convert before validation so Version 1 data-rate semantics are retained.
    conversion = None
    try:
        normalize_config(payload)
        conversion = _upgrade_imported_project_rf_settings(payload)
        # Imports must reject malformed persisted clutter/AOI data now, rather
        # than accepting a project which fails only when it is opened.  Alpha
        # and overhead are deliberately deferred: old saved projects remain
        # importable and the typed RF error blocks their next run.
        try:
            _validate_project_rf_on_write(payload)
        except RfKeyError as exc:
            if not set(exc.codes).issubset(_DEFERRED_IMPORT_RF_ERROR_CODES):
                raise
        errors = _import_validation_errors(payload)
    except (ClutterConfigError, RfConfigError) as exc:
        return jsonify(_rf_error_payload(exc)), 422
    if errors:
        return jsonify({"error": "Invalid config", "messages": errors}), 400

    # Project name extraction + sanitization
    raw_name = str(payload.get("name", "")).strip()
    if not raw_name:
        return jsonify({"error": "Invalid config: missing 'name' field"}), 400

    safe_name = sanitize_project_name(raw_name)
    if not safe_name:
        return jsonify({"error": "Invalid project name"}), 400
    if safe_name.lower() in RESERVED_PROJECT_NAMES:
        return jsonify(
            {"error": "'Current' is reserved for temporary run output. Choose a different project name."}
        ), 400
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

        # Before config.json is written: the pattern reference it records is
        # set only once the pattern file itself has been accepted and written.
        custom_antenna_reason = _import_custom_antenna_pattern(
            payload,
            project_dir,
            pattern_bytes_by_name,
            is_zip=is_zip,
        )

        # Attach basic metadata expected by /list_projects and viewers
        now_iso = _dt.datetime.now(_dt.timezone.utc).isoformat()
        payload.setdefault("version", _PROJECT_FILE_VERSION)
        payload.setdefault("name", raw_name)
        payload["modified_at"] = now_iso
        if not config_path.exists():
            payload.setdefault("created_at", now_iso)
        payload.setdefault("status", "READY")
        payload.setdefault("size_mb", 0.0)

        tmp_path = config_path.with_suffix(".json.tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as fp:
                json.dump(payload, fp, indent=2)
            tmp_path.replace(config_path)
        finally:
            tmp_path.unlink(missing_ok=True)

        # Match each uploaded geometry member to the polygon it belongs to
        # (by the same sanitized display name the zip was built with), then
        # write it under its real, permanent id-based archive name -- never
        # the uploaded member name itself. project_dir is already confirmed
        # to resolve inside PROJECTS_DIR above.
        geometry_restored = 0
        if geojson_bytes_by_member_name:
            by_display_name = {
                display_name: real_filename
                for real_filename, display_name in _polygon_geojson_display_names_from_config(payload).items()
            }
            for member_name, member_bytes in geojson_bytes_by_member_name.items():
                real_filename = by_display_name.get(member_name)
                if real_filename is None:
                    continue  # not a name any polygon in this config expects
                candidate_id = real_filename[: -len(".geojson")]
                if not is_safe_polygon_filename_component(candidate_id):
                    continue
                geo_path = project_dir / real_filename
                if not geo_path.resolve().is_relative_to(project_dir.resolve()):
                    continue
                try:
                    geo_path.write_bytes(member_bytes)
                    geometry_restored += 1
                except OSError:
                    continue
    except OSError as exc:
        return _filesystem_error(f"Failed to create project '{safe_name}'", exc)

    response = {"success": True, "name": safe_name, "geometry_restored": geometry_restored}
    if _is_custom_antenna_config(payload):
        response["custom_antenna_restored"] = custom_antenna_reason is None
        if custom_antenna_reason is not None:
            response["custom_antenna_message"] = _import_custom_antenna_message(custom_antenna_reason)
    if conversion is not None and conversion.converted and conversion.digital_link:
        response["rf_conversion_notice"] = _RF_IMPORT_NOTICE
    return jsonify(response)


@APP.route("/load_project/<name>")
@login_required
def load_project(name):
    """Load a saved project configuration from folder structure."""
    us = get_user_state()

    # Sanitize name
    safe_name = sanitize_project_name(name)
    if not safe_name:
        return jsonify({"error": "Invalid project name"}), 400
    if safe_name.lower() in RESERVED_PROJECT_NAMES:
        return jsonify({"error": "Project not found"}), 404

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
        try:
            data["rf"], rf_conversion = _load_saved_rf_settings(
                data.get("rf", {}),
                label="rf",
                upgrade_legacy=True,
                return_conversion=True,
            )
            build_clutter_config(data["rf"])
            if "clutter" in data:
                fields = _load_saved_clutter_fields(data.get("clutter"))
                data["clutter"] = {
                    "mode": fields["clutter_mode"],
                    "percentile": fields["clutter_percentile"],
                }
        except (ClutterConfigError, RfConfigError) as exc:
            return jsonify(_rf_error_payload(exc)), 422
        if rf_conversion.converted and rf_conversion.digital_link:
            data["rf_conversion_notice"] = _RF_CONVERSION_NOTICE
        custom_antenna_problems: list[str] = []
        _normalize_project_custom_antenna_payload(
            data, hydrate=True, project_dir=project_dir, problems=custom_antenna_problems
        )
        _restore_custom_antenna_pattern_to_current(data, project_dir, custom_antenna_problems)

        # Polygon-Based Coverage Prediction: config.json only ever stores each
        # polygon's geojson_file name (see _do_save_project's copy step). Loading
        # a project must do two things, not just one: confirm the sibling file
        # is present (for the "geojson_available" display flag below), AND copy
        # each geojson into the user's Current folder + repopulate
        # us.coverage_polygons — the actual server-side session state
        # _build_polygon_regions() reads at run time. Without the latter, the
        # Polygon List UI showed the loaded project's polygons (cosmetic only,
        # from this response's data) while Run Simulation silently used whatever
        # was ALREADY in us.coverage_polygons from earlier in the session (empty,
        # or leftover polygons from a different project) — the exact mismatch
        # that let a much-larger-than-expected polygon slip through the
        # MAX_GRID_POINTS budget check undetected, and made the granularity_km
        # actually used impossible to predict from what the UI displayed.
        polygons_meta = data.get("analysis", {}).get("coverage", {}).get("polygons", [])
        restored_polygons = []
        # V2-12 (2026-08-10): tracked by id, not just poly["geojson_available"]
        # — that flag is only True when the *file* exists, but restoration
        # can still fail afterward (missing "id" in a malformed config, or
        # the copy itself raising OSError), so it alone would under-report
        # failures. Comparing "made it into restored_polygons" against
        # "was in polygons_meta at all" catches every failure mode, not just
        # the missing-file one.
        #
        # CR-01/CODE-08: polygons_meta comes straight from this project's
        # config.json, which is attacker-controlled on the
        # import-a-project(-config)-then-load-it path (/import_project
        # accepts an uploaded config.json). is_safe_polygon_filename_component
        # rejects any id containing path separators/"..", so a malicious id
        # like "../../../evil" is skipped (treated as a restore failure, same
        # as a missing file) rather than escaping the project/Current
        # directory as either a copy source or destination. The on-disk
        # filename is always derived as "{id}.geojson" from the *validated*
        # id — the config's own geojson_file string is never trusted for the
        # actual copy, closing both the read primitive (arbitrary source) and
        # the write primitive (arbitrary destination, suffix pinned to
        # ".geojson") in one place. Duplicate ids within one config (CR-09)
        # are likewise rejected past the first occurrence, so two entries can
        # never silently collide on one destination file.
        seen_ids: set[str] = set()
        # N7: tracked per-entry (by list position), not by id-value
        # membership in restored_ids — with a duplicate id, the FIRST
        # entry's success already puts that id-value in restored_ids, so a
        # membership check alone can't tell the SECOND (rejected, per CR-09)
        # entry apart from a real success and silently drops it from the
        # "could not be restored" warning below.
        restore_succeeded: list[bool] = []
        # veeresh (2026-09-30): Current/'s live filename is name-based, not
        # id-based, but this loaded config.json is attacker-controlled input
        # (CR-01/CODE-08 above) -- so unlike the archive-side "{id}.geojson"
        # (still derived only from the validated id, unchanged), the LIVE
        # destination is never taken from any submitted string.
        # sanitize_polygon_filename_stem() is a TOTAL function -- it always
        # produces a safe, allowlisted output from whatever the untrusted
        # "name" field contains, so there's nothing to validate-and-reject
        # here, only to derive. Deduped within this restore batch (not
        # against us.coverage_polygons, which this replaces wholesale below)
        # so two polygons in the same project can't collide on one file.
        restored_file_stems: list[str] = []
        for poly in polygons_meta:
            poly_id = poly.get("id")
            if not is_safe_polygon_filename_component(poly_id) or poly_id in seen_ids:
                poly["geojson_available"] = False
                restore_succeeded.append(False)
                continue
            seen_ids.add(poly_id)
            geojson_name = f"{poly_id}.geojson"
            src = project_dir / geojson_name
            poly["geojson_available"] = src.exists()
            if not poly["geojson_available"]:
                restore_succeeded.append(False)
                continue
            try:
                file_stem = dedupe_polygon_filename_stem(
                    sanitize_polygon_filename_stem(poly.get("name") or "Polygon"), restored_file_stems
                )
                restored_file_stems.append(file_stem)
                dst = get_project_dir(CURRENT_PROJECT_FOLDER, user_id=get_user_id()) / f"{file_stem}.geojson"
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(src), str(dst))
                restored_polygons.append(
                    {
                        "id": poly_id,
                        "name": poly.get("name", "Polygon"),
                        "source": poly.get("source", "draw"),
                        "geojson_file": f"{file_stem}.geojson",
                        "granularity_km": poly.get("granularity_km"),
                        "granularity_auto_suggested": poly.get("granularity_auto_suggested", True),
                        "area_km2": poly.get("area_km2"),
                        # V3-02: carry the saved effective spacing through on
                        # load too — it's the value the CSV was actually
                        # produced with, not just what a future run would
                        # request. Cleared by the next run's own
                        # _build_polygon_regions() call once one happens.
                        "effective_granularity_km": poly.get("effective_granularity_km"),
                    }
                )
                restore_succeeded.append(True)
            except OSError:
                logging.exception("Failed to restore polygon geometry on project load: %s", geojson_name)
                restore_succeeded.append(False)
        failed_polygon_names = [
            poly.get("name", "Polygon") for poly, succeeded in zip(polygons_meta, restore_succeeded) if not succeeded
        ]
        if failed_polygon_names:
            data["polygon_restore_warning"] = (
                "The following polygon(s) could not be restored (missing or unreadable geometry file) "
                "and will not be included if you run a simulation: " + ", ".join(f"'{n}'" for n in failed_polygon_names)
            )
        # Replace, not merge — a loaded project's polygon set is authoritative
        # for the session going forward, same as how openViewerWithConfig()
        # clears Current/ of stale CSV/JSON before every run.
        us.coverage_polygons = restored_polygons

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
                    "analysis_type": replay_meta.get("analysis_type", "coverage"),
                    "analysis_context": replay_meta.get("analysis_context", {}),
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
                    "analysis_type": fp_replay_meta.get("analysis_type", "footprint"),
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
        us.active_project_name = safe_name

        return jsonify(data)
    except json.JSONDecodeError:
        return jsonify({"error": "Invalid project file format"}), 400
    except OSError as e:
        return _filesystem_error("Failed to load the project", e)


def _delete_project_folder(name: str, *, user_id: str, user_state) -> tuple[dict, int]:
    """Delete one project folder after applying the normal project path checks."""
    # Sanitize name
    safe_name = sanitize_project_name(name)

    # SECURITY: Validate not empty after sanitization
    if not safe_name:
        return {"error": "Invalid project name", "name": name}, 400

    try:
        project_dir = get_project_dir(name, user_id=user_id)
    except RuntimeError:
        project_dir = PROJECTS_DIR / safe_name

    # SECURITY: Prevent path traversal - verify inside PROJECTS_DIR
    if not project_dir.resolve().is_relative_to(PROJECTS_DIR.resolve()):
        return {"error": "Invalid project path", "name": name}, 400

    if not project_dir.exists():
        return {"error": f"Project '{name}' not found", "name": name}, 404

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
        if user_state.active_project_name == safe_name:
            user_state.active_project_name = None

        return {"success": True, "deleted_files": deleted_files, "deleted_folder": safe_name, "name": safe_name}, 200
    except OSError as e:
        ref = uuid.uuid4().hex[:12]
        APP.logger.error("[%s] Failed to delete the project", ref, exc_info=e)
        return {"error": f"Failed to delete the project. Reference: {ref}", "name": name}, 500


@APP.route("/delete_project/<name>", methods=["DELETE", "POST"])
@login_required
def delete_project(name):
    """Delete a project folder and all its contents."""
    result, status = _delete_project_folder(name, user_id=get_user_id(), user_state=get_user_state())
    return jsonify(result), status


@APP.route("/delete_projects", methods=["POST"])
@login_required
def delete_projects():
    """Delete multiple project folders in one request."""
    payload = request.get_json(silent=True) or {}
    names = payload.get("names")
    if not isinstance(names, list):
        return jsonify({"error": "Project names must be provided as a list"}), 400

    unique_names: list[str] = []
    seen: set[str] = set()
    for name in names:
        if not isinstance(name, str):
            continue
        stripped = name.strip()
        if not stripped or stripped in seen:
            continue
        unique_names.append(stripped)
        seen.add(stripped)

    if not unique_names:
        return jsonify({"error": "No valid project names were provided"}), 400

    user_state = get_user_state()
    user_id = get_user_id()
    deleted: list[dict] = []
    failed: list[dict] = []

    for name in unique_names:
        result, status = _delete_project_folder(name, user_id=user_id, user_state=user_state)
        if status == 200 and result.get("success"):
            deleted.append(result)
        else:
            failed.append({"name": name, "status": status, "error": result.get("error", "Delete failed")})

    return jsonify({"success": not failed, "deleted": deleted, "failed": failed})


@APP.route("/cesium/<path:filename>")
def serve_cesium(filename):
    """Serve Cesium static files."""
    return send_from_directory(str(CESIUM_LOCAL), filename)


@APP.route("/clear_current", methods=["POST"])
@login_required
def clear_current():
    """Clear CSV/JSON output files from the current working folder for the logged-in user.

    This deletes files with .csv or .json extensions inside the user's
    `projects/<user_id>/Current/` folder, plus (H8) any *.geojson file there
    that isn't backing one of this user's currently-saved polygons — a
    self-heal for orphaned polygon geometry (e.g. left behind by a crashed
    request between save-to-disk and append-to-session-list, or by an evicted
    session that never got a chance to clean up after itself; see
    _evict_user_states_locked — eviction itself deliberately does NOT delete
    files, since idle-timeout isn't the same as "abandoned for good"). Scoped
    to Current/ only, and only ever removes files this user's own live
    polygon list doesn't reference, so it can never touch a polygon they can
    currently see or use. Returns a list of deleted files.
    """
    try:
        user_id = get_user_id()
    except RuntimeError:
        return jsonify({"error": "Unauthenticated"}), 403

    us = get_user_state(user_id)

    # veeresh (2026-09-30): the live .geojson filename is the polygon's
    # (sanitized) NAME now, not its id -- compare against every active
    # entry's actual current filename stem, not a set of ids.
    active_polygon_file_stems = {
        Path(entry["geojson_file"]).stem for entry in us.coverage_polygons if entry.get("geojson_file")
    }

    current_dir = get_project_dir(CURRENT_PROJECT_FOLDER, user_id=user_id)
    # Ensure directory exists
    current_dir.mkdir(parents=True, exist_ok=True)

    deleted_files: list[str] = []
    try:
        for p in current_dir.iterdir():
            if not p.is_file():
                continue
            # veeresh (2026-11-11): the stored custom antenna pattern
            # (custom_antenna.csv/.ffd + its meta .json) is user input, not
            # run output -- this runs before every simulation, so deleting it
            # here would drop the pattern on the first run.
            if p.name in CUSTOM_ANTENNA_PATTERN_NAMES or p.name == CUSTOM_ANTENNA_META_NAME:
                continue
            should_delete = p.suffix.lower() in {".csv", ".json"} or (
                p.suffix.lower() == ".geojson" and p.stem not in active_polygon_file_stems
            )
            if should_delete:
                try:
                    p.unlink()
                    deleted_files.append(p.name)
                except OSError:
                    logging.exception("Failed to delete file in Current folder: %s", p)
        return jsonify({"success": True, "deleted_files": deleted_files})
    except OSError as e:
        return _filesystem_error("Failed to clear the Current folder", e)


def _format_user_token_state_message(using_cesium: bool, using_n2yo: bool) -> str:
    if using_cesium and using_n2yo:
        return "Cesium and N2YO tokens are saved in your workspace."
    if using_cesium:
        return "Cesium token is saved in your workspace. N2YO is using the default token."
    if using_n2yo:
        return "N2YO token is saved in your workspace. Cesium is using the default token."
    return "Using default application tokens."


def _format_user_token_save_message(
    using_cesium: bool,
    using_n2yo: bool,
    validation_errors: dict[str, str] | None = None,
    saved_tokens: set[str] | None = None,
) -> str:
    errors = validation_errors or {}
    saved = saved_tokens or set()
    parts: list[str] = []

    if "CESIUM_TOKEN" in saved and "N2YO_TOKEN" in saved:
        parts.append("Cesium and N2YO tokens are saved in your workspace.")
    elif "CESIUM_TOKEN" in saved:
        parts.append(
            "Cesium token is saved in your workspace."
            if using_n2yo
            else "Cesium token is saved in your workspace. N2YO is using the default token."
        )
    elif "N2YO_TOKEN" in saved:
        parts.append(
            "N2YO token is saved in your workspace."
            if using_cesium
            else "N2YO token is saved in your workspace. Cesium is using the default token."
        )
    elif not errors:
        parts.append(_format_user_token_state_message(using_cesium, using_n2yo))

    previous_cesium_active = using_cesium and "CESIUM_TOKEN" not in saved
    previous_n2yo_active = using_n2yo and "N2YO_TOKEN" not in saved
    if "CESIUM_TOKEN" in errors and "N2YO_TOKEN" in errors and previous_cesium_active and previous_n2yo_active:
        parts.append(
            "Invalid Cesium token and N2YO API key. New values were not saved. "
            "Your previous saved tokens are still active."
        )
        return " ".join(part for part in parts if part).strip()

    if "CESIUM_TOKEN" in errors:
        if previous_cesium_active:
            parts.append(
                "Invalid Cesium token. The new token was not saved. Your previous saved Cesium token is still active."
            )
        else:
            parts.append(f"Cesium token was rejected: {errors['CESIUM_TOKEN']}")
    if "N2YO_TOKEN" in errors:
        if previous_n2yo_active:
            parts.append(
                "Invalid N2YO API key. The new key was not saved. Your previous saved N2YO API key is still active."
            )
        else:
            parts.append(f"N2YO API key was rejected: {errors['N2YO_TOKEN']}")

    return " ".join(part for part in parts if part).strip() or _format_user_token_state_message(
        using_cesium, using_n2yo
    )


# ---------------------------------------------------------------------------
# Self-service data export and deletion (SEC-031)
#
# A user can take their own data out and remove it themselves, so a customer
# who wants their data gone at the end of an evaluation or licence period does
# not have to ask TETCOS and wait. That is also the honest answer to the
# question an assessor asks about data at end of engagement.
#
# The subject is taken from the session on every one of these routes and never
# from the request. Accepting a subject from a caller is exactly the defect
# F-4 recorded, and here it would mean one user exporting or deleting another
# user's data.
# ---------------------------------------------------------------------------


@APP.route("/api/my-data/summary", methods=["GET"])
@login_required
def my_data_summary():
    """What the signed-in user currently has stored."""
    user_id = get_user_id()
    summary = summarise_user_data(user_id)
    record_path = get_account_record_path(user_id)
    account = {}
    if record_path.exists():
        try:
            account = json.loads(record_path.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError):
            account = {}
    return jsonify(
        {
            "projects": summary["projects"],
            "files": summary["files"],
            "bytes": summary["bytes"],
            "first_seen": account.get("first_seen"),
            "last_login": account.get("last_login"),
        }
    )


@APP.route("/api/my-data/export", methods=["GET"])
@login_required
def my_data_export():
    """Download everything the signed-in user has stored, as a zip."""
    user_id = get_user_id()
    summary = summarise_user_data(user_id)
    # Their own export includes their own API tokens; those are theirs to have.
    archive = build_user_data_archive(user_id, redact_settings=False)

    usage_log.log_event(
        action="self_data_export",
        user_name=(session.get("user") or {}).get("preferred_username") or "unknown",
        user_sub=user_id,
        source_ip=request.remote_addr or "",
        detail={"projects": summary["projects"], "files": summary["files"], "bytes": summary["bytes"]},
    )

    return send_file(
        archive,
        as_attachment=True,
        download_name=f"netsim-astra-data-{_dt.datetime.now(_dt.timezone.utc):%Y%m%d}.zip",
        mimetype="application/zip",
    )


@APP.route("/api/my-data/delete", methods=["POST"])
@login_required
def my_data_delete():
    """Delete everything the signed-in user has stored.

    Requires the user to type their own username back, because this is
    irreversible and there is no backup to restore from today (SEC-012).
    """
    user_id = get_user_id()
    user = session.get("user") or {}
    expected = (user.get("preferred_username") or user.get("username") or "").strip()
    supplied = str((request.get_json(silent=True) or {}).get("confirm", "")).strip()

    if not expected or supplied != expected:
        return jsonify(
            {
                "error": "Type your username exactly to confirm. This cannot be undone.",
                "expected_hint": "your username",
            }
        ), 400

    try:
        removed = delete_user_data(user_id)
    except OSError as exc:
        APP.logger.exception("Self-service delete failed for %s", user_id)
        return _filesystem_error("Deletion failed", exc)

    usage_log.log_event(
        action="self_data_delete",
        user_name=expected,
        user_sub=user_id,
        source_ip=request.remote_addr or "",
        detail={"projects": removed["projects"], "files": removed["files"], "bytes": removed["bytes"]},
    )

    return jsonify({"deleted": removed, "message": "All of your stored data has been deleted."})


@APP.route("/api/user-settings", methods=["GET"])
@login_required
def get_user_settings():
    """Return saved per-user token overrides and current effective status."""
    try:
        user_id = get_user_id()
    except RuntimeError:
        return jsonify({"error": "Unauthenticated"}), 401

    settings_data = _load_user_settings(user_id)
    saved_cesium_token = str(settings_data.get("CESIUM_TOKEN") or "").strip()
    saved_n2yo_token = str(settings_data.get("N2YO_TOKEN") or settings_data.get("N2YO_API_KEY") or "").strip()
    using_cesium = bool(saved_cesium_token)
    using_n2yo = bool(saved_n2yo_token)
    return jsonify(
        {
            "success": True,
            "message": _format_user_token_state_message(using_cesium, using_n2yo),
            "settings": {
                "CESIUM_TOKEN": saved_cesium_token,
                "N2YO_TOKEN": saved_n2yo_token,
            },
            "effective": {
                "has_cesium_token": bool(get_cesium_token()),
                "has_n2yo_token": bool(get_n2yo_token()),
                "using_user_cesium_token": using_cesium,
                "using_user_n2yo_token": using_n2yo,
            },
        }
    )


@APP.route("/api/user-settings", methods=["POST"])
@login_required
def save_user_settings():
    """Save per-user Cesium and N2YO token overrides."""
    try:
        user_id = get_user_id()
    except RuntimeError:
        return jsonify({"error": "Unauthenticated"}), 401

    body = request.get_json(silent=True) or {}
    try:
        cesium_token = _sanitize_user_token(body.get("CESIUM_TOKEN"))
        n2yo_token = _sanitize_user_token(body.get("N2YO_TOKEN") or body.get("N2YO_API_KEY"))
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400

    settings_data: dict[str, str] = _load_user_settings(user_id)
    validation_errors = _validate_user_tokens(cesium_token, n2yo_token)
    saved_tokens: set[str] = set()

    if cesium_token and "CESIUM_TOKEN" not in validation_errors:
        settings_data["CESIUM_TOKEN"] = cesium_token
        saved_tokens.add("CESIUM_TOKEN")
    if n2yo_token and "N2YO_TOKEN" not in validation_errors:
        settings_data["N2YO_TOKEN"] = n2yo_token
        settings_data.pop("N2YO_API_KEY", None)
        saved_tokens.add("N2YO_TOKEN")

    if saved_tokens:
        try:
            _write_user_settings(settings_data, user_id)
            _refresh_runtime_tokens()
        except OSError as exc:
            ref = uuid.uuid4().hex[:12]
            APP.logger.error("[%s] Failed to save user settings", ref, exc_info=exc)
            return jsonify({"success": False, "error": f"Failed to save user settings. Reference: {ref}"}), 500

    using_cesium = bool(settings_data.get("CESIUM_TOKEN"))
    using_n2yo = bool(settings_data.get("N2YO_TOKEN") or settings_data.get("N2YO_API_KEY"))
    response_body = {
        "success": not validation_errors or bool(saved_tokens),
        "partial_success": bool(validation_errors and saved_tokens),
        "message": _format_user_token_save_message(using_cesium, using_n2yo, validation_errors, saved_tokens),
        "settings": {
            "CESIUM_TOKEN": str(settings_data.get("CESIUM_TOKEN") or "").strip(),
            "N2YO_TOKEN": str(settings_data.get("N2YO_TOKEN") or settings_data.get("N2YO_API_KEY") or "").strip(),
        },
        "effective": {
            "has_cesium_token": bool(get_cesium_token()),
            "has_n2yo_token": bool(get_n2yo_token()),
            "using_user_cesium_token": using_cesium,
            "using_user_n2yo_token": using_n2yo,
        },
    }
    if validation_errors:
        response_body["errors"] = validation_errors
        if not saved_tokens:
            response_body["error"] = (
                "Token validation failed. Invalid tokens were not saved, so existing defaults/fallbacks remain active."
            )

    return jsonify(response_body), 200 if response_body["success"] else 400


@APP.route("/api/user-settings", methods=["DELETE"])
@login_required
def reset_user_settings():
    """Remove per-user token overrides."""
    try:
        path = get_user_settings_path(get_user_id())
    except RuntimeError:
        return jsonify({"error": "Unauthenticated"}), 401

    try:
        if path.exists():
            path.unlink()
        _refresh_runtime_tokens()
    except OSError as exc:
        return _filesystem_error("Failed to reset user settings", exc)

    return jsonify({"success": True, "message": "Using default application tokens."})


@APP.route("/api/user-settings/<token_name>", methods=["DELETE"])
@login_required
def reset_user_setting_token(token_name: str):
    """Remove one per-user token override."""
    try:
        user_id = get_user_id()
    except RuntimeError:
        return jsonify({"error": "Unauthenticated"}), 401

    token_key = str(token_name or "").strip().lower()
    if token_key not in {"cesium", "n2yo"}:
        return jsonify({"success": False, "error": "Unknown token setting."}), 400

    settings_data: dict[str, str] = _load_user_settings(user_id)
    had_cesium = bool(str(settings_data.get("CESIUM_TOKEN") or "").strip())
    had_n2yo = bool(str(settings_data.get("N2YO_TOKEN") or settings_data.get("N2YO_API_KEY") or "").strip())

    if token_key == "cesium":
        settings_data.pop("CESIUM_TOKEN", None)
    else:
        settings_data.pop("N2YO_TOKEN", None)
        settings_data.pop("N2YO_API_KEY", None)

    has_remaining = bool(
        settings_data.get("CESIUM_TOKEN") or settings_data.get("N2YO_TOKEN") or settings_data.get("N2YO_API_KEY")
    )

    try:
        path = get_user_settings_path(user_id)
        if has_remaining:
            _write_user_settings(settings_data, user_id)
        elif path.exists():
            path.unlink()
        _refresh_runtime_tokens()
    except OSError as exc:
        return _filesystem_error("Failed to reset the token setting", exc)

    settings_data = _load_user_settings(user_id)
    saved_cesium_token = str(settings_data.get("CESIUM_TOKEN") or "").strip()
    saved_n2yo_token = str(settings_data.get("N2YO_TOKEN") or settings_data.get("N2YO_API_KEY") or "").strip()
    using_cesium = bool(saved_cesium_token)
    using_n2yo = bool(saved_n2yo_token)

    if token_key == "cesium":
        if not had_cesium:
            message = "Cesium is already using the default token."
        elif using_n2yo:
            message = "Cesium token reset to default. N2YO custom token is still active."
        else:
            message = "Cesium token reset to default. Using default application tokens."
    elif not had_n2yo:
        message = "N2YO is already using the default token."
    elif using_cesium:
        message = "N2YO token reset to default. Cesium custom token is still active."
    else:
        message = "N2YO token reset to default. Using default application tokens."

    return jsonify(
        {
            "success": True,
            "message": message,
            "settings": {
                "CESIUM_TOKEN": saved_cesium_token,
                "N2YO_TOKEN": saved_n2yo_token,
            },
            "effective": {
                "has_cesium_token": bool(get_cesium_token()),
                "has_n2yo_token": bool(get_n2yo_token()),
                "using_user_cesium_token": using_cesium,
                "using_user_n2yo_token": using_n2yo,
            },
        }
    )


@APP.route("/docs/user-manual")
def serve_user_manual():
    """Serve the User Manual PDF."""
    return send_from_directory(str(USER_MANUAL_DIR), "User-Manual.pdf")


@APP.route("/docs/license")
def serve_netsim_license():
    """Serve the NetSim license PDF when available."""
    filename = _legal_doc_filename("netsim-license.pdf", "NetSim-License.pdf", "License.pdf")
    if not (LEGAL_DOCS_DIR / filename).exists():
        abort(404)
    return send_from_directory(str(LEGAL_DOCS_DIR), filename)


@APP.route("/docs/third-party-attributions")
def serve_third_party_attributions():
    """Serve a styled third-party attribution page."""
    filename = _legal_doc_filename("attribution.txt", "Attributions.txt", "third-party-attributions.txt")
    if not (LEGAL_DOCS_DIR / filename).exists():
        abort(404)
    text = (LEGAL_DOCS_DIR / filename).read_text(encoding="utf-8")
    return render_template(
        "legal_attributions.html",
        title="Third-Party Attributions",
        attribution_sections=_parse_legal_attribution_sections(text),
        raw_text_url="/docs/third-party-attributions.txt",
    )


@APP.route("/docs/third-party-attributions.txt")
def serve_third_party_attributions_text():
    """Serve complete third-party attribution notices as raw text."""
    filename = _legal_doc_filename("attribution.txt", "Attributions.txt", "third-party-attributions.txt")
    if not (LEGAL_DOCS_DIR / filename).exists():
        abort(404)
    return send_from_directory(str(LEGAL_DOCS_DIR), filename, mimetype="text/plain")


@APP.route("/docs/credits")
def serve_credits():
    """Serve concise product-facing credits."""
    filename = _legal_doc_filename("credits.txt", "Credits.txt")
    if not (LEGAL_DOCS_DIR / filename).exists():
        abort(404)
    return send_from_directory(str(LEGAL_DOCS_DIR), filename, mimetype="text/plain")


@APP.route("/load_replay/<name>", methods=["POST"])
@login_required
@_serialize_point_live_state
def load_replay(name):
    """Load replay timesteps from folder/replay.json into PRECOMPUTED_TIMESTEPS."""
    us = get_user_state()
    run_id = request.args.get("run_id")
    # A failed run still serves the timesteps it saved before failing (as
    # /timestep does); the failure is returned beside them, and only when there
    # is nothing saved does the request answer with the stored error envelope.
    run_failure = None
    if run_id:
        execution = _bind_execution_run(us, run_id, request.args.get("analysis", "coverage"))
        us = _activate_execution_run(execution)
        if execution.lifecycle_state == "failed":
            run_failure = execution.failure or {}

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
        if run_failure is not None:
            return _earth_fixed_failed_response(run_failure, run_id)
        return jsonify({"error": "Replay file not found"}), 404

    try:
        with open(replay_path, encoding="utf-8") as f:
            data = json.load(f)

        replay_timesteps = data.get("timesteps", [])
        if run_failure is not None and not replay_timesteps:
            return _earth_fixed_failed_response(run_failure, run_id)
        analysis_type = data.get("analysis_type", "coverage")
        if analysis_type != "live_point":
            # R7-05: a loaded Coverage replay is installed only as one
            # mergeable series; a conflicting one is reported, never shown.
            merge_errors = coverage_series_merge_errors(replay_timesteps, "replay")
            if merge_errors:
                return jsonify(coverage_assignment_merge_error_envelope(merge_errors)), 500
        if analysis_type == "live_point":
            us.precomputed_point_analysis_timesteps = replay_timesteps
        else:
            us.precomputed_timesteps = replay_timesteps
        config_path = project_dir / "config.json"
        if config_path.exists():
            try:
                with open(config_path, encoding="utf-8") as f:
                    project_config = json.load(f)
                saved_tles = (
                    project_config.get("constellation", {}).get("live", {}).get("saved_tles", {}).get("satellites", [])
                )
                name_by_key = {}
                for tle in saved_tles:
                    satname = str(tle.get("satname") or "").strip()
                    if not satname:
                        continue
                    for key in (tle.get("norad_id"), tle.get("satid"), tle.get("id"), satname):
                        if key is not None and str(key).strip():
                            name_by_key[str(key).strip()] = satname
                if name_by_key:
                    for ts in replay_timesteps:
                        for sat in (ts.get("points") or []) + (ts.get("satellites") or []):
                            sat_id = str(sat.get("id") or sat.get("norad_id") or "").strip()
                            current_name = str(sat.get("name") or sat.get("satname") or "").strip()
                            if sat_id in name_by_key and (not current_name or current_name == sat_id):
                                sat["name"] = name_by_key[sat_id]
            except (OSError, json.JSONDecodeError) as e:
                print(f"[LoadReplay] Warning: Could not enrich satellite names from config.json: {e}")
        us.cached_rf_params = _load_saved_rf_settings(
            data.get("rf_settings", {}) or {},
            label="rf_settings",
        )
        if data.get("step_s") is not None:
            us.cached_polling_interval = data.get("step_s")

        epoch_str = data.get("epoch_iso")
        if epoch_str:
            us.constellation_epoch = _dt.datetime.fromisoformat(epoch_str.replace("Z", "+00:00"))

        # Load boundary for masking based on saved country/state/city preset
        preset_type = str(data.get("preset_type") or "country").lower()
        city = data.get("city")
        country = data.get("country")
        state = data.get("state")
        us.replay_boundary = None
        if preset_type == "city" and city:
            try:
                us.replay_boundary = load_city_boundary(
                    city,
                    BOUNDARIES_DIR,
                    lambda msg: print(f"[LoadReplay] {msg}"),
                )
                print(f"[LoadReplay] Loaded boundary for {_city_preset_label(city)}")
            except Exception as e:
                print(f"[LoadReplay] Warning: Could not load city boundary: {e}")
        elif country:
            try:
                us.replay_boundary = load_country_boundary(
                    country,
                    BOUNDARIES_DIR,
                    lambda msg: print(f"[LoadReplay] {msg}"),
                    state_code=state if state else None,
                )
                print(f"[LoadReplay] Loaded boundary for {country}" + (f"/{state}" if state else ""))
            except Exception as e:
                print(f"[LoadReplay] Warning: Could not load boundary: {e}")

        print(f"[LoadReplay] Loaded {len(replay_timesteps)} timesteps from {replay_path}")

        return jsonify(
            {
                "success": True,
                "loaded": len(replay_timesteps),
                "analysis_type": analysis_type,
                "analysis_context": data.get("analysis_context", {}),
                "epoch_iso": epoch_str,
                "step_s": data.get("step_s"),
                "preset_type": preset_type,
                "city": city,
                "country": country,
                "state": state,
                # Only for a failed run: the stored failure, so the viewer knows
                # timesteps after failed_timestep_index were never produced.
                **({"run_failure": run_failure} if run_failure is not None else {}),
            }
        )
    except RfConfigError as exc:
        return jsonify(_rf_error_payload(exc)), 422
    except ClutterConfigError as exc:
        return jsonify({"error": "invalid_clutter_config", "detail": str(exc)}), 422
    except json.JSONDecodeError:
        return jsonify({"error": "Invalid replay file format"}), 400
    except OSError as e:
        return _filesystem_error("Failed to load the project", e)


@APP.route("/load_footprint_replay/<name>", methods=["POST"])
@login_required
@_serialize_point_live_state
def load_footprint_replay(name: str):
    """Load footprint replay timesteps into PRECOMPUTED_FOOTPRINTS."""
    us = get_user_state()
    run_id = request.args.get("run_id")
    # As /load_replay: a failed run still serves its saved timesteps, with the
    # failure beside them; with nothing saved it answers with the stored error.
    run_failure = None
    if run_id:
        execution = _bind_execution_run(us, run_id, "footprint")
        us = _activate_execution_run(execution)
        if execution.lifecycle_state == "failed":
            run_failure = execution.failure or {}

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
        if run_failure is not None:
            return _earth_fixed_failed_response(run_failure, run_id)
        return jsonify({"error": "Footprint replay file not found"}), 404

    try:
        with open(replay_path, encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        return jsonify({"error": f"Corrupted replay file: {e}"}), 400

    if run_failure is not None and not data.get("timesteps"):
        return _earth_fixed_failed_response(run_failure, run_id)
    us.precomputed_footprints = data.get("timesteps", [])
    us.footprint_rx_power_threshold = data.get("rx_power_threshold_dbm", -110.0)
    # Timesteps recorded before per-timestep warnings existed fall back to the
    # run-level warning; that must be this recording's, not the last run's.
    if isinstance(us.cached_rf_params, dict):
        us.cached_rf_params["footprint_warning"] = _footprint_timesteps_no_coverage_warning(
            us.precomputed_footprints, us.footprint_rx_power_threshold
        )
    try:
        us.footprint_rf_params = _load_saved_rf_settings(
            data.get("rf_settings", {}) or {},
            label="rf_settings",
        )
    except RfConfigError as exc:
        return jsonify(_rf_error_payload(exc)), 422
    except ClutterConfigError as exc:
        return jsonify({"error": "invalid_clutter_config", "detail": str(exc)}), 422
    us.cached_footprint_polling_interval = data.get("step_s", 5)

    epoch_str = data.get("epoch_iso")
    if epoch_str:
        us.footprint_replay_epoch = _dt.datetime.fromisoformat(epoch_str.replace("Z", "+00:00"))
    else:
        us.footprint_replay_epoch = None

    print(f"[LoadFootprintReplay] Loaded {len(us.precomputed_footprints)} timesteps from {replay_path}")

    return jsonify(
        {
            "success": True,
            "num_timesteps": len(us.precomputed_footprints),
            "analysis_type": data.get("analysis_type", "footprint"),
            "step_s": data.get("step_s", 5),
            **({"run_failure": run_failure} if run_failure is not None else {}),
        }
    )


# =============================================================================
# Satellite Footprint Mode Routes
# =============================================================================


@APP.route("/footprint_loading")
@login_required
def footprint_loading():
    """Loading screen for footprint computation."""
    us = get_user_state()
    # Store params in query string for the actual footprint request
    params = _slim_loading_query_params(request.args)
    # Restore the run's uploaded lists into its recorded inputs only; params
    # stays short because it builds target_url. Checked before a run is reserved.
    run_inputs = _with_stored_run_lists(params, get_user_id())
    if run_inputs is None:
        return _run_lists_unavailable_page("Footprint unavailable", "Footprint could not start")
    execution = _reserve_execution_run(us, "footprint")
    us = _activate_execution_run(execution)
    # Reset progress to prevent stale 'complete' from previous run
    us.progress.reset()
    us.engine_cancel_event.clear()

    execution.prepared_config = dict(run_inputs)
    _record_run_inputs(execution, run_inputs, us)
    # One run id for the run registry and the per-run preparation status.
    params["run_id"] = execution.run_id
    params["prepare"] = "1"  # Add prepare flag
    _register_footprint_preparation(us, params["run_id"])
    # URL-encode parameter values to prevent XSS attacks
    query_string = "&".join(f"{k}={url_quote(str(v), safe='')}" for k, v in params.items())

    return render_template(
        "loading.html",
        title="Footprint",
        heading="Computing Satellite Footprints",
        target_url=f"/footprint?{query_string}",
        progress_endpoint=f"/footprint_progress?run_id={url_quote(params['run_id'], safe='')}",
        run_id=params["run_id"],
    )


@APP.route("/footprint_progress")
@login_required
def footprint_progress():
    """Return progress of footprint computation."""
    us = get_user_state()
    run_id = request.args.get("run_id")
    if not run_id:
        raise RunBindingError("run id is required")
    execution = _bind_execution_run(us, run_id, "footprint")
    us = get_user_state()
    if execution and execution.lifecycle_state == "failed":
        failure = execution.failure if isinstance(execution.failure, dict) else {}
        # A footprint preparation that failed part way already reported its own
        # message through this run's progress (the loading page shows it); keep
        # serving that. Every other failed run returns its stored failure.
        if not (failure.get("failed_operation") == "temporal_footprint" and us.progress.error):
            return _earth_fixed_failed_response(execution.failure, execution.run_id)
    data = us.progress.to_dict()
    if run_id:
        status = _get_footprint_preparation_status(us, str(run_id))
        if status is not None:
            data["complete"] = bool(status["complete"])
            data["error"] = status["error"]
            data["run_id"] = status["run_id"]
        else:
            data["run_id"] = run_id
    return jsonify(data)


@APP.route("/footprint")
@login_required
@_run_compute_guard("footprint")
@_serialize_point_live_state
def footprint():
    """Satellite footprint viewer - shows coverage polygons for each satellite."""
    user_id = get_user_id()
    us = get_user_state(user_id)
    execution = _bind_execution_run(us, request.args.get("run_id"), "footprint")
    # Without a run id the compute guard has already reserved this request's run.
    execution = execution or (getattr(g, "run_execution", None) if has_app_context() else None)
    if execution and execution.lifecycle_state == "failed":
        return _earth_fixed_failed_response(execution.failure, execution.run_id)
    params = _hydrate_current_custom_antenna_params(
        _resolve_custom_antenna_viewer_params(request.args),
        user_id=user_id,
    )
    _restore_new_live_run_from_request(us, "footprint")
    prepare_mode = params.get("prepare") == "1"
    footprint_run_id = str(params.get("run_id") or "")
    if prepare_mode:
        footprint_run_id = footprint_run_id or (execution.run_id if execution else uuid.uuid4().hex)
        params["run_id"] = footprint_run_id
        _register_footprint_preparation(us, footprint_run_id)

        @after_this_request
        def _publish_footprint_preparation_result(response):
            payload = response.get_json(silent=True)
            error = payload.get("error") if isinstance(payload, dict) else None
            if response.status_code >= 400 or error:
                _finish_footprint_preparation(
                    us,
                    footprint_run_id,
                    error=error or f"Preparation failed with status {response.status_code}",
                )
            else:
                _finish_footprint_preparation(us, footprint_run_id)
            return response

    def _footprint_prepare_error_response(message: str, status_code: int = 503, **extra):
        us.progress.error = message
        us.progress.complete = True
        payload = {"ready": False, "error": message, "run_id": footprint_run_id}
        payload.update(extra)
        return jsonify(payload), status_code

    def _footprint_prepare_success_response():
        if request.headers.get("X-Astra-Loading-Prepare") == "1":
            return jsonify({"ready": True, "run_id": footprint_run_id})
        # With a run_list_id the ready request gets its lists back from the run
        # record, so they stay out of this URL (a long list would exceed nginx).
        dropped = {"prepare", *RUN_LIST_FIELDS} if params.get("run_list_id") else {"prepare"}
        ready_url = "/footprint?" + urlencode(
            {key: value for key, value in {**params, "ready": "1"}.items() if key not in dropped}
        )
        return redirect(ready_url)

    # Check for replay mode FIRST (before ready check)
    if params.get("replay_mode") == "1":
        if not us.precomputed_footprints:
            return "No footprint replay data loaded. Please load a project with recorded footprint session first.", 400

        step_s = us.cached_footprint_polling_interval
        epoch_iso = us.footprint_replay_epoch.isoformat() if us.footprint_replay_epoch else None

        return render_template(
            "footprint_viewer.html",
            config={**us.footprint_rf_params, "step_s": step_s},
            cesium_token=_current_cesium_token(),
            cesium_base_url="/cesium/",
            const_mode="replay",
            constellation_name="Footprint Replay",
            refresh_sec=step_s,
            duration_h=0,
            num_timesteps=len(us.precomputed_footprints),
            rx_power_threshold_dbm=us.footprint_rx_power_threshold,
            epoch_iso=epoch_iso,
            attribution_context=_build_attribution_context(us.footprint_rf_params, "replay"),
        )

    # Check for ready mode (data already prepared)
    if params.get("ready") == "1":
        prepared, ready_error = _get_prepared_run(
            us.progress.prepared_footprint_by_run,
            footprint_run_id,
            params,
            "footprint",
        )
        if ready_error is not None:
            return ready_error
        config = dict(prepared["config"])
        is_multibeam = bool(config.get("multibeam", False))
        us.precomputed_footprints = copy.deepcopy(prepared.get("footprints", []))
        us.footprint_rx_power_threshold = prepared.get("rx_power_threshold_dbm", us.footprint_rx_power_threshold)
        return render_template(
            "footprint_viewer.html",
            config=config,
            cesium_token=_current_cesium_token(),
            cesium_base_url="/cesium/",
            const_mode=config.get("const_mode", "synthetic"),
            constellation_name=config.get("constellation_name", "Constellation"),
            refresh_sec=config.get("refresh_sec", 5),
            duration_h=config.get("duration_h", 0.25),
            num_timesteps=len(us.precomputed_footprints),
            rx_power_threshold_dbm=us.footprint_rx_power_threshold,
            multibeam=is_multibeam,
            attribution_context=_build_attribution_context(config, config.get("const_mode", "synthetic")),
        )

    # Check for prepare mode
    if params.get("prepare") != "1":
        # Redirect to loading page
        return redirect("/footprint_loading?" + request.query_string.decode())

    # Parse parameters
    const_mode = params.get("const_mode", "synthetic")
    if const_mode == "fixed":
        fixed_satellite_error = _validate_fixed_satellite_params(params)
        if fixed_satellite_error:
            us.progress.error = fixed_satellite_error
            us.progress.complete = True
            return jsonify({"error": fixed_satellite_error}), 400
    us.progress.reset()
    us.engine_cancel_event.clear()
    print(f"[DEBUG] /footprint prepare: const_mode={const_mode}", flush=True)
    us.progress.add_message("[Footprint] Initializing...")

    # RF parameters
    invalid_rf_response = _reject_invalid_cn_rf_inputs(params)
    if invalid_rf_response is not None:
        return invalid_rf_response
    rf = parse_rf_params(params)
    if not USE_ENGINE_HTTP:
        return jsonify({"error": "Radio engine HTTP routing is disabled", "detail": "Set USE_ENGINE_HTTP=1"}), 503
    rf_params = {
        "eirp_dbw": rf["eirp_dbw"],
        "rx_gain_dbi": rf["rx_gain_dbi"],
        "freq_hz": rf["freq_hz"],
        "antenna_model": rf["antenna_model"],
        "custom_antenna": rf["custom_antenna"],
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
        "system_noise_temp_k": rf["system_noise_temp_k"],
        "bandwidth_hz": rf["bandwidth_hz"],
        "rf_schema_version": rf["rf_schema_version"],
        "clutter_mode": rf["clutter_mode"],
        "clutter_percentile": rf["clutter_percentile"],
        "digital_link": rf["digital_link"],
        "mcs_selection": rf["mcs_selection"],
        "modulation": rf["modulation"],
        "code_rate": rf["code_rate"],
        "shannon_attenuation_factor": rf["shannon_attenuation_factor"],
        "overhead_percent": rf["overhead_percent"],
        "compute_pfd": rf["compute_pfd"],
        "pfd_limit_band": rf["pfd_limit_band"],
        "pfd_ref_bw_hz": rf["pfd_ref_bw_hz"],
        "pfd_l0_dbw_m2": rf["pfd_l0_dbw_m2"],
        "pfd_l25_dbw_m2": rf["pfd_l25_dbw_m2"],
    }

    # Footprint specific
    rx_threshold_explicit = _footprint_threshold_is_explicit(params)
    default_rx_threshold_dbm = _footprint_threshold_default_dbm(const_mode)
    rx_power_threshold_dbm = (
        _get_float(params, "rx_power_threshold_dbm", default_rx_threshold_dbm)
        if rx_threshold_explicit
        else default_rx_threshold_dbm
    )
    us.footprint_rx_power_threshold = rx_power_threshold_dbm
    us.footprint_rf_params = rf_params
    footprint_include_cn_columns = const_mode == "geo" and _get_str(params, "multibeam_enabled", "0") == "1"

    def progress_cb(msg, pct=None):
        """Progress callback that updates both console and browser."""
        us.progress.add_message(f"[Footprint] {msg}")

    # Build constellation based on mode
    new_live_payload = None
    if const_mode == "live":
        # Live mode
        us.progress.add_message("[Footprint] Fetching live satellite TLEs...")

        category_id = int(params.get("live_constellation", 52))
        max_sats = int(params.get("max_sats", 100))
        tle_source = params.get("tle_source", "celestrak")
        recording_duration_h = _get_float(
            params,
            "live_recording_duration_h",
            LIVE_RECORDING_DURATION_DEFAULT_H,
            min_val=LIVE_RECORDING_DURATION_MIN_H,
            max_val=LIVE_RECORDING_DURATION_MAX_H,
        )
        live_source = str(params.get("live_source") or "category")
        if live_source in {"tle_list", "ids_names"}:
            try:
                new_live_payload = _load_new_live_payload(params)
                max_sats = len(new_live_payload.get("satellites", []))
                tle_source = new_live_payload.get("provider") or "user_tle"
            except Exception as e:
                return _footprint_prepare_error_response(str(e), 400)

        # Check for saved TLEs
        use_saved_tles = params.get("use_saved_tles") == "1" and us.saved_project_tles and new_live_payload is None
        if use_saved_tles:
            saved_category_id = us.saved_project_tles.get("category_id")
            saved_tle_source = us.saved_project_tles.get("tle_source")
            if (
                saved_category_id is None
                or int(saved_category_id) != int(category_id)
                or (saved_tle_source and saved_tle_source != tle_source)
            ):
                APP.logger.info(
                    "Ignoring saved TLEs for category/source %s/%s; selected %s/%s",
                    saved_category_id,
                    saved_tle_source,
                    category_id,
                    tle_source,
                )
                use_saved_tles = False
        # This run's TLEs are exactly the ones it starts from below, never a
        # copy an earlier run left in the state (R7-01).
        us.session_tles = None
        if new_live_payload is not None:
            tles = list(new_live_payload.get("satellites", []))
            us.session_tles = _preloaded_session_tles(tles, _live_payload_tles_origin(new_live_payload, live_source))
            us.constellation_epoch = _resolve_scenario_epoch(params, new_live_payload)
            us.using_saved_epoch = True
            constellation_name = "User TLEs" if live_source == "tle_list" else "Selected satellites"
        elif use_saved_tles and us.saved_project_tles:
            tles = list(us.saved_project_tles.get("satellites", []))
            us.session_tles = _preloaded_session_tles(tles, _saved_project_tles_origin(us.saved_project_tles))
            us.constellation_epoch = _resolve_scenario_epoch(
                params, saved_tles=us.saved_project_tles, is_saved_replay=True
            )
            us.using_saved_epoch = True
            constellation_name = f"Saved TLEs ({len(tles)} sats)"
        else:
            # Fetch TLEs via CONST engine
            us.using_saved_epoch = False
            us.progress.add_message("[Footprint] Fetching TLEs from constellation engine...")
            tles = _constellation_fetch_tles_http(category_id, max_sats, tle_source)
            if tles is None:
                if not is_constellation_available():
                    us.progress.error = (
                        f"Constellation engine not reachable at {CONSTELLATION_ENGINE_URL}. Ensure it is running."
                    )
                else:
                    us.progress.error = (
                        f"TLE fetch failed for category {category_id} via {tle_source}. "
                        "CelesTrak/provider may be temporarily unavailable"
                    )
                return _footprint_prepare_error_response(us.progress.error, 503)

            us.constellation_epoch = _dt.datetime.now(_dt.timezone.utc)
            constellation_name = f"Live ({len(tles)} sats)"

            # Store for reproducibility
            us.session_tles = {
                "captured_at": us.constellation_epoch.isoformat(),
                "source": tle_source,
                "category_id": category_id,
                "satellites": tles,
            }

        # Initialize live session
        us.footprint_session_active = True
        us.footprint_session_start = _dt.datetime.now(_dt.timezone.utc)
        us.footprint_session_duration = recording_duration_h * 3600
        us.sim_start_time = us.constellation_epoch

        # Initialize footprint replay accumulator
        us.live_footprint_timesteps = []
        us.cached_footprint_polling_interval = _get_int(
            params,
            "polling_interval_s",
            LIVE_POLL_INTERVAL_DEFAULT_S,
            min_val=LIVE_POLL_INTERVAL_MIN_S,
            max_val=LIVE_POLL_INTERVAL_MAX_S,
        )
        us.footprint_replay_epoch = us.constellation_epoch

        # Propagate satellites to current time
        now = us.constellation_epoch if us.using_saved_epoch else _dt.datetime.now(_dt.timezone.utc)
        satellites = []
        for tle in tles:
            satrec = Satrec.twoline2rv(tle["line1"], tle["line2"])
            jd, fr = jday(now.year, now.month, now.day, now.hour, now.minute, now.second + now.microsecond / 1e6)
            error, r, v = satrec.sgp4(jd, fr)
            if error == 0:
                # Earth-relative ECEF state, km and km/s (Issue #19).
                r_ecef, v_ecef = _teme_state_to_ecef(r, v, jd + fr)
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

        us.constellation_sats = satellites
        if not satellites:
            us.progress.error = (
                f"No satellites could be propagated for live footprint category {category_id}. "
                "The TLE set may be empty/invalid or outside the requested epoch."
            )
            return _footprint_prepare_error_response(us.progress.error, 400)

        if not rx_threshold_explicit:
            rx_power_threshold_dbm = _footprint_threshold_default_dbm(const_mode, satellites)
            us.footprint_rx_power_threshold = rx_power_threshold_dbm

        # Compute initial footprints
        us.progress.add_message("[Footprint] Computing initial footprints...")
        timestamp_iso = now.isoformat()
        _fp_result = _radio_footprint_http(
            satellites,
            rf_params,
            rx_power_threshold_dbm,
            timestamp_iso,
            progress_cb=progress_cb,
            cancel_event=us.engine_cancel_event,
            owned_job_ids=us.radio_engine_jobs,
        )
        if "error" in _fp_result:
            return jsonify({"error": _fp_result["error"], "detail": _fp_result.get("detail", "")}), 503
        footprints = _fp_result["footprints"]
        if footprint_include_cn_columns:
            _attach_footprint_cn_metrics(footprints, rf_params)
        warning = _footprint_no_coverage_warning(footprints, rx_power_threshold_dbm, single_timestep=True)
        if warning:
            us.progress.add_message(f"[Footprint] Warning: {warning}")
        us.footprint_last_warning = _footprint_warning_key(footprints, rx_power_threshold_dbm)

        # Store for initial display
        us.precomputed_footprints = [
            {
                "timestamp": timestamp_iso,
                "footprints": footprints,
                "satellites": [
                    {"id": s["id"], "name": s["name"], "lat": s["lat"], "lon": s["lon"], "alt_km": s["alt_km"]}
                    for s in satellites
                ],
                "footprint_warning": warning,
            }
        ]

        # Write initial CSV
        _write_footprint_csv(
            footprints,
            timestamp_iso,
            mode="w",
            output_dir=resolve_output_dir(),
            include_cn_columns=footprint_include_cn_columns,
        )

        us.cached_rf_params = {
            **rf_params,
            "const_mode": const_mode,
            "constellation_name": constellation_name,
            "refresh_sec": us.cached_footprint_polling_interval,
            "duration_h": recording_duration_h,
            "tle_source": tle_source,
            "footprint_include_cn_columns": footprint_include_cn_columns,
            "footprint_warning": warning,
        }

    else:
        # Synthetic/Fixed/GEO mode - pre-compute all timesteps
        geo_footprint_producer = const_mode == "geo" and params.get("geo_source", "manual") in ("manual", "preset")
        geo_timing_error = None
        if geo_footprint_producer:
            try:
                duration_h, step_s = _geo_footprint_timing(params)
            except GeoFootprintStateError as exc:
                if params.get("geo_source", "manual") == "manual" and _get_str(params, "multibeam_enabled", "0") == "1":
                    # The legacy multi-beam branch is one instant and uses neither value (spec D-D);
                    # a beam-less multi-beam run reaches the ordinary timeline, which refuses it below.
                    geo_timing_error = exc
                    duration_h, step_s = 0.25, 30.0
                else:
                    return _footprint_prepare_error_response(str(exc), exc.status_code)
        else:
            duration_h = float(params.get("footprint_duration_h", 0.25))
            step_s = float(params.get("footprint_step_s", 30))

        # Shared state for modes that propagate orbits (synthetic, GEO live)
        const_data = {"timesteps": []}
        sat_data = None
        attribution_tle_source = None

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
            us.constellation_epoch = _dt.datetime.now(_dt.timezone.utc)

        elif const_mode == "geo":
            # GEO satellites
            geo_source = params.get("geo_source", "manual")
            us.progress.add_message("[Footprint] Building GEO constellation...")

            if geo_source == "manual":
                geo_json = params.get("geo_satellites_json", "[]")
                geo_sats = json.loads(geo_json) if geo_json else []
                multibeam_beams_for_repair = (
                    _parse_multibeam_beams(params) if _get_str(params, "multibeam_enabled", "0") == "1" else []
                )
                if multibeam_beams_for_repair:
                    geo_sats = _repair_geo_satellite_names_for_multibeam(geo_sats, multibeam_beams_for_repair)
            elif geo_source == "preset":
                preset_key = params.get("geo_preset", "india_insat")
                preset = GEO_PRESETS.get(preset_key, {})
                geo_sats = preset.get("satellites", [])
            elif geo_source == "live":
                geo_category_id = _get_int(params, "geo_category", 100)
                max_geo_sats = _get_int(params, "max_geo_sats", 50, min_val=1, max_val=200)
                us.progress.add_message(f"[Footprint] Fetching live GEO TLEs (category {geo_category_id})...")
                try:
                    _live_result = _constellation_live_build_http(
                        category_id=geo_category_id,
                        max_sats=max_geo_sats,
                        duration_h=duration_h,
                        step_s=step_s,
                        epoch_iso=_dt.datetime.now(_dt.timezone.utc).isoformat(),
                        tle_source="celestrak",
                        progress_cb=lambda msg: us.progress.add_message(msg),
                    )
                    if _live_result is None:
                        raise RuntimeError("Constellation engine unavailable (USE_ENGINE_HTTP=1 required)")
                    sat_data = _live_result.get("sat_payload") or _live_result.get("sat_data") or []
                    geo_sats = []  # Skip manual satellite building below
                    constellation_name = f"GEO Live ({len(sat_data)} sats)"
                    us.constellation_epoch = _dt.datetime.now(_dt.timezone.utc)
                    attribution_tle_source = "celestrak"
                except Exception as e:
                    return _footprint_prepare_error_response(f"Failed to fetch GEO TLEs: {e}", 503)
            else:
                geo_sats = []

            geo_errors = validate_geo_satellite_definitions(geo_sats)
            if geo_errors:
                return _footprint_prepare_error_response(
                    geo_errors[0],
                    400,
                    validation_errors=geo_errors,
                )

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
                # One whole-second UTC start for the engine request and every tick label.
                epoch_raw = _get_str(params, "epoch", "")
                try:
                    start_dt = (
                        _dt.datetime.fromisoformat(epoch_raw.replace("Z", "+00:00"))
                        if epoch_raw
                        else _dt.datetime.now(_dt.timezone.utc)
                    )
                except ValueError:
                    start_dt = _dt.datetime.now(_dt.timezone.utc)
                us.constellation_epoch = _to_utc(start_dt).replace(microsecond=0)

            # --- Multibeam footprint branch (GEO + manual only) ---
            multibeam_enabled = False
            multibeam_beams = []
            if geo_source == "manual":
                multibeam_enabled = _get_str(params, "multibeam_enabled", "0") == "1"
                if multibeam_enabled:
                    multibeam_beams = _parse_multibeam_beams(params)

            if multibeam_enabled and multibeam_beams and satellites:
                multibeam_bandwidth_mhz = _get_float(
                    params, "multibeam_bandwidth_mhz", 500.0, min_val=1.0, max_val=10000.0
                )
                freq_reuse_factor = _get_int(params, "freq_reuse_factor", 3, min_val=1, max_val=4)
                cinr_floor_db = _get_float(params, "cinr_floor_db", -5.0, min_val=-60.0, max_val=0.0)

                # Use first GEO satellite for multibeam
                sat = satellites[0]
                footprint_min_el_deg = 5.0  # Footprint keeps its fixed mask (spec §3.6)
                # The canonical id of the first satellite, for the CSV copies only (spec §5.11).
                try:
                    multibeam_sat_id = canonical_coverage_sat_id(geo_sats[0], source="geo", slot_index=0, order_index=0)
                except ValueError as exc:
                    return _footprint_prepare_error_response(f"Invalid satellite id: {exc}", 400)
                sat_lat_mb = sat["lat"]
                sat_lon_mb = sat["lon"]
                sat_alt_mb = sat["alt_km"]
                timestamp_iso = us.constellation_epoch.isoformat()

                # 1. Compute per-beam footprint contours
                us.progress.add_message(f"[Footprint] Computing multibeam footprints ({len(multibeam_beams)} beams)...")
                _mb_sat = [{"lat": sat_lat_mb, "lon": sat_lon_mb, "alt_km": sat_alt_mb}]
                _mb_result = _radio_footprint_http(
                    _mb_sat,
                    rf_params,
                    rx_power_threshold_dbm,
                    timestamp_iso,
                    beams=multibeam_beams,
                    progress_cb=progress_cb,
                    cancel_event=us.engine_cancel_event,
                    owned_job_ids=us.radio_engine_jobs,
                )
                if "error" in _mb_result:
                    return jsonify({"error": _mb_result["error"], "detail": _mb_result.get("detail", "")}), 503
                beam_footprints = _mb_result["footprints"]
                multibeam_clutter_tally = ClutterTally.from_dict(_mb_result.get("clutter_counts"))
                multibeam_clutter = _mb_result.get("clutter")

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
                        max(-90.0, min(all_lats) - padding),
                        max(all_lons) + padding,
                        min(90.0, max(all_lats) + padding),
                    )

                    # 3. Compute CINR overlay
                    us.progress.add_message("[Footprint] Computing CINR overlay...")
                    from multibeam_cinr_client import compute_multibeam_cinr_grid as _compute_cinr_fp

                    _http_cinr_fp = _radio_multibeam_cinr_http(
                        sat_lat=sat_lat_mb,
                        sat_lon=sat_lon_mb,
                        sat_alt_km=sat_alt_mb,
                        beams=multibeam_beams,
                        rf_params=rf_params,
                        freq_reuse_factor=freq_reuse_factor,
                        bandwidth_mhz=multibeam_bandwidth_mhz,
                        system_noise_temp_k=rf_params.get("system_noise_temp_k", 290.0),
                        bandwidth_hz=rf_params.get("bandwidth_hz"),
                        bbox=bbox,
                        step_km=25.0,
                        eirp_dbw=rf_params.get("eirp_dbw", 70.0),
                        rx_gain_dbi=rf_params.get("rx_gain_dbi", 0.0),
                        beamwidth_deg=rf_params.get("beamwidth_deg", 4.5),
                        freq_hz=rf_params.get("freq_hz", 12e9),
                        antenna_model=rf_params.get("antenna_model", "gaussian"),
                        custom_antenna=rf_params.get("custom_antenna"),
                        min_el_deg=footprint_min_el_deg,
                        cancel_event=us.engine_cancel_event,
                        owned_job_ids=us.radio_engine_jobs,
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
                        progress_callback=lambda pct: us.progress.add_message(f"[Footprint] CINR: {pct}%"),
                    )
                    if _http_cinr_fp is not None:
                        cinr_grid, cinr_bounds = _http_cinr_fp
                        multibeam_clutter_tally.merge(
                            ClutterTally.from_dict(getattr(_http_cinr_fp, "clutter_counts", None))
                        )
                    else:
                        cinr_grid, cinr_bounds = _compute_cinr_fp(
                            sat_lat_mb,
                            sat_lon_mb,
                            sat_alt_mb,
                            multibeam_beams,
                            freq_reuse_factor=freq_reuse_factor,
                            bandwidth_mhz=multibeam_bandwidth_mhz,
                            system_noise_temp_k=rf_params.get("system_noise_temp_k", 290.0),
                            bandwidth_hz=rf_params.get("bandwidth_hz"),
                            digital_link=rf_params.get("digital_link", False),
                            mcs_selection=rf_params.get("mcs_selection", "fixed"),
                            modulation=rf_params.get("modulation", "QPSK"),
                            code_rate=rf_params.get("code_rate", 1.0),
                            shannon_attenuation_factor=rf_params.get("shannon_attenuation_factor", 0.6),
                            overhead_percent=rf_params.get("overhead_percent", 0.0),
                            bbox=bbox,
                            step_km=25.0,
                            eirp_dbw=rf_params.get("eirp_dbw", 70.0),
                            rx_gain_dbi=rf_params.get("rx_gain_dbi", 0.0),
                            beamwidth_deg=rf_params.get("beamwidth_deg", 4.5),
                            freq_hz=rf_params.get("freq_hz", 12e9),
                            antenna_model=rf_params.get("antenna_model", "gaussian"),
                            min_el_deg=footprint_min_el_deg,
                            clutter_mode=rf_params.get("clutter_mode", CLUTTER_MODE_DISABLED),
                            clutter_percentile=rf_params.get("clutter_percentile"),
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
                            progress_callback=lambda pct: us.progress.add_message(f"[Footprint] CINR: {pct}%"),
                        )

                if multibeam_clutter_tally.total or multibeam_clutter_tally.data_unavailable:
                    multibeam_clutter = _run_clutter_envelope_from_tally(
                        rf_params.get("clutter_mode", CLUTTER_MODE_DISABLED),
                        rf_params.get("clutter_percentile"),
                        rf_params.get("freq_hz", 0.0),
                        multibeam_clutter_tally,
                    )

                # 4. Write multibeam_footprint.csv
                us.progress.add_message("[Footprint] Writing multibeam_footprint.csv...")
                from csv_writers import write_multibeam_footprint_csv

                out_dir = resolve_output_dir()
                write_multibeam_footprint_csv(
                    beam_footprints,
                    {"lat": sat_lat_mb, "lon": sat_lon_mb, "alt_km": sat_alt_mb},
                    rx_power_threshold_dbm,
                    REPO_ROOT / "multibeam_footprint.csv",
                    output_dir=out_dir,
                )
                # Save Project copies a run's exports from its run folder only.
                if footprint_run_id and out_dir is not None and (Path(out_dir) / "multibeam_footprint.csv").is_file():
                    _publish_prepared_exports_to_run(footprint_run_id, "multibeam_footprint.csv")

                # 4b. Write the per-grid-point CINR data to coverage_grid.csv (spec of
                # 20 Nov 2026): writer copies of the engine points; cinr_grid stays as it
                # is for the viewer. This run replaces Current's coverage_grid.csv.
                if cinr_grid:
                    us.progress.add_message("[Footprint] Writing coverage_grid.csv...")
                    write_coverage_grid_csv(
                        [
                            {
                                "time_iso": timestamp_iso,
                                "grid": build_multibeam_coverage_points(
                                    cinr_grid,
                                    sat_id=multibeam_sat_id,
                                    sat_name=sat.get("name") or multibeam_sat_id,
                                    sat=sat,
                                    min_el_deg=footprint_min_el_deg,
                                    additional_losses_db=float(rf_params.get("additional_losses_db", 0.0) or 0.0),
                                    polarization_loss_db=float(rf_params.get("polarization_loss_db", 0.0) or 0.0),
                                ),
                            }
                        ],
                        REPO_ROOT / "coverage_grid.csv",
                        include_doppler=True,
                        include_multibeam=True,
                        output_dir=out_dir,
                        clutter=multibeam_clutter
                        or _run_clutter_envelope_from_tally(
                            rf_params.get("clutter_mode", CLUTTER_MODE_DISABLED),
                            rf_params.get("clutter_percentile"),
                            rf_params.get("freq_hz", 0.0),
                            multibeam_clutter_tally,
                        ),
                    )
                    # The footprint viewer's CINR links carry this run's id, and
                    # /coverage_log offers no Current fallback once one is supplied, so
                    # the export has to be published where the viewer will look.
                    _publish_prepared_exports_to_run(footprint_run_id, "coverage_grid.csv")

                # 5. Store data in dedicated global
                viewer_satellites = [
                    {
                        "id": item["id"],
                        "name": item["name"],
                        "lat": item["lat"],
                        "lon": item["lon"],
                        "alt_km": item["alt_km"],
                    }
                    for item in satellites
                ]
                us.multibeam_footprint_data = {
                    "beam_footprints": beam_footprints,
                    "cinr_grid": cinr_grid,
                    "cinr_bounds": cinr_bounds,
                    "multibeam_config": {
                        "satellite_name": sat.get("name") or sat.get("id") or "GEO-1",
                        "satellite_id": sat.get("id") or sat.get("name") or "GEO-1",
                        "beams": multibeam_beams,
                        "freq_reuse_factor": freq_reuse_factor,
                        "bandwidth_mhz": multibeam_bandwidth_mhz,
                        "cinr_floor_db": cinr_floor_db,
                    },
                    "satellites": viewer_satellites,
                    "clutter": multibeam_clutter
                    or _run_clutter_envelope_from_tally(
                        rf_params.get("clutter_mode", CLUTTER_MODE_DISABLED),
                        rf_params.get("clutter_percentile"),
                        rf_params.get("freq_hz", 0.0),
                        ClutterTally(),
                    ),
                }

                # 6. Create single-timestep entry for the viewer
                us.precomputed_footprints = [
                    {
                        "timestamp": timestamp_iso,
                        "footprints": [],  # Multibeam uses beam_footprints instead
                        "satellites": viewer_satellites,
                        "multibeam": True,
                        "beam_footprints": beam_footprints,
                        "clutter": multibeam_clutter,
                        "clutter_counts": multibeam_clutter_tally.to_dict(),
                    }
                ]

                us.sim_start_time = us.constellation_epoch
                us.constellation_sats = satellites

                us.cached_rf_params = {
                    **rf_params,
                    "const_mode": const_mode,
                    "constellation_name": constellation_name,
                    "refresh_sec": 5,
                    "duration_h": duration_h,
                    "step_s": step_s,
                    "multibeam": True,
                    "tle_source": attribution_tle_source,
                    "clutter": us.multibeam_footprint_data["clutter"],
                }

                us.progress.add_message(f"[Footprint] Multibeam complete - {len(beam_footprints)} beam footprints")
                us.progress.complete = True
                _store_prepared_run(
                    us,
                    us.progress.prepared_footprint_by_run,
                    footprint_run_id,
                    params,
                    "footprint",
                    {
                        "config": {**us.cached_rf_params, **us.multibeam_footprint_data},
                        "footprints": copy.deepcopy(us.precomputed_footprints),
                        "rx_power_threshold_dbm": rx_power_threshold_dbm,
                    },
                )
                return _footprint_prepare_success_response()

            if geo_footprint_producer:
                if geo_timing_error is not None:
                    return _footprint_prepare_error_response(str(geo_timing_error), geo_timing_error.status_code)
                # Propagated GEO/IGSO states for the whole run (A0 plan §7.7 item 3).
                us.progress.add_message("[Footprint] Propagating GEO/IGSO satellites for the run...")
                try:
                    timeline = _geo_footprint_timeline(geo_sats, us.constellation_epoch, duration_h, step_s)
                except GeoFootprintStateError as exc:
                    return _footprint_prepare_error_response(str(exc), exc.status_code)
                const_data["timesteps"] = [{"satellites": tick} for tick in timeline]
                satellites = [dict(s) for s in timeline[0]]

        else:
            # Synthetic constellation
            num_planes = _get_int(params, "num_planes", 6, min_val=1, max_val=5000)
            sats_per_plane = _get_int(params, "sats_per_plane", 11, min_val=1, max_val=5000)
            total_sat_error = _total_satellite_count_error(num_planes * sats_per_plane)
            if total_sat_error:
                return jsonify({"error": total_sat_error}), 400
            alt_km = _get_float(params, "altitude_km", 550.0, min_val=100.0, max_val=36000.0)
            inc_deg = _get_float(params, "inclination_deg", 53.0)
            raan_spacing = _get_float(params, "raan_spacing", 0.0, min_val=0.0, max_val=360.0)
            phase_offset = _get_float(params, "phase_offset", 0.0)
            pattern = _get_str(params, "constellation_pattern", "delta")

            epoch_str = params.get("epoch", "")
            if epoch_str:
                us.constellation_epoch = _dt.datetime.fromisoformat(epoch_str.replace("Z", "+00:00"))
            else:
                us.constellation_epoch = _dt.datetime.now(_dt.timezone.utc)

            # Build constellation
            us.progress.add_message("[Footprint] Building synthetic constellation...")
            _result = _constellation_build_http(
                planes=num_planes,
                sats_per_plane=sats_per_plane,
                alt_km=alt_km,
                inc_deg=inc_deg,
                raan_spacing_deg=raan_spacing,
                phase_spacing_deg=phase_offset,
                duration_h=duration_h,
                step_s=step_s,
                epoch_iso=us.constellation_epoch.isoformat(),
                pattern=pattern,
            )
            if _result is None:
                return jsonify({"error": "Constellation engine unavailable (USE_ENGINE_HTTP=1 required)"}), 503
            sat_data = _result.get("sat_payload") or _result.get("sat_data") or []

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

        us.sim_start_time = us.constellation_epoch
        us.constellation_sats = satellites
        if not rx_threshold_explicit:
            rx_power_threshold_dbm = _footprint_threshold_default_dbm(const_mode, satellites)
            us.footprint_rx_power_threshold = rx_power_threshold_dbm

        # Pre-compute footprints for all timesteps
        us.precomputed_footprints = []
        num_timesteps = _footprint_tick_count(duration_h, step_s)
        num_sats = len(satellites)
        us.progress.add_message(f"[Footprint] Pre-computing {num_timesteps} timesteps for {num_sats} satellites...")
        if num_sats == 0:
            us.progress.error = (
                f"No satellites available for {constellation_name}; cannot compute satellite footprints."
            )
            return _footprint_prepare_error_response(us.progress.error, 400)

        try:
            default_workers = min(16, max(4, (os.cpu_count() or 4)))
            configured_workers = int(os.environ.get("FOOTPRINT_ENGINE_WORKERS", str(default_workers)))
        except ValueError:
            configured_workers = min(16, max(4, (os.cpu_count() or 4)))
        max_workers = max(1, min(num_timesteps, configured_workers))
        completed = 0
        completed_lock = threading.Lock()
        us.progress.add_message("[Footprint] Computing footprints with parallel worker(s)...")

        def _compute_footprint_timestep(ts_idx: int) -> tuple[int, dict]:
            sim_time = us.constellation_epoch + _dt.timedelta(seconds=ts_idx * step_s)
            timestamp_iso = sim_time.isoformat()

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

            _fp_result = _radio_footprint_http(
                current_sats,
                rf_params,
                rx_power_threshold_dbm,
                timestamp_iso,
                progress_cb=progress_cb,
                cancel_event=us.engine_cancel_event,
                owned_job_ids=us.radio_engine_jobs,
            )
            if "error" in _fp_result:
                raise RuntimeError(f"{_fp_result['error']}: {_fp_result.get('detail', '')}")
            footprints = _fp_result["footprints"]
            if footprint_include_cn_columns:
                _attach_footprint_cn_metrics(footprints, rf_params)

            return ts_idx, {
                "timestamp": timestamp_iso,
                "footprints": footprints,
                "satellites": current_sats,
                "clutter": _fp_result.get("clutter"),
                "clutter_counts": _fp_result.get("clutter_counts"),
            }

        timestep_results: list[dict | None] = [None] * num_timesteps
        try:
            with _cf.ThreadPoolExecutor(max_workers=max_workers) as pool:
                future_to_index = {pool.submit(_compute_footprint_timestep, i): i for i in range(num_timesteps)}
                for future in _cf.as_completed(future_to_index):
                    try:
                        ts_idx, timestep = future.result()
                    except Exception as exc:
                        raise _settle_timestep_failure(future_to_index, timestep_results, future_to_index[future], exc)
                    timestep_results[ts_idx] = timestep
                    with completed_lock:
                        completed += 1
                        pct = int(100 * completed / num_timesteps)
                    if (
                        num_timesteps <= 20
                        or completed % max(1, num_timesteps // 10) == 0
                        or completed == num_timesteps
                    ):
                        us.progress.add_message(f"[Footprint] Computing timestep {completed}/{num_timesteps}... {pct}%")
        except (RfParamParseError, RadioValidationError):
            raise
        except Exception as e:
            # REV4-05: the run fails at the failing timestep and the timesteps
            # finished before it stay readable through /footprint_timestep. The
            # response and the loading page's message are unchanged: the progress
            # error is set before the failure is recorded, and /footprint_progress
            # keeps reporting it.
            us.precomputed_footprints = list(getattr(e, "completed_timesteps", None) or [])
            error_response = _footprint_prepare_error_response(f"Failed to compute footprints: {e}", 500)
            if execution is not None and execution.run_id == footprint_run_id:
                _record_run_failure(execution, e, "footprint", us)
            return error_response

        us.precomputed_footprints = [ts for ts in timestep_results if ts is not None]
        warning = _footprint_timesteps_no_coverage_warning(us.precomputed_footprints, rx_power_threshold_dbm)
        if warning:
            us.progress.add_message(f"[Footprint] Warning: {warning}")

        footprint_tally = ClutterTally()
        for timestep in us.precomputed_footprints:
            footprint_tally.merge(ClutterTally.from_dict(timestep.get("clutter_counts")))
        footprint_clutter = _run_clutter_envelope_from_tally(
            rf_params.get("clutter_mode", CLUTTER_MODE_DISABLED),
            rf_params.get("clutter_percentile"),
            rf_params.get("freq_hz", 0.0),
            footprint_tally,
        )

        # Write CSV
        us.progress.add_message("[Footprint] Writing satellite_footprint.csv...")
        _write_all_footprints_csv(
            us.precomputed_footprints,
            output_dir=resolve_output_dir(),
            include_cn_columns=footprint_include_cn_columns,
        )
        footprint_run_dir = resolve_run_output_dir(footprint_run_id, create=False) if footprint_run_id else None
        if const_mode != "live" and footprint_run_dir is not None:
            # The run-scoped download and Save Project read only the run folder.
            # A non-live run's export is complete here, so it is written there
            # too (a live run's polls append to its run folder themselves).
            _write_all_footprints_csv(
                us.precomputed_footprints,
                output_dir=footprint_run_dir,
                include_cn_columns=footprint_include_cn_columns,
            )

        us.cached_rf_params = {
            **rf_params,
            "const_mode": const_mode,
            "constellation_name": constellation_name,
            "refresh_sec": 5,
            "duration_h": duration_h,
            "step_s": step_s,
            "tle_source": attribution_tle_source,
            "footprint_include_cn_columns": footprint_include_cn_columns,
            "clutter": footprint_clutter,
            "footprint_warning": warning,
        }

    num_sats = len(us.constellation_sats) if us.constellation_sats else 0
    num_ts = len(us.precomputed_footprints) if us.precomputed_footprints else 0
    us.progress.add_message(f"[Footprint] Complete - {num_ts} timesteps, {num_sats} satellites ready")
    us.progress.complete = True

    _store_new_live_run(params, new_live_payload, us, "footprint", run_id=footprint_run_id)
    _store_prepared_run(
        us,
        us.progress.prepared_footprint_by_run,
        footprint_run_id,
        params,
        "footprint",
        {
            "config": {**us.cached_rf_params},
            "footprints": copy.deepcopy(us.precomputed_footprints),
            "rx_power_threshold_dbm": us.footprint_rx_power_threshold,
        },
    )
    return _footprint_prepare_success_response()


@APP.route("/footprint_poll")
@login_required
@_run_compute_guard("footprint")
@_serialize_point_live_state
def footprint_poll():
    """Poll endpoint for live footprint updates."""
    us = get_user_state()
    run_id, run = _restore_new_live_run_from_request(us, "footprint")
    if run and run.get("_lifecycle_state") == "failed":
        return _earth_fixed_failed_response(run.get("run_failure"), run_id)

    if not USE_ENGINE_HTTP:
        return jsonify({"error": "Radio engine HTTP routing is disabled", "detail": "Set USE_ENGINE_HTTP=1"}), 503

    # Check session status
    if not us.footprint_session_active:
        return jsonify(
            {
                "session_active": False,
                "footprints": [],
                "satellites": [],
            }
        )

    # Check if session expired
    if us.footprint_session_start:
        elapsed = (_dt.datetime.now(_dt.timezone.utc) - us.footprint_session_start).total_seconds()
        if elapsed >= us.footprint_session_duration:
            us.footprint_session_active = False
            # Transfer accumulated timesteps for replay on auto-expire
            num_ts = len(us.live_footprint_timesteps)
            if num_ts > 0:
                us.precomputed_footprints = us.live_footprint_timesteps.copy()
                us.live_footprint_timesteps = []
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
        us.constellation_epoch + _dt.timedelta(seconds=elapsed)
        if us.using_saved_epoch
        else _dt.datetime.now(_dt.timezone.utc)
    )
    timestamp_iso = now.isoformat()

    satellites = []
    for sat in us.constellation_sats:
        sat_id, sat_name = _satellite_identity(sat)
        satrec = sat.get("satrec")
        if satrec:
            jd, fr = jday(now.year, now.month, now.day, now.hour, now.minute, now.second + now.microsecond / 1e6)
            error, r, v = satrec.sgp4(jd, fr)
            if error == 0:
                # Earth-relative ECEF state, km and km/s (Issue #19).
                r_ecef, v_ecef = _teme_state_to_ecef(r, v, jd + fr)
                # r_ecef is in km, _ecef_to_geodetic expects meters
                lat, lon, alt_m = _ecef_to_geodetic(r_ecef[0] * 1000, r_ecef[1] * 1000, r_ecef[2] * 1000)
                satellites.append(
                    {
                        "id": sat_id,
                        "name": sat_name,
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
                    "id": sat_id,
                    "name": sat_name,
                    "lat": sat.get("lat", 0.0),
                    "lon": sat.get("lon", 0.0),
                    "alt_km": sat.get("alt_km", 0.0),
                    "vel_x": 0.0,
                    "vel_y": 0.0,
                    "vel_z": 0.0,
                }
            )

    # Compute footprints
    _fp_result = _radio_footprint_http(
        satellites,
        us.footprint_rf_params,
        us.footprint_rx_power_threshold,
        timestamp_iso,
        cancel_event=us.engine_cancel_event,
        owned_job_ids=us.radio_engine_jobs,
    )
    if "error" in _fp_result:
        return jsonify({"error": _fp_result["error"], "detail": _fp_result.get("detail", "")}), 503
    footprints = _fp_result["footprints"]
    include_cn_columns = bool(us.cached_rf_params.get("footprint_include_cn_columns")) if us.cached_rf_params else False
    if include_cn_columns:
        _attach_footprint_cn_metrics(footprints, us.footprint_rf_params)
    warning = _footprint_no_coverage_warning(footprints, us.footprint_rx_power_threshold, single_timestep=True)
    # A live recording polls every few seconds; log the warning when what it
    # is about changes (which satellites, at which threshold), not on every
    # poll. The JSON still carries it.
    warning_key = _footprint_warning_key(footprints, us.footprint_rx_power_threshold)
    if warning and warning_key != us.footprint_last_warning:
        us.progress.add_message(f"[Footprint] Warning: {warning}")
    us.footprint_last_warning = warning_key

    poll_clutter = _fp_result.get("clutter")
    if poll_clutter is None:
        poll_clutter = _run_clutter_envelope_from_tally(
            us.footprint_rf_params.get("clutter_mode", CLUTTER_MODE_DISABLED),
            us.footprint_rf_params.get("clutter_percentile"),
            us.footprint_rf_params.get("freq_hz", 0.0),
            ClutterTally.from_dict(_fp_result.get("clutter_counts")),
        )

    # Accumulate timestep for replay
    previous_timestep_count = len(us.live_footprint_timesteps)
    us.live_footprint_timesteps.append(
        {
            "timestamp": timestamp_iso,
            "footprints": footprints,
            "satellites": satellites,
            "clutter": poll_clutter,
            "footprint_warning": warning,
        }
    )
    try:
        params_payload = _run_params_payload(run)
        if params_payload[0] is not None:
            _update_new_live_run(run_id, params_payload[0], params_payload[1], us, "footprint")
    except Exception:
        del us.live_footprint_timesteps[previous_timestep_count:]
        raise

    # Write to CSV after SQLite accepts the snapshot.
    _write_footprint_csv(
        footprints,
        timestamp_iso,
        mode="a",
        output_dir=resolve_run_output_dir(run_id),
        include_cn_columns=include_cn_columns,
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
            "session_active": us.footprint_session_active,
            "elapsed_seconds": elapsed,
            "timestamp": timestamp_iso,
            "satellites": satellites,
            "footprints": response_footprints,
            "rx_power_threshold_dbm": us.footprint_rx_power_threshold,
            "clutter": poll_clutter,
            "footprint_warning": warning,
        }
    )


@APP.route("/footprint_timestep/<int:index>")
@login_required
@_serialize_point_live_state
def footprint_timestep(index: int):
    """Return pre-computed footprint data for a specific timestep."""
    us = get_user_state()
    run_id = request.args.get("run_id")
    if run_id:
        us = _activate_execution_run(_bind_execution_run(us, run_id, "footprint"))
    run_id, run = _restore_new_live_run_from_request(us, "footprint")
    us = get_user_state()
    # Failure precedence applies only to MISSING/out-of-range work: a committed
    # earlier footprint timestep stays readable even after the run fails (same
    # rule as get_timestep); the stored failure envelope is returned only when
    # the requested index was never committed.
    run_failed = bool(run and run.get("_lifecycle_state") == "failed")
    want_timing = request.args.get("timing") == "1"
    t0 = time.perf_counter() if want_timing else None

    if not us.precomputed_footprints or index < 0 or index >= len(us.precomputed_footprints):
        if run_failed:
            return _earth_fixed_failed_response(run.get("run_failure"), run_id)
    requested_run_id = str(request.args.get("run_id") or "")
    _, live_run = _restore_new_live_run_from_request(us, "footprint")
    prepared = us.progress.prepared_footprint_by_run.get(requested_run_id) if requested_run_id else None
    # A failed run (already bound to this user above) serves the timesteps it
    # finished before the failure; later indexes returned its failure above.
    if requested_run_id and prepared is None and live_run is None and not run_failed:
        return jsonify({"error": "Unknown or expired footprint run_id"}), 410
    want_timing = request.args.get("timing") == "1"
    t0 = time.perf_counter() if want_timing else None

    timesteps = prepared.get("footprints", []) if prepared is not None else us.precomputed_footprints
    if not timesteps or index < 0 or index >= len(timesteps):
        return jsonify({"error": "Invalid timestep index"}), 404

    ts = timesteps[index]
    run_config = prepared.get("config", {}) if prepared is not None else (us.cached_rf_params or {})
    clutter = ts.get("clutter") or run_config.get("clutter")
    rx_power_threshold = (
        prepared.get("rx_power_threshold_dbm", us.footprint_rx_power_threshold)
        if prepared is not None
        else us.footprint_rx_power_threshold
    )

    # Multibeam timestep: return beam_footprints instead of regular footprints
    if ts.get("multibeam"):
        result = {
            "timestamp": ts.get("timestamp"),
            "satellites": ts.get("satellites", []),
            "footprints": [],
            "beam_footprints": ts.get("beam_footprints", []),
            "multibeam": True,
            "rx_power_threshold_dbm": rx_power_threshold,
            "clutter": clutter,
            # A live timestep records its own warning (None when covered); only
            # precomputed timesteps fall back to the run-level one.
            "footprint_warning": (
                ts["footprint_warning"] if "footprint_warning" in ts else run_config.get("footprint_warning")
            ),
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
        "rx_power_threshold_dbm": rx_power_threshold,
        "clutter": clutter,
        # A live timestep records its own warning (None when covered); only
        # precomputed timesteps fall back to the run-level one.
        "footprint_warning": ts["footprint_warning"]
        if "footprint_warning" in ts
        else run_config.get("footprint_warning"),
    }
    if want_timing:
        result["_server_time_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        result["_num_footprints"] = len(response_footprints)
    return fast_json_response(result)


@APP.route("/stop_footprint_recording", methods=["POST"])
@login_required
@_serialize_point_live_state
def stop_footprint_recording():
    """Stop live footprint recording session."""
    us = get_user_state()
    run_id_arg = request.args.get("run_id")
    if run_id_arg:
        us = _activate_execution_run(_bind_execution_run(us, run_id_arg, "footprint"))
    run_id, run = _restore_new_live_run_from_request(us, "footprint")
    us = get_user_state()
    if run and run.get("_lifecycle_state") == "failed":
        return _earth_fixed_failed_response(run.get("run_failure"), run_id)

    elapsed_seconds = 0.0
    if us.footprint_session_start:
        elapsed_seconds = (_dt.datetime.now(_dt.timezone.utc) - us.footprint_session_start).total_seconds()

    was_active = us.footprint_session_active
    us.footprint_session_active = False

    num_timesteps = len(us.live_footprint_timesteps)

    # Persist the closed run from the still-populated buffer BEFORE clearing it;
    # _new_live_run_record reads us.live_footprint_timesteps, so closing after
    # the clear below would write an empty footprint timesteps=[] snapshot.
    params_payload = _run_params_payload(run)
    if params_payload[0] is not None:
        _close_new_live_run(run_id, params_payload[0], params_payload[1], us, "footprint")

    # Transfer accumulated timesteps for immediate replay
    if num_timesteps > 0:
        us.precomputed_footprints = us.live_footprint_timesteps.copy()
        us.live_footprint_timesteps = []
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
@login_required
def footprint_log():
    """Open the footprint CSV file in default application."""
    us = get_user_state()
    run_id = request.args.get("run_id")
    # Serve footprint CSV as downloadable attachment from user's Current/project folder or fallback
    out_dir = None
    try:
        out_dir = resolve_run_output_dir(run_id, create=False)
    except Exception:
        out_dir = None

    candidates = []
    if out_dir is not None:
        candidates.append(out_dir)
    if run_id:
        candidates = candidates[:1]
    else:
        if us.active_project_name:
            try:
                candidates.insert(0, get_project_dir(us.active_project_name, user_id=get_user_id()))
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
@login_required
def multibeam_footprint_log():
    """Open multibeam footprint CSV."""
    us = get_user_state()
    # Try user's Current/project folder first, then REPO_ROOT
    out_dir = None
    try:
        out_dir = resolve_output_dir()
    except Exception:
        out_dir = None

    candidates = []
    if out_dir is not None:
        candidates.append(out_dir)
    if us.active_project_name:
        try:
            candidates.insert(0, get_project_dir(us.active_project_name, user_id=get_user_id()))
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

    def open_browser():
        time.sleep(1.0)
        webbrowser.open(f"{url}/")

    threading.Thread(target=open_browser, daemon=True).start()
    APP.run(host="127.0.0.1", port=PORT, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
