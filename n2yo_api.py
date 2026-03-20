"""
N2YO API Module for Live Satellite Tracking

Provides functions to fetch satellite TLEs from N2YO.com API.
Used by orbit_web_ui_live.py for real satellite constellation tracking.

API Documentation: https://www.n2yo.com/api/
"""

import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Callable, Optional

def get_n2yo_token() -> str:
    """Read N2YO API token from environment variable N2YO_TOKEN."""
    return os.environ.get("N2YO_TOKEN", "")


class RateLimitError(Exception):
    """Raised when N2YO API rate limit is hit."""

    def __init__(self, fetched_count: int, total_requested: int, message: str = ""):
        self.fetched_count = fetched_count
        self.total_requested = total_requested
        self.message = message or f"Rate limit hit after {fetched_count}/{total_requested} TLEs"
        super().__init__(self.message)

# API Configuration
N2YO_BASE_URL = "https://api.n2yo.com/rest/v1/satellite"

# Supported constellation categories
CATEGORIES = {
    "starlink": 52,
    "oneweb": 53,
    "gps": 20,
    "glonass": 21,
    "galileo": 22,
    "iridium": 15,
    "weather": 3,
    "amateur": 18,
}

# Cache configuration
_cache: dict = {}  # {cache_key: {"timestamp": float, "data": any}}
CACHE_TTL = 600  # 10 minutes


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


def get_constellation_catalog(category_id: int) -> list[dict]:
    """
    Scrape N2YO category page to get full list of NORAD IDs.

    This provides access to ALL satellites in a constellation, not just
    those currently visible. Results are cached for 1 hour.

    Args:
        category_id: N2YO category ID (52=Starlink, 53=OneWeb)

    Returns:
        List of dicts: [{norad_id: int, satname: str}, ...]
    """
    cache_key = f"catalog_{category_id}"
    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    url = f"https://www.n2yo.com/satellites/?c={category_id}"

    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) SatelliteDemo/1.0"}
        )
        with urllib.request.urlopen(req, timeout=30) as response:
            html = response.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"N2YO catalog HTTP error {e.code}: {e.reason}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"N2YO catalog connection error: {e.reason}")

    # Parse satellite links: /satellite/?s=NORAD_ID
    # Pattern matches: <a href="/satellite/?s=12345">SATELLITE NAME</a>
    pattern = r'<a\s+href="/satellite/\?s=(\d+)"[^>]*>([^<]+)</a>'
    matches = re.findall(pattern, html, re.IGNORECASE)

    if not matches:
        raise RuntimeError(f"No satellites found in category {category_id} catalog")

    # Filter by constellation name pattern
    # Starlink (52): "STARLINK-####"
    # OneWeb (53): "ONEWEB-####"
    name_prefixes = {
        52: "STARLINK",
        53: "ONEWEB",
        20: "NAVSTAR",  # GPS
        21: "COSMOS",   # GLONASS
        22: "GSAT",     # Galileo
        15: "IRIDIUM",
    }
    prefix = name_prefixes.get(category_id, "")

    # Deduplicate and filter by constellation name
    seen = set()
    satellites = []
    for norad_id_str, satname in matches:
        norad_id = int(norad_id_str)
        satname_clean = satname.strip()

        # Skip if we've seen this NORAD ID
        if norad_id in seen:
            continue

        # Filter by constellation name prefix if defined
        if prefix and not satname_clean.upper().startswith(prefix):
            continue

        seen.add(norad_id)
        satellites.append({
            "norad_id": norad_id,
            "satname": satname_clean,
        })

    if not satellites:
        raise RuntimeError(f"No {prefix or 'constellation'} satellites found in category {category_id}")

    # Cache for longer (1 hour) since catalog doesn't change often
    _cache[cache_key] = {"timestamp": time.time(), "data": satellites}

    return satellites


def _api_request(endpoint: str) -> dict:
    """Make authenticated request to N2YO API."""
    api_key = get_n2yo_token()
    if not api_key:
        raise ValueError("N2YO API key not configured. Set the N2YO_TOKEN environment variable.")

    url = f"{N2YO_BASE_URL}/{endpoint}&apiKey={api_key}"

    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"N2YO API HTTP error {e.code}: {e.reason}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"N2YO API connection error: {e.reason}")
    except json.JSONDecodeError as e:
        raise RuntimeError(f"N2YO API invalid JSON response: {e}")


