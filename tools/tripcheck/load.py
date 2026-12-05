#!/usr/bin/env python3
"""zlogger の元記録（.ubx の並び）を読み、エポックの列にする。

位置の値はここでは何も表示しない。標準ライブラリと tools/ の道具だけを使う。
時刻は fullyResolved=1 の NAV-PVT の UTC を JST にする。それより前のエポックは
iTOW の差で後ろから数え戻し、`timed=False` の印を付ける（validTime=1 が条件）。
"""
import datetime as dt
import glob
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from navpvt import parse_pvt          # noqa: E402
from zlogger import Scanner, pvt_time  # noqa: E402

JST = dt.timezone(dt.timedelta(hours=9))


def load(directory, boot):
    """起動 boot の全エポック（受けた順）と、読みの統計。"""
    epochs, stat = [], dict(files=0, bad=0, skipped_nonzero=0, timegps=0)
    for path in sorted(glob.glob(os.path.join(directory, f"b{boot:05d}-s*.ubx"))):
        sc = Scanner()
        with open(path, "rb") as f:
            data = f.read()
        frames = sc.feed(data)
        stat["files"] += 1
        stat["bad"] += sc.bad
        used = sum(map(len, frames))
        stat["skipped_nonzero"] += max(0, len(data.rstrip(b"\0")) - used)
        for fr in frames:
            if fr[2] == 0x01 and fr[3] == 0x07 and len(fr) == 92:
                e = parse_pvt(fr[6:-2])
                e["unix"] = pvt_time(fr)[3]
                e["file"] = os.path.basename(path)
                epochs.append(e)
            elif fr[2] == 0x01 and fr[3] == 0x20:
                stat["timegps"] += 1
    # 時刻：fullyResolved の行はその UTC。前の行は iTOW の差で数え戻す
    first = next(i for i, e in enumerate(epochs) if e["unix"] is not None)
    for i, e in enumerate(epochs):
        e["timed"] = e["unix"] is not None
    for i in range(first - 1, -1, -1):
        nxt, e = epochs[i + 1], epochs[i]
        step = (nxt["iTOW"] - e["iTOW"]) / 1000 if e["validTime"] and nxt["validTime"] else 1.0
        e["unix"] = nxt["unix"] - step
    for i in range(first + 1, len(epochs)):
        if epochs[i]["unix"] is None:
            epochs[i]["unix"] = epochs[i - 1]["unix"] + 1.0
    for e in epochs:
        e["fix3d"] = e["gnssFixOK"] and e["fixType"] == 3
        e["posok"] = e["gnssFixOK"] and e["fixType"] in (2, 3)
        e["spdok"] = e["posok"] and e["psmState"] == 0
        e["v"] = e["gSpeed"] / 1000 if e["spdok"] else None
    stat["first_timed_index"] = first
    return epochs, stat


def jst(unix, sec=True):
    d = dt.datetime.fromtimestamp(round(unix), JST)
    return d.strftime("%H:%M:%S" if sec else "%H:%M")


def unix_of(date, hhmmss):
    """'YYYY-MM-DD' と 'HH:MM[:SS]'（JST）を unix 秒に。"""
    if hhmmss.count(":") == 1:
        hhmmss += ":00"
    return dt.datetime.fromisoformat(f"{date}T{hhmmss}+09:00").timestamp()


def dist_m(a, b):
    """2 エポックの水平距離（m）。短距離用の平面近似。"""
    la1, la2 = a["lat"] * 1e-7, b["lat"] * 1e-7
    dx = (b["lon"] - a["lon"]) * 1e-7 * math.cos(math.radians((la1 + la2) / 2))
    return math.hypot(dx, la2 - la1) * 111_195


def pct(values, q):
    v = sorted(values)
    if not v:
        return None
    return v[min(len(v) - 1, int(q * (len(v) - 1) + 0.5))]
