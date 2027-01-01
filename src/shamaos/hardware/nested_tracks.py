"""Pack X trunks more closely when all taps clear the adjacent trunk.

In a northbound wire the stair reaches the trunk from its south side.
Two neighboring horizontal runs can then share the usual single air gap
if the northern run has no incoming stair above the southern interval.
Within a domain the original three/four-block replay limits still apply.
"""
from __future__ import annotations

from dataclasses import replace
from itertools import permutations

from . import bounded_facade as facade, io_compaction
from .leaf_trunks import _channels, verify_lower_rows
from .local_router import ClockCapacityError
from .middle_wires import _recount
from .partition_placement import PlacementError
from .processor_array import _tails
from .processor_channels import _isolate
from .route_timing import delay_reader


def _separation(keys, taps, pitch):
    """Directed pair spacing, indexed south first and then north."""
    gaps = [bytearray(len(keys)) for _ in keys]
    for i,key in enumerate(keys):
        a,b = min(taps[i]), max(taps[i])
        for j,other in enumerate(keys):
            if min(taps[j]) > b+2 or max(taps[j]) < a-2:
                continue
            near = any(a-2 <= x <= b+2 for x in taps[j])
            gaps[i][j] = pitch if key[0] == other[0] or near else 2
    return gaps


def _order(runs, *, hold, rounds=6):
    """Reorder four consecutive wires at a time with the outside rows fixed."""
    assigned = {}
    for lower in (False, True):
        keys = [key for key in runs if runs[key][3] == lower]
        if not keys:
            continue
        spec = [runs[k] for k in keys]
        old, cap, taps, _, fixed = zip(*spec, strict=True)
        order = sorted(range(len(keys)), key=lambda i: -old[i])
        gaps = _separation(keys, taps, 4 if lower else 3)
        pos = list(old)
        for cycle in range(rounds):
            prior = pos.copy()
            for start in range((-cycle) % 4 - 4, len(keys), 4):
                window = order[max(0, start):start+4]
                if not window:
                    continue
                high, low = {}, {}
                for i in window:
                    if fixed[i] and hold:
                        high[i] = low[i] = old[i]
                        continue
                    before = (pos[q]-gaps[q][i] for q in order[:max(0, start)] if gaps[q][i])
                    after = (pos[q]+gaps[i][q] for q in order[start+4:] if gaps[i][q])
                    high[i] = min(cap[i], min(before, default=cap[i]))
                    low[i] = max(old[i], max(after, default=old[i]))
                winner = best = None
                for sequence in permutations(window):
                    current = {}
                    points = 0
                    for j in sequence:
                        z = high[j]
                        for k,t in current.items():
                            if gaps[k][j]:
                                z = min(z, t-gaps[k][j])
                        if fixed[j]:
                            z -= (z-old[j]) % 4
                        if z < low[j]:
                            break
                        current[j] = z
                        points += z*len(taps[j])
                    else:
                        score = sum(current.values()), min(current.values()), points
                        if best is None or score > best:
                            best, winner = score, current
                if winner is None:
                    return None
                for j,z in winner.items():
                    pos[j] = z
            order.sort(key=lambda j: -pos[j])
            if pos == prior:
                break
        assigned.update(zip(keys, pos, strict=True))
    return assigned


def _runs(ctx, node):
    if not node.modules or node.facade_modules or node.exposed_ports:
        return {}
    if len({t.branch_y for t in node.modules.values()}) != 1:
        return {}
    by = {k:_channels(t) for k,t in node.modules.items()}
    if not all(by.values()):
        return {}
    limit = min(min(s[0] for s in by.values()),
                min(q.escape_z for t in node.modules.values() for q in t.escapes.values())-14)
    result = {}
    for k,t in node.modules.items():
        for net in t.physical.nets:
            b = net.bit
            if b not in t.tracks:
                continue
            taps = tuple(t.escapes[p.pos].branch_x for p in (net.source, *net.sinks))
            lower = b in t.lower_bits
            clock = b in t.clock_delays or b in ctx.clock_signals
            cap = limit if lower else by[k][1][b][2]
            result[k,b] = t.track_z(b), cap, taps, lower, clock
    return result


def _materialize(ctx, node, runs, rows):
    modules = {}
    for k,t in node.modules.items():
        offsets, tracks = dict(t.row_offsets), dict(t.tracks)
        revised = replace(t, tracks=tracks, row_offsets=offsets, overrides=dict(t.overrides),
                          _balanced_positions=dict(t._balanced_positions), clock_delays=dict(t.clock_delays))
        for net in t.physical.nets:
            b = net.bit
            if b not in t.tracks:
                continue
            delta = rows[k,b]-t.track_z(b)
            if not delta:
                continue
            if delta < 0:
                raise PlacementError("nested route extended a branch")
            if runs[k,b][4]:
                if delta % 4 or b not in t.clock_delays:
                    raise PlacementError("clock must remain on its matched phase")
                tracks[b] += delta//4
                revised.balance_net(b, _tails(ctx, node, net))
                if revised.clock_delays[b]["balanced_repeater_delay"] > t.clock_delays[b]["balanced_repeater_delay"]:
                    raise PlacementError("longer clock return")
            else:
                offsets[b] = offsets.get(b, 0)+delta
        verify_lower_rows(revised)
        before, after = delay_reader(t), delay_reader(revised)
        for net in t.physical.nets:
            if net.bit not in t.tracks or runs[k,net.bit][4]:
                continue
            if any(y.ticks > x.ticks for x,y in zip(before(net), after(net), strict=True)):
                raise PlacementError("longer data branch")
        modules[k] = revised
    return _isolate(ctx, replace(node, modules=modules))


def _fit(ctx, node, minimum):
    runs = _runs(ctx, node)
    if not runs:
        return node
    for hold in (False, True):
        rows = _order(runs, hold=hold)
        if not rows:
            continue
        if sum(2*len(runs[k][2])*(z-runs[k][0]) for k,z in rows.items()) < minimum:
            return node
        try:
            changed = _materialize(ctx, node, runs, rows)
        except (PlacementError, ClockCapacityError):
            continue
        if changed.unique_blocks < node.unique_blocks:
            return changed
    return node


def nest(ctx, root, *, minimum=1000):
    """Shorten eligible processor rows, then match the full directed clock."""
    def visit(node):
        if not node.children:
            return node
        kids = tuple(visit(c) for c in node.children)
        current = node
        if any(a is not b for a,b in zip(kids, node.children, strict=True)):
            count = node.unique_blocks + sum(a.unique_blocks-b.unique_blocks
                                              for a,b in zip(kids, node.children, strict=True))
            current = replace(node, children=kids, unique_blocks=count)
        result = _fit(ctx, current, minimum)
        if result is current and any(a.bounds != b.bounds for a,b in zip(kids, node.children, strict=True)):
            return _recount(ctx, current)
        return result

    new = visit(root)
    io_compaction._check_inventories(ctx, new, facade._match_subtree(ctx, new))
    return new
