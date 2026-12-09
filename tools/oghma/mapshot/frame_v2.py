#!/usr/bin/env python3
"""LAB, not live (owner, 05.12.2026): 16:10 frames held at the 1 km scale by letting the frame slide
off-centre, so the point plus >= 2 village names fit (>= 1 if two cannot), and the analyst's red plus
instead of the З8 cross-hairs, plate half as far, no leader.

    tools/upstream/mapshot/.venv/bin/python tools/upstream/mapshot/frame_v2.py [--page OUT.html]   (lab pages; free() is LIVE since 05.12.2026)

Writes a comparison page (live / centred 16:10 new mark / slid 16:10) for a sample of report points and
prints the whole-set statistics. mapshot.py is NOT changed by this file.
"""
import argparse
import base64
import collections
import glob
import io
import math
import random
import re
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from rasterio import Affine

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mapshot as M  # noqa: E402

W, H = M.W_PX, 600                 # 16:10, owner's pick 05.12.2026
EDGE_X, EDGE_Y = 90, 70            # the point never closer than this to the frame edge
STEP = 20                          # candidate grid of point positions, px
TRY_RENDER = 10                    # real label placement checked on this many best candidates


# Owner's pick 05.12.2026 (MARK3_05.12 cards 4/10/16 + red 15% darker): variant 3 of MARKS_05.12 -
# capsule arms 4 px reaching 30 px, centre dot r 2.25, 1.5 px clear space dot->arms, outline 2 px
# 75% darker than (90,0,0), red 15% darker than (235,20,20).
# Then the whole mark 25% smaller (owner, same day): every size below x0.75, proportions kept.
MARK_SCALE = 0.75
MARK_ARM, MARK_TH, MARK_OW, MARK_DOT, MARK_SPACE = (v * MARK_SCALE for v in (30, 4, 2, 2.25, 1.5))
MARK_EDGE, MARK_FILL = (22, 0, 0), (200, 17, 17)


def plus(w, h, x, y, S=3):
    """The target mark: red plus whose capsule arms do not meet, red centre dot, dark outline."""
    lay = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(lay)
    X, Y = x * S, y * S
    th, ow, r = MARK_TH * S, MARK_OW * S, MARK_DOT * S
    g = (MARK_DOT + MARK_OW + MARK_SPACE) * S + th / 2 + ow     # inner segment end, caps reach back to the gap
    a = MARK_ARM * S
    segs = (((X - g, Y), (X - a, Y)), ((X + g, Y), (X + a, Y)), ((X, Y - g), (X, Y - a)), ((X, Y + g), (X, Y + a)))
    for col, t, rr in ((MARK_EDGE + (255,), th + 2 * ow, r + ow), (MARK_FILL + (255,), th, r)):
        for p, q in segs:
            d.line([p, q], fill=col, width=int(t))
            for cx, cy in (p, q):
                d.ellipse([cx - t / 2, cy - t / 2, cx + t / 2, cy + t / 2], fill=col)
        d.ellipse([X - rr, Y - rr, X + rr, Y + rr], fill=col)
    return lay.resize((w, h), Image.LANCZOS)


def plate_box(d, px, py, tag, font, w):
    """Coordinate plate up-right of the plus at half the old distance (30 px), no leader; mirrored
    left near the right edge, dropped below near the top edge."""
    tw = d.textlength(tag, font=font)
    bw, bh = tw + 24, 30
    bx = px + 30 if px + 30 + bw <= w - 6 else px - 30 - bw
    by = py - 30 - bh / 2
    if by < 6:
        by = py + 30 - bh / 2
    return bx, by, bx + bw, by + bh


