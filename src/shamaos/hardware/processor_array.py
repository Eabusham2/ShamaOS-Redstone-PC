"""Bring processor rows closer after the original pin array has been checked.

As with array_fold, the caller owns a freshly opened tree. finish_parent
materializes the selected child moves one tile at a time. The exterior keeps
its entire aligned interface, translated south or north as a single unit.
"""
from __future__ import annotations

from dataclasses import replace

from ..model import Vec3
from . import bounded_facade as facade, group_wires, io_compaction
from .deferred_translation import _move_owned, finish_parent, trial_children
from .leaf_trunks import _channels, verify_lower_rows
from .local_router import ClockCapacityError
from .logic_compaction import _check_clocks, _courtyard
from .middle_wires import fold_frame
from .partition_placement import PlacementError
from .processor_channels import cross_rows
from .route_timing import delay_reader


def _tails(ctx, node, net):
    """Follow terminal IDs to the matched downstream branch for each sink."""
    modules = node.all_modules()
    destinations = {link["source"]["terminal_id"]:link["sink"]
                    for link in ctx.clock_links_by_cluster[node.cluster_id] if link["bit"] == net.bit}
    delays = {}
    for sink in net.sinks:
        target = destinations.get(sink.pin)
        if target is None:
            continue
        key = ("leaf", target["cluster"]) if target["domain"] is None else ("domain", target["domain"])
        record = modules[key].clock_delays.get(net.bit)
        if record:
            delays[sink.pos] = record["balanced_repeater_delay"]
    return delays


