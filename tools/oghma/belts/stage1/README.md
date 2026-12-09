# Stage 1 - cell detector (pixel space), p38-0707

Deterministic detector of the numbered cell boxes on the belt palette, their numbers, and
the chains they form. No OCR package, no model: digit templates are cut from the sheet itself.

## Run

```
# venv with numpy/scipy/opencv
PY=~/lil_worker/tools/upstream/belts/.venv/bin/python
$PY cells.py run                 # ~40-60 s; writes the outputs below (byte-identical on re-run)
$PY recall_check.py              # recall vs hand counts (also embedded in the report)
$PY cells.py templates           # rebuild the k-means glyph montage (only to re-label seeds)
$PY inspect_chain.py OUT.png --id c0044 | --win x0 y0 x1 y1   # x3 debug crop with overlay
$PY montage.py rescued|reassigned|inferred OUT.png            # all cells of one kind
```

Outputs:
- `knowledge/upstream/belts/data/stage1/chains_v1.json` - chains, orphans, overlaps, summary
- `knowledge/upstream/belts/data/stage1/chains_v1.report.txt` - totals, violations, recall
- `knowledge/upstream/belts/data/stage1/digit_templates.json` - seed digit prototypes (labelled by eye)
- `/var/lib/upstream-sat/belts/work/stage1/detector/overview_v1.png` (+ `_small`) - debug overview:
  chain polylines, first (green) / last (blue) numbers, orange = reassigned, magenta = rescued,
  red ring = inferred, red X = orphan box

## Pipeline (cells.py, boxes.py)

1. **Boxes** = holes of an ink mask, union of 7 masks (grey<175/160, max-channel<190/205,
   grey<200/215/225 with a small closing that bridges broken outlines). Accepted holes:
   17-28 x 10.5-19 px, area/rect >= 0.66, solidity >= 0.90.
2. **Digits**: glyphs split by connected components in the box interior (convex hull of the
   hole, so a digit touching the outline is kept), threshold raised for faded print. Each glyph
   window (10x9 px, x2) is matched by NCC against prototypes; the text angle is searched
   (0, +-7 ... +-84 deg) because some chains print their digits rotated with the belt
   (КРАСИТЕЛЬ ~45, ИГЛА ~60). Pass 2 re-learns prototypes (k-means per digit) from glyphs
   confirmed by a +1 neighbour.
3. **Links** n -> n+1 by box geometry (step along the box length or across its height),
   greedy cheapest-first; a link that reverses direction is cut.
4. **Repair**: fragment gap joins (n -> n+g, g<=6, straight-line fit); corridor assignment of
   loose boxes in a gap; end extension (loose box or **rescue** = sliding template match of the
   expected number without an outline); chain-level joins: straight, corner (g<=3), **over a
   crossing** (n and n+1 on two sides of another chain), **printed skip** (n -> n+2 one step
   away), **printed duplicate** (n, n one step apart); duplicate pieces absorbed; a chain may
   not visit one spot twice (sanitize).
5. **Chains**: ordered cells, first/last, compass direction (pixel frame, y down = S), shape
   guess, inferred numbers, violations, step anomalies, crossing jumps.

## Measured (03.12.2026)

- 5578 boxes; 5575 read; 413 chains, 5723 cells: detected 5489, reassigned 62, rescued 152,
  inferred 20; 27 orphan boxes; output deterministic (md5 identical across runs).
- Recall vs hand count: 11 hard chains (in-sample, looked at during development) 286/292 =
  97.9% found, 95.5% with a box outline; 6 random held-out chains 65/65.
- Printed numbering errors found on the sheet (verified by eye): АФГАНИСТАН 13 -> 15,
  c0244 22 -> 24, ШАШКА row 15 -> 17, САПСАН prints 20 twice.
- Rescue score (150 random detected cells): true n >= 0.80 in 98%; wrong n at a real box
  >= 0.80 in 1.3%, >= 0.72 in 3.3%; random off-cell spot >= 0.72 in 0.7%.

## Assumed / not measured

- The 100 px "sheet edge" rule for chains that do not start at 1.
- The over-crossing join (22 joins): eyeballed on a montage, ~20 clearly right, 2 unclear.
- The 50 interior chains not starting at 1 are a mix of real continuations and lost first
  cells; not classified one by one.
- Shape guess (line/loop/block) is geometry-only; hairpins can look like blocks.
