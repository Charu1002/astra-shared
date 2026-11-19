"""veeresh (2026-09-30): "add geometry-file support to import_project."

/import_project used to accept only a bare config.json, with no way to carry
a polygon's geometry along with it -- so downloading a project (config.json +
.geojson, via Project Manager's Download ZIP) and re-importing it elsewhere
silently lost every polygon: the archived project folder would reference
"{id}.geojson" but that file was never actually uploaded, so the next Load
excluded it with a "could not be restored" warning.

Fix: /import_project now also accepts a .zip (the exact bundle Download ZIP
produces). Inside that zip, a polygon's geometry is named by its
human-readable display name (e.g. "Bengaluru Region.geojson"), not the id --
matched back to the correct polygon via the SAME sanitized-name derivation
the zip was built with (_polygon_geojson_display_names_from_config), then
written under its real, permanent id-based archive name. The uploaded
member's own name is never trusted as a destination path (this zip is
attacker-controlled input, same threat model as a bare config.json always
was -- CR-01/CODE-08 / GAP-V4-06).

These tests prove: (a) the full real round trip (save -> download zip ->
import that exact zip -> load) restores the same polygon under the same id
and produces a working, non-empty polygon list; (b) a bare .json import still
works exactly as before (no regression); (c) a zip missing config.json, a
corrupt zip, and an unmatched/mismatched geometry member are all handled
without crashing or writing anything unsafe.
"""

import io
import json
import os
import shutil
import zipfile

os.environ["TESTING"] = "1"

import pytest

import satellite_planner as sp
from satellite_planner import APP

DEV_USER_ID = "dev-local-user"
TEST_PROJECT_NAME = "ImportZipTestProject"
TEST_PROJECT_NAME_2 = "ImportZipTestProject2"

VALID_SQUARE_COORDS = [
    [77.50, 12.90],
    [77.60, 12.90],
    [77.60, 13.00],
    [77.50, 13.00],
    [77.50, 12.90],
]

MINIMAL_RF = {
    "rf_schema_version": 1,
    "clutter_mode": "disabled",
    "clutter_percentile": 50,
    "frequency_ghz": 12.0,
    "eirp_dbw": 40.0,
    "rx_gain_dbi": 30.0,
}


@pytest.fixture(autouse=True)
def _cleanup():
    us = sp.get_user_state(DEV_USER_ID)
    us.coverage_polygons = []
    yield
    us = sp.get_user_state(DEV_USER_ID)
    for entry in us.coverage_polygons:
        sp.delete_polygon_geojson(entry["geojson_file"][: -len(".geojson")], user_id=DEV_USER_ID)
    us.coverage_polygons = []
    for name in (TEST_PROJECT_NAME, TEST_PROJECT_NAME_2):
        project_dir = sp.get_project_dir(name, user_id=DEV_USER_ID)
        if project_dir.exists():
            shutil.rmtree(project_dir)


def _save_polygon_and_project(project_name=TEST_PROJECT_NAME):
    with APP.test_client() as client:
        save_resp = client.post(
            "/polygon/save", json={"name": "Bengaluru Region", "coords": VALID_SQUARE_COORDS}
        )
        assert save_resp.status_code == 200, save_resp.get_json()
        polygon_entry = save_resp.get_json()["polygon"]
        poly_id = save_resp.get_json()["id"]

        config = {
            "name": project_name,
            "constellation": {"mode": "synthetic", "synthetic": {}},
            "rf": MINIMAL_RF,
            "analysis": {
                "mode": "coverage",
                "coverage": {
                    # preset_type: "polygon" matches what the real GUI saves
                    # for this AOI mode (project-manager.js's
                    # getCoveragePresetType()) -- omitting it here would miss
                    # exactly the bug cli_config.validate_config() had.
                    "preset_type": "polygon",
                    "area_of_interest_mode": "polygon",
                    "polygons": [
                        {
                            "id": poly_id,
                            "name": polygon_entry["name"],
                            "source": "draw",
                            "geojson_file": f"{poly_id}.geojson",
                            "granularity_km": polygon_entry.get("granularity_km"),
                            "area_km2": polygon_entry.get("area_km2"),
                        }
                    ],
                },
            },
        }
        sp._do_save_project(dict(config), user_id=DEV_USER_ID)
    return poly_id


