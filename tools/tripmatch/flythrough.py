#!/usr/bin/env python3
"""統合版の線から、dwg7/michiyuki の director-plan（follow）の下書きを作る。

**出力は軌跡の経緯度を含む。リポジトリの外に置く。**
入れるもの：路線バス（往路・復路は別の線）と、幾春別の徒歩（折り返しは別の線）。
映像の線からは、小さな輪と寄り道（駐車場の回り込みなど）も除く。
各 follow には speed_mps を、follow_sim.py のまねで見積もった方位の速さが
LIMIT_DPS 以下になる値で入れる。バスは timing.pace で全体を縮める。
2 つ書く：director-plan.json（往復）と director-plan-short.json（復路のバスなし）。
入れないもの：岩見沢の徒歩（測位が散り、線が信頼できない）、屋内と未確認の
滞在の位置（その場所から INDOOR_KEEP_OUT m 以内の線も切る）、時刻、
測った速度、GNSS の高さ。

使い方:
    python3 -I flythrough.py MAPDIR PUBLIC.csv SEGMENTS.json MATCHDIR SCHEMA.json OUTDIR
SCHEMA.json は michiyuki の schema/director-plan.schema.json の写し。
michiyuki のコンパイルはしない。確かめるのはスキーマの一部と、読んだ
コンパイラの前提のいくつかと、平らな地形を仮定したまねの見積もりだけ。
"""
import json
import math
import os
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "mapmatch"))
import maps  # noqa: E402
import trip  # noqa: E402
from export import ATTR, inside_repo, simplify  # noqa: E402
from follow_sim import Flight  # noqa: E402
from match import plen, split_turns  # noqa: E402
from schema_check import check, unchecked  # noqa: E402

KEEP_PARTS = ("bus1", "walk3", "walk4", "walk5", "bus2")     # 時間の順
LABEL = dict(bus1="往路の路線バス（岩見沢から幾春別へ）", bus2="復路の路線バス（幾春別から岩見沢へ）",
             walk3="幾春別の歩き 1", walk4="幾春別の歩き 2", walk5="幾春別の歩き 3")
FRAMING = dict(bus=dict(height_m=1000, pitch_deg=52), walk=dict(height_m=250, pitch_deg=52))
TOLERANCE = dict(bus=7.0, walk=5.0)
INDOOR_KEEP_OUT = 60.0
JOIN = 25.0
MIN_LINE = 150.0
SPEED_CAP = dict(bus=100, walk=30)    # speed_mps の上限（m/s、pace を掛ける前）
PACE = dict(bus=1.4, walk=1.0)
LIMIT_DPS = 14.0                      # 見積もりの方位の速さの上限（目安の 15 より少し下）
TRIM_STEP, TRIM_MAX = 50.0, 300.0     # 出だしの折れで注視が回り込むときに、頭を切る
SHORT_GAZE_OFF = 20.0                 # 注視までの道のりより短い線で、注視線がこれ以上離れるなら入れない
LOOP_NEAR, LOOP_MAX = 25.0, 500.0     # この距離まで戻る、道のりこの長さまでの輪や寄り道は映像の線から除く


def densify(line, step=5.0):
    """道のり step m ごとに取り直す（端は残す）。"""
    cum = [0.0]
    for p, q in zip(line, line[1:]):
        cum.append(cum[-1] + math.dist(p, q))
    n = max(1, int(round(cum[-1] / step)))
    out, j = [], 1
    for i in range(n + 1):
        t = cum[-1] * i / n
        while j < len(cum) - 1 and cum[j] < t:
            j += 1
        f = min(1.0, max(0.0, (t - cum[j - 1]) / (cum[j] - cum[j - 1]))) if cum[j] > cum[j - 1] else 0.0
        (x0, y0), (x1, y1) = line[j - 1], line[j]
        out.append((x0 + (x1 - x0) * f, y0 + (y1 - y0) * f))
    return out


def split_hairpins(line, span=12, limit=135.0):
    """隣の歩道を戻るような往復は、折り返しの所（前後約 60 m の向きの差が limit 度超）で分ける。"""
    d = densify(line)

    def turn(k):
        a, b, c = d[k - span], d[k], d[k + span]
        t = math.degrees(math.atan2(c[1] - b[1], c[0] - b[0]) - math.atan2(b[1] - a[1], b[0] - a[0]))
        return abs((t + 180) % 360 - 180)
    out, start, k = [], 0, span
    while k < len(d) - span:
        if turn(k) > limit:
            j = max(range(k, min(k + 2 * span, len(d) - span)), key=turn)
            out.append(d[start:max(start + 1, j - 1)])
            start, k = j + 2, j + 2 * span
        else:
            k += 1
    out.append(d[start:])
    return [x for x in out if len(x) > 1]


