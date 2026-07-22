#!/usr/bin/env python3
"""
Tests for config module.
"""

import sys
import unittest
import importlib.util
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent.parent.parent / "astra-constellation-engine"))

from astra_shared.defaults import (
    CLUTTER_FALLBACK_DB,
    CLUTTER_LOSS_DB,
    WORLDCOVER_S3_BASE,
)

from config_ui import (
    CONSTELLATION_NAMES,
    COUNTRY_PRESETS,
    DEFAULT_REFRESH,
    MAX_GRID_POINTS,
    PORT,
    get_constellation_name,
)


class TestServerConfig(unittest.TestCase):
    """Tests for server configuration."""

    def test_port_is_valid(self):
        """Port should be a valid number."""
        self.assertIsInstance(PORT, int)
        self.assertGreater(PORT, 0)
        self.assertLess(PORT, 65536)


class TestCoverageConfig(unittest.TestCase):
    """Tests for coverage configuration."""

    def test_max_grid_points_is_positive(self):
        """MAX_GRID_POINTS should be positive."""
        self.assertIsInstance(MAX_GRID_POINTS, int)
        self.assertGreater(MAX_GRID_POINTS, 0)

    def test_default_refresh_is_positive(self):
        """DEFAULT_REFRESH should be positive."""
        self.assertIsInstance(DEFAULT_REFRESH, int)
        self.assertGreater(DEFAULT_REFRESH, 0)


class TestWorldCoverConfig(unittest.TestCase):
    """Tests for WorldCover configuration."""

    def test_worldcover_s3_base_is_url(self):
        """WORLDCOVER_S3_BASE should be a valid URL."""
        self.assertIsInstance(WORLDCOVER_S3_BASE, str)
        self.assertTrue(WORLDCOVER_S3_BASE.startswith("https://"))

    def test_clutter_loss_db_has_entries(self):
        """CLUTTER_LOSS_DB should have land cover class mappings."""
        self.assertIsInstance(CLUTTER_LOSS_DB, dict)
        self.assertGreater(len(CLUTTER_LOSS_DB), 0)

    def test_clutter_loss_values_are_non_negative(self):
        """Clutter loss values should be non-negative."""
        for class_id, loss in CLUTTER_LOSS_DB.items():
            self.assertIsInstance(class_id, int)
            self.assertIsInstance(loss, (int, float))
            self.assertGreaterEqual(loss, 0.0)

    def test_clutter_fallback_is_non_negative(self):
        """CLUTTER_FALLBACK_DB should be non-negative."""
        self.assertIsInstance(CLUTTER_FALLBACK_DB, (int, float))
        self.assertGreaterEqual(CLUTTER_FALLBACK_DB, 0.0)
        self.assertEqual(CLUTTER_FALLBACK_DB, 0.0)


class TestConstellationConfig(unittest.TestCase):
    """Tests for constellation configuration."""

    def test_constellation_names_has_starlink(self):
        """CONSTELLATION_NAMES should include Starlink."""
        self.assertIn(52, CONSTELLATION_NAMES)
        self.assertEqual(CONSTELLATION_NAMES[52], "Starlink")

    def test_constellation_names_has_oneweb(self):
        """CONSTELLATION_NAMES should include OneWeb."""
        self.assertIn(53, CONSTELLATION_NAMES)
        self.assertEqual(CONSTELLATION_NAMES[53], "OneWeb")

    def test_get_constellation_name_known(self):
        """get_constellation_name should return name for known ID."""
        self.assertEqual(get_constellation_name(52), "Starlink")
        self.assertEqual(get_constellation_name(53), "OneWeb")

    def test_get_constellation_name_unknown(self):
        """get_constellation_name should return fallback for unknown ID."""
        result = get_constellation_name(999)
        self.assertIn("999", result)

    def test_live_category_registry_has_v4_thirteen_categories(self):
        """CelesTrak/UI live registry should expose the v4 13-category set."""
        expected_ids = {52, 53, 15, 20, 21, 22, 100, 101, 102, 103, 104, 3, 18}

        self.assertEqual(set(CONSTELLATION_NAMES), expected_ids)
        self.assertEqual(len(CONSTELLATION_NAMES), 13)
        self.assertEqual(CONSTELLATION_NAMES[100], "GEO (All Active)")
        self.assertEqual(CONSTELLATION_NAMES[104], "Telesat")

    def test_n2yo_registry_marks_operator_geo_categories_unsupported(self):
        """N2YO can list v4 IDs, but operator-specific GEO runs must be blocked."""
        root = Path(__file__).resolve().parents[1]
        n2yo_path = next(
            path
            for path in (
                root.parent / "astra-constellation-engine" / "n2yo_api.py",
                root / "astra-constellation-engine" / "n2yo_api.py",
            )
            if path.exists()
        )
        spec = importlib.util.spec_from_file_location("n2yo_api_under_test", n2yo_path)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        n2yo_api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(n2yo_api)

        expected_ids = {52, 53, 15, 20, 21, 22, 100, 101, 102, 103, 104, 3, 18}

        self.assertEqual(set(n2yo_api.CATEGORIES.values()), expected_ids)
        self.assertEqual(len(n2yo_api.CATEGORIES), 13)
        self.assertEqual(n2yo_api.CATEGORIES["geo"], 100)
        self.assertEqual(n2yo_api.CATEGORIES["telesat"], 104)
        self.assertEqual(n2yo_api.N2YO_UNSUPPORTED_OPERATOR_GEO_CATEGORIES, {101, 102, 103, 104})


class TestCountryPresets(unittest.TestCase):
    """Tests for country presets."""

    def test_country_presets_has_entries(self):
        """COUNTRY_PRESETS should have country entries."""
        self.assertIsInstance(COUNTRY_PRESETS, dict)
        self.assertGreater(len(COUNTRY_PRESETS), 0)

    def test_japan_preset_structure(self):
        """Japan preset should have required fields."""
        self.assertIn("japan", COUNTRY_PRESETS)
        preset = COUNTRY_PRESETS["japan"]
        self.assertIn("lat", preset)
        self.assertIn("lon", preset)
        self.assertIn("radius_km", preset)
        self.assertIn("step_km", preset)

    def test_preset_coordinates_valid(self):
        """Preset coordinates should be valid."""
        for _name, preset in COUNTRY_PRESETS.items():
            self.assertGreaterEqual(preset["lat"], -90)
            self.assertLessEqual(preset["lat"], 90)
            self.assertGreaterEqual(preset["lon"], -180)
            self.assertLessEqual(preset["lon"], 180)


if __name__ == "__main__":
    unittest.main(verbosity=2)
