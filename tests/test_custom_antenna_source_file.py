"""veeresh (2026-11-11), stage 1: the uploaded custom antenna CSV/FFD source
file is what gets stored (custom_antenna.csv / custom_antenna.ffd + a meta
record), not the parsed payload as custom_antenna.json.

Covers: upload stores the exact text and the exact frequency_hz the parser
was given; parsing the stored file again yields the identical payload;
switching formats leaves one pattern; a rejected upload writes nothing;
/clear_current keeps the pattern; the clear route removes it;
store_viewer_payload no longer writes to Current; and the stored-reference
validation rejects anything other than the two fixed names.
"""

import json
from io import BytesIO
from pathlib import Path

import pytest

import custom_antenna_store as store
import satellite_planner
from satellite_planner import APP

CSV_TEXT = "psi_deg,phi_deg,gain_dbi\r\n0,0,10\r\n0,90,9\r\n30,0,8\r\n30,90,7\r\n"
FFD_NO_HEADER = "theta phi e_theta e_phi\n0 0 1.0 0.0\n0 180 0.9 0.0\n10 0 0.7 0.0\n10 180 0.5 0.0\n"


@pytest.fixture
def current_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(satellite_planner, "_cleanup_custom_antenna_viewer_cache", lambda: None)
    # Isolated PROJECTS_DIR; tests locate the user's Current folder via the
    # meta file (_find_current), whatever user id the test login resolves to.
    return tmp_path


def _find_current(tmp_path: Path) -> Path:
    metas = list(tmp_path.rglob(store.CUSTOM_ANTENNA_META_NAME))
    assert len(metas) == 1, metas
    return metas[0].parent


def _upload(client, endpoint, content: bytes, filename, frequency_hz="12000000000"):
    """frequency_hz=None omits the field, as a request without one would."""
    data = {"pattern_file": (BytesIO(content), filename)}
    if frequency_hz is not None:
        data["frequency_hz"] = frequency_hz
    return client.post(f"/api/custom_antenna/{endpoint}", data=data, content_type="multipart/form-data")


def test_csv_upload_stores_source_text_and_reparses_identically(current_dir, tmp_path):
    raw = b"\xef\xbb\xbf" + CSV_TEXT.encode("utf-8")  # BOM + CRLF, as Excel writes it
    with APP.test_client() as client:
        response = _upload(client, "upload_csv", raw, "My Pattern.csv", frequency_hz="17700000000.0")
    assert response.status_code == 200, response.get_json()
    body = response.get_json()

    folder = _find_current(tmp_path)
    # The uploaded file byte for byte (review 156-H, Issue #149 "content
    # unchanged"): BOM and CRLF line endings kept.
    assert (folder / store.CUSTOM_ANTENNA_CSV_NAME).read_bytes() == raw
    assert not (folder / store.CUSTOM_ANTENNA_FFD_NAME).exists()
    assert not (folder / store.LEGACY_CUSTOM_ANTENNA_JSON).exists()

    meta = json.loads((folder / store.CUSTOM_ANTENNA_META_NAME).read_text(encoding="utf-8"))
    assert meta == {
        "custom_antenna_ref": "custom_antenna.csv",
        "custom_antenna_filename": "My Pattern.csv",
        # Stored exactly as sent -- a string, not converted.
        "custom_antenna_frequency_hz": "17700000000.0",
    }
    assert body["pattern_file"] == meta

    payload, reason = store.load_custom_antenna_pattern(folder, meta)
    assert reason is None
    assert payload == satellite_planner.normalize_custom_antenna(body["custom_antenna"])
    # The run/save source record round-trips to the same bytes.
    source, _, _ = store.read_custom_antenna_source(folder, meta)
    assert source["text"].encode("utf-8") == raw


def test_ffd_after_csv_replaces_it_and_header_less_ffd_reparses_with_recorded_frequency(current_dir, tmp_path):
    with APP.test_client() as client:
        assert _upload(client, "upload_csv", CSV_TEXT.encode(), "a.csv").status_code == 200
        response = _upload(client, "upload_ffd", FFD_NO_HEADER.encode(), "b.ffd", frequency_hz="12000000000")
    assert response.status_code == 200, response.get_json()

    folder = _find_current(tmp_path)
    assert not (folder / store.CUSTOM_ANTENNA_CSV_NAME).exists()
    assert (folder / store.CUSTOM_ANTENNA_FFD_NAME).is_file()
    meta = store.read_custom_antenna_meta(folder)
    assert meta["custom_antenna_ref"] == "custom_antenna.ffd"

    payload, reason = store.load_custom_antenna_pattern(folder, meta)
    assert reason is None
    assert payload == satellite_planner.normalize_custom_antenna(response.get_json()["custom_antenna"])

    # Without the recorded frequency the header-less FFD cannot be parsed --
    # which is why it is recorded.
    _, reason = store.load_custom_antenna_pattern(folder, {**meta, "custom_antenna_frequency_hz": None})
    assert reason is not None


def test_rejected_upload_keeps_the_previous_pattern(current_dir, tmp_path):
    with APP.test_client() as client:
        assert _upload(client, "upload_csv", CSV_TEXT.encode(), "good.csv").status_code == 200
        bad = _upload(client, "upload_ffd", FFD_NO_HEADER.encode(), "bad.ffd", frequency_hz=None)  # none anywhere
    assert bad.status_code == 422

    folder = _find_current(tmp_path)
    assert (folder / store.CUSTOM_ANTENNA_CSV_NAME).is_file()
    assert not (folder / store.CUSTOM_ANTENNA_FFD_NAME).exists()
    assert store.read_custom_antenna_meta(folder)["custom_antenna_filename"] == "good.csv"


def test_upload_parsed_but_marked_invalid_keeps_the_previous_pattern(current_dir, tmp_path):
    # A CSV sent without frequency_hz parses but is marked invalid
    # (missing_frequency_hz); it must not replace a working pattern.
    with APP.test_client() as client:
        good = _upload(client, "upload_csv", CSV_TEXT.encode(), "good.csv", frequency_hz="12000000000")
        assert good.get_json()["pattern_file"] is not None
        invalid = _upload(client, "upload_csv", CSV_TEXT.encode(), "nofreq.csv", frequency_hz=None)
    assert invalid.status_code == 200
    assert invalid.get_json()["pattern_file"] is None

    folder = _find_current(tmp_path)
    assert store.read_custom_antenna_meta(folder)["custom_antenna_filename"] == "good.csv"


@pytest.mark.parametrize("endpoint, ext", [("upload_csv", "csv"), ("upload_ffd", "ffd")])
@pytest.mark.parametrize("frequency_hz", ["-12000000000", "abc", "NaN", "inf", "Infinity", "0"])
def test_upload_with_a_frequency_the_store_rejects_is_refused_before_parsing(
    current_dir, tmp_path, endpoint, ext, frequency_hz
):
    # Review 156-B: a CSV parses with a negative frequency, but the store
    # cannot record it -- refused with 422 rather than a success the server
    # never stored. The previous pattern stays.
    with APP.test_client() as client:
        assert _upload(client, "upload_csv", CSV_TEXT.encode(), "good.csv").status_code == 200
        content = CSV_TEXT.encode() if ext == "csv" else FFD_NO_HEADER.encode()
        response = _upload(client, endpoint, content, f"bad.{ext}", frequency_hz=frequency_hz)
    assert response.status_code == 422, response.get_json()
    assert response.get_json()["error"]["code"] == "ca_upload_invalid_input"
    assert store.read_custom_antenna_meta(_find_current(tmp_path))["custom_antenna_filename"] == "good.csv"


