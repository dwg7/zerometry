#!/usr/bin/env python3
"""OSM と bvmap を合わせた 1 つの道路グラフを作り、同じ方式で合わせる。

形：片方を下敷きにし、もう片方からは「下敷きに相手がない部分」だけを足す
（相手がある = D m 以内に向きがそろった（30 度以内）下敷きの道がある）。
同じ道を 2 本持たないので、ほぼ同じ線の間で行き来しない。足した線は、
元の地図で下敷きにもある道につながっていた所だけ、短い「つなぎ」で
下敷きにつなぐ。軌跡は使わずに作る。
属性：下敷きの線には、相手の地図の並ぶ線から属性を写す（徒歩の道かどうかが
同じ線どうしだけ）。名前と番号は OSM、種別と幅員区分は bvmap。

変種：union（OSM が下敷き、主な結果）、union_bv（bvmap が下敷き）、
naive（相手を除かず全部足す。比較のため）。

使い方:
    python3 -I fuse.py MAPDIR PUBLIC.csv SEGMENTS.json OUTDIR [EXAMPLES.json]
OUTDIR（リポジトリの外）に match-fused.json、
fuse.json（指標）、matched-union*.geojson（出所つき）を書く。
"""
import collections
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "mapmatch"))
import maps  # noqa: E402
import match  # noqa: E402
import trip  # noqa: E402
from export import ATTR, MIN_LINE, inside_repo, simplify  # noqa: E402
from speed import Path, along, error, speeds  # noqa: E402

D = 10.0              # 相手があるとみなす距離（m）。地図どうしの距離の分布が 10 m で平らになる
SIN_MAX = 0.5         # 向きの差 30 度
MIN_RUN = 15.0        # 線の一部だけを足すときの最短の長さ（m）
CONNECT = 1.5         # つなぎの長さの上限（D の倍数）
STEP = 2.0
VARIANTS = (("union", "osm", "bvmap", D), ("union_bv", "bvmap", "osm", D), ("naive", "osm", "bvmap", 0.0))


def at(pts, cum, s):
    for i in range(len(pts) - 1):
        if cum[i + 1] >= s or i == len(pts) - 2:
            seg = cum[i + 1] - cum[i]
            t = 0.0 if seg <= 0 else min(1.0, max(0.0, (s - cum[i]) / seg))
            (x0, y0), (x1, y1) = pts[i], pts[i + 1]
            n = math.hypot(x1 - x0, y1 - y0) or 1.0
            return x0 + t * (x1 - x0), y0 + t * (y1 - y0), (x1 - x0) / n, (y1 - y0) / n


def cumul(pts):
    c = [0.0]
    for p, q in zip(pts, pts[1:]):
        c.append(c[-1] + math.dist(p, q))
    return c


def cut(pts, cum, a, b):
    out = [at(pts, cum, a)[:2]]
    out += [p for p, c in zip(pts, cum) if a + 0.05 < c < b - 0.05]
    out.append(at(pts, cum, b)[:2])
    return out


def parallel(g, x, y, ex, ey, d):
    """(x, y) から d m 以内の、向きがそろった線の (距離, link id)。"""
    for dist, lid, _, _, fx, fy in g.near_links(x, y, d):
        if abs(ex * fy - ey * fx) <= SIN_MAX:
            return dist, lid
    return None


def uncovered(pts, g, d):
    """線のうち、g に相手がない部分 [(a, b)] と、全長。"""
    cum = cumul(pts)
    L = cum[-1]
    n = max(1, int(math.ceil(L / STEP)))
    ss = [L * i / n for i in range(n + 1)]
    free = []
    for s in ss:
        x, y, ex, ey = at(pts, cum, s)
        free.append(d <= 0 or parallel(g, x, y, ex, ey, d) is None)
    if all(free):
        return [(0.0, L)], L
    runs, i = [], 0
    while i <= n:
        if free[i]:
            j = i
            while j < n and free[j + 1]:
                j += 1
            if ss[j] - ss[i] >= MIN_RUN:
                runs.append((ss[i], ss[j]))
            i = j + 1
        else:
            i += 1
    return runs, L


