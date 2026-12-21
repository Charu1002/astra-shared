"""Constellation issue #22: the orbit check that TLE validation shares with
the coverage run's 0 to 40,000 km altitude limit."""

import math

import pytest

from astra_shared.orbit_limits import (
    EARTH_EQUATORIAL_RADIUS_KM,
    EARTH_MU_KM3_S2,
    EARTH_POLAR_RADIUS_KM,
    MAX_SATELLITE_ALTITUDE_KM,
    tle_orbit_altitude_problem,
    tle_orbit_altitudes_km,
)


def line2(eccentricity: str, mean_motion: float) -> str:
    """A 69-character TLE line 2 with the given eccentricity field (7 digits,
    implied leading decimal point) and mean motion (rev/day)."""
    text = f"2 99999  51.6000 100.0000 {eccentricity} 100.0000 260.0000 {mean_motion:11.8f}000010"
    assert len(text) == 69
    return text


ISS = "2 25544  51.6400 208.9163 0006317  69.9862  25.2906 15.49559841429843"
GEO = "2 41866   0.0158 258.2427 0001144 129.7408 202.3373  1.00271240 26446"


def _altitude(radius_km, mean_motion, eccentricity, sign):
    n = mean_motion * 2 * math.pi / 86400
    a = (EARTH_MU_KM3_S2 / n**2) ** (1 / 3)
    return a * (1 + sign * eccentricity) - radius_km


def test_the_limit_is_the_runs():
    assert MAX_SATELLITE_ALTITUDE_KM == 40000.0


def test_the_issue_tle_is_refused_with_its_apogee_and_the_limit():
    text = line2("0005000", 0.25)
    _perigee, apogee = tle_orbit_altitudes_km(text)
    assert apogee == pytest.approx(_altitude(EARTH_POLAR_RADIUS_KM, 0.25, 0.0005, +1))
    assert round(apogee) == 100137
    assert (
        tle_orbit_altitude_problem(text)
        == "Orbit apogee is about 100,137 km. The maximum is 40,000 km."
    )


@pytest.mark.parametrize("text", [ISS, GEO], ids=["ISS", "GEO"])
def test_real_leo_and_geo_tles_pass(text):
    assert tle_orbit_altitude_problem(text) is None


def test_geo_altitude_is_about_35786_km():
    perigee, apogee = tle_orbit_altitudes_km(GEO)
    assert 35700 < perigee < 35800 and 35700 < apogee < 35850


def test_tundra_is_refused_and_molniya_passes():
    assert tle_orbit_altitude_problem(line2("2690000", 1.0027)).startswith(
        "Orbit apogee is about 47,"
    )
    assert (
        tle_orbit_altitude_problem(line2("7400000", 2.0)) is None
    )  # apogee about 39,945 km


def test_apogee_uses_the_polar_radius_and_perigee_the_equatorial_radius():
    """The run's geodetic altitude is highest over a pole and lowest over the
    equator, so these are the two worst cases."""
    perigee, apogee = tle_orbit_altitudes_km(line2("1000000", 3.0))
    assert apogee == pytest.approx(_altitude(EARTH_POLAR_RADIUS_KM, 3.0, 0.1, +1))
    assert perigee == pytest.approx(_altitude(EARTH_EQUATORIAL_RADIUS_KM, 3.0, 0.1, -1))


def test_an_apogee_just_over_the_limit_over_a_pole_is_refused():
    """An apogee of 39,990 km from the equatorial radius is about 40,011 km
    from the polar radius: over a pole the run would refuse it."""
    target_radius = 39990.0 + EARTH_EQUATORIAL_RADIUS_KM
    n = math.sqrt(EARTH_MU_KM3_S2 / target_radius**3) * 86400 / (2 * math.pi)
    assert tle_orbit_altitude_problem(line2("0000000", n)).startswith(
        "Orbit apogee is about 40,01"
    )


def test_a_decayed_orbit_is_refused():
    assert tle_orbit_altitude_problem(line2("0000100", 17.5)) == (
        "Orbit perigee is below the Earth's surface (about -111 km)."
    )


@pytest.mark.parametrize(
    "text",
    [line2("0000000", 0.0), ISS[:52] + "-1.00000000" + ISS[63:]],
    ids=["zero-mean-motion", "negative-mean-motion"],
)
def test_an_orbit_that_is_not_closed_is_refused(text):
    assert tle_orbit_altitude_problem(text).startswith("Orbit is not a closed orbit")


@pytest.mark.parametrize(
    "text",
    [ISS[:26] + "00a6317" + ISS[33:], ISS[:52] + "15.4955984x" + ISS[63:], "2 25544"],
    ids=["eccentricity", "mean-motion", "short-line"],
)
def test_values_that_are_not_numbers_are_refused(text):
    assert (
        tle_orbit_altitude_problem(text)
        == "Eccentricity or mean motion on line 2 is not a number."
    )
