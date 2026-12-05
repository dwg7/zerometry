#!/usr/bin/env python3
"""移動手段ごとの受信の様子と、速さ・進行方向の使える条件（集計値だけを出す）。

  python3 modes.py ARCHIVE_DIR BOOT SEGMENTS.json

SEGMENTS.json は非公開の入力：{"date": "YYYY-MM-DD",
"segments": [{"start": "HH:MM:SS", "end": "HH:MM:SS", "mode": "名前",
              "static": true（止まっていたとみなす区間。省略可）}], "public": {...}}
区間の端は両端を含む。区間と行動の対応は人が決める。
"""
import argparse
import json
import math
from collections import OrderedDict

from load import load, jst, pct, unix_of, dist_m


def read_segments(path, ep):
    cfg = json.load(open(path, encoding="utf-8"))
    for s in cfg["segments"]:
        lo, hi = unix_of(cfg["date"], s["start"]), unix_of(cfg["date"], s["end"])
        s["idx"] = [i for i, e in enumerate(ep) if lo <= round(e["unix"]) <= hi]
    return cfg


def bearing(a, b):
    dx = (b["lon"] - a["lon"]) * math.cos(math.radians(a["lat"] * 1e-7))
    return math.degrees(math.atan2(dx, b["lat"] - a["lat"])) % 360


def head_ok(e):
    """receiver-manual.md 3.1 の headMot の条件。"""
    return e["spdok"] and e["gSpeed"] > 1500 and e["gSpeed"] > 3 * e["sAcc"]


def chord(ep, i, half):
    """前後 half 秒の位置（どちらも 3D、時刻が連続）。なければ None。"""
    if i - half < 0 or i + half >= len(ep):
        return None
    a, b = ep[i - half], ep[i + half]
    if not (a["fix3d"] and b["fix3d"]) or abs(b["unix"] - a["unix"] - 2 * half) > .5:
        return None
    return a, b


def f(x, d=1):
    return "-" if x is None else f"{x:.{d}f}"


