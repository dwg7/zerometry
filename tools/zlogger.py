#!/usr/bin/env python3
"""zerometry のロガー（v1、原型）。標準ライブラリだけで動く。

  python3 zlogger.py DEVICE OUTDIR [オプション]

役割（design.md の「全体構成」の 1〜3）：

1. 設定：開いたら受信バッファを捨て、ファクトシート(2) 2 節の手順を送る
   （CFG-MSG で NAV-PVT → CFG-PRT で USB を UBX のみ → CFG-RATE 1 Hz）。
   各 ACK を最大 1.5 秒待ち、なければ再送（3 回まで）。
   見張り：NAV-PVT が 3 秒来なければ tcflush → close → open → 手順を再送。
   受信機が抜けていれば 1 秒ごとに開き直しを試みる
2. 記録：NAV-PVT と NAV-TIMEGPS のフレームを、受けたまま（同期バイトと
   チェックサム込み）RAM に貯め、--flush 秒ごとに追記＋同期する。
   NAV-TIMEGPS は --timegps 秒ごとに問い合わせる（NAV-PVT に週番号がないため）
3. 時刻：最初に fullyResolved が立ったエポックで、システム時計と GNSS の
   差を記録する。--set-clock のときだけ時計を合わせる（root が要る）

ファイル（OUTDIR の下）：

- `bNNNNN-sMMM.ubx`  元記録。UBX フレームの連結。NNNNN はブート番号
  （OUTDIR/bootcount を起動ごとに 1 増やす）、MMM は --segment 秒ごとの区切り
- `bNNNNN-state.jsonl`  状態の記録。1 行 1 件の JSON（状態遷移、設定の結果、
  見張りの発動、時計の差、終了時の統計）
- `bootcount`

環境変数 RUNTIME_DIRECTORY があれば（systemd の RuntimeDirectory=）、その下の
`latest.ubx` に最新の NAV-PVT を 1 件だけ置き換えて書く。読み上げが、まとめ書き
（最大 --flush 秒の遅れ）を待たずに今の状態を知るため。RAM の上なので SD は増えない。
失敗しても記録は続ける。

状態：BOOT（設定中）→ ACQUIRING（測位待ち）→ TRACKING（gnssFixOK）
→ DEGRADED（fix 喪失、記録は継続）→ TRACKING ...

SIGTERM / SIGINT で残りを書き出して終わる。--stats で統計を JSON に出す。
"""
import argparse
import calendar
import json
import os
import re
import resource
import select
import signal
import struct
import sys
import termios
import time
import tty

SYNC = b"\xb5\x62"
NAV, ACK, CFG = 0x01, 0x05, 0x06
NAV_PVT, NAV_TIMEGPS = 0x07, 0x20

# ファクトシート(2) 2 節。順番が要点（逆だと USB が固まることがある、実測）
STARTUP = [
    ("CFG-MSG NAV-PVT", CFG, 0x01, bytes.fromhex("010701")),
    ("CFG-PRT USB UBX-only", CFG, 0x00, bytes.fromhex("0300000000000000000000000700010000000000")),
    ("CFG-RATE 1Hz", CFG, 0x08, bytes.fromhex("e80301000100")),
]
CFG_INF_UBX_USB = ("CFG-INF UBX USB", CFG, 0x02, bytes.fromhex("000000000000000700 00".replace(" ", "")))
ACK_WAIT_S, ACK_TRIES = 1.5, 3
WATCHDOG_S = 3.0
BOOT_FILE = re.compile(r"b(\d+)-")  # 起動番号を持つファイル名


def checksum(data):
    a = b = 0
    for x in data:
        a = (a + x) & 0xFF
        b = (b + a) & 0xFF
    return bytes((a, b))


def frame(cls, mid, payload=b""):
    body = bytes((cls, mid)) + struct.pack("<H", len(payload)) + payload
    return SYNC + body + checksum(body)


