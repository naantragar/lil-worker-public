#!/usr/bin/env python3
"""Stage 1 judge, steps 4-5: link every final label to a detector chain and reconcile the
printed ranges the readers saw with the detector's chain.

Inputs : judge work dir match.json (judge_match.py), corpus.json (judge_corpus.py),
         knowledge/upstream/belts/data/stage1/chains_v1.json (detector).
Outputs: knowledge/upstream/belts/data/stage1/names_v1.tsv   (one row per label instance)
         /var/lib/upstream-sat/belts/work/stage1/judge/link.json (chain-level reconciliation)

Linking (pixel space): candidate chains have a cell within LINK_PX of the label centre;
score = distance - bonuses for the readers' first/last number being on the chain. A link
is `ambiguous` when the runner-up is within AMBIG_PX of the best score and also carries
the readers' numbers. Several labels may share a chain (ЛЮК/БИВЕНЬ, ЯТАГАН x2 ...).
"""
from __future__ import annotations

import json
import math
import re
from collections import defaultdict

REPO = "~/lil_worker"
D = f"{REPO}/knowledge/upstream/belts/data/stage1"
WORK = "/var/lib/upstream-sat/belts/work/stage1/judge"
LINK_PX, AMBIG_PX = 85.0, 12.0
JOIN_STEPS, JOIN_DEG = 6.0, 35.0  # ASSUMED thresholds for joining detector pieces
CW = f"{WORK}/crops"

# judge decisions on spelling disagreements (crop paths are the evidence)
DECIDE = {
    "МАШИННИСТ": ("МАШИНИСТ", "A", f"judge: upright crop {CW}/z_mashinnist_up.png shows 8 letters, one Н; "
                  "R2 doubled the Н on the rotated label; corpus МАШИНИСТ 40 / МАШИННИСТ 0"),
    "ОБЪЕКТИВ": ("ОБЬЕКТИВ", "A", f"judge: {CW}/sheet_00.png #10 and upright_00 #10 show Ь with no Ъ hook; "
                 "R1 had normalised the spelling in its name column while noting 'printed ОБЬЕКТИВ'"),
    "НАВИГАТОР": ("НАВИГА…", "C", f"judge: {CW}/z_naviga_edge.png - word cut by the sheet edge after НАВИГА(Т); "
                  "НАВИГАТОР is ASSUMED, not read"),
    "ШТАБ?": ("…ТАБ", "C", f"judge: {CW}/z_tab_edge.png - only ТАБ visible, start cut by the sheet edge; "
              "ШТАБ is a guess"),
}
TRUNC = {"?ГА": ("?ГА", "C", f"judge: {CW}/z_ga_edge.png - one letter (А) partly visible at the sheet edge; unreadable"),
         "?НАЛ": ("?НАЛ", "C", f"judge: {CW}/z_nal_rot.png - НАЛ legible, the first letter(s) are erased "
                  "(not the sheet edge); КАНАЛ is a guess")}
# meaningful near-misses (printed spelling differs from a corpus spelling of the same word)
NEAR_NOTE = {
    "ОБЬЕКТИВ": "corpus ОБЪЕКТИВ 81 vs ОБЬЕКТИВ 10 (printed form is used in marks)",
    "ПАНЦЫРЬ": "corpus ПАНЦИРЬ 61 vs ПАНЦЫРЬ 6",
    "КИМАНО": "corpus КИМАНО 11 vs КИМОНО 6 (printed form is used in marks)",
    "ВОДОРОТ": "0 hits; ВОДОВОРОТ 0, ВОДОРОД 10",
    "ГРУГ": "0 exact, ГРУГА 3; ДРУГ/КРУГ/ГРУЗ frequent",
    "АМППЕНДИЦИТ": "0 hits; АППЕНДИЦИТ 2",
    "ПЕРЕСКОП": "0 hits; ПЕРИСКОП 0",
    "КОЛИБРИ": "corpus КАЛИБРИ 59 vs КОЛИБРИ 9",
    "СЕРЬГА": "corpus СЕРЕГА 55 / СЕРГА 27 (a name, not the same word)",
    "ПЕЩЕРА": "corpus ПЕЧЕРА 55 (Ukrainian form)",
    "ЗОРЯ": "corpus ЗАРЯ 2362 vs ЗОРЯ 244",
    "БАЛЛОН": "corpus БАЛОН 437 vs БАЛЛОН 81",
}

