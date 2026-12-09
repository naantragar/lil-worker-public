#!/usr/bin/env bash
# May 2026 set (green season) for a side-by-side with the August base, owner's request 04.12.2026.
# ONE day for every tile, 22.05.2026 (two neighbouring passes of that day), catalogue cloud 0-0.54%,
# no-data 0-2.3% - no compositing, so every pixel is one real moment. THE BASE SET of the report
# pictures since 04.12.2026 (mapshot.SAT_DIR); the August/October sets were deleted to save disk.
set -euo pipefail
DEST=${1:-/var/lib/upstream-sat/s2-may}
BASE=https://e84-earth-search-sentinel-data.s3.us-west-2.amazonaws.com/sentinel-2-c1-l2a
SCENES=(
  "36/T/XT/2026/5/S2A_T36TXT_20260522T084457_L2A"
  "36/T/YT/2026/5/S2B_T36TYT_20260522T083320_L2A"
  "36/U/XU/2026/5/S2A_T36UXU_20260522T084457_L2A"
  "36/U/YU/2026/5/S2A_T36UYU_20260522T084457_L2A"
  "37/T/CN/2026/5/S2B_T37TCN_20260522T083320_L2A"
  "37/U/CP/2026/5/S2B_T37UCP_20260522T083320_L2A"
  "37/T/CM/2026/5/S2B_T37TCM_20260522T083320_L2A"
  "36/T/YS/2026/5/S2B_T36TYS_20260522T083320_L2A"
)
mkdir -p "$DEST"
for s in "${SCENES[@]}"; do
  name=$(basename "$s").tif
  if [[ -s "$DEST/$name" ]]; then echo "have $name"; continue; fi
  if [[ -s "/var/lib/upstream-sat/s2-summer/$name" ]]; then cp "/var/lib/upstream-sat/s2-summer/$name" "$DEST/$name"; echo "copied $name"; continue; fi
  curl -sSf --retry 3 -o "$DEST/$name.part" "$BASE/$s/TCI.tif"
  mv "$DEST/$name.part" "$DEST/$name"
  echo "got $name $(du -h "$DEST/$name" | cut -f1)"
done
ls -la "$DEST"
