"""T142. Use the shipped runtime manifest, not a synthetic plane or a live engine."""
from pathlib import Path
import json
import os
import sys
import threading
import time
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

try:
    import pytest
except ModuleNotFoundError as exc:
    if exc.name != "pytest":
        raise
    import unittest
    if __name__ == "__main__":
        print("SKIP: optional pytest suite (pytest not installed)")
        raise SystemExit(0)
    raise unittest.SkipTest("optional pytest suite (pytest not installed)") from None

APP = Path(__file__).resolve().parents[1] / "app"
for path in ("escort-v31-server", "src", "", "bot"):
    sys.path.insert(0, str(APP / path))
import air_terrain
import room_pose as rp
import stand_guard
from skyterrain.ground import GroundSurface

HOME = (69.78988647460938, 217.96286010742188, -135.61891174316406)
LEDGE = (57.25, 217.96247103949514, -134.25)
EMBED = (42.25, 217.19271227666985, -134.75)
LOWER = (89.25, 216.3730151366841, -128.25)
UPPER = (89.25, 220.14539808269976, -128.25)


def mesh(name, tmp):
    root = os.getenv("T142_TERRAIN")
    if not root:
        root = next((d/"input"/"terrain" for d in APP.parents if (d/"input"/"terrain").is_dir()), None)
    if not root:
        pytest.skip("set T142_TERRAIN to the directory of 0.16.9 map-*.zip")
    with zipfile.ZipFile(Path(root) / f"map-{name}.zip") as z:
        for entry in z.namelist():
            if "/static-world/" in entry:
                (tmp / Path(entry).name).write_bytes(z.read(entry))
    surface = GroundSurface.from_manifest(tmp / "runtime-manifest.json", map_name=name)
    return air_terrain.TerrainView(surface, (0., .5, 0.))


@pytest.fixture(scope="module")
def terrain(tmp_path_factory):
    return mesh("MainStreet", tmp_path_factory.mktemp("MainStreet"))


@pytest.fixture
def ctl(terrain, tmp_path):
    seed = (APP.parent / "tests/fixtures/actor_0168_candle.bin").read_bytes()
    seed = rp.anim_pose.write_origin(seed, HOME)
    tr = rp.RoomTracker()
    with patch.dict(rp.map_long_engine.POSE_OVERRIDE, clear=True), patch.object(rp, "LAST_EPOCH", None):
        c = rp.PoseController(tmp_path/"pose.json", seed, tr, lambda *a, **k: None, threading.Event())
        c.map_id = 1509719447
        c._placement_wire_y = HOME[1]
        c._terrain_prepared = True
        c._terrain_adapter = SimpleNamespace(
            enabled=True, terrain_ground=terrain.height, _ground_surface=terrain.surface,
            offset=terrain.offset, invalidate=lambda: None,
            bound_scene=SimpleNamespace(scene_hash=c.map_id, room_generation=tr.room_generation))
        c._reground("idle")
        yield c


def link(c, kind="hold"):
    c.tracker.slots = {1: "bot", 2: "peer"}
    c.tracker.origins[2] = (*LEDGE, time.time())
    c.social = dict(who="peer", kind=kind, slot=2, own=1, since=time.monotonic(), hold_side=1)


def tick(c):
    c._last_reground = 0.
    return c._reground_tick()


def test_edge_real_ray_then_owner_leaves(ctl, terrain):
    c = ctl
    home = c.home
    c.position = LEDGE
    tick(c)
    link(c)
    assert terrain.height(56.75, -134.25, LEDGE[1]) == pytest.approx(208.088196)
    c._hold_attach(c.social, time.monotonic(), c.position, 0., c.base, False)
    assert abs(c.position[1]-LEDGE[1]) < .4
    c.tracker.origins.clear()
    c.tracker.slots.clear()
    c._social_tick()
    tick(c)
    assert c.social is None and c.home == home
    assert c.position[1] == pytest.approx(LEDGE[1], abs=.05)
    assert terrain.capsule_probe().standable(c.position)
    assert c.position == c._terrain_last_position


