#!/usr/bin/env python3
"""Builds the piste maps: every resort's pistes and lifts, packed into one file for the app.

    python3 ResortData/build_pistes.py      # after build_index.py; writes SkiTracker/Resources/pistes.pack

Reads OpenSkiData's runs.geojson and lifts.geojson (ResortData/download.sh --all) and the
resort list made by build_index.py. For each resort it keeps:
  - downhill pistes (plus snow parks and connecting paths): difficulty, name, number, line
  - working lifts: type, name, number, line
  - the ski area outline, when the data has one
Lines are simplified (points closer than 2 m to the line are dropped), rounded to about 1 m
and stored as "encoded polylines" (a standard compact text format), with heights in metres.

Output, `pistes.pack`:
  8 bytes   "SKIPACK1"
  4 bytes   length of the table (big-endian)
  table     JSON {"version": 1, "dataDate": …, "resorts": {id: [offset, length], …}}
  data      one zlib-compressed (raw deflate) JSON document per resort, at offset from the data start

Standard library only; streams the 970 MB of input line by line.
"""

import argparse
import json
import math
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def shown(path):
    """A path for messages: relative to the project when it's inside it."""
    try:
        return path.relative_to(ROOT)
    except ValueError:
        return path


DOWNLOADS = ROOT / "ResortData" / "downloads"
DEFAULT_INDEX = ROOT / "SkiTracker" / "Resources" / "resorts.json"
DEFAULT_OUTPUT = ROOT / "SkiTracker" / "Resources" / "pistes.pack"

FORMAT_VERSION = 1
MAGIC = b"SKIPACK1"
TOLERANCE_M = 2.0
RUN_USES = {"downhill", "snow_park", "connection"}


def log(*args):
    print(*args, file=sys.stderr)


