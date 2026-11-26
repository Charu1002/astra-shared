"""GEO bulk operations in the real form (astra-shared#49).

Step 1: clicking Run uploads the satellite, beam and Earth-Fixed target lists to
/api/run-lists/store and opens the viewer with only run_list_id, so the URL no
longer grows with the lists (nginx failed runs above ~100 satellites with 414).

These checks stop at the loading page: the engines are not needed to prove the
transport, and the server-side restore is covered by tests/test_run_list_transport.py.
"""

import json
import re
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Page, expect

pytestmark = pytest.mark.e2e


def _open_geo_manual(page: Page, base_url: str):
    page.goto(base_url)
    page.click("button[data-tab='constellation']")
    page.click("label.mode-option:has-text('GEO/IGSO Satellites')")
    expect(page.locator("input[name='geo_source'][value='manual']")).to_be_checked()


def _add_geo_satellites(page: Page, count: int, prefix: str = "GEO"):
    page.evaluate(
        """([count, prefix]) => {
            for (let i = 0; i < count; i++) window.addGeoSatellite(`${prefix}-${i + 1}`, -170 + (i % 340), 0);
        }""",
        [count, prefix],
    )


def _run_and_capture(page: Page):
    """Click Run; return (store request body, popup) once the loading page shows."""
    with page.expect_request("**/api/run-lists/store") as store_info:
        with page.expect_popup(timeout=60000) as popup_info:
            page.click("#runSimBtn")
    popup = popup_info.value
    popup.wait_for_load_state("domcontentloaded")
    return json.loads(store_info.value.post_data), popup


class TestRunListTransport:
    def test_150_geo_satellites_open_with_a_short_url(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 150)
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Point Analysis')")

        body, popup = _run_and_capture(page)

        assert len(body["geo_satellites"]) == 150
        assert body["geo_satellites"][149]["name"] == "GEO-150"
        assert "multibeam_beams" not in body  # single-beam run: beams are not sent
        assert "targets" not in body
        url = popup.url
        query = parse_qs(urlparse(url).query)
        assert urlparse(url).path == "/view_loading", url
        assert "run_list_id" in query
        assert "geo_satellites_json" not in query and "multibeam_json" not in query
        assert len(url) < 2048
        expect(popup.locator("#error")).to_be_hidden()
        popup.close()

    def test_earth_fixed_targets_upload_with_a_walker_constellation(self, page: Page, base_url: str):
        page.goto(base_url)
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Point Analysis')")
        page.click("button[data-tab='rf']")
        page.select_option("#pointing_mode", "earth_fixed")
        page.evaluate(
            """() => window.setEarthFixedTargets(Array.from({length: 60}, (_, i) => ({
                target_id: `target-${i + 1}`, label: `Target ${i + 1}`, target_lat: 12.5, target_lon: 77.5
            })))"""
        )

        body, popup = _run_and_capture(page)

        assert len(body["targets"]) == 60
        assert "geo_satellites" not in body
        query = parse_qs(urlparse(popup.url).query)
        assert "run_list_id" in query and "targets_json" not in query
        assert len(popup.url) < 2048
        popup.close()

    def test_server_rejection_shows_the_reason_and_opens_no_viewer(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 2)
        # The form checks names first, so make the server refuse for another reason.
        page.route(
            "**/api/run-lists/store",
            lambda route: route.fulfill(
                status=400, content_type="application/json",
                body=json.dumps({"success": False, "errors": ["GEO-1: longitude must be between -180 and +180 degrees."]}),
            ),
        )
        messages, opened = _watch_dialogs_and_tabs(page)

        page.click("#runSimBtn")
        page.wait_for_timeout(800)

        assert any("longitude must be between" in message for message in messages), messages
        assert opened == []
        expect(page.locator("#runSimBtn")).to_be_enabled()

    def test_html_error_page_gives_a_plain_message(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 2)
        page.route(
            "**/api/run-lists/store",
            lambda route: route.fulfill(status=502, content_type="text/html", body="<html>Bad Gateway</html>"),
        )
        messages, opened = _watch_dialogs_and_tabs(page)

        page.click("#runSimBtn")
        page.wait_for_timeout(800)

        assert any("could not be sent to the server" in message for message in messages), messages
        assert opened == []


def _watch_dialogs_and_tabs(page: Page):
    messages, opened = [], []
    page.on("dialog", lambda dialog: (messages.append(dialog.message), dialog.dismiss()))
    page.context.on("page", lambda new_page: opened.append(new_page))
    return messages, opened


def _rows(page: Page):
    return page.locator("#geo-satellite-list .geo-satellite-entry")


def _json_list(page: Page):
    return json.loads(page.input_value("#geo_satellites_json"))


