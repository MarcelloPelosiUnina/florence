"""Stage B / geometry: data/work/ -> web/data/chunks/*.bin, ground.bin, solid.bin, water.json.

See docs/data-contract.md §4.2, §4.4, §4.6. Run from pipeline/:
    python 10_build_geometry.py [--region x0 z0 x1 z1] [--workers N]
Intermediate arrays and the build log go to data/stageB/.
"""
import argparse
import json
import math
import os
import sys
import time
from multiprocessing import Pool

import numpy as np
import rasterio
import shapely
from rasterio.enums import Resampling
from scipy import ndimage as ndi
from shapely.geometry import box, shape, Point
from shapely.ops import unary_union

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import ROOT, WORK, H0, DEM_W, DEM_H  # noqa: E402
import geomlib as gl  # noqa: E402
import roofs_v2 as rv2  # noqa: E402

OUT = ROOT / "web" / "data"
STAGE = ROOT / "data" / "stageB"

# ----------------------------------------------------------------- parameters
TOL_ROOF = 0.20      # m, vertical error bound of the roof TIN on smooth surfaces
K_ROOF = 0.25        # extra tolerance per metre of local discontinuity (steps / mixed pixels)
TOL_EDGE = 0.15      # m, roof-edge profile tolerance (wall tops)
TOL_GROUND = 0.20
K_GROUND = 0.35
TOL_DECK = 0.15
WALL_SINK = 0.30     # walls extend this far below the terrain to hide TIN error
LOW_ND = 1.5         # m above terrain: "ground level" inside a footprint
COURT_MIN_PX = 16    # 4 m2
EDGE_BAND = 5.0      # px from the outline considered for skirt repair
CLOSE_SE = 5         # px, grey closing size for the skirt repair
SKIRT_DROP = 1.0     # m below the inner roof height that counts as "caught the street"
SMOOTH = True
TOGGLE = True
SPIKE = 1.0          # m above/below all 8 neighbours = isolated spike

V2 = True            # round 2: roof regions + internal walls (roofs_v2.py)
INNER_MIN_DZ = 0.05  # m: heights within roofs_v2.UNIFY are merged at shared vertices, so any
                     # remaining difference is a real step and gets a wall (watertight)

STYLE = {"plaster": 0, "stone": 1, "church": 2, "marble": 3, "tower": 4, "plain": 5, "modern": 6,
         "party": 7}
STYLE_NAMES = {v: k for k, v in STYLE.items()}

# explicit overrides (OSM way/relation ids, checked in buildings.geojson)
MARBLE_IDS = {43768260: "Cattedrale di Santa Maria del Fiore",
              166821303: "Battistero di San Giovanni",
              251650632: "Campanile di Giotto"}
# marble facade only: facade outward direction in scene (x, z)
FACADE_MARBLE = {777563049: (-1.0, 0.0),   # Santa Croce, facade on the piazza to the west
                 449369047: (0.0, 1.0)}    # Santa Maria Novella, facade on the piazza to the south
STONE_IDS = {1461712, 1637338, 2951949, 1379977, 4103996, 307153268, 442508011, 43284457,
             477279033, 307153259, 6748304, 307174621, 307174626}
TOWER_IDS = {24879633}  # Forte di Belvedere (fortification)
CHURCH_BUILDINGS = {"church", "cathedral", "basilica", "chapel", "baptistery", "monastery",
                    "convent", "temple", "synagogue", "mosque"}
MODERN_BUILDINGS = {"train_station", "transportation", "industrial", "garage", "garages",
                    "parking", "greenhouse", "kiosk", "service", "warehouse", "toilets"}


