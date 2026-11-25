#!/usr/bin/env python3

import json
import shutil
import tempfile
import time
from collections import deque
from io import BytesIO
from pathlib import Path

import pytest

import satellite_planner
from satellite_planner import (
    _CUSTOM_ANTENNA_CSRF_SESSION_KEY,
    APP,
    CUSTOM_ANTENNA_VIEWER_CACHE,
    _resolve_custom_antenna_viewer_params,
)

# The test bypass is enabled by the autouse flask_testing_mode fixture in
# conftest.py, via APP.config["TESTING"] -- not via the process environment.


def _custom_pattern_payload():
    return {
        "enabled": True,
        "source_format": "csv",
        "frequency_hz": 12_000_000_000,
        "filename": "pattern.csv",
        "psi_deg": [0, 30],
        "phi_deg": [0, 90],
        "gain_dbi": [[10, 9], [8, 7]],
        "validation": {"is_valid": True, "errors": [], "warnings": []},
    }


def _fixed_coverage_params():
    return {
        "const_mode": "fixed",
        "analysis_mode": "coverage",
        "antenna_model": "custom",
        "fixed_sat_lat": "0",
        "fixed_sat_lon": "77",
        "fixed_sat_alt_km": "500",
        "cov_lat": "12",
        "cov_lon": "77",
        "cov_side": "10",
        "step_km": "10",
        "min_el_deg": "0",
        "frequency": "12",
        "eirp": "70",
        "rx_gain": "0",
        "beamwidth": "3",
        "duration_h": "1",
        "step_s": "60",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "clutter_percentile": "50",
    }


def _patch_fixed_coverage_route(monkeypatch, captured):
    isolated_projects = tempfile.mkdtemp(prefix="astra-custom-antenna-")
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", Path(isolated_projects))
    monkeypatch.setattr(satellite_planner, "_cleanup_custom_antenna_viewer_cache", lambda: None)
    monkeypatch.setattr(satellite_planner, "resolve_output_dir", lambda: Path(isolated_projects))

    def capture_coverage_grid(*args, **kwargs):
        captured["custom_antenna"] = kwargs.get("custom_antenna")
        return (
            [{"grid_lat": 12.0, "grid_lon": 77.0, "rx": -90.0}],
            {
                "south": 11.0,
                "north": 13.0,
                "west": 76.0,
                "east": 78.0,
            },
        )

    monkeypatch.setattr(satellite_planner, "build_coverage_grid", capture_coverage_grid)
    monkeypatch.setattr(satellite_planner, "write_coverage_grid_csv", lambda *args, **kwargs: None)
    monkeypatch.setattr(satellite_planner, "_publish_prepared_exports_to_run", lambda *args: None)
    return isolated_projects


def _prepare_and_ready(client, params, handle=None):
    prepare_params = {**params, "prepare": "1"}
    if handle is not None:
        prepare_params["custom_pattern_id"] = handle
    prepared = client.get("/globe", query_string=prepare_params)
    assert prepared.status_code == 200, prepared.get_json()
    run_id = prepared.get_json()["run_id"]

    ready_params = {**params, "ready": "1", "run_id": run_id}
    if handle is not None:
        ready_params["custom_pattern_id"] = handle
    return prepared, client.get("/globe", query_string=ready_params)


def _upload_csv(client, content: bytes, filename: str = "pattern.csv"):
    return client.post(
        "/api/custom_antenna/upload_csv",
        data={"pattern_file": (BytesIO(content), filename)},
        content_type="multipart/form-data",
    )


def _upload_ffd(client, content: bytes, filename: str = "pattern.ffd", extra_form: dict | None = None):
    data = {"pattern_file": (BytesIO(content), filename)}
    if extra_form:
        data.update(extra_form)
    return client.post("/api/custom_antenna/upload_ffd", data=data, content_type="multipart/form-data")


def test_upload_csv_success_returns_canonical_payload_and_summary():
    csv_text = b"psi_deg,phi_deg,gain_dbi\n0,0,10\n0,90,9\n30,0,8\n30,90,7\n"
    with APP.test_client() as client:
        response = _upload_csv(client, csv_text)

    body = response.get_json()
    assert response.status_code == 200
    assert body["success"] is True
    assert body["custom_antenna"]["source_format"] == "csv"
    assert body["custom_antenna"]["gain_dbi"] == [[0.0, -1.0], [-2.0, -3.0]]
    assert body["summary"]["num_psi"] == 2
    assert body["summary"]["num_phi"] == 2
    assert body["summary"]["num_cells"] == 4
    assert isinstance(body["custom_pattern_id"], str)


