"""Stage B helpers: grid/scene conversions, error-bounded constrained TIN, chunk writer.

Pixel units ("u, v") index the 0.5 m DEM grid of contract §3: u grows east (columns),
v grows south (rows); cell (row i, col j) has its centre at (j + 0.5, i + 0.5).
Scene coordinates (contract §2): x = E - E0, z = -(N - N0), so
    x = X_MIN + u * RES,  z = Z_MIN + v * RES.
"""
import json
import struct

import numpy as np
import numba
import triangle as tr
from scipy import ndimage as ndi

from common import AOI_W, AOI_N, E0, N0, H0, DEM_RES, DEM_W, DEM_H

RES = DEM_RES
X_MIN = AOI_W - E0          # -1000
Z_MIN = N0 - AOI_N          # -875
CHUNK = 250.0
NCX, NCZ = 8, 7
MAGIC = 0x44334946


# ----------------------------------------------------------------- coordinates
def en_to_xz(e, n):
    return np.asarray(e) - E0, N0 - np.asarray(n)


def xz_to_uv(x, z):
    return (np.asarray(x) - X_MIN) / RES, (np.asarray(z) - Z_MIN) / RES


def uv_to_xz(u, v):
    return X_MIN + np.asarray(u) * RES, Z_MIN + np.asarray(v) * RES


def geom_en_to_xz(g):
    import shapely
    return shapely.transform(g, lambda c: np.column_stack([c[:, 0] - E0, N0 - c[:, 1]]))


def geom_xz_to_uv(g, j0=0.0, i0=0.0):
    import shapely
    return shapely.transform(g, lambda c: np.column_stack([(c[:, 0] - X_MIN) / RES - j0,
                                                           (c[:, 1] - Z_MIN) / RES - i0]))


def rasterize_uv(geoms_uv, shape, values=None, dtype=np.uint8):
    """Rasterize geometries given in local pixel units (cell centre rule)."""
    from rasterio.features import rasterize
    from affine import Affine
    if values is None:
        shapes = [(g, 1) for g in geoms_uv if g is not None and not g.is_empty]
    else:
        shapes = [(g, v) for g, v in zip(geoms_uv, values) if g is not None and not g.is_empty]
    if not shapes:
        return np.zeros(shape, dtype)
    return rasterize(shapes, out_shape=shape, transform=Affine.identity(), fill=0,
                     dtype=dtype, all_touched=False)


# ----------------------------------------------------------------- sampling
@numba.njit(cache=True)
def bilinear(grid, u, v):
    """Bilinear sample of a cell-centred grid at pixel coords (u, v) (local window)."""
    H, W = grid.shape
    out = np.empty(u.shape[0], np.float64)
    for k in range(u.shape[0]):
        fx = u[k] - 0.5
        fy = v[k] - 0.5
        if fx < 0.0:
            fx = 0.0
        if fy < 0.0:
            fy = 0.0
        if fx > W - 1:
            fx = W - 1.0
        if fy > H - 1:
            fy = H - 1.0
        j = int(fx)
        i = int(fy)
        if j > W - 2:
            j = W - 2
        if i > H - 2:
            i = H - 2
        if j < 0:
            j = 0
        if i < 0:
            i = 0
        tx = fx - j
        ty = fy - i
        out[k] = ((grid[i, j] * (1 - tx) + grid[i, j + 1] * tx) * (1 - ty)
                  + (grid[i + 1, j] * (1 - tx) + grid[i + 1, j + 1] * tx) * ty)
    return out


def fill_nearest(grid, valid):
    """Copy of grid where invalid cells take the value of the nearest valid cell."""
    if valid.all():
        return grid.copy()
    if not valid.any():
        return grid.copy()
    idx = ndi.distance_transform_edt(~valid, return_distances=False, return_indices=True)
    return grid[idx[0], idx[1]]


def discontinuity(grid):
    """Max absolute second difference over the two axes and two diagonals (steps, ridges)."""
    g = np.pad(grid, 1, mode="edge")
    c = g[1:-1, 1:-1]
    d = np.abs(g[1:-1, :-2] + g[1:-1, 2:] - 2 * c)
    d = np.maximum(d, np.abs(g[:-2, 1:-1] + g[2:, 1:-1] - 2 * c))
    d = np.maximum(d, np.abs(g[:-2, :-2] + g[2:, 2:] - 2 * c) * 0.5)
    d = np.maximum(d, np.abs(g[:-2, 2:] + g[2:, :-2] - 2 * c) * 0.5)
    return d