def get_satellites_above(
    observer_lat: float = 0.0,
    observer_lon: float = 0.0,
    observer_alt_m: float = 0.0,
    search_radius_deg: float = 90.0,
    category_id: int = 52,
) -> list[dict]:
    """
    Get list of satellites currently above a location.

    Args:
        observer_lat: Observer latitude in degrees
        observer_lon: Observer longitude in degrees
        observer_alt_m: Observer altitude in meters
        search_radius_deg: Search radius in degrees (0-90)
        category_id: N2YO category ID (52=Starlink, 53=OneWeb, etc.)

    Returns:
        List of satellite info dicts: [{satid, satname, intDesignator, ...}]
    """
    cache_key = f"above_{category_id}_{observer_lat:.1f}_{observer_lon:.1f}_{search_radius_deg:.0f}"
    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    endpoint = f"above/{observer_lat}/{observer_lon}/{observer_alt_m}/{int(search_radius_deg)}/{category_id}?"

    data = _api_request(endpoint)

    if "error" in data:
        raise RuntimeError(f"N2YO API error: {data['error']}")

    satellites = data.get("above", [])
    _set_cached(cache_key, satellites)

    return satellites


def get_tle(norad_id: int, fetched_count: int = 0, total_requested: int = 0) -> tuple[str, str, str]:
    """
    Fetch TLE for a single satellite by NORAD ID.

    Args:
        norad_id: NORAD catalog number
        fetched_count: Number of TLEs successfully fetched so far (for rate limit error)
        total_requested: Total TLEs requested (for rate limit error)

    Returns:
        Tuple of (satname, line1, line2)

    Raises:
        RateLimitError: If N2YO API rate limit is hit
    """
    cache_key = f"tle_{norad_id}"
    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    endpoint = f"tle/{norad_id}?"

    try:
        data = _api_request(endpoint)
    except RuntimeError as e:
        error_msg = str(e).lower()
        if "429" in error_msg or "rate" in error_msg or "limit" in error_msg:
            raise RateLimitError(
                fetched_count, total_requested,
                f"N2YO rate limit hit after {fetched_count}/{total_requested} TLEs"
            )
        raise

    if "error" in data:
        error_msg = str(data["error"]).lower()
        if "rate" in error_msg or "limit" in error_msg or "exceeded" in error_msg:
            raise RateLimitError(
                fetched_count, total_requested,
                f"N2YO rate limit: {data['error']}"
            )
        raise RuntimeError(f"N2YO TLE error for {norad_id}: {data['error']}")

    tle_str = data.get("tle", "")
    if not tle_str:
        raise RuntimeError(f"No TLE data returned for NORAD {norad_id}")

    # TLE comes as single string with \r\n separators
    lines = tle_str.strip().replace("\r\n", "\n").split("\n")
    if len(lines) < 2:
        raise RuntimeError(f"Invalid TLE format for NORAD {norad_id}: expected 2 lines, got {len(lines)}")

    line1 = lines[0].strip()
    line2 = lines[1].strip()
    satname = data.get("info", {}).get("satname", f"SAT-{norad_id}")

    result = (satname, line1, line2)
    _set_cached(cache_key, result)

    return result


