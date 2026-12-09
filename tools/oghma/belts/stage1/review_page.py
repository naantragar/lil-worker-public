#!/usr/bin/env python3
"""Build ONE self-contained HTML page for the owner to validate stage 1 by eye (03.12.2026).

    tools/upstream/belts/.venv/bin/python tools/upstream/belts/stage1/review_page.py

Every questionable point gets: the ORIGINAL palette crop (enlarged) and the SAME crop with what we
made of it drawn on top (our cell numbers; orange = a digit we overrode, the printed reading shown),
plus «так / ні / не знаю» + a comment box. A button copies all answers as text to send back.
Groups: owner questions (STAGE1_REPORT §7), names decided by the judge, numbering anomalies and
detector mistakes, and all 62 «reassigned» cells (the digit the detector overrode - the weak spot
the planted control exposed). Output: /var/lib/upstream-sat/belts/work/stage1/review/ОГЛЯД_ЕТАП1.html
"""
import base64
import csv
import html
import io
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[4]
PAL = Image.open("/var/lib/upstream-sat/belts/src/p38-0707.jpg").convert("RGB")
CH = json.load(open(ROOT / "knowledge/upstream/belts/data/stage1/chains_v1.json"))["chains"]
BYID = {c["id"]: c for c in CH}
OUT = Path("/var/lib/upstream-sat/belts/work/stage1/review/ОГЛЯД_ЕТАП1.html")
F = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 15)

NAMES = {}          # chain id -> label names
LABELS = {}         # name -> list of rows
for row in csv.DictReader((l for l in open(ROOT / "knowledge/upstream/belts/data/stage1/names_v1.tsv")
                           if not l.startswith("#")), delimiter="\t"):
    LABELS.setdefault(row["name_as_printed"], []).append(row)
    for cid in (row["chain_id"] or "").split("+"):
        if cid:
            NAMES.setdefault(cid, []).append(row["name_as_printed"])


def b64(im, q=80):
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=q)
    return base64.b64encode(buf.getvalue()).decode()


def crop_pair(box, chains=(), mark=None, scale=None, maxw=620):
    """(original, ours) enlarged crops of palette box=(x0,y0,x1,y1)."""
    x0, y0, x1, y1 = [int(v) for v in box]
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(4999, x1), min(2434, y1)
    raw = PAL.crop((x0, y0, x1, y1))
    s = scale or max(1.5, min(5.0, maxw / max(1, x1 - x0)))
    W, H = int((x1 - x0) * s), int((y1 - y0) * s)
    orig = raw.resize((W, H), Image.LANCZOS)
    ours = orig.copy()
    d = ImageDraw.Draw(ours)
    for cid in chains:
        for c in BYID.get(cid, {}).get("cells", []):
            cx, cy = (c["x"] - x0) * s, (c["y"] - y0) * s
            if not (0 <= cx <= W and 0 <= cy <= H):
                continue
            col = {"reassigned": (255, 140, 0), "rescued": (60, 140, 255)}.get(c["src"], (0, 170, 0))
            hw, hh = c["w"] * s / 2, c["h"] * s / 2
            d.rectangle([cx - hw, cy - hh, cx + hw, cy + hh], outline=col, width=2)
            t = str(c["n"]) + (f"({c['read']})" if c["src"] == "reassigned" and c["read"] is not None else "")
            d.text((cx + hw + 2, cy - hh - 2), t, font=F, fill=col, stroke_width=3, stroke_fill=(255, 255, 255))
    if mark:
        mx, my = (mark[0] - x0) * s, (mark[1] - y0) * s
        d.ellipse([mx - 22, my - 22, mx + 22, my + 22], outline=(230, 0, 0), width=3)
    return b64(orig), b64(ours)


def chain_box(cids, pad=35, extra=()):
    xs, ys = [], []
    for cid in cids:
        b = BYID.get(cid, {}).get("bbox")
        if b:
            xs += [b[0], b[2]]
            ys += [b[1], b[3]]
    for x, y in extra:
        xs.append(x)
        ys.append(y)
    return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)


def label(name, i=0):
    r = LABELS[name][i]
    return int(r["x"]), int(r["y"]), [c for c in (r["chain_id"] or "").split("+") if c], r


ITEMS = []


def add(group, iid, title, question, ours, box, chains=(), mark=None):
    o, u = crop_pair(box, chains, mark)
    ITEMS.append(dict(group=group, id=iid, title=title, q=question, ours=ours, orig=o, mine=u))


