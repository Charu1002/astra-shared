#!/usr/bin/env python3
"""
config_ui.py

Configuration constants for the UI service (astra-ui-app).
Covers server settings, form defaults, grid limits, project management,
country/state presets, and GEO presets used in the web interface.

Shared fallbacks: DEFAULT_EIRP_DBW and DEFAULT_RX_GAIN_DBI are also
defined in config_radio.py. The UI uses them to pre-populate form fields.
If the user submits the form without changing them, the Radio engine will
receive explicit values and apply its own fallbacks only if values are missing.
"""

from __future__ import annotations

import os
from pathlib import Path

# =============================================================================
# Server Configuration
# =============================================================================

PORT = int(os.environ.get("PORT", 8000))

# =============================================================================
# Coverage Grid Limits
# =============================================================================

MAX_GRID_POINTS = int(os.environ.get("MAX_GRID_POINTS", 100000))
MAX_TIMESTEPS = int(os.environ.get("MAX_TIMESTEPS", 10000))
MAX_TOTAL_ROWS = int(os.environ.get("MAX_TOTAL_ROWS", 100_000_000))

# =============================================================================
# Coverage Form Defaults
# =============================================================================

DEFAULT_REFRESH = 15  # Live mode polling interval (seconds)
DEFAULT_COVERAGE_DURATION_H = 1.0  # Default simulation duration (hours)
DEFAULT_COVERAGE_STEP_S = 60  # Default simulation timestep (seconds)

# RF form field defaults — also defined in config_radio.py as engine fallbacks
DEFAULT_EIRP_DBW = 70.0  # EIRP = TX Power + TX Gain (40 + 30)
DEFAULT_RX_GAIN_DBI = 0.0  # Isotropic receiver by default

# Atmospheric model form defaults
DEFAULT_ATMOSPHERIC_LOSS_ENABLED = False
DEFAULT_AVAILABILITY_PERCENT = 99.0

# =============================================================================
# Project Import / Export
# =============================================================================

IMPORT_CONFIG_MAX_BYTES = 200 * 1024  # 200 KB max project config upload
# veeresh (2026-09-30): /import_project also accepts a .zip bundle (config.json
# + polygon .geojson files, matching what the Project Manager's Download ZIP
# produces). Download lets a user pick ANY top-level project file though (a
# CSV, replay.json, ...), and a real coverage run's CSV alone can be hundreds
# of MB -- so the zip as a whole is NOT size-capped (Flask's own app-wide
# MAX_CONTENT_LENGTH already bounds the absolute request size regardless).
# What IS capped is the content /import_project actually reads: config.json
# plus every *.geojson member, summed by their uncompressed size, checked
# after listing the zip's entries and before decompressing anything -- a
# bundled CSV/etc. the import ignores never counts against it.
IMPORT_PROJECT_ZIP_MAX_ENTRIES = 200  # guards against a zip-bomb-style entry flood
IMPORT_PROJECT_ZIP_CONTENT_MAX_BYTES = 20 * 1024 * 1024  # 20 MB max config.json + geojson content
PROJECT_DOWNLOAD_BLACKLIST: list[str] = [
    "LastRunConfig.json",  # Last run snapshot (diagnostic only)
]

# =============================================================================
# WorldCover Directory (UI uses this path to pass to Radio in current monolith)
# In the split architecture this moves to config_radio.py / env var only.
# =============================================================================

WORLDCOVER_DIR = Path(os.environ.get("WORLDCOVER_DIR", str(Path(__file__).parent / "data/worldcover")))

# =============================================================================
# GEO / IGSO Satellite Configuration
# =============================================================================

GEO_ALTITUDE_KM = 35786.0  # Standard geostationary altitude (km)

