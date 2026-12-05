#!/usr/bin/env python3
"""公開区間の抜粋（CSV と区切りの JSON、どちらもリポジトリの外）の読み出し。"""
import csv
import json
import math

HEAD_HALF = 3          # 位置の弦で向きを出すときの前後の秒数
HEAD_CHORD = 4.0       # その弦がこれ未満なら向きを使わない（m）
MAX_HACC = 60.0        # これより悪い測位は使わない（m）
MAP_SIGMA = 4.0        # 地図と車線位置などの誤差として hAcc に足す分（m、仮定）


def sec(hms):
    h, m, s = hms.split(":")
    return int(h) * 3600 + int(m) * 60 + int(s)


def hms(t):
    return "%02d:%02d:%02d" % (t // 3600, t // 60 % 60, t % 60)


def read_csv(path, proj):
    rows = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            ok = r["gnssFixOK"] == "1" and r["fixType"] in ("2", "3")
            num = lambda k: float(r[k]) if r[k] != "" else None
            d = dict(t=sec(r["jst"]), ok=ok, mode=r["mode"], v=num("gSpeed_mps"),
                     head=num("headMot_deg"), hacc=num("hAcc_m"), sacc=num("sAcc_mps"),
                     nsv=int(r["numSV"]))
            if ok:
                d["x"], d["y"] = proj.xy(float(r["lon"]), float(r["lat"]))
                d["ok"] = d["hacc"] <= MAX_HACC
            rows.append(d)
    return rows


def parts(segments_path):
    """線にする区間（徒歩・バス）。[(名前, 手段, 開始秒, 終了秒)]"""
    with open(segments_path, encoding="utf-8") as f:
        pub = json.load(f)["public"]
    out, n = [], {}
    for p in pub["parts"]:
        if p.get("line"):
            kind = "bus" if p["mode"] == "バス" else "walk"
            n[kind] = n.get(kind, 0) + 1
            out.append(("%s%d" % (kind, n[kind]), kind, sec(p["start"]), sec(p["end"])))
    return out, [(p["mode"], sec(p["start"]), sec(p["end"])) for p in pub["parts"]]


def fixes(rows, t0, t1, kind):
    """区間の 1 秒ごとの入力。使えないエポックは None。"""
    by_t = {r["t"]: r for r in rows if t0 <= r["t"] <= t1}
    out = []
    for t in range(t0, t1 + 1):
        r = by_t.get(t)
        if r is None or not r["ok"]:
            out.append(None)
            continue
        v = r["v"]
        if kind == "walk" and r["sacc"] >= 2.0:
            v = min(v, 2.0)                  # 速度の精度が悪いときの偽の速さを抑える
        hx = hy = None
        if r["head"] is not None:
            hx, hy = math.sin(math.radians(r["head"])), math.cos(math.radians(r["head"]))
        else:
            a, b = by_t.get(t - HEAD_HALF), by_t.get(t + HEAD_HALF)
            if a and b and a["ok"] and b["ok"]:
                dx, dy = b["x"] - a["x"], b["y"] - a["y"]
                n = math.hypot(dx, dy)
                if n >= HEAD_CHORD:
                    hx, hy = dx / n, dy / n
        out.append(dict(t=t, x=r["x"], y=r["y"], z=0.0, v=v, rawv=r["v"], hacc_raw=r["hacc"],
                        hAcc=math.hypot(r["hacc"], MAP_SIGMA), sacc=r["sacc"], hx=hx, hy=hy,
                        velE=v * hx if hx is not None else v,
                        velN=v * hy if hx is not None else 0.0))
    return out
