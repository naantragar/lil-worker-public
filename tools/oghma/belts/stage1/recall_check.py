#!/usr/bin/env python3
"""Recall of the stage 1 cell detector against HAND COUNTS.

Ground truth below was counted by eye on x3-x4 upscaled crops of p38-0707
(03.12.2026, detector role, twin3). For each test chain: the printed numbers
(skips and occluded cells written out) and one or more anchors (x, y, n) - a
printed cell that locates the chain piece(s) in chains_v1.json.

CAVEAT (measured honestly, but NOT held out): several of these chains
(КРАСИТЕЛЬ, ИГЛА, ЗЕРНО row, АФГАНИСТАН) were looked at while the detector
was being developed, because they showed failures. The number is therefore an
optimistic in-sample recall for hard cases plus a few easy ones.

found      = a chain cell with that n whose src is detected / reassigned / rescued
box_backed = ... detected / reassigned only (a box outline was found)
Usage: recall_check.py [chains_v1.json]
"""
import json
import math
import sys

GT = [
    # name, printed numbers, anchors [(x, y, n)], what makes it hard
    ("ПИДЖАК", list(range(1, 13)), [(617, 550, 1)], "label touches boxes, green over boxes, crossing at 12"),
    ("БОБ", list(range(1, 27)), [(920, 785, 1)], "4 crossings (ЛЮСТРА/АНСАМБЛЬ/АЛМАЗ/ПИДЖАК 12)"),
    ("КРАСИТЕЛЬ", list(range(1, 19)), [(2336, 1085, 1)], "text rotated ~45 deg, crossing at 14-15"),
    ("ИГЛА", list(range(1, 23)), [(3526, 236, 1)], "text rotated ~60 deg, green, corner at 10/11"),
    ("ПЧЕЛА", list(range(1, 36)), [(1860, 951, 1)], "crossings at 12 and 25-26, turn at 26"),
    ("АФГАНИСТАН", [n for n in range(1, 19) if n != 14], [(3228, 1059, 1)], "palette prints 13, 15 (no 14)"),
    ("ЗЕРНО row", list(range(1, 25)), [(1186, 1958, 1), (1452, 1940, 13)], "faded print, 12 at a crossing"),
    ("ВАТНИК", list(range(1, 72)), [(1843, 1737, 1)], "71 cells, green, label БЛИК inside, water"),
    ("КОННИЦА", list(range(12, 27)), [(2728, 455, 12)], "3x5 block, green"),
    ("ШЛЕМ", list(range(1, 19)), [(4665, 1216, 1)], "crossing at 12 (its box drawn over the other chain's 10)"),
    ("ГАРДИНА", list(range(1, 35)), [(778, 2020, 1)], "hairpin/loop, text on two sides"),
]
# HELD OUT: 6 chains drawn at random (random.seed(20261203), random.sample of all
# chains of chains_v1) and only then counted by eye; never looked at during
# development. Random picks are mostly easy chains, so this is the typical case.
GT_HELDOUT = [
    ("ПЕЛИКАН", list(range(1, 16)), [(1131, 370, 1)], "random; corner at 6/7"),
    ("АЛБАНИЯ", list(range(1, 9)), [(1454, 149, 1)], "random"),
    ("ФЛОРА", list(range(1, 9)), [(4778, 474, 1)], "random"),
    ("ПЛЕЧО", list(range(1, 18)), [(3386, 815, 1)], "random; corner at 10/11"),
    ("КЛУБОК", list(range(1, 9)), [(1286, 697, 1)], "random; green"),
    ("ЩИТ", list(range(1, 10)), [(3512, 270, 1)], "random; rotated ~30 deg, green"),
]


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else \
        "~/lil_worker/knowledge/upstream/belts/data/stage1/chains_v1.json"
    J = json.load(open(path))
    for title, gt in (("HAND-PICKED HARD CASES (in-sample)", GT), ("RANDOM HELD-OUT", GT_HELDOUT)):
        print(title)
        report(J, gt)


def report(J, GT, out=print):
    tot_p = tot_f = tot_b = 0
    rows = []
    for name, printed, anchors, why in GT:
        chains = []
        for x, y, n in anchors:
            best = None
            for c in J["chains"]:
                for cl in c["cells"]:
                    if cl["n"] == n:
                        d = math.hypot(cl["x"] - x, cl["y"] - y)
                        if d < 12 and (best is None or d < best[0]):
                            best = (d, c)
            if best and best[1] not in chains:
                chains.append(best[1])
        cells = {}
        for c in chains:
            for cl in c["cells"]:
                if cl["n"] in printed and cl["src"] != "inferred":
                    cells.setdefault(cl["n"], cl)
        f = len(cells)
        b = sum(1 for cl in cells.values() if cl["src"] in ("detected", "reassigned"))
        missed = [n for n in printed if n not in cells]
        tot_p, tot_f, tot_b = tot_p + len(printed), tot_f + f, tot_b + b
        rows.append(f"{name:12s} printed {len(printed):3d}  found {f:3d}  box {b:3d}  "
                    f"pieces {len(chains)} {[c['id'] for c in chains]}  missed {missed}  ({why})")
    out("\n".join(rows))
    out(f"TOTAL printed {tot_p}  found {tot_f} ({100 * tot_f / tot_p:.1f}%)  "
          f"box-backed {tot_b} ({100 * tot_b / tot_p:.1f}%)")


if __name__ == "__main__":
    main()
