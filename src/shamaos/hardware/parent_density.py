"""Keep aligned handoffs on their own face and spread other stairs both ways."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace

from .external_router import _PrefixReservations, _climb_headroom, _plan_escapes
from .memory import SUPPORT


class _Columns:
    """Nearest legal column in either direction, including off-grid pins."""

    def __init__(self, pitch=3):
        self.pitch = pitch
        self.left, self.right = {}, {}

    @staticmethod
    def _free(links, x):
        start = x
        while x in links:
            x = links[x]
        while start != x:
            links[start], start = x, links[start]
        return x

    def reserve(self, x):
        # Compress runs of occupied slots so tall stacks do not scan
        # a bus per pin. Public contacts keep their wider landing strip.
        gap = self.pitch
        for i in range(x-gap+1, x+gap):
            self.left[i] = x-gap
            self.right[i] = x+gap
        return x

    def take(self, x, reach=0, target=None):
        west = self._free(self.left, x - reach)
        east = self._free(self.right, x + reach)
        if target is None:
            target = x
        def cost(column):
            return abs(column-x) + abs(column-target), abs(column-x), abs(column-target), column
        return self.reserve(min((west, east), key=cost))


_BRIDGE_COLUMNS = ContextVar("shama_guarded_bridge_columns", default=None)


@contextmanager
def bridge_columns(children):
    """Scope the two-block pitch to a single, identifiable bridge handoff.

    The facade emitter is pinned. Its column allocator receives only
    (x, key) requests. Carry the exact child port positions in the local
    context so other placements keep their normal pitch, even on failure.
    """
    contacts = frozenset((p.x, key) for child in children for key, p in child.exposed_ports.items())
    if len(contacts) not in (545, 559):
        raise ValueError("unexpected display port group")
    token = _BRIDGE_COLUMNS.set(contacts)
    try:
        yield
    finally:
        _BRIDGE_COLUMNS.reset(token)


def export_columns(requests, *, pitch=3):
    """Keep exact alignments before displacing repeated or nearby columns."""
    if type(pitch) is not int or pitch not in (2, 3):
        raise ValueError("contact pitch must isolate adjacent wires")
    contacts = _BRIDGE_COLUMNS.get()
    if contacts is not None:
        # The inner bank has 545 private ports and 14 graph contacts.
        # The outer handoff carries all 559 original port bits.
        requests = tuple(requests)
        if len(requests)!=559 or len({key for _,key in requests})!=559 or not contacts.issubset(requests):
            raise ValueError("expected all guarded display column requests")
        pitch = 2
    slots = _Columns(pitch)
    columns, waiting = {}, []
    for x, key in sorted(requests, key=lambda item: (item[0], str(item[1]))):
        if x in slots.left:
            waiting.append((x, key))
        else:
            columns[key] = slots.reserve(x)
    for x, key in waiting:
        columns[key] = slots.take(x)
    return columns


def _candidate(net, access, front, branch_y):
    if len(net.sinks) != 1:
        return None
    a, b = sorted((net.source.pos, net.sinks[0].pos), key=lambda p: p.z)
    if (a.x != b.x or a.z != front or access[a] != ("south",) or access[b] != ("north",)
            or max(a.y, b.y) > branch_y - 6 or b.z - a.z < 6
            or b.z - a.z > 512 and a.y != b.y):
        return None
    # The complete wire lies strictly outside the frontmost child except
    # for its declared tap. Both ends include a flat diode and a dust step.
    rise = abs(a.y-b.y)
    if b.z-a.z < 4 + rise + 2*max(0, (rise-1)//10):
        return None
    return a, b


def _reserve(net, a, b, reservations, *, cells=False, native=False):
    """Reserve a handoff only when all previously routed stairs stay clear."""
    from .local_router import _direct_blocks
    if not native and a.x==b.x and a.y==b.y and b.z-a.z>=64:
        # A straight extension has no stair headroom. Check every block
        # of its inclusive electrical halo and all interior supports.
        wires = reservations.blocked_wires
        wires.discard(a)
        wires.discard(b)
        try:
            if (reservations.heads.intersects_z(a,a.z,b.z) or wires.nearby_z(a,a.z,b.z)
                    or reservations.placed.blocking_z(a,a.z+1,b.z-1)):
                return None
        finally:
            wires.add(a)
            wires.add(b)
        wires.update_z(a,a.z,b.z)
        reservations.reserved.update_z(a,a.z,b.z)
        return True
    try:
        path = [p.pos for p in _direct_blocks(net, cells=cells) if p.block != SUPPORT]
    except ValueError:
        return None
    heads = _climb_headroom(path)
    if any(h in reservations.reserved or h in reservations.terminals for h in heads):
        return None
    wires = reservations.blocked_wires
    wires.discard(a)
    wires.discard(b)
    try:
        for p in path:
            # A gate's own internal driver or receiver intentionally
            # touches its declared tap. Only the outward wire is new.
            if native and p in (a, b):
                continue
            if wires.nearby(p) or p in reservations.heads:
                return None
            if p != a and p != b and (p in reservations.placed
                    or reservations.placed.get(p.offset(dy=-1)) not in (None, SUPPORT)):
                return None
            if p.offset(dy=2) in heads and p.offset(dy=1) in reservations.placed:
                return None
    finally:
        wires.add(a)
        wires.add(b)
    wires.update(path)
    reservations.reserved.update(path)
    reservations.heads.update(heads)
    return True


def gate_handoffs(physical, native, clocks):
    """Route the closest neighbors on the open side of a real gate row."""
    from .local_router import _direct_blocks, _direct_escapes
    pins = [ep.pos for net in physical.nets for ep in (net.source, *net.sinks)]
    if len(pins) != len(set(pins)):
        raise ValueError("a gate row cannot share terminals between independent paths")
    reservations = _PrefixReservations(pins, native)
    direct, remaining = {}, []
    for net in physical.nets:
        if len(net.sinks) == 1 and net.bit not in clocks:
            a, b = net.source.pos, net.sinks[0].pos
            gate_a = net.source.name in physical.cell_types
            gate_b = net.sinks[0].name in physical.cell_types
            pair = gate_a and gate_b and a.z == b.z and abs(a.x-b.x) in (2, 3, 4)
            aligned = gate_a != gate_b and a.x == b.x and (a.z < b.z) == gate_a
            if (pair or aligned) and _reserve(net, a, b, reservations, cells=pair, native=True):
                native.extend(_direct_blocks(net, cells=pair))
                direct.update(_direct_escapes(a, b, cells=pair))
                continue
        remaining.append(net)
    return direct, tuple(remaining)


def level_exports(connected, external, child_ports, front, branch_y, clocks, clock_ports, *,
                  inset=False, inward=None):
    """Retain the X/Y of ordinary data pins on the front of a stack.

    A multipoint connection still needs a trunk. An original port and a
    single crossing between parent and child can instead extend straight
    out. Keep clock IDs in their two distinct namespaces.
    """
    direct = {}
    for link, end in external:
        pins = connected[link["bit"]]
        if len(pins) == 1 and link["bit"] not in clocks and pins[0].z == front:
            direct[link[end]["terminal_id"]] = pins[0]
    for entity, (_, point) in child_ports.items():
        if point.z == front and entity not in clock_ports:
            direct[entity] = point
    if not direct:
        return {}, {}
    faces = {p for pins in connected.values() for p in pins if p.z == front}
    faces.update(p for _,p in child_ports.values() if p.z == front)
    sides = _clear_stairs(direct, faces - set(direct.values()), branch_y, inset=inset, inward=inward)
    return direct, sides


def _clear_stairs(direct, others, branch_y, *, inset=False, inward=None):
    """Give each remaining staircase a side before reserving straight lanes.

    At a given height, all south-facing X stairs have the same rising
    segment, including refresh plateaus. Extra run is on the landing,
    above the data wires. Compute the exclusion area once per height.
    The common route allocator still checks every actual block afterward.
    """
    from .routing import _build_stair_points

    lanes = {(p.x,p.y):key for key,p in direct.items()}
    if len(lanes) != len(direct):
        raise ValueError("two direct contacts share a position")
    profiles, sides = {}, {}
    pending = sorted(others, key=lambda p: (-p.y, p.x))
    levels = {p.y for p in direct.values()}
    if inset and lanes:
        xs = [p.x for p in (*direct.values(), *others)]
        west, east = min(xs), max(xs)
    while pending and lanes:
        p = pending.pop()
        if p.y not in profiles:
            rise = branch_y - 4 - p.y
            if rise < 0:
                raise ValueError("a data contact rises above the landing plane")
            run = rise + 2*max(0,(rise-1)//10)
            points = _build_stair_points(p, p.offset(dx=run,dy=rise), axis="x")
            # One horizontal and vertical neighbor, plus the block above
            # the climbing dust that a higher wire's support would fill.
            profiles[p.y] = sorted({(q.x-p.x+dx, y) for q in points for dx in (-1,0,1)
                                    for y in range(q.y-1,q.y+2+(dx==0)) if y in levels})
        def blocked(sign):
            return {lanes[key] for dx,y in profiles[p.y] if (key := (p.x+sign*dx,y)) in lanes}
        left, right = blocked(-1), blocked(1)
        prefer_left = len(left) < len(right)
        if inset and abs(len(left)-len(right)) == 1:
            # An exterior staircase can widen an entire stack to save
            # one straight wire. Try one more upper lane if it brings
            # a full chunk of overhang inside the existing pin span.
            run = max((dx for dx, _ in profiles[p.y]), default=0)
            overhang = west-p.x+run if prefer_left else p.x+run-east
            if overhang >= 16 and 2*run < east-west:
                prefer_left = not prefer_left
        if inward is not None and abs(len(left)-len(right)) <= 1:
            # A launch near an outer wall can leave the whole group by
            # dozens of blocks. Try its other side, displacing at most one
            # extra flat wire. Keep the old route as the comparison case.
            low, high = inward
            rise = branch_y - 4 - p.y
            run = rise + 2*max(0, (rise-1)//10)
            if p.x+run > high and p.x-run >= low:
                prefer_left = True
                sides[p] = -1
            elif p.x-run < low and p.x+run <= high:
                prefer_left = False
                sides[p] = 1
        if left != right:
            sides[p] = -1 if prefer_left else 1
        # A lane displaced to the upper plane now needs its own stair.
        occupied = left if prefer_left else right
        lifted = sorted((direct.pop(key) for key in occupied), key=lambda q:(-q.y,q.x))
        for q in lifted:
            del lanes[q.x,q.y]
        pending.extend(lifted)
    return sides


def parent_escapes(physicals, access, boxes, branch_y, reservations, clock_bits, clock_port_entities,
                   minimum_y, endpoint_bounds, north_lane_limit, bank_ids, direct_runs, stair_sides=None,
                   *, protect_levels=True):
    """Reserve eligible handoffs and place the remaining columns near their peers."""
    from .local_router import _direct_escapes
    direct, targets, banks = {}, {}, {}
    if any(p.y <= minimum_y or p.y > 319 for p in reservations.terminals):
        raise ValueError("parent terminal or support outside build limits")
    front = max((box.max.z for box in boxes), default=None)
    for physical, bank in zip(physicals, bank_ids, strict=True):
        clocks = clock_port_entities if physical.top.startswith("original-io-") else clock_bits
        for net in physical.nets:
            if direct_runs and net.bit not in clocks:
                pair = _candidate(net, access, front, branch_y)
                # A sloping shortcut to an unrelated high export may
                # cross a whole bank of preassigned stairs. In a large
                # level layout keep those paths on the routing plane.
                # The ordinary direct trial still tries them separately.
                if (pair and (not protect_levels or stair_sides is None or len(access)<=128
                              or pair[0].y==pair[1].y)
                        and _reserve(net, *pair, reservations)):
                    direct.update(_direct_escapes(*pair))
                    continue
            pins = [net.source.pos, *(sink.pos for sink in net.sinks)]
            xs = sorted(p.x for p in pins)
            center = (xs[(len(xs)-1)//2] + xs[len(xs)//2]) // 2
            for point in pins:
                targets[point] = center
                banks[point] = bank
    close = stair_sides is not None
    slots = _Columns(2 if close else 3)
    escapes = dict(direct)
    from .tiered_columns import allocate
    columns, stair_sides = allocate(targets, slots, branch_y, stair_sides, boxes)
    groups = {}
    for point in sorted(targets, key=lambda p: (-p.y, p.x, p.z)):
        rise = abs(branch_y - 4 - point.y)
        reach = rise + 2 * max(0, (rise-1)//10)
        side = stair_sides.get(point) if stair_sides else None
        if point in columns:
            groups.setdefault(banks[point], []).append(point)
            continue
        if side:
            links = slots.left if side < 0 else slots.right
            columns[point] = slots.reserve(slots._free(links, point.x + side*reach))
        else:
            columns[point] = slots.take(point.x, reach, targets[point])
        groups.setdefault(banks[point], []).append(point)
    # A lower terminal in one bank must not wall off a higher terminal
    # in another. The prefix pool and column allocation are shared, but
    # keep every domain in its own bounded bank for the trunk assignment.
    # Split the work by elevation before visiting the independent banks.
    if len(groups)>1:
        batches = {}
        for bank,contacts in groups.items():
            for pin in contacts:
                batches.setdefault((-pin.y,bank),[]).append(pin)
    else:
        batches = groups
    for batch in sorted(batches):
        points = batches[batch]
        horizon = len(groups[batch[1]]) if isinstance(batch,tuple) else len(points)
        escapes.update(_plan_escapes(points, branch_y, access=access, minimum_y=minimum_y,
            endpoint_bounds=endpoint_bounds, obstacle_bounds=boxes,
            north_lane_limit=max(128, horizon) if north_lane_limit is None else north_lane_limit,
            reservations=reservations, branch_columns=columns, compact_faces=True, half_pitch=True, close_columns=close))
    return escapes, direct


def interior_tracks(tiles, access, boxes, endpoint_bounds, clock_bits, clock_port_entities):
    """Move data trunks between their landing rows on one shared bank.

    Recheck all stair turns together, including direct wires on lower tiers.
    A shifted track must not lengthen any receiver's path or increase the
    number of horizontal chunks occupied by these routes.
    """
    from .cross_row import _positions
    from .route_timing import delay_reader
    from ..placement_footprint import ChunkFootprint
    spans, fixed, rows, signals, direct = [], set(), [], [], []
    for i, tile in enumerate(tiles):
        if tile.row_offsets:
            return tiles, 0
        clocks = clock_port_entities if tile.physical.top.startswith("original-io-") else clock_bits
        for net in tile.physical.nets:
            if net.bit not in tile.tracks:
                direct.append(net)
                continue
            ends = [tile.escapes[e.pos] for e in (net.source, *net.sinks)]
            if any(e.branch_direction != -1 for e in ends):
                return tiles, 0
            if net.bit in clocks:
                fixed.add(len(rows))
            xs = [e.branch_x for e in ends]
            spans.append((min(xs), max(xs), tuple(e.escape_z for e in ends)))
            rows.append(tile.track_z(net.bit))
            signals.append((i, net))
    proposed = _positions(spans, rows, fixed, separation=3, pitch=tiles[0].row_pitch if tiles else 4)
    moved = sum(a != b for a, b in zip(rows, proposed, strict=True))
    if not moved:
        return tiles, 0

    obstacles = (op for tile in tiles for op in tile.physical._iter_local_placements("domain-native"))
    reservations = _PrefixReservations((p for tile in tiles for p in tile.escapes), obstacles)
    for net in direct:
        a, b = sorted((net.source.pos, net.sinks[0].pos), key=lambda p: p.z)
        if not _reserve(net, a, b, reservations):
            return tiles, 0
    original = {p: e for tile in tiles for p, e in tile.escapes.items() if e.branch_direction}
    targets = {ep.pos: z for (_, net), z in zip(signals, proposed, strict=True)
               for ep in (net.source, *net.sinks)}
    try:
        revised = _plan_escapes(original, tiles[0].branch_y, access=access,
            minimum_y=max(t.physical.minimum_build_y for t in tiles),
            endpoint_bounds=endpoint_bounds, obstacle_bounds=boxes, reservations=reservations,
            track_targets=targets, compact_faces=True, north_lane_limit=1,
            branch_columns={p: e.branch_x for p, e in original.items()},
            delivery_runs={p: abs(e.escape_z-p.z) for p, e in original.items()})
    except ValueError:
        return tiles, 0
    for p, e in original.items():
        if revised[p] != replace(e, branch_direction=1 if targets[p] > e.escape_z else -1):
            return tiles, 0

    trial = tuple(replace(t, tracks=dict(t.tracks),
        escapes={p: revised.get(p, e) for p, e in t.escapes.items()}) for t in tiles)
    for (i, net), z, old in zip(signals, proposed, rows, strict=True):
        if z == old:
            continue
        trial[i].tracks[net.bit] = (z - trial[i].track_base_z) // trial[i].row_pitch
        before, after = delay_reader(tiles[i])(net), delay_reader(trial[i])(net)
        if any(y.ticks > x.ticks for x, y in zip(before, after, strict=True)):
            return tiles, 0

    def occupied(group):
        fp = ChunkFootprint()
        for tile in group:
            fp.add_tile(tile)
        return sum(mask.bit_count() for mask in fp.regions.values())

    return (trial, moved) if occupied(trial) <= occupied(tiles) else (tiles, 0)