# ----------------------------------------------------------------- helpers
def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def load_geojson(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["features"]


def to_xz(geom_json):
    g = shape(geom_json)
    if not g.is_valid:
        g = g.buffer(0)
    return gl.geom_en_to_xz(g)


def polys_of(g):
    if g is None or g.is_empty:
        return []
    if g.geom_type == "Polygon":
        return [g]
    if g.geom_type in ("MultiPolygon", "GeometryCollection"):
        out = []
        for p in g.geoms:
            out.extend(polys_of(p))
        return out
    return []


def clean_poly(p, min_area=2.0, min_hole=2.0):
    """Drop tiny holes, make valid."""
    if p.area < min_area:
        return None
    holes = [h for h in p.interiors if shapely.Polygon(h).area >= min_hole]
    q = shapely.Polygon(p.exterior, holes)
    if not q.is_valid:
        q = q.buffer(0)
    return q


def parse_levels(v):
    if v is None:
        return None
    try:
        s = str(v).replace(",", ".").split(";")[0]
        x = float(s)
        if 0 < x < 60:
            return int(round(x))
    except ValueError:
        pass
    return None


def seed_of(osm_id):
    return int((int(osm_id) * 2654435761) % (2 ** 32)) >> 24


def style_of(p):
    oid = int(p["osm_id"])
    b = p.get("building", "yes")
    name = p.get("name", "") or ""
    if oid in MARBLE_IDS:
        return STYLE["marble"]
    if oid in FACADE_MARBLE:
        return STYLE["church"]
    if oid in STONE_IDS:
        return STYLE["stone"]
    if oid in TOWER_IDS:
        return STYLE["tower"]
    if b == "roof":
        return STYLE["plain"]
    if (p.get("man_made") == "tower" or b in ("tower", "fort", "castle") or "tower:type" in p
            or p.get("historic") in ("tower", "city_gate", "city_walls", "fort", "castle")
            or p.get("barrier") == "city_wall"
            or (name.startswith("Torre") and shape_area_hint(p) < 600)):
        return STYLE["tower"]
    if (b in CHURCH_BUILDINGS or p.get("amenity") == "place_of_worship"
            or name.startswith(("Basilica", "Chiesa", "Cappella", "Oratorio", "Badia"))):
        return STYLE["church"]
    if b in MODERN_BUILDINGS:
        return STYLE["modern"]
    sd = str(p.get("start_date", ""))[:4]
    if sd.isdigit() and int(sd) >= 1900:
        return STYLE["modern"]
    if (b == "palace" or name.startswith(("Palazzo", "Palagio", "Loggia"))
            or p.get("historic") in ("building", "palace", "manor", "monument")):
        return STYLE["stone"]
    return STYLE["plaster"]


def shape_area_hint(p):
    return p.get("_area", 0.0)


# ----------------------------------------------------------------- worker side
G = {}


def init_worker(stage_dir):
    for k in ("dsmc", "dtm", "gm", "green", "deckf", "dk"):
        G[k] = np.load(os.path.join(stage_dir, k + ".npy"), mmap_mode="r")


def window_for(bounds_xz, margin_px=6):
    minx, minz, maxx, maxz = bounds_xz
    j0 = max(0, int(math.floor((minx - gl.X_MIN) / gl.RES)) - margin_px)
    j1 = min(DEM_W, int(math.ceil((maxx - gl.X_MIN) / gl.RES)) + margin_px)
    i0 = max(0, int(math.floor((minz - gl.Z_MIN) / gl.RES)) - margin_px)
    i1 = min(DEM_H, int(math.ceil((maxz - gl.Z_MIN) / gl.RES)) + margin_px)
    return i0, i1, j0, j1


def courtyards_from_dsm(M0, dsm, ref, green):
    nd = dsm - ref
    low = M0 & (nd < LOW_ND)
    st = np.ones((3, 3), bool)
    seeds = ndi.binary_opening(low, structure=st)
    if not seeds.any():
        return None
    cand = ndi.binary_opening(M0 & (low | green), structure=st) | seeds
    reg = ndi.binary_propagation(seeds, mask=cand)
    lab, n = ndi.label(reg)
    if n == 0:
        return None
    idx = np.arange(1, n + 1)
    size = ndi.sum(reg, lab, idx)
    lows = ndi.sum(seeds, lab, idx)
    ok = idx[(size >= COURT_MIN_PX) & (lows >= 9)]
    if len(ok) == 0:
        return None
    keep = np.isin(lab, ok)
    from rasterio.features import shapes
    from affine import Affine
    polys = [shape(g) for g, v in shapes(keep.astype(np.uint8), mask=keep, transform=Affine.identity())
             if v == 1]
    return polys


def clean_roof(Z, M):
    """Skirt repair at the outline + isolated spike removal; returns (Z, F filled)."""
    Z = Z.copy()
    dist = ndi.distance_transform_edt(M)
    # the DSM is speckled 1-2 m deep along eaves (mixed street/roof returns): masked grey
    # closing (outside cells ignored) fills those pits but keeps straight steps (closing
    # preserves half-planes); only applied in a band along the outline and courtyard edges
    band = M & (dist <= EDGE_BAND)
    D = ndi.grey_dilation(np.where(M, Z, -1e9), size=(CLOSE_SE, CLOSE_SE))
    D[~M] = 1e9
    C = ndi.grey_erosion(D, size=(CLOSE_SE, CLOSE_SE))
    fix = band & (C > Z + SKIRT_DROP)
    nfix = int(fix.sum())
    Z[fix] = C[fix]
    # small pits anywhere (speckle, 1-2 px light wells): masked 3x3 closing
    D = ndi.grey_dilation(np.where(M, Z, -1e9), size=(3, 3))
    D[~M] = 1e9
    C = ndi.grey_erosion(D, size=(3, 3))
    pit = M & (C > Z + SKIRT_DROP)
    nfix += int(pit.sum())
    Z[pit] = C[pit]
    F = gl.fill_nearest(Z, M)
    fp = np.ones((3, 3), bool)
    fp[1, 1] = False
    mx = ndi.maximum_filter(F, footprint=fp, mode="nearest")
    mn = ndi.minimum_filter(F, footprint=fp, mode="nearest")
    sp = M & ((F > mx + SPIKE) | (F < mn - SPIKE))
    nsp = int(sp.sum())
    if nsp:
        med = ndi.median_filter(F, size=3, mode="nearest")
        Z[sp] = med[sp]
        F = gl.fill_nearest(Z, M)
    # sharpen smeared steps (LiDAR gridding ramps a 20 m wall over 2-3 px): toggle filter -
    # cells next to a strong discontinuity snap to the nearer of the local 5x5 min / max
    if TOGGLE:
        dsc = gl.discontinuity(F)
        S = M & ndi.binary_dilation(dsc > 1.5, structure=np.ones((3, 3), bool))
        if S.any():
            lo5 = ndi.minimum_filter(F, size=5, mode="nearest")
            hi5 = ndi.maximum_filter(F, size=5, mode="nearest")
            S &= (hi5 - lo5) > 2.0
            snap = np.where(F - lo5 < hi5 - F, lo5, hi5)
            Z[S] = snap[S]
            F = gl.fill_nearest(Z, M)
    # light denoise of tiles/gravel: 3x3 median away from steps (median keeps edges; steps and
    # their corners are excluded so towers stay square)
    if SMOOTH:
        smooth = M & (gl.discontinuity(F) < 0.8)
        med = ndi.median_filter(F, size=3, mode="nearest")
        Z[smooth] = med[smooth]
        F = gl.fill_nearest(Z, M)
    return Z, F, nfix, nsp


def tin_polygon(part_uv_local, F, tolg, M_part, tol_edge):
    def zfun(p):
        return gl.bilinear(F, np.ascontiguousarray(p[:, 0]), np.ascontiguousarray(p[:, 1]))
    bV, segs, holes = gl.polygon_constraints(part_uv_local, zfun, tol_edge)
    if len(bV) < 3:
        return None
    bZ = zfun(bV)
    V, Z, T = gl.adaptive_tin(bV, bZ, segs, holes, F, tolg, M_part, zfun=zfun)
    if len(T) == 0:
        return None
    return V, Z, T


def edge_frames(V, T):
    """Boundary edges with outward normals (local uv)."""
    E = gl.boundary_edges(T)
    pa, pb, pc = V[E[:, 0]], V[E[:, 1]], V[E[:, 2]]
    d = pb - pa
    L = np.hypot(d[:, 0], d[:, 1])
    ok = L > 1e-6
    E, pa, pb, pc, d, L = E[ok], pa[ok], pb[ok], pc[ok], d[ok], L[ok]
    n = np.column_stack([d[:, 1], -d[:, 0]]) / L[:, None]
    s = np.sign(((pc - pa) * n).sum(1))
    n[s > 0] *= -1.0
    return E, pa, pb, n, L


def block_task(t):
    poly = shapely.from_wkb(t["poly"])
    i0, i1, j0, j1 = window_for(poly.bounds)
    sl = (slice(i0, i1), slice(j0, j1))
    dsm = np.asarray(G["dsmc"][sl], np.float64)
    gm = np.asarray(G["gm"][sl], np.float64)
    green = np.asarray(G["green"][sl], bool)
    deck = np.asarray(G["deckf"][sl], np.float64)
    shp = dsm.shape
    hasdeck = np.isfinite(deck)
    ref = np.where(hasdeck, np.maximum(gm, np.nan_to_num(deck, nan=-1e9)), gm)
    deck_f = np.where(hasdeck, deck, gm)

    puv = gl.geom_xz_to_uv(poly, j0, i0)
    M0 = gl.rasterize_uv([puv], shp).astype(bool)
    stats = {"courtyards_dsm": 0, "skirt_px": 0, "spike_px": 0}
    final = poly
    if M0.any():
        cps = courtyards_from_dsm(M0, dsm, ref, green)
        if cps:
            cu = unary_union(cps).simplify(0.5).buffer(0)
            cu_xz = shapely.transform(cu, lambda c: np.column_stack(
                [gl.X_MIN + (c[:, 0] + j0) * gl.RES, gl.Z_MIN + (c[:, 1] + i0) * gl.RES]))
            cand = poly.difference(cu_xz)
            cand = cand.buffer(-0.1, join_style=2).buffer(0.1, join_style=2)
            parts = [clean_poly(p) for p in polys_of(cand)]
            parts = [p for p in parts if p is not None]
            if parts:
                final = shapely.MultiPolygon(parts) if len(parts) > 1 else parts[0]
                stats["courtyards_dsm"] = len([g for g in polys_of(cu_xz) if g.area >= 4])
    parts = polys_of(final)
    bl = [(b[0], shapely.from_wkb(b[1]), b[2], b[3], b[4], b[5], b[6], b[7]) for b in t["bldgs"]]
    towers = [shapely.from_wkb(w) for w in t["towers"]]
    bridge_u = shapely.from_wkb(t["bridges"]) if t["bridges"] is not None else None

    roofV, roofY, roofT = [], [], []
    quads = []
    nv = 0
    stats.update({"regions": 0, "dsm_splits": 0, "inner_edges": 0})
    canopy_uv = []
    bl_uv = [gl.geom_xz_to_uv(b[1], j0, i0) for b in bl]
    for part in parts:
        puv = gl.geom_xz_to_uv(part, j0, i0)
        M = gl.rasterize_uv([puv], shp).astype(bool)
        if M.sum() < 2:
            continue
        Z, F, nfix, nsp = clean_roof(dsm, M)
        stats["skirt_px"] += nfix
        stats["spike_px"] += nsp
        if not V2:
            r = tin_polygon(puv, F, TOL_ROOF, M, TOL_EDGE)
            if r is None:
                continue
            V, Zv, T = r
            roofV.append(V + [j0, i0])
            roofY.append(Zv)
            roofT.append(T + nv)
            nv += len(V)
            quads.append(block_walls(V, Zv, T, j0, i0, gm, deck_f, bl, towers, bridge_u))
            continue
        fps = [(k, g) for k, g in enumerate(bl_uv) if g.intersects(puv)]
        try:
            pps = [(gl.geom_xz_to_uv(shapely.from_wkb(w), j0, i0), sm) for w, sm in t.get("parts", [])]
            pps = [(g, sm) for g, sm in pps if g.is_valid and g.intersects(puv)]
            regions = rv2.make_partition(puv, fps, F, M, pps) if fps else []
        except Exception:  # noqa: BLE001
            regions = []
        if not regions:
            k = int(np.argmax([g.intersection(puv).area for g in bl_uv])) if bl_uv else 0
            regions = [(k, puv)]
        stats["regions"] += len(regions)
        stats["dsm_splits"] += max(0, len(regions) - len(set(k for k, _ in regions)))
        mesh = None
        try:
            surf = rv2.region_surfaces(regions, F, M, shp)
            mesh = rv2.mesh_block(puv, regions, F, M, surf)
        except Exception as e:  # noqa: BLE001
            stats.setdefault("v2_fail", []).append(f"{t['bi']}: {type(e).__name__} {e}"[:200])
        if mesh is None or len(mesh["T"]) == 0:
            # fallback: round-1 single-surface TIN of the part
            r = tin_polygon(puv, F, TOL_ROOF, M, TOL_EDGE)
            if r is None:
                continue
            V, Zv, T = r
            roofV.append(V + [j0, i0])
            roofY.append(Zv)
            roofT.append(T + nv)
            nv += len(V)
            quads.append(block_walls(V, Zv, T, j0, i0, gm, deck_f, bl, towers, bridge_u))
            stats["v2_fallback"] = stats.get("v2_fallback", 0) + 1
            continue
        V, T, H, reg = mesh["V"], mesh["T"], mesh["H"], mesh["reg"]
        # roof vertices: unique (vertex, height) pairs -> shared where heights agree
        key = T.reshape(-1).astype(np.int64) * 10_000_000 + np.round(H.reshape(-1) * 1000).astype(np.int64)
        uk, inv = np.unique(key, return_inverse=True)
        first = np.zeros(len(uk), np.int64)
        first[inv] = np.arange(len(key))
        rv = T.reshape(-1)[first]
        roofV.append(V[rv] + [j0, i0])
        roofY.append(H.reshape(-1)[first])
        roofT.append(inv.reshape(-1, 3) + nv)
        nv += len(uk)
        rk = np.array([k for k, _ in regions], np.int64)
        canopy_r = np.array([bl[k][7] for k in rk], bool)
        for r_, (k, g) in enumerate(regions):
            if canopy_r[r_]:
                canopy_uv.append(g)
        stats["inner_edges"] += 0
        quads.append(v2_walls(V, T, H, reg, rk, canopy_r, j0, i0, gm, deck_f, bl, towers, bridge_u, stats))
    out = {"stats": stats, "final": shapely.to_wkb(final)}
    if canopy_uv:
        cu = shapely.union_all(canopy_uv)
        out["canopy"] = shapely.to_wkb(shapely.transform(cu, lambda c: np.column_stack(
            [gl.X_MIN + (c[:, 0] + j0) * gl.RES, gl.Z_MIN + (c[:, 1] + i0) * gl.RES])))
    if roofV:
        out["V"] = np.vstack(roofV)
        out["Y"] = np.concatenate(roofY)
        out["T"] = np.vstack(roofT)
        out["Q"] = np.vstack([q for q in quads if len(q)]) if any(len(q) for q in quads) else np.empty((0, 22))
    return out


# quad record columns
QCOLS = ["xa", "za", "xb", "zb", "ta", "tb", "ba", "bb", "ga", "gb", "ua", "ub",
         "nx", "nz", "style", "seed", "h", "floors", "bid", "chain", "kind", "pad"]
QI = {k: i for i, k in enumerate(QCOLS)}


def v2_walls(V, T, H, reg, rk, canopy_r, j0, i0, gm, deck_f, bl, towers, bridge_u, stats):
    """Outer walls (roof edge -> terrain) and internal walls (high roof edge -> low roof edge)."""
    (oa, ob, ot, oka, okb), (ia, ib, t1, t2, k1a, k1b, k2a, k2b) = rv2.wall_edges({"T": T, "reg": reg})
    out = []
    # ---- outer
    keep = ~canopy_r[reg[ot]]
    oa, ob, ot, oka, okb = oa[keep], ob[keep], ot[keep], oka[keep], okb[keep]
    if len(oa):
        pc = V[T[ot, 3 - oka - okb]]
        out.append(wall_rows(V[oa], V[ob], pc, H[ot, oka], H[ot, okb], None, None,
                             rk[reg[ot]], np.column_stack([oa, ob]), j0, i0, gm, deck_f, bl, towers,
                             bridge_u, inner=False))
    # ---- inner
    if len(ia):
        h1a, h1b = H[t1, k1a], H[t1, k1b]
        h2a, h2b = H[t2, k2a], H[t2, k2b]
        da, db = h1a - h2a, h1b - h2b
        sig = np.maximum(np.abs(da), np.abs(db)) >= INNER_MIN_DZ
        segs = []   # (pa, pb, top_a, top_b, bot_a, bot_b, th, ka, kb, ida, idb)
        nid = len(V)
        for q in np.flatnonzero(sig):
            pa_, pb_ = V[ia[q]], V[ib[q]]
            A = (pa_, h1a[q], h2a[q], int(ia[q]))
            B = (pb_, h1b[q], h2b[q], int(ib[q]))
            if da[q] * db[q] < 0:
                s = da[q] / (da[q] - db[q])
                pm = pa_ + s * (pb_ - pa_)
                hm = h1a[q] + s * (h1b[q] - h1a[q])
                Mx = (pm, hm, hm, nid)
                nid += 1
                pieces = [(A, Mx, da[q] > 0), (Mx, B, db[q] > 0)]
            else:
                pieces = [(A, B, (da[q] + db[q]) > 0)]
            for P0, P1, one_high in pieces:
                if one_high:
                    th, ka, kb = t1[q], k1a[q], k1b[q]
                    ta_, tb_, ba_, bb_ = P0[1], P1[1], P0[2], P1[2]
                else:
                    th, ka, kb = t2[q], k2a[q], k2b[q]
                    ta_, tb_, ba_, bb_ = P0[2], P1[2], P0[1], P1[1]
                if max(ta_ - ba_, tb_ - bb_) < 0.05:
                    continue
                segs.append((P0[0], P1[0], ta_, tb_, ba_, bb_, th, ka, kb, P0[3], P1[3]))
        stats["inner_edges"] += len(segs)
        if segs:
            pa_ = np.array([s[0] for s in segs])
            pb_ = np.array([s[1] for s in segs])
            th = np.array([s[6] for s in segs], np.int64)
            ka = np.array([s[7] for s in segs], np.int64)
            kb = np.array([s[8] for s in segs], np.int64)
            pc = V[T[th, 3 - ka - kb]]
            hi_reg = reg[th]
            ok = ~canopy_r[hi_reg]
            if ok.any():
                arr = lambda i: np.array([s[i] for s in segs])[ok]  # noqa: E731
                out.append(wall_rows(pa_[ok], pb_[ok], pc[ok], arr(2), arr(3), arr(4), arr(5),
                                     rk[hi_reg[ok]], np.column_stack([arr(9), arr(10)]).astype(np.int64),
                                     j0, i0, gm, deck_f, bl, towers, bridge_u, inner=True))
    out = [q for q in out if len(q)]
    return np.vstack(out) if out else np.empty((0, len(QCOLS)))


def wall_rows(pa, pb, pc, ta, tb, bota, botb, owner, E, j0, i0, gm, deck_f, bl, towers, bridge_u, inner):
    """Quad records for directed edges pa->pb (local uv); pc = a point on the roof side."""
    d = pb - pa
    L = np.hypot(d[:, 0], d[:, 1])
    ok = L > 1e-6
    if not ok.all():
        pa, pb, pc, ta, tb, owner, E, d, L = pa[ok], pb[ok], pc[ok], ta[ok], tb[ok], owner[ok], E[ok], d[ok], L[ok]
        if bota is not None:
            bota, botb = bota[ok], botb[ok]
    if len(pa) == 0:
        return np.empty((0, len(QCOLS)))
    n = np.column_stack([d[:, 1], -d[:, 0]]) / L[:, None]
    s = np.sign(((pc - pa) * n).sum(1))
    n[s > 0] *= -1.0
    return _rows(E, pa, pb, n, L, ta, tb, bota, botb, owner, j0, i0, gm, deck_f, bl, towers, bridge_u, inner)


def block_walls(V, Zv, T, j0, i0, gm, deck_f, bl, towers, bridge_u):
    E, pa, pb, n, L = edge_frames(V, T)
    if len(E) == 0:
        return np.empty((0, len(QCOLS)))
    return _rows(E, pa, pb, n, L, Zv[E[:, 0]], Zv[E[:, 1]], None, None, None, j0, i0, gm, deck_f, bl,
                 towers, bridge_u, False)


def _rows(E, pa, pb, n, L, ta, tb, bota, botb, owner_in, j0, i0, gm, deck_f, bl, towers, bridge_u, inner):
    mid = 0.5 * (pa + pb)
    pin = mid - n * 0.5
    pout = mid + n * 0.6
    gxa, gza = gl.uv_to_xz(pa[:, 0] + j0, pa[:, 1] + i0)
    gxb, gzb = gl.uv_to_xz(pb[:, 0] + j0, pb[:, 1] + i0)
    xin, zin = gl.uv_to_xz(pin[:, 0] + j0, pin[:, 1] + i0)
    xout, zout = gl.uv_to_xz(pout[:, 0] + j0, pout[:, 1] + i0)
    nb = len(bl)
    owner = -np.ones(len(E), np.int64) if owner_in is None else np.asarray(owner_in, np.int64).copy()
    for k, b in enumerate(bl):
        sel = owner < 0
        if not sel.any():
            break
        inside = shapely.contains_xy(b[1], xin[sel], zin[sel])
        idx = np.flatnonzero(sel)[inside]
        owner[idx] = k
    if (owner < 0).any() and nb:
        rem = np.flatnonzero(owner < 0)
        pts = shapely.points(xin[rem], zin[rem])
        dist = np.stack([shapely.distance(b[1], pts) for b in bl])
        owner[rem] = dist.argmin(0)
    ga = gl.bilinear(gm, np.ascontiguousarray(pa[:, 0]), np.ascontiguousarray(pa[:, 1]))
    gb = gl.bilinear(gm, np.ascontiguousarray(pb[:, 0]), np.ascontiguousarray(pb[:, 1]))
    da = gl.bilinear(deck_f, np.ascontiguousarray(pa[:, 0]), np.ascontiguousarray(pa[:, 1]))
    db = gl.bilinear(deck_f, np.ascontiguousarray(pb[:, 0]), np.ascontiguousarray(pb[:, 1]))
    on_deck = np.zeros(len(E), bool)
    if bridge_u is not None:
        on_deck = shapely.contains_xy(bridge_u, xout, zout)
    tower_m = np.zeros(len(E), bool)
    for w in towers:
        tower_m |= shapely.contains_xy(w, xin, zin)

    # uv.x continuous per building along boundary chains
    chains = gl.chain_edges(E)
    ua = np.zeros(len(E))
    ub = np.zeros(len(E))
    chain_id = np.zeros(len(E))
    cur = {}
    for ci, ch in enumerate(chains):
        for k in ch:
            o = int(owner[k])
            u0 = cur.get(o, 0.0)
            ua[k] = u0
            ub[k] = u0 + L[k] * gl.RES
            cur[o] = ub[k]
            chain_id[k] = ci

    rows = []
    # per-building wall heights -> floors
    style = np.array([bl[o][2] for o in owner])
    seed = np.array([bl[o][3] for o in owner])
    lev = np.array([bl[o][4] if bl[o][4] is not None else -1 for o in owner])
    isbr = np.array([bl[o][5] for o in owner], bool)
    bid = np.array([o for o in owner])
    # facade marble
    for k in range(len(E)):
        fd = bl[owner[k]][6]
        if fd is not None:
            fx, fz = fd
            if n[k, 0] * fx + n[k, 1] * fz > 0.7:
                b = bl[owner[k]][1]
                c = shapely.get_coordinates(b)
                ext = (c[:, 0] * fx + c[:, 1] * fz).max()
                mpx = 0.5 * (gxa[k] + gxb[k])
                mpz = 0.5 * (gza[k] + gzb[k])
                if mpx * fx + mpz * fz > ext - 8.0:
                    style[k] = STYLE["marble"]
    # tower parts (building:part man_made=tower) only restyle plastered buildings: the towers of
    # stone palaces (Palazzo Vecchio) and churches share the facade material
    style = np.where(tower_m & (style == STYLE["plaster"]), STYLE["tower"], style)
    if inner:   # contract §4.2 v2: plastered high side -> blind party wall
        style = np.where(style == STYLE["plaster"], STYLE["party"], style)

    base_a = np.where(isbr, da, ga)
    base_b = np.where(isbr, db, gb)
    h_mean = 0.5 * ((ta - base_a) + (tb - base_b))
    floors = np.zeros(len(E))
    for o in np.unique(owner):
        m = owner == o
        hm = float(np.median(h_mean[m])) if m.any() else 0.0
        lv = bl[o][4]
        floors[m] = lv if lv is not None else max(1, int(round(hm / 3.6)))
    for k in range(len(E)):
        common = [gxa[k], gza[k], gxb[k], gzb[k]]
        nxz = [n[k, 0], n[k, 1]]
        if inner:
            rows.append(common + [ta[k], tb[k], bota[k], botb[k], base_a[k], base_b[k], ua[k], ub[k]] + nxz +
                        [style[k], seed[k], h_mean[k], floors[k], bid[k], chain_id[k], 3, 0])
        elif isbr[k] and not on_deck[k]:
            # upper part: building facade down to the deck
            rows.append(common + [ta[k], tb[k], da[k], db[k], da[k], db[k], ua[k], ub[k]] + nxz +
                        [style[k], seed[k], h_mean[k], floors[k], bid[k], chain_id[k], 0, 0])
            # lower part: plain bridge wall from the deck to the river
            rows.append(common + [da[k], db[k], ga[k] - WALL_SINK, gb[k] - WALL_SINK, ga[k], gb[k],
                                  ua[k], ub[k]] + nxz +
                        [STYLE["plain"], seed[k], 0.5 * (da[k] + db[k] - ga[k] - gb[k]), 0, bid[k],
                         chain_id[k], 1, 0])
        elif isbr[k]:
            rows.append(common + [ta[k], tb[k], da[k] - WALL_SINK, db[k] - WALL_SINK, da[k], db[k],
                                  ua[k], ub[k]] + nxz +
                        [style[k], seed[k], h_mean[k], floors[k], bid[k], chain_id[k], 0, 0])
        else:
            rows.append(common + [ta[k], tb[k], ga[k] - WALL_SINK, gb[k] - WALL_SINK, ga[k], gb[k],
                                  ua[k], ub[k]] + nxz +
                        [style[k], seed[k], h_mean[k], floors[k], bid[k], chain_id[k], 0, 0])
    Q = np.array(rows, np.float64)
    if len(Q):
        hgt = np.maximum(Q[:, QI["ta"]] - Q[:, QI["ga"]], Q[:, QI["tb"]] - Q[:, QI["gb"]])
        Q = Q[hgt > 0.2]
    return Q


def deck_task(t):
    poly = shapely.from_wkb(t["poly"])
    i0, i1, j0, j1 = window_for(poly.bounds)
    sl = (slice(i0, i1), slice(j0, j1))
    dk = np.asarray(G["dk"][sl], np.float64)
    gm = np.asarray(G["gm"][sl], np.float64)
    shp = dk.shape
    blocks = shapely.from_wkb(t["blocks"]) if t["blocks"] is not None else None
    roofV, roofY, roofT, quads = [], [], [], []
    nv = 0
    for part in polys_of(poly):
        puv = gl.geom_xz_to_uv(part, j0, i0)
        M = gl.rasterize_uv([puv], shp).astype(bool)
        if M.sum() < 2:
            continue
        valid = M & np.isfinite(dk)
        if not valid.any():
            continue
        F = gl.fill_nearest(np.where(np.isfinite(dk), dk, 0.0), valid)
        tolg = TOL_DECK
        r = tin_polygon(puv, F, tolg, M, TOL_DECK)
        if r is None:
            continue
        V, Zv, T = r
        roofV.append(V + [j0, i0])
        roofY.append(Zv)
        roofT.append(T + nv)
        nv += len(V)
        E, pa, pb, n, L = edge_frames(V, T)
        mid = 0.5 * (pa + pb)
        pout = mid + n * 0.6
        xout, zout = gl.uv_to_xz(pout[:, 0] + j0, pout[:, 1] + i0)
        adj = shapely.contains_xy(blocks, xout, zout) if blocks is not None else np.zeros(len(E), bool)
        gxa, gza = gl.uv_to_xz(pa[:, 0] + j0, pa[:, 1] + i0)
        gxb, gzb = gl.uv_to_xz(pb[:, 0] + j0, pb[:, 1] + i0)
        ga = gl.bilinear(gm, np.ascontiguousarray(pa[:, 0]), np.ascontiguousarray(pa[:, 1]))
        gb = gl.bilinear(gm, np.ascontiguousarray(pb[:, 0]), np.ascontiguousarray(pb[:, 1]))
        ta, tb = Zv[E[:, 0]], Zv[E[:, 1]]
        chains = gl.chain_edges(E)
        ua = np.zeros(len(E))
        ub = np.zeros(len(E))
        chain_id = np.zeros(len(E))
        u0 = t.get("u0", 0.0)
        for ci, ch in enumerate(chains):
            for k in ch:
                ua[k] = u0
                ub[k] = u0 + L[k] * gl.RES
                u0 = ub[k]
                chain_id[k] = ci
        rows = []
        for k in range(len(E)):
            if adj[k]:
                continue
            if max(ta[k] - ga[k], tb[k] - gb[k]) < 0.2:
                continue
            rows.append([gxa[k], gza[k], gxb[k], gzb[k], ta[k], tb[k], ga[k] - WALL_SINK,
                         gb[k] - WALL_SINK, ga[k], gb[k], ua[k], ub[k], n[k, 0], n[k, 1],
                         STYLE["plain"], t["seed"], 0.5 * (ta[k] + tb[k] - ga[k] - gb[k]), 0, -1,
                         chain_id[k], 2, 0])
        if rows:
            quads.append(np.array(rows))
    out = {"stats": {}}
    if roofV:
        out["V"] = np.vstack(roofV)
        out["Y"] = np.concatenate(roofY)
        out["T"] = np.vstack(roofT)
        out["Q"] = np.vstack(quads) if quads else np.empty((0, len(QCOLS)))
    return out


def ground_task(t):
    ix, iz = t["ix"], t["iz"]
    i0, j0 = 500 * iz, 500 * ix
    gm = np.asarray(G["gm"][i0:i0 + 500, j0:j0 + 500], np.float64)
    bV = t["bV"] - [j0, i0]
    bZ = t["bZ"]
    n = len(bV)
    segs = np.column_stack([np.arange(n), (np.arange(n) + 1) % n]).astype(np.int32)
    tolg = TOL_GROUND
    mask = np.ones(gm.shape, bool)
    V, Z, T = gl.adaptive_tin(bV, bZ, segs, [], gm, tolg, mask)
    return {"ix": ix, "iz": iz, "V": V + [j0, i0], "Y": Z, "T": T}


# ----------------------------------------------------------------- main side
def ground_borders(gm):
    """Shared, deterministic chunk-border vertex lists in global pixel units."""
    def prof(p0, p1):
        p0 = np.asarray(p0, float)
        p1 = np.asarray(p1, float)
        n = int(round(np.hypot(*(p1 - p0))))
        t = np.linspace(0, 1, n + 1)
        pts = np.round(p0[None] * (1 - t[:, None]) + p1[None] * t[:, None], 6)
        z = gl.bilinear(gm, np.ascontiguousarray(pts[:, 0]), np.ascontiguousarray(pts[:, 1]))
        keep = np.zeros(n + 1, np.bool_)
        keep[0] = keep[-1] = True
        gl._dp_keep(z, TOL_GROUND, keep)
        return pts[keep], z[keep]
    edges = {}
    for ix in range(gl.NCX + 1):
        for iz in range(gl.NCZ):
            edges[("v", ix, iz)] = prof((500 * ix, 500 * iz), (500 * ix, 500 * (iz + 1)))
    for iz in range(gl.NCZ + 1):
        for ix in range(gl.NCX):
            edges[("h", ix, iz)] = prof((500 * ix, 500 * iz), (500 * (ix + 1), 500 * iz))
    return edges


def chunk_ring(edges, ix, iz):
    """Ring of border vertices around chunk (ix, iz), counter-clockwise in (u, v):
    north edge west->east, east edge north->south, south edge east->west, west edge south->north."""
    P, Z = [], []
    for key, rev in ((("h", ix, iz), False), (("v", ix + 1, iz), False),
                     (("h", ix, iz + 1), True), (("v", ix, iz), True)):
        p, z = edges[key]
        if rev:
            p, z = p[::-1], z[::-1]
        P.append(p[:-1])
        Z.append(z[:-1])
    return np.vstack(P), np.concatenate(Z)


def deck_profile(bpoly, bmask, dsm, buf=20.0):
    """Smooth deck height along the bridge axis, evaluated on a buffer around the polygon."""
    rect = bpoly.minimum_rotated_rectangle
    c = np.asarray(rect.exterior.coords)[:4]
    e1, e2 = c[1] - c[0], c[2] - c[1]
    d = e1 if np.hypot(*e1) >= np.hypot(*e2) else e2
    d = d / np.hypot(*d)
    o = np.array([bpoly.centroid.x, bpoly.centroid.y])
    region = bpoly.buffer(buf)
    i0, i1, j0, j1 = window_for(region.bounds, 2)
    shp = (i1 - i0, j1 - j0)
    Min = gl.rasterize_uv([gl.geom_xz_to_uv(bpoly, j0, i0)], shp).astype(bool)
    Mreg = gl.rasterize_uv([gl.geom_xz_to_uv(region, j0, i0)], shp).astype(bool)
    jj, ii = np.meshgrid(np.arange(j0, j1) + 0.5, np.arange(i0, i1) + 0.5)
    x, z = gl.uv_to_xz(jj, ii)
    s = (x - o[0]) * d[0] + (z - o[1]) * d[1]
    sel = Min & ~bmask[i0:i1, j0:j1]
    sv, hv = s[sel], dsm[i0:i1, j0:j1][sel]
    s_in = s[Min]
    lo, hi = math.floor(s_in.min()), math.ceil(s_in.max())
    bins = np.arange(lo, hi + 1)
    prof = np.full(len(bins), np.nan)
    b = np.floor(sv).astype(int) - lo
    for k in range(len(bins)):
        v = hv[b == k]
        if len(v) >= 4:
            prof[k] = np.percentile(v, 25)
    good = np.isfinite(prof)
    prof = np.interp(bins, bins[good], prof[good])
    ker = np.ones(7) / 7
    sm = np.convolve(np.pad(prof, 3, mode="edge"), ker, mode="valid")
    field = np.full(shp, np.nan, np.float32)
    field[Mreg] = np.interp(s[Mreg], bins + 0.5, sm).astype(np.float32)
    return (i0, i1, j0, j1), field, Mreg, Min, (bins + 0.5, sm)


# ----------------------------------------------------------------- bridge arches (v2)
# spans per bridge (known; pier positions checked against cutwater peaks of the DSM just outside
# the decks, see the stage-B report): equal spans between the water edges
ARCH_SPANS = {"Ponte Vecchio": 3, "Ponte Santa Trinita": 3, "Ponte alla Carraia": 5,
              "Ponte alle Grazie": 5, "Ponte Amerigo Vespucci": 3}
PIER_W = {"Ponte Vecchio": 6.0, "Ponte Santa Trinita": 6.5, "Ponte alla Carraia": 5.0,
          "Ponte alle Grazie": 5.0, "Ponte Amerigo Vespucci": 4.0}
BEAM = {"Ponte Amerigo Vespucci"}
DECK_T = 1.2        # m, deck thickness at the crown of an arch
ARCHES = True
PIER_USE_DSM = False


def bridge_frame(bpoly):
    rect = bpoly.minimum_rotated_rectangle
    c = np.asarray(rect.exterior.coords)[:4]
    e1, e2 = c[1] - c[0], c[2] - c[1]
    d = e1 if np.hypot(*e1) >= np.hypot(*e2) else e2
    d = d / np.hypot(*d)
    return np.array([bpoly.centroid.x, bpoly.centroid.y]), d, np.array([-d[1], d[0]])


def build_arches(bridges, profiles, gm, river_m, dsm_c):
    """Arch parameters per bridge: axis frame, spans, springing and crown heights (absolute m)."""
    out = []
    for name, oid, bp in bridges:
        if name not in ARCH_SPANS or name not in profiles:
            continue
        o, d, n = bridge_frame(bp)
        ps, ph = np.array(profiles[name]["s"]), np.array(profiles[name]["h"])
        # water along the axis (0.5 m samples), inside the polygon
        coords = shapely.get_coordinates(bp)
        sp = (coords - o) @ d
        s = np.arange(sp.min(), sp.max(), 0.5)
        x, z = o[0] + s * d[0], o[1] + s * d[1]
        u, v = gl.xz_to_uv(x, z)
        ii = np.clip(v.astype(int), 0, gm.shape[0] - 1)
        jj = np.clip(u.astype(int), 0, gm.shape[1] - 1)
        wet = river_m[ii, jj]
        if wet.sum() < 20:
            continue
        # lowest water level under the deck (Vespucci stands on the Santa Rosa weir: two levels)
        lvl = float(np.percentile(gm[ii, jj][wet], 5))
        # longest wet run, small gaps closed
        wet = ndi.binary_closing(wet, structure=np.ones(7, bool))
        lab, nl = ndi.label(wet)
        if nl == 0:
            continue
        big = np.argmax(ndi.sum(wet, lab, np.arange(1, nl + 1))) + 1
        sw = s[lab == big]
        s0, s1 = float(sw.min()), float(sw.max())
        N = ARCH_SPANS[name]
        wp = PIER_W[name]
        Ls = (s1 - s0 - (N - 1) * wp) / N
        # pier centres from the cutwaters: DSM above water just outside both long sides of the deck
        sg = np.arange(s0 + 4, s1 - 4, 0.5)
        prof = np.zeros(len(sg))
        for k, sv in enumerate(sg):
            p0 = o + sv * d
            g = shapely.LineString([p0 - n * 40, p0 + n * 40]).intersection(bp)
            if g.is_empty:
                continue
            tt = (shapely.get_coordinates(g) - o) @ n
            best = 0.0
            for side in (tt.max() + np.arange(1.5, 5.01, 0.5), tt.min() - np.arange(1.5, 5.01, 0.5)):
                px = p0[None] + side[:, None] * n[None]
                uu, vv = gl.xz_to_uv(px[:, 0], px[:, 1])
                hh = gl.bilinear(dsm_c, np.ascontiguousarray(uu), np.ascontiguousarray(vv)) - \
                    gl.bilinear(gm, np.ascontiguousarray(uu), np.ascontiguousarray(vv))
                best = max(best, float(np.median(hh)))   # a cutwater fills the strip, a lamp post does not
            prof[k] = best
        sep = 0.6 * (s1 - s0) / N
        peaks = []
        for k in np.argsort(-prof):
            if prof[k] < 0.8:
                break
            if all(abs(sg[k] - sg[j]) > sep for j in peaks):
                peaks.append(k)
        pc = sorted(float(sg[k]) for k in peaks)
        detected = len(pc)
        # the cutwater signal is weak and mixed with parapets, lamps and the shops of Ponte Vecchio:
        # logged as a diagnostic only, the spans are equal (PIER_USE_DSM = False)
        if PIER_USE_DSM and len(pc) == N - 1 and np.median(prof) < 0.5:
            edges = [s0] + [x for c_ in pc for x in (c_ - wp / 2, c_ + wp / 2)] + [s1]
            spans = [(edges[2 * k], edges[2 * k + 1]) for k in range(N)]
            src = "cutwaters"
        else:
            spans = [(s0 + k * (Ls + wp), s0 + k * (Ls + wp) + Ls) for k in range(N)]
            src = "equal"
        log(f"  {name}: {detected} cutwater peaks at s = {[round(x, 1) for x in pc]} "
            f"(heights {[round(float(prof[k]), 1) for k in sorted(peaks, key=lambda q: sg[q])]}); spans from {src}")
        deck_at = lambda q, ps=ps, ph=ph: np.interp(q, ps, ph)  # noqa: E731
        dmin = float(deck_at(np.array([a for a, _ in spans] + [b for _, b in spans])).min())
        if name in BEAM:
            ys = dmin - 1.8
            crown = None
        else:
            ys = lvl + float(np.clip(0.2 * (dmin - lvl), 1.0, 2.5))
            crown = DECK_T
        out.append({"name": name, "o": o, "d": d, "n": n, "poly": bp, "level": lvl, "s0": s0, "s1": s1,
                    "spans": spans, "ys": ys, "crown_t": crown, "deck": (ps, ph), "beam": name in BEAM,
                    "seed": seed_of(oid)})
        log(f"arches {name} at ({o[0]:.0f}, {o[1]:.0f}) axis ({d[0]:.2f}, {d[1]:.2f}): water {lvl:.2f} m, s {s0:.1f}..{s1:.1f}, {N} spans of {Ls:.1f} m, "
            f"springing {ys - lvl:.1f} m above water")
    return out


def intrados(A, s):
    """Soffit height at axis coordinates s: arch curve inside spans, NaN over piers / outside."""
    s = np.asarray(s, float)
    y = np.full(s.shape, np.nan)
    ps, ph = A["deck"]
    for a, b in A["spans"]:
        m = (a + b) / 2
        h = (b - a) / 2
        sel = (s >= a - 1e-6) & (s <= b + 1e-6)
        if not sel.any():
            continue
        if A["beam"]:
            y[sel] = A["ys"]
        else:
            top = np.interp(m, ps, ph) - A["crown_t"]
            rise = max(0.5, top - A["ys"])
            # segmental (circular) arch: the Florentine bridges are flat segments, not semicircles
            R = (h * h + rise * rise) / (2 * rise)
            dx = np.clip(np.abs(s[sel] - m), 0, h)
            y[sel] = A["ys"] + rise - R + np.sqrt(np.maximum(R * R - dx * dx, 0))
    return y


def apply_arches(Q, arches):
    """Bridge side walls (kinds 1, 2) over the water: bottoms follow the arches / go down at piers."""
    if not len(Q) or not arches:
        return Q
    c = QI
    kind = Q[:, c["kind"]]
    sel = np.flatnonzero((kind == 1) | (kind == 2))
    if not len(sel):
        return Q
    keep = np.ones(len(Q), bool)
    new = []
    for A in arches:
        o, d = A["o"], A["d"]
        zone = A["poly"].buffer(3.0)
        mx = 0.5 * (Q[sel, c["xa"]] + Q[sel, c["xb"]])
        mz = 0.5 * (Q[sel, c["za"]] + Q[sel, c["zb"]])
        inz = shapely.contains_xy(zone, mx, mz)
        for q in sel[inz]:
            if not keep[q]:
                continue
            r = Q[q]
            pa = np.array([r[c["xa"]], r[c["za"]]])
            pb = np.array([r[c["xb"]], r[c["zb"]]])
            e = pb - pa
            L = np.hypot(*e)
            if L < 1e-6:
                continue
            sa, sb = (pa - o) @ d, (pb - o) @ d
            if abs(e @ d) / L < 0.6:
                # short cross edge (setback of a shop front): over a span it stops at the soffit
                yi = intrados(A, np.array([0.5 * (sa + sb)]))[0]
                if np.isfinite(yi):
                    Q[q, c["ba"]] = min(yi, Q[q, c["ta"]] - 0.3)
                    Q[q, c["bb"]] = min(yi, Q[q, c["tb"]] - 0.3)
                    Q[q, c["kind"]] = 4
                continue
            lo_, hi_ = min(sa, sb), max(sa, sb)
            if hi_ < A["s0"] or lo_ > A["s1"]:
                continue
            cuts = [A["s0"], A["s1"]] + [x for ab in A["spans"] for x in ab]
            cuts = sorted(set([sa, sb] + [x for x in cuts if lo_ < x < hi_] +
                              list(np.arange(np.ceil(lo_), hi_, 1.0))))
            if sb < sa:
                cuts = cuts[::-1]
            ts = np.array([(x - sa) / (sb - sa) for x in cuts])
            keep[q] = False
            for t0, t1, s_0, s_1 in zip(ts[:-1], ts[1:], cuts[:-1], cuts[1:]):
                if abs(t1 - t0) < 1e-6:
                    continue
                rr = r.copy()
                for k0, k1, val in (("xa", "xb", "x"), ("za", "zb", "z"), ("ta", "tb", "t"), ("ga", "gb", "g"),
                                    ("ua", "ub", "u"), ("ba", "bb", "b")):
                    va, vb = r[c[k0]], r[c[k1]]
                    rr[c[k0]] = va + (vb - va) * t0
                    rr[c[k1]] = va + (vb - va) * t1
                smid = 0.5 * (s_0 + s_1)
                if A["s0"] - 1e-6 <= smid <= A["s1"] + 1e-6:
                    yi = intrados(A, np.array([s_0, s_1, smid]))
                    if np.isfinite(yi[2]):      # over a span: down to the arch
                        rr[c["ba"]] = min(yi[0], rr[c["ta"]] - 0.3)
                        rr[c["bb"]] = min(yi[1], rr[c["tb"]] - 0.3)
                    else:                       # over a pier: down into the water
                        rr[c["ba"]] = A["level"] - WALL_SINK
                        rr[c["bb"]] = A["level"] - WALL_SINK
                rr[c["kind"]] = 4
                new.append(rr)
    out = Q[keep]
    if new:
        out = np.vstack([out, np.array(new)])
    return out


def arch_faces(arches):
    """Soffits (arch undersides) and pier faces: free quads (P (4,3) absolute y, normal, uv.y base)."""
    faces = []
    for A in arches:
        o, d, n = A["o"], A["d"], A["n"]
        poly = A["poly"]
        seed = A["seed"]

        def width_at(sv):
            p0 = o + sv * d
            ln = shapely.LineString([p0 - n * 40, p0 + n * 40])
            g = ln.intersection(poly)
            if g.is_empty:
                return None
            cc = shapely.get_coordinates(g)
            t = (cc - o) @ n
            return float(t.min()) - 0.3, float(t.max()) + 0.3

        for a, b in A["spans"]:
            ss = np.linspace(a, b, max(4, int(np.ceil((b - a) / 1.0)) + 1))
            yy = intrados(A, ss)
            dy = np.gradient(yy, ss)
            W = [width_at(x) for x in ss]
            for k in range(len(ss) - 1):
                if W[k] is None or W[k + 1] is None:
                    continue
                (t0a, t1a), (t0b, t1b) = W[k], W[k + 1]
                P = np.array([
                    [*(o + ss[k] * d + t0a * n), yy[k]], [*(o + ss[k] * d + t1a * n), yy[k]],
                    [*(o + ss[k + 1] * d + t1b * n), yy[k + 1]], [*(o + ss[k + 1] * d + t0b * n), yy[k + 1]]])
                sl = 0.5 * (dy[k] + dy[k + 1])
                nv = np.array([sl * d[0], -1.0, sl * d[1]])
                nv /= np.linalg.norm(nv)
                faces.append((P, nv, ss[k], ss[k + 1], A["level"], seed))
            # pier / abutment faces at both ends of the span, from the water to the springing
            for sv, sign in ((a, 1.0), (b, -1.0)):
                Wd = width_at(sv)
                if Wd is None:
                    continue
                y0, y1 = A["level"] - WALL_SINK, float(intrados(A, np.array([sv]))[0])
                if not np.isfinite(y1) or y1 - y0 < 0.2:
                    continue
                t0, t1 = Wd
                P = np.array([[*(o + sv * d + t0 * n), y1], [*(o + sv * d + t1 * n), y1],
                              [*(o + sv * d + t1 * n), y0], [*(o + sv * d + t0 * n), y0]])
                faces.append((P, np.array([sign * d[0], 0.0, sign * d[1]]), t0, t1, A["level"], seed))
    # corners were assembled as (x, z, y): reorder to scene (x, y, z)
    return [(f[0][:, [0, 2, 1]],) + tuple(f[1:]) for f in faces]


def free_mesh(faces):
    """Free quads -> walls-mesh arrays (style plain); winding CCW seen from the normal side."""
    n = len(faces)
    P = np.zeros((n, 4, 3))
    N = np.zeros((n, 4, 3))
    UV = np.zeros((n, 4, 2))
    A = np.zeros((n, 4, 4), np.uint8)
    for k, (Pk, nv, u0, u1, base, seed) in enumerate(faces):
        P[k] = Pk
        P[k, :, 1] -= H0
        N[k] = nv
        UV[k, :, 0] = [u0, u1, u1, u0] if abs(nv[1]) < 0.5 else [0, 0, 0, 0]
        UV[k, :, 0] = np.where(np.arange(4) < 2, u0, u1) if abs(nv[1]) >= 0.5 else UV[k, :, 0]
        UV[k, :, 1] = Pk[:, 1] - base
        A[k, :, 0] = STYLE["plain"]
        A[k, :, 1] = seed
        A[k, :, 2] = np.clip(round(float(Pk[:, 1].max() - base)), 0, 255)
    tri = np.array([[0, 1, 2], [0, 2, 3]])
    I = []
    for k in range(n):
        for t in tri:
            a, b, c_ = P[k, t[0]], P[k, t[1]], P[k, t[2]]
            fn = np.cross(b - a, c_ - a)
            if np.linalg.norm(fn) < 1e-9:
                continue
            tt = t if fn @ N[k, 0] > 0 else t[[0, 2, 1]]
            I.append(tt + 4 * k)
    I = np.array(I, np.int64).reshape(-1)
    return {"position": P.reshape(-1, 3).astype(np.float32), "index": I.astype(np.uint32),
            "normal": N.reshape(-1, 3).astype(np.float32), "uv": UV.reshape(-1, 2).astype(np.float32),
            "attr": A.reshape(-1, 4)}


def merge_wall_meshes(a, b):
    if len(b["position"]) == 0:
        return a
    off = len(a["position"])
    return {"position": np.vstack([a["position"], b["position"]]),
            "index": np.concatenate([a["index"], b["index"] + off]).astype(np.uint32),
            "normal": np.vstack([a["normal"], b["normal"]]),
            "uv": np.vstack([a["uv"], b["uv"]]),
            "attr": np.vstack([a["attr"], b["attr"]])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", nargs=4, type=float, default=None, help="x0 z0 x1 z1 (scene m)")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 4) - 2))
    args = ap.parse_args()
    t0 = time.time()
    STAGE.mkdir(parents=True, exist_ok=True)
    (OUT / "chunks").mkdir(parents=True, exist_ok=True)
    region = box(*args.region) if args.region else None

    log("load rasters")
    with rasterio.open(WORK / "dsm.tif") as r:
        dsm = r.read(1).astype(np.float32)
    with rasterio.open(WORK / "dtm.tif") as r:
        dtm = r.read(1).astype(np.float32)
    with rasterio.open(WORK / "ortho.tif") as r:
        rgb = r.read(out_shape=(3, DEM_H, DEM_W), resampling=Resampling.average).astype(np.float32)
    R, Gc, B = rgb
    exg = 2 * Gc - R - B
    green = (exg > 18) & (Gc > R) & (Gc > B * 0.95)
    del rgb, R, Gc, B, exg

    aoi = box(gl.X_MIN, gl.Z_MIN, -gl.X_MIN, -gl.Z_MIN)
    log("load vectors")
    bfeat = load_geojson(WORK / "osm" / "buildings.geojson")
    buildings = []
    for f in bfeat:
        g = to_xz(f["geometry"])
        if g.is_empty or not g.intersects(aoi):
            continue
        p = f["properties"]
        p["_area"] = g.area
        buildings.append((int(p["osm_id"]), g, p))
    parts = [(int(f["properties"]["osm_id"]), to_xz(f["geometry"]), f["properties"])
             for f in load_geojson(WORK / "osm" / "building_parts.geojson")]
    tower_parts = [g for _, g, p in parts if p.get("man_made") == "tower" or p.get("building:part") == "tower"]
    water = load_geojson(WORK / "osm" / "water.geojson")
    river = unary_union([to_xz(f["geometry"]) for f in water if f["properties"].get("water") == "river"])
    river = river.intersection(aoi)
    bfe = load_geojson(WORK / "osm" / "bridges.geojson")
    bridges = [(f["properties"].get("name", "bridge"), int(f["properties"]["osm_id"]), to_xz(f["geometry"]))
               for f in bfe if f["geometry"]["type"] in ("Polygon", "MultiPolygon")
               and f["properties"].get("man_made") == "bridge"]
    bridge_u = unary_union([g for _, _, g in bridges])
    log(f"{len(buildings)} buildings, {len(parts)} parts, {len(bridges)} bridge polygons")

    # building attributes
    battr = {}
    for oid, g, p in buildings:
        isbr = bool(g.intersection(bridge_u).area > 0.3 * g.area) if g.intersects(bridge_u) else False
        battr[oid] = dict(style=style_of(p), seed=seed_of(oid), levels=parse_levels(p.get("building:levels")),
                          isbr=isbr, facade=FACADE_MARBLE.get(oid), canopy=p.get("building") == "roof")

    # ---------------- global fields
    log("global fields")
    shp = (DEM_H, DEM_W)
    all_b_uv = [gl.geom_xz_to_uv(g) for _, g, _ in buildings]
    bmask = gl.rasterize_uv(all_b_uv, shp).astype(bool)
    river_m = gl.rasterize_uv([gl.geom_xz_to_uv(river)], shp).astype(bool)
    bridge_m = gl.rasterize_uv([gl.geom_xz_to_uv(bridge_u)], shp).astype(bool)
    bridge_m1 = gl.rasterize_uv([gl.geom_xz_to_uv(bridge_u.buffer(1.0))], shp).astype(bool)

    dsmc = np.maximum(dsm, dtm)
    clamp = river_m & ~bridge_m1 & ~bmask
    dsmc[clamp] = dtm[clamp]

    # river levels: histogram modes of the DTM inside the river
    rv = dtm[river_m]
    hist, edges_ = np.histogram(rv, bins=np.arange(30, 60, 0.05))
    order = np.argsort(-hist)
    modes = []
    for k in order:
        if hist[k] < 0.03 * len(rv):
            break
        c = edges_[k] + 0.025
        if all(abs(c - m) > 0.4 for m in modes):
            modes.append(c)
    # refine each mode as the median of nearby values
    modes = sorted(float(np.median(rv[np.abs(rv - m) < 0.15])) for m in modes)
    log("river levels", [round(m, 2) for m in modes])
    gm = dtm.astype(np.float32).copy()
    mv = np.array(modes)
    near = np.abs(dtm[..., None] - mv[None, None, :])
    k = near.argmin(-1)
    snap = river_m & (near.min(-1) < 0.30)
    gm[snap] = mv[k[snap]]
    del near

    # decks
    deckf = np.full(shp, np.nan, np.float32)
    dk = np.full(shp, np.nan, np.float32)
    profiles = {}
    for name, oid, bp in bridges:
        (i0, i1, j0, j1), field, Mreg, Min, prof = deck_profile(bp, bmask, dsmc)
        sub = deckf[i0:i1, j0:j1]
        sub[Mreg] = field[Mreg]
        profiles[name] = {"s": prof[0].round(2).tolist(), "h": np.round(prof[1], 2).tolist()}
        log(f"deck {name}: {prof[1].min():.2f}..{prof[1].max():.2f} m")
    inb = bridge_m & np.isfinite(deckf)
    dk[inb] = np.clip(dsmc[inb], deckf[inb] - 0.3, deckf[inb] + 1.2)
    # isolated spikes on the deck
    dkf = np.where(np.isfinite(dk), dk, deckf)
    dkf = np.where(np.isfinite(dkf), dkf, gm)
    fp = np.ones((3, 3), bool)
    fp[1, 1] = False
    mx = ndi.maximum_filter(dkf, footprint=fp)
    mn = ndi.minimum_filter(dkf, footprint=fp)
    sp = inb & ((dkf > mx + 0.5) | (dkf < mn - 0.5))
    med = ndi.median_filter(dkf, size=3)
    dk[sp] = med[sp]
    # v2: lamp posts and parapet clutter made a sawtooth along the deck edges (visible from the
    # river now that the bridges have arches): 5x5 median over the deck, capped 0.8 m above the profile
    dkf = np.where(np.isfinite(dk), dk, np.where(np.isfinite(deckf), deckf, gm))
    med5 = ndi.median_filter(dkf, size=5)
    dk[inb] = np.minimum(med5[inb], deckf[inb] + 0.8)

    for name, arr in (("dsmc", dsmc), ("dtm", dtm), ("gm", gm), ("green", green), ("deckf", deckf), ("dk", dk)):
        np.save(STAGE / f"{name}.npy", arr)
    del dsm

    # ---------------- blocks
    log("merge footprints into blocks")
    geoms = [g.buffer(0.1, join_style=2) for _, g, _ in buildings]
    U = unary_union(geoms).buffer(-0.1, join_style=2).intersection(aoi)
    blocks = [clean_poly(p.simplify(0.05)) for p in polys_of(U)]
    blocks = [b for b in blocks if b is not None and b.area >= 3.0]
    n_osm_holes = sum(len(b.interiors) for b in blocks)
    log(f"{len(blocks)} blocks, {n_osm_holes} OSM courtyard holes")
    if region is not None:
        blocks = [b for b in blocks if b.intersects(region)]
        log(f"region: {len(blocks)} blocks")
    btree = shapely.STRtree([g for _, g, _ in buildings])
    ptree = shapely.STRtree(tower_parts) if tower_parts else None
    all_parts = [(g if g.is_valid else g.buffer(0), p.get("roof:shape") in ("dome", "onion"))
                 for _, g, p in parts if p.get("building:part") != "column" and g.area >= 4.0]
    aptree = shapely.STRtree([g for g, _ in all_parts]) if all_parts else None
    tasks = []
    for bi, b in enumerate(blocks):
        cand = btree.query(b, predicate="intersects")
        bl = []
        for c in cand:
            oid, g, p = buildings[c]
            gi = g.intersection(b)
            if gi.area < 0.05 * g.area and gi.area < 1.0:
                continue
            a = battr[oid]
            bl.append((oid, shapely.to_wkb(g), a["style"], a["seed"], a["levels"], a["isbr"], a["facade"],
                       a["canopy"]))
        if not bl:
            continue
        tw = []
        if ptree is not None:
            tw = [shapely.to_wkb(tower_parts[c]) for c in ptree.query(b, predicate="intersects")]
        brg = shapely.to_wkb(bridge_u) if b.intersects(bridge_u.buffer(25)) else None
        pp = [(shapely.to_wkb(all_parts[c][0]), all_parts[c][1])
              for c in aptree.query(b, predicate="intersects")] if aptree is not None else []
        tasks.append({"poly": shapely.to_wkb(b), "bldgs": bl, "towers": tw, "bridges": brg, "bi": bi,
                      "parts": pp})
    # big blocks first for load balance
    tasks.sort(key=lambda t: -shapely.from_wkb(t["poly"]).area)

    log(f"TIN {len(tasks)} blocks + 56 ground chunks with {args.workers} workers")
    gedges = ground_borders(gm)
    gtasks = []
    for ix in range(gl.NCX):
        for iz in range(gl.NCZ):
            cb = box(gl.X_MIN + 250 * ix, gl.Z_MIN + 250 * iz, gl.X_MIN + 250 * (ix + 1), gl.Z_MIN + 250 * (iz + 1))
            if region is not None and not cb.intersects(region):
                continue
            bV, bZ = chunk_ring(gedges, ix, iz)
            gtasks.append({"ix": ix, "iz": iz, "bV": bV, "bZ": bZ})

    class Serial:   # --workers 0: run in-process (debugging)
        def __enter__(self):
            init_worker(str(STAGE))
            return self

        def __exit__(self, *a):
            return False

        def map(self, f, it, chunksize=1):
            return [f(x) for x in it]

        def map_async(self, f, it, chunksize=1):
            r = self.map(f, it)

            class R:
                def get(self):
                    return r
            return R()

    class Executor:   # concurrent.futures: a crashed worker raises BrokenProcessPool instead of hanging
        def __init__(self, n):
            from concurrent.futures import ProcessPoolExecutor
            self.ex = ProcessPoolExecutor(n, initializer=init_worker, initargs=(str(STAGE),))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.ex.shutdown(wait=True, cancel_futures=True)
            return False

        def map(self, f, it, chunksize=1):
            return list(self.ex.map(f, it, chunksize=chunksize))

        def map_async(self, f, it, chunksize=1):
            futs = [self.ex.submit(f, x) for x in it]

            class R:
                def get(self):
                    return [q.result() for q in futs]
            return R()

    with (Executor(args.workers) if args.workers > 0 else Serial()) as pool:
        gres_async = pool.map_async(ground_task, gtasks, chunksize=1)
        bres = pool.map(block_task, tasks, chunksize=4)
        gres = gres_async.get()
        log("blocks and ground done")
        final_blocks = [shapely.from_wkb(r["final"]) for r in bres]
        blocks_u = unary_union(final_blocks)
        dtasks = []
        for name, oid, bp in bridges:
            pd = bp.intersection(aoi).difference(blocks_u)
            pd = pd.buffer(-0.05, join_style=2).buffer(0.05, join_style=2)
            pd = unary_union([q for q in (clean_poly(p) for p in polys_of(pd)) if q is not None])
            if region is not None and not pd.intersects(region):
                continue
            if pd.is_empty:
                continue
            near = blocks_u.intersection(bp.buffer(5))
            dtasks.append({"poly": shapely.to_wkb(pd), "blocks": shapely.to_wkb(near) if not near.is_empty else None,
                           "seed": seed_of(oid), "name": name})
        dres = pool.map(deck_task, dtasks, chunksize=1)
    log("decks done")

    # ---------------- assemble chunks
    roofs = {}   # (ix,iz) -> list of (P (n,3), T)
    walls = {}
    stats = {"blocks": len(tasks), "osm_courtyards": n_osm_holes, "dsm_courtyards": 0,
             "skirt_px": 0, "spike_px": 0, "wall_quads_by_style": {}, "levels": modes,
             "decks": profiles}

    arches = build_arches(bridges, profiles, gm.astype(np.float64), river_m, dsmc.astype(np.float64)) if ARCHES else []
    stats["arches"] = {A["name"]: {"spans": [[round(a, 1), round(b, 1)] for a, b in A["spans"]],
                                   "level": round(A["level"], 2), "springing": round(A["ys"], 2)}
                       for A in arches}
    free = {}
    for f in arch_faces(arches):
        cx, cz = f[0][:, 0].mean(), f[0][:, 2].mean()
        ix, iz = gl.chunk_of_xz(np.array([cx]), np.array([cz]))
        free.setdefault((int(ix[0]), int(iz[0])), []).append(f)

    def add_roof(r):
        if "V" not in r:
            return
        if len(r["Q"]) and arches:
            r["Q"] = apply_arches(r["Q"], arches)
        x, z = gl.uv_to_xz(r["V"][:, 0], r["V"][:, 1])
        P = np.column_stack([x, r["Y"] - H0, z])
        T = r["T"][:, [0, 2, 1]]   # CCW in (x, z) has a downward normal in three.js axes
        # near-vertical slivers can come out facing down after float32 rounding: drop them
        Pf = P.astype(np.float32).astype(np.float64)
        ny = ((Pf[T[:, 1], 2] - Pf[T[:, 0], 2]) * (Pf[T[:, 2], 0] - Pf[T[:, 0], 0]) -
              (Pf[T[:, 1], 0] - Pf[T[:, 0], 0]) * (Pf[T[:, 2], 2] - Pf[T[:, 0], 2]))
        T = T[ny > 1e-9]
        cx = P[T, 0].mean(1)
        cz = P[T, 2].mean(1)
        ix, iz = gl.chunk_of_xz(cx, cz)
        key = ix * 100 + iz
        for k in np.unique(key):
            sel = T[key == k]
            roofs.setdefault((int(k // 100), int(k % 100)), []).append((P, sel))
        if len(r["Q"]):
            Q = r["Q"]
            mx = 0.5 * (Q[:, QI["xa"]] + Q[:, QI["xb"]])
            mz = 0.5 * (Q[:, QI["za"]] + Q[:, QI["zb"]])
            ix, iz = gl.chunk_of_xz(mx, mz)
            key = ix * 100 + iz
            for k in np.unique(key):
                walls.setdefault((int(k // 100), int(k % 100)), []).append(Q[key == k])

    for r in bres:
        add_roof(r)
        for kk in ("courtyards_dsm", "skirt_px", "spike_px", "regions", "dsm_splits", "inner_edges"):
            k2 = {"courtyards_dsm": "dsm_courtyards"}.get(kk, kk)
            stats[k2] = stats.get(k2, 0) + r["stats"].get(kk, 0)
        stats["v2_fallback"] = stats.get("v2_fallback", 0) + r["stats"].get("v2_fallback", 0)
        stats.setdefault("v2_fail", []).extend(r["stats"].get("v2_fail", []))
    for r in dres:
        add_roof(r)

    grounds = {}
    for r in gres:
        x, z = gl.uv_to_xz(r["V"][:, 0], r["V"][:, 1])
        grounds[(r["ix"], r["iz"])] = (np.column_stack([x, r["Y"] - H0, z]), r["T"][:, [0, 2, 1]])

    log("write chunks")
    chunk_meta = []
    tot = {"ground": 0, "roofs": 0, "walls": 0, "vertices": 0, "bytes": 0}
    style_count = {}
    for ix in range(gl.NCX):
        for iz in range(gl.NCZ):
            if (ix, iz) not in grounds:
                continue
            meshes = {}
            P, T = grounds[(ix, iz)]
            meshes["ground"] = {"position": P.astype(np.float32), "index": T.reshape(-1).astype(np.uint32)}
            # roofs
            Ps, Ts, off = [], [], 0
            for P0, T0 in roofs.get((ix, iz), []):
                used = np.unique(T0)
                remap = np.zeros(len(P0), np.int64)
                remap[used] = np.arange(len(used))
                Ps.append(P0[used])
                Ts.append(remap[T0] + off)
                off += len(used)
            if Ps:
                meshes["roofs"] = {"position": np.vstack(Ps).astype(np.float32),
                                   "index": np.vstack(Ts).reshape(-1).astype(np.uint32)}
            else:
                meshes["roofs"] = {"position": np.zeros((0, 3), np.float32), "index": np.zeros(0, np.uint32)}
            Qs = walls.get((ix, iz), [])
            Q = np.vstack(Qs) if Qs else np.empty((0, len(QCOLS)))
            meshes["walls"] = wall_mesh(Q)
            if (ix, iz) in free:
                meshes["walls"] = merge_wall_meshes(meshes["walls"], free_mesh(free[(ix, iz)]))
            for s, c in zip(*np.unique(Q[:, QI["style"]].astype(int), return_counts=True)):
                style_count[STYLE_NAMES[int(s)]] = style_count.get(STYLE_NAMES[int(s)], 0) + int(c)
            nb = gl.write_chunk(OUT / "chunks" / f"c_{ix}_{iz}.bin", meshes)
            ys = [m["position"][:, 1] for m in meshes.values() if len(m["position"])]
            ys = np.concatenate(ys)
            ntri = {k: len(m["index"]) // 3 for k, m in meshes.items()}
            for k2 in ("ground", "roofs", "walls"):
                tot[k2] += ntri[k2]
            tot["vertices"] += sum(len(m["position"]) for m in meshes.values())
            tot["bytes"] += nb
            chunk_meta.append({"id": f"c_{ix}_{iz}", "ix": ix, "iz": iz,
                               "minY": math.floor(float(ys.min()) * 100) / 100,
                               "maxY": math.ceil(float(ys.max()) * 100) / 100,
                               "triangles": int(sum(ntri.values())), "tri_by_mesh": ntri})
    stats["wall_quads_by_style"] = style_count
    stats["totals"] = tot
    log("totals", tot)

    # ---------------- ground.bin / solid.bin / water.json
    if region is None:
        log("ground.bin / solid.bin / water.json")
        brb = [gl.geom_xz_to_uv(g) for oid, g, _ in buildings if battr[oid]["isbr"]]
        deck_area = bridge_m | (gl.rasterize_uv(brb, shp).astype(bool) if brb else False)
        walk = gm.copy()
        walk[deck_area & np.isfinite(deckf)] = np.maximum(gm, deckf)[deck_area & np.isfinite(deckf)]
        walk1 = walk.reshape(DEM_H // 2, 2, DEM_W // 2, 2).mean(axis=(1, 3)) - H0
        q = np.clip(np.round((walk1 - (-20.0)) / 0.01), 0, 65535).astype("<u2")
        q.tofile(OUT / "ground.bin")

        def r1(geoms):   # rasterize scene-xz geometries on the 1 m grid
            gg = [shapely.transform(g, lambda c: np.column_stack([c[:, 0] - gl.X_MIN, c[:, 1] - gl.Z_MIN]))
                  for g in geoms]
            return gl.rasterize_uv(gg, (DEM_H // 2, DEM_W // 2)).astype(bool)
        solid = np.zeros((DEM_H // 2, DEM_W // 2), np.uint8)
        solid[r1([river])] = 2
        solid[r1([bridge_u])] = 0
        solid[r1(final_blocks)] = 1
        canopies = [shapely.from_wkb(r["canopy"]) for r in bres if "canopy" in r]
        if canopies:   # open roofs (building=roof): walkable underneath
            cm = r1(canopies)
            solid[cm & (solid == 1)] = 0
            stats["canopy_m2"] = int(cm.sum())
        solid.tofile(OUT / "solid.bin")
        stats["solid_counts"] = {str(k): int(v) for k, v in zip(*np.unique(solid, return_counts=True))}
        write_water(river, gm, river_m, modes)

    stats["build_seconds"] = round(time.time() - t0, 1)
    with open(STAGE / "geometry_stats.json", "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=1)
    with open(STAGE / "chunks_meta.json", "w", encoding="utf-8") as f:
        json.dump(chunk_meta, f, indent=1)
    log(f"done in {time.time() - t0:.0f} s")


def write_water(river, gm, river_m, modes):
    """water.json: river split into reaches; top-level level = reach with the largest area."""
    from rasterio.features import shapes
    from affine import Affine
    mv = np.array(modes)
    lab = np.zeros(gm.shape, np.uint8)
    k = np.abs(gm[..., None] - mv[None, None, :]).argmin(-1)
    lab[river_m] = (k[river_m] + 1).astype(np.uint8)
    # contiguous reaches: majority filter at ~10 m
    from scipy.ndimage import uniform_filter
    votes = np.stack([uniform_filter((lab == q + 1).astype(np.float32), 41) for q in range(len(mv))])
    lab2 = np.where(river_m, votes.argmax(0) + 1, 0).astype(np.uint8)
    polys = []
    areas = {}
    for q in range(len(mv)):
        m = lab2 == q + 1
        if not m.any():
            continue
        gs = [shape(g) for g, v in shapes(m.astype(np.uint8), mask=m, transform=Affine.identity()) if v == 1]
        reach = unary_union(gs)
        reach = shapely.transform(reach, lambda c: np.column_stack([gl.X_MIN + c[:, 0] * gl.RES,
                                                                    gl.Z_MIN + c[:, 1] * gl.RES]))
        reach = reach.buffer(1.0, join_style=2).intersection(river).simplify(0.3)
        for p in polys_of(reach):
            if p.area < 20:
                continue
            lvl = round(float(mv[q]) - H0, 2)
            polys.append({"outer": np.round(np.asarray(p.exterior.coords)[:-1], 2).tolist(),
                          "holes": [np.round(np.asarray(h.coords)[:-1], 2).tolist() for h in p.interiors
                                    if shapely.Polygon(h).area > 4],
                          "level": lvl})
            areas[lvl] = areas.get(lvl, 0) + p.area
    main_level = max(areas, key=areas.get)
    with open(OUT / "water.json", "w", encoding="utf-8") as f:
        json.dump({"level": main_level, "polygons": polys}, f, separators=(",", ":"))


def wall_mesh(Q):
    n = len(Q)
    if n == 0:
        return {"position": np.zeros((0, 3), np.float32), "index": np.zeros(0, np.uint32),
                "normal": np.zeros((0, 3), np.float32), "uv": np.zeros((0, 2), np.float32),
                "attr": np.zeros((0, 4), np.uint8)}
    c = QI
    xa, za, xb, zb = Q[:, c["xa"]], Q[:, c["za"]], Q[:, c["xb"]], Q[:, c["zb"]]
    ta, tb = Q[:, c["ta"]] - H0, Q[:, c["tb"]] - H0
    ba, bb = np.minimum(Q[:, c["ba"]] - H0, ta), np.minimum(Q[:, c["bb"]] - H0, tb)
    ga, gb = Q[:, c["ga"]] - H0, Q[:, c["gb"]] - H0
    # vertices: 0 = a top, 1 = b top, 2 = b bottom, 3 = a bottom
    P = np.zeros((n, 4, 3))
    P[:, 0] = np.column_stack([xa, ta, za])
    P[:, 1] = np.column_stack([xb, tb, zb])
    P[:, 2] = np.column_stack([xb, bb, zb])
    P[:, 3] = np.column_stack([xa, ba, za])
    N = np.zeros((n, 4, 3))
    N[:, :, 0] = Q[:, c["nx"]][:, None]
    N[:, :, 2] = Q[:, c["nz"]][:, None]
    UV = np.zeros((n, 4, 2))
    UV[:, 0] = np.column_stack([Q[:, c["ua"]], ta - ga])
    UV[:, 1] = np.column_stack([Q[:, c["ub"]], tb - gb])
    UV[:, 2] = np.column_stack([Q[:, c["ub"]], bb - gb])
    UV[:, 3] = np.column_stack([Q[:, c["ua"]], ba - ga])
    A = np.zeros((n, 4, 4), np.uint8)
    A[:, :, 0] = Q[:, c["style"]].astype(np.uint8)[:, None]
    A[:, :, 1] = Q[:, c["seed"]].astype(np.uint8)[:, None]
    A[:, :, 2] = np.clip(np.round(Q[:, c["h"]]), 0, 255).astype(np.uint8)[:, None]
    A[:, :, 3] = np.clip(Q[:, c["floors"]], 0, 255).astype(np.uint8)[:, None]
    # triangles (0,3,2), (0,2,1); flip if the face normal disagrees with the outward normal
    base = (np.arange(n) * 4)[:, None]
    tri = np.array([[0, 3, 2], [0, 2, 1]])
    e1 = P[:, 3] - P[:, 0]
    e2 = P[:, 2] - P[:, 0]
    fn = np.cross(e1, e2)
    # degenerate (zero-height a side) — use the other triangle
    e1b = P[:, 2] - P[:, 0]
    e2b = P[:, 1] - P[:, 0]
    fn2 = np.cross(e1b, e2b)
    fnn = np.where((np.abs(fn).sum(1) > 1e-9)[:, None], fn, fn2)
    flip = (fnn[:, 0] * Q[:, c["nx"]] + fnn[:, 2] * Q[:, c["nz"]]) < 0
    I = np.repeat(tri[None], n, 0)
    I[flip] = I[flip][:, :, [0, 2, 1]]
    I = (I + base[:, :, None]).reshape(-1, 3)
    Pf = P.reshape(-1, 3).astype(np.float32)
    # drop zero-area triangles (a quad side of zero height)
    cr = np.cross(Pf[I[:, 1]].astype(np.float64) - Pf[I[:, 0]], Pf[I[:, 2]].astype(np.float64) - Pf[I[:, 0]])
    I = I[np.linalg.norm(cr, axis=1) > 1e-6].reshape(-1)
    return {"position": Pf, "index": I.astype(np.uint32),
            "normal": N.reshape(-1, 3).astype(np.float32), "uv": UV.reshape(-1, 2).astype(np.float32),
            "attr": A.reshape(-1, 4)}


if __name__ == "__main__":
    main()
