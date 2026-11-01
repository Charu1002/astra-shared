#!/usr/bin/env python3
"""
E2E test fixtures for Playwright browser automation.
"""

import importlib.util
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Generator
from pathlib import Path

import pytest
import requests

# Project paths
PROJECT_ROOT = Path(__file__).parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Test configuration
SERVER_HOST = "127.0.0.1"
SERVER_PORT = int(os.environ.get("ASTRA_E2E_PORT", "8000"))
BASE_URL = f"http://{SERVER_HOST}:{SERVER_PORT}"
BASELINE_DIR = Path(__file__).parent / "baselines"
PLAYWRIGHT_AVAILABLE = importlib.util.find_spec("playwright") is not None

# Global server process reference for restart capability
_server_process: subprocess.Popen | None = None
_external_server = False


def is_port_in_use(port: int) -> bool:
    """Check if a port is in use."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex((SERVER_HOST, port)) == 0


def is_server_responding() -> bool:
    """Check if the server is actually responding to HTTP requests."""
    try:
        response = requests.get(f"{BASE_URL}/", timeout=5, allow_redirects=False)
        return response.status_code < 500
    except (requests.ConnectionError, requests.Timeout):
        return False


def wait_for_server(timeout: int = 30) -> bool:
    """Wait for the server to become available."""
    start = time.time()
    while time.time() - start < timeout:
        if is_port_in_use(SERVER_PORT):
            # Port in use, now check if it's actually responding
            time.sleep(1)  # Give server time to initialize
            if is_server_responding():
                return True
        time.sleep(0.5)
    return False


def start_server() -> subprocess.Popen:
    """Start the Flask server and return the process."""
    server_script = PROJECT_ROOT / "satellite_planner.py"
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    # The app runs here as a subprocess, so APP.config cannot be set from the
    # test process. DEV_AUTH_BYPASS is the out-of-process equivalent and is
    # restricted to loopback -- see _dev_auth_bypass_active(). It replaces the
    # former TESTING=1, which carried no host restriction at all (SEC-008).
    # This suite connects to 127.0.0.1, so the restriction is satisfied.
    env["DEV_AUTH_BYPASS"] = "1"
    env["PORT"] = str(SERVER_PORT)
    # DEV_AUTH_BYPASS covers authentication and CSRF but deliberately does not
    # skip rate limiting, so raise the limit rather than adding a fourth bypass
    # condition to the production guard. The knob already exists.
    env["CUSTOM_ANTENNA_RATE_LIMIT_COUNT"] = "100000"
    env.setdefault("FLASK_SECRET", "test-secret")

    # Use DEVNULL for stdout/stderr to prevent pipe buffer filling up.
    # When pipes fill up, the server blocks on print() calls, causing hangs
    # during long-running computations that output many progress messages.
    proc = subprocess.Popen(
        [sys.executable, str(server_script)],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    if not wait_for_server(timeout=30):
        proc.terminate()
        raise RuntimeError("Flask server failed to start within 30 seconds")

    return proc


def stop_server(proc: subprocess.Popen | None) -> None:
    """Stop the Flask server process."""
    if proc is not None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture(scope="session")
def flask_server() -> Generator[subprocess.Popen | None, None, None]:
    """
    Start Flask server for E2E tests.

    Starts the satellite_planner.py server in a subprocess.
    Waits for it to be ready before yielding.
    Terminates on test completion.
    """
    global _server_process, _external_server

    if is_port_in_use(SERVER_PORT):
        # Server already running (dev mode)
        _external_server = True
        yield None
        return

    _external_server = False
    _server_process = start_server()

    yield _server_process

    # Cleanup
    stop_server(_server_process)
    _server_process = None


@pytest.fixture(autouse=True)
def ensure_server_healthy(flask_server):
    """
    Auto-use fixture that checks server health before each test.

    If the server crashed, it will restart it.
    """
    global _server_process, _external_server

    if _external_server:
        # External server - don't try to restart
        if not is_server_responding():
            pytest.skip("External server not responding")
        yield
        return

    # Check if our managed server is still responding
    if not is_server_responding():
        # Server crashed - restart it
        stop_server(_server_process)
        time.sleep(1)  # Wait for port to be released
        _server_process = start_server()

    yield


@pytest.fixture(scope="session")
def browser(flask_server, request):
    """Provide a Playwright browser instance."""
    from playwright.sync_api import sync_playwright

    headed = request.config.getoption("--headed", default=False)
    slow_mo = request.config.getoption("--slowmo", default=0)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headed, slow_mo=slow_mo, args=["--no-sandbox", "--disable-gpu"])
        yield browser
        browser.close()


@pytest.fixture
def page(browser):
    """Provide a new browser page for each test."""
    context = browser.new_context(
        viewport={"width": 1920, "height": 1080},
        ignore_https_errors=True,
    )
    page = context.new_page()
    yield page
    page.close()
    context.close()


@pytest.fixture(scope="session")
def base_url() -> str:
    """Return the base URL for the Flask server."""
    return BASE_URL


@pytest.fixture
def baseline_dir() -> Path:
    """Return the baseline directory for screenshots."""
    return BASELINE_DIR


@pytest.fixture(scope="session")
def project_root() -> Path:
    """Return the project root directory."""
    return PROJECT_ROOT


def pytest_configure(config):
    """Create baseline directory if it doesn't exist."""
    BASELINE_DIR.mkdir(parents=True, exist_ok=True)


