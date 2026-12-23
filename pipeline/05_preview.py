"""Alignment previews and checks for data/work/ (writes data/work/preview/*.png + checks.json).

Offsets are reported as the shift (dE, dN) in metres that, applied to the layer named first,
best matches the DSM. Nothing is shifted in the data; this script only measures.
"""
import json

import numpy as np
import rasterio
from PIL import Image, ImageDraw
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.features import rasterize
from rasterio.windows import from_bounds
from scipy import ndimage
from shapely.geometry import shape

from common import AOI_N, AOI_W, DEM_RES, OSM_OUT, PREVIEW, WORK

T = Transformer.from_crs(4326, 25832, always_xy=True)
SITES = {"duomo": (11.25617, 43.77314), "ponte_vecchio": (11.25313, 43.76797)}
HALF = 200.0


def load_fc(name):
    return json.loads((OSM_OUT / name).read_text(encoding="utf-8"))["features"]


def hillshade(z, res, az=315, alt=45):
    gy, gx = np.gradient(z, res)
    slope = np.arctan(np.hypot(gx, gy))
    aspect = np.arctan2(-gx, gy)
    a, b = np.radians(az), np.radians(alt)
    hs = np.sin(b) * np.cos(slope) + np.cos(b) * np.sin(slope) * np.cos(a - aspect)
    return np.clip(hs * 255, 0, 255).astype(np.uint8)


def rings_of(geom):
    g = geom["coordinates"]
    polys = [g] if geom["type"] == "Polygon" else g
    for p in polys:
        for r in p:
            yield r


def draw_outlines(img, feats, x0, y0, px, color, width=1):
    d = ImageDraw.Draw(img)
    for f in feats:
        if f["geometry"]["type"] not in ("Polygon", "MultiPolygon"):
            continue
        for r in rings_of(f["geometry"]):
            d.line([((x - x0) / px, (y0 - y) / px) for x, y in r], fill=color, width=width)
    return img


def best_shift(a, b, maxpx):
    """Integer+parabolic subpixel shift s=(rows, cols) such that b shifted by s best matches a
    (normalised cross-correlation). Returns (drow, dcol, peak_ncc, ncc_at_zero)."""
    a = (a - a.mean()) / (a.std() + 1e-9)
    b = (b - b.mean()) / (b.std() + 1e-9)
    m = maxpx
    ac = a[m:-m, m:-m]
    sc = np.zeros((2 * m + 1, 2 * m + 1))
    for i, dr in enumerate(range(-m, m + 1)):
        for j, dc in enumerate(range(-m, m + 1)):
            bs = b[m - dr:b.shape[0] - m - dr, m - dc:b.shape[1] - m - dc]
            sc[i, j] = (ac * bs).mean()
    i, j = np.unravel_index(np.argmax(sc), sc.shape)

    def sub(v0, v1, v2):
        den = v0 - 2 * v1 + v2
        return 0.0 if den == 0 else 0.5 * (v0 - v2) / den
    di = sub(sc[i - 1, j], sc[i, j], sc[i + 1, j]) if 0 < i < 2 * m else 0.0
    dj = sub(sc[i, j - 1], sc[i, j], sc[i, j + 1]) if 0 < j < 2 * m else 0.0
    return i - m + di, j - m + dj, float(sc[i, j]), float(sc[m, m])


def edges(z):
    return np.hypot(ndimage.sobel(z, 0), ndimage.sobel(z, 1))


