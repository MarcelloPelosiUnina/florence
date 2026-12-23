"""Stage B v2 roofs: a block is partitioned into roof regions (OSM footprints, split again where
the DSM jumps), each region is meshed with its own heights inside one constrained TIN, height
jumps between regions become real walls (contract §4.2 "Muri interni all'isolato (v2)").

All geometry here is in *local* pixel units of the block window (u = col, v = row, 0.5 m).
"""
import math

import numba
import numpy as np
import shapely
import triangle as tr
from scipy import ndimage as ndi
from shapely.geometry import shape

import geomlib as gl

STEP_T = 1.5        # m, second difference marking a height step inside a footprint
MERGE_DZ = 1.5      # m, adjacent components closer than this along their border are merged
MIN_REG_PX = 40     # 10 m2: smaller DSM components are merged into a neighbour
SIMPLIFY_PX = 3.0   # coverage simplification of DSM-derived outlines (1.5 m)
UNIFY = 0.6         # m, region heights at a shared vertex closer than this are merged (no wall)
EAVE_TOL = 0.45     # m, Douglas-Peucker on the smoothed eave / party-line profile
EAVE_MED = 13        # samples (0.5 m) of the 1D median along boundary lines
TOL = 0.40          # m, roof TIN tolerance inside a region
PREC = 0.02         # px, precision grid of the partition (1 cm)
PARTY = 7
OUTLIER_DZ = 1.5    # m from the 4.5 m median: small pits / spikes inside a region are removed
EDGE_ERODE = 2.0   # px of region outline replaced by the interior surface
DEBUG_DIR = __import__("os").environ.get("RV2_DEBUG")
STEP_GRAD = 99.0   # m over 2 px (1 m): central difference marking a step (~65 deg)


def polys(g):
    if g is None or g.is_empty:
        return []
    if g.geom_type == "Polygon":
        return [g]
    out = []
    for p in getattr(g, "geoms", []):
        out.extend(polys(p))
    return out


# ----------------------------------------------------------------- partition
def footprint_pieces(block, fps):
    """Disjoint pieces of the block, one (or more polygons) per OSM footprint.
    fps: list of (k, poly) in local uv. Smaller footprints win overlaps."""
    order = sorted(range(len(fps)), key=lambda q: fps[q][1].area)
    pieces = []
    used = None
    for q in order:
        k, g = fps[q]
        try:
            g = g.intersection(block)
            if used is not None:
                g = g.difference(used)
        except shapely.errors.GEOSException:
            g = g.buffer(0).intersection(block.buffer(0))
        ps = [p for p in polys(g) if p.area >= 4.0]   # >= 1 m2
        if not ps:
            continue
        gg = shapely.union_all(ps)
        pieces.append([k, gg])
        used = gg if used is None else shapely.union(used, gg)
    if not pieces:
        return []
    left = block.difference(used)
    for lp in polys(left):
        if lp.area < 1e-4:
            continue
        best, bl = None, -1.0
        for pi, (k, g) in enumerate(pieces):
            if not lp.buffer(0.1).intersects(g):
                continue
            L = lp.boundary.intersection(g.buffer(0.1)).length
            if L > bl:
                best, bl = pi, L
        if best is None:
            best = int(np.argmax([lp.distance(g) * -1 for _, g in pieces]))
        pieces[best][1] = shapely.union(pieces[best][1], lp)
    return pieces


def _assign_steps(lab, F, M):
    n = lab.max()
    if n == 0:
        return lab
    med = np.zeros(n + 1)
    med[1:] = ndi.median(F, lab, np.arange(1, n + 1))
    for _ in range(12):
        un = M & (lab == 0)
        if not un.any():
            break
        best = np.full(lab.shape, np.inf)
        bestl = np.zeros_like(lab)
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                if di == 0 and dj == 0:
                    continue
                nl = np.roll(np.roll(lab, di, 0), dj, 1)
                cost = np.where(nl > 0, np.abs(F - med[nl]), np.inf)
                upd = un & (cost < best)
                best[upd] = cost[upd]
                bestl[upd] = nl[upd]
        lab = np.where(un & (bestl > 0), bestl, lab)
    return lab


