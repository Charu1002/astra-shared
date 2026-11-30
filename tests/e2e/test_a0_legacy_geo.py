"""A0 §14.3 R1 regression for the legacy GEO multibeam path."""

import csv
import io
import json
import math
from datetime import datetime
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import numpy as np
import pytest
from click.testing import CliRunner
from playwright.sync_api import TimeoutError as BrowserTimeout, expect

from tests.e2e.a0_radio_capture import artifact_dir, radio_capture, write_receipt  # noqa: F401 (pytest fixture)
from tests.e2e.test_a0_t1_sources import SPHERE_RADIUS_M, WGS84_A_M, WGS84_F, _ecef, _utc
from tests.multibeam_coverage_oracle import NEW_HEADER

pytestmark = pytest.mark.e2e

EPOCH = "2026-11-29T00:00:00Z"
BBOX = (70, 40, 83, 49.61166575920164)
STEP_KM = 78.98142857142857
TARGETS = [(45, 83, "East", 1), (45, 75, "Central", 2), (40, 70, "West", 2)]
PFD_BAND = "C-6825-7075-FSS"
FOOTPRINT_HEADER = [
    "timestamp", "beam_label", "freq_group", "target_lat", "target_lon", "sat_lat", "sat_lon", "sat_alt_km",
    "footprint_area_km2", "peak_rx_power_dbm", "rx_power_threshold_dbm",
]


def _project(*, pfd=False, mask=5):
    beams = [(0, 0, "Nadir", 1)] if pfd else TARGETS
    return {
        "constellation": {"mode": "geo", "geo": {
            "source": "manual", "epoch": EPOCH, "duration_h": 0.1, "step_s": 60,
            "satellites": [{"name": "Legacy-GEO-PFD" if pfd else "Legacy-GEO-83E", "lon": 0 if pfd else 83, "inc": 0}],
            "multibeam_enabled": True, "multibeam_bandwidth_mhz": 10 if pfd else 500,
            "freq_reuse_factor": 1 if pfd else 3, "cinr_floor_db": -12,
            "beams": [{"target_lat": lat, "target_lon": lon, "label": label, "freq_group": group}
                      for lat, lon, label, group in beams],
        }},
        "analysis": {"mode": "coverage", "coverage": {
            "lat": 0 if pfd else 45, "lon": 0 if pfd else 76.5, "side_length_km": 100,
            "granularity_km": 50 if pfd else STEP_KM, "min_el": mask,
        }},
        "rf": {"rf_schema_version": 1, "frequency_ghz": 6.95 if pfd else 12,
               "antenna_model": "gaussian", "beamwidth_deg": 4.5 if pfd else 1,
               "tx_power_dbw": 40, "max_gain_dbi": 30, "eirp_dbw": 70, "rx_gain_dbi": 0,
               "bandwidth_mhz": 10, "clutter_mode": "disabled", "atmospheric_mode": "disable",
               "additional_losses_db": 0, "polarization_loss_db": 0,
               "compute_pfd": pfd, "pfd_limit_band": PFD_BAND if pfd else "none"},
    }


def _rows(data, expected_header):
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    assert reader.fieldnames == expected_header
    rows = list(reader)
    assert rows
    return rows


def _run_cli_coverage(output, config, capture):
    from cli import satplan

    project = output / "config.json"
    project.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    mark = capture.mark()
    result = CliRunner().invoke(satplan, ["run", str(project), "--output-dir", str(output)])
    assert result.exit_code == 0, result.output
    export = output / "coverage_grid.csv"
    assert result.stdout.splitlines()[-1] == str(export)
    assert not (output / "multibeam_cinr.csv").exists()
    (job,) = capture.jobs_since(mark, "/jobs/multibeam-cinr")
    rows = _rows(export.read_bytes(), NEW_HEADER)
    assert {datetime.fromisoformat(row["timestamp"]) for row in rows} == {datetime.fromisoformat(EPOCH)}
    return rows, job


def _angle(a, b):
    return math.degrees(math.atan2(np.linalg.norm(np.cross(a, b)), float(np.dot(a, b))))


def _satellite_vector(body):
    return _ecef(body["sat_lat"], body["sat_lon"], body["sat_alt_km"] * 1000, WGS84_A_M, WGS84_F)


def _target(ground):
    return _ecef(*ground, 0, WGS84_A_M, WGS84_F)


def _elevation(satellite, ground):
    lat, lon = map(math.radians, ground)
    up = np.array([math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat)])
    return 90 - _angle(satellite - _target(ground), up)


def _power(satellite, beam_centre, ground):
    line = _target(ground) - satellite
    angle = _angle(_target(beam_centre) - satellite, line)
    pattern = max(-30, -12.04 * angle**2)
    loss = 20 * math.log10(np.linalg.norm(line)) + 20 * math.log10(12e9) - 147.55
    return 70 + pattern - loss + 30