class Scanner:
    """バイト列から UBX フレームを切り出す（再同期つき）。"""

    def __init__(self):
        self.buf = bytearray()
        self.bad = self.skipped = 0

    def reset(self):
        self.buf.clear()

    def feed(self, data):
        self.buf += data
        out, buf, i = [], self.buf, 0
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
            if checksum(buf[j + 2:end - 2]) == bytes(buf[end - 2:end]):
                out.append(bytes(buf[j:end]))
                i = end
            else:
                self.bad += 1
                i = j + 1
        del buf[:i]
        return out


def pvt_time(f):
    """NAV-PVT フレームから (iTOW, valid, fixOK, unix 秒 or None)。"""
    p = f[6:-2]
    itow, year, mon, day, hh, mm, ss, valid = struct.unpack_from("<IHBBBBBB", p, 0)
    nano = struct.unpack_from("<i", p, 16)[0]
    fixok = bool(p[21] & 0x01)
    unix = None
    if valid & 0x07 == 0x07 and 1 <= mon <= 12 and 1 <= day <= 31:
        unix = calendar.timegm((year, mon, day, hh, mm, ss, 0, 0, 0)) + nano / 1e9
    return itow, valid, fixok, unix


class Store:
    """元記録と状態ファイル。書き込みは --flush ごとにまとめる。"""

    def __init__(self, a):
        self.a = a
        os.makedirs(a.outdir, exist_ok=True)
        bc = os.path.join(a.outdir, "bootcount")
        try:
            with open(bc) as f:
                last = int(f.read().strip())
        except (OSError, ValueError):
            last = 0
        # bootcount が空・破損・古くても、すでにある記録の起動番号は使い回さない
        used = max((int(m.group(1)) for m in map(BOOT_FILE.match, os.listdir(a.outdir)) if m), default=0)
        n = max(last, used) + 1
        with open(bc + ".tmp", "w") as f:
            f.write(f"{n}\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(bc + ".tmp", bc)
        self.boot = n
        self.seg = -1
        self.seg_t0 = None
        self.fd = None
        self.data = bytearray()
        self.events = []
        self.state_fd = os.open(os.path.join(a.outdir, f"b{n:05d}-state.jsonl"),
                                os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        self.off = 0  # 次に書く位置（事前確保のとき）
        self.last_state_sync = time.monotonic()
        self.st = dict(flushes=0, bytes_written=0, sync_ms=[], write_ms=[], segments=0,
                       state_syncs=0, prealloc_ms=[])
        if used > last:
            self.event(time.monotonic(), "bootcount_recovered", bootcount=last, boot=n)

    def _open_segment(self, now):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        self.seg_t0 = now
        self.off = 0
        # O_EXCL：すでにあるファイルには決して書かない。あれば次の区切り番号へ
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | (0 if self.a.prealloc else os.O_APPEND)
        while self.fd is None:
            self.seg += 1
            name = os.path.join(self.a.outdir, f"b{self.boot:05d}-s{self.seg:03d}.ubx")
            try:
                self.fd = os.open(name, flags, 0o600)
            except FileExistsError:
                pass
        if self.a.prealloc:
            # 0 で埋めた領域を先に書いて確保し、以後はその中を上書きする。
            # ファイルの大きさもブロックの割り当ても変わらないので、
            # fdatasync はデータのブロックだけを書けば済む（はず、計測で確かめる）。
            # fallocate は使わない：大きさが伸びて O_APPEND が後ろに付く、
            # 未書き込みの領域を書いたときに結局メタデータが変わる。
            # 読み手は尾の 0 を同期バイトの探索で読み飛ばす。
            t0 = time.monotonic()
            zeros = bytes(65536)
            left = self.a.prealloc
            while left > 0:
                left -= os.write(self.fd, zeros[:min(left, len(zeros))])
            os.fsync(self.fd)
            self.st["prealloc_ms"].append(round((time.monotonic() - t0) * 1000, 1))
        self.st["segments"] += 1
        self.event(now, "segment", file=os.path.basename(name))

    def event(self, now, kind, **kw):
        e = dict(t_mono=round(now, 3), t_sys=round(time.time(), 3), event=kind, **kw)
        self.events.append(json.dumps(e, ensure_ascii=False, separators=(",", ":")))

    def add(self, f, now):
        if self.fd is None or now - self.seg_t0 >= self.a.segment:
            self.flush()
            self._open_segment(now)
        self.data += f

    def flush(self, final=False):
        if self.data and self.fd is not None:
            t0 = time.monotonic()
            if self.a.prealloc:
                os.pwrite(self.fd, self.data, self.off)
                self.off += len(self.data)
            else:
                os.write(self.fd, self.data)
            t1 = time.monotonic()
            if self.a.sync == "fsync":
                os.fsync(self.fd)
            elif self.a.sync == "fdatasync":
                getattr(os, "fdatasync", os.fsync)(self.fd)
            t2 = time.monotonic()
            self.st["write_ms"].append(round((t1 - t0) * 1000, 3))
            self.st["sync_ms"].append(round((t2 - t1) * 1000, 3))
            self.st["bytes_written"] += len(self.data)
            self.st["flushes"] += 1
            self.data.clear()
        # 状態ファイルは診断用。毎回同期すると SD への書き込みが倍になる
        # （実測）ので、--state-sync 秒ごとと終了時だけにする
        if self.events and (final or time.monotonic() - self.last_state_sync >= self.a.state_sync):
            os.write(self.state_fd, ("\n".join(self.events) + "\n").encode())
            if self.a.sync != "none":
                os.fsync(self.state_fd)
            self.st["state_syncs"] += 1
            self.last_state_sync = time.monotonic()
            self.events.clear()

    def close(self):
        self.flush(final=True)
        if self.fd is not None:
            os.close(self.fd)
        os.close(self.state_fd)


def publish(path, f):
    """最新の 1 件を置き換えて書く。記録ではないので同期せず、失敗は無視する。"""
    try:
        fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, f)
        finally:
            os.close(fd)
        os.replace(path + ".tmp", path)
    except OSError:
        pass


class Link:
    """受信機とのつながり：開く、設定する、読む、開き直す。"""

    def __init__(self, a, store):
        self.a, self.store = a, store
        self.fd = None
        self.sc = Scanner()
        self.reopens = 0

    def open(self, now):
        try:
            fd = os.open(self.a.device, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError as e:
            return str(e)
        try:
            if os.isatty(fd):
                tty.setraw(fd)
                termios.tcflush(fd, termios.TCIOFLUSH)
        except (OSError, termios.error) as e:  # 開いた直後に抜けた
            os.close(fd)
            return str(e)
        self.fd = fd
        self.sc.reset()
        return None

    def close(self):
        if self.fd is not None:
            try:
                if os.isatty(self.fd):
                    termios.tcflush(self.fd, termios.TCIOFLUSH)  # 固まった口でも close が止まらないように
            except (OSError, termios.error):
                pass
            os.close(self.fd)
            self.fd = None

    def read_frames(self, timeout):
        r, _, _ = select.select([self.fd], [], [], timeout)
        if not r:
            return []
        try:
            data = os.read(self.fd, 4096)
        except BlockingIOError:
            return []
        if not data:
            raise OSError("EOF")
        return self.sc.feed(data)

    def send(self, f):
        os.write(self.fd, f)

    def configure(self, now, on_frame):
        """手順を送る。各 ACK を待つ間に来た他のフレームは on_frame に渡す。"""
        steps = list(STARTUP) + ([CFG_INF_UBX_USB] if self.a.cfg_inf else [])
        results = []
        for name, cls, mid, payload in steps:
            ok = False
            for attempt in range(1, ACK_TRIES + 1):
                t0 = time.monotonic()
                self.send(frame(cls, mid, payload))
                answered = False
                while time.monotonic() - t0 < ACK_WAIT_S and not answered:
                    # ACK と同じ読み出しで届いた後ろのフレームも on_frame に渡す
                    # （以前は break で捨てていた。kikicom の指摘、2026-11-29）
                    for f in self.read_frames(0.1):
                        if not answered and f[2] == ACK and f[6:8] == bytes((cls, mid)):
                            answered = True
                            ok = f[3] == 0x01  # ACK-ACK（0x00 は NAK → 次の試行へ）
                            results.append(dict(step=name, ack=ok, try_=attempt,
                                                ms=round((time.monotonic() - t0) * 1000)))
                            continue
                        on_frame(f, time.monotonic())
                if ok:
                    break
            if not ok:
                results.append(dict(step=name, ack=False, try_=ACK_TRIES))
        return results


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("device")
    p.add_argument("outdir")
    p.add_argument("--flush", type=float, default=300.0,
                   help="まとめ書きの間隔（秒）。電源断で失うのは最大この時間分")
    p.add_argument("--sync", choices=("fsync", "fdatasync", "none"), default="fdatasync")
    p.add_argument("--prealloc", type=int, default=393216,
                   help="区切りごとに 0 で埋めて先に確保するバイト数（0 は確保しない。1 時間分は約 340 KB）")
    p.add_argument("--state-sync", type=float, default=600.0,
                   help="状態ファイルを書き出す最短の間隔（秒）。0 ならまとめ書きのたび")
    p.add_argument("--segment", type=float, default=3600.0, help="ファイルを区切る間隔（秒）")
    p.add_argument("--timegps", type=float, default=300.0, help="NAV-TIMEGPS を問い合わせる間隔（秒、0 で問い合わせない）")
    p.add_argument("--no-config", action="store_true", help="設定を送らない（再生データ用）")
    p.add_argument("--cfg-inf", action="store_true", help="CFG-INF で受信機の警告を UBX で受ける")
    p.add_argument("--latency", type=float, default=0.110, help="到着の遅れ（秒）。Pi 4B の実測 110 ms。Zero W は未測定")
    p.add_argument("--set-clock", action="store_true", help="最初の fullyResolved でシステム時計を合わせる（root）")
    p.add_argument("--stats", help="終了時の統計 JSON の出力先")
    a = p.parse_args()

    store = Store(a)
    link = Link(a, store)
    st = dict(boot=store.boot, pvt=0, timegps=0, other=0, watchdog=0, configs=0,
              state_changes=0, clock=None)
    runtime = os.environ.get("RUNTIME_DIRECTORY")
    live = os.path.join(runtime, "latest.ubx") if runtime else None
    state = "BOOT"
    clock_done = False
    stop = False

    def on_signal(*_):
        nonlocal stop
        stop = True
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    def set_state(now, new, **kw):
        nonlocal state
        if new != state:
            store.event(now, "state", **{"from": state, "to": new}, **kw)
            st["state_changes"] += 1
            state = new

    def on_frame(f, now):
        nonlocal last_pvt, clock_done
        cls, mid = f[2], f[3]
        if cls == NAV and mid == NAV_PVT:
            store.add(f, now)
            if live:
                publish(live, f)
            st["pvt"] += 1
            last_pvt = now
            itow, valid, fixok, unix = pvt_time(f)
            if fixok:
                set_state(now, "TRACKING", iTOW=itow)
            elif state == "TRACKING":
                set_state(now, "DEGRADED", iTOW=itow)
            elif state == "BOOT":
                set_state(now, "ACQUIRING", iTOW=itow)
            if unix is not None and not clock_done:
                clock_done = True
                sys_now = time.time()
                offset = (sys_now - a.latency) - unix  # 正ならシステム時計が進んでいる
                rec = dict(iTOW=itow, sys_minus_gnss_s=round(offset, 4), latency_s=a.latency)
                if a.set_clock and abs(offset) > 0.02:
                    try:
                        time.clock_settime(time.CLOCK_REALTIME, time.clock_gettime(time.CLOCK_REALTIME) - offset)
                        rec["set"] = True
                    except (OSError, AttributeError) as e:
                        rec["set"] = False
                        rec["error"] = str(e)
                store.event(now, "clock", **rec)
                st["clock"] = rec
        elif cls == NAV and mid == NAV_TIMEGPS:
            store.add(f, now)
            st["timegps"] += 1
        else:
            st["other"] += 1

    r0 = resource.getrusage(resource.RUSAGE_SELF)
    t_start = now = time.monotonic()
    store.event(now, "start", device=a.device, argv=sys.argv[1:], pid=os.getpid())
    last_pvt = now
    last_flush = now
    next_timegps = now
    need_open = True
    next_open_try = now
    open_fails = 0

    while not stop:
        now = time.monotonic()
        if need_open:
            if now < next_open_try:
                time.sleep(min(0.5, next_open_try - now))
                continue
            err = link.open(now)
            if err:
                if open_fails == 0:  # 抜けている間は最初の 1 回だけ記録する
                    store.event(now, "open_failed", error=err)
                open_fails += 1
                next_open_try = now + 1.0
                if now - last_flush >= a.flush:
                    store.flush()
                    last_flush = now
                continue
            need_open = False
            if open_fails:
                store.event(now, "reopened", after_tries=open_fails)
                open_fails = 0
            set_state(now, "BOOT")
            if not a.no_config:
                try:
                    res = link.configure(now, on_frame)
                except OSError as e:  # 設定の途中で抜けた
                    now = time.monotonic()
                    store.event(now, "device_lost", error=str(e), during="configure")
                    link.close()
                    need_open = True
                    next_open_try = now + 1.0
                    continue
                st["configs"] += 1
                store.event(time.monotonic(), "configured", steps=res)
            last_pvt = time.monotonic()
            next_timegps = time.monotonic()
            continue
        deadline = min(last_pvt + WATCHDOG_S, last_flush + a.flush,
                       next_timegps if a.timegps > 0 and not a.no_config else float("inf"))
        try:
            frames = link.read_frames(max(0.0, min(1.0, deadline - now)))
        except InterruptedError:
            continue
        except OSError as e:  # 受信機が抜けた
            now = time.monotonic()  # 読みを待つ前の時刻のままにしない
            store.event(now, "device_lost", error=str(e))
            link.close()
            need_open = True
            next_open_try = now + 1.0
            continue
        now = time.monotonic()
        for f in frames:
            on_frame(f, now)
        if now - last_pvt >= WATCHDOG_S:  # 見張り
            st["watchdog"] += 1
            store.event(now, "watchdog", silent_s=round(now - last_pvt, 1))
            link.close()
            need_open = True
            next_open_try = now
            continue
        if a.timegps > 0 and not a.no_config and now >= next_timegps:
            try:
                link.send(frame(NAV, NAV_TIMEGPS))
            except OSError:
                pass
            next_timegps = now + a.timegps
        if now - last_flush >= a.flush:
            store.flush()
            last_flush = now

    now = time.monotonic()
    r1 = resource.getrusage(resource.RUSAGE_SELF)
    el = now - t_start
    cpu = (r1.ru_utime - r0.ru_utime) + (r1.ru_stime - r0.ru_stime)
    st.update(elapsed_s=round(el, 1), bad_frames=link.sc.bad, skipped_bytes=link.sc.skipped,
              cpu_pct=round(100 * cpu / el, 3) if el else None,
              cpu_ms_per_epoch=round(1000 * cpu / max(1, st["pvt"]), 3),
              maxrss_kb=r1.ru_maxrss, final_state=state,
              flush_s=a.flush, sync=a.sync, prealloc=a.prealloc)
    store.event(now, "stop", **{k: v for k, v in st.items() if k != "clock"})
    store.close()
    link.close()
    for k in ("sync_ms", "write_ms"):
        v = sorted(store.st[k])
        st[k] = dict(n=len(v), median=v[len(v) // 2] if v else None, max=v[-1] if v else None)
    st.update(flushes=store.st["flushes"], bytes_written=store.st["bytes_written"],
              segments=store.st["segments"], state_syncs=store.st["state_syncs"],
              prealloc_ms=store.st["prealloc_ms"])
    js = json.dumps(st, ensure_ascii=False, indent=1)
    if a.stats:
        with open(a.stats, "w") as f:
            f.write(js)
    print(js, file=sys.stderr)


if __name__ == "__main__":
    main()
