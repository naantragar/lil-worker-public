#!/usr/bin/env bash
# Download Sentinel-2 true-colour scenes (TCI, 10 m, JPEG-compressed COG) for the sector, ONCE.
# Source: Element84 Earth Search, public AWS open data, no account. The whole scene is downloaded,
# so the only thing a provider sees is which 110 km tiles we took - never a point or a view.
# Owner's go-ahead for this download: 03.12.2026.
# Scenes picked 03.12.2026 from the catalogue: cloud cover < 1%, no-data 0% where possible.
set -euo pipefail
DEST=${1:-/var/lib/upstream-sat/s2-aug}
BASE=https://e84-earth-search-sentinel-data.s3.us-west-2.amazonaws.com/sentinel-2-c1-l2a
# August 2026 = the base set since 03.12.2026 (owner: natural colours; spring is acid, October is
# rust). One orbit (23.08) for all tiles + two fillers for the no-data wedges of the east tiles.
# Checked by eye on all 59 report coordinates (Aug-Dec): no cloud, no smoke at any of them.
# The October set (rollback, MAPSHOT_SAT_DIR=/var/lib/upstream-sat/s2): S2B_T36TXT/36TYT/36UXU/36UYU
# 20261012T084142, S2B_T37TCN/37UCP 20261009T083453.
SCENES=(
  "36/T/XT/2026/8/S2B_T36TXT_20260823T084141_L2A"
  "36/T/YT/2026/8/S2B_T36TYT_20260813T084335_L2A"  # 13.08, not 23.08: field-fire smoke near Загірне/Пологи on 23.08
  "36/U/XU/2026/8/S2B_T36UXU_20260823T084141_L2A"
  "36/U/YU/2026/8/S2B_T36UYU_20260823T084141_L2A"
  "37/T/CN/2026/8/S2B_T37TCN_20260823T084141_L2A"
  "37/U/CP/2026/8/S2B_T37UCP_20260823T084141_L2A"
  "37/T/CN/2026/8/S2A_T37TCN_20260817T082749_L2A"
  "37/U/CP/2026/8/S2C_T37UCP_20260825T083329_L2A"
  # 04.12.2026 (owner): Patagonia fixes south of Пологи fell outside the set - 37TCM had no scene and
  # the 37TBM area is imaged as 36TYS. Same 25.08 S2C pass as 37UCP, cloud < 0.5%, no-data 0%.
  # Checked: with these two, every MGRS point in Patagonia/our groups for 90 days gets a whole frame.
  "37/T/CM/2026/8/S2C_T37TCM_20260825T083329_L2A"
  "36/T/YS/2026/8/S2C_T36TYS_20260825T083329_L2A"
)
mkdir -p "$DEST"
for s in "${SCENES[@]}"; do
  name=$(basename "$s").tif
  if [[ -s "$DEST/$name" ]]; then echo "have $name"; continue; fi
  curl -sSf --retry 3 -o "$DEST/$name.part" "$BASE/$s/TCI.tif"
  mv "$DEST/$name.part" "$DEST/$name"
  echo "got $name $(du -h "$DEST/$name" | cut -f1)"
done
ls -la "$DEST"
