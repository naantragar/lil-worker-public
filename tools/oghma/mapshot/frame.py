#!/usr/bin/env python3
"""One satellite frame on request: coordinates + highlighted palette belts + belt cells, in the same
look as the report pictures (belts v2). Owner, 06.12.2026: «зроби скрін, де ця точка, і підсвіти
РЕШЕТО та ІМБИР» - so it is one command instead of a hand-built plan every time.

    tools/upstream/mapshot/.venv/bin/python tools/upstream/mapshot/frame.py "37TBN8061277844 РЕШЕТО ИМБИРЬ ЧИБИС 6"
        [--out /tmp/x.jpg] [--split]

The request is free text: every MGRS is a red plus with its plate; every word that is a palette belt
is drawn as a yellow line; «NAME 6» / «NAME кв 6» is that belt's cell 6 (a plus + «NAME, кв 6», no
belt line - the report convention). Names that are not on the palette are listed and skipped, never
guessed. Default: ONE frame at whatever scale holds everything; the span is printed, and --split
renders one frame per item instead (the owner's 4 km threshold is only a hint here).
Prints the path(s) of the JPEG(s) on stdout.
"""
import argparse
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[0] / "belts" / "alpha"))
from insert_shots import find_mgrs, MGRS_RE, LOOKALIKE  # noqa: E402
import belts_v2 as V  # noqa: E402

B = V.B
NAME_RE = re.compile(r"([А-ЯІЇЄҐЁ][А-ЯІЇЄҐЁЪ\-]{2,})(?:\s+(?:КВ\.?|КВАДРАТ|Т)?\s*(\d{1,2})(?!\d))?")
SPLIT_KM = 4.0


def parse(request: str):
    """-> (points, belts, unknown). Points: [{lonlat, why, label}], belts: [belt]."""
    data = B.load()
    index = {f: b for b in data["belts"] for f in b["forms"]}
    pts, belts, unknown = [], [], []
    for mg in find_mgrs(request):
        ll = V.geo.mgrs_to_ll(mg)
        if ll:
            pts.append({"lonlat": (ll[1], ll[0]), "why": "координата", "label": mg})
        else:
            unknown.append(mg)
    # blank the coordinates out by POSITION (the lookalike map is one-for-one), the names stay Cyrillic
    rest = list(request.upper())
    for m in MGRS_RE.finditer(request.translate(LOOKALIKE).upper()):
        rest[m.start():m.end()] = " " * (m.end() - m.start())
    for name, cell in NAME_RE.findall("".join(rest)):
        b = index.get(B.norm(name))
        if not b:
            unknown.append(name)
            continue
        if cell:
            c = next((c for c in b.get("cells", []) if c[0] == int(cell)), None)
            if c and c[3]:
                pts.append({"lonlat": (c[1], c[2]), "why": f"т{int(cell)} {b['name']}"})
                continue
            unknown.append(f"{b['name']} {cell} (квадрата нема або він неточний - малюю всю посадку)")
        if b not in belts:
            belts.append(b)
    return pts, belts, unknown


def span_km(pts, belts):
    from pyproj import Transformer
    tu = Transformer.from_crs("EPSG:4326", "EPSG:32637", always_xy=True)
    ll = [p["lonlat"] for p in pts] + [q for b in belts for q in b["lonlat"]]
    e, n = tu.transform([q[0] for q in ll], [q[1] for q in ll])
    return max(max(e) - min(e), max(n) - min(n)) / 1000


def render(pts, belts, out: Path):
    plan = {"kind": "кадр", "hits": belts, "use_belts": belts, "pts": pts, "sig": ()}
    V.LEVELS = [1000, 2000, 4000, 8000, 16000, 32000]   # any scale that holds everything
    r = V.picture("кадр на запит", plan=plan)
    if r is None:
        return None
    r[0].save(out, "JPEG", quality=88, optimize=True)
    return r[2]


def main():
    ap = argparse.ArgumentParser(description="satellite frame: MGRS + palette belts + cells")
    ap.add_argument("request", nargs="+")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--split", action="store_true", help="one frame per item")
    a = ap.parse_args()
    pts, belts, unknown = parse(" ".join(a.request))
    for u in unknown:
        print(f"нема на палітрі / не розібрано: {u}", file=sys.stderr)
    if not pts and not belts:
        sys.exit("нічого малювати")
    sp = span_km(pts, belts)
    print(f"розмах {sp:.1f} км" + (f" - більше {SPLIT_KM:g} км, можна --split" if sp > SPLIT_KM and not a.split else ""),
          file=sys.stderr)
    stem = a.out or Path(f"/tmp/frame_{time.strftime('%Y%m%d-%H%M%S')}.jpg")
    jobs = ([([p], []) for p in pts] + [([], [b]) for b in belts]) if a.split else [(pts, belts)]
    for i, (p, b) in enumerate(jobs):
        out = stem if len(jobs) == 1 else stem.with_name(f"{stem.stem}_{i + 1}{stem.suffix}")
        bar = render(p, b, out)
        if bar is None:
            print(f"НЕ НАМАЛЮВАЛОСЬ: {[q.get('label') or q['why'] for q in p] + [x['name'] for x in b]} "
                  f"(нема знімка під цим місцем або села в кадрі)", file=sys.stderr)
            continue
        print(f"{out}  (шкала {bar} м)")


if __name__ == "__main__":
    main()