def test_upload_with_an_overlong_file_name_is_refused(current_dir, tmp_path):
    with APP.test_client() as client:
        response = _upload(client, "upload_csv", CSV_TEXT.encode(), "x" * 300 + ".csv")
    assert response.status_code == 422
    assert response.get_json()["error"]["code"] == "ca_upload_invalid_input"


def test_upload_the_server_could_not_store_is_an_error(current_dir, tmp_path, monkeypatch):
    # Review 156-B: Save and runs read the stored file, so a valid pattern
    # that could not be stored must not be reported as loaded.
    monkeypatch.setattr(satellite_planner, "_store_uploaded_custom_antenna_pattern", lambda *a, **k: None)
    with APP.test_client() as client:
        response = _upload(client, "upload_csv", CSV_TEXT.encode(), "a.csv")
    assert response.status_code == 500
    body = response.get_json()
    assert body["success"] is False
    assert body["error"]["code"] == "ca_upload_store_failed"


def test_current_loader_reads_the_stored_source_file(current_dir, tmp_path, monkeypatch):
    with APP.test_client() as client:
        response = _upload(client, "upload_csv", CSV_TEXT.encode(), "a.csv", frequency_hz="12000000000")
    folder = _find_current(tmp_path)
    monkeypatch.setattr(satellite_planner, "_current_custom_antenna_dir", lambda user_id=None: folder)
    loaded = satellite_planner._load_current_custom_antenna_payload("any-user")
    assert loaded == satellite_planner.normalize_custom_antenna(response.get_json()["custom_antenna"])


def test_clear_current_keeps_the_pattern_but_still_clears_run_output(current_dir, tmp_path):
    with APP.test_client() as client:
        assert _upload(client, "upload_csv", CSV_TEXT.encode(), "a.csv").status_code == 200
        folder = _find_current(tmp_path)
        (folder / "coverage_grid.csv").write_text("x\n", encoding="utf-8")
        (folder / "config.json").write_text("{}", encoding="utf-8")
        (folder / store.LEGACY_CUSTOM_ANTENNA_JSON).write_text("{}", encoding="utf-8")
        assert client.post("/clear_current").status_code == 200

    assert (folder / store.CUSTOM_ANTENNA_CSV_NAME).is_file()
    assert (folder / store.CUSTOM_ANTENNA_META_NAME).is_file()
    assert not (folder / "coverage_grid.csv").exists()
    assert not (folder / "config.json").exists()
    # The older format is not supported (Issue #149): a stale copy is just
    # another .json to clear.
    assert not (folder / store.LEGACY_CUSTOM_ANTENNA_JSON).exists()


def test_clear_route_removes_the_stored_pattern(current_dir, tmp_path):
    with APP.test_client() as client:
        assert _upload(client, "upload_csv", CSV_TEXT.encode(), "a.csv").status_code == 200
        folder = _find_current(tmp_path)
        response = client.post("/api/custom_antenna/clear")
    assert response.status_code == 200
    for name in (*store.CUSTOM_ANTENNA_PATTERN_NAMES, store.CUSTOM_ANTENNA_META_NAME):
        assert not (folder / name).exists()


def test_store_viewer_payload_does_not_write_to_current(current_dir, tmp_path):
    payload = {
        "enabled": True,
        "source_format": "csv",
        "frequency_hz": 12_000_000_000,
        "filename": "pattern.csv",
        "psi_deg": [0, 30],
        "phi_deg": [0, 90],
        "gain_dbi": [[10, 9], [8, 7]],
        "validation": {"is_valid": True, "errors": [], "warnings": []},
    }
    with APP.test_client() as client:
        response = client.post("/api/custom_antenna/store_viewer_payload", json={"custom_antenna": payload})
    assert response.status_code == 200
    written = [
        p.name
        for p in tmp_path.rglob("*")
        if p.is_file() and p.parent.name != satellite_planner.CUSTOM_ANTENNA_VIEWER_CACHE_DIRNAME
    ]
    assert written == []


@pytest.mark.parametrize(
    "meta",
    [
        {"custom_antenna_ref": "custom_antenna.json"},
        {"custom_antenna_ref": "../custom_antenna.csv"},
        {"custom_antenna_ref": "pattern.csv"},
        {"custom_antenna_ref": None},
        {"custom_antenna_ref": []},  # review 156-L: unhashable, must not raise
        {"custom_antenna_ref": {}},
        {"custom_antenna_ref": 5},
        {"custom_antenna_ref": "custom_antenna.csv", "custom_antenna_filename": "../x.csv"},
        {"custom_antenna_ref": "custom_antenna.csv", "custom_antenna_filename": "a\\b.csv"},
        {"custom_antenna_ref": "custom_antenna.csv", "custom_antenna_filename": "x" * 300},
        {"custom_antenna_ref": "custom_antenna.csv", "custom_antenna_frequency_hz": "abc"},
        {"custom_antenna_ref": "custom_antenna.csv", "custom_antenna_frequency_hz": -1},
        {"custom_antenna_ref": "custom_antenna.csv", "custom_antenna_frequency_hz": "nan"},
        {"custom_antenna_ref": "custom_antenna.csv", "custom_antenna_frequency_hz": True},
        "not a dict",
    ],
)
def test_meta_validation_rejects_anything_but_the_fixed_names(meta):
    assert store.validate_custom_antenna_meta(meta)


@pytest.mark.parametrize("value", [[], {}, 5, 5.0, True, None, "", "custom_antenna.json", "../custom_antenna.csv"])
def test_is_pattern_ref_rejects_anything_but_the_fixed_names(value):
    # Review 156-L: a list or dict must give False, not TypeError.
    assert store.is_pattern_ref(value) is False


def test_is_pattern_ref_accepts_both_fixed_names():
    assert all(store.is_pattern_ref(name) for name in store.CUSTOM_ANTENNA_PATTERN_NAMES)


@pytest.mark.parametrize("ref", [[], {}])
def test_parsing_with_a_non_string_reference_is_a_value_error(ref):
    with pytest.raises(ValueError, match="Unsupported custom antenna pattern reference"):
        store.parse_custom_antenna_pattern_text(CSV_TEXT, ref, filename="x.csv", frequency_hz=None)


def test_load_reports_missing_oversized_and_rejected_files(tmp_path, monkeypatch):
    meta = {"custom_antenna_ref": "custom_antenna.csv", "custom_antenna_filename": "a.csv"}
    payload, reason = store.load_custom_antenna_pattern(tmp_path, meta)
    assert payload is None and "missing" in reason

    (tmp_path / "custom_antenna.csv").write_text("not,a,pattern\n", encoding="utf-8")
    payload, reason = store.load_custom_antenna_pattern(tmp_path, meta)
    assert payload is None and "rejected" in reason

    (tmp_path / "custom_antenna.csv").write_text(CSV_TEXT, encoding="utf-8")
    monkeypatch.setattr(store, "CUSTOM_ANTENNA_UPLOAD_MAX_BYTES", 10)
    payload, reason = store.load_custom_antenna_pattern(tmp_path, meta)
    assert payload is None and "too large" in reason


# ---------------------------------------------------------------------------
# Stage 2: Open restores the project's pattern file to Current; the run path
# and Open parse the referenced file.
# ---------------------------------------------------------------------------

USER_ID = "dev-local-user"


