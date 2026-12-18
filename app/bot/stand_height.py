"""Account height for the shared tf30/31 standing pose. No dependencies on the room or login stack."""
from dataclasses import dataclass
import json
import math
import os
import struct
from pathlib import Path
import tempfile
import threading
import time

import actor_appearance


def enabled():
    return os.environ.get("SKY_STAND_HEIGHT", "1").strip().lower() not in {"0", "false", "no", "off"}


def actor_scale_enabled():
    # SKY_STAND_HEIGHT=0 still disables the entire account-height reader.
    return enabled() and os.environ.get("SKY_ACTOR_SCALE", "1").strip().lower() not in {"0", "false", "no", "off"}


def numbers(outfit):
    if not isinstance(outfit, dict):
        return None
    values = outfit.get("height"), outfit.get("scale")
    if not all(type(v) in (int, float) for v in values):
        return None
    try:
        h, s = map(float, values)
        if math.isfinite(3 * h + 8.3 * s):
            return h, s
    except OverflowError:
        pass
    return None


# Only four distinct original captures. Equal weight per height, not per frame.
# The second torso is the midpoint of 140..142, NOT the transplanted 150.
_ANCHORS = ((0, 158, 114, 159), (118, 161, 98, 141),
            (142, 156, 96, 141), (205, 160, 85, 143))


# 0.16.9: outfit serializer 0x1fbdef0 -> 0x32ffbc4, 8-bit split at
# zero. Each side of zero has its own width; zero is NOT the midpoint.
_F32 = struct.Struct("<f")


def _float32(x):
    return _F32.unpack(_F32.pack(x))[0]


def _encode(x, low, zero):
    if not math.isfinite(x):
        raise ValueError("nonfinite_height")
    x = _float32(min(3., max(low, x)))
    if x < 0:
        t = _float32(_float32(x - low) / -low)
        return int(_float32(t * zero + .5))
    t = _float32(x / 3.)
    return int(_float32(t * (255 - zero) + (zero + .5)))


def _decode(code, low, zero):
    if type(code) is not int or not 0 <= code <= 255:
        raise ValueError("height_byte")
    if code <= zero:
        return _float32(_float32((-low * code) / zero) + low)
    return _float32(3. * (code - zero) / (255 - zero))


def encode_codes(height, scale):
    """One native quantizer for both T143 fitting and the outgoing template copy."""
    return _encode(height, -3., 127), _encode(scale, -5., 159)


def decode_codes(h8, s8):
    """The representative values seen by a reader, not the original unrounded pair."""
    return _decode(h8, -3., 127), _decode(s8, -5., 159)


_NEUTRAL = encode_codes(0., 0.)
_OUTFIT = "0x21df444|1"
_COUNTER = "0x21df464|1"


def _fields(body):
    import anim_pose
    import synth_capture
    obs = synth_capture.inspect_actor_wire(body, verified_profile_sha256=anim_pose.SHA,
                                          check_zero_padding=False)
    index = synth_capture._index(obs)
    ids, counter = index.get(_OUTFIT, ()), index.get(_COUNTER, ())
    if len(ids) != 66 or len(counter) != 1:
        return None
    h, s, voice = (obs._tokens[i] for i in ids[-6:-3])
    n = obs._tokens[counter[0]]
    if ((h.kind, h.extent) != ("bits", 8) or (s.kind, s.extent) != ("bits", 8)
            or (n.kind, n.extent) != ("raw", 4)):
        return None
    return (h.value, s.value), bytes(n.value), voice.value, obs._tokens, ids


def patch_actor(body, codes, receipt=None):
    """Apply a raw-seed decision to a working copy, never classify an animated frame.

    A stale frame may need the matching counter as well. Do not import unrelated
    slots from the standing body (in particular, voice has a delayed commit).
    """
    if codes is None:
        return body
    fields = _fields(body)
    if fields is None:
        return body
    current, counter, voice, tokens, ids = fields
    groups = {}
    if current != codes:
        values = [bytes(t.value).hex() if t.kind == "raw" else t.value for t in (tokens[i] for i in ids)]
        values[-6:-4] = codes
        groups[_OUTFIT] = values
    if receipt is not None and counter != receipt[0] and (current != codes or voice == receipt[1]):
        groups[_COUNTER] = [receipt[0].hex()]
    if not groups:
        return body
    import social_pose
    return social_pose.set_groups(body, groups)


