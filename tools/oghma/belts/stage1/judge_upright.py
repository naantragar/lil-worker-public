#!/usr/bin/env python3
"""Stage 1 judge: upright review sheets for ROTATED labels.

Why: on 03.12.2026 a regional reader read the rotated label МАШИНИСТ as МАШИННИСТ
"confirmed at x4-x6"; turned upright it is plainly 8 letters. Letter counts and small
diacritics on rotated text are where readings fail, so every label whose axis is more
than 12 deg off horizontal is cut out, rotated to horizontal and shown in BOTH flips
(the sheet reads labels bottom->top and, rarely, top->bottom).

Label axis = PCA of the centroids of bold-text components (gray < 80, height or width
>= 9 px, area >= 30) within 48 px of the label centre.
"""
from __future__ import annotations

import json
import math

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage as ndi

SRC = "/var/lib/upstream-sat/belts/src/p38-0707.jpg"
WORK = "/var/lib/upstream-sat/belts/work/stage1/judge"
FONT = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 18)
S, BW, BH, COLS, ROWS, CAP = 3, 150, 30, 4, 8, 22


def label_angle(gray, cx, cy, r=48):
    x0, y0 = int(cx - r), int(cy - r)
    win = gray[max(0, y0):y0 + 2 * r, max(0, x0):x0 + 2 * r]
    m = win < 80
    lab, n = ndi.label(m)
    pts = []
    for i, sl in enumerate(ndi.find_objects(lab), 1):
        h, w = sl[0].stop - sl[0].start, sl[1].stop - sl[1].start
        area = int((lab[sl] == i).sum())
        if (h >= 9 or w >= 9) and area >= 30 and h < 40 and w < 40:
            yy, xx = np.nonzero(lab[sl] == i)
            pts.append((xx.mean() + sl[1].start, yy.mean() + sl[0].start))
    if len(pts) < 3:
        return None, len(pts)
    P = np.array(pts) - np.mean(pts, 0)
    w, v = np.linalg.eigh(P.T @ P)
    vx, vy = v[:, 1]
    return math.degrees(math.atan2(vy, vx)), len(pts)


def main():
    im = Image.open(SRC).convert("RGB")
    gray = np.array(im.convert("L")).astype(int)
    its = json.load(open(f"{WORK}/sheet_index.json"))
    rot = []
    for d in its:
        a, n = label_angle(gray, d["x"], d["y"])
        d["angle"] = None if a is None else round(a, 1)
        if a is None:
            continue
        a = (a + 90) % 180 - 90  # fold to (-90, 90]
        if abs(a) > 12:
            d["angle"] = round(a, 1)
            rot.append(d)
    T = BW * S
    per = COLS * ROWS
    paths = []
    for k in range(0, len(rot), per):
        sh = Image.new("RGB", (COLS * T, ROWS * (2 * BH * S + CAP)), "white")
        dr = ImageDraw.Draw(sh)
        for j, d in enumerate(rot[k:k + per]):
            cx, cy = int(d["x"]), int(d["y"])
            win = im.crop((cx - 90, cy - 90, cx + 90, cy + 90))
            ox, oy = (j % COLS) * T, (j // COLS) * (2 * BH * S + CAP)
            for f, extra in enumerate((0, 180)):
                r = win.rotate(d["angle"] + extra, resample=Image.BICUBIC, fillcolor=(255, 255, 255))
                band = r.crop((90 - BW // 2, 90 - BH // 2, 90 + BW // 2, 90 + BH // 2)).resize((T, BH * S), Image.LANCZOS)
                sh.paste(band, (ox, oy + CAP + f * BH * S))
            dr.rectangle((ox, oy, ox + T - 1, oy + CAP + 2 * BH * S - 1), outline="black")
            dr.text((ox + 3, oy + 2), f"{d['i']} {d['r1']} | {d['r2']}  ({d['angle']})", fill="black", font=FONT)
        p = f"{WORK}/crops/upright_{k // per:02d}.png"
        sh.save(p)
        paths.append(p)
    json.dump(its, open(f"{WORK}/sheet_index.json", "w"), ensure_ascii=False, indent=0)
    print(len(rot), "rotated labels;", sum(d["angle"] is None for d in its), "without an angle;", len(paths), "sheets")


if __name__ == "__main__":
    main()
