#!/usr/bin/env python3
"""素朴なロガーの原型：UBX を blocking I/O で受け、NAV-PVT を RAM に貯めて
まとめて追記＋fsync する（design.md の「記録」）。

まだ載せていないもの：起動時の受信機設定（CFG-MSG/PRT/RATE）、
NAV-TIMEGPS の定期問い合わせ、ファイル名の仮名→正名、システム時計合わせ。
いまは「受信 → 解読 → 記録」の素の重さを測るためのもの。

  python3 zlogger.py DEVICE OUTDIR [--flush 60] [--stats stats.json]

- 読みは select でタイムアウト 3 秒（NAV-PVT が 3 秒来なければ「途絶」を
  数える。実機版ではここで tcflush → close → open → 再設定）
- 記録するのはチェックサムの合った NAV-PVT フレームそのまま
  （84 バイト版も 92 バイト版も）。他のクラスは数えるだけ
- SIGTERM / SIGINT で残りを書き出し、統計を JSON で出して終わる
"""
import argparse
import json
import os
import resource
import select
import signal
import struct
import sys
import termios
import time
import tty

SYNC = b"\xb5\x62"


def checksum(data):
    a = b = 0
    for x in data:
        a = (a + x) & 0xFF
        b = (b + a) & 0xFF
    return a, b


def open_raw(path):
    fd = os.open(path, os.O_RDWR | os.O_NOCTTY)
    if os.isatty(fd):
        tty.setraw(fd)
        termios.tcflush(fd, termios.TCIOFLUSH)
    return fd


class Scanner:
    """バイト列から UBX フレームを切り出す（再同期つき）。"""

    def __init__(self):
        self.buf = bytearray()
        self.bad = 0
        self.skipped = 0

    def feed(self, data):
        self.buf += data
        out = []
        buf = self.buf
        i = 0
        while True:
            j = buf.find(SYNC, i)
            if j < 0:
                keep = 1 if buf[-1:] == b"\xb5" else 0
                self.skipped += len(buf) - i - keep
                i = len(buf) - keep
                break
            self.skipped += j - i
            if j + 6 > len(buf):
                i = j
                break
            length = struct.unpack_from("<H", buf, j + 4)[0]
            end = j + 8 + length
            if length > 1024:  # あり得ない長さ＝偽の同期
                self.bad += 1
                i = j + 1
                continue
            if end > len(buf):
                i = j
                break
            if checksum(buf[j + 2:end - 2]) == (buf[end - 2], buf[end - 1]):
                out.append(bytes(buf[j:end]))
                i = end
            else:
                self.bad += 1
                i = j + 1
        del buf[:i]
        return out


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("device")
    p.add_argument("outdir")
    p.add_argument("--flush", type=float, default=60.0, help="まとめ書きの間隔（秒）")
    p.add_argument("--stats", help="終了時の統計 JSON の出力先")
    a = p.parse_args()

    os.makedirs(a.outdir, exist_ok=True)
    name = os.path.join(a.outdir, time.strftime("boot-%Y%m%dT%H%M%S.ubx", time.gmtime()))
    out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    fd = open_raw(a.device)
    sc = Scanner()
    pending = bytearray()
    st = dict(file=name, flush_s=a.flush, pvt=0, other=0, gaps=0, flushes=0,
              bytes_written=0, fsync_ms=[], write_ms=[], reads=0)
    stop = False

    def on_signal(*_):
        nonlocal stop
        stop = True
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    def flush():
        if not pending:
            return
        t0 = time.monotonic()
        os.write(out, pending)
        t1 = time.monotonic()
        os.fsync(out)
        t2 = time.monotonic()
        st["write_ms"].append(round((t1 - t0) * 1000, 3))
        st["fsync_ms"].append(round((t2 - t1) * 1000, 3))
        st["bytes_written"] += len(pending)
        st["flushes"] += 1
        pending.clear()

    t_start = time.monotonic()
    r0 = resource.getrusage(resource.RUSAGE_SELF)
    last_flush = last_pvt = time.monotonic()
    while not stop:
        try:
            ready, _, _ = select.select([fd], [], [], 3.0)
        except InterruptedError:
            continue
        now = time.monotonic()
        if not ready:
            if now - last_pvt >= 3.0:
                st["gaps"] += 1
                last_pvt = now
            continue
        try:
            data = os.read(fd, 4096)
        except OSError:  # 受信機（pty の相手）が消えた。実機版では開き直す
            st["device_lost"] = True
            break
        st["reads"] += 1
        if not data:
            st["device_lost"] = True
            break
        for f in sc.feed(data):
            if f[2] == 0x01 and f[3] == 0x07:
                pending += f
                st["pvt"] += 1
                last_pvt = now
            else:
                st["other"] += 1
        if now - last_flush >= a.flush:
            flush()
            last_flush = now
    flush()
    os.close(out)
    r1 = resource.getrusage(resource.RUSAGE_SELF)
    el = time.monotonic() - t_start
    st.update(
        elapsed_s=round(el, 1), bad_frames=sc.bad, skipped_bytes=sc.skipped,
        cpu_user_s=round(r1.ru_utime - r0.ru_utime, 3),
        cpu_sys_s=round(r1.ru_stime - r0.ru_stime, 3),
        cpu_pct=round(100 * ((r1.ru_utime - r0.ru_utime) + (r1.ru_stime - r0.ru_stime)) / el, 3),
        cpu_ms_per_epoch=round(1000 * ((r1.ru_utime - r0.ru_utime) + (r1.ru_stime - r0.ru_stime)) / max(1, st["pvt"]), 3),
        maxrss_kb=r1.ru_maxrss, vol_ctxsw=r1.ru_nvcsw - r0.ru_nvcsw)
    for k in ("fsync_ms", "write_ms"):
        v = sorted(st[k])
        st[k] = dict(n=len(v), median=v[len(v) // 2] if v else None,
                     max=v[-1] if v else None, min=v[0] if v else None)
    js = json.dumps(st, ensure_ascii=False, indent=1)
    if a.stats:
        with open(a.stats, "w") as f:
            f.write(js)
    print(js, file=sys.stderr)


if __name__ == "__main__":
    main()
