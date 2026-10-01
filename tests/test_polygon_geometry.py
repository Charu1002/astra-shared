"""Unit tests for polygon_geometry.py — one case per validation rule in the
Polygon-Based Coverage Prediction functional spec."""

from __future__ import annotations

import pytest
from shapely.geometry import Point, Polygon

from polygon_geometry import (
    aggregate_polygon_stats,
    area_km2,
    area_km2_multipart,
    area_km2_with_holes,
    buffered_multipart_shape,
    clip_against_existing,
    coarsen_polygons_to_budget,
    dedupe_polygon_filename_stem,
    dedupe_polygon_name,
    estimate_point_count,
    filter_points_to_shape,
    find_all_overlapping_polygon_ids,
    find_overlapping_polygon,
    fix_winding_order,
    fix_winding_order_multipart,
    is_safe_polygon_filename_component,
    MAX_GRANULARITY_KM,
    MIN_POLYGON_AREA_KM2,
    refine_for_min_points,
    repair_self_intersecting_ring,
    repair_self_intersections_multipart,
    sanitize_polygon_filename_stem,
    suggest_grid_granularity_km,
    validate_multipart_polygon,
    validate_polygon_geometry,
    validate_polygon_name,
)

# A small valid square near Bengaluru, ~1.2 km x 1.2 km, ring pre-closed.
VALID_SQUARE = [
    (77.5, 12.9),
    (77.6, 12.9),
    (77.6, 13.0),
    (77.5, 13.0),
    (77.5, 12.9),
]


class TestValidPolygon:
    def test_valid_square_passes(self):
        assert validate_polygon_geometry(VALID_SQUARE) == []

    def test_valid_triangle_passes(self):
        triangle = [(77.5, 12.9), (77.6, 12.9), (77.55, 13.0), (77.5, 12.9)]
        assert validate_polygon_geometry(triangle) == []


class TestMinVertices:
    def test_two_vertices_rejected(self):
        errors = validate_polygon_geometry([(77.5, 12.9), (77.6, 12.9)])
        assert errors == ["A polygon must contain at least three vertices before it can be saved."]

    def test_empty_rejected(self):
        errors = validate_polygon_geometry([])
        assert len(errors) == 1
        assert "three vertices" in errors[0]


class TestRingClosure:
    def test_unclosed_ring_draw_message(self):
        unclosed = VALID_SQUARE[:-1]  # drop the closing vertex
        errors = validate_polygon_geometry(unclosed, is_import=False)
        assert len(errors) == 1
        assert "not closed" in errors[0]
        assert "Double-click" in errors[0]

    def test_unclosed_ring_import_message(self):
        unclosed = VALID_SQUARE[:-1]
        errors = validate_polygon_geometry(unclosed, is_import=True)
        assert len(errors) == 1
        assert "not closed" in errors[0]
        assert "importing the file" in errors[0]


class TestSelfIntersection:
    def test_bowtie_rejected(self):
        # Classic self-intersecting "bowtie" ring.
        bowtie = [(0.0, 0.0), (1.0, 1.0), (1.0, 0.0), (0.0, 1.0), (0.0, 0.0)]
        errors = validate_polygon_geometry(bowtie, is_import=False)
        assert len(errors) == 1
        assert "self-intersecting" in errors[0]

    def test_bowtie_import_message(self):
        bowtie = [(0.0, 0.0), (1.0, 1.0), (1.0, 0.0), (0.0, 1.0), (0.0, 0.0)]
        errors = validate_polygon_geometry(bowtie, is_import=True)
        assert len(errors) == 1
        assert "self-intersecting" in errors[0]
        assert "import the file again" in errors[0]


class TestCoordinateRange:
    def test_invalid_latitude_rejected(self):
        bad = [(77.5, 95.0), (77.6, 12.9), (77.55, 13.0), (77.5, 95.0)]
        errors = validate_polygon_geometry(bad, is_import=False)
        assert len(errors) == 1
        assert "invalid geographic coordinates" in errors[0]

    def test_invalid_longitude_rejected(self):
        bad = [(200.0, 12.9), (77.6, 12.9), (77.55, 13.0), (200.0, 12.9)]
        errors = validate_polygon_geometry(bad, is_import=False)
        assert len(errors) == 1


class TestAntimeridian:
    def test_crossing_antimeridian_rejected(self):
        crossing = [(179.0, 10.0), (-179.0, 10.0), (-179.0, 11.0), (179.0, 10.0)]
        errors = validate_polygon_geometry(crossing, is_import=False)
        assert len(errors) == 1
        assert "International Date Line" in errors[0]


class TestPoleEnclosure:
    def test_touching_north_pole_rejected(self):
        near_pole = [(0.0, 89.95), (10.0, 89.95), (10.0, 89.97), (0.0, 89.95)]
        errors = validate_polygon_geometry(near_pole, is_import=False)
        assert len(errors) == 1
        assert "polar" in errors[0]

    def test_touching_south_pole_rejected(self):
        near_pole = [(0.0, -89.95), (10.0, -89.95), (10.0, -89.97), (0.0, -89.95)]
        errors = validate_polygon_geometry(near_pole, is_import=False)
        assert len(errors) == 1
        assert "polar" in errors[0]


class TestDegenerateGeometry:
    def test_collinear_backtracking_ring_rejected_as_self_intersecting(self):
        # All points collinear, ring goes forward then doubles back over itself ->
        # this is a self-overlapping ring (correctly caught by the self-intersection
        # check, which runs before the generic invalid-geometry check) rather than
        # a distinct "invalid geometry" case.
        degenerate = [(0.0, 0.0), (1.0, 0.0), (2.0, 0.0), (0.0, 0.0)]
        errors = validate_polygon_geometry(degenerate, is_import=False)
        assert len(errors) == 1
        assert "self-intersecting" in errors[0]

    def test_repeated_single_point_rejected(self):
        # A ring where every vertex is the same point is simple (no self-crossing)
        # but has zero area -> exercises the generic invalid-geometry / zero-area path.
        degenerate = [(10.0, 10.0), (10.0, 10.0), (10.0, 10.0), (10.0, 10.0)]
        errors = validate_polygon_geometry(degenerate, is_import=False)
        assert len(errors) == 1
        assert "Invalid polygon geometry" in errors[0]


