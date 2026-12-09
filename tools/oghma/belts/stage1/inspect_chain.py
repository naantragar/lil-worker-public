#!/usr/bin/env python3
"""Debug helper: render chains (by id) or a pixel window from chains_v1.json at x3.
Usage: inspect_chain.py OUT.png (--id c0108 [...] | --win x0 y0 x1 y1) [--json PATH]"""
import argparse, json, cv2, numpy as np
ap = argparse.ArgumentParser()
ap.add_argument("out"); ap.add_argument("--id", nargs="*"); ap.add_argument("--win", nargs=4, type=int)
ap.add_argument("--json", default="~/lil_worker/knowledge/upstream/belts/data/stage1/chains_v1.json")
ap.add_argument("--z", type=int, default=3)
a = ap.parse_args()
J = json.load(open(a.json)); img = cv2.imread(J["source"])
if a.win: x0, y0, x1, y1 = a.win
else:
    bb = np.array([c["bbox"] for c in J["chains"] if c["id"] in a.id])
    x0, y0 = bb[:, 0].min() - 25, bb[:, 1].min() - 25; x1, y1 = bb[:, 2].max() + 25, bb[:, 3].max() + 25
z = a.z; crop = cv2.resize(img[y0:y1, x0:x1], None, fx=z, fy=z, interpolation=cv2.INTER_CUBIC)
col = dict(detected=(0, 160, 0), reassigned=(0, 140, 255), rescued=(255, 0, 255), inferred=(0, 0, 255))
for c in J["chains"]:
    bx = c["bbox"]
    if bx[2] < x0 or bx[0] > x1 or bx[3] < y0 or bx[1] > y1: continue
    for k, cell in enumerate(c["cells"]):
        p = (int((cell["x"] - x0) * z), int((cell["y"] - y0) * z))
        cv2.circle(crop, p, 4, col[cell["src"]], -1)
        cv2.putText(crop, str(cell["n"]), (p[0] + 5, p[1] - 6), 0, 0.4, col[cell["src"]], 1)
    p = c["cells"][0]; cv2.putText(crop, c["id"], (int((p["x"] - x0) * z) - 20, int((p["y"] - y0) * z) + 22), 0, 0.45, (200, 0, 0), 1)
for o in J["orphans"]:
    if x0 <= o["x"] <= x1 and y0 <= o["y"] <= y1:
        p = (int((o["x"] - x0) * z), int((o["y"] - y0) * z))
        cv2.drawMarker(crop, p, (0, 0, 255), cv2.MARKER_TILTED_CROSS, 14, 2)
        cv2.putText(crop, f"{o['read']}", (p[0] + 5, p[1] + 14), 0, 0.4, (0, 0, 255), 1)
cv2.imwrite(a.out, crop); print(a.out, (x0, y0, x1, y1))
