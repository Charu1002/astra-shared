#!/usr/bin/env python3
"""
manage_server.py — NetSim Astra Management Server

Standalone Flask app (port 8500) for deploying and rolling back the main
application via git + NSSM service control.

Multi-repo support: manage_config.json can include an "extra_repos" list so
that a single Pull Latest or Rollback action operates on all three repos
(astra-ui-app, astra-radio-engine, astra-constellation-engine) together.

Must be placed OUTSIDE the application repositories.
Config: manage_config.json (beside this file)
Secrets: MANAGE_SECRET, MANAGE_KC_CLIENT_ID, MANAGE_KC_CLIENT_SECRET env vars
"""

from __future__ import annotations

import base64
import codecs
import csv
import io
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from authlib.integrations.flask_client import OAuth
from flask import (
    Flask,
    Response,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    stream_with_context,
    url_for,
)
from flask_compress import Compress
from werkzeug.middleware.proxy_fix import ProxyFix

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger(__name__)

# ── Platform constant ──────────────────────────────────────────────────────────

CREATE_NO_WINDOW: int = 0x08000000 if sys.platform == "win32" else 0

# ── Paths ──────────────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).resolve().parent

# ── Config loading (runs before Flask starts) ──────────────────────────────────


def _load_config() -> dict:
    config_path = BASE_DIR / "manage_config.json"
    if not config_path.exists():
        sys.exit(
            f"\nERROR: manage_config.json not found at {config_path}\n"
            "Run the nssm-install bat file to create it, or create it manually.\n"
            "Required keys: git_branch, service_name, repo_path, health_url\n"
        )
    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        sys.exit(f"\nERROR: manage_config.json is malformed: {exc}\n")

    required = {"git_branch", "service_name", "repo_path", "health_url"}
    missing = required - cfg.keys()
    if missing:
        sys.exit(f"\nERROR: manage_config.json is missing keys: {missing}\n")

    repo = Path(cfg["repo_path"])
    if not repo.is_absolute():
        sys.exit(f"\nERROR: repo_path must be an absolute path, got: {repo}\n")
    if not (repo / ".git").exists():
        sys.exit(f"\nERROR: repo_path does not contain a .git directory: {repo}\n")

    # Validate extra_repos entries if present
    for i, er in enumerate(cfg.get("extra_repos", [])):
        if "repo_path" not in er:
            sys.exit(f"\nERROR: extra_repos[{i}] is missing 'repo_path'\n")
        er_path = Path(er["repo_path"])
        if not er_path.is_absolute():
            sys.exit(f"\nERROR: extra_repos[{i}].repo_path must be absolute, got: {er_path}\n")
        if not (er_path / ".git").exists():
            sys.exit(f"\nERROR: extra_repos[{i}].repo_path has no .git directory: {er_path}\n")

    # Guard: manager must NOT live inside any repo it manages.
    if os.environ.get("MANAGE_DEV_BYPASS", "").strip() != "1":
        all_repo_paths = [repo] + [Path(er["repo_path"]) for er in cfg.get("extra_repos", [])]
        for rp in all_repo_paths:
            try:
                BASE_DIR.relative_to(rp)
                sys.exit(
                    f"\nERROR: Manager is running from inside the repository.\n"
                    f"  manage_server.py is at: {BASE_DIR}\n"
                    f"  repo_path is:           {rp}\n"
                    f"Move manage_server.py to a directory outside the repo (e.g. C:\\manage\\).\n"
                )
            except ValueError:
                pass

    log.info(
        "Config loaded: branch=%s service=%s repo=%s extra_repos=%d",
        cfg["git_branch"],
        cfg["service_name"],
        cfg["repo_path"],
        len(cfg.get("extra_repos", [])),
    )
    return cfg


CONFIG = _load_config()

REPO_PATH = Path(CONFIG["repo_path"])
GIT_BRANCH = CONFIG["git_branch"]
SERVICE_NAME = CONFIG["service_name"]
HEALTH_URL = CONFIG["health_url"]

# ── Multi-repo / multi-service setup ──────────────────────────────────────────
# EXTRA_REPOS: list of dicts — path (Path), service_name (str), branch (str)
# _ALL_SERVICES:   stop order  — primary UI first, then engines
# _ALL_REPO_PATHS: pull order  — engines first, primary UI last

EXTRA_REPOS: list[dict] = []
for _er in CONFIG.get("extra_repos", []):
    EXTRA_REPOS.append({
        "path":         Path(_er["repo_path"]),
        "service_name": _er.get("service_name", ""),
        "branch":       _er.get("git_branch", GIT_BRANCH),
    })

_ALL_SERVICES: list[str] = [
    s for s in [SERVICE_NAME] + [r["service_name"] for r in EXTRA_REPOS] if s
]
_ALL_REPO_PATHS: list[Path] = [r["path"] for r in EXTRA_REPOS] + [REPO_PATH]

LOCK_FILE = BASE_DIR / "deploy.lock"
LAST_GOOD_FILE = BASE_DIR / "last_good.json"
AUDIT_LOG_FILE = BASE_DIR / "manage_audit.log"

# ── Usage log (written by the UI app; read-only here) ──────────────────────────
# Single source of truth shared with the writer (astra-ui-app/usage_log.py):
# <repo_path>/logs/usage, overridable only by the shared USAGE_LOG_DIR env var.
USAGE_LOG_DIR = Path(os.environ.get("USAGE_LOG_DIR", "").strip() or (REPO_PATH / "logs" / "usage"))
USAGE_ACTIVE = USAGE_LOG_DIR / "usage_log.csv"
USAGE_PREV = USAGE_LOG_DIR / "usage_log.1.csv"
USAGE_HEADER_V1 = [
    "time", "run_id", "user_name", "constellation_type", "analysis_mode",
    "num_satellites_configured", "num_planes", "freq_ghz", "eirp_dbw",
    "bandwidth_mhz", "rx_gain_dbi", "details",
]
# v2 appends the event source and the stable subject identifier. Mirrors
# astra-ui-app/usage_log.py -- keep the two in step when the schema changes.
USAGE_HEADER_V2 = USAGE_HEADER_V1 + ["source_ip", "user_sub"]
# Reader registry: on-disk header -> version tag. Newest version = last entry.
# v1 stays registered so a rotated pre-bump file remains readable; its rows
# normalize with the new columns empty.
USAGE_KNOWN_HEADERS = {
    tuple(USAGE_HEADER_V1): ("v1", USAGE_HEADER_V1),
    tuple(USAGE_HEADER_V2): ("v2", USAGE_HEADER_V2),
}
USAGE_NEWEST_HEADER = USAGE_HEADER_V2  # header used to normalize mixed-version exports
USAGE_ROW_CAP = 5000                   # max rows returned for on-screen display
USAGE_RANGES = ("today", "7d", "30d", "3m")

GIT_EXE = os.environ.get("GIT_EXE", "git")

STOP_TIMEOUT_S = 30
START_TIMEOUT_S = 60
HEALTH_TIMEOUT_S = 10
LOCK_STALE_MIN = 10

# Realm, client and Keycloak base are configuration, not source (SEC-034,
# F-14). Hardcoding them meant a customer deployment required editing this file
# on their server, and a `git pull` from this very console reverts that edit.
# Defaults preserve the existing TETCOS deployment exactly.
KEYCLOAK_BASE = os.environ.get("KC_BASE_URL", "https://auth.netsim-astra.com/auth").rstrip("/")
KC_REALM = os.environ.get("KC_REALM", "Tetcos")
ISSUER = f"{KEYCLOAK_BASE}/realms/{KC_REALM}"

# ── Stale lock cleanup (before Flask starts) ───────────────────────────────────


def _cleanup_stale_lock() -> None:
    if LOCK_FILE.exists():
        age_min = (time.time() - LOCK_FILE.stat().st_mtime) / 60
        if age_min > LOCK_STALE_MIN:
            LOCK_FILE.unlink(missing_ok=True)
            log.warning("Removed stale deploy.lock (age %.1f min)", age_min)


_cleanup_stale_lock()

# ── Flask app ──────────────────────────────────────────────────────────────────

DEV_BYPASS = os.environ.get("MANAGE_DEV_BYPASS", "").strip() == "1"

APP = Flask(
    __name__,
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(BASE_DIR / "static"),
    static_url_path="/static",
)
Compress(APP)
APP.wsgi_app = ProxyFix(APP.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[method-assign]

_secret = os.environ.get("MANAGE_SECRET")
if not _secret:
    if not DEV_BYPASS:
        sys.exit("\nERROR: MANAGE_SECRET env var must be set in production.\n")
    _secret = "dev-insecure-secret-do-not-use-in-production"
APP.secret_key = _secret

APP.config["SESSION_COOKIE_SECURE"] = not DEV_BYPASS
APP.config["SESSION_COOKIE_HTTPONLY"] = True
APP.config["SESSION_COOKIE_SAMESITE"] = "Lax"
APP.config["PREFERRED_URL_SCHEME"] = "http" if DEV_BYPASS else "https"

# Session timeouts (SEC-013, control 1.06). The console is a separate Flask
# application with its own cookie, so satellite_planner.py's settings do not
# reach it -- it needs its own copy. Defaults match that file and the Keycloak
# realm (ssoSessionIdleTimeout 1800s, ssoSessionMaxLifespan 36000s), read from
# the same two environment variables so a host cannot configure the two halves
# of the product to disagree.
#
# The risk this closes is small and worth stating honestly: every deploy-admin
# holder also holds Administrator on the host, so a reused console session
# grants no privilege its holder did not already have. It is here because it
# costs nothing operationally -- a deploy runs inside a single request, and
# Flask refreshes the idle window on every request, so neither timer can fire
# mid-task.
MANAGE_SESSION_IDLE_MINUTES = int(os.environ.get("SESSION_IDLE_MINUTES", "30"))
MANAGE_SESSION_ABSOLUTE_HOURS = int(os.environ.get("SESSION_ABSOLUTE_HOURS", "10"))

# Idle timeout. Flask refreshes the cookie expiry on each request for a
# permanent session, so this expires only after a period of inactivity.
APP.config["PERMANENT_SESSION_LIFETIME"] = timedelta(minutes=MANAGE_SESSION_IDLE_MINUTES)
APP.config["SESSION_REFRESH_EACH_REQUEST"] = True

PORT = int(os.environ.get("MANAGE_PORT", 8500))

# ── Keycloak OIDC ──────────────────────────────────────────────────────────────

KC_CLIENT_ID = os.environ.get("MANAGE_KC_CLIENT_ID", "manage-server")
KC_CLIENT_SECRET = os.environ.get("MANAGE_KC_CLIENT_SECRET", "")

oauth = OAuth(APP)
if not DEV_BYPASS:
    if not KC_CLIENT_SECRET:
        sys.exit("\nERROR: MANAGE_KC_CLIENT_SECRET env var must be set.\n")
    oauth.register(
        name="keycloak",
        client_id=KC_CLIENT_ID,
        client_secret=KC_CLIENT_SECRET,
        server_metadata_url=f"{ISSUER}/.well-known/openid-configuration",
        client_kwargs={"scope": "openid profile email"},
    )

# ── JWT payload decoder ────────────────────────────────────────────────────────


def _jwt_payload(token_str: str) -> dict:
    """Decode JWT payload without signature verification (KC already verified it)."""
    try:
        part = token_str.split(".")[1]
        part += "=" * (4 - len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part))
    except Exception:
        return {}


# ── CSRF ───────────────────────────────────────────────────────────────────────


def _csrf_token() -> str:
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    return session["csrf_token"]


@APP.before_request
def _enforce_csrf() -> None:
    if request.method != "POST":
        return None
    if DEV_BYPASS:
        return None
    if request.path.endswith("/callback"):
        return None
    # Accept token from custom header (AJAX) or form field
    token = request.headers.get("X-CSRF-Token", "") or request.form.get("csrf_token", "")
    if not secrets.compare_digest(token, _csrf_token()):
        return jsonify({"error": "CSRF validation failed"}), 403
    return None


# ── Dev bypass ─────────────────────────────────────────────────────────────────

_DEV_USER: dict = {
    "sub": "dev-local-user",
    "username": "dev-admin",
    "roles": ["deploy-admin"],
}


@APP.before_request
def _inject_dev_user() -> None:
    if not DEV_BYPASS:
        return None
    host = (request.host or "").split(":")[0].lower()
    if host not in ("127.0.0.1", "localhost"):
        return "DEV_AUTH_BYPASS is restricted to localhost.", 403
    if "user" not in session:
        session["user"] = dict(_DEV_USER)
    return None


@APP.before_request
def _enforce_absolute_session_lifetime():
    """Expire a console session a fixed period after authentication.

    PERMANENT_SESSION_LIFETIME covers the idle half, and Flask refreshes it on
    every request -- so on its own an operator who keeps clicking is never
    signed out. This is the absolute cap, measured from the moment of
    authentication, which activity cannot extend.

    Sessions predating this change carry no auth_time. They are stamped on
    first sight rather than rejected, so deploying it does not sign anyone out
    mid-task; they expire normally from that point.

    Registered after _inject_dev_user so the bypass short-circuits first and a
    local development session is never stamped or expired.
    """
    if DEV_BYPASS:
        return None
    if "user" not in session:
        return None

    now = time.time()
    started = session.get("auth_time")
    if not started:
        session["auth_time"] = now
        return None

    if now - float(started) > MANAGE_SESSION_ABSOLUTE_HOURS * 3600:
        session.clear()
        if request.path.startswith("/manage/api/") or request.is_json:
            return jsonify({"error": "Session expired. Please sign in again."}), 401
        return redirect(url_for("manage_login"))
    return None


# ── Auth decorator ─────────────────────────────────────────────────────────────


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = session.get("user")
        if not user:
            session["next"] = request.url
            return redirect(url_for("manage_login"))
        if "deploy-admin" not in user.get("roles", []):
            return render_template(
                "manage/forbidden.html",
                username=user.get("username", "unknown"),
            ), 403
        return fn(*args, **kwargs)

    return wrapper


