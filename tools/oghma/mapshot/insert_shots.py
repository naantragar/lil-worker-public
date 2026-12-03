#!/usr/bin/env python3
"""Put a satellite snapshot under every report line that carries an MGRS coordinate.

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


def style_key() -> str:
    """Changes whenever anything that shapes the picture changes - then the cache is simply missed."""
    h = hashlib.sha1((Path(__file__).parent / "mapshot.py").read_bytes())
    for f in sorted(mapshot.SAT_DIR.glob("*.tif")):
        h.update(f"{f.name}:{f.stat().st_size}".encode())
    for k in sorted(os.environ):
        if k.startswith("MAPSHOT_"):
            h.update(f"{k}={os.environ[k]}".encode())
    return h.hexdigest()[:12]


def find_mgrs(text: str):
    for m in MGRS_RE.finditer(text.translate(LOOKALIKE).upper()):
        yield f"{m[1]}{m[2]} {m[3]} {m[4]} {m[5]}"


def shot(mgrs: str, pic: Path, key: str) -> None:
    cached = CACHE / f"{key}_{mgrs.replace(' ', '')}.jpg"
    if cached.exists():
        shutil.copyfile(cached, pic)
        return
    mapshot.render(mgrs, "", pic)
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(pic, cached)
    except OSError:
        pass                                    # a cache that cannot be written only costs time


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


def audit(doc) -> tuple[list[str], list[str]]:
    """The invariant, checked on the document as it is: right under every paragraph that carries
    coordinates come exactly their pictures, in order; no picture of ours anywhere else.
    Returns (problems, notes); notes = coordinates that rightly have no picture, with the reason."""
    problems, notes = [], []
    expect: list[str] = []
    where = ""
    for p_el in doc.element.body.iterchildren("{%s}p" % NS["w"]):
        tags = tags_of(p_el)
        if tags:
            for t in tags:
                if expect and t == expect[0]:
                    expect.pop(0)
                else:
                    problems.append(f"знімок {t} стоїть не під своєю координатою"
                                    + (f" (після «{where[:60]}»)" if where else ""))
            continue
        if expect:
            problems.append(f"нема знімка для {', '.join(expect)} під «{where[:60]}»")
        expect = []
        coords = list(find_mgrs(text_of(p_el)))
        if coords:
            where = text_of(p_el)
            for c in coords:
                why = covered(c)
                if why:
                    notes.append(f"{c}: без знімка - {why}")
                else:
                    expect.append(c.replace(" ", ""))
    if expect:
        problems.append(f"нема знімка для {', '.join(expect)} під «{where[:60]}»")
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
    a = ap.parse_args()
    if a.src.resolve() == a.dst.resolve():
        raise SystemExit("OUT must differ from IN")
    doc = Document(a.src)
    removed = strip(doc)
    tmp = Path(tempfile.mkdtemp(prefix="mapshot_"))
    key = style_key()
    n = skipped = 0
    try:
        for par in ([] if a.strip_only else list(doc.paragraphs)):
            anchor = par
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
    print(f"{a.dst}: вставлено {n}, пропущено {skipped}, прибрано старих {removed}, "
          f"{a.dst.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
