"""Planted-error control set for the stage-1 palette reader.

Makes 12 crops (400x300, native resolution) of real labels / cells of the p38-0707 palette.
8 of them carry a planted error (pixel edits that copy glyph pieces from elsewhere on the sheet),
4 are unmodified decoys. The answer key goes ONLY to KEY.json next to the crops.

Edits are done on a full-sheet copy, then each crop is cut from the edited sheet, so the
plant pixels are only visible in their own crop (crop boxes are checked for that below).

Ink model: alpha = clip((bg - gray) / (bg - ink_gray), 0, 1) on the source patch, composited
as out = out * (1 - a) + ink_rgb * a. Erasing = cv2.inpaint (Telea) over a dilated dark mask.
"""
import json
import os

import cv2
import numpy as np
from PIL import Image
from scipy import ndimage as nd

SRC = '/var/lib/upstream-sat/belts/src/p38-0707.jpg'
OUT = '/var/lib/upstream-sat/belts/work/stage1/plants'
CW, CH = 400, 300

orig = np.asarray(Image.open(SRC).convert('RGB')).astype(np.float32)
img = orig.copy()
gray0 = orig.mean(axis=2)


def alpha_patch(x0, y0, x1, y1, bg=245.0, ink=0.0):
    """Ink alpha of the ORIGINAL sheet in box [x0,x1) x [y0,y1)."""
    g = gray0[y0:y1, x0:x1]
    return np.clip((bg - g) / (bg - ink), 0, 1)


def ink_rgb(x0, y0, x1, y1):
    p = orig[y0:y1, x0:x1].reshape(-1, 3)
    d = p.mean(axis=1)
    return p[d <= np.percentile(d, 5)].mean(axis=0)


def paste(a, dx, dy, ink):
    """Composite alpha a with its top-left at (dx, dy) (ints)."""
    h, w = a.shape
    reg = img[dy:dy + h, dx:dx + w]
    reg[:] = reg * (1 - a[..., None]) + ink[None, None, :] * a[..., None]


def shift_sub(a, sx, sy):
    """Sub-pixel shift of an alpha patch (bilinear), patch keeps its size."""
    return np.clip(nd.shift(a, (sy, sx), order=1, mode='constant', cval=0.0), 0, 1)


def resize_alpha(a, s):
    h, w = a.shape
    im = Image.fromarray((a * 255).astype(np.uint8))
    im = im.resize((max(1, round(w * s)), max(1, round(h * s))), Image.LANCZOS)
    return np.asarray(im).astype(np.float32) / 255.0


def erase(mask_full, paper_thr=212.0, sigma=3.0):
    """Fill masked pixels with a smooth PAPER estimate: normalised Gaussian convolution over
    unmasked pixels that are light (gray > paper_thr), so nearby ink/lines are never smeared in.
    Faint paper noise is added so the patch is not unnaturally flat."""
    ys, xs = np.nonzero(mask_full)
    x0, x1 = xs.min() - 12, xs.max() + 13
    y0, y1 = ys.min() - 12, ys.max() + 13
    sub = img[y0:y1, x0:x1]
    m = mask_full[y0:y1, x0:x1]
    g = sub.mean(axis=2)
    w = ((~m) & (g > paper_thr)).astype(np.float32)
    den = nd.gaussian_filter(w, sigma)
    out = sub.copy()
    for c in range(3):
        num = nd.gaussian_filter(sub[..., c] * w, sigma)
        est = num / np.maximum(den, 1e-6)
        out[..., c] = np.where(m, est, sub[..., c])
    rng = np.random.default_rng(int(x0 * 7 + y0))
    noise = rng.normal(0, 1.0, m.shape)
    for c in range(3):
        out[..., c] = np.where(m, np.clip(out[..., c] + noise, 0, 255), out[..., c])
    img[y0:y1, x0:x1] = out


