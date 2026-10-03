#!/usr/bin/env python3
"""Route-level tests for Polygon-Based Coverage Prediction backend endpoints.

Follows the APP.test_client() pattern used by test_custom_antenna_api.py.
"""

import json
import math
import os
from io import BytesIO

os.environ["TESTING"] = "1"

import pytest
from shapely.geometry import Point

import polygon_import as pi
import satellite_planner as sp
from polygon_geometry import _multipart_shape as pg_multipart_shape
from satellite_planner import APP

DEV_USER_ID = "dev-local-user"

VALID_SQUARE_COORDS = [
    [77.50, 12.90],
    [77.60, 12.90],
    [77.60, 13.00],
    [77.50, 13.00],
    [77.50, 12.90],
]


@pytest.fixture(autouse=True)
def _clean_polygon_state():
    """Reset the dev user's in-memory polygon list and any geojson files this
    test creates, so tests don't leak state into each other or onto disk."""
    us = sp.get_user_state(DEV_USER_ID)
    us.coverage_polygons = []
    yield
    us = sp.get_user_state(DEV_USER_ID)
    for entry in us.coverage_polygons:
        sp.delete_polygon_geojson(entry["geojson_file"][: -len(".geojson")], user_id=DEV_USER_ID)
    us.coverage_polygons = []


def _geojson_file(coords, name="FC"):
    return BytesIO(
        json.dumps(
            {
                "type": "Feature",
                "properties": {"name": name},
                "geometry": {"type": "Polygon", "coordinates": [coords]},
            }
        ).encode("utf-8")
    )


class TestPolygonValidate:
    def test_valid_square_passes(self):
        with APP.test_client() as client:
            resp = client.post("/polygon/validate", json={"coords": VALID_SQUARE_COORDS})
        body = resp.get_json()
        assert resp.status_code == 200
        assert body["valid"] is True
        assert body["errors"] == []

    def test_too_few_vertices_fails(self):
        with APP.test_client() as client:
            resp = client.post("/polygon/validate", json={"coords": VALID_SQUARE_COORDS[:2]})
        body = resp.get_json()
        assert body["valid"] is False
        assert "three vertices" in body["errors"][0]


