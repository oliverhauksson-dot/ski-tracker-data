#!/bin/zsh
# Downloads the OpenSkiData world files into ResortData/downloads/.
#
#   ./ResortData/download.sh          ski areas only (21 MB): enough for the resort index
#   ./ResortData/download.sh --all    also pistes (849 MB) and lifts (120 MB), for piste maps
#
# Terms (https://openskidata.org): automated downloads at most once per day, and the
# app must credit every source. This script skips any file that is less than a day old.
set -euo pipefail

cd "$(dirname "$0")/downloads" 2>/dev/null || { mkdir -p "$(dirname "$0")/downloads"; cd "$(dirname "$0")/downloads"; }

base="https://tiles.openskimap.org/geojson"
files=(ski_areas)
[[ "${1:-}" == "--all" ]] && files+=(runs lifts)

fresh() { [[ -f "$1" ]] && [[ -n "$(find "$1" -mtime -1 2>/dev/null)" ]]; }

if fresh metadata.json; then
  echo "metadata.json is less than a day old, keeping it"
else
  curl -fsS --max-time 60 -o metadata.json "https://tiles.openskimap.org/metadata.json"
fi

for name in $files; do
  file="$name.geojson"
  if fresh "$file"; then
    echo "$file is less than a day old, keeping it"
    continue
  fi
  echo "Downloading $file …"
  # --compressed: the server sends it gzipped (about 4x smaller); -z: only if it changed.
  if [[ -f "$file" ]]; then
    curl -fS --compressed --progress-bar -z "$file" -o "$file.part" "$base/$file"
  else
    curl -fS --compressed --progress-bar -o "$file.part" "$base/$file"
  fi
  if [[ -s "$file.part" ]]; then mv "$file.part" "$file"; else rm -f "$file.part"; touch "$file"; fi
done

echo "Done. Files in $(pwd):"
ls -lh *.geojson metadata.json
