"""Offline multi-player minigames: real tracker, fixture Actors, no runner or network."""
from contextlib import ExitStack
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
import uuid


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
with patch.dict(sys.modules), patch.dict(os.environ), patch.object(sys, "path", [
        str(APP), str(APP / "src"), str(APP / "bot"), *sys.path]):
    import minigame_chat as chat
    import minigame_runtime as runtime
    import minigame_settings as settings
    import minigame_wire as wire
    import room_pose
    import placeable

OWN, OWNER, A, B = [str(uuid.UUID(int=n << 112)) for n in range(1, 5)]
BODY = (ROOT / "tests/fixtures/actor_0168_candle.bin").read_bytes()


class AnyoneTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        ctx = stack.enter_context
        self.pose = Path(ctx(tempfile.TemporaryDirectory(dir=ROOT / "tests"))) / "pose.json"
        ctx(patch.dict(os.environ, OWNER_UUID=OWNER, CLAUDEWORK_MINIGAME="1"))
        for k in ("CLAUDEWORK_MINIGAME_ALLOW_OTHERS", "CLAUDEWORK_MINIGAME_AUTOJOIN"):
            os.environ.pop(k, None)
        self.now = 100.
        self.clock = lambda: self.now
        timer = NS(monotonic=self.clock, time=self.clock)
        ctx(patch.object(chat, "time", timer))
        ctx(patch.object(room_pose, "time", timer))
        with patch.dict(sys.modules, placeable=placeable):
            t = self.tracker = room_pose.RoomTracker()
        t.ready, t.room_generation, t.epoch = True, 7, 2
        t.confirmed_map_id = t.pending_map_id = 1001
        t.own_uuid = OWN
        t.slots = {3: OWN, 4: OWNER, 5: A, 6: B}
        t._slot_versions = {k: k+10 for k in t.slots}
        match = NS(ready=True, self_uuid=uuid.UUID(OWN).bytes, self_net_player_id=3, self_level_id=1001)
        t._engine = NS(_match=match, _epoch=2, _owner=match.self_uuid, _map=1001)
        self.ctl = NS(path=self.pose, tracker=t, motion=None, sitting=None, social=None, event=None,
                      follow=None, holding=False, anim_lock=threading.Lock(), _active_running=lambda: False,
                      base=BODY, position=(0., 0., 0.), _walkmap=lambda: None, _set_override=Mock(), log=Mock())
        self.game = t._minigame = runtime.Game(self.ctl, self.fail, mono=self.clock, wall=self.clock)
        self.game.refresh()
        self.bot = NS(dry_run=False, account={"user_uuid": OWN}, map_id=1001, send=Mock(),
                      control=Mock(return_value=True), can_see=Mock(return_value=True),
                      name_of=lambda u: {A: "小蓝", B: "小绿", OWNER: "主人"}[u])
        for slot in (3, 4, 5, 6):
            self.actor(slot)

    def actor(self, slot, *, kind=0, phase=0, opened=0, host=0):
        # Use the real _origins path; skip unrelated chair and catalogue scans.
        t = self.tracker
        t.seat_checked[slot] = self.now
        t.player_status[slot] = {"observed_mono": self.now}
        body = BODY
        if host:
            body = wire.patch_own_actor(body, own_slot=slot, actor_slot=slot, peer_slot=host,
                                        role="join", fields={"game_kind": kind, "game_host_ref_wire": host})
        elif kind:
            body = wire.patch_own_actor(body, own_slot=slot, actor_slot=slot, peer_slot=3,
                                        role="host", fields={"game_kind": kind, "game_phase": phase,
                                                             "game_open": opened})
        t._origins(struct.pack("<BI", slot, len(body)) + body, room_generation=t.room_generation)

    def doc(self):
        t = self.tracker
        room = dict(connected=True, slots={hex(k): v for k, v in t.slots.items()}, map_id=t.confirmed_map_id,
                    room_generation=t.room_generation, generated_at=self.now)
        return dict(room=room, minigame=self.game.public(), minigame_result=self.game.result)

    def say(self, who, message):
        self.bot.control.reset_mock()
        self.assertTrue(chat.handle(self.bot, who, message, "local", OWNER, pose_path=self.pose, read_state=self.doc))
        if self.bot.control.called:
            cmd = self.bot.control.call_args.args[0]
            self.assertEqual(cmd["sender_uuid"], who)
            return self.game.command(cmd)
        return False

    def test_guest_hosts_and_leaves_only_own_match(self):
        self.assertNotIn(OWN, self.game.peers)
        self.assertTrue(self.say(A, "/掰手腕"))
        self.assertEqual(self.game.public()["peer_uuid"], A)
        self.assertEqual(self.game.match["role"], "host")
        self.assertFalse(self.say(B, "结束小游戏"))
        self.assertFalse(self.game.command(dict(action="leave", sender_uuid=B)))
        self.assertFalse(self.game.command(dict(action="leave", sender_uuid=A, match_id="old")))
        self.assertTrue(self.say(A, "/不玩了"))
        self.assertIsNone(self.game.match)

    def test_guest_join_uses_sender_not_another_open_host(self):
        self.actor(5, kind=1, phase=1, opened=1)
        self.actor(6, kind=2, phase=1, opened=1)
        self.assertTrue(self.say(A, "/来加入"))
        self.assertEqual((self.game.match["role"], self.game.match["game"]), ("join", "Seek"))
        self.now += .8
        mine = wire.read_actor(self.game.render(BODY, self.now))
        self.assertEqual(mine["game_host_ref_wire"], 5)
        self.actor(6, kind=2, phase=3, opened=1)
        self.assertEqual(self.game.peer.uuid, A)
        self.assertTrue(self.say(A, "结束躲猫猫"))

    def test_guest_host_cannot_get_someone_elses_consent(self):
        self.assertTrue(self.say(A, "/躲猫猫"))
        self.game.render(BODY, self.now)
        self.actor(6, kind=1, host=3)
        self.game.render(BODY, self.now)
        self.assertFalse(self.game.match["seen_member"])
        self.actor(5, kind=1, host=3)
        self.game.render(BODY, self.now)
        self.assertTrue(self.game.match["seen_member"])
        self.assertEqual(self.game.match["state"], "hide")

    def test_owner_takeover_and_result_go_to_right_people(self):
        self.assertTrue(self.say(A, "/躲猫猫"))
        self.assertTrue(self.say(OWNER, "/掰手腕"))
        self.assertEqual(self.game.peer.uuid, OWNER)
        self.assertEqual(self.game.match["game"], "ArmWrestle")
        self.assertEqual(self.game.result["peer_uuid"], A)
        self.assertEqual(self.game.result["owner_uuid"], OWNER)
        chat.feedback(self.bot, self.doc(), OWNER, self.now)
        self.assertEqual(self.bot.send.call_args.kwargs["recipient"], A)
        self.assertIn("抱歉", self.bot.send.call_args.args[0])

    def test_published_takeover_cleans_before_new_game(self):
        self.assertTrue(self.say(A, "/掰手腕"))
        self.game.render(BODY, self.now)
        self.assertTrue(self.say(OWNER, "/躲猫猫"))
        self.assertIsNone(self.game.match)
        self.assertEqual(self.game.public()["peer_uuid"], OWNER)
        for _ in range(2):
            self.assertEqual(wire.read_actor(self.game.render(BODY, self.now))["game_open"], 0)
        self.now += 4.
        self.actor(4)
        self.game.service()
        self.assertEqual(self.game.match["peer"].uuid, OWNER)

    def test_owner_stops_any_game_and_guests_cannot_stop_owner(self):
        self.assertTrue(self.say(A, "掰手腕"))
        self.assertTrue(self.say(OWNER, "/结束小游戏"))
        self.assertIsNone(self.game.match)
        self.game.render(BODY, self.now)
        self.game.render(BODY, self.now)
        self.assertTrue(self.game.command({"action": "host", "game": "Seek"}))  # desktop
        self.now += 3
        self.assertFalse(self.say(B, "/掰手腕"))
        self.assertIn("主人", self.bot.send.call_args.args[0])
        self.assertFalse(self.say(B, "/结束小游戏"))
        self.assertFalse(self.game.command(dict(action="host", sender_uuid=B, game="Seek")))
        self.assertFalse(self.game.command(dict(action="leave", sender_uuid=B)))
        self.assertEqual(self.game.peer.uuid, OWNER)

    def test_third_player_gets_one_busy_reply_not_a_queue(self):
        self.assertTrue(self.say(A, "/掰手腕"))
        self.bot.send.reset_mock()
        self.assertFalse(self.say(B, "/躲猫猫"))
        self.assertFalse(self.say(B, "/来加入"))
        self.bot.send.assert_called_once()
        self.assertIn("掰手腕", self.bot.send.call_args.args[0])
        self.assertIn("等这局", self.bot.send.call_args.args[0])
        self.assertIsNone(self.game.pending_cmd)
        self.assertEqual(self.game.peer.uuid, A)

    def test_no_spam_or_reopen_on_repeated_requests(self):
        self.assertTrue(self.say(A, "掰手腕"))
        self.assertFalse(self.say(A, "躲猫猫"))
        self.assertTrue(self.say(A, "结束小游戏"))
        self.assertFalse(self.say(A, "掰手腕"))
        self.assertFalse(self.say(A, "结束小游戏"))
        self.assertFalse(self.game.command(dict(sender_uuid=A, action="host", game="Seek")))
        self.assertEqual(self.bot.send.call_count, 2)
        self.assertIsNone(self.game.match)

    def test_switch_off_cancels_guest_and_keeps_owner_only(self):
        self.assertTrue(settings.allow_others(self.pose))
        self.assertTrue(self.say(A, "掰手腕"))
        settings.save_setting(self.pose, {"allow_others": False})
        self.game.refresh()
        self.assertIsNone(self.game.match)
        self.actor(6, kind=2, phase=1, opened=1)
        self.game.autojoin = True
        self.game.service()
        self.assertIsNone(self.game.match)
        self.assertFalse(self.say(B, "/来加入"))
        self.assertFalse(self.game.command(dict(sender_uuid=B, action="host", game="Seek")))
        self.assertTrue(self.say(OWNER, "/躲猫猫"))
        self.assertEqual(self.game.peer.uuid, OWNER)

    def test_autojoin_only_live_open_host_once(self):
        self.game.autojoin = True
        self.actor(4, kind=1, phase=1, opened=0)
        self.actor(5, kind=1, host=6)
        self.game.service()
        self.assertIsNone(self.game.match)
        self.assertIsNone(self.game.pending_cmd)
        self.actor(6, kind=2, phase=1, opened=1)
        self.game.service()
        self.assertEqual((self.game.peer.uuid, self.game.match["game"]), (B, "ArmWrestle"))
        self.assertTrue(self.say(B, "不玩了"))
        self.game.render(BODY, self.now)
        self.game.render(BODY, self.now)
        self.now += 6.
        self.actor(6, kind=2, phase=1, opened=1)
        self.actor(5)
        self.game.service()
        self.assertIsNone(self.game.match)
        self.actor(6)
        self.actor(6, kind=2, phase=1, opened=1)
        self.game.service()
        self.assertEqual(self.game.match["peer"].uuid, B)

    def test_autojoin_withdrawn_offer_is_not_a_subscription(self):
        self.game.autojoin = True
        self.actor(5, kind=2, phase=1, opened=1)
        self.game.service()
        self.assertEqual(self.game.peer.uuid, A)
        self.actor(5)
        self.now += .8
        output = self.game.render(BODY, self.now)
        self.assertEqual(wire.read_actor(output)["game_host_ref_wire"], 0)
        self.assertIsNone(self.game.match)

    def test_consumed_offer_survives_missing_frames_not_new_invite(self):
        self.game.autojoin = True
        self.actor(5, kind=2, phase=1, opened=1)
        self.game.service()
        self.assertTrue(self.say(OWNER, "躲猫猫"))
        self.now += 6
        self.actor(4)
        self.game.service()
        self.actor(5, kind=2, phase=1, opened=1)
        self.assertIn(self.game.peers[A].binding, self.game.consumed)
        self.actor(5)
        self.actor(5, kind=1, phase=1, opened=1)
        self.assertNotIn(self.game.peers[A].binding, self.game.consumed)
        self.assertEqual(self.game.peer.uuid, OWNER)

    def test_replayed_file_and_wrong_room_leave_are_rejected(self):
        self.assertTrue(self.say(A, "/掰手腕"))
        cmd = dict(self.bot.control.call_args.args[0])
        self.assertFalse(self.game.command(dict(cmd, action="leave", room_generation=6)))
        self.assertFalse(self.game.command(dict(cmd, action="leave", own_uuid=B)))
        self.assertFalse(self.game.command(dict(cmd, action="leave", sender_uuid=OWNER, room_generation=6)))
        self.assertEqual(self.game.public()["id"], cmd["request_id"])
        self.assertTrue(self.say(A, "/结束小游戏"))
        self.now += 6
        self.actor(5)
        self.assertFalse(self.game.command(cmd))
        self.assertIsNone(self.game.pending_cmd)

    def test_stale_or_ambiguous_identity_never_defaults_to_owner(self):
        cmd = dict(action="host", game="ArmWrestle")
        for who in (None, "", "unknown", OWN):
            self.assertFalse(self.game.command(dict(cmd, sender_uuid=who)))
        self.tracker.slots[7] = A
        self.assertFalse(self.game.command(dict(cmd, sender_uuid=A)))
        self.assertFalse(self.say(A, "/躲猫猫"))
        self.assertIsNone(self.game.match)

    def test_autojoin_prefers_inviting_owner(self):
        self.game.autojoin = True
        for slot in (5, 4, 6):
            self.actor(slot, kind=1, phase=1, opened=1)
        self.game.service()
        self.assertEqual(self.game.peer.uuid, OWNER)

    def test_non_inviting_sender_never_redirects_to_another_host(self):
        self.actor(6, kind=1, phase=1, opened=1)
        self.game.autojoin = True
        self.say(A, "/来加入")
        self.game.service()
        self.assertIsNone(self.game.match)
        self.assertEqual(self.game.public()["peer_uuid"], A)
        self.tracker._slot_versions[5] += 1
        self.actor(5, kind=1, phase=1, opened=1)
        self.game.service()
        self.assertIsNone(self.game.match)
        self.assertIsNone(self.game.pending_cmd)

    def test_leave_slot_reuse_room_and_age_abort_without_writing(self):
        for change in ("depart", "slot", "reused", "room", "epoch", "own_version", "engine", "stale"):
            with self.subTest(change=change):
                t = self.tracker
                self.game.stop("reset")
                t.slots = {3: OWN, 4: OWNER, 5: A, 6: B}
                t.epoch = 2
                self.actor(5)
                self.assertTrue(self.game.command(dict(sender_uuid=A, action="host", game="Seek")))
                if change == "depart":
                    t.slots.pop(5)
                elif change == "slot":
                    t.slots[7] = t.slots.pop(5)
                    t._slot_versions[7] = 25
                    self.actor(7)
                elif change == "reused":
                    t._slot_versions[5] += 1
                    self.actor(5)
                elif change == "room":
                    t.room_generation += 1
                elif change == "epoch":
                    t.epoch += 1
                elif change == "own_version":
                    t._slot_versions[3] += 1
                elif change == "engine":
                    t._engine = NS(**vars(t._engine))
                else:
                    self.now += 5.01
                with patch.object(wire, "patch_own_actor", side_effect=self.fail):
                    self.assertIs(self.game.render(BODY, self.now), BODY)
                self.assertFalse(self.game.active())

    def test_speed_visibility_and_out_of_room_are_enforced(self):
        self.assertFalse(self.say(A, "/掰手腕慢一点"))
        self.assertFalse(self.pose.with_name("minigame_speed.json").exists())
        self.bot.can_see.return_value = False
        self.assertFalse(self.say(B, "/躲猫猫"))
        self.bot.can_see.assert_called_with(B, "local")
        self.bot.can_see.return_value = True
        self.tracker.slots.pop(5)
        self.bot.send.assert_not_called()
        self.assertFalse(self.say(A, "/掰手腕"))
        self.assertIn("同一个房间", self.bot.send.call_args.args[0])

    def test_busy_too_far_or_invalid_owner_request_does_not_preempt(self):
        self.actor(5, kind=2, host=6)
        self.assertFalse(self.game.command(dict(sender_uuid=A, action="host", game="Seek")))
        self.actor(5)
        self.assertTrue(self.say(A, "躲猫猫"))
        self.ctl.position = (20., 0., 0.)
        self.assertFalse(self.game.command(dict(sender_uuid=OWNER, action="host", game="Seek")))
        self.ctl.position = (0., 0., 0.)
        self.assertFalse(self.game.command(dict(sender_uuid=OWNER, action="join")))
        self.assertEqual(self.game.peer.uuid, A)

    def test_result_and_prompt_separate_owner_from_opponent(self):
        self.assertTrue(self.say(A, "掰手腕"))
        self.game._finish("lose")
        doc = self.doc()
        note = chat.guidance(doc, OWN, OWNER, 1001, self.pose, B)
        self.assertIn("不是本轮说话人", note)
        self.assertIn("主人能随时结束", note)
        self.bot.send.reset_mock()
        doc["room"]["room_generation"] += 1
        chat.feedback(self.bot, doc, OWNER, self.now)
        self.bot.send.assert_not_called()
        for _ in range(2):
            chat.feedback(self.bot, self.doc(), OWNER, self.now)
        self.bot.send.assert_called_once()
        self.assertEqual(self.bot.send.call_args.kwargs["recipient"], A)
        line = self.bot.send.call_args.args[0]
        self.assertIn("小蓝", line)
        self.assertNotIn("主人", line)

    def test_ui_keys_roundtrip_and_env_override(self):
        html = (APP / "bot/special_actions.html").read_text("utf-8")
        self.assertIn("允许其他玩家和小光玩小游戏", html)
        self.assertIn("api+'/settings'", html)
        for key, default in (("allow_others", True), ("autojoin", False)):
            self.assertIn(f'name="{key}"', html)
            self.assertEqual(settings.read_settings(self.pose)[key], default)
            view = settings.save_setting(self.pose, {key: not default})
            self.assertEqual(view, settings.read_settings(self.pose))
            self.assertEqual(view[key], not default)
            with patch.dict(os.environ, {"CLAUDEWORK_MINIGAME_" + key.upper(): str(int(default))}):
                self.game.refresh()
                self.assertEqual(getattr(self.game, key), default)
                self.assertEqual(settings.read_settings(self.pose)["source"][key], "env")
        with self.assertRaises(ValueError):
            settings.save_setting(self.pose, {"allow_others": "1"})
        self.assertFalse(self.pose.exists())


if __name__ == "__main__":
    unittest.main()
