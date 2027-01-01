"""Turn a tall contact's last incline toward its receivers.

A GPU output behind the CPU, for example, can travel south to the CPU
directly. Climbing north and returning on another column needlessly
visits that stretch twice. Keep the horizontal parts of the approaches
fixed and fit the connecting trunk in the gap between arrivals.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from .external_router import _VolumeIndex
from .shell_columns import _reach
from .shell_reflow import (_Deck, _clear, _contacts, _layout, _mask, _prefixes,
                           _protected, _qualify, _verify_columns)
from ..placement_footprint import ChunkFootprint
from ..worldio import WorldWriteError


def _coverage(plan):
    """Map the routed chunks into X bitsets indexed by chunk row."""
    footprint = ChunkFootprint()
    plan.add_footprint(footprint)
    west = plan.bounds.min.x//16
    rows = defaultdict(int)
    for (rx,rz),bits in footprint.regions.items():
        offset = 32*rx-west
        for i in range(32):
            row = (bits>>(32*i))&0xffffffff
            if row:
                rows[32*rz+i] |= row<<offset if offset>=0 else row>>-offset
    return west,rows


def _between(plan, routing, fixed):
    deck = _Deck(plan,routing)
    rows = list(plan.track_zs)
    lower = {i for i,n in enumerate(plan.nets) if n.name in plan.lowered}
    # A new incline can enter a previously empty space beside a low
    # return. Cover the entire descent and both sides of each lower turn.
    floor = defaultdict(int)
    intervals = defaultdict(list)
    for i,net in enumerate(plan.nets):
        if i in lower:
            for z in range(rows[i]-10,rows[i]+15):
                floor[z] |= deck.spans[i]
        for p in _contacts(net):
            e = plan.escapes[p]
            end = e.wall_lead_z if e.wall_lead_z is not None else e.escape_z
            intervals[e.branch_x].append((min(rows[i],end),max(rows[i],end),i))

    west,covered = _coverage(plan)
    offers = []
    for i,net in enumerate(plan.nets):
        if i in fixed:
            continue
        arms = sorted((plan.escapes[p] for p in _contacts(net)),key=lambda a:a.escape_z)
        first,second = arms[:2]
        p = first.endpoint
        if (first.wall_lead_z is None or first.branch_direction!=-1
                or first.wall_lead_z-first.escape_z!=_reach(p,plan.branch_y)
                or p.y>plan.branch_y-8 or abs(first.branch_x-p.x)<6):
            continue
        landing = 2*first.wall_lead_z-first.escape_z
        lo,hi = landing+12,second.escape_z-12
        if lo>hi:
            continue
        x = first.branch_x
        if floor.get(landing,0) & _mask(x-1-deck.west,x+1-deck.west):
            continue
        # A fixed departure and a landing in the middle shorten every
        # affected path by at least this amount, before repeater phases.
        saving = 2*(first.escape_z-rows[i])
        if saving >= 24:
            offers.append((-saving,hi-lo,i,replace(first,branch_direction=1,escape_z=landing),lo,hi))

    if not offers:
        return plan,frozenset()
    pool = _prefixes(plan,routing)
    volumes = _VolumeIndex(routing.obstacle_bounds)
    exits = dict(plan.escapes)
    changed = set()
    for _,_,i,arm,lo,hi in sorted(offers):
        p,x = arm.endpoint,arm.branch_x
        for col in range(x-plan.column_pitch+1,x+plan.column_pitch):
            for first,_,owner in intervals.get(col,()):
                if owner!=i and first>arm.wall_lead_z:
                    hi = min(hi,first-4)
        span = deck.spans[i]
        # Every new step must stay inside the original wire footprint.
        # Only the turned column and the new X trunk can add coverage.
        # All the other branches shrink inside their old intervals.
        entry = 1 << (x//16-west)
        xs = [plan.escapes[q].branch_x for q in _contacts(plan.nets[i])]
        width = _mask(min(xs)//16-west,max(xs)//16-west)
        row = None
        for chunk in range(arm.wall_lead_z//16,hi//16+1):
            cover = covered.get(chunk,0)
            if not cover & entry:
                break
            if width & ~cover or 16*chunk+15 < lo:
                continue
            row = deck._available(deck.top,span,max(lo,16*chunk),min(hi,16*chunk+15),deck.pitch,deck.first)
            if row is not None:
                break
        if row is None:
            continue
        # All other inclines are in different X columns or beyond the
        # complete new interval. Recheck every wire and stair head here.
        if not _clear(pool,volumes,p,arm,plan.branch_y,x,1 if x>p.x else -1,checking=True):
            continue
        if i not in lower:
            deck.top[rows[i]] ^= span
        deck.top[row] |= span
        lower.discard(i)
        intervals[x].append((arm.wall_lead_z,row,i))
        rows[i] = row
        exits[p] = arm
        changed.add(p)
    return _layout(plan,rows=rows,lower=lower,escapes=exits),frozenset(changed)


def through_rows(wiring, routing, *, preserve_macros=()):
    """Offer a physical alternative and verify it against the same connected tile."""
    plan = wiring.routes
    if (not plan.nets or plan.direct or plan.bus_timing or plan.extra_ticks or wiring.tile.row_offsets
            or "through_rows" in wiring.resources or plan.track_spacing not in (3,4)
            or plan.column_pitch not in (2,3) or plan.trunk_y-plan.branch_y!=4
            or any(n.wired_or for n in plan.nets)
            or not any(e.wall_lead_z is not None for e in plan.escapes.values())
            or not plan.bounds or plan.bounds.size.x*(len(plan.escapes)+plan.bounds.size.z)>1<<29):
        return wiring
    fixed = _protected(wiring,preserve_macros=preserve_macros)
    _verify_columns(plan)
    try:
        layout,turned = _between(plan,routing,fixed)
        if turned:
            return _qualify(wiring,routing,layout,fixed,through=turned)
    except (ValueError,WorldWriteError):
        # The original board is already routed. Do not relax a clearance
        # or approve a slower path to accommodate a middle row.
        pass
    return wiring