class TestAreaKm2:
    def test_area_is_positive_and_reasonable(self):
        # ~0.1deg x 0.1deg near the equator-ish latitude ~13N is roughly (11km * 12km) ~ 130km2
        km2 = area_km2(VALID_SQUARE)
        assert 50 < km2 < 250

    def test_area_zero_for_degenerate(self):
        degenerate = [(0.0, 0.0), (1.0, 0.0), (2.0, 0.0), (0.0, 0.0)]
        assert area_km2(degenerate) == pytest.approx(0.0, abs=1e-6)


class TestMinArea:
    """MIN_POLYGON_AREA_KM2 = 1.0 km^2 (confirmed by veeresh)."""

    def test_polygon_smaller_than_min_area_rejected(self):
        tiny = [
            (77.500, 12.900),
            (77.503, 12.900),
            (77.503, 12.903),
            (77.500, 12.903),
            (77.500, 12.900),
        ]
        assert area_km2(tiny) < 1.0  # sanity-check the fixture is actually below threshold
        errors = validate_polygon_geometry(tiny)
        assert errors == ["The selected polygon is too small for coverage analysis. Please draw a larger polygon."]

    def test_polygon_at_or_above_min_area_passes(self):
        assert area_km2(VALID_SQUARE) >= 1.0
        assert validate_polygon_geometry(VALID_SQUARE) == []


class TestWindingOrder:
    def test_clockwise_ring_is_corrected(self):
        # VALID_SQUARE as written is counter-clockwise; reverse it to force clockwise.
        clockwise = list(reversed(VALID_SQUARE))
        corrected, was_corrected = fix_winding_order(clockwise)
        assert was_corrected is True
        # Re-validated corrected ring should itself be a normal, valid ring.
        assert len(corrected) >= 4

    def test_ccw_ring_not_flagged_as_corrected(self):
        corrected, was_corrected = fix_winding_order(VALID_SQUARE)
        assert was_corrected is False


class TestGranularitySuggestion:
    @pytest.mark.parametrize(
        "area,expected_step",
        [
            (5.0, 0.25),
            (9.99, 0.25),
            (10.0, 0.5),
            (50.0, 0.5),
            (100.0, 1.0),
            (300.0, 1.0),
            (500.0, 2.0),
            (2500.0, 2.0),
            (5000.0, 5.0),
            (15000.0, 5.0),
            (20000.0, 10.0),
            (50000.0, 10.0),
        ],
    )
    def test_table_boundaries(self, area, expected_step):
        assert suggest_grid_granularity_km(area) == expected_step


class TestPointEstimateAndRefinement:
    def test_estimate_point_count_scales_with_area(self):
        small_bbox = (77.50, 12.90, 77.51, 12.91)
        large_bbox = (77.0, 12.0, 78.0, 13.0)
        small = estimate_point_count(small_bbox, 1.0, 12.9)
        large = estimate_point_count(large_bbox, 1.0, 12.9)
        assert large > small

    def test_refine_for_min_points_reaches_target(self):
        tiny_bbox = (77.500, 12.900, 77.505, 12.905)  # ~500m x 500m
        coarse_step = 25.0  # way too coarse for a 500m polygon
        refined_step = refine_for_min_points(tiny_bbox, coarse_step, 12.9, min_points=3)
        assert refined_step < coarse_step
        assert estimate_point_count(tiny_bbox, refined_step, 12.9) >= 3


class TestSamplingBudget:
    def test_under_budget_unchanged(self):
        polygons = [{"bbox": (77.5, 12.9, 77.6, 13.0), "step_km": 5.0, "center_lat": 12.95, "id": "a"}]
        out = coarsen_polygons_to_budget(polygons, max_total_points=20000)
        assert out[0]["step_km"] == 5.0

    def test_over_budget_scaled_proportionally(self):
        polygons = [
            {"bbox": (77.0, 12.0, 78.0, 13.0), "step_km": 0.1, "center_lat": 12.5, "id": "a"},
            {"bbox": (78.0, 12.0, 79.0, 13.0), "step_km": 0.1, "center_lat": 12.5, "id": "b"},
        ]
        original_total = sum(
            estimate_point_count(p["bbox"], p["step_km"], p["center_lat"]) for p in polygons
        )
        assert original_total > 20000  # sanity check the fixture actually exceeds budget

        messages = []
        out = coarsen_polygons_to_budget(polygons, max_total_points=20000, progress_callback=messages.append)

        new_total = sum(estimate_point_count(p["bbox"], p["step_km"], p["center_lat"]) for p in out)
        assert new_total <= original_total
        assert out[0]["step_km"] > polygons[0]["step_km"]
        assert out[1]["step_km"] > polygons[1]["step_km"]
        assert len(messages) == 1
        assert "exceeds limit" in messages[0]

    def test_does_not_mutate_input(self):
        polygons = [{"bbox": (77.0, 12.0, 78.0, 13.0), "step_km": 0.1, "center_lat": 12.5, "id": "a"}]
        original_step = polygons[0]["step_km"]
        coarsen_polygons_to_budget(polygons, max_total_points=1)
        assert polygons[0]["step_km"] == original_step

    def test_scaled_step_is_clamped_at_max_granularity(self):
        # V2-04 fix (2026-08-10): a scale factor large enough to otherwise
        # push step_km well past MAX_GRANULARITY_KM (25 km) must be clamped,
        # matching the same ceiling already enforced when a user manually
        # sets granularity_km.
        polygons = [{"bbox": (77.0, 12.0, 78.0, 13.0), "step_km": 0.1, "center_lat": 12.5, "id": "a"}]
        messages = []
        out = coarsen_polygons_to_budget(polygons, max_total_points=1, progress_callback=messages.append)

        assert out[0]["step_km"] == MAX_GRANULARITY_KM
        assert len(messages) == 1
        assert f"{MAX_GRANULARITY_KM:.0f} km maximum" in messages[0]
        assert "still above" in messages[0]  # budget honestly reported as not fully met


