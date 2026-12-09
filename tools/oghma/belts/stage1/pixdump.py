"""Print a grayscale pixel grid (value//10) of a region of the palette sheet, for hand-editing plants."""
import sys
import numpy as np
from PIL import Image
SRC = '/var/lib/upstream-sat/belts/src/p38-0707.jpg'
x0, y0, w, h = map(int, sys.argv[1:5])
a = np.asarray(Image.open(sys.argv[5] if len(sys.argv) > 5 else SRC).convert('L')).astype(int)
sub = a[y0:y0 + h, x0:x0 + w]
print('     ' + ''.join(f'{(x0 + i) % 100:3d}' for i in range(w)))
for j, r in enumerate(sub):
    print(y0 + j, ''.join(f'{v // 10:3d}' for v in r))