class TestPolygonSave:
    def test_save_creates_file_and_entry(self):
        with APP.test_client() as client:
            resp = client.post("/polygon/save", json={"name": "Bengaluru_Region", "coords": VALID_SQUARE_COORDS})
        body = resp.get_json()
        assert resp.status_code == 200
        assert body["polygon"]["name"] == "Bengaluru_Region"
        assert body["polygon"]["source"] == "draw"
        assert body["polygon"]["area_km2"] > 0
        poly_id = body["id"]

        # veeresh (2026-09-30): the file on disk is named after the polygon's
        # own (sanitized) name now, not its id -- geojson_file is the source
        # of truth for that filename.
        us = sp.get_user_state(DEV_USER_ID)
        geojson_file = us.coverage_polygons[0]["geojson_file"]
        assert geojson_file == "Bengaluru_Region.geojson"

        path = sp.get_polygon_geojson_path(geojson_file[: -len(".geojson")], user_id=DEV_USER_ID)
        assert path.exists()
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        assert on_disk["geometry"]["type"] == "Polygon"
        assert "geojson" not in us.coverage_polygons[0]

    def test_save_rejects_invalid_geometry(self):
        bowtie = [[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]
        with APP.test_client() as client:
            resp = client.post("/polygon/save", json={"name": "Bowtie", "coords": bowtie})
        assert resp.status_code == 400
        assert "self-intersecting" in resp.get_json()["errors"][0]

    def test_save_requires_name(self):
        with APP.test_client() as client:
            resp = client.post("/polygon/save", json={"name": "", "coords": VALID_SQUARE_COORDS})
        assert resp.status_code == 400

    def test_save_rejects_filesystem_unsafe_name(self):
        with APP.test_client() as client:
            resp = client.post("/polygon/save", json={"name": "North/South", "coords": VALID_SQUARE_COORDS})
        assert resp.status_code == 400
        assert "letters, digits, spaces, underscores" in resp.get_json()["errors"][0]

    def test_two_names_differing_only_by_case_get_distinct_files(self):
        # veeresh (2026-09-30): dedupe_polygon_name() (display name) is case-
        # sensitive, so both saves succeed as distinct list entries -- but
        # Windows filesystems are case-insensitive, so their FILES must not
        # collide (dedupe_polygon_filename_stem() handles this separately).
        far_away = [[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]
        with APP.test_client() as client:
            first = client.post("/polygon/save", json={"name": "Region A", "coords": VALID_SQUARE_COORDS})
            second = client.post("/polygon/save", json={"name": "region a", "coords": far_away})
        assert first.status_code == 200 and second.status_code == 200
        first_file = first.get_json()["polygon"]["geojson_file"]
        second_file = second.get_json()["polygon"]["geojson_file"]
        assert first_file == "Region A.geojson"
        assert second_file == "region a (2).geojson"

        first_path = sp.get_polygon_geojson_path(first_file[: -len(".geojson")], user_id=DEV_USER_ID)
        second_path = sp.get_polygon_geojson_path(second_file[: -len(".geojson")], user_id=DEV_USER_ID)
        assert first_path.exists()
        assert second_path.exists()
        assert json.loads(first_path.read_text(encoding="utf-8"))["properties"]["name"] == "Region A"
        assert json.loads(second_path.read_text(encoding="utf-8"))["properties"]["name"] == "region a"

    def test_save_clips_overlap_with_existing_polygon(self):
        # Shares the [77.55,12.95]-[77.60,13.00] corner with VALID_SQUARE_COORDS.
        # C1/H4: warn-and-allow with "first-saved wins" clipping, not reject —
        # "First" keeps its full shape, "Second" keeps only its remainder.
        overlapping = [[77.55, 12.95], [77.65, 12.95], [77.65, 13.05], [77.55, 13.05], [77.55, 12.95]]
        with APP.test_client() as client:
            first = client.post("/polygon/save", json={"name": "First", "coords": VALID_SQUARE_COORDS})
            assert first.status_code == 200
            second = client.post("/polygon/save", json={"name": "Second", "coords": overlapping})
        assert second.status_code == 200
        body = second.get_json()
        assert "'Second' overlaps 'First'" in body["warnings"][0]

        us = sp.get_user_state(DEV_USER_ID)
        assert len(us.coverage_polygons) == 2

        # The shared corner must no longer be part of "Second"'s saved shape,
        # while its own non-overlapping far corner still is.
        second_shape = pg_multipart_shape(pi.polygon_parts_lonlat(body["geojson"]))
        assert second_shape.contains(Point(77.58, 12.98)) is False
        assert second_shape.contains(Point(77.63, 13.03)) is True

    def test_save_allows_non_overlapping_polygon(self):
        far_away = [[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]
        with APP.test_client() as client:
            first = client.post("/polygon/save", json={"name": "First", "coords": VALID_SQUARE_COORDS})
            assert first.status_code == 200
            second = client.post("/polygon/save", json={"name": "Second", "coords": far_away})
        assert second.status_code == 200
        us = sp.get_user_state(DEV_USER_ID)
        assert len(us.coverage_polygons) == 2

    def test_save_allows_touching_but_not_overlapping_polygon(self):
        # Shares only the edge lon=77.60 with VALID_SQUARE_COORDS — zero-area
        # intersection, must be allowed.
        touching = [[77.60, 12.90], [77.70, 12.90], [77.70, 13.00], [77.60, 13.00], [77.60, 12.90]]
        with APP.test_client() as client:
            first = client.post("/polygon/save", json={"name": "First", "coords": VALID_SQUARE_COORDS})
            assert first.status_code == 200
            second = client.post("/polygon/save", json={"name": "Second", "coords": touching})
        assert second.status_code == 200


class TestPolygonListDetailDelete:
    def test_full_lifecycle(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Test_Poly", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]

            list_resp = client.get("/polygon/list")
            names = [p["name"] for p in list_resp.get_json()["polygons"]]
            assert "Test_Poly" in names

            get_resp = client.get(f"/polygon/{poly_id}")
            assert get_resp.status_code == 200
            assert get_resp.get_json()["geojson"]["geometry"]["type"] == "Polygon"

            put_resp = client.put(f"/polygon/{poly_id}", json={"name": "Renamed_Poly"})
            assert put_resp.get_json()["polygon"]["name"] == "Renamed_Poly"
            # veeresh (2026-09-30): the rename above also renamed the file on
            # disk -- capture its current name (post-rename) before deleting.
            renamed_geojson_file = put_resp.get_json()["polygon"]["geojson_file"]
            assert renamed_geojson_file == "Renamed_Poly.geojson"

            del_resp = client.delete(f"/polygon/{poly_id}")
            assert del_resp.get_json()["deleted"] is True

            missing_resp = client.get(f"/polygon/{poly_id}")
            assert missing_resp.status_code == 404

            path = sp.get_polygon_geojson_path(renamed_geojson_file[: -len(".geojson")], user_id=DEV_USER_ID)
            assert not path.exists()


class TestPolygonEditGeometry:
    def test_put_with_coords_replaces_geometry_in_place(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Editable", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]

            larger_square = [
                [77.0, 12.0],
                [78.0, 12.0],
                [78.0, 13.0],
                [77.0, 13.0],
                [77.0, 12.0],
            ]
            put_resp = client.put(f"/polygon/{poly_id}", json={"coords": larger_square})
            assert put_resp.status_code == 200
            new_area = put_resp.get_json()["polygon"]["area_km2"]

            get_resp = client.get(f"/polygon/{poly_id}")
            body = get_resp.get_json()
            assert body["geojson"]["geometry"]["coordinates"][0][0] == larger_square[0]
            assert body["polygon"]["area_km2"] == new_area
            assert new_area > 1000  # ~1deg x 1deg square, much bigger than the original test square

        # Same filename preserved on disk — a coords-only edit doesn't rename
        # the file (only a name change does).
        us = sp.get_user_state(DEV_USER_ID)
        geojson_file = next(p for p in us.coverage_polygons if p["id"] == poly_id)["geojson_file"]
        assert geojson_file == "Editable.geojson"
        path = sp.get_polygon_geojson_path(geojson_file[: -len(".geojson")], user_id=DEV_USER_ID)
        assert path.exists()

    def test_put_with_coords_rejected_for_imported_polygon(self):
        with APP.test_client() as client:
            import_resp = client.post(
                "/polygon/import",
                data={"file": (_geojson_file(VALID_SQUARE_COORDS, "Imported"), "poly.geojson")},
                content_type="multipart/form-data",
            )
            poly_id = import_resp.get_json()["polygons"][0]["polygon"]["id"]

            larger_square = [
                [77.0, 12.0],
                [78.0, 12.0],
                [78.0, 13.0],
                [77.0, 13.0],
                [77.0, 12.0],
            ]
            put_resp = client.put(f"/polygon/{poly_id}", json={"coords": larger_square})
            assert put_resp.status_code == 400
            assert "cannot have their geometry edited" in put_resp.get_json()["errors"][0]

            # Geometry on disk is untouched.
            get_resp = client.get(f"/polygon/{poly_id}")
            assert get_resp.get_json()["geojson"]["geometry"]["coordinates"][0][0] == VALID_SQUARE_COORDS[0]

    def test_put_rename_still_allowed_for_imported_polygon(self):
        with APP.test_client() as client:
            import_resp = client.post(
                "/polygon/import",
                data={"file": (_geojson_file(VALID_SQUARE_COORDS, "Imported"), "poly.geojson")},
                content_type="multipart/form-data",
            )
            poly_id = import_resp.get_json()["polygons"][0]["polygon"]["id"]

            put_resp = client.put(f"/polygon/{poly_id}", json={"name": "Renamed_Import"})
            assert put_resp.status_code == 200
            assert put_resp.get_json()["polygon"]["name"] == "Renamed_Import"

    def test_put_with_invalid_coords_rejected_and_leaves_original_untouched(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Editable2", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]

            bowtie = [[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]
            put_resp = client.put(f"/polygon/{poly_id}", json={"coords": bowtie})
            assert put_resp.status_code == 400

            get_resp = client.get(f"/polygon/{poly_id}")
            # Original geometry must be unchanged after a rejected edit.
            assert get_resp.get_json()["geojson"]["geometry"]["coordinates"][0][0] == VALID_SQUARE_COORDS[0]

    def test_put_rejects_edit_that_would_be_entirely_contained_in_another_polygon(self):
        # Moving "Movable" to exactly "Stationary"'s own shape leaves nothing
        # non-overlapping to clip to — still a hard reject (C1/H4's clipping
        # only helps a *partial* overlap; full containment has no remainder).
        far_away = [[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]
        with APP.test_client() as client:
            client.post("/polygon/save", json={"name": "Stationary", "coords": VALID_SQUARE_COORDS})
            movable = client.post("/polygon/save", json={"name": "Movable", "coords": far_away})
            poly_id = movable.get_json()["id"]

            # Move "Movable" to overlap "Stationary".
            put_resp = client.put(f"/polygon/{poly_id}", json={"coords": VALID_SQUARE_COORDS})
        assert put_resp.status_code == 400
        assert "entirely contained within the already-saved polygon 'Stationary'" in put_resp.get_json()["errors"][0]

        # Original (non-overlapping) geometry must survive the rejected edit.
        with APP.test_client() as client:
            get_resp = client.get(f"/polygon/{poly_id}")
        assert get_resp.get_json()["geojson"]["geometry"]["coordinates"][0][0] == far_away[0]

    def test_put_clips_edit_that_would_partially_overlap_another_polygon(self):
        # A partial (not full) overlap on edit gets clipped, same as save/import.
        far_away = [[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]
        overlapping = [[77.55, 12.95], [77.65, 12.95], [77.65, 13.05], [77.55, 13.05], [77.55, 12.95]]
        with APP.test_client() as client:
            client.post("/polygon/save", json={"name": "Stationary", "coords": VALID_SQUARE_COORDS})
            movable = client.post("/polygon/save", json={"name": "Movable", "coords": far_away})
            poly_id = movable.get_json()["id"]

            put_resp = client.put(f"/polygon/{poly_id}", json={"coords": overlapping})
        assert put_resp.status_code == 200
        body = put_resp.get_json()
        assert "'Movable' overlaps 'Stationary'" in body["warnings"][0]

        edited_shape = pg_multipart_shape(pi.polygon_parts_lonlat(body["geojson"]))
        assert edited_shape.contains(Point(77.58, 12.98)) is False
        assert edited_shape.contains(Point(77.63, 13.03)) is True

    def test_put_does_not_reject_against_its_own_prior_geometry(self):
        # Editing a polygon back to (approximately) its own current shape must
        # not be flagged as "overlapping itself" — exclude_id must work.
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "SelfEdit", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]
            put_resp = client.put(f"/polygon/{poly_id}", json={"coords": VALID_SQUARE_COORDS})
        assert put_resp.status_code == 200


class TestResultsStaleFlag:
    """H9: results_stale tracks whether a polygon's saved shape or granularity
    has changed since the last time a coverage run actually computed against
    it — the signal _do_save_project() uses to warn about a stale
    coverage_grid.csv. (Field renamed from geometry_dirty on 2026-08-10 when
    granularity changes were added to what it tracks — see
    test_granularity_change_marks_stale below.)"""

    def test_newly_saved_polygon_starts_stale(self):
        with APP.test_client() as client:
            resp = client.post("/polygon/save", json={"name": "Fresh", "coords": VALID_SQUARE_COORDS})
        poly_id = resp.get_json()["id"]
        us = sp.get_user_state(DEV_USER_ID)
        entry = sp._find_polygon_entry(us, poly_id)
        assert entry["results_stale"] is True

    def test_newly_imported_polygon_starts_stale(self):
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (_geojson_file(VALID_SQUARE_COORDS, "Imported"), "poly.geojson")},
                content_type="multipart/form-data",
            )
        poly_id = resp.get_json()["polygons"][0]["polygon"]["id"]
        us = sp.get_user_state(DEV_USER_ID)
        entry = sp._find_polygon_entry(us, poly_id)
        assert entry["results_stale"] is True

    def test_put_coords_marks_stale_again_after_being_cleaned(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Editable", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]

        us = sp.get_user_state(DEV_USER_ID)
        entry = sp._find_polygon_entry(us, poly_id)
        entry["results_stale"] = False  # simulate: a run already happened

        with APP.test_client() as client:
            put_resp = client.put(f"/polygon/{poly_id}", json={"coords": VALID_SQUARE_COORDS})
        assert put_resp.status_code == 200
        assert entry["results_stale"] is True

    def test_rename_does_not_mark_stale(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "RenameMe", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]

        us = sp.get_user_state(DEV_USER_ID)
        entry = sp._find_polygon_entry(us, poly_id)
        entry["results_stale"] = False

        with APP.test_client() as client:
            put_resp = client.put(f"/polygon/{poly_id}", json={"name": "Renamed"})
        assert put_resp.status_code == 200
        assert entry["results_stale"] is False

    def test_granularity_change_marks_stale(self):
        # H9/V2-02 fix (2026-08-10): a granularity-only change alters the next
        # run's sample coordinates/point count exactly like a geometry edit
        # does, so it must mark results stale too — this used to be silent.
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "GranEdit", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]

        us = sp.get_user_state(DEV_USER_ID)
        entry = sp._find_polygon_entry(us, poly_id)
        entry["results_stale"] = False  # simulate: a run already happened

        with APP.test_client() as client:
            put_resp = client.put(f"/polygon/{poly_id}", json={"granularity_km": 2.0})
        assert put_resp.status_code == 200
        assert entry["results_stale"] is True

    def test_mark_polygons_clean_only_affects_matching_ids(self):
        with APP.test_client() as client:
            a = client.post("/polygon/save", json={"name": "A", "coords": VALID_SQUARE_COORDS}).get_json()["id"]
            far_away = [[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]
            b = client.post("/polygon/save", json={"name": "B", "coords": far_away}).get_json()["id"]

        us = sp.get_user_state(DEV_USER_ID)
        entry_a = sp._find_polygon_entry(us, a)
        entry_b = sp._find_polygon_entry(us, b)
        assert entry_a["results_stale"] is True
        assert entry_b["results_stale"] is True

        sp._mark_polygons_clean(us, [{"id": a}])
        assert entry_a["results_stale"] is False
        assert entry_b["results_stale"] is True


class TestLivePolygonEditLock:
    """H8/V2-03: a Live session actively polling polygon-mode coverage rebuilds
    every saved polygon's regions from disk on every poll tick
    (_build_polygon_regions, called from poll()) — editing geometry, changing
    granularity_km, or deleting a polygon out from under that loop is a real
    race (granularity_km especially: _build_polygon_regions() feeds every
    polygon's step_km into one shared coarsen_polygons_to_budget() call, so
    editing one polygon's granularity can silently re-scale every OTHER
    polygon's step size on the next tick too).

    CR-07/V3-03 (2026-08-21): rename USED TO be left ungated on the theory
    that a polygon's id never changes on rename and every CSV row is keyed by
    polygon_id, so it's "just" a display-label wrinkle. That reasoning missed
    A1's CSV contract, which also puts polygon_name on every row — a rename
    between poll ticks writes two different names against one id within a
    single Live series, splitting one region into two for any name-grouping
    consumer. Rename now gets the same 409 treatment as geometry/granularity."""

    def _arm_live_polygon_session(self, active: bool = True):
        us = sp.get_user_state(DEV_USER_ID)
        us.live_session_active = active
        us.coverage_aoi = {"area_of_interest_mode": "polygon"} if active else None

    def test_put_coords_blocked_during_active_live_polygon_session(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Locked", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]
            self._arm_live_polygon_session(True)
            try:
                put_resp = client.put(f"/polygon/{poly_id}", json={"coords": VALID_SQUARE_COORDS})
            finally:
                self._arm_live_polygon_session(False)
        assert put_resp.status_code == 409
        assert "Live session" in put_resp.get_json()["errors"][0]

    def test_delete_blocked_during_active_live_polygon_session(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Locked", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]
            self._arm_live_polygon_session(True)
            try:
                del_resp = client.delete(f"/polygon/{poly_id}")
            finally:
                self._arm_live_polygon_session(False)
        assert del_resp.status_code == 409
        assert "Live session" in del_resp.get_json()["error"]
        # Must not have actually been removed.
        us = sp.get_user_state(DEV_USER_ID)
        assert any(p["id"] == poly_id for p in us.coverage_polygons)

    def test_rename_blocked_during_active_live_polygon_session(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Locked", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]
            self._arm_live_polygon_session(True)
            try:
                rename_resp = client.put(f"/polygon/{poly_id}", json={"name": "RenamedWhileLive"})
            finally:
                self._arm_live_polygon_session(False)
        assert rename_resp.status_code == 409
        assert "Live session" in rename_resp.get_json()["errors"][0]
        us = sp.get_user_state(DEV_USER_ID)
        assert us.coverage_polygons[0]["name"] == "Locked"  # must not have actually renamed

    def test_rename_allowed_once_live_session_is_not_active(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Unlocked", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]
            rename_resp = client.put(f"/polygon/{poly_id}", json={"name": "RenamedNow"})
        assert rename_resp.status_code == 200

    def test_granularity_blocked_during_active_live_polygon_session(self):
        # V2-03 fix (2026-08-10): unlike rename, a granularity change is NOT
        # harmless mid-Live-session — it can re-scale every other polygon's
        # coarsened step size on the next poll tick too.
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Locked", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]
            self._arm_live_polygon_session(True)
            try:
                granularity_resp = client.put(f"/polygon/{poly_id}", json={"granularity_km": 1.0})
            finally:
                self._arm_live_polygon_session(False)
        assert granularity_resp.status_code == 409
        assert "Live session" in granularity_resp.get_json()["error"]


class TestRenameGeojsonSync:
    """GAP-V4-03: rename's file re-save used to be neither best-effort nor
    transactional — entry["name"] was committed first, and a missing/
    unreadable file silently skipped the file sync (list/CSV shows the new
    name, exported file still has the old one) while a genuine write failure
    raised an unhandled 500 *after* the in-memory rename had already taken
    effect. Now: the in-memory rename (canonical for UI/CSV) always
    succeeds, and any failure updating the on-disk file is caught and
    reported back as a warning instead of silently drifting or crashing."""

    def test_rename_updates_the_saved_geojson_properties_name(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Before", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]
            put_resp = client.put(f"/polygon/{poly_id}", json={"name": "After"})
        assert put_resp.status_code == 200
        assert put_resp.get_json().get("warnings", []) == []
        # veeresh (2026-09-30): the rename also renamed the file -- load by
        # its current (post-rename) filename, not the id.
        new_geojson_file = put_resp.get_json()["polygon"]["geojson_file"]
        assert new_geojson_file == "After.geojson"
        saved = sp.load_polygon_geojson(new_geojson_file[: -len(".geojson")], user_id=DEV_USER_ID)
        assert saved["properties"]["name"] == "After"

    def test_rename_succeeds_with_warning_when_geojson_file_is_missing(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Before", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]
            old_geojson_file = save_resp.get_json()["polygon"]["geojson_file"]
            # Simulate a missing file: delete it directly by its actual (name-
            # based) filename, not the id.
            sp.delete_polygon_geojson(old_geojson_file[: -len(".geojson")], user_id=DEV_USER_ID)
            put_resp = client.put(f"/polygon/{poly_id}", json={"name": "After"})
        assert put_resp.status_code == 200
        # The entry (canonical for UI/CSV) still renamed successfully.
        assert put_resp.get_json()["polygon"]["name"] == "After"
        us = sp.get_user_state(DEV_USER_ID)
        assert us.coverage_polygons[0]["name"] == "After"
        # But the user is told the on-disk file couldn't be kept in sync —
        # not left to silently drift with zero indication.
        warnings = put_resp.get_json().get("warnings", [])
        assert any("could not be updated" in w for w in warnings), warnings

    def test_rename_succeeds_with_warning_when_file_write_fails(self, monkeypatch):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Before", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]

            def _boom(*args, **kwargs):
                raise OSError("simulated disk write failure")

            monkeypatch.setattr(sp, "save_polygon_geojson", _boom)
            put_resp = client.put(f"/polygon/{poly_id}", json={"name": "After"})
        # No unhandled 500 — the rename is reported as a success (the entry
        # did rename) with a warning, not a crash.
        assert put_resp.status_code == 200
        assert put_resp.get_json()["polygon"]["name"] == "After"
        warnings = put_resp.get_json().get("warnings", [])
        assert any("could not be updated" in w for w in warnings), warnings

    def test_granularity_allowed_once_live_session_is_not_active(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Unlocked", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]
            granularity_resp = client.put(f"/polygon/{poly_id}", json={"granularity_km": 1.0})
        assert granularity_resp.status_code == 200

    def test_edit_and_delete_allowed_once_live_session_is_not_active(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Unlocked", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]
            # Not armed at all — live_session_active defaults to False.
            put_resp = client.put(f"/polygon/{poly_id}", json={"coords": VALID_SQUARE_COORDS})
            del_resp = client.delete(f"/polygon/{poly_id}")
        assert put_resp.status_code == 200
        assert del_resp.status_code == 200


class TestReclaimOnDeleteWarning:
    """H8, warn-only reclaim-on-delete (2026-08-10): clipping is destructive
    — only a clipped polygon's remainder is ever saved, so deleting the
    polygon it was clipped against does not restore that trimmed area
    automatically. DELETE must warn about this (not silently do nothing and
    not auto-reclaim), using clipped_against ids recorded at clip time."""

    def test_delete_warns_when_another_polygon_was_clipped_against_it(self):
        overlapping = [[77.55, 12.95], [77.65, 12.95], [77.65, 13.05], [77.55, 13.05], [77.55, 12.95]]
        with APP.test_client() as client:
            first_resp = client.post("/polygon/save", json={"name": "First", "coords": VALID_SQUARE_COORDS})
            first_id = first_resp.get_json()["id"]
            client.post("/polygon/save", json={"name": "Second", "coords": overlapping})

            del_resp = client.delete(f"/polygon/{first_id}")
        assert del_resp.status_code == 200
        body = del_resp.get_json()
        assert body["deleted"] is True
        assert "does not restore area" in body["warnings"][0]
        assert "'Second'" in body["warnings"][0]

    def test_delete_warns_naming_every_affected_polygon(self):
        # Two separately-clipped siblings both reference the same "winner" —
        # deleting the winner must name both in one warning, not just one.
        far_overlap = [[77.55, 12.95], [77.65, 12.95], [77.65, 13.05], [77.55, 13.05], [77.55, 12.95]]
        other_overlap = [[77.56, 12.96], [77.66, 12.96], [77.66, 13.06], [77.56, 13.06], [77.56, 12.96]]
        with APP.test_client() as client:
            first_resp = client.post("/polygon/save", json={"name": "Winner", "coords": VALID_SQUARE_COORDS})
            first_id = first_resp.get_json()["id"]
            client.post("/polygon/save", json={"name": "LoserA", "coords": far_overlap})
            client.post("/polygon/save", json={"name": "LoserB", "coords": other_overlap})

            del_resp = client.delete(f"/polygon/{first_id}")
        assert del_resp.status_code == 200
        body = del_resp.get_json()
        assert "'LoserA'" in body["warnings"][0]
        assert "'LoserB'" in body["warnings"][0]

    def test_delete_does_not_warn_when_nothing_was_clipped_against_it(self):
        with APP.test_client() as client:
            resp = client.post("/polygon/save", json={"name": "Standalone", "coords": VALID_SQUARE_COORDS})
            poly_id = resp.get_json()["id"]
            del_resp = client.delete(f"/polygon/{poly_id}")
        assert del_resp.status_code == 200
        assert "warnings" not in del_resp.get_json()

    def test_deleting_the_clipped_polygon_itself_does_not_warn(self):
        # Deleting "Second" (the one that WAS clipped) is fine, no warning —
        # only deleting the polygon something else was clipped AGAINST
        # triggers this.
        overlapping = [[77.55, 12.95], [77.65, 12.95], [77.65, 13.05], [77.55, 13.05], [77.55, 12.95]]
        with APP.test_client() as client:
            client.post("/polygon/save", json={"name": "First", "coords": VALID_SQUARE_COORDS})
            second_resp = client.post("/polygon/save", json={"name": "Second", "coords": overlapping})
            second_id = second_resp.get_json()["id"]

            del_resp = client.delete(f"/polygon/{second_id}")
        assert del_resp.status_code == 200
        assert "warnings" not in del_resp.get_json()

    def test_import_records_clipped_against_across_sibling_features(self):
        # H8: importing a file that overlaps an already-saved polygon (from a
        # separate, earlier import) must record clipped_against so deleting
        # the earlier one warns about it. (Two sibling features within the
        # SAME import batch no longer produce two separate entries to warn
        # between — since 2026-08-26 they merge into one entry — see
        # test_import_clips_overlapping_sibling_features_within_same_file for
        # that intra-file clipping behavior instead.)
        overlapping = [[77.55, 12.95], [77.65, 12.95], [77.65, 13.05], [77.55, 13.05], [77.55, 12.95]]
        with APP.test_client() as client:
            first_resp = client.post(
                "/polygon/import",
                data={"file": (_geojson_file(VALID_SQUARE_COORDS, "FileFirst"), "first.geojson")},
                content_type="multipart/form-data",
            )
            assert first_resp.status_code == 200
            first_id = first_resp.get_json()["polygons"][0]["polygon"]["id"]

            second_resp = client.post(
                "/polygon/import",
                data={"file": (_geojson_file(overlapping, "FileSecond"), "second.geojson")},
                content_type="multipart/form-data",
            )
            assert second_resp.status_code == 200

            del_resp = client.delete(f"/polygon/{first_id}")
        assert del_resp.status_code == 200
        body = del_resp.get_json()
        assert "'FileSecond'" in body["warnings"][0]

    def test_editing_geometry_recomputes_clipped_against(self):
        # After an edit moves "Second" away from "First" entirely, deleting
        # "First" must no longer warn about "Second" — clipped_against is
        # fully replaced on every coords edit, not merged/accumulated.
        overlapping = [[77.55, 12.95], [77.65, 12.95], [77.65, 13.05], [77.55, 13.05], [77.55, 12.95]]
        far_away = [[20.0, 20.0], [20.1, 20.0], [20.1, 20.1], [20.0, 20.1], [20.0, 20.0]]
        with APP.test_client() as client:
            first_resp = client.post("/polygon/save", json={"name": "First", "coords": VALID_SQUARE_COORDS})
            first_id = first_resp.get_json()["id"]
            second_resp = client.post("/polygon/save", json={"name": "Second", "coords": overlapping})
            second_id = second_resp.get_json()["id"]

            put_resp = client.put(f"/polygon/{second_id}", json={"coords": far_away})
            assert put_resp.status_code == 200

            del_resp = client.delete(f"/polygon/{first_id}")
        assert del_resp.status_code == 200
        assert "warnings" not in del_resp.get_json()


class TestClearCurrentOrphanCleanup:
    """H8: /clear_current self-heals orphaned polygon .geojson files (not
    referenced by this user's own current polygon list) alongside its
    existing CSV/JSON cleanup, without ever touching a polygon the user can
    currently see/use."""

    def test_removes_orphaned_geojson_not_in_current_polygon_list(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Kept", "coords": VALID_SQUARE_COORDS})
            kept_id = save_resp.get_json()["id"]

            # Simulate an orphan: a leftover .geojson with no matching session entry.
            orphan_path = sp.get_polygon_geojson_path("orphan-id-123", user_id=DEV_USER_ID)
            orphan_path.parent.mkdir(parents=True, exist_ok=True)
            orphan_path.write_text('{"type": "Feature"}', encoding="utf-8")

            resp = client.post("/clear_current")
        assert resp.status_code == 200
        assert "orphan-id-123.geojson" in resp.get_json()["deleted_files"]
        assert not orphan_path.exists()

        # The polygon still in the session's own list must survive untouched.
        us = sp.get_user_state(DEV_USER_ID)
        kept_entry = next(p for p in us.coverage_polygons if p["id"] == kept_id)
        kept_path = sp.get_polygon_geojson_path(kept_entry["geojson_file"][: -len(".geojson")], user_id=DEV_USER_ID)
        assert kept_path.exists()

    def test_still_removes_csv_and_json_output_files(self):
        current_dir = sp.get_project_dir(sp.CURRENT_PROJECT_FOLDER, user_id=DEV_USER_ID)
        current_dir.mkdir(parents=True, exist_ok=True)
        csv_path = current_dir / "coverage_grid.csv"
        csv_path.write_text("a,b,c\n", encoding="utf-8")
        try:
            with APP.test_client() as client:
                resp = client.post("/clear_current")
            assert resp.status_code == 200
            assert "coverage_grid.csv" in resp.get_json()["deleted_files"]
            assert not csv_path.exists()
        finally:
            if csv_path.exists():
                csv_path.unlink()


class TestPolygonListClearedOnFreshPageLoad:
    """veeresh (2026-09-22): the polygon list must NOT survive a fresh page
    load (a real reload or reopening the browser) -- unlike RF/constellation
    form parameters, which already always reset to form.html's defaults on
    every load, GET / used to leave the polygon list (and its backing
    .geojson files) untouched, and polygon-drawing.js re-fetches and
    re-displays it unconditionally on DOMContentLoaded, making it look like
    it alone persisted. GET / now clears both the session's polygon list and
    its .geojson files, matching that reset-to-default behavior."""

    def test_polygon_list_and_geojson_files_cleared_on_index_load(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "WillBeCleared", "coords": VALID_SQUARE_COORDS})
            geojson_file = save_resp.get_json()["polygon"]["geojson_file"]
            geojson_path = sp.get_polygon_geojson_path(geojson_file[: -len(".geojson")], user_id=DEV_USER_ID)
            assert geojson_path.exists()

            us = sp.get_user_state(DEV_USER_ID)
            assert len(us.coverage_polygons) == 1

            index_resp = client.get("/")
        assert index_resp.status_code == 200

        us = sp.get_user_state(DEV_USER_ID)
        assert us.coverage_polygons == []
        assert not geojson_path.exists()

        with APP.test_client() as client:
            list_resp = client.get("/polygon/list")
        assert list_resp.get_json()["polygons"] == []


class TestPolygonSuggestGrid:
    def test_suggest_grid_matches_table(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Small", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]
            resp = client.get(f"/polygon/suggest_grid/{poly_id}")
        body = resp.get_json()
        # VALID_SQUARE_COORDS is a small (~100km2-ish) test square -> expect a small step.
        assert body["suggested_granularity_km"] in (0.25, 0.5, 1.0)


class TestPolygonImport:
    def test_import_feature_collection_merges_into_one_entry(self):
        # Mirrors data/boundaries/india/goa.geojson: a FeatureCollection of 2
        # Polygon features (North Goa, South Goa districts). Per the
        # 2026-08-26 decision (Veeresh — supersedes the 2026-08-09 review
        # decision that split these into 2 separately-named polygons), every
        # feature in an imported file now merges into ONE MultiPolygon entry,
        # the same way a country preset is one region regardless of how many
        # islands/exclaves it has. The individual feature's own name ("Goa")
        # is no longer used for a multi-feature file — the merged entry is
        # named from the uploaded filename instead, since no single feature's
        # name represents the combined whole.
        fc = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"name": "Goa"},
                    "geometry": {"type": "Polygon", "coordinates": [VALID_SQUARE_COORDS]},
                },
                {
                    "type": "Feature",
                    "properties": {},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]
                        ]
                    },
                },
            ],
        }
        data = BytesIO(json.dumps(fc).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "goa.geojson")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 200
        assert len(body["polygons"]) == 1
        entry = body["polygons"][0]
        assert entry["polygon"]["name"] == "goa"
        assert entry["geojson"]["geometry"]["type"] == "MultiPolygon"
        assert len(entry["geojson"]["geometry"]["coordinates"]) == 2

    def test_import_feature_collection_with_bad_winding_keeps_valid_geojson_structure(self):
        # Regression test: both features wound clockwise (needs auto-correction)
        # in a 2-feature FeatureCollection, now merged into one MultiPolygon
        # entry (test_import_feature_collection_merges_into_one_entry). The
        # winding-correction branch in the /polygon/import route once
        # flattened MultiPolygon coordinates to [ring, ring] instead of
        # [[ring], [ring]] — this test keeps covering that structure comes out
        # right per-part after merging. The correction itself is no longer
        # surfaced as a user-facing warning (2026-08-26: it was spamming one
        # line per feature on multi-part imports).
        clockwise_square = list(reversed(VALID_SQUARE_COORDS))
        other_clockwise_square = [
            [10.0, 10.0], [10.0, 10.1], [10.1, 10.1], [10.1, 10.0], [10.0, 10.0]
        ]
        fc = {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [clockwise_square]}},
                {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [other_clockwise_square]}},
            ],
        }
        data = BytesIO(json.dumps(fc).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "clockwise.geojson")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 200
        assert sum(1 for w in body["warnings"] if "winding order" in w.lower()) == 0
        assert len(body["polygons"]) == 1
        geometry = body["polygons"][0]["geojson"]["geometry"]
        assert geometry["type"] == "MultiPolygon"
        assert len(geometry["coordinates"]) == 2
        for part in geometry["coordinates"]:
            ring = part[0]
            assert len(ring) >= 4
            assert all(len(pt) == 2 for pt in ring)  # each point is [lon, lat], not a bare number

    def test_import_write_failure_does_not_orphan_the_partially_written_file(self, monkeypatch):
        # N8: written_ids used to be recorded AFTER save_polygon_geojson()
        # returned successfully -- so if the write itself failed partway
        # through (open() truncates/creates the file before json.dump() can
        # fail), that id was never added to written_ids, and the rollback
        # loop (which deletes every id IN written_ids) had nothing to clean
        # up for it. Simulates a partial write: the file is actually created
        # on disk, then the save raises -- proving the rollback now cleans
        # up the one file that actually failed, not just earlier successes
        # (relevant even though a single import call now always produces
        # exactly one merged entry, per the 2026-08-26 redesign: before this
        # fix, that one entry's own failed write had NOTHING recorded to
        # roll it back with at all).
        created_path = {}

        def _partial_write_then_fail(polygon_id, geojson, project_name=sp.CURRENT_PROJECT_FOLDER, user_id=None):
            path = sp.get_polygon_geojson_path(polygon_id, project_name=project_name, user_id=user_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}", encoding="utf-8")  # simulates open()'s truncate/create succeeding
            created_path["path"] = path
            raise OSError("simulated failure partway through the write")

        monkeypatch.setattr(sp, "save_polygon_geojson", _partial_write_then_fail)

        data = BytesIO(json.dumps({"type": "Polygon", "coordinates": [VALID_SQUARE_COORDS]}).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "will_fail.geojson")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 500
        assert created_path, "test setup didn't actually simulate a partial write"
        assert not created_path["path"].exists(), "the partially-written file was left orphaned, not rolled back"
        us = sp.get_user_state(DEV_USER_ID)
        assert us.coverage_polygons == []

    def test_import_repairs_self_intersecting_spike_instead_of_rejecting(self):
        # Regression test for a real report: importing gujarat.geojson /
        # karnataka.geojson / punjab.geojson / uttar_pradesh.geojson (real
        # boundary files in astra-data/data/boundaries/india/) was rejected
        # with "self-intersecting edges" — turned out to be a single
        # near-zero-area "spike" self-touch from shapefile-to-GeoJSON
        # coordinate-precision snapping, not a genuinely malformed shape.
        # This must now be auto-repaired (with a warning), not rejected.
        spike_square = [
            [0, 0], [10, 0], [10, 10], [5, 10], [5, 10.001], [5.001, 10], [0, 10], [0, 0],
        ]
        feature = {
            "type": "Feature",
            "properties": {"name": "Spiky"},
            "geometry": {"type": "Polygon", "coordinates": [spike_square]},
        }
        data = BytesIO(json.dumps(feature).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "spiky.geojson")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 200
        assert any("self-intersecting" in w.lower() for w in body["warnings"])
        # CODE-05: the warning must quantify what was discarded, not just
        # say "repaired automatically" with no indication of how much (or
        # how little) was thrown away. This spike case discards a
        # negligible sliver, so the reported figure should read as ~0.
        matching = [w for w in body["warnings"] if "self-intersecting" in w.lower()]
        assert any("km²" in w for w in matching), matching
        assert any("discarded 0.00 km²" in w for w in matching), matching
        entry = body["polygons"][0]
        assert entry["polygon"]["area_km2"] > 0

        from shapely.geometry import LinearRing

        saved_ring = entry["geojson"]["geometry"]["coordinates"][0]
        assert LinearRing([tuple(c) for c in saved_ring]).is_simple

    def test_import_repairs_bowtie_and_reports_substantial_discarded_area(self):
        # CODE-05: a genuinely multi-lobed self-intersecting ring (not the
        # negligible-sliver shapefile-precision case above) silently loses a
        # real second lobe the same way — the warning must report that as a
        # meaningfully positive figure, not round it away to ~0.00 km².
        bowtie = [[0.0, 0.0], [10.0, 10.0], [10.0, 0.0], [0.0, 7.0], [0.0, 0.0]]
        feature = {
            "type": "Feature",
            "properties": {"name": "Bowtie"},
            "geometry": {"type": "Polygon", "coordinates": [bowtie]},
        }
        data = BytesIO(json.dumps(feature).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "bowtie.geojson")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 200
        matching = [w for w in body["warnings"] if "self-intersecting" in w.lower()]
        assert matching, body["warnings"]
        assert not any("discarded 0.00 km²" in w for w in matching), matching

    def test_import_unnamed_feature_collection_uses_filename_for_merged_entry(self):
        # Mirrors data/boundaries/japan.geojson: many Polygon features, all
        # with empty properties (no per-feature names at all) — merges into
        # ONE entry (2026-08-26), named from the uploaded filename since no
        # individual feature has a usable name of its own.
        fc = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {},
                    "geometry": {"type": "Polygon", "coordinates": [VALID_SQUARE_COORDS]},
                },
                {
                    "type": "Feature",
                    "properties": {},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]
                        ]
                    },
                },
            ],
        }
        data = BytesIO(json.dumps(fc).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "japan.geojson")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 200
        assert len(body["polygons"]) == 1
        assert body["polygons"][0]["polygon"]["name"] == "japan"
        # veeresh (2026-09-30): the saved file is named after the polygon
        # itself now (sanitized from its name), not a UUID.
        assert body["polygons"][0]["polygon"]["geojson_file"] == "japan.geojson"

    def test_import_single_multipolygon_makes_one_entry(self):
        mp = {
            "type": "MultiPolygon",
            "coordinates": [
                [VALID_SQUARE_COORDS],
                [[[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]],
            ],
        }
        data = BytesIO(json.dumps(mp).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "country.geojson")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 200
        assert len(body["polygons"]) == 1

    def test_import_rejects_non_geojson(self):
        data = BytesIO(b"not json at all")
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "garbage.geojson")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 400

    def test_import_rejects_whole_file_on_any_invalid_polygon(self):
        fc = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"name": "Good"},
                    "geometry": {"type": "Polygon", "coordinates": [VALID_SQUARE_COORDS]},
                },
                {
                    "type": "Feature",
                    "properties": {"name": "Bad_TwoVertices"},
                    "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 1]]]},
                },
            ],
        }
        data = BytesIO(json.dumps(fc).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "mixed.geojson")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 400
        # Nothing should have been saved from the rejected batch.
        us = sp.get_user_state(DEV_USER_ID)
        assert us.coverage_polygons == []

    def test_import_polygon_with_hole_preserves_it_and_reduces_area(self):
        # H3 regression: a donut-shaped Polygon (outer ring + one interior
        # ring / hole) must keep its hole through import, not silently become
        # a solid shape.
        outer = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]
        hole = [[0.4, 0.4], [0.6, 0.4], [0.6, 0.6], [0.4, 0.6], [0.4, 0.4]]
        feature = {
            "type": "Feature",
            "properties": {"name": "Donut"},
            "geometry": {"type": "Polygon", "coordinates": [outer, hole]},
        }
        data = BytesIO(json.dumps(feature).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "donut.geojson")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 200
        entry = body["polygons"][0]
        geometry = entry["geojson"]["geometry"]
        assert geometry["type"] == "Polygon"
        assert len(geometry["coordinates"]) == 2  # outer ring + hole, both preserved

        from polygon_geometry import area_km2, area_km2_with_holes

        outer_lonlat = [(c[0], c[1]) for c in outer]
        hole_lonlat = [(c[0], c[1]) for c in hole]
        expected_area = area_km2_with_holes([outer_lonlat, hole_lonlat])
        assert entry["polygon"]["area_km2"] == pytest.approx(expected_area, rel=1e-6)
        assert entry["polygon"]["area_km2"] < area_km2(outer_lonlat)  # strictly less than the solid shape

    def test_import_feature_collection_preserves_each_feature_own_hole(self):
        # Every FeatureCollection feature merges into one MultiPolygon entry
        # (2026-08-26) but must keep its own hole, not just its outer ring.
        outer_a = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]
        hole_a = [[0.4, 0.4], [0.6, 0.4], [0.6, 0.6], [0.4, 0.6], [0.4, 0.4]]
        outer_b = [[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]
        fc = {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "properties": {"name": "A"}, "geometry": {"type": "Polygon", "coordinates": [outer_a, hole_a]}},
                {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [outer_b]}},
            ],
        }
        data = BytesIO(json.dumps(fc).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "with_hole.geojson")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 200
        assert len(body["polygons"]) == 1
        geometry = body["polygons"][0]["geojson"]["geometry"]
        assert geometry["type"] == "MultiPolygon"
        parts = geometry["coordinates"]
        assert len(parts) == 2
        part_with_hole = next(p for p in parts if len(p) == 2)
        part_without_hole = next(p for p in parts if len(p) == 1)
        assert len(part_with_hole) == 2  # outer + hole
        assert len(part_without_hole) == 1  # outer only

    def test_import_clips_overlap_with_existing_polygon(self):
        overlapping = [[77.55, 12.95], [77.65, 12.95], [77.65, 13.05], [77.55, 13.05], [77.55, 12.95]]
        with APP.test_client() as client:
            client.post("/polygon/save", json={"name": "Existing", "coords": VALID_SQUARE_COORDS})
            resp = client.post(
                "/polygon/import",
                data={"file": (_geojson_file(overlapping, "Imported"), "overlap.geojson")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 200
        body = resp.get_json()
        assert "'Imported' overlaps 'Existing'" in body["warnings"][0]
        us = sp.get_user_state(DEV_USER_ID)
        assert len(us.coverage_polygons) == 2

        imported_shape = pg_multipart_shape(pi.polygon_parts_lonlat(body["polygons"][0]["geojson"]))
        assert imported_shape.contains(Point(77.58, 12.98)) is False
        assert imported_shape.contains(Point(77.63, 13.03)) is True

    def test_import_rejects_fully_contained_overlap(self):
        with APP.test_client() as client:
            client.post("/polygon/save", json={"name": "Existing", "coords": VALID_SQUARE_COORDS})
            resp = client.post(
                "/polygon/import",
                data={"file": (_geojson_file(VALID_SQUARE_COORDS, "Duplicate"), "duplicate.geojson")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 400
        assert "entirely contained within the already-saved polygon 'Existing'" in resp.get_json()["errors"][0]
        us = sp.get_user_state(DEV_USER_ID)
        assert len(us.coverage_polygons) == 1  # only the pre-existing one

    def test_import_clips_overlapping_sibling_features_within_same_file(self):
        # V2-09 fix (2026-08-10), still in effect after the 2026-08-26
        # merge-to-one-entry change: two overlapping features in the SAME
        # file must still clip against each other (earlier-in-file wins)
        # before being merged into the single final entry — otherwise the
        # merged MultiPolygon would have two overlapping parts and fail
        # validation outright instead of resolving cleanly.
        overlapping = [[77.55, 12.95], [77.65, 12.95], [77.65, 13.05], [77.55, 13.05], [77.55, 12.95]]
        fc = {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "properties": {"name": "First"}, "geometry": {"type": "Polygon", "coordinates": [VALID_SQUARE_COORDS]}},
                {"type": "Feature", "properties": {"name": "Second"}, "geometry": {"type": "Polygon", "coordinates": [overlapping]}},
            ],
        }
        data = BytesIO(json.dumps(fc).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "siblings.geojson")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 200
        body = resp.get_json()
        assert len(body["polygons"]) == 1
        assert any("'Second' overlaps 'First'" in w for w in body["warnings"])

        merged_shape = pg_multipart_shape(pi.polygon_parts_lonlat(body["polygons"][0]["geojson"]))

        # "First" (earlier in the file) keeps its full original shape, so its
        # area is still present in the merged whole.
        assert merged_shape.contains(Point(77.58, 12.98)) is True
        # The overlap itself only counts once (First's copy), and "Second"'s
        # own exclusive (non-overlapping) area is still present too.
        assert merged_shape.contains(Point(77.63, 13.03)) is True

        us = sp.get_user_state(DEV_USER_ID)
        assert len(us.coverage_polygons) == 1

    def test_import_rejects_sibling_feature_fully_contained_in_earlier_one(self):
        fc = {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "properties": {"name": "First"}, "geometry": {"type": "Polygon", "coordinates": [VALID_SQUARE_COORDS]}},
                {"type": "Feature", "properties": {"name": "Duplicate"}, "geometry": {"type": "Polygon", "coordinates": [VALID_SQUARE_COORDS]}},
            ],
        }
        data = BytesIO(json.dumps(fc).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "duplicate_siblings.geojson")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 400
        assert "entirely contained within the already-saved polygon 'First'" in resp.get_json()["errors"][0]
        # Whole-file reject: neither sibling feature was saved, not even "First".
        us = sp.get_user_state(DEV_USER_ID)
        assert us.coverage_polygons == []