class TestAggregatePolygonStats:
    """H4: the aggregate must be area-weighted, not sample-count-weighted —
    two equal-area polygons contribute equally to the combined coverage_percent
    /mean_rx_dbm regardless of how many sample points each happens to have
    (i.e. regardless of their granularity_km)."""

    def test_area_weighting_corrects_sample_count_bias(self):
        # Equal areas, wildly different sample counts (as if drawn at very
        # different granularity_km) and different coverage. A naive
        # concatenated-sample average would land near B's own numbers
        # (~79.4% coverage, ~-80.02 dBm) since B has 100x more points — the
        # area-weighted result must land at the exact midpoint instead, since
        # both polygons are the same size.
        polygon_a = {
            "area_km2": 100.0,
            "total_points": 10,
            "valid_rx": [-90.0] * 2,  # 20% coverage, mean -90 dBm
        }
        polygon_b = {
            "area_km2": 100.0,
            "total_points": 1000,
            "valid_rx": [-80.0] * 800,  # 80% coverage, mean -80 dBm
        }
        result = aggregate_polygon_stats([polygon_a, polygon_b])

        assert result["coverage_percent"] == pytest.approx(50.0)
        assert result["mean_rx_dbm"] == pytest.approx(-85.0)
        assert result["total_points"] == 1010  # unweighted — total sample count across both
        assert result["polygon_count"] == 2

    def test_weighting_follows_actual_area_proportion(self):
        # Different areas (10x), same coverage characteristics per polygon —
        # the larger polygon's own numbers should dominate the combined
        # result proportionally to its area share (10:1), not equally (which
        # would be the bug: two polygons "counting the same" regardless of size).
        small = {"area_km2": 10.0, "total_points": 100, "valid_rx": [-100.0] * 100}  # 100% cov, -100 dBm
        large = {"area_km2": 100.0, "total_points": 100, "valid_rx": [-70.0] * 100}  # 100% cov, -70 dBm
        result = aggregate_polygon_stats([small, large])

        # coverage_percent is 100% either way (both fully covered) — check the
        # rx weighting instead, where the two polygons actually differ.
        expected_mean_rx = (10.0 * -100.0 + 100.0 * -70.0) / (10.0 + 100.0)
        assert result["mean_rx_dbm"] == pytest.approx(expected_mean_rx)
        assert result["mean_rx_dbm"] < -70.0  # pulled toward -70 (the 10x-larger polygon), not the midpoint -85

    def test_zero_coverage_polygon_pulls_down_coverage_percent_but_excluded_from_mean_rx(self):
        has_coverage = {"area_km2": 50.0, "total_points": 100, "valid_rx": [-90.0] * 100}
        no_coverage = {"area_km2": 50.0, "total_points": 100, "valid_rx": []}  # samples exist, none valid
        result = aggregate_polygon_stats([has_coverage, no_coverage])

        assert result["coverage_percent"] == pytest.approx(50.0)  # equal-area 100% and 0% -> 50%
        assert result["mean_rx_dbm"] == pytest.approx(-90.0)  # the zero-coverage polygon contributes nothing to average

    def test_mean_rx_none_when_no_polygon_has_any_valid_points(self):
        result = aggregate_polygon_stats(
            [{"area_km2": 10.0, "total_points": 5, "valid_rx": []}, {"area_km2": 20.0, "total_points": 5, "valid_rx": []}]
        )
        assert result["mean_rx_dbm"] is None
        assert result["coverage_percent"] == pytest.approx(0.0)

    def test_coverage_percent_zero_not_none_when_no_points_anywhere(self):
        # coverage-viewer.js only guards coverage_percent against `undefined`,
        # not `null` — this must never regress to returning None.
        result = aggregate_polygon_stats([{"area_km2": 10.0, "total_points": 0, "valid_rx": []}])
        assert result["coverage_percent"] == 0.0
        assert result["coverage_percent"] is not None

    def test_empty_input(self):
        result = aggregate_polygon_stats([])
        assert result == {
            "total_points": 0,
            "polygon_count": 0,
            "coverage_percent": 0.0,
            "mean_rx_dbm": None,
            "per_polygon": [],
        }

    def test_per_polygon_breakdown(self):
        result = aggregate_polygon_stats(
            [{"area_km2": 25.0, "total_points": 4, "valid_rx": [-100.0, -100.0]}]
        )
        assert result["per_polygon"] == [
            {"area_km2": 25.0, "total_points": 4, "coverage_percent": pytest.approx(50.0), "mean_rx_dbm": pytest.approx(-100.0)}
        ]


