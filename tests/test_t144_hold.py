"""T144: reproduce probe_hold2 and real stepped, sloped and stacked surfaces.

No pytest dependency. Without numpy or the external terrain pack only the
geometry tests skip. Run as a script with --measure for the comparison table.
"""
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
for sub in ("app/escort-v31-server", "app/src", "app", "app/bot"):
    sys.path.insert(0, str(ROOT / sub))
import air_terrain
try:
    import room_pose as rp
except ModuleNotFoundError as exc:
    if exc.name != "requests":
        raise
    if __name__ == "__main__":
        print("SKIP: room_pose requires the client runtime dependency requests")
        raise SystemExit(0)
    raise unittest.SkipTest("missing client runtime dependency: requests") from None

HOME = (69.78988647460938, 217.96286010742188, -135.61891174316406)
EDGE = (57.25, 217.96247103949514, -134.25)
SEED = (ROOT / "tests/fixtures/actor_0168_candle.bin").read_bytes()
MAP = 1509719447


def make_surface(tmp):
    try:
        from skyterrain.ground import GroundSurface
    except ModuleNotFoundError as exc:
        if exc.name == "numpy":
            raise unittest.SkipTest("requires numpy for the supplied static-world mesh")
        raise
    root = os.getenv("T142_TERRAIN")
    if not root:
        root = next((p/"input/terrain" for p in ROOT.parents if (p/"input/terrain").is_dir()), None)
    if not root or not (Path(root)/"map-MainStreet.zip").exists():
        raise unittest.SkipTest("set T142_TERRAIN to the directory of the terrain packages")
    with zipfile.ZipFile(Path(root)/"map-MainStreet.zip") as pack:
        for name in pack.namelist():
            if "/static-world/" in name:
                (tmp/Path(name).name).write_bytes(pack.read(name))
    raw = GroundSurface.from_manifest(tmp/"runtime-manifest.json", map_name="MainStreet")
    return air_terrain.TerrainView(raw, (0., .5, 0.))


def attach(c, view):
    c._terrain_prepared = view is not None
    c._terrain_adapter = NS(enabled=True, terrain_ground=view.height if view else lambda *_: None,
                            _ground_surface=view.surface if view else None,
                            offset=view.offset if view else (0., .5, 0.),
                            invalidate=lambda: None, set_social_owned=lambda _: None,
                            bound_scene=NS(scene_hash=c.map_id, room_generation=c.tracker.room_generation))


def controller(tmp, view, *, start=HOME, raw=SEED, kind="hold"):
    tr = rp.RoomTracker()
    c = rp.PoseController(tmp/"pose.json", rp.anim_pose.write_origin(raw, start), tr,
                          lambda *_a, **_k: None, threading.Event())
    c.map_id, c._placement_wire_y = MAP, start[1]
    attach(c, view)
    c._reground("idle")
    tr.slots = {1: "bot", 2: "peer"}
    tr.own_uuid = "bot"
    if kind is not None:
        c.social = dict(who="peer", kind=kind, slot=2, own=1, since=time.monotonic(), hold_side=1)
    return c


def track(c, p, i=0):
    c.tracker.origins[2] = (*p, time.time()+i*.1)
    pos, *_ = c._hold_attach(c.social, time.monotonic(), c.position, 0., c.base, False)
    c.position = pos
    c._social_tick()
    return pos


def paths(v):
    x, y, z = HOME
    def walk(a, b, d, n):
        pts = []
        for i in range(n):
            xx = a+.1*i
            b = v.height(xx, d, b)
            pts.append((xx, b, d))
        return pts
    return {
        "flight": (True, [(x+i*.5, y+min(20, i*.5), z) for i in range(80)], .005),
        "unloaded": (False, [(x+i*.5, y, z) for i in range(80)], .001),
        "level": (True, [(x+i*.1, v.height(x+i*.1,z,y) or y, z) for i in range(50)], .27),
        "slope": (True, walk(49.2,218.,-135.3,26), .21),
        "stairs": (True, walk(50.5,218.,-103.5,26), .37),
        "bridge": (True, walk(89.8,220.145,-128.25,8), .01),
        "under": (True, walk(89.8,216.373,-128.25,8), .01),
        "jump": (True, [(57.25+.7*abs(i-10)/10, EDGE[1]+1.5*math.sin(i*math.pi/20), EDGE[2])
                        for i in range(21)], .4),
        "release": (True, [(88.25+i*.125, 220.145+min(3,i*.25), -128.25) for i in range(17)], .01),
    }