def share(num, den):
    return "-" if not den else f"{100 * num / den:.1f}%"


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("directory")
    p.add_argument("boot", type=int)
    p.add_argument("segments")
    a = p.parse_args()
    ep, _ = load(a.directory, a.boot)
    cfg = read_segments(a.segments, ep)
    modes = OrderedDict()
    for s in cfg["segments"]:
        m = modes.setdefault(s["mode"], dict(idx=[], static=s.get("static", False)))
        m["idx"] += s["idx"]

    print("## 手段ごとの受信")
    print("mode | 秒 | 3D | 2D | なし | hAcc p50/p95 (3D) | sv p50 | sAcc p50/p95 | v p50/max")
    for name, m in modes.items():
        es = [ep[i] for i in m["idx"]]
        n = len(es)
        g = [e for e in es if e["fix3d"]]
        two = sum(e["posok"] and not e["fix3d"] for e in es)
        h = [e["hAcc"] / 1000 for e in g]
        sa = [e["sAcc"] / 1000 for e in es if e["spdok"]]
        v = [e["v"] for e in es if e["v"] is not None]
        print(name, "|", n, "|", share(len(g), n), "|", share(two, n), "|",
              share(n - len(g) - two, n), "|", f(pct(h, .5)), "/", f(pct(h, .95)), "|",
              pct([e["numSV"] for e in es], .5), "|", f(pct(sa, .5), 2), "/", f(pct(sa, .95), 2), "|",
              f(pct(v, .5)), "/", f(max(v) if v else None))

    print("\n## headMot の条件と、位置から出した向き（前後 3 秒の弦、弦が 8 m 超のとき）との差")
    print("mode | 位置あり | v>1.5 | 条件成立 | 比べた数 | 差 p50/p90/p95 (度) | 30 度超")
    for name, m in modes.items():
        pos = [i for i in m["idx"] if ep[i]["posok"]]
        fast = sum(ep[i]["spdok"] and ep[i]["gSpeed"] > 1500 for i in pos)
        ok = [i for i in pos if head_ok(ep[i])]
        diff = []
        for i in ok:
            c = chord(ep, i, 3)
            if c and dist_m(*c) > 8:
                d = (ep[i]["headMot"] * 1e-5 - bearing(*c) + 180) % 360 - 180
                diff.append(abs(d))
        print(name, "|", len(pos), "|", share(fast, len(pos)), "|", share(len(ok), len(pos)), "|",
              len(diff), "|", f(pct(diff, .5)), "/", f(pct(diff, .9)), "/", f(pct(diff, .95)), "|",
              share(sum(d > 30 for d in diff), len(diff)))

    print("\n## 速さと、位置の差分（前後 1 秒）から出した速さの差（3D）")
    print("mode | 数 | 差の絶対値 p50/p95 (m/s) | 差が 2×sAcc 以内")
    for name, m in modes.items():
        d, inside = [], 0
        for i in m["idx"]:
            c = chord(ep, i, 1)
            if c and ep[i]["spdok"]:
                x = abs(ep[i]["v"] - dist_m(*c) / 2)
                d.append(x)
                inside += x <= 2 * ep[i]["sAcc"] / 1000
        print(name, "|", len(d), "|", f(pct(d, .5), 2), "/", f(pct(d, .95), 2), "|", share(inside, len(d)))

    print("\n## 止まっていたとみなす区間で、速さが動きに見える割合（条件の比較）")
    static = [ep[i] for m in modes.values() if m["static"] for i in m["idx"]]
    moving = [ep[i] for name, m in modes.items() if not m["static"] and ("徒歩" in name) for i in m["idx"]]
    ride = [ep[i] for name, m in modes.items() if ("鉄道" in name or "バス" in name) and not m["static"] for i in m["idx"]]
    filters = OrderedDict([
        ("3.1 節（位置の条件＋psm0）", lambda e: e["spdok"]),
        ("＋fixType=3", lambda e: e["spdok"] and e["fixType"] == 3),
        ("＋sAcc<1", lambda e: e["spdok"] and e["sAcc"] < 1000),
        ("＋sAcc<2", lambda e: e["spdok"] and e["sAcc"] < 2000),
        ("＋numSV>=6", lambda e: e["spdok"] and e["numSV"] >= 6),
        ("headMot の条件", head_ok),
        ("headMot の条件＋sAcc<1", lambda e: head_ok(e) and e["sAcc"] < 1000),
    ])
    print("条件 | 静止: 残る数 | v>1.5 | v>3 | v 最大 || 徒歩: 残る割合(全エポック比) || 乗車: 残る割合")
    for name, fn in filters.items():
        s = [e for e in static if fn(e)]
        mv = sum(map(fn, moving))
        rd = sum(map(fn, ride))
        print(name, "|", len(s), "|", sum(e["v"] > 1.5 for e in s), "|", sum(e["v"] > 3 for e in s), "|",
              f(max((e["v"] for e in s), default=None)), "||", share(mv, len(moving)), "||", share(rd, len(ride)))
    print("静止の全エポック", len(static), "徒歩", len(moving), "乗車", len(ride))
    indoor = [ep[i] for name, m in modes.items() if not m["static"] and ("屋内" in name or "欠測" in name) for i in m["idx"]]
    print("\n条件 | 止まっていたと決められない屋内・欠測の区間: 残る数 | v>3 | v>10 | v 最大")
    for name, fn in filters.items():
        s = [e for e in indoor if fn(e)]
        print(name, "|", len(s), "|", sum(e["v"] > 3 for e in s), "|", sum(e["v"] > 10 for e in s), "|",
              f(max((e["v"] for e in s), default=None)))

    print("\n## headMot の速さのしきい値を変えた場合（gSpeed > t かつ > 3×sAcc）")
    print("t | 徒歩: 成立の割合 | 弦との差 p50/p90 (度) | 30 度超 | 静止: 成立数 | 屋内・欠測: 成立数")
    wi = [i for name, m in modes.items() if not m["static"] and "徒歩" in name for i in m["idx"]]
    for t in (0.8, 1.0, 1.2, 1.5):
        cond = lambda e: e["spdok"] and e["gSpeed"] > t * 1000 and e["gSpeed"] > 3 * e["sAcc"]
        ok = [i for i in wi if cond(ep[i])]
        diff = []
        for i in ok:
            c = chord(ep, i, 3)
            if c and dist_m(*c) > 6 * t * .7:
                diff.append(abs((ep[i]["headMot"] * 1e-5 - bearing(*c) + 180) % 360 - 180))
        print(t, "|", share(len(ok), len(wi)), "|", f(pct(diff, .5)), "/", f(pct(diff, .9)), "|",
              share(sum(d > 30 for d in diff), len(diff)), "|", sum(map(cond, static)), "|",
              sum(map(cond, indoor)))

    print("\n## 3D が 10 秒以上なかった区間")
    print("開始 | 長さ(秒) | 直前の区分 | 3D 復帰後に hAcc<10 m まで(秒) | 復帰直後の hAcc")
    where = {}
    for s in cfg["segments"]:
        for i in s["idx"]:
            where[i] = s["mode"]
    i = 0
    while i < len(ep):
        if ep[i]["fix3d"]:
            i += 1
            continue
        j = i
        while j < len(ep) and not ep[j]["fix3d"]:
            j += 1
        if j - i >= 10:
            k = j
            while k < len(ep) and not (ep[k]["fix3d"] and ep[k]["hAcc"] < 10000):
                k += 1
            print(jst(ep[i]["unix"]), "|", j - i, "|", where.get(i - 1, "-"), "→", where.get(j, "-"), "|",
                  k - j if j < len(ep) and k < len(ep) else "-", "|",
                  f(ep[j]["hAcc"] / 1000) if j < len(ep) else "-")
        i = j

    print("\n## 止まっている区間の位置の散らばり（区間の中央値からの距離）")
    print("区間 | mode | 数 | p50 / p95 / 最大 (m) | hAcc p50 | ずれが hAcc 以内")
    for s in cfg["segments"]:
        if not s.get("static"):
            continue
        es = [ep[i] for i in s["idx"] if ep[i]["fix3d"]]
        if len(es) < 60:
            print(s["start"], s["mode"], "3D が少ない", len(es))
            continue
        c = dict(lat=pct([e["lat"] for e in es], .5), lon=pct([e["lon"] for e in es], .5))
        r = [dist_m(c, e) for e in es]
        print(s["start"], "|", s["mode"], "|", len(es), "|", f(pct(r, .5)), "/", f(pct(r, .95)), "/", f(max(r)), "|",
              f(pct([e["hAcc"] / 1000 for e in es], .5)), "|",
              share(sum(x <= e["hAcc"] / 1000 for x, e in zip(r, es)), len(es)))


if __name__ == "__main__":
    main()
