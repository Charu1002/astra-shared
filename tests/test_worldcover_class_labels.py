"""Shared #55: the clutter_class text, and points on a tile's south edge."""

from __future__ import annotations

import numpy as np
import pytest

from astra_shared import worldcover as wc
from astra_shared.clutter import LOOKUP_STATE_TO_CODE, LookupState
from astra_shared.clutter_config import CLUTTER_NOTICE_TEXTS

NO_CLASS = "No WorldCover class"
UNAVAILABLE = "WorldCover data unavailable"


@pytest.mark.parametrize(
    ("state", "class_id", "label"),
    [
        (LookupState.CLASS, 50, "Built-up"),
        (LookupState.CLASS, 111, "Unknown class (111)"),
        (LookupState.UNKNOWN_CLASS, 111, "Unknown class (111)"),
        (LookupState.NO_DATA_PIXEL, None, NO_CLASS),
        (LookupState.TILE_NOT_PUBLISHED, None, NO_CLASS),
        (LookupState.TILE_MISSING, None, UNAVAILABLE),
        (LookupState.READ_FAILED, None, UNAVAILABLE),
        (LookupState.RASTERIO_UNAVAILABLE, None, UNAVAILABLE),
    ],
)
def test_point_and_grid_use_the_same_label(state, class_id, label):
    assert wc.clutter_class_label(state, class_id) == label
    grid = wc.lookup_class_labels_arr([[-1 if class_id is None else class_id]], [[LOOKUP_STATE_TO_CODE[state]]])
    assert grid.tolist() == [[label]]


def test_every_lookup_state_has_a_label():
    for state in LookupState:
        assert (state in wc._LOOKUP_STATE_LABELS) != (state in {LookupState.CLASS, LookupState.UNKNOWN_CLASS})


def test_the_unavailable_label_is_the_run_notice_wording():
    assert any(text.startswith(UNAVAILABLE) for text in CLUTTER_NOTICE_TEXTS.values())


def test_a_fetch_without_a_class_carries_the_label(monkeypatch, tmp_path):
    def fetch(**kwargs):
        return wc.fetch_worldcover_class(1.0, 1.0, worldcover_dir=tmp_path, **kwargs)

    monkeypatch.setattr(wc, "HAS_RASTERIO", True)  # CI does not install rasterio
    monkeypatch.setattr(wc, "_is_tile_known_local", lambda name: False)
    monkeypatch.setattr(wc, "_is_tile_not_on_s3", lambda name: False)
    assert fetch(download_if_missing=False).class_label == UNAVAILABLE
    monkeypatch.setattr(wc, "ensure_worldcover_tile", lambda *a, **k: None)
    assert fetch().class_label == NO_CLASS
    monkeypatch.setattr(wc, "HAS_RASTERIO", False)
    assert fetch().class_label == UNAVAILABLE


@pytest.mark.parametrize("south", [45, 0, -45])
@pytest.mark.parametrize("lon", [75.0, 76.5])
def test_a_point_on_the_south_edge_reads_the_last_row(monkeypatch, tmp_path, south, lon):
    rasterio = pytest.importorskip("rasterio")
    from rasterio.transform import from_origin

    size = 30  # 0.1 degree pixels
    data = np.full((size, size), 10, dtype=np.uint8)
    data[-1, :] = 50
    path = tmp_path / wc.get_tile_name(south, lon)
    with rasterio.open(
        path, "w", driver="GTiff", height=size, width=size, count=1, dtype="uint8",
        crs="EPSG:4326", transform=from_origin(75, south + 3, 0.1, 0.1),
    ) as ds:
        ds.write(data, 1)
    wc.clear_tile_cache()
    monkeypatch.setattr(wc, "_TILES_KNOWN_LOCAL", set())
    monkeypatch.setattr(wc, "_TILES_NOT_ON_S3", set())
    try:
        edge = wc.fetch_worldcover_class(south, lon, worldcover_dir=tmp_path, download_if_missing=False)
        inner = wc.fetch_worldcover_class(south + 1.55, lon, worldcover_dir=tmp_path, download_if_missing=False)
    finally:
        wc.clear_tile_cache()
    assert (edge.lookup_state, edge.class_id, edge.class_label) == (LookupState.CLASS, 50, "Built-up")
    assert inner.class_id == 10
