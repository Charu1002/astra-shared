"""Every caller of the multibeam client must send the clutter configuration.

`multibeam_cinr_client.compute_multibeam_cinr_grid` computes nothing: it posts
a request.  Clutter reaches the run only as `clutter_enable` / `clutter_values`
/ `clutter_fallback` in that request, and its `clutter_func` argument is read by
nobody.  A call site that passes only `clutter_func` therefore asks for clutter
to be off, whatever the user selected — the D-6 parity defect.

That is a per-call-site mistake, so a behavioural test of one site cannot cover
it: the defect survived in two GUI fallback sites after the CLI site was fixed.
This test reads the source instead, so a new call site is caught when it is
written rather than when a user notices a 0 dB grid.
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# The client function, and the names it is imported under.
_CLIENT_NAMES = {
    "compute_multibeam_cinr_grid",
    "_compute_cinr",
    "_compute_cinr_fp",
}

_REQUIRED = "clutter_enable"

_CALLER_FILES = ["satellite_planner.py", "cli_engine.py"]


def _called_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _client_calls(path: Path) -> list[ast.Call]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _called_name(n) in _CLIENT_NAMES]


def test_the_call_sites_this_guard_protects_still_exist():
    """Guard against the guard silently covering nothing after a rename."""
    found = {f: len(_client_calls(REPO_ROOT / f)) for f in _CALLER_FILES}
    assert found == {"satellite_planner.py": 2, "cli_engine.py": 1}, (
        f"multibeam client call sites moved or were renamed: {found}. "
        "Update _CLIENT_NAMES/_CALLER_FILES, do not delete this test."
    )


def test_every_multibeam_client_call_sends_the_clutter_configuration():
    offenders = []
    for name in _CALLER_FILES:
        path = REPO_ROOT / name
        for call in _client_calls(path):
            keywords = {kw.arg for kw in call.keywords if kw.arg}
            if _REQUIRED not in keywords:
                offenders.append(f"{name}:{call.lineno} passes {sorted(keywords & {'clutter_func'})}")
    assert not offenders, (
        "these multibeam client calls do not send the clutter configuration, "
        f"so they request clutter=off whatever the user selected: {offenders}"
    )
