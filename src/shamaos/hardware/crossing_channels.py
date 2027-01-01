"""Pack a processor's cross-row X rails without changing its logic or pin lanes.

Keep the constrained fanouts in order. Other signals can cross anywhere
between the two landings, or just outside the gap when the route budget
permits a reversed turn. All domains share one clearance calendar.
"""
from __future__ import annotations

from dataclasses import replace

from ..model import Vec3
from . import bounded_facade as facade, io_compaction
from .deferred_translation import _move_owned
from .interior_rows import _refresh
from .leaf_clearance import shorten
from .partition_placement import PlacementError
from .processor_array import _preserves_links
from .processor_channels import _isolate, _turns
from .processor_gap import _move_tile, _spacing


def _mask(low, high):
    """A bit for each available Z row in this inclusive range."""
    low = max(0, low)
    return (1 << (high+1))-(1 << low) if low <= high else 0


def _limits(run, rear, distance, clock=False):
    old, ends = run
    low, high = 0, max(q[1] for q in ends)+distance
    for face, landing, _, sign in ends:
        now = landing+(distance if face == rear else 0)
        if sign < 0:
            high = min(high, now-12)
        else:
            low = max(low, now+12)
    # A row past both taps changes the length of their path twice as
    # quickly as it moves. Reserve repeater phase on unequal translations.
    first = distance if ends[0][0] == rear else 0
    for face, _, _, sign in ends[1:]:
        last = distance if face == rear else 0
        pivot = old+(first+last)//2
        if sign == ends[0][3]:
            guard = 0 if first == last else min(6, distance//2)
            if sign < 0:
                low = max(low, pivot+guard)
            else:
                high = min(high, pivot-guard)
        elif first == last:
            low, high = max(low, pivot), min(high, pivot)
    if clock:
        low, high = max(low, old+distance), min(high, old+distance)
    return low, high


def _fixed(runs, rear, distance, clock):
    """Conserve tap order and the matched four-block phase of the clock."""
    prior = _spacing(runs)
    low, high = {}, {}
    for k, neighbors in prior.items():
        a,b = _limits(runs[k], rear, distance, k == clock)
        for j, gap in neighbors:
            a = max(a, low[j]+gap)
        if a > b:
            raise PlacementError("insufficient clearance for a constrained processor fanout")
        low[k], high[k] = a,b
    placed = {}
    for k in reversed(prior):
        z = high[k] if sum(p[3] for p in runs[k][1]) < 0 else low[k]
        placed[k] = z
        for j, gap in prior[k]:
            high[j] = min(high[j], z-gap)
    return placed


def _span(ends):
    xs = [p[2] for p in ends]
    return min(xs), max(xs), [p[2] for p in ends if p[3] < 0], [p[2] for p in ends if p[3] > 0]


def _pitch(a, b):
    """Use the closer pitch only when neither facing bend can reach its neighbor."""
    x,y,north,_ = a
    u,v,_,south = b
    if x > v+2 or u > y+2:
        return 0
    near = any(u-2 <= p <= v+2 for p in north) or any(x-2 <= p <= y+2 for p in south)
    return 3 if near else 2


def _outside(ends, can_turn, rear, distance, face):
    # Leave a full turn and a refresh allowance. Each extra block outside
    # the pair adds two steps to the straight-through path.
    back = [e+distance for p,e,_,_ in ends if p == rear]
    front = [e for p,e,_,_ in ends if p != rear]
    reach = distance//2-6
    rows = 0
    if all(ok for ok, p in zip(can_turn, ends, strict=True) if p[0] == rear):
        rows |= _mask(max(back)-reach, min(back)-12)
    if all(ok for ok, p in zip(can_turn, ends, strict=True) if p[0] != rear):
        rows |= _mask(max(front)+12, min(face-4, min(front)+reach))
    return rows, back, front


def _bits(mask, *, late):
    """Return one outer edge of the occupied bit range."""
    return mask.bit_length()-1 if late else (mask & -mask).bit_length()-1


def _assign(runs, turns, rear, distance, face, clock, *, banked):
    free = {k:v for k,v in runs.items() if k != clock
            and all((p == rear) == (s > 0) for p,_,_,s in v[1])
            and all(e[3] != v[1][0][3] for e in v[1][1:])}
    fixed = {k:v for k,v in runs.items() if k not in free}
    occupied = _fixed(fixed, rear, distance, clock)
    spans = {k:_span(v[1]) for k,v in runs.items()}
    options, outside, banks = {}, {}, {}
    neighbors = {k:[] for k in free}
    for k,v in free.items():
        middle = _mask(*_limits(v, rear, distance))
        extra, back, front = _outside(v[1], turns[k], rear, distance, face)
        for j,z in occupied.items():
            before = _pitch(spans[k], spans[j])
            if not before:
                continue
            after = _pitch(spans[j], spans[k])
            middle &= ~_mask(z-before+1, z+after-1)
            extra &= ~_mask(z-2, z+2)
        if extra:
            outside[k] = extra
            banks[k] = back, front
        options[k] = middle
        for j in free:
            if j >= k:
                continue
            before = _pitch(spans[k], spans[j])
            if before:
                after = _pitch(spans[j], spans[k])
                neighbors[j].append((k, before, after))
                neighbors[k].append((j, after, before))

    def width(k):
        start,end = spans[k][:2]
        return end-start

    # With two prefix banks free wide intervals first. In one bank give
    # precedence to the turns with the fewest alternate rows.
    def priority(k):
        if banked:
            return -width(k), k
        return outside[k].bit_count(), -len(neighbors[k])

    for k in sorted(outside, key=priority):
        mask = outside[k]
        if not mask:
            continue
        back, front = banks[k]
        north = mask & ((1 << min(back))-1)
        south = mask ^ north
        choices = []
        if north:
            z = _bits(north, late=banked)
            choices.append((sum(q-z for q in back), z))
        if south:
            z = _bits(south, late=not banked)
            choices.append((sum(z-q for q in front), z))
        _,z = min(choices)
        occupied[k] = z
        del options[k]
        avoid = ~_mask(z-2, z+2)
        for j,_,_ in neighbors[k]:
            if j in options:
                options[j] &= avoid
            if j in outside:
                outside[j] &= avoid

    # Test both edges of each remaining contiguous interval to limit
    # the number of choices removed from adjacent tracks.
    for k in sorted(options, key=lambda k:(options[k].bit_count(), -width(k))):
        mask = options.pop(k)
        if not mask:
            raise PlacementError("no isolated crossing row remains")
        edges = (mask & ~(mask << 1)) | (mask & ~(mask >> 1))
        contacts = [(j,a,b) for j,a,b in neighbors[k] if j in options]
        choices = []
        while edges:
            z = _bits(edges, late=False)
            edges &= edges-1
            cost = sum((options[j] & _mask(z-a+1, z+b-1)).bit_count() for j,a,b in contacts)
            choices.append((cost, -z if banked else z))
        selected = min(choices)[1]
        z = -selected if banked else selected
        occupied[k] = z
        for j,a,b in contacts:
            options[j] &= ~_mask(z-a+1, z+b-1)
    return occupied


def _routes(core, rear):
    heights = {t.branch_y for t in core.modules.values()}
    if len(heights) != 1 or min(heights) < max(c.bounds.max.y for c in core.children)+6:
        raise PlacementError("expected one shared upper plane")
    runs, clocks, taps = {}, [], {}
    columns = []
    for k,t in core.modules.items():
        if t.lower_bits or t.row_pitch != 4 or t.trunk_y-t.branch_y != 4:
            raise PlacementError("mixed lower planes cannot import a reversed processor turn")
        for net in t.physical.nets:
            ends = (net.source, *net.sinks)
            if net.bit not in t.tracks:
                if any(p.pos.z == rear or p.pos.y != net.source.pos.y or
                       p.pos.y > t.branch_y-6 for p in ends):
                    raise PlacementError("direct processor handoff reaches the moving row")
                continue
            if net.bit in runs:
                raise PlacementError("repeated processor rail")
            arms = []
            for p in ends:
                e = t.escapes[p.pos]
                if (e.early_rise or e.escape_x is not None or e.wall_lead_z is not None
                        or e.branch_direction not in (-1, 1)):
                    raise PlacementError("expected ordinary processor columns")
                columns.append(e.branch_x)
                arms.append((p.pos.z, e.escape_z, e.branch_x, e.branch_direction))
            runs[net.bit] = t.track_z(net.bit), tuple(arms)
            taps[net.bit] = tuple(p.pos for p in ends)
            if net.bit in t.clock_delays:
                clocks.append(net.bit)
    columns.sort()
    if len(clocks) != 1 or any(b-a < 2 for a,b in zip(columns, columns[1:])):
        raise PlacementError("processor turns require isolated columns and one matched clock")
    permitted = _turns(core.modules, heights.pop())
    turns = {k:tuple(p in permitted for p in pins) for k,pins in taps.items()}
    return runs, turns, clocks[0]


def _route_tile(tile, key, rear, distance, positions, terminals):
    rows = {(key,b):positions[b] for b in tile.tracks}
    trial = _move_tile(tile, key, rear, distance, rows, terminals)
    # A northward reassignment may cross slot zero. Lower the base by
    # complete pitches and compensate all indices, including the clock.
    first = min(rows.values(), default=tile.track_base_z)
    offset = max(0, (tile.track_base_z-first+3)//4)
    if offset:
        trial.track_base_z -= offset*4
        trial.tracks = {k:i+offset for k,i in trial.tracks.items()}
    for net in trial.physical.nets:
        bit = net.bit
        if bit not in trial.tracks:
            continue
        z = positions[bit]
        # Rebuild indices against their actual four-block base. Free
        # crossings can move north as well as south. Preserve clock phase.
        if bit not in tile.clock_delays:
            slot, remainder = divmod(z-trial.track_base_z, 4)
            if slot < 0:
                raise PlacementError("processor rail precedes its track base")
            trial.tracks[bit] = slot
            if remainder:
                trial.row_offsets[bit] = remainder
            else:
                trial.row_offsets.pop(bit, None)
        for p in (net.source, *net.sinks):
            e = trial.escapes[p.pos]
            if abs(z-e.escape_z) < 12:
                raise PlacementError("processor rail lacks a complete landing")
            sign = 1 if z > e.escape_z else -1
            if sign != e.branch_direction:
                if bit in tile.clock_delays:
                    raise PlacementError("processor crossing changed a clock turn")
                trial.escapes[p.pos] = replace(e, branch_direction=sign)
    return trial


def compact(ctx, root):
    """Repack a private, already prewired two-row processor."""
    original = root.bounds.min
    current = shorten(ctx, root)
    circuits = [c for c in current.children if not c.exposed_ports]
    if len(circuits) != 1:
        raise PlacementError("expected a single processor body")
    core = circuits[0]
    faces = sorted({c.bounds.max.z for c in core.children})
    if len(faces) != 2 or len(core.children) != 4 or "row_gap" not in core.packing:
        raise PlacementError("expected four fitted logic groups in two rows")
    rear, front = faces
    reserve = core.packing["row_gap"]
    # Up to 25 four-block steps. Preserve the measured approach reserve
    # behind the nearer pair even when the leaves have become much smaller.
    room = min(c.bounds.min.z for c in core.children if c.bounds.max.z == front)-rear-1-reserve
    distance = 4*min(25, room//4)
    if min(distance, reserve) < 4:
        raise PlacementError("insufficient space to close the processor corridor")
    runs, turns, clock = _routes(core, rear)
    banked = ctx.prefix_options(core.cluster_id).get("prefix_banks", 1) > 1
    rows = _assign(runs, turns, rear, distance, core.bounds.max.z, clock, banked=banked)
    terminals = dict(core.terminals)
    modules = {k:_route_tile(t, k, rear, distance, rows, terminals) for k,t in core.modules.items()}
    moving = {c.cluster_id for c in core.children if c.bounds.max.z == rear}
    shift = Vec3(0, 0, distance)
    children = tuple(c.translated(shift) if c.cluster_id in moving else c for c in core.children)
    contacts = dict(core.shared_contacts)
    for link,v in core.shared_contacts.items():
        if v["parent_cluster"] == core.cluster_id and v["child_cluster"] in moving:
            contacts[link] = dict(v, position=v["position"].offset(dz=distance))
    for child in children:
        terminals.update(child.terminals)
        contacts.update(child.shared_contacts)
    trial = replace(core, children=children, modules=modules, terminals=terminals,
                    shared_contacts=contacts, packing=dict(core.packing, recolored_gap=distance))
    facade._match_subtree(ctx, trial)
    if not _preserves_links(core, trial):
        raise PlacementError("processor crossing lost a receiver or increased a local delay")
    revised = _isolate(ctx, trial)
    if revised.unique_blocks >= core.unique_blocks:
        raise PlacementError("processor crossings failed to reduce physical wiring")
    children = tuple(revised if c is core else c for c in current.children)
    result = _refresh(ctx, current, children)
    io_compaction._check_inventories(ctx, result, facade._match_subtree(ctx, result))
    _move_owned(result, Vec3(0, 0, original.z-result.bounds.min.z), {})
    return result
