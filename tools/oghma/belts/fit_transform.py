#!/usr/bin/env python3
"""Stage 0 of the belt palette work: fit, freeze and validate the palette -> map transform.

    tools/upstream/belts/.venv/bin/python tools/upstream/belts/fit_transform.py [--tag v1]

Name-free: the palette's green belts are matched against OUR OSM woods (they are the same data,
consilium 03.12.2026: 99.8 % of palette green lies within 1 px of an OSM wood). Not a single belt
name or intercept coordinate is used, so every name tie later is an independent check.

Method (plan knowledge/upstream/belts/PLAN_p38-0707.md, stage 0):
  1. palette green mask (rule g>r+25, g>b+40, g>150; content x < 4870, the rest is black padding);
  2. OSM wood polygons rasterised into the palette frame through the current transform;
  3. non-overlapping 300 px blocks, FFT cross-correlation -> local shift per block (confident if
     peak ratio >= 1.2 and NCC >= 0.4);
  4. robust affine pixel -> lon/lat; iterate (re-rasterise through the new transform) until stable;
  5. VALIDATION on a 2 km checkerboard: fit on one colour, measure on the other, both ways.
     Gates: held-out median <= 5 m, p95 <= 10 m, |mean bias| <= 3 m per axis.
  6. CONTROLS - the gate must FAIL each of: scale +2 %, rotation 0.5 deg, shift 100 m E,
     shift 150 m N, and shift 8 m E (proves the gate sees errors at its own precision). If any control passes, the gate is blind and the run is INVALID.
Pixel convention: (x, y) = array indices, i.e. the CENTRE of pixel (0,0) is (0,0) - same as a
world file. Output: knowledge/upstream/belts/data/transforms/p38-0707_<tag>.json (+ .report.txt).
"""
import argparse
import gzip
import hashlib
import json
import math
from datetime import datetime
from pathlib import Path

import numpy as np
import mapbox_vector_tile as mvt
from PIL import Image, ImageDraw, ImageFilter
from pmtiles.reader import MmapSource, Reader
from pyproj import Transformer

ROOT = Path(__file__).resolve().parents[3]
PALETTE = Path("/var/lib/upstream-sat/belts/src/p38-0707.jpg")
PALETTE_SHA = "493ff6932fe3959ee29e6cf6b7ff51c1bf79cb20182714e998f22b05fbe2311e"
PMTILES = Path("/var/lib/upstream-tiles/www/upstream.pmtiles")
OUT = ROOT / "knowledge/upstream/belts/data/transforms"
WORK = Path("/var/lib/upstream-sat/belts/work")
CONTENT_W, H = 4870, 2435
# seed = the consilium's world file (/var/lib/upstream-sat/belts-study-20261203/gis/palette.jgw)
SEED = {"lon0": 35.9042040, "lat0": 47.6690129, "dlon_dx": 6.31123790e-05, "dlat_dx": -1.23305492e-08,
        "dlon_dy": 3.43028857e-09, "dlat_dy": -6.31484093e-05}
TO_UTM = Transformer.from_crs("EPSG:4326", "EPSG:32637", always_xy=True)
B, MAXS, SIG = 300, 12, 2.0
GATE = {"median_m": 5.0, "p95_m": 10.0, "bias_m": 3.0}


def as_matrix(t):
    """px (x, y, 1) -> (lon, lat)."""
    return np.array([[t["dlon_dx"], t["dlon_dy"], t["lon0"]], [t["dlat_dx"], t["dlat_dy"], t["lat0"]]])


def from_matrix(M):
    return {"lon0": M[0, 2], "lat0": M[1, 2], "dlon_dx": M[0, 0], "dlon_dy": M[0, 1],
            "dlat_dx": M[1, 0], "dlat_dy": M[1, 1]}


def px2ll(M, xy):
    return (M @ np.c_[xy, np.ones(len(xy))].T).T            # (lon, lat)


def ll2utm(ll):
    e, n = TO_UTM.transform(ll[:, 0], ll[:, 1])
    return np.c_[e, n]


