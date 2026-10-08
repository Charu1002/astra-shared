"""Manage templates must work under the /manage Content-Security-Policy.

deploy/nginx-manage.conf serves /manage with ``script-src 'self';
style-src 'self'``, so the browser silently drops inline <script> and <style>
blocks, style="" attributes and on*="" handlers. /manage/users shipped with an
inline script and rendered an empty table in production; this keeps every
manage page on static files.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = sorted((ROOT / "manage" / "templates" / "manage").glob("*.html"))
STATIC = ROOT / "manage" / "static"

INLINE = {
    "inline <script>": re.compile(r"<script(?![^>]*\ssrc\s*=)[^>]*>", re.I),
    "<style> block": re.compile(r"<style\b", re.I),
    "style= attribute": re.compile(r"<[^>]*\sstyle\s*=", re.I),
    "on*= handler": re.compile(r"<[^>]*\son[a-z]+\s*=", re.I),
    "javascript: URL": re.compile(r"=\s*[\"']?\s*javascript:", re.I),
}


@pytest.mark.parametrize(
    "html, blocked",
    [
        ("<script>go()</script>", True),
        ('<SCRIPT type="module">go()</SCRIPT>', True),
        ('<script data-src="x">go()</script>', True),
        ('<script src="/static/manage/x.js"></script>', False),
        ("<style>p{}</style>", True),
        ('<p\n  style = "color:red">', True),
        ('<button\tonclick="go()">', True),
        ('<div data-onload="x">', False),
        ('<a href="javascript:go()">', True),
        ("<p>the javascript: scheme</p>", False),
    ],
)
def test_guard_patterns(html, blocked):
    assert any(rx.search(html) for rx in INLINE.values()) is blocked


def test_templates_found():
    assert {p.name for p in TEMPLATES} >= {"users.html", "forbidden.html", "dashboard.html"}


def test_csp_still_forbids_inline():
    conf = (ROOT / "deploy" / "nginx-manage.conf").read_text(encoding="utf-8")
    assert "script-src 'self'" in conf and "style-src 'self'" in conf
    assert "unsafe-inline" not in conf


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_no_inline_code(template):
    html = template.read_text(encoding="utf-8")
    found = [what for what, rx in INLINE.items() if rx.search(html)]
    assert not found, f"{template.name}: {found} is blocked by the /manage CSP; use a static file"


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_static_references_exist(template):
    html = template.read_text(encoding="utf-8")
    refs = re.findall(r'(?:src|href)="/static/([^"?#]+)"', html)
    missing = [r for r in refs if not (STATIC / r).is_file()]
    assert not missing, f"{template.name} references missing static files: {missing}"
