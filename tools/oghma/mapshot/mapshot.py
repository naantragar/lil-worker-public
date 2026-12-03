#!/usr/bin/env python3
"""Small satellite snapshot around one MGRS point, for pasting under a report line.

    tools/upstream/mapshot/.venv/bin/python tools/upstream/mapshot/mapshot.py "37T BN 84775 91374" \
        --label "КАПЛЯ" --out /tmp/kaplya.jpg [--km 5] [--px 900]

Everything is local: Sentinel-2 scenes downloaded once by fetch_s2.sh, village names from our own
OSM places (knowledge/upstream/geo/src/osm_places.json), MGRS via the one converter tools/upstream/geo.py.
The frame is cut in the UTM zone of the point, north up; every scene touching it is reprojected into
that grid, so a frame across a tile edge or the 36/37 zone seam is still whole.
"""
import argparse
import os
import json
import math
import sys
from pathlib import Path

import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject, transform as warp_xy, transform_bounds
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "upstream"))
import geo  # noqa: E402

SAT_DIR = Path(os.environ.get("MAPSHOT_SAT_DIR", "/var/lib/upstream-sat/s2-aug"))
PLACES = ROOT / "knowledge/upstream/geo/src/osm_places.json"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_B = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


FONT_MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
W_PX = 960            # fixed width; on paper = the report's text width (16.5 cm)
HEIGHTS = [600, 720, 840, 960]  # the frame grows taller first, scale untouched (owner, 03.12.2026)
MIN_NAMED = 2          # at least two settlement names must print (owner, 03.12.2026)
BAR_PX = 150
LEVELS = [1000, 2000, 4000]  # scale-bar length, m; ONLY round even values (owner, 03.12.2026):
                             # m/px = bar / BAR_PX, so a level is a fixed map scale


def scene_date(p: Path) -> str:
    # S2B_T36TYT_20261012T084142_L2A.tif -> 12.10.2026
    d = p.name.split("_")[2][:8]
    return f"{d[6:8]}.{d[4:6]}.{d[:4]}"


