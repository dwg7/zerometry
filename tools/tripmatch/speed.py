#!/usr/bin/env python3
"""バス区間の速度。合わせた線に沿った道のりから出し、受信機の gSpeed と比べる。

道のり s(t) は、match.py（OSM、bvmap）と fuse.py（統合）がつないだ線の上に、
各エポックの合わせた点を前へ順に落として求める。道のりの軸は統合版の往路。線が切れた所は、切れ目の直線距離でつなぐ。
速度は (s(t+k) - s(t-k)) / 2k。比べる相手の gSpeed は同じ窓で平均する
（同じ受信機なので、独立の真値ではない）。

停車：gSpeed < max(0.5 m/s, 2 × sAcc) が 5 秒以上（受信が悪いと sAcc が大きく、
静止でも gSpeed が 0.5 を超えるため。2026-12-06 の比較：窓際の静止で誤判定 28.8 % → 0 %、
バスはほぼ同じ）。位置は往路の統合版の線に落とした道のりで表す。

使い方:
    python3 -I speed.py MAPDIR PUBLIC.csv SEGMENTS.json OUTDIR FIGDIR
OUTDIR（リポジトリの外、match.json と match-fused.json がある所）に speed.json と speed-profile.csv、
FIGDIR に座標を含まない SVG を書く。
"""
import csv
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "mapmatch"))
import maps  # noqa: E402
import svg  # noqa: E402
import trip  # noqa: E402

STOP_V, STOP_MIN = 0.5, 5
STOP_SACC = 2.0  # 閾値 = max(STOP_V, STOP_SACC × sAcc)


def stop_v(f):
    """その点の停車の閾値（m/s）。sAcc が分からないときは STOP_V。"""
    sa = f.get("sacc")
    return max(STOP_V, STOP_SACC * sa) if sa is not None else STOP_V


def is_stop(f):
    return f["v"] < stop_v(f)
REF = "union"
LONG_STOP = 30
BIN = 2000.0


class Path:
    def __init__(self, lines):
        self.v, self.s, self.lid = [], [], []
        self.gap_m = 0.0
        acc = 0.0
        for ln in lines:
            if self.v:
                d = math.dist(self.v[-1], ln[0][:2])
                self.gap_m += d
                acc += d
                self.v.append((ln[0][0], ln[0][1]))
                self.s.append(acc)
                self.lid.append(None)
            for i, (x, y, lid) in enumerate(ln):
                if i:
                    acc += math.dist(self.v[-1], (x, y))
                if i or not self.v or self.v[-1] != (x, y):
                    self.v.append((x, y))
                    self.s.append(acc)
                    self.lid.append(lid)
        self.length = acc

    def project(self, x, y, lo=-1e18, hi=1e18):
        """道のりが [lo, hi] の範囲で、いちばん近い点の (距離, s, lid)。"""
        import bisect
        i = max(0, bisect.bisect_left(self.s, lo) - 1)
        j = min(len(self.v) - 1, bisect.bisect_right(self.s, hi) + 1)
        best = (math.inf, 0.0, None)
        for k in range(i, j):
            (x0, y0), (x1, y1) = self.v[k], self.v[k + 1]
            dx, dy = x1 - x0, y1 - y0
            L2 = dx * dx + dy * dy
            t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / L2))
            s = self.s[k] + t * (self.s[k + 1] - self.s[k])
            s = max(lo, min(hi, s))
            d = math.hypot(x - x0 - t * dx, y - y0 - t * dy)
            if d < best[0]:
                best = (d, s, self.lid[k + 1])
        return best


def along(path, fx, pts):
    """各エポックの道のり s。使えないエポックは None。"""
    out, prev, pt = [], 0.0, None
    for f, p in zip(fx, pts):
        if f is None:
            out.append(None)
            continue
        dt = 1 if pt is None else f["t"] - pt
        q = p if p and p[3] <= 25 else (f["x"], f["y"])
        d, s, _ = path.project(q[0], q[1], prev - 30, prev + f["v"] * dt + 60)
        out.append(s)
        prev, pt = s, f["t"]
    return out


