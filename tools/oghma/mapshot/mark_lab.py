#!/usr/bin/env python3
"""LAB (owner, 05.12.2026): a choice of red target marks - a plus whose arms do not meet, with a red
centre dot - each drawn on the SAME report frame, plus a 3x crop of the mark.

    tools/upstream/mapshot/.venv/bin/python tools/upstream/mapshot/mark_lab.py [mgrs]

Writes knowledge/upstream/reports_out/MARKS_05.12.html. Nothing live changes.
"""
import base64
import io
import sys
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mapshot as M  # noqa: E402
import frame_v2 as L  # noqa: E402

RED, DARK, CRIM, SCAR, BLK, WHT = (235, 20, 20), (90, 0, 0), (200, 0, 30), (255, 40, 40), (0, 0, 0), (255, 255, 255)

# name, arm length, gap, thickness, cap, centre, dot r, outline colour, outline width, fill
SPECS = [
    ("1 - як на фото: капсули, темний контур, кільце в центрі", 24, 7, 6, "round", "ring", 3, DARK, 2, RED),
    ("2 - капсули, чорний контур, суцільна точка", 24, 7, 6, "round", "dot", 3, BLK, 2, RED),
    ("3 - капсули тонші, довші", 30, 8, 4, "round", "dot", 3, DARK, 2, RED),
    ("4 - капсули товсті, короткі", 18, 7, 8, "round", "ring", 4, DARK, 2, RED),
    ("5 - капсули, білий контур", 24, 7, 6, "round", "dot", 3, WHT, 2, RED),
    ("6 - капсули без контуру", 24, 7, 6, "round", "dot", 3, None, 0, SCAR),
    ("7 - капсули, точка з кільцем", 24, 8, 5, "round", "dotring", 3, DARK, 2, RED),
    ("8 - прямі кінці, чорний контур", 24, 7, 5, "square", "dot", 3, BLK, 2, RED),
    ("9 - прямі кінці, тонкі, великий проміжок", 28, 11, 3, "square", "dot", 4, BLK, 2, RED),
    ("10 - прямі кінці, без контуру, малиновий", 24, 7, 5, "square", "dot", 3, None, 0, CRIM),
    ("11 - клини до центру (звужуються)", 26, 7, 8, "taper", "dot", 3, DARK, 2, RED),
    ("12 - клини, білий контур", 26, 7, 8, "taper", "dot", 3, WHT, 2, RED),
    ("13 - клини тонкі, довгі", 32, 8, 6, "taper", "dot", 3, BLK, 2, RED),
    ("14 - стрілки-трикутники до центру", 24, 8, 12, "arrow", "dot", 3, DARK, 2, RED),
    ("15 - стрілки, без контуру", 24, 8, 12, "arrow", "dot", 3, None, 0, SCAR),
    ("16 - капсули + кільце навколо всього", 24, 7, 5, "round", "dot", 3, DARK, 2, RED),
    ("17 - капсули, квадратна точка", 24, 7, 6, "round", "square", 3, DARK, 2, RED),
    ("18 - капсули, без точки (тільки проміжок)", 24, 7, 6, "round", "none", 0, DARK, 2, RED),
    ("19 - капсули, велика точка", 22, 9, 6, "round", "dot", 5, DARK, 2, RED),
    ("20 - подвійні лінії (рамка)", 26, 8, 7, "hollow", "ring", 3, None, 0, RED),
    ("21 - капсули з відблиском (об'ємні)", 24, 7, 7, "glossy", "dot", 3, DARK, 2, RED),
    ("22 - капсули, тінь замість контуру", 24, 7, 6, "shadow", "dot", 3, None, 0, RED),
    ("23 - діагональний (х), капсули", 24, 7, 6, "round", "dot", 3, DARK, 2, RED),
    ("24 - капсули великі (для дрібної цілі)", 32, 10, 8, "round", "ring", 4, DARK, 2, RED),
]


