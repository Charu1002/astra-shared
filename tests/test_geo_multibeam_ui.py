from pathlib import Path

import satellite_planner
from satellite_planner import APP


def test_multibeam_repair_restores_geo_satellite_names_from_beam_labels():
    satellites = [
        {"name": "Beam-1", "lon": 14, "inc": 58},
        {"name": "Beam-2", "lon": 13, "inc": 0},
        {"name": "GEO-3", "lon": 20, "inc": 0},
    ]
    beams = [
        {"label": "Beam-1", "target_lat": 16, "target_lon": 0, "freq_group": 1},
        {"label": "Beam-2", "target_lat": 13, "target_lon": 0, "freq_group": 2},
    ]

    repaired = satellite_planner._repair_geo_satellite_names_for_multibeam(satellites, beams)

    assert [sat["name"] for sat in repaired] == ["GEO-1", "GEO-2", "GEO-3"]
    assert repaired[0]["lon"] == 14
    assert repaired[1]["inc"] == 0


def test_geo_satellite_sync_is_scoped_to_satellite_rows():
    script = (Path(APP.root_path) / "static" / "js" / "form-manager.js").read_text(encoding="utf-8")

    assert "geo-satellite-entry" in script
    assert "multibeam-entry" in script
    assert "querySelectorAll('#geo-satellite-list .geo-satellite-entry')" in script


def test_multibeam_footprint_viewer_draws_beam_footprints():
    script = (Path(APP.root_path) / "static" / "js" / "footprint-viewer.js").read_text(encoding="utf-8")

    assert "fp.sat_id || fp.beam_id || fp.beam_label || fp.label" in script
    assert "updateFootprints(beamFootprints || [])" in script
    assert "function beamFootprintsToGeoJson(footprints)" in script
    assert "createRxHeatmapOverlay(cinrGrid, cinrBounds, beamFootprints)" in script
    assert "HeatmapGenerator.generate(maskedGrid, bounds, 4, footprintMask" in script


def test_multibeam_footprint_payload_keeps_all_geo_satellites():
    source = (Path(APP.root_path) / "satellite_planner.py").read_text(encoding="utf-8")

    assert "viewer_satellites = [" in source
    assert '"satellites": viewer_satellites' in source