C1, C2, C3 = f"{CW}/case_00.png", f"{CW}/case_01.png", f"{CW}/case_02.png"
C4, C5, C6 = f"{CW}/case_03.png", f"{CW}/case2_00.png", f"{CW}/case3_00.png"

# Labels the automatic linker got wrong, fixed by eye on the case sheets (pieces in printed order).
MANUAL_LINK = {
    ("ПЕСОК", 4693, 540): (["c0125"], f"ПЕСОК and ЭКСТРИМ label ONE chain 1-22 (R1 right); МОНСТЕР is c0124; {C3} #56, {C5} #6"),
    ("ЛИСИЦА", 2830, 881): (["c0169"], f"ЛИСИЦА is the E row c0169; c0170 is КАМЕРА's column; {C4} #69"),
    ("ДИСК", 1020, 1415): (["c0280", "c0281"], f"ДИСК#2 is the column c0280(1-2)+c0281(4-11), cell 3 visible but "
                           f"unchained; c0288 is ГАМАК; {C4} #68"),
    ("ПИРАМИДА", 4310, 515): (["c0110", "c0099", "c0087"], f"ПИРАМИДА 1-12 = three detector pieces, 8 claimed twice "
                              f"(c0099 inferred 8 = c0087 detected 8); КОНТОРА is c0109; {C3} #57"),
    ("КОЛДУН", 560, 1407): (["c0287", "c0241"], f"КОЛДУН turns W at the top: c0241 (16-18) is its tail, 16 "
                            f"claimed by both pieces; {C2} #37, {C4} #65"),
    ("ПАРКОВКА", 1400, 1465): (["c0289", "c0300"], f"diagonal 1-6 then row: c0300's first box READS 7 (detector "
                               f"put it at 8); no 8 printed between 7 and 9; {C5} #1"),
    ("ЗЕРНО", 1355, 1922): (["c0367", "c0368"], f"faded row split by the detector; 12 at the КЕМБРИДЖ crossing; {C3} #46"),
    ("ФОН", 1615, 2037): (["c0394", "c0385", "c0374", "c0384", "c0402"], f"irregular block in 5 pieces + 2 orphan "
                          f"'20' boxes; 12-14 not seen; {C4} #67"),
    ("ЗОЛА", 2945, 525): (["c0080", "c0118"], f"column 1-15 turns E as 16-19 (R1 right, R2 stopped at 15); {C6} -, {C5} #8"),
    ("ИНТЕРНЕТ", 3490, 940): (["c0192", "c0181"], f"ИНТЕРНЕТ 1-50 is one row with the ОСЕЛ label near 36-47 "
                              f"(R2 right); c0192's cell '7' is really БИЗОН 1; {C2} #29, {C4} #62"),
    ("ОСЕЛ", 4230, 901): (["c0192", "c0181"], "second label on the ИНТЕРНЕТ row"),
    ("ВОДОРОТ", 4485, 645): ([], f"NO detector chain: ФАРАОН and ВОДОРОТ are two parallel diagonals 1-5; c0142 is "
                             f"ФАРАОН; ВОДОРОТ's 1-3 are orphan boxes (4516,678) (4504,666) (4491,655), 4-5 not "
                             f"detected; {CW}/z_vodorot_up.png"),
}