# ── Deploy lock ────────────────────────────────────────────────────────────────


def acquire_lock() -> bool:
    try:
        fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return True
    except FileExistsError:
        return False


def release_lock() -> None:
    LOCK_FILE.unlink(missing_ok=True)


# ── Git helpers ────────────────────────────────────────────────────────────────


def _git(args: list[str], repo_path: Path | None = None, timeout: int = 60) -> tuple[bool, str]:
    """Run a git command in repo_path (defaults to primary REPO_PATH)."""
    rp = repo_path or REPO_PATH
    try:
        result = subprocess.run(
            [GIT_EXE, "-C", str(rp)] + args,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        output = (result.stdout + result.stderr).strip()
        return result.returncode == 0, output
    except subprocess.TimeoutExpired:
        return False, f"git timed out after {timeout}s"
    except FileNotFoundError:
        return False, f"git executable not found: {GIT_EXE!r}"


def git_current_head(repo_path: Path | None = None) -> str:
    ok, out = _git(["rev-parse", "HEAD"], repo_path)
    return out.strip() if ok else ""


def git_validate_commit(hash_: str) -> bool:
    """Return True only if hash_ is a reachable commit object in the primary repo."""
    if not hash_ or not all(c in "0123456789abcdefABCDEF" for c in hash_):
        return False
    ok, out = _git(["cat-file", "-t", hash_])
    return ok and out.strip() == "commit"


def git_log(n: int = 20) -> list[dict]:
    ok, out = _git(["log", f"-{n}", "--format=%H|%h|%s|%an|%ai"])
    if not ok or not out:
        return []
    entries = []
    for line in out.splitlines():
        parts = line.split("|", 4)
        if len(parts) == 5:
            entries.append(
                {
                    "hash": parts[0],
                    "short_hash": parts[1],
                    "subject": parts[2],
                    "author": parts[3],
                    "date": parts[4].strip(),
                }
            )
    return entries


# ── Release branch selection ───────────────────────────────────────────────────
# Pull Latest takes an optional branch name. A repo already on that branch is
# pulled, as before; a repo on any other branch (or on a detached HEAD left by a
# rollback) is switched to it first. Every customer served from this host runs
# the same code, so one name applies to all managed repos. The name is saved to
# manage_config.json only once the deploy passes its health check, so a failed
# switch leaves the console pulling the branch it was on.

_BRANCH_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")


def valid_branch_name(name: str) -> bool:
    """A plain branch name, safe to pass to git as an argument.

    The leading character can never be '-', so the name cannot be read as an
    option. The remaining rules are git's own (check-ref-format) that the
    character class does not already exclude.
    """
    if not isinstance(name, str) or not _BRANCH_NAME_RE.match(name):
        return False
    return not (
        ".." in name
        or "//" in name
        or "/." in name
        or name.endswith(("/", ".", ".lock"))
        or name == "HEAD"
    )


def configured_branch(repo_path: Path) -> str:
    """The branch manage_config.json names for this repo."""
    for r in EXTRA_REPOS:
        if r["path"] == repo_path:
            return r["branch"]
    return GIT_BRANCH


def git_current_branch(repo_path: Path | None = None) -> str:
    """Checked-out branch name, or "HEAD" when detached (e.g. after a rollback)."""
    ok, out = _git(["rev-parse", "--abbrev-ref", "HEAD"], repo_path)
    return out.strip() if ok else ""


def save_branch(branch: str) -> None:
    """Make `branch` the configured branch for every repo, in memory and on disk."""
    global GIT_BRANCH
    # Memory first: the repos are already on `branch`, so even if the file
    # cannot be written this process must not pull them back to the old one.
    # Raises when the file write fails -- that only matters after a restart.
    GIT_BRANCH = branch
    CONFIG["git_branch"] = branch
    for r in EXTRA_REPOS:
        r["branch"] = branch

    config_path = BASE_DIR / "manage_config.json"
    cfg = json.loads(config_path.read_text(encoding="utf-8-sig"))
    cfg["git_branch"] = branch
    for er in cfg.get("extra_repos", []):
        er["git_branch"] = branch
    tmp = config_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=4), encoding="utf-8")
    os.replace(tmp, config_path)


def repos_off_branch() -> list[dict]:
    """Repos checked out on a named branch other than the configured one.

    Pull Latest switches them to the configured branch, so the dashboard asks
    before it does. A detached HEAD (left by a rollback) is not listed: putting
    it back on the branch is what a pull is expected to do.
    """
    off = []
    for rp in _ALL_REPO_PATHS:
        cur = git_current_branch(rp)
        want = configured_branch(rp)
        if cur and cur != "HEAD" and cur != want:
            off.append({"repo": rp.name, "branch": cur, "configured": want})
    return off


def git_remote_branches() -> list[str]:
    """Branch names on origin, as last fetched, for the primary repo."""
    ok, out = _git(["for-each-ref", "--format=%(refname:short)", "refs/remotes/origin"])
    if not ok:
        return []
    names = []
    for line in out.splitlines():
        name = line.strip()
        if name.startswith("origin/"):
            name = name[len("origin/"):]
        if name and name != "HEAD" and name != "origin":
            names.append(name)
    return sorted(set(names))


_last_fetch_ts: float = 0.0
_FETCH_TTL_S: int = 300  # Only fetch from remote once every 5 minutes


def git_status() -> dict:
    """Fetch remote refs (at most once per 5 min) then return current primary repo state."""
    global _last_fetch_ts
    if time.time() - _last_fetch_ts > _FETCH_TTL_S:
        _git(["fetch", "origin"])
        _last_fetch_ts = time.time()
    _, head = _git(["rev-parse", "HEAD"])
    _, short = _git(["rev-parse", "--short", "HEAD"])
    _, branch = _git(["rev-parse", "--abbrev-ref", "HEAD"])
    _, msg = _git(["log", "-1", "--format=%s"])
    _, author = _git(["log", "-1", "--format=%an"])
    _, date = _git(["log", "-1", "--format=%ai"])
    ok_d, dirty = _git(["status", "--porcelain"])
    ok_b, behind = _git(["rev-list", f"HEAD..origin/{GIT_BRANCH}", "--count"])
    return {
        "branch": branch.strip() or GIT_BRANCH,
        "commit_hash": head.strip(),
        "short_hash": short.strip(),
        "commit_msg": msg.strip(),
        "author": author.strip(),
        "date": date.strip(),
        "is_dirty": bool(dirty.strip()) if ok_d else False,
        "commits_behind": int(behind.strip()) if ok_b and behind.strip().isdigit() else 0,
        "target_branch": GIT_BRANCH,
        "off_branch": repos_off_branch(),
    }


# ── Service control ────────────────────────────────────────────────────────────


def _sc_state(name: str) -> str:
    """Return Windows service state string (RUNNING, STOPPED, …)."""
    try:
        r = subprocess.run(
            ["sc", "query", name],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=10,
        )
        for line in r.stdout.splitlines():
            if "STATE" in line and ":" in line:
                parts = line.split(":")[-1].strip().split()
                if len(parts) >= 2:
                    return parts[1]
    except Exception:
        pass
    return "UNKNOWN"


def _nssm(cmd: str, name: str) -> tuple[bool, str]:
    """Run nssm <cmd> <name>. Returns (success, output)."""
    try:
        r = subprocess.run(
            ["nssm", cmd, name],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=15,
        )
        return r.returncode == 0, (r.stdout + r.stderr).strip()
    except FileNotFoundError:
        return False, "nssm not found on PATH"
    except subprocess.TimeoutExpired:
        return False, f"nssm {cmd} timed out"


def stop_all_services() -> tuple[bool, str]:
    """Stop all services. Primary (UI) first so user traffic stops, then engines.
    Waits until all reach STOPPED or times out."""
    if not _ALL_SERVICES:
        return True, "No services configured (skipped)"

    for svc in _ALL_SERVICES:
        ok, out = _nssm("stop", svc)
        if not ok and "STOPPED" not in out:
            log.warning("nssm stop %s returned: %s", svc, out)

    deadline = time.time() + STOP_TIMEOUT_S
    while time.time() < deadline:
        states = {svc: _sc_state(svc) for svc in _ALL_SERVICES}
        if all(s == "STOPPED" for s in states.values()):
            return True, f"All services stopped"
        time.sleep(2)

    not_stopped = [s for s, state in states.items() if state != "STOPPED"]
    return False, f"Services did not stop within {STOP_TIMEOUT_S}s: {not_stopped}"


def start_all_services() -> tuple[bool, str]:
    """Start services. Engine services first, primary (UI) last.
    Waits until the primary service reaches RUNNING."""
    if not _ALL_SERVICES:
        return True, "No services configured (skipped)"

    for svc in reversed(_ALL_SERVICES):
        ok, out = _nssm("start", svc)
        if not ok:
            log.warning("nssm start %s returned: %s", svc, out)
        if svc != SERVICE_NAME:
            time.sleep(3)  # Brief pause so engines are ready before UI starts

    deadline = time.time() + START_TIMEOUT_S
    while time.time() < deadline:
        if _sc_state(SERVICE_NAME) == "RUNNING":
            return True, "Primary service running"
        time.sleep(2)
    return False, f"Primary service did not reach RUNNING within {START_TIMEOUT_S}s"


# ── Engine service token (SEC-006) ─────────────────────────────────────────────
# Both engines refuse to start without ENGINE_SECRET_TOKEN, and the UI must
# send the same value. deploy.ps1 sets it on all three services, but only since
# 4 Aug 2026 (e9eeed3): a server installed earlier and updated only through
# Pull Latest has the new engine code and no token, and the constellation
# engine exits on every start. This repairs that from the console, so the fix
# does not need Remote Desktop.
#
# It only ever fills a gap. A token already present is never changed, and
# services that disagree are left alone -- picking one would silently break
# whichever side lost. The value is never logged or returned.

ENGINE_TOKEN_VAR = "ENGINE_SECRET_TOKEN"
_NSSM_PARAMS_KEY = r"SYSTEM\CurrentControlSet\Services\{}\Parameters"


def _read_service_env(svc: str) -> list[str] | None:
    """AppEnvironmentExtra entries of an NSSM service; None if it has no Parameters key."""
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _NSSM_PARAMS_KEY.format(svc)) as key:
            try:
                value, _ = winreg.QueryValueEx(key, "AppEnvironmentExtra")
            except FileNotFoundError:
                return []
    except FileNotFoundError:
        return None
    entries = [value] if isinstance(value, str) else list(value or [])
    return [e for e in entries if e]


def _write_service_env(svc: str, entries: list[str]) -> None:
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE, _NSSM_PARAMS_KEY.format(svc), 0, winreg.KEY_SET_VALUE
    ) as key:
        winreg.SetValueEx(key, "AppEnvironmentExtra", 0, winreg.REG_MULTI_SZ, entries)


def _env_value(entries: list[str], name: str) -> str:
    prefix = name + "="
    for e in entries:
        if e.startswith(prefix):
            return e[len(prefix):].strip()
    return ""


def ensure_engine_token() -> tuple[bool, str]:
    """Make sure every managed service carries the same ENGINE_SECRET_TOKEN.

    Call with the services STOPPED: NSSM reads the environment when it starts
    the process, so a value written here takes effect on the next start.

    - all services agree          -> nothing written
    - some have it, others don't  -> the existing value is copied to the rest
    - none have it                -> a new random value is written to all
    - services disagree           -> nothing written, returns failure
    Other environment entries are preserved.
    """
    if not _ALL_SERVICES:
        return True, "No services configured (skipped)"
    if sys.platform != "win32":
        return True, "Not a Windows service host (skipped)"

    envs: dict[str, list[str]] = {}
    try:
        for svc in _ALL_SERVICES:
            env = _read_service_env(svc)
            if env is None:
                return False, f"{svc} has no NSSM Parameters key -- is it installed as an NSSM service?"
            envs[svc] = env
    except OSError as exc:
        return False, f"Could not read service settings: {exc}"

    current = {svc: _env_value(env, ENGINE_TOKEN_VAR) for svc, env in envs.items()}
    distinct = {v for v in current.values() if v}
    if len(distinct) > 1:
        return False, (
            f"{ENGINE_TOKEN_VAR} differs between {', '.join(current)} -- left unchanged. "
            "Engine calls from the UI will be rejected. Set one value on all services "
            "(re-run deploy.ps1 with it in deploy.env)."
        )

    missing = [svc for svc, v in current.items() if not v]
    if not missing:
        return True, f"{ENGINE_TOKEN_VAR} set on all services"

    if distinct:
        token, how = next(iter(distinct)), "copied the existing value"
    else:
        token, how = secrets.token_hex(32), "generated a new value"

    written: list[str] = []
    try:
        for svc in missing:
            entries = [e for e in envs[svc] if not e.startswith(ENGINE_TOKEN_VAR + "=")]
            _write_service_env(svc, entries + [f"{ENGINE_TOKEN_VAR}={token}"])
            written.append(svc)
    except PermissionError:
        return False, (
            f"No permission to write service settings (wrote {written or 'none'}). The manage "
            "service must run as LocalSystem or an administrator; otherwise set "
            f"{ENGINE_TOKEN_VAR} over Remote Desktop."
        )
    except OSError as exc:
        return False, f"Could not write service settings (wrote {written or 'none'}): {exc}"

    log.warning("%s was missing on %s -- %s", ENGINE_TOKEN_VAR, ", ".join(missing), how)
    return True, f"{ENGINE_TOKEN_VAR} was missing on {', '.join(missing)} -- {how}"


# ── Service log clearing ───────────────────────────────────────────────────────
# NSSM appends to logs\stdout.log / stderr.log across every start, so after a
# failed start the Service Logs page mixes old and new runs. Clearing before a
# start leaves only the run being deployed. The previous content is kept as
# <name>.prev.log -- one generation -- so a cleared log can still be recovered
# over Remote Desktop; the Service Logs page shows only the current file.


