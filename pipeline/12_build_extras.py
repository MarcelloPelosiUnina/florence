"""Stage B / extras: trees.bin (§4.5), places.json (§4.7), manifest.json (§4.1).

Needs 10_build_geometry.py (chunks, solid.bin, data/stageB/*.npy) and 11_build_rasters.py.
Run from pipeline/.
"""
import json
import os
import sys
import time

import numpy as np
from pyproj import Transformer
from scipy import ndimage as ndi
from scipy.spatial import cKDTree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import ROOT, WORK, E0, N0, H0, CRS  # noqa: E402
import geomlib as gl  # noqa: E402

OUT = ROOT / "web" / "data"
STAGE = ROOT / "data" / "stageB"

RANK1 = [  # (name in pois.geojson, kind override or None)
    ("Cattedrale di Santa Maria del Fiore", None),
    ("Battistero di San Giovanni", None),
    ("Campanile di Giotto", None),
    ("Palazzo Vecchio", "palace"),
    ("Piazza della Signoria", None),
    ("Galleria degli Uffizi", None),
    ("Ponte Vecchio", None),
    ("Basilica di Santa Croce", None),
    ("Basilica di Santa Maria Novella", None),
    ("Basilica di San Lorenzo", None),
    ("Palazzo Pitti", "palace"),
    ("Basilica di Santo Spirito", None),
    ("Piazza della Repubblica", None),
    ("Palazzo del Bargello", None),
    ("Basilica della Santissima Annunziata", None),
]
KINDS = {"church", "palace", "museum", "square", "bridge", "tower", "monument", "garden", "other"}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["features"]


def seed01(*vals):
    h = 2166136261
    for v in vals:
        for b in np.float64(v).tobytes():
            h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return (h >> 8) / float(1 << 24)


def sample(grid, x, z):
    u, v = gl.xz_to_uv(np.asarray(x, float), np.asarray(z, float))
    return gl.bilinear(grid, np.ascontiguousarray(u), np.ascontiguousarray(v))


def cell_idx(x, z, shape):
    u, v = gl.xz_to_uv(np.asarray(x, float), np.asarray(z, float))
    j = np.clip(u.astype(int), 0, shape[1] - 1)
    i = np.clip(v.astype(int), 0, shape[0] - 1)
    return i, j


