#!/usr/bin/env python3
"""PMTiles v3 の最小の読み出し（標準ライブラリだけ）。ヘッダ、ディレクトリ、タイル番号。"""
import gzip
import struct

MAX_ENTRIES = 5_000_000


def parse_header(b):
    if b[:7] != b"PMTiles" or b[7] != 3:
        raise ValueError("not PMTiles v3")
    names = ("root_offset", "root_length", "metadata_offset", "metadata_length",
             "leaf_offset", "leaf_length", "data_offset", "data_length")
    h = dict(zip(names, struct.unpack_from("<8Q", b, 8)))
    h["internal_compression"], h["tile_compression"] = b[97], b[98]
    h["tile_type"], h["min_zoom"], h["max_zoom"] = b[99], b[100], b[101]
    return h


def _varint(b, i):
    v = s = 0
    while True:
        c = b[i]
        i += 1
        v |= (c & 0x7F) << s
        if c < 0x80:
            return v, i
        s += 7
        if s > 63:
            raise ValueError("varint too long")


def parse_directory(b, compression):
    """[(tile_id, offset, length, run_length)]"""
    if compression == 2:
        b = gzip.decompress(b)
    elif compression != 1:
        raise ValueError("unsupported compression %d" % compression)
    n, i = _varint(b, 0)
    if n > MAX_ENTRIES:
        raise ValueError("directory too large")
    ids, last = [], 0
    for _ in range(n):
        d, i = _varint(b, i)
        last += d
        ids.append(last)
    runs, lens, offs = [], [], []
    for _ in range(n):
        v, i = _varint(b, i)
        runs.append(v)
    for _ in range(n):
        v, i = _varint(b, i)
        lens.append(v)
    for k in range(n):
        v, i = _varint(b, i)
        offs.append(offs[k - 1] + lens[k - 1] if v == 0 and k > 0 else v - 1)
    return list(zip(ids, offs, lens, runs))


def tile_id(z, x, y):
    """PMTiles のタイル番号（ズームごとの Hilbert 曲線順）。"""
    acc = ((1 << (2 * z)) - 1) // 3
    d, s = 0, 1 << (z - 1) if z else 0
    while s > 0:
        rx = 1 if x & s else 0
        ry = 1 if y & s else 0
        d += s * s * ((3 * rx) ^ ry)
        if ry == 0:
            if rx == 1:
                x, y = s - 1 - x, s - 1 - y
            x, y = y, x
        s >>= 1
    return acc + d
