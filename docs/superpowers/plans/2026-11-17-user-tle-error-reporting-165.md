# User TLE Error Reporting #165 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make live-coverage failures describe the actual TLE source and surface skipped propagation records.

**Architecture:** Keep source-aware error construction at the coverage boundary, where the selected source and validated-record count are known. Keep propagation diagnostics in the TLE builder, which alone sees individual `twoline2rv` failures. Move Point Analysis progress emission after it resolves the final source name.

**Tech Stack:** Python, Flask, pytest, sgp4.

**Spec:** GitHub issue #165 supplied in the task.

## Global Constraints

- Preserve the fetch failure wording for category-based fetches.
- Uploaded TLE and IDs sources must report their validated-record count without a category or fetch claim.
- SGP4 absence must be actionable and must not be reported as a fetch failure.
- Tests must run without a constellation or radio engine.

## Review Focus

- User-provided TLE count of one: singular record wording must remain grammatical.
- More than one failed record: message must retain the first NORAD ID and total count.
- Category fetch failure: no user-TLE wording may leak into the existing category error.
- IDs/name payload: must take the same propagation failure path as an uploaded TLE list.
- Point Analysis: User TLE mode progress must use the final name.

---

### Task 1: Pin source-specific failure messages and propagation diagnostics

**Files:**
- Modify: `satellite_planner.py`
- Create: `tests/test_user_tle_propagation_errors.py`

**Interfaces:**
- Produces: `_live_tle_load_error(...) -> str`, used by Coverage preparation when the live TLE builder returns no satellites.

- [x] **Step 1: Write failing unit tests** for fetched category, uploaded-list, IDs-list, and missing-SGP4 messages; add a builder test where one bad TLE and one good TLE produce a satellite, progress message, and warning log for one skipped record.
- [x] **Step 2: Run the new test module** and confirm it fails because `_live_tle_load_error` does not exist.
- [x] **Step 3: Implement source-aware error construction and skipped-record diagnostics** in `satellite_planner.py` without changing the fetch path.
- [x] **Step 4: Run the new test module** and confirm it passes.

### Task 2: Emit final Point Analysis source name and connect Coverage to the new error

**Files:**
- Modify: `satellite_planner.py`
- Modify: `tests/test_user_tle_propagation_errors.py`

**Interfaces:**
- Consumes: `_live_tle_load_error(...) -> str` from Task 1.

- [x] **Step 1: Write failing route-level tests** proving Coverage selects source-aware messages and Point Analysis prints `Mode: Live User TLEs satellites`.
- [x] **Step 2: Run the new test module** and confirm the route expectations fail on the old generic message and early Point mode line.
- [x] **Step 3: Call `_live_tle_load_error` from Coverage and move Point mode progress after source resolution.**
- [x] **Step 4: Run the new test module** and confirm it passes.
- [x] **Step 5: Run focused live-source tests and commit** with `fix: clarify User TLE propagation failures (#165)`.