def test_upload_csv_without_frequency_returns_invalid_payload_for_downstream_simulation():
    csv_text = b"psi_deg,phi_deg,gain_dbi\n0,0,10\n0,90,9\n30,0,8\n30,90,7\n"
    with APP.test_client() as client:
        response = _upload_csv(client, csv_text)

    body = response.get_json()
    assert response.status_code == 200
    assert body["custom_antenna"]["frequency_hz"] is None
    assert body["custom_antenna"]["validation"]["is_valid"] is False
    assert "missing_frequency_hz" in body["custom_antenna"]["validation"]["errors"]
    assert "custom_antenna_ref" not in body


def test_upload_csv_rejects_missing_file_wrong_extension_and_parser_errors():
    with APP.test_client() as client:
        missing = client.post("/api/custom_antenna/upload_csv", data={}, content_type="multipart/form-data")
        wrong_ext = _upload_csv(client, b"psi_deg,phi_deg,gain_dbi\n0,0,1\n", filename="pattern.txt")
        duplicate = _upload_csv(
            client,
            b"psi_deg,phi_deg,gain_dbi\n0,0,10\n0,0,9\n30,0,8\n30,90,7\n",
        )

    assert missing.status_code == 400
    assert missing.get_json()["error"]["code"] == "ca_upload_missing_file"
    assert wrong_ext.status_code == 415
    assert wrong_ext.get_json()["error"]["code"] == "ca_upload_invalid_extension"
    assert duplicate.status_code == 422
    assert duplicate.get_json()["error"]["code"] == "ca_validate_csv_duplicate_grid_point"


def test_upload_csv_surfaces_row_width_schema_error_and_line_number():
    bad_csv = b"psi_deg,phi_deg,gain_dbi\n0,0,10,999\n0,90,9\n30,0,8\n30,90,7\n"
    with APP.test_client() as client:
        response = _upload_csv(client, bad_csv)

    body = response.get_json()
    assert response.status_code == 422
    assert body["error"]["code"] == "ca_parse_csv_unexpected_column_count"
    assert body["error"]["line_no"] == 2


def test_upload_ffd_success_and_frequency_selection_paths():
    ffd_with_header = (
        b"frequency_hz=12000000000\ntheta phi e_theta e_phi\n0 0 1.0 0.0\n0 180 0.9 0.0\n10 0 0.7 0.0\n10 180 0.5 0.0\n"
    )
    ffd_without_header = b"theta phi e_theta e_phi\n0 0 1.0 0.0\n0 180 0.9 0.0\n10 0 0.7 0.0\n10 180 0.5 0.0\n"

    with APP.test_client() as client:
        header_response = _upload_ffd(client, ffd_with_header)
        form_response = _upload_ffd(client, ffd_without_header, extra_form={"frequency_hz": "12000000000"})
        query_response = client.post(
            "/api/custom_antenna/upload_ffd?frequency_hz=12000000000",
            data={"pattern_file": (BytesIO(ffd_without_header), "pattern.ffd")},
            content_type="multipart/form-data",
        )

    for response in (header_response, form_response, query_response):
        body = response.get_json()
        assert response.status_code == 200
        assert body["success"] is True
        assert body["custom_antenna"]["source_format"] == "ffd"
        assert body["summary"]["num_cells"] == 4
        assert "custom_antenna_ref" not in body


def test_upload_ffd_rejects_missing_file_wrong_extension_and_invalid_encoding():
    with APP.test_client() as client:
        missing = client.post("/api/custom_antenna/upload_ffd", data={}, content_type="multipart/form-data")
        wrong_ext = _upload_ffd(client, b"theta phi e_theta e_phi\n0 0 1 0\n", filename="pattern.txt")
        bad_encoding = _upload_ffd(client, b"\xff\xfe\x00\x00")

    assert missing.status_code == 400
    assert missing.get_json()["error"]["code"] == "ca_upload_missing_file"
    assert wrong_ext.status_code == 415
    assert wrong_ext.get_json()["error"]["code"] == "ca_upload_invalid_extension"
    assert bad_encoding.status_code == 400
    assert bad_encoding.get_json()["error"]["code"] == "ca_upload_invalid_encoding"


