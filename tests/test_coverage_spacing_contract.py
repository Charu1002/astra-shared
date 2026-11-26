"""Coverage-grid `bounds` spacing contract (spec GA-010 – GA-017).

The version is the PRODUCER's to declare (GA-016): the radio engine's grid generators
and build_na_grid() stamp it beside the effective* fields. The UI app only annotates
what a producer declared, with THIS grid's request (GA-015), and every forwarder copies
the schema fields when present and never materialises them when absent (GA-012/016).
"""

from __future__ import annotations

import ast
import inspect
from types import SimpleNamespace

import pytest

import satellite_planner as sp

CURRENT = {
    "west": 0.0,
    "south": 0.0,
    "east": 1.0,
    "north": 1.0,
    "latSteps": 5,
    "lonSteps": 5,
    "effectiveLatStepDeg": 0.25 / 110.574,
    "effectiveLonStepDeg": 0.25 / 111.32,
    "boundsSchemaVersion": 2,
}


def test_annotation_reports_the_exact_adjustment_for_a_current_producer():
    annotated = sp._annotate_requested_spacing(dict(CURRENT), 0.25, 0.2500001)

    assert annotated["requestedStepKm"] == 0.2500001
    assert annotated["spacingWasAdjusted"] is True  # exact, no tolerance (GA-015)
    assert sp._annotate_requested_spacing(dict(CURRENT), 0.25, 0.25)["spacingWasAdjusted"] is False
    # Two-directional: adjusted to a finer spacing is still an adjustment.
    assert sp._annotate_requested_spacing(dict(CURRENT), 0.25, 0.5)["spacingWasAdjusted"] is True


def test_annotation_never_supplies_a_version_the_producer_did_not_declare():
    # An engine that predates the schema: no version, no effective* fields. Stamping
    # version 2 here turned a payload the client renders into one it must reject (CR-07).
    old_engine = {
        "west": 0.0,
        "south": 0.0,
        "east": 1.0,
        "north": 1.0,
        "latSteps": 5,
        "lonSteps": 5,
        "latStep": 0.25,
        "lonStep": 0.25,
    }
    annotated = sp._annotate_requested_spacing(dict(old_engine), 25.0, 10.0)

    assert annotated == old_engine
    assert sp._annotate_requested_spacing({}, 25.0, 25.0) == {}


def test_annotation_does_not_mutate_the_producer_dict():
    source = dict(CURRENT)
    sp._annotate_requested_spacing(source, 0.25, 0.5)
    assert "requestedStepKm" not in source


def test_polygon_components_are_annotated_with_their_own_request():
    # CR-09: the annotation used to read the form's GLOBAL granularity for every
    # component. Every builder call in the polygon paths must pass the component's own.
    source = inspect.getsource(sp._compute_polygon_snapshot)
    tree = ast.parse(source.lstrip())
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) in ("build_coverage_grid", "build_na_grid")
    ]
    assert len(calls) == 2
    for call in calls:
        requested = {kw.arg: ast.unparse(kw.value) for kw in call.keywords}.get("requested_step_km")
        assert requested == "comp.get('requested_step_km', comp['step_km'])", ast.unparse(call)


def test_every_grid_builder_call_passes_an_explicit_request():
    tree = ast.parse(inspect.getsource(sp))
    missing = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) in (
            "build_coverage_grid",
            "build_na_grid",
            "compute_temporal_coverage_grid",
        ):
            if "requested_step_km" not in {kw.arg for kw in node.keywords}:
                missing.append((node.func.id, node.lineno))
    assert missing == []


def test_build_na_grid_declares_the_version_and_does_not_coarsen_on_its_own(monkeypatch):
    # A0 plan §7.7 item 8: the engine does not coarsen a served tick, so the N/A tick
    # keeps the step it was given too. A request that differs (a polygon component
    # coarsened to the shared budget before both builders) is still reported.
    monkeypatch.setattr(sp, "MAX_GRID_POINTS", 50)
    user = "spacing-contract-test"
    sp.get_user_state(user).coverage_aoi = None

    points, bounds = sp.build_na_grid(10.0, 20.0, 5.0, radius_km=100.0, user_id=user, requested_step_km=2.5)

    assert bounds["boundsSchemaVersion"] == 2
    assert bounds["effectiveLatStepDeg"] * 110.574 == pytest.approx(5.0)
    assert bounds["requestedStepKm"] == 2.5
    assert bounds["spacingWasAdjusted"] is True
    assert len(points) == bounds["latSteps"] * bounds["lonSteps"] > 50


