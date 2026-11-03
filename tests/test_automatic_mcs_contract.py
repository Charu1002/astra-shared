from __future__ import annotations

import csv
import io
import json
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import engine_client
from cli_config import load_config
from csv_writers import write_coverage_grid_csv, write_footprint_csv, write_multibeam_cinr_csv
from server_common import _slim_grid

SIX_KEYS = {
    "digital_link": True,
    "mcs_selection": "auto",
    "modulation": "16QAM",
    "code_rate": 0.75,
    "shannon_attenuation_factor": 0.73,
    "overhead_percent": 17.0,
}

V1_FIXTURES = Path("tests/baselines/automatic_mcs_v1")

# These are the complete pre-Automatic-MCS layouts from UI main b69b104.  Keep
# them explicit: deriving an expected header from csv_writers would allow a
# future accidental insertion/reordering to make its own regression test pass.
_COVERAGE_LEGACY_PREFIX = [
    "timestamp",
    "sat_id",
    "grid_lat",
    "grid_lon",
    "sat_lat",
    "sat_lon",
    "sat_alt_km",
    "distance_km",
    "elevation_deg",
    "azimuth_deg",
    "off_axis_deg",
    "fspl_db",
    "pattern_db",
    "clutter_db",
    "clutter_class",
    "atm_total_db",
    "atm_rain_db",
    "atm_gas_db",
    "atm_cloud_db",
    "atm_scint_db",
    "additional_losses_db",
    "polarization_loss_db",
    "received_power_dbm",
    "cn0_db_hz",
    "cn_db",
    "g_over_t_db_per_k",
    "doppler_hz",
    "modulation",
    "eb_n0_db",
    "ber",
    "ber_coded",
    "symbol_rate_baud",
    "pfd_limit_band",
    "pfd_ref_bw_hz",
    "serving_sat_pfd_dbw_m2",
    "pfd_atm_dbw_m2",
    "pfd_ref_dbw_m2",
    "pfd_limit_dbw_m2",
    "pfd_margin_db",
    "polygon_id",
    "polygon_name",
    "effective_granularity_km",
]
_MULTIBEAM_LEGACY_PREFIX = [
    "timestamp",
    "grid_lat",
    "grid_lon",
    "sat_lat",
    "sat_lon",
    "sat_alt_km",
    "serving_beam",
    "serving_freq_group",
    "distance_km",
    "elevation_deg",
    "azimuth_deg",
    "off_axis_deg",
    "fspl_db",
    "pattern_db",
    "clutter_db",
    "clutter_class",
    "c_dbm",
    "i_dbm",
    "n_dbm",
    "cinr_db",
    "received_power_dbm",
    "cn0_db_hz",
    "cn_db",
    "g_over_t_db_per_k",
    "modulation",
    "eb_n0_db",
    "ber",
    "ber_coded",
    "symbol_rate_baud",
    "pfd_limit_band",
    "pfd_ref_bw_hz",
    "pfd_dbw_m2",
    "pfd_atm_dbw_m2",
    "pfd_ref_dbw_m2",
    "pfd_limit_dbw_m2",
    "pfd_margin_db",
    "serving_beam_pfd_dbw_m2",
    "per_beam_pfd_dbw_m2",
]


def _v2_rf(**extra):
    return {
        "rf_schema_version": 2,
        "clutter_mode": "disabled",
        "clutter_percentile": 50.0,
        "freq_hz": 12e9,
        "bandwidth_hz": 10e6,
        **SIX_KEYS,
        **extra,
    }


def test_browser_grid_uses_peak_rate_and_preserves_zero():
    rows = _slim_grid(
        [
            {"lat": 1, "lon": 2, "peak_data_rate_bps": 12.5, "data_rate_bps": 99, "mcs_index": 4},
            {"lat": 3, "lon": 4, "peak_data_rate_bps": 0.0},
            {"lat": 5, "lon": 6, "peak_data_rate_bps": None},
            {"lat": 7, "lon": 8},
        ]
    )

    assert rows[0]["peak_data_rate_bps"] == 12.5
    assert rows[1]["peak_data_rate_bps"] == 0.0
    assert rows[2]["peak_data_rate_bps"] is None
    assert "peak_data_rate_bps" not in rows[3]
    assert all("data_rate_bps" not in row and "mcs_index" not in row for row in rows)


def test_rf_payload_forwards_all_six_keys_without_legacy_data_rate():
    payload = engine_client._rf_to_payload(_v2_rf())
    assert {key: payload[key] for key in SIX_KEYS} == SIX_KEYS
    assert payload["rf_schema_version"] == 2
    assert "data_rate_bps" not in payload


