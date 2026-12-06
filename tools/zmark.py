#!/usr/bin/env python3
"""「ここ」の印を残す。イヤフォンの 2 回押し（play／pause）を受けて記録し、合図音を返す。

    python3 zmark.py [--out /var/lib/zerometry] [--cue FILE] [--address-file FILE]

- ロガー（zlogger）とは別のプロセス。落ちても、イヤフォンがなくても、位置の記録に
  影響しない。ロガーのファイルには触れない
- 印は bNNNNN-marks.jsonl（NNNNN は bootcount の起動番号）に 1 行ずつ追記して fsync する。
  各行に t_sys（システム時計）と t_mono（単調時計。ロガーの状態ファイルと同じ時計）が付く。
  GNSS の時刻との対応は、状態ファイルの clock の行（sys_minus_gnss_s）で付ける
- 受けるのは play、pause、play-pause の「押した」だけ。1.5 秒以内の重なりは 1 回とみなす
- 合図音は cues/mark.wav を bluealsa の aplay で鳴らす。つながっていなければ鳴らさず、
  印は記録する。前の音が鳴っている間は重ねない
- BlueZ は AVRCP を、名前に AVRCP を含む入力装置として出す。接続し直すたびに作り直されるので、
  装置がない間は 2 秒ごとに探す
"""
import argparse
import glob
import json
import os
import select
import struct
import subprocess
import sys
import time

EVENT = struct.Struct("llHHi")
EV_KEY = 1
KEYS = {164: "play-pause", 200: "play", 201: "pause"}
DEBOUNCE_S = 1.5


def parse_events(data):
    """入力装置から読んだバイト列を、(code, value) の列にする（EV_KEY だけ）。"""
    for i in range(0, len(data) - EVENT.size + 1, EVENT.size):
        _, _, kind, code, value = EVENT.unpack_from(data, i)
        if kind == EV_KEY:
            yield code, value


class Marker:
    def __init__(self, outdir, player=None, debounce=DEBOUNCE_S, wall=time.time, mono=time.monotonic):
        self.outdir, self.player, self.debounce = outdir, player, debounce
        self.wall, self.mono = wall, mono
        self.last = None
        self.count = {}

    def boot(self):
        try:
            with open(os.path.join(self.outdir, "bootcount")) as f:
                return int(f.read().strip())
        except (OSError, ValueError):
            return 0

    def on_key(self, code, value):
        """印を付けたときは、書いた行（dict）を返す。付けなかったときは None。"""
        if value != 1 or code not in KEYS:
            return None
        now = self.mono()
        if self.last is not None and now - self.last < self.debounce:
            return None
        self.last = now
        boot = self.boot()
        n = self.count[boot] = self.count.get(boot, self.existing(boot)) + 1
        rec = dict(event="mark", boot=boot, n=n, t_mono=round(now, 3), t_sys=round(self.wall(), 3), key=KEYS[code])
        path = os.path.join(self.outdir, f"b{boot:05d}-marks.jsonl")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, (json.dumps(rec, separators=(",", ":")) + "\n").encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        if self.player:
            self.player()
        return rec

    def existing(self, boot):
        try:
            with open(os.path.join(self.outdir, f"b{boot:05d}-marks.jsonl"), "rb") as f:
                return sum(1 for line in f if line.strip())
        except OSError:
            return 0


class Cue:
    """合図音を鳴らす。前の音が鳴っている間は重ねない。"""

    def __init__(self, wav, address_file):
        self.wav, self.address_file, self.proc = wav, address_file, None

    def __call__(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        try:
            with open(self.address_file) as f:
                addr = f.read().strip()
        except OSError:
            return
        if not addr or not os.path.exists(self.wav):
            return
        self.proc = subprocess.Popen(
            ["timeout", "10", "aplay", "-q", "-D", f"bluealsa:DEV={addr},PROFILE=a2dp", self.wav],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def reap(self):
        if self.proc is not None and self.proc.poll() is not None:
            self.proc = None


def input_devices():
    for path in glob.glob("/sys/class/input/event*/device/name"):
        try:
            with open(path) as f:
                name = f.read().strip()
        except OSError:
            continue
        if "AVRCP" in name:
            yield "/dev/input/" + path.split("/")[4]


def main():
    home = os.path.expanduser("~")
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", default="/var/lib/zerometry")
    p.add_argument("--cue", default=os.path.join(home, "zm/bt/cues/mark.wav"))
    p.add_argument("--address-file", default=os.path.join(home, "zm/bt/address"))
    a = p.parse_args()
    cue = Cue(a.cue, a.address_file)
    marker = Marker(a.out, player=cue)
    opened = {}
    while True:
        cue.reap()
        for dev in input_devices():
            if dev not in opened:
                try:
                    opened[dev] = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
                    print("入力装置が現れた", flush=True)
                except OSError as e:
                    print(f"入力装置を開けない: {e}", file=sys.stderr, flush=True)
        if not opened:
            time.sleep(2.0)
            continue
        ready = select.select(list(opened.values()), [], [], 5.0)[0]
        for fd in ready:
            try:
                data = os.read(fd, EVENT.size * 16)
            except OSError:
                for d, f in list(opened.items()):
                    if f == fd:
                        os.close(opened.pop(d))
                print("入力装置が消えた", flush=True)
                continue
            for code, value in parse_events(data):
                rec = marker.on_key(code, value)
                if rec:
                    print(f"印 {rec['n']} 回目（起動 {rec['boot']}）", flush=True)


if __name__ == "__main__":
    main()
