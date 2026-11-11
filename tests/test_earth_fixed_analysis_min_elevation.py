"""Issue #131: Earth-fixed uses the Analysis tab "Min Elevation (deg)" only.

The form no longer has the RF "Min elevation angle" field, so an Earth-fixed
run query carries min_el_deg (the Analysis value) and no min_elevation_deg.
The parser then gives both keys the Analysis value, and that is what the UI
sends to the radio engine as rf.min_elevation_deg (tests T1/T2).
"""

import json

import pytest
from astra_shared.param_parsing import parse_rf_params

from engine_client import _rf_to_payload

TARGETS = [{"target_id": "t1", "label": "T1", "target_lat": 12.0, "target_lon": 78.0, "target_alt_km": 0.0}]


def _earth_fixed_query(mode: str, min_el: str) -> dict:
    """What form-manager.js now sends for an Earth-fixed Point or Coverage run."""
    query = {
        "analysis_mode": mode,
        "eirp": "50",
        "rx_gain": "0",
        "frequency_ghz": "12",
        "antenna_model": "gaussian",
        "beamwidth_deg": "3",
        "rf_schema_version": "2",
        "clutter_mode": "disabled",
        "atmospheric_mode": "disable",
        "availability_percent": "99",
        "pointing_mode": "earth_fixed",
        "assignment_rule": "highest_elevation",
        "max_steer_deg": "60",
        "targets_json": json.dumps(TARGETS),
        "min_el_deg": min_el,
    }
    assert "min_elevation_deg" not in query
    return query


@pytest.mark.parametrize(
    "mode, min_el, want",
    [
        ("coverage", "10", 10.0),  # T1
        ("coverage", "15", 15.0),  # T2: the Analysis value as edited, not an old copy
        ("point", "20", 20.0),  # T3's mask: Point drops satellites and targets below it
    ],
)
def test_the_engine_request_takes_the_analysis_min_elevation(mode, min_el, want):
    rf = parse_rf_params(_earth_fixed_query(mode, min_el))
    assert rf["min_el_deg"] == want
    assert rf["min_elevation_deg"] == want
    payload = _rf_to_payload(rf)
    assert payload["min_elevation_deg"] == want
