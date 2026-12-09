"""List dark connected components (x0 x1 y0 y1 px) inside a box of the palette sheet: comps.py x0 y0 x1 y1 [thr] [minpx]."""
import sys
import numpy as np
from PIL import Image
from scipy import ndimage as nd
SRC = '/var/lib/upstream-sat/belts/src/p38-0707.jpg'
a = np.asarray(Image.open(SRC).convert('L')).astype(int)
x0, y0, x1, y1 = map(int, sys.argv[1:5])
thr = int(sys.argv[5]) if len(sys.argv) > 5 else 110
mn = int(sys.argv[6]) if len(sys.argv) > 6 else 8
lab, n = nd.label(a[y0:y1, x0:x1] < thr)
for i, s in enumerate(nd.find_objects(lab)):
    px = int((lab[s] == i + 1).sum())
    if px >= mn:
        print(f'x {x0 + s[1].start}-{x0 + s[1].stop - 1}  y {y0 + s[0].start}-{y0 + s[0].stop - 1}  px {px}')