def frame_grid(lat, lon, km, w, h):
    zone = int((lon + 180) // 6) + 1
    crs = CRS.from_epsg(32600 + zone)
    (x,), (y,) = warp_xy("EPSG:4326", crs, [lon], [lat])
    res = km * 1000.0 / w
    return crs, from_origin(x - w * res / 2, y + h * res / 2, res, res), x, y, res


def cut(lat: float, lon: float, km: float, w: int, h: int):
    """RGB array h*w of the frame (km wide) centred on the point, plus its grid and scene dates.
    Every scene touching the frame is reprojected into the point's UTM zone, first data wins."""
    crs, tf, x, y, res = frame_grid(lat, lon, km, w, h)
    hw, hh = w * res / 2, h * res / 2
    out = np.zeros((3, h, w), dtype=np.uint8)
    dates = set()
    for tif in sorted(SAT_DIR.glob("*.tif")):
        with rasterio.open(tif) as src:
            b = transform_bounds(crs, src.crs, x - hw, y - hh, x + hw, y + hh)
            sb = src.bounds
            if b[2] < sb.left or b[0] > sb.right or b[3] < sb.bottom or b[1] > sb.top:
                continue
            tmp = np.zeros_like(out)
            for i in range(3):
                reproject(rasterio.band(src, i + 1), tmp[i], src_transform=src.transform,
                          src_crs=src.crs, dst_transform=tf, dst_crs=crs,
                          resampling=Resampling.cubic, src_nodata=0, dst_nodata=0)
            fill = (out.sum(axis=0) == 0) & (tmp.sum(axis=0) > 0)
            if fill.any():
                dates.add(scene_date(tif))
                out[:, fill] = tmp[:, fill]
    return out, crs, tf, dates


def stretch(rgb: np.ndarray) -> np.ndarray:
    """TCI is dark and flat; a per-frame 2-98% stretch + slight gamma makes fields readable."""
    a = rgb.astype(np.float32)
    valid = a.sum(axis=0) > 0
    if not valid.any():
        return rgb
    if os.environ.get("MAPSHOT_TONE", "fixed") == "fixed":
        # one gain for every frame: the scene's own colour balance survives (no rust / no acid)
        black = float(os.environ.get("MAPSHOT_BLACK", "35"))
        gain = float(os.environ.get("MAPSHOT_GAIN", "125"))
        a = np.clip((a - black) / (gain - black), 0, 1) ** 0.9
    else:
        lo, hi = np.percentile(a[:, valid], [2, 98])
        a = np.clip((a - lo) / max(hi - lo, 1), 0, 1) ** 0.85
    sat = float(os.environ.get("MAPSHOT_SAT", "0.9"))  # <1 pulls colour toward grey (spring green is acid)
    if sat != 1:
        lum = (0.299 * a[0] + 0.587 * a[1] + 0.114 * a[2])[None]
        a = np.clip(lum + (a - lum) * sat, 0, 1)
    a = (a * 255).astype(np.uint8)
    a[:, ~valid] = 0
    return a


_PLACES = None


def villages(crs, tf, w, h):
    # settlements only: OSM also holds town QUARTERS (Пологи's «МЕЗ», «Циганський Виселок») and bare
    # «locality» tracts, which read like invented villages on the picture (owner, 03.12.2026)
    global _PLACES
    if _PLACES is None:
        _PLACES = [p for p in json.load(open(PLACES))
                   if p.get("kind_detail") in ("city", "town", "village", "hamlet")]
    inv = ~tf
    xs, ys = warp_xy("EPSG:4326", crs, [p["lon"] for p in _PLACES], [p["lat"] for p in _PLACES])
    out = []
    for p, x, y in zip(_PLACES, xs, ys):
        c, r = inv * (x, y)
        if 8 <= c <= w - 8 and 8 <= r <= h - 8:
            out.append((p.get("uk") or p["name"], c, r))
    return out


def text_halo(d, xy, s, font, fill, halo=(0, 0, 0), sw=2, anchor="la"):
    d.text(xy, s, font=font, fill=fill, stroke_width=sw, stroke_fill=halo, anchor=anchor)


# ---- the owner's picks from the variant page, 03.12.2026: З8 mark, П6 label, Л7 legend ----

def draw_mark(ov, cx, cy, w, h):
    """З8: thin long cross-hairs over the whole frame with a gap, red ring on the point."""
    d = ImageDraw.Draw(ov)
    g, line = 14, (255, 255, 255, 140)
    for seg in ((cx, 0, cx, cy - g), (cx, cy + g, cx, h), (0, cy, cx - g, cy), (cx + g, cy, w, cy)):
        d.line(seg, fill=line, width=2)
    d.ellipse([cx - 9, cy - 9, cx + 9, cy + 9], outline=(0, 0, 0, 150), width=6)
    d.ellipse([cx - 9, cy - 9, cx + 9, cy + 9], outline=(255, 45, 45, 255), width=3)


def label_box(d, cx, cy, tag, font, w):
    """П6 geometry: a leader line up-right to a framed plate; mirrored up-left near the right edge."""
    tw = d.textlength(tag, font=font)
    bw, bh = tw + 24, 30
    bx = cx + 60
    lx0, ly0, lx1, ly1 = cx + 10, cy - 10, cx + 60, cy - 60
    if bx + bw > w - 6:
        bx = cx - 60 - bw
        lx0, lx1 = cx - 10, cx - 60
    by = cy - 60 - bh / 2
    return (bx, by, bx + bw, by + bh), (lx0, ly0, lx1, ly1)


def draw_label(ov, box, leader, tag, font):
    d = ImageDraw.Draw(ov)
    d.line(leader, fill=(0, 0, 0, 120), width=4)
    d.line(leader, fill=(255, 255, 255, 255), width=2)
    d.rounded_rectangle(box, radius=4, fill=(20, 24, 28, 218), outline=(255, 255, 255, 255), width=1)
    d.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), tag, font=font, fill=(255, 255, 255, 255),
           anchor="mm")


def legend_box(bar_m, h, font):
    lab = f"{bar_m} м" if bar_m < 1000 else f"{bar_m // 1000} км"
    tw = ImageDraw.Draw(Image.new("RGB", (1, 1))).textlength(lab, font=font)
    x0 = 12
    yc = h - 12 - 16
    bar_x = x0 + 70
    x1 = bar_x + BAR_PX + 8 + tw + 16
    return (x0, yc - 16, x1, yc + 16), yc, bar_x, BAR_PX, lab


def draw_legend(ov, geom, font, bold):
    """Л7: one pill, divider; arrow, «Пн», bar and figures all centred on the pill's middle line."""
    (x0, y0, x1, y1), yc, bar_x, bar_px, lab = geom
    d = ImageDraw.Draw(ov)
    d.rounded_rectangle((x0, y0, x1, y1), radius=16, fill=(20, 24, 28, 192))
    ax = x0 + 20
    d.polygon([(ax, yc - 10), (ax - 6.5, yc + 8), (ax, yc + 4)], fill=(255, 255, 255, 255))
    d.polygon([(ax, yc - 10), (ax + 6.5, yc + 8), (ax, yc + 4)], fill=(154, 170, 170, 255))
    d.text((x0 + 31, yc), "Пн", font=bold, fill=(255, 255, 255, 255), anchor="lm")
    d.line((x0 + 58, yc - 9, x0 + 58, yc + 9), fill=(255, 255, 255, 90), width=1)
    seg = 4
    for i in range(seg):
        sx = bar_x + bar_px * i / seg
        d.rectangle((sx, yc - 3, sx + bar_px / seg, yc + 3),
                    fill=(255, 255, 255, 255) if i % 2 == 0 else (34, 34, 34, 255))
    d.rectangle((bar_x, yc - 3, bar_x + bar_px, yc + 3), outline=(255, 255, 255, 255), width=1)
    d.text((bar_x + bar_px + 8, yc), lab, font=font, fill=(255, 255, 255, 255), anchor="lm")


