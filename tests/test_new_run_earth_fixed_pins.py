"""New-run Point Analysis must hand Earth-Fixed target pins to the viewer (Issue #122).

Renders a real Synthetic /view prepare -> ready page and checks the page's
data-config. Guards the ``pointingMode`` / ``targets`` keys in view()'s main
js_config; the replay routes are covered in test_replay_earth_fixed_pins.py.
"""
import json

# _mock_engine is an autouse fixture there; importing it by name applies it here.
from test_point_analysis_epoch_display import (  # noqa: F401
    _base_params,
    _extract_config,
    _mock_engine,
)
from satellite_planner import APP

TARGETS = [
    {"target_id": "T1", "label": "Delhi", "target_lat": 28.6, "target_lon": 77.2, "target_alt_km": 0.0},
]


def _ready_config(**overrides):
    with APP.test_client() as client:
        params = _base_params(**overrides)
        prepare = client.get("/view", query_string={**params, "prepare": "1"})
        body = prepare.get_json()
        assert body.get("ready") is True, body
        ready = client.get("/view", query_string={**params, "ready": "1", "run_id": body["run_id"]})
        assert ready.status_code == 200
        return _extract_config(ready.data.decode("utf-8"))


def test_new_synthetic_point_run_passes_earth_fixed_pins():
    cfg = _ready_config(pointing_mode="earth_fixed", targets_json=json.dumps(TARGETS))
    assert cfg["pointingMode"] == "earth_fixed"
    assert [t["target_id"] for t in cfg["targets"]] == ["T1"]
    assert cfg["targets"][0]["target_lat"] == 28.6
    assert cfg["targets"][0]["target_lon"] == 77.2


def test_new_synthetic_point_run_nadir_has_no_pins():
    cfg = _ready_config()
    assert cfg["pointingMode"] == "nadir"
    assert cfg["targets"] == []
