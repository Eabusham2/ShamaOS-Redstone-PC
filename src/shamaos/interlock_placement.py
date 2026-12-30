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


def _depth_cost(index, nets, shifts, current):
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

    return score, aim


def _depth(boxes, fixed, *, bounds, current, index, nets, shifts):
    """Slide along Z using the exact northernmost landing of each fanout."""
    low, high = bounds
    if low == high or not nets:
        return current
    score, aim = _depth_cost(index,nets,shifts,current)
    excluded = [(b.min.z-a.max.z-SIDE_GAP, b.max.z-a.min.z+SIDE_GAP)
                for a in boxes for b in fixed
                if b.min.x-a.max.x <= SIDE_GAP and a.min.x-b.max.x <= SIDE_GAP
                and b.min.y-a.max.y <= TIER_GAP and a.min.y-b.max.y <= TIER_GAP]
    best = score(current)
    for a,b in _free(low,high,excluded):
        best = min(best, score(max(a, min(b, aim))))
    return best[-1]


def _cavity(boxes, fixed, *, bounds, prev, index, nets, shifts, budget=96):
    """Search three coordinates jointly over integer exclusion boxes.

    In each remaining region the best point is the clamped median X,
    highest legal Y and the closest Z slope change. If it collides, all
    translations with that overlap are impossible. Split around the
    obstruction and process the lowest-cost remaining region first. A
    bounded search can always keep the original pose.
    """
    from heapq import heappop, heappush

    if not nets:
        return prev
    ends,rises = _anchors(index,nets,shifts)
    horizontal,aim_x = _sum_distance(ends,prev.x)
    depth,aim_z = _depth_cost(index,nets,shifts,prev.z)
    def cost(x,y,z):
        return (horizontal(x)+2*(depth(z)[0]-rises*y),
                abs(x-prev.x)+abs(y-prev.y)+abs(z-prev.z),x,y,z)

    original = cost(prev.x,prev.y,prev.z)
    queue = []
    def offer(lo,hi):
        x = max(lo[0],min(hi[0],aim_x))
        z = max(lo[2],min(hi[2],aim_z))
        rank = cost(x,hi[1],z)
        if rank < original:
            heappush(queue,(rank,lo,hi))

    def obstacle(x,y,z):
        # Work from large spans inward to prune a large blocked volume
        # before considering small corners and wire clearances.
        for a in moving:
            left,right = a.min.x+x-SIDE_GAP, a.max.x+x+SIDE_GAP
            floor,roof = a.min.y+y-TIER_GAP, a.max.y+y+TIER_GAP
            north,south = a.min.z+z-SIDE_GAP, a.max.z+z+SIDE_GAP
            for b in barriers:
                if (left<=b.max.x and right>=b.min.x and floor<=b.max.y
                        and roof>=b.min.y and north<=b.max.z and south>=b.min.z):
                    return ((b.min.x-a.max.x-SIDE_GAP, b.min.y-a.max.y-TIER_GAP, b.min.z-a.max.z-SIDE_GAP),
                            (b.max.x-a.min.x+SIDE_GAP, b.max.y-a.min.y+TIER_GAP, b.max.z-a.min.z+SIDE_GAP))
        return None

    def size(b):
        return (b.max.x-b.min.x+1)*(b.max.y-b.min.y+1)*(b.max.z-b.min.z+1)
    moving = sorted(boxes,key=size,reverse=True)
    barriers = sorted(fixed,key=size,reverse=True)
    lo, hi = bounds
    if any(a>b for a,b in zip(lo,hi,strict=True)):
        return prev
    offer(lo,hi)
    for _ in range(budget):
        if not queue:
            break
        (_,_,x,y,z),lo,hi = heappop(queue)
        hit = obstacle(x,y,z)
        if hit is None:
            return Vec3(x,y,z)
        # Each surviving integer translation belongs to exactly one
        # child. Cut on the two horizontal axes before considering height.
        for i in (0,2,1):
            a,b = hit[0][i],hit[1][i]
            if lo[i]<a:
                offer(lo,hi[:i]+(a-1,)+hi[i+1:])
                lo = lo[:i]+(a,)+lo[i+1:]
            if hi[i]>b:
                offer(lo[:i]+(b+1,)+lo[i+1:],hi)
                hi = hi[:i]+(b,)+hi[i+1:]
    return prev


