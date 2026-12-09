#!/usr/bin/env python3
"""ALPHA (owner, 03.12.2026): a report line names an orientir that is on the palette -> a satellite
snapshot with the WHOLE belt line highlighted, plus a red mark on a named cell whose digit is certain
or on a «перехрест…» crossing. LIVE in reports since 03.12.2026 through tools/upstream/mapshot/insert_shots.py
(switch: mapshot/config.json "belts"). The owner's numbering answers enter via owner_review.json (below).

    tools/upstream/belts/.venv/bin/python tools/upstream/belts/alpha/belts_alpha.py build
    tools/upstream/belts/.venv/bin/python tools/upstream/belts/alpha/belts_alpha.py find "<report line>"
    tools/upstream/belts/.venv/bin/python tools/upstream/belts/alpha/belts_alpha.py shot "<report line>" --out x.jpg

Geometry (alpha): the belt is the palette's OWN green stripe next to the chain of cell boxes (boxes are
drawn 70-160 m beside the belt - never the boxes themselves). For every cell the green run nearest to
the box along the chain's normal is found, on the side most cells agree on; the ordered points,
lightly smoothed, go through the stage-0 transform v1 to lon/lat. Palette green = OSM woods (~2 m),
so the line sits on the real belt. Cells without green nearby are simply skipped (coverage recorded).

Names (owner's rules 03.12.2026): only fully readable labels (truncated edge fragments dropped);
printed oddities match their printed AND normal spelling (ОБЬЕКТИВ/ОБЪЕКТИВ, ...); names printed on
2-3 different belts (АИСТ, ЛЮСТРА, ...) are NOT drawn - no guessing; blocks are not drawn in alpha.
Matching: a capital word right AFTER an orientir marker (ор, л/с, лс, посадка, орієнтир) - never a bare
capital word, because callsigns are capitals too (see MARKER). Cyrillic-safe, with case endings. Output data: knowledge/upstream/belts/data/alpha/belts_alpha.json.
"""
import argparse
import csv
import json
import math
import re
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "tools/upstream/mapshot"))
import mapshot  # noqa: E402

PAL = Path("/var/lib/upstream-sat/belts/src/p38-0707.jpg")
CHAINS = ROOT / "knowledge/upstream/belts/data/stage1/chains_v1.json"
NAMES = ROOT / "knowledge/upstream/belts/data/stage1/names_v1.tsv"
TRANSFORM = ROOT / "knowledge/upstream/belts/data/transforms/p38-0707_v1.json"
OUT = ROOT / "knowledge/upstream/belts/data/alpha/belts_alpha.json"
FONT_B = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
CONTENT_W = 4870

# printed form -> extra spellings to match (owner 03.12.2026)
ALIASES = {"ОБЬЕКТИВ": ["ОБЪЕКТИВ"], "АМППЕНДИЦИТ": ["АППЕНДИЦИТ"], "ВОДОРОТ": ["ВОДОВОРОТ"],
           "КИМАНО": ["КИМОНО"], "ПАНЦЫРЬ": ["ПАНЦИРЬ"], "ПЕРЕСКОП": ["ПЕРИСКОП"]}


def norm(w: str) -> str:
    return w.upper().replace("Ё", "Е").replace("Ъ", "Ь")


def forms(name: str) -> set:
    """Case forms of a one-word name (Russian + common Ukrainian endings). Rough on purpose: the
    caps-only gate and the closed list of palette names keep it from matching ordinary words."""
    n = norm(name)
    out = {n}
    stems = [(n, "")]
    if n[-1] in "АЯЬЙОЕ":
        stems = [(n[:-1], n[-1])]
    for st, last in stems:
        if last == "А":
            ends = ["Ы", "И", "Е", "У", "ОЙ", "ОЮ", "АМ", "АХ", "І", "Ю"]
        elif last == "Я":
            ends = ["И", "Е", "Ю", "ЕЙ", "ЕЮ", "І", "ЯМ", "ЯХ"]
        elif last == "Ь":
            ends = ["Я", "Ю", "Е", "И", "ЕМ", "ЬЮ", "І", "ЕВ", "ІВ"]
        elif last == "Й":
            ends = ["Я", "Ю", "Е", "ЕМ", "И", "І"]
        elif last in "ОЕ":
            ends = ["А", "У", "Е", "ОМ", "І", "Ы", "И"]
        else:
            ends = ["А", "У", "Е", "ОМ", "ЕМ", "Ы", "И", "ОВ", "І", "ОМУ", "ЕВІ", "ОВІ"]
        out |= {st + e for e in ends}
        # fleeting vowel: ПЕСОК -> ПЕСКА, КОЛОБОК -> КОЛОБКА, ЗАМОК -> ЗАМКА
        if not last and re.search(r"[ОЕ][КЦЛН]$", st):
            fl = st[:-2] + st[-1]
            out |= {fl + e for e in ends}
    return out