def compose2(rgb, crs, tf, bar_m, w, h, tag, px, py):
    img = Image.fromarray(np.transpose(M.stretch(rgb), (1, 2, 0)), "RGB").convert("RGBA")
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    f_s = ImageFont.truetype(M.FONT, 17)
    f_b = ImageFont.truetype(M.FONT_B, 13)
    f_l = ImageFont.truetype(M.FONT, 14)
    f_m = ImageFont.truetype(M.FONT_MONO, 16)
    box = plate_box(d, px, py, tag, f_m, w)
    leg = M.legend_box(bar_m, h, f_l)
    taken = [(px - 26, py - 26, px + 26, py + 26), (box[0] - 4, box[1] - 4, box[2] + 4, box[3] + 4),
             (leg[0][0] - 4, leg[0][1] - 4, leg[0][2] + 4, leg[0][3] + 4)]

    def free(b):
        return all(b[2] < o[0] or b[0] > o[2] or b[3] < o[1] or b[1] > o[3] for o in taken) \
            and b[0] >= 2 and b[2] <= w - 2 and b[1] >= 2 and b[3] <= h - 2

    named, dots = 0, []
    for name, c, r in M.villages(crs, tf, w, h):
        nw, nh = d.textlength(name, font=f_s), f_s.size + 4
        for bx, by in ((c + 7, r - nh / 2), (c - 7 - nw, r - nh / 2), (c - nw / 2, r - 7 - nh), (c - nw / 2, r + 7),
                       (c + 5, r + 5), (c - 5 - nw, r + 5), (c + 5, r - 5 - nh), (c - 5 - nw, r - 5 - nh)):
            bb = (bx - 2, by - 2, bx + nw + 2, by + nh + 2)
            if free(bb):
                M.text_halo(d, (bx, by + nh / 2), name, f_s, (255, 255, 255, 255), sw=3, anchor="lm")
                taken.append(bb)
                named += 1
                break
        if not any(o[0] <= c <= o[2] and o[1] <= r <= o[3] for o in taken[:3]):
            dots.append((c, r))
    for c, r in dots:
        d.ellipse([c - 3, r - 3, c + 3, r + 3], fill=(255, 255, 255, 255), outline=(0, 0, 0, 255))
    d.rounded_rectangle(box, radius=4, fill=(20, 24, 28, 218), outline=(255, 255, 255, 255), width=1)
    d.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), tag, font=f_m, fill=(255, 255, 255, 255), anchor="mm")
    M.draw_legend(ov, leg, f_l, f_b)
    out = Image.alpha_composite(Image.alpha_composite(img, ov), plus(w, h, px, py))
    return out.convert("RGB"), named


def centred(mgrs, w=W, h=H):
    lat, lon = M.geo.mgrs_to_ll(mgrs)
    for bar in M.LEVELS:
        km = w * (bar / M.BAR_PX) / 1000
        rgb, crs, tf, _ = M.cut(lat, lon, km, w, h)
        img, named = compose2(rgb, crs, tf, bar, w, h, mgrs, w / 2, h / 2)
        if named >= M.MIN_NAMED:
            break
    return img, bar, named, 0.0


