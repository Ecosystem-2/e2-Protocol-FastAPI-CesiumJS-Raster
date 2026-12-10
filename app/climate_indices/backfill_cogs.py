# SPDX-FileCopyrightText: 2025-2026 Ecosystem2 Ltd
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Convert stored .cog.tif copies into real COGs.

Run locally with a .env pointing at production. Dry run by default:

    uv run python -m app.climate_indices.backfill_cogs
    uv run python -m app.climate_indices.backfill_cogs --raster-id <uuid> --apply
    uv run python -m app.climate_indices.backfill_cogs --limit 5 --apply
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Optional

from dotenv import load_dotenv

from app.climate_indices.models import AssetRecord, StorageInfo
from app.core.logging import get_logger

logger = get_logger(__name__)


def needs_cog(asset: AssetRecord) -> bool:
    """The same rule as list_assets_needing_cog: the .cog.tif is still a copy of the upload."""
    storage = asset.storage
    if storage is None or storage.cog is None:
        return False
    return storage.raw.checksum == storage.cog.checksum


def _real_crs(uri: str) -> str:
    """Read the raw file's CRS from its header over /vsigs/, without downloading it."""
    import rasterio  # type: ignore

    from app.climate_indices.blob_storage import to_gdal_path

    with rasterio.open(to_gdal_path(uri)) as src:
        if src.crs is None:
            return "none"
        epsg = src.crs.to_epsg()
        return f"EPSG:{epsg}" if epsg else "custom"


def _dry_run(assets: list[AssetRecord], without_cog: int) -> int:
    total = 0
    for asset in assets:
        raw = asset.storage.raw
        try:
            real = _real_crs(raw.uri)
        except Exception as exc:
            real = f"unreadable ({exc})"
        flag = "" if real == "EPSG:4326" else "  <- stats will change"
        size = raw.size_bytes or 0
        total += size
        print(f"{asset.raster_id}  stored={raw.crs}  real={real}  {size:,} bytes{flag}")
    print(f"{len(assets)} assets, {total:,} bytes of raw rasters to download")
    # Never selected, so say how many there are rather than leave them unnoticed
    print(f"skipped, no storage.cog: {without_cog}")
    return 0


def _expected_cog_uri(store, raster_id: str) -> str:
    name = f"{store.prefix}/{raster_id}.cog.tif" if store.prefix else f"{raster_id}.cog.tif"
    return f"gs://{store.bucket_name}/{name}"


def _convert(asset: AssetRecord, store, repo) -> None:
    """Convert one asset and correct its raw CRS.

    The COG goes to GCS before Mongo, so a failure between the two leaves it selected.
    The raw CRS is read from the downloaded header, the same as the dry run reads it.
    """
    from app.climate_indices.asset_service import multihash, source_crs
    from app.climate_indices.cog import to_cog

    target = _expected_cog_uri(store, asset.raster_id)
    if target != asset.storage.cog.uri:
        # A different GCS_PREFIX or bucket would write the COG somewhere the asset doesn't point
        raise ValueError(f"would write {target}, but storage.cog.uri is {asset.storage.cog.uri}")
    raw = store.read_bytes(asset.storage.raw.uri)
    raw_crs, raw_crs_wkt = source_crs(raw)
    cog = to_cog(raw)
    uri = store.save_bytes(cog.payload, blob_id=asset.raster_id, suffix=".cog.tif", content_type="image/tiff")
    entry = StorageInfo(
        uri=uri,
        type="image/tiff",
        checksum=multihash(cog.payload),
        size_bytes=len(cog.payload),
        crs=cog.crs,
        crs_wkt=cog.crs_wkt,
    )
    if not repo.update_storage_after_cog(asset.raster_id, entry, raw_crs, raw_crs_wkt):
        raise ValueError("asset disappeared from Mongo before its record was updated")


def _apply(assets: list[AssetRecord], store, repo) -> int:
    converted = failed = skipped = 0
    for asset in assets:
        if not asset.raster_id or not needs_cog(asset):
            skipped += 1
            continue
        try:
            _convert(asset, store, repo)
            converted += 1
            print(f"converted {asset.raster_id}")
        except Exception as exc:
            failed += 1
            logger.error("Backfill failed for raster_id=%s: %s", asset.raster_id, exc)
    print(f"converted={converted} failed={failed} skipped={skipped}")
    return 1 if failed else 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Convert stored .cog.tif copies into real COGs.")
    parser.add_argument("--apply", action="store_true", help="Convert and upload. Without it, only list.")
    parser.add_argument("--limit", type=int, default=None, help="Convert at most N assets.")
    parser.add_argument("--raster-id", default=None, help="Convert only this rasterID.")
    args = parser.parse_args(argv)

    load_dotenv()
    from app.climate_indices.asset_repository import AssetRepository
    from app.climate_indices.blob_storage import GCSBlobStore

    repo = AssetRepository()
    assets = repo.list_assets_needing_cog(limit=args.limit, raster_id=args.raster_id)
    if not args.apply:
        return _dry_run(assets, repo.count_assets_without_cog(raster_id=args.raster_id))

    bucket = os.getenv("GCS_BUCKET")
    if not bucket:
        print("GCS_BUCKET is not set", file=sys.stderr)
        return 1
    store = GCSBlobStore(bucket=bucket, prefix=os.getenv("GCS_PREFIX", "").strip("/"))
    return _apply(assets, store, repo)


if __name__ == "__main__":
    sys.exit(main())
