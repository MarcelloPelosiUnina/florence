"""Fetch Comune di Firenze 2017 colour orthophoto WMTS tiles covering the AOI.

usage: 02_fetch_ortho.py [LEVEL]    (default 8, ~0.216 m ground pixel; 9 is native ~0.108 m)
Output: data/raw/ortho/wmts_caps.xml, data/raw/ortho/L<level>/<row>_<col>.png,
        data/raw/ortho/L<level>/grid.json (matrix geometry + tile range used by 04_prepare)
"""
import io
import json
import sys
import threading
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
from PIL import Image
from pyproj import Transformer

from common import (AOI_E, AOI_N, AOI_S, AOI_W, RAW, WMTS_LAYER, WMTS_TMS, WMTS_URL,
                    atomic_write, retry, session)

MARGIN = 20.0  # m of extra coverage around the AOI so resampling has data at the edge
WORKERS = 4
NS = {"w": "http://www.opengis.net/wmts/1.0", "ows": "http://www.opengis.net/ows/1.1"}


def get_caps(outdir):
    p = outdir / "wmts_caps.xml"
    if not p.exists():
        s = session()
        def go():
            r = s.get(WMTS_URL, params={"SERVICE": "WMTS", "REQUEST": "GetCapabilities",
                                        "VERSION": "1.0.0"}, timeout=300)
            r.raise_for_status()
            return r.content
        atomic_write(p, retry(go, what="GetCapabilities"))
    return p


def matrix(caps_path, level):
    root = ET.parse(caps_path).getroot()
    contents = root.find("w:Contents", NS)
    # check the layer really offers this tile matrix set
    layers = [l for l in contents.findall("w:Layer", NS)
              if l.findtext("ows:Identifier", namespaces=NS) == WMTS_LAYER]
    assert layers, f"layer {WMTS_LAYER} not in capabilities"
    links = [t.text for t in layers[0].iter("{%s}TileMatrixSet" % NS["w"])]
    assert WMTS_TMS in links, links
    for tms in contents.findall("w:TileMatrixSet", NS):
        if tms.findtext("ows:Identifier", namespaces=NS) != WMTS_TMS:
            continue
        for tm in tms.findall("w:TileMatrix", NS):
            if tm.findtext("ows:Identifier", namespaces=NS) == f"{WMTS_TMS}:{level}":
                x0, y0 = map(float, tm.findtext("w:TopLeftCorner", namespaces=NS).split())
                return {
                    "level": level,
                    "identifier": f"{WMTS_TMS}:{level}",
                    "res": float(tm.findtext("w:ScaleDenominator", namespaces=NS)) * 0.00028,
                    "x0": x0, "y0": y0,
                    "tile": int(tm.findtext("w:TileWidth", namespaces=NS)),
                    "matrix_w": int(tm.findtext("w:MatrixWidth", namespaces=NS)),
                    "matrix_h": int(tm.findtext("w:MatrixHeight", namespaces=NS)),
                }
    raise KeyError(f"tile matrix {level} not found")


def aoi_3857():
    t = Transformer.from_crs(25832, 3857, always_xy=True)
    es = np.linspace(AOI_W - MARGIN, AOI_E + MARGIN, 50)
    ns = np.linspace(AOI_S - MARGIN, AOI_N + MARGIN, 50)
    E = np.concatenate([es, es, np.full(50, es[0]), np.full(50, es[-1])])
    N = np.concatenate([np.full(50, ns[0]), np.full(50, ns[-1]), ns, ns])
    x, y = t.transform(E, N)
    return x.min(), y.min(), x.max(), y.max()


_local = threading.local()


def fetch_tile(m, row, col, path):
    if path.exists():
        return 0, "cached"
    if not hasattr(_local, "s"):
        _local.s = session()
    params = {"SERVICE": "WMTS", "REQUEST": "GetTile", "VERSION": "1.0.0", "LAYER": WMTS_LAYER,
              "STYLE": "", "TILEMATRIXSET": WMTS_TMS, "TILEMATRIX": m["identifier"],
              "TILEROW": row, "TILECOL": col, "FORMAT": "image/png"}

    def go():
        r = _local.s.get(WMTS_URL, params=params, timeout=60)
        r.raise_for_status()
        if not r.headers.get("Content-Type", "").startswith("image/"):
            raise IOError(f"not an image: {r.headers.get('Content-Type')} {r.text[:120]!r}")
        im = Image.open(io.BytesIO(r.content))
        im.load()
        if im.size != (m["tile"], m["tile"]):
            raise IOError(f"unexpected tile size {im.size}")
        return r.content
    data = retry(go, what=f"tile {row},{col}")
    atomic_write(path, data)
    return len(data), "new"


def main():
    level = int(sys.argv[1]) if len(sys.argv) > 1 else 8
    base = RAW / "ortho"
    base.mkdir(parents=True, exist_ok=True)
    m = matrix(get_caps(base), level)
    xmin, ymin, xmax, ymax = aoi_3857()
    span = m["tile"] * m["res"]
    c0, c1 = int((xmin - m["x0"]) // span), int((xmax - m["x0"]) // span)
    r0, r1 = int((m["y0"] - ymax) // span), int((m["y0"] - ymin) // span)
    assert 0 <= c0 <= c1 < m["matrix_w"] and 0 <= r0 <= r1 < m["matrix_h"]
    m.update(col0=c0, col1=c1, row0=r0, row1=r1)
    outdir = base / f"L{level}"
    outdir.mkdir(exist_ok=True)
    (outdir / "grid.json").write_text(json.dumps(m, indent=1))
    jobs = [(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)]
    print(f"level {level}: res {m['res']:.5f} m (3857), tiles rows {r0}-{r1} cols {c0}-{c1} "
          f"= {len(jobs)} tiles")
    tot = new = 0
    with ThreadPoolExecutor(WORKERS) as ex:
        futs = {ex.submit(fetch_tile, m, r, c, outdir / f"{r}_{c}.png"): (r, c) for r, c in jobs}
        for i, f in enumerate(as_completed(futs), 1):
            n, st = f.result()
            tot += n
            new += st == "new"
            if i % 100 == 0 or i == len(jobs):
                print(f"  {i}/{len(jobs)}  new {new}  {tot / 1e6:.1f} MB")
    print(f"done: {new} tiles downloaded, {tot / 1e6:.1f} MB this run")


if __name__ == "__main__":
    main()
