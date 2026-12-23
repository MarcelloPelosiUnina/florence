"""Build data/work/ (contract §3) from the cached downloads in data/raw/.

usage: 04_prepare.py [dem] [ortho] [osm] [trees]   (no argument = all; outputs are rebuilt)
Writes a machine-readable log of what was filled/dropped to data/work/prepare_log.json.
"""
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.fill import fillnodata
from rasterio.transform import from_origin
from rasterio.warp import reproject
from scipy import ndimage
from shapely import make_valid, set_precision
from shapely.geometry import (LineString, MultiPolygon, Point, Polygon, box, mapping)
from shapely.ops import polygonize, unary_union

from common import (AOI_E, AOI_N, AOI_S, AOI_W, CRS, DEM_H, DEM_RES, DEM_W, ORTHO_H, ORTHO_RES,
                    ORTHO_W, OSM_OUT, RAW, VEC_MARGIN, WORK, dem_transform, ortho_transform)

LOG_PATH = WORK / "prepare_log.json"


def load_log():
    return json.loads(LOG_PATH.read_text()) if LOG_PATH.exists() else {}


def save_log(log):
    WORK.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(json.dumps(log, indent=1, ensure_ascii=False))


# ---------------------------------------------------------------------------- DEM
def read_asc(path):
    """Parse an ESRI ASCII grid; returns (array, xll_edge, yll_edge, cell, nodata)."""
    with open(path, "rb") as f:
        hdr = {}
        for _ in range(6):
            k, v = f.readline().split()
            hdr[k.decode().upper()] = float(v)
        arr = np.fromstring(f.read().decode("ascii"), dtype=np.float32, sep=" ")
    nc, nr, cs = int(hdr["NCOLS"]), int(hdr["NROWS"]), hdr["CELLSIZE"]
    if "XLLCENTER" in hdr:
        x0, y0 = hdr["XLLCENTER"] - cs / 2, hdr["YLLCENTER"] - cs / 2
    else:
        x0, y0 = hdr["XLLCORNER"], hdr["YLLCORNER"]
    assert arr.size == nc * nr, (path, arr.size, nc, nr)
    return arr.reshape(nr, nc), x0, y0, cs, hdr.get("NODATA_VALUE", -9999.0)


def gap_report(mask, name):
    """Describe connected nodata regions (in AOI metres)."""
    lab, n = ndimage.label(mask)
    out = []
    if n:
        sizes = ndimage.sum(mask, lab, index=np.arange(1, n + 1))
        slices = ndimage.find_objects(lab)
        for i in np.argsort(sizes)[::-1][:8]:
            sl = slices[i]
            r0, r1, c0, c1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
            out.append({"px": int(sizes[i]), "m2": float(sizes[i] * DEM_RES ** 2),
                        "E": [AOI_W + c0 * DEM_RES, AOI_W + c1 * DEM_RES],
                        "N": [AOI_N - r1 * DEM_RES, AOI_N - r0 * DEM_RES]})
    small = int(np.sum(ndimage.sum(mask, lab, index=np.arange(1, n + 1)) < 20)) if n else 0
    print(f"  {name}: {int(mask.sum())} nodata px ({mask.mean() * 100:.3f} %), {n} regions "
          f"({small} smaller than 20 px)")
    for g in out[:5]:
        print(f"    {g['px']} px  E {g['E'][0]:.0f}-{g['E'][1]:.0f}  N {g['N'][0]:.0f}-{g['N'][1]:.0f}")
    return {"nodata_px": int(mask.sum()), "nodata_pct": float(mask.mean() * 100), "regions": n,
            "regions_lt_20px": small, "largest": out}


