from pathlib import Path

from satellite_planner import APP


def test_tx_antenna_gain_input_uses_backend_range():
    template = (Path(APP.root_path) / "templates" / "form.html").read_text(encoding="utf-8")

    assert 'name="max_gain_dbi"' in template
    assert 'min="10"' in template
    assert 'max="60"' in template


def test_tx_antenna_gain_uses_clear_native_validation_message():
    script = (Path(APP.root_path) / "static" / "js" / "form-manager.js").read_text(encoding="utf-8")

    assert "input.name === 'max_gain_dbi'" in script
    assert "TX Antenna Gain must be between 10 and 60 dBi." in script
