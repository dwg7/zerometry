import os
import struct
import sys
import tempfile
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