def test_build_na_grid_without_coarsening_is_not_adjusted():
    user = "spacing-contract-test-2"
    sp.get_user_state(user).coverage_aoi = None

    _, bounds = sp.build_na_grid(10.0, 20.0, 50.0, radius_km=100.0, user_id=user, requested_step_km=50.0)

    assert bounds["spacingWasAdjusted"] is False
    assert bounds["requestedStepKm"] == 50.0


@pytest.mark.parametrize(
    ("center_lat", "expected_south", "expected_north"),
    [
        (89.9, 88.99562826704289, 89.9),
        (-90.0, -90.0, -89.09562826704289),
    ],
)
def test_build_na_grid_span_mode_follows_the_engine_pole_rules(center_lat, expected_south, expected_north):
    # Issue #64 (61-G): the N/A grid must match the engine's span grid at a pole
    # (generate_grid_arrays gives 5 rows x 8 distinct meridians for these inputs).
    user = "na-grid-pole-test"
    sp.get_user_state(user).coverage_aoi = None

    points, bounds = sp.build_na_grid(center_lat, 0.0, 25.0, radius_km=100.0, user_id=user)

    lats = [p["lat"] for p in points]
    lons = [p["lon"] for p in points]
    assert all(-90.0 <= lat <= 90.0 for lat in lats)
    assert all(-180.0 <= lon <= 180.0 for lon in lons)
    assert (bounds["latSteps"], bounds["lonSteps"]) == (5, 8)
    assert len(points) == bounds["latSteps"] * bounds["lonSteps"]
    assert len({(round(lat, 9), round(lon, 9)) for lat, lon in zip(lats, lons)}) == len(points)
    assert bounds["south"] == pytest.approx(expected_south)
    assert bounds["north"] == pytest.approx(expected_north)
    assert -180.0 <= bounds["west"] <= bounds["east"] <= 180.0


@pytest.mark.parametrize("center_lat", [30.0, -30.0])
def test_build_na_grid_keeps_the_centre_when_every_row_crosses_a_pole(center_lat):
    user = "na-grid-fallback-test"
    sp.get_user_state(user).coverage_aoi = None

    points, bounds = sp.build_na_grid(center_lat, 0.0, 30000.0, radius_km=15000.0, user_id=user)

    assert points
    assert all(p["lat"] == center_lat for p in points)
    assert bounds["latSteps"] == 1
    assert bounds["south"] == bounds["north"] == center_lat


@pytest.mark.parametrize("present", [True, False])
def test_live_replay_forwarder_preserves_the_schema_and_its_absence(present):
    # CR-08 / GA-012: live replay is a forwarding path. It copies the five schema fields
    # when the source has them and never materialises them when it does not (GA-016).
    bounds = (
        dict(CURRENT, requestedStepKm=25.0, spacingWasAdjusted=False)
        if present
        else {"minLon": 0.0, "minLat": 0.0, "maxLon": 1.0, "maxLat": 1.0, "latSteps": 5, "lonSteps": 5}
    )

    forwarded = sp._forward_live_bounds(bounds)

    assert (forwarded["west"], forwarded["south"], forwarded["east"], forwarded["north"]) == (0.0, 0.0, 1.0, 1.0)
    if present:
        for key in sp.BOUNDS_SCHEMA_KEYS:
            assert forwarded[key] == bounds[key]
    else:
        assert not set(sp.BOUNDS_SCHEMA_KEYS) & set(forwarded)


def test_live_replay_uses_the_forwarder():
    tree = ast.parse(inspect.getsource(sp))
    uses = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_forward_live_bounds"
    ]
    assert len(uses) == 1


def test_aoi_request_falls_back_to_the_effective_step_only_when_unrecorded():
    assert sp._aoi_requested_step_km(SimpleNamespace(coverage_aoi={"requested_step_km": 0.1}), 0.25) == 0.1
    assert sp._aoi_requested_step_km(SimpleNamespace(coverage_aoi=None), 0.25) == 0.25
