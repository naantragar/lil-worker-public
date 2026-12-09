# Changelog — tools/upstream/belts (newest first; date/time Kyiv; door that did it)

## 03.12.2026 ~18:00 — twin3 — short belt lines (owner caught КАРАПУЗ, gallery G008)
- Cause: the line was drawn only through cells where the green stripe was found; the stripe hides
  under the belt's own label or is printed too pale for the mask. КАРАПУЗ: 2 of 7 cells -> 102 m
  of a ~600 m belt. Systemic: 93 of 286 belts had a line < 70 % of their cell span.
- Fix (belt_points): a cell without green gets the median offset measured on the same chain -> the
  line spans every cell (93 -> 0 short). New gate in build: if the stripe was found beside < 50 %
  of cells, the line must be confirmed by OSM woods (local pmtiles, independent of the palette):
  >= 50 % of it within 4 px. Instrument control: lines shifted 25 px score ~0.05, cov>=0.5 belts
  score median 1.00. 42 belts unconfirmed (КРЕСЛО, БУЛЬВАР... side taken from a neighbour's green)
  -> NOT drawn (were 100-200 m stubs before). Drawable 286 -> 244. КАРАПУЗ: 603 m, OSM support 1.00.
- Form clashes are now counted over EVERY name on the sheet (skipping ГРАНАТ had handed its forms
  to ГРАНАТА). Same 6 clashes as before.
- Effect on all reports_out lines: 5 lines lose a belt (САРАЙ, ИНТЕРНЕТ x2, КОСМОС, БИЗОН - all
  unconfirmed), nothing else changed. Cache key hashes the json -> next report redraws.
- Rollback: /tmp is not kept - git version of belts_alpha.py/json.

## 03.12.2026 ~17:00 — twin3 — re-check after an independent review of the integration
- (1) RULE 4 WAS BROKEN: a failure in belt PLANNING (outside the per-picture try) killed every
  coordinate picture; on a pictured РЕР the fallback then stripped them all (reviewer proved it on
  ZVIT_01.12 copies). Now: insert_shots main catches planning -> belts off for the run; audit flags
  unverifiable belt pictures; add_maps retries coordinates-only before stripping; config read once.
  Verified on copies: belts broken from start -> 6 coord pictures; broken on re-sync -> 6, 8 old
  removed; audit-side failure -> retry, 6; normal -> 6 + 2.
- (2) mentions(): «A/B» is now resolved per comma group (one slash anywhere used to cut the list to
  its first belt or drop it as a «minority»); a cell number with several orientirs gets no plus;
  counts/measures after a name («3 особи», «2 о/с», «18 хв», «5 км») are no longer cells.
  Fingerprint over all reports_out/ZVIT_*.txt: 6 old lines (Aug-Sep test/archive files, pairs like
  КУБОК/АРЕНА, ЛЯНЧА/МАРУТІ + ПЕСОК) now get a picture they were wrongly denied; nothing else moved.
- (3) owner answers: a corrected digit widens the belt's first/last (else «ор X 18» stayed «foreign
  scheme»); a correction that makes a number appear twice is refused. Tested: БАЙКАЛ 1-11 -> 1-15.
- Atomic writes: belts_alpha.json, picture cache (a timeout-killed half jpg would have been trusted).
- Not changed (low, noted): «посадку БОБ» callsign risk (marker «посадка» allowed by the rule).
- Rollback: the pre-belts copies in /var/lib/upstream-sat/belts/work/ for mapshot; git for the rest.

## 03.12.2026 ~16:30 — twin3 — a door for the owner's digit-review answers
- Why: his ОГЛЯД_ЕТАП1 answers had no way in - R card ids existed only as positions in the page
  build, and REVIEW_NAMES / certainty were hardcoded.
- What: `knowledge/upstream/belts/data/stage1/review_manifest_v1.json` (frozen card id -> chain, x, y,
  our n, read digit; checked against the page: R01 ГРИФ 35, R31 ЗОРЯ 1, R62 ФОН 21). `belts_alpha.py
  build` reads optional `data/stage1/owner_review.json` (names_checked, cells) and refuses a cell or
  name that matches nothing. Procedure: STATE.md «When his review answers arrive».
- Verified: no file -> belts_alpha.json byte-identical; control file -> ГРИФ 34->35, ПОВАР 0->8
  certain cells; fake cell -> exit 1; removed -> identical again.