def _merge(lab, F, M):
    """Union-find merge: similar neighbours, then small components into their closest neighbour."""
    for _ in range(4):
        ids = np.unique(lab[M])
        ids = ids[ids > 0]
        if len(ids) <= 1:
            return lab
        parent = {int(i): int(i) for i in ids}

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a
        pa, pb, dz = [], [], []
        for sa, sb, fa, fb, ma in ((lab[:, :-1], lab[:, 1:], F[:, :-1], F[:, 1:], M[:, :-1] & M[:, 1:]),
                                   (lab[:-1, :], lab[1:, :], F[:-1, :], F[1:, :], M[:-1, :] & M[1:, :])):
            sel = ma & (sa != sb) & (sa > 0) & (sb > 0)
            pa.append(np.minimum(sa[sel], sb[sel]))
            pb.append(np.maximum(sa[sel], sb[sel]))
            dz.append(np.abs(fa[sel] - fb[sel]))
        pa, pb, dz = np.concatenate(pa), np.concatenate(pb), np.concatenate(dz)
        if len(pa) == 0:
            return lab
        key = pa.astype(np.int64) * 1000003 + pb
        uk, inv = np.unique(key, return_inverse=True)
        mdz = np.bincount(inv, dz) / np.bincount(inv)
        cnt = np.bincount(inv)
        ka, kb = uk // 1000003, uk % 1000003
        size = dict(zip(*np.unique(lab[M], return_counts=True)))
        changed = False
        for a, b, d in zip(ka, kb, mdz):
            if d < MERGE_DZ:
                ra, rb = find(int(a)), find(int(b))
                if ra != rb:
                    parent[rb] = ra
                    changed = True
        # small components: merge into neighbour with the smallest border difference
        best = {}
        for a, b, d, c in zip(ka, kb, mdz, cnt):
            for x, y in ((a, b), (b, a)):
                if size.get(int(x), 0) < MIN_REG_PX:
                    if int(x) not in best or d < best[int(x)][1]:
                        best[int(x)] = (int(y), d)
        for x, (y, d) in best.items():
            rx, ry = find(x), find(y)
            if rx != ry:
                parent[rx] = ry
                changed = True
        if not changed:
            break
        lut = np.zeros(lab.max() + 1, lab.dtype)
        for i in ids:
            lut[i] = find(int(i))
        lab = lut[lab]
    return lab


def split_piece(g, Z, Mblock):
    """Split one footprint piece (local uv polygon) where the DSM jumps. Returns list of polygons."""
    minx, miny, maxx, maxy = g.bounds
    j0 = max(0, int(math.floor(minx)) - 2)
    i0 = max(0, int(math.floor(miny)) - 2)
    j1 = min(Z.shape[1], int(math.ceil(maxx)) + 2)
    i1 = min(Z.shape[0], int(math.ceil(maxy)) + 2)
    if j1 - j0 < 3 or i1 - i0 < 3:
        return [g]
    gl_ = shapely.transform(g, lambda c: c - [j0, i0])
    Mp = gl.rasterize_uv([gl_], (i1 - i0, j1 - j0)).astype(bool)
    if Mp.sum() < 2 * MIN_REG_PX:
        return [g]
    Fp = gl.fill_nearest(Z[i0:i1, j0:j1], Mp)
    d = gl.discontinuity(Fp)
    gx = np.zeros_like(Fp)
    gy = np.zeros_like(Fp)
    gx[:, 1:-1] = np.abs(Fp[:, 2:] - Fp[:, :-2])
    gy[1:-1, :] = np.abs(Fp[2:, :] - Fp[:-2, :])
    S = Mp & ((d > STEP_T) | (np.maximum(gx, gy) > STEP_GRAD))
    if S.sum() < 6:
        return [g]
    lab, n = ndi.label(Mp & ~S)
    if n <= 1 and not (lab == 0)[Mp].any():
        return [g]
    lab = _assign_steps(lab, Fp, Mp)
    lab = _merge(lab, Fp, Mp)
    ids = np.unique(lab[Mp])
    ids = ids[ids > 0]
    if len(ids) <= 1:
        return [g]
    from rasterio.features import shapes
    from affine import Affine
    lab = np.where(Mp, lab, 0).astype(np.int32)
    byl = {}
    for geom, v in shapes(lab, mask=lab > 0, transform=Affine.translation(j0, i0)):
        byl.setdefault(int(v), []).append(shape(geom))
    labs = list(byl)
    cov = [shapely.union_all(byl[v]) for v in labs]
    try:
        cov = list(shapely.coverage_simplify(cov, SIMPLIFY_PX))
    except Exception:  # noqa: BLE001
        cov = [c.simplify(SIMPLIFY_PX) for c in cov]
    areas = [c.area for c in cov]
    dom = int(np.argmax(areas))
    others = []
    for q, c in enumerate(cov):
        if q == dom:
            continue
        try:
            o = c.buffer(0).intersection(g)
        except shapely.errors.GEOSException:
            continue
        o = shapely.union_all([p for p in polys(o) if p.area >= MIN_REG_PX * 0.5])
        if not o.is_empty:
            others.append(o)
    if not others:
        return [g]
    ou = shapely.union_all(others)
    domg = g.difference(ou)
    out = [p for p in polys(domg) if p.area > 1e-3]
    for o in others:
        out.extend(p for p in polys(o.intersection(g)) if p.area > 1e-3)
    return out