def measure(tmp, view, name, spec):
    prepared, points, _ = spec
    c = controller(tmp, view if prepared else None, start=HOME if name in ("flight","unloaded","level") else points[0])
    dx = dy = total = deviation = 0.
    ended = None
    for i, p in enumerate(points):
        if c.social is None:
            ended = i
            break
        q = track(c, p, i)
        dx = max(dx, math.hypot(p[0]-q[0], p[2]-q[2]))
        dy = max(dy, abs(p[1]-q[1]))
        deviation = max(deviation, abs(q[0]-p[0]+.5), abs(q[2]-p[2]))
        total = max(total, math.dist(p,q))
    if name == "release":
        c._end_social("release")
    return dict(hz=dx, dy=dy, total=total, drift=deviation, ended=ended, final=c.position)


class GroundCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name)
        cls.v = make_surface(cls.tmp)

    def setUp(self):
        self.enterContext(patch.dict(rp.map_long_engine.POSE_OVERRIDE, clear=True))
        self.enterContext(patch.object(rp, "LAST_EPOCH", None))
        self.enterContext(patch.object(rp, "CONTROL_DIR", self.tmp))

    def test_real_mesh_paths_and_release(self):
        for name, spec in paths(self.v).items():
            with self.subTest(name=name):
                got = measure(self.tmp,self.v,name,spec)
                self.assertIsNone(got["ended"])
                self.assertLessEqual(got["hz"], .500001)
                self.assertLessEqual(got["drift"], .000001)
                self.assertLessEqual(got["dy"], spec[2])
                if name == "release":
                    self.assertAlmostEqual(got["final"][0],89.75)
                    self.assertAlmostEqual(got["final"][1],220.145,delta=.01)
                    self.assertTrue(self.v.capsule_probe().standable(got["final"]))

    def test_ascent_crossing_a_floor_does_not_create_an_anchor(self):
        import stand_guard
        c = controller(self.tmp, self.v)
        points = paths(self.v)["flight"][1]
        track(c, points[0])
        before = stand_guard.last(c)
        for i, p in enumerate(points[1:41], 1):
            self.assertAlmostEqual(track(c, p, i)[1], p[1])
            self.assertEqual(stand_guard.last(c), before)

    def test_hole_display_is_not_cached_and_leaving_restores_edge(self):
        import stand_guard
        c = controller(self.tmp,self.v,start=EDGE)
        safe = stand_guard.last(c)
        for i in range(3):
            self.assertEqual(track(c, EDGE, i), (56.75, EDGE[1], EDGE[2]))
            self.assertEqual(stand_guard.last(c), safe)
        c.tracker.slots.pop(2)
        c.tracker.origins.clear()
        c._social_tick()
        self.assertIsNone(c.social)
        self.assertAlmostEqual(c.position[1], EDGE[1])
        self.assertTrue(self.v.capsule_probe().standable(c.position))

    def test_no_ground_release_deferred_until_ready(self):
        import stand_guard
        c = controller(self.tmp,None)
        p = (90.25,223.145,-128.25)
        flight = track(c,p)
        c._end_social()
        self.assertEqual(c.position,flight)
        self.assertIsNone(stand_guard.last(c))
        attach(c,self.v)
        c._last_reground = 0.
        self.assertTrue(c._reground_tick())
        self.assertAlmostEqual(c.position[1],220.145,delta=.01)
        self.assertEqual(c.position,stand_guard.last(c))

    def test_flight_rollback_retains_proof_not_flight(self):
        import stand_guard
        c = controller(self.tmp,self.v)
        prior = stand_guard.last(c)
        self.assertIsNotNone(prior)
        for i in range(1,12):
            track(c,(HOME[0]+i, HOME[1]+8., HOME[2]), i)
            self.assertEqual(stand_guard.last(c),prior)
        snap = c.snapshot_relocation()
        c.social = None
        c.position = EDGE
        attach(c,None)
        self.assertTrue(c.restore_relocation(snap))
        self.assertEqual(c.position,prior)

    def assert_wire_height(self, c, floor, rise):
        from test_stand_height143 import frame
        self.assertAlmostEqual(c.position[1], floor + .529, delta=.00003)
        self.assertAlmostEqual(c._chibi_wire_position(c.position)[1], floor + rise, delta=.00003)
        for _ in range(2):
            fields = rp.anim_pose.read(frame(c))
            for key in ("oy", "ay"):
                self.assertAlmostEqual(fields[key], floor + rise, delta=.00005, msg=key)

    def test_one_origin_delta_per_frame_and_teleport(self):
        from test_stand_height143 import TALL, SHORT, TEMPLATE, frame
        import stand_guard
        import stand_height
        self.enterContext(patch.dict(os.environ, SKY_STAND_HEIGHT="1", SKY_CHIBI_SCALE="0.36"))
        self.enterContext(patch.object(rp.arrival_snap, "enabled", return_value=False))
        x, y, z = HOME
        ground = self.v.height(x, z, y) - .5
        hand_ground = self.v.height(x-.5, z, y) - .5
        old = air_terrain.TerrainView(self.v.surface, (0., .495, 0.))
        new = air_terrain.TerrainView(self.v.surface, (0., .529, 0.))
        mask_id = next(iter(rp.social_pose.CHIBI_MASK_IDS))
        for pair, normal in ((TALL, .713), (SHORT, .227)):
            for mask in (0, mask_id):
                with self.subTest(normal=normal, mask=mask), tempfile.TemporaryDirectory() as d, \
                        patch.object(rp, "CONTROL_DIR", Path(d)):
                    rp.map_long_engine.POSE_OVERRIDE.clear()
                    stand_height.remember(Path(d), pair)
                    c = controller(Path(d), old, start=(x, ground+.495, z), kind=None)
                    self.assertEqual(c._body_origin_profile().recorded, .495)
                    c._set_outfit(dict(pair, mask={"id": mask}))
                    target = normal * (.36 if mask else 1.)
                    destination = rp.anim_pose.write_origin(TEMPLATE, (x, ground+.529, z))
                    with patch.object(rp, "LAST_EPOCH", object()), \
                            patch.object(rp.social_accept, "send_teleport") as rpc:
                        self.assertTrue(c.relocate(destination, MAP))
                        rpc.assert_called_once()
                        self.assertAlmostEqual(rpc.call_args.args[2][1], ground+target, delta=.00003)
                    self.assert_wire_height(c, ground, target)
                    attach(c, new)
                    c.tracker.body_origin[2] = .25
                    c.tracker.origins[2] = (x, ground+.25, z, time.time())
                    c.social = dict(kind="hold", who="peer", own=1, slot=2,
                                    since=time.monotonic(), hold_side=1)
                    c.heading = 0.
                    c._set_override(c.base)
                    frame(c)
                    self.assertAlmostEqual(c.position[0], x-.5)
                    self.assert_wire_height(c, hand_ground, target)
                    safe = stand_guard.last(c)
                    self.assertAlmostEqual(safe[1], hand_ground+.529, delta=.00003)
                    attach(c, None)
                    c.tracker.origins[2] = (x+1, ground+8+.25, z, time.time())
                    frame(c)
                    self.assert_wire_height(c, ground+8, target)
                    self.assertEqual(stand_guard.last(c), safe)
                    c._end_social()
                    self.assert_wire_height(c, hand_ground, target)
                    c.switch_map(rp.anim_pose.write_origin(TEMPLATE, (2., 10.529, 5.)), 1761965310)
                    self.assertIsNone(stand_guard.last(c))
                    self.assert_wire_height(c, 10., target)
                    for wear in (mask_id, 0):
                        c._set_outfit(dict(pair, mask={"id": wear}))
                        self.assert_wire_height(c, 10., normal * (.36 if wear else 1.))

    def test_carrier_anchor_unchanged_then_release_to_verified_side(self):
        import stand_guard
        from test_stand_height143 import TALL, TEMPLATE, frame
        import stand_height
        self.enterContext(patch.dict(os.environ, SKY_STAND_HEIGHT="1", SKY_CHIBI_SCALE="0.36"))
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(rp, "CONTROL_DIR", tmp))
        stand_height.remember(tmp, TALL)
        view = air_terrain.TerrainView(self.v.surface, (0., .529, 0.))
        x, z = 90.25, -128.25
        floor = view.height(x, z, 220.) - .529
        c = controller(tmp, view, start=(x, floor+.529, z), raw=TEMPLATE, kind=None)
        c._set_outfit(dict(TALL, mask={"id": next(iter(rp.social_pose.CHIBI_MASK_IDS))}))
        c.tracker.body_origin[2] = .25
        c.tracker.origins[2] = (x, floor+.25, z, time.time())
        c.social = dict(kind="carry", who="peer", own=1, slot=2, since=time.monotonic())
        c.heading = 0.
        c._set_override(c.base)
        self.assertAlmostEqual(rp.anim_pose.read(frame(c))["oy"], floor+.25, delta=.00003)
        with patch.object(rp, "LAST_EPOCH", 1), patch.object(rp.social_accept, "send_teleport") as rpc:
            c.tracker.origins[2] = (x, floor+.25, z, time.time())
            c._end_social()
            rpc.assert_called_once()
            self.assertAlmostEqual(rpc.call_args.args[2][1], c.position[1]-.529+.713*.36, delta=.00003)
        self.assertEqual(c.position, stand_guard.last(c))
        self.assertTrue(view.capsule_probe().standable(c.position))
        self.assertLess(abs(c.position[1] - (floor+.529)), .4)

    def test_no_reposition_of_candle_seat_air_or_tour(self):
        c = controller(self.tmp,self.v,kind=None)
        for action in ("candle","seat","air","tour"):
            with self.subTest(action=action):
                p = (42.25,217.19271227666985,-134.75)
                c.position = p
                c.holding = action=="candle"
                c.sitting = 0 if action=="seat" else None
                c._air_motion = NS(plan={"tour_forced":action=="tour"}) if action in ("air","tour") else None
                c.motion = c._air_motion
                c._last_reground = 0.
                before = c.motion,c.heading,c.seed,c.base
                self.assertFalse(c._reground_tick())
                self.assertEqual(p,c.position)
                self.assertEqual(before,(c.motion,c.heading,c.seed,c.base))