def slid(mgrs, w=W, h=H):
    """Smallest scale first; inside a level, the frame slides so the point lands anywhere in the inner
    area and the most central placement with >= 2 printed names wins, else >= 1, else next level."""
    lat, lon = M.geo.mgrs_to_ll(mgrs)
    for bar in M.LEVELS:
        mx, my = w // 2 - EDGE_X, h // 2 - EDGE_Y          # max slide of the frame, px
        BW, BH = w + 2 * mx, h + 2 * my
        res_km = BW * (bar / M.BAR_PX) / 1000
        big, crs, tf_big, _ = M.cut(lat, lon, res_km, BW, BH)
        vil = M.villages(crs, tf_big, BW, BH)
        cands = []
        for pc in range(EDGE_X, w - EDGE_X + 1, STEP):
            for pr in range(EDGE_Y, h - EDGE_Y + 1, STEP):
                c0, r0 = BW // 2 - pc, BH // 2 - pr
                seen = []
                for _, c, r in vil:
                    fc, fr = c - c0, r - r0
                    if 30 <= fc <= w - 30 and 25 <= fr <= h - 25 and not (fc < 300 and fr > h - 70) \
                            and math.hypot(fc - pc, fr - pr) > 40:
                        seen.append((math.hypot(fc - pc, fr - pr), fc, fr))
                n = min(len(seen), M.MIN_NAMED)
                # composition: the GROUP (point + its nearest visible names) is centred, not the point
                grp = [(pc, pr)] + [(fc, fr) for _, fc, fr in sorted(seen)[:n]]
                gx = (min(g[0] for g in grp) + max(g[0] for g in grp)) / 2
                gy = (min(g[1] for g in grp) + max(g[1] for g in grp)) / 2
                cands.append((-n, math.hypot(gx - w / 2, gy - h / 2) + 0.25 * math.hypot(pc - w / 2, pr - h / 2),
                              pc, pr, c0, r0))
        cands.sort()
        one = None                                         # first placement that printed one name
        two = [c for c in cands if -c[0] >= M.MIN_NAMED][:TRY_RENDER]
        single = [c for c in cands if -c[0] == 1][:TRY_RENDER]
        for k, (neg_n, _, pc, pr, c0, r0) in enumerate(two + single):
            if k >= len(two) and one is not None:
                break
            dist = math.hypot(pc - w / 2, pr - h / 2)          # how far the point sits off-centre
            rgb = np.ascontiguousarray(big[:, r0:r0 + h, c0:c0 + w])
            img, named = compose2(rgb, crs, tf_big * Affine.translation(c0, r0), bar, w, h, mgrs, pc, pr)
            if named >= M.MIN_NAMED:
                return img, bar, named, dist
            if named >= 1 and one is None:
                one = (img, bar, named, dist)
        if one is not None:
            return one
    return centred(mgrs)


FREE_LEVELS = [1000, 2000, 4000]        # owner 05.12.2026: 500 m tried, too soft - never below 1 km
FREE_HMIN, FREE_HMAX = 540, 960         # any shape from 16:9 to a square, width stays 960
M_POINT, M_VIL, M_BOTTOM = 70, 36, 60   # clearance of the plus / of a village label from the edges;
                                        # the bottom one also keeps both clear of the legend pill


def free(mgrs, w=W):
    """Owner's rule of 05.12.2026: the point plus ONE village, both clear of the edges, at the largest
    scale where they fit; the frame shape follows the pair (16:9 .. square), the point need not be
    central. Village candidates are tried nearest first; a name must really print (label placement)."""
    ll = M.geo.mgrs_to_ll(mgrs)
    if not ll:
        raise SystemExit(f"не розібрав координати: {mgrs!r}")
    lat, lon = ll
    f_s = ImageFont.truetype(M.FONT, 17)
    meas = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    for bar in FREE_LEVELS:
        BW = BH = 2 * FREE_HMAX
        km = BW * (bar / M.BAR_PX) / 1000
        big, crs, tf_big, dates = M.cut(lat, lon, km, BW, BH)
        P = (BW / 2, BH / 2)
        # the same refusal as mapshot.render: a point with no imagery under it is reported, never drawn
        # as a black frame (LIVE since 05.12.2026)
        # Only «no scene at all», exactly as mapshot.render: a stricter pixel test here could refuse a
        # point that insert_shots.covered() (raw tif) calls covered - the audit then flags a missing
        # picture and the whole sync falls back to NO pictures (review 05.12.2026, finding 8).
        if not dates:
            raise SystemExit(f"точка поза завантаженими знімками: {mgrs} = {lat:.5f}, {lon:.5f}")
        vil = sorted(M.villages(crs, tf_big, BW, BH), key=lambda v: math.hypot(v[1] - P[0], v[2] - P[1]))
        for name, vc, vr in vil[:5]:
            lw = meas.textlength(name, font=f_s)
            x0 = min(P[0] - M_POINT, vc - 10 - M_VIL)
            x1 = max(P[0] + M_POINT + 200, vc + lw + 12 + M_VIL)    # +200: the coordinate plate
            y0 = min(P[1] - M_POINT, vr - 14 - M_VIL)
            y1 = max(P[1] + M_POINT, vr + 14 + M_VIL) + M_BOTTOM
            if x1 - x0 > w or y1 - y0 > FREE_HMAX:
                continue
            h = int(min(FREE_HMAX, max(FREE_HMIN, math.ceil((y1 - y0) / 20) * 20)))
            c0 = int(round((x0 + x1) / 2 - w / 2))
            r0 = int(round((y0 + y1 - M_BOTTOM) / 2 - (h - M_BOTTOM) / 2))
            c0, r0 = max(0, min(BW - w, c0)), max(0, min(BH - h, r0))
            rgb = np.ascontiguousarray(big[:, r0:r0 + h, c0:c0 + w])
            pc, pr = P[0] - c0, P[1] - r0
            img, named = compose2(rgb, crs, tf_big * Affine.translation(c0, r0), bar, w, h, mgrs, pc, pr)
            if named >= 1:
                return img, bar, named, math.hypot(pc - w / 2, pr - h / 2)
    return centred(mgrs)


