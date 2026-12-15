"""T153：只跑回环 HTTP、临时目录和替身业务函数，不启动客户端或真实账号工具。"""
from concurrent.futures import ThreadPoolExecutor
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

CLIENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLIENT / "tests"))
import test_starter_cleanup_t131 as fixture

cleanup = fixture.cleanup
ACCOUNTS = fixture.ACCOUNT_A, fixture.ACCOUNT_B


class Isolated(unittest.TestCase):
    def setUp(self):
        self.f = fixture.StarterCleanupTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.root = self.f.root
        self.enterContext(patch.dict(os.environ, XG_DATA_DIR=str(self.root), SKY_AI_ROOT=str(CLIENT / "app")))
        self.enterContext(patch.object(sys, "path", [str(CLIENT / "app" / "bot"), *sys.path]))
        self.enterContext(patch.dict(sys.modules, {"llm_providers": Mock()}))
        import control_api
        import starter_setup
        self.api, self.setup = control_api, starter_setup
        self.enterContext(patch.multiple(control_api.xg_paths, DATA=self.root, CONTROL=self.root / "control",
                                         GAME_VERSION=fixture.GAME))
        self.enterContext(patch.multiple(control_api, LOCK=control_api._OperationLock(), consent_ok=lambda: True,
                                         _cleanup_online=lambda: False, llm_providers=Mock()))
        self.enterContext(patch.multiple(starter_setup, account_snapshot=lambda: ACCOUNTS,
                                         busy=lambda: False, blocks_online=lambda _: False))
        self.assertTrue(self.f.use(fixture.ACCOUNT_A, fixture.CAT_A))
        self.addCleanup(cleanup._LAST.pop, os.path.abspath(self.root), None)

    def sweep(self, interrupted=None, busy=lambda: False, **kwargs):
        return cleanup.sweep(self.root, ACCOUNTS, current_game=fixture.GAME, busy=busy,
                             now=lambda: fixture.CLOCK, interrupted=interrupted, **kwargs)