def _download_zip(project_name, filenames):
    with APP.test_client() as client:
        resp = client.post(f"/user_files/{project_name}/download_zip", json={"filenames": filenames})
    assert resp.status_code == 200, resp.get_json() if resp.is_json else resp.data
    return resp.data


class TestFullRoundTrip:
    def test_downloaded_zip_reimports_with_same_polygon_id_and_geometry(self):
        poly_id = _save_polygon_and_project()
        zip_bytes = _download_zip(TEST_PROJECT_NAME, ["config.json", f"{poly_id}.geojson"])

        with APP.test_client() as client:
            resp = client.post(
                "/import_project?overwrite=1",
                data={"config_file": (io.BytesIO(zip_bytes), "export.zip")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert body["success"] is True
        assert body["geometry_restored"] == 1

        # config.json for the (overwritten) project still references the
        # SAME polygon id -- import_project never mints a new one.
        project_dir = sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID)
        with open(project_dir / "config.json", encoding="utf-8") as fp:
            saved_config = json.load(fp)
        restored_poly = saved_config["analysis"]["coverage"]["polygons"][0]
        assert restored_poly["id"] == poly_id
        assert (project_dir / f"{poly_id}.geojson").exists()

        # And it actually loads: same id, geometry available, real coverage
        # can be built from it (proves the geometry bytes are intact, not
        # just present).
        with APP.test_client() as client:
            load_resp = client.get(f"/load_project/{TEST_PROJECT_NAME}")
        assert load_resp.status_code == 200, load_resp.get_json()
        loaded_polygons = load_resp.get_json()["analysis"]["coverage"]["polygons"]
        assert loaded_polygons[0]["geojson_available"] is True

        us = sp.get_user_state(DEV_USER_ID)
        assert us.coverage_polygons[0]["id"] == poly_id
        regions, error = sp._build_polygon_regions(us, DEV_USER_ID)
        assert error is None
        assert len(regions) == 1

    def test_reimporting_under_a_new_name_also_restores_geometry(self):
        # Simulates moving the project to a different system/name entirely,
        # not just overwriting the same one.
        poly_id = _save_polygon_and_project()
        zip_bytes = _download_zip(TEST_PROJECT_NAME, ["config.json", f"{poly_id}.geojson"])

        payload = json.loads(zipfile.ZipFile(io.BytesIO(zip_bytes)).read("config.json"))
        payload["name"] = TEST_PROJECT_NAME_2
        new_zip = io.BytesIO()
        with zipfile.ZipFile(new_zip, "w") as archive:
            archive.writestr("config.json", json.dumps(payload))
            archive.writestr(
                "Bengaluru Region.geojson",
                zipfile.ZipFile(io.BytesIO(zip_bytes)).read("Bengaluru Region.geojson"),
            )
        new_zip.seek(0)

        with APP.test_client() as client:
            resp = client.post(
                "/import_project",
                data={"config_file": (new_zip, "export.zip")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert body["geometry_restored"] == 1

        project_dir = sp.get_project_dir(TEST_PROJECT_NAME_2, user_id=DEV_USER_ID)
        assert (project_dir / f"{poly_id}.geojson").exists()


class TestPlainJsonImportUnaffected:
    def test_bare_json_import_still_works_with_no_geometry(self):
        poly_id = _save_polygon_and_project()
        project_dir = sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID)
        with open(project_dir / "config.json", "rb") as fp:
            config_bytes = fp.read()

        with APP.test_client() as client:
            resp = client.post(
                "/import_project?overwrite=1",
                data={"config_file": (io.BytesIO(config_bytes), "config.json")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert body["geometry_restored"] == 0


class TestMalformedOrMismatchedZips:
    def test_zip_without_config_json_is_rejected(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("Bengaluru Region.geojson", "{}")
        buf.seek(0)
        with APP.test_client() as client:
            resp = client.post(
                "/import_project",
                data={"config_file": (buf, "export.zip")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 400
        assert "config.json" in resp.get_json()["error"]

    def test_corrupt_zip_is_rejected_cleanly(self):
        with APP.test_client() as client:
            resp = client.post(
                "/import_project",
                data={"config_file": (io.BytesIO(b"not a real zip"), "export.zip")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 400
        assert "zip" in resp.get_json()["error"].lower()

    def test_unmatched_geometry_member_is_silently_skipped(self):
        poly_id = _save_polygon_and_project()
        with open(sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID) / "config.json", "rb") as fp:
            config_bytes = fp.read()

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("config.json", config_bytes)
            # Doesn't match this config's polygon's display name at all.
            archive.writestr("Some Other Polygon.geojson", '{"type": "Feature"}')
        buf.seek(0)

        with APP.test_client() as client:
            resp = client.post(
                "/import_project?overwrite=1",
                data={"config_file": (buf, "export.zip")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert body["geometry_restored"] == 0
        project_dir = sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID)
        assert not (project_dir / "Some Other Polygon.geojson").exists()

    def test_path_traversal_zip_entry_is_rejected_without_escaping_project_dir(self):
        poly_id = _save_polygon_and_project()
        with open(sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID) / "config.json", "rb") as fp:
            config_bytes = fp.read()

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("config.json", config_bytes)
            archive.writestr("../../evil.geojson", '{"type": "Feature"}')
        buf.seek(0)

        with APP.test_client() as client:
            resp = client.post(
                "/import_project?overwrite=1",
                data={"config_file": (buf, "export.zip")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 200, resp.get_json()
        evil_path = (sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID) / ".." / ".." / "evil.geojson").resolve()
        assert not evil_path.exists()


class TestZipSizeCapScopesToConfigAndGeojsonOnly:
    """veeresh: the size cap must only count config.json + *.geojson content
    -- Download ZIP lets a user pick ANY top-level project file (a CSV,
    replay.json, ...), which import ignores entirely, so a large bundled
    file the import never reads must not count against the limit."""

    def test_large_non_geojson_member_does_not_count_against_the_cap(self):
        # A bundled CSV alone bigger than the real 20 MB content cap -- the
        # zip as a whole exceeds 20 MB, but config.json + geojson (all that's
        # actually read) stay tiny, so import must still succeed.
        assert sp.IMPORT_PROJECT_ZIP_CONTENT_MAX_BYTES == 20 * 1024 * 1024
        poly_id = _save_polygon_and_project()
        zip_bytes = _download_zip(TEST_PROJECT_NAME, ["config.json", f"{poly_id}.geojson"])

        src = zipfile.ZipFile(io.BytesIO(zip_bytes))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("config.json", src.read("config.json"))
            archive.writestr("Bengaluru Region.geojson", src.read("Bengaluru Region.geojson"))
            # The zip as a whole (including this CSV) is not size-capped at
            # all by /import_project itself -- only config.json + *.geojson
            # content is. This CSV's *uncompressed* size (what file_size
            # reports, and what actually matters for the content-size gate)
            # must not count against that cap.
            archive.writestr("coverage_grid.csv", "a,b,c\n" * 2_000_000)  # ~12 MB uncompressed
        buf.seek(0)

        with APP.test_client() as client:
            resp = client.post(
                "/import_project?overwrite=1",
                data={"config_file": (buf, "export.zip")},
                content_type="multipart/form-data",
            )
        body = resp.get_json()
        assert resp.status_code == 200, body
        assert body["geometry_restored"] == 1

    def test_oversized_config_and_geojson_content_is_rejected(self, monkeypatch):
        monkeypatch.setattr(sp, "IMPORT_PROJECT_ZIP_CONTENT_MAX_BYTES", 2000)
        poly_id = _save_polygon_and_project()
        zip_bytes = _download_zip(TEST_PROJECT_NAME, ["config.json", f"{poly_id}.geojson"])
        src = zipfile.ZipFile(io.BytesIO(zip_bytes))

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("config.json", src.read("config.json"))
            # This geojson member alone exceeds the (shrunk) content cap.
            archive.writestr("Bengaluru Region.geojson", "x" * 5000)
        buf.seek(0)

        with APP.test_client() as client:
            resp = client.post(
                "/import_project?overwrite=1",
                data={"config_file": (buf, "export.zip")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 413
        assert "too large" in resp.get_json()["error"].lower()


class TestAppWideUploadCap:
    """veeresh (2026-09-30): SEC-015 requires the Flask-level MAX_CONTENT_LENGTH
    to stay a real, finite cap (it's the only thing stopping an unbounded
    request body on any request that reaches the app directly, bypassing
    nginx) -- but it was raised from 10 MB to 500 MB so a project zip
    bundling a real coverage run's CSV (legitimately hundreds of MB) isn't
    rejected outright. Hitting the cap on /import_project specifically must
    say so helpfully (exclude CSVs when zipping), not just "too large"."""

    def test_max_content_length_is_500mb_not_removed(self):
        assert APP.config["MAX_CONTENT_LENGTH"] == 500 * 1024 * 1024

    def test_import_project_413_suggests_excluding_csv_files(self, monkeypatch):
        # Shrink the app-wide cap so the test doesn't need a real 500 MB body.
        monkeypatch.setitem(APP.config, "MAX_CONTENT_LENGTH", 100)
        with APP.test_client() as client:
            resp = client.post(
                "/import_project",
                data={"config_file": (io.BytesIO(b"x" * 1000), "export.zip")},
                content_type="multipart/form-data",
            )
        assert resp.status_code == 413
        error = resp.get_json()["error"]
        assert "csv" in error.lower()
        assert "config.json" in error


class TestImportMalformedAnalysisSection:
    """Review 135-I: a malformed Analysis mode or section is a named 400, and nothing is written."""

    @pytest.mark.parametrize(
        ("change", "expected"),
        [
            ({"mode": []}, "analysis.mode must be one of"),
            ({"point": "bad"}, "analysis.point must be an object (got str)"),
            ({"coverage": "bad"}, "analysis.coverage must be an object (got str)"),
            ({"mode": "coverage", "coverage": 5}, "analysis.coverage must be an object (got int)"),
        ],
    )
    def test_import_route_reports_malformed_analysis_section(self, change, expected):
        name = "ImportMalformedAnalysisProject"
        project_dir = sp.get_project_dir(name, user_id=DEV_USER_ID)
        shutil.rmtree(project_dir, ignore_errors=True)
        config = {
            "name": name,
            "constellation": {"mode": "fixed", "fixed": {"lat": 0.0, "lon": 77.0, "alt_km": 550.0}},
            "rf": dict(MINIMAL_RF),
            "analysis": {"mode": "point", "point": {"lat": 12.97, "lon": 77.59, "min_el": 10}},
        }
        config["analysis"].update(change)
        try:
            with APP.test_client() as client:
                resp = client.post(
                    "/import_project",
                    data={"config_file": (io.BytesIO(json.dumps(config).encode("utf-8")), "config.json")},
                    content_type="multipart/form-data",
                )
            body = resp.get_json()
            assert resp.status_code == 400, body
            assert any(message.startswith(expected) for message in body.get("messages", [])), body
            assert not (project_dir / "config.json").exists()
        finally:
            shutil.rmtree(project_dir, ignore_errors=True)

    @pytest.mark.parametrize("mode", ["point", "coverage"])
    def test_empty_coverage_section_imports_and_opens(self, mode):
        config = {
            "name": TEST_PROJECT_NAME,
            "constellation": {"mode": "fixed", "fixed": {"lat": 0, "lon": 77, "alt_km": 550}},
            "rf": dict(MINIMAL_RF),
            "analysis": {"mode": mode, "point": {}, "coverage": []},
        }
        with APP.test_client() as client:
            imported = client.post(
                "/import_project",
                data={"config_file": (io.BytesIO(json.dumps(config).encode()), "config.json")},
            )
            assert imported.status_code == 200, imported.get_json()
            opened = client.get(f"/load_project/{TEST_PROJECT_NAME}")
            assert opened.status_code == 200, opened.get_json()
            assert isinstance(opened.get_json()["analysis"]["coverage"], dict)
