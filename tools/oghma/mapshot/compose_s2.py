#!/usr/bin/env python3
"""Cloud-free green-season mosaic per Sentinel-2 tile, honestly: one base day, holes filled from the
nearest clear days, nothing blended. Owner's request 04.12.2026 («супер аккуратно, чтобы карта была
правдивой»).

For each tile the plan lists scenes in priority order (base first). A pixel is taken from the FIRST
scene where the scene-classification mask (SCL, L2A) says it is clear: not no-data/defective (0, 1),
not cloud shadow (3), not cloud (8, 9), not cirrus (10), not snow (11). The cloudy mask is grown by
300 m first, so cloud edges and their haze do not leak in. Pixels are copied, never averaged, so every
pixel of the result is one real moment of one real scene, in the scene's own grid (all scenes of one
tile share the same 10 m grid; this is checked, not assumed). What came from where is written next to
the result as JSON, and a pixel still cloudy in every scene is counted - never invented.

    tools/upstream/mapshot/.venv/bin/python tools/upstream/mapshot/compose_s2.py [--dest DIR] [--raw DIR]
"""
import argparse
import json
import subprocess
from pathlib import Path

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.windows import Window

BASE = "https://e84-earth-search-sentinel-data.s3.us-west-2.amazonaws.com/sentinel-2-c1-l2a"
CLOUDY = (0, 1, 3, 8, 9, 10, 11)
GROW_PX20 = 15            # 15 x 20 m = 300 m around every cloudy SCL cell
BLOCK = 1830              # 10980 / 6: rows per window at 10 m (SCL has half as many)

# base day first, then the nearest clear days (catalogue checked 04.12.2026, cloud % per whole tile)
PLAN = {
    "36TXT": ["S2C_T36TXT_20260629T084401_L2A", "S2C_T36TXT_20260719T084439_L2A", "S2B_T36TXT_20260614T083930_L2A"],
    "36TYT": ["S2A_T36TYT_20260728T082752_L2A", "S2A_T36TYT_20260718T083647_L2A", "S2C_T36TYT_20260719T084439_L2A"],
    "36UXU": ["S2A_T36UXU_20260701T084529_L2A", "S2B_T36UXU_20260614T083930_L2A"],
    "36UYU": ["S2A_T36UYU_20260701T084529_L2A", "S2C_T36UYU_20260719T084439_L2A"],
    "37TCN": ["S2B_T37TCN_20260701T083306_L2A", "S2A_T37TCN_20260718T083647_L2A", "S2A_T37TCN_20260728T082752_L2A"],
    "37UCP": ["S2B_T37UCP_20260701T083306_L2A", "S2B_T37UCP_20260621T083307_L2A"],
    "37TCM": ["S2B_T37TCM_20260701T083306_L2A", "S2A_T37TCM_20260708T083616_L2A"],
    "36TYS": ["S2B_T36TYS_20260701T083306_L2A", "S2A_T36TYS_20260708T083616_L2A"],
}


def binary_dilation(b: np.ndarray, iterations: int) -> np.ndarray:
    """Square dilation by `iterations` cells, separable, numpy only (no scipy in this venv)."""
    out = b.copy()
    for axis in (0, 1):
        acc = out.copy()
        for k in range(1, iterations + 1):
            sl_a = [slice(None)] * 2; sl_b = [slice(None)] * 2
            sl_a[axis] = slice(k, None); sl_b[axis] = slice(None, -k)
            acc[tuple(sl_a)] |= out[tuple(sl_b)]
            acc[tuple(sl_b)] |= out[tuple(sl_a)]
        out = acc
    return out


def path_of(scene: str) -> str:
    t = scene.split("_")[1][1:]          # T36TXT -> 36TXT
    d = scene.split("_")[2]
    return f"{t[:2]}/{t[2]}/{t[3:]}/{d[:4]}/{int(d[4:6])}/{scene}"