def split_by_parts(g, parts):
    """Cut a footprint piece along OSM building:part outlines. Returns [(poly, no_dsm_split)]."""
    out = []
    rest = g
    for pg, smooth in sorted(parts, key=lambda q: q[0].area):
        if rest.is_empty:
            break
        if not pg.intersects(rest):
            continue
        try:
            sub = pg.intersection(rest)
            ps = [p for p in polys(sub) if p.area >= 4.0]
            if not ps:
                continue
            su = shapely.union_all(ps)
            rest = rest.difference(su)
        except shapely.errors.GEOSException:
            continue
        out.extend((p, smooth) for p in ps)
    out.extend((p, False) for p in polys(rest) if p.area > 1e-3)
    if not out:
        return [(g, False)]
    # slivers left by the cut go back to the neighbour they touch most
    big = [o for o in out if o[0].area >= 4.0]
    if not big:
        return [(g, False)]
    for p, _ in [o for o in out if o[0].area < 4.0]:
        L = [p.boundary.intersection(b.buffer(0.05)).length for b, _ in big]
        q = int(np.argmax(L))
        big[q] = (shapely.union(big[q][0], p), big[q][1])
    return big


def make_partition(block, fps, Z, M, parts=()):
    """Regions [(k, polygon)] covering `block` exactly (local uv).
    parts: [(poly, smooth)] OSM building parts; smooth parts (domes) are not split by the DSM."""
    pieces = footprint_pieces(block, fps)
    regions = []
    for k, g in pieces:
        for p in polys(g):
            subs = split_by_parts(p, [q for q in parts if q[0].intersects(p)]) if parts else [(p, False)]
            for s, smooth in subs:
                for p2 in polys(s):
                    for q in ([p2] if smooth else split_piece(p2, Z, M)):
                        regions.append((k, q))
    # snap to a common precision grid so shared edges coincide exactly
    geoms = shapely.set_precision([g for _, g in regions], PREC)
    out = []
    for (k, _), g in zip(regions, geoms):
        for p in polys(g):
            if p.area > 1e-3:
                out.append((k, p))
    return out


# ----------------------------------------------------------------- TIN kernels
@numba.njit(cache=True)
def tri_err_regions(V, T, H, reg, RL, lo, hi, tol):
    Hh, W = RL.shape
    nt = T.shape[0]
    out_e = np.full(nt, -1.0)
    out_i = np.full(nt, -1, np.int64)
    for t in range(nt):
        r = reg[t]
        if r < 0:
            continue
        a, b, c = T[t, 0], T[t, 1], T[t, 2]
        ua, va = V[a, 0], V[a, 1]
        ub, vb = V[b, 0], V[b, 1]
        uc, vc = V[c, 0], V[c, 1]
        det = (vb - vc) * (ua - uc) + (uc - ub) * (va - vc)
        if abs(det) < 1e-12:
            continue
        j0 = max(0, int(np.floor(min(ua, min(ub, uc)) - 0.5)))
        j1 = min(W - 1, int(np.ceil(max(ua, max(ub, uc)) - 0.5)))
        i0 = max(0, int(np.floor(min(va, min(vb, vc)) - 0.5)))
        i1 = min(Hh - 1, int(np.ceil(max(va, max(vb, vc)) - 0.5)))
        za, zb, zc = H[t, 0], H[t, 1], H[t, 2]
        best = -1.0
        bi = -1
        for i in range(i0, i1 + 1):
            pv = i + 0.5
            for j in range(j0, j1 + 1):
                if RL[i, j] != r + 1:
                    continue
                pu = j + 0.5
                l1 = ((vb - vc) * (pu - uc) + (uc - ub) * (pv - vc)) / det
                if l1 < -1e-9:
                    continue
                l2 = ((vc - va) * (pu - uc) + (ua - uc) * (pv - vc)) / det
                if l2 < -1e-9:
                    continue
                l3 = 1.0 - l1 - l2
                if l3 < -1e-9:
                    continue
                zt = l1 * za + l2 * zb + l3 * zc
                e = max(lo[i, j] - zt, zt - hi[i, j]) - tol
                if e > best:
                    best = e
                    bi = i * W + j
        out_e[t] = best
        out_i[t] = bi
    return out_e, out_i