# GEO constellation presets for the UI form dropdown
GEO_PRESETS: dict[str, dict] = {
    "india_insat": {
        "name": "INSAT/GSAT (India)",
        "description": "Indian National Satellite System",
        "satellites": [
            {"lon": 55.0, "inc": 0.0, "name": "INSAT-3DR"},
            {"lon": 74.0, "inc": 0.0, "name": "INSAT-3D"},
            {"lon": 82.0, "inc": 0.0, "name": "GSAT-15"},
            {"lon": 83.0, "inc": 0.0, "name": "INSAT-4A"},
            {"lon": 93.5, "inc": 0.0, "name": "INSAT-4CR"},
        ],
    },
    "global_3sat": {
        "name": "Global 3-Satellite",
        "description": "Three satellites for near-global coverage",
        "satellites": [
            {"lon": 0.0, "inc": 0.0, "name": "GEO-Atlantic"},
            {"lon": 120.0, "inc": 0.0, "name": "GEO-Pacific-West"},
            {"lon": -120.0, "inc": 0.0, "name": "GEO-Pacific-East"},
        ],
    },
}

# CelesTrak group keys for live GEO TLE fetching
GEO_CELESTRAK_GROUPS: dict[str, str] = {
    "geo": "Active Geosynchronous",
    "intelsat": "Intelsat",
    "ses": "SES",
    "eutelsat": "Eutelsat",
    "telesat": "Telesat",
}

# =============================================================================
# Constellation Display Names (UI labels for N2YO category IDs)
# =============================================================================

CONSTELLATION_NAMES: dict[int, str] = {
    52: "Starlink",
    53: "OneWeb",
    15: "Iridium",
    20: "GPS",
    21: "GLONASS",
    22: "Galileo",
    100: "GEO (All Active)",
    101: "Intelsat",
    102: "SES",
    103: "Eutelsat",
    104: "Telesat",
    3: "Weather",
    18: "Amateur",
}


def get_constellation_name(category_id: int) -> str:
    """Get human-readable constellation name from N2YO category ID."""
    return CONSTELLATION_NAMES.get(category_id, f"Category {category_id}")


# =============================================================================
# Country Presets
# =============================================================================

COUNTRY_PRESETS: dict[str, dict] = {
    "japan": {
        "lat": 36.2,
        "lon": 138.2,
        "radius_km": 1500,
        "step_km": 25,
    },
    "india": {
        "lat": 20.5937,
        "lon": 78.9629,
        "radius_km": 1500,
        "step_km": 25,
    },
    "usa": {
        "lat": 39.8283,
        "lon": -98.5795,
        "radius_km": 2500,
        "step_km": 50,
    },
    "chile": {
        "lat": -35.6751,
        "lon": -71.5430,
        "radius_km": 2200,
        "step_km": 25,
    },
    "indonesia": {
        "lat": -0.7893,
        "lon": 113.9213,
        "radius_km": 2600,
        "step_km": 25,
    },
    "philippines": {
        "lat": 12.8797,
        "lon": 121.7740,
        "radius_km": 950,
        "step_km": 25,
    },
    "brazil": {
        "lat": -14.2350,
        "lon": -51.9253,
        "radius_km": 2700,
        "step_km": 25,
    },
}

# =============================================================================
# City Presets
# =============================================================================

