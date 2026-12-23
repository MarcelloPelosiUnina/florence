"""Independent validation of web/data/ against docs/data-contract.md §4.

Uses only contract_reader.py (written from the contract text), never the writers.
Exit code 1 if any hard check fails. Run from pipeline/:  python 13_validate.py
"""
import json
import sys
from pathlib import Path

import numba
import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contract_reader import read_chunk, read_manifest, read_grid, read_trees, ContractError  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "web" / "data"
KINDS = {"church", "palace", "museum", "square", "bridge", "tower", "monument", "garden", "other"}

results = []


def check(name, ok, detail="", hard=True):
    results.append((name, bool(ok), detail, hard))
    flag = "OK  " if ok else ("FAIL" if hard else "WARN")
    print(f"[{flag}] {name}" + (f" — {detail}" if detail else ""), flush=True)


@numba.njit(cache=True)
def cover_raster(P, I, x0, z0, res, W, H):
    """Mark cells (res m) whose centre is inside any triangle's (x, z) projection."""
    out = np.zeros((H, W), np.bool_)
    for t in range(I.shape[0]):
        ax, az = P[I[t, 0], 0], P[I[t, 0], 2]
        bx, bz = P[I[t, 1], 0], P[I[t, 1], 2]
        cx, cz = P[I[t, 2], 0], P[I[t, 2], 2]
        det = (bz - cz) * (ax - cx) + (cx - bx) * (az - cz)
        if abs(det) < 1e-12:
            continue
        j0 = max(0, int((min(ax, min(bx, cx)) - x0) / res) - 1)
        j1 = min(W - 1, int((max(ax, max(bx, cx)) - x0) / res) + 1)
        i0 = max(0, int((min(az, min(bz, cz)) - z0) / res) - 1)
        i1 = min(H - 1, int((max(az, max(bz, cz)) - z0) / res) + 1)
        for i in range(i0, i1 + 1):
            pz = z0 + (i + 0.5) * res
            for j in range(j0, j1 + 1):
                px = x0 + (j + 0.5) * res
                l1 = ((bz - cz) * (px - cx) + (cx - bx) * (pz - cz)) / det
                l2 = ((cz - az) * (px - cx) + (ax - cx) * (pz - cz)) / det
                if l1 >= -1e-9 and l2 >= -1e-9 and 1 - l1 - l2 >= -1e-9:
                    out[i, j] = True
    return out


def points_on_roof_edges(pts, roofs_all, tol=3e-3):
    """Count points lying within tol (3D) of any roof triangle edge."""
    hit = np.zeros(len(pts), bool)
    for P, I in roofs_all:
        lo, hi = P.min(0) - 1, P.max(0) + 1
        cand = np.flatnonzero(~hit & (pts >= lo).all(1) & (pts <= hi).all(1))
        if not len(cand):
            continue
        E = np.concatenate([I[:, [0, 1]], I[:, [1, 2]], I[:, [2, 0]]])
        A, B = P[E[:, 0]], P[E[:, 1]]
        AB = B - A
        L2 = np.maximum((AB ** 2).sum(1), 1e-12)
        emin, emax = np.minimum(A, B) - tol, np.maximum(A, B) + tol
        for q in cand:
            p = pts[q]
            near = np.flatnonzero((p >= emin).all(1) & (p <= emax).all(1))
            if not len(near):
                continue
            t = np.clip(((p - A[near]) * AB[near]).sum(1) / L2[near], 0, 1)
            d = np.linalg.norm(A[near] + t[:, None] * AB[near] - p, axis=1)
            if (d < tol).any():
                hit[q] = True
    return int(hit.sum()), hit


