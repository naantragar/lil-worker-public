#!/usr/bin/env python3
"""Second Mind reminders + morning digest (owner's notebook bot, 08.12.2026).

The notebook door adds reminders through the `sm-remind` symlink; a root cron job runs `tick`
every minute and delivers through the notebook bot's own token. Data lives in the notebook
folder, never in this repo. All times are Kyiv (the server's own zone).

    sm-remind add --at "2026-12-12 10:00" --text "..." [--note "Люди/Оля.md"] [--every year|month|week|day]
    sm-remind list [--all]          # pending (or everything)
    sm-remind cancel <id>
    sm-remind agenda [--days 7]     # what the digest would say, for "что у меня на неделе"
    sm-remind tick                  # cron: send due reminders, digest, birthdays
    sm-remind tick --dry            # print what would be sent, send nothing
"""
import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import sys
import urllib.parse
import urllib.request

VAULT = os.environ.get("SECOND_MIND_VAULT", "~/second_mind")
SYS = os.path.join(VAULT, ".system")
DB = os.path.join(SYS, "reminders.db")
CONFIG = os.path.join(SYS, "config.json")
PEOPLE = os.path.join(VAULT, "Люди")
INSTANCE_ENV = "~/lil_worker/bot/instances/secondmind/instance.env"
MAIN_ENV = "~/lil_worker/bot/.env"

DEFAULT_CONFIG = {
    # The owner wants a daily digest but has not picked the hour yet (08.12.2026) - 09:00 until he does.
    "digest": {"enabled": True, "time": "09:00", "days": 7},
    # Birthdays from Люди/*.md frontmatter `birthday: DD.MM[.YYYY]`: how many days ahead to warn.
    "birthday_lead_days": [1, 0],
    # A reminder that comes due while the server is down is still sent, up to this late.
    "catch_up_hours": 48,
}


def now():
    return dt.datetime.now().replace(second=0, microsecond=0)


def config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        with open(CONFIG) as fh:
            user = json.load(fh)
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    except (OSError, ValueError):
        pass
    return cfg


