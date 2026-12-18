"""T173. Decode real Game3 initial/extension/delta payloads; no session or network."""
import sys
import os
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import test_t157_actor_scale as wire
import actor_appearance as A
import room_pose as R
import stand_height as H


ROOT = Path(__file__).resolve().parents[1]
PACK = next((base / "ref/packs/data-bootstrap.zip" for base in (ROOT.parent, ROOT.parent.parent)
             if (base / "ref/packs/data-bootstrap.zip").is_file()), None)


def outfit(first=50):
    data = {k: dict(id=str(first+i), tex=1, pat=2, mask=3, dye="(none,none)") for i, k in enumerate(A.SLOTS)}
    data.update(wire.KNOWN, seed="61000", refreshVersion="70001", attitude="5", voice="2")
    return data


def wings(body):
    return tuple(wire.tokens(body, k.split("|")[0])[0].value for k in A.WINGS)


@unittest.skipIf(PACK is None, "external data-bootstrap.zip not present")
class ActorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with zipfile.ZipFile(PACK) as z:
            cls.raw, cls.other = [z.read(name) for name in z.namelist() if name.endswith("/actor.bin")][::80]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, SKY_STAND_HEIGHT="1", SKY_ACTOR_SCALE="1", CLAUDEWORK_LONG="1"))
        self.enterContext(patch.object(R, "CONTROL_DIR", self.folder))
        self.enterContext(patch.object(R, "LAST_EPOCH", None))
        self.enterContext(patch.object(R.map_long_engine, "POSE_OVERRIDE", {}))
        self.enterContext(patch.object(R.map_long_engine, "OUTBOX", []))
        self.enterContext(patch.object(R, "_control_dir_for", side_effect=lambda p, a: self.folder / a))
        self.enterContext(patch("stance_runtime.for_controller", return_value=None))
        self.enterContext(patch("candle_flag._read_mode", return_value="off"))
        self.fetch = self.enterContext(patch.object(H, "_fetch", return_value=(A.clean(outfit()), (132, 132))))

    def make(self, account="first", raw=None):
        raw = raw or self.raw
        d = self.folder / account
        d.mkdir(exist_ok=True)
        R._write_appearance_json(d / "voices_owned.json", {"owned": [2]})
        c = R.PoseController(d / "pose.json", raw, R.RoomTracker(), Mock(), threading.Event(), account)
        c.map_id = wire.map_id(raw)
        c.reset("start")
        return c

    def finish(self, c):
        c._height_source.worker.join(5)
        self.assertFalse(c._height_source.worker.is_alive())
        c._poll()

    def check(self, w, *, first=50, lights=(132, 132, 10), count=None):
        for body in w.tick():
            self.assertEqual(R.outfit_ids_of(body), {k: first+i for i, k in enumerate(A.SLOTS)})
            self.assertEqual(wings(body), lights)
            values = [t.value for t in wire.tokens(body, "0x21df444")]
            self.assertEqual(values[-6:], [118, 161, 2, 5, (70001).to_bytes(4, "little"), b"H\xee"])
            for i in range(10):
                self.assertEqual(values[6*i+1:6*i+6], [1, 2, 3, b"\x0c\0\0\0", b"(none,none)\0"])
            if count is not None:
                self.assertEqual(R.outfit_counter_of(body), count)
        return R.outfit_counter_of(body)

    def test_delayed_read_one_commit_relocation_restore_map_reconnect_and_reboot(self):
        ready = threading.Event()
        def slow(*args, **kwargs):
            self.assertTrue(ready.wait(5))
            return A.clean(outfit()), (132, 132)
        self.fetch.side_effect = slow
        try:
            c = self.make()
            w = wire.Wire(self.raw)
            before = w.tick()
            self.assertTrue(c._height_source.worker.is_alive())
            for frame in before:
                self.assertEqual(R.outfit_ids_of(frame), R.outfit_ids_of(self.raw))
                self.assertEqual(wings(frame), (1, 1, 2))
            n = R.outfit_counter_of(before[0]) + 1
            snap = c.snapshot_relocation()
            x, y, z = c.home
            c.terrain_ground = Mock(return_value=y)
            self.assertTrue(c.relocate(wire.P.write_origin(self.raw, (x+4., y, z)), c.map_id))
        finally:
            ready.set()
        self.finish(c)
        self.check(w, count=n)
        self.assertTrue(w.delta)
        self.assertTrue(c.restore_relocation(snap))
        self.check(w, count=n)
        c._set_override(c.raw_seed)
        self.check(w, count=n)
        c.switch_map(self.other, wire.map_id(self.other))
        self.check(wire.Wire(self.other), count=n)
        c.reset("reconnect")
        self.check(wire.Wire(self.other, restored=True), count=n)
        self.make()
        self.check(wire.Wire(self.raw), count=n)
        self.fetch.assert_called_once()

    def test_counter_survives_file_loss_and_changed_wings(self):
        c = self.make()
        self.finish(c)
        w = wire.Wire(self.raw)
        n = self.check(w)
        (self.folder / "first" / "outfit_counter").unlink()
        c.switch_map(self.other, wire.map_id(self.other))
        w = wire.Wire(self.other)
        self.check(w, count=n)
        self.fetch.return_value = A.clean(outfit()), (150, 150)
        c._profile.due = 0.
        c._poll()
        self.finish(c)
        self.check(w, count=n+1, lights=(150, 150, 11))
        for _ in range(3):
            c._poll()
        self.check(w, count=n+1, lights=(150, 150, 11))
        self.assertEqual(self.fetch.call_count, 2)

    def test_existing_slots_full_readback_and_unequal_wing_counts(self):
        d = self.folder / "first"
        d.mkdir()
        R._write_appearance_json(d / "outfit.json", outfit(90))
        R._write_appearance_json(d / "outfit_slots.json", ["body"])
        self.fetch.return_value = {}, (7, 2)
        c = self.make()
        self.finish(c)
        self.check(wire.Wire(self.raw), first=90, lights=(7, 2, 2))
        c._set_outfit(outfit(100), changes=[dict(slot="hair")])
        self.check(wire.Wire(self.raw), first=100, lights=(7, 2, 2))
        c.switch_map(self.other, wire.map_id(self.other))
        self.check(wire.Wire(self.other), first=100, lights=(7, 2, 2))

    def test_two_accounts_real_seed_and_no_private_error(self):
        c = self.make()
        self.finish(c)
        self.check(wire.Wire(self.raw))
        first = (self.folder / "first" / "actor_appearance.json").read_bytes()
        self.assertNotIn(b'first', first)
        (self.folder / "second").mkdir()
        (self.folder / "second" / "actor_appearance.json").write_bytes(first)
        self.fetch.side_effect = OSError("do_not_log_this")
        other = self.make("second")
        self.finish(other)
        for body in wire.Wire(self.raw).tick():
            self.assertEqual(R.outfit_ids_of(body), R.outfit_ids_of(self.raw))
            self.assertEqual(wings(body), (1, 1, 2))
        self.assertNotIn("do_not_log_this", str(other.log.call_args_list))
        c.switch_map(self.other, wire.map_id(self.other))
        self.check(wire.Wire(self.other))
        old = self.make(raw=wire.RECORDED)
        self.assertIsNone(old._height_source.worker)
        self.assertEqual(old.seed, R.with_appearance(wire.S.stand(wire.RECORDED)))
        self.assertEqual(wings(old.seed), (132, 132, 10))
        self.assertEqual(self.fetch.call_count, 2)

    def test_hop_and_newer_command_win_over_late_fetch(self):
        c = self.make()
        self.finish(c)
        w = wire.Wire(self.raw)
        n = self.check(w)
        p = c._profile
        p.pending = p.revision, A.clean(outfit(85)), (150, 150)
        c._hop_active_probe = lambda: True
        c._poll()
        self.check(w, count=n)
        c._hop_active_probe = lambda: False
        c._set_outfit(outfit(60), changes=[dict(slot="wing")])
        c._poll()
        self.check(w, first=60, count=n+1)
        c._set_attitude(4)
        c.switch_map(self.other, wire.map_id(self.other))
        for body in wire.Wire(self.other).tick():
            self.assertEqual(R.attitude_of(body), 4)
            self.assertEqual(R.outfit_counter_of(body), n+2)

    def test_direct_seed_both_engines(self):
        for module in wire.engines():
            d = self.folder / str(len(module.__file__))
            d.mkdir(exist_ok=True)
            R._write_appearance_json(d / "outfit.json", outfit())
            R._write_appearance_json(d / "voices_owned.json", {"owned": [2]})
            src = H.Source(d, None, Mock(), full=True)
            with patch.object(module, "POSE_OVERRIDE", {"height_source": src}):
                w = wire.Wire(self.raw, module)
                self.check(w, lights=(1, 1, 2))
                self.assertIs(w.engine._actor_seed, self.raw)
                self.assertEqual(wire.Wire(wire.RECORDED, module).tick()[0], wire.RECORDED)

    def test_bad_values_and_zero_not_promoted_from_sanitized_data(self):
        data = outfit()
        data["hat"]["id"] = 0
        data["face"]["tex"] = -1
        data["neck"]["dye"] = "(a,b)\0"
        data["seed"] = 65536
        self.fetch.return_value = A.clean(data), None
        c = self.make()
        self.finish(c)
        for body in wire.Wire(self.raw).tick():
            self.assertEqual(R.outfit_ids_of(body)["hat"], R.outfit_ids_of(self.raw)["hat"])
            group = wire.tokens(body, "0x21df444")
            self.assertEqual(group[7*6+1].value, 0)
            self.assertEqual(group[4*6+5].value, b"\0")
            self.assertEqual(group[-1].value, b"\0\0")
            self.assertEqual(wings(body), (1, 1, 2))

    def test_fetch_validates_raw_listing_and_only_reads(self):
        client, stance = Mock(), Mock()
        stance.client.return_value = client
        stance.current.return_value = {"result": "ok"}, outfit()
        rows = [dict(name=str(i), collected=i < 2) for i in range(7)]
        client.post.return_value = {"data": {"wing_buffs": rows}}
        with patch.dict(sys.modules, stance=stance):
            data, counts = A.fetch("test")
            stance.client.assert_called_once_with("test")
            stance.current.assert_called_once_with(client)
            client.post.assert_called_once_with("/account/wing_buffs/get", {}, include_level_id=False)
            self.assertEqual((data, counts), (A.clean(outfit()), (7, 2)))
            client.post.return_value = {"wing_buffs": rows + [None]}
            stance.current.return_value = {"error": "bad"}, outfit()
            self.assertEqual(A.fetch("test"), ({}, None))

    def test_external_refresh_keeps_count_stable_for_same_data(self):
        c = self.make()
        self.finish(c)
        w = wire.Wire(self.raw)
        n = self.check(w)
        c._profile.pending = c._profile.revision, A.clean(outfit()), (132, 132)
        c._poll()
        self.check(w, count=n)
        c._profile.pending = c._profile.revision, A.clean(outfit(80)), (7, 2)
        c._poll()
        self.check(w, first=80, lights=(7, 2, 2), count=n+1)
        c.switch_map(self.other, wire.map_id(self.other))
        self.check(wire.Wire(self.other), first=80, lights=(7, 2, 2), count=n+1)

    def test_wing_evidence_and_bad_rows(self):
        self.assertEqual(wings(wire.RECORDED), (132, 132, 10))
        for total, held, tier in ((132, 132, 10), (132, 4, 2), (7, 2, 2)):    # 三份真实录制
            self.assertEqual(tuple(A.wing_values((total, held))[k] for k in A.WINGS), (total, held, tier))
        rows = [dict(name=str(i), collected=True) for i in range(132)]
        self.assertEqual(A.wing_counts(rows), (132, 132))
        for bad in ([], rows + [rows[0]], [{"name": "x", "collected": "false"}]):
            self.assertIsNone(A.wing_counts(bad))
        for n in (None, (0, 0), (1, 1), (5, 7), (999, 999)):
            self.assertFalse(A.wing_values(n))
