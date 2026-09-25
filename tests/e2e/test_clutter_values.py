"""E2E checks for the versioned clutter mode contract."""

from __future__ import annotations

import socket
import time
from pathlib import Path

import pandas as pd
import pytest
import requests

PROJECT_ROOT = Path(__file__).parent.parent.parent
CSV_PATH = PROJECT_ROOT / "coverage_grid.csv"

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8000
BASE_URL = f"http://{SERVER_HOST}:{SERVER_PORT}"


def is_server_running() -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(2)
            return s.connect_ex((SERVER_HOST, SERVER_PORT)) == 0
    except OSError:
        return False


def wait_for_csv(filepath: Path, timeout: int = 120) -> bool:
    start = time.time()
    while time.time() - start < timeout:
        if filepath.exists() and filepath.stat().st_size > 100:
            time.sleep(1)
            return True
        time.sleep(2)
    return False


def run_coverage_simulation(params: dict, timeout: int = 120) -> pd.DataFrame:
    if CSV_PATH.exists():
        try:
            CSV_PATH.unlink()
        except PermissionError:
            pytest.skip("Cannot delete existing CSV")

    full_params = {
        "const_mode": "synthetic",
        "analysis_mode": "coverage",
        "num_planes": 6,
        "sats_per_plane": 22,
        "altitude_km": 550,
        "inclination_deg": 53,
        "raan_spacing": 0,
        "phase_offset": 0,
        "cov_lat": 35.6762,
        "cov_lon": 139.6503,
        "cov_side": 200,
        "grid_granularity": 25,
        "min_el_deg": 10,
        "eirp": 70.0,
        "rx_gain": 0.0,
        "frequency": 12.0,
        "antenna_model": "gaussian",
        "beamwidth": 3.0,
        "aperture_radius_wl": 10,
        "rf_schema_version": 1,
        "clutter_mode": "disabled",
        "clutter_percentile": 50.0,
        "additional_losses_db": 0.0,
        "polarization_loss_db": 0.0,
        "coverage_duration_h": 0.05,
        "coverage_step_s": 60,
        "time_mult": 1,
        "refresh_sec": 5,
        "country": "",
        "prepare": "1",
    }
    full_params.update(params)

    try:
        response = requests.get(f"{BASE_URL}/globe", params=full_params, timeout=timeout)
        response.raise_for_status()
        if not wait_for_csv(CSV_PATH, timeout=60):
            pytest.fail(f"CSV file not created at {CSV_PATH}")
    except requests.RequestException as exc:
        pytest.fail(f"Request failed: {exc}")

    df = pd.read_csv(CSV_PATH)
    if df.empty:
        pytest.fail("CSV file is empty")
    visible = df[df["sat_id"] != "NO_VISIBLE_SAT"]
    if visible.empty:
        pytest.fail("No grid points with visible satellites")
    return visible


@pytest.fixture(autouse=True)
def ensure_server_healthy():
    if not is_server_running():
        pytest.skip(
            "Localhost server not running on port 8000. Start it with:\n  DEV_AUTH_BYPASS=1 python satellite_planner.py"
        )
    yield


@pytest.fixture
def csv_cleanup():
    if CSV_PATH.exists():
        try:
            CSV_PATH.unlink()
        except PermissionError:
            pass
    yield


def test_clutter_disabled_all_zero(csv_cleanup):
    df = run_coverage_simulation({"clutter_mode": "disabled"})

    assert "clutter_db" in df.columns
    assert (df["clutter_db"] == 0.0).all()


def test_clutter_enabled_has_model_columns(csv_cleanup):
    df = run_coverage_simulation({"clutter_mode": "worldcover_p2108_p833", "clutter_percentile": 50.0})

    assert "clutter_db" in df.columns
    assert (df["clutter_db"] >= 0.0).all()
    assert "clutter_class" in df.columns