def test_existing_bandwidth_error_is_not_duplicated_by_shared_rf_validation():
    from satellite_planner import _validate_cn_rf_inputs

    errors = _validate_cn_rf_inputs(_v2_rf(bandwidth_mhz=0))

    assert errors == ["Bandwidth must be greater than 0 MHz."]


def test_load_config_converts_v1_before_overrides(tmp_path: Path):
    path = tmp_path / "legacy.json"
    path.write_text(
        json.dumps(
            {
                "rf": {
                    "rf_schema_version": 1,
                    "clutter_mode": "disabled",
                    "clutter_percentile": 50.0,
                    "data_rate_bps": "1000000",
                    "modulation": "16QAM",
                    "code_rate": 0.75,
                }
            }
        ),
        encoding="utf-8",
    )

    config = load_config(path, ["rf.shannon_attenuation_factor=0.73"])
    rf = config["rf"]
    assert rf["rf_schema_version"] == 2
    assert rf["digital_link"] is True
    assert rf["mcs_selection"] == "fixed"
    assert rf["shannon_attenuation_factor"] == pytest.approx(0.73)
    assert "data_rate_bps" not in rf


@pytest.mark.parametrize(
    ("filename", "expected_link", "expected_modulation", "expected_rate"),
    [
        ("01_point_fixed_v1.json", True, "QPSK", 0.5),
        ("02_coverage_fixed_v1.json", True, "16QAM", 0.75),
        ("03_geo_multibeam_fixed_v1.json", True, "QPSK", 0.5),
        ("04_link_off_v1.json", False, "QPSK", 1.0),
    ],
)
def test_version_1_regression_fixtures_convert_without_mutation(
    filename, expected_link, expected_modulation, expected_rate
):
    from satellite_planner import _load_saved_rf_settings

    source = json.loads((V1_FIXTURES / filename).read_text(encoding="utf-8"))
    original = json.loads(json.dumps(source))
    restored, conversion = _load_saved_rf_settings(source["rf"], return_conversion=True)

    assert source == original
    assert conversion.converted is True
    assert conversion.digital_link is expected_link
    assert restored["rf_schema_version"] == 2
    assert restored["digital_link"] is expected_link
    assert restored["mcs_selection"] == "fixed"
    assert restored["modulation"] == expected_modulation
    assert restored["code_rate"] == expected_rate
    assert "data_rate_bps" not in restored


def test_unversioned_old_clutter_fixture_runs_clutter_then_rf_conversion():
    from satellite_planner import _load_saved_rf_settings

    source = json.loads((V1_FIXTURES / "05_unversioned_old_clutter.json").read_text(encoding="utf-8"))
    restored, conversion = _load_saved_rf_settings(source["rf"], upgrade_legacy=True, return_conversion=True)

    assert conversion.converted is True
    assert restored["rf_schema_version"] == 2
    assert restored["digital_link"] is True
    assert restored["clutter_mode"] == "disabled"
    assert "clutter_enable" not in restored


def test_project_zip_fixture_contains_unconverted_fixture_1():
    with zipfile.ZipFile(V1_FIXTURES / "06_point_project_v1.zip") as archive:
        assert archive.namelist() == ["config.json"]
        zipped = json.loads(archive.read("config.json"))
    fixture_1 = json.loads((V1_FIXTURES / "01_point_fixed_v1.json").read_text(encoding="utf-8"))
    assert zipped == fixture_1
    assert zipped["rf"]["rf_schema_version"] == 1


def test_old_replay_fixture_converts_settings_but_keeps_stored_grid_without_rate():
    from satellite_planner import _load_saved_rf_settings

    replay = json.loads((V1_FIXTURES / "07_live_coverage_replay_v1" / "replay.json").read_text(encoding="utf-8"))
    restored, conversion = _load_saved_rf_settings(replay["rf_settings"], return_conversion=True)
    point = replay["timesteps"][0]["grid"][0]

    assert conversion.converted is True
    assert restored["digital_link"] is True
    assert "data_rate_bps" not in restored
    assert "peak_data_rate_bps" not in point


def _coverage_point(**extra):
    return {
        "sat_id": "SAT-1",
        "grid_lat": 12.9,
        "grid_lon": 77.5,
        "sat_lat": 0.0,
        "sat_lon": 83.0,
        "sat_alt": 35786.0,
        "rx": -85.0,
        **extra,
    }


def test_coverage_csv_appends_only_mcs_result_suffix_after_all_optional_columns(tmp_path: Path):
    path = tmp_path / "coverage.csv"
    point = _coverage_point(
        polygon_id="p1",
        polygon_name="P1",
        effective_granularity_km=2.0,
        antenna_psi_deg=1.0,
        antenna_phi_deg=2.0,
        mcs_index=7,
        peak_data_rate_bps=8_600_000.0,
    )
    write_coverage_grid_csv([{"time_iso": "2026-01-01T00:00:00Z", "grid": [point]}], path)

    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    assert rows[0][-2:] == ["mcs_index", "peak_data_rate_bps"]
    assert rows[0][:-2] == _COVERAGE_LEGACY_PREFIX + ["antenna_psi_deg", "antenna_phi_deg"]
    assert rows[1][-2:] == ["7", "8600000.0"]


