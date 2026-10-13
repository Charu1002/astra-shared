"""Negative paths of the shared prepared-run gate, for coverage and footprint.

Point analysis has had these since PH3-43 (test_point_analysis_loading_flow.py asserts
410 and 409). When PH3-51 generalised the gate to coverage and footprint, the happy
paths were covered and the negative ones were not: every branch of _get_prepared_run
could be deleted with the whole suite still green. These pin them.
"""

import json
import logging

import pytest

import csv_writers
import satellite_planner as sp
from engine_client import GridResult
from progress_state import ProgressState

READY_QUERY = (
    "ready=1&const_mode=synthetic&num_sats=1&rf_schema_version=1&clutter_mode=disabled"
)

ANALYSIS_MODES = ["coverage", "footprint"]


def _cache(us: sp.UserState, analysis_mode: str) -> dict:
    return {
        "coverage": us.progress.prepared_coverage_by_run,
        "footprint": us.progress.prepared_footprint_by_run,
    }[analysis_mode]


@pytest.mark.parametrize("analysis_mode", ANALYSIS_MODES)
def test_prepared_run_without_a_run_id_is_refused(analysis_mode):
    us = sp.UserState()
    cache = _cache(us, analysis_mode)
    params = {"const_mode": "synthetic", "num_sats": "1"}
    sp._store_prepared_run(us, cache, "run-a", params, analysis_mode, {"marker": "a"})

    prepared, error = sp._get_prepared_run(cache, "", params, analysis_mode)

    assert prepared is None
    assert error is not None
    assert error.status_code == 400


@pytest.mark.parametrize("analysis_mode", ANALYSIS_MODES)
def test_prepared_run_with_an_unknown_run_id_is_refused(analysis_mode, caplog):
    """An unknown id must 410, not fall back to whatever else is cached."""
    us = sp.UserState()
    cache = _cache(us, analysis_mode)
    params = {"const_mode": "synthetic", "num_sats": "1"}
    sp._store_prepared_run(us, cache, "run-a", params, analysis_mode, {"marker": "a"})

    with caplog.at_level(logging.WARNING):
        prepared, error = sp._get_prepared_run(cache, "run-missing", params, analysis_mode)

    assert prepared is None
    assert error is not None
    assert error.status_code == 410
    assert "Prepared " + analysis_mode + " run missing from cache" in caplog.text
    assert "run-missing" in caplog.text
    assert "run-a" in caplog.text


@pytest.mark.parametrize("analysis_mode", ANALYSIS_MODES)
def test_prepared_run_refuses_a_request_that_changed_after_preparation(analysis_mode):
    """The fingerprint is what stops one run's link serving another run's work."""
    us = sp.UserState()
    cache = _cache(us, analysis_mode)
    params_a = {"const_mode": "synthetic", "num_sats": "1", "clutter_percentile": "50"}
    sp._store_prepared_run(us, cache, "run-a", params_a, analysis_mode, {"marker": "a"})

    # Both halves matter: the clutter settings decide the envelope, and the geometry
    # decides the grid. A fingerprint watching only one of them still serves the
    # wrong run's work.
    for changed in (
        dict(params_a, clutter_percentile="99"),
        dict(params_a, num_sats="2"),
        dict(params_a, const_mode="live"),
    ):
        prepared, error = sp._get_prepared_run(cache, "run-a", changed, analysis_mode)

        assert prepared is None, changed
        assert error is not None, changed
        assert error.status_code == 409, changed


@pytest.mark.parametrize("analysis_mode", ANALYSIS_MODES)
def test_each_prepared_run_is_served_its_own_payload(analysis_mode):
    """Two concurrent runs of the same mode must not see each other's work."""
    us = sp.UserState()
    cache = _cache(us, analysis_mode)
    params_a = {"const_mode": "synthetic", "num_sats": "1", "clutter_percentile": "50"}
    params_b = dict(params_a, clutter_percentile="99")
    sp._store_prepared_run(us, cache, "run-a", params_a, analysis_mode, {"marker": "a"})
    sp._store_prepared_run(us, cache, "run-b", params_b, analysis_mode, {"marker": "b"})

    got_a, error_a = sp._get_prepared_run(cache, "run-a", params_a, analysis_mode)
    got_b, error_b = sp._get_prepared_run(cache, "run-b", params_b, analysis_mode)

    assert (error_a, error_b) == (None, None)
    assert got_a["marker"] == "a"
    assert got_b["marker"] == "b"


