from pathlib import Path

from satellite_planner import APP


def test_footprint_fresh_mode_bypasses_saved_tles():
    script = (Path(APP.root_path) / "static" / "js" / "form-manager.js").read_text(encoding="utf-8")

    assert "const startsFreshLiveSession" in script
    assert "analysisMode === 'footprint' && fpReplayOptionsVisible && fpReplayMode === 'fresh'" in script
    assert "const useSavedTles = startsFreshLiveSession ? false" in script
