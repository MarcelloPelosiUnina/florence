"""Fetch OSM data (Overpass) and the Comune tree census for the AOI.

Output: data/raw/osm/overpass.json, data/raw/comune/alberi_pubblici.json
(re-running skips existing files; delete them to refresh)
"""
import json

from pyproj import Transformer

from common import (AOI_E, AOI_N, AOI_S, AOI_W, OVERPASS_URLS, RAW, TREES_URL, atomic_write,
                    retry, session)

QUERY_MARGIN = 300.0  # m; generous, the clip to AOI+50 m happens in 04_prepare


def bbox_4326(margin):
    t = Transformer.from_crs(25832, 4326, always_xy=True)
    pts = [t.transform(e, n) for e in (AOI_W - margin, AOI_E + margin)
           for n in (AOI_S - margin, AOI_N + margin)]
    lons, lats = zip(*pts)
    return min(lats), min(lons), max(lats), max(lons)


def query():
    s, w, n, e = bbox_4326(QUERY_MARGIN)
    poi_keys = [
        'nwr[name][amenity=place_of_worship]',
        'nwr[name][tourism~"^(museum|gallery|attraction|artwork|viewpoint)$"]',
        'nwr[name][historic]',
        'nwr[name][place=square]',
        'nwr[name][highway=pedestrian]',
        'nwr[name][man_made~"^(tower|campanile|bridge)$"]',
        'nwr[name][leisure~"^(park|garden)$"]',
    ]
    parts = [
        'nwr[building]', 'nwr["building:part"]',
        'nwr[natural=water]', 'nwr[waterway=riverbank]', 'nwr[landuse~"^(reservoir|basin)$"]',
        'nwr[man_made=bridge]', 'way[highway]',
        'nwr[leisure~"^(park|garden)$"]',
        'nwr[landuse~"^(grass|recreation_ground|forest|meadow|village_green|orchard|vineyard|allotments)$"]',
        'nwr[natural~"^(wood|scrub|grassland)$"]',
        'node[natural=tree]',
    ] + poi_keys
    body = "\n".join(f"  {p};" for p in parts)
    return f"[out:json][timeout:600][maxsize:1073741824][bbox:{s:.6f},{w:.6f},{n:.6f},{e:.6f}];\n(\n{body}\n);\nout geom;"


def fetch_overpass(path):
    if path.exists():
        print(f"{path.name}: cached")
        return
    q = query()
    print(q)
    s = session()
    last = None
    for url in OVERPASS_URLS:
        def go():
            r = s.post(url, data={"data": q}, timeout=900)
            r.raise_for_status()
            d = r.json()
            if "remark" in d and "error" in d["remark"].lower():
                raise IOError(d["remark"])
            return r.content, d
        try:
            content, d = retry(go, tries=3, base=15, what=url)
        except Exception as ex:  # noqa: BLE001
            last = ex
            print(f"  {url} failed: {ex!r}")
            continue
        atomic_write(path, content)
        print(f"{path.name}: {len(content) / 1e6:.1f} MB, {len(d['elements'])} elements, "
              f"osm base {d['osm3s'].get('timestamp_osm_base')}, from {url}")
        return
    raise last


def fetch_trees(path):
    if path.exists():
        print(f"{path.name}: cached")
        return
    s = session()
    def go():
        r = s.get(TREES_URL, timeout=600)
        r.raise_for_status()
        json.loads(r.content)  # must parse
        return r.content
    data = retry(go, what="alberi")
    atomic_write(path, data)
    print(f"{path.name}: {len(data) / 1e6:.1f} MB")


if __name__ == "__main__":
    fetch_overpass(RAW / "osm" / "overpass.json")
    fetch_trees(RAW / "comune" / "alberi_pubblici.json")