def compose(rgb, crs, tf, bar_m, w, h, tag):
    """Draw everything; returns (image, number of settlement names that printed)."""
    img = Image.fromarray(np.transpose(stretch(rgb), (1, 2, 0)), "RGB").convert("RGBA")
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    f_s = ImageFont.truetype(FONT, 17)
    f_b = ImageFont.truetype(FONT_B, 13)
    f_l = ImageFont.truetype(FONT, 14)
    f_m = ImageFont.truetype(FONT_MONO, 16)
    cx, cy = w / 2, h / 2
    box, leader = label_box(d, cx, cy, tag, f_m, w)
    leg = legend_box(bar_m, h, f_l)
    taken = [(cx - 14, cy - 14, cx + 14, cy + 14), (box[0] - 4, box[1] - 4, box[2] + 4, box[3] + 4),
             (min(leader[0], leader[2]) - 3, leader[3] - 3, max(leader[0], leader[2]) + 3, leader[1] + 3),
             (leg[0][0] - 4, leg[0][1] - 4, leg[0][2] + 4, leg[0][3] + 4)]

    def free(b):
        return all(b[2] < o[0] or b[0] > o[2] or b[3] < o[1] or b[1] > o[3] for o in taken) \
            and b[0] >= 2 and b[2] <= w - 2 and b[1] >= 2 and b[3] <= h - 2

    draw_mark(ov, cx, cy, w, h)
    named = 0
    dots = []
    for name, c, r in villages(crs, tf, w, h):
        nw, nh = d.textlength(name, font=f_s), f_s.size + 4
        for bx, by in ((c + 7, r - nh / 2), (c - 7 - nw, r - nh / 2),
                       (c - nw / 2, r - 7 - nh), (c - nw / 2, r + 7),
                       (c + 5, r + 5), (c - 5 - nw, r + 5), (c + 5, r - 5 - nh), (c - 5 - nw, r - 5 - nh)):
            bb = (bx - 2, by - 2, bx + nw + 2, by + nh + 2)
            if free(bb):
                text_halo(d, (bx, by + nh / 2), name, f_s, (255, 255, 255, 255), sw=3, anchor="lm")  # 3 px outline (owner, 03.12)
                taken.append(bb)
                named += 1
                break
        if not any(o[0] <= c <= o[2] and o[1] <= r <= o[3] for o in taken[1:4]):
            dots.append((c, r))
    for c, r in dots:
        d.ellipse([c - 3, r - 3, c + 3, r + 3], fill=(255, 255, 255, 255), outline=(0, 0, 0, 255))
    draw_label(ov, box, leader, tag, f_m)
    draw_legend(ov, leg, f_l, f_b)
    return Image.alpha_composite(img, ov).convert("RGB"), named


def render(mgrs: str, label: str, out: Path, bar_m: int = 1000, quality: int = 80, auto: bool = True):
    """Fixed scales only: try level by level (1, 2, 4 km bar); inside a level the frame grows taller
    before the scale is allowed to change. Stops at the first frame where MIN_NAMED names print."""
    ll = geo.mgrs_to_ll(mgrs)
    if not ll:
        raise SystemExit(f"не розібрав координати: {mgrs!r}")
    lat, lon = ll
    tag = f"{label}  {mgrs}" if label else mgrs
    tries = [(lv, h) for lv in LEVELS if lv >= bar_m for h in HEIGHTS] if auto else [(bar_m, HEIGHTS[0])]
    for bar, h in tries:
        km = W_PX * (bar / BAR_PX) / 1000.0
        rgb, crs, tf, dates = cut(lat, lon, km, W_PX, h)
        if not dates:
            raise SystemExit(f"точка поза завантаженими знімками: {mgrs} = {lat:.5f}, {lon:.5f}")
        img, named = compose(rgb, crs, tf, bar, W_PX, h, tag)
        if named >= MIN_NAMED:
            break
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "JPEG", quality=quality, optimize=True)
    # imagery date is NOT printed on the picture (owner, 03.12) - it stays in this line of output
    print(f"{out}  {out.stat().st_size // 1024} KB  шкала {bar // 1000} км, кадр {W_PX}x{h} "
          f"({km:.1f}x{km * h / W_PX:.1f} км), сіл {named}  знімок {', '.join(sorted(dates))}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mgrs")
    ap.add_argument("--label", default="")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--bar", type=int, default=1000, choices=LEVELS, help="starting scale bar, m")
    ap.add_argument("--quality", type=int, default=80)
    ap.add_argument("--fixed", action="store_true", help="one frame at --bar, no growing")
    a = ap.parse_args()
    render(a.mgrs, a.label, a.out, a.bar, a.quality, auto=not a.fixed)


if __name__ == "__main__":
    main()
