"""Plain-text HTML error pages escape their messages (#170).

The Point Analysis "ready run" error page quoted the Analysis min elevation
verbatim (``reprlib.repr`` of the user's value), so ``min_el_deg=<svg/onload=…>``
came back as live markup: a reflected XSS. Every plain-text error page now
escapes what it interpolates.
"""

import pytest

import satellite_planner as sp
from satellite_planner import APP
from tests.test_access_report_run_window_live import _synthetic_params, engines  # noqa: F401

PAYLOAD = "<svg/onload=alert(1)>"


def test_ready_run_error_page_escapes_message_title_and_heading():
    with APP.app_context():
        response = sp._ready_run_error_page(f"bad {PAYLOAD}", 400, title=f"T {PAYLOAD}", heading=f"H {PAYLOAD}")
    body = response.get_data(as_text=True)
    assert response.status_code == 400
    assert response.mimetype == "text/html"
    assert "<svg" not in body
    assert body.count("&lt;svg/onload=alert(1)&gt;") == 3
    # The page's own markup is untouched.
    assert "<a href='/'>Return to the Point Analysis form</a>" in body


def test_plain_messages_render_unchanged():
    with APP.app_context():
        body = sp._ready_run_error_page("This prepared run has expired. Start a new preparation.", 410).get_data(
            as_text=True
        )
    assert "<p>This prepared run has expired. Start a new preparation.</p>" in body


def test_point_view_reflects_an_invalid_min_elevation_as_text(engines):  # noqa: F811
    """The reported reproduction: /view in ready mode (as the loading page opens it) with a markup min_el_deg."""
    with APP.test_client() as client:
        response = client.get("/view", query_string={**_synthetic_params(min_el_deg=PAYLOAD), "ready": "1"})
    body = response.get_data(as_text=True)
    assert response.status_code == 400
    assert response.mimetype == "text/html"
    assert "<svg" not in body
    assert "&lt;svg/onload=alert(1)&gt;" in body
    assert "analysis.point.min_el must be a finite number between 0 and 90" in body


@pytest.mark.parametrize("detail", [PAYLOAD, f"engine said {PAYLOAD}"])
def test_antenna_pattern_engine_error_detail_is_escaped(monkeypatch, detail):
    monkeypatch.setattr(
        sp, "_radio_antenna_pattern", lambda _payload: {"error": "Radio engine request failed", "detail": detail}
    )
    response = APP.test_client().get("/antenna_pattern?model=itu_s672&ln_db=-20")
    body = response.get_data(as_text=True)
    assert "Radio engine unavailable" in body
    assert "<svg" not in body
    assert "&lt;svg/onload=alert(1)&gt;" in body
