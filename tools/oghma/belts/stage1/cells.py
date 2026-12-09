#!/usr/bin/env python3
"""Stage 1 cell detector for the forest-belt palette p38-0707 (pixel space only).

Pipeline (deterministic, re-runnable; no OCR package, no model):
  1. boxes    - every cell box = a hole in an ink mask, union over 4 ink masks
                (boxes.py). MEASURED: ~22 x 15 px, any rotation.
  2. digits   - digit glyphs split from the box interior, matched by normalised
                cross-correlation against templates CUT FROM THIS SHEET
                (data/stage1/digit_templates.json; built by `templates`), at 5
                small rotations (text is rotated with some boxes).
                Pass 2 re-reads with prototypes re-learned from glyphs whose
                number was confirmed by a strict +1 neighbour (self-training).
  3. links    - n -> n+1 edges between nearby boxes, costed by box geometry
                (step along the long axis ~= box length, across ~= box height),
                assigned greedily (cheapest first, one succ/pred per box).
  4. repair   - fragments ending at n and starting at n+g (g=2..6) are joined
                when the gap length fits; unchained boxes lying on the gap are
                re-assigned the missing numbers ("reassigned", read value kept);
                remaining holes are searched for the expected digits without a
                box outline ("rescued"); what is still missing is "inferred".
  5. chains   - ordered cells, first/last, compass direction (pixel frame,
                y down = south), shape guess, gaps, strict +1 check.

Usage:
  cells.py templates [--labels "0:1,1:6,..."]   # cluster montage / write seeds
  cells.py run [--out-json PATH] [--debug-dir DIR]

Outputs (run):
  knowledge/upstream/belts/data/stage1/chains_v1.json
  knowledge/upstream/belts/data/stage1/chains_v1.report.txt
  /var/lib/upstream-sat/belts/work/stage1/detector/overview_v1.png (+ boxes.json)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import Counter, defaultdict

import cv2
import numpy as np
from scipy.spatial import cKDTree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import boxes as B  # noqa: E402

REPO = "~/lil_worker"
DATA = f"{REPO}/knowledge/upstream/belts/data/stage1"
WORK = "/var/lib/upstream-sat/belts/work/stage1/detector"
SEED = f"{DATA}/digit_templates.json"

ROTS = (-3.5, 0.0, 3.5)  # fine glyph rotation jitter (deg), on top of TEXT_ANGLES
KMEANS_K, KMEANS_SEED = 30, 7

# linking thresholds (cost is a relative step error, see step_cost)
LINK_R = 34.0        # px, max centre distance for a direct n -> n+1 edge
LINK_MAX_COST = 0.9  # direct edge accepted below this
GAP_MAX = 6          # largest number gap a fragment join may bridge
GAP_MAX_COST = 0.35  # relative length error allowed on a gap join
CONF_OK = 0.80       # digit NCC treated as a confident read
MARGIN_OK = 0.05     # best-minus-second digit score treated as unambiguous


# ============================================================ glyph reading
def _zn(v: np.ndarray) -> np.ndarray:
    v = v.reshape(-1).astype(np.float32)
    v = v - v.mean()
    return v / (np.linalg.norm(v) + 1e-6)


def glyph_views(gray: np.ndarray, gx: float, gy: float) -> np.ndarray:
    """Zero-mean/unit-norm vectors of the glyph window at every ROTS angle."""
    out = []
    for a in ROTS:
        r, c = B.GLYPH_WIN
        big = B.norm_glyph_big(gray, gx, gy)  # 2x window, rotate, crop centre
        if a != 0.0:
            M = cv2.getRotationMatrix2D((big.shape[1] / 2 - 0.5, big.shape[0] / 2 - 0.5), a, 1.0)
            big = cv2.warpAffine(big, M, (big.shape[1], big.shape[0]), flags=cv2.INTER_LINEAR)
        h0 = (big.shape[0] - r * B.GLYPH_UP) // 2
        w0 = (big.shape[1] - c * B.GLYPH_UP) // 2
        w = big[h0:h0 + r * B.GLYPH_UP, w0:w0 + c * B.GLYPH_UP]
        out.append(_zn(w))
    return np.stack(out)


class Templates:
    """digit -> list of prototype vectors (zero-mean, unit norm)."""

    def __init__(self, protos: dict[int, list[np.ndarray]]):
        self.digits = sorted(protos)
        self.P = np.stack([p for d in self.digits for p in protos[d]])
        self.owner = np.array([d for d in self.digits for _ in protos[d]])

    @classmethod
    def load(cls, path: str) -> "Templates":
        j = json.load(open(path))
        return cls({int(d): [_zn(np.array(v, np.float32)) for v in vs] for d, vs in j["protos"].items()})

    def score(self, views: np.ndarray) -> np.ndarray:
        """views (R x D) -> best NCC per digit (10,)"""
        s = (views @ self.P.T).max(0)  # best over rotations, per prototype
        out = np.full(10, -1.0, np.float32)
        for d in self.digits:
            out[d] = s[self.owner == d].max()
        return out


# Text in a box is upright on most of the sheet, but rotated by up to ~30 deg in
# some chains (КРАСИТЕЛЬ ~45 deg, ИГЛА ~60 deg: text runs along the belt), and NOT always by the box angle (parallelogram boxes keep upright
# text; some rotated rectangles carry text at a different angle). So the text
# angle is searched: the local window is de-rotated by each candidate and the
# reading with the best minimum digit score wins (tiny penalty per degree so that
# upright wins ties).
TEXT_ANGLES = tuple(float(a) for k in range(13) for a in ((0,) if k == 0 else (-7 * k, 7 * k)))  # 0, +-7 .. +-84
ANGLE_PENALTY = 0.0003  # per degree
EARLY_ACCEPT = 0.92     # upright reading this good -> no angle search (speed)
LOCAL = 24          # half size of the local window used for de-rotation


def _local(gray: np.ndarray, box: dict, theta: float):
    """Local window around the box, rotated by -theta (text made upright), plus the
    interior mask transformed the same way. Returns (L, mask)."""
    cx, cy = box["cx"], box["cy"]
    x0, y0 = int(round(cx)) - LOCAL, int(round(cy)) - LOCAL
    S = 2 * LOCAL + 1
    win = np.full((S, S), 255, np.uint8)
    xs, ys = max(0, x0), max(0, y0)
    xe, ye = min(gray.shape[1], x0 + S), min(gray.shape[0], y0 + S)
    win[ys - y0:ye - y0, xs - x0:xe - x0] = gray[ys:ye, xs:xe]
    m = np.zeros((S, S), np.uint8)
    # convex hull of the hole: a digit touching the outline notches the hole
    # contour, and the plain hole mask would cut that digit off
    hull = cv2.convexHull(np.array(box["contour"], np.int32) - [x0, y0])
    cv2.fillPoly(m, [hull.reshape(-1, 2)], 1)
    m = cv2.erode(m, np.ones((3, 3), np.uint8))
    if theta:
        M = cv2.getRotationMatrix2D((cx - x0, cy - y0), theta, 1.0)
        win = cv2.warpAffine(win, M, (S, S), flags=cv2.INTER_LINEAR, borderValue=255)
        m = cv2.warpAffine(m, M, (S, S), flags=cv2.INTER_NEAREST, borderValue=0)
    return win, m


def glyph_threshold(vals: np.ndarray) -> float:
    """Ink threshold for digits: GLYPH_THR, raised for faded (grey) print to the
    midpoint between the darkest ink (p3) and the paper (median)."""
    if vals.size < 10:
        return float(B.GLYPH_THR)
    lo, bg = np.percentile(vals, 3), np.median(vals)
    return float(min(200.0, max(B.GLYPH_THR, (lo + bg) / 2.0)))


def _read_local(L: np.ndarray, m: np.ndarray, T: "Templates"):
    patch = L.copy()
    patch[m == 0] = 255
    gl = B.split_glyphs(patch, glyph_threshold(L[m > 0]))
    digs, cents = [], []
    for x, y, w, h in gl[:4]:
        gx, gy = x + (w - 1) / 2.0, y + (h - 1) / 2.0
        s = T.score(glyph_views(L, gx, gy))
        o = np.argsort(-s)
        digs.append(dict(d=int(o[0]), s=float(s[o[0]]), margin=float(s[o[0]] - s[o[1]])))
        cents.append((gx, gy))
    return digs, cents


def read_box(gray: np.ndarray, box: dict, T: Templates) -> None:
    """Fill box['num'], box['digits'] [{d, s, margin}], box['conf'], box['margin'],
    box['text_rot'] and box['glyphs'] (glyph centres in the de-rotated local frame).
    The text angle is searched over TEXT_ANGLES (see there)."""
    best = None
    for th in TEXT_ANGLES:
        L, m = _local(gray, box, th)
        digs, cents = _read_local(L, m, T)
        ok = 1 <= len(digs) <= 3 and digs[0]["d"] != 0
        key = (ok, min((d["s"] for d in digs), default=0.0) - ANGLE_PENALTY * abs(th))
        if best is None or key > best[0]:
            best = (key, th, digs, cents)
        if th == 0.0 and ok and key[1] >= EARLY_ACCEPT:
            break
    (ok, _), th, digs, cents = best
    conf = min((d["s"] for d in digs), default=0.0)
    box["digits"], box["glyphs"], box["text_rot"] = digs, [[round(a, 2), round(b, 2)] for a, b in cents], th
    if ok:
        box["num"] = int("".join(str(d["d"]) for d in digs))
        box["conf"] = round(conf, 3)
        box["margin"] = round(min(d["margin"] for d in digs), 3)
    else:
        box["num"], box["conf"], box["margin"] = None, 0.0, 0.0


# ============================================================ linking
def box_frame(box: dict):
    a = math.radians(box["ang"])
    u = np.array([math.cos(a), math.sin(a)])
    return u, np.array([-u[1], u[0]])


def step_cost(bi: dict, bj: dict, g: int = 1) -> float:
    """Relative error of the step bi -> bj as g consecutive cell steps, either
    along bi's long axis (pitch = box length) or across it (pitch = box height)."""
    d = np.array([bj["cx"] - bi["cx"], bj["cy"] - bi["cy"]])
    u, v = box_frame(bi)
    a, p = abs(d @ u), abs(d @ v)
    W, H = bi["w"], bi["h"]
    row = (abs(a - g * W) + p) / (g * W)
    col = (a + abs(p - g * H)) / (g * H)
    best = min(row, col)
    # orientation change between the two boxes (turn pieces are allowed, priced)
    da = abs(((bi["ang"] - bj["ang"]) + 90) % 180 - 90)
    return best + da / 90.0


