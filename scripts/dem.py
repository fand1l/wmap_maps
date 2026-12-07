#!/usr/bin/env python3
"""Builds the heights of one region from the Copernicus DEM (GLO-30) as map tiles.

The Copernicus DEM is a surface model with a cell of one arc second (about 30 m): it gives the
height of the ground where it is bare, and of the tops of forests and buildings where they
stand. Its 1° tiles lie as Cloud Optimized GeoTIFFs in a public AWS bucket.

The heights are warped (bilinear) onto Web Mercator at zoom 12, about 24 m a pixel at 50° N,
rounded to STEP metres and written as Terrarium-encoded RGB in lossless WebP: height =
R * 256 + G + B / 256 - 32768. MapLibre draws hillshading from them, and the app reads them for
heights, contours, profiles and lines of sight. Lower zooms down to 8 are means of four. Sea
and anything outside the DEM tiles is 0 m; where the region's blocks leave part of a tile of
zoom 9 or 8 empty, the heights round it are spread into it, so that no cliff rings the region
in the shading.

Output is an MBTiles file covering the region polygon plus one zoom-14 tile around it; every
zoom-10 tile is one block of 1024 x 1024 pixels, made in its own process. A JSON summary next
to it gives the lowest and highest point.

Needs python3-rasterio, python3-numpy and python3-pil (Ubuntu 24.04 packages).
"""

import argparse
import io
import json
import math
import multiprocessing
import os
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.transform import Affine
from rasterio.vrt import WarpedVRT
from rasterio.warp import Resampling, transform_bounds

from imagery import GDAL_ENV, TILE, WEB_MERCATOR, WGS84, covered_tiles, tile_bounds, write_mbtiles

BUCKET = "https://copernicus-dem-30m.s3.amazonaws.com"
MAX_ZOOM = 12
BLOCK_ZOOM = 10
MIN_ZOOM = 8
BLOCK = TILE << (MAX_ZOOM - BLOCK_ZOOM)  # 1024 pixels: one zoom-10 tile at zoom 12
STEP = 0.25  # metres: finer than the DEM is accurate, and the fraction stays easy to compress
NODATA = -32768.0
# The notice the licence of the Copernicus DEM asks for with data that have been modified.
ATTRIBUTION = ("produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH "
               "2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved")


def source_name(lat: int, lon: int) -> str:
    ns = f"N{lat:02d}" if lat >= 0 else f"S{-lat:02d}"
    ew = f"E{lon:03d}" if lon >= 0 else f"W{-lon:03d}"
    return f"Copernicus_DSM_COG_10_{ns}_00_{ew}_00_DEM"


def source_tiles(names: set[str], west: float, south: float, east: float, north: float) -> list[str]:
    """URLs of the DEM tiles over a box in degrees; the sea has none."""
    urls = []
    for lat in range(math.floor(south), math.ceil(north)):
        for lon in range(math.floor(west), math.ceil(east)):
            name = source_name(lat, lon)
            if name in names:
                urls.append(f"/vsicurl/{BUCKET}/{name}/{name}.tif")
    return urls


def read_heights(urls: list[str], transform: Affine) -> np.ndarray:
    """The block's heights in metres from the DEM tiles over it; 0 where there are none."""
    heights = np.full((BLOCK, BLOCK), NODATA, dtype=np.float32)
    for url in urls:
        for attempt in range(4):
            try:
                with rasterio.open(url) as source, WarpedVRT(
                    source, crs=WEB_MERCATOR, transform=transform, width=BLOCK, height=BLOCK,
                    resampling=Resampling.bilinear, nodata=NODATA, dtype="float32", warp_mem_limit=256,
                ) as vrt:
                    part = vrt.read(1)
                break
            except rasterio.errors.RasterioIOError as e:
                if attempt == 3:
                    raise
                print(f"{url}: {e}, retrying", file=sys.stderr)
                time.sleep(5 * (attempt + 1))
        heights = np.where(part != NODATA, part, heights)
    return np.where(heights != NODATA, heights, 0.0).astype(np.float32)


