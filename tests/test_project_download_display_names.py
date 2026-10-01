"""veeresh (2026-09-30): "Still geojson names are UUID in project manager
download option."

Saved/archived project folders (projects/<user>/<project_name>/) deliberately
keep polygon .geojson files named "{id}.geojson" on disk -- a loaded
project's config.json is attacker-controlled input (via /import_project), and
the read path only ever trusts a UUID-shaped id as a filesystem path
component (is_safe_polygon_filename_component, GAP-V4-06). Changing that
on-disk name would reopen exactly the risk that check exists to close.

Instead, _project_polygon_geojson_display_names() maps each polygon's real
("{id}.geojson") filename to a human-readable one derived from its own name
(the same sanitize_polygon_filename_stem/dedupe_polygon_filename_stem used
for the live Current/ folder), and that mapping is applied purely at the
point of display/download:
- /list_projects's downloadable list carries a display_name the UI shows.
- /user_files/<project>/<filename> serves the file under that display_name
  (Content-Disposition), reading the same real file from disk.
- /user_files/<project>/download_zip zips it in under that display_name.

These tests prove the real on-disk filename is untouched while every
user-facing surface shows the polygon's name instead of its id.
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
TEST_PROJECT_NAME = "DownloadDisplayNameTestProject"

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


def _save_test_project():
    with APP.test_client() as client:
        save_resp = client.post(
            "/polygon/save", json={"name": "Bengaluru Region", "coords": VALID_SQUARE_COORDS}
        )
        assert save_resp.status_code == 200, save_resp.get_json()
        polygon_entry = save_resp.get_json()["polygon"]
        poly_id = save_resp.get_json()["id"]

        config = {
            "name": TEST_PROJECT_NAME,
            "constellation": {"mode": "synthetic"},
            "analysis": {
                "mode": "coverage",
                "coverage": {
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
        sp._do_save_project(config, user_id=DEV_USER_ID)
    return poly_id


class TestProjectPolygonGeojsonDisplayNames:
    def test_archived_file_stays_id_named_on_disk(self):
        poly_id = _save_test_project()
        project_dir = sp.get_project_dir(TEST_PROJECT_NAME, user_id=DEV_USER_ID)
        # The real on-disk archive filename is unchanged -- still id-based.
        assert (project_dir / f"{poly_id}.geojson").exists()

    def test_list_projects_shows_polygon_name_not_uuid(self):
        poly_id = _save_test_project()
        with APP.test_client() as client:
            resp = client.get("/list_projects")
        assert resp.status_code == 200
        project = next(p for p in resp.get_json()["projects"] if p["filename"] == TEST_PROJECT_NAME)
        downloadable = {item["filename"]: item["display_name"] for item in project["downloadable"]}
        assert downloadable[f"{poly_id}.geojson"] == "Bengaluru Region.geojson"

    def test_single_file_download_uses_display_name(self):
        poly_id = _save_test_project()
        with APP.test_client() as client:
            resp = client.get(f"/user_files/{TEST_PROJECT_NAME}/{poly_id}.geojson")
        assert resp.status_code == 200
        disposition = resp.headers.get("Content-Disposition", "")
        assert "Bengaluru Region.geojson" in disposition
        assert poly_id not in disposition

    def test_zip_download_uses_display_name_as_arcname(self):
        poly_id = _save_test_project()
        with APP.test_client() as client:
            resp = client.post(
                f"/user_files/{TEST_PROJECT_NAME}/download_zip",
                json={"filenames": [f"{poly_id}.geojson"]},
            )
        assert resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(resp.data)) as archive:
            names = archive.namelist()
        assert "Bengaluru Region.geojson" in names
        assert f"{poly_id}.geojson" not in names