- Rollback: delete owner_review.json and rebuild (the code path is inert without it).

## 03.12.2026 ~15:40 — twin3 — INTEGRATED into the report cycle (owner's go)
- tools/upstream/mapshot/insert_shots.py: belt_plan() / belt_shot() / audit(belts) - belt pictures in the
  same sync step as coordinate pictures (run.py after ZVIT, finish_report.py on РЕР). Coordinate line ->
  coordinate picture only; one belt picture per route per report; tag mapshot:belt:...; missing belt
  picture = note only. Switch: tools/upstream/mapshot/config.json "belts" (true). add_maps.py passes
  --no-belts when off; check_maps.py reads the switch.
- Rollback: "belts": false (instant), or restore /var/lib/upstream-sat/belts/work/{insert_shots,add_maps}.pre-belts.py.
- Tests (copies): see knowledge/upstream/report-map-snapshots.md, «Belt pictures in the same step».
- NOTE: after any change to chains/names/alpha code run `belts_alpha.py build` - the report step reads
  knowledge/upstream/belts/data/alpha/belts_alpha.json as is.

## 03.12.2026 ~15:00 — twin3 — more scheme guards + bare cell numbers
- «ор ПЛАМЯ 5» (bare 1-2 digit number right after the name, not followed by a digit/dot/colon) = cell 5;
  «ор КОМОД 300» is not a cell. 01-15.11 now gives its first plus: т5 ПЛАМЯ.
- A list of >=3 orientirs where palette names are a minority -> not drawn (another scheme; 01.11 «ор ИНДЕЙКА,
  ТИШ, ГОЛУБЬ, СОРОКА, ГРАЧ, КОРШУН»). A line mixing our and foreign names is drawn but FLAGGED on the page
  («можливий однофамілець») for the owner's eye.

## 03.12.2026 ~14:40 — twin3 — gallery tool + wrong-scheme guard by cell range
- `alpha/gallery.py --from DD.MM --to DD.MM`: alpha over a range of final reports, page with every
  picture and, for every line naming a cell, WHY there is or is not a plus.
- Guard: a cell number outside the palette belt's printed range (±1) = the name is used in ANOTHER
  scheme -> the belt itself is dropped, not just the plus (13.11 «ор БАЙКАЛ (кв 15/14)»: the October
  БАЙКАЛ is the palette's ЗАРЯНКА; the palette's own БАЙКАЛ is 1-11 and 1.7 km away).
- 01-15.11: 15 reports, 1716 event lines, 17 with palette belts -> 12 pictures, 0 pluses. 18 lines name a
  cell; none can get a plus: 15 name a belt that is NOT on the palette (ЛИЧИ, АПЕЛЬСИН, ЛИМОННИК, ЧЕРНИКА,
  ВОДЯНИКА, ВОЛХОВ, АРВА, ОРЕЛ, ИШИМ… - other naming schemes) or a bare «кв N» without a belt name;
  2 are БАЙКАЛ 15 (other scheme, dropped); 1 comma list. Pluses are limited by palette coverage of the
  names in use, not by the plus logic.

## 03.12.2026 ~14:10 — twin3 — coherence guard (owner caught B20)
- Owner: in «переміщення гр АНГАР через лс РЕШЕТО, ДЕЛЬТА до кінця лс КОМОД» (ZVIT 01.12 10:05) РЕШЕТО and
  ДЕЛЬТА are far apart. Sources (161.4000, 10:05:28/10:06:09/10:06:12): «прошли Решито, перешли на Дельту»,
  «мы на Комоде, в конце»; the analyst's mark gives ПИРАМИДА 37TBN8779380105 (27 m from our ПИРАМИДА line)
  and РЕШЕТО 37TBN9067079364 (238 m from ours) - independent confirmation of the palette geometry. The
  palette's ДЕЛЬТА is ~7 km SW: the speaker's «Дельта» is another belt / another scheme (ДЕЛЬТА is
  otherwise a callsign family on air: Дельта 15/16/20). «лс» before ДЕЛЬТА was added by the report model.
- `coherent()`: a belt farther than 3 km from every other belt of the same line is dropped from the
  picture (logged as dropped), the rest is drawn. B20 redrawn: РЕШЕТО + КОМОД only.
- Limit: a line naming ONE belt cannot be checked this way - a wrong-scheme namesake would still draw.

