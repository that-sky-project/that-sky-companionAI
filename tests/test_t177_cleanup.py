"""T177：在临时安装和数据目录中验证清理边界，不启动进程或访问真实账号。"""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_starter_cleanup_t131 as fixture
from data_cleanup import CleanupService
from xg_gamedata import bootstrap


class PropCleanupTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.StarterCleanupTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        root = self.f.root
        self.addCleanup(fixture.cleanup._LAST.pop, os.path.abspath(root), None)
        # A small set of sentinels suffices: cleanup must not even select these trees.
        self.keep = {}
        for folder in (root.parent / "app/assets/props" / fixture.GAME,
                       root / "game" / fixture.GAME / "props",
                       root / "game/0.16.7-419000/props"):
            for relative in ("generation.json", "catalog.json", "all/runtime/TableXmas.json"):
                path = folder / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                self.keep[path] = str(len(self.keep)).encode("ascii")
                path.write_bytes(self.keep[path])

    def assert_props_intact(self):
        for path, raw in self.keep.items():
            self.assertEqual(path.read_bytes(), raw, path)

    def test_automatic_and_manual_retirement_ignore_props(self):
        self.assertTrue(self.f.use(fixture.ACCOUNT_A, fixture.CAT_A))
        self.assertTrue(fixture.cleanup.automatic_due(
            self.f.root, lambda: (fixture.ACCOUNT_A, fixture.ACCOUNT_B),
            current_game=fixture.GAME, busy=lambda: False, now=lambda: fixture.CLOCK))
        self.assertGreater(self.f.run_cleanup()["freedBytes"], 0)
        self.assertFalse(self.f.old_terrain.exists())
        self.assert_props_intact()
        self.assertEqual(self.f.manual("preview")["bytes"], 0)
        apk = self.f.sample(f"game/{fixture.GAME}/apk/base.apk")
        self.assertEqual(self.f.manual("preview")["bytes"], apk.stat().st_size)
        self.assertTrue(self.f.manual("clean", True)["ok"])
        self.assertFalse(apk.exists())
        self.assert_props_intact()

    def test_terrain_reset_does_not_select_props(self):
        service = CleanupService(self.f.root, is_online=lambda: False, is_busy=lambda: False)
        plan = service.preview({"terrain": True})
        self.assertTrue(plan["ok"], plan)
        self.assertFalse(plan["selection"]["props"])
        self.assertTrue(service.execute(plan["plan_id"], True)["ok"])
        self.assertFalse(self.f.old_terrain.exists())
        self.assert_props_intact()

    def test_account_starter_removal_preserves_shared_props(self):
        # Synthetic starter record; use its digest instead of an external bootstrap pack.
        aid, uid = fixture.ACCOUNT_A
        root, folder, record, binding = bootstrap._paths(self.f.root, aid, uid)
        digest = bootstrap._sha(bootstrap._canon({"account_binding": {"value": bootstrap._PLACEHOLDER}}))
        doc = self.f.doc(record.relative_to(root) / "record.json", {"account_binding": {"value": binding}})
        record_sha = bootstrap._sha(doc.read_bytes())
        self.f.doc(record.relative_to(root) / bootstrap.RECEIPT,
                   {"schema": 1, "package_id": bootstrap.PACKAGE, "account_id": aid, "user_uuid": uid,
                    "account_binding": binding, "record_dir": record.name, "record_sha256": record_sha})
        self.f.doc(folder.relative_to(root) / "manifest.json",
                   {"source_kind": bootstrap.KIND, "android_default_identity": True,
                    "source_account_binding_hash": binding, "source_capture_record_sha256": record_sha})
        with patch.object(bootstrap, "_RECORD", digest):
            self.assertTrue(bootstrap.remove(root, aid, uid))
        self.assertFalse(folder.exists())
        self.assertFalse(record.exists())
        self.assert_props_intact()


if __name__ == "__main__":
    unittest.main()
