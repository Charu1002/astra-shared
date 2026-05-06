#!/usr/bin/env python3
"""
manage_server.py — NetSim Astra Management Server

Standalone Flask app (port 8500) for deploying and rolling back the main
application via git + NSSM service control.

Must be placed OUTSIDE the application repository.
Config: manage_config.json (beside this file)
Secrets: MANAGE_SECRET, MANAGE_KC_CLIENT_ID, MANAGE_KC_CLIENT_SECRET env vars
"""
from __future__ import annotations

import base64
import json
import logging
import os
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import urlencode

from authlib.integrations.flask_client import OAuth
from flask import (
    Flask, jsonify, redirect, render_template,
    request, session, url_for,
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
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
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

    # Guard: manager must NOT live inside the repo it manages.
    # Skip in dev bypass mode — manage_server.py may be inside the repo for local dev.
    if os.environ.get("MANAGE_DEV_BYPASS", "").strip() != "1":
        try:
            BASE_DIR.relative_to(repo)
            sys.exit(
                f"\nERROR: Manager is running from inside the repository.\n"
                f"  manage_server.py is at: {BASE_DIR}\n"
                f"  repo_path is:           {repo}\n"
                f"Move manage_server.py to a directory outside the repo (e.g. C:\\manage\\).\n"
            )
        except ValueError:
            pass  # Good — BASE_DIR is not inside the repo

    log.info("Config loaded: branch=%s service=%s repo=%s",
             cfg["git_branch"], cfg["service_name"], cfg["repo_path"])
    return cfg


CONFIG = _load_config()

REPO_PATH   = Path(CONFIG["repo_path"])
GIT_BRANCH  = CONFIG["git_branch"]
SERVICE_NAME = CONFIG["service_name"]
HEALTH_URL  = CONFIG["health_url"]

LOCK_FILE      = BASE_DIR / "deploy.lock"
LAST_GOOD_FILE = BASE_DIR / "last_good.json"
AUDIT_LOG_FILE = BASE_DIR / "manage_audit.log"

GIT_EXE = os.environ.get("GIT_EXE", "git")

STOP_TIMEOUT_S    = 30
START_TIMEOUT_S   = 60
HEALTH_TIMEOUT_S  = 10
LOCK_STALE_MIN    = 10

KEYCLOAK_BASE = "https://auth.netsim-astra.com/auth"
ISSUER        = f"{KEYCLOAK_BASE}/realms/Tetcos"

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

APP.config["SESSION_COOKIE_SECURE"]   = not DEV_BYPASS
APP.config["SESSION_COOKIE_HTTPONLY"] = True
APP.config["SESSION_COOKIE_SAMESITE"] = "Lax"
APP.config["PREFERRED_URL_SCHEME"]    = "http" if DEV_BYPASS else "https"

PORT = int(os.environ.get("MANAGE_PORT", 8500))

# ── Keycloak OIDC ──────────────────────────────────────────────────────────────

KC_CLIENT_ID     = os.environ.get("MANAGE_KC_CLIENT_ID", "manage-server")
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

# ── JWT payload decoder (for realm_access.roles from access token) ─────────────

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
    token = (
        request.headers.get("X-CSRF-Token", "")
        or request.form.get("csrf_token", "")
    )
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

def _git(args: list[str], timeout: int = 60) -> tuple[bool, str]:
    """Run a git command in REPO_PATH. Returns (success, combined output)."""
    try:
        result = subprocess.run(
            [GIT_EXE, "-C", str(REPO_PATH)] + args,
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


def git_current_head() -> str:
    ok, out = _git(["rev-parse", "HEAD"])
    return out.strip() if ok else ""


def git_validate_commit(hash_: str) -> bool:
    """Return True only if hash_ is a reachable commit object."""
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
            entries.append({
                "hash":       parts[0],
                "short_hash": parts[1],
                "subject":    parts[2],
                "author":     parts[3],
                "date":       parts[4].strip(),
            })
    return entries


_last_fetch_ts: float = 0.0
_FETCH_TTL_S: int = 300  # Only fetch from remote once every 5 minutes


def git_status() -> dict:
    """Fetch remote refs (at most once per 5 min) then return current repo state."""
    global _last_fetch_ts
    if time.time() - _last_fetch_ts > _FETCH_TTL_S:
        _git(["fetch", "origin"])
        _last_fetch_ts = time.time()
    _, head      = _git(["rev-parse", "HEAD"])
    _, short     = _git(["rev-parse", "--short", "HEAD"])
    _, branch    = _git(["rev-parse", "--abbrev-ref", "HEAD"])
    _, msg       = _git(["log", "-1", "--format=%s"])
    _, author    = _git(["log", "-1", "--format=%an"])
    _, date      = _git(["log", "-1", "--format=%ai"])
    ok_d, dirty  = _git(["status", "--porcelain"])
    ok_b, behind = _git(["rev-list", f"HEAD..origin/{GIT_BRANCH}", "--count"])
    return {
        "branch":       branch.strip() or GIT_BRANCH,
        "commit_hash":  head.strip(),
        "short_hash":   short.strip(),
        "commit_msg":   msg.strip(),
        "author":       author.strip(),
        "date":         date.strip(),
        "is_dirty":     bool(dirty.strip()) if ok_d else False,
        "commits_behind": int(behind.strip()) if ok_b and behind.strip().isdigit() else 0,
    }

# ── Service control ────────────────────────────────────────────────────────────

def _sc_state(name: str) -> str:
    """Return Windows service state string (RUNNING, STOPPED, …)."""
    try:
        r = subprocess.run(
            ["sc", "query", name],
            capture_output=True, text=True,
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
            capture_output=True, text=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=15,
        )
        return r.returncode == 0, (r.stdout + r.stderr).strip()
    except FileNotFoundError:
        return False, "nssm not found on PATH"
    except subprocess.TimeoutExpired:
        return False, f"nssm {cmd} timed out"


def stop_service_verified() -> tuple[bool, str]:
    if not SERVICE_NAME:
        return True, "No service configured (skipped)"
    ok, out = _nssm("stop", SERVICE_NAME)
    if not ok and "STOPPED" not in out:
        log.warning("nssm stop returned: %s", out)
    deadline = time.time() + STOP_TIMEOUT_S
    while time.time() < deadline:
        if _sc_state(SERVICE_NAME) == "STOPPED":
            return True, "Service stopped"
        time.sleep(2)
    return False, f"Service did not reach STOPPED within {STOP_TIMEOUT_S}s"


def start_service_verified() -> tuple[bool, str]:
    if not SERVICE_NAME:
        return True, "No service configured (skipped)"
    ok, out = _nssm("start", SERVICE_NAME)
    if not ok:
        log.warning("nssm start returned: %s", out)
    deadline = time.time() + START_TIMEOUT_S
    while time.time() < deadline:
        if _sc_state(SERVICE_NAME) == "RUNNING":
            return True, "Service running"
        time.sleep(2)
    return False, f"Service did not reach RUNNING within {START_TIMEOUT_S}s"

# ── Health check ───────────────────────────────────────────────────────────────

def health_check() -> dict:
    """GET health_url; healthy = server responds with any 2xx or 3xx status.
    A 302 redirect to login means the app is alive and auth is working.
    Does NOT follow redirects to avoid chasing external Keycloak URLs.
    """
    start = time.time()

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None  # Block redirect — treat 3xx as a valid response

    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(HEALTH_URL, timeout=HEALTH_TIMEOUT_S) as resp:
            elapsed = int((time.time() - start) * 1000)
            healthy = 200 <= resp.status < 400
            return {"healthy": healthy, "http_status": resp.status, "elapsed_ms": elapsed}
    except urllib.error.HTTPError as exc:
        elapsed = int((time.time() - start) * 1000)
        # 3xx with no-redirect handler raises HTTPError — still means app is up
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


def write_last_good(commit_hash: str, short_hash: str, msg: str, user: str) -> None:
    data = {
        "commit_hash": commit_hash,
        "short_hash":  short_hash,
        "commit_msg":  msg,
        "ts":          datetime.now(timezone.utc).isoformat(),
        "user":        user,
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
) -> None:
    entry = {
        "timestamp":              datetime.now(timezone.utc).isoformat(),
        "user":                   user,
        "user_sub":               user_sub,
        "ip":                     ip,
        "action":                 action,
        "target_branch":          GIT_BRANCH,
        "from_commit":            from_commit,
        "to_commit":              to_commit,
        "result":                 result,
        "service_restart_result": service_restart_result,
        "health_result":          health_result,
        "health_http_status":     health_http_status,
        "duration_ms":            duration_ms,
        "output_tail":            output_tail,
    }
    try:
        with open(AUDIT_LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except Exception as exc:
        log.error("Failed to write audit log: %s", exc)

# ── Auto-rollback ──────────────────────────────────────────────────────────────

def auto_rollback(target_hash: str) -> tuple[bool, str, dict]:
    """
    git checkout <target_hash>, start service, run health check.
    Returns (success, message, health_result_dict).
    """
    ok_git, git_out = _git(["checkout", target_hash])
    if not ok_git:
        return False, f"git checkout failed: {git_out}", {}

    ok_start, msg_start = start_service_verified()
    if not ok_start:
        return False, f"Service failed to start after rollback: {msg_start}", {}

    h = health_check()
    if h["healthy"]:
        return True, f"Rolled back to {target_hash[:8]} — health OK", h
    return False, f"Health check failed after rollback to {target_hash[:8]}", h

# ── Deploy sequence ────────────────────────────────────────────────────────────

def deploy_sequence(
    action: str,
    target_hash: str | None,
    user: dict,
    ip: str,
) -> dict:
    """
    Full atomic deploy sequence with automatic rollback on health failure.

    Flow:
      1. Record from_commit
      2. Stop service
      3. git pull  OR  git checkout <hash>
      4. Start service
      5. Health check
         PASS → write last_good.json, return success
         FAIL → auto_rollback(from_commit)
                  PASS → return warning
                  FAIL → auto_rollback(last_good_hash)
                            PASS → return warning
                            FAIL → return critical

    Lock must be acquired by the caller. This function does NOT release the lock —
    the caller's try/finally handles that.
    """
    start_ts  = time.time()
    steps: list[dict] = []
    git_lines: list[str] = []
    username  = user.get("username", "unknown")
    user_sub  = user.get("sub", "")

    def add_step(name: str, ok: bool, msg: str = "") -> None:
        steps.append({"name": name, "success": ok, "message": msg})
        log.info("Step [%s] %s — %s", "OK" if ok else "FAIL", name, msg[:120])

    def _audit(result: str, svc: str, hr: str, hstatus: int) -> None:
        write_audit_log(
            user=username, user_sub=user_sub, ip=ip,
            action=action,
            from_commit=from_commit, to_commit=to_commit,
            result=result,
            service_restart_result=svc,
            health_result=hr, health_http_status=hstatus,
            duration_ms=int((time.time() - start_ts) * 1000),
            output_tail="\n".join(git_lines[-20:]),
        )

    # ── Step 1: record from_commit ─────────────────────────────────────────────
    from_commit = git_current_head()
    to_commit   = from_commit

    # ── Step 2: stop service ───────────────────────────────────────────────────
    ok, msg = stop_service_verified()
    add_step("Stop service", ok, msg)
    if not ok:
        _audit("error", "failed", "not_checked", 0)
        return {"status": "error", "steps": steps, "from_commit": from_commit, "to_commit": to_commit}

    # ── Step 3: git operation ──────────────────────────────────────────────────
    global _last_fetch_ts
    if action == "pull":
        _last_fetch_ts = 0.0  # Force fresh fetch on next status call
        ok, git_out = _git(["pull", "origin", GIT_BRANCH])
        add_step("Git pull", ok, git_out[-400:])
    else:
        ok, git_out = _git(["checkout", target_hash])
        add_step(f"Git checkout {(target_hash or '')[:8]}", ok, git_out[-400:])

    git_lines = git_out.splitlines()

    if not ok:
        ok_r, msg_r = start_service_verified()
        add_step("Restore service", ok_r, msg_r)
        _audit("error", "restored" if ok_r else "failed", "not_checked", 0)
        return {"status": "error", "steps": steps, "from_commit": from_commit, "to_commit": to_commit}

    to_commit = git_current_head()

    # ── Step 4: start service ──────────────────────────────────────────────────
    ok, msg = start_service_verified()
    add_step("Start service", ok, msg)
    if not ok:
        _audit("error", "failed", "not_checked", 0)
        return {"status": "error", "steps": steps, "from_commit": from_commit, "to_commit": to_commit}

    # Wait for Flask to bind to its port after the Windows service reports RUNNING
    time.sleep(8)

    # ── Step 5: health check ───────────────────────────────────────────────────
    h = health_check()
    add_step(
        "Health check", h["healthy"],
        f"HTTP {h.get('http_status')} in {h.get('elapsed_ms')}ms",
    )

    if h["healthy"]:
        # Grab commit message for last_good
        entries = git_log(1)
        short  = entries[0]["short_hash"] if entries else to_commit[:8]
        cmsg   = entries[0]["subject"]    if entries else ""
        write_last_good(to_commit, short, cmsg, username)
        _audit("success", "running", "healthy", h.get("http_status", 0))
        return {"status": "success", "steps": steps, "from_commit": from_commit, "to_commit": to_commit}

    # ── Auto-rollback: try from_commit first ───────────────────────────────────
    add_step("Auto-rollback triggered", False, "Health failed — attempting rollback")

    ok_rb, msg_rb, h_rb = auto_rollback(from_commit)
    add_step(f"Rollback to from_commit {from_commit[:8]}", ok_rb, msg_rb)

    if ok_rb:
        _audit("warning_auto_rolled_back", "running", "healthy", h_rb.get("http_status", 0))
        return {
            "status": "warning",
            "steps": steps,
            "from_commit": from_commit,
            "to_commit": to_commit,
            "rolled_back_to": from_commit,
            "message": f"Deploy failed health check. Auto-rolled back to {from_commit[:8]}.",
        }

    # ── Auto-rollback: try last_good as fallback ───────────────────────────────
    last_good      = read_last_good()
    last_good_hash = last_good.get("commit_hash")

    if last_good_hash and last_good_hash != from_commit:
        ok_lg, msg_lg, h_lg = auto_rollback(last_good_hash)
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

    # ── Both rollbacks failed ──────────────────────────────────────────────────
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

# ── Auth routes ────────────────────────────────────────────────────────────────

@APP.route("/manage/login")
def manage_login():
    if DEV_BYPASS:
        return redirect(url_for("manage_index"))
    nonce = secrets.token_urlsafe(16)
    session["oidc_nonce"] = nonce
    redirect_uri = url_for("manage_callback", _external=True)
    return oauth.keycloak.authorize_redirect(redirect_uri, nonce=nonce)


@APP.route("/manage/callback")
def manage_callback():
    if DEV_BYPASS:
        return redirect(url_for("manage_index"))
    try:
        token    = oauth.keycloak.authorize_access_token()
        userinfo = oauth.keycloak.get(f"{ISSUER}/protocol/openid-connect/userinfo").json()
        payload  = _jwt_payload(token.get("access_token", ""))
        roles    = payload.get("realm_access", {}).get("roles", [])
        session["token"] = {"id_token": token.get("id_token", "")}
        session["user"]  = {
            "sub":      userinfo.get("sub", ""),
            "username": userinfo.get("preferred_username", ""),
            "roles":    roles,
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


@APP.route("/manage/api/pull", methods=["POST"])
@admin_required
def api_pull():
    if not acquire_lock():
        return jsonify({"error": "Deploy already in progress"}), 409
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
    try:
        result = deploy_sequence("pull", None, session["user"], ip)
        return jsonify(result)
    except Exception:
        log.exception("Unexpected error in deploy_sequence (pull)")
        return jsonify({"error": "Unexpected server error", "status": "error"}), 500
    finally:
        release_lock()


@APP.route("/manage/api/rollback", methods=["POST"])
@admin_required
def api_rollback():
    data        = request.get_json(silent=True) or {}
    commit_hash = data.get("commit", "").strip()
    if not commit_hash:
        return jsonify({"error": "commit hash is required"}), 400
    if not git_validate_commit(commit_hash):
        return jsonify({"error": f"Not a valid commit object: {commit_hash!r}"}), 400
    if not acquire_lock():
        return jsonify({"error": "Deploy already in progress"}), 409
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
    try:
        result = deploy_sequence("rollback", commit_hash, session["user"], ip)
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
