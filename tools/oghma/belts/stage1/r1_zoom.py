"""Reader r1: zoomed label crops for confusable-glyph checks (stage 1, independent reading).
Usage: r1_zoom.py out.png name:x:y:w:h:rot ...  (rot = 0 / 90 / -90, degrees CCW applied to crop)
"""
import sys
from PIL import Image, ImageDraw
SRC = '/var/lib/upstream-sat/belts/src/p38-0707.jpg'
im = Image.open(SRC).convert('RGB')
out = sys.argv[1]
tiles = []
for spec in sys.argv[2:]:
    n, x, y, w, h, r = spec.split(':')
    x, y, w, h, r = int(x), int(y), int(w), int(h), int(r)
    c = im.crop((x - w // 2, y - h // 2, x + w // 2, y + h // 2))
    if r:
        c = c.rotate(r, expand=True)
    c = c.resize((c.width * 4, c.height * 4), Image.LANCZOS)
    tiles.append((n, c))
W = max(t.width for _, t in tiles)
H = sum(t.height + 24 for _, t in tiles)
m = Image.new('RGB', (W, H), 'white')
d = ImageDraw.Draw(m)
yy = 0
for n, t in tiles:
    d.text((4, yy + 4), n, fill='red')
    m.paste(t, (0, yy + 24))
    yy += t.height + 24
m.save(out)
print(m.size)