class TestListFoundation:
    """Step 2: one batch update, unique names (D5) and the 1,000 cap (D7)."""

    def test_1000_satellites_load_in_one_step(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        elapsed_ms = page.evaluate(
            """() => {
                const list = Array.from({length: 1000}, (_, i) => ({name: `GEO-${i + 1}`, lon: (i % 360) - 180, inc: 0}));
                const start = performance.now();
                window.setGeoSatellites(list);
                return performance.now() - start;
            }"""
        )
        assert elapsed_ms < 1000, elapsed_ms
        expect(_rows(page)).to_have_count(1000)
        assert len(_json_list(page)) == 1000
        expect(page.locator("#add-geo-sat-btn")).to_be_disabled()
        expect(page.locator("#geo-sat-message")).to_contain_text("Maximum of 1,000")

    def test_deleting_at_the_cap_enables_add_again(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        page.evaluate("() => window.setGeoSatellites(Array.from({length: 1000}, (_, i) => ({name: `S${i}`, lon: 0, inc: 0})))")
        _rows(page).first.locator(".geo-sat-remove").click()
        expect(page.locator("#add-geo-sat-btn")).to_be_enabled()
        page.click("#add-geo-sat-btn")
        expect(_rows(page)).to_have_count(1000)
        assert page.evaluate("() => window.addGeoSatellite('extra', 0, 0)") is False
        expect(_rows(page)).to_have_count(1000)

    def test_over_the_cap_loads_but_blocks_run(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        page.evaluate("() => window.setGeoSatellites(Array.from({length: 1200}, (_, i) => ({name: `S${i}`, lon: 0, inc: 0})))")
        expect(_rows(page)).to_have_count(1200)
        messages, opened = _watch_dialogs_and_tabs(page)
        page.click("#runSimBtn")
        page.wait_for_timeout(500)
        assert any("Remove 200 before running" in message for message in messages), messages
        assert opened == []

    def test_names_show_as_text(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        name = 'A "quoted" <b>&amp; name'
        page.evaluate("name => window.setGeoSatellites([{name, lon: 10, inc: 0}])", name)
        expect(_rows(page)).to_have_count(1)
        assert page.input_value("#geo-satellite-list .geo-sat-name") == name
        assert _json_list(page) == [{"name": name, "lon": 10, "inc": 0}]
        expect(page.locator("#geo-satellite-list b")).to_have_count(0)

    def test_window_list_follows_removals(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 3)
        _rows(page).nth(1).locator(".geo-sat-remove").click()
        assert page.evaluate("() => window.geoSatellites.map(s => s.name)") == ["GEO-1", "GEO-3"]
        assert [sat["name"] for sat in _json_list(page)] == ["GEO-1", "GEO-3"]

    def test_add_after_delete_does_not_repeat_a_name(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        for _ in range(3):
            page.click("#add-geo-sat-btn")
        _rows(page).nth(1).locator(".geo-sat-remove").click()
        page.click("#add-geo-sat-btn")
        assert [sat["name"] for sat in _json_list(page)] == ["GEO-1", "GEO-3", "GEO-4"]

    @pytest.mark.parametrize("typed, message", [("geo-1 ", "already used by satellite #1"), ("  ", "A satellite name is required.")])
    def test_rename_to_a_used_or_blank_name_is_undone(self, page: Page, base_url: str, typed, message):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 2)
        second = _rows(page).nth(1).locator(".geo-sat-name")
        second.fill(typed)
        second.press("Tab")
        expect(second).to_have_value("GEO-2")
        expect(page.locator("#geo-sat-message")).to_contain_text(message)
        assert [sat["name"] for sat in _json_list(page)] == ["GEO-1", "GEO-2"]

    def test_duplicate_names_from_an_older_project_block_run(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        page.evaluate(
            """() => window.setGeoSatellites([
                {name: 'GEO-3', lon: 10, inc: 0}, {name: 'GEO-3', lon: 20, inc: 0}, {name: 'GEO-4', lon: 30, inc: 0}
            ])"""
        )
        expect(_rows(page)).to_have_count(3)
        messages, opened = _watch_dialogs_and_tabs(page)
        requests = []
        page.on("request", lambda request: requests.append(request.url) if "run-lists" in request.url else None)
        page.click("#runSimBtn")
        page.wait_for_timeout(500)
        assert any("used more than once: GEO-3" in message for message in messages), messages
        assert opened == [] and requests == []

    def test_project_load_uses_one_batch_and_keeps_every_satellite(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        result = page.evaluate(
            """() => {
                const satellites = Array.from({length: 1000}, (_, i) => ({name: `GEO-${i + 1}`, lon: (i % 360) - 180, inc: 1}));
                satellites.push({name: 'geo-1', lon: 5, inc: 0});
                const start = performance.now();
                populateForm({constellation: {mode: 'geo', geo: {source: 'manual', satellites}}});
                return {ms: performance.now() - start, count: window.geoSatellites.length};
            }"""
        )
        assert result["count"] == 1001
        assert result["ms"] < 3000, result
        expect(_rows(page)).to_have_count(1001)
        assert _json_list(page)[1000] == {"name": "geo-1", "lon": 5, "inc": 0}


# ---------------------------------------------------------------- Step 4: CSV import
# Node is not installed on every development machine, so the parser runs in
# the browser here (window.parseCsvTable), against the same file the form loads.

GEO_COLUMNS_JS = """[
    { key: 'name', type: 'text', unique: 'casefold' },
    { key: 'lon', type: 'number', required: true, min: -180, max: 180 },
    { key: 'inc', type: 'number', required: true, min: 0, max: 90 },
]"""


def _parse(page: Page, text: str, max_rows: int = 1000):
    return page.evaluate(
        f"([text, maxRows]) => window.parseCsvTable(text, {GEO_COLUMNS_JS}, {{maxRows, itemLabel: 'satellites'}})",
        [text, max_rows],
    )


def _messages(result):
    return [f"Row {e['row']}: {e['message']}" if e["row"] else e["message"] for e in result["errors"]]


class TestCsvParser:
    @pytest.fixture(autouse=True)
    def _form(self, page: Page, base_url: str):
        page.goto(base_url)

    def test_bom_crlf_quotes_any_column_order(self, page: Page):
        text = '﻿Inc , LON,Name\r\n0,74,"GEO, ""A"""\r\n\r\n29,55.5,IGSO-1\r\n'
        result = _parse(page, text)
        assert result["errors"] == []
        assert result["rows"] == [
            {"row": 2, "values": {"inc": 0, "lon": 74, "name": 'GEO, "A"'}},
            {"row": 4, "values": {"inc": 29, "lon": 55.5, "name": "IGSO-1"}},
        ]

    @pytest.mark.parametrize(
        "text, expected",
        [
            ("name,lon\nA,1\n", 'Row 1: column "inc" is missing.'),
            ("name,lon,inc,alt\nA,1,0,5\n", 'Row 1: unknown column "alt". Expected: name, lon, inc.'),
            ("name,lon,inc,LON\nA,1,0,1\n", 'Row 1: column "lon" appears twice.'),
            ("name,lon,inc\n", "the file has no satellites."),
            ("name,lon,inc\nA,1\n", "Row 2: this row has 2 values; the header has 3."),
            ("name,lon,inc\nA,,0\n", "Row 2: lon is required."),
            ("name,lon,inc\nA,12abc,0\n", "Row 2: lon must be a number (value: 12abc)."),
            ("name,lon,inc\nA,Infinity,0\n", "Row 2: lon must be a number (value: Infinity)."),
            ("name,lon,inc\nA,200,0\n", "Row 2: lon must be between -180 and 180 (value: 200)."),
            ("name,lon,inc\nA,10,91\n", "Row 2: inc must be between 0 and 90 (value: 91)."),
            ('name,lon,inc\n"A,10,0\n', "Row 2: a quoted value is not closed."),
            ("name,lon,inc\nGEO-7,1,0\nx,2,0\ngeo-7 ,3,0\n", "Row 4: name geo-7 is already used in row 2."),
        ],
    )
    def test_rejected_cases(self, page: Page, text, expected):
        result = _parse(page, text)
        assert result["rows"] == []
        assert expected in _messages(result), _messages(result)

    def test_more_rows_than_the_cap_is_one_message(self, page: Page):
        text = "name,lon,inc\n" + "".join(f"S{i},{i % 180},0\n" for i in range(1001)) + "bad,999,0\n"
        result = _parse(page, text)
        assert _messages(result) == ["the file has 1,002 satellites. The maximum is 1,000."]

    def test_error_list_is_cut_at_50(self, page: Page):
        text = "name,lon,inc\n" + "".join(f"S{i},999,0\n" for i in range(200))
        lines = page.evaluate(
            f"text => window.formatCsvErrors(window.parseCsvTable(text, {GEO_COLUMNS_JS}, {{maxRows: 1000}}).errors)", text
        )
        assert len(lines) == 51
        assert lines[0] == "Row 2: lon must be between -180 and 180 (value: 999)."
        assert lines[-1] == "and 150 more."


def _choose_csv(page: Page, text: str, name: str = "sats.csv", mime: str = "text/csv", selector: str = "#geo-import-file"):
    page.set_input_files(selector, files=[{"name": name, "mimeType": mime, "buffer": text.encode("utf-8")}])


def _wait_for_import(page: Page, prefix: str = "geo"):
    page.wait_for_function(
        f"() => !document.getElementById('{prefix}-import-errors').hidden || !document.getElementById('{prefix}-import-status').hidden"
        " || document.getElementById('confirmOverlay')?.classList.contains('show')"
    )


class TestGeoCsvImport:
    def test_import_1000_into_an_empty_list(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        text = "name,lon,inc\n" + "".join(f"SAT-{i + 1},{(i % 360) - 180},{i % 90}\n" for i in range(1000))
        _choose_csv(page, text)
        _wait_for_import(page)
        expect(page.locator("#geo-import-status")).to_have_text("Imported 1,000 satellites from sats.csv.")
        sats = _json_list(page)
        assert len(sats) == 1000
        assert sats[999] == {"name": "SAT-1000", "lon": 99, "inc": 9}
        expect(_rows(page)).to_have_count(1000)

    def test_empty_names_get_free_geo_names(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _choose_csv(page, "name,lon,inc\n,10,0\nGEO-1,20,0\n,30,5\n")
        _wait_for_import(page)
        assert [s["name"] for s in _json_list(page)] == ["GEO-2", "GEO-1", "GEO-3"]

    def test_bad_file_leaves_the_list_unchanged(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 2)
        _choose_csv(page, "name,lon,inc\nA,200,0\nB,10,abc\n")
        _wait_for_import(page)
        errors = page.locator("#geo-import-errors > div")
        expect(errors).to_have_count(3)
        expect(errors.nth(0)).to_have_text("Could not import sats.csv. The list was not changed.")
        expect(errors.nth(1)).to_have_text("Row 2: lon must be between -180 and 180 (value: 200).")
        expect(errors.nth(2)).to_have_text("Row 3: inc must be a number (value: abc).")
        assert [s["name"] for s in _json_list(page)] == ["GEO-1", "GEO-2"]

    @pytest.mark.parametrize(
        "name, text, expected",
        [
            ("sats.txt", "name,lon,inc\nA,1,0\n", "sats.txt is not a .csv file."),
            ("sats.csv", "", "sats.csv is empty."),
            ("big.csv", None, "big.csv is larger than 2 MB."),
        ],
        ids=["not-csv", "empty", "over-2-mb"],
    )
    def test_wrong_type_size_or_empty_file(self, page: Page, base_url: str, name, text, expected):
        if text is None:
            text = "name,lon,inc\n" + "x" * (2 * 1024 * 1024)
        _open_geo_manual(page, base_url)
        _choose_csv(page, text, name=name)
        _wait_for_import(page)
        expect(page.locator("#geo-import-errors")).to_contain_text(expected)
        assert _json_list(page) == []

    def test_replace_asks_first_and_cancel_keeps_the_list(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 3)
        _choose_csv(page, "name,lon,inc\nNEW-1,1,0\n")
        expect(page.locator("#confirmOverlay")).to_have_class(re.compile(r"\bshow\b"))
        expect(page.locator("#confirmMessage")).to_have_text("Replace 3 satellites with 1 from sats.csv?")
        page.click("#confirmCancel")
        assert [s["name"] for s in _json_list(page)] == ["GEO-1", "GEO-2", "GEO-3"]

        _choose_csv(page, "name,lon,inc\nNEW-1,1,0\n")
        page.click("#confirmOk")
        expect(page.locator("#geo-import-status")).to_have_text("Imported 1 satellites from sats.csv.")
        assert _json_list(page) == [{"name": "NEW-1", "lon": 1, "inc": 0}]

    def test_same_file_can_be_picked_again_after_a_fix(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _choose_csv(page, "name,lon,inc\nA,200,0\n")
        _wait_for_import(page)
        expect(page.locator("#geo-import-errors")).to_be_visible()
        _choose_csv(page, "name,lon,inc\nA,20,0\n")
        expect(page.locator("#geo-import-status")).to_have_text("Imported 1 satellites from sats.csv.")
        expect(page.locator("#geo-import-errors")).to_be_hidden()

    def test_imported_names_show_as_text(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _choose_csv(page, 'name,lon,inc\n"Q ""x"" <b>",10,0\n')
        _wait_for_import(page)
        assert page.input_value("#geo-satellite-list .geo-sat-name") == 'Q "x" <b>'
        expect(page.locator("#geo-satellite-list b")).to_have_count(0)

    def test_imported_list_runs_with_a_short_url(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _choose_csv(page, "name,lon,inc\n" + "".join(f"S{i},{i % 180},0\n" for i in range(300)))
        _wait_for_import(page)
        page.click("button[data-tab='analysis']")
        page.click("label.mode-option:has-text('Point Analysis')")
        body, popup = _run_and_capture(page)
        assert len(body["geo_satellites"]) == 300
        assert len(popup.url) < 2048
        popup.close()


# ---------------------------------------------------------------- Step 5: bulk delete


def _tick(page: Page, *indexes: int):
    for index in indexes:
        _rows(page).nth(index).locator("[data-bulk-select]").check()


class TestGeoBulkDelete:
    def test_toolbar_hidden_until_there_are_satellites(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        expect(page.locator("#geo-bulk-toolbar")).to_be_hidden()
        _add_geo_satellites(page, 1)
        expect(page.locator("#geo-bulk-toolbar")).to_be_visible()
        expect(page.locator("#geo-delete-selected")).to_be_disabled()

    def test_delete_rows_2_and_4_of_5(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 5)
        _tick(page, 1, 3)
        expect(page.locator("#geo-delete-selected")).to_have_text("Delete selected (2)")
        expect(page.locator("#geo-select-all")).to_have_js_property("indeterminate", True)
        page.click("#geo-delete-selected")
        expect(page.locator("#confirmMessage")).to_have_text("Delete 2 selected satellites?")
        page.click("#confirmOk")
        expect(_rows(page)).to_have_count(3)
        assert [s["name"] for s in _json_list(page)] == ["GEO-1", "GEO-3", "GEO-5"]
        assert page.evaluate("() => window.geoSatellites.map(s => s.name)") == ["GEO-1", "GEO-3", "GEO-5"]
        expect(page.locator("#geo-delete-selected")).to_have_text("Delete selected (0)")

    def test_one_row_deletes_without_asking(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 2)
        _tick(page, 0)
        page.click("#geo-delete-selected")
        assert [s["name"] for s in _json_list(page)] == ["GEO-2"]

    def test_select_all_then_delete_empties_and_hides_toolbar(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 4)
        page.check("#geo-select-all")
        expect(page.locator("#geo-delete-selected")).to_have_text("Delete selected (4)")
        page.click("#geo-delete-selected")
        page.click("#confirmOk")
        assert _json_list(page) == []
        expect(page.locator("#geo-bulk-toolbar")).to_be_hidden()

    def test_cancel_keeps_list_and_selection(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 3)
        _tick(page, 0, 2)
        page.click("#geo-delete-selected")
        page.click("#confirmCancel")
        expect(_rows(page)).to_have_count(3)
        expect(page.locator("#geo-delete-selected")).to_have_text("Delete selected (2)")
        expect(_rows(page).nth(0).locator("[data-bulk-select]")).to_be_checked()

    def test_selection_survives_an_edit(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 3)
        _tick(page, 1)
        lon = _rows(page).nth(1).locator(".geo-sat-lon")
        lon.fill("42.5")
        lon.press("Tab")
        expect(_rows(page).nth(1).locator("[data-bulk-select]")).to_be_checked()
        assert _json_list(page)[1]["lon"] == 42.5
        expect(page.locator("#geo-delete-selected")).to_have_text("Delete selected (1)")

    def test_edits_in_other_rows_are_kept_after_a_delete(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 3)
        name = _rows(page).nth(2).locator(".geo-sat-name")
        name.fill("KEEP-ME")
        _tick(page, 0)
        page.click("#geo-delete-selected")
        assert [s["name"] for s in _json_list(page)] == ["GEO-2", "KEEP-ME"]

    def test_clear_all_always_asks(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 1)
        page.click("#geo-clear-all")
        expect(page.locator("#confirmMessage")).to_have_text("Delete all 1 satellites?")
        page.click("#confirmOk")
        assert _json_list(page) == []

    def test_select_all_and_delete_1000_is_fast(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        page.evaluate("() => window.setGeoSatellites(Array.from({length: 1000}, (_, i) => ({name: `S${i}`, lon: 0, inc: 0})))")
        page.check("#geo-select-all")
        expect(page.locator("#geo-delete-selected")).to_have_text("Delete selected (1,000)")
        page.click("#geo-delete-selected")
        start = page.evaluate("() => performance.now()")
        page.click("#confirmOk")
        page.wait_for_function("() => window.geoSatellites.length === 0")
        elapsed = page.evaluate("() => performance.now()") - start
        assert elapsed < 1000, elapsed
        expect(page.locator("#add-geo-sat-btn")).to_be_enabled()

    def test_import_clears_the_selection(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 2)
        _tick(page, 0)
        _choose_csv(page, "name,lon,inc\nA,1,0\nB,2,0\n")
        page.click("#confirmOk")
        expect(page.locator("#geo-import-status")).to_be_visible()
        expect(page.locator("#geo-delete-selected")).to_have_text("Delete selected (0)")


# ---------------------------------------------------------------- Step 6: beams (#133)


def _open_multibeam(page: Page, base_url: str, reuse_factor: str = "3"):
    _open_geo_manual(page, base_url)
    page.check("#multibeam_enabled")
    page.select_option("#freq_reuse_factor", reuse_factor)


def _beams(page: Page):
    return json.loads(page.input_value("#multibeam_json"))


def _beam_rows(page: Page):
    return page.locator("#multibeam-list .multibeam-entry")


BEAMS_T1 = "label,target_lat,target_lon,freq_group\nBeam-1,12.9716,77.5946,1\nBeam-2,13.0827,80.2707,2\nBeam-3,17.3850,78.4867,3\n"
BEAMS_T1_JSON = [
    {"label": "Beam-1", "target_lat": 12.9716, "target_lon": 77.5946, "freq_group": 1},
    {"label": "Beam-2", "target_lat": 13.0827, "target_lon": 80.2707, "freq_group": 2},
    {"label": "Beam-3", "target_lat": 17.385, "target_lon": 78.4867, "freq_group": 3},
]


class TestBeamCsvImport:
    def test_t1_example_file(self, page: Page, base_url: str):
        _open_multibeam(page, base_url)
        _choose_csv(page, BEAMS_T1, name="beams.csv", selector="#beam-import-file")
        _wait_for_import(page, "beam")
        expect(page.locator("#beam-import-status")).to_have_text("Imported 3 beams from beams.csv.")
        assert _beams(page) == BEAMS_T1_JSON
        expect(_beam_rows(page)).to_have_count(3)

    def test_t2_any_column_order(self, page: Page, base_url: str):
        _open_multibeam(page, base_url)
        text = "target_lon,label,freq_group,target_lat\n77.5946,Beam-1,1,12.9716\n80.2707,Beam-2,2,13.0827\n78.4867,Beam-3,3,17.3850\n"
        _choose_csv(page, text, name="beams.csv", selector="#beam-import-file")
        _wait_for_import(page, "beam")
        assert _beams(page) == BEAMS_T1_JSON

    def test_t3_no_freq_group_column_gets_round_robin(self, page: Page, base_url: str):
        _open_multibeam(page, base_url)
        text = "label,target_lat,target_lon\nA,1,1\nB,2,2\nC,3,3\nD,4,4\n"
        _choose_csv(page, text, name="beams.csv", selector="#beam-import-file")
        _wait_for_import(page, "beam")
        assert [b["freq_group"] for b in _beams(page)] == [1, 2, 3, 1]

    def test_empty_label_and_group_cells(self, page: Page, base_url: str):
        _open_multibeam(page, base_url)
        text = "label,target_lat,target_lon,freq_group\n,1,1,\nX,2,2,3\n"
        _choose_csv(page, text, name="beams.csv", selector="#beam-import-file")
        _wait_for_import(page, "beam")
        assert [(b["label"], b["freq_group"]) for b in _beams(page)] == [("Beam-1", 1), ("X", 3)]

    @pytest.mark.parametrize(
        "text, expected",
        [
            ("label,target_lat,target_lon\nA,1,1\nB,95,1\n", "Row 3: target_lat must be between -90 and 90 (value: 95)."),
            ("label,target_lat,target_lon,freq_group\nA,1,1,4\n", "Row 2: freq_group must be between 1 and 3 (value: 4)."),
            ("label,target_lat,target_lon,freq_group\nA,1,1,1.5\n", "Row 2: freq_group must be a whole number (value: 1.5)."),
            ("label,target_lat,target_lon,weight\nA,1,1,2\n", 'Row 1: unknown column "weight".'),
        ],
        ids=["t4-lat-95", "t5-group-4", "group-not-integer", "unknown-column"],
    )
    def test_rejected_files_leave_beams_unchanged(self, page: Page, base_url: str, text, expected):
        _open_multibeam(page, base_url)
        page.click("#add-beam-btn")
        _choose_csv(page, text, name="beams.csv", selector="#beam-import-file")
        _wait_for_import(page, "beam")
        expect(page.locator("#beam-import-errors")).to_contain_text(expected)
        assert [b["label"] for b in _beams(page)] == ["Beam-1"]

    def test_t6_more_than_100_beams(self, page: Page, base_url: str):
        _open_multibeam(page, base_url)
        text = "label,target_lat,target_lon\n" + "".join(f"B{i},1,1\n" for i in range(101))
        _choose_csv(page, text, name="beams.csv", selector="#beam-import-file")
        _wait_for_import(page, "beam")
        expect(page.locator("#beam-import-errors")).to_contain_text("The file has 101 beams. The maximum is 100.")
        assert _beams(page) == []

    def test_100_beams_disable_add(self, page: Page, base_url: str):
        _open_multibeam(page, base_url)
        text = "label,target_lat,target_lon\n" + "".join(f"B{i},1,1\n" for i in range(100))
        _choose_csv(page, text, name="beams.csv", selector="#beam-import-file")
        _wait_for_import(page, "beam")
        assert len(_beams(page)) == 100
        expect(page.locator("#add-beam-btn")).to_be_disabled()

    def test_replace_asks_first(self, page: Page, base_url: str):
        _open_multibeam(page, base_url)
        page.click("#add-beam-btn")
        _choose_csv(page, BEAMS_T1, name="beams.csv", selector="#beam-import-file")
        expect(page.locator("#confirmMessage")).to_have_text("Replace 1 beams with 3 from beams.csv?")
        page.click("#confirmCancel")
        assert len(_beams(page)) == 1

    def test_label_shows_as_text(self, page: Page, base_url: str):
        _open_multibeam(page, base_url)
        _choose_csv(page, 'label,target_lat,target_lon\n"x"" <i>y",1,1\n', name="beams.csv", selector="#beam-import-file")
        _wait_for_import(page, "beam")
        assert page.input_value("#multibeam-list .geo-sat-name") == 'x" <i>y'
        expect(page.locator("#multibeam-list i")).to_have_count(0)

    def test_editing_a_row_still_updates_the_json(self, page: Page, base_url: str):
        _open_multibeam(page, base_url)
        page.click("#add-beam-btn")
        row = _beam_rows(page).nth(0)
        row.locator("[data-beam-field='target_lat']").fill("45.5")
        row.locator("[data-beam-field='target_lat']").press("Tab")
        row.locator("[data-beam-field='freq_group']").select_option("2")
        row.locator("[data-beam-field='label']").fill("Renamed")
        row.locator("[data-beam-field='label']").press("Tab")
        assert _beams(page) == [{"label": "Renamed", "target_lat": 45.5, "target_lon": 0, "freq_group": 2}]

    def test_t7_project_load_keeps_every_beam(self, page: Page, base_url: str):
        _open_multibeam(page, base_url)
        page.evaluate(
            """beams => populateForm({constellation: {mode: 'geo', geo: {source: 'manual', satellites: [{name: 'G', lon: 1, inc: 0}],
                multibeam_enabled: true, freq_reuse_factor: 3, beams}}})""",
            BEAMS_T1_JSON,
        )
        assert _beams(page) == BEAMS_T1_JSON


class TestBeamBulkDelete:
    def test_delete_selected_beams(self, page: Page, base_url: str):
        _open_multibeam(page, base_url)
        for _ in range(4):
            page.click("#add-beam-btn")
        expect(page.locator("#beam-bulk-toolbar")).to_be_visible()
        _beam_rows(page).nth(0).locator("[data-bulk-select]").check()
        _beam_rows(page).nth(2).locator("[data-bulk-select]").check()
        page.click("#beam-delete-selected")
        expect(page.locator("#confirmMessage")).to_have_text("Delete 2 selected beams?")
        page.click("#confirmOk")
        assert [b["label"] for b in _beams(page)] == ["Beam-2", "Beam-4"]

    def test_clear_all_beams(self, page: Page, base_url: str):
        _open_multibeam(page, base_url)
        page.click("#add-beam-btn")
        page.click("#beam-clear-all")
        page.click("#confirmOk")
        assert _beams(page) == []
        expect(page.locator("#beam-bulk-toolbar")).to_be_hidden()


# ---------------------------------------------------------------- Step 8: Earth-Fixed targets (#157)


def _open_earth_fixed(page: Page, base_url: str):
    page.goto(base_url)
    page.click("button[data-tab='analysis']")
    page.click("label.mode-option:has-text('Point Analysis')")
    page.click("button[data-tab='rf']")
    page.select_option("#pointing_mode", "earth_fixed")
    expect(page.locator("#earth-fixed-targets-field")).to_be_visible()


def _targets(page: Page):
    return json.loads(page.input_value("#targets_json") or "[]")


def _target_rows(page: Page):
    return page.locator("#earth-fixed-targets-body tr[data-target-id]")


def _import_targets(page: Page, text: str, name: str = "targets.csv"):
    _choose_csv(page, text, name=name, selector="#target-import-file")
    _wait_for_import(page, "target")


TARGETS_EXAMPLE = "target_id,label,target_lat,target_lon\ntarget-1,Bengaluru,12.9716,77.5946\ntarget-2,Delhi,28.6139,77.2090\n"


class TestTargetCsvImport:
    def test_example_file(self, page: Page, base_url: str):
        _open_earth_fixed(page, base_url)
        _import_targets(page, TARGETS_EXAMPLE)
        expect(page.locator("#target-import-status")).to_have_text("Imported 2 targets from targets.csv.")
        assert [(t["target_id"], t["label"], t["target_lat"], t["target_lon"]) for t in _targets(page)] == [
            ("target-1", "Bengaluru", 12.9716, 77.5946),
            ("target-2", "Delhi", 28.6139, 77.209),
        ]

    def test_500_targets_with_only_coordinates(self, page: Page, base_url: str):
        _open_earth_fixed(page, base_url)
        text = "target_lat,target_lon\n" + "".join(f"{(i % 180) - 89},{(i % 360) - 179}\n" for i in range(500))
        _import_targets(page, text)
        targets = _targets(page)
        assert len(targets) == 500
        assert len({t["target_id"] for t in targets}) == 500
        assert targets[0]["label"] == targets[0]["target_id"]
        expect(_target_rows(page)).to_have_count(500)

    def test_generated_ids_skip_file_and_deleted_ids(self, page: Page, base_url: str):
        _open_earth_fixed(page, base_url)
        for _ in range(3):
            page.click("#add-earth-fixed-target")
        _target_rows(page).nth(2).locator("[data-remove-target]").click()  # retires target-3
        _import_targets(page, "target_id,target_lat,target_lon\n,1,1\ntarget-4,2,2\n,3,3\n")
        page.click("#confirmOk")
        ids = [t["target_id"] for t in _targets(page)]
        assert ids[1] == "target-4"
        assert len(set(ids)) == 3
        assert "target-3" not in ids

    @pytest.mark.parametrize(
        "text, expected",
        [
            ("target_lat,target_lon\n95,1\n", "Row 2: target_lat must be between -90 and 90 (value: 95)."),
            ("target_lat,target_lon\n1,181\n", "Row 2: target_lon must be between -180 and 180 (value: 181)."),
            ("target_id,target_lat,target_lon\nA,1,1\nA,2,2\n", "Row 3: target_id A is already used in row 2."),
            ("target_lat\n1\n", 'Row 1: column "target_lon" is missing.'),
            ("target_lat,target_lon,target_alt_km\n1,1,0\n", 'Row 1: unknown column "target_alt_km".'),
        ],
        ids=["lat-95", "lon-181", "duplicate-id", "missing-column", "altitude-column"],
    )
    def test_rejected_files_leave_targets_unchanged(self, page: Page, base_url: str, text, expected):
        _open_earth_fixed(page, base_url)
        page.click("#add-earth-fixed-target")
        before = _targets(page)
        _import_targets(page, text)
        expect(page.locator("#target-import-errors")).to_contain_text(expected)
        assert _targets(page) == before

    def test_ids_compare_exactly_and_labels_may_repeat(self, page: Page, base_url: str):
        _open_earth_fixed(page, base_url)
        _import_targets(page, "target_id,label,target_lat,target_lon\nA,Same,1,1\na,Same,2,2\n")
        assert [(t["target_id"], t["label"]) for t in _targets(page)] == [("A", "Same"), ("a", "Same")]

    def test_more_than_1000_targets(self, page: Page, base_url: str):
        _open_earth_fixed(page, base_url)
        _import_targets(page, "target_lat,target_lon\n" + "1,1\n" * 1001)
        expect(page.locator("#target-import-errors")).to_contain_text("The file has 1,001 targets. The maximum is 1,000.")
        assert _targets(page) == []

    def test_1000_targets_disable_add(self, page: Page, base_url: str):
        _open_earth_fixed(page, base_url)
        _import_targets(page, "target_lat,target_lon\n" + "1,1\n" * 1000)
        assert len(_targets(page)) == 1000
        expect(page.locator("#add-earth-fixed-target")).to_be_disabled()
        expect(page.locator("#target-message")).to_have_text("Maximum of 1,000 targets reached.")
        assert page.evaluate("() => addEarthFixedTarget()") is False

    def test_over_the_cap_from_a_project_blocks_run(self, page: Page, base_url: str):
        _open_earth_fixed(page, base_url)
        page.evaluate(
            "() => window.setEarthFixedTargets(Array.from({length: 1200}, (_, i) => ({target_lat: 1, target_lon: 1})))"
        )
        expect(_target_rows(page)).to_have_count(1200)
        messages, opened = _watch_dialogs_and_tabs(page)
        page.click("#runSimBtn")
        page.wait_for_timeout(500)
        assert any("Remove 200 before running" in message for message in messages), messages
        assert opened == []

    def test_label_shows_as_text(self, page: Page, base_url: str):
        _open_earth_fixed(page, base_url)
        _import_targets(page, 'label,target_lat,target_lon\n"a ""b"" <u>c",1,1\n')
        assert page.input_value("#earth-fixed-targets-body [data-target-field='label']") == 'a "b" <u>c'
        expect(page.locator("#earth-fixed-targets-body u")).to_have_count(0)

    def test_imported_targets_run_with_a_short_url(self, page: Page, base_url: str):
        _open_earth_fixed(page, base_url)
        _import_targets(page, "target_lat,target_lon\n" + "".join(f"{i % 80},{i % 170}\n" for i in range(500)))
        body, popup = _run_and_capture(page)
        assert len(body["targets"]) == 500
        query = parse_qs(urlparse(popup.url).query)
        assert "run_list_id" in query and "targets_json" not in query
        assert len(popup.url) < 2048
        popup.close()


class TestTargetBulkDelete:
    def test_delete_selected_targets_retires_their_ids(self, page: Page, base_url: str):
        _open_earth_fixed(page, base_url)
        for _ in range(4):
            page.click("#add-earth-fixed-target")
        expect(page.locator("#target-bulk-toolbar")).to_be_visible()
        _target_rows(page).nth(1).locator("[data-bulk-select]").check()
        _target_rows(page).nth(3).locator("[data-bulk-select]").check()
        page.click("#target-delete-selected")
        expect(page.locator("#confirmMessage")).to_have_text("Delete 2 selected targets?")
        page.click("#confirmOk")
        assert [t["target_id"] for t in _targets(page)] == ["target-1", "target-3"]
        page.click("#add-earth-fixed-target")
        assert _targets(page)[-1]["target_id"] == "target-5"

    def test_selection_survives_a_label_edit(self, page: Page, base_url: str):
        _open_earth_fixed(page, base_url)
        for _ in range(2):
            page.click("#add-earth-fixed-target")
        _target_rows(page).nth(0).locator("[data-bulk-select]").check()
        label = _target_rows(page).nth(1).locator("[data-target-field='label']")
        label.fill("Edited")
        expect(_target_rows(page).nth(0).locator("[data-bulk-select]")).to_be_checked()
        assert _targets(page)[1]["label"] == "Edited"
        expect(page.locator("#target-delete-selected")).to_have_text("Delete selected (1)")

    def test_clear_all_targets(self, page: Page, base_url: str):
        _open_earth_fixed(page, base_url)
        page.click("#add-earth-fixed-target")
        page.click("#target-clear-all")
        page.click("#confirmOk")
        assert _targets(page) == []
        expect(page.locator("#target-bulk-toolbar")).to_be_hidden()


# ---------------------------------------------------------------- Review round 2

DUPLICATE_GEO_LIST_JS = """() => window.setGeoSatellites([
    {name: 'GEO-3', lon: 10, inc: 0}, {name: 'GEO-3', lon: 20, inc: 0}, {name: 'GEO-4', lon: 30, inc: 0}
])"""


def _stub_save(page: Page):
    """Capture /save_project bodies and answer without writing a project."""
    saves = []

    def handle(route):
        saves.append(route.request.post_data_json)
        route.fulfill(status=200, json={"success": False, "error": "stubbed by test"})

    page.route("**/save_project", handle)
    return saves


class TestReviewRound2:
    @pytest.mark.parametrize("mode", ["Generate Synthetic", "TLE-Based Satellites", "Single Fixed Satellite"])
    def test_r2_1_hidden_geo_list_with_repeated_names_does_not_block_save(self, page: Page, base_url: str, mode):
        _open_geo_manual(page, base_url)
        page.evaluate(DUPLICATE_GEO_LIST_JS)
        page.click(f"label.mode-option:has-text('{mode}')")
        saves = _stub_save(page)
        messages, _ = _watch_dialogs_and_tabs(page)
        page.evaluate("() => saveProject('r2-1-check', false, {configOnly: true})")
        page.wait_for_function("() => !isSaving")
        assert messages == []
        assert len(saves) == 1
        assert [s["name"] for s in saves[0]["constellation"]["geo"]["satellites"]] == ["GEO-3", "GEO-3", "GEO-4"]

    def test_r2_1_hidden_geo_list_over_the_cap_does_not_block_save(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        page.evaluate("() => window.setGeoSatellites(Array.from({length: 1001}, (_, i) => ({name: `S${i}`, lon: 0, inc: 0})))")
        page.click("label.mode-option:has-text('Generate Synthetic')")
        saves = _stub_save(page)
        messages, _ = _watch_dialogs_and_tabs(page)
        page.evaluate("() => saveProject('r2-1-cap', false, {configOnly: true})")
        page.wait_for_function("() => !isSaving")
        assert messages == [] and len(saves) == 1

    def test_r2_1_same_list_in_geo_manual_saves_but_blocks_run(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        page.evaluate(DUPLICATE_GEO_LIST_JS)
        saves = _stub_save(page)
        messages, opened = _watch_dialogs_and_tabs(page)
        page.evaluate("() => saveProject('r2-1-geo', false, {configOnly: true})")
        page.wait_for_function("() => !isSaving")
        assert messages == [] and len(saves) == 1
        page.click("#runSimBtn")
        page.wait_for_timeout(500)
        assert any("used more than once: GEO-3" in message for message in messages), messages
        assert opened == []

    def test_r2_3_accepted_name_is_shown_and_sent_trimmed(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 2)
        second = _rows(page).nth(1).locator(".geo-sat-name")
        second.fill("  Alpha  ")
        second.press("Tab")
        expect(second).to_have_value("Alpha")
        page.evaluate("() => syncGeoSatellitesFromDom()")
        assert [s["name"] for s in _json_list(page)] == ["GEO-1", "Alpha"]

    def test_r2_3_sync_trims_a_value_typed_without_change_event(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _add_geo_satellites(page, 1)
        page.evaluate("() => { document.querySelector('#geo-satellite-list .geo-sat-name').value = ' Beta '; syncGeoSatellitesFromDom(); }")
        assert _json_list(page)[0]["name"] == "Beta"

    def test_r2_4_new_project_clears_the_targets_and_selection(self, page: Page, base_url: str):
        # Since ui #180, New Project clears the targets too, so no selection is left behind.
        _open_earth_fixed(page, base_url)
        for _ in range(2):
            page.click("#add-earth-fixed-target")
        _target_rows(page).nth(0).locator("[data-bulk-select]").check()
        expect(page.locator("#target-delete-selected")).to_have_text("Delete selected (1)")
        page.evaluate("() => newProject(true)")
        page.click("button[data-tab='rf']")
        page.select_option("#pointing_mode", "earth_fixed")
        expect(_target_rows(page)).to_have_count(0)
        assert _targets(page) == []
        expect(page.locator("#target-delete-selected")).to_have_text("Delete selected (0)")
        expect(page.locator("#target-delete-selected")).to_be_disabled()
        # A new target starts a fresh ledger and is not selected.
        page.click("#add-earth-fixed-target")
        assert [t["target_id"] for t in _targets(page)] == ["target-1"]
        expect(_target_rows(page).nth(0).locator("[data-bulk-select]")).not_to_be_checked()

    def test_r2_5_geo_import_status_clears_on_clear_all_load_and_new_project(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        status = page.locator("#geo-import-status")
        for step in ("clear_all", "load", "new_project"):
            if _rows(page).count():
                page.evaluate("() => window.setGeoSatellites([])")
            _choose_csv(page, "name,lon,inc\nA,10,0\nB,20,0\n")
            _wait_for_import(page)
            expect(status).to_have_text("Imported 2 satellites from sats.csv.")
            if step == "clear_all":
                page.click("#geo-clear-all")
                page.click("#confirmOk")
            elif step == "load":
                page.evaluate("() => populateForm({constellation: {mode: 'geo', geo: {source: 'manual', satellites: [{name: 'X', lon: 1, inc: 0}]}}})")
            else:
                page.evaluate("() => newProject(true)")
                page.click("button[data-tab='constellation']")
                page.click("label.mode-option:has-text('GEO/IGSO Satellites')")
            expect(status).to_be_hidden()

    def test_r2_5_import_errors_clear_when_the_list_is_replaced(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        _choose_csv(page, "name,lon,inc\nA,999,0\n")
        _wait_for_import(page)
        expect(page.locator("#geo-import-errors")).to_be_visible()
        page.evaluate("() => window.setGeoSatellites([{name: 'X', lon: 1, inc: 0}])")
        expect(page.locator("#geo-import-errors")).to_be_hidden()

    def test_r2_5_target_import_status_clears_on_clear_all(self, page: Page, base_url: str):
        _open_earth_fixed(page, base_url)
        _import_targets(page, TARGETS_EXAMPLE)
        expect(page.locator("#target-import-status")).to_be_visible()
        page.click("#target-clear-all")
        page.click("#confirmOk")
        expect(page.locator("#target-import-status")).to_be_hidden()

    def test_r2_6_unnamed_satellites_get_free_names_on_load(self, page: Page, base_url: str):
        _open_geo_manual(page, base_url)
        page.evaluate(
            """() => populateForm({constellation: {mode: 'geo', geo: {source: 'manual', satellites: [
                {lon: 10, inc: 0}, {name: 'GEO-1', lon: 20, inc: 0}, {name: '  ', lon: 30, inc: 0}
            ]}}})"""
        )
        assert [s["name"] for s in _json_list(page)] == ["GEO-2", "GEO-1", "GEO-3"]
        messages, _ = _watch_dialogs_and_tabs(page)
        assert page.evaluate("() => validateGeoSatellitesForUi({forRun: true})") is True
        assert messages == []
