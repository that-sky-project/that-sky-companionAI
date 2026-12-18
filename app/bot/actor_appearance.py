"""T173: account data for shared Actors. No session material on disk or in logs."""
from bisect import bisect_right
from dataclasses import replace
import hashlib
import json
import re
import time

SLOTS = ("body", "wing", "hair", "mask", "neck", "feet", "horn", "face", "prop", "hat")
OUTFIT, COUNTER = "0x21df444|1", "0x21df464|1"
WINGS = ("0x21de144|1", "0x21de120|1", "0x21dd918|1")
THRESHOLDS = (1, 2, 5, 10, 20, 35, 55, 75, 100, 120, 150, 200, 250)
REFRESH = 600


def uint(value, limit):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value):
        value = int(value)
    if type(value) is int and 0 <= value <= limit:
        return value


def clean(outfit):
    """Whitelist wire data, never the HTTP envelope. Partial commands are not snapshots."""
    from stand_height import numbers
    if not isinstance(outfit, dict):
        return {}
    result = {}
    for slot in SLOTS:
        part = outfit.get(slot)
        if not isinstance(part, dict):
            part = {"id": part}
        fid = uint(part.get("id"), 0xffffffff)
        if fid is None:
            return {}
        row = result[slot] = {"id": fid}
        for name in ("tex", "pat", "mask"):
            n = uint(part.get(name), 3)
            if n is not None:
                row[name] = n
        dye = part.get("dye")
        if isinstance(dye, str) and len(dye) <= 63 and re.fullmatch(r"\([A-Za-z0-9_-]+,[A-Za-z0-9_-]+\)", dye):
            row["dye"] = dye
    for key, limit in (("seed", 65535), ("refreshversion", 0xffffffff), ("voice", 15), ("attitude", 14)):
        value = uint(outfit.get(key, outfit.get("refreshVersion") if key == "refreshversion" else None), limit)
        if value is not None:
            result[key] = value
    pair = numbers(outfit)
    if pair:
        result.update(height=pair[0], scale=pair[1])
    return result


def wing_counts(rows):
    # Eden._skinny counts unique collected names. Missing rows, bad flags and
    # duplicate names cannot prove either a zero count or a complete listing.
    if not isinstance(rows, list) or not 0 < len(rows) <= 675:
        return None
    names = set()
    held = 0
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            return None
        name = row["name"].strip()
        if not name or name in names or type(row.get("collected")) is not bool:
            return None
        names.add(name)
        held += row["collected"]
    return len(names), held


def wing_values(counts):
    if not isinstance(counts, (list, tuple)) or len(counts) != 2:
        return {}
    total, held = counts
    if type(total) is not int or type(held) is not int or not 2 <= held <= total <= 675:
        return {}
    # Real captures (total, held, tier): 132/132/10, 132/4/2 and 7/2/2. The
    # unequal pairs fix the order: the tier follows the second counter. The
    # shared 1/1 -> 2 sentinel is no evidence for an actual one-light account.
    return {WINGS[0]: total, WINGS[1]: held, WINGS[2]: bisect_right(THRESHOLDS, held)}


def _valid(reply):
    if not isinstance(reply, dict):
        return False
    data = reply.get("data", reply)
    return all(isinstance(row, dict) and not row.get("error") and row.get("ok") is not False
               and row.get("success") is not False and row.get("result") not in ("error", "failed", "denied", "should_sync")
               for row in (reply, data))


def fetch(account):
    import stance
    client = stance.client(account)
    try:
        reply, outfit = stance.current(client)
        outfit = clean(outfit) if _valid(reply) else {}
    except Exception:
        outfit = {}
    try:
        # Same read as eden.fetch_buff_rows, but validate the original rows:
        # dropping malformed ones would make a partial list look complete.
        reply = client.post("/account/wing_buffs/get", {}, include_level_id=False)
        counts = wing_counts(reply.get("data", reply).get("wing_buffs")) if _valid(reply) else None
    except Exception:
        counts = None
    return outfit, counts


def _read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {}


