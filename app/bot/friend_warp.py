"""Owner-initiated same-level warp trial. No trigger synthesis or level transitions.

The control mailbox conveys intent, NOT relationship/permission data.
Official relationship data alone cannot prove native FollowGraph or UI eligibility.
"""
import math
import os
import time

import stand_guard

TIMEOUT = 12.0
COOLDOWN = 15.0
FRESH = 1.5
BINDING = ("owner", "map_id", "room_generation", "epoch", "own_slot", "own_version",
           "peer_slot", "peer_version")


def _reply(reason, message, *, pending=False, ok=False):
    return dict(ok=ok, reason=reason, message=message, pending=pending,
                phase=reason if pending or ok else "refused")


def _identity(s):
    return tuple(s.get(k) for k in BINDING)


def _number(v):
    return type(v) in (int, float) and math.isfinite(v)


def _preflight(c, s):
    if s.get("same_room") is not True:
        return _reply("room", "主人不在小光当前房间，不能同图传送。")
    if s.get("same_map") is not True or s.get("map_id") != c.map_id:
        return _reply("map", "不在同一张图或地图尚未确认，不会换图。")
    if (None in _identity(s) or not s["owner"] or s["own_slot"] == s["peer_slot"]
            or any(type(s[k]) is not int or not 1 <= s[k] <= 255 for k in ("own_slot", "peer_slot"))):
        return _reply("binding", "还不能确认双方在房间里的身份。")
    age, xyz = s.get("peer_age"), s.get("peer_xyz")
    if (not _number(age) or not 0 <= age <= FRESH or not isinstance(xyz, (tuple, list))
            or len(xyz) != 3 or not all(map(_number, xyz))):
        return _reply("stale", "主人的位置还没更新，暂不传送。")
    if s.get("holding_owner"):
        return _reply("linked", "我们已经牵着手了，不再传送。")
    if s.get("busy"):
        return _reply("busy", s["busy"])
    if s.get("peer_seated") is True:
        return _reply("seat", "请主人先站起来。")
    if s.get("blocked") is True:
        return _reply("blocked", "好友关系中已屏蔽传送。")
    if s.get("unlocked") is False:
        return _reply("locked", "还没有解锁与主人的好友传送。")
    if s.get("occupied_hand"):
        return _reply("hands", "本次传送所需的手位已被占用。")
    if s.get("distance_ok") is False:
        return _reply("distance", "当前距离不满足传送条件。")


def landing(c, xyz, heading):
    """One metre to the side. Check the entire short approach, not just its ends."""
    if not _number(heading):
        return None
    terrain = stand_guard.view(c)
    if terrain is None:
        return None
    probe = terrain.capsule_probe()
    start = stand_guard.support(c, xyz, up=.20, down=.20)
    if start is None or not probe.standable(start):
        return None
    x, y, z = start
    for delta in (0, 180, -30, 30, 150, 210):
        a = math.radians(heading + delta)
        dx, dz = -math.cos(a), math.sin(a)
        prev = start
        for step in (.25, .5, .75, 1.):
            p = stand_guard.support(c, (x+step*dx, prev[1], z+step*dz), up=.16, down=.16)
            if (p is None or abs(p[1]-y) > .35 or not probe.standable(p)
                    or probe.sweep(prev, p)):
                break
            prev = p
        else:
            return prev
    return None