def build_dem(kind, log):
    tiles = sorted((RAW / "lidar" / kind).glob("*.ASC"))
    assert len(tiles) == 16, f"expected 16 {kind} tiles, got {len(tiles)}; run 01_fetch_lidar.py"
    out = np.full((DEM_H, DEM_W), np.nan, np.float32)
    for p in tiles:
        a, x0, y0, cs, nd = read_asc(p)
        assert cs == DEM_RES and x0 % 1 == 0 and y0 % 1 == 0, (p.name, x0, y0, cs)
        e, n = map(int, p.stem.split("_")[1:3])
        assert (e, n) == (x0, y0), f"{p.name}: header origin {x0},{y0} != name"
        a = np.where(a == nd, np.nan, a)
        top = y0 + a.shape[0] * cs
        # intersection of tile with AOI, in AOI pixel coordinates
        c0 = int(round((max(x0, AOI_W) - AOI_W) / cs))
        c1 = int(round((min(x0 + a.shape[1] * cs, AOI_E) - AOI_W) / cs))
        r0 = int(round((AOI_N - min(top, AOI_N)) / cs))
        r1 = int(round((AOI_N - max(y0, AOI_S)) / cs))
        tc0 = int(round((AOI_W + c0 * cs - x0) / cs))
        tr0 = int(round((top - (AOI_N - r0 * cs)) / cs))
        out[r0:r1, c0:c1] = a[tr0:tr0 + r1 - r0, tc0:tc0 + c1 - c0]
    mask = np.isnan(out)
    rep = gap_report(mask, kind)
    if mask.any():
        filled = fillnodata(np.where(mask, 0, out), mask=(~mask).astype(np.uint8),
                            max_search_distance=1000, smoothing_iterations=0)
        out = filled.astype(np.float32)
        assert not np.isnan(out).any()
    rep["method"] = "rasterio.fill.fillnodata (inverse-distance from gap edges), no smoothing"
    rep["min"], rep["max"] = float(out.min()), float(out.max())
    log[kind] = rep
    path = WORK / f"{kind}.tif"
    with rasterio.open(path, "w", driver="GTiff", width=DEM_W, height=DEM_H, count=1,
                       dtype="float32", crs=CRS, transform=dem_transform(), tiled=True,
                       blockxsize=512, blockysize=512, compress="deflate", predictor=3) as d:
        d.write(out, 1)
        d.update_tags(AREA_OR_POINT="Area", SOURCE="Comune di Firenze LiDAR 2023",
                      FILLED_PX=str(rep["nodata_px"]))
    print(f"  wrote {path.name} {out.shape} range {out.min():.2f}..{out.max():.2f}")
    return out, mask


def do_dem(log):
    print("DEM")
    dsm, dsm_gap = build_dem("dsm", log)
    dtm, dtm_gap = build_dem("dtm", log)
    nd = dsm - dtm
    i = np.unravel_index(np.argmax(nd), nd.shape)
    e, n = AOI_W + (i[1] + .5) * DEM_RES, AOI_N - (i[0] + .5) * DEM_RES
    neg = nd < -0.5
    log["dem_sanity"] = {
        "dtm_p01_p99": [float(np.percentile(dtm, 1)), float(np.percentile(dtm, 99))],
        "dtm_min_max": [float(dtm.min()), float(dtm.max())],
        "ndsm_max": float(nd.max()), "ndsm_max_EN": [e, n],
        "ndsm_lt_-0.5_px": int(neg.sum()),
        "ndsm_lt_-0.5_px_outside_gaps": int((neg & ~dsm_gap & ~dtm_gap).sum()),
    }
    print("  sanity", log["dem_sanity"])


