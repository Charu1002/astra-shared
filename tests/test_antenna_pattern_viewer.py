"""Antenna pattern viewer: y-axis range per model, line mode, and no clipping of the data.

Spec-antenna-pattern-floor-28Oct2026, Pattern Viewer Tests, viewer page. The radio
engine is replaced with a stub, in the way that
``test_clutter_config_doors_phase3.py`` stubs it. The test reads the Plotly data and
layout from the returned HTML; Plotly applies the axis range itself, so no browser is
needed.
"""

import base64
import json
import os
import re

os.environ["TESTING"] = "1"

import numpy as np
import pytest

import engine_client
import satellite_planner as sp

# Known angles and gains. Several gains lie below the Bessel/Phased Array axis range
# [-(Gmax + 40), 5] dB, so the test can show that the viewer does not clip the data.
STUB_ANGLES = [-90.0, -45.0, -10.0, 0.0, 10.0, 45.0, 90.0]
STUB_GAINS = [-300.0, -45.5, -120.25, 0.0, -75.0, -13.19, -650.0]

FIXED_RANGE_MODELS = ("bessel", "phased_array")
AUTORANGE_MODELS = ("gaussian", "itu_s672", "custom")


@pytest.fixture
def stub_radio(monkeypatch):
    def fake_radio_antenna_pattern(payload):
        return {"angles": list(STUB_ANGLES), "gains": list(STUB_GAINS)}

    monkeypatch.setattr(sp, "_radio_antenna_pattern", fake_radio_antenna_pattern)


def _decode_array(value):
    """Return a list of floats from a Plotly data array (JSON list or typed-array spec)."""
    if isinstance(value, dict) and "bdata" in value:
        return np.frombuffer(base64.b64decode(value["bdata"]), dtype=np.dtype(value["dtype"])).tolist()
    return list(value)


def _plotly_figure(html):
    """Return (data, layout) of the figure that ``plotly.offline.plot`` embedded in ``html``."""
    div = re.search(r'<div id="([^"]+)" class="plotly-graph-div"', html)
    assert div, "no Plotly graph div in the viewer HTML"
    call = re.search(r'Plotly\.newPlot\(\s*"' + re.escape(div.group(1)) + r'",\s*', html[div.end() :])
    assert call, "no Plotly.newPlot call for the graph div"
    decoder = json.JSONDecoder()
    rest = html[div.end() + call.end() :]
    data, end = decoder.raw_decode(rest)
    rest = rest[end:].lstrip()
    assert rest.startswith(",")
    layout, _ = decoder.raw_decode(rest[1:].lstrip())
    return data, layout


def _render(model, max_gain_dbi):
    params = {"model": model, "freq": "12", "max_gain_dbi": str(max_gain_dbi)}
    html = sp._render_antenna_pattern(params)
    assert "Plotly is not installed" not in html
    assert "Radio engine unavailable" not in html
    return _plotly_figure(html)


def test_typed_antenna_validation_error_renders_html_without_recording_failure(monkeypatch):
    """Typed engine input errors are user feedback, not an engine outage."""

    envelope = {
        "error": "request_validation_failed",
        "detail": "LN <must> be finite.",
    }
    monkeypatch.setattr(
        sp,
        "_radio_antenna_pattern",
        lambda _payload: (_ for _ in ()).throw(engine_client.EngineInputError(envelope)),
    )
    recorded = []
    monkeypatch.setattr(
        engine_client,
        "record_engine_failure",
        lambda *args: recorded.append(args),
    )

    response = sp.APP.test_client().get("/antenna_pattern?model=itu_s672&ln_db=-20")

    assert response.status_code == 200
    assert response.content_type.startswith("text/html")
    assert b"Invalid antenna parameters" in response.data
    assert b"LN &lt;must&gt; be finite." in response.data
    assert b"Radio engine unavailable" not in response.data
    assert recorded == []


@pytest.mark.parametrize("model", FIXED_RANGE_MODELS + AUTORANGE_MODELS)
def test_viewer_axis_range_mode_and_values(stub_radio, model):
    data, layout = _render(model, 30)
    yaxis = layout.get("yaxis", {})

    if model in FIXED_RANGE_MODELS:
        assert yaxis.get("range") == [-70.0, 5.0]
    else:
        assert "range" not in yaxis
        assert yaxis.get("autorange", True) is not False

    trace = data[0]
    assert trace["mode"] == "lines"
    assert _decode_array(trace["x"]) == STUB_ANGLES
    # The viewer passes the gains through unchanged, also below the axis range.
    assert _decode_array(trace["y"]) == STUB_GAINS


@pytest.mark.parametrize("model", FIXED_RANGE_MODELS)
@pytest.mark.parametrize(
    ("max_gain_dbi", "expected_bottom_db"),
    [
        (45, -85.0),
        # astra-shared#82: the TX gain minimum is -10 dBi, so the axis bottom is
        # -(Gmax + 40) = -30 dB, which is still -40 dBi absolute.
        (-10, -30.0),
        (6.6, -46.6),
        # Below the minimum the viewer clamps to -10 dBi, as the parser does.
        (-20, -30.0),
    ],
)
def test_viewer_axis_range_follows_max_gain(stub_radio, model, max_gain_dbi, expected_bottom_db):
    _, layout = _render(model, max_gain_dbi)
    bottom, top = layout["yaxis"]["range"]

    assert bottom == pytest.approx(expected_bottom_db)
    assert top == 5.0
    # The bottom edge is always -40 dBi absolute: the normalized bottom plus Gmax.
    assert bottom + max(max_gain_dbi, -10.0) == pytest.approx(-40.0)
