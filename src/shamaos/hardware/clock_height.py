"""Bind the tall clock to its fixed receiver, STEP and delay inventories."""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
import json
import lzma

from ..model import Box, BlockState, Vec3
from .logic import _pose_block
from .memory import DUST, SUPPORT, repeater
from .routing import _wire_for_point


def counter_boxes(counter):
    """Expose all three wires over the receiver and the final high digit."""
    def box(a,b):
        return Box(counter.point(a),counter.point(b))

    # The high tile and its three feeds occupy separate reserved volumes.
    # Lower taps must be able to climb past them in the shell's real planner.
    from .raw_counter import RAISED_SHIFT
    east = 7124-RAISED_SHIFT if getattr(counter,"raised_clock",False) else 7124
    boxes = [box((3275,-60,3717),(east,281,4617)),
             box((4380,164,4629),(5550,225,5533))]
    # The west-facing reset contact must climb between the long leads
    # and the high tile. Reserve each high span and its descending leg.
    for x,y,z in ((4180,267,5057),(4200,274,5077),(4220,281,5167)):
        boxes.append(box((x,y-1,4618),(x,y,z-1)))
        boxes.append(box((x,164,z),(4379,y,z)))
    return tuple(boxes)


def counter_faces(counter, points):
    boxes = counter_boxes(counter)
    owners = {}
    for p in points:
        matches = [b for b in boxes[:2] if p.z==b.max.z and b.min.y<=p.y<=b.max.y
                   and b.min.x<=p.x<=b.max.x]
        if len(matches)!=1 or p in owners:
            raise ValueError("misplaced or duplicate counter tap")
        owners[p] = matches[0]
    high = {p for p,b in owners.items() if b==boxes[1]}
    if len(owners)!=69 or high!=set(counter.output_ports["value"][60:]):
        raise ValueError("tall counter must expose both complete contact rows")
    return owners, boxes


def _signature(path, incoming):
    """Read every programmed stage, preserving directly coupled pairs."""
    points = [p for p,_ in path]
    stages = []
    delays = []
    directions = {(1,0):"east",(-1,0):"west",(0,1):"south",(0,-1):"north"}
    for i,(p,state) in enumerate(path):
        previous = points[i-1] if i else p.offset(dx=-incoming)
        following = points[i+1] if i+1<len(points) else p.offset(dx=1)
        delta = p.x-previous.x, p.z-previous.z
        if delta not in directions or abs(p.y-previous.y)>1:
            raise ValueError("broken controller crossover")
        if state.name==DUST.name:
            if state!=_wire_for_point(points,i):
                raise ValueError("incorrect rising wire arm")
            continue
        if p.y!=previous.y or p.y!=following.y or delta!=(following.x-p.x,following.z-p.z):
            raise ValueError("clock diode is on a corner or a step")
        delay = int(dict(state.properties).get("delay",0))
        if not 1<=delay<=4:
            raise ValueError("invalid controller delay")
        if state==repeater(directions[delta],delay=delay):
            delays.append(delay)
        elif state==repeater(directions[-delta[0],-delta[1]],delay=delay):
            delays.append(-delay)
        else:
            raise ValueError("unknown or perpendicular controller diode")
        stages.append(i)
    gaps = [b-a for a,b in zip(stages,stages[1:])]
    if not gaps or max(gaps)>14 or not (min(delays)>0 or max(delays)<0):
        raise ValueError("interrupted clock crossover")
    return stages[0],len(path)-1-stages[-1],delays,[g==1 for g in gaps]


@lru_cache(maxsize=1)
def check_tall_step(compact,tall):
    """Bind all seven new rails to the original source through the prior folds."""
    from . import clock_control as clock

    if sha256(compact).hexdigest()!=clock.COMPACT_SHA or sha256(tall).hexdigest()!=clock.TALL_SHA:
        raise ValueError("unknown tall clock source")
    reference = clock.check_compact_step(clock.FOLDED_TEMPLATE.read_bytes(),compact)

    def read(blob):
        head,records = lzma.decompress(blob).split(b"\n",1)
        header = json.loads(head)
        if header["assigned"]*clock.RECORD.size!=len(records):
            raise ValueError("truncated controller")
        states = [BlockState.of(row["name"],**row["properties"]) for row in header["palette"]]
        return header,states,clock.RECORD.iter_unpack(records)

    old,states,prior = read(compact)
    new,palette,next_rows = read(tall)
    if (new["overpass"]!=dict(axis=3500,source_sha256=clock.COMPACT_SHA,lanes=7)
            or any(old[k]!=new[k] for k in ("ticket_contract","step_native_geometry_sha256",
                                           "wrapper_map","source_maps","corridors","compaction"))):
        raise ValueError("changed STEP receiver identity")
    # Only isolated, flat, untapped lines may leave the original frame.
    lines = {}
    for x,y,z,k in prior:
        if 260<=x<3500:
            lines[x,y,z]=states[k]
            continue
        point = (7000-x if x<260 else x,y,z)
        state = _pose_block(states[k],True,0) if x<260 else states[k]
        entry = next(next_rows,None)
        if entry is None or entry[:3]!=point or palette[entry[3]]!=state:
            raise ValueError("controller changed outside its isolated leads")

    for z in (5616,5624,5632,5640,5648,5664,5672):
        src = []
        for x in range(260,3500):
            if lines.pop((x,73,z))!=SUPPORT:
                raise ValueError("unsupported source rail")
            src.append((Vec3(x,74,z),lines.pop((x,74,z))))
        dst = []
        for x,y,q,k in next_rows:
            if palette[k]!=SUPPORT:
                raise ValueError("controller crossover support missing")
            entry = next(next_rows,None)
            if entry is None or entry[:3]!=(x,y+1,q):
                raise ValueError("controller crossover conductor missing")
            dst.append((Vec3(x,y+1,q),palette[entry[3]]))
            if (x,y,q)==(3499,73,z):
                break
        if (not dst or dst[0][0]!=Vec3(6740,74,z) or dst[-1][0]!=Vec3(3499,74,z)
                or _signature(src,1)!=_signature(dst,-1)):
            raise ValueError("controller crossover changed a STEP pulse")
    if lines or next(next_rows,None) is not None:
        raise ValueError("unaccounted controller crossover")
    return reference
