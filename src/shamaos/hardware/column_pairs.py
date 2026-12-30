"""Join facing single-receiver runs in their own common X column.

The two inclines meet on the unmodified upper plane and have a powered
flat on each side. They need no sideways trunk. Keep a strip ahead of
the other bus rows and check every branch, including fixed clocks.
"""
from __future__ import annotations


def contacts(nets):
    return tuple((net.source,net.sinks[0]) for net in nets if not net.wired_or and len(net.sinks)==1)


def partners(pairs, outlets, mobile, *, access, level, owners, first_z):
    """Keep both partners of a contact together during the placement sweep."""
    targets = {}
    for a,b in pairs:
        if b in mobile and a in outlets:
            a,b = b,a
        if a not in mobile or b not in outlets or access[b]!=("north",):
            continue
        if (access[a]==("south",) and a.z>=first_z and b.y==level-6 and b not in owners
                and a in owners and a.z==owners[a].max.z and a.y<level-6
                and abs(outlets[b].branch_x-a.x)>=6):
            targets[a] = outlets[b]
    return targets


def inventory(nets,escapes):
    """No columns are shared except by opposite ends of one direct signal."""
    used = set()
    pairs = {}
    for i,net in enumerate(nets):
        paths = [escapes[p] for p in (net.source,*net.sinks)]
        columns = {e.branch_x for e in paths}
        if not used.isdisjoint(columns):
            raise ValueError("independent signals share a branch column")
        used.update(columns)
        if len(columns)==len(paths):
            continue
        if len(paths)!=2 or net.wired_or:
            raise ValueError("only a point-to-point signal can share its column")
        near,far = sorted(paths,key=lambda e:e.escape_z)
        if ((near.branch_direction,far.branch_direction)!=(1,-1)
                or near.wall_lead_z is None or near.wall_lead_z>=near.escape_z
                or near.escape_z+36>far.escape_z):
            raise ValueError("invalid facing terminal pair")
        pairs[i] = near.escape_z+12,far.escape_z-12
    return pairs


def limits(spans,pairs,pitch):
    """Reserve a short front strip for the two opposing terminal inclines."""
    if not pairs:
        return spans
    top = min(cap for low,cap in pairs.values())
    if any(top-2*pitch < low for low,_ in pairs.values()):
        raise ValueError("paired column cannot reach its upper join")
    return [(a,b,top if i in pairs else min(cap,top-3*pitch),i) for a,b,cap,i in spans]


def check(rows,pairs):
    if any(not low<=rows[i]<=cap for i,(low,cap) in pairs.items()):
        raise ValueError("paired column would cross a terminal stair")
