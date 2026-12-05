#!/usr/bin/env python3
"""1 分ごとの概況（位置の値は出さない）。

  python3 overview.py ARCHIVE_DIR BOOT [--bin 60]
"""
import argparse
from collections import defaultdict

from load import load, jst, pct


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("directory")
    p.add_argument("boot", type=int)
    p.add_argument("--bin", type=int, default=60)
    a = p.parse_args()
    ep, st = load(a.directory, a.boot)
    print(st, len(ep), jst(ep[0]["unix"]), jst(ep[-1]["unix"]))
    bins = defaultdict(list)
    for e in ep:
        bins[int(e["unix"] // a.bin) * a.bin].append(e)
    print("time   n  3d% 2d% hAcc50 sv50 vMed vMax sAcc50 hMSL50")
    for t, es in sorted(bins.items()):
        g = [e for e in es if e["fix3d"]]
        two = [e for e in es if e["gnssFixOK"] and e["fixType"] == 2]
        v = [e["v"] for e in es if e["v"] is not None]
        f = lambda x, d=1: "-" if x is None else f"{x:.{d}f}"
        print(jst(t, False), len(es), round(100 * len(g) / len(es)), round(100 * len(two) / len(es)),
              f(pct([e["hAcc"] / 1000 for e in g], .5)), pct([e["numSV"] for e in es], .5),
              f(pct(v, .5)), f(max(v) if v else None),
              f(pct([e["sAcc"] / 1000 for e in es if e["posok"]], .5)),
              f(pct([e["hMSL"] / 1000 for e in g], .5), 0))


if __name__ == "__main__":
    main()