def dark_mask(x0, y0, x1, y1, thr=232, dil=1, exclude=None):
    """Full-sheet mask of pixels darker than thr in a box, dilated; exclude(xx, yy)->bool array."""
    m = np.zeros(gray0.shape, bool)
    yy, xx = np.mgrid[y0:y1, x0:x1]
    sub = gray0[y0:y1, x0:x1] < thr
    if exclude is not None:
        sub &= ~exclude(xx, yy)
    m[y0:y1, x0:x1] = sub
    if dil:
        m = nd.binary_dilation(m, iterations=dil)
        if exclude is not None:
            keep = np.zeros_like(m)
            keep[y0 - dil:y1 + dil, x0 - dil:x1 + dil] = True
            xx2, yy2 = np.meshgrid(np.arange(gray0.shape[1]), np.arange(gray0.shape[0]))
            m &= keep
            # never eat into excluded structure
            ex = np.zeros_like(m)
            ex[y0 - dil:y1 + dil, x0 - dil:x1 + dil] = exclude(
                xx2[y0 - dil:y1 + dil, x0 - dil:x1 + dil], yy2[y0 - dil:y1 + dil, x0 - dil:x1 + dil])
            m &= ~ex
    return m


BLACK = ink_rgb(2733, 759, 2752, 768)
edit_boxes = {}  # plant id -> bbox (x0,y0,x1,y1) of changed pixels, to check crop exclusivity

# ---- P_shlem: Ш -> Щ (ШЛЕМ) --------------------------------------------------------------------
# Real Щ on the sheet: ЩАВЕЛЬ (horizontal). Its descender = x 4448-4452, rows 1134-1136, hanging
# under the bottom bar (bar bottom row 1133) at the right stem (right edge x 4449/4450).
# ШЛЕМ: right stem right edge x 2750, bar bottom row 766 at the right end; cell wall starts ~771.
tail = alpha_patch(4448, 1134, 4453, 1137)
paste(tail, 4448 - 1700, 1134 - 367, BLACK)
edit_boxes['shlem'] = (2748, 767, 2753, 770)

# ---- P_lisica: second И -> Й (ЛИСИЦА) -------------------------------------------------------
# Real breve from Й of ВОЙСКО (label rotated exactly 90 deg CCW): x 1653-1657, y 1196-1202.
# Rotated back upright (rot90 k=-1) and resized to 8x3 for ЛИСИЦА's wider И (x 2840-2853,
# cap top y 872/873).
brv = np.rot90(alpha_patch(1653, 1196, 1658, 1203), -1)
brv = np.asarray(Image.fromarray((brv * 255).astype(np.uint8)).resize((8, 3), Image.LANCZOS)) / 255.0
brv = np.clip(brv * 1.6, 0, 1).astype(np.float32)
bx = 2847 - 4
paste(brv, bx, 868, BLACK)
edit_boxes['lisica'] = (bx, 868, bx + 8, 871)

# ---- P_salv: remove Ь (САЛЬВАДОР -> САЛВАДОР) ------------------------------------------------
# glyph components (thr 110): Ь 957-970, В..Р 971-1042, all y 372-387; cells start below ~y 385+.
# The cell-chain top wall runs just under the label: measured top edge y ~388 at x 955 -> ~383 at
# x 1047. Glyph mask = ink pixels strictly above that line (2 px margin), so the wall is untouched.
yy, xx = np.mgrid[366:390, 956:1046]
y_wall = 388 - (xx - 955) * 5.0 / 92.0
above = np.zeros(gray0.shape, bool)
above[366:390, 956:1046] = yy <= y_wall - 1
gm = np.zeros(gray0.shape, bool)
gm[366:390, 956:1046] = (gray0[366:390, 956:1046] < 238) & (yy <= y_wall - 2)
# alpha of the moved part (В..Р), taken before erasing
mv = alpha_patch(970, 366, 1046, 390) * gm[366:390, 970:1046]
erase(nd.binary_dilation(gm, iterations=1) & above)
mv = shift_sub(mv, 0.0, 0.66)                  # baseline slope -0.047 px/px * 14 px
paste(mv, 970 - 14, 366, BLACK)
edit_boxes['salv'] = (955, 366, 1046, 390)