def test_off_home_buried_capsule_recovers_without_moving_home(ctl, terrain):
    c = ctl
    home, seed = c.home, c.seed
    c.position = EMBED
    assert not terrain.capsule_probe().standable(c.position)
    assert tick(c)
    assert c.position[1] == pytest.approx(217.614571)
    assert terrain.capsule_probe().standable(c.position)
    assert (c.home, c.seed) == (home, seed)
    assert not tick(c)


def test_standing_getup_tail_can_recover_above_a_distant_basement(ctl, terrain):
    event = ctl.event = object.__new__(rp.anim_pose.GroundGetUpEvent)
    event.start, event.t0, event.seconds = 7, time.monotonic()-5, 1.2
    ctl.position = (HOME[0], 214., HOME[2])
    assert tick(ctl)
    assert ctl.position[1] == pytest.approx(217.965466)
    assert terrain.capsule_probe().standable(ctl.position)


def test_below_lowest_triangle_upward_search(ctl, terrain):
    ctl.position = (92.25, 203., -109.75)
    assert ctl.terrain_ground(92.25, -109.75, 203.) is None
    assert tick(ctl)
    assert ctl.position[1] == pytest.approx(208.088196)
    assert terrain.capsule_probe().standable(ctl.position)


@pytest.mark.parametrize("p", [LOWER, UPPER])
def test_real_multilayer_preserves_actual_stand_even_near_home(ctl, terrain, p):
    ctl.home = LOWER if p == UPPER else UPPER
    ctl.position = p
    assert terrain.capsule_probe().standable(p)
    assert not tick(ctl)
    assert ctl.position == p
    assert stand_guard.last(ctl) == p


@pytest.mark.parametrize("why", ["unprepared", "outside", "wrong_map", "stale_room", "no_mesh"])
def test_without_evidence_keep_last_confirmed(ctl, why):
    c = ctl
    c.position = LEDGE
    tick(c)
    if why == "unprepared":
        c._terrain_prepared = False
    if why == "wrong_map":
        c._terrain_adapter.bound_scene.scene_hash = 1761965310
    if why == "stale_room":
        c._terrain_adapter.bound_scene.room_generation += 1
    if why == "no_mesh":
        c._terrain_adapter._ground_surface = None
    c.position = (1.e5, -22., 1.e5) if why == "outside" else LOWER
    c._fresh_peer_y = lambda: -22.
    tick(c)
    assert c.position == LEDGE


def test_owner_jump_updates_existing_hold_without_warp_request(ctl):
    link(ctl)
    old = ctl.position
    ctl.tracker.origins[2] = (LOWER[0], LOWER[1], LOWER[2]+50, time.time())
    with patch.object(rp.social_accept, "send_teleport") as send:
        ctl._hold_attach(ctl.social, time.monotonic(), old, 0., ctl.base, False)
        send.assert_not_called()
    assert ctl.social and ctl.position[0] == LOWER[0] - .5 and ctl.position[2] == LOWER[2]+50
    assert stand_guard.last(ctl) == old


def test_carry_detach_with_no_mesh_never_sends_a_guessed_height(ctl):
    ctl.position = LOWER
    tick(ctl)
    link(ctl, "carry")
    ctl.position = (56., -33., -150.)
    ctl._terrain_prepared = False
    ctl.tracker.slots.clear()
    with patch.object(rp, "LAST_EPOCH", 1), patch.object(rp.social_accept, "send_teleport") as send:
        ctl._social_tick()
        send.assert_not_called()
    assert ctl.position == LOWER


def test_hold_without_mesh_displays_leader_y_but_cannot_save_it(ctl):
    ctl.position = LOWER
    tick(ctl)
    link(ctl)
    ctl._terrain_prepared = False
    ctl.tracker.origins[2] = (12., -10., -33., time.time())
    ctl._hold_attach(ctl.social, time.monotonic(), ctl.position, 0., ctl.base, False)
    assert ctl.position == (11.5, -10., -33.)
    assert stand_guard.last(ctl) == LOWER
    ctl._end_social()
    assert ctl.position == LOWER