def _saved_project(tmp_path, monkeypatch, name, **rf_extra):
    """A real saved project (via _do_save_project), then switched to the
    given rf fields on disk -- as a Stage 3 save, or an import, will leave it."""
    from tests.test_automatic_mcs_contract import _v2_rf

    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    payload = {
        "name": name,
        "constellation": {"mode": "synthetic", "synthetic": {}},
        "analysis": {"mode": "point", "point": {"lat": 12.97, "lon": 77.59, "min_el": 10}},
        "rf": _v2_rf(),
    }
    satellite_planner._do_save_project(json.loads(json.dumps(payload)), user_id=USER_ID)
    project_dir = satellite_planner.get_project_dir(name, user_id=USER_ID)
    config = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))
    config["rf"].update(rf_extra)
    (project_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")
    return project_dir


def _current(tmp_path) -> Path:
    return satellite_planner.get_project_dir(satellite_planner.CURRENT_PROJECT_FOLDER, user_id=USER_ID)


FFD_META = {
    "antenna_model": "custom",
    "custom_antenna_ref": "custom_antenna.ffd",
    "custom_antenna_filename": "Dish 12G.ffd",
    "custom_antenna_frequency_hz": "12000000000",
}


def test_open_restores_the_pattern_file_to_current_and_returns_the_parsed_pattern(tmp_path, monkeypatch):
    project_dir = _saved_project(tmp_path, monkeypatch, "OpenFfd", **FFD_META)
    (project_dir / "custom_antenna.ffd").write_bytes(FFD_NO_HEADER.encode("utf-8"))
    # A different, earlier pattern in Current must be replaced, not kept.
    store.write_custom_antenna_pattern(
        _current(tmp_path), "custom_antenna.csv", CSV_TEXT, filename="old.csv", frequency_hz="12000000000"
    )

    with APP.test_client() as client:
        response = client.get("/load_project/OpenFfd")
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert "custom_antenna_restore_warning" not in data

    expected = store.parse_custom_antenna_pattern_text(
        FFD_NO_HEADER, "custom_antenna.ffd", filename="Dish 12G.ffd", frequency_hz="12000000000"
    )
    assert data["rf"]["custom_antenna"] == satellite_planner.normalize_custom_antenna(expected)
    assert data["rf"]["custom_antenna_filename"] == "Dish 12G.ffd"

    current = _current(tmp_path)
    assert (current / "custom_antenna.ffd").read_bytes() == FFD_NO_HEADER.encode("utf-8")
    assert not (current / "custom_antenna.csv").exists()
    assert store.read_custom_antenna_meta(current) == {
        "custom_antenna_ref": "custom_antenna.ffd",
        "custom_antenna_filename": "Dish 12G.ffd",
        "custom_antenna_frequency_hz": "12000000000",
    }
    # And the run path now finds it there.
    assert satellite_planner._load_current_custom_antenna_payload(USER_ID) == data["rf"]["custom_antenna"]


def test_open_with_missing_pattern_file_warns_and_leaves_current_empty(tmp_path, monkeypatch):
    _saved_project(tmp_path, monkeypatch, "OpenMissing", **FFD_META)
    store.write_custom_antenna_pattern(
        _current(tmp_path), "custom_antenna.csv", CSV_TEXT, filename="old.csv", frequency_hz="12000000000"
    )

    with APP.test_client() as client:
        data = client.get("/load_project/OpenMissing").get_json()

    assert "missing" in data["custom_antenna_restore_warning"]
    assert "Upload the pattern CSV or FFD file again" in data["custom_antenna_restore_warning"]
    assert data["rf"]["custom_antenna"]["enabled"] is False
    current = _current(tmp_path)
    for name in (*store.CUSTOM_ANTENNA_PATTERN_NAMES, store.CUSTOM_ANTENNA_META_NAME):
        assert not (current / name).exists()


def test_open_ignores_an_inline_payload_next_to_a_rejected_pattern_file(tmp_path, monkeypatch):
    forged = {
        "enabled": True,
        "source_format": "csv",
        "frequency_hz": 12_000_000_000,
        "psi_deg": [0, 30],
        "phi_deg": [0, 90],
        "gain_dbi": [[10, 9], [8, 7]],
    }
    project_dir = _saved_project(tmp_path, monkeypatch, "OpenForged", **FFD_META, custom_antenna=forged)
    (project_dir / "custom_antenna.ffd").write_text("not an ffd\n", encoding="utf-8")

    with APP.test_client() as client:
        data = client.get("/load_project/OpenForged").get_json()

    assert "rejected" in data["custom_antenna_restore_warning"]
    assert data["rf"]["custom_antenna"]["enabled"] is False


def test_open_records_a_frequency_mismatch_as_a_restore_problem(tmp_path, monkeypatch):
    project_dir = _saved_project(
        tmp_path, monkeypatch, "OpenMismatch", **{**FFD_META, "custom_antenna_frequency_hz": "14000000000"}
    )
    (project_dir / "custom_antenna.ffd").write_text(
        "frequency_hz=12000000000\n" + FFD_NO_HEADER, encoding="utf-8"
    )
    with APP.test_client() as client:
        data = client.get("/load_project/OpenMismatch").get_json()
    assert "does not match" in data["custom_antenna_restore_warning"]


def test_open_non_custom_project_clears_currents_pattern_without_warning(tmp_path, monkeypatch):
    _saved_project(tmp_path, monkeypatch, "OpenGaussian")
    store.write_custom_antenna_pattern(
        _current(tmp_path), "custom_antenna.csv", CSV_TEXT, filename="old.csv", frequency_hz="12000000000"
    )
    with APP.test_client() as client:
        data = client.get("/load_project/OpenGaussian").get_json()
    assert "custom_antenna_restore_warning" not in data
    assert not (_current(tmp_path) / "custom_antenna.csv").exists()


def test_run_hydration_falls_back_to_currents_config_reference(tmp_path, monkeypatch):
    # No meta file in Current -- only config.json naming the pattern file,
    # the shape a Stage 3 autosave leaves.
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    current = _current(tmp_path)
    current.mkdir(parents=True)
    (current / "custom_antenna.csv").write_text(CSV_TEXT, encoding="utf-8")
    (current / "config.json").write_text(
        json.dumps(
            {
                "rf": {
                    "antenna_model": "custom",
                    "custom_antenna_ref": "custom_antenna.csv",
                    "custom_antenna_filename": "a.csv",
                    "custom_antenna_frequency_hz": "12000000000",
                }
            }
        ),
        encoding="utf-8",
    )
    params = satellite_planner._hydrate_current_custom_antenna_params({"antenna_model": "custom"}, user_id=USER_ID)
    assert params["custom_antenna"]["validation"]["is_valid"] is True
    assert params["custom_antenna"]["filename"] == "a.csv"


# ---------------------------------------------------------------------------
# Stage 3: Save writes the stored pattern file (never the browser's payload),
# a run keeps its own copy, and autosave records the reference only.
# ---------------------------------------------------------------------------

CSV_B = "psi_deg,phi_deg,gain_dbi\n0,0,20\n0,90,15\n30,0,12\n30,90,9\n"


def _custom_save_payload(name, **rf_extra):
    from tests.test_automatic_mcs_contract import _v2_rf

    rf = _v2_rf(antenna_model="custom")
    rf.update(rf_extra)
    return {
        "name": name,
        "constellation": {"mode": "synthetic", "synthetic": {}},
        "analysis": {"mode": "point", "point": {"lat": 12.97, "lon": 77.59, "min_el": 10}},
        "rf": rf,
    }


def _store_in_current(tmp_path, text, filename, ref="custom_antenna.csv", frequency_hz="12000000000"):
    return store.write_custom_antenna_pattern(
        _current(tmp_path), ref, text, filename=filename, frequency_hz=frequency_hz
    )


def _save_messages():
    return list(satellite_planner.get_user_state(USER_ID).save_progress.get("messages") or [])


def _save_result_warnings():
    """The warnings the last save returned for the page (review 156-G)."""
    result = satellite_planner.get_user_state(USER_ID).save_progress.get("result") or {}
    return list(result.get("warnings") or [])


def _project_files(project_dir: Path) -> set[str]:
    return {p.name for p in project_dir.iterdir() if p.is_file()}


FORGED_BROWSER_RF = {
    # What a stale or tampered page could send: none of it may be saved.
    "custom_antenna": {
        "enabled": True,
        "source_format": "csv",
        "frequency_hz": 12_000_000_000,
        "psi_deg": [0, 30],
        "phi_deg": [0, 90],
        "gain_dbi": [[1, 1], [1, 1]],
    },
    "custom_antenna_ref": "custom_antenna.ffd",
    "custom_antenna_filename": "forged.ffd",
    "custom_antenna_frequency_hz": "1",
}


def test_config_only_save_writes_currents_pattern_file_not_the_browsers_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    _store_in_current(tmp_path, CSV_TEXT, "My Pattern.csv")

    # Review 156-A: a page pattern that is not Current's file saves no file
    # (and says so) -- the page's pattern is only compared, never written.
    satellite_planner._do_save_project(_custom_save_payload("SaveForged", **FORGED_BROWSER_RF), user_id=USER_ID)
    forged_dir = satellite_planner.get_project_dir("SaveForged", user_id=USER_ID)
    assert not (_project_files(forged_dir) & {"custom_antenna.csv", "custom_antenna.ffd"})
    assert _save_result_warnings() and "pattern file was not saved" in _save_result_warnings()[0]

    # The page showing Current's pattern: Current's file is written, and the
    # page-sent reference/filename/frequency are still ignored.
    page = _current_payload()
    satellite_planner._do_save_project(
        _custom_save_payload("SaveCsv", **{**FORGED_BROWSER_RF, "custom_antenna": page}), user_id=USER_ID
    )
    assert _save_result_warnings() == []

    project_dir = satellite_planner.get_project_dir("SaveCsv", user_id=USER_ID)
    assert (project_dir / "custom_antenna.csv").read_bytes() == CSV_TEXT.encode("utf-8")
    files = _project_files(project_dir)
    assert "custom_antenna.ffd" not in files
    assert store.LEGACY_CUSTOM_ANTENNA_JSON not in files
    assert store.CUSTOM_ANTENNA_META_NAME not in files  # config.json holds the reference

    rf = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))["rf"]
    assert rf["custom_antenna"] == satellite_planner.default_custom_antenna()
    assert (rf["custom_antenna_ref"], rf["custom_antenna_filename"], rf["custom_antenna_frequency_hz"]) == (
        "custom_antenna.csv",
        "My Pattern.csv",
        "12000000000",
    )

    # Round trip: Open parses it back to exactly what the upload produced.
    expected = satellite_planner.normalize_custom_antenna(
        store.parse_custom_antenna_pattern_text(
            CSV_TEXT, "custom_antenna.csv", filename="My Pattern.csv", frequency_hz="12000000000"
        )
    )
    with APP.test_client() as client:
        data = client.get("/load_project/SaveCsv").get_json()
    assert data["rf"]["custom_antenna"] == expected
    assert "custom_antenna_restore_warning" not in data