def _permission(c, s, now):
    """Only an in-process observer can supply facts; never trust IPC/config as proof."""
    read = getattr(c, "_friend_warp_evidence", None)
    evidence = read(s["owner"]) if callable(read) else None
    if not isinstance(evidence, dict):
        return _reply("no_evidence", "还不能确认好友传送的解锁、屏蔽和牵手状态，未传送。")
    if evidence.get("friend_pending"):
        return _reply("relationship", "正在确认好友传送权限。", pending=True)
    failed = evidence.get("friend_error")
    if failed:
        messages = {
            "friend_reply": "好友数据格式不完整。",
            "friend_missing": "好友记录中没有找到主人。",
            "friend_ambiguous": "好友记录有冲突。",
            "friend_400": "好友查询被拒绝（400），未重试。",
            "friend_lookup": "好友查询失败，未重试。",
            "friend_binding": "账号、主人或房间已变化。",
            "friend_cooldown": "好友查询尚在冷却。",
            "friend_expired": "本次好友数据已过期。",
            "friend_config": "好友传送能力表读取失败。",
        }
        return _reply(failed, messages.get(failed, "好友证据不可用。"))
    stamp = evidence.get("observed_mono")
    if "relationship_observed_mono" in evidence:
        from friend_warp_evidence import CACHE_SECONDS
        current, age_limit = time.monotonic(), CACHE_SECONDS
    else:
        current, age_limit = now, FRESH
    if (not _number(stamp) or not 0 <= current-stamp <= age_limit
            or _identity(evidence) != _identity(s)
            or not c.tracker.own_uuid or evidence.get("account_uuid") != c.tracker.own_uuid):
        return _reply("old_evidence", "好友状态已过期或账号、房间已变化。")
    flags = [evidence.get(k) for k in ("warp_blocked", "local_warp_blocked", "blocked",
                                      "local_blocked", "they_blocked")]
    if any(v is True for v in flags):
        return _reply("blocked", "好友关系中已屏蔽传送。")
    if not all(v is False for v in flags):
        return _reply("unknown_block", "还不能确认双方的传送屏蔽状态。")
    warp_id, abilities = evidence.get("warp_player_id"), evidence.get("abilities")
    if (type(warp_id) is not int or warp_id <= 0 or not isinstance(abilities, (tuple, list))
            or any(type(v) is not int for v in abilities)):
        return _reply("unknown_ability", "还不能确认传送能力配置。")
    if warp_id not in abilities:
        return _reply("locked", "还没有解锁与主人的好友传送。")
    threshold = evidence.get("distance_threshold")
    if s.get("distance_ok") is not True and (threshold not in (10, 150)
            or not threshold <= math.dist(c.position, s["peer_xyz"]) <= 500):
        return _reply("distance", "当前距离不满足传送条件或距离规则未知。")
    if evidence.get("zone_allowed") is not True or evidence.get("ui_allowed") is not True:
        return _reply("area", "当前位置或互动状态不允许传送。")
    if evidence.get("requires_accept") is True:
        if evidence.get("accepted_request") != c._friend_warp_pending["request_id"]:
            return _reply("accept", "等待主人确认牵手。", pending=True)
    elif evidence.get("requires_accept") is not False:
        return _reply("unknown_accept", "还不能确定是否需要主人确认。")
    # The only available, decoded follower template has this slot pair.
    if (evidence.get("direct_attach_allowed") is not True
            or evidence.get("free_hands") != (1, 0)
            or evidence.get("single_byte_player_id") is not True):
        return _reply("hands", "没有确认匹配的空闲手位或房间编号格式。")


def _commit(c, s, point, now):
    """Publish our follower Actor and queue the existing position RPC once. Never send accept."""
    import candle_pose
    import social_accept
    import social_pose
    own, peer = s["own_slot"], s["peer_slot"]
    base = c.base
    actor = social_pose.build(base, peer, "hold")
    fields = {k: v.value for k, v in zip(candle_pose.labels(actor), candle_pose.tokens(actor))
              if k in ("0x21df130", "0x21df140", "0x21df158", "0x21df170")}
    if fields != {"0x21df130": bytes([peer]), "0x21df140": 0, "0x21df158": 1, "0x21df170": 0}:
        return _reply("template", "本机牵手姿态与已核对的手位不一致。")
    a = math.radians(s["peer_yaw"])
    forward = (math.sin(a), 0., math.cos(a))
    wire = c._chibi_wire_position(point)
    # Check packet shape before mutating the controller.
    game = social_accept.teleport_game(s["epoch"], own, wire, forward)
    t = c.tracker
    side = 1 if (point[0]-s["peer_xyz"][0]) * -math.cos(a) + (point[2]-s["peer_xyz"][2]) * math.sin(a) >= 0 else -1
    if not c._standing_idle() or c._ground_sit_busy():
        return _reply("busy", "正在进行其他动作，本次传送已取消。")
    with t.lock:
        if (t._own_social_binding_locked() != own or t.slots.get(peer) != s["owner"]
                or t._slot_versions.get(peer) != s["peer_version"] or t._slot_versions.get(own) != s["own_version"]
                or t.epoch != s["epoch"] or t.room_generation != s["room_generation"]
                or c.map_id != t.confirmed_map_id or c.map_id != s["map_id"]
                or not {peer, own}.issubset(t._engine._match.level_roster_ids)
                or t.position_observed.get(peer) != s.get("position_stamp")
                or c.base is not base or c._ground_sit_busy() or c._air_motion is not None):
            return _reply("changed", "传送前房间、位置或互动已变化。")
        old = c.position, c.heading, c.state, getattr(c, "last_social", None)
        c.social = dict(kind="hold", who=s["owner"], slot=peer, own=own, since=now, hold_side=side)
        c.last_social = dict(kind="hold", who=s["owner"], since=now, ended=None)
        c.position, c.heading, c.hold_prev = point, s["peer_yaw"], None
        c.state = {"pose": "social", "kind": "hold", "with": s["owner"][:8]}
        try:
            c._set_override(actor)
            social_accept._send(game)
        except Exception:
            c.social = None
            c.position, c.heading, c.state, c.last_social = old
            c._set_override(base)
            raise
        stand_guard.save(c, point)
        c._terrain_last_position = point
    c.log("friend_warp_queued", map_id=c.map_id, local_follow=True, remote_verified=False)
    return _reply("queued", "已提交同图传送和牵手，尚未确认对端效果。", ok=True)


