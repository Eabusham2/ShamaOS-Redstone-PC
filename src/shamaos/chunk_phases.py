"""Exact X/Z occupancy for all 256 translations of a routed piece.

A bit at 16*dz+dx in each chunk says that a supported block or a wire
enters that chunk when translated by (dx,dz). Complete runs and overlapping
gates are unioned before counting. This is a placement hint only. Moving
a component on a board still requires complete rerouting and timing.
"""
from __future__ import annotations

from collections import Counter
from functools import lru_cache

from .model import Vec3
from .placement_footprint import ChunkFootprint


@lru_cache(maxsize=256)
def _row(low, high):
    return ((1 << (high-low+1))-1) << low


@lru_cache(maxsize=256)
def _column(low, high):
    return (((1 << (16*(high-low+1)))-1)//65535) << (16*low)


class Phases(ChunkFootprint):
    def __init__(self):
        super().__init__()
        self.hits = {}

    def _add(self, a,b,c,d):
        # A shifted interval [a+dx,b+dx] meets [16*x,16*x+15].
        for z in range(c//16,(d+15)//16+1):
            mask = _column(max(0,16*z-d),min(15,16*z+15-c))
            for x in range(a//16,(b+15)//16+1):
                rows = _row(max(0,16*x-b),min(15,16*x+15-a))
                key = (x,z)
                self.hits[key] = self.hits.get(key,0) | mask*rows

    def point(self,x,z):
        self._add(x,x,z,z)

    def horizontal(self,z,start,end):
        self._add(min(start,end),max(start,end),z,z)

    def vertical(self,x,start,end):
        self._add(x,x,min(start,end),max(start,end))

    def summary(self, bounds):
        """Return (occupied,width,depth) per offset in row-major order."""
        if not self.hits:
            raise ValueError("cannot align an empty circuit")
        counts = [0]*256
        for mask,count in Counter(self.hits.values()).items():
            while mask:
                single = mask & -mask
                counts[single.bit_length()-1] += count
                mask ^= single
        lo,hi = bounds.min,bounds.max
        x = [(hi.x+i)//16-(lo.x+i)//16+1 for i in range(16)]
        z = [(hi.z+i)//16-(lo.z+i)//16+1 for i in range(16)]
        return tuple((n,x[k%16],z[k//16]) for k,n in enumerate(counts))

    def footprint(self, offset):
        if offset.y or not (0<=offset.x<16 and 0<=offset.z<16):
            raise ValueError("expected one horizontal chunk phase")
        result = ChunkFootprint()
        bit = 1 << (16*offset.z + offset.x)
        for (x,z),mask in self.hits.items():
            if mask & bit:
                result.point(16*x,16*z)
        return result


def best_offset(summary, *, relative_to=Vec3(0,0,0), max_size=None):
    """Prefer low occupancy with no growth on either external axis."""
    def rank(k):
        used,w,d = summary[k]
        dx = (k%16-relative_to.x+8)%16-8
        dz = (k//16-relative_to.z+8)%16-8
        cost = abs(dx)+abs(dz)
        return used, w*d, cost, dx,dz
    base = 16*(relative_to.z%16)+relative_to.x%16
    if max_size is None:
        _,width,depth = summary[base]
    else:
        width,depth = max_size
    best = min((rank(k) for k,(_,w,d) in enumerate(summary) if w<=width and d<=depth),default=None)
    if best is None:
        return Vec3(0,0,0)
    return Vec3(best[3],0,best[4])


def profile_component(root):
    """Bound the temporary tile dictionary on large processor layouts.

    For a large component only the enclosing dimensions guide this trial.
    The connected comparison always measures the actual footprint again.
    """
    bounds = root.bounds
    if bounds.size.x*bounds.size.z <= 16384*256:
        sweep = Phases()
        sweep.add_cluster(root)
        return sweep.summary(bounds)
    a,b = bounds.min,bounds.max
    return tuple((0,(b.x+x)//16-(a.x+x)//16+1,(b.z+z)//16-(a.z+z)//16+1)
                 for z in range(16) for x in range(16))
