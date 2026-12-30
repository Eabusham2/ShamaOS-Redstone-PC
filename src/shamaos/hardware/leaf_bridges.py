"""Short, raised data buses across the front of a native gate row.

A local signal can visit several cells without climbing to the main branch
layers, crossing them, then descending again at each pin. A bus lives three
blocks above the flat terminal leads. Each independent tap uses an outward
diode, a three-step stair and a shared X wire. On either side of the driver
the X wire refreshes according to the actual remaining strength, including
the rise from the source and the descent at every tap.

The bus row is stored in each contact's escape_z. Its branch_x is the same
as the pin's X, and there is no main trunk. Both the geometry emitter and
the delay reader replay these same physical contacts.
"""
from __future__ import annotations

from dataclasses import replace

from .external_router import _Escape, _PrefixReservations, _climb_headroom, _escape_points, _wire_z
from .memory import DUST, SUPPORT, repeater
from .routing import iter_stair
from ..model import Placement, Vec3


_RISE = 3
_RUN = _RISE + 2


def is_bridge(tile, net):
    # A two-pin bridge turns on the gate face. Never reinterpret a
    # damaged straight run to an exterior port as a different route.
    if (not tile.physical.packed_cells or not tile.physical.top.startswith("leaf-")
            or not net.sinks or (len(net.sinks) == 1 and net.source.pos.z != net.sinks[0].pos.z)):
        return False
    esc = tile.escapes.get(net.source.pos)
    return (esc is not None and not esc.branch_direction and esc.branch_x == net.source.pos.x
            and esc.escape_z != net.source.pos.z and esc.escape_z != net.sinks[0].pos.z)


def _eligible(physical, net):
    """Keep both faces of a crossing available to the enclosing router."""
    ends = (net.source, *net.sinks)
    if (not net.sinks or not net.source.is_source or any(pin.is_source for pin in net.sinks)
            or len({p.pos for p in ends}) != len(ends)):
        return False
    inside = 0
    for end in ends:
        if end.pos.y != physical.origin.y + 1:
            return False
        if end.name in physical.cell_origins:
            template = physical.cell_template(end.name)
            if end.pin == "C" and template.edge_triggered:
                return False
            offset = template.pins[end.pin]
            if (physical.cell_origins[end.name].offset(offset.x, offset.y, offset.z) != end.pos
                    or end.pos.z != physical.origin.z):
                return False
            inside += 1
        elif (not end.name.startswith("port:") or end.pos.z <= physical.origin.z
              or end.pos not in (physical.input_ports if end.is_source else
                                 physical.output_ports).get(end.pin, ())):
            return False
    # Two-pin wires to a port already have a straight-run option.
    # The compact two-pin footprint assumes the contacts share X or Z.
    if inside < 2:
        return False
    xs = sorted({end.pos.x for end in ends})
    return len(xs) > 1 and all(b - a >= 2 for a, b in zip(xs, xs[1:]))


def _tap(p, row):
    return Vec3(p.x, p.y + _RISE, row)


def _leg(p, row, source, component):
    high = _tap(p, row)
    side = 1 if row > p.z else -1
    bottom = high.offset(dy=-_RISE, dz=-side*_RISE)
    yield from _wire_z(p, bottom, signal_forward=source, component=component, include_end=False)
    yield from iter_stair(bottom, high, axis="z", signal_forward=source, component=component)


def _rail(source, taps, component):
    """Refresh just before the dust budget runs out on either side of a driver.

    The last diode on each flat lead is directly beside the low end of
    its three-step stair. Four dust positions reach the high rail, and
    three additional positions take a tap back down. Preserve the local
    twelve-dust budget including both stairs and skip every tap position.
    """
    columns = {source.x, *(p.x for p in taps)}
    refresh = {}
    for sign, facing in ((1, "east"), (-1, "west")):
        distances = {sign*(x-source.x) for x in columns if sign*(x-source.x) > 0}
        previous = -(_RISE + 1)
        for distance in sorted(distances):
            while distance - previous + _RISE > 12:
                # A diode after twelve dust positions can drive the
                # following dust. Every pair of taps has a free column.
                offset = min(previous + 13, distance - 1)
                while offset in distances:
                    offset -= 1
                if offset <= max(0, previous):
                    raise ValueError("no legal repeater before a local data tap")
                refresh[source.x + sign*offset] = repeater(facing)
                previous = offset
    for x in range(min(columns), max(columns)+1):
        pos = Vec3(x, source.y, source.z)
        yield Placement(pos.offset(dy=-1), SUPPORT, component)
        yield Placement(pos, refresh.get(x, DUST), component)