def build_trees(dsmc, dtm, gm, green, solid1):
    nd = dsmc - dtm
    shape = nd.shape
    # block / river mask at 0.5 m from solid.bin (1 m)
    solid05 = np.repeat(np.repeat(solid1, 2, 0), 2, 1)
    blocked = solid05 != 0

    def inside_aoi(x, z):
        return (x > gl.X_MIN) & (x < -gl.X_MIN) & (z > gl.Z_MIN) & (z < -gl.Z_MIN)

    com = load(WORK / "trees_comune.geojson")
    cx, cz = gl.en_to_xz(np.array([f["geometry"]["coordinates"][0] for f in com]),
                         np.array([f["geometry"]["coordinates"][1] for f in com]))
    circ = np.array([f["properties"].get("CIRCONF_CM") or np.nan for f in com], float)
    osm = load(WORK / "osm" / "trees.geojson")
    ox, oz = gl.en_to_xz(np.array([f["geometry"]["coordinates"][0] for f in osm]),
                         np.array([f["geometry"]["coordinates"][1] for f in osm]))
    m = inside_aoi(cx, cz)
    cx, cz, circ = cx[m], cz[m], circ[m]
    m = inside_aoi(ox, oz)
    ox, oz = ox[m], oz[m]
    # dedupe OSM against Comune (same tree mapped twice) and within OSM
    d, _ = cKDTree(np.column_stack([cx, cz])).query(np.column_stack([ox, oz]))
    keep = d > 2.5
    ox, oz = ox[keep], oz[keep]
    n_osm_dup = int((~keep).sum())
    src = [np.zeros(len(cx), int), np.ones(len(ox), int)]
    X = np.concatenate([cx, ox])
    Z = np.concatenate([cz, oz])
    C = np.concatenate([circ, np.full(len(ox), np.nan)])
    S = np.concatenate(src)

    # canopy peaks of (DSM - DTM) outside blocks, where the orthophoto is green
    ndc = np.where(blocked, 0, nd)
    sm = ndi.gaussian_filter(ndc, 1.0)
    gfrac = ndi.uniform_filter(green.astype(np.float32), 7)
    peak = (sm == ndi.maximum_filter(sm, size=9)) & (sm > 4.0) & (gfrac > 0.3) & ~blocked
    pi, pj = np.nonzero(peak)
    px, pz = gl.uv_to_xz(pj + 0.5, pi + 0.5)
    if len(X):
        d, _ = cKDTree(np.column_stack([X, Z])).query(np.column_stack([px, pz]))
        far = d > 3.0
        px, pz = px[far], pz[far]
    X = np.concatenate([X, px])
    Z = np.concatenate([Z, pz])
    C = np.concatenate([C, np.full(len(px), np.nan)])
    S = np.concatenate([S, np.full(len(px), 2)])

    # drop trees standing inside blocks or in the river
    ii, jj = cell_idx(X, Z, shape)
    ok = ~blocked[ii, jj]
    n_blocked = int((~ok).sum())
    X, Z, C, S = X[ok], Z[ok], C[ok], S[ok]
    ii, jj = ii[ok], jj[ok]

    # height and crown from the DSM where available
    H = np.zeros(len(X))
    R = np.zeros(len(X))
    from_dsm = np.zeros(len(X), bool)
    w = 6
    for k in range(len(X)):
        i, j = ii[k], jj[k]
        i0, i1, j0, j1 = max(0, i - w), min(shape[0], i + w + 1), max(0, j - w), min(shape[1], j + w + 1)
        win = ndc[i0:i1, j0:j1]
        gw = green[i0:i1, j0:j1]
        near = ndc[max(0, i - 4):i + 5, max(0, j - 4):j + 5]
        hmax = float(near.max()) if near.size else 0.0
        gnear = float(green[max(0, i - 4):i + 5, max(0, j - 4):j + 5].mean()) if near.size else 0.0
        if hmax > 2.5 and gnear > 0.25 and hmax < 40:
            crown = (win > 0.5 * hmax) & gw
            area = crown.sum() * gl.RES * gl.RES
            H[k] = hmax
            R[k] = np.clip(np.sqrt(area / np.pi), 1.2, 9.0)
            from_dsm[k] = True
        else:
            c = C[k]
            H[k] = np.clip(3.0 + 0.04 * c, 4.0, 22.0) if np.isfinite(c) else 7.0
            R[k] = np.clip(0.3 * H[k], 1.5, 6.0)
    Y = sample(gm, X, Z) - H0
    seeds = np.array([seed01(x, z) for x, z in zip(X, Z)])
    rec = np.column_stack([X, Y, Z, H, R, seeds]).astype("<f4")
    rec.tofile(OUT / "trees.bin")
    stats = {"count": int(len(rec)), "comune": int((S == 0).sum()), "osm": int((S == 1).sum()),
             "dsm_peaks": int((S == 2).sum()), "osm_dupes_dropped": n_osm_dup,
             "dropped_in_blocks_or_river": n_blocked, "height_from_dsm": int(from_dsm.sum())}
    return stats


