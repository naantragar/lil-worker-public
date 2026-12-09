#!/usr/bin/env python3
"""Debug helper: montage of chain cells of one src kind (rescued / reassigned /
inferred) from chains_v1.json, each tile = 36x28 px native around the cell at x2,
caption = assigned n (and read).  Usage: montage.py SRC OUT.png [--max N]"""
import argparse, json, cv2, numpy as np
ap = argparse.ArgumentParser(); ap.add_argument("src"); ap.add_argument("out"); ap.add_argument("--max", type=int, default=200)
ap.add_argument("--json", default="~/lil_worker/knowledge/upstream/belts/data/stage1/chains_v1.json")
a = ap.parse_args(); J = json.load(open(a.json)); img = cv2.imread(J["source"])
pad = cv2.copyMakeBorder(img, 40, 40, 40, 40, cv2.BORDER_CONSTANT, value=(255, 255, 255))
tiles = []
for c in J["chains"]:
    for x in c["cells"]:
        if x["src"] != a.src: continue
        X, Y = int(x["x"]) + 40, int(x["y"]) + 40
        t = cv2.resize(pad[Y - 14:Y + 14, X - 18:X + 18], (72, 56), interpolation=cv2.INTER_CUBIC)
        t = cv2.copyMakeBorder(t, 0, 12, 0, 1, cv2.BORDER_CONSTANT, value=(255, 255, 255))
        cv2.putText(t, f"{x['n']}" + (f"/{x['read']}" if x.get('read') is not None else ""), (2, 66), 0, 0.33, (0, 0, 255), 1)
        cv2.putText(t, c["id"][1:], (40, 66), 0, 0.28, (150, 0, 0), 1)
        tiles.append(t)
tiles = tiles[:a.max]
while len(tiles) % 12: tiles.append(np.full_like(tiles[0], 255))
cv2.imwrite(a.out, np.vstack([np.hstack(tiles[i:i + 12]) for i in range(0, len(tiles), 12)])); print(len(tiles))