def fetch(scene: str, raw: Path) -> tuple[Path, Path]:
    out = []
    for asset in ("TCI", "SCL"):
        p = raw / f"{scene}_{asset}.tif"
        if not p.exists() or p.stat().st_size == 0:
            part = p.with_suffix(".part")
            subprocess.run(["curl", "-sSf", "--retry", "3", "-o", str(part),
                            f"{BASE}/{path_of(scene)}/{asset}.tif"], check=True)
            part.rename(p)
        out.append(p)
    return out[0], out[1]


def compose(tile: str, scenes: list[str], raw: Path, dest: Path) -> dict:
    files = [fetch(s, raw) for s in scenes]
    tcis = [rasterio.open(t) for t, _ in files]
    scls = [rasterio.open(s) for _, s in files]
    g = tcis[0]
    for t in tcis[1:]:
        if (t.crs, t.transform, t.width, t.height) != (g.crs, g.transform, g.width, g.height):
            raise SystemExit(f"{tile}: {t.name} is not on the base grid - refusing to mix")
    base_day = scenes[0].split("_")[2][:8]
    out_path = dest / f"S2M_T{tile}_{base_day}T000000_L2A.tif"
    prof = g.profile.copy()
    prof.update(driver="GTiff", compress="JPEG", jpeg_quality=92, photometric="YCBCR", tiled=True,
                blockxsize=512, blockysize=512, nodata=None)
    taken = np.zeros(len(scenes) + 1, dtype=np.int64)       # last slot = cloudy everywhere
    tmp = out_path.with_suffix(".part.tif")
    with rasterio.open(tmp, "w", **prof) as dst:
        for r0 in range(0, g.height, BLOCK):
            h = min(BLOCK, g.height - r0)
            win = Window(0, r0, g.width, h)
            # SCL at 20 m: read the matching window with a margin for the dilation, upsample x2
            m = GROW_PX20 + 2
            s0 = max(0, r0 // 2 - m); s1 = min(scls[0].height, (r0 + h) // 2 + m)
            done = np.zeros((h, g.width), dtype=bool)
            res = np.zeros((3, h, g.width), dtype=np.uint8)
            for k, (t, s) in enumerate(zip(tcis, scls)):
                scl = s.read(1, window=Window(0, s0, s.width, s1 - s0))
                bad = binary_dilation(np.isin(scl, CLOUDY), iterations=GROW_PX20)
                bad10 = np.repeat(np.repeat(bad, 2, axis=0), 2, axis=1)
                off = r0 - s0 * 2
                bad10 = bad10[off:off + h, :g.width]
                rgb = t.read(window=win)
                bad10 |= rgb.sum(axis=0) == 0
                use = ~bad10 & ~done
                res[:, use] = rgb[:, use]
                taken[k] += int(use.sum())
                done |= use
            # still cloudy in every scene: keep the BASE pixel (a real cloud) rather than invent ground
            left = ~done
            if left.any():
                rgb = tcis[0].read(window=win)
                res[:, left] = rgb[:, left]
                taken[-1] += int((left & (rgb.sum(axis=0) > 0)).sum())
            dst.write(res, window=win)
    tmp.rename(out_path)
    total = g.width * g.height
    info = {"tile": tile, "file": out_path.name, "grid_checked": True,
            "share": {scenes[i].split("_")[2][:8]: round(taken[i] / total * 100, 2) for i in range(len(scenes))},
            "cloudy_everywhere_pct": round(taken[-1] / total * 100, 3)}
    (dest / f"{out_path.stem}.json").write_text(json.dumps(info, indent=1))
    return info


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", default="/var/lib/upstream-sat/s2-junjul", type=Path)
    ap.add_argument("--raw", default="/var/lib/upstream-sat/s2-junjul-raw", type=Path)
    ap.add_argument("--tiles", nargs="*")
    a = ap.parse_args()
    a.dest.mkdir(parents=True, exist_ok=True); a.raw.mkdir(parents=True, exist_ok=True)
    for tile, scenes in PLAN.items():
        if a.tiles and tile not in a.tiles:
            continue
        print(json.dumps(compose(tile, scenes, a.raw, a.dest), ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
