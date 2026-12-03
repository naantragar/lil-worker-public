#!/usr/bin/env python3
"""The last step of the daily report: put a footer on the finished body and build РЕР_DD.MM.YYYY.docx.

Owner, 03.12.2026: the footer must not wait for him to say «делай подвал сам». Once the last pass
of the cycle is done the report is finished with a footer of our own; if he later sends the real
one, it goes in INSTEAD of ours. This tool is that one step, so the choice of footer, the paste and
the checks cannot drift apart between the automatic run and a hand-sent footer.

    python3 tools/analytics2/finish_report.py 02.12                  # automatic: pick the footer
    python3 tools/analytics2/finish_report.py 02.12 --footer F.docx  # the owner sent a footer
    python3 tools/analytics2/finish_report.py --footer F.docx        # day read from the footer
    python3 tools/analytics2/finish_report.py 02.12 --status         # which footer is in РЕР now

Which footer goes in, in this order:
  1. --footer PATH - the file the owner just sent. It must look like a real footer, and the day it
     covers (its filename `DD.MM.docx`, its period line «… по DD.MM.YYYY …») must agree with the
     report day, otherwise nothing is written;
  2. a real footer for that day: the newest of those in .inbox named by the day and the one the
     state file recorded (any name). If the state says real and its file is gone, nothing is
     written - ours never silently takes the place of his;
  3. our own, reports_out/FOOTER_GEN_DD.MM.docx - REUSED if it exists, so the numbers and the
     random 15:MM:SS do not change every time the report is rebuilt after a fix; made by
     make_footer.py otherwise (--regen forces a new one).

A real footer always outranks ours, and ours never replaces a real one: once the owner has sent
the footer for a day, an automatic rebuild keeps his.

What is checked before РЕР is replaced (a failed check leaves the old РЕР untouched):
  * ZVIT_DD.MM.docx is not older than ZVIT_DD.MM_events.json - an edit to the events that was never
    re-rendered would otherwise ship the previous text (--allow-stale for a day whose events carry
    only a `_postfactum` note: a shipped report is never re-rendered);
  * attach_footer.py's own check: the report body came through unchanged;
  * read back: the РЕР 0501 row of the result carries exactly the four numbers of the footer used,
    its period line is that footer's, and the `---` marker is gone.

The choice is written to reports_out/FOOTER_STATE_DD.MM.json (mode, footer file, numbers, period),
so «какой подвал сейчас в отчёте» is a lookup, not a guess.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from make_footer import INBOX, OUT, PERIOD_RE, T_RE, real_footers  # noqa: E402

PERIOD_END_RE = re.compile(r"по (\d{2})\.(\d{2})\.(\d{4})")


def parse_day(s: str) -> datetime:
    if s.count(".") == 2:
        return datetime.strptime(s, "%d.%m.%Y")
    d = datetime.strptime(s, "%d.%m").replace(year=datetime.now().year)
    # a report for late December finished in early January belongs to the previous year
    return d.replace(year=d.year - 1) if d > datetime.now() + timedelta(days=2) else d


def footer_facts(path: Path) -> dict:
    """What a footer file says: is it a footer at all, its РЕР 0501 numbers, its period line."""
    try:
        x = zipfile.ZipFile(path).read("word/document.xml").decode("utf-8")
    except (zipfile.BadZipFile, KeyError, OSError) as e:
        return {"ok": False, "why": f"не читається як docx ({e})"}
    texts = [m.group(2) for m in T_RE.finditer(x)]
    full = "".join(texts)
    if "РОЗВІДУВАЛЬНЕ ЗВЕДЕННЯ" not in full or "Статистика функціонування" not in full:
        return {"ok": False, "why": "це не підвал (нема «РОЗВІДУВАЛЬНЕ ЗВЕДЕННЯ» / «Статистика функціонування»)"}
    nums = None
    for i, t in enumerate(texts):
        if t.strip().startswith("РЕР 0501"):
            nums = [int(v) for v in texts[i + 1:i + 12] if v.strip().isdigit()][:4]
            break
    period = PERIOD_RE.search(full)
    days = set()
    m = re.search(r"(?:^|_)(\d{2})\.(\d{2})\.docx$", path.name)
    if m:
        days.add((int(m.group(1)), int(m.group(2))))
    if period and (e := PERIOD_END_RE.search(period.group(0))):
        days.add((int(e.group(1)), int(e.group(2))))
    return {"ok": bool(nums and len(nums) == 4), "why": "" if nums and len(nums) == 4 else
            "не знайшов рядок РЕР 0501 з чотирма числами", "numbers": nums,
            "period": period.group(0) if period else None, "days": sorted(days)}


def rep_facts(path: Path) -> dict:
    x = zipfile.ZipFile(path).read("word/document.xml").decode("utf-8")
    texts = [m.group(2) for m in T_RE.finditer(x)]
    nums = None
    for i, t in enumerate(texts):
        if t.strip().startswith("РЕР 0501"):
            nums = [int(v) for v in texts[i + 1:i + 12] if v.strip().isdigit()][:4]
            break
    full = "".join(texts)
    period = PERIOD_RE.search(full)
    return {"numbers": nums, "period": period.group(0) if period else None,
            "marker_left": any(t.strip() == "---" for t in texts)}


MAPSHOT = HERE.parent / "upstream" / "mapshot"


def sync_map_snapshots(docx: Path) -> str:
    """Re-sync the satellite pictures with the text of the РЕР being built (owner, 03.12.2026).

    The ZVIT already carries them, but a report is often edited after it was built; this makes the
    РЕР match its own text whatever happened in between: a new coordinate gets its picture, a removed
    line loses it. It never changes the text and never blocks a РЕР - on any trouble the РЕР goes
    without pictures rather than with wrong ones. Spec: knowledge/upstream/report-map-snapshots.md
    """
    py = MAPSHOT / ".venv" / "bin" / "python"
    if not py.exists():
        return "знімки: нема tools/upstream/mapshot/.venv - без змін"
    try:
        r = subprocess.run([str(py), str(MAPSHOT / "add_maps.py"), str(docx)],
                           capture_output=True, text=True, timeout=900)
        return (r.stderr + r.stdout).strip()
    except Exception as e:                      # noqa: BLE001 — a picture must never cost a РЕР
        return f"знімки НЕ синхронізовано: {e!r}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("day", nargs="?", help="report day, DD.MM or DD.MM.YYYY")
    ap.add_argument("--footer", help="a footer the owner sent - it goes in instead of ours")
    ap.add_argument("--regen", action="store_true", help="make our own footer anew (new numbers)")
    ap.add_argument("--allow-stale", action="store_true",
                    help="build even if the events were edited after the last render")
    ap.add_argument("--status", action="store_true", help="only say which footer is in РЕР now")
    ap.add_argument("--force", action="store_true",
                    help="rebuild a РЕР that has no state record (built before 03.12.2026)")
    ap.add_argument("--any-day", action="store_true",
                    help="accept a --footer whose day cannot be read from its name or period line")
    a = ap.parse_args()

    sent = Path(a.footer) if a.footer else None
    sent_facts = footer_facts(sent) if sent else None
    if sent and not sent_facts["ok"]:
        sys.exit(f"{sent.name}: {sent_facts['why']} - нічого не змінено")

    if a.day:
        day = parse_day(a.day)
    elif sent_facts and len(sent_facts["days"]) == 1:
        dd, mm = sent_facts["days"][0]
        day = parse_day(f"{dd:02d}.{mm:02d}")
    else:
        sys.exit("не можу визначити день звіту: вкажи його явно (DD.MM)"
                 + (f"; підвал називає дні {sent_facts['days']}" if sent_facts else ""))

    zvit = OUT / f"ZVIT_{day:%d.%m}.docx"
    events = OUT / f"ZVIT_{day:%d.%m}_events.json"
    rep = OUT / f"РЕР_{day:%d.%m.%Y}.docx"
    gen = OUT / f"FOOTER_GEN_{day:%d.%m}.docx"
    state_path = OUT / f"FOOTER_STATE_{day:%d.%m}.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else None

    if a.status:
        if not rep.exists():
            print(f"{rep.name} ще не зібрано")
        elif state:
            print(f"{rep.name}: підвал {'СПРАВЖНІЙ (від власника)' if state['mode'] == 'real' else 'НАШ (зроблений сам)'}"
                  f" - {state['footer']}\nРЕР 0501 | {' | '.join(map(str, state['numbers']))}\n{state['period']}\n"
                  f"зібрано {state['built']}")
        else:
            print(f"{rep.name} є, але запису про підвал нема (зібрано до 03.12.2026 або вручну)")
        return

    if not zvit.exists():
        sys.exit(f"нема {zvit.name} - звіту на {day:%d.%m} ще нема, підвал нема куди ставити")
    if events.exists() and events.stat().st_mtime > zvit.stat().st_mtime + 2 and not a.allow_stale:
        sys.exit(f"{events.name} правили після останньої збірки {zvit.name} - спершу "
                 f"run.py --day {day:%Y-%m-%d} --render-only, інакше в РЕР піде старий текст")

    # --- which footer -------------------------------------------------------------------------
    if sent:
        sent = sent.resolve()   # the state must point at it from any working directory
        if sent.name.startswith("FOOTER_GEN_"):
            sys.exit(f"{sent.name} - це наш власний підвал, а --footer тільки для підвалу власника; "
                     "наш ставиться без --footer")
        if not sent_facts["days"] and not a.any_day:
            sys.exit(f"не бачу, про який день підвал {sent.name} (ні в імені файла, ні в рядку "
                     "періоду) - не вставляю; якщо він точно на цей день: --any-day")
        if sent_facts["days"] and (day.day, day.month) not in sent_facts["days"]:
            sys.exit(f"підвал {sent.name} про {sent_facts['days']}, а звіт на {day:%d.%m} - "
                     "не вставляю, перевір, який це день")
        if len(sent_facts["days"]) > 1:
            print(f"увага: ім'я файла і рядок періоду називають різні дні {sent_facts['days']}; "
                  "вставляю, бо один з них збігається зі звітом, текст підвалу не чіпаю")
        mode, footer = "real", sent
    else:
        # A РЕР built before this tool existed (no state file) is a document already handed over,
        # often with HIS footer under a name we cannot find any more (10.09, 12.09). An automatic
        # rebuild must never put ours over it - shipped reports stay as shipped.
        if rep.exists() and not state and not a.force:
            sys.exit(f"{rep.name} уже є, а запису, який підвал у ньому, нема (зібрано до 03.12.2026 "
                     "або вручну) - автоматично не перезбираю; підвал власника: --footer <файл>, "
                     "свідомо перезібрати: --force")
        # Real footers known for this day: the one the state recorded (any name - «Підвал
        # 02.12.docx» - that the .inbox glob never sees) and the .inbox files named by the day. The
        # recorded one stays unless a file ARRIVED after it was chosen: a later correction wins, but
        # an explicit «use the first one» (--footer A while B sits in .inbox) is not undone.
        inbox = [p.resolve() for d, p, _ in real_footers()
                 if (d.day, d.month, d.year) == (day.day, day.month, day.year)]
        footer = None
        if state and state.get("mode") == "real":
            sp = Path(state["footer"])
            if not sp.exists():
                sys.exit(f"у звіті стоїть підвал власника {sp}, а файла більше нема - наш на його "
                         "місце не ставлю; поверни файл або дай його через --footer")
            chosen_at = datetime.fromisoformat(state["built"]).timestamp()
            newer = [p for p in inbox if p != sp.resolve() and p.stat().st_mtime > chosen_at]
            footer = max(newer, key=lambda p: p.stat().st_mtime) if newer else sp.resolve()
        elif inbox:
            footer = max(inbox, key=lambda p: p.stat().st_mtime)
        if footer:
            mode = "real"
        else:
            mode, footer = "generated", gen
            if a.regen or not gen.exists():
                r = subprocess.run([sys.executable, str(HERE / "make_footer.py"), "--day",
                                    f"{day:%d.%m.%Y}", "--out", str(gen)],
                                   capture_output=True, text=True)
                print(r.stdout.strip())
                if r.returncode != 0:
                    sys.exit(f"make_footer не зміг: {r.stderr.strip() or r.stdout.strip()}")
            else:
                print(f"беру вже зроблений {gen.name} (цифри не перекидаю; --regen - зробити заново)")

    want = footer_facts(footer)
    if not want["ok"]:
        sys.exit(f"{footer.name}: {want['why']} - нічого не змінено")

    # --- paste into a temp file, check, then replace ----------------------------------------
    tmp = rep.with_name(rep.stem + ".building.docx")
    r = subprocess.run([sys.executable, str(HERE / "attach_footer.py"), str(zvit), str(footer),
                        "-o", str(tmp)], capture_output=True, text=True)
    if r.returncode != 0:
        tmp.unlink(missing_ok=True)
        sys.exit(f"вклеювання не пройшло: {(r.stderr or r.stdout).strip()} - РЕР не змінено")
    maps = sync_map_snapshots(tmp)
    got = rep_facts(tmp)
    problems = []
    if got["numbers"] != want["numbers"]:
        problems.append(f"РЕР 0501 у зібраному {got['numbers']}, а в підвалі {want['numbers']}")
    if got["period"] != want["period"]:
        problems.append(f"рядок періоду «{got['period']}» замість «{want['period']}»")
    if got["marker_left"]:
        problems.append("рядок --- лишився")
    if problems:
        tmp.unlink(missing_ok=True)
        sys.exit("перевірка не пройшла: " + "; ".join(problems) + " - РЕР не змінено")

    before = state["mode"] if state else None
    tmp.replace(rep)
    new_state = {"day": f"{day:%d.%m.%Y}", "mode": mode, "footer": str(footer.resolve()),
                 "numbers": want["numbers"], "period": want["period"], "rep": str(rep),
                 "built": datetime.now().astimezone().isoformat(timespec="seconds"),
                 "history": (state.get("history", []) if state else [])
                 + ([{"mode": state["mode"], "footer": state["footer"], "numbers": state["numbers"],
                      "built": state["built"]}]
                    if state and state["footer"] != str(footer.resolve()) else [])}
    state_path.write_text(json.dumps(new_state, ensure_ascii=False, indent=1))

    kind = "СПРАВЖНІЙ (від власника)" if mode == "real" else "НАШ (зроблений сам)"
    swap = ""
    if before == "generated" and mode == "real":
        old = state["numbers"]
        swap = f"\nзамінив наш підвал {' / '.join(map(str, old))} на справжній"
    print(f"{rep}  ({rep.stat().st_size / 1024:.0f} КБ)\nпідвал: {kind} - {footer.name}\n"
          f"РЕР 0501 | {' | '.join(map(str, want['numbers']))}\n{want['period']}{swap}"
          + (f"\n{maps}" if maps else ""))


if __name__ == "__main__":
    main()
