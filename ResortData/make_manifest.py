#!/usr/bin/env python3
"""Writes manifest.json and the release notes for a monthly resort data release.

    python3 ResortData/make_manifest.py out data-2027-01-02-0417

`out` holds resorts.json and pistes.pack (from build_index.py and build_pistes.py). The app
downloads manifest.json first (a few hundred bytes) and the two data files only when the data is
newer than what it has; it checks each file's size and SHA-256 before using it.

Stops with an error, so nothing is published, when the data looks broken: far fewer resorts
than usual, or a resort list and piste maps that don't belong together.

Standard library only.
"""

import hashlib
import json
import sys
from pathlib import Path

FILES = ("resorts.json", "pistes.pack")
MIN_RESORTS = 3500  # about 4,300 today; far fewer means something went wrong upstream


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_pack_header(path):
    with open(path, "rb") as f:
        if f.read(8) != b"SKIPACK1":
            sys.exit(f"{path} is not a piste pack")
        length = int.from_bytes(f.read(4), "big")
        return json.loads(f.read(length))


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    out, tag = Path(sys.argv[1]), sys.argv[2]

    index = json.loads((out / "resorts.json").read_text(encoding="utf-8"))
    pack = read_pack_header(out / "pistes.pack")
    count = len(index["resorts"])
    if count < MIN_RESORTS:
        sys.exit(f"Only {count} resorts (expected at least {MIN_RESORTS}): not publishing.")
    if pack["version"] != index["version"] or pack.get("dataDate") != index.get("dataDate"):
        sys.exit("resorts.json and pistes.pack don't belong together: not publishing.")
    if not index.get("dataDate"):
        sys.exit("resorts.json has no data date: not publishing.")

    manifest = {
        "format": index["version"],
        "dataDate": index["dataDate"],
        "tag": tag,
        "resorts": count,
        "pisteMaps": len(pack["resorts"]),
        "license": "ODbL-1.0",
        "attribution": index.get("attribution"),
        "files": [{"name": name, "size": (out / name).stat().st_size, "sha256": sha256(out / name)} for name in FILES],
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    notes = f"""Ski resort data from OpenStreetMap, taken {index['dataDate'][:10]}.

- {count:,} resorts, {len(pack['resorts']):,} with piste maps
- `resorts.json`: every resort (name, position, country, heights, piste km, lifts)
- `pistes.pack`: every resort's pistes and lifts (format described in `ResortData/build_pistes.py`)
- `manifest.json`: sizes and SHA-256 of both files

{index.get('attribution')}. Licensed under the Open Database License (ODbL) 1.0:
https://opendatacommons.org/licenses/odbl/1-0/
"""
    (out / "NOTES.md").write_text(notes, encoding="utf-8")
    print(f"{tag}: {count} resorts, {len(pack['resorts'])} piste maps, data from {index['dataDate']}")


if __name__ == "__main__":
    main()
