"""T153: real loopback POSTs during pack verification, one large walk and unlink.

Run the same test with XG_T153_BASELINE=1 on the unmodified client to measure
the old conflict rate. Only the isolated t131 fixture is ever swept.
"""
from hashlib import sha256
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

CLIENT = Path(__file__).resolve().parents[1]
PACK_FILES = 3369
OLD_FILES = 1200
POSTS = 12
STALL = 0.075


class CleanupHttpLoad(unittest.TestCase):
    def test_buttons_during_cleanup(self):
        self.enterContext(patch.object(sys, "path", [str(CLIENT / "tests"), str(CLIENT / "app" / "bot"), *sys.path]))
        # Do not import the live AI/secret backend. All disk paths are fixture-local.
        self.enterContext(patch.dict(sys.modules, {"llm_providers": object()}))
        import test_starter_cleanup_t131 as t131
        fixture = t131.StarterCleanupTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        root = fixture.root
        self.enterContext(patch.dict(os.environ, XG_DATA_DIR=str(root), SKY_AI_ROOT=str(CLIENT / "app")))
        import control_api as api
        import starter_setup
        self.enterContext(patch.multiple(api.xg_paths, DATA=root, CONTROL=root / "control", GAME_VERSION=t131.GAME))
        self.enterContext(patch.multiple(api, consent_ok=lambda: True, _cleanup_online=lambda: False))
        self.enterContext(patch.object(starter_setup, "account_snapshot", lambda: (t131.ACCOUNT_A, t131.ACCOUNT_B)))

        index = root / "gamedata-packs/index.json"
        doc = json.loads(index.read_bytes())
        paths = doc["records"][t131.BOOT]["paths"]
        proof = [1, sha256(b"x").hexdigest()]
        for i in range(PACK_FILES - 1):
            name = f"pack-{i}.bin"
            (fixture.held / name).write_bytes(b"x")
            paths[name] = proof
        doc["manifest"]["packs"][t131.BOOT]["files"] = PACK_FILES
        fixture.doc(index.relative_to(root), doc)
        self.assertTrue(fixture.use(t131.ACCOUNT_A, t131.CAT_A))
        old = fixture.old_terrain.parent
        for i in range(OLD_FILES - 1):
            (old / f"old-{i}.bin").write_bytes(b"old")

        # Trigger requests from actual disk operations, not from a guessed timer.
        stages = {name: threading.Event() for name in ("verify", "scan", "unlink")}
        lstat, unlink = Path.lstat, Path.unlink
        stop = threading.Event()

        def stall(stage):
            if not stages[stage].is_set():
                stages[stage].set()
                stop.wait(STALL)

        def slow_stat(path):
            if path.name == "pack-250.bin":
                stall("verify")
            elif path.name == "old-250.bin":
                stall("scan")
            return lstat(path)

        def slow_unlink(path, *args, **kwargs):
            if path.name.startswith("old-"):
                stall("unlink")
            return unlink(path, *args, **kwargs)

        self.enterContext(patch.object(Path, "lstat", slow_stat))
        self.enterContext(patch.object(Path, "unlink", slow_unlink))
        self.enterContext(patch.object(api.Handler, "server_token", "fixture"))
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), api.Handler))
        httpd = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        httpd.start()
        self.addCleanup(httpd.join, 5)
        self.addCleanup(server.shutdown)
        monitor = threading.Thread(target=api._monitor_loop, args=(stop,), daemon=True)
        monitor.start()
        self.addCleanup(monitor.join, 10)
        self.addCleanup(stop.set)

        totals = {}
        baseline = os.environ.get("XG_T153_BASELINE") == "1"
        host, port = server.server_address
        headers = {"Cookie": f"{api.COOKIE}=fixture", "Origin": f"http://{host}:{port}", "Connection": "close"}
        for stage, started in stages.items():
            self.assertTrue(started.wait(45), stage)
            statuses, elapsed = [], []
            for i in range(POSTS):
                body = json.dumps({"mode": "prefix", "prefix": f"x{i}"})
                conn = http.client.HTTPConnection(host, port, timeout=5)
                try:
                    begin = time.perf_counter()
                    conn.request("POST", "/xiaoguang/chat/trigger", body, headers)
                    response = conn.getresponse()
                    result = json.loads(response.read())
                    elapsed.append((time.perf_counter() - begin) * 1000)
                    statuses.append(response.status)
                    if response.status == 200:
                        self.assertTrue(result["ok"])
                finally:
                    conn.close()
            totals[stage] = {"409": statuses.count(409), "200": statuses.count(200),
                             "max_ms": round(max(elapsed), 3)}
            self.assertEqual(statuses, [409 if baseline else 200] * POSTS)
            self.assertLess(max(elapsed), 2000, stage)

        deadline = time.monotonic() + 45
        while old.exists() and time.monotonic() < deadline:
            stop.wait(0.05)
        self.assertFalse(old.exists(), "cleanup did not resume")
        stop.set()
        monitor.join(10)
        self.assertFalse(monitor.is_alive())
        self.assertEqual(len(list(fixture.held.iterdir())), PACK_FILES)
        if not baseline:
            saved = json.loads((root / "control/chat_trigger.json").read_bytes())
            self.assertEqual(saved["prefix"], f"x{POSTS - 1}")
        print(json.dumps({"baseline": baseline, "pack_files": PACK_FILES, "old_files": OLD_FILES,
                          "delay_ms": STALL * 1000, "requests": len(stages) * POSTS,
                          "stages": totals, "409": sum(row["409"] for row in totals.values()),
                          "max_ms": max(row["max_ms"] for row in totals.values())}))


if __name__ == "__main__":
    unittest.main()
