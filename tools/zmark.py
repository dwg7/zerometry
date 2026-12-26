#!/usr/bin/env python3
"""イヤフォンの押し方を受ける。2 回押し＝「ここ」の印、右 3 回＝状態の読み上げ、左 3 回＝Wi-Fi をいま試す。

    python3 zmark.py [--out /var/lib/zerometry] [--cue FILE] [--address-file FILE]

- ロガー（zlogger）とは別のプロセス。落ちても、イヤフォンがなくても、位置の記録に
  影響しない。ロガーのファイルには触れない
- 印は bNNNNN-marks.jsonl（NNNNN は bootcount の起動番号）に 1 行ずつ追記して fsync する。
  各行に t_sys（システム時計）と t_mono（単調時計。ロガーの状態ファイルと同じ時計）が付く。
  GNSS の時刻との対応は、状態ファイルの clock の行（sys_minus_gnss_s）で付ける
- 受けるのは「押した」だけ。同じ操作の 1.5 秒以内の重なりは 1 回とみなす
- 右 3 回（next）：zstatus の英文を espeak-ng で読み上げる（位置は言わない）。
  ロガーがメモリに置く最新の 1 件を毎秒見て、同じ場所に居る時間も数えて添える。
  左 3 回（previous）：Wi-Fi が切れているときだけ、zerometry-wifi-check を今すぐ動かし、
  結果を読み上げる。つながっているときは「つながっている」と言うだけで、何も触らない。
  どちらも別スレッドで行い、印の記録を待たせない。読み上げは同時に 1 つだけ
- 合図音は cues/mark.wav を bluealsa の aplay で鳴らす。つながっていなければ鳴らさず、
  印は記録する。前の音が鳴っている間は重ねない
- BlueZ は AVRCP を、名前に AVRCP を含む入力装置として出す。接続し直すたびに作り直されるので、
  装置がない間は 2 秒ごとに探す
"""
import argparse
import glob
import json
import os
import io
import select
import struct
import subprocess
import sys
import threading
import time
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

EVENT = struct.Struct("llHHi")
EV_KEY = 1
KEYS = {164: "play-pause", 200: "play", 201: "pause", 163: "next", 165: "previous"}
ACTION = {"play-pause": "mark", "play": "mark", "pause": "mark", "next": "status", "previous": "wifi"}
DEBOUNCE_S = 1.5


def parse_events(data):
    """入力装置から読んだバイト列を、(code, value) の列にする（EV_KEY だけ）。"""
    for i in range(0, len(data) - EVENT.size + 1, EVENT.size):
        _, _, kind, code, value = EVENT.unpack_from(data, i)
        if kind == EV_KEY:
            yield code, value


class Marker:
    def __init__(self, outdir, player=None, debounce=DEBOUNCE_S, wall=time.time, mono=time.monotonic, actions=None):
        self.outdir, self.player, self.debounce = outdir, player, debounce
        self.wall, self.mono = wall, mono
        self.actions = actions or {}  # "status"／"wifi" → 呼び出せるもの
        self.last = {}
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
        action = ACTION[KEYS[code]]
        now = self.mono()
        if action in self.last and now - self.last[action] < self.debounce:
            return None
        self.last[action] = now
        if action != "mark":
            fn = self.actions.get(action)
            if fn:
                fn()
            return None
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


class Speaker:
    """英文を espeak-ng で読み上げ、イヤフォンへ送る。同時に 1 つだけ。

    再生の最初は切れやすいので、先頭に 0.8 秒の無音を付ける（合図音と同じ理由）。
    espeak-ng がなければ何も言わない。
    """

    LEAD_S = 0.8

    def __init__(self, address_file, tmpdir="/tmp"):
        self.address_file, self.tmpdir = address_file, tmpdir
        self.lock = threading.Lock()

    def say(self, text):
        if not self.lock.acquire(blocking=False):
            return
        try:
            self._say(text)
        except (OSError, subprocess.SubprocessError, wave.Error) as e:
            print(f"読み上げに失敗: {e}", file=sys.stderr, flush=True)
        finally:
            self.lock.release()

    def _say(self, text):
        try:
            with open(self.address_file) as f:
                addr = f.read().strip()
        except OSError:
            return
        if not addr:
            return
        raw = subprocess.run(["espeak-ng", "-s", "150", "-v", "en", "--stdout", text],
                             capture_output=True, timeout=30, check=True).stdout
        path = os.path.join(self.tmpdir, "zmark-say.wav")
        with wave.open(io.BytesIO(raw)) as src, wave.open(path, "wb") as dst:
            dst.setparams(src.getparams())
            dst.writeframes(b"\0" * (int(src.getframerate() * self.LEAD_S) * src.getsampwidth() * src.getnchannels()))
            dst.writeframes(src.readframes(src.getnframes()))
        subprocess.run(["aplay", "-q", "-D", f"bluealsa:DEV={addr},PROFILE=a2dp", path],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)


def status_text(outdir, stay=None):
    import zstatus
    return zstatus.gather(outdir, stay.seconds(time.monotonic()) if stay else None)


def watch_step(stay, last_frame, path=None, mono=time.monotonic):
    """ロガーが置いた最新の 1 件が変わっていれば、Stay に渡す。読んだ中身を返す。"""
    import zstatus
    try:
        with open(path or zstatus.LIVE, "rb") as f:
            frame = f.read()
    except OSError:
        return last_frame
    if frame != last_frame:
        for pvt in zstatus.navpvt.parse_stream(frame):
            stay.feed(pvt, mono())
    return frame


def watch(stay):
    """1 秒ごとに見る。何が起きても印の受け付けは止めない（別スレッド）。"""
    frame = None
    while True:
        try:
            frame = watch_step(stay, frame)
        except Exception as e:  # 読み上げの添え物なので、ここで止めない
            print(f"滞在時間を数えられない: {e!r}", file=sys.stderr, flush=True)
            time.sleep(60.0)
        time.sleep(1.0)


def wifi_now(say):
    """Wi-Fi が切れているときだけ、確認の仕組みを今すぐ動かす。結果を言う。"""
    import zstatus
    state = zstatus.wifi_state()
    if state == "connected":
        say("Wi-Fi is already connected.")
    elif state == "off":
        say("Wi-Fi is turned off. I will not touch it.")
    else:
        say("Wi-Fi is down. Trying now.")
        subprocess.run(["sudo", "-n", "systemctl", "start", "zerometry-wifi-check.service"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=200)
        say("Wi-Fi is connected." if zstatus.wifi_state() == "connected" else "Wi-Fi is still down.")


def in_thread(fn):
    def run():
        threading.Thread(target=fn, daemon=True).start()
    return run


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
    speaker = Speaker(a.address_file)
    import zstatus
    stay = zstatus.Stay()
    threading.Thread(target=watch, args=(stay,), daemon=True).start()
    marker = Marker(a.out, player=cue, actions={
        "status": in_thread(lambda: speaker.say(status_text(a.out, stay))),
        "wifi": in_thread(lambda: wifi_now(speaker.say)),
    })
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