# --- 1. owner questions (STAGE1_REPORT §7) ---------------------------------------------------------
G1 = "А1. Нумерація: кінці рядів біля краю аркуша і пропуски"
x, y, cs, r = label("ПОВАР")
add(G1, "Q1", "ПОВАР і діагональ біля ставка",
    "Дві «8» сходяться з однією «9». Ряд 9-13 - це продовження ПОВАР чи окрема діагональ без назви біля ставка?",
    "читачі: ПОВАР 1-13; розпізнавач: 9-13 - окремий ланцюжок", chain_box(cs + ["c0016", "c0018"], extra=[(x, y)]), cs + ["c0016", "c0018"], (x, y))
x, y, cs, r = label("АФГАНИСТАН")
x2, y2, cs2, _ = label("ПУДИНГ")
add(G1, "Q2", "Де закінчується АФГАНИСТАН",
    "Перше прочитання каже 29, друге 19, розпізнавач 20. Біля клітинок 15-22 ряд зливається з ПУДИНГ. Яке останнє число АФГАНИСТАН?",
    "зараз прийнято 1-20 (за розпізнавачем)", chain_box(cs + cs2, extra=[(x, y)]), cs + cs2, (x, y))
x, y, cs, r = label("ТУНЕЦ")
add(G1, "Q3", "ТУНЕЦ біля краю", "Видно 10. Чи є 11 біля самого краю аркуша?", "зараз 1-10",
    chain_box(cs, extra=[(x, y), (4870, y)]), cs, (x, y))
x, y, cs, r = label("ПЕТУХ")
add(G1, "Q4", "Петля ПЕТУХ, обрізана краєм", "Де петля починається і де закінчується?", f"зараз {r['first']}-{r['last']}, петля",
    chain_box(cs, extra=[(x, y)]), cs, (x, y))
x, y, cs, r = label("ФОН")
add(G1, "Q5", "ФОН: клітинок 12-14 не видно", "Їх не надруковано, чи вони сховані під чимось? І «20» надруковано двічі - так і є?",
    "зараз 12-14 відсутні; 20 двічі", chain_box(cs, extra=[(x, y)]), cs, (x, y))
x, y, cs, r = label("АСКОРБИНКА")
add(G1, "Q6", "АСКОРБИНКА: 13-14 не видно", "Після 12 одразу 15. Не надруковано чи сховано?",
    "розпізнавач поставив 13 на клітинку з написом 15 - це помилка, прийнято 1-12, 15", chain_box(cs, extra=[(x, y)]), cs, (x, y))
# Q7-Q10 (truncated edge labels ?НАЛ, …ТАБ, НАВИГА…, ?ГА) dropped: owner 03.12.2026 discarded them.

# --- B. spelling: printed oddities (owner 03.12.2026: МАШИНИСТ one Н confirmed; ОБЬЕКТИВ printed with Ь,
# look it up with Ь AND Ъ - the same rule for every oddity: printed form + the normal spelling) ---------
GB = "Б. Написання: слова, надруковані не так, як пишуться"
for iid, nm, normal in (("B1", "АМППЕНДИЦИТ", "АППЕНДИЦИТ"), ("B2", "ВОДОРОТ", "ВОДОВОРОТ"),
                        ("B3", "КИМАНО", "КИМОНО"), ("B4", "ПАНЦЫРЬ", "ПАНЦИРЬ"), ("B5", "ПЕРЕСКОП", "ПЕРИСКОП"),
                        ("B6", "ГРУГ", "? (невідоме слово)"), ("B7", "СЕРЬГА", "СЕРЬГА / СЕРЁГА"),
                        ("B8", "ТРАССЕР", "ТРАСЕР / ТРАССЕР")):
    x, y, cs, r = label(nm)
    add(GB, iid, f"{nm} (звичайно пишуть: {normal})",
        f"Надруковано саме «{nm}»? Шукатимемо і так, і як «{normal}». Якщо надруковано інакше - напишіть як.",
        f"прочитано «{nm}»", (x - 110, y - 80, x + 110, y + 80), cs, (x, y))

