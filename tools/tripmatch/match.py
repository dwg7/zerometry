#!/usr/bin/env python3
"""公開区間の徒歩とバスを、OSM と bvmap の両方のグラフに合わせる。

方式（tools/mapmatch の手法を実データ向けに使う）：
  nearest  いちばん近い線（向きも接続も見ない）
  greedy   matchers.Greedy（距離＋向き＋直前の線との接続）
  hmm      matchers.HMM（Newson–Krumm の素の形、遅れ 5 秒）
  hmm_hv   向きの項と、速さ×時間の遷移（遅れ 5 秒）
  offline  hmm_hv を最後まで計算してから後ろへたどる（机上の分析の主な結果）

実データ向けの変更：hAcc に地図の誤差の分を足す。向きは headMot が空なら
位置の弦から出す。使える測位のないエポックは候補なしにする。道から
離れたエポック（徒歩は距離 > max(15 m, 2×hAcc)）は「道の外」として線を切る。
バスは下限を 25 m（市街地で両方の地図から同じ向きに 15〜22 m 離れる区間があった）。

使い方:
    python3 -I match.py MAPDIR PUBLIC.csv SEGMENTS.json OUTDIR
OUTDIR（リポジトリの外）に match.json を書く。画面には集計だけ出す。
"""
import bisect
import heapq
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "mapmatch"))
import maps  # noqa: E402
import trip  # noqa: E402
from matchers import HMM, Greedy, MOVING_SPEED  # noqa: E402

LAG = 5
OFF_MIN = {"bus": 25.0, "walk": 15.0}       # 道の外とみなす距離の下限（m、この記録を見て決めた）
OFF_K, OFF_RUN = 2.0, 10
ANCHOR = {"bus": (15.0, 1.0), "walk": (8.0, 0.4)}     # (間隔 m, 最低の速さ m/s)
SPUR = {"bus": 150.0, "walk": 12.0}                   # 重なりがこれより短い行って戻りは消す
# バスは同じ道をその場で引き返せないので、長めの行って戻りまで当て損ねとみなす


class RealHMM(HMM):
    def _emission(self, fix, d, lid, z, ex, ey):
        sig = max(fix["hAcc"], 1.0)
        lp = -0.5 * (max(0.0, d - self.g.links[lid].width / 2) / sig) ** 2
        if self.use_heading and fix["hx"] is not None and fix["v"] >= MOVING_SPEED:
            lp += -0.5 * (abs(fix["hx"] * ey - fix["hy"] * ex) / self.sig_head) ** 2
        return lp

    def offline(self):
        """鎖が切れた所ごとに、後ろからたどり直す。"""
        path = {}
        t = len(self.hist) - 1
        while t >= 0:
            if self.hist[t] is None or t in path:
                t -= 1
                continue
            path.update(self._backtrack(t, len(self.hist)))
            t -= 1
        return path


DUMMY = dict(x=1e9, y=1e9, z=0.0, hAcc=1.0, velE=0.0, velN=0.0, hx=None, hy=None, v=0.0)


def run_methods(g, fx, beta=3.0):
    n = len(fx)
    out = {}
    ms = {}
    t0 = time.perf_counter()
    res = []
    for f in fx:
        c = g.near_links(f["x"], f["y"], 3 * f["hAcc"] + 10) if f else []
        res.append((c[0][1], c[0][2]) if c else None)
    out["nearest"], ms["nearest"] = res, time.perf_counter() - t0
    gr = Greedy(g)
    t0 = time.perf_counter()
    res = []
    for f in fx:
        if f is None:
            res.append(None)
            continue
        q = f if f["hx"] is not None else dict(f, velE=0.0, velN=0.0)
        r = gr.step(q)
        res.append(r[:2] if r else None)
    out["greedy"], ms["greedy"] = res, time.perf_counter() - t0
    breaks = {}
    for name, kw in (("hmm", {}), ("hmm_hv", dict(use_heading=True, travel="speed"))):
        h = RealHMM(g, lags=(LAG,), beta=beta, k=16, **kw)
        t0 = time.perf_counter()
        res = [None] * n
        for f in fx:
            for _, (tt, dec) in h.step(f or DUMMY).items():
                res[tt] = dec[:2] if dec else None
        tail = h.offline()
        ms[name] = time.perf_counter() - t0
        for tt in range(max(0, n - LAG), n):
            res[tt] = tail[tt][:2] if tt in tail else None
        out[name], breaks[name] = res, h.breaks
        if name == "hmm_hv":
            out["offline"] = [tail[t][:2] if t in tail and fx[t] else None for t in range(n)]
    return out, breaks, {k: round(1000 * v / max(n, 1), 3) for k, v in ms.items()}


