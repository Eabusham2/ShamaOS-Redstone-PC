"""Put separate data wires over the same chunks without sharing redstone."""
from __future__ import annotations

from bisect import bisect_left, insort
from collections import Counter,defaultdict

from .local_router import _axis_ticks


class _Runs:
    """Sparse, inclusive chunk intervals along an axis, independent of run length."""

    def __init__(self):
        self.lines = defaultdict(list)

    def cover(self, key, a, b):
        line = self.lines[key]
        lo = bisect_left(line, (a,))
        if lo and line[lo-1][1] >= a-1:
            lo -= 1
        hi = lo
        while hi < len(line) and line[hi][0] <= b+1:
            a, b = min(a, line[hi][0]), max(b, line[hi][1])
            hi += 1
        line[lo:hi] = [(a,b)]

    def extra(self, key, a, b):
        total = b-a+1
        for low, high in self.lines.get(key, ()):
            if low > b:
                break
            total -= max(0, min(b,high)-max(a,low)+1)
        return total


def _ticks(ends, row):
    # Six blocks to emerge at branch height and four to meet the trunk.
    # Only the two flat runs between these stairs change length.
    total = 0
    for z in ends:
        length = abs(row-z)-10
        total += _axis_ticks(length, 1, length-1)
    return total


def _slide_bends(points, original, fixed, *, pitch, prior, by_face=False):
    """Slide bends of two-terminal wires between their existing stair landings.

    The trunk stays between both ends. Moving one end of a flat run
    shortens the other by exactly the same amount. No pin, stair direction,
    powered timing circuit or fanout changes. Reserve every unmoved trunk
    before trying a new row, including those still awaiting a decision.
    """
    if len(prior) != len(original):
        raise ValueError("missing reference wire")
    if pitch not in (3,4) or any((z-original[0]) % pitch for z in original):
        raise ValueError("inconsistent shell wire grid")
    tracks = defaultdict(list)
    horizontal, vertical = _Runs(), _Runs()
    def record(arms, left, right, z):
        horizontal.cover(z//16, left//16, right//16)
        for x,y in arms:
            vertical.cover(x//16, min(y,z)//16, max(y,z)//16)

    queue = []
    for i,(arms,row) in enumerate(zip(points,original,strict=True)):
        xs, zs = zip(*arms)
        a,b = min(xs), max(xs)
        tracks[row].append((a,b))
        if i in fixed or len(zs) != 2 or not min(zs)+12 <= row <= max(zs)-12:
            record(arms,a,b,row)
            continue
        # Occupying adjacent columns on one face first can keep an
        # entire bank of parallel returns in the same horizontal chunks.
        priority = (min(zs), -a) if by_face else min(zs)-max(zs)
        queue.append((priority,i,a,b,zs))
    for intervals in tracks.values():
        intervals.sort()
        if any(r+4 > l for (_,r),(l,_) in zip(intervals,intervals[1:])):
            raise ValueError("overlapping shell tracks")
    result = list(original)
    # Reserve every other track while moving just this bend.
    for _,i,a,b,ends in sorted(queue):
        start = original[i]
        tracks[start].remove((a,b))
        low, high = min(ends)+12, max(ends)-12
        low += (start-low) % pitch
        high -= (high-start) % pitch
        limit = _ticks(ends,prior[i])

        def available(z):
            intervals = tracks.get(z, ())
            k = bisect_left(intervals, (a,))
            return ((not k or intervals[k-1][1]+4 <= a) and
                    (k == len(intervals) or intervals[k][0] >= b+4) and _ticks(ends,z) <= limit)

        choices = {start}
        for rows in (range(low,high+1,pitch), range(high,low-1,-pitch)):
            for z in rows:
                if available(z):
                    choices.add(z)
                    break
        # Include the edges of previously occupied columns and both
        # neighboring chunks of the first legal row at each end.
        anchors = {edge for x,_ in points[i] for run in vertical.lines.get(x//16, ()) for edge in run}
        anchors.update(z//16+dx for z in choices for dx in (-1,0,1))
        for chunk in anchors:
            z = max(low, chunk*16)
            z += (start-z) % pitch
            for option in range(z,min(high+1,chunk*16+16),pitch):
                if available(option):
                    choices.add(option)
                    break

        def rank(z):
            # Favor coalescing the two long branches. The actual XZ union
            # (including crossings in both planes) decides acceptance.
            extra = sum(vertical.extra(x//16, min(y,z)//16, max(y,z)//16) for x,y in points[i])
            return 2*extra + horizontal.extra(z//16, a//16, b//16), abs(z-start), z
        new = min(choices,key=rank)
        insort(tracks[new], (a,b))
        record(points[i],a,b,new)
        result[i] = new
    return tuple(result)


def _busy_columns(points, original, fixed, pitch, prior, *, signal_order=False):
    """Route the long leg through the end with the most nearby contacts.

    Release movable pairs together, so a whole group can change sides
    without temporarily colliding with its own previous X paths.
    """
    used = defaultdict(list)
    density = Counter(x//16 for arms in points for x,z in arms)
    pairs = []
    for i,(arms,z) in enumerate(zip(points,original,strict=True)):
        xs,ends = zip(*arms)
        left,right = min(xs),max(xs)
        if i in fixed or len(ends)!=2 or not min(ends)+12 <= z <= max(ends)-12:
            insort(used[z],(left,right))
            continue
        (north,a),(south,b) = sorted(arms,key=lambda p:p[1])
        pairs.append((a-b,left,i,right,a,b,density[north//16]>=density[south//16]))
    output = list(original)
    # On an interleaved bank the physical left ends and the logical
    # bus order disagree. Try both, keeping long pairs first either way.
    order = (lambda p:(p[0],p[2])) if signal_order else None
    for _,left,i,right,a,b,near_south in sorted(pairs,key=order):
        low,high = a+12,b-12
        low += (original[i]-low)%pitch
        high -= (high-original[i])%pitch
        limit = _ticks((a,b),prior[i])
        rows = range(high,low-1,-pitch) if near_south else range(low,high+1,pitch)
        for z in rows:
            intervals = used.get(z,())
            k = bisect_left(intervals,(left,))
            if ((k and intervals[k-1][1]+4 > left) or
                    (k < len(intervals) and right+4 > intervals[k][0]) or _ticks((a,b),z) > limit):
                continue
            insort(used[z],(left,right))
            output[i] = z
            break
        else:
            # The old assignment was feasible. Never strand a short link
            # in order to make a long link look better.
            return tuple(original)
    return tuple(output)


def bundled_rows(points, original, fixed, *, pitch, prior):
    """Compare the occupied union of all candidates without expanding wires."""
    from ..placement_footprint import ChunkFootprint

    def cost(rows):
        union = ChunkFootprint()
        for ends,z in zip(points,rows,strict=True):
            xs = []
            for x,start in ends:
                union.vertical(x,start,z)
                xs.append(x)
            union.horizontal(z,min(xs),max(xs))
        return sum(mask.bit_count() for mask in union.regions.values())
    candidates = dict.fromkeys((
        tuple(original),
        _slide_bends(points,original,fixed,pitch=pitch,prior=prior),
        _busy_columns(points,original,fixed,pitch,prior),
        _busy_columns(points,original,fixed,pitch,prior,signal_order=True),
        _slide_bends(points,original,fixed,pitch=pitch,prior=prior,by_face=True),
    ))
    if len(candidates) == 1:
        return tuple(original)
    return min(candidates, key=cost)
