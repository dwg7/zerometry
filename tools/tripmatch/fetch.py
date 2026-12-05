#!/usr/bin/env python3
"""公開区間を覆う矩形の地図を取る（OSM: Overpass 1 回、bvmap: PMTiles の範囲要求）。

- 矩形は、公開区間の CSV の測位から作り、0.05 度の格子へ外側に丸める。
  サーバーに送るのはこの丸めた矩形（Overpass）か、タイルのバイト範囲（bvmap）だけ。
- 保存先はリポジトリの外。取得の記録は OUT/fetch-log.json。
- すでにあるファイルは取り直さない。

使い方:
    python3 -I fetch.py PUBLIC.csv OUTDIR osm|bvmap
"""
import csv
import gzip
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pmtiles import parse_header, parse_directory, tile_id  # noqa: E402

UA = "zerometry-analysis"
OVERPASS = "https://overpass-api.de/api/interpreter"
BVMAP = "https://cyberjapandata.gsi.go.jp/xyz/optimal_bvmap-v1/optimal_bvmap-v1.pmtiles"
GRID = 0.05
ZOOM = 16
MAX_TILES = 2500


def rounded_bbox(csv_path):
    la, lo = [], []
    with open(csv_path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["gnssFixOK"] == "1" and r["fixType"] in ("2", "3"):
                la.append(float(r["lat"]))
                lo.append(float(r["lon"]))
    down = lambda v: round(math.floor(v / GRID) * GRID, 2)
    up = lambda v: round(math.ceil(v / GRID) * GRID, 2)
    return down(min(la)), down(min(lo)), up(max(la)), up(max(lo))


class Log:
    def __init__(self, outdir):
        self.path = os.path.join(outdir, "fetch-log.json")
        self.data = {}
        if os.path.exists(self.path):
            with open(self.path) as f:
                self.data = json.load(f)

    def save(self, key, value):
        self.data[key] = value
        with open(self.path, "w") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)


def fetch_osm(bbox, outdir, log):
    path = os.path.join(outdir, "osm-highway-railway.json")
    if os.path.exists(path):
        print("osm: already present")
        return
    b = "%.2f,%.2f,%.2f,%.2f" % bbox
    q = f'[out:json][timeout:180];(way["highway"]({b});way["railway"]({b}););out body geom;'
    req = urllib.request.Request(OVERPASS, data=urllib.parse.urlencode({"data": q}).encode(),
                                 headers={"User-Agent": UA})
    prior = log.data.get("osm_failed_requests", 0)
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(req, timeout=240) as r:
                body = r.read(200_000_000)
            break
        except OSError as e:
            print("osm request failed:", getattr(e, "code", type(e).__name__))
            prior += 1
            log.save("osm_failed_requests", prior)
            if attempt == 3:
                raise
            time.sleep(90 * attempt)
    with open(path, "wb") as f:
        f.write(body)
    log.save("osm", dict(url=OVERPASS, query=q, file=os.path.basename(path), bytes=len(body),
                         requests=prior + 1, date=time.strftime("%Y-%m-%d %H:%M %Z"),
                         license="ODbL 1.0", attribution="© OpenStreetMap contributors"))
    print("osm: bytes", len(body))


class Ranger:
    def __init__(self):
        self.requests = 0
        self.bytes = 0

    def get(self, offset, length):
        req = urllib.request.Request(BVMAP, headers={
            "User-Agent": UA, "Range": f"bytes={offset}-{offset + length - 1}"})
        for attempt in range(3):
            self.requests += 1
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    if r.status != 206:      # 全体を返されたら読まずにやめる
                        raise SystemExit(f"range not honoured: HTTP {r.status}")
                    body = r.read(length + 1)
                    self.last_modified = r.headers.get("Last-Modified")
                if len(body) > length:
                    raise SystemExit("too long")
                self.bytes += len(body)
                time.sleep(0.25)
                return body
            except OSError as e:
                if attempt == 2:
                    raise
                print("retry:", type(e).__name__)
                time.sleep(5)


def lonlat_to_tile(lon, lat, z):
    n = 2 ** z
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return int(x), int(y)