def cut_loops(line):
    """小さな輪と寄り道を飛ばす。(残りの折れ線, 除いた長さ m)。"""
    dense = densify(line)
    cum = [0.0]
    for p, q in zip(dense, dense[1:]):
        cum.append(cum[-1] + math.dist(p, q))
    out, i, removed = [], 0, 0.0
    while i < len(dense):
        out.append(dense[i])
        jump = None
        j = i + 1
        while j < len(dense) and cum[j] - cum[i] <= LOOP_MAX:
            if cum[j] - cum[i] >= 2 * LOOP_NEAR and math.dist(dense[i], dense[j]) < LOOP_NEAR:
                jump = j
            j += 1
        if jump:
            removed += cum[jump] - cum[i] - math.dist(dense[i], dense[jump])
            i = jump
        else:
            i += 1
    return out, removed


def keep_out(line, centres):
    """屋内の滞在の近くを切り落として、残りの折れ線の列。"""
    dense = []
    for p, q in zip(line, line[1:]):
        n = max(1, int(math.dist(p, q) // 2))
        dense += [(p[0] + (q[0] - p[0]) * i / n, p[1] + (q[1] - p[1]) * i / n) for i in range(n)]
    dense.append(line[-1])
    out, cur = [], []
    for p in dense:
        if all(math.dist(p, c) >= INDOOR_KEEP_OUT for c in centres):
            cur.append(p)
        else:
            if len(cur) > 1:
                out.append(cur)
            cur = []
    if len(cur) > 1:
        out.append(cur)
    return out


def join(pieces):
    """端が近く、向きが大きく反さない続きの線はつなぐ。"""
    out = []
    for p in pieces:
        if out and math.dist(out[-1][-1], p[0]) <= JOIN:
            a, b, c, d = out[-1][-2], out[-1][-1], p[0], p[1]
            dot = (b[0] - a[0]) * (d[0] - c[0]) + (b[1] - a[1]) * (d[1] - c[1])
            if dot >= 0:
                out[-1] = out[-1] + p
                continue
        out.append(list(p))
    return out


def cut_head(line, head):
    """線の頭を head m 切る。"""
    d = densify(line)
    k = int(round(head / 5.0))
    return d[k:] if k else line


def plan_flight(line, kind):
    """出だしを必要なだけ切り、speed_mps を決める。(切った長さ, 線, Flight, speed)。"""
    fr, pace = FRAMING[kind], PACE[kind]
    tried = []
    head = 0.0
    while head <= min(TRIM_MAX, plen(line) / 3):
        part = simplify(cut_head(line, head), TOLERANCE[kind]) if head else simplify(line, TOLERANCE[kind])
        flight = Flight(part, fr["height_m"], fr["pitch_deg"])
        speed = flight.best_speed(SPEED_CAP[kind], LIMIT_DPS / pace)
        if speed is not None:
            return head, part, flight, speed
        tried.append((flight.rate(5), head, part, flight))
        head += TRIM_STEP
    _, head, part, flight = min(tried, key=lambda t: t[0])
    return head, part, flight, 5


def main():
    mapdir, csv_path, seg_path, matchdir, schema_path, outdir = sys.argv[1:7]
    if inside_repo(outdir):
        raise SystemExit("OUTDIR はリポジトリの外にする")
    proj = maps.load_proj(mapdir)
    rows = trip.read_csv(csv_path, proj)
    _, all_parts = trip.parts(seg_path)
    with open(os.path.join(matchdir, "match-fused.json"), encoding="utf-8") as f:
        fused = {p["name"]: p for p in json.load(f)["parts"]}
    centres = []
    for mode, t0, t1 in all_parts:
        if mode.startswith("屋内") or mode.startswith("未確認"):
            w = [r for r in rows if t0 <= r["t"] <= min(t1, t0 + 4000) and r["ok"]]
            centres.append((statistics.median(r["x"] for r in w), statistics.median(r["y"] for r in w)))
    plan = dict(title="岩見沢と幾春別（下書き）",
                intent="公開区間の路線バスと幾春別の歩きを、地図に合わせた線に沿って見る。非公開の下書き。",
                subjects={}, lines={}, beats=[])
    plan["_attribution"] = ATTR
    plan["_status"] = "draft; not compiled"
    report = dict(excluded_parts=["walk1", "walk2", "walk6"], lines=[], dropped=[], loops_cut=[],
                  assumption="地形は平ら。follow_sim.py のまね。michiyuki は動かしていない")
    for name in KEEP_PARTS:
        p = fused[name]
        kind = p["kind"]
        pieces = []
        for ln in p["maps"]["union"]["lines"]:
            for turn in split_turns([tuple(q) for q in ln]):
                xy = [(q[0], q[1]) for q in turn]
                for part in keep_out(xy, centres) if kind == "walk" else [xy]:
                    part, cut_m = cut_loops(part)
                    if cut_m > 1:
                        report["loops_cut"].append(dict(part=name, removed_m=round(cut_m)))
                    pieces.append(part)
        pieces = join(pieces)
        if kind == "walk":                      # 隣の歩道を戻る往復は、つないだ後で分ける
            pieces = [h for x in pieces for h in split_hairpins(x)]
        count = 0
        for xy in pieces:
            if plen(xy) < MIN_LINE:
                report["dropped"].append(dict(part=name, length_m=round(plen(xy)), why="短い"))
                continue
            head, part, flight, speed = plan_flight(xy, kind)
            off = flight.gaze_off(part)
            if plen(part) < flight.lead and off >= SHORT_GAZE_OFF:
                report["dropped"].append(dict(part=name, length_m=round(plen(part)),
                                              why="注視までの道のりより短く、形が残らない（注視線が %.0f m 離れる）" % off))
                continue
            count += 1
            key = "%s-%d" % (name, count)
            fr, pace = FRAMING[kind], PACE[kind]
            plan["lines"][key] = dict(name=key, path=[[round(c, 6) for c in proj.lonlat(*q)] for q in part])
            beat = dict(purpose="%s（%d）" % (LABEL[name], count), subject=key, framing=dict(fr),
                        motion=dict(type="follow", line=key, speed_mps=speed))
            if pace != 1.0:
                beat["timing"] = dict(pace=pace)
            plan["beats"].append(beat)
            seconds, rate, mid, edge = flight.paced(speed, pace)
            plain = flight.fly(speed)
            report["lines"].append(dict(
                line=key, length_m=round(plen(part)), points=len(part), head_cut_m=round(head),
                speed_mps=speed, pace=pace, est_seconds=round(seconds), est_seconds_pace1=round(plain[0]),
                est_max_bearing_dps=round(rate, 1), est_max_bearing_dps_pace1=round(plain[1], 1),
                est_accel_middle_mps2=round(mid, 1), est_accel_ends_mps2=round(edge, 1),
                gaze_leaves_line_up_to_m=round(off), look_ahead_m=flight.lead,
                min_distance_to_indoor_m=round(min(math.dist(q, c) for q in part for c in centres))))
    for b in plan["beats"]:                     # 1 本だけの区間は番号を付けない
        part = b["subject"].rsplit("-", 1)[0]
        if sum(1 for k in plan["lines"] if k.startswith(part + "-")) == 1:
            b["purpose"] = LABEL[part]
    with open(schema_path, encoding="utf-8") as f:
        schema = json.load(f)
    short = dict(plan, title=plan["title"] + "・短い版",
                 intent=plan["intent"] + "復路のバス（往路と同じ道）は入れない。",
                 beats=[b for b in plan["beats"] if not b["subject"].startswith("bus2")])
    short["lines"] = {k: v for k, v in plan["lines"].items() if not k.startswith("bus2")}
    report["schema_keywords_not_checked"] = sorted(unchecked(schema))
    os.makedirs(outdir, exist_ok=True)
    os.chmod(outdir, 0o700)
    report["plans"] = {}
    for fn, p in (("director-plan.json", plan), ("director-plan-short.json", short)):
        pre = []
        for b in p["beats"]:
            ln = p["lines"].get(b["motion"]["line"])
            if ln is None or len(ln["path"]) < 2 or ln["path"][0] == ln["path"][1]:
                pre.append(b["subject"] + ": line")
            if not (b["framing"]["height_m"] > 0 and 0 < b["framing"]["pitch_deg"] < 85):
                pre.append(b["subject"] + ": framing")
            if not b["motion"].get("speed_mps", 0) > 0:
                pre.append(b["subject"] + ": speed_mps")
        used = [x for x in report["lines"] if x["line"] in p["lines"]]
        report["plans"][fn] = dict(
            beats=len(p["beats"]), schema_errors=check(p, schema, schema), compiler_preconditions_errors=pre,
            est_seconds=sum(x["est_seconds"] for x in used),
            est_seconds_without_pace=sum(x["est_seconds_pace1"] for x in used),
            est_max_bearing_dps=max(x["est_max_bearing_dps"] for x in used))
        with open(os.path.join(outdir, fn), "w", encoding="utf-8") as f:
            json.dump(p, f, ensure_ascii=False, indent=1)
    with open(os.path.join(outdir, "director-plan-check.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
