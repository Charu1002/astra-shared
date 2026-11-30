"""A0 U02 visibility and first-paint link selection in the real Cesium viewer."""

import pytest
from flask import render_template

from .coverage_grid_harness import _block_external

EPOCH = "2026-11-26T00:00:00Z"
LONGITUDE = 10.0
# The ENU witnesses from tests/js/test_a0_point_visibility.js are 1,800 km from
# 45 N, 10 E. Store both public input representations for live and replay.
VISIBILITY_CASES = [
    pytest.param(
        9.9,
        (30.109621553891124, 10.0, 541.1021927897539),
        (5899254.855148501, 1040197.797038088, 3452338.955188018),
        False,
        id="below-mask",
    ),
    pytest.param(
        10.1,
        (59.83368695808485, 10.0, 546.4360878896704),
        (3434741.8767861077, 605637.6646466207, 5963621.785438709),
        True,
        id="above-mask",
    ),
]

LINK_STATE = """() => {
    const point = PointAnalysis;
    const time = point.viewer.clock.currentTime;
    const links = point.viewer.entities.values.filter(entity => entity.polyline);
    if (links.length !== 1) throw new Error(`Expected one link entity, got ${links.length}`);
    const positions = links[0].polyline.positions.getValue(time) || [];
    return positions.map(p => [p.x, p.y, p.z]);
}"""


def _open_point(page, base_url, mode, satellites, *, ground_lat=45, beamwidth=3):
    from satellite_planner import APP

    config = {
        "constMode": mode,
        "satellites": satellites,
        "minElDeg": 10,
        "groundLat": ground_lat,
        "groundLon": LONGITUDE,
        "startIso": EPOCH,
        "stepS": 60,
        "altKm": 550,
        "maxDurationS": 600,
        "freqHz": 12e9,
        "txDbw": 0,
        "txGainDbi": 40,
        "txBwDeg": beamwidth,
        "rxGainDbi": 30,
        "additionalLossesDb": 0,
        "polarizationLossDb": 0,
        "pointingMode": "nadir",
        "targets": [],
        "rxPowerSeries": {},
        "satelliteRx": {},
    }
    with APP.test_request_context("/view"):
        html = render_template(
            "point_analysis.html",
            config=config,
            const_mode=mode,
            cesium_base_url="/cesium/",
            duration_h=1 / 6,
            point_lat=ground_lat,
            point_lon=LONGITUDE,
            min_el_deg=10,
            eirp_dbw=40,
            rx_gain_dbi=30,
            freq_ghz=12,
            g_over_t_db_per_k=5.4,
        )

    page.route("**/__a0_point_view", lambda route: route.fulfill(content_type="text/html", body=html))
    page.goto(f"{base_url}/__a0_point_view", wait_until="domcontentloaded")
    page.wait_for_function("typeof PointAnalysis !== 'undefined' && PointAnalysis.viewer !== null")
    page.evaluate(
        """mode => {
        if (mode === 'replay') {
            PointAnalysis.viewer.clock.shouldAnimate = false;
            PointAnalysis.viewer.clock.currentTime = PointAnalysis.viewer.clock.startTime.clone();
        }
    }""",
        mode,
    )


@pytest.mark.e2e
@pytest.mark.parametrize("mode", ["live", "replay"])
@pytest.mark.parametrize("elevation,geo,xyz,visible", VISIBILITY_CASES)
def test_point_viewer_wgs84_visibility(page, base_url, mode, elevation, geo, xyz, visible):
    _block_external(page)
    polls = []
    page.route("**/view_poll?*", lambda route: (polls.append(route.request.url), route.abort()))
    if mode == "live":
        lat, lon, alt_km = geo
        satellite = {"id": "S", "name": "S", "lat": lat, "lon": lon, "alt_km": alt_km}
    else:
        satellite = {"id": "S", "name": "S", "positions": [EPOCH, *xyz, 0, 0, 0]}

    _open_point(page, base_url, mode, [satellite])
    result = page.evaluate(
        """([sat, xyz]) => {
        const point = PointAnalysis;
        const pos = Array.isArray(sat.positions)
            ? new Cesium.Cartesian3(...xyz)
            : Cesium.Cartesian3.fromDegrees(sat.lon, sat.lat, sat.alt_km * 1000);
        return [point.calcElevDeg(pos), point.getReceivedPowerDbm(sat, pos)];
    }""",
        [satellite, xyz],
    )
    assert result[0] == pytest.approx(elevation, abs=1e-5)
    assert result[1] is not None
    assert len(page.evaluate(LINK_STATE)) == (2 if visible else 0)

    page.evaluate("""() => {
        PointAnalysis.upVec = Cesium.Cartesian3.normalize(PointAnalysis.groundCart, new Cesium.Cartesian3());
        if (PointAnalysis.config.constMode === 'live') PointAnalysis.updateLiveDisplay();
    }""")
    assert len(page.evaluate(LINK_STATE)) == (0 if visible else 2)

    if not visible:
        page.evaluate("""() => {
            const point = PointAnalysis;
            point.upVec = Cesium.Ellipsoid.WGS84.geodeticSurfaceNormal(point.groundCart, new Cesium.Cartesian3());
            point.config.minElDeg = 9;
            if (point.config.constMode === 'live') point.updateLiveDisplay();
        }""")
        assert len(page.evaluate(LINK_STATE)) == 2

    assert polls == []


@pytest.mark.e2e
def test_live_point_links_by_nadir_then_radio_power(page, base_url):
    _block_external(page)
    satellites = [
        {"id": "S45", "name": "S45", "lat": 45.0, "lon": LONGITUDE, "alt_km": 550},
        {"id": "S45b", "name": "S45b", "lat": 45.0153, "lon": LONGITUDE, "alt_km": 550},
    ]
    _open_point(page, base_url, "live", satellites, ground_lat=45.0153, beamwidth=1)
    ecef = page.evaluate(
        """satellites => satellites.map(s => {
        const p = Cesium.Cartesian3.fromDegrees(s.lon, s.lat, s.alt_km * 1000);
        return [p.x, p.y, p.z];
    })""",
        satellites,
    )

    assert page.evaluate("Object.keys(PointAnalysis.satelliteRx || {}).length") == 0
    initial = page.evaluate(LINK_STATE)
    assert len(initial) == 2
    assert initial[1] == pytest.approx(ecef[0], abs=0.01, rel=0)

    page.route(
        "**/view_poll?*",
        lambda route: route.fulfill(
            json={
                "session_active": True,
                "elapsed_seconds": 60,
                "duration_seconds": 600,
                "satellites": satellites,
                "satellite_rx": {"S45": -95, "S45b": -90},
            }
        ),
    )
    page.evaluate("PointAnalysis.pollPositions()")
    page.wait_for_function("PointAnalysis.satelliteRx?.S45b === -90")
    following = page.evaluate(LINK_STATE)
    assert len(following) == 2
    assert following[1] == pytest.approx(ecef[1], abs=0.01, rel=0)
