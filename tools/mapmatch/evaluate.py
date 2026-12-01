#!/usr/bin/env python3
"""合成の軌跡でマッチングを試し、集計だけを出す（座標は出さない）。

使い方:
    python3 evaluate.py ROAD.geojson [--walks 20] [--duration 900] [--seed 1]
        [--sigmas 3,8,15]

出力はタブ区切りの集計表（標準出力）。時間は、このスクリプトを走らせた機械の
もの（Zero W ではない）。
"""
import argparse
import collections
import math
import platform
import time

from graph import build_from_geojson, crossings, report
from matchers import Greedy, HMM
from synth import make_fixes, make_walks, walkable

NORMAL = "通常部"


def pct(xs, q):
    if not xs:
        return float("nan")
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def classify(g, tr, dec, cross_pairs):
    """誤ったエポックの失敗の型。上から順に当てはめる。

    junction_*：真のリンクと節点を共有するリンクに当てた（交差点、橋の端も含む）
    grade_sep ：節点を共有せず、どちらかが橋・高架／トンネル（lvOrder を含む）、
                または平面で交わる組（立体交差）
    dead_end  ：真の位置が行き止まり（範囲の端を含む）から 30 m 以内
    parallel  ：向きが 20 度以内の別の道
    other     ：その他（横切る道など）
    """
    T = g.links[tr["link"]]
    M = g.links[dec[0]]
    if {T.u, T.v} & {M.u, M.v}:
        return "junction_move" if tr["moving"] else "junction_stop"
    if (T.state != NORMAL or M.state != NORMAL or T.lvorder or M.lvorder
            or frozenset((T.id, M.id)) in cross_pairs):
        return "grade_sep"
    for n in (T.u, T.v):
        if g.degree(n) == 1:
            nx, ny, _ = g.nodes[n]
            if math.hypot(tr["x"] - nx, tr["y"] - ny) < 30:
                return "dead_end"
    _, _, _, tex, tey = T.point_at(tr["s"])
    _, _, _, mex, mey = M.point_at(dec[1])
    if abs(tex * mey - tey * mex) < 0.34:        # 20 度以内
        return "parallel"
    return "other"


class Stats:
    def __init__(self):
        self.n = 0
        self.none = 0
        self.ok = 0
        self.pos = []
        self.along = []
        self.dz = []
        self.fail = collections.Counter()
        self.ok_moving = [0, 0]
        self.outlier = [0, 0]      # 外れ値のエポック：[正しい数, 全数]

    def add(self, g, tr, fx, dec):
        if not tr.get("count", True):
            return
        self.n += 1
        if dec is None:
            self.none += 1
            self.fail["no_output"] += 1
            self.outlier[1] += fx["outlier"]
            return
        lid, s, z = dec
        mx, my, _, _, _ = g.links[lid].point_at(s)
        d = math.hypot(mx - tr["x"], my - tr["y"])
        # 節点の上では、隣のリンクの端も同じ点。1 m 以内なら正しいとみなす
        ok = lid == tr["link"] or d < 1.0
        self.pos.append(d)
        self.dz.append(abs(z - tr["z"]))
        if ok:
            self.ok += 1
            if lid == tr["link"]:
                self.along.append(abs(s - tr["s"]))
        else:
            self.fail[classify(g, tr, dec, CROSS_PAIRS)] += 1
        k = 0 if tr["moving"] else 1
        self.ok_moving[k] += ok
        if fx["outlier"]:
            self.outlier[0] += ok
            self.outlier[1] += 1


def run(g, walks, fixes_all, make, lags=None):
    """1 つの方式を全軌跡に通す。lag ごとの Stats と 1 エポックの時間の列を返す。"""
    stats = collections.defaultdict(Stats)
    times = []
    for tr_list, fx_list in zip(walks, fixes_all):
        m = make()
        if lags is None:
            for tr, fx in zip(tr_list, fx_list):
                t0 = time.perf_counter()
                dec = m.step(fx)
                times.append(time.perf_counter() - t0)
                stats[None].add(g, tr, fx, dec)
            continue
        decided = {L: {} for L in lags}
        for fx in fx_list:
            t0 = time.perf_counter()
            out = m.step(fx)
            times.append(time.perf_counter() - t0)
            for L, (tt, dec) in out.items():
                decided[L][tt] = dec
        final = m.flush()
        for L in lags:
            for i, (tr, fx) in enumerate(zip(tr_list, fx_list)):
                dec = decided[L][i] if i in decided[L] else final.get(i)
                stats[L].add(g, tr, fx, dec)
    return stats, times