def test_store_viewer_payload_returns_short_handle_and_resolver_expands_payload():
    payload = {
        "enabled": True,
        "source_format": "csv",
        "frequency_hz": 12_000_000_000,
        "filename": "pattern.csv",
        "psi_deg": [0, 30],
        "phi_deg": [0, 90],
        "gain_dbi": [[10, 9], [8, 7]],
        "validation": {"is_valid": True, "errors": [], "warnings": []},
    }

    with APP.test_client() as client:
        response = client.post("/api/custom_antenna/store_viewer_payload", json={"custom_antenna": payload})

        body = response.get_json()
        assert response.status_code == 200
        assert body["success"] is True
        assert isinstance(body["custom_pattern_id"], str)
        assert len(body["custom_pattern_id"]) < 80

        # The resolver is user-scoped: a cached pattern is readable only by the
        # user who stored it, so it has to be called inside the same request
        # context. Matches test_store_viewer_payload_survives_memory_cache_miss.
        resolved = _resolve_custom_antenna_viewer_params({"custom_pattern_id": body["custom_pattern_id"]})
        assert resolved["custom_antenna"]["filename"] == "pattern.csv"
        assert resolved["custom_antenna"]["gain_dbi"] == [[10.0, 9.0], [8.0, 7.0]]


def test_viewer_payload_is_not_readable_by_a_different_user():
    """A leaked handle must not be enough to read another user's pattern."""
    payload = {
        "enabled": True,
        "source_format": "csv",
        "frequency_hz": 12_000_000_000,
        "filename": "pattern.csv",
        "psi_deg": [0, 30],
        "phi_deg": [0, 90],
        "gain_dbi": [[10, 9], [8, 7]],
        "validation": {"is_valid": True, "errors": [], "warnings": []},
    }

    with APP.test_client() as client:
        with client.session_transaction() as sess:
            sess["user"] = {"sub": "user-a"}
        response = client.post("/api/custom_antenna/store_viewer_payload", json={"custom_antenna": payload})
        handle = response.get_json()["custom_pattern_id"]

        owner_view = _resolve_custom_antenna_viewer_params({"custom_pattern_id": handle})
        assert owner_view["custom_antenna"]["filename"] == "pattern.csv"

    with APP.test_client() as client:
        with client.session_transaction() as sess:
            sess["user"] = {"sub": "user-b"}
        client.get("/health")
        other_view = _resolve_custom_antenna_viewer_params({"custom_pattern_id": handle})

    assert "custom_antenna" not in other_view


def test_store_viewer_payload_missing_body_uses_viewer_invalid_payload_code():
    with APP.test_client() as client:
        response = client.post("/api/custom_antenna/store_viewer_payload", json={})

    body = response.get_json()
    assert response.status_code == 400
    assert body["error"]["code"] == "ca_viewer_invalid_payload"


def test_store_viewer_payload_survives_memory_cache_miss():
    payload = {
        "enabled": True,
        "source_format": "csv",
        "frequency_hz": 12_000_000_000,
        "filename": "pattern.csv",
        "psi_deg": [0, 30],
        "phi_deg": [0, 90],
        "gain_dbi": [[10, 9], [8, 7]],
        "validation": {"is_valid": True, "errors": [], "warnings": []},
    }

    with APP.test_client() as client:
        response = client.post("/api/custom_antenna/store_viewer_payload", json={"custom_antenna": payload})
        handle = response.get_json()["custom_pattern_id"]
        CUSTOM_ANTENNA_VIEWER_CACHE.clear()
        resolved = _resolve_custom_antenna_viewer_params({"custom_pattern_id": handle})

    assert resolved["custom_antenna"]["filename"] == "pattern.csv"
    assert resolved["custom_antenna"]["validation"]["is_valid"] is True


def test_globe_loading_redirect_keeps_custom_pattern_id_out_of_expanded_url():
    payload = {
        "enabled": True,
        "source_format": "csv",
        "frequency_hz": 12_000_000_000,
        "filename": "large.csv",
        "psi_deg": [0, 30],
        "phi_deg": [0, 90],
        "gain_dbi": [[10, 9], [8, 7]],
        "validation": {"is_valid": True, "errors": [], "warnings": []},
    }

    with APP.test_client() as client:
        store = client.post("/api/custom_antenna/store_viewer_payload", json={"custom_antenna": payload})
        handle = store.get_json()["custom_pattern_id"]
        response = client.get(f"/globe?const_mode=geo&analysis_mode=coverage&custom_pattern_id={handle}")

    location = response.headers["Location"]
    assert response.status_code == 302
    assert f"custom_pattern_id={handle}" in location
    assert "custom_antenna" not in location
    assert len(location) < 500


