#!/usr/bin/env python3
"""Stage 1 judge, step 2: match name reading 1 (study names.tsv) with reading 2 (four
regional readers, overlapping boxes) label by label, by position.

Rules (pixel space, full-sheet px):
  - reading 2 is deduplicated first: same normalised name and centres within DEDUP_PX
    are one instance (the regional boxes overlap by 200 px / 150 px).
  - normalised name = upper, trailing dots and spaces stripped; Ё kept as printed.
  - R1 <-> R2 pairing: same name within SAME_PX (long rotated labels: centre estimates
    differ by up to ~110 px between readers, MEASURED on ГОЛУБЬ), else a different name
    within DIFF_PX (a spelling disagreement on the same label).
Writes /var/lib/upstream-sat/belts/work/stage1/judge/match.json and prints the diff.
"""
from __future__ import annotations

import csv
import json
import math
import os
import re

R1 = "/var/lib/upstream-sat/belts-study-20261203/image/names.tsv"
D = "~/lil_worker/knowledge/upstream/belts/data/stage1"
R2 = [f"{D}/reader_r1_labels.tsv", f"{D}/reader_r2_names.tsv",
      f"{D}/reader_r3_labels.tsv", f"{D}/reader_r4_names.tsv"]
WORK = "/var/lib/upstream-sat/belts/work/stage1/judge"
DEDUP_PX, SAME_PX, DIFF_PX = 70.0, 130.0, 45.0


def norm(n: str) -> str:
    return re.sub(r"[.\s]+$", "", n.strip().upper())


def read_tsv(path, region):
    rows = []
    with open(path, encoding="utf-8") as f:
        raw = f.readlines()
    lines = [ln for ln in raw if not ln.startswith("#")]
    if not lines[0].startswith("name\t"):  # reader_r1 put its header inside the comment line
        hdr = next(ln for ln in raw if ln.startswith("#") and "name\t" in ln)
        lines.insert(0, hdr[hdr.index("name\t"):])
    for r in csv.DictReader(lines, delimiter="\t"):
        if not r.get("name"):
            continue
        rows.append(dict(name=r["name"].strip(), norm=norm(r["name"]), x=float(r["x"].strip("~")), y=float(r["y"].strip("~")),
                         first=(r.get("first") or r.get("first_cell") or "").strip(),
                         last=(r.get("last") or r.get("last_cell") or "").strip(),
                         cells=(r.get("cells") or "").strip(),
                         direction=(r.get("direction") or "").strip(), shape=(r.get("shape") or "").strip(),
                         leg=(r.get("legibility") or r.get("leg") or "").strip(),
                         note=(r.get("note") or "").strip(), src=region))
    return rows


def dist(a, b):
    return math.hypot(a["x"] - b["x"], a["y"] - b["y"])


def unlabeled(r):
    return r["norm"].startswith("(UNLABELED")


def main():
    r1 = read_tsv(R1, "R1")
    r2raw = []
    for p, reg in zip(R2, ("r1", "r2", "r3", "r4")):
        r2raw += read_tsv(p, reg)
    # --- dedup reading 2 ---
    r2 = []
    for r in r2raw:
        hit = None
        if not unlabeled(r):
            for g in r2:
                if g["norm"] == r["norm"] and dist(g, r) <= DEDUP_PX and r["src"] not in g["srcs"]:
                    hit = g
                    break
        if hit:
            hit["dups"].append(r)
            hit["srcs"].append(r["src"])
        else:
            r2.append(dict(r, srcs=[r["src"]], dups=[]))
    # internal conflicts in reading 2 (same label, different first/last or spelling)
    r2_conf = []
    for g in r2:
        for d in g["dups"]:
            if (d["first"], d["last"]) != (g["first"], g["last"]) or d["name"].rstrip(".") != g["name"].rstrip("."):
                r2_conf.append(dict(name=g["norm"], x=g["x"], y=g["y"], a=(g["src"], g["name"], g["first"], g["last"]),
                                    b=(d["src"], d["name"], d["first"], d["last"])))
    # --- pair R1 <-> R2 ---
    pairs, used1, used2 = [], set(), set()
    cand = sorted(((dist(a, b), i, j) for i, a in enumerate(r1) for j, b in enumerate(r2)
                   if not unlabeled(a) and not unlabeled(b) and a["norm"] == b["norm"] and dist(a, b) <= SAME_PX))
    for dd, i, j in cand:
        if i in used1 or j in used2:
            continue
        used1.add(i), used2.add(j)
        pairs.append(dict(kind="agree", d=round(dd), r1=r1[i], r2=r2[j]))
    cand = sorted(((dist(a, b), i, j) for i, a in enumerate(r1) for j, b in enumerate(r2)
                   if i not in used1 and j not in used2 and not unlabeled(a) and not unlabeled(b)
                   and dist(a, b) <= DIFF_PX))
    for dd, i, j in cand:
        if i in used1 or j in used2:
            continue
        used1.add(i), used2.add(j)
        pairs.append(dict(kind="spelling", d=round(dd), r1=r1[i], r2=r2[j]))
    only1 = [r for i, r in enumerate(r1) if i not in used1]
    only2 = [r for j, r in enumerate(r2) if j not in used2]
    os.makedirs(WORK, exist_ok=True)
    json.dump(dict(r1=r1, r2=r2, pairs=pairs, only1=only1, only2=only2, r2_conflicts=r2_conf),
              open(f"{WORK}/match.json", "w"), ensure_ascii=False, indent=1)
    lab1 = [r for r in r1 if not unlabeled(r)]
    lab2 = [r for r in r2 if not unlabeled(r)]
    print(f"R1 labels {len(lab1)} (+{len(r1) - len(lab1)} unlabeled); R2 raw {len(r2raw)} -> dedup {len(lab2)} "
          f"(+{len(r2) - len(lab2)} unlabeled)")
    print(f"agree-by-name {sum(p['kind'] == 'agree' for p in pairs)}, spelling-diff {sum(p['kind'] == 'spelling' for p in pairs)}")
    print("\n# spelling diffs (R1 vs R2)")
    for p in pairs:
        if p["kind"] == "spelling":
            print(f"  {p['r1']['name']:<16} {p['r2']['name']:<16} R1({p['r1']['x']:.0f},{p['r1']['y']:.0f}) R2({p['r2']['x']:.0f},{p['r2']['y']:.0f}) d={p['d']}")
    print("\n# agree-by-name but printed form differs (dots aside)")
    for p in pairs:
        if p["kind"] == "agree" and p["r1"]["name"].rstrip(".") != p["r2"]["name"].rstrip("."):
            print("  ", p["r1"]["name"], p["r2"]["name"])
    print("\n# only in R1")
    for r in only1:
        print(f"  {r['name']:<16} ({r['x']:.0f},{r['y']:.0f}) cells={r['cells']} {r['leg']} {r['note']}")
    print("\n# only in R2")
    for r in only2:
        print(f"  {r['name']:<16} ({r['x']:.0f},{r['y']:.0f}) {r['first']}-{r['last']} {r['leg']} {r['srcs']} {r['note'][:70]}")
    print("\n# R2 internal conflicts")
    for c in r2_conf:
        print("  ", c)


if __name__ == "__main__":
    main()
