#!/usr/bin/env python3
"""Builds a satellite mosaic of one region from the latest clear Sentinel-2 views.

Each pixel comes from the most recent Sentinel-2 Level-2A scene in which the scene
classification (SCL) shows the ground there: vegetation, bare soil, water, snow or a dark
area, away from clouds and their shadows. The classification misses haze and small clouds
next to big ones, so the scenes that are clear over a whole block go first, newest first; then
those with some cloud there; then, for what is still empty, all of them, taking also what is
probably ground under haze. Last, what is still empty (often a bright roof the classification
took for a cloud) comes from the least cloudy scene that has data there. Only what no scene
covers within the period stays transparent. The colours are the true-colour image (TCI) that
ESA makes for every scene.

Output is an MBTiles file of WebP tiles in Web Mercator, zoom levels 8 to 14, covering the
region polygon plus one zoom-14 tile around it. Every zoom-10 tile is one block of 4096 x 4096
pixels, composited in its own process. A JSON summary next to it says which days the pixels
come from.

Needs python3-rasterio, python3-numpy and python3-pil (Ubuntu 24.04 packages).
"""

import argparse
import datetime as dt
import io
import json
import math
import multiprocessing
import os
import sqlite3
import sys
import time
import urllib.request
import zlib
from collections import Counter
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.features import rasterize
from rasterio.transform import Affine
from rasterio.vrt import WarpedVRT
from rasterio.warp import Resampling, transform_bounds, transform_geom

STAC_SEARCH = "https://earth-search.aws.element84.com/v1/search"
COLLECTION = "sentinel-2-l2a"
WEB_MERCATOR = "EPSG:3857"
WGS84 = "EPSG:4326"
HALF_WORLD = 20037508.342789244

MAX_ZOOM = 14
BLOCK_ZOOM = 10
MIN_ZOOM = 8
TILE = 256
BLOCK = TILE << (MAX_ZOOM - BLOCK_ZOOM)  # 4096 pixels: one zoom-10 tile at zoom 14

# Scene classification: 0 no data, 1 saturated, 2 dark area or topographic shadow, 3 cloud
# shadow, 4 vegetation, 5 not vegetated, 6 water, 7 unclassified, 8 and 9 cloud, 10 thin
# cirrus, 11 snow or ice.
CLEAR = (2, 4, 5, 6, 11)
HAZY = CLEAR + (7, 10)
CLOUDY = (3, 8, 9, 10)
# The passes: scenes in which at most this share of the block is cloudy (or unclassified), the
# classes taken, and how far to keep from anything cloudy, in output pixels (about 6.4 m at
# zoom 14 over Ukraine): cloud edges are hazy and their classification lags.
PASSES = (
    (0.10, CLEAR, 16),
    (0.40, CLEAR, 24),
    (1.00, HAZY, 24),
)

# A scene is read only if it fills at least this many pixels still empty.
MIN_GAIN = 4096
# Scenes this cloudy add next to nothing and cost a download.
MAX_CLOUD_COVER = 95
WEBP_QUALITY = 78

GDAL_ENV = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
    "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES",
    "GDAL_HTTP_MULTIPLEX": "YES",
    "GDAL_HTTP_MAX_RETRY": "5",
    "GDAL_HTTP_RETRY_DELAY": "3",
    "VSI_CACHE": "TRUE",
    "VSI_CACHE_SIZE": str(64 << 20),
}


def tile_size(zoom: int) -> float:
    return 2 * HALF_WORLD / (1 << zoom)


def tile_bounds(zoom: int, x: int, y: int) -> tuple[float, float, float, float]:
    """West, south, east and north of a tile, in Web Mercator metres."""
    size = tile_size(zoom)
    west = -HALF_WORLD + x * size
    north = HALF_WORLD - y * size
    return west, north - size, west + size, north


