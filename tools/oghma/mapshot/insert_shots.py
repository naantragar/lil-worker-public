#!/usr/bin/env python3
"""Put a satellite snapshot under every report line that carries an MGRS coordinate - and (since
03.12.2026, owner's go) a BELT picture under a line that names a palette belt the live-analyst way
(route / place / point; tools/upstream/belts/alpha/belts_alpha.py). A line with a coordinate gets only
the coordinate picture. Belt pictures are tagged "mapshot:belt:<names>[@<points>]", own off switch
("belts": false in config.json -> --no-belts), and a failed belt picture is just left out (notes only).

    tools/upstream/mapshot/.venv/bin/python tools/upstream/mapshot/insert_shots.py IN.docx OUT.docx

Reads IN, writes OUT (never edits IN). A line with several coordinates gets one picture each.
A coordinate outside the downloaded scenes, or one that fails to render, is reported and skipped,
never guessed - and never costs the other pictures.

Rendered pictures are cached (CACHE, keyed by the coordinate + the renderer's code + the imagery
files + the MAPSHOT_* settings), so a `run.py --render-only` after a fix costs seconds, not ~3 s
per coordinate again.
"""
import hashlib
import os
import shutil
import argparse
import copy
import re
import sys
import tempfile
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mapshot  # noqa: E402

MGRS_RE = re.compile(r"\b(3[67])\s?([TU])\s?([A-Z]{2})\s?(\d{4,5})\s?(\d{4,5})\b")
# A model may type a Cyrillic lookalike or lower case («37Т ВN …»); matching runs on a copy with
# those letters mapped to Latin one-for-one, so positions and the report text stay untouched.
LOOKALIKE = str.maketrans("АВСЕНІКМОРТХУавсенікмортху", "ABCEHIKMOPTXYABCEHIKMOPTXY")
CACHE = Path(os.environ.get("MAPSHOT_CACHE", "/var/lib/upstream-sat/shot-cache"))
HERE = Path(__file__).resolve().parent


def v2_on() -> bool:
    """Frame/belt rules v2 (owner, 05.12.2026): config.json "v2": false brings the 03.12 pictures back."""
    try:
        import json
        cfg = HERE / "config.json"
        return bool(json.loads(cfg.read_text()).get("v2", True)) if cfg.exists() else True
    except ValueError:
        return True


V2 = v2_on()


def style_key() -> str:
    """Changes whenever anything that shapes the picture changes - then the cache is simply missed."""
    h = hashlib.sha1((Path(__file__).parent / "mapshot.py").read_bytes())
    if V2:
        h.update(b"v2")
        h.update((HERE / "frame_v2.py").read_bytes())
        # village names and the MGRS converter shape the picture too (review 05.12.2026)
        for f in (mapshot.PLACES, HERE.parent / "geo.py"):
            if f.exists():
                h.update(f.read_bytes())
    for f in sorted(mapshot.SAT_DIR.glob("*.tif")):
        h.update(f"{f.name}:{f.stat().st_size}".encode())
    for k in sorted(os.environ):
        if k.startswith("MAPSHOT_"):
            h.update(f"{k}={os.environ[k]}".encode())
    return h.hexdigest()[:12]


def find_mgrs(text: str):
    for m in MGRS_RE.finditer(text.translate(LOOKALIKE).upper()):
        yield f"{m[1]}{m[2]} {m[3]} {m[4]} {m[5]}"


BELTS_DIR = Path(__file__).resolve().parents[1] / "belts" / "alpha"


def _belts():
    sys.path.insert(0, str(BELTS_DIR))
    import belts_alpha
    return belts_alpha


def _belts_v2():
    sys.path.insert(0, str(BELTS_DIR))
    import belts_v2
    return belts_v2


NET_RE = re.compile(r"(?i)^\s*укх\b")


