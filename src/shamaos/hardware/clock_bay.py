"""Reuse the upper part of a tall controller without moving any clock state.

All offsets start at the minimum corner of the clock. Each chamber extends
to its top and south faces. On the east there is an extra space north of the
stack body for turning its address/data inputs. A through-wire and a rising stair cross
that space. The routing contract keeps their occupied bands at every Y.
"""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
import json
import lzma

from ..model import Box, Vec3
from .contours import padded


def opening(box, *, east=False, approach=False):
    x0, x1 = (2534,3504) if east else (156,902)
    start = (447 if approach else 537) if east else 200
    return Box(box.min.offset(x0,222,start),Vec3(box.min.x+x1,box.max.y,box.max.z))


def protected_boxes(box, *, east=False, approach=False):
    """Keep the entire back wall, both sides and the floor under the opening."""
    a,b = box.min,box.max
    free = opening(box,east=east,approach=approach)
    z = free.min.z
    return (Box(a,Vec3(b.x,b.y,z-1)),
             Box(Vec3(a.x,a.y,z),Vec3(free.min.x-1,b.y,b.z)),
             Box(Vec3(free.max.x+1,a.y,z),b),
             Box(Vec3(free.min.x,a.y,z),Vec3(free.max.x,free.min.y-1,b.z)))


def _north_access(box):
    """Expose only the verified recess used by the stack address contacts."""
    wall,*rest = protected_boxes(box)
    a,b = wall.min,wall.max
    return (Box(a,Vec3(b.x,b.y,a.z+127)),
            Box(a.offset(dz=128),Vec3(a.x+284,b.y,b.z)),
            Box(a.offset(903,0,128),b),
            Box(a.offset(285,0,128),a.offset(902,221,199)),
            *rest)


def _inside(p,box):
    return (box.min.x<=p.x<=box.max.x and box.min.y<=p.y<=box.max.y and box.min.z<=p.z<=box.max.z)


@lru_cache(maxsize=2)
def _check_packed(controller,counter,east):
    """Scan both immutable templates once, including supports and turns."""
    from . import clock_control as clock, raw_counter as raw, speed_selector

    raised = sha256(controller).hexdigest()==clock.RAISED_SHA
    shorter = raised or sha256(controller).hexdigest()==clock.RETURN_SHA
    if shorter and (east or not raised and sha256(counter).hexdigest() not in (raw.TALL_58_SHA,raw.TALL_56_SHA)):
        raise ValueError("the return clock has only a west stack bay")
    east_x = 7194-raw.RAISED_SHIFT if raised else 7194
    bounds = Box(Vec3(3275,-60,3717),Vec3(east_x,281,5533 if shorter else 5886))
    guard = padded(opening(bounds,east=east))
    # A wire-only recess behind the existing upper opening. The west
    # edge retains the full height of the timing lines at X+281.
    recess = padded(Box(bounds.min.offset(285,222,128),bounds.min.offset(902,341,199)))
    lo,hi = guard.min,guard.max
    extra = opening(bounds,east=east,approach=True)
    rails = {}
    for blob,source in ((controller,clock),(counter,raw)):
        allowed = ((raw.TALL_SHA,raw.TALL_58_SHA,raw.TALL_56_SHA) if source is raw
                   else (clock.RETURN_SHA if shorter else clock.TALL_SHA,))
        if raised:
            allowed = (raw.RAISED_SHA,) if source is raw else (clock.RAISED_SHA,)
        if sha256(blob).hexdigest() not in allowed:
            raise ValueError("stack bay requires both pinned tall clock templates")
        head,records = lzma.decompress(blob).split(b"\n",1)
        if len(records)!=json.loads(head)["assigned"]*source.RECORD.size:
            raise ValueError("truncated clock in stack bay check")
        for x,y,z,_ in source.RECORD.iter_unpack(records):
            if (shorter and recess.min.z<=z<=recess.max.z and y>=recess.min.y
                    and _inside(Vec3(x,y,z),recess)):
                raise ValueError("clock return intrudes into the north stack approach")
            if lo.x<=x<=hi.x and lo.y<=y<=hi.y and lo.z<=z<=hi.z:
                raise ValueError("clock block enters the protected stack bay")
            if east and extra.min.x<=x<=extra.max.x and y>=extra.min.y and extra.min.z<=z<lo.z:
                # Include every support and every turn of the inclined
                # feed. Merge only within a single X line at the same Y,Z.
                west,right = rails.get((y,z),(x,x))
                rails[y,z] = min(x,west),max(x,right)
    if any(_inside(p,guard) for p,_ in speed_selector.states()):
        raise ValueError("selector enters the stack bay")
    if east and (len(rails)!=28 or any(z!=4251 for y,z in rails)):
        raise ValueError("unexpected stack approach to the elevated counter")
    return bounds,tuple((x,y,z,right) for (y,z),(x,right) in sorted(rails.items()))


def check_bay(control):
    """Reject an incompatible pose or any child using the proposed opening."""
    from .clock_control import CHILD_TOPS

    parts = dict(control.children)
    if (not control.tall_clock or control.narrow_clock or not control.compact_clock
            or not control.folded or parts.keys()!=CHILD_TOPS.keys()):
        raise ValueError("only the complete tall controller has a stack bay")
    counter = parts.pop("u_raw_counter")
    bounds, rails = _check_packed(control.layout,counter.layout,control.east_stack_bay)
    box = control.bounds
    if (box.min!=control.point((3275,-60,3717)) or box.size!=bounds.size
            or counter.translation!=control.translation or counter.bounds.min!=box.min):
        raise ValueError("clock frame differs from its stack bay calibration")
    margin = padded(opening(box,east=control.east_stack_bay))
    if any(child.bounds.intersects(margin) for child in parts.values()):
        raise ValueError("clock child enters the protected stack bay")
    return tuple(Box(control.point((x,y,z)),control.point((last,y,z))) for x,y,z,last in rails)


def counter_interface(counter, interface, *, east, rails, return_clock=False):
    """Split only the primary obstacle and rebind the affected terminal owners."""
    from .clock_height import counter_boxes

    primary = counter_boxes(counter)[0]
    if interface.obstacle_bounds[0]!=primary:
        raise ValueError("missing primary clock reservation")
    regions = _north_access(primary) if return_clock else protected_boxes(primary,east=east,approach=True)
    owners = dict(interface.endpoint_bounds)
    for p,owner in owners.items():
        if owner==primary:
            choices = [box for box in regions if p.z==box.max.z and _inside(p,box)]
            if len(choices)!=1:
                raise ValueError("stack bay changed a clock contact")
            owners[p] = choices[0]
    return replace(interface,endpoint_bounds=owners,
                   obstacle_bounds=(*regions,*rails,*interface.obstacle_bounds[1:]))
