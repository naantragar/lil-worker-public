"""Stage 1 - cell box detection and glyph extraction (pixel space only).

A palette cell is a small black-outlined box (~22 x 15 px, any rotation) with an
upright number (1-3 digits, Arial-like bold) inside. Boxes are found as HOLES of
an ink mask (inner contours of RETR_CCOMP). One ink threshold misses boxes
(green overlay lightens the outline, hill shade darkens the interior), so the
detector unions several ink masks and de-duplicates by centre distance.

Everything here is deterministic: same image -> same output.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

SRC = "/var/lib/upstream-sat/belts/src/p38-0707.jpg"
CONTENT_X1 = 4870  # real content ends here, the rest is black padding

# ink masks tried, in order of preference (first hit wins on de-dup)
#   ("gray", t): luminance < t   (study prototype used 175)
#   ("max",  t): max(R,G,B) < t (ignores the saturated green belt overlay)
#   third element: size of a morphological closing applied to the mask (0 = none);
#   closing bridges 1-px breaks in faint outlines (under labels / green strips)
INK_MASKS = [("gray", 175, 0), ("max", 190, 0), ("max", 205, 0), ("gray", 160, 0),
             ("gray", 200, 2), ("gray", 215, 2), ("gray", 225, 3)]

# accepted hole geometry (measured: long side p1-p99 20-24 px, short 14-16 px)
BOX_LONG = (17.0, 28.0)
BOX_SHORT = (10.5, 19.0)
BOX_FILL = 0.66  # contour area / minAreaRect area (rotated boxes: staircase
                 # pixel contours measure 0.71-0.75 at 20-50 deg, axis-aligned ~0.9)
BOX_SOLID = 0.90  # contour area / convex hull area (rejects notched holes)
DEDUP_PX = 5.0


def load(path: str = SRC) -> np.ndarray:
    img = cv2.imread(path)
    if img is None:
        raise SystemExit(f"cannot read {path}")
    return img


def ink_mask(img: np.ndarray, kind: str, t: int, close: int = 0) -> np.ndarray:
    if kind == "gray":
        m = (cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) < t).astype(np.uint8)
    else:
        m = (img.max(2) < t).astype(np.uint8)
    if close:
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((close, close), np.uint8))
    return m


def detect_boxes(img: np.ndarray) -> list[dict]:
    """Return de-duplicated boxes: cx, cy, w (long), h (short), ang (deg of long
    axis, image frame, y down), contour (inner hole polygon), mask source."""
    found: list[dict] = []
    grid: dict[tuple[int, int], list[tuple[float, float]]] = {}
    for kind, t, close in INK_MASKS:
        ink = ink_mask(img, kind, t, close)
        ink[:, CONTENT_X1:] = 0
        cnts, hier = cv2.findContours(ink, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        if hier is None:
            continue
        for i, cn in enumerate(cnts):
            if hier[0][i][3] < 0:
                continue
            (cx, cy), (w, h), ang = cv2.minAreaRect(cn)
            L, S = max(w, h), min(w, h)
            a = cv2.contourArea(cn)
            if not (BOX_LONG[0] <= L <= BOX_LONG[1] and BOX_SHORT[0] <= S <= BOX_SHORT[1]):
                continue
            if a / (w * h + 1e-9) < BOX_FILL:
                continue
            if a / (cv2.contourArea(cv2.convexHull(cn)) + 1e-9) < BOX_SOLID:
                continue
            # long-axis angle in [0,180)
            la = ang if w >= h else ang + 90.0
            la = la % 180.0
            if any((cx - x) ** 2 + (cy - y) ** 2 < DEDUP_PX ** 2 for x, y in _near(grid, cx, cy)):
                continue
            grid.setdefault((int(cx // 10), int(cy // 10)), []).append((cx, cy))
            found.append(dict(cx=float(cx), cy=float(cy), w=float(L), h=float(S), ang=float(la),
                              contour=cn.reshape(-1, 2).tolist(), src=f"{kind}{t}" + (f"c{close}" if close else "")))
    return found


def _near(grid, cx, cy):
    gx, gy = int(cx // 10), int(cy // 10)
    return [c for dx in (-1, 0, 1) for dy in (-1, 0, 1) for c in grid.get((gx + dx, gy + dy), ())]


# ---------------------------------------------------------------- glyphs
# MEASURED (5344 boxes, ink < 150): digit ink is 6-7 px tall, 4-7 px wide
# ("1" = 3-4 px); 2-digit numbers span 11-14 px. Merged digit pairs are rare
# (components >= 9 px wide: 13 of ~10k).
GLYPH_WIN = (10, 9)  # native window (rows, cols) centred on a glyph
GLYPH_UP = 2         # upsampling of the window before matching
GLYPH_THR = 150      # ink threshold inside a box interior
SPLIT_W = 9          # a component this wide is two touching digits


def box_interior(img_gray: np.ndarray, box: dict, pad: int = 1):
    """Axis-aligned crop of the box interior; everything outside the hole
    (minus `pad` px next to the outline) is set to white. Returns (patch, x0, y0)."""
    cn = np.array(box["contour"], np.int32)
    x, y, w, h = cv2.boundingRect(cn)
    x0, y0 = max(0, x - 1), max(0, y - 1)
    x1, y1 = x + w + 1, y + h + 1
    patch = img_gray[y0:y1, x0:x1].copy()
    m = np.zeros_like(patch, np.uint8)
    cv2.fillPoly(m, [cn - [x0, y0]], 1)
    if pad:
        m = cv2.erode(m, np.ones((2 * pad + 1, 2 * pad + 1), np.uint8))
    patch[m == 0] = 255
    return patch, x0, y0


def split_glyphs(patch: np.ndarray, thr: int = GLYPH_THR) -> list[tuple[int, int, int, int]]:
    """Digit bounding boxes (x, y, w, h) inside an interior patch, left to right."""
    ink = (patch < thr).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    comps = sorted(tuple(int(v) for v in st[i, :4]) for i in range(1, n)
                   if st[i, 4] >= 3 and st[i, 3] >= 4)
    merged: list[list[int]] = []
    for x, y, w, h in comps:  # glue fragments of one broken glyph (x-overlap)
        if merged:
            X, Y, W, H = merged[-1]
            ov = min(X + W, x + w) - max(X, x)
            if ov >= min(W, w) * 0.6:
                nx, ny = min(X, x), min(Y, y)
                merged[-1] = [nx, ny, max(X + W, x + w) - nx, max(Y + H, y + h) - ny]
                continue
        merged.append([x, y, w, h])
    if not merged:
        return []
    hmax = max(m[3] for m in merged)
    out: list[tuple[int, int, int, int]] = []
    for x, y, w, h in merged:
        if h < 0.7 * hmax:
            continue  # speck, not a digit
        if w < SPLIT_W:
            out.append((x, y, w, h))
            continue
        k = 3 if w >= 15 else 2
        col = ink[y:y + h, x:x + w].sum(0).astype(float)
        cuts = []
        for j in range(1, k):
            c = int(round(j * w / k))
            lo, hi = max(1, c - 2), min(w - 1, c + 3)
            cuts.append(lo + int(np.argmin(col[lo:hi])))
        edges = [0] + cuts + [w]
        out += [(x + a, y, b - a, h) for a, b in zip(edges[:-1], edges[1:]) if b - a >= 2]
    return out


def norm_glyph(img_gray: np.ndarray, gx: float, gy: float) -> np.ndarray:
    """Fixed native window centred on glyph centre (gx, gy) in IMAGE coords ->
    upsampled darkness map in [0,1] (zero-mean/unit-norm done by the matcher)."""
    r, c = GLYPH_WIN
    big = norm_glyph_big(img_gray, gx, gy)
    h0, w0 = (big.shape[0] - r * GLYPH_UP) // 2, (big.shape[1] - c * GLYPH_UP) // 2
    return big[h0:h0 + r * GLYPH_UP, w0:w0 + c * GLYPH_UP]


def norm_glyph_big(img_gray: np.ndarray, gx: float, gy: float) -> np.ndarray:
    """Same as norm_glyph but a window twice as large (for rotation, then crop)."""
    r, c = GLYPH_WIN[0] * 2, GLYPH_WIN[1] * 2
    M = np.float32([[GLYPH_UP, 0, -(gx - (c - 1) / 2.0) * GLYPH_UP],
                    [0, GLYPH_UP, -(gy - (r - 1) / 2.0) * GLYPH_UP]])
    w = cv2.warpAffine(img_gray, M, (c * GLYPH_UP, r * GLYPH_UP), flags=cv2.INTER_LINEAR,
                       borderValue=255)
    return (255.0 - w.astype(np.float32)) / 255.0


def box_angle_unit(box: dict) -> np.ndarray:
    a = math.radians(box["ang"])
    return np.array([math.cos(a), math.sin(a)])
