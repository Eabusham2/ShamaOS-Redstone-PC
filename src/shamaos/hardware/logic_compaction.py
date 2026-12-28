"""Compare a bounded set of rigid logic layouts after real parent routing."""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations, permutations

from . import bounded_facade as facade
from .io_compaction import _measure
from .local_router import ClockCapacityError
from .partition_placement import PlacementError
from ..model import Vec3


# Empty layers between complete literal envelopes. Keep the climbing wire's
# headroom and the layer above it clear, even at a tier boundary.
_VERTICAL_GAP = 2
_HORIZONTAL_GAP = 4


def _contacts(context, cid, children):
    """Collect each child contact once, in the child's local frame."""
    nets = defaultdict(list)
    for link in context.links_by_cluster[cid]:
        end = link["source"] if link["sink"]["cluster"] == cid else link["sink"]
        key = end["cluster"]
        if key in children:
            child = children[key]
            point = child.terminals[end["terminal_id"]]
            if point.z != child.bounds.max.z:
                return None
            nets[link["bit"]].append((key, point.x - child.bounds.min.x, point.y - child.bounds.min.y))
    return tuple(nets.values())


def _baseline_rows(baseline):
    rows = defaultdict(lambda: defaultdict(list))
    for child in baseline.children:
        rows[child.bounds.max.z][child.bounds.min.x].append((child.bounds.min.y, child.cluster_id))
    return tuple(tuple(tuple(cid for _, cid in sorted(row[x])) for x in sorted(row))
                 for _, row in sorted(rows.items()))


def _courtyard(baseline):
    """Keep space for the longest actual south escape of a rear row."""
    front = max(child.bounds.max.z for child in baseline.children)
    run = max((escape.escape_z - p.z for tile in baseline.modules.values()
               for p, escape in tile.escapes.items() if p.z < front), default=0)
    return max(16, run + _HORIZONTAL_GAP)


def _positions(rows, sizes, row_gap, capacity):
    # South-align every stack in its row. Stairs from lower tiers can emerge
    # beyond all the boxes instead of having to climb inside a taller child.
    origins = {}
    z = 0
    for row in rows:
        z += max(sizes[key].z for stack in row for key in stack)
        x = 0
        for stack in row:
            y = 0
            for key in stack:
                size = sizes[key]
                if y + size.y > capacity:
                    return None
                origins[key] = Vec3(x, y, z - size.z)
                y += size.y + _VERTICAL_GAP
            x += max(sizes[key].x for key in stack) + _HORIZONTAL_GAP
        z += row_gap
    return origins


