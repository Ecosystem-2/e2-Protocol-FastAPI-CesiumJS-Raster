# SPDX-FileCopyrightText: 2025-2026 Ecosystem2 Ltd
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The COG backfill: which assets it selects, what it writes to Mongo, and how it handles failures."""

from datetime import datetime

from app.climate_indices.asset_repository import storage_update_after_cog
from app.climate_indices.backfill_cogs import _apply, needs_cog
from app.climate_indices.models import AssetRecord, AssetStorage, RasterSummary, StorageInfo
from tests.rasters import geotiff

RASTER_ID = "2b7f9c4e-5d1a-4e8b-b6f3-0a9c8d7e6f51"
BUCKET = "test-bucket"
PREFIX = "uploads"
RAW_URI = f"gs://{BUCKET}/{PREFIX}/{RASTER_ID}.tif"
COG_URI = f"gs://{BUCKET}/{PREFIX}/{RASTER_ID}.cog.tif"
SAME = "1220" + "a" * 64
OTHER = "1220" + "b" * 64


def _entry(uri: str, checksum: str | None) -> StorageInfo:
    return StorageInfo(uri=uri, checksum=checksum, size_bytes=100, crs="EPSG:4326")


def _asset(raw_checksum=SAME, cog_checksum=SAME, raster_id=RASTER_ID, cog_uri=COG_URI) -> AssetRecord:
    return AssetRecord(
        raster_id=raster_id,
        index_type="weather.aridity.ppet",
        storage=AssetStorage(raw=_entry(RAW_URI, raw_checksum), cog=_entry(cog_uri, cog_checksum)),
        raster=RasterSummary(),
    )


def test_needs_cog_matching_checksums():
    assert needs_cog(_asset(SAME, SAME)) is True


def test_needs_cog_different_checksums():
    assert needs_cog(_asset(SAME, OTHER)) is False


def test_needs_cog_no_cog_entry():
    asset = _asset()
    # model_construct skips validation, so a record with no cog entry can be built as Mongo might hold it
    asset.storage = AssetStorage.model_construct(raw=asset.storage.raw, cog=None)
    assert needs_cog(asset) is False


def test_storage_update_touches_only_cog_raw_crs_and_updated_at():
    cog = StorageInfo(uri=COG_URI, checksum=OTHER, size_bytes=50, crs="EPSG:4326", crs_wkt="WKT")
    update = storage_update_after_cog(cog, "EPSG:32650", "UTM WKT")
    assert set(update) == {"storage.cog", "storage.raw.crs", "storage.raw.crsWKT", "updatedAt"}
    assert update["storage.cog"]["checksum"] == OTHER
    assert update["storage.cog"]["sizeBytes"] == 50
    assert update["storage.raw.crs"] == "EPSG:32650"
    assert update["storage.raw.crsWKT"] == "UTM WKT"
    assert isinstance(update["updatedAt"], datetime)


class _FakeStore:
    bucket_name = BUCKET
    prefix = PREFIX

    def __init__(self, raw: bytes):
        self.raw = raw
        self.saved: dict[str, bytes] = {}

    def read_bytes(self, uri):
        return self.raw

    def save_bytes(self, payload, *, blob_id=None, suffix=".tif", content_type=None):
        uri = f"gs://{BUCKET}/{PREFIX}/{blob_id}{suffix}"
        self.saved[uri] = payload
        return uri


class _FakeRepo:
    def __init__(self):
        self.updates = []

    def update_storage_after_cog(self, raster_id, cog, raw_crs, raw_crs_wkt):
        self.updates.append((raster_id, cog, raw_crs, raw_crs_wkt))
        return True


def test_apply_converts_and_corrects_the_raw_crs():
    store, repo = _FakeStore(geotiff("EPSG:32650", 256)), _FakeRepo()
    assert _apply([_asset()], store, repo) == 0

    assert list(store.saved) == [COG_URI]
    raster_id, cog, raw_crs, raw_crs_wkt = repo.updates[0]
    assert raster_id == RASTER_ID
    assert cog.uri == COG_URI
    assert cog.checksum != SAME
    assert cog.crs == "EPSG:4326"
    assert raw_crs == "EPSG:32650"
    assert "32650" in raw_crs_wkt


def test_apply_skips_assets_already_converted():
    store, repo = _FakeStore(geotiff("EPSG:32650", 64)), _FakeRepo()
    assert _apply([_asset(SAME, OTHER)], store, repo) == 0
    assert store.saved == {}
    assert repo.updates == []


def test_apply_refuses_a_cog_uri_under_another_prefix(capsys):
    # A .env with a different GCS_PREFIX must not upload anywhere or touch Mongo
    store, repo = _FakeStore(geotiff("EPSG:32650", 64)), _FakeRepo()
    elsewhere = f"gs://{BUCKET}/other-prefix/{RASTER_ID}.cog.tif"
    assert _apply([_asset(cog_uri=elsewhere)], store, repo) == 1
    assert store.saved == {}
    assert repo.updates == []
    assert "failed=1" in capsys.readouterr().out


def test_apply_carries_on_after_a_failure_and_exits_non_zero(capsys):
    second = "9d3e2f1a-0b4c-4d5e-8f6a-7b8c9d0e1f2a"
    store, repo = _FakeStore(b"not a tiff"), _FakeRepo()
    assert _apply([_asset(), _asset(raster_id=second, cog_uri=COG_URI.replace(RASTER_ID, second))], store, repo) == 1
    assert repo.updates == []
    assert "converted=0 failed=2 skipped=0" in capsys.readouterr().out


def test_dry_run_counts_assets_with_no_cog_entry(capsys):
    from app.climate_indices.backfill_cogs import _dry_run

    assert _dry_run([], without_cog=3) == 0
    assert "skipped, no storage.cog: 3" in capsys.readouterr().out