class TestPolygonSoftCap:
    """2026-08-09 decision: MAX_POLYGON_LIST_SIZE (50) is a non-blocking soft
    cap — warn and still allow, not a hard reject. Filler entries have no
    corresponding .geojson on disk, which is fine: the overlap check just
    skips any entry it can't load (_load_existing_polygon_parts), and these
    tests are only exercising the cap logic itself, not overlap."""

    def _fill_to_cap(self, us, count):
        for i in range(count):
            us.coverage_polygons.append(
                {
                    "id": f"cap-filler-{i}",
                    "name": f"Filler_{i}",
                    "source": "draw",
                    "geojson_file": f"cap-filler-{i}.geojson",
                    "granularity_km": 1.0,
                    "granularity_auto_suggested": True,
                    "area_km2": 10.0,
                    "results_stale": False,
                }
            )

    def test_save_past_cap_warns_but_still_saves(self):
        with APP.test_client() as client:
            us = sp.get_user_state(DEV_USER_ID)
            self._fill_to_cap(us, sp.MAX_POLYGON_LIST_SIZE)
            resp = client.post("/polygon/save", json={"name": "OneMore", "coords": VALID_SQUARE_COORDS})
        assert resp.status_code == 200
        body = resp.get_json()
        assert any("recommended maximum" in w for w in body.get("warnings", []))
        us = sp.get_user_state(DEV_USER_ID)
        assert len(us.coverage_polygons) == sp.MAX_POLYGON_LIST_SIZE + 1

    def test_import_past_cap_requires_confirmation_before_saving(self):
        """CR-11: an import that would push the list past the cap no longer
        saves silently with a post-hoc warning — it reports needs_confirmation
        and saves nothing until the client resubmits with confirm=1."""
        with APP.test_client() as client:
            us = sp.get_user_state(DEV_USER_ID)
            self._fill_to_cap(us, sp.MAX_POLYGON_LIST_SIZE)

            resp = client.post(
                "/polygon/import",
                data={"file": (_geojson_file(VALID_SQUARE_COORDS, "OneMore"), "onemore.geojson")},
                content_type="multipart/form-data",
            )
            assert resp.status_code == 200
            body = resp.get_json()
            assert body["needs_confirmation"] is True
            assert body["import_count"] == 1
            assert body["current_total"] == sp.MAX_POLYGON_LIST_SIZE
            assert body["projected_total"] == sp.MAX_POLYGON_LIST_SIZE + 1
            assert body["max_recommended"] == sp.MAX_POLYGON_LIST_SIZE
            us = sp.get_user_state(DEV_USER_ID)
            assert len(us.coverage_polygons) == sp.MAX_POLYGON_LIST_SIZE  # nothing saved yet

            resp = client.post(
                "/polygon/import",
                data={
                    "file": (_geojson_file(VALID_SQUARE_COORDS, "OneMore"), "onemore.geojson"),
                    "confirm": "1",
                },
                content_type="multipart/form-data",
            )
        assert resp.status_code == 200
        body = resp.get_json()
        assert "needs_confirmation" not in body
        us = sp.get_user_state(DEV_USER_ID)
        assert len(us.coverage_polygons) == sp.MAX_POLYGON_LIST_SIZE + 1

    def test_save_under_cap_has_no_cap_warning(self):
        with APP.test_client() as client:
            resp = client.post("/polygon/save", json={"name": "Normal", "coords": VALID_SQUARE_COORDS})
        assert resp.status_code == 200
        body = resp.get_json()
        assert "recommended maximum" not in " ".join(body.get("warnings", []))


