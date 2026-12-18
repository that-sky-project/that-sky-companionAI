"""T173：只执行实际 runner 的分段循环；不启动线程、账号客户端或网络。"""
import ast
import os
from pathlib import Path
import queue
import sys
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch


BOT = Path(__file__).resolve().parents[1] / "app" / "bot"
if str(BOT) not in sys.path:
    sys.path.insert(0, str(BOT))

import map_recovery as recovery


def failed(stage="prepare", **kwargs):
    result = dict(phase="failed", error_code="same_peer_level_update_failed",
                  same_peer_level_update_failed=True, same_peer_failure_stage=stage,
                  same_peer_source_map=10, same_peer_target_map=20, transport_closed=True)
    result.update(kwargs)
    return result


class SegmentLoop(unittest.TestCase):
    def setUp(self):
        self.log = Mock()
        self.cancel = Mock()
        self.cancel.is_set.return_value = self.cancel.wait.return_value = False
        self.ctl = NS(map_id=10, variant=None, _escort_travel=Mock(), reset=Mock(),
                      switch_map=Mock(), linked_with=lambda _: False)
        self.conn = Mock(TICKET_OVERRIDE={})
        self.friend = Mock()
        self.account = Mock(return_value={"user_uuid": "own"})
        self.move = None
        self.rejoin = False
        self.use_friend = Mock(return_value=False)

    def run_loop(self, *results, limit=3):
        # long_runner 导入时会 chdir、加载连接层；和 T142 一样只取所需定义。
        path = BOT / "long_runner.py"
        tree = ast.parse(path.read_bytes(), str(path))
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
        start = next(i for i, n in enumerate(main.body) if isinstance(n, ast.Assign)
                     and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "own_uuid")
        main.body = main.body[start:]

        def watch(*args):
            pass

        def watch_segment(*args):
            pass

        def thread(target, args, **kw):
            if target is watch_segment and self.rejoin:
                args[2].set()
                self.rejoin = False
            if target is watch and self.move:
                args[2].update(self.move)
                self.move = None
            return Mock()

        args = NS(account="local", hours=1, map=10, max_retries=limit)
        ns = dict(ROOT=BOT, time=time, os=os, threading=NS(Event=threading.Event, Thread=thread),
                  load_account=self.account, args=args, log=self.log, conn=self.conn, queue=queue,
                  cancel=self.cancel, tracker=None, pose_ctl=self.ctl, acceptor=None,
                  owner_uuid=lambda: "owner", friend_ticket=self.friend, version=Mock(),
                  use_friend_ticket=self.use_friend, has_capture=lambda *_: True,
                  watch_segment=watch_segment, watch_moves=watch, joinable_loop=Mock(), set_joinable=Mock(),
                  _load_map_state_class=Mock(), _spawn_reference=Mock(return_value=None), map_recovery=recovery,
                  REJOIN_AFTER=30, FOLLOW_FAST=120, NO_RETRY={"unexpected_http_endpoint"})
        exec(compile(ast.Module(body=[main], type_ignores=[]), str(path), "exec"), ns)
        self.conn.run_connection.side_effect = results
        join = "owner" if self.rejoin else ""
        with patch.dict(os.environ, {"CLAUDEWORK_JOIN_PLAYERS": join, "SKY_ESCORT_SAME_PEER_V31": "1"}):
            ns["main"]()
        if not join:
            self.friend.assert_not_called()
        return args

    def test_preflight_reopens_source_without_replaying_move(self):
        self.conn.TICKET_OVERRIDE.update(ticket="old", fields="old")
        args = self.run_loop(failed(), failed("guard"), failed(), limit=2)
        self.assertEqual(10, args.map)
        self.assertEqual(self.conn.run_connection.call_count, 3)
        self.assertEqual(self.cancel.wait.call_args_list, [call(5), call(10)])
        self.assertEqual(self.conn.TICKET_OVERRIDE, {})
        self.assertEqual(self.ctl.relink, None)
        self.ctl.switch_map.assert_not_called()
        self.ctl._escort_travel.preempt.assert_called_with("scene_recovery")
        for args, kw in self.conn.run_connection.call_args_list:
            self.assertTrue(kw["same_peer_moves"].empty())
        self.assertEqual(self.log.call_args.kwargs["reason"], "reconnect_limit")

    def test_committed_uses_target_only(self):
        self.assertTrue(recovery.recoverable_scene(failed("committed"), 20))
        self.assertFalse(recovery.recoverable_scene(failed("committed"), 10))
        self.assertFalse(recovery.recoverable_scene(failed("prepare"), 20))

    def test_ambiguous_or_denied_result_stops(self):
        for result in [failed("registration"), failed("install"), failed(None),
                       failed(http_status=403), failed(transport_closed=False),
                       failed(transport_closed=None), failed(phase="stopped"),
                       dict(phase="failed", error_code="close_failed")]:
            with self.subTest(result=result):
                self.run_loop(result)
                self.cancel.wait.assert_not_called()
                self.ctl._escort_travel.preempt.assert_not_called()

    def test_cancel_and_account_change_block_next_connection(self):
        self.cancel.wait.return_value = True
        self.run_loop(failed())
        self.assertEqual(self.conn.run_connection.call_count, 1)
        self.cancel.wait.return_value = False
        self.account.side_effect = [{"user_uuid": "own"}, {"user_uuid": "own"}, {"user_uuid": "other"}]
        self.run_loop(failed())
        self.assertEqual(self.conn.run_connection.call_count, 2)
        self.assertEqual(self.log.call_args.kwargs["reason"], "account_changed")

    def test_failed_move_preparation_rejoins_old_map_without_ticket(self):
        self.move = dict(level=20, ticket="do not replay", why="door")
        self.conn.prepare_current_long.side_effect = [Mock(), ValueError("private"), Mock()]
        args = self.run_loop(dict(phase="stopped", transport_closed=True), failed("registration"))
        self.assertEqual(args.map, 10)
        self.assertEqual([c.args[2] for c in self.conn.prepare_current_long.call_args_list], [10, 20, 10])
        self.cancel.wait.assert_called_once_with(5)
        self.assertNotIn("private", repr(self.log.call_args_list))
        self.assertEqual(self.conn.TICKET_OVERRIDE, {})

    def test_rejoin_preparation_failure_reopens_old_map(self):
        self.rejoin = True
        self.friend.side_effect = [None, None, {"level": 20}]
        self.conn.prepare_current_long.side_effect = [Mock(), ValueError("private"), Mock()]
        self.run_loop(dict(phase="stopped", transport_closed=True), failed("registration"))
        self.assertEqual([c.args[2] for c in self.conn.prepare_current_long.call_args_list], [10, 20, 10])
        self.cancel.wait.assert_called_once_with(5)
        self.assertEqual(self.friend.call_count, 3)
        self.ctl.switch_map.assert_not_called()

    def test_failed_friend_ticket_falls_back_without_spending_budget(self):
        self.rejoin = True
        self.friend.return_value = {"level": 10}
        self.use_friend.side_effect = lambda _ticket, state, cancel=None: state.update(friend_try=True)
        self.run_loop(dict(phase="stopped", transport_closed=True),
                      dict(phase="failed", error_code="connection_failed", transport_closed=True),
                      failed("registration"), limit=0)
        self.assertEqual(self.conn.run_connection.call_count, 3)
        self.assertIn(call("friend_join_failed", error="connection_failed"), self.log.call_args_list)
        self.assertFalse(any(c.args[0] == "reconnect_wait" for c in self.log.call_args_list))

    def test_successful_move_keeps_source_and_variant(self):
        self.move = dict(level=20, variant="island", why="door")
        self.conn.prepare_current_long.return_value.current_inputs.actor_bytes.return_value = b"seed"
        args = self.run_loop(dict(phase="stopped", transport_closed=True), failed("registration"))
        self.assertEqual((args.map, args.variant), (20, "island"))
        self.ctl.switch_map.assert_called_once_with(b"seed", 20, ground_ref=None, variant="island",
                                                    source="move_switch")
        self.cancel.wait.assert_not_called()

    def test_partial_install_stops_before_reusing_actor(self):
        self.move = dict(level=20, why="door")
        self.ctl.switch_map.side_effect = ValueError("private")
        self.run_loop(dict(phase="stopped", transport_closed=True))
        self.cancel.wait.assert_not_called()
        self.assertEqual(self.log.call_args.kwargs["reason"], "move_switch_install_failed")

    def test_recovery_registered_once_only_after_real_enter(self):
        budget = recovery.ReconnectBudget(7, self.cancel, self.log)
        for _ in range(7):
            self.assertTrue(budget.wait("connection_failed", 10))
        self.assertEqual([c.args[0] for c in self.cancel.wait.call_args_list], [5, 10, 20, 40, 80, 120, 120])
        self.log.reset_mock()
        state = dict(phase="observing", running=True, registration_transport_acked=True)
        budget.observe(state, 7, 10)
        self.log.assert_not_called()
        state["enter_game_valid"] = True
        budget.observe(state, 7, 10)
        budget.observe(state, 7, 10)
        self.log.assert_called_once_with("reconnect_registered", segment=7, map_id=10,
                                         reason="connection_failed", retries=7)

    def test_pump_event_is_filtered_by_key_and_type(self):
        fields = recovery.pump_fields(dict(stage="registration", source_map=10, target_map=20,
                                            sig2="private", key="private", uid="private",
                                            reason="private", owner_in_roster="private",
                                            dial_log=[{"sig": "private"}]))
        self.assertEqual(fields, dict(stage="registration", source_map=10, target_map=20))
        self.assertIsNone(recovery.known_cause("private_0123456789"))
        self.assertEqual(recovery.known_cause("same_peer_counter"), "same_peer_counter")


if __name__ == "__main__":
    unittest.main()
