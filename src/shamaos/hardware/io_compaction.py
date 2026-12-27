"""Optional root placement of complete I/O subtrees near their logic contacts."""
from __future__ import annotations

from collections import defaultdict
from itertools import permutations
from statistics import median_low

from . import bounded_facade as facade
from .deferred_translation import _Trial
from .local_router import ClockCapacityError
from .partition_placement import PlacementError
from ..model import Vec3
from ..placement_footprint import ChunkFootprint


_GAP = 16


def _port_group(context, cid):
    """Return the planned port inventory, or None for a group with logic."""
    ports = set()
    pending = [cid]
    while pending:
        record = context.clusters[pending.pop()]
        if record["cell_ids"]:
            return None
        ports.update(record["port_ids"])
        pending.extend(record["children"])
    return ports


def _contacts(context, cid, children):
    """One child-relative boundary contact per signal and incident subtree."""
    by_id = {child.cluster_id: child for child in children}
    nets = defaultdict(dict)
    for link in context.links_by_cluster[cid]:
        end = link["source"] if link["sink"]["cluster"] == cid else link["sink"]
        child = by_id[end["cluster"]]
        point = child.terminals[end["terminal_id"]]
        pins = nets[link["bit"]]
        if child.cluster_id in pins or point.z != child.bounds.max.z:
            raise PlacementError("root signal has a repeated or buried child contact")
        pins[child.cluster_id] = point.x - child.bounds.min.x
    return tuple(nets.values())


def _span(nets, left):
    total = 0
    for pins in nets:
        xs = [left[cid] + x for cid, x in pins.items()]
        total += max(xs) - min(xs)
    return total


def _fit_order(core, order, widths, nets, gap=_GAP):
    """Minimize actual terminal X spans for one fixed order of rigid groups.

    Subtracting the widths and gaps to the left turns non-overlap into
    nondecreasing offsets. A core-to-group connection contributes an absolute
    distance, minimized at the median. For fanout only the leftmost and
    rightmost port groups contribute, one side of that distance each.
    """
    left = {core: 0}
    cursor = 0
    for cid in order:
        left[cid] = cursor
        cursor += widths[cid] + gap
    slack = widths[core] - (cursor - gap)
    lo, hi = min(0, slack), max(0, slack)
    ranks = dict.fromkeys(order, 0)
    knots = {cid: [] for cid in order}
    for pins in nets:
        touched = [cid for cid in order if cid in pins]
        first, last = touched[0], touched[-1]
        ranks[first] += 1
        if core in pins:
            for cid in (first, last):
                knots[cid].append(pins[core] - left[cid] - pins[cid])
        else:
            # A direct port-to-port signal has constant slopes -1 and +1.
            ranks[last] -= 1

    # Pool adjacent groups whose preferred offsets would overlap. The slope
    # of each pooled cost starts at -rank and rises by one at every knot.
    # A wider port row can slide over the core but needs no internal slack.
    pools = []
    for cid in order:
        members, rank, values = [cid], ranks[cid], knots[cid]
        while True:
            x = lo if rank <= 0 else hi if rank > len(values) else sorted(values)[rank - 1]
            x = max(lo, min(hi, x))
            if not pools or (slack >= 0 and pools[-1][0] <= x):
                break
            _, previous, weight, targets = pools.pop()
            members.extend(previous)
            rank += weight
            values.extend(targets)
        pools.append((x, members, rank, values))
    for x, members, _, _ in pools:
        for cid in members:
            left[cid] += x
    return left


def _front_offsets(core, ports, widths, nets, gap=_GAP):
    # The production arity gives at most three port subtrees. Bound the
    # permutation search for unusual higher arities using median centers.
    if len(ports) <= 4:
        orders = permutations(ports)
    else:
        def center(cid):
            xs = [pins[core] - pins[cid] for pins in nets if core in pins and cid in pins]
            return (median_low(xs) if xs else 0) + widths[cid] // 2, cid

        orders = [tuple(sorted(ports, key=center))]
    choices = []
    for order in orders:
        left = _fit_order(core, order, widths, nets, gap)
        choices.append((_span(nets, left), order, left))
    return min(choices)


