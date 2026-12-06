import json
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import zmark  # noqa: E402


def ev(code, value, kind=1):
    return struct.pack("llHHi", 0, 0, kind, code, value)


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class MarkerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        with open(os.path.join(self.dir, "bootcount"), "w") as f:
            f.write("7\n")
        self.clock, self.played = Clock(), []
        self.m = zmark.Marker(self.dir, player=lambda: self.played.append(1), wall=lambda: 1.8e9, mono=self.clock)

    def lines(self, boot=7):
        with open(os.path.join(self.dir, f"b{boot:05d}-marks.jsonl")) as f:
            return [json.loads(x) for x in f]

    def test_parse_keeps_only_key_events(self):
        data = ev(0, 0, kind=0) + ev(164, 1) + ev(164, 0)
        self.assertEqual(list(zmark.parse_events(data)), [(164, 1), (164, 0)])

    def test_press_of_play_or_pause_makes_a_mark_and_plays_the_cue(self):
        rec = self.m.on_key(201, 1)
        self.assertEqual((rec["boot"], rec["n"], rec["key"]), (7, 1, "pause"))
        self.assertEqual(len(self.played), 1)
        self.assertEqual(self.lines()[0]["t_sys"], 1.8e9)

    def test_release_other_keys_and_repeat_are_ignored(self):
        for code, value in ((200, 0), (200, 2), (163, 1), (165, 1)):
            self.assertIsNone(self.m.on_key(code, value))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "b00007-marks.jsonl")))

    def test_two_events_within_the_debounce_are_one_mark(self):
        self.assertIsNotNone(self.m.on_key(200, 1))
        self.clock.t += 0.5
        self.assertIsNone(self.m.on_key(201, 1))
        self.clock.t += 1.5
        self.assertEqual(self.m.on_key(164, 1)["n"], 2)
        self.assertEqual([x["n"] for x in self.lines()], [1, 2])

    def test_numbering_continues_after_a_restart_and_follows_the_boot(self):
        self.m.on_key(200, 1)
        again = zmark.Marker(self.dir, wall=lambda: 1.8e9, mono=self.clock)
        self.clock.t += 5
        self.assertEqual(again.on_key(200, 1)["n"], 2)
        with open(os.path.join(self.dir, "bootcount"), "w") as f:
            f.write("8\n")
        self.clock.t += 5
        self.assertEqual(again.on_key(200, 1)["n"], 1)
        self.assertEqual(len(self.lines(8)), 1)

    def test_a_missing_player_still_records(self):
        m = zmark.Marker(self.dir, player=None, mono=self.clock)
        self.assertIsNotNone(m.on_key(200, 1))

    def test_marks_are_private(self):
        self.m.on_key(200, 1)
        mode = os.stat(os.path.join(self.dir, "b00007-marks.jsonl")).st_mode & 0o777
        self.assertEqual(mode, 0o600)


if __name__ == "__main__":
    unittest.main()
