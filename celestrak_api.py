"""
Celestrak API Module for Live Satellite Tracking

Provides functions to fetch satellite TLEs from Celestrak.org.
Alternative to N2YO API - faster bulk downloads, no API key required.

Data Source: https://celestrak.org/NORAD/elements/
"""

import time
import urllib.error
import urllib.request
from typing import Callable, Optional

# API Configuration
CELESTRAK_BASE_URL = "https://celestrak.org/NORAD/elements/gp.php"

# Map N2YO category IDs to Celestrak GROUP names (for backward compatibility)
CATEGORY_TO_GROUP = {
    52: "starlink",
    53: "oneweb",
    20: "gps-ops",
    21: "glo-ops",
    22: "galileo",
    15: "iridium-NEXT",
    3: "weather",
    18: "amateur",
    # GEO satellite categories
    100: "geo",        # Active Geosynchronous (all GEO satellites)
    101: "intelsat",   # Intelsat
    102: "ses",        # SES
    103: "eutelsat",   # Eutelsat
    104: "telesat",    # Telesat
}

# Human-readable names for categories
CATEGORY_NAMES = {
    52: "Starlink",
    53: "OneWeb",
    20: "GPS",
    21: "GLONASS",
    22: "Galileo",
    15: "Iridium",
    3: "Weather",
    18: "Amateur",
    # GEO satellite categories
    100: "GEO (All Active)",
    101: "Intelsat",
    102: "SES",
    103: "Eutelsat",
    104: "Telesat",
}

# Cache configuration (longer TTL since Celestrak is more reliable)
_cache: dict = {}  # {cache_key: {"timestamp": float, "data": any}}
CACHE_TTL = 1800  # 30 minutes


def _get_cached(key: str) -> Optional[any]:
    """Get cached data if still valid."""
    if key in _cache:
        entry = _cache[key]
        if time.time() - entry["timestamp"] < CACHE_TTL:
            return entry["data"]
    return None


def _set_cached(key: str, data: any) -> None:
    """Store data in cache."""
    _cache[key] = {"timestamp": time.time(), "data": data}


def parse_tle_text(tle_text: str) -> list[dict]:
    """
    Parse Celestrak TLE text (3-line format) into list of dicts.

    Format:
        SATELLITE NAME
        1 NNNNNC NNNNNAAA NNNNN.NNNNNNNN +.NNNNNNNN +NNNNN-N +NNNNN-N N NNNNN
        2 NNNNN NNN.NNNN NNN.NNNN NNNNNNN NNN.NNNN NNN.NNNN NN.NNNNNNNNNNNNNN

    Args:
        tle_text: Raw TLE text from Celestrak

    Returns:
        List of dicts: [{norad_id, satname, line1, line2}, ...]
    """
    lines = tle_text.strip().split('\n')
    results = []

    i = 0
    while i + 2 <= len(lines):
        satname = lines[i].strip()
        line1 = lines[i + 1].strip() if i + 1 < len(lines) else ""
        line2 = lines[i + 2].strip() if i + 2 < len(lines) else ""

        # Validate TLE lines start correctly
        if not line1.startswith('1 ') or not line2.startswith('2 '):
            i += 1
            continue

        # Extract NORAD ID from line1 (columns 3-7)
        try:
            norad_id = int(line1[2:7])
        except ValueError:
            i += 1
            continue

        results.append({
            "norad_id": norad_id,
            "satname": satname,
            "line1": line1,
            "line2": line2,
        })

        i += 3

    return results