class OperationTests(Isolated):
    def setUp(self):
        super().setUp()
        self.lock = self.api.LOCK
        self.active = self.root / "control/active_account"
        self.enterContext(patch.object(self.api.xg_paths, "ACTIVE_ACCOUNT", self.active))
        self.enterContext(patch.object(self.api.xg_runtime, "going", return_value=None))
        self.enterContext(patch.object(self.api.xg_account, "account_by_id", return_value={"id": "alpha"}))
        self.enterContext(patch.object(self.api, "kill_chats", return_value=[]))
        self.enterContext(patch.object(self.api.Handler, "server_token", "fixture"))
        self.server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), self.api.Handler))
        worker = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(self.server.shutdown)
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=2))

    def post(self, path, payload=None, *, cookie=True, origin=True):
        host, port = self.server.server_address
        headers = {"Origin": f"http://{host}:{port}" if origin else "http://different.invalid"}
        if cookie:
            headers["Cookie"] = "xg_token=fixture"
        conn = http.client.HTTPConnection(host, port, timeout=5)
        try:
            conn.request("POST", path, json.dumps(payload or {}), headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_handoff_has_one_slot_no_replay_and_no_overlap(self):
        api = self.api
        for route, obj, method, response, code, label in (
                ("/login/send-sms", api, "account_cmd", {"ok": True}, 200, "发送验证码"),
                ("/login/email", api, "account_cmd", {"ok": True}, 200, "登录账号"),
                ("/start", api, "go_map", {}, 200, "上线"),
                ("/api/wizard/starter/start", self.setup, "start", {"ok": True}, 202, "安装开局数据"),
                ("/accounts/delete", api, "delete_account", {"ok": True}, 200, "删除账号"),
                ("/accounts/select", api, "_check_switch", None, 200, "切换账号"),
                ("/renew", api, "renew_account", {"ok": True}, 200, "续期账号")):
            with self.subTest(route=route):
                entered, leave = threading.Event(), threading.Event()

                def operation(*args):
                    entered.set()
                    if not leave.wait(4):
                        raise AssertionError("fixture operation not released")
                    return response

                with patch.object(obj, method, side_effect=operation) as call:
                    self.assertTrue(self.lock.automatic())
                    try:
                        payload = {"account": "alpha"} if route == "/accounts/select" else {}
                        first = self.pool.submit(self.post, route, payload)
                        self.assertTrue(self.lock.interrupt.wait(2))
                        self.assertEqual(self.post("/xiaoguang" + route)[0], 409)
                        call.assert_not_called()
                    finally:
                        self.lock.release()
                    try:
                        self.assertTrue(entered.wait(2))
                        self.assertFalse(self.lock.automatic())
                        status, doc = self.post(route)
                        self.assertEqual((status, doc["message"]), (409, "正在" + label + "，请稍候"))
                    finally:
                        leave.set()
                    self.assertEqual(first.result(3)[0], code)
                    call.assert_called_once()
                    if route == "/accounts/select":
                        self.assertEqual(self.active.read_text(encoding="utf-8").strip(), "alpha")

    def test_switch_timeout_or_error_never_commits(self):
        for result in ((-1, "timeout"), (2, '{"ok":false,"error":"fixture"}'), (0, "invalid")):
            with patch.object(self.api, "_run", return_value=result) as client:
                self.assertEqual(self.post("/accounts/select", {"account": "alpha"})[0], 400)
                self.assertEqual(client.call_args.kwargs["timeout"], 45)
                self.assertFalse(self.active.exists())
                self.assertFalse(self.lock.locked())

    def test_ai_queries_keep_cookie_origin_and_independent_single_flight(self):
        for path, method in (("/ai/test", "test_for"), ("/ai/models", "models_for")):
            with self.subTest(path=path):
                started, release = threading.Event(), threading.Event()

                def slow(data):
                    started.set()
                    return {"ok": release.wait(4)}

                call = getattr(self.api.llm_providers, method)
                call.side_effect = slow
                self.assertEqual(self.post(path, cookie=False)[0], 403)
                self.assertEqual(self.post("/xiaoguang" + path, origin=False)[0], 403)
                call.assert_not_called()
                first = self.pool.submit(self.post, path)
                try:
                    self.assertTrue(started.wait(2))
                    self.assertEqual(self.post("/xiaoguang" + path)[0], 409)
                    self.assertEqual(self.post("/chat/trigger", {"prefix": "x"})[0], 200)
                finally:
                    release.set()
                self.assertEqual(first.result(3), (200, {"ok": True}))
                call.assert_called_once()
                call.side_effect = ValueError("fixture")
                self.assertEqual(self.post(path)[0], 400)
                call.side_effect = None
                call.return_value = {"ok": True}
                self.assertTrue(self.lock.automatic())
                try:
                    self.assertEqual(self.post(path, cookie=False)[0], 403)
                    self.assertFalse(self.lock.interrupt.is_set())
                    self.assertEqual(self.post(path)[0], 200)
                    self.assertTrue(self.lock.interrupt.is_set())
                finally:
                    self.lock.release()

    def test_slow_manual_cleanup_declines_mutations_but_allows_ai(self):
        reached, finish = threading.Event(), threading.Event()
        original = cleanup._pack_state

        def pause(*args, **kwargs):
            if kwargs.get("verify_files"):
                reached.set()
                finish.wait(4)
            return original(*args, **kwargs)

        self.api.llm_providers.test_for.return_value = {"ok": True}
        with patch.object(cleanup, "_pack_state", pause):
            work = self.pool.submit(self.post, "/api/old-data", {"action": "clean", "confirm": True})
            try:
                self.assertTrue(reached.wait(2))
                for path in ("/start", "/accounts/select", "/api/wizard/starter/start", "/api/starter-terrain/start"):
                    code, reply = self.post(path)
                    self.assertEqual((code, reply["message"]), (409, "正在清理旧数据，请稍候"))
                self.assertEqual(self.post("/ai/test")[0], 200)
                self.assertFalse(self.lock.interrupt.is_set())
            finally:
                finish.set()
            self.assertEqual(work.result(4)[0], 200)
        self.assertFalse(self.f.old_terrain.exists())

    def test_timeout_never_breaks_lock_and_exceptions_release(self):
        self.assertTrue(self.lock.automatic())
        try:
            with patch.object(self.lock, "HANDOFF_SECONDS", 0.01):
                self.assertEqual(self.post("/chat/trigger", {"prefix": "x"})[0], 503)
            self.assertTrue(self.lock.locked())
            self.assertFalse((self.root / "control/chat_trigger.json").exists())
        finally:
            self.lock.release()
        with patch.object(self.api, "account_cmd", side_effect=ValueError("fixture")):
            self.assertEqual(self.post("/login/email")[0], 400)
        self.assertEqual(self.post("/chat/trigger", {"prefix": "x"})[0], 200)

    def test_monitor_exception_and_no_work(self):
        stop = Mock()
        stop.is_set.side_effect = [False, True]
        with patch.object(cleanup, "sweep", side_effect=RuntimeError("fixture")) as run:
            self.api._monitor_loop(stop)
            run.assert_called_once()
        self.assertFalse(self.lock.locked())
        self.sweep()
        stop.is_set.side_effect = [False, True, False, True]
        with patch.object(self.lock, "automatic") as enter, patch.object(self.api, "_cleanup_online") as check:
            for _ in range(2):
                self.api._monitor_loop(stop)
            enter.assert_not_called()
            check.assert_not_called()


class ResumeTests(Isolated):
    def test_receipt_survives_and_half_record_is_not_ready(self):
        tx, old = self.f.old_alpha
        (old / "scene.bin").write_bytes(b"scene")
        removed = threading.Event()
        unlink = Path.unlink

        def partial(path, *args, **kwargs):
            result = unlink(path, *args, **kwargs)
            if path.name in ("scene.bin", "actor.bin"):
                removed.set()
            return result

        with patch.object(Path, "unlink", partial):
            partial_stats = self.sweep(removed.is_set)
        self.assertGreater(partial_stats["freedBytes"], 0)
        self.assertFalse((old / "record.json").exists())
        self.assertTrue((old / cleanup._RETIRING).is_file())
        self.assertTrue((tx / "receipt.json").is_file())
        self.assertEqual(len(list(old.glob("*.bin"))), 1)
        # 在交接期间破坏新包；重入必须从头校验，不能沿用上次放行结论。
        asset = self.f.held / "data.json"
        asset.unlink()
        self.assertEqual(self.sweep(), partial_stats)
        self.assertTrue(old.exists())
        asset.write_bytes(b"1")
        self.assertGreater(self.sweep(throttle=False)["freedBytes"], partial_stats["freedBytes"])
        self.assertFalse(old.exists())
        self.assertFalse(tx.exists())

    def test_terrain_readiness_removed_before_payload(self):
        old = self.f.old_terrain
        index = old.parents[1] / "multimap-catalog.json"
        index.write_bytes(b"{}")
        self.sweep(lambda: not index.exists())
        self.assertFalse(index.exists())
        self.assertTrue(old.exists())
        self.sweep()
        self.assertFalse(old.exists())

    def test_after_verification_recheck_offline_and_abandon_changed_state(self):
        checks = Mock(side_effect=[False, True])
        self.assertEqual(self.sweep(busy=checks)["freedBytes"], 0)
        self.assertTrue(self.f.old_terrain.exists())
        self.assertTrue((self.f.old_alpha[1] / "record.json").exists())
        with patch.object(cleanup, "_MANUAL_LIMIT", 0):
            self.assertEqual(self.f.manual("clean", True)["code"], "cleanup_timeout")
        self.assertTrue(self.f.old_terrain.exists())

    def test_throttle_and_empty_candidates_skip_verification_but_new_work_is_seen(self):
        self.sweep()
        clock = fixture.CLOCK
        busy = Mock(return_value=False)
        snapshot = Mock(return_value=ACCOUNTS)

        def due():
            return cleanup.automatic_due(self.root, snapshot, current_game=fixture.GAME, busy=busy, now=lambda: clock)

        self.assertFalse(due())
        snapshot.assert_not_called()
        # An empty transaction after a failed rmdir is not a pending deletion.
        self.f.old_alpha[0].mkdir(parents=True)
        with patch.object(cleanup, "_pack_state", wraps=cleanup._pack_state) as check:
            for _ in range(3):
                clock += 121
                self.assertFalse(due())
            self.assertFalse(any(c.kwargs.get("verify_files") for c in check.call_args_list))
        busy.assert_not_called()
        previous = self.f.held
        self.f.pack(2)
        clock += 121
        self.assertFalse(due())
        self.assertTrue(previous.is_dir())
        self.assertTrue(self.f.use(fixture.ACCOUNT_B, fixture.CAT_B))
        clock += 121
        self.assertTrue(due())
        self.sweep(throttle=False)
        self.assertFalse(previous.exists())
        self.f.retired(fixture.ACCOUNT_B, fixture.CAT_B, "Another_old_beta")
        snapshot.return_value = (fixture.ACCOUNT_A,)
        clock += 121
        self.assertFalse(due())
        snapshot.return_value = ACCOUNTS
        clock += 121
        self.assertTrue(due())

    def test_interrupted_indexed_trash_rechecks_remaining_fingerprints(self):
        from data_cleanup import CleanupService, MANIFEST
        service = CleanupService(self.root, is_online=lambda: False, is_busy=lambda: False)
        self.f.sample("game/0.16.7-419000/terrain/assets/two.bin")
        plan = service.preview({"terrain": True})
        batch = service.execute(plan["plan_id"], True)["batch_id"]
        folder = self.root / "trash" / batch
        issued = threading.Event()
        unlink = Path.unlink

        def partial(path, *args, **kwargs):
            result = unlink(path, *args, **kwargs)
            if batch in path.parts and path.suffix == ".bin":
                issued.set()
            return result

        with patch.object(Path, "unlink", partial):
            self.sweep(issued.is_set)
        self.assertTrue(issued.is_set())
        self.assertEqual(json.loads((folder / MANIFEST).read_bytes())["status"], "purging")
        self.assertEqual(len(list(folder.rglob("*.bin"))), 1)
        self.sweep()
        self.assertFalse(folder.exists())

    def test_parent_pid_cycle_never_hides_live_rows(self):
        import xg_proc
        rows = [{"pid": i, "argv": ["python", "fixture"]} for i in (1, 2)]
        for mapping in ({1: 1}, {1: 3, 3: 4, 4: 3}, {1: 2, 2: 1}):
            with patch.object(xg_proc, "_parent_pid", mapping.get):
                self.assertEqual(xg_proc._dedupe_parents(rows), rows)
        with patch.object(xg_proc, "_parent_pid", {2: 1}.get):
            self.assertEqual(xg_proc._dedupe_parents(rows), rows[1:])

    @unittest.skipUnless(os.name == "nt", "Windows junction")
    def test_real_junction_retained(self):
        import _winapi
        link = self.root / "game/0.16.5-416000/terrain"
        link.parent.mkdir(parents=True)
        target = self.root.parent / "outside"
        target.mkdir()
        outside = target / "user.bin"
        outside.write_bytes(b"keep")
        _winapi.CreateJunction(str(target), str(link))
        self.assertTrue(link.is_junction())
        self.addCleanup(link.rmdir)
        self.sweep()
        self.assertTrue(link.is_junction())
        self.assertEqual(outside.read_bytes(), b"keep")
        self.assertFalse(self.f.old_terrain.exists())


if __name__ == "__main__":
    unittest.main()
