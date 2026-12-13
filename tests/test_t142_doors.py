"""T142: actual room parser + one watcher iteration; no runner startup or I/O."""
import ast
from pathlib import Path
import struct
import sys
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock
import uuid

APP = Path(__file__).resolve().parents[1] / "app"
BOT = APP / "bot"
sys.path[:0] = [str(APP), str(BOT), str(APP / "src")]
try:
    import room_pose as rp
except ModuleNotFoundError as exc:
    if exc.name != "requests":
        raise
    if __name__ == "__main__":
        print("SKIP: room_pose requires the client runtime dependency requests")
        raise SystemExit(0)
    raise unittest.SkipTest("missing client runtime dependency: requests") from None
import leader_travel_runtime as travel


OWN = "10000000-0000-4000-8000-000000000001"
OWNER = "10000000-0000-4000-8000-000000000002"
OTHER = "10000000-0000-4000-8000-000000000003"
MAP = 1509719447


def roster(*players):
    return bytes([len(players)]) + b"".join(
        bytes([slot]) + uuid.UUID(who).bytes + bytes(20) for slot, who in players)


def incoming(sender=2, leader=2, epoch=6):
    scene = b"MainStreetFlyingIntro"
    data = struct.pack("<BI", leader, len(scene)) + scene + bytes(8)
    return bytes([2, epoch, sender, 0]) + struct.pack(
        "<IBH", rp.RoomTracker.CHANGE_LEVEL, 0, len(data)) + data


def poll(tracker, ctl, during_wait, capture=lambda *_: True):
    # long_runner imports connection code, changes cwd and sets process-wide
    # environment at import; compile only these side-effect-free definitions.
    path = BOT / "long_runner.py"
    tree = ast.parse(path.read_bytes(), filename=str(path))
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                 and node.name in ("fnv32", "watch_moves")]
    namespace = dict(time=time, owner_uuid=lambda: OWNER, has_capture=capture,
                     log=Mock(), MOVE_LOG=BOT / "no-such-ws-log-for-t142")
    exec(compile(tree, str(path), "exec"), namespace)
    seg = threading.Event()
    pending = {}

    def step(*args):
        if seg.wait.call_count == 1:
            during_wait()
            return False
        return True

    seg.wait = Mock(side_effect=step)
    namespace["watch_moves"](threading.Event(), seg, pending, ctl, OWN, MAP, tracker)
    return pending


class DoorTests(unittest.TestCase):
    def setUp(self):
        self.tr = rp.RoomTracker()
        self.tr.own_uuid = OWN
        self.tr.begin_segment(MAP)
        self.engine = NS(_map=MAP, _epoch=6, _owner=uuid.UUID(OWN).bytes,
                         _match=NS(ready=True, level_roster_ids=(1, 2),
                                   self_level_id=MAP, self_net_player_id=1,
                                   self_uuid=uuid.UUID(OWN).bytes))
        self.tr.begin_room(self.engine, roster((1, OWN), (2, OWNER)))
        self.tr.position_observed[2] = (0, time.monotonic())
        self.ctl = rp.PoseController.__new__(rp.PoseController)
        self.ctl.map_id = MAP
        self.ctl.last_social = dict(kind="hold", who=OWNER, since=time.monotonic()-1, ended=None)

    def change(self, *players):
        self.tr._roster(roster((1, OWN), *players), match=self.engine._match,
                        level_id=MAP, engine=self.engine)

    def test_door_then_owner_leaves_before_poll(self):
        def batch():
            self.tr._rpcs(incoming())
            self.change()
            self.ctl.last_social["ended"] = time.monotonic()
        pending = poll(self.tr, self.ctl, batch)
        self.assertEqual(pending.get("level"), 1761965310)
        self.assertEqual(pending.get("join"), OWNER)
        self.assertIsNone(pending["ticket"])
        self.assertFalse(poll(self.tr, self.ctl, lambda: None))

    def test_unrelated_roster_change_does_not_erase_door(self):
        def batch():
            self.tr._rpcs(incoming())
            self.change((2, OWNER), (3, OTHER))
        self.assertEqual(poll(self.tr, self.ctl, batch).get("join"), OWNER)

    def test_reused_slot_cannot_attribute_stranger_to_owner(self):
        def batch():
            self.change((2, OTHER))
            self.tr._rpcs(incoming())
            self.change((2, OWNER))
        self.assertFalse(poll(self.tr, self.ctl, batch))

    def test_identity_epoch_and_attachment_required(self):
        for msg in (incoming(sender=1), incoming(sender=0), incoming(epoch=7),
                    incoming(leader=1), incoming()[:-1]):
            with self.subTest(header=msg[:4]):
                self.assertFalse(poll(self.tr, self.ctl, lambda: self.tr._rpcs(msg)))
        self.ctl.last_social = None
        self.assertFalse(poll(self.tr, self.ctl, lambda: self.tr._rpcs(incoming())))

    def test_missing_capture_or_room_change_does_not_switch(self):
        def end(*_):
            self.tr.end_segment()
            return True
        for capture in (lambda *_: False, end):
            self.assertFalse(poll(self.tr, self.ctl, lambda: self.tr._rpcs(incoming()), capture))

    def test_expired_or_replaced_link(self):
        def old_event():
            self.tr._rpcs(incoming())
            stamp, *rest = self.tr.door_changes.pop()
            self.ctl.last_social["since"] = stamp - 12
            self.tr.door_changes.append((stamp - 10, *rest))
        self.assertFalse(poll(self.tr, self.ctl, old_event))

        def change_link(*_):
            self.ctl.last_social = self.ctl.last_social.copy()
            return True
        self.assertFalse(poll(self.tr, self.ctl, lambda: self.tr._rpcs(incoming()), change_link))


