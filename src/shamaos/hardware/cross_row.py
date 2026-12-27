"""Run ordinary data trunks inside the gap between facing rows of modules."""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from dataclasses import replace

from .external_router import _plan_escapes
from .fabric_routes import _bounds, _check_upper, _wire_length
from ..worldio import WorldWriteError


def _between(landings, original, phase, free, *, pitch=4):
    """Closest available median on the original pitch, allowing both directions.

    Each end needs six blocks for the rise, four to reach the trunk
    and two more for isolation. The cost is convex within each gap.
    Bound each source-to-receiver distance as well as their sum.
    """
    z = sorted(landings)
    if z[0] + 24 > z[-1] or original > z[0]-12:
        return original
    # Once a candidate passes both ends of a path, its length increases
    # with slope two. Stay on the original path's side of this threshold.
    limit = landings[0] + min(landings[1:]) - original
    median = z[(len(z)-1)//2]
    best = sum(p-original for p in z), original
    for left, right in zip(z, z[1:]):
        low, high = left+12, min(right-12, limit)
        low += (phase-low) % pitch
        high -= (high-phase) % pitch
        if low > high:
            continue
        near = min(high, max(low, median))
        below = near - (near-phase) % pitch
        for start, stop, step in ((below, low-1, -pitch), (below+pitch, high+1, pitch)):
            for row in range(start, stop, step):
                if free(row):
                    best = min(best, (sum(abs(p-row) for p in z), row))
                    break
    return best[1]


def _positions(spans, original, fixed, *, separation=4, pitch=4):
    """Move longer detours first. Free intervals on an existing row are reusable."""
    if not original:
        return tuple(original)
    if pitch not in (3,4):
        raise ValueError("cross-row paths need at least three blocks of separation")
    phase = original[0] % pitch
    if any(z % pitch != phase for z in original):
        raise ValueError("cross-row paths require a single track phase")
    tracks = list(original)
    occupied = defaultdict(list)
    for i, (left, right, _) in enumerate(spans):
        occupied[original[i]].append((left, right))
    for intervals in occupied.values():
        intervals.sort()
        if any(a[1]+separation > b[0] for a,b in zip(intervals, intervals[1:])):
            raise ValueError("overlapping original data trunks")
    order = sorted((i for i in range(len(spans)) if i not in fixed),
                   key=lambda i: (original[i]-min(spans[i][2]), -len(spans[i][2]), i))
    for i in order:
        left, right, landings = spans[i]
        def free(z):
            intervals = occupied.get(z, ())
            p = bisect_left(intervals, (left,))
            return ((p == 0 or intervals[p-1][1]+separation <= left) and
                    (p == len(intervals) or intervals[p][0] >= right+separation))
        new = _between(landings, original[i], phase, free, pitch=pitch)
        if new != original[i]:
            occupied[original[i]].remove((left, right))
            intervals = occupied[new]
            intervals.insert(bisect_left(intervals, (left,)), (left, right))
            tracks[i] = new
    return tuple(tracks)


def interior_routes(plan, routing, fixed, *, maximum_y=319, bundle=False):
    """Recheck all stair turns together. Any changed lower path is ineligible."""
    if (not plan.nets or plan.track_spacing not in (3,4) or plan.extra_ticks or plan.bus_timing
            or any(e.branch_direction != -1 or e.wall_lead_z is not None for e in plan.escapes.values())):
        return plan
    spans = []
    for net in plan.nets:
        ends = [plan.escapes[p] for p in (net.source, *net.sinks)]
        xs = [e.branch_x for e in ends]
        spans.append((min(xs), max(xs), tuple(e.escape_z for e in ends)))
    rows = _positions(spans, plan.track_zs, fixed, pitch=plan.track_spacing)
    if rows == tuple(plan.track_zs):
        return plan
    if bundle:
        from .bundle_routes import bundled_rows
        points = [tuple((plan.escapes[p].branch_x, plan.escapes[p].escape_z)
                        for p in (net.source,*net.sinks)) for net in plan.nets]
        packed = bundled_rows(points, rows, fixed, pitch=plan.track_spacing, prior=plan.track_zs)
        if packed == rows:
            return plan  # The ordinary interior trial has this exact geometry.
        rows = packed
    targets = {p: row for net,row in zip(plan.nets,rows,strict=True) for p in (net.source,*net.sinks)}
    # Preserve the physical body, exit face and branch column of every
    # contact. Re-run the normal joint stair, headroom and obstacle checks.
    columns = {p: e.branch_x for p,e in plan.escapes.items()}
    runs = {p: abs(e.escape_z-p.z) if e.escape_x is None else abs(e.escape_x-p.x)
            for p,e in plan.escapes.items()}
    try:
        escaped = _plan_escapes(plan.escapes, plan.branch_y, routing.obstacles,
            access=routing.access, minimum_y=routing.minimum_y, maximum_y=maximum_y,
            endpoint_bounds=routing.endpoint_bounds, obstacle_bounds=routing.obstacle_bounds,
            track_targets=targets, branch_columns=columns, delivery_runs=runs, compact_faces=True,
            north_lane_limit=max(128,len(columns)))
        for point, old in plan.escapes.items():
            direction = 1 if targets[point] > old.escape_z else -1
            if escaped[point] != replace(old, branch_direction=direction):
                return plan
        candidate = replace(plan, escapes=escaped, track_zs=rows,
                             bounds=_bounds(escaped, rows, plan.branch_y, plan.trunk_y))
        _check_upper(candidate, [p for p in routing.obstacles if p.pos.y >= plan.branch_y-2],
                     [box for box in routing.obstacle_bounds if box.max.y >= plan.branch_y-2])
    except (ValueError, WorldWriteError):
        return plan
    return candidate if _wire_length(candidate) < _wire_length(plan) else plan