def db():
    os.makedirs(SYS, exist_ok=True)
    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS reminders (
        id INTEGER PRIMARY KEY, due TEXT NOT NULL, text TEXT NOT NULL, note TEXT,
        every TEXT, status TEXT NOT NULL DEFAULT 'pending', created TEXT NOT NULL, sent_at TEXT)""")
    con.execute("CREATE TABLE IF NOT EXISTS sent_marks (key TEXT PRIMARY KEY, at TEXT NOT NULL)")
    return con


def parse_when(s):
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            d = dt.datetime.strptime(s.strip(), fmt)
            return d.replace(hour=9, minute=0) if fmt == "%Y-%m-%d" else d
        except ValueError:
            pass
    raise SystemExit(f"cannot read the time {s!r}: use 'YYYY-MM-DD HH:MM' (Kyiv)")


def advance(d, every):
    if every == "day":
        return d + dt.timedelta(days=1)
    if every == "week":
        return d + dt.timedelta(weeks=1)
    if every == "month":
        y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
        day = min(d.day, [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28,
                          31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1])
        return d.replace(year=y, month=m, day=day)
    if every == "year":
        try:
            return d.replace(year=d.year + 1)
        except ValueError:          # 29 Feb
            return d.replace(year=d.year + 1, day=28)
    return None


# --------------------------------------------------------------------------- birthdays

FRONT_RE = re.compile(r"^---\s*\n(.*?)\n---", re.S)
BDAY_RE = re.compile(r"^\s*(birthday|день_рождения|др)\s*:\s*[\"']?(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?",
                     re.M | re.I)
# The notes ask for ДД.ММ[.ГГГГ], but a model may still write ISO - a silently missed birthday is the
# one failure nobody would notice, so ISO is read too.
BDAY_ISO_RE = re.compile(r"^\s*(birthday|день_рождения|др)\s*:\s*[\"']?(\d{4})-(\d{1,2})-(\d{1,2})",
                         re.M | re.I)


def birthdays():
    """[(name, day, month, year|None, relpath)] from Люди/*.md frontmatter."""
    out = []
    if not os.path.isdir(PEOPLE):
        return out
    for fn in sorted(os.listdir(PEOPLE)):
        if not fn.endswith(".md"):
            continue
        try:
            with open(os.path.join(PEOPLE, fn), encoding="utf-8") as fh:
                text = fh.read(4000)
        except OSError:
            continue
        fm = FRONT_RE.match(text)
        m = BDAY_RE.search(fm.group(1)) if fm else None
        iso = BDAY_ISO_RE.search(fm.group(1)) if fm and not m else None
        if m:
            out.append((fn[:-3], int(m.group(2)), int(m.group(3)),
                        int(m.group(4)) if m.group(4) else None, f"Люди/{fn}"))
        elif iso:
            out.append((fn[:-3], int(iso.group(4)), int(iso.group(3)), int(iso.group(2)), f"Люди/{fn}"))
    return out


def next_birthday(day, month, today):
    for y in (today.year, today.year + 1):
        try:
            d = dt.date(y, month, day)
        except ValueError:          # 29.02 in a non-leap year
            d = dt.date(y, 2, 28)
        if d >= today:
            return d
    return None


# --------------------------------------------------------------------------- telegram

def _env_value(path, key):
    try:
        with open(path) as fh:
            for line in fh:
                if line.startswith(key + "="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return None


def send(text):
    token = _env_value(INSTANCE_ENV, "TELEGRAM_BOT_TOKEN")
    owner = (_env_value(INSTANCE_ENV, "ALLOWED_USERS") or _env_value(MAIN_ENV, "ALLOWED_USERS") or "")
    owner = owner.split(",")[0].strip()
    if not token or not owner:
        raise RuntimeError("no token or owner id for the notebook bot")
    data = urllib.parse.urlencode({"chat_id": owner, "text": text,
                                   "disable_web_page_preview": "true"}).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                                data=data, timeout=20) as r:
        if json.load(r).get("ok") is not True:
            raise RuntimeError("telegram refused the message")


# --------------------------------------------------------------------------- views

WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]


def fmt_due(d):
    return f"{WEEKDAYS[d.weekday()]} {d:%d.%m %H:%M}"


def agenda_lines(days):
    t = now()
    end = t + dt.timedelta(days=days)
    con = db()
    rows = con.execute("SELECT id, due, text, every FROM reminders WHERE status='pending' "
                       "ORDER BY due").fetchall()
    today, week, later_bd = [], [], []
    for rid, due, text, every in rows:
        d = dt.datetime.fromisoformat(due)
        if d > end:
            continue
        line = f"• {fmt_due(d)} - {text}" + (f" (повтор: {every})" if every else "")
        (today if d.date() == t.date() else week).append(line)
    for name, day, month, year, _ in birthdays():
        b = next_birthday(day, month, t.date())
        if b and (b - t.date()).days <= days:
            age = f", исполнится {b.year - year}" if year else ""
            when = "сегодня" if b == t.date() else f"{WEEKDAYS[b.weekday()]} {b:%d.%m}"
            later_bd.append(f"• {when} - д.р. {name}{age}")
    return today, week, later_bd


def digest_text(days):
    today, week, bds = agenda_lines(days)
    if not (today or week or bds):
        return None
    parts = ["📓 Сводка на сегодня и неделю:"]
    if today:
        parts += ["", "Сегодня:"] + today
    if week:
        parts += ["", f"Ближайшие {days} дн.:"] + week
    if bds:
        parts += ["", "Дни рождения:"] + bds
    return "\n".join(parts)


# --------------------------------------------------------------------------- commands

def cmd_add(a):
    due = parse_when(a.at)
    if a.every and a.every not in ("day", "week", "month", "year"):
        raise SystemExit("--every must be day, week, month or year")
    con = db()
    cur = con.execute("INSERT INTO reminders(due, text, note, every, created) VALUES(?,?,?,?,?)",
                      (due.isoformat(), a.text.strip(), a.note, a.every, now().isoformat()))
    con.commit()
    past = " (ВНИМАНИЕ: это время уже прошло - уйдёт сразу)" if due < now() else ""
    print(f"#{cur.lastrowid} {fmt_due(due)} - {a.text.strip()}{past}")


def cmd_list(a):
    con = db()
    q = "SELECT id, due, text, every, status FROM reminders "
    q += "ORDER BY due" if a.all else "WHERE status='pending' ORDER BY due"
    rows = con.execute(q).fetchall()
    if not rows:
        print("нет напоминаний")
    for rid, due, text, every, status in rows:
        tail = (f" [повтор: {every}]" if every else "") + (f" [{status}]" if a.all else "")
        print(f"#{rid} {fmt_due(dt.datetime.fromisoformat(due))} - {text}{tail}")


def cmd_cancel(a):
    con = db()
    n = con.execute("UPDATE reminders SET status='cancelled' WHERE id=? AND status='pending'",
                    (a.id,)).rowcount
    con.commit()
    print(f"#{a.id} отменено" if n else f"#{a.id}: нет такого активного напоминания")


def cmd_agenda(a):
    today, week, bds = agenda_lines(a.days)
    out = []
    if today:
        out += ["Сегодня:"] + today
    if week:
        out += [f"Ближайшие {a.days} дн.:"] + week
    if bds:
        out += ["Дни рождения:"] + bds
    print("\n".join(out) or f"на ближайшие {a.days} дн. ничего нет")


def _seen(con, key):
    return con.execute("SELECT 1 FROM sent_marks WHERE key=?", (key,)).fetchone() is not None


def _mark(con, key):
    con.execute("INSERT OR IGNORE INTO sent_marks(key, at) VALUES(?, ?)", (key, now().isoformat()))
    con.commit()


def cmd_tick(a):
    """Every item is SENT first and only then marked done, one by one: a Telegram failure leaves
    it pending for the next minute instead of silently dropping it. --dry touches nothing."""
    cfg = config()
    t = now()
    con = db()
    sent = 0

    def deliver(text):
        nonlocal sent
        sent += 1
        if a.dry:
            print("---\n" + text)
        else:
            send(text)

    # 1. due reminders (with catch-up after downtime; repeating ones roll forward)
    late_limit = t - dt.timedelta(hours=cfg["catch_up_hours"])
    for rid, due, text, every in con.execute(
            "SELECT id, due, text, every FROM reminders WHERE status='pending' AND due<=? ORDER BY due",
            (t.isoformat(),)).fetchall():
        d = dt.datetime.fromisoformat(due)
        if d >= late_limit:
            late = " (с опозданием: сервер был недоступен)" if t - d > dt.timedelta(minutes=10) else ""
            deliver(f"⏰ {text}{late}")
        if a.dry:
            continue
        nxt = advance(d, every) if every else None
        while nxt and nxt <= t:
            nxt = advance(nxt, every)
        if nxt:
            con.execute("UPDATE reminders SET due=?, sent_at=? WHERE id=?", (nxt.isoformat(), t.isoformat(), rid))
        else:
            con.execute("UPDATE reminders SET status='sent', sent_at=? WHERE id=?", (t.isoformat(), rid))
        con.commit()

    # 2. digest + birthdays, once a day at the configured time (or the first tick after it)
    hh, mm = (int(x) for x in cfg["digest"]["time"].split(":"))
    if (t.hour, t.minute) >= (hh, mm):
        key = f"digest:{t.date().isoformat()}"
        if cfg["digest"]["enabled"] and not _seen(con, key):
            text = digest_text(int(cfg["digest"].get("days", 7)))
            if text:
                deliver(text)
            if not a.dry:
                _mark(con, key)
        for name, day, month, year, _ in birthdays():
            b = next_birthday(day, month, t.date())
            lead = (b - t.date()).days if b else None
            key = f"bd:{name}:{b}:{lead}"
            if lead in cfg["birthday_lead_days"] and not _seen(con, key):
                age = f" ({b.year - year})" if year else ""
                when = "сегодня" if lead == 0 else ("завтра" if lead == 1 else f"через {lead} дн.")
                deliver(f"🎂 {when} день рождения: {name}{age}")
                if not a.dry:
                    _mark(con, key)

    if a.dry and not sent:
        print("nothing due")


def main():
    p = argparse.ArgumentParser(prog="sm-remind")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("add"); s.add_argument("--at", required=True); s.add_argument("--text", required=True)
    s.add_argument("--note"); s.add_argument("--every")
    s = sub.add_parser("list"); s.add_argument("--all", action="store_true")
    s = sub.add_parser("cancel"); s.add_argument("id", type=int)
    s = sub.add_parser("agenda"); s.add_argument("--days", type=int, default=7)
    s = sub.add_parser("tick"); s.add_argument("--dry", action="store_true")
    a = p.parse_args()
    {"add": cmd_add, "list": cmd_list, "cancel": cmd_cancel, "agenda": cmd_agenda,
     "tick": cmd_tick}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
