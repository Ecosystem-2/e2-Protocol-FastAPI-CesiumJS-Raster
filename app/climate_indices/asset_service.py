# SPDX-FileCopyrightText: 2025-2026 Ecosystem2 Ltd
# SPDX-FileCopyrightText: 2025-2026 Yang Zhang
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Raster ingest and persistence service."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import BinaryIO, Optional, Union

from rasterio.io import MemoryFile

from app.core.logging import get_logger
from app.geotif_converter.raster_io import get_raster_metadata, read_geotiff

from app.climate_indices.models import (
    AssetIngestRequest,
    AssetIngestResult,
    AssetStorage,
    AssetPersistenceResult,
    AssetRecord,
    RasterSummary,
    StorageInfo,
)
from app.climate_indices.asset_repository import AssetRepository
from app.climate_indices.blob_storage import GCSBlobStore

PathLike = Union[str, Path]
BytesLike = Union[bytes, bytearray, memoryview]
GeoTiffSource = Union[PathLike, BytesLike, BinaryIO]

logger = get_logger(__name__)


def ingest_upload(source: GeoTiffSource, request: AssetIngestRequest) -> AssetIngestResult:
    """Load a GeoTIFF with existing geotif_converter utilities and return a serialisable summary.

    This wires the domain layer to the shared raster primitives without persisting anything yet.
    """
    raster = read_geotiff(source, masked=True, load=False, target_crs="EPSG:4326")
    raw_meta = get_raster_metadata(raster)

    summary = RasterSummary.from_raster_metadata(raw_meta)
    logger.info(
        "Ingested GeoTIFF for index %s with bounds %s and resolution %s",
        request.index_type,
        summary.bounds,
        summary.resolution,
    )

    return AssetIngestResult(asset=request, raster=summary)


def multihash(payload: BytesLike) -> str:
    # 1220 declares SHA-256 with a 32-byte digest
    return "1220" + hashlib.sha256(payload).hexdigest()


def source_crs(payload: BytesLike) -> tuple[Optional[str], Optional[str]]:
    """Read the upload's own CRS from its header.

    ingest_upload's RasterSummary describes the raster after reprojection to
    EPSG:4326, so it can't say what CRS the stored raw file is in.
    """
    with MemoryFile(bytes(payload)) as memfile, memfile.open() as src:
        if src.crs is None:
            return None, None
        epsg = src.crs.to_epsg()
        return (f"EPSG:{epsg}" if epsg else None), src.crs.to_wkt()


def build_storage(payload: BytesLike, raw_uri: str, cog_uri: str) -> AssetStorage:
    """Build the raw and COG storage entries in the v1 document shape.

    The .cog.tif is a copy of the raw file, so both share a checksum, size and CRS.
    The CRS is the upload's own, read from its header.
    """
    crs, crs_wkt = source_crs(payload)

    def entry(uri: str) -> StorageInfo:
        return StorageInfo(
            uri=uri,
            type="image/tiff",
            checksum=multihash(payload),
            size_bytes=len(payload),
            crs=crs,
            crs_wkt=crs_wkt,
        )

    return AssetStorage(raw=entry(raw_uri), cog=entry(cog_uri))


def persist_climate_index(
    payload: BytesLike,
    request: AssetIngestRequest,
    *,
    blob_store: GCSBlobStore,
    repo: AssetRepository,
) -> AssetPersistenceResult:
    """
    Persist an uploaded GeoTIFF: store blob, record metadata in Mongo, and return identifiers.

    If the request includes a raster_id and an asset with the same raster_id exists,
    it will be replaced. Otherwise, a new asset is created.
    """
    ingest = ingest_upload(payload, request)

    # Use raster_id for blob naming instead of original filename
    # Original filename is preserved in AssetRecord.original_name for reference
    raw_uri = blob_store.save_bytes(
        payload, blob_id=request.raster_id, suffix=".tif", content_type="image/tiff"
    )
    cog_uri = blob_store.save_bytes(
        payload, blob_id=request.raster_id, suffix=".cog.tif", content_type="image/tiff"
    )
    storage = build_storage(payload, raw_uri, cog_uri)

    record = AssetRecord(
        raster_id=request.raster_id,
        index_type=request.index_type,
        time_range=request.time_range,
        units=request.units,
        title=request.filename,
        original_name=request.filename,
        user_id=request.user_id,
        project_id=request.project_id,
        custom_group=request.custom_group,
        style=request.style,
        storage=storage,
        raster=ingest.raster,
    )

    # Use upsert to replace existing record if raster_id matches
    asset_id, was_replaced = repo.upsert_asset(record)

    if was_replaced:
        logger.info("Replaced existing asset %s with raster_id %s", asset_id, request.raster_id)

    return AssetPersistenceResult(
        asset=request,
        asset_id=asset_id,
        raster_id=request.raster_id,
        user_id=request.user_id,
        project_id=request.project_id,
        storage=storage,
        raster=ingest.raster,
        replaced=was_replaced
    )