# Belts whose numbering is still on the owner's review page (STAGE1 §7 + E items): their cells get no
# point mark until he has checked them - the belt is still highlighted (owner, 03.12.2026). A cell is
# also uncertain unless the detector READ its digit (reassigned / rescued / inferred = uncertain).
REVIEW_NAMES = {"ПОВАР", "АФГАНИСТАН", "ПУДИНГ", "ТУНЕЦ", "ПЕТУХ", "ФОН", "АСКОРБИНКА", "КОСМОДРОМ",
                "ПАРКОВКА", "РАК", "ПРИЧЕСКА", "МОТОР", "ЗОРЯ", "ЛИНКОР", "ГРУША", "РОМБ", "ШАШКА", "САПСАН",
                "ВОДОРОТ", "СТАНЦИЯ", "ФИГУРА"}
# The owner's answers to that review land HERE, not in the set above (absent file = no change):
# {"names_checked": [names whose numbering he confirmed], "cells": [{"chain", "x", "y", "n", "certain"}]}
# A cell is found by chain + palette position (review_manifest_v1.json has both for every R card);
# "n" is the digit he says is printed there. Structural answers (where a row ends, which name goes to
# which row) are chains_v2 work, not this file. Rebuild after any edit: `belts_alpha.py build`.
OWNER_REVIEW = ROOT / "knowledge/upstream/belts/data/stage1/owner_review.json"


def owner_review():
    if not OWNER_REVIEW.exists():
        return set(), {}
    r = json.loads(OWNER_REVIEW.read_text())
    cells = {(c["chain"], round(c["x"]), round(c["y"])): c for c in r.get("cells", [])}
    return set(r.get("names_checked", [])), cells


def project(p, pts):
    """Nearest point to p on the polyline pts (palette px)."""
    best, bd = pts[0], 1e18
    for a, b in zip(pts[:-1], pts[1:]):
        ab = b - a
        t = 0.0 if not ab.any() else max(0.0, min(1.0, float(np.dot(p - a, ab) / np.dot(ab, ab))))
        q = a + t * ab
        d = float(np.sum((p - q) ** 2))
        if d < bd:
            best, bd = q, d
    return best


def transform():
    t = json.loads(TRANSFORM.read_text())["px_to_lonlat"]
    return np.array([[t["dlon_dx"], t["dlon_dy"], t["lon0"]], [t["dlat_dx"], t["dlat_dy"], t["lat0"]]])


def green_mask():
    a = np.asarray(Image.open(PAL).convert("RGB")).astype(int)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    m = (g > r + 25) & (g > b + 40) & (g > 150)
    m[:, CONTENT_W:] = False
    return m


def belt_points(cells, G):
    """Ordered palette-px points of the green stripe beside a chain of cells."""
    cells = sorted(cells, key=lambda c: c["n"])
    P = np.array([[c["x"], c["y"]] for c in cells], float)
    if len(P) < 2:
        return None, 0.0
    found = {1: [], -1: []}
    for i in range(len(P)):
        a, b = P[max(0, i - 1)], P[min(len(P) - 1, i + 1)]
        d = b - a
        L = math.hypot(*d) or 1.0
        nx, ny = -d[1] / L, d[0] / L
        for side in (1, -1):
            hit = None
            for t in range(3, 42):
                x, y = int(round(P[i, 0] + side * nx * t)), int(round(P[i, 1] + side * ny * t))
                if 0 <= x < CONTENT_W and 0 <= y < G.shape[0] and G[y, x]:
                    t2 = t
                    while t2 < t + 12:
                        x2, y2 = int(round(P[i, 0] + side * nx * (t2 + 1))), int(round(P[i, 1] + side * ny * (t2 + 1)))
                        if not (0 <= x2 < CONTENT_W and 0 <= y2 < G.shape[0] and G[y2, x2]):
                            break
                        t2 += 1
                    hit = (t + t2) / 2
                    break
            found[side].append(hit)
    side = 1 if sum(h is not None for h in found[1]) >= sum(h is not None for h in found[-1]) else -1
    ts = found[side]
    cov = sum(t is not None for t in ts) / len(P)
    if sum(t is not None for t in ts) < 2:
        return None, cov
    # The stripe is often hidden under the belt's own label or printed too pale for the mask (КАРАПУЗ:
    # green found beside 2 of 7 cells -> a 100 m stub on a ~600 m belt, owner caught it 03.12.2026).
    # Boxes stand at a steady distance from their belt, so a cell without green gets the median offset
    # measured on the cells of the same chain that have it - the line then spans every cell.
    t_med = float(np.median([t for t in ts if t is not None]))
    pts = []
    for i, t in enumerate(ts):
        a, b = P[max(0, i - 1)], P[min(len(P) - 1, i + 1)]
        d = b - a
        L = math.hypot(*d) or 1.0
        nx, ny = -d[1] / L, d[0] / L
        t = t_med if t is None else t
        pts.append((P[i, 0] + side * nx * t, P[i, 1] + side * ny * t))
    pts = np.array(pts)
    if len(pts) >= 5:                                   # light smoothing, ends kept
        sm = pts.copy()
        sm[1:-1] = (pts[:-2] + 2 * pts[1:-1] + pts[2:]) / 4
        pts = sm
    return pts, cov