# ---------------------------------------------------------------------------- ortho
def do_ortho(log, level=8):
    print("ORTHO")
    tdir = RAW / "ortho" / f"L{level}"
    g = json.loads((tdir / "grid.json").read_text())
    nr, nc, ts = g["row1"] - g["row0"] + 1, g["col1"] - g["col0"] + 1, g["tile"]
    src = np.zeros((4, nr * ts, nc * ts), np.uint8)
    missing = 0
    for r in range(nr):
        for c in range(nc):
            p = tdir / f"{g['row0'] + r}_{g['col0'] + c}.png"
            if not p.exists():
                missing += 1
                continue
            im = np.asarray(Image.open(p).convert("RGBA"))
            src[:, r * ts:(r + 1) * ts, c * ts:(c + 1) * ts] = im.transpose(2, 0, 1)
    assert missing == 0, f"{missing} tiles missing; run 02_fetch_ortho.py"
    span = ts * g["res"]
    st = from_origin(g["x0"] + g["col0"] * span, g["y0"] - g["row0"] * span, g["res"], g["res"])
    dst = np.zeros((4, ORTHO_H, ORTHO_W), np.uint8)
    for b in range(4):
        reproject(src[b], dst[b], src_transform=st, src_crs="EPSG:3857",
                  dst_transform=ortho_transform(), dst_crs=CRS,
                  resampling=Resampling.cubic if b < 3 else Resampling.nearest)
    del src
    rgb, alpha = dst[:3], dst[3]
    gap = alpha < 255  # transparent = no imagery
    # Pure-white pixels exist (saturated station canopies, checked visually): real data, kept.
    sat = np.all(rgb == 255, axis=0)
    rep = {"level": level, "src_res_3857": g["res"], "tiles": nr * nc,
           "gap_px": int(gap.sum()), "gap_pct": float(gap.mean() * 100),
           "saturated_white_px": int(sat.sum())}
    if gap.any():
        for b in range(3):
            rgb[b] = fillnodata(rgb[b], mask=(~gap).astype(np.uint8), max_search_distance=200)
    print(f"  {rep}")
    log["ortho"] = rep
    path = WORK / "ortho.tif"
    with rasterio.open(path, "w", driver="GTiff", width=ORTHO_W, height=ORTHO_H, count=3,
                       dtype="uint8", crs=CRS, transform=ortho_transform(), photometric="RGB",
                       tiled=True, blockxsize=512, blockysize=512, compress="deflate",
                       predictor=2) as d:
        d.write(rgb)
        d.update_tags(SOURCE=f"Comune di Firenze ortofoto 2017 WMTS level {level}")
    print(f"  wrote {path.name} {rgb.shape}")


# ---------------------------------------------------------------------------- OSM
T4326 = Transformer.from_crs(4326, 25832, always_xy=True)
CLIP = box(AOI_W - VEC_MARGIN, AOI_S - VEC_MARGIN, AOI_E + VEC_MARGIN, AOI_N + VEC_MARGIN)


def proj(geom_list):
    lon = np.array([p["lon"] for p in geom_list])
    lat = np.array([p["lat"] for p in geom_list])
    x, y = T4326.transform(lon, lat)
    return list(zip(x.tolist(), y.tolist()))


def polygonal(g):
    """Keep only the polygonal part of a geometry, as Polygon/MultiPolygon or None."""
    if g is None or g.is_empty:
        return None
    if not g.is_valid:
        g = make_valid(g)
    if g.geom_type in ("Polygon", "MultiPolygon"):
        polys = [g] if g.geom_type == "Polygon" else list(g.geoms)
    else:
        polys = [p for p in getattr(g, "geoms", []) if p.geom_type == "Polygon"]
        polys += [q for p in getattr(g, "geoms", []) if p.geom_type == "MultiPolygon"
                  for q in p.geoms]
    polys = [p for p in polys if p.area > 0.01]
    if not polys:
        return None
    return polys[0] if len(polys) == 1 else MultiPolygon(polys)


def rings(lines):
    return [p for p in polygonize(lines)]


def assemble_relation(el, stats):
    outer, inner = [], []
    for m in el["members"]:
        if m["type"] != "way" or not m.get("geometry"):
            continue
        g = [p for p in m["geometry"] if p is not None]
        if len(g) < 2:
            continue
        ls = LineString(proj(g))
        (inner if m["role"] == "inner" else outer).append(ls)
    if not outer:
        stats["rel_no_outer"] += 1
        return None
    o = rings(unary_union(outer))
    if not o:
        stats["rel_unclosed"] += 1
        return None
    i = rings(unary_union(inner)) if inner else []
    ou = unary_union(o)
    if i:
        iu = unary_union(i)
        islands = [p for p in o if iu.contains(p)]   # outer ring nested inside a hole
        res = ou.difference(iu)
        if islands:
            res = unary_union([res] + islands)
    else:
        res = ou
    return polygonal(res)


def element_geom(el, stats, as_area):
    if el["type"] == "node":
        x, y = T4326.transform(el["lon"], el["lat"])
        return Point(x, y)
    if el["type"] == "way":
        pts = proj(el["geometry"])
        closed = el["nodes"][0] == el["nodes"][-1] and len(pts) >= 4
        if as_area:
            if not closed:
                stats["way_unclosed"] += 1
                return None
            return polygonal(Polygon(pts))
        return LineString(pts)
    if el["type"] == "relation":
        if el["tags"].get("type") != "multipolygon" or not as_area:
            stats["rel_skipped"] += 1
            return None
        return assemble_relation(el, stats)


