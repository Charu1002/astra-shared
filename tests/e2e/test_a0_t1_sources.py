"""A0 §10.1 source acceptance through the web form and matched HTTP services."""

import csv
import io
import json
import math
import re
import time
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import numpy as np
import pytest
from playwright.sync_api import Page, expect
from playwright.sync_api import TimeoutError as BrowserTimeout

from tests.e2e.a0_radio_capture import artifact_dir, radio_capture, write_receipt  # noqa: F401 (pytest fixture)

WGS84_A_M = 6_378_137.0
WGS84_F = 1 / 298.257223563
SPHERE_RADIUS_M = 6_371_000.0
SATELLITE = (45.0, -75.0, 600.0)
GROUND = (47.0, -72.0)
MIN_ELEVATION_DEG = 5.0
DB_TOLERANCE = 0.01
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "a0_t1_sources"
SOURCES = json.loads((FIXTURES / "sources.json").read_text(encoding="utf-8"))


def _ecef(lat_deg, lon_deg, height_m, semimajor_m, flattening):
    lat, lon = math.radians(lat_deg), math.radians(lon_deg)
    eccentricity_sq = flattening * (2 - flattening)
    prime_vertical = semimajor_m / math.sqrt(1 - eccentricity_sq * math.sin(lat) ** 2)
    return np.array(
        [
            (prime_vertical + height_m) * math.cos(lat) * math.cos(lon),
            (prime_vertical + height_m) * math.cos(lat) * math.sin(lon),
            (prime_vertical * (1 - eccentricity_sq) + height_m) * math.sin(lat),
        ]
    )


def _reference(satellite, ground, beamwidth_deg, *, semimajor_m=WGS84_A_M, flattening=WGS84_F):
    # Use the entered coordinates and the §10.1 equations independently of Radio and Shared.
    sat_lat, sat_lon, sat_alt_km = satellite
    sat = _ecef(sat_lat, sat_lon, 1000 * sat_alt_km, semimajor_m, flattening)
    ground_ecef = _ecef(*ground, 0, semimajor_m, flattening)
    elevation, power, cn = _reference_from_vectors(sat, ground_ecef, ground, beamwidth_deg)
    return (power, cn) if elevation >= MIN_ELEVATION_DEG else None


def _reference_from_vectors(sat, ground_ecef, ground, beamwidth_deg):
    lat, lon = map(math.radians, ground)
    up = np.array([math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat)])
    los = sat - ground_ecef
    distance = np.linalg.norm(los)
    elevation = math.degrees(math.asin(np.clip(np.dot(los, up) / distance, -1, 1)))
    off_axis_deg = math.degrees(math.atan2(np.linalg.norm(np.cross(sat, los)), np.dot(sat, los)))
    pattern_db = max(-30.0, -12.04 * (off_axis_deg / beamwidth_deg) ** 2)
    path_loss_db = 20 * math.log10(distance) + 20 * math.log10(12e9) - 147.55
    power_dbm = 50 + 30 + 30 + pattern_db - path_loss_db
    noise_dbm = 10 * math.log10(1000 * 1.380649e-23 * 290 * 10e6)
    return elevation, power_dbm, power_dbm - noise_dbm


def _fill_fixed_form(page: Page, base_url, product, satellite, beamwidth_deg):
    page.goto(base_url, wait_until="domcontentloaded")
    page.locator("button[data-tab='constellation']").click()
    page.locator("label.mode-option", has_text="Single Fixed Satellite").click()
    for key, value in zip(("lat", "lon", "alt_km"), satellite, strict=True):
        page.locator(f"[name='fixed_sat_{key}']").fill(str(value))

    _select_analysis(page, product)
    _fill_rf(page, beamwidth_deg)


def _select_analysis(page, product):
    page.locator("button[data-tab='analysis']").click()
    mode = "Point Analysis" if product == "point" else "Coverage Prediction"
    page.locator("label.mode-option", has_text=mode).click()


