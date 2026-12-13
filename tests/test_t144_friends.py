"""T144 owner warp: actual saved-Actor codec, stub business client, no network or waits."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

APP = Path(__file__).resolve().parents[1] / "app"
for directory in ("escort-v31-server", "src", "", "bot"):
    if str(APP / directory) not in sys.path:
        sys.path.insert(0, str(APP / directory))
import friend_warp as warp
import friend_warp_evidence as rel
import friend_warp_runtime as runtime
try:
    import room_pose
except ModuleNotFoundError as exc:
    if exc.name != "requests":
        raise
    if __name__ == "__main__":
        print("SKIP: room_pose requires the client runtime dependency requests")
        raise SystemExit(0)
    raise unittest.SkipTest("missing client runtime dependency: requests") from None

OWNER, SELF, OTHER = (str(uuid.UUID(int=i)) for i in range(1, 4))
MAP = 1509719447
LEADER = 0x9d  # supplied social_templates.json hold sample
PEER = 5


def friend(**updates):
    record = dict(friend_id=OWNER, abilities=["8", "999"], **dict.fromkeys(rel.BLOCK_FLAGS, False))
    record.update(updates)
    return record


def config(**updates):
    record = dict(ability="warp", controller="player", id="999")
    record.update(updates)
    return record


class RelationshipParsing(unittest.TestCase):
    def test_exact_business_post_and_response(self):
        for field in ("set_friends", "update_friends"):
            post = Mock(return_value={field: [friend(friend_id=OTHER), friend()]})
            values = rel.fetch(post, uuid.UUID(OWNER).hex, MAP)
            self.assertEqual(values["abilities"], (8, 999))
            post.assert_called_once_with("/service/relationship/api/v1/get_friends",
                                         {"players": [OWNER]}, attempts=1, timeout=4,
                                         include_level_id=True, level_id=str(MAP))

    def test_no_guess_on_incomplete_records(self):
        self.assertIn("friend_error", rel.relationship({"set_friends": [friend(friend_id=OTHER)]}, OWNER))
        self.assertIn("friend_error", rel.relationship({"set_friends": [friend()], "update_friends": [friend()]}, OWNER))
        for bad in (["999x"], [True], "999", [None], ["-1"], None):
            self.assertIsNone(rel.relationship({"set_friends": [friend(abilities=bad)]}, OWNER)["abilities"])
        for field in rel.BLOCK_FLAGS:
            row = friend()
            row.pop(field)
            self.assertIsNone(rel.relationship({"update_friends": [row]}, OWNER)[field])
            row[field] = 0
            self.assertIsNone(rel.relationship({"set_friends": [row]}, OWNER)[field])

    def test_dynamic_id_uses_exact_group_and_unique_match(self):
        rows = [config(ability="other"), config(controller="npc"), config()]
        self.assertEqual(999, rel.warp_id({"relationship_defs": rows}))
        self.assertIsNone(rel.warp_id({"relationship_defs": rows+[config()]}))
        self.assertIsNone(rel.warp_id({"relationship_defs": [config(controller=None, event="player")]}))
        self.assertIsNone(rel.warp_id({"relationship_defs": [config(id=True)]}))
        self.assertIsNone(rel.warp_id({"relationship_defs": [config(id="")]}))

    def test_400_does_not_probe_retry_or_echo_detail(self):
        error = RuntimeError("opaque")
        error.response = NS(status_code=400)
        post = Mock(side_effect=error)
        self.assertEqual(rel.fetch(post, OWNER, MAP), {"friend_error": "friend_400"})
        self.assertEqual(post.call_count, 1)


class RoomTrial(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for cm in (patch.dict(os.environ, OWNER_UUID=OWNER, XG_FRIEND_WARP_TRIAL="1"),
                   patch.object(room_pose.map_long_engine, "OUTBOX", [])):
            cm.start()
            self.addCleanup(cm.stop)
        c = self.c = object.__new__(room_pose.PoseController)
        c.tracker = t = room_pose.RoomTracker()
        t.ready, t.epoch, t.room_generation, t.own_uuid = True, 7, 23, SELF
        t.pending_map_id = t.confirmed_map_id = c.map_id = MAP
        t.slots, t._slot_versions = {LEADER: SELF, PEER: OWNER}, {LEADER: 3, PEER: 4}
        match = NS(ready=True, self_level_id=MAP, self_uuid=uuid.UUID(SELF).bytes,
                   self_net_player_id=LEADER, level_roster_ids={LEADER, PEER})
        t._engine = NS(_map=MAP, _epoch=7, _owner=match.self_uuid, _match=match)
        self.now = time.monotonic()
        c.path, c.stop, c.log = Path(tmp.name)/"pose.json", threading.Event(), Mock()
        c.motion = c.sitting = c.social = c.follow = c.event = c._air_motion = None
        c.holding, c.anim_lock, c.position = False, threading.Lock(), (0., 1., 0.)
        c.seed = b"standing"
        c._chibi_wire_position = lambda p: p
        c._peer_y_as_own = lambda slot, y: y
        c.terrain_ground = lambda x, z, ref: 1.
        c._desktop_account, c._desktop_room = "test", "a"*32
        self.see(170.)
        self.post = Mock(side_effect=self.business)
        self.reply = {"set_friends": [friend()]}
        rel.install(c, self.post)
        self.threads = []
        def thread(**kw):
            # Deterministic worker scheduling; no sleeps or access to a live server.
            return NS(start=lambda: self.threads.append(lambda: kw["target"](*kw["args"])))
        cm = patch.object(rel, "threading", NS(Thread=thread))
        cm.start()
        self.addCleanup(cm.stop)

    def see(self, x):
        t = self.c.tracker
        t.origins[PEER] = (x, 1., 0., time.time())
        t.position_observed[PEER] = (time.time(), self.now)
        t.standing_observed[PEER] = self.now
        t.player_status[PEER] = dict(observed_mono=self.now,
                                    value={"social": {"animation_mode": 0, "seated": False}})
        t.yaws[PEER] = 31

    def business(self, path, body, **kw):
        if path == rel.GET_FRIENDS:
            return self.reply
        if path == rel.GET_ABILITIES and body == {}:
            return {"relationship_defs": [config()]}
        raise AssertionError("unexpected business request")

    def snap(self):
        return runtime.snapshot(self.c, OWNER, self.now)

    def initiate(self, rid="a"):
        return warp.request(self.c, self.snap(), rid, self.now)

    def finish(self):
        self.assertEqual(1, len(self.threads))
        self.threads.pop()()
        return warp.tick(self.c, self.snap(), self.now)

    def test_disabled_guard_and_no_requests_without_intent(self):
        runtime.poll(self.c)
        self.assertFalse(self.threads)
        with patch.dict(os.environ, XG_FRIEND_WARP_TRIAL="0"):
            self.assertEqual("disabled", self.initiate()["reason"])
        self.assertFalse(self.threads)
        self.post.assert_not_called()

    def test_single_flight_explicit_only_and_missing_runtime_facts(self):
        self.assertEqual("relationship", self.initiate()["reason"])
        self.assertTrue(warp.tick(self.c, self.snap(), self.now)["pending"])
        self.assertEqual("area", self.finish()["reason"])
        self.assertEqual([call.args[0] for call in self.post.call_args_list], [rel.GET_FRIENDS, rel.GET_ABILITIES])
        self.assertEqual({}, self.post.call_args_list[1].args[1])
        for request in self.post.call_args_list:
            self.assertEqual(dict(attempts=1, timeout=4, include_level_id=True, level_id=str(MAP)), request.kwargs)
        self.assertEqual("cooldown", self.initiate("b")["reason"])
        self.assertFalse(room_pose.map_long_engine.OUTBOX)
        self.assertIsNone(self.c.social)

    def test_blocked_never_reads_ability_table(self):
        self.reply = {"update_friends": [friend(warp_blocked=True)]}
        self.initiate()
        self.assertEqual("blocked", self.finish()["reason"])
        self.assertEqual(1, self.post.call_count)
        self.assertFalse(room_pose.map_long_engine.OUTBOX)

    def test_enum_alone_cannot_unlock(self):
        self.reply = {"set_friends": [friend(abilities=["8"])]}
        self.initiate()
        self.assertEqual("locked", self.finish()["reason"])
        self.assertFalse(room_pose.map_long_engine.OUTBOX)

    def test_failure_closed_no_response_text_passed_to_chat(self):
        self.post.side_effect = RuntimeError("opaque")
        self.initiate()
        result = self.finish()
        self.assertEqual("friend_lookup", result["reason"])
        self.assertNotIn("opaque", str(result))
        self.assertEqual(1, self.post.call_count)

    def test_room_changed_before_worker(self):
        self.initiate()
        self.c.tracker.room_generation += 1
        self.assertEqual("changed", self.finish()["reason"])
        self.post.assert_not_called()

    def test_cached_data_not_rebound_to_different_room_or_slot(self):
        self.initiate()
        self.threads.pop()()
        reader = self.c._friend_warp_evidence
        self.assertEqual(reader(OWNER)["warp_player_id"], 999)
        self.assertEqual(reader(OWNER)["abilities"], (8, 999))
        self.assertEqual(2, self.post.call_count)
        self.c.tracker._slot_versions[PEER] += 1
        self.assertEqual("friend_binding", reader(OWNER)["friend_error"])
        self.assertFalse(self.threads)

    def test_distance_common_bounds_and_hand_conflict(self):
        self.assertTrue(self.snap()["distance_ok"])
        self.see(40.)
        self.assertIsNone(self.snap()["distance_ok"])
        self.see(4.)
        self.assertFalse(self.snap()["distance_ok"])
        self.see(170.)
        t = self.c.tracker
        t._engine._match.level_roster_ids.add(6)
        t.slots[6], t._slot_versions[6] = OTHER, 1
        t._attachment_events.append(dict(slot=6, uuid=OTHER, version=1, room_generation=t.room_generation,
                                          observed_mono=self.now, value=dict(leader_slot=PEER, hold_state=1)))
        self.assertEqual("hands", self.initiate()["reason"])
        self.post.assert_not_called()
        t._slot_versions[6] += 1
        self.assertIsNone(self.snap()["occupied_hand"])

    def test_owner_hand_occupied_when_following_a_third_party(self):
        t = self.c.tracker
        t._engine._match.level_roster_ids.add(6)
        t.slots[6], t._slot_versions[6] = OTHER, 1
        t._attachment_events.append(dict(slot=PEER, uuid=OWNER, version=4, room_generation=t.room_generation,
                                          observed_mono=self.now, value=dict(leader_slot=6, follower_hand=1)))
        self.assertEqual("hands", self.initiate()["reason"])
        self.assertFalse(self.threads)

    def test_owner_warps_in_from_beyond_25_then_saved_actor_attaches(self):
        self._arrival(35.)

    def test_owner_warps_from_25_with_trial_disabled(self):
        with patch.dict(os.environ, XG_FRIEND_WARP_TRIAL="0"):
            self._arrival(25.)

    def _arrival(self, start):
        t, c = self.c.tracker, self.c
        sample = json.loads((APP/"bot/social_templates.json").read_text(encoding="utf8"))["hold"]
        self.see(start)
        t._observe_attachment(PEER, bytes.fromhex(sample["before"]), 23, (1, PEER, 1), self.now)
        self.assertFalse(self.snap()["holding_owner"])
        runtime.poll(c)
        self.see(.5)
        self.assertFalse(self.snap()["holding_owner"])
        t._observe_attachment(PEER, bytes.fromhex(sample["at"]), 23, (2, PEER, 2), self.now)
        self.assertTrue(self.snap()["holding_owner"])
        self.assertIn(t._attachment_events[-1]["value"]["follower_hand"], (0, 1))
        runtime.poll(c)
        runtime.poll(c)
        self.assertEqual(1, sum(call.args[0] == "friend_warp_peer_hold_observed"
                                for call in c.log.call_args_list))
        self.assertEqual((0., 1., 0.), c.position)
        self.assertFalse(room_pose.map_long_engine.OUTBOX)
        self.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
