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
    CLUTTER_CLASS_LABELS,
    WORLDCOVER_S3_BASE,
)
from astra_shared.clutter import CLASS_TO_BRANCH, ClutterBranch
from astra_shared.worldcover import load_city_boundary

from config_ui import (
    CITY_PRESET_GROUPS,
    CITY_PRESETS,
    CONSTELLATION_NAMES,
    COUNTRY_PRESETS,
    DEFAULT_REFRESH,
    MAX_GRID_POINTS,
    PORT,
    get_constellation_name,
)
from cli_config import BOUNDARIES_DIR, resolve_bbox, validate_config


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

    def test_worldcover_classes_have_model_routes(self):
        self.assertEqual(set(CLUTTER_CLASS_LABELS), set(CLASS_TO_BRANCH))
        self.assertEqual(CLASS_TO_BRANCH[50], ClutterBranch.P2108)
        self.assertEqual(CLASS_TO_BRANCH[10], ClutterBranch.P833)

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


class TestCityPresets(unittest.TestCase):
    """Tests for city coverage presets."""

    @staticmethod
    def _require_city_boundaries():
        cities_dir = BOUNDARIES_DIR / "cities"
        if not cities_dir.exists():
            raise unittest.SkipTest(
                f"City boundary data not available at {cities_dir}. "
                "Checkout/copy astra-data to run city GeoJSON integration tests."
            )

    def test_city_groups_keep_requested_order(self):
        labels = [group["label"] for group in CITY_PRESET_GROUPS]
        self.assertEqual(labels, ["India", "United States", "Japan", "Europe", "Asia", "Americas"])

    def test_americas_options_include_santiago(self):
        americas = next(group for group in CITY_PRESET_GROUPS if group["key"] == "americas")
        self.assertIn({"value": "americas/santiago", "label": "Santiago"}, americas["options"])

    def test_santiago_geojson_loads(self):
        self._require_city_boundaries()
        boundary = load_city_boundary("americas/santiago", BOUNDARIES_DIR)
        self.assertIsInstance(boundary, dict)
        self.assertIn("type", boundary)

    def test_city_default_and_curated_size(self):
        self.assertIn("india/bengaluru", CITY_PRESETS)
        total = sum(len(group["options"]) for group in CITY_PRESET_GROUPS)
        self.assertGreaterEqual(total, 40)
        self.assertLessEqual(total, 60)

    def test_asia_options_are_city_only_labels(self):
        asia = next(group for group in CITY_PRESET_GROUPS if group["key"] == "asia")
        labels = [option["label"] for option in asia["options"]]
        self.assertIn("Singapore", labels)
        self.assertNotIn("Asia - Singapore", labels)

    def test_asia_options_include_riyadh(self):
        asia = next(group for group in CITY_PRESET_GROUPS if group["key"] == "asia")
        self.assertIn({"value": "asia/riyadh", "label": "Riyadh"}, asia["options"])

    def test_city_geojson_loader_uses_curated_ids(self):
        self._require_city_boundaries()
        boundary = load_city_boundary("india/bengaluru", BOUNDARIES_DIR)
        self.assertIsInstance(boundary, dict)
        self.assertIn("type", boundary)

    def test_city_geojson_loader_is_case_insensitive(self):
        self._require_city_boundaries()
        boundary = load_city_boundary("asia/singapore", BOUNDARIES_DIR)
        self.assertIsInstance(boundary, dict)
        self.assertIn("type", boundary)

    def test_cli_resolve_bbox_supports_city_preset(self):
        self._require_city_boundaries()
        bbox = resolve_bbox({"preset_type": "city", "city_preset": "india/bengaluru"})
        self.assertIsNotNone(bbox)
        self.assertEqual(len(bbox), 4)

    def test_cli_city_validation_requires_city_preset(self):
        config = {
            "constellation": {"mode": "synthetic", "synthetic": {}},
            "rf": {},
            "analysis": {"mode": "coverage", "coverage": {"preset_type": "city"}},
        }
        errors = validate_config(config)
        self.assertIn("analysis.coverage.city_preset is required when preset_type is 'city'", errors)

    def test_cli_config_validation_accepts_polygon_preset_type(self):
        # veeresh (2026-09-30): preset_type: "polygon" is a real value the GUI
        # has saved for Polygon-Based Coverage Prediction projects since that
        # feature shipped (project-manager.js's getCoveragePresetType()) --
        # this check never learned about it, so re-validating a polygon
        # project's own saved config.json (e.g. on /import_project) always
        # failed with "preset_type must be one of: country, city".
        config = {
            "constellation": {"mode": "synthetic", "synthetic": {}},
            "rf": {},
            "analysis": {
                "mode": "coverage",
                "coverage": {"preset_type": "polygon", "area_of_interest_mode": "polygon", "polygons": []},
            },
        }
        errors = validate_config(config)
        assert not any("preset_type" in e for e in errors), errors

    def test_cli_config_validation_still_rejects_unknown_preset_type(self):
        config = {
            "constellation": {"mode": "synthetic", "synthetic": {}},
            "rf": {},
            "analysis": {"mode": "coverage", "coverage": {"preset_type": "made_up"}},
        }
        errors = validate_config(config)
        assert any("preset_type must be one of: country, city, polygon" in e for e in errors), errors

    def test_city_form_manager_contract(self):
        js_path = Path(__file__).parent.parent / "static" / "js" / "form-manager.js"
        text = js_path.read_text(encoding="utf-8")
        self.assertIn("getCityPresetOptionRows", text)
        self.assertIn("params.set('preset_type', presetType)", text)
        self.assertIn("params.set('city'", text)
        self.assertIn("COVERAGE_PRESET_DEFAULTS", text)
        self.assertIn("city: { gridGranularityKm: '2'", text)
        self.assertIn("window.getCoveragePresetValues", text)
        self.assertIn("window.resetCoveragePresetValues", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
