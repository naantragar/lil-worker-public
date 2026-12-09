#!/usr/bin/env python3
"""Stage 1 judge: label review sheets.

Every label instance from the R1/R2 match (match.json) is cropped around its centre
(reading 2 position, which proved closer on long rotated labels; reading 1 when only
R1 has it), upscaled x3, and tiled 5x4 per sheet with a caption: index, reading-1 name,
reading-2 name (red when they differ). Sheets are ordered: disagreements and edge
labels first, then the confusable-glyph classes (Ш/Щ, Й, Ь/Ъ, Ы, Ё-candidates,
ГРАНАТ/ГРАНАТА), then the rest. Single zooms: `judge_sheets.py zoom NAME X Y W H [S]`.
"""
from __future__ import annotations

import json
import re
import sys

from PIL import Image, ImageDraw, ImageFont

SRC = "/var/lib/upstream-sat/belts/src/p38-0707.jpg"
WORK = "/var/lib/upstream-sat/belts/work/stage1/judge"
OUT = f"{WORK}/crops"
FONT = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 20)
WIN, S, COLS, ROWS, CAP = 130, 3, 5, 4, 30
YO_CAND = {"ОСЕЛ", "ЯГНЕНОК", "МОТЫЛЕК", "БАШМАЧЕК", "ЗАЩЕЛКА", "ЕЛКА"}


def prio(name: str) -> int:
    if re.search("[ШЩЙЪЬЫЁ]", name) or name in YO_CAND or name.startswith("ГРАНАТ"):
        return 1
    return 2


def items():
    m = json.load(open(f"{WORK}/match.json"))
    out = []
    for p in m["pairs"]:
        a, b = p["r1"], p["r2"]
        out.append(dict(r1=a["name"], r2=b["name"].rstrip("."), x=b["x"], y=b["y"],
                        r1xy=(a["x"], a["y"]), p=0 if p["kind"] != "agree" else prio(a["norm"])))
    for r in m["only1"]:
        out.append(dict(r1=r["name"], r2="-", x=r["x"], y=r["y"], r1xy=(r["x"], r["y"]), p=0))
    for r in m["only2"]:
        out.append(dict(r1="-", r2=r["name"], x=r["x"], y=r["y"], r1xy=None, p=0))
    out.sort(key=lambda d: (d["p"], d["y"] // 400, d["x"]))
    for i, d in enumerate(out):
        d["i"] = i
    return out


def sheets():
    im = Image.open(SRC).convert("RGB")
    its = items()
    T = WIN * S
    per = COLS * ROWS
    paths = []
    for k in range(0, len(its), per):
        sh = Image.new("RGB", (COLS * T, ROWS * (T + CAP)), "white")
        dr = ImageDraw.Draw(sh)
        for j, d in enumerate(its[k:k + per]):
            cx, cy = int(d["x"]), int(d["y"])
            tile = im.crop((cx - WIN // 2, cy - WIN // 2, cx + WIN // 2, cy + WIN // 2)).resize((T, T), Image.LANCZOS)
            ox, oy = (j % COLS) * T, (j // COLS) * (T + CAP)
            sh.paste(tile, (ox, oy + CAP))
            dr.rectangle((ox, oy, ox + T - 1, oy + T + CAP - 1), outline="black")
            same = d["r1"].rstrip(".") == d["r2"]
            dr.text((ox + 4, oy + 3), f"{d['i']} {d['r1']}" + ("" if same else f" | {d['r2']}"),
                    fill="black" if same else "red", font=FONT)
        p = f"{OUT}/sheet_{k // per:02d}.png"
        sh.save(p)
        paths.append(p)
    json.dump(its, open(f"{WORK}/sheet_index.json", "w"), ensure_ascii=False, indent=0)
    print(len(its), "labels,", len(paths), "sheets in", OUT)


def zoom(name, x, y, w, h, s=4):
    im = Image.open(SRC).convert("RGB")
    p = f"{OUT}/z_{name}.png"
    im.crop((x - w // 2, y - h // 2, x + w // 2, y + h // 2)).resize((w * s, h * s), Image.LANCZOS).save(p)
    print(p)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "zoom":
        a = sys.argv[2:]
        zoom(a[0], *map(int, a[1:5]), *(map(int, a[5:6])))
    else:
        sheets()
