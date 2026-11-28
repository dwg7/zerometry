#!/usr/bin/env python3
"""tests/fixtures の受信記録を、到着時刻どおりに pty へ流し直す。

  python3 replay_ubx.py tests/fixtures/power-cycle [--speed 1] [--loop N]
  → 標準出力の 1 行目に pty の名前（/dev/pts/N）を出し、流し終えたら閉じる

NAME.ubx のバイト列を NAME-arrival.tsv の t_ms と offset・len に従って
書き込む（同じ t_ms の行はまとめて 1 回で書く。実機の 1 回の読み出しに
相当）。--speed は時間の縮め（10 なら 10 倍速）。--loop で繰り返す
（iTOW は繰り返しのたびに巻き戻る）。

データの位置・高さ・速度は合成値（tests/fixtures/README.md）。
"""
import argparse
import os
import pty
import sys
import time
import tty


def load(base):
    data = open(base + ".ubx", "rb").read()
    rows = []
    with open(base + "-arrival.tsv") as f:
        next(f)
        for line in f:
            _, t, off, n, _kind = line.rstrip("\n").split("\t")[:5]
            rows.append((int(t), int(off), int(n)))
    chunks = []  # (t_ms, bytes)
    for t, off, n in rows:
        if chunks and chunks[-1][0] == t:
            chunks[-1] = (t, chunks[-1][1] + data[off:off + n])
        else:
            chunks.append((t, data[off:off + n]))
    return chunks


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("base", help="例: tests/fixtures/power-cycle（拡張子なし）")
    p.add_argument("--speed", type=float, default=1.0)
    p.add_argument("--loop", type=int, default=1)
    p.add_argument("--hold", type=float, default=2.0, help="流し終えてから閉じるまでの秒")
    a = p.parse_args()
    chunks = load(a.base)
    span = chunks[-1][0] + 1000

    master, slave = pty.openpty()
    tty.setraw(slave)
    print(os.ttyname(slave), flush=True)
    time.sleep(1.0)  # 読み手が開くのを待つ
    t0 = time.monotonic()
    for k in range(a.loop):
        for t, b in chunks:
            target = t0 + (k * span + t) / 1000.0 / a.speed
            d = target - time.monotonic()
            if d > 0:
                time.sleep(d)
            os.write(master, b)
    time.sleep(a.hold)
    os.close(master)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