def _fill_rf(page, beamwidth_deg):
    page.locator("button[data-tab='rf']").click()
    page.locator("[name='antenna_model']").select_option("gaussian")
    page.locator("[name='pointing_mode']").select_option("nadir")
    page.locator("[name='clutter_mode']").select_option("disabled")
    atmosphere = page.locator("[name='atmospheric_mode']")
    if atmosphere.is_enabled():
        atmosphere.select_option("disable")
    expect(atmosphere).to_have_value("disable")
    for name, value in {
        "frequency_ghz": 12,
        "bandwidth_mhz": 10,
        "system_noise_temp_k": 290,
        "rx_gain_dbi": 30,
        "tx_power_dbw": 20,
        "max_gain_dbi": 30,
        "beamwidth_deg": beamwidth_deg,
        "additional_losses_db": 0,
        "polarization_loss_db": 0,
    }.items():
        page.locator(f"[name='{name}']").fill(str(value))
    expect(page.locator("[name='eirp_dbw']")).to_have_value("50.0")
    page.locator("button[data-tab='analysis']").click()


def _run_and_read_csv(page: Page, base_url, output, *, viewer_path, csv_path, filename):
    with page.expect_popup(timeout=30_000) as opened:
        page.locator("#runSimBtn").click()
    viewer = opened.value

    def ready(url):
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        return parsed.path == viewer_path and query.get("ready") == ["1"] and bool(query.get("run_id"))

    try:
        deadline = time.monotonic() + 240
        while not ready(viewer.url):
            try:
                viewer.wait_for_url(ready, wait_until="commit", timeout=7_000)
                break
            except BrowserTimeout:
                run_id = parse_qs(urlsplit(viewer.url).query).get("run_id")
                if run_id:
                    progress = page.request.get(f"{base_url}{viewer_path}_progress", params={"run_id": run_id[0]})
                    assert not (progress.ok and progress.json().get("error")), progress.text()
                if time.monotonic() >= deadline:
                    raise

        query = parse_qs(urlsplit(viewer.url).query)
        assert float(query["min_el_deg"][0]) == MIN_ELEVATION_DEG
        run_id = query["run_id"][0]
        response = page.request.get(base_url + csv_path, params={"run_id": run_id})
        assert response.ok, f"{filename} for {run_id}: HTTP {response.status} {response.text()[:300]}"
        assert filename in response.headers.get("content-disposition", "")
        data = response.body()
    finally:
        viewer.close()
    (output / filename).write_bytes(data)
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline="")))
    assert rows, f"{filename} for {run_id} has no rows"
    return run_id, rows


def _assert_link(row, sat_id, reference):
    assert row["sat_id"] == sat_id
    power_dbm, cn_db = reference
    assert float(row["received_power_dbm"]) == pytest.approx(power_dbm, abs=DB_TOLERANCE)
    assert float(row["cn_db"]) == pytest.approx(cn_db, abs=DB_TOLERANCE)


@pytest.mark.e2e
@pytest.mark.parametrize("ground", [pytest.param(GROUND, id="t1-fixed-web-point")])
def test_fixed_web_point(page, base_url, tmp_path, ground, radio_capture):
    beamwidth_deg = 45.0
    _fill_fixed_form(page, base_url, "point", SATELLITE, beamwidth_deg)
    page.locator("[name='point_lat']").fill(str(ground[0]))
    page.locator("[name='point_lon']").fill(str(ground[1]))
    page.locator("[name='point_min_el']").fill(str(MIN_ELEVATION_DEG))

    case_id = "t1-fixed-web-point"
    output = artifact_dir(tmp_path, "t1_web", case_id)
    offset = radio_capture.mark()
    run_id, rows = _run_and_read_csv(
        page, base_url, output, viewer_path="/view", csv_path="/rf_log", filename="point_analysis.csv"
    )
    reference = _reference(SATELLITE, ground, beamwidth_deg)
    assert reference is not None
    for row in rows:
        _assert_link(row, "FIXED_SAT", reference)
        assert row["rank"] == "1"
    jobs = radio_capture.jobs_since(offset, "/jobs/rf-log")
    for row in rows:
        job, = _point_jobs(jobs, ground, _utc(row["timestamp"]))
        request_states = _candidates(job, "point", _utc(row["timestamp"]))
        assert list(request_states) == ["FIXED_SAT"]
    write_receipt(output, astra_run_id=run_id, case_ids=[case_id], radio_jobs=jobs)