def main():
    total_bytes = sum(p.stat().st_size for p in DATA.rglob("*") if p.is_file())
    check("web/data total size <= 100 MB", total_bytes <= 100e6, f"{total_bytes / 1e6:.1f} MB", hard=False)
    try:
        man = read_manifest(DATA)
    except Exception as e:  # noqa: BLE001
        check("manifest.json parses", False, repr(e))
        return finish()
    check("manifest.json parses", True)
    for k in ("version", "name", "crs", "origin", "bounds", "chunkSize", "chunks", "ground", "solid",
              "minimap", "trees", "water", "places", "attribution"):
        check(f"manifest has '{k}'", k in man)
    check("manifest version/crs/chunkSize", man["version"] == 1 and man["crs"] == "EPSG:25832"
          and man["chunkSize"] == 250)
    o = man["origin"]
    check("origin e/n/h", (o["e"], o["n"], o["h"]) == (681500, 4848875, 45.0), str(o))
    check("origin lon/lat plausible (Florence)", 11.2 < o["lon"] < 11.3 and 43.7 < o["lat"] < 43.8,
          f"{o['lon']}, {o['lat']}")
    b = man["bounds"]
    check("bounds x/z", (b["minX"], b["maxX"], b["minZ"], b["maxZ"]) == (-1000, 1000, -875, 875))
    ids = {(c["ix"], c["iz"]) for c in man["chunks"]}
    check("56 chunks, all ids", len(man["chunks"]) == 56 and ids == {(i, j) for i in range(8) for j in range(7)})
    att = man["attribution"]
    check("attribution mentions OSM, LiDAR, ortho licence note",
          any("OpenStreetMap" in a["label"] for a in att) and any("LiDAR" in a["label"] for a in att)
          and any("licenza" in a["license"].lower() for a in att if "Ortofoto" in a["label"]))
    paths = [c["mesh"] for c in man["chunks"]] + [c["ortho"] for c in man["chunks"]] + \
        [man["ground"]["file"], man["solid"]["file"], man["minimap"]["file"], man["trees"]["file"],
         man["water"], man["places"]]
    missing = [p for p in paths if not (DATA / p).is_file()]
    check("every manifest path exists", not missing, ", ".join(missing[:5]))

    # ---------------- chunks
    roofs_all, walls_all = [], []
    ground_edges = {}
    bad = {"nan": 0, "index": 0, "bounds": 0, "ybounds": 0, "down": 0, "degenerate": 0,
           "wall_normal": 0, "wall_winding": 0, "tri_count": 0, "hdr": 0, "ground_out": 0}
    overshoot = 0.0
    tri_tot = {"ground": 0, "roofs": 0, "walls": 0}
    for c in man["chunks"]:
        try:
            hdr, ms = read_chunk(DATA / c["mesh"])
        except (ContractError, Exception) as e:  # noqa: BLE001
            check(f"{c['id']} parses", False, repr(e))
            continue
        x0, z0 = -1000 + 250 * c["ix"], -875 + 250 * c["iz"]
        ntri = 0
        for name in ("ground", "roofs", "walls"):
            if name not in ms:
                continue
            m = ms[name]
            if m["indexCount"] % 3:
                bad["hdr"] += 1
            if m["vertexCount"] == 0:
                continue
            P = m["position"].astype(np.float64)
            I = m["index"].astype(np.int64).reshape(-1, 3)
            ntri += len(I)
            tri_tot[name] += len(I)
            if not np.isfinite(P).all():
                bad["nan"] += 1
            if I.max() >= m["vertexCount"] or I.min() < 0:
                bad["index"] += 1
                continue
            if P[:, 1].min() < c["minY"] - 1e-3 or P[:, 1].max() > c["maxY"] + 1e-3:
                bad["ybounds"] += 1
            if P[:, 1].min() < b["minY"] - 1e-3 or P[:, 1].max() > b["maxY"] + 1e-3:
                bad["ybounds"] += 1
            cen = P[I].mean(1)
            inside = ((cen[:, 0] >= x0 - 1e-3) & (cen[:, 0] <= x0 + 250 + 1e-3) &
                      (cen[:, 2] >= z0 - 1e-3) & (cen[:, 2] <= z0 + 250 + 1e-3))
            if name != "walls" and not inside.all():
                bad["bounds"] += 1
            ov = max(x0 - P[:, 0].min(), P[:, 0].max() - x0 - 250, z0 - P[:, 2].min(), P[:, 2].max() - z0 - 250, 0)
            overshoot = max(overshoot, ov)
            n = np.cross(P[I[:, 1]] - P[I[:, 0]], P[I[:, 2]] - P[I[:, 0]])
            area = np.linalg.norm(n, axis=1)
            bad["degenerate"] += int((area < 1e-8).sum())
            if name in ("ground", "roofs"):
                bad["down"] += int((n[:, 1] <= 0).sum())
                if name == "ground":
                    if (P[:, 0].min() < x0 - 1e-3 or P[:, 0].max() > x0 + 250 + 1e-3 or
                            P[:, 2].min() < z0 - 1e-3 or P[:, 2].max() > z0 + 250 + 1e-3):
                        bad["ground_out"] += 1
                    for side, sel in (("W", np.isclose(P[:, 0], x0)), ("E", np.isclose(P[:, 0], x0 + 250)),
                                      ("N", np.isclose(P[:, 2], z0)), ("S", np.isclose(P[:, 2], z0 + 250))):
                        ground_edges[(c["ix"], c["iz"], side)] = set(map(tuple, np.round(P[sel], 4)))
                else:
                    roofs_all.append((P, I))
            else:
                N = m["normal"].astype(np.float64)
                nn = np.linalg.norm(N, axis=1)
                # v2: only `plain` (5) faces (arches, soffits, piers) may have non-horizontal normals
                vert = m["attr"][:, 0] != 5
                if (np.abs(N[vert, 1]) > 1e-5).any() or (np.abs(nn - 1) > 1e-3).any():
                    bad["wall_normal"] += 1
                fn = n / np.maximum(area, 1e-12)[:, None]
                agree = (fn * N[I[:, 0]]).sum(1)
                bad["wall_winding"] += int(((agree < 0.99) & (area > 1e-6)).sum())
                walls_all.append((P, I, N, m["uv"], m["attr"]))
        if ntri != c["triangles"]:
            bad["tri_count"] += 1
    check("chunk headers/index ranges", bad["hdr"] == 0 and bad["index"] == 0)
    check("no NaN/Inf positions", bad["nan"] == 0)
    check("y within chunk minY/maxY and manifest bounds", bad["ybounds"] == 0)
    check("ground/roof triangle centroids inside their chunk", bad["bounds"] == 0)
    check("ground vertices inside their chunk", bad["ground_out"] == 0)
    check("vertex overshoot beyond chunk (roofs/walls by centroid)", overshoot < 80,
          f"max {overshoot:.1f} m", hard=False)
    check("ground and roof triangles face up", bad["down"] == 0, f"{bad['down']} facing down")
    check("no degenerate triangles", bad["degenerate"] == 0, f"{bad['degenerate']}", hard=False)
    check("manifest triangle counts match chunks", bad["tri_count"] == 0)
    check("wall normals unit, horizontal except style plain", bad["wall_normal"] == 0)
    check("wall winding agrees with normal (CCW from outside)", bad["wall_winding"] == 0,
          f"{bad['wall_winding']} triangles")
    print("   triangles:", tri_tot, "total", sum(tri_tot.values()))

    # steep faces in roofs (v2: height jumps must be walls, not roof faces)
    cos70 = np.cos(np.radians(70))
    st_n = st_a = all_n = all_a = 0.0
    for P, I in roofs_all:
        n = np.cross(P[I[:, 1]] - P[I[:, 0]], P[I[:, 2]] - P[I[:, 0]])
        a = np.linalg.norm(n, axis=1)
        st = n[:, 1] / np.maximum(a, 1e-12) < cos70
        st_n += st.sum()
        all_n += len(I)
        st_a += a[st].sum() / 2
        all_a += a.sum() / 2
    check("roof faces steeper than 70 deg: share of roof area < 8 %", st_a < 0.08 * all_a,
          f"{st_n / max(all_n, 1) * 100:.1f}% of triangles, {st_a / max(all_a, 1) * 100:.1f}% of area "
          f"({st_a:.0f} of {all_a:.0f} m2)", hard=False)

    # ground border matching
    mism = 0
    pairs = 0
    for ix in range(8):
        for iz in range(7):
            if ix < 7:
                a, bb = ground_edges.get((ix, iz, "E"), set()), ground_edges.get((ix + 1, iz, "W"), set())
                pairs += 1
                mism += len(a ^ bb)
            if iz < 6:
                a, bb = ground_edges.get((ix, iz, "S"), set()), ground_edges.get((ix, iz + 1, "N"), set())
                pairs += 1
                mism += len(a ^ bb)
    check("ground chunk-border vertices identical between neighbours", mism == 0,
          f"{pairs} borders, {mism} unmatched vertices")

    # wall tops on roof edges / walls pointing outward
    roofkey = set()
    for P, I in roofs_all:
        roofkey.update(map(tuple, np.round(P[np.unique(I)], 3)))
    wall_bottoms = set()
    tops = []
    inner_bottoms = []
    for P, I, N, UV, A in walls_all:
        for t in I:
            v = P[t]
            if A[t[0], 0] == 5 and abs(N[t[0], 1]) > 1e-5:
                # non-vertical plain faces (bridge soffits) have no top/bottom pairs; pier faces
                # end on them, so their vertices count as supports
                for a_ in range(3):
                    wall_bottoms.add(tuple(np.round(v[a_], 3)))
                continue
            for a_ in range(3):
                for b_ in range(a_ + 1, 3):
                    if abs(v[a_, 0] - v[b_, 0]) < 1e-4 and abs(v[a_, 2] - v[b_, 2]) < 1e-4:
                        hi, lo = (a_, b_) if v[a_, 1] > v[b_, 1] else (b_, a_)
                        tops.append(tuple(np.round(v[hi], 3)))
                        wall_bottoms.add(tuple(np.round(v[lo], 3)))
                        # internal wall (v2): bottom well above the terrain (uv.y > 0.3)
                        if UV[t[lo], 1] > 0.3 and A[t[0], 0] != 5:
                            inner_bottoms.append(tuple(np.round(v[lo], 3)))
    tops = set(tops)
    on_roof = sum(1 for t in tops if t in roofkey)
    on_wall = sum(1 for t in tops if t not in roofkey and t in wall_bottoms)
    rest = [t for t in tops if t not in roofkey and t not in wall_bottoms]
    # walls subdivided along a roof edge (bridge spandrels over the arches) have tops *on* a roof
    # edge between two roof vertices: accept points within 2 mm of a roof triangle edge
    on_edge, hit = points_on_roof_edges(np.array(rest), roofs_all) if rest else (0, np.zeros(0, bool))
    neither = len(rest) - on_edge
    if neither:
        print("   e.g. tops off the roof:", [tuple(np.round(p, 1)) for p in np.array(rest)[~hit][:6]])
    check("wall tops coincide with roof vertices / roof edges (or stack on a lower wall)",
          neither <= 0.001 * len(tops),
          f"{len(tops)} tops: {on_roof} on roof vertices, {on_edge} on roof edges, {on_wall} stacked, "
          f"{neither} neither")
    ib = set(inner_bottoms)
    ib_ok = sum(1 for t in ib if t in roofkey)
    ib_stack = sum(1 for t in ib if t not in roofkey and t in tops)
    check("internal walls span high roof edge -> low roof edge (bottoms on roof vertices; "
          "bridge spandrels, whose bottoms follow the arch soffit, excluded)",
          len(ib) - ib_ok - ib_stack <= 0.002 * max(len(ib), 1),
          f"{len(ib)} raised bottoms: {ib_ok} on roof, {ib_stack} on another wall top, "
          f"{len(ib) - ib_ok - ib_stack} neither")

    # outward: cell just inside (mid - 0.3 n) covered by roofs, just outside not
    res = 0.25
    W, H = int(2000 / res), int(1750 / res)
    cov = np.zeros((H, W), bool)
    for P, I in roofs_all:
        cov |= cover_raster(P, I, -1000.0, -875.0, res, W, H)
    ins = outs = n_w = n_out = 0
    for P, I, N, UV, A in walls_all:
        q = I
        vertical = np.abs(N[q[:, 0], 1]) < 1e-5
        q = q[vertical]
        v = P[q]
        nrm = N[q[:, 0]]
        mid = v.mean(1)
        outer = UV[q, 1].min(1) <= 0.3       # walls down to the terrain / deck (not internal ones)
        for off, acc in ((-0.3, "in"), (0.3, "out")):
            p = mid + nrm * off
            j = np.clip(((p[:, 0] + 1000) / res).astype(int), 0, W - 1)
            i = np.clip(((p[:, 2] + 875) / res).astype(int), 0, H - 1)
            if acc == "in":
                ins += int(cov[i, j].sum())
            else:
                outs += int((~cov[i, j])[outer].sum())
        n_w += len(q)
        n_out += int(outer.sum())
    check("walls: roof just behind the wall (inward side)", ins >= 0.97 * n_w, f"{ins / max(n_w, 1):.3f}")
    check("outer walls: open space just in front (outward side)", outs >= 0.95 * n_out,
          f"{outs / max(n_out, 1):.3f}", hard=False)
    allA = np.concatenate([w[4] for w in walls_all])
    check("wall attr style ids 0..7", allA[:, 0].max() <= 7)
    print("   wall vertices per style:", dict(zip(
        ["plaster", "stone", "church", "marble", "tower", "plain", "modern", "party"],
        np.bincount(allA[:, 0], minlength=8).tolist())))

    # ---------------- grids
    try:
        g = read_grid(DATA, man, "ground", "<u2")
        s = read_grid(DATA, man, "solid", "u1")
        gy = g.astype(np.float64) * man["ground"]["scale"] + man["ground"]["offset"]
        check("ground.bin 2000x1750 decoded range plausible", g.shape == (1750, 2000) and -20 < gy.min() and gy.max() < 90
              and g.min() > 0 and g.max() < 65535, f"y {gy.min():.2f}..{gy.max():.2f}")
        vals = set(np.unique(s).tolist())
        frac = {k: float((s == k).mean()) for k in (0, 1, 2)}
        check("solid.bin values in {0,1,2}, plausible fractions", vals <= {0, 1, 2} and 0.3 < frac[1] < 0.7
              and 0.03 < frac[2] < 0.15, str({k: round(v, 3) for k, v in frac.items()}))
        wy = json.loads((DATA / man["water"]).read_text(encoding="utf-8"))
        riv = gy[s == 2]
        check("ground under river near a water level", np.median(np.abs(riv - wy["level"])) < 6,
              f"median river y {np.median(riv):.2f}, level {wy['level']}")
        # bridge decks walkable: a sample row across Ponte Vecchio (x=-152)
        col = int(-152 + 1000)
        prof = s[int(250 + 875):int(350 + 875), col]
        check("Ponte Vecchio deck free/blocked, not water", not (prof == 2).all(), f"{np.bincount(prof, minlength=3)}")
    except ContractError as e:
        check("ground/solid grids", False, repr(e))

    # ---------------- trees, water, places, rasters
    try:
        t = read_trees(DATA, man)
        ok = (len(t) == man["trees"]["count"] and np.isfinite(t).all() and (t[:, 3] > 0).all()
              and (t[:, 4] > 0).all() and (t[:, 5] >= 0).all() and (t[:, 5] < 1).all()
              and (np.abs(t[:, 0]) <= 1000).all() and (np.abs(t[:, 2]) <= 875).all())
        check("trees.bin records", ok, f"{len(t)} trees, h {t[:, 3].min():.1f}..{t[:, 3].max():.1f}")
    except ContractError as e:
        check("trees.bin", False, repr(e))
    wy = json.loads((DATA / man["water"]).read_text(encoding="utf-8"))
    ok = np.isfinite(wy["level"]) and all(len(p["outer"]) >= 3 for p in wy["polygons"]) and all(
        abs(x) <= 1000.01 and abs(z) <= 875.01 for p in wy["polygons"] for x, z in p["outer"])
    check("water.json", ok, f"level {wy['level']}, {len(wy['polygons'])} polygons")
    pl = json.loads((DATA / man["places"]).read_text(encoding="utf-8"))
    r1 = [p for p in pl if p["rank"] == 1]
    ok = all(p["kind"] in KINDS and p["rank"] in (1, 2, 3) and all(np.isfinite([p["x"], p["y"], p["z"], p["height"]]))
             for p in pl)
    check("places.json fields", ok, f"{len(pl)} places")
    check("places rank 1 count 10-15", 10 <= len(r1) <= 15, f"{len(r1)}: " + ", ".join(p["name"] for p in r1))
    sizes = set()
    for c in man["chunks"]:
        with Image.open(DATA / c["ortho"]) as im:
            sizes.add((im.size, im.format))
    check("ortho tiles 1280x1280 JPEG", sizes == {((1280, 1280), "JPEG")}, str(sizes))
    with Image.open(DATA / man["minimap"]["file"]) as im:
        check("minimap size", im.size == (man["minimap"]["width"], man["minimap"]["height"]), str(im.size))
    return finish()


def finish():
    hard_fail = [r for r in results if not r[1] and r[3]]
    print(f"\n{len(results)} checks, {len(hard_fail)} hard failures, "
          f"{sum(1 for r in results if not r[1] and not r[3])} warnings")
    with open(ROOT / "data" / "stageB" / "validate_report.json", "w", encoding="utf-8") as f:
        json.dump([{"check": n, "ok": ok, "detail": d, "hard": h} for n, ok, d, h in results], f, indent=1)
    return 1 if hard_fail else 0


if __name__ == "__main__":
    sys.exit(main())
