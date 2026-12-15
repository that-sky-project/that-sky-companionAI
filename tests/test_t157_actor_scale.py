"""T157: decode the emitted Game3 frames, including delta frames. No live room."""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
for folder in ("app/src", "app/bot", "app", "app/escort-v31-server"):
    sys.path.insert(0, str(ROOT / folder))

import anim_pose as P
import minigame_runtime
import minigame_wire
import room_pose as R
import social_pose as S
import stand_height as H
import synth_capture
from qfsky.long0167.delta_sync import SnapshotReceiveState, accept_player_state_delta

PACK = next((p for p in (ROOT.parent / "ref/packs/data-bootstrap.zip", ROOT.parent.parent / "ref/packs/data-bootstrap.zip")
             if p.is_file()), ROOT.parent / "ref/packs/data-bootstrap.zip")
RECORDED = (ROOT / "tests/fixtures/actor_0168_candle.bin").read_bytes()
KNOWN = {"height": -.20272023660052174, "scale": .05685115757429626}
OTHER = {"height": 45 / 128, "scale": -15 / 159}
TALL = {"height": 1.828125, "scale": .03125}


def templates():
    with zipfile.ZipFile(PACK) as archive:
        return [archive.read(n) for n in archive.namelist() if n.endswith("/actor.bin")]


def tokens(body, label):
    obs = R._actor_obs(body)
    return [obs._tokens[i] for i in synth_capture._index(obs)[label + "|1"]]


def map_id(body):
    return int.from_bytes(tokens(body, "0x21dd0e8")[0].value, "little")


def appearance(body):
    group = tokens(body, "0x21df444")
    if len(group) != 66 or [(t.kind, t.extent) for t in group[-6:-4]] != [("bits", 8)] * 2:
        raise AssertionError("unexpected Actor outfit")
    return (group[-6].value, group[-5].value), int.from_bytes(tokens(body, "0x21df464")[0].value, "little")