def _parts(net, row):
    name = f"local-tile:net-{net.bit}"
    legs = {pin: tuple(_leg(pin.pos, row, pin.is_source, name)) for pin in (net.source, *net.sinks)}
    wire = tuple(_rail(_tap(net.source.pos, row), tuple(_tap(p.pos, row) for p in net.sinks),
                        component=name))
    return legs, wire


def _escapes(net, row):
    return {p.pos: _Escape(p.pos, row, p.pos.x, branch_direction=0) for p in (net.source, *net.sinks)}


def _replay(tile, net):
    row = tile.escapes[net.source.pos].escape_z
    if (not tile.physical.packed_cells or not tile.physical.top.startswith("leaf-")
            or net.bit in tile.tracks or net.bit in tile.clock_delays or net.bit in tile._balanced_positions
            or not _eligible(tile.physical, net)
            or type(row) is not int or row < tile.physical.origin.z + _RUN
            or tile.branch_y < net.source.pos.y + _RISE + 3
            or any(pin.name not in tile.physical.cell_types and pin.pos.z - row < _RUN
                   for pin in (net.source, *net.sinks))
            or any(tile.escapes.get(p) != e for p, e in _escapes(net, row).items())):
        raise ValueError("invalid raised data bus or mismatched tap")
    legs, wire = _parts(net, row)
    if tile.overrides and any(p.pos in tile.overrides for part in (*legs.values(), wire) for p in part):
        raise ValueError("local data bus cannot share programmed clock blocks")
    return legs, wire


def bridge_blocks(tile, net):
    """Emit the common rail once, independently of sink fanout."""
    legs, wire = _replay(tile, net)
    # Each stair shares its high dust and support with the rail.
    for leg in legs.values():
        yield from leg[:-2]
    yield from wire


def bridge_arms(tile, net):
    """Count the shared trunk only up to this sink, including intermediate repeaters."""
    legs, wire = _replay(tile, net)
    result = {}
    for sink in net.sinks:
        left, right = sorted((net.source.pos.x, sink.pos.x))
        run = (p for p in wire if left < p.pos.x < right)
        result[sink] = (*legs[net.source], *run, *legs[sink])
    return result


def _reserve(net, row, space):
    """Check the rail and all of its taps as a unit before changing any reservation."""
    ends = {p.pos for p in (net.source, *net.sinks)}
    level = net.source.pos.y + _RISE
    if space.blocked_wires.nearby_x(Vec3(net.min_x, level, row), net.min_x, net.max_x):
        return False
    active = {Vec3(x,level,row) for x in range(net.min_x,net.max_x+1)}
    heads = set()
    for p in ends:
        side = 1 if row > p.z else -1
        length = abs(row-p.z)
        for i in range(length):
            q = p.offset(dy=max(0,i-length+_RISE), dz=i*side)
            active.add(q)
            if i >= length-_RISE:
                heads.add(q.offset(dy=2))
    blocked = space.blocked_wires
    for p in ends:
        blocked.discard(p)
    try:
        for p in active - ends:
            if (blocked.nearby(p) or p in space.heads or p in space.placed
                    or space.placed.get(p.offset(dy=-1)) not in (None, SUPPORT)):
                return False
        if any(h in space.reserved or h.offset(dy=-1) in space.placed for h in heads):
            return False
    finally:
        blocked.update(ends)
    space.reserved.update(active)
    space.heads.update(heads)
    blocked.update(active)
    return True


def _prefix(tile, net):
    """All original lead and stair positions for one signal, up to the common upper plane."""
    points, heads = set(), set()
    for pin in (net.source, *net.sinks):
        esc = tile.escapes[pin.pos]
        if esc.escape_x is not None or esc.wall_lead_z is not None or esc.branch_direction != -1:
            raise ValueError("raised buses require single-face leaves")
        leg = _escape_points(pin.pos, esc.escape_z, esc.branch_x, tile.branch_y, early_rise=esc.early_rise)
        points.update(leg)
        heads.update(_climb_headroom(leg))
    return points, heads