def get_constellation_tles(
    category_id: int,
    limit: int = 200,
    progress_callback: Optional[Callable[[str], None]] = None,
    **kwargs,  # Accept but ignore extra args for N2YO compatibility
) -> list[dict]:
    """
    Fetch TLEs from Celestrak for a constellation.

    Args:
        category_id: N2YO-compatible category ID (52=Starlink, 53=OneWeb, etc.)
        limit: Maximum satellites to return
        progress_callback: Optional progress callback

    Returns:
        List of dicts: [{norad_id, satname, line1, line2}, ...]
    """
    # Map category ID to Celestrak group name
    group_name = CATEGORY_TO_GROUP.get(category_id)
    if group_name is None:
        raise ValueError(f"Unknown category_id: {category_id}. Supported: {list(CATEGORY_TO_GROUP.keys())}")

    # Check cache
    cache_key = f"celestrak_group_{group_name}"
    cached = _get_cached(cache_key)
    if cached is not None:
        if progress_callback:
            progress_callback(f"Using cached TLE data ({len(cached)} satellites available, returning {min(limit, len(cached))})")
        print(f"Celestrak: Using cached data for {group_name} ({len(cached)} satellites)")
        return cached[:limit]

    # Fetch from Celestrak
    url = f"{CELESTRAK_BASE_URL}?GROUP={group_name}&FORMAT=tle"
    category_display_name = CATEGORY_NAMES.get(category_id, group_name)

    if progress_callback:
        progress_callback(f"Fetching {category_display_name} TLEs from CelesTrak...")
        progress_callback("Connecting to CelesTrak API...")
    print(f"Celestrak: Fetching TLEs for {group_name}...")

    try:
        start_time = time.time()
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) SatelliteDemo/1.0"}
        )
        with urllib.request.urlopen(req, timeout=60) as response:
            tle_text = response.read().decode("utf-8")
        download_time = time.time() - start_time
        data_size_kb = len(tle_text) / 1024
        if progress_callback:
            progress_callback(f"Downloaded {data_size_kb:.1f} KB in {download_time:.1f}s")
    except urllib.error.HTTPError as e:
        error_msg = f"CelesTrak returned HTTP {e.code}: {e.reason}"
        if progress_callback:
            progress_callback(f"ERROR: {error_msg}")
        raise RuntimeError(error_msg)
    except urllib.error.URLError as e:
        error_msg = f"Cannot connect to CelesTrak: {e.reason}"
        if progress_callback:
            progress_callback(f"ERROR: {error_msg}")
        raise RuntimeError(error_msg)

    # Parse TLE text
    if progress_callback:
        progress_callback("Parsing TLE data...")
    results = parse_tle_text(tle_text)

    if not results:
        error_msg = f"No TLEs found for {category_display_name}"
        if progress_callback:
            progress_callback(f"ERROR: {error_msg}")
        raise RuntimeError(error_msg)

    # Cache results
    _set_cached(cache_key, results)

    if progress_callback:
        progress_callback(f"Successfully loaded {min(limit, len(results))} of {len(results)} available {category_display_name} satellites")
    print(f"Celestrak: Fetched {len(results)} TLEs for {group_name}")

    return results[:limit]


def get_tle(norad_id: int) -> tuple[str, str, str]:
    """
    Fetch TLE for a single satellite by NORAD ID.

    Args:
        norad_id: NORAD catalog number

    Returns:
        Tuple of (satname, line1, line2)
    """
    cache_key = f"celestrak_tle_{norad_id}"
    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    url = f"{CELESTRAK_BASE_URL}?CATNR={norad_id}&FORMAT=tle"

    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) SatelliteDemo/1.0"}
        )
        with urllib.request.urlopen(req, timeout=30) as response:
            tle_text = response.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Celestrak HTTP error {e.code}: {e.reason}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"Celestrak connection error: {e.reason}")

    results = parse_tle_text(tle_text)

    if not results:
        raise RuntimeError(f"No TLE found for NORAD ID {norad_id}")

    tle = results[0]
    result = (tle["satname"], tle["line1"], tle["line2"])
    _set_cached(cache_key, result)

    return result


def get_category_name(category_id: int) -> str:
    """Get human-readable name for category ID."""
    return CATEGORY_NAMES.get(category_id, f"Category {category_id}")


# Command-line test
if __name__ == "__main__":
    import sys

    print("Celestrak API Module Test")
    print("=" * 50)

    # Test category (default: Starlink)
    category = 52
    if len(sys.argv) > 1:
        category = int(sys.argv[1])

    limit = 10
    if len(sys.argv) > 2:
        limit = int(sys.argv[2])

    print(f"\nFetching {limit} satellites from category {category} ({get_category_name(category)})...")
    print(f"Celestrak GROUP: {CATEGORY_TO_GROUP.get(category, 'unknown')}")
    print("-" * 50)

    try:
        tles = get_constellation_tles(category, limit=limit)

        print(f"\nSuccessfully fetched {len(tles)} TLEs:\n")

        for i, tle in enumerate(tles, 1):
            print(f"{i}. {tle['satname']} (NORAD {tle['norad_id']})")
            print(f"   Line 1: {tle['line1'][:60]}...")
            print(f"   Line 2: {tle['line2'][:60]}...")
            print()

        # Test single satellite fetch
        if tles:
            print("\n" + "=" * 50)
            print(f"Testing single satellite fetch (NORAD {tles[0]['norad_id']})...")
            print("-" * 50)

            satname, line1, line2 = get_tle(tles[0]["norad_id"])
            print(f"Name: {satname}")
            print(f"Line 1: {line1}")
            print(f"Line 2: {line2}")

        print("\n" + "=" * 50)
        print("Test completed successfully!")

    except Exception as e:
        print(f"\nError: {e}")
        sys.exit(1)
