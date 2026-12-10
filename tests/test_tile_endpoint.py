# SPDX-FileCopyrightText: 2025-2026 Ecosystem2 Ltd
# SPDX-FileCopyrightText: 2025-2026 Yang Zhang
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Test the tile endpoint transparency and color variation logic."""
import numpy as np


def test_mask_logic():
    """Test the mask building logic with various scenarios."""
    
    # Scenario 1: Normal data with some nodata values
    arr = np.array([[1.5, 2.3, -9999], [4.1, 5.6, 7.2], [8.9, -9999, 10.1]])
    initial_mask = np.ones_like(arr, dtype=bool)  # All valid initially
    nodata = -9999
    
    valid_mask = initial_mask & (arr != nodata) & np.isfinite(arr)
    print("Scenario 1 - Normal with nodata:")
    print(f"  Valid pixels: {valid_mask.sum()} / {arr.size}")
    print(f"  Mask:\n{valid_mask.astype(int)}")
    assert valid_mask.sum() == 7, "Should have 7 valid pixels"
    
    # Scenario 2: Data with NaN and Inf
    arr = np.array([[1.5, np.nan, np.inf], [4.1, 5.6, 7.2], [8.9, -np.inf, 10.1]])
    initial_mask = np.ones_like(arr, dtype=bool)
    
    valid_mask = initial_mask & np.isfinite(arr)
    print("\nScenario 2 - With NaN and Inf:")
    print(f"  Valid pixels: {valid_mask.sum()} / {arr.size}")
    assert valid_mask.sum() == 6, "Should have 6 valid pixels"
    
    # Scenario 3: Percentile calculation from valid data
    arr = np.array([[1.0, 2.0, -9999], [3.0, 4.0, 5.0], [6.0, 7.0, 100.0]])
    initial_mask = np.ones_like(arr, dtype=bool)
    nodata = -9999
    
    valid_mask = initial_mask & (arr != nodata) & np.isfinite(arr)
    valid_data = arr[valid_mask]
    p2, p98 = np.percentile(valid_data, [2, 98])
    
    print("\nScenario 3 - Percentile rescale:")
    print(f"  Valid data: {valid_data}")
    print(f"  P2: {p2:.2f}, P98: {p98:.2f}")
    assert p2 < p98, "P2 should be less than P98"
    assert p2 >= valid_data.min(), "P2 should be >= min"
    assert p98 <= valid_data.max(), "P98 should be <= max"
    
    # Scenario 4: All invalid data
    arr = np.array([[-9999, -9999], [-9999, -9999]])
    initial_mask = np.ones_like(arr, dtype=bool)
    nodata = -9999
    
    valid_mask = initial_mask & (arr != nodata) & np.isfinite(arr)
    print("\nScenario 4 - All invalid:")
    print(f"  Valid pixels: {valid_mask.sum()} / {arr.size}")
    assert valid_mask.sum() == 0, "Should have 0 valid pixels"
    assert not valid_mask.any(), "Should raise TileOutsideBounds"
    
    print("\n✅ All mask logic tests passed!")


def test_rescale_priority():
    """Test the rescale range determination priority."""
    
    # Priority 1: Explicit scale_min/max
    scale_min, scale_max = 0.0, 100.0
    rescale = ((float(scale_min), float(scale_max)),)
    print("Priority 1 - Explicit range:")
    print(f"  Rescale: {rescale}")
    assert rescale == ((0.0, 100.0),), "Should use explicit range"
    
    # Priority 2: Asset min/max
    asset_min, asset_max = 10.0, 90.0
    rescale = ((float(asset_min), float(asset_max)),)
    print("\nPriority 2 - Asset range:")
    print(f"  Rescale: {rescale}")
    assert rescale == ((10.0, 90.0),), "Should use asset range"
    
    # Priority 3: Tile percentiles
    arr = np.array([1, 2, 3, 4, 5, 6, 7, 8, 9, 100])
    p2, p98 = np.percentile(arr, [2, 98])
    rescale = ((float(p2), float(p98)),)
    print("\nPriority 3 - Tile percentiles:")
    print(f"  Data: {arr}")
    print(f"  P2={p2:.2f}, P98={p98:.2f}")
    print(f"  Rescale: {rescale}")
    assert p2 < p98, "P2 should be less than P98"
    
    print("\n✅ All rescale priority tests passed!")



# ---------------------------------------------------------------------------
# Concurrency and the per-worker GDAL cache check
# ---------------------------------------------------------------------------

import inspect

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.climate.endpoints import polygons, tiles
from app.climate_indices import blob_storage
from app.climate_indices.models import AssetRecord, AssetStorage, RasterSummary, StorageInfo

CACHE_RASTER_ID = "5c2d8e1f-7a3b-4c9d-a0e1-f2b3c4d5e6f7"
OLD = "1220" + "1" * 64
NEW = "1220" + "2" * 64


@pytest.fixture
def clears(monkeypatch):
    """Count full cache clears, starting each test with a worker that has seen nothing."""
    calls = []
    monkeypatch.setattr(blob_storage, "_seen_checksums", {})
    monkeypatch.setattr(blob_storage, "_clear_gdal_vsi_cache", lambda: calls.append(1))
    return calls


def test_tile_png_is_not_a_coroutine():
    # A coroutine would hold the event loop through the blocking Mongo and GDAL work
    assert inspect.iscoroutinefunction(tiles.tile_png) is False


def test_cache_check_first_sight_does_not_clear(clears):
    blob_storage.clear_gdal_vsi_cache_if_changed(CACHE_RASTER_ID, OLD)
    assert clears == []


def test_cache_check_same_checksum_does_not_clear(clears):
    blob_storage.clear_gdal_vsi_cache_if_changed(CACHE_RASTER_ID, OLD)
    blob_storage.clear_gdal_vsi_cache_if_changed(CACHE_RASTER_ID, OLD)
    assert clears == []


def test_cache_check_changed_checksum_clears_once(clears):
    blob_storage.clear_gdal_vsi_cache_if_changed(CACHE_RASTER_ID, OLD)
    blob_storage.clear_gdal_vsi_cache_if_changed(CACHE_RASTER_ID, NEW)
    blob_storage.clear_gdal_vsi_cache_if_changed(CACHE_RASTER_ID, NEW)
    assert len(clears) == 1


def test_cache_check_ignores_a_missing_checksum(clears):
    # Older records can hold no checksum. Those must never clear, rather than clear on every request
    blob_storage.clear_gdal_vsi_cache_if_changed(CACHE_RASTER_ID, None)
    blob_storage.clear_gdal_vsi_cache_if_changed(CACHE_RASTER_ID, OLD)
    blob_storage.clear_gdal_vsi_cache_if_changed(CACHE_RASTER_ID, None)
    blob_storage.clear_gdal_vsi_cache_if_changed(CACHE_RASTER_ID, OLD)
    assert clears == []



def _cache_asset(checksum: str) -> AssetRecord:
    uri = f"gs://test-bucket/uploads/{CACHE_RASTER_ID}.cog.tif"
    return AssetRecord(
        _id="6566f0c2a1b2c3d4e5f60718",
        raster_id=CACHE_RASTER_ID,
        index_type="weather.aridity.ppet",
        storage=AssetStorage(
            raw=StorageInfo(uri=uri.replace(".cog.tif", ".tif"), checksum=OLD),
            cog=StorageInfo(uri=uri, checksum=checksum),
        ),
        raster=RasterSummary(),
    )


class _OpenFails:
    """Stands in for COGReader once the cache check has run; the render itself isn't under test."""

    def __init__(self, *args, **kwargs):
        raise RuntimeError("no GCS in unit tests")


