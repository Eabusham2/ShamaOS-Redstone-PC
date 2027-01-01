"""Carry a connector row at its source height, then climb at its destination.

The usual layout climbs immediately and takes all the long X spans to a
single elevation. A tall bank of pins can instead use its full stack of Y
levels. The final turns are ordinary wire, stair and repeater primitives.
"""
from __future__ import annotations

from itertools import groupby
from functools import lru_cache

from .external_router import _Escape, _VolumeIndex, _climb_headroom, _escape_points
from .memory import SUPPORT
from ..model import Vec3


@lru_cache(maxsize=384)
def _crossings(height,step):
    """Forbidden lead offsets when a climb crosses an existing horizontal arm."""
    from .shell_columns import _reach
    # Use the exact landing implementation, including both blocks of
    # every refresh plateau and the final four-block rise.
    p = Vec3(0,0,0)
    path = _escape_points(p,step*_reach(p,height),3,height,wall_lead_z=0,branch_direction=step)
    bounds = {}
    for q in path:
        if q.x!=3:
            continue
        for plane in (q.y-1,q.y,q.y+1):
            left,right = bounds.get(plane,(-q.z-1,-q.z+1))
            bounds[plane] = min(left,-q.z-1), max(right,-q.z+1)
    return bounds


def _blocked_leads(arms,p,x,level,first,stop,step):
    """Project real wire conflicts onto the candidate three-block grid.

    Earlier arms can occupy hundreds of consecutive elevations along the
    same climb. A skipped landing already has a wire in its electrical
    halo. All other landings still undergo the complete block checks.
    """
    intervals = _crossings(level-p.y,step)
    left,right = sorted((p.x,x))
    occupied = bytearray(max(0,(stop-first+2)//3))
    for lo,hi,y,z in arms:
        dy = y-p.y
        if lo<=x<=hi and dy in intervals:
            a,b = intervals[dy]
            start,end = max(0,(z+a-first+2)//3),min(len(occupied),(z+b-first)//3+1)
            if start<end:
                occupied[start:end] = b"\x01"*(end-start)
        if abs(dy)<=1 and left<=hi and lo<=right:
            index = (z-first+1)//3
            if 0<=index<len(occupied):
                occupied[index] = 1
    return occupied


def _turn_clear(pool, volumes, start, x, level, lead, landing, step):
    """Check the literal bend and every step, including the return to the trunk."""
    path = _escape_points(start,landing,x,level,wall_lead_z=lead,branch_direction=step)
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


def _try_level(p,x,level,own,edge,start,pool,volumes,*,target=None,arms=()):
    """Test full axis intervals as sparse masks and the bend as literal blocks."""
    from .shell_columns import _reach
    reach = _reach(p,level)
    # The flat lead has to clear the complete row before turning back
    # north. Preserve both turns and all four levels of the upper rise.
    step = -1 if target is None else 1
    first = max(p.z+8,edge+8+(reach if step<0 else 0))+3*start
    stop = first+2400
    if target is not None:
        stop = min(stop,target.escape_z-reach-36)
    west,east = sorted((p.x,x))
    blocked = pool.blocked_wires
    direction = 1 if x>p.x else -1
    checked = p.z
    reserved = _blocked_leads(arms,p,x,level,first,stop,step)
    for i,lead in enumerate(range(first,stop,3)):
        if reserved[i]:
            continue
        z = lead+step*reach
        # Every following candidate extends the same flat access wire.
        # No other route changes until this entire approach is accepted.
        if (pool.heads.intersects_z(p,p.z if checked==p.z else checked+1,lead)
                or pool.placed.blocking_z(p,checked+1,lead)
                or volumes.blocking_z(p,checked+1,lead,own=own)
                or blocked.nearby_z(p,checked+1,lead)):
            return None
        checked = lead
        corner = p.offset(dz=lead-p.z)
        if (pool.heads.intersects_x(corner,west,east)
                or pool.placed.blocking_x(corner,west,east)
                or volumes.blocking_x(corner,west,east,own=None)
                or blocked.nearby_x(corner,west,east)):
            continue
        # The last three X positions are included a second time when
        # deriving stair headroom. They are emitted exactly once.
        tail = corner.offset(dx=x-p.x-3*direction)
        route = _turn_clear(pool,volumes,tail,x,level,lead,z,step)
        if route is None:
            continue
        steps,heads = route
        pool.heads.update(heads)
        for occupied in (pool.reserved,blocked):
            occupied.update_z(p,p.z,lead)
            occupied.update_x(corner,west,east)
            occupied.update(steps)
        pool.branch_x.add(x)
        return _Escape(p,z,x,wall_lead_z=lead,branch_direction=step)
    return None


def _ordered_rows(lines, columns, level, targets):
    """Keep runs parallel on each height, retaining enough room to turn.

    A complete sorted row minimizes total horizontal travel. When a
    sorted landing is too close, uncross only opposing neighbors. Each
    exchange removes an inversion without moving another row's landing.
    """
    from .shell_columns import _reach
    rows = {}
    for p in lines:
        if not targets or p not in targets:
            rows.setdefault((p.y,p.z),[]).append(p)
    for row in rows.values():
        row.sort(key=lambda p:p.x)
        span = _reach(row[0], level)
        slots = sorted(columns[p] for p in row)
        if all(abs(x-p.x)>=span for p,x in zip(row,slots,strict=True)):
            columns.update(zip(row,slots,strict=True))
            continue
        for _ in row:
            changed = False
            for p,q in zip(row,row[1:]):
                a,b = columns[p],columns[q]
                if a>b and b<=p.x-span and a>=q.x+span:
                    columns[p],columns[q] = b,a
                    changed = True
            if not changed:
                break


def height_buses(points,columns,access,branch_y,owners,boxes,pool,minimum_y,maximum_y,*,first_z,
                 targets=None,tiers=None,flexible=False):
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
    if targets is not None:
        if (not targets.keys()<=set(points) or len(set(columns.values()))!=len(columns)
                or len({t.branch_x for t in targets.values()})!=len(targets)
                or any((not flexible and t.branch_x!=columns[p])
                       or t.branch_x not in pool.branch_x or t.branch_direction!=-1
                       for p,t in targets.items())):
            raise ValueError("a paired bus needs exclusive facing columns")
        all_x = sorted([*pool.branch_x,*(columns[p] for p in points if flexible or p not in targets)])
    else:
        all_x = sorted([*pool.branch_x,*(columns[p] for p in points)])
    if any(b-a<2 for a,b in zip(all_x,all_x[1:])):
        raise ValueError("height buses require isolated branch columns")
    if tiers is not None:
        _ordered_rows(lines,columns,branch_y,None if flexible else targets)
    volumes = _VolumeIndex(boxes)
    edge = max(p.z for p in lines)
    def heading(p):
        return 1 if columns[p]>p.x else -1
    def order(p):
        return -p.y,heading(p),-p.x*heading(p),-p.z

    result = {}
    arms = []
    for _,group in groupby(sorted(lines,key=order),key=lambda p:(p.y,heading(p))):
        for i,p in enumerate(group):
            x = columns[p]
            if abs(p.x-x)<6 or p.y-1<minimum_y:
                continue
            pool.blocked_wires.discard(p)
            try:
                target = targets.get(p) if targets else None
                start, position = edge,i
                if tiers is not None:
                    high,station = tiers
                    # The high processor lanes can turn over short
                    # devices immediately. Low outlets rise beyond the
                    # controllers so they do not block their neighbors.
                    start,position = (p.z,0) if p.y>=high else (max(station,p.z),i)
                # An opposing turn on a crowded row can block the very
                # next pin. Only bend toward a facing partner on the
                # same side, retaining the independently reserved exit.
                lead = None
                if flexible and target and heading(p)*(target.branch_x-p.x)>=6:
                    lead = _try_level(p,target.branch_x,branch_y,owners[p],start,position,pool,
                                      volumes,target=target,arms=arms)
                if lead is None:
                    lead = _try_level(p,x,branch_y,owners[p],start,position,pool,volumes,
                                      target=None if flexible else target,arms=arms)
            finally:
                pool.blocked_wires.add(p)
            if lead is not None:
                result[p] = lead
                arms.append((min(p.x,lead.branch_x),max(p.x,lead.branch_x),p.y,lead.wall_lead_z))
    return result
