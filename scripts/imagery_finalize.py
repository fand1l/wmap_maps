#!/usr/bin/env python3
"""Labels the satellite imagery archives, verifies them and writes manifest.json and the notes.

Every archive gets the metadata keys "wmap:kind" (region), "wmap:layer" (imagery),
"wmap:region" (id and Ukrainian and English names) and "wmap:captured_from" and
"wmap:captured_to" (the days its pixels come from). manifest.json lists each file with its
size, SHA-256, zoom range, those days and the share of the region covered. A region whose
archive is missing (its job failed) is left out and named in the notes. Standard library only.
"""

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

MANIFEST_FORMAT = 1
HEADER_BYTES = 127
# PMTiles tile type 4.
WEBP = 4


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def header(path: Path) -> tuple[int, int, int]:
    """Tile type, minimum and maximum zoom from the PMTiles v3 header."""
    with path.open("rb") as f:
        data = f.read(HEADER_BYTES)
    if len(data) < HEADER_BYTES or data[:7] != b"PMTiles" or data[7] != 3:
        raise SystemExit(f"{path.name} is not a PMTiles version 3 archive")
    return data[99], data[100], data[101]


def attribution(years: list[str]) -> str:
    first, last = min(years), max(years)
    return f"Contains modified Copernicus Sentinel data {first if first == last else f'{first}–{last}'}"


def label(pmtiles: str, archive: Path, region: dict, summary: dict) -> None:
    shown = subprocess.run([pmtiles, "show", "--metadata", str(archive)], check=True, capture_output=True)
    metadata = json.loads(shown.stdout)
    metadata["wmap:kind"] = "region"
    metadata["wmap:layer"] = "imagery"
    metadata["wmap:region"] = {key: region[key] for key in ("id", "name:uk", "name:en")}
    metadata["wmap:captured_from"] = summary["captured_from"]
    metadata["wmap:captured_to"] = summary["captured_to"]
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as f:
        json.dump(metadata, f, ensure_ascii=False)
    subprocess.run([pmtiles, "edit", str(archive), "--metadata", f.name], check=True)
    Path(f.name).unlink()
    subprocess.run([pmtiles, "verify", str(archive)], check=True)


def human_size(size: int) -> str:
    return f"{size / 2**20:,.1f} MB".replace(",", " ")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pmtiles", required=True, help="path to the go-pmtiles binary")
    parser.add_argument("--regions", required=True, type=Path, help="regions.geojson from regions.py")
    parser.add_argument("--out-dir", required=True, type=Path, help="directory with the .pmtiles and .json files")
    parser.add_argument("--until", required=True)
    parser.add_argument("--days", required=True, type=int)
    parser.add_argument("--release", required=True, help="tag of the release the files are published in")
    parser.add_argument("--wanted", required=True, help="ids of the regions this run was to build, separated by spaces")
    args = parser.parse_args()

    wanted = set(args.wanted.split())
    regions = [f["properties"] for f in json.loads(args.regions.read_text(encoding="utf-8"))["features"]]
    regions = [region for region in regions if region["id"] in wanted]
    files, missing = [], []
    for region in regions:
        archive = args.out_dir / f"{region['file']}-sentinel2.pmtiles"
        summary_path = args.out_dir / f"{region['file']}-sentinel2.json"
        if not archive.exists() or not summary_path.exists():
            missing.append(region["name:uk"])
            continue
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        if not summary["captured_from"]:
            missing.append(region["name:uk"])
            continue
        label(args.pmtiles, archive, region, summary)
        tile_type, min_zoom, max_zoom = header(archive)
        if tile_type != WEBP:
            raise SystemExit(f"{archive.name}: tile type {tile_type}, not WebP")
        files.append({
            "id": region["id"],
            "kind": "region",
            "name:uk": region["name:uk"],
            "name:en": region["name:en"],
            "file": archive.name,
            "bytes": archive.stat().st_size,
            "sha256": sha256(archive),
            "min_zoom": min_zoom,
            "max_zoom": max_zoom,
            "captured_from": summary["captured_from"],
            "captured_to": summary["captured_to"],
            "coverage": summary["coverage"],
        })
    if not files:
        raise SystemExit("No region was built")

    years = [f[key][:4] for f in files for key in ("captured_from", "captured_to")]
    manifest = {
        "format": MANIFEST_FORMAT,
        "release": args.release,
        "source": "Sentinel-2 Level-2A, Earth Search (Element 84) on AWS",
        "until": args.until,
        "days": args.days,
        "attribution": attribution(years),
        "files": files,
    }
    (args.out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    lines = [
        "Супутникові знімки Sentinel-2 (Copernicus, рівень 2A), 10 м на піксель: кожен піксель — з найновішого "
        f"знімка, де там не було хмар, за {args.days} днів до {args.until[:10]}. Масштаби {files[0]['min_zoom']}–"
        f"{files[0]['max_zoom']}, тайли WebP. {manifest['attribution']}.",
        "",
        "Розмір і SHA-256 кожного файлу — у manifest.json.",
        "",
        "| Район | Файл | Розмір | Знімки | Покрито |",
        "| --- | --- | --- | --- | --- |",
    ]
    lines += [
        f"| {f['name:uk']} | `{f['file']}` | {human_size(f['bytes'])} | {f['captured_from']} — {f['captured_to']} "
        f"| {f['coverage']:.1%} |"
        for f in files
    ]
    if missing:
        lines += ["", "Не зібрано: " + ", ".join(missing) + "."]
    (args.out_dir / "release-notes.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