# ---- P_kons: extra final letter (КОНСПЕКТ -> КОНСПЕКТА) --------------------------------------
# А from САЛЬВАДОР (x 986-999, y 374-383, 10 rows) scaled 0.9 to КОНСПЕКТ size (9 rows).
srcA = alpha_patch(985, 373, 1001, 385)        # taken from the ORIGINAL sheet
srcA[:, 15:] = 0                               # cut the Д that starts at x 1000
A9 = resize_alpha(srcA, 0.9)
A9 = np.clip(A9 * 1.08, 0, 1)
# Т ends x 700, baseline row 399 at x 700; slope -0.06 -> ~398.6 at x 708
ay = 399 - (A9.shape[0] - 1) + 0                 # bottom row of patch on 399
A9s = shift_sub(A9, 0.0, -0.4)
paste(A9s, 701, ay, BLACK)
edit_boxes['kons'] = (701, ay, 701 + A9.shape[1], ay + A9.shape[0])

# ---- P_gilza: cell 12 -> 17 (ГИЛЬЗА chain) ---------------------------------------------------
# "2" at x 567-573, y 620-627; chain wall at x >= 575 there. "7" source in cell 7: x 466-474, y 591-599.
m2 = dark_mask(566, 619, 575, 629, thr=235, dil=0,
               exclude=lambda xx, yy: (xx >= 574) & (yy >= 624))
wall = np.zeros_like(m2)
wall[619:629, 574:580] = gray0[619:629, 574:580] < 235
erase(nd.binary_dilation(m2, iterations=1) & ~wall)
seven = alpha_patch(466, 591, 475, 600)
paste(seven, 466 + 101, 591 + 29, BLACK)       # "7" core x467-473 -> 568-574, y592-598 -> 621-627
edit_boxes['gilza'] = (566, 619, 576, 629)

# ---- P_okul: cell 3 -> 8 (ОКУЛЯР chain) ------------------------------------------------------
m3 = dark_mask(2406, 475, 2414, 484, thr=235, dil=1)
erase(m3)
eight = alpha_patch(2512, 464, 2520, 473)
paste(eight, 2512 - 106, 464 + 11, BLACK)
edit_boxes['okul'] = (2405, 474, 2415, 485)

# ---- P_tarak: cell 7 -> 1 (ТАРАКАН chain) ----------------------------------------------------
m7 = dark_mask(3557, 674, 3565, 683, thr=235, dil=1)
erase(m7)
one = alpha_patch(3432, 689, 3440, 698)
paste(one, 3432 + 125, 689 - 15, BLACK)
edit_boxes['tarak'] = (3556, 673, 3566, 684)

# ---- P_kulik: erase cell 10 (box + digits) of КУЛИК ------------------------------------------
def kul_excl(xx, yy):
    cell9 = (xx <= 1607) & (yy >= 392)          # cell 9 right wall + its top wall
    nb = (xx >= 1628) & (yy >= 398)             # neighbouring chain's corner
    return cell9 | nb


mk = dark_mask(1602, 381, 1630, 401, thr=236, dil=1, exclude=kul_excl)
erase(mk)
edit_boxes['kulik'] = (1602, 381, 1630, 401)

# ---- crops --------------------------------------------------------------------------------------
# (crop id, centre, kind, label, planted?)  order is shuffled deterministically for file names
CROPS = [
    ('shlem', (2770, 690)), ('lisica', (2840, 960)), ('salv', (1000, 400)), ('kons', (660, 380)),
    ('gilza', (480, 560)), ('okul', (2450, 450)), ('tarak', (3560, 640)), ('kulik', (1500, 400)),
    ('d_perec', (1850, 460)), ('d_pogreb', (4510, 510)), ('d_afgan', (3285, 1040)),
    ('d_marmelad', (265, 1272)),
]
ORDER = ['d_afgan', 'okul', 'shlem', 'd_perec', 'salv', 'tarak', 'kulik', 'd_marmelad',
         'lisica', 'gilza', 'd_pogreb', 'kons']


