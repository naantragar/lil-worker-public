#!/usr/bin/env python3
"""Find lines of a foreign intercept text inside OUR radio air (upstream air.record STT) for a time window.

A text that came from elsewhere (another unit's report, a forwarded transcript) is usually edited:
phrases merged, re-ordered, cased, re-spelled. A plain substring search finds nothing, and a loose
one finds noise. This scores every query phrase against every air transcription in the window on
two independent signals and only calls it a hit when both agree:

  1. rare-word coverage - stems (first 5 letters, so declension does not matter) weighted by how rare
     they are inside the window itself (IDF). Common radio filler («принял», «плюс», «прием») weighs
     almost nothing, a word like «трость» or «асфальт» weighs a lot.
  2. local phrase similarity - difflib ratio of the query against the best-matching window of the
     record of the same length (a cheap partial_ratio), on normalised text.

Read-only: one SELECT against the host PostgreSQL db `upstream` (air.record), nothing is written there.

    python3 tools/upstream/air_phrase_match.py --text query.txt --from "2026-11-28 15:00" --to "2026-11-28 18:00"
    [--freq 411.963] [--top 3] [--min-cov 0.45] [--min-rare 3]

Times are Kyiv. Query file: one phrase per line; leading numbering «1.» is stripped.
"""
from __future__ import annotations

import argparse
import difflib
import json
import math
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")
STOP = set("""а и в во на не но что то так да нет я ты он она мы вы они это этот эта там тут
здесь как где когда если же ли бы по за из от до у к с со о об для при уже еще ещё все всё вот
ну его ее её их им нам вам мне тебе себя мой твой наш ваш свой""".split())


