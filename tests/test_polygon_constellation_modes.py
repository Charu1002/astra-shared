"""GAP-POLY-12 / H12: prove Polygon AOI actually works across the constellation
modes it claims to support, and that Polygon+Multibeam is rejected at both the
backend route and the client-side form check.

Route-level (Flask test client), not Playwright — /globe computes synchronously
within the request (see globe()'s prepare_mode branch), so a direct route call
exercises the exact same branching the browser flow does, without the overhead
or flakiness of driving a real Cesium canvas for four separate mode configs.

Environment note: this sandbox has no backend engine services running
(USE_ENGINE_HTTP=0 — no radio engine, no reachable constellation engine at
localhost:8020). Synthetic mode's polygon path (_compute_polygon_coverage /
compute_temporal_coverage_grid) has a genuine per-region "no satellites visible"
fallback to build_na_grid(), which is what lets every existing polygon e2e test
already pass here. Fixed and GEO's polygon path (_compute_polygon_snapshot)
does NOT have that fallback — it always passes a non-empty satellite list (a
fixed satellite always exists; a GEO preset constellation is non-empty) straight
to build_coverage_grid(), which unconditionally requires the radio engine
(verified directly: raises RuntimeError("Coverage grid requires the radio
engine...") when forced to run here). Live mode fails even earlier, unable to
fetch/build any constellation at all without a reachable constellation engine
(verified directly: "No satellites loaded for Starlink... Constellation engine
not reachable at http://localhost:8020"). So Fixed/GEO/Live are skipped here
with USE_ENGINE_HTTP as a proxy for "full backend infra available" — not mocked
into a false pass — they will run for real wherever that infra is actually
running. Do not remove the skip without confirming that.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
import uuid
from io import BytesIO

os.environ["TESTING"] = "1"

import pytest

import satellite_planner as sp
from satellite_planner import APP, USE_ENGINE_HTTP

DEV_USER_ID = "dev-local-user"

# ~0.05deg square (~30 km2 near this latitude) — well above MIN_POLYGON_AREA_KM2
# (1 km2) but still small enough for a fast grid at the default granularity.
TEST_POLYGON = [
    [77.50, 12.90],
    [77.55, 12.90],
    [77.55, 12.95],
    [77.50, 12.95],
    [77.50, 12.90],
]

_needs_engine = pytest.mark.skipif(
    not USE_ENGINE_HTTP,
    reason="Fixed/GEO/Live polygon snapshots always call build_coverage_grid() "
    "for real satellite data (no zero-visible-satellite fallback, unlike "
    "Synthetic's temporal path) — requires USE_ENGINE_HTTP=1 with the radio "
    "engine actually running.",
)


@pytest.fixture(autouse=True)
def _clean_polygon_state():
    us = sp.get_user_state(DEV_USER_ID)
    us.coverage_polygons = []
    yield
    us = sp.get_user_state(DEV_USER_ID)
    for entry in us.coverage_polygons:
        sp.delete_polygon_geojson(entry["id"], user_id=DEV_USER_ID)
    us.coverage_polygons = []


def _save_polygon(client, name="ModeTest"):
    resp = client.post("/polygon/save", json={"name": name, "coords": TEST_POLYGON})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()["polygon"]["id"]


def _run_globe(client, **params):
    """prepare=1 runs the full computation synchronously; ready=1 renders the
    template from the cached payload — same two-step contract globe_loading.html's
    JS uses in the browser (see globe()'s prepare_mode/ready_mode branches)."""
    params = {
        "run_id": uuid.uuid4().hex,
        "rf_schema_version": "1",
        "clutter_mode": "disabled",
        "clutter_percentile": "",
        **params,
    }
    prepare_resp = client.get("/globe", query_string={**params, "prepare": "1"})
    prepare_body = prepare_resp.get_json()
    assert prepare_resp.status_code == 200, prepare_body
    return prepare_body, client.get("/globe", query_string={**params, "ready": "1"})


class TestSyntheticPolygonRun:
    def test_synthetic_polygon_run_completes_through_real_route(self):
        with APP.test_client() as client:
            _save_polygon(client, name="SyntheticModeTest")
            prepare_body, ready_resp = _run_globe(
                client,
                const_mode="synthetic",
                area_of_interest_mode="polygon",
                num_planes="1",
                sats_per_plane="1",
                altitude_km="550",
                coverage_duration_h="0.05",
                coverage_step_s="60",
            )
            assert prepare_body.get("ready") is True, prepare_body
            assert ready_resp.status_code == 200
            assert b"SyntheticModeTest" in ready_resp.data
            html = ready_resp.data.decode("utf-8")
            match = re.search(r"data-config=\'(.*?)\'\s+cesium-token", html) or re.search(r"data-config='(.*?)'", html)
            assert match, "coverage config not found in rendered polygon viewer"
            config = json.loads(match.group(1))
            assert config["polygons"][0]["boundary"]["type"] == "FeatureCollection"
            assert len(config["polygons"][0]["boundary"]["features"]) == 1

    def test_synthetic_scattered_multipolygon_import_uses_single_whole_bbox_component(self):
        # 2026-08-25: imported polygons were changed to compute like a country
        # preset — ONE pass over the whole (possibly multi-part) shape's bbox,
        # not one per connected part (V2-05's original per-part behavior,
        # which this superseded for imports specifically — a real imported
        # boundary with many parts, e.g. islands/exclaves, made the full
        # temporal computation re-run once per part, too slow in practice).
        # Drawn polygons keep the old per-component behavior — see
        # test_polygon_geometry.py / _build_polygon_regions()'s docstring.
        far_part = [[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]
        near_part = [
            [77.50, 12.90],
            [77.60, 12.90],
            [77.60, 13.00],
            [77.50, 13.00],
            [77.50, 12.90],
        ]
        mp = {"type": "MultiPolygon", "coordinates": [[near_part], [far_part]]}
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (BytesIO(json.dumps(mp).encode("utf-8")), "scattered.geojson")},
                content_type="multipart/form-data",
            )
            assert resp.status_code == 200, resp.get_json()

            prepare_body, ready_resp = _run_globe(
                client,
                const_mode="synthetic",
                area_of_interest_mode="polygon",
                num_planes="1",
                sats_per_plane="1",
                altitude_km="550",
                coverage_duration_h="0.05",
                coverage_step_s="60",
            )
        assert prepare_body.get("ready") is True, prepare_body
        assert ready_resp.status_code == 200

        html = ready_resp.data.decode("utf-8")
        match = re.search(r"data-config=\'(.*?)\'\s+cesium-token", html) or re.search(r"data-config='(.*?)'", html)
        assert match, "data-config attribute not found in rendered page"
        config = json.loads(match.group(1))

        polygons = config["polygons"]
        assert len(polygons) == 1  # still one entry — a single MultiPolygon
        components = polygons[0]["components"]
        assert len(components) == 1  # imports: always one component, regardless of part count

        # The single component's own (unfiltered) grid spans both the near
        # and far parts' longitudes, confirming it's sampled over one bbox
        # covering the whole shape — not clipped down to either part alone.
        # (The FLAT/CSV grid is still correctly clipped to the true polygon
        # shape elsewhere via filter_points_to_shape() — this component-level
        # raw grid is deliberately left unfiltered, see
        # _compute_polygon_snapshot()'s docstring.)
        lons = [pt["lon"] for pt in components[0]["grid"] if "lon" in pt]
        assert lons, "expected at least one grid point"
        assert min(lons) < 50 and max(lons) > 50, (
            "single import component's grid should span both the near and far parts' bbox"
        )


