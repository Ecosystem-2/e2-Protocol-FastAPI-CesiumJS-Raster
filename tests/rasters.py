# SPDX-FileCopyrightText: 2025-2026 Ecosystem2 Ltd
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Synthetic GeoTIFFs built in memory, so tests need no fixture files, GCS or Mongo."""

from __future__ import annotations

from typing import Optional

import numpy as np
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

NODATA = -9999.0

# 1 km cells over Borneo in UTM 50N, and roughly the same place in degrees
UTM50N_ORIGIN = (560000.0, 600000.0, 1000.0)
WGS84_ORIGIN = (117.5, 5.5, 0.008333333333333333)


def geotiff(
    crs: Optional[str] = "EPSG:32650",
    size: int = 1024,
    *,
    origin: tuple[float, float, float] = UTM50N_ORIGIN,
    tiled: bool = False,
) -> bytes:
    """A Float32 GeoTIFF with a handful of distinct values and a NoData block.

    Few distinct values make it easy to check that nearest resampling only ever
    writes values the source had. Untiled by default, like most uploads.
    """
    rng = np.random.default_rng(42)
    data = rng.choice(np.array([1.5, 2.5, 3.5, 4.5, 5.5], dtype="float32"), size=(size, size))
    data[: size // 8, : size // 8] = NODATA
    west, north, res = origin
    profile = {
        "driver": "GTiff",
        "width": size,
        "height": size,
        "count": 1,
        "dtype": "float32",
        "nodata": NODATA,
        "transform": from_origin(west, north, res, res),
        "tiled": tiled,
    }
    if crs:
        profile["crs"] = crs
    with MemoryFile() as memfile:
        with memfile.open(**profile) as dst:
            dst.write(data, 1)
        return memfile.read()
