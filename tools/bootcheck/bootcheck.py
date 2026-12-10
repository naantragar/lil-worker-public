#!/usr/bin/env python3
"""Did everything come back after a reboot? Snapshot what runs, compare after the boot, tell the owner.

    bootcheck.py snapshot            # cron every 15 min: remember what is running right now
    bootcheck.py check --notify      # cron @reboot: wait for everything seen before the boot, report
    bootcheck.py check --dry         # same comparison against the last hour, printed, nothing sent
    bootcheck.py show                # what is remembered and when each thing was last seen

What counts as "a thing that should come back" (owner, 26.11.2026 - "very useful"):
  * systemd services that are explicitly ENABLED and running (on-demand ones like udisks2 are not)
  * docker containers that are running
  * long-lived processes started by cron (the bots of this repo, their runtime daemon, anything a
    person or an agent started by hand from a cron-spawned shell) - the exact class that has NO boot
    path unless someone wrote one, e.g. the match3 dev server found 26.11
  * a few public URLs (any HTTP status below 500 = nginx and the app behind it answer)

Memory is a "last seen" time per thing, refreshed by every snapshot and forgotten after 14 days, so a
service switched off on purpose stops being expected by itself. After a boot, anything last seen in
the hour before the boot is EXPECTED; anything older is listed as "already off before the reboot".
Model-free, read-only: it never starts or restarts anything.
"""
import argparse
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

STATE_DIR = Path("/var/lib/krevetka-bootcheck")
SEEN = STATE_DIR / "seen.json"
DONE = STATE_DIR / "checked_boot_id"
BOT_ENV = Path("~/lil_worker/bot/.env")
URLS = ["https://upstreamlion.com", "https://matrix.upstreamlion.com/_matrix/client/versions",
        "https://example.com"]
FORGET_AFTER = 14 * 86400
EXPECT_WINDOW = 3600
KIND_RU = {"svc": "служба", "timer": "таймер", "port": "порт", "docker": "контейнер", "proc": "процесс", "url": "сайт"}


def sh(*cmd, timeout=30) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:                                      # noqa: BLE001
        return ""


def services() -> dict[str, str]:
    out = {}
    running = sh("systemctl", "list-units", "--type=service", "--state=running", "--no-legend", "--plain")
    units = [l.split()[0] for l in running.splitlines() if l.strip()]
    if not units:
        return out
    states = sh("systemctl", "is-enabled", *units).split()
    for u, st in zip(units, states):
        # enabled-runtime: template instances such as postgresql@16-main, pulled in by an enabled
        # parent - the upstream database is one of them, so it MUST count
        if st in ("enabled", "enabled-runtime"):
            out[f"svc:{u}"] = u
    timers = sh("systemctl", "list-units", "--type=timer", "--state=active", "--no-legend", "--plain")
    tunits = [l.split()[0] for l in timers.splitlines() if l.strip()]
    if tunits:
        for u, st in zip(tunits, sh("systemctl", "is-enabled", *tunits).split()):
            if st == "enabled":
                out[f"timer:{u}"] = u
    # ssh is socket-activated (ssh.service is "disabled" on purpose): what matters is port 22
    if re.search(r":22\s", sh("ss", "-ltnH")):
        out["port:ssh 22"] = "SSH (порт 22)"
    return out


def containers() -> dict[str, str]:
    names = sh("docker", "ps", "--format", "{{.Names}}").split()
    return {f"docker:{n}": n for n in names}


def _label(pid: str) -> str | None:
    try:
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        argv = [a.decode(errors="replace") for a in argv if a]
        cwd = os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return None
    if not argv:
        return None
    joined = " ".join(argv)
    m = re.search(r"krevetka\.py(?: --instance-tag (\S+))?", joined)
    if m:
        return f"бот {m.group(1) or 'lil_worker (основной)'}"
    if "runtime_daemon.py" in joined:
        return "runtime_daemon основного бота"
    if Path(argv[0]).name in ("cron", "tmux", "bash", "sh", "sleep"):
        return None
    # generic: the program (script if it is an interpreter) + where it runs
    prog = Path(argv[0]).name
    if prog.startswith("python") and len(argv) > 1:
        prog = Path(argv[1]).name
    return f"{prog} в {cwd}"


def cron_processes(min_age: float = 600) -> dict[str, str]:
    """Top-level (parent = init) long-lived processes in cron's cgroup: things cron or a hand-run
    shell left behind. Workers of the same program collapse into one entry."""
    out = {}
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            cg = (d / "cgroup").read_text()
            # krevetka-*: since 09.12.2026 a restarted bot lives in its own krevetka-bot-*.scope (or,
            # before that change, in a krevetka-idle-restart-* unit). Watching cron's cgroup only made
            # every bot look «off since 4 h» to the snapshot - and a bot missing after a boot would
            # then not have been reported at all.
            if "cron.service" not in cg and "/krevetka-" not in cg:
                continue
            stat = (d / "stat").read_text().rsplit(")", 1)[1].split()
            ppid, start_ticks = stat[1], int(stat[19])
        except (OSError, IndexError, ValueError):
            continue
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        age = uptime - start_ticks / os.sysconf("SC_CLK_TCK")
        # snapshot: skip anything younger than 10 min (transient jobs). After a boot EVERYTHING is young,
        # so the check passes a short threshold or it would wait ~11 min for the bots to "age".
        if ppid != "1" or age < min_age:
            continue
        lab = _label(d.name)
        if lab:
            out[f"proc:{lab}"] = lab
    return out


