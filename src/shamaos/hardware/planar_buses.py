"""Move interdependent gate signals onto existing three-step data buses.

A signal often cannot use a new rail while a neighboring upper staircase
occupies its entrance. Model each original stair as a separate owner, solve
small interdependent sets of removals together, then hand the complete set
to the physical prefix checker. No proposal changes native cells, original
ports, clock wiring, pin polarity, or the geometry format.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from . import leaf_bridges as bus, leaf_trunks, middle_wires
from .device_rows import _sweep
from .external_router import _PrefixReservations
from .memory import SUPPORT
from .partition_placement import PlacementError, _leaf_literal_summary
from .processor_array import _preserves_links
from .route_timing import delay_reader


def _leg_ticks(depth):
    """Count the flat lead's first, last and periodic diodes before the climb."""
    length = depth-3
    return 1 if length == 2 else 2+(length-2)//10


class _Obstacles:
    """Sparse voxel ownership. Bit zero is a required, nonmovable wire."""

    def __init__(self, tile, nets):
        self.start = tile.physical.origin.z
        self.level = tile.physical.origin.y+1
        positions = [p.z for bank in (tile.physical.input_ports, tile.physical.output_ports)
                     for pins in bank.values() for p in pins]
        self.end = min(positions, default=self.start+18)
        self.blocked = defaultdict(dict)
        self.active = defaultdict(dict)
        owners = {q.bit:2 << i for i,q in enumerate(nets)}
        self.prefix = {}
        self.direct = []
        for net in tile.physical.nets:
            if net.bit in tile.tracks:
                wires, heads = bus._prefix(tile, net)
                self.prefix[net.bit] = wires, heads
            else:
                parts = list(tile.direct_run(net))
                self.direct.extend(parts)
                wires = {p.pos for p in parts if p.block != SUPPORT}
                heads = {p.pos.offset(dy=2) for p in parts
                         if p.block.name == "minecraft:redstone_wire" and "up" in dict(p.block.properties).values()}
            self._keep(wires, heads, owners.get(net.bit, 1))

    def _keep(self, wires, heads, code):
        for p in wires:
            x,y,z = p.x,p.y-self.level,p.z
            if not self.start <= z <= self.end or not -1 <= y <= 5:
                continue
            values = self.active[y,z]
            values[x] = values.get(x, 0) | code
            # Orthogonal neighbors may be one vertical step away.
            for level in (y-1, y, y+1):
                row = self.blocked[level,z]
                for column in (x-1, x, x+1):
                    row[column] = row.get(column, 0) | code
                for face in (z-1, z+1):
                    row = self.blocked[level,face]
                    row[x] = row.get(x, 0) | code
        for p in heads:
            if p.y-self.level <= 4:
                row = self.blocked[p.y-self.level,p.z]
                row[p.x] = row.get(p.x, 0) | code

    def _leads(self, points, lo, last):
        """Accumulate each straight lead once, then add the rising segments."""
        occupied = {z:0 for z in range(lo, last+1)}
        active, busy = self.active, self.blocked
        for p in points:
            step = 1 if p.z == self.start else -1
            flags = 0
            for z in range(p.z+step, self.end if step == 1 else self.start, step):
                flags |= busy[0,z].get(p.x, 0)
                r = z+3*step
                if r not in occupied:
                    continue
                # The head above each rising wire must remain open. A
                # wire two above would fill that space with its support.
                occupied[r] |= (flags | busy[1,z+step].get(p.x, 0) | busy[2,z+2*step].get(p.x, 0)
                                | active[2,z].get(p.x, 0) | active[3,z+step].get(p.x, 0)
                                | active[4,z+2*step].get(p.x, 0))
        return occupied

    def options(self, i, net, tile, read, minimum):
        lo = self.start+5
        x0,x1 = net.min_x,net.max_x
        ends = [p.pos for p in (net.source, *net.sinks)]
        if any(p.z not in (self.start, self.end) for p in ends):
            return []
        last = self.end-(5 if any(p.z == self.end for p in ends) else 1)
        if lo > last:
            return []
        esc = [tile.escapes[p] for p in ends]
        taps = [e.branch_x for e in esc]
        length = sum(abs(p.x-e.branch_x)+abs(e.escape_z-p.z)+abs(e.escape_z-tile.track_z(net.bit))
                     for p,e in zip(ends, esc, strict=True)) + max(taps)-min(taps)
        # The horizontal diode schedule is independent of Z. Use the
        # normal emitter to include each tap on both sides of the driver.
        rail = bus._rail(bus._tap(ends[0], 0), tuple(bus._tap(p, 0) for p in ends[1:]), "bus")
        horizontal = [q.pos.x for q in rail if q.block.name == "minecraft:repeater"]
        budget = [d.ticks-sum(min(ends[0].x,p.x) < x < max(ends[0].x,p.x) for x in horizontal)
                  for p,d in zip(ends[1:], read(net), strict=True)]
        limits = [min(minimum, d.ticks)-(d.ticks-b) for d,b in zip(read(net), budget, strict=True)]
        options = []
        for z,mask in self._leads(ends, lo, last).items():
            if mask & 1:
                continue
            for x,b in self.blocked[3,z].items():
                if x0 <= x <= x1:
                    mask |= b
                    if mask & 1:
                        break
            if mask & 1:
                continue
            steps = [abs(z-p.z) for p in ends]
            saved = length-(x1-x0)-sum(steps)
            if saved <= 0 or any(_leg_ticks(steps[0])+_leg_ticks(d) > ticks
                                 for d,ticks in zip(steps[1:], budget, strict=True)):
                continue
            if any(_leg_ticks(steps[0])+_leg_ticks(d) < low
                   for d,low in zip(steps[1:], limits, strict=True)):
                continue
            options.append((z, mask & ~(2 << i), saved))
        return sorted(options, key=lambda q:(q[1].bit_count(), -q[2]))