# --- 3. numbering anomalies and detector mistakes ------------------------------------------------
G3 = "А2. Нумерація: дивні номери і помилки розпізнавача"
for iid, nm, q, ours in (
    ("E1", "КОСМОДРОМ", "Надруковано 1-9, а наступна клітинка вже БАРЬЕР 11?", "КОСМОДРОМ 1-9"),
    ("E2", "ПАРКОВКА", "Після 7 одразу 9 - вісімки дійсно немає?", "1-7, 9-16 (розпізнавач перейменував 7 на 8 - помилка)"),
    ("E3", "РАК", "Остання клітинка - це РАК 12 чи там «22» іншого ряду?", "розпізнавач додав 12 з перехрестя (там 22) - прибрано"),
    ("E4", "ПРИЧЕСКА", "Чи є ПРИЧЕСКА 13?", "розпізнавач додав 13 з перехрестя - прибрано"),
    ("E5", "МОТОР", "Остання клітинка - МОТОР 12 чи це ГНОМ 1?", "прийнято: це ГНОМ 1, МОТОР 1-11"),
    ("E6", "ЗОРЯ", "Чи є ЗОРЯ 14?", "розпізнавач додав 14 - прибрано"),
    ("E7", "ЛИНКОР", "ЛИНКОР йде до 18 (обидва читачі бачили 16)?", "прийнято 1-18 за розпізнавачем"),
    ("E8", "ГРУША", "ГРУША закінчується на 12, а «18» поруч - це АМППЕНДИЦИТ?", "прийнято ГРУША 1-12"),
    ("E9", "РОМБ", "Після 22 одразу 24 - так надруковано?", "як надруковано: 22 → 24"),
    ("E10", "ШАШКА", "Після 15 одразу 17 - так надруковано?", "як надруковано: 15 → 17"),
    ("E11", "САПСАН", "«20» надруковано двічі?", "як надруковано: 20 двічі"),
    ("E12", "АФГАНИСТАН", "Після 13 одразу 15 - так надруковано?", "як надруковано: 13 → 15"),
    ("E13", "ВОДОРОТ", "Розпізнавач не знайшов цей ряд взагалі. ВОДОРОТ 1-5?", "прийнято 1-5 зі слів читачів"),
    ("E14", "СТАНЦИЯ", "СТАНЦИЯ і ФИГУРА - два паралельних ряди. Правильно розведено, яка назва до якого ряду?", "розведено за боком, де стоїть напис (припущення)"),
):
    x, y, cs, r = label(nm)
    extra = cs[:]
    if nm == "СТАНЦИЯ":
        x2, y2, cs2, _ = label("ФИГУРА")
        extra += cs2
    box = chain_box(extra, extra=[(x, y)]) if extra else (x - 120, y - 120, x + 120, y + 120)
    add(G3, iid, nm, q, ours, box, extra, (x, y))

# --- 4. all reassigned cells ---------------------------------------------------------------------
G4 = "А3. Нумерація: клітинки, де розпізнавач замінив прочитану цифру (62)"
k = 0
for c in CH:
    for cell in c["cells"]:
        if cell["src"] != "reassigned":
            continue
        k += 1
        nm = ", ".join(sorted(set(NAMES.get(c["id"], ["(без назви)"]))))
        read = "не прочиталась" if cell["read"] is None else str(cell["read"])
        end = " (КРАЙНЯ клітинка ряду)" if cell["n"] in (c["first"], c["last"]) else ""
        add(G4, f"R{k:02d}", f"{nm}: клітинка {cell['n']}{end}",
            f"У клітинці в червоному колі НАДРУКОВАНО {cell['n']}? (так - вірно; ні - напишіть, яке число там насправді)",
            f"прочитано {read}, поставлено {cell['n']} (за порядком)",
            (cell["x"] - 70, cell["y"] - 45, cell["x"] + 70, cell["y"] + 45), [c["id"]], (cell["x"], cell["y"]))

# --- page ----------------------------------------------------------------------------------------
groups = []
for g in sorted(dict.fromkeys(i["group"] for i in ITEMS), key=lambda g: (g.startswith("Б"), g)):
    cards = []
    for i in (i for i in ITEMS if i["group"] == g):
        cards.append(f"""<section class=card id="{i['id']}"><h3><b>{i['id']}</b> {html.escape(i['title'])}</h3>
<p class=q>{html.escape(i['q'])}</p><p class=o>У нас: {html.escape(i['ours'])}</p>
<div class=pair><figure><figcaption>оригінал</figcaption><img src="data:image/jpeg;base64,{i['orig']}"></figure>
<figure><figcaption>що в нас вийшло</figcaption><img src="data:image/jpeg;base64,{i['mine']}"></figure></div>
<div class=ans data-id="{i['id']}"><label><input type=radio name="{i['id']}" value="так"> так, вірно</label>
<label><input type=radio name="{i['id']}" value="ні"> ні</label><label><input type=radio name="{i['id']}" value="не знаю"> не знаю</label>
<input class=cm placeholder="як насправді / коментар"></div></section>""")
    groups.append(f"<h2>{html.escape(g)} <small>({len(cards)})</small></h2>" + "".join(cards))