def belt_plan_v2(paragraph_elements, day=None):
    """v2 (owner, 05.12.2026). {id(p_el): (line, plan, tag)}. Deterministic in the text + the day's
    events/sources files (sync and audit call it alike):
      - a line with ONE coordinate and palette belts gets ONE picture (belts + the plus on the point)
        instead of its coordinate picture; two+ coordinates -> coordinate pictures only;
      - only lines whose EVERY source intercept is from a 38/60 omsbr net (block header if untraceable);
      - the same picture (kind + belts + plates) once per day per net (block header)."""
    BV = _belts_v2()
    data = BV.B.load()
    nets = BV.source_nets(day) if day else {}
    plan, shown, header = {}, set(), ""
    for p_el in paragraph_elements:
        line = text_of(p_el)
        s = line.strip()
        if NET_RE.match(s):
            header = s
        if not s:
            continue
        coords = list(find_mgrs(line))
        if len(coords) > 1:
            continue
        d = BV.decide(s, coords[0] if coords else None, data)
        if not d or not BV.unit_ok(nets.get(s), header):
            continue
        sig = (header,) + d["sig"]
        if sig in shown:
            continue
        shown.add(sig)
        names = "+".join(b["name"] for b in d["hits"])
        plates = ";".join(BV.plate_label(p) for p in d["pts"])
        plan[id(p_el)] = (s, d, "belt:" + names + ("@" + plates.replace(" ", "") if plates else ""))
    return plan


def belt_plan(paragraph_elements, enabled=True, day=None):
    """{id(p_el): (line, mentions, tag)} for the paragraphs that get a belt picture. The CALLER must keep
    the element list alive while using the ids (lxml proxies). Deterministic in the
    text alone (sync and audit must agree): coordinate lines are skipped; one picture per route per
    document (same belts + same points)."""
    if not enabled:
        return {}
    if V2:
        return belt_plan_v2(paragraph_elements, day)
    B = _belts()
    data = B.load()
    plan, seen = {}, set()
    for p_el in paragraph_elements:
        line = text_of(p_el)
        if not line.strip() or list(find_mgrs(line)):
            continue
        ms, _ = B.mentions(line, data)
        ms, _far = B.coherent(ms, line)
        if not ms or not B.qualifies(line, ms):
            continue
        names = sorted({b["name"] for m in ms for b in m["belts"]})
        pts = [p["why"] for p in B.points(ms, line)]
        key = (tuple(names), tuple(pts))
        if key in seen:
            continue
        seen.add(key)
        plan[id(p_el)] = (line, ms, "belt:" + "+".join(names) + ("@" + ";".join(pts) if pts else ""))
    return plan


def belt_style_key() -> str:
    h = hashlib.sha1(style_key().encode())
    for f in (BELTS_DIR / "belts_alpha.py", BELTS_DIR / "belts_v2.py",
              Path(__file__).resolve().parents[3] / "knowledge/upstream/belts/data/alpha/belts_alpha.json"):
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


def belt_shot(line: str, ms, pic: Path, key: str) -> None:
    cached = CACHE / f"belt_{key}_{hashlib.sha1(line.encode()).hexdigest()[:16]}.jpg"
    if cached.exists():
        shutil.copyfile(cached, pic)
        return
    if V2:
        r = _belts_v2().picture(line, plan=ms)          # ms is the v2 plan here
        if r is None:
            raise SystemExit("посадка: кадру з селом не знайшлося")
        r[0].save(pic, "JPEG", quality=82, optimize=True)
    else:
        _belts().shot(line, pic, ms=ms)
    to_cache(pic, cached)


def to_cache(pic: Path, cached: Path) -> None:
    """Atomic: a run killed mid-copy (timeout) must not leave a half-written jpg that is trusted forever."""
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = cached.with_suffix(f".{os.getpid()}.part")
        shutil.copyfile(pic, tmp)
        os.replace(tmp, cached)
    except OSError:
        pass                                    # a cache that cannot be written only costs time


def shot(mgrs: str, pic: Path, key: str) -> None:
    cached = CACHE / f"{key}_{mgrs.replace(' ', '')}.jpg"
    if cached.exists():
        shutil.copyfile(cached, pic)
        return
    if V2:
        import frame_v2
        frame_v2.free(mgrs)[0].save(pic, "JPEG", quality=80, optimize=True)
    else:
        mapshot.render(mgrs, "", pic)
    to_cache(pic, cached)


