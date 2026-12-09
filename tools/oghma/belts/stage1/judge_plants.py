#!/usr/bin/env python3
"""Stage 1 control: push the planted crops through the cell detector.

Builds a copy of the palette with every planted crop pasted back at its sheet box
(KEY.json), runs cells.py `run` on that copy (outputs go to the judge work dir, never
over chains_v1.json), then compares the planted chains with the clean run:

  cell_digit   - the changed digit must show up: a strict +1 violation, a `reassigned`
                 cell (read != n), or a confident orphan box carrying the planted number.
  cell_erased  - the erased last box must NOT come back as `detected`/`rescued`; the
                 chain must end one earlier than in the clean run (a reconciler then sees
                 printed-range 1..10 vs detected 1..9).
  glyph_swap / letter_removed / extra_letter - labels are not read by the detector;
                 those plants are scored on the name readings only (see judge_reconcile.py).

Usage: judge_plants.py [--rerun]
"""
from __future__ import annotations

import json
import os
import sys

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import boxes as B  # noqa: E402

KEY = "/var/lib/upstream-sat/belts/work/stage1/plants/KEY.json"
WORK = "/var/lib/upstream-sat/belts/work/stage1/judge"
CLEAN = "~/lil_worker/knowledge/upstream/belts/data/stage1/chains_v1.json"
PLANTED_IMG = f"{WORK}/p38-0707_planted.png"
PLANTED_JSON = f"{WORK}/chains_planted.json"


def build_planted():
    img = cv2.imread(B.SRC)
    key = json.load(open(KEY))
    for c in key["crops"]:
        x0, y0, x1, y1 = c["sheet_box"]
        crop = cv2.imread(c["file"])
        img[y0:y1, x0:x1] = crop
    os.makedirs(WORK, exist_ok=True)
    cv2.imwrite(PLANTED_IMG, img)  # PNG: lossless, the plants survive
    return key


def run_detector():
    import cells
    B.load = lambda path=None: cv2.imread(PLANTED_IMG)  # noqa: E731
    cells.B.load = B.load

    class A:  # argparse stand-in
        out_json = PLANTED_JSON
        debug_dir = f"{WORK}/detector_planted"
    os.makedirs(A.debug_dir, exist_ok=True)
    cells.cmd_run(A)


def cells_near(chains, box, pad=6):
    x0, y0, x1, y1 = box
    hits = []
    for ch in chains:
        for c in ch["cells"]:
            if x0 - pad <= c["x"] <= x1 + pad and y0 - pad <= c["y"] <= y1 + pad:
                hits.append((ch, c))
    return hits


def summarize(chs, ch_id):
    ch = next(c for c in chs if c["id"] == ch_id)
    return dict(id=ch_id, first=ch["first"], last=ch["last"], n_cells=ch["n_cells"],
                violations=ch["violations"],
                odd=[(c["n"], c["read"], c["src"]) for c in ch["cells"]
                     if c["src"] != "detected" or (c["read"] is not None and c["read"] != c["n"])])


def score(key):
    clean = json.load(open(CLEAN))
    plant = json.load(open(PLANTED_JSON))
    out = []
    for c in key["crops"]:
        if not c["planted"]:
            continue
        rec = dict(file=os.path.basename(c["file"]), type=c["type"], planted=c["planted_text"])
        if c["type"] in ("cell_digit", "cell_erased"):
            eb = c["edit_box"]
            hc = cells_near(clean["chains"], eb)
            hp = cells_near(plant["chains"], eb)
            rec["clean_cells_at_edit"] = [(h[0]["id"], h[1]["n"], h[1]["read"], h[1]["src"]) for h in hc]
            rec["planted_cells_at_edit"] = [(h[0]["id"], h[1]["n"], h[1]["read"], h[1]["src"]) for h in hp]
            orph = [o for o in plant["orphans"]
                    if eb[0] - 8 <= o["x"] <= eb[2] + 8 and eb[1] - 8 <= o["y"] <= eb[3] + 8]
            rec["planted_orphans_at_edit"] = orph
            cid = hc[0][0]["id"] if hc else None
            if cid:
                rec["clean_chain"] = summarize(clean["chains"], cid)
                # the planted run may renumber chain ids: find the chain holding most of the
                # clean chain's cell positions
                pos = {(round(x["x"]), round(x["y"])) for x in hc[0][0]["cells"]}
                best = max(plant["chains"], key=lambda ch: sum(
                    (round(x["x"]), round(x["y"])) in pos for x in ch["cells"]))
                rec["planted_chain"] = summarize(plant["chains"], best["id"])
            if c["type"] == "cell_digit":
                pc = rec.get("planted_chain", {})
                flagged = bool(pc.get("violations")) or any(
                    r is not None and r != n for (_, n, r, _) in rec["planted_cells_at_edit"]) \
                    or any(o["read"] is not None for o in orph)
                rec["detector_caught"] = flagged
            else:
                # caught = the erased number is not re-invented (no detected/rescued/
                # inferred cell carries it) and the chain now ends one earlier
                lost = rec.get("clean_chain", {}).get("last")
                pch = next(ch for ch in plant["chains"] if ch["id"] == rec["planted_chain"]["id"])
                rec["detector_caught"] = all(x["n"] != lost for x in pch["cells"]) \
                    and rec["planted_chain"]["last"] == lost - 1
        else:
            rec["detector_caught"] = None  # labels are outside the detector
        out.append(rec)
    json.dump(out, open(f"{WORK}/plants_detector.json", "w"), ensure_ascii=False, indent=1)
    for r in out:
        print(json.dumps(r, ensure_ascii=False, default=str)[:900])


if __name__ == "__main__":
    k = build_planted()
    if "--rerun" in sys.argv or not os.path.exists(PLANTED_JSON):
        run_detector()
    score(k)
