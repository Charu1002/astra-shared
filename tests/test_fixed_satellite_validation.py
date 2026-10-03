import pytest

from satellite_planner import _validate_fixed_satellite_params


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"fixed_sat_lat": "90.1", "fixed_sat_lon": "0", "fixed_sat_alt_km": "500"}, "latitude"),
        ({"fixed_sat_lat": "0", "fixed_sat_lon": "180.1", "fixed_sat_alt_km": "500"}, "longitude"),
        ({"fixed_sat_lat": "0", "fixed_sat_lon": "0", "fixed_sat_alt_km": "99"}, "altitude"),
    ],
)
def test_fixed_satellite_rejects_out_of_range_values(params, field):
    error = _validate_fixed_satellite_params(params)
    assert error is not None
    assert field in error


def test_fixed_satellite_accepts_boundary_values():
    assert _validate_fixed_satellite_params(
        {"fixed_sat_lat": "-90", "fixed_sat_lon": "180", "fixed_sat_alt_km": "40000"}
    ) is None
