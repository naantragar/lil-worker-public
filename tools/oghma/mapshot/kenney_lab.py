#!/usr/bin/env python3
"""LAB (owner, 05.12.2026): free CC0 crosshairs (Kenney «Crosshair Pack», kenney.nl, CC0 - see
knowledge/upstream/mapshot-ref/kenney-crosshair-cc0/License.txt) recoloured red with a dark outline and
drawn on the same report frame as mark_lab.py, so they can be compared with our own variants.

    tools/upstream/mapshot/.venv/bin/python tools/upstream/mapshot/kenney_lab.py [mgrs]
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mapshot as M  # noqa: E402
import frame_v2 as L  # noqa: E402
from mark_lab import b64  # noqa: E402

SRC = M.ROOT / "knowledge/upstream/mapshot-ref/kenney-crosshair-cc0"
BOX = 50              # the shape's own extent on the frame, px
RED, EDGE = (235, 20, 20), (70, 0, 0)


def kenney_mark(png):
    a = Image.open(png).convert("RGBA").split()[3]
    bb = a.getbbox()
    a = a.crop(bb)
    k = BOX / max(a.size)
    S = 3
    a = a.resize((max(1, round(a.width * k * S)), max(1, round(a.height * k * S))), Image.LANCZOS)
    pad = 4 * S
    big = Image.new("L", (a.width + 2 * pad, a.height + 2 * pad), 0)
    big.paste(a, (pad, pad))
    edge = big.filter(ImageFilter.MaxFilter(2 * S + 1))            # ~2 px dark outline
    lay = Image.new("RGBA", big.size, EDGE + (0,))
    lay.putalpha(edge.point(lambda v: min(255, int(v * 0.85))))
    fill = Image.new("RGBA", big.size, RED + (255,))
    fill.putalpha(big)
    sprite = Image.alpha_composite(lay, fill).resize((big.width // S, big.height // S), Image.LANCZOS)
    # centre of the canvas = the aim point (Kenney draws every shape centred on its 128 px canvas)
    full = Image.open(png).size
    cx = (full[0] / 2 - bb[0]) * k + pad / S
    cy = (full[1] / 2 - bb[1]) * k + pad / S

    def mark(w, h, x, y, **_):
        lay2 = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        lay2.paste(sprite, (int(round(x - cx)), int(round(y - cy))), sprite)
        mark.pos = (x, y)
        return lay2
    return mark


def main():
    mgrs = sys.argv[1] if len(sys.argv) > 1 else "37T BN 79969 85922"
    memo, real_cut = {}, M.cut

    def cut(*a):
        if a not in memo:
            memo[a] = real_cut(*a)
        return memo[a]
    M.cut = cut
    cards = []
    for png in sorted(SRC.glob("crosshair-*.png")):
        mk = kenney_mark(png)
        L.plus = mk
        img, *_ = L.free(mgrs)
        x, y = mk.pos
        crop = img.crop((int(x) - 50, int(y) - 50, int(x) + 50, int(y) + 50)).resize((300, 300), Image.LANCZOS)
        n = png.stem.split("-")[1]
        cards.append(f'<div class="card"><h3>K{n}</h3><div class="pair">'
                     f'<img class="full" src="data:image/jpeg;base64,{b64(img)}">'
                     f'<img class="zoom" src="data:image/jpeg;base64,{b64(crop, 90)}"></div></div>')
    out = M.ROOT / "knowledge/upstream/reports_out/MARKS_KENNEY_05.12.html"
    out.write_text(f"""<!doctype html><html lang="uk"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Готові прицілі (CC0)</title><style>
body{{font-family:sans-serif;margin:12px;background:#f4f4f2;color:#222}}
.card{{background:#fff;border:1px solid #ccc;padding:8px;margin:12px 0}} h3{{font-size:16px;margin:2px 0 6px}}
.pair{{display:flex;gap:8px;flex-wrap:wrap;align-items:flex-start}} .full{{flex:3 1 420px;max-width:760px;width:100%}}
.zoom{{flex:0 0 200px;width:200px;border:1px solid #999}}</style>
<h1>Готові приціли з вільного набору: {len(cards)} шт.</h1>
<p>Набір Kenney «Crosshair Pack», ліцензія CC0 (суспільне надбання - можна брати без обмежень і без згадки автора).
Перефарбовано в червоний з темним контуром, розмір ~{BOX} px. Кадр той самий: {mgrs}, шкала 1 км.</p>
{"".join(cards)}</html>""")
    print("written", out, len(cards))


if __name__ == "__main__":
    main()