@pytest.mark.parametrize(
    ("mcs_index", "rate", "expected"),
    [
        (None, None, ["", ""]),  # Digital Link off / invalid SINR.
        (None, 0.0, ["", "0.0"]),  # Auto out-of-range SINR.
        (3, 2_000_000.0, ["3", "2000000.0"]),  # Fixed or Auto selected MCS.
    ],
)
def test_coverage_csv_keeps_every_legacy_column_in_place_for_result_states(tmp_path: Path, mcs_index, rate, expected):
    path = tmp_path / "coverage.csv"
    point = _coverage_point(mcs_index=mcs_index, peak_data_rate_bps=rate)
    write_coverage_grid_csv([{"time_iso": "2026-01-01T00:00:00Z", "grid": [point]}], path)

    with path.open(newline="", encoding="utf-8") as handle:
        header, row = list(csv.reader(handle))
    assert header[:-2] == _COVERAGE_LEGACY_PREFIX
    assert header[-2:] == ["mcs_index", "peak_data_rate_bps"]
    assert row[-2:] == expected


def test_live_coverage_and_polygon_layouts_keep_their_legacy_prefix(tmp_path: Path):
    """The no-doppler live layout and polygon fields must not shift old cells."""
    path = tmp_path / "live-coverage.csv"
    point = _coverage_point(
        polygon_id="poly-1",
        polygon_name="Polygon 1",
        effective_granularity_km=2.0,
        mcs_index=12,
        peak_data_rate_bps=5_000_000.0,
    )
    write_coverage_grid_csv([{"time_iso": "2026-01-01T00:00:00Z", "grid": [point]}], path, include_doppler=False)
    with path.open(newline="", encoding="utf-8") as handle:
        header = next(csv.reader(handle))
    expected = [column for column in _COVERAGE_LEGACY_PREFIX if column != "doppler_hz"]
    assert header[:-2] == expected
    assert header[-2:] == ["mcs_index", "peak_data_rate_bps"]


@pytest.mark.parametrize(
    ("mcs_index", "rate", "expected"),
    [
        (5, 4_000_000.0, ["5", "4000000.0"]),
        (None, 0.0, ["", "0.0"]),
        (None, None, ["", ""]),
    ],
)
def test_multibeam_csv_appends_result_suffix_and_cell_states(tmp_path: Path, mcs_index, rate, expected):
    path = tmp_path / "multibeam.csv"
    point = {
        "lat": 1.0,
        "lon": 2.0,
        "mcs_index": mcs_index,
        "peak_data_rate_bps": rate,
    }
    write_multibeam_cinr_csv(
        [point],
        "2026-01-01T00:00:00Z",
        {"lat": 0.0, "lon": 0.0, "alt_km": 35786.0},
        [],
        1,
        10.0,
        path,
    )
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    assert rows[0][-2:] == ["mcs_index", "peak_data_rate_bps"]
    assert rows[0][:-2] == _MULTIBEAM_LEGACY_PREFIX
    assert rows[1][-2:] == expected


def test_multibeam_csv_without_clutter_keeps_the_prior_non_clutter_layout(tmp_path: Path):
    path = tmp_path / "multibeam-no-clutter.csv"
    write_multibeam_cinr_csv(
        [{"lat": 1.0, "lon": 2.0, "mcs_index": 4, "peak_data_rate_bps": 3_000_000.0}],
        "2026-01-01T00:00:00Z",
        {"lat": 0.0, "lon": 0.0, "alt_km": 35786.0},
        [],
        1,
        10.0,
        path,
        include_clutter_column=False,
    )
    with path.open(newline="", encoding="utf-8") as handle:
        header = next(csv.reader(handle))
    expected = [column for column in _MULTIBEAM_LEGACY_PREFIX if column not in {"clutter_db", "clutter_class"}]
    assert header[:-2] == expected
    assert header[-2:] == ["mcs_index", "peak_data_rate_bps"]


def test_footprint_csv_header_is_unchanged(tmp_path: Path):
    path = tmp_path / "footprint.csv"
    footprint = {
        "sat_id": "s",
        "sat_name": "S",
        "sat_lat": 0.0,
        "sat_lon": 0.0,
        "sat_alt_km": 35786.0,
        "nadir_lat": 0.0,
        "nadir_lon": 0.0,
        "footprint_area_km2": 1.0,
        "nadir_rx_power_dbm": -100.0,
        "rx_power_threshold_dbm": -120.0,
        "has_footprint": True,
    }
    write_footprint_csv([footprint], "2026-01-01T00:00:00Z", path)
    with path.open(newline="", encoding="utf-8") as handle:
        header = next(csv.reader(handle))
    assert "mcs_index" not in header
    assert "peak_data_rate_bps" not in header


