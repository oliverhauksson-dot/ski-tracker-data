#!/usr/bin/env python3
"""Builds the app's worldwide resort index from OpenSkiData's ski_areas.geojson.

    python3 ResortData/build_index.py            # reads ResortData/downloads/, writes SkiTracker/Resources/resorts.json

Steps:
  1. Keep operating downhill ski areas that have a name and at least one lift or 1 km of piste.
  2. Clean names: OpenSkiData joins alternative names with ", " (often native script + English).
     Show a Latin-script name, keep the native name and the rest for search.
  3. Merge duplicates: the same resort sometimes appears twice (one from OpenStreetMap, one
     from Skimap.org). Same name (ignoring words like "ski", "resort") within 1.5 km = one resort.
  4. Work out each resort's stats: top/base altitude, piste km and count by difficulty, lifts by type.
  5. Write a compact JSON file (one entry per resort) that ships inside the app.

Standard library only (works with the python3 that comes with macOS). The input file has one
feature per line, so it is read line by line and never fully loaded into memory.
"""

import argparse
import json
import math
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def shown(path):
    """A path for messages: relative to the project when it's inside it."""
    try:
        return path.relative_to(ROOT)
    except ValueError:
        return path


DEFAULT_INPUT = ROOT / "ResortData" / "downloads" / "ski_areas.geojson"
DEFAULT_METADATA = ROOT / "ResortData" / "downloads" / "metadata.json"
DEFAULT_OUTPUT = ROOT / "SkiTracker" / "Resources" / "resorts.json"

FORMAT_VERSION = 1
ATTRIBUTION = ("Data from OpenSkiData / OpenSkiMap.org, © OpenStreetMap contributors (ODbL), "
               "Skimap.org, Who's On First, © Mapterhorn")
DUPLICATE_DISTANCE_M = 1500
MIN_LIFTS = 1
MIN_PISTE_KM = 1.0

# Words that don't tell two resorts apart ("Hemsedal" vs "Hemsedal Skisenter").
GENERIC_WORDS = set("""
ski skis skiing skier area areas resort resorts center centre centrum senter skisenter
alpinsenter skicenter skicentre skiarea skigebiet skistation station domaine skiable
mountain mount mt hill hills snow snowpark valley the de du des la le les of and
lift lifts skilift skilifte sport sports club arena
""".split())

CONVENTIONS = {"europe": "eu", "north_america": "na", "japan": "jp"}

# Territories the place data sometimes misses: (code, min lat, max lat, min lon, max lon).
TERRITORY_BOXES = [
    ("SJ", 74.0, 81.0, 10.0, 35.0),   # Svalbard
    ("AX", 59.7, 60.7, 19.3, 21.3),   # Åland
]
NEAREST_COUNTRY_MAX_M = 150_000

# A second country counts only if this share of the resort's places are in it (a big area that
# just touches a border, like Dolomiti Superski at Austria, stays Italian).
MIN_COUNTRY_SHARE = 0.15

# Town names that come out wrong in the place data (Who's On First glitches).
BAD_LOCALITIES = {("AT", "Grechanaya Balka"), ("IT", "Ivanovka")}


def log(*args):
    print(*args, file=sys.stderr)


# ---------- reading ----------

def read_features(path):
    """Yields features from OpenSkiData's line-per-feature GeoJSON."""
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip().rstrip(",")
            if line.startswith("{") and '"FeatureCollection"' not in line:
                yield json.loads(line)


# ---------- names ----------

def is_latin(text):
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    latin = sum(1 for c in letters if ord(c) < 0x250 or 0x1E00 <= ord(c) <= 0x1EFF)
    return latin / len(letters) >= 0.8


def clean_part(part):
    part = part.strip()
    # "PIYASHIRI NAYORO SNOW PARK" → "Piyashiri Nayoro Snow Park" (short ones like "COS" stay).
    if is_latin(part) and part.isupper() and len(part.split()) >= 2 and len(part) > 8:
        part = " ".join(w.capitalize() if len(w) > 3 else w for w in part.split())
    # Stray brackets left over from joining names, e.g. "ハイパーボウル東鉢)".
    if part.count(")") > part.count("("):
        part = part.replace(")", "").strip()
    if part.count("(") > part.count(")"):
        part = part.replace("(", "").strip()
    return re.sub(r"\s+", " ", part)


