#!/usr/bin/env python3
"""OSM（Overpass の JSON）と国土地理院最適化ベクトルタイルから、同じ形のグラフを作る。

グラフと最短経路、空間索引は tools/mapmatch/graph.py のものを使う。
地図データと派生物はリポジトリの外に置く。座標はコードに書かない
（矩形は fetch-log.json から読む）。

OSM  ：way を、2 本以上で共有する節点（節点 ID）で切る。交差は OSM の節点どおり。
bvmap：タイルの範囲 [0, 4096] で線を切り直し、境界の端点どうしをつなぐ。
        同じ lvOrder の線で、端点が別の線の途中に載る所（T 字）と、
        途中の頂点を共有する所は、そこで切って節点にする。
        節点を持たずに交わる線（立体交差など）は、つながない。

単体で実行すると、グラフの集計を出す（座標は出さない）。
    python3 -I maps.py MAPDIR [--out STATS.json]
"""
import collections
import gzip
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "mapmatch"))
from graph import Graph, Link, components, crossings  # noqa: E402
from mvt import decode_lines  # noqa: E402

FOOT_ONLY = {"footway", "path", "steps", "pedestrian", "corridor", "cycleway", "bridleway"}
NOT_ROAD = {"proposed", "construction", "razed", "abandoned", "platform", "elevator",
            "rest_area", "services", "bus_stop", "raceway"}
RAIL_ACTIVE = {"rail", "narrow_gauge", "light_rail", "tram", "subway"}
WIDTH_FIXED = 4.0     # 比較を公平にするため、どちらの地図も幅員は使わず固定
BORDER_TOL = 6        # タイル単位（z16 の 1 単位は北緯 43 度で約 0.11 m）
T_TOL = 2.0


class Proj:
    """矩形の中心まわりの局所座標（WGS84 の曲率半径による正距円筒）。"""

    def __init__(self, bbox):
        s, w, n, e = bbox
        self.bbox = bbox
        self.lat0, self.lon0 = (s + n) / 2, (w + e) / 2
        a, e2 = 6378137.0, 6.69437999014e-3
        q = 1 - e2 * math.sin(math.radians(self.lat0)) ** 2
        self.kx = a / math.sqrt(q) * math.cos(math.radians(self.lat0)) * math.pi / 180
        self.ky = a * (1 - e2) / q ** 1.5 * math.pi / 180
        self.rect = (*self.xy(w, s), *self.xy(e, n))

    def xy(self, lon, lat):
        return (lon - self.lon0) * self.kx, (lat - self.lat0) * self.ky

    def lonlat(self, x, y):
        return self.lon0 + x / self.kx, self.lat0 + y / self.ky

    def inside(self, x, y):
        x0, y0, x1, y1 = self.rect
        return x0 <= x <= x1 and y0 <= y <= y1


def load_proj(mapdir):
    with open(os.path.join(mapdir, "fetch-log.json")) as f:
        return Proj(json.load(f)["bvmap"]["bbox"])


class Net:
    """節点を整えた線の集まり。graph(条件) で部分グラフを作る。"""

    def __init__(self, proj):
        self.proj = proj
        self.nodes = {}       # id -> (x, y)
        self.edges = []       # (u, v, [(x, y)], attrs)
        self.stats = {}

    def graph(self, pred):
        links, attrs, used = [], [], {}
        for u, v, pts, a in self.edges:
            if not pred(a):
                continue
            p3 = [(x, y, 0.0) for x, y in pts]
            links.append(Link(len(links), u, v, p3, a.get("state", ""), WIDTH_FIXED,
                              a.get("lvorder", 0), a.get("name", ""), a.get("cls", "")))
            attrs.append(a)
            for n in (u, v):
                used[n] = (*self.nodes[n], 0.0)
        g = Graph(used, links, (self.proj.lon0, self.proj.lat0))
        g.attrs = attrs
        return g


def walkable(a):
    return a["layer"] == "road" and not a["motorway"]


def drivable(a):
    return a["layer"] == "road" and a["drivable"]


def any_road(a):
    return a["layer"] == "road"


def rail(a):
    return a["layer"] == "rail" and a["active"]


# ---------------------------------------------------------------- OSM
def osm_attrs(t):
    hw, rw = t.get("highway"), t.get("railway")
    base = dict(name=t.get("name", ""), ref=t.get("ref", ""),
                bridge=t.get("bridge", "no") != "no", tunnel=t.get("tunnel", "no") != "no",
                tags=t)
    try:
        base["lvorder"] = int(t.get("layer", 0))
    except ValueError:
        base["lvorder"] = 0
    if hw:
        if hw in NOT_ROAD or t.get("area") == "yes":
            return None
        base.update(layer="road", cls=hw, foot=hw in FOOT_ONLY,
                    motorway=hw.startswith("motorway"),
                    drivable=hw not in FOOT_ONLY and hw != "track")
        return base
    if rw:
        if rw in ("platform", "turntable"):
            return None
        base.update(layer="rail", cls=rw, active=rw in RAIL_ACTIVE, foot=False,
                    motorway=False, drivable=False)
        return base
    return None