def green_mask():
    a = np.asarray(Image.open(PALETTE).convert("RGB")).astype(int)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    m = (g > r + 25) & (g > b + 40) & (g > 150)
    m[:, CONTENT_W:] = False
    return m


def osm_wood(M):
    """Rasterise OSM wood/forest polygons (z14) into the palette frame through transform M."""
    Minv = np.linalg.inv(np.vstack([M, [0, 0, 1]]))
    corners = px2ll(M, np.array([[0, 0], [CONTENT_W, 0], [0, H], [CONTENT_W, H]]))
    lo0, lo1 = corners[:, 0].min() - 0.01, corners[:, 0].max() + 0.01
    la0, la1 = corners[:, 1].min() - 0.01, corners[:, 1].max() + 0.01
    z, n = 14, 2 ** 14

    def tile(lon, lat):
        return int((lon + 180) / 360 * n), int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)

    x0, y0 = tile(lo0, la1)
    x1, y1 = tile(lo1, la0)
    img = Image.new("L", (5000, H), 0)
    d = ImageDraw.Draw(img)
    rd = Reader(MmapSource(open(PMTILES, "rb")))

    def conv(ring, tx, ty, ext):
        lon = np.array([(tx + a / ext) / n * 360 - 180 for a, _ in ring])
        yy = np.array([ty + 1 - b / ext for _, b in ring])
        lat = np.degrees(np.arctan(np.sinh(np.pi * (1 - 2 * yy / n))))
        p = (Minv @ np.vstack([lon, lat, np.ones(len(lon))]))[:2].T
        return [tuple(v) for v in p]

    polys = 0
    for tx in range(x0, x1 + 1):
        for ty in range(y0, y1 + 1):
            raw = rd.get(z, tx, ty)
            if not raw:
                continue
            for name, layer in mvt.decode(gzip.decompress(raw)).items():
                if name != "landuse":
                    continue
                for ft in layer["features"]:
                    if ft["properties"].get("kind") not in ("wood", "forest"):
                        continue
                    g = ft["geometry"]
                    for pg in ([g["coordinates"]] if g["type"] == "Polygon" else g["coordinates"]):
                        d.polygon(conv(pg[0], tx, ty, layer["extent"]), fill=255)
                        for hole in pg[1:]:
                            d.polygon(conv(hole, tx, ty, layer["extent"]), fill=0)
                        polys += 1
    return np.asarray(img) > 0, polys