def encode(heights: np.ndarray) -> bytes:
    """Terrarium RGB in lossless WebP."""
    value = np.round(heights / STEP) * STEP + 32768.0
    whole = np.floor(value)
    rgb = np.dstack([whole // 256, whole % 256, np.round((value - whole) * 256)]).astype(np.uint8)
    out = io.BytesIO()
    Image.fromarray(rgb, "RGB").save(out, "WEBP", lossless=True, quality=100, method=4)
    return out.getvalue()


def shrink(heights: np.ndarray) -> np.ndarray:
    """Half the size, each pixel the mean of four."""
    h, w = heights.shape
    return heights.reshape(h // 2, 2, w // 2, 2).mean(axis=(1, 3), dtype=np.float64).astype(np.float32)


def block_tiles(block: tuple[int, int], wanted: list[tuple[int, int]], names: set[str]) -> dict:
    """The tiles of one zoom-10 block at zooms 12 to 10, and its heights at zoom 10 for those above."""
    west, south, east, north = tile_bounds(BLOCK_ZOOM, *block)
    transform = Affine((east - west) / BLOCK, 0, west, 0, -(north - south) / BLOCK, north)
    lon_west, lat_south, lon_east, lat_north = transform_bounds(WEB_MERCATOR, WGS84, west, south, east, north)
    with rasterio.Env(**GDAL_ENV):
        heights = read_heights(source_tiles(names, lon_west, lat_south, lon_east, lat_north), transform)

    tiles = []
    level = heights
    keep = set(wanted)
    for zoom in range(MAX_ZOOM, BLOCK_ZOOM - 1, -1):
        span = TILE << (zoom - BLOCK_ZOOM)
        per_side = span // TILE
        for row in range(per_side):
            for column in range(per_side):
                x, y = block[0] * per_side + column, block[1] * per_side + row
                if (x, y) in keep:
                    piece = level[row * TILE:(row + 1) * TILE, column * TILE:(column + 1) * TILE]
                    tiles.append((zoom, x, y, encode(piece)))
        keep = {(x // 2, y // 2) for x, y in keep}
        if zoom > BLOCK_ZOOM:
            level = shrink(level)
    return {"block": block, "tiles": tiles, "z10": level, "low": float(heights.min()), "high": float(heights.max())}


def fill_gaps(heights: np.ndarray) -> np.ndarray:
    """NaN filled from the nearest known heights, a pixel a pass; all NaN becomes 0."""
    known = ~np.isnan(heights)
    if not known.any():
        return np.zeros_like(heights)
    filled = np.where(known, heights, 0.0).astype(np.float64)
    while not known.all():
        values = np.pad(filled, 1)
        weights = np.pad(known.astype(np.float64), 1)
        total = values[:-2, 1:-1] + values[2:, 1:-1] + values[1:-1, :-2] + values[1:-1, 2:]
        count = weights[:-2, 1:-1] + weights[2:, 1:-1] + weights[1:-1, :-2] + weights[1:-1, 2:]
        grow = ~known & (count > 0)
        filled[grow] = total[grow] / count[grow]
        known |= grow
    return filled.astype(np.float32)


def upper_zooms(z10: dict) -> list[tuple[int, int, int, bytes]]:
    """Zoom levels 9 down to 8, from the zoom-10 heights."""
    out = []
    levels = z10
    for zoom in range(BLOCK_ZOOM - 1, MIN_ZOOM - 1, -1):
        parents = {}
        for (x, y), heights in levels.items():
            parent = parents.setdefault((x // 2, y // 2), np.full((2 * TILE, 2 * TILE), np.nan, dtype=np.float32))
            parent[(y % 2) * TILE:(y % 2 + 1) * TILE, (x % 2) * TILE:(x % 2 + 1) * TILE] = heights
        # A quarter without a block of the region would be a cliff down to 0 m in the shading.
        levels = {key: shrink(fill_gaps(heights)) for key, heights in parents.items()}
        out += [(zoom, x, y, encode(heights)) for (x, y), heights in sorted(levels.items())]
    return out


def worker(arguments):
    return block_tiles(*arguments)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--region", required=True, type=Path, help="GeoJSON Feature of the region")
    parser.add_argument("--out", required=True, type=Path, help="MBTiles file to write")
    parser.add_argument("--blocks", type=int, help="only the first N blocks, for a trial")
    parser.add_argument("--workers", type=int, default=os.cpu_count())
    args = parser.parse_args()

    feature = json.loads(args.region.read_text(encoding="utf-8"))
    geometry = feature.get("geometry", feature)
    shift = 14 - MAX_ZOOM
    tiles = {(x >> shift, y >> shift) for x, y in covered_tiles(geometry)}
    blocks = {}
    for x, y in tiles:
        blocks.setdefault((x >> (MAX_ZOOM - BLOCK_ZOOM), y >> (MAX_ZOOM - BLOCK_ZOOM)), []).append((x, y))
    order = sorted(blocks)[: args.blocks] if args.blocks else sorted(blocks)
    print(f"{len(tiles)} tiles at zoom {MAX_ZOOM} in {len(order)} blocks", flush=True)

    with urllib.request.urlopen(f"{BUCKET}/tileList.txt", timeout=60) as response:
        names = set(response.read().decode("ascii").split())

    all_tiles, z10 = [], {}
    low, high = math.inf, -math.inf
    started = time.monotonic()
    with multiprocessing.get_context("spawn").Pool(args.workers) as pool:
        for n, result in enumerate(pool.imap_unordered(worker, [(b, blocks[b], names) for b in order]), 1):
            all_tiles += result["tiles"]
            z10[result["block"]] = result["z10"]
            low, high = min(low, result["low"]), max(high, result["high"])
            print(f"block {n}/{len(order)} {result['block']} ({time.monotonic() - started:.0f} s)", flush=True)
    all_tiles += upper_zooms(z10)

    west = min(tile_bounds(BLOCK_ZOOM, *b)[0] for b in order)
    south = min(tile_bounds(BLOCK_ZOOM, *b)[1] for b in order)
    east = max(tile_bounds(BLOCK_ZOOM, *b)[2] for b in order)
    north = max(tile_bounds(BLOCK_ZOOM, *b)[3] for b in order)
    lon_west, lat_south, lon_east, lat_north = transform_bounds(WEB_MERCATOR, WGS84, west, south, east, north)
    metadata = {
        "name": feature.get("properties", {}).get("id", args.out.stem),
        "format": "webp",
        "type": "overlay",
        "encoding": "terrarium",
        "minzoom": MIN_ZOOM,
        "maxzoom": MAX_ZOOM,
        "bounds": f"{lon_west:.6f},{lat_south:.6f},{lon_east:.6f},{lat_north:.6f}",
        "attribution": ATTRIBUTION,
    }
    write_mbtiles(args.out, all_tiles, metadata)
    summary = {"lowest": round(low, 1), "highest": round(high, 1), "tiles": len(all_tiles)}
    args.out.with_suffix(".json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