def build_osm(mapdir, proj):
    with open(os.path.join(mapdir, "osm-highway-railway.json"), encoding="utf-8") as f:
        data = json.load(f)
    ways = []
    for e in data["elements"]:
        if e.get("type") != "way" or "geometry" not in e:
            continue
        a = osm_attrs(e.get("tags", {}))
        if a and len(e["nodes"]) == len(e["geometry"]) >= 2:
            ways.append((e["nodes"], [proj.xy(p["lon"], p["lat"]) for p in e["geometry"]], a))
    use = collections.Counter()
    for ids, _, _ in ways:
        use.update(set(ids))
    net = Net(proj)
    for ids, pts, a in ways:
        start = 0
        for i in range(1, len(ids)):
            if i == len(ids) - 1 or use[ids[i]] > 1:
                u, v = ids[start], ids[i]
                net.nodes[u], net.nodes[v] = pts[start], pts[i]
                net.edges.append((u, v, pts[start:i + 1], a))
                start = i
    net.stats = dict(ways_used=len(ways), elements=len(data["elements"]),
                     timestamp=data.get("osm3s", {}).get("timestamp_osm_base"))
    return net


# ---------------------------------------------------------------- bvmap
def bv_attrs(layer, a):
    code = a.get("vt_code")
    lv = int(a.get("vt_lvorder", 0) or 0)
    if layer == "RdCL":
        foot = code is not None and 2720 <= code < 2740      # 272x・273x（徒歩の道・階段）
        mw = a.get("vt_rdctg") == "高速自動車国道等"
        return dict(layer="road", cls=str(code), name="", ref="", foot=foot, motorway=mw,
                    drivable=not foot, bridge=code is not None and code % 10 == 3,
                    tunnel=code is not None and code % 10 == 4, lvorder=lv, tags=a)
    st = (a.get("vt_railstate") or "").strip()
    return dict(layer="rail", cls=a.get("vt_rtcode") or "区分なし", name="", ref="",
                foot=False, motorway=False, drivable=False,
                active=a.get("vt_rtcode") != "索道" and st != "運休中",
                bridge=st == "橋・高架", tunnel=st in ("トンネル", "地下"), lvorder=lv, tags=a)


def _clip(p, q, lo, hi):
    t0, t1 = 0.0, 1.0
    dx, dy = q[0] - p[0], q[1] - p[1]
    for pp, qq in ((-dx, p[0] - lo), (dx, hi - p[0]), (-dy, p[1] - lo), (dy, hi - p[1])):
        if pp == 0:
            if qq < 0:
                return None
        else:
            r = qq / pp
            if pp < 0:
                t0 = max(t0, r)
            else:
                t1 = min(t1, r)
    if t0 >= t1:
        return None
    return ((p[0] + t0 * dx, p[1] + t0 * dy), (p[0] + t1 * dx, p[1] + t1 * dy), t1 < 1.0)


def clip_line(line, extent):
    pieces, cur = [], []
    for p, q in zip(line, line[1:]):
        c = _clip(p, q, 0, extent)
        if c is None:
            if len(cur) > 1:
                pieces.append(cur)
            cur = []
            continue
        a, b, left = c
        a = (round(a[0]), round(a[1]))
        b = (round(b[0]), round(b[1]))
        if not cur or cur[-1] != a:
            if len(cur) > 1:
                pieces.append(cur)
            cur = [a]
        if b != cur[-1]:
            cur.append(b)
        if left:
            if len(cur) > 1:
                pieces.append(cur)
            cur = []
    if len(cur) > 1:
        pieces.append(cur)
    return pieces


def _seg_dist(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy), t


