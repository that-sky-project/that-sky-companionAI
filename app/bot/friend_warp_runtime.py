"""T142: owner-only, room-bound local warp intent. No wire commands or position writes."""
import json
import math
import os
import time
import uuid

import stance_runtime as ipc

INTENT = "friend-warp.intent.json"
RECEIPT = "friend-warp.receipt.json"
TTL = 5.0
REPLY_TIMEOUT = 30.0


def _owner(directory):
    try:
        raw = os.getenv("OWNER_UUID") or (directory / "owner_uuid").read_text(encoding="utf8").strip()
        return str(uuid.UUID(raw))
    except (ValueError, OSError):
        return None


def _error(message):
    return {"ok": False, "message": message}


def receipt(directory, room):
    if not room:
        return None
    result = ipc.read(directory / RECEIPT)
    if room == result.get("desktop_room"):
        return {k: result.get(k) for k in ("request_id", "message", "phase", "pending")}


def submit(directory, state, *, sender=None, own=None):
    """Desktop and chat share one atomic mailbox, separate from pose.json."""
    owner = _owner(directory)
    if not owner or (sender is not None and sender != owner):
        return _error("请先设置主人，只有主人可请求同图传送。")
    run = state.get("desktop_room")
    room = state.get("room")
    if not isinstance(room, dict) or not isinstance(room.get("slots"), dict):
        return _error("小光尚未连接房间，不会换图。")
    map_id = room.get("map_id")
    if (not isinstance(run, str) or not ipc.HEX.fullmatch(run) or not state.get("desktop_account")
            or not room.get("connected") or not map_id or room.get("pending_map_id") != map_id):
        return _error("小光尚未进入稳定的房间，不会换图。")
    if sender is not None and (not own or own not in room["slots"].values() or own == owner):
        return _error("聊天账号与当前房间不一致。")
    with ipc.publish_guard(directory) as acquired:
        now = time.time()
        prev = ipc.read(directory / INTENT)
        ack = receipt(directory, run)
        age = now - prev["issued"] if type(prev.get("issued")) in (float, int) else None
        if not acquired or (prev.get("desktop_room") == run and age is not None and
                (0 <= age < 2 or (0 <= age < TTL and (not ack or ack["request_id"] != prev.get("request_id")))
                 or (0 <= age < REPLY_TIMEOUT and ack and ack["pending"]))):
            return _error("上次传送请求仍在处理，请稍后再试。")
        rid = uuid.uuid4().hex
        ipc.write(directory / INTENT, dict(request_id=rid, issued=now, desktop_room=run,
                  account=state["desktop_account"], map_id=map_id, owner=owner, own=own))
    return {"ok": True, "request_id": rid, "room": run, "message": "已提交同图传送请求，等待房间检查。"}


def enabled():
    """Until a live permission source exists, the phrases and button stay out of the way."""
    return os.environ.get("XG_FRIEND_WARP_TRIAL") == "1"


def command(text):
    if not isinstance(text, str):
        return False
    s = text.strip().lstrip("/／").strip().rstrip("！!。").strip()
    return s in ("传送到我身边", "传到我身边", "传送过来", "过来牵我", "传过来牵我",
                 "传送到我身边并牵手", "传送过来牵手", "小光过来牵我", "小光传送到我身边")


def chat(bot, sender, text, ch, directory):
    if not enabled() or not command(text):
        return False  # Ordinary hand-hold handling keeps these phrases.
    if not sender or sender != _owner(directory) or bot.dry_run or not bot.can_see(sender, ch):
        return True  # Never fall through to travel, the generic hand offer or model tools.
    if getattr(bot, "_warp_ticket", None):
        bot.send("还在等上一次传送的回复。", ch, recipient=sender)
        return True
    try:
        import desktop_actions
        state = desktop_actions.live_state()
        reply = submit(directory, state, sender=sender, own=bot.account.get("user_uuid"))
    except (OSError, ValueError, KeyError, RuntimeError):
        reply = _error("传送请求未保存。")
    if reply["ok"]:
        bot._warp_ticket = (sender, ch, state["desktop_room"], reply["request_id"], time.monotonic())
    else:
        bot.send(reply["message"], ch, recipient=sender)
    return True