def get_constellation_tles(
    category_id: int,
    limit: int = 200,
    use_catalog: bool = True,
    observer_lat: float = 0.0,
    observer_lon: float = 0.0,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> list[dict]:
    """
    Fetch TLEs for satellites in a constellation category.

    By default uses catalog scraping to get full constellation list.
    Falls back to 'above' endpoint if use_catalog=False.

    Args:
        category_id: N2YO category ID (52=Starlink, 53=OneWeb)
        limit: Maximum number of satellites to fetch (default 200)
        use_catalog: If True, scrape catalog for full list; if False, use 'above' endpoint
        observer_lat: Observer latitude for 'above' query (only used if use_catalog=False)
        observer_lon: Observer longitude for 'above' query (only used if use_catalog=False)
        progress_callback: Optional callback for progress updates (called with "TLE N/M" strings)

    Returns:
        List of dicts: [{norad_id, satname, line1, line2}, ...]

    Raises:
        RateLimitError: If N2YO API rate limit is hit (contains partial results info)
    """
    if use_catalog:
        # Use catalog scraping for full constellation
        try:
            catalog = get_constellation_catalog(category_id)
            satellites = [{"satid": s["norad_id"], "satname": s["satname"]} for s in catalog[:limit]]
        except Exception as e:
            print(f"Warning: Catalog scraping failed ({e}), falling back to 'above' endpoint")
            use_catalog = False

    if not use_catalog:
        # Fallback: Get satellite list from 'above' endpoint
        satellites = get_satellites_above(
            observer_lat=observer_lat,
            observer_lon=observer_lon,
            observer_alt_m=0.0,
            search_radius_deg=90.0,
            category_id=category_id,
        )
        satellites = satellites[:limit]

    if not satellites:
        print(f"Warning: No satellites found for category {category_id}")
        return []

    total_requested = len(satellites)
    results = []
    failed_count = 0
    last_progress_len = 0  # Track length of previous progress string for backspacing

    for i, sat_info in enumerate(satellites):
        norad_id = sat_info.get("satid")
        if not norad_id:
            continue

        # Progress feedback for every satellite
        progress_str = f"TLE {i + 1}/{total_requested}"
        if progress_callback:
            progress_callback(progress_str)
        # Console progress (backspace over previous, print new)
        console_str = f" {progress_str}"
        print("\b" * last_progress_len + console_str, end="", flush=True)
        last_progress_len = len(console_str)

        try:
            satname, line1, line2 = get_tle(norad_id, len(results), total_requested)
            results.append({
                "norad_id": norad_id,
                "satname": satname,
                "line1": line1,
                "line2": line2,
            })
        except RateLimitError:
            # Re-raise with current count
            raise RateLimitError(
                len(results), total_requested,
                f"Rate limit hit after fetching {len(results)}/{total_requested} TLEs. "
                f"Try again in a few minutes or reduce satellite count."
            )
        except Exception as e:
            failed_count += 1
            if failed_count <= 3:  # Only log first few failures
                print(f"Warning: Failed to fetch TLE for {norad_id}: {e}")

    # Move to new line after progress is done
    print()

    if failed_count > 3:
        print(f"Warning: {failed_count} total TLE fetch failures")

    print(f"Fetched {len(results)}/{total_requested} TLEs")
    return results


def get_category_name(category_id: int) -> str:
    """Get human-readable name for category ID."""
    for name, cid in CATEGORIES.items():
        if cid == category_id:
            return name.capitalize()
    return f"Category {category_id}"


# Command-line test
if __name__ == "__main__":
    import sys

    print("N2YO API Module Test")
    print("=" * 50)

    # Test category (default: Starlink)
    category = 52
    if len(sys.argv) > 1:
        category = int(sys.argv[1])

    limit = 10
    if len(sys.argv) > 2:
        limit = int(sys.argv[2])

    print(f"\nFetching {limit} satellites from category {category} ({get_category_name(category)})...")
    print("-" * 50)

    try:
        tles = get_constellation_tles(category, limit=limit)

        print(f"\nSuccessfully fetched {len(tles)} TLEs:\n")

        for i, tle in enumerate(tles, 1):
            print(f"{i}. {tle['satname']} (NORAD {tle['norad_id']})")
            print(f"   Line 1: {tle['line1'][:60]}...")
            print(f"   Line 2: {tle['line2'][:60]}...")
            print()

        # Test OneWeb too if testing Starlink
        if category == 52:
            print("\n" + "=" * 50)
            print("Testing OneWeb (category 53)...")
            print("-" * 50)

            oneweb_tles = get_constellation_tles(53, limit=5)
            print(f"\nFetched {len(oneweb_tles)} OneWeb TLEs:\n")

            for i, tle in enumerate(oneweb_tles, 1):
                print(f"{i}. {tle['satname']} (NORAD {tle['norad_id']})")

        print("\n" + "=" * 50)
        print("Test completed successfully!")

    except Exception as e:
        print(f"\nError: {e}")
        sys.exit(1)