def blur(m):
    return np.asarray(Image.fromarray((m * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(SIG))).astype(float)


def block_shifts(G, W):
    out = []
    for y0 in range(0, H - B + 1, B):
        for x0 in range(0, CONTENT_W - B + 1, B):
            a, b = G[y0:y0 + B, x0:x0 + B], W[y0:y0 + B, x0:x0 + B]
            if a.std() < 1 or b.std() < 1:
                continue
            a, b = a - a.mean(), b - b.mean()
            c = np.fft.fftshift(np.real(np.fft.ifft2(np.fft.fft2(a) * np.conj(np.fft.fft2(b)))))
            cy, cx = np.array(c.shape) // 2
            win = c[cy - MAXS:cy + MAXS + 1, cx - MAXS:cx + MAXS + 1]
            iy, ix = np.unravel_index(win.argmax(), win.shape)

            def sub(v, i):
                if 0 < i < len(v) - 1:
                    den = v[i - 1] - 2 * v[i] + v[i + 1]
                    return i + 0.5 * (v[i - 1] - v[i + 1]) / den if den else i
                return i

            fx, fy = sub(win[iy], ix), sub(win[:, ix], iy)
            rest = win.copy()
            rest[max(0, iy - 6):iy + 7, max(0, ix - 6):ix + 7] = -np.inf
            ncc = win.max() / (np.sqrt((a * a).sum() * (b * b).sum()) + 1e-9)
            psr = win.max() / max(rest.max(), 1e-9)
            out.append({"x": x0 + B / 2, "y": y0 + B / 2, "dx": float(fx - MAXS), "dy": float(fy - MAXS),
                        "ncc": float(ncc), "psr": float(psr), "ok": bool(psr >= 1.2 and ncc >= 0.4)})
    return out


def observations(M, blocks):
    """Palette px q of a confident block <-> its true ground position per OSM (lon/lat)."""
    ok = [b for b in blocks if b["ok"]]
    q = np.array([[b["x"], b["y"]] for b in ok])
    d = np.array([[b["dx"], b["dy"]] for b in ok])
    # xcorr(a=green, b=wood) peaks at s where green(x) ~ wood(x - s): the OSM feature matching
    # palette q is drawn at q - d in the frame rendered through M
    return q, px2ll(M, q - d)


def predict_utm(M, q):
    return ll2utm(px2ll(M, q))


def fit(q, LL):
    """Robust affine px -> lon/lat, fitted directly in degrees (no projection round-trip: the old
    UTM-affine -> degrees conversion moved a perfect identity refit by ~17 m), residuals in metres."""
    U = ll2utm(LL)
    idx = np.arange(len(q))
    for _ in range(6):
        sol, *_ = np.linalg.lstsq(np.c_[q[idx], np.ones(len(idx))], LL[idx], rcond=None)
        M = sol.T
        r = np.hypot(*(predict_utm(M, q) - U).T)
        s = math.sqrt(np.mean(r[idx] ** 2))
        new = np.where(r < max(3 * s, 15))[0]
        if len(new) == len(idx):
            break
        idx = new
    return M, idx


def residuals(M, q, LL, perturb=None):
    pred = predict_utm(M, q)
    if perturb:
        pred = perturb(pred)
    d = pred - ll2utm(LL)
    return d, np.hypot(*d.T)


def checkerboard(q, LL):
    """2 km checkerboard: fit on one colour, test on the other, both ways -> held-out errors."""
    U = ll2utm(LL)
    cell = ((U[:, 0] // 2000) + (U[:, 1] // 2000)).astype(int) % 2
    dd = []
    for c in (0, 1):
        tr, te = cell == c, cell != c
        M, _ = fit(q[tr], LL[tr])
        d, _ = residuals(M, q[te], LL[te])
        dd.append(d)
    return np.vstack(dd)


def gate(d):
    r = np.hypot(*d.T)
    s = {"n": int(len(r)), "median_m": float(np.median(r)), "p95_m": float(np.percentile(r, 95)),
         "bias_e_m": float(d[:, 0].mean()), "bias_n_m": float(d[:, 1].mean())}
    s["pass"] = bool(s["median_m"] <= GATE["median_m"] and s["p95_m"] <= GATE["p95_m"]
                     and abs(s["bias_e_m"]) <= GATE["bias_m"] and abs(s["bias_n_m"]) <= GATE["bias_m"])
    return s


def perturbation(kind, centre):
    """A deliberately wrong transform for the control cases, applied to predicted UTM points."""
    def f(U):
        V = U - centre
        if kind == "scale+2%":
            V = V * 1.02
        elif kind == "rot0.5deg":
            a = math.radians(0.5)
            V = V @ np.array([[math.cos(a), math.sin(a)], [-math.sin(a), math.cos(a)]])
        elif kind == "shift100mE":
            V = V + [100, 0]
        elif kind == "shift150mN":
            V = V + [0, 150]
        elif kind == "shift8mE":
            V = V + [8, 0]
        return V + centre
    return f


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="v1")
    a = ap.parse_args()
    sha = hashlib.sha256(PALETTE.read_bytes()).hexdigest()
    if sha != PALETTE_SHA:
        raise SystemExit(f"palette sha256 changed: {sha} - a new palette is a new scheme, not v-next")
    WORK.mkdir(parents=True, exist_ok=True)
    green = green_mask()
    G = blur(green)
    M = as_matrix(SEED)
    log = []
    for it in range(3):
        wood, polys = osm_wood(M)
        blocks = block_shifts(G, blur(wood))
        q, LL = observations(M, blocks)
        M, idx = fit(q, LL)
        _, r = residuals(M, q, LL)
        sh = np.array([math.hypot(b["dx"], b["dy"]) for b in blocks if b["ok"]])
        log.append(f"iter {it}: OSM wood polygons {polys}, blocks {len(blocks)}, confident {len(q)}, "
                   f"used {len(idx)}; shift before refit median {np.median(sh):.2f} px; "
                   f"in-sample median {np.median(r[idx]):.1f} m p95 {np.percentile(r[idx], 95):.1f} m")
        if np.median(sh) < 0.3:
            break
    Image.fromarray(wood).save(WORK / f"osm_wood_frame_{a.tag}.png")
    held = gate(checkerboard(q, LL))
    # quadrant confidence
    quad = {}
    for name, (xs, ys) in {"NW": ((0, CONTENT_W / 2), (0, H / 2)), "NE": ((CONTENT_W / 2, CONTENT_W), (0, H / 2)),
                           "SW": ((0, CONTENT_W / 2), (H / 2, H)), "SE": ((CONTENT_W / 2, CONTENT_W), (H / 2, H))}.items():
        inq = [b for b in blocks if xs[0] <= b["x"] < xs[1] and ys[0] <= b["y"] < ys[1]]
        quad[name] = {"blocks": len(inq), "confident": sum(b["ok"] for b in inq),
                      "share": round(sum(b["ok"] for b in inq) / max(len(inq), 1), 2)}
    controls = {}
    for kind in ("scale+2%", "rot0.5deg", "shift100mE", "shift150mN", "shift8mE"):
        d, _ = residuals(M, q, LL, perturbation(kind, predict_utm(M, np.array([[CONTENT_W / 2, H / 2]]))[0]))
        g = gate(d)
        controls[kind] = {**{k: round(v, 1) if isinstance(v, float) else v for k, v in g.items()},
                          "caught": not g["pass"]}
    valid = held["pass"] and all(c["caught"] for c in controls.values())
    c0 = predict_utm(M, np.array([[CONTENT_W / 2, H / 2], [CONTENT_W / 2 + 1, H / 2], [CONTENT_W / 2, H / 2 + 1]]))
    px_m = (float(np.hypot(*(c0[1] - c0[0]))), float(np.hypot(*(c0[2] - c0[0]))))
    result = {
        "scheme": "p38-0707", "tag": a.tag, "built": datetime.now().astimezone().isoformat(timespec="seconds"),
        "palette": {"path": str(PALETTE), "sha256": sha, "content_width_px": CONTENT_W, "height_px": H},
        "pixel_convention": "x,y = array indices; (0,0) is the CENTRE of the top-left pixel (world-file style)",
        "px_to_lonlat": from_matrix(M),
        "ground_px_size_m": {"x": round(px_m[0], 3), "y": round(px_m[1], 3)},
        "reference": {"osm": str(PMTILES), "layer": "landuse kind wood|forest z14", "osm_wood_polygons": polys},
        "fit_log": log, "heldout_checkerboard_2km": {k: round(v, 2) if isinstance(v, float) else v for k, v in held.items()},
        "gate": GATE, "quadrants": quad, "controls": controls, "VALID": valid,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"p38-0707_{a.tag}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    lines = [f"p38-0707 transform {a.tag} - {result['built']}", *log,
             f"held-out (2 km checkerboard, both ways): {result['heldout_checkerboard_2km']}",
             f"quadrants: {quad}", "controls (must be caught):",
             *[f"  {k}: median {v['median_m']} m, p95 {v['p95_m']} m, bias E {v['bias_e_m']} N {v['bias_n_m']} -> "
               f"{'CAUGHT' if v['caught'] else 'NOT CAUGHT - GATE BLIND'}" for k, v in controls.items()],
             f"one palette px on the ground: {result['ground_px_size_m']}",
             f"VALID: {valid}"]
    (OUT / f"p38-0707_{a.tag}.report.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