def read_features(path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip().rstrip(",")
            if line.startswith("{") and '"FeatureCollection"' not in line:
                yield json.loads(line)


# ---------- geometry ----------

def simplify(points, tolerance=TOLERANCE_M):
    """Douglas–Peucker on [lon, lat, ele] points, measured in metres on a local flat projection."""
    if len(points) <= 2:
        return points
    lat0 = math.radians(points[0][1])
    kx, ky = 111_320 * math.cos(lat0), 110_540
    xy = [(p[0] * kx, p[1] * ky) for p in points]
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    tol2 = tolerance * tolerance
    while stack:
        a, b = stack.pop()
        (ax, ay), (bx, by) = xy[a], xy[b]
        dx, dy = bx - ax, by - ay
        length2 = dx * dx + dy * dy
        worst, worst_d2 = -1, tol2
        for i in range(a + 1, b):
            px, py = xy[i]
            if length2 == 0:
                d2 = (px - ax) ** 2 + (py - ay) ** 2
            else:
                t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
                cx, cy = ax + t * dx, ay + t * dy
                d2 = (px - cx) ** 2 + (py - cy) ** 2
            if d2 > worst_d2:
                worst, worst_d2 = i, d2
        if worst >= 0:
            keep[worst] = True
            stack.append((a, worst))
            stack.append((worst, b))
    return [p for p, k in zip(points, keep) if k]


def encode_values(values):
    """Google encoded-polyline algorithm for a flat list of integers (already deltas)."""
    out = []
    for v in values:
        v = ~(v << 1) if v < 0 else v << 1
        while v >= 0x20:
            out.append(chr((0x20 | (v & 0x1F)) + 63))
            v >>= 5
        out.append(chr(v + 63))
    return "".join(out)


def encode_line(points):
    """Returns (lat/lon polyline, height polyline) for [lon, lat, ele] points."""
    lat_lon, heights = [], []
    plat = plon = pele = 0
    for p in points:
        lat, lon = round(p[1] * 1e5), round(p[0] * 1e5)
        ele = round(p[2]) if len(p) > 2 and p[2] is not None else pele
        lat_lon += [lat - plat, lon - plon]
        heights.append(ele - pele)
        plat, plon, pele = lat, lon, ele
    return encode_values(lat_lon), encode_values(heights)


def line_length_m(points):
    total = 0.0
    for a, b in zip(points, points[1:]):
        lat = math.radians((a[1] + b[1]) / 2)
        dx = (b[0] - a[0]) * 111_320 * math.cos(lat)
        dy = (b[1] - a[1]) * 110_540
        total += math.hypot(dx, dy)
    return total


def outer_rings(geometry):
    t, c = geometry["type"], geometry["coordinates"]
    if t == "Polygon":
        return [c[0]]
    if t == "MultiPolygon":
        return [poly[0] for poly in c]
    return []


# ---------- building ----------

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    parser.add_argument("--downloads", type=Path, default=DOWNLOADS)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--files", type=Path, help="also write one plain JSON file per resort into this folder")
    args = parser.parse_args()
    # Absolute paths, so relative ones (as the monthly GitHub job passes) work everywhere below.
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, value.resolve())

    for name in ("runs.geojson", "lifts.geojson", "ski_areas.geojson"):
        if not (args.downloads / name).exists():
            sys.exit(f"Missing {args.downloads / name}. Run ResortData/download.sh --all first.")
    index = json.loads(args.index.read_text(encoding="utf-8"))

    # Every OpenSkiData ski area ID (merged duplicates included) → our resort ID.
    owner = {}
    for r in index["resorts"]:
        owner[r["id"]] = r["id"]
        for m in r.get("merged", []):
            owner[m] = r["id"]
    details = {r["id"]: {"runs": [], "lifts": [], "outline": []} for r in index["resorts"]}

    def resorts_of(props):
        ids = []
        for area in props.get("skiAreas") or []:
            rid = owner.get(((area or {}).get("properties") or {}).get("id"))
            if rid and rid not in ids:
                ids.append(rid)
        return ids

    points_in = points_out = 0
    runs_kept = 0
    for f in read_features(args.downloads / "runs.geojson"):
        p, g = f["properties"], f["geometry"]
        uses = set(p.get("uses") or [])
        if not uses & RUN_USES or p.get("status") not in (None, "operating"):
            continue
        ids = resorts_of(p)
        if not ids:
            continue
        is_area = g["type"] == "Polygon"
        line = g["coordinates"][0] if is_area else g["coordinates"]
        if len(line) < 2:
            continue
        simple = simplify(line)
        points_in += len(line)
        points_out += len(simple)
        path, heights = encode_line(simple)
        run = {"p": path, "z": heights}
        if p.get("difficulty"):
            run["d"] = p["difficulty"]
        if p.get("name"):
            run["n"] = p["name"]
        if p.get("ref"):
            run["r"] = str(p["ref"])
        if "downhill" not in uses:
            run["u"] = "park" if "snow_park" in uses else "link"
        if is_area:
            run["a"] = 1
        else:
            run["m"] = round(line_length_m(line))
        for rid in ids:
            details[rid]["runs"].append(run)
        runs_kept += 1

    lifts_kept = 0
    for f in read_features(args.downloads / "lifts.geojson"):
        p, g = f["properties"], f["geometry"]
        if p.get("status") not in (None, "operating"):
            continue
        ids = resorts_of(p)
        if not ids or len(g["coordinates"]) < 2:
            continue
        simple = simplify(g["coordinates"])
        path, heights = encode_line(simple)
        lift = {"t": p.get("liftType") or "other", "p": path, "z": heights}
        if p.get("name"):
            lift["n"] = p["name"]
        if p.get("ref"):
            lift["r"] = str(p["ref"])
        for rid in ids:
            details[rid]["lifts"].append(lift)
        lifts_kept += 1

    for f in read_features(args.downloads / "ski_areas.geojson"):
        rid = owner.get(f["properties"].get("id"))
        if not rid:
            continue
        for ring in outer_rings(f["geometry"]):
            ring = [[c[0], c[1], 0] for c in ring]
            details[rid]["outline"].append(encode_line(simplify(ring, tolerance=10))[0])

    # Pack.
    table, blobs, offset = {}, [], 0
    sizes = []
    for rid in sorted(details):
        d = details[rid]
        if not d["runs"] and not d["lifts"]:
            continue
        doc = {"v": FORMAT_VERSION, "id": rid, "runs": d["runs"], "lifts": d["lifts"]}
        if d["outline"]:
            doc["outline"] = d["outline"]
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        packer = zlib.compressobj(9, zlib.DEFLATED, -15)
        blob = packer.compress(raw) + packer.flush()
        table[rid] = [offset, len(blob)]
        blobs.append(blob)
        offset += len(blob)
        sizes.append((len(blob), len(raw), rid))
        if args.files:
            args.files.mkdir(parents=True, exist_ok=True)
            (args.files / f"{rid}.json").write_bytes(raw)

    header = json.dumps({"version": FORMAT_VERSION, "dataDate": index.get("dataDate"), "resorts": table},
                        separators=(",", ":")).encode("utf-8")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "wb") as out:
        out.write(MAGIC)
        out.write(struct.pack(">I", len(header)))
        out.write(header)
        for blob in blobs:
            out.write(blob)

    sizes.sort(reverse=True)
    names = {r["id"]: r["name"] for r in index["resorts"]}
    raw_total = sum(s[1] for s in sizes)
    log(f"Pistes: {runs_kept:,} kept; points {points_in:,} → {points_out:,} after simplifying")
    log(f"Lifts: {lifts_kept:,} kept")
    log(f"Resorts with a piste map: {len(table):,} of {len(index['resorts']):,}")
    log(f"Wrote {shown(args.output)}: {args.output.stat().st_size / 1e6:.1f} MB "
        f"({raw_total / 1e6:.1f} MB before compression)")
    if sizes:
        median = sizes[len(sizes) // 2][0]
        log(f"Per resort: median {median / 1e3:.1f} KB, largest: " +
            ", ".join(f"{names.get(rid, rid)} {size / 1e3:.0f} KB" for size, _, rid in sizes[:4]))


if __name__ == "__main__":
    main()
