"""Confirms a polygon's GeoJSON file survives save_project() -> load_project(),
copied from the user's Current folder into the saved project folder, with
config.json holding only the filename reference (never the geometry blob).
"""

import json
import os
import shutil
import tempfile
from pathlib import Path

os.environ["TESTING"] = "1"

import pytest

import satellite_planner as sp
from satellite_planner import APP

DEV_USER_ID = "dev-local-user"
TEST_PROJECT_NAME = "PolygonPersistenceTestProject"

VALID_SQUARE_COORDS = [
    [77.50, 12.90],
    [77.60, 12.90],
    [77.60, 13.00],
    [77.50, 13.00],
    [77.50, 12.90],
]


@pytest.fixture(autouse=True)
def _cleanup():
    us = sp.get_user_state(DEV_USER_ID)
    us.coverage_polygons = []
    yield
    us = sp.get_user_state(DEV_USER_ID)
    for entry in us.coverage_polygons:
        sp.delete_polygon_geojson(entry["geojson_file"][: -len(".geojson")], user_id=DEV_USER_ID)
    us.coverage_polygons = []
    project_dir = sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID)
    if project_dir.exists():
        shutil.rmtree(project_dir)


def _minimal_coverage_config(polygon_entry: dict) -> dict:
    return {
        "name": TEST_PROJECT_NAME,
        "rf": {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": None},
        "constellation": {"mode": "synthetic"},
        "analysis": {
            "mode": "coverage",
            "coverage": {
                "area_of_interest_mode": "polygon",
                "polygons": [
                    {
                        "id": polygon_entry["id"],
                        "name": polygon_entry["name"],
                        "source": "draw",
                        "geojson_file": f"{polygon_entry['id']}.geojson",
                        "granularity_km": polygon_entry.get("granularity_km"),
                        "area_km2": polygon_entry.get("area_km2"),
                    }
                ],
            },
        },
    }


def test_polygon_geojson_survives_save_and_load():
    with APP.test_client() as client:
        save_resp = client.post("/polygon/save", json={"name": "Bengaluru_Region", "coords": VALID_SQUARE_COORDS})
        assert save_resp.status_code == 200
        polygon_entry = save_resp.get_json()["polygon"]
        poly_id = save_resp.get_json()["id"]

        # Sanity: file exists in Current/ before save_project runs. Named
        # after the polygon itself now (2026-09-30), not its id.
        current_path = sp.get_polygon_geojson_path(
            polygon_entry["geojson_file"][: -len(".geojson")], user_id=DEV_USER_ID
        )
        assert current_path.exists()

        config = _minimal_coverage_config(polygon_entry)

        # Call the actual save implementation directly (synchronously) rather than
        # via the async POST /save_project + poll /save_progress dance, since that
        # runs on a background thread with no existing unit-test precedent to poll
        # against — this still exercises exactly the code path this change touched.
        sp._do_save_project(dict(config), user_id=DEV_USER_ID)

    project_dir = sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID)
    config_path = project_dir / "config.json"
    assert config_path.exists()

    saved_geojson_path = project_dir / f"{poly_id}.geojson"
    assert saved_geojson_path.exists(), "polygon geojson must be copied into the project folder on save"

    with open(config_path, encoding="utf-8") as f:
        saved_config = json.load(f)

    saved_polygons = saved_config["analysis"]["coverage"]["polygons"]
    assert len(saved_polygons) == 1
    assert saved_polygons[0]["geojson_file"] == f"{poly_id}.geojson"
    # The geometry itself must never be inlined into config.json.
    assert "geojson" not in saved_polygons[0]
    assert "geometry" not in saved_polygons[0]

    # Now exercise load_project() and confirm it reports the file as available.
    with APP.test_client() as client:
        load_resp = client.get(f"/load_project/{TEST_PROJECT_NAME}")
    assert load_resp.status_code == 200
    loaded = load_resp.get_json()
    loaded_polygons = loaded["analysis"]["coverage"]["polygons"]
    assert loaded_polygons[0]["geojson_available"] is True

    # And the file on disk really is the same geometry that was drawn.
    with open(saved_geojson_path, encoding="utf-8") as f:
        on_disk = json.load(f)
    assert on_disk["geometry"]["type"] == "Polygon"
    assert on_disk["geometry"]["coordinates"][0][0] == VALID_SQUARE_COORDS[0]


