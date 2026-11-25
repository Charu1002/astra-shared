#!/usr/bin/env python3
"""E2E P1-P4 of the multi-beam coverage CSV plan (v6, section 9.2), against the real app.

These runs need the radio and constellation engines of the release set running, like
the rest of this suite. Each run is prepared the way the loading page does it
(``prepare=1``, then the viewer URL with the run's ``run_id``) and checked in the
real viewer page:

* P1 - Coverage viewer, GEO multi-beam: "Open Coverage CSV in Excel" downloads this
  run's coverage_grid.csv (the 52-column multi-beam header).
* P2 - Footprint viewer, GEO multi-beam: "Open Coverage Grid CSV" downloads this
  run's coverage_grid.csv.
* P3 - Losses 2.0 / 0.5: the pop-up's "C (carrier)" is the point's rx and the CSV
  row's received_power_dbm (within 0.01 dB); the pop-up has no "Rx Power" and no
  "Polarization Loss" line.
* P4 - GEO single-beam with two named satellites: each satellite's globe label is
  the sat_name of its served rows.
"""

from __future__ import annotations

import csv
import io
import json
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from playwright.sync_api import Page

pytestmark = pytest.mark.e2e

# Appendix A of the plan: the single-beam header with the beam group before the MCS pair.
MULTIBEAM_HEADER_PREFIX = ["timestamp", "sat_id", "sat_name", "grid_lat", "grid_lon"]
BEAM_GROUP = ["serving_beam", "serving_freq_group", "i_dbm", "n_dbm", "cinr_db", "serving_beam_pfd_dbw_m2"]

BEAMS = [
    {"label": "Mumbai", "target_lat": 19.08, "target_lon": 72.88, "freq_group": 1},
    {"label": "Delhi", "target_lat": 28.61, "target_lon": 77.21, "freq_group": 2},
    {"label": "Bangalore", "target_lat": 12.97, "target_lon": 77.59, "freq_group": 1},
]


def _geo_params(analysis_mode: str, *, multibeam: bool = True, satellites=None, **overrides) -> dict:
    params = {
        "const_mode": "geo",
        "analysis_mode": analysis_mode,
        "geo_source": "manual",
        "geo_satellites_json": json.dumps(satellites or [{"name": "GEO-1", "lon": 83.0, "inc": 0.0}]),
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "eirp": "70",
        "rx_gain": "0",
        "frequency": "12",
        "antenna_model": "gaussian",
        "beamwidth": "3",
        "additional_losses_db": "2.0",
        "polarization_loss_db": "0.5",
        "epoch": "2026-11-23T04:00:00Z",
    }
    if analysis_mode == "coverage":
        params.update(
            {
                "cov_lat": "20",
                "cov_lon": "78",
                "cov_side": "1500",
                "grid_granularity": "150",
                "min_el_deg": "10",
                "step_s": "60",
                "duration_h": "0",
            }
        )
    else:
        params["rx_power_threshold_dbm"] = "-130"
    if multibeam:
        params.update(
            {
                "multibeam_enabled": "1",
                "multibeam_json": json.dumps(BEAMS),
                "freq_reuse_factor": "2",
                "multibeam_bandwidth_mhz": "500",
            }
        )
    params.update(overrides)
    return params


def _prepare_coverage(page: Page, base_url: str, params: dict) -> str:
    """The loading page's prepare call; returns the run's viewer URL."""
    response = page.request.get(f"{base_url}/globe?{urlencode({**params, 'prepare': '1'})}", timeout=300_000)
    body = response.json()
    assert response.ok and body.get("ready") is True, body
    return f"{base_url}/globe?{urlencode({**params, 'run_id': body['run_id'], 'ready': '1'})}"


def _prepare_footprint(page: Page, base_url: str, params: dict) -> str:
    response = page.request.get(
        f"{base_url}/footprint?{urlencode({**params, 'prepare': '1'})}", max_redirects=0, timeout=300_000
    )
    assert response.status == 302, response.text()
    location = response.headers["location"]
    return location if location.startswith("http") else f"{base_url}{location}"


def _run_id(viewer_url: str) -> str:
    return parse_qs(urlparse(viewer_url).query)["run_id"][0]


def _download_from_link(page: Page, link_text: str) -> tuple[str, str]:
    """Click a viewer CSV link; returns (url requested, file text)."""
    with page.expect_download(timeout=60_000) as download_info:
        page.get_by_text(link_text, exact=True).click()
    download = download_info.value
    with open(download.path(), encoding="utf-8-sig", newline="") as handle:
        return download.url, handle.read()


def _rows(text: str) -> tuple[list[str], list[dict]]:
    reader = csv.DictReader(io.StringIO(text))
    return reader.fieldnames, list(reader)