def _channel(net, start):
    terminals = [p.pos for p in (net.source, *net.sinks)]
    return (net.min_x, net.max_x, [p.x for p in terminals if p.z == start],
            [p.x for p in terminals if p.z != start])


def _conflict(a, row, b, other):
    if a[0] > b[1]+1 or b[0] > a[1]+1:
        return False
    if row > other:
        a,b,row,other = b,a,other,row
    if other-row <= 1:
        return True
    if other-row == 2 and (any(b[0] <= x <= b[1] for x in a[3])
                            or any(a[0] <= x <= a[1] for x in b[2])):
        return True
    return any(abs(x-y) <= 1 for x in a[3] for y in b[2])


def _pack(runs, options):
    """Remove impossible dependencies, then place groups with bounded backtracking."""
    available = sum(2 << i for i,rows in enumerate(options) if rows)
    while True:
        valid = 0
        for i,rows in enumerate(options):
            options[i] = [q for q in rows if not q[1] & ~available]
            if options[i]:
                valid |= 2 << i
        if valid == available:
            break
        available = valid

    def insert(i, plan, attempts):
        if i in plan:
            return True
        for z,mask,_ in options[i]:
            if any(_conflict(runs[i], z, runs[j], q) for j,q in plan.items()):
                continue
            attempts[0] -= 1
            if attempts[0] < 0:
                return False
            test = plan.copy()
            test[i] = z
            while mask:
                flag = mask & -mask
                mask -= flag
                if not insert(flag.bit_length()-2, test, attempts):
                    break
            else:
                plan.update(test)
                return True
        return False

    selected = {}
    queue = sorted((i for i,rows in enumerate(options) if rows),
                   key=lambda i:(len(options[i]), -max(q[2] for q in options[i])))
    for i in queue:
        insert(i, selected, [50])
    return selected