@pytest.mark.parametrize("state", ["seat", "ground_sit", "getup", "air", "hold", "carry", "prop"])
def test_no_interference(ctl, state):
    if state == "seat":
        ctl.sitting = 0
    if state == "ground_sit":
        ctl.state = {"pose": "ground_sit"}
    if state == "getup":
        ctl.state = {"phase": "ground_getup"}
    if state == "air":
        ctl._air_motion = object()
    if state in ("hold", "carry"):
        link(ctl, state)
    if state == "prop":
        ctl._prop_seat_state = {"rendered_upright": False}
    ctl.position = EMBED
    before = (ctl.home, ctl.seed, ctl.social)
    assert not tick(ctl)
    assert ctl.position == EMBED and before == (ctl.home, ctl.seed, ctl.social)


def test_rollback_rechecks_height_and_ignores_other_rooms(ctl):
    ctl.position = EMBED
    snapshot = ctl.snapshot_relocation()
    ctl.position = UPPER
    assert ctl.restore_relocation(snapshot)
    assert ctl.position[1] == pytest.approx(217.614571)
    assert not ctl.restore_relocation(dict(snapshot, map_id=1761965310))
    assert not ctl.restore_relocation(dict(snapshot, room_generation=-4))
    assert ctl.position[1] == pytest.approx(217.614571)


def test_rollback_before_reload_keeps_old_safe_point(ctl):
    ctl.position = LOWER
    tick(ctl)
    snapshot = ctl.snapshot_relocation()
    snapshot["position"] = EMBED
    ctl._terrain_prepared = False
    ctl.position = UPPER
    assert ctl.restore_relocation(snapshot)
    assert ctl.position == LOWER


def test_relocate_rejects_hole_or_cross_map_without_switch(ctl):
    old = (ctl.map_id, ctl.seed, ctl.position)
    hole = rp.anim_pose.write_origin(ctl.seed, (56.75, LEDGE[1], LEDGE[2]))
    assert not ctl.relocate(hole, ctl.map_id)
    assert not ctl.relocate(ctl.seed, 1761965310)
    assert old == (ctl.map_id, ctl.seed, ctl.position)


def test_relocate_prefers_wire_to_wrong_layer_and_rolls_back(ctl):
    start = ctl.position
    snap = ctl.snapshot_relocation()
    target = rp.anim_pose.write_origin(ctl.seed, UPPER)
    with patch.object(rp.arrival_snap, "enabled", return_value=False):
        assert ctl.relocate(target, ctl.map_id, ground_ref=LOWER[1])
    assert ctl.position == pytest.approx(UPPER)
    assert ctl.restore_relocation(snap)
    assert ctl.position == pytest.approx(start)


def test_cross_map_worker_and_stand_are_not_reused(ctl, tmp_path):
    other = mesh("MainStreetFlyingIntro", tmp_path)
    row = json.loads((APP/"xg_gamedata/spawn_pack_0169.json").read_bytes())["placements"]["MainStreetFlyingIntro"]
    xyz = row["wire_position"]
    with patch.object(rp.arrival_snap, "enabled", return_value=False):
        ctl.switch_map(rp.anim_pose.write_origin(ctl.seed, xyz), 1761965310)
    assert stand_guard.last(ctl) is None
    assert not tick(ctl)
    assert ctl.terrain_ground(HOME[0], HOME[2], HOME[1]) is None
    a = ctl._terrain_adapter
    a.bound_scene.scene_hash = ctl.map_id
    a.terrain_ground, a._ground_surface = other.height, other.surface
    ctl._terrain_prepared = True
    tick(ctl)
    assert stand_guard.last(ctl) is not None
    assert other.capsule_probe().standable(ctl.position)