def fuse(nets, base_name, other_name, d):
    base, other = nets[base_name], nets[other_name]
    bg = base.graph(maps.any_road)
    broad = [i for i, e in enumerate(base.edges) if e[3]["layer"] == "road"]
    og = other.graph(maps.any_road)
    oroad = [e for e in other.edges if e[3]["layer"] == "road"]
    found = [uncovered(e[2], bg, d) for e in oroad]
    touches = set()                       # 相手の地図の節点のうち、下敷きにもある道に接するもの
    for (u, v, _, _), (runs, L) in zip(oroad, found):
        if sum(b - a for a, b in runs) < L - 0.5:
            touches.update((u, v))
    stats = collections.Counter()
    nodes = {("b", n): p for n, p in base.nodes.items()}
    splits = collections.defaultdict(list)          # 下敷きの線 -> [(s, 節点)]
    added = []

    def connect(key, p, a):
        """点 p（節点 key）を下敷きにつなぐ。車の道は車の道を優先する。"""
        near, why = [], collections.Counter()
        for dist, lid, s, *_ in bg.near_links(p[0], p[1], CONNECT * max(d, D)):
            b = bg.attrs[lid]
            if b["motorway"] != a["motorway"]:
                why["motorway"] += 1
            elif (b["bridge"] or b["tunnel"]) != (a["bridge"] or a["tunnel"]):
                why["bridge_tunnel"] += 1
            else:
                near.append((a["drivable"] and not b["drivable"], dist, lid, s))
        if not near:
            stats["connect_failed_" + (why.most_common(1)[0][0] if why else "too_far")] += 1
            return
        nondrive, dist, lid, s = min(near)
        e = base.edges[broad[lid]]
        lk = bg.links[lid]
        if s < 1.0:
            tk = ("b", e[0])
        elif s > lk.length - 1.0:
            tk = ("b", e[1])
        else:
            tk = ("s", broad[lid], round(s, 1))
            nodes[tk] = lk.point_at(s)[:2]
            splits[broad[lid]].append((round(s, 1), tk))
        c = dict(layer="road", cls="connector", name="", ref="", foot=a["foot"], motorway=a["motorway"],
                 drivable=a["drivable"], bridge=False, tunnel=False, lvorder=a["lvorder"], tags={},
                 geom="connector", map=other_name)
        added.append((key, tk, [p, nodes[tk]], c))
        stats["connectors"] += 1
        if nondrive:
            stats["connectors_to_non_drivable"] += 1

    done = set()
    for i, ((u, v, pts, a), (runs, L)) in enumerate(zip(oroad, found)):
        cum = cumul(pts)
        for k, (s0, s1) in enumerate(runs):
            ends = []
            for s, node, edge in ((s0, u, s0 < 0.05), (s1, v, s1 > L - 0.05)):
                if edge:
                    key = ("o", node)
                    nodes[key] = other.nodes[node]
                    if node in touches and key not in done:
                        done.add(key)
                        connect(key, nodes[key], a)
                else:
                    key = ("c", i, k, len(ends))
                    nodes[key] = at(pts, cum, s)[:2]
                    connect(key, nodes[key], a)
                ends.append(key)
            added.append((ends[0], ends[1], cut(pts, cum, s0, s1), dict(a, geom=other_name, map=other_name)))
            stats["added_pieces"] += 1
            stats["added_m"] += s1 - s0
    final = []
    for i, (u, v, pts, a) in enumerate(base.edges):
        if a["layer"] != "road":
            continue
        a = dict(a, geom=base_name, map=base_name)
        cum = cumul(pts)
        marks = [(0.0, ("b", u))] + sorted(set(splits.get(i, []))) + [(cum[-1], ("b", v))]
        for (s0, k0), (s1, k1) in zip(marks, marks[1:]):
            if s1 - s0 < 0.05 and k0 == k1:
                continue
            final.append((k0, k1, cut(pts, cum, s0, s1) if len(marks) > 2 else pts, a))
    final += added
    # 属性を写す
    net = maps.Net(base.proj)
    ids = {}
    for k0, k1, pts, a in final:
        for k in (k0, k1):
            if k not in ids:
                ids[k] = len(ids)
                net.nodes[ids[k]] = nodes[k]
        o = dict(a)
        o["osm_name"], o["osm_ref"] = (a["name"], a["ref"]) if a["map"] == "osm" else ("", "")
        t = a["tags"] if a["map"] == "bvmap" else {}
        o["rdctg"], o["rnkwidth"] = t.get("vt_rdctg", ""), t.get("vt_rnkwidth", "")
        o["transfer"], o["transfer_share"] = "", 0.0
        if a["geom"] == base_name:
            src_g = og
            cum = cumul(pts)
            n = max(1, int(cum[-1] // 5))
            votes = collections.Counter()
            for j in range(n):
                x, y, ex, ey = at(pts, cum, cum[-1] * (j + .5) / n)
                hit = parallel(src_g, x, y, ex, ey, D)
                if hit:
                    c = src_g.attrs[hit[1]]
                    if c["foot"] == a["foot"]:
                        if other_name == "bvmap":
                            votes[(c["tags"].get("vt_rdctg", ""), c["tags"].get("vt_rnkwidth", ""))] += 1
                        else:
                            votes[(c["name"], c["ref"])] += 1
            if votes:
                key, c = votes.most_common(1)[0]
                if sum(votes.values()) >= 0.5 * n and any(key):
                    if other_name == "bvmap":
                        o["rdctg"], o["rnkwidth"] = key
                    else:
                        o["osm_name"], o["osm_ref"] = key
                    o["transfer"], o["transfer_share"] = other_name, round(c / n, 2)
        net.edges.append((ids[k0], ids[k1], pts, o))
    stats["added_m"] = round(stats["added_m"])
    net.stats = dict(stats)
    return net


def provenance(a):
    return (a["geom"], a["osm_name"], a["osm_ref"], a["rdctg"], a["rnkwidth"],
            "osm" if (a["osm_name"] or a["osm_ref"]) else "",
            "bvmap" if (a["rdctg"] or a["rnkwidth"]) else "", a["transfer"])


def sections(g, lines):
    """合わせた線を、出所と属性が同じ区間に分ける。[(道のり s0, s1, 属性, 頂点)]"""
    P = Path(lines)
    out = []
    for k in range(1, len(P.v)):
        if P.lid[k] is None:
            continue
        key = provenance(g.attrs[P.lid[k]])
        if out and out[-1][2] == key and out[-1][3][-1] == P.v[k - 1]:
            out[-1][1] = P.s[k]
            out[-1][3].append(P.v[k])
        else:
            out.append([P.s[k - 1], P.s[k], key, [P.v[k - 1], P.v[k]]])
    return out


def run(g, fx, kind):
    res, breaks, _ = match.run_methods(g, fx)
    pts = match.points(g, fx, res["offline"])
    lines, gaps, noff, nlong = match.build_path(g, fx, pts, kind)
    return pts, lines, gaps, noff, nlong


def metrics(g, fx, pts, lines, gaps, noff, kind):
    d = [p[3] for p in pts if p]
    n, bad, sw = match.jumps(g, fx, pts)
    # 10 秒以内に元の線へ戻る乗り換え（ばたつき）
    seq = [(i, p[2]) for i, p in enumerate(pts) if p]
    ch = [seq[0]] + [b for a, b in zip(seq, seq[1:]) if a[1] != b[1]] if seq else []
    flap = sum(1 for a, b, c in zip(ch, ch[1:], ch[2:]) if a[1] == c[1] and c[0] - b[0] <= 10)
    P = Path(lines)
    s = along(P, fx, [None if p is None else p[:4] for p in pts])
    integ = sum(f["v"] for f in fx if f)
    out = dict(jumps=bad, switches=sw, flaps=flap, off_s=noff, gaps=len(gaps),
               gaps_why=dict(collections.Counter(x["why"] for x in gaps)), lines=len(lines),
               path_m=round(P.length), doppler_m=round(integ),
               d_p50=round(match.pct(d, 50), 1), d_p95=round(match.pct(d, 95), 1))
    if kind == "bus":
        sp = speeds(fx, s, 2)
        out["speed_k2_moving"] = error(sp, 1, lambda v: v >= 1)
        out["speed_k2_stopped"] = error(sp, 1, lambda v: v < .3)
    return out, s


def window_metrics(fx, pts, lines, gaps, s, t0, t1):
    idx = [i for i, f in enumerate(fx) if f and t0 <= f["t"] <= t1]
    if not idx:
        return None
    d = [pts[i][3] for i in idx if pts[i]]
    sv = [s[i] for i in idx if s[i] is not None]
    return dict(d_p50=round(statistics.median(d), 1), d_max=round(max(d), 1),
                off_s=sum(1 for i in idx if pts[i] and pts[i][3] > max(15.0, 2 * fx[i]["hacc_raw"])),
                gaps=sum(1 for g in gaps if g["t0"] <= t1 and g["t1"] >= t0),
                along_m=round(sv[-1] - sv[0]), doppler_m=round(sum(fx[i]["v"] for i in idx)))


def main():
    mapdir, csv_path, seg_path, outdir = sys.argv[1:5]
    if inside_repo(outdir):
        raise SystemExit("OUTDIR はリポジトリの外にする")
    proj, nets = maps.load(mapdir)
    rows = trip.read_csv(csv_path, proj)
    line_parts, _ = trip.parts(seg_path)
    examples = []
    if len(sys.argv) > 5:
        with open(sys.argv[5], encoding="utf-8") as f:
            examples = json.load(f)
    fused = {name: fuse(nets, b, o, d) for name, b, o, d in VARIANTS}
    for dd in (6.0, 15.0):                       # しきい値 D の感度
        fused["union_D%g" % dd] = fuse(nets, "osm", "bvmap", dd)
    nets_all = dict(nets, **fused)
    report = dict(build={n: net.stats for n, net in fused.items()}, parts={}, examples={})
    out = dict(parts=[])
    graphs = {n: dict(bus=net.graph(maps.drivable), walk=net.graph(maps.walkable)) for n, net in nets_all.items()}
    for pname, kind, t0, t1 in line_parts:
        fx = trip.fixes(rows, t0, t1, kind)
        rec = dict(name=pname, kind=kind, t0=t0, t1=t1, maps={})
        rep = report["parts"][pname] = {}
        for m, gm in graphs.items():
            g = gm[kind]
            pts, lines, gaps, noff, _ = run(g, fx, kind)
            e, s = metrics(g, fx, pts, lines, gaps, noff, kind)
            use = [g.attrs[p[2]].get("geom", m) for p in pts if p]
            if m not in ("osm", "bvmap"):
                src = [u for u in use if u != "connector"]
                e["source_s"] = dict(collections.Counter(use))
                e["source_switches"] = sum(1 for a, b in zip(src, src[1:]) if a != b)
            rep[m] = e
            for ex in examples:
                w = window_metrics(fx, pts, lines, gaps, s, trip.sec(ex["start"]), trip.sec(ex["end"]))
                if w and t0 <= trip.sec(ex["end"]) and trip.sec(ex["start"]) <= t1:
                    report["examples"].setdefault(ex["name"], {}).setdefault(m, w)
            if m in ("union", "union_bv", "naive"):
                mr = rec["maps"][m] = dict(
                    pts=[None if p is None else [round(p[0], 2), round(p[1], 2), p[2], round(p[3], 2)] for p in pts],
                    lines=[[[round(x, 2), round(y, 2), l] for x, y, l in ln] for ln in lines], gaps=gaps)
                mr["sections"] = [[round(a), round(b), list(k)] for a, b, k, _ in sections(g, mr["lines"])]
        out["parts"].append(rec)
        print(pname, {m: (e["jumps"], e["flaps"], e["gaps"], e["off_s"], e["path_m"], e["doppler_m"])
                      for m, e in rep.items()})
    # 出所つきの GeoJSON（非公開）
    for suffix, tol in (("", None), ("-simplified7m", 7.0)):
        feats = []
        for p in out["parts"]:
            g = graphs["union"][p["kind"]]
            for n, (a, b, k, v) in enumerate(sections(g, p["maps"]["union"]["lines"])):
                v = simplify(v, tol) if tol else v
                geom, name, ref, rdctg, width, name_src, cat_src, transfer = k
                feats.append(dict(type="Feature", properties=dict(
                    part=p["name"], mode=p["kind"], order=n + 1, s0_m=round(a), s1_m=round(b),
                    geometry_source=geom, name=name, ref=ref, name_source=name_src,
                    road_category=rdctg, width_class=width, category_source=cat_src,
                    attributes_transferred_from=transfer),
                    geometry=dict(type="LineString", coordinates=[
                        [round(c, 7) for c in proj.lonlat(*q)] for q in v])))
        with open(os.path.join(outdir, f"matched-union{suffix}.geojson"), "w", encoding="utf-8") as f:
            json.dump(dict(type="FeatureCollection", attribution=ATTR, features=feats), f, ensure_ascii=False)
    # 属性と出所の割合（統合線の長さに対して）
    share = report["union_share_pct"] = {}
    for p in out["parts"]:
        c = collections.Counter()
        tot = 0
        for a, b, k in p["maps"]["union"]["sections"]:
            L = b - a
            tot += L
            c["geom=" + k[0]] += L
            if k[1] or k[2]:
                c["name_or_ref"] += L
            if k[3]:
                c["category"] += L
            if (k[1] or k[2]) and k[3]:
                c["both"] += L
            if k[7]:
                c["transferred_from_" + k[7]] += L
        share[p["name"]] = {x: round(100 * v / max(tot, 1), 1) for x, v in c.items()}
    # 写した属性のつじつま（バスの線で、OSM の番号と bvmap の種別が合うか）
    c = collections.Counter()
    for p in out["parts"]:
        if p["kind"] == "bus":
            for a, b, k in p["maps"]["union"]["sections"]:
                if k[2] and k[3]:
                    expect = "国道" if k[1].startswith("国道") else "都道府県道"
                    c["match" if k[3] == expect else "differ: %s / %s" % (k[2], k[3])] += b - a
    report["bus_ref_vs_category_m"] = dict(c)
    report["graph"] = {n: dict(walk=maps.graph_report(nets_all[n], nets_all[n].graph(maps.walkable)),
                               drive=maps.graph_report(nets_all[n], nets_all[n].graph(maps.drivable)))
                       for n in ("union", "union_bv")}
    with open(os.path.join(outdir, "match-fused.json"), "w") as f:
        json.dump(out, f, ensure_ascii=False)
    with open(os.path.join(outdir, "fuse.json"), "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(json.dumps(report["build"]))


if __name__ == "__main__":
    main()
