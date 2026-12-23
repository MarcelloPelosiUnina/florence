"""Offline z-buffered previews of web/data/ chunks (no browser): ground, roofs and walls in
different tints, back faces culled (a wrong winding shows up as a hole).

    python 14_render_previews.py OUT_DIR [shot ...]
"""
import json
import math
import sys
from pathlib import Path

import numba
import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract_reader import read_chunk, read_manifest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "web" / "data"

TINT = {"ground": (0.62, 0.64, 0.55), "roofs": (0.80, 0.46, 0.36), "steep": (0.72, 0.70, 0.66)}
STYLE_TINT = [(0.93, 0.86, 0.68), (0.66, 0.60, 0.50), (0.78, 0.62, 0.46), (0.97, 0.98, 0.94),
              (0.58, 0.47, 0.38), (0.45, 0.47, 0.52), (0.55, 0.68, 0.82),
              (0.80, 0.30, 0.75)]

# name: (target x, y, z, azimuth deg (from north, clockwise, camera position), elevation deg, distance, fov)
SHOTS = {
    "duomo_oblique": ((80, 25, -265), 215, 32, 330, 40),
    "duomo_top": ((80, 0, -265), 0, 90, 420, 40),
    "duomo_street": ("eye", (-5, 7, -300), (60, 30, -262), 80),
    "dome_close": ((113, 60, -275), 160, 25, 140, 40),
    "signoria_oblique": ((90, 20, 140), 290, 30, 280, 40),
    "signoria_street": ((100, 25, 150), 295, 8, 95, 75),
    "pontevecchio_oblique": ((-152, 5, 300), 90, 25, 230, 40),
    "pontevecchio_river": ((-152, 2, 300), 100, 3, 120, 60),
    "pontevecchio_top": ((-152, 0, 300), 0, 90, 260, 40),
    "residential_oblique": ((-500, 10, 400), 160, 40, 200, 40),
    "residential_street": ("eye", (-596, 7, 432), (-540, 8, 432), 75),
    "santacroce_oblique": ((600, 10, 220), 250, 30, 300, 40),
    "overview": ((0, 0, 0), 200, 40, 1900, 50),
    "trinita_river": ("eye", (-318, -1.5, 223), (-382, -0.5, 194), 70),
    "carraia_river": ("eye", (-560, -1.5, 100), (-627, -0.5, 65), 75),
    "grazie_river": ("eye", (236, 0, 471), (303, 1, 491), 75),
    "pontevecchio_under": ("eye", (-110, -1.0, 319), (-152, 1.5, 301), 80),
    "palazzovecchio_tower": ((75, 45, 152), 240, 20, 120, 45),
}


def load_all(bounds=None):
    if (DATA / "manifest.json").exists():
        chunks = read_manifest(DATA)["chunks"]
    else:   # before 12_build_extras has run
        chunks = json.loads((ROOT / "data" / "stageB" / "chunks_meta.json").read_text())
        for c in chunks:
            c["mesh"] = f"chunks/{c['id']}.bin"
    tris, cols, kinds = [], [], []
    for c in chunks:
        x0 = -1000 + 250 * c["ix"]
        z0 = -875 + 250 * c["iz"]
        if bounds is not None:
            bx0, bz0, bx1, bz1 = bounds
            if x0 > bx1 or x0 + 250 < bx0 or z0 > bz1 or z0 + 250 < bz0:
                continue
        _, ms = read_chunk(DATA / c["mesh"])
        for name, m in ms.items():
            if m["indexCount"] == 0:
                continue
            P = m["position"].astype(np.float64)
            T = P[m["index"].reshape(-1, 3)]
            if name == "walls":
                st = m["attr"][m["index"].reshape(-1, 3)[:, 0], 0]
                col = np.array(STYLE_TINT)[np.minimum(st, 7)]
                k = np.full(len(T), 2)
            else:
                col = np.tile(TINT[name], (len(T), 1))
                k = np.full(len(T), 0 if name == "ground" else 1)
                if name == "roofs":
                    n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
                    ny = n[:, 1] / (np.linalg.norm(n, axis=1) + 1e-12)
                    col[ny < 0.3] = TINT["steep"]
            tris.append(T)
            cols.append(col)
            kinds.append(k)
    return np.vstack(tris), np.vstack(cols), np.concatenate(kinds)