def box_of(c):
    x, y = c
    x0 = int(min(max(x - CW // 2, 0), 4870 - CW))
    y0 = int(min(max(y - CH // 2, 0), 2435 - CH))
    return (x0, y0, x0 + CW, y0 + CH)


boxes = {k: box_of(c) for k, c in CROPS}


def inter(b1, b2):
    return not (b1[2] <= b2[0] or b2[2] <= b1[0] or b1[3] <= b2[1] or b2[3] <= b1[1])


# each plant must sit fully inside its own crop and in no other crop
for pid, eb in edit_boxes.items():
    assert boxes[pid][0] <= eb[0] and eb[2] <= boxes[pid][2] and boxes[pid][1] <= eb[1] and eb[3] <= boxes[pid][3], pid
    for k, b in boxes.items():
        if k != pid:
            assert not inter(eb, b), (pid, k)

final = np.clip(img + 0.0, 0, 255).astype(np.uint8)
os.makedirs(OUT, exist_ok=True)
names = {}
for i, k in enumerate(ORDER, 1):
    b = boxes[k]
    fn = os.path.join(OUT, f'crop_{i:02d}.png')
    Image.fromarray(final[b[1]:b[3], b[0]:b[2]]).save(fn)
    names[k] = (fn, b)

KEYTXT = {
    'shlem': ('glyph_swap', 'ШЛЕМ', 'ЩЛЕМ', 'Ш -> Щ: descender copied from the real Щ of ЩАВЕЛЬ'),
    'lisica': ('glyph_swap', 'ЛИСИЦА', 'ЛИСЙЦА', 'second И -> Й: breve copied from the Й of ВОЙСКО (rotated upright, resized 8x3)'),
    'kons': ('extra_letter', 'КОНСПЕКТ', 'КОНСПЕКТА', 'А (from САЛЬВАДОР, scaled 0.9) appended after Т'),
    'salv': ('letter_removed', 'САЛЬВАДОР', 'САЛВАДОР', 'Ь erased, ВАДОР shifted 14 px left'),
    'gilza': ('cell_digit', 'ГИЛЬЗА cell 12', 'ГИЛЬЗА cell shows 17', '12 -> 17 (7 copied from cell 7); chain now 1..11,17,13'),
    'okul': ('cell_digit', 'ОКУЛЯР cell 3', 'ОКУЛЯР cell shows 8', '3 -> 8 (8 copied from cell 8); chain now 1,2,8,4..11'),
    'tarak': ('cell_digit', 'ТАРАКАН cell 7', 'ТАРАКАН cell shows 1', '7 -> 1 (1 copied from cell 1); chain now 1..6,1,8..15'),
    'kulik': ('cell_erased', 'КУЛИК cells 1..10', 'КУЛИК cells 1..9', 'last (raised) cell 10 box + digits inpainted away'),
}
DECOY = {'d_perec': 'ПЕРЕЦ / БАГАМЫ area', 'd_pogreb': 'ПОГРЕБ area', 'd_afgan': 'АФГАНИСТАН area',
         'd_marmelad': 'МАРМЕЛАД area'}
key = {'source': SRC, 'crop_size': [CW, CH], 'note': 'crop box = sheet pixel box x0,y0,x1,y1', 'crops': []}
for k in ORDER:
    fn, b = names[k]
    e = {'file': fn, 'sheet_box': list(b)}
    if k in KEYTXT:
        t, o, p, how = KEYTXT[k]
        e.update(planted=True, type=t, original=o, planted_text=p, how=how,
                 edit_box=list(edit_boxes[k]))
    else:
        e.update(planted=False, type='decoy', content=DECOY[k])
    key['crops'].append(e)
with open(os.path.join(OUT, 'KEY.json'), 'w') as f:
    json.dump(key, f, ensure_ascii=False, indent=1)
# debug (opt-in, PLANT_DEBUG=<dir>): upscaled before/after of each edit. Never write it next to
# the crops - it would give the answer to the blind reader.
dbg = os.environ.get('PLANT_DEBUG')
o8 = orig.astype(np.uint8)
for pid, eb in (edit_boxes.items() if dbg else []):
    os.makedirs(dbg, exist_ok=True)
    x0, y0, x1, y1 = eb[0] - 14, eb[1] - 10, eb[2] + 14, eb[3] + 10
    pair = np.hstack([o8[y0:y1, x0:x1], np.full((y1 - y0, 4, 3), 255, np.uint8), final[y0:y1, x0:x1]])
    Image.fromarray(pair).resize((pair.shape[1] * 8, pair.shape[0] * 8), Image.NEAREST).save(
        os.path.join(dbg, f'dbg_{pid}.png'))
print('ok', [names[k][0] for k in ORDER])