def _import_coverage_rectangle(page, center, step_km):
    lat, lon = center
    # Offset the bounding-box origin by two grid steps to sample the centre itself.
    half_lat = 2 * step_km / 110.574
    half_lon = 2 * step_km / (111.320 * math.cos(math.radians(lat)) + 1e-9)
    west, east, south, north = lon - half_lon, lon + half_lon, lat - half_lat, lat + half_lat
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
    name = f"A0 T1 {uuid4().hex[:8]}"
    geojson = {
        "type": "Feature",
        "properties": {"name": name},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }

    return _import_polygon(page, geojson)


def _import_polygon(page, geojson):
    page.locator("button[data-aoi-mode='polygon']").click()
    page.locator("label.polygon-source-option", has_text="Import Polygon").click()
    page.locator("#polygonImportFile").set_input_files(
        {
            "name": "rectangle.geojson",
            "mimeType": "application/geo+json",
            "buffer": json.dumps(geojson).encode(),
        }
    )
    with page.expect_response(lambda r: urlsplit(r.url).path == "/polygon/import") as upload:
        page.locator("#polygonImportBtn").click()
    assert upload.value.ok, upload.value.text()
    (polygon,) = upload.value.json()["polygons"]
    return polygon["polygon"]["id"], geojson["properties"]["name"]


def _set_coverage_grid(page, polygon_id, name, step_km):
    entry = page.locator(".polygon-list-entry", has_text=name)
    spacing = entry.locator(".polygon-granularity-input")
    if float(spacing.input_value() or "nan") != step_km:
        with page.expect_response(
            lambda r: urlsplit(r.url).path == f"/polygon/{polygon_id}" and r.request.method == "PUT"
        ) as update:
            spacing.fill(str(step_km))
            spacing.press("Tab")
        assert update.value.ok, update.value.text()
    # Selecting an AOI can reset the input to its default.
    page.locator("[name='coverage_min_el']").fill(str(MIN_ELEVATION_DEG))