class TestPolygonImportResourceLimits:
    """GAP-POLY-07 / H7: uploaded-file resource limits, independent of the
    MAX_GRID_POINTS sampling budget (which only bounds generated points, not
    raw uploaded geometry complexity)."""

    def test_oversized_request_rejected_before_parsing(self):
        # A request whose Content-Length exceeds MAX_UPLOAD_BYTES is rejected
        # by the route before request.files is even touched.
        big_payload = b"x" * (pi.MAX_UPLOAD_BYTES + 1)
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (BytesIO(big_payload), "huge.geojson")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 400
        assert "too large" in resp.get_json()["errors"][0]
        us = sp.get_user_state(DEV_USER_ID)
        assert us.coverage_polygons == []

    def test_too_many_features_rejected(self):
        tiny_square = [[0.0, 0.0], [0.0, 0.001], [0.001, 0.001], [0.001, 0.0], [0.0, 0.0]]
        fc = {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [tiny_square]}}
                for _ in range(pi.MAX_IMPORT_FEATURES + 1)
            ],
        }
        data = BytesIO(json.dumps(fc).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "many_features.geojson")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 400
        assert "too many features" in body["errors"][0]

    def test_too_many_vertices_rejected(self):
        # One ring with far more points than MAX_IMPORT_VERTICES allows, still
        # geometrically a valid (if absurdly oversampled) square. Coordinates
        # are rounded to keep the serialized file well under MAX_UPLOAD_BYTES
        # so this exercises the vertex-count check, not the byte-size check.
        n = pi.MAX_IMPORT_VERTICES + 100
        ring = [[round(i / n * 0.001, 6), 0.0] for i in range(n)]
        ring.append(ring[0])
        fc = {"type": "Feature", "properties": {}, "geometry": {"type": "Polygon", "coordinates": [ring]}}
        data = BytesIO(json.dumps(fc).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "many_vertices.geojson")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 400
        assert "too many vertices" in body["errors"][0]

    def test_deeply_nested_json_rejected_cleanly(self):
        # A small but pathologically deep-nested JSON array — not valid GeoJSON,
        # but must fail as a clean 400, not an uncaught RecursionError/500.
        nested = "[" * 5000 + "]" * 5000
        data = BytesIO(nested.encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "deep.geojson")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 400
        assert "Unsupported file format" in resp.get_json()["errors"][0]

    def test_ordinary_import_within_limits_still_succeeds(self):
        # Confirms the new limits don't affect a normal, well-within-bounds import.
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (_geojson_file(VALID_SQUARE_COORDS, "Normal"), "normal.geojson")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 200
        assert resp.get_json()["polygons"][0]["polygon"]["name"] == "Normal"