page = f"""<!doctype html><html lang=uk><head><meta charset=utf-8><meta name=viewport content="width=device-width, initial-scale=1">
<title>Огляд етапу 1 - палітра посадок</title><style>
*{{box-sizing:border-box}}body{{margin:0;font:15px/1.45 system-ui,sans-serif;background:#111417;color:#e8ecef}}
main{{max-width:1340px;margin:auto;padding:14px}}h1{{font-size:clamp(19px,4vw,26px);margin:.2em 0}}h2{{margin:26px 0 8px;font-size:19px;border-bottom:1px solid #333;padding-bottom:4px}}
.intro{{color:#aab4bc}}.legend span{{display:inline-block;margin-right:12px}}
.card{{background:#1b2126;border-radius:10px;padding:10px 12px;margin:10px 0}}.card h3{{margin:0 0 4px;font-size:16px}}.card h3 b{{color:#ffd60a}}
.q{{margin:2px 0}}.o{{margin:2px 0 8px;color:#9fd0ff}}
.pair{{display:grid;grid-template-columns:1fr 1fr;gap:8px}}@media(max-width:720px){{.pair{{grid-template-columns:1fr}}}}
figure{{margin:0;background:#fff;border-radius:6px;overflow:auto}}figcaption{{background:#262d33;color:#ccc;font-size:13px;padding:2px 8px}}
img{{display:block;max-width:100%;height:auto;image-rendering:auto}}
.ans{{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;margin-top:8px}}.ans label{{white-space:nowrap}}
.cm{{flex:1 1 220px;min-width:180px;background:#0f1215;color:#fff;border:1px solid #3a444c;border-radius:6px;padding:6px}}
.bar{{position:sticky;bottom:0;background:#111417ee;padding:10px 0;display:flex;gap:10px;align-items:center;flex-wrap:wrap}}
button{{background:#ffd60a;color:#111;border:0;border-radius:8px;padding:9px 14px;font:inherit;font-weight:700;cursor:pointer}}
#st{{color:#9fe0a8}}textarea{{width:100%;height:120px;background:#0f1215;color:#fff;border:1px solid #3a444c;border-radius:6px;display:none}}
</style></head><body><main>
<h1>Палітра посадок - перевірка етапу 1 (версія 2)</h1>
<p class=intro>Кожна картка: ліворуч оригінал (збільшено), праворуч те саме з тим, що ми з нього отримали. Позначте «так / ні / не знаю» і, якщо треба, напишіть, як насправді. Відмітки зберігаються в цьому браузері. Наприкінці натисніть «Скопіювати відповіді» і надішліть текст мені.</p>
<p class="intro legend"><span style="color:#00aa00">■ зелене</span> клітинка знайдена, число прочитане &nbsp;
<span style="color:#ff8c00">■ помаранчеве</span> число замінене за порядком, у дужках - що прочиталось &nbsp;
<span style="color:#3c8cff">■ синє</span> клітинка добудована &nbsp; <span style="color:#e60000">○ червоне коло</span> - про що питання</p>
{''.join(groups)}
<div class=bar><button id=cp>Скопіювати відповіді</button><span id=st></span></div><textarea id=out></textarea>
</main><script>
const K='belts-stage1-review';const S=JSON.parse(localStorage.getItem(K)||'{{}}');
document.querySelectorAll('.ans').forEach(a=>{{const id=a.dataset.id,v=S[id]||{{}};
 a.querySelectorAll('input[type=radio]').forEach(r=>{{if(r.value===v.a)r.checked=true;r.onchange=()=>{{S[id]={{...S[id],a:r.value}};save()}}}});
 const c=a.querySelector('.cm');c.value=v.c||'';c.oninput=()=>{{S[id]={{...S[id],c:c.value}};save()}}}});
function save(){{localStorage.setItem(K,JSON.stringify(S));const n=Object.values(S).filter(v=>v.a).length;document.getElementById('st').textContent=n+' з {len(ITEMS)} позначено'}}
save();
document.getElementById('cp').onclick=async()=>{{const lines=[...document.querySelectorAll('.ans')].map(a=>{{const v=S[a.dataset.id]||{{}};
 return v.a||v.c?a.dataset.id+': '+(v.a||'-')+(v.c?' - '+v.c:''):null}}).filter(Boolean);
 const t='Огляд етапу 1:\\n'+(lines.join('\\n')||'(нічого не позначено)');const o=document.getElementById('out');o.value=t;o.style.display='block';
 try{{await navigator.clipboard.writeText(t);document.getElementById('st').textContent='скопійовано '+lines.length+' рядків'}}catch(e){{o.select();document.getElementById('st').textContent='виділіть текст нижче і скопіюйте'}}}};
</script></body></html>"""
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(page)
print(OUT, len(ITEMS), "items", OUT.stat().st_size // 1024, "KB")
