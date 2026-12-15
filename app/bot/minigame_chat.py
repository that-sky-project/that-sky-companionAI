"""纯本地聊天意图。小游戏不经过普通表情目录，不从玩家输入读取 slot 或分数。"""
import math
import os
from pathlib import Path
import tempfile
import time
import uuid

import minigame_settings


GAMES = {"Seek": "躲猫猫", "ArmWrestle": "掰手腕"}


def command(text):
    if not isinstance(text, str):
        return None
    s = text.strip().lstrip("/／").strip().rstrip("。！!").strip()
    joins = ("来加入", "加入", "加入我的小游戏", "来加入我的局")
    leaves = ("退出小游戏", "结束小游戏", "不玩了", "结束躲猫猫", "结束掰手腕")
    if s in joins or s in leaves:
        return {"pose": "minigame", "action": "join" if s in joins else "leave"}
    for game, names in (("Seek", ("躲猫猫", "捉迷藏")), ("ArmWrestle", ("掰手腕", "扳手腕"))):
        for name in names:
            if s in (name, "玩"+name, "来"+name, "来玩"+name, "发起"+name, "一起玩"+name):
                return {"pose": "minigame", "action": "host", "game": game}
            if s in ("加入"+name, "来加入"+name, "加入我的"+name, "我开了"+name):
                return {"pose": "minigame", "action": "join", "game": game}
    return None


def speed_intent(text):
    """只认点名掰手腕的完整短句；“快一点”也可能指走、飞或说话。"""
    if not isinstance(text, str):
        return None
    s = text.strip().lstrip("/／").strip().rstrip("。！!").strip()
    for name in ("掰手腕", "扳手腕"):
        if s.startswith(name):
            return {"慢一点":"down", "快一点":"up", "用尽全力":"max"}.get(s[len(name):].strip())
    return None


