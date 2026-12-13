"""Account height for the shared tf30/31 standing pose. No dependencies on the room or login stack."""
from dataclasses import dataclass
import json
import math
import os
import struct
from pathlib import Path
import tempfile
import threading


def enabled():
    return os.environ.get("SKY_STAND_HEIGHT", "1").strip().lower() not in {"0", "false", "no", "off"}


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
    """Quantize only for fitting, never rewrite the Actor outfit block."""
    return _encode(height, -3., 127), _encode(scale, -5., 159)


def decode_codes(h8, s8):
    """The representative values seen by a reader, not the original unrounded pair."""
    return _decode(h8, -3., 127), _decode(s8, -5., 159)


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


def _fetch(account):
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
    """One controller/account. File I/O only at bind and on the command thread."""
    def __init__(self, directory, account, log):
        self.path = Path(directory) / _CACHE
        self.account, self.log = account, log
        self.raw = self.pair = self.fit = self.stamp = None
        self.template = self.attempted = False
        self.worker = None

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
            newer = (_stamp(full) or (0,))[0] > (self.stamp or (0,))[0]
            first, second = (full, self.path) if newer else (self.path, full)
            self.pair = self.pair or _read(first) or _read(second)
            if self.pair is None and self.account:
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
            if pair is not None and _stamp(self.path) is None:
                remember(self.path.parent, dict(zip(("height", "scale"), pair)))
        except Exception:
            pass  # Never log an exception from the account layer.

    def _apply(self, pair):
        self.pair = pair
        if self.template:
            self.fit = estimate(*pair)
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
        if stamp is not None and stamp != self.stamp:
            pair = _read(self.path)
            if pair is not None:
                self.stamp = stamp
                if pair != self.pair:
                    self._apply(pair)
        return self.fit