def _service_log_dirs() -> list[tuple[str, Path]]:
    """(service_name, logs dir) for every managed service, primary first."""
    pairs = [(SERVICE_NAME, REPO_PATH)] + [(r["service_name"], r["path"]) for r in EXTRA_REPOS]
    return [(svc, path / "logs") for svc, path in pairs if svc]


def clear_service_logs() -> tuple[bool, str]:
    """Move each service's stdout/stderr log aside. Call with services STOPPED.

    A file still held open (a service that did not stop) cannot be moved on
    Windows; it is left in place and reported, and the rest are still cleared.
    """
    cleared: list[str] = []
    failed: list[str] = []
    for svc, log_dir in _service_log_dirs():
        for names in _LOG_FILE_CANDIDATES.values():
            for name in names:
                path = log_dir / name
                if not path.is_file() or path.stat().st_size == 0:
                    continue
                try:
                    os.replace(path, path.with_name(f"{path.stem}.prev{path.suffix}"))
                    cleared.append(f"{svc}/{name}")
                except OSError as exc:
                    failed.append(f"{svc}/{name} ({exc.strerror or exc})")
    if failed:
        return False, f"Could not clear: {', '.join(failed)}" + (
            f"; cleared {len(cleared)} other file(s)" if cleared else ""
        )
    if not cleared:
        return True, "No service logs to clear"
    return True, f"Cleared {len(cleared)} file(s) (previous kept as *.prev.log)"


# ── Health check ───────────────────────────────────────────────────────────────


def health_check() -> dict:
    """GET health_url; healthy = server responds with any 2xx or 3xx status.
    A 302 redirect to login means the app is alive and auth is working.
    Does NOT follow redirects to avoid chasing external Keycloak URLs.
    """
    start = time.time()

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(HEALTH_URL, timeout=HEALTH_TIMEOUT_S) as resp:
            elapsed = int((time.time() - start) * 1000)
            healthy = 200 <= resp.status < 400
            return {"healthy": healthy, "http_status": resp.status, "elapsed_ms": elapsed}
    except urllib.error.HTTPError as exc:
        elapsed = int((time.time() - start) * 1000)
        healthy = 200 <= exc.code < 400
        return {"healthy": healthy, "http_status": exc.code, "elapsed_ms": elapsed}
    except Exception as exc:
        elapsed = int((time.time() - start) * 1000)
        return {"healthy": False, "http_status": 0, "elapsed_ms": elapsed, "error": str(exc)}


# ── File I/O helpers ───────────────────────────────────────────────────────────


def read_last_good() -> dict:
    if not LAST_GOOD_FILE.exists():
        return {"commit_hash": None}
    try:
        return json.loads(LAST_GOOD_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"commit_hash": None}


def write_last_good(
    commit_hash: str,
    short_hash: str,
    msg: str,
    user: str,
    extra_commits: dict[str, str] | None = None,
) -> None:
    """Write last_good.json with per-repo commit tracking.

    extra_commits maps str(repo_path) -> commit_hash for engine repos.
    Top-level commit_hash / short_hash are the primary (UI) repo for backward compat.
    """
    repos: dict[str, dict] = {str(REPO_PATH): {"commit_hash": commit_hash, "short_hash": short_hash}}
    if extra_commits:
        for rp, ch in extra_commits.items():
            repos[rp] = {"commit_hash": ch}

    data = {
        "commit_hash": commit_hash,
        "short_hash": short_hash,
        "commit_msg": msg,
        "ts": datetime.now(timezone.utc).isoformat(),
        "user": user,
        "repos": repos,
    }
    LAST_GOOD_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def write_audit_log(
    *,
    user: str,
    user_sub: str,
    ip: str,
    action: str,
    from_commit: str,
    to_commit: str,
    result: str,
    service_restart_result: str,
    health_result: str,
    health_http_status: int,
    duration_ms: int,
    output_tail: str,
    target_branch: str | None = None,
) -> None:
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "user": user,
        "user_sub": user_sub,
        "ip": ip,
        "action": action,
        "target_branch": target_branch or GIT_BRANCH,
        "from_commit": from_commit,
        "to_commit": to_commit,
        "result": result,
        "service_restart_result": service_restart_result,
        "health_result": health_result,
        "health_http_status": health_http_status,
        "duration_ms": duration_ms,
        "output_tail": output_tail,
    }
    try:
        with open(AUDIT_LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except Exception as exc:
        log.error("Failed to write audit log: %s", exc)


# ── Auto-rollback ──────────────────────────────────────────────────────────────


def auto_rollback(
    target_hash: str,
    extra_from_commits: dict[str, str] | None = None,
) -> tuple[bool, str, dict]:
    """
    Rollback all repos and restart all services.

    Primary repo: git checkout <target_hash>
    Extra repos:  git checkout <extra_from_commits[repo_path]> (their pre-deploy commit)
    """
    ok_git, git_out = _git(["checkout", target_hash])
    if not ok_git:
        return False, f"git checkout failed on primary: {git_out}", {}

    for repo_info in EXTRA_REPOS:
        rp = repo_info["path"]
        extra_hash = (extra_from_commits or {}).get(str(rp), "")
        if extra_hash:
            ok_e, out_e = _git(["checkout", extra_hash], rp)
            if not ok_e:
                log.warning("git checkout %s on %s failed: %s", extra_hash[:8], rp.name, out_e)

    ok_start, msg_start = start_all_services()
    if not ok_start:
        return False, f"Services failed to start after rollback: {msg_start}", {}

    time.sleep(8)
    h = health_check()
    if h["healthy"]:
        return True, f"Rolled back to {target_hash[:8]} — health OK", h
    return False, f"Health check failed after rollback to {target_hash[:8]}", h


# ── nginx app timeout ──────────────────────────────────────────────────────────
# nginx gives up on the app after proxy_read_timeout -- 60s when unset -- and
# shows the user a 504 while the app is still working. deploy.ps1 writes 300s,
# but servers configured from ToolConfig/nginx_*.conf before 27 Sep 2026 have no
# value on the app location, so they cut every request off at one minute.
#
# This edits ONLY that timeout, inside the location blocks that proxy to the app
# (the host:port of health_url). Everything else in nginx.conf is specific to the
# server -- certificates, the /manage allowlist, auth -- and is kept byte for
# byte. The console is itself served through this nginx, so a bad edit would
# lock us out of the tool that repairs it: the file is backed up first, the new
# one must pass `nginx -t` before a reload, and any failure puts the original
# back. A reload (not a restart) lets the request that asked for it finish.

NGINX_DIR = Path(os.environ.get("NGINX_DIR", "").strip() or CONFIG.get("nginx_dir") or r"C:\nginx")
NGINX_CONF = NGINX_DIR / "conf" / "nginx.conf"
NGINX_APP_READ_TIMEOUT_S = 300
NGINX_DEFAULT_READ_TIMEOUT_S = 60
_NGINX_TIME_UNITS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "M": 2592000, "y": 31536000}
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _nginx_time_s(value: str) -> float | None:
    """nginx time value ("300", "300s", "5m", "1m30s") in seconds; None if not one."""
    parts = re.findall(r"(\d+)(ms|s|m|h|d|w|M|y)?", value)
    if not parts or "".join(n + u for n, u in parts) != value:
        return None
    return sum(int(n) * _NGINX_TIME_UNITS[u or "s"] for n, u in parts)


def _nginx_parse(text: str) -> dict:
    """Blocks and directives of an nginx config, with the offsets needed to edit it.

    Each block: {name, args, directives, blocks, parent, line}. Each directive:
    {name, args, arg_spans, start, end} -- offsets into text, end just past ';'.
    Comments, quoted strings and ${var} are honoured. Raises ValueError on
    unbalanced braces, so a file we cannot read reliably is never edited.
    """
    root: dict = {"name": "", "args": [], "directives": [], "blocks": [], "parent": None, "line": 0}
    stack = [root]
    words: list[str] = []
    spans: list[tuple[int, int]] = []
    stmt_start = 0
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if c == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c in ";{}":
            if c == ";" and words:
                stack[-1]["directives"].append(
                    {"name": words[0], "args": words[1:], "arg_spans": spans[1:], "start": stmt_start, "end": i + 1}
                )
            elif c == "{":
                block = {
                    "name": words[0] if words else "",
                    "args": words[1:],
                    "directives": [],
                    "blocks": [],
                    "parent": stack[-1],
                    "line": text.count("\n", 0, stmt_start if words else i) + 1,
                }
                stack[-1]["blocks"].append(block)
                stack.append(block)
            elif c == "}":
                if len(stack) == 1:
                    raise ValueError(f"unbalanced '}}' on line {text.count(chr(10), 0, i) + 1}")
                stack.pop()
            words, spans = [], []
            i += 1
            continue
        start = i
        if c in "\"'":
            i += 1
            while i < n and text[i] != c:
                i += 2 if text[i] == "\\" else 1
            if i >= n:
                raise ValueError(f"unterminated quote on line {text.count(chr(10), 0, start) + 1}")
            i += 1
            word = text[start + 1 : i - 1]
        else:
            while i < n and not text[i].isspace() and text[i] not in ";{}":
                if text[i] == "$" and i + 1 < n and text[i + 1] == "{":
                    close = text.find("}", i)
                    i = close + 1 if close != -1 else n
                else:
                    i += 1
            word = text[start:i]
        if not words:
            stmt_start = start
        words.append(word)
        spans.append((start, i))
    if len(stack) != 1:
        raise ValueError("unbalanced '{' -- a block is never closed")
    return root


def _app_upstream() -> tuple[str, int]:
    parts = urlsplit(HEALTH_URL)
    return (parts.hostname or "127.0.0.1"), (parts.port or (443 if parts.scheme == "https" else 80))


def _proxies_to_app(block: dict, host: str, port: int) -> dict | None:
    """The block's proxy_pass directive when it points at the app, else None."""
    hosts = _LOOPBACK_HOSTS if host in _LOOPBACK_HOSTS else {host}
    for d in block["directives"]:
        if d["name"] != "proxy_pass" or not d["args"]:
            continue
        target = urlsplit(d["args"][0])
        try:
            target_port = target.port or (443 if target.scheme == "https" else 80)
        except ValueError:
            continue
        if target.hostname in hosts and target_port == port:
            return d
    return None


def _app_locations(root: dict) -> list[tuple[dict, dict]]:
    """(location block, its proxy_pass) for every location that proxies to the app."""
    host, port = _app_upstream()
    found: list[tuple[dict, dict]] = []

    def walk(block: dict) -> None:
        for child in block["blocks"]:
            if child["name"] == "location":
                pp = _proxies_to_app(child, host, port)
                if pp is not None:
                    found.append((child, pp))
            walk(child)

    walk(root)
    return found


def _effective_read_timeout(block: dict) -> tuple[float | None, str, dict | None]:
    """(seconds, where it comes from, the directive if the location sets it itself).

    nginx inherits proxy_read_timeout from the enclosing server and http blocks;
    with none anywhere it is 60s. None seconds = a value nginx would reject.
    """
    b, own = block, True
    while b is not None:
        for d in b["directives"]:
            if d["name"] == "proxy_read_timeout" and d["args"]:
                return _nginx_time_s(d["args"][0]), (b["name"] or "main"), (d if own else None)
        b, own = b["parent"], False
    return float(NGINX_DEFAULT_READ_TIMEOUT_S), "nginx default", None


def _describe_location(block: dict) -> str:
    return f"location {' '.join(block['args'])} (line {block['line']})"


def nginx_with_app_timeout(text: str) -> tuple[str, list[str]]:
    """text with every app location's read timeout raised to the target.

    Returns (new text, one line per change). Raises ValueError when the file
    cannot be parsed or no location proxies to the app -- nothing to edit safely.
    """
    target = NGINX_APP_READ_TIMEOUT_S
    locations = _app_locations(_nginx_parse(text))
    if not locations:
        host, port = _app_upstream()
        raise ValueError(
            f"no location in nginx.conf proxies to {host}:{port} (it may be in an included file)"
        )

    newline = "\r\n" if "\r\n" in text else "\n"
    edits: list[tuple[int, int, str]] = []  # (start, end, replacement)
    changes: list[str] = []
    for block, proxy_pass in locations:
        seconds, source, own = _effective_read_timeout(block)
        if seconds is not None and seconds >= target:
            continue
        before = "unreadable" if seconds is None else f"{seconds:g}s from {source}"
        if own is not None:
            start, end = own["arg_spans"][0]
            edits.append((start, end, f"{target}s"))
        else:
            line_end = text.find("\n", proxy_pass["end"])
            line_end = len(text) if line_end == -1 else line_end
            if line_end > 0 and text[line_end - 1] == "\r":
                line_end -= 1
            rest = text[proxy_pass["end"] : line_end].strip()
            if rest and not rest.startswith("#"):
                # proxy_pass shares its line with more config (e.g. a one-line
                # block); a new line after it could land outside the block.
                edits.append((proxy_pass["end"], proxy_pass["end"], f" proxy_read_timeout {target}s;"))
            else:
                line_start = text.rfind("\n", 0, proxy_pass["start"]) + 1
                indent = text[line_start : proxy_pass["start"]]
                indent = indent if not indent.strip() else ""
                edits.append((line_end, line_end, f"{newline}{indent}proxy_read_timeout {target}s;"))
        changes.append(f"{_describe_location(block)}: {before} -> {target}s")

    new_text = text
    for start, end, repl in sorted(edits, reverse=True):
        new_text = new_text[:start] + repl + new_text[end:]

    # The edit must leave a file that parses and gives every app location the
    # target -- checked here, before the file is touched, not after.
    for block, _ in _app_locations(_nginx_parse(new_text)):
        seconds, _, _ = _effective_read_timeout(block)
        if seconds is None or seconds < target:
            raise ValueError(f"internal check failed for {_describe_location(block)} -- nothing changed")
    return new_text, changes