def main():
    PREVIEW.mkdir(parents=True, exist_ok=True)
    with rasterio.open(WORK / "dsm.tif") as d:
        dsm = d.read(1)
        tr = d.transform
    with rasterio.open(WORK / "dtm.tif") as d:
        dtm = d.read(1)
    with rasterio.open(WORK / "ortho.tif") as o:
        # ortho on the 0.5 m DEM grid, for correlation and the overview
        ortho05 = o.read(out_shape=(3, dsm.shape[0], dsm.shape[1]), resampling=Resampling.average)
    nd = dsm - dtm
    hs = hillshade(dsm, DEM_RES)
    bld = load_fc("buildings.geojson")
    bmask = rasterize(((shape(f["geometry"]), 1) for f in bld), out_shape=dsm.shape,
                      transform=tr, dtype=np.uint8)
    checks = {}

    # ---- offsets, per 500 m block and per site ---------------------------------------
    gray = ortho05.astype(np.float32).mean(0)
    e_dsm = np.clip(edges(dsm), 0, 40)
    e_orth = edges(ndimage.gaussian_filter(gray, 0.7))
    e_osm = edges(bmask.astype(np.float32))
    m_dsm = (nd > 2.5).astype(np.float32)

    def measure(r0, r1, c0, c1, maxpx=16):
        out = {}
        for name, a, b in (("osm_mask_vs_ndsm_mask", m_dsm, bmask.astype(np.float32)),
                           ("osm_edges_vs_dsm_edges", e_dsm, e_osm),
                           ("ortho_edges_vs_dsm_edges", e_dsm, e_orth),
                           ("osm_edges_vs_ortho_edges", e_orth, e_osm)):
            dr, dc, pk, z0 = best_shift(a[r0:r1, c0:c1], b[r0:r1, c0:c1], maxpx)
            out[name] = {"dE": round(dc * DEM_RES, 2), "dN": round(-dr * DEM_RES, 2),
                         "ncc": round(pk, 3), "ncc_at_0": round(z0, 3)}
        return out

    blocks = {}
    for bi in range(4):
        for bj in range(4):
            r0, c0 = bi * 875, bj * 1000
            key = f"E{AOI_W + bj * 500:.0f}_N{AOI_N - (bi + 1) * 437.5:.0f}"
            blocks[key] = measure(r0, r0 + 875, c0, c0 + 1000)
    checks["offsets_blocks_500x437m"] = blocks

    # ---- site previews -----------------------------------------------------------------
    for site, (lon, lat) in SITES.items():
        e, n = T.transform(lon, lat)
        e, n = round(e), round(n)
        c0, r0 = int((e - HALF - AOI_W) / DEM_RES), int((AOI_N - (n + HALF)) / DEM_RES)
        k = int(2 * HALF / DEM_RES)
        checks[f"offsets_{site}"] = measure(r0, r0 + k, c0, c0 + k)
        up = 2
        im = Image.fromarray(hs[r0:r0 + k, c0:c0 + k]).convert("RGB").resize((k * up, k * up),
                                                                            Image.NEAREST)
        draw_outlines(im, bld, e - HALF, n + HALF, DEM_RES / up, (255, 40, 40))
        im.save(PREVIEW / f"{site}_hillshade_osm.png")
        with rasterio.open(WORK / "ortho.tif") as o:
            w = from_bounds(e - HALF, n - HALF, e + HALF, n + HALF, o.transform)
            rgb = o.read(window=w).transpose(1, 2, 0)
        im = Image.fromarray(rgb)
        draw_outlines(im, bld, e - HALF, n + HALF, 0.2, (255, 230, 0), width=2)
        im.save(PREVIEW / f"{site}_ortho_osm.png")
        print(site, e, n, json.dumps(checks[f"offsets_{site}"]))

    # ---- overview (1 m) ------------------------------------------------------------------
    ov = Image.fromarray(ortho05.transpose(1, 2, 0)).resize((2000, 1750), Image.LANCZOS)
    hs1 = Image.fromarray(hs).resize((2000, 1750), Image.BILINEAR).convert("RGB")
    ov = Image.blend(ov, hs1, 0.35)
    draw_outlines(ov, bld, AOI_W, AOI_N, 1.0, (255, 40, 40))
    draw_outlines(ov, load_fc("water.geojson"), AOI_W, AOI_N, 1.0, (0, 160, 255), width=3)
    draw_outlines(ov, [f for f in load_fc("bridges.geojson")], AOI_W, AOI_N, 1.0, (0, 255, 0), 3)
    ov.save(PREVIEW / "overview_ortho_hillshade_osm.png")
    Image.fromarray(np.clip((nd + 2) * 6, 0, 255).astype(np.uint8)).resize(
        (2000, 1750), Image.BILINEAR).save(PREVIEW / "overview_ndsm.png")

    # ---- DEM sanity on water and bridges ---------------------------------------------------
    def stats(feats, arr):
        m = rasterize(((shape(f["geometry"]), 1) for f in feats
                       if f["geometry"]["type"] != "LineString"), out_shape=dsm.shape,
                      transform=tr, dtype=np.uint8).astype(bool)
        v = arr[m]
        return {"px": int(m.sum()), "p5": float(np.percentile(v, 5)),
                "p50": float(np.median(v)), "p95": float(np.percentile(v, 95))} if m.any() else {}

    water = [f for f in load_fc("water.geojson") if f["properties"].get("water") == "river"]
    brid = [f for f in load_fc("bridges.geojson") if f["properties"].get("man_made") == "bridge"]
    checks["arno"] = {"dtm": stats(water, dtm), "dsm": stats(water, dsm),
                      "dsm_minus_dtm": stats(water, nd)}
    checks["bridges_man_made"] = {
        f["properties"].get("name", f["properties"]["osm_id"]):
            {"dtm": stats([f], dtm), "dsm_minus_dtm": stats([f], nd)} for f in brid}
    i = np.unravel_index(np.argmin(dtm), dtm.shape)
    checks["dtm_min_EN"] = [AOI_W + (i[1] + .5) * DEM_RES, AOI_N - (i[0] + .5) * DEM_RES,
                            float(dtm[i])]
    neg = nd < -0.5
    lab, n = ndimage.label(neg)
    checks["ndsm_negative_regions"] = int(n)
    checks["ndsm_min"] = float(nd.min())
    (PREVIEW / "checks.json").write_text(json.dumps(checks, indent=1, ensure_ascii=False),
                                         encoding="utf-8")
    print(json.dumps({k: v for k, v in checks.items() if k != "offsets_blocks_500x437m"},
                     indent=1, ensure_ascii=False))
    for k, v in blocks.items():
        print(k, {n: (x["dE"], x["dN"], x["ncc"]) for n, x in v.items()})


if __name__ == "__main__":
    main()