@pytest.mark.parametrize("async_call", [False, True])
def test_low_level_engine_client_preserves_typed_rf_validation_detail(monkeypatch, async_call):
    from engine_client import RadioValidationError

    response = MagicMock(status_code=422)
    response.ok = False
    response.json.return_value = {
        "error": "request_validation_failed",
        "errors": [
            {
                "code": "shannon_attenuation_factor_invalid",
                "field": "shannon_attenuation_factor",
                "message": "shannon_attenuation_factor must be in (0, 1]",
            }
        ],
    }
    response.raise_for_status.side_effect = AssertionError("typed response must be decoded first")
    session = MagicMock()
    session.post.return_value = response
    monkeypatch.setattr(engine_client, "_session", lambda _url: session)

    with pytest.raises(RadioValidationError, match="shannon_attenuation_factor"):
        if async_call:
            engine_client._post_async("http://engine", "/jobs/coverage", {})
        else:
            engine_client._post_sync("http://engine", "/jobs/point-analysis", {})


@pytest.mark.parametrize(
    "wrapper",
    ["footprint", "multibeam", "coverage", "point_bulk", "rf_log"],
)
def test_production_engine_wrappers_reraise_rf_config_error(monkeypatch, wrapper):
    from astra_shared.rf_schema import RfConfigError

    error = RfConfigError("overhead_percent must be in [0, 50)")
    monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(engine_client, "is_radio_available", lambda: True)
    monkeypatch.setattr(engine_client, "_post_sync", MagicMock(side_effect=error))
    monkeypatch.setattr(engine_client, "_post_async", MagicMock(side_effect=error))
    monkeypatch.setattr(engine_client, "_post_with_retry", MagicMock(side_effect=error))

    calls = {
        "footprint": lambda: engine_client.radio_footprint([], _v2_rf(), -120, "2026-01-01T00:00:00Z"),
        "multibeam": lambda: engine_client.radio_multibeam_cinr(0, 0, 35786, [], _v2_rf()),
        "coverage": lambda: engine_client.radio_coverage([], _v2_rf()),
        "point_bulk": lambda: engine_client.radio_point_analysis_bulk([], 0, 0, _v2_rf()),
        "rf_log": lambda: engine_client.radio_rf_log([], 0, 0, _v2_rf()),
    }

    with pytest.raises(RfConfigError, match="overhead_percent"):
        calls[wrapper]()


def _main_failure_wrappers():
    return {
        "footprint": lambda: engine_client.radio_footprint([], _v2_rf(), -120, "2026-01-01T00:00:00Z"),
        "multibeam": lambda: engine_client.radio_multibeam_cinr(0, 0, 35786, [], _v2_rf()),
        "point": lambda: engine_client.radio_point_analysis({"rf": _v2_rf()}),
        "antenna_pattern": lambda: engine_client.radio_antenna_pattern(_v2_rf()),
    }


def _patch_engine_calls(monkeypatch, error):
    monkeypatch.setattr(engine_client, "USE_ENGINE_HTTP", True)
    monkeypatch.setattr(engine_client, "is_radio_available", lambda: True)
    for name in ("_post_sync", "_post_async", "_post_with_retry"):
        monkeypatch.setattr(engine_client, name, MagicMock(side_effect=error))


@pytest.mark.parametrize("wrapper", ["footprint", "multibeam", "point", "antenna_pattern"])
def test_runtime_engine_failure_keeps_mains_record_and_fallback(monkeypatch, wrapper):
    """Review R13 (I-3): a runtime failure is recorded and not raised in these four.

    On main they record the failure for the health indicator and return their
    failure result, and callers (for example the multibeam fallback) rely on it.
    Automatic MCS only needs the typed request errors to reach the user.
    """
    failure = engine_client.RadioRuntimeError(
        {
            "error": "earth_fixed_runtime_failed",
            "errors": [{"code": "engine_job_failed", "field": None, "message": "Engine job j1 failed."}],
        }
    )
    _patch_engine_calls(monkeypatch, failure)
    recorded = []
    monkeypatch.setattr(
        engine_client,
        "record_engine_failure",
        lambda engine, operation, exc: recorded.append((engine, operation, exc)) or "server",
    )

    result = _main_failure_wrappers()[wrapper]()

    assert [(engine, exc) for engine, _operation, exc in recorded] == [("radio", failure)]
    if wrapper in ("footprint", "antenna_pattern"):
        assert result["error"] == "Radio engine request failed"
    else:
        assert result is None


