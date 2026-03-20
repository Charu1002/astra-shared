#!/usr/bin/env python3
"""
config_constellation.py

Configuration constants for the Constellation engine (astra-constellation-engine).
Covers GEO orbital mechanics, N2YO category mappings, and CelesTrak group keys.

Note: orbit_propagation.py currently defines _GEO_ALTITUDE_KM and _GEO_MEAN_MOTION
as local module-level constants (prefixed with _). When migrating to the split
architecture, those local constants should be replaced with imports from this file.
"""

from __future__ import annotations

# =============================================================================
# GEO / IGSO Orbital Constants
# =============================================================================

GEO_ALTITUDE_KM = 35786.0        # Standard geostationary altitude (km)
GEO_MEAN_MOTION = 1.0027379093   # Sidereal day in rev/day (23h 56m 4s)

# =============================================================================
# N2YO Category ID Mappings
# =============================================================================

CONSTELLATION_NAMES: dict[int, str] = {
    52: "Starlink",
    53: "OneWeb",
}


def get_constellation_name(category_id: int) -> str:
    """Get human-readable constellation name from N2YO category ID."""
    return CONSTELLATION_NAMES.get(category_id, f"Category {category_id}")


# =============================================================================
# CelesTrak TLE Group Keys
# Used by celestrak_api.py to select the correct TLE catalogue endpoint.
# =============================================================================

GEO_CELESTRAK_GROUPS: dict[str, str] = {
    "geo": "Active Geosynchronous",
    "intelsat": "Intelsat",
    "ses": "SES",
    "eutelsat": "Eutelsat",
    "telesat": "Telesat",
}

# =============================================================================
# N2YO Token — injected via environment variable, not stored in code
# =============================================================================
# In the current monolith, n2yo_api.py imports get_n2yo_token() from settings.py
# (a UI module). After the split, the Constellation engine reads the token
# directly from the environment — no dependency on settings.py.
#
# Usage in n2yo_api.py after migration:
#   import os
#   N2YO_TOKEN = os.environ.get("N2YO_TOKEN", "")
# =============================================================================