def engines():
    # Other tests can have imported either package first. Exercise both files.
    for folder in ("app/escort-v31-server", "app"):
        path = ROOT / folder / "qfsky/map_long0167/map_long_engine.py"
        if path.resolve() == Path(R.map_long_engine.__file__).resolve():
            yield R.map_long_engine
        else:
            spec = importlib.util.spec_from_file_location("qfsky.map_long0167._t157_engine", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            yield mod


class Wire:
    """Only the connection, room lifecycle and scene are absent; run the real tick/writer."""
    def __init__(self, raw, module=None, *, restored=False):
        mod = module or R.map_long_engine
        e = self.engine = mod.MapLongEngine.__new__(mod.MapLongEngine)
        e._actor_seed, e._map, e._epoch = raw, map_id(raw), 1
        e._actor_writer = mod.SnapshotSendState(10, require_ack=True)
        e._registered_at, e._last_now = 0., 0.
        e._pending = e._last_extension = e._actor_started_at = None
        e._actor_origin, e._revision_base = (0., 4) if restored else (None, 0)
        e._closed, e._live = False, lambda: True
        e._counts = Counter()
        e._match = SimpleNamespace(self_net_player_id=1)
        e._scene = SimpleNamespace(plan=lambda now: None, close=lambda: None)
        self.rx, self.delta = SnapshotReceiveState(), False

    def tick(self):
        e = self.engine
        first = e._actor_started_at is None
        group = e.tick(e._last_now + .15)
        frames = [f.payload for f in group.frames if f.outer_type == 14 and f.payload[0] == 3]
        if len(frames) != (2 if first else 1):
            raise AssertionError("missing initial or extension Actor")
        bodies = [accept_player_state_delta(p, receive_state=self.rx).data for p in frames]
        self.delta |= any(p[4] != 0 for p in frames)
        e.commit(group, len(group.frames))
        e._actor_writer.acknowledge(self.rx.acknowledgment)
        return bodies


class ActorScale(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if PACK.exists():
            cls.raw = templates()[0]
        else:
            from test_stand_height143 import TEMPLATE
            cls.raw = TEMPLATE

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, SKY_STAND_HEIGHT="1", SKY_ACTOR_SCALE="1",
                                     SKY_CHIBI_SCALE="0.36", CLAUDEWORK_LONG="1"))
        self.enterContext(patch.object(R, "CONTROL_DIR", self.dir))
        self.enterContext(patch.object(R, "LAST_EPOCH", None))
        self.enterContext(patch.object(R.map_long_engine, "POSE_OVERRIDE", {}))
        self.enterContext(patch.object(R.map_long_engine, "OUTBOX", []))
        self.enterContext(patch("candle_flag._read_mode", return_value="off"))

    def make(self, outfit=None, raw=None):
        raw = raw or self.raw
        if outfit is not None:
            R._write_appearance_json(self.dir / "outfit.json", outfit)
        R.map_long_engine.POSE_OVERRIDE.clear()
        c = R.PoseController(self.dir / "pose.json", raw, R.RoomTracker(), Mock(), threading.Event())
        c.map_id = map_id(raw)
        c.reset("start")
        self.wire = Wire(raw)
        self.c = c
        return c

    def check(self, codes=(118, 161), count=None, *, wire=None):
        bodies = (wire or self.wire).tick()
        for body in bodies:
            got, n = appearance(body)
            self.assertEqual(got, codes)
            if count is not None:
                self.assertEqual(n, count)
        if hasattr(self, "c"):
            self.assertFalse([m for m in self.c.log.call_args_list
                              if m.args[0] in ("pose_post_error", "chibi_wire_error")])
        return bodies[-1]

    def test_both_engines_before_pose_and_cli(self):
        for module in engines():
            with self.subTest(path=module.__file__), patch.object(module, "POSE_OVERRIDE", {}):
                wire = Wire(self.raw, module)
                self.check((127, 159), wire=wire)
                self.assertIs(wire.engine._actor_seed, self.raw)
                directory = self.dir / str(len(module.__file__))
                source = H.Source(directory, None, Mock())
                module.POSE_OVERRIDE["height_source"] = source
                self.check((127, 159), 3, wire=wire)
                H.remember(directory, KNOWN)
                self.check(count=4, wire=wire)
                H.remember(directory, OTHER)
                self.check((142, 156), 5, wire=wire)
                self.check((142, 156), 5, wire=Wire(self.raw, module, restored=True))
                self.assertTrue(wire.delta)

    def test_unknown_partial_failure_then_arrival_and_same_bucket(self):
        c = self.make({"height": True, "scale": .02})
        neutral = (127, 159)
        self.check(neutral, 3)
        c._set_override(c.raw_seed)
        self.check(neutral, 3)
        c._set_outfit({"height": 1.})
        c.reset("reconnect")
        self.check(neutral, 3)
        H.remember(self.dir, KNOWN)
        c._poll()
        self.check(count=4)
        c._set_outfit(dict(KNOWN, height=-.203))
        c._poll()
        self.check(count=4)
        H.remember(self.dir, OTHER)
        c._poll()
        self.check((142, 156), 5)
        R._write_appearance_json(self.dir / "outfit.json", TALL)
        c._poll()
        self.check((205, 160), 6)
        c._poll()
        self.check((205, 160), 6)
        self.assertTrue(self.wire.delta)
        self.assertTrue(S.bootstrap_stand(c.raw_seed))
        self.assertIs(c.raw_seed, self.raw)

    def test_fetch_failure_and_late_cache(self):
        with patch.object(H, "_fetch", side_effect=OSError("offline")), \
                patch.object(R, "_control_dir_for", return_value=self.dir), \
                patch("stance_runtime.for_controller", return_value=None):
            self.c = c = R.PoseController(self.dir / "pose.json", self.raw, R.RoomTracker(), Mock(),
                                          threading.Event(), account="offline")
            c._height_source.worker.join(5)
            self.assertFalse(c._height_source.worker.is_alive())
            c.reset("start")
            self.wire = Wire(self.raw)
            self.check((127, 159), 3)
            H.remember(self.dir, KNOWN)
            c._poll()
            self.check(count=4)

    def test_same_fit_different_codes_and_single_zero(self):
        c = self.make(TALL)
        fit = c._stand_fit
        self.check((205, 160), 3)
        H.remember(self.dir, dict(TALL, height=1.86))
        c._poll()
        self.assertEqual(fit, c._stand_fit)
        self.check((206, 160), 4)
        c._set_outfit({"height": -3., "scale": -5/159})
        self.check((0, 158), 5)
        c._set_outfit({"height": -3., "scale": -5.})
        self.check((127, 159), 6)

    def test_reset_raw_fallback_reconnect_and_relocation_rollback(self):
        c = self.make(KNOWN)
        self.check(count=3)
        c.reset("validated_room", keep_pose=True)
        c._set_override(c.raw_seed)
        self.assertNotIn("seed", R.map_long_engine.POSE_OVERRIDE)
        self.check(count=3)
        c.reset("reconnect")
        self.check(count=3, wire=Wire(self.raw, restored=True))
        snap = c.snapshot_relocation()
        x, y, z = c.home
        c.terrain_ground = Mock(return_value=y)
        self.assertTrue(c.relocate(P.write_origin(self.raw, (x+4., y, z)), c.map_id, variant="other"))
        self.assertAlmostEqual(P.read_origin(self.check(count=3))[0], x+4., places=4)
        c._set_outfit(OTHER)
        self.check((142, 156), 4)
        self.assertTrue(c.restore_relocation(snap))
        self.assertAlmostEqual(P.read_origin(self.check((142, 156), 4))[0], x, places=4)

    def test_walk_fly_sit_and_animation(self):
        c = self.make(KNOWN)
        x, y, z = c.home
        c.terrain_ground = Mock(return_value=y)
        c._apply({"pose": "walk", "to": [x+20., y, z]})
        self.assertNotEqual(P.read(self.check())["vx"], 127)
        c.reset("new_room")
        goal = (x+20., y+8., z)
        plan = {"start": c.home, "goal": goal,
                "phases": [{"from": c.home, "to": goal, "phase": "cruise", "duration": 10.}]}
        c.motion = c._air_motion = R.air_motion.AirMotion(plan, started=time.monotonic()-3.)
        c._set_override(c.base)
        self.assertGreater(P.read(self.check())["oy"], y+1.)
        self.assertEqual(c._air_phase, "cruise")
        c._set_outfit(OTHER)
        self.check(count=3)
        c._air_motion.t0 -= 12.
        self.check(count=3)
        self.assertIsNone(c._air_motion)
        c._flush_chibi_outfit()
        self.check((142, 156), 4)
        c._set_outfit(KNOWN)
        c.reset("new_room")
        c.sitting, c.stand_spot = 3, c.position
        c.event = P.SitEvent(3, P.read(c.base), time.monotonic())
        c._set_override(c.base)
        seated = self.check()
        self.assertEqual(P.read(seated)["seated"], 1)
        self.assertEqual(P.read_origin(seated), c.home)
        c.reset("new_room")
        self.assertTrue(c._enter_ground_sit(1))
        self.check()
        c.reset("new_room")
        c.event = P.AnimEvent(1, P.read(c.seed), time.monotonic(), 5)
        c._set_override(c.base)
        self.assertEqual(P.read(self.check())["mode"], 7)

    def test_hand_carry_and_candle_retain_active_layers_on_update(self):
        for kind in ("hold", "carry", "candle"):
            with self.subTest(kind=kind):
                H.remember(self.dir, KNOWN)
                c = self.make(KNOWN)
                x, y, z = c.home
                c.tracker.slots = {1: "own", 2: "other"}
                c.tracker.origins[2] = (x+1., y, z, time.time())
                if kind == "candle":
                    c._apply({"pose": "candle", "target": "2"})
                else:
                    c.social = dict(kind=kind, who="other", slot=2, own=1, since=time.monotonic())
                    c._set_override(S.build(c.base, 2, kind))
                before = self.check()
                H.remember(self.dir, OTHER)
                c._poll()
                after = self.check((142, 156), R.outfit_counter_of(before)+1)
                for frame in (before, after):
                    if kind == "candle":
                        self.assertIsNotNone(R.candle_pose.describe(frame)["origin"])
                    else:
                        key = "leader_slot" if kind == "hold" else "carrier_slot"
                        self.assertEqual(c.tracker._actor_social_fields(frame)[key], 2)
                self.assertEqual(appearance(after), appearance(c.seed))
                self.assertEqual(appearance(after), appearance(c.base))

    def test_minigame_render(self):
        c = self.make(KNOWN)
        game = c._minigame = minigame_runtime.Game(c, Mock())
        game.peer = SimpleNamespace(binding=SimpleNamespace(own=1, peer=2))
        game.match = dict(game="Seek", role="host", state="offer", since=time.monotonic(),
                          clip=None, peer=game.peer)
        c._set_override(c.base)
        with patch.object(game, "_step"):  # freeze match transitions, not the Actor renderer
            fields = minigame_wire.read_actor(self.check())
            self.assertEqual((fields["game_kind"], fields["game_phase"], fields["game_open"]), (1, 1, 1))

    def test_hop_freezes_seed_and_cache_until_land(self):
        c = self.make(KNOWN)
        c._hop_active_probe = lambda: True
        pinned = c.seed
        H.remember(self.dir, OTHER)
        c._poll()
        self.check(count=3)
        c._set_outfit(OTHER)
        c._flush_chibi_outfit()
        self.assertIs(pinned, c.seed)
        self.assertIs(R.map_long_engine.POSE_OVERRIDE["seed"], pinned)
        self.check(count=3)
        c._hop_active_probe = lambda: False
        c._poll()
        c._flush_chibi_outfit()
        self.check((142, 156), 4)
        c._poll()
        self.check((142, 156), 4)
        c._hop_active_probe = lambda: True
        H.remember(self.dir, TALL)
        c._poll()
        self.check((142, 156), 4)
        c._hop_active_probe = lambda: False
        c._poll()
        self.check((205, 160), 5)

    def test_one_commit_mask_height_stance_and_delayed_voice(self):
        c = self.make(KNOWN)
        stale = c.seed
        mask = next(iter(S.CHIBI_MASK_IDS))
        H.remember(self.dir, TALL)
        R._write_appearance_json(c.path, {"pose": "outfit", "outfit": dict(TALL, mask={"id": mask})})
        c._poll()
        small = self.check((205, 160), 4)
        self.assertEqual(R.outfit_ids_of(small)["mask"], mask)
        self.assertAlmostEqual(P.read(small)["oy"], c.home[1] - .529 + .713*.36, places=5)
        R.map_long_engine.POSE_OVERRIDE["seed"] = stale
        self.check((205, 160), 4)
        c._set_outfit({"mask": {"id": 0}})
        normal = self.check((205, 160), 5)
        self.assertAlmostEqual(P.read(normal)["oy"], c.home[1] - .529 + .713, places=5)
        self.assertEqual(S.body_origin_offset(normal), .713)
        self.assertTrue(c._set_attitude(3))
        self.assertEqual(R.attitude_of(self.check((205, 160), 6)), 3)
        with patch.object(R, "_owned_voice_ids", return_value={2}), patch.object(threading, "Timer"):
            self.assertTrue(c._set_voice(2))
            self.assertEqual(R.voice_of(self.check((205, 160), 6)), 2)
            c._voice_counter_commit(c._voice_gen)
            self.assertEqual(R.voice_of(self.check((205, 160), 7)), 2)

    def test_recording_and_rollback_are_byte_identical(self):
        # Compare to the existing standing, elapsed-clock and T143 paths, not
        # to a frame with its normal game clock, counter or bones stripped.
        for raw in (RECORDED, self.raw):
            template = raw is self.raw
            with self.subTest(template=template), patch.dict(os.environ, SKY_ACTOR_SCALE="0" if template else "1"):
                R.map_long_engine.POSE_OVERRIDE.clear()
                self.assertEqual(Wire(raw).tick()[0], raw)
                c = self.make(TALL, raw)
                expected = R.with_appearance(S.stand(raw))
                self.assertEqual(c.seed, expected)
                self.assertIs(c.raw_seed, raw)
                self.assertEqual(S.bootstrap_stand(raw), template)
                bodies = self.wire.tick()
                ext = R.map_long_engine.advance_current_actor(expected, map_id=c.map_id,
                                                              elapsed_seconds=0., tick_steps=1).wire_bytes()
                self.assertEqual(bodies, [c._chibi_wire_body(b) for b in (expected, ext)])
                c._set_outfit(OTHER)
                self.assertEqual(appearance(self.wire.tick()[0]), appearance(expected))
                if template:
                    self.assertEqual(appearance(expected)[0], (0, 0))
                    self.assertEqual(c._stand_fit, H.Fit(96, 141))
                else:
                    self.assertIsNone(c._stand_fit)

    def test_non_template_with_zero_tail_is_untouched(self):
        raw = S.stand_height_frame(self.raw, H.Fit(114, 159))
        self.assertFalse(S.bootstrap_stand(raw))
        self.assertEqual(Wire(raw).tick()[0], raw)
        c = self.make(KNOWN, raw)
        initial, extension = self.wire.tick()
        self.assertEqual(initial, R.with_appearance(S.stand(raw)))
        self.assertEqual(appearance(extension), appearance(initial))
        c.switch_map(self.raw, map_id(self.raw))
        self.check(wire=Wire(self.raw))
        c.switch_map(raw, map_id(raw))
        self.check((0, 0), wire=Wire(raw))

    @unittest.skipUnless(PACK.is_file(), "external data-bootstrap.zip not present")
    def test_real_pack_every_map_initial_and_extension(self):
        actors = templates()
        self.assertEqual(len(actors), 119)
        c = self.make(KNOWN, actors[0])
        for index, raw in enumerate(actors):
            with self.subTest(index=index, level=map_id(raw)):
                self.assertTrue(S.bootstrap_stand(raw))
                self.assertEqual(appearance(raw), ((0, 0), 2))
                if index:
                    c.switch_map(raw, map_id(raw))
                wire = Wire(raw)
                self.check(count=3, wire=wire)
                self.assertIs(wire.engine._actor_seed, raw)
                self.assertIs(c.raw_seed, raw)
                self.assertEqual(S.body_origin_offset(raw), .529)
                original = tokens(raw, "0x21df444")
                dressed = tokens(c.seed, "0x21df444")
                self.assertEqual(original[:-6]+original[-4:], dressed[:-6]+dressed[-4:])


if __name__ == "__main__":
    unittest.main()
