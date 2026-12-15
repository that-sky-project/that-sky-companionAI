"""Windows 本地无害进程：不依赖账号模块或外部程序。"""
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

CLIENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLIENT / "app"))
import xg_exec


def capture(script, *args, timeout=4, **kwargs):
    return xg_exec.run([sys.executable, "-B", "-c", script, *args],
                       cwd=CLIENT, capture_output=True, timeout=timeout, **kwargs)


@unittest.skipUnless(os.name == "nt", "Windows 匿名管道回归")
class TimedCaptureTests(unittest.TestCase):
    def test_inherited_handles(self):
        # 直接子进程退出/超时两种情况：孙进程仍持有管道；父端关闭后它
        # 下一次写即自行退出。即使回归到原先的无限等待，夹具也有时间上限。
        grandchild = """
import os, time
end = time.monotonic() + 3
while time.monotonic() < end:
    try:
        os.write(1, b"alive")
        os.write(2, b"err")
    except OSError:
        break
    time.sleep(.02)
"""
        child = """
import subprocess, sys, time
subprocess.Popen([sys.executable, "-B", "-c", sys.argv[1]],
                 stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr,
                 creationflags=subprocess.CREATE_NO_WINDOW)
time.sleep(float(sys.argv[2]))
"""
        for seconds in ("0", "4"):
            with self.subTest(seconds=seconds):
                start = time.monotonic()
                with self.assertRaises(subprocess.TimeoutExpired) as cm:
                    capture(child, grandchild, seconds, text=True, input="test", timeout=.8)
                self.assertLess(time.monotonic() - start, 2)
                self.assertIn(b"alive", cm.exception.stdout)
                self.assertIn(b"err", cm.exception.stderr)

    def test_stdin_full(self):
        start = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            capture("import time; time.sleep(3)", input=b"x" * 300000, timeout=.3)
        self.assertLess(time.monotonic() - start, 2)

    def test_duplex_text_and_bytes(self):
        child = ("import sys; sys.stderr.buffer.write(b'e' * 120000); "
                 "sys.stdout.buffer.write(sys.stdin.buffer.read())")
        text = "中文\n" * 50000
        p = capture(child, input=text, text=True, encoding="utf-8", check=True)
        self.assertEqual((p.stdout, p.stderr), (text, "e" * 120000))
        binary = bytes(range(256)) * 900
        p = capture(child, input=binary, check=True)
        self.assertEqual((p.stdout, p.stderr), (binary, b"e" * 120000))

    def test_early_exit_and_check(self):
        with self.assertRaises(subprocess.CalledProcessError) as cm:
            capture("import sys; print('done'); sys.exit(7)",
                    input="a" * 300000, text=True, check=True)
        self.assertEqual((cm.exception.returncode, cm.exception.stdout), (7, "done\n"))


if __name__ == "__main__":
    unittest.main()