def feedback(bot, directory):
    ticket = getattr(bot, "_warp_ticket", None)
    if not ticket:
        return
    sender, ch, room, rid, started = ticket
    result = receipt(directory, room)
    if _owner(directory) != sender or bot.dry_run:
        bot._warp_ticket = None
        return
    import desktop_actions
    if desktop_actions.live_state().get("desktop_room") != room:
        line = "房间或账号已变化，未确认传送。"
    elif result and result["request_id"] == rid and result["message"] and not result["pending"]:
        line = result["message"]
    elif time.monotonic() - started >= REPLY_TIMEOUT:
        line = "房间没有确认本次传送，可能已换房或超时。"
    else:
        return
    bot._warp_ticket = None
    if bot.can_see(sender, ch):
        bot.send(line, ch, recipient=sender)


def _busy(c):
    import anim_pose
    game = getattr(c, "_minigame", None)
    if game is not None:
        with game.lock:
            if game.active():
                return "还在小游戏中，请先结束掰手腕或躲猫猫。"
    try:
        tour = json.loads((c.path.parent / "tour.state.json").read_text(encoding="utf8"))
        if tour.get("active"):
            return "巡游中，请先结束巡游。"
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError):
        return "还不能确认巡游状态。"
    if (c.sitting is not None or getattr(c, "_sit_pending", None) or getattr(c, "_home_sit_pending", None)
            or isinstance(c.event, (anim_pose.GroundSitEvent, anim_pose.SitEvent))
            or (isinstance(c.event, anim_pose.GroundGetUpEvent)
                and (c.event.start is None or c.event.phase(time.monotonic())[0] != "idle"))):
        return "小光正在坐下或起身，请先站好。"
    if c._air_motion is not None or c._hop_running():
        return "小光还在空中，请等落地。"
    if c.follow is not None:
        return "小光正在跟随，请先停止跟随。"
    if c.social is not None or c._active_running():
        return "请先结束当前互动。"
    if (c._ground_sit_busy() or c.anim_lock.locked() or getattr(c, "_solo_gate", None)
            or getattr(c, "_explore_active", False) or isinstance(c.event, anim_pose.ContinuousEmoteEvent)):
        return "小光正在移动或做动作，请先停下。"


def snapshot(c, owner, now):
    import anim_pose
    t = c.tracker
    with t.lock:
        own = t._own_social_binding_locked()
        peers = [s for s, uid in t.slots.items() if owner and uid == owner and s != own]
        peer = peers[0] if len(peers) == 1 else None
        levels = getattr(getattr(t._engine, "_match", None), "level_roster_ids", ())
        same_room = own is not None and peer is not None
        same_map = same_room and c.map_id == t.confirmed_map_id and own in levels and peer in levels
        status = t.player_status.get(peer) or {}
        seen = t.position_observed.get(peer)
        xyz = t.origins.get(peer)
        yaw = t.yaws.get(peer)
        standing_at = getattr(t, "standing_observed", {}).get(peer)
        val = (status.get("value") or {}).get("social") or {}
        fresh = 0 <= now - status.get("observed_mono", -math.inf) <= 1.5
        seated = bool(val.get("seated") or val.get("animation_mode") in (1, 2, 3)) if fresh and val else None
        following = _owner_following_locked(t, peer, own, now)
        occupied = _occupied_locked(t, levels, peer, own, now) if same_map else None
        context = dict(owner=owner, map_id=c.map_id, room_generation=t.room_generation, epoch=t.epoch,
                       own_slot=own, peer_slot=peer, own_version=t._slot_versions.get(own),
                       peer_version=t._slot_versions.get(peer), same_room=same_room, same_map=same_map,
                       peer_seated=seated, position_stamp=seen, peer_age=now-seen[1] if seen else math.inf,
                       peer_yaw=anim_pose.yaw_heading(yaw) if yaw is not None else None,
                       peer_grounded=None, peer_xyz=None, unlocked=None, blocked=None, distance_ok=None,
                       occupied_hand=occupied, own_free_slot=None, peer_free_slot=None)
    # Never hold the tracker lock across controller/terrain calls.
    if same_map and xyz and seen:
        x, y, z = xyz[:3]
        y = c._peer_y_as_own(peer, y)
        context["peer_xyz"] = (x, y, z)
        if getattr(c, "seed", None) is not None and callable(getattr(c, "_chibi_wire_position", None)):
            distance = math.dist(c._chibi_wire_position(c.position), xyz[:3])
            context["distance_3d"] = distance
            # Normal and special branches have different lower bounds (10/150).
            # Only classify where both agree. Outside the general 500 m cap
            # leave unknown because an exceptional scene bypasses that test.
            if distance < 10:
                context["distance_ok"] = False
            elif 150 <= distance <= 500:
                context["distance_ok"] = True
        if (seated is False and val.get("animation_mode") == 0 and standing_at is not None
                and 0 <= now - standing_at <= 1.5 and 0 <= now - seen[1] <= 1.5):
            floor = c.terrain_ground(x, z, y)
            if floor is not None:
                context["peer_grounded"] = abs(floor - y) <= 0.20
        with t.lock:
            if (not t.ready or t.room_generation != context["room_generation"] or t.epoch != context["epoch"]
                    or t._slot_versions.get(peer) != context["peer_version"] or t.slots.get(peer) != owner
                    or t._slot_versions.get(own) != context["own_version"] or t._own_social_binding_locked() != own):
                context.update(same_room=False, same_map=False, peer_xyz=None, peer_grounded=None)
    soc, offer = c.social or {}, getattr(c, "_active_offer", None) or {}
    holding = (soc.get("kind") == "hold" and soc.get("who") == owner and soc.get("slot") == peer
               and soc.get("own") == own)
    leading = (offer.get("accepted_profile") == "hold" and offer.get("phase") == "accepted"
               and offer.get("peer_uuid") == owner and offer.get("peer_slot") == peer
               and offer.get("attachment_observed") is True)
    context.update(busy=_busy(c), peer_leads_bot=bool(context["same_map"] and holding),
                   holding_owner=bool(context["same_map"] and (holding or leading or following)))
    return context


