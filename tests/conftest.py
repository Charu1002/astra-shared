#!/usr/bin/env python3
"""
Shared pytest fixtures for all tests.
"""

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# satellite_planner.py requires this at import time. Tests should be runnable
# from a clean shell without requiring callers to export app secrets.
os.environ.setdefault("FLASK_SECRET", "test-secret")

# Add project root, astra-shared, and tests dir to path
PROJECT_ROOT = Path(__file__).parent.parent
TESTS_DIR = Path(__file__).parent
SHARED_ROOT = PROJECT_ROOT.parent / "astra-shared"
sys.path.insert(0, str(SHARED_ROOT))
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(TESTS_DIR))

# Mock the settings module BEFORE any test imports satellite_planner
# This prevents ModuleNotFoundError in CI where settings.py doesn't exist
mock_settings = MagicMock()
mock_settings.get_cesium_token = MagicMock(return_value="mock_cesium_token")
mock_settings.get_n2yo_token = MagicMock(return_value="mock_n2yo_token")
mock_settings.get_live_source_selection_enabled = MagicMock(return_value=False)
sys.modules["settings"] = mock_settings


@pytest.fixture(scope="session")
def project_root() -> Path:
    """Return the project root directory."""
    return PROJECT_ROOT


@pytest.fixture(scope="session")
def base_dir() -> Path:
    """Return the base directory for output files."""
    return PROJECT_ROOT


@pytest.fixture(autouse=True)
def flask_testing_mode():
    """Enable the in-process test bypass for every test.

    satellite_planner keys its test bypass on APP.config["TESTING"] rather than
    on an environment variable, so that a production host carrying TESTING=1
    cannot disable authentication, CSRF and rate limiting (SEC-008). Setting the
    config here is what the application now looks for.

    Out-of-process tests cannot use this -- tests/e2e launches the app as a
    subprocess and sets DEV_AUTH_BYPASS, which is restricted to loopback.
    """
    import satellite_planner

    previous = satellite_planner.APP.config.get("TESTING")
    satellite_planner.APP.config["TESTING"] = True
    try:
        yield
    finally:
        satellite_planner.APP.config["TESTING"] = previous


def pytest_addoption(parser):
    """Add shared command-line options.

    Uses try/except to avoid conflict when the e2e conftest also registers
    the same option (pytest merges addoption calls from all conftest levels).
    """
    try:
        parser.addoption(
            "--update-baselines",
            action="store_true",
            default=False,
            help="Update regression/e2e test baselines instead of comparing",
        )
    except ValueError:
        pass  # Already registered by another conftest


@pytest.fixture
def update_baselines(request):
    """Whether to update baselines instead of comparing against them."""
    return request.config.getoption("--update-baselines")


@pytest.fixture(autouse=True)
def clear_engine_cancel_event():
    """Start and end every test with no engine cancel event bound to this thread.

    engine_client keeps the cancel event in a thread-local, and every test
    (including Flask test-client requests) runs on the same thread. A test that
    sets it, such as the _post_async cancel tests, or a route that binds a user's
    event to the thread, would otherwise make a later _post_async call stop at
    once with "cancelled by user", depending on test order.
    """
    import engine_client

    engine_client._thread_local.__dict__.pop("cancel_event", None)
    yield
    engine_client._thread_local.__dict__.pop("cancel_event", None)


@pytest.fixture(autouse=True)
def clear_preset_shape_cache():
    """Preset boundary shapes are cached per preset for the life of the
    process. Tests stub the boundary loaders with different shapes under the
    same preset names, so each test starts with an empty cache."""
    import satellite_planner

    satellite_planner._PRESET_SHAPE_CACHE.clear()
    yield
    satellite_planner._PRESET_SHAPE_CACHE.clear()


@pytest.fixture
def radio_engine_session(monkeypatch):
    """Fake the radio engine at requests.Session level.

    Call the fixture value with (points, bounds); it returns the list of JSON payloads
    POSTed to the engine, so a test can check what really goes over HTTP.
    """
    import requests

    import engine_client

    def install(points, bounds):
        posted = []

        def _resp(data):
            resp = MagicMock()
            resp.status_code = 200
            resp.ok = True
            resp.json.return_value = data
            resp.raise_for_status.return_value = None
            return resp

        def fake_post(self, url, json=None, **kwargs):
            posted.append(json or {})
            return _resp({"id": "stub-job"})

        def fake_get(self, url, **kwargs):
            if url.endswith("/status"):
                return _resp({"status": "COMPLETED", "result_ready": True, "progress_percent": 100})
            if url.endswith("/result"):
                return _resp({"points": points, "bounds": bounds})
            return _resp({"status": "ok"})

        monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
        monkeypatch.setattr(engine_client, "ENGINE_POLL_INTERVAL", 0.0)
        monkeypatch.setattr(requests.Session, "post", fake_post)
        monkeypatch.setattr(requests.Session, "get", fake_get)
        return posted

    return install
