#!/usr/bin/env python3
"""LAB (owner, 05.12.2026): belt pictures under the v2 frame rules - NOT live.

  * a route / place line: every named palette belt is highlighted in the target mark's style - red
    (200,17,17), 3 px, dark outline (22,0,0) 1.5 px, round ends like the plus arms (no more yellow);
    belt names stay printed;
  * a line that pins a POINT (a certain cell «ор КОМОД (квадрат 8)», a crossing): NO belt line, only the
    plus on that point and no plate;
  * frame as for coordinates: belts/point + ONE village that really prints, clear of the edges, scale
    bar >= 1 km, width 960, height 540..960.

    tools/upstream/mapshot/.venv/bin/python tools/upstream/belts/alpha/belts_v2.py [DD.MM ...]   (comparison page; picture() is LIVE since 05.12.2026)
Writes knowledge/upstream/reports_out/BELTS_V2_05.12.html: live picture vs v2 for every qualifying line.
"""
import base64
import io
import math
import re
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from rasterio import Affine

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "mapshot"))
import belts_alpha as B  # noqa: E402
import mapshot as M  # noqa: E402
import frame_v2 as L  # noqa: E402
from insert_shots import MGRS_RE, covered  # noqa: E402
geo = M.geo

# The palette belongs to 38/60 omsbr (owner 05.12.2026, fixed as a decision; evidence: file name
# «38_07_07», 60 omsbr uses the names most, its operator marks put ПИРАМИДА 28/58 m from our line).
# A line is pictured only if one of its SOURCE intercepts is from a 38 or 60 omsbr net - the event's
# `_net` / the block header is a composed union of several units and cannot decide it.
UNIT_RE = re.compile(r"\b(38|60)\s*омсбр", re.I)


def unit_ok(nets, header=""):
    """The 38/60 omsbr gate: EVERY source intercept from a 38/60 net; no traceable source -> the
    block header decides."""
    return all(UNIT_RE.search(n) for n in nets) if nets else bool(UNIT_RE.search(header or ""))


def report_day(name):
    """«ZVIT_04.12.docx», «РЕР_04.12.2026.building.docx» -> «04.12»; anything else -> None."""
    m = re.search(r"(?:ZVIT|РЕР)_(\d\d\.\d\d)", str(name))
    return m.group(1) if m else None


def source_nets(day):
    """report line text -> set of the nets of its source intercepts (events + sources files)."""
    import json
    d = M.ROOT / "knowledge/upstream/reports_out"
    try:
        ev = json.loads((d / f"ZVIT_{day}_events.json").read_text())
        src = json.loads((d / f"ZVIT_{day}_sources.json").read_text())
    except (OSError, ValueError):
        return {}
    evs = ev if isinstance(ev, list) else ev.get("events", [])
    out = {}
    for e in evs:
        nets = {(src.get(r) or {}).get("net") or "" for r in e.get("_src_ref", []) or []} - {""}
        out[f"{e.get('time', '')} {e.get('text', '')}".strip()] = nets
    return out

TILT = "--flat" not in sys.argv   # names along the belt (owner's idea 05.12.2026); --flat = horizontal
W = 960
HMIN, HMAX = 540, 960
LEVELS = [1000, 2000, 4000]
MARGIN, BOTTOM = 40, 60           # belts/point clear of the edges; legend pill strip at the bottom
# Owner 05.12.2026 (second look): back to the old yellow, shape kept (round ends, dark outline), 1 px
# thicker than the plus arms; names yellow too.
LINE_TH, LINE_OW = L.MARK_TH + 1, L.MARK_OW
EDGE, FILL = (0, 0, 0, 210), (255, 214, 10, 255)
NAME_FILL, NAME_EDGE = (255, 230, 60), (0, 0, 0)
STRAIGHT_PX = 5          # a name is tilted only where the belt deviates <= this from a straight line
SNAP_DEG = 4             # near-horizontal stays horizontal (crisper)


def label_sprite(name, font, angle):
    """Name rendered once, rotated so it runs along the belt (angle in screen degrees, y down)."""
    tw = int(ImageDraw.Draw(Image.new("RGB", (1, 1))).textlength(name, font=font))
    im = Image.new("RGBA", (tw + 12, 34), (0, 0, 0, 0))
    ImageDraw.Draw(im).text((6, 17), name, font=font, fill=NAME_FILL, stroke_width=3, stroke_fill=NAME_EDGE,
                            anchor="lm")
    return im.rotate(-angle, expand=True, resample=Image.BICUBIC) if angle else im