@numba.njit(cache=True)
def raster(S, D, C, W, H):
    """S (n,3,2) screen xy, D (n,3) depth (positive), C (n,3) colour."""
    img = np.zeros((H, W, 3), np.float32)
    img[:, :, 0] = 0.78
    img[:, :, 1] = 0.85
    img[:, :, 2] = 0.95
    zb = np.full((H, W), 1e30)
    for t in range(S.shape[0]):
        x0, y0 = S[t, 0, 0], S[t, 0, 1]
        x1, y1 = S[t, 1, 0], S[t, 1, 1]
        x2, y2 = S[t, 2, 0], S[t, 2, 1]
        area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
        if area >= 0:      # back face (screen y down => CCW from outside gives negative)
            continue
        xmin = max(0, int(math.floor(min(x0, min(x1, x2)))))
        xmax = min(W - 1, int(math.ceil(max(x0, max(x1, x2)))))
        ymin = max(0, int(math.floor(min(y0, min(y1, y2)))))
        ymax = min(H - 1, int(math.ceil(max(y0, max(y1, y2)))))
        if xmin > xmax or ymin > ymax:
            continue
        for py in range(ymin, ymax + 1):
            fy = py + 0.5
            for px in range(xmin, xmax + 1):
                fx = px + 0.5
                w0 = ((x1 - fx) * (y2 - fy) - (x2 - fx) * (y1 - fy)) / area
                w1 = ((x2 - fx) * (y0 - fy) - (x0 - fx) * (y2 - fy)) / area
                w2 = 1.0 - w0 - w1
                if w0 < 0 or w1 < 0 or w2 < 0:
                    continue
                z = w0 * D[t, 0] + w1 * D[t, 1] + w2 * D[t, 2]
                if z < zb[py, px]:
                    zb[py, px] = z
                    img[py, px, 0] = C[t, 0]
                    img[py, px, 1] = C[t, 1]
                    img[py, px, 2] = C[t, 2]
    return img


def render(T, col, target, az, el, dist, fov, W=1600, H=1000, ortho=False):
    target = np.array(target, float)
    a, e = math.radians(az), math.radians(el)
    # camera direction from target: azimuth from north (−z) clockwise towards east (+x)
    d = np.array([math.sin(a) * math.cos(e), math.sin(e), -math.cos(a) * math.cos(e)])
    eye = target + d * dist
    f = target - eye
    f /= np.linalg.norm(f)
    up = np.array([0.0, 1.0, 0.0]) if abs(f[1]) < 0.99 else np.array([0.0, 0.0, -1.0])
    r = np.cross(f, up)
    r /= np.linalg.norm(r)
    u = np.cross(r, f)
    rel = T - eye
    xs = rel @ r
    ys = rel @ u
    zs = rel @ f
    # lighting (sun from SW-ish, high)
    n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    n /= (np.linalg.norm(n, axis=1, keepdims=True) + 1e-12)
    L = np.array([-0.45, 0.75, 0.35])
    L /= np.linalg.norm(L)
    sh = 0.45 + 0.55 * np.clip(n @ L, 0, 1)
    C = (col * sh[:, None]).astype(np.float32)
    ok = (zs > 1.0).all(1)
    fl = 0.5 * W / math.tan(math.radians(fov) / 2)
    sx = W / 2 + fl * xs / np.maximum(zs, 1e-3)
    sy = H / 2 - fl * ys / np.maximum(zs, 1e-3)
    S = np.stack([sx, sy], -1)[ok]
    inview = ((S[:, :, 0].max(1) >= 0) & (S[:, :, 0].min(1) < W) & (S[:, :, 1].max(1) >= 0) & (S[:, :, 1].min(1) < H))
    img = raster(np.ascontiguousarray(S[inview]), np.ascontiguousarray(zs[ok][inview]),
                 np.ascontiguousarray(C[ok][inview]), W, H)
    return Image.fromarray((np.clip(img, 0, 1) * 255).astype(np.uint8))


def main():
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    names = sys.argv[2:] or list(SHOTS)
    allT = None
    for nm in names:
        if SHOTS[nm][0] == "eye":
            _, eye, target, fov = SHOTS[nm]
            d = np.subtract(eye, target)
            dist = float(np.linalg.norm(d))
            el = math.degrees(math.asin(d[1] / dist))
            az = math.degrees(math.atan2(d[0], -d[2]))
        else:
            target, az, el, dist, fov = SHOTS[nm]
        if nm == "overview":
            if allT is None:
                allT = load_all()
            T, col, _ = allT
        else:
            R = dist * 1.6 + 60
            T, col, _ = load_all((target[0] - R, target[2] - R, target[0] + R, target[2] + R))
        img = render(T, col, target, az, el, dist, fov)
        img.save(out / f"{nm}.png")
        print("wrote", out / f"{nm}.png", len(T), "triangles")


if __name__ == "__main__":
    main()