class TestSinglePolygonPointBudget:
    def test_large_polygon_at_fine_granularity_gets_coarsened(self):
        # ~1deg x 1deg (~12,000 km2) at the finest allowed granularity (0.25 km)
        # would need roughly 190,000+ points — well over the MAX_GRID_POINTS budget.
        # A lone large polygon is caught by the combined-total budget in
        # coarsen_polygons_to_budget() alone (sum == this polygon's own count);
        # there is no separate per-polygon cap.
        large_square = [[77.0, 12.0], [78.0, 12.0], [78.0, 13.0], [77.0, 13.0], [77.0, 12.0]]
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Huge", "coords": large_square})
            poly_id = save_resp.get_json()["id"]
            client.put(f"/polygon/{poly_id}", json={"granularity_km": 0.25})

        us = sp.get_user_state(DEV_USER_ID)
        requested_step = us.coverage_polygons[0]["granularity_km"]
        assert requested_step == 0.25  # sanity check the PUT took effect

        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None
        assert len(regions) == 1
        assert regions[0]["step_km"] > requested_step  # coarsened up from what was requested
        # V2-04: the pre-coarsening value must still be recoverable alongside
        # the effective one, not just overwritten.
        assert regions[0]["requested_step_km"] == requested_step

        from polygon_geometry import estimate_point_count

        final_count = estimate_point_count(regions[0]["bbox"], regions[0]["step_km"], regions[0]["center_lat"])
        # coarsen_polygons_to_budget's sqrt-scale is an estimate, not an exact
        # cap — per-axis grid-dimension rounding can push the actual count
        # slightly over the budget. Assert "brought close to budget", not an
        # exact ceiling.
        assert final_count <= sp.MAX_GRID_POINTS * 1.05

    def test_small_polygon_unaffected_by_budget(self):
        with APP.test_client() as client:
            client.post("/polygon/save", json={"name": "Small", "coords": VALID_SQUARE_COORDS})

        us = sp.get_user_state(DEV_USER_ID)
        requested_step = us.coverage_polygons[0]["granularity_km"]
        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None
        assert regions[0]["step_km"] == requested_step  # unchanged — well under budget
        assert regions[0]["requested_step_km"] == requested_step

    def test_massive_polygon_coarsening_is_clamped_at_max_granularity(self):
        # V2-04 fix (2026-08-10): a scale factor large enough to otherwise
        # push step_km well past MAX_GRANULARITY_KM (25 km) must be clamped
        # there instead, same ceiling already enforced for manual entry.
        # ~90deg x 90deg at the equator, finest allowed granularity -> ~1.6B
        # estimated points -> scale ~126x against MAX_GRID_POINTS -> unclamped
        # target ~32 km, well past the 25 km ceiling (comfortable margin over
        # estimate rounding). Sized against the live MAX_GRID_POINTS budget,
        # not a hardcoded assumption of it — see config_ui.MAX_GRID_POINTS.
        huge_square = [[10.0, -45.0], [100.0, -45.0], [100.0, 45.0], [10.0, 45.0], [10.0, -45.0]]
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Massive", "coords": huge_square})
            poly_id = save_resp.get_json()["id"]
            client.put(f"/polygon/{poly_id}", json={"granularity_km": 0.25})

        us = sp.get_user_state(DEV_USER_ID)
        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None
        assert regions[0]["step_km"] == sp.MAX_GRANULARITY_KM
        assert regions[0]["requested_step_km"] == 0.25

    def test_small_polygon_at_coarse_manual_granularity_is_refined_to_min_points(self):
        # V2-05 fix (2026-08-10): refine_for_min_points() is now actually
        # wired in (previously imported but never called anywhere) — a small
        # polygon manually set to a very coarse granularity must still end up
        # with at least 3 sample points, not be left at 0-2. Refinement is
        # applied per-COMPONENT (regions[0]["components"][0]), not to the
        # region's own top-level step_km, which stays the pre-refine
        # representative value by design (see _build_polygon_regions()).
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "TinyCoarse", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]
            client.put(f"/polygon/{poly_id}", json={"granularity_km": 25.0})

        us = sp.get_user_state(DEV_USER_ID)
        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None
        comp = regions[0]["components"][0]
        assert comp["step_km"] < 25.0  # refined down from the coarse manual setting

        from polygon_geometry import estimate_point_count

        assert estimate_point_count(comp["bbox"], comp["step_km"], comp["center_lat"]) >= 3

    def test_single_part_polygon_has_one_component_matching_its_own_bbox(self):
        with APP.test_client() as client:
            client.post("/polygon/save", json={"name": "Single", "coords": VALID_SQUARE_COORDS})

        us = sp.get_user_state(DEV_USER_ID)
        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None
        assert len(regions[0]["components"]) == 1
        assert regions[0]["components"][0]["bbox"] == regions[0]["bbox"]

    def test_scattered_multipolygon_import_gets_one_whole_bbox_component(self):
        # 2026-08-25: imported polygons compute like a country preset — ONE
        # component spanning the whole shape's bbox, regardless of how many
        # connected parts it has (superseded V2-05's per-part split for
        # imports specifically; see _build_polygon_regions()'s docstring).
        far_part = [[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]
        mp = {"type": "MultiPolygon", "coordinates": [[VALID_SQUARE_COORDS], [far_part]]}
        data = BytesIO(json.dumps(mp).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "scattered.geojson")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 200
        assert len(resp.get_json()["polygons"]) == 1  # still one entry — a single MultiPolygon

        us = sp.get_user_state(DEV_USER_ID)
        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None
        components = regions[0]["components"]
        assert len(components) == 1

        # The single component's bbox spans both parts — same as the
        # whole-polygon bbox kept for camera framing.
        assert components[0]["bbox"] == regions[0]["bbox"]
        assert regions[0]["bbox"][0] <= 10.0
        assert regions[0]["bbox"][2] >= 77.5

    def test_scattered_multipolygon_import_budget_reflects_whole_envelope(self):
        # 2026-08-25: since imports now sample one bbox spanning the whole
        # shape (see above), the combined point budget is now driven by that
        # whole envelope's area, not by each small part's own tight area —
        # two tiny far-apart parts can still coarsen heavily because the
        # single bbox between them is huge.
        far_part = [[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]
        mp = {"type": "MultiPolygon", "coordinates": [[VALID_SQUARE_COORDS], [far_part]]}
        data = BytesIO(json.dumps(mp).encode("utf-8"))
        with APP.test_client() as client:
            client.post(
                "/polygon/import",
                data={"file": (data, "scattered.geojson")},
                content_type="multipart/form-data",
            )

        us = sp.get_user_state(DEV_USER_ID)
        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None
        # The whole-envelope bbox at the auto-suggested (fine) granularity
        # blows well past MAX_GRID_POINTS, so it must have been coarsened.
        assert regions[0]["step_km"] > regions[0]["requested_step_km"]

    def test_scattered_multipolygon_drawn_gets_one_tight_component_per_part(self):
        # Drawn polygons are unaffected by the 2026-08-25 import change — a
        # MultiPolygon with source="draw" (e.g. from overlap-clipping an
        # existing polygon) still gets one component per part, each with its
        # own tight bbox, per V2-05's original reasoning. Constructed
        # directly (bypassing the draw-and-clip UI flow) since drawing only
        # ever produces a MultiPolygon via clipping.
        far_part = [[10.0, 10.0], [10.1, 10.0], [10.1, 10.1], [10.0, 10.1], [10.0, 10.0]]
        parts = [[VALID_SQUARE_COORDS], [far_part]]
        poly_id = "drawn-scattered-test"
        feature = {
            "type": "Feature",
            "properties": {"name": "DrawnScattered"},
            "geometry": {"type": "MultiPolygon", "coordinates": parts},
        }
        us = sp.get_user_state(DEV_USER_ID)
        sp.save_polygon_geojson(poly_id, feature, user_id=DEV_USER_ID)
        us.coverage_polygons.append(
            {
                "id": poly_id,
                "name": "DrawnScattered",
                "source": "draw",
                "geojson_file": f"{poly_id}.geojson",
                "granularity_km": 1.0,
                "granularity_auto_suggested": False,
                "area_km2": 100.0,
            }
        )

        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None
        components = regions[0]["components"]
        assert len(components) == 2

        near_bboxes = [c["bbox"] for c in components if c["bbox"][0] < 50]
        far_bboxes = [c["bbox"] for c in components if c["bbox"][0] >= 50]
        assert len(near_bboxes) == 1 and len(far_bboxes) == 1
        assert near_bboxes[0][2] < 78.0
        assert far_bboxes[0][0] >= 9.9

    def test_each_component_gets_its_own_min_points_refinement(self):
        # V2-05 fix: components can now diverge — a tiny part manually forced
        # to a coarse granularity still gets refined to >=3 points on its
        # OWN bbox, independent of its sibling part's size.
        # ~1.6km x 1.6km (~2.7 km2) at this latitude — comfortably above
        # MIN_POLYGON_AREA_KM2 (1 km2), still small enough to need refinement
        # once forced to a 5 km grid step below.
        tiny_far_part = [[10.0, 10.0], [10.015, 10.0], [10.015, 10.015], [10.0, 10.015], [10.0, 10.0]]
        mp = {"type": "MultiPolygon", "coordinates": [[VALID_SQUARE_COORDS], [tiny_far_part]]}
        data = BytesIO(json.dumps(mp).encode("utf-8"))
        with APP.test_client() as client:
            save_resp = client.post(
                "/polygon/import",
                data={"file": (data, "scattered.geojson")},
                content_type="multipart/form-data",
            )
            poly_id = save_resp.get_json()["polygons"][0]["polygon"]["id"]
            client.put(f"/polygon/{poly_id}", json={"granularity_km": 5.0})

        us = sp.get_user_state(DEV_USER_ID)
        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None

        from polygon_geometry import estimate_point_count

        for comp in regions[0]["components"]:
            assert estimate_point_count(comp["bbox"], comp["step_km"], comp["center_lat"]) >= 3

    def test_scattered_import_with_tiny_land_ratio_still_gets_real_min_points(self):
        # N1 regression (2026-08-27): before the fix, the >=3-points check ran
        # estimate_point_count() against the import's raw whole-bbox — for a
        # multi-part shape whose real land is a tiny fraction of that bbox
        # (two small parts far apart, like a country's scattered islands),
        # the raw estimate always looked like "plenty of points" so this
        # check never fired, yet filter_points_to_shape() later dropped every
        # sample point outside the actual land — silently leaving <3 real
        # points. area_ratio-aware refinement must actually reach >=3 REAL
        # (post-filter) points here, not just satisfy a raw-bbox estimate.
        # A small far-apart part ~1deg away (not tens of degrees, unlike the
        # extreme-scatter test below) keeps the combined bbox modest enough
        # that reaching real min-points refinement doesn't need this test's
        # max_raw_points safety cap to kick in — isolating "does the
        # shape-aware refine actually work" from "does the cap engage."
        far_part = [[78.5, 12.90], [78.6, 12.90], [78.6, 13.00], [78.5, 13.00], [78.5, 12.90]]
        mp = {"type": "MultiPolygon", "coordinates": [[VALID_SQUARE_COORDS], [far_part]]}
        data = BytesIO(json.dumps(mp).encode("utf-8"))
        with APP.test_client() as client:
            save_resp = client.post(
                "/polygon/import",
                data={"file": (data, "scattered_sparse.geojson")},
                content_type="multipart/form-data",
            )
            poly_id = save_resp.get_json()["polygons"][0]["polygon"]["id"]
            client.put(f"/polygon/{poly_id}", json={"granularity_km": 25.0})

        us = sp.get_user_state(DEV_USER_ID)
        us.progress.messages = []  # isolate from any earlier test's leftover messages
        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None
        assert len(regions[0]["components"]) == 1
        comp = regions[0]["components"][0]

        from polygon_geometry import component_area_ratio, estimate_point_count, filter_points_to_shape

        area_ratio = component_area_ratio(comp["bbox"], comp["parts"])
        # At the originally-requested (pre-refine) 25 km step, the OLD
        # raw-bbox check would have seen "plenty of points" and skipped
        # refinement entirely, even though the shape-aware count was already
        # short — proving this scenario actually exercises the N1 fix path.
        assert estimate_point_count(comp["bbox"], 25.0, comp["center_lat"]) >= 3
        assert estimate_point_count(comp["bbox"], 25.0, comp["center_lat"], area_ratio) < 3
        assert comp["step_km"] < 25.0  # confirms refinement actually engaged

        # Build the same lat/lon grid estimate_point_count()/build_coverage_grid()
        # imply for this bbox+step (not via build_na_grid(), which applies its
        # own separate, pre-existing, non-shape-aware MAX_GRID_POINTS
        # recoarsening for the "no satellite visible" fallback path — a
        # different, already-existing quirk unrelated to this fix).
        min_lon, min_lat, max_lon, max_lat = comp["bbox"]
        step_km = comp["step_km"]
        lat_km_to_deg = 1.0 / 110.574
        lon_km_to_deg = 1.0 / (111.320 * math.cos(math.radians(comp["center_lat"])) + 1e-6)
        lat_steps = int((max_lat - min_lat) / (step_km * lat_km_to_deg)) + 1
        lon_steps = int((max_lon - min_lon) / (step_km * lon_km_to_deg)) + 1
        raw_grid = [
            {"lat": min_lat + i * step_km * lat_km_to_deg, "lon": min_lon + j * step_km * lon_km_to_deg}
            for i in range(lat_steps)
            for j in range(lon_steps)
        ]
        real_points = filter_points_to_shape(raw_grid, comp["parts"])
        assert len(real_points) >= 3  # the actual spec promise, not just a raw-bbox estimate
        assert not any("very little area" in m for m in us.progress.messages)

    def test_extremely_sparse_import_warns_instead_of_exploding_the_grid(self):
        # N1 fix's safety valve: when a shape is so sparse relative to its
        # bbox that reaching 3 real points would need a multi-million-point
        # raw grid, refine_for_min_points()'s max_raw_points cap must stop it
        # (bounded compute) and the caller must surface an explicit warning —
        # not silently report near-0% coverage as if it were a normal result.
        tiny_a = [[70.0, 10.0], [70.01, 10.0], [70.01, 10.01], [70.0, 10.01], [70.0, 10.0]]
        tiny_b = [[95.0, 30.0], [95.01, 30.0], [95.01, 30.01], [95.0, 30.01], [95.0, 30.0]]
        mp = {"type": "MultiPolygon", "coordinates": [[tiny_a], [tiny_b]]}
        data = BytesIO(json.dumps(mp).encode("utf-8"))
        with APP.test_client() as client:
            resp = client.post(
                "/polygon/import",
                data={"file": (data, "sparse_islands.geojson")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 200

        us = sp.get_user_state(DEV_USER_ID)
        us.progress.messages = []
        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None
        comp = regions[0]["components"][0]

        from polygon_geometry import estimate_point_count

        # Bounded, not exploded: stays within a small multiple of the
        # combined-run budget rather than shrinking toward the 1-metre floor.
        raw_estimate = estimate_point_count(comp["bbox"], comp["step_km"], comp["center_lat"])
        assert raw_estimate <= sp.MAX_GRID_POINTS * 3
        assert any("very little area" in m and regions[0]["name"] in m for m in us.progress.messages)

    def test_refinement_pushing_total_back_over_budget_is_disclosed(self):
        # GAP-V4-01 regression: coarsen_polygons_to_budget() brings the
        # combined total under MAX_GRID_POINTS BEFORE the >=3-points refine
        # runs; refine is allowed to undo that (spec promise wins), but
        # nothing previously re-checked or disclosed the real post-refine
        # total. Several sparse imports, each needing aggressive refinement,
        # must produce an explicit "back over budget" message — not leave it
        # silently unmonitored.
        us = sp.get_user_state(DEV_USER_ID)
        with APP.test_client() as client:
            for i in range(3):
                lon_base = -170.0 + i * 40.0
                tiny_a = [
                    [lon_base, 10.0], [lon_base + 0.01, 10.0],
                    [lon_base + 0.01, 10.01], [lon_base, 10.01], [lon_base, 10.0],
                ]
                tiny_b = [
                    [lon_base + 25.0, 30.0], [lon_base + 25.01, 30.0],
                    [lon_base + 25.01, 30.01], [lon_base + 25.0, 30.01], [lon_base + 25.0, 30.0],
                ]
                mp = {"type": "MultiPolygon", "coordinates": [[tiny_a], [tiny_b]]}
                data = BytesIO(json.dumps(mp).encode("utf-8"))
                client.post(
                    "/polygon/import",
                    data={"file": (data, f"sparse{i}.geojson")},
                    content_type="multipart/form-data",
                )

        us = sp.get_user_state(DEV_USER_ID)
        us.progress.messages = []
        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None

        from polygon_geometry import estimate_point_count

        final_total = sum(
            estimate_point_count(comp["bbox"], comp["step_km"], comp["center_lat"])
            for region in regions
            for comp in region["components"]
        )
        assert final_total > sp.MAX_GRID_POINTS  # sanity: refinement really did push it back over
        assert any(
            "back over the" in m and f"{final_total:,}" in m for m in us.progress.messages
        )


class TestPolygonProjectLoadRestore:
    """Loading a saved project must repopulate us.coverage_polygons (the
    server-side session state _build_polygon_regions() actually reads at run
    time) from the project's own saved polygons — not just return metadata for
    the UI to display cosmetically. Before this fix, load_project() confirmed
    each geojson file existed but never restored session state, so Run
    Simulation used whatever was ALREADY in us.coverage_polygons (empty, or
    leftover from a different project/session) while the Polygon List UI
    showed the loaded project's polygons — a display/behavior mismatch that
    let an unexpected polygon (and its own, different granularity_km) drive
    the actual run without any visible indication."""

    PROJECT_NAME = "test_polygon_load_restore_project"

    @pytest.fixture(autouse=True)
    def _cleanup_project_dir(self):
        yield
        project_dir = sp.get_project_dir(self.PROJECT_NAME, user_id=DEV_USER_ID)
        if project_dir.exists():
            import shutil

            shutil.rmtree(project_dir, ignore_errors=True)

    def test_loading_a_project_restores_coverage_polygons_from_saved_metadata(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Loaded_Region", "coords": VALID_SQUARE_COORDS})
            assert save_resp.status_code == 200, save_resp.get_json()
            poly_id = save_resp.get_json()["id"]
            client.put(f"/polygon/{poly_id}", json={"granularity_km": 2.0})

            us = sp.get_user_state(DEV_USER_ID)
            polygons_snapshot = [dict(p) for p in us.coverage_polygons]
            assert polygons_snapshot[0]["granularity_km"] == 2.0

            project_data = {
                "name": self.PROJECT_NAME,
                "rf": {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": None},
                "overwrite": True,
                "constellation": {"mode": "synthetic"},
                "analysis": {
                    "mode": "coverage",
                    "coverage": {
                        "area_of_interest_mode": "polygon",
                        "polygons": polygons_snapshot,
                    },
                },
            }
            sp._do_save_project(project_data, DEV_USER_ID)

            # Simulate a completely different (stale) session state — the exact
            # desync condition that used to make the bug invisible: the UI
            # would show "Loaded_Region" after load, but this leftover entry
            # is what a run would actually have used.
            us.coverage_polygons = [
                {
                    "id": "stale-leftover-id",
                    "name": "Stale_Leftover",
                    "source": "draw",
                    "geojson_file": "stale-leftover-id.geojson",
                    "granularity_km": 50.0,
                    "granularity_auto_suggested": False,
                    "area_km2": 999999.0,
                }
            ]

            load_resp = client.get(f"/load_project/{self.PROJECT_NAME}")
            assert load_resp.status_code == 200, load_resp.get_json()

        us = sp.get_user_state(DEV_USER_ID)
        assert len(us.coverage_polygons) == 1
        restored = us.coverage_polygons[0]
        assert restored["id"] == poly_id
        assert restored["name"] == "Loaded_Region"
        assert restored["granularity_km"] == 2.0

        # And the geometry file must actually be back in Current/ — not just
        # the metadata dict — or _build_polygon_regions() would fail to load it.
        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None
        assert len(regions) == 1
        assert regions[0]["id"] == poly_id
        assert regions[0]["step_km"] == 2.0

    def test_loading_a_project_with_a_missing_geojson_warns_and_excludes_it(self):
        # V2-12 fix (2026-08-10): a polygon whose .geojson file is missing
        # from the project folder at load time must (a) be excluded from
        # us.coverage_polygons (already correct before this fix), (b) be
        # reported via a polygon_restore_warning naming it (new), and (c)
        # still appear in the response's polygon metadata list with
        # geojson_available: False, so the frontend can flag it rather than
        # rendering it identically to a healthy polygon.
        with APP.test_client() as client:
            good_resp = client.post("/polygon/save", json={"name": "Healthy", "coords": VALID_SQUARE_COORDS})
            good_id = good_resp.get_json()["id"]
            far_away = [[20.0, 20.0], [20.1, 20.0], [20.1, 20.1], [20.0, 20.1], [20.0, 20.0]]
            broken_resp = client.post("/polygon/save", json={"name": "Broken", "coords": far_away})
            broken_id = broken_resp.get_json()["id"]

            us = sp.get_user_state(DEV_USER_ID)
            polygons_snapshot = [dict(p) for p in us.coverage_polygons]

            project_data = {
                "name": self.PROJECT_NAME,
                "rf": {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": None},
                "overwrite": True,
                "constellation": {"mode": "synthetic"},
                "analysis": {
                    "mode": "coverage",
                    "coverage": {
                        "area_of_interest_mode": "polygon",
                        "polygons": polygons_snapshot,
                    },
                },
            }
            sp._do_save_project(project_data, DEV_USER_ID)

            # Simulate the broken polygon's saved geometry file being
            # missing/corrupted in the project folder itself (distinct from
            # Current/, which still has a healthy copy at this point).
            project_dir = sp.get_project_dir(self.PROJECT_NAME, user_id=DEV_USER_ID)
            (project_dir / f"{broken_id}.geojson").unlink()

            load_resp = client.get(f"/load_project/{self.PROJECT_NAME}")
            assert load_resp.status_code == 200, load_resp.get_json()
            body = load_resp.get_json()

        assert "Broken" in body.get("polygon_restore_warning", "")
        assert "Healthy" not in body["polygon_restore_warning"]

        response_polygons = {p["id"]: p for p in body["analysis"]["coverage"]["polygons"]}
        assert response_polygons[good_id]["geojson_available"] is True
        assert response_polygons[broken_id]["geojson_available"] is False

        us = sp.get_user_state(DEV_USER_ID)
        assert len(us.coverage_polygons) == 1
        assert us.coverage_polygons[0]["id"] == good_id

    def test_loading_a_project_with_all_geojson_present_has_no_warning(self):
        with APP.test_client() as client:
            client.post("/polygon/save", json={"name": "Healthy", "coords": VALID_SQUARE_COORDS})
            us = sp.get_user_state(DEV_USER_ID)
            polygons_snapshot = [dict(p) for p in us.coverage_polygons]

            project_data = {
                "name": self.PROJECT_NAME,
                "rf": {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": None},
                "overwrite": True,
                "constellation": {"mode": "synthetic"},
                "analysis": {
                    "mode": "coverage",
                    "coverage": {
                        "area_of_interest_mode": "polygon",
                        "polygons": polygons_snapshot,
                    },
                },
            }
            sp._do_save_project(project_data, DEV_USER_ID)

            load_resp = client.get(f"/load_project/{self.PROJECT_NAME}")
            assert load_resp.status_code == 200, load_resp.get_json()
            body = load_resp.get_json()

        assert "polygon_restore_warning" not in body