def _score(origins, sizes, nets, *, rise_offset=10):
    """Estimate stair runs and connected X spans, solely to rank routing trials."""
    width = max(p.x + sizes[key].x for key, p in origins.items())
    height = max(p.y + sizes[key].y for key, p in origins.items())
    depth = max(p.z + sizes[key].z for key, p in origins.items())
    wire = span = 0
    for pins in nets:
        xs = []
        for key, dx, dy in pins:
            p = origins[key]
            rise = height - 1 + rise_offset - (p.y + dy)
            run = rise + 2 * ((rise - 1) // 10)
            wire += run
            xs.append(p.x + dx + run)
        span += max(xs) - min(xs)
        width = max(width, max(xs) + 1)
    return (wire + span + 1) * width * depth, span, width * depth


def _align_stack(origins, sizes, nets):
    """Slide narrower tiers inside the widest tier's footprint.

    Start with centered tiers. Each contact on a moving tier then votes
    for the offset that would align it with another endpoint. The median
    minimizes total pair distance with the other tiers held fixed.
    """
    width = max(size.x for size in sizes.values())
    slack = {key: width - size.x for key, size in sizes.items()}
    if not any(slack.values()):
        return
    centered = {key: point.offset(dx=slack[key] // 2) for key, point in origins.items()}
    if centered != origins:
        yield "center", centered
    moved = centered.copy()
    for key, point in centered.items():
        if not slack[key]:
            continue
        targets = sorted(moved[other].x + offset - dx
                         for pins in nets for owner, dx, _ in pins if owner == key
                         for other, offset, _ in pins if other != key)
        if targets:
            x = max(0, min(slack[key], targets[len(targets)//2]))
            moved[key] = Vec3(x, point.y, point.z)
    if moved != centered and moved != origins:
        yield "contacts", moved


def _shortlist(context, cid, children, baseline, maximum_y, nets):
    sizes = {key: child.bounds.size for key, child in children.items()}
    capacity = maximum_y - context.route_height(cid) - context.minimum_y + 1
    current = _baseline_rows(baseline)
    gap = _courtyard(baseline) if len(current) > 1 else 0
    banked = context.prefix_options(cid).get("prefix_banks", 1) > 1
    large = len(context.links_by_cluster[cid]) > 256 or baseline.unique_blocks >= 1_000_000
    ids = tuple(children)
    n = len(ids)
    # Above four children avoid factorial searches. Sorting by contact count
    # gives the busiest children a chance to escape from an upper tier.
    if n <= 4 and not large:
        orders = permutations(ids)
    else:
        uses = Counter(key for pins in nets for key, _, _ in pins)
        orders = (ids, ids[::-1], tuple(sorted(ids, key=lambda key: (uses[key], -sizes[key].y, key))))

    def layouts():
        yield current
        for order in orders:
            for count in range(n if banked else 1, n + 1):
                # Distribute complete children evenly over the available stacks.
                yield (tuple(order[i * n // count:(i + 1) * n // count] for i in range(count)),)

    previous = {c.cluster_id: c.bounds.min for c in baseline.children}
    best = {}
    for rows in layouts():
        origins = _positions(rows, sizes, gap, capacity)
        if origins is None or all(p.offset(dy=context.minimum_y) == previous[k] for k, p in origins.items()):
            continue
        score = _score(origins, sizes, nets, rise_offset=4 if getattr(context, "low_profile", False) else 10)
        shape = len(rows), len(rows[0])
        if shape not in best or (score, rows) < best[shape][:2]:
            best[shape] = score, rows, origins

    def candidates():
        # Preserve the earlier layouts and bound the large-parent search.
        for score, rows, origins in sorted(best.values())[:1 if large else 3]:
            yield score, rows, origins, None
        if not large and n <= 4 and getattr(context, "dense_logic", False) and (1, 1) in best:
            # Narrow tiers can slide only inside their common stack. Try at
            # most two offsets after the normal row and clock trials.
            _, rows, initial = best[1, 1]
            for alignment, shifted in _align_stack(initial, sizes, nets):
                score = _score(shifted, sizes, nets, rise_offset=4 if context.low_profile else 10)
                yield score, rows, shifted, alignment

    for score, rows, origins, alignment in candidates():
        stacks = [list(stack) for row in rows for stack in row]
        packing = {"horizontal_layout": "compact-logic", "south_aligned": True,
                   "horizontal_columns": max(map(len, rows)), "horizontal_stacks": len(stacks),
                   "stacked_child_ids": stacks, "vertical_tiers": max(map(len, stacks)),
                   "child_heights": [size.y for size in sizes.values()],
                   "reserved_maximum_child_y": maximum_y - context.route_height(cid),
                   "vertical_gap": _VERTICAL_GAP, "horizontal_gap": _HORIZONTAL_GAP,
                   "row_gap": gap if len(rows) > 1 else 0, "estimated_trunk_span": score[1]}
        if alignment:
            packing["tier_alignment"] = alignment
        yield origins, packing


def _check_clocks(context, cid, clocks):
    counts = Counter()
    pending = [cid]
    while pending:
        key = pending.pop()
        pending.extend(context.clusters[key]["children"])
        for bit, sinks in context.clock_sinks_by_leaf.get(key, {}).items():
            counts[bit] += len(sinks)
    if {bit: record["clock_leaves"] for bit, record in clocks.items()} != dict(counts):
        raise PlacementError("compacted logic lost a planned clock sink")


def _route(context, cid, children, maximum_y, origins, packing, padding):
    # Always clone, including a zero offset. A failed match must not modify
    # the donor's overrides or the winning trial's deferred clock inventory.
    packed = []
    for key, point in origins.items():
        child = children[key]
        start = child.bounds.min
        packed.append(child.translated(Vec3(point.x - start.x, context.minimum_y + point.y - start.y,
                                            point.z - start.z)))
    if origins.keys() != children.keys() or any(a.bounds.intersects(b.bounds) for a, b in combinations(packed, 2)):
        raise PlacementError("compacted logic dropped or overlapped a child")
    try:
        node = facade._connect_parent(context, cid, tuple(packed), maximum_y, packing,
                                      clock_padding=padding)
        clocks = facade._match_subtree(context, node)
    except (PlacementError, ClockCapacityError):
        return None
    _check_clocks(context, cid, clocks)
    for link in context.links_by_cluster[cid]:
        a, b = link["source"], link["sink"]
        other = b if a["cluster"] == cid else a
        if other["cluster"] in children:
            contact = node.shared_contacts.get(link["id"])
            if (contact is None or contact["bit"] != link["bit"]
                    or contact["position"] != node.terminals.get(a["terminal_id"])
                    or contact["position"] != node.terminals.get(b["terminal_id"])):
                raise PlacementError("compacted logic changed a shared contact")
    if padding:
        node.packing["clock_padding_blocks"] = padding
    return node


def try_compact_logic(context, cid, children, maximum_y, *, fallback):
    """Return a clock-matched logic parent or the original routed fallback.

    Both ordinary and deferred children stay in their native representation.
    Measure the real horizontal chunk union, including translated descendants.
    """
    has_ports = cid in context.port_ancestors or any(child.ports or child.exposed_ports for child in children)
    if (not context.compact_routes or len(children) < 2 or
            (has_ports and not getattr(context, "dense_logic", False))):
        return fallback(context, cid, children, maximum_y)
    ids = context.clusters[cid]["children"]
    by_id = {child.cluster_id: child for child in children}
    if len(by_id) != len(children) or by_id.keys() != set(ids):
        raise PlacementError("logic compaction requires each planned child exactly once")
    baseline = fallback(context, cid, children, maximum_y)
    nets = _contacts(context, cid, by_id)
    if nets is None:
        return baseline

    winner, before, best = baseline, None, None
    padding = baseline.packing.get("clock_padding_blocks", 0)
    for origins, packing in _shortlist(context, cid, by_id, baseline, maximum_y, nets):
        candidate = _route(context, cid, by_id, maximum_y, origins, packing, padding)
        if candidate is None or candidate.unique_blocks > baseline.unique_blocks:
            continue
        if "tier_alignment" in packing and candidate.unique_blocks > winner.unique_blocks:
            continue
        if (candidate.terminals.keys() != baseline.terminals.keys()
                or candidate.shared_contacts.keys() != baseline.shared_contacts.keys()):
            raise PlacementError("compacted logic changed its boundary contact inventory")
        if has_ports and (candidate.ports.keys() != baseline.ports.keys()
                          or candidate.exposed_ports.keys() != baseline.exposed_ports.keys()
                          or candidate.facade_contacts.keys() != baseline.facade_contacts.keys()
                          or any(p.z != candidate.bounds.max.z for p in candidate.exposed_ports.values())):
            raise PlacementError("mixed compact layout changed its port inventory or buried a contact")
        if before is None:
            before = best = _measure(baseline)
        after = _measure(candidate)
        if after[0] <= before[0] and after < best and (not has_ports or after[2] <= before[2]):
            candidate.packing.update(baseline_occupied_chunks=before[0], baseline_unique_blocks=before[1],
                                     occupied_chunks=after[0])
            winner, best = candidate, after
    return winner


def _clock_fit(plan, before, after):
    """Check the whole register path where a group is a complete graph."""
    from .register_timing import analyze_register_timing

    a, b = (analyze_register_timing(plan, node) for node in (before, after))
    return (a["complete"] and b["complete"] and a["registers"] == b["registers"]
            and b["hold_ok"] is not False
            and (b["minimum_clock_period_ticks"] or 0) <= (a["minimum_clock_period_ticks"] or 0))


def _handoff_cost(node):
    """Partial trees have no complete path report. Bound the new parent wires."""
    from .route_timing import delay_reader

    peak = total = 0
    for tile in (*node.modules.values(), *node.facade_modules.values()):
        delays = delay_reader(tile)
        for net in tile.physical.nets:
            for arc in delays(net):
                peak = max(peak, arc.ticks)
                total += arc.ticks
    return peak, total


def _better_group(context, baseline, candidate):
    if (baseline.terminals.keys() != candidate.terminals.keys()
            or baseline.exposed_ports.keys() != candidate.exposed_ports.keys()
            or baseline.shared_contacts.keys() != candidate.shared_contacts.keys()
            or baseline.facade_contacts.keys() != candidate.facade_contacts.keys()):
        raise PlacementError("folded gate group changed the contact inventory")
    if candidate.unique_blocks >= baseline.unique_blocks:
        return False
    chunks, _, area = _measure(baseline)
    newer, _, size = _measure(candidate)
    if newer > chunks or size > area:
        return False
    if baseline.cluster_id == context.plan["root_cluster"]:
        return _clock_fit(context.plan, baseline, candidate)
    return all(b <= a for a, b in zip(_handoff_cost(baseline), _handoff_cost(candidate), strict=True))


def _refit(context, child, *, storage):
    from .partition_placement import _fold_row

    if child.children:
        return child
    result = _fold_row(context, child.cluster_id, context.finalize_tracks, child, storage=storage)
    if result is child:
        return child
    return facade.EgressCluster(**vars(result), exposed_ports=dict(result.ports))


def fold_group(context, children, connect):
    """Refit gate pins only after routing their enclosing wiring as well.

    A join consumes its child dictionaries. Work on copies only in bounded
    groups with immediate gate rows and at most one other joined level.
    """
    if (not getattr(context, "dense_logic", False) or not context.compact_routes
            or len(children) > 4 or sum(child.unique_blocks for child in children) >= 1_000_000
            or not any(not c.children and context.clusters[c.cluster_id]["cell_ids"] for c in children)
            or any(len(c.children) > 4 or any(g.children for g in c.children) for c in children)):
        return connect(children)

    original = blocked = None
    for storage in (True, False):
        rows = tuple(_refit(context, child, storage=storage) for child in children)
        if all(a is b for a, b in zip(rows, children, strict=True)):
            continue
        if original is None and blocked is None:
            try:
                original = connect(tuple(c.translated(Vec3(0, 0, 0)) for c in children))
            except (PlacementError, ClockCapacityError) as error:
                blocked = error
        retry = storage and any(tile.physical.folded_registers for row in rows for tile in row.modules.values())
        # The data-only pass must see the same unchanged clocked input rows.
        if retry:
            rows = tuple(row.translated(Vec3(0, 0, 0)) if row is old else row
                         for row, old in zip(rows, children, strict=True))
        try:
            candidate = connect(rows)
        except (PlacementError, ClockCapacityError):
            pass
        else:
            if original is None or _better_group(context, original, candidate):
                return candidate
        if not retry:
            break
    if blocked is not None:
        raise blocked
    return original if original is not None else connect(children)


def fold_root_leaf(context, node):
    """A standalone row needs no parent but still has a complete clock path."""
    if (not getattr(context, "dense_logic", False) or not context.compact_routes or
            node.cluster_id != context.plan["root_cluster"]):
        return node
    for storage in (True, False):
        candidate = _refit(context, node, storage=storage)
        if candidate is not node and _better_group(context, node, candidate):
            return candidate
    return node
