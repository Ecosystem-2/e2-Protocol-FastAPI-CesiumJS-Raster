# SPDX-FileCopyrightText: 2025-2026 Ecosystem2 Ltd
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The asset document the ingest writes must match the Insight API's v1 document schema.

Key sets are copied from Insight-Express.TS-1/src/schema/v1/assets.schema.ts and
common/storage.ts. Both are strict, so any key not listed here is a rejection.
The raster values come from migrated record d3bc2c5b-691c-4426-acf9-847d71e69997.
"""

import hashlib
import re
from datetime import datetime, timezone

from app.climate_indices.asset_service import build_storage
from app.climate_indices.cog import CogResult
from app.climate_indices.models import AssetRecord, AssetStyle, RasterSummary, TimeRange
from tests.rasters import WGS84_ORIGIN, geotiff

WGS84_WKT = 'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563,AUTHORITY["EPSG","7030"]],AUTHORITY["EPSG","6326"]],PRIMEM["Greenwich",0,AUTHORITY["EPSG","8901"]],UNIT["degree",0.0174532925199433,AUTHORITY["EPSG","9122"]],AXIS["Latitude",NORTH],AXIS["Longitude",EAST],AUTHORITY["EPSG","4326"]]'
RASTER_ID = "d3bc2c5b-691c-4426-acf9-847d71e69997"
BUCKET = "gs://unstable-e2-insight/uploads"
# A real EPSG:4326 GeoTIFF, since build_storage reads the raw CRS from its header
PAYLOAD = geotiff("EPSG:4326", 16, origin=WGS84_ORIGIN)

ASSET_KEYS = {
    "_id", "rasterID", "projectID", "userID", "title", "indexType", "units", "storage", "visability",
    "timeRange", "localeID", "siteID", "layer", "originalName", "originalFormat", "customGroup", "style",
    "raster", "location", "source", "license", "licenseUrl", "attribution", "createdAt", "updatedAt",
    "deletedAt",
}
EXPRESS_KEYS = {"localeID", "siteID", "visability"}
GEO_STORAGE_KEYS = {"uri", "type", "checksum", "sizeBytes", "crsWKT", "crs"}
RASTER_KEYS = {"dtype", "nodata", "min", "max", "mean", "std", "resolution", "sizes", "bounds"}
MULTIHASH = re.compile(r"^(1220[0-9a-f]{64}|1340[0-9a-f]{128}|d50110[0-9a-f]{32})$")
CRS_CODE = re.compile(r"^[A-Z][A-Z0-9-]*:[A-Za-z0-9._-]+$")
STORAGE_URI = re.compile(r"^(gs|s3)://[^/\s]+/\S+$")


def _document() -> dict:
    """Build the document exactly as persist_climate_index does, minus GCS and Mongo."""
    raster = RasterSummary.from_raster_metadata({
        "epsg": 4326,
        "crs": WGS84_WKT,
        "bounds": {"left": 117.45819325, "bottom": 4.7165274, "right": 118.82485991999998, "top": 5.5915274},
        "resolution": (0.008333333353658542, 0.008333333333333333),
        "sizes": {"band": 1, "y": 105, "x": 164},
        "dtype": "float32",
        "min": 0.0,
        "max": 7.0,
        "mean": 1.6439836025238037,
        "std": 1.5237550735473633,
        "time_extent": {"start": "2041-01-01", "end": "2070-12-31"},
    })
    # The fallback COG copies the upload, so both entries share one checksum, size and CRS
    cog = CogResult(payload=PAYLOAD, crs="EPSG:4326", crs_wkt=WGS84_WKT)
    storage = build_storage(PAYLOAD, f"{BUCKET}/{RASTER_ID}.tif", cog, f"{BUCKET}/{RASTER_ID}.cog.tif")
    record = AssetRecord(
        raster_id=RASTER_ID,
        index_type="weather.aridity.ppet",
        time_range=TimeRange(start=datetime(2041, 1, 1, tzinfo=timezone.utc), end=datetime(2070, 12, 31, tzinfo=timezone.utc)),
        units="1",
        title="Segama_All245_2041-2070_PPET_ConDryMth.tif",
        original_name="Segama_All245_2041-2070_PPET_ConDryMth.tif",
        user_id="01a21336-91fd-755b-9433-50575ffabe4f",
        project_id="f5a3b2c1-8d7e-4f6a-9b0c-1d2e3f4a5b6c",
        custom_group="SSP2_4.5_ConDryMth",
        style=AssetStyle(pallete="viridis"),
        storage=storage,
        raster=raster,
    )
    return record.to_document()


def test_top_level_keys_are_all_in_asset_shape():
    doc = _document()
    assert set(doc) <= ASSET_KEYS, set(doc) - ASSET_KEYS
    assert not set(doc) & EXPRESS_KEYS  # Express $sets these after ingest


def test_filename_is_gone_and_the_name_lives_in_original_name_and_title():
    doc = _document()
    assert "filename" not in doc
    assert doc["originalName"] == "Segama_All245_2041-2070_PPET_ConDryMth.tif"
    assert doc["title"] == doc["originalName"]


def test_storage_entries_have_type_and_no_kind():
    storage = _document()["storage"]
    assert set(storage) == {"raw", "cog"}
    for entry in storage.values():
        assert set(entry) <= GEO_STORAGE_KEYS, set(entry) - GEO_STORAGE_KEYS
        assert "kind" not in entry
        assert entry["type"] == "image/tiff"  # Same string the migration maps assets.storage.kind:gcs to
        assert STORAGE_URI.match(entry["uri"])
        assert entry["sizeBytes"] == len(PAYLOAD)


def test_uris_are_unchanged():
    storage = _document()["storage"]
    assert storage["raw"]["uri"] == f"{BUCKET}/{RASTER_ID}.tif"
    assert storage["cog"]["uri"] == f"{BUCKET}/{RASTER_ID}.cog.tif"


def test_checksum_is_a_sha256_multihash():
    expected = "1220" + hashlib.sha256(PAYLOAD).hexdigest()
    for entry in _document()["storage"].values():
        assert MULTIHASH.match(entry["checksum"])
        assert entry["checksum"] == expected


def test_crs_moved_from_raster_to_storage():
    doc = _document()
    for entry in doc["storage"].values():
        assert entry["crs"] == "EPSG:4326"
        assert CRS_CODE.match(entry["crs"])
        assert entry["crsWKT"] == WGS84_WKT
    assert "epsg" not in doc["raster"]
    assert "crsWKT" not in doc["raster"]


def test_raster_keys_are_all_in_raster_info():
    raster = _document()["raster"]
    assert set(raster) <= RASTER_KEYS, set(raster) - RASTER_KEYS
    assert "timeExtent" not in raster
    assert set(raster["sizes"]) <= {"band", "x", "y"}
    assert set(raster["bounds"]) <= {"left", "bottom", "right", "top"}


def test_raw_crs_is_the_uploads_own():
    # The RasterSummary describes the raster after reprojection to EPSG:4326, so the header is read instead
    utm = geotiff("EPSG:32650", 16)
    cog = CogResult(payload=PAYLOAD, crs="EPSG:4326", crs_wkt=WGS84_WKT)
    storage = build_storage(utm, f"{BUCKET}/{RASTER_ID}.tif", cog, f"{BUCKET}/{RASTER_ID}.cog.tif")
    assert storage.raw.crs == "EPSG:32650"
