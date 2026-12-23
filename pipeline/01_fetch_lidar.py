"""Fetch only the LiDAR DSM/DTM tiles that intersect the AOI from the Comune di Firenze zips.

The zips are ~1 GB each (Deflate64), so we read the central directory with HTTP Range
requests and pull just the compressed bytes of the members we need.
Output: data/raw/lidar/{dsm,dtm}/32_<E>_<N>.ASC   (re-running skips existing tiles)
"""
import io
import struct
import zipfile
import zlib

import inflate64

from common import (AOI_E, AOI_N, AOI_S, AOI_W, DSM_ZIP, DTM_ZIP, RAW, atomic_write, retry,
                    session)

TILE = 500


class HttpFile(io.RawIOBase):
    """Seekable read-only file over HTTP Range requests."""

    def __init__(self, url):
        self.url = url
        self.s = session()
        self.s.headers["Accept-Encoding"] = "identity"
        r = retry(lambda: self._get(0, 0), what="size probe")
        self.size = int(r.headers["Content-Range"].split("/")[-1])
        self.pos = 0
        self.fetched = 0

    def _get(self, a, b):
        r = self.s.get(self.url, headers={"Range": f"bytes={a}-{b}"}, timeout=180)
        r.raise_for_status()
        if r.status_code != 206:
            raise IOError(f"server ignored Range (status {r.status_code})")
        if len(r.content) != b - a + 1:
            raise IOError(f"short read {len(r.content)} != {b - a + 1}")
        return r

    def seekable(self): return True
    def readable(self): return True
    def tell(self): return self.pos

    def seek(self, off, whence=0):
        self.pos = {0: off, 1: self.pos + off, 2: self.size + off}[whence]
        return self.pos

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self.pos
        n = min(n, self.size - self.pos)
        if n <= 0:
            return b""
        a = self.pos
        data = retry(lambda: self._get(a, a + n - 1), what=f"range {a}+{n}").content
        self.pos += len(data)
        self.fetched += len(data)
        return data

    def readinto(self, b):
        d = self.read(len(b))
        b[:len(d)] = d
        return len(d)


def needed_tiles():
    names = []
    e = int(AOI_W // TILE * TILE)
    while e < AOI_E:
        n = int(AOI_S // TILE * TILE)
        while n < AOI_N:
            names.append(f"32_{e}_{n}.ASC")
            n += TILE
        e += TILE
    return names


def fetch(url, outdir):
    outdir.mkdir(parents=True, exist_ok=True)
    want = needed_tiles()
    todo = [n for n in want if not (outdir / n).exists()]
    print(f"{url}: {len(want)} tiles needed, {len(todo)} missing")
    if not todo:
        return 0
    raw = HttpFile(url)
    z = zipfile.ZipFile(io.BufferedReader(raw, buffer_size=1 << 16))
    index = {i.filename.split("/")[-1].upper(): i for i in z.infolist()}
    print(f"  central directory: {len(index)} members, {raw.fetched / 1e6:.2f} MB read")
    for name in todo:
        info = index.get(name.upper())
        if info is None:
            print(f"  WARNING: {name} not in zip (outside LiDAR coverage?)")
            continue
        raw.seek(info.header_offset)
        hdr = raw.read(30)
        assert hdr[:4] == b"PK\x03\x04", "bad local header"
        fnl, exl = struct.unpack("<HH", hdr[26:30])
        raw.seek(info.header_offset + 30 + fnl + exl)
        comp = raw.read(info.compress_size)
        if info.compress_type == 9:
            data = inflate64.Inflater().inflate(comp)
        elif info.compress_type == 8:
            data = zlib.decompress(comp, -15)
        elif info.compress_type == 0:
            data = comp
        else:
            raise ValueError(f"unsupported compression {info.compress_type}")
        assert len(data) == info.file_size, (name, len(data), info.file_size)
        assert zlib.crc32(data) & 0xFFFFFFFF == info.CRC, f"CRC mismatch {name}"
        atomic_write(outdir / name, data)
        print(f"  {name}: {info.compress_size / 1e6:.1f} MB -> {len(data) / 1e6:.1f} MB ok")
    print(f"  total transferred {raw.fetched / 1e6:.1f} MB")
    return raw.fetched


if __name__ == "__main__":
    tot = fetch(DSM_ZIP, RAW / "lidar" / "dsm")
    tot += fetch(DTM_ZIP, RAW / "lidar" / "dtm")
    print(f"done, {tot / 1e6:.1f} MB downloaded this run")
