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
        if getattr(context, "native_layout", False) and not banked:
            from .tier_packing import interleave
            options = {}
            rise = 4 if context.low_profile else 10
            # Opposed registers expose all operands along their own tier.
            # A graph-cut score alone sees only one net here, the clock.
            # Put the clock port over the middle of the rows and tuck the
            # narrowest row between the two widest. The actual wire audit
            # below still includes every one of the independent data pins.
            if not large and 2 <= n <= 4 and all(not c.children for c in children.values()):
                clocks = [k for k,c in children.items() if c.ports and
                          c.ports.keys() <= context.clock_port_entities and not context.clusters[k]["cell_ids"]]
                data = sorted((k for k in ids if k not in clocks), key=lambda k:(-sizes[k].x,k))
                if len(clocks) == 1 and all(
                        "north-register" in children[k].modules["leaf",k].physical.cell_poses.values() for k in data):
                    order = tuple(data[::2] + data[1::2][::-1] + clocks)
                    rows = ((order,),)
                    origins = _positions(rows, sizes, 0, capacity)
                    if origins:
                        width = max(s.x for s in sizes.values())
                        center = {k:p.offset(dx=(width-sizes[k].x)//2) for k,p in origins.items()}
                        yield _score(center,sizes,nets,rise_offset=rise), rows, center, "registers"
            for _, rows, initial in best.values():
                if not any(len(stack)>1 for row in rows for stack in row):
                    continue
                for label, shifted in interleave(initial, sizes, nets, side_gap=_HORIZONTAL_GAP,
                                                 tier_gap=_VERTICAL_GAP, rise_offset=rise):
                    key = tuple(shifted[k] for k in ids)
                    if all(shifted[k].offset(dy=context.minimum_y)==previous[k] for k in ids):
                        continue
                    score = _score(shifted, sizes, nets, rise_offset=rise)
                    options.setdefault(key, (score, rows, shifted, label))
            yield from sorted(options.values(), key=lambda x:x[0])[:1 if large else 2]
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
        # A shorter clock tree may no longer need the extra delay space
        # reserved by the initial packing. Re-match the real taps first.
        candidate = None
        if padding and getattr(context, "native_layout", False):
            candidate = _route(context, cid, by_id, maximum_y, origins, dict(packing), 0)
        if candidate is None:
            candidate = _route(context, cid, by_id, maximum_y, origins, packing, padding)
        if candidate is None or candidate.unique_blocks > baseline.unique_blocks:
            continue
        if "tier_alignment" in packing and candidate.unique_blocks > winner.unique_blocks:
            continue
        if packing.get("tier_alignment","").startswith("nested"):
            # The same clock tree may now take a different path. Compare
            # every handoff on this parent before replacing a routed row.
            if (candidate.bounds.size.x > winner.bounds.size.x or
                    candidate.bounds.size.z > winner.bounds.size.z or
                    any(a>b for a,b in zip(_handoff_cost(candidate), _handoff_cost(winner), strict=True))):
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


def _better_group(context, baseline, candidate, *, close_gaps=False):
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
    if close_gaps:
        # A shorter row may lose occupied positions by leaving holes.
        # Check the actual signed chunk phase and every literal dimension.
        def unused(node, count):
            lo, hi = node.bounds.min, node.bounds.max
            return (hi.x//16 - lo.x//16 + 1) * (hi.z//16 - lo.z//16 + 1) - count

        a, b = baseline.bounds.size, candidate.bounds.size
        before, after = unused(baseline, chunks), unused(candidate, newer)
        if b.x > a.x or b.z > a.z or b.y > a.y or after > before:
            return False
        candidate.packing = dict(candidate.packing, occupied_chunks=newer,
                                 unused_chunks_before=before, unused_chunks_after=after)
    if baseline.cluster_id == context.plan["root_cluster"]:
        return _clock_fit(context.plan, baseline, candidate)
    return all(b <= a for a, b in zip(_handoff_cost(baseline), _handoff_cost(candidate), strict=True))


def _inset_clock_port(context, root):
    """Place an isolated top clock strip over its sinks, off the outer edge."""
    children = {c.cluster_id: c for c in root.children}
    if root.cluster_id != context.plan["root_cluster"] or len(children) < 2:
        return root
    child = max(root.children, key=lambda c: c.bounds.min.y)
    if (child.children or context.clusters[child.cluster_id]["cell_ids"] or not child.ports
            or not child.ports.keys() <= context.clock_port_entities):
        return root
    others = [c.bounds for c in root.children if c is not child]
    if any(box.max.y + _VERTICAL_GAP >= child.bounds.min.y for box in others):
        return root
    contacts = _contacts(context, root.cluster_id, children)
    if not contacts:
        return root
    key = child.cluster_id
    targets = sorted(children[other].bounds.min.x + offset - dx
                     for pins in contacts for owner, dx, _ in pins if owner == key
                     for other, offset, _ in pins if other != key)
    if not targets:
        return root
    west = min(box.min.x for box in others)
    east = max(box.max.x for box in others) + 1 - child.bounds.size.x
    x = max(west, min(east, targets[len(targets)//2]))
    if east < west or x == child.bounds.min.x:
        return root
    origins = {k: c.bounds.min.offset(dy=-context.minimum_y) for k, c in children.items()}
    origins[key] = origins[key].offset(dx=x-child.bounds.min.x)
    candidate = _route(context, root.cluster_id, children, root.bounds.max.y, origins,
                       dict(root.packing, clock_port_inset=x-child.bounds.min.x), 0)
    if candidate is not None and _better_group(context, root, candidate, close_gaps=True):
        return candidate
    return root


def _refresh_envelope(context, node):
    """Recount the shortened wires and all shared contacts after matching."""
    from .memory import DUST, SUPPORT
    from .packed_parent_union import PackedParentUnion
    from .partition_placement import _leaf_literal_summary

    if not node.children:
        tile, = node.modules.values()
        node.bounds, node.unique_blocks = _leaf_literal_summary(tile)
        return
    for child in node.children:
        _refresh_envelope(context, child)
    # Each parent shares exactly the declared pins and supports with its children.
    touched = {v["position"]: DUST for group in (node.shared_contacts, node.facade_contacts)
               for v in group.values() if v["parent_cluster"] == node.cluster_id}
    touched.update({p.offset(dy=-1): SUPPORT for p in tuple(touched)})
    volume = PackedParentUnion([c.bounds for c in node.children], touched)
    for tile in (*node.modules.values(), *node.facade_modules.values()):
        volume.add_tile(tile)
    union = volume.finish(minimum_y=context.minimum_y, maximum_y=node.bounds.max.y)
    node.bounds = union.bounds
    node.unique_blocks = sum(c.unique_blocks for c in node.children) + union.unique_blocks - union.child_duplicates


def _close_clock_gaps(context, node):
    """Refit the winning small group, preserving a complete fallback."""
    from .track_compaction import clock_row_moves

    node = _inset_clock_port(context, node)
    pending, moves = [node], {}
    while pending:
        item = pending.pop()
        pending.extend(item.children)
        if (item.packing.get("clock_padding_blocks", 0) or
                context.prefix_options(item.cluster_id).get("prefix_banks", 1) > 1):
            continue
        steps = clock_row_moves({**item.modules, **item.facade_modules},
                                context.clock_signals, context.clock_port_entities)
        if steps:
            moves[item.cluster_id] = steps
    if not moves:
        return node

    # When a crowded leaf cannot supply the new clock delay, still test
    # the enclosing branch on its own. Never touch the fallback geometry.
    choices = [moves]
    if node.cluster_id in moves and len(moves) > 1:
        choices.append({node.cluster_id: moves[node.cluster_id]})
    for proposal in choices:
        trial = node.translated(Vec3(0, 0, 0))
        tiles = trial.all_modules() | trial.all_facade_modules()
        moved_clocks = set()
        for steps in proposal.values():
            for key, bit, clock, offset in steps:
                tile = tiles[key]
                if clock:
                    moved_clocks.add(key)
                    tile.tracks[bit] += offset // 4
                    for point in tile._balanced_positions.pop(bit):
                        del tile.overrides[point]
                    del tile.clock_delays[bit]
                else:
                    tile.row_offsets[bit] = tile.row_offsets.get(bit, 0) + offset
        try:
            clocks = facade._match_subtree(context, trial)
            for key in sorted(moved_clocks):
                if key[0] == "domain":
                    facade._check_clock_data_isolation(
                        tiles[key], context.clock_signals, context.minimum_y, node.bounds.max.y)
            _refresh_envelope(context, trial)
        except (PlacementError, ClockCapacityError):
            continue
        _check_clocks(context, node.cluster_id, clocks)
        prior = node.all_modules()
        if any(bit not in tiles[key].clock_delays or
               tiles[key].clock_delays[bit]["balanced_repeater_delay"] > row["balanced_repeater_delay"]
               for key, old in prior.items() for bit, row in old.clock_delays.items()):
            continue
        if _better_group(context, node, trial, close_gaps=True):
            trial.packing["tightened_tracks"] = sum(map(len, proposal.values()))
            return trial
    return node


def _refit(context, child, *, storage):
    from .partition_placement import _fold_row

    if child.children:
        return child
    result = _fold_row(context, child.cluster_id, context.finalize_tracks, child, storage=storage)
    if result is child:
        return child
    return facade.EgressCluster(**vars(result), exposed_ports=dict(result.ports))


def _inward_stairs(context, node):
    """Reconnect one spilling parent at its existing width, depth and clock ceiling."""
    from .leaf_trunks import lower_group

    cid = node.cluster_id
    if (not getattr(context, "native_layout", False) or not node.packing.get("level_exports")
            or not node.packing.get("export_apron") or node.packing.get("clock_padding_blocks")
            or len(context.links_by_cluster[cid]) > 128
            or context.prefix_options(cid).get("prefix_banks", 1) > 1):
        return node
    left = min(c.bounds.min.x for c in node.children) - node.bounds.min.x
    right = node.bounds.max.x - max(c.bounds.max.x for c in node.children)
    if max(left, right) < 16:
        return node
    # Keep the actual packed tiers, using a private copy for counter-
    # balancing. No apron retries or changes to the parent's free space.
    children = tuple(c.translated(Vec3(0,0,0)) for c in node.children)
    packing = {**node.packing, "inward_stairs": True}
    for field in ("lower_data_trunks", "lower_parent_trunks", "tightened_tracks", "prior_group_blocks"):
        packing.pop(field, None)
    try:
        trial = facade._connect_attempt(context, cid, children, node.bounds.max.y, packing,
                                        packing["export_apron"], dense="levels")
        if any(p.z != trial.bounds.max.z for p in trial.exposed_ports.values()) or any(
                p.z != trial.bounds.max.z for t in trial.modules.values()
                for bank in (t.physical.input_ports, t.physical.output_ports)
                for pins in bank.values() for p in pins):
            return node
        clocks = facade._match_subtree(context,trial)
    except (PlacementError, ClockCapacityError):
        return node
    _check_clocks(context, cid, clocks)
    trial = lower_group(context, _close_clock_gaps(context, trial))
    a, b = node.bounds.size, trial.bounds.size
    if b.x >= a.x or b.y > a.y or b.z > a.z or not _better_group(context,node,trial):
        return node
    trial.packing.update(occupied_chunks=_measure(trial)[0], prior_inward_width=a.x)
    return trial


def fold_group(context, children, connect):
    """Refit gate pins only after routing their enclosing wiring as well.

    A join consumes its child dictionaries. Work on copies only in bounded
    groups with immediate gate rows and at most one other joined level.
    """
    if (not getattr(context, "dense_logic", False) or not context.compact_routes
            or len(children) > 4 or sum(child.unique_blocks for child in children) >= 1_000_000
            or any(len(c.children) > 4 or any(g.children for g in c.children) for c in children)):
        return connect(children)

    # A bare clock input above an already joined group is still a real
    # driver. It can have a long approach even when no gate needs refitting.
    can_fold = any(not c.children and context.clusters[c.cluster_id]["cell_ids"] for c in children)
    if not can_fold and not any(c.ports.keys() & context.clock_port_entities for c in children):
        return connect(children)
    chosen = _choose_group(context, children, connect) if can_fold else connect(children)
    from .leaf_trunks import close_leaf_buses, lower_group
    tightened = lower_group(context, _close_clock_gaps(context, chosen))
    return close_leaf_buses(context, _inward_stairs(context, tightened))


def _choose_group(context, children, connect):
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
            node = candidate
            break
    from .leaf_trunks import close_leaf_buses, lower_group
    return close_leaf_buses(context, lower_group(context, _close_clock_gaps(context, node)))