def test_globe_prepare_resolves_custom_pattern_id_before_rf_parse(monkeypatch):
    payload = {
        "enabled": True,
        "source_format": "csv",
        "frequency_hz": 12_000_000_000,
        "filename": "large.csv",
        "psi_deg": [0, 30],
        "phi_deg": [0, 90],
        "gain_dbi": [[10, 9], [8, 7]],
        "validation": {"is_valid": True, "errors": [], "warnings": []},
    }
    captured = {}

    def capture_parse_rf_params(params, **kwargs):
        captured.update(params)
        raise RuntimeError("stop after rf parse")

    monkeypatch.setattr(satellite_planner, "parse_rf_params", capture_parse_rf_params)

    with APP.test_client() as client:
        store = client.post("/api/custom_antenna/store_viewer_payload", json={"custom_antenna": payload})
        handle = store.get_json()["custom_pattern_id"]
        with pytest.raises(RuntimeError, match="stop after rf parse"):
            client.get(
                "/globe"
                "?prepare=1"
                "&const_mode=geo"
                "&analysis_mode=coverage"
                "&step_s=60"
                "&antenna_model=custom"
                f"&custom_pattern_id={handle}"
            )

    assert "custom_pattern_id" not in captured
    assert captured["custom_antenna"]["filename"] == "large.csv"
    assert captured["custom_antenna"]["validation"]["is_valid"] is True


def test_custom_antenna_prepare_ready_route_uses_one_canonical_payload(monkeypatch):
    """Coverage prepare and ready must accept the same stored custom pattern."""
    payload = {
        "enabled": True,
        "source_format": "csv",
        "frequency_hz": 12_000_000_000,
        "filename": "large.csv",
        "psi_deg": [0, 30],
        "phi_deg": [0, 90],
        "gain_dbi": [[10, 9], [8, 7]],
        "validation": {"is_valid": True, "errors": [], "warnings": []},
    }
    captured = {}

    isolated_projects = tempfile.mkdtemp(prefix="astra-custom-antenna-")
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", Path(isolated_projects))
    monkeypatch.setattr(satellite_planner, "_cleanup_custom_antenna_viewer_cache", lambda: None)
    monkeypatch.setattr(satellite_planner, "resolve_output_dir", lambda: Path(isolated_projects))

    def capture_coverage_grid(*args, **kwargs):
        captured["custom_antenna"] = kwargs.get("custom_antenna")
        return (
            [{"grid_lat": 12.0, "grid_lon": 77.0, "rx": -90.0}],
            {
                "south": 11.0,
                "north": 13.0,
                "west": 76.0,
                "east": 78.0,
            },
        )

    monkeypatch.setattr(satellite_planner, "build_coverage_grid", capture_coverage_grid)
    monkeypatch.setattr(satellite_planner, "write_coverage_grid_csv", lambda *args, **kwargs: None)
    monkeypatch.setattr(satellite_planner, "_publish_prepared_exports_to_run", lambda *args: None)

    params = {
        "const_mode": "fixed",
        "analysis_mode": "coverage",
        "antenna_model": "custom",
        "fixed_sat_lat": "0",
        "fixed_sat_lon": "77",
        "fixed_sat_alt_km": "500",
        "cov_lat": "12",
        "cov_lon": "77",
        "cov_side": "10",
        "step_km": "10",
        "min_el_deg": "0",
        "frequency": "12",
        "eirp": "70",
        "rx_gain": "0",
        "beamwidth": "3",
        "duration_h": "1",
        "step_s": "60",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "clutter_percentile": "50",
    }

    try:
        with APP.test_client() as client:
            with client.session_transaction() as session:
                session["user"] = {"sub": "custom-antenna-route-test"}
            store = client.post("/api/custom_antenna/store_viewer_payload", json={"custom_antenna": payload})
            handle = store.get_json()["custom_pattern_id"]
            assert store.status_code == 200

            prepared = client.get("/globe", query_string={**params, "prepare": "1", "custom_pattern_id": handle})
            assert prepared.status_code == 200, prepared.get_json()
            run_id = prepared.get_json()["run_id"]

            ready = client.get(
                "/globe",
                query_string={
                    **params,
                    "ready": "1",
                    "run_id": run_id,
                    "custom_pattern_id": handle,
                },
            )
            changed = client.get(
                "/globe",
                query_string={
                    **params,
                    "ready": "1",
                    "run_id": run_id,
                    "custom_pattern_id": handle,
                    "cov_side": "20",
                },
            )
    finally:
        shutil.rmtree(isolated_projects, ignore_errors=True)

    assert ready.status_code == 200
    assert changed.status_code == 409
    assert captured["custom_antenna"]["filename"] == "large.csv"
    assert captured["custom_antenna"]["gain_dbi"] == [[10, 9], [8, 7]]