def points(g, fx, res):
    """各エポックの合わせた点 (x, y, link, 距離)。"""
    out = []
    for f, r in zip(fx, res):
        if f is None or r is None:
            out.append(None)
            continue
        x, y = g.links[r[0]].point_at(r[1])[:2]
        out.append((x, y, r[0], math.hypot(x - f["x"], y - f["y"]), r[1]))
    return out


def sub_line(lk, a, b):
    """線 lk の位置 a から b までの頂点 [(x, y, lid)]。"""
    lo, hi = min(a, b), max(a, b)
    pts = [lk.point_at(lo)[:2]]
    pts += [p[:2] for p, c in zip(lk.pts, lk.cum) if lo < c < hi]
    pts.append(lk.point_at(hi)[:2])
    if a > b:
        pts.reverse()
    return [(x, y, lk.id) for x, y in pts]


def route(g, la, sa, lb, sb, limit):
    """(道のり, 頂点の列)。limit を超えるなら None。"""
    A, B = g.links[la], g.links[lb]
    best = (abs(sa - sb), None) if la == lb else (math.inf, None)
    dist, prev, pq = {}, {}, []
    for n, d, s in ((A.u, sa, 0.0), (A.v, A.length - sa, A.length)):
        if d < dist.get(n, math.inf):
            dist[n], prev[n] = d, ("start", s)
            heapq.heappush(pq, (d, n))
    goal = {}
    for n, d, s in ((B.u, sb, 0.0), (B.v, B.length - sb, B.length)):
        if d < goal.get(n, (math.inf,))[0]:
            goal[n] = (d, s)
    end = None
    while pq:
        d, n = heapq.heappop(pq)
        if d > dist[n]:
            continue
        if d >= best[0] or d > limit:
            break
        if n in goal and d + goal[n][0] < best[0]:
            best, end = (d + goal[n][0], n), n
        for lid, m in g.adj[n]:
            nd = d + g.links[lid].length
            if nd < dist.get(m, math.inf):
                dist[m], prev[m] = nd, (n, lid)
                heapq.heappush(pq, (nd, m))
    if best[0] > limit:
        return None
    if end is None:
        return best[0], sub_line(A, sa, sb)
    chain, n = [], end
    while prev[n][0] != "start":
        p, lid = prev[n]
        lk = g.links[lid]
        chain.append(sub_line(lk, 0.0, lk.length) if lk.u == p else sub_line(lk, lk.length, 0.0))
        n = p
    pts = sub_line(A, sa, prev[n][1])
    for c in reversed(chain):
        pts += c
    pts += sub_line(B, goal[end][1], sb)
    return best[0], pts


def append(path, pts):
    """頂点を足す（重なる頂点は足さない）。"""
    for p in pts:
        if not path or math.dist(path[-1][:2], p[:2]) >= 0.05:
            path.append(p)


def _at(line, cum, s):
    """線の道のり s の点（頂点の添字 i は cum[i] <= s）。"""
    i = max(0, min(len(line) - 2, bisect.bisect_right(cum, s) - 1))
    seg = cum[i + 1] - cum[i]
    t = 0.0 if seg <= 0 else (s - cum[i]) / seg
    (x0, y0), (x1, y1) = line[i][:2], line[i + 1][:2]
    return x0 + t * (x1 - x0), y0 + t * (y1 - y0)


def _cumul(line):
    c = [0.0]
    for p, q in zip(line, line[1:]):
        c.append(c[-1] + math.dist(p[:2], q[:2]))
    return c