# ----------------------------------------------------------------- the block
class RegionSurf:
    """Per-region smoothed, filled height grids (local windows) for sampling."""

    def __init__(self):
        self.win = {}

    def add(self, r, i0, j0, F):
        self.win[r] = (i0, j0, F)

    def sample(self, r, pts):
        i0, j0, F = self.win[r]
        return gl.bilinear(F, np.ascontiguousarray(pts[:, 0] - j0), np.ascontiguousarray(pts[:, 1] - i0))


def region_surfaces(regions, Z, M, shp):
    """RL raster (rid+1), G/LO/HI grids, RegionSurf."""
    RL = gl.rasterize_uv([g for _, g in regions], shp, values=list(range(1, len(regions) + 1)),
                         dtype=np.int32) if regions else np.zeros(shp, np.int32)
    G = np.array(Z, np.float64)
    LO = G.copy()
    HI = G.copy()
    surf = RegionSurf()
    Zfill = gl.fill_nearest(Z, M) if M.any() else Z
    for r, (k, g) in enumerate(regions):
        minx, miny, maxx, maxy = g.bounds
        j0 = max(0, int(math.floor(minx)) - 4)
        i0 = max(0, int(math.floor(miny)) - 4)
        j1 = min(shp[1], int(math.ceil(maxx)) + 4)
        i1 = min(shp[0], int(math.ceil(maxy)) + 4)
        Mr = RL[i0:i1, j0:j1] == r + 1
        if not Mr.any():
            # sliver without cell centres: use the block surface nearby
            surf.add(r, i0, j0, Zfill[i0:i1, j0:j1].astype(np.float64))
            continue
        # cells along the region outline are mixed (street / lower roof / ramp of a smeared step):
        # the surface is the region interior extended outward, so eaves and party lines are clean
        src = Mr
        if Mr.sum() >= 16:
            dist = ndi.distance_transform_edt(Mr)
            core = Mr & (dist > EDGE_ERODE)
            if core.sum() >= max(6, 0.25 * Mr.sum()):
                src = core
            else:
                core = Mr & (dist > 1.0)
                if core.sum() >= 4:
                    src = core
        # small pits (light wells) and spikes (chimneys, antennas) too small to be regions of their
        # own would become deep funnels / needles of steep faces: drop them and refill
        if Mr.sum() >= 4 * MIN_REG_PX:
            F0 = gl.fill_nearest(Z[i0:i1, j0:j1], src)
            med = ndi.median_filter(F0, size=9, mode="nearest")
            dev = src & (np.abs(F0 - med) > OUTLIER_DZ)
            if dev.any():
                lab, nl = ndi.label(dev)
                sz = ndi.sum(dev, lab, np.arange(1, nl + 1))
                small = np.isin(lab, np.flatnonzero(sz < 1.5 * MIN_REG_PX) + 1)
                if small.any() and (src & ~small).sum() >= 6:
                    src = src & ~small
        F = gl.fill_nearest(Z[i0:i1, j0:j1], src)
        if Mr.sum() >= 9:
            F = ndi.median_filter(F, size=5, mode="nearest")
            F = gl.fill_nearest(F, Mr)
            F = ndi.median_filter(F, size=3, mode="nearest")
            F = gl.fill_nearest(F, Mr)
        lo, hi = gl.step_range(F)
        sub = (slice(i0, i1), slice(j0, j1))
        G[sub][Mr] = F[Mr]
        LO[sub][Mr] = lo[Mr]
        HI[sub][Mr] = hi[Mr]
        surf.add(r, i0, j0, F)
    return RL, G, LO, HI, surf