def tilted_spots(px, tw):
    """Candidate (x, y, angle, normal) along a belt where the stretch under the name is straight.
    Arc positions from the middle outwards; a curvy stretch (ОМАР) yields nothing -> horizontal."""
    P = np.array(px, float)
    if len(P) < 2:
        return []
    seg = np.hypot(*np.diff(P, axis=0).T)
    s = np.concatenate([[0], np.cumsum(seg)])
    total = s[-1]
    half = tw / 2 + 8
    out = []
    for f in (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8):
        a = f * total
        if a - half < 0 or a + half > total:
            continue
        ts = np.linspace(a - half, a + half, 24)
        Q = np.stack([np.interp(ts, s, P[:, 0]), np.interp(ts, s, P[:, 1])], 1)
        c = Q.mean(0)
        u, sv, vt = np.linalg.svd(Q - c)
        d = vt[0]
        dev = np.abs((Q - c) @ np.array([-d[1], d[0]])).max()
        if dev > STRAIGHT_PX:
            continue
        ang = math.degrees(math.atan2(d[1], d[0]))
        if ang > 90:
            ang -= 180
        elif ang <= -90:
            ang += 180
        if abs(ang) < SNAP_DEG:
            ang = 0.0
        r = math.radians(ang)
        out.append((c[0], c[1], ang, (-math.sin(r), math.cos(r))))
    return out


def red_lines(w, h, polylines, S=3):
    lay = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(lay)
    for col, t in ((EDGE, (LINE_TH + 2 * LINE_OW) * S), (FILL, LINE_TH * S)):
        for px in polylines:
            P = [(x * S, y * S) for x, y in px]
            d.line(P, fill=col, width=int(round(t)), joint="curve")
            for x, y in (P[0], P[-1]):
                d.ellipse([x - t / 2, y - t / 2, x + t / 2, y + t / 2], fill=col)
    return lay.resize((w, h), Image.LANCZOS)


