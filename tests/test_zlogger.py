import argparse
import glob
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import zlogger  # noqa: E402

OLD = b"old-record"


class StoreOverwriteTest(unittest.TestCase):
    """すでにある記録を、次の起動が上書きしないこと（合成データ）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def put(self, name, data):
        with open(os.path.join(self.dir, name), "wb") as f:
            f.write(data)

    def get(self, name):
        with open(os.path.join(self.dir, name), "rb") as f:
            return f.read()

    def record(self, prealloc=4096, before_add=None):
        a = argparse.Namespace(outdir=self.dir, prealloc=prealloc, sync="none",
                               state_sync=600.0, segment=3600.0)
        s = zlogger.Store(a)
        if before_add:
            before_add()
        s.add(b"new-record", 0.0)
        s.close()
        return s

    def test_fresh_directory_starts_at_1(self):
        self.assertEqual(self.record().boot, 1)

    def test_bootcount_is_incremented(self):
        self.put("bootcount", b"7\n")
        self.assertEqual(self.record().boot, 8)

    def test_broken_bootcount_keeps_old_records(self):
        for content in (None, b"", b"\0\0\0", b"garbage", b"\xff\xfe"):
            with self.subTest(content=content):
                for p in glob.glob(os.path.join(self.dir, "*")):
                    os.remove(p)
                self.put("b00001-s000.ubx", OLD)
                if content is not None:
                    self.put("bootcount", content)
                s = self.record()
                self.assertEqual(s.boot, 2)
                self.assertEqual(self.get("b00001-s000.ubx"), OLD)
                self.assertEqual(self.get("bootcount"), b"2\n")
                self.assertIn(b"bootcount_recovered", self.get("b00002-state.jsonl"))

    def test_stale_bootcount_skips_used_numbers(self):
        self.put("bootcount", b"2\n")
        self.put("b00005-state.jsonl", b"{}\n")
        self.assertEqual(self.record().boot, 6)

    def test_existing_segment_is_never_written(self):
        for prealloc in (4096, 0):
            with self.subTest(prealloc=prealloc):
                for p in glob.glob(os.path.join(self.dir, "*")):
                    os.remove(p)
                s = self.record(prealloc, before_add=lambda: self.put("b00001-s000.ubx", OLD))
                self.assertEqual(s.boot, 1)
                self.assertEqual(self.get("b00001-s000.ubx"), OLD)
                self.assertTrue(self.get("b00001-s001.ubx").startswith(b"new-record"))


class PublishTest(unittest.TestCase):
    def test_replaces_the_latest_frame(self):
        path = os.path.join(tempfile.mkdtemp(), "latest.ubx")
        zlogger.publish(path, b"first")
        zlogger.publish(path, b"2nd")
        with open(path, "rb") as f:
            self.assertEqual(f.read(), b"2nd")

    def test_missing_directory_is_ignored(self):
        zlogger.publish(os.path.join(tempfile.mkdtemp(), "no", "latest.ubx"), b"x")


if __name__ == "__main__":
    unittest.main()
