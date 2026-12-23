"""Stage B / rasters: data/work/ortho.tif -> web/data/ortho/c_{ix}_{iz}.jpg (1280 px, §4.3)
and web/data/minimap.jpg (1600 x 1400). Run from pipeline/."""
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import rasterio
from PIL import Image
from rasterio.enums import Resampling
from rasterio.windows import Window

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import ROOT, WORK, ORTHO_RES, ORTHO_W, ORTHO_H  # noqa: E402

OUT = ROOT / "web" / "data"
NCX, NCZ = 8, 7
CHUNK_PX = int(round(250 / ORTHO_RES))   # 1250 source px per chunk
TILE = 1280
QUALITY = 76
MINIMAP = (1600, 1400)


def one_chunk(args):
    ix, iz = args
    with rasterio.open(WORK / "ortho.tif") as r:
        a = r.read(window=Window(ix * CHUNK_PX, iz * CHUNK_PX, CHUNK_PX, CHUNK_PX))
    img = Image.fromarray(np.moveaxis(a, 0, -1)).resize((TILE, TILE), Image.LANCZOS)
    p = OUT / "ortho" / f"c_{ix}_{iz}.jpg"
    img.save(p, quality=QUALITY, optimize=True, progressive=False)
    return p.stat().st_size


def main():
    t0 = time.time()
    (OUT / "ortho").mkdir(parents=True, exist_ok=True)
    assert ORTHO_W == NCX * CHUNK_PX and ORTHO_H == NCZ * CHUNK_PX
    jobs = [(ix, iz) for ix in range(NCX) for iz in range(NCZ)]
    with ProcessPoolExecutor(max_workers=12) as ex:
        sizes = list(ex.map(one_chunk, jobs))
    with rasterio.open(WORK / "ortho.tif") as r:
        a = r.read(out_shape=(3, MINIMAP[1] * 2, MINIMAP[0] * 2), resampling=Resampling.average)
    img = Image.fromarray(np.moveaxis(a, 0, -1)).resize(MINIMAP, Image.LANCZOS)
    img.save(OUT / "minimap.jpg", quality=85, optimize=True)
    print(f"ortho: {len(sizes)} tiles, {sum(sizes) / 1e6:.1f} MB; minimap "
          f"{(OUT / 'minimap.jpg').stat().st_size / 1e6:.2f} MB; {time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
