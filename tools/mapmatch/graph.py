#!/usr/bin/env python3
"""道路中心線（3D LineString の GeoJSON）から、マッチング用の道路グラフを作る。

- 入力：GeoJSON（CRS84、各頂点に Z = 高さ m）。国土地理院の 3 次元サンプルを想定。
  入力データと、ここで作る派生ファイルは、リポジトリに入れない（AGENTS.md）。
- 投影：データの中心（経緯度の外接矩形の中心）まわりの正距円筒図法。
  x = R cos(lat0) (lon - lon0)、y = R (lat - lat0)、R = 6371008.8 m。
  数 km の範囲なら、距離の誤差は無視できる（仮説ではなく幾何の性質。
  1 km 南北にずれると cos の差で東西の縮尺が約 1.5e-4 ずれる程度）。
- ノード：線の端点を、座標が一致するもの同士でまとめる（1e-8 度に丸めて比較）。
  中間の頂点は節点にしない。
- 出力（--out DIR）：nodes.tsv と links.tsv（タブ区切り、less で読める）。
  links.tsv の geom 列は "x,y,z;x,y,z;..."（局所座標 m、高さ m）。

使い方:
    python3 graph.py ROAD.geojson --out /private/tmp/mapmatch
"""
import argparse
import collections
import heapq
import json
import math
import os
import sys

R_EARTH = 6371008.8

# rnkWidth（幅員の区分）から、代表の幅員（m）を決める。区分の中ほどを取る。
# この値は仮の決め（区分の中央値。実際の幅は分からない）。
RNK_WIDTH_M = {
    "3m未満": 2.5,
    "3m-5.5m未満": 4.25,
    "5.5m-13m未満": 9.0,
    "13m-19.5m未満": 16.0,
    "19.5m以上": 22.0,
}
DEFAULT_WIDTH_M = 4.0


class Link:
    __slots__ = ("id", "u", "v", "pts", "cum", "length", "state", "width",
                 "lvorder", "name", "rdctg", "bbox")

    def __init__(self, lid, u, v, pts, state, width, lvorder, name, rdctg):
        self.id, self.u, self.v, self.pts = lid, u, v, pts
        self.state, self.width, self.lvorder = state, width, lvorder
        self.name, self.rdctg = name, rdctg
        cum = [0.0]
        for (x0, y0, _), (x1, y1, _) in zip(pts, pts[1:]):
            cum.append(cum[-1] + math.hypot(x1 - x0, y1 - y0))
        self.cum = cum
        self.length = cum[-1]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        self.bbox = (min(xs), min(ys), max(xs), max(ys))

    def point_at(self, s):
        """始点（u）から s m の位置の (x, y, z, 向きの単位ベクトル ex, ey)。"""
        s = min(max(s, 0.0), self.length)
        cum, pts = self.cum, self.pts
        i = 0
        while i < len(cum) - 2 and cum[i + 1] < s:
            i += 1
        seg = cum[i + 1] - cum[i]
        t = 0.0 if seg <= 0 else (s - cum[i]) / seg
        (x0, y0, z0), (x1, y1, z1) = pts[i], pts[i + 1]
        ex, ey = (x1 - x0, y1 - y0)
        n = math.hypot(ex, ey) or 1.0
        return (x0 + t * (x1 - x0), y0 + t * (y1 - y0), z0 + t * (z1 - z0),
                ex / n, ey / n)

    def project(self, x, y):
        """点 (x, y) を線に落とす。(距離, 始点からの距離 s, z, ex, ey)。"""
        best = None
        pts, cum = self.pts, self.cum
        for i in range(len(pts) - 1):
            x0, y0, z0 = pts[i]
            x1, y1, z1 = pts[i + 1]
            dx, dy = x1 - x0, y1 - y0
            L2 = dx * dx + dy * dy
            t = 0.0 if L2 <= 0 else ((x - x0) * dx + (y - y0) * dy) / L2
            t = 0.0 if t < 0 else (1.0 if t > 1 else t)
            px, py = x0 + t * dx, y0 + t * dy
            d = math.hypot(x - px, y - py)
            if best is None or d < best[0]:
                n = math.sqrt(L2) or 1.0
                best = (d, cum[i] + t * (cum[i + 1] - cum[i]),
                        z0 + t * (z1 - z0), dx / n, dy / n)
        return best


