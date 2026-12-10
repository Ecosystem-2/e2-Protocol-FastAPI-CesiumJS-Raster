# SPDX-FileCopyrightText: 2025-2026 Ecosystem2 Ltd
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A saved selection's statistics point at the asset by rasterID, as the v1 schema requires."""

from types import SimpleNamespace

import pytest

from app.api.climate.endpoints import selections
from app.climate_indices.models import PolygonGeometry

RASTER_ID = "6022f18a-2ce5-404a-a22f-4ab97a8373dc"
OBJECT_ID = "69b2f0c4a1e2d3c4b5a69788"

ASSET = SimpleNamespace(
    id=OBJECT_ID,
    raster_id=RASTER_ID,
    index_type="ppet",
    units="mm",
    original_name="segama.tif",
    time_range=None,
    storage=SimpleNamespace(cog=SimpleNamespace(uri=f"gs://bucket/uploads/{RASTER_ID}.cog.tif", checksum=None)),
)


class FakeRepo:
    def get_asset(self, asset_id):
        return ASSET if asset_id == OBJECT_ID else None

    def get_asset_by_raster_id(self, raster_id):
        return ASSET if raster_id == RASTER_ID else None


@pytest.mark.parametrize("asked_with", [RASTER_ID, OBJECT_ID])
def test_statistics_carry_the_raster_id(monkeypatch, asked_with):
    monkeypatch.setattr(selections, "zonal_stats_from_cog", lambda uri, geom: {"count": 4, "min": 0.0, "max": 3.0, "mean": 1.5, "std": 1.0})
    square = PolygonGeometry(type="Polygon", coordinates=[[[117, 5], [117.1, 5], [117.1, 5.1], [117, 5.1], [117, 5]]])

    polygon = selections._build_polygon_with_stats(square, [asked_with], FakeRepo())

    assert [s.asset_ref for s in polygon.statistics] == [RASTER_ID]
    assert polygon.model_dump(by_alias=True)["statistics"][0]["assetRef"] == RASTER_ID