CITY_PRESET_GROUPS: list[dict] = [
    {
        "key": "india",
        "label": "India",
        "options": [
            {"value": "india/delhi_ncr", "label": "Delhi NCR"},
            {"value": "india/mumbai", "label": "Mumbai"},
            {"value": "india/bengaluru", "label": "Bengaluru"},
            {"value": "india/chennai", "label": "Chennai"},
            {"value": "india/hyderabad", "label": "Hyderabad"},
            {"value": "india/kolkata", "label": "Kolkata"},
            {"value": "india/pune", "label": "Pune"},
            {"value": "india/ahmedabad", "label": "Ahmedabad"},
            {"value": "india/jaipur", "label": "Jaipur"},
            {"value": "india/lucknow", "label": "Lucknow"},
            {"value": "india/kochi", "label": "Kochi"},
            {"value": "india/chandigarh", "label": "Chandigarh"},
        ],
    },
    {
        "key": "usa",
        "label": "United States",
        "options": [
            {"value": "usa/new_york", "label": "New York"},
            {"value": "usa/los_angeles", "label": "Los Angeles"},
            {"value": "usa/chicago", "label": "Chicago"},
            {"value": "usa/houston", "label": "Houston"},
            {"value": "usa/dallas_fort_worth", "label": "Dallas-Fort Worth"},
            {"value": "usa/san_francisco_bay", "label": "San Francisco Bay"},
            {"value": "usa/washington_dc", "label": "Washington DC"},
            {"value": "usa/seattle", "label": "Seattle"},
            {"value": "usa/miami", "label": "Miami"},
            {"value": "usa/atlanta", "label": "Atlanta"},
            {"value": "usa/boston", "label": "Boston"},
            {"value": "usa/denver", "label": "Denver"},
        ],
    },
    {
        "key": "japan",
        "label": "Japan",
        "options": [
            {"value": "japan/tokyo", "label": "Tokyo"},
            {"value": "japan/osaka", "label": "Osaka"},
            {"value": "japan/Nagoya_city", "label": "Nagoya"},
            {"value": "japan/Fukuoka_city", "label": "Fukuoka"},
            {"value": "japan/Sapporo_city", "label": "Sapporo"},
        ],
    },
    {
        "key": "europe",
        "label": "Europe",
        "options": [
            {"value": "europe/london", "label": "London"},
            {"value": "europe/paris", "label": "Paris"},
            {"value": "europe/berlin", "label": "Berlin"},
            {"value": "europe/madrid", "label": "Madrid"},
            {"value": "europe/rome", "label": "Rome"},
            {"value": "europe/amsterdam", "label": "Amsterdam"},
            {"value": "europe/munich", "label": "Munich"},
            {"value": "europe/milan", "label": "Milan"},
            {"value": "europe/warsaw", "label": "Warsaw"},
            {"value": "europe/stockholm", "label": "Stockholm"},
        ],
    },
    {
        "key": "asia",
        "label": "Asia",
        "options": [
            {"value": "asia/Singapore", "label": "Singapore"},
            {"value": "asia/seoul", "label": "Seoul"},
            {"value": "asia/dubai", "label": "Dubai"},
            {"value": "asia/riyadh", "label": "Riyadh"},
            {"value": "asia/jakarta", "label": "Jakarta"},
            {"value": "asia/bangkok", "label": "Bangkok"},
            {"value": "asia/kuala_lumpur", "label": "Kuala Lumpur"},
            {"value": "asia/manila", "label": "Manila"},
            {"value": "asia/sydney", "label": "Sydney"},
        ],
    },
    {
        "key": "americas",
        "label": "Americas",
        "options": [
            {"value": "americas/santiago", "label": "Santiago"},
        ],
    },
]

CITY_PRESETS: dict[str, dict] = {
    option["value"]: {"name": option["label"], "group": group["key"], "group_label": group["label"]}
    for group in CITY_PRESET_GROUPS
    for option in group["options"]
}

# =============================================================================
# Indian States and Union Territories Presets
# =============================================================================