_WOOD = []


def wood_dist():
    """Palette-px distance to the nearest OSM wood/forest polygon (local pmtiles, the stage-0 reference)."""
    if not _WOOD:
        sys.path.insert(0, str(ROOT / "tools/upstream/belts"))
        import fit_transform
        from scipy.ndimage import distance_transform_edt
        W, _ = fit_transform.osm_wood(transform())
        _WOOD.append(distance_transform_edt(~W))
    return _WOOD[0]


def osm_support(pts, dist, near_px=4):
    """Share of the polyline (palette px) lying within near_px (~20-30 m) of OSM woods."""
    hits = []
    for a, b in zip(pts[:-1], pts[1:]):
        d = b - a
        for t in np.linspace(0, 1, max(2, int(math.hypot(*d) / 2))):
            x, y = (int(round(v)) for v in a + t * d)
            if 0 <= x < dist.shape[1] and 0 <= y < dist.shape[0]:
                hits.append(dist[y, x] <= near_px)
    return float(np.mean(hits)) if hits else 0.0


def build():
    G = green_mask()
    M = transform()
    chains = {c["id"]: c for c in json.loads(CHAINS.read_text())["chains"]}
    rows = [r for r in csv.DictReader((l for l in open(NAMES) if not l.startswith("#")), delimiter="\t")]
    by_name = {}
    for r in rows:
        by_name.setdefault(norm(r["name_as_printed"]), []).append(r)
    belts, skipped = [], []
    checked, fixes = owner_review()
    review = REVIEW_NAMES - checked
    for key, rs in sorted(by_name.items()):
        printed = rs[0]["name_as_printed"]
        if any(r["legibility"] == "C" for r in rs) or not re.fullmatch(r"[А-ЯІЇЄҐЁЪ\-]+", printed):
            skipped.append((printed, "truncated / unreadable (owner: dropped)"))
            continue
        distinct = {r["chain_id"] for r in rs}
        if len(distinct) > 1:
            skipped.append((printed, f"printed on {len(distinct)} different belts - not guessed"))
            continue
        r = rs[0]
        if not r["chain_id"]:
            skipped.append((printed, "no detected chain (stage 1 open item)"))
            continue
        if r["shape"] == "block":
            skipped.append((printed, "block of cells - not drawn in alpha"))
            continue
        cells = [dict(c, chain=cid) for cid in r["chain_id"].split("+") for c in chains.get(cid, {}).get("cells", [])]
        for c in cells:
            f = fixes.get((c["chain"], round(c["x"]), round(c["y"])))
            if f:
                c["n_was"], c["n"] = c["n"], int(f.get("n", c["n"]))
                c["owner_certain"] = bool(f.get("certain", True))
        moved = [c for c in cells if c.get("n_was", c["n"]) != c["n"]]
        if moved:
            ns = [c["n"] for c in cells]
            dup = sorted({c["n"] for c in moved if ns.count(c["n"]) > 1})
            if dup:   # the plus would land on whichever twin comes first - refuse, decide by hand
                sys.exit(f"owner_review.json: {printed} would have cell(s) {dup} twice - fix chains or the answer")
            # his digits also move the printed range that mentions() uses to spot a foreign scheme
            try:
                r = dict(r, first=str(min(int(r["first"]), *ns)), last=str(max(int(r["last"]), *ns)))
            except ValueError:
                r = dict(r, first=str(min(ns)), last=str(max(ns)))
        pts, cov = belt_points(cells, G)
        if pts is None:
            skipped.append((printed, f"no green stripe beside the boxes (coverage {cov:.0%})"))
            continue
        # Where the stripe was found beside fewer than half the cells, the line is mostly an offset
        # estimate - it is drawn only if OSM woods (independent of the palette) confirm it. Measured
        # 03.12.2026: 42 of 92 such belts unconfirmed (КРЕСЛО, БУЛЬВАР...: side/offset taken from a
        # neighbour's green); a line shifted 25 px scores ~0.05, a true one ~1.0.
        sup = osm_support(pts, wood_dist())
        if cov < 0.5 and sup < 0.5:
            skipped.append((printed, f"line not confirmed: stripe beside {cov:.0%} of cells, OSM woods under {sup:.0%}"))
            continue
        ll = (M @ np.c_[pts, np.ones(len(pts))].T).T
        cell_pts = []
        for c in sorted(cells, key=lambda c: c["n"]):
            q = project(np.array([c["x"], c["y"]]), pts)          # the box is BESIDE the belt: put it ON it
            lon, lat = M @ np.array([q[0], q[1], 1.0])
            certain = c.get("owner_certain", c["src"] == "detected" and printed not in review)
            cell_pts.append([c["n"], round(lon, 6), round(lat, 6), certain])
        all_forms = forms(printed)
        for al in ALIASES.get(printed, []):
            all_forms |= forms(al)
        belts.append({"name": printed, "key": key, "chain_id": r["chain_id"], "shape": r["shape"],
                      "first": r["first"], "last": r["last"], "green_coverage": round(cov, 2),
                      "lonlat": [[round(a, 6), round(b, 6)] for a, b in ll], "cells": cell_pts,
                      "forms": sorted(all_forms)})
    # a form claimed by two names is useless as a key - drop it from both. Counted over EVERY name on
    # the sheet, drawn or not: ГРАНАТУ stays ambiguous between ГРАНАТ and ГРАНАТА even when ГРАНАТ
    # itself cannot be drawn (03.12.2026: skipping ГРАНАТ had silently handed the forms to ГРАНАТА).
    owner = {}
    for rs in by_name.values():
        nm = rs[0]["name_as_printed"]
        fs = forms(nm)
        for al in ALIASES.get(nm, []):
            fs |= forms(al)
        for f in fs:
            owner.setdefault(f, set()).add(nm)
    clash = {f for f, n in owner.items() if len(n) > 1}
    for b in belts:
        b["forms"] = [f for f in b["forms"] if f not in clash]
    every = {(cid, round(c["x"]), round(c["y"])) for cid, ch in chains.items() for c in ch["cells"]}
    lost = set(fixes) - every          # a cell of a skipped belt is fine; a cell that exists nowhere is not
    if lost or checked - REVIEW_NAMES:
        # an answer that hits no cell / no reviewed name is a mapping error - refuse rather than drop it
        sys.exit(f"owner_review.json does not match the data: cells {sorted(lost)}, names {sorted(checked - REVIEW_NAMES)}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    data = {"scheme": "p38-0707", "transform": "v1", "stage": "alpha", "belts": belts,
            "skipped": [{"name": n, "why": w} for n, w in skipped], "form_clashes": sorted(clash)}
    tmp = OUT.with_suffix(".json.part")   # atomic: a report run may be reading it right now
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=0))
    tmp.replace(OUT)
    cov = [b["green_coverage"] for b in belts]
    print(f"belts drawable {len(belts)}, skipped {len(skipped)}, form clashes {len(clash)}; "
          f"green coverage median {np.median(cov):.2f}, <0.5: {sum(c < 0.5 for c in cov)}; "
          f"{OUT} {OUT.stat().st_size // 1024} KB")


