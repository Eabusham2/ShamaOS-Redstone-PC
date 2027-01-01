"""Bring protruding input stairs back over the logic footprint.

A tall climb can occupy hundreds of columns. Its complementary direction
is shorter when all sinks are on the other side. Move the escape row by a
few blocks to avoid neighboring ramps, retaining the original clock and
every contact position. The enclosing refresh verifies the whole circuit.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from itertools import islice

from ..model import Vec3

from . import interior_rows, stair_handoffs as stairs, terminal_handoffs as lanes
from .deferred_translation import _move_owned, finish_parent
from .leaf_trunks import verify_lower_rows
from .middle_wires import _recount
from .partition_placement import PlacementError
from .processor_channels import _isolate
from .route_timing import delay_reader


def _turns(route, index, free):
    """Try a bounded set of reflected X slopes and later lead rows."""
    arm, tile, net = route.eg[index], route.tile, route.net
    pin = arm.endpoint
    direction = 1 if arm.branch_x < pin.x else -1
    reach = stairs._reach(tile.branch_y-4-pin.y)
    if reach < 2:
        return
    original = stairs._length(route, index, arm.branch_x)
    before = [p.ticks for p in delay_reader(tile)(net)]
    options = []
    limit = min(route.group.bounds.max.z-3, arm.escape_z+16)
    for extra in range(24):
        x = pin.x+direction*(reach+extra)
        column = x-free.x
        if not 4 <= column < free.width-4 or free.cols & (7 << (column-1)):
            continue
        saving = original-stairs._length(route, index, x)
        for z in range(arm.escape_z, limit+1):
            remaining = saving-2*(z-arm.escape_z)
            if remaining <= 0:
                break
            options.append((-remaining, z, x))
    for _,z,x in sorted(options):
        turn = replace(arm, branch_x=x, escape_z=z)
        if not free.allow(lanes._profile(tile, turn), 0, 1):
            continue
        changed = replace(tile, escapes={**tile.escapes, pin:turn})
        after = delay_reader(changed)(net)
        if all(new.ticks <= old for old,new in zip(before, after, strict=True)):
            yield changed


def _inset(ctx, core):
    routes = lanes._collect(core)
    if not routes:
        return core
    low = min(c.bounds.min.x for c in core.children)
    high = max(c.bounds.max.x for c in core.children)
    left, right = core.bounds.min.x, core.bounds.max.x
    for route in routes:
        if route.direct or route.net.bit in ctx.clock_signals or route.net.bit in route.tile.clock_delays:
            continue
        for i,arm in enumerate(route.eg):
            if (arm.branch_direction != -1 or arm.escape_z <= arm.endpoint.z or
                    not (arm.branch_x == left <= low-64 or arm.branch_x == right >= high+64)):
                continue
            free = lanes._Lanes(core, routes)
            free.remove(route.shape(i))
            for moved in islice(_turns(route, i, free), 4):
                try:
                    verify_lower_rows(moved)
                    trial = _isolate(ctx, replace(core, modules={**core.modules, route.key:moved}))
                except ValueError:
                    continue
                if (trial.bounds.size.x < core.bounds.size.x and trial.bounds.min.x >= left
                        and trial.bounds.max.x <= right and trial.unique_blocks < core.unique_blocks):
                    return trial
    return core


def _narrow(ctx, root):
    """Keep the port leaves and replace only a verified, narrower logic body."""
    bodies = [c for c in root.children if not c.exposed_ports]
    if len(bodies) != 1:
        return root
    body, = bodies
    try:
        updated = _inset(ctx, body)
        if updated is body:
            return root
        children = tuple(updated if c is body else c for c in root.children)
        result = _recount(ctx, replace(root, children=children))
    except PlacementError:
        return root
    return result if result.bounds.size.x < root.bounds.size.x else root


def _slot(active, heads, floor, current, path, air):
    """Return the first safe Z in a bit mask of all earlier lead rows."""
    options = ((1 << (current-floor))-1) << floor
    for p in path:
        x = p.x
        conflict = heads.get((x,p.y), 0)
        for y in (p.y-1, p.y, p.y+1):
            row = active.get((x,y), 0)
            conflict |= row | (row << 1) | (row >> 1)
            conflict |= active.get((x-1,y), 0) | active.get((x+1,y), 0)
        # The profile's northern bend is expressed relative to Z zero.
        options &= ~(conflict << -p.z)
        if not options:
            return current
    for p in air:
        options &= ~(active.get((p.x,p.y), 0) << -p.z)
    return (options & -options).bit_length()-1 if options else current


def _repack(ctx, node, rear):
    """Use holes in the existing stair rows without changing the wire order at a tap."""
    levels = {t.branch_y for t in node.modules.values()}
    if len(levels) != 1 or node.facade_modules:
        return node
    branch_y = levels.pop()
    active, heads = defaultdict(int), defaultdict(int)
    arms = []
    floor = rear+6
    base = rear-12

    def add(z, path, air):
        for p in path:
            active[p.x,p.y] |= 1 << (z+p.z)
        for p in air:
            heads[p.x,p.y] |= 1 << (z+p.z)

    for key,tile in node.modules.items():
        phy = tile.physical
        if phy.cell_origins or phy.constant_high or phy.north_constant_high:
            return node
        for bit in tile.lower_bits:
            floor = max(floor, tile.track_z(bit)+14)
        for net in phy.nets:
            ends = net.source, *net.sinks
            if any(p.pos.z not in (rear, node.bounds.max.z) for p in ends):
                return node
            bit = net.bit
            if bit not in tile.tracks:
                if len(ends) != 2:
                    return node
                a,b = sorted((p.pos for p in ends), key=lambda p:p.z)
                if a.x != b.x or a.z == b.z:
                    return node
                if a.y == b.y:
                    active[a.x,a.y] |= ((1 << (b.z-a.z+1))-1) << (a.z-base)
                else:
                    path, air, _ = stairs._corridor(a,b)
                    add(-base, path, air)
                continue
            for end in ends:
                pin = end.pos
                if pin.z != rear:
                    continue
                e = tile.escapes[pin]
                if (e.branch_direction != -1 or e.early_rise or e.escape_x is not None
                        or e.wall_lead_z is not None or e.escape_z < rear):
                    return node
                clock = bit in ctx.clock_signals or bit in tile.clock_delays
                arms.append((e.escape_z, key, pin, e, clock, tile.track_z(bit)+12))
                active[pin.x,pin.y] |= ((1 << (e.escape_z-rear))-1) << (rear-base)

    pending = []
    for z,key,pin,e,clock,limit in sorted(arms, key=lambda item:item[0]):
        path, air = interior_rows._profile(pin, e, branch_y)
        add(z-base, path, air)
        if not clock and z > max(limit, floor):
            pending.append((z, key, pin, e, path, air, max(limit, floor)))
    changed = defaultdict(dict)
    for z,key,pin,e,path,air,limit in pending:
        # Remove just this lead. Unprocessed rows keep their existing
        # reservations, including headroom above a climbing dust step.
        for p in path:
            active[p.x,p.y] &= ~(1 << (z-base+p.z))
        for p in air:
            heads[p.x,p.y] &= ~(1 << (z-base+p.z))
        active[pin.x,pin.y] &= ~(((1 << (z-rear))-1) << (rear-base))
        best = _slot(active, heads, limit-base, z-base, path, air)+base
        add(best-base, path, air)
        active[pin.x,pin.y] |= ((1 << (best-rear))-1) << (rear-base)
        if best < z:
            changed[key][pin] = replace(e, escape_z=best)
    if not changed:
        return node
    return replace(node, modules={key:replace(t, escapes={**t.escapes, **changed[key]})
                                  for key,t in node.modules.items()})


def _shorten(ctx, node):
    from .io_rows import _limit, _trial

    faces = {c.bounds.max.z for c in node.children}
    if node.exposed_ports or len(faces) != 1:
        return node
    rear, front = faces.pop(), node.bounds.max.z
    revised = _repack(ctx, node, rear)
    if revised is node:
        return node
    turns = [(e.endpoint.z,e.escape_z) for tile in revised.modules.values()
             for e in tile.escapes.values() if e.branch_direction]
    north = max((z for p,z in turns if p == rear), default=front)
    south = min((z for p,z in turns if p == front), default=rear)
    room = min(_limit(revised, front, rear), south-north-5)
    # A sloping direct run can block the cut. Try half the space and
    # finally just the shorter ramps, always testing literal isolation.
    for distance in dict.fromkeys((room, room//2, 0)):
        if distance < 0:
            continue
        try:
            candidate = _trial(ctx, node, revised, rear, distance, False)
        except ValueError:
            continue
        result = finish_parent(candidate)
        _move_owned(result, Vec3(0, 0, distance), {})
        return result
    return node


def fit(ctx, root):
    """Fit a projecting edge first. Otherwise shorten the deepest column."""
    result = _narrow(ctx, root)
    if result is not root:
        return result

    def visit(node):
        if not node.children:
            return node
        first = min(c.bounds.min.z for c in node.children)
        children = tuple(visit(c) if c.bounds.min.z == first else c for c in node.children)
        return _shorten(ctx, interior_rows._refresh(ctx, node, children))

    return visit(root)
