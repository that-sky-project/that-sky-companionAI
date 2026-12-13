"""Standing only. Never change the ray or descent policy of the walking/air motor."""
import math


def binding(ctl):
    return getattr(ctl, "map_id", None), getattr(getattr(ctl, "tracker", None), "room_generation", None)


def current(ctl, adapter):
    """The old worker can outlive a reset. Its triangle set may still answer rays."""
    if (adapter is None or not getattr(ctl, "_terrain_prepared", False)
            or getattr(adapter, "_closed", False) or not getattr(adapter, "enabled", True)):
        return False
    tracker = getattr(ctl, "tracker", None)
    if getattr(tracker, "ready", False) and getattr(tracker, "confirmed_map_id", None) != ctl.map_id:
        return False
    scene = getattr(getattr(adapter, "backend", adapter), "bound_scene", None)
    if scene is not None and (getattr(scene, "scene_hash", None),
                              getattr(scene, "room_generation", None)) != binding(ctl):
        return False
    return adapter is getattr(ctl, "_terrain_adapter", None)


def view(ctl):
    adapter = getattr(ctl, "_terrain_adapter", None)
    if not current(ctl, adapter):
        return None
    # Same live mesh and body basis as skyterrain. Never use a cached old room.
    import air_terrain
    terrain = air_terrain.terrain_view(adapter)
    return terrain if getattr(terrain, "has_hits", False) else None


def last(ctl):
    record = getattr(ctl, "_safe_stand", None)
    if record and record[0] == binding(ctl):
        return record[1]
    return None


def save(ctl, point):
    ctl._safe_stand = (binding(ctl), tuple(point))


def support(ctl, point, *, up=.55, down=.35, recover=False):
    """Find a nearby clear floor. A wide ray match alone isn't landing evidence.

    Recovery can ascend through a shallow embed, or from *below* the mesh;
    a real occupied lower storey wins over every higher floor. Never choose
    a remote surface below an unsupported point. No guessed peer/spawn Y.
    """
    x, y, z = point
    if not all(math.isfinite(v) for v in point):
        return None
    scope = binding(ctl)
    adapter = getattr(ctl, "_terrain_adapter", None)
    g = ctl.terrain_ground(x, z, y)
    near = g is not None and math.isfinite(g) and -down <= g-y <= up
    if not near and not recover:
        return None
    terrain = view(ctl)
    if terrain is None:
        # A height-only backend can maintain nearby support, not prove a
        # recovery through geometry or an arbitrary same-level teleport.
        if near and adapter is None and scope == binding(ctl):
            return x, g, z
        return None
    try:
        probe = terrain.capsule_probe()
        choice = None
        if near and probe.standable((x, g, z)):
            choice = (x, g, z)
        else:
            hits = [h for _, h, n in terrain.hits(x, z)
                    if n >= math.cos(math.radians(42)) and math.isfinite(h)]
            # Multiple close triangles can represent a buried actor. Do not
            # snap to an arbitrary roof. With no supporting face below at
            # all, the first clear floor above is the only recovery target.
            limit = up
            if recover:
                # An idle actor suspended well above a distant basement can
                # still be embedded under the nearer floor. Respect nearby
                # lower-storey support; never jump to an arbitrary top hit.
                below = [h for h in hits if h <= y+.04]
                limit = min(6., max(1.5, y-max(below))) if below else 60.
            options = sorted((h for h in hits if -down <= h-y <= limit), key=lambda h: abs(h-y))
            for h in options[:12]:
                if probe.standable((x, h, z)):
                    v = ctl.terrain_ground(x, z, h)
                    if v is not None and abs(v-h) <= .001:
                        choice = (x, h, z)
                        break
        if current(ctl, adapter) and scope == binding(ctl):
            return choice
    except (ArithmeticError, AttributeError, TypeError, ValueError, IndexError):
        pass
    return None


def hand_frame(ctl, origin, slot, x, z, *, transit=False, verify=True):
    """Return (display, verified_support, leader_reference), all in recorded basis.

    A side ray on a slope can be valid for display while the avatar capsule
    touches a neighbouring step. Never let a failed probe change XZ or side.
    """
    convert = getattr(ctl, "_peer_y_as_own", None)
    y = convert(slot, origin[1]) if convert else origin[1]
    center = (origin[0], y, origin[2])
    side = (x, y, z)
    if transit:
        return side, None, center
    ground = ctl.terrain_ground(x, z, y)
    if ground is None or not math.isfinite(ground) or abs(ground-y) > .4:
        return side, None, center
    # Do not follow a bridge/decorative face sideways during flight.
    at_owner = ctl.terrain_ground(center[0], center[2], y)
    if at_owner is None or not math.isfinite(at_owner) or abs(at_owner-y) > .2:
        return side, None, center
    display = (x, ground, z)
    # Capsule checks only refresh the release anchor; callers may throttle them.
    verified = support(ctl, side, up=.4, down=.4) if verify else None
    return display, verified, center


def release(ctl, position, center=None):
    """After detachment only: return (support, reason) or (None, 'pending').

    Prefer the current layer to dropping through a ledge. For a real flight,
    choose the nearer of last proven support and the first clear floor below.
    Never project a remembered Y onto a different XZ.
    """
    x, y, z = position
    here = support(ctl, position, up=.4, down=.4)
    if here is not None:
        return here, "terrain"
    if center is not None and math.dist(position, center) <= 1.:
        same = support(ctl, center, up=.4, down=.4)
        if same is not None and abs(same[1]-y) <= .4:
            return same, "release_edge"
    last_safe = last(ctl)
    if last_safe is not None and math.dist(last_safe, position) <= 1.:
        return last_safe, "last_safe"
    terrain = view(ctl)
    if terrain is not None and all(map(math.isfinite, position)):
        # Descend in height order, not triangle order. Cap cold work and
        # ignore far scenery just like the existing 60 m terrain query.
        levels = {h for _, h, normal in terrain.hits(x, z)
                  if normal >= math.cos(math.radians(42)) and y-60. <= h <= y}
        for h in sorted(levels, reverse=True)[:16]:
            if last_safe is not None and math.dist(last_safe, position) <= y-h:
                break
            p = support(ctl, (x, h, z), up=.01, down=.01)
            if p is not None:
                return p, "release_below"
    if last_safe is not None:
        return last_safe, "last_safe"
    return None, "pending"


def beside(ctl, origin, x, z, slot):
    """Keep the selected hand; shorten the lateral offset at a ledge."""
    own_y = getattr(ctl, "_peer_y_as_own", None)
    y = own_y(slot, origin[1]) if own_y else origin[1]
    for scale in (1., .5, 0.):
        p = (origin[0]+(x-origin[0])*scale, y, origin[2]+(z-origin[2])*scale)
        target = support(ctl, p, up=.4, down=.4)
        if target is not None:
            return target
    return None
