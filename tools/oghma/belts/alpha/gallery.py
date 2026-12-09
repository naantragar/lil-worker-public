#!/usr/bin/env python3
"""Alpha gallery over a range of final reports: which lines get a belt picture, where a red plus goes,
and - for every line that names a cell - WHY there is or is not a plus.

    tools/upstream/belts/.venv/bin/python tools/upstream/belts/alpha/gallery.py --from 01.11 --to 15.11

Reads knowledge/upstream/reports_out/ZVIT_DD.MM.txt (read-only). Pictures and the page go to
/var/lib/upstream-sat/belts/work/alpha/gallery_<from>_<to>/. Nothing touches the reports.
"""
import argparse
import base64
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import belts_alpha as A  # noqa: E402

ROOT = Path(__file__).resolve().parents[4]
REPORTS = ROOT / "knowledge/upstream/reports_out"
CELL_ANY = re.compile(r"(?<![А-Яа-яІі])(?:т\s?\d{1,2}(?:\s?-\s?\d{1,2})?\s+(?:ор|лс|л/с)|квадрат\s?\d|кв\.?\s?\d)", re.I)


def days(a, b):
    def key(s):
        d, m = s.split(".")
        return int(m), int(d)
    out = []
    for f in sorted(REPORTS.glob("ZVIT_[0-9][0-9].[0-9][0-9].txt"), key=lambda p: key(p.stem[5:])):
        if key(a) <= key(f.stem[5:]) <= key(b):
            out.append(f)
    return out


def plus_reason(m, data):
    """Why a cell mention gets / does not get a plus."""
    b = m["belts"][0]
    if m["cell"] is None:
        if m.get("pair") and A.norm(m["names"][0]) not in {f for x in data["belts"] for f in x["forms"]}:
            return "номер належить першій назві пари, якої нема на палітрі (інша система назв)"
        return ""
    if b["name"] in A.REVIEW_NAMES:
        return f"нумерація {b['name']} на вашій перевірці - тільки посадка"
    c = next((c for c in b.get("cells", []) if c[0] == m["cell"]), None)
    if c is None:
        return f"на палітрі у {b['name']} нема клітинки {m['cell']} (є {b['first']}-{b['last']})"
    if not c[3]:
        return f"цифру клітинки {m['cell']} розпізнавач не прочитав сам - на вашій перевірці"
    return "ПЛЮСИК"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="a", required=True)
    ap.add_argument("--to", dest="b", required=True)
    a = ap.parse_args()
    data = A.load()
    outdir = Path(f"/var/lib/upstream-sat/belts/work/alpha/gallery_{a.a}_{a.b}")
    outdir.mkdir(parents=True, exist_ok=True)
    recs, k = [], 0
    stats = {"reports": 0, "lines": 0, "with_belt": 0, "pictures": 0, "pluses": 0, "cell_lines": 0,
             "cell_no_plus": 0, "dropped_far": 0}
    for f in days(a.a, a.b):
        stats["reports"] += 1
        seen = set()
        for line in f.read_text().splitlines():
            line = line.strip()
            if not re.match(r"\d\d\.\d\d\.\d{4}, \d\d:\d\d", line):
                continue
            stats["lines"] += 1
            ms, unknown = A.mentions(line, data)
            has_cell_word = bool(CELL_ANY.search(line))
            if not ms and not has_cell_word:
                continue
            if not ms:                      # a cell named on a belt we cannot use: show why
                why_not = ("; ".join(u["name"] + ": " + u["why"] for u in unknown) if unknown else
                           "назви посадки з клітинкою немає на палітрі (інша система назв) або клітинка без назви")
                recs.append(dict(day=f.stem[5:], line=line, why="", names=[], reasons=[why_not]))
                stats["cell_lines"] += 1
                stats["cell_no_plus"] += 1
                continue
            stats["with_belt"] += 1
            has_cell_word = has_cell_word or any(m["cell"] is not None for m in ms)
            kept, far = A.coherent(ms)
            stats["dropped_far"] += len(far)
            why = A.qualifies(line, kept)
            reasons = [r for r in (plus_reason(m, data) for m in kept) if r]
            reasons += [(u["name"] + ": " if u["name"] != "-" else "") + u["why"] for u in unknown if "інш" in u["why"] or "однофаміл" in u["why"]]
            if far:
                reasons.append(f"не малюю (за >3 км від інших у рядку): {', '.join(far)}")
            if has_cell_word:
                stats["cell_lines"] += 1
            pts = A.points(kept, line)
            names = tuple(sorted({b["name"] for m in kept for b in m["belts"]}))
            rec = dict(day=f.stem[5:], line=line, why=why, names=list(names), reasons=reasons,
                       pts=[p["why"] for p in pts])
            key = (names, tuple(rec["pts"]))
            if why and kept and (key not in seen):
                seen.add(key)
                k += 1
                p = outdir / f"g{k:03d}.jpg"
                _, pts2, bar, h, named = A.shot(line, p, ms=kept)
                rec.update(img=str(p), info=f"шкала {bar // 1000} км, сіл {named}")
                stats["pictures"] += 1
                stats["pluses"] += len(pts2)
            elif why:
                rec["skip"] = "той самий маршрут уже був у цьому звіті"
            else:
                rec["skip"] = "мимохідь - аналітик такі не ілюстрував"
            if has_cell_word and not pts:
                stats["cell_no_plus"] += 1
            recs.append(rec)
    (outdir / "run.json").write_text(json.dumps({"stats": stats, "lines": recs}, ensure_ascii=False))
    page(outdir, a, stats, recs)
    print(json.dumps(stats, ensure_ascii=False))