class Graph:
    def __init__(self, nodes, links, origin):
        self.nodes = nodes          # node id -> (x, y, z)
        self.links = links          # list of Link（id = 添字）
        self.origin = origin        # (lon0, lat0)
        self.adj = collections.defaultdict(list)  # node -> [(link id, other node)]
        for lk in links:
            self.adj[lk.u].append((lk.id, lk.v))
            self.adj[lk.v].append((lk.id, lk.u))
        self._build_grid(50.0)
        self._sp_cache = {}

    # --- 空間索引（一様な格子） ---
    def _build_grid(self, cell):
        self.cell = cell
        self.grid = collections.defaultdict(list)
        for lk in self.links:
            x0, y0, x1, y1 = lk.bbox
            for i in range(int(math.floor(x0 / cell)), int(math.floor(x1 / cell)) + 1):
                for j in range(int(math.floor(y0 / cell)), int(math.floor(y1 / cell)) + 1):
                    self.grid[(i, j)].append(lk.id)

    def near_links(self, x, y, r):
        """(x, y) から r m 以内の線を [(距離, link id, s, z, ex, ey)] で返す（近い順）。"""
        c = self.cell
        ids = set()
        for i in range(int(math.floor((x - r) / c)), int(math.floor((x + r) / c)) + 1):
            for j in range(int(math.floor((y - r) / c)), int(math.floor((y + r) / c)) + 1):
                ids.update(self.grid.get((i, j), ()))
        out = []
        for lid in ids:
            lk = self.links[lid]
            x0, y0, x1, y1 = lk.bbox
            if x < x0 - r or x > x1 + r or y < y0 - r or y > y1 + r:
                continue
            d, s, z, ex, ey = lk.project(x, y)
            if d <= r:
                out.append((d, lid, s, z, ex, ey))
        out.sort()
        return out

    # --- 最短経路（上限つき Dijkstra、結果は覚えておく） ---
    def sp_from(self, src, limit=400.0):
        got = self._sp_cache.get(src)
        if got is not None:
            return got
        dist = {src: 0.0}
        pq = [(0.0, src)]
        while pq:
            d, n = heapq.heappop(pq)
            if d > dist.get(n, math.inf):
                continue
            for lid, m in self.adj[n]:
                nd = d + self.links[lid].length
                if nd <= limit and nd < dist.get(m, math.inf):
                    dist[m] = nd
                    heapq.heappush(pq, (nd, m))
        self._sp_cache[src] = dist
        return dist

    def route_dist(self, la, sa, lb, sb):
        """線 la の位置 sa から、線 lb の位置 sb までの道のり（向きは問わない）。"""
        if la == lb:
            return abs(sa - sb)
        A, B = self.links[la], self.links[lb]
        best = math.inf
        for na, da in ((A.u, sa), (A.v, A.length - sa)):
            dist = self.sp_from(na)
            for nb, db in ((B.u, sb), (B.v, B.length - sb)):
                d = dist.get(nb)
                if d is not None and da + d + db < best:
                    best = da + d + db
        return best

    def link_neighbors(self, lid):
        lk = self.links[lid]
        return {l for n in (lk.u, lk.v) for l, _ in self.adj[n]} - {lid}

    def degree(self, n):
        return len(self.adj[n])


def width_of(props):
    w = props.get("Width")
    if isinstance(w, (int, float)) and w > 0:
        return float(w)
    return RNK_WIDTH_M.get(props.get("rnkWidth"), DEFAULT_WIDTH_M)


def build_from_geojson(path):
    with open(path, encoding="utf-8") as f:
        gj = json.load(f)
    feats = [ft for ft in gj["features"] if ft["geometry"]["type"] == "LineString"]
    lons = [p[0] for ft in feats for p in ft["geometry"]["coordinates"]]
    lats = [p[1] for ft in feats for p in ft["geometry"]["coordinates"]]
    lon0 = (min(lons) + max(lons)) / 2
    lat0 = (min(lats) + max(lats)) / 2
    kx = R_EARTH * math.cos(math.radians(lat0)) * math.pi / 180
    ky = R_EARTH * math.pi / 180

    node_of = {}
    nodes = {}
    links = []
    for ft in feats:
        c = ft["geometry"]["coordinates"]
        pts = [((p[0] - lon0) * kx, (p[1] - lat0) * ky, float(p[2])) for p in c]
        ends = []
        for p, q in ((c[0], pts[0]), (c[-1], pts[-1])):
            key = (round(p[0], 8), round(p[1], 8))
            if key not in node_of:
                node_of[key] = len(node_of)
                nodes[node_of[key]] = q
            ends.append(node_of[key])
        pr = ft["properties"]
        links.append(Link(len(links), ends[0], ends[1], pts,
                          pr.get("state") or "", width_of(pr),
                          int(pr.get("lvOrder") or 0), pr.get("name") or "",
                          pr.get("rdCtg") or ""))
    return Graph(nodes, links, (lon0, lat0))


def components(g):
    seen = {}
    comps = []
    for n in g.nodes:
        if n in seen:
            continue
        stack = [n]
        seen[n] = len(comps)
        size = 0
        while stack:
            a = stack.pop()
            size += 1
            for _, b in g.adj[a]:
                if b not in seen:
                    seen[b] = len(comps)
                    stack.append(b)
        comps.append(size)
    return seen, comps