def _reset_save_progress(us) -> None:
    us.save_progress = {
        "active": True,
        "messages": [],
        "complete": False,
        "success": False,
        "error": None,
        "result": None,
    }


class TestResultsStaleSaveWarning:
    """H9: a copied coverage_grid.csv reflects whichever polygon shapes and
    granularity were current the last time a simulation actually ran. If a
    polygon's geometry or granularity has since been edited (results_stale,
    renamed from geometry_dirty on 2026-08-10 when granularity changes were
    added to what it tracks) without a fresh run, saving must warn — not
    block — since the copied CSV no longer matches what's being saved
    alongside it."""

    def test_save_warns_when_polygon_never_run_since_creation(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Dirty_Region", "coords": VALID_SQUARE_COORDS})
            polygon_entry = save_resp.get_json()["polygon"]

        us = sp.get_user_state(DEV_USER_ID)
        assert us.coverage_polygons[0]["results_stale"] is True  # never computed against yet
        _reset_save_progress(us)

        # The coverage run's exports, as the save route hands them to the thread.
        exports_dir = Path(tempfile.mkdtemp(prefix="astra-run-snapshot-"))
        (exports_dir / "coverage_grid.csv").write_text("lat,lon,rx\n", encoding="utf-8")
        binding = {"run_id": "coverage-run", "replay": None, "exports_dir": exports_dir, "warnings": []}
        sp._do_save_project(dict(_minimal_coverage_config(polygon_entry)), user_id=DEV_USER_ID, run_binding=binding)

        messages = " ".join(us.save_progress["messages"])
        assert "geometry or grid granularity has changed since the last simulation run" in messages
        assert "Dirty_Region" in messages

    def test_save_warns_when_only_granularity_changed_since_last_run(self):
        # H9/V2-02 fix (2026-08-10): a granularity-only PUT must warn at save
        # time too, not just a geometry edit.
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Gran_Region", "coords": VALID_SQUARE_COORDS})
            poly_id = save_resp.get_json()["id"]

        us = sp.get_user_state(DEV_USER_ID)
        us.coverage_polygons[0]["results_stale"] = False  # simulate: a run already happened
        _reset_save_progress(us)

        with APP.test_client() as client:
            put_resp = client.put(f"/polygon/{poly_id}", json={"granularity_km": 2.0})
        polygon_entry = put_resp.get_json()["polygon"]

        # The coverage run's exports, as the save route hands them to the thread.
        exports_dir = Path(tempfile.mkdtemp(prefix="astra-run-snapshot-"))
        (exports_dir / "coverage_grid.csv").write_text("lat,lon,rx\n", encoding="utf-8")
        binding = {"run_id": "coverage-run", "replay": None, "exports_dir": exports_dir, "warnings": []}
        sp._do_save_project(dict(_minimal_coverage_config(polygon_entry)), user_id=DEV_USER_ID, run_binding=binding)

        messages = " ".join(us.save_progress["messages"])
        assert "geometry or grid granularity has changed since the last simulation run" in messages
        assert "Gran_Region" in messages

    def test_save_does_not_warn_once_polygon_marked_clean(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Clean_Region", "coords": VALID_SQUARE_COORDS})
            polygon_entry = save_resp.get_json()["polygon"]

        us = sp.get_user_state(DEV_USER_ID)
        us.coverage_polygons[0]["results_stale"] = False  # simulate: a run already happened
        _reset_save_progress(us)

        # The coverage run's exports, as the save route hands them to the thread.
        exports_dir = Path(tempfile.mkdtemp(prefix="astra-run-snapshot-"))
        (exports_dir / "coverage_grid.csv").write_text("lat,lon,rx\n", encoding="utf-8")
        binding = {"run_id": "coverage-run", "replay": None, "exports_dir": exports_dir, "warnings": []}
        sp._do_save_project(dict(_minimal_coverage_config(polygon_entry)), user_id=DEV_USER_ID, run_binding=binding)

        messages = " ".join(us.save_progress["messages"])
        assert "has changed since the last simulation run" not in messages

    def test_save_does_not_warn_when_no_csv_exists_yet(self):
        # A brand-new polygon that's never been run has nothing stale to warn
        # about if there's no coverage_grid.csv in Current at all.
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "NeverRun_Region", "coords": VALID_SQUARE_COORDS})
            polygon_entry = save_resp.get_json()["polygon"]

        us = sp.get_user_state(DEV_USER_ID)
        assert us.coverage_polygons[0]["results_stale"] is True
        _reset_save_progress(us)

        current_dir = sp.get_project_dir(sp.CURRENT_PROJECT_FOLDER, user_id=DEV_USER_ID)
        stale_csv = current_dir / "coverage_grid.csv"
        if stale_csv.exists():
            stale_csv.unlink()

        sp._do_save_project(dict(_minimal_coverage_config(polygon_entry)), user_id=DEV_USER_ID)

        messages = " ".join(us.save_progress["messages"])
        assert "geometry has changed" not in messages


