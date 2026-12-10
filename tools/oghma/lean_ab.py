#!/usr/bin/env python3
"""lean_ab — measure the lean model call against the legacy one on finished reports.

The question it answers: does `report_audit.py` / `report_cleanup.py` flag the SAME lines when the
model is called without the agent harness (`lean_call.py`)? A model never answers twice alike, so a
raw "they differ on N lines" means nothing on its own. Each comparison is therefore read against
the noise floor: the same mode run twice on the same day.

    python3 tools/upstream/lean_ab.py run --days 07.12 08.12 09.12 [--repeat-legacy 09.12]
    python3 tools/upstream/lean_ab.py compare            # prints + writes the summary

Everything goes to /tmp/lean_ab/ — the real AUDIT_/CLEANUP_ files in reports_out are never
touched. Runs are sequential (one pass at a time, six workers each) so the box is never loaded with
more than one pass's worth of claude processes.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from itertools import combinations
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
DIR = Path("/tmp/lean_ab")
TOOLS = {"audit": HERE / "report_audit.py", "cleanup": HERE / "report_cleanup.py"}
# What counts as "flagged" — the lines that reach me for a decision. Everything else is a pass.
FLAG = {"audit": lambda v: not v.startswith("збігається"),
        "cleanup": lambda v: v.startswith("зайве")}


def run_one(tool: str, day: str, mode: str, tag: str) -> None:
    dump = DIR / f"{day}_{tool}_{tag}.json"
    if dump.exists():
        print(f"skip {dump.name} (exists)", flush=True)
        return
    cmd = [sys.executable, str(TOOLS[tool]), day, "--invoke", mode,
           "--out", str(DIR / f"{day}_{tool}_{tag}.md"), "--dump", str(dump)]
    t0 = time.monotonic()
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(REPO))
    dt = time.monotonic() - t0
    (DIR / f"{day}_{tool}_{tag}.log").write_text(p.stderr[-4000:], encoding="utf-8")
    meta = json.loads(dump.read_text(encoding="utf-8")) if dump.exists() else {}
    meta["wall_s"] = round(dt)
    if dump.exists():
        dump.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{day} {tool} {tag}: exit {p.returncode}, {dt:.0f} s, "
          f"{len(meta.get('lines', []))} lines", flush=True)


def cmd_run(a) -> int:
    DIR.mkdir(parents=True, exist_ok=True)
    for day in a.days:
        for tool in ("audit", "cleanup"):
            run_one(tool, day, "legacy", "legacy")
            run_one(tool, day, "lean", "lean")
            run_one(tool, day, "lean", "lean2")          # lean noise floor, cheap
    for day in a.repeat_legacy or []:
        for tool in ("audit", "cleanup"):
            run_one(tool, day, "legacy", "legacy2")      # legacy noise floor
    return cmd_compare(a)


def _load(day: str, tool: str, tag: str):
    f = DIR / f"{day}_{tool}_{tag}.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def _flags(run: dict, tool: str) -> dict:
    """line key -> verdict, only for flagged lines. Key = time + text, unique within a report."""
    return {(l["time"], l["text"]): l["verdict"] for l in run["lines"] if FLAG[tool](l["verdict"])}


def _cmp(x: dict, y: dict, tool: str) -> dict:
    fx, fy = _flags(x, tool), _flags(y, tool)
    both = set(fx) & set(fy)
    union = set(fx) | set(fy)
    n = len(x["lines"])
    return {"lines": n, "flag_a": len(fx), "flag_b": len(fy), "both": len(both),
            "only_a": sorted(set(fx) - set(fy)), "only_b": sorted(set(fy) - set(fx)),
            "jaccard": round(len(both) / len(union), 2) if union else 1.0,
            "disagree": len(union) - len(both)}


def _tokens(run: dict) -> int | None:
    u = run.get("usage") or []
    if not u:
        return None
    return sum((x.get("input_tokens") or 0) + (x.get("cache_creation_input_tokens") or 0)
               + (x.get("cache_read_input_tokens") or 0) for x in u)


def cmd_compare(a) -> int:
    out = ["# lean vs legacy — A/B on finished reports", ""]
    rows = []
    days = sorted({p.name.split("_")[0] for p in DIR.glob("*_*_*.json")})
    for day in days:
        for tool in ("audit", "cleanup"):
            runs = {t: _load(day, tool, t) for t in ("legacy", "legacy2", "lean", "lean2")}
            runs = {t: r for t, r in runs.items() if r}
            for ta, tb in combinations(runs, 2):
                c = _cmp(runs[ta], runs[tb], tool)
                kind = ("NOISE " if ta[:4] == tb[:4] else "AB    ")
                rows.append((day, tool, ta, tb, c))
                out.append(f"{kind}{day} {tool:7} {ta:>7} vs {tb:<7} lines {c['lines']:>3}  "
                           f"flagged {c['flag_a']:>3}/{c['flag_b']:<3} both {c['both']:>3}  "
                           f"disagree {c['disagree']:>3}  jaccard {c['jaccard']}")
            for t, r in runs.items():
                tok = _tokens(r)
                out.append(f"      {day} {tool:7} {t:>7}: wall {r.get('wall_s', '?')} s"
                           + (f", tokens {tok} ({tok // max(1, len(r['lines']))}/line)" if tok else ""))
            out.append("")
    out += ["", "## disagreements lean vs legacy (for reading by hand)", ""]
    for day, tool, ta, tb, c in rows:
        if {ta, tb} != {"legacy", "lean"}:
            continue
        la, lb = (ta, tb)
        for key in c["only_a"]:
            out.append(f"- {day} {tool} flagged ONLY by {la}: {key[0]} — {key[1][:200]}")
        for key in c["only_b"]:
            out.append(f"- {day} {tool} flagged ONLY by {lb}: {key[0]} — {key[1][:200]}")
    text = "\n".join(out) + "\n"
    (DIR / "SUMMARY.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--days", nargs="+", required=True)
    r.add_argument("--repeat-legacy", nargs="*")
    sub.add_parser("compare")
    a = ap.parse_args()
    return cmd_run(a) if a.cmd == "run" else cmd_compare(a)


if __name__ == "__main__":
    sys.exit(main())
