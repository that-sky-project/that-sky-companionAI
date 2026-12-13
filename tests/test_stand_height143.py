"""T143: no network, no account services or binary captures required beyond the existing fixture."""
import json
import sys
import threading
import time
from pathlib import Path
from unittest.mock import Mock, patch

import tempfile
import os
import unittest

ROOT = Path(__file__).resolve().parents[1]
for path in ("app/escort-v31-server", "app", "app/bot", "app/src"):
    sys.path.insert(0, str(ROOT / path))

import anim_pose as P
try:
    import room_pose as R
except ModuleNotFoundError as exc:
    if exc.name != "requests":
        raise
    if __name__ == "__main__":
        print("SKIP: room_pose requires the client runtime dependency requests")
        raise SystemExit(0)
    raise unittest.SkipTest("missing client runtime dependency: requests") from None
import social_pose as S
import stand_height as H
import wardrobe

TALL = {"height": 1.828125, "scale": .03125}
SHORT = {"height": -3.0, "scale": -5/159}
FIXTURE = (ROOT / "tests/fixtures/actor_0168_candle.bin").read_bytes()


def seed():
    # Use only the layout of the reference fixture. Transcribe tf31 bootstrap
    # vectors and blank outfit tail independently of the implementation.
    values = P.pose_values(FIXTURE)
    for scope in ("current", "history"):
        for label, v in zip((*S.FEET, S.BODY), ([131, 96, 122], [122, 96, 130], [78, 149, 191])):
            values[f"{label}|{scope}|1"] = v
    return P.write_pose_fields(FIXTURE, values)


def codes(body, h, s):
    import synth_capture
    obs = R._actor_obs(body)
    ids = synth_capture._index(obs)[R.OUTFIT_GROUP]
    tail = [bytes(t.value).hex() if t.kind == "raw" else t.value for t in (obs._tokens[i] for i in ids)]
    tail[-6:] = [h, s, 0, 0, "00000000", "0000"]
    return S.set_groups(body, {R.OUTFIT_GROUP: tail})


TEMPLATE = codes(seed(), 0, 0)


def frame(c):
    override = R.map_long_engine.POSE_OVERRIDE
    raw = override.get("seed", c.raw_seed)
    return override.get("post", lambda b: b)(raw)


def check(body, feet, torso):
    pose = P.pose_values(body)
    for scope in ("current", "history"):
        assert [pose[f"{label}|{scope}|1"][1] for label in (*S.FEET, S.BODY)] == [feet, feet, torso]