def _read_nginx_conf() -> tuple[str, bool]:
    """(text, had a UTF-8 BOM). Raises OSError / UnicodeDecodeError."""
    raw = NGINX_CONF.read_bytes()
    bom = raw.startswith(codecs.BOM_UTF8)
    return raw.decode("utf-8-sig"), bom


def nginx_timeout_status() -> dict:
    """What the console shows: the app locations and their effective read timeout."""
    status: dict = {
        "conf_path": str(NGINX_CONF),
        "target_s": NGINX_APP_READ_TIMEOUT_S,
        "state": "error",
        "locations": [],
        "message": "",
    }
    if not NGINX_CONF.is_file():
        status["message"] = f"nginx.conf not found at {NGINX_CONF} (set nginx_dir in manage_config.json)"
        return status
    try:
        text, _ = _read_nginx_conf()
        locations = _app_locations(_nginx_parse(text))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        status["message"] = f"Could not read nginx.conf: {exc}"
        return status
    if not locations:
        host, port = _app_upstream()
        status["message"] = f"No location in nginx.conf proxies to {host}:{port} (it may be in an included file)"
        return status
    low = False
    for block, _ in locations:
        seconds, source, _ = _effective_read_timeout(block)
        low = low or seconds is None or seconds < NGINX_APP_READ_TIMEOUT_S
        status["locations"].append(
            {"location": " ".join(block["args"]), "line": block["line"], "timeout_s": seconds, "source": source}
        )
    status["state"] = "needs_fix" if low else "ok"
    status["message"] = "; ".join(
        f"location {loc['location']}: "
        + ("unreadable value" if loc["timeout_s"] is None else f"{loc['timeout_s']:g}s ({loc['source']})")
        for loc in status["locations"]
    )
    return status


def _run_nginx(*args: str) -> tuple[bool, str]:
    """Run nginx.exe from NGINX_DIR, as the nginx service does (NSSM AppDirectory)."""
    exe = NGINX_DIR / "nginx.exe"
    if not exe.is_file():
        return False, f"nginx.exe not found at {exe}"
    try:
        r = subprocess.run(
            [str(exe), *args],
            cwd=str(NGINX_DIR),
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return False, f"nginx {' '.join(args)} timed out"
    except OSError as exc:
        return False, f"could not run nginx: {exc}"
    return r.returncode == 0, ((r.stdout or "") + (r.stderr or "")).strip()


def fix_nginx_app_timeout() -> tuple[bool, list[dict], str]:
    """Raise the app's proxy_read_timeout to the target and reload nginx.

    Returns (ok, steps, message). On any failure after the file is written the
    original is restored, so nginx keeps running the config it had.
    """
    steps: list[dict] = []

    def step(name: str, ok: bool, msg: str = "") -> None:
        steps.append({"name": name, "success": ok, "message": msg})
        log.info("nginx step [%s] %s -- %s", "OK" if ok else "FAIL", name, msg[:200])

    if not NGINX_CONF.is_file():
        msg = f"nginx.conf not found at {NGINX_CONF} (set nginx_dir in manage_config.json)"
        step("Read nginx.conf", False, msg)
        return False, steps, msg
    try:
        text, bom = _read_nginx_conf()
        new_text, changes = nginx_with_app_timeout(text)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        msg = f"{exc} -- nginx.conf not changed; set proxy_read_timeout {NGINX_APP_READ_TIMEOUT_S}s by hand"
        step("Read nginx.conf", False, msg)
        return False, steps, msg
    step("Read nginx.conf", True, str(NGINX_CONF))

    if not changes:
        msg = f"Already {NGINX_APP_READ_TIMEOUT_S}s or more -- nothing changed"
        step("Check timeout", True, msg)
        return True, steps, msg

    ok, msg = _apply_nginx_conf(new_text, bom, "; ".join(changes), step)
    if not ok:
        return False, steps, msg
    log.warning("nginx app proxy_read_timeout raised: %s (%s)", "; ".join(changes), msg)
    return True, steps, f"App timeout set to {NGINX_APP_READ_TIMEOUT_S}s and nginx reloaded"


def _apply_nginx_conf(new_text: str, bom: bool, summary: str, step) -> tuple[bool, str]:
    """Back up nginx.conf, write new_text, `nginx -t`, reload; restore on any failure.

    step(name, ok, msg) records progress. Returns (ok, message); on success the
    message names the backup. The console is served through this nginx, so a
    config nginx rejects must never be left in place.
    """
    # Microseconds: two edits in one second must not share a backup name, or
    # the second would overwrite the copy of the original.
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = NGINX_CONF.with_name(f"nginx.conf.bak-{stamp}")
    try:
        shutil.copy2(NGINX_CONF, backup)
    except OSError as exc:
        msg = f"Could not back up nginx.conf: {exc} -- nothing changed"
        step("Back up nginx.conf", False, msg)
        return False, msg
    step("Back up nginx.conf", True, str(backup))

    def restore(reason: str) -> str:
        try:
            shutil.copy2(backup, NGINX_CONF)
            return f"{reason} -- original nginx.conf restored"
        except OSError as exc:
            log.error("nginx.conf restore failed: %s", exc)
            return f"{reason} -- RESTORE FAILED ({exc}); copy {backup} over {NGINX_CONF} by hand"

    tmp = NGINX_CONF.with_name(f"nginx.conf.new-{stamp}")
    try:
        tmp.write_bytes((codecs.BOM_UTF8 if bom else b"") + new_text.encode("utf-8"))
        os.replace(tmp, NGINX_CONF)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        msg = restore(f"Could not write nginx.conf: {exc}")
        step("Write nginx.conf", False, msg)
        return False, msg
    step("Write nginx.conf", True, summary)

    ok_t, out_t = _run_nginx("-t")
    if not ok_t:
        msg = restore(f"nginx -t rejected the new config: {out_t[-400:]}")
        step("Test config (nginx -t)", False, msg)
        return False, msg
    # A config can pass with warnings (e.g. "conflicting server name ...
    # ignored") that matter; show them, not just the final "successful" line.
    t_lines = out_t.splitlines()
    t_warn = [ln.strip() for ln in t_lines if "[warn]" in ln]
    step("Test config (nginx -t)", True, "; ".join(t_warn + t_lines[-1:]) if t_lines else "ok")

    ok_r, out_r = _run_nginx("-s", "reload")
    if not ok_r:
        msg = restore(f"nginx -s reload failed: {out_r[-400:]}")
        step("Reload nginx", False, msg)
        return False, msg
    step("Reload nginx", True, out_r or "reloaded")
    _prune_nginx_backups()
    return True, f"backup {backup}"


_NGINX_BACKUP_RE = re.compile(r"nginx\.conf\.bak-\d{8}-\d{6}(-\d{6})?")


def _prune_nginx_backups() -> None:
    """Keep the newest NGINX_BACKUPS_KEPT backups this console wrote.

    Only names the console itself writes (nginx.conf.bak-YYYYmmdd-HHMMSS[-ffffff])
    are counted or removed: a backup an admin made by hand may be the only
    known-good copy, and is never touched.
    """
    backups = sorted(
        f for f in NGINX_CONF.parent.glob("nginx.conf.bak-*") if _NGINX_BACKUP_RE.fullmatch(f.name)
    )
    for old in backups[:-NGINX_BACKUPS_KEPT]:
        try:
            old.unlink()
        except OSError as exc:
            log.warning("Could not remove old nginx backup %s: %s", old, exc)


# ── nginx page: view nginx.conf, manage the app's hostnames ─────────────────────
# Several customers can be served by one install, each on its own subdomain
# (<customer>.netsim-astra.com) pointing at the same app. Adding a customer is
# then one more name in server_name -- in the server block(s) that proxy to the
# app and in any http->https redirect block that serves only those names.
#
# This holds for every kind of server: a TETCOS host running Keycloak
# (ToolConfig/nginx_tetcos.conf), a customer host that signs in against TETCOS's
# Keycloak (nginx_others.conf), and either one written by deploy.ps1.
#
# Only server_name is edited, through the same back-up / nginx -t / reload /
# restore path as the timeout fix, and only the names themselves change: the
# rest of each directive, comments included, is kept. Other sites' blocks
# (Keycloak's auth.*, a catch-all redirect, a default_server) are never touched:
# a block is in scope only if it proxies to the app, or every name it serves is
# a plain hostname of the app. A name another site already serves is refused,
# and the hostname this page is being viewed on cannot be removed -- that would
# lock the admin out of the page that puts it back.

NGINX_VIEW_MAX_BYTES = 512 * 1024
NGINX_BACKUPS_KEPT = 20
_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$"
)


def valid_hostname(name: str) -> bool:
    """A plain lower-case DNS name with at least one dot (no wildcard, port, regex or IP)."""
    return (
        isinstance(name, str)
        and bool(_HOSTNAME_RE.fullmatch(name))
        and any(c.isalpha() for c in name.rsplit(".", 1)[-1])
    )


def _server_blocks(root: dict) -> list[dict]:
    found: list[dict] = []

    def walk(block: dict) -> None:
        for child in block["blocks"]:
            if child["name"] == "server":
                found.append(child)
            walk(child)

    walk(root)
    return found


def _server_of(block: dict | None) -> dict | None:
    while block is not None and block["name"] != "server":
        block = block["parent"]
    return block


def _server_name_directives(server: dict) -> list[dict]:
    """Every server_name in the block -- nginx serves the names of all of them."""
    return [d for d in server["directives"] if d["name"] == "server_name"]


def _server_names(server: dict) -> list[str]:
    """The block's names, lower-cased, in file order, without repeats."""
    names: list[str] = []
    for d in _server_name_directives(server):
        for a in d["args"]:
            if a.lower() not in names:
                names.append(a.lower())
    return names


def _listen_desc(server: dict) -> str:
    listens = [" ".join(d["args"]) for d in server["directives"] if d["name"] == "listen" and d["args"]]
    return ", ".join(listens) or "80"


def _app_server_scope(root: dict) -> tuple[list[dict], list[dict]]:
    """(server blocks that proxy to the app, all blocks a hostname edit applies to).

    Raises ValueError when there is no app server block or one has no server_name.
    """
    app_servers: list[dict] = []
    for loc, _ in _app_locations(root):
        srv = _server_of(loc)
        if srv is not None and all(srv is not a for a in app_servers):
            app_servers.append(srv)
    if not app_servers:
        host, port = _app_upstream()
        raise ValueError(f"no server block in nginx.conf proxies to {host}:{port} (it may be in an included file)")
    app_names: set[str] = set()
    for srv in app_servers:
        names = _server_names(srv)
        if not names:
            raise ValueError(f"the app's server block (line {srv['line']}) has no server_name -- edit it by hand")
        app_names.update(n for n in names if valid_hostname(n))
    scope = list(app_servers)
    for srv in _server_blocks(root):
        if any(srv is a for a in scope):
            continue
        names = _server_names(srv)
        # Plain hostnames only: "_", "" or a pattern marks a catch-all or a
        # default_server, which belongs to no one site.
        if names and all(valid_hostname(n) and n in app_names for n in names):
            scope.append(srv)  # e.g. the port-80 redirect for the same names
    return app_servers, scope


def _foreign_owner(root: dict, scope: list[dict], name: str) -> dict | None:
    """A server block outside scope that already serves `name`, if any."""
    for srv in _server_blocks(root):
        if all(srv is not s for s in scope) and name in _server_names(srv):
            return srv
    return None


def nginx_hostnames_status() -> dict:
    """The app's hostnames and the server blocks a hostname edit applies to."""
    status: dict = {
        "conf_path": str(NGINX_CONF),
        "state": "error",
        "hostnames": [],
        "patterns": [],
        "blocks": [],
        "message": "",
    }
    if not NGINX_CONF.is_file():
        status["message"] = f"nginx.conf not found at {NGINX_CONF} (set nginx_dir in manage_config.json)"
        return status
    try:
        text, _ = _read_nginx_conf()
        app_servers, scope = _app_server_scope(_nginx_parse(text))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        status["message"] = f"Could not read the app's hostnames: {exc}"
        return status
    for srv in scope:
        is_app = any(srv is a for a in app_servers)
        names = _server_names(srv)
        status["blocks"].append({"line": srv["line"], "listen": _listen_desc(srv), "app": is_app, "names": names})
        if is_app:
            for n in names:
                bucket = status["hostnames"] if valid_hostname(n) else status["patterns"]
                if n not in bucket:
                    bucket.append(n)
    status["state"] = "ok"
    return status


def _token_edits_for_remove(text: str, d: dict, name: str) -> list[tuple[int, int, str]]:
    """Edits deleting each `name` argument of directive d, keeping everything else.

    The whole directive goes only when `name` was all it held.
    """
    hits = [i for i, a in enumerate(d["args"]) if a.lower() == name]
    if len(hits) == len(d["args"]):
        line_start = text.rfind("\n", 0, d["start"]) + 1
        line_end = text.find("\n", d["end"])
        line_end = len(text) if line_end == -1 else line_end
        before = text[line_start : d["start"]]
        after = text[d["end"] : line_end].strip()
        if not before.strip() and (not after or after.startswith("#")):
            # The directive has its line to itself (a comment after it is
            # about it): the whole line goes, newline included.
            return [(line_start, min(line_end + 1, len(text)), "")]
        # Shares its line with other config: only the directive and the
        # spaces after it go, so the neighbours keep their layout.
        end = d["end"]
        while end < len(text) and text[end] in " \t":
            end += 1
        return [(d["start"], end, "")]
    edits = []
    for i in hits:
        a, b = d["arg_spans"][i]
        # Take the spaces before the name with it, never a newline or comment.
        while a > 0 and text[a - 1] in " \t":
            a -= 1
        edits.append((a, b, ""))
    return edits