_VALIDATION_ENVELOPE = {
    "error": "request_validation_failed",
    "errors": [{"code": "overhead_percent_invalid", "field": "overhead_percent", "message": "m"}],
}


@pytest.mark.parametrize("wrapper", ["footprint", "multibeam"])
def test_request_validation_error_still_reaches_the_caller(monkeypatch, wrapper):
    _patch_engine_calls(monkeypatch, engine_client.RadioValidationError(_VALIDATION_ENVELOPE))
    recorded = []
    monkeypatch.setattr(engine_client, "record_engine_failure", lambda *args: recorded.append(args) or "server")

    with pytest.raises(engine_client.RadioValidationError) as error:
        _main_failure_wrappers()[wrapper]()

    assert error.value.codes == ["overhead_percent_invalid"]
    assert recorded == []


@pytest.mark.parametrize("wrapper", ["point", "antenna_pattern"])
def test_point_and_antenna_pattern_wrappers_keep_mains_handling(monkeypatch, wrapper):
    """Plan §2.5: these two are not changed (no production caller / antenna-only
    payload).  Any failure, typed or not, is recorded and returns main's result,
    so the antenna-pattern page shows its error page instead of a bare 500."""
    _patch_engine_calls(monkeypatch, engine_client.RadioValidationError(_VALIDATION_ENVELOPE))
    recorded = []
    monkeypatch.setattr(engine_client, "record_engine_failure", lambda *args: recorded.append(args) or "server")

    result = _main_failure_wrappers()[wrapper]()

    assert len(recorded) == 1
    if wrapper == "antenna_pattern":
        assert result["error"] == "Radio engine request failed"
    else:
        assert result is None


def test_cli_rejects_invalid_active_alpha_before_run_batch(tmp_path: Path, monkeypatch):
    from click.testing import CliRunner

    from cli import satplan

    config = {
        "constellation": {
            "mode": "synthetic",
            "synthetic": {
                "num_planes": 1,
                "sats_per_plane": 1,
                "altitude_km": 550,
                "inclination_deg": 53,
                "epoch": "2026-01-01T00:00",
                "duration_h": 0.01,
                "step_s": 60,
            },
        },
        "rf": _v2_rf(shannon_attenuation_factor=1.5),
        "analysis": {
            "mode": "point",
            "point": {"lat": 0.0, "lon": 0.0, "min_el": 5.0},
        },
    }
    path = tmp_path / "invalid-alpha.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    run_batch = MagicMock()
    monkeypatch.setattr("cli_engine.run_batch", run_batch)

    result = CliRunner().invoke(satplan, ["run", str(path)])

    assert result.exit_code == 1
    assert "shannon_attenuation_factor" in result.output
    run_batch.assert_not_called()


def test_saved_v1_rf_converts_once_and_reports_metadata():
    from satellite_planner import _load_saved_rf_settings

    restored, conversion = _load_saved_rf_settings(
        {
            "rf_schema_version": 1,
            "clutter_mode": "disabled",
            "clutter_percentile": 50,
            "data_rate_bps": "1e6",
            "modulation": "16QAM",
            "code_rate": 0.75,
        },
        return_conversion=True,
    )

    assert conversion.converted is True
    assert restored["rf_schema_version"] == 2
    assert restored["digital_link"] is True
    assert restored["mcs_selection"] == "fixed"
    assert restored["shannon_attenuation_factor"] == 0.6
    assert restored["overhead_percent"] == 0
    assert "data_rate_bps" not in restored


def test_browser_save_rejects_stale_v1_without_mutating_payload():
    from astra_shared.rf_schema import RfConfigError

    from satellite_planner import _STALE_BROWSER_SAVE_ERROR, _complete_browser_saved_rf

    payload = {"rf": {"rf_schema_version": 1, "clutter_mode": "disabled"}}
    original = json.loads(json.dumps(payload))
    with pytest.raises(RfConfigError, match="older Astra version") as error:
        _complete_browser_saved_rf(payload)
    assert str(error.value) == _STALE_BROWSER_SAVE_ERROR
    assert payload == original


def test_version_1_live_run_is_not_resumed(monkeypatch):
    import satellite_planner as sp

    record = {
        "analysis_mode": "point",
        "cached_rf_params": {
            "rf_schema_version": 1,
            "clutter_mode": "disabled",
            "clutter_percentile": 50,
        },
    }
    monkeypatch.setattr(sp, "_retrieve_live_run", lambda _run_id: record)
    state = sp.UserState()

    with sp.APP.test_request_context("/view_poll?run_id=legacy-live"):
        run_id, restored = sp._restore_new_live_run_from_request(state, "point")

    assert run_id == "legacy-live"
    assert restored is None
    assert state.cached_rf_params == {}