class TestPolygonOverlap:
    # "parts" contract: list of ring-groups, one per polygon part; each
    # ring-group is [outer_ring, hole_ring, ...]. None of these have holes,
    # so every ring-group here is a single-ring list.
    SQUARE_A = [[[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), (0.0, 0.0)]]]
    # Overlaps SQUARE_A (shares the [0.5,1.0] x [0.5,1.0] corner).
    SQUARE_B_OVERLAPPING = [[[(0.5, 0.5), (1.5, 0.5), (1.5, 1.5), (0.5, 1.5), (0.5, 0.5)]]]
    # Touches SQUARE_A only along the edge x=1.0 — zero-area intersection, not an overlap.
    SQUARE_C_TOUCHING = [[[(1.0, 0.0), (2.0, 0.0), (2.0, 1.0), (1.0, 1.0), (1.0, 0.0)]]]
    # Nowhere near SQUARE_A.
    SQUARE_D_FAR = [[[(10.0, 10.0), (11.0, 10.0), (11.0, 11.0), (10.0, 11.0), (10.0, 10.0)]]]

    def test_no_existing_polygons_no_overlap(self):
        assert find_overlapping_polygon(self.SQUARE_A, []) is None

    def test_detects_overlap(self):
        result = find_overlapping_polygon(self.SQUARE_B_OVERLAPPING, [("Existing_A", self.SQUARE_A)])
        assert result == "Existing_A"

    def test_touching_edge_is_not_overlap(self):
        result = find_overlapping_polygon(self.SQUARE_C_TOUCHING, [("Existing_A", self.SQUARE_A)])
        assert result is None

    def test_far_apart_no_overlap(self):
        result = find_overlapping_polygon(self.SQUARE_D_FAR, [("Existing_A", self.SQUARE_A)])
        assert result is None

    def test_checks_multiple_existing_returns_first_match(self):
        result = find_overlapping_polygon(
            self.SQUARE_B_OVERLAPPING,
            [("Far_One", self.SQUARE_D_FAR), ("Existing_A", self.SQUARE_A)],
        )
        assert result == "Existing_A"

    def test_full_containment_is_overlap(self):
        tiny_inside_a = [[[(0.2, 0.2), (0.3, 0.2), (0.3, 0.3), (0.2, 0.3), (0.2, 0.2)]]]
        result = find_overlapping_polygon(tiny_inside_a, [("Existing_A", self.SQUARE_A)])
        assert result == "Existing_A"

    def test_point_inside_a_hole_is_not_overlap(self):
        # A small square entirely within SQUARE_A's hole must NOT be flagged as
        # overlapping — the hole is excluded area, same as being outside the
        # polygon entirely.
        square_a_with_hole = [[
            (0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), (0.0, 0.0),
        ], [
            (0.4, 0.4), (0.4, 0.6), (0.6, 0.6), (0.6, 0.4), (0.4, 0.4),  # hole, CW
        ]]
        inside_hole = [[[(0.45, 0.45), (0.55, 0.45), (0.55, 0.55), (0.45, 0.55), (0.45, 0.45)]]]
        result = find_overlapping_polygon(inside_hole, [("Existing_A", [square_a_with_hole])])
        assert result is None

    def test_point_outside_hole_but_inside_outer_is_overlap(self):
        square_a_with_hole = [[
            (0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), (0.0, 0.0),
        ], [
            (0.4, 0.4), (0.4, 0.6), (0.6, 0.6), (0.6, 0.4), (0.4, 0.4),  # hole, CW
        ]]
        outside_hole_inside_outer = [[[(0.05, 0.05), (0.15, 0.05), (0.15, 0.15), (0.05, 0.15), (0.05, 0.05)]]]
        result = find_overlapping_polygon(outside_hole_inside_outer, [("Existing_A", [square_a_with_hole])])
        assert result == "Existing_A"


class TestFindAllOverlappingPolygonIds:
    """H8 (warn-only reclaim-on-delete): unlike find_overlapping_polygon()
    (first match only, for an error/warning message), this returns EVERY
    overlapping polygon's id, since all of them need to be recorded for the
    later delete-time warning, not just one."""

    SQUARE_A = [[[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), (0.0, 0.0)]]]
    SQUARE_B_OVERLAPPING = [[[(0.5, 0.5), (1.5, 0.5), (1.5, 1.5), (0.5, 1.5), (0.5, 0.5)]]]
    SQUARE_D_FAR = [[[(10.0, 10.0), (11.0, 10.0), (11.0, 11.0), (10.0, 11.0), (10.0, 10.0)]]]

    def test_no_overlap_returns_empty_list(self):
        assert find_all_overlapping_polygon_ids(self.SQUARE_D_FAR, [("id-a", self.SQUARE_A)]) == []

    def test_no_existing_polygons_returns_empty_list(self):
        assert find_all_overlapping_polygon_ids(self.SQUARE_A, []) == []

    def test_returns_every_overlapping_id_not_just_first(self):
        # A candidate spanning both A and D's corners overlaps both.
        spanning = [[[(0.5, 0.5), (10.5, 0.5), (10.5, 10.5), (0.5, 10.5), (0.5, 0.5)]]]
        result = find_all_overlapping_polygon_ids(
            spanning, [("id-a", self.SQUARE_A), ("id-far", self.SQUARE_D_FAR), ("id-b", self.SQUARE_B_OVERLAPPING)]
        )
        assert set(result) == {"id-a", "id-far", "id-b"}

    def test_touching_edge_not_included(self):
        touching = [[[(1.0, 0.0), (2.0, 0.0), (2.0, 1.0), (1.0, 1.0), (1.0, 0.0)]]]
        assert find_all_overlapping_polygon_ids(touching, [("id-a", self.SQUARE_A)]) == []


