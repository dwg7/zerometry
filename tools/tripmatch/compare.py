#!/usr/bin/env python3
"""OSM と bvmap を、公開区間のまわりで比べる（真値はない。2 つの地図と軌跡の食い違いを測る）。

使い方:
    python3 -I compare.py MAPDIR PUBLIC.csv SEGMENTS.json OUTDIR FIGDIR
OUTDIR（リポジトリの外、match.json と speed.json がある所）に compare.json、
FIGDIR に座標を含まない SVG を書く。画面には集計だけ出す。
"""
import collections
import gzip
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "mapmatch"))
import maps  # noqa: E402
import mvt  # noqa: E402
import svg  # noqa: E402
import trip  # noqa: E402
from match import pct  # noqa: E402
from matchers import Greedy  # noqa: E402
from speed import Path  # noqa: E402

NAMES = ("osm", "bvmap")


def nearest(g, x, y, r=200.0):
    c = g.near_links(x, y, r)
    return (c[0][0], c[0][1]) if c else (r, None)


def med(v):
    return round(statistics.median(v), 2) if v else None


def share(v, ths):
    return {str(t): round(100 * sum(1 for x in v if x <= t) / len(v), 1) for t in ths}


def sample(proj, pts, step=5.0):
    """折れ線を step m ごとに。(x, y, nx, ny)（n は線の単位法線）。矩形の中だけ。"""
    left = step / 2
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        L = math.hypot(x1 - x0, y1 - y0)
        if L == 0:
            continue
        while left <= L:
            x, y = x0 + (x1 - x0) * left / L, y0 + (y1 - y0) * left / L
            if proj.inside(x, y):
                yield x, y, -(y1 - y0) / L, (x1 - x0) / L
            left += step
        left -= L


def map_to_map(proj, lines, g):
    d = [nearest(g, x, y, 60.0)[0] for ln in lines for x, y, _, _ in sample(proj, ln)]
    if not d:
        return None
    close = [x for x in d if x <= 10]
    return dict(samples=len(d), km=round(len(d) * 5 / 1000, 1), within=share(d, (2, 5, 10, 20)),
                p50_of_within10=med(close))


def shift(samples, other):
    """線どうしの平行移動の推定（法線方向の差の最小二乗）。(東, 北, 使った点数)。"""
    a = b = c = u = v = 0.0
    n = 0
    for x, y, nx, ny in samples:
        d, lid = nearest(other, x, y, 8.0)
        if lid is None:
            continue
        _, s, _, _, _ = other.links[lid].project(x, y)
        px, py = other.links[lid].point_at(s)[:2]
        e = (px - x) * nx + (py - y) * ny
        a += nx * nx
        b += nx * ny
        c += ny * ny
        u += nx * e
        v += ny * e
        n += 1
    det = a * c - b * b
    return (round((c * u - b * v) / det, 2), round((a * v - b * u) / det, 2), n) if det > 0 else None


def runs(flags, gap=3, least=10):
    out, cur = [], None
    for i, f in enumerate(flags):
        if f:
            if cur and i - cur[1] <= gap:
                cur[1] = i
            else:
                cur = [i, i]
                out.append(cur)
    return [(a, b) for a, b in out if b - a + 1 >= least]