# ----------------------------------------------------------------- 1D simplification
@numba.njit(cache=True)
def _dp_keep(z, tol, keep):
    """Douglas-Peucker on a uniformly sampled profile (vertical error); keep[0], keep[-1] set."""
    n = z.shape[0]
    stack = np.empty((2 * n + 2, 2), np.int64)
    sp = 0
    stack[sp, 0] = 0
    stack[sp, 1] = n - 1
    sp += 1
    while sp > 0:
        sp -= 1
        a = stack[sp, 0]
        b = stack[sp, 1]
        if b - a < 2:
            continue
        best = -1.0
        bi = -1
        for i in range(a + 1, b):
            t = (i - a) / (b - a)
            e = abs(z[i] - (z[a] * (1 - t) + z[b] * t))
            if e > best:
                best = e
                bi = i
        if best > tol:
            keep[bi] = True
            stack[sp, 0] = a
            stack[sp, 1] = bi
            sp += 1
            stack[sp, 0] = bi
            stack[sp, 1] = b
            sp += 1


def densify_edge(p0, p1, zfun, tol, step=1.0, max_len=40.0):
    """Points strictly between p0 and p1 (pixel units) needed so that the linear profile
    stays within tol of zfun along the edge; also caps segment length at max_len px."""
    p0 = np.asarray(p0, float)
    p1 = np.asarray(p1, float)
    L = float(np.hypot(*(p1 - p0)))
    n = int(np.ceil(L / step))
    if n < 2:
        return np.empty((0, 2))
    t = np.linspace(0.0, 1.0, n + 1)
    pts = p0[None, :] * (1 - t[:, None]) + p1[None, :] * t[:, None]
    z = zfun(pts)
    keep = np.zeros(n + 1, np.bool_)
    keep[0] = keep[-1] = True
    _dp_keep(z, tol, keep)
    # cap segment length
    ks = np.flatnonzero(keep)
    maxk = max(1, int(max_len / (L / n)))
    extra = []
    for a, b in zip(ks[:-1], ks[1:]):
        if b - a > maxk:
            m = int(np.ceil((b - a) / maxk))
            for q in range(1, m):
                extra.append(a + (b - a) * q // m)
    if extra:
        keep[np.array(extra)] = True
    keep[0] = keep[-1] = False
    return pts[keep]


# ----------------------------------------------------------------- TIN kernels
@numba.njit(cache=True)
def tri_max_err(V, Z, T, lo, hi, tolg, mask):
    """For each triangle the cell (flat index) with the largest excess error
    max(lo - tin, tin - hi) - tolg among the masked cells whose centre lies inside it.
    lo = hi = grid on smooth cells; on steps [lo, hi] is the 3x3 range (1 px horizontal slack)."""
    H, W = lo.shape
    nt = T.shape[0]
    out_e = np.full(nt, -1.0)
    out_i = np.full(nt, -1, np.int64)
    for t in range(nt):
        a = T[t, 0]
        b = T[t, 1]
        c = T[t, 2]
        ua = V[a, 0]
        va = V[a, 1]
        ub = V[b, 0]
        vb = V[b, 1]
        uc = V[c, 0]
        vc = V[c, 1]
        det = (vb - vc) * (ua - uc) + (uc - ub) * (va - vc)
        if abs(det) < 1e-12:
            continue
        umin = min(ua, min(ub, uc))
        umax = max(ua, max(ub, uc))
        vmin = min(va, min(vb, vc))
        vmax = max(va, max(vb, vc))
        j0 = max(0, int(np.floor(umin - 0.5)))
        j1 = min(W - 1, int(np.ceil(umax - 0.5)))
        i0 = max(0, int(np.floor(vmin - 0.5)))
        i1 = min(H - 1, int(np.ceil(vmax - 0.5)))
        best = -1.0
        bi = -1
        za = Z[a]
        zb = Z[b]
        zc = Z[c]
        for i in range(i0, i1 + 1):
            pv = i + 0.5
            for j in range(j0, j1 + 1):
                if not mask[i, j]:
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
                e = max(lo[i, j] - zt, zt - hi[i, j]) - tolg[i, j]
                if e > best:
                    best = e
                    bi = i * W + j
        out_e[t] = best
        out_i[t] = bi
    return out_e, out_i


@numba.njit(cache=True)
def select_points(err, idx, W, H, taken, radius):
    """Greedy pick of candidate cells (sorted by decreasing error) at least `radius` cells
    apart from each other within this round."""
    order = np.argsort(-err)
    out = np.empty(order.shape[0], np.int64)
    n = 0
    for k in range(order.shape[0]):
        t = order[k]
        if err[t] <= 0.0:
            break
        c = idx[t]
        if c < 0:
            continue
        i = c // W
        j = c - i * W
        if taken[i, j]:
            continue
        out[n] = c
        n += 1
        for di in range(-radius, radius + 1):
            for dj in range(-radius, radius + 1):
                ii = i + di
                jj = j + dj
                if 0 <= ii < H and 0 <= jj < W:
                    taken[ii, jj] = True
    return out[:n]


def step_range(grid, step_thr=0.8):
    """lo/hi arrays for tri_max_err: 3x3 min/max on step cells, the value itself elsewhere."""
    d = discontinuity(grid)
    st = d > step_thr
    lo = grid.copy()
    hi = grid.copy()
    if st.any():
        mn = ndi.minimum_filter(grid, size=3, mode="nearest")
        mx = ndi.maximum_filter(grid, size=3, mode="nearest")
        lo[st] = mn[st]
        hi[st] = mx[st]
    return lo, hi


def adaptive_tin(bV, bZ, segs, holes, grid, tolg, mask, max_iter=120, zfun=None, lohi=None):
    """Error-bounded constrained Delaunay TIN by batched greedy insertion.

    bV (n,2) boundary vertices in local pixel units, bZ heights, segs (k,2) constraint
    segments, holes list of (u,v) seed points. grid/tolg/mask local cell-centred arrays.
    Returns V (m,2), Z (m,), T (t,3) with triangles counter-clockwise in (u, v).
    """
    H, W = grid.shape
    V = np.asarray(bV, np.float64)
    Z = np.asarray(bZ, np.float64)
    S = np.asarray(segs, np.int32)
    if zfun is None:
        def zfun(p):
            return bilinear(grid, np.ascontiguousarray(p[:, 0]), np.ascontiguousarray(p[:, 1]))
    is_vertex = np.zeros((H, W), np.bool_)
    lo, hi = step_range(grid) if lohi is None else lohi
    if np.isscalar(tolg) or np.ndim(tolg) == 0:
        tolg = np.full((H, W), float(tolg))
    T = None
    for _ in range(max_iter):
        d = {"vertices": V, "segments": S}
        if len(holes):
            d["holes"] = np.asarray(holes, np.float64)
        res = tr.triangulate(d, "pQ")
        if "triangles" not in res or len(res["triangles"]) == 0:
            return V, Z, np.empty((0, 3), np.int64)
        Vo = res["vertices"]
        if len(Vo) > len(V):        # Steiner points from intersecting constraints
            Z = np.concatenate([Z, zfun(Vo[len(V):])])
        V = Vo
        T = res["triangles"].astype(np.int64)
        if "segments" in res:
            S = res["segments"].astype(np.int32)
        err, idx = tri_max_err(V, Z, T, lo, hi, tolg, mask)
        if not (err > 0).any():
            break
        taken = is_vertex.copy()
        cells = select_points(err, idx, W, H, taken, 1)
        if len(cells) == 0:
            break
        ii = cells // W
        jj = cells - ii * W
        is_vertex[ii, jj] = True
        newp = np.column_stack([jj + 0.5, ii + 0.5])
        # never feed Triangle a duplicate vertex
        kv = np.round(V * 1e5).astype(np.int64)
        kn = np.round(newp * 1e5).astype(np.int64)
        dup = np.isin(kn[:, 0] * 100000007 + kn[:, 1], kv[:, 0] * 100000007 + kv[:, 1])
        if dup.all():
            break
        ii, jj, newp = ii[~dup], jj[~dup], newp[~dup]
        V = np.vstack([V, newp])
        Z = np.concatenate([Z, grid[ii, jj].astype(np.float64)])
    # orient counter-clockwise in (u, v)
    a, b, c = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
    cr = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    T = T[np.abs(cr) > 1e-12]
    cr = cr[np.abs(cr) > 1e-12]
    flip = cr < 0
    T[flip] = T[flip][:, [0, 2, 1]]
    # drop unused vertices
    used = np.unique(T)
    remap = -np.ones(len(V), np.int64)
    remap[used] = np.arange(len(used))
    return V[used], Z[used], remap[T]


def boundary_edges(T):
    """Directed boundary edges (a, b, c_opposite) of a CCW triangle set."""
    e = np.concatenate([T[:, [0, 1, 2]], T[:, [1, 2, 0]], T[:, [2, 0, 1]]])
    n = int(T.max()) + 1 if len(T) else 1
    key = e[:, 0] * n + e[:, 1]
    rkey = e[:, 1] * n + e[:, 0]
    bnd = ~np.isin(key, rkey)
    return e[bnd]


def chain_edges(E):
    """Order directed edges (a, b, ...) into chains following b -> a; returns list of index arrays."""
    nxt = {}
    for k, a in enumerate(E[:, 0]):
        nxt.setdefault(int(a), []).append(k)
    used = np.zeros(len(E), bool)
    chains = []
    for s in range(len(E)):
        if used[s]:
            continue
        ch = []
        k = s
        while k is not None and not used[k]:
            used[k] = True
            ch.append(k)
            cand = [q for q in nxt.get(int(E[k, 1]), []) if not used[q]]
            k = cand[0] if cand else None
        chains.append(np.array(ch, np.int64))
    return chains


# ----------------------------------------------------------------- polygons -> constraints
def polygon_constraints(poly_uv, zfun, tol, max_len=40.0, min_seg=0.05):
    """Boundary vertices, segments and hole points for a shapely Polygon in local pixel units.
    Each ring is densified so that a linear profile stays within tol of zfun."""
    verts = []
    segs = []
    holes = []
    rings = [poly_uv.exterior] + list(poly_uv.interiors)
    for ri, ring in enumerate(rings):
        c = np.asarray(ring.coords)[:-1]
        if len(c) < 3:
            continue
        # drop consecutive near-duplicates
        keep = np.ones(len(c), bool)
        d = np.hypot(*(np.roll(c, -1, 0) - c).T)
        keep[d < min_seg] = False
        c = c[keep]
        if len(c) < 3:
            continue
        pts = []
        for k in range(len(c)):
            p0 = c[k]
            p1 = c[(k + 1) % len(c)]
            pts.append(p0[None, :])
            mid = densify_edge(p0, p1, zfun, tol, max_len=max_len)
            if len(mid):
                pts.append(mid)
        pts = np.vstack(pts)
        base = sum(len(v) for v in verts)
        n = len(pts)
        verts.append(pts)
        idx = np.arange(n)
        segs.append(np.column_stack([base + idx, base + (idx + 1) % n]))
        if ri > 0:
            from shapely.geometry import Polygon
            hp = Polygon(c).representative_point()
            holes.append((hp.x, hp.y))
    if not verts:
        return np.empty((0, 2)), np.empty((0, 2), np.int32), []
    V = np.vstack(verts)
    S = np.vstack(segs)
    # merge duplicate vertices (rings touching each other) - Triangle crashes on them
    key = np.round(V * 1e5).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True, return_inverse=True)
    inv = inv.reshape(-1)
    order = np.sort(first)
    # keep vertices in original order of first appearance
    rank = np.empty(len(first), np.int64)
    rank[np.argsort(first)] = np.arange(len(first))
    V = V[order]
    S = rank[inv[S]]
    S = S[S[:, 0] != S[:, 1]]
    S = np.unique(np.sort(S, axis=1), axis=0)
    return V, S.astype(np.int32), holes