class TestClipAgainstExisting:
    """C1/H4: warn-and-allow overlap via "first-saved wins" clipping —
    clip_against_existing() trims a candidate against every other saved
    polygon's shape rather than rejecting on any overlap."""

    SQUARE_A = [[[(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), (0.0, 0.0)]]]
    # Overlaps SQUARE_A's [0.5,1.0] x [0.5,1.0] corner.
    SQUARE_B_OVERLAPPING = [[[(0.5, 0.5), (1.5, 0.5), (1.5, 1.5), (0.5, 1.5), (0.5, 0.5)]]]
    SQUARE_D_FAR = [[[(10.0, 10.0), (11.0, 10.0), (11.0, 11.0), (10.0, 11.0), (10.0, 10.0)]]]

    def test_disjoint_candidate_returned_unchanged(self):
        # Geometrically unchanged — shapely's difference() may still
        # re-parameterize the ring (different starting vertex), so compare
        # shapes rather than exact coordinate-list equality.
        result = clip_against_existing(self.SQUARE_D_FAR, [self.SQUARE_A])
        assert result is not None
        assert Polygon(result[0][0]).equals(Polygon(self.SQUARE_D_FAR[0][0]))

    def test_no_existing_polygons_returned_unchanged(self):
        result = clip_against_existing(self.SQUARE_A, [])
        assert result == self.SQUARE_A

    def test_partial_overlap_trims_shared_corner(self):
        clipped = clip_against_existing(self.SQUARE_B_OVERLAPPING, [self.SQUARE_A])
        assert clipped is not None
        shape = Polygon(clipped[0][0])
        # The shared corner with SQUARE_A must be gone...
        assert shape.contains(Point(0.6, 0.6)) is False
        # ...but SQUARE_B's own non-overlapping far corner must remain.
        assert shape.contains(Point(1.4, 1.4)) is True
        # Clipping must not touch the existing polygon's own area accounting —
        # this function only ever computes the *candidate's* remainder.
        assert area_km2_multipart(clipped) < area_km2_multipart(self.SQUARE_B_OVERLAPPING)

    def test_full_containment_returns_none(self):
        tiny_inside_a = [[[(0.2, 0.2), (0.3, 0.2), (0.3, 0.3), (0.2, 0.3), (0.2, 0.2)]]]
        assert clip_against_existing(tiny_inside_a, [self.SQUARE_A]) is None

    def test_exact_duplicate_returns_none(self):
        assert clip_against_existing(self.SQUARE_A, [self.SQUARE_A]) is None

    def test_invalid_difference_result_is_repaired_via_make_valid(self, monkeypatch):
        # C1-f: shapely's difference() can occasionally leave a borderline-
        # invalid result (e.g. a self-touching "bowtie") even from two valid
        # inputs — a real GEOS floating-point edge case that's impractical to
        # construct deterministically from plain coordinates, so this
        # simulates it directly via monkeypatch to confirm
        # clip_against_existing() repairs it via make_valid() before
        # returning, rather than passing through invalid/degenerate parts
        # (which would then hard-fail the caller's re-validation step over an
        # artifact of the cut itself, not the underlying shape).
        bowtie = Polygon([(0.0, 0.0), (2.0, 2.0), (2.0, 0.0), (0.0, 2.0), (0.0, 0.0)])
        assert bowtie.is_valid is False  # sanity check on the fixture itself

        monkeypatch.setattr(Polygon, "difference", lambda self, other: bowtie)

        clipped = clip_against_existing(self.SQUARE_B_OVERLAPPING, [self.SQUARE_A])

        assert clipped is not None
        for part in clipped:
            assert Polygon(part[0], part[1:]).is_valid
        assert validate_multipart_polygon(clipped, is_import=False) == []

    def test_clip_can_split_candidate_into_multiple_parts(self):
        # A candidate straddling SQUARE_A with SQUARE_A cutting through its
        # middle — clipping must be able to leave two disjoint remainders.
        strip = [[[(-0.5, 0.4), (1.5, 0.4), (1.5, 0.6), (-0.5, 0.6), (-0.5, 0.4)]]]
        clipped = clip_against_existing(strip, [self.SQUARE_A])
        assert clipped is not None
        assert len(clipped) == 2
        shapes = [Polygon(part[0]) for part in clipped]
        assert any(s.contains(Point(-0.25, 0.5)) for s in shapes)
        assert any(s.contains(Point(1.25, 0.5)) for s in shapes)
        # Neither remaining piece may dip back into SQUARE_A's own territory.
        assert all(not s.contains(Point(0.5, 0.5)) for s in shapes)

    def test_clips_against_the_union_of_several_existing_polygons(self):
        # Two separate existing polygons each cut off one corner of the candidate.
        corner_a = [[[(0.0, 0.0), (0.5, 0.0), (0.5, 0.5), (0.0, 0.5), (0.0, 0.0)]]]
        corner_b = [[[(1.5, 1.5), (2.0, 1.5), (2.0, 2.0), (1.5, 2.0), (1.5, 1.5)]]]
        candidate = [[[(0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0), (0.0, 0.0)]]]
        clipped = clip_against_existing(candidate, [corner_a, corner_b])
        assert clipped is not None
        shape = Polygon(clipped[0][0]) if len(clipped) == 1 else None
        # Regardless of how many parts the remainder is split into, neither
        # existing polygon's own territory may be part of it.
        shapes = [Polygon(part[0]) for part in clipped]
        assert all(not s.contains(Point(0.25, 0.25)) for s in shapes)
        assert all(not s.contains(Point(1.75, 1.75)) for s in shapes)
        assert any(s.contains(Point(1.0, 1.0)) for s in shapes)


