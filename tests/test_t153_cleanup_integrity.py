"""T153：旧数据永久删除前再次核对新包内容，所有文件均为 T131 临时夹具。"""
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

CLIENT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLIENT / "tests"))
import test_starter_cleanup_t131 as fixture
from xg_gamedata import pack_download

cleanup = fixture.cleanup


class CleanupIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.StarterCleanupTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.root = self.f.root
        self.asset = self.f.held / "data.json"
        self.addCleanup(cleanup._LAST.pop, os.path.abspath(self.root), None)
        self.assertTrue(self.f.use(fixture.ACCOUNT_A, fixture.CAT_A))

    def assert_retained(self):
        self.assertEqual(self.f.run_cleanup()["freedBytes"], 0)
        self.assertFalse(self.f.manual("clean", True)["ok"])
        self.assertTrue(self.f.old_terrain.is_file())
        for tx, record in (self.f.old_alpha, self.f.old_beta):
            self.assertTrue((tx / "receipt.json").is_file())
            self.assertTrue((record / "record.json").is_file())
            self.assertTrue((record / "actor.bin").is_file())

    def test_same_size_same_mtime_damage_after_preview(self):
        self.assertTrue(self.f.manual("preview")["ok"])
        info = self.asset.stat()
        self.asset.write_bytes(b"x")
        os.utime(self.asset, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.assert_retained()
        self.asset.write_bytes(b"1")
        self.assertGreater(self.f.run_cleanup()["freedBytes"], 0)

    @unittest.skipUnless(os.name == "nt", "Windows sharing violations")
    def test_exclusive_new_asset_does_not_authorize_removal(self):
        import _winapi
        handle = _winapi.CreateFile(str(self.asset), _winapi.GENERIC_READ, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
        try:
            self.assert_retained()
        finally:
            _winapi.CloseHandle(handle)
        self.assertGreater(self.f.run_cleanup()["freedBytes"], 0)

    def test_stale_index_generation_never_certifies_rewritten_proof(self):
        from xg_gamedata import bootstrap
        index = self.root / cleanup.PACKS / "index.json"
        cached = bootstrap.pack_generation(self.root)
        self.assertIsNotNone(cached)
        before = index.stat()
        doc = json.loads(index.read_bytes())
        self.asset.write_bytes(b"x")
        doc["records"][fixture.BOOT]["paths"][self.asset.name][1] = sha256(b"x").hexdigest()
        index.write_bytes(json.dumps(doc).encode("ascii"))
        os.utime(index, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertEqual(index.stat().st_size, before.st_size)
        self.assertNotEqual(sha256(index.read_bytes()).hexdigest(), cached)
        # 固定为 Windows 同长原位改写、恢复 mtime 后实际观察到的缓存命中结果。
        with patch.object(bootstrap, "pack_generation", return_value=cached):
            self.assert_retained()

    def test_yield_inside_a_single_large_asset(self):
        raw = b"z" * (3 * pack_download._CHUNK)
        self.asset.write_bytes(raw)
        index = cleanup.PACKS / "index.json"
        doc = json.loads((self.root / index).read_bytes())
        doc["records"][fixture.BOOT]["paths"][self.asset.name] = [len(raw), sha256(raw).hexdigest()]
        self.f.doc(index, doc)
        original = pack_download._hash
        chunks = []

        def watching(stream, check):
            def checkpoint():
                chunks.append(stream.tell())
                check()
            return original(stream, checkpoint)

        with patch.object(pack_download, "_hash", watching):
            stats = cleanup.sweep(self.root, (fixture.ACCOUNT_A, fixture.ACCOUNT_B), current_game=fixture.GAME,
                                  busy=lambda: False, interrupted=lambda: bool(chunks))
        self.assertEqual(chunks, [pack_download._CHUNK])
        self.assertEqual(stats["freedBytes"], 0)
        self.assertTrue(self.f.old_terrain.exists())
        self.assertGreater(self.f.run_cleanup()["freedBytes"], 0)

    def test_transient_state_replace_keeps_accounting(self):
        replace = os.replace
        attempts = []

        def busy(src, dst):
            if Path(dst).name == cleanup.STATE.name:
                attempts.append(src)
                if len(attempts) <= 2:
                    raise PermissionError("transient sharing violation")
            return replace(src, dst)

        with patch.object(os, "replace", busy):
            result = self.f.run_cleanup()
        self.assertEqual(len(attempts), 3)
        self.assertGreater(result["freedBytes"], 0)
        self.assertEqual(result, cleanup.status(self.root))

    @unittest.skipUnless(os.name == "nt", "Windows extended paths")
    def test_short_root_with_long_blob_and_room_receipt_paths(self):
        from xg_paths import long_path
        width = 220 - len(str(self.root).encode("utf-16-le")) // 2 - 1
        if width < 1:
            self.skipTest("requires a checkout with a data root below 220 UTF-16 units")
        data = self.root / ("d" * width)
        extended = Path(long_path(data, force=True))
        extended.mkdir()
        self.addCleanup(shutil.rmtree, extended)
        shutil.copytree(self.root / cleanup.PACKS, extended / cleanup.PACKS)
        packs = cleanup.pack_generation(data)
        self.assertIsNotNone(packs)
        self.assertTrue(cleanup.record_room_use(data, fixture.ACCOUNT_A[0], fixture.CAT_A, packs))
        self.assertEqual(cleanup._pack_state(data, verify_files=True)[0], packs)
        self.assertEqual(cleanup._under(data, cleanup.PACKS), extended / cleanup.PACKS)


if __name__ == "__main__":
    unittest.main()