def fold(text):
    """Lowercase, accents removed: used to compare names."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def split_names(raw):
    """Returns (display name, native name or None, other names)."""
    parts, seen = [], set()
    for p in raw.split(", "):
        p = clean_part(p)
        key = fold(p) if is_latin(p) else p   # "Kronplatz" and "kronplatz" are the same name
        if p and key not in seen:
            seen.add(key)
            parts.append(p)
    if not parts:
        return raw.strip(), None, []
    first = parts[0]
    if is_latin(first):
        display, native = first, None
    else:
        latin = next((p for p in parts if is_latin(p)), None)
        display, native = (latin, first) if latin else (first, None)
    others = [p for p in parts if p not in (display, native)]
    return display, native, others


def core_words(name):
    words = re.split(r"[^a-z0-9]+", fold(name))
    return frozenset(w for w in words if w and w not in GENERIC_WORDS)


# ---------- geometry ----------

def distance_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6_371_008.8 * math.asin(math.sqrt(h))


def all_coordinates(geometry):
    t, c = geometry["type"], geometry["coordinates"]
    if t == "Point":
        return [c]
    if t == "Polygon":
        return [pt for ring in c for pt in ring]
    if t == "MultiPolygon":
        return [pt for poly in c for ring in poly for pt in ring]
    return []


def location_and_radius(feature):
    """Centre (lat, lon) and a rough radius in metres covering the ski area."""
    p, g = feature["properties"], feature["geometry"]
    hint = p.get("viewportHint") or {}
    coords = all_coordinates(g)
    if hint.get("center"):
        lon, lat = hint["center"][0], hint["center"][1]
    elif coords:
        lon = (min(c[0] for c in coords) + max(c[0] for c in coords)) / 2
        lat = (min(c[1] for c in coords) + max(c[1] for c in coords)) / 2
    else:
        return None
    if hint.get("rotatedWidthMeters") and hint.get("rotatedHeightMeters"):
        radius = max(hint["rotatedWidthMeters"], hint["rotatedHeightMeters"]) / 2
    elif len(coords) > 1:
        radius = max(distance_m(lat, lon, c[1], c[0]) for c in coords)
    else:
        radius = 1000
    return lat, lon, min(max(radius, 300), 20_000)


# ---------- stats ----------

def resort_stats(p):
    st = p.get("statistics") or {}
    downhill = (((st.get("runs") or {}).get("byActivity") or {}).get("downhill") or {}).get("byDifficulty") or {}
    lift_types = (st.get("lifts") or {}).get("byType") or {}

    km = {k: round(v.get("lengthInKm") or 0, 1) for k, v in downhill.items()}
    count = {k: int(v.get("count") or 0) for k, v in downhill.items()}
    lifts = {k: int(v.get("count") or 0) for k, v in lift_types.items() if v.get("count")}

    highs = [v.get("maxElevation") for v in list(downhill.values()) + list(lift_types.values())]
    lows = [v.get("minElevation") for v in list(downhill.values()) + list(lift_types.values())]
    highs = [h for h in highs if isinstance(h, (int, float))]
    lows = [h for h in lows if isinstance(h, (int, float))]
    top = round(max(highs)) if highs else None
    base = round(min(lows)) if lows else None
    return {
        "km": {k: v for k, v in km.items() if v > 0},
        "count": {k: v for k, v in count.items() if v > 0},
        "lifts": lifts,
        "top": top,
        "base": base,
    }


def size_score(r):
    return sum(r["km"].values()) + 1.5 * sum(r["lifts"].values())


# ---------- places ----------

def clean_places(places):
    """Returns (valid places, country codes, main place's English names, region per country).

    Drops places whose region code belongs to another country (e.g. country AT with region
    IT-BZ), keeps a second country only with enough places there, and picks the town from
    the main country while skipping known-bad names.
    """
    def valid(place):
        cc, sub = place.get("iso3166_1Alpha2"), place.get("iso3166_2")
        return bool(cc) and (not sub or sub.startswith(cc + "-"))

    good = [pl for pl in places if valid(pl)] or [pl for pl in places if pl.get("iso3166_1Alpha2")]
    counts = Counter(pl["iso3166_1Alpha2"] for pl in good)
    order = []
    for pl in good:
        cc = pl["iso3166_1Alpha2"]
        if cc not in order and counts[cc] >= max(1, MIN_COUNTRY_SHARE * len(good)):
            order.append(cc)

    def english(pl):
        return (pl.get("localized") or {}).get("en") or {}

    regions = {}
    for pl in good:
        cc, region = pl["iso3166_1Alpha2"], english(pl).get("region")
        if cc in order and region and cc not in regions:
            regions[cc] = region

    main = {}
    if order:
        in_main = [pl for pl in good if pl["iso3166_1Alpha2"] == order[0]]
        main = dict(english(in_main[0]))
        towns = [english(pl).get("locality") for pl in in_main]
        towns = [t for t in towns if t and (order[0], t) not in BAD_LOCALITIES]
        main["locality"] = towns[0] if towns else None
    return good, order, main, {cc: regions[cc] for cc in order if cc in regions}


# ---------- building ----------

def make_resort(feature):
    p = feature["properties"]
    if "downhill" not in (p.get("activities") or []) or p.get("status") != "operating" or not p.get("name"):
        return None
    stats = resort_stats(p)
    if sum(stats["lifts"].values()) < MIN_LIFTS and sum(stats["km"].values()) < MIN_PISTE_KM:
        return None
    loc = location_and_radius(feature)
    if loc is None:
        return None
    display, native, others = split_names(p["name"])

    places, countries, english, regions = clean_places(p.get("places") or [])

    resort = {
        "id": p["id"],
        "name": display,
        "lat": round(loc[0], 5),
        "lon": round(loc[1], 5),
        "r": int(round(loc[2], -1)),
        "cc": countries,
        **stats,
    }
    if native:
        resort["native"] = native
    if others:
        resort["aka"] = others
    if english.get("region"):
        resort["region"] = english["region"]
    if len(regions) > 1:
        # Cross-border resorts: the region on each side ("Valais" in CH, "Aosta Valley" in IT).
        resort["regions"] = regions
    if english.get("locality"):
        resort["town"] = english["locality"]
    if p.get("runConvention") in CONVENTIONS:
        resort["conv"] = CONVENTIONS[p["runConvention"]]
    websites = [w for w in (p.get("websites") or []) if isinstance(w, str) and w.startswith("http")]
    if websites:
        resort["web"] = websites[0]
    if p.get("wikidataID"):
        resort["wd"] = p["wikidataID"]
    osm = [src["id"] for src in (p.get("sources") or [])
           if src.get("type") == "openstreetmap" and isinstance(src.get("id"), str)]
    if osm:
        # The OpenStreetMap object for the area ("way/123"), for the app's "Report a Problem".
        resort["osm"] = osm[0]
    resort["_core"] = core_words(display) or core_words(p["name"])
    return resort


def fill_missing_countries(resorts):
    """A few resorts have no country in the source: use a known territory or the nearest resort's."""
    fixed = []
    known = [r for r in resorts if r["cc"]]
    for r in resorts:
        if r["cc"]:
            continue
        code = next((c for c, la1, la2, lo1, lo2 in TERRITORY_BOXES
                     if la1 <= r["lat"] <= la2 and lo1 <= r["lon"] <= lo2), None)
        if code is None and known:
            nearest = min(known, key=lambda k: distance_m(r["lat"], r["lon"], k["lat"], k["lon"]))
            if distance_m(r["lat"], r["lon"], nearest["lat"], nearest["lon"]) <= NEAREST_COUNTRY_MAX_M:
                code = nearest["cc"][0]
        if code:
            r["cc"] = [code]
            fixed.append((r["name"], code))
    return fixed


def merge_duplicates(resorts):
    """Joins resorts with the same core name that sit within DUPLICATE_DISTANCE_M of each other."""
    parent = list(range(len(resorts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    order = sorted(range(len(resorts)), key=lambda i: resorts[i]["lat"])
    lat_window = DUPLICATE_DISTANCE_M / 111_000
    for n, i in enumerate(order):
        a = resorts[i]
        for j in order[n + 1:]:
            b = resorts[j]
            if b["lat"] - a["lat"] > lat_window:
                break
            if not a["_core"] or not b["_core"]:
                continue
            if not (a["_core"] <= b["_core"] or b["_core"] <= a["_core"]):
                continue
            if distance_m(a["lat"], a["lon"], b["lat"], b["lon"]) <= DUPLICATE_DISTANCE_M:
                parent[find(i)] = find(j)

    groups = {}
    for i in range(len(resorts)):
        groups.setdefault(find(i), []).append(resorts[i])

    merged, merges = [], []
    for members in groups.values():
        members.sort(key=size_score, reverse=True)
        keep = dict(members[0])
        if len(members) > 1:
            # Each source usually knows only part of the resort, so take the larger value of each
            # stat (adding them up would count shared pistes twice).
            for other in members[1:]:
                for key in ("km", "count", "lifts"):
                    for k, v in other[key].items():
                        keep[key][k] = max(keep[key].get(k, 0), v)
                if other["top"] is not None:
                    keep["top"] = other["top"] if keep["top"] is None else max(keep["top"], other["top"])
                if other["base"] is not None:
                    keep["base"] = other["base"] if keep["base"] is None else min(keep["base"], other["base"])
                keep["r"] = max(keep["r"], other["r"])
                aka = keep.setdefault("aka", [])
                for name in [other["name"]] + ([other["native"]] if other.get("native") else []) + other.get("aka", []):
                    if fold(name) != fold(keep["name"]) and name not in aka and name != keep.get("native"):
                        aka.append(name)
                if not keep.get("web") and other.get("web"):
                    keep["web"] = other["web"]
                if not keep.get("wd") and other.get("wd"):
                    keep["wd"] = other["wd"]
                if not keep.get("osm") and other.get("osm"):
                    keep["osm"] = other["osm"]
            keep["merged"] = [m["id"] for m in members[1:]]
            merges.append((keep["name"], [m["name"] for m in members[1:]]))
        merged.append(keep)
    return merged, merges


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--metadata", type=Path, default=DEFAULT_METADATA)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--verbose", action="store_true", help="list every merged duplicate")
    args = parser.parse_args()
    # Absolute paths, so relative ones (as the monthly GitHub job passes) work everywhere below.
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, value.resolve())

    if not args.input.exists():
        sys.exit(f"Missing {args.input}. Run ResortData/download.sh first.")

    seen, resorts = 0, []
    for feature in read_features(args.input):
        seen += 1
        r = make_resort(feature)
        if r:
            resorts.append(r)
    kept = len(resorts)
    resorts, merges = merge_duplicates(resorts)
    fixed = fill_missing_countries(resorts)
    for r in resorts:
        del r["_core"]
    resorts.sort(key=lambda r: (r["cc"][0] if r["cc"] else "ZZ", fold(r["name"]), r["id"]))

    metadata = {}
    if args.metadata.exists():
        metadata = json.loads(args.metadata.read_text(encoding="utf-8"))
    osm_date = ((metadata.get("source") or {}).get("openStreetMap") or {}).get("dataTimestamp")
    built = (metadata.get("run") or {}).get("finishedAt")

    output = {
        "version": FORMAT_VERSION,
        "sourceFormat": metadata.get("formatVersion"),
        "dataDate": osm_date,
        "builtAt": built,
        "attribution": ATTRIBUTION,
        "license": "ODbL-1.0",
        "resorts": resorts,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(output, ensure_ascii=False, separators=(",", ":"))
    # One resort per line keeps the file readable and makes monthly changes easy to diff.
    text = text.replace(',{"id":', ',\n{"id":').replace('"resorts":[{', '"resorts":[\n{')
    args.output.write_text(text + "\n", encoding="utf-8")

    countries = Counter(r["cc"][0] for r in resorts if r["cc"])
    log(f"Read {seen:,} ski areas → kept {kept:,} downhill resorts → merged {len(merges)} duplicates → {len(resorts):,} resorts")
    log(f"{len(countries)} countries; most: " + ", ".join(f"{c} {n}" for c, n in countries.most_common(8)))
    for name, code in fixed:
        log(f"  no country in the data, using {code}: {name}")
    missing = [r["name"] for r in resorts if not r["cc"]]
    if missing:
        log(f"  still without a country (search and nearby only): {', '.join(missing)}")
    log(f"Wrote {shown(args.output)} ({args.output.stat().st_size / 1e6:.1f} MB)")
    for name, others in merges if args.verbose else merges[:12]:
        log(f"  merged: {name}  ←  {' / '.join(others)}")
    if not args.verbose and len(merges) > 12:
        log(f"  … and {len(merges) - 12} more (--verbose lists them all)")


if __name__ == "__main__":
    main()
