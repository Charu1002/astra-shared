"""The usage page must show rows appended after a schema bump to a pre-bump file.

usage_log.py writes a header only when it creates the file. A server whose log
was started under schema v1 (12 columns) kept that header after the v2 bump
(e8a9ed0, +source_ip, +user_sub) while every new row carried 14 columns. The
reader took the expected width from the header, dropped every 14-column row as
"malformed", and the page stopped at the date each server first ran the v2
writer (11 Aug on the test server, 23 Sep on tetcos) although the CSV itself
was complete. Same blind spot in the Users page back-fill (_usage_names_by_sub),
which skipped any file whose header lacks user_sub.
"""

import csv
import importlib.util
import io
import json
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

MANAGE_SRC = Path(__file__).resolve().parent.parent / "manage" / "manage_server.py"

V1 = [
    "time", "run_id", "user_name", "constellation_type", "analysis_mode",
    "num_satellites_configured", "num_planes", "freq_ghz", "eirp_dbw",
    "bandwidth_mhz", "rx_gain_dbi", "details",
]
V2 = V1 + ["source_ip", "user_sub"]


def _iso(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _v1_row(when, run_id, user="old-user"):
    return [when, run_id, user, "synthetic", "coverage", "66", "6", "12", "70", "10", "0", "{}"]


def _v2_row(when, run_id, user="new-user", sub="sub-new", ip="10.0.0.9"):
    return _v1_row(when, run_id, user) + [ip, sub]


def _write(path: Path, header, rows, torn_tail: str = ""):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    path.write_text(buf.getvalue() + torn_tail, encoding="utf-8")


@pytest.fixture
def console(monkeypatch):
    root = Path(tempfile.mkdtemp(prefix="mgr_usage_"))
    manage, repo = root / "manage", root / "repo"
    manage.mkdir()
    repo.mkdir()
    (repo / ".git").mkdir()
    shutil.copy2(MANAGE_SRC, manage / "manage_server.py")
    shutil.copytree(MANAGE_SRC.parent / "templates", manage / "templates", dirs_exist_ok=True)
    (manage / "manage_config.json").write_text(
        json.dumps(
            {
                "repo_path": str(repo),
                "git_branch": "main",
                "service_name": "netsim-astra",
                "health_url": "http://127.0.0.1:8000/health",
            }
        ),
        encoding="utf-8",
    )
    usage = repo / "logs" / "usage"
    usage.mkdir(parents=True)
    monkeypatch.setenv("MANAGE_SECRET", "test-secret")
    monkeypatch.setenv("MANAGE_KC_CLIENT_SECRET", "test-client-secret")
    monkeypatch.delenv("USAGE_LOG_DIR", raising=False)

    name = f"ms_usage_{root.name}"
    spec = importlib.util.spec_from_file_location(name, manage / "manage_server.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)

    module.APP.config["TESTING"] = True
    client = module.APP.test_client()
    with client.session_transaction() as sess:
        sess["user"] = {"username": "admin", "sub": "admin-sub", "roles": ["deploy-admin"]}
        sess["csrf_token"] = "test-csrf"

    yield module, client, usage

    sys.modules.pop(name, None)
    shutil.rmtree(root, ignore_errors=True)


def _api(client, rng="3m"):
    resp = client.get(f"/manage/api/usage?range={rng}")
    assert resp.status_code == 200
    return resp.get_json()


def test_v2_rows_under_a_v1_header_are_displayed(console):
    """The reported bug: the page stopped at the v2 upgrade date."""
    _module, client, usage = console
    _write(
        usage / "usage_log.csv",
        V1,
        [_v1_row(_iso(40), "a1"), _v1_row(_iso(30), "a2"), _v2_row(_iso(10), "b1"), _v2_row(_iso(1), "b2")],
    )

    body = _api(client)

    assert body["total"] == 4
    assert [r["run_id"] for r in body["rows"]] == ["b2", "b1", "a2", "a1"]  # newest first
    newest = body["rows"][0]
    assert (newest["source_ip"], newest["user_sub"]) == ("10.0.0.9", "sub-new")
    oldest = body["rows"][-1]
    assert (oldest["source_ip"], oldest["user_sub"]) == ("", "")
    assert body["summary"]["unique_users"] == 2


def test_csv_download_includes_v2_rows_under_a_v1_header(console):
    _module, client, usage = console
    _write(usage / "usage_log.csv", V1, [_v1_row(_iso(5), "a1"), _v2_row(_iso(2), "b1")])

    resp = client.get("/manage/api/usage?range=30d&download=csv")
    rows = list(csv.reader(io.StringIO(resp.get_data(as_text=True))))

    assert rows[0] == V2
    assert [r[1] for r in rows[1:]] == ["a1", "b1"]
    assert rows[2][-2:] == ["10.0.0.9", "sub-new"]


def test_v2_header_file_still_reads_and_rejects_v1_width_rows(console):
    """A v2-headed file never legitimately holds 12-column rows; they stay malformed."""
    _module, client, usage = console
    _write(usage / "usage_log.csv", V2, [_v2_row(_iso(3), "b1"), _v1_row(_iso(2), "odd"), _v2_row(_iso(1), "b2")])

    body = _api(client)

    assert [r["run_id"] for r in body["rows"]] == ["b2", "b1"]


def test_rotated_v1_prev_file_plus_v2_active_file(console):
    _module, client, usage = console
    _write(usage / "usage_log.1.csv", V1, [_v1_row(_iso(60), "p1"), _v2_row(_iso(50), "p2")])
    _write(usage / "usage_log.csv", V2, [_v2_row(_iso(1), "c1")])

    body = _api(client)

    assert [r["run_id"] for r in body["rows"]] == ["c1", "p2", "p1"]


def test_torn_final_row_is_still_dropped_and_other_bad_widths_too(console):
    _module, client, usage = console
    _write(
        usage / "usage_log.csv",
        V1,
        [_v2_row(_iso(3), "b1"), ["x"] * 13, _v2_row(_iso(1), "b2")],
        torn_tail=_iso(0.5) + ",torn,new-us",  # mid-write final row
    )

    body = _api(client)

    assert [r["run_id"] for r in body["rows"]] == ["b2", "b1"]


def test_unknown_header_is_still_skipped(console):
    _module, client, usage = console
    _write(usage / "usage_log.csv", ["when", "who"], [[_iso(1), "x"]])

    assert _api(client)["total"] == 0


def test_users_page_backfill_reads_v2_rows_under_a_v1_header(console):
    module, _client, usage = console
    _write(
        usage / "usage_log.csv",
        V1,
        [_v1_row(_iso(20), "a1", user="old"), _v2_row(_iso(5), "b1", user="carol", sub="sub-carol")],
    )

    names = module._usage_names_by_sub()

    assert names["sub-carol"][0] == "carol"
    assert "" not in names


# ---------------------------------------------------------------------------
# Writer -> reader round trip: what usage_log.py writes is what the page shows.
# This pairing is what was missing when the v2 bump shipped.
# ---------------------------------------------------------------------------


def _writer_into(monkeypatch, usage_dir: Path):
    import usage_log

    monkeypatch.setattr(usage_log, "USAGE_DIR", usage_dir)
    monkeypatch.setattr(usage_log, "ACTIVE", usage_dir / "usage_log.csv")
    monkeypatch.setattr(usage_log, "PREV", usage_dir / "usage_log.1.csv")
    monkeypatch.setattr(usage_log, "_counter", None)
    monkeypatch.setattr(usage_log, "ENABLED", True)
    return usage_log


_RUN_CONFIG = {
    "constellation": {"mode": "synthetic", "synthetic": {"num_planes": 2, "sats_per_plane": 3}},
    "analysis": {"mode": "point", "point": {"lat": 1, "lon": 2, "min_el": 10}},
    "rf": {"frequency_ghz": 12},
}


def test_round_trip_into_a_pre_bump_v1_file(console, monkeypatch):
    """Exactly the field situation: an old v1-headed log, then the current writer."""
    _module, client, usage = console
    _write(usage / "usage_log.csv", V1, [_v1_row(_iso(20), "old1")])
    writer = _writer_into(monkeypatch, usage)

    writer.log_run("dana", _RUN_CONFIG, source_ip="10.1.1.1", user_sub="sub-dana")

    body = _api(client)
    assert body["total"] == 2
    newest = body["rows"][0]
    assert (newest["user_name"], newest["user_sub"], newest["source_ip"]) == ("dana", "sub-dana", "10.1.1.1")
    assert (newest["analysis_mode"], newest["num_satellites_configured"]) == ("point", "6")
    assert body["rows"][1]["run_id"] == "old1"


def test_round_trip_into_a_new_file(console, monkeypatch):
    _module, client, usage = console
    writer = _writer_into(monkeypatch, usage)

    for name in ("erin", "finn"):
        writer.log_run(name, _RUN_CONFIG, user_sub=f"sub-{name}")

    body = _api(client, "today")
    assert [r["user_name"] for r in body["rows"]] == ["finn", "erin"]


def test_round_trip_across_rotation(console, monkeypatch):
    _module, client, usage = console
    writer = _writer_into(monkeypatch, usage)
    monkeypatch.setattr(writer, "MAX_DATA_ROWS", 2)

    for i in range(5):
        writer.log_run(f"u{i}", _RUN_CONFIG)

    body = _api(client, "today")
    # u0-u1 left with the oldest rotated file; prev holds u2-u3, active u4
    assert [r["user_name"] for r in body["rows"]] == ["u4", "u3", "u2"]


def test_reader_and_writer_agree_on_every_schema(console):
    """A schema bump must land in both registries at once."""
    module, _client, _usage = console
    import usage_log

    writer_headers = {tuple(h) for h in usage_log.KNOWN_HEADERS}
    reader_headers = set(module.USAGE_KNOWN_HEADERS)
    assert writer_headers == reader_headers
    assert tuple(usage_log.HEADER) == tuple(module.USAGE_NEWEST_HEADER)