class TestFilterPointsToShape:
    """C1/H4 prerequisite: build_coverage_grid()/build_na_grid() sample a
    rectangular bbox, so aggregate stats/CSV need real point-in-polygon
    filtering to avoid counting bbox-corner points outside the drawn shape
    (and, once overlap is clipped, to avoid re-sampling a neighbor's area)."""

    TRIANGLE = [[[(0.0, 0.0), (2.0, 0.0), (0.0, 2.0), (0.0, 0.0)]]]

    def test_keeps_only_points_inside_the_shape(self):
        points = [
            {"lat": 0.5, "lon": 0.5},  # inside the triangle
            {"lat": 1.9, "lon": 1.9},  # inside the triangle's bbox, outside the hypotenuse
        ]
        result = filter_points_to_shape(points, self.TRIANGLE)
        assert result == [points[0]]

    def test_empty_input_returns_empty(self):
        assert filter_points_to_shape([], self.TRIANGLE) == []

    def test_preserves_point_dict_identity(self):
        # Callers rely on the surviving points being the *same* dicts (already
        # tagged with polygon_id/polygon_name), not copies.
        pt = {"lat": 0.5, "lon": 0.5, "polygon_id": "abc"}
        result = filter_points_to_shape([pt], self.TRIANGLE)
        assert result[0] is pt

    def test_degenerate_shape_passes_points_through_unfiltered(self):
        points = [{"lat": 99.0, "lon": 99.0}]
        assert filter_points_to_shape(points, [[[]]]) == points

    def test_missing_lat_lon_is_dropped_not_passed_through(self):
        # N13: the docstring used to (incorrectly) claim a point missing
        # "lon"/"lat" passes through unfiltered -- it actually becomes NaN
        # via .get()/np.array(dtype=float), and contains_xy() treats NaN as
        # outside every shape, so it's silently dropped like any other
        # genuinely-outside point. Documents the REAL behavior with a test,
        # rather than leaving the code and docstring disagreeing.
        points = [{"lat": 0.5, "lon": 0.5}, {"lat": 0.5}]  # second point has no "lon"
        result = filter_points_to_shape(points, self.TRIANGLE)
        assert result == [points[0]]

    def test_buffered_multipart_shape_reused_gives_same_result(self):
        # N12: passing a pre-built shape (buffered_multipart_shape(parts))
        # must filter identically to building it fresh from parts every call.
        points = [{"lat": 0.5, "lon": 0.5}, {"lat": 1.9, "lon": 1.9}]
        fresh = filter_points_to_shape(points, self.TRIANGLE)
        shape = buffered_multipart_shape(self.TRIANGLE)
        reused = filter_points_to_shape(points, self.TRIANGLE, shape=shape)
        assert reused == fresh == [points[0]]

    def test_buffered_multipart_shape_none_for_degenerate_parts(self):
        assert buffered_multipart_shape([[[]]]) is None

    def test_a_geometry_error_fails_open_instead_of_raising(self, monkeypatch):
        # N13: unlike CR-08's guarded difference()/unary_union() elsewhere in
        # this module, this path was unguarded -- a pathological-but-valid
        # geometry raising a GEOS error would 500 the whole request over a
        # stats/CSV filtering step. Mocks contains_xy to simulate that,
        # since provoking a genuine GEOS error from real coordinates isn't
        # reliably reproducible (shapely's buffer()/make_valid() are robust).
        import polygon_geometry as pg

        def _boom(*args, **kwargs):
            raise RuntimeError("simulated GEOS error")

        monkeypatch.setattr(pg, "contains_xy", _boom)
        points = [{"lat": 0.5, "lon": 0.5}]
        assert filter_points_to_shape(points, self.TRIANGLE) == points


class TestInteriorRings:
    """H3: interior rings (holes) must be preserved, validated, and accounted
    for in area — not silently dropped on import."""

    # ~1deg x 1deg outer square (CCW), with a ~0.2deg x 0.2deg hole (CW) cut
    # out of its center.
    OUTER = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), (0.0, 0.0)]
    HOLE = [(0.4, 0.4), (0.4, 0.6), (0.6, 0.6), (0.6, 0.4), (0.4, 0.4)]

    def test_area_km2_with_holes_subtracts_hole_area(self):
        solid_area = area_km2_with_holes([self.OUTER])
        with_hole_area = area_km2_with_holes([self.OUTER, self.HOLE])
        assert with_hole_area < solid_area
        # Hole is roughly (0.2/1.0)^2 = 4% of the outer square's area.
        assert with_hole_area == pytest.approx(solid_area * 0.96, rel=0.05)

    def test_area_km2_with_holes_no_holes_matches_area_km2(self):
        assert area_km2_with_holes([self.OUTER]) == pytest.approx(area_km2(self.OUTER))

    def test_area_km2_multipart_sums_per_part_hole_adjusted_area(self):
        other_part = [(2.0, 0.0), (2.1, 0.0), (2.1, 0.1), (2.0, 0.1), (2.0, 0.0)]
        total = area_km2_multipart([[self.OUTER, self.HOLE], [other_part]])
        expected = area_km2_with_holes([self.OUTER, self.HOLE]) + area_km2_with_holes([other_part])
        assert total == pytest.approx(expected)

    def test_validate_multipart_polygon_rejects_malformed_hole(self):
        bad_hole = [(0.4, 0.4), (0.5, 0.5)]  # only 2 vertices
        errors = validate_multipart_polygon([[self.OUTER, bad_hole]], is_import=True)
        assert errors  # the malformed hole ring must fail, not be silently ignored

    def test_validate_multipart_polygon_accepts_valid_hole(self):
        errors = validate_multipart_polygon([[self.OUTER, self.HOLE]], is_import=True)
        assert errors == []

    # N2 (CR-02 topology rejection): the test above uses a ~493 km^2 hole,
    # well above MIN_POLYGON_AREA_KM2 (1.0), so it never actually exercises
    # the "a sub-threshold hole must NOT be rejected" fix -- only that some
    # large, unremarkable hole is accepted. And nothing here previously
    # covered genuinely invalid topology (hole outside its own shell,
    # overlapping holes, overlapping MultiPolygon parts) at all -- these
    # close both gaps.

    # A ~0.22 km x 0.22 km hole (~0.05 km^2), entirely below
    # MIN_POLYGON_AREA_KM2, positioned inside OUTER.
    TINY_HOLE = [(0.499, 0.499), (0.499, 0.501), (0.501, 0.501), (0.501, 0.499), (0.499, 0.499)]

    def test_validate_multipart_polygon_accepts_hole_under_area_threshold(self):
        assert area_km2(self.TINY_HOLE) < MIN_POLYGON_AREA_KM2
        errors = validate_multipart_polygon([[self.OUTER, self.TINY_HOLE]], is_import=True, check_area=True)
        assert errors == []

    def test_validate_multipart_polygon_rejects_hole_outside_shell(self):
        # Same shape/winding as self.HOLE, translated well clear of OUTER
        # (which only spans 0..1 on both axes) -- topologically, an interior
        # ring that isn't inside its exterior ring is invalid.
        hole_outside = [(2.4, 2.4), (2.4, 2.6), (2.6, 2.6), (2.6, 2.4), (2.4, 2.4)]
        errors = validate_multipart_polygon([[self.OUTER, hole_outside]], is_import=True)
        assert errors == ["Invalid polygon geometry detected. Please redraw the polygon."]

    def test_validate_multipart_polygon_rejects_overlapping_holes(self):
        overlapping_hole = [(0.5, 0.5), (0.5, 0.7), (0.7, 0.7), (0.7, 0.5), (0.5, 0.5)]
        errors = validate_multipart_polygon([[self.OUTER, self.HOLE, overlapping_hole]], is_import=True)
        assert errors == ["Invalid polygon geometry detected. Please redraw the polygon."]

    def test_validate_multipart_polygon_rejects_overlapping_parts(self):
        # Two independently-valid simple squares whose interiors overlap --
        # invalid only at the whole-shape (MultiPolygon) level, which is
        # exactly what the whole.is_valid check (added for CR-02/CODE-04)
        # exists to catch.
        overlapping_part = [(0.5, 0.5), (1.5, 0.5), (1.5, 1.5), (0.5, 1.5), (0.5, 0.5)]
        errors = validate_multipart_polygon([[self.OUTER], [overlapping_part]], is_import=True)
        assert errors == ["Invalid polygon geometry detected. Please redraw the polygon."]

    def test_fix_winding_order_multipart_forces_outer_ccw_and_holes_cw(self):
        clockwise_outer = list(reversed(self.OUTER))
        counterclockwise_hole = list(reversed(self.HOLE))  # wrong direction for a hole
        corrected_parts, was_corrected = fix_winding_order_multipart([[clockwise_outer, counterclockwise_hole]])
        assert was_corrected
        corrected_outer, corrected_hole = corrected_parts[0]

        from shapely.geometry import LinearRing

        assert LinearRing(corrected_outer).is_ccw
        assert not LinearRing(corrected_hole).is_ccw

    def test_fix_winding_order_multipart_leaves_correct_winding_alone(self):
        _, was_corrected = fix_winding_order_multipart([[self.OUTER, self.HOLE]])
        assert not was_corrected