class NoTerrain(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(rp.map_long_engine.POSE_OVERRIDE,clear=True))
        self.enterContext(patch.object(rp, "LAST_EPOCH", None))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(rp,"CONTROL_DIR",self.tmp))

    def test_cold_spawn_corrected_once_not_a_safe_anchor(self):
        import stand_guard
        c = controller(self.tmp,None,kind=None)
        before = c.home
        with patch.object(rp.xg_paths,"corrected_spawn_y",
                          side_effect=lambda m,y: before[1]+.17 if abs(y-before[1])<.05 else y):
            c.reset("start")
            c.reset("validated_room")
        self.assertAlmostEqual(c.position[1],before[1]+.17)
        self.assertEqual(c.position,c.home)
        self.assertAlmostEqual(rp.anim_pose.read_origin(c.seed)[1], c.home[1], delta=.00002)
        self.assertIsNone(stand_guard.last(c))

    def test_no_mesh_horizontal_and_height_follow_are_exact(self):
        import stand_guard
        c = controller(self.tmp,None)
        for i in range(80):
            p = (i*.5, 218.+i*.15, -100.)
            q = track(c,p,i)
            self.assertAlmostEqual(math.dist(q,p),.50)
            self.assertEqual(q[1],p[1])
        self.assertIsNotNone(c.social)
        self.assertIsNone(stand_guard.last(c))


if __name__=="__main__":
    if "--measure" in sys.argv:
        with tempfile.TemporaryDirectory() as d, patch.object(rp,"LAST_EPOCH",None):
            tmp = Path(d)
            v = make_surface(tmp)
            data = {n:measure(tmp,v,n,spec) for n,spec in paths(v).items()}
            print(json.dumps(data))
    else:
        unittest.main()