def fetch_bvmap(bbox, outdir, log):
    s, w, n, e = bbox
    x0, y0 = lonlat_to_tile(w + 1e-9, n - 1e-9, ZOOM)
    x1, y1 = lonlat_to_tile(e - 1e-9, s + 1e-9, ZOOM)
    tiles = [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]
    print("tiles at z%d: %d" % (ZOOM, len(tiles)))
    if len(tiles) > MAX_TILES:
        raise SystemExit("too many tiles; restrict to grid cells")
    path = os.path.join(outdir, f"bvmap-z{ZOOM}-tiles.bin")
    index_path = os.path.join(outdir, f"bvmap-z{ZOOM}-index.json")
    if os.path.exists(index_path):
        print("bvmap: already present")
        return
    rg = Ranger()
    head = rg.get(0, 16384)
    h = parse_header(head)
    root = parse_directory(head[h["root_offset"]:h["root_offset"] + h["root_length"]],
                           h["internal_compression"])
    meta = rg.get(h["metadata_offset"], h["metadata_length"])
    if h["internal_compression"] == 2:
        meta = gzip.decompress(meta)
    with open(os.path.join(outdir, "bvmap-metadata.json"), "wb") as f:
        f.write(meta)
    leaves = {}

    def lookup(tid, entries, depth=0):
        lo, hi = 0, len(entries) - 1
        while lo <= hi:
            m = (lo + hi) // 2
            if entries[m][0] <= tid:
                lo = m + 1
            else:
                hi = m - 1
        if hi < 0:
            return None
        eid, off, ln, run = entries[hi]
        if run == 0:
            if depth > 3:
                return None
            if off not in leaves:
                leaves[off] = parse_directory(rg.get(h["leaf_offset"] + off, ln),
                                              h["internal_compression"])
            return lookup(tid, leaves[off], depth + 1)
        return (off, ln) if tid < eid + run else None

    found, missing = {}, []
    for x, y in tiles:
        got = lookup(tile_id(ZOOM, x, y), root)
        if got:
            found[(x, y)] = got
        else:
            missing.append((x, y))
    print("found", len(found), "missing", len(missing), "leaf dirs", len(leaves))
    spans = sorted(set(found.values()))
    merged = []                       # 隙間なく続くバイト範囲だけをまとめる
    for off, ln in spans:
        if merged and off == merged[-1][0] + merged[-1][1] and merged[-1][1] + ln <= 4_000_000:
            merged[-1][1] += ln
            merged[-1][2].append((off, ln))
        else:
            merged.append([off, ln, [(off, ln)]])
    print("data requests", len(merged), "data bytes", sum(m[1] for m in merged))
    local = {}
    with open(path, "wb") as f:
        for i, (off, ln, parts) in enumerate(merged):
            body = rg.get(h["data_offset"] + off, ln)
            base = f.tell()
            f.write(body)
            for o, l in parts:
                local[(o, l)] = base + (o - off)
            if i % 100 == 0:
                print(" ", i, "/", len(merged), flush=True)
    index = dict(z=ZOOM, tile_compression=h["tile_compression"],
                 tiles=[[x, y, local[v], v[1]] for (x, y), v in sorted(found.items())],
                 missing=missing)
    with open(index_path, "w") as f:
        json.dump(index, f)
    log.save("bvmap", dict(url=BVMAP, method="HTTP Range（必要なタイルとディレクトリだけ）",
                           zoom=ZOOM, bbox=bbox, tiles_requested=len(tiles),
                           tiles_found=len(found), tiles_missing=len(missing),
                           unique_tile_contents=len(spans), leaf_directories=len(leaves),
                           requests=rg.requests, bytes_received=rg.bytes,
                           files={os.path.basename(p): os.path.getsize(p) for p in
                                  (path, index_path, os.path.join(outdir, "bvmap-metadata.json"))},
                           server_last_modified=rg.last_modified,
                           date=time.strftime("%Y-%m-%d %H:%M %Z"),
                           license="国土地理院コンテンツ利用規約",
                           attribution="国土地理院最適化ベクトルタイル"))
    print("bvmap: requests", rg.requests, "bytes", rg.bytes)


def main():
    csv_path, outdir, what = sys.argv[1:4]
    os.makedirs(outdir, exist_ok=True)
    bbox = rounded_bbox(csv_path)
    print("rounded bbox (S,W,N,E):", bbox)
    log = Log(outdir)
    {"osm": fetch_osm, "bvmap": fetch_bvmap}[what](bbox, outdir, log)


if __name__ == "__main__":
    main()