def clip(g):
    if g is None:
        return None
    if g.geom_type == "Point":
        return g if CLIP.contains(g) else None
    if not g.intersects(CLIP):
        return None
    if not CLIP.contains(g):
        g = g.intersection(CLIP)
    if g.is_empty:
        return None
    if g.geom_type in ("Polygon", "MultiPolygon", "GeometryCollection"):
        g = polygonal(g)
    elif g.geom_type == "GeometryCollection":
        return None
    if g is None:
        return None
    g = set_precision(g, 0.001)  # mm grid; keeps validity
    if g.is_empty:
        return None
    if g.geom_type in ("Polygon", "MultiPolygon"):
        g = polygonal(g)
    return g


def feature(el, g, extra=None):
    props = dict(el.get("tags", {}))
    props["osm_id"] = el["id"]
    props["osm_type"] = el["type"]
    if extra:
        props.update(extra)
    return {"type": "Feature", "geometry": mapping(g), "properties": props}


def write_fc(name, feats):
    OSM_OUT.mkdir(parents=True, exist_ok=True)
    fc = {"type": "FeatureCollection",
          "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::25832"}},
          "features": feats}
    (OSM_OUT / name).write_text(json.dumps(fc, ensure_ascii=False, separators=(",", ":")),
                                encoding="utf-8")


GREEN_LEISURE = {"park", "garden"}
GREEN_LANDUSE = {"grass", "recreation_ground", "forest", "meadow", "village_green", "orchard",
                 "vineyard", "allotments"}
GREEN_NATURAL = {"wood", "scrub", "grassland"}


def is_bridge(t):
    return t.get("bridge", "no") not in ("no",)


def poi_kind(t):
    b, h = t.get("building", ""), t.get("historic", "")
    name = t.get("name", "").lower()
    if t.get("man_made") == "bridge" or name.startswith("ponte "):
        return "bridge"
    if t.get("place") == "square" or t.get("highway") == "pedestrian":
        return "square"
    if t.get("man_made") in ("tower", "campanile") or b == "tower" or h == "tower" \
            or name.startswith(("torre ", "campanile")):
        return "tower"
    if t.get("amenity") == "place_of_worship" or b in ("church", "cathedral", "chapel",
                                                       "basilica") or h == "church":
        return "church"
    if t.get("tourism") in ("museum", "gallery"):
        return "museum"
    if b == "palace" or h == "palace" or name.startswith("palazzo"):
        return "palace"
    if t.get("leisure") in GREEN_LEISURE:
        return "garden"
    if h in ("monument", "memorial") or t.get("tourism") == "artwork":
        return "monument"
    return "other"


def is_poi(t):
    if "name" not in t:
        return False
    return (t.get("amenity") == "place_of_worship"
            or t.get("tourism") in ("museum", "gallery", "attraction", "artwork", "viewpoint")
            or "historic" in t or t.get("place") == "square"
            or (t.get("highway") == "pedestrian" and t.get("area") == "yes")
            or t.get("man_made") in ("tower", "campanile", "bridge")
            or t.get("leisure") in GREEN_LEISURE)