# ----------------------------------------------------------------- chunk file
def chunk_of_xz(x, z):
    ix = np.clip(np.floor((np.asarray(x) - X_MIN) / CHUNK).astype(int), 0, NCX - 1)
    iz = np.clip(np.floor((np.asarray(z) - Z_MIN) / CHUNK).astype(int), 0, NCZ - 1)
    return ix, iz


def write_chunk(path, meshes):
    """meshes: name -> dict(position=(n,3) f32, index=(m,) u32, [normal (n,3) f32, uv (n,2) f32,
    attr (n,4) u8]). Writes contract §4.2 layout."""
    header = {"meshes": {}}
    blobs = []
    off = 0

    def add(arr):
        nonlocal off
        b = np.ascontiguousarray(arr).tobytes()
        o = off
        blobs.append(b)
        off += len(b)
        pad = (-len(b)) % 4
        if pad:
            blobs.append(b"\0" * pad)
            off += pad
        return o

    for name, m in meshes.items():
        pos = np.asarray(m["position"], "<f4").reshape(-1, 3)
        idx = np.asarray(m["index"], "<u4").reshape(-1)
        h = {"vertexCount": int(len(pos)), "indexCount": int(len(idx))}
        h["index"] = {"offset": add(idx), "type": "u32"}
        attrs = {"position": {"offset": add(pos), "type": "f32", "size": 3}}
        if "normal" in m:
            attrs["normal"] = {"offset": add(np.asarray(m["normal"], "<f4")), "type": "f32", "size": 3}
        if "uv" in m:
            attrs["uv"] = {"offset": add(np.asarray(m["uv"], "<f4")), "type": "f32", "size": 2}
        if "attr" in m:
            attrs["attr"] = {"offset": add(np.asarray(m["attr"], "u1")), "type": "u8", "size": 4}
        h["attributes"] = attrs
        header["meshes"][name] = h
    js = json.dumps(header, separators=(",", ":")).encode("utf-8")
    js += b" " * ((-len(js)) % 4)
    data = struct.pack("<II", MAGIC, len(js)) + js + b"".join(blobs)
    with open(path, "wb") as f:
        f.write(data)
    return len(data)