def compose(rgb, crs, tf, bar, w, h, belts, points):
    """belts: [(name, [(c, r)...])] in frame px; points: [(c, r)]."""
    img = Image.fromarray(np.transpose(M.stretch(rgb), (1, 2, 0)), "RGB").convert("RGBA")
    if belts:
        img = Image.alpha_composite(img, red_lines(w, h, [px for _, px in belts]))
    for c, r, _ in points:
        img = Image.alpha_composite(img, L.plus(w, h, c, r))
    dd = ImageDraw.Draw(img)
    f_s = ImageFont.truetype(M.FONT, 17)
    f_b = ImageFont.truetype(M.FONT_B, 13)
    f_l = ImageFont.truetype(M.FONT, 14)
    f_n = ImageFont.truetype(B.FONT_B, 19)
    leg = M.legend_box(bar, h, f_l)
    taken = [(leg[0][0] - 4, leg[0][1] - 4, leg[0][2] + 4, leg[0][3] + 4)]
    taken += [(c - 26, r - 26, c + 26, r + 26) for c, r, _ in points]

    def free(b):
        return b[0] > 2 and b[2] < w - 2 and b[1] > 2 and b[3] < h - 2 and \
            all(b[2] < o[0] or b[0] > o[2] or b[3] < o[1] or b[1] > o[3] for o in taken)

    # plates first (owner 05.12.2026): the same dark plate as on coordinate pictures, saying what the
    # plus is - «ЧИБИС, кв 6», «перехрестя ЛИСТВА / КОМОД», or the MGRS. Four corners at 30 px are
    # tried; a corner is refused if it leaves the frame, hits something placed, or covers a drawn
    # belt. No free corner -> no plate (the plus alone, as before) - never a plate over the line.
    dense = []
    for _, px in belts:
        for (x0, y0), (x1, y1) in zip(px[:-1], px[1:]):
            k = max(1, int(math.hypot(x1 - x0, y1 - y0) // 4))
            dense += [(x0 + (x1 - x0) * i / k, y0 + (y1 - y0) * i / k) for i in range(k + 1)]
    f_m = ImageFont.truetype(M.FONT_MONO, 16)
    unplaced = []                                   # labels whose plate found no free corner
    for c, r, label in points:
        if not label:
            continue
        unplaced.append(label)
        bw, bh = dd.textlength(label, font=f_m) + 24, 30
        for sx, sy in ((1, -1), (-1, -1), (1, 1), (-1, 1)):
            bx = c + 30 if sx > 0 else c - 30 - bw
            by = r - 30 - bh / 2 if sy < 0 else r + 30 - bh / 2
            box = (bx, by, bx + bw, by + bh)
            pad = LINE_TH / 2 + LINE_OW + 2
            if free(box) and not any(box[0] - pad <= x <= box[2] + pad and box[1] - pad <= y <= box[3] + pad
                                     for x, y in dense):
                dd.rounded_rectangle(box, radius=4, fill=(20, 24, 28, 218), outline=(255, 255, 255, 255), width=1)
                dd.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), label, font=f_m,
                        fill=(255, 255, 255, 255), anchor="mm")
                taken.append((box[0] - 4, box[1] - 4, box[2] + 4, box[3] + 4))
                unplaced.remove(label)
                break
    for name, px in belts:
        tw = dd.textlength(name, font=f_n)
        placed = False
        if TILT:
            # along the belt where it is straight, beside it (either side); the collision box is the
            # rotated sprite's whole bounding box - conservative, never tighter than the text
            for x, y, ang, (nx, ny) in tilted_spots(px, tw):
                sp = label_sprite(name, f_n, ang)
                for side in (-1, 1):
                    off = LINE_TH / 2 + LINE_OW + 13
                    cx, cy = x + nx * off * side, y + ny * off * side
                    bx, by = int(round(cx - sp.width / 2)), int(round(cy - sp.height / 2))
                    box = (bx + 3, by + 3, bx + sp.width - 3, by + sp.height - 3)
                    if free(box):
                        img.alpha_composite(sp, (max(0, bx), max(0, by)))
                        taken.append(box)
                        placed = True
                        break
                if placed:
                    break
        if placed:
            continue
        # fallback: horizontal, as before - from the middle outwards along the belt (a short belt next
        # to a crossing plus had its only spot taken and lost its name, 05.12.2026)
        n = len(px)
        for k in sorted(range(n), key=lambda i: abs(i - n // 2)):
            mx, my = px[k]
            for bx, by in ((mx + 10, my - 28), (mx - tw - 10, my - 28), (mx + 10, my + 8), (mx - tw - 10, my + 8)):
                box = (bx - 3, by - 2, bx + tw + 3, by + 24)
                if free(box):
                    dd.text((bx, by), name, font=f_n, fill=NAME_FILL, stroke_width=3, stroke_fill=NAME_EDGE)
                    taken.append(box)
                    placed = True
                    break
            if placed:
                break
    named = 0
    for name, c, r in M.villages(crs, tf, w, h):
        nw, nh = dd.textlength(name, font=f_s), f_s.size + 4
        for bx, by in ((c + 7, r - nh / 2), (c - 7 - nw, r - nh / 2), (c - nw / 2, r - 7 - nh), (c - nw / 2, r + 7)):
            box = (bx - 2, by - 2, bx + nw + 2, by + nh + 2)
            if free(box):
                M.text_halo(dd, (bx, by + nh / 2), name, f_s, (255, 255, 255, 255), sw=3, anchor="lm")
                taken.append(box)
                named += 1
                break
        dd.ellipse([c - 3, r - 3, c + 3, r + 3], fill=(255, 255, 255, 255), outline=(0, 0, 0, 255))
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    M.draw_legend(ov, leg, f_l, f_b)
    return Image.alpha_composite(img, ov).convert("RGB"), named, unplaced


def plate_label(p):
    """What the plate under a plus says, built from what was RECOGNISED (never cut from the line,
    whose spelling of a cell varies: «(кв 6)», «квадрат 6», «, кв 6»)."""
    if p.get("label"):
        return p["label"]                                  # a coordinate: the MGRS itself
    why = p.get("why", "")
    m = re.match(r"т(\d+)\s+(.+)$", why)                   # B.points(): «т6 ЧИБИС»
    if m:
        return f"{m.group(2)}, кв {m.group(1)}"
    m = re.match(r"перехрестя\s+(.+?)/(.+)$", why)         # «перехрестя ЛИСТВА/КОМОД»
    if m:
        return f"перехрестя {m.group(1)} / {m.group(2)}"
    return ""


COMBINE_M = 1500     # a coordinate further than this from every drawn belt is not combined


def near_m(lonlat, belts):
    """Metres from a point to the nearest vertex of the given belts' lines."""
    from pyproj import Transformer
    tu = Transformer.from_crs("EPSG:4326", "EPSG:32637", always_xy=True)
    x, y = tu.transform(*lonlat)
    best = float("inf")
    for b in belts:
        L = np.array(tu.transform(*np.array(b["lonlat"]).T)).T
        best = min(best, float(np.min(np.hypot(L[:, 0] - x, L[:, 1] - y))))
    return best


def decide(text, mgrs=None, data=None):
    """What the v2 picture of one report line would show - WITHOUT drawing (the report sync and its
    audit must agree on it from the text alone). None = no belt picture for this line. mgrs: the one
    coordinate of the line as the report sync read it (None -> searched here, the lab's way)."""
    ms, _ = B.mentions(text, data)
    # far belts dropped BEFORE the line is judged, as the 03.12 path does (review 05.12.2026: judged
    # first, a dropped cell could still make a bare mention «qualify»)
    ms, _far = B.coherent(ms, text)
    kind = B.qualifies(text, ms)
    if not kind:
        return None
    hits = []
    for m in ms:
        for b in m["belts"]:
            if b not in hits:
                hits.append(b)
    if not hits:
        return None
    pts = B.points(ms, text)
    # a coordinate in the same line: ONE picture - the belts plus the plus on that coordinate
    # (owner 05.12.2026), instead of a coordinate picture and a belt picture side by side
    if mgrs is None:
        mg = MGRS_RE.search(text)
        if mg:
            g = mg.groups()
            mgrs = f"{g[0]}{g[1]} {g[2]} {g[3]} {g[4]}"
    coord = None
    if mgrs:
        ll = geo.mgrs_to_ll(mgrs)
        # review 05.12.2026: combine ONLY a coordinate that has imagery under it and lies near a drawn
        # belt; otherwise the line keeps its ordinary coordinate picture (and gets no belt picture)
        if not ll or covered(mgrs) or near_m((ll[1], ll[0]), hits) > COMBINE_M:
            return None
        coord = {"lonlat": (ll[1], ll[0]), "why": "координата", "label": mgrs}
    if kind == "точка" and not pts:     # a cell the palette does not have (СИНИЦА 9 of 1-8): belt only
        kind = "маршрут" if B.MOVE.search(text) else "місце"
    # a CELL pins it: plus only, no belt line; a CROSSING keeps both belts + names (owner 05.12.2026:
    # a bare plus at «перехрестя ... біля ор КОМОД» does not say what crosses there)
    crossing = any(p["why"].startswith("перехрест") for p in pts)
    if crossing:
        # owner 05.12.2026 (final): the drawn belts already show the crossing - their shape and length
        # say more than a plus would, so a crossing gets NO plus and no plate, just the belts + names
        pts = [p for p in pts if not p["why"].startswith("перехрест")]
        if kind == "точка" and not pts:
            kind = "перехрестя"
    use_belts = hits if (crossing or not pts) else []
    if coord:
        use_belts = hits
        pts = pts + [coord]
        kind = "координата + посадка"
    return {"kind": kind, "hits": hits, "use_belts": use_belts, "pts": pts,
            "sig": (kind, tuple(sorted(b["name"] for b in hits)), tuple(sorted(plate_label(p) for p in pts)))}


def picture(text, mgrs=None, plan=None):
    """v2 picture for one report line, or None. Returns (img, kind, bar, named, names)."""
    plan = plan or decide(text, mgrs)
    if not plan:
        return None
    kind, hits, use_belts, pts = plan["kind"], plan["hits"], plan["use_belts"], plan["pts"]
    geo_pts =[p["lonlat"] for p in pts] + [q for b in use_belts for q in b["lonlat"]]
    from pyproj import Transformer
    tu = Transformer.from_crs("EPSG:4326", "EPSG:32637", always_xy=True)
    a = np.array(geo_pts)
    e, n = tu.transform(a[:, 0], a[:, 1])
    lonc, latc = Transformer.from_crs("EPSG:32637", "EPSG:4326", always_xy=True).transform(
        (max(e) + min(e)) / 2, (max(n) + min(n)) / 2)
    f_s = ImageFont.truetype(M.FONT, 17)
    meas = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    for bar in LEVELS:
        BW = BH = 2 * HMAX
        km = BW * (bar / M.BAR_PX) / 1000
        big, crs, tfb, _ = M.cut(latc, lonc, km, BW, BH)
        t = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
        inv = ~tfb

        def px(ll):
            xs, ys = t.transform([q[0] for q in ll], [q[1] for q in ll])
            return [tuple(inv * (x, y)) for x, y in zip(xs, ys)]
        bpx = [(b["name"], px(b["lonlat"])) for b in use_belts]
        ppx = px([p["lonlat"] for p in pts]) if pts else []
        allp = [q for _, l in bpx for q in l] + ppx
        x0, x1 = min(q[0] for q in allp) - MARGIN, max(q[0] for q in allp) + MARGIN
        y0, y1 = min(q[1] for q in allp) - MARGIN, max(q[1] for q in allp) + MARGIN
        if pts:                                          # the plus needs its own clearance
            x0, x1, y0, y1 = x0 - 30, x1 + 30, y0 - 30, y1 + 30
        if x1 - x0 > W or y1 - y0 + BOTTOM > HMAX:
            continue
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        vil = sorted(M.villages(crs, tfb, BW, BH), key=lambda v: math.hypot(v[1] - cx, v[2] - cy))
        for name, vc, vr in vil[:5]:
            lw = meas.textlength(name, font=f_s)
            X0, X1 = min(x0, vc - 10 - 36), max(x1, vc + lw + 12 + 36)
            Y0, Y1 = min(y0, vr - 14 - 36), max(y1, vr + 14 + 36) + BOTTOM
            if X1 - X0 > W or Y1 - Y0 > HMAX:
                continue
            h = int(min(HMAX, max(HMIN, math.ceil((Y1 - Y0) / 20) * 20)))
            c0 = int(round((X0 + X1) / 2 - W / 2))
            r0 = int(round((Y0 + Y1 - BOTTOM) / 2 - (h - BOTTOM) / 2))
            c0, r0 = max(0, min(BW - W, c0)), max(0, min(BH - h, r0))
            rgb = np.ascontiguousarray(big[:, r0:r0 + h, c0:c0 + W])
            sh = lambda l: [(x - c0, y - r0) for x, y in l]  # noqa: E731
            labelled = [(x, y, plate_label(p)) for (x, y), p in zip(sh(ppx), pts)]
            img, named, unplaced = compose(rgb, crs, tfb * Affine.translation(c0, r0), bar, W, h,
                                           [(nm, sh(l)) for nm, l in bpx], labelled)
            # a combined picture without its MGRS plate is refused -> next frame, or the coordinate
            # picture (which always has the plate) takes the line (review 05.12.2026)
            if any(p.get("why") == "координата" and plate_label(p) in unplaced for p in pts):
                continue
            if named >= 1:
                return img, (kind if any(p.get("why") == "координата" for p in pts) else "точка" if pts else kind), bar, named, [b["name"] for b in hits]
    return None


def b64(img, q=80):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=q, optimize=True)
    return base64.b64encode(buf.getvalue()).decode()


def main():
    days = [a for a in sys.argv[1:] if not a.startswith("--")] or ["21.11", "22.11", "23.11", "24.11", "25.11", "26.11", "27.11", "28.11", "29.11",
                            "30.11", "01.12", "02.12", "03.12", "04.12"]
    out_dir = M.ROOT / "knowledge/upstream/reports_out"
    cards, seen, skipped_dup, other_unit = [], set(), [], []
    for day in days:
        f = out_dir / f"ZVIT_{day}.txt"
        if not f.exists():
            continue
        shown, net = set(), ""
        snets = source_nets(day)
        for line in f.read_text().splitlines():
            line = line.strip()
            if re.match(r"(?i)укх\b", line):
                net = line                                     # block header = the net of the lines below
            if not re.match(r"\d\d\.\d\d\.2026", line) or line in seen:
                continue
            seen.add(line)
            try:
                v2 = picture(line)
            except SystemExit:
                v2 = None
            if not v2:
                continue
            img, kind, bar, named, names = v2
            nets = snets.get(line)
            # EVERY source must be 38/60 omsbr: a line mixing another unit's net (25.11 БРЕВНО: 143 мсп
            # + a captured 60 omsbr radio) is ambiguous and dropped (owner 05.12.2026)
            ok = all(UNIT_RE.search(n) for n in nets) if nets else bool(UNIT_RE.search(net))
            if not ok:
                other_unit.append((day, line, sorted(nets) if nets else [net + " (заголовок блоку)"]))
                continue
            # owner 05.12.2026: the same picture once per day per net - a repeat in the same block
            # (21.11: РЕШЕТО alone three times in two hours) adds nothing; another net may repeat it
            cells = tuple(sorted(m["cell"] for m in B.mentions(line)[0] if m["cell"] is not None))
            sig = (net, kind, tuple(sorted(names)), cells)
            if sig in shown:
                skipped_dup.append((day, line))
                continue
            shown.add(sig)
            try:
                tmp = Path("/tmp/belt_live.jpg")
                B.shot(line, tmp)
                live = Image.open(tmp).convert("RGB")
                live_html = f'<figure><figcaption>зараз</figcaption><img src="data:image/jpeg;base64,{b64(live)}"></figure>'
            except (SystemExit, Exception):            # noqa: BLE001 - the comparison side only
                live_html = '<figure><figcaption>зараз: картинки нема</figcaption></figure>'
            cards.append(f'<section><div class="t"><b>{day}</b> · {kind} · {", ".join(names)} · шкала {bar // 1000} км'
                         f' · {img.width}×{img.height}</div><div class="l">{line}</div><div class="row">{live_html}'
                         f'<figure><figcaption>нове</figcaption><img src="data:image/jpeg;base64,{b64(img)}"></figure>'
                         f'</div></section>')
            print(day, kind, names, bar, img.size, flush=True)
    for day, line in skipped_dup:
        print("DUP", day, line[:120])
    dup_html = "".join(f"<li><b>{d}</b> {ln}</li>" for d, ln in skipped_dup)
    cards.append(f"<section><div class='t'><b>Не показано як повтор у тій самій мережі того ж дня: "
                 f"{len(skipped_dup)}</b></div><ul class='l'>{dup_html}</ul></section>")
    for day, line, nets in other_unit:
        print("OTHER", day, line[:100], nets)
    oth = "".join(f"<li><b>{d}</b> {ln}<br><i>{'; '.join(n)}</i></li>" for d, ln, n in other_unit)
    cards.append(f"<section><div class='t'><b>Не показано - перехоплення не з мереж 38/60 омсбр: "
                 f"{len(other_unit)}</b></div><ul class='l'>{oth}</ul></section>")
    out = out_dir / "BELTS_V2_05.12.html"
    out.write_text(f"""<!doctype html><html lang="uk"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Посадки: нові правила</title><style>
body{{font-family:sans-serif;margin:12px;background:#f4f4f2;color:#222}} section{{background:#fff;border:1px solid #ccc;padding:8px;margin:14px 0}}
.t{{font-size:14px}} .l{{font-size:13px;color:#444;margin:4px 0 8px}} .row{{display:flex;gap:10px;flex-wrap:wrap}}
figure{{margin:0;flex:1 1 340px;max-width:620px}} img{{width:100%;display:block;border:1px solid #999}} figcaption{{font-size:13px}}</style>
<h1>Картинки посадок: зараз і за новими правилами ({len(cards)} рядків, 21.11-04.12)</h1>
<p>Маршрут чи місце - посадки червоні, як плюс; назви лишаються. Точка (клітинка чи перехрестя) - лише плюс, без лінії й без таблички.
Кадр: одне село, шкала від 1 км, ширина 960, висота 540-960.</p>{"".join(cards)}</html>""")
    print("written", out, len(cards))


if __name__ == "__main__":
    main()