def link(boxes: list[dict], usable) -> tuple[dict, dict]:
    """Greedy one-to-one n -> n+1 assignment. Returns succ, pred maps."""
    idx = [i for i in range(len(boxes)) if usable(boxes[i])]
    P = np.array([[boxes[i]["cx"], boxes[i]["cy"]] for i in idx])
    tree = cKDTree(P)
    cand = []
    for a, b in tree.query_pairs(LINK_R):
        i, j = idx[a], idx[b]
        for s, t in ((i, j), (j, i)):
            if boxes[t]["num"] == boxes[s]["num"] + 1:
                c = step_cost(boxes[s], boxes[t])
                if c < LINK_MAX_COST:
                    cand.append((c, s, t))
    cand.sort()
    succ, pred = {}, {}
    for c, s, t in cand:
        if s in succ or t in pred:
            continue
        succ[s], pred[t] = t, s
    return succ, pred


def fragments(boxes, succ, pred, members) -> list[list[int]]:
    """Follow succ links into fragments. A link that turns back on the previous
    step (cos < REVERSAL_COS) is cut: the numbering never reverses along a belt,
    so such a link means a misread box (e.g. 6 read as 8 sitting behind 7)."""
    for i in members:
        if i in pred or i not in succ:
            continue
        cur = i
        while cur in succ:
            nx = succ[cur]
            if cur in pred:
                p = pred[cur]
                v1 = np.array([boxes[cur]["cx"] - boxes[p]["cx"], boxes[cur]["cy"] - boxes[p]["cy"]])
                v2 = np.array([boxes[nx]["cx"] - boxes[cur]["cx"], boxes[nx]["cy"] - boxes[cur]["cy"]])
                c = float(v1 @ v2) / (np.linalg.norm(v1) * np.linalg.norm(v2) + 1e-9)
                if c < REVERSAL_COS:
                    del succ[cur]
                    del pred[nx]
                    break
            cur = nx
    out = []
    for i in members:
        if i in pred:
            continue
        f = [i]
        while f[-1] in succ:
            f.append(succ[f[-1]])
        out.append(f)
    return out


REVERSAL_COS = -0.3