def reversal(line, k):
    """頂点 k で向きがほぼ反対になるか。"""
    (ax, ay), (bx, by), (cx, cy) = line[k - 1][:2], line[k][:2], line[k + 1][:2]
    ux, uy, vx, vy = bx - ax, by - ay, cx - bx, cy - by
    n = math.hypot(ux, uy) * math.hypot(vx, vy)
    return n > 0 and (ux * vx + uy * vy) / n < -0.995


def arm(line, cum, k):
    """折り返しの頂点 k から、前後が同じ道を重ねて通る長さ（0.5 m 刻み）。"""
    a = 0.0
    lim = min(cum[k], cum[-1] - cum[k])
    while a + 0.5 <= lim and math.dist(_at(line, cum, cum[k] - a - 0.5), _at(line, cum, cum[k] + a + 0.5)) < 0.5:
        a += 0.5
    return min(lim, a + 0.5)


def despur(line, spur):
    """重なる長さが spur 未満の行って戻り（枝への寄り道、静止の揺れ）を消す。

    それより長いものは本当の折り返しとして残す。
    """
    k = 1
    while k < len(line) - 1:
        if reversal(line, k):
            cum = _cumul(line)
            a = arm(line, cum, k)
            if a < spur:
                s0, s1 = cum[k] - a, cum[k] + a
                head = [p for p, c in zip(line, cum) if c < s0 - 0.05]
                tail = [p for p, c in zip(line, cum) if c > s1 + 0.05]
                i = max(0, min(len(line) - 2, bisect.bisect_right(cum, s0) - 1))
                mid = [(*_at(line, cum, s0), line[i + 1][2])]
                line = head + mid + tail
                k = max(1, len(head) - 1)
                continue
        k += 1
    return line


def split_turns(line):
    """残った折り返しで線を分ける。"""
    out, start = [], 0
    for k in range(1, len(line) - 1):
        if reversal(line, k):
            out.append(line[start:k + 1])
            start = k
    out.append(line[start:])
    return [ln for ln in out if len(ln) > 1]


def build_path(g, fx, pts, kind):
    """合わせた点を道のりでつないだ線。[[頂点], ...] と、切れの記録。"""
    spacing, vmin = ANCHOR[kind]
    spur = SPUR[kind]
    off = [bool(p) and p[3] > max(OFF_MIN[kind], OFF_K * f["hacc_raw"]) for f, p in zip(fx, pts)]
    long_off = [False] * len(off)
    i = 0
    while i < len(off):
        if off[i]:
            j = i
            while j < len(off) and off[j]:
                j += 1
            if j - i >= OFF_RUN:
                long_off[i:j] = [True] * (j - i)
            i = j
        else:
            i += 1
    usable = [i for i, p in enumerate(pts) if p and not off[i]]
    lines, cur, gaps = [], [], []
    last = None
    for k, i in enumerate(usable):
        f, p = fx[i], pts[i]
        broke = last is not None and any(long_off[last:i])
        if last is not None and not broke and k != len(usable) - 1:
            if f["v"] < vmin or math.dist((f["x"], f["y"]), (fx[last]["x"], fx[last]["y"])) < spacing:
                continue
        if last is None:
            cur = []
        else:
            q = pts[last]
            straight = math.dist(q[:2], p[:2])
            travelled = sum((fx[t]["v"] if fx[t] else 0.0) for t in range(last + 1, i + 1))
            r = None if broke else route(g, q[2], q[4], p[2], p[4], 3 * straight + 300)
            bad = r is None or r[0] > 1.5 * max(travelled, straight) + 40
            if bad:
                gaps.append(dict(t0=fx[last]["t"], t1=f["t"], straight=round(straight, 1),
                                 travelled=round(travelled, 1),
                                 why="道の外" if broke else ("経路なし" if r is None else "遠回り")))
                if len(cur) > 1:
                    lines.append(cur)
                cur = []
            else:
                if not cur:
                    cur = [(q[0], q[1], q[2])]
                append(cur, r[1])
        if not cur:
            cur = [(p[0], p[1], p[2])]
        last = i
    if len(cur) > 1:
        lines.append(cur)
    lines = [ln for ln in (despur(ln, spur) for ln in lines) if len(ln) > 1]
    return lines, gaps, sum(off), sum(long_off)


def plen(line):
    return sum(math.dist(a[:2], b[:2]) for a, b in zip(line, line[1:]))