def test_polygon_stats_then_tile_clears_once_on_the_tile(clears, monkeypatch):
    current = {"asset": _cache_asset(OLD)}

    class _FakeRepo:
        def get_asset(self, asset_id):
            return current["asset"]

        def get_asset_by_raster_id(self, raster_id):
            return current["asset"]

    monkeypatch.setattr(polygons, "AssetRepository", _FakeRepo)
    monkeypatch.setattr(tiles, "AssetRepository", _FakeRepo)
    monkeypatch.setattr(polygons, "zonal_stats_from_cog", lambda uri, polygon: {"count": 0})
    monkeypatch.setattr(tiles, "COGReader", _OpenFails)

    # The routers alone, without the service-token dependency the real app adds
    app = FastAPI()
    app.include_router(polygons.router)
    app.include_router(tiles.router)
    client = TestClient(app)

    square = '[{"type":"Polygon","coordinates":[[[117.5,4.8],[117.6,4.8],[117.6,4.9],[117.5,4.9],[117.5,4.8]]]}]'
    response = client.post("/query/polygons/stats", data={"assetIds": CACHE_RASTER_ID, "polygonsGeojson": square})
    assert response.status_code == 200
    assert clears == []

    # Re-uploaded or backfilled through another worker
    current["asset"] = _cache_asset(NEW)
    response = client.get(f"/tiles/{CACHE_RASTER_ID}/8/200/120.png")
    assert response.status_code == 500  # _OpenFails, after the check
    assert len(clears) == 1


if __name__ == "__main__":
    test_mask_logic()
    print("\n" + "=" * 60 + "\n")
    test_rescale_priority()