def test_save_without_a_stored_pattern_warns_and_writes_no_reference(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)

    satellite_planner._do_save_project(_custom_save_payload("SaveNone", **FORGED_BROWSER_RF), user_id=USER_ID)

    project_dir = satellite_planner.get_project_dir("SaveNone", user_id=USER_ID)
    rf = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))["rf"]
    assert "custom_antenna_ref" not in rf and "custom_antenna_filename" not in rf
    assert rf["custom_antenna"] == satellite_planner.default_custom_antenna()
    assert not (_project_files(project_dir) & {"custom_antenna.csv", "custom_antenna.ffd", "custom_antenna.json"})
    assert any("Custom Antenna pattern file was not saved" in m for m in _save_messages())


def test_non_custom_save_writes_no_pattern_even_if_current_has_one(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    _store_in_current(tmp_path, CSV_TEXT, "a.csv")
    payload = _custom_save_payload("SaveGaussian", **FORGED_BROWSER_RF)
    payload["rf"]["antenna_model"] = "gaussian"

    satellite_planner._do_save_project(payload, user_id=USER_ID)

    project_dir = satellite_planner.get_project_dir("SaveGaussian", user_id=USER_ID)
    rf = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))["rf"]
    assert not any(key in rf for key in store.META_KEYS)
    assert "custom_antenna.csv" not in _project_files(project_dir)


def test_overwrite_save_replaces_the_other_format(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    _store_in_current(tmp_path, FFD_NO_HEADER, "a.ffd", ref="custom_antenna.ffd")
    satellite_planner._do_save_project(
        _custom_save_payload("SaveSwap", custom_antenna=_current_payload()), user_id=USER_ID
    )
    assert "custom_antenna.ffd" in _project_files(satellite_planner.get_project_dir("SaveSwap", user_id=USER_ID))

    _store_in_current(tmp_path, CSV_TEXT, "b.csv")
    payload = _custom_save_payload("SaveSwap", custom_antenna=_current_payload())
    payload["overwrite"] = True
    satellite_planner._do_save_project(payload, user_id=USER_ID)

    files = _project_files(satellite_planner.get_project_dir("SaveSwap", user_id=USER_ID))
    assert "custom_antenna.csv" in files and "custom_antenna.ffd" not in files


def _current_payload():
    source, payload, reason = satellite_planner._current_custom_antenna_source(USER_ID)
    assert reason == "", reason
    return payload


def _binding(record):
    return {"run_id": None, "replay": None, "exports_dir": None, "warnings": [], "inputs": record}


def test_run_records_its_pattern_and_run_bound_save_writes_it_after_a_new_upload(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    _store_in_current(tmp_path, CSV_TEXT, "used-by-run.csv")
    record = {"custom_antenna": _current_payload()}
    satellite_planner._record_run_custom_antenna_source(record, {"antenna_model": "custom"}, USER_ID)
    assert record["custom_antenna_source"]["text"] == CSV_TEXT
    assert record["custom_antenna_source"]["custom_antenna_filename"] == "used-by-run.csv"

    # The user uploads a different pattern after the run, then saves the run.
    _store_in_current(tmp_path, CSV_B, "uploaded-later.csv")
    satellite_planner._do_save_project(
        _custom_save_payload("SaveRunBound"), user_id=USER_ID, run_binding=_binding(record)
    )

    project_dir = satellite_planner.get_project_dir("SaveRunBound", user_id=USER_ID)
    assert (project_dir / "custom_antenna.csv").read_bytes() == CSV_TEXT.encode("utf-8")
    rf = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))["rf"]
    assert rf["custom_antenna_filename"] == "used-by-run.csv"


