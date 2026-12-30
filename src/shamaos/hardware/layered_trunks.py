"""Fit a second X wiring plane below the common Z branches.

Only ordinary unprogrammed data can move. Keep every descending turn
north of the entire approach strip. Each four-block descent uses an
extra flat block next to its lower tap. Two grid pitches separate lower
rows to protect the climbing dust and keep the crossing supports clear.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import replace

from .fabric_routes import _bounds, _check_upper
from .route_timing import delay_reader
from .shell_clock import _ack_arrivals, _routed_resources, check_clock_arrivals, fixed_wires


def stack_rows(spans, original, fixed, limit, pitch):
    """Offer nearest free lower rows to the longest existing branches first."""
    if not spans:
        return (), frozenset()
    if len(spans) != len(original) or pitch not in (3,4) or len({z%pitch for z in original})!=1:
        raise ValueError("a second plane requires one complete regular track grid")
    lefts = sorted({a for a,b in spans})
    pos = {a:i for i,a in enumerate(lefts)}
    # A shared X interval or neighboring trunk tip cannot reuse a row.
    masks = [((1<<bisect_right(lefts,b+3))-1) ^ ((1<<pos[a])-1) for a,b in spans]
    upper = defaultdict(int)
    lower = defaultdict(int)
    for mask,z in zip(masks,original,strict=True):
        if mask & upper[z]:
            # Some legal bundled strips allow three-block end separations.
            # Keep the already isolated strip without changing its spacing.
            return tuple(original), frozenset()
        upper[z] |= mask
    start = limit-(limit-original[0])%pitch
    rows = list(original)
    lowered = set()
    for i in sorted(range(len(rows)),key=lambda i:(original[i],i)):
        if i in fixed or rows[i] >= start:
            continue
        for z in range(start,rows[i],-2*pitch):
            if lower[z] & masks[i]:
                continue
            lower[z] |= masks[i]
            upper[rows[i]] ^= masks[i]
            lowered.add(i)
            rows[i] = z
            break
    if lowered:
        # A freed upper row can also shorten a branch on the original deck.
        for i in sorted(range(len(rows)),key=lambda i:(-original[i],i)):
            if i in fixed or i in lowered or rows[i] >= start:
                continue
            for z in range(start,rows[i],-pitch):
                if not upper[z] & masks[i]:
                    upper[rows[i]] ^= masks[i]
                    upper[z] |= masks[i]
                    rows[i] = z
                    break
    return tuple(rows), frozenset(lowered)


def stack_data_trunks(wiring, routing):
    """Return an independently timed wiring candidate or the original wiring."""
    from .panel_timing import check_panel

    tile = wiring.tile
    plan = wiring.routes
    if (not plan.nets or plan.direct or plan.bus_timing or plan.extra_ticks or plan.lowered or tile.lower_bits
            or plan.branch_y-5 < tile.physical.minimum_build_y or tile.row_offsets
            or any(net.wired_or for net in plan.nets)):
        return wiring
    from . import column_pairs
    pairs = column_pairs.inventory(plan.nets,tile.escapes)
    columns = sorted({e.branch_x for e in tile.escapes.values()})
    if plan.column_pitch not in (2,3) or any(b-a < plan.column_pitch for a,b in zip(columns,columns[1:])):
        return wiring
    fixed = fixed_wires(wiring)
    fixed.update(pairs)
    spans = []
    north = min(min(p.z, e.escape_z, p.z if e.wall_lead_z is None else e.wall_lead_z)
                for p,e in tile.escapes.items())
    for i,(external,net) in enumerate(zip(plan.nets,tile.physical.nets,strict=True)):
        if (external.name != f"shell-bit-{net.bit}" or net.source.pos != external.source
                or tuple(e.pos for e in net.sinks)!=external.sinks):
            raise ValueError("shell routing order differs from its physical endpoints")
        contacts = [tile.escapes[p] for p in (external.source,*external.sinks)]
        xs = [e.branch_x for e in contacts]
        if any(e.branch_direction != -1 for e in contacts):
            fixed.add(i)
        spans.append((min(xs),max(xs)))
    before = delay_reader(tile)
    for _ in range(2):
        rows, lower = stack_rows(spans,plan.track_zs,fixed,north-14,tile.row_pitch)
        if not lower:
            return wiring
        lowered = frozenset(plan.nets[i].name for i in lower)
        nets = tile.physical.nets
        tracks = {n.bit:(z-tile.track_base_z)//tile.row_pitch for n,z in zip(nets,rows,strict=True)}
        trial = replace(tile,tracks=tracks,lower_bits=frozenset(nets[i].bit for i in lower))
        after = delay_reader(trial)
        slower = set()
        for i,net in enumerate(nets):
            if rows[i]==plan.track_zs[i]:
                continue
            for old,new in zip(before(net),after(net),strict=True):
                if (old.source,old.sink)!=(new.source,new.sink):
                    raise ValueError("lower plane changed a signal endpoint")
                if new.ticks>old.ticks:
                    slower.add(i)
        if not slower:
            break
        fixed.update(slower)
    else:
        return wiring
    routes = replace(plan,track_zs=rows,lowered=lowered,
                     bounds=_bounds(tile.escapes,rows,tile.branch_y,tile.trunk_y))
    try:
        _check_upper(routes,[p for p in routing.obstacles if p.pos.y>=tile.branch_y-6],
                      [b for b in routing.obstacle_bounds if b.max.y>=tile.branch_y-6])
    except ValueError:
        return wiring
    if check_clock_arrivals(trial,wiring.loads,step="step" in wiring.timing)!=wiring.timing:
        return wiring
    period = wiring.panel_schedule.queue if wiring.panel_schedule else None
    if wiring.ack_paths and _ack_arrivals(trial,wiring.ack_paths,period)!=wiring.acknowledgment:
        return wiring
    if wiring.panel_lanes and check_panel(trial,wiring.panel_lanes,wiring.panel_schedule)!=wiring.panel_report:
        return wiring
    report = _routed_resources(trial,routes)
    if (report["emitted_route_placements"] >= wiring.resources["emitted_route_placements"] or
            report["exact_chunk_count"]>wiring.resources["exact_chunk_count"] or
            report["maximum_single_net_repeater_ticks"]>wiring.resources["maximum_single_net_repeater_ticks"]):
        return wiring
    for key in ("interior_trunks","bundled_rows","shortened_clock_trunks"):
        if key in wiring.resources:
            report[key] = wiring.resources[key]
    return replace(wiring,tile=trial,routes=routes,resources=report)
