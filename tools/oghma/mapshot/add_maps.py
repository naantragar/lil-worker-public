#!/usr/bin/env python3
"""Make the satellite snapshots in a report docx match its CURRENT text, in place.

    tools/upstream/mapshot/.venv/bin/python tools/upstream/mapshot/add_maps.py ZVIT_DD.MM.docx|РЕР_….docx

A SYNC, not an add (owner, 03.12.2026: a report is often changed after it was built, footer
included): our old pictures (tagged "mapshot:<MGRS>") are removed and the set is rebuilt from the
text as it is now. A new coordinate gets its picture, a changed one gets the right one, a deleted
line takes its picture with it. Run twice = the same pictures in the same places (cached; the zip
bytes may differ in an internal image name). Coordinate pictures and belt pictures (config "belts")
are synced together; if the belt step fails in any way, the sync is redone with coordinates only.

Called by tools/analytics2/run.py after it writes ZVIT_DD.MM.docx and by finish_report.py on the
РЕР it builds, so every rebuild re-syncs. Spec: knowledge/upstream/report-map-snapshots.md.

Guarantees, in this order of priority:
  1. the report TEXT is never changed (every w:t compared before the swap);
  2. never a WRONG picture: the result is audited (check_maps invariant) before it replaces the
     file; if the audit fails, the report goes out with NO pictures of ours rather than wrong ones;
  3. pictures where there is imagery; a point outside the imagery is listed, not drawn.
Off switch tools/upstream/mapshot/config.json {"enabled": false} -> our pictures are removed, none
drawn. Any failure -> loud message on stderr, exit 0 (a picture never costs a report).
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CONFIG = HERE / "config.json"
T_RE = re.compile(r"<w:t[^>]*>([^<]*)</w:t>")


def words(p: Path) -> list[str]:
    return T_RE.findall(zipfile.ZipFile(p).read("word/document.xml").decode("utf-8"))


def has_ours(p: Path) -> bool:
    return 'descr="mapshot:' in zipfile.ZipFile(p).read("word/document.xml").decode("utf-8")


def normalise(p: Path) -> None:
    """Rewrite the zip the way text_to_docx does: fixed date, deflate, then zeroed attributes."""
    with zipfile.ZipFile(p) as z:
        parts = [(n, z.read(n)) for n in z.namelist()]
    tmp = p.with_suffix(".norm.docx")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in parts:
            zi = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.create_system = 0
            z.writestr(zi, data)
    shutil.move(tmp, p)
    sys.path.insert(0, str(ROOT / "tools"))
    from text_to_docx import _scrub_attrs
    _scrub_attrs(p)


def report_day(name: str):
    """The report day from the file name (belt pictures v2 read that day's source intercepts)."""
    m = re.search(r"(?:ZVIT|РЕР)_(\d\d\.\d\d)", name)
    return m.group(1) if m else None


def belts_on() -> bool:
    try:
        return bool(json.loads(CONFIG.read_text()).get("belts", True)) if CONFIG.exists() else True
    except ValueError:
        return True


def run_sync(doc: Path, out: Path, strip_only: bool, belts: bool):
    cmd = [sys.executable, str(HERE / "insert_shots.py"), str(doc), str(out)]
    if not belts:
        cmd.append("--no-belts")
    r = subprocess.run(cmd + (["--strip-only"] if strip_only else []),
                       capture_output=True, text=True, timeout=600)
    for line in r.stderr.splitlines():          # skipped coordinates / belts are worth seeing in the run log
        if line.startswith("ПРОПУЩЕНО"):
            print(f"знімки: {line}", file=sys.stderr)
    ok = r.returncode == 0 and out.exists()
    return ok, (r.stdout.strip().split(": ", 1)[-1] if ok else (r.stderr or r.stdout).strip()[-300:])


def place(doc: Path, work: Path, strip_only: bool) -> str | None:
    """Build the synced copy in WORK and audit it. Returns the copy's summary, or None."""
    sys.path.insert(0, str(HERE))
    from docx import Document
    from insert_shots import audit
    out = work / doc.name
    belts = belts_on()                          # read ONCE: sync and audit must agree on it

    def attempt(belts):
        try:
            ok, info = run_sync(doc, out, strip_only, belts)
            if ok and words(out) != words(doc):
                ok, info = False, "текст звіту змінився б"
            if ok and not strip_only:
                problems, _ = audit(Document(out), belts, report_day(doc.name))
                if problems:
                    ok, info = False, "перевірка не пройшла: " + "; ".join(problems[:3])
        except Exception as e:  # noqa: BLE001 - incl. a timeout: falls through to the fallbacks below
            ok, info = False, repr(e)
        return ok, info

    ok, info = attempt(belts)
    if ok:
        return info
    print(f"знімки НЕ синхронізовано: {info}", file=sys.stderr)
    if belts and not strip_only:
        # The belt step must never cost the coordinate pictures: try again with coordinates only.
        ok, info = attempt(False)
        if ok:
            print("знімки: посадки цього разу пропущено, координати на місці", file=sys.stderr)
            return info
        print(f"знімки НЕ синхронізовано і без посадок: {info}", file=sys.stderr)
    if strip_only or not has_ours(doc):
        return None                             # nothing of ours in it: nothing can be stale
    # Our old pictures may no longer match the text: better none than wrong ones.
    ok, info2 = run_sync(doc, out, True, False)
    if ok and words(out) == words(doc):
        print("знімки: старі прибрано, звіт піде БЕЗ знімків (краще жодного, ніж невірний)",
              file=sys.stderr)
        return "без знімків (" + info2 + ")"
    print("УВАГА: старі знімки прибрати не вдалося - вони можуть не відповідати тексту; "
          "перевір: tools/upstream/mapshot/check_maps.py", file=sys.stderr)
    return None


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    doc = Path(sys.argv[1]).resolve()
    try:
        cfg = json.loads(CONFIG.read_text()) if CONFIG.exists() else {"enabled": True}
    except ValueError:
        cfg = {"enabled": True}
    strip_only = not cfg.get("enabled", True)
    if strip_only and not has_ours(doc):
        print("знімки: вимкнено (tools/upstream/mapshot/config.json)")
        return
    before = (doc.stat().st_mtime_ns, doc.stat().st_size)
    work = Path(tempfile.mkdtemp(prefix=".add_maps_", dir=doc.parent))  # same disk: atomic rename
    try:
        info = place(doc, work, strip_only)
        if info is None:
            return
        out = work / doc.name
        normalise(out)
        # Another render of the same day may have rewritten the report while we drew: our copy then
        # holds the OLD text and must not land on top of the new one.
        if (doc.stat().st_mtime_ns, doc.stat().st_size) != before:
            print("знімки НЕ синхронізовано: звіт перезаписали, поки малювались знімки - звіт без "
                  "змін; запусти add_maps ще раз", file=sys.stderr)
            return
        shutil.move(out, doc)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if info.startswith("без знімків"):
        print(f"знімки: {info}; УВАГА - у звіті координати без знімків, див. повідомлення вище")
    else:
        print(f"знімки: {info}" + ("" if strip_only else "; перевірено - збігаються з текстом"))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 - a picture must never cost a report
        print(f"знімки НЕ вставлено: {e!r} - звіт без змін", file=sys.stderr)