def test_import_conversion_stores_all_six_keys_and_keeps_raw_hidden_values():
    from satellite_planner import _upgrade_imported_project_rf_settings

    payload = {
        "rf": {
            "rf_schema_version": 2,
            "clutter_mode": "disabled",
            "digital_link": False,
            "mcs_selection": "fixed",
            "modulation": "QPSK",
            "code_rate": 1,
            "shannon_attenuation_factor": "abc",
            "overhead_percent": 60,
        }
    }
    conversion = _upgrade_imported_project_rf_settings(payload)
    assert conversion.converted is False
    assert {key: payload["rf"][key] for key in SIX_KEYS} == {
        **SIX_KEYS,
        "digital_link": False,
        "mcs_selection": "fixed",
        "modulation": "QPSK",
        "code_rate": 1,
        "shannon_attenuation_factor": "abc",
        "overhead_percent": 60,
    }


@pytest.mark.parametrize(
    ("invalid_key", "invalid_value", "expected_code"),
    [
        ("shannon_attenuation_factor", "1.2", "shannon_attenuation_factor_invalid"),
        ("overhead_percent", "101", "overhead_percent_invalid"),
    ],
)
def test_import_allows_invalid_saved_rf_but_run_validation_rejects_it(invalid_key, invalid_value, expected_code):
    """Import preserves old RF values; the run parser reports the exact bad key."""
    import shutil

    from astra_shared.rf_schema import RfKeyError

    import satellite_planner as sp

    payload = json.loads((V1_FIXTURES / "01_point_fixed_v1.json").read_text(encoding="utf-8"))
    payload["name"] = f"AutomaticMcsInvalid{invalid_key.title()}Import"
    payload["rf"] = _v2_rf(mcs_selection="auto", **{invalid_key: invalid_value})
    project_dir = sp.get_project_dir(payload["name"], user_id="dev-local-user")
    if project_dir.exists():
        shutil.rmtree(project_dir)
    try:
        with sp.APP.test_client() as client:
            response = client.post(
                "/import_project?overwrite=1",
                data={"config_file": (io.BytesIO(json.dumps(payload).encode("utf-8")), "invalid-rf.json")},
                content_type="multipart/form-data",
            )
        assert response.status_code == 200, response.get_json()
        saved = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))
        assert saved["rf"][invalid_key] == invalid_value
        # Loading preserves legacy saved values. The run parser, which receives
        # these values from the restored project, is where the active Auto
        # setting is rejected and identifies the field.
        with pytest.raises(RfKeyError) as error:
            sp.parse_rf_params(saved["rf"])
        assert error.value.key == invalid_key
        assert error.value.codes == [expected_code]
    finally:
        if project_dir.exists():
            shutil.rmtree(project_dir)


def test_rf_key_error_response_identifies_the_invalid_field():
    from astra_shared.rf_schema import RfKeyError

    import satellite_planner as sp

    with sp.APP.test_request_context("/"):
        response, status = sp._handle_rf_config_error(
            RfKeyError(
                "Invalid Shannon attenuation factor",
                key="shannon_attenuation_factor",
                code="shannon_attenuation_factor_invalid",
            )
        )
    assert status == 422
    assert response.get_json() == {
        "error": "Invalid Shannon attenuation factor",
        "key": "shannon_attenuation_factor",
        "error_code": "shannon_attenuation_factor_invalid",
    }


def test_form_has_v2_fixed_auto_contract_and_read_only_table():
    template = Path("templates/form.html").read_text(encoding="utf-8")
    assert 'name="rf_schema_version" value="2"' in template
    assert 'name="mcs_selection"' in template
    assert 'name="shannon_attenuation_factor" value="0.6" step="any"' in template
    assert 'name="overhead_percent" value="0"' in template
    assert "Modulation and code rate are user inputs" in template
    assert "MCS and peak data rate chosen per point from SINR" in template
    assert "Data rate is an output." in template
    assert 'id="mcs-selection-table"' in template
    assert "MCS index" in template
    assert "Spectral efficiency" in template
    assert "SINR threshold (dB)" in template
    assert "data_rate_bps" not in template


def test_rendered_form_contains_all_28_mcs_rows():
    from satellite_planner import APP

    with APP.test_client() as client:
        response = client.get("/")
    assert response.status_code == 200
    assert response.data.count(b'data-qm="') == 28
    assert b"TS 38.214 V18.11.0 Table 5.1.3.1-2" in response.data


def test_multibeam_adapter_forwards_all_six_keys_in_rf_only(monkeypatch):
    import multibeam_cinr_client

    captured = {}

    def fake_http(**kwargs):
        captured.update(kwargs)
        return [], {}

    monkeypatch.setattr(multibeam_cinr_client, "_radio_multibeam_cinr_http", fake_http)
    multibeam_cinr_client.compute_multibeam_cinr_grid(
        0,
        0,
        35786,
        [{"target_lat": 1, "target_lon": 2}],
        digital_link=True,
        mcs_selection="auto",
        modulation="16QAM",
        code_rate=0.75,
        shannon_attenuation_factor=0.73,
        overhead_percent=17,
    )
    assert {key: captured["rf_params"][key] for key in SIX_KEYS} == SIX_KEYS
    assert "data_rate_bps" not in captured["rf_params"]
    assert not SIX_KEYS.keys() & (captured.keys() - {"rf_params"})