class TestSelfIntersectionRepair:
    """Real boundary data (e.g. astra-data/data/boundaries/india/gujarat.geojson,
    karnataka.geojson, punjab.geojson, uttar_pradesh.geojson) has districts with
    a single near-zero-area "spike" self-intersection from shapefile-to-GeoJSON
    coordinate-precision snapping — not a genuinely malformed shape. These
    should be auto-repaired on import, not hard-rejected."""

    # A 10x10 square (area 100) with a tiny spike poking out of one edge and
    # immediately crossing back over itself — mirrors the real data's pattern
    # (a near-duplicate-point "pinch") almost exactly: repairs to a Polygon of
    # essentially the original area plus a negligible discarded LineString.
    SPIKE_SQUARE = [
        (0, 0), (10, 0), (10, 10), (5, 10), (5, 10.001), (5.001, 10), (0, 10), (0, 0),
    ]

    def test_repairs_spike_self_intersection_keeps_original_area(self):
        repaired, was_repaired, discarded_km2 = repair_self_intersecting_ring(self.SPIKE_SQUARE)
        assert was_repaired
        from shapely.geometry import LinearRing, Polygon

        assert LinearRing(repaired).is_simple
        assert Polygon(repaired).area == pytest.approx(100.0, rel=0.01)
        # CODE-05: the shapefile-precision "spike" case discards only a
        # negligible sliver — the whole reason auto-repair (not hard reject)
        # was judged safe for this case.
        assert discarded_km2 == pytest.approx(0.0, abs=0.01)

    def test_leaves_simple_ring_untouched(self):
        repaired, was_repaired, discarded_km2 = repair_self_intersecting_ring(VALID_SQUARE)
        assert not was_repaired
        assert repaired == VALID_SQUARE
        assert discarded_km2 == 0.0

    def test_repairs_bowtie_keeps_larger_piece_and_reports_its_area(self):
        bowtie = [(0, 0), (10, 10), (10, 0), (0, 7), (0, 0)]
        repaired, was_repaired, discarded_km2 = repair_self_intersecting_ring(bowtie)
        assert was_repaired
        from shapely.geometry import LinearRing, Polygon

        assert LinearRing(repaired).is_simple
        assert Polygon(repaired).area > 0
        # CODE-05: unlike the spike case, a bowtie's second lobe is a real,
        # non-negligible piece of geometry — this is exactly the "genuinely
        # multi-lobed self-intersecting ring" case the review flagged as
        # silently losing real data with no indication. Must be reported as
        # a meaningfully positive discard, not rounded away to ~0.
        assert discarded_km2 > 1.0

    def test_multipart_repairs_outer_and_leaves_valid_hole_untouched(self):
        parts = [[self.SPIKE_SQUARE, TestInteriorRings.HOLE]]
        repaired_parts, was_repaired, discarded_km2 = repair_self_intersections_multipart(parts)
        assert was_repaired
        assert discarded_km2 == pytest.approx(0.0, abs=0.01)
        outer, hole = repaired_parts[0]
        assert hole == TestInteriorRings.HOLE  # untouched — it was already simple

        from shapely.geometry import LinearRing

        assert LinearRing(outer).is_simple

    def test_multipart_no_repair_needed_reports_false(self):
        parts = [[VALID_SQUARE]]
        _, was_repaired, discarded_km2 = repair_self_intersections_multipart(parts)
        assert not was_repaired
        assert discarded_km2 == 0.0

    def test_multipart_sums_discarded_area_across_rings(self):
        bowtie = [(0, 0), (10, 10), (10, 0), (0, 7), (0, 0)]
        parts = [[bowtie]]
        _, was_repaired, discarded_km2 = repair_self_intersections_multipart(parts)
        assert was_repaired
        assert discarded_km2 > 1.0


