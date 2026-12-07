# SPDX-FileCopyrightText: 2025-2026 Ecosystem2 Ltd
# SPDX-License-Identifier: AGPL-3.0-or-later

"""to_gdal_path reads from fake-gcs-server under the emulator, and from /vsigs/ otherwise."""

from app.climate_indices.blob_storage import to_gdal_path

URI = "gs://e2-visengine-local/uploads/6022f18a-2ce5-404a-a22f-4ab97a8373dc.cog.tif"


def test_without_the_emulator_it_is_vsigs_as_before(monkeypatch):
    monkeypatch.delenv("STORAGE_EMULATOR_HOST", raising=False)
    assert to_gdal_path(URI) == "/vsigs/e2-visengine-local/uploads/6022f18a-2ce5-404a-a22f-4ab97a8373dc.cog.tif"


def test_an_empty_emulator_host_counts_as_unset(monkeypatch):
    monkeypatch.setenv("STORAGE_EMULATOR_HOST", "")
    assert to_gdal_path(URI).startswith("/vsigs/")


def test_with_the_emulator_it_is_vsicurl_to_the_encoded_media_url(monkeypatch):
    monkeypatch.setenv("STORAGE_EMULATOR_HOST", "http://gcs:4443")
    assert to_gdal_path(URI) == (
        "/vsicurl/http://gcs:4443/storage/v1/b/e2-visengine-local/o/"
        "uploads%2F6022f18a-2ce5-404a-a22f-4ab97a8373dc.cog.tif?alt=media"
    )


def test_an_emulator_host_without_a_scheme_gets_http(monkeypatch):
    monkeypatch.setenv("STORAGE_EMULATOR_HOST", "gcs:4443/")
    assert to_gdal_path(URI).startswith("/vsicurl/http://gcs:4443/storage/v1/b/")


def test_object_names_are_encoded_whole(monkeypatch):
    monkeypatch.setenv("STORAGE_EMULATOR_HOST", "http://gcs:4443")
    path = to_gdal_path("gs://bucket/a dir/b+c#d.tif")
    assert path.endswith("/o/a%20dir%2Fb%2Bc%23d.tif?alt=media")


def test_non_gcs_paths_pass_through(monkeypatch):
    monkeypatch.setenv("STORAGE_EMULATOR_HOST", "http://gcs:4443")
    assert to_gdal_path("/tmp/local.tif") == "/tmp/local.tif"