def _assert_multibeam_header(header: list[str]) -> None:
    assert len(header) == 52, header
    assert header[:5] == MULTIBEAM_HEADER_PREFIX
    assert header[-8:] == [*BEAM_GROUP, "mcs_index", "peak_data_rate_bps"]
    assert "c_dbm" not in header and "per_beam_pfd_dbw_m2" not in header


def test_p1_coverage_viewer_link_downloads_the_runs_coverage_grid_csv(page: Page, base_url: str):
    viewer_url = _prepare_coverage(page, base_url, _geo_params("coverage"))
    run_id = _run_id(viewer_url)
    page.goto(viewer_url)

    url, text = _download_from_link(page, "Open Coverage CSV in Excel")

    assert urlparse(url).path == "/coverage_log"
    assert parse_qs(urlparse(url).query).get("run_id") == [run_id]
    header, rows = _rows(text)
    _assert_multibeam_header(header)
    assert rows
    served = [r for r in rows if not r["no_coverage_reason"]]
    assert served and {(r["sat_id"], r["sat_name"]) for r in served} == {("geo-slot-0", "GEO-1")}
    assert text == page.request.get(f"{base_url}/coverage_log?run_id={run_id}").text()


def test_p2_footprint_viewer_link_downloads_the_runs_coverage_grid_csv(page: Page, base_url: str):
    viewer_url = _prepare_footprint(page, base_url, _geo_params("footprint"))
    run_id = _run_id(viewer_url)
    page.goto(viewer_url)

    url, text = _download_from_link(page, "Open Coverage Grid CSV")

    assert urlparse(url).path == "/coverage_log"
    assert parse_qs(urlparse(url).query).get("run_id") == [run_id]
    header, rows = _rows(text)
    _assert_multibeam_header(header)
    assert rows
    assert {r["sat_id"] for r in rows if not r["no_coverage_reason"]} == {"geo-slot-0"}
    assert page.request.get(f"{base_url}/multibeam_log?run_id={run_id}").status == 404


def test_p3_carrier_in_the_pop_up_is_the_rows_received_power(page: Page, base_url: str):
    viewer_url = _prepare_coverage(page, base_url, _geo_params("coverage"))
    run_id = _run_id(viewer_url)
    page.goto(viewer_url)
    page.wait_for_function("typeof window.__coverageSelectAt === 'function'", timeout=120_000)
    _header, rows = _rows(page.request.get(f"{base_url}/coverage_log?run_id={run_id}").text())
    served = [r for r in rows if not r["no_coverage_reason"]]
    assert served
    assert {(r["additional_losses_db"], r["polarization_loss_db"]) for r in rows} == {("2.00", "0.50")}

    for row in served[:: max(1, len(served) // 5)]:
        lat, lon = float(row["grid_lat"]), float(row["grid_lon"])
        result = page.evaluate(
            """([lat, lon]) => {
                window.__coverageSelectAt(lat, lon);
                const panel = document.getElementById('click-info');
                return panel.style.display === 'block' ? panel.innerText : '';
            }""",
            [lat, lon],
        )
        assert "Multibeam CINR Analysis" in result, result
        carrier = next(line for line in result.splitlines() if line.startswith("C (carrier):"))
        value = float(carrier.split(":", 1)[1].replace("dBm", "").strip())
        assert abs(value - float(row["received_power_dbm"])) <= 0.01, (carrier, row["received_power_dbm"])
        assert "Rx Power" not in result
        assert "Polarization Loss" not in result


def test_p4_globe_label_of_each_satellite_is_its_rows_sat_name(page: Page, base_url: str):
    satellites = [{"name": "INSAT-3DR", "lon": 74.0, "inc": 0.0}, {"name": "GSAT-30", "lon": 83.0, "inc": 0.0}]
    viewer_url = _prepare_coverage(page, base_url, _geo_params("coverage", multibeam=False, satellites=satellites))
    run_id = _run_id(viewer_url)
    page.goto(viewer_url)
    page.wait_for_function(
        "window.__coverageViewer && window.__coverageViewer.entities.values.some((e) => e.label)",
        timeout=120_000,
    )
    labels = page.evaluate(
        """() => Object.fromEntries(
            window.__coverageViewer.entities.values
                .filter((e) => e.label)
                .map((e) => [e.id, e.label.text.getValue()])
        )"""
    )
    _header, rows = _rows(page.request.get(f"{base_url}/coverage_log?run_id={run_id}").text())
    names = {r["sat_id"]: r["sat_name"] for r in rows if not r["no_coverage_reason"]}

    assert names, "the run has no served row"
    for sat_id, sat_name in names.items():
        assert labels.get(sat_id) == sat_name, (sat_id, sat_name, labels)