def _occupied_locked(t, levels, peer, own, now):
    """Positive occupancy only: partial Actor streams can never prove a free hand."""
    required = {peer: 1, own: 0}
    checked = set()
    for sample in reversed(t._attachment_events):
        slot = sample["slot"]
        if slot not in levels or slot in checked:
            continue
        checked.add(slot)
        if (sample["room_generation"] != t.room_generation or sample["uuid"] != t.slots.get(slot)
                or sample["version"] != t._slot_versions.get(slot)
                or not 0 <= now-sample["observed_mono"] <= 1.5):
            continue
        v = sample.get("value") or {}
        leader = v.get("leader_slot")
        if not leader or leader not in levels:
            continue
        if ((leader in required and v.get("hold_state") == required[leader])
                or (slot in required and v.get("follower_hand") == required[slot])):
            return True
    return None


def _owner_following_locked(t, peer, own, now):
    """Read the latest saved Actor for this exact occupant; a position jump is not consent."""
    if own is None or peer is None:
        return None
    for sample in reversed(t._attachment_events):
        if sample["slot"] != peer:
            continue
        if (sample["room_generation"] != t.room_generation or sample["uuid"] != t.slots.get(peer)
                or sample["version"] != t._slot_versions.get(peer) or not 0 <= now-sample["observed_mono"] <= 1.5):
            return None
        v = sample.get("value")
        if not v:
            return None
        return v.get("leader_slot") == own and v.get("hold_state") in (0, 1)


def _observe_incoming(c, owner, now):
    """Only observe an owner's existing link. Never trigger a teleport or answer a generic movement RPC."""
    t = c.tracker
    with t.lock:
        peer = next((s for s,u in t.slots.items() if u == owner), None)
        own = t._own_social_binding_locked() if peer is not None else None
        levels = getattr(getattr(t._engine, "_match", None), "level_roster_ids", ())
        seen = t.position_observed.get(peer)
        if (not owner or not own or own == peer or c.map_id != t.confirmed_map_id
                or own not in levels or peer not in levels or not seen or not 0 <= now - seen[1] <= 1.5
                or not _owner_following_locked(t, peer, own, now)):
            c._warp_link_seen = None
            return
        link = (t.room_generation, t._slot_versions.get(peer), t._slot_versions.get(own))
    if getattr(c, "_warp_link_seen", None) != link:
        c._warp_link_seen = link
        c.log("friend_warp_peer_hold_observed", map_id=c.map_id, source="saved_actor_snapshot")