# Range decisions after looking at every detector/reader disagreement (verdict, first, last, why).
# verdict: readers = detector lost cells that ARE printed (they become inferred cells);
#          detector = readers over-read; exception = printed sequence is irregular, kept as printed;
#          owner = cannot be settled from the pixels.
RD = "readers"
DECISION = {
    "АЛЖИР": (RD, 3, 14, f"14 is the shared junction box with ЛАСТОЧКА 9 (detector gave it to ЛАСТОЧКА as inferred); {C1} #0"),
    "АНГОЛА": (RD, 4, 14, f"14 is the junction box shared with ЛАСТОЧКА 14; {C1} #1"),
    "СТИЛИСТ": (RD, 1, 8, f"box 1 visible = orphan (4131,144) read 1; {C1} #3"),
    "ТЕЛЕФОНИСТ": (RD, 1, 22, f"21, 22 visible after 20 (row turns up-right); {C1} #4"),
    "КУРАТОР": (RD, 1, 14, f"14 cut by the sheet edge, partly visible; {C1} #5"),
    "ДНЕВНИК": (RD, 1, 11, f"11 visible at the top of the column; {C1} #6"),
    "САБЛЯ": (RD, 1, 5, f"R2 right (1-5), R1 '~9' over-read; 1 sits in the ЛАФЕТ/ВКЛАДЫШ crossing; {C1} #7-8"),
    "ЛАФЕТ": (RD, 1, 9, f"R2 right (1-9); R1's 16 is СОШКА 16 abutting ЛАФЕТ 9; 1 at the САБЛЯ crossing; {C1} #9-10"),
    "ЯСТРЕБ": (RD, 1, 9, f"1 at the ЧИЖ crossing; {C1} #11"),
    "ДОК": (RD, 1, 5, f"5 at the crossing with the СУНДУК row; {C1} #12"),
    "КАСТЕТ@2125,640": (RD, 1, 16, f"16 at the ВСПЫШКА crossing; {C1} #13"),
    "ЭКСТРИМ": (RD, 1, 22, f"chain 1-22 labelled ПЕСОК (start) and ЭКСТРИМ (15-22); box 1 shared with МОНСТЕР 1 (ASSUMED); {C3} #56"),
    "ПЕСОК": (RD, 1, 22, "same chain as ЭКСТРИМ (ПЕСОК sits on cells ~1-9)"),
    "ГЕПАРД": (RD, 1, 15, f"15 cut by the sheet edge; {C1} #16"),
    "СУНДУК": (RD, 1, 57, f"1 = corner box shared with ЛЮК 1 (R1 note); {C1} #17"),
    "СУДЬЯ": (RD, 1, 12, f"12 = crossing box shared with БИЗОН 20 (detector inferred БИЗОН 20 there); {C1} #18"),
    "КОЙКА": (RD, 1, 8, f"8 at the ФАРАОН crossing; {C1} #19"),
    "ВЯЗАНКА": (RD, 1, 10, f"10 visible at the ИНТЕРНЕТ junction; {C2} #20"),
    "ТУНЕЦ": ("owner", 1, 10, f"10 visible at x 4850; R2's 11 would sit on the sheet edge, R1's 7 is wrong; {C2} #21"),
    "ЛИНКОР@92,897": ("detector", 1, 18, f"column runs on unbroken to 18; BOTH readers stopped at 16; {C2} #22"),
    "ГАМБУРГЕР": (RD, 1, 13, f"13 at the ЗНАМЕНИЕ-row crossing; {C2} #23"),
    "РАК": (RD, 1, 11, f"detector's 12 is a reassigned box that READS 22 (the crossing row) - false extension; {C2} #24"),
    "БИЗОН": (RD, 1, 23, f"1 = the box the detector put in ИНТЕРНЕТ (c0192 '7'); {C2} #25"),
    "КАЛЬМАР": (RD, 1, 8, f"1 visible at the top, 2 under the ЯГНЕНОК row; {C2} #26"),
    "ШКАФ": (RD, 1, 6, f"1 visible at the crossing; {C2} #27"),
    "ОВСЯНКА": (RD, 1, 22, f"22 visible, offset below 21; {C2} #28"),
    "ИНТЕРНЕТ": (RD, 1, 50, "one row 1-50 (R2), joined c0192+c0181"),
    "ОСЕЛ@4230,901": (RD, 1, 50, "label on the ИНТЕРНЕТ row 1-50"),
    "АФГАНИСТАН": ("owner", 1, 20, f"R1 29, R2 19, detector 20 (with printed skip 13->15); the row merges with ПУДИНГ "
                   f"around 15-22 and I could not separate them by eye; {C2} #30, {C4} #60, {C6} #3"),
    "ПАНДА": (RD, 1, 22, f"1 visible under АФГАНИСТАН 5; {C2} #31"),
    "КОСМОДРОМ": ("exception", 1, 9, f"printed 1-9; the next box is БАРЬЕР 11; R2's 10 and R1's 11 are not visible "
                  f"(R2 itself marked 10 as assumed hidden); {C6} #4"),
    "ДИСК@102,1140": (RD, 1, 5, f"2 visible, 1 hidden under the ?НАЛ column (R2 note); {C2} #33"),
    "БОКАЛ": (RD, 1, 40, f"1-4 printed; detector misread 2-4 as a separate W chain c0239 '8-10' and left 1 as an "
              f"orphan (184,1167); {C2} #34, {C4} #64"),
    "МАСКА": (RD, 1, 21, f"1 at the КРАСИТЕЛЬ crossing (detector put КРАСИТЕЛЬ inferred 14-15 there); {C2} #35"),
    "ГРУША": ("detector", 1, 12, f"column is 1-12; the '18' under it is АМППЕНДИЦИТ 18 (row 15-20). BOTH readers "
              f"took it as ГРУША 18; {C6} #0-1, {C2} #36"),
    "КОЛДУН": (RD, 1, 18, f"turns W: 17, 18 = c0241; {C2} #37"),
    "ПАРКОВКА": ("exception", 1, 16, f"R2 right; printed 1-7 then 9-16, NO 8 printed (or hidden); detector called the "
                 f"'7' box 8; {C5} #1"),
    "ПЕТУХ": ("owner", 1, 15, f"loop cut by the sheet edge; R1 1-15, R2 2-13+, detector 2-12 + c0276; {C2} #39-40"),
    "ШЛЮПКА": (RD, 1, 15, f"15 visible, offset below 14; {C6} #5"),
    "ПРИЧЕСКА": (RD, 1, 12, f"detector's 13 is a reassigned crossing box - false extension; {C3} #42"),
    "ЗАДВИЖКА": (RD, 1, 12, f"1 under the ДЕСНИЦА row crossing; {C3} #43"),
    "ТЕАТР": (RD, 1, 13, f"1 visible at the top of the diagonal; {C3} #44"),
    "МОТОР": (RD, 1, 11, f"detector's 12 is ГНОМ 1 reassigned - false extension; {C3} #45"),
    "ЗЕРНО": (RD, 1, 24, f"faded row; 12 at the КЕМБРИДЖ crossing and 24 not found by the detector; {C3} #46"),
    "ФОН": ("exception", 1, 24, f"irregular block; '20' printed twice (two orphan boxes), 12-14 seen by nobody; {C4} #67"),
    "БУКЛЕТ": (RD, 1, 12, f"1 at the УЛЕЙ crossing; {C3} #49"),
    "ПОКРЫВАЛО": (RD, 1, 25, f"1, 2 visible, detector started at 3; {C3} #50"),
    "АСКОРБИНКА": ("exception", 1, 15, f"two columns 1-8 down / 9-15 up; the box after 12 READS 15 (detector called it "
                   f"13): 13-14 not seen - printed skip or hidden; 1 at the top is faint; {C3} #51-52, {C5} #0"),
    "МАНТИЯ": (RD, 1, 14, f"1 = orphan (1224,2204) read 1, beside another chain's 1; {C3} #53"),
    "ВИТРАЖ": (RD, 1, 20, f"20 = crossing box with the КАПЛЯ row; {C3} #54"),
    "ЗОРЯ": (RD, 1, 13, f"detector's 14 is a reassigned box - false extension; {C3} #55"),
    "ЗОЛА@2945,525": (RD, 1, 19, "1-15 then E 16-19 (c0118), R1 right"),
    "ВОДОРОТ": (RD, 1, 5, "detector missed the whole chain (3 orphan boxes + 2 undetected); both readers 1-5"),
    "ЛИСИЦА": (RD, 1, 14, f"1 hidden under the КИПАРИС label/column at the row start (blind reader: 'first cell number hidden'); {C4} #69"),
    "ПОВАР": ("owner", 1, 13, f"two '8's meet one '9': ПОВАР 8 (4027,34) and the unlabeled pond diagonal's 8 (4035,59); "
              f"both readers continue ПОВАР to 13, the detector continues the pond diagonal (c0018 3-12); "
              f"{CW}/z_pond_region.png, {C5} #2-3"),
    "СТАНЦИЯ": ("readers", 1, 14, "parallel pair with ФИГУРА: СТАНЦИЯ = the NE diagonal c0190, ФИГУРА = c0195 (by label "
                f"side, ASSUMED); the box (4723,886) is claimed as 8 by both - it fits c0190; c0195's own 8 not found; {C3} #58"),
}