def test_custom_antenna_persisted_pattern_only_prepare_ready(monkeypatch):
    """Coverage works when the Current pattern is used without a handle."""
    payload = _custom_pattern_payload()
    captured = {}
    isolated_projects = _patch_fixed_coverage_route(monkeypatch, captured)
    monkeypatch.setattr(satellite_planner, "_load_current_custom_antenna_payload", lambda user_id: payload)

    try:
        with APP.test_client() as client:
            with client.session_transaction() as session:
                session["user"] = {"sub": "persisted-pattern-test"}
            _, ready = _prepare_and_ready(client, _fixed_coverage_params())
    finally:
        shutil.rmtree(isolated_projects, ignore_errors=True)

    assert ready.status_code == 200
    assert captured["custom_antenna"]["filename"] == "pattern.csv"


def test_custom_antenna_expired_handle_falls_back_to_current_pattern(monkeypatch):
    """An expired handle can use the same persisted Current pattern."""
    payload = _custom_pattern_payload()
    captured = {}
    isolated_projects = _patch_fixed_coverage_route(monkeypatch, captured)
    monkeypatch.setattr(satellite_planner, "_load_current_custom_antenna_payload", lambda user_id: payload)

    try:
        with APP.test_client() as client:
            with client.session_transaction() as session:
                session["user"] = {"sub": "expired-handle-test"}
            store = client.post("/api/custom_antenna/store_viewer_payload", json={"custom_antenna": payload})
            stored_payload = store.get_json()["custom_antenna"]
            handle = store.get_json()["custom_pattern_id"]
            params = _fixed_coverage_params()
            prepared = client.get(
                "/globe",
                query_string={**params, "prepare": "1", "custom_pattern_id": handle},
            )
            assert prepared.status_code == 200, prepared.get_json()
            run_id = prepared.get_json()["run_id"]

            # Simulate the 30-minute viewer handle expiring after preparation.
            monkeypatch.setattr(satellite_planner, "_get_custom_antenna_viewer_payload", lambda value: None)
            monkeypatch.setattr(
                satellite_planner,
                "_load_current_custom_antenna_payload",
                lambda user_id: stored_payload,
            )
            ready = client.get(
                "/globe",
                query_string={**params, "ready": "1", "run_id": run_id, "custom_pattern_id": handle},
            )
    finally:
        shutil.rmtree(isolated_projects, ignore_errors=True)

    assert ready.status_code == 200
    assert captured["custom_antenna"]["filename"] == "pattern.csv"


