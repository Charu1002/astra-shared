from astra_shared.earth_fixed_time import normalize_simulation_time


def test_trajectory_time_normalization_is_millisecond_stable():
    assert normalize_simulation_time("2026-01-01T00:00:00.123456Z")[0] == "2026-01-01T00:00:00.123Z"

