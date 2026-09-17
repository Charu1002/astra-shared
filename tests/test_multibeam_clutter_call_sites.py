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

# All three, not just the switch: a call that offers the switch without the
# values it switches on runs against the default table instead of the user's.
_REQUIRED = {"clutter_enable", "clutter_values", "clutter_fallback"}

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
            missing = _REQUIRED - keywords
            if missing:
                offenders.append(f"{name}:{call.lineno} omits {sorted(missing)}")
    assert not offenders, (
        "these multibeam client calls do not send the clutter configuration, "
        f"so they request clutter=off whatever the user selected: {offenders}"
    )


def _dicts_sent_as_rf_params(tree: ast.Module) -> list[tuple[str, ast.Dict]]:
    """Dict literals that reach an engine call as its rf_params argument.

    Only these are run inputs.  A dict that merely records the clutter flag for
    attribution or for a saved snapshot is not one, which is why this walks the
    call graph instead of flagging every dict that mentions clutter.

    Dicts held in session state (`us.point_analysis_rf_params`) count: that is
    where the third instance of this defect lived, and a guard that only saw
    local variables would have missed it.
    """
    found = []
    def held_name(node) -> str | None:
        """The name a dict is held under: a local, or session state like us.x."""
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return node.attr
        return None

    literals: dict[str, ast.Dict] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            for target in node.targets:
                name = held_name(target)
                if name:
                    literals[name] = node.value
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for kw in node.keywords:
            if kw.arg != "rf_params":
                continue
            name = held_name(kw.value)
            if name and name in literals and (name, literals[name]) not in found:
                found.append((name, literals[name]))
    return found


def test_a_hand_built_rf_params_carries_the_values_with_the_switch():
    """A dict sent as rf_params must carry the values its clutter switch uses.

    `footprint()` builds its own rf_params subset by hand.  It listed
    `clutter_enable` and neither `clutter_values` nor `clutter_fallback`, so a
    footprint-mode multibeam run — over HTTP as well as through the client —
    discarded a user's custom table and silently used the module default.  A
    keyword check at the call site cannot see this: every keyword was present,
    and two of them read a key the dict never had.
    """
    offenders = []
    for name in _CALLER_FILES:
        tree = ast.parse((REPO_ROOT / name).read_text(encoding="utf-8"))
        for held, node in _dicts_sent_as_rf_params(tree):
            if any(k is None for k in node.keys):
                continue  # ** spread of a full rf dict: the values come with it
            keys = {k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
            if "clutter_enable" not in keys:
                continue
            missing = {"clutter_values", "clutter_fallback"} - keys
            if missing:
                offenders.append(f"{name}:{node.lineno} ({held}) omits {sorted(missing)}")
    assert not offenders, (
        "these rf_params dicts carry the clutter switch without the values it "
        f"switches on, so a custom table is silently replaced by the default: {offenders}"
    )