def main():
    mapdir, csv_path, seg_path, outdir, figdir = sys.argv[1:6]
    proj, nets = maps.load(mapdir)
    rows = trip.read_csv(csv_path, proj)
    line_parts, all_parts = trip.parts(seg_path)
    M = json.load(open(os.path.join(outdir, "match.json")))
    G = {m: dict(walk=n.graph(maps.walkable), bus=n.graph(maps.drivable), road=n.graph(maps.any_road),
                 foot=n.graph(lambda a: a["layer"] == "road" and a["foot"]),
                 rail=n.graph(maps.rail)) for m, n in nets.items()}
    out = {}
    by_t = {r["t"]: r for r in rows}

    def window(t0, t1, maxh=None):
        return [r for r in rows if t0 <= r["t"] <= t1 and r["ok"] and (maxh is None or r["hacc"] <= maxh)]

    # 1) 測位からいちばん近い線まで（合わせる前の素の距離）
    dist = out["fix_to_nearest"] = {}
    for name, kind, t0, t1 in line_parts:
        w = window(t0, t1, 5.0)
        e = dist[name] = dict(epochs_hacc5=len(w), all_usable=len(window(t0, t1)))
        for m in NAMES:
            d = [nearest(G[m][kind], r["x"], r["y"])[0] for r in w]
            if d:
                e[m] = dict(p50=round(pct(d, 50), 1), p95=round(pct(d, 95), 1), within=share(d, (5, 10, 15)))

    # 2) 地図どうし（矩形の全体）
    mm = out["map_to_map"] = {}
    for label, pred in (("drive", maps.drivable), ("foot", lambda a: a["layer"] == "road" and a["foot"]),
                        ("rail", maps.rail)):
        for a, b in (("osm", "bvmap"), ("bvmap", "osm")):
            lines = [pts for _, _, pts, at in nets[a].edges if pred(at)]
            mm[f"{label}: {a} -> {b}"] = map_to_map(proj, lines, G[b]["rail" if label == "rail" else "road"])
    sm = [s for _, _, pts, at in nets["osm"].edges if maps.drivable(at) for s in sample(proj, pts, 10.0)]
    out["shift_osm_to_bvmap_drive_all"] = shift(sm, G["bvmap"]["bus"])

    # 2b) 2 つの地図は独立か：OSM の source タグと、線の重なり。データの大きさ
    src, near = collections.Counter(), collections.defaultdict(list)
    for _, _, pts, a in nets["osm"].edges:
        if a["layer"] != "road":
            continue
        v = a["tags"].get("source", "").lower()
        c = ("なし" if not v else "国土地理院系" if "gsi" in v or "地理院" in v else
             "YahooJapan/ALPSMAP" if "alps" in v or "yahoo" in v else
             "Bing" if "bing" in v else "その他")
        src[c] += maps.length_inside(proj, pts)
        near[c] += [nearest(G["bvmap"]["road"], x, y, 30.0)[0] for x, y, _, _ in sample(proj, pts, 20.0)]
    out["osm_source_vs_bvmap"] = {
        c: dict(km=round(src[c] / 1000, 1), within1m=round(100 * sum(x < 1 for x in v) / len(v), 1),
                within10m=round(100 * sum(x < 10 for x in v) / len(v), 1))
        for c, v in near.items()}
    raw = open(os.path.join(mapdir, "osm-highway-railway.json"), "rb").read()
    with open(os.path.join(mapdir, "bvmap-z16-index.json")) as f:
        idx = json.load(f)
    blob = open(os.path.join(mapdir, "bvmap-z16-tiles.bin"), "rb").read()
    total, per = 0, collections.Counter()
    for _, _, off, ln in idx["tiles"]:
        b = gzip.decompress(blob[off:off + ln])
        total += len(b)
        for _, _, layer in mvt._fields(b):
            nm = next(v for n, _, v in mvt._fields(layer) if n == 1).decode()
            per[nm] += len(layer)
    out["bytes"] = dict(osm_json=len(raw), osm_json_gzip=len(gzip.compress(raw)), bvmap_tiles_gzip=len(blob),
                        bvmap_tiles_raw=total, bvmap_RdCL_RailCL_raw=per["RdCL"] + per["RailCL"],
                        edges={m: len(n.edges) for m, n in nets.items()},
                        vertices={m: sum(len(e[2]) for e in n.edges) for m, n in nets.items()})

    # 3) バスの経路どうし
    route = out["bus_route"] = {}
    for p in M["parts"]:
        if p["kind"] != "bus":
            continue
        paths = {m: [[(x, y) for x, y, _ in ln] for ln in p["maps"][m]["lines"]] for m in NAMES}
        e = route[p["name"]] = {}
        for a, b in (("osm", "bvmap"), ("bvmap", "osm")):
            P = Path(p["maps"][b]["lines"])
            S = [s for ln in paths[a] for s in sample(proj, ln)]
            d = [P.project(x, y)[0] for x, y, _, _ in S]
            e[f"{a} -> {b}"] = dict(within=share(d, (1, 2, 5, 10, 20)), p50=med(d), max=round(max(d)))
        S = [s for ln in paths["osm"] for s in sample(proj, ln, 10.0)]
        e["shift_osm_to_bvmap"] = shift(S, G["bvmap"]["bus"])
        # 属性（経路の長さに対する割合）
        for m in NAMES:
            g = G[m]["bus"]
            tot = 0.0
            has = collections.Counter()
            for ln in p["maps"][m]["lines"]:
                for (x0, y0, _), (x1, y1, lid) in zip(ln, ln[1:]):
                    L = math.hypot(x1 - x0, y1 - y0)
                    a = g.attrs[lid]
                    tot += L
                    t = a["tags"]
                    if m == "osm":
                        for k in ("name", "ref", "width", "yh:WIDTH", "yh:WIDTH_RANK", "lanes", "maxspeed",
                                  "surface", "ele", "oneway"):
                            if k in t:
                                has[k] += L
                        has["highway=" + a["cls"]] += L
                    else:
                        for k in ("vt_rdctg", "vt_rnkwidth"):
                            has["%s=%s" % (k, t.get(k))] += L
                        has["code=" + a["cls"]] += L
                    if a["bridge"]:
                        has["bridge"] += L
                    if a["tunnel"]:
                        has["tunnel"] += L
            e["attrs_" + m] = {k: round(100 * v / tot, 1) for k, v in has.most_common()}

    # 4) 進行方向に対する左右のずれ（左が正）。往復を同じ場所の 100 m ごとに組にする
    lat = out["lateral"] = {}
    bus = [p for p in M["parts"] if p["kind"] == "bus"]
    ref = Path(bus[0]["maps"]["osm"]["lines"])
    for m in NAMES:
        legs = []
        for p in bus:
            fx = trip.fixes(rows, p["t0"], p["t1"], "bus")
            bins = collections.defaultdict(list)
            allv = []
            for f, q in zip(fx, p["maps"][m]["pts"]):
                if not (f and q) or f["v"] < 3 or f["hacc_raw"] > 3 or f["hx"] is None or q[3] > 25:
                    continue
                left = f["hx"] * (f["y"] - q[1]) - f["hy"] * (f["x"] - q[0])
                _, s, _ = ref.project(f["x"], f["y"])
                bins[int(s // 100)].append(left)
                allv.append(left)
            legs.append((bins, allv))
        both = sorted(set(legs[0][0]) & set(legs[1][0]))
        o = [statistics.median(legs[0][0][k]) for k in both]
        r = [statistics.median(legs[1][0][k]) for k in both]
        e = lat[m] = dict(out_p50=med(legs[0][1]), ret_p50=med(legs[1][1]), paired_bins=len(both))
        for label, cond in (("urban_first_2km", lambda k: k < 20), ("rest", lambda k: k >= 20)):
            ii = [i for i, k in enumerate(both) if cond(k)]
            e[label] = dict(bins=len(ii),
                            both_left=med([(o[i] + r[i]) / 2 for i in ii]),
                            common_in_outbound_left=med([(o[i] - r[i]) / 2 for i in ii]),
                            out=med([o[i] for i in ii]), ret=med([r[i] for i in ii]))

    # 4b) 同じずれを、OSM の線が一方通行（上下線が別の線）かどうかで分ける
    ow = out["lateral_by_oneway"] = {}
    for p in bus:
        fx = trip.fixes(rows, p["t0"], p["t1"], "bus")
        acc = collections.defaultdict(lambda: ([], []))
        for f, a, b in zip(fx, p["maps"]["osm"]["pts"], p["maps"]["bvmap"]["pts"]):
            if not (f and a and b) or f["v"] < 3 or f["hacc_raw"] > 3 or f["hx"] is None:
                continue
            k = "oneway" if "oneway" in G["osm"]["bus"].attrs[a[2]]["tags"] else "twoway"
            for i, q in enumerate((a, b)):
                acc[k][i].append(f["hx"] * (f["y"] - q[1]) - f["hy"] * (f["x"] - q[0]))
        ow[p["name"]] = {k: dict(n=len(a), osm=med(a), bvmap=med(b)) for k, (a, b) in acc.items()}

    # 5) 2 つの地図の合わせた点の食い違い
    dis = out["disagreement"] = {}
    series = {}
    for p in M["parts"]:
        fx = trip.fixes(rows, p["t0"], p["t1"], p["kind"])
        A, B = (p["maps"][m]["pts"] for m in NAMES)
        d = [math.hypot(a[0] - b[0], a[1] - b[1]) if a and b else None for a, b in zip(A, B)]
        series[p["name"]] = (p, d)
        v = [x for x in d if x is not None]
        e = dis[p["name"]] = dict(n=len(v), p50=med(v), within=share(v, (3, 5, 10, 25)),
                                  over10_s=sum(1 for x in v if x > 10),
                                  over25_s=sum(1 for x in v if x > 25))
        mv = sum(f["v"] for f, x in zip(fx, d) if f and x is not None)
        e["over10_moved_m"] = round(sum(f["v"] for f, x in zip(fx, d) if f and x is not None and x > 10))
        e["moved_m"] = round(mv)
        lst = e["stretches_over12m"] = []
        for a, b in runs([x is not None and x > 12 for x in d]):
            info = dict(start=trip.hms(p["t0"] + a), seconds=b - a + 1,
                        max_m=round(max(x for x in d[a:b + 1] if x is not None)),
                        moved_m=round(sum(f["v"] for f in fx[a:b + 1] if f)),
                        hacc_p50=med([f["hacc_raw"] for f in fx[a:b + 1] if f]))
            for m in NAMES:
                q = p["maps"][m]["pts"]
                g = G[m][p["kind"]]
                ds = [q[i][3] for i in range(a, b + 1) if q[i]]
                cl = collections.Counter(g.attrs[q[i][2]]["cls"] for i in range(a, b + 1) if q[i])
                info[m] = dict(fix_to_match_p50=med(ds), cls=cl.most_common(2))
            lst.append(info)
        e["matched_class_s"] = {}
        for m in NAMES:
            g = G[m][p["kind"]]
            q = p["maps"][m]["pts"]
            c = collections.Counter(g.attrs[x[2]]["cls"] for x in q if x)
            e["matched_class_s"][m] = dict(c.most_common(8))

    # 6) 駅・停留所のまわり（半径 150 m）
    areas = {}
    for label, t0, t1 in (("岩見沢駅（下車直後）", "08:44:38", "08:45:17"),
                          ("岩見沢バスターミナル（待ち）", "09:22:29", "09:27:19"),
                          ("幾春別の停留所（待ち）", "15:30:00", "16:43:50")):
        w = window(trip.sec(t0), trip.sec(t1))
        cx, cy = med([r["x"] for r in w]), med([r["y"] for r in w])
        e = areas[label] = {}
        for m in NAMES:
            c = collections.Counter()
            for _, _, pts, a in nets[m].edges:
                key = "rail" if a["layer"] == "rail" else ("foot" if a["foot"] else "other_road")
                for x, y, _, _ in sample(proj, pts, 2.0):
                    if math.hypot(x - cx, y - cy) <= 150:
                        c[key] += 2
            e[m] = dict(length_m={k: round(v) for k, v in c.items()},
                        nearest_road_m=round(nearest(G[m]["road"], cx, cy)[0], 1),
                        nearest_rail_m=round(nearest(G[m]["rail"], cx, cy, 2000)[0], 1))
    out["around_150m"] = areas

    # 7) 屋内・待ち：合わせるとどうなるか（線には含めない理由）
    st = out["static"] = {}
    for mode, t0, t1 in all_parts:
        if not (mode.startswith("屋内（") or mode.startswith("待ち")):
            continue
        w = window(t0, t1)
        if len(w) < 60:
            continue
        cx, cy = med([r["x"] for r in w]), med([r["y"] for r in w])
        spread = [math.hypot(r["x"] - cx, r["y"] - cy) for r in w]
        e = st["%s %s" % (mode, trip.hms(t0))] = dict(
            seconds=t1 - t0 + 1, usable=len(w), spread_p50=round(pct(spread, 50), 1),
            spread_p95=round(pct(spread, 95), 1))
        fx = trip.fixes(rows, t0, t1, "walk")
        for m in NAMES:
            g = G[m]["walk"]
            gr = Greedy(g)
            ids = []
            for f in fx:
                if f:
                    r = gr.step(f if f["hx"] is not None else dict(f, velE=0.0, velN=0.0))
                    if r:
                        ids.append(r[0])
            e[m] = dict(distinct_links=len(set(ids)),
                        switches=sum(1 for a, b in zip(ids, ids[1:]) if a != b))

    # 8) 遷移の β を変えたときの安定
    other = os.path.join(outdir, "match-beta10.json")
    if os.path.exists(other):
        N = json.load(open(other))
        sens = out["beta10_vs_beta3_over10m_pct"] = {}
        for p, q in zip(M["parts"], N["parts"]):
            sens[p["name"]] = {}
            for m in NAMES:
                d = [math.hypot(a[0] - b[0], a[1] - b[1])
                     for a, b in zip(p["maps"][m]["pts"], q["maps"][m]["pts"]) if a and b]
                sens[p["name"]][m] = round(100 * sum(1 for x in d if x > 10) / len(d), 2)

    with open(os.path.join(outdir, "compare.json"), "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    figure(figdir, series)
    print(json.dumps(out, ensure_ascii=False))


def figure(figdir, series):
    c = svg.Chart(960, 480, "同じ時刻の、OSM に合わせた点と bvmap に合わせた点の距離（バス）",
                  "60 m を超える値は上端に描く。真値はなく、どちらが正しいかは示さない。"
                  "© OpenStreetMap contributors、国土地理院最適化ベクトルタイル")
    for k, (name, label) in enumerate((("bus1", "往路"), ("bus2", "復路"))):
        p, d = series[name]
        t0, t1 = p["t0"], p["t1"]
        ticks = [(t, trip.hms(t)[:5]) for t in range((t0 // 600 + 1) * 600, t1, 600)]
        X, Y = c.panel(60 + k * 200, 140, (t0, t1), (0, 60), ticks, range(0, 61, 20), label, "m")
        seg = []
        for i, x in enumerate(d):
            if x is None:
                c.poly(seg, svg.BLUE)
                seg = []
            else:
                seg.append((X(t0 + i), Y(min(x, 60))))
        c.poly(seg, svg.BLUE)
    c.save(os.path.join(figdir, "trip-2026-12-05-map-disagreement.svg"))


if __name__ == "__main__":
    main()