def load():
    return json.loads(OUT.read_text())


# A palette name counts ONLY right after an orientir word. Callsigns are written in capitals too
# («в\с ЗАКАТ», БОБ, АЛМАЗ, ДЕД, ЖУК are callsigns AND palette names): the first alpha run, which
# took every capital word, matched 131 lines of 14 reports instead of ~20 (03.12.2026).
CAP = r"[А-ЯІЇЄҐЁЪ][А-ЯІЇЄҐЁЪ\-]{2,}"
MARKER = re.compile(r"(?<![А-Яа-яІіЇїЄє])(?:т\s?(?P<cell>\d{1,2})(?:\s?-\s?(?P<cell2>\d{1,2}))?\s+)?"
                    r"(?:ор|ор\.|орієнтир\w*|ориентир\w*|л[/\\]?с|лп|посадк\w*|лісосмуг\w*|лесополос\w*)"
                    # «між лс СИНИЦА та ЧИБИС»: «та/і/и» joins a list like a comma (owner 05.12.2026 -
                    # ЧИБИС after «та» was silently lost and only СИНИЦА got drawn)
                    r"\s*«?(?P<names>" + CAP + r"(?:(?:\s*[/,]\s*|\s+(?:та|і|и)\s+)(?!в\\с)" + CAP + r")*)»?"
                    # «лс ЧИБИС, кв 6»: a comma before квадрат/кв (never before «т» - after a comma that
                    # starts the next item of a list) still gives the cell (owner caught it 05.12.2026)
                    r"(?:\s*\(?\s*(?:квадрат|кв\.?|т)\s?(?P<cell3>\d{1,2})(?!\d)\)?|\s*,\s*(?:квадрат|кв\.?)\s?(?P<cell5>\d{1,2})(?!\d)"
                    # an MGRS right after the name is not a cell: «ор РЕШЕТО 37T BN 87757 80159» read
                    # «37» as cell 37 (05.12.2026 check) - on ГРИФ (2-37) that is a plus on the wrong spot
                    r"|\s(?P<cell4>\d{1,2})(?![\d.:,])(?!\s?[TUТУ]\s?[A-ZА-ЯІ]{2}\s?\d)"
                    # a count or a measure is not a cell: «ор КОМОД 3 особи», «2 о/с», «18 хв», «5 км»
                    r"(?!\s*(?:ос|о[/\\]с|особ|чол|хв|мин|км|м(?![А-Яа-яІіЇїЄє])|шт|од(?![А-Яа-яІіЇїЄє])|одиниц|раз)))?")