class TestSafeFilenameComponent:
    """GAP-V4-06: is_safe_polygon_filename_component() gates untrusted
    polygon ids (round-tripped through an attacker-controlled config.json,
    see CR-01/CODE-08) before deriving an on-disk "{id}.geojson" path from
    them. Originally a character-class blocklist that closed directory
    traversal but left plenty of Windows-hostile names accepted; now a
    positive allowlist of the exact shape every real polygon id has
    (str(uuid.uuid4())) — anything else is rejected outright, including
    filenames that would have been "safe enough" under the old check."""

    VALID_UUID = "550e8400-e29b-41d4-a716-446655440000"

    def test_accepts_a_real_uuid4(self):
        assert is_safe_polygon_filename_component(self.VALID_UUID) is True

    def test_accepts_uppercase_uuid(self):
        assert is_safe_polygon_filename_component(self.VALID_UUID.upper()) is True

    @pytest.mark.parametrize(
        "value",
        [
            "",
            ".",
            "..",
            "not-a-uuid",
            "../../etc/passwd",
            "..\\..\\windows\\system32",
            "550e8400-e29b-41d4-a716-446655440000/../evil",  # traversal appended to an otherwise-valid uuid
            "550e8400-e29b-41d4-a716-44665544000",  # one hex digit short
            "550e8400-e29b-41d4-a716-4466554400000",  # one hex digit long
            "550e8400_e29b_41d4_a716_446655440000",  # underscores instead of hyphens
        ],
    )
    def test_rejects_non_uuid_shaped_values(self, value):
        assert is_safe_polygon_filename_component(value) is False

    @pytest.mark.parametrize(
        "value",
        [
            "CON",
            "NUL",
            "COM1",
            "LPT1",
            "con",  # Windows reserved names are case-insensitive
        ],
    )
    def test_rejects_windows_reserved_device_names(self, value):
        # None of these are UUID-shaped either, but called out explicitly
        # since they're the specific hazard GAP-V4-06 flagged: on Windows,
        # these resolve to a device regardless of extension, so
        # "CON.geojson" never becomes a real file.
        assert is_safe_polygon_filename_component(value) is False

    @pytest.mark.parametrize(
        "value",
        [
            "550e8400-e29b-41d4-a716-446655440000.",  # trailing dot -- Windows silently strips it
            "550e8400-e29b-41d4-a716-446655440000 ",  # trailing space -- same
            "550e8400-e29b-41d4-a716-446655440000:stream",  # NTFS alternate-data-stream marker
            "550e8400-e29b-41d4-a716-446655440000<",
            "550e8400-e29b-41d4-a716-446655440000>",
            'C"',
            "a|b",
            "a?b",
            "a*b",
        ],
    )
    def test_rejects_windows_hostile_characters_even_with_a_valid_uuid_prefix(self, value):
        assert is_safe_polygon_filename_component(value) is False

    def test_rejects_non_string_input(self):
        assert is_safe_polygon_filename_component(None) is False
        assert is_safe_polygon_filename_component(12345) is False
        assert is_safe_polygon_filename_component(["a"]) is False


class TestValidatePolygonNameFilenameSafety:
    """veeresh (2026-09-30): the saved .geojson file in Current/ is now named
    after the polygon's own (user-typed, for Draw) name -- validate_polygon_
    name() hard-rejects anything sanitize_polygon_filename_stem() wouldn't
    pass through unchanged, so the file always matches what the user typed."""

    def test_accepts_a_plain_name(self):
        assert validate_polygon_name("Bengaluru Region") == []

    def test_accepts_underscores_hyphens_and_parentheses(self):
        assert validate_polygon_name("Region_A-1 (draft)") == []

    @pytest.mark.parametrize("value", ["North/South", "A:B", "Q*Region", "a<b>c", 'Region"1', "a|b", "a?b"])
    def test_rejects_filesystem_unsafe_characters(self, value):
        errors = validate_polygon_name(value)
        assert errors
        assert "letters, digits, spaces, underscores" in errors[0]

    @pytest.mark.parametrize("value", ["CON", "NUL", "COM1", "con", "  CON  ".strip()])
    def test_rejects_reserved_windows_device_names(self, value):
        errors = validate_polygon_name(value)
        assert errors
        assert "reserved system name" in errors[0]


class TestSanitizePolygonFilenameStem:
    """A TOTAL function — every input, including untrusted ones from an
    imported file or a loaded project's config.json, must produce a safe,
    non-empty, allowlisted output rather than ever raising or rejecting."""

    def test_leaves_an_already_safe_name_unchanged(self):
        assert sanitize_polygon_filename_stem("Bengaluru Region") == "Bengaluru Region"

    def test_replaces_unsafe_characters_with_underscore(self):
        assert sanitize_polygon_filename_stem("North/South") == "North_South"

    def test_collapses_runs_of_replaced_characters(self):
        assert sanitize_polygon_filename_stem("A///B") == "A_B"

    def test_strips_trailing_dot_and_space(self):
        # Windows silently strips a trailing dot/space -- "id." collides with "id".
        assert sanitize_polygon_filename_stem("Region.") == "Region"
        assert sanitize_polygon_filename_stem("Region ") == "Region"

    def test_guards_reserved_windows_device_names(self):
        assert sanitize_polygon_filename_stem("CON") == "CON_polygon"
        assert sanitize_polygon_filename_stem("con") == "con_polygon"

    def test_falls_back_when_nothing_usable_remains(self):
        assert sanitize_polygon_filename_stem("???") == "Polygon"
        assert sanitize_polygon_filename_stem("") == "Polygon"
        assert sanitize_polygon_filename_stem(None) == "Polygon"

    def test_truncates_to_the_max_length(self):
        stem = sanitize_polygon_filename_stem("A" * 500)
        assert len(stem) <= 100


class TestDedupePolygonFilenameStem:
    def test_returns_unchanged_when_no_collision(self):
        assert dedupe_polygon_filename_stem("Region A", ["Region B"]) == "Region A"

    def test_appends_numeric_suffix_on_exact_collision(self):
        assert dedupe_polygon_filename_stem("Region A", ["Region A"]) == "Region A (2)"

    def test_is_case_insensitive_unlike_dedupe_polygon_name(self):
        # dedupe_polygon_name() treats these as distinct DISPLAY names (case
        # sensitive), but Windows filesystems are case-insensitive -- the two
        # files would otherwise collide.
        assert dedupe_polygon_name("region a", ["Region A"]) == "region a"
        assert dedupe_polygon_filename_stem("region a", ["Region A"]) == "region a (2)"

    def test_finds_the_next_free_suffix(self):
        assert dedupe_polygon_filename_stem("Region A", ["Region A", "Region A (2)"]) == "Region A (3)"