class TestEffectiveGranularityPersistence:
    """V3-02: the requested granularity_km round-trips through project save/
    load already, but the ACTUAL step_km a run used (after budget-
    coarsening/min-points-refinement) previously only ever appeared in live
    response payloads — a saved project/CSV had no record of the spacing
    that actually produced its own results."""

    def test_save_persists_server_computed_effective_value_even_if_client_omits_it(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Eff_Region", "coords": VALID_SQUARE_COORDS})
            polygon_entry = save_resp.get_json()["polygon"]

        us = sp.get_user_state(DEV_USER_ID)
        assert us.coverage_polygons[0].get("effective_granularity_km") is None  # not yet computed by any run
        regions, error = sp._build_polygon_regions(us, DEV_USER_ID, emit_progress=False)
        assert error is None
        server_value = us.coverage_polygons[0]["effective_granularity_km"]
        assert server_value == regions[0]["step_km"]
        assert server_value is not None

        _reset_save_progress(us)
        current_dir = sp.get_project_dir(sp.CURRENT_PROJECT_FOLDER, user_id=DEV_USER_ID)
        current_dir.mkdir(parents=True, exist_ok=True)
        csv_path = current_dir / "coverage_grid.csv"
        csv_path.write_text("lat,lon,rx\n", encoding="utf-8")
        try:
            # _minimal_coverage_config() builds the polygon entry WITHOUT
            # effective_granularity_km, simulating a client whose in-memory
            # polygon list hasn't refreshed since the run -- the server must
            # fill it in from us.coverage_polygons regardless.
            client_payload = _minimal_coverage_config(polygon_entry)
            assert "effective_granularity_km" not in client_payload["analysis"]["coverage"]["polygons"][0]
            sp._do_save_project(dict(client_payload), user_id=DEV_USER_ID)
        finally:
            if csv_path.exists():
                csv_path.unlink()

        project_dir = sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID)
        saved_config = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))
        saved_poly = saved_config["analysis"]["coverage"]["polygons"][0]
        assert saved_poly["effective_granularity_km"] == server_value

    def test_load_project_returns_saved_effective_value(self):
        with APP.test_client() as client:
            save_resp = client.post("/polygon/save", json={"name": "Eff_Region2", "coords": VALID_SQUARE_COORDS})
            polygon_entry = save_resp.get_json()["polygon"]

        us = sp.get_user_state(DEV_USER_ID)
        sp._build_polygon_regions(us, DEV_USER_ID, emit_progress=False)
        server_value = us.coverage_polygons[0]["effective_granularity_km"]

        _reset_save_progress(us)
        # The coverage run's exports, as the save route hands them to the thread.
        exports_dir = Path(tempfile.mkdtemp(prefix="astra-run-snapshot-"))
        (exports_dir / "coverage_grid.csv").write_text("lat,lon,rx\n", encoding="utf-8")
        binding = {"run_id": "coverage-run", "replay": None, "exports_dir": exports_dir, "warnings": []}
        sp._do_save_project(dict(_minimal_coverage_config(polygon_entry)), user_id=DEV_USER_ID, run_binding=binding)

        with APP.test_client() as client:
            load_resp = client.get(f"/load_project/{TEST_PROJECT_NAME}")
        assert load_resp.status_code == 200
        loaded_poly = load_resp.get_json()["analysis"]["coverage"]["polygons"][0]
        assert loaded_poly["effective_granularity_km"] == server_value