def arms(x, y, arm, gap, diag=False):
    if diag:
        k = 0.7071
        return [((x - gap * k * sx, y - gap * k * sy), (x - arm * k * sx, y - arm * k * sy))
                for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1))]
    return [((x - gap, y), (x - arm, y)), ((x + gap, y), (x + arm, y)),
            ((x, y - gap), (x, y - arm)), ((x, y + gap), (x, y + arm))]


def capsule(d, a, b, th, fill):
    d.line([a, b], fill=fill, width=int(th))
    r = th / 2
    for (cx, cy) in (a, b):
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill)


def wedge(d, a, b, th, fill, grow=0):
    """Thin at the centre end a, wide at the outer end b."""
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    n = (dx * dx + dy * dy) ** 0.5 or 1
    px, py = -dy / n, dx / n
    wa, wb = th * 0.18 + grow, th / 2 + grow
    d.polygon([(ax + px * wa, ay + py * wa), (bx + px * wb, by + py * wb),
               (bx - px * wb, by - py * wb), (ax - px * wa, ay - py * wa)], fill=fill)


def arrow(d, a, b, th, fill, grow=0):
    """Triangle pointing at the centre: tip at a, base at b."""
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    n = (dx * dx + dy * dy) ** 0.5 or 1
    px, py, ux, uy = -dy / n, dx / n, dx / n, dy / n
    w = th / 2 + grow
    d.polygon([(ax - ux * grow, ay - uy * grow), (bx + px * w + ux * grow, by + py * w + uy * grow),
               (bx - px * w + ux * grow, by - py * w + uy * grow)], fill=fill)


def make_mark(spec):
    name, arm, gap, th, cap, centre, dr, oc, ow, fill = spec
    diag = name.startswith("23")

    def mark(w, h, x, y, S=3, **_):
        lay = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
        d = ImageDraw.Draw(lay)
        X, Y = x * S, y * S
        A, G, T, R, O = arm * S, gap * S, th * S, dr * S, ow * S
        # round/square ends and the outline reach past the segment end - pull the inner end back by
        # that much, otherwise the outline closes the gap and the arms read as meeting (first try)
        pad = (T / 2 + O) if cap in ("round", "glossy", "shadow", "hollow", "square") else 0
        segs = arms(X, Y, A, G + pad, diag)
        if cap == "shadow":
            sh = Image.new("RGBA", lay.size, (0, 0, 0, 0))
            sd = ImageDraw.Draw(sh)
            for a, b in arms(X + 2 * S, Y + 2 * S, A, G, diag):
                capsule(sd, a, b, T + 2 * S, (0, 0, 0, 150))
            sd.ellipse([X + 2 * S - R - S, Y + 2 * S - R - S, X + 2 * S + R + S, Y + 2 * S + R + S], fill=(0, 0, 0, 150))
            from PIL import ImageFilter
            lay = Image.alpha_composite(lay, sh.filter(ImageFilter.GaussianBlur(2 * S)))
            d = ImageDraw.Draw(lay)
        for layer in (("out", oc), ("in", fill)):
            col = layer[1]
            if col is None:
                continue
            grow = O if layer[0] == "out" else 0
            col = col + (255,) if len(col) == 3 else col
            for a, b in segs:
                if cap in ("round", "glossy", "shadow"):
                    capsule(d, a, b, T + 2 * grow, col)
                elif cap == "square":
                    d.line([a, b], fill=col, width=int(T + 2 * grow))
                    if grow:
                        (ax, ay), (bx, by) = a, b
                        ux = (bx - ax) and (1 if bx > ax else -1)
                        uy = (by - ay) and (1 if by > ay else -1)
                        d.line([(ax - ux * grow, ay - uy * grow), (bx + ux * grow, by + uy * grow)], fill=col,
                               width=int(T + 2 * grow))
                elif cap == "taper":
                    wedge(d, a, b, T, col, grow)
                elif cap == "arrow":
                    arrow(d, a, b, T, col, grow)
                elif cap == "hollow" and layer[0] == "in":
                    capsule(d, a, b, T + 2 * S, (0, 0, 0, 170))
                    capsule(d, a, b, T, col)
                    capsule(d, a, b, T - 3 * S, (255, 255, 255, 230))
            if cap == "glossy" and layer[0] == "in":
                for a, b in segs:
                    (ax, ay), (bx, by) = a, b
                    off = T * 0.18
                    capsule(d, (ax - off, ay - off), (bx - off, by - off), T * 0.3, (255, 170, 170, 200))
            # centre
            if centre == "none" or (layer[0] == "out" and centre == "ring"):
                pass
            if centre in ("dot", "dotring", "ring", "square"):
                rr = R + grow
                if centre == "square":
                    d.rectangle([X - rr, Y - rr, X + rr, Y + rr], fill=col)
                elif centre == "ring" and layer[0] == "in":
                    d.ellipse([X - R - S, Y - R - S, X + R + S, Y + R + S], outline=col, width=int(1.6 * S))
                elif centre == "ring":
                    pass
                else:
                    d.ellipse([X - rr, Y - rr, X + rr, Y + rr], fill=col)
                if centre == "dotring" and layer[0] == "in":
                    d.ellipse([X - R - 3 * S, Y - R - 3 * S, X + R + 3 * S, Y + R + 3 * S], outline=col, width=int(1.5 * S))
        if name.startswith("16"):
            d.ellipse([X - A - 4 * S, Y - A - 4 * S, X + A + 4 * S, Y + A + 4 * S], outline=(90, 0, 0, 255), width=int(4 * S))
            d.ellipse([X - A - 4 * S, Y - A - 4 * S, X + A + 4 * S, Y + A + 4 * S], outline=fill + (255,), width=int(2 * S))
        mark.pos = (x, y)
        return lay.resize((w, h), Image.LANCZOS)
    return mark


