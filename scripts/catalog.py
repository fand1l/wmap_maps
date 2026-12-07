#!/usr/bin/env python3
"""Writes catalog.json: every map file the app can download now, from all the releases.

The vector maps come from the newest maps-* release, which has all of them. Satellite imagery
is built region by region and a run can leave some out, so each region's imagery comes from the
newest imagery-* release that has it; the heights likewise from the dem-* releases. Every file
names the release to download it from.

The releases are read with the GitHub CLI (`gh api`), so GH_TOKEN must be set; their
manifest.json files are downloaded from the public release URLs. Standard library only.
"""

import argparse
import datetime as dt
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

CATALOG_FORMAT = 3
VECTOR_FORMAT = 2
IMAGERY_FORMAT = 1
DEM_FORMAT = 1
MAX_MANIFEST_BYTES = 1 << 20


def releases(repo: str) -> list[dict]:
    """Published releases, newest first."""
    shown = subprocess.run(
        [
            "gh", "api", "--paginate", f"repos/{repo}/releases?per_page=100",
            "--jq", ".[] | select(.draft == false and .prerelease == false)"
                    " | {tag: .tag_name, published: .published_at, assets: [.assets[] | {name, url: .browser_download_url}]}",
        ],
        check=True, capture_output=True, text=True,
    )
    found = [json.loads(line) for line in shown.stdout.splitlines() if line.strip()]
    found.sort(key=lambda release: release["published"], reverse=True)
    return found


def manifest(release: dict) -> dict | None:
    url = next((a["url"] for a in release["assets"] if a["name"] == "manifest.json"), None)
    if url is None:
        return None
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                return json.loads(response.read(MAX_MANIFEST_BYTES))
        except OSError as e:
            if attempt == 4:
                raise
            print(f"{url}: {e}, retrying", file=sys.stderr)
            time.sleep(10 * (attempt + 1))
    return None


def published(release: dict, file: dict) -> bool:
    return any(asset["name"] == file["file"] for asset in release["assets"])


def vector_set(all_releases: list[dict]) -> dict | None:
    for release in all_releases:
        if not release["tag"].startswith("maps-"):
            continue
        found = manifest(release)
        if not found or found.get("format") != VECTOR_FORMAT:
            continue
        files = [dict(f, release=release["tag"]) for f in found["files"] if published(release, f)]
        if len(files) != len(found["files"]):
            print(f"{release['tag']}: some files are missing, skipped", file=sys.stderr)
            continue
        return {
            "schema": found["schema"],
            "osm_timestamp": found["osm_timestamp"],
            "attribution": found["attribution"],
            "files": files,
        }
    return None


def newest_per_region(all_releases: list[dict], prefix: str, manifest_format: int, *keys: str) -> dict | None:
    """For each region the file of the newest release of its kind that has it, with the newest
    release's values of [keys] (such as the attribution)."""
    files, values = {}, {}
    for release in all_releases:
        if not release["tag"].startswith(prefix):
            continue
        found = manifest(release)
        if not found or found.get("format") != manifest_format:
            continue
        for key in keys:
            values.setdefault(key, found[key])
        for file in found["files"]:
            if file["id"] not in files and published(release, file):
                files[file["id"]] = dict(file, release=release["tag"])
    if not files:
        return None
    return {**values, "files": [files[key] for key in sorted(files)]}


def imagery_set(all_releases: list[dict]) -> dict | None:
    return newest_per_region(all_releases, "imagery-", IMAGERY_FORMAT, "attribution")


def dem_set(all_releases: list[dict]) -> dict | None:
    return newest_per_region(all_releases, "dem-", DEM_FORMAT, "attribution", "encoding")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    all_releases = releases(args.repo)
    catalog = {
        "format": CATALOG_FORMAT,
        "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    vector = vector_set(all_releases)
    if vector is None:
        sys.exit("No complete maps-* release with a manifest")
    catalog["vector"] = vector
    for name, found in (("imagery", imagery_set(all_releases)), ("dem", dem_set(all_releases))):
        if found is not None:
            catalog[name] = found
    args.out.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for name in ("vector", "imagery", "dem"):
        if name in catalog:
            print(f"{name}: {len(catalog[name]['files'])} files")


if __name__ == "__main__":
    main()
