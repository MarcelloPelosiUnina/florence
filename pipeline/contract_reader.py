"""Independent readers for web/data/ written from docs/data-contract.md §4 (not from the writer).

Used by 13_validate.py and 14_render_previews.py.
"""
import json
import struct
from pathlib import Path

import numpy as np

MAGIC = 0x44334946
TYPES = {"f32": ("<f4", 4), "u32": ("<u4", 4), "u16": ("<u2", 2), "u8": ("u1", 1)}


class ContractError(Exception):
    pass


def read_chunk(path):
    """Return (header_dict, meshes) with meshes[name] = dict(index=..., position=..., ...)."""
    raw = Path(path).read_bytes()
    if len(raw) < 8:
        raise ContractError(f"{path}: too short")
    magic, jlen = struct.unpack_from("<II", raw, 0)
    if magic != MAGIC:
        raise ContractError(f"{path}: bad magic {magic:#x}")
    if jlen % 4:
        raise ContractError(f"{path}: jsonBytes {jlen} not a multiple of 4")
    js = raw[8:8 + jlen].decode("utf-8")
    header = json.loads(js)
    payload = memoryview(raw)[8 + jlen:]
    meshes = {}
    for name, m in header.get("meshes", {}).items():
        vc, ic = int(m["vertexCount"]), int(m["indexCount"])
        out = {"vertexCount": vc, "indexCount": ic}

        def take(desc, count, size):
            dt, w = TYPES[desc["type"]]
            off = int(desc["offset"])
            if off % 4:
                raise ContractError(f"{path}:{name}: offset {off} not multiple of 4")
            nbytes = count * size * w
            if off + nbytes > len(payload):
                raise ContractError(f"{path}:{name}: attribute beyond payload ({off}+{nbytes}>{len(payload)})")
            a = np.frombuffer(payload[off:off + nbytes], dtype=dt)
            return a.reshape(count, size) if size > 1 else a

        out["index"] = take(m["index"], ic, 1)
        for an, ad in m.get("attributes", {}).items():
            out[an] = take(ad, vc, int(ad["size"]))
        meshes[name] = out
    return header, meshes


def read_manifest(root):
    with open(Path(root) / "manifest.json", encoding="utf-8") as f:
        return json.load(f)


def read_grid(root, man, key, dtype):
    g = man[key]
    a = np.fromfile(Path(root) / g["file"], dtype=dtype)
    if a.size != g["width"] * g["height"]:
        raise ContractError(f"{key}: {a.size} values, expected {g['width']}x{g['height']}")
    return a.reshape(g["height"], g["width"])


def read_trees(root, man):
    a = np.fromfile(Path(root) / man["trees"]["file"], dtype="<f4")
    if a.size % 6:
        raise ContractError("trees.bin size not a multiple of 6 floats")
    return a.reshape(-1, 6)