@pytest.mark.parametrize("analysis_mode", ANALYSIS_MODES)
def test_prepared_run_cache_evicts_least_recently_used(analysis_mode):
    """A run still being fetched must outlive six newer preparations.

    The exact surviving order is asserted, not just that the cache stayed small:
    evicting the newest entry instead of the oldest would still leave run-a (it is
    touched on every iteration) and still satisfy a length check, while dropping
    the run a second tab had just prepared.
    """
    us = sp.UserState()
    cache = _cache(us, analysis_mode)
    params = {"const_mode": "synthetic", "num_sats": "1"}
    sp._store_prepared_run(us, cache, "run-a", params, analysis_mode, {"marker": "a"})

    for index in range(6):
        sp._store_prepared_run(
            us, cache, f"run-{index}", params, analysis_mode, {"marker": str(index)}
        )
        assert sp._get_prepared_run(cache, "run-a", params, analysis_mode)[0] is not None

    prepared, error = sp._get_prepared_run(cache, "run-a", params, analysis_mode)

    assert error is None
    assert prepared["marker"] == "a"
    assert list(cache) == ["run-2", "run-3", "run-4", "run-5", "run-a"]


@pytest.mark.parametrize("analysis_mode", ANALYSIS_MODES)
def test_storing_past_the_cap_evicts_exactly_one_oldest_entry(analysis_mode):
    """One store past the cap removes one entry, and it is the oldest.

    Asserting the surviving order alone is not enough: a trim that pops two per
    call leaves a cache that is merely smaller, which an order check on a
    repeatedly-touched entry can still satisfy.
    """
    us = sp.UserState()
    cache = _cache(us, analysis_mode)
    params = {"const_mode": "synthetic", "num_sats": "1"}
    for index in range(5):
        sp._store_prepared_run(
            us, cache, f"run-{index}", params, analysis_mode, {"marker": str(index)}
        )
    assert list(cache) == ["run-0", "run-1", "run-2", "run-3", "run-4"]

    sp._store_prepared_run(us, cache, "run-5", params, analysis_mode, {"marker": "5"})

    assert list(cache) == ["run-1", "run-2", "run-3", "run-4", "run-5"]


@pytest.mark.parametrize("analysis_mode", ANALYSIS_MODES)
def test_re_preparing_a_run_id_refreshes_its_place_in_the_cache(analysis_mode):
    """Storing an id already present must move it to the newest end, not leave it."""
    us = sp.UserState()
    cache = _cache(us, analysis_mode)
    params = {"const_mode": "synthetic", "num_sats": "1"}
    for name in ("run-a", "run-b"):
        sp._store_prepared_run(us, cache, name, params, analysis_mode, {"marker": name})

    sp._store_prepared_run(us, cache, "run-a", params, analysis_mode, {"marker": "a2"})

    assert list(cache) == ["run-b", "run-a"]
    assert cache["run-a"]["marker"] == "a2"


@pytest.mark.parametrize(
    "route", ["/globe?" + READY_QUERY, "/footprint?" + READY_QUERY]
)
def test_ready_route_without_a_run_id_returns_400(route):
    """The gate is wired into the route, not only available as a helper."""
    client = sp.APP.test_client()

    assert client.get(route).status_code == 400


@pytest.mark.parametrize(
    "route", ["/globe?" + READY_QUERY, "/footprint?" + READY_QUERY]
)
def test_ready_route_with_an_unknown_run_id_returns_410(route):
    client = sp.APP.test_client()

    assert client.get(route + "&run_id=" + "0" * 32).status_code == 410


@pytest.mark.parametrize("analysis_mode", ANALYSIS_MODES)
def test_progress_reset_leaves_prepared_runs_alone(analysis_mode):
    """Preparing in one tab must not expire the run another tab is viewing.

    /globe and /footprint call ProgressState.reset() on every prepare, so if reset()
    ever cleared these dicts alongside prepared_payload, tab 2's prepare would expire
    tab 1's still-valid ready URL into a 410 -- the multi-tab case these caches exist
    for, degraded to an error page instead of to the wrong data.
    """
    us = sp.UserState()
    cache = _cache(us, analysis_mode)
    params = {"const_mode": "synthetic", "num_sats": "1"}
    sp._store_prepared_run(us, cache, "run-a", params, analysis_mode, {"marker": "a"})

    us.progress.reset()

    prepared, error = sp._get_prepared_run(
        _cache(us, analysis_mode), "run-a", params, analysis_mode
    )

    assert error is None
    assert prepared["marker"] == "a"