def covered_tiles(geometry: dict) -> set[tuple[int, int]]:
    """The zoom-14 tiles the region touches, and those next to them."""
    mercator = transform_geom(WGS84, WEB_MERCATOR, geometry)
    xs, ys = [], []

    def walk(coordinates):
        if isinstance(coordinates[0], (int, float)):
            xs.append(coordinates[0])
            ys.append(coordinates[1])
        else:
            for part in coordinates:
                walk(part)

    walk(mercator["coordinates"])
    size = tile_size(MAX_ZOOM)
    x0 = int((min(xs) + HALF_WORLD) // size) - 1
    x1 = int((max(xs) + HALF_WORLD) // size) + 1
    y0 = int((HALF_WORLD - max(ys)) // size) - 1
    y1 = int((HALF_WORLD - min(ys)) // size) + 1
    transform = Affine(size, 0, -HALF_WORLD + x0 * size, 0, -size, HALF_WORLD - y0 * size)
    mask = rasterize([mercator], out_shape=(y1 - y0 + 1, x1 - x0 + 1), transform=transform, all_touched=True, dtype="uint8")
    mask = dilate(mask.astype(bool), 1)
    rows, columns = np.nonzero(mask)
    return {(x0 + int(c), y0 + int(r)) for r, c in zip(rows, columns)}


def dilate(mask: np.ndarray, radius: int) -> np.ndarray:
    """Grows the true area by [radius] pixels in every direction (a square)."""

    def along(values: np.ndarray, axis: int) -> np.ndarray:
        n = values.shape[axis]
        sums = np.cumsum(values, axis=axis, dtype=np.int32)
        sums = np.concatenate([np.zeros_like(np.take(sums, [0], axis=axis)), sums], axis=axis)
        index = np.arange(n)
        upper = np.take(sums, np.minimum(index + radius + 1, n), axis=axis)
        lower = np.take(sums, np.maximum(index - radius, 0), axis=axis)
        return upper - lower > 0

    return along(along(mask, 0), 1)


def search(bbox: tuple[float, float, float, float], start: dt.datetime, end: dt.datetime) -> list[dict]:
    """Sentinel-2 L2A scenes over [bbox] (WGS 84) between the two times, newest first."""
    body = {
        "collections": [COLLECTION],
        "bbox": list(bbox),
        "datetime": f"{start:%Y-%m-%dT%H:%M:%SZ}/{end:%Y-%m-%dT%H:%M:%SZ}",
        "query": {"eo:cloud_cover": {"lt": MAX_CLOUD_COVER}},
        "sortby": [{"field": "properties.datetime", "direction": "desc"}],
        "limit": 200,
    }
    items, url = [], STAC_SEARCH
    while url:
        for attempt in range(5):
            try:
                request = urllib.request.Request(
                    url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST",
                )
                with urllib.request.urlopen(request, timeout=120) as response:
                    page = json.load(response)
                break
            except OSError as e:
                if attempt == 4:
                    raise
                print(f"search failed ({e}), retrying", file=sys.stderr)
                time.sleep(10 * (attempt + 1))
        items += page.get("features", [])
        url = None
        for link in page.get("links", []):
            if link.get("rel") == "next":
                # The next page is asked for with the same query plus a token.
                url, body = link["href"], {**body, **link.get("body", {})}
    return items


def scenes(items: list[dict]) -> list[dict]:
    """What the compositing needs of each STAC item, newest first, one per scene."""
    seen, picked = set(), []
    for item in items:
        assets = item.get("assets", {})
        visual, scl = assets.get("visual", {}).get("href"), assets.get("scl", {}).get("href")
        if not visual or not scl or not visual.startswith("https://") or not scl.startswith("https://"):
            continue
        if item["id"] in seen or item["properties"].get("eo:cloud_cover", 0) >= MAX_CLOUD_COVER:
            continue
        seen.add(item["id"])
        picked.append({
            "id": item["id"],
            "datetime": item["properties"]["datetime"],
            "bbox": item["bbox"],
            "visual": visual,
            "scl": scl,
        })
    # By id too, so that every region puts scenes of the same moment in the same order.
    picked.sort(key=lambda s: (s["datetime"], s["id"]), reverse=True)
    return picked


def overlaps(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def read_warped(href: str, transform: Affine, resampling: Resampling, bands: int) -> np.ndarray:
    """The file at [href] warped onto the block's grid; 0 where it has no data."""
    for attempt in range(4):
        try:
            with rasterio.open(href) as source:
                with WarpedVRT(
                    source, crs=WEB_MERCATOR, transform=transform, width=BLOCK, height=BLOCK,
                    resampling=resampling, src_nodata=0, nodata=0, warp_mem_limit=512,
                ) as vrt:
                    return vrt.read(list(range(1, bands + 1)))
        except rasterio.errors.RasterioIOError as e:
            if attempt == 3:
                raise
            print(f"{href}: {e}, retrying", file=sys.stderr)
            time.sleep(5 * (attempt + 1))
    raise AssertionError("unreachable")


def composite(block: tuple[int, int], tiles: list[tuple[int, int]], all_scenes: list[dict]) -> dict:
    """The block's pixels from the newest clear views, as tiles of every zoom from 14 to 10.

    The whole block is composited even where it is outside the region, so that a block two
    regions share comes out the same in both.
    """
    bx, by = block
    west, south, east, north = tile_bounds(BLOCK_ZOOM, bx, by)
    transform = Affine((east - west) / BLOCK, 0, west, 0, -(north - south) / BLOCK, north)
    lonlat = transform_bounds(WEB_MERCATOR, WGS84, west, south, east, north)

    wanted = np.zeros((BLOCK, BLOCK), dtype=bool)
    for x, y in tiles:
        col, row = (x - (bx << 4)) * TILE, (y - (by << 4)) * TILE
        wanted[row:row + TILE, col:col + TILE] = True

    rgb = np.zeros((3, BLOCK, BLOCK), dtype=np.uint8)
    filled = np.zeros((BLOCK, BLOCK), dtype=bool)
    days = Counter()

    def fill(scene: dict, take: np.ndarray) -> None:
        colour = read_warped(scene["visual"], transform, Resampling.bilinear, 3)
        take &= colour.any(axis=0)
        rgb[:, take] = colour[:, take]
        filled[take] = True
        gain = int(np.count_nonzero(take & wanted))
        if gain:
            days[scene["datetime"][:10]] += gain

    candidates = [s for s in all_scenes if overlaps(s["bbox"], lonlat)]
    # Per scene, how cloudy the block is in it (of the pixels with data) and its classification,
    # compressed; read only when a pass gets to the scene, as one or two scenes often do.
    views: dict[int, tuple[float, bytes] | None] = {}

    def view(index: int) -> tuple[float, bytes] | None:
        if index not in views:
            scl = read_warped(candidates[index]["scl"], transform, Resampling.nearest, 1)[0]
            data = np.count_nonzero(scl)
            views[index] = None if data == 0 else (
                np.count_nonzero(np.isin(scl, CLOUDY + (7,))) / data,
                zlib.compress(scl.tobytes(), 1),
            )
        return views[index]

    def unpack(packed: bytes) -> np.ndarray:
        return np.frombuffer(zlib.decompress(packed), dtype=np.uint8).reshape(BLOCK, BLOCK)

    with rasterio.Env(**GDAL_ENV):
        for limit, accepted, margin in PASSES:
            for index, scene in enumerate(candidates):
                if filled.all():
                    break
                seen = view(index)
                if seen is None or seen[0] > limit:
                    continue
                scl = unpack(seen[1])
                take = np.isin(scl, accepted) & ~filled
                if np.count_nonzero(take) < MIN_GAIN:
                    continue
                take &= ~dilate(np.isin(scl, CLOUDY), margin)
                if np.count_nonzero(take) < MIN_GAIN:
                    continue
                fill(scene, take)

        if not filled.all():
            # By then every scene has been seen. sorted() keeps the newest first among scenes
            # equally cloudy.
            for index in sorted((i for i in views if views[i]), key=lambda i: views[i][0]):
                take = (unpack(views[index][1]) != 0) & ~filled
                if take.any():
                    fill(candidates[index], take)
                if filled.all():
                    break

    tiles_out = encode_pyramid(block, tiles, rgb, filled)
    return {
        "block": block,
        "tiles": tiles_out["tiles"],
        "z10": tiles_out["z10"],
        "days": dict(days),
        "wanted": int(np.count_nonzero(wanted)),
        "filled": int(np.count_nonzero(filled & wanted)),
    }


def encode(image: Image.Image) -> bytes:
    out = io.BytesIO()
    if image.mode == "RGBA" and image.getextrema()[3][0] == 255:
        image = image.convert("RGB")
    image.save(out, "WEBP", quality=WEBP_QUALITY, method=4)
    return out.getvalue()


def shrink(image: Image.Image) -> Image.Image:
    """Half the size, averaging only the pixels that are there."""
    return image.convert("RGBa").resize((image.width // 2, image.height // 2), Image.Resampling.BOX).convert("RGBA")


def encode_pyramid(block, tiles, rgb, filled) -> dict:
    bx, by = block
    alpha = np.where(filled, 255, 0).astype(np.uint8)
    image = Image.fromarray(np.dstack([rgb[0], rgb[1], rgb[2], alpha]), "RGBA")
    present = {(x - (bx << 4), y - (by << 4)) for x, y in tiles}
    out = []
    for zoom in range(MAX_ZOOM, BLOCK_ZOOM - 1, -1):
        per_side = 1 << (zoom - BLOCK_ZOOM)
        for i, j in sorted(present):
            box = (i * TILE, j * TILE, (i + 1) * TILE, (j + 1) * TILE)
            tile = image.crop(box)
            if tile.getextrema()[3][1] == 0:
                continue
            out.append((zoom, (bx * per_side) + i, (by * per_side) + j, encode(tile)))
        if zoom == BLOCK_ZOOM:
            break
        image = shrink(image)
        present = {(i // 2, j // 2) for i, j in present}
    z10 = image if image.getextrema()[3][1] > 0 else None
    return {"tiles": out, "z10": z10.tobytes() if z10 else None}


def upper_zooms(z10_images: dict) -> list[tuple[int, int, int, bytes]]:
    """Zoom levels 9 down to 8, from the zoom-10 tiles."""
    out = []
    images = {key: Image.frombytes("RGBA", (TILE, TILE), data) for key, data in z10_images.items()}
    for zoom in range(BLOCK_ZOOM - 1, MIN_ZOOM - 1, -1):
        parents = {}
        for (x, y), image in images.items():
            parent = parents.setdefault((x // 2, y // 2), Image.new("RGBA", (2 * TILE, 2 * TILE)))
            parent.paste(image, ((x % 2) * TILE, (y % 2) * TILE))
        images = {key: shrink(image) for key, image in parents.items()}
        for (x, y), image in sorted(images.items()):
            if image.getextrema()[3][1] > 0:
                out.append((zoom, x, y, encode(image)))
    return out


def write_mbtiles(path: Path, tiles: list, metadata: dict) -> None:
    if path.exists():
        path.unlink()
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE metadata (name TEXT, value TEXT);"
        "CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB);"
        "CREATE UNIQUE INDEX tile_index ON tiles (zoom_level, tile_column, tile_row);"
    )
    db.executemany("INSERT INTO metadata VALUES (?, ?)", [(k, str(v)) for k, v in metadata.items()])
    # MBTiles counts rows from the south (TMS).
    db.executemany(
        "INSERT INTO tiles VALUES (?, ?, ?, ?)",
        [(z, x, (1 << z) - 1 - y, sqlite3.Binary(data)) for z, x, y, data in tiles],
    )
    db.commit()
    db.close()


def worker(arguments):
    return composite(*arguments)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--region", required=True, type=Path, help="GeoJSON Feature of the region")
    parser.add_argument("--out", required=True, type=Path, help="MBTiles file to write")
    parser.add_argument("--until", required=True, help="end of the period, ISO 8601 UTC; the same for every region")
    parser.add_argument("--days", type=int, default=120, help="length of the period")
    parser.add_argument("--items", type=Path, help="STAC items to use instead of searching (a JSON list)")
    parser.add_argument("--blocks", type=int, help="only the first N blocks, for a trial")
    parser.add_argument("--workers", type=int, default=os.cpu_count())
    args = parser.parse_args()

    feature = json.loads(args.region.read_text(encoding="utf-8"))
    geometry = feature.get("geometry", feature)
    tiles = covered_tiles(geometry)
    blocks = {}
    for x, y in tiles:
        blocks.setdefault((x >> 4, y >> 4), []).append((x, y))
    order = sorted(blocks)[: args.blocks] if args.blocks else sorted(blocks)
    print(f"{len(tiles)} tiles at zoom {MAX_ZOOM} in {len(order)} blocks", flush=True)

    # One search over all the blocks, so that a block shared with a neighbouring region gets
    # the same scenes there.
    west = min(tile_bounds(BLOCK_ZOOM, *b)[0] for b in order)
    south = min(tile_bounds(BLOCK_ZOOM, *b)[1] for b in order)
    east = max(tile_bounds(BLOCK_ZOOM, *b)[2] for b in order)
    north = max(tile_bounds(BLOCK_ZOOM, *b)[3] for b in order)
    bbox = transform_bounds(WEB_MERCATOR, WGS84, west, south, east, north)
    until = dt.datetime.fromisoformat(args.until.replace("Z", "+00:00")).astimezone(dt.timezone.utc)
    if args.items:
        items = json.loads(args.items.read_text(encoding="utf-8"))
    else:
        items = search(bbox, until - dt.timedelta(days=args.days), until)
    found = scenes(items)
    print(f"{len(found)} scenes", flush=True)

    all_tiles, z10, days = [], {}, Counter()
    wanted = filled = 0
    started = time.monotonic()
    with multiprocessing.get_context("spawn").Pool(args.workers) as pool:
        for n, result in enumerate(pool.imap_unordered(worker, [(b, blocks[b], found) for b in order]), 1):
            all_tiles += result["tiles"]
            if result["z10"]:
                z10[result["block"]] = result["z10"]
            days.update(result["days"])
            wanted += result["wanted"]
            filled += result["filled"]
            print(f"block {n}/{len(order)} {result['block']}: {result['filled'] / max(result['wanted'], 1):.1%} "
                  f"({time.monotonic() - started:.0f} s)", flush=True)
    all_tiles += upper_zooms(z10)

    dates = sorted(days)
    lon_west, lat_south, lon_east, lat_north = bbox
    metadata = {
        "name": feature.get("properties", {}).get("id", args.out.stem),
        "format": "webp",
        "type": "baselayer",
        "minzoom": MIN_ZOOM,
        "maxzoom": MAX_ZOOM,
        "bounds": f"{lon_west:.6f},{lat_south:.6f},{lon_east:.6f},{lat_north:.6f}",
        "attribution": "Contains modified Copernicus Sentinel data "
                       + "–".join(sorted({dates[0][:4], dates[-1][:4]})) if dates else "",
    }
    write_mbtiles(args.out, all_tiles, metadata)
    summary = {
        "captured_from": dates[0] if dates else None,
        "captured_to": dates[-1] if dates else None,
        "coverage": round(filled / wanted, 4) if wanted else 0,
        "days": dict(sorted(days.items())),
        "scenes": len(found),
        "tiles": len(all_tiles),
    }
    args.out.with_suffix(".json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "days"}), flush=True)


if __name__ == "__main__":
    main()