def test_legacy_geo_coverage_centres(monkeypatch, tmp_path, radio_capture):
    import cli_engine

    # The legacy CLI gets an arbitrary bbox from preset resolution. Supply the
    # plan's already-resolved rectangle at that boundary; the CLI, grid and RF
    # worker, Radio HTTP request, and CSV exporter run through their normal path.
    monkeypatch.setattr(cli_engine, "boundary_bbox", lambda _boundary: BBOX)
    output = artifact_dir(tmp_path, "legacy_geo", "coverage-centres")
    rows, job = _run_cli_coverage(output, _project(), radio_capture)
    request = job["request"]
    assert request["bbox"] == list(BBOX) and request["step_km"] == STEP_KM
    satellite = _satellite_vector(request)
    checked = []
    for lat, lon, label, group in TARGETS:
        (row,) = [row for row in rows if (float(row["grid_lat"]), float(row["grid_lon"])) == (lat, lon)]
        assert row["serving_beam"] == label and int(row["serving_freq_group"]) == group
        beam = _target((lat, lon))
        distance = np.linalg.norm(satellite - beam) / 1000
        elevation = _elevation(satellite, (lat, lon))
        assert float(row["distance_km"]) == pytest.approx(distance, rel=0, abs=0.1)
        assert float(row["elevation_deg"]) == pytest.approx(elevation, rel=0, abs=0.01)
        assert float(row["off_axis_deg"]) == pytest.approx(0, abs=0.01)
        spherical_target = _ecef(lat, lon, 0, SPHERE_RADIUS_M, 0)
        spherical_error = _angle(beam - satellite, spherical_target - satellite)
        assert abs(float(row["off_axis_deg"]) - spherical_error) > 0.01
        checked.append({"csv_row": row, "wgs84_distance_km": float(distance), "wgs84_elevation_deg": elevation,
                        "spherical_target_off_axis_deg": spherical_error})
    write_receipt(output, radio_jobs=[job], centres=checked)


@pytest.mark.parametrize(("mask", "served", "legacy_label_hz"), [(0, 9, 1_000_000), (89.9, 1, 4000)])
def test_legacy_geo_pfd(mask, served, legacy_label_hz, tmp_path, radio_capture):
    output = artifact_dir(tmp_path, "legacy_geo", f"pfd-{mask}")
    rows, job = _run_cli_coverage(output, _project(pfd=True, mask=mask), radio_capture)
    assert job["request"]["min_el_deg"] == mask and job["request"]["step_km"] == 50
    assert len(rows) == 9 and sum(bool(row["received_power_dbm"]) for row in rows) == served
    (centre,) = [row for row in rows if float(row["grid_lat"]) == float(row["grid_lon"]) == 0]
    assert centre["pfd_limit_band"] == PFD_BAND
    sat = _satellite_vector(job["request"])
    distance = np.linalg.norm(sat - _target((0, 0)))
    pfd = 70 - 10 * math.log10(4 * math.pi * distance**2)
    # These are the two checks of the frozen preset at elevation >= 25°.
    checks = [(limit - reference, reference, limit, bandwidth) for bandwidth, limit in [(4000, -144), (1e6, -124)]
              for reference in [pfd + 10 * math.log10(bandwidth / 1e7)]]
    margin, reference, limit, binding_hz = min(checks)
    assert binding_hz == 1e6
    for field, expected in (("pfd_ref_dbw_m2", reference), ("pfd_limit_dbw_m2", limit), ("pfd_margin_db", margin)):
        assert float(centre[field]) == pytest.approx(expected, abs=0.00051, rel=0), field
    assert float(centre["pfd_ref_bw_hz"]) == legacy_label_hz
    write_receipt(output, radio_jobs=[job], mask_deg=mask, served=served, centre=centre,
                  binding_bandwidth_hz=binding_hz, published_bandwidth_hz=legacy_label_hz,
                  inherited_label_mismatch=legacy_label_hz != binding_hz)


def _import_and_open_legacy(page, base_url, output):
    name = f"legacy-geo-{uuid4().hex[:8]}"
    config = {"name": name, **_project()}
    content = json.dumps(config, indent=2).encode()
    (output / "legacy-input.json").write_bytes(content)
    page.goto(base_url)
    page.locator("button[data-tab='project-manager']").click()
    with page.expect_response(lambda r: urlsplit(r.url).path == "/import_project") as imported:
        with page.expect_file_chooser() as chooser:
            page.locator(".pm-import-btn").click()
        chooser.value.set_files({"name": f"{name}.json", "mimeType": "application/json", "buffer": content})
    assert imported.value.ok and imported.value.json()["success"], imported.value.text()
    expect(page.locator("#pmImportError")).to_be_hidden()
    with page.expect_response(lambda r: urlsplit(r.url).path.startswith("/load_project/")) as opened:
        page.locator("#pmProjectTable tr", has_text=name).locator(".pm-load-link").click()
    assert opened.value.ok, opened.value.text()
    page.locator("button[data-tab='constellation']").click()
    expect(page.locator("input[name='const_mode'][value='geo']")).to_be_checked()
    expect(page.locator("#multibeam_enabled")).to_be_checked()
    expect(page.locator("#freq_reuse_factor")).to_have_value("3")
    expect(page.locator("#freq_reuse_factor option")).to_have_count(4)
    assert page.locator("#freq_reuse_factor option").evaluate_all("els => els.map(el => el.value)") == ["1", "2", "3", "4"]
    expect(page.locator("#cinr_floor_db")).to_have_value("-12")
    expect(page.locator("[name='multibeam_bandwidth_mhz']")).to_have_value("500")
    restored = json.loads(page.locator("#multibeam_json").input_value())
    assert [(b["target_lat"], b["target_lon"], b["label"], b["freq_group"]) for b in restored] == TARGETS
    return imported.value.json().get("name", name)