def pytest_ignore_collect(collection_path, config):
    """Do not import E2E modules when Playwright is unavailable.

    The E2E files import ``playwright.sync_api`` at module import time, so
    item-level skipping is too late. Ignoring collection keeps plain pytest
    runs green on machines that intentionally do not install browser tooling.
    """
    if PLAYWRIGHT_AVAILABLE:
        return False
    path = Path(str(collection_path))
    return path.suffix == ".py" and path.name.startswith("test_")


def pytest_collection_modifyitems(config, items):
    """
    Skip live API tests unless --live flag is provided.
    """
    if not config.getoption("--live", default=False):
        skip_live = pytest.mark.skip(reason="Live API tests disabled (use --live to enable)")
        for item in items:
            if "live" in item.keywords:
                item.add_marker(skip_live)


def pytest_addoption(parser):
    """Add custom command-line options.

    Uses try/except for options that may already be registered by the root
    conftest (pytest merges addoption calls from all conftest levels).
    """
    try:
        parser.addoption("--live", action="store_true", default=False, help="Enable live API tests (N2YO/CelesTrak)")
    except ValueError:
        pass  # Already registered
    try:
        parser.addoption(
            "--update-baselines",
            action="store_true",
            default=False,
            help="Update screenshot baselines instead of comparing",
        )
    except ValueError:
        pass  # Already registered by root conftest
    # Note: --headed and --slowmo are already provided by pytest-playwright


@pytest.fixture
def project_cleanup(project_root):
    """Clean up test projects before and after test."""
    project_dir = project_root / "projects"

    def cleanup():
        if project_dir.exists():
            # Saved projects live under a per-user directory. The suite runs as the dev
            # bypass user, so clean only that user's test_* projects - never other users'.
            for f in [*project_dir.glob("test_*"), *(project_dir / "dev-local-user").glob("test_*")]:
                try:
                    if f.is_dir():
                        shutil.rmtree(f)
                    elif f.is_file():
                        f.unlink()
                except OSError:
                    pass

    # Reset server session data (prevents large replay.json from being saved)
    try:
        requests.post(f"{BASE_URL}/reset_timesteps", timeout=5)
    except (requests.ConnectionError, requests.Timeout):
        pass  # Server might not be running yet

    cleanup()  # Before test (handle stale data from failed runs)
    yield
    cleanup()  # After test


@pytest.fixture
def csv_cleanup(project_root):
    """Clean up CSV files before and after test."""
    csv_files = ["point_analysis.csv", "coverage_grid.csv"]
    # Clean before test
    for f in csv_files:
        csv_path = project_root / f
        if csv_path.exists():
            try:
                csv_path.unlink()
            except OSError:
                pass
    yield
    # Clean after test (optional - keep files for debugging)


@pytest.fixture
def console_errors(page):
    """Collect browser console errors during test."""
    errors = []
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    yield errors
