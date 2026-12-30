"""Interleave different-width tiers, with south-facing pins on the same row."""
from __future__ import annotations

from collections import defaultdict
from itertools import combinations

from ..model import Vec3


def interleave(points, sizes, nets, *, side_gap, tier_gap, rise_offset):
    """Compact along X while preserving the order of every blocking pair.

    A child only inherits the width of its neighbor on the layers they
    share. Chains on other layers can end earlier or extend underneath.
    The forward sweep gives the minimum possible width for this ordering.
    Subsequent sweeps align actual pin escapes within that width.
    """
    order = sorted(points, key=lambda k: (points[k].x, points[k].y, k))
    before = defaultdict(list)
    after = defaultdict(list)
    for a,b in combinations(order,2):
        u,v = points[a], points[b]
        sa,sb = sizes[a], sizes[b]
        if (u.y+sa.y+tier_gap <= v.y or v.y+sb.y+tier_gap <= u.y or
                u.z+sa.z+side_gap <= v.z or v.z+sb.z+side_gap <= u.z):
            continue
        if u.x+sa.x+side_gap > v.x:
            # An already interleaved donor can use another isolation rule.
            return
        before[b].append(a)
        after[a].append(b)

    moves = {}
    def left(key):
        return max((moves[k]+sizes[k].x+side_gap for k in before[key]), default=0)
    for k in order:
        moves[k] = left(k)
    width = max(moves[k]+sizes[k].x for k in order)
    height = max(p.y+sizes[k].y for k,p in points.items())
    def current():
        return {k:Vec3(moves[k],p.y,p.z) for k,p in points.items()}

    initial = current()
    if initial != points:
        yield "nested", initial

    incident = defaultdict(list)
    for net in nets:
        # Use just the extreme pins per child on a fanout. Counting every
        # sibling pair would inflate a clock bus quadratically.
        spans = {}
        for k,dx,dy in net:
            rise = height-1+rise_offset-(points[k].y+dy)
            pos = dx+rise+2*((rise-1)//10)
            a,b = spans.get(k,(pos,pos))
            spans[k] = min(a,pos), max(b,pos)
        if len(spans)>1:
            for k in spans:
                incident[k].append(spans)
    for walk in (reversed(order), order):
        for k in walk:
            lo = left(k)
            hi = min((moves[j]-side_gap for j in after[k]), default=width)-sizes[k].x
            if lo >= hi:
                continue
            ends = []
            for net in incident[k]:
                a,b = net[k]
                ends.append(min(moves[j]+ab[0] for j,ab in net.items() if j!=k)-a)
                ends.append(max(moves[j]+ab[1] for j,ab in net.items() if j!=k)-b)
            if ends:
                ends.sort()
                mid = len(ends)//2
                target = max(ends[mid-1], min(ends[mid], moves[k]))
                moves[k] = max(lo, min(hi, target))
    aligned = current()
    if aligned != initial and aligned != points:
        yield "nested-pins", aligned
