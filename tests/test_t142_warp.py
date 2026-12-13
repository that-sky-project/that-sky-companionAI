"""T142: no network. Use real template/Actor codec and an isolated local Frame queue."""
import math
import struct
import time
import uuid
from types import SimpleNamespace as NS
from unittest.mock import patch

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

from test_t142_ground import ctl, terrain, LOWER, UPPER, LEDGE, rp
import friend_warp as warp
import friend_warp_runtime as runtime
import social_accept

OWNER = str(uuid.UUID(int=11))
BOT = str(uuid.UUID(int=12))


@pytest.fixture
def env(ctl, monkeypatch):
    monkeypatch.delenv("XG_FRIEND_WARP_TRIAL", raising=False)
    t = ctl.tracker
    t.ready, t.own_uuid, t.epoch = True, BOT, 5
    t.confirmed_map_id = t.pending_map_id = ctl.map_id
    t.slots, t._slot_versions = {1: BOT, 2: OWNER}, {1: 21, 2: 22}
    match = NS(ready=True, self_uuid=uuid.UUID(BOT).bytes, self_net_player_id=1,
               self_level_id=ctl.map_id, level_roster_ids={1, 2})
    t._engine = NS(_match=match, _epoch=t.epoch, _owner=match.self_uuid, _map=ctl.map_id)
    now = time.monotonic()
    t.position_observed[2] = (time.time(), now)
    t.origins[2] = (*LOWER, t.position_observed[2][0])
    t.body_origin[2] = ctl._body_origin_profile().recorded
    t.standing_observed[2] = now
    t.yaws[2] = 31
    t.player_status[2] = dict(observed_mono=now, value={"social": {"seated": False, "animation_mode": 0}})
    s = runtime.snapshot(ctl, OWNER, now)
    assert s["peer_grounded"] is True and not s["busy"]
    # Data only in tests; no config or user command can assert these conditions.
    facts = dict({k: s[k] for k in warp.BINDING}, observed_mono=now, account_uuid=BOT,
                 warp_player_id=12345, abilities=[12345], warp_blocked=False, local_warp_blocked=False,
                 blocked=False, local_blocked=False, they_blocked=False, distance_threshold=10,
                 zone_allowed=True, ui_allowed=True, requires_accept=False, direct_attach_allowed=True,
                 free_hands=(1, 0), single_byte_player_id=True)
    def enable():
        monkeypatch.setenv("XG_FRIEND_WARP_TRIAL", "1")
        ctl._friend_warp_evidence = lambda owner: facts if owner == OWNER else None
    with patch.object(rp.map_long_engine, "OUTBOX", []) as frames:
        yield NS(c=ctl, s=s, now=now, enable=enable, facts=facts, frames=frames)


@pytest.mark.parametrize("p", [LOWER, UPPER])
def test_one_metre_same_layer(ctl, terrain, p):
    q = warp.landing(ctl, p, 0.)
    assert q and abs(p[1]-q[1]) <= .35
    assert math.hypot(p[0]-q[0], p[2]-q[2]) == pytest.approx(1.)
    assert terrain.capsule_probe().standable(q)


def test_no_guess_below_ledge_or_off_grid(ctl):
    assert warp.landing(ctl, (56.75, LEDGE[1], LEDGE[2]), 0.) is None
    assert warp.landing(ctl, (1.e5, 0., 1.e5), 0.) is None
    ctl._terrain_prepared = False
    assert warp.landing(ctl, LOWER, 0.) is None


def test_off_by_default_then_missing_reader_even_when_enabled(env, monkeypatch):
    old = env.c.position
    assert warp.request(env.c, env.s, "a", env.now)["reason"] == "disabled"
    monkeypatch.setenv("XG_FRIEND_WARP_TRIAL", "1")
    assert warp.request(env.c, env.s, "b", env.now+3)["reason"] == "no_evidence"
    assert not env.frames and env.c.social is None and env.c.position == old


