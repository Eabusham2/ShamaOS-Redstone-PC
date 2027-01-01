"""Turn paired processor rows toward one another above their own staircases.

Disjoint X ranges can share a trunk row even across different prefix banks.
No signal changes domains. A domain using south turns must put *all* its
trunks on the upper plane. A domain that cannot fit retains both original
planes and constrains the next scheduling pass.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, replace

from .external_router import _climb_headroom, _escape_points, _nearby_wire_points
from .leaf_trunks import _channels
from .memory import DUST, SUPPORT
from .packed_parent_union import PackedParentUnion
from .partition_placement import PlacementError
from .route_timing import delay_reader


@dataclass(frozen=True)
class _Run:
    left: int
    right: int
    old: int
    taps: tuple[int, ...]
    ranges: tuple[tuple[int, int], ...]


def _turns(tiles, y):
    """Check the literal six-block opposite bend against every fixed X approach.

    The incoming stair ends four below the branch. Its last dust, its
    neighbors and the headroom above its climb are the only fixed obstacles
    at the new bend. Direct runs and the child roofs end at least six below.
    Different bends have private columns separated by at least two blocks.
    """
    fixed, heads, bends = set(), set(), {}
    for tile in tiles.values():
        for pin, e in tile.escapes.items():
            if not e.branch_direction:
                continue
            points = _escape_points(pin, e.escape_z, e.branch_x, y, branch_direction=-e.branch_direction)
            start = next(i for i,p in enumerate(points)
                         if (p.x, p.y, p.z) == (e.branch_x, y-4, e.escape_z))
            approach = points[:start+1]
            heads.update(h for h in _climb_headroom(approach) if h.y >= y-4)
            fixed.update(p for p in approach if p.y >= y-5)
            bends[pin] = [points[start]] + [points[i] for i in range(start+1, len(points))
                                           if points[i] != points[i-1]]
    available = set()
    for pin, bend in bends.items():
        if len(bend) != len(set(bend)) or not heads.isdisjoint(bend[1:]):
            continue
        if any(q in fixed and q != bend[0] for p in bend[1:] if p.y <= y-3
               for q in _nearby_wire_points(p)):
            continue
        available.add(pin)
    return available


def _windows(tile, net, available, earlier=None):
    ends = [tile.escapes[e.pos] for e in (net.source, *net.sinks)]
    xs = [e.branch_x for e in ends]
    zs = tuple(e.escape_z for e in ends)
    floor = old = tile.track_z(net.bit)
    if earlier is not None and net.bit in earlier.tracks:
        # A rebuilt row can start with a different order even on an
        # unchanged net. Bound every new branch against both schedules.
        prior = next(n for n in earlier.physical.nets if n.bit == net.bit)
        shift = max(e.escape_z-earlier.escapes[p.pos].escape_z
                    for e,p in zip(ends, (prior.source, *prior.sinks), strict=True))
        floor = max(old, earlier.track_z(net.bit)+shift)
    # A path that passes both endpoints grows twice as fast as the row
    # moves. The nearest receiver therefore gives a common upper bound.
    ceiling = zs[0] + min(zs[1:]) - floor
    order = sorted(ends, key=lambda e: e.escape_z)
    # Allow six steps for the bend and four for the trunk, plus isolation.
    gaps = [(floor, order[0].escape_z-12)]
    for a, b in zip(order, order[1:]):
        if a.endpoint not in available:
            break
        low, high = a.escape_z+12, min(b.escape_z-12, ceiling)
        if low <= high:
            gaps.append((low, high))
    return _Run(min(xs), max(xs), old, zs, tuple(gaps))


def _schedule(runs, tiles, fixed):
    """Give the most constrained wires first choice of their nearest median."""
    lefts = sorted({r.left for r in runs.values()})
    index = {x:i for i,x in enumerate(lefts)}
    # Two expanded intervals intersect if both contain the greater left end.
    masks = {k:(1 << bisect_right(lefts, r.right+2)) - (1 << index[r.left]) for k,r in runs.items()}
    order = sorted(runs, key=lambda k: (sum(b-a+1 for a,b in runs[k].ranges),
                                        -runs[k].ranges[0][0], -len(runs[k].taps)))
    frozen = set()
    for _ in range(8):
        placed, used, conflicts = {}, {}, set()

        def reserve(key, z):
            used[z] = used.get(z, 0) | masks[key]

        def free(key, z):
            return all(not (masks[key] & used.get(row, 0)) for row in range(z-2, z+3))

        for k, run in runs.items():
            if k in fixed or k[0] in frozen:
                placed[k] = run.old
                if k[1] not in tiles[k[0]].lower_bits:
                    reserve(k, run.old)
        for k in order:
            if k in placed:
                continue
            run = runs[k]
            middle = sorted(run.taps)[len(run.taps)//2]
            choices = []
            for low, high in run.ranges:
                pivot = min(max(low, middle), high)
                # The sum of distances is convex within each available gap.
                for positions in (range(pivot, low-1, -1), range(pivot+1, high+1)):
                    z = next((row for row in positions if free(k, row)), None)
                    if z is not None:
                        choices.append((sum(abs(p-z) for p in run.taps), -z))
            if not choices:
                conflicts.add(k[0])
                continue
            placed[k] = -min(choices)[1]
            reserve(k, placed[k])
        if not conflicts:
            return placed, frozen
        frozen.update(conflicts)
    return {}, set(tiles)


def _isolate(ctx, node):
    """Replay one net per isolation domain, even for nets in the same tile."""
    contacts = {v["position"]:DUST for v in node.shared_contacts.values()
                if v["parent_cluster"] == node.cluster_id}
    contacts.update({p.offset(dy=-1):SUPPORT for p in tuple(contacts)})
    volume = PackedParentUnion([c.bounds for c in node.children], contacts)
    for tile in node.modules.values():
        # Each route emits both terminals and their supports. Test each
        # original stub alongside its own net and never alongside a peer.
        physical = tile.physical
        for net in physical.nets:
            pins = {e.pos for e in (net.source, *net.sinks)}
            inputs = {k:v for k,v in physical.input_ports.items() if v[0] in pins}
            outputs = {k:v for k,v in physical.output_ports.items() if v[0] in pins}
            isolated = replace(physical, nets=(net,), input_ports=inputs, output_ports=outputs)
            volume.add_tile(replace(tile, physical=isolated))
    union = volume.finish(minimum_y=ctx.minimum_y, maximum_y=node.bounds.max.y)
    total = sum(c.unique_blocks for c in node.children) + union.unique_blocks - union.child_duplicates
    return replace(node, bounds=union.bounds, unique_blocks=total)


def cross_rows(ctx, node, *, reference=None):
    """Schedule the entire upper plane, retaining clock paths and all sinks."""
    tiles = node.modules
    if not tiles or not node.children or node.exposed_ports or node.facade_modules:
        return node
    heights = {tile.branch_y for tile in tiles.values()}
    if len(heights) != 1:
        return node
    y = heights.pop()
    if y < max(c.bounds.max.y for c in node.children)+6:
        return node
    for tile in tiles.values():
        physical = tile.physical
        if (not physical.top.startswith("domain-") or physical.cell_origins or physical.constant_high
                or physical.north_constant_high or any(e.early_rise for e in tile.escapes.values())
                or not _channels(tile)):
            return node
        if any(len(v) != 1 or v[0] not in tile.escapes
               for bank in (physical.input_ports, physical.output_ports) for v in bank.values()):
            return node
        for net in physical.nets:
            if net.bit not in tile.tracks and (net.source.pos.y > y-6
                    or any(e.pos.y != net.source.pos.y for e in net.sinks)):
                return node
    columns = sorted(e.branch_x for t in tiles.values() for e in t.escapes.values() if e.branch_direction)
    if not columns or any(b-a < 2 for a,b in zip(columns, columns[1:])):
        return node
    available = _turns(tiles, y)
    runs = {}
    for k,t in tiles.items():
        for n in t.physical.nets:
            if n.bit not in t.tracks:
                continue
            prior = None if reference is None or n.bit in ctx.clock_signals else reference.modules[k]
            runs[k,n.bit] = _windows(t, n, available, prior)
    fixed = {(k,b) for k,b in runs if b in ctx.clock_signals or b in tiles[k]._balanced_positions
             or b in tiles[k].clock_delays}
    rows, frozen = _schedule(runs, tiles, fixed)
    changes = dict(tiles)
    turns = interior = 0
    for k, tile in tiles.items():
        if k in frozen:
            continue
        offsets, escapes = dict(tile.row_offsets), dict(tile.escapes)
        for net in tile.physical.nets:
            b = net.bit
            if b not in tile.tracks or (k,b) in fixed:
                continue
            z = rows[k,b]
            delta = z-tile.track_z(b)
            if delta < 0:
                raise PlacementError("processor row lengthened a northern branch")
            if delta:
                offsets[b] = offsets.get(b, 0)+delta
            prior_turns = turns
            for end in (net.source, *net.sinks):
                e = tile.escapes[end.pos]
                if abs(e.escape_z-z) < 12:
                    raise PlacementError("processor row lacks a complete landing")
                if e.escape_z < z:
                    if end.pos not in available:
                        raise PlacementError("blocked processor turn")
                    escapes[end.pos] = replace(e, branch_direction=1)
                    turns += 1
            interior += int(turns != prior_turns)
        trial = replace(tile, row_offsets=offsets, lower_bits=frozenset(), escapes=escapes)
        before, after = delay_reader(tile), delay_reader(trial)
        for net in tile.physical.nets:
            if net.bit not in tile.tracks:
                continue
            for a,b in zip(before(net), after(net), strict=True):
                if (a.source,a.sink) != (b.source,b.sink):
                    raise PlacementError("processor crossing changed a pin")
                if b.ticks > a.ticks:
                    return node
        changes[k] = trial
    if not turns:
        return node
    try:
        trial = _isolate(ctx, replace(node, modules=changes))
    except PlacementError:
        return node
    if trial.unique_blocks >= node.unique_blocks:
        return node
    packing = dict(node.packing, interior_turns=turns, interior_data_tracks=interior,
                   folded_data_trunks=sum(len(t.lower_bits) for t in changes.values()),
                   shortened_data_trunks=sum(len(t.row_offsets) for t in changes.values()))
    return replace(trial, packing=packing)