def request(c, snapshot, request_id, now):
    if not request_id or getattr(c, "_friend_warp_pending", None) or now < getattr(c, "_warp_retry", 0):
        return _reply("cooldown", "传送正在处理或冷却中，请稍后再试。")
    c._friend_warp_pending = dict(request_id=request_id, identity=_identity(snapshot), until=now+TIMEOUT)
    return tick(c, snapshot, now)


def _step(c, s, now, pending):
    if now >= pending["until"]:
        return _reply("timeout", "等待落地或牵手确认超时，未传送。")
    refusal = _preflight(c, s)
    if refusal:
        return refusal
    if _identity(s) != pending["identity"]:
        return _reply("changed", "主人或房间已变化，本次传送取消。")
    if os.environ.get("XG_FRIEND_WARP_TRIAL") != "1":
        return _reply("disabled", "同图传送试验尚未开启，未移动也未换图。")
    refusal = _permission(c, s, now)
    if refusal:
        return refusal
    if s.get("peer_grounded") is not True or s.get("peer_seated") is not False:
        return _reply("landing", "等主人站稳再传送。", pending=True)
    if stand_guard.support(c, c.position, up=.2, down=.2) is None:
        return _reply("origin", "小光尚未站稳，未传送。")
    point = landing(c, s["peer_xyz"], s["peer_yaw"])
    if point is None:
        return _reply("no_floor", "主人旁边没有可确认的同层站位，未传送。")
    # Planning is cold work; re-read the actual state after it, including consent.
    import friend_warp_runtime
    current = time.monotonic()
    fresh = friend_warp_runtime.snapshot(c, s["owner"], current)
    if (current >= pending["until"] or _identity(fresh) != pending["identity"]
            or _preflight(c, fresh) or fresh.get("peer_grounded") is not True
            or fresh.get("peer_seated") is not False or fresh.get("peer_yaw") != s.get("peer_yaw")
            or math.dist(fresh["peer_xyz"], s["peer_xyz"]) > .10
            or stand_guard.support(c, point, up=.04, down=.04) is None):
        return _reply("changed", "传送前房间、位置或互动已变化，未传送。")
    return _permission(c, fresh, current) or _commit(c, fresh, point, current)


def tick(c, snapshot, now):
    pending = getattr(c, "_friend_warp_pending", None)
    if not pending:
        return None
    try:
        reply = _step(c, snapshot, now, pending)
    except Exception as exc:
        c.log("friend_warp_error", error=type(exc).__name__)
        reply = _reply("invalid", "传送状态校验失败，已取消。")
    reply["request_id"] = pending["request_id"]
    if not reply["pending"]:
        c._friend_warp_pending = None
        c._warp_retry = now + (COOLDOWN if reply["ok"] else 2.)
    return reply
