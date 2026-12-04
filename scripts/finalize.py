#!/usr/bin/env python3
"""Labels every PMTiles archive, verifies it and writes manifest.json and the release notes.

Every archive gets three metadata keys: "wmap:kind" (overview or region), "wmap:region" (id
and Ukrainian and English names) and "wmap:osm_timestamp". manifest.json lists each file with
its size, SHA-256 and zoom range, and names the release the files belong to. Standard library
only.
"""

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

MANIFEST_FORMAT = 2
OVERVIEW = {"id": "overview", "file": "UA-overview", "name:uk": "Україна, огляд", "name:en": "Ukraine, overview"}
HEADER_BYTES = 127


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def zoom_range(path: Path) -> tuple[int, int]:
    """Minimum and maximum zoom from the PMTiles v3 header."""
    with path.open("rb") as f:
        header = f.read(HEADER_BYTES)
    if len(header) < HEADER_BYTES or header[:7] != b"PMTiles" or header[7] != 3:
        raise SystemExit(f"{path.name} is not a PMTiles version 3 archive")
    return header[100], header[101]


def label(pmtiles: str, archive: Path, entry: dict, kind: str, osm_timestamp: str) -> dict:
    shown = subprocess.run([pmtiles, "show", "--metadata", str(archive)], check=True, capture_output=True)
    metadata = json.loads(shown.stdout)
    metadata["wmap:kind"] = kind
    metadata["wmap:region"] = {key: entry[key] for key in ("id", "name:uk", "name:en")}
    metadata["wmap:osm_timestamp"] = osm_timestamp
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as f:
        json.dump(metadata, f, ensure_ascii=False)
    subprocess.run([pmtiles, "edit", str(archive), "--metadata", f.name], check=True)
    Path(f.name).unlink()
    subprocess.run([pmtiles, "verify", str(archive)], check=True)
    return metadata


def human_size(size: int) -> str:
    return f"{size / 2**20:,.1f} MB".replace(",", " ")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pmtiles", required=True, help="path to the go-pmtiles binary")
    parser.add_argument("--regions", required=True, type=Path, help="regions.json from regions.py")
    parser.add_argument("--out-dir", required=True, type=Path, help="directory with the .pmtiles files")
    parser.add_argument("--osm-timestamp", required=True)
    parser.add_argument("--planetiler-version", required=True)
    parser.add_argument("--release", required=True, help="tag of the release the files are published in")
    args = parser.parse_args()

    entries = [(OVERVIEW, "overview")]
    entries += [(region, "region") for region in json.loads(args.regions.read_text(encoding="utf-8"))]
    files = []
    attribution = ""
    for entry, kind in entries:
        archive = args.out_dir / f"{entry['file']}.pmtiles"
        if not archive.exists():
            raise SystemExit(f"{archive.name} is missing")
        metadata = label(args.pmtiles, archive, entry, kind, args.osm_timestamp)
        attribution = attribution or metadata.get("attribution", "")
        min_zoom, max_zoom = zoom_range(archive)
        files.append({
            "id": entry["id"],
            "kind": kind,
            "name:uk": entry["name:uk"],
            "name:en": entry["name:en"],
            "file": archive.name,
            "bytes": archive.stat().st_size,
            "sha256": sha256(archive),
            "min_zoom": min_zoom,
            "max_zoom": max_zoom,
        })

    manifest = {
        "format": MANIFEST_FORMAT,
        "release": args.release,
        "schema": "openmaptiles",
        "osm_timestamp": args.osm_timestamp,
        "planetiler_version": args.planetiler_version,
        "attribution": attribution,
        "files": files,
    }
    (args.out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    overview = files[0]
    lines = [
        f"Векторні тайли OpenStreetMap для України (схема OpenMapTiles), дані OSM на {args.osm_timestamp}.",
        f"Зібрано Planetiler {args.planetiler_version}. © OpenMapTiles © OpenStreetMap contributors (ODbL).",
        "",
        f"`{overview['file']}` — уся країна, масштаби {overview['min_zoom']}–{overview['max_zoom']}. "
        f"Файли областей — масштаби {files[1]['min_zoom']}–{files[1]['max_zoom']}.",
        "Розмір і SHA-256 кожного файлу — у manifest.json.",
        "",
        "| Район | Файл | Розмір |",
        "| --- | --- | --- |",
    ]
    lines += [f"| {f['name:uk']} | `{f['file']}` | {human_size(f['bytes'])} |" for f in files]
    (args.out_dir / "release-notes.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