## 03.12.2026 ~13:40 — twin3 — ALPHA v2: line selection by the live analyst's rules + point marks
- `alpha/belts_alpha.py` (v1 kept at /var/lib/upstream-sat/belts/work/alpha/belts_alpha.v1.py):
  mentions() parses «т3 ор X», «ор X (квадрат 8)», lists «через ор A, B, C», pairs «ор A/B»;
  qualifies(): picture only for ROUTE (переміщ/рух/маршрут/через/по ор/вздовж/заведено/супровід…),
  PLACE (укриття/позиція/перебуває/ВУ/ураження…) or POINT (named cell; «перехрест…» of two belts);
  passing mentions get none; one picture per route per report (same belts + same points).
- Point mark = the analyst's red plus (arms not meeting, red dot in centre), placed ON the belt
  (box centre projected onto the belt line). No plus when the cell's digit is not READ by the detector
  (reassigned/rescued/inferred) or the belt is on the owner's numbering review (REVIEW_NAMES) - then
  the belt only. Crossing = extended segment intersection (lines stop short of junctions), <=150 m.
- FINDING: «ор АПЕЛЬСИН/ПЕЧЕНЕГ», «т17 ор АПЕЛЬСИН/ЛЮК», «т3 ор БРУСНИКА/КАСТЕТ» are ONE belt in two
  naming schemes (fruit names / our palette), not crossings: ЛЮК and ПЕЧЕНЕГ are one chain on the palette
  and both pair with АПЕЛЬСИН; ЛЮК has 13 cells, so «т17» is АПЕЛЬСИН's number. The cell belongs to the
  FIRST name; if that name is not ours -> belt only.
- Control vs the live analyst (August, 27 lines with our belts): he pictured 20, our rule takes 18
  (missed: cargo delivered «до ор КОМОД/…», a tunnel «між т9 ор …»); we would add 6 (mostly repeats of
  the ПЛАМЯ route -> removed by the once-per-report rule).
- 14 reports 19.11-02.12: 26 lines with our belts -> 21 pictures (3 with a plus: т8 КОМОД, crossing
  ЛИСТВА/КОМОД x2 -> 1 after dedup), 5 without (2 passing, 3 repeats). Gallery
  `/var/lib/upstream-sat/belts/work/alpha/АЛЬФА_V2_ПОСАДКИ_І_ТОЧКИ.html`. Still NOT in reports.

## 03.12.2026 ~12:40 — twin3 — owner decisions + ALPHA belt highlight (not in reports)
- Owner: МАШИНИСТ one Н (reading 2 was wrong); ОБЬЕКТИВ is printed with Ь but must match Ь AND Ъ — same
  rule for every printed oddity (ALIASES in alpha/belts_alpha.py); the 4 edge-truncated labels are
  DROPPED (no guaranteed spelling -> never matched). Review page v2: sections А1-А3 numbering, Б spelling
  (8 printed oddities); Q7-Q10, N1-N2 removed (answered); same card ids, browser answers kept.
- `alpha/belts_alpha.py` (build/find/shot): whole-belt line from the palette's OWN green stripe beside
  each chain (never the boxes), through transform v1; crisp 3x-supersampled vector line + name label,
  villages, Л7 legend, same >=2-villages rule as coordinate pictures. Data
  `knowledge/upstream/belts/data/alpha/belts_alpha.json` (169 KB): 286 belts drawable; skipped 83 =
  57 no green stripe beside the boxes (belts absent from OSM/palette green - stage 2), 15 homonyms
  (not guessed), 6 blocks, 4 truncated, 1 no chain.
- BUG caught on the first run: matching every capital word took CALLSIGNS (в\с ЗАКАТ, БОБ, АЛМАЗ, ДЕД,
  ЖУК are palette names too) — 131 lines. Now a name counts only after ор / л/с / лс / посадка /
  орієнтир: 22 lines in 14 reports (19.11-02.12), 21 drawn, 1 not (ШКОЛА: no green stripe).
- Second fix: the scale loop stopped at 1 km with one village; now the >=2 villages rule holds (all 21 at 2 km).
- Gallery: `/var/lib/upstream-sat/belts/work/alpha/АЛЬФА_ПОСАДКИ.html`. Rollback: delete tools/upstream/belts/alpha/
  and data/alpha/; nothing consumes them.