def _counts(total: int = 1, unavailable: int = 1) -> GridResult:
    return GridResult([], None, None, {"total": total, "data_unavailable": unavailable})


def test_coverage_run_clutter_tally_survives_six_other_runs():
    """A run still being polled keeps its accumulated counts past the five-entry cap.

    This pins the LRU touch, not _trim_coverage_run_clutter_tallies' preserve_run_id
    clause. That clause is unreachable, though not for the reason it looks: three of
    its four callers pop and re-insert before trimming, but the prepare path at
    satellite_planner.py:6414 assigns in place, so on a re-prepare of an existing id
    the preserved key keeps its old position. It is unreachable because of a length
    invariant instead -- every writer leaves the dict at five or fewer and each adds
    at most one key, so a trim never sees more than six and one pop ends the loop,
    by which point the preserved key is either the newest or the length never grew.
    Same shape as _trim_point_run_clutter_tallies.
    """
    progress = ProgressState()
    sp._record_coverage_run_clutter_result(progress, "run-a", _counts())
    sp._record_coverage_run_clutter_result(progress, "run-a", _counts())

    for index in range(6):
        sp._record_coverage_run_clutter_result(progress, f"run-{index}", _counts())
        sp._get_coverage_run_clutter_tally(progress, "run-a")

    tally = sp._get_coverage_run_clutter_tally(progress, "run-a").to_dict()

    assert tally["total"] == 2
    assert tally["data_unavailable"] == 2
    assert len(progress.coverage_clutter_tally_by_run) <= 5


def test_globe_ready_route_refuses_a_changed_request(monkeypatch):
    """The 409 branch, driven through /globe rather than through the helper.

    The route tests above prove the gate decides 400 and 410; this one proves the
    route hands the gate the same params shape at prepare time and at ready time,
    which is what makes a fingerprint mismatch detectable at all.
    """
    counts = {"total": 1, "data_unavailable": 1, "rasterio_unavailable": False}
    grid = GridResult(
        [{"lat": 12.0, "lon": 77.0, "sat_id": "GEO-1", "beam_id": "B1", "cinr_db": 12.0}],
        {"min_lat": 11.0, "max_lat": 13.0, "min_lon": 76.0, "max_lon": 78.0},
        None,
        counts,
    )
    monkeypatch.setattr(sp, "_radio_multibeam_cinr_http", lambda **kwargs: grid)
    monkeypatch.setattr(csv_writers, "write_multibeam_cinr_csv", lambda *a, **k: None)

    params = {
        "const_mode": "geo",
        "analysis_mode": "coverage",
        "geo_source": "manual",
        "geo_satellites_json": json.dumps(
            [{"id": "GEO-1", "name": "GEO-1", "lat": 0.0, "lon": 77.0, "alt_km": 35786.0}]
        ),
        "multibeam_enabled": "1",
        "multibeam_json": json.dumps(
            [{"label": "B1", "target_lat": 12.0, "target_lon": 77.0, "freq_group": 1}]
        ),
        "freq_reuse_factor": "1",
        "rf_schema_version": "1",
        "clutter_mode": "worldcover_p2108_p833",
        "clutter_percentile": "50",
        "eirp": "70",
        "rx_gain": "0",
        "frequency": "12",
        "antenna_model": "gaussian",
        "beamwidth": "3",
        "cov_lat": "12",
        "cov_lon": "77",
        "cov_side": "10",
        "grid_granularity": "10",
        "min_el_deg": "0",
        "step_s": "60",
    }

    with sp.APP.test_client() as client:
        with client.session_transaction() as session:
            session["user"] = {"sub": "ph358-globe-409"}
        prepared = client.get(
            "/globe", query_string={**params, "prepare": "1"}
        ).get_json()
        run_id = prepared["run_id"]
        same = client.get("/globe", query_string={**params, "ready": "1", "run_id": run_id})
        changed = client.get(
            "/globe",
            query_string={**params, "clutter_percentile": "99", "ready": "1", "run_id": run_id},
        )

    assert same.status_code == 200
    assert changed.status_code == 409
    assert b"no longer matches its prepared run" in changed.data