def _utc(value):
    timestamp = datetime.fromisoformat(value)
    assert timestamp.tzinfo is not None, value
    timestamp = timestamp.astimezone(timezone.utc)
    # Radio publishes sample times at millisecond precision. The fixed
    # producer can put microseconds in the request timeline.
    return timestamp.replace(microsecond=timestamp.microsecond // 1000 * 1000)


def _same_coordinate(actual, expected):
    return float(actual) == pytest.approx(expected, abs=1e-5, rel=0)


def _coverage_jobs(jobs, ground, utc):
    return [job for job in jobs if job["request"].get("coverage_time")
            and _utc(job["request"]["coverage_time"]) == utc
            and _same_coordinate(job["request"]["center_lat"], ground[0])
            and _same_coordinate(job["request"]["center_lon"], ground[1])]


def _point_jobs(jobs, ground, utc):
    return [job for job in jobs if _same_coordinate(job["request"]["ground_lat_deg"], ground[0])
            and _same_coordinate(job["request"]["ground_lon_deg"], ground[1])
            and _candidates(job, "point", utc)]


def _candidates(job, product, utc):
    satellites = job["request"]["satellites"]
    if product == "coverage":
        return {
            str(sat.get("canonical_sat_id") or sat["id"]): {
                "position_ecef_m": _ecef(sat["lat"], sat["lon"], 1000 * sat["alt_km"], WGS84_A_M, WGS84_F).tolist(),
                "velocity_ecef_m_s": [sat[key] for key in ("vel_x", "vel_y", "vel_z")],
            }
            for sat in satellites
        }

    candidates = {}
    for sat in satellites:
        timeline = sat["positions"]
        for index in range(0, len(timeline), 7):
            if _utc(timeline[index]) == utc:
                sat_id = str(sat["id"])
                assert sat_id not in candidates, (sat_id, utc)
                candidates[sat_id] = {"position_ecef_m": timeline[index + 1:index + 4],
                                      "velocity_ecef_m_s": timeline[index + 4:index + 7]}
    return candidates


def _fill_moving_form(page, base_url, run):
    source, product, epoch = (run[key] for key in ("source", "product", "epoch"))
    page.goto(base_url, wait_until="domcontentloaded")
    _select_analysis(page, product)
    page.locator("button[data-tab='constellation']").click()
    duration_and_step = None
    if source == "walker":
        walker = SOURCES["walker"]
        page.locator("label.mode-option", has_text="Generate Synthetic").click()
        page.locator("#constellation_pattern").select_option(walker["pattern"])
        for field, key in {"num_planes": "planes", "sats_per_plane": "sats_per_plane", "altitude_km": "alt_km",
                           "inclination_deg": "inc_deg", "raan_spacing": "raan_spacing_deg", "phase_offset": "phase_offset_deg"}.items():
            page.locator(f"[name='{field}']").fill(str(walker[key]))
        page.locator("#epochInput").fill(epoch)
        duration_and_step = walker["duration_h"], walker["step_s"]
    elif source == "manual-geo":
        geo = SOURCES["manual_geo"]
        page.locator("label.mode-option", has_text="GEO/IGSO Satellites").click()
        page.locator("label.geo-source-option", has_text="Manual Entry").click()
        (satellite,) = geo["satellites"]
        page.locator("#geo-import-file").set_input_files({
            "name": "t1-geo.csv", "mimeType": "text/csv",
            "buffer": f"name,lon,inc\n{satellite['name']},{satellite['lon']},{satellite['inc']}\n".encode(),
        })
        expect(page.locator("#geo-satellite-list .geo-sat-name")).to_have_value(satellite["name"])
        duration_and_step = geo["duration_h"], geo["step_s"]
        page.evaluate("""epoch => {
            const open = window.open.bind(window);
            window.open = (url, ...args) => {
                const viewer = new URL(url, location.origin);
                if (['/globe', '/view'].includes(viewer.pathname) && viewer.searchParams.get('const_mode') === 'geo') {
                    viewer.searchParams.set('epoch', epoch);
                }
                return open(viewer.toString(), ...args);
            };
        }""", epoch)
    else:
        assert source == "tle" and product == "coverage"
        _fill_frozen_tle(page, epoch)

    if product == "point":
        prefix = "geo_" if source == "manual-geo" else ""
        duration, step = duration_and_step
        page.locator(f"[name='{prefix}duration_h']").fill(str(duration))
        page.locator(f"[name='{prefix}step_s']").fill(str(step))
    _fill_rf(page, 45)
    if product == "coverage" and duration_and_step:
        duration, step = duration_and_step
        page.locator("[name='coverage_duration_h']").fill(str(duration))
        page.locator("[name='coverage_step_s']").fill(str(step))


def _fill_frozen_tle(page, epoch):
    tle = SOURCES["tle"]
    path = FIXTURES / tle["file"]
    assert sha256(path.read_bytes()).hexdigest() == tle["tle_sha256"]
    page.locator("label.mode-option", has_text="Generate Synthetic").click()
    page.locator("#epochInput").fill(epoch)
    page.locator("label.mode-option", has_text="TLE-Based Satellites").click()
    page.locator("#live_source_select").select_option("tle_list")
    page.locator("#live_tle_file").set_input_files(str(path))
    expect(page.locator("#live_tle_text")).to_have_value(re.compile(str(tle["catalogue_number"])))
    with page.expect_response(lambda r: urlsplit(r.url).path == "/api/live-tles/validate") as validation:
        page.locator("#validate_tle_list_btn").click()
    assert validation.value.ok, validation.value.text()


def _find_sample(rows, jobs, sample, ground, polygon_id):
    utc = _utc(sample["utc"])
    matching = [row for row in rows if _utc(row["timestamp"]) == utc]
    if polygon_id is not None:
        matching = [row for row in matching if row["polygon_id"] == polygon_id
                    and _same_coordinate(row["grid_lat"], ground[0]) and _same_coordinate(row["grid_lon"], ground[1])]
        assert len(matching) == 1, f"{sample['id']}: expected one centre cell, found {len(matching)}"
        matching_jobs = _coverage_jobs(jobs, ground, utc)
    else:
        assert matching and matching[0]["rank"] == "1", f"{sample['id']}: missing first-ranked row"
        matching_jobs = _point_jobs(jobs, ground, utc)
    assert len(matching_jobs) == 1, f"{sample['id']}: expected one Radio job, found {len(matching_jobs)}"
    return matching[0], matching_jobs[0]


def _check_moving_sample(rows, jobs, sample, ground, polygon_id):
    product = "coverage" if polygon_id is not None else "point"
    row, job = _find_sample(rows, jobs, sample, ground, polygon_id)
    rf = job["request"]["rf" if product == "coverage" else "rf_params"]
    assert float(rf["min_elevation_deg"]) == MIN_ELEVATION_DEG
    assert rf["clutter_mode"] == "disabled" and rf["atmospheric_mode"] == "disable"
    states = _candidates(job, product, _utc(sample["utc"]))
    ground_ecef = _ecef(*ground, 0, WGS84_A_M, WGS84_F)
    links = {
        sat_id: _reference_from_vectors(np.array(state["position_ecef_m"]), ground_ecef, ground, 45)
        for sat_id, state in states.items()
    }
    eligible = [(sat_id, link) for sat_id, link in links.items() if link[0] >= MIN_ELEVATION_DEG]
    assert eligible, f"{sample['id']}: no eligible candidate"
    winner, (elevation, power, cn) = max(eligible, key=lambda result: result[1][1])
    assert winner == sample["sat_id"]
    _assert_link(row, winner, (power, cn))
    assert float(row["elevation_deg"]) == pytest.approx(elevation, abs=0.01)
    if "elevation_band_deg" in sample:
        low, high = sample["elevation_band_deg"]
        assert low <= elevation <= high, (sample["id"], elevation)
    else:
        assert elevation == pytest.approx(sample["elevation_deg"], rel=0, abs=1e-5)
    return {"case_id": sample["id"], "utc": sample["utc"], "radio_job_id": job["job_id"], "candidates": states,
            "wgs84": {"elevation_deg": elevation, "received_power_dbm": power, "cn_db": cn}, "csv_row": row}


@pytest.mark.e2e
@pytest.mark.parametrize("run", SOURCES["runs"], ids=lambda run: run["id"])
def test_moving_source(page, base_url, tmp_path, radio_capture, run):
    _fill_moving_form(page, base_url, run)
    ground = run["ground"]["lat_deg"], run["ground"]["lon_deg"]
    polygon_id = None
    if run["product"] == "coverage":
        polygon = json.loads((FIXTURES / run["ground"]["coverage_polygon"]).read_text(encoding="utf-8"))
        polygon["properties"]["name"] += f" {uuid4().hex[:8]}"
        polygon_id, name = _import_polygon(page, polygon)
        viewer, url, filename, radio_route = "/globe", "/coverage_log", "coverage_grid.csv", "/jobs/coverage"
    else:
        page.locator("[name='point_lat']").fill(str(ground[0]))
        page.locator("[name='point_lon']").fill(str(ground[1]))
        page.locator("[name='point_min_el']").fill(str(MIN_ELEVATION_DEG))
        viewer, url, filename, radio_route = "/view", "/rf_log", "point_analysis.csv", "/jobs/rf-log"

    try:
        if polygon_id is not None:
            _set_coverage_grid(page, polygon_id, name, 1)
        output = artifact_dir(tmp_path, "t1_web", run["id"])
        offset = radio_capture.mark()
        run_id, rows = _run_and_read_csv(page, base_url, output, viewer_path=viewer, csv_path=url, filename=filename)
        jobs = radio_capture.jobs_since(offset, radio_route)
        checked = [_check_moving_sample(rows, jobs, sample, ground, polygon_id) for sample in run["samples"]]
        matched_ids = {sample["radio_job_id"] for sample in checked}
        write_receipt(output, astra_run_id=run_id, scenario_epoch=run["epoch"], samples=checked,
                      csv_sha256=sha256((output / filename).read_bytes()).hexdigest(),
                      radio_jobs=[job for job in jobs if job["job_id"] in matched_ids])
    finally:
        if polygon_id is not None:
            response = page.request.delete(f"{base_url}/polygon/{polygon_id}")
            assert response.ok, response.text()


@pytest.mark.e2e
@pytest.mark.parametrize(
    "satellite,center,beamwidth_deg,step_km",
    [
        pytest.param(SATELLITE, GROUND, 45.0, 10.0, id="t1-fixed-web-coverage"),
        pytest.param((45.0, 30.0, 550.0), (45.0153, 30.0), 1.0, 1.0, id="t1-fixed-web-coverage-sphere-witness"),
    ],
)
def test_fixed_web_coverage(page, base_url, tmp_path, satellite, center, beamwidth_deg, step_km, radio_capture):
    _fill_fixed_form(page, base_url, "coverage", satellite, beamwidth_deg)
    polygon_id, name = _import_coverage_rectangle(page, center, step_km)
    try:
        _set_coverage_grid(page, polygon_id, name, step_km)
        case_id = "t1-fixed-web-coverage" if beamwidth_deg == 45 else "t1-fixed-web-coverage-sphere-witness"
        output = artifact_dir(tmp_path, "t1_web", case_id)
        offset = radio_capture.mark()
        run_id, rows = _run_and_read_csv(
            page,
            base_url,
            output,
            viewer_path="/globe",
            csv_path="/coverage_log",
            filename="coverage_grid.csv",
        )
    finally:
        response = page.request.delete(f"{base_url}/polygon/{polygon_id}")
        assert response.ok, response.text()

    sample = [row for row in rows if row["polygon_id"] == polygon_id]
    assert len(sample) > 1, "expected several exported grid points in the test rectangle"
    center_rows = []
    for row in sample:
        ground = (float(row["grid_lat"]), float(row["grid_lon"]))
        reference = _reference(satellite, ground, beamwidth_deg)
        if reference is None:
            assert row["sat_id"] == "NO_VISIBLE_SAT"
            assert row["received_power_dbm"] == row["cn_db"] == ""
        else:
            _assert_link(row, "fixed-0", reference)
        if ground == pytest.approx(center, abs=1e-5, rel=0):
            assert reference is not None, "expected the centre of the test rectangle to be served"
            center_rows.append(row)

    assert len(center_rows) == 1, f"expected one exported grid point at {center}, found {len(center_rows)}"
    (center_row,) = center_rows
    utc = _utc(center_row["timestamp"])
    (job,) = _coverage_jobs(radio_capture.jobs_since(offset, "/jobs/coverage"), center, utc)
    assert job["request"]["step_km"] == step_km
    assert float(center_row["effective_granularity_km"]) == step_km
    assert list(_candidates(job, "coverage", utc)) == ["fixed-0"]
    write_receipt(output, astra_run_id=run_id, case_ids=[case_id], radio_jobs=[job])
    if beamwidth_deg == 1.0:
        wgs84 = _reference(satellite, center, beamwidth_deg)
        sphere = _reference(satellite, center, beamwidth_deg, semimajor_m=SPHERE_RADIUS_M, flattening=0)
        assert wgs84 is not None and sphere is not None
        assert abs(wgs84[0] - sphere[0]) > 0.30
        assert abs(float(center_row["received_power_dbm"]) - sphere[0]) > 0.30