def build_places(dsmc, dtm, gm):
    feats = load(WORK / "osm" / "pois.geojson")
    best = {}
    for f in feats:
        p = f["properties"]
        name = (p.get("name") or "").strip()
        if not name:
            continue
        e, n = f["geometry"]["coordinates"][:2]
        x, z = e - E0, N0 - n
        if not (gl.X_MIN < x < -gl.X_MIN and gl.Z_MIN < z < -gl.Z_MIN):
            continue
        cand = {"name": name, "kind": p.get("_kind") if p.get("_kind") in KINDS else "other",
                "x": x, "z": z, "area": float(p.get("_area_m2") or 0.0),
                "wiki": bool(p.get("wikidata") or p.get("wikipedia")), "type": p.get("osm_type")}
        o = best.get(name)
        if o is None or cand["area"] > o["area"]:
            best[name] = cand
    rank1 = {n: k for n, k in RANK1}
    nd = dsmc - dtm
    r = 60  # 30 m in 0.5 m cells
    out = []
    for name, c in best.items():
        i, j = cell_idx(c["x"], c["z"], nd.shape)
        i, j = int(i), int(j)
        yy, xx = np.ogrid[-r:r + 1, -r:r + 1]
        disk = xx * xx + yy * yy <= r * r
        i0, i1, j0, j1 = max(0, i - r), min(nd.shape[0], i + r + 1), max(0, j - r), min(nd.shape[1], j + r + 1)
        win = nd[i0:i1, j0:j1]
        dk = disk[(i0 - i + r):(i1 - i + r), (j0 - j + r):(j1 - j + r)]
        height = float(win[dk].max()) if dk.any() else 0.0
        y = float(sample(gm, [c["x"]], [c["z"]])[0]) - H0
        if name in rank1:
            rank = 1
            kind = rank1[name] or c["kind"]
        elif c["wiki"] and c["kind"] != "other" and (c["type"] != "node" or c["kind"] in ("tower", "museum")):
            rank = 2
            kind = c["kind"]
        else:
            rank = 3
            kind = c["kind"]
        out.append({"name": name, "kind": kind, "x": round(c["x"], 1), "y": round(y, 2),
                    "z": round(c["z"], 1), "height": round(max(0.0, height), 1), "rank": rank})
    missing = [n for n in rank1 if n not in best]
    out.sort(key=lambda p: (p["rank"], -p["height"], p["name"]))
    with open(OUT / "places.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=0)
    cnt = {k: sum(1 for p in out if p["rank"] == k) for k in (1, 2, 3)}
    return {"by_rank": cnt, "missing_rank1": missing}


def build_manifest(tree_count):
    meta = json.loads((STAGE / "chunks_meta.json").read_text(encoding="utf-8"))
    lon, lat = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True).transform(E0, N0)
    chunks = []
    for c in sorted(meta, key=lambda c: (c["iz"], c["ix"])):
        chunks.append({"id": c["id"], "ix": c["ix"], "iz": c["iz"], "minY": c["minY"], "maxY": c["maxY"],
                       "mesh": f"chunks/{c['id']}.bin", "ortho": f"ortho/{c['id']}.jpg",
                       "triangles": c["triangles"]})
    man = {
        "version": 1,
        "name": "Firenze — centro storico",
        "crs": CRS,
        "origin": {"e": E0, "n": N0, "h": H0, "lon": round(lon, 7), "lat": round(lat, 7)},
        "bounds": {"minX": -1000, "maxX": 1000, "minZ": -875, "maxZ": 875,
                   "minY": round(min(c["minY"] for c in chunks), 2),
                   "maxY": round(max(c["maxY"] for c in chunks), 2)},
        "chunkSize": 250,
        "chunks": chunks,
        "ground": {"file": "ground.bin", "width": 2000, "height": 1750, "cell": 1.0,
                   "scale": 0.01, "offset": -20.0},
        "solid": {"file": "solid.bin", "width": 2000, "height": 1750, "cell": 1.0},
        "minimap": {"file": "minimap.jpg", "width": 1600, "height": 1400},
        "trees": {"file": "trees.bin", "count": int(tree_count)},
        "water": "water.json",
        "places": "places.json",
        "attribution": [
            {"label": "LiDAR 2023 (DSM/DTM 0,5 m) © Comune di Firenze", "license": "CC BY 4.0",
             "url": "https://datigis.comune.fi.it/grid/MDS_LIDAR_2023_ASCII.zip"},
            {"label": "Ortofoto 2017 © Comune di Firenze",
             "license": "nessuna licenza dichiarata: uso da chiarire con il Comune prima della pubblicazione",
             "url": "https://tms.comune.fi.it/tiles/service/wmts"},
            {"label": "© OpenStreetMap contributors", "license": "ODbL 1.0",
             "url": "https://www.openstreetmap.org/copyright"},
            {"label": "Alberi pubblici © Comune di Firenze", "license": "CC BY 4.0",
             "url": "https://datigis.comune.fi.it/json/alberi_pubblici.json"},
        ],
    }
    with open(OUT / "manifest.json", "w", encoding="utf-8") as f:
        json.dump(man, f, ensure_ascii=False, indent=1)
    return man


def main():
    t0 = time.time()
    dsmc = np.load(STAGE / "dsmc.npy")
    dtm = np.load(STAGE / "dtm.npy")
    gm = np.load(STAGE / "gm.npy")
    # permissive vegetation mask (shaded crowns are dark green): ortho averaged to 0.5 m
    import rasterio
    from rasterio.enums import Resampling
    with rasterio.open(WORK / "ortho.tif") as r:
        R_, G_, B_ = r.read(out_shape=(3, dsmc.shape[0], dsmc.shape[1]),
                            resampling=Resampling.average).astype(np.float32)
    green = (2 * G_ - R_ - B_ > 6) & (G_ > R_) & (G_ >= B_ - 4)
    del R_, G_, B_
    solid1 = np.fromfile(OUT / "solid.bin", dtype=np.uint8).reshape(1750, 2000)
    ts = build_trees(dsmc, dtm, gm, green, solid1)
    log("trees", ts)
    ps = build_places(dsmc, dtm, gm)
    log("places", ps)
    build_manifest(ts["count"])
    with open(STAGE / "extras_stats.json", "w", encoding="utf-8") as f:
        json.dump({"trees": ts, "places": ps}, f, indent=1)
    log(f"done in {time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