def shorten_clock(ctx, node):
    """Move a single matched return into a free upper row on its original phase."""
    if not node.children or node.exposed_ports or node.facade_modules:
        return node
    candidates = [(k,t,b) for k,t in node.modules.items() for b in t.clock_delays]
    if len(candidates) != 1:
        return node
    key, tile, bit = candidates[0]
    if (bit not in ctx.clock_signals or bit not in tile.tracks or bit not in tile._balanced_positions
            or bit in tile.lower_bits or bit in tile.row_offsets):
        return node
    intervals = {}
    for k, t in node.modules.items():
        lanes = _channels(t)
        if not lanes or t.branch_y != tile.branch_y:
            return node
        for b, span in lanes[1].items():
            if b not in t.lower_bits:
                intervals[k,b] = (*span[:3], t.track_z(b))
    left, right, cap, old = intervals.pop((key,bit))
    if cap-old < 4:
        return node
    blocked = {z + dz for a,b,_,z in intervals.values() if left <= b+2 and a <= right+2
               for dz in range(-2, 3)}
    net = next(n for n in tile.physical.nets if n.bit == bit)
    record = tile.clock_delays[bit]
    target = record["balanced_repeater_delay"]
    tails = _tails(ctx, node, net)
    if {s.name for s in net.sinks if s.pos in tails} != record["unbalanced_repeater_delay"].keys():
        return node
    for sink in net.sinks:
        if sink.pos in tails:
            capacity = tile._clock_endpoint(net, sink)[2]
            slack = capacity - target + record["unbalanced_repeater_delay"][sink.name]
            # A shortened leg can lose up to four programmable ticks per
            # block. The real capacity and matched plan are checked again.
            cap = min(cap, old + max(0, slack//4))
    cap -= (cap-old) % 4
    choices = [z for z in range(cap, old, -4) if z not in blocked]
    for z in choices[:3]:
        trial = replace(tile, tracks=dict(tile.tracks), clock_delays=dict(tile.clock_delays),
                        overrides=dict(tile.overrides), _balanced_positions=dict(tile._balanced_positions))
        trial.tracks[bit] += (z-old)//4
        try:
            trial.balance_net(bit, tails)
            if trial.clock_delays[bit]["balanced_repeater_delay"] > target:
                continue
            verify_lower_rows(trial)
            facade._check_clock_data_isolation(trial, {bit}, ctx.minimum_y, node.bounds.max.y)
            candidate = replace(node, modules={**node.modules, key:trial})
            result = group_wires._recount(ctx, candidate)
        except (PlacementError, ClockCapacityError):
            continue
        if result.unique_blocks < node.unique_blocks:
            return replace(result, packing=dict(node.packing, clock_return_saved=z-old))
    return node


def _preserves_links(original, moved):
    """Reject any lost or lengthened directed link after changing the track order."""
    def paths(tile):
        read = delay_reader(tile)
        return {(n.bit, n.source.name, n.source.pin, a.sink.name, a.sink.pin):a.ticks
                for n in tile.physical.nets for a in read(n)}

    if original.modules.keys() != moved.modules.keys():
        raise PlacementError("processor rows changed a domain")
    for k,tile in original.modules.items():
        before, after = paths(tile), paths(moved.modules[k])
        if before.keys() != after.keys():
            raise PlacementError("processor rows changed a directed wire")
        if any(after[key] > ticks for key,ticks in before.items()):
            return False
    return True


def _fit_rows(ctx, core, ceiling):
    """Retain each child's X/Y and reclaim space between the south-aligned rows."""
    cid = core.cluster_id
    faces = sorted({c.bounds.max.z for c in core.children})
    if len(faces) != 2 or len(core.children) != 4 or any(
            sum(c.bounds.max.z == f for c in core.children) != 2 for f in faces):
        raise PlacementError("processor array expects two aligned pairs of logic groups")
    rear, front = faces
    gap = min(_courtyard(core), min(c.bounds.min.z for c in core.children
                                    if c.bounds.max.z == front)-rear-1)
    if gap < 4:
        raise PlacementError("processor array lacks an isolated approach")
    arms = tuple(shorten_clock(ctx, c) for c in core.children)
    back = max(c.bounds.size.z for c in arms if c.bounds.max.z == rear)-1
    forward = back + gap + max(c.bounds.size.z for c in arms if c.bounds.max.z == front)
    targets = {rear:back, front:forward}
    moved = tuple(c.translated(Vec3(0, 0, targets[c.bounds.max.z]-c.bounds.max.z))
                  for c in trial_children(ctx, cid, arms))
    # The two original stair banks point into the apron. Keep both
    # measured approaches and twelve clear blocks between them.
    reaches = {front:0, core.bounds.max.z:0}
    for tile in core.modules.values():
        for p, e in tile.escapes.items():
            if p.z in reaches and e.branch_direction:
                reaches[p.z] = max(reaches[p.z], abs(e.escape_z-p.z))
    apron = min(core.bounds.max.z-front, sum(reaches.values())+12)
    packing = dict(core.packing, horizontal_layout="processor-rows", row_gap=gap, export_apron=apron)
    trial = facade._connect_attempt(ctx, cid, moved, ceiling, packing, apron, dense="levels")
    if trial.bounds.max.z != forward+apron:
        raise PlacementError("processor array buried a logic contact")
    _check_clocks(ctx, cid, facade._match_subtree(ctx, trial))
    body = group_wires.fold_wires(ctx, finish_parent(trial), recursive=False, minimum_blocks=1)
    body = shorten_clock(ctx, body)
    # The new connector can assign different starting rows. If any
    # complete path grew during that first assignment, reschedule it
    # with both sets of wire lengths as hard limits.
    candidate = cross_rows(ctx, body)
    if not _preserves_links(core, candidate):
        candidate = cross_rows(ctx, body, reference=core)
        if not _preserves_links(core, candidate):
            raise PlacementError("processor rows slowed a directed wire")
    body = candidate
    start = body.bounds.min
    _move_owned(body, Vec3(core.bounds.min.x-start.x, 0, core.bounds.min.z-start.z), {})
    return body


def connect(ctx, root, ceiling, name):
    """Retain the original aligned X/Y positions and reconnect the processor face."""
    if (name not in ("u_cpu", "u_gpu") or root.cluster_id != ctx.plan["root_cluster"]
            or not ctx.compact_routes or not ctx.low_profile
            or root.packing.get("horizontal_layout") != "pin-array"):
        raise PlacementError("processor rows require a matched CPU or GPU pin array")
    circuits = [c for c in root.children if not c.exposed_ports]
    if len(circuits) != 1:
        raise PlacementError("processor rows need one logic body")
    core = circuits[0]
    new = _fit_rows(ctx, core, ceiling-ctx.route_height(root.cluster_id))
    dz = new.bounds.max.z-core.bounds.max.z
    for link in ctx.links_by_cluster[root.cluster_id]:
        for end in (link["source"], link["sink"]):
            if end["cluster"] == core.cluster_id:
                key = end["terminal_id"]
                if core.terminals[key].offset(dz=dz) != new.terminals[key]:
                    raise PlacementError("processor rows moved a logic contact off its lane")
    children = tuple(new if c is core else c.translated(Vec3(0, 0, dz)) for c in root.children)
    packing = dict(root.packing, processor_rows=True)
    trial = facade._connect_attempt(ctx, root.cluster_id, children, ceiling, packing,
                                    packing["export_apron"], dense="levels")
    io_compaction._check_inventories(ctx, trial, facade._match_subtree(ctx, trial))
    result = fold_frame(ctx, trial)
    if result.exposed_ports != {k:p.offset(dz=dz) for k,p in root.exposed_ports.items()}:
        raise PlacementError("processor rows changed an original port lane")
    return result
