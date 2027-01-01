"""Project the original processor I/O turns onto their receiver columns.

The graph, original port indices, hierarchy and all logic below the interface
are fixed. A local turn can move or reverse its X order. A clock or fanout
moves as a rigid circuit, including every diode and programmed branch.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from fractions import Fraction
from itertools import combinations

from ..model import Vec3
from . import bounded_facade as facade, io_compaction as io
from .local_router import _direct_escapes
from .middle_wires import fold_frame
from .partition_placement import PlacementError, _leaf_literal_summary, translate_tile
from .routing import _build_stair_points


@dataclass(frozen=True)
class PinPattern:
    pitch: int
    front: int
    apron: int
    clock_first: bool
    orient: bool
    shelf: int = 14


# Approach clearances are measured in blocks. The router and the complete
# component acceptance checks decide whether a candidate can be used.
PATTERNS = {
    "u_cpu": PinPattern(8, 32, 28, False, True, 12),
    "u_gpu": PinPattern(8, 28, 24, False, True, 12),
}


def _lanes(requests, lo, hi, gap):
    """Fit nonoverlapping intervals with minimum squared displacement.

    Subtract each interval's preceding widths and clearances. The remaining
    offsets must be nondecreasing, so pool adjacent out-of-order means.
    Rounding each pool once keeps the order and every reserved gap.
    """
    if gap < 3 or not requests:
        raise PlacementError("isolated I/O turns need separate columns")
    order = sorted(requests, key=lambda key: (requests[key][0], key))
    pools, left, span = [], {}, 0
    for key in order:
        x, width = requests[key]
        left[key] = span
        value, count = x-span, 1
        span += width+gap
        while pools and pools[-1][0]*count > value*pools[-1][1]:
            previous, weight = pools.pop()
            value += previous
            count += weight
        pools.append((value, count))
    high = hi-(span-gap)
    if high < lo:
        raise PlacementError("port array exceeds the available processor width")
    shifts = (min(high, max(lo, round(Fraction(value, count))))
              for value, count in pools for _ in range(count))
    return {key: left[key]+dx for key, dx in zip(order, shifts, strict=True)}


def _reach(rise):
    """Horizontal travel of the existing ten-step stairs with refresh landings."""
    if rise < 0:
        raise PlacementError("processor contact above the common approach")
    return rise+2*max(0, (rise-1)//10)


def _bands(ctx, groups, top, clock_first):
    """Separate sparse leaves along Y so their X intervals can interleave."""
    def clock_group(child):
        return bool(child.ports.keys() & ctx.clock_port_entities)

    heights = {}
    for group in sorted(groups, key=lambda c: (clock_group(c) != clock_first, c.cluster_id)):
        leaves = group.children or (group,)
        if any(c.children or not c.ports for c in leaves):
            raise PlacementError("unexpected processor port hierarchy")
        # A tracked clock needs the existing six-block rise to its branch
        # and four more to the X plane. All-direct groups stay flat.
        tracked = any(c.modules["leaf", c.cluster_id].tracks for c in leaves)
        if group.children and tracked:
            top -= 10
        for leaf in sorted(leaves, key=lambda c: (not clock_group(c), c.cluster_id)):
            face = next(iter(leaf.ports.values()))
            if any(p.y != face.y or p.z != leaf.bounds.max.z
                   for p in (*leaf.ports.values(), *leaf.terminals.values())):
                raise PlacementError("original port strip has no common face")
            top -= leaf.bounds.max.y-face.y
            heights[leaf.cluster_id] = top
            # One active layer, its support, and one full air layer.
            top -= 3
    if not heights or min(heights.values()) <= ctx.minimum_y:
        raise PlacementError("insufficient height for processor pin strips")
    return heights


def _anchors(ctx, root, core, height):
    """Follow directed terminal IDs, including the case of coplanar children."""
    inside = {}
    for link in ctx.links_by_cluster[root.cluster_id]:
        a, b = link["source"], link["sink"]
        local, child = (a, b) if a["cluster"] == root.cluster_id else (b, a)
        if child["cluster"] == core.cluster_id:
            inside[local["terminal_id"]] = core.terminals[child["terminal_id"]]
    anchors = {}
    for tile in root.modules.values():
        for net in tile.physical.nets:
            ends = [e for e in (net.source, *net.sinks) if e.pin in inside]
            if (len(net.sinks) != 1 or len(ends) != 1 or ends[0].pos != inside[ends[0].pin]
                    or net.bit in anchors):
                raise PlacementError("expected one core pin and one I/O strip per crossing")
            p = ends[0].pos
            reach = _reach(height-p.y)
            direction = 1 if tile.escapes[p].branch_x > p.x else -1
            if p.x-reach < core.bounds.min.x+8:
                direction = 1
            elif p.x+reach > core.bounds.max.x-8:
                direction = -1
            anchors[net.bit] = (p.x, direction, reach)
    return anchors


def _orient(requests, starts, offsets, taps, heights, anchors, height):
    """Prefer a free stair on the side toward the destination.

    Process higher lanes first. A later, lower wire cannot block an earlier
    rising stair. This scores possible turns only. The ordinary escape and
    parent union checks still see the complete selected geometry.
    """
    levels = set(heights.values())
    profiles = {}
    for y in levels:
        origin = Vec3(0, y, 0)
        stair = _build_stair_points(origin, Vec3(_reach(height-y), height, 0), axis="x")
        profiles[y] = {(p.x+dx, h) for p in stair for dx in (-1, 0, 1)
                       for h in range(p.y-1, p.y+2+(dx == 0)) if h in levels}
    order = sorted(starts, key=starts.get)
    index = {key: n for n, key in enumerate(order)}
    occupied = set()
    for key in sorted(requests, key=lambda k: (-heights[k[0]], starts[k])):
        x, y = starts[key], heights[key[0]]
        if key not in taps:
            occupied.add((x, y))
            continue
        terminal, ports, fixed = taps[key]
        if not fixed:
            _, old = offsets[key[0], terminal]
            target = anchors[key[1]][0]
            i = index[key]
            lo = max(x-8, starts[order[i-1]]+requests[order[i-1]][1]+3) if i else x
            hi = min(x+8, starts[order[i+1]]-6) if i+1 < len(order) else x

            def rank(pair):
                left, side = pair
                boundary = left+side
                west = sum((boundary-dx, h) in occupied for dx, h in profiles[y])
                east = sum((boundary+dx, h) in occupied for dx, h in profiles[y])
                return min(west, east), west if target < boundary else east, abs(left-x), side != old, pair

            x, side = min(((start, end) for start in range(lo, hi+1) for end in (0, 3)), key=rank)
            starts[key] = x
            offsets[key[0], terminal] = key, side
            offsets[key[0], ports[0]] = key, 3-side
        for p in ports:
            occupied.add((x+offsets[key[0], p][1], y))


def _allocate(ctx, root, core, groups, heights, height, pattern, *, anchors=None):
    if anchors is None:
        anchors = _anchors(ctx, root, core, height)
    requests, offsets, taps, consumed = {}, {}, {}, set()
    for group in groups:
        for leaf in group.children or (group,):
            cid = leaf.cluster_id
            tile = leaf.modules["leaf", cid]
            physical = tile.physical
            if (physical.cell_types or physical.cell_origins or len(tile.tracks) > 1
                    or leaf.ports != leaf.exposed_ports or leaf.facade_modules or leaf.shared_contacts):
                raise PlacementError("expected a bare I/O strip with at most one tracked circuit")
            for net in physical.nets:
                ends = (net.source, *net.sinks)
                boundary = [e for e in ends if e.pin in leaf.terminals]
                if (len(boundary) != 1 or net.bit not in anchors or net.bit in consumed or
                        len({e.pos for e in ends}) != len(ends) or any((cid, e.pos) in offsets for e in ends)):
                    raise PlacementError("missing, duplicated or aliased I/O turn")
                consumed.add(net.bit)
                fixed = net.bit in tile.tracks
                if fixed:
                    # Reserve the entire tracked path, not just its two
                    # contacts. A fanout can expose several original pins.
                    isolated = replace(physical, nets=(net,), input_ports={}, output_ports={},
                                       constant_high=(), north_constant_high=())
                    xs = [p.pos.x for p in replace(tile, physical=isolated).iter_placements()]
                else:
                    if (len(ends) != 2 or net.bit in ctx.clock_signals or
                            abs(ends[0].pos.x-ends[1].pos.x) != 3):
                        raise PlacementError("unsupported direct I/O turn")
                    xs = [p.pos.x for p in ends]
                x = min(xs)
                receiver, sign, travel = anchors[net.bit]
                # Allow both stairs to climb before joining them with a
                # short transverse run. Retain the proven inward direction.
                target = receiver+sign*(travel+_reach(height-heights[cid])+3)
                key = cid, net.bit
                contact = boundary[0]
                if net.bit not in ctx.clock_signals:
                    taps[key] = (contact.pos, [e.pos for e in ends if e is not contact], fixed)
                requests[key] = (target-(contact.pos.x-x), max(xs)-x)
                for e in ends:
                    offsets[cid, e.pos] = key, e.pos.x-x
            for entity, p in leaf.ports.items():
                if (cid, p) not in offsets:
                    # A constant or unused original pin still needs a
                    # dedicated exterior contact and its correct tie.
                    key = cid, -entity-1
                    requests[key] = p.x, 0
                    offsets[cid, p] = key, 0
    if consumed != anchors.keys():
        raise PlacementError("processor pin array lost a crossing")
    box = core.bounds
    inset = min(72, max(0, (box.size.x-sum(w+pattern.pitch-3 for _, w in requests.values()))//2))
    starts = _lanes(requests, box.min.x+inset, box.max.x-inset, pattern.pitch-3)
    if pattern.orient:
        _orient(requests, starts, offsets, taps, heights, anchors, height)
    return {key: starts[slot]+delta for key, (slot, delta) in offsets.items()}


def _strip(leaf, xs, y, z):
    cid = leaf.cluster_id
    key = "leaf", cid
    original = leaf.modules[key]
    old = original.physical

    def point(p):
        return Vec3(xs[cid, p], y, z)

    def ports(bank):
        return {name: tuple(map(point, pins)) for name, pins in bank.items()}

    anchor = next((n.source.pos for n in old.nets if n.bit in original.tracks),
                  next(iter(leaf.ports.values())))
    target = point(anchor)
    delta = Vec3(target.x-anchor.x, target.y-anchor.y, target.z-anchor.z)
    moved = translate_tile(original, delta)
    nets, escapes = [], {}
    for net in old.nets:
        ends = (net.source, *net.sinks)
        source, *sinks = (replace(e, pos=point(e.pos)) for e in ends)
        nets.append(replace(net, source=source, sinks=tuple(sinks)))
        if net.bit in original.tracks:
            for e in ends:
                p = point(e.pos)
                if p != e.pos.offset(delta.x, delta.y, delta.z):
                    raise PlacementError("tracked I/O circuit changed shape")
                escapes[p] = moved.escapes[p]
        else:
            a, b = source.pos, sinks[0].pos
            if abs(a.x-b.x) != 3:
                raise PlacementError("direct I/O turn lost its pitch")
            escapes.update(_direct_escapes(a, b))
    physical = replace(moved.physical, input_ports=ports(old.input_ports), output_ports=ports(old.output_ports),
                       nets=tuple(nets), constant_high=tuple(map(point, old.constant_high)),
                       north_constant_high=tuple(map(point, old.north_constant_high)))
    tile = replace(moved, physical=physical, escapes=escapes)
    bounds, count = _leaf_literal_summary(tile)
    if count != leaf.unique_blocks or bounds.max.z != z:
        raise PlacementError("I/O strip changed its literal inventory or access face")
    pins = {entity: point(p) for entity, p in leaf.ports.items()}
    return replace(leaf, modules={key: tile}, bounds=bounds, ports=pins, exposed_ports=dict(pins),
                   terminals={k: point(p) for k, p in leaf.terminals.items()},
                   packing=dict(leaf.packing, pin_array=True))


def _separate(children):
    for a, b in combinations(children, 2):
        if a.bounds.intersects(b.bounds):
            raise PlacementError("overlapping port or circuit envelopes")


def _private_clocks(node):
    # The matcher replaces each per-bit plan wholesale. Copy the mutable
    # dictionaries so even a rejected route leaves the original unchanged.
    modules = {key: replace(tile, overrides=dict(tile.overrides), clock_delays=dict(tile.clock_delays),
                            _balanced_positions=dict(tile._balanced_positions))
               for key, tile in node.modules.items()}
    return replace(node, modules=modules, children=tuple(map(_private_clocks, node.children)))


def connect(ctx, root, ceiling, name):
    """Build an independent candidate on the existing graph and physical cells."""
    if name not in PATTERNS or root.cluster_id != ctx.plan["root_cluster"] or not (
            ctx.compact_routes and ctx.low_profile):
        raise ValueError("pin arrays require a compact processor root")
    return _connect(ctx, root, ceiling, PATTERNS[name])


def _connect(ctx, root, ceiling, pattern, *, replacement=None, anchors=None):
    """Route the original pin strips against a validated replacement body."""
    cid = root.cluster_id
    if sorted(c.cluster_id for c in root.children) != sorted(ctx.clusters[cid]["children"]):
        raise PlacementError("incomplete original processor root")
    core = [c for c in root.children if not c.exposed_ports]
    groups = [c for c in root.children if c.exposed_ports]
    if len(core) != 1 or not groups or any(
            io._port_group(ctx, c.cluster_id) != c.ports.keys() or c.ports.keys() != c.exposed_ports.keys()
            for c in groups):
        raise PlacementError("processor needs one logic body and separate original port groups")
    original = core[0]
    core = original if replacement is None else replacement
    if core.cluster_id != original.cluster_id or (replacement is None) != (anchors is None):
        raise PlacementError("processor replacement must describe the same pin bank")
    top = ceiling-ctx.route_height(cid)
    if core.bounds.max.y > top:
        raise PlacementError("no space above the processor for complete connector planes")
    heights = _bands(ctx, groups, top, pattern.clock_first)
    xs = _allocate(ctx, root, core, groups, heights, top+2, pattern, anchors=anchors)
    depth = max(leaf.bounds.size.z for c in groups for leaf in (c.children or (c,)))
    front = core.bounds.max.z+pattern.front+depth-1+pattern.shelf
    children = []
    for child in root.children:
        if child is original:
            children.append(_private_clocks(core))
        elif not child.children:
            children.append(_strip(child, xs, heights[child.cluster_id], front))
        else:
            leaves = tuple(_strip(c, xs, heights[c.cluster_id], front-pattern.shelf)
                           for c in child.children)
            _separate(leaves)
            packing = dict(horizontal_layout="pin-array-bands", export_apron=pattern.shelf)
            group = facade._connect_attempt(ctx, child.cluster_id, leaves, top,
                                            packing, pattern.shelf, dense="levels")
            if group.bounds.max.z != front:
                raise PlacementError("buried intermediate port contact")
            children.append(group)
    _separate(children)
    packing = dict(horizontal_layout="pin-array", io_row_clearance=pattern.front,
                   export_apron=pattern.apron, pin_pitch=pattern.pitch, inward_stairs=True,
                   original_io_egress_ports=len(root.exposed_ports))
    trial = facade._connect_attempt(ctx, cid, tuple(children), ceiling, packing, pattern.apron, dense="levels")
    clocks = facade._match_subtree(ctx, trial)
    io._check_inventories(ctx, trial, clocks)
    return fold_frame(ctx, trial)