class StandHeightIntegration(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp_path = Path(d.name)
        self.enterContext(patch.dict(os.environ, SKY_STAND_HEIGHT="1", SKY_CHIBI_SCALE="0.36"))
        self.enterContext(patch.object(R, "CONTROL_DIR", self.tmp_path))
        self.enterContext(patch.object(R, "LAST_EPOCH", None))
        self.enterContext(patch.object(R.map_long_engine, "POSE_OVERRIDE", {}))

    def make(self, outfit=None, raw=TEMPLATE):
        if outfit is not None:
            (self.tmp_path / "outfit.json").write_text(json.dumps(outfit), encoding="utf8")
        R.map_long_engine.POSE_OVERRIDE.clear()
        c = R.PoseController(self.tmp_path / "pose.json", raw, R.RoomTracker(), Mock(), threading.Event())
        c.reset("start")
        return c

    def test_recorded_code_errors(self):
        for h, s, left, right, torso in [
            (0, 158, 114, 114, 159), (118, 161, 97, 99, 142),
            (142, 156, 95, 97, 141), (142, 156, 96, 96, 141), (205, 160, 85, 85, 143),
        ]:
            with self.subTest(h=h, s=s, left=left, right=right, torso=torso):
                target = H.fit_codes(h, s)
                assert max(abs(target.feet - left), abs(target.feet - right)) <= 1
                assert target.feet == (left + right) / 2
                assert abs(target.torso - torso) <= 1
                assert H.estimate(*H.decode_codes(h, s)) == target

    def test_clamp_and_scale(self):
        assert H.estimate(100, 1) == H.Fit(85, 143)
        assert H.estimate(-100, -1) == H.Fit(114, 159)
        assert H.estimate(0, .15).feet < H.estimate(0, -.15).feet
        assert H.estimate(0, .15) == H.estimate(.15 * 8.3 / 3, 0)

    def test_template_ground_and_untouched_fields(self):
        for outfit, feet, torso, normal in [(TALL, 85, 143, .713), (SHORT, 114, 159, .227)]:
            with self.subTest(outfit=outfit, feet=feet, torso=torso, normal=normal):
                c = self.make(outfit, P.write_origin(TEMPLATE, (0., 20.5, 0.)))
                assert S.body_origin_offset(c.raw_seed) == .529
                assert c._body_origin_profile().normal == normal
                # The existing terrain API returns real floor + capture offset, NOT the bare floor.
                c.terrain_ground = Mock(return_value=20.529)
                assert c._reground("test")
                output = frame(c)
                check(output, feet, torso)
                assert S.body_origin_offset(output) == normal
                assert frame(c) == output
                self.assertAlmostEqual(c._chibi_wire_position(c.home)[1], 20 + normal, delta=1e-6)
                for name in ("oy", "ay"):
                    self.assertAlmostEqual(P.read(output)[name], 20 + normal, delta=2e-6)
                before, after = P.pose_values(c.seed), P.pose_values(output)
                for key, xyz in before.items():
                    assert after[key][::2] == xyz[::2]
                    if key.split("|")[0] not in (*S.FEET, S.BODY):
                        assert after[key] == xyz
                assert R.outfit_fingerprint(output) == R.outfit_fingerprint(c.seed)

    def test_unavailable_matches_old_path_logs_once(self):
        for outfit in [None, {}, {"height": 0}, {"height": True, "scale": .1},
                       {"height": 0, "scale": float("nan")}, {"height": 1, "scale": "0"}]:
            with self.subTest(outfit=outfit):
                c = self.make(outfit)
                assert frame(c) == c.seed
                c.reset("reconnect")
                assert frame(c) == c.seed
                assert [call.kwargs for call in c.log.call_args_list if call.args[0] == "stand_height"] == [{"available": 0}]

    def test_off_is_byte_identical(self):
        os.environ["SKY_STAND_HEIGHT"] = "0"
        with patch.object(H, "_fetch") as fetch:
            c = self.make(TALL)
            expected = R.with_appearance(S.stand(TEMPLATE))
            assert c.seed == frame(c) == expected
            assert "post" not in R.map_long_engine.POSE_OVERRIDE
            assert c._chibi_wire_position(c.home) == c.home
            c._set_outfit(SHORT)
            assert frame(c) == c.seed
            check(frame(c), 96, 149)
            fetch.assert_not_called()

    def test_old_capture_even_if_stature_matches(self):
        for old in (FIXTURE, codes(TEMPLATE, 142, 156), S.stand_height_frame(TEMPLATE, H.Fit(114, 159))):
            c = self.make(TALL, old)
            assert not S.bootstrap_stand(old)
            assert frame(c) == c.seed
            assert P.pose_values(frame(c)) == P.pose_values(old)
            assert c._body_origin_profile().normal == S.body_origin_offset(old)

    def test_walk_arrival_and_end_of_cached_action(self):
        c = self.make(TALL)
        c.terrain_ground = Mock(return_value=c.home[1])
        c.motion = P.Motion(c.home, (c.home[0]+10, *c.home[1:]), time.monotonic())
        c.state = {"pose": "walk"}
        c._set_override(c.base)
        moving = frame(c)
        assert P.pose_values(moving) != P.pose_values(c.seed)
        assert P.read(moving)["vx"] != 127
        c.motion.t0 -= 10
        check(frame(c), 85, 143)
        assert c.motion is None
        c.event = P.AnimEvent(1, P.read(c.seed), time.monotonic(), 5)
        c._set_override(c.base)
        active = frame(c)
        assert P.read(active)["mode"] == 7
        check(active, 96, 149)
        c.event = c._once_idle_event(c.event)
        check(frame(c), 85, 143)
        c._set_outfit(SHORT)
        check(frame(c), 114, 159)
        c._set_outfit({"height": 0.0})
        check(frame(c), 114, 159)

    def test_sitting_stand_and_social_release(self):
        c = self.make(TALL, P.write_origin(TEMPLATE, (0., 10.5, 0.)))
        c.sitting, c.stand_spot = 3, c.position
        c.event = P.SitEvent(3, P.read(c.base), time.monotonic())
        c._set_override(c.base)
        seated = frame(c)
        assert P.read(seated)["seated"] == 1
        assert P.read_origin(seated) == c.home
        c._stand()
        c.event.t0 -= 4
        check(frame(c), 85, 143)
        c.terrain_ground = Mock(return_value=10.529)
        c.tracker.slots = {1: "own", 2: "test"}
        c.tracker.origins[2] = (*c.home, time.time())
        for kind in ("hold", "carry"):
            c.social = dict(kind=kind, who="test", slot=2, own=1, since=time.monotonic())
            c._set_override(c.base)
            attached = frame(c)
            check(attached, 96, 149)
            if kind == "carry":
                assert P.read_origin(attached) == c.home
            c._end_social()
            check(frame(c), 85, 143)
            self.assertAlmostEqual(P.read(frame(c))["oy"], 10.713, delta=1e-6)

    def test_flight_and_ground_sit_do_not_receive_idle_bones(self):
        c = self.make(SHORT)
        c._air_motion = c.motion = object()
        clip = P.write_pose_fields(c.seed, {f"{S.FEET[0]}|current|1": [120, 68, 127]})
        assert P.pose_values(c._chibi_wire_body(clip)) == P.pose_values(clip)
        check(c._chibi_wire_body(c.seed), 96, 149)
        c._air_motion = c.motion = None
        assert c._enter_ground_sit(1)
        check(frame(c), 96, 149)
        c._leave_ground_sit()
        assert P.read(frame(c))["mode"] == 7  # First publication starts the clock.
        c.event.t0 -= 5
        check(frame(c), 114, 159)

    def test_chibi_swaps_no_double_scale(self):
        for mask in list(S.CHIBI_MASK_IDS):
            with self.subTest(mask=mask):
                c = self.make(TALL)
                c._set_outfit({"mask": {"id": mask}})
                out = frame(c)
                check(out, 112, 149)
                self.assertAlmostEqual(P.read(out)["oy"], c.home[1] - .529 + .713 * .36, delta=1e-6)
                self.assertAlmostEqual(P.read(out)["oy"], c._chibi_wire_position(c.home)[1], delta=1e-6)
                c._set_outfit({"mask": {"id": 0}})
                check(frame(c), 85, 143)

    def test_cache_is_local_and_live_update_requires_both_values(self):
        c = self.make()
        H.remember(self.tmp_path / "other", SHORT)
        c._poll()
        assert frame(c) == c.seed
        api = Mock()
        api.post.return_value = {"data": {"set_outfit": [{**TALL, "extra": "unused"}]}}
        w = wardrobe.Wardrobe(api, root=self.tmp_path, control_dir=self.tmp_path)
        w.current()
        w.current()
        api.post.assert_called_once()
        assert json.loads((self.tmp_path / "stand_height.json").read_text()) == TALL
        c._poll()
        check(frame(c), 85, 143)
        H.remember(self.tmp_path, {"height": -2})
        c._poll()
        check(frame(c), 85, 143)
        H.remember(self.tmp_path, SHORT)
        c._poll()
        check(frame(c), 114, 159)
        assert all(type(v) in (float, int) for a in c.log.call_args_list
                   if a.args[0] == "stand_height" for v in a.kwargs.values())

    def test_bind_fetch_once_and_no_call_for_cached_or_old(self):
        with patch.object(H, "_fetch", return_value=(TALL["height"], TALL["scale"])) as fetch:
            source = H.Source(self.tmp_path, "local", Mock())
            assert source.bind(FIXTURE) is None
            fetch.assert_not_called()
            assert source.bind(TEMPLATE) is None
            source.worker.join(5)
            assert source.poll().feet == 85
            assert source.bind(P.write_origin(TEMPLATE, (0, 2, 0))).feet == 85
            fetch.assert_called_once_with("local")
            H.remember(self.tmp_path, SHORT)
            assert H.Source(self.tmp_path, "local", Mock()).bind(TEMPLATE).feet == 114
            fetch.assert_called_once()

    def test_slow_account_read_never_blocks_entry(self):
        import threading
        gate = threading.Event()
        def slow(_account):
            gate.wait(10)
            return TALL["height"], TALL["scale"]
        with patch.object(H, "_fetch", side_effect=slow):
            source = H.Source(self.tmp_path, "local", Mock())
            try:
                assert source.bind(TEMPLATE) is None and source.worker.is_alive()
                assert source.poll() is None
            finally:
                gate.set()
            source.worker.join(5)
            assert source.poll().feet == 85

    def test_switch_map_and_reconnect(self):
        c = self.make(TALL)
        c.switch_map(P.write_origin(TEMPLATE, (0, 3, 0)), "100")
        check(frame(c), 85, 143)
        c.reset("reconnect")
        check(frame(c), 85, 143)
        c.switch_map(FIXTURE, "200")
        assert frame(c) == c.seed
        c.switch_map(TEMPLATE, "300")
        check(frame(c), 85, 143)

    def test_hop_pins_height_until_release_and_restart(self):
        H.remember(self.tmp_path, TALL)
        c = self.make()
        c._hop_active_probe = lambda: True
        c._set_outfit(SHORT)
        assert c._stand_fit.feet == 85
        c._hop_active_probe = lambda: False
        c._flush_chibi_outfit()
        check(frame(c), 114, 159)
        check(frame(self.make()), 114, 159)

    def test_failure_log_has_no_identity_and_fetch_is_not_retried(self):
        log = Mock()
        with patch.object(H, "_fetch", side_effect=RuntimeError("private")) as fetch:
            source = H.Source(self.tmp_path, "local", log)
            assert source.bind(TEMPLATE) is None
            assert source.bind(P.write_origin(TEMPLATE, (0, 2, 0))) is None
            fetch.assert_called_once()
            log.assert_called_once_with("stand_height", available=0)

    def test_cached_full_outfit_no_fetch(self):
        (self.tmp_path / "outfit.json").write_text(json.dumps(SHORT), encoding="utf8")
        with patch.object(H, "_fetch") as fetch:
            source = H.Source(self.tmp_path, "local", Mock())
            assert source.bind(TEMPLATE).feet == 114
            fetch.assert_not_called()

    def test_no_peer_fallback_or_stacked_rise(self):
        c = self.make(TALL)
        c._fresh_peer_y = lambda: c.home[1] + 1.5
        c.terrain_ground = Mock(return_value=None)
        assert not c._reground("test", allow_player_fallback=True)
        assert c.home == P.read_origin(TEMPLATE)
        for i in range(3):
            self.assertAlmostEqual(P.read_origin(frame(c))[1], c.home[1] + .184, delta=1e-6)

    def test_uses_current_appearance_not_stale_command(self):
        path = self.tmp_path / "pose.json"
        path.write_text(json.dumps({"pose": "outfit", "outfit": SHORT}), encoding="utf8")
        c = self.make(TALL)
        c._stance_boot_ns = path.stat().st_mtime_ns + 1
        c._poll()
        check(frame(c), 85, 143)


if __name__ == "__main__":
    unittest.main()
