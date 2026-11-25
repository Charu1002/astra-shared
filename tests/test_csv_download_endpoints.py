"""Test CSV download endpoints on satellite_planner.py.

Verifies that:
- All 4 CSV endpoints return 404 when no file exists
- All 4 CSV endpoints return 200 with Content-Disposition: attachment when the file exists
- /multibeam_log is gone: a GEO multi-beam run writes coverage_grid.csv (spec of 20 Nov 2026)
"""

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Ensure repo root is on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Mock settings before importing server modules
sys.modules.setdefault("settings", type(sys)("settings"))

CSV_ENDPOINTS = {
    "/rf_log": "point_analysis.csv",
    "/coverage_log": "coverage_grid.csv",
    "/footprint_log": "satellite_footprint.csv",
    "/multibeam_footprint_log": "multibeam_footprint.csv",
}


# ---------------------------------------------------------------------------
# Server tests
# ---------------------------------------------------------------------------


# Authenticated subject used by the download endpoints (all @login_required).
USER_ID = "test-user"


@pytest.fixture()
def production_client(tmp_path):
    """Create a Flask test client for the production server with BASE_DIR pointed at tmp_path.

    The download endpoints are ``@login_required`` and resolve per-user state via
    ``get_user_state()``, so the client's session is seeded for ``USER_ID`` and that
    user's state is reset to its defaults (``active_project_name = None``) for each test.
    """
    import satellite_planner as sp

    original_base = sp.BASE_DIR
    original_repo = sp.REPO_ROOT
    original_manual_dir = sp.USER_MANUAL_DIR
    original_legal_dir = sp.LEGAL_DOCS_DIR

    sp.BASE_DIR = tmp_path
    sp.REPO_ROOT = tmp_path
    sp.USER_MANUAL_DIR = tmp_path
    sp.LEGAL_DOCS_DIR = tmp_path / "legal"
    sp.LEGAL_DOCS_DIR.mkdir()
    sp.APP.config["TESTING"] = True
    sp._USER_STATES.pop(USER_ID, None)

    with patch.object(sp, "resolve_output_dir", return_value=None), sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": USER_ID}
        yield client, tmp_path

    sp.BASE_DIR = original_base
    sp.REPO_ROOT = original_repo
    sp.USER_MANUAL_DIR = original_manual_dir
    sp.LEGAL_DOCS_DIR = original_legal_dir


