"""Satellite altitude limits shared by TLE validation and the coverage run.

Constellation issue #22: TLE validation accepted an orbit above 40,000 km that
the coverage run then refused. Both now use MAX_SATELLITE_ALTITUDE_KM, and
validation checks a TLE's orbit with tle_orbit_altitude_problem().

The run checks the geodetic altitude of each propagated position: 0 km is
refused, MAX_SATELLITE_ALTITUDE_KM is the highest it accepts. For one distance
from the Earth's centre that altitude is highest over a pole and lowest over
the equator, so validation measures the apogee from the polar radius and the
perigee from the equatorial radius. A TLE that passes can then not fail the
run's check at either end, wherever its apogee or perigee falls.
"""

from __future__ import annotations

import math

MAX_SATELLITE_ALTITUDE_KM = 40000.0

# WGS-84 radii and the Earth's gravitational parameter, in km.
EARTH_EQUATORIAL_RADIUS_KM = 6378.137
EARTH_POLAR_RADIUS_KM = 6356.7523
EARTH_MU_KM3_S2 = 398600.4418


def tle_orbit_altitudes_km(line2: str) -> tuple[float, float]:
    """(perigee, apogee) altitude in km of a TLE's mean orbit, measured as the
    run's check does at its two worst cases: perigee from the equatorial
    radius, apogee from the polar radius.

    Raises ValueError when line 2's eccentricity or mean motion is not a
    number, or the orbit is not closed (eccentricity 1 or more, mean motion
    0 or less)."""
    line2 = str(line2 or "")
    eccentricity = float("0." + line2[26:33].strip())
    mean_motion = float(line2[52:63])
    if (
        not math.isfinite(mean_motion)
        or mean_motion <= 0.0
        or not 0.0 <= eccentricity < 1.0
    ):
        raise ValueError("not a closed orbit")
    n_rad_s = mean_motion * 2.0 * math.pi / 86400.0
    semi_major_axis_km = (EARTH_MU_KM3_S2 / (n_rad_s * n_rad_s)) ** (1.0 / 3.0)
    perigee = semi_major_axis_km * (1.0 - eccentricity) - EARTH_EQUATORIAL_RADIUS_KM
    apogee = semi_major_axis_km * (1.0 + eccentricity) - EARTH_POLAR_RADIUS_KM
    return perigee, apogee


def tle_orbit_altitude_problem(line2: str) -> str | None:
    """Why the coverage run would refuse this TLE's orbit, or None when it
    stays within 0 km to MAX_SATELLITE_ALTITUDE_KM."""
    try:
        perigee, apogee = tle_orbit_altitudes_km(line2)
    except ValueError as exc:
        if str(exc) == "not a closed orbit":
            return "Orbit is not a closed orbit (eccentricity must be below 1 and mean motion above 0)."
        return "Eccentricity or mean motion on line 2 is not a number."
    if apogee > MAX_SATELLITE_ALTITUDE_KM:
        return (
            f"Orbit apogee is about {apogee:,.0f} km. "
            f"The maximum is {MAX_SATELLITE_ALTITUDE_KM:,.0f} km."
        )
    if perigee <= 0.0:
        return f"Orbit perigee is below the Earth's surface (about {perigee:,.0f} km)."
    return None