def live(mgrs):
    lat, lon = M.geo.mgrs_to_ll(mgrs)
    for bar in M.LEVELS:
        for h in M.HEIGHTS:
            km = M.W_PX * (bar / M.BAR_PX) / 1000
            rgb, crs, tf, _ = M.cut(lat, lon, km, M.W_PX, h)
            img, named = M.compose(rgb, crs, tf, bar, M.W_PX, h, mgrs)
            if named >= M.MIN_NAMED:
                return img, bar, named, 0.0
    return img, bar, named, 0.0


def b64(img):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=78, optimize=True)
    return base64.b64encode(buf.getvalue()).decode()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--page", default=str(M.ROOT / "knowledge/upstream/reports_out/FRAME_SLIDE_05.12.html"))
    ap.add_argument("--sample", type=int, default=12)
    a = ap.parse_args()
    mg = re.compile(r"\b(3[67][TU])\s?([A-Z]{2})\s?(\d{5})\s?(\d{5})\b")
    pts = []
    for f in sorted(glob.glob(str(M.ROOT / "knowledge/upstream/reports_out/ZVIT_*.txt"))):
        for m in mg.finditer(open(f).read()):
            p = f"{m[1]} {m[2]} {m[3]} {m[4]}"
            if p not in pts:
                pts.append(p)

    stat, res = collections.Counter(), {}
    for p in pts:
        img, bar, named, dist = slid(p)
        res[p] = (img, bar, named, dist)
        stat[(bar, min(named, 2))] += 1
        print(f"{p}  шкала {bar // 1000} км  сіл {named}  зсув {dist:.0f}px", flush=True)
    print("whole set (scale km, names):", sorted(((b // 1000, n), c) for (b, n), c in stat.items()))

    # the hard ones first: the points that lose the 1 km scale today, then random others
    hard = ["37U BP 96501 20669", "37T BN 79969 85922", "37T BN 88121 65664", "37T BN 87095 81234",
            "36T YT 24946 56979", "37T BN 90652 78645"]
    random.seed(20261205)
    sample = [p for p in hard if p in pts] + random.sample([p for p in pts if p not in hard], a.sample - len(hard))
    rows = []
    for p in sample:
        cells = []
        for name, (img, bar, named, dist) in (("зараз (живий)", live(p)), ("16:10, по центру, новий знак", centred(p)),
                                              ("16:10, зсув кадру", res[p])):
            extra = f" · зсув {dist:.0f} px" if dist else ""
            cells.append(f'<figure><figcaption><b>{name}</b> · {img.width}×{img.height} · шкала {bar // 1000} км'
                         f' · сіл {named}{extra}</figcaption><img src="data:image/jpeg;base64,{b64(img)}"></figure>')
        rows.append(f'<section><h2>{p}</h2><div class="row">{"".join(cells)}</div></section>')
    s1 = sum(c for (b, n), c in stat.items() if b == 1000)
    s1n2 = stat[(1000, 2)]
    summary = (f"<p>Точок у звітах: {len(pts)}. Зі зсувом кадру шкала 1 км у {s1} "
               f"(з них два і більше сіл - {s1n2}, одне - {s1 - s1n2}); решта: "
               + ", ".join(f"{b // 1000} км/{n} сіл - {c}" for (b, n), c in sorted(stat.items()) if b != 1000)
               + ".</p><p>Перші шість - точки, де по центру 16:10 доводилось дрібнішати; решта - випадкові.</p>")
    html = f"""<!doctype html><html lang="uk"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Зсув кадру</title><style>
body{{font-family:sans-serif;margin:12px;background:#f4f4f2;color:#222}}
.row{{display:flex;gap:10px;align-items:flex-start;flex-wrap:wrap}}
figure{{margin:0;flex:1 1 300px;max-width:560px}} img{{width:100%;display:block;border:1px solid #999}}
figcaption{{font-size:14px;margin:4px 0}} section{{margin:18px 0;padding-bottom:12px;border-bottom:1px solid #ccc}}
h2{{font-size:16px;font-family:monospace}}</style>
<h1>16:10: по центру проти зсуву кадру</h1>{summary}{"".join(rows)}</html>"""
    Path(a.page).write_text(html)
    print("written", a.page)


def main_free(page):
    """Page for the one-village free frame: every report point, worst-scale first."""
    mg = re.compile(r"\b(3[67][TU])\s?([A-Z]{2})\s?(\d{5})\s?(\d{5})\b")
    pts = []
    for f in sorted(glob.glob(str(M.ROOT / "knowledge/upstream/reports_out/ZVIT_*.txt"))):
        for m in mg.finditer(open(f).read()):
            p = f"{m[1]} {m[2]} {m[3]} {m[4]}"
            if p not in pts:
                pts.append(p)
    res, stat, shape = {}, collections.Counter(), collections.Counter()
    for p in pts:
        img, bar, named, dist = free(p)
        res[p] = (img, bar, named, dist)
        stat[bar] += 1
        shape[img.height] += 1
        print(f"{p}  шкала {bar} м  {img.width}x{img.height}  сіл {named}  зсув {dist:.0f}px", flush=True)
    print("scales:", sorted(stat.items()), "heights:", sorted(shape.items()))
    cards = []
    for p in sorted(pts, key=lambda p: (-res[p][1], p)):
        img, bar, named, dist = res[p]
        lab = f"{bar} м" if bar < 1000 else f"{bar // 1000} км"
        cards.append(f'<figure><figcaption><b>{p}</b> · шкала {lab} · {img.width}×{img.height} · сіл {named}'
                     f' · зсув {dist:.0f} px</figcaption><img src="data:image/jpeg;base64,{b64(img)}"></figure>')
    summ = ", ".join(f"{(str(b) + ' м') if b < 1000 else str(b // 1000) + ' км'} - {c}" for b, c in sorted(stat.items()))
    html = f"""<!doctype html><html lang="uk"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Вільний кадр</title><style>
body{{font-family:sans-serif;margin:12px;background:#f4f4f2;color:#222}}
.row{{display:flex;gap:12px;flex-wrap:wrap}} figure{{margin:0;flex:1 1 340px;max-width:620px}}
img{{width:100%;display:block;border:1px solid #999}} figcaption{{font-size:14px;margin:4px 0}}</style>
<h1>Вільний кадр: ціль + одне село</h1><p>Усі {len(pts)} точок зі звітів. Шкали: {summ}. Спершу ті, де шкала найдрібніша.</p>
<div class="row">{"".join(cards)}</div></html>"""
    Path(page).write_text(html)
    print("written", page)


if __name__ == "__main__":
    if "--free" in sys.argv:
        main_free(str(M.ROOT / "knowledge/upstream/reports_out/FRAME_FREE_05.12.html"))
    else:
        main()
