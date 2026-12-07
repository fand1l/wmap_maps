#!/usr/bin/env python3
"""Writes one GeoJSON polygon per Ukrainian region for `pmtiles extract --region`.

Input is the GeoJSON that `osmium export` makes from the admin_level=4 relations of the
Ukraine extract. Output: <out_dir>/<file>.geojson for every region; regions.json, the list the
later steps iterate over; and regions.geojson, all of them in one FeatureCollection with their
names, simplified to about 50 m, which is published for the satellite imagery workflow and the
app. Standard library only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

# ISO 3166-2:UA — 24 oblasts, the Autonomous Republic of Crimea, Kyiv and Sevastopol.
EXPECTED_CODES = {
    "UA-05", "UA-07", "UA-09", "UA-12", "UA-14", "UA-18", "UA-21", "UA-23", "UA-26",
    "UA-30", "UA-32", "UA-35", "UA-40", "UA-43", "UA-46", "UA-48", "UA-51", "UA-53",
    "UA-56", "UA-59", "UA-61", "UA-63", "UA-65", "UA-68", "UA-71", "UA-74", "UA-77",
}


# In degrees: 50 m or less across Ukraine.
SIMPLIFY_TOLERANCE = 0.0005


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def simplify_ring(ring: list, tolerance: float) -> list:
    """Douglas-Peucker; a ring that would get too few points is kept as it is."""
    if len(ring) <= 4:
        return ring
    keep = [False] * len(ring)
    keep[0] = keep[-1] = True
    stack = [(0, len(ring) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = ring[a][0], ring[a][1]
        dx, dy = ring[b][0] - ax, ring[b][1] - ay
        length2 = dx * dx + dy * dy
        worst, index = -1.0, -1
        for i in range(a + 1, b):
            px, py = ring[i][0] - ax, ring[i][1] - ay
            t = 0.0 if length2 == 0 else max(0.0, min(1.0, (px * dx + py * dy) / length2))
            distance = (px - t * dx) ** 2 + (py - t * dy) ** 2
            if distance > worst:
                worst, index = distance, i
        if worst > tolerance * tolerance:
            keep[index] = True
            stack += [(a, index), (index, b)]
    simplified = [[round(p[0], 6), round(p[1], 6)] for p, kept in zip(ring, keep) if kept]
    return simplified if len(simplified) >= 4 else ring


def simplify(geometry: dict, tolerance: float) -> dict:
    if geometry["type"] == "Polygon":
        coordinates = [simplify_ring(ring, tolerance) for ring in geometry["coordinates"]]
    else:
        coordinates = [[simplify_ring(ring, tolerance) for ring in polygon] for polygon in geometry["coordinates"]]
    return {"type": geometry["type"], "coordinates": coordinates}


def pick_regions(features: list) -> dict:
    regions = {}
    for feature in features:
        props = feature.get("properties") or {}
        code = props.get("ISO3166-2", "")
        geometry = feature.get("geometry") or {}
        if (
            code not in EXPECTED_CODES
            or props.get("boundary") != "administrative"
            or props.get("admin_level") != "4"
            or geometry.get("type") not in ("Polygon", "MultiPolygon")
        ):
            continue
        if code in regions:
            print(f"warning: more than one boundary tagged {code}; keeping the first", file=sys.stderr)
            continue
        regions[code] = feature
    return regions


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("boundaries", type=Path, help="GeoJSON FeatureCollection from osmium export")
    parser.add_argument("out_dir", type=Path)
    args = parser.parse_args()

    features = json.loads(args.boundaries.read_text(encoding="utf-8"))["features"]
    regions = pick_regions(features)
    missing = sorted(EXPECTED_CODES - regions.keys())
    if missing:
        sys.exit("No usable boundary in the OSM extract for: " + ", ".join(missing))

    args.out_dir.mkdir(parents=True, exist_ok=True)
    index, outlines = [], []
    for code in sorted(regions):
        props = regions[code]["properties"]
        name_uk = props.get("name:uk") or props["name"]
        name_en = props.get("name:en") or name_uk
        file = f"{code}-{slug(name_en)}"
        region = {"type": "Feature", "properties": {"id": code}, "geometry": regions[code]["geometry"]}
        (args.out_dir / f"{file}.geojson").write_text(json.dumps(region), encoding="utf-8")
        entry = {"id": code, "file": file, "name:uk": name_uk, "name:en": name_en}
        index.append(entry)
        outlines.append({
            "type": "Feature",
            "properties": entry,
            "geometry": simplify(regions[code]["geometry"], SIMPLIFY_TOLERANCE),
        })

    (args.out_dir / "regions.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (args.out_dir / "regions.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": outlines}, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    print(f"{len(index)} regions")


if __name__ == "__main__":
    main()
