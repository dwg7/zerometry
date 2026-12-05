#!/usr/bin/env python3
"""Mapbox Vector Tile の線の最小の読み出し（標準ライブラリだけ）。

タイルは信頼しないデータとして扱う（長さを確かめ、値は数と文字列だけを取る）。
"""
import struct

MAX_COMMANDS = 2_000_000


def _varint(b, i):
    v = s = 0
    while True:
        c = b[i]
        i += 1
        v |= (c & 0x7F) << s
        if c < 0x80:
            return v, i
        s += 7
        if s > 70:
            raise ValueError("varint too long")


def _fields(b):
    i, n = 0, len(b)
    while i < n:
        key, i = _varint(b, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 2:
            ln, i = _varint(b, i)
            if i + ln > n:
                raise ValueError("truncated")
            v, i = b[i:i + ln], i + ln
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        else:
            raise ValueError("wire type %d" % wt)
        yield num, wt, v


def _value(b):
    for num, wt, v in _fields(b):
        if num == 1:
            return v.decode("utf-8", "replace")
        if num == 2:
            return struct.unpack("<f", v)[0]
        if num == 3:
            return struct.unpack("<d", v)[0]
        if num in (4, 5):
            return v - (1 << 64) if num == 4 and v >= (1 << 63) else v
        if num == 6:
            return (v >> 1) ^ -(v & 1)
        if num == 7:
            return bool(v)
    return None


def _packed(b):
    i, out = 0, []
    while i < len(b):
        v, i = _varint(b, i)
        out.append(v)
    return out


def _lines(cmds):
    x = y = 0
    i, lines, cur = 0, [], None
    while i < len(cmds):
        cid, count = cmds[i] & 7, cmds[i] >> 3
        i += 1
        if cid not in (1, 2) or count > MAX_COMMANDS:
            raise ValueError("unexpected command")
        for _ in range(count):
            dx, dy = cmds[i], cmds[i + 1]
            i += 2
            x += (dx >> 1) ^ -(dx & 1)
            y += (dy >> 1) ^ -(dy & 1)
            if cid == 1:
                cur = [(x, y)]
                lines.append(cur)
            else:
                cur.append((x, y))
    return [ln for ln in lines if len(ln) >= 2]


def decode_lines(data, wanted):
    """{layer: (extent, [(attrs, [line, ...])])}（線の地物だけ）。"""
    out = {}
    for num, _, layer in _fields(data):
        if num != 3:
            continue
        name, extent, keys, values, feats = None, 4096, [], [], []
        for n2, _, v in _fields(layer):
            if n2 == 1:
                name = v.decode("utf-8", "replace")
            elif n2 == 2:
                feats.append(v)
            elif n2 == 3:
                keys.append(v.decode("utf-8", "replace"))
            elif n2 == 4:
                values.append(_value(v))
            elif n2 == 5:
                extent = v
        if name not in wanted:
            continue
        got = []
        for f in feats:
            tags, gtype, geom = [], 0, []
            for n3, _, v in _fields(f):
                if n3 == 2:
                    tags = _packed(v)
                elif n3 == 3:
                    gtype = v
                elif n3 == 4:
                    geom = _packed(v)
            if gtype != 2:
                continue
            attrs = {keys[tags[k]]: values[tags[k + 1]] for k in range(0, len(tags) - 1, 2)}
            got.append((attrs, _lines(geom)))
        out[name] = (extent, got)
    return out
