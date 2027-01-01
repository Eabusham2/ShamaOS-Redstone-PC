"""Allocate the upper landing plane of staggered processor rows.

A private column can feed a stair from *either* side. Aligning landings on a
two-block pitch avoids the dead slot between two columns three blocks apart.
A later request may displace earlier ones by taking an augmenting path to
another free column. This only proposes coordinates. The ordinary prefix
router still checks each literal approach, headroom and wire neighborhood.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from heapq import heappop, heappush

from .partition_placement import PlacementError


_MODE = ContextVar("processor_landing_plane", default=None)


@contextmanager
def landings(mode):
    """Apply to a single connector without changing disconnected trials."""
    if mode not in ("sides", "grid", "balanced"):
        raise ValueError("invalid processor landing plan")
    token = _MODE.set(mode)
    try:
        yield
    finally:
        _MODE.reset(token)


def _assign(order, forced, request, targets, west, east):
    """Minimize displacement penalties on each successive augmenting path."""
    residents, columns = {}, {}

    def cost(pin, x):
        overrun = abs(x-request(pin, 1 if x > pin.x else -1))
        outside = max(0, west-x, x-east)
        return (4*(abs(x-pin.x) + abs(targets[pin]-x)) +
                overrun*(overrun+2) + 2000*outside)

    for origin in order:
        agenda = [(0, origin.x, origin.y, origin.z, origin)]
        best, distance, parent = None, {origin:0}, {}
        while agenda:
            base, _, _, _, pin = heappop(agenda)
            if base != distance[pin]:
                continue
            if best is not None and base >= best[0]:
                break
            old = cost(pin, columns[pin]) if pin in columns else 0
            side = forced[pin]
            for sign in ((side,) if side else (-1, 1)):
                x = request(pin, sign)
                # A free slot completes this chain. Slots farther along
                # the run would extend the terminal's horizontal stair.
                while True:
                    new = base + max(0, cost(pin, x)-old)
                    if best is not None and new >= best[0]:
                        break
                    other = residents.get(x)
                    if other is None:
                        best = new, x, pin
                        break
                    if other not in distance or distance[other] > new:
                        distance[other] = new
                        heappush(agenda, (new, other.x, other.y, other.z, other))
                        parent[other] = pin
                    x += 2*sign
        if best is None:
            raise PlacementError("no legal processor landing")
        _, x, pin = best
        while True:
            residents[x] = pin
            old = columns.get(pin)
            columns[pin] = x
            if pin == origin:
                break
            x, pin = old, parent[pin]
    if len(columns) != len(residents) or columns.keys() != targets.keys():
        raise PlacementError("processor landing inventory mismatch")
    return columns


def allocate(targets, slots, height, sides, boxes):
    """Keep flat exits free before assigning neighboring upper columns."""
    mode = _MODE.get()
    if mode is None or sides is None or not targets:
        return {}, sides
    # The shared router visits equal-height contacts west to east.
    # The first step toward an adjacent pending exit would wall it off.
    sides = dict(sides)
    for pin in targets:
        if pin.offset(dx=2) in targets:
            sides[pin] = -1
    if mode == "sides":
        return {}, sides
    if mode not in ("balanced", "grid") or not boxes or slots.pitch != 2:
        raise PlacementError("processor columns require bounded two-block landings")

    def request(pin, sign):
        rise = abs(height-4-pin.y)
        reach = rise + 2*max(0, (rise-1)//10)
        x = pin.x+sign*reach
        return x + sign*(x % 2)

    forced = {pin:sides.get(pin) for pin in targets}
    order = sorted(targets, key=lambda p: (-p.y, p.x, p.z))
    if mode == "balanced":
        west = min(b.min.x for b in boxes)+4
        east = max(b.max.x for b in boxes)-4
        return _assign(order, forced, request, targets, west, east), sides

    columns = {}
    for p in order:
        choices = []
        for sign in ((forced[p],) if forced[p] else (-1, 1)):
            links = slots.left if sign < 0 else slots.right
            x = slots._free(links, request(p, sign))
            choices.append((abs(p.x-x)+abs(targets[p]-x), abs(p.x-x), x))
        columns[p] = slots.reserve(min(choices)[2])
    return columns, sides
