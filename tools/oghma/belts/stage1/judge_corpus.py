#!/usr/bin/env python3
"""Stage 1 judge, step 3: corpus-vocabulary channel for the belt names.

Reads the intercept corpus READ-ONLY (sqlite URI mode=ro), tokenises every message in
Python (str.upper(), Cyrillic-safe; never SQLite lower()), and for each final name counts:
  exact      - tokens equal to the printed name
  forms      - tokens equal to the name plus a declension ending (incl. fleeting
               vowel: ОСЕЛ -> ОСЛА, ПЕСОК -> ПЕСКА; Ukrainian і/ї/є endings)
  with_num   - a name form directly followed by a 1-2 digit number (ГРИФ 31, ГРИФ-31),
               i.e. used the way belts are used in marks
  near       - corpus words ONE edit away from the printed name that are at least 5x
               and >= 10 times more frequent than the name itself (possible misread)
Flags only; the corpus never changes a name.

Usage: judge_corpus.py NAMES.json  -> writes corpus.json next to it in the judge work dir
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from collections import Counter

DB = "file:~/wa-monitor/messages.db?mode=ro"
WORK = "/var/lib/upstream-sat/belts/work/stage1/judge"
ALPH = "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯІЇЄҐ"
TOK = re.compile(f"[{ALPH}]+")
TOKNUM = re.compile(f"([{ALPH}]+)[\\s\\-–—№.]*(\\d{{1,2}})(?!\\d)")
ENDINGS = ["", "А", "Я", "У", "Ю", "Е", "Ы", "И", "О", "ОМ", "ЕМ", "ЁМ", "ОЙ", "ЕЙ", "ЁЙ", "АМ",
           "ЯМ", "АМИ", "ЯМИ", "АХ", "ЯХ", "ОВ", "ЕВ", "ЬЮ", "ОЮ", "ЕЮ", "Ь", "І", "Ї", "ОВІ", "ЕВІ",
           "ЄЮ", "ЕЮ", "ІВ", "ЯМИ", "ЬЯ", "ЬЕ", "ЬЮ", "ЬИ"]
VOW = set("АЯОЕЁЫИЬЙУЮ")


def forms(name: str) -> set[str]:
    stems = {name}
    if name[-1] in VOW:
        stems.add(name[:-1])
    if len(name) >= 4 and name[-1] not in VOW and name[-2] in "ОЕЁ" and name[-3] not in VOW:
        stems.add(name[:-2] + name[-1])            # ПЕСОК -> ПЕСК, ОСЕЛ -> ОСЛ
        if name[-3] == "Л":
            stems.add(name[:-2] + "Ь" + name[-1])  # МОТЫЛЕК -> МОТЫЛЬК
    if name.endswith("ЕЦ"):
        stems.add(name[:-2] + "Ц")
    if name.endswith("ЕНЬ"):
        stems.add(name[:-3] + "Н")                 # БИВЕНЬ -> БИВН(Я)
    return {s + e for s in stems for e in ENDINGS} | {name}


def edits1(w: str) -> set[str]:
    sp = [(w[:i], w[i:]) for i in range(len(w) + 1)]
    out = {a + b[1:] for a, b in sp if b}
    out |= {a + c + b[1:] for a, b in sp if b for c in ALPH}
    out |= {a + c + b for a, b in sp for c in ALPH}
    out |= {a + b[1] + b[0] + b[2:] for a, b in sp if len(b) > 1}
    out.discard(w)
    return out


def main():
    names = json.load(open(sys.argv[1]))
    con = sqlite3.connect(DB, uri=True)
    words, withnum = Counter(), Counter()
    n = 0
    for (t,) in con.execute("select text from messages where text is not null and text != ''"):
        u = t.upper()
        words.update(TOK.findall(u))
        withnum.update(m.group(1) for m in TOKNUM.finditer(u))
        n += 1
    out = {}
    for nm in names:
        f = forms(nm)
        exact = words.get(nm, 0)
        fh = {w: words[w] for w in f if words.get(w)}
        near = sorted(((w, words[w]) for w in edits1(nm) if words.get(w, 0) >= max(10, 5 * max(exact, 1))
                       and w not in f), key=lambda x: -x[1])[:5]
        out[nm] = dict(exact=exact, forms=sum(fh.values()), with_num=sum(withnum.get(w, 0) for w in f),
                       top_forms=sorted(fh.items(), key=lambda x: -x[1])[:5], near=near)
    json.dump(dict(messages=n, vocab=len(words), names=out), open(f"{WORK}/corpus.json", "w"),
              ensure_ascii=False, indent=0)
    zero = [k for k, v in out.items() if v["forms"] == 0]
    print(f"messages {n}, vocab {len(words)}, names {len(out)}, zero-hit {len(zero)}: {' '.join(zero)}")
    print("near-miss:")
    for k, v in out.items():
        if v["near"]:
            print(f"  {k} (exact {v['exact']}, forms {v['forms']}, num {v['with_num']}): {v['near']}")


if __name__ == "__main__":
    main()
