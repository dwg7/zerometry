#!/usr/bin/env python3
"""Write the data for the "Map of the day" page from the private matched line.

    python3 tools/site/build_map.py MATCHED.geojson SPEED_PROFILE.csv PUBLIC_SEGMENT.geojson OUT.json

Inputs stay outside the repository. Only the two bus rides (parts bus1 = outbound,
bus2 = return) are used: no walks, no indoor stays.

Output: one GeoJSON FeatureCollection.
  - "ride" lines: short pieces of the road line (about 100 m), each with the ride,
    its distance along the road (km) and the mean speed (km/h)
  - "stop" points: where the bus stood still for 5 s or more, with the length in seconds

The output holds no clock times. Coordinates are rounded to 5 decimals (about 1 m).
Before writing, the script checks that every point lies inside the box of the public
track (padded a little), that only the allowed keys appear, and that no key or value
looks like a time. It fails otherwise.
"""
import csv
import json
import math
import statistics
import sys

PARTS = {"bus1": "outbound", "bus2": "return"}
PIECE_M = 100.0
STOP_V, STOP_MIN = 0.5, 5  # m/s, s (same rule as build_data.py)
PAD_DEG = 0.0005
ALLOWED = {
    "ride": {"kind", "ride", "km", "kmh"},
    "stop": {"kind", "ride", "km", "seconds"},
}


def dist(a, b):
    """Metres between two [lng, lat] points (small distances)."""
    k = 111320.0
    dx = (b[0] - a[0]) * k * math.cos(math.radians((a[1] + b[1]) / 2))
    dy = (b[1] - a[1]) * k
    return math.hypot(dx, dy)


def line_of(features, part):
    """The ride's road line in order, as points with the distance along the line (m)."""
    pts = []
    for f in sorted((f for f in features if f["properties"]["part"] == part), key=lambda f: f["properties"]["order"]):
        for c in f["geometry"]["coordinates"]:
            if not pts or c != pts[-1]:
                pts.append(c)
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        cum.append(cum[-1] + dist(a, b))
    return pts, cum


def at(pts, cum, s):
    """The point at distance s (m) along the line."""
    s = min(max(s, 0.0), cum[-1])
    lo, hi = 0, len(cum) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if cum[mid] <= s:
            lo = mid
        else:
            hi = mid
    t = (s - cum[lo]) / (cum[hi] - cum[lo]) if cum[hi] > cum[lo] else 0.0
    return [pts[lo][0] + t * (pts[hi][0] - pts[lo][0]), pts[lo][1] + t * (pts[hi][1] - pts[lo][1])]


def rnd(p):
    return [round(p[0], 5), round(p[1], 5)]


def build(matched, speed_rows, public):
    out = []
    for part, name in PARTS.items():
        pts, cum = line_of(matched["features"], part)
        rows = [(float(r["s_union_m"]), float(r["gSpeed_mps"]), float(r["s_ref_m"])) for r in speed_rows if r["part"] == part]
        if not pts or not rows:
            sys.exit(f"no data for {part}")
        # km in the output is the distance on the outbound axis (s_ref), the same as
        # the speed chart, so the same place has the same km in both rides.
        # the road line (from the matcher) and the speed profile measure the same
        # distance; scale the line's own length onto the profile's end
        scale = rows[-1][0] / cum[-1] if cum[-1] else 1.0
        total = rows[-1][0]
        n = max(1, int(total // PIECE_M) + 1)
        for i in range(n):
            s0, s1 = i * PIECE_M, min(total, (i + 1) * PIECE_M)
            if s1 <= s0:
                continue
            sel = [(x, r) for s, x, r in rows if s0 <= s < s1]
            v = [x for x, _ in sel]
            if not v:
                continue
            a = [at(pts, cum, s0 / scale)]
            inner = [p for p, c in zip(pts, cum) if s0 / scale < c < s1 / scale]
            b = [at(pts, cum, s1 / scale)]
            out.append({"type": "Feature", "properties": {
                "kind": "ride", "ride": name, "km": round(sum(r for _, r in sel) / len(sel) / 1000, 2),
                "kmh": round(3.6 * sum(v) / len(v), 1)},
                "geometry": {"type": "LineString", "coordinates": [rnd(p) for p in a + inner + b]}})
        run = []
        for s, v, r in rows + [(None, None, None)]:
            if v is not None and v < STOP_V:
                run.append((s, r))
                continue
            if len(run) >= STOP_MIN:
                sm = statistics.median(x for x, _ in run)
                rm = statistics.median(y for _, y in run)
                out.append({"type": "Feature", "properties": {
                    "kind": "stop", "ride": name, "km": round(rm / 1000, 2), "seconds": len(run)},
                    "geometry": {"type": "Point", "coordinates": rnd(at(pts, cum, sm / scale))}})
            run = []
    return {"type": "FeatureCollection", "features": out}


def check(data, public):
    xs, ys = [], []
    for f in public["features"]:
        g = f["geometry"]
        cs = g["coordinates"] if g["type"] == "LineString" else [g["coordinates"]] if g["type"] == "Point" else []
        for c in cs:
            xs.append(c[0])
            ys.append(c[1])
    if not xs:
        sys.exit("the public track has no points")
    box = (min(xs) - PAD_DEG, min(ys) - PAD_DEG, max(xs) + PAD_DEG, max(ys) + PAD_DEG)
    for f in data["features"]:
        p = f["properties"]
        if set(p) != ALLOWED[p["kind"]]:
            sys.exit(f"unexpected keys: {sorted(p)}")
        g = f["geometry"]
        cs = g["coordinates"] if g["type"] == "LineString" else [g["coordinates"]]
        for x, y in cs:
            if not (box[0] <= x <= box[2] and box[1] <= y <= box[3]):
                sys.exit(f"a point is outside the public box: {x},{y}")
        for k, v in p.items():
            if isinstance(v, str) and ":" in v:
                sys.exit(f"{k} looks like a time: {v}")


def main(matched_p, speed_p, public_p, dst):
    matched = json.load(open(matched_p))
    public = json.load(open(public_p))
    with open(speed_p, newline="") as f:
        rows = list(csv.DictReader(f))
    data = build(matched, rows, public)
    check(data, public)
    with open(dst, "w") as f:
        json.dump(data, f, separators=(",", ":"))
        f.write("\n")
    rides = sum(1 for f in data["features"] if f["properties"]["kind"] == "ride")
    stops = len(data["features"]) - rides
    print(f"wrote {dst}: {rides} ride pieces, {stops} stops")


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    main(*sys.argv[1:])
