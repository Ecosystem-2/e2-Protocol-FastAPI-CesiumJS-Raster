# SPDX-FileCopyrightText: 2025-2026 Ecosystem2 Ltd
# SPDX-License-Identifier: AGPL-3.0-or-later

"""COG conversion at ingest: to_cog itself, and persist_climate_index's use of it and fallback."""

import logging

import numpy as np
import pytest
from rasterio.io import MemoryFile
from rio_cogeo.cogeo import cog_validate

from app.climate_indices import asset_service
from app.climate_indices.cog import to_cog
from app.climate_indices.models import AssetIngestRequest
from tests.rasters import NODATA, WGS84_ORIGIN, geotiff

RASTER_ID = "8f6a1a2e-3c1b-4f7e-9a51-2d0c6f3e9b10"
SOURCE_VALUES = {1.5, 2.5, 3.5, 4.5, 5.5}


def _validate(payload: bytes):
    with MemoryFile(payload) as memfile:
        return cog_validate(memfile.name, quiet=True)


def _open(payload: bytes):
    return MemoryFile(payload).open()


@pytest.fixture(scope="module")
def utm_raster() -> bytes:
    return geotiff("EPSG:32650", 1024)


@pytest.fixture(scope="module")
def utm_cog(utm_raster):
    return to_cog(utm_raster)


def test_utm_raster_becomes_a_valid_4326_cog(utm_cog):
    is_valid, errors, _ = _validate(utm_cog.payload)
    assert is_valid, errors
    assert utm_cog.crs == "EPSG:4326"
    with _open(utm_cog.payload) as src:
        assert src.crs.to_epsg() == 4326
        assert src.overviews(1), "expected at least one overview"
        assert src.block_shapes[0] == (512, 512)
        assert src.nodata == NODATA


def test_nearest_keeps_only_source_values(utm_cog):
    with _open(utm_cog.payload) as src:
        data = src.read(1)
    valid = data[data != NODATA]
    assert valid.size > 0
    assert set(np.unique(valid).tolist()) <= SOURCE_VALUES
    assert (data == NODATA).any(), "the NoData block should survive reprojection"


def test_4326_raster_is_not_reprojected():
    source = geotiff("EPSG:4326", 1024, origin=WGS84_ORIGIN)
    result = to_cog(source)
    is_valid, errors, _ = _validate(result.payload)
    assert is_valid, errors
    with _open(source) as src, _open(result.payload) as out:
        assert out.crs == src.crs
        assert out.bounds == pytest.approx(src.bounds)
        assert (out.width, out.height) == (src.width, src.height)


def test_raster_with_no_crs_raises():
    with pytest.raises(ValueError, match="no CRS"):
        to_cog(geotiff(None, 64))


class _FakeStore:
    """Records what was saved under each suffix, standing in for GCSBlobStore."""

    def __init__(self):
        self.saved: dict[str, bytes] = {}

    def save_bytes(self, payload, *, blob_id=None, suffix=".tif", content_type=None):
        self.saved[suffix] = bytes(payload)
        return f"gs://test-bucket/uploads/{blob_id}{suffix}"


class _FakeRepo:
    def __init__(self):
        self.records = []

    def upsert_asset(self, record):
        self.records.append(record)
        return "6566f0c2a1b2c3d4e5f60718", False


def _persist(payload: bytes):
    store, repo = _FakeStore(), _FakeRepo()
    request = AssetIngestRequest(index_type="weather.aridity.ppet", raster_id=RASTER_ID, filename="utm.tif")
    result = asset_service.persist_climate_index(payload, request, blob_store=store, repo=repo)
    return result, store


class _ConversionFailed(Exception):
    pass


def test_failed_conversion_stores_the_upload_and_warns(utm_raster, monkeypatch, caplog):
    def _raise(payload, **kwargs):
        raise _ConversionFailed("synthetic conversion failure")

    monkeypatch.setattr(asset_service, "to_cog", _raise)
    with caplog.at_level(logging.WARNING):
        result, store = _persist(utm_raster)

    assert store.saved[".cog.tif"] == utm_raster
    assert result.storage.cog.checksum == result.storage.raw.checksum
    assert result.storage.cog.crs == result.storage.raw.crs == "EPSG:32650"
    # Names the raster and the cause, so the test can't pass because something else threw
    warning = next(r for r in caplog.records if r.levelno == logging.WARNING)
    assert RASTER_ID in warning.getMessage()
    assert "synthetic conversion failure" in warning.getMessage()


def test_converted_cog_has_its_own_checksum_and_crs(utm_raster):
    result, store = _persist(utm_raster)

    assert store.saved[".cog.tif"] != utm_raster
    assert store.saved[".tif"] == utm_raster
    assert result.storage.cog.checksum != result.storage.raw.checksum
    assert result.storage.cog.size_bytes == len(store.saved[".cog.tif"])
    assert result.storage.cog.crs == "EPSG:4326"
    # The raw entry records the upload's own CRS, not the reprojected one
    assert result.storage.raw.crs == "EPSG:32650"