class Profile:
    """Owned by one Source. Only the pose thread commits results, never the reader."""
    def __init__(self, directory, account):
        self.path = directory / "actor_appearance.json"
        self.scope = hashlib.sha256(str(account).encode()).hexdigest() if account else None
        self.outfit = {}
        self.wings = {}
        self.counts = None
        self.revision = 0
        self.due = 0.
        self.fetched = 0.
        self.pending = None
        self.loaded = False
        self.last_counter = None

    def load(self):
        if self.loaded:
            return
        self.loaded = True
        data = _read(self.path) if self.scope else {}
        if self.scope and data.get("scope") == self.scope:
            self.outfit = clean(data.get("outfit"))
            self.wings = wing_values(data.get("counts"))
            self.counts = data.get("counts") if self.wings else None
            at = data.get("fetched")
            if self.outfit and type(at) in (int, float) and 0 < at <= time.time():
                self.fetched = at
                self.due = time.monotonic() + max(0., REFRESH - (time.time() - at))
        # Legacy wardrobe control stores the complete readback as well as the
        # list of changed slots. Never use that list to truncate a full snapshot.
        if not self.outfit:
            self.outfit = clean(_read(self.path.with_name("outfit.json")))

    def _save(self):
        if not self.scope:
            return
        from room_pose import _write_appearance_json
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            _write_appearance_json(self.path, dict(scope=self.scope, outfit=self.outfit,
                                                  counts=self.counts, fetched=self.fetched))
        except OSError:
            pass

    def local(self, outfit=None, **fields):
        # A confirmed local change supersedes any older in-flight read.
        self.revision += 1
        snapshot = clean(outfit)
        if snapshot:
            self.outfit = snapshot
        elif self.outfit:
            if outfit:
                for slot in SLOTS:
                    part = outfit.get(slot)
                    fid = uint(part.get("id") if isinstance(part, dict) else part, 0xffffffff)
                    if fid is not None:
                        self.outfit[slot]["id"] = fid
            self.outfit.update(fields)
        self._save()

    def poll(self, log):
        if self.pending is None:
            return
        revision, outfit, counts = self.pending
        self.pending = None
        if revision != self.revision:
            self.due = time.monotonic() + 120.
            return
        if outfit:
            self.outfit = outfit
        if counts is not None:
            self.counts, self.wings = counts, wing_values(counts)
        self.due = time.monotonic() + (REFRESH if outfit else 120.)
        log("actor_profile_read", outfit=bool(outfit), wings=bool(wing_values(counts)))
        if outfit or counts is not None:
            self.revision += 1
            self.fetched = time.time() if outfit else 0.
            self._save()
        return outfit

    def apply(self, body, raw):
        if not self.outfit and not self.wings:
            return body
        from room_pose import _owned_voice_ids
        voice = self.outfit.get("voice")
        if voice not in (None, 0) and voice not in _owned_voice_ids(self.path.parent):
            voice = None
        return patch(body, raw, self.outfit, self.wings, voice)


def _groups(obs):
    from synth_capture import _index
    index = _index(obs)
    return {name: tuple(obs._tokens[i] for i in index.get(name, ()))
            for name in (OUTFIT, COUNTER, *WINGS)}


def _encode(obs, updates):
    # The string length and its payload travel together, including a final NUL.
    # Unlike set_groups, this also supports different canonical string lengths.
    from synth_capture import _index
    from qfsky.long0167.actor_codec.actor_wire_0167 import reencode_actor_wire
    index = _index(obs)
    tokens = list(obs._tokens)
    bits = obs.bit_length
    for name, group in updates.items():
        if len(group) != len(index.get(name, ())):
            return obs._wire_bytes
        for i, token in zip(index[name], group):
            old = tokens[i]
            if token.kind != old.kind or (old.kind == "bits" and token.extent != old.extent):
                return obs._wire_bytes
            bits += 8 * (token.extent - old.extent)
            tokens[i] = token
    if tuple(tokens) == obs._tokens:
        return obs._wire_bytes
    changed = replace(obs, _tokens=tuple(tokens), bit_length=bits)
    return reencode_actor_wire(changed, verified_profile_sha256=obs.profile_sha256)


def patch(body, raw, outfit, wings, voice):
    from room_pose import _actor_obs
    obs = _actor_obs(body)
    groups = _groups(obs)
    values = list(groups[OUTFIT])
    if len(values) != 66:
        return body

    def put(i, v):
        if v is not None:
            t = values[i]
            if t.kind == "raw":
                v = v.to_bytes(t.extent, "little")
            values[i] = replace(t, value=v)

    defaults = _groups(_actor_obs(raw)) if (wings and len(wings) < 3) else None
    for i, slot in enumerate(SLOTS):
        if not outfit:
            break
        part = outfit[slot]
        start = 6 * i
        if not part["id"]:
            # No unsanitized zero-ID capture in this build. Restore the raw
            # default for this slot rather than retaining a previous costume.
            defaults = defaults or _groups(_actor_obs(raw))
            values[start:start+6] = defaults[OUTFIT][start:start+6]
            continue
        put(start, part["id"])
        for j, name in enumerate(("tex", "pat", "mask"), 1):
            put(start+j, part.get(name))
        if "dye" in part:
            dye = part["dye"].encode("ascii") + b"\0"
            put(start+4, len(dye))
            values[start+5] = replace(values[start+5], extent=len(dye), value=dye)
    for i, value in enumerate((voice, outfit.get("attitude"), outfit.get("refreshversion"), outfit.get("seed"))):
        put(i-4, value)
    changes = {OUTFIT: values}
    if wings:
        for name in WINGS:
            if name not in wings:  # a previous refresh may have supplied both counters
                changes[name] = defaults[name]
            elif len(groups[name]) == 1:
                changes[name] = [replace(groups[name][0], value=wings[name])]
    return _encode(obs, changes)


def reconcile(body, committed):
    """Copy only the published appearance, including the very same counter."""
    if body is committed:
        return body
    from room_pose import _actor_obs
    return _encode(_actor_obs(body), _groups(_actor_obs(committed)))
