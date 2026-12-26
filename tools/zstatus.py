#!/usr/bin/env python3
"""いまの状態を、短い英文にする（イヤフォンの右 3 回押しで読み上げる）。

    python3 zstatus.py [--out /var/lib/zerometry]      状態の英文を表示（読み上げはしない）

- 読むだけ。ロガーにも受信機にも触れない。直近の NAV-PVT を拾い、3D 測位か、衛星の数、
  水平誤差の目安を言う。ロガーがメモリ上（LIVE）に置いた最新の 1 件があればそれを、
  なければ記録の最新のセグメントの末尾を読む（300 秒ごとの書き出しなので最大 5 分前）
- 「同じ場所に何分」は Stay が数える。持ち続ける必要があるので、常駐の zmark が使う
- 位置（緯度・経度）は言わない。耳元の音声は、周りにも聞こえるため
- 「直近」が古いとき（ロガーが止まっている、受信機が黙っている）は、そう言う
"""
import argparse
import glob
import math
import os
import re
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
LIVE = "/run/zerometry/latest.ubx"  # ロガーが毎秒置き換える
LIVE_STALE_S = 60  # LIVE がこれより古ければ、受信機は黙っている
SAME_PLACE_S = 180  # これより短い滞在は言わない（歩いていれば、これより前に円を出る）


def live_pvt(path=LIVE, now=time.time):
    """(NAV-PVT, 古さ秒)。ファイルがない・読めないときは None。"""
    try:
        age = now() - os.stat(path).st_mtime
        with open(path, "rb") as f:
            recs = navpvt.parse_stream(f.read())
    except OSError:
        return None
    return (recs[-1], age) if recs else None


class Stay:
    """今いる場所に、どれだけ居るか。位置は内部に持つだけで、外に出さない。

    最初の測位を中心に半径 RADIUS_M の円を置き、OUT_S 秒続けて外にいたら、そこを
    新しい中心にする。測位が GAP_S 秒より長く途切れたら、数え直す（多く言わないため）。
    """

    RADIUS_M, OUT_S, GAP_S, NOW_S, HACC_MM = 100, 15, 300, 10, 50000

    def __init__(self):
        self.anchor = None  # (lat, lon, t)
        self.last = None  # 最後の良い測位の時刻
        self.out_since = None

    def feed(self, pvt, t):
        """1 エポックぶん。t は単調時計の秒。"""
        if not (pvt["gnssFixOK"] and pvt["fixType"] in (2, 3) and pvt["hAcc"] <= self.HACC_MM):
            return
        lat, lon = pvt["lat"] * 1e-7, pvt["lon"] * 1e-7
        if self.anchor is None or t - self.last > self.GAP_S:
            self.anchor, self.out_since = (lat, lon, t), None
        else:
            dy = (lat - self.anchor[0]) * 111195
            dx = (lon - self.anchor[1]) * 111195 * math.cos(math.radians(lat))
            if math.hypot(dx, dy) <= max(self.RADIUS_M, 2 * pvt["hAcc"] / 1000):
                self.out_since = None
            elif self.out_since is None:
                self.out_since = t
            elif t - self.out_since >= self.OUT_S:
                self.anchor, self.out_since = (lat, lon, t), None
        self.last = t

    def seconds(self, t):
        """同じ場所に居る秒数。いま測位がない・円を出かけているときは None。"""
        anchor, last = self.anchor, self.last
        if anchor is None or self.out_since is not None or t - last > self.NOW_S:
            return None
        return last - anchor[2]


def segments(outdir):
    """[(起動, 区切り, パス)] を番号の順に。文字列の順だと s1000 が s999 の前に来る。"""
    out = []
    for path in glob.glob(os.path.join(outdir, "b[0-9]*-s[0-9]*.ubx")):
        m = re.match(r"b(\d+)-s(\d+)\.ubx$", os.path.basename(path))
        if m:
            out.append((int(m.group(1)), int(m.group(2)), path))
    return sorted(out)


def last_pvt(outdir, now=time.time):
    """直近の NAV-PVT と、それを書いたファイルの古さ（秒）を返す。

    新しい区切りは、最初の書き出し（最大 5 分後）まで中身がない。そのときは同じ起動の
    1 つ前の区切りを読む。前の区切りもなければ（起動の直後）、(None, 古さ) を返す。
    """
    segs = segments(outdir)
    newest_age = None
    for boot, _, path in reversed(segs[-2:]):
        if boot != segs[-1][0]:
            break
        try:
            age = now() - os.stat(path).st_mtime
            with open(path, "rb") as f:
                data = f.read().rstrip(b"\0")  # 確保済みで、まだ書いていない末尾を除く
        except OSError:
            return None, None
        if newest_age is None:
            newest_age = age
        recs = navpvt.parse_stream(data[-TAIL_BYTES:])
        if recs:
            return recs[-1], age
    return None, newest_age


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


def sentence(logger_active, pvt, age, wifi, marks, same_place_s=None):
    """状態から英文を作る。入力は集めた値だけ（試験しやすいように、ここでは何も読まない）。"""
    parts = []
    if not logger_active:
        parts.append("Logger is not running.")
    elif pvt is None and age is not None and age <= STALE_S:
        parts.append("Logger has just started. The first report comes within 5 minutes.")
    elif pvt is None or age is None or age > STALE_S:
        parts.append("Logger is running, but the receiver is quiet.")
    else:
        fix = {3: "Three D fix", 2: "Two D fix"}.get(pvt["fixType"], "No fix")
        when = f", {round(age / 60)} minutes ago" if age >= OLD_S else ""
        if pvt["fixType"] in (2, 3):
            parts.append(f"Logger is running. {fix}, {pvt['numSV']} satellites, about {max(1, round(pvt['hAcc'] / 1000))} meters{when}.")
        else:
            parts.append(f"Logger is running. {fix}, {pvt['numSV']} satellites{when}.")
        if pvt["fixType"] in (2, 3) and same_place_s is not None and same_place_s >= SAME_PLACE_S:
            parts.append(f"Same place for {int(same_place_s // 60)} minutes.")
    parts.append({"connected": "Wi-Fi is connected.", "off": "Wi-Fi is off."}.get(wifi, "Wi-Fi is down."))
    parts.append(f"{marks} marks." if marks != 1 else "1 mark.")
    return " ".join(parts)


def latest(outdir, live=LIVE):
    """読み上げに使う (NAV-PVT, 古さ秒)。メモリ上の最新があればそれ、なければ記録から。"""
    got = live_pvt(live)
    if got is None:
        return last_pvt(outdir)
    return got if got[1] <= LIVE_STALE_S else (None, None)


def gather(outdir, same_place_s=None):
    active = run(["systemctl", "is-active", "zerometry-logger"]) == "active"
    pvt, age = latest(outdir)
    return sentence(active, pvt, age, wifi_state(), marks_this_boot(outdir), same_place_s)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", default="/var/lib/zerometry")
    print(gather(p.parse_args().out))


if __name__ == "__main__":
    main()
