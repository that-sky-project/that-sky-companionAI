"""T144: one owner-initiated, read-only relationship lookup per room-bound warp.

The caller supplies the regular business client's post method. Nothing from the
UI mailbox, missing fields or a stale slot may grant permission to teleport.
"""
from __future__ import annotations

import os
import threading
import time
import uuid

from friend_warp import BINDING

GET_FRIENDS = "/service/relationship/api/v1/get_friends"
BLOCK_FLAGS = ("blocked", "local_blocked", "they_blocked", "warp_blocked", "local_warp_blocked")
GET_ABILITIES = "/account/get_relationship_abilities"
CONFIG_TTL = 60.
CACHE_SECONDS = 5.
MIN_INTERVAL = 5.


def _uuid(value):
    if not isinstance(value, str):
        return None
    try:
        u = uuid.UUID(value)
        return str(u) if u.int else None
    except ValueError:
        return None


def _refuse(reason):
    return {"friend_error": reason}


def _abilities(values):
    if type(values) is not list:
        return None
    result = []
    for value in values:
        if isinstance(value, str) and 1 <= len(value) <= 10 and value.isascii() and value.isdecimal():
            value = int(value)
        if type(value) is not int or not 0 <= value <= 0x7fffffff:
            return None
        result.append(value)
    return tuple(result)


def relationship(reply, owner_uuid):
    """Consume one exact friend row. Never merge incomplete rows or infer permission."""
    owner = _uuid(owner_uuid)
    if not owner or not isinstance(reply, dict) or reply.get("error") or reply.get("ok") is False:
        return _refuse("friend_reply")
    data = reply.get("data", reply)
    if not isinstance(data, dict):
        return _refuse("friend_reply")
    matches = []
    for key in ("set_friends", "update_friends"):
        rows = data.get(key, [])
        if type(rows) is not list:
            return _refuse("friend_reply")
        for row in rows:
            if isinstance(row, dict) and _uuid(row.get("friend_id")) == owner:
                matches.append(row)
    if not matches:
        return _refuse("friend_missing")
    if len(matches) != 1:
        return _refuse("friend_ambiguous")
    row = matches[0]
    values = {key: row.get(key) if type(row.get(key)) is bool else None for key in BLOCK_FLAGS}
    values["abilities"] = _abilities(row.get("abilities"))
    return values


def warp_id(reply):
    """The native relationship enum is NOT the public config id."""
    if not isinstance(reply, dict) or reply.get("error") or reply.get("ok") is False:
        return None
    data = reply.get("data", reply)
    rows = data.get("relationship_defs") if isinstance(data, dict) else None
    if type(rows) is not list:
        return None
    matches = [r.get("id") for r in rows if isinstance(r, dict)
               and r.get("controller") == "player" and r.get("ability") == "warp"]
    ids = _abilities(matches)
    return ids[0] if ids and len(ids) == 1 and ids[0] > 0 else None


def fetch(post, owner_uuid, map_id):
    """No retries, no endpoint probing, no response body or exception detail in logs."""
    owner = _uuid(owner_uuid)
    if not owner or not map_id:
        return _refuse("friend_binding")
    try:
        # The level belongs in the ordinary client's scene header, not in players.
        response = post(GET_FRIENDS, {"players": [owner]}, attempts=1, timeout=4,
                        include_level_id=True, level_id=str(map_id))
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return _refuse("friend_400" if status == 400 else "friend_lookup")
    return relationship(response, owner)


class Reader:
    """Non-blocking single-flight reader; the pose tick must not wait for HTTP."""

    def __init__(self, ctl, post):
        self.ctl, self.post = ctl, post
        self.lock = threading.Lock()
        self.account = ctl.tracker.own_uuid
        self.inflight = None
        self.cache = None
        self.config = None
        self.next_config = 0.
        self.next_read = 0.

    def _binding(self, owner):
        c = self.ctl
        q = getattr(c, "_friend_warp_pending", None)
        if (not q or not q.get("request_id") or not _uuid(owner)
                or not _uuid(self.account) or self.account == owner
                or c.stop.is_set() or os.environ.get("XG_FRIEND_WARP_TRIAL") != "1"
                or time.monotonic() >= q["until"]):
            return None
        scope = dict(zip(BINDING, q["identity"]))
        if scope["owner"] != owner or c.map_id != scope["map_id"]:
            return None
        t, own, peer = c.tracker, scope["own_slot"], scope["peer_slot"]
        with t.lock:
            if (t.own_uuid != self.account or t._own_social_binding_locked() != own
                    or t.confirmed_map_id != c.map_id or t.epoch != scope["epoch"]
                    or t.room_generation != scope["room_generation"] or t.slots.get(peer) != owner
                    or t._slot_versions.get(own) != scope["own_version"]
                    or t._slot_versions.get(peer) != scope["peer_version"]
                    or not {peer, own}.issubset(t._engine._match.level_roster_ids)):
                return None
            return (q["request_id"], q["identity"], id(t._engine))

    def _config_id(self, key):
        # Controller-bound cache. Never share configuration across engine changes.
        now = time.monotonic()
        if self.config:
            engine, stamp, value = self.config
            if key[2] == engine and 0 <= now-stamp < CONFIG_TTL:
                return value
        if now < self.next_config:
            raise RuntimeError("ability_table_cooldown")
        self.next_config = now + MIN_INTERVAL
        data = self.post(GET_ABILITIES, {}, attempts=1, timeout=4,
                         include_level_id=True, level_id=str(key[1][BINDING.index("map_id")]))
        value = warp_id(data)
        if value is not None:
            self.config = key[2], time.monotonic(), value
        return value

    def _read(self, key, owner):
        result = _refuse("friend_binding")
        stamp = time.monotonic()
        try:
            if self._binding(owner) == key:
                result = fetch(self.post, owner, key[1][BINDING.index("map_id")])
                stamp = time.monotonic()
                if (all(result.get(k) is False for k in BLOCK_FLAGS)
                        and result.get("abilities") is not None and self._binding(owner) == key):
                    try:
                        result["warp_player_id"] = self._config_id(key)
                    except Exception:
                        result = _refuse("friend_config")
                if self._binding(owner) != key:
                    result = _refuse("friend_binding")
        except Exception:
            result = _refuse("friend_lookup")
        finally:
            with self.lock:
                self.cache = (key, stamp, result)
                self.inflight = None

    def __call__(self, owner_uuid):
        key = self._binding(owner_uuid)
        if key is None:
            return _refuse("friend_binding")
        now = time.monotonic()
        with self.lock:
            if self.cache and key[0] == self.cache[0][0]:
                previous, stamp, values = self.cache
                if previous != key:
                    return _refuse("friend_binding")
                if not 0 <= now-stamp <= CACHE_SECONDS:
                    return _refuse("friend_expired")
                return dict(values, **dict(zip(BINDING, key[1])), account_uuid=self.account,
                            relationship_observed_mono=stamp, observed_mono=stamp)
            if self.inflight == key:
                return {"friend_pending": True}
            if self.inflight or now < self.next_read:
                return _refuse("friend_cooldown")
            self.next_read = now + MIN_INTERVAL
            self.inflight = key
        try:
            threading.Thread(target=self._read, args=(key, owner_uuid), daemon=True,
                             name="owner-relationship").start()
        except RuntimeError:
            with self.lock:
                self.inflight = None
            return _refuse("friend_lookup")
        return {"friend_pending": True}


def install(ctl, post):
    if not callable(post):
        raise TypeError("business_post_required")
    ctl._friend_warp_evidence = Reader(ctl, post)
