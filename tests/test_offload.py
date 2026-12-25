"""offload.sh --stop が、ロガーを起こせなかったときに黙って成功しないこと（ssh は偽物）。"""
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

FAKE_SSH = """#!/bin/sh
for cmd; do :; done   # 最後の引数が、装置で動かすコマンド
echo "$cmd" >>"$FAKE_LOG"
case $cmd in
    *"systemctl stop"*)  exit "${FAKE_STOP:-0}" ;;
    *"systemctl start"*) exit "${FAKE_START:-0}" ;;
    *sha256sum*)         cd "$FAKE_DEVICE" && find zerometry -type f | sort | xargs shasum -a 256 ;;
    *"tar -C"*)          [ -z "${FAKE_GROW:-}" ] || echo x >>"$FAKE_DEVICE/zerometry/$FAKE_GROW"
                         tar -C "$FAKE_DEVICE" -cf - zerometry ;;
    *) exit 99 ;;
esac
"""


@unittest.skipUnless(shutil.which("shasum"), "shasum がない")
class OffloadRestartTest(unittest.TestCase):
    def run_offload(self, stop=True, **env):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = tmp.name
        bin_, dev = os.path.join(d, "bin"), os.path.join(d, "device", "zerometry")
        os.makedirs(bin_)
        os.makedirs(dev)
        shutil.copy(os.path.join(ROOT, "tests", "fixtures", "first-fix.ubx"),
                    os.path.join(dev, "b00001-s000.ubx"))
        for name in ("b00001-state.jsonl", "b00002-state.jsonl", "b00002-marks.jsonl"):
            open(os.path.join(dev, name), "w").close()
        for name, body in (("ssh", FAKE_SSH), ("sleep", "#!/bin/sh\n")):
            path = os.path.join(bin_, name)
            with open(path, "w") as f:
                f.write(body)
            os.chmod(path, 0o755)
        log = os.path.join(d, "ssh.log")
        e = dict(os.environ, PATH=bin_ + os.pathsep + os.environ["PATH"], FAKE_LOG=log,
                 FAKE_DEVICE=os.path.join(d, "device"), ZM_ARCHIVE=os.path.join(d, "archive"), **env)
        r = subprocess.run(["sh", os.path.join(ROOT, "tools", "offload.sh"), *(["--stop"] if stop else []), "fake"],
                           env=e, capture_output=True, text=True, timeout=60)
        with open(log) as f:
            return r, f.read()

    def test_success(self):
        r, log = self.run_offload()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ロガーを起こしました", r.stdout)
        self.assertEqual(log.count("systemctl start"), 1)

    def test_restart_failure_is_loud(self):
        r, log = self.run_offload(FAKE_START="255")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("ロガーを起こせませんでした", r.stderr)
        self.assertEqual(log.count("systemctl start"), 3)

    def test_failed_stop_still_tries_restart(self):
        r, log = self.run_offload(FAKE_STOP="255")
        self.assertEqual(r.returncode, 255, r.stderr)
        self.assertEqual(log.count("systemctl start"), 1)

    def test_files_growing_during_copy(self):
        for name, code in (("b00002-state.jsonl", 0), ("b00002-marks.jsonl", 0), ("b00001-state.jsonl", 1)):
            with self.subTest(name=name):
                r, _ = self.run_offload(stop=False, FAKE_GROW=name)
                self.assertEqual(r.returncode, code, r.stderr)


if __name__ == "__main__":
    unittest.main()
