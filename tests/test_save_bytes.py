# SPDX-FileCopyrightText: 2025-2026 Ecosystem2 Ltd
# SPDX-License-Identifier: AGPL-3.0-or-later

"""GCSBlobStore.save_bytes overwrites in place, without a gap where the object is missing."""

from app.climate_indices import blob_storage

RASTER_ID = "2b7f9c4e-5d1a-4e8b-b6f3-0a9c8d7e6f51"


class _ExistingBlob:
    """A GCS blob that already exists, recording whether anything deletes it."""

    size = generation = updated = None

    def __init__(self, calls: list[str]):
        self.calls = calls

    def exists(self):
        return True

    def delete(self):
        self.calls.append("delete")

    def upload_from_string(self, payload, content_type=None):
        self.calls.append("upload")

    def reload(self):
        pass


def test_save_bytes_overwrites_without_deleting_first(monkeypatch):
    # A delete before the upload leaves a gap where tiles for that raster fail
    calls: list[str] = []
    blob = _ExistingBlob(calls)
    store = object.__new__(blob_storage.GCSBlobStore)
    store.bucket_name, store.prefix = "test-bucket", "uploads"
    store._bucket = type("_Bucket", (), {"blob": lambda self, name: blob})()
    monkeypatch.setattr(blob_storage, "_clear_gdal_vsi_cache", lambda: None)

    uri = store.save_bytes(b"cog bytes", blob_id=RASTER_ID, suffix=".cog.tif")

    assert uri == f"gs://test-bucket/uploads/{RASTER_ID}.cog.tif"
    assert calls == ["upload"]
