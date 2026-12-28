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


def _busy_columns(points, original, fixed, pitch, prior, *, signal_order=False, widest_first=False):
    """Assign paired branches together without moving a single protected tap.

    The first two passes put the longest leg on the denser side. The
    width-first alternative reserves long horizontal buses before shorter
    crossovers. It checks both directions and uses the additional occupied
    rows and columns as a local cost. Only the complete wire union decides
    whether these assignments beat the existing arrangement.
    """
    used = defaultdict(list)
    density = Counter(x//16 for arms in points for x,z in arms)
    horizontal, vertical = _Runs(), _Runs()

    def occupy(i, left, right, row):
        insort(used[row], (left, right))
        if widest_first:
            horizontal.cover(row//16, left//16, right//16)
            for x, y in points[i]:
                vertical.cover(x//16, min(y,row)//16, max(y,row)//16)

    pairs = []
    for i,(arms,z) in enumerate(zip(points,original,strict=True)):
        xs,ends = zip(*arms)
        left,right = min(xs),max(xs)
        if i in fixed or len(ends)!=2 or not min(ends)+12 <= z <= max(ends)-12:
            occupy(i, left, right, z)
            continue
        (north,a),(south,b) = sorted(arms,key=lambda p:p[1])
        u, v = north//16, south//16
        key = (left-right, -max(density[u], density[v])) if widest_first else (a-b, i if signal_order else left)
        pairs.append((key, i, left, right, a, b, u, v))
    output = list(original)
    for _, i, left, right, a, b, u, v in sorted(pairs):
        low,high = a+12,b-12
        low += (original[i]-low)%pitch
        high -= (high-original[i])%pitch
        limit = _ticks((a,b),prior[i])
        northward = range(high,low-1,-pitch), density[u]
        southward = range(low,high+1,pitch), density[v]
        if widest_first:
            choices = (northward, southward)
        else:
            choices = (northward if density[u] >= density[v] else southward,)
        best = None
        for rows, load in choices:
            for z in rows:
                intervals = used.get(z,())
                k = bisect_left(intervals,(left,))
                if ((k and intervals[k-1][1]+4 > left) or
                        (k < len(intervals) and right+4 > intervals[k][0]) or _ticks((a,b),z) > limit):
                    continue
                extra = 0
                if widest_first:
                    extra = (vertical.extra(u, a//16, z//16) + vertical.extra(v, z//16, b//16)
                             + horizontal.extra(z//16, left//16, right//16))
                trial = extra, -load, z
                if best is None or trial < best:
                    best = trial
                break
        if best is None:
            # Never strand a short link to make a long one look better.
            return tuple(original)
        output[i] = best[2]
        occupy(i, left, right, best[2])
    return tuple(output)


def _refine_bends(points, rows, fixed, pitch, prior):
    """Revisit pairs after placing the complete bus, including later neighbors.

    For each bend, temporarily remove just its own copies of the three
    runs. A branch already covered by a different wire is now free in the
    projection, even if that other wire was routed last. Keep the original
    exit directions and compare the final union, including crossings.
    """
    used = defaultdict(list)
    vertical, horizontal = defaultdict(dict), defaultdict(dict)

    def occupy(i, left, right, row):
        insort(used[row], (left, right))
        horizontal[row//16][i] = (left//16, right//16)
        for lane, (x, z) in enumerate(points[i]):
            vertical[x//16][i,lane] = (min(row,z)//16, max(row,z)//16)

    pairs = []
    for i, (ends, row) in enumerate(zip(points, rows, strict=True)):
        xs, zs = zip(*ends)
        left, right = min(xs), max(xs)
        occupy(i, left, right, row)
        if i in fixed or len(zs)!=2 or not min(zs)+12 <= row <= max(zs)-12:
            continue
        (x, north), (y, south) = sorted(ends, key=lambda point:point[1])
        if x//16 != y//16:
            pairs.append((left-right, north-south, i, left, right, x//16, north, y//16, south))

    result = list(rows)
    # A late move may make a corridor available to an earlier wire.
    # Two bounded passes avoid iterating to a local minimum indefinitely.
    pairs.sort()
    for _ in range(2):
        changed = False
        for _, _, i, left, right, u, north, v, south in pairs:
            start = result[i]
            low = north+12+(start-north-12)%pitch
            high = south-12-(south-12-start)%pitch
            limit = min(_ticks((north,south), prior[i]), _ticks((north,south), start))
            used[start].remove((left,right))
            del horizontal[start//16][i]
            for lane, (x, _) in enumerate(points[i]):
                del vertical[x//16][i,lane]
            other = _Runs()
            for column in (u,v):
                for a,b in vertical[column].values():
                    other.cover(column,a,b)

            def available(row):
                line = used.get(row, ())
                k = bisect_left(line, (left,))
                return ((not k or line[k-1][1]+4 <= left) and
                        (k == len(line) or right+4 <= line[k][0]) and
                        _ticks((north,south), row) <= limit)

            choices = {start}
            for scan in (range(low,high+1,pitch), range(high,low-1,-pitch)):
                for row in scan:
                    if available(row):
                        choices.add(row)
                        break
            # The cost of a leg changes where another column run ends.
            anchors = {z for x in (u,v) for run in other.lines[x] for z in run}
            anchors.update(z//16 for z in choices)
            for block in {z+d for z in anchors for d in (-1,0,1)}:
                base = max(low,16*block)
                for row in range(base+(start-base)%pitch, min(high+1,16*block+16), pitch):
                    if available(row):
                        choices.add(row)
                        break

            def cost(row):
                h = row//16
                spans = _Runs()
                for a,b in horizontal.get(h,{}).values():
                    spans.cover(h,a,b)
                extra = (other.extra(u,north//16,h) + other.extra(v,h,south//16)
                         + spans.extra(h,left//16,right//16))
                return extra, abs(row-start), row

            best = min(choices, key=cost)
            occupy(i, left, right, best)
            result[i] = best
            changed |= best != start
        if not changed:
            break
    return tuple(result)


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
        _busy_columns(points,original,fixed,pitch,prior,widest_first=True),
        _slide_bends(points,original,fixed,pitch=pitch,prior=prior,by_face=True),
    ))
    if len(candidates) == 1:
        return tuple(original)
    ranked = {rows:cost(rows) for rows in candidates}
    winner = min(ranked, key=ranked.get)
    refined = _refine_bends(points, winner, fixed, pitch, prior)
    if refined != winner and cost(refined) < ranked[winner]:
        return refined
    return winner