def _clearances(core, nets, height):
    # The parent stair climbs to roof + 10, with a two-block refresh after
    # each ten-block rise. Estimate overlapping stair lanes on the core face.
    rise = height + 8
    run = rise + 2 * max(0, (rise + 9) // 10 - 1)
    xs = sorted(pins[core] for pins in nets if core in pins)
    start = peak = 0
    for i, x in enumerate(xs):
        while xs[start] + run + 6 < x:
            start += 1
        peak = max(peak, i - start + 1)
    tight = ((6 * peak + 8 + 15) // 16) * 16
    return tuple(sorted({tight, tight + 16, 512}))


def _measure(root):
    """Measure the actual union, including every translated descendant.

    Clock matching replaces dust and repeaters in place. Visit the original
    tiles at the trial offset without consuming or resetting matched clocks.
    """
    footprint = ChunkFootprint()
    for child in root.children:
        if isinstance(child, _Trial):
            footprint.add_cluster(child.node, child.delta)
        else:
            footprint.add_cluster(child)
    for tile in (*root.modules.values(), *root.facade_modules.values()):
        footprint.add_tile(tile)
    size = root.bounds.size
    return (footprint.report()["occupied_horizontal_chunks"], root.unique_blocks, size.x * size.z)


def _check_inventories(context, node, clocks):
    expected = defaultdict(int)
    for by_bit in context.clock_sinks_by_leaf.values():
        for bit, sinks in by_bit.items():
            expected[bit] += len(sinks)
    if {bit: record["clock_leaves"] for bit, record in clocks.items()} != expected:
        raise PlacementError("compacted root lost a clock sink")
    ports = {entity for child in node.children for entity in child.ports}
    if (ports != node.ports.keys() or ports != node.exposed_ports.keys()
            or any(p.z != node.bounds.max.z for p in node.exposed_ports.values())):
        raise PlacementError("compacted root lost an original I/O contact")


def _io_shelf(context, cid, children, maximum_y):
    """Place a single strip of port groups over one or more logic groups.

    Each original port can now emerge straight out of the front face. Keep
    the logic groups side by side, with their roofs at the same height, so
    a short group does not need a long stair to the shared routing plane.
    """
    ports = tuple(c.cluster_id for c in children if c.exposed_ports)
    logic = tuple(c.cluster_id for c in children if not c.exposed_ports)
    if not ports or not logic or len(children) > 4:
        return None
    sizes = {c.cluster_id: c.bounds.size for c in children}
    top = max(sizes[key].y for key in logic)
    ceiling = top + 2 + max(sizes[key].y for key in ports)
    if context.minimum_y + ceiling - 1 + context.route_height(cid) > maximum_y:
        return None
    nets = _contacts(context, cid, children)
    # Only ranking uses the center of a multi-logic fanout. Evaluate the
    # total span with every real tap before selecting a routing trial.
    choices = []
    widths = {key: sizes[key].x for key in ports}
    for order in permutations(logic):
        left, x = {}, 0
        for key in order:
            left[key] = x
            x += sizes[key].x + 4
        widths[None] = x - 4
        grouped = []
        for pins in nets:
            io = {k: p for k, p in pins.items() if k in ports}
            if io:
                xs = [p + left[k] for k, p in pins.items() if k in left]
                if xs:
                    io[None] = (min(xs) + max(xs)) // 2
                grouped.append(io)
        _, port_order, starts = _front_offsets(None, ports, widths, grouped, gap=4)
        left.update({k: starts[k] for k in ports})
        choices.append((_span(nets, left), order, port_order, left))
    span, order, port_order, left = min(choices)
    packed = []
    for child in children:
        key = child.cluster_id
        height = ceiling if key in ports else top
        packed.append(child.translated(Vec3(left[key] - child.bounds.min.x,
            context.minimum_y + height - 1 - child.bounds.max.y, -child.bounds.max.z)))
    packing = dict(horizontal_layout="stacked-io", vertical_gap=2, horizontal_gap=4,
                   io_group_order=list(port_order), logic_group_order=list(order), io_terminal_x_span=span)
    try:
        node = facade._connect_parent(context, cid, tuple(packed), maximum_y, packing)
        clocks = facade._match_subtree(context, node)
    except (PlacementError, ClockCapacityError):
        return None
    _check_inventories(context, node, clocks)
    return node


def _route(context, cid, children, maximum_y, clearances):
    if (cid != context.plan["root_cluster"] or not context.compact_routes
            or context.front_io_row):
        return None
    if sorted(c.cluster_id for c in children) != sorted(context.clusters[cid]["children"]):
        raise PlacementError("root I/O compaction requires every planned child exactly once")
    logic = [c for c in children if not c.exposed_ports]
    ports = [c for c in children if c.exposed_ports]
    if len(logic) != 1 or not ports:
        return None
    core = logic[0]
    key = core.cluster_id
    height = max(c.bounds.size.y for c in children)
    if (_port_group(context, key) is not None
            or context.minimum_y + height - 1 + context.route_height(cid) > maximum_y):
        return None
    for child in ports:
        expected = _port_group(context, child.cluster_id)
        if expected is None:
            return None
        if (expected != child.exposed_ports.keys() or expected != child.ports.keys()
                or any(p.z != child.bounds.max.z for p in child.exposed_ports.values())):
            raise PlacementError("root I/O subtree has an incomplete or buried port inventory")
    nets = _contacts(context, cid, children)
    crossings = sum(len(pins) - 1 for pins in nets if key in pins)
    if not crossings:
        return None
    widths = {c.cluster_id: c.bounds.size.x for c in children}
    span, order, left = _front_offsets(key, tuple(c.cluster_id for c in ports), widths, nets)
    row, x = {}, 0
    for child in children:
        row[child.cluster_id] = x
        x += ((child.bounds.size.x + _GAP + 15) // 16) * 16
    row_span = _span(nets, row)
    depth = max(c.bounds.size.z for c in ports)
    for gap in _clearances(key, nets, height) if clearances is None else clearances:
        # Screen out short rows where the added north-south crossings would
        # consume the expected savings. Only real wiring can establish size.
        if span + crossings * (depth + gap) >= row_span:
            continue
        front = core.bounds.max.z + gap + depth
        packed = tuple(child.translated(Vec3(
            core.bounds.min.x + left[child.cluster_id] - child.bounds.min.x,
            context.minimum_y - child.bounds.min.y,
            0 if child is core else front - child.bounds.max.z)) for child in children)
        packing = {"horizontal_layout": "front-median-io", "io_row_clearance": gap,
                   "io_group_order": list(order), "io_terminal_x_span": span,
                   "row_terminal_x_span": row_span}
        try:
            candidate = facade._connect_parent(context, cid, packed, maximum_y, packing)
            clocks = facade._match_subtree(context, candidate)
        except (PlacementError, ClockCapacityError):
            # Discard failed clock inventories before another translation.
            candidate = packed = None
            continue
        _check_inventories(context, candidate, clocks)
        return candidate
    return None


def try_compact_io(context, cid, children, maximum_y, *, clearances=None, baseline=None, fallback=None):
    """Try a root I/O row without growing either occupied chunks or blocks.

    With a routed baseline (or the default facade placement), return a strict
    improvement or None. With a fallback parent callable, return the winner
    directly, including the fallback on ineligible or obstructed roots.
    The caller materializes deferred translations and runs the graph and
    facade audits as usual.
    """
    if baseline is not None and fallback is not None:
        raise ValueError("supply a routed baseline or a fallback parent, not both")
    if clearances is not None:
        clearances = tuple(clearances)
        if any(type(gap) is not int or gap < _GAP for gap in clearances):
            raise ValueError("I/O corridor must be an integer of at least 16 blocks")
    if baseline is not None and (baseline.cluster_id != cid or
            sorted(c.cluster_id for c in baseline.children) != sorted(c.cluster_id for c in children)):
        raise PlacementError("baseline does not belong to the same root and children")
    candidate = _route(context, cid, children, maximum_y, clearances)
    if (getattr(context, "dense_logic", False) and context.compact_routes
            and cid == context.plan["root_cluster"] and clearances is None):
        shelf = _io_shelf(context, cid, children, maximum_y)
        if shelf is not None and (candidate is None or _measure(shelf) < _measure(candidate)):
            candidate = shelf
    if candidate is None:
        return None if fallback is None else fallback(context, cid, children, maximum_y)
    if baseline is None:
        parent = fallback if fallback is not None else facade._parent
        try:
            baseline = parent(context, cid, children, maximum_y)
        except (PlacementError, ClockCapacityError):
            # The normal packing had no routable layout.
            return candidate
    before, after = _measure(baseline), _measure(candidate)
    if after[0] > before[0] or after[1] > before[1] or after >= before:
        return baseline if fallback is not None else None
    candidate.packing.update(baseline_occupied_chunks=before[0], baseline_unique_blocks=before[1],
                             occupied_chunks=after[0])
    return candidate