def test_custom_antenna_general_coverage_compute_path_prepare_ready(monkeypatch):
    """The normal synthetic temporal path receives the hydrated pattern."""
    payload = _custom_pattern_payload()
    captured = {}
    isolated_projects = tempfile.mkdtemp(prefix="astra-custom-antenna-")
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", Path(isolated_projects))
    monkeypatch.setattr(satellite_planner, "_cleanup_custom_antenna_viewer_cache", lambda: None)
    monkeypatch.setattr(satellite_planner, "resolve_output_dir", lambda: Path(isolated_projects))

    def capture_temporal(**kwargs):
        captured["custom_antenna"] = kwargs["custom_antenna"]
        return [{"time_iso": "2026-01-01T00:00:00Z", "grid": [], "bounds": {}}]

    monkeypatch.setattr(satellite_planner, "compute_temporal_coverage_grid", capture_temporal)
    monkeypatch.setattr(
        satellite_planner,
        "propagate_satellite_positions",
        lambda *args, **kwargs: [{"id": "SYN-1", "lat": 0.0, "lon": 0.0, "alt_km": 550.0}],
    )
    monkeypatch.setattr(satellite_planner, "write_coverage_grid_csv", lambda *args, **kwargs: None)
    monkeypatch.setattr(satellite_planner, "_publish_prepared_exports_to_run", lambda *args: None)

    params = {
        "const_mode": "synthetic",
        "analysis_mode": "coverage",
        "antenna_model": "custom",
        "num_planes": "1",
        "sats_per_plane": "1",
        "altitude_km": "550",
        "inclination_deg": "53",
        "cov_lat": "12",
        "cov_lon": "77",
        "cov_side": "100",
        "grid_granularity": "10",
        "min_el_deg": "0",
        "coverage_duration_h": "0.1",
        "coverage_step_s": "60",
        "frequency": "12",
        "eirp": "70",
        "rx_gain": "0",
        "beamwidth": "3",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "clutter_percentile": "50",
    }
    try:
        with APP.test_client() as client:
            with client.session_transaction() as session:
                session["user"] = {"sub": "general-custom-pattern-test"}
            store = client.post("/api/custom_antenna/store_viewer_payload", json={"custom_antenna": payload})
            handle = store.get_json()["custom_pattern_id"]
            _, ready = _prepare_and_ready(client, params, handle)
    finally:
        shutil.rmtree(isolated_projects, ignore_errors=True)

    assert ready.status_code == 200
    assert captured["custom_antenna"]["filename"] == "pattern.csv"


def test_custom_antenna_geo_multibeam_prepare_ready(monkeypatch):
    """The GEO multibeam path receives the hydrated pattern before its engine call."""
    payload = _custom_pattern_payload()
    captured = {}
    isolated_projects = tempfile.mkdtemp(prefix="astra-custom-antenna-")
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", Path(isolated_projects))
    monkeypatch.setattr(satellite_planner, "_cleanup_custom_antenna_viewer_cache", lambda: None)
    monkeypatch.setattr(satellite_planner, "resolve_output_dir", lambda: Path(isolated_projects))
    monkeypatch.setattr(
        satellite_planner,
        "propagate_satellite_positions",
        lambda *args, **kwargs: [
            {"id": "GEO-1", "name": "GEO-1", "canonical_sat_id": "GEO-1", "lat": 0.0, "lon": 77.0, "alt_km": 35786.0}
        ],
    )

    def capture_cinr(**kwargs):
        captured["custom_antenna"] = kwargs["custom_antenna"]
        return (
            [{"lat": 12.0, "lon": 77.0, "sat_id": "GEO-1", "beam_id": "B1", "cinr_db": 12.0}],
            {
                "min_lat": 11.0,
                "max_lat": 13.0,
                "min_lon": 76.0,
                "max_lon": 78.0,
            },
        )

    monkeypatch.setattr(satellite_planner, "_radio_multibeam_cinr_http", capture_cinr)
    monkeypatch.setattr(satellite_planner, "write_coverage_grid_csv", lambda *args, **kwargs: None)
    monkeypatch.setattr(satellite_planner, "_publish_prepared_exports_to_run", lambda *args: None)

    params = {
        "const_mode": "geo",
        "analysis_mode": "coverage",
        "geo_source": "manual",
        "geo_satellites_json": json.dumps(
            [
                {
                    "id": "GEO-1",
                    "name": "GEO-1",
                    "lat": 0.0,
                    "lon": 77.0,
                    "alt_km": 35786.0,
                }
            ]
        ),
        "multibeam_enabled": "1",
        "multibeam_json": json.dumps(
            [
                {
                    "label": "B1",
                    "target_lat": 12.0,
                    "target_lon": 77.0,
                    "freq_group": 1,
                }
            ]
        ),
        "freq_reuse_factor": "1",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "clutter_percentile": "50",
        "antenna_model": "custom",
        "cov_lat": "12",
        "cov_lon": "77",
        "cov_side": "10",
        "grid_granularity": "10",
        "min_el_deg": "0",
        "step_s": "60",
        "duration_h": "1",
        "frequency": "12",
        "eirp": "70",
        "rx_gain": "0",
        "beamwidth": "3",
    }
    try:
        with APP.test_client() as client:
            with client.session_transaction() as session:
                session["user"] = {"sub": "geo-custom-pattern-test"}
            store = client.post("/api/custom_antenna/store_viewer_payload", json={"custom_antenna": payload})
            handle = store.get_json()["custom_pattern_id"]
            _, ready = _prepare_and_ready(client, params, handle)
    finally:
        shutil.rmtree(isolated_projects, ignore_errors=True)

    assert ready.status_code == 200
    assert captured["custom_antenna"]["filename"] == "pattern.csv"