def boundary_lines(regions, block):
    lines = [g.boundary for _, g in regions]
    U = shapely.union_all(lines)
    U = shapely.line_merge(U) if U.geom_type != "LineString" else U
    out = []
    for ln in getattr(U, "geoms", [U]):
        c = np.asarray(ln.coords)
        if len(c) >= 2:
            out.append(c)
    return out


def side_regions(lines, regions, tree):
    """(left, right) region index for each line, -1 = outside."""
    P_l, P_r = [], []
    for c in lines:
        d = np.diff(c, axis=0)
        L = np.hypot(d[:, 0], d[:, 1])
        k = int(np.argmax(L))
        m = 0.5 * (c[k] + c[k + 1])
        n = np.array([-d[k, 1], d[k, 0]]) / max(L[k], 1e-9)
        off = min(0.06, 0.25 * L[k])
        P_l.append(m + n * off)
        P_r.append(m - n * off)
    res = []
    for P in (P_l, P_r):
        pts = shapely.points(np.array(P))
        idx = -np.ones(len(P), np.int64)
        pi, ri = tree.query(pts, predicate="within")
        idx[pi] = ri
        res.append(idx)
    return res[0], res[1]


def densify(c):
    """Samples every <= 1 px along a polyline; returns points and corner flags."""
    pts, corner = [c[0][None]], [True]
    for a, b in zip(c[:-1], c[1:]):
        L = float(np.hypot(*(b - a)))
        n = max(1, int(math.ceil(L)))
        t = np.arange(1, n + 1) / n
        pts.append(a[None] * (1 - t[:, None]) + b[None] * t[:, None])
        cf = [False] * n
        cf[-1] = True
        corner.extend(cf)
    return np.vstack(pts), np.array(corner)


