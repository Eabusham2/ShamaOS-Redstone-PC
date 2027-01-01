"""Route lower memory trunks through the gaps in the processor inclines."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from .bus_timing import match_bus_routes
from .fabric_routes import _bounds, _check_upper, _wire_length
from ..worldio import WorldWriteError


def _span(low,high):
    return ((1 << (high-low+1))-1) << low


def _trunk_rows(plan, crossing, *, mirror, phase):
    """Retain a three-row pitch across the complete lower deck.

    At every Z, keep an X mask for the horizontal trunk and a separate
    one for the four steps down to the branches. A step on the next deck
    blocks only nearby wires. A single clear column between neighboring
    dust lines is sufficient, but turns on one row need four X positions.
    """
    level = plan.branch_y
    west = min(e.branch_x for e in plan.escapes.values()) - 3
    east = max(e.branch_x for e in plan.escapes.values()) + 3
    if east-west > 65536 or plan.trunk_y-level!=4:
        raise ValueError("unsupported lower wiring geometry")
    trunks, turns = defaultdict(int), defaultdict(int)
    for block in crossing:
        q = block.pos
        if q.x < west+1 or q.x > east-1:
            continue
        bit = 7 << (q.x-west-1)
        if level+3 <= q.y <= level+5:
            for z in range(q.z-1,q.z+2):
                trunks[z] |= bit
        if level-1 <= q.y <= level+4:
            for z in range(q.z-5,q.z+2):
                turns[z] |= bit
    choices = []
    for i,net in enumerate(plan.nets):
        ends = [plan.escapes[p] for p in (net.source,*net.sinks)]
        columns = [e.branch_x-west for e in ends]
        lo,hi = min(columns),max(columns)
        limit = min(e.escape_z for e in ends)-12
        choices.append(((-hi,-lo) if mirror else (lo,hi),limit,i,lo,hi,columns))
    occupied = defaultdict(int)
    masks = {}
    rows = [0]*len(choices)
    for _,limit,i,lo,hi,columns in sorted(choices):
        span = _span(lo,hi)
        ends = sum(1<<x for x in columns)
        z = limit-(limit-phase)%3
        while (trunks.get(z,0)|occupied.get(z,0))&span or turns.get(z,0)&ends:
            z -= 3
        occupied[z] |= _span(lo-3,hi+3)
        masks[i] = span,ends
        rows[i] = z
    def blocked(i,z):
        span,ends = masks[i]
        return bool(trunks.get(z,0)&span or turns.get(z,0)&ends)
    return tuple(rows),blocked


def _matched(plan,crossing,boxes,offsets,align,mirror,phase):
    rows,blocked = _trunk_rows(plan,crossing,mirror=mirror,phase=phase)
    sketch = replace(plan,track_spacing=3,track_zs=rows,
                     bounds=_bounds(plan.escapes,rows,plan.branch_y,plan.trunk_y))
    # Matching sometimes needs a longer branch for the last repeaters.
    # Keep the same incline exclusions on the replacement row.
    routed = match_bus_routes(sketch,offsets,align_commands=align,row_blocked=blocked)
    _check_upper(routed,crossing,boxes)
    return routed


def processor_rows(plan, crossing, boxes, offsets, align):
    """Compare complete matched runs, including the last return from each bank."""
    options = []
    for mirror in (True,False):
        for phase in range(3):
            try:
                option = _matched(plan,crossing,boxes,offsets,align,mirror,phase)
            except (ValueError,WorldWriteError):
                continue
            delay = sum(data["matched_ticks"]*data["paths"] for data in option.bus_timing.values())
            options.append((delay*_wire_length(option),option))
    return min(options,key=lambda item:item[0])[1] if options else None