def test_run_records_no_source_when_currents_file_is_not_what_the_run_used(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    _store_in_current(tmp_path, CSV_B, "other.csv")
    run_payload = satellite_planner.normalize_custom_antenna(
        store.parse_custom_antenna_pattern_text(
            CSV_TEXT, "custom_antenna.csv", filename="x.csv", frequency_hz="12000000000"
        )
    )
    record = {"custom_antenna": run_payload}
    satellite_planner._record_run_custom_antenna_source(record, {"antenna_model": "custom"}, USER_ID)
    assert "custom_antenna_source" not in record

    # ...so the run-bound save warns instead of writing a mismatched file.
    satellite_planner._do_save_project(
        _custom_save_payload("SaveMismatch"), user_id=USER_ID, run_binding=_binding(record)
    )
    project_dir = satellite_planner.get_project_dir("SaveMismatch", user_id=USER_ID)
    assert "custom_antenna.csv" not in _project_files(project_dir)
    assert any("Custom Antenna pattern file was not saved" in m for m in _save_messages())


def test_run_recorded_before_this_change_uses_current_only_if_it_matches(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    _store_in_current(tmp_path, CSV_TEXT, "a.csv")
    old_record = {"custom_antenna": _current_payload()}  # no custom_antenna_source
    data = _custom_save_payload("x")
    assert satellite_planner._project_save_custom_antenna_source(data, _binding(old_record), USER_ID)["text"] == CSV_TEXT

    _store_in_current(tmp_path, CSV_B, "b.csv")
    assert satellite_planner._project_save_custom_antenna_source(data, _binding(old_record), USER_ID) is None


def test_run_without_a_viewer_handle_records_currents_pattern_as_its_payload(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    _store_in_current(tmp_path, CSV_TEXT, "a.csv")
    record = {}
    satellite_planner._record_run_custom_antenna_source(record, {"antenna_model": "custom"}, USER_ID)
    assert record["custom_antenna"] == _current_payload()
    assert record["custom_antenna_source"]["custom_antenna_ref"] == "custom_antenna.csv"


def test_non_custom_run_records_no_pattern_source(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    _store_in_current(tmp_path, CSV_TEXT, "a.csv")
    record = {}
    satellite_planner._record_run_custom_antenna_source(record, {"antenna_model": "gaussian"}, USER_ID)
    assert record == {}


def test_run_bound_config_drops_a_page_supplied_reference():
    from tests.test_save_project_run_binding import _inputs

    record = _inputs("r1", "point", antenna_model="custom")
    config = satellite_planner._config_from_run_inputs({"rf": dict(FORGED_BROWSER_RF)}, record)
    assert not any(key in config["rf"] for key in store.META_KEYS)


def test_autosave_records_currents_reference_and_writes_no_json_pattern(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    _store_in_current(tmp_path, CSV_TEXT, "auto.csv")
    with APP.test_client() as client:
        response = client.post("/save_run_config", json=_custom_save_payload("ignored", **FORGED_BROWSER_RF))
    assert response.status_code == 200, response.get_json()

    current = _current(tmp_path)
    rf = json.loads((current / "config.json").read_text(encoding="utf-8"))["rf"]
    assert rf["custom_antenna"] == satellite_planner.default_custom_antenna()
    assert (rf["custom_antenna_ref"], rf["custom_antenna_filename"]) == ("custom_antenna.csv", "auto.csv")
    assert not (current / store.LEGACY_CUSTOM_ANTENNA_JSON).exists()


# ---------------------------------------------------------------------------
# The older custom_antenna.json format is not supported (Issue #149,
# "Compatibility"): Open reports the pattern as not restored, and nothing
# writes that format.
# ---------------------------------------------------------------------------

LEGACY_PAYLOAD = satellite_planner.normalize_custom_antenna(
    store.parse_custom_antenna_pattern_text(
        CSV_TEXT, "custom_antenna.csv", filename="old-release.csv", frequency_hz="12000000000"
    )
)


def _legacy_project(tmp_path, monkeypatch, name):
    project_dir = _saved_project(
        tmp_path, monkeypatch, name, antenna_model="custom", custom_antenna_ref="custom_antenna.json"
    )
    (project_dir / "custom_antenna.json").write_text(json.dumps(LEGACY_PAYLOAD), encoding="utf-8")
    return project_dir


def test_open_legacy_project_reports_the_pattern_as_not_restored(tmp_path, monkeypatch):
    _legacy_project(tmp_path, monkeypatch, "LegacyOpen")
    _store_in_current(tmp_path, CSV_B, "previous.csv")

    with APP.test_client() as client:
        data = client.get("/load_project/LegacyOpen").get_json()

    assert data["rf"]["custom_antenna"]["enabled"] is False
    assert data["custom_antenna_restore_warning"] == (
        "The Custom Antenna pattern could not be loaded (the project does not include a pattern file). "
        "Upload the pattern CSV or FFD file again."
    )
    # Nothing is kept in Current, not even the previous upload.
    current = _current(tmp_path)
    assert not {p.name for p in current.iterdir()} & {
        *store.CUSTOM_ANTENNA_PATTERN_NAMES,
        store.CUSTOM_ANTENNA_META_NAME,
        store.LEGACY_CUSTOM_ANTENNA_JSON,
    }
    assert satellite_planner._load_current_custom_antenna_payload(USER_ID) is None


def test_resaving_an_opened_legacy_project_writes_no_json_pattern_and_warns(tmp_path, monkeypatch):
    _legacy_project(tmp_path, monkeypatch, "LegacyResave")
    with APP.test_client() as client:
        client.get("/load_project/LegacyResave")

    payload = _custom_save_payload("LegacyResave", custom_antenna=LEGACY_PAYLOAD)  # a stale page
    payload["overwrite"] = True
    satellite_planner._do_save_project(payload, user_id=USER_ID)

    project_dir = satellite_planner.get_project_dir("LegacyResave", user_id=USER_ID)
    files = _project_files(project_dir)
    assert not files & {*store.CUSTOM_ANTENNA_PATTERN_NAMES, store.LEGACY_CUSTOM_ANTENNA_JSON}
    rf = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))["rf"]
    assert not any(key in rf for key in store.META_KEYS)
    assert any("pattern file was not saved" in m for m in _save_result_warnings())


def test_uploading_a_file_after_opening_a_legacy_project_saves_the_file(tmp_path, monkeypatch):
    _legacy_project(tmp_path, monkeypatch, "LegacyUpgrade")
    with APP.test_client() as client:
        client.get("/load_project/LegacyUpgrade")
        assert _upload(client, "upload_csv", CSV_B.encode(), "new.csv").status_code == 200

    payload = _custom_save_payload("LegacyUpgrade", custom_antenna=_current_payload())
    payload["overwrite"] = True
    satellite_planner._do_save_project(payload, user_id=USER_ID)

    project_dir = satellite_planner.get_project_dir("LegacyUpgrade", user_id=USER_ID)
    files = _project_files(project_dir)
    assert "custom_antenna.csv" in files and store.LEGACY_CUSTOM_ANTENNA_JSON not in files
    rf = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))["rf"]
    assert (rf["custom_antenna_ref"], rf["custom_antenna_filename"]) == ("custom_antenna.csv", "new.csv")


# ---------------------------------------------------------------------------
# Review 156-A: a save checks Current's file against the page's pattern, and
# an overwrite keeps the project's own file when it is the pattern saved.
# Current is one folder per account, so another tab or device can change it
# between Open and Save.
# ---------------------------------------------------------------------------

CSV_Z = "psi_deg,phi_deg,gain_dbi\n0,0,30\n0,90,25\n30,0,22\n30,90,19\n"


def _opened_project_x(tmp_path, monkeypatch, name):
    """Tab A: a project saved with pattern X, then opened (Current holds X).
    Returns (project_dir, X's payload as the page holds it)."""
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    _store_in_current(tmp_path, CSV_TEXT, "x.csv")
    satellite_planner._do_save_project(_custom_save_payload(name, custom_antenna=_current_payload()), user_id=USER_ID)
    with APP.test_client() as client:
        page = client.get(f"/load_project/{name}").get_json()["rf"]["custom_antenna"]
    # The browser's JSON round trip (integral floats come back as ints).
    return satellite_planner.get_project_dir(name, user_id=USER_ID), json.loads(json.dumps(page))


def _save_overwrite(name, page):
    payload = _custom_save_payload(name, custom_antenna=page)
    payload["overwrite"] = True
    satellite_planner._do_save_project(payload, user_id=USER_ID)


@pytest.mark.parametrize("other_tab", ["uploads_y", "clears_current"])
def test_two_tab_overwrite_keeps_the_projects_own_pattern(tmp_path, monkeypatch, other_tab):
    project_dir, page = _opened_project_x(tmp_path, monkeypatch, "TwoTabs")
    if other_tab == "uploads_y":  # S1b (S1 leaves Current the same way)
        _store_in_current(tmp_path, CSV_B, "other.csv")
    else:  # S6: the other tab opens a non-custom project, or uses New Project / Clear
        store.clear_custom_antenna_pattern(_current(tmp_path))

    _save_overwrite("TwoTabs", page)

    assert (project_dir / "custom_antenna.csv").read_bytes() == CSV_TEXT.encode("utf-8")
    rf = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))["rf"]
    assert rf["custom_antenna_filename"] == "x.csv"
    assert _save_result_warnings() == []