def mesh_block(block, regions, Z, M, surf_pack, max_iter=80):
    """Constrained TIN of all regions with per-region vertex heights.

    Returns dict(V (n,2) local uv, T (t,3), H (t,3) corner heights, reg (t,) region index)."""
    RL, G, LO, HI, surf = surf_pack
    rpolys = [g for _, g in regions]
    tree = shapely.STRtree(rpolys)
    lines = boundary_lines(regions, block)
    left, right = side_regions(lines, regions, tree)

    vkey = {}
    Vlist = []
    vh = []          # per vertex: dict region -> height

    def vid(p):
        k = (round(p[0] / PREC), round(p[1] / PREC))
        i = vkey.get(k)
        if i is None:
            i = len(Vlist)
            vkey[k] = i
            Vlist.append((k[0] * PREC, k[1] * PREC))
            vh.append({})
        return i

    node_h = {}

    def node_height(p, r):
        k = (round(p[0] / PREC), round(p[1] / PREC), r)
        if k not in node_h:
            node_h[k] = float(surf.sample(r, np.array([p]))[0])
        return node_h[k]

    segs = []
    for c, lr, rr in zip(lines, left, right):
        closed = np.allclose(c[0], c[-1])
        pts, corner = densify(c)
        sides = [r for r in (int(lr), int(rr)) if r >= 0]
        if not sides:
            continue
        keep = corner.copy()
        keep[0] = keep[-1] = True
        prof = {}
        for r in sides:
            z = surf.sample(r, pts)
            z[0] = node_height(pts[0], r)
            z[-1] = node_height(pts[-1], r)
            if len(z) > 3:
                zm = ndi.median_filter(z, size=EAVE_MED, mode="nearest")
                zm[0], zm[-1] = z[0], z[-1]
                z = zm
            ks = np.flatnonzero(keep)
            for a, b in zip(ks[:-1], ks[1:]):
                if b - a >= 2:
                    kk = np.zeros(b - a + 1, np.bool_)
                    kk[0] = kk[-1] = True
                    gl._dp_keep(np.ascontiguousarray(z[a:b + 1]), EAVE_TOL, kk)
                    keep[a:b + 1] |= kk
            prof[r] = z
        idx = np.flatnonzero(keep)
        ids = []
        for q in idx:
            i = vid(pts[q])
            for r in sides:
                vh[i][r] = node_height(pts[q], r) if (q == 0 or q == len(pts) - 1) else float(prof[r][q])
            ids.append(i)
        if closed and ids[0] != ids[-1]:
            ids[-1] = ids[0]
        for a, b in zip(ids[:-1], ids[1:]):
            if a != b:
                segs.append((a, b))
    # robust noding of the constraint graph (near-collinear / touching outlines make Triangle fail)
    if segs:
        Vt = np.array(Vlist)
        ml = shapely.multilinestrings([Vt[[a, b]] for a, b in segs])
        nod = shapely.set_precision(shapely.union_all(ml), PREC)
        segs = []
        for ln in shapely.get_parts(nod):
            c = np.asarray(ln.coords)
            ids = [vid(p) for p in c]
            for a, b in zip(ids[:-1], ids[1:]):
                if a != b:
                    segs.append((a, b))
    # unify close heights at each vertex
    for d in vh:
        if len(d) > 1:
            items = sorted(d.items(), key=lambda x: x[1])
            grp = [[items[0]]]
            for it in items[1:]:
                if it[1] - grp[-1][-1][1] < UNIFY:
                    grp[-1].append(it)
                else:
                    grp.append([it])
            for gq in grp:
                if len(gq) > 1:
                    m = float(np.mean([h for _, h in gq]))
                    for r, _ in gq:
                        d[r] = m
    V = np.array(Vlist, np.float64)
    nb = len(V)
    S = np.unique(np.sort(np.array(segs, np.int64), axis=1), axis=0)
    holes = []
    for p in polys(block):
        for h in p.interiors:
            hp = shapely.Polygon(h).representative_point()
            holes.append((hp.x, hp.y))
    # boundary heights as fixed-width arrays
    vreg = -np.ones((nb, 6), np.int64)
    vval = np.zeros((nb, 6))
    for i, d in enumerate(vh):
        for q, (r, h) in enumerate(list(d.items())[:6]):
            vreg[i, q] = r
            vval[i, q] = h
    Zint = np.full(nb, np.nan)
    Hh, W = RL.shape
    is_vertex = np.zeros((Hh, W), np.bool_)
    T = reg = H = None
    for it in range(max_iter):
        Vprev = V
        # Triangle segfaults on duplicate vertices: merge them (keep the first, remap segments)
        kq = np.round(V * 1e6).astype(np.int64)
        _, first, inv = np.unique(kq, axis=0, return_index=True, return_inverse=True)
        if len(first) < len(V):
            inv = inv.reshape(-1)
            order = np.sort(first)
            newid = np.full(len(first), -1, np.int64)
            newid[inv[order]] = np.arange(len(order))
            remap = newid[inv]
            V, vreg, vval, Zint = V[order], vreg[order], vval[order], Zint[order]
            S = remap[S]
            S = S[S[:, 0] != S[:, 1]]
            S = np.unique(np.sort(S, axis=1), axis=0)
        dd = {"vertices": V, "segments": S.astype(np.int32)}
        if holes:
            dd["holes"] = np.array(holes)
        try:
            if DEBUG_DIR:
                import pickle, os
                with open(os.path.join(DEBUG_DIR, "last_tri.pkl"), "wb") as f:
                    pickle.dump(dd, f)
            res = tr.triangulate(dd, "pQ")
        except RuntimeError:
            if it > 0:     # keep the previous (valid) triangulation
                V = Vprev
                break
            if DEBUG_DIR:
                import pickle, os
                with open(os.path.join(DEBUG_DIR, f"trifail_{len(V)}_{it}.pkl"), "wb") as f:
                    pickle.dump(dd, f)
            raise
        if "triangles" not in res or len(res["triangles"]) == 0:
            return None
        Vo = res["vertices"]
        if len(Vo) > len(V):     # Steiner points (crossing constraints): no table heights
            extra = len(Vo) - len(V)
            vreg = np.vstack([vreg, -np.ones((extra, 6), np.int64)])
            vval = np.vstack([vval, np.zeros((extra, 6))])
            Zint = np.concatenate([Zint, np.full(extra, np.nan)])
        V = Vo
        if "segments" in res:
            S = res["segments"].astype(np.int64)
        T = res["triangles"].astype(np.int64)
        cen = V[T].mean(1)
        reg = -np.ones(len(T), np.int64)
        pi, ri = tree.query(shapely.points(cen), predicate="within")
        reg[pi] = ri
        miss = np.flatnonzero(reg < 0)
        if len(miss):
            jj = np.clip(cen[miss, 0].astype(int), 0, W - 1)
            ii = np.clip(cen[miss, 1].astype(int), 0, Hh - 1)
            reg[miss] = RL[ii, jj] - 1
        H = np.zeros(T.shape)
        for q in range(3):
            v = T[:, q]
            z = Zint[v].copy()
            need = np.isnan(z)
            if need.any():
                vr = vreg[v[need]]
                vv = vval[v[need]]
                m = vr == reg[need][:, None]
                has = m.any(1)
                zz = np.where(has, (vv * m).sum(1), np.nan)
                # fallback: sample the region surface at the vertex
                fb = np.flatnonzero(~has)
                if len(fb):
                    tt = np.flatnonzero(need)[fb]
                    for t_, vi in zip(tt, v[tt]):
                        r = reg[t_]
                        zz[np.searchsorted(np.flatnonzero(need), t_)] = (
                            float(surf.sample(r, V[vi][None])[0]) if r >= 0 else float(G[min(Hh - 1, int(V[vi, 1])), min(W - 1, int(V[vi, 0]))]))
                z[need] = zz
            H[:, q] = z
        err, idx = tri_err_regions(V, T, H, reg, RL, LO, HI, TOL)
        if not (err > 0).any():
            break
        taken = is_vertex.copy()
        cells = gl.select_points(err, idx, W, Hh, taken, 1)
        if len(cells) == 0:
            break
        ii = cells // W
        jj = cells - ii * W
        is_vertex[ii, jj] = True
        newp = np.column_stack([jj + 0.5, ii + 0.5])
        kv = np.round(V * 1e5).astype(np.int64)
        kn = np.round(newp * 1e5).astype(np.int64)
        dup = np.isin(kn[:, 0] * 100000007 + kn[:, 1], kv[:, 0] * 100000007 + kv[:, 1])
        if dup.all():
            break
        ii, jj, newp = ii[~dup], jj[~dup], newp[~dup]
        V = np.vstack([V, newp])
        vreg = np.vstack([vreg, -np.ones((len(newp), 6), np.int64)])
        vval = np.vstack([vval, np.zeros((len(newp), 6))])
        Zint = np.concatenate([Zint, G[ii, jj]])
    ok = reg >= 0
    T, H, reg = T[ok], H[ok], reg[ok]
    a, b, c = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
    cr = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    good = np.abs(cr) > 1e-12
    T, H, reg, cr = T[good], H[good], reg[good], cr[good]
    flip = cr < 0
    T[flip] = T[flip][:, [0, 2, 1]]
    H[flip] = H[flip][:, [0, 2, 1]]
    return {"V": V, "T": T, "H": H, "reg": reg}