def nginx_with_hostname(text: str, name: str, add: bool) -> tuple[str, list[str]]:
    """text with `name` added to / removed from every in-scope server block.

    Returns (new text, one line per changed block); no changes when there is
    nothing to do. Only the name tokens change -- the rest of each server_name,
    comments included, is kept. Raises ValueError when it cannot be done safely.
    """
    root = _nginx_parse(text)
    app_servers, scope = _app_server_scope(root)
    if add:
        owner = _foreign_owner(root, scope, name)
        if owner is not None:
            raise ValueError(
                f"{name} is already in a server block this page does not manage (line {owner['line']}, "
                f"listen {_listen_desc(owner)}) -- edit nginx.conf by hand"
            )
    edits: list[tuple[int, int, str]] = []
    changes: list[str] = []
    for srv in scope:
        names = _server_names(srv)
        present = name in names
        if present == add:
            continue
        directives = _server_name_directives(srv)
        if add:
            last = directives[0]["arg_spans"][-1][1]
            edits.append((last, last, f" {name}"))
        else:
            if all(n == name for n in names):
                raise ValueError(
                    f"{name} is the only name of the server block on line {srv['line']} -- edit nginx.conf by hand"
                )
            for d in directives:
                edits.extend(_token_edits_for_remove(text, d, name))
        changes.append(f"server block line {srv['line']} (listen {_listen_desc(srv)}): {'+' if add else '-'}{name}")

    new_text = text
    for start, end, repl in sorted(edits, reverse=True):
        new_text = new_text[:start] + repl + new_text[end:]

    # Checked before the file is touched: the result parses, the same blocks
    # are in scope, and the name is exactly where it should be.
    if changes:
        new_app, new_scope = _app_server_scope(_nginx_parse(new_text))
        if len(new_app) != len(app_servers) or len(new_scope) != len(scope):
            raise ValueError("internal check failed: the edit changed which server blocks are in scope -- nothing changed")
        for srv in new_scope:
            if (name in _server_names(srv)) != add:
                raise ValueError(f"internal check failed for the server block on line {srv['line']} -- nothing changed")
    return new_text, changes


def request_hosts() -> set[str]:
    """Every hostname this request could have been addressed to.

    request.host honours X-Forwarded-Host (ProxyFix x_host=1); the Host header
    nginx actually received is kept too, so a client-sent X-Forwarded-Host
    cannot hide the address the page is really open on.
    """
    hosts = {request.host}
    orig = request.environ.get("werkzeug.proxy_fix.orig") or {}
    if orig.get("HTTP_HOST"):
        hosts.add(orig["HTTP_HOST"])
    return {re.sub(r":\d+$", "", h.strip().lower()) for h in hosts if h}


def change_nginx_hostname(name: str, add: bool, current_hosts: set[str]) -> tuple[bool, list[dict], str]:
    """Add or remove one of the app's hostnames and reload nginx. Returns (ok, steps, message)."""
    steps: list[dict] = []

    def step(sname: str, ok: bool, msg: str = "") -> None:
        steps.append({"name": sname, "success": ok, "message": msg})
        log.info("nginx step [%s] %s -- %s", "OK" if ok else "FAIL", sname, msg[:200])

    name = (name or "").strip().lower()
    if not valid_hostname(name):
        msg = f"Not a valid hostname: {name!r} (use e.g. customer.netsim-astra.com)"
        step("Check hostname", False, msg)
        return False, steps, msg
    if not add and name in current_hosts:
        msg = f"{name} is the address this page is open on -- remove it while signed in on another hostname"
        step("Check hostname", False, msg)
        return False, steps, msg

    if not NGINX_CONF.is_file():
        msg = f"nginx.conf not found at {NGINX_CONF} (set nginx_dir in manage_config.json)"
        step("Read nginx.conf", False, msg)
        return False, steps, msg
    try:
        text, bom = _read_nginx_conf()
        new_text, changes = nginx_with_hostname(text, name, add)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        msg = f"{exc} -- nginx.conf not changed"
        step("Read nginx.conf", False, msg)
        return False, steps, msg
    step("Read nginx.conf", True, str(NGINX_CONF))

    if not changes:
        msg = f"{name} is already {'served' if add else 'not served'} -- nothing changed"
        step("Check hostname", True, msg)
        return True, steps, msg

    ok, msg = _apply_nginx_conf(new_text, bom, "; ".join(changes), step)
    if not ok:
        return False, steps, msg
    verb = "added" if add else "removed"
    log.warning("nginx hostname %s %s: %s (%s)", name, verb, "; ".join(changes), msg)
    test_msg = next((s["message"] for s in steps if s["name"] == "Test config (nginx -t)"), "")
    warnings = test_msg if "[warn]" in test_msg else ""
    return True, steps, f"{name} {verb} and nginx reloaded" + (f" -- nginx warned: {warnings}" if warnings else "")


def nginx_conf_view() -> dict:
    """nginx.conf as text for the read-only view (it names certificate files, never holds keys)."""
    view: dict = {"conf_path": str(NGINX_CONF), "text": "", "truncated": False, "modified": "", "message": ""}
    if not NGINX_CONF.is_file():
        view["message"] = f"nginx.conf not found at {NGINX_CONF} (set nginx_dir in manage_config.json)"
        return view
    try:
        raw = NGINX_CONF.read_bytes()
        view["modified"] = datetime.fromtimestamp(NGINX_CONF.stat().st_mtime, timezone.utc).isoformat()
    except OSError as exc:
        view["message"] = f"Could not read nginx.conf: {exc}"
        return view
    view["truncated"] = len(raw) > NGINX_VIEW_MAX_BYTES
    view["text"] = raw[:NGINX_VIEW_MAX_BYTES].decode("utf-8-sig", errors="replace")
    return view


def nginx_page_state() -> dict:
    """Everything the nginx page shows, in one call: /manage is rate-limited by nginx."""
    return {"hostnames": nginx_hostnames_status(), "conf": nginx_conf_view()}


# ── Manage self-update ─────────────────────────────────────────────────────────


def _templates_differ(src: Path, dst: Path) -> bool:
    """True when copying src over dst would add or change a template file."""
    if not src.is_dir():
        return False
    for f in src.rglob("*"):
        if f.is_file():
            target = dst / f.relative_to(src)
            if not target.is_file() or f.read_bytes() != target.read_bytes():
                return True
    return False


def _self_update_manage() -> tuple[bool, str, bool]:
    """Copy manage_server.py + templates/static from UI repo to BASE_DIR.

    Returns (ok, message, needs_restart). needs_restart is True when
    manage_server.py or a template changed — caller should restart the service
    so the change takes effect. Templates need it too: outside debug mode Jinja
    caches a rendered template and never re-reads the file. Static files are
    read on every request and need no restart.
    """
    src_dir = REPO_PATH / "manage"
    if not (src_dir / "manage_server.py").exists():
        return True, "no manage/ in UI repo — skipped", False

    copied: list[str] = []
    needs_restart = False
    try:
        src_py = src_dir / "manage_server.py"
        dst_py = BASE_DIR / "manage_server.py"
        if not dst_py.exists() or src_py.read_bytes() != dst_py.read_bytes():
            shutil.copy2(src_py, dst_py)
            copied.append("manage_server.py")
            needs_restart = True

        if _templates_differ(src_dir / "templates", BASE_DIR / "templates"):
            needs_restart = True

        for sub in ("templates", "static"):
            src_sub = src_dir / sub
            if src_sub.exists():
                shutil.copytree(src_sub, BASE_DIR / sub, dirs_exist_ok=True)
                copied.append(f"{sub}/")
    except Exception as exc:
        return False, f"copy failed: {exc}", False

    if not copied:
        return True, "already up to date", False

    suffix = " — service restart scheduled" if needs_restart else ""
    return True, f"updated: {', '.join(copied)}{suffix}", needs_restart


# ── Deploy sequence ────────────────────────────────────────────────────────────


