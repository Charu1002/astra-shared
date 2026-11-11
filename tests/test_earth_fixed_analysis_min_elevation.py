"""Issue #131: Earth-fixed uses the Analysis tab "Min Elevation (deg)" only.

The form no longer has the RF "Min elevation angle" field, so an Earth-fixed
run query carries min_el_deg (the Analysis value) and no min_elevation_deg.
The parser then gives both keys the Analysis value, and that is what the UI
sends to the radio engine as rf.min_elevation_deg (tests T1/T2).
"""

import json
from html.parser import HTMLParser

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


class _FormFields(HTMLParser):
    """Collects input names, and the field-hint text that follows each input."""

    def __init__(self):
        super().__init__()
        self.inputs: list[str] = []
        self.required: set[str] = set()
        self.hint_after: dict[str, str] = {}
        self._last_input: str | None = None
        self._in_hint = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name"):
            self.inputs.append(attrs["name"])
            if "required" in attrs:
                self.required.add(attrs["name"])
            self._last_input = attrs["name"]
        elif tag == "div" and "field-hint" in (attrs.get("class") or "").split():
            self._in_hint = True
        elif tag in {"div", "label", "select"}:
            self._last_input = None

    def handle_endtag(self, tag):
        if tag == "div":
            self._in_hint = False

    def handle_data(self, data):
        if self._in_hint and self._last_input and data.strip():
            self.hint_after[self._last_input] = data.strip()


def test_the_form_page_has_one_min_elevation_per_analysis_mode():
    # T4: RF Parameters has no minimum elevation field; the Analysis fields
    # say they also limit Earth-fixed target assignment.
    from satellite_planner import APP

    with APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": "issue-131-form-test"}
        response = client.get("/")
    assert response.status_code == 200
    fields = _FormFields()
    fields.feed(response.get_data(as_text=True))
    assert "min_elevation_deg" not in fields.inputs
    for name in ("point_min_el", "coverage_min_el"):
        assert fields.inputs.count(name) == 1
        # Both Analysis fields are required, so the GUI cannot send a blank
        # value (review 153-A; the server also runs a blank value at 10).
        assert name in fields.required
        assert fields.hint_after.get(name) == "In Earth-fixed mode, this value also limits target assignment."