def wall_edges(mesh):
    """Outer edges (one triangle) and internal edges between different regions.

    Returns outer: (a, b, t, ka, kb) and inner: (a, b, t1, t2, k1a, k1b, k2a, k2b) arrays where
    k* are corner positions (0..2) of a/b in the triangles."""
    T = mesh["T"]
    reg = mesh["reg"]
    nt = len(T)
    e_a = np.concatenate([T[:, 0], T[:, 1], T[:, 2]])
    e_b = np.concatenate([T[:, 1], T[:, 2], T[:, 0]])
    e_t = np.tile(np.arange(nt), 3)
    e_ka = np.repeat([0, 1, 2], nt)
    e_kb = np.repeat([1, 2, 0], nt)
    n = int(T.max()) + 1
    key = e_a * n + e_b
    rkey = e_b * n + e_a
    order = np.argsort(key)
    sk = key[order]
    pos = np.searchsorted(sk, rkey)
    pos = np.clip(pos, 0, len(sk) - 1)
    found = sk[pos] == rkey
    partner = np.where(found, order[pos], -1)
    outer = np.flatnonzero(partner < 0)
    inn = np.flatnonzero((partner >= 0) & (e_a < e_b))
    inn = inn[reg[e_t[inn]] != reg[e_t[partner[inn]]]]
    o = (e_a[outer], e_b[outer], e_t[outer], e_ka[outer], e_kb[outer])
    p = partner[inn]
    i = (e_a[inn], e_b[inn], e_t[inn], e_t[p], e_ka[inn], e_kb[inn], e_kb[p], e_ka[p])
    return o, i