## 03.12.2026 ~12:00 — twin3 — owner review page for stage 1
- `tools/upstream/belts/stage1/review_page.py` -> `/var/lib/upstream-sat/belts/work/stage1/review/ОГЛЯД_ЕТАП1.html`
  (88 cards, 7 MB, self-contained, phone-checked): Q1-Q10 owner questions (§7 edges + truncated
  names), N1-N2 judged names, E1-E14 numbering anomalies / detector mistakes, R01-R62 every
  «reassigned» cell. Each card: original crop | same crop with our cells/numbers; так/ні/не знаю +
  comment, saved in the browser, «Скопіювати відповіді» -> text to paste back. His answers feed chains_v2.

## 03.12.2026 11:29 — twin3 — stage 1 inventory finished (job 20261203-093204-42c62c, 1 h 57 min): NOT yet accepted
- Code: tools/upstream/belts/stage1/ (cells.py detector + judge_*.py reconciliation). Data:
  knowledge/upstream/belts/data/stage1/{chains_v1.json, names_v1.tsv, STAGE1_REPORT.md}.
- Result: 387 label instances, 368 unique names (+4 unreadable edge fragments), 9 unlabeled chains,
  ~5780 printed cells; detector 413 chains, finds ~99.2 % of cells but only ~88 % of chains come out
  complete without the judge's joins. Two readings agree on 380 of 384 labels; the one real
  misreading (МАШИННИСТ for МАШИНИСТ, a rotated label) was caught. Planted control: reading 8/8.
- Why not accepted: (1) a changed digit is silently "reassigned" by the detector, so «strict +1»
  is not a check until the 62 reassigned cells are reviewed; (2) plants did not cover ROTATED text,
  where the real error happened; (3) judge joins / inferred cells not yet written into chains_v2;
  (4) 6 owner items (edge cases, 4 truncated labels).
- Next: chains_v2.json, reassigned-cell review gate, rotated plants, owner items.
 (durable job 20261203-093204-42c62c)