def page(outdir, a, st, recs):
    pics, rest = [], []
    n = 0
    for r in recs:
        rs = "".join(f"<li class='{'ok' if x == 'ПЛЮСИК' else ''}'>{html.escape(x)}</li>" for x in r.get("reasons", []))
        if r.get("img"):
            n += 1
            b = base64.b64encode(open(r["img"], "rb").read()).decode()
            pts = ", ".join(r.get("pts", [])) or "без плюсика"
            pics.append(f"<section><h3><b>G{n:03d}</b> звіт {r['day']} · {r['why']} · {html.escape(', '.join(r['names']))}"
                        f" · <small>{html.escape(pts)} · {r['info']}</small></h3><p class=l>{html.escape(r['line'])}</p>"
                        f"<ul class=rs>{rs}</ul><img src='data:image/jpeg;base64,{b}'></section>")
        else:
            rest.append(f"<li><b>{r['day']}</b> {html.escape(r['line'][:230])} <i>— {html.escape(r.get('skip', ''))}</i>"
                        f"<ul class=rs>{rs}</ul></li>")
    html_ = f"""<!doctype html><html lang=uk><head><meta charset=utf-8><meta name=viewport content="width=device-width, initial-scale=1">
<title>Альфа: посадки {a.a}-{a.b}</title><style>*{{box-sizing:border-box}}body{{margin:0;font:15px/1.45 system-ui,sans-serif;background:#111417;color:#e8ecef}}
main{{max-width:1000px;margin:auto;padding:14px}}section{{background:#1b2126;border-radius:10px;padding:10px 12px;margin:12px 0}}
h3{{margin:0 0 4px;font-size:16px}}h3 b{{color:#ffd60a}}small{{color:#9aa}}.l{{color:#cfe3ff;margin:2px 0 6px}}
img{{max-width:100%;height:auto;display:block;border-radius:6px}}li{{margin:4px 0}}i{{color:#ffb38a;font-style:normal}}
.rs{{margin:2px 0 6px;color:#ffcf99;font-size:14px}}.rs li.ok{{color:#9fe0a8}}.stat{{background:#1b2126;border-radius:10px;padding:10px 14px}}</style></head><body><main>
<h1>Альфа: посадки і точки у звітах {a.a} - {a.b}</h1>
<div class=stat>Звітів {st['reports']}, рядків подій {st['lines']}, рядків з посадками палітри {st['with_belt']}.
Картинок {st['pictures']}, плюсиків {st['pluses']}. Рядків, де названо клітинку («т3 ор…», «квадрат 8»): {st['cell_lines']}, з них без плюсика {st['cell_no_plus']} - причина під кожним рядком помаранчевим.
Посадок, відкинутих як далекі від решти в рядку: {st['dropped_far']}. У звіти не вбудовано.</div>
<h2>Картинки ({len(pics)})</h2>{''.join(pics)}<h2>Рядки без картинки ({len(rest)})</h2><ul>{''.join(rest)}</ul></main></body></html>"""
    (outdir / f"АЛЬФА_ПОСАДКИ_{a.a}-{a.b}.html").write_text(html_)


if __name__ == "__main__":
    main()