def test_legacy_geo_import_and_footprint(page, base_url, tmp_path, radio_capture):
    output = artifact_dir(tmp_path, "legacy_geo", "import-footprint")
    name = _import_and_open_legacy(page, base_url, output)
    try:
        page.locator("button[data-tab='analysis']").click()
        page.locator("label.mode-option", has_text="Satellite Footprint").click()
        centre = (45, 75)
        nominal_sat = _ecef(0, 83, 35_786_000, WGS84_A_M, WGS84_F)
        threshold = _power(nominal_sat, centre, centre) - 15
        page.locator("[name='rx_power_threshold_dbm']").fill(str(threshold))
        page.evaluate("""epoch => {
            const open = window.open.bind(window);
            window.open = (url, ...args) => {
                const next = new URL(url, location.origin);
                if (next.pathname === '/footprint') next.searchParams.set('epoch', epoch);
                return open(next.toString(), ...args);
            };
        }""", EPOCH)
        mark = radio_capture.mark()
        with page.expect_popup() as popup:
            page.locator("#runSimBtn").click()
        viewer = popup.value
        def ready(url):
            return urlsplit(url).path == "/footprint" and parse_qs(urlsplit(url).query).get("ready") == ["1"]

        deadline = monotonic() + 120
        while not ready(viewer.url):
            try:
                viewer.wait_for_url(ready, wait_until="commit", timeout=7000)
                break
            except BrowserTimeout:
                run = parse_qs(urlsplit(viewer.url).query).get("run_id")
                if run:
                    progress = page.request.get(f"{base_url}/footprint_progress", params={"run_id": run[0]}, timeout=5000)
                    assert progress.ok, progress.text()[:400]
                    assert not progress.json().get("error"), progress.text()
                if monotonic() >= deadline:
                    raise
        run_id = parse_qs(urlsplit(viewer.url).query)["run_id"][0]
        kwargs = {"params": {"run_id": run_id}}
        response = page.request.get(f"{base_url}/footprint_timestep/0", **kwargs)
        assert response.ok, response.text()
        timestep = response.json()
        assert timestep["multibeam"] is True
        (beam,) = [beam for beam in timestep["beam_footprints"] if beam["beam_label"] == "Central"]
        (footprint_job,) = radio_capture.jobs_since(mark, "/jobs/footprint")
        (overlay_job,) = radio_capture.jobs_since(mark, "/jobs/multibeam-cinr")
        assert overlay_job["request"]["min_el_deg"] == 5
        satellite = _satellite_vector(overlay_job["request"])
        actual_threshold = timestep["rx_power_threshold_dbm"]
        assert actual_threshold == pytest.approx(beam["peak_rx_power_dbm"] - 15, rel=0, abs=0.03)
        vertex_errors = [abs(_power(satellite, centre, tuple(vertex)) - actual_threshold) for vertex in beam["boundary"]]
        assert len(vertex_errors) == 36
        assert max(vertex_errors) <= 0.03
        for route, filename, header in (
            ("/multibeam_footprint_log", "multibeam_footprint.csv", FOOTPRINT_HEADER),
            ("/coverage_log", "coverage_grid.csv", NEW_HEADER),
        ):
            download = page.request.get(base_url + route, **kwargs)
            assert download.ok, download.text()
            data = download.body()
            rows = _rows(data, header)
            if route == "/multibeam_footprint_log":
                assert {row["beam_label"] for row in rows} == {target[2] for target in TARGETS}
                assert {float(row["rx_power_threshold_dbm"]) for row in rows} == {round(actual_threshold, 1)}
            else:
                assert {_utc(row["timestamp"]) for row in rows} == {_utc(timestep["timestamp"])}
            (output / filename).write_bytes(data)
        viewer.close()
        write_receipt(output, astra_run_id=run_id, requested_epoch=EPOCH, timestep=timestep,
                      worst_vertex_error_db=max(vertex_errors),
                      radio_jobs=[footprint_job, overlay_job])
    finally:
        deleted = page.request.delete(f"{base_url}/delete_project/{name}")
        assert deleted.ok, deleted.text()
