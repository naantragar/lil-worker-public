"""The /report card for twin (owner, 09.12.2026) - the daily intercept report behind one confirmed press.

Every day the owner typed «делаем отчет на сегодня 8 декабря» right after 15:00. The card replaces the
typing, not the cycle: the green button sends that same sentence (with the year) into twin's live
session, and everything after it runs exactly as before. What the card adds is a gate:

  - the date is computed HERE, in Kyiv time, never by a model, and printed in full - weekday, day,
    month, YEAR - with the exact window, so a sleepy press on 31.12 or 29.02 shows what it means;
  - before the window closes (WINDOW_CUT from run.py, the one source of the hour) there is no launch
    button at all - the report on today does not exist until 15:00;
  - a report already built, finished or being built right now is named on the first line, and a
    running one cannot be launched twice from here.

Pure logic only (no Telegram) so it can be tested with any `now`; the handlers live in krevetka.py.
"""
from __future__ import annotations

import base64
import json
import re
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")
REPO = Path(__file__).resolve().parent.parent
RUN_PY = REPO / "tools" / "analytics2" / "run.py"
OUT_DIR = REPO / "knowledge" / "upstream" / "reports_out"

WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
              "сентября", "октября", "ноября", "декабря"]


def window_cut() -> time:
    """WINDOW_CUT from run.py - read, never copied, so the card cannot drift from the report."""
    try:
        m = re.search(r'^WINDOW_CUT\s*=\s*"(\d{1,2}):(\d{2})"', RUN_PY.read_text(encoding="utf-8"), re.M)
        if m:
            return time(int(m.group(1)), int(m.group(2)))
    except OSError:
        pass
    return time(15, 0)


def _active_report_job(day: date, jobs_dir: Path | None) -> str | None:
    """Label of an active durable job that belongs to this day's report cycle, if any."""
    if not jobs_dir or not jobs_dir.is_dir():
        return None
    marks = (day.isoformat(), day.strftime("%d.%m"))
    for d in jobs_dir.iterdir():
        try:
            if (d / "status").read_text().strip() not in ("queued", "running"):
                continue
            spec = json.loads((d / "spec.json").read_text())
            cmd = base64.b64decode(spec.get("cmd_b64", "")).decode("utf-8", "replace")
        except (OSError, ValueError):
            continue
        if ("analytics2/" in cmd or "upstream/report_" in cmd) and any(m in cmd for m in marks):
            return spec.get("label") or d.name
    return None


def _report_files(day: date, since: datetime) -> tuple[Path | None, datetime | None]:
    """(finished РЕР file or None, time the day's events were built or None).

    ZVIT_* names carry no year, so a file only counts if it was written after the window opened -
    otherwise next year's card would take last year's ZVIT_09.12 for today's report."""
    rer = OUT_DIR / f"РЕР_{day:%d.%m.%Y}.docx"
    events = OUT_DIR / f"ZVIT_{day:%d.%m}_events.json"
    built = None
    try:
        mt = events.stat().st_mtime
        if mt >= since.timestamp():
            built = datetime.fromtimestamp(mt, KYIV)
    except OSError:
        pass
    return (rer if rer.exists() else None), built


def state(now: datetime | None = None, jobs_dir: Path | None = None) -> dict:
    now = (now or datetime.now(KYIV)).astimezone(KYIV)
    day = now.date()
    cut = window_cut()
    # combine per calendar day, not end - 24 h: a DST day is 23 or 25 hours long
    start = datetime.combine(day - timedelta(days=1), cut, KYIV)
    end = datetime.combine(day, cut, KYIV)
    rer, built = _report_files(day, start)
    st = {"now": now, "day": day, "start": start, "end": end, "open": now < end,
          "running": _active_report_job(day, jobs_dir), "rer": rer, "built": built}
    if st["open"]:
        prev = day - timedelta(days=1)
        prev_rer, prev_built = _report_files(prev, datetime.combine(prev - timedelta(days=1), cut, KYIV))
        st["prev"] = {"day": prev, "rer": prev_rer, "built": prev_built}
    return st


def human_day(d: date) -> str:
    return f"{WEEKDAYS[d.weekday()]}, {d:%d.%m.%Y}"


def launch_text(d: date) -> str:
    """Exactly what the owner used to type, plus the year."""
    return f"делаем отчет на сегодня {d.day} {MONTHS_GEN[d.month - 1]} {d.year} ({d:%d.%m.%Y})"


def card(st: dict) -> tuple[str, str]:
    """(text, mode); mode: 'launch' = green+red, 'relaunch' = red + green «всё равно», 'close' = red only."""
    head = (f"📋 Отчёт на {human_day(st['day'])}\n"
            f"Окно: {st['start']:%d.%m.%Y %H:%M} → {st['end']:%d.%m.%Y %H:%M} (Киев)\n"
            f"Сейчас: {st['now']:%d.%m.%Y %H:%M}\n\n")
    if st["open"]:
        left = st["end"] - st["now"]
        h, m = divmod(int(left.total_seconds()) // 60, 60)
        wait = f"{h} ч {m} мин" if h else f"{m} мин"
        lines = [f"🕒 Окно ещё не закрыто - закроется в {st['end']:%H:%M}, через {wait}. "
                 f"Запуск будет доступен после {st['end']:%H:%M}."]
        p = st.get("prev")
        if p:
            if p["rer"]:
                lines.append(f"Отчёт на {p['day']:%d.%m.%Y} (вчера): готов.")
            elif p["built"]:
                lines.append(f"Отчёт на {p['day']:%d.%m.%Y} (вчера): строился, РЕР ещё нет.")
            else:
                lines.append(f"Отчёт на {p['day']:%d.%m.%Y} (вчера): не делался.")
        return head + "\n".join(lines), "close"
    if st["running"]:
        return head + f"⏳ Отчёт на эту дату сейчас строится ({st['running']}). Второй запуск не нужен.", "close"
    if st["rer"]:
        return head + f"✅ Отчёт на эту дату уже готов: {st['rer'].name}.", "relaunch"
    if st["built"]:
        return (head + f"⚠️ Отчёт на эту дату уже строился сегодня в {st['built']:%H:%M} "
                "(РЕР ещё нет - цикл не дошёл до конца)."), "relaunch"
    return head + "Отчёт на эту дату ещё не делался - можно запускать.", "launch"