def speeds(fx, s, k):
    """窓 ±k 秒の (t, 道のりからの速さ, 位置の弦からの速さ, 同じ窓の gSpeed)。"""
    out = []
    for i in range(k, len(fx) - k):
        w = fx[i - k:i + k + 1]
        if any(f is None for f in w):
            continue
        g = (sum(f["v"] for f in w) - (w[0]["v"] + w[-1]["v"]) / 2) / (2 * k)
        vs = (s[i + k] - s[i - k]) / (2 * k)
        vc = math.dist((w[0]["x"], w[0]["y"]), (w[-1]["x"], w[-1]["y"])) / (2 * k)
        out.append((fx[i]["t"], vs, vc, g))
    return out


def error(rows, col, cond):
    d = [r[col] - r[3] for r in rows if cond(r[3])]
    if not d:
        return None
    a = sorted(map(abs, d))
    return dict(n=len(d), bias=round(sum(d) / len(d), 3), mae=round(sum(a) / len(a), 3),
                p95=round(a[int(.95 * len(a))], 3),
                rmse=round(math.sqrt(sum(x * x for x in d) / len(d)), 3),
                over_2ms_pct=round(100 * sum(1 for x in a if x > 2) / len(a), 2))


def stops(fx):
    out, i = [], 0
    while i < len(fx):
        if fx[i] and is_stop(fx[i]):
            j = i
            while j < len(fx) and fx[j] and is_stop(fx[j]):
                j += 1
            if j - i >= STOP_MIN:
                out.append((i, j))
            i = j
        else:
            i += 1
    return out


def road_label(name, ref):
    """OSM の名称と番号から、図と表に出す短い呼び名。"""
    if name.startswith("国道"):
        return name
    if ref:
        return "道道%s号" % ref.replace(";", "・")
    return name


def road_names(sections):
    """統合版の区間（出所つき）から、道路の呼び名ごとの [(s0, s1, 呼び名)]。"""
    out = []
    for s0, s1, k in sections:
        n = road_label(k[1], k[2])
        if out and out[-1][2] == n and s0 - out[-1][1] < 150:
            out[-1][1] = s1
        elif n and s1 - s0 > 1:
            out.append([s0, s1, n])
    return [(a, b, n) for a, b, n in out if b - a >= 100]