class TestCSVEndpoints:
    """Test all 4 CSV download endpoints on satellite_planner.py."""

    @pytest.mark.parametrize("endpoint,filename", list(CSV_ENDPOINTS.items()))
    def test_404_when_no_file(self, production_client, endpoint, filename):
        client, tmp_path = production_client
        resp = client.get(endpoint)
        assert resp.status_code == 404, f"{endpoint} should 404 when {filename} missing"

    @pytest.mark.parametrize("endpoint,filename", list(CSV_ENDPOINTS.items()))
    def test_200_download_when_file_exists(self, production_client, endpoint, filename):
        client, tmp_path = production_client
        csv_path = tmp_path / filename
        csv_path.write_text("col1,col2\nval1,val2\n", encoding="utf-8")

        resp = client.get(endpoint)
        assert resp.status_code == 200, f"{endpoint} should 200 when {filename} exists"

        cd = resp.headers.get("Content-Disposition", "")
        assert "attachment" in cd, f"{endpoint} should have Content-Disposition: attachment"
        assert filename in cd, f"{endpoint} Content-Disposition should reference {filename}"

    @pytest.mark.parametrize("endpoint,filename", list(CSV_ENDPOINTS.items()))
    def test_download_content_matches(self, production_client, endpoint, filename):
        client, tmp_path = production_client
        content = "header1,header2\nfoo,bar\n"
        csv_path = tmp_path / filename
        csv_path.write_text(content, encoding="utf-8")

        resp = client.get(endpoint)
        assert resp.status_code == 200
        actual = resp.data.decode("utf-8").replace("\r\n", "\n")
        assert actual == content

    @pytest.mark.parametrize(
        "endpoint,filename",
        [
            ("/rf_log?download=manifest", "point_analysis.meta.json"),
            ("/coverage_log?download=manifest", "coverage_grid.meta.json"),
        ],
    )
    def test_clutter_manifest_download(self, production_client, endpoint, filename):
        client, tmp_path = production_client
        content = '{"export_schema_version": 1, "clutter": {"model": "disabled"}}\n'
        (tmp_path / filename).write_text(content, encoding="utf-8")

        resp = client.get(endpoint)

        assert resp.status_code == 200
        assert filename in resp.headers.get("Content-Disposition", "")
        assert resp.get_data(as_text=True).replace("\r\n", "\n") == content

    @pytest.mark.parametrize(
        ("download", "filename"),
        [("", "coverage_grid.csv"), ("&download=manifest", "coverage_grid.meta.json")],
    )
    def test_reload_coverage_download_serves_the_saved_projects_complete_file(
        self, production_client, download, filename
    ):
        import satellite_planner as sp

        client, tmp_path = production_client
        projects = tmp_path / "projects"
        project_dir = projects / "myproj"
        project_dir.mkdir(parents=True)
        # The shared folder holds a shorter, unrelated run; the project holds the full save.
        (tmp_path / filename).write_text("one step\n", encoding="utf-8")
        (project_dir / filename).write_text("step 1\nstep 2\nstep 3\n", encoding="utf-8")

        with patch.object(sp, "PROJECTS_DIR", projects), patch.object(
            sp, "get_project_dir", lambda name, user_id=None: projects / sp.sanitize_project_name(name)
        ):
            resp = client.get(f"/coverage_log?project=myproj{download}")
            missing = client.get(f"/coverage_log?project=otherproj{download}")
            no_project = client.get(f"/coverage_log?{download.lstrip('&')}")

        assert resp.status_code == 200
        assert resp.data.decode("utf-8").replace("\r\n", "\n") == "step 1\nstep 2\nstep 3\n"
        # A named project never falls back to the shared folder's file.
        assert missing.status_code == 404
        # Without a project the lookup is unchanged.
        assert no_project.data.decode("utf-8").replace("\r\n", "\n") == "one step\n"

    def test_run_id_wins_over_project_on_coverage_download(self, production_client):
        import satellite_planner as sp

        client, tmp_path = production_client
        run_dir = tmp_path / "runs" / "runabc123"
        run_dir.mkdir(parents=True)
        projects = tmp_path / "projects"
        (projects / "myproj").mkdir(parents=True)
        (run_dir / "coverage_grid.csv").write_text("run\n", encoding="utf-8")
        (projects / "myproj" / "coverage_grid.csv").write_text("project\n", encoding="utf-8")

        with patch.object(sp, "resolve_run_output_dir", return_value=run_dir), patch.object(
            sp, "PROJECTS_DIR", projects
        ):
            resp = client.get("/coverage_log?run_id=runabc123&project=myproj")

        assert resp.data.decode("utf-8").replace("\r\n", "\n") == "run\n"

    def test_coverage_grid_download_includes_cn_headers(self, production_client):
        client, tmp_path = production_client
        csv_path = tmp_path / "coverage_grid.csv"
        csv_path.write_text(
            "timestamp,received_power_dbm,cn0_db_hz,cn_db,g_over_t_db_per_k\n2026-01-01T00:00:00Z,-90.0,91.2,,-24.6\n",
            encoding="utf-8",
        )

        resp = client.get("/coverage_log")

        assert resp.status_code == 200
        body = resp.data.decode("utf-8")
        assert "cn0_db_hz" in body
        assert "cn_db" in body
        assert "g_over_t_db_per_k" in body

    @pytest.mark.parametrize(
        "download,filename",
        [
            ("", "coverage_grid.csv"),
            ("&download=manifest", "coverage_grid.meta.json"),
        ],
    )
    def test_multibeam_run_download_is_run_scoped(self, production_client, download, filename):
        """The multi-beam viewers' links open the run's coverage_grid.csv through /coverage_log."""
        import satellite_planner as sp

        client, tmp_path = production_client
        run_dir = tmp_path / "runs" / "runabc123"
        run_dir.mkdir(parents=True)
        (tmp_path / filename).write_text("shared\n", encoding="utf-8")
        (run_dir / filename).write_text("run\n", encoding="utf-8")

        with patch.object(sp, "resolve_run_output_dir", return_value=run_dir):
            resp = client.get(f"/coverage_log?run_id=runabc123{download}")

        assert resp.status_code == 200
        assert resp.data.decode("utf-8").replace("\r\n", "\n") == "run\n"

    @pytest.mark.parametrize(
        "query",
        ["", "?download=manifest", "?run_id=runabc123", "?run_id=runabc123&download=manifest"],
    )
    def test_t8_multibeam_log_route_is_gone(self, production_client, query):
        """T8: /multibeam_log answers 404 even where an old multibeam_cinr.csv is left."""
        import satellite_planner as sp

        client, tmp_path = production_client
        run_dir = tmp_path / "runs" / "runabc123"
        run_dir.mkdir(parents=True)
        for folder in (tmp_path, run_dir):
            (folder / "multibeam_cinr.csv").write_text("old\n", encoding="utf-8")
            (folder / "multibeam_cinr.meta.json").write_text("{}\n", encoding="utf-8")

        with patch.object(sp, "resolve_run_output_dir", return_value=run_dir):
            resp = client.get(f"/multibeam_log{query}")

        assert resp.status_code == 404

    @pytest.mark.parametrize(
        "endpoint,filename",
        [
            ("/rf_log", "point_analysis.csv"),
            ("/coverage_log", "coverage_grid.csv"),
            ("/footprint_log", "satellite_footprint.csv"),
        ],
    )
    def test_run_id_download_prefers_run_scoped_file(self, production_client, endpoint, filename):
        import satellite_planner as sp

        client, tmp_path = production_client
        run_dir = tmp_path / "runs" / "runabc123"
        run_dir.mkdir(parents=True)
        (tmp_path / filename).write_text("scope,value\nshared,1\n", encoding="utf-8")
        (run_dir / filename).write_text("scope,value\nrun,2\n", encoding="utf-8")

        with patch.object(sp, "resolve_output_dir", return_value=tmp_path):
            resp = client.get(f"{endpoint}?run_id=runabc123")

        assert resp.status_code == 200
        assert resp.data.decode("utf-8").replace("\r\n", "\n") == "scope,value\nrun,2\n"

    def test_rf_log_with_unknown_run_id_does_not_fall_back_to_current_csv(self, production_client):
        import satellite_planner as sp

        client, tmp_path = production_client
        (tmp_path / "point_analysis.csv").write_text("scope,value\ncurrent,1\n", encoding="utf-8")

        with patch.object(sp, "resolve_output_dir", return_value=tmp_path):
            resp = client.get("/rf_log?run_id=missing-run")

        assert resp.status_code == 404
        assert not (tmp_path / "runs" / "missing-run").exists()

    def test_rf_manifest_download_uses_requested_run(self, production_client):
        import satellite_planner as sp

        client, tmp_path = production_client
        run_dir = tmp_path / "runs" / "point-run"
        run_dir.mkdir(parents=True)
        (tmp_path / "point_analysis.meta.json").write_text('{"run": "shared"}\n', encoding="utf-8")
        (run_dir / "point_analysis.meta.json").write_text('{"run": "point-run"}\n', encoding="utf-8")

        with patch.object(sp, "resolve_output_dir", return_value=tmp_path):
            resp = client.get("/rf_log?download=manifest&run_id=point-run")

        assert resp.status_code == 200
        assert resp.get_json() == {"run": "point-run"}

    def test_coverage_manifest_download_uses_requested_run(self, production_client):
        import satellite_planner as sp

        client, tmp_path = production_client
        run_dir = tmp_path / "runs" / "coverage-run"
        run_dir.mkdir(parents=True)
        (run_dir / "coverage_grid.meta.json").write_text('{"run": "coverage-run"}\n', encoding="utf-8")

        with patch.object(sp, "resolve_output_dir", return_value=tmp_path):
            resp = client.get("/coverage_log?download=manifest&run_id=coverage-run")

        assert resp.status_code == 200
        assert resp.get_json() == {"run": "coverage-run"}

    def test_unknown_coverage_run_does_not_fall_back_to_shared_manifest(self, production_client):
        import satellite_planner as sp

        client, tmp_path = production_client
        (tmp_path / "coverage_grid.meta.json").write_text('{"run": "shared"}\n', encoding="utf-8")

        with patch.object(sp, "resolve_run_output_dir", return_value=None):
            resp = client.get("/coverage_log?download=manifest&run_id=missing-run")

        assert resp.status_code == 404

    @pytest.mark.parametrize(
        "download,filename",
        [
            ("", "coverage_grid.csv"),
            ("&download=manifest", "coverage_grid.meta.json"),
        ],
    )
    def test_existing_coverage_run_without_file_does_not_fall_back(self, production_client, download, filename):
        import satellite_planner as sp

        client, tmp_path = production_client
        run_dir = tmp_path / "runs" / "run-without-export"
        run_dir.mkdir(parents=True)
        (tmp_path / filename).write_text("shared\n", encoding="utf-8")

        with patch.object(sp, "resolve_run_output_dir", return_value=run_dir):
            resp = client.get(f"/coverage_log?run_id=run-without-export{download}")

        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# User Manual endpoint tests
