# SPDX-FileCopyrightText: 2025-2026 Ecosystem2 Ltd
# SPDX-FileCopyrightText: 2025-2026 Yang Zhang
# SPDX-License-Identifier: AGPL-3.0-or-later

"""MongoDB repository for asset documents."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Optional

from bson import ObjectId  # type: ignore

from app.core.logging import get_logger
from app.db.mongo import get_sync_client
from app.climate_indices.models import AssetRecord, StorageInfo

logger = get_logger(__name__)


def _get_collection():
    client = get_sync_client()
    db_name = os.getenv("MONGO_DB", "climate_indices")
    collection_name = os.getenv("MONGO_ASSETS_COLLECTION", "assets")
    return client[db_name][collection_name]


def storage_update_after_cog(
    cog: StorageInfo, raw_crs: Optional[str], raw_crs_wkt: Optional[str]
) -> dict[str, Any]:
    """The $set for a backfilled asset: storage.cog, the raw CRS and updatedAt, nothing else.

    Records written before the backfill hold the reprojected CRS in storage.raw
    rather than the upload's, so this corrects it alongside the new COG.
    """
    return {
        "storage.cog": cog.model_dump(by_alias=True, exclude_none=True),
        "storage.raw.crs": raw_crs,
        "storage.raw.crsWKT": raw_crs_wkt,
        "updatedAt": datetime.now(timezone.utc),
    }


class AssetRepository:
    """Synchronous Mongo repository for asset documents."""

    def __init__(self):
        self.collection = _get_collection()
        self._ensure_indexes()

    def _ensure_indexes(self) -> None:
        """Create indexes for efficient queries."""
        # Sparse unique index on rasterID (only indexes documents where rasterID exists)
        self.collection.create_index(
            [("rasterID", 1)],
            unique=True,
            sparse=True
        )
        # Non-unique index on filename for search (not upsert)
        # filename is from before the v1 field normalisation; that index is left for the post-migration clean-up
        self.collection.create_index([("filename", 1)])
        self.collection.create_index([("originalName", 1)])
        # Index on indexType for filtering
        self.collection.create_index([("indexType", 1)])
        # Index on createdAt for sorting
        self.collection.create_index([("createdAt", -1)])
        # Sparse indexes for ownership filtering
        self.collection.create_index([("userID", 1)], sparse=True)
        self.collection.create_index([("projectID", 1)], sparse=True)
        logger.debug("Ensured indexes for assets collection")

    def insert_asset(self, asset: AssetRecord) -> str:
        doc = asset.to_document()
        result = self.collection.insert_one(doc)
        asset_id = str(result.inserted_id)
        logger.info("Inserted asset %s into MongoDB", asset_id)
        return asset_id

    def upsert_asset(self, asset: AssetRecord) -> tuple[str, bool]:
        """
        Insert or update asset by raster_id.

        If the asset has a raster_id and an asset with the same raster_id exists,
        replace it entirely. Otherwise, insert a new asset.

        Returns:
            tuple[str, bool]: (asset_id, was_replaced)
                - asset_id: The MongoDB ObjectId as string
                - was_replaced: True if existing record was replaced, False if newly inserted
        """
        doc = asset.to_document()

        # Only upsert by rasterID if raster_id is provided
        existing = None
        if asset.raster_id:
            existing = self.collection.find_one({"rasterID": asset.raster_id})

        if existing:
            # Replace existing document, keeping the same _id
            asset_id = str(existing["_id"])
            doc["_id"] = existing["_id"]  # Preserve original _id
            doc["createdAt"] = existing.get("createdAt")  # Preserve creation timestamp
            doc["updatedAt"] = datetime.now(timezone.utc)  # Update modification timestamp

            self.collection.replace_one({"_id": existing["_id"]}, doc)
            logger.info("Replaced existing asset %s (rasterID: %s)", asset_id, asset.raster_id)
            return asset_id, True
        else:
            # Insert new document
            result = self.collection.insert_one(doc)
            asset_id = str(result.inserted_id)
            logger.info("Inserted new asset %s (raster_id: %s, originalName: %s)", asset_id, asset.raster_id, asset.original_name)
            return asset_id, False

    def get_asset(self, asset_id: str) -> Optional[AssetRecord]:
        try:
            oid = ObjectId(asset_id)
        except Exception:
            logger.warning("Invalid asset_id provided: %s", asset_id)
            return None
        doc = self.collection.find_one({"_id": oid})
        if not doc:
            return None
        # Cast ObjectId to string for Pydantic validation
        if "_id" in doc:
            doc["_id"] = str(doc["_id"])
        return AssetRecord.model_validate(doc)

    def list_assets(
        self,
        limit: int = 100,
        skip: int = 0,
        user_id: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> list[AssetRecord]:
        """List assets with pagination and optional ownership filtering."""
        query_filter: dict[str, Any] = {}
        if user_id:
            query_filter["userID"] = user_id
        if project_id:
            query_filter["projectID"] = project_id

        cursor = self.collection.find(query_filter).skip(skip).limit(limit).sort("createdAt", -1)
        assets = []
        for doc in cursor:
            if "_id" in doc:
                doc["_id"] = str(doc["_id"])
            assets.append(AssetRecord.model_validate(doc))
        logger.info("Retrieved %d assets (skip=%d, limit=%d, user_id=%s, project_id=%s)", len(assets), skip, limit, user_id, project_id)
        return assets

    def count_assets(self, user_id: Optional[str] = None, project_id: Optional[str] = None) -> int:
        """Count total number of assets, optionally filtered by ownership."""
        query_filter: dict[str, Any] = {}
        if user_id:
            query_filter["userID"] = user_id
        if project_id:
            query_filter["projectID"] = project_id
        return self.collection.count_documents(query_filter)

    def search_assets(self, query: str, limit: int = 20) -> list[AssetRecord]:
        """Search assets by filename, indexType, or units using fuzzy matching."""
        # Use MongoDB text search or regex for fuzzy matching
        search_filter = {
            "$or": [
                {"originalName": {"$regex": query, "$options": "i"}},
                {"indexType": {"$regex": query, "$options": "i"}},
                {"units": {"$regex": query, "$options": "i"}},
            ]
        }
        cursor = self.collection.find(search_filter).limit(limit).sort("createdAt", -1)
        assets = []
        for doc in cursor:
            if "_id" in doc:
                doc["_id"] = str(doc["_id"])
            assets.append(AssetRecord.model_validate(doc))
        logger.info("Found %d assets matching query '%s'", len(assets), query)
        return assets

    def get_asset_by_filename(self, filename: str) -> Optional[AssetRecord]:
        """Get asset by exact filename match."""
        doc = self.collection.find_one({"originalName": filename})
        if not doc:
            return None
        if "_id" in doc:
            doc["_id"] = str(doc["_id"])
        return AssetRecord.model_validate(doc)

    def get_asset_by_raster_id(self, raster_id: str) -> Optional[AssetRecord]:
        """Get asset by frontend-generated rasterID (UUID). Supports both camelCase and legacy snake_case field names."""
        doc = self.collection.find_one({"$or": [{"rasterID": raster_id}, {"raster_id": raster_id}]})
        if not doc:
            return None
        if "_id" in doc:
            doc["_id"] = str(doc["_id"])
        return AssetRecord.model_validate(doc)

    def list_assets_needing_cog(
        self, limit: Optional[int] = None, raster_id: Optional[str] = None
    ) -> list[AssetRecord]:
        """Assets whose .cog.tif is still a copy of the upload (raw and COG checksums match)."""
        query_filter: dict[str, Any] = {
            "storage.cog": {"$exists": True},
            "$expr": {"$eq": ["$storage.raw.checksum", "$storage.cog.checksum"]},
        }
        if raster_id:
            query_filter["rasterID"] = raster_id
        cursor = self.collection.find(query_filter).sort("createdAt", 1)
        if limit:
            cursor = cursor.limit(limit)
        assets = []
        for doc in cursor:
            doc["_id"] = str(doc["_id"])
            assets.append(AssetRecord.model_validate(doc))
        return assets

    def count_assets_without_cog(self, raster_id: Optional[str] = None) -> int:
        """Assets with no storage.cog at all, which list_assets_needing_cog can't select."""
        query_filter: dict[str, Any] = {"storage.cog": {"$exists": False}}
        if raster_id:
            query_filter["rasterID"] = raster_id
        return self.collection.count_documents(query_filter)

    def update_storage_after_cog(
        self,
        raster_id: str,
        cog: StorageInfo,
        raw_crs: Optional[str],
        raw_crs_wkt: Optional[str],
    ) -> bool:
        """Record a backfilled COG and correct the raw entry's CRS, leaving the rest of the asset alone."""
        update = storage_update_after_cog(cog, raw_crs, raw_crs_wkt)
        result = self.collection.update_one({"rasterID": raster_id}, {"$set": update})
        if result.matched_count == 0:
            logger.warning("Asset not found for COG update: rasterID=%s", raster_id)
            return False
        logger.info("Updated COG storage for rasterID=%s", raster_id)
        return True

    def delete_asset(self, asset_id: str) -> bool:
        """Delete asset by MongoDB ObjectId. Returns True if deleted."""
        try:
            oid = ObjectId(asset_id)
        except Exception:
            logger.warning("Invalid asset_id provided for deletion: %s", asset_id)
            return False

        result = self.collection.delete_one({"_id": oid})
        deleted = result.deleted_count > 0

        if deleted:
            logger.info("Deleted asset %s from MongoDB", asset_id)
        else:
            logger.warning("Asset not found for deletion: %s", asset_id)

        return deleted

    def update_asset_metadata(
        self,
        asset_id: str,
        *,
        index_type: Optional[str] = None,
        units: Optional[str] = None,
        user_id: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> Optional[AssetRecord]:
        """
        Update asset metadata fields (not file replacement).

        Only provided fields are updated; None values are ignored.
        Returns the updated asset, or None if not found.
        """
        try:
            oid = ObjectId(asset_id)
        except Exception:
            logger.warning("Invalid asset_id provided for update: %s", asset_id)
            return None

        update_fields: dict[str, Any] = {
            "updatedAt": datetime.now(timezone.utc)
        }

        if index_type is not None:
            update_fields["indexType"] = index_type
        if units is not None:
            update_fields["units"] = units
        if user_id is not None:
            update_fields["userID"] = user_id
        if project_id is not None:
            update_fields["projectID"] = project_id

        if len(update_fields) == 1:  # Only updatedAt
            logger.warning("No fields to update for asset %s", asset_id)
            return self.get_asset(asset_id)

        result = self.collection.update_one({"_id": oid}, {"$set": update_fields})

        if result.matched_count == 0:
            logger.warning("Asset not found for update: %s", asset_id)
            return None

        logger.info("Updated asset %s: %s", asset_id, list(update_fields.keys()))
        return self.get_asset(asset_id)