def num(s, kind):
    """Reader number string -> (int|None, open_ended)."""
    if s is None:
        return None, False
    s = str(s).strip()
    m = re.search(r"\d+", s)
    if not m:
        return None, False
    return int(m.group()), ("+" in s or "?" in s or "~" in s or ".." in s)


def r1_range(cells):
    c = cells.replace("seen", "").strip()
    m = re.match(r"^~?(\d+)\s*-\s*(\d+)", c)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.match(r"^\.\.(\d+)", c)
    if m:
        return None, int(m.group(1))
    m = re.match(r"^~?(\d+)\+?$", c)
    if m:
        return 1, int(m.group(1))
    return None, None


def main():
    m = json.load(open(f"{WORK}/match.json"))
    corpus = json.load(open(f"{WORK}/corpus.json"))["names"]
    det = json.load(open(f"{D}/chains_v1.json"))
    chains = {c["id"]: c for c in det["chains"]}

    # ---- final label list ----
    labels = []
    for p in m["pairs"]:
        a, b = p["r1"], p["r2"]
        grp = [b] + b.get("dups", [])
        f2 = [num(g["first"], "f")[0] for g in grp if num(g["first"], "f")[0] is not None]
        l2 = [num(g["last"], "l")[0] for g in grp if num(g["last"], "l")[0] is not None]
        r1f, r1l = r1_range(a["cells"])
        rec = dict(x=round(b["x"]), y=round(b["y"]), r1=a["name"], r2=b["norm"], r1xy=(a["x"], a["y"]),
                   r1_range=(r1f, r1l), r2_range=(min(f2) if f2 else None, max(l2) if l2 else None),
                   r2_open=any(num(g["last"], "l")[1] for g in grp),
                   r2_dir=b["direction"], r2_shape=b["shape"], r1_shape=a["direction"], leg2=b["leg"],
                   notes=[x for x in (a["note"], b["note"]) if x], srcs=b["srcs"])
        if p["kind"] == "agree":
            rec.update(name=a["norm"], leg="A" if b["leg"] in ("A", "B", "") else b["leg"], agree="yes",
                       decided_by="R1=R2; judge viewed the label (crops/sheet_*.png" +
                       (", upright_*.png)" if True else ")"))
        else:
            key = b["norm"] if b["norm"] in DECIDE else a["norm"]
            nm, lg, why = DECIDE[key]
            rec.update(name=nm, leg=lg, agree="no", decided_by=why)
        labels.append(rec)
    for b in m["only2"]:
        if b["norm"].startswith("("):
            continue
        f, l = num(b["first"], "f")[0], num(b["last"], "l")[0]
        rec = dict(x=round(b["x"]), y=round(b["y"]), r1="-", r2=b["norm"], r1xy=None, r1_range=(None, None),
                   r2_range=(f, l), r2_open=num(b["last"], "l")[1], r2_dir=b["direction"], r2_shape=b["shape"], r1_shape="", leg2=b["leg"],
                   notes=[b["note"]] if b["note"] else [], srcs=b["srcs"])
        if b["norm"] in TRUNC:
            nm, lg, why = TRUNC[b["norm"]]
            rec.update(name=nm, leg=lg, agree="r2_only", decided_by=why)
        else:  # second printed label of a chain; R1 recorded it only in a note
            rec.update(name=b["norm"], leg="A", agree="r2_only(R1 note)",
                       decided_by="R2 row; R1 note 'label printed twice'; judge viewed it (sheet_00 #6/#7)")
        labels.append(rec)
    for r in m["only1"]:
        assert r["norm"].startswith("("), r  # R1-only rows are all unlabeled chains
    # ?НАЛ is in both readings
    for L in labels:
        if L["name"] == "?НАЛ":
            L.update(leg="C", decided_by=TRUNC["?НАЛ"][2])

    # ---- link labels to chains (a printed chain may be several detector pieces) ----
    def endpt(c, which):
        x = c["cells"][0 if which == "first" else -1]
        return x["x"], x["y"]

    def step_px(c):
        cs = c["cells"]
        if len(cs) < 2:
            return 20.0
        ds = sorted(math.hypot(a["x"] - b["x"], a["y"] - b["y"]) for a, b in zip(cs, cs[1:]))
        return ds[len(ds) // 2]

    def joinable(a, b):
        """b continues a (b.first == a.last + 1): the gap is at most JOIN_STEPS cell steps and,
        when a has >= 2 cells, b's first cell lies within JOIN_DEG of a's extrapolated direction."""
        e, s0 = endpt(a, "last"), endpt(b, "first")
        gap = math.hypot(s0[0] - e[0], s0[1] - e[1])
        st = step_px(a)
        if gap > JOIN_STEPS * st:
            return False
        if len(a["cells"]) >= 2 and gap > 1.6 * st:
            p = a["cells"][-2]
            v1 = (e[0] - p["x"], e[1] - p["y"])
            v2 = (s0[0] - e[0], s0[1] - e[1])
            cosang = (v1[0] * v2[0] + v1[1] * v2[1]) / (math.hypot(*v1) * math.hypot(*v2) + 1e-9)
            if cosang < math.cos(math.radians(JOIN_DEG)):
                return False
        return True

    def extend(p, r_first, r_last):
        """Union of piece p with +1 continuation pieces, only as far as the readers' range needs."""
        U = [p]
        while r_last is not None and U[-1]["last"] < r_last:
            e = endpt(U[-1], "last")
            nxt = [q for q in det["chains"] if q["first"] == U[-1]["last"] + 1 and q not in U
                   and joinable(U[-1], q)]
            if not nxt:
                break
            U.append(min(nxt, key=lambda q: math.hypot(endpt(q, "first")[0] - e[0], endpt(q, "first")[1] - e[1])))
        while r_first is not None and U[0]["first"] > r_first:
            e = endpt(U[0], "first")
            prv = [q for q in det["chains"] if q["last"] == U[0]["first"] - 1 and q not in U
                   and joinable(q, U[0])]
            if not prv:
                break
            U.insert(0, min(prv, key=lambda q: math.hypot(endpt(q, "last")[0] - e[0], endpt(q, "last")[1] - e[1])))
        return U

    def cand(L):
        out = []
        f = [v for v in (L["r1_range"][0], L["r2_range"][0]) if v]
        la = [v for v in (L["r1_range"][1], L["r2_range"][1]) if v]
        for c in det["chains"]:
            d = min(math.hypot(x["x"] - L["x"], x["y"] - L["y"]) for x in c["cells"])
            if d > LINK_PX:
                continue
            U = extend(c, min(f) if f else None, max(la) if la else None)
            lo, hi = U[0]["first"], U[-1]["last"]
            hit_f = any(lo <= v <= hi for v in f)
            hit_l = any(lo <= v <= hi for v in la)
            ex_f, ex_l = any(v == lo for v in f), any(v == hi for v in la)
            s = d - 30 * ex_f - 30 * ex_l - 10 * (hit_f and hit_l)
            out.append(dict(id="+".join(q["id"] for q in U), pieces=[q["id"] for q in U], d=round(d, 1),
                            score=round(s, 1), hit_f=hit_f, hit_l=hit_l, exact=ex_f and ex_l, first=lo, last=hi))
        best = {}
        for o in sorted(out, key=lambda z: z["score"]):
            best.setdefault(o["id"], o)
        return sorted(best.values(), key=lambda z: z["score"])

    for L in labels:
        cs = cand(L)
        L["cands"] = cs[:3]
        if not cs:
            L["chain"], L["pieces"], L["link"] = None, [], "none"
            continue
        b = cs[0]
        L["chain"], L["pieces"] = b["id"], b["pieces"]
        amb = [c for c in cs[1:] if c["score"] - b["score"] <= AMBIG_PX and (c["hit_f"] and c["hit_l"])
               and not set(c["pieces"]) & set(b["pieces"])]
        L["link"] = "ambiguous" if amb else ("range" if (b["hit_f"] and b["hit_l"]) else "proximity")
        L["alt"] = [c["id"] for c in amb]
        for (nm, mx, my), (ps, why) in MANUAL_LINK.items():
            if L["name"] == nm and abs(L["x"] - mx) <= 40 and abs(L["y"] - my) <= 40:
                L["auto_link"] = (L["chain"], L["link"])
                L["pieces"], L["chain"], L["link"], L["alt"] = ps, "+".join(ps), "manual", []
                L["manual_why"] = why

    # ---- printed chains = detector pieces joined by the labels' +1 continuations ----
    parent = {}

    def find(a):
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for L in labels:
        for q in L["pieces"]:
            find(q)
        for q in L["pieces"][1:]:
            parent[find(q)] = find(L["pieces"][0])
    comp = defaultdict(set)
    for q in list(parent):
        comp[find(q)].add(q)
    piece2chain = {}
    joins = []
    for root, ps in comp.items():
        ps = sorted(ps, key=lambda q: chains[q]["first"])
        cid = "+".join(ps)
        piece2chain.update({q: cid for q in ps})
        if len(ps) == 1:
            continue
        P = [chains[q] for q in ps]
        cells = [x for c in P for x in c["cells"]]
        a, z = cells[0], cells[-1]
        ang = math.degrees(math.atan2(-(z["y"] - a["y"]), z["x"] - a["x"])) % 360
        comp_dir = ["E", "NE", "N", "NW", "W", "SW", "S", "SE"][int(((ang + 22.5) % 360) // 45)]
        gaps = [(p1["id"], p1["last"], p2["id"], p2["first"]) for p1, p2 in zip(P, P[1:])]
        manual = any(L.get("manual_why") and set(L["pieces"]) & set(ps) for L in labels)
        joins += [dict(chain=cid, after=g[0], n=g[1], before=g[2], m=g[3], how="manual (judge, crop-checked)" if manual else "judge: +1 sequence across a gap "
                       "(next piece starts at n+1 within 6 cell steps, on the previous direction +-35 deg), driven by the readers' printed range")
                  for g in gaps]
        chains[cid] = dict(id=cid, first=P[0]["first"], last=P[-1]["last"], cells=cells,
                           inferred=sorted({i for c in P for i in c["inferred"]}),
                           violations=[v for c in P for v in c["violations"]],
                           shape=next((c["shape"] for c in P if c["shape"] != "line"), "line"),
                           direction=comp_dir, strict_plus1=all(c["strict_plus1"] for c in P) and
                           all(p2["first"] == p1["last"] + 1 for p1, p2 in zip(P, P[1:])), pieces=ps)
    for L in labels:
        if L["pieces"]:
            L["chain"] = piece2chain[L["pieces"][0]]
    for q in list(piece2chain):
        if piece2chain[q] != q:
            chains.pop(q, None)

    # ---- chain-level reconciliation ----
    by_chain = defaultdict(list)
    for L in labels:
        if L["chain"]:
            by_chain[L["chain"]].append(L)
    recon = {}
    for cid, c in chains.items():
        Ls = by_chain.get(cid, [])
        # values each reading gave for the chain's first / last number (several labels: union)
        f1 = [L["r1_range"][0] for L in Ls if L["r1_range"][0]]
        l1 = [L["r1_range"][1] for L in Ls if L["r1_range"][1]]
        f2 = [L["r2_range"][0] for L in Ls if L["r2_range"][0]]
        l2 = [L["r2_range"][1] for L in Ls if L["r2_range"][1]]
        R1 = (min(f1) if f1 else None, max(l1) if l1 else None)
        R2 = (min(f2) if f2 else None, max(l2) if l2 else None)
        open2 = any(L["r2_open"] for L in Ls)
        st, missing, verdict = [], [], "agree"
        for k, (dv, a1, a2) in enumerate(((c["first"], R1[0], R2[0]), (c["last"], R1[1], R2[1]))):
            end = "first" if k == 0 else "last"
            vals = [v for v in (a1, a2) if v is not None]
            if not vals or dv in vals:
                if vals and any(v != dv for v in vals):
                    st.append(f"{end}: det {dv} = {'R2' if a2 == dv else 'R1'}, other reading {a1 if a2 == dv else a2}")
                continue
            if k == 1 and open2 and a2 is not None and dv >= a2:
                st.append(f"last: det {dv}, R2 saw >= {a2} (open)")
                continue
            verdict = "differ"
            st.append(f"{end}: det {dv}, R1 {a1}, R2 {a2}")
            lo = min(vals)
            hi = max(vals)
            if k == 0 and lo < dv:
                missing += list(range(lo, dv))
            if k == 1 and hi > dv:
                missing += list(range(dv + 1, hi + 1))
        recon[cid] = dict(labels=[L["name"] for L in Ls], det=(c["first"], c["last"]), R1=R1, R2=R2,
                          det_inferred=c["inferred"], reader_only=missing, status="; ".join(st) or "agree",
                          verdict=verdict if Ls else "unlabeled", violations=c["violations"], shape=c["shape"],
                          direction=c["direction"], strict=c["strict_plus1"], pieces=c.get("pieces", [cid]),
                          end_src=(c["cells"][0]["src"], c["cells"][-1]["src"]),
                          ends_xy=((c["cells"][0]["x"], c["cells"][0]["y"]), (c["cells"][-1]["x"], c["cells"][-1]["y"])))

    # ---- homonyms ----
    chains_by_name = defaultdict(set)
    for L in labels:
        chains_by_name[L["name"]].add(L["chain"])

    # ---- TSV ----
    rows = []
    for L in sorted(labels, key=lambda z: (z["y"] // 300, z["x"])):
        c = chains.get(L["chain"]) if L["chain"] else None
        rc = recon.get(L["chain"]) if c else None
        cn = L["name"].replace("…", "").replace("?", "")
        cv = corpus.get(L["name"]) or {}
        flags = []
        if L["leg"] == "C":
            flags.append("unreadable_or_truncated")
        if len(chains_by_name[L["name"]]) > 1:
            flags.append(f"homonym_x{len(chains_by_name[L['name']])}")
        if c and len(by_chain[L["chain"]]) > 1:
            flags.append("chain_has_" + "+".join(sorted({x['name'] for x in by_chain[L['chain']]} - {L['name']}) or ["same_name_twice"]))
        if L["link"] in ("ambiguous", "none", "proximity"):
            flags.append(f"link_{L['link']}" + (f"({','.join(L.get('alt', []))})" if L.get("alt") else ""))
        if rc and rc["verdict"] == "differ":
            flags.append("RANGE_DIFFER: " + rc["status"])
        elif rc and rc["status"] != "agree":
            flags.append("range_note: " + rc["status"])
        if rc and rc["det_inferred"]:
            flags.append(f"detector_inferred={rc['det_inferred']}")
        if c and c["violations"]:
            flags.append("printed_sequence_anomaly=" + ",".join(f"{v['prev']}->{v['n']}" for v in c["violations"]))
        if L["r1_range"] != (None, None) and L["r2_range"] != (None, None) and L["r1_range"][1] and L["r2_range"][1] \
                and L["r1_range"][1] != L["r2_range"][1]:
            flags.append(f"R1/R2 last differ {L['r1_range'][1]}/{L['r2_range'][1]}")
        if cv and cv.get("forms", 0) == 0:
            flags.append("corpus_zero")
        if L["name"] in NEAR_NOTE:
            flags.append("corpus_near: " + NEAR_NOTE[L["name"]])
        first = c["first"] if c else (L["r2_range"][0] or L["r1_range"][0])
        last = c["last"] if c else (L["r2_range"][1] or L["r1_range"][1])
        dec = DECISION.get(L["name"] + "@" + str(L["x"]) + "," + str(L["y"])) or DECISION.get(L["name"])
        if L.get("manual_why"):
            flags.append("manual_link: " + L["manual_why"])
        if dec:
            first, last = dec[1], dec[2]
            flags = [f for f in flags if not f.startswith("RANGE_DIFFER")]
            flags.append(f"RANGE_DECIDED[{dec[0]}]: {dec[3]}")
            L["decision"] = dec
        shape = c["shape"] if c else (L["r2_shape"] or "")
        if c and L["r2_shape"] in ("loop", "block") and c["shape"] != L["r2_shape"]:
            flags.append(f"shape: readers {L['r2_shape']}, detector {c['shape']}")
            shape = L["r2_shape"]
        rows.append([L["name"], L["x"], L["y"], L["chain"] or "", first if first is not None else "",
                     last if last is not None else "", c["direction"] if c else L["r2_dir"], shape, L["leg"],
                     L["agree"], L["decided_by"], "" if not cv else f"{cv['forms']} (num {cv['with_num']})",
                     " | ".join(flags)])
    hdr = ["name_as_printed", "x", "y", "chain_id", "first", "last", "direction", "shape", "legibility",
           "agree_r1_r2", "decided_by", "corpus_hits", "flags"]
    with open(f"{D}/names_v1.tsv", "w", encoding="utf-8") as f:
        f.write("# stage 1 final label list, p38-0707, judge 03.12.2026. Pixels (x right, y down). "
                "first/last/direction/shape = linked detector chain (shape overridden by readers for loops/blocks). "
                "name_as_printed drops the trailing dot(s). corpus_hits = word forms in messages.db (num = followed by a number).\n")
        f.write("\t".join(hdr) + "\n")
        for r in rows:
            f.write("\t".join(str(v).replace("\t", " ") for v in r) + "\n")
    unl = [cid for cid in chains if cid not in by_chain]
    json.dump(dict(labels=labels, recon=recon, unlinked_chains=unl, joins=joins), open(f"{WORK}/link.json", "w"),
              ensure_ascii=False, indent=1, default=str)
    from collections import Counter
    print("labels", len(labels), "links", Counter(L["link"] for L in labels))
    print("chains with labels", len(by_chain), "without", len(unl))
    print("recon", Counter(r["verdict"] for r in recon.values()))


if __name__ == "__main__":
    main()
