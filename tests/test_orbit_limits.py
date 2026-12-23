"""Constellation issue #22: the orbit check that TLE validation shares with
the coverage run's 0 to 40,000 km altitude limit."""

import datetime as dt
import math

import pytest

from astra_shared.orbit_limits import (
    EARTH_EQUATORIAL_RADIUS_KM,
    EARTH_MU_KM3_S2,
    EARTH_POLAR_RADIUS_KM,
    MAX_SATELLITE_ALTITUDE_KM,
    altitude_km_text,
    satellite_altitude_refusal,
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


def _mean_motion(text: str) -> str:
    """ISS line 2 with an 11-character mean motion field."""
    return ISS[:52] + text.ljust(11) + ISS[63:]


@pytest.mark.parametrize("text", ["1.0e-200", "1e-320"], ids=["1e-200", "1e-320"])
def test_a_mean_motion_whose_square_is_zero_is_not_a_closed_orbit(text):
    """Review P3-4: it raised ZeroDivisionError, and the engine route gave 500."""
    with pytest.raises(ValueError, match="not a closed orbit"):
        tle_orbit_altitudes_km(_mean_motion(text))
    assert tle_orbit_altitude_problem(_mean_motion(text)).startswith(
        "Orbit is not a closed orbit"
    )


def test_a_tiny_mean_motion_shows_no_long_number():
    """Review P3-4: 1.0e-100 showed a 72-digit apogee."""
    assert tle_orbit_altitude_problem(_mean_motion("1.0e-100")) == (
        "Orbit apogee is more than 1,000,000 km. The maximum is 40,000 km."
    )


@pytest.mark.parametrize(
    ("altitude", "text"),
    [
        (40000.4, "40,001"),
        (40000.5, "40,001"),
        (40000.0, "40,000"),
        (39999.6, "40,000"),
        (40001.4, "40,001"),
        (100137.2, "100,137"),
        (-0.3, "0"),
        (0.0, "0"),
        (-111.4, "-111"),
        (0.4, "0"),
    ],
)
def test_altitude_text_never_reads_as_within_the_limit_when_it_is_not(altitude, text):
    """Review P3-2: above the maximum the text is never the maximum or less."""
    assert altitude_km_text(altitude) == text


def test_an_apogee_a_fraction_above_the_limit_is_not_shown_as_the_limit():
    """Review P3-2: an apogee of 40,000.3 km read "about 40,000 km. The maximum is 40,000 km"."""
    target_radius = 40000.3 + EARTH_POLAR_RADIUS_KM
    n = math.sqrt(EARTH_MU_KM3_S2 / target_radius**3) * 86400 / (2 * math.pi)
    text = line2("0000000", n)
    _perigee, apogee = tle_orbit_altitudes_km(text)
    assert MAX_SATELLITE_ALTITUDE_KM < apogee < MAX_SATELLITE_ALTITUDE_KM + 0.5
    assert tle_orbit_altitude_problem(text) == (
        "Orbit apogee is about 40,001 km. The maximum is 40,000 km."
    )


@pytest.mark.parametrize(
    ("step", "text"),
    [
        (dt.datetime(2026, 12, 17), "2026-12-17T00:00:00Z"),
        (
            dt.datetime(
                2026,
                12,
                17,
                5,
                30,
                tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)),
            ),
            "2026-12-17T00:00:00Z",
        ),
        ("2026-12-17T00:00:00+00:00", "2026-12-17T00:00:00Z"),
        ("2026-12-17T00:00:00Z", "2026-12-17T00:00:00Z"),
        (None, None),
    ],
)
def test_time_step_text_is_utc(step, text):
    from astra_shared.orbit_limits import utc_time_step_text

    assert utc_time_step_text(step) == text


def test_the_run_refusal_names_satellite_altitude_time_step_and_limit():
    """SQ-107: the run's backstop message."""
    assert satellite_altitude_refusal(
        "25989", 91491.3, "2026-12-17T00:00:00+00:00", name="XMM-NEWTON"
    ) == (
        "Satellite 'XMM-NEWTON' (25989) is at about 91,491 km at time step 2026-12-17T00:00:00Z. "
        "The maximum is 40,000 km."
    )


def test_the_run_refusal_without_a_name_or_a_time_step():
    assert satellite_altitude_refusal("SAT-7", 40000.4) == (
        "Satellite 'SAT-7' is at about 40,001 km at an unknown time step. The maximum is 40,000 km."
    )


@pytest.mark.parametrize("altitude", [0.0, -12.0])
def test_the_run_refusal_at_or_below_the_surface(altitude):
    assert satellite_altitude_refusal(
        "SAT-1", altitude, dt.datetime(2026, 12, 17), name="DECAYED"
    ) == (
        f"Satellite 'DECAYED' (SAT-1) is at about {altitude_km_text(altitude)} km at time step "
        "2026-12-17T00:00:00Z, at or below the Earth's surface."
    )


@pytest.mark.parametrize("altitude", [0.001, 550.0, 40000.0])
def test_no_refusal_within_the_limit(altitude):
    assert satellite_altitude_refusal("SAT-1", altitude) is None