def _pose(parts, shell, nets, floor, roof, *, reverse=False, joint=False):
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
    from .hardware.stack_bank import StackBank
    from .hardware.register_partition import RegisterPartition
    mobile = (FileBackedPartition,StackBank,RegisterPartition) if joint else (FileBackedPartition,)
    movable = [i for i,name in enumerate(names) if type(parts[name]) in mobile]
    movable.sort(key=lambda i: (-len(incident[i]), boxes[i].size.y, names[i]), reverse=reverse)
    shifts = [_ZERO]*(len(names)+1)
    placed = list(shapes)
    for sweep in (movable, reversed(movable)):
        for i in sweep:
            b = boxes[i]
            part = parts[names[i]]
            ends, rises = _anchors(i, incident[i], shifts)
            fixed = tuple(chain((shell,), *(s for j,s in enumerate(placed) if j != i)))
            if joint:
                lo = (west-b.min.x, max(floor,part.surface_y+1)-b.min.y,north-b.min.z)
                hi = (east-b.max.x,min(ceiling,part.maximum_y)-b.max.y,south-b.max.z)
                shifts[i] = _cavity(shapes[i],fixed,bounds=(lo,hi),prev=shifts[i],
                                    index=i,nets=incident[i],shifts=shifts)
                placed[i] = tuple(move_box(box,shifts[i]) for box in shapes[i])
                continue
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
        for reverse,joint in ((False,False),(True,False),(False,True),(True,True)):
            proposal = _pose(parts, keepout, nets, minimum_y, roof, reverse=reverse,joint=joint)
            if proposal is None:
                continue
            delta, shifts = proposal
            key = tuple(move_box(p.bounds, shifts[n]).min for n,p in parts.items())
            if key not in ranked or ranked[key][0] > delta:
                ranked[key] = delta, label+("-3d" if joint else ""), reverse, parts, shifts
    for trial,(_,label,reverse,parts,shifts) in enumerate(sorted(ranked.values(),key=lambda x:x[:3])[:2]):
        prefix = "tight-contour-" + label.removeprefix("tight-") + ("-reverse" if reverse else "")
        pose = _translate(parts,shifts)
        yield prefix, pose
        if trial==0:
            order = {name:i for i,name in enumerate(pose)}
            spans = tuple(_spans(provisional,pose,order,shell_origin,port_pitch=3,device_slots=device_slots))
            fitted = _fit_chunks(pose,keepout,spans)
            if fitted is not None:
                yield prefix+"-grid",fitted


def _fit_chunks(parts, keepout, nets):
    """Try small shifts on the most promising pose with every bus reconnected.

    Test each translation in its true sub-chunk phase. Large poses use
    the enclosing dimensions as a search hint. The final clock and the
    measured size of the entire connection decide every adoption.
    """
    from .hardware.contours import isolated

    names = tuple(parts)
    shifted = [_ZERO]*(len(parts)+1)
    shapes = [getattr(p,"collision_boxes",(p.bounds,)) for p in parts.values()]
    placed = list(shapes)
    incident = [[] for _ in names]
    for net in nets:
        for i,*_ in net:
            if i!=-1:
                incident[i].append(net)
    for i,key in enumerate(names):
        part = parts[key]
        if not isinstance(part, FileBackedPartition) or not incident[i]:
            continue
        phases = part._proof.metadata["phases"]
        x0,z0 = part.offset.x,part.offset.z
        used,w,d = phases[(z0%16)*16+(x0%16)]
        anchors,_ = _anchors(i,incident[i],shifted)
        xcost,_ = _sum_distance(anchors)
        zcost,_ = _depth_cost(i,incident[i],shifted,0)
        wire = xcost(0)+2*zcost(0)[0]
        choices = []
        for k,(n,width,depth) in enumerate(phases):
            if n>used or width>w or depth>d:
                continue
            dx,dz = (k%16-x0+8)%16-8, (k//16-z0+8)%16-8
            distance = xcost(dx)+2*zcost(dz)[0]
            if (n,width*depth,distance) >= (used,w*d,wire) or distance>wire:
                continue
            choices.append((n,width*depth,distance,abs(dx)+abs(dz),dx,dz))
        if not choices:
            continue
        fixed = tuple(chain((keepout,),*(s for j,s in enumerate(placed) if j!=i)))
        for *_,dx,dz in sorted(choices):
            offset = Vec3(dx,0,dz)
            moved = tuple(move_box(box,offset) for box in shapes[i])
            if isolated(moved,fixed):
                placed[i] = moved
                shifted[i] = offset
                break
    if any(shifted[i]!=_ZERO for i in range(len(names))):
        return _translate(parts,dict(zip(names,shifted[:-1],strict=True)))
