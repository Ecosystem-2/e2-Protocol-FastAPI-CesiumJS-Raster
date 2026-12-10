# SPDX-FileCopyrightText: 2025-2026 Ecosystem2 Ltd
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Convert an uploaded GeoTIFF into a Cloud Optimised GeoTIFF (COG)."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from typing import Union

from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.io import MemoryFile
from rasterio.vrt import WarpedVRT
from rio_cogeo.cogeo import cog_translate, cog_validate
from rio_cogeo.profiles import cog_profiles

BytesLike = Union[bytes, bytearray, memoryview]


@dataclass(frozen=True)
class CogResult:
    """COG bytes and the CRS they're stored in."""

    payload: bytes
    crs: str | None
    crs_wkt: str | None


def _profile() -> dict:
    # Deflate with 512 px blocks, from the KB raster tile loading audit (B1)
    profile = cog_profiles.get("deflate")
    profile.update(blockxsize=512, blockysize=512)
    return profile


def _translate(source, profile: dict) -> bytes:
    """Write source as a COG and return its bytes.

    cog_translate wants a path for its output, so it writes to a temporary file.
    in_memory=True keeps its intermediate files in memory.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "out.cog.tif")
        cog_translate(
            source,
            path,
            profile,
            in_memory=True,
            overview_resampling="average",
            web_optimized=False,
            quiet=True,
        )
        is_valid, errors, _ = cog_validate(path, quiet=True)
        if not is_valid:
            raise ValueError(f"COG validation failed: {errors}")
        with open(path, "rb") as fh:
            return fh.read()


def to_cog(
    payload: BytesLike,
    *,
    dst_crs: str = "EPSG:4326",
    resampling: Resampling = Resampling.nearest,
) -> CogResult:
    """Reproject payload to dst_crs if needed and write it as a validated COG.

    Nearest resampling keeps the source's values, matching what ingest_upload uses
    for the stored min, max and mean. web_optimized stays off because it would
    reproject to EPSG:3857.
    """
    target = CRS.from_user_input(dst_crs)
    with MemoryFile(bytes(payload)) as memfile, memfile.open() as src:
        if src.crs is None:
            raise ValueError("Source raster has no CRS.")
        if src.crs == target:
            data = _translate(src, _profile())
        else:
            with WarpedVRT(src, crs=target, resampling=resampling, nodata=src.nodata) as vrt:
                data = _translate(vrt, _profile())
    return CogResult(payload=data, crs=dst_crs, crs_wkt=target.to_wkt())