# The live analyst (August 2026, LIVE_ANALYST_PICTURES.md) pictured ROUTES and PLACES, not passing
# mentions: a line qualifies if it moves along/through belts, or names a point (a cell or a crossing).
MOVE = re.compile(r"переміщ|рух|маршрут|вздовж|через|(?<![А-Яа-яІі])по\s+(?:ор|лс|л/с)|заведен|супровод|"
                  r"евакуац|просуван|відхід|відійшл|вихід|перехід|пересув", re.I)
PLACE = re.compile(r"укритт|позиці|перебува|знаход|накопичувач|блиндаж|бліндаж|(?<![А-Яа-я])ВУ(?![А-Яа-я])|"
                   r"ураж|підрив|скупчен|загорян|детонац|"
                   # their weapons and equipment at a named place (owner 06.12.2026: «вивезти міномет з
                   # точки на ор РЕШЕТО» got no picture, and a mortar's position is exactly what matters)
                   r"точк|вивез|вивоз|міномет|гармат|гаубиц|танк|БМП|БТР|МТ-?ЛБ|САУ|РСЗО|ПТРК|АГС", re.I)
CROSS = re.compile(r"перехрест|перехрещ", re.I)


def mentions(text: str, data=None):
    """[{belts: [belt..], cell: int|None, crossing: bool, names: [...]}, ...] + unknown (skipped) names."""
    data = data or load()
    index = {f: b for b in data["belts"] for f in b["forms"]}
    skipped = {norm(s["name"]): s for s in data["skipped"]}
    out, unknown = [], []
    total = 0
    for m in MARKER.finditer(text):
        # «ор A, B/C»: commas separate orientirs, a slash joins two names of ONE belt in two schemes
        # (fruit / palette): «ор АПЕЛЬСИН/ПЕЧЕНЕГ», «т17 ор АПЕЛЬСИН/ЛЮК» - NOT a crossing (proof: ЛЮК and
        # ПЕЧЕНЕГ are one chain on the palette, both paired with АПЕЛЬСИН; ЛЮК has 13 cells, so «т17» is
        # АПЕЛЬСИН's number). Per group the first palette name is the belt; a cell counts only if the
        # group's FIRST name is ours.
        groups = [[w for w in g.split("/") if w]
                  for g in re.split(r"\s*,\s*|\s+(?:та|і|и)\s+", re.sub(r"\s*/\s*", "/", m.group("names")))]
        groups = [g for g in groups if g]
        names = [w for g in groups for w in g]
        total += len(groups)
        belts, firsts = [], []
        for g in groups:
            hit = next((index[norm(w)] for w in g if norm(w) in index), None)
            if hit:
                belts.append(hit)
                firsts.append(norm(g[0]) in index)
            else:
                unknown += [skipped[norm(w)] for w in g if norm(w) in skipped]
        if not belts:
            continue
        cell = m.group("cell") or m.group("cell3") or m.group("cell5") or m.group("cell4")   # «ор ПЛАМЯ 5» = cell 5
        # A number with SEVERAL orientirs («т3 ор A, B», «ор A, B 5») cannot be pinned to one of them
        # reliably - no point mark rather than a plus on the wrong belt (review 03.12.2026).
        if len(belts) > 1 or not firsts[0]:
            cell = None
        bs = belts
        # A cell number outside the palette belt's printed range means the speaker uses ANOTHER naming
        # scheme for that name (13.11: «ор БАЙКАЛ (кв 15/14)» - the October БАЙКАЛ is the palette's
        # ЗАРЯНКА, 1.7 km from the palette's own БАЙКАЛ 1-11). Drawing the palette belt would put the
        # picture on the wrong belt -> the belt is dropped, not just the plus.
        if cell and bs:
            b0 = bs[0]
            try:
                lo, hi = int(b0["first"]), int(b0["last"])
            except (TypeError, ValueError):
                lo, hi = None, None
            if lo is not None and not (lo - 1 <= int(cell) <= hi + 1):
                unknown.append({"name": b0["name"], "why": f"клітинка {cell} поза {lo}-{hi} на палітрі - "
                                                          f"інша система назв, посадку не малюю"})
                continue
        out.append({"belts": bs, "cell": int(cell) if cell else None, "names": names,
                    "pair": any(len(g) > 1 for g in groups)})
    # A list of orientirs where OUR names are a minority is another naming scheme in which one name
    # happens to coincide (01.11: «ор ИНДЕЙКА, ТИШ, ГОЛУБЬ, СОРОКА, ГРАЧ, КОРШУН» - only ГОЛУБЬ is ours).
    # Counted in orientirs (a «A/B» pair is one), so a pair no longer reads as a foreign name.
    ours = sum(len(m["belts"]) for m in out)
    if out and total > ours:
        unknown.append({"name": "-", "why": f"у рядку є й орієнтири не з палітри ({total - ours} з {total}) - "
                                            f"можливий однофамілець з іншої системи назв, перевірте очима"})
    if total >= 3 and ours * 2 < total:
        unknown += [{"name": b["name"], "why": f"у переліку {total} орієнтирів лише {ours} з палітри - "
                                               f"схоже на іншу систему назв, не малюю"} for m in out for b in m["belts"]]
        out = []
    return out, unknown