def deploy_sequence(
    action: str,
    target_hash: str | None,
    user: dict,
    ip: str,
    clear_logs: bool = False,
    branch: str | None = None,
) -> dict:
    """
    Full atomic deploy sequence with automatic rollback on health failure.

    Flow:
      1. Record from_commit for ALL repos
         pull: when a repo must change branch, check the branch exists on origin
               for every such repo -- before anything is stopped
      2. Stop ALL services (primary UI first, engines after)
      3a. pull:     per repo (engines first, UI last), git switch <branch> if it is
                    on another branch, then git pull origin <branch>.
                    `branch` overrides the configured branch for every repo; None
                    keeps each repo's configured branch.
      3b. rollback: git checkout <hash> on primary; git checkout <last_good> on each engine
      4. Start ALL services (engines first, UI last)
      5. Health check on primary
         PASS → write last_good.json for all repos, return success
         FAIL → auto_rollback to from_commits
                  PASS → return warning
                  FAIL → auto_rollback to last_good commits
                            PASS → return warning
                            FAIL → return critical

    Lock must be acquired by the caller. This function does NOT release the lock —
    the caller's try/finally handles that.
    """
    start_ts = time.time()
    steps: list[dict] = []
    git_lines: list[str] = []
    username = user.get("username", "unknown")
    user_sub = user.get("sub", "")

    def add_step(name: str, ok: bool, msg: str = "") -> None:
        steps.append({"name": name, "success": ok, "message": msg})
        log.info("Step [%s] %s — %s", "OK" if ok else "FAIL", name, msg[:120])

    def _audit(result: str, svc: str, hr: str, hstatus: int) -> None:
        write_audit_log(
            target_branch=branch,
            user=username,
            user_sub=user_sub,
            ip=ip,
            action=action,
            from_commit=from_commit,
            to_commit=to_commit,
            result=result,
            service_restart_result=svc,
            health_result=hr,
            health_http_status=hstatus,
            duration_ms=int((time.time() - start_ts) * 1000),
            output_tail="\n".join(git_lines[-20:]),
        )

    # ── Step 1: record from_commit for all repos ───────────────────────────────
    from_commit = git_current_head()
    to_commit = from_commit
    _restart_manage = False
    extra_from_commits: dict[str, str] = {str(r["path"]): git_current_head(r["path"]) for r in EXTRA_REPOS}

    # Per repo: (path, branch to pull, branch checked out now). A repo on another branch,
    # or detached, is switched before its pull. One whose HEAD git cannot read
    # is left to the pull, which reports the problem.
    pull_plan: list[tuple[Path, str, str]] = []
    # repo -> branch it was on before a switch ("" when it was detached)
    switched: dict[Path, str] = {}
    if action == "pull":
        for rp in _ALL_REPO_PATHS:
            pull_plan.append((rp, branch or configured_branch(rp), git_current_branch(rp)))

        # A missing branch is found here, with every service still running,
        # rather than after half the repos have been switched.
        missing: list[str] = []
        for rp, want, cur in pull_plan:
            if not cur or cur == want:
                continue
            ok_f, out_f = _git(["fetch", "origin", want], rp)
            ok_v, _ = _git(["rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{want}"], rp)
            if not (ok_f and ok_v):
                missing.append(f"[{rp.name}] {out_f[-200:] or 'not on origin'}")
        if missing:
            add_step(f"Branch '{branch or GIT_BRANCH}' on origin", False, " | ".join(missing)[-500:])
            _audit("error", "not_stopped", "not_checked", 0)
            return {
                "status": "error",
                "steps": steps,
                "from_commit": from_commit,
                "to_commit": to_commit,
                "message": "Branch not found on origin for every repo. Nothing was changed.",
            }

    # ── Step 2: stop all services ──────────────────────────────────────────────
    ok, msg = stop_all_services()
    add_step("Stop services", ok, msg)
    if not ok:
        _audit("error", "failed", "not_checked", 0)
        return {"status": "error", "steps": steps, "from_commit": from_commit, "to_commit": to_commit}

    # Services are stopped, so a token written now is picked up on every start
    # below, including the auto-rollback ones. A failure here is reported but
    # does not abort the deploy: nothing was changed, so the services are no
    # worse off than before.
    ok_tok, msg_tok = ensure_engine_token()
    add_step("Engine token", ok_tok, msg_tok)

    # Once, here, and not before the auto-rollback starts below: the log of a
    # version that failed its health check is what explains the rollback.
    if clear_logs:
        ok_cl, msg_cl = clear_service_logs()
        add_step("Clear service logs", ok_cl, msg_cl)

    # ── Step 3: git operation on all repos ────────────────────────────────────
    global _last_fetch_ts
    all_git_ok = True
    combined_out: list[str] = []

    if action == "pull":
        _last_fetch_ts = 0.0  # Force fresh fetch on next status call

        # Pull engine repos first, primary (UI) last
        for rp, repo_branch, cur in pull_plan:
            if cur and cur != repo_branch:
                # -C: the server mirrors origin, so a local copy of the branch
                # left from an earlier visit is reset to origin's, not merged.
                ok_s, out_s = _git(["switch", "-C", repo_branch, "--track", f"origin/{repo_branch}"], rp)
                combined_out.append(f"[{rp.name}] switch {cur} -> {repo_branch}: {out_s[-200:]}")
                if not ok_s:
                    all_git_ok = False
                    log.warning("git switch %s failed on %s: %s", repo_branch, rp.name, out_s[-200:])
                    break
                switched[rp] = "" if cur == "HEAD" else cur
            ok_r, out_r = _git(["pull", "origin", repo_branch], rp)
            combined_out.append(f"[{rp.name}] {out_r[-300:]}")
            if not ok_r:
                all_git_ok = False
                log.warning("git pull failed on %s: %s", rp.name, out_r[-200:])

        add_step("Git pull (all repos)", all_git_ok, " | ".join(combined_out)[-500:])

        if not all_git_ok and switched:
            # Put every switched repo back where it was, so a failed switch does
            # not leave the services running a mix of two branches.
            undo: list[str] = []
            undo_ok = True
            for rp, prev in switched.items():
                # A branch is restored by name, a detached HEAD by its commit.
                back = prev or (from_commit if rp == REPO_PATH else extra_from_commits.get(str(rp), ""))
                ok_u, out_u = _git(["checkout", back], rp) if back else (False, "no previous ref")
                undo_ok = undo_ok and ok_u
                undo.append(f"[{rp.name}] {back[:12]}: {out_u[-150:]}")
            add_step("Undo branch switch", undo_ok, " | ".join(undo)[-500:])

        # Install any new packages added to requirements.txt since last deploy
        pip_ok   = True
        pip_msgs: list[str] = []
        for rp in _ALL_REPO_PATHS:
            req = rp / "requirements.txt"
            if not req.exists():
                continue
            try:
                r = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-r", str(req), "--quiet"],
                    capture_output=True, text=True,
                    timeout=300,
                    creationflags=CREATE_NO_WINDOW,
                )
                if r.returncode != 0:
                    pip_ok = False
                    pip_msgs.append(f"[{rp.name}] FAILED: {(r.stdout + r.stderr).strip()[-200:]}")
                    log.warning("pip install failed for %s: %s", rp.name, (r.stdout + r.stderr).strip()[-200:])
                else:
                    pip_msgs.append(f"[{rp.name}] ok")
            except subprocess.TimeoutExpired:
                pip_ok = False
                pip_msgs.append(f"[{rp.name}] timed out")
        add_step("pip install (all repos)", pip_ok, " | ".join(pip_msgs)[-500:])

        # Self-update: copy manage_server.py + templates/static from UI repo
        ok_su, msg_su, _restart_manage = _self_update_manage()
        add_step("Self-update manage server", ok_su, msg_su)

    else:
        # Rollback: primary repo to target_hash, engine repos to their last_good commits
        last_good = read_last_good()
        lg_repos = last_good.get("repos", {})

        ok_p, out_p = _git(["checkout", target_hash])
        combined_out.append(f"[{REPO_PATH.name}] {out_p[-300:]}")
        if not ok_p:
            all_git_ok = False

        for r in EXTRA_REPOS:
            rp_str = str(r["path"])
            lg_hash = lg_repos.get(rp_str, {}).get("commit_hash", "")
            if lg_hash:
                ok_r, out_r = _git(["checkout", lg_hash], r["path"])
                combined_out.append(f"[{r['path'].name}] checkout {lg_hash[:8]}: {out_r[-200:]}")
                if not ok_r:
                    log.warning("git checkout %s on %s failed: %s", lg_hash[:8], r["path"].name, out_r)
            else:
                combined_out.append(f"[{r['path'].name}] no last_good — left at HEAD")

        label = f"Git checkout {(target_hash or '')[:8]} (ui) + last_good (engines)"
        add_step(label, all_git_ok, " | ".join(combined_out)[-500:])

    git_lines = "\n".join(combined_out).splitlines()

    if not all_git_ok:
        ok_r, msg_r = start_all_services()
        add_step("Restore services", ok_r, msg_r)
        _audit("error", "restored" if ok_r else "failed", "not_checked", 0)
        return {"status": "error", "steps": steps, "from_commit": from_commit, "to_commit": to_commit}

    to_commit = git_current_head()

    # ── Step 4: start all services ────────────────────────────────────────────
    ok, msg = start_all_services()
    add_step("Start services", ok, msg)
    if not ok:
        _audit("error", "failed", "not_checked", 0)
        return {"status": "error", "steps": steps, "from_commit": from_commit, "to_commit": to_commit}

    # Wait for Flask to bind after Windows service reports RUNNING
    time.sleep(8)

    # ── Step 5: health check ──────────────────────────────────────────────────
    h = health_check()
    add_step(
        "Health check",
        h["healthy"],
        f"HTTP {h.get('http_status')} in {h.get('elapsed_ms')}ms",
    )

    if h["healthy"]:
        entries = git_log(1)
        short = entries[0]["short_hash"] if entries else to_commit[:8]
        cmsg = entries[0]["subject"] if entries else ""
        extra_to_commits = {str(r["path"]): git_current_head(r["path"]) for r in EXTRA_REPOS}
        write_last_good(to_commit, short, cmsg, username, extra_to_commits)
        if action == "pull" and branch and branch != GIT_BRANCH:
            try:
                save_branch(branch)
                add_step("Save branch", True, f"manage_config.json now pulls '{branch}'")
            except Exception as exc:
                log.exception("Could not save branch %s to manage_config.json", branch)
                add_step("Save branch", False, f"deployed, but manage_config.json not updated: {exc}")
                _audit("warning_branch_not_saved", "running", "healthy", h.get("http_status", 0))
                return {
                    "status": "warning",
                    "steps": steps,
                    "from_commit": from_commit,
                    "to_commit": to_commit,
                    "message": (
                        f"Deployed '{branch}', but manage_config.json could not be updated. "
                        f"Set git_branch to '{branch}' in it, then restart the manage service "
                        "(nssm restart netsim-astra-manage) to load any updated console code."
                    ),
                }
        _audit("success", "running", "healthy", h.get("http_status", 0))
        return {"status": "success", "steps": steps, "from_commit": from_commit, "to_commit": to_commit, "restart_manage": _restart_manage}

    # ── Auto-rollback: try from_commit first ──────────────────────────────────
    add_step("Auto-rollback triggered", False, "Health failed — attempting rollback")

    ok_rb, msg_rb, h_rb = auto_rollback(from_commit, extra_from_commits)
    add_step(f"Rollback to from_commit {from_commit[:8]}", ok_rb, msg_rb)

    if ok_rb:
        # The rollback checks out commits. A repo that was switched off a branch
        # goes back onto it: the same commit, so nothing needs restarting.
        for rp, prev in switched.items():
            if prev:
                _git(["checkout", prev], rp)
        _audit("warning_auto_rolled_back", "running", "healthy", h_rb.get("http_status", 0))
        return {
            "status": "warning",
            "steps": steps,
            "from_commit": from_commit,
            "to_commit": to_commit,
            "rolled_back_to": from_commit,
            "message": f"Deploy failed health check. Auto-rolled back to {from_commit[:8]}.",
        }

    # ── Auto-rollback: try last_good as fallback ──────────────────────────────
    last_good = read_last_good()
    last_good_hash = last_good.get("commit_hash")
    lg_repos = last_good.get("repos", {})
    lg_extra: dict[str, str] = {
        rp_str: info.get("commit_hash", "") for rp_str, info in lg_repos.items() if rp_str != str(REPO_PATH)
    }

    if last_good_hash and last_good_hash != from_commit:
        ok_lg, msg_lg, h_lg = auto_rollback(last_good_hash, lg_extra)
        add_step(f"Rollback to last_good {last_good_hash[:8]}", ok_lg, msg_lg)
        if ok_lg:
            _audit("warning_auto_rolled_back", "running", "healthy", h_lg.get("http_status", 0))
            return {
                "status": "warning",
                "steps": steps,
                "from_commit": from_commit,
                "to_commit": to_commit,
                "rolled_back_to": last_good_hash,
                "message": (
                    f"Deploy failed health check. from_commit rollback also failed. "
                    f"Rolled back to last_good {last_good_hash[:8]}."
                ),
            }

    # ── Both rollbacks failed ─────────────────────────────────────────────────
    _audit("critical", "unknown", "failed", 0)
    return {
        "status": "critical",
        "steps": steps,
        "from_commit": from_commit,
        "to_commit": to_commit,
        "last_good_hash": last_good_hash,
        "message": (
            "CRITICAL: Deploy failed and all auto-rollback attempts failed. "
            f"Last known good commit: {last_good_hash or 'none'}. "
            "Manual intervention required."
        ),
    }


# ── User data lifecycle (SEC-031) ──────────────────────────────────────────────
#
# Reads the same projects/ tree the UI app writes, so this console needs no
# access to Keycloak. Last-login comes from projects/<sub>/account.json, stamped
# by the UI app at login, rather than from Keycloak's event log -- which expires
# after 30 days and would therefore go blank for exactly the dormant accounts
# this page exists to find.
#
# Deletion here removes data only, never the account. Retention is an
# administrator's judgement: a user who may return can be left alone.

USERS_ROOT = REPO_PATH / "projects"
ACCOUNT_RECORD_FILENAME = "account.json"
USER_SETTINGS_FILENAME = "UserSettings.json"
DATA_EVENTS_FILE = USAGE_LOG_DIR / "data_events.jsonl"


def _resolve_user_dir(sub: str) -> Path | None:
    """Resolve a subject to its folder, or None if it escapes the projects root.

    The subject arrives in the URL. Every route below passes it through here
    first: without this, "../.." would let an administrator export or delete
    arbitrary directories on the server through a data-management page.
    """
    if not sub or sub in (".", "..") or "/" in sub or "\\" in sub or chr(0) in sub:
        return None
    try:
        candidate = (USERS_ROOT / sub).resolve()
        root = USERS_ROOT.resolve()
    except OSError:
        return None
    if candidate.parent != root or not candidate.is_dir():
        return None
    return candidate


def _dir_size(path: Path) -> tuple[int, int]:
    """Return (bytes, file count) for a directory tree."""
    total = files = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
                files += 1
            except OSError:
                continue
    return total, files


def _usage_names_by_sub() -> dict:
    """Map subject -> (username, last activity) from the usage log.

    Folders created before account.json existed have no record, so without this
    every pre-existing user would render as an unnamed row. The usage log
    carries both user_name and user_sub, so it back-fills them.
    """
    out = {}
    for path in (USAGE_PREV, USAGE_ACTIVE):
        if not path.exists():
            continue
        try:
            with open(path, encoding="utf-8", newline="") as fh:
                reader = csv.reader(fh)
                # A v1-headed file can still hold v2 rows (see _usage_row_schemas);
                # resolve each row by its width rather than by the header alone.
                schemas = _usage_row_schemas(next(reader, None))
                if not schemas:
                    continue
                for row in reader:
                    schema = schemas.get(len(row))
                    if schema is None or "user_sub" not in schema[1]:
                        continue
                    idx = schema[1]
                    sub = row[idx["user_sub"]].strip()
                    if not sub:
                        continue
                    name = row[idx["user_name"]].strip() if "user_name" in idx else ""
                    when = row[idx["time"]].strip() if "time" in idx else ""
                    prev = out.get(sub)
                    if prev is None or when > prev[1]:
                        out[sub] = (name or (prev[0] if prev else ""), when)
        except (OSError, csv.Error):
            continue
    return out


def _days_since(iso: str) -> int | None:
    if not iso:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            when = datetime.strptime(iso, fmt)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return max(0, (datetime.now(timezone.utc) - when).days)
        except ValueError:
            continue
    return None


def collect_user_rows() -> list:
    """One row per user folder, sorted most-dormant first."""
    if not USERS_ROOT.is_dir():
        return []

    fallback = _usage_names_by_sub()
    rows = []
    for folder in sorted(USERS_ROOT.iterdir()):
        if not folder.is_dir() or folder.name.startswith("_"):
            continue
        sub = folder.name

        account = {}
        record = folder / ACCOUNT_RECORD_FILENAME
        if record.exists():
            try:
                account = json.loads(record.read_text(encoding="utf-8")) or {}
            except (OSError, ValueError):
                account = {}

        fb_name, fb_when = fallback.get(sub, ("", ""))
        last_login = account.get("last_login") or ""
        last_activity = max(filter(None, [last_login, fb_when]), default="")
        size_bytes, file_count = _dir_size(folder)

        rows.append(
            {
                "sub": sub,
                "username": account.get("username") or fb_name or "",
                "email": account.get("email") or "",
                "name": account.get("name") or "",
                "first_seen": account.get("first_seen") or "",
                "last_login": last_login,
                "last_activity": last_activity,
                "days_since": _days_since(last_activity),
                "login_count": account.get("login_count") or 0,
                "projects": sum(1 for p in folder.iterdir() if p.is_dir()),
                "files": file_count,
                "bytes": size_bytes,
                # A folder with no record and no usage rows predates account.json
                # and has never run a simulation since -- the strongest signal
                # that it is an orphan, so it is surfaced rather than inferred.
                "orphaned": not account and not fb_name,
            }
        )

    rows.sort(key=lambda r: (-1 if r["days_since"] is None else r["days_since"]), reverse=True)
    return rows


def write_data_event(*, action: str, target_sub: str, target_name: str, detail: dict) -> None:
    """Append a data-lifecycle audit event. Never raises into the caller.

    Written in the same format and to the same file as the UI app's
    self-service events, so one file answers "who touched this user's data"
    regardless of which application did it.

    With the network allowlist declined (constraint C-2), this is the control
    that makes administrator access to customer data reconstructable. It is not
    optional decoration on these routes.
    """
    user = session.get("user") or {}
    entry = {
        "time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "action": action,
        "user_name": target_name,
        "user_sub": target_sub,
        "actor_name": user.get("username", "unknown"),
        "actor_sub": user.get("sub", ""),
        "self_service": False,
        "source_ip": request.remote_addr or "",
        "detail": detail,
    }
    try:
        USAGE_LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(DATA_EVENTS_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + chr(10))
    except Exception as exc:  # noqa: BLE001 - audit must not break the action
        log.error("Failed to write data event %s for %s: %s", action, target_sub, exc)


# ── Auth routes ────────────────────────────────────────────────────────────────


@APP.route("/manage/login")
def manage_login():
    if DEV_BYPASS:
        return redirect(url_for("manage_index"))
    # Authlib persists the nonce against the OAuth state and checks it in
    # authorize_access_token(). Not stored in the session: an unread key here
    # reads as "the nonce is never validated" and it is. Mirrors /login.
    nonce = secrets.token_urlsafe(16)
    redirect_uri = url_for("manage_callback", _external=True)
    return oauth.keycloak.authorize_redirect(redirect_uri, nonce=nonce)