def _replace(tile, clocks, limits):
    phy = tile.physical
    if not phy.packed_cells or not phy.cell_origins or tile.branch_y < phy.origin.y+7:
        return tile
    nets = [n for n in phy.nets if n.bit in tile.tracks and n.bit not in clocks
            and n.bit not in tile.clock_delays and n.bit not in tile._balanced_positions
            and bus._eligible(phy, n)]
    if not nets:
        return tile
    obstacles = _Obstacles(tile, nets)
    before = delay_reader(tile)
    options = [obstacles.options(i, n, tile, before, limits.get(n.bit, 0)) for i,n in enumerate(nets)]
    selected = _pack([_channel(n, obstacles.start) for n in nets], options)
    if not selected:
        return tile

    # Recheck against every actual gate, direct wire, reserved upper
    # approach and previous bus before changing the original tile.
    bits = {nets[i].bit for i in selected}
    native = list(phy._iter_local_placements("local-tile"))+obstacles.direct
    pins = [p.pos for n in phy.nets for p in (n.source, *n.sinks)]
    if len(pins) != len(set(pins)):
        raise PlacementError("planar bus has aliased terminals")
    space = _PrefixReservations(pins, native)
    space.heads.update(p.pos.offset(dy=2) for p in native if p.block.name == "minecraft:redstone_wire"
                       and "up" in dict(p.block.properties).values())
    for bit,(path, heads) in obstacles.prefix.items():
        if bit not in bits:
            space.reserved.update(path)
            space.heads.update(heads)
            space.blocked_wires.update(path)
    escapes = tile.escapes.copy()
    for i,z in selected.items():
        if not bus._reserve(nets[i], z, space):
            return tile
        escapes.update(bus._escapes(nets[i], z))
    trial = replace(tile, escapes=escapes, tracks={b:v for b,v in tile.tracks.items() if b not in bits},
                    lower_bits=tile.lower_bits-bits,
                    row_offsets={b:v for b,v in tile.row_offsets.items() if b not in bits})
    leaf_trunks.verify_lower_rows(trial)
    after = delay_reader(trial)
    for i in selected:
        for a,b in zip(before(nets[i]), after(nets[i]), strict=True):
            if (a.source, a.sink) != (b.source, b.sink) or b.ticks > a.ticks:
                return tile
    return trial


def _tighten(tile, clocks, limits):
    """Return rails to the slots freed by the newly selected buses."""
    channels = leaf_trunks._channels(tile)
    if not channels:
        return tile
    floor, spans = channels
    old = {b:tile.track_z(b) for b in tile.tracks}
    fixed = set(clocks) | limits.keys() | tile._balanced_positions.keys() | tile.clock_delays.keys()
    adjustments = tile.row_offsets.copy()
    for lower in (False, True):
        bits = [b for b in tile.tracks if (b in tile.lower_bits) == lower]
        if not bits:
            continue

        def cap(i, end):
            b = bits[i]
            target = old[b] if b in fixed else (floor if lower else spans[b][2])
            return target if end is None else min(end, target)

        shifted = _sweep([spans[b][:2] for b in bits], [old[b] for b in bits], cap,
                         pitch=4 if lower else 3, separation=3)
        for b,z in zip(bits, shifted, strict=True):
            if z > old[b]:
                adjustments[b] = adjustments.get(b, 0)+z-old[b]
    if adjustments == tile.row_offsets:
        return tile
    revised = replace(tile, row_offsets=adjustments)
    leaf_trunks.verify_lower_rows(revised)
    return revised


def _accept(node, tile):
    key = "leaf", node.cluster_id
    if tile is node.modules[key]:
        return node
    bounds, blocks = _leaf_literal_summary(tile)
    if blocks >= node.unique_blocks or any(
            getattr(bounds.min, k) < getattr(node.bounds.min, k)
            or getattr(bounds.max, k) > getattr(node.bounds.max, k) for k in "xyz"):
        return node
    result = replace(node, modules={key:tile}, bounds=bounds, unique_blocks=blocks)
    return result if _preserves_links(node, result) else node


def _leaf(ctx, node, limits):
    key = "leaf", node.cluster_id
    result = node
    for schedule in (_replace, _tighten):
        try:
            result = _accept(result, schedule(result.modules[key], ctx.clock_signals, limits))
        except ValueError:
            # A short approach may be ineligible for a gate or lower row.
            # The unchanged prior geometry has already passed its own audit.
            continue
    return result


def _refresh(ctx, node, children):
    savings = sum(a.unique_blocks-b.unique_blocks for a,b in zip(node.children, children, strict=True))
    if not savings:
        return node
    trial = replace(node, children=children, unique_blocks=node.unique_blocks-savings)
    for bound, op in (("min", min), ("max", max)):
        for axis in "xyz":
            edge = getattr(getattr(node.bounds, bound), axis)

            def value(c):
                return getattr(getattr(c.bounds, bound), axis)

            if op(map(value, node.children)) != edge or op(map(value, children)) == edge:
                continue
            verified = middle_wires._recount(ctx, trial)
            if verified.unique_blocks != trial.unique_blocks:
                raise PlacementError("planar bus moved a shared contact")
            return verified
    return trial


def optimize(ctx, root, limits):
    """Repack existing native gates, retaining every named terminal."""
    def visit(node):
        if node.exposed_ports:
            return node
        if not node.children:
            return _leaf(ctx, node, limits)
        return _refresh(ctx, node, tuple(map(visit, node.children)))

    return _refresh(ctx, root, tuple(map(visit, root.children)))
