"""T153：假账号、假服务响应和本地数据，不使用登录模块。"""
import io
import json
import os
from pathlib import Path
import shutil
import sys
from unittest.mock import Mock, patch

from test_t153_control import Isolated


class LocalControlTests(Isolated):
    def setUp(self):
        super().setUp()
        self.xp = self.api.xg_paths
        self.xa = self.api.xg_account
        self.active = self.root / "control/active_account"
        self.enterContext(patch.object(self.xp, "ACTIVE_ACCOUNT", self.active))
        self.enterContext(patch.multiple(self.api.xg_runtime, going=lambda: None, refresh=Mock()))
        self.enterContext(patch.object(self.api, "kill_chats", Mock()))

    def post(self, path, payload):
        h = object.__new__(self.api.Handler)
        raw = json.dumps(payload).encode()
        h.server = Mock(server_address=("127.0.0.1", 8080))
        h.path, h.server_token = path, "fixture"
        h.headers = {"Content-Length": str(len(raw)), "Cookie": "xg_token=fixture",
                     "Host": "127.0.0.1", "Origin": "http://127.0.0.1"}
        h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
        statuses = []
        h.send_response, h.send_header, h.end_headers = statuses.append, Mock(), Mock()
        h.do_POST()
        self.assertFalse(self.api.LOCK.locked())
        return statuses[0], json.loads(h.wfile.getvalue())

    def test_switch_and_renew_keep_code_not_raw_message(self):
        for code, hint in (("account_deleted", "删除"), ("auth_service_unavailable", "服务"),
                           ("session_expired", "登录"), ("account_not_found", "账号"),
                           ("lease_conflict", "占用"), ("unknown_fixture_code", "重试")):
            with self.subTest(code=code), patch.object(self.xa, "account_by_id", return_value={"id": "beta"}), \
                    patch.object(self.api, "_run", return_value=(2, json.dumps({"ok": False, "error": code}))), \
                    patch.object(self.api, "account_cmd", return_value={
                        "ok": False, "error": code, "message": "续期未完成：" + code}):
                for path, status in (("/accounts/select", 400), ("/accounts/renew", 409)):
                    http, obj = self.post(path, {"account": "beta"})
                    self.assertEqual(http, status)
                    self.assertEqual(obj.get("error"), code)
                    self.assertIn(hint, obj["message"])
                    self.assertNotIn(code, obj["message"])
        self.api.kill_chats.assert_not_called()

    def test_legacy_renew_only_message_and_chinese_hint(self):
        with patch.object(self.xa, "active_id", return_value="alpha"), \
                patch.object(self.xa, "account_by_id", return_value={"id": "alpha"}), \
                patch.object(self.api, "account_cmd") as cmd:
            cmd.return_value = {"ok": False, "message": "续期未完成：auth_service_unavailable"}
            status, result = self.post("/renew", {})
            self.assertEqual((status, result.get("error")), (409, "auth_service_unavailable"))
            self.assertIn("服务", result["message"])
            cmd.return_value = {"ok": False, "error": "renew_backoff", "message": "请在十分钟后再试。"}
            self.assertEqual(self.post("/renew", {})[1], cmd.return_value)

    def test_malformed_body_has_hint(self):
        status, result = self.post("/accounts/select", [])
        self.assertEqual((status, result["error"]), (400, "bad_json"))
        self.assertIn("请求", result["message"])

    def test_switch_storage_error_preserves_current_account(self):
        self.active.parent.mkdir(parents=True, exist_ok=True)
        self.active.write_bytes(b"alpha\n")
        with patch.object(self.api, "_check_switch", return_value=None), \
                patch.object(self.xa, "account_by_id", return_value={"id": "beta"}), \
                patch.object(os, "replace", side_effect=PermissionError("fixture")), \
                patch.object(self.xp.time, "sleep"):
            status, result = self.post("/accounts/select", {"account": "beta"})
        self.assertEqual(status, 500)
        self.assertIn("账号", result["message"])
        self.assertEqual(self.active.read_bytes(), b"alpha\n")
        self.api.xg_runtime.refresh.assert_not_called()
        self.api.kill_chats.assert_not_called()

    def test_tool_io_independent_of_host_code_page(self):
        with patch.dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0"), \
                patch.object(self.xp, "python_exe", return_value=sys.executable):
            code, output = self.api._run(["-c", "import sys; print(sys.stdin.read() == '人设 😀', '人设 😀')"],
                                         stdin="人设 😀", timeout=8)
        self.assertEqual((code, output.strip()), (0, "True 人设 😀"))

    def test_bad_account_shape_is_not_a_valid_snapshot(self):
        path = self.root / "accounts-bad.json"
        self.xp.write_json(path, {"accounts": None})
        with patch.object(self.xa, "ACCOUNTS", path):
            self.assertEqual(self.xa._items(), [])

    def test_corrupt_text_is_not_a_valid_identity(self):
        f = self.root / "bad-id"
        f.write_bytes(b"\xff")
        with patch.multiple(self.xa, ACTIVE_FILE=f, OWNER_FILE=f, DEFAULT_ACCOUNT="", DEFAULT_OWNER=""):
            self.assertEqual(self.xa.active_id(), "")
            self.assertEqual(self.xa.owner_uuid(), "")

    def test_consent_write_error_never_counts_as_acceptance(self):
        with patch.object(self.xp, "CONFIG_FILE", self.root / "wizard.json"), \
                patch.object(self.api, "consent_ok", self.api.wizard.consent_ok):
            self.xp.save_config({"prior": True})
            with patch.object(self.xp, "_replace_retry", side_effect=PermissionError("fixture")):
                status, reply = self.post("/api/consent", {"accepted": True})
            self.assertEqual(status, 500)
            self.assertFalse(reply["ok"])
            self.assertIn("保存", reply["message"])
            self.assertFalse(self.api.wizard.consent_ok())
            self.assertEqual(self.xp.config(), {"prior": True})
            self.assertEqual(self.post("/api/consent", {"accepted": True})[0], 200)
            self.assertTrue(self.api.wizard.consent_ok())

    def test_bad_wizard_steps_do_not_break_progress(self):
        with patch.object(self.xp, "CONFIG_FILE", self.root / "wizard.json"):
            self.xp.save_config({"prior": True, "wizard": {"steps": None}})
            self.api.wizard.mark("login", True)
            cfg = self.xp.config()
            self.assertTrue(cfg["wizard"]["steps"]["login"]["done"])
            self.assertTrue(cfg["prior"])
            self.assertFalse(self.api.wizard.consent_ok())

    def deep(self):
        parent = self.root / "windows"
        parent.mkdir()
        self.addCleanup(shutil.rmtree, self.xp.long_path(parent, force=True))
        root = parent / ("d" * max(1, 252 - len(str(parent))))
        ctl = root / "control"
        self.enterContext(patch.multiple(self.xp, DATA=root, CONTROL=ctl, WEB_JSON=ctl / "web.json",
                                         OWNER_UUID=ctl / "owner_uuid", ACTIVE_ACCOUNT=ctl / "active_account",
                                         ACCOUNTS_JSON=root / "runtime/runtime-data/accounts.json"))
        self.enterContext(patch.multiple(self.xa, ROOT=root, ACCOUNTS=self.xp.ACCOUNTS_JSON,
                                         OWNER_FILE=self.xp.OWNER_UUID, ACTIVE_FILE=self.xp.ACTIVE_ACCOUNT,
                                         PROFILES=root / "runtime/private/connection0167_profiles.local.json"))
        self.xp.write_json(self.xa.ACCOUNTS, [{"id": "beta", "user_uuid": "a" * 32}])
        return root

    def test_deep_account_and_recorded_data(self):
        root = self.deep()
        self.xp.write_json(self.xa.PROFILES, {"maps": {"1": {"current_capture": {
            "account": "beta", "record_dir": "fixture"}}}})
        with self.subTest("accounts"):
            self.assertEqual(self.xa._items()[0]["id"], "beta")
        with self.subTest("records"):
            self.assertEqual(self.xa.recorded_maps("beta"), [1])
            self.assertEqual(self.xa.real_recorded_maps("beta"), [1])
        with self.subTest("state"):
            self.assertTrue(Path(self.xp.long_path(self.xa.state_dir("beta", root))).is_dir())

    def test_deep_web_publication(self):
        self.deep()
        with patch.object(self.api.xg_proc, "identity", return_value={}):
            self.api._write_web_json(8888, "fixture")
        self.assertEqual(self.xp.read_json(self.xp.WEB_JSON)["pid"], os.getpid())

    def test_deep_wizard_selection_and_owner(self):
        self.deep()
        wizard = self.api.wizard
        owner = "12345678-1234-1234-1234-1234567890ab"
        with patch.object(wizard, "mark"), patch.object(wizard, "consent_ok", return_value=False), \
                patch.object(wizard, "_wizard", return_value={}):
            with self.subTest("selection"):
                self.assertTrue(wizard.login_done()["ok"])
                self.assertEqual(self.xa.active_id(), "beta")
            with self.subTest("owner"):
                self.assertTrue(wizard.owner_done(owner)["ok"])
                self.assertEqual(self.xa.owner_uuid(), owner)
                steps = wizard.onboarding_status()["steps"]
                self.assertTrue(next(r["done"] for r in steps if r["id"] == "owner"))
