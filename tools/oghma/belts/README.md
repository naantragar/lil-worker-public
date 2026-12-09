# tools/upstream/belts — the named forest-belt palette, digitised

Owner's goal (03.12.2026): when a report line names an orientir that is on the palette, show a map
snapshot with that belt (and its cell, if named) highlighted, under the line — like the coordinate
snapshots (`tools/upstream/mapshot`). Plan, decisions, owner's answers: `knowledge/upstream/belts/PLAN_p38-0707.md`.
**Where we are and what is next: `knowledge/upstream/belts/STATE.md`. Every change: `CHANGELOG.md` here.**

## Modular by design — each piece can be switched off, rolled back or redone alone
| piece | file | output | rollback |
|---|---|---|---|
| stage 0 transform | `fit_transform.py --tag vN` | `knowledge/upstream/belts/data/transforms/p38-0707_vN.json` + `.report.txt` | keep the old vN file; consumers name the tag they use |
| stage 1 inventory | (next) | `data/chains`, `data/names` | per-version files, never overwritten |
| report pictures | (later, via mapshot) | — | own switch in a config file, like `mapshot/config.json` |

Nothing here runs inside the report cycle until the owner says so; nothing writes into
`reports_out/`.

## Inputs (outside the repo, all local)
- palette: `/var/lib/upstream-sat/belts/src/p38-0707.jpg` (copy of `.inbox/20260831-231031_38_07_07…5000x2435_.jpg`),
  sha256 `493ff693…2311e` — the scripts refuse a different file: a new palette is a new scheme.
- our OSM: `/var/lib/upstream-tiles/www/upstream.pmtiles` (landuse wood/forest, z14)
- Sentinel-2 August: `/var/lib/upstream-sat/s2-aug/` (checks only, never fitted on)
- consilium study (03.12.2026), all artefacts: `/var/lib/upstream-sat/belts-study-20261203/`
- big intermediates: `/var/lib/upstream-sat/belts/work/`

## Environment
Own venv `tools/upstream/belts/.venv` (gitignored): `requirements.txt`, exact versions `requirements.lock`.
Rebuild: `python3 -m venv .venv && .venv/bin/pip install -r requirements.lock`.
