"""Plan isolated branch columns across the production motherboard.

Fixed device contacts and the three-sided register array have little freedom.
Reserve them first. Assign each remaining pin the nearest free landing on
either side, then fit the stair approaches from the upper rows down.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from heapq import heappop, heappush
from itertools import groupby

from .external_router import _PrefixReservations, _plan_escapes
from .parent_density import _Columns


def _reach(point, branch_y):
    steps = abs(branch_y - 4 - point.y)
    return steps + 2 * max(0, (steps - 1) // 10)


def approach_runs(columns, access, branch_y):
    """Color the flat interval between each stair and its branch column.

    Parallel inclines can share a level. Where their upper flat ends
    overlap, reserve separate rows before performing the block checks.
    """
    groups = defaultdict(list)
    for point, x in columns.items():
        rise = _reach(point, branch_y)
        start = point.x + (rise if x > point.x else -rise)
        groups[point.z, point.y, access[point]].append((min(start, x), max(start, x), point))
    runs = {}
    for row in groups.values():
        ends = []
        for low, high, point in sorted(row, key=lambda r: (r[0], r[1], r[2].x)):
            if ends and ends[0][0] + 4 <= low:
                _, slot = heappop(ends)
            else:
                slot = len(ends)
            runs[point] = 6 + 3 * slot
            heappush(ends, (high, slot))
    return runs


def nearest_columns(points, branch_y, occupied):
    """Keep parallel taps two blocks apart climbing in the same direction."""
    slots = _Columns()
    for x in sorted(occupied):
        slots.reserve(x)
    contacts = set(points)
    columns = {}
    for p in points:
        reach = _reach(p, branch_y)
        if p.offset(dx=2) in contacts or p.offset(dx=-2) in contacts:
            # Adjacent terminals with one air column cannot turn inward
            # without a step crossing the other terminal's flat leg.
            columns[p] = slots.reserve(slots._free(slots.right, p.x + reach))
        else:
            columns[p] = slots.take(p.x, reach)
    return columns


_REPLAY = ContextVar("shama_shell_approaches", default=None)


@contextmanager
def repeat_geometry(cache):
    """Scope reuse to one connected board while changing its divider taps."""
    token = _REPLAY.set(cache)
    try:
        yield
    finally:
        _REPLAY.reset(token)


def shell_prefixes(points, obstacles, *, access, branch_y, minimum_y, maximum_y,
                   endpoint_bounds, boxes, register_bank):
    """Reuse just the pin approaches when a clock tap changes.

    All obstacles, access directions, native contacts and heights must
    still compare equal. Trunks, matching delays and timing always come
    from the newly bound nets. Keep no persistent routing verdict.
    """
    cache = _REPLAY.get()
    if cache is not None:
        obstacles = tuple(obstacles)
        key = (frozenset(points), obstacles, dict(access), branch_y, minimum_y,
               maximum_y, dict(endpoint_bounds), tuple(boxes), register_bank)
        for previous, routes in cache:
            if previous == key:
                return routes.copy()
    result = _route(points, obstacles, access, branch_y, minimum_y, maximum_y,
                    endpoint_bounds, boxes, register_bank)
    if cache is not None:
        cache[:] = [(key, result.copy()), *cache[:1]]
    return result


def _route(points, obstacles, access, branch_y, minimum_y, maximum_y, endpoint_bounds, boxes, register_bank):
    """Return only fully collision-checked approaches in one reservation pool."""
    pool = _PrefixReservations(points, obstacles)
    front = [p for p in points if p.y == branch_y - 6 and p not in endpoint_bounds
             and access.get(p) == ("north",)]
    options = dict(access=access, minimum_y=minimum_y, maximum_y=maximum_y,
                   endpoint_bounds=endpoint_bounds, obstacle_bounds=boxes,
                   north_lane_limit=max(128, len(points)), reservations=pool)
    exits = _plan_escapes(front, branch_y, **options)
    if register_bank is not None:
        from .register_bank_boundary import plan_register_prefixes
        bound = plan_register_prefixes(register_bank, branch_y=branch_y, pool=pool, boxes=boxes)
        if not bound.keys() <= set(points) or not bound.keys().isdisjoint(exits):
            raise ValueError("CPU register bank has unconnected or repeated pins")
        exits.update(bound)
    # Custom exits, including the clock's west-facing reset, retain
    # their own access directions and real component keepouts.
    fixed = [p for p in points if p not in exits and access.get(p) not in (("north",), ("south",))]
    exits.update(_plan_escapes(fixed, branch_y, **options))
    free = sorted((p for p in points if p not in exits), key=lambda p: (-p.y, p.x, p.z))
    columns = nearest_columns(free, branch_y, pool.branch_x)
    runs = approach_runs(columns, access, branch_y)
    for _, level in groupby(free, key=lambda p: p.y):
        exits.update(_plan_escapes(tuple(level), branch_y, branch_columns=columns,
            delivery_runs=runs, half_pitch=True, compact_faces=True, outward_first=True, **options))
    if len(exits) != len(points) or len({e.branch_x for e in exits.values()}) != len(points):
        raise ValueError("incomplete or aliased shell branch columns")
    return exits
