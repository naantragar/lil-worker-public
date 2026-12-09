#!/usr/bin/env python3
"""LAB (owner, 05.12.2026): variant 3 of MARKS_05.12 refined - his spec plus one-axis sweeps to the
extremes, everything on the same frame as mark_lab.py.

His spec, relative to variant 3: centre dot radius -25%, the space between dot and arms halved,
outline darkened halfway to black, the red darkened halfway.

    tools/upstream/mapshot/.venv/bin/python tools/upstream/mapshot/mark3_lab.py [mgrs]
"""
import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mapshot as M  # noqa: E402
import frame_v2 as L  # noqa: E402
from mark_lab import b64, make_mark  # noqa: E402

ARM, TH, OW = 30, 4, 2                      # variant 3 as drawn on MARKS_05.12
V3_DOT, V3_SPACE = 3.0, 3.0                 # v3: dot r 3, outline 2, arms start at 8 -> 3 px space
V3_EDGE, V3_FILL = (90, 0, 0), (235, 20, 20)


def darker(c, t):
    """t = 0 unchanged, 0.5 halfway to black, 1 black."""
    return tuple(int(round(v * (1 - t))) for v in c)


BASE = dict(dot=V3_DOT * 0.75, space=V3_SPACE * 0.5, edge_t=0.5, fill_t=0.5)


def spec(label, dot, space, edge_t, fill_t):
    centre = "dot" if dot > 0 else "none"
    gap = (dot + OW if dot > 0 else 0) + space
    return (label, ARM, gap, TH, "round", centre, dot, darker(V3_EDGE, edge_t), OW, darker(V3_FILL, fill_t))


def caption(dot, space, edge_t, fill_t):
    return (f"точка r {dot:g} px · проміжок {space:g} px · контур темніше на {edge_t * 100:.0f}% · "
            f"червоний темніше на {fill_t * 100:.0f}%")


SWEEPS = [
    ("Ваш варіант і вихідний третій", [
        ("ВАШ: усе як ви сказали", BASE),
        ("Вихідний №3 (для порівняння)", dict(dot=V3_DOT, space=V3_SPACE, edge_t=0, fill_t=0)),
    ]),
    ("Розмір точки в центрі (решта - як у вашому)", [
        (f"точка {k}", dict(BASE, dot=v)) for k, v in
        (("як була (r 3)", 3.0), ("-25% (ваш)", 2.25), ("-50%", 1.5), ("-75%", 0.75), ("без точки", 0.0))]),
    ("Проміжок між точкою і паличками", [
        (f"проміжок {k}", dict(BASE, space=v)) for k, v in
        (("ширший (4.5)", 4.5), ("як був (3)", 3.0), ("вдвічі менший (ваш, 1.5)", 1.5), ("ще менший (0.75)", 0.75),
         ("впритул (0)", 0.0))]),
    ("Темність контуру", [
        (f"контур {k}", dict(BASE, edge_t=v)) for k, v in
        (("як був", 0.0), ("на 25% темніше", 0.25), ("на 50% (ваш)", 0.5), ("на 75%", 0.75), ("чорний", 1.0))]),
    ("Темність червоного", [
        (f"червоний {k}", dict(BASE, fill_t=v)) for k, v in
        (("як був", 0.0), ("на 25% темніше", 0.25), ("на 50% (ваш)", 0.5), ("на 65%", 0.65), ("на 80%", 0.8))]),
]


def main():
    mgrs = sys.argv[1] if len(sys.argv) > 1 else "37T BN 79969 85922"
    memo, real_cut = {}, M.cut

    def cut(*a):
        if a not in memo:
            memo[a] = real_cut(*a)
        return memo[a]
    M.cut = cut
    n, sections = 0, []
    for title, items in SWEEPS:
        cards = []
        for label, p in items:
            n += 1
            mk = make_mark(spec(label, **p))
            L.plus = mk
            img, *_ = L.free(mgrs)
            x, y = mk.pos
            crop = img.crop((int(x) - 45, int(y) - 45, int(x) + 45, int(y) + 45)).resize((270, 270), Image.LANCZOS)
            near = img.crop((max(0, int(x) - 240), max(0, int(y) - 150), min(img.width, int(x) + 240),
                             min(img.height, int(y) + 150)))
            cards.append(f'<div class="card"><h3>{n}. {label}</h3><div class="cap">{caption(**p)}</div>'
                         f'<img class="zoom" src="data:image/jpeg;base64,{b64(crop, 92)}">'
                         f'<img class="near" src="data:image/jpeg;base64,{b64(near, 85)}"></div>')
        sections.append(f'<h2>{title}</h2><div class="grid">{"".join(cards)}</div>')
    out = M.ROOT / "knowledge/upstream/reports_out/MARK3_05.12.html"
    out.write_text(f"""<!doctype html><html lang="uk"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Позначка №3: градації</title><style>
body{{font-family:sans-serif;margin:12px;background:#f4f4f2;color:#222}}
.grid{{display:flex;flex-wrap:wrap;gap:12px}} .card{{background:#fff;border:1px solid #ccc;padding:8px;width:300px}}
h3{{font-size:15px;margin:2px 0}} .cap{{font-size:12px;color:#555;margin-bottom:6px}}
.zoom{{width:270px;display:block;border:1px solid #999}} .near{{width:284px;display:block;margin-top:6px;border:1px solid #999}}</style>
<h1>Позначка №3: ваш варіант і градації</h1>
<p>Зверху в кожній картці - позначка, збільшена втричі; знизу - як вона виглядає на кадрі в натуральну величину.
У кожному розділі змінюється одна річ, решта - як у вашому варіанті. Кадр {mgrs}, шкала 1 км.</p>
{"".join(sections)}</html>""")
    print("written", out, n)


if __name__ == "__main__":
    main()
