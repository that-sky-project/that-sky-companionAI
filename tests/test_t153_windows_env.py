"""T153 Windows 路径、启动环境、配置容错。只在临时目录写文件，不启动后台。"""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

CLIENT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(CLIENT), str(CLIENT / "app")]
import desktop
import xg_paths


class WindowsEnvironmentTests(unittest.TestCase):
    def setUp(self):
        # 夹具用扩展路径构造和清理，交给产品的是普通路径。
        temp = tempfile.TemporaryDirectory(dir=xg_paths.long_path(tempfile.gettempdir(), force=True))
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name.removeprefix("\\\\?\\"))
        self.deep = self.base / ("x" * 115) / ("y" * 115) / "中文 &()'#%!"
        env = mock.patch.dict(os.environ, {"XG_DATA_DIR": str(self.base), "XG_DESKTOP_DATA_DIR": ""})
        env.start()
        self.addCleanup(env.stop)

    def test_config_only_accepts_object(self):
        p = self.base / "config.json"
        with mock.patch.object(xg_paths, "CONFIG_FILE", p):
            for value in ([1], 1, True, "text", None):
                xg_paths.write_json(p, value)
                self.assertEqual(xg_paths.config(), {})
                self.assertEqual(xg_paths.read_json(p), value)

    def test_atomic_text_preserves_old_value_on_failure(self):
        p = self.deep / "control" / "active_account"
        self.assertEqual(xg_paths.write_text(p, "中文\n"), p)
        with mock.patch.object(xg_paths, "_replace_retry", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                xg_paths.write_text(p, "other\n")
        target = Path(xg_paths.long_path(p))
        self.assertEqual(target.read_text(encoding="utf-8"), "中文\n")
        self.assertFalse(list(target.parent.glob("*.pending")))

    def test_desktop_default_never_depends_on_cwd(self):
        home, roaming = self.base / "用户", self.base / "Roaming"
        home_data = home / "XiaoGuangPrivate/data"
        alt = roaming / "XiaoGuangPrivate/data"
        alt.mkdir(parents=True)
        with mock.patch.object(Path, "home", return_value=home), \
                mock.patch.object(desktop, "_run_desktop", return_value=(0, False)) as run, \
                mock.patch.object(sys, "argv", ["desktop.py"]):
            os.environ["APPDATA"] = str(roaming)
            for setting in ("", None):
                if setting is None:
                    os.environ.pop("LOCALAPPDATA", None)
                else:
                    os.environ["LOCALAPPDATA"] = setting
                desktop.main()
                self.assertEqual(run.call_args.args[2], alt)
                self.assertEqual(xg_paths.default_desktop_data(), alt)
            # 旧宿主仅在主目录留有数据时，不能换成另一个空目录。
            home_data.mkdir(parents=True)
            desktop.main()
            self.assertEqual(run.call_args.args[2], home_data)
            self.assertEqual(xg_paths.default_desktop_data(), home_data)

    def _mock_start(self, data):
        root = self.base / "install"
        for path in (root / "app/bot/control_api.py", root / "runtime/python/python.exe"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        web = data / "control/web.json"
        xg_paths.write_json(web, {"pid": 123, "port": 1})
        proc = SimpleNamespace(pid=123, poll=mock.Mock(side_effect=[None, 1, 1]), returncode=1)
        backend = desktop.Backend(root, data)
        with mock.patch.object(desktop, "_cleanup_stale_backends"), \
                mock.patch.object(desktop, "_assign_kill_on_close_job", return_value=None), \
                mock.patch.object(desktop.subprocess, "Popen", return_value=proc) as spawn:
            try:
                backend.start()
                self.assertEqual(backend.web["pid"], 123)
            finally:
                backend.stop()
        return spawn.call_args.kwargs["env"]

    def test_backend_environment(self):
        for key in ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP"):
            os.environ[key] = str(self.base / "external")
        env = self._mock_start(self.base / "data")
        self.assertFalse({"PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP"}.intersection(env))
        self.assertEqual(env["XG_DATA_DIR"], str(self.base / "data"))

    @unittest.skipUnless(os.name == "nt", "Windows 路径")
    def test_backend_long_data_root(self):
        self._mock_start(self.deep)
        self.assertFalse(Path(xg_paths.long_path(self.deep / "control/web.json")).exists())
        for name in ("desktop-backend.log", "desktop-lifecycle.log"):
            self.assertTrue(Path(xg_paths.long_path(self.deep / "logs" / name)).is_file())

    @unittest.skipUnless(os.name == "nt", "Windows 路径")
    def test_air_follow_defaults(self):
        control = self.deep / "control"
        Path(xg_paths.long_path(control)).mkdir(parents=True)
        with mock.patch.object(xg_paths, "CONTROL", control), mock.patch.object(os, "makedirs"):
            xg_paths.ensure_dirs()
        self.assertTrue(xg_paths.read_json(control / "air_follow.json", {}).get("follow"))

    def test_loader_path_error_message(self):
        error = desktop._windows_exit_error(0xC0000106)
        self.assertEqual(getattr(error, "code", None), "path_too_long")
        self.assertIn("短路径", str(error))

    @unittest.skipUnless(os.name == "nt", "Windows 路径")
    def test_deep_runtime_not_reported_missing(self):
        real = Path.is_file
        targets = [self.deep / "runtime/python/python.exe", self.deep / "app/bot/control_api.py"]
        for p in targets:
            file = Path(xg_paths.long_path(p))
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        with mock.patch.object(Path, "is_file", lambda p: False if p in targets else real(p)), \
                mock.patch.object(desktop, "_cleanup_stale_backends"), \
                mock.patch.object(desktop.subprocess, "Popen", side_effect=AssertionError("unexpected start")), \
                self.assertRaises(desktop.install_support.InstallProblem) as cm:
            desktop.Backend(self.deep, self.base / "normal").start()
        self.assertEqual(cm.exception.code, "path_too_long")


if __name__ == "__main__":
    unittest.main()