# ============================================================ helpers
def compass(dx: float, dy: float) -> str:
    # pixel frame: x east, y down = south
    ang = (math.degrees(math.atan2(dx, -dy)) + 360) % 360  # 0 = N, clockwise
    names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return names[int((ang + 22.5) // 45) % 8]


def shape_guess(cells: list[dict], pitch: float) -> str:
    """'block' : cells whose numbers differ by > 2 sit side by side (closer than
                 1.15 x the median box length) at >= 3 places - a 2-D grid;
    'loop'  : >= 6 cells and first and last within 2.5 box lengths;
    'line'  : everything else (straight, bent or with corners).
    A guess from geometry only; hairpins (two arms one box apart) can look
    like blocks."""
    real = [c for c in cells if c["src"] != "inferred"]
    if len(real) < 3:
        return "line"
    P = np.array([[c["x"], c["y"]] for c in real])
    ns = np.array([c["n"] for c in real])
    steps = [math.hypot(*(P[i] - P[i - 1])) for i in range(1, len(P)) if ns[i] - ns[i - 1] == 1]
    med = float(np.median(steps)) if steps else pitch
    tree = cKDTree(P)
    nonseq = sum(1 for a, b in tree.query_pairs(1.15 * pitch) if abs(ns[a] - ns[b]) > 2)
    if nonseq >= 3:
        return "block"
    if len(real) >= 6 and np.linalg.norm(P[0] - P[-1]) < 2.5 * pitch:
        return "loop"
    return "line"


def straightness(cells: list[dict]) -> float:
    P = np.array([[c["x"], c["y"]] for c in cells], float)
    if len(P) < 3:
        return 0.0
    m = P.mean(0)
    _, _, vt = np.linalg.svd(P - m)
    return float(np.abs((P - m) @ vt[1]).max())


# ============================================================ templates cmd
def all_glyph_windows(gray, boxes):
    V, owner = [], []
    for bi, b in enumerate(boxes):
        patch, x0, y0 = B.box_interior(gray, b)
        for x, y, w, h in B.split_glyphs(patch):
            V.append(B.norm_glyph(gray, x0 + x + (w - 1) / 2.0, y0 + y + (h - 1) / 2.0).ravel())
            owner.append(bi)
    return np.array(V, np.float32), owner


def cmd_templates(args):
    img = B.load()
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    boxes = B.detect_boxes(img)
    V, _ = all_glyph_windows(gray, boxes)
    Z = np.stack([_zn(v) for v in V])
    cv2.setRNGSeed(KMEANS_SEED)
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 100, 1e-4)
    _, lab, cent = cv2.kmeans(Z, KMEANS_K, None, crit, 5, cv2.KMEANS_PP_CENTERS)
    lab = lab.ravel()
    os.makedirs(WORK, exist_ok=True)
    r, c = B.GLYPH_WIN
    hh, ww = r * B.GLYPH_UP, c * B.GLYPH_UP
    rows = []
    for k in range(KMEANS_K):
        ids = np.where(lab == k)[0][:16]
        tiles = [cv2.resize((255 - V[i].reshape(hh, ww) * 255).astype(np.uint8), (ww * 3, hh * 3),
                            interpolation=cv2.INTER_NEAREST) for i in ids]
        while len(tiles) < 16:
            tiles.append(np.full((hh * 3, ww * 3), 255, np.uint8))
        hdr = np.full((hh * 3, 60), 255, np.uint8)
        cv2.putText(hdr, str(k), (5, 25), 0, 0.7, 0, 2)
        cv2.putText(hdr, str(int((lab == k).sum())), (5, 50), 0, 0.4, 0, 1)
        rows.append(np.hstack([hdr] + tiles))
    cv2.imwrite(f"{WORK}/template_clusters.png", np.vstack(rows))
    print(f"{len(boxes)} boxes, {len(V)} glyphs, montage {WORK}/template_clusters.png")
    if not args.labels:
        return
    labels = {int(a): b for a, b in (p.split(":") for p in args.labels.split(","))}
    protos = defaultdict(list)
    for k, d in labels.items():
        if d.isdigit():
            members = Z[lab == k]
            protos[int(d)].append(np.round(members.mean(0), 4).tolist())
    os.makedirs(DATA, exist_ok=True)
    json.dump(dict(
        note="Digit prototypes cut from p38-0707 itself: k-means (k=%d, cv2 seed %d) over all "
             "in-box glyph windows (%dx%d native, x%d), each cluster labelled by eye from "
             "template_clusters.png; '?' clusters (mixed/rotated) excluded." % (
                 KMEANS_K, KMEANS_SEED, r, c, B.GLYPH_UP),
        labels={str(k): v for k, v in labels.items()},
        win=[hh, ww], protos={str(d): v for d, v in sorted(protos.items())}),
        open(SEED, "w"))
    print(f"wrote {SEED}: " + ", ".join(f"{d}:{len(v)}" for d, v in sorted(protos.items())))


# ============================================================ run cmd
def refine_templates(gray, boxes, succ, pred) -> Templates:
    """Prototypes re-learned from glyphs of boxes whose read number is confirmed by
    a +1 neighbour on at least one side AND whose digit reads are confident."""
    per = defaultdict(list)
    for i, b in enumerate(boxes):
        if b["num"] is None or not (i in succ or i in pred):
            continue
        if b["conf"] < CONF_OK or b["margin"] < MARGIN_OK:
            continue
        L, _ = _local(gray, b, b["text_rot"])
        for d, (gx, gy) in zip(b["digits"], b["glyphs"]):
            per[d["d"]].append(_zn(B.norm_glyph(L, gx, gy)))
    protos = {}
    for d, vs in per.items():
        Z = np.stack(vs)
        k = min(4, max(1, len(vs) // 40))
        if k == 1:
            protos[d] = [_zn(Z.mean(0))]
            continue
        cv2.setRNGSeed(KMEANS_SEED)
        crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 50, 1e-4)
        _, lab, cent = cv2.kmeans(Z, k, None, crit, 3, cv2.KMEANS_PP_CENTERS)
        protos[d] = [_zn(c) for c in cent]
    return Templates(protos), {d: len(v) for d, v in sorted(per.items())}


def is_sure(b) -> bool:
    return b.get("num") is not None and b["conf"] >= 0.85 and b["margin"] >= 0.1


def usable(b):
    return b.get("num") is not None


def assemble(gray, boxes, T):
    """Link, join fragments over gaps, reassign/rescue/infer. Returns chains."""
    succ, pred = link(boxes, usable)
    members = [i for i, b in enumerate(boxes) if usable(b)]
    frags = fragments(boxes, succ, pred, members)
    in_chain = {i for f in frags if len(f) >= 2 for i in f}
    loose = [i for i, b in enumerate(boxes) if i not in in_chain]
    loose_tree = cKDTree(np.array([[boxes[i]["cx"], boxes[i]["cy"]] for i in loose])) if loose else None

    # --- gap joins: tail(n) -> head(n+g), g = 2..GAP_MAX
    heads = {f[0]: f for f in frags
             if len(f) >= 2 or (boxes[f[0]]["conf"] >= CONF_OK and boxes[f[0]]["margin"] >= MARGIN_OK)}
    tails = {f[-1]: f for f in frags if len(f) >= 2}
    P = np.array([[boxes[h]["cx"], boxes[h]["cy"]] for h in heads]) if heads else np.zeros((0, 2))
    hkeys = list(heads)
    htree = cKDTree(P) if len(P) else None
    cand = []
    for t, ft in tails.items():
        bt = boxes[t]
        prev = boxes[ft[-2]]
        stepv = np.array([bt["cx"] - prev["cx"], bt["cy"] - prev["cy"]])
        sl = np.linalg.norm(stepv)
        if htree is None or sl == 0:
            continue
        for k in htree.query_ball_point([bt["cx"], bt["cy"]], (GAP_MAX + 0.6) * max(bt["w"], sl)):
            h = hkeys[k]
            fh = heads[h]
            if fh is ft:
                continue
            g = boxes[h]["num"] - bt["num"]
            if not (2 <= g <= GAP_MAX):
                continue
            d = np.array([boxes[h]["cx"] - bt["cx"], boxes[h]["cy"] - bt["cy"]])
            exp = stepv * g
            err = np.linalg.norm(d - exp) / np.linalg.norm(exp)
            if err < GAP_MAX_COST:
                cand.append((err, t, h, g))
            # printed skip: n -> n+2 sitting ONE step away (АФГАНИСТАН prints 13, 15)
            serr = np.linalg.norm(d - stepv) / sl
            if g == 2 and serr < GAP_MAX_COST and is_sure(boxes[h]) and is_sure(bt):
                cand.append((serr - 1.0, t, h, -2))
    cand.sort()
    joined_t, joined_h, joins = set(), set(), []
    for err, t, h, g in cand:
        if t in joined_t or h in joined_h:
            continue
        joined_t.add(t)
        joined_h.add(h)
        joins.append((t, h, g, err))

    # build chains as lists of cell dicts
    nxt = {t: (h, g) for t, h, g, _ in joins}  # g < 0: printed skip of |g|
    has_prev = {h for _, h, _, _ in joins}
    chains = []
    used_loose = set()
    skip_heads = set()
    for f in frags:
        if len(f) < 2 and f[0] not in nxt:
            continue
        if f[0] in has_prev:
            continue
        cells = []
        cur = f
        seen = set()
        while True:
            if id(cur) in seen:
                break
            seen.add(id(cur))
            for i in cur:
                cells.append(_cell(boxes[i], i, boxes[i]["num"], "detected"))
                if i in skip_heads:
                    cells[-1]["skip_before"] = True
            t = cur[-1]
            if t not in nxt:
                break
            h, g = nxt[t]
            bt, bh = boxes[t], boxes[h]
            if g < 0:  # printed skip: no filling, the first cell after it is flagged
                cur = heads[h]
                skip_heads.add(h)
                continue
            cells += fill_gap(gray, boxes, loose, loose_tree, used_loose, T, bt["num"], g,
                              (bt["cx"], bt["cy"]), (bh["cx"], bh["cy"]), bt)
            cur = heads[h]
        chains.append(cells)
    chains = sanitize(chains)
    for _ in range(4):  # extend ends, then join chains whose ends now meet; repeat
        chains = extend_ends(gray, boxes, chains, loose, loose_tree, used_loose, T)
        chains, nj = join_chains(gray, boxes, chains, loose, loose_tree, used_loose, T, joins)
        if not nj:
            break
    chains = sanitize(absorb_duplicates(chains))
    # --- singletons: loose boxes never placed
    placed = {c["box"] for ch in chains for c in ch if c.get("box") is not None}
    orphans = [i for i in range(len(boxes)) if i not in placed]
    return chains, orphans, joins


EXT_MAX = 8  # cells an end may be extended by rescue


def plausible_misread(read, n) -> bool:
    """A confident read that still may be cell n: a lost digit ('7' for 17, '2'
    for 21) or one wrong digit of the same length ('16' for 18). A read of 1 is
    never accepted as something else: 1 is where a NEW chain starts."""
    if read is None:
        return True
    a, b = str(read), str(n)
    if read == 1 or a == b:
        return read == n
    if len(a) < len(b):
        it = iter(b)
        return all(ch in it for ch in a)
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    return False


def extend_ends(gray, boxes, chains, loose, loose_tree, used_loose, T):
    """Extend each chain beyond its ends by one step at a time: an unchained box
    at the expected spot whose read equals n (or is unsure) is taken, else the
    digits of n are searched without an outline (rescue). Stops at the first
    miss (no 'inferred' at ends: an end is never invented), at n = 0, or when
    the spot is already a cell of another chain - if that cell continues the
    numbering (another chain's head n+1 / tail n-1), the chains are merged."""
    def occ_index(chs):
        pts, who = [], []
        for ci, ch in enumerate(chs):
            for k, c in enumerate(ch or ()):
                pts.append((c["x"], c["y"]))
                who.append((ci, k))
        return (cKDTree(np.array(pts)) if pts else None), who

    failed = set()

    def take(n, x, y, ref):
        key = (int(round(x)), int(round(y)), n)
        if key in failed:
            return None
        if loose_tree is not None:
            for k in loose_tree.query_ball_point([x, y], 0.35 * ref["w"]):
                i = loose[k]
                b = boxes[i]
                if i in used_loose:
                    continue
                if b.get("num") == n or b.get("conf", 0) < CONF_OK or plausible_misread(b.get("num"), n):
                    used_loose.add(i)
                    return _cell(b, i, n, "detected" if b.get("num") == n else "reassigned")
        sc, x, y = rescue_score(gray, x, y, n, T, ref.get("rot", 0.0), where=True)
        if sc >= CONF_OK:
            return dict(n=int(n), x=round(x, 1), y=round(y, 1), w=ref["w"], h=ref["h"], ang=ref["ang"],
                        conf=round(sc, 3), read=None, box=None, src="rescued", rot=ref.get("rot", 0.0))
        failed.add(key)
        return None

    changed = True
    while changed:
        changed = False
        tree, who = occ_index(chains)
        for ci, ch in enumerate(chains):
            if ch is None:
                continue
            for end in ("tail", "head"):
                for _ in range(EXT_MAX):
                    real = [c for c in ch if c["src"] != "inferred"]
                    if len(real) < 2:
                        break
                    a, b = (real[-2], real[-1]) if end == "tail" else (real[1], real[0])
                    gstep = abs(b["n"] - a["n"]) or 1
                    sx, sy = (b["x"] - a["x"]) / gstep, (b["y"] - a["y"]) / gstep
                    n = b["n"] + (1 if end == "tail" else -1)
                    if n < 1:
                        break
                    x, y = b["x"] + sx, b["y"] + sy
                    hit = [who[k] for k in tree.query_ball_point([x, y], 0.35 * b["w"])] if tree else []
                    hit = [h for h in hit if h[0] != ci and chains[h[0]] is not None]
                    if hit:
                        oj, ok_ = hit[0]
                        other = chains[oj]
                        if end == "tail" and ok_ == 0 and other[0]["n"] == n:
                            ch.extend(other)
                            chains[oj] = None
                            changed = True
                        elif end == "head" and ok_ == len(other) - 1 and other[-1]["n"] == n:
                            ch[:0] = other
                            chains[oj] = None
                            changed = True
                        break
                    cell = take(n, x, y, b)
                    if cell is None:
                        break
                    if end == "tail":
                        ch.append(cell)
                    else:
                        ch.insert(0, cell)
                if changed:
                    break
            if changed:
                break
    return [c for c in chains if c is not None]


SRC_RANK = {"detected": 0, "reassigned": 1, "rescued": 2, "inferred": 3}


def sanitize(chains):
    """A chain must not visit the same spot twice. When two cells of one chain
    are closer than 0.4 box length, the spot keeps ONE number: if one cell is
    box-backed and the other is not, the box takes the non-box cell's number
    (its read is kept, src 'reassigned') - the non-box number came from
    interpolation between two anchors and is the better-founded one; the box's
    old number is removed. Otherwise the later cell is removed. A removal in
    the middle splits the chain."""
    out = []
    for ch in chains:
        cells = [dict(c) for c in ch]
        drop = set()
        for i in range(len(cells)):
            for j in range(i + 1, len(cells)):
                if i in drop or j in drop:
                    continue
                a, b = cells[i], cells[j]
                if math.hypot(a["x"] - b["x"], a["y"] - b["y"]) >= 0.4 * a["w"]:
                    continue
                if a["n"] == b["n"] and (a.get("dup_before") or b.get("dup_before")):
                    continue
                boxa, boxb = a.get("box") is not None, b.get("box") is not None
                if boxa != boxb:
                    nb_i, bx_i = (j, i) if boxa else (i, j)  # non-box cell index, box cell index
                    box, n = cells[bx_i], cells[nb_i]["n"]
                    cells[nb_i] = dict(box, n=n, src="detected" if box.get("read") == n else "reassigned")
                    drop.add(bx_i)
                else:
                    drop.add(j)
        kept = [c for k, c in enumerate(cells) if k not in drop]
        cur = []
        for c in kept:
            if cur and c["n"] != cur[-1]["n"] + 1 and not (c.get("skip_before") and c["n"] == cur[-1]["n"] + 2) \
                    and not (c.get("dup_before") and c["n"] == cur[-1]["n"]):
                out.append(cur)
                cur = []
            cur.append(c)
        if cur:
            out.append(cur)
    return [c for c in out if len(c) >= 2 or (c and c[0].get("box") is not None)]


def absorb_duplicates(chains):
    """Two chains that share a cell (same n, centres closer than 0.4 box length)
    describe the same printed chain (e.g. a gap was filled by rescue while the
    real boxes formed their own short fragment). Merge them by number, keeping
    the better-evidenced cell for each n; merge only if the union is contiguous
    and every shared n agrees in position."""
    changed = True
    while changed:
        changed = False
        idx = {}
        for ci, ch in enumerate(chains):
            for c in ch:
                idx.setdefault(c["n"], []).append((ci, c))
        for n, lst in idx.items():
            for a in range(len(lst)):
                for b in range(a + 1, len(lst)):
                    (ia, ca), (ib, cb) = lst[a], lst[b]
                    if ia == ib or math.hypot(ca["x"] - cb["x"], ca["y"] - cb["y"]) > 0.4 * ca["w"]:
                        continue
                    A, Bc = chains[ia], chains[ib]
                    byn = {c["n"]: c for c in A}
                    ok = True
                    for c in Bc:
                        if c["n"] in byn:
                            o = byn[c["n"]]
                            if math.hypot(o["x"] - c["x"], o["y"] - c["y"]) > 0.4 * o["w"] and \
                                    o.get("box") is not None and c.get("box") is not None:
                                ok = False
                                break
                            if SRC_RANK[c["src"]] < SRC_RANK[o["src"]]:
                                byn[c["n"]] = c
                        else:
                            byn[c["n"]] = c
                    ns = sorted(byn)
                    skips = {k for k in ns if byn[k].get("skip_before")}
                    if not ok or len(ns) + len(skips) != ns[-1] - ns[0] + 1:
                        continue
                    chains[ia] = [byn[k] for k in ns]
                    del chains[ib]
                    changed = True
                    break
                if changed:
                    break
            if changed:
                break
    return chains


RELAX_G = 3        # a turn/corner join may bridge at most this number gap
RELAX_COST = 1.0   # ... with this relative error (straight-line prediction fails at turns)


def join_chains(gray, boxes, chains, loose, loose_tree, used_loose, T, joins):
    """Chain-level join A(..n) + B(n+g..), g = 1..GAP_MAX: straight-line fit as in
    the fragment pass (err < GAP_MAX_COST), or - when B does not start at 1 and
    the gap is small (g <= RELAX_G, distance <= (g + 0.6) pitch) - a relaxed fit
    for corners where the belt turns. Missing cells are filled by _fill."""
    cand = []
    for ai, A in enumerate(chains):
        real = [c for c in A if c["src"] != "inferred"]
        if len(real) < 2:
            continue
        t, p = real[-1], real[-2]
        gs = (t["n"] - p["n"]) or 1
        sx, sy = (t["x"] - p["x"]) / gs, (t["y"] - p["y"]) / gs
        sl = math.hypot(sx, sy)
        for bi, Bc in enumerate(chains):
            if bi == ai:
                continue
            h = Bc[0]
            g = h["n"] - t["n"]
            if g == 0 and len(Bc) >= 2 and t.get("read") == t["n"] and h.get("read") == h["n"] \
                    and min(t["conf"], h["conf"]) >= 0.85 \
                    and 0.6 * t["h"] <= math.hypot(h["x"] - t["x"], h["y"] - t["y"]) <= 1.4 * t["w"]:
                # printed duplicate: the palette repeats a number in the next box
                # (САПСАН prints 19, 20, 20, 21) - joined and reported, not filled.
                # Refused when any OTHER cell numbered n-1 sits next to B's head:
                # then B is just the continuation of a different chain that
                # happens to pass by (ЛИНКОР 13 next to МАСКА 13).
                rival = any(c["n"] == h["n"] - 1 and math.hypot(c["x"] - h["x"], c["y"] - h["y"]) < 1.6 * t["w"]
                            for ci, C2 in enumerate(chains) if ci != ai for c in C2)
                if not rival:
                    cand.append((2.0, ai, bi, 0, "duplicate"))
                continue
            if not (1 <= g <= GAP_MAX):
                continue
            dx, dy = h["x"] - t["x"], h["y"] - t["y"]
            d = math.hypot(dx, dy)
            err = math.hypot(dx - sx * g, dy - sy * g) / (g * sl + 1e-9)
            pitch = max(t["w"], sl)
            if err < GAP_MAX_COST and d <= (g + 0.6) * pitch:
                cand.append((err, ai, bi, g, "straight"))
            elif g == 1 and len(Bc) >= 2 and 1.6 * sl <= d <= 3.4 * sl:
                # numbering jumps OVER a crossing chain (n on one side, n+1 on the
                # other, the crossing chain's box in between): collinear with the
                # tail step, B continues the same way, and some other chain's
                # cell sits between the two ends
                u = np.array([sx, sy]) / (sl + 1e-9)
                dv = np.array([dx, dy])
                perp = abs(dv[0] * u[1] - dv[1] * u[0])
                b2 = Bc[1]
                v2 = np.array([b2["x"] - h["x"], b2["y"] - h["y"]])
                cosb = float(v2 @ u) / (np.linalg.norm(v2) + 1e-9)
                mid = (np.array([t["x"], t["y"]]) + np.array([h["x"], h["y"]])) / 2
                between = any(math.hypot(c["x"] - mid[0], c["y"] - mid[1]) < 0.8 * d / 2
                              for ci, C2 in enumerate(chains) if ci not in (ai, bi) for c in C2)
                if perp < 0.35 * sl and cosb > 0.8 and between:
                    cand.append((0.5 + perp / sl, ai, bi, 1, "over_crossing"))
            elif h["n"] != 1 and g <= RELAX_G and err < RELAX_COST and d <= (g + 0.6) * pitch:
                cand.append((err + 1.0, ai, bi, g, "corner"))
    cand.sort()
    used_a, used_b, merged, kinds = set(), set(), {}, {}
    for err, ai, bi, g, how in cand:
        if ai in used_a or bi in used_b or ai == bi:
            continue
        # no cycles: follow merges from bi; must not reach ai
        k, ok = bi, True
        while k in merged:
            k = merged[k]
            if k == ai:
                ok = False
                break
        if not ok:
            continue
        used_a.add(ai)
        used_b.add(bi)
        merged[ai] = bi
        kinds[ai] = how
        joins.append((ai, bi, g, round(err, 3), how))
    if not merged:
        return chains, 0
    out, heads = [], set(range(len(chains))) - set(merged.values())
    for hi in sorted(heads):
        cells = list(chains[hi])
        k = hi
        while k in merged:
            nb = merged[k]
            t, h = cells[-1], chains[nb][0]
            g = h["n"] - t["n"]
            if kinds.get(k) == "over_crossing":
                cells.append(dict(chains[nb][0], jump_before=True))
                cells.extend(chains[nb][1:])
                k = nb
                continue
            if g == 0:
                cells.append(dict(chains[nb][0], dup_before=True))
                cells.extend(chains[nb][1:])
                k = nb
                continue
            ref = dict(cx=t["x"], cy=t["y"], w=t["w"], h=t["h"], ang=t["ang"], text_rot=t.get("rot", 0.0))
            cells += fill_gap(gray, boxes, loose, loose_tree, used_loose, T, t["n"], g,
                              (t["x"], t["y"]), (h["x"], h["y"]), ref)
            cells.extend(chains[nb])
            k = nb
        out.append(cells)
    return out, len(merged)


def _cell(b, i, n, src):
    return dict(n=int(n), x=round(b["cx"], 1), y=round(b["cy"], 1), w=round(b["w"], 1),
                h=round(b["h"], 1), ang=round(b["ang"], 1), conf=b.get("conf", 0.0),
                read=b.get("num"), src=src, box=i, rot=b.get("text_rot", 0.0))


def fill_gap(gray, boxes, loose, loose_tree, used_loose, T, n0, g, p0, p1, ref):
    """Cells n0+1 .. n0+g-1 between anchors p0 (cell n0) and p1 (cell n0+g).
    If exactly g-1 unused unchained boxes lie in the corridor between the
    anchors (a belt turning a corner breaks straight interpolation), they are
    taken in order of their projection on p0->p1. Otherwise each spot is filled
    by _fill at the interpolated position."""
    p0, p1 = np.array(p0, float), np.array(p1, float)
    if g < 2:
        return []
    if loose_tree is not None:
        mid, L = (p0 + p1) / 2, np.linalg.norm(p1 - p0)
        near = [loose[k] for k in loose_tree.query_ball_point(mid, L / 2 + 0.5 * ref["w"])]
        near = [i for i in near if i not in used_loose
                and min(np.linalg.norm(np.array([boxes[i]["cx"], boxes[i]["cy"]]) - p) for p in (p0, p1)) > 0.5 * ref["w"]]
        if len(near) == g - 1:
            u = (p1 - p0) / (L + 1e-9)
            near.sort(key=lambda i: (np.array([boxes[i]["cx"], boxes[i]["cy"]]) - p0) @ u)
            steps = [np.linalg.norm(np.array([boxes[b]["cx"], boxes[b]["cy"]]) - np.array([boxes[a]["cx"], boxes[a]["cy"]]))
                     for a, b in zip(near[:-1], near[1:])]
            if all(s_ < 1.7 * ref["w"] for s_ in steps):
                out = []
                for k, i in enumerate(near):
                    used_loose.add(i)
                    n = n0 + 1 + k
                    out.append(_cell(boxes[i], i, n, "detected" if boxes[i].get("num") == n else "reassigned"))
                return out
    return [_fill(gray, boxes, loose, loose_tree, used_loose, T, n0 + s_,
                  p0[0] + (p1[0] - p0[0]) * s_ / g, p0[1] + (p1[1] - p0[1]) * s_ / g, ref) for s_ in range(1, g)]


def _fill(gray, boxes, loose, loose_tree, used_loose, T, n, x, y, ref):
    """Cell n expected at (x, y): an unchained box there -> reassigned;
    else digits there without an outline -> rescued; else inferred."""
    if loose_tree is not None:
        for k in sorted(loose_tree.query_ball_point([x, y], 0.35 * ref["w"]),
                        key=lambda k: (boxes[loose[k]]["cx"] - x) ** 2 + (boxes[loose[k]]["cy"] - y) ** 2):
            i = loose[k]
            if i in used_loose:
                continue
            used_loose.add(i)
            b = boxes[i]
            src = "detected" if b.get("num") == n else "reassigned"
            return _cell(b, i, n, src)
    rot = ref.get("text_rot", ref.get("rot", 0.0))
    s, rx, ry = rescue_score(gray, x, y, n, T, rot, RESCUE_R_GAP, where=True)
    if s >= RESCUE_OK_GAP:
        x, y = rx, ry
    cell = dict(n=int(n), x=round(x, 1), y=round(y, 1), w=round(ref["w"], 1), h=round(ref["h"], 1),
                ang=round(ref["ang"], 1), conf=round(s, 3), read=None, box=None, rot=rot,
                src="rescued" if s >= RESCUE_OK_GAP else "inferred")
    if cell["src"] == "inferred":
        cell["conf"] = 0.0
    return cell


RESCUE_R = 7          # px (native): search radius around the expected cell centre (chain ends)
RESCUE_R_GAP = 10     # ... inside a gap (both sides anchored, interpolation may be off)
RESCUE_OK_GAP = 0.72  # rescue threshold inside a gap; ends use CONF_OK.
# MEASURED (150 random detected cells): true n at a true box scores >= 0.80 in
# 98%; a WRONG n at a real box scores >= 0.80 in 1.3%, >= 0.72 in 3.3%; a random
# off-cell spot >= 0.72 in 0.7%. Inside a gap the cell exists either way (the
# sequence demands it), the threshold only decides 'rescued' vs 'inferred'.
RESCUE_ADV = (5, 6, 7, 8)  # px (native): digit advance tried for 2-3 digit numbers


RESCUE_MARGIN = 0.04  # rescued digit must beat every other digit at its spot by this


def rescue_score(gray, x, y, n, T, text_rot=0.0, R=None, where=False):
    """Look for the printed number n around (x, y) when no box was found there
    (outline broken by a label / green strip, or the box overlaps another chain's
    box at a junction). Sliding NCC (cv2.matchTemplate) of ALL digit prototypes
    over the de-rotated, x2 upsampled darkness window, at the neighbour cell's
    text angle +-7 deg; for multi-digit n the digit maps are combined at a fixed
    advance. A position counts only if each digit of n beats every other digit
    there by RESCUE_MARGIN. Returns the best min-digit score with the number
    centre within RESCUE_R px of (x, y), else 0 (with where=True: (score, bx, by),
    the image position of the best number centre). No connected components, so
    digits touching strokes still match."""
    RESCUE_R = R or globals()["RESCUE_R"]
    up = B.GLYPH_UP
    th_, tw_ = B.GLYPH_WIN[0] * up, B.GLYPH_WIN[1] * up
    digits = [int(ch) for ch in str(n)]
    best, best_xy = 0.0, (x, y)
    fake = dict(cx=x, cy=y, contour=[[x - 1, y - 1], [x + 1, y - 1], [x + 1, y + 1], [x - 1, y + 1]])
    half = RESCUE_R + 4 * len(digits) + 6  # native half-size of the search crop
    for th in (text_rot - 7.0, text_rot, text_rot + 7.0):
        L, _ = _local(gray, fake, th)
        crop = L[LOCAL - half:LOCAL + half + 1, LOCAL - half:LOCAL + half + 1]
        dark = (255.0 - cv2.resize(crop, None, fx=up, fy=up, interpolation=cv2.INTER_LINEAR).astype(np.float32)) / 255.0
        allm = np.stack([np.max([cv2.matchTemplate(dark, T.P[k].reshape(th_, tw_).astype(np.float32),
                                                   cv2.TM_CCOEFF_NORMED) for k in np.where(T.owner == d)[0]], axis=0)
                         if d in T.digits else None for d in range(10)])
        H, W = allm.shape[1:]
        c0r, c0c = half * up - th_ / 2.0, half * up - tw_ / 2.0  # map index of a digit centred at (x, y)
        advs = RESCUE_ADV if len(digits) > 1 else (0,)
        for adv in advs:
            off = [(k - (len(digits) - 1) / 2.0) * adv * up for k in range(len(digits))]
            for dr in range(-RESCUE_R * up, RESCUE_R * up + 1, 2):
                for dc in range(-RESCUE_R * up, RESCUE_R * up + 1, 2):
                    sc = 1.0
                    for d, o in zip(digits, off):
                        r, c = int(round(c0r + dr)), int(round(c0c + dc + o))
                        if not (0 <= r < H and 0 <= c < W):
                            sc = 0.0
                            break
                        col = allm[:, r, c]
                        other = np.max(np.delete(col, d))
                        if col[d] - other < RESCUE_MARGIN:
                            sc = 0.0
                            break
                        sc = min(sc, float(col[d]))
                    if sc > best:
                        best = sc
                        # back to image coords: offset (dr, dc) is in the de-rotated
                        # x2 frame; rotate it back by th around (x, y)
                        a = math.radians(th)
                        u, v = dc / up, dr / up
                        best_xy = (x + u * math.cos(a) + v * math.sin(a), y - u * math.sin(a) + v * math.cos(a))
    if where:
        return (best, *best_xy) if best > 0 else (0.0, x, y)
    return best


def cmd_run(args):
    img = B.load()
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    boxes = B.detect_boxes(img)
    T0 = Templates.load(SEED)
    for b in boxes:
        read_box(gray, b, T0)
    succ, pred = link(boxes, usable)
    T1, nlearn = refine_templates(gray, boxes, succ, pred)
    changed = 0
    for b in boxes:
        before = b["num"]
        read_box(gray, b, T1)
        changed += before != b["num"]
    chains, orphans, joins = assemble(gray, boxes, T1)

    # ---------------------------------------------------- chain records
    out_chains = []
    for k, cells in enumerate(sorted(chains, key=lambda c: (round(c[0]["y"] / 50), c[0]["x"]))):
        ns = [c["n"] for c in cells]
        viol = [dict(at=i, prev=ns[i - 1], n=ns[i],
                     kind="printed_skip" if cells[i].get("skip_before") else
                     "printed_duplicate" if cells[i].get("dup_before") else "unexplained")
                for i in range(1, len(ns)) if ns[i] != ns[i - 1] + 1]
        pitch = float(np.median([c["w"] for c in cells]))
        # geometric sanity of each +1 step: length vs the chain's median step
        steps = [math.hypot(cells[i]["x"] - cells[i - 1]["x"], cells[i]["y"] - cells[i - 1]["y"])
                 for i in range(1, len(cells))]
        med = float(np.median(steps)) if steps else 0.0
        anomalies = [dict(between=[ns[i], ns[i + 1]], step_px=round(st, 1), median_px=round(med, 1))
                     for i, st in enumerate(steps) if med and not (0.45 * med <= st <= 1.7 * med)
                     and not cells[i + 1].get("jump_before")]
        jumps = [ns[i] for i in range(1, len(cells)) if cells[i].get("jump_before")]
        dx, dy = cells[-1]["x"] - cells[0]["x"], cells[-1]["y"] - cells[0]["y"]
        out_chains.append(dict(
            id=f"c{k:04d}", first=ns[0], last=ns[-1], n_cells=len(cells),
            n_detected=sum(c["src"] == "detected" for c in cells),
            n_reassigned=sum(c["src"] == "reassigned" for c in cells),
            n_rescued=sum(c["src"] == "rescued" for c in cells),
            inferred=[c["n"] for c in cells if c["src"] == "inferred"],
            direction=compass(dx, dy), shape=shape_guess(cells, pitch),
            max_dev_px=round(straightness(cells), 1),
            strict_plus1=not viol, violations=viol, step_anomalies=anomalies, crossing_jumps_before=jumps,
            bbox=[round(min(c["x"] for c in cells)), round(min(c["y"] for c in cells)),
                  round(max(c["x"] for c in cells)), round(max(c["y"] for c in cells))],
            cells=[{k2: c[k2] for k2 in ("n", "x", "y", "w", "h", "ang", "conf", "read", "src")} for c in cells]))
        for c_out, c_in in zip(out_chains[-1]["cells"], cells):
            for flag in ("skip_before", "dup_before", "jump_before"):
                if c_in.get(flag):
                    c_out[flag] = True

    # orphans (boxes in no chain of >= 2)
    orph = []
    for i in orphans:
        b = boxes[i]
        orph.append(dict(x=round(b["cx"], 1), y=round(b["cy"], 1), read=b["num"], conf=b["conf"],
                         margin=b["margin"], n_glyphs=len(b["glyphs"])))

    # cells of DIFFERENT chains on the same spot (< 0.4 box length): a cell claimed twice
    allc = [(c["id"], x) for c in out_chains for x in c["cells"]]
    P = np.array([[x["x"], x["y"]] for _, x in allc]) if allc else np.zeros((0, 2))
    overlaps = []
    if len(P):
        for a, b in sorted(cKDTree(P).query_pairs(0.4 * 22.0)):
            (ia, xa), (ib, xb) = allc[a], allc[b]
            overlaps.append(dict(a=ia, na=xa["n"], src_a=xa["src"], b=ib, nb=xb["n"], src_b=xb["src"],
                                 x=round(xa["x"]), y=round(xa["y"]), same_chain=ia == ib))

    tot = Counter()
    for c in out_chains:
        for cell in c["cells"]:
            tot[cell["src"]] += 1
    summary = dict(
        boxes_detected=len(boxes),
        boxes_by_mask=dict(Counter(b["src"] for b in boxes)),
        boxes_read=sum(b["num"] is not None for b in boxes),
        boxes_conf_ok=sum(b["num"] is not None and b["conf"] >= CONF_OK and b["margin"] >= MARGIN_OK
                          for b in boxes),
        reads_changed_by_pass2=changed, learned_glyphs_per_digit=nlearn,
        chains=len(out_chains), chain_cells=sum(tot.values()), cells_by_src=dict(tot),
        chains_strict_plus1=sum(c["strict_plus1"] for c in out_chains),
        violations_by_kind=dict(Counter(v["kind"] for c in out_chains for v in c["violations"])),
        chains_with_step_anomaly=sum(bool(c["step_anomalies"]) for c in out_chains),
        crossing_jumps=sum(len(c["crossing_jumps_before"]) for c in out_chains),
        cells_read_differs=sum(1 for c in out_chains for x in c["cells"]
                               if x["read"] is not None and x["read"] != x["n"]),
        gap_joins=len(joins), orphans=len(orph), overlapping_cells=len(overlaps),
        orphans_with_confident_read=sum(o["read"] is not None and o["conf"] >= CONF_OK for o in orph),
        shapes=dict(Counter(c["shape"] for c in out_chains)),
        chains_starting_at_1=sum(c["first"] == 1 for c in out_chains),
        # a chain whose first cell is near the sheet edge was cut by the sheet
        chains_not_at_1_sheet_edge=sum(c["first"] != 1 and _at_edge(c["cells"][0]) for c in out_chains),
        chains_not_at_1_interior=sum(c["first"] != 1 and not _at_edge(c["cells"][0]) for c in out_chains),
        chain_len_hist=dict(sorted(Counter(min(c["n_cells"], 30) for c in out_chains).items())),
    )
    res = dict(
        version="chains_v1", source=B.SRC, frame="pixels (x right, y down; direction N = up)",
        method=__doc__.strip().splitlines()[0],
        params=dict(ink_masks=B.INK_MASKS, rots=ROTS, link_r=LINK_R, link_max_cost=LINK_MAX_COST,
                    gap_max=GAP_MAX, gap_max_cost=GAP_MAX_COST, conf_ok=CONF_OK, margin_ok=MARGIN_OK),
        cell_src_legend=dict(detected="box found and its read number equals the sequence number",
                             reassigned="box found, read differently, placed by sequence (read kept)",
                             rescued="no box outline, digits of n found at the expected spot",
                             inferred="nothing found; position interpolated between neighbours"),
        summary=summary, chains=out_chains, orphans=orph, overlaps=overlaps)
    out = args.out_json or f"{DATA}/chains_v1.json"
    os.makedirs(os.path.dirname(out), exist_ok=True)
    json.dump(res, open(out, "w"), ensure_ascii=False, indent=0)
    print(json.dumps(summary, indent=1))
    write_report(res, out.replace(".json", ".report.txt"))
    draw(img, boxes, out_chains, orph, args.debug_dir or WORK)


EDGE_PX = 100  # px; heuristic: top-band chains start at y 64-91 with 2-9 (the sheet cut them)


def _at_edge(c) -> bool:
    return c["x"] < EDGE_PX or c["y"] < EDGE_PX or c["x"] > B.CONTENT_X1 - EDGE_PX or c["y"] > 2435 - EDGE_PX


def write_report(res, path):
    s = res["summary"]
    L = [f"chains_v1 - stage 1 cell detector report ({res['source']})", ""]
    for k, v in s.items():
        L.append(f"{k}: {v}")
    L += ["", "violations (non +1 steps):"]
    for c in res["chains"]:
        if c["violations"]:
            L.append(f"  {c['id']} {c['first']}-{c['last']} @({c['bbox'][0]},{c['bbox'][1]}): {c['violations']}")
    L += ["", "overlapping cells (two cells on one spot, < 0.4 box length):"]
    for o in res["overlaps"]:
        L.append(f"  {o}")
    L += ["", "step anomalies (step length outside 0.45-1.7 x chain median):"]
    for c in res["chains"]:
        if c["step_anomalies"]:
            L.append(f"  {c['id']} {c['first']}-{c['last']} @({c['bbox'][0]},{c['bbox'][1]}): {c['step_anomalies']}")
    L += ["", "chains not starting at 1, away from the sheet edge (real start > 1, a continuation"
              " printed apart, or a lost first cell - each needs a look):"]
    for c in res["chains"]:
        if c["first"] != 1 and not _at_edge(c["cells"][0]):
            L.append(f"  {c['id']} {c['first']}-{c['last']} first cell @({c['cells'][0]['x']:.0f},{c['cells'][0]['y']:.0f})")
    L += ["", "orphans (boxes in no chain): x, y, read, conf"]
    for o in res["orphans"]:
        L.append(f"  ({o['x']:.0f},{o['y']:.0f}) read={o['read']} conf={o['conf']}")
    L += ["", "chains with inferred cells:"]
    for c in res["chains"]:
        if c["inferred"]:
            L.append(f"  {c['id']} {c['first']}-{c['last']} @({c['bbox'][0]},{c['bbox'][1]}): inferred {c['inferred']}")
    # recall against hand counts (recall_check.py holds the ground truth)
    import recall_check as RC
    for title, gt in (("hand-picked hard cases, IN-SAMPLE", RC.GT), ("random held-out", RC.GT_HELDOUT)):
        L += ["", f"recall vs hand count - {title}:"]
        RC.report(res, gt, out=L.append)
    open(path, "w").write("\n".join(L) + "\n")


def draw(img, boxes, chains, orph, d):
    os.makedirs(d, exist_ok=True)
    dbg = img.copy()
    dbg = (dbg * 0.55 + 255 * 0.45).astype(np.uint8)
    rng = np.random.default_rng(11)
    colors = {"reassigned": (0, 140, 255), "rescued": (255, 0, 255), "inferred": (0, 0, 255)}
    for c in chains:
        col = tuple(int(v) for v in rng.integers(0, 200, 3))
        pts = [(int(x["x"]), int(x["y"])) for x in c["cells"]]
        for a, b in zip(pts[:-1], pts[1:]):
            cv2.line(dbg, a, b, col, 2)
        for x in c["cells"]:
            if x["src"] in colors:
                cv2.circle(dbg, (int(x["x"]), int(x["y"])), 7, colors[x["src"]], 2)
        cv2.putText(dbg, str(c["first"]), (pts[0][0] - 6, pts[0][1] - 9), 0, 0.4, (0, 120, 0), 1)
        cv2.putText(dbg, str(c["last"]), (pts[-1][0] - 6, pts[-1][1] - 9), 0, 0.4, (160, 0, 0), 1)
    for o in orph:
        cv2.drawMarker(dbg, (int(o["x"]), int(o["y"])), (0, 0, 220), cv2.MARKER_TILTED_CROSS, 12, 2)
    cv2.imwrite(f"{d}/overview_v1.png", dbg)
    small = cv2.resize(dbg, (dbg.shape[1] // 3, dbg.shape[0] // 3), interpolation=cv2.INTER_AREA)
    cv2.imwrite(f"{d}/overview_v1_small.png", small)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    t = sp.add_parser("templates")
    t.add_argument("--labels")
    r = sp.add_parser("run")
    r.add_argument("--out-json")
    r.add_argument("--debug-dir")
    a = ap.parse_args()
    {"templates": cmd_templates, "run": cmd_run}[a.cmd](a)


if __name__ == "__main__":
    main()
