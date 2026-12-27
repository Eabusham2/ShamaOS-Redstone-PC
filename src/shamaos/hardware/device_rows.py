"""Shorten the matched external buses while retaining every receiver arrival."""
from __future__ import annotations

from dataclasses import replace
from itertools import chain

from .fabric_routes import _bounds, _check_upper
from .local_router import _axis_ticks
from ..worldio import WorldWriteError


def _sweep(intervals, original, ceiling, *, pitch=3, separation=4):
    """Slide rows south in order, only blocking their own X ranges.

    Compress both interval ends, including the isolation margin on
    the right. Overlap now means a shared coordinate.
    The next limit can only move north within each affected range.
    """
    spans = [(left,right+separation-1) for left,right in intervals]
    indices = {x:i for i,x in enumerate(sorted(set(chain.from_iterable(spans))))}
    untouched = float("inf")
    available = [untouched]*len(indices)
    if len(spans) != len(original) or pitch < 3 or separation < 3:
        raise ValueError("invalid device row reservations")
    result = list(original)
    for i in sorted(range(len(original)), key=lambda j: (-original[j],j)):
        a,b = spans[i]
        lo,hi = indices[a],indices[b]+1
        limit = min(available[lo:hi])
        z = ceiling(i, None if limit == untouched else limit)
        if z < original[i] or (limit != untouched and z > limit):
            raise ValueError("device wire left its reserved row range")
        result[i] = z
        available[lo:hi] = [z-pitch]*(hi-lo)
    return tuple(result)


def _branch_ticks(length):
    return _axis_ticks(length,1,length-1)


def tighten_device_rows(plan, routing):
    """Spend the saved propagation time inside each tap's shorter flat leg.

    Tap strength and polarity are preserved, including wired-OR returns.
    The first repeater has delay one before matching, so the highest
    previous setting was min(4, 1+padding). Never lengthen a pulse with
    a higher setting. A previously plain branch may only add unit delays.
    """
    if not plan.bus_timing or plan.track_spacing != 4 or plan.trunk_y-plan.branch_y != 4:
        return plan
    if plan.direct:
        # Facing columns never enter the trunk plane. Their joins and
        # programmed delays stay fixed as crossovers slide above them.
        ordinary = [(net,z) for net,z in zip(plan.nets,plan.track_zs,strict=True)
                    if net.source not in plan.direct]
        if not ordinary:
            return plan
        pins = {p for net,_ in ordinary for p in (net.source,*net.sinks)}
        subset = replace(plan,nets=tuple(n for n,_ in ordinary),track_zs=tuple(z for _,z in ordinary),
                         escapes={p:plan.escapes[p] for p in pins},direct=frozenset())
        moved = tighten_device_rows(subset,routing)
        if moved is subset:
            return plan
        rows = iter(moved.track_zs)
        combined = tuple(z if net.source in plan.direct else next(rows)
                         for net,z in zip(plan.nets,plan.track_zs,strict=True))
        extras = {p:n for p,n in plan.extra_ticks.items() if p not in pins}
        limits = {p:n for p,n in plan.delay_limits.items() if p not in pins}
        return replace(plan,track_spacing=moved.track_spacing,track_zs=combined,
                       extra_ticks=extras | moved.extra_ticks,delay_limits=limits | moved.delay_limits,
                       bounds=_bounds(plan.escapes,combined,plan.branch_y,plan.trunk_y))
    if any(e.branch_direction != -1 for e in plan.escapes.values()):
        return plan
    spans, limits, extras = [], {}, {}
    for net in plan.nets:
        xs = [plan.escapes[p].branch_x for p in (net.source,*net.sinks)]
        spans.append((min(xs),max(xs)))

    def ceiling(i, bound):
        net = plan.nets[i]
        old = plan.track_zs[i]
        starts = [plan.escapes[p].escape_z-10 for p in (net.source,*net.sinks)]
        latest = min(starts)-2
        if bound is not None:
            latest = min(latest,bound)
        if old > latest:
            raise ValueError("overlap or insufficient room on an existing device row")
        source_ticks = _branch_ticks(starts[0]-old)
        ends = []
        for p,start in zip(net.sinks,starts[1:],strict=True):
            padding = plan.extra_ticks.get(p,0)
            target = source_ticks + _branch_ticks(start-old) + padding
            ends.append((p,start,target,min(4,padding+1)))

        # As the source run shrinks the required delay never decreases.
        # A private run loses one programmable position per block.
        low,high = old,latest
        while low < high:
            z = (low+high+1)//2
            ticks = _branch_ticks(starts[0]-z)
            if all(target-ticks <= cap*(start-z-1) for _,start,target,cap in ends):
                low = z
            else:
                high = z-1
        ticks = _branch_ticks(starts[0]-low)
        for p,start,target,cap in ends:
            extra = target-ticks-_branch_ticks(start-low)
            if extra < 0:
                raise ValueError("negative receiver padding after compaction")
            if extra:
                extras[p] = extra
                limits[p] = cap
        return low

    rows = _sweep(spans,plan.track_zs,ceiling)
    if rows == plan.track_zs:
        return plan
    try:
        trial = replace(plan, track_spacing=3, track_zs=rows, extra_ticks=extras, delay_limits=limits,
                        bounds=_bounds(plan.escapes,rows,plan.branch_y,plan.trunk_y))
        _check_upper(trial, [p for p in routing.obstacles if p.pos.y >= plan.branch_y-2],
                     [b for b in routing.obstacle_bounds if b.max.y >= plan.branch_y-2])
    except (ValueError, WorldWriteError):
        return plan
    if any(a != b for a,b in zip(plan.iter_delays(),trial.iter_delays(),strict=True)):
        raise ValueError("tightening the device rows changed a signal or its delay")
    return trial