class LocalRollbackTests(unittest.TestCase):
    def setUp(self):
        self.tr = NS(ready=True, room_generation=1)
        self.ctl = NS(map_id=MAP, tracker=self.tr, log=Mock(),
                      snapshot_relocation=Mock(return_value=dict(map_id=MAP, position=(4, 6, 8))),
                      position=(4, 6, 8), restore_relocation=Mock(return_value=True))
        self.runtime = travel.LeaderTravelRuntime.__new__(travel.LeaderTravelRuntime)
        self.runtime.lock = threading.RLock()
        self.runtime.ctl = self.ctl
        self.runtime.command = dict(map_id=MAP)
        self.runtime._same_map_snapshot = None
        self.runtime._publish_feedback = Mock()
        req = travel.Request("test_request", OWN, travel.SlashPermit(OWNER, 1, "/go", 1, 100),
                             travel.Destination("spawn", MAP, None, arrival="scene_spawn"),
                             travel.CarryKind.HANDHOLD, 90)
        self.cur = self.runtime.current = travel.TravelCoordinator(req, now=2, port=self.runtime)
        self.cur.transferred_same_map = True
        self.cur.phase = travel.Phase.WAITING_SCENE
        self.move = {"_binding": self.cur.binding, "same_map_relocate": True}
        self.snapshot = self.runtime.capture_same_map_snapshot()

    def test_refused_first_attempt_does_not_restore_over_current_position(self):
        self.assertTrue(self.runtime.reject_same_map_relocation(self.move))
        self.assertEqual(self.cur.phase, travel.Phase.FAILED)
        self.assertEqual(self.cur.reason, "unsafe_relocation")
        self.ctl.restore_relocation.assert_not_called()

    def test_refused_retry_restores_original_snapshot_once(self):
        self.cur.transfer_retries = 1
        self.assertIs(self.runtime.capture_same_map_snapshot(), self.snapshot)
        self.assertTrue(self.runtime.reject_same_map_relocation(self.move))
        self.assertFalse(self.runtime.reject_same_map_relocation(self.move))
        self.ctl.restore_relocation.assert_called_once_with(self.snapshot)
        self.assertEqual(self.snapshot["position"][1], 6)

    def test_snapshot_not_restored_in_another_room_even_on_same_map(self):
        self.cur.transfer_retries = 1
        self.tr.room_generation += 1
        self.assertTrue(self.runtime.reject_same_map_relocation(self.move))
        self.ctl.restore_relocation.assert_not_called()
        self.assertIsNone(self.runtime._same_map_snapshot)


if __name__ == "__main__":
    unittest.main()