INDIA_STATES: dict[str, dict] = {
    # States (28)
    "andhra_pradesh": {"name": "Andhra Pradesh", "lat": 15.9129, "lon": 79.7400, "radius_km": 400, "step_km": 15},
    "arunachal_pradesh": {"name": "Arunachal Pradesh", "lat": 28.2180, "lon": 94.7278, "radius_km": 300, "step_km": 12},
    "assam": {"name": "Assam", "lat": 26.2006, "lon": 92.9376, "radius_km": 350, "step_km": 12},
    "bihar": {"name": "Bihar", "lat": 25.0961, "lon": 85.3131, "radius_km": 300, "step_km": 12},
    "chhattisgarh": {"name": "Chhattisgarh", "lat": 21.2787, "lon": 81.8661, "radius_km": 350, "step_km": 15},
    "goa": {"name": "Goa", "lat": 15.2993, "lon": 74.1240, "radius_km": 60, "step_km": 3},
    "gujarat": {"name": "Gujarat", "lat": 22.2587, "lon": 71.1924, "radius_km": 450, "step_km": 18},
    "haryana": {"name": "Haryana", "lat": 29.0588, "lon": 76.0856, "radius_km": 200, "step_km": 8},
    "himachal_pradesh": {"name": "Himachal Pradesh", "lat": 31.1048, "lon": 77.1734, "radius_km": 200, "step_km": 8},
    "jharkhand": {"name": "Jharkhand", "lat": 23.6102, "lon": 85.2799, "radius_km": 250, "step_km": 10},
    "karnataka": {"name": "Karnataka", "lat": 15.3173, "lon": 75.7139, "radius_km": 400, "step_km": 15},
    "kerala": {"name": "Kerala", "lat": 10.8505, "lon": 76.2711, "radius_km": 300, "step_km": 10},
    "madhya_pradesh": {"name": "Madhya Pradesh", "lat": 22.9734, "lon": 78.6569, "radius_km": 500, "step_km": 20},
    "maharashtra": {"name": "Maharashtra", "lat": 19.7515, "lon": 75.7139, "radius_km": 500, "step_km": 20},
    "manipur": {"name": "Manipur", "lat": 24.6637, "lon": 93.9063, "radius_km": 120, "step_km": 5},
    "meghalaya": {"name": "Meghalaya", "lat": 25.4670, "lon": 91.3662, "radius_km": 150, "step_km": 6},
    "mizoram": {"name": "Mizoram", "lat": 23.1645, "lon": 92.9376, "radius_km": 150, "step_km": 6},
    "nagaland": {"name": "Nagaland", "lat": 26.1584, "lon": 94.5624, "radius_km": 120, "step_km": 5},
    "odisha": {"name": "Odisha", "lat": 20.9517, "lon": 85.0985, "radius_km": 350, "step_km": 15},
    "punjab": {"name": "Punjab", "lat": 31.1471, "lon": 75.3412, "radius_km": 200, "step_km": 8},
    "rajasthan": {"name": "Rajasthan", "lat": 27.0238, "lon": 74.2179, "radius_km": 550, "step_km": 22},
    "sikkim": {"name": "Sikkim", "lat": 27.5330, "lon": 88.5122, "radius_km": 80, "step_km": 4},
    "tamil_nadu": {"name": "Tamil Nadu", "lat": 11.1271, "lon": 78.6569, "radius_km": 400, "step_km": 15},
    "telangana": {"name": "Telangana", "lat": 18.1124, "lon": 79.0193, "radius_km": 300, "step_km": 12},
    "tripura": {"name": "Tripura", "lat": 23.9408, "lon": 91.9882, "radius_km": 100, "step_km": 4},
    "uttar_pradesh": {"name": "Uttar Pradesh", "lat": 26.8467, "lon": 80.9462, "radius_km": 500, "step_km": 20},
    "uttarakhand": {"name": "Uttarakhand", "lat": 30.0668, "lon": 79.0193, "radius_km": 200, "step_km": 8},
    "west_bengal": {"name": "West Bengal", "lat": 22.9868, "lon": 87.8550, "radius_km": 350, "step_km": 15},
    # Union Territories (8)
    "andaman_and_nicobar_islands": {
        "name": "Andaman and Nicobar Islands",
        "lat": 11.7401,
        "lon": 92.6586,
        "radius_km": 400,
        "step_km": 15,
    },
    "chandigarh": {"name": "Chandigarh", "lat": 30.7333, "lon": 76.7794, "radius_km": 30, "step_km": 2},
    "dadra_nagar_haveli_daman_diu": {
        "name": "Dadra & Nagar Haveli and Daman & Diu",
        "lat": 20.1809,
        "lon": 73.0169,
        "radius_km": 80,
        "step_km": 4,
    },
    "delhi": {"name": "Delhi", "lat": 28.7041, "lon": 77.1025, "radius_km": 50, "step_km": 3},
    "jammu_and_kashmir": {"name": "Jammu and Kashmir", "lat": 33.7782, "lon": 76.5762, "radius_km": 300, "step_km": 12},
    "ladakh": {"name": "Ladakh", "lat": 34.1526, "lon": 77.5771, "radius_km": 350, "step_km": 15},
    "lakshadweep": {"name": "Lakshadweep", "lat": 10.5667, "lon": 72.6417, "radius_km": 200, "step_km": 8},
    "puducherry": {"name": "Puducherry", "lat": 11.9416, "lon": 79.8083, "radius_km": 40, "step_km": 2},
}

