"""Acceptance matrix for Coverage Grid (Actual Values): A-01 … A-55 (spec v3.9).

Each criterion is bound to a test in the browser acceptance module whose docstring
opens with that criterion's ID and whose fixture is the population the criterion
names. This file checks the BINDING, not just that a name exists:

* every criterion has an acceptance test, and that test's docstring names it;
* every test in the acceptance module names exactly one criterion, and is mapped to it;
* supplementary tests (Node contract tests, backend tests, the pre-existing suites
  A-32 names) exist under the names given.

Whether each test can fail on its criterion was checked by mutation when the suite was
written; see the mutation table in the Coverage Grid code review response.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
ACCEPTANCE_MODULE = APP / "tests" / "e2e" / "test_coverage_grid_actual_a01_a55_acceptance.py"

# criterion -> supplementary tests elsewhere (the acceptance test itself is found by its docstring)
SUPPLEMENTARY: dict[str, tuple[str, ...]] = {
    "A-01": ("test_grid_geometry_extends_half_an_effective_cell",),
    "A-03": ("test_legacy_single_row_derives_lat_spacing_from_lon_spacing_ratio",),
    "A-12": ("test_subdivision_is_derived_from_the_clipping_tolerance_per_axis",),
    "A-15": ("test_grid_with_boundary_declines_below_the_fidelity_floor",),
    "A-25": ("test_never_computed_positions_are_nan_and_transparent",),
    "A-30": ("test_grid_selection_reports_the_cells_own_point_and_no_data_for_never_computed_cells",),
    "A-32": (
        # The suites A-32 names: they must pass, and test_a32 proves they were not edited.
        "test_default_constants",  # tests/e2e/test_heatmap_scale.py
        "test_fspl_matches_formula",  # tests/e2e/test_coverage_rf_validation.py
        "test_run_produces_deterministic_output",  # tests/e2e/test_synthetic_coverage_reproducibility.py
        "test_coverage_tle_reproducibility",  # tests/e2e/test_tle_reproducibility.py
        "test_coverage_tab_has_fields",  # tests/e2e/test_coverage_prediction.py
    ),
    "A-34": ("test_grid_actual_legacy_1x1_without_spacing_declines_cleanly",),
    "A-36": ("test_two_ended_polar_crop_quantizes_each_end_downward",),
    "A-38": ("test_coverage_project_save_does_not_persist_render_mode",),
    "A-41": ("test_interpolated_registers_on_the_actual_axis_not_the_advertised_extent",),
    "A-45": ("test_interpolated_selection_uses_the_effective_cell_or_the_legacy_threshold",),
    "A-47": ("test_interpolated_takes_the_compatibility_path_only_when_registration_is_impossible",),
    "A-50": ("test_interpolated_truncated_payload_spans_the_declared_axis",),
    "A-54": (
        "test_exact_pole_degenerate_axis_has_a_nonzero_inward_extent",
        "test_exact_antimeridian_degenerate_axis_has_a_half_cell_inward_extent",
    ),
}

CRITERIA = [f"A-{i:02d}" for i in range(1, 56)]


def _acceptance_tests() -> dict[str, list[str]]:
    """criterion -> acceptance tests whose docstring opens with it."""
    tree = ast.parse(ACCEPTANCE_MODULE.read_text(encoding="utf-8"))
    by_criterion: dict[str, list[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            doc = ast.get_docstring(node) or ""
            match = re.match(r"(A-\d\d) — ", doc)
            assert match, f"{node.name}: docstring must open with its criterion, e.g. 'A-07 — ...'"
            by_criterion.setdefault(match.group(1), []).append(node.name)
    return by_criterion


def _all_test_names() -> set[str]:
    names: set[str] = set()
    for root in (APP / "tests", APP.parent / "astra-radio-engine" / "tests", APP.parent / "astra-shared" / "tests"):
        for path in root.rglob("test_*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                    names.add(node.name)
    return names


def test_every_criterion_has_an_acceptance_test_that_names_it():
    by_criterion = _acceptance_tests()
    assert sorted(by_criterion) == CRITERIA
    for criterion, tests in by_criterion.items():
        number = criterion.split("-")[1]
        assert all(name.startswith(f"test_a{number}_") for name in tests), (criterion, tests)


def test_acceptance_tests_are_one_criterion_each():
    tree = ast.parse(ACCEPTANCE_MODULE.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            named = re.findall(r"\bA-\d\d\b", (ast.get_docstring(node) or "").split("\n", 1)[0])
            assert len(set(named)) == 1, (node.name, named)


def test_supplementary_tests_exist():
    missing = {name for tests in SUPPLEMENTARY.values() for name in tests} - _all_test_names()
    assert missing == set()
    assert set(SUPPLEMENTARY) <= set(CRITERIA)
