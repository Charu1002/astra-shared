"""P09a (A0 plan §6.5, §7.7 item 7, §10.3): the one elevation mask on the UI producers.

Ordinary Point and Coverage take one effective mask from the active Analysis field
(omitted, null or blank -> 10 deg; a finite 0-90 value as given, explicit 0 kept;
anything else refused naming the field, before any RF request). Old RF aliases are
ignored there. Footprint and multibeam Coverage keep their RF aliases, and the
generic CLI parser's omission default is 10 deg in every mode.

Named P09a cases already covered elsewhere (they run in the same hard UI CI):
- invalid active field with the named message and zero dispatch, web Point/Coverage
  (nadir, Earth-fixed) and GEO multibeam: test_analysis_min_elevation_validation.py;
  CLI: test_cli.py::test_validate_config_rejects_invalid_active_analysis_minimum_elevation;
- valid active with invalid inactive, CLI: test_cli.py::
  test_validate_config_ignores_invalid_inactive_analysis_minimum_elevation;
- CLI Point/Coverage runner omission/blank/null and both aliases together:
  test_cli.py::TestCliBatchRun; CLI polygon Coverage: test_cli_polygon.py;
- both 5 deg GEO Footprint CINR overlay callers (HTTP and local fallback):
  test_geo_multibeam_ui.py.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

import cli_engine
import satellite_planner as sp
from cli_config import extract_rf_params, rf_with_analysis_min_elevation, validate_config
from engine_client import GridResult, _rf_to_payload
from tests.test_a0_position_producers import _extract_config
from tests.test_access_report_run_window_live import _synthetic_params, engines  # noqa: F401
from tests.test_cli import _make_config, _mock_constellation_build_http, _mock_constellation_positions_http
from tests.test_coverage_merge_sources import (
    REGIONS,
    SATS,
    _ef_synthetic_params,
    _patch_polygon_geometry,
    fake_engine_result,
)
from tests.test_save_project_run_binding import (
    EPOCH_A,
    _edited_form,
    _inputs,
    _json,
    _live_point_params,
    _payload,
    _project,
    _reserve,
    _run_folder,
    _run_state,
    _save,
    _settings,
)
from tests.test_save_project_run_binding import env as save_env  # noqa: F401

ALIASES = ("min_elevation_deg", "min_el_deg")
# On the web, min_el_deg is the Analysis field's own request name; the old RF field is
# min_elevation_deg only.
WEB_ALIAS = "min_elevation_deg"
# (Analysis input, effective mask). "omitted" removes the field.
ACTIVE_VALUES = [("omitted", 10.0), (None, 10.0), ("", 10.0), (0, 0.0), ("0", 0.0), ("25", 25.0)]
TWO_TICK_FIXTURE = Path(__file__).parent / "fixtures" / "a0_cli_two_tick"


@pytest.mark.parametrize("filename", ["config.json", "states.json", "expected.json"])
def test_two_tick_fixture_matches_recorded_sha256(filename):
    provenance = json.loads((TWO_TICK_FIXTURE / "provenance.json").read_bytes())
    data = (TWO_TICK_FIXTURE / filename).read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(data).hexdigest() == provenance["sha256"][filename]


def _set_active(section: dict, value) -> None:
    if value == "omitted":
        section.pop("min_el", None)
    else:
        section["min_el"] = value


# --- CLI: the resolver and the generic parser ----------------------------------


@pytest.mark.parametrize("mode", ["point", "coverage"])
@pytest.mark.parametrize(("value", "want"), ACTIVE_VALUES)
def test_cli_point_and_coverage_use_the_active_analysis_mask(mode, value, want):
    config = _make_config(mode)
    _set_active(config["analysis"][mode], value)

    rf, ignored = rf_with_analysis_min_elevation(config)
    parsed = extract_rf_params(config, prepared_rf=rf)

    assert ignored == []
    assert parsed["min_el_deg"] == parsed["min_elevation_deg"] == want
    payload = _rf_to_payload(parsed)
    assert payload["min_elevation_deg"] == payload["min_el_deg"] == want


@pytest.mark.parametrize("mode", ["point", "coverage"])
@pytest.mark.parametrize("alias", ALIASES)
@pytest.mark.parametrize("stale", [20.0, "20", "nan", float("inf"), "abc"])
def test_cli_each_old_alias_is_ignored_on_its_own(mode, alias, stale):
    # The Radio P09 witness: Analysis 10 with a stale RF 20 runs at 10.
    config = _make_config(mode)
    config["analysis"][mode]["min_el"] = 10
    config["rf"][alias] = stale
    config["rf"]["min_elevation_user_set"] = True  # the obsolete flag changes nothing
    notices: list[str] = []

    assert not any("min_el" in error for error in validate_config(config))
    parsed = cli_engine._extract_cli_rf_params(config, mode, notices.append)

    assert parsed["min_el_deg"] == parsed["min_elevation_deg"] == 10.0
    assert notices == [f"Ignoring rf.{alias}; using analysis.{mode}.min_el."]
    assert config["rf"][alias] is stale or config["rf"][alias] == stale  # the caller's config is not changed


def _footprint_config() -> dict:
    config = _make_config("footprint")
    config["analysis"]["footprint"] = {"rx_power_threshold_dbm": -130.0}
    return config


def _multibeam_config() -> dict:
    config = _make_config("coverage")
    config["analysis"]["coverage"]["multibeam_enabled"] = True
    return config


MODES = {
    "point": lambda: _make_config("point"),
    "coverage": lambda: _make_config("coverage"),
    "multibeam_coverage": _multibeam_config,
    "footprint": _footprint_config,
}


@pytest.mark.parametrize("mode", list(MODES))
@pytest.mark.parametrize("prepared", [False, True], ids=["normal", "prepared"])
def test_cli_generic_parser_omission_is_10_in_every_mode(mode, prepared):
    config = MODES[mode]()
    section = config["analysis"].get(config["analysis"]["mode"])
    if isinstance(section, dict):
        section.pop("min_el", None)
    for alias in ALIASES:
        config["rf"].pop(alias, None)

    rf = rf_with_analysis_min_elevation(config)[0] if prepared else None
    parsed = extract_rf_params(config, prepared_rf=rf)

    assert parsed["min_el_deg"] == parsed["min_elevation_deg"] == 10.0


@pytest.mark.parametrize("mode", list(MODES))
@pytest.mark.parametrize("prepared", [False, True], ids=["normal", "prepared"])
def test_cli_generic_parser_keeps_an_explicit_zero(mode, prepared):
    config = MODES[mode]()
    if mode in ("point", "coverage"):
        config["analysis"][mode]["min_el"] = 0
    else:
        config["rf"]["min_el_deg"] = 0

    rf = rf_with_analysis_min_elevation(config)[0] if prepared else None
    parsed = extract_rf_params(config, prepared_rf=rf)

    assert parsed["min_el_deg"] == parsed["min_elevation_deg"] == 0.0


@pytest.mark.parametrize("mode", ["multibeam_coverage", "footprint"])
@pytest.mark.parametrize("alias", ALIASES)
def test_cli_footprint_and_multibeam_parse_a_finite_saved_alias(mode, alias):
    config = MODES[mode]()
    config["rf"][alias] = "20"

    assert not any(f"rf.{alias}" in error for error in validate_config(config))
    assert extract_rf_params(config)["min_el_deg"] == 20.0


@pytest.mark.parametrize("mode", ["footprint", "multibeam_coverage"])
@pytest.mark.parametrize("alias", ALIASES)
@pytest.mark.parametrize("stale", ["nan", "inf", "-inf"])
def test_cli_footprint_and_geo_multibeam_refuse_a_non_finite_alias_with_zero_dispatch(tmp_path, mode, alias, stale):
    from click.testing import CliRunner

    from cli import EXIT_CONFIG_ERROR, satplan

    config = MODES[mode]()
    config["rf"][alias] = stale
    path = tmp_path / "fp.json"
    path.write_text(json.dumps(config), encoding="utf-8")

    assert f"rf.{alias}: Minimum elevation angle must be a finite number from 0 to 90 degrees." in validate_config(
        config
    )
    with (
        patch("cli_engine._constellation_build_http", side_effect=AssertionError("no dispatch")),
        patch("cli_engine._constellation_positions_http", side_effect=AssertionError("no dispatch")),
        patch("cli_engine._radio_footprint_http", side_effect=AssertionError("no dispatch")),
        patch("cli_engine._radio_coverage_http", side_effect=AssertionError("no dispatch")),
        patch("multibeam_cinr_client._radio_multibeam_cinr_http", side_effect=AssertionError("no dispatch")),
    ):
        result = CliRunner().invoke(satplan, ["run", str(path), "--output-dir", str(tmp_path / "out")])

    assert result.exit_code == EXIT_CONFIG_ERROR, result.output
    assert f"rf.{alias}" in result.output + (result.stderr or "")


# --- CLI: preflight and execution resolve the same mask (cli.py run) -----------


@pytest.mark.parametrize(
    ("mode", "value", "want"),
    [("point", "", 10.0), ("point", 0, 0.0), ("coverage", None, 10.0), ("coverage", "25", 25.0)],
)
def test_cli_run_preflight_and_execution_use_one_mask(tmp_path, mode, value, want):
    from click.testing import CliRunner

    from cli import satplan

    config = _make_config(mode)
    config["analysis"][mode]["min_el"] = value
    config["rf"]["min_el_deg"] = 20.0  # stale alias: must reach neither parse
    path = tmp_path / "run.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    parsed: list[float] = []
    sent: list[float] = []
    real_extract = extract_rf_params

    def spy(config_arg, **kwargs):
        result = real_extract(config_arg, **kwargs)
        parsed.append(result["min_el_deg"])
        return result

    def capture_point(_satellites, _lat, _lon, rf_params):
        sent.append(_rf_to_payload(rf_params)["min_elevation_deg"])
        return {"columns": [], "rows": []}

    def capture_coverage(*, rf_params, **_kwargs):
        sent.append(_rf_to_payload(rf_params)["min_elevation_deg"])
        return [], {}

    with (
        patch("cli_config.extract_rf_params", side_effect=spy),
        patch("cli_engine.extract_rf_params", side_effect=spy),
        patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
        patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
        patch("cli_engine._radio_rf_log_http", side_effect=capture_point),
        patch("cli_engine._radio_coverage_http", side_effect=capture_coverage),
    ):
        result = CliRunner().invoke(satplan, ["run", str(path), "--output-dir", str(tmp_path / "out")])

    assert result.exit_code == 0, result.output + (result.stderr or "")
    assert len(parsed) >= 2  # the preflight parse in cli.py and the runner's parse
    assert set(parsed) == {want}
    assert sent and set(sent) == {want}


@pytest.mark.parametrize("mode", ["point", "coverage"])
def test_cli_run_refuses_invalid_analysis_mask_without_dispatch(tmp_path, mode):
    from click.testing import CliRunner

    from cli import EXIT_CONFIG_ERROR, satplan

    config = _make_config(mode)
    config["analysis"][mode]["min_el"] = 91
    path = tmp_path / "run.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    with patch("cli_engine.setup_constellation", side_effect=AssertionError("no dispatch")) as dispatch:
        result = CliRunner().invoke(satplan, ["run", str(path), "--output-dir", str(tmp_path / "out")])

    assert result.exit_code == EXIT_CONFIG_ERROR, result.output
    assert f"analysis.{mode}.min_el" in result.output
    dispatch.assert_not_called()


# --- Web Point (/view) ----------------------------------------------------------

EARTH_FIXED = {
    "pointing_mode": "earth_fixed",
    "assignment_rule": "highest_elevation",
    "max_steer_deg": "60",
    "targets_json": '[{"target_id": "t1", "label": "T1", "target_lat": 12.0, "target_lon": 78.0}]',
}


def _record_point_requests(monkeypatch):
    sent = []
    real = sp._radio_rf_log_http

    def rf_log(sat_data, lat, lon, rf, **kwargs):
        payload = _rf_to_payload(rf)
        sent.append((payload["min_elevation_deg"], payload["min_el_deg"]))
        return real(sat_data, lat, lon, rf, **kwargs)

    monkeypatch.setattr(sp, "_radio_rf_log_http", rf_log)
    return sent


@pytest.mark.parametrize("pointing", [{}, EARTH_FIXED], ids=["nadir", "earth_fixed"])
@pytest.mark.parametrize(("value", "want"), [("omitted", 10.0), ("", 10.0), ("0", 0.0), ("25", 25.0)])
def test_web_point_sends_the_active_analysis_mask(engines, monkeypatch, pointing, value, want):  # noqa: F811
    sent = _record_point_requests(monkeypatch)
    params = {**_synthetic_params(**pointing), "prepare": "1"}
    if value == "omitted":
        params.pop("min_el_deg")
    else:
        params["min_el_deg"] = value

    with sp.APP.test_client() as client, patch.object(sp, "write_run_window", wraps=sp.write_run_window) as write_window:
        body = client.get("/view", query_string=params).get_json()
        assert body.get("ready") is True, body
        ready_params = {key: arg for key, arg in params.items() if key != "prepare"}
        ready = client.get("/view", query_string={**ready_params, "ready": "1", "run_id": body["run_id"]})
        assert ready.status_code == 200

    windows = [call.args[1] for call in write_window.call_args_list if call.args[1] is not None]
    assert windows
    assert {window["config"]["analysis"]["point"]["min_el"] for window in windows} == {want}
    assert _extract_config(ready.get_data(as_text=True))["minElDeg"] == want
    assert sent and set(sent) == {(want, want)}


@pytest.mark.parametrize("pointing", [{}, EARTH_FIXED], ids=["nadir", "earth_fixed"])
@pytest.mark.parametrize("stale", ["20", "nan"])
def test_web_point_ignores_the_old_rf_alias(engines, monkeypatch, pointing, stale):  # noqa: F811
    sent = _record_point_requests(monkeypatch)
    params = {**_synthetic_params(min_el_deg="10", **pointing), WEB_ALIAS: stale, "min_elevation_user_set": "true"}

    with sp.APP.test_client() as client:
        body = client.get("/view", query_string={**params, "prepare": "1"}).get_json()

    assert body.get("ready") is True, body
    assert sent and set(sent) == {(10.0, 10.0)}


# --- Web Coverage (/globe): rectangular and polygon, nadir and Earth-fixed --------

USER = "a0-p09a-coverage"


@pytest.fixture
def coverage_route(monkeypatch):
    """Synthetic /globe runs with the real build_coverage_grid; only the Radio HTTP call
    is replaced, and it records the mask each request carries."""
    folder = Path(tempfile.mkdtemp(prefix="astra-p09a-"))
    sent: list[tuple] = []

    def radio(
        *,
        satellites,
        rf_params,
        center_lat,
        center_lon,
        bbox=None,
        min_el_deg=None,
        coverage_time=None,
        coverage_result_id=None,
        return_envelope=False,
        **_kwargs,
    ):
        payload = _rf_to_payload(rf_params)
        sent.append((min_el_deg, payload["min_elevation_deg"], payload["min_el_deg"]))
        box = bbox or (center_lon - 0.5, center_lat - 0.5, center_lon + 0.5, center_lat + 0.5)
        result = fake_engine_result(box, satellites, coverage_time or "2026-01-01T00:00:00Z", coverage_result_id)
        if return_envelope:
            return result
        return GridResult(result["points"], result["bounds"])

    monkeypatch.setattr(sp, "PROJECTS_DIR", folder / "projects")
    monkeypatch.setattr(sp, "resolve_output_dir", lambda *a, **k: folder)
    monkeypatch.setattr(sp, "write_coverage_grid_csv", lambda *a, **k: None)
    monkeypatch.setattr(sp, "_radio_coverage_http", radio)
    monkeypatch.setattr(
        sp, "_build_polygon_regions", lambda us, user_id, emit_progress=True: (copy.deepcopy(REGIONS), None)
    )
    monkeypatch.setattr(
        sp, "_polygon_regions_union_bbox", lambda regions: ((76.0, 12.0, 85.0, 13.0), 12.5, 80.5, 900.0)
    )
    monkeypatch.setattr(
        sp, "_propagate_satellite_positions_batch", lambda sim_times, **k: [copy.deepcopy(SATS) for _ in sim_times]
    )
    monkeypatch.setattr(sp, "propagate_satellite_positions", lambda *a, **k: copy.deepcopy(SATS))
    _patch_polygon_geometry(monkeypatch)
    sp._USER_STATES.pop(USER, None)
    with sp.APP.test_client() as client:
        with client.session_transaction() as sess:
            sess["user"] = {"sub": USER}
        yield client, sent
    sp._USER_STATES.pop(USER, None)
    shutil.rmtree(folder, ignore_errors=True)


def _coverage_params(area: str, pointing: str, **extra) -> dict:
    params = _ef_synthetic_params(area_of_interest_mode=area, **extra)
    params.pop("min_elevation_deg")  # the form sends no RF mask (Issue #131)
    if pointing == "nadir":
        for key in ("pointing_mode", "targets_json", "assignment_rule", "max_steer_deg"):
            params.pop(key)
    return params


def _run_coverage(client, params):
    loading = client.get("/globe_loading", query_string=params).get_data(as_text=True)
    run_id = re.search(r"runId: '([^']+)'", loading).group(1)
    return client.get("/globe", query_string={**params, "prepare": "1", "run_id": run_id})


@pytest.mark.parametrize("area", ["rectangle", "polygon"])
@pytest.mark.parametrize("pointing", ["nadir", "earth_fixed"])
@pytest.mark.parametrize(("value", "want"), [("omitted", 10.0), ("", 10.0), ("0", 0.0), ("25", 25.0)])
def test_web_coverage_sends_the_active_analysis_mask(coverage_route, area, pointing, value, want):
    client, sent = coverage_route
    params = _coverage_params(area, pointing)
    if value == "omitted":
        params.pop("min_el_deg")
    else:
        params["min_el_deg"] = value

    response = _run_coverage(client, params)

    assert response.status_code == 200 and response.get_json().get("ready") is True, response.get_json()
    # The observer gate (top-level) and the RF block (target gate, both aliases) agree.
    assert sent and set(sent) == {(want, want, want)}


@pytest.mark.parametrize("area", ["rectangle", "polygon"])
@pytest.mark.parametrize("pointing", ["nadir", "earth_fixed"])
@pytest.mark.parametrize("stale", ["20", "nan"])
def test_web_coverage_ignores_the_old_rf_alias(coverage_route, area, pointing, stale):
    client, sent = coverage_route
    params = {**_coverage_params(area, pointing, min_el_deg="10"), WEB_ALIAS: stale, "min_elevation_user_set": "true"}

    response = _run_coverage(client, params)

    assert response.status_code == 200 and response.get_json().get("ready") is True, response.get_json()
    assert sent and set(sent) == {(10.0, 10.0, 10.0)}


@pytest.mark.parametrize("area", ["rectangle", "polygon"])
@pytest.mark.parametrize("value", ["95", "nan", "abc"])
def test_web_coverage_refuses_an_invalid_active_mask_with_zero_dispatch(coverage_route, area, value):
    client, sent = coverage_route

    response = _run_coverage(client, _coverage_params(area, "earth_fixed", min_el_deg=value))

    assert response.status_code == 400
    assert response.get_json()["error"].startswith("analysis.coverage.min_el must be a finite number")
    assert sent == []


def test_web_import_ignores_an_invalid_inactive_mask():
    config = _make_config("point")
    config["analysis"]["point"]["min_el"] = 25
    config["analysis"]["coverage"] = {"min_el": "abc"}

    errors = sp._import_validation_errors(config)

    assert not any("min_el" in error for error in errors), errors


# --- 153-F: Save by the original run ID (§7.7 item 7) ---------------------------
# The run used a blank Analysis mask (effective 10 deg); the form was then edited to
# 25 deg. With the page's run-start settings retained (snapshot-assisted Save) the
# project keeps the run's mask. Without them (153-F) the edited form's 25 is saved:
# UI #178, held to 15 December, is the fix. A0 records that failure and does not gate
# on it; the snapshot-assisted control is a hard gate.


def _saved_mask(config: dict, mode: str):
    section = config["analysis"][mode]
    preset = (section.get("coverage_preset_values") or {}).get(section.get("preset_type") or "city", {})
    return section.get("min_el"), preset.get("minElevationDeg")


def _form_at(mode: str, min_el) -> dict:
    form = _edited_form()
    form["analysis"] = {"mode": mode, mode: {"lat": -1.0, "lon": -1.0, "min_el": min_el}}
    if mode == "coverage":
        form["analysis"]["coverage"].update(
            {
                "preset_type": "city",
                "coverage_preset_values": {"city": {"gridGranularityKm": "2", "minElevationDeg": str(min_el)}},
            }
        )
    return form


def _run_params(mode: str, min_el: str) -> dict:
    params = _live_point_params(min_el_deg=min_el, analysis_mode=mode)
    if mode == "coverage":
        params.update(
            {"cov_lat": "28.6", "cov_lon": "77.2", "cov_side": "100", "grid_granularity": "2", "preset_type": "city"}
        )
    return params


def _save_run(save_env, mode: str, run_min_el: str, *, retained: bool):  # noqa: F811
    client, tmp_path = save_env
    _run_folder(tmp_path, "runA", "A")
    settings = _settings(mode, analysis={"mode": mode, mode: dict(_form_at(mode, run_min_el)["analysis"][mode])})
    _reserve(
        "runA",
        mode,
        _run_state("A", EPOCH_A, 3.0, 41.5),
        settings=settings,
        inputs=_inputs("runA", mode, **_run_params(mode, run_min_el)),
    )
    if not retained:
        sp._RUN_SETTINGS_BY_TOKEN.clear()
        sp._RUN_TOKEN_BY_RUN.clear()
    name = f"p09a-{mode}-{run_min_el or 'blank'}-{retained}"
    response, _ = _save(client, _payload(name, mode, run_id="runA", **_form_at(mode, 25)))
    assert response.status_code == 200, response.get_json()
    return _json(_project(tmp_path, name) / "config.json")


def _effective(value) -> float:
    from cli_config import analysis_min_elevation

    return analysis_min_elevation(value, "saved")


@pytest.mark.parametrize("mode", ["point", "coverage"])
@pytest.mark.parametrize(("run_min_el", "want"), [("", 10.0), ("0", 0.0)])
def test_snapshot_assisted_save_keeps_the_runs_mask(save_env, mode, run_min_el, want):  # noqa: F811
    config = _save_run(save_env, mode, run_min_el, retained=True)

    min_el, preset = _saved_mask(config, mode)
    assert _effective(min_el) == want
    if mode == "coverage":  # the active preset's stored mask, which a reload restores
        assert _effective(preset) == want


@pytest.mark.parametrize("mode", ["point", "coverage"])
def test_save_by_run_id_without_retained_settings_keeps_an_explicit_zero(save_env, mode):  # noqa: F811
    config = _save_run(save_env, mode, "0", retained=False)

    assert _effective(_saved_mask(config, mode)[0]) == 0.0


@pytest.mark.xfail(reason="153-F: UI #178 (held to 15 Dec) saves the edited form's mask", strict=False)
@pytest.mark.parametrize("mode", ["point", "coverage"])
def test_153f_save_by_run_id_without_retained_settings_keeps_a_blank_runs_10(save_env, mode):  # noqa: F811
    config = _save_run(save_env, mode, "", retained=False)

    min_el, preset = _saved_mask(config, mode)
    assert _effective(min_el) == 10.0
    if mode == "coverage":
        assert _effective(preset) == 10.0


@pytest.mark.xfail(reason="153-F: UI #178 (held to 15 Dec) keeps the edited form's preset mask", strict=False)
def test_153f_coverage_save_by_run_id_keeps_the_runs_mask_in_the_active_preset(save_env):  # noqa: F811
    # The run's explicit 15 deg reaches analysis.coverage.min_el, but the active preset
    # keeps the edited 25, and project-manager.js restores the preset into the visible
    # field after setting it from min_el, so the reloaded form shows 25.
    config = _save_run(save_env, "coverage", "15", retained=False)

    assert _saved_mask(config, "coverage") == (15.0, "15")


# --- G09 (plan 10.3): a non-finite value in the unused, checked spacing_wl --------
# With Gaussian selected spacing_wl is not used, but Shared #93 still checks it: the run
# is refused with the field's own error and nothing is dispatched. A finite value is the control.


@pytest.mark.parametrize("value", ["NaN", "1e309"])
def test_web_point_refuses_a_non_finite_unused_spacing_wl_with_zero_dispatch(engines, monkeypatch, value):  # noqa: F811
    sent = _record_point_requests(monkeypatch)
    params = {**_synthetic_params(), "prepare": "1", "antenna_model": "gaussian", "spacing_wl": value}

    with sp.APP.test_client() as client:
        response = client.get("/view", query_string=params)

    assert response.status_code == 422, response.get_data(as_text=True)[:300]
    (error,) = response.get_json()["errors"]
    assert (error["code"], error["field"]) == ("spacing_wl_invalid", "spacing_wl")
    assert sent == []


@pytest.mark.parametrize("value", ["NaN", "1e309"])
def test_web_coverage_refuses_a_non_finite_unused_spacing_wl_with_zero_dispatch(coverage_route, value):
    client, sent = coverage_route
    response = _run_coverage(client, _coverage_params("rectangle", "nadir", antenna_model="gaussian", spacing_wl=value))

    assert response.status_code == 422, response.get_data(as_text=True)[:300]
    (error,) = response.get_json()["errors"]
    assert (error["code"], error["field"]) == ("spacing_wl_invalid", "spacing_wl")
    assert sent == []


def test_web_unused_spacing_wl_finite_control_is_served(engines, monkeypatch):  # noqa: F811
    sent = _record_point_requests(monkeypatch)
    params = {**_synthetic_params(), "prepare": "1", "antenna_model": "gaussian", "spacing_wl": "0.5"}

    with sp.APP.test_client() as client:
        body = client.get("/view", query_string=params).get_json()

    assert body.get("ready") is True and sent


def test_web_coverage_unused_spacing_wl_finite_control_is_served(coverage_route):
    client, sent = coverage_route
    response = _run_coverage(client, _coverage_params("rectangle", "nadir", antenna_model="gaussian", spacing_wl="0.5"))
    assert response.status_code == 200 and response.get_json().get("ready") is True, response.get_json()
    assert sent


@pytest.mark.parametrize("mode", ["point", "coverage"])
@pytest.mark.parametrize("value", ["NaN", "1e309"])
def test_cli_refuses_a_non_finite_unused_spacing_wl_with_zero_dispatch(tmp_path, mode, value):
    from click.testing import CliRunner

    from cli import EXIT_CONFIG_ERROR, satplan

    config = _make_config(mode)
    config["rf"]["antenna_model"] = "gaussian"
    config["rf"]["spacing_wl"] = value
    path = tmp_path / "run.json"
    path.write_text(json.dumps(config), encoding="utf-8")

    with (
        patch("cli_engine._constellation_build_http", side_effect=AssertionError("no dispatch")),
        patch("cli_engine._radio_rf_log_http", side_effect=AssertionError("no dispatch")),
        patch("cli_engine._radio_coverage_http", side_effect=AssertionError("no dispatch")),
    ):
        result = CliRunner().invoke(satplan, ["run", str(path), "--output-dir", str(tmp_path / "out")])

    assert result.exit_code == EXIT_CONFIG_ERROR, result.output
    assert "rf.spacing_wl: spacing_wl must be a finite number." in result.output + (result.stderr or "")


@pytest.mark.parametrize("mode", ["point", "coverage"])
def test_cli_accepts_finite_unused_spacing_wl(tmp_path, mode):
    from click.testing import CliRunner

    from cli import EXIT_SUCCESS, satplan

    config = _make_config(mode)
    config["rf"]["spacing_wl"] = 0.75
    path = tmp_path / "run.json"
    path.write_text(json.dumps(config), encoding="utf-8")

    if mode == "point":
        radio_call, radio_result = "_radio_rf_log_http", {"columns": [], "rows": []}
    else:
        radio_call, radio_result = "_radio_coverage_http", ([], {})

    with (
        patch("cli_engine._constellation_build_http", side_effect=_mock_constellation_build_http),
        patch("cli_engine._constellation_positions_http", side_effect=_mock_constellation_positions_http),
        patch.object(cli_engine, radio_call, return_value=radio_result) as radio,
    ):
        result = CliRunner().invoke(satplan, ["run", str(path), "--output-dir", str(tmp_path / "out")])

    assert result.exit_code == EXIT_SUCCESS, result.output
    assert radio.call_args_list
    for call in radio.call_args_list:
        rf_params = call.args[3] if mode == "point" else call.kwargs["rf_params"]
        assert rf_params["antenna_model"] == "gaussian"
        assert rf_params["spacing_wl"] == 0.75


# --- G09 (plan 6.4, Shared #93 D-1): non-finite EIRP and transmit-power inputs ----------
# Each field has its own named code. A fail-fast caller stops on the first one, a collecting
# caller reports every one in the parser's order, and nothing is dispatched. A finite sibling
# does not hide an invalid field.

D1_FIELDS = ["eirp", "eirp_dbw", "tx_power", "tx_power_dbw"]
D1_CODES = ["eirp_invalid", "eirp_dbw_invalid", "tx_power_invalid", "tx_power_dbw_invalid"]


def _d1_rf(values):
    return {"rf_schema_version": 2, "clutter_mode": "disabled", "clutter_percentile": None, **values}


@pytest.mark.parametrize("value", ["NaN", "1e309"])
def test_cli_fail_fast_parser_stops_on_the_first_named_d1_error(value):
    from astra_shared.rf_schema import RfConfigError

    config = _make_config("point")
    config["rf"] = _d1_rf({field: value for field in D1_FIELDS})
    with pytest.raises(RfConfigError) as raised:
        extract_rf_params(config)
    assert (raised.value.code, raised.value.field) == ("eirp_invalid", "eirp")


@pytest.mark.parametrize("value", ["NaN", "1e309"])
def test_cli_collecting_validation_names_every_d1_field_in_parser_order(value):
    config = _make_config("point")
    config["rf"] = {**config["rf"], **{field: value for field in D1_FIELDS}}
    errors = [e for e in validate_config(config) if any(e.startswith(f"rf.{f}:") for f in D1_FIELDS)]
    assert errors == [f"rf.{field}: {field} must be a finite number." for field in D1_FIELDS]


@pytest.mark.parametrize("field", D1_FIELDS)
@pytest.mark.parametrize("value", ["NaN", "1e309"])
def test_cli_run_refuses_a_non_finite_d1_field_beside_a_finite_sibling(tmp_path, field, value):
    from click.testing import CliRunner

    from cli import EXIT_CONFIG_ERROR, satplan

    config = _make_config("point")
    sibling = "eirp_dbw" if field != "eirp_dbw" else "eirp"
    config["rf"][sibling] = 50.0
    config["rf"][field] = value
    path = tmp_path / "run.json"
    path.write_text(json.dumps(config), encoding="utf-8")

    with (
        patch("cli_engine._constellation_build_http", side_effect=AssertionError("no dispatch")),
        patch("cli_engine._radio_rf_log_http", side_effect=AssertionError("no dispatch")),
    ):
        result = CliRunner().invoke(satplan, ["run", str(path), "--output-dir", str(tmp_path / "out")])

    assert result.exit_code == EXIT_CONFIG_ERROR, result.output
    assert f"rf.{field}: {field} must be a finite number." in result.output + (result.stderr or "")


def test_web_point_collects_every_d1_error_with_zero_dispatch(engines, monkeypatch):  # noqa: F811
    sent = _record_point_requests(monkeypatch)
    params = {**_synthetic_params(), "prepare": "1", **{field: "NaN" for field in D1_FIELDS}}

    with sp.APP.test_client() as client:
        response = client.get("/view", query_string=params)

    assert response.status_code == 422, response.get_data(as_text=True)[:300]
    codes = [(e["code"], e["field"]) for e in response.get_json()["errors"]]
    assert [c for c in codes if c[1] in D1_FIELDS] == list(zip(D1_CODES, D1_FIELDS))
    assert sent == []


def test_web_point_finite_d1_control_is_served(engines, monkeypatch):  # noqa: F811
    sent = _record_point_requests(monkeypatch)
    params = {**_synthetic_params(), "prepare": "1", "eirp_dbw": "50"}

    with sp.APP.test_client() as client:
        body = client.get("/view", query_string=params).get_json()

    assert body.get("ready") is True and sent
