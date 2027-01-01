"""Carry a connector row at its source height, then climb at its destination.

The usual layout climbs immediately and takes all the long X spans to a
single elevation. A tall bank of pins can instead use its full stack of Y
levels. The final turns are ordinary wire, stair and repeater primitives.
"""
from __future__ import annotations

from itertools import groupby
from functools import lru_cache
from heapq import heappop, heappush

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


def _blocked_leads(arms,p,x,level,first,stop,step,*,pitch=3):
    """Project real wire conflicts onto the candidate grid.

    Earlier arms can occupy hundreds of consecutive elevations along the
    same climb. A skipped landing already has a wire in its electrical
    halo. All other landings still undergo the complete block checks.
    """
    intervals = _crossings(level-p.y,step)
    left,right = sorted((p.x,x))
    if pitch not in (2, 3):
        raise ValueError("unsupported height bus pitch")
    occupied = bytearray(max(0,(stop-first+pitch-1)//pitch))
    for lo,hi,y,z in arms:
        dy = y-p.y
        if lo<=x<=hi and dy in intervals:
            a,b = intervals[dy]
            start = max(0,(z+a-first+pitch-1)//pitch)
            end = min(len(occupied),(z+b-first)//pitch+1)
            if start<end:
                occupied[start:end] = b"\x01"*(end-start)
        if abs(dy)<=1 and left<=hi and lo<=right:
            # An odd displacement can touch two two-block lanes.
            start = max(0,(z-1-first+pitch-1)//pitch)
            end = min(len(occupied),(z+1-first)//pitch+1)
            if start < end:
                occupied[start:end] = b"\x01"*(end-start)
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


def _skip_boxes(occupied, boxes, p, x, level, first, pitch, step=-1):
    """Exclude columns blocked by real X runs or ascending Z steps.

    A clear rise at a remote X can go back north beside a component.
    Only the section of the climb inside a given obstacle's elevation
    range constrains that turn. A physical replay still checks every
    accepted candidate, including the upper four-block turn.
    """
    def block(lo, hi):
        start = max(0, (lo-first+pitch-1)//pitch)
        end = min(len(occupied), (hi-first)//pitch+1)
        if start < end:
            occupied[start:end] = b"\x01"*(end-start)

    def distance(rise):
        # Ten steps between each pair of flat refresh positions.
        return rise+2*max(0,(rise-1)//10)

    west, east = sorted((p.x,x))
    for box in boxes:
        if box.min.x-1>east or box.max.x+1<west or box.max.y+2<p.y:
            continue
        if box.min.y-1 <= p.y:
            block(box.min.z-1,box.max.z+1)
        if box.min.x-1<=x<=box.max.x+1 and box.min.y-1<=level-4:
            lo = max(0, box.min.y-1-p.y)
            hi = min(level-4, box.max.y+2)-p.y
            # At the end of a full group include both flats if the
            # ascent continues beyond this box.
            extra = 2 if hi and hi%10==0 and hi<level-4-p.y else 0
            if step<0:
                block(box.min.z-1+distance(lo), box.max.z+1+distance(hi)+extra)
            else:
                block(box.min.z-1-distance(hi)-extra, box.max.z+1-distance(lo))


def _rise_order(lines, columns):
    """Give high contacts the inner landings on each side of the wall.

    Start with a monotone assignment when it leaves at least six
    blocks to turn. Offer the available columns from the inside out.
    Among eligible terminals at one elevation prefer the leading
    edge, so the following stair can pass outside its predecessor.
    This is a permutation of the original private X columns.
    """
    pins = sorted(lines,key=lambda q:(q.x,-q.y,q.z))
    slots = sorted(columns[p] for p in lines)
    paired = dict(zip(pins,slots,strict=True))
    if all(abs(p.x-x)>=6 for p,x in paired.items()):
        columns.update(paired)
    for sign in (-1,1):
        group = [p for p in lines if sign*(columns[p]-p.x)>0]
        slots = sorted(sign*columns[p] for p in group)
        pending = sorted((sign*p.x+6,p) for p in group)
        ready, selected = [], {}
        j = 0
        for slot in slots:
            while j < len(pending) and pending[j][0] <= slot:
                point = pending[j][1]
                heappush(ready,(-point.y,-sign*point.x,point.z,point))
                j += 1
            if not ready:
                break
            point = heappop(ready)[-1]
            selected[point] = sign*slot
        if len(selected) == len(group):
            columns.update(selected)


def _try_level(p,x,level,own,edge,start,pool,volumes,*,target=None,arms=(),
               short_boxes=None):
    """Test full axis intervals as sparse masks and the bend as literal blocks."""
    from .shell_columns import _reach
    reach = _reach(p,level)
    step = -1 if target is None else 1
    if short_boxes is None:
        # Reserve the complete rise beyond the common row.
        first = max(p.z+8,edge+8+(reach if step<0 else 0))+3*start
        pitch = 3
    else:
        # Skip only occupied intervals in front of this individual pin.
        first = p.z+6
        pitch = 2
    stop = first+2400
    if target is not None:
        stop = min(stop,target.escape_z-reach-36)
    west,east = sorted((p.x,x))
    blocked = pool.blocked_wires
    direction = 1 if x>p.x else -1
    checked = p.z
    reserved = _blocked_leads(arms,p,x,level,first,stop,step,pitch=pitch)
    if short_boxes is not None:
        _skip_boxes(reserved,short_boxes,p,x,level,first,pitch,step)
    for i,lead in enumerate(range(first,stop,pitch)):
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


def _alternate_rise(pool,spare,p,level,owner,start,order,volumes,arms,boxes):
    """Try unclaimed columns on both sides of a blocked direct turn.

    Reserve the original fallback until a complete replacement clears
    the other terminals. Skip increasingly wide neighboring intervals
    after each failed pair. Later passes still check all programmed taps.
    """
    a,b = p.x-6,p.x+6
    for jump in (8,32,0):
        a,b = spare._free(spare.left,a),spare._free(spare.right,b)
        for x in sorted((a,b),key=lambda t:(abs(t-p.x),t)):
            lead = _try_level(p,x,level,owner,start,order,pool,volumes,arms=arms,short_boxes=boxes)
            if lead is not None:
                spare.reserve(x)
                return lead
        a,b = a-jump,b+jump
    return None


def height_buses(points,columns,access,branch_y,owners,boxes,pool,minimum_y,maximum_y,*,first_z,
                 targets=None,tiers=None,flexible=False,short_rises=False,row_outputs=frozenset(),
                 debug_rows=frozenset(),low_contacts=frozenset()):
    """Reserve independent X runs in stacked layers of a south-facing connector.

    An unsuccessful attempt cannot claim a pin or change a reservation. All
    unclaimed contacts still have to route with the ordinary stair planner.
    """
    if type(short_rises) is not bool or (short_rises and targets and not flexible):
        raise ValueError("short rises require private fallback columns")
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
    if short_rises:
        _rise_order(lines,columns)
        boxes = tuple(boxes)
    volumes = _VolumeIndex(boxes)
    spare = None
    if debug_rows and short_rises:
        from .parent_density import _Columns
        spare = _Columns(2)
        for x in sorted(set(columns.values())|pool.branch_x):
            spare.reserve(x)
    headings = {}
    released = None
    if low_contacts:
        from .face_lanes import SpareColumns,outward_rows
        if not short_rises or not flexible or not low_contacts<=set(lines):
            raise ValueError("the lower connector needs all its measured pins and direct partners")
        headings = outward_rows(low_contacts,columns,targets)
        released = SpareColumns()
    edge = max(p.z for p in lines)
    def heading(p):
        if p in headings:
            return headings[p]
        if flexible and p in debug_rows and p in targets and targets[p].branch_x>p.x:
            return 1
        if flexible and p in row_outputs and p in targets and targets[p].branch_x<p.x:
            return -1
        return 1 if columns[p]>p.x else -1
    def order(p):
        return -p.y,heading(p),-p.x*heading(p),-p.z

    result = {}
    arms = []
    for _,group in groupby(sorted(lines,key=order),key=lambda p:(p.y,heading(p))):
        for i,p in enumerate(group):
            x = columns[p]
            if (abs(p.x-x)<6 and p not in headings) or p.y-1<minimum_y:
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
                                      volumes,target=target,arms=arms,short_boxes=boxes if short_rises else None)
                if lead is None:
                    choices = released.choices(p,headings[p],x) if p in headings else (x,)
                    for choice in choices:
                        lead = _try_level(p,choice,branch_y,owners[p],start,position,pool,volumes,
                                          target=None if flexible else target,arms=arms,
                                          short_boxes=boxes if short_rises else None)
                        if lead is not None:
                            break
                if lead is None and spare is not None:
                    lead = _alternate_rise(pool,spare,p,branch_y,owners[p],start,position,volumes,arms,boxes)
                    if lead is not None:
                        columns[p] = lead.branch_x
                if lead is not None and released is not None:
                    # A direct partner or another proven climb just made
                    # the original column available for the next low pin.
                    released.commit(x,lead.branch_x)
                    columns[p] = lead.branch_x
            finally:
                pool.blocked_wires.add(p)
            if lead is not None:
                result[p] = lead
                arms.append((min(p.x,lead.branch_x),max(p.x,lead.branch_x),p.y,lead.wall_lead_z))
    return result