def b64(img, q=82):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=q, optimize=True)
    return base64.b64encode(buf.getvalue()).decode()


def main():
    mgrs = sys.argv[1] if len(sys.argv) > 1 else "37T BN 79969 85922"
    memo, real_cut = {}, M.cut

    def cut(*a):
        if a not in memo:
            memo[a] = real_cut(*a)
        return memo[a]
    M.cut = cut
    cards = []
    for spec in SPECS:
        mk = make_mark(spec)
        L.plus = mk
        img, bar, named, _ = L.free(mgrs)
        x, y = mk.pos
        crop = img.crop((int(x) - 50, int(y) - 50, int(x) + 50, int(y) + 50)).resize((300, 300), Image.LANCZOS)
        cards.append(f'<div class="card"><h3>{spec[0]}</h3><div class="pair">'
                     f'<img class="full" src="data:image/jpeg;base64,{b64(img)}">'
                     f'<img class="zoom" src="data:image/jpeg;base64,{b64(crop, 90)}"></div></div>')
        print("done", spec[0], flush=True)
    out = M.ROOT / "knowledge/upstream/reports_out/MARKS_05.12.html"
    out.write_text(f"""<!doctype html><html lang="uk"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Вибір позначки цілі</title><style>
body{{font-family:sans-serif;margin:12px;background:#f4f4f2;color:#222}}
.card{{background:#fff;border:1px solid #ccc;padding:8px;margin:12px 0}} h3{{font-size:16px;margin:2px 0 6px}}
.pair{{display:flex;gap:8px;flex-wrap:wrap;align-items:flex-start}} .full{{flex:3 1 420px;max-width:760px;width:100%}}
.zoom{{flex:0 0 200px;width:200px;border:1px solid #999}}</style>
<h1>Позначка цілі: {len(SPECS)} варіантів на одному кадрі</h1>
<p>Кадр {mgrs}, шкала 1 км. Праворуч - позначка, збільшена втричі. Варіант 1 - найближчий до фото.</p>
{"".join(cards)}</html>""")
    print("written", out)


if __name__ == "__main__":
    main()