def rewire(tile, clocks, *, keep_prefixes=False, fixed=False):
    """Start from a connected row, keeping all existing short turns and paired registers."""
    from .local_router import LocalTile, _tile_from_escapes, plan_existing_layout
    physical = tile.physical
    if (not physical.packed_cells or not physical.cell_origins or not physical.top.startswith("leaf-")
            or (tile.lower_bits and not fixed) or tile.branch_y < physical.origin.y + 1 + _RISE + 3):
        return None
    candidates = [n for n in physical.nets if n.bit in tile.tracks and n.bit not in clocks
                  and n.bit not in tile._balanced_positions and n.bit not in tile.clock_delays
                  and _eligible(physical, n)]
    if not candidates:
        return None
    native = list(physical._iter_local_placements("local-tile"))
    direct = {}
    for net in physical.nets:
        if net.bit not in tile.tracks:
            native.extend(tile.direct_run(net))
            for pin in (net.source, *net.sinks):
                direct[pin.pos] = tile.escapes[pin.pos]
    pins = [pin.pos for net in physical.nets for pin in (net.source, *net.sinks)]
    if len(set(pins)) != len(pins):
        raise ValueError("shared data bus cannot alias two gate pins")
    space = _PrefixReservations(pins, native)
    space.heads.update(op.pos.offset(dy=2) for op in native
                       if op.block.name == "minecraft:redstone_wire" and "up" in dict(op.block.properties).values())
    ports = {p: ("north",) for bank in (physical.input_ports, physical.output_ports)
             for group in bank.values() for p in group}
    start = physical.origin.z + _RUN
    front = min((p.z for p in ports), default=physical.origin.z+18)
    if front <= start:
        return None
    used = None
    if fixed:
        from ..placement_footprint import ChunkFootprint
        keep_prefixes = True
        used = ChunkFootprint()
        used.add_tile(tile)
    # A local turn is useful close to the gates. Do not scan a very deep
    # port corridor a second time if its normal stairs needed more space.
    intervals = {row: [] for row in range(start, min(front, start+32), 1 if keep_prefixes else 3)}
    previous = {}
    if keep_prefixes:
        for n in physical.nets:
            if n.bit in tile.tracks:
                path, heads = previous[n.bit] = _prefix(tile, n)
                space.reserved.update(path)
                space.heads.update(heads)
                space.blocked_wires.update(path)

    def priority(n):
        # A high-fanout narrow cut can replace several long routes at once.
        return (n.max_x - n.min_x) // len(n.sinks), n.bit

    selected = set()
    for net in sorted(candidates, key=priority):
        a, b = net.min_x, net.max_x
        last = front - (_RUN if any(e.pos in ports for e in (net.source,*net.sinks)) else 1)
        if keep_prefixes:
            path, heads = previous[net.bit]
            for p in path:
                space.reserved.discard(p)
                space.blocked_wires.discard(p)
            for h in heads:
                space.heads.discard(h)
        for row, assigned in intervals.items():
            if row > last or any(right + 2 > a and b + 2 > left for left, right in assigned):
                continue
            if used is not None:
                proposed = ChunkFootprint()
                proposed.horizontal(row,a,b)
                for pin in (net.source, *net.sinks):
                    proposed.vertical(pin.pos.x, pin.pos.z, row)
                if any(mask & ~used.regions.get(k,0) for k, mask in proposed.regions.items()):
                    continue
            if _reserve(net, row, space):
                assigned.append((a,b))
                selected.add(net.bit)
                direct.update(_escapes(net, row))
                break
        else:
            if keep_prefixes:
                space.reserved.update(path)
                space.heads.update(heads)
                space.blocked_wires.update(path)
    if not selected:
        return None
    if fixed:
        from .route_timing import delay_reader
        trial = replace(tile, escapes=tile.escapes | direct, lower_bits=tile.lower_bits-selected,
                        tracks={k:v for k,v in tile.tracks.items() if k not in selected},
                        row_offsets={k:v for k,v in tile.row_offsets.items() if k not in selected})
        before, after = delay_reader(tile), delay_reader(trial)
        for n in candidates:
            if n.bit in selected and any(a.ticks > b.ticks for a,b in zip(after(n),before(n),strict=True)):
                return None
        return trial, len(selected)
    pending = tuple(n for n in physical.nets if n.bit in tile.tracks and n.bit not in selected)
    if not pending:
        return LocalTile(physical, direct, {}, 0, tile.branch_y, tile.trunk_y), len(selected)
    if keep_prefixes:
        remaining = {p:e for p,e in tile.escapes.items() if p not in direct}
        rest = _tile_from_escapes(replace(physical, nets=pending), remaining, branch_y=tile.branch_y,
                                  trunk_y=tile.trunk_y)
    else:
        rest = plan_existing_layout(replace(physical, nets=pending), branch_y=tile.branch_y,
            trunk_y=tile.trunk_y, obstacles=(), access=ports, dense_columns=True, reservations=space)
    result = replace(rest, physical=physical, escapes={**rest.escapes, **direct})
    return result, len(selected)
