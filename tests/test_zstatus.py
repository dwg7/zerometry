import os
import struct
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import zmark  # noqa: E402
import zstatus  # noqa: E402

PVT = dict(fixType=3, numSV=9, hAcc=4200)


class SentenceTest(unittest.TestCase):
    def test_good_fix(self):
        s = zstatus.sentence(True, PVT, 1.0, "connected", 2)
        self.assertEqual(s, "Logger is running. Three D fix, 9 satellites, about 4 meters. Wi-Fi is connected. 2 marks.")

    def test_old_report_says_how_old(self):
        s = zstatus.sentence(True, PVT, 290.0, "connected", 0)
        self.assertIn("about 4 meters, 5 minutes ago.", s)

    def test_no_fix_says_so(self):
        s = zstatus.sentence(True, dict(fixType=0, numSV=2, hAcc=50000), 1.0, "down", 0)
        self.assertIn("No fix, 2 satellites.", s)
        self.assertIn("Wi-Fi is down.", s)

    def test_stale_or_missing_means_quiet_receiver(self):
        self.assertIn("receiver is quiet", zstatus.sentence(True, PVT, 800.0, "connected", 0))
        self.assertIn("receiver is quiet", zstatus.sentence(True, None, None, "connected", 0))

    def test_logger_down_and_wifi_off(self):
        s = zstatus.sentence(False, None, None, "off", 1)
        self.assertEqual(s, "Logger is not running. Wi-Fi is off. 1 mark.")

    def test_same_place_only_when_long_and_fixed(self):
        say = lambda pvt, s: zstatus.sentence(True, pvt, 1.0, "connected", 0, s)
        self.assertIn("about 4 meters. Same place for 12 minutes. Wi-Fi", say(PVT, 12 * 60 + 50))
        self.assertNotIn("Same place", say(PVT, 179))
        self.assertNotIn("Same place", say(PVT, None))
        self.assertNotIn("Same place", say(dict(PVT, fixType=0), 600))

    def test_no_position_in_text(self):
        pvt = dict(PVT, lat=432000000, lon=1415000000)
        s = zstatus.sentence(True, pvt, 1.0, "connected", 0)
        self.assertNotIn("43", s.replace("Three D", ""))


def pvt_frame(num_sv=8):
    payload = struct.pack("<IHBBBBBBIiBBBBiiiiIIiiiiiIIH6s", 1000, 2026, 12, 6, 11, 0, 0, 7, 50, 0,
                          3, 1, 0, num_sv, 0, 0, 0, 0, 5000, 0, 0, 0, 0, 0, 0, 0, 0, 200, b"\0" * 6)
    body = b"\xb5\x62\x01\x07" + struct.pack("<H", 84) + payload
    a = b = 0
    for c in body[2:]:
        a = (a + c) & 255
        b = (b + a) & 255
    return body + bytes([a, b])


class LastPvtTest(unittest.TestCase):
    EMPTY = b"\0" * 100000

    def put(self, d, name, data):
        with open(os.path.join(d, name), "wb") as f:
            f.write(data)

    def test_new_segment_falls_back_to_the_previous_one(self):
        d = tempfile.mkdtemp()
        self.put(d, "b00001-s000.ubx", pvt_frame(8) * 3 + self.EMPTY)
        self.put(d, "b00001-s001.ubx", self.EMPTY)
        self.assertEqual(zstatus.last_pvt(d)[0]["numSV"], 8)

    def test_just_started_does_not_use_the_previous_boot(self):
        d = tempfile.mkdtemp()
        self.put(d, "b00001-s000.ubx", pvt_frame(8) * 3)
        self.put(d, "b00002-s000.ubx", self.EMPTY)
        pvt, age = zstatus.last_pvt(d)
        self.assertIsNone(pvt)
        self.assertIn("just started", zstatus.sentence(True, pvt, age, "connected", 0))
        self.assertIn("receiver is quiet", zstatus.sentence(True, None, 800.0, "connected", 0))

    def test_segment_1000_is_newer_than_999(self):
        d = tempfile.mkdtemp()
        self.put(d, "b00001-s999.ubx", pvt_frame(4))
        self.put(d, "b00001-s1000.ubx", pvt_frame(9))
        self.assertEqual(zstatus.last_pvt(d)[0]["numSV"], 9)

    def test_skips_preallocated_zero_tail(self):
        d = tempfile.mkdtemp()
        self.put(d, "b00001-s000.ubx", pvt_frame() * 3 + self.EMPTY)
        pvt, age = zstatus.last_pvt(d)
        self.assertEqual((pvt["fixType"], pvt["numSV"]), (3, 8))
        self.assertLess(age, 5)