def do_osm(log):
    print("OSM")
    raw = json.loads((RAW / "osm" / "overpass.json").read_text(encoding="utf-8"))
    stats = Counter()
    layers = {k: [] for k in ("buildings", "building_parts", "water", "bridges", "roads",
                              "green", "trees", "pois")}
    area_cache = {}

    def area_geom(el):
        k = (el["type"], el["id"])
        if k not in area_cache:
            area_cache[k] = clip(element_geom(el, stats, True))
        return area_cache[k]

    for el in raw["elements"]:
        t = el.get("tags", {})
        typ = el["type"]
        if typ != "node":
            if t.get("building", "no") != "no":
                g = area_geom(el)
                if g is not None:
                    layers["buildings"].append(feature(el, g))
            if t.get("building:part", "no") != "no":
                g = area_geom(el)
                if g is not None:
                    layers["building_parts"].append(feature(el, g))
            if (t.get("natural") == "water" or t.get("waterway") == "riverbank"
                    or t.get("landuse") in ("reservoir", "basin")):
                g = area_geom(el)
                if g is not None:
                    layers["water"].append(feature(el, g))
            if t.get("man_made") == "bridge":
                g = area_geom(el)
                if g is not None:
                    layers["bridges"].append(feature(el, g))
            if (t.get("leisure") in GREEN_LEISURE or t.get("landuse") in GREEN_LANDUSE
                    or t.get("natural") in GREEN_NATURAL):
                g = area_geom(el)
                if g is not None:
                    layers["green"].append(feature(el, g))
            if typ == "way" and "highway" in t:
                g = clip(element_geom(el, stats, False))
                if g is not None:
                    layers["roads"].append(feature(el, g))
                    if is_bridge(t):
                        layers["bridges"].append(feature(el, g))
        elif t.get("natural") == "tree":
            g = clip(element_geom(el, stats, False))
            if g is not None:
                layers["trees"].append(feature(el, g))
        if is_poi(t):
            if typ == "node":
                g = clip(element_geom(el, stats, False))
                a = 0.0
            else:
                full = element_geom(el, stats, typ == "relation" or el["nodes"][0] == el["nodes"][-1])
                if full is None:
                    continue
                if full.geom_type in ("LineString",):
                    g, a = full.interpolate(0.5, normalized=True), 0.0
                else:
                    c = full.centroid
                    g, a = (c if full.contains(c) else full.representative_point()), full.area
                g = clip(g)
            if g is not None:
                layers["pois"].append(feature(el, g, {"_kind": poi_kind(t),
                                                      "_area_m2": round(a, 1)}))
    counts = {}
    for k, v in layers.items():
        write_fc(f"{k}.geojson", v)
        counts[k] = len(v)
    b = layers["buildings"]
    holes = sum(1 for f in b if any(len(p[1:]) for p in (
        [f["geometry"]["coordinates"]] if f["geometry"]["type"] == "Polygon"
        else f["geometry"]["coordinates"])))
    counts["buildings_with_holes"] = holes
    counts["buildings_from_relations"] = sum(1 for f in b if f["properties"]["osm_type"] == "relation")
    counts["bridges_polygons"] = sum(1 for f in layers["bridges"]
                                     if f["geometry"]["type"] != "LineString")
    counts["bridges_lines"] = counts["bridges"] - counts["bridges_polygons"]
    counts["pois_by_kind"] = dict(Counter(f["properties"]["_kind"] for f in layers["pois"]))
    counts["dropped"] = dict(stats)
    counts["osm_base"] = raw["osm3s"].get("timestamp_osm_base")
    log["osm"] = counts
    print("  ", json.dumps(counts, ensure_ascii=False))


# ---------------------------------------------------------------------------- trees
def do_trees(log):
    print("TREES (Comune)")
    d = json.loads((RAW / "comune" / "alberi_pubblici.json").read_text(encoding="utf-8"))
    crs = (d.get("crs") or {}).get("properties", {}).get("name", "")
    assert "4326" in crs, crs
    feats = []
    for f in d["features"]:
        g = f.get("geometry")
        if not g or g["type"] != "Point":
            continue
        lon, lat = g["coordinates"][:2]
        x, y = T4326.transform(lon, lat)
        if CLIP.contains(Point(x, y)):
            feats.append({"type": "Feature",
                          "geometry": {"type": "Point", "coordinates": [round(x, 3), round(y, 3)]},
                          "properties": f.get("properties", {})})
    fc = {"type": "FeatureCollection",
          "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::25832"}},
          "features": feats}
    (WORK / "trees_comune.geojson").write_text(json.dumps(fc, ensure_ascii=False), encoding="utf-8")
    circ = [f["properties"].get("CIRCONF_CM") for f in feats]
    log["trees_comune"] = {"count": len(feats), "of_total": len(d["features"]),
                           "with_circumference": sum(1 for c in circ if c)}
    print("  ", log["trees_comune"])


if __name__ == "__main__":
    steps = sys.argv[1:] or ["dem", "ortho", "osm", "trees"]
    WORK.mkdir(parents=True, exist_ok=True)
    log = load_log()
    for s in steps:
        {"dem": do_dem, "ortho": do_ortho, "osm": do_osm, "trees": do_trees}[s](log)
        save_log(log)
