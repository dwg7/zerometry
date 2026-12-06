#!/usr/bin/env python3
"""Write the site's speed data from the private speed profile.

    python3 tools/site/build_data.py SPEED_PROFILE.csv docs/data/bus-speed.json

The input stays outside the repository. The output holds only distance along
the road, speed and stop lengths: no coordinates and no clock times. The script
checks this before writing and fails otherwise.

Columns used: part (bus1 = outbound, bus2 = return), gSpeed_mps, sAcc_mps, s_ref_m
(distance along the outbound road line).
"""
import csv
import json
import statistics
import sys

PARTS = {"bus1": "outbound", "bus2": "return"}
STOP_V, STOP_MIN, STOP_SACC = 0.5, 5, 2.0  # m/s, s (same rule as tools/tripmatch/speed.py:
# stopped = gSpeed < max(STOP_V, STOP_SACC * sAcc))


def is_stop(v, sacc):
    return v < max(STOP_V, STOP_SACC * sacc)


def stops(rows):
    out, run = [], []
    for r in rows + [None]:
        if r is not None and is_stop(r[1], r[2]):
            run.append(r)
            continue
        if len(run) >= STOP_MIN:
            out.append([round(statistics.median(s for s, _, _ in run) / 1000, 2), len(run)])
        run = []
    return out


def main(src, dst):
    with open(src, newline="") as f:
        table = list(csv.DictReader(f))
    data = {}
    for part, name in PARTS.items():
        rows = [(float(r["s_ref_m"]), float(r["gSpeed_mps"]), float(r["sAcc_mps"] or 0)) for r in table if r["part"] == part]
        if not rows:
            sys.exit(f"no rows for {part}")
        st = stops(rows)
        moving = [v for _, v, a in rows if not is_stop(v, a)]
        data[name] = {
            # one sample per second, in the order of travel: [km, km/h]
            "samples": [[round(s / 1000, 3), round(v * 3.6, 1)] for s, v, _ in rows],
            "stops": st,  # [km, seconds]
            "summary": {
                "mean_kmh": round(3.6 * sum(v for _, v, _ in rows) / len(rows), 1),
                "moving_mean_kmh": round(3.6 * sum(moving) / len(moving), 1),
                "max_kmh": round(3.6 * max(v for _, v, _ in rows), 1),
                "stops": len(st),
                "stop_seconds": sum(d for _, d in st),
            },
        }
    check(data)
    with open(dst, "w") as f:
        json.dump(data, f, separators=(",", ":"))
        f.write("\n")
    for name, d in data.items():
        print(name, len(d["samples"]), "samples", d["summary"])


def check(data):
    """Nothing but the expected keys and small numbers may leave."""
    assert set(data) == set(PARTS.values())
    for d in data.values():
        assert set(d) == {"samples", "stops", "summary"}
        for km, kmh in d["samples"]:
            assert 0 <= km <= 30 and 0 <= kmh <= 100, (km, kmh)
        for km, sec in d["stops"]:
            assert 0 <= km <= 30 and STOP_MIN <= sec <= 3600, (km, sec)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