def urls() -> dict[str, str]:
    out = {}
    for u in URLS:
        try:
            req = urllib.request.Request(u, method="GET", headers={"User-Agent": "bootcheck"})
            code = urllib.request.urlopen(req, timeout=15).status
        except urllib.error.HTTPError as e:
            code = e.code
        except Exception:                                  # noqa: BLE001
            continue
        if code < 500:
            out[f"url:{u}"] = u
    return out


def now_running(min_age: float = 600) -> dict[str, str]:
    r = {}
    for f in (services, containers, urls):
        r.update(f())
    r.update(cron_processes(min_age))
    return r


def load() -> dict:
    try:
        return json.loads(SEEN.read_text())
    except (OSError, ValueError):
        return {}


def save(seen: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SEEN.with_suffix(".tmp")
    tmp.write_text(json.dumps(seen, ensure_ascii=False, indent=1))
    tmp.replace(SEEN)


def boot_time() -> float:
    for line in Path("/proc/stat").read_text().splitlines():
        if line.startswith("btime "):
            return float(line.split()[1])
    return time.time()


def snapshot() -> None:
    seen, now = load(), time.time()
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text()
    if now - boot_time() < 1200 and not (DONE.exists() and DONE.read_text() == boot_id):
        # Fresh boot and the post-boot check has not run yet: refreshing now would bury the evidence
        # of what was running BEFORE the boot under what has managed to come up so far.
        print("fresh boot, check pending - snapshot skipped")
        return
    for k, lab in now_running().items():
        seen.setdefault(k, {"label": lab, "first_seen": now})
        seen[k].update(label=lab, last_seen=now)
    seen = {k: v for k, v in seen.items() if now - v["last_seen"] < FORGET_AFTER}
    save(seen)
    print(f"remembered {len(seen)} things")


def _fmt_age(sec: float) -> str:
    if sec < 3600:
        return f"{int(sec // 60)} мин"
    if sec < 86400:
        return f"{int(sec // 3600)} ч"
    return f"{int(sec // 86400)} дн"


def check(wait: int, notify: bool, dry: bool) -> None:
    seen = load()
    ref = time.time() if dry else boot_time()
    expected = {k: v for k, v in seen.items() if ref - v["last_seen"] <= EXPECT_WINDOW}
    off_before = {k: v for k, v in seen.items() if ref - v["last_seen"] > EXPECT_WINDOW}
    deadline = time.time() + (0 if dry else wait)
    while True:
        up = now_running(min_age=30)
        missing = [k for k in expected if k not in up]
        if not missing or time.time() >= deadline:
            break
        time.sleep(20)
    new = [k for k in up if k not in seen]

    def line(k, v=None):
        kind = k.split(":", 1)[0]
        return f"• {KIND_RU.get(kind, kind)}: {(v or {}).get('label') or up.get(k) or k.split(':', 1)[1]}"

    head = "🔁 Сверка после перезагрузки" if not dry else "🧪 Сверка (проба, без перезагрузки)"
    msg = [head, f"Поднялось {len(expected) - len(missing)} из {len(expected)}, что работало до неё."]
    if missing:
        msg.append("\n❌ НЕ поднялось:")
        msg += [line(k, expected[k]) for k in sorted(missing)]
    else:
        msg.append("✅ Всё на месте.")
    if off_before:
        msg.append(f"\nℹ️ Было выключено ещё ДО перезагрузки ({len(off_before)}), не ждал:")
        msg += [line(k, v) + f" (последний раз {_fmt_age(ref - v['last_seen'])} назад)"
                for k, v in sorted(off_before.items(), key=lambda kv: -kv[1]["last_seen"])][:8]
    if new:
        msg.append(f"\n➕ Новое, раньше не видел ({len(new)}): " + ", ".join(up[k] for k in sorted(new))[:400])
    text = "\n".join(msg)
    print(text)
    if notify and not dry:
        send(text)
        DONE.write_text(Path("/proc/sys/kernel/random/boot_id").read_text())


def send(text: str) -> None:
    env = {}
    for l in BOT_ENV.read_text().splitlines():
        k, sep, v = l.partition("=")
        if sep:
            env[k.strip()] = v.strip().strip('"')
    token, chat = env.get("TELEGRAM_BOT_TOKEN"), env.get("ALLOWED_USERS", "").split(",")[0].strip()
    data = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000]}).encode()
    for _ in range(20):                                    # network may still be settling
        try:
            urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data, timeout=20)
            return
        except Exception:                                  # noqa: BLE001
            time.sleep(15)


def show() -> None:
    now = time.time()
    for k, v in sorted(load().items(), key=lambda kv: kv[0]):
        print(f"{_fmt_age(now - v['last_seen']):>7} назад  {k}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["snapshot", "check", "show"])
    ap.add_argument("--wait", type=int, default=900, help="seconds to wait for things to come up")
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    if a.cmd == "snapshot":
        snapshot()
    elif a.cmd == "show":
        show()
    else:
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text()
        if a.notify and not a.dry and DONE.exists() and DONE.read_text() == boot_id:
            return                                         # this boot already reported
        check(a.wait, a.notify, a.dry)


if __name__ == "__main__":
    main()
