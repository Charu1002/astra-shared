"""Earth-Fixed target pins survive save -> /load_replay -> the replay viewers.

Runs the real routes (Issue #122, PR #125). A replay must show the pins of the
replay that was loaded, never the state an earlier Coverage run left user-wide.
"""

import html
import json
import re

import pytest
from test_save_project_run_binding import (  # noqa: F401  (env is a fixture)
    EPOCH_A,
    RF,
    _base,
    _json,
    _payload,
    _project,
    _reserve,
    _run_folder,
    _run_state,
    _save,
    env,
)

T_A = {"target_id": "TA", "label": "Target-A", "target_lat": 28.6, "target_lon": 77.2, "target_alt_km": 0.0}
T_STALE = {"target_id": "TS", "label": "Stale-Target", "target_lat": 10.0, "target_lon": 10.0, "target_alt_km": 0.0}
STALE_EARTH_FIXED_AOI = {"pointing_mode": "earth_fixed", "targets": [T_STALE]}
NADIR_AOI = {"pointing_mode": "nadir", "targets": []}


def _saved_project(env, name, pointing, targets, mode="coverage"):  # noqa: F811
    client, tmp_path = env
    st = _run_state("A", EPOCH_A, 3.0, 41.0)
    st.precomputed_timesteps = [
        {"satellites": [], "grid": [], "bounds": {"south": 0, "north": 1, "west": 0, "east": 1}}
    ]
    st.precomputed_point_analysis_timesteps = [{"time_iso": "2026-10-05T04:30:00Z", "satellites": []}]
    st.cached_rf_params = {**RF, "pointing_mode": pointing, "targets": targets}
    st.coverage_aoi = {"pointing_mode": pointing, "targets": targets}
    _run_folder(tmp_path, "run-" + name, "A")
    _reserve("run-" + name, mode, st)
    resp, _ = _save(client, _payload(name, mode, run_id="run-" + name))
    assert resp.status_code == 200, resp.get_json()
    return _json(_project(tmp_path, name) / "replay.json")


def _data_config(response):
    assert response.status_code == 200, response.data[:400]
    match = re.search(r"data-config='([^']*)'", response.data.decode("utf-8", "replace"))
    assert match, "page has no data-config"
    return json.loads(html.unescape(match.group(1)))


def _globe_aoi(client):
    return _data_config(client.get("/globe?replay_mode=1&step_s=5&num_timesteps=1"))["aoi"]


def _load(client, name):
    result = client.post("/load_replay/" + name).get_json()
    assert result.get("success"), result
    return result


@pytest.mark.parametrize("pointing,targets", [("earth_fixed", [T_A]), ("nadir", [])])
def test_replay_json_stores_pointing_mode_and_targets(env, pointing, targets):  # noqa: F811
    replay = _saved_project(env, "rt-" + pointing, pointing, targets)
    assert replay["rf_settings"]["pointing_mode"] == pointing
    assert replay["rf_settings"]["targets"] == targets


@pytest.mark.parametrize("pointing,targets", [("earth_fixed", [T_A]), ("nadir", [])])
def test_coverage_replay_ignores_stale_coverage_aoi(env, pointing, targets):  # noqa: F811
    client, _ = env
    _saved_project(env, "cov-" + pointing, pointing, targets)
    _base().coverage_aoi = dict(STALE_EARTH_FIXED_AOI)  # left by an earlier Coverage run
    _load(client, "cov-" + pointing)
    aoi = _globe_aoi(client)
    assert aoi["pointing_mode"] == pointing
    assert aoi["targets"] == targets


def test_coverage_replay_clean_session(env):  # noqa: F811
    client, _ = env
    _saved_project(env, "clean", "earth_fixed", [T_A])
    _base().coverage_aoi = None
    _load(client, "clean")
    aoi = _globe_aoi(client)
    assert aoi["pointing_mode"] == "earth_fixed"
    assert aoi["targets"] == [T_A]


def test_earth_fixed_coverage_replay_after_a_nadir_coverage_run(env):  # noqa: F811
    client, _ = env
    _saved_project(env, "after-nadir", "earth_fixed", [T_A])
    _base().coverage_aoi = dict(NADIR_AOI)  # what any nadir Coverage run leaves user-wide
    _load(client, "after-nadir")
    aoi = _globe_aoi(client)
    assert aoi["pointing_mode"] == "earth_fixed"
    assert aoi["targets"] == [T_A]


def test_point_replay_view_gets_pointing_mode_and_targets(env):  # noqa: F811
    client, _ = env
    _saved_project(env, "pt", "earth_fixed", [T_A], mode="point")
    _base().cached_rf_params = {**RF, "pointing_mode": "nadir", "targets": []}  # replaced by the load
    _load(client, "pt")
    view = client.get("/view?replay_mode=1&lat=28.6&lon=77.2&min_el_deg=10&step_s=3&num_timesteps=1")
    config = _data_config(view)
    assert config["pointingMode"] == "earth_fixed"
    assert config["targets"] == [T_A]


def test_old_replay_without_saved_pins_shows_no_pins(env):  # noqa: F811
    """Replays saved before PR #125 have no pins; they are not borrowed from elsewhere."""
    client, tmp_path = env
    _saved_project(env, "old", "earth_fixed", [T_A])
    replay_path = _project(tmp_path, "old") / "replay.json"
    replay = _json(replay_path)
    replay["rf_settings"].pop("pointing_mode")
    replay["rf_settings"].pop("targets")  # what a pre-PR save wrote
    replay_path.write_text(json.dumps(replay), encoding="utf-8")
    _base().coverage_aoi = dict(STALE_EARTH_FIXED_AOI)
    _load(client, "old")
    aoi = _globe_aoi(client)
    assert aoi["pointing_mode"] == "nadir"
    assert aoi["targets"] == []