def test_overwrite_with_a_different_page_pattern_does_not_keep_the_old_file(tmp_path, monkeypatch):
    project_dir, _page = _opened_project_x(tmp_path, monkeypatch, "TwoTabsZ")
    _store_in_current(tmp_path, CSV_B, "other.csv")  # the other tab's pattern
    z = satellite_planner.normalize_custom_antenna(
        store.parse_custom_antenna_pattern_text(CSV_Z, "custom_antenna.csv", filename="z.csv", frequency_hz="12000000000")
    )

    _save_overwrite("TwoTabsZ", z)

    assert not (_project_files(project_dir) & {"custom_antenna.csv", "custom_antenna.ffd"})
    assert any("pattern file was not saved" in m for m in _save_result_warnings())


def test_two_tab_save_as_warns_and_writes_no_file(tmp_path, monkeypatch):
    _project_dir, page = _opened_project_x(tmp_path, monkeypatch, "TwoTabsSrc")
    _store_in_current(tmp_path, CSV_B, "other.csv")

    satellite_planner._do_save_project(_custom_save_payload("TwoTabsCopy", custom_antenna=page), user_id=USER_ID)

    copy_dir = satellite_planner.get_project_dir("TwoTabsCopy", user_id=USER_ID)
    assert not (_project_files(copy_dir) & {"custom_antenna.csv", "custom_antenna.ffd"})
    assert any("pattern file was not saved" in m for m in _save_result_warnings())


def test_single_tab_open_then_save_keeps_the_pattern(tmp_path, monkeypatch):
    project_dir, page = _opened_project_x(tmp_path, monkeypatch, "OneTab")
    _save_overwrite("OneTab", page)
    assert (project_dir / "custom_antenna.csv").read_bytes() == CSV_TEXT.encode("utf-8")
    assert _save_result_warnings() == []


def test_page_without_a_pattern_saves_no_file(tmp_path, monkeypatch):
    # S2/S5: a rejected upload, an un-uploaded pick or a reload leaves the page
    # with no pattern; Current's earlier upload is not saved in its place.
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    _store_in_current(tmp_path, CSV_TEXT, "earlier.csv")
    satellite_planner._do_save_project(_custom_save_payload("NoPagePattern"), user_id=USER_ID)
    project_dir = satellite_planner.get_project_dir("NoPagePattern", user_id=USER_ID)
    assert "custom_antenna.csv" not in _project_files(project_dir)
    assert any("pattern file was not saved" in m for m in _save_result_warnings())


# ---------------------------------------------------------------------------
# Stage 4: Import restores the pattern file only from a top-level fixed-name
# member that parses; otherwise it says so. CLI parses the stored file.
# ---------------------------------------------------------------------------

import io
import zipfile

import cli_config

FIXTURE_CONFIG = Path("tests/baselines/automatic_mcs_v1/01_point_fixed_v1.json")


def _import_config(name, **rf_extra):
    config = json.loads(FIXTURE_CONFIG.read_text(encoding="utf-8"))
    config["name"] = name
    config["rf"]["antenna_model"] = "custom"
    config["rf"].update(rf_extra)
    return config


CSV_META = {
    "custom_antenna_ref": "custom_antenna.csv",
    "custom_antenna_filename": "Imported.csv",
    "custom_antenna_frequency_hz": "12000000000",
}


def _zip(members: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content if isinstance(content, bytes) else content.encode("utf-8"))
    return buffer.getvalue()


def _import(client, body: bytes, filename="project.zip", overwrite=True):
    return client.post(
        "/import_project" + ("?overwrite=1" if overwrite else ""),
        data={"config_file": (io.BytesIO(body), filename)},
        content_type="multipart/form-data",
    )


def _imported(tmp_path, monkeypatch, name, members, filename="project.zip"):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    body = members if isinstance(members, bytes) else _zip(members)
    with APP.test_client() as client:
        response = _import(client, body, filename)
    assert response.status_code == 200, response.get_json()
    project_dir = satellite_planner.get_project_dir(name, user_id=USER_ID)
    config = json.loads((project_dir / "config.json").read_text(encoding="utf-8"))
    return response.get_json(), project_dir, config["rf"]


def test_zip_import_restores_the_named_pattern_file_and_open_parses_it(tmp_path, monkeypatch):
    config = _import_config("ImpOk", **CSV_META)
    body, project_dir, rf = _imported(
        tmp_path, monkeypatch, "ImpOk", {"config.json": json.dumps(config), "custom_antenna.csv": CSV_TEXT}
    )
    assert body["custom_antenna_restored"] is True and "custom_antenna_message" not in body
    assert (project_dir / "custom_antenna.csv").read_bytes() == CSV_TEXT.encode("utf-8")
    assert store.CUSTOM_ANTENNA_META_NAME not in _project_files(project_dir)
    assert (rf["custom_antenna_ref"], rf["custom_antenna_filename"]) == ("custom_antenna.csv", "Imported.csv")
    assert rf["custom_antenna"] == satellite_planner.default_custom_antenna()

    with APP.test_client() as client:
        data = client.get("/load_project/ImpOk").get_json()
    assert data["rf"]["custom_antenna"]["validation"]["is_valid"] is True
    assert "custom_antenna_restore_warning" not in data


def test_json_only_import_of_a_custom_config_says_the_pattern_was_not_in_the_import(tmp_path, monkeypatch):
    config = _import_config("ImpJson", **CSV_META)
    body, project_dir, rf = _imported(tmp_path, monkeypatch, "ImpJson", json.dumps(config).encode(), "config.json")
    assert body["custom_antenna_restored"] is False
    assert body["custom_antenna_message"] == (
        "Imported. The Custom Antenna pattern file was not in the import. "
        "Upload the pattern CSV or FFD file again."
    )
    assert not any(key in rf for key in store.META_KEYS)


@pytest.mark.parametrize(
    "members, expected",
    [
        ({}, "was not in the import"),
        ({"project/custom_antenna.csv": CSV_TEXT}, "was not in the import"),  # nested member
        ({"Custom_Antenna.csv": CSV_TEXT}, "was not in the import"),  # not the exact fixed name
        ({"custom_antenna.ffd": FFD_NO_HEADER}, "was not in the import"),  # not the referenced one
        ({"custom_antenna.csv": "not,a,pattern\n"}, "was rejected"),
        ({"custom_antenna.csv": b"\xff\xfe\x00\x00"}, "is not UTF-8 text"),
    ],
)
def test_zip_import_does_not_write_an_unusable_pattern(tmp_path, monkeypatch, members, expected):
    config = _import_config("ImpBad", **CSV_META)
    body, project_dir, rf = _imported(
        tmp_path, monkeypatch, "ImpBad", {"config.json": json.dumps(config), **members}
    )
    assert body["custom_antenna_restored"] is False
    assert expected in body["custom_antenna_message"]
    assert not (_project_files(project_dir) & {"custom_antenna.csv", "custom_antenna.ffd"})
    assert not any(key in rf for key in store.META_KEYS)