# ---------------------------------------------------------------------------


class TestUserManual:
    """Test /docs/user-manual endpoint on satellite_planner.py."""

    def test_200_when_pdf_exists(self, production_client):
        client, tmp_path = production_client
        pdf_path = tmp_path / "User-Manual.pdf"
        pdf_path.write_bytes(b"%PDF-1.4 fake content")

        resp = client.get("/docs/user-manual")
        assert resp.status_code == 200

    def test_404_when_pdf_missing(self, production_client):
        client, tmp_path = production_client
        resp = client.get("/docs/user-manual")
        assert resp.status_code == 404

    def test_serves_pdf_content_type(self, production_client):
        client, tmp_path = production_client
        pdf_path = tmp_path / "User-Manual.pdf"
        pdf_path.write_bytes(b"%PDF-1.4 fake content")

        resp = client.get("/docs/user-manual")
        assert "pdf" in resp.content_type.lower()


class TestLegalDocs:
    """Test legal documentation endpoints on satellite_planner.py."""

    def test_license_endpoint_serves_pdf_when_present(self, production_client):
        client, tmp_path = production_client
        (tmp_path / "legal" / "netsim-license.pdf").write_bytes(b"%PDF-1.4 fake license")

        resp = client.get("/docs/license")

        assert resp.status_code == 200
        assert "pdf" in resp.content_type.lower()

    def test_license_endpoint_404_when_missing(self, production_client):
        client, _tmp_path = production_client

        resp = client.get("/docs/license")

        assert resp.status_code == 404

    def test_third_party_attributions_endpoint_supports_current_filename(self, production_client):
        client, tmp_path = production_client
        (tmp_path / "legal" / "Attributions.txt").write_text(
            "1. Example\n==========\n\nReference: https://example.com/",
            encoding="utf-8",
        )

        resp = client.get("/docs/third-party-attributions")

        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        assert "Example" in body
        assert '<a href="https://example.com/"' in body
        assert "text/html" in resp.content_type

    def test_third_party_attributions_component_table_does_not_duplicate_rows(self, production_client):
        client, tmp_path = production_client
        (tmp_path / "legal" / "Attributions.txt").write_text(
            "\n".join(
                [
                    "1. Open-source software components",
                    "==================================",
                    "",
                    "Component        Licence",
                    "---------        -------",
                    "Flask            BSD-3-Clause",
                    "Flask-Cors       MIT",
                ]
            ),
            encoding="utf-8",
        )

        resp = client.get("/docs/third-party-attributions")

        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        assert body.count("<td>Flask</td>") == 1
        assert body.count("<td>Flask-Cors</td>") == 1

    def test_third_party_attributions_raw_text_endpoint_supports_current_filename(self, production_client):
        client, tmp_path = production_client
        (tmp_path / "legal" / "Attributions.txt").write_text("Third-party notices", encoding="utf-8")

        resp = client.get("/docs/third-party-attributions.txt")

        assert resp.status_code == 200
        assert resp.get_data(as_text=True) == "Third-party notices"
        assert "text/plain" in resp.content_type

    def test_credits_endpoint_supports_current_filename(self, production_client):
        client, tmp_path = production_client
        (tmp_path / "legal" / "Credits.txt").write_text("Short credits", encoding="utf-8")

        resp = client.get("/docs/credits")

        assert resp.status_code == 200
        assert resp.get_data(as_text=True) == "Short credits"
        assert "text/plain" in resp.content_type
