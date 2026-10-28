import re
from pathlib import Path

import pytest

import satellite_planner as sp
from satellite_planner import APP


def _max_gain_input_tag():
    template = (Path(APP.root_path) / "templates" / "form.html").read_text(encoding="utf-8")
    tags = re.findall(r'<input[^>]*name="max_gain_dbi"[^>]*>', template)
    assert len(tags) == 1
    return tags[0]


def test_tx_antenna_gain_input_uses_backend_range():
    tag = _max_gain_input_tag()

    assert 'min="-10"' in tag
    assert 'max="60"' in tag


def test_tx_antenna_gain_uses_clear_native_validation_message():
    script = (Path(APP.root_path) / "static" / "js" / "form-manager.js").read_text(encoding="utf-8")

    assert "input.name === 'max_gain_dbi'" in script
    assert "TX Antenna Gain must be between −10 and 60 dBi." in script
    assert "TX Antenna Gain must be between 10 and 60 dBi for the ITU-R S.672 model." in script


@pytest.mark.parametrize(
    ("model", "raw", "expected"),
    [
        ("gaussian", "-10", -10.0),
        ("gaussian", "-20", -10.0),
        ("gaussian", "6.6", 6.6),
        ("bessel", "-10", -10.0),
        ("phased_array", "-10", -10.0),
        ("gaussian", "70", 60.0),
        ("itu_s672", "-10", 10.0),
        ("itu_s672", "35", 35.0),
    ],
)
def test_antenna_pattern_viewer_uses_tx_gain_limits(monkeypatch, model, raw, expected):
    captured = {}

    def fake_radio_antenna_pattern(payload):
        captured.update(payload)
        return {"angles": [0], "gains": [0.0]}

    monkeypatch.setattr(sp, "_radio_antenna_pattern", fake_radio_antenna_pattern)

    html = sp._render_antenna_pattern({"model": model, "freq": "12", "max_gain_dbi": raw})

    assert "Radio engine unavailable" not in html
    assert captured["max_gain_dbi"] == expected
