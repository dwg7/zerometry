#!/usr/bin/env python3
"""zlogger を変えずに、受けたフレームの到着時刻を横に記録する（計測用）。

  python3 arrival_log.py --log /run/zm-measure/arrival.tsv -- DEVICE OUTDIR [zlogger の引数]
  python3 arrival_log.py --summarize /run/zm-measure/arrival.tsv

zlogger の Link.read_frames を包み、届いたフレームごとに 1 行の TSV を書く。
位置の欄は書かない（時刻・フラグ・間隔だけ）。ただし UTC を含むので、
生の出力はリポジトリに入れない。書き先は SD を避けて tmpfs にする
（SD への書き込みの計測を乱さないため。電源を切ると消える）。
**/dev/shm には置かない**：systemd-logind の RemoveIPC が、一般ユーザーの
ログアウト時にそのユーザーの /dev/shm のファイルを消す（2026-12-04 に
実際に失った）。systemd-run なら次のようにする：
  -p RuntimeDirectory=zm-measure -p RuntimeDirectoryPreserve=yes
  -p "ExecStopPost=/bin/cp /run/zm-measure/arrival.tsv /保存先/arrival.tsv"

到着の遅れ ＝ ホストの時計 −（UTC＋nano）。fullyResolved の行だけで計算する。
ホストの時計が NTP に同期していて、--set-clock を付けていないことが前提。
1 回の読み出しで複数のフレームが届くと、同じ到着時刻になる（backlog の列）。
"""

import os
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import zlogger  # noqa: E402

COLS = "t_mono t_sys cls id backlog itow valid fixtype flags numsv delay_ms".split()


def record(argv):
    if len(argv) < 3 or argv[0] != "--log" or "--" not in argv:
        sys.exit(__doc__)
    out = open(argv[1], "w")
    out.write("\t".join(COLS) + "\n")
    rest = argv[argv.index("--") + 1:]
    orig = zlogger.Link.read_frames
    last_flush = [time.monotonic()]

    def read_frames(self, timeout):
        frames = orig(self, timeout)
        if not frames:
            return frames
        mono, now = time.monotonic(), time.time()
        for n, f in enumerate(frames):
            cls, mid = f[2], f[3]
            extra = ["", "", "", "", "", ""]
            if cls == zlogger.NAV and mid == zlogger.NAV_PVT:
                itow, valid, _, unix = zlogger.pvt_time(f)
                p = f[6:-2]
                fixtype, flags, numsv = struct.unpack_from("<BBxB", p, 20)
                delay = "" if unix is None else f"{(now - unix) * 1000:.1f}"
                extra = [itow, valid, fixtype, flags, numsv, delay]
            out.write("\t".join(map(str, [f"{mono:.4f}", f"{now:.4f}", cls, mid, len(frames) - n - 1] + extra)) + "\n")
        if mono - last_flush[0] >= 10:
            out.flush()
            last_flush[0] = mono
        return frames

    zlogger.Link.read_frames = read_frames
    sys.argv = ["zlogger"] + rest
    try:
        zlogger.main()
    finally:
        out.close()


def quantiles(v):
    if not v:
        return "n=0"
    v = sorted(v)
    q = lambda f: v[round((len(v) - 1) * f)]
    return f"n={len(v)} min={v[0]:.1f} median={q(.5):.1f} p95={q(.95):.1f} max={v[-1]:.1f}"


def summarize(path):
    rows = [l.rstrip("\n").split("\t") for l in open(path)][1:]
    pvt = [r for r in rows if r[2] == str(zlogger.NAV) and r[3] == str(zlogger.NAV_PVT) and r[5]]
    delay, gaps, jumps, backlog = {"3d": [], "other": []}, [], [], 0
    prev = None
    for r in pvt:
        mono, itow = float(r[0]), int(r[5])
        if int(r[4]) > 0:
            backlog += 1
        if r[10] and int(r[4]) == 0:  # 溜まった読み出しの行は遅れに入れない
            delay["3d" if r[7] == "3" and int(r[8]) & 1 else "other"].append(float(r[10]))
        if prev:
            gaps.append((mono - prev[0]) * 1000)
            d = itow - prev[1]
            if not 990 <= d <= 1010:
                jumps.append(d)
        prev = (mono, itow)
    print("NAV-PVT", len(pvt), "backlog_rows", backlog)
    print("arrival interval ms:", quantiles(gaps))
    print("delay ms (3D, fullyResolved):", quantiles(delay["3d"]))
    print("delay ms (not 3D, fullyResolved):", quantiles(delay["other"]))
    print("iTOW steps outside 990..1010 ms:", len(jumps), jumps[:10])
    for name, col, bit in (("validTime", 6, 2), ("fullyResolved", 6, 4)):
        first = next((float(r[0]) - float(pvt[0][0]) for r in pvt if int(r[col]) & bit), None)
        print(f"first {name} after first PVT: {'-' if first is None else f'{first:.1f} s'}")
    first = next((float(r[0]) - float(pvt[0][0]) for r in pvt if r[7] == "3" and int(r[8]) & 1), None)
    print(f"first 3D after first PVT: {'-' if first is None else f'{first:.1f} s'}")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--summarize":
        summarize(sys.argv[2])
    else:
        record(sys.argv[1:])