@pytest.mark.parametrize(
    ("selection", "alpha", "overhead"),
    [
        ("auto", 0.73, 17.0),
        ("fixed", 0.6, 0.0),
    ],
)
def test_project_save_load_resave_keeps_all_six_rf_keys(selection, alpha, overhead):
    """Exercise the actual save implementation and load route for both modes."""
    import shutil

    import satellite_planner as sp

    name = f"AutomaticMcsRoundTrip_{selection}"
    project_dir = sp.get_project_dir(name, user_id="dev-local-user")
    if project_dir.exists():
        shutil.rmtree(project_dir)

    rf = _v2_rf(
        mcs_selection=selection,
        shannon_attenuation_factor=alpha,
        overhead_percent=overhead,
    )
    payload = {
        "name": name,
        "constellation": {"mode": "synthetic", "synthetic": {}},
        "analysis": {"mode": "point", "point": {"lat": 12.97, "lon": 77.59, "min_el": 10}},
        "rf": rf,
    }
    try:
        # _do_save_project is the synchronous implementation used by the
        # /save_project background worker; it avoids a timing-only test.
        sp._do_save_project(json.loads(json.dumps(payload)), user_id="dev-local-user")
        with sp.APP.test_client() as client:
            loaded_response = client.get(f"/load_project/{name}")
        assert loaded_response.status_code == 200, loaded_response.get_json()
        loaded = loaded_response.get_json()
        loaded_rf = loaded["rf"]
        assert loaded_rf["rf_schema_version"] == 2
        assert {key: loaded_rf[key] for key in SIX_KEYS} == {key: rf[key] for key in SIX_KEYS}
        assert "data_rate_bps" not in loaded_rf

        # Re-save the route's returned configuration and prove it is stable.
        sp._do_save_project(loaded, user_id="dev-local-user")
        saved_again = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))
        assert {key: saved_again["rf"][key] for key in SIX_KEYS} == {key: rf[key] for key in SIX_KEYS}
        assert saved_again["rf"]["rf_schema_version"] == 2
        assert "data_rate_bps" not in saved_again["rf"]
    finally:
        if project_dir.exists():
            shutil.rmtree(project_dir)


def test_overwrite_with_invalid_cached_replay_rf_keeps_project_save_ready():
    """A malformed transient replay cache must not leave an overwrite FAILED."""
    import shutil

    import satellite_planner as sp

    name = "AutomaticMcsInvalidReplayOverwrite"
    project_dir = sp.get_project_dir(name, user_id="dev-local-user")
    if project_dir.exists():
        shutil.rmtree(project_dir)

    state = sp.get_user_state("dev-local-user")
    original_timesteps = state.precomputed_timesteps
    original_cached_rf = state.cached_rf_params
    try:
        sp._do_save_project(
            {
                "name": name,
                "constellation": {"mode": "synthetic", "synthetic": {}},
                "analysis": {"mode": "point", "point": {}},
                "rf": _v2_rf(),
            },
            user_id="dev-local-user",
        )
        state.precomputed_timesteps = [{"timestamp": "2026-01-01T00:00:00Z", "grid": []}]
        state.cached_rf_params = {}
        sp._do_save_project(
            {
                "name": name,
                "overwrite": True,
                "constellation": {"mode": "live"},
                "analysis": {"mode": "coverage", "coverage": {}},
                "rf": _v2_rf(),
            },
            user_id="dev-local-user",
        )
        saved = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))
        assert saved["status"] == "READY"
        assert saved["has_replay"] is False
        assert any("Skipping replay data" in message for message in state.save_progress["messages"])
    finally:
        state.precomputed_timesteps = original_timesteps
        state.cached_rf_params = original_cached_rf
        if project_dir.exists():
            shutil.rmtree(project_dir)