# =============================================================================
# US States Presets
# =============================================================================

USA_STATES: dict[str, dict] = {
    "alabama": {"name": "Alabama", "lat": 32.806671, "lon": -86.791130, "radius_km": 200, "step_km": 8},
    "alaska": {"name": "Alaska", "lat": 61.370716, "lon": -152.404419, "radius_km": 2400, "step_km": 100},
    "arizona": {"name": "Arizona", "lat": 33.729759, "lon": -111.431221, "radius_km": 600, "step_km": 24},
    "arkansas": {"name": "Arkansas", "lat": 34.969704, "lon": -92.373123, "radius_km": 250, "step_km": 10},
    "california": {"name": "California", "lat": 36.116203, "lon": -119.681564, "radius_km": 650, "step_km": 26},
    "colorado": {"name": "Colorado", "lat": 39.059811, "lon": -105.311104, "radius_km": 700, "step_km": 28},
    "connecticut": {"name": "Connecticut", "lat": 41.597782, "lon": -72.755371, "radius_km": 80, "step_km": 3},
    "delaware": {"name": "Delaware", "lat": 39.318523, "lon": -75.507141, "radius_km": 30, "step_km": 2},
    "florida": {"name": "Florida", "lat": 27.766279, "lon": -81.686783, "radius_km": 500, "step_km": 20},
    "georgia": {"name": "Georgia", "lat": 33.040619, "lon": -83.643074, "radius_km": 350, "step_km": 15},
    "hawaii": {"name": "Hawaii", "lat": 21.094318, "lon": -157.498337, "radius_km": 200, "step_km": 8},
    "idaho": {"name": "Idaho", "lat": 44.240459, "lon": -114.478828, "radius_km": 600, "step_km": 24},
    "illinois": {"name": "Illinois", "lat": 40.349457, "lon": -88.986137, "radius_km": 350, "step_km": 15},
    "indiana": {"name": "Indiana", "lat": 39.849426, "lon": -86.258278, "radius_km": 250, "step_km": 10},
    "iowa": {"name": "Iowa", "lat": 42.011539, "lon": -93.210526, "radius_km": 300, "step_km": 12},
    "kansas": {"name": "Kansas", "lat": 38.526600, "lon": -96.726486, "radius_km": 500, "step_km": 20},
    "kentucky": {"name": "Kentucky", "lat": 37.668140, "lon": -84.670067, "radius_km": 250, "step_km": 10},
    "louisiana": {"name": "Louisiana", "lat": 31.169546, "lon": -91.867805, "radius_km": 250, "step_km": 10},
    "maine": {"name": "Maine", "lat": 44.693947, "lon": -69.381927, "radius_km": 200, "step_km": 8},
    "maryland": {"name": "Maryland", "lat": 39.063946, "lon": -76.802101, "radius_km": 150, "step_km": 6},
    "massachusetts": {"name": "Massachusetts", "lat": 42.230171, "lon": -71.530106, "radius_km": 120, "step_km": 5},
    "michigan": {"name": "Michigan", "lat": 43.326618, "lon": -84.536095, "radius_km": 450, "step_km": 18},
    "minnesota": {"name": "Minnesota", "lat": 45.694454, "lon": -93.900192, "radius_km": 500, "step_km": 20},
    "mississippi": {"name": "Mississippi", "lat": 32.741646, "lon": -89.678696, "radius_km": 250, "step_km": 10},
    "missouri": {"name": "Missouri", "lat": 38.456085, "lon": -92.288368, "radius_km": 450, "step_km": 18},
    "montana": {"name": "Montana", "lat": 46.921925, "lon": -110.454353, "radius_km": 900, "step_km": 36},
    "nebraska": {"name": "Nebraska", "lat": 41.125370, "lon": -98.268082, "radius_km": 500, "step_km": 20},
    "nevada": {"name": "Nevada", "lat": 38.313515, "lon": -117.055374, "radius_km": 700, "step_km": 28},
    "new_hampshire": {"name": "New Hampshire", "lat": 43.452492, "lon": -71.563896, "radius_km": 120, "step_km": 5},
    "new_jersey": {"name": "New Jersey", "lat": 40.298904, "lon": -74.521011, "radius_km": 120, "step_km": 5},
    "new_mexico": {"name": "New Mexico", "lat": 34.840515, "lon": -106.248482, "radius_km": 800, "step_km": 32},
    "new_york": {"name": "New York", "lat": 42.165726, "lon": -74.948051, "radius_km": 450, "step_km": 18},
    "north_carolina": {"name": "North Carolina", "lat": 35.630066, "lon": -79.806419, "radius_km": 350, "step_km": 15},
    "north_dakota": {"name": "North Dakota", "lat": 47.528912, "lon": -99.784012, "radius_km": 400, "step_km": 16},
    "ohio": {"name": "Ohio", "lat": 40.388783, "lon": -82.764915, "radius_km": 300, "step_km": 12},
    "oklahoma": {"name": "Oklahoma", "lat": 35.565342, "lon": -96.928917, "radius_km": 400, "step_km": 16},
    "oregon": {"name": "Oregon", "lat": 44.572021, "lon": -122.070938, "radius_km": 700, "step_km": 28},
    "pennsylvania": {"name": "Pennsylvania", "lat": 40.590752, "lon": -77.209755, "radius_km": 350, "step_km": 15},
    "rhode_island": {"name": "Rhode Island", "lat": 41.680893, "lon": -71.511780, "radius_km": 50, "step_km": 2},
    "south_carolina": {"name": "South Carolina", "lat": 33.856892, "lon": -80.945007, "radius_km": 250, "step_km": 10},
    "south_dakota": {"name": "South Dakota", "lat": 44.299782, "lon": -99.438828, "radius_km": 600, "step_km": 24},
    "tennessee": {"name": "Tennessee", "lat": 35.747845, "lon": -86.692345, "radius_km": 350, "step_km": 15},
    "texas": {"name": "Texas", "lat": 31.054487, "lon": -97.563461, "radius_km": 950, "step_km": 38},
    "utah": {"name": "Utah", "lat": 40.150032, "lon": -111.862434, "radius_km": 600, "step_km": 24},
    "vermont": {"name": "Vermont", "lat": 44.045876, "lon": -72.710686, "radius_km": 80, "step_km": 3},
    "virginia": {"name": "Virginia", "lat": 37.769337, "lon": -78.169968, "radius_km": 350, "step_km": 15},
    "washington": {"name": "Washington", "lat": 47.400902, "lon": -121.490494, "radius_km": 450, "step_km": 18},
    "west_virginia": {"name": "West Virginia", "lat": 38.491226, "lon": -80.954453, "radius_km": 150, "step_km": 6},
    "wisconsin": {"name": "Wisconsin", "lat": 44.268543, "lon": -89.616508, "radius_km": 400, "step_km": 16},
    "wyoming": {"name": "Wyoming", "lat": 42.755966, "lon": -107.302490, "radius_km": 600, "step_km": 24},
}