def norm(s: str) -> str:
    s = s.lower().replace("ё", "е")
    s = re.sub(r"[^0-9a-zа-яіїєґ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def stems(s: str) -> list[str]:
    out = []
    for w in norm(s).split():
        if w in STOP or (len(w) < 3 and not w.isdigit()):
            continue
        out.append(w[:5])
    return out


def fetch(t_from: datetime, t_to: datetime, freq: float | None) -> list[dict]:
    where = f"air_at >= '{t_from.isoformat()}' and air_at < '{t_to.isoformat()}'"
    if freq:
        hz = int(round(freq * 1_000_000))
        where += f" and frequency_hz between {hz - 3000} and {hz + 3000}"
    sql = ("SET default_transaction_read_only=on; "
           "select coalesce(json_agg(json_build_object('id', ext_id, 'ms', air_at_ms, 'hz', frequency_hz, "
           "'st', station_name, 'stt', stt, 'tr', transcriptions)), '[]') "
           f"from air.record where {where} and (coalesce(stt,'')<>'' or transcriptions is not null)")
    out = subprocess.run(["sudo", "-u", "postgres", "psql", "-d", "upstream", "-At", "-c", sql],
                         capture_output=True, text=True, timeout=120)
    if out.returncode:
        sys.exit(out.stderr.strip())
    rows = json.loads(out.stdout.strip().splitlines()[-1])
    for r in rows:
        texts = [r.get("stt") or ""]
        tr = r.get("tr") or {}
        if isinstance(tr, dict):
            for v in tr.values():
                t = v.get("text") if isinstance(v, dict) else v
                if isinstance(t, str) and t and t not in texts:
                    texts.append(t)
        r["text"] = " / ".join(t for t in texts if t)
        r["n"] = norm(r["text"])
        r["stems"] = set(stems(r["text"]))
    return rows


def partial(q: str, t: str) -> float:
    if not q or not t:
        return 0.0
    if len(t) <= len(q):
        return difflib.SequenceMatcher(None, q, t).ratio()
    best, step = 0.0, max(1, len(q) // 4)
    for i in range(0, len(t) - len(q) + 1, step):
        r = difflib.SequenceMatcher(None, q, t[i:i + len(q)]).ratio()
        if r > best:
            best = r
    return best


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--text", required=True)
    ap.add_argument("--from", dest="t_from", required=True)
    ap.add_argument("--to", dest="t_to", required=True)
    ap.add_argument("--freq", type=float)
    ap.add_argument("--top", type=int, default=3)
    ap.add_argument("--min-cov", type=float, default=0.45)
    ap.add_argument("--min-rare", type=int, default=3)
    ap.add_argument("--min-sim", type=float, default=0.55)
    ap.add_argument("--reverse", action="store_true",
                    help="test each air record for containment in the whole query text (better for "
                         "short air segments against long, glued query lines)")
    a = ap.parse_args()

    t_from = datetime.strptime(a.t_from, "%Y-%m-%d %H:%M").replace(tzinfo=KYIV)
    t_to = datetime.strptime(a.t_to, "%Y-%m-%d %H:%M").replace(tzinfo=KYIV)
    rows = fetch(t_from, t_to, a.freq)
    df = Counter(s for r in rows for s in r["stems"])
    N = max(1, len(rows))
    idf = lambda s: math.log((N + 1) / (df.get(s, 0) + 1)) + 0.1
    rare_cut = math.log((N + 1) / (N * 0.01 + 1))  # stem in <1% of records counts as rare

    queries = []
    for line in open(a.text, encoding="utf-8"):
        line = re.sub(r"^\s*\d+[.)]\s*", "", line).strip()
        if line:
            queries.append(line)

    print(f"записів ефіру у вікні: {len(rows)}   фраз запиту: {len(queries)}")

    if a.reverse:
        # An air record is one or two short utterances; the foreign text glues several of them into
        # one line. So the right test is containment of the RECORD in the whole query text: how much
        # of the record's rare vocabulary the query also has, and which query line holds most of it.
        qstems = [set(stems(q)) for q in queries]
        allq = set().union(*qstems)
        out = []
        for r in rows:
            rs = [s for s in r["stems"] if idf(s) >= rare_cut]
            if len(rs) < a.min_rare:
                continue
            hit = [s for s in rs if s in allq]
            cov = sum(idf(s) for s in hit) / (sum(idf(s) for s in rs) or 1)
            if cov < a.min_cov or len(hit) < a.min_rare:
                continue
            best = max(range(len(queries)), key=lambda i: len(qstems[i] & set(hit)))
            sim = partial(r["n"], norm(queries[best])) if len(r["n"]) <= len(norm(queries[best])) \
                else partial(norm(queries[best]), r["n"])
            out.append((cov, sim, hit, best, r))
        out.sort(key=lambda c: -(c[0] * 0.6 + c[1] * 0.4))
        for cov, sim, hit, best, r in out[: a.top * 10]:
            t = datetime.fromtimestamp(r["ms"] / 1000, KYIV).strftime("%H:%M:%S")
            tag = "СИЛЬНИЙ" if sim >= a.min_sim else "слабкий"
            print(f"\n{tag} cov={cov:.2f} sim={sim:.2f} -> рядок [{best + 1}] спільні={hit}")
            print(f"   {t} {r['hz']/1e6:.4f} {r.get('st') or ''} | {r['id']}")
            print(f"   ЕФІР:   {r['text'][:300]}")
            print(f"   ЗАПИТ:  {queries[best][:300]}")
        return
    for qi, q in enumerate(queries, 1):
        qs = list(dict.fromkeys(stems(q)))
        qw = sum(idf(s) for s in qs) or 1
        qn = norm(q)
        cands = []
        for r in rows:
            hit = [s for s in qs if s in r["stems"]]
            if not hit:
                continue
            cov = sum(idf(s) for s in hit) / qw
            rare = [s for s in hit if idf(s) >= rare_cut]
            if cov < a.min_cov * 0.6 and len(rare) < 2:
                continue
            cands.append((cov, rare, hit, r))
        cands.sort(key=lambda c: -c[0])
        scored = []
        for cov, rare, hit, r in cands[:40]:
            sim = partial(qn, r["n"])
            strong = cov >= a.min_cov and len(rare) >= a.min_rare and sim >= a.min_sim
            scored.append((strong, cov * 0.6 + sim * 0.4, cov, sim, rare, r))
        scored.sort(key=lambda c: (-c[0], -c[1]))
        print(f"\n### [{qi}] {q[:160]}")
        if not scored:
            print("    - нічого")
            continue
        for strong, sc, cov, sim, rare, r in scored[:a.top]:
            t = datetime.fromtimestamp(r["ms"] / 1000, KYIV).strftime("%H:%M:%S")
            tag = "СИЛЬНИЙ" if strong else "слабкий"
            print(f"    {tag} cov={cov:.2f} sim={sim:.2f} рідкі={rare} | {t} {r['hz']/1e6:.4f} {r.get('st') or ''} | {r['id']}")
            print(f"       {r['text'][:300]}")


if __name__ == "__main__":
    main()
