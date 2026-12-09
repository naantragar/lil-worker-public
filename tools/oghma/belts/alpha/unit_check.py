#!/usr/bin/env python3
"""Whose palette is it? (owner 05.12.2026) - every operator mark in the whole corpus that ties a
palette belt name to an MGRS («л/с "ПИРАМИДА" - 37TBN8775780159») is measured against OUR drawn line
of that belt, grouped by the unit of the intercept's net. If a unit's marks fall on our lines, that
unit walks this palette; if they fall kilometres away, its same names are another scheme.

    tools/upstream/mapshot/.venv/bin/python tools/upstream/belts/alpha/unit_check.py
Read-only: messages.db is opened mode=ro. Prints a table and writes UNIT_CHECK_05.12.md.
"""
import re
import sqlite3
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from pyproj import Transformer

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE.parents[2]))
import belts_alpha as B  # noqa: E402
import geo  # noqa: E402
from intercept_parse import parse_message  # noqa: E402

DB = "file:~/wa-monitor/messages.db?mode=ro"
OUT = B.ROOT / "knowledge/upstream/belts/UNIT_CHECK_05.12.md" if hasattr(B, "ROOT") else \
    HERE.parents[3] / "knowledge/upstream/belts/UNIT_CHECK_05.12.md"
MG = r"(3[67])\s?([TU])\s?([A-Z]{2})\s?(\d{5})\s?(\d{5})"
# name (quoted or bare caps) then a dash / bracket / colon and the coordinate, within a few chars
PAIR = re.compile(r"[«\"“']?([А-ЯІЇЄҐЁЪ][А-ЯІЇЄҐЁЪ\-]{2,})[»\"”']?\s*(?:\d{1,2}\s*)?[-–—:(]\s*" + MG)
UNIT = re.compile(r"(\d{2,4})\s*(омсбр|мсп|мсд|обр|тп|сп|дшп|адн|омсп|пп)", re.I)


def unit_of(net):
    m = UNIT.findall(net or "")
    return " + ".join(sorted({f"{a} {b.lower()}" for a, b in m})) or "?"


def main():
    data = B.load()
    index = {f: b for b in data["belts"] for f in b["forms"]}
    tu = Transformer.from_crs("EPSG:4326", "EPSG:32637", always_xy=True)
    lines = {b["name"]: np.array(tu.transform(*np.array(b["lonlat"]).T)).T for b in data["belts"]}
    con = sqlite3.connect(DB, uri=True)
    rows = con.execute("select text from messages where text glob '*[0-9][0-9][0-9][0-9][0-9]*' "
                       "and (text like '%37T%' or text like '%36T%' or text like '%37U%')")
    res = defaultdict(list)                       # unit -> [(dist m, name, mgrs, date)]
    seen = set()
    n_msg = 0
    for (text,) in rows:
        n_msg += 1
        for rec in parse_message(text or ""):
            marks = (rec.get("comment_above") or "") + " " + (rec.get("comment_below") or "")
            for m in PAIR.finditer(marks):
                name = m.group(1)
                b = index.get(B.norm(name))
                if not b:
                    continue
                mg = f"{m.group(2)}{m.group(3)} {m.group(4)} {m.group(5)} {m.group(6)}"
                key = (rec.get("date"), rec.get("time"), name, mg)
                if key in seen:
                    continue
                seen.add(key)
                ll = geo.mgrs_to_ll(mg)
                if not ll:
                    continue
                x, y = tu.transform(ll[1], ll[0])
                L = lines[b["name"]]
                d = float(np.min(np.hypot(L[:, 0] - x, L[:, 1] - y)))
                res[unit_of(rec.get("network"))].append((d, b["name"], mg, rec.get("date") or ""))
    out = [f"# Whose palette - operator marks vs our belt lines (05.12.2026)\n",
           f"Scanned {n_msg} corpus messages with an MGRS. A mark = «belt name - MGRS» in an operator's "
           f"comment/mark. Distance = from the mark to OUR drawn line of that belt.\n",
           "| unit | marks | median m | <=300 m | >1 km | belts |", "|---|---|---|---|---|---|"]
    for unit, v in sorted(res.items(), key=lambda kv: -len(kv[1])):
        ds = [d for d, *_ in v]
        out.append(f"| {unit} | {len(v)} | {statistics.median(ds):.0f} | {sum(d <= 300 for d in ds)} | "
                   f"{sum(d > 1000 for d in ds)} | {', '.join(sorted({n for _, n, *_ in v}))[:120]} |")
    out.append("\n## Every mark further than 1 km\n")
    for unit, v in sorted(res.items()):
        for d, n, mg, dt in sorted(v, reverse=True):
            if d > 1000:
                out.append(f"- {unit}: {n} {mg} ({dt}) - {d / 1000:.1f} km")
    OUT.write_text("\n".join(out) + "\n")
    print("\n".join(out[:40]))
    print("written", OUT)


if __name__ == "__main__":
    main()
