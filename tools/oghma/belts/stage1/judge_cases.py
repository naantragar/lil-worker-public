#!/usr/bin/env python3
"""Stage 1 judge: case sheets for range disagreements.

Each case = a window of the palette, upscaled x2, with the detector overlay:
cell centre dot coloured by source (green detected, orange reassigned, magenta rescued,
red ring inferred) and every chain's id + first/last number in blue at its ends.
Usage: judge_cases.py CASES.json OUTPREFIX   (CASES = [[title, x0, y0, x1, y1], ...])
"""
from __future__ import annotations

import json
import sys

from PIL import Image, ImageDraw, ImageFont

SRC = "/var/lib/upstream-sat/belts/src/p38-0707.jpg"
DET = "~/lil_worker/knowledge/upstream/belts/data/stage1/chains_v1.json"
F = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 15)
FB = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 13)
COL = {"detected": (0, 170, 0), "reassigned": (255, 140, 0), "rescued": (220, 0, 220), "inferred": (230, 0, 0)}
S, TW, TH, COLS, CAP = 2, 440, 340, 4, 20


def main():
    cases = json.load(open(sys.argv[1]))
    out = sys.argv[2]
    im = Image.open(SRC).convert("RGB")
    det = json.load(open(DET))
    per = COLS * 5
    for k in range(0, len(cases), per):
        sh = Image.new("RGB", (COLS * TW, 5 * (TH + CAP)), "white")
        dr = ImageDraw.Draw(sh)
        for j, (title, x0, y0, x1, y1) in enumerate(cases[k:k + per]):
            w, h = x1 - x0, y1 - y0
            s = min(TW / w, TH / h)
            tile = im.crop((x0, y0, x1, y1)).resize((int(w * s), int(h * s)), Image.LANCZOS)
            td = ImageDraw.Draw(tile)
            for c in det["chains"]:
                cs = [x for x in c["cells"] if x0 <= x["x"] <= x1 and y0 <= x["y"] <= y1]
                for x in cs:
                    px, py = (x["x"] - x0) * s, (x["y"] - y0) * s
                    col = COL[x["src"]]
                    if x["src"] == "inferred":
                        td.ellipse((px - 7, py - 7, px + 7, py + 7), outline=col, width=2)
                    else:
                        td.ellipse((px - 3, py - 3, px + 3, py + 3), fill=col)
                for end in (c["cells"][0], c["cells"][-1]):
                    if x0 <= end["x"] <= x1 and y0 <= end["y"] <= y1:
                        px, py = (end["x"] - x0) * s, (end["y"] - y0) * s
                        td.text((px + 5, py + 4), f"{c['id'][1:]}:{end['n']}", fill=(0, 0, 220), font=FB)
            ox, oy = (j % COLS) * TW, (j // COLS) * (TH + CAP)
            sh.paste(tile, (ox, oy + CAP))
            dr.rectangle((ox, oy, ox + TW - 1, oy + TH + CAP - 1), outline="black")
            dr.text((ox + 3, oy + 2), f"{k + j} {title}", fill="black", font=F)
        p = f"{out}_{k // per:02d}.png"
        sh.save(p)
        print(p)


if __name__ == "__main__":
    main()
