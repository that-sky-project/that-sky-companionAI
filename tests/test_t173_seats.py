"""T173: witnessed chairs only, user guidance, and movement-free cold preparation."""
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
sys.path[:0] = [str(APP), str(APP / "bot"), str(APP / "src")]
import anim_pose
import experimental_ground_entry as ground
import room_pose as room
import seat_feedback
from seat_tilt_runtime import PROP_SEAT_WARM_SECONDS


class SeatRequestTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
        self.enterContext(patch.object(room, "CONTROL_DIR", folder))
        self.enterContext(patch.object(room.map_long_engine, "POSE_OVERRIDE", {}))
        self.enterContext(patch("stance_runtime.for_controller", return_value=None))
        self.enterContext(patch("stand_height.enabled", return_value=False))
        self.t = t = room.RoomTracker()
        self.raw = (ROOT / "tests/fixtures/actor_0168_candle.bin").read_bytes()
        self.c = c = room.PoseController(folder / "pose.json", self.raw, t, Mock(), threading.Event())
        c.map_id = t.confirmed_map_id = room.HOME_MAP_ID
        c.room_since = time.time() - 1
        c.walk_to = Mock(return_value=True)
        c.position = (0., 1., 0.)
        t.ready, t.room_generation, t.seat_epoch = True, 2, 1
        t.own_uuid = "self-fixture"
        t.slots = {1: "self-fixture", 2: "owner-fixture", 3: "witness-fixture"}
        t._slot_versions = {1: 11, 2: 12, 3: 13}
        t.origins[2] = (1., 1., 0., time.time())
        t.props_assets_ready = True

    def observe(self, seat=5546, slot=3, position=(1., 1.5, 0.)):
        t = self.t
        t.seat_book[seat] = (position, 16, time.time())
        t.seat_witnesses[seat] = (t.slots[slot], slot, t._slot_versions[slot],
                                   t.room_generation, t.seat_epoch, time.monotonic())

    def request(self):
        self.c._apply({"pose": "sit", "near": "owner-fixture"})

    def failure(self, reason, guidance):
        failure = self.c._last_sit_failure
        self.assertEqual(failure["reason"], reason)
        self.assertNotIn("detail", failure)
        text = seat_feedback.message(dict(failure, detail="INTERNAL_detail"))
        self.assertIn(guidance, text)
        self.assertNotIn("INTERNAL", text)
        self.assertNotIn("_", text)
        self.assertLessEqual(len(text), 30)
        self.assertIsNone(self.c.sitting)
        self.assertIsNone(self.c._sit_pending)

    def test_unseen_preserves_loaded_terrain_but_invalidates_route(self):
        c = self.c
        c._terrain_prepared, c._terrain_adapter = True, Mock()
        c._terrain_scope = object()
        self.request()
        self.failure("no_seat", "先坐")
        self.assertTrue(c._terrain_prepared)
        self.assertIsNone(c._terrain_scope)
        c._terrain_adapter.invalidate.assert_called_once()
        c.walk_to.assert_not_called()

    def test_unknown_failure_is_never_echoed(self):
        for item in ("internal_error_123", {"reason": "secret", "detail": "unsafe_approach"}):
            self.assertEqual(seat_feedback.message(item), "这次没坐好，换把椅子再叫我坐吧")

    def test_missing_speaker_does_not_fall_back_to_bot_position(self):
        self.observe()
        self.t.origins.clear()
        self.request()
        self.failure("seat_target_missing", "没找到你")
        self.c.walk_to.assert_not_called()

    def test_no_neighbor_inference_even_when_owner_sits(self):
        self.observe(slot=2)
        self.c.seats = {5547: {"origin": (1., 1., 1.), "yaw": 1}}
        self.t.seated[2] = 5546
        self.request()
        self.failure("seat_taken", "有人坐")
        self.c.walk_to.assert_not_called()

    def test_witnessed_empty_seat_near_owner_is_committed(self):
        self.observe(slot=2)
        self.t.seated[2] = 5546
        self.observe(5547, 3, (1., 1.5, 1.))
        self.request()
        self.assertEqual(self.c.after_arrive["seat"], 5547)
        self.c._after(self.c.after_arrive.copy())
        self.assertEqual(self.c.sitting, 5547)
        self.assertEqual(self.c.position, (1., 1.5, 1.))
        fields = anim_pose.read(self.c.event.post(self.raw, time.monotonic()))
        self.assertEqual((fields["seated"], fields["seat"]), (1, 5547))

    def test_occupied_while_walking(self):
        self.observe()
        self.request()
        self.t.seated[2] = 5546
        self.c._sit_tick()
        self.failure("seat_taken", "有人坐")
        self.assertIsNone(self.c.after_arrive)

    def test_out_of_range_by_height_or_distance(self):
        for map_id in (room.HOME_MAP_ID, 9):
            self.t.confirmed_map_id = self.c.map_id = map_id
            for pos in ((1., 12., 0.), (32., 1., 0.)):
                self.observe(position=pos)
                self.request()
                self.failure("seat_too_far", "太远")
        self.c.walk_to.assert_not_called()

    def test_outside_home_occupied_and_unseen_are_distinct(self):
        self.c.map_id = self.t.confirmed_map_id = 9
        self.request()
        self.failure("no_seat", "先坐")
        self.observe()
        self.t.seated[3] = 5546
        self.request()
        self.failure("seat_taken", "有人坐")

    def test_walk_rejected_not_misreported_as_missing_seat(self):
        self.observe()
        self.c.walk_to.return_value = False
        self.request()
        self.failure("walk_rejected", "走不过去")

    def test_near_and_far_asset_errors_fail_without_detail_or_route(self):
        self.observe()
        self.t.props_assets_ready = False
        self.request()
        self.failure("seat_prop_assets_unavailable", "资料")
        self.t.placeables.props["fixture"] = {"name": "unavailable"}
        self.request()
        self.failure("seat_prop_assets_unavailable", "资料")
        self.c.walk_to.assert_not_called()

    def cold(self):
        self.t.props_assets_ready = False
        self.c.attach_terrain(ground._ClosedGate(), lambda: None, prepared=False)
        self.observe()
        self.request()
        self.c.walk_to.assert_not_called()
        self.assertTrue(self.c._sit_pending["warming"])
        return self.c._sit_pending["since"]

    def ready(self):
        self.c._terrain_prepared = self.t.props_assets_ready = True
        scene = SimpleNamespace(scene_hash=self.c.map_id, room_generation=self.t.room_generation)
        self.c._terrain_adapter = SimpleNamespace(enabled=True, bound_scene=scene, invalidate=Mock())

    def test_cold_first_sit_queues_only_one_build_no_movement(self):
        since = self.cold()
        h = ground.ExperimentalGroundHook.__new__(ground.ExperimentalGroundHook)
        h.c, h.clock, h.deadline = self.c, lambda: since + .1, since + 60
        h._closed = h._expired = h._worker_recovery_exhausted = False
        h._config_lock, h._config, h._config_generation = threading.Lock(), {}, 1
        h._follow_settings_generation, h._request_label = 1, "movement"
        h.runtime = h._future = h._desired = None
        h._executor = Mock()
        h._rebind_returned_follow_target = Mock()
        h._rebind_seat_target = h._recover_failed_worker = h._queue_worker_recovery = Mock(return_value=False)
        h._fresh_build_target = Mock(return_value=True)
        h.tick()
        self.assertEqual((h._request_label, h._request_target), ("seat", "owner-fixture"))
        self.assertIsNone(h._desired)
        h._fresh_build_target.assert_called_once_with({})
        h._executor.submit.assert_called_once()
        h._future = None
        h.tick()
        h._executor.submit.assert_called_once()
        self.c._sit_tick(since + 1)
        self.c.walk_to.assert_not_called()
        self.ready()
        self.c._sit_tick(since + 2)
        self.c.walk_to.assert_called_once()
        self.assertEqual(self.c.after_arrive["seat"], 5546)
        self.assertEqual(self.c._sit_pending["since"], since)

    def test_warmup_rejects_previous_room_geometry(self):
        since = self.cold()
        self.ready()
        self.c._terrain_adapter.bound_scene.room_generation -= 1
        self.c._sit_tick(since + 1)
        self.failure("terrain_not_prepared", "加载")
        self.c.walk_to.assert_not_called()

    def test_cold_timeout_does_not_resume_later(self):
        since = self.cold()
        self.c._sit_tick(since + PROP_SEAT_WARM_SECONDS)
        self.failure("terrain_not_prepared", "加载")
        self.ready()
        self.c._sit_tick(since + 10)
        self.c.walk_to.assert_not_called()

    def test_warmup_does_not_bypass_asset_gate(self):
        since = self.cold()
        self.c._terrain_prepared = True
        self.c._sit_tick(since + 1)
        self.failure("seat_prop_assets_unavailable", "资料")
        self.c.walk_to.assert_not_called()

    def test_warmup_rechecks_occupancy(self):
        since = self.cold()
        self.ready()
        self.t.seated[2] = 5546
        self.c._sit_tick(since + 1)
        self.failure("seat_taken", "有人坐")
        self.c.walk_to.assert_not_called()

    def test_warmup_cannot_cross_room_or_command(self):
        since = self.cold()
        self.ready()
        self.t.room_generation += 1
        self.c._sit_tick(since + 1)
        self.failure("seat_room_changed", "没找到你")
        since = self.cold()
        self.ready()
        self.c._command_seq += 1
        self.c._sit_tick(since + 1)
        self.c.walk_to.assert_not_called()

    def test_warmup_cannot_follow_reused_slot(self):
        since = self.cold()
        self.ready()
        self.t._slot_versions[2] += 1
        self.c._sit_tick(since + 1)
        self.failure("seat_target_missing", "没找到你")
        self.c.walk_to.assert_not_called()


if __name__ == "__main__":
    unittest.main()
