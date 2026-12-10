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
from app.climate_indices.cog import CogResult, to_cog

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


def build_storage(payload: BytesLike, raw_uri: str, cog: CogResult, cog_uri: str) -> AssetStorage:
    """Build the raw and COG storage entries in the v1 document shape.

    The raw entry describes the upload; the COG entry describes the converted file,
    or matches the raw entry exactly when conversion fell back to the upload's bytes.
    The checksum is a multihash, so matching checksums mark a COG still to convert.
    """
    raw_crs, raw_crs_wkt = source_crs(payload)
    raw = StorageInfo(
        uri=raw_uri,
        type="image/tiff",
        checksum=multihash(payload),
        size_bytes=len(payload),
        crs=raw_crs,
        crs_wkt=raw_crs_wkt,
    )
    cog_entry = StorageInfo(
        uri=cog_uri,
        type="image/tiff",
        checksum=multihash(cog.payload),
        size_bytes=len(cog.payload),
        crs=cog.crs,
        crs_wkt=cog.crs_wkt,
    )
    return AssetStorage(raw=raw, cog=cog_entry)


def convert_or_fallback(payload: BytesLike, raster_id: Optional[str]) -> CogResult:
    """Convert to a COG, or return the upload unchanged if that fails.

    The upload mustn't fail because of the conversion step. A fallback keeps the
    raw and COG checksums equal, which puts it in the next backfill.
    """
    try:
        return to_cog(payload)
    except Exception as exc:
        logger.warning(
            "COG conversion failed for raster_id=%s, storing raw bytes as .cog.tif: %s", raster_id, exc
        )
        crs, crs_wkt = source_crs(payload)
        return CogResult(payload=bytes(payload), crs=crs, crs_wkt=crs_wkt)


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
    cog = convert_or_fallback(payload, request.raster_id)
    cog_uri = blob_store.save_bytes(
        cog.payload, blob_id=request.raster_id, suffix=".cog.tif", content_type="image/tiff"
    )
    storage = build_storage(payload, raw_uri, cog, cog_uri)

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