class TestPolygonSatelliteMovement:
    """veeresh reported (2026-09-16): satellites don't move/refresh across
    timesteps for a Polygon AOI run, while a Country Preset run works fine.

    Root cause: _compute_polygon_coverage() already propagates satellite
    positions once up front (sat_snapshots, one entry per timestep, aligned
    with the timestep loop) but never attached them to the merged per-timestep
    dict it returns — so every /timestep/<index> response for a polygon run
    reported an empty "satellites" list from timestep 0 onward, and
    coverage-viewer.js's `if (ts.satellites && ts.satellites.length > 0)`
    guard silently skipped updateAllSatellites() every time. The non-polygon
    path (compute_temporal_coverage_grid()) already attaches "satellites" per
    timestep, which is why country-preset runs were unaffected.

    This sandbox has no reachable radio engine, so a real satellite position
    is "visible" enough to force build_coverage_grid() down the real-RF path,
    which then requires the engine (see this file's module docstring). To
    test purely the merge/wiring bug in isolation, compute_temporal_coverage_grid
    itself is mocked out here (its own correctness is covered elsewhere) --
    this test only proves _compute_polygon_coverage() correctly threads each
    timestep's own satellite snapshot through to its own merged output entry.
    """

    def test_each_polygon_timestep_carries_its_own_satellite_snapshot(self, monkeypatch):
        fake_snapshots = [[{"id": "SAT-1", "lat": 10.0 + i, "lon": 20.0 + i}] for i in range(4)]

        def fake_batch(sim_times, satellites=None, progress_cb=None, user_id=None, pointing_mode=None):
            return fake_snapshots[: len(sim_times)]

        def fake_temporal_grid(**kwargs):
            import datetime as _dt2

            start_time = kwargs["start_time"]
            step_s = kwargs["step_s"]
            return [
                {
                    "time_iso": (start_time + _dt2.timedelta(seconds=step_s * i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "grid": [],
                    "bounds": {"west": 77.5, "south": 12.9, "east": 77.6, "north": 13.0},
                }
                for i in range(len(fake_snapshots))
            ]

        monkeypatch.setattr(sp, "_propagate_satellite_positions_batch", fake_batch)
        monkeypatch.setattr(sp, "compute_temporal_coverage_grid", fake_temporal_grid)

        with APP.test_client() as client:
            _save_polygon(client, name="MovementTest")

        us = sp.get_user_state(DEV_USER_ID)
        polygon_regions, err = sp._build_polygon_regions(us, DEV_USER_ID)
        assert err is None, err

        grid_kwargs = dict(
            eirp_dbw=40.0,
            rx_gain_dbi=30.0,
            beamwidth_deg=10.0,
            frequency_hz=12e9,
            aperture_radius_m=None,
            antenna_model="isotropic",
            max_gain_dbi=30.0,
            ln_db=-20.0,
            ellipticity_ratio=1.0,
            atmospheric_mode="disable",
            availability_percent=99.5,
            aperture_radius_wl=0.5,
            rf_schema_version=1,
            clutter_mode="disabled",
            clutter_percentile=None,
            num_elements_x=8,
            num_elements_y=8,
            spacing_wl=0.5,
            element_exponent=1.3,
            additional_losses_db=2.0,
            polarization_loss_db=0.0,
            system_noise_temp_k=290.0,
            bandwidth_hz=1e7,
            modulation="bpsk",
            data_rate_bps=None,
            code_rate=1.0,
            compute_pfd=False,
            pfd_limit_band="none",
            pfd_ref_bw_hz=4000.0,
            pfd_l0_dbw_m2=None,
            pfd_l25_dbw_m2=None,
            custom_antenna=None,
        )

        merged, _aggregate = sp._compute_polygon_coverage(
            polygon_regions=polygon_regions,
            start_time=_dt.datetime(2026, 1, 1, tzinfo=_dt.timezone.utc),
            duration_h=4 * 60 / 3600,
            step_s=60,
            min_el_deg=10.0,
            grid_kwargs=grid_kwargs,
            user_id=DEV_USER_ID,
        )

        assert len(merged) == 4
        for i, ts in enumerate(merged):
            assert ts.get("satellites") == fake_snapshots[i], (
                f"timestep {i} should carry its own satellite snapshot, matching what "
                f"was propagated for that exact timestep -- got {ts.get('satellites')!r}"
            )
        # Not just present -- actually different between timesteps, proving movement.
        assert merged[0]["satellites"][0]["lat"] != merged[1]["satellites"][0]["lat"]


@_needs_engine
class TestFixedPolygonRun:
    def test_fixed_polygon_run_completes_through_real_route(self):
        with APP.test_client() as client:
            _save_polygon(client, name="FixedModeTest")
            prepare_body, ready_resp = _run_globe(
                client,
                const_mode="fixed",
                area_of_interest_mode="polygon",
                fixed_sat_lat="0",
                fixed_sat_lon="77.5",
                fixed_sat_alt_km="550",
            )
            assert prepare_body.get("ready") is True, prepare_body
            assert ready_resp.status_code == 200
            assert b"FixedModeTest" in ready_resp.data


@_needs_engine
class TestGeoPolygonRun:
    def test_geo_polygon_run_completes_through_real_route(self):
        with APP.test_client() as client:
            _save_polygon(client, name="GeoModeTest")
            prepare_body, ready_resp = _run_globe(
                client,
                const_mode="geo",
                area_of_interest_mode="polygon",
                geo_source="preset",
                geo_preset="india_insat",
                step_s="60",
            )
            assert prepare_body.get("ready") is True, prepare_body
            assert ready_resp.status_code == 200
            assert b"GeoModeTest" in ready_resp.data


@_needs_engine
class TestLivePolygonRun:
    def test_live_polygon_run_completes_and_survives_a_poll_tick(self):
        # H12 explicitly calls out "initial + subsequent Live polls" — the
        # initial snapshot comes from /globe, later updates from /poll
        # (us.live_session_active gates poll()'s branch into the same
        # _compute_polygon_snapshot() path). Both must agree on the region set.
        with APP.test_client() as client:
            _save_polygon(client, name="LiveModeTest")
            prepare_body, ready_resp = _run_globe(
                client,
                const_mode="live",
                area_of_interest_mode="polygon",
                polling_interval_s="5",
                live_recording_duration_h="0.1",
            )
            assert prepare_body.get("ready") is True, prepare_body
            assert ready_resp.status_code == 200
            assert b"LiveModeTest" in ready_resp.data

            us = sp.get_user_state(DEV_USER_ID)
            assert us.live_session_active is True

            poll_resp = client.get("/poll")
            assert poll_resp.status_code == 200
            poll_body = poll_resp.get_json()
            polygon_names = {p["name"] for p in poll_body.get("polygons", [])}
            assert "LiveModeTest" in polygon_names, poll_body


class TestPolygonMultibeamRejection:
    """Polygon AOI's one unsupported combination: Multibeam CINR targets
    explicit beam-pointing positions, not an area of interest (GEO-only
    restriction — Multibeam CINR doesn't exist for other constellation modes)."""

    def test_backend_rejects_geo_polygon_with_multibeam(self):
        with APP.test_client() as client:
            _save_polygon(client, name="RejectMe")
            resp = client.get(
                "/globe",
                query_string={
                    "prepare": "1",
                    "const_mode": "geo",
                    "area_of_interest_mode": "polygon",
                    "rf_schema_version": "1",
                    "clutter_mode": "disabled",
                    "clutter_percentile": "",
                    "step_s": "60",
                    "multibeam_enabled": "1",
                    "multibeam_json": '[{"lat": 0, "lon": 77.5, "beamwidth_deg": 2.0}]',
                },
            )
            body = resp.get_json()
            assert resp.status_code == 200
            assert body.get("ready") is False
            assert "does not support Spot Beams mode" in body.get("error", ""), body


class TestPolygonComputeErrorHandling:
    """V2-06 (2026-08-10): a per-polygon compute failure must surface the
    app's normal clean progress-error response (ready: False + error message,
    HTTP 200), not an unhandled 500 — across every mode's own call site, not
    just the one that happened to already have a try/except. Forced via
    monkeypatch rather than the sandbox's real missing-radio-engine condition
    (that's already covered/documented by the @_needs_engine-skipped classes
    above) — this class is specifically testing the error-handling wrapper
    itself, independent of what's actually unavailable in this sandbox, so it
    runs unconditionally (no @_needs_engine skip)."""

    def test_fixed_mode_polygon_compute_failure_returns_clean_error_not_500(self, monkeypatch):
        def _boom(*args, **kwargs):
            raise RuntimeError("simulated engine failure")

        monkeypatch.setattr(sp, "_compute_polygon_snapshot", _boom)
        with APP.test_client() as client:
            _save_polygon(client, name="FixedBoom")
            resp = client.get(
                "/globe",
                query_string={
                    "prepare": "1",
                    "const_mode": "fixed",
                    "area_of_interest_mode": "polygon",
                    "rf_schema_version": "1",
                    "clutter_mode": "disabled",
                    "clutter_percentile": "",
                    "fixed_sat_lat": "0",
                    "fixed_sat_lon": "77.5",
                    "fixed_sat_alt_km": "550",
                },
            )
        assert resp.status_code == 200
        body = resp.get_json()
        assert body.get("ready") is False
        assert "simulated engine failure" in body.get("error", ""), body

    def test_live_mode_polygon_compute_failure_returns_clean_error_not_500(self, monkeypatch):
        def _boom(*args, **kwargs):
            raise RuntimeError("simulated engine failure")

        monkeypatch.setattr(sp, "_compute_polygon_snapshot", _boom)
        # Deterministic regardless of this sandbox's TLE/network availability
        # — the polygon branch is reached unconditionally once area_mode ==
        # "polygon", so satellite content doesn't matter, only that nothing
        # upstream of it raises/short-circuits first. Live mode's own
        # TLE-loading step (build_live_coverage_constellation) runs before
        # the polygon branch and fails on its own in this sandbox (no
        # reachable constellation engine) — mock that too so this test
        # exercises the polygon compute error handling specifically, not
        # this sandbox's separate, already-documented TLE-fetch limitation.
        monkeypatch.setattr(
            sp, "build_live_coverage_constellation", lambda *a, **k: [{"id": "fake", "lat": 0, "lon": 0, "alt_km": 550}]
        )
        monkeypatch.setattr(
            sp, "propagate_satellite_positions", lambda *a, **k: [{"id": "fake", "lat": 0, "lon": 0, "alt_km": 550}]
        )
        with APP.test_client() as client:
            _save_polygon(client, name="LiveBoom")
            resp = client.get(
                "/globe",
                query_string={
                    "prepare": "1",
                    "const_mode": "live",
                    "area_of_interest_mode": "polygon",
                    "rf_schema_version": "1",
                    "clutter_mode": "disabled",
                    "clutter_percentile": "",
                    "polling_interval_s": "5",
                    "live_recording_duration_h": "0.1",
                },
            )
        assert resp.status_code == 200
        body = resp.get_json()
        assert body.get("ready") is False
        assert "simulated engine failure" in body.get("error", ""), body

    def test_synthetic_mode_polygon_compute_failure_returns_clean_error_not_500(self, monkeypatch):
        # Also confirms the fix broadened from except ValueError to except
        # Exception — RuntimeError previously would NOT have been caught here.
        def _boom(*args, **kwargs):
            raise RuntimeError("simulated engine failure")

        monkeypatch.setattr(sp, "_compute_polygon_coverage", _boom)
        with APP.test_client() as client:
            _save_polygon(client, name="SyntheticBoom")
            resp = client.get(
                "/globe",
                query_string={
                    "prepare": "1",
                    "const_mode": "synthetic",
                    "area_of_interest_mode": "polygon",
                    "rf_schema_version": "1",
                    "clutter_mode": "disabled",
                    "clutter_percentile": "",
                    "num_planes": "1",
                    "sats_per_plane": "1",
                    "altitude_km": "550",
                    "coverage_duration_h": "0.05",
                    "coverage_step_s": "60",
                },
            )
        assert resp.status_code == 200
        body = resp.get_json()
        assert body.get("ready") is False
        assert "simulated engine failure" in body.get("error", ""), body

    @pytest.mark.parametrize(
        ("const_mode", "patched_call", "extra"),
        [
            (
                "fixed",
                "_compute_polygon_snapshot",
                {"fixed_sat_lat": "0", "fixed_sat_lon": "77.5", "fixed_sat_alt_km": "550"},
            ),
            (
                "synthetic",
                "_compute_polygon_coverage",
                {
                    "num_planes": "1",
                    "sats_per_plane": "1",
                    "altitude_km": "550",
                    "coverage_duration_h": "0.05",
                    "coverage_step_s": "60",
                },
            ),
        ],
    )
    def test_polygon_typed_engine_error_reaches_flask_handler(self, monkeypatch, const_mode, patched_call, extra):
        envelope = {
            "error": "request_validation_failed",
            "errors": [{"code": "frequency_ghz_invalid", "field": "frequency_ghz", "message": "must be finite"}],
        }

        def _typed_error(*args, **kwargs):
            raise sp.RadioValidationError(envelope)

        monkeypatch.setattr(sp, patched_call, _typed_error)
        with APP.test_client() as client:
            _save_polygon(client, name="TypedError")
            response = client.get(
                "/globe",
                query_string={
                    "prepare": "1",
                    "const_mode": const_mode,
                    "area_of_interest_mode": "polygon",
                    "rf_schema_version": "1",
                    "clutter_mode": "disabled",
                    "clutter_percentile": "",
                    **extra,
                },
            )

        assert response.status_code == 400
        assert response.get_json() == envelope

    def test_poll_polygon_compute_failure_returns_clean_error_not_500(self, monkeypatch):
        # poll()'s own response shape differs from /globe's (no "ready" key —
        # matches the existing region_error precedent just above this call
        # site: {"points": [], "grid": [], "bounds": {}, "error": ...}).
        # Session state is set up directly (bypassing a real Live /globe
        # prepare call, which this sandbox can't complete without the radio
        # engine) — same technique test_polygon_routes.py's
        # TestLivePolygonEditLock uses to arm a Live session for testing.
        def _boom(*args, **kwargs):
            raise RuntimeError("simulated engine failure")

        monkeypatch.setattr(sp, "_compute_polygon_snapshot", _boom)
        monkeypatch.setattr(
            sp, "propagate_satellite_positions", lambda *a, **k: [{"id": "fake", "lat": 0, "lon": 0, "alt_km": 550}]
        )

        us = sp.get_user_state(DEV_USER_ID)
        try:
            with APP.test_client() as client:
                _save_polygon(client, name="PollBoom")
                us.coverage_aoi = {"const_mode": "live", "area_of_interest_mode": "polygon"}
                us.sim_start_time = sp._dt.datetime.now(sp._dt.timezone.utc)
                us.live_session_active = True

                resp = client.get("/poll")
            assert resp.status_code == 200
            body = resp.get_json()
            assert "simulated engine failure" in body.get("error", ""), body
        finally:
            # Must not leak into other tests sharing DEV_USER_ID's session
            # state in the same pytest process — V2-03's Live-session lock
            # would otherwise start 409-ing unrelated PUT/DELETE tests in
            # other files run afterward in the same session.
            us.live_session_active = False
            us.coverage_aoi = None
            us.sim_start_time = None
