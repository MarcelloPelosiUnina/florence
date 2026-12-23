"""Shared constants and helpers for the Firenze 3D pipeline (see docs/data-contract.md §2-3)."""
import os
import time
from pathlib import Path

import requests

# --- contract §2 -----------------------------------------------------------
CRS = "EPSG:25832"
AOI_W, AOI_E = 680500.0, 682500.0
AOI_S, AOI_N = 4848000.0, 4849750.0
E0, N0, H0 = 681500.0, 4848875.0, 45.0
VEC_MARGIN = 50.0  # GeoJSON clip margin (§3)

# --- contract §3 raster grids ----------------------------------------------
DEM_RES = 0.5
DEM_W, DEM_H = 4000, 3500
ORTHO_RES = 0.2
ORTHO_W, ORTHO_H = 10000, 8750

# --- paths -----------------------------------------------------------------
ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
WORK = ROOT / "data" / "work"
OSM_OUT = WORK / "osm"
PREVIEW = WORK / "preview"

# --- sources ---------------------------------------------------------------
DSM_ZIP = "https://datigis.comune.fi.it/grid/MDS_LIDAR_2023_ASCII.zip"
DTM_ZIP = "https://datigis.comune.fi.it/grid/MDT_LIDAR_2023_ASCII.zip"
WMTS_URL = "https://tms.comune.fi.it/tiles/service/wmts"
WMTS_LAYER = "sfondi:Ortofoto2017_COL_2K_CoFi"
WMTS_TMS = "SPHMERC_3857_CoFi"
TREES_URL = "https://datigis.comune.fi.it/json/alberi_pubblici.json"
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]

UA = "firenze3d-pipeline/1.0"


def session():
    s = requests.Session()
    s.headers["User-Agent"] = UA
    return s


def retry(fn, tries=5, base=2.0, what=""):
    """Call fn() with exponential backoff on any exception."""
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            if i == tries - 1:
                raise
            wait = base * (2 ** i)
            print(f"  retry {i + 1}/{tries - 1} {what}: {e!r}; sleeping {wait:.0f}s")
            time.sleep(wait)


def atomic_write(path, data: bytes):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def dem_transform():
    from rasterio.transform import from_origin
    return from_origin(AOI_W, AOI_N, DEM_RES, DEM_RES)


def ortho_transform():
    from rasterio.transform import from_origin
    return from_origin(AOI_W, AOI_N, ORTHO_RES, ORTHO_RES)
