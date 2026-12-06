#!/usr/bin/env python3
"""いまの状態を、短い英文にする（イヤフォンの右 3 回押しで読み上げる）。

    python3 zstatus.py [--out /var/lib/zerometry]      状態の英文を表示（読み上げはしない）

- 読むだけ。ロガーにも受信機にも触れない。ロガーの最新のセグメントの末尾から
  直近の NAV-PVT を拾い、3D 測位か、衛星の数、水平誤差の目安を言う
- 位置（緯度・経度）は言わない。耳元の音声は、周りにも聞こえるため
- 「直近」が古いとき（ロガーが止まっている、受信機が黙っている）は、そう言う
"""
import argparse
import glob
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import navpvt  # noqa: E402

TAIL_BYTES = 4096  # NAV-PVT は 1 件 92 バイト。数秒分あれば足りる
# ロガーは領域を先に確保し（末尾はゼロ）、300 秒おきに書き出す。だから「直近」は
# 最大 5 分遅れる。それを超えて更新がなければ、受信機が黙っているとみなす
STALE_S = 700
OLD_S = 120  # これより古いときは、何分前かを添える


def last_pvt(outdir, now=time.time):
    """最新のセグメントの末尾から、直近の NAV-PVT と、そのファイルの古さ（秒）を返す。"""
    files = sorted(glob.glob(os.path.join(outdir, "b[0-9]*-s[0-9]*.ubx")))
    if not files:
        return None, None
    path = files[-1]
    try:
        age = now() - os.stat(path).st_mtime
        with open(path, "rb") as f:
            data = f.read().rstrip(b"\0")  # 確保済みで、まだ書いていない末尾を除く
        recs = navpvt.parse_stream(data[-TAIL_BYTES:])
    except OSError:
        return None, None
    return (recs[-1] if recs else None), age


def run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def wifi_state():
    """connected / off / down のどれか。"""
    if run(["nmcli", "radio", "wifi"]) != "enabled":
        return "off"
    for line in run(["nmcli", "-t", "-f", "DEVICE,STATE", "device", "status"]).splitlines():
        dev, _, st = line.partition(":")
        if dev == "wlan0":
            return "connected" if st.startswith("connected") else "down"
    return "down"


def marks_this_boot(outdir):
    try:
        with open(os.path.join(outdir, "bootcount")) as f:
            boot = int(f.read().strip())
        with open(os.path.join(outdir, f"b{boot:05d}-marks.jsonl"), "rb") as f:
            return sum(1 for line in f if line.strip())
    except (OSError, ValueError):
        return 0


def sentence(logger_active, pvt, age, wifi, marks):
    """状態から英文を作る。入力は集めた値だけ（試験しやすいように、ここでは何も読まない）。"""
    parts = []
    if not logger_active:
        parts.append("Logger is not running.")
    elif pvt is None or age is None or age > STALE_S:
        parts.append("Logger is running, but the receiver is quiet.")
    else:
        fix = {3: "Three D fix", 2: "Two D fix"}.get(pvt["fixType"], "No fix")
        when = f", {round(age / 60)} minutes ago" if age >= OLD_S else ""
        if pvt["fixType"] in (2, 3):
            parts.append(f"Logger is running. {fix}, {pvt['numSV']} satellites, about {max(1, round(pvt['hAcc'] / 1000))} meters{when}.")
        else:
            parts.append(f"Logger is running. {fix}, {pvt['numSV']} satellites{when}.")
    parts.append({"connected": "Wi-Fi is connected.", "off": "Wi-Fi is off."}.get(wifi, "Wi-Fi is down."))
    parts.append(f"{marks} marks." if marks != 1 else "1 mark.")
    return " ".join(parts)


def gather(outdir):
    active = run(["systemctl", "is-active", "zerometry-logger"]) == "active"
    pvt, age = last_pvt(outdir)
    return sentence(active, pvt, age, wifi_state(), marks_this_boot(outdir))


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", default="/var/lib/zerometry")
    print(gather(p.parse_args().out))


if __name__ == "__main__":
    main()