@pytest.mark.parametrize("change,reason", [
    (dict(same_room=False), "room"), (dict(same_map=False), "map"),
    (dict(peer_age=2), "stale"), (dict(peer_age=-1), "stale"), (dict(peer_seated=True), "seat"),
    (dict(busy="正在跟随"), "busy"), (dict(unlocked=False), "locked"), (dict(blocked=True), "blocked"),
    (dict(distance_ok=False), "distance"), (dict(peer_xyz=(1., math.nan, 1.)), "stale")])
def test_refuse_without_changing_pose(env, change, reason):
    env.enable()
    before = (env.c.position, env.c.map_id, env.c.seed)
    assert warp.request(env.c, dict(env.s, **change), "a", env.now)["reason"] == reason
    assert not env.frames and before == (env.c.position, env.c.map_id, env.c.seed)


@pytest.mark.parametrize("change,reason", [
    (dict(abilities=[8]), "locked"), (dict(warp_blocked=True), "blocked"),
    (dict(local_warp_blocked=None), "unknown_block"), (dict(free_hands=(0, 1)), "hands"),
    (dict(account_uuid=OWNER), "old_evidence"), (dict(peer_version=99), "old_evidence"),
    (dict(distance_threshold=150), "distance"), (dict(zone_allowed=False), "area")])
def test_facts_must_be_current_and_complete(env, change, reason):
    env.enable()
    env.facts.update(change)
    assert warp.request(env.c, env.s, "a", env.now)["reason"] == reason
    assert not env.frames and env.c.social is None


def test_wait_for_landing_timeout_and_no_retry(env):
    env.enable()
    assert warp.request(env.c, dict(env.s, peer_grounded=False), "a", env.now)["pending"]
    assert warp.request(env.c, env.s, "b", env.now)["reason"] == "cooldown"
    assert warp.tick(env.c, env.s, env.now+warp.TIMEOUT)["reason"] == "timeout"
    assert warp.tick(env.c, env.s, env.now+20) is None and not env.frames


def test_no_fabricated_acceptance_and_cancel_on_identity_change(env):
    env.enable()
    env.facts.update(requires_accept=True, accepted_request="old")
    assert warp.request(env.c, env.s, "a", env.now)["reason"] == "accept"
    assert not env.frames and env.c.social is None
    assert warp.tick(env.c, dict(env.s, peer_version=99), env.now+.1)["reason"] == "changed"
    assert not env.frames


def test_actual_actor_link_then_one_rpc_and_cooldown(env):
    env.enable()
    c = env.c
    sent = []
    def observe(game):
        assert c.social["kind"] == "hold"
        actor = rp.map_long_engine.POSE_OVERRIDE["seed"]
        fields = c.tracker._actor_social_fields(actor)
        assert (fields["leader_slot"], fields["hold_state"]) == (2, 1)
        sent.append(game)
        return push(game)
    push = social_accept._send
    with patch.object(social_accept, "_send", side_effect=observe):
        result = warp.request(c, env.s, "abc", env.now)
    assert result["reason"] == "queued" and len(env.frames) == len(sent) == 1
    packet, = sent
    assert packet[:4] == bytes((2, 5, 0, 1))
    assert struct.unpack_from("<IBHB", packet, 4) == (0xF75B35F2, 0, 25, 1)
    assert len(packet) == 36
    assert struct.unpack_from("<3f", packet, 12) == pytest.approx(c._chibi_wire_position(c.position))
    assert struct.unpack_from("<3f", packet, 24) == pytest.approx((0., 0., 1.))
    assert c.linked_with(OWNER) and not c._friend_warp_pending
    assert warp.request(c, env.s, "def", env.now+5)["reason"] == "cooldown"
    assert len(env.frames) == 1


def test_claimed_enqueue_failure_rolls_back(env):
    env.enable()
    before = env.c.position
    with patch.object(social_accept, "_send", side_effect=RuntimeError("offline queue closed")):
        assert warp.request(env.c, env.s, "x", env.now)["reason"] == "invalid"
    assert env.c.social is None and env.c.position == before and not env.frames