def direct_seed(engine, source=None):
    """No pose override yet. Keep the verified engine input and idle binding intact."""
    raw = engine._actor_seed
    if not actor_scale_enabled():
        return raw
    cached = getattr(engine, "_height_seed", None)
    if not cached or cached[0] is not raw or cached[1] is not source:
        import social_pose
        template = social_pose.bootstrap_stand(raw)
        engine._height_seed = cached = (raw, source, template, None, raw)
    if not cached[2]:
        return raw
    codes = _NEUTRAL
    if source is not None:  # long_runner without --control, still scoped to its account
        source.bind(raw)
        source.poll()
        codes = source.codes
    key = (codes, source.profile.revision if source and source.profile else None)
    if key != cached[3]:
        body = patch_actor(raw, codes)
        if source is not None:
            body = source.count(source.dress(body))
        engine._height_seed = cached = (raw, source, True, key, body)
    return cached[4]


def _score(h8, s8):
    # Empirical stature index from parse_height, not native bone dimensions.
    height, scale = decode_codes(h8, s8)
    return 3 * height + 8.3 * scale


@dataclass(frozen=True)
class Fit:
    feet: int
    torso: int

    def profile(self, base, scale):
        import social_pose
        normal = social_pose.origin_for_feet(self.feet)
        # The terrain worker, route checkpoints and home stay in capture coordinates.
        return social_pose.BodyOriginProfile(base.recorded, normal, normal * scale)


def fit_codes(h8, s8):
    return _interpolate(_score(h8, s8))


def _interpolate(x):
    for a, b in zip(_ANCHORS, _ANCHORS[1:]):
        left, right = _score(*a[:2]), _score(*b[:2])
        if x <= right:
            t = max(0., (x - left) / (right - left))
            return Fit(*(round(a[i] + (b[i] - a[i]) * t) for i in (2, 3)))
    return Fit(*_ANCHORS[-1][2:])


def estimate(height, scale):
    return fit_codes(*encode_codes(height, scale))


_CACHE = "stand_height.json"


def remember(directory, outfit):
    """Share only a complete numeric pair across the wardrobe/pose processes."""
    pair = numbers(outfit)
    if not enabled() or pair is None:
        return
    path = Path(directory) / _CACHE
    tmp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".height-", delete=False) as stream:
            tmp = Path(stream.name)
            json.dump(dict(zip(("height", "scale"), pair)), stream, allow_nan=False)
        tmp.replace(path)
    except OSError:
        # An optional cache must not make a wardrobe transaction fail.
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def _fetch(account, *, full=False):
    if full:
        return actor_appearance.fetch(account)
    import stance
    _, outfit = stance.current(stance.client(account))
    return numbers(outfit)


def _stamp(path):
    try:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size, stat.st_ino
    except OSError:
        return None