@APP.route("/manage/callback")
def manage_callback():
    if DEV_BYPASS:
        return redirect(url_for("manage_index"))
    try:
        token = oauth.keycloak.authorize_access_token()

        # authorize_access_token() has already validated the ID Token. Its claims
        # are the authoritative identity; the UserInfo endpoint is a separate
        # request and is not a substitute for them. Mirrors satellite_planner.py.
        id_claims = token.get("userinfo") or {}
        id_sub = id_claims.get("sub")
        if not id_sub:
            log.warning("OIDC callback rejected: no validated ID Token subject")
            # Returned rather than aborted: the surrounding handler catches
            # Exception, and abort() would be reported as a 500.
            return "Authentication failed.", 401

        userinfo = oauth.keycloak.get(f"{ISSUER}/protocol/openid-connect/userinfo").json()

        # OIDC Core 5.3.2: the UserInfo subject MUST match the ID Token subject.
        if userinfo.get("sub") != id_sub:
            log.warning("OIDC callback rejected: UserInfo subject does not match ID Token subject")
            return "Authentication failed.", 401

        payload = _jwt_payload(token.get("access_token", ""))
        roles = payload.get("realm_access", {}).get("roles", [])
        # The idle timeout applies only to a permanent session; auth_time is
        # the anchor for the absolute cap in _enforce_absolute_session_lifetime.
        session.permanent = True
        session["auth_time"] = time.time()
        session["token"] = {"id_token": token.get("id_token", "")}
        session["user"] = {
            # Bound to the validated ID Token, not to the UserInfo response.
            "sub": id_sub,
            "username": userinfo.get("preferred_username", ""),
            "roles": roles,
        }
        log.info("Login: user=%s roles=%s", session["user"]["username"], roles)
    except Exception:
        log.exception("OIDC callback error")
        return "Authentication error. Please try again.", 500

    next_url = session.pop("next", url_for("manage_index"))
    return redirect(next_url)


@APP.route("/manage/logout")
def manage_logout():
    id_token = session.get("token", {}).get("id_token", "")
    session.clear()
    if DEV_BYPASS:
        return redirect(url_for("manage_index"))
    params: dict = {"post_logout_redirect_uri": url_for("manage_index", _external=True)}
    if id_token:
        params["id_token_hint"] = id_token
    return redirect(f"{ISSUER}/protocol/openid-connect/logout?{urlencode(params)}")


# ── Root redirect ──────────────────────────────────────────────────────────────


@APP.route("/")
def root_redirect():
    return redirect(url_for("manage_index"))


# ── Dashboard ──────────────────────────────────────────────────────────────────


@APP.route("/manage")
@admin_required
def manage_index():
    return render_template(
        "manage/dashboard.html",
        branch=GIT_BRANCH,
        service=SERVICE_NAME,
        extra_repos=EXTRA_REPOS,
        csrf_token=_csrf_token(),
    )


# ── API routes ─────────────────────────────────────────────────────────────────


@APP.route("/manage/api/status")
@admin_required
def api_status():
    return jsonify(git_status())


@APP.route("/manage/api/log")
@admin_required
def api_log():
    return jsonify(git_log(20))


@APP.route("/manage/api/last_good")
@admin_required
def api_last_good():
    return jsonify(read_last_good())


@APP.route("/manage/api/health")
@admin_required
def api_health():
    return jsonify(health_check())


@APP.route("/manage/api/repos_status")
@admin_required
def api_repos_status():
    """Return branch / commit / service state for all managed repos."""
    results = []

    _, head = _git(["rev-parse", "--short", "HEAD"])
    _, branch = _git(["rev-parse", "--abbrev-ref", "HEAD"])
    _, msg = _git(["log", "-1", "--format=%s"])
    results.append(
        {
            "label": "ui",
            "repo_path": str(REPO_PATH),
            "service_name": SERVICE_NAME,
            "short_hash": head.strip(),
            "branch": branch.strip(),
            "commit_msg": msg.strip(),
            "service_state": _sc_state(SERVICE_NAME),
            "primary": True,
        }
    )

    for r in EXTRA_REPOS:
        rp = r["path"]
        svc = r["service_name"]
        _, h = _git(["rev-parse", "--short", "HEAD"], rp)
        _, br = _git(["rev-parse", "--abbrev-ref", "HEAD"], rp)
        _, m = _git(["log", "-1", "--format=%s"], rp)
        results.append(
            {
                "label": rp.name,
                "repo_path": str(rp),
                "service_name": svc,
                "short_hash": h.strip(),
                "branch": br.strip(),
                "commit_msg": m.strip(),
                "service_state": _sc_state(svc) if svc else "N/A",
                "primary": False,
            }
        )

    return jsonify(results)


# ── Service log tailing ────────────────────────────────────────────────────────

LOG_TAIL_DEFAULT_LINES = 50
LOG_TAIL_MAX_LINES = 500
_LOG_TAIL_MAX_BYTES = 1_000_000  # read at most this much from the end of a file

# Multi-repo deploys (deploy.ps1) write logs\stdout.log; the older single-repo
# install bat wrote logs\app_stdout.log for the UI service. Check both names.
_LOG_FILE_CANDIDATES = {
    "stdout": ("stdout.log", "app_stdout.log"),
    "stderr": ("stderr.log", "app_stderr.log"),
}


def _tail_lines(path: Path, n: int) -> list[str]:
    """Return the last n lines of path, reading only the tail of the file."""
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        pos = fh.tell()
        data = b""
        while pos > 0 and data.count(b"\n") <= n and len(data) < _LOG_TAIL_MAX_BYTES:
            step = min(65536, pos)
            pos -= step
            fh.seek(pos)
            data = fh.read(step) + data
    text = data.decode("utf-8", errors="replace")
    if pos == 0:
        text = text.removeprefix("\N{ZERO WIDTH NO-BREAK SPACE}")  # UTF-8 BOM
    return text.splitlines()[-n:]


def _tail_stream(repo_path: Path, stream: str, n: int) -> dict:
    """Tail one service stream ('stdout' or 'stderr'). Returns a JSON-safe dict."""
    log_dir = repo_path / "logs"
    path = next(
        (log_dir / name for name in _LOG_FILE_CANDIDATES[stream] if (log_dir / name).exists()),
        None,
    )
    if path is None:
        return {"file": None, "lines": [], "error": f"No {stream} log file found in {log_dir}"}
    try:
        st = path.stat()
        return {
            "file": str(path),
            "lines": _tail_lines(path, n),
            "size_bytes": st.st_size,
            "modified": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
            "error": None,
        }
    except OSError as exc:
        return {"file": str(path), "lines": [], "error": str(exc)}


@APP.route("/manage/logs")
@admin_required
def manage_logs():
    return render_template("manage/logs.html", csrf_token=_csrf_token())


@APP.route("/manage/api/service-logs")
@admin_required
def api_service_logs():
    """Tail stdout/stderr logs of all managed services (UI + engines)."""
    try:
        n = int(request.args.get("lines", LOG_TAIL_DEFAULT_LINES))
    except ValueError:
        n = LOG_TAIL_DEFAULT_LINES
    n = max(1, min(n, LOG_TAIL_MAX_LINES))

    services = [{"label": REPO_PATH.name, "path": REPO_PATH, "service_name": SERVICE_NAME}]
    services += [
        {"label": r["path"].name, "path": r["path"], "service_name": r["service_name"]}
        for r in EXTRA_REPOS
    ]

    results = []
    for svc in services:
        results.append(
            {
                "label": svc["label"],
                "service_name": svc["service_name"],
                "service_state": _sc_state(svc["service_name"]) if svc["service_name"] else "N/A",
                "stdout": _tail_stream(svc["path"], "stdout", n),
                "stderr": _tail_stream(svc["path"], "stderr", n),
            }
        )
    return jsonify({"lines": n, "services": results})


# ── Usage log viewer ───────────────────────────────────────────────────────────