def test_zip_import_skips_an_oversized_pattern_without_reading_it(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "CUSTOM_ANTENNA_UPLOAD_MAX_BYTES", 20)
    config = _import_config("ImpBig", **CSV_META)
    body, project_dir, _rf = _imported(
        tmp_path, monkeypatch, "ImpBig", {"config.json": json.dumps(config), "custom_antenna.csv": CSV_TEXT}
    )
    assert "larger than" in body["custom_antenna_message"]
    assert "custom_antenna.csv" not in _project_files(project_dir)


def test_pattern_counts_against_the_zip_content_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    config = json.dumps(_import_config("ImpCap", **CSV_META))
    monkeypatch.setattr(satellite_planner, "IMPORT_PROJECT_ZIP_CONTENT_MAX_BYTES", len(config) + 10)
    with APP.test_client() as client:
        response = _import(client, _zip({"config.json": config, "custom_antenna.csv": CSV_TEXT}))
    assert response.status_code == 413
    assert "antenna pattern" in response.get_json()["error"]


def test_an_oversized_pattern_member_does_not_count_against_the_zip_content_cap(tmp_path, monkeypatch):
    # It is never read (reported as not restorable), so it must not make the
    # import fail the content cap either.
    monkeypatch.setattr(satellite_planner, "CUSTOM_ANTENNA_UPLOAD_MAX_BYTES", 20)
    config = json.dumps(_import_config("ImpCapBig", **CSV_META))
    monkeypatch.setattr(satellite_planner, "IMPORT_PROJECT_ZIP_CONTENT_MAX_BYTES", len(config) + 10)
    body, _project_dir, _rf = _imported(
        tmp_path, monkeypatch, "ImpCapBig", {"config.json": config, "custom_antenna.csv": CSV_TEXT}
    )
    assert "larger than" in body["custom_antenna_message"]


@pytest.mark.parametrize(
    "rf_extra, members, expected",
    [
        # The older custom_antenna.json format is not supported (Issue #149):
        # reported with the item-7 message.
        (
            {"custom_antenna_ref": "custom_antenna.json"},
            {"custom_antenna.json": json.dumps({"enabled": True})},
            "was not in the import",
        ),
        ({}, {"custom_antenna.json": json.dumps({"enabled": True})}, "was not in the import"),
        # A reference that is not one of the fixed names.
        ({**CSV_META, "custom_antenna_ref": "../custom_antenna.csv"}, {}, "reference is invalid"),
        ({**CSV_META, "custom_antenna_frequency_hz": "-5"}, {"custom_antenna.csv": CSV_TEXT}, "reference is invalid"),
    ],
)
def test_zip_import_refuses_legacy_and_invalid_references(tmp_path, monkeypatch, rf_extra, members, expected):
    config = _import_config("ImpRef", **rf_extra)
    body, project_dir, rf = _imported(
        tmp_path, monkeypatch, "ImpRef", {"config.json": json.dumps(config), **members}
    )
    assert expected in body["custom_antenna_message"]
    assert not (_project_files(project_dir) & {"custom_antenna.csv", "custom_antenna.ffd", "custom_antenna.json"})


def test_import_drops_an_inline_pattern(tmp_path, monkeypatch):
    config = _import_config("ImpInline", custom_antenna=FORGED_BROWSER_RF["custom_antenna"])
    body, _project_dir, rf = _imported(tmp_path, monkeypatch, "ImpInline", {"config.json": json.dumps(config)})
    assert body["custom_antenna_restored"] is False
    assert rf["custom_antenna"] == satellite_planner.default_custom_antenna()


def test_overwrite_import_removes_the_previous_projects_pattern(tmp_path, monkeypatch):
    first = _import_config("ImpOver", **{**CSV_META, "custom_antenna_ref": "custom_antenna.ffd"})
    _body, project_dir, _rf = _imported(
        tmp_path, monkeypatch, "ImpOver", {"config.json": json.dumps(first), "custom_antenna.ffd": FFD_NO_HEADER}
    )
    assert "custom_antenna.ffd" in _project_files(project_dir)

    body, project_dir, rf = _imported(
        tmp_path, monkeypatch, "ImpOver", {"config.json": json.dumps(_import_config("ImpOver", **CSV_META))}
    )
    assert body["custom_antenna_restored"] is False
    assert not (_project_files(project_dir) & {"custom_antenna.csv", "custom_antenna.ffd"})


@pytest.mark.parametrize("bad_ref", [[], {}])
def test_overwrite_import_with_a_non_string_reference_completes_without_the_pattern(tmp_path, monkeypatch, bad_ref):
    # Review 156-L: this used to return 500 after the old pattern was deleted,
    # leaving the old config.json pointing at a missing file.
    first = _import_config("ImpNonStr", **CSV_META)
    _body, project_dir, _rf = _imported(
        tmp_path, monkeypatch, "ImpNonStr", {"config.json": json.dumps(first), "custom_antenna.csv": CSV_TEXT}
    )
    (project_dir / "notes.txt").write_text("kept", encoding="utf-8")

    second = _import_config("ImpNonStr", **{**CSV_META, "custom_antenna_ref": bad_ref})
    body, project_dir, rf = _imported(
        tmp_path, monkeypatch, "ImpNonStr", {"config.json": json.dumps(second), "custom_antenna.csv": CSV_TEXT}
    )
    assert body["success"] is True
    assert body["custom_antenna_restored"] is False
    assert "could not be restored" in body["custom_antenna_message"]
    assert "reference is invalid" in body["custom_antenna_message"]
    assert "custom_antenna_ref" not in rf
    files = _project_files(project_dir)
    assert not (files & {"custom_antenna.csv", "custom_antenna.ffd"})
    assert "notes.txt" in files


def test_fresh_import_with_a_non_string_reference_completes_without_the_pattern(tmp_path, monkeypatch):
    config = _import_config("ImpNonStrNew", **{**CSV_META, "custom_antenna_ref": []})
    body, project_dir, rf = _imported(
        tmp_path, monkeypatch, "ImpNonStrNew", {"config.json": json.dumps(config), "custom_antenna.csv": CSV_TEXT}
    )
    assert body["success"] is True
    assert "reference is invalid" in body["custom_antenna_message"]
    assert "custom_antenna_ref" not in rf
    assert not (_project_files(project_dir) & {"custom_antenna.csv", "custom_antenna.ffd"})


def test_non_custom_import_reports_nothing_about_patterns(tmp_path, monkeypatch):
    config = _import_config("ImpGauss")
    config["rf"]["antenna_model"] = "gaussian"
    body, _project_dir, rf = _imported(tmp_path, monkeypatch, "ImpGauss", {"config.json": json.dumps(config)})
    assert "custom_antenna_restored" not in body and "custom_antenna_message" not in body