- Swarm: detector engineer (writes tools/upstream/belts/stage1/cells.py -> data/stage1/chains_v1.json),
  4 independent regional name readers (blind to the study's names.tsv), planted-error maker
  (12 crops, 8 planted: glyph swaps, extra/removed letter, 3 digits, 1 erased box; KEY hidden),
  blind control reader, reconciler (-> data/stage1/names_v1.tsv + STAGE1_REPORT.md).
- Script: tools/workflows/auto/20261203-093204.js. Work files: /var/lib/upstream-sat/belts/work/stage1/.
- Rollback: delete tools/upstream/belts/stage1/ and knowledge/upstream/belts/data/stage1/; nothing consumes them.
- Owner note same day: final pictures must be CRISP vector drawing (belt line from its geometry,
  highlighted cell segment, our font) - never the palette raster resampled (the v1 overlay looks
  scratchy because it is a check, not a product).

## 03.12.2026 ~09:30 — twin3 — module created, stage 0 transform v1 (VALID)
- What: new module `tools/upstream/belts/` (README, requirements + lock, own venv), palette copied to
  `/var/lib/upstream-sat/belts/src/p38-0707.jpg` (sha256 pinned), `fit_transform.py` written.
- Result `knowledge/upstream/belts/data/transforms/p38-0707_v1.json`: name-free fit of palette green
  to OSM woods, 105 confident 300 px blocks of 125; held-out 2 km checkerboard median 1.8 m,
  p95 4.2 m, bias < 0.1 m; quadrants confident NW 74 % NE 91 % SW 73 % SE 97 %; controls caught:
  scale +2 %, rotation 0.5°, shift 100 m E, 150 m N, **8 m E**. One palette px = 4.75 x 7.02 m.
- Bugs met on the way (instrument caught them, kept for the record): (1) fitting in UTM and
  converting the affine to degrees through 3 corners moved a perfect identity refit by ~17 m —
  now fitted directly in degrees, identity refit exact (1e-14); (2) the shift sign was argued both
  ways; the decisive test was convergence: with the right sign the refit shrinks the block shift
  0.86 -> 0.33 px.
- Visual check: palette drawn on Sentinel through v1 at КОМОД / ЛИСТВА / РЕШЕТО / КОЙКА — every
  yellow line sits on its dark belt (`/var/lib/upstream-sat/belts/work/overlay_v1_komod.jpg`).
- Rollback: nothing consumes it yet. Files: the module dir, `knowledge/upstream/belts/data/`,
  `/var/lib/upstream-sat/belts/`, one `.gitignore` line.

## 2026-12-05 — belt pictures v2 LIVE (twin, owner's go «переносим в отчеты»)
- What: `tools/upstream/belts/alpha/belts_v2.py` (decide/picture/plate_label/unit_ok/source_nets) drives
  the belt pictures through `tools/upstream/mapshot/insert_shots.py` when config.json "v2" is true.
- Look: yellow 4 px with round ends and a dark outline; names yellow, tilted along straight stretches.
  Cell -> plus + plate «NAME, кв N», no line. Crossing -> both lines, no plus. One coordinate + belt ->
  one combined picture (falls back to the coordinate picture if it fails).
- Gate: every source intercept of the line from a 38/60 омсбр net (sources.json), else block header;
  same picture once per day per net.
- belts_alpha MARKER: comma before квадрат/кв now keeps the cell (cell5); regression over 204 lines:
  3 intended changes, nothing else.
- Evidence and open items: knowledge/upstream/belts/UNIT_CHECK_05.12.md, STATE.md (СИНИЦА 9/10 off the
  palette, homonyms inside 60 омсбр, 186 мсп fits on 2 marks).
- Rollback: config.json "v2": false (the 03.12 belt_alpha.shot pictures come back whole).
- Same day, found by the verification run: an MGRS written right after a belt name («ор РЕШЕТО 37T BN
  …») was read as cell 37 (on ГРИФ 2-37 that would be a plus on the wrong spot; on shorter belts the
  belt was dropped as «another scheme»). cell4 now refuses a number followed by a zone+square.
  Regression over all 204 belt lines: 0 changed. LIVE (belts_alpha is used by v1 and v2 alike).

## 05.12.2026 (twin, owner) - «між X та Y»
- Owner caught it on РЕР 05.12: «поле між лс СИНИЦА та ЧИБИС» drew only СИНИЦА. MARKER read a name list
  only through «,» and «/», so ЧИБИС after «та» was lost. «та/і/и» now joins a list like a comma.
- And the palette's СИНИЦА and ЧИБИС are 4.7 km apart - no field lies between them, one name is from
  another scheme (ЧИБИС is the real one: РЯБЫЙ's shelter is ЧИБИС 6). New rule (between_too_far, via
  coherent(ms, text)): a line with «між» draws NO belt picture if its belts are > 1.5 km apart
  (BETWEEN_M) or if a name of the pair is off the palette (24.11 «між ор НОГА та ВЕНА» would draw ВЕНА alone).
- Regression over 35 reports (4984 lines): exactly these two lines change, both to «no picture».
  ZVIT/РЕР 05.12 re-synced: belt pictures 2 -> 1. Backups: /tmp/belts_alpha.py.bak-20261205 etc.
- Same day, by hand (owner: fix the picture now, rules later): the line «ЯКУБ до лс ЧИБИС, бліндаж на
  т ЧИБИС 6» got a bare ЧИБИС belt - «т ЧИБИС 6» (т + space + name + number) is not read as a cell.
  Palette has ЧИБИС 6 (certain), so the picture in ZVIT/РЕР 05.12 was swapped for the v2 cell picture
  (plus + «ЧИБИС, кв 6», no belt line). Tag left «belt:ЧИБИС», so a re-sync of 05.12 REVERTS it.
  Open rule question for the owner: read «т <NAME> <N>» as cell N.

## 06.12.2026 (twin, owner) - their weapons and equipment at a named place
- «наказ… вивезти майно та міномет з точки на ор РЕШЕТО» got no belt picture: qualifies() wanted a
  route word (MOVE) or a place word (PLACE), and «вивезти» / «точка» were in neither. Owner: a mortar's
  position and its removal is exactly what matters. PLACE now also takes точк|вивез|вивоз and their
  arms/equipment: міномет|гармат|гаубиц|танк|БМП|БТР|МТ-ЛБ|САУ|РСЗО|ПТРК|АГС.
- Regression over all Nov-Dec reports (5119 lines): exactly this one line changes, None -> «місце»
  РЕШЕТО. ZVIT/РЕР 06.12 re-synced (belt pictures 0 -> 1). Backup /tmp/belts_alpha.py.bak-20261206.