def find(text: str, data=None):
    """Backward-compatible: the distinct palette belts named in a line."""
    ms, unknown = mentions(text, data)
    seen, hits = set(), []
    for m in ms:
        for b in m["belts"]:
            if b["name"] not in seen:
                seen.add(b["name"])
                hits.append(b)
    return hits, unknown


def points(ms, text=""):
    """Point marks: a named cell of a belt (only if its digit is certain); a crossing of two palette belts
    when the line says «перехрест…»."""
    pts = []
    for m in ms:
        b = m["belts"][0]
        if m["cell"] is not None:
            c = next((c for c in b.get("cells", []) if c[0] == m["cell"]), None)
            if c and c[3]:
                pts.append({"lonlat": (c[1], c[2]), "why": f"т{m['cell']} {b['name']}"})
    if CROSS.search(text):
        bs = []
        for m in ms:
            for b in m["belts"]:
                if b not in bs:
                    bs.append(b)
        if len(bs) >= 2:
            x = crossing(bs[0], bs[1])
            if x:
                pts.append({"lonlat": x, "why": f"перехрестя {bs[0]['name']}/{bs[1]['name']}"})
    return pts


def crossing(b1, b2, ext_m=150):
    """Where two belt lines cross. The drawn lines often stop short of a junction (green found only
    beside the boxes), so segments may be EXTENDED by up to ext_m metres; no crossing -> None."""
    from pyproj import Transformer
    tu = Transformer.from_crs("EPSG:4326", "EPSG:32637", always_xy=True)
    A = np.array(tu.transform(*np.array(b1["lonlat"]).T)).T
    B = np.array(tu.transform(*np.array(b2["lonlat"]).T)).T
    best = None
    for a0, a1 in zip(A[:-1], A[1:]):
        da = a1 - a0
        la = math.hypot(*da)
        if la < 1:
            continue
        for c0, c1 in zip(B[:-1], B[1:]):
            dc = c1 - c0
            lc = math.hypot(*dc)
            den = da[0] * dc[1] - da[1] * dc[0]
            if lc < 1 or abs(den) < 1e-9:
                continue
            t = ((c0[0] - a0[0]) * dc[1] - (c0[1] - a0[1]) * dc[0]) / den
            u = ((c0[0] - a0[0]) * da[1] - (c0[1] - a0[1]) * da[0]) / den
            oa = max(0.0, -t, t - 1) * la                 # metres outside segment A
            oc = max(0.0, -u, u - 1) * lc
            if oa <= ext_m and oc <= ext_m and (best is None or oa + oc < best[0]):
                best = (oa + oc, a0 + t * da)
    if best is None:
        return None
    lon, lat = Transformer.from_crs("EPSG:32637", "EPSG:4326", always_xy=True).transform(*best[1])
    return (lon, lat)


def qualifies(text: str, ms) -> str:
    """'' = no picture; else why (owner 03.12.2026: the live analyst's rules - routes and places, not
    passing mentions)."""
    if not ms:
        return ""
    if any(m["cell"] is not None for m in ms) or (CROSS.search(text) and len(ms) >= 2):
        return "точка"
    if MOVE.search(text):
        return "маршрут"
    if PLACE.search(text):
        return "місце"
    return ""


NEAR_M = 3000   # a route is walked on foot: belts named in one line lie within a few km of each other
BETWEEN_M = 1500  # «поле між X та Y»: the two belts border ONE field, so they lie close (owner 05.12.2026)
BETWEEN_RE = re.compile(r"(?<![А-Яа-яІіЇїЄє])між(?![А-Яа-яІіЇїЄє])", re.I)


def between_too_far(text, ms):
    """True if the line says «між» and two of its palette belts are further apart than BETWEEN_M.
    05.12.2026: «поле між лс СИНИЦА та ЧИБИС» - on the palette they are 4.7 km apart, so one name is
    from another naming scheme; a picture of either belt would show the wrong place."""
    if not BETWEEN_RE.search(text):
        return False
    # half a pair is not the place either: «між ор НОГА та ВЕНА» with НОГА off the palette would draw
    # ВЕНА alone (24.11.2026 line, found by the regression run of this rule)
    if any(len(m["names"]) > len(m["belts"]) for m in ms):
        return True
    from pyproj import Transformer
    tu = Transformer.from_crs("EPSG:4326", "EPSG:32637", always_xy=True)
    bs = {}
    for m in ms:
        for b in m["belts"]:
            bs[b["name"]] = np.array(tu.transform(*np.array(b["lonlat"]).T)).T
    if len(bs) < 2:
        return False
    names = list(bs)
    return any(float(np.min(np.hypot(bs[a][:, None, 0] - bs[c][None, :, 0],
                                     bs[a][:, None, 1] - bs[c][None, :, 1]))) > BETWEEN_M
               for i, a in enumerate(names) for c in names[i + 1:])


