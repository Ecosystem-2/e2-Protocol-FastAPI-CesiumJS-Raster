# SPDX-FileCopyrightText: 2025-2026 Ecosystem2 Ltd
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A saved selection carries one indexType and a timeRange spanning its assets; mixed metrics are refused."""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.api.climate.endpoints import selections
from app.climate_indices.models import TimeRange

SQUARE = json.dumps({"type": "Polygon", "coordinates": [[[117, 5], [117.1, 5], [117.1, 5.1], [117, 5.1], [117, 5]]]})


def _asset(raster_id, index_type, start_year, end_year):
    return SimpleNamespace(
        id=raster_id, raster_id=raster_id, index_type=index_type, units="mm", original_name=f"{raster_id}.tif",
        time_range=TimeRange(start=datetime(start_year, 1, 1), end=datetime(end_year, 12, 31)),
        storage=SimpleNamespace(cog=SimpleNamespace(uri=f"gs://bucket/uploads/{raster_id}.cog.tif", checksum=None)),
    )


ASSETS = {
    "baseline": _asset("baseline", "weather.aridity.ppet", 1981, 2010),
    "mid": _asset("mid", "weather.aridity.ppet", 2041, 2070),
    "late": _asset("late", "weather.aridity.ppet", 2071, 2100),
    "heat": _asset("heat", "weather.wbgt", 1981, 2010),
}


class FakeAssets:
    def get_asset(self, asset_id):
        return None

    def get_asset_by_raster_id(self, raster_id):
        return ASSETS.get(raster_id)


class FakeSelections:
    saved = []

    def save_selection(self, record):
        FakeSelections.saved.append(record)
        return "sel-1", False

    def get_selection(self, selection_id):
        return FakeSelections.saved[-1]


@pytest.fixture(autouse=True)
def _fakes(monkeypatch):
    FakeSelections.saved = []
    monkeypatch.setattr(selections, "AssetRepository", FakeAssets)
    monkeypatch.setattr(selections, "SelectionRepository", FakeSelections)
    monkeypatch.setattr(selections, "zonal_stats_from_cog", lambda uri, geom: {"count": 4, "min": 0.0, "max": 3.0, "mean": 1.5, "std": 1.0})


def _save(asset_ids):
    return asyncio.run(selections.save_selection(
        title="Segama", geometry=SQUARE, asset_ids=asset_ids, description=None, tags=None,
        locale_id=None, site_id=None, user_id=None, project_id=None, selection_id=None,
    ))


def test_single_metric_sets_index_type_and_time_range():
    _save("baseline")

    doc = FakeSelections.saved[0].model_dump(by_alias=True)
    assert doc["indexType"] == "weather.aridity.ppet"
    assert doc["timeRange"] == {"start": datetime(1981, 1, 1), "end": datetime(2010, 12, 31)}


def test_differing_ranges_span_earliest_start_to_latest_end():
    _save("mid,baseline,late")

    assert FakeSelections.saved[0].time_range == TimeRange(start=datetime(1981, 1, 1), end=datetime(2100, 12, 31))


def test_mixed_metrics_are_refused_before_anything_is_written():
    with pytest.raises(HTTPException) as refused:
        _save("baseline,heat")

    assert refused.value.status_code == 400
    assert refused.value.detail == "A selection can only hold one metric: weather.aridity.ppet, weather.wbgt"
    assert FakeSelections.saved == []


def test_no_usable_statistics_is_refused():
    with pytest.raises(HTTPException) as refused:
        _save("missing")

    assert refused.value.status_code == 400
    assert FakeSelections.saved == []