def build_bvmap(mapdir, proj):
    with open(os.path.join(mapdir, "bvmap-z16-index.json")) as f:
        idx = json.load(f)
    with open(os.path.join(mapdir, "bvmap-z16-tiles.bin"), "rb") as f:
        blob = f.read()
    z = idx["z"]
    E = 4096
    have = {(x, y) for x, y, _, _ in idx["tiles"]}
    pieces = []                 # (global pts, attrs, tile)
    for tx, ty, off, ln in idx["tiles"]:
        b = blob[off:off + ln]
        if idx["tile_compression"] == 2:
            b = gzip.decompress(b)
        for layer, (extent, feats) in decode_lines(b, ("RdCL", "RailCL")).items():
            if extent != E:
                raise ValueError("unexpected extent")
            for raw, lines in feats:
                a = bv_attrs(layer, raw)
                for line in lines:
                    for pc in clip_line(line, E):
                        pieces.append(([(tx * E + u, ty * E + v) for u, v in pc], a, (tx, ty)))

    # 端点の節点。まず座標の一致、次にタイル境界の端点どうしを許容差つきで。
    parent = {}

    def find(k):
        while parent.setdefault(k, k) != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    ends = collections.defaultdict(list)      # key=(layer, x, y) -> [(piece, tile, lv)]
    for i, (pts, a, tile) in enumerate(pieces):
        for p in (pts[0], pts[-1]):
            ends[(a["layer"], *p)].append((i, tile, a["lvorder"]))
    border = [k for k in ends if k[1] % E == 0 or k[2] % E == 0]
    bgrid = collections.defaultdict(list)
    for k in border:
        bgrid[(k[0], k[1] // 16, k[2] // 16)].append(k)
    bstat = collections.Counter()
    offsets = []
    for k in border:
        tiles = {t for _, t, _ in ends[k]}
        if len(tiles) > 1:
            bstat["exact"] += 1
            continue
        tx, ty = next(iter(tiles))
        nb = []
        if k[1] % E == 0:
            nb.append((tx - 1 if k[1] == tx * E else tx + 1, ty))
        if k[2] % E == 0:
            nb.append((tx, ty - 1 if k[2] == ty * E else ty + 1))
        if not any(t in have for t in nb):
            bstat["outer_edge"] += 1
            continue
        best = None
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for m in bgrid.get((k[0], k[1] // 16 + di, k[2] // 16 + dj), ()):
                    if m == k or {t for _, t, _ in ends[m]} <= tiles:
                        continue
                    if not ({v for _, _, v in ends[m]} & {v for _, _, v in ends[k]}):
                        continue
                    d = math.hypot(m[1] - k[1], m[2] - k[2])
                    if d <= BORDER_TOL and (best is None or d < best[0]):
                        best = (d, m)
        if best:
            parent[find(k)] = find(best[1])
            bstat["tolerant"] += 1
            offsets.append(best[0])
        else:
            bstat["unmatched"] += 1

    # T 字と、共有する途中の頂点
    segs = collections.defaultdict(list)
    for i, (pts, a, _) in enumerate(pieces):
        for j, (p, q) in enumerate(zip(pts, pts[1:])):
            for gx in range(int(min(p[0], q[0]) - T_TOL) // 256, int(max(p[0], q[0]) + T_TOL) // 256 + 1):
                for gy in range(int(min(p[1], q[1]) - T_TOL) // 256, int(max(p[1], q[1]) + T_TOL) // 256 + 1):
                    segs[(a["layer"], gx, gy)].append((i, j))
    cuts = collections.defaultdict(dict)       # piece -> {(j, t): end key}
    tstat = collections.Counter()
    for k, lst in ends.items():
        own = {i for i, _, _ in lst}
        lvs = {v for _, _, v in lst}
        for i, j in segs.get((k[0], k[1] // 256, k[2] // 256), ()):
            if i in own:
                continue
            pts, a, _ = pieces[i]
            d, t = _seg_dist(k[1:], pts[j], pts[j + 1])
            if d > T_TOL:
                continue
            if min(math.dist(k[1:], pts[0]), math.dist(k[1:], pts[-1])) <= T_TOL:
                continue
            if a["lvorder"] not in lvs:
                tstat["t_skipped_other_level"] += 1
                continue
            if t > 1 - 1e-9:
                j, t = j + 1, 0.0
            cuts[i][(j, round(t, 6))] = k
            tstat["t_junction"] += 1
    interior = collections.defaultdict(list)
    for i, (pts, a, _) in enumerate(pieces):
        for j in range(1, len(pts) - 1):
            p = pts[j]
            if p[0] % E and p[1] % E:
                interior[(a["layer"], a["lvorder"], *p)].append((i, j))
    for key, lst in interior.items():
        if len({i for i, _ in lst}) > 1:
            k = (key[0], key[2], key[3])
            for i, j in lst:
                cuts[i][(j, 0.0)] = k
            tstat["shared_interior_vertex"] += 1

    def to_xy(p):
        n = 2 ** z * E
        lon = p[0] / n * 360 - 180
        lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * p[1] / n))))
        return proj.xy(lon, lat)

    net = Net(proj)
    nid = {}

    def node(k):
        r = find(k)
        if r not in nid:
            nid[r] = len(nid)
            net.nodes[nid[r]] = to_xy(r[1:])
        return nid[r]

    for i, (pts, a, _) in enumerate(pieces):
        L = a["layer"]
        cur, u = [pts[0]], node((L, *pts[0]))
        cl = sorted(cuts.get(i, {}).items())
        c = 0
        for j in range(len(pts) - 1):
            while c < len(cl) and cl[c][0][0] == j:
                (_, t), k = cl[c]
                c += 1
                p, q = pts[j], pts[j + 1]
                m = (p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1]))
                if cur[-1] != m:
                    cur.append(m)
                v = node(k)
                if len(cur) > 1:
                    net.edges.append((u, v, [to_xy(s) for s in cur], a))
                    cur, u = [m], v
                else:                       # 長さ 0：節点を同じにする
                    u = v
            if cur[-1] != pts[j + 1]:
                cur.append(pts[j + 1])
        if len(cur) > 1:
            net.edges.append((u, node((L, *pts[-1])), [to_xy(s) for s in cur], a))
    offsets.sort()
    net.stats = dict(tiles=len(idx["tiles"]), pieces=len(pieces), border_end_keys=dict(bstat),
                     border_tolerant_offset_units_max=offsets[-1] if offsets else 0,
                     unit_m=round(360 / (2 ** z * E) * proj.kx, 3), noding=dict(tstat))
    return net


# ---------------------------------------------------------------- 集計
def length_inside(proj, pts):
    return sum(math.dist(p, q) for p, q in zip(pts, pts[1:])
               if proj.inside((p[0] + q[0]) / 2, (p[1] + q[1]) / 2))


def near_dangling(g, proj, radius):
    """行き止まりの端のうち、矩形の中で、別の線（同じ lvOrder）が radius 以内にある数。"""
    x0, y0, x1, y1 = proj.rect
    total = near = 0
    for n, (x, y, _) in g.nodes.items():
        if g.degree(n) != 1 or not (x0 + 50 < x < x1 - 50 and y0 + 50 < y < y1 - 50):
            continue
        total += 1
        lid = g.adj[n][0][0]
        around = g.link_neighbors(lid) | {lid}
        if any(c[1] not in around and g.links[c[1]].lvorder == g.links[lid].lvorder
               for c in g.near_links(x, y, radius)):
            near += 1
    return total, near


def graph_report(net, g):
    proj = net.proj
    seen, comps = components(g)
    comp_len = collections.Counter()
    for lk in g.links:
        comp_len[seen[lk.u]] += length_inside(proj, [p[:2] for p in lk.pts])
    total = sum(comp_len.values())
    cr = [c for c in crossings(g) if proj.inside(c[2], c[3])]
    same = sum(1 for c in cr if g.links[c[0]].lvorder == g.links[c[1]].lvorder
               and not any(g.attrs[i]["bridge"] or g.attrs[i]["tunnel"] for i in c[:2]))
    dt, d1 = near_dangling(g, proj, 1.0)
    _, d5 = near_dangling(g, proj, 5.0)
    return dict(links=len(g.links), nodes=len(g.nodes), length_km=round(total / 1000, 1),
                components=len(comps),
                largest_component_length_pct=round(100 * max(comp_len.values()) / total, 1),
                components_over_1km=sum(1 for v in comp_len.values() if v > 1000),
                dangling_inside=dt, dangling_near_other_1m=d1, dangling_near_other_5m=d5,
                crossings_without_node=len(cr), of_which_same_level_no_bridge_tunnel=same)


def length_table(net):
    c = collections.Counter()
    for _, _, pts, a in net.edges:
        c[(a["layer"], a["cls"])] += length_inside(net.proj, pts)
    return {"%s/%s" % k: round(v / 1000, 2) for k, v in sorted(c.items())}


def load(mapdir):
    proj = load_proj(mapdir)
    return proj, {"osm": build_osm(mapdir, proj), "bvmap": build_bvmap(mapdir, proj)}


def main():
    mapdir = sys.argv[1]
    proj, nets = load(mapdir)
    out = {}
    for name, net in nets.items():
        out[name] = dict(source=net.stats, length_km_by_class=length_table(net),
                         walk=graph_report(net, net.graph(walkable)),
                         drive=graph_report(net, net.graph(drivable)),
                         rail=graph_report(net, net.graph(rail)))
    s = json.dumps(out, ensure_ascii=False, indent=1)
    print(s)
    if "--out" in sys.argv:
        with open(sys.argv[sys.argv.index("--out") + 1], "w") as f:
            f.write(s)


if __name__ == "__main__":
    main()
