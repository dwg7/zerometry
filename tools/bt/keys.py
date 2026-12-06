#!/usr/bin/env python3
"""イヤフォンの操作が、どのキーとして届くかを一定時間表示する。

    sudo python3 keys.py [SECONDS]        既定は 120 秒

BlueZ は AVRCP の操作を、名前に AVRCP を含む入力装置として出す。接続し直すと
装置が作り直されるので、1 秒ごとに探し直す。
"""
import glob
import os
import select
import struct
import sys
import time

EVENT = struct.Struct("llHHi")
EV_KEY = 1
NAMES = {113: "mute", 114: "volume-down", 115: "volume-up", 128: "stop",
         161: "eject", 163: "next", 164: "play-pause", 165: "previous",
         166: "stop-cd", 168: "rewind", 200: "play", 201: "pause",
         208: "fast-forward", 217: "search", 582: "voice-command"}
VALUES = {0: "離した", 1: "押した", 2: "押し続け"}


def devices():
    for path in glob.glob("/sys/class/input/event*/device/name"):
        with open(path) as f:
            name = f.read().strip()
        if "AVRCP" in name:
            yield "/dev/input/" + path.split("/")[4]


def main():
    end = time.monotonic() + (float(sys.argv[1]) if len(sys.argv) > 1 else 120)
    start, opened = time.monotonic(), {}
    while time.monotonic() < end:
        for dev in devices():
            if dev not in opened:
                opened[dev] = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
                print(f"{time.monotonic() - start:7.1f} s 入力装置が現れた", flush=True)
        ready = select.select(list(opened.values()), [], [], 1.0)[0] if opened else (time.sleep(1.0) or [])
        for fd in ready:
            try:
                data = os.read(fd, EVENT.size * 16)
            except OSError:
                dev = next(d for d, f in opened.items() if f == fd)
                os.close(opened.pop(dev))
                print(f"{time.monotonic() - start:7.1f} s 入力装置が消えた", flush=True)
                continue
            for i in range(0, len(data) - EVENT.size + 1, EVENT.size):
                _, _, kind, code, value = EVENT.unpack_from(data, i)
                if kind == EV_KEY:
                    print(f"{time.monotonic() - start:7.1f} s {NAMES.get(code, f'key {code}')} {VALUES.get(value, value)}", flush=True)
    print("終了")


if __name__ == "__main__":
    main()
