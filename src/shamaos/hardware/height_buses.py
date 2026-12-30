"""Carry a connector row at its source height, then climb at its destination.

The usual layout climbs immediately and takes all the long X spans to a
single elevation. A tall bank of pins can instead use its full stack of Y
levels. The final turns are ordinary wire, stair and repeater primitives.
"""
from __future__ import annotations

from itertools import groupby

from .external_router import _Escape, _VolumeIndex, _climb_headroom, _escape_points
from .memory import SUPPORT


def _turn_clear(pool, volumes, start, x, level, lead, landing):
    """Check the literal bend and every step, including the return to the trunk."""
    path = _escape_points(start,landing,x,level,wall_lead_z=lead)
    heads = _climb_headroom(path)
    if any(q in pool.reserved or q in pool.terminals for q in heads):
        return None
    # Two adjacent segments both describe their common dust landing.
    distinct = [q for q,_ in groupby(path)]
    if heads.intersection(path) or len(set(path))!=len(distinct):
        return None
    for q in path:
        if (q in pool.heads or q in pool.placed or pool.blocked_wires.nearby(q)
                or volumes.blocking(q,own=None,endpoint=start)
                or pool.placed.get(q.offset(dy=-1)) not in (None,SUPPORT)
                or (q.offset(dy=2) in heads and q.offset(dy=1) in pool.placed)):
            return None
    return path,heads


def _try_level(p,x,level,own,edge,start,pool,volumes):
    """Test full axis intervals as sparse masks and the bend as literal blocks."""
    from .shell_columns import _reach
    reach = _reach(p,level)
    # The flat lead has to clear the complete row before turning back
    # north. Preserve both turns and all four levels of the upper rise.
    first = max(p.z+8,edge+8+reach)+3*start
    west,east = sorted((p.x,x))
    blocked = pool.blocked_wires
    direction = 1 if x>p.x else -1
    for lead in range(first,first+2400,3):
        z = lead-reach
        if (pool.heads.intersects_z(p,p.z,lead)
                or pool.placed.blocking_z(p,p.z+1,lead)
                or volumes.blocking_z(p,p.z+1,lead,own=own)
                or blocked.nearby_z(p,p.z+1,lead)):
            return None
        corner = p.offset(dz=lead-p.z)
        if (pool.heads.intersects_x(corner,west,east)
                or pool.placed.blocking_x(corner,west,east)
                or volumes.blocking_x(corner,west,east,own=None)
                or blocked.nearby_x(corner,west,east)):
            continue
        # The last three X positions are included a second time when
        # deriving stair headroom. They are emitted exactly once.
        tail = corner.offset(dx=x-p.x-3*direction)
        route = _turn_clear(pool,volumes,tail,x,level,lead,z)
        if route is None:
            continue
        steps,heads = route
        pool.heads.update(heads)
        for occupied in (pool.reserved,blocked):
            occupied.update_z(p,p.z,lead)
            occupied.update_x(corner,west,east)
            occupied.update(steps)
        pool.branch_x.add(x)
        return _Escape(p,z,x,wall_lead_z=lead)
    return None


def height_buses(points,columns,access,branch_y,owners,boxes,pool,minimum_y,maximum_y,*,first_z):
    """Reserve independent X runs in stacked layers of a south-facing connector.

    An unsuccessful attempt cannot claim a pin or change a reservation. All
    unclaimed contacts still have to route with the ordinary stair planner.
    """
    if branch_y>maximum_y or branch_y<minimum_y+5:
        raise ValueError("height buses need a legal branch elevation")
    lines = [p for p in points if access[p]==("south",) and p in owners
             and p.z==owners[p].max.z and p.z>=first_z and p.y<branch_y-6]
    if not lines:
        return {}
    all_x = sorted([*pool.branch_x,*(columns[p] for p in points)])
    if any(b-a<2 for a,b in zip(all_x,all_x[1:])):
        raise ValueError("height buses require isolated branch columns")
    volumes = _VolumeIndex(boxes)
    edge = max(p.z for p in lines)
    def heading(p):
        return 1 if columns[p]>p.x else -1
    def order(p):
        return -p.y,heading(p),-p.x*heading(p),-p.z

    result = {}
    for _,group in groupby(sorted(lines,key=order),key=lambda p:(p.y,heading(p))):
        for i,p in enumerate(group):
            x = columns[p]
            if abs(p.x-x)<6 or p.y-1<minimum_y:
                continue
            pool.blocked_wires.discard(p)
            try:
                lead = _try_level(p,x,branch_y,owners[p],edge,i,pool,volumes)
            finally:
                pool.blocked_wires.add(p)
            if lead is not None:
                result[p] = lead
    return result