def coherent(ms, text=None):
    """Drop a belt that is far from every other belt of the same line (01.12.2026: «прошли Решито,
    перешли на Дельту ... мы на Комоде» - the palette's ДЕЛЬТА is 7 km away from РЕШЕТО/КОМОД; the
    speaker's «Дельта» is another belt or another scheme). Returns (kept mentions, dropped names).
    With the line's text, «між X та Y» over belts further apart than BETWEEN_M drops them all."""
    if text and between_too_far(text, ms):
        return [], [b["name"] for m in ms for b in m["belts"]]
    from pyproj import Transformer
    tu = Transformer.from_crs("EPSG:4326", "EPSG:32637", always_xy=True)
    bs = {}
    for m in ms:
        for b in m["belts"]:
            bs[b["name"]] = np.array(tu.transform(*np.array(b["lonlat"]).T)).T
    if len(bs) < 2:
        return ms, []
    far = []
    for n, L in bs.items():
        d = min(float(np.min(np.hypot(L[:, None, 0] - M[None, :, 0], L[:, None, 1] - M[None, :, 1])))
                for k, M in bs.items() if k != n)
        if d > NEAR_M:
            far.append(n)
    if len(far) == len(bs):                       # nothing coherent at all: keep none of the pairs
        return [], far
    kept = []
    for m in ms:
        bb = [b for b in m["belts"] if b["name"] not in far]
        if bb:
            kept.append({**m, "belts": bb})
    return kept, far


def shot(text: str, out: Path, w=mapshot.W_PX, ms=None):
    ms = ms if ms is not None else mentions(text)[0]
    ms, _far = coherent(ms, text)
    hits = []
    for m in ms:
        for b in m["belts"]:
            if b not in hits:
                hits.append(b)
    if not hits:
        raise SystemExit("у рядку нема орієнтирів з палітри")
    pts = points(ms, text)
    allpts = np.array([p for b in hits for p in b["lonlat"]] + [p["lonlat"] for p in pts])
    from pyproj import Transformer
    tu = Transformer.from_crs("EPSG:4326", "EPSG:32637", always_xy=True)
    e, n = tu.transform(allpts[:, 0], allpts[:, 1])
    span_e, span_n = (max(e) - min(e)) * 1.35 + 600, (max(n) - min(n)) * 1.35 + 600
    lonc, latc = Transformer.from_crs("EPSG:32637", "EPSG:4326", always_xy=True).transform(
        (max(e) + min(e)) / 2, (max(n) + min(n)) / 2)
    img = None
    for bar in mapshot.LEVELS:                 # same rule as the coordinate pictures: grow taller,
        mpp = bar / mapshot.BAR_PX             # then the next even scale, until >= 2 villages print
        if w * mpp < span_e:
            continue
        for h in [h for h in mapshot.HEIGHTS if h * mpp >= span_n]:
            img, named = draw(hits, pts, latc, lonc, bar, w, h)
            if named >= mapshot.MIN_NAMED:
                break
        if img is not None and named >= mapshot.MIN_NAMED:
            break
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "JPEG", quality=82, optimize=True)
    return hits, pts, bar, h, named


