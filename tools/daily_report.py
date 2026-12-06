#!/usr/bin/env python3
"""回収した記録から日報を作る。「今日はちゃんと測れていたか」を読む。

    python3 tools/daily_report.py ARCHIVE_DIR [--boot N] [--out report.md]

ARCHIVE_DIR は、zerometry/（/var/lib/zerometry の写し）を持つ場所。
位置の値は読まず、書かない。ただし時刻を書くので、日報もリポジトリの外に置く。
"""
import argparse
import collections
import datetime as dt
import glob
import json
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import zlogger  # noqa: E402

WEEK_MS = 604800 * 1000
JST = dt.timezone(dt.timedelta(hours=9))
LONG_GAP = 60  # 3D がこの秒数以上ない区間を挙げる


def read_boot(paths):
    rows, bad = [], 0
    for path in paths:
        sc = zlogger.Scanner()
        with open(path, "rb") as f:
            for fr in sc.feed(f.read()):
                if fr[2] != zlogger.NAV or fr[3] != zlogger.NAV_PVT:
                    continue
                p = fr[6:-2]
                itow, valid, fixok, unix = zlogger.pvt_time(fr)
                fix3d = bool(fixok) and p[20] == 3
                rows.append((itow, valid, fix3d, p[23], struct.unpack_from("<I", p, 40)[0] / 1000, unix))
        bad += sc.bad
    return rows, bad


def clock(unix):
    return dt.datetime.fromtimestamp(unix, JST).strftime("%m-%d %H:%M:%S")


def median(v):
    v = sorted(v)
    return v[len(v) // 2] if v else None


def summarize(rows, bad):
    # 欠け：時刻のある記録どうしの間隔から、間に挟まる記録（時刻のないもの）の数を引く。
    # 挿し直した直後は、時刻のない記録が続く
    timed = [(i, r[0]) for i, r in enumerate(rows) if r[1] & 2]
    missing = sum(max(0, round((t1 - t0) % WEEK_MS / 1000) - (i1 - i0))
                  for (i0, t0), (i1, t1) in zip(timed, timed[1:]))
    ok = [r for r in rows if r[2]]
    utc = [r[5] for r in rows if r[5]]
    gaps, run = [], []
    for r in rows + [None]:
        if r is not None and not r[2]:
            run.append(r)
            continue
        if len(run) >= LONG_GAP:
            first = next((x[5] for x in run if x[5]), None)
            gaps.append((clock(first) if first else "時刻なし", len(run)))
        run = []
    return dict(
        epochs=len(rows), bad=bad,
        missing=missing,
        first=clock(utc[0]) if utc else "-", last=clock(utc[-1]) if utc else "-",
        fix_pct=100 * len(ok) / len(rows) if rows else 0.0,
        hacc=median([r[4] for r in ok]), numsv=median([r[3] for r in rows]),
        gaps=gaps)


def read_state(path):
    events = []
    if os.path.exists(path):
        with open(path, "rb") as f:
            for line in f.read().split(b"\n"):
                if line.strip(b"\0"):
                    try:
                        events.append(json.loads(line))
                    except ValueError:
                        events.append({"event": "unreadable"})
    return events


def report(directory, only=None):
    data = os.path.join(directory, "zerometry")
    boots = collections.defaultdict(list)
    for path in sorted(glob.glob(os.path.join(data, "b*-s*.ubx"))):
        m = re.match(r"b(\d+)-s\d+\.ubx$", os.path.basename(path))
        if m:
            boots[int(m.group(1))].append(path)
    if only is not None:
        boots = {only: boots.get(only, [])}
    if not any(boots.values()):
        sys.exit(f"記録がありません: {data}")
    out = ["# zerometry 日報", "",
           "時刻は JST。位置の値は含まない。このファイルはリポジトリに入れない。", "",
           "| 起動 | 記録（通） | 最初〜最後（時刻が確定した分） | 欠け | 誤り | 3D % | hAcc 中央値 m | 衛星 中央値 |",
           "|---:|---:|---|---:|---:|---:|---:|---:|"]
    detail = []
    for n in sorted(boots):
        rows, bad = read_boot(boots[n])
        s = summarize(rows, bad)
        hacc = "-" if s["hacc"] is None else f"{s['hacc']:.1f}"
        out.append(f"| {n} | {s['epochs']} | {s['first']} 〜 {s['last']} | {s['missing']} | {s['bad']} | "
                   f"{s['fix_pct']:.1f} | {hacc} | {s['numsv'] if s['numsv'] is not None else '-'} |")
        events = read_state(os.path.join(data, f"b{n:05d}-state.jsonl"))
        count = collections.Counter(e["event"] for e in events)
        notes = [f"{k} {count[k]}" for k in ("device_lost", "watchdog", "reopened", "unreadable") if count[k]]
        for e in events:
            if e["event"] == "clock":
                notes.append(f"時計の差 {e.get('sys_minus_gnss_s')} 秒" + ("（合わせた）" if e.get("set") else ""))
            if e["event"] == "configured" and not all(x.get("ack") for x in e.get("steps", [])):
                notes.append("設定に ACK のない段あり")
        if not events:
            notes.append("状態の記録なし（10 分未満で電源が切れた起動はこうなる）")
        marks = read_state(os.path.join(data, f"b{n:05d}-marks.jsonl"))
        if marks:
            times = ", ".join(clock(m["t_sys"]).split(" ")[1] for m in marks if "t_sys" in m)
            notes.append(f"「ここ」の印 {len(marks)} 回：{times}（システム時計。時計が合う前の印は日付が外れる）")
        if s["gaps"] or notes:  # noqa
            detail += ["", f"## 起動 {n}", ""]
            detail += [f"- {x}" for x in notes]
            detail += [f"- 3D なし {sec} 秒（{when} から）" for when, sec in s["gaps"]]
    return "\n".join(out + detail) + "\n"


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("directory")
    p.add_argument("--boot", type=int)
    p.add_argument("--out")
    a = p.parse_args()
    text = report(a.directory, a.boot)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text)
    print(text, end="")


if __name__ == "__main__":
    main()