def test_save_download_zip_import_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    uploaded = b"\xef\xbb\xbf" + FFD_NO_HEADER.replace("\n", "\r\n").encode("utf-8")  # BOM + CRLF
    _store_in_current(tmp_path, uploaded, "Round Trip.ffd", ref="custom_antenna.ffd")
    satellite_planner._do_save_project(
        _custom_save_payload("RoundTrip", custom_antenna=_current_payload()), user_id=USER_ID
    )
    project_dir = satellite_planner.get_project_dir("RoundTrip", user_id=USER_ID)
    with APP.test_client() as client:
        before = client.get("/load_project/RoundTrip").get_json()["rf"]["custom_antenna"]
        listed = sorted(p.name for p in project_dir.iterdir() if p.is_file())
        assert "custom_antenna.ffd" in listed
        zipped = client.post("/user_files/RoundTrip/download_zip", json={"filenames": listed})
        assert zipped.status_code == 200
        import shutil

        shutil.rmtree(project_dir)
        response = _import(client, zipped.data)
        assert response.get_json()["custom_antenna_restored"] is True
        after = client.get("/load_project/RoundTrip").get_json()["rf"]["custom_antenna"]
    assert after == before and after["validation"]["is_valid"] is True
    # Issue #149 Test 3: the imported file is byte-identical to the upload.
    assert (project_dir / "custom_antenna.ffd").read_bytes() == uploaded


def test_zip_download_of_config_json_alone_carries_its_pattern_file(tmp_path, monkeypatch):
    # Review 156-I / Issue #149 item 5.
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    _store_in_current(tmp_path, CSV_TEXT, "Paired.csv")
    satellite_planner._do_save_project(
        _custom_save_payload("Paired", custom_antenna=_current_payload()), user_id=USER_ID
    )
    project_dir = satellite_planner.get_project_dir("Paired", user_id=USER_ID)
    with APP.test_client() as client:
        zipped = client.post("/user_files/Paired/download_zip", json={"filenames": ["config.json"]})
        assert zipped.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zipped.data)) as archive:
            assert sorted(archive.namelist()) == ["config.json", "custom_antenna.csv"]
        import shutil

        shutil.rmtree(project_dir)
        response = _import(client, zipped.data)
        assert response.get_json()["custom_antenna_restored"] is True


def test_zip_download_of_a_non_custom_config_adds_no_pattern_file(tmp_path, monkeypatch):
    monkeypatch.setattr(satellite_planner, "PROJECTS_DIR", tmp_path)
    payload = _custom_save_payload("PairedGauss")
    payload["rf"]["antenna_model"] = "gaussian"
    satellite_planner._do_save_project(payload, user_id=USER_ID)
    project_dir = satellite_planner.get_project_dir("PairedGauss", user_id=USER_ID)
    (project_dir / "custom_antenna.csv").write_text(CSV_TEXT, encoding="utf-8")  # stray file
    with APP.test_client() as client:
        zipped = client.post("/user_files/PairedGauss/download_zip", json={"filenames": ["config.json"]})
    with zipfile.ZipFile(io.BytesIO(zipped.data)) as archive:
        assert archive.namelist() == ["config.json"]


@pytest.mark.parametrize("bad_ref", [[], {}])
def test_open_and_zip_download_survive_a_hand_edited_non_string_reference(tmp_path, monkeypatch, bad_ref):
    # Review 156-L, other lookups: a bad reference on disk must not give 500.
    project_dir = _saved_project(tmp_path, monkeypatch, "HandEdited", **{**FFD_META, "custom_antenna_ref": bad_ref})
    (project_dir / "custom_antenna.ffd").write_bytes(FFD_NO_HEADER.encode("utf-8"))
    with APP.test_client() as client:
        opened = client.get("/load_project/HandEdited")
        assert opened.status_code == 200, opened.get_json()
        data = opened.get_json()
        assert data["rf"]["custom_antenna"]["enabled"] is False
        assert data.get("custom_antenna_restore_warning")

        zipped = client.post("/user_files/HandEdited/download_zip", json={"filenames": ["config.json"]})
        assert zipped.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zipped.data)) as archive:
            assert archive.namelist() == ["config.json"]


def _cli_config(tmp_path, **rf_extra):
    config = _import_config("Cli", **rf_extra)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def test_cli_parses_the_referenced_pattern_file_and_ignores_an_inline_one(tmp_path):
    (tmp_path / "custom_antenna.ffd").write_text(FFD_NO_HEADER, encoding="utf-8")
    path = _cli_config(
        tmp_path,
        **{**CSV_META, "custom_antenna_ref": "custom_antenna.ffd", "custom_antenna_filename": "c.ffd"},
        custom_antenna=FORGED_BROWSER_RF["custom_antenna"],
    )
    rf = cli_config.load_config(path)["rf"]
    expected = satellite_planner.normalize_custom_antenna(
        store.parse_custom_antenna_pattern_text(
            FFD_NO_HEADER, "custom_antenna.ffd", filename="c.ffd", frequency_hz="12000000000"
        )
    )
    assert rf["custom_antenna"] == expected


@pytest.mark.parametrize(
    "rf_extra, file_text, match",
    [
        (CSV_META, None, "missing"),
        (CSV_META, "not,a,pattern\n", "rejected"),
        ({**CSV_META, "custom_antenna_ref": "../custom_antenna.csv"}, CSV_TEXT, "custom_antenna_ref must be one of"),
        # Review 156-L: the CLI's own message, not a TypeError.
        ({**CSV_META, "custom_antenna_ref": []}, CSV_TEXT, r"^rf\.custom_antenna_ref: .*must be one of"),
        ({**CSV_META, "custom_antenna_ref": {}}, CSV_TEXT, r"^rf\.custom_antenna_ref: .*must be one of"),
    ],
)
def test_cli_rejects_a_pattern_reference_it_cannot_load(tmp_path, rf_extra, file_text, match):
    if file_text is not None:
        (tmp_path / "custom_antenna.csv").write_text(file_text, encoding="utf-8")
    path = _cli_config(tmp_path, **rf_extra)
    with pytest.raises(ValueError, match=match):
        cli_config.load_config(path)


def test_cli_rejects_a_legacy_json_pattern_reference(tmp_path):
    # Issue #149: the older custom_antenna.json format is not read.
    (tmp_path / "custom_antenna.json").write_text(json.dumps(LEGACY_PAYLOAD), encoding="utf-8")
    path = _cli_config(tmp_path, custom_antenna_ref="custom_antenna.json")
    with pytest.raises(ValueError, match="custom_antenna.json is no longer supported"):
        cli_config.load_config(path)


def test_pattern_file_label_is_wired_for_upload_open_and_clear():
    html = Path("templates/form.html").read_text(encoding="utf-8")
    form_js = Path("static/js/form-manager.js").read_text(encoding="utf-8")
    project_js = Path("static/js/project-manager.js").read_text(encoding="utf-8")
    assert 'id="custom_pattern_loaded_name"' in html
    # The browser's own "No file chosen" text is hidden; the app's name text replaces it.
    assert 'class="custom-pattern-file-native"' in html
    assert '<label for="custom_pattern_file" class="custom-pattern-choose-btn">Choose File</label>' in html
    assert ">No file chosen</span>" in html
    assert ".custom-pattern-file-native" in Path("static/css/form.css").read_text(encoding="utf-8")
    assert "el.textContent = filename || 'No file chosen';" in form_js
    assert "setCustomPatternLoadedName(event.target.files?.[0]?.name || null);" in form_js  # file chosen
    assert "setCustomPatternLoadedName(null);" in form_js  # discard/clear
    assert "data.pattern_file.custom_antenna_filename" in form_js  # after upload
    assert "window.setCustomPatternLoadedName(rf.custom_antenna_filename" in project_js  # after Open
    assert "if (customPatternInput) customPatternInput.value = '';" in project_js  # Open drops an unsent choice
    assert "data.custom_antenna_message" in project_js  # import message
    # Review 156-G: save warnings outlive the overlay; progress rows are text.
    assert "result.warnings" in project_js
    assert "row.textContent = m;" in project_js
    assert "'<div class=\"save-progress-msg\">' + m" not in project_js