class TestPathTraversalHardening:
    """CR-01/CODE-08: a polygon's id/geojson_file round-trip through
    config.json, which is attacker-controlled on the
    import-a-project(-config)-then-load-it path. A path-traversal id/
    geojson_file previously flowed unsanitized into a shutil.copy2 source
    (arbitrary-file-read primitive) and destination (arbitrary-file-write
    primitive, suffix pinned to ".geojson"). These confirm both the load and
    save paths now reject a malicious id outright rather than performing the
    copy."""

    def test_load_project_rejects_path_traversal_id(self, tmp_path):
        project_dir = sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID)
        project_dir.mkdir(parents=True, exist_ok=True)

        # A file OUTSIDE the project dir that a traversal id could try to
        # read (copy into Current/) or that a traversal geojson_file could
        # try to overwrite.
        outside_secret = project_dir.parent / "outside_secret.geojson"
        outside_secret.write_text('{"secret": true}', encoding="utf-8")
        try:
            malicious_id = "../outside_secret"
            config = {
                "name": TEST_PROJECT_NAME,
                "rf": {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": None},
                "constellation": {"mode": "synthetic"},
                "analysis": {
                    "mode": "coverage",
                    "coverage": {
                        "area_of_interest_mode": "polygon",
                        "polygons": [
                            {
                                "id": malicious_id,
                                "name": "Evil",
                                "source": "draw",
                                "geojson_file": "../outside_secret.geojson",
                            }
                        ],
                    },
                },
            }
            (project_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")

            with APP.test_client() as client:
                load_resp = client.get(f"/load_project/{TEST_PROJECT_NAME}")
            assert load_resp.status_code == 200
            loaded_polygons = load_resp.get_json()["analysis"]["coverage"]["polygons"]
            assert loaded_polygons[0]["geojson_available"] is False

            # The traversal id must never have been used to build a
            # destination path — the secret file must not have been copied
            # into Current/ under its own name, nor under the literal
            # traversal id (a "../outside_secret".geojson would itself
            # escape Current/ if ever joined unsanitized).
            current_dir = sp.get_project_dir(sp.CURRENT_PROJECT_FOLDER, user_id=DEV_USER_ID)
            assert not (current_dir / "outside_secret.geojson").exists()
            for f in current_dir.glob("*.geojson"):
                assert json.loads(f.read_text(encoding="utf-8")) != {"secret": True}

            us = sp.get_user_state(DEV_USER_ID)
            assert us.coverage_polygons == []
        finally:
            outside_secret.unlink(missing_ok=True)

    def test_load_project_rejects_duplicate_ids(self):
        project_dir = sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID)
        project_dir.mkdir(parents=True, exist_ok=True)
        # GAP-V4-06: must be UUID-shaped -- is_safe_polygon_filename_component()
        # now allowlists that exact shape (every real polygon id is a
        # str(uuid.uuid4())) rather than blocklisting individual unsafe
        # characters, so an arbitrary readable test string no longer passes.
        shared_id = "11111111-1111-4111-8111-111111111111"
        (project_dir / f"{shared_id}.geojson").write_text(
            json.dumps(
                {"type": "Feature", "properties": {"name": "First"}, "geometry": {"type": "Polygon", "coordinates": [VALID_SQUARE_COORDS]}}
            ),
            encoding="utf-8",
        )
        config = {
            "name": TEST_PROJECT_NAME,
            "rf": {"rf_schema_version": 1, "clutter_mode": "disabled", "clutter_percentile": None},
            "constellation": {"mode": "synthetic"},
            "analysis": {
                "mode": "coverage",
                "coverage": {
                    "area_of_interest_mode": "polygon",
                    "polygons": [
                        {"id": shared_id, "name": "First", "source": "draw", "geojson_file": f"{shared_id}.geojson"},
                        {"id": shared_id, "name": "Second", "source": "draw", "geojson_file": f"{shared_id}.geojson"},
                    ],
                },
            },
        }
        (project_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")

        with APP.test_client() as client:
            load_resp = client.get(f"/load_project/{TEST_PROJECT_NAME}")
        assert load_resp.status_code == 200
        body = load_resp.get_json()
        loaded_polygons = body["analysis"]["coverage"]["polygons"]
        assert loaded_polygons[0]["geojson_available"] is True
        assert loaded_polygons[1]["geojson_available"] is False  # duplicate id rejected

        us = sp.get_user_state(DEV_USER_ID)
        assert len(us.coverage_polygons) == 1

        # N7: the dropped duplicate must actually be named in the restore
        # warning — before the fix, its id-VALUE was already present in
        # restored_ids (via the first, successful entry sharing that same
        # id), so an id-membership check alone couldn't tell "Second" apart
        # from a real success and silently omitted it here.
        assert "polygon_restore_warning" in body, body
        assert "Second" in body["polygon_restore_warning"]
        assert "First" not in body["polygon_restore_warning"]

    def test_save_project_rejects_path_traversal_id(self):
        project_dir = sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID)
        outside_target = project_dir.parent / "should_not_exist.geojson"
        outside_target.unlink(missing_ok=True)
        try:
            malicious_config = {
                "name": TEST_PROJECT_NAME,
                "constellation": {"mode": "synthetic"},
                "analysis": {
                    "mode": "coverage",
                    "coverage": {
                        "area_of_interest_mode": "polygon",
                        "polygons": [
                            {
                                "id": "../should_not_exist",
                                "name": "Evil",
                                "source": "draw",
                                "geojson_file": "../should_not_exist.geojson",
                            }
                        ],
                    },
                },
            }
            sp._do_save_project(dict(malicious_config), user_id=DEV_USER_ID)
            assert not outside_target.exists()
        finally:
            outside_target.unlink(missing_ok=True)


def test_load_project_reports_missing_geojson_gracefully():
    """If a polygon's geojson_file is referenced but missing on disk (e.g. a
    partially-copied save), load_project must not crash — geojson_available
    should just be False."""
    with APP.test_client() as client:
        save_resp = client.post("/polygon/save", json={"name": "Ghost_Region", "coords": VALID_SQUARE_COORDS})
        polygon_entry = save_resp.get_json()["polygon"]
        poly_id = save_resp.get_json()["id"]

        config = _minimal_coverage_config(polygon_entry)
        sp._do_save_project(dict(config), user_id=DEV_USER_ID)

    project_dir = sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID)
    (project_dir / f"{poly_id}.geojson").unlink()  # simulate a missing/corrupted copy

    with APP.test_client() as client:
        load_resp = client.get(f"/load_project/{TEST_PROJECT_NAME}")
    assert load_resp.status_code == 200
    loaded_polygons = load_resp.get_json()["analysis"]["coverage"]["polygons"]
    assert loaded_polygons[0]["geojson_available"] is False
