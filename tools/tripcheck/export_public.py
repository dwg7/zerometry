#!/usr/bin/env python3
"""公開区間の抜粋（CSV と GeoJSON）を作る。出力はリポジトリの外に置くこと。

  python3 export_public.py ARCHIVE_DIR BOOT SEGMENTS.json OUTDIR

SEGMENTS.json の "public" に区間を書く：{"start": "HH:MM:SS", "end": "HH:MM:SS",
"parts": [{"start":…, "end":…, "mode":…, "line": true（GeoJSON の線にする）}]}
値の扱いは receiver-manual.md 3.1：条件を満たさない欄は空にする。
GeoJSON は 3D かつ gnssFixOK の点だけで、5 秒を超える切れ目で線を分ける。
"""
import argparse
import csv
import datetime as dt
import json
import os
import subprocess

from load import load, jst, unix_of
from modes import head_ok

COLUMNS = ("utc jst lat lon hMSL_m gSpeed_mps headMot_deg hAcc_m vAcc_m sAcc_mps "
           "fixType gnssFixOK numSV mode").split()


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("directory")
    p.add_argument("boot", type=int)
    p.add_argument("segments")
    p.add_argument("outdir")
    a = p.parse_args()
    out = os.path.abspath(a.outdir)
    if subprocess.run(["git", "-C", out, "rev-parse"], capture_output=True).returncode == 0:
        raise SystemExit("出力先が git の作業ツリーの中です。リポジトリの外を指定してください")
    cfg = json.load(open(a.segments, encoding="utf-8"))
    date, pub = cfg["date"], cfg["public"]
    lo, hi = unix_of(date, pub["start"]), unix_of(date, pub["end"])
    parts = [(unix_of(date, s["start"]), unix_of(date, s["end"]), s) for s in pub["parts"]]
    ep, _ = load(a.directory, a.boot)

    rows, lines, cur, prev = [], [], None, None
    for e in ep:
        t = round(e["unix"])
        if not lo <= t <= hi:
            continue
        part = next(s for x, y, s in parts if x <= t <= y)
        pos, alt = e["posok"], e["fix3d"]
        utc = dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        opt = lambda cond, v, d: f"{v:.{d}f}" if cond else ""
        rows.append([utc, jst(t),
                     opt(pos, e["lat"] * 1e-7, 7), opt(pos, e["lon"] * 1e-7, 7),
                     opt(alt, e["hMSL"] / 1000, 1), opt(e["spdok"], e["gSpeed"] / 1000, 3),
                     opt(head_ok(e), e["headMot"] * 1e-5, 1),
                     opt(pos, e["hAcc"] / 1000, 1), opt(alt, e["vAcc"] / 1000, 1),
                     opt(pos, e["sAcc"] / 1000, 2),
                     e["fixType"], int(e["gnssFixOK"]), e["numSV"], part["mode"]])
        if part.get("line") and alt:
            if cur is None or cur["part"] is not part or t - prev > 5:
                cur = dict(part=part, pts=[], t0=t)
                lines.append(cur)
            cur["pts"].append([round(e["lon"] * 1e-7, 7), round(e["lat"] * 1e-7, 7)])
            cur["t1"] = prev = t

    with open(os.path.join(out, "public-segment.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(COLUMNS)
        w.writerows(rows)
    features = [dict(type="Feature",
                     properties=dict(mode=x["part"]["mode"], start_jst=jst(x["t0"]), end_jst=jst(x["t1"]),
                                     points=len(x["pts"])),
                     geometry=dict(type="LineString", coordinates=x["pts"]))
                for x in lines if len(x["pts"]) > 1]
    with open(os.path.join(out, "public-segment.geojson"), "w", encoding="utf-8") as fh:
        json.dump(dict(type="FeatureCollection", features=features), fh, ensure_ascii=False, separators=(",", ":"))
    for name in ("public-segment.csv", "public-segment.geojson"):
        os.chmod(os.path.join(out, name), 0o600)
    print("rows", len(rows), "with position", sum(bool(r[2]) for r in rows), "features", len(features),
          "points", sum(len(f["geometry"]["coordinates"]) for f in features))
    for ft in features:
        print(" ", ft["properties"])
    la = [float(r[2]) for r in rows if r[2]]
    lon = [float(r[3]) for r in rows if r[3]]
    print("bbox (公開区間の中)", min(lon), min(la), max(lon), max(la))


if __name__ == "__main__":
    main()