def crossings(g):
    """節点を共有せずに平面で交わる線の組（立体交差の候補）。

    [(link a, link b, x, y, a の高さ, b の高さ)] を返す。
    """
    out = []
    seen = set()
    for ids in g.grid.values():
        for i in ids:
            for j in ids:
                if i >= j or (i, j) in seen:
                    continue
                seen.add((i, j))
                A, B = g.links[i], g.links[j]
                for (x1, y1, z1), (x2, y2, z2) in zip(A.pts, A.pts[1:]):
                    for (x3, y3, z3), (x4, y4, z4) in zip(B.pts, B.pts[1:]):
                        den = (x2 - x1) * (y4 - y3) - (y2 - y1) * (x4 - x3)
                        if abs(den) < 1e-9:
                            continue
                        t = ((x3 - x1) * (y4 - y3) - (y3 - y1) * (x4 - x3)) / den
                        u = ((x3 - x1) * (y2 - y1) - (y3 - y1) * (x2 - x1)) / den
                        if 1e-6 < t < 1 - 1e-6 and 1e-6 < u < 1 - 1e-6:
                            out.append((i, j, x1 + t * (x2 - x1), y1 + t * (y2 - y1),
                                        z1 + t * (z2 - z1), z3 + u * (z4 - z3)))
    return out


def report(g):
    """連結性などの集計（座標は出さない）。"""
    _, comps = components(g)
    comps_sorted = sorted(comps, reverse=True)
    deg = collections.Counter(g.degree(n) for n in g.nodes)
    xs = [p[0] for p in g.nodes.values()]
    ys = [p[1] for p in g.nodes.values()]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    dangling = [n for n in g.nodes if g.degree(n) == 1]
    near_edge = sum(1 for n in dangling
                    if min(g.nodes[n][0] - x0, x1 - g.nodes[n][0],
                           g.nodes[n][1] - y0, y1 - g.nodes[n][1]) < 30)
    total = sum(lk.length for lk in g.links)
    cr = crossings(g)
    crdz = sorted(abs(c[4] - c[5]) for c in cr)
    cr_note = (f"{len(cr)} (height diff m: min {crdz[0]:.1f}, p50 {crdz[len(crdz) // 2]:.1f}, "
               f"max {crdz[-1]:.1f})" if cr else "0")
    lens = sorted(lk.length for lk in g.links)
    lines = [
        f"links\t{len(g.links)}",
        f"nodes\t{len(g.nodes)}",
        f"total_length_km\t{total / 1000:.2f}",
        f"link_length_m_p50\t{lens[len(lens) // 2]:.1f}",
        f"link_length_m_max\t{lens[-1]:.1f}",
        f"extent_m\t{x1 - x0:.0f} x {y1 - y0:.0f}",
        f"components\t{len(comps)}",
        f"largest_component_nodes\t{comps_sorted[0]}",
        f"component_sizes_top5\t{comps_sorted[:5]}",
        f"node_degree\t{dict(sorted(deg.items()))}",
        f"dangling_ends\t{len(dangling)}",
        f"dangling_within_30m_of_extent_edge\t{near_edge}",
        f"state\t{dict(collections.Counter(lk.state for lk in g.links))}",
        f"lvOrder\t{dict(collections.Counter(lk.lvorder for lk in g.links))}",
        f"crossings_without_node\t{cr_note}",
        f"height_range_m\t{max(p[2] for p in g.nodes.values()) - min(p[2] for p in g.nodes.values()):.1f}",
    ]
    return "\n".join(lines)


def write_tsv(g, outdir):
    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "nodes.tsv"), "w", encoding="utf-8") as f:
        f.write("# origin lon0,lat0 = %.7f,%.7f (equirectangular, m)\n" % g.origin)
        f.write("node\tx\ty\tz\tdegree\n")
        for n, (x, y, z) in sorted(g.nodes.items()):
            f.write(f"{n}\t{x:.2f}\t{y:.2f}\t{z:.2f}\t{g.degree(n)}\n")
    with open(os.path.join(outdir, "links.tsv"), "w", encoding="utf-8") as f:
        f.write("link\tu\tv\tlength\tstate\twidth\tlvOrder\trdCtg\tname\tgeom\n")
        for lk in g.links:
            geom = ";".join(f"{x:.2f},{y:.2f},{z:.2f}" for x, y, z in lk.pts)
            f.write(f"{lk.id}\t{lk.u}\t{lk.v}\t{lk.length:.2f}\t{lk.state}\t"
                    f"{lk.width:g}\t{lk.lvorder}\t{lk.rdctg}\t{lk.name}\t{geom}\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("geojson")
    ap.add_argument("--out", help="nodes.tsv / links.tsv を書くディレクトリ（リポジトリの外に）")
    a = ap.parse_args()
    g = build_from_geojson(a.geojson)
    print(report(g))
    if a.out:
        write_tsv(g, a.out)
        print(f"wrote {a.out}/nodes.tsv, links.tsv", file=sys.stderr)


if __name__ == "__main__":
    main()
