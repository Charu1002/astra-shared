"""The initial live Point sample is stored SQLite-first (REV4-06).

A prepared tle_list/ids_names run writes its record AND the initial sample's
durable projection rows in one transaction before point_analysis.csv gets the
row, so a crash in between cannot leave a CSV-only orphan, and the restore
repair can always rebuild the initial row.
"""

import csv
import uuid
from pathlib import Path

import pytest
from astra_shared import live_source_store

import satellite_planner as sp

ISS_L1 = "1 25544U 98067A   24168.55834491  .00016717  00000+0  30443-3 0  9998"
ISS_L2 = "2 25544  51.6416  16.4891 0005051 113.7533  12.0918 15.49515343457566"
_COLUMNS = ["sat_id", "sat_name", "rx_power_dbm", "serving_target_id", "serving_target", "beam_idle"]


@pytest.fixture
def live(monkeypatch, tmp_path):
    data_dir = Path(sp.BASE_DIR) / ".pytest-tmp" / f"ui-point-initial-{uuid.uuid4().hex}"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ASTRA_DATA_DIR", str(data_dir))
    live_source_store.init_schema()
    monkeypatch.setattr(sp, "HAS_SGP4", True)
    monkeypatch.setattr(sp, "resolve_output_dir", lambda: tmp_path)
    sp.APP.config["TESTING"] = True
    sp._USER_STATES.pop(str(sp.DEV_BYPASS_USER["sub"]), None)

    def build_live(**kwargs):
        us = sp.get_user_state(kwargs["user_id"])
        us.constellation_sats = [{"id": "25544"}]
        return [{"id": "25544"}]

    monkeypatch.setattr(sp, "build_live_coverage_constellation", build_live)
    monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *_a, **_kw: [{"id": "25544"}])
    monkeypatch.setattr(
        sp,
        "_radio_point_analysis_bulk",
        lambda *args, **kwargs: {"columns": list(_COLUMNS), "rows": [["25544", "ISS", -100.0, "T1", "Bengaluru", False]]},
    )
    payload = {
        "source": "tle_list",
        "provider": "user_tle",
        "satellites": [{"norad_id": 25544, "satname": "ISS", "line1": ISS_L1, "line2": ISS_L2}],
    }
    payload_id = "initial-sample-payload"
    monkeypatch.setattr(sp, "get_live_source_selection_enabled", lambda: True)
    import engine_client

    monkeypatch.setattr(engine_client, "live_tles_payload", lambda _payload_id: {"payload": payload})
    params = {
        "const_mode": "live",
        "live_source": "tle_list",
        "payload_id": payload_id,
        "lat": "12.9716",
        "lon": "77.5946",
        "min_el_deg": "10",
        "eirp_dbw": "40",
        "rx_gain_dbi": "30",
        "frequency_ghz": "12",
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "clutter_percentile": "50.0",
        "antenna_model": "isotropic",
        "polling_interval_s": "5",
        "live_recording_duration_h": "0.5",
        "prepare": "1",
    }
    return tmp_path, params


def _data_rows(tmp_path):
    rows = []
    for path in tmp_path.rglob("point_analysis.csv"):
        with path.open(newline="", encoding="utf-8") as stream:
            rows.extend((path, row) for row in csv.DictReader(stream))
    return rows


def test_prepared_live_run_stores_the_initial_sample_as_durable_projection_rows(live):
    tmp_path, params = live
    with sp.APP.test_client() as client:
        body = client.get("/view", query_string=params).get_json()
    assert body.get("ready") is True, body
    run_id = body["run_id"]

    durable = live_source_store.retrieve_point_projection_rows(run_id)
    assert [record["row"][0] for record in durable] == ["25544"]
    record = live_source_store.retrieve_run(run_id)
    assert record["point_analysis"]["projection_keys"] == [durable[0]["key"]]
    # The CSV still gets the initial row (written after the commit).
    run_rows = [row for path, row in _data_rows(tmp_path) if run_id in str(path)]
    assert [row["sat_id"] for row in run_rows] == ["25544"]


def test_a_failed_store_leaves_no_csv_only_initial_row(live, monkeypatch):
    tmp_path, params = live

    def store_fails(*args, **kwargs):
        raise RuntimeError("database is unavailable")

    monkeypatch.setattr(live_source_store, "store_run", store_fails)
    with sp.APP.test_client() as client:
        try:
            client.get("/view", query_string=params)
        except RuntimeError:
            pass

    assert _data_rows(tmp_path) == []


@pytest.mark.parametrize(
    ("pointing", "carries_wavelength_aperture"),
    [({}, False), ({"pointing_mode": "earth_fixed", "targets_json": '[{"target_id": "T1", "target_lat": 12.97, "target_lon": 77.59}]'}, True)],
)
def test_live_point_rf_carries_aperture_radius_wl_only_for_earth_fixed(live, pointing, carries_wavelength_aperture):
    # Nadir keeps main's live RF payload; the wavelength aperture is part of the
    # earth-fixed pointing-config identity only (round-1 P3).
    tmp_path, params = live
    with sp.APP.test_client() as client:
        body = client.get("/view", query_string={**params, **pointing}).get_json()
    assert body.get("ready") is True, body
    rf = live_source_store.retrieve_run(body["run_id"])["point_analysis"]["rf_params"]
    assert ("aperture_radius_wl" in rf) is carries_wavelength_aperture
    assert "aperture_radius_m" in rf
