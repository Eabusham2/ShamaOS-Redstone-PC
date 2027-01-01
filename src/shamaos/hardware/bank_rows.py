"""Route lower memory trunks through the gaps in the processor inclines."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from .bus_timing import _family, match_bus_routes
from .fabric_routes import _bounds, _check_upper, _wire_length
from .local_router import _axis_ticks
from ..worldio import WorldWriteError


def _span(low,high):
    return ((1 << (high-low+1))-1) << low


def _trunk_rows(plan, crossing, *, mirror, phase, limits=None, earliest=False):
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
        if limits is not None:
            limit = min(limit,limits[i])
        edge = (-hi,-lo) if mirror else (lo,hi)
        choices.append(((limit,edge) if earliest else edge,limit,i,lo,hi,columns))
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


def _flat(length):
    return _axis_ticks(length,1,length-1)


def _timing_terms(plan,offsets,align):
    """Measure each fixed stair and X span once. Only the Z runs can change."""
    paths = iter(plan.iter_delays())
    terms = []
    for net,z in zip(plan.nets,plan.track_zs,strict=True):
        field = _family(net.name)
        if field is None or field.partition("_")[0] not in align:
            raise ValueError("expected a known storage bus")
        group = field if field.endswith("_selected_word") else field.partition("_")[0]
        # At either end the approach has six steps and the upper turn
        # takes four. The first and last dust lie outside the private run.
        start = plan.escapes[net.source].escape_z-10
        limit = start-2
        sinks = []
        for point in net.sinks:
            end = plan.escapes[point].escape_z-10
            path = next(paths)
            if path.name!=net.name or min(start,end)-z<2:
                raise ValueError("unmatched private memory path")
            delay = path.ticks+offsets.get(net.source,0)+offsets.get(point,0)
            sinks.append((end,delay-_flat(start-z)-_flat(end-z)))
            limit = min(limit,end-2)
        terms.append((group,limit,start,sinks))
    if next(paths,None) is not None:
        raise ValueError("unexpected memory path")
    return terms


def _arrivals(terms,rows):
    targets = defaultdict(int)
    counts = defaultdict(int)
    for (group,_,start,sinks),z in zip(terms,rows,strict=True):
        source = _flat(start-z)
        for end,delay in sinks:
            targets[group] = max(targets[group],delay+source+_flat(end-z))
            counts[group] += 1
    return targets,sum(counts[k]*v for k,v in targets.items())


def _latest_rows(terms,targets):
    """Reserve matching space before assigning shared rows.

    A receiver can spend four ticks at each interior repeatable position.
    The maximum attainable delay grows monotonically as the branch extends.
    Include every separate receiver on the shared address and data trunks.
    """
    result = []
    for group,limit,start,sinks in terms:
        z = limit
        for end,delay in sinks:
            goal = targets[group]-delay
            missing = goal-_flat(start-z)-4*(end-z-1)
            if missing<=0:
                continue
            low,high = z-(missing+3)//4,z
            while low<high:
                mid = (low+high+1)//2
                if _flat(start-mid)+4*(end-mid-1)<goal:
                    high = mid-1
                else:
                    low = mid
            z = low
        result.append(z)
    return result


def _scheduled(plan,crossing,boxes,offsets,align,north):
    """Avoid moving the last few unmatched returns through an entire busy deck."""
    if (plan.lowered or plan.direct or plan.extra_ticks or plan.bus_timing
            or any(e.branch_direction!=-1 for e in plan.escapes.values())):
        raise ValueError("expected unprogrammed northbound storage wires")
    terms = _timing_terms(plan,offsets,align)
    first,_ = _arrivals(terms,[t[1] for t in terms])
    candidates = []
    for earliest in (False,True):
        for mirror in (True,False):
            for phase in range(3):
                targets = first
                limits = _latest_rows(terms,targets)
                for _ in range(6):
                    rows,blocked = _trunk_rows(plan,crossing,mirror=mirror,phase=phase,
                                              limits=limits,earliest=earliest)
                    if min(rows)<north:
                        break
                    updated,cost = _arrivals(terms,rows)
                    limits = _latest_rows(terms,updated)
                    if all(z<=hi for z,hi in zip(rows,limits,strict=True)):
                        trial = replace(plan,track_spacing=3,track_zs=rows,
                                         bounds=_bounds(plan.escapes,rows,plan.branch_y,plan.trunk_y))
                        if trial.bounds.min.z>=north:
                            candidates.append((cost*_wire_length(trial),trial,blocked,updated))
                        break
                    targets = {k:max(v,targets[k]) for k,v in updated.items()}
                    limits = _latest_rows(terms,targets)
    # The estimate only orders candidates. Program the original physical
    # repeaters and recheck every contact, latency group, obstacle and turn.
    for score,trial,blocked,times in sorted(candidates,key=lambda row:row[0]):
        try:
            actual = match_bus_routes(trial,offsets,align_commands=align,row_blocked=blocked)
            _check_upper(actual,crossing,boxes)
        except (ValueError,WorldWriteError):
            continue
        measured = {k if k.endswith("_selected_word") else k.partition("_")[0]
                    for k in actual.bus_timing}
        if (actual.track_zs!=trial.track_zs or measured!=times.keys()
                or any(t["matched_ticks"]!=times[k if k in times else k.partition("_")[0]]
                       for k,t in actual.bus_timing.items())):
            raise ValueError("memory row timing disagrees with programmed repeaters")
        return score,actual
    return None


def processor_rows(plan, crossing, boxes, offsets, align, *, north=None):
    """Compare complete matched runs, including the last return from each bank."""
    options = []
    if north is not None:
        scheduled = _scheduled(plan,crossing,boxes,offsets,align,north)
        if scheduled is not None:
            options.append(scheduled)
    for mirror in (True,False):
        for phase in range(3):
            try:
                option = _matched(plan,crossing,boxes,offsets,align,mirror,phase)
            except (ValueError,WorldWriteError):
                continue
            if north is not None and option.bounds.min.z<north:
                continue
            delay = sum(data["matched_ticks"]*data["paths"] for data in option.bus_timing.values())
            options.append((delay*_wire_length(option),option))
    return min(options,key=lambda item:item[0])[1] if options else None
