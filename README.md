# Ski resort data

Every ski resort in the world with its pistes and lifts, as used by the Ski Tracker iPhone app.
Rebuilt automatically on the 2nd of every month from [OpenSkiMap](https://openskimap.org)'s
data, which comes from [OpenStreetMap](https://www.openstreetmap.org).

## Download

The newest data is always under **[Releases › Latest](../../releases/latest)**:

| File | What it is |
|---|---|
| `resorts.json` | Every resort: name, position, country, top and base height, piste km by difficulty, lifts by type. One resort per line. |
| `pistes.pack` | Every resort's pistes and lifts as lines with heights. The format is described at the top of [`ResortData/build_pistes.py`](ResortData/build_pistes.py); its `--files` option writes plain JSON per resort instead. |
| `manifest.json` | The data date, and the size and SHA-256 of both files. |

## Licence

Data from OpenSkiData / OpenSkiMap.org, © OpenStreetMap contributors, Skimap.org, Who's On
First, © Mapterhorn.

This data is available under the **[Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/)**.
You may use, share and adapt it, as long as you:

- credit "© OpenStreetMap contributors" and OpenSkiMap.org;
- share anything you make from the data itself under the same licence;
- don't lock it away with technical measures.

See [openstreetmap.org/copyright](https://www.openstreetmap.org/copyright).

## How it's made

The [monthly job](.github/workflows/monthly-resort-data.yml) runs three scripts (Python 3,
standard library only):

1. [`ResortData/download.sh --all`](ResortData/download.sh) downloads OpenSkiData's ski areas,
   pistes and lifts (about 1 GB).
2. [`ResortData/build_index.py`](ResortData/build_index.py) keeps operating downhill resorts,
   cleans names, merges duplicates and works out each resort's numbers.
3. [`ResortData/build_pistes.py`](ResortData/build_pistes.py) packs each resort's pistes and lifts.

[`ResortData/make_manifest.py`](ResortData/make_manifest.py) then checks the result (nothing is
published if it looks broken) and writes `manifest.json`.
