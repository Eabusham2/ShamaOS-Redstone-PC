"""Slide audited circuits into available space beside and above their peers.

All search positions are integer translations. An interval sweep examines the
exact separation changes of a component's solid bands, including their support
blocks. The search cannot move a pin independently of its circuitry. Its cost
only picks trials for the ordinary shell router, timing and chunk comparison.
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import replace
from itertools import chain

from .bounded_checkpoint import FileBackedPartition, move_box
from .compact_placement import _translate, native_extent, TIER_GAP, SIDE_GAP
from .fold_placement import _distance, _spans
from .model import Box, Vec3

_ZERO = Vec3(0, 0, 0)


def _free(low, high, excluded):
    """Yield maximal closed integer intervals including one-block notches."""
    for a, b in sorted(excluded):
        if a > high:
            break
        if a > low:
            yield low, a-1
        low = max(low, b+1)
        if low > high:
            return
    if low <= high:
        yield low, high


def _sum_distance(ends, prefer=0):
    """Exact sum of distances from any integer to all endpoint anchors."""
    ordered = sorted(ends)
    sums = [0]
    for x in ordered:
        sums.append(sums[-1]+x)

    def evaluate(x):
        mid = bisect_left(ordered, x)
        return (2*mid-len(ordered))*x + sums[-1] - 2*sums[mid]
    low, high = ordered[(len(ordered)-1)//2], ordered[len(ordered)//2]
    return evaluate, max(low, min(high, prefer))


def _anchors(index, nets, shifts):
    """One trunk per net, including true fanouts and the fixed shell at -1."""
    ends = []
    rises = 0
    for net in nets:
        i, a, b, _, _, n = next(pin for pin in net if pin[0] == index)
        others = [(left+shifts[j].x, right+shifts[j].x) for j,left,right,*_ in net if j != i]
        ends.extend((min(t[0] for t in others)-a, max(t[1] for t in others)-b))
        rises += n
    return ends, rises


def _adjacent(boxes, fixed, *, bounds, prev, ends, rises):
    """Fit one body into X/Y pockets with its current Z face held fixed.

    For an overlapping pair of depth spans, horizontal separation is needed
    only for an interval of vertical offsets. Check the top of each interval
    of constant exclusions. Higher contacts save a rising stair on each pin.
    """
    left, right, bottom, top = bounds
    if not ends or left > right or bottom > top:
        return prev
    distance, aim = _sum_distance(ends, prev.x)
    events = {bottom, top, prev.y}
    limits = []
    for a in boxes:
        for b in fixed:
            if b.min.z-a.max.z > SIDE_GAP or a.min.z-b.max.z > SIDE_GAP:
                continue
            first = b.min.y-a.max.y-TIER_GAP
            last = b.max.y-a.min.y+TIER_GAP
            if first > top or last < bottom:
                continue
            lo, hi = b.min.x-a.max.x-SIDE_GAP, b.max.x-a.min.x+SIDE_GAP
            if lo <= right and hi >= left:
                limits.append((first, last, lo, hi))
                if bottom < first <= top:
                    events.add(first-1)
                if bottom <= last < top:
                    events.add(last+1)
    def cost(dx, dy):
        # The anchor sum counts the X span twice, plus a constant.
        return distance(dx) - 2*rises*dy, abs(dx-prev.x)+abs(dy-prev.y), dx, dy

    best = cost(prev.x, prev.y)
    for dy in sorted(events):
        for lo, hi in _free(left, right, ((x,z) for a,b,x,z in limits if a <= dy <= b)):
            best = min(best, cost(max(lo, min(hi, aim)), dy))
    return Vec3(best[2], best[3], 0)


def _depth(boxes, fixed, *, bounds, current, index, nets, shifts):
    """Slide along Z using the exact northernmost landing of each fanout."""
    low, high = bounds
    if low == high or not nets:
        return current
    # For a net with n of N contacts on this component, moving it by
    # dz costs n*dz - N*min(dz, other_north-own_north), up to a constant.
    # The slope changes only where the northernmost terminal changes owner.
    changes = {}
    slope = 0
    for net in nets:
        _,_,_,north,_,n = next(p for p in net if p[0] == index)
        kink = min(z+shifts[i].z for i,_,_,z,*_ in net if i != index)-north
        count = sum(p[-1] for p in net)
        slope += n-count
        changes[kink] = changes.get(kink,0) + count
    keys = sorted(changes)
    slopes, constants = [slope], [0]
    for key in keys:
        slopes.append(slopes[-1]+changes[key])
        constants.append(constants[-1]-key*changes[key])
    at = bisect_left(slopes,0)
    aim = keys[at-1]
    if slopes[at] == 0:
        aim = max(aim, min(current, keys[at]))
    def score(z):
        i = bisect_left(keys,z)
        return slopes[i]*z+constants[i], abs(z-current), z

    excluded = [(b.min.z-a.max.z-SIDE_GAP, b.max.z-a.min.z+SIDE_GAP)
                for a in boxes for b in fixed
                if b.min.x-a.max.x <= SIDE_GAP and a.min.x-b.max.x <= SIDE_GAP
                and b.min.y-a.max.y <= TIER_GAP and a.min.y-b.max.y <= TIER_GAP]
    best = score(current)
    for a,b in _free(low,high,excluded):
        best = min(best, score(max(a, min(b, aim))))
    return best[-1]


def _pose(parts, shell, nets, floor, roof, *, reverse=False):
    names = tuple(parts)
    shapes = [getattr(p, "collision_boxes", (p.bounds,)) for p in parts.values()]
    boxes = [p.bounds for p in parts.values()]
    west = min(b.min.x for b in boxes)
    east = max(b.max.x for b in boxes)
    north = min(b.min.z for b in boxes)
    south = max(b.max.z for b in boxes)
    ceiling = min(roof, max(b.max.y for b in boxes))
    incident = [[] for _ in names]
    for net in nets:
        for i,*_ in net:
            if i != -1:
                incident[i].append(net)
    # Preserve the counter reset strip and the physical input latch bank.
    # They are obstacles, even when entirely inside somebody else's XZ box.
    movable = [i for i,name in enumerate(names) if type(parts[name]) is FileBackedPartition]
    movable.sort(key=lambda i: (-len(incident[i]), boxes[i].size.y, names[i]), reverse=reverse)
    shifts = [_ZERO]*(len(names)+1)
    placed = list(shapes)
    for sweep in (movable, reversed(movable)):
        for i in sweep:
            b = boxes[i]
            part = parts[names[i]]
            ends, rises = _anchors(i, incident[i], shifts)
            fixed = tuple(chain((shell,), *(s for j,s in enumerate(placed) if j != i)))
            dz = shifts[i].z
            faces = tuple(move_box(box, Vec3(0,0,dz)) for box in shapes[i])
            xy = _adjacent(faces, fixed, prev=replace(shifts[i], z=0), ends=ends, rises=rises,
                bounds=(west-b.min.x, east-b.max.x, max(floor,part.surface_y+1)-b.min.y,
                        min(ceiling,part.maximum_y)-b.max.y))
            dz = _depth(tuple(move_box(box, xy) for box in shapes[i]), fixed,
                        bounds=(north-b.min.z, south-b.max.z), current=dz, index=i,
                        nets=incident[i], shifts=shifts)
            shifts[i] = replace(xy, z=dz)
            placed[i] = tuple(move_box(box, shifts[i]) for box in shapes[i])
    if all(v == _ZERO for v in shifts):
        return None
    dxz = [(s.x,s.z) for s in shifts]
    rise_gain = sum(n*shifts[i].y for net in nets for i,_,_,_,_,n in net)
    delta = _distance(nets, dxz) - _distance(nets, [(0,0)]*len(shifts)) - rise_gain
    if delta >= 0:
        return None
    return delta, dict(zip(names, shifts[:-1], strict=True))


def interlock_trials(groups, *, provisional, shell_origin, minimum_y, roof, device_slots=None):
    """Try the best two distinct legal rigid poses, never displace a fallback."""
    left, right, north = native_extent(provisional, shell_origin)
    keepout = Box(Vec3(left, minimum_y, north), Vec3(right, roof, shell_origin.z))
    ranked = {}
    for label, group in groups:
        indexed = {name:i for i,name in enumerate(group)}
        parts = {name: replace(p, use_contours=True) if type(p) is FileBackedPartition else p
                 for name,p in group.items()}
        if not any(type(p) is FileBackedPartition for p in parts.values()):
            continue
        nets = tuple(_spans(provisional, parts, indexed, shell_origin, port_pitch=3,
                            device_slots=device_slots))
        for reverse in (False, True):
            proposal = _pose(parts, keepout, nets, minimum_y, roof, reverse=reverse)
            if proposal is None:
                continue
            delta, shifts = proposal
            key = tuple(move_box(p.bounds, shifts[n]).min for n,p in parts.items())
            if key not in ranked or ranked[key][0] > delta:
                ranked[key] = delta, label, reverse, parts, shifts
    for delta,label,reverse,parts,shifts in sorted(ranked.values(), key=lambda x:x[:3])[:2]:
        yield "tight-contour-" + label.removeprefix("tight-") + ("-reverse" if reverse else ""), _translate(parts, shifts)