def test_zip_import_converts_v1_and_load_route_returns_notice_and_fixed_values():
    """The user-visible ZIP import path must persist Version 2, then load it."""
    import shutil

    import satellite_planner as sp

    payload = json.loads((V1_FIXTURES / "01_point_fixed_v1.json").read_text(encoding="utf-8"))
    name = payload["name"]
    project_dir = sp.get_project_dir(name, user_id="dev-local-user")
    if project_dir.exists():
        shutil.rmtree(project_dir)
    try:
        with sp.APP.test_client() as client:
            response = client.post(
                "/import_project?overwrite=1",
                data={
                    "config_file": (io.BytesIO((V1_FIXTURES / "06_point_project_v1.zip").read_bytes()), "legacy.zip")
                },
                content_type="multipart/form-data",
            )
            assert response.status_code == 200, response.get_json()
            assert response.get_json()["rf_conversion_notice"]
            loaded_response = client.get(f"/load_project/{name}")

        assert loaded_response.status_code == 200, loaded_response.get_json()
        loaded = loaded_response.get_json()
        # The import response carries the one-time conversion notice.  The
        # stored project is already Version 2, so a later normal load has no
        # second conversion to announce.
        assert "rf_conversion_notice" not in loaded
        assert loaded["rf"]["rf_schema_version"] == 2
        assert loaded["rf"]["mcs_selection"] == "fixed"
        assert loaded["rf"]["modulation"] == "QPSK"
        assert loaded["rf"]["code_rate"] == 0.5
        assert "data_rate_bps" not in loaded["rf"]
        stored = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))
        assert stored["rf"]["rf_schema_version"] == 2
        assert "data_rate_bps" not in stored["rf"]
    finally:
        if project_dir.exists():
            shutil.rmtree(project_dir)


def test_live_replay_route_converts_v1_settings_and_keeps_stored_peak_rate():
    """Loading an old live replay keeps its saved per-point display value."""
    import shutil

    import satellite_planner as sp

    name = "AutomaticMcsLiveReplay"
    project_dir = sp.get_project_dir(name, user_id="dev-local-user")
    if project_dir.exists():
        shutil.rmtree(project_dir)
    project_dir.mkdir(parents=True)
    replay = json.loads((V1_FIXTURES / "07_live_coverage_replay_v1" / "replay.json").read_text(encoding="utf-8"))
    replay["timesteps"][0]["grid"][0]["peak_data_rate_bps"] = 8_600_000.0
    (project_dir / "replay.json").write_text(json.dumps(replay), encoding="utf-8")
    try:
        with sp.APP.test_client() as client:
            response = client.post(f"/load_replay/{name}")
        assert response.status_code == 200, response.get_json()
        state = sp.get_user_state("dev-local-user")
        assert state.cached_rf_params["rf_schema_version"] == 2
        assert state.cached_rf_params["mcs_selection"] == "fixed"
        assert "data_rate_bps" not in state.cached_rf_params
        assert state.precomputed_timesteps[0]["grid"][0]["peak_data_rate_bps"] == 8_600_000.0
    finally:
        if project_dir.exists():
            shutil.rmtree(project_dir)


@pytest.mark.parametrize(("lexeme", "stored"), [("1e309", "Infinity"), ("-1e309", "-Infinity")])
def test_overflowing_imported_alpha_and_overhead_load_as_strict_json_and_stay_invalid(lexeme, stored):
    """Review R11-U2: JSON has no Infinity; the project must still load and be correctable."""
    import shutil

    from astra_shared.rf_schema import RfKeyError

    import satellite_planner as sp

    payload = json.loads((V1_FIXTURES / "01_point_fixed_v1.json").read_text(encoding="utf-8"))
    payload["name"] = "AutomaticMcsOverflowImport"
    payload["rf"] = _v2_rf(mcs_selection="auto", shannon_attenuation_factor=0.6, overhead_percent=0)
    text = json.dumps(payload)
    text = text.replace('"shannon_attenuation_factor": 0.6', f'"shannon_attenuation_factor": {lexeme}')
    text = text.replace('"overhead_percent": 0', f'"overhead_percent": {lexeme}')
    assert lexeme in text
    project_dir = sp.get_project_dir(payload["name"], user_id="dev-local-user")
    if project_dir.exists():
        shutil.rmtree(project_dir)
    try:
        with sp.APP.test_client() as client:
            response = client.post(
                "/import_project?overwrite=1",
                data={"config_file": (io.BytesIO(text.encode("utf-8")), "overflow-rf.json")},
                content_type="multipart/form-data",
            )
            assert response.status_code == 200, response.get_json()
            saved_text = (project_dir / "config.json").read_text(encoding="utf-8")
            assert "Infinity\n" not in saved_text and ": Infinity" not in saved_text
            loaded = client.get(f"/load_project/{payload['name']}")
        assert loaded.status_code == 200
        body = json.loads(loaded.get_data(as_text=True), parse_constant=lambda token: pytest.fail(token))
        assert body["rf"]["shannon_attenuation_factor"] == stored
        assert body["rf"]["overhead_percent"] == stored
        with pytest.raises(RfKeyError) as error:
            sp.parse_rf_params(body["rf"])
        assert error.value.key in ("shannon_attenuation_factor", "overhead_percent")
    finally:
        if project_dir.exists():
            shutil.rmtree(project_dir)
