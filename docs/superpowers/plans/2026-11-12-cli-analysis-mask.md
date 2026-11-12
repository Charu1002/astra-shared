# CLI Analysis Mask Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Complete UI #135 so the CLI honors the validated active Analysis mask for Point and non-multibeam Coverage runs.

**Architecture:** UI #153 owns the shared `analysis_min_elevation(value, field)` validator. #135 builds an effective RF copy that drops legacy mask keys and injects the validated Analysis value, then uses it for validation and engine requests without altering the input config.

**Tech Stack:** Python 3, pytest, Click CLI.

**Spec:** `docs/superpowers/specs/2026-11-12-cli-analysis-mask-design.md`

## Global Constraints

- Base #135 on UI #153 commit `338c7ca`; do not redefine the shared validator.
- Handle only Point and non-multibeam Coverage; leave Multibeam and Footprint unchanged.
- Validate only the active Analysis mode and reject invalid active masks at import.
- New behavior is test-first and must be verified through captured engine requests and `satplan run`.

## Review Focus

- An inactive stale Analysis value must not block the active mode; covered by Task 1.
- Null, blank, non-finite, boolean, and out-of-range active masks must not reach the engine; covered by Task 1.
- Invalid legacy RF masks must not override or reject a valid Earth-Fixed Point mask; covered by Task 3.
- `run_batch()` must not mutate its input config; covered by Task 2.
- Footprint and multibeam routing must remain unchanged; covered by Task 2 and existing multibeam tests.

### Task 1: Effective RF validation

**Files:**
- Modify: `cli_config.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `analysis_min_elevation(value, field) -> float` from UI #153.
- Produces: `rf_with_analysis_min_elevation(config) -> tuple[dict, list[str]]` for Tasks 2 and 3.

- [ ] Write tests for active Point/Coverage validation (invalid values, 0/90 boundaries, inactive stale value, and blank/missing default).
- [ ] Run the focused tests and observe failure on the unfixed implementation.
- [ ] Implement the copied effective RF helper; use it in `validate_config()` and `extract_rf_params()` and use it for Earth-Fixed pointing validation.
- [ ] Re-run focused tests and confirm they pass.

### Task 2: Engine request wiring

**Files:**
- Modify: `cli_engine.py`
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `rf_with_analysis_min_elevation()` and `extract_rf_params()` from Task 1.
- Produces: Point and Coverage engine requests that carry the Analysis mask.

- [ ] Write parameterized `run_batch()` request-capture tests for Point and Coverage, including config immutability, legacy Coverage RF mask, and unchanged Footprint behavior.
- [ ] Run the test and observe that the present direct-helper-only tests do not protect wiring.
- [ ] Make `_extract_cli_rf_params()` log dropped keys and delegate extraction; replace direct float conversions in Point and Coverage paths with the shared validator.
- [ ] Re-run focused tests and confirm they pass.

### Task 3: Real CLI and import regressions

**Files:**
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: Tasks 1 and 2.
- Produces: Entry-point and import coverage for the #135 contract.

- [ ] Write a `CliRunner` Earth-Fixed Point test for invalid legacy values, unrelated RF errors, and invalid Analysis value; add a Point project-import invalid-mask test.
- [ ] Run the tests and observe failure before the effective-RF fix.
- [ ] Make only the fixes identified by the failing tests.
- [ ] Run the focused CLI/config/import suite and then the full project test suite.