TAG = "mapshot:"   # every picture we place carries its coordinate in wp:docPr/@descr: "mapshot:37TBN8477591374"
NS = {"wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
      "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}


def tags_of(p_el) -> list[str]:
    return [d.get("descr")[len(TAG):] for d in p_el.findall(".//wp:docPr", NS)
            if (d.get("descr") or "").startswith(TAG)]


def text_of(p_el) -> str:
    return "".join(t.text or "" for t in p_el.findall(".//w:t", NS))


def covered(mgrs: str) -> str:
    """'' if the point has imagery under it, else why not (no picture is then the RIGHT outcome)."""
    import geo
    import rasterio
    from rasterio.warp import transform as warp_xy
    ll = geo.mgrs_to_ll(mgrs)
    if not ll:
        return "координата не розбирається"
    for tif in sorted(mapshot.SAT_DIR.glob("*.tif")):
        with rasterio.open(tif) as src:
            (x,), (y,) = warp_xy("EPSG:4326", src.crs, [ll[1]], [ll[0]])
            b = src.bounds
            if b.left <= x <= b.right and b.bottom <= y <= b.top and next(src.sample([(x, y)])).any():
                return ""
    return "поза завантаженими знімками"


def strip(doc) -> int:
    """Remove every picture WE placed (by tag) - and nothing else. Returns how many."""
    body = doc.element.body
    removed = 0
    for p_el in list(body.iterchildren("{%s}p" % NS["w"])):
        if not tags_of(p_el):
            continue
        for run in list(p_el.findall("w:r", NS)):
            if not any((d.get("descr") or "").startswith(TAG) for d in run.findall(".//wp:docPr", NS)):
                continue
            rids = [b.get("{%s}embed" % NS["r"]) for b in run.findall(".//a:blip", NS)]
            p_el.remove(run)
            removed += 1
            for rid in filter(None, rids):
                try:
                    doc.part.drop_rel(rid)       # python-docx drops it only when nothing else refers to it
                except Exception:  # noqa: BLE001 - an orphan media file is harmless
                    pass
        if not text_of(p_el).strip() and not p_el.findall(".//w:drawing", NS):
            body.remove(p_el)                    # the paragraph existed only to hold our picture
    return removed


def audit(doc, belts=True, day=None) -> tuple[list[str], list[str]]:
    """The invariant, checked on the document as it is: right under every paragraph that carries
    coordinates come exactly their pictures, in order; under a belt-planned line its belt picture; no
    picture of ours anywhere else. A MISSING belt picture is a note (owner: a failed picture is simply
    left out), a missing coordinate picture or any misplaced picture is a problem.
    Returns (problems, notes)."""
    problems, notes = [], []
    paras = list(doc.element.body.iterchildren("{%s}p" % NS["w"]))
    try:
        plan = belt_plan([p for p in paras if not tags_of(p)], belts, day)
    except Exception as e:  # noqa: BLE001 - belt pictures cannot be verified: any of them is a problem
        plan = {}
        if any(t.startswith("belt:") for p in paras for t in tags_of(p)):
            problems.append(f"посадки не перевіряються ({e!r})")
        else:
            notes.append(f"посадки вимкнено: {e!r}")
    expect: list[str] = []
    optional: set[str] = set()      # v2: a coordinate that the line's combined belt picture replaced
    belt_done = {"v": False}        # ...but only once that belt picture really stands under the line
    where = ""

    def flush():
        for t in expect:
            if t in optional and belt_done["v"]:
                continue
            if t.startswith("belt:"):
                notes.append(f"картинки посадки нема під «{where[:60]}» ({t}) - пропущено")
            else:
                problems.append(f"нема знімка для {t} під «{where[:60]}»")

    for p_el in paras:
        tags = tags_of(p_el)
        if tags:
            for t in tags:
                while expect and expect[0] != t and expect[0].startswith("belt:") and not t.startswith("belt:"):
                    expect.pop(0)
                if expect and t == expect[0]:
                    expect.pop(0)
                    if t.startswith("belt:"):
                        belt_done["v"] = True
                else:
                    problems.append(f"знімок {t} стоїть не під своїм рядком"
                                    + (f" (після «{where[:60]}»)" if where else ""))
            continue
        flush()
        expect = []
        optional = set()
        belt_done["v"] = False
        line = text_of(p_el)
        coords = list(find_mgrs(line))
        if coords and id(p_el) in plan:
            # v2 combined picture: the belt picture stands for the coordinate; if it failed, the sync
            # drew the coordinate picture instead - either is right, nothing else is
            where = line
            expect.append(plan[id(p_el)][2])
            for c in coords:
                if not covered(c):
                    expect.append(c.replace(" ", ""))
                    optional.add(c.replace(" ", ""))
        elif coords:
            where = line
            for c in coords:
                why = covered(c)
                if why:
                    notes.append(f"{c}: без знімка - {why}")
                else:
                    expect.append(c.replace(" ", ""))
        elif id(p_el) in plan:
            where = line
            expect.append(plan[id(p_el)][2])
    flush()
    return problems, notes


def insert_after(par, pic_path: Path, width_cm: float):
    new = copy.deepcopy(par._p)
    for child in list(new):
        if child.tag.endswith("}r") or child.tag.endswith("}hyperlink"):
            new.remove(child)
    par._p.addnext(new)
    from docx.text.paragraph import Paragraph
    p = Paragraph(new, par._parent)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.first_line_indent = Cm(0)
    p.paragraph_format.left_indent = Cm(0)  # a copied line may carry an indent; the picture spans the text width
    p.paragraph_format.right_indent = Cm(0)
    p.add_run().add_picture(str(pic_path), width=Cm(width_cm))
    return p


def tag_last(p, mgrs: str) -> None:
    d = p._p.findall(".//wp:docPr", NS)[-1]
    d.set("descr", TAG + mgrs.replace(" ", ""))


def main():
    """SYNC, not add: our old pictures are removed and the set is rebuilt from the text as it is now,
    so after any edit of the report (a new coordinate, a changed one, a deleted line) the pictures
    match the text again. With --strip-only nothing new is drawn (the off switch)."""
    ap = argparse.ArgumentParser()
    ap.add_argument("src", type=Path)
    ap.add_argument("dst", type=Path)
    ap.add_argument("--width-cm", type=float, default=16.0)  # just under the 16.5 cm text width - LibreOffice spilled a full-width picture past the right margin
    ap.add_argument("--strip-only", action="store_true")
    ap.add_argument("--no-belts", action="store_true", help="coordinate pictures only (belts switched off)")
    a = ap.parse_args()
    if a.src.resolve() == a.dst.resolve():
        raise SystemExit("OUT must differ from IN")
    doc = Document(a.src)
    removed = strip(doc)
    tmp = Path(tempfile.mkdtemp(prefix="mapshot_"))
    key = style_key()
    n = skipped = nb = 0
    paras = list(doc.paragraphs)
    p_els = [p._p for p in paras]   # held for the whole loop: lxml proxies (and their id()) stay alive
    plan, bkey = {}, ""
    if not a.strip_only and not a.no_belts:
        try:                                        # belts off for this run rather than costing coordinates
            plan = belt_plan(p_els, day=_belts_v2().report_day(a.src.name) if V2 else None)
            bkey = belt_style_key() if plan else ""
        except Exception as e:  # noqa: BLE001
            plan = {}
            print(f"ПРОПУЩЕНО (посадки, усі): {e!r}", file=sys.stderr)
    try:
        for par in ([] if a.strip_only else paras):
            anchor = par
            if id(par._p) in plan:
                line, ms, tag = plan[id(par._p)]
                pic = tmp / f"b{nb:03d}.jpg"
                try:
                    belt_shot(line, ms, pic, bkey)
                    anchor = insert_after(par, pic, a.width_cm)
                    anchor._p.findall(".//wp:docPr", NS)[-1].set("descr", TAG + tag)
                    nb += 1
                    continue
                except BaseException as e:  # noqa: BLE001 - a belt picture never costs anything else
                    print(f"ПРОПУЩЕНО (посадка): «{line[:60]}» - {e!r}", file=sys.stderr)
                # a failed COMBINED picture falls back to the line's coordinate picture below (v2)
            for mgrs in find_mgrs(par.text):
                pic = tmp / f"{n + skipped:03d}.jpg"
                try:
                    shot(mgrs, pic, key)
                except SystemExit as e:
                    print(f"ПРОПУЩЕНО: {e}", file=sys.stderr)
                    skipped += 1
                    continue
                except Exception as e:  # noqa: BLE001 - one bad point must not cost the others
                    print(f"ПРОПУЩЕНО: {mgrs} - не намалювалось: {e!r}", file=sys.stderr)
                    skipped += 1
                    continue
                anchor = insert_after(anchor, pic, a.width_cm)
                tag_last(anchor, mgrs)
                n += 1
        doc.save(a.dst)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"{a.dst}: вставлено {n}, посадок {nb}, пропущено {skipped}, прибрано старих {removed}, "
          f"{a.dst.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