def defer_far(c, soc, here, origin):
    """One controller interval of jitter tolerance, only for an existing owner hold.
    Called *after* explicit releases, partner exit and relation timeout were checked.
    The next pose frame can see the owner return without dropping an existing relation.
    """
    t, now = c.tracker, time.monotonic()
    peer = soc.get("slot")
    owner = _owner(c.path.parent)
    if not owner or soc.get("kind") != "hold" or owner != soc.get("who") or c.social is not soc:
        return False
    with t.lock:
        own = t._own_social_binding_locked()
        levels = getattr(getattr(t._engine, "_match", None), "level_roster_ids", ())
        seen = t.position_observed.get(peer)
        if (not own or own != soc.get("own") or own == peer or c.map_id != t.confirmed_map_id
                or t.slots.get(peer) != owner or own not in levels or peer not in levels
                or not seen or not 0 <= now-seen[1] <= .75 or t.origins.get(peer) != origin):
            return False
        binding = (t.room_generation, t._slot_versions.get(peer), t._slot_versions.get(own))
    if "_warp_gap" not in soc:
        soc["_warp_gap"] = (binding, now)
        c.log("friend_warp_hold_grace", map_id=c.map_id)
    first, since = soc["_warp_gap"]
    return first == binding and 0 <= now-since < 1.0


def _save(c, room, rid, result):
    ack = dict(desktop_room=room, request_id=rid, phase=result.get("phase"),
               pending=bool(result.get("pending")), message=result["message"])
    ipc.write(c.path.parent / RECEIPT, ack)
    c.log("friend_warp_result", phase=ack["phase"], ok=result.get("ok") is True,
          reason=result.get("reason"), pending=ack["pending"])


def poll(c):
    """Called by the pose loop; one request per nonce, no sleeps, no generic pose commands."""
    try:
        directory = c.path.parent
        now = time.monotonic()
        owner = _owner(directory)
        if getattr(c.tracker, "_attachment_events", None):
            _observe_incoming(c, owner, now)
        q = ipc.read(directory / INTENT)
        rid = q.get("request_id")
        room = q.get("desktop_room")
        if getattr(c, "_friend_warp_pending", None):
            import friend_warp
            import desktop_actions
            pending = c._friend_warp_pending
            if (rid != pending["request_id"] or not desktop_actions.current(c, q)
                    or owner != q.get("owner") or q.get("account") != c._desktop_account):
                c._friend_warp_pending = None
                result = dict(_error("请求、主人、账号或房间已变化，未传送。"),
                              request_id=pending["request_id"], phase="refused")
            else:
                result = friend_warp.tick(c, snapshot(c, owner, now), now)
            if result is not None:
                if result.get("pending") and getattr(c, "_warp_wait_phase", None) == result["phase"]:
                    return
                c._warp_wait_phase = result.get("phase")
                _save(c, c._warp_request_room, result["request_id"], result)
            return
        if (not isinstance(rid, str) or not ipc.HEX.fullmatch(rid) or rid == getattr(c, "_warp_seen", None)
                or not room or c._desktop_generation() != room):
            return
        c._warp_seen = rid
        c._warp_request_room = room
        import desktop_actions
        if (not desktop_actions.current(c, q) or not owner or owner != q.get("owner") or q.get("account") != c._desktop_account
                or not c._desktop_account or q.get("map_id") != c.map_id
                or q.get("own") not in (None, c.tracker.own_uuid)
                or type(q.get("issued")) not in (float, int) or not 0 <= time.time() - q["issued"] < TTL):
            _save(c, room, rid, _error("请求已过期或主人、地图、账号已变化，不会传送。"))
            return
        import friend_warp
        result = friend_warp.request(c, snapshot(c, owner, now), rid, now)
        c._warp_wait_phase = result.get("phase")
        _save(c, room, rid, result)
    except Exception as exc:
        # A disabled or missing experimental module must never prevent ordinary pose control.
        c.log("friend_warp_error", error=type(exc).__name__)