def pct(v, q):
    if not v:
        return None
    v = sorted(v)
    return v[min(len(v) - 1, int(q / 100 * len(v)))]


def jumps(g, fx, pts):
    """続くエポックで、道のりが速さから見て大きすぎる飛びの数。"""
    n = bad = switch = 0
    for i in range(1, len(pts)):
        a, b = pts[i - 1], pts[i]
        if not a or not b:
            continue
        n += 1
        if a[2] != b[2]:
            switch += 1
            r = g.route_dist(a[2], a[4], b[2], b[4])
        else:
            r = abs(a[4] - b[4])
        if r > fx[i]["v"] + 25:
            bad += 1
    return n, bad, switch


def main():
    mapdir, csv_path, seg_path, outdir = sys.argv[1:5]
    beta = float(sys.argv[5]) if len(sys.argv) > 5 else 3.0
    proj, nets = maps.load(mapdir)
    rows = trip.read_csv(csv_path, proj)
    line_parts, _ = trip.parts(seg_path)
    graphs = {m: dict(bus=n.graph(maps.drivable), walk=n.graph(maps.walkable))
              for m, n in nets.items()}
    out = dict(beta=beta, parts=[])
    print("part map method | n matched | dist p50/p95/max | off% | jumps switches | ms/epoch")
    for name, kind, t0, t1 in line_parts:
        fx = trip.fixes(rows, t0, t1, kind)
        rec = dict(name=name, kind=kind, t0=t0, t1=t1, epochs=len(fx),
                   usable=sum(1 for f in fx if f), maps={})
        for m in graphs:
            g = graphs[m][kind]
            res, breaks, ms = run_methods(g, fx, beta)
            mr = dict(methods={}, breaks=breaks)
            for meth, r in res.items():
                pts = points(g, fx, r)
                d = [p[3] for p in pts if p]
                n, bad, sw = jumps(g, fx, pts)
                off = sum(1 for f, p in zip(fx, pts)
                          if p and p[3] > max(OFF_MIN[kind], OFF_K * f["hacc_raw"]))
                st = dict(matched=len(d), d_p50=pct(d, 50), d_p95=pct(d, 95), d_max=max(d, default=None),
                          off=off, pairs=n, jumps=bad, switches=sw, ms=ms.get(meth))
                mr["methods"][meth] = st
                print(f"{name} {m} {meth:8s}| {len(fx)} {len(d)} | {st['d_p50']:.1f}/{st['d_p95']:.1f}/{st['d_max']:.0f}"
                      f" | {100 * off / max(len(d), 1):.1f} | {bad} {sw} | {ms.get(meth)}")
                if meth in ("offline", "greedy", "nearest", "hmm_hv"):
                    lines, gaps, noff, nlong = build_path(g, fx, pts, kind)
                    st["path_m"] = round(sum(map(plen, lines)), 1)
                    st["path_lines"] = len(lines)
                    st["path_gaps"] = len(gaps)
                if meth == "offline":
                    mr["turns"] = sum(len(split_turns(ln)) - 1 for ln in lines)
                    mr["pts"] = [None if p is None else
                                 [round(p[0], 2), round(p[1], 2), p[2], round(p[3], 2)] for p in pts]
                    mr["lines"] = [[[round(x, 2), round(y, 2), l] for x, y, l in ln] for ln in lines]
                    mr["gaps"] = gaps
                    mr["off_epochs"], mr["long_off_epochs"] = noff, nlong
                else:
                    st["pts"] = [None if p is None else [round(p[0], 2), round(p[1], 2)] for p in pts]
            print("  chain breaks", breaks, " path",
                  {k: (v.get("path_m"), v.get("path_lines")) for k, v in mr["methods"].items() if "path_m" in v},
                  "gaps", [(trip.hms(x["t0"]), x["why"], x["straight"]) for x in mr["gaps"]][:12])
            rec["maps"][m] = mr
        out["parts"].append(rec)
    os.makedirs(outdir, exist_ok=True)
    fn = "match.json" if beta == 3.0 else "match-beta%g.json" % beta
    with open(os.path.join(outdir, fn), "w") as f:
        json.dump(out, f, ensure_ascii=False)


if __name__ == "__main__":
    main()
