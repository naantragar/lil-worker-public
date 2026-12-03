#!/usr/bin/env python3
"""Everything said during one day's report cycle, in one place - so open questions are not lost.

Owner, 03.12.2026: a report cycle is a long run of messages (the run, the A/B check, the audit, the
cleanup, the POW check, the footer), and along the way I leave him questions - «оставить этот
позывной или нет», «решение за тобой», «стоит посмотреть, кто такой Рябов». He misses some of them
in the flood. The final message of the cycle (the one that carries the РЕР file) must raise them
again, with how much each one matters.

Why a transcript reader and not a list I fill in as I go: the cycle is not one conversation.
The wake reports run in an ISOLATED session (krevetka.py `_wake_report`) and never reach the live
chat - on 02.12 the question about ПСИХ in the «шторм» header was asked there and nowhere else. The
live session itself gets compacted mid-cycle (02.12, 13:16) and may be reset with /new. A list that
depends on me remembering to write to it would miss exactly those. The transcripts have all of it.

    python3 tools/upstream/report_questions.py 02.12 [--since 14:50] [--full]

Prints, for the instance it runs in ($LIL_WORKER_INSTANCE, set by the bot):
  * КАНДИДАТИ - every paragraph of mine that looks like a question or a choice left to the owner,
    with time and step. A filter, not a verdict: the model reading this decides what is a real
    open question, and drops what the owner already answered;
  * ХРОНОЛОГІЯ - the owner's own messages in full (his answers close questions) and every reply of
    mine, in order, with automatic prompts reduced to one line (--full prints my replies uncut).

Model-free and read-only. Which sessions belong to this instance is decided by the reply marker
from bot/instances/<name>/prompt.md («🧬 близнец» opens every reply of `twin`); the main bot has
no marker, so for it a session counts when none of its replies opens with «🧬».
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[2]
BOT = REPO / "bot"
PROJECTS = Path("/root/.claude/projects/-home-takopi-b-lil-worker")
KYIV = ZoneInfo("Europe/Kyiv")

WAKE_HEAD = "[АВТОНОМНОЕ ПРОБУЖДЕНИЕ"
# A question, or a decision handed to the owner. Wide on purpose: a false candidate costs one
# line the reader skips, a missed one is the very thing this tool exists to prevent.
ASK_RE = re.compile(
    r"\?|реш(ение|ать|и) за тоб|на тво(й|ё|е) (выбор|решение|усмотрение)|тво(й|ё) (выбор|решение|слово)"
    r"|если (хочешь|скажешь|решишь|поставишь)|если в `?/roles|стоит (посмотреть|проверить|спросить|уточнить)"
    r"|предлагаю|предложени|жду (тебя|твоего|ответа|решения)|спрош|уточн(и|ить)|оставить или"
    r"|оставил в списке|на твой|ты решишь|нужен твой|❌|✅|сомнени|не уверен", re.I)


def instance() -> str:
    return os.environ.get("LIL_WORKER_INSTANCE", "").strip() or "lil_worker"


def data_dir(inst: str) -> Path:
    return BOT if inst == "lil_worker" else BOT / "instances" / inst


def marker(inst: str) -> str | None:
    p = BOT / "instances" / inst / "prompt.md"
    if inst == "lil_worker" or not p.exists():
        return None
    m = re.search(r"```\s*\n\s*(🧬[^\n]*?)\s*\n```", p.read_text())
    return m.group(1).strip() if m else None


def opens_with(text: str, mark: str) -> bool:
    first = text.lstrip().split("\n", 1)[0].strip()
    return first == mark


def parse_day(s: str) -> datetime:
    if s.count(".") == 2:
        return datetime.strptime(s, "%d.%m.%Y")
    d = datetime.strptime(s, "%d.%m").replace(year=datetime.now().year)
    return d.replace(year=d.year - 1) if d > datetime.now() + timedelta(days=2) else d


def cycle_jobs(inst: str, day: datetime) -> list[dict]:
    """This instance's jobs that belong to the day's report cycle, oldest first."""
    alts = f"{day:%Y-%m-%d}|" + re.escape(f"{day:%d.%m}") + r"(?:\." + f"{day:%Y})?"
    day_re = re.compile(r"(?<![\d.])(?:" + alts + r")(?![\d.])")
    out = []
    for spec in (data_dir(inst) / "jobs").glob("*/spec.json"):
        try:
            s = json.loads(spec.read_text())
            cmd = base64.b64decode(s.get("cmd_b64", "")).decode(errors="replace")
        except Exception:
            continue
        if not re.search(r"analytics2/run\.py|report_(audit|cleanup|pow)\.py|after_footer\.sh", cmd):
            continue
        if day_re.search(cmd):
            s["_cmd"] = cmd
            out.append(s)
    return sorted(out, key=lambda s: s.get("created", ""))


def followups() -> list[tuple[str, str]]:
    try:
        reg = json.loads((REPO / "tools/hooks/durable_commands.json").read_text())
    except Exception:
        return []
    return [(c["followup"].strip()[:60], c.get("label", "?")) for c in reg.get("commands", [])
            if isinstance(c.get("followup"), str) and c["followup"].strip()]


def texts(content) -> list[str]:
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
    return []


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("day", help="report day, DD.MM or DD.MM.YYYY")
    ap.add_argument("--since", help="start of the cycle, HH:MM Kyiv on the report day "
                                    "(default: 15 min before this instance's first job for the day)")
    ap.add_argument("--full", action="store_true", help="print my replies uncut in the chronology")
    a = ap.parse_args()

    inst, day = instance(), parse_day(a.day)
    mark = marker(inst)
    jobs = cycle_jobs(inst, day)
    if a.since:
        hh, mm = map(int, a.since.split(":"))
        start = day.replace(hour=hh, minute=mm, tzinfo=KYIV)
    elif jobs:
        start = datetime.strptime(jobs[0]["created"], "%Y-%m-%dT%H:%M:%S%z") - timedelta(minutes=15)
    else:
        start = datetime.now(KYIV) - timedelta(hours=6)
        print(f"(задач циклу {day:%d.%m} у {inst} не знайшов - беру останні 6 годин)")
    start_utc = start.astimezone(timezone.utc)
    # The cycle ends where the next day's report run begins (else a past day would swallow it).
    end_utc = datetime.now(timezone.utc)
    for spec in (data_dir(inst) / "jobs").glob("*/spec.json"):
        try:
            s = json.loads(spec.read_text())
            cmd = base64.b64decode(s.get("cmd_b64", "")).decode(errors="replace")
            t = datetime.strptime(s["created"], "%Y-%m-%dT%H:%M:%S%z").astimezone(timezone.utc)
        except Exception:
            continue
        # only the NEXT day's report ends this cycle - a re-run of an earlier day, or an odd
        # --from/--to window, launched mid-cycle must not cut today's questions short
        m = re.search(r"analytics2/run\.py\s+--day\s+(\d{4}-\d{2}-\d{2})", cmd)
        if (m and "--render-only" not in cmd and t > start_utc
                and m.group(1) > f"{day:%Y-%m-%d}"):
            end_utc = min(end_utc, t - timedelta(minutes=15))
    fu = followups()

    events = []   # (ts, session, kind, text)
    for f in PROJECTS.glob("*.jsonl"):
        if datetime.fromtimestamp(f.stat().st_mtime, timezone.utc) < start_utc:
            continue
        rows, mine = [], False
        for line in f.open(errors="replace"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("isSidechain") or d.get("isCompactSummary") or d.get("isMeta"):
                continue
            ts = d.get("timestamp", "")
            try:
                t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            except ValueError:
                continue
            if t < start_utc or t > end_utc:
                continue
            m = d.get("message") or {}
            role = m.get("role")
            for tx in texts(m.get("content")):
                tx = tx.strip()
                if not tx or tx.startswith("<"):        # command/system wrappers
                    continue
                if role == "assistant":
                    if mark is not None and opens_with(tx, mark):
                        mine = True
                    rows.append((t, "me", tx))
                elif role == "user":
                    rows.append((t, "user", tx))
        replies = [x for _, k, x in rows if k == "me"]
        if mark is None:
            mine = bool(replies) and not any(x.lstrip().startswith("🧬") for x in replies)
        # A bot session of the cycle always carries a wake report or a job follow-up. The model
        # calls the passes make themselves (report_audit asks per line «Ти перевіряєш ОДИН
        # рядок…») also land in this directory and carry neither - for the main bot, which has
        # no marker to tell them apart, that was 650 «replies» and 1.4 MB for one day.
        driven = any(k == "user" and (x.startswith(WAKE_HEAD) or any(x.startswith(p) for p, _ in fu))
                     for _, k, x in rows)
        if not (mine and driven):
            continue
        wake = any(k == "user" and x.startswith(WAKE_HEAD) for _, k, x in rows)
        for t, k, x in rows:
            if k == "me":
                events.append((t, "Я (доклад задачі)" if wake else "Я", x))
            elif x.startswith(WAKE_HEAD):
                lab = re.search(r"Метка: ([^\n]+)", x)
                events.append((t, "доклад задачі", lab.group(1) if lab else "?"))
            elif x.startswith("This session is being continued"):
                continue
            else:
                hit = next((lab for pre, lab in fu if x.startswith(pre)), None)
                events.append((t, "автозапит" if hit else "ВЛАСНИК", hit or x))
    events.sort(key=lambda e: e[0])

    def hm(t):
        return t.astimezone(KYIV).strftime("%H:%M")

    # the step a reply belongs to = the last automatic prompt / wake label before it
    step, cands = "початок", []
    for t, who, x in events:
        if who in ("автозапит", "доклад задачі"):
            step = x
            continue
        if who.startswith("Я"):
            for para in re.split(r"\n\s*\n|\n(?=\s*[-•*] )", x):
                p = para.strip()
                if p and ASK_RE.search(p) and not p.startswith("🧬"):
                    cands.append((t, step, who, p))

    print(f"Цикл звіту {day:%d.%m} · інстанс {inst} · з {start:%d.%m %H:%M} (Київ) · "
          f"задач циклу: {len(jobs)} · реплік: {len(events)}\n")
    print("=== КАНДИДАТИ (абзаци-питання або вибір, залишений власнику) ===")
    if not cands:
        print("(жодного)")
    for t, st, who, p in cands:
        print(f"\n[{hm(t)} · {st}{' · ізольований доклад' if who != 'Я' else ''}]\n{p}")
    print("\n=== ХРОНОЛОГІЯ ===")
    for t, who, x in events:
        if who in ("автозапит", "доклад задачі"):
            print(f"\n[{hm(t)}] {who}: {x}")
        elif who == "ВЛАСНИК":
            print(f"\n[{hm(t)}] ВЛАСНИК: {x}")
        else:
            body = x if a.full or len(x) <= 700 else x[:700] + " …"
            print(f"\n[{hm(t)}] {who}:\n{body}")


if __name__ == "__main__":
    main()
