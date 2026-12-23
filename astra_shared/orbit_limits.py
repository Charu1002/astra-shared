"""Satellite altitude limits shared by TLE validation and the coverage run.

Constellation issue #22: TLE validation accepted an orbit above 40,000 km that
the coverage run then refused. Both now use MAX_SATELLITE_ALTITUDE_KM, and
validation checks a TLE's orbit with tle_orbit_altitude_problem().

The run checks the geodetic altitude of each propagated position: 0 km is
refused, MAX_SATELLITE_ALTITUDE_KM is the highest it accepts. For one distance
from the Earth's centre that altitude is highest over a pole and lowest over
the equator, so validation measures the apogee from the polar radius and the
perigee from the equatorial radius.

Validation and the run can still disagree by a few km near the limit, both
ways, so the run's check stays the backstop (SQ-107):
- Validation uses the TLE's mean orbit, but the run checks the SGP4 position,
  which can rise a few km above the mean apogee. A polar circular TLE with a
  mean apogee of 39,999 km passes validation; SGP4 reaches about 40,006 km and
  the run refuses it.
- Validation always measures the apogee from the polar radius. An orbit whose
  apogee falls near the equator can stay up to about 21 km lower in the run,
  so validation can refuse a TLE the run would accept.
Only a TLE within a few tens of km of the limit is affected.
"""

from __future__ import annotations

import datetime as _dt
import math

MAX_SATELLITE_ALTITUDE_KM = 40000.0

# Above this the apogee is shown as "more than 1,000,000 km": a hand-made, tiny
# mean motion would otherwise show a number with tens of digits.
_LARGEST_SHOWN_ALTITUDE_KM = 1_000_000.0

# WGS-84 radii and the Earth's gravitational parameter, in km.
EARTH_EQUATORIAL_RADIUS_KM = 6378.137
EARTH_POLAR_RADIUS_KM = 6356.7523
EARTH_MU_KM3_S2 = 398600.4418


def altitude_km_text(altitude_km: float) -> str:
    """An altitude in whole km for a message, such as "100,137".

    Above MAX_SATELLITE_ALTITUDE_KM it never reads as the maximum or less:
    40,000.4 km is shown as "40,001", not "40,000", next to "The maximum is
    40,000 km". At or below 0 km it never reads as above 0 (no "-0" either)."""
    shown = round(altitude_km)
    if altitude_km > MAX_SATELLITE_ALTITUDE_KM and shown <= MAX_SATELLITE_ALTITUDE_KM:
        shown = math.floor(MAX_SATELLITE_ALTITUDE_KM) + 1
    if altitude_km <= 0.0 and shown >= 0:
        shown = 0
    return f"{shown:,}"


def utc_time_step_text(time_step: _dt.datetime | str | None) -> str | None:
    """A run time step as UTC, such as "2026-12-17T00:00:00Z", or None when
    there is none. A naive datetime is taken as UTC; a string that is not an
    ISO time is returned as it is."""
    if isinstance(time_step, str):
        try:
            time_step = _dt.datetime.fromisoformat(time_step.strip())
        except ValueError:
            return time_step.strip() or None
    if not isinstance(time_step, _dt.datetime):
        return None
    if time_step.tzinfo is None:
        time_step = time_step.replace(tzinfo=_dt.UTC)
    return time_step.astimezone(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def satellite_altitude_refusal(
    sat_id: object,
    altitude_km: float,
    time_step: _dt.datetime | str | None = None,
    name: object = None,
) -> str | None:
    """The run's message for a satellite position outside 0 km to
    MAX_SATELLITE_ALTITUDE_KM, or None when it is within.

    SQ-107: the run keeps its check as a backstop, and its message names the
    satellite, its altitude, the time step and the limit. The Coverage run,
    the Footprint run and the CLI use this one text."""
    if 0.0 < altitude_km <= MAX_SATELLITE_ALTITUDE_KM:
        return None
    sat_id = str(sat_id if sat_id is not None else "").strip()
    name = str(name if name is not None else "").strip()
    label = (
        f"Satellite {name!r} ({sat_id})"
        if name and name != sat_id
        else f"Satellite {sat_id!r}"
    )
    step = utc_time_step_text(time_step)
    at = f"at time step {step}" if step else "at an unknown time step"
    where = f"{label} is at about {altitude_km_text(altitude_km)} km {at}"
    if altitude_km <= 0.0:
        return f"{where}, at or below the Earth's surface."
    return f"{where}. The maximum is {MAX_SATELLITE_ALTITUDE_KM:,.0f} km."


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
    try:
        semi_major_axis_km = (EARTH_MU_KM3_S2 / (n_rad_s * n_rad_s)) ** (1.0 / 3.0)
    except (ZeroDivisionError, OverflowError):
        # A hand-made mean motion so small that its square is 0 (1.0e-200).
        raise ValueError("not a closed orbit") from None
    if not math.isfinite(semi_major_axis_km):
        raise ValueError("not a closed orbit")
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
    limit = f"The maximum is {MAX_SATELLITE_ALTITUDE_KM:,.0f} km."
    if apogee > _LARGEST_SHOWN_ALTITUDE_KM:
        return (
            f"Orbit apogee is more than {_LARGEST_SHOWN_ALTITUDE_KM:,.0f} km. {limit}"
        )
    if apogee > MAX_SATELLITE_ALTITUDE_KM:
        return f"Orbit apogee is about {altitude_km_text(apogee)} km. {limit}"
    if perigee <= 0.0:
        return f"Orbit perigee is below the Earth's surface (about {altitude_km_text(perigee)} km)."
    return None