def draw_plus(d, x, y, S):
    """The live analyst's mark: a red plus whose arms do not meet, with a red dot in the centre."""
    arm, gap = 15 * S, 5 * S
    for (x0, y0, x1, y1) in ((x - arm, y, x - gap, y), (x + gap, y, x + arm, y),
                             (x, y - arm, x, y - gap), (x, y + gap, x, y + arm)):
        d.line((x0, y0, x1, y1), fill=(0, 0, 0, 170), width=6 * S // 2 + 2 * S)
    for (x0, y0, x1, y1) in ((x - arm, y, x - gap, y), (x + gap, y, x + arm, y),
                             (x, y - arm, x, y - gap), (x, y + gap, x, y + arm)):
        d.line((x0, y0, x1, y1), fill=(235, 20, 20, 255), width=3 * S)
    r = 3 * S
    d.ellipse([x - r - S, y - r - S, x + r + S, y + r + S], fill=(0, 0, 0, 170))
    d.ellipse([x - r, y - r, x + r, y + r], fill=(235, 20, 20, 255))


def draw(hits, pts, latc, lonc, bar, w, h):
    km = w * (bar / mapshot.BAR_PX) / 1000
    rgb, crs, tf, _ = mapshot.cut(latc, lonc, km, w, h)
    base = Image.fromarray(np.transpose(mapshot.stretch(rgb), (1, 2, 0)), "RGB").convert("RGBA")
    S = 3                                                     # supersampling -> crisp, anti-aliased lines
    ov = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    from pyproj import Transformer
    t = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    inv = ~tf
    lines = []
    for b in hits:
        ll = np.array(b["lonlat"])
        xs, ys = t.transform(ll[:, 0], ll[:, 1])
        px = [tuple(np.array(inv * (x, y)) * S) for x, y in zip(xs, ys)]
        lines.append((b, px))
        d.line(px, fill=(0, 0, 0, 170), width=11 * S // 2, joint="curve")
    for b, px in lines:
        d.line(px, fill=(255, 214, 10, 255), width=6 * S // 2, joint="curve")
        for p in (px[0], px[-1]):
            d.ellipse([p[0] - 4 * S, p[1] - 4 * S, p[0] + 4 * S, p[1] + 4 * S], fill=(255, 214, 10, 255),
                      outline=(0, 0, 0, 200), width=S)
    marks = []
    for p in pts:
        x, y = t.transform(p["lonlat"][0], p["lonlat"][1])
        c, r = inv * (x, y)
        draw_plus(d, c * S, r * S, S)
        marks.append((c, r))
    ov = ov.resize((w, h), Image.LANCZOS)
    img = Image.alpha_composite(base, ov)
    dd = ImageDraw.Draw(img)
    f_s = ImageFont.truetype(mapshot.FONT, 17)
    f_b = ImageFont.truetype(FONT_B, 13)
    f_l = ImageFont.truetype(mapshot.FONT, 14)
    f_n = ImageFont.truetype(FONT_B, 19)
    leg = mapshot.legend_box(bar, h, f_l)
    taken = [(leg[0][0] - 4, leg[0][1] - 4, leg[0][2] + 4, leg[0][3] + 4)]
    taken += [(c - 18, r - 18, c + 18, r + 18) for c, r in marks]
    for b, px in lines:                                        # belt name at the middle of its line
        mx, my = px[len(px) // 2][0] / S, px[len(px) // 2][1] / S
        tw = dd.textlength(b["name"], font=f_n)
        for bx, by in ((mx + 10, my - 26), (mx - tw - 10, my - 26), (mx + 10, my + 6), (mx - tw - 10, my + 6)):
            box = (bx - 3, by - 2, bx + tw + 3, by + 24)
            if box[0] > 2 and box[2] < w - 2 and box[1] > 2 and box[3] < h - 2 and \
                    all(box[2] < o[0] or box[0] > o[2] or box[3] < o[1] or box[1] > o[3] for o in taken):
                dd.text((bx, by), b["name"], font=f_n, fill=(255, 230, 60), stroke_width=3, stroke_fill=(0, 0, 0))
                taken.append(box)
                break
    named = 0
    for name, c, r in mapshot.villages(crs, tf, w, h):
        nw, nh = dd.textlength(name, font=f_s), f_s.size + 4
        for bx, by in ((c + 7, r - nh / 2), (c - 7 - nw, r - nh / 2), (c - nw / 2, r - 7 - nh), (c - nw / 2, r + 7)):
            box = (bx - 2, by - 2, bx + nw + 2, by + nh + 2)
            if box[0] > 2 and box[2] < w - 2 and box[1] > 2 and box[3] < h - 2 and \
                    all(box[2] < o[0] or box[0] > o[2] or box[3] < o[1] or box[1] > o[3] for o in taken):
                mapshot.text_halo(dd, (bx, by + nh / 2), name, f_s, (255, 255, 255, 255), sw=3, anchor="lm")
                taken.append(box)
                named += 1
                break
        dd.ellipse([c - 3, r - 3, c + 3, r + 3], fill=(255, 255, 255, 255), outline=(0, 0, 0, 255))
    ov2 = Image.new("RGBA", img.size, (0, 0, 0, 0))
    mapshot.draw_legend(ov2, leg, f_l, f_b)
    return Image.alpha_composite(img, ov2).convert("RGB"), named


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "find", "shot"])
    ap.add_argument("text", nargs="?")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    if a.cmd == "build":
        build()
    elif a.cmd == "find":
        hits, unknown = find(a.text)
        print([b["name"] for b in hits], [u["name"] + ": " + u["why"] for u in unknown])
    else:
        ms, unknown = mentions(a.text)
        why = qualifies(a.text, ms)
        print("правило:", why or "картинка не потрібна (мимохідь)")
        hits, pts, bar, h, named = shot(a.text, a.out, ms=ms)
        print(f"{a.out}: {[b['name'] for b in hits]}, точки {[p['why'] for p in pts]}, шкала {bar // 1000} км, "
              f"кадр {mapshot.W_PX}x{h}, сіл {named}")


if __name__ == "__main__":
    main()