def _usage_cutoff(range_key: str) -> datetime:
    """Range cutoff in Manage Server LOCAL time (users are IST); rows stored UTC."""
    now = datetime.now().astimezone()
    if range_key == "7d":
        return now - timedelta(days=7)
    if range_key == "30d":
        return now - timedelta(days=30)
    if range_key == "3m":
        return now - timedelta(days=90)
    # "today" (and default): local midnight -> now
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _usage_parse_time(s):
    """Parse a stored ISO-UTC timestamp to an aware datetime, or None."""
    if not s:
        return None
    t = s.strip()
    try:
        if t.endswith("Z"):
            return datetime.strptime(t, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        dt = datetime.fromisoformat(t)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _usage_snapshot():
    """Copy live log files to a temp dir so we never hold them open while the UI
    app rotates (Windows lock safety). Returns (tempdir, [(path, is_active), ...])
    ordered OLDEST-first (prev, then active)."""
    tmp = tempfile.mkdtemp(prefix="usage_snap_")
    files = []
    for src, name, is_active in ((USAGE_PREV, "prev.csv", False),
                                 (USAGE_ACTIVE, "active.csv", True)):
        if src.exists():
            dst = Path(tmp) / name
            try:
                shutil.copy2(src, dst)
                files.append((dst, is_active))
            except OSError as exc:
                log.warning("usage snapshot copy failed for %s: %s", src, exc)
    return tmp, files


def _usage_row_schemas(header_row) -> dict:
    """Map row width -> (header_list, index_map) for rows a file may contain.

    The writer only writes a header when it creates a file, so a log begun
    under v1 keeps its 12-column header while every row appended after the
    v2 bump carries 14 columns. Schemas only ever append columns, so any
    known schema that extends the file's header describes such a row; width
    tells them apart. Without this every post-bump row in a pre-bump file was
    dropped as malformed and the usage page stopped at the upgrade date.
    """
    file_header = tuple(header_row) if header_row else ()
    if file_header not in USAGE_KNOWN_HEADERS:
        return {}
    schemas = {}
    for known in USAGE_KNOWN_HEADERS:
        if known[: len(file_header)] == file_header:
            header = list(known)
            schemas[len(header)] = (header, {name: i for i, name in enumerate(header)})
    return schemas


def _usage_iter_inrange(files, cutoff):
    """Yield in-range rows (normalized to USAGE_NEWEST_HEADER dicts), oldest-first.
    Header-versioned per file; malformed rows dropped (the active file's torn final
    row silently, others logged as corruption)."""
    for path, is_active in files:
        try:
            with open(path, "r", encoding="utf-8", newline="") as f:
                reader = csv.reader(f)
                schemas = _usage_row_schemas(next(reader, None))
                if not schemas:
                    log.warning("unsupported usage-log schema in %s; skipping file", path.name)
                    continue
                pending, have = None, False
                for cur in reader:
                    if have:
                        yield from _usage_row_if_inrange(pending, schemas, cutoff, False, path.name)
                    pending, have = cur, True
                if have:  # last physical row of the ACTIVE file may be a mid-write torn row
                    yield from _usage_row_if_inrange(pending, schemas, cutoff, is_active, path.name)
        except OSError as exc:
            log.warning("usage scan failed for %s: %s", path, exc)


def _usage_row_if_inrange(row, schemas, cutoff, is_last, fname):
    schema = schemas.get(len(row))
    idx = schema[1] if schema else None
    t = _usage_parse_time(row[idx["time"]]) if idx else None
    if t is None:
        if not is_last:
            log.warning("dropping malformed usage row in %s", fname)
        return
    if t < cutoff:
        return
    yield {col: (row[idx[col]] if col in idx and idx[col] < len(row) else "")
           for col in USAGE_NEWEST_HEADER}


def _usage_collect(files, cutoff, cap):
    """Consume in-range rows: full-range total + summary, newest-`cap` for display."""
    from collections import Counter, deque
    display = deque(maxlen=cap)
    total = 0
    by_analysis, by_constellation, users = Counter(), Counter(), set()
    for d in _usage_iter_inrange(files, cutoff):
        total += 1
        display.append(d)
        users.add(d.get("user_name", ""))
        if d.get("analysis_mode"):
            by_analysis[d["analysis_mode"]] += 1
        if d.get("constellation_type"):
            by_constellation[d["constellation_type"]] += 1
    rows = list(display)
    rows.reverse()  # newest-first for the table
    summary = {
        "total_runs": total,
        "unique_users": len(users),
        "by_analysis_mode": dict(by_analysis),
        "by_constellation_type": dict(by_constellation),
    }
    return rows, total, summary


def _usage_stream_csv(tmp, files, cutoff):
    """Stream the full filtered range as CSV, normalized to one header. Cleans up
    the snapshot when exhausted."""
    try:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(USAGE_NEWEST_HEADER)
        yield buf.getvalue()
        buf.seek(0); buf.truncate(0)
        for d in _usage_iter_inrange(files, cutoff):
            w.writerow([d.get(c, "") for c in USAGE_NEWEST_HEADER])
            yield buf.getvalue()
            buf.seek(0); buf.truncate(0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@APP.route("/manage/usage")
@admin_required
def manage_usage():
    return render_template("manage/usage.html", csrf_token=_csrf_token())


@APP.route("/manage/api/usage")
@admin_required
def api_usage():
    range_key = request.args.get("range", "today")
    if range_key not in USAGE_RANGES:
        range_key = "today"
    cutoff = _usage_cutoff(range_key)
    tmp, files = _usage_snapshot()

    if request.args.get("download") == "csv":
        gen = _usage_stream_csv(tmp, files, cutoff)  # generator cleans up tmp
        return Response(
            stream_with_context(gen),
            mimetype="text/csv",
            headers={"Content-Disposition": f'attachment; filename="usage_{range_key}.csv"'},
        )

    try:
        rows, total, summary = _usage_collect(files, cutoff, USAGE_ROW_CAP)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return jsonify({
        "range": range_key,
        "tz": datetime.now().astimezone().tzname() or "local",
        "columns": USAGE_NEWEST_HEADER,
        "rows": rows,
        "total": total,
        "truncated": total > len(rows),
        "cap": USAGE_ROW_CAP,
        "summary": summary,
    })



# ── User data lifecycle routes (SEC-031) ───────────────────────────────────────


@APP.route("/manage/users")
@admin_required
def manage_users():
    return render_template("manage/users.html", csrf_token=_csrf_token())


@APP.route("/manage/api/users")
@admin_required
def api_users():
    rows = collect_user_rows()
    # Viewing the list is itself access to information about customer data, and
    # with no network restriction in front of this console (constraint C-2) the
    # log is what makes that reconstructable. Recorded once per view, in
    # aggregate -- a row per user would bury the export and delete events.
    write_data_event(
        action="admin_user_list_viewed",
        target_sub="",
        target_name="",
        detail={"users": len(rows), "total_bytes": sum(r["bytes"] for r in rows)},
    )
    return jsonify({"users": rows})


@APP.route("/manage/api/users/<sub>/export")
@admin_required
def api_user_export(sub: str):
    folder = _resolve_user_dir(sub)
    if folder is None:
        return jsonify({"error": "Unknown user."}), 404

    size_bytes, file_count = _dir_size(folder)
    buffer = io.BytesIO()
    redacted = 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob("*")):
            if not path.is_file():
                continue
            arcname = path.relative_to(folder).as_posix()
            # UserSettings.json holds the user's own third-party API tokens.
            # An administrator exporting someone else's data must not receive
            # them, or this page becomes a credential-harvesting tool. Replaced
            # with a note rather than dropped, so the export does not silently
            # look complete. The user can export their own copy in full.
            if path.name == USER_SETTINGS_FILENAME:
                archive.writestr(
                    arcname + ".REDACTED.txt",
                    "Withheld from an administrator-initiated export: this file holds "
                    "the user's own third-party API tokens." + chr(10) +
                    "The user can export it themselves from within the application." + chr(10),
                )
                redacted += 1
                continue
            try:
                archive.write(path, arcname)
            except OSError:
                log.warning("Skipped unreadable file in export: %s", arcname)
    buffer.seek(0)

    write_data_event(
        action="admin_data_export",
        target_sub=sub,
        target_name=request.args.get("username", ""),
        detail={"files": file_count, "bytes": size_bytes, "redacted_files": redacted},
    )

    return Response(
        buffer.getvalue(),
        mimetype="application/zip",
        headers={"Content-Disposition": 'attachment; filename="astra-user-' + sub + '.zip"'},
    )


@APP.route("/manage/api/users/<sub>/delete", methods=["POST"])
@admin_required
def api_user_delete(sub: str):
    folder = _resolve_user_dir(sub)
    if folder is None:
        return jsonify({"error": "Unknown user."}), 404

    # The subject must be typed back. This is irreversible and there is no
    # backup to restore from today (SEC-012).
    body = request.get_json(silent=True) or {}
    if str(body.get("confirm", "")).strip() != sub:
        return jsonify({"error": "Type the user id exactly to confirm. This cannot be undone."}), 400

    size_bytes, file_count = _dir_size(folder)
    projects = sum(1 for p in folder.iterdir() if p.is_dir())
    try:
        shutil.rmtree(folder)
    except OSError as exc:
        log.exception("Failed to delete user data for %s", sub)
        write_data_event(
            action="admin_data_delete_failed",
            target_sub=sub, target_name="", detail={"error": str(exc)},
        )
        return jsonify({"error": "Deletion failed: " + str(exc)}), 500

    write_data_event(
        action="admin_data_delete",
        target_sub=sub,
        target_name=str(body.get("username", "")),
        detail={"projects": projects, "files": file_count, "bytes": size_bytes},
    )
    return jsonify({"deleted": {"projects": projects, "files": file_count, "bytes": size_bytes}})

def _clear_logs_requested() -> bool:
    """The dashboard's "Clear service logs" option; on unless explicitly false."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return True
    return data.get("clear_logs", True) is not False


def _branch_requested() -> str | None:
    """The dashboard's branch field; None (keep the configured branch) when absent."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None
    value = data.get("branch")
    if value is None:
        return None
    return str(value).strip() or None


@APP.route("/manage/api/branches")
@admin_required
def api_branches():
    """Branches on origin (as of the last fetch), for the dashboard's branch field."""
    return jsonify({"configured": GIT_BRANCH, "branches": git_remote_branches()})


@APP.route("/manage/api/pull", methods=["POST"])
@admin_required
def api_pull():
    branch = _branch_requested()
    if branch is not None and not valid_branch_name(branch):
        return jsonify({"error": f"Not a valid branch name: {branch!r}", "status": "error"}), 400
    data = request.get_json(silent=True)
    expected = data.get("expected_branch") if isinstance(data, dict) else None
    if not acquire_lock():
        return jsonify({"error": "Deploy already in progress"}), 409
    # Checked under the lock: a page opened before another admin changed the
    # branch must not silently switch every repo back to the one it shows.
    if expected is not None and str(expected).strip() != GIT_BRANCH:
        release_lock()
        return jsonify({
            "error": f"The configured branch is now '{GIT_BRANCH}', not '{expected}'. Reload the page.",
            "status": "error",
            "code": "branch_changed",
            "configured": GIT_BRANCH,
        }), 412
    if branch == GIT_BRANCH:
        branch = None  # unchanged: each repo keeps the branch its config names
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
    restart_manage = False
    try:
        result = deploy_sequence(
            "pull", None, session["user"], ip, clear_logs=_clear_logs_requested(), branch=branch
        )
        restart_manage = result.pop("restart_manage", False)
        return jsonify(result)
    except Exception:
        log.exception("Unexpected error in deploy_sequence (pull)")
        return jsonify({"error": "Unexpected server error", "status": "error"}), 500
    finally:
        release_lock()
        if restart_manage:
            # Spawning `nssm restart` here does not work: NSSM kills the
            # service's whole process tree on stop, taking the spawned
            # nssm.exe with it before it can start the service again.
            # Exiting our own process instead lets NSSM's exit action
            # (Restart, the default) bring the service back up running the
            # updated manage_server.py.
            def _do_exit():
                time.sleep(5)
                log.info("manage_server.py updated — exiting so NSSM restarts the service with the new code")
                os._exit(0)
            threading.Thread(target=_do_exit, daemon=True).start()


@APP.route("/manage/api/restart", methods=["POST"])
@admin_required
def api_restart():
    """Stop and start all managed services at the current code version (no git pull)."""
    if not acquire_lock():
        return jsonify({"error": "Deploy already in progress"}), 409
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
    try:
        start_ts = time.time()
        user = session["user"]
        steps: list[dict] = []

        def add_step(name: str, ok: bool, msg: str = "") -> None:
            steps.append({"name": name, "success": ok, "message": msg})
            log.info("Step [%s] %s — %s", "OK" if ok else "FAIL", name, msg[:120])

        ok_stop, msg_stop = stop_all_services()
        add_step("Stop services", ok_stop, msg_stop)

        ok_tok, msg_tok = ensure_engine_token()
        add_step("Engine token", ok_tok, msg_tok)

        if _clear_logs_requested():
            ok_cl, msg_cl = clear_service_logs()
            add_step("Clear service logs", ok_cl, msg_cl)

        # Attempt the start even when the stop timed out — some services may
        # already be down and starting is the only way back to a good state.
        ok_start, msg_start = start_all_services()
        add_step("Start services", ok_start, msg_start)

        h = {"healthy": False, "http_status": 0, "elapsed_ms": 0}
        if ok_start:
            time.sleep(8)  # Wait for Flask to bind after the service reports RUNNING
            h = health_check()
            add_step(
                "Health check",
                h["healthy"],
                f"HTTP {h.get('http_status')} in {h.get('elapsed_ms')}ms",
            )

        status = "success" if (ok_stop and ok_tok and ok_start and h["healthy"]) else "error"
        head = git_current_head()
        write_audit_log(
            user=user.get("username", "unknown"),
            user_sub=user.get("sub", ""),
            ip=ip,
            action="restart",
            from_commit=head,
            to_commit=head,
            result=status,
            service_restart_result="running" if ok_start else "failed",
            health_result="healthy" if h["healthy"] else "failed",
            health_http_status=h.get("http_status", 0),
            duration_ms=int((time.time() - start_ts) * 1000),
            output_tail="",
        )
        message = (
            "Services restarted successfully"
            if status == "success"
            else "Restart finished with errors — check steps"
        )
        return jsonify({"status": status, "steps": steps, "message": message})
    except Exception:
        log.exception("Unexpected error in api_restart")
        return jsonify({"error": "Unexpected server error", "status": "error"}), 500
    finally:
        release_lock()


@APP.route("/manage/api/nginx")
@admin_required
def api_nginx():
    return jsonify(nginx_timeout_status())


@APP.route("/manage/api/nginx/fix-timeout", methods=["POST"])
@admin_required
def api_nginx_fix_timeout():
    """Raise the app's nginx proxy_read_timeout and reload nginx (no service restart)."""
    # The deploy lock keeps this from running while a pull or restart is.
    if not acquire_lock():
        return jsonify({"error": "Deploy already in progress"}), 409
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
    try:
        start_ts = time.time()
        user = session["user"]
        ok, steps, message = fix_nginx_app_timeout()
        head = git_current_head()
        write_audit_log(
            user=user.get("username", "unknown"),
            user_sub=user.get("sub", ""),
            ip=ip,
            action="nginx-timeout",
            from_commit=head,
            to_commit=head,
            result="success" if ok else "error",
            service_restart_result="not restarted",
            health_result="n/a",
            health_http_status=0,
            duration_ms=int((time.time() - start_ts) * 1000),
            output_tail=message[-500:],
        )
        return jsonify({"status": "success" if ok else "error", "steps": steps, "message": message})
    except Exception:
        log.exception("Unexpected error in api_nginx_fix_timeout")
        return jsonify({"error": "Unexpected server error", "status": "error"}), 500
    finally:
        release_lock()


@APP.route("/manage/nginx")
@admin_required
def manage_nginx():
    return render_template(
        "manage/nginx.html",
        csrf_token=_csrf_token(),
        kc_base=KEYCLOAK_BASE,
        kc_realm=KC_REALM,
    )


@APP.route("/manage/api/nginx/page")
@admin_required
def api_nginx_page():
    state = nginx_page_state()
    state["current_hosts"] = sorted(request_hosts())
    return jsonify(state)


@APP.route("/manage/api/nginx/hostnames", methods=["POST"])
@admin_required
def api_nginx_hostname_change():
    """Add or remove one of the app's hostnames in nginx.conf and reload nginx."""
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    action = data.get("action")
    if action not in ("add", "remove"):
        return jsonify({"error": "action must be 'add' or 'remove'", "status": "error"}), 400
    name = str(data.get("name") or "")
    # The deploy lock keeps this from running while a pull, restart or other
    # nginx edit is.
    if not acquire_lock():
        return jsonify({"error": "Deploy already in progress"}), 409
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
    try:
        start_ts = time.time()
        user = session["user"]
        ok, steps, message = change_nginx_hostname(name, action == "add", request_hosts())
        head = git_current_head()
        write_audit_log(
            user=user.get("username", "unknown"),
            user_sub=user.get("sub", ""),
            ip=ip,
            action=f"nginx-hostname-{action}",
            from_commit=head,
            to_commit=head,
            result="success" if ok else "error",
            service_restart_result="not restarted",
            health_result="n/a",
            health_http_status=0,
            duration_ms=int((time.time() - start_ts) * 1000),
            output_tail=f"{name.strip().lower()[:253]}: {message}"[-500:],
        )
        state = nginx_page_state()
        state["current_hosts"] = sorted(request_hosts())
        return jsonify({"status": "success" if ok else "error", "steps": steps, "message": message, "page": state})
    except Exception:
        log.exception("Unexpected error in api_nginx_hostname_change")
        return jsonify({"error": "Unexpected server error", "status": "error"}), 500
    finally:
        release_lock()


@APP.route("/manage/api/lock-status", methods=["GET"])
@admin_required
def api_lock_status():
    if LOCK_FILE.exists():
        age_s = int(time.time() - LOCK_FILE.stat().st_mtime)
        return jsonify({"locked": True, "age_seconds": age_s})
    return jsonify({"locked": False})


@APP.route("/manage/api/clear-lock", methods=["POST"])
@admin_required
def api_clear_lock():
    if not LOCK_FILE.exists():
        return jsonify({"cleared": False, "message": "No lock file present"})
    age_s = int(time.time() - LOCK_FILE.stat().st_mtime)
    LOCK_FILE.unlink(missing_ok=True)
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
    log.warning(
        "deploy.lock manually cleared by %s from %s (was %ds old)", session["user"].get("username", "?"), ip, age_s
    )
    return jsonify({"cleared": True, "message": f"Lock cleared (was {age_s}s old)"})


@APP.route("/manage/api/rollback", methods=["POST"])
@admin_required
def api_rollback():
    data = request.get_json(silent=True) or {}
    commit_hash = data.get("commit", "").strip()
    if not commit_hash:
        return jsonify({"error": "commit hash is required"}), 400
    if not git_validate_commit(commit_hash):
        return jsonify({"error": f"Not a valid commit object: {commit_hash!r}"}), 400
    if not acquire_lock():
        return jsonify({"error": "Deploy already in progress"}), 409
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
    try:
        result = deploy_sequence(
            "rollback", commit_hash, session["user"], ip, clear_logs=_clear_logs_requested()
        )
        return jsonify(result)
    except Exception:
        log.exception("Unexpected error in deploy_sequence (rollback)")
        return jsonify({"error": "Unexpected server error", "status": "error"}), 500
    finally:
        release_lock()


# ── Entry point ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    log.info("Starting management server on port %d (DEV_BYPASS=%s)", PORT, DEV_BYPASS)
    APP.run(host="127.0.0.1", port=PORT, debug=DEV_BYPASS)
