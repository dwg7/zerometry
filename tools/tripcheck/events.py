#!/usr/bin/env python3
"""区切り時刻の前後を、記録の側から並べる（位置の値は出さない）。

  python3 events.py ARCHIVE_DIR BOOT EVENTS.json [--step 10]

EVENTS.json は非公開の入力。{"date": "YYYY-MM-DD",
"events": [{"t": "HH:MM[:SS]", "label": "...", "before": 秒, "after": 秒}]}
各区切りについて、時刻ちょうどの前後 30 秒の状態と、窓の中を --step 秒ごとに
まとめた列（3D の割合、hAcc、衛星数、速さ、窓の先頭からの直線距離）を出す。
合否の判定は人が行う。
"""
import argparse
import json

from load import load, jst, pct, unix_of, dist_m


def row(es, origin):
    g = [e for e in es if e["fix3d"]]
    v = [e["v"] for e in es if e["v"] is not None]
    pos = [e for e in es if e["posok"]]
    h = pct([e["hAcc"] / 1000 for e in g], .5)
    d = "-" if not (pos and origin) else f"{dist_m(origin, pos[len(pos) // 2]):.0f}"
    return (f"3d={100 * len(g) / max(1, len(es)):3.0f}% hAcc={'-' if h is None else round(h, 1)} "
            f"sv={pct([e['numSV'] for e in es], .5)} "
            f"v={'-' if not v else round(pct(v, .5), 1)}/{'-' if not v else round(max(v), 1)} d={d}")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("directory")
    p.add_argument("boot", type=int)
    p.add_argument("events")
    p.add_argument("--step", type=int, default=10)
    p.add_argument("--only")
    a = p.parse_args()
    ep, _ = load(a.directory, a.boot)
    cfg = json.load(open(a.events, encoding="utf-8"))
    for n, ev in enumerate(cfg["events"]):
        if a.only and str(n) not in a.only.split(","):
            continue
        t = unix_of(cfg["date"], ev["t"])
        near = [e for e in ep if abs(e["unix"] - t) <= 30]
        print(f"\n[{n}] {ev['t']} {ev['label']}")
        if not near:
            print("  記録なし")
            continue
        print("  ±30s:", row(near, None))
        lo, hi = t - ev.get("before", 180), t + ev.get("after", 180)
        win = [e for e in ep if lo <= e["unix"] < hi]
        origin = next((e for e in win if e["posok"]), None)
        s = lo
        while s < hi:
            es = [e for e in win if s <= e["unix"] < s + a.step]
            if es:
                print("   ", jst(s), row(es, origin))
            s += a.step


if __name__ == "__main__":
    main()
