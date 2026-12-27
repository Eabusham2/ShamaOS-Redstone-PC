"""Reuse freed trunk rows while retaining every measured clock arrival."""
from __future__ import annotations

from dataclasses import replace

from .fabric_routes import _bounds, _check_upper
from .local_router import _trunk_gaps
from .memory import repeater
from .route_timing import iter_net_delays
from .shell_clock import _clock_domains, _routed_resources, check_clock_arrivals
from ..model import Vec3


def _shared_ticks(tile, net, needed, programmed):
    """Place unit-delay repeaters only where every downstream tap needs them."""
    z = tile.track_base_z + 4*tile.tracks[net.bit]
    def tap(end):
        return Vec3(tile.escapes[end.pos].branch_x, tile.trunk_y, z)

    starts = tap(net.source)
    sinks = {tap(end).x: end for end in net.sinks}
    gaps = tuple(_trunk_gaps(starts, tuple(tap(end) for end in net.sinks)))
    # Each side of the source has an independent downstream minimum.
    suffix = {}
    for previous,x,_,_,_,_ in reversed(gaps):
        ticks = needed[sinks[x]]
        suffix[x] = min(ticks, suffix.get(x,ticks))
        if previous != starts.x:
            suffix[previous] = suffix[x]
    added = {starts.x:0}
    for previous,x,step,first,_,_ in gaps:
        count = added[previous]
        # Keep the dust taps, both neighboring blocks and the existing
        # regular refreshers. Every new repeater replaces one dust block.
        for pos in range(previous+2*step, x-step, step):
            if count >= suffix[x]:
                break
            if (pos-first) % 10 == 0:
                continue
            point = Vec3(pos, starts.y, z)
            if point in tile.overrides:
                raise ValueError("overlapping clock trunk compensation")
            tile.overrides[point] = repeater("east" if step > 0 else "west")
            programmed.add(point)
            count += 1
        added[x] = count
    return {end:added[x] for x,end in sinks.items()}


def _relocate(tile, net, row, targets):
    """Rematch a single clock, preserving the delay of each individual tap."""
    cleared = tile._balanced_positions.get(net.bit, ())
    overrides = {p: block for p,block in tile.overrides.items() if p not in cleared}
    applied = set()
    trial = replace(tile, tracks={**tile.tracks, net.bit: row}, overrides=overrides,
                    _balanced_positions={**tile._balanced_positions, net.bit: applied},
                    clock_delays=dict(tile.clock_delays))
    raw = tuple(iter_net_delays(trial, net))
    extra = {item.sink: targets[item.sink] - item.ticks for item in raw}
    if min(extra.values()) < 0:
        return None
    # Do not introduce a longer repeater on any individual branch. In
    # particular, the whole tree cannot inherit one long receiver setting.
    limits = {}
    for point in cleared:
        delay = int(dict(tile.overrides[point].properties)["delay"])
        limits[point.x] = max(limits.get(point.x, 1), delay)

    def spend(end, needed, facing):
        if not needed:
            return 0
        trunk, path = trial._iter_endpoint_route(net, end)
        largest = limits.get(trunk.x, 1)
        for point,current,capacity in trial._clock_branch(end,trunk,path):
            room = min(capacity, largest-current)
            if room <= 0:
                continue
            if point in overrides:
                raise ValueError("shared programmed clock position")
            ticks = min(room,needed)
            overrides[point] = repeater(facing, delay=current+ticks)
            applied.add(point)
            needed -= ticks
            if not needed:
                break
        return needed

    # A tick restored before the fanout replaces one tick on every limb.
    common = min(extra.values())
    restored = common-spend(net.source,common,"north")
    remaining = {end:n-restored for end,n in extra.items()}
    paid = _shared_ticks(trial, net, remaining, applied)
    for sink,needed in remaining.items():
        if spend(sink,needed-paid[sink],"south"):
            return None
    if {row.sink:row.ticks for row in iter_net_delays(trial, net)} != targets:
        return None
    if net.bit in tile.clock_delays:
        record = dict(tile.clock_delays[net.bit])
        # The wire delay is unchanged, but the uncompensated paths are new.
        record["unbalanced_repeater_delay"] = {
            item.sink.name: record["balanced_repeater_delay"]-extra[item.sink] for item in raw
            if item.sink.name in record["unbalanced_repeater_delay"]}
        trial.clock_delays[net.bit] = record
    return trial


def reclaim_clock_rows(wiring, routing):
    """Move fanout toward contacts, without displacing even one data wire."""
    tile = wiring.tile
    intervals = {}
    for net in tile.physical.nets:
        x = [tile.escapes[p.pos].branch_x for p in (net.source,*net.sinks)]
        intervals[net.bit] = min(x),max(x)
    changed = 0
    domains = _clock_domains(tile,wiring.loads)
    for net,_ in sorted(domains.values(),key=lambda pair:-len(pair[0].sinks)):
        ends = [tile.escapes[p.pos] for p in (net.source, *net.sinks)]
        if any(e.branch_direction != -1 for e in ends):
            continue
        if len({e.branch_x for e in ends}) != len(ends):
            raise ValueError("clock branch columns overlap")
        original = tile.tracks[net.bit]
        limit = (min(e.escape_z for e in ends)-12-tile.track_base_z)//4
        if limit <= original:
            continue
        a,b = intervals[net.bit]
        blocked = {tile.tracks[bit] for bit,(lo,hi) in intervals.items()
                   if bit != net.bit and lo <= b+3 and a <= hi+3}
        targets = {row.sink:row.ticks for row in iter_net_delays(tile,net)}
        # Search back toward the verified row if there is too little space
        # for compensation. The old tile stays intact throughout the trial.
        row, low, high = limit, original, limit
        best = None
        while high > low:
            while row > low and row in blocked:
                row -= 1
            if row <= low:
                row = low+1
                while row <= high and row in blocked:
                    row += 1
                if row > high:
                    break
            candidate = _relocate(tile,net,row,targets)
            if candidate is not None:
                best, low = candidate, row
            else:
                high = row-1
            row = (low+high+1)//2
        if best is not None:
            tile = best
            changed += 1
    if not changed:
        return wiring
    timing = check_clock_arrivals(tile,wiring.loads,step="step" in wiring.timing)
    if timing != {**wiring.timing,"programmed_blocks":len(tile.overrides)}:
        return wiring
    tracks = tuple(tile.track_base_z + 4*tile.tracks[n.bit] for n in tile.physical.nets)
    routes = replace(wiring.routes,track_zs=tracks,
                     bounds=_bounds(tile.escapes,tracks,tile.branch_y,tile.trunk_y))
    _check_upper(routes, [p for p in routing.obstacles if p.pos.y>=tile.branch_y-2],
                 [box for box in routing.obstacle_bounds if box.max.y>=tile.branch_y-2])
    report = _routed_resources(tile,routes)
    if report["emitted_route_placements"] >= wiring.resources["emitted_route_placements"]:
        return wiring
    report["shortened_clock_trunks"] = changed
    if "interior_trunks" in wiring.resources:
        report["interior_trunks"] = wiring.resources["interior_trunks"]
    return replace(wiring,routes=routes,tile=tile,timing=timing,resources=report)
