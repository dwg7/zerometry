#!/usr/bin/env python3
"""合図の音（正弦波）の一式を WAV で作る。

    python3 make_cues.py OUTDIR [--amp 1500]

どの音も、頭に無音を入れる。Bluetooth の再生は出だしが欠ける（実測
2026-12-06：無音なしでは 3 音の最初が聞こえず、0.8 秒の無音で 3 音になった）。
標準ライブラリだけを使う。音声ファイルはリポジトリに入れない。
"""
import argparse
import math
import os
import struct
import wave

RATE = 44100
LEAD, GAP, FADE = 0.8, 0.15, 400  # 秒、秒、標本

# 名前: [(周波数 Hz, 秒)]
CUES = {
    "up": [(660, 0.25), (880, 0.25), (1320, 0.35)],      # 始まった、測位できた
    "down": [(1320, 0.25), (880, 0.25), (660, 0.35)],    # 測位を失った
    "mark": [(1320, 0.12)],                              # 「ここ」の印を受け付けた
    "alert": [(440, 0.3), (440, 0.3), (440, 0.3)],       # 異常
}


def tone(freq, sec, amp):
    n = int(RATE * sec)
    out = bytearray()
    for i in range(n):
        env = min(1.0, i / FADE, (n - i) / FADE)
        v = int(amp * env * math.sin(2 * math.pi * freq * i / RATE))
        out += struct.pack("<hh", v, v)
    return out


def silence(sec):
    return bytes(4 * int(RATE * sec))


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("outdir")
    p.add_argument("--amp", type=int, default=1500, help="振幅（最大 32767）")
    a = p.parse_args()
    os.makedirs(a.outdir, exist_ok=True)
    for name, notes in CUES.items():
        data = bytearray(silence(LEAD))
        for freq, sec in notes:
            data += tone(freq, sec, a.amp) + silence(GAP)
        with wave.open(os.path.join(a.outdir, name + ".wav"), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(bytes(data))
        print(name, f"{len(data) / 4 / RATE:.2f} s")


if __name__ == "__main__":
    main()