def main():
    mapdir, csv_path, seg_path, outdir, figdir = sys.argv[1:6]
    proj, nets = maps.load(mapdir)
    rows = trip.read_csv(csv_path, proj)
    with open(os.path.join(outdir, "match.json")) as f:
        M = json.load(f)
    with open(os.path.join(outdir, "match-fused.json")) as f:
        fused = {p["name"]: p["maps"]["union"] for p in json.load(f)["parts"]}
    bus = [p for p in M["parts"] if p["kind"] == "bus"]
    for p in bus:
        p["maps"][REF] = fused[p["name"]]
    data = {}
    for p in bus:
        fx = trip.fixes(rows, p["t0"], p["t1"], "bus")
        d = data[p["name"]] = dict(fx=fx, path={}, s={})
        for m, mr in p["maps"].items():
            d["path"][m] = Path(mr["lines"])
            d["s"][m] = along(d["path"][m], fx, mr["pts"])
    ref = data["bus1"]["path"][REF]
    out = dict(parts={}, ref_length_m=round(ref.length))

    for name, d in data.items():
        fx = d["fx"]
        good = [f for f in fx if f]
        r = out["parts"][name] = dict(
            seconds=fx[-1]["t"] - fx[0]["t"], usable=len(good),
            doppler_integral_m=round(sum(f["v"] for f in good)),
            doppler_integral_moving_m=round(sum(f["v"] for f in good if not is_stop(f))),
            raw_polyline_m=round(sum(math.dist((a["x"], a["y"]), (b["x"], b["y"]))
                                     for a, b in zip(good, good[1:]))),
            maps={})
        for m, path in d["path"].items():
            s = d["s"][m]
            mr = r["maps"][m] = dict(path_m=round(path.length), gap_m=round(path.gap_m),
                                     s_end=round([x for x in s if x is not None][-1]), windows={})
            for k in (1, 2, 5):
                sp = speeds(fx, s, k)
                mr["windows"][k] = dict(
                    path_moving=error(sp, 1, lambda g: g >= 1), chord_moving=error(sp, 2, lambda g: g >= 1),
                    path_stopped=error(sp, 1, lambda g: g < .3), chord_stopped=error(sp, 2, lambda g: g < .3))
        # 参照の道のり（往路の OSM の線）
        sref, dref, prev = [], [], None
        for i, f in enumerate(fx):
            if f is None:
                sref.append(None)
                dref.append(None)
                continue
            if name == "bus1":
                sref.append(d["s"][REF][i])
                dref.append(0.0)
                continue
            if prev is None:
                q = ref.project(f["x"], f["y"])
            else:
                q = ref.project(f["x"], f["y"], prev - f["v"] - 60, prev + 30)
                if q[0] > 40:
                    q2 = ref.project(f["x"], f["y"])
                    if q2[0] < 30:
                        q = q2
            dref.append(q[0])
            sref.append(q[1] if q[0] <= 40 else None)
            if q[0] <= 40:
                prev = q[1]
        d["sref"] = sref
        valid = [x for x in dref if x is not None]
        r["within_40m_of_outbound_pct"] = round(100 * sum(1 for x in valid if x <= 40) / len(valid), 1)
        off, cur = [], None
        for i, x in enumerate(dref):
            if x is not None and x > 40:
                if cur and i - cur[1] <= 3:
                    cur[1] = i
                else:
                    cur = [i, i]
                    off.append(cur)
        r["off_outbound"] = [(trip.hms(fx[a]["t"]), trip.hms(fx[b]["t"]),
                              round(max(x for x in dref[a:b + 1] if x is not None))) for a, b in off if b - a > 5]
        st = []
        for i, j in stops(fx):
            mid = (i + j) // 2
            f = fx[mid]
            st.append(dict(start=trip.hms(fx[i]["t"]), dur=j - i,
                           s_own=round(d["s"][REF][mid]),
                           s_ref=None if sref[mid] is None else round(sref[mid])))
        r["stops"] = st
        r["stop_seconds"] = sum(x["dur"] for x in st)
        mv = [f["v"] for f in good if not is_stop(f)]
        r["mean_kmh"] = round(3.6 * r["doppler_integral_m"] / len(good), 1)
        r["moving_mean_kmh"] = round(3.6 * sum(mv) / len(mv), 1)
        r["max_kmh"] = round(3.6 * max(mv), 1)
        # 区間の表（参照の道のりで 2 km ごと）
        bins = []
        for b in range(int(ref.length // BIN) + 1):
            idx = [i for i, x in enumerate(sref) if x is not None and b * BIN <= x < (b + 1) * BIN]
            if len(idx) < 10:
                continue
            v = [fx[i]["v"] for i in idx]
            nstop = sum(1 for i in idx if is_stop(fx[i]))
            a, z = min(idx), max(idx)
            row = dict(km=[b * BIN / 1000, round(min((b + 1) * BIN, ref.length) / 1000, 1)],
                       first=trip.hms(fx[a]["t"]), seconds=len(idx),
                       stopped=nstop,
                       mean_kmh=round(3.6 * sum(v) / len(v), 1), max_kmh=round(3.6 * max(v), 1),
                       doppler_m=round(sum(v)),
                       raw_m=round(sum(math.dist((fx[i]["x"], fx[i]["y"]), (fx[i + 1]["x"], fx[i + 1]["y"]))
                                       for i in idx if i + 1 < len(fx) and fx[i + 1])))
            for m in d["s"]:
                s = [d["s"][m][i] for i in idx]
                row["path_" + m] = round(sum(d["s"][m][i + 1] - d["s"][m][i] for i in idx
                                             if i + 1 < len(fx) and d["s"][m][i + 1] is not None
                                             and d["s"][m][i] is not None))
            bins.append(row)
        r["bins"] = bins
        if name != "bus1":                    # 往路の停車と 40 m 以内で重なる停車
            o = [x["s_ref"] for x in out["parts"]["bus1"]["stops"] if x["s_ref"] is not None]
            r["stops_near_outbound_40m"] = sum(1 for x in st if x["s_ref"] is not None
                                               and any(abs(x["s_ref"] - y) <= 40 for y in o))
        r["roads"] = road_names(fused[name]["sections"])

    with open(os.path.join(outdir, "speed.json"), "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    with open(os.path.join(outdir, "speed-profile.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["part", "jst", "gSpeed_mps", "sAcc_mps", "s_osm_m", "s_bvmap_m", "s_union_m", "s_ref_m"])
        for name, d in data.items():
            for i, q in enumerate(d["fx"]):
                if q:
                    w.writerow([name, trip.hms(q["t"]), q["rawv"], "" if q["sacc"] is None else q["sacc"], round(d["s"]["osm"][i], 1),
                                round(d["s"]["bvmap"][i], 1), round(d["s"][REF][i], 1),
                                "" if d["sref"][i] is None else round(d["sref"][i], 1)])
    figures(figdir, data, out, ref.length)
    show = {n: {k: v for k, v in r.items() if k not in ("stops", "bins")} for n, r in out["parts"].items()}
    print(json.dumps(show, ensure_ascii=False))
    for n, r in out["parts"].items():
        print(n, "stops", [(x["start"], x["dur"], x["s_ref"]) for x in r["stops"]])
        for b in r["bins"]:
            print(b)


def speed_figure(figdir, data, out, L):
    xt = [(k * 1000, "%d" % k) for k in range(0, int(L // 1000) + 1, 2)]
    c = svg.Chart(1000, 640, "路線バスの速度と停車（岩見沢と幾春別の間、2026-12-05）",
                  "道のりは往路の起点から、OSM と国土地理院の地図を合わせた線に沿う。道路名は OSM の属性。速度は受信機の gSpeed。"
                  "© OpenStreetMap contributors、国土地理院最適化ベクトルタイル")
    left, right = 56, 16
    X = lambda v: left + v / L * (c.w - left - right)
    c.text(left, 50, "← 岩見沢", 12, svg.INK)
    c.text(c.w - right, 50, "幾春別 →", 12, svg.INK, anchor="end")
    for i, (s0, s1, n) in enumerate(out["parts"]["bus1"]["roads"]):
        x0, w = X(s0), X(s1) - X(s0)
        c.rect(x0 + 1, 58, max(1.0, w - 2), 18, svg.BAND, "%s（%.1f–%.1f km）" % (n, s0 / 1000, s1 / 1000))
        short = n.replace("道道", "道道 ").replace("号", "")
        for label in (n, short.split()[-1]):
            if sum(11 if ord(ch) > 255 else 6.5 for ch in label) < w - 4:
                c.text(x0 + w / 2, 71, label, 11, svg.INK, anchor="middle")
                break
    for k, (name, label) in enumerate((("bus1", "往路 09:30 発（左から右へ）"), ("bus2", "復路 17:01 発（右から左へ）"))):
        top, h = 108 + k * 260, 160
        X, Y = c.panel(top, h, (0, L), (0, 65), xt, range(0, 61, 20), label, "km/h")
        long = sorted((st for st in out["parts"][name]["stops"]
                       if st["dur"] >= LONG_STOP and st["s_ref"] is not None), key=lambda st: st["s_ref"])
        d, seg, last = data[name], [], None
        for f, s in zip(d["fx"], d["sref"]):
            if f is None or s is None or (last is not None and abs(s - last) > 200):
                c.poly(seg, svg.BLUE, 1.3)
                seg = []
            if f and s is not None:
                seg.append((X(s), Y(3.6 * f["v"])))
                last = s
        c.poly(seg, svg.BLUE, 1.3)
        for st in out["parts"][name]["stops"]:
            if st["s_ref"] is not None and st["dur"] < LONG_STOP:
                c.line(X(st["s_ref"]), Y(0) - 5, X(st["s_ref"]), Y(0) + 1, svg.MUTED, 1.5)
        rows = [-1e9] * 4
        for st in long:
            x = X(st["s_ref"])
            text = "%d秒" % st["dur"]
            row = next((i for i, end in enumerate(rows) if x - 15 > end), 3)
            rows[row] = x + 15
            ly = top + h + 34 + row * 13
            c.line(x, Y(0), x, Y(0) + 4, svg.ORANGE, 1)
            c.line(x, top + h + 19, x, ly - 10, svg.ORANGE, 0.8, "2 2")
            c.dot(x, Y(0), 4.5, svg.ORANGE, "%s から %d 秒" % (st["start"], st["dur"]))
            c.text(x, ly, text, 10.5, svg.INK, anchor="middle")
    c.dot(left + 6, c.h - 32, 4.5, svg.ORANGE)
    c.text(left + 16, c.h - 28, "30 秒以上の停車（秒数）", 11, svg.INK)
    c.line(left + 190, c.h - 37, left + 190, c.h - 27, svg.MUTED, 1.5)
    c.text(left + 198, c.h - 28, "5〜29 秒の停車", 11, svg.INK)
    c.text(left + 320, c.h - 28, "横軸は km。復路の線の切れは、回り込みを往路の道のりに写せない所", 11)
    c.save(os.path.join(figdir, "trip-2026-12-05-bus-speed.svg"))


def figures(figdir, data, out, L):
    os.makedirs(figdir, exist_ok=True)
    xt = [(k * 1000, "%d" % k) for k in range(0, int(L // 1000) + 1, 2)]
    speed_figure(figdir, data, out, L)

    c = svg.Chart(960, 540, "線に沿った道のりと、受信機の速度の積算の差（2 km ごと）",
                  "(道のり − gSpeed の積算) / gSpeed の積算。道路の中心線は、バスの実際の走行線ではない。"
                  "© OpenStreetMap contributors、国土地理院最適化ベクトルタイル")
    c.legend(520, 24, [(svg.BLUE, "OSM"), (svg.ORANGE, "bvmap"), (svg.AQUA, "統合")])
    for k, (name, label) in enumerate((("bus1", "往路"), ("bus2", "復路"))):
        X, Y = c.panel(60 + k * 235, 170, (0, L), (-10, 8), xt, range(-10, 9, 2), label, "%")
        for b in out["parts"][name]["bins"]:
            if b["doppler_m"] < 500:
                continue
            x0, x1 = X(b["km"][0] * 1000), X(b["km"][1] * 1000)
            w = (x1 - x0) * .24
            for j, (m, col) in enumerate((("osm", svg.BLUE), ("bvmap", svg.ORANGE), (REF, svg.AQUA))):
                e = 100 * (b["path_" + m] - b["doppler_m"]) / b["doppler_m"]
                c.bar((x0 + x1) / 2 - 1.5 * w - 2 + j * (w + 2), Y(0), Y(max(-10, min(8, e))), w, col,
                      "%s %g–%g km: %+.1f %%" % (m, *b["km"], e))
    c.save(os.path.join(figdir, "trip-2026-12-05-bus-distance.svg"))


if __name__ == "__main__":
    main()
