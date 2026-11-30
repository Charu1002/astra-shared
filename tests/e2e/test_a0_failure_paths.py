"""WP7 UI failure boundary checks on the matched Radio service."""

import csv
import json
from urllib.parse import urlsplit

import pytest
from click.testing import CliRunner

from tests.e2e.a0_radio_capture import artifact_dir, radio_capture, write_receipt  # noqa: F401 (pytest fixture)

pytestmark = pytest.mark.e2e

FIXED = {"lat": 45, "lon": 30, "alt_km": 550}
EPOCH = "2026-11-29T00:00:00Z"


def test_web_footprint_local_rf_refusal(page, base_url, tmp_path, radio_capture):
    output = artifact_dir(tmp_path, "failure_paths", "footprint-local-rf-refusal")
    mark = radio_capture.mark()
    response = page.request.get(f"{base_url}/footprint", headers={"X-Astra-Loading-Prepare": "1"}, params={
        "analysis_mode": "footprint", "prepare": "1", "const_mode": "fixed", "epoch": EPOCH,
        "fixed_sat_lat": FIXED["lat"], "fixed_sat_lon": FIXED["lon"], "fixed_sat_alt_km": FIXED["alt_km"],
        "footprint_duration_h": 0.1, "footprint_step_s": 360, "eirp_dbw": "inf", "clutter_mode": "disabled",
        "rf_schema_version": "1",
    })
    assert response.status == 422, response.text()
    body = response.json()
    assert body["error"] == "request_validation_failed"
    assert any(error["code"] == "eirp_dbw_invalid" for error in body["errors"]), body
    assert not radio_capture.jobs_since(mark, "/jobs/footprint")
    write_receipt(output, web_status=response.status, envelope=body, radio_jobs=[])


@pytest.mark.parametrize("worker_failed", [False, True], ids=["valid-empty", "worker-failure"])
def test_cli_footprint_publication_requires_success(worker_failed, monkeypatch, tmp_path, radio_capture):
    from cli import satplan
    import cli_engine
    import engine_client

    output = artifact_dir(tmp_path, "failure_paths", "footprint-worker-failure" if worker_failed else "footprint-empty")
    config = output / "config.json"
    config.write_text(json.dumps({
        "epoch": EPOCH,
        "constellation": {"mode": "fixed", "fixed": FIXED},
        "analysis": {"mode": "footprint", "footprint": {"duration_h": 0.1, "step_s": 360}},
        "rf": {"rf_schema_version": 1, "frequency_ghz": 12, "clutter_mode": "disabled"},
    }), encoding="utf-8")

    send = cli_engine._radio_footprint_http

    def send_control(satellites, *args, **kwargs):
        # A bad resolved state reaches the real worker, after UI parsing. The
        # other control gives that same worker a legitimate empty input.
        satellites = [dict(satellites[0], lat=95)] if worker_failed else []
        return send(satellites, *args, **kwargs)

    monkeypatch.setattr(cli_engine, "_radio_footprint_http", send_control)
    events = []

    def capture_response(response, **_kwargs):
        path = urlsplit(response.url).path
        if path.startswith("/jobs/") and path.endswith(("/status", "/result")):
            events.append({"path": path, "http_status": response.status_code, "body": response.json()})

    session = engine_client._session(engine_client.RADIO_ENGINE_URL)
    monkeypatch.setitem(session.hooks, "response", [*session.hooks["response"], capture_response])
    mark = radio_capture.mark()
    invocation = CliRunner().invoke(satplan, ["run", str(config), "--output-dir", str(output)])
    (job,) = radio_capture.jobs_since(mark, "/jobs/footprint")
    status, result = events[-2:]
    assert status["path"] == f"/jobs/{job['job_id']}/status" and status["http_status"] == 200
    assert result["path"] == f"/jobs/{job['job_id']}/result"
    engine_status = status["body"]["status"]
    if worker_failed:
        assert engine_status == "FAILED"
        assert result["http_status"] == 500 and result["body"]["error"] == "earth_fixed_runtime_failed"
    else:
        assert engine_status == "COMPLETED"
        assert result["http_status"] == 200 and result["body"]["footprints"] == []
        assert invocation.exit_code == 0, invocation.output

    export = output / "satellite_footprint.csv"
    rows = []
    if export.is_file():
        with export.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))
    eligible = engine_status == "COMPLETED" and result["http_status"] == 200 and invocation.exit_code == 0 and bool(rows)
    assert eligible is not worker_failed
    if eligible:
        assert len(rows) == 1 and rows[0][:2] == ["timestamp", "sat_id"]
    write_receipt(output, radio_jobs=[job], engine_status=engine_status, radio_responses=events,
                  cli_exit=invocation.exit_code, cli_output=invocation.output, export_exists=export.is_file(),
                  export_rows=len(rows), export_eligible=eligible)
