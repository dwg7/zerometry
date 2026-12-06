import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools", "site"))
import build_map  # noqa: E402

# Synthetic data (not a real place): a straight road 3 km east along latitude 40.
LINE = [[135.0 + i * 0.0035, 40.0] for i in range(11)]


def matched():
    return {"features": [{"properties": {"part": p, "order": 1}, "geometry": {"type": "LineString", "coordinates": c}}
                         for p, c in (("bus1", LINE), ("bus2", LINE[::-1]), ("walk1", LINE))]}


def speed_rows():
    rows = []
    for part in ("bus1", "bus2"):
        total = build_map.dist(LINE[0], LINE[-1])
        for i in range(301):
            s = total * i / 300
            lo = 100 if part == "bus1" else 190  # the same place, seen from the other direction
            v = 0.1 if lo <= i < lo + 10 else 10.0  # a stop of 10 s
            rows.append({"part": part, "s_union_m": s, "gSpeed_mps": v,
                         "s_ref_m": s if part == "bus1" else total - s})
    return rows


PUBLIC = {"features": [{"geometry": {"type": "LineString", "coordinates": LINE}}]}


class BuildMapTest(unittest.TestCase):
    def test_builds_only_buses_with_allowed_keys(self):
        d = build_map.build(matched(), speed_rows(), PUBLIC)
        build_map.check(d, PUBLIC)
        kinds = {(f["properties"]["kind"], f["properties"]["ride"]) for f in d["features"]}
        self.assertEqual(kinds, {("ride", "outbound"), ("ride", "return"), ("stop", "outbound"), ("stop", "return")})
        stops = [f["properties"] for f in d["features"] if f["properties"]["kind"] == "stop"]
        self.assertTrue(all(s["seconds"] == 10 for s in stops))

    def test_same_place_has_same_km_in_both_rides(self):
        d = build_map.build(matched(), speed_rows(), PUBLIC)
        stops = {f["properties"]["ride"]: f["properties"]["km"] for f in d["features"] if f["properties"]["kind"] == "stop"}
        self.assertAlmostEqual(stops["outbound"], stops["return"], delta=0.3)

    def test_fails_outside_public_box(self):
        d = build_map.build(matched(), speed_rows(), PUBLIC)
        d["features"][0]["geometry"]["coordinates"][0] = [136.0, 40.0]
        with self.assertRaises(SystemExit):
            build_map.check(d, PUBLIC)

    def test_fails_on_extra_key(self):
        d = build_map.build(matched(), speed_rows(), PUBLIC)
        d["features"][0]["properties"]["jst"] = "09:30:18"
        with self.assertRaises(SystemExit):
            build_map.check(d, PUBLIC)

    def test_coordinates_are_rounded(self):
        d = build_map.build(matched(), speed_rows(), PUBLIC)
        for f in d["features"]:
            cs = f["geometry"]["coordinates"]
            for x, y in (cs if f["geometry"]["type"] == "LineString" else [cs]):
                self.assertEqual((x, y), (round(x, 5), round(y, 5)))


if __name__ == "__main__":
    unittest.main()
