"""B1-c P2-13: a point at +180 degrees reads the W180 WorldCover tile.

WorldCover's tiles run from W180 to E177, so there is no E180 tile. The
+180 meridian is the -180 meridian, so a point there must read the same
pixel as the point at -180, not fall back to TILE_MISSING.
"""

from __future__ import annotations

import numpy as np
import pytest

from astra_shared import worldcover as wc
from astra_shared.clutter import LookupState

rasterio = pytest.importorskip("rasterio")
from rasterio.transform import from_origin

WEST_EDGE_CLASS = 50  # built-up, in the tile's first column
EAST_EDGE_CLASS = 80  # water, in the tile's last column
INNER_CLASS = 10


@pytest.fixture
def w180_tile(tmp_path, monkeypatch):
    """A coarse W180 tile (N00, lon -180..-177) with distinct edge columns."""
    size = 30  # 0.1 degree pixels
    data = np.full((size, size), INNER_CLASS, dtype=np.uint8)
    data[:, 0] = WEST_EDGE_CLASS
    data[:, -1] = EAST_EDGE_CLASS
    path = tmp_path / wc.get_tile_name(1.5, -180.0)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=size,
        width=size,
        count=1,
        dtype="uint8",
        crs="EPSG:4326",
        transform=from_origin(-180.0, 3.0, 0.1, 0.1),
    ) as dst:
        dst.write(data, 1)
    wc.clear_tile_cache()
    wc.clear_clutter_cache()
    monkeypatch.setattr(wc, "_is_tile_not_on_s3", lambda _name: False)
    yield tmp_path
    wc.clear_tile_cache()
    wc.clear_clutter_cache()


def test_plus_180_names_the_w180_tile():
    assert wc.get_tile_name(1.5, 180.0) == wc.get_tile_name(1.5, -180.0)
    assert "W180" in wc.get_tile_name(1.5, 180.0)
    assert "E180" not in wc.get_tile_name(1.5, 180.0)


@pytest.mark.parametrize("lon", [-180.0, 180.0])
def test_both_sides_of_the_seam_read_the_western_edge_pixel(w180_tile, lon):
    lookup = wc.fetch_worldcover_class(
        1.5, lon, worldcover_dir=w180_tile, download_if_missing=False
    )
    assert lookup.lookup_state == LookupState.CLASS
    assert lookup.class_id == WEST_EDGE_CLASS


def test_the_cached_lookup_agrees_on_both_sides(w180_tile):
    classes, states = wc.lookup_clutter_arr(
        [1.5, 1.5], [180.0, -180.0], worldcover_dir=w180_tile, download_if_missing=False
    )
    assert classes.tolist() == [WEST_EDGE_CLASS, WEST_EDGE_CLASS]
    assert len(set(states.tolist())) == 1


def test_points_inside_the_tile_are_unchanged(w180_tile):
    lookup = wc.fetch_worldcover_class(
        1.5, -177.05, worldcover_dir=w180_tile, download_if_missing=False
    )
    assert lookup.class_id == EAST_EDGE_CLASS
    lookup = wc.fetch_worldcover_class(
        1.5, -178.5, worldcover_dir=w180_tile, download_if_missing=False
    )
    assert lookup.class_id == INNER_CLASS


@pytest.mark.parametrize(
    "bbox",
    [None, (-180.0, 0.0, -177.0, 3.0), (179.9, 0.0, 180.0, 3.0)],
)
def test_the_download_path_asks_for_the_w180_tile(tmp_path, monkeypatch, bbox):
    asked = []
    monkeypatch.setattr(
        wc, "_is_tile_not_on_s3", lambda name: asked.append(name) or True
    )
    assert wc.ensure_worldcover_tile(1.5, 180.0, tmp_path, bbox=bbox) is None
    assert asked == [wc.get_tile_name(1.5, -180.0)]


@pytest.mark.parametrize(
    ("lon", "wrapped"),
    [
        (180.0, -180.0),
        (-180.0, -180.0),
        (-180.00000000000003, -180.0),
        (0.0, 0.0),
        (179.5, 179.5),
    ],
)
def test_wrap_lon(lon, wrapped):
    assert wc._wrap_lon(lon) == wrapped


def test_one_float_step_below_minus_180_still_names_w180():
    assert "W180" in wc.get_tile_name(1.5, -180.00000000000003)
