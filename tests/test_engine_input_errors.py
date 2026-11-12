"""Typed engine input errors retain their detail and do not mark an outage (#120)."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
import requests

import cli_engine
import engine_client as ec
import multibeam_cinr_client as mb
import satellite_planner as sp

RF = {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": 50.0}


def _call(operation):
    if operation == "coverage":
        return ec.radio_coverage([], RF, step_km=0)
    if operation == "multibeam":
        return ec.radio_multibeam_cinr(0, 0, 35786, [], RF, step_km=0)
    if operation == "footprint":
        return ec.radio_footprint([], RF, -130, "2026-11-01T00:00:00Z")
    return ec.radio_point_analysis({**RF, "sat_alt_km": 0})


def fake_engine(monkeypatch, body, status=400):
    response = Mock(status_code=status, ok=False)
    response.json.return_value = body
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    session = Mock()
    session.post.return_value = response
    monkeypatch.setattr(ec, "_session", lambda base: session)
    monkeypatch.setattr(ec, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(ec, "is_radio_available", lambda: True)
    failure = Mock()
    monkeypatch.setattr(ec, "record_engine_failure", failure)
    return session, failure


@pytest.mark.parametrize("operation", ["coverage", "multibeam", "footprint", "point"])
@pytest.mark.parametrize(
    "code,status", [("invalid_numeric_input", 400), ("invalid_rf_config", 400), ("invalid_custom_antenna", 422)]
)
def test_typed_input_errors_propagate_without_health_failure(monkeypatch, operation, code, status):
    body = {"error": code, "detail": "step_km must be greater than 0"}
    session, failure = fake_engine(monkeypatch, body, status)
    with pytest.raises(ec.EngineInputError, match="step_km") as caught:
        _call(operation)
    assert caught.value.envelope == body
    assert caught.value.status_code == status
    session.post.assert_called_once()
    session.get.assert_not_called()
    failure.assert_not_called()


def test_flask_preserves_typed_error_body_and_status(monkeypatch):
    body = {"error": "invalid_numeric_input", "detail": "span_km must be greater than 0"}
    _, failure = fake_engine(monkeypatch, body)
    with sp.APP.test_request_context("/coverage"):
        try:
            ec.radio_coverage([], RF, span_km=0)
        except ec.EngineInputError as exc:
            response, status = sp.APP.handle_user_exception(exc)
        else:
            pytest.fail("expected engine input rejection")
        assert status == 400
        assert response.get_json() == body
    failure.assert_not_called()


def test_cli_coverage_keeps_input_reason(monkeypatch):
    body = {"error": "invalid_numeric_input", "detail": "step_km must be greater than 0"}
    _, failure = fake_engine(monkeypatch, body)
    time = datetime(2026, 11, 1, tzinfo=timezone.utc)
    state = SimpleNamespace(
        precomputed_positions={time.isoformat(): [{"id": "geo", "lat": 0, "lon": 0, "alt_km": 35786}]}
    )
    with pytest.raises(ec.EngineInputError, match="step_km") as caught:
        cli_engine.compute_coverage_timestep(state, time, RF, {"granularity_km": 0}, None)
    assert "requires the radio engine" not in str(caught.value)
    failure.assert_not_called()


def test_multibeam_client_keeps_input_reason(monkeypatch):
    body = {"error": "invalid_numeric_input", "detail": "step_km must be greater than 0"}
    _, failure = fake_engine(monkeypatch, body)
    with pytest.raises(ec.EngineInputError, match="step_km") as caught:
        mb.compute_multibeam_cinr_grid(0, 0, 35786, [{"label": "b", "target_lat": 0, "target_lon": 0}], step_km=0)
    assert "requires the radio engine" not in str(caught.value)
    failure.assert_not_called()


def test_server_error_still_records_engine_failure(monkeypatch):
    _, failure = fake_engine(monkeypatch, {"error": "server failed"}, 500)
    assert ec.radio_coverage([], RF) is None
    failure.assert_called_once()


def test_unknown_http_error_does_not_become_input_validation(monkeypatch):
    _, failure = fake_engine(monkeypatch, {"error": "Unauthorized"}, 401)
    assert ec.radio_point_analysis(RF) is None
    failure.assert_called_once()


@pytest.mark.parametrize(
    "operation",
    ["footprint", "multibeam", "point", "atmospheric", "antenna_pattern"],
)
def test_untyped_failed_job_keeps_fallback_and_failure_record(monkeypatch, operation):
    if operation in {"point", "atmospheric", "antenna_pattern"}:
        _, failure = fake_engine(
            monkeypatch,
            {"error": "earth_fixed_runtime_failed", "detail": "engine failed"},
            500,
        )
        if operation == "point":
            result = ec.radio_point_analysis(RF)
            assert result is None
            expected_operation = "point-analysis"
        elif operation == "atmospheric":
            result = ec.radio_atmospheric_attenuation([0], [0], [45], 12e9)
            assert result is None
            expected_operation = "atmospheric-attenuation"
        else:
            result = ec.radio_antenna_pattern(RF)
            assert result["error"] == "Radio engine request failed"
            expected_operation = "antenna-pattern"

        failure.assert_called_once()
        assert failure.call_args.args[:2] == ("radio", expected_operation)
        return

    posted = Mock(ok=True)
    posted.json.return_value = {"id": "job-1"}
    failed = Mock(ok=True)
    failed.json.return_value = {"status": "FAILED"}
    session = Mock()
    session.post.return_value = posted
    session.get.side_effect = [failed, Mock(ok=True)]
    monkeypatch.setattr(ec, "_session", lambda base: session)
    monkeypatch.setattr(ec, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(ec, "is_radio_available", lambda: True)
    monkeypatch.setattr(ec.time, "sleep", lambda _seconds: None)
    failure = Mock()
    monkeypatch.setattr(ec, "record_engine_failure", failure)

    if operation == "footprint":
        result = ec.radio_footprint([], RF, -130, "2026-11-01T00:00:00Z")
        assert result["error"] == "Radio engine request failed"
        expected_operation = "footprint"
    else:
        result = ec.radio_multibeam_cinr(0, 0, 35786, [], RF)
        assert result is None
        expected_operation = "multibeam-cinr"

    failure.assert_called_once()
    assert failure.call_args.args[:2] == ("radio", expected_operation)


@pytest.mark.parametrize("operation", ["coverage", "multibeam", "footprint", "point"])
def test_earth_fixed_validation_is_not_an_outage(monkeypatch, operation):
    body = {
        "error": "request_validation_failed",
        "errors": [
            {"code": "frequency_ghz_invalid", "field": "frequency_ghz", "message": "frequency_ghz must be finite"}
        ],
    }
    _, failure = fake_engine(monkeypatch, body)
    with pytest.raises(ec.RadioValidationError) as caught:
        _call(operation)
    assert caught.value.envelope == body
    failure.assert_not_called()


def test_clutter_error_keeps_existing_exception(monkeypatch):
    from astra_shared.clutter_config import ClutterConfigError

    body = {"error": "invalid_clutter_config", "detail": "clutter_mode is required"}
    _, failure = fake_engine(monkeypatch, body)
    with pytest.raises(ClutterConfigError, match="clutter_mode"):
        ec.radio_coverage([], RF)
    failure.assert_not_called()


@pytest.mark.parametrize("kind", ["polygon_prepare", "footprint_prepare"])
def test_real_preparation_route_keeps_typed_input_error(monkeypatch, tmp_path, kind):
    body = {"error": "invalid_custom_antenna", "detail": "custom_antenna payload is invalid"}

    def rejected(*args, **kwargs):
        raise ec.EngineInputError(body, 422)

    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
    sp._USER_STATES.pop(str(sp.DEV_BYPASS_USER["sub"]), None)
    params = {
        "run_id": uuid4().hex,
        "const_mode": "fixed",
        "prepare": "1",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "fixed_sat_lat": "0",
        "fixed_sat_lon": "0",
        "fixed_sat_alt_km": "35786",
        "frequency_ghz": "12",
        "antenna_model": "gaussian",
    }
    with sp.APP.test_client() as client:
        if kind == "polygon_prepare":
            monkeypatch.setattr(sp, "_compute_polygon_snapshot", rejected)
            polygon = [[0, 0], [0.1, 0], [0.1, 0.1], [0, 0.1], [0, 0]]
            saved = client.post("/polygon/save", json={"name": "input-error", "coords": polygon})
            assert saved.status_code == 200, saved.get_json()
            params.update(area_of_interest_mode="polygon", analysis_mode="coverage")
            response = client.get("/globe", query_string=params)
        else:
            monkeypatch.setattr(sp, "_radio_footprint_http", rejected)
            params.update(analysis_mode="footprint", footprint_duration_h="0.001", footprint_step_s="300")
            response = client.get("/footprint", query_string=params)
        assert response.status_code == 422, response.get_json()
        assert response.get_json() == body
        repeated = client.get("/globe" if kind == "polygon_prepare" else "/footprint", query_string=params)
        assert repeated.status_code == 422, repeated.get_json()
        assert repeated.get_json() == body


@pytest.mark.parametrize("field", ["eirp_dbw", "rx_gain_dbi", "beamwidth_deg"])
@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_local_rf_parse_errors_return_field_naming_422(monkeypatch, tmp_path, field, value):
    from test_footprint_threshold_route import GEO_MANUAL, _client, _params

    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
    engine = Mock()
    monkeypatch.setattr(sp, "_radio_footprint_http", engine)
    response = _client().get("/footprint", query_string=_params(**GEO_MANUAL, **{field: value}))
    assert response.status_code == 422, response.get_json()
    body = response.get_json()
    assert body["error"] == "request_validation_failed"
    assert any(error["field"] == field for error in body["errors"])
    engine.assert_not_called()


@pytest.mark.parametrize("field", ["eirp_dbw", "rx_gain_dbi", "beamwidth_deg"])
def test_coverage_preparation_preserves_local_parser_errors(monkeypatch, tmp_path, field):
    from test_footprint_threshold_route import _client, _params

    monkeypatch.setattr(sp, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(sp, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
    client = _client()
    polygon = [[0, 0], [0.1, 0], [0.1, 0.1], [0, 0.1], [0, 0]]
    assert client.post("/polygon/save", json={"name": "local-error", "coords": polygon}).status_code == 200
    params = _params(**{field: "nan"})
    params.update(
        analysis_mode="coverage",
        area_of_interest_mode="polygon",
        const_mode="fixed",
        fixed_sat_lat="0",
        fixed_sat_lon="0",
        fixed_sat_alt_km="35786",
    )
    response = client.get("/globe", query_string=params)
    assert response.status_code == 422, response.get_json()
    assert any(error["field"] == field for error in response.get_json()["errors"])


@pytest.mark.parametrize("source", ["engine", "parser"])
def test_cli_input_rejection_uses_config_exit(monkeypatch, tmp_path, source):
    from astra_shared.param_parsing import RfParamParseError
    from click.testing import CliRunner

    import cli
    import cli_config

    monkeypatch.setattr(
        cli_config,
        "load_config",
        lambda *args: {"rf": {"rf_schema_version": 2, "clutter_mode": "disabled"}},
    )
    monkeypatch.setattr(cli_config, "normalize_config", lambda config: None)
    monkeypatch.setattr(cli_config, "validate_config", lambda config: [])
    error = (
        ec.EngineInputError({"error": "invalid_numeric_input", "detail": "eirp_dbw must be finite"}, 400)
        if source == "engine"
        else RfParamParseError("eirp_dbw must be finite", codes=["eirp_dbw_invalid"], field="eirp_dbw")
    )
    monkeypatch.setattr(cli_engine, "run_batch", Mock(side_effect=error))
    config = tmp_path / "config.json"
    config.write_text("{}")
    result = CliRunner().invoke(cli.satplan, ["run", str(config), "--output-dir", str(tmp_path)])
    assert result.exit_code == cli.EXIT_CONFIG_ERROR, result.output
    assert "Config error:" in result.output
    assert "eirp_dbw" in result.output