def _read(path):
    try:
        return numbers(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


class Source:
    """One account. The controller reads files at bind/poll, never during rendering."""
    def __init__(self, directory, account, log, *, full=False):
        self.path = Path(directory) / _CACHE
        self.account, self.log = account, log
        self.raw = self.pair = self.fit = self.stamp = None
        self.template = self.attempted = False
        self.worker = None
        self.actor_scale = actor_scale_enabled()
        self.full_stamp = self._published = None
        self.profile = actor_appearance.Profile(self.path.parent, account) if full and self.actor_scale else None

    @property
    def active_profile(self):
        return self.profile if self.template else None

    def dress(self, body):
        return self.profile.apply(body, self.raw) if self.active_profile else body

    def count(self, body):
        from room_pose import set_outfit_counter
        return set_outfit_counter(body, directory=self.path.parent, profile=self.active_profile)

    def _refresh(self):
        profile = self.active_profile
        if (not profile or not self.account or time.monotonic() < profile.due
                or profile.pending is not None or (self.worker and self.worker.is_alive())):
            return
        profile.due = time.monotonic() + 120.
        self.worker = threading.Thread(target=self._read_profile, args=(profile.revision,),
                                       name="actor-profile", daemon=True)
        self.worker.start()

    def _read_profile(self, revision):
        try:
            outfit, counts = _fetch(self.account, full=True)
        except Exception:
            outfit, counts = {}, None
        self.profile.pending = revision, outfit, counts

    def reconcile(self, body, committed):
        # A single immutable seed is authoritative, even if the command thread
        # has observed a new pair but not yet published its matching counter.
        if not self.actor_scale or not self.template or body is committed:
            return body
        if self.profile and (self.profile.outfit or self.profile.wings):
            return actor_appearance.reconcile(body, committed)
        cached = self._published
        if cached is None or cached[0] is not committed:
            fields = _fields(committed)
            if fields is None or fields[0] == (0, 0):
                return body
            self._published = cached = (committed, fields[0], fields[1:3])
        return patch_actor(body, cached[1], cached[2])

    @property
    def codes(self):
        if not self.template or not self.actor_scale:
            return None
        codes = encode_codes(*self.pair) if self.pair is not None else _NEUTRAL
        # Both minima together are the bootstrap sentinel. A single zero is valid.
        return _NEUTRAL if codes == (0, 0) else codes

    def bind(self, raw):
        if raw is not self.raw:
            import social_pose
            self.raw = raw
            self.template = social_pose.bootstrap_stand(raw)
            self.fit = None
        if self.template and not self.attempted:
            self.attempted = True
            full = self.path.with_name("outfit.json")
            self.stamp = _stamp(self.path)
            self.full_stamp = _stamp(full)
            newer = (self.full_stamp or (0,))[0] > (self.stamp or (0,))[0]
            first, second = (full, self.path) if newer else (self.path, full)
            self.pair = self.pair or _read(first) or _read(second)
            if self.profile:
                self.profile.load()
                self.pair = self.pair or numbers(self.profile.outfit)
                self._refresh()
            elif self.pair is None and self.account:
                # The account read can retry for over a minute. Never hold up room
                # entry: poll() picks the cache file up once it has been written.
                self.worker = threading.Thread(target=self._load, args=(self.account,),
                                               name="stand-height", daemon=True)
                self.worker.start()
            if self.pair is None:
                self.log("stand_height", available=0)
        if self.template and self.pair is not None and self.fit is None:
            self._apply(self.pair)
        return self.fit

    def _load(self, account):
        try:
            pair = _fetch(account)
            if pair is not None and (_stamp(self.path) is None or
                                     (self.actor_scale and self.pair is None and _read(self.path) is None)):
                remember(self.path.parent, dict(zip(("height", "scale"), pair)))
        except Exception:
            pass  # Never log an exception from the account layer.

    def _apply(self, pair):
        self.pair = pair
        if self.template:
            self.fit = fit_codes(*self.codes) if self.actor_scale else estimate(*pair)
            self.log("stand_height", available=1, height=pair[0], scale=pair[1],
                     feet=self.fit.feet, torso=self.fit.torso)

    def changes(self, outfit):
        pair = numbers(outfit)
        return self.template and pair is not None and pair != self.pair

    def observe(self, outfit):
        pair = numbers(outfit)
        if pair is not None and pair != self.pair:
            if self.template:
                remember(self.path.parent, outfit)
            self._apply(pair)
        return self.fit

    def poll(self):
        stamp = _stamp(self.path)
        full = self.path.with_name("outfit.json")
        full_stamp = _stamp(full) if self.actor_scale else self.full_stamp
        changed = stamp is not None and stamp != self.stamp
        full_changed = full_stamp is not None and full_stamp != self.full_stamp
        if changed or full_changed:
            pair = _read(self.path) if changed else None
            if full_changed and (pair is None or full_stamp[0] > stamp[0]):
                pair = _read(full) or pair
            if pair is not None:
                self.stamp, self.full_stamp = stamp, full_stamp
                if pair != self.pair:
                    self._apply(pair)
        if self.active_profile:
            outfit = self.profile.poll(self.log)
            if outfit:
                self.observe(outfit)
            self._refresh()
        return self.fit
