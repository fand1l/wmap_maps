#!/usr/bin/env python3
"""Labels the height archives, verifies them and writes manifest.json and the notes.

Every archive gets the metadata keys "wmap:kind" (region), "wmap:layer" (dem), "wmap:region"
(id and Ukrainian and English names) and "wmap:encoding" (terrarium). manifest.json lists each
file with its size, SHA-256, zoom range and lowest and highest point. A region whose archive is
missing is left out and named in the notes. Standard library only.
"""

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

from imagery_finalize import WEBP, header, human_size, sha256

MANIFEST_FORMAT = 1
ENCODING = "terrarium"
# The notice the licence of the Copernicus DEM asks for with data that have been modified.
ATTRIBUTION = ("produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH "
               "2014-2018 provided under COPERNICUS by the European Union and ESA; all rights reserved")


def label(pmtiles: str, archive: Path, region: dict) -> None:
    shown = subprocess.run([pmtiles, "show", "--metadata", str(archive)], check=True, capture_output=True)
    metadata = json.loads(shown.stdout)
    metadata["wmap:kind"] = "region"
    metadata["wmap:layer"] = "dem"
    metadata["wmap:region"] = {key: region[key] for key in ("id", "name:uk", "name:en")}
    metadata["wmap:encoding"] = ENCODING
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as f:
        json.dump(metadata, f, ensure_ascii=False)
    subprocess.run([pmtiles, "edit", str(archive), "--metadata", f.name], check=True)
    Path(f.name).unlink()
    subprocess.run([pmtiles, "verify", str(archive)], check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pmtiles", required=True, help="path to the go-pmtiles binary")
    parser.add_argument("--regions", required=True, type=Path, help="regions.geojson from regions.py")
    parser.add_argument("--out-dir", required=True, type=Path, help="directory with the .pmtiles and .json files")
    parser.add_argument("--release", required=True, help="tag of the release the files are published in")
    parser.add_argument("--wanted", required=True, help="ids of the regions this run was to build, separated by spaces")
    args = parser.parse_args()

    wanted = set(args.wanted.split())
    regions = [f["properties"] for f in json.loads(args.regions.read_text(encoding="utf-8"))["features"]]
    files, missing = [], []
    for region in (region for region in regions if region["id"] in wanted):
        archive = args.out_dir / f"{region['file']}-dem.pmtiles"
        summary_path = args.out_dir / f"{region['file']}-dem.json"
        if not archive.exists() or not summary_path.exists():
            missing.append(region["name:uk"])
            continue
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        label(args.pmtiles, archive, region)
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
            "lowest": summary["lowest"],
            "highest": summary["highest"],
        })
    if not files:
        raise SystemExit("No region was built")

    manifest = {
        "format": MANIFEST_FORMAT,
        "release": args.release,
        "source": "Copernicus DEM GLO-30, 2021 release, on AWS",
        "encoding": ENCODING,
        "attribution": ATTRIBUTION,
        "files": files,
    }
    (args.out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    lines = [
        "Висоти Copernicus DEM GLO-30 (модель поверхні з кроком 30 м: висота землі, а в лісі й місті — "
        f"верхівок дерев і дахів). Масштаби {files[0]['min_zoom']}–{files[0]['max_zoom']}, тайли WebP без втрат "
        f"у кодуванні Terrarium. {ATTRIBUTION}.",
        "",
        "The organisations in charge of the Copernicus programme by law or by delegation do not incur any "
        "liability for any use of the Copernicus WorldDEM-30.",
        "",
        "Розмір і SHA-256 кожного файлу — у manifest.json.",
        "",
        "| Район | Файл | Розмір | Висоти, м |",
        "| --- | --- | --- | --- |",
    ]
    lines += [
        f"| {f['name:uk']} | `{f['file']}` | {human_size(f['bytes'])} | {f['lowest']:.0f} — {f['highest']:.0f} |"
        for f in files
    ]
    if missing:
        lines += ["", "Не зібрано: " + ", ".join(missing) + "."]
    (args.out_dir / "release-notes.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
