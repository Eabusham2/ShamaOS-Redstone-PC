"""Reuse a private column after a high pin finds a direct partner."""
from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from collections import defaultdict


def _direction(delta):
    return 1 if delta>0 else -1


def outward_rows(points,columns,targets):
    """Choose one split per row so adjacent X leads point away from each other.

    An available landing gives a one-way path. An aligned receiver also
    avoids the return leg, so it counts twice when choosing the split.
    The left prefix turns west and the rest of the row turns east.
    """
    groups = defaultdict(list)
    for p in points:
        groups[p.z,p.y].append(p)
    headings = {}
    for row in groups.values():
        row.sort(key=lambda p:p.x)
        best = score = cut = 0
        for i,p in enumerate(row,1):
            score += _direction(columns[p]-p.x)
            if p in targets:
                score += 2*_direction(targets[p].branch_x-p.x)
            if score<best:
                best,cut = score,i
        for i,p in enumerate(row):
            headings[p] = -1 if i<cut else 1
    return headings


class SpareColumns:
    """Only taps whose replacements have already passed may be reassigned."""

    def __init__(self):
        self.free = []

    def choices(self,p,sign,current):
        # Each low contact tests at most two nearer landings and its
        # own column. Keep six blocks for the contact and the turn.
        if sign>0:
            start = bisect_left(self.free,p.x+6)
            options = self.free[start:start+2]
        else:
            stop = bisect_right(self.free,p.x-6)
            options = self.free[max(0,stop-2):stop][::-1]
        if abs(p.x-current)>=6:
            options.append(current)
        return sorted(options,key=lambda x:(sign*(x-p.x)<6,abs(x-p.x)))

    def commit(self,old,new):
        if new==old:
            return
        index = bisect_left(self.free,new)
        if index<len(self.free) and self.free[index]==new:
            self.free.pop(index)
        insort(self.free,old)