def test_custom_antenna_hydration_ignores_non_object_current_config(monkeypatch):
    """A malformed list config must not turn the ready path into HTTP 500."""
    from unittest.mock import mock_open

    hydrated = {"antenna_model": "custom", "run_id": "run-1"}
    monkeypatch.setattr(satellite_planner, "_load_current_custom_antenna_payload", lambda user_id: None)
    monkeypatch.setattr(satellite_planner, "_current_custom_antenna_dir", lambda user_id=None: Path("unused"))
    monkeypatch.setattr("builtins.open", mock_open(read_data="[]"))
    monkeypatch.setattr(
        satellite_planner,
        "_normalize_project_custom_antenna_payload",
        lambda *args, **kwargs: pytest.fail("non-object config must not be normalized"),
    )

    assert satellite_planner._hydrate_current_custom_antenna_params(hydrated, user_id="user-1") == hydrated


def test_prepared_run_fingerprint_hashes_custom_antenna_payload():
    payload = _custom_pattern_payload()
    params = {"antenna_model": "custom", "custom_antenna": payload, "num_sats": "1"}

    fingerprint = satellite_planner._prepared_run_fingerprint(params, "coverage")
    changed = dict(params, custom_antenna={**payload, "gain_dbi": [[11, 9], [8, 7]]})
    changed_fingerprint = satellite_planner._prepared_run_fingerprint(changed, "coverage")

    assert len(fingerprint) < len(str(params))
    assert payload["filename"] not in fingerprint
    assert fingerprint != changed_fingerprint


def test_upload_routes_enforce_login_and_csrf_in_production_mode(monkeypatch):
    """The production decorators must not be bypassed by the test suite."""
    monkeypatch.delenv("TESTING", raising=False)
    monkeypatch.setattr(satellite_planner, "DEV_AUTH_BYPASS", False)
    previous_testing = APP.testing
    APP.testing = False
    try:
        with APP.test_client() as client:
            unauthenticated = client.post("/api/custom_antenna/store_viewer_payload", json={})
            assert unauthenticated.status_code == 401
            assert unauthenticated.get_json()["error"] == "Session expired. Please sign in again."

            with client.session_transaction() as session:
                session["user"] = {"sub": "production-test-user"}
                session[_CUSTOM_ANTENNA_CSRF_SESSION_KEY] = "x" * 32

            missing_csrf = client.post("/api/custom_antenna/store_viewer_payload", json={})
            invalid_csrf = client.post(
                "/api/custom_antenna/store_viewer_payload",
                json={},
                headers={"X-CSRF-Token": "not-the-session-token"},
            )
            accepted_csrf = client.post(
                "/api/custom_antenna/store_viewer_payload",
                json={},
                headers={"X-CSRF-Token": "x" * 32},
            )

        assert missing_csrf.status_code == 403
        assert invalid_csrf.status_code == 403
        # The request reaches route validation only with the correct token.
        assert accepted_csrf.status_code == 400
    finally:
        APP.testing = previous_testing


def test_rate_limiter_removes_expired_identity_windows(monkeypatch):
    monkeypatch.delenv("TESTING", raising=False)
    monkeypatch.setattr(satellite_planner, "DEV_AUTH_BYPASS", False)
    previous_testing = APP.testing
    APP.testing = False
    satellite_planner._CUSTOM_ANTENNA_RATE_WINDOWS.clear()
    satellite_planner._CUSTOM_ANTENNA_RATE_WINDOWS["user:expired"] = deque([time.monotonic() - 120.0])
    try:
        with APP.test_client() as client:
            with client.session_transaction() as session:
                session["user"] = {"sub": "active-user"}
                session[_CUSTOM_ANTENNA_CSRF_SESSION_KEY] = "x" * 32
            response = client.post(
                "/api/custom_antenna/store_viewer_payload",
                json={},
                headers={"X-CSRF-Token": "x" * 32},
            )

        assert response.status_code == 400
        assert "user:expired" not in satellite_planner._CUSTOM_ANTENNA_RATE_WINDOWS
    finally:
        satellite_planner._CUSTOM_ANTENNA_RATE_WINDOWS.clear()
        APP.testing = previous_testing
