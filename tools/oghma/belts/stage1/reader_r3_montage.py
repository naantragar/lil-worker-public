"""Reader r3: build x4 label montages for confusable-glyph checks (pixels only)."""
from PIL import Image, ImageDraw
SRC = '/var/lib/upstream-sat/belts/src/p38-0707.jpg'
OUT = '/var/lib/upstream-sat/belts/work/stage1/reader_r3/'
im = Image.open(SRC).convert('RGB')
# name, cx, cy, orient (h/v), nchars  -- centres are my tile estimates
L = [
 ('BOKAL',240,1160,'h',6),('MARMELAD',267,1275,'h',9),('NEAPOL',102,1330,'v',8),('SHTAMP',270,1377,'v',6),
 ('KARAPUZ',177,1400,'h',8),('DEKLAR',375,1422,'h',11),('KOLDUN',560,1407,'v',7),('KAMIN',122,1532,'v',6),
 ('PRICHESKA',230,1550,'v',9),('DYATEL',335,1560,'v',6),('ZANOZA',517,1550,'v',7),('ZADVIZHKA',630,1555,'v',9),
 ('FENIKS',665,1165,'v',7),('KORABL',722,1180,'v',8),('MANEZH',840,1202,'v',6),('PORTFEL',915,1192,'v',9),
 ('EZHEVIKA',705,1267,'h',8),('OMLET',1047,1245,'v',6),('DISK',1020,1415,'v',5),('GAMAK',845,1435,'h',6),
 ('GRANAT',985,1555,'v',7),('KIL',1097,1547,'h',5),('KRENDEL',1366,1205,'v',9),('GRANATA',1550,1222,'h',8),
 ('VOISKO',1665,1187,'v',7),('PLATIE',1455,1295,'h',7),('ZORYA',1322,1360,'h',5),('PRAPOR',1342,1495,'v',7),
 ('PARKOVKA',1400,1465,'v',9),('BUKVA',1590,1375,'v',6),('AIST1',1595,1452,'v',5),('BALKON',1770,1327,'h',7),
 ('APOLLON',1830,1432,'v',8),('NOZHNITSY',1720,1510,'h',9),('PUDEL',1972,1155,'v',8),('DACHA',2097,1157,'v',5),
 ('KRASITEL',2227,1167,'d',10),('AFINY',2255,1180,'d',6),('PAST',2355,1227,'d',6),('ABSENT',2537,1265,'h',7),
 ('IZDELIE',2520,1302,'d',8),('LINKOR',2327,1287,'h',7),('MASKA',2350,1332,'d',6),('KISTOCHKA',2192,1375,'v',9),
 ('NAKONECHNIK',2320,1437,'h',11),('BREVNO',455,1627,'h',7),('DESNITSA',590,1645,'h',8),('BALERINA',355,1755,'d',9),
 ('KVASHNYA',360,1847,'h',7),('OVOSHCH',465,1792,'v',6),('PLITA',575,1795,'v',6),('KASKA',635,1832,'h',6),
 ('MOTOR',680,1795,'v',6),('GRADUSNIK',542,1895,'v',10),('PUNKT',405,2000,'v',6),('POKRYVALO',650,1985,'v',10),
 ('GNOM',712,1625,'v',5),('PEDAL',770,1835,'h',6),('SEDLO',932,1800,'v',6),('GARDINA',765,1940,'v',8),
 ('KREISER',992,1962,'h',8),('NARUCHNIK',1120,1705,'h',9),('PLED',1247,1740,'v',5),('VOLNA',1310,1742,'v',6),
 ('KEMBRIDZH',1365,1737,'v',9),('ZERNO',1355,1922,'h',6),('KRYSHA',1480,1805,'v',6),('SHLYUPKA',1547,1595,'v',8),
 ('TEATR',1660,1640,'d',6),('KARIKATURA',1677,1857,'v',11),('TEMNITSA',1790,1620,'v',8),('VOSK',1852,1625,'v',5),
 ('KUMYS',1890,1875,'v',6),('FIRMA',1825,1985,'h',5),('KRUZHKA',1952,1615,'v',7),('GRELKA',2130,1635,'v',7),
 ('MOTYLEK',2285,1610,'v',8),('APTEKA',2450,1570,'v',7),('VATNIK',2072,1762,'h',7),('ZHELEZO',2010,1832,'v',7),
 ('LINZA',2210,1882,'v',6),('OGOROD',2135,1935,'h',7),('VOLEIBOL',2367,1925,'d',9),('BASHMACHEK',2485,1952,'d',10),
 ('LAKEI',805,2087,'h',6),('FONTAN',782,2132,'h',7),('ZHUK',885,2072,'v',4),('REVOLVER',1175,2125,'v',10),
 ('MANTIYA',1280,2070,'v',7),('ASKORBINKA',1462,2170,'v',11),('FON',1615,2037,'d',4),('BERET',1810,2115,'v',6),
 ('MASHINA',1747,2222,'h',7),('BILET',1922,2082,'v',5),('AIST2',2080,2192,'v',5),('PORTRET',2227,2032,'h',8),
 ('LITSEI',2207,2132,'v',6),('KOLOBOK',2262,2257,'v',8),('ADAPTER',2505,2140,'h',8),
]
tiles = []
for n, cx, cy, o, k in L:
    ln = k * 13 + 30
    if o == 'h':
        b = (cx - ln // 2, cy - 16, cx + ln // 2, cy + 16)
    elif o == 'v':
        b = (cx - 16, cy - ln // 2, cx + 16, cy + ln // 2)
    else:
        b = (cx - ln // 2, cy - ln // 2, cx + ln // 2, cy + ln // 2)
    c = im.crop(b)
    if o == 'v':
        c = c.rotate(-90, expand=True)
    c = c.resize((c.width * 3, c.height * 3), Image.LANCZOS)
    tiles.append((n, c))
# pack into sheets of max width 1400
sheets, cur, y, row, x, rh = [], None, 0, [], 0, 0
W = 1400
def flush(rows):
    H = sum(h for _, h in rows) + 10 * len(rows)
    s = Image.new('RGB', (W, H), 'white'); yy = 0
    for items, h in rows:
        for xx, n, c in items:
            s.paste(c, (xx, yy + 14)); ImageDraw.Draw(s).text((xx, yy), n, fill=(255, 0, 0))
        yy += h + 10
    return s
rows, items = [], []
for n, c in tiles:
    if x + c.width > W and items:
        rows.append((items, rh + 14)); items, x, rh = [], 0, 0
    items.append((x, n, c)); x += c.width + 10; rh = max(rh, c.height)
rows.append((items, rh + 14))
acc, H, idx = [], 0, 0
for r in rows:
    if H + r[1] > 1300 and acc:
        flush(acc).save(f'{OUT}labels_{idx}.png'); idx += 1; acc, H = [], 0
    acc.append(r); H += r[1] + 10
flush(acc).save(f'{OUT}labels_{idx}.png')
print(idx + 1)