def _set_speed(intent, pose_path):
    # Read with the runner's parser so a custom hz or env-only setup remains
    # adjustable. Pick the adjacent *nominal midpoint*, not a per-tap override.
    import minigame_speed as policy
    lo, hi = policy.resolve(pose_path)
    mid = (lo + hi) / 2
    options = [(i, a, b) for i, (a,b) in enumerate(policy.LEVEL_RATES,1)]
    if intent == "up":
        level = next((row for row in options if (row[1]+row[2])/2 > mid), None)
    elif intent == "down":
        level = next((row for row in reversed(options) if (row[1]+row[2])/2 < mid), None)
    elif intent == "max":
        level = options[-1] if mid < sum(options[-1][1:])/2 else None
    else:
        raise ValueError("unknown speed intent")
    if level is None:
        return "掰手腕已经没有更慢的档位了。" if intent == "down" else "掰手腕已经没有更快的档位了。"
    number, low, high = level
    dest = Path(pose_path).with_name("minigame_speed.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".arm-speed-", delete=False) as f:
            temp = Path(f.name)
            f.write(('{"level":%d}\n' % number).encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, dest)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return f"掰手腕已调到 {number} 档，约每秒 {low:g}–{high:g} 下，下一局生效。"


def live_room(doc, own, map_id, now):
    """Chat is a different process. Treat the state file only as a fresh preflight."""
    room = doc.get("room") if isinstance(doc, dict) else None
    if not isinstance(room, dict) or room.get("connected") is not True or not own or not map_id:
        return None
    ts, slots = room.get("generated_at"), room.get("slots")
    if (type(ts) not in (int, float) or not 0 <= now-ts <= 5 or
            str(room.get("map_id")) != str(map_id) or room.get("pending_map_id") not in (None, room["map_id"]) or
            type(room.get("room_generation")) is not int or not isinstance(slots, dict) or
            list(slots.values()).count(own) != 1):
        return None
    return room


def current(doc, room):
    m = doc.get("minigame") if room else None
    if isinstance(m, dict) and isinstance(m.get("peer_uuid"), str) and m["peer_uuid"] in room["slots"].values():
        return m
    return None


def guidance(doc, own, owner, map_id, pose_path, sender=None):
    who = "同房间任何玩家" if minigame_settings.allow_others(pose_path) else "只有主人"
    note = (f"躲猫猫、掰手腕是小游戏，不是普通表情。{who}可用 /躲猫猫、/掰手腕 发起，用 /来加入 或 /我开了掰手腕 邀请你。"
            "一次只陪一人，只和发话本人玩，不代人同意、不排队。主人能随时结束或发起新局接替别人，其他人只能结束自己的局。"
            "仅主人能用“掰手腕慢一点/掰手腕快一点/掰手腕用尽全力”调下局速度，不开局。没收到局结果不要声称加入、找到或赢了。")
    room = live_room(doc, own, map_id, time.time())
    m = current(doc, room)
    if m:
        peer = m["peer_uuid"]
        label = "主人" if peer == owner else "玩家·" + peer[:4]
        if sender:
            label += "（本轮说话人）" if sender == peer else "（不是本轮说话人）"
        stage = "正准备" if m.get("stage") in ("offer", "joining", "pending") else "正在玩"
        note += f"当前对手是{label}，{stage}{GAMES.get(m.get('game'), '小游戏')}，不要用普通动作打断。"
    return note


def _limited(bot, sender, action, now):
    # Allow an immediate leave, not a host/leave/rehost loop or repeated busy replies.
    last = bot.__dict__.setdefault("_minigame_limits", {})
    key = (sender, action == "leave")
    if now < last.get(key, 0):
        return True
    if len(last) >= 128:
        for k in list(last):
            if last[k] <= now:
                del last[k]
    last[key] = now + (2 if action == "leave" else 5)
    return False


def handle(bot, sender, message, ch, owner, *, pose_path=None, read_state=None):
    adjustment = speed_intent(message)
    cmd = None if adjustment else command(message)
    if cmd is None and adjustment is None:
        return False
    if not isinstance(sender, str) or not sender or not bot.can_see(sender, ch):
        return True
    is_owner = sender == owner
    if not is_owner and (adjustment or not minigame_settings.allow_others(pose_path)):
        return True  # 不让无权指令继续落入 LLM/tool 路径。
    if adjustment:
        # Like the local App, storing a preference does not enable a game,
        # start a match, cancel movement, or write a pose.json action.
        if not bot.dry_run:
            try:
                if pose_path is None:
                    raise ValueError("missing control file")
                line = _set_speed(adjustment,pose_path)
            except (OSError, ValueError):
                line = "速度设置没能保存，原来的设置不变。"
            bot.send(line,ch,recipient=sender)
        return True
    if bot.dry_run:
        return True
    now, tick = time.time(), time.monotonic()
    own = bot.account.get("user_uuid")
    doc = read_state() if read_state else {}
    room = live_room(doc, own, bot.map_id, now)
    if sender == own:
        return True
    action = cmd["action"]
    if not (is_owner and action == "leave") and _limited(bot, sender, action, tick):
        return True
    if not is_owner and (not room or list(room["slots"].values()).count(sender) != 1):
        # 不猜人也不装没听见：说清要怎么做，由本人重发。
        bot.send("我这边还没看到你，要在同一个房间里才能一起玩哦，过几秒再喊我试试。", ch, recipient=sender)
        return True
    if os.environ.get("CLAUDEWORK_MINIGAME") != "1":
        bot.send("小游戏还没打开。", ch, recipient=sender)
        return True

    m = current(doc, room)
    # pose.json is a single mailbox, not a queue. Cover the poll interval so a
    # second visitor cannot overwrite the previous player's just-written request.
    submitted = getattr(bot, "_minigame_submitted", None)
    if (submitted and tick < submitted[0] and room and submitted[1] == room["room_generation"]
            and room["generated_at"] <= submitted[2]):
        m = submitted[3]
    peer = m.get("peer_uuid") if m else None
    if action == "leave":
        if not is_owner and peer != sender:
            bot.send("只能结束自己参与的那一局哦。", ch, recipient=sender)
            return True
        if not is_owner and m.get("id"):
            cmd["match_id"] = m["id"]
        phrase = "好，我来结束这局。"
    else:
        game = GAMES.get(m.get("game"), "小游戏") if m else None
        if peer == sender:
            bot.send(f"我已经在陪你玩{game}啦，先结束这局吧。", ch, recipient=sender)
            return True
        if peer and not is_owner:
            other = "主人" if peer == owner else "别人"
            bot.send(f"我正在和{other}玩{game}，等这局结束再来找我吧。", ch, recipient=sender)
            return True
        cmd["request_id"] = uuid.uuid4().hex
        if action == "host":
            phrase = ("我先结束和别人的这局，再" if peer else "我来试着") + "和你玩" + GAMES[cmd["game"]] + "，离我近一点哦。"
        else:
            phrase = "我先看看你的邀请，再结束上一局来陪你。" if peer else "我来看看你开的局。"
    cmd.update(sender_uuid=sender, issued_at=now, own_uuid=own)
    if room:
        cmd["room_generation"] = room["room_generation"]
    ok = bot.control(cmd, kind="minigame", action=action)
    if ok and room:
        pending = {"peer_uuid": sender, "game": cmd.get("game"), "stage": "pending", "id": cmd.get("request_id")}
        bot._minigame_submitted = (tick+2, room["room_generation"], now, pending if action != "leave" else m)
    bot.send(phrase if ok else "动作命令没有写进去，稍后再试。", ch, recipient=sender)
    return True


def result_line(event, *, own, owner, map_id, now, seen):
    """只认当前身份/地图内的新鲜结果。由调用方记 id；不由 End 的两个首字节猜赢家。"""
    if not isinstance(event, dict) or not own or own == owner:
        return None
    peer = event.get("peer_uuid", event.get("owner_uuid"))
    if not isinstance(peer, str) or not peer or peer == own:
        return None
    if event.get("own_uuid") != own or (event.get("owner_uuid") or None) != (owner or None) or not map_id:
        return None
    if str(event.get("map_id")) != str(map_id):
        return None
    eid, ts = event.get("id"), event.get("at")
    if not isinstance(eid, str) or not eid or len(eid)>256 or eid in seen:
        return None
    if type(ts) not in (int,float) or not math.isfinite(ts) or not 0 <= now-ts <= 12:
        return None
    words = {"win": "这一局我赢啦！还来吗？", "lose": "你赢啦！再来一局？",
             "interrupted": "抱歉，主人叫我啦，这局先到这里，下次再玩吧！",
             "found": "找到啦！这局真好玩。", "hidden": "这回藏住啦！", "ended": "这一局结束啦。"}
    return (eid, words[event["outcome"]]) if isinstance(event.get("outcome"),str) and event["outcome"] in words else None


def feedback(bot, doc, owner, now):
    own = bot.account.get("user_uuid")
    event = doc.get("minigame_result")
    seen = bot.__dict__.setdefault("_minigame_result_ids", [])
    entry = result_line(event, own=own, owner=owner, map_id=bot.map_id, now=now, seen=seen)
    if entry is None:
        return
    room = live_room(doc, own, bot.map_id, now)
    peer = event.get("peer_uuid", owner)
    if (not room or event.get("room_generation", room["room_generation"]) != room["room_generation"]
            or list(room["slots"].values()).count(peer) != 1):
        return
    key, line = entry
    seen.append(key)
    del seen[:-32]
    if bot.can_see(peer, "local"):
        # Local messages are audible to the room; recipient alone only tags memory.
        if peer != owner:
            name = f"玩家·{peer[:4]}" if peer == getattr(bot, "owner", None) else bot.name_of(peer)
            line = f"{name}，{line}"
        bot.send(line, "local", recipient=peer)