FAIL_KEYS = ["junction_move", "junction_stop", "parallel", "grade_sep", "dead_end", "other", "no_output"]
CROSS_PAIRS = set()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("geojson")
    ap.add_argument("--walks", type=int, default=20)
    ap.add_argument("--duration", type=int, default=900)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--sigmas", default="3,8,15")
    ap.add_argument("--methods", default="greedy,hmm,hmm_h,hmm_hv,hmm_hz")
    ap.add_argument("--beta", type=float, default=3.0)
    ap.add_argument("--vfactor", type=float, default=1.7,
                    help="高さの誤差 = 水平の誤差 x vfactor（仮定）。hmm_hz もこの値を使う")
    ap.add_argument("--focus", choices=["all", "crossings"], default="all",
                    help="crossings: 立体交差の候補から歩き始め、その 30 m 以内のエポックだけ数える")
    a = ap.parse_args()

    g = build_from_geojson(a.geojson)
    CROSS_PAIRS.update(frozenset(c[:2]) for c in crossings(g))
    print("# graph")
    print(report(g))
    print(f"# machine\t{platform.machine()} {platform.system()} {platform.release()} "
          f"python {platform.python_version()}")
    start, keep = None, None
    if a.focus == "crossings":
        cr = crossings(g)
        start = sorted({l for c in cr for l in c[:2] if walkable(g.links[l])})
        pts = [(c[2], c[3]) for c in cr]
        keep = lambda tr: any(math.hypot(tr["x"] - x, tr["y"] - y) < 30 for x, y in pts)
        print(f"# focus\tcrossings: {len(cr)} crossings, {len(start)} walkable start links")
    walks = make_walks(g, a.seed, a.walks, a.duration, start)
    if keep:   # 数えないエポックは真値に印をつける
        for w in walks:
            for tr in w:
                tr["count"] = keep(tr)
    n_ep = sum(len(w) for w in walks)
    moving = sum(tr["moving"] for w in walks for tr in w)
    print(f"# vfactor\t{a.vfactor}")
    print(f"# walks\t{a.walks} x {a.duration} s = {n_ep} epochs, moving {moving / n_ep:.1%}, seed {a.seed}")

    b = a.beta
    methods = {
        "greedy": (lambda: Greedy(g), None),
        "hmm": (lambda: HMM(g, beta=b), (0, 5, 10)),
        "hmm_h": (lambda: HMM(g, lags=(5,), beta=b, use_heading=True), (5,)),
        "hmm_hv": (lambda: HMM(g, lags=(5,), beta=b, use_heading=True, travel="speed"), (5,)),
        "hmm_hz": (lambda: HMM(g, lags=(5,), beta=b, use_heading=True, use_z=True, vfactor=a.vfactor), (5,)),
    }
    rows = []
    for sigma in [float(s) for s in a.sigmas.split(",")]:
        fixes = make_fixes(walks, a.seed, sigma, a.vfactor)
        pairs = [(tr, fx) for w, f in zip(walks, fixes) for tr, fx in zip(w, f)
                 if tr.get("count", True)]
        raw_dz = [abs(fx["z"] - tr["z"]) for tr, fx in pairs]
        raw_dh = [math.hypot(fx["x"] - tr["x"], fx["y"] - tr["y"]) for tr, fx in pairs]
        rows.append((sigma, "raw_gnss", "-", None, raw_dh, raw_dz, None))
        for name in a.methods.split(","):
            make, lags = methods[name]
            g._sp_cache.clear()      # 時間を公平に測るため、最短経路の覚えを毎回捨てる
            stats, times = run(g, walks, fixes, make, lags)
            for L, st in sorted(stats.items(), key=lambda kv: (kv[0] is None, kv[0])):
                rows.append((sigma, name, "-" if L is None else str(L), st, None, None, times))

    print("\n# results (synthetic; times on this machine, not Zero W)")
    hdr = ["sigma_m", "method", "lag", "link_ok_%", "ok_moving_%", "ok_stopped_%",
           "ok_outlier_%", "pos_err_p50", "pos_err_p95", "along_p50", "along_p95",
           "dz_p50", "dz_p95", "ms_per_epoch_mean", "ms_p99"]
    print("\t".join(hdr))
    for sigma, name, lag, st, raw_dh, raw_dz, times in rows:
        if st is None:
            print("\t".join([f"{sigma:g}", name, lag, "-", "-", "-", "-",
                             f"{pct(raw_dh, .5):.1f}", f"{pct(raw_dh, .95):.1f}", "-", "-",
                             f"{pct(raw_dz, .5):.2f}", f"{pct(raw_dz, .95):.2f}", "-", "-"]))
            continue
        nm = sum(1 for w in walks for tr in w if tr["moving"] and tr.get("count", True))
        ns = st.n - nm
        tms = [t * 1000 for t in times]
        print("\t".join([
            f"{sigma:g}", name, lag, f"{100 * st.ok / st.n:.1f}",
            f"{100 * st.ok_moving[0] / nm:.1f}" if nm else "-",
            f"{100 * st.ok_moving[1] / ns:.1f}" if ns else "-",
            f"{100 * st.outlier[0] / st.outlier[1]:.1f}" if st.outlier[1] else "-",
            f"{pct(st.pos, .5):.1f}", f"{pct(st.pos, .95):.1f}",
            f"{pct(st.along, .5):.1f}", f"{pct(st.along, .95):.1f}",
            f"{pct(st.dz, .5):.2f}", f"{pct(st.dz, .95):.2f}",
            f"{sum(tms) / len(tms):.2f}", f"{pct(tms, .99):.2f}"]))

    print("\n# failure types (share of all epochs, %)")
    print("\t".join(["sigma_m", "method", "lag"] + FAIL_KEYS))
    for sigma, name, lag, st, *_ in rows:
        if st is None:
            continue
        print("\t".join([f"{sigma:g}", name, lag] +
                        [f"{100 * st.fail[k] / st.n:.1f}" for k in FAIL_KEYS]))


if __name__ == "__main__":
    main()
