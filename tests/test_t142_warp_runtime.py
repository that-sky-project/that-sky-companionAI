"""Offline desktop/chat -> real tracker -> fail-closed friend warp runtime."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import json
import sys
import threading
import time
import uuid

try:
    import pytest
except ModuleNotFoundError as exc:
    if exc.name != "pytest":
        raise
    import unittest
    if __name__ == "__main__":
        print("SKIP: optional pytest suite (pytest not installed)")
        raise SystemExit(0)
    raise unittest.SkipTest("optional pytest suite (pytest not installed)") from None

BOT = Path(__file__).resolve().parents[1] / "app" / "bot"
OWNER = str(uuid.UUID(int=13))
OWN = str(uuid.UUID(int=14))
MAP = 1509719447
ROUTE = "/api/actions/friend-warp"


@pytest.fixture
def scene(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(BOT))
    monkeypatch.syspath_prepend(str(BOT.parent))
    monkeypatch.syspath_prepend(str(BOT.parent / "src"))
    monkeypatch.syspath_prepend(str(BOT.parent / "escort-v31-server"))
    monkeypatch.setenv("OWNER_UUID", OWNER)
    monkeypatch.setenv("XG_DATA_DIR", str(tmp_path))
    import desktop_actions as desktop
    import friend_warp_runtime as runtime
    import room_pose
    t = room_pose.RoomTracker()
    t.own_uuid = OWN
    t.ready, t.epoch, t.room_generation = True, 7, 21
    t.slots = {4: OWN, 5: OWNER}
    t._slot_versions = {4: 8, 5: 9}
    t.pending_map_id = t.confirmed_map_id = MAP
    match = NS(ready=True, self_uuid=uuid.UUID(OWN).bytes, self_net_player_id=4, self_level_id=MAP,
               level_roster_ids={4, 5})
    t._engine = NS(_match=match, _epoch=7, _owner=match.self_uuid, _map=MAP)
    now = time.monotonic()
    t.position_observed[5] = (time.time(), now)
    t.origins[5] = (40., 8.25, 0., t.position_observed[5][0])
    t.body_origin[5] = .25
    t.standing_observed[5] = now
    t.player_status[5] = dict(observed_at=time.time(), observed_mono=now, reason=None, value={"social": {"seated": False, "animation_mode": 0}})
    c = object.__new__(room_pose.PoseController)
    c.tracker, c.map_id, c.path, c.log = t, MAP, tmp_path / "pose.json", Mock()
    c.position = (0., 8.5, 0.)
    c.anim_lock, c.stop = threading.Lock(), threading.Event()
    c._desktop_room, c._desktop_account = "a"*32, "test"
    c.motion = c.sitting = c.follow = c.event = c.social = c._air_motion = None
    c.holding = False
    c._body_origin_profile = lambda: NS(recorded=.5)
    c.terrain_ground = lambda x,z,y: 8.5
    c._end_social = Mock()
    monkeypatch.setattr(desktop.xg_paths, "CONTROL", tmp_path)
    monkeypatch.setattr(desktop.xg_account, "active_id", lambda: "test")
    state = dict(room=t.snapshot(), desktop_room=c._desktop_generation(), desktop_account="test")
    runtime.ipc.write(tmp_path / "pose.state.json", state)
    bot = NS(account={"user_uuid":OWN}, send=Mock(), can_see=lambda *a:True, dry_run=False)
    return NS(dir=tmp_path, warp=runtime, ctl=c, desk=desktop, bot=bot, tracker=t, state=state, now=now)


@pytest.mark.parametrize("text", ["传送到我身边", "/过来牵我", "／传送过来牵手！"])
def test_phrases_fall_through_until_trial_is_on(scene, text, monkeypatch):
    s = scene
    monkeypatch.delenv("XG_FRIEND_WARP_TRIAL", raising=False)
    assert s.warp.chat(s.bot, OWNER, text, "local", s.dir) is False
    assert not (s.dir/s.warp.INTENT).exists()
    s.bot.send.assert_not_called()


@pytest.mark.parametrize("text", ["传送到我身边", "/过来牵我", "／传送过来牵手！"])
def test_strict_chat_owner_only(scene, text, monkeypatch):
    s = scene
    monkeypatch.setenv("XG_FRIEND_WARP_TRIAL", "1")
    assert not s.warp.command("别传送到我身边")
    assert not s.warp.command("听说你可以传送到我身边？")
    assert s.warp.chat(s.bot, "stranger", text, "local", s.dir)
    assert not (s.dir/s.warp.INTENT).exists()
    assert s.warp.chat(s.bot, OWNER, text, "local", s.dir)
    q = s.warp.ipc.read(s.dir/s.warp.INTENT)
    assert q["owner"] == OWNER and q["own"] == OWN
    assert not s.ctl.path.exists()
    s.warp.ipc.write(s.dir/s.warp.RECEIPT, dict(request_id="other", desktop_room=q["desktop_room"], message="wrong"))
    s.warp.feedback(s.bot, s.dir)
    s.bot.send.assert_not_called()
    s.tracker._engine._match.level_roster_ids = {4}
    reply = dict(ok=False, phase="failed", message="不同图，不会换图。")
    with patch.dict(sys.modules, friend_warp=NS(request=Mock(return_value=reply))):
        s.warp.poll(s.ctl)
        assert not sys.modules["friend_warp"].request.call_args.args[1]["same_map"]
    s.warp.feedback(s.bot, s.dir)
    s.warp.feedback(s.bot, s.dir)
    s.bot.send.assert_called_once_with(reply["message"], "local", recipient=OWNER)


def test_control_page_binds_and_reports_only_its_room(scene):
    s = scene
    assert s.desk.write_route(ROUTE, {"slot":3})[0] == 400
    assert s.desk.write_route(ROUTE, {"unlocked":True})[0] == 400
    code, r = s.desk.write_route(ROUTE, {})
    assert code == 202 and r["ok"]
    assert s.desk.write_route(ROUTE, {})[0] == 409
    reason = "未核实好友能力。"
    action = Mock(return_value=dict(ok=False, phase="failed", message=reason))
    with patch.dict(sys.modules, friend_warp=NS(request=action)):
        s.warp.poll(s.ctl)
        s.warp.poll(s.ctl)
    action.assert_called_once()
    snap = action.call_args.args[1]
    assert snap["same_room"] and snap["same_map"] and snap["peer_grounded"] is True
    assert snap["peer_xyz"] == (40., 8.5, 0.)
    assert snap["position_stamp"] == s.tracker.position_observed[5]
    assert all(snap[k] is None for k in ("unlocked", "blocked", "distance_ok", "peer_free_slot"))
    state = s.desk.read_route("/api/actions/state", {})[1]["warp_result"]
    assert state["request_id"] == r["request_id"] and state["message"] == reason
    assert s.warp.receipt(s.dir, "b"*32) is None
    assert not s.ctl.path.exists()


def test_switch_owner_or_room_rejects_without_dispatch(scene, monkeypatch):
    s = scene
    s.desk.write_route(ROUTE, {})
    action = Mock()
    with patch.dict(sys.modules, friend_warp=NS(request=action)):
        s.tracker.room_generation += 1
        s.warp.poll(s.ctl)
        s.tracker.room_generation -= 1
        monkeypatch.setenv("OWNER_UUID", str(uuid.UUID(int=15)))
        s.warp.poll(s.ctl)
    action.assert_not_called()
    assert "变化" in s.warp.receipt(s.dir,s.ctl._desktop_generation())["message"]


@pytest.mark.parametrize("attribute,why", [("sitting","站好"), ("_air_motion","落地"),
                                          ("follow","跟随"), ("_minigame","小游戏")])
def test_busy_state_rejected_before_motion(scene, attribute, why):
    s = scene
    setattr(s.ctl, attribute, NS(lock=threading.Lock(),active=lambda:True))
    assert why in s.warp.snapshot(s.ctl,OWNER,s.now)["busy"]


def test_stale_standing_and_tour_do_not_permit_motion(scene):
    s = scene
    s.warp.ipc.write(s.dir / "tour.state.json", {"active":True})
    snap = s.warp.snapshot(s.ctl,OWNER,s.now+4)
    assert "巡游" in snap["busy"] and snap["peer_grounded"] is None
    s.tracker._clear_room_locked()
    assert not s.tracker.standing_observed and not s.tracker.body_origin


def test_real_actor_link_observed_without_issuing_teleport_or_accept(scene):
    s = scene
    sample = dict(slot=5, uuid=OWNER, version=9, room_generation=21, observed_mono=s.now,
                  value={"leader_slot":4, "hold_state":0})
    s.tracker._attachment_events.append(sample)
    action = Mock()
    with patch.dict(sys.modules, friend_warp=NS(request=action)):
        s.warp.poll(s.ctl)
        s.warp.poll(s.ctl)
    action.assert_not_called()
    assert s.ctl.log.call_count == 1 and s.ctl.log.call_args.args[0] == "friend_warp_peer_hold_observed"
    assert s.warp.snapshot(s.ctl,OWNER,s.now)["holding_owner"]
    sample["version"] = 8
    assert not s.warp.snapshot(s.ctl,OWNER,s.now)["holding_owner"]
    assert not s.ctl.path.exists() and s.ctl.social is None


def test_passive_observation_decodes_client_hold_template(scene):
    s = scene
    t = s.tracker
    template = json.loads((BOT / "social_templates.json").read_text(encoding="utf8"))["hold"]
    # The supplied captured hold follower references leader 0x9d.
    t.slots[0x9d] = t.slots.pop(4)
    t._slot_versions[0x9d] = t._slot_versions.pop(4)
    t._engine._match.self_net_player_id = 0x9d
    t._engine._match.level_roster_ids = {0x9d, 5}
    for seq, key in enumerate(("before", "at"), 1):
        t._observe_attachment(5, bytes.fromhex(template[key]), 21, (seq,5,seq), s.now)
        assert s.warp.snapshot(s.ctl, OWNER, s.now)["holding_owner"] is (key == "at")
        s.warp.poll(s.ctl)
    assert s.ctl.log.call_count == 1
    assert s.ctl.log.call_args.args[0] == "friend_warp_peer_hold_observed"


def test_account_change_after_submit_cancels_before_dispatch(scene, monkeypatch):
    s = scene
    assert s.desk.write_route(ROUTE, {})[0] == 202
    monkeypatch.setattr(s.desk.xg_account, "active_id", lambda:"other")
    action = Mock()
    with patch.dict(sys.modules, friend_warp=NS(request=action)):
        s.warp.poll(s.ctl)
    action.assert_not_called()
    assert "账号" in s.warp.receipt(s.dir,s.ctl._desktop_generation())["message"]


def test_ground_getup_retained_idle_is_not_busy(scene):
    import anim_pose
    s = scene
    s.ctl.event = object.__new__(anim_pose.GroundSitEvent)
    assert "站好" in s.warp.snapshot(s.ctl, OWNER, s.now)["busy"]
    ev = s.ctl.event = object.__new__(anim_pose.GroundGetUpEvent)
    ev.start, ev.t0, ev.seconds = 7, s.now-5, 1.2
    assert s.warp.snapshot(s.ctl, OWNER, s.now)["busy"] is None


def test_owner_gap_grace_respects_release_and_exit(scene):
    s = scene
    s.ctl.social = dict(kind="hold", who=OWNER, slot=5, own=4, since=s.now-2)
    s.ctl._social_tick()
    s.ctl._end_social.assert_not_called()
    # Owner comes back next to us before the next tick.
    s.tracker.origins[5] = (1., 8.25, 0., time.time())
    s.ctl._social_tick()
    s.ctl._end_social.assert_not_called()
    s.tracker.releases.append((s.now,"hold",5,4))
    s.ctl._social_tick()
    s.ctl._end_social.assert_called_once_with("partner_pressed_end")
    s.tracker.slots.pop(5)
    s.ctl._social_tick()
    s.ctl._end_social.assert_called_with("partner_left")


def test_far_grace_does_not_renew_or_cover_stale_data(scene):
    s = scene
    soc = s.ctl.social = dict(kind="hold", who=OWNER, slot=5, own=4, since=s.now-2)
    def grace():
        return s.warp.defer_far(s.ctl, soc, s.ctl.position, s.tracker.origins[5])
    with patch.object(s.warp.time,"monotonic",return_value=s.now):
        assert grace()
    s.tracker.position_observed[5] = (time.time(),s.now+1.1)
    with patch.object(s.warp.time,"monotonic",return_value=s.now+1.1):
        assert not grace()
    del soc["_warp_gap"]
    with patch.object(s.warp.time,"monotonic",return_value=s.now+5):
        assert not grace()
