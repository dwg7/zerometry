#!/usr/bin/env python3
"""統合版の線から、dwg7/michiyuki の director-plan（follow）の下書きを作る。

**出力は軌跡の経緯度を含む。リポジトリの外に置く。**
入れるもの：路線バス（往路・復路は別の線）と、幾春別の徒歩（折り返しは別の線）。
映像の線からは、小さな輪と寄り道（駐車場の回り込みなど）も除く。
入れないもの：岩見沢の徒歩（測位が散り、線が信頼できない）、屋内と未確認の
滞在の位置（その場所から INDOOR_KEEP_OUT m 以内の線も切る）、時刻、
測った速度、GNSS の高さ。

使い方:
    python3 -I flythrough.py MAPDIR PUBLIC.csv SEGMENTS.json MATCHDIR SCHEMA.json OUTDIR
SCHEMA.json は michiyuki の schema/director-plan.schema.json の写し。
michiyuki のコンパイルはしない。確かめるのはスキーマの一部と、読んだ
コンパイラの前提のいくつかと、線の平滑化をまねた旋回の見積もりだけ。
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
SHARP = 100.0                         # 平滑化した線の旋回がこれ（度/100 m）を超えたら注を付ける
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


def smoothed_turn(line, lead):
    """コンパイラの前処理（5 m で取り直し、200 m 幅の平均を 2 回）をまねた、道のり当たりの旋回。

    (最大 度/100 m, 平滑化後の長さ m, 元の線から離れる最大 m)
    """
    a, b = line[0], line[1]
    d = math.dist(a, b) or 1.0
    xy = [(a[0] - (b[0] - a[0]) / d * lead, a[1] - (b[1] - a[1]) / d * lead)] + line
    cum = [0.0]
    for p, q in zip(xy, xy[1:]):
        cum.append(cum[-1] + math.dist(p, q))
    n = max(2, int(math.ceil(cum[-1] / 5.0)) + 1)
    ds = cum[-1] / (n - 1)
    s, j = [], 1
    for i in range(n):
        t = i * ds
        while j < len(cum) - 1 and cum[j] < t:
            j += 1
        f = min(1.0, max(0.0, (t - cum[j - 1]) / (cum[j] - cum[j - 1]))) if cum[j] > cum[j - 1] else 0.0
        s.append((xy[j - 1][0] + (xy[j][0] - xy[j - 1][0]) * f, xy[j - 1][1] + (xy[j][1] - xy[j - 1][1]) * f))
    half = int(math.ceil(200.0 / ds)) // 2

    def mean(v):
        def at(k):
            if k < 0:
                return 2 * v[0] - v[min(n - 1, -k)]
            if k > n - 1:
                return 2 * v[n - 1] - v[max(0, 2 * (n - 1) - k)]
            return v[k]
        return [sum(at(k) for k in range(i - half, i + half + 1)) / (2 * half + 1) for i in range(n)]
    sm = list(zip(mean(mean([p[0] for p in s])), mean(mean([p[1] for p in s]))))
    scum = [0.0]
    for p, q in zip(sm, sm[1:]):
        scum.append(scum[-1] + math.dist(p, q))
    worst, k = 0.0, 5                       # 前後 25 m の向きの差を、道のり 100 m 当たりに
    for i in range(k, n - k):
        u, v, w = sm[i - k], sm[i], sm[i + k]
        span = (scum[i + k] - scum[i - k]) / 2
        if span < 5:
            continue
        turn = math.degrees(math.atan2(w[1] - v[1], w[0] - v[0]) - math.atan2(v[1] - u[1], v[0] - u[0]))
        worst = max(worst, abs((turn + 180) % 360 - 180) / span * 100)
    off = max(math.dist(p, q) for p, q in zip(s, sm))
    return worst, sum(math.dist(p, q) for p, q in zip(sm, sm[1:])), off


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
    report = dict(excluded_parts=["walk1", "walk2", "walk6"], lines=[], dropped=[], loops_cut=[])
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
        n = 0
        for xy in pieces:
            if plen(xy) < MIN_LINE:
                report["dropped"].append(dict(part=name, length_m=round(plen(xy))))
                continue
            n += 1
            key = "%s-%d" % (name, n)
            s = simplify(xy, TOLERANCE[kind])
            fr = FRAMING[kind]
            plan["lines"][key] = dict(name=key, path=[[round(c, 6) for c in proj.lonlat(*q)] for q in s])
            count = sum(1 for k in plan["lines"] if k.startswith(name + "-"))
            plan["beats"].append(dict(purpose="%s（%d）" % (LABEL[name], count), subject=key,
                                      framing=dict(fr), motion=dict(type="follow", line=key)))
            lead = fr["height_m"] * math.tan(math.radians(fr["pitch_deg"]))
            turn, length, off = smoothed_turn(s, lead)
            if turn > SHARP:
                plan["beats"][-1]["_note"] = "旋回が急（平滑化後の見積もり %.0f 度/100 m）。映像で確かめる" % turn
            report["lines"].append(dict(
                line=key, length_m=round(plen(s)), points=len(s), look_ahead_m=round(lead),
                smoothed_max_turn_deg_per_100m=round(turn, 1),
                speed_for_15dps_mps=round(15 * 100 / turn, 1) if turn > 0 else None,
                smoothing_moves_up_to_m=round(off),
                min_distance_to_indoor_m=round(min(math.dist(q, c) for q in xy for c in centres))))
    for b in plan["beats"]:                     # 1 本だけの区間は番号を付けない
        part = b["subject"].rsplit("-", 1)[0]
        if sum(1 for k in plan["lines"] if k.startswith(part + "-")) == 1:
            b["purpose"] = LABEL[part]
    with open(schema_path, encoding="utf-8") as f:
        schema = json.load(f)
    report["schema_errors"] = check(plan, schema, schema)
    report["schema_keywords_not_checked"] = sorted(unchecked(schema))
    pre = []
    for b in plan["beats"]:
        ln = plan["lines"].get(b["motion"]["line"])
        if ln is None or len(ln["path"]) < 2 or ln["path"][0] == ln["path"][1]:
            pre.append(b["subject"] + ": line")
        if not (b["framing"]["height_m"] > 0 and 0 < b["framing"]["pitch_deg"] < 85):
            pre.append(b["subject"] + ": framing")
    report["compiler_preconditions_errors"] = pre
    os.makedirs(outdir, exist_ok=True)
    os.chmod(outdir, 0o700)
    with open(os.path.join(outdir, "director-plan.json"), "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
    with open(os.path.join(outdir, "director-plan-check.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
