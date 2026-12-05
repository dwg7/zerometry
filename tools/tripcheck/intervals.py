#!/usr/bin/env python3
"""測位の状態と速さから、1 日を区間に分けて並べる（位置の値は出さない）。

  python3 intervals.py ARCHIVE_DIR BOOT [--from HH:MM:SS --to HH:MM:SS --date YYYY-MM-DD]

区分：none（gnssFixOK な 2D/3D がない）、still（速さの 11 秒中央値 < 0.5 m/s）、
walk（0.5〜2.5）、ride（> 2.5）。--min 秒より短い区間は前の区間に含める。
しきい値は区切りを探すための道具の都合で、受信機の仕様ではない。
"""
import argparse

from load import load, jst, pct, unix_of


def label(ep, i, half=5):
    w = ep[max(0, i - half):i + half + 1]
    ok = [e["v"] for e in w if e["v"] is not None]
    if len(ok) * 2 < len(w):
        return "none"
    m = pct(ok, .5)
    return "still" if m < 0.5 else "walk" if m <= 2.5 else "ride"


def runs(ep, minlen):
    out = []
    for i in range(len(ep)):
        k = label(ep, i)
        if out and out[-1][0] == k:
            out[-1][2] = i
        else:
            out.append([k, i, i])
    merged = []
    for r in out:
        if merged and (r[2] - r[1] + 1 < minlen or merged[-1][0] == r[0]):
            merged[-1][2] = r[2]
        else:
            merged.append(r)
    return merged


def describe(ep, k, a, b):
    es = ep[a:b + 1]
    g = [e for e in es if e["fix3d"]]
    v = [e["v"] for e in es if e["v"] is not None]
    dist = sum(v)
    h = pct([e["hAcc"] / 1000 for e in g], .5)
    return (f"{jst(es[0]['unix'])} {jst(es[-1]['unix'])} {k:5s} {len(es):5d}s "
            f"3d={100 * len(g) / len(es):3.0f}% hAcc={'-' if h is None else round(h, 1)} "
            f"sv={pct([e['numSV'] for e in es], .5)} vmax={max(v) if v else 0:.1f} "
            f"path={dist:.0f}m")


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("directory")
    p.add_argument("boot", type=int)
    p.add_argument("--date")
    p.add_argument("--from", dest="start")
    p.add_argument("--to", dest="end")
    p.add_argument("--min", type=int, default=20)
    a = p.parse_args()
    ep, _ = load(a.directory, a.boot)
    if a.start:
        lo, hi = unix_of(a.date, a.start), unix_of(a.date, a.end)
        ep = [e for e in ep if lo <= e["unix"] <= hi]
    for r in runs(ep, a.min):
        print(describe(ep, *r))


if __name__ == "__main__":
    main()