def at(east_m=0.0, fix=3, hacc_m=5):
    """合成の位置（原点は実在の観測と無関係）。"""
    return dict(gnssFixOK=fix > 0, fixType=fix, hAcc=hacc_m * 1000, lat=0, lon=int(east_m / 111195 * 1e7))


class StayTest(unittest.TestCase):
    def feed(self, stay, t0, t1, **kw):
        for t in range(t0, t1):
            stay.feed(at(**kw), float(t))

    def test_counts_while_staying(self):
        s = zstatus.Stay()
        self.feed(s, 0, 601)
        self.assertEqual(s.seconds(600.0), 600)

    def test_short_jump_does_not_restart_but_leaving_does(self):
        s = zstatus.Stay()
        self.feed(s, 0, 300)
        self.feed(s, 300, 310, east_m=500)
        self.assertIsNone(s.seconds(309.0))  # 出かけている間は言わない
        self.feed(s, 310, 400)
        self.assertEqual(s.seconds(399.0), 399)
        self.feed(s, 400, 500, east_m=500)
        self.assertEqual(s.seconds(499.0), 499 - 415)

    def test_moving_never_grows(self):
        s = zstatus.Stay()
        for t in range(600):
            s.feed(at(east_m=1.3 * t), float(t))
            self.assertLess(s.seconds(float(t)) or 0, zstatus.SAME_PLACE_S)

    def test_no_fix_says_nothing_and_long_gap_restarts(self):
        s = zstatus.Stay()
        self.feed(s, 0, 300)
        self.feed(s, 300, 400, fix=0)
        self.assertIsNone(s.seconds(399.0))
        self.feed(s, 400, 500)
        self.assertEqual(s.seconds(499.0), 499)
        self.feed(s, 1000, 1100)
        self.assertEqual(s.seconds(1099.0), 99)


class LiveTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.live = os.path.join(self.dir, "latest.ubx")
        with open(os.path.join(self.dir, "b00001-s000.ubx"), "wb") as f:
            f.write(pvt_frame(4))

    def put(self, age=0):
        with open(self.live, "wb") as f:
            f.write(pvt_frame(9))
        os.utime(self.live, (time.time() - age,) * 2)

    def test_live_wins_over_the_record(self):
        self.put()
        self.assertEqual(zstatus.latest(self.dir, self.live)[0]["numSV"], 9)

    def test_without_live_reads_the_record(self):
        self.assertEqual(zstatus.latest(self.dir, self.live)[0]["numSV"], 4)

    def test_old_live_means_quiet(self):
        self.put(age=120)
        self.assertEqual(zstatus.latest(self.dir, self.live), (None, None))

    def test_marker_feeds_each_new_report_once(self):
        stay, fed = zstatus.Stay(), []
        stay.feed = lambda pvt, t: fed.append(pvt["numSV"])
        self.assertIsNone(zmark.watch_step(stay, None, self.live))
        self.put()
        frame = zmark.watch_step(stay, None, self.live)
        zmark.watch_step(stay, frame, self.live)
        self.assertEqual(fed, [9])


class DispatchTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.t = [100.0]
        self.calls = []
        self.m = zmark.Marker(self.dir, player=lambda: self.calls.append("cue"), mono=lambda: self.t[0],
                              actions={"status": lambda: self.calls.append("status"),
                                       "wifi": lambda: self.calls.append("wifi")})

    def test_next_and_previous_run_actions_without_a_mark(self):
        self.assertIsNone(self.m.on_key(163, 1))
        self.assertIsNone(self.m.on_key(165, 1))
        self.assertEqual(self.calls, ["status", "wifi"])
        self.assertFalse(any(f.endswith("marks.jsonl") for f in os.listdir(self.dir)))

    def test_actions_debounce_independently(self):
        self.m.on_key(163, 1)
        self.t[0] += 0.5
        self.m.on_key(163, 1)  # 重なり：無視
        self.m.on_key(164, 1)  # 別の操作：通る
        self.assertEqual(self.calls, ["status", "cue"])

    def test_release_is_ignored(self):
        self.m.on_key(163, 0)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
