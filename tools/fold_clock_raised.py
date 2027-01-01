"""Fold the back halves of the repeated counter rows over their own gates.

Read the exact 56-tick return assembly. Preserve gate state, original clock
and data interfaces, delay stages and supports. The changed orientation is
recorded per gate because part of each row now runs in the other direction.
The separate route walk and native fixtures validate this conversion.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from hashlib import sha256
from itertools import accumulate
import json
import lzma
from pathlib import Path

from shamaos.hardware import raw_counter as raw, clock_control as clock
from shamaos.hardware.logic import _pose_block
from shamaos.hardware.memory import DUST, SUPPORT, repeater
from shamaos.hardware.routing import _wire_for_point
from shamaos.model import BlockState, Vec3

if __package__:
    from .fold_clock_height import check_path, _ramp
    from .fold_counter_levels import _intervals
else:
    from fold_clock_height import check_path, _ramp
    from fold_counter_levels import _intervals


@dataclass(frozen=True)
class Fold:
    # x and y locate a row in its current frame. The last column of
    # each half faces its own stair. The seven turns are listed in Z order.
    x: int
    y: int
    sign: int
    width: int
    cut: int
    x_sum: int
    rise: int
    side: int
    turns: tuple[tuple[int,int],...]

    def contains(self,x):
        return 0<=(x-self.x)*self.sign<self.width

    def locate(self,x,y,z,trim):
        return (self.x+self.sign*x-(trim if self.sign<0 else 0),self.y+y,3717+z)


def _flat_run(blocks,x,y,z):
    def clear(i):
        state = blocks.get((i,y,z))
        if state!=DUST and not (state and state.name=="minecraft:repeater"
                               and dict(state.properties)["facing"] in ("east","west")):
            return False
        return all(blocks.get((i,y+h,z+t)) in (None,SUPPORT) for h in (-1,0,1) for t in (-1,1))
    if not clear(x):
        raise ValueError("counter fold crosses a branch or an unexpected stage")
    a = b = x
    while clear(a-1):
        a -= 1
    while clear(b+1):
        b += 1
    return a,b


def _turn(fold,wire,apex,split):
    """Put a two-block shoulder in an existing gap between delay stages."""
    (a,y,z),_ = wire[0]
    x_end = fold.x_sum-wire[-1][0][0]
    hot = [i for i,(_,s) in enumerate(wire) if s!=DUST]
    if not 0<split<len(hot) or min(j-i for i,j in zip(hot,hot[1:]))<2:
        raise ValueError("expected uncoupled controller stages")
    left = apex-a-hot[0]-1
    right = apex-x_end-(len(wire)-1-hot[-1])-1
    first = _intervals(hot[:split],left)
    last = _intervals(hot[split:],right)
    # Keep both edges of each repeater level. Concentrate the climb at
    # the turn so that neighboring straight conductors remain isolated.
    stages = list(accumulate(first+[4]+last,initial=hot[0]))
    available = [i for p,q in zip(stages,stages[1:]) for i in range(p+2,q)]
    center = sum(i<=apex-a+1 for i in available)
    start = max(0,min(center-fold.rise//2,len(available)-fold.rise))
    active = set(available[start:start+fold.rise])
    if len(active)!=fold.rise or abs(fold.side)!=2:
        raise ValueError("insufficient dust to climb across the return")
    axis = ([(x,z) for x in range(a,apex)]
            +[(apex,z),(apex,z+fold.side//2),(apex,z+fold.side)]
            +[(x,z+fold.side) for x in range(apex-1,x_end-1,-1)])
    heights = accumulate((int(i in active) for i in range(1,len(axis))),initial=y)
    points = [Vec3(x,h,row) for (x,row),h in zip(axis,heights,strict=True)]
    states = [_wire_for_point(points,i) for i in range(len(points))]
    for index,source in zip(stages,hot,strict=True):
        diode = wire[source][1]
        states[index] = diode if points[index].z==z else _pose_block(diode,True,0)
    new = [((p.x,p.y,p.z),state) for p,state in zip(points,states,strict=True)]
    check_path(wire,new,1,-1,dict(wire[hot[0]][1].properties)["facing"]=="west")
    return new


def _digit(blocks,fold,observe):
    lanes = [(y,z) for (x,y,z),state in blocks.items() if x==fold.cut and state!=SUPPORT]
    if sorted(lanes)!=[(19,z) for z in (36,40,44,48,52,56)]+[(61,60)]:
        raise ValueError("expected seven isolated horizontal lanes")
    runs = [_flat_run(blocks,fold.cut,y,z) for y,z in lanes]
    result = {}

    def put(p,state):
        if p in result:
            raise ValueError("internal digit collision")
        result[p] = state

    for (y,z),(a,b),(apex,split) in zip(lanes,runs,fold.turns,strict=True):
        wire = []
        for x in range(a,b+1):
            if blocks.pop((x,y-1,z))!=SUPPORT:
                raise ValueError("missing gate lead support")
            wire.append(((x,y,z),blocks.pop((x,y,z))))
        path = _turn(fold,wire,apex,split)
        if observe:
            observe("turn",wire,path)
        for (x,h,t),state in path:
            put((x,h,t),state)
            put((x,h-1,t),SUPPORT)
    flip = {s:_pose_block(s,True,0) for s in set(blocks.values())}
    for (x,y,z),state in blocks.items():
        if x>=fold.cut:
            put((fold.x_sum-x,y+fold.rise,z+fold.side),flip[state])
        else:
            put((x,y,z),state)
    return result


MIDDLE = (
    Fold(5782,-60,-1,1219,870,1740,22,2,
         ((651, 35), (865, 1), (853, 10), (661, 41), (867, 1), (857, 4), (601, 100))),
    Fold(4589,8,1,1219,849,1700,19,2,
         ((641, 39), (847, 1), (833, 10), (650, 40), (852, 2), (837, 4), (599, 100))),
    Fold(5661,72,-1,1189,848,1696,18,2,
         ((638, 39), (846, 1), (830, 10), (647, 40), (848, 1), (834, 4), (596, 100))),
    Fold(4509,136,1,1189,848,1698,21,-2,
         ((641, 39), (846, 1), (835, 9), (650, 39), (852, 2), (836, 4), (601, 99))),
    Fold(5701,200,-1,1189,848,1696,17,2,
         ((638, 39), (846, 1), (830, 10), (647, 40), (848, 1), (834, 4), (596, 100))),
)


EAST = (
    Fold(6777,-60,-1,1219,868,1738,17,2,
         ((648, 36), (865, 1), (851, 10), (657, 36), (869, 2), (859, 6), (599, 100))),
    Fold(5485,8,1,1189,848,1698,19,2,
         ((640, 39), (846, 1), (832, 10), (649, 40), (851, 2), (836, 4), (598, 100))),
    Fold(6556,72,-1,1189,848,1696,18,2,
         ((638, 39), (846, 1), (830, 10), (647, 40), (848, 1), (834, 4), (596, 100))),
    Fold(5404,136,1,1189,848,1698,21,-2,
         ((641, 39), (846, 1), (835, 9), (650, 39), (852, 2), (836, 4), (601, 99))),
    Fold(6596,200,-1,1189,848,1696,17,2,
         ((638, 39), (846, 1), (830, 10), (647, 40), (848, 1), (834, 4), (596, 100))),
)


class _Inventory:
    """Record each position exactly once, including all supports."""

    def __init__(self,palette):
        self.codes = {state:i for i,state in enumerate(palette)}
        self.occupied = {}
        self.data = bytearray()

    def add(self,x,y,z,state):
        if not 3275<=x<=7194 or not -60<=y<=281 or not 3717<=z<=5533:
            raise ValueError("clock row moved out of the original limits")
        occupied = self.occupied.get((y,z),0)
        mask = 1<<(x-3275)
        if occupied&mask:
            raise ValueError(f"clock row overlaps a block at {(x,y,z)}")
        self.occupied[y,z] = occupied|mask
        code = self.codes.setdefault(state,len(self.codes))
        self.data.extend(raw.RECORD.pack(x,y,z,code))

    def extend(self,path):
        for (x,y,z),state in path:
            self.add(x,y-1,z,SUPPORT)
            self.add(x,y,z,state)

    def finish(self,head,cut,previous,root,**extra):
        head["max"][0] -= cut
        head["assigned"] = len(self.data)//raw.RECORD.size
        head["palette"] = [dict(name=s.name,properties=dict(s.properties)) for s in self.codes]
        head["raised_rows"] = dict(original_sha=root,trim=raw.RAISED_SHIFT,
                                    saved=previous-head["assigned"],**extra)
        return self.data


def _rail(row,trim):
    """Compress the interior dust only, retaining the two end runs verbatim."""
    hot = [i for i,(_,s) in enumerate(row) if s.name!=DUST.name]
    first,last = hot[0],hot[-1]
    x,y,z = row[first][0]
    gaps = _intervals(hot,last-first-trim)
    heights = _ramp(y,gaps,row[last][0][1]-y)
    points = [Vec3(x+i,h,z) for i,h in enumerate(heights)]
    states = [_wire_for_point(points,i) for i in range(len(points))]
    for idx,source in zip(accumulate(gaps,initial=0),hot,strict=True):
        states[idx] = row[source][1]
    path = (row[:first]+[((p.x,p.y,p.z),s) for p,s in zip(points,states,strict=True)]
            +[((x-trim,y,z),b) for (x,y,z),b in row[last+1:]])
    check_path(row,path,1,1,dict(row[first][1].properties)["facing"]=="west")
    return path


def _reply(row,trim):
    """Fold a solid four-tick chain through a clear part of its own floor.

    Four new dust corners connect the straight runs. The number and
    settings of all diodes are unchanged. Check the physical pulse and
    the complete return time separately in the native controller replay.
    """
    (first,y,z),state = row[0]
    end = row[-1][0][0]-trim
    if state!=repeater("west",delay=4) or any(v!=state for _,v in row):
        raise ValueError("unexpected reset reply delay line")
    a,b = first+20,end-20
    depth = (trim+4)//2
    result = [((x,y,z),state) for x in range(first,a)]
    result.append(((a,y,z),DUST))
    result.extend(((a,y,z-i),repeater("south",delay=4)) for i in range(1,depth))
    result.append(((a,y,z-depth),DUST))
    result.extend(((x,y,z-depth),state) for x in range(a+1,b))
    result.append(((b,y,z-depth),DUST))
    result.extend(((b,y,z-depth+i),repeater("north",delay=4)) for i in range(1,depth))
    result.append(((b,y,z),DUST))
    result.extend(((x,y,z),state) for x in range(b+1,end+1))
    if sum(s!=DUST for _,s in result)!=len(row):
        raise ValueError("unmatched acknowledgment delay")
    return result


def _palette(head):
    return [BlockState.of(s["name"],**s["properties"]) for s in head["palette"]]


def _pack_rows(head,records,folds,start,end,trim,observe):
    palette = _palette(head)
    mirror = {state:_pose_block(state,True,0) for state in palette}
    out = _Inventory(palette)
    layers = {y:f for f in folds for y in range(f.y,f.y+62)}
    groups = {f:{} for f in folds}
    spans = {}

    def position(x,y,z):
        if z>=4618:  # Independent upper digit and its three west approaches.
            return [x,y,z]
        row = layers.get(y) if z<3980 else None
        edge = row.x+row.sign*row.cut if row else end
        return [x-trim if x>edge else x,y,z]

    flips = set(head.get("raised_rows",{}).get("role_flips",()))
    for name,(x,y,z) in head["logical_cell_origins"].items():
        row = layers.get(y)
        if z<3980 and row and row.contains(x):
            local = (x-row.x)*row.sign
            if local>=row.cut:
                flips.add(name)
                local = row.x_sum-local
                y,z = y+row.rise,z+row.side
            point = list(row.locate(local,y-row.y,z-3717,trim))
        else:
            point = position(x,y,z)
        head["logical_cell_origins"][name] = point
    for key in ("source","source_tag","binary"):
        head[key] = {k:position(*p) for k,p in head[key].items()}
    for cell in head["auxiliary"]:
        cell["origin"] = position(*cell["origin"])

    for x,y,z,k in raw.RECORD.iter_unpack(records):
        state = palette[k]
        row = layers.get(y)
        if z<3980 and row and row.contains(x):
            local = (x-row.x)*row.sign
            groups[row][local,y-row.y,z-3717] = mirror[state] if row.sign<0 else state
        elif 3980<=z<=4617 and start<=x<=end:
            spans[x,y,z] = state
        else:
            out.add(*position(x,y,z),state)
    for row,blocks in groups.items():
        for (x,y,z),state in _digit(blocks,row,observe).items():
            out.add(*row.locate(x,y,z,trim),mirror[state] if row.sign<0 else state)

    rails = []
    for z in (4141,4161,4251,4600):
        lines = [[] for _ in range(2 if z==4600 else 5)]
        for x in range(start,end+1):
            ys = [y for y in range(-59,202)
                  if (x,y,z) in spans and spans[x,y,z]!=SUPPORT]
            for line,y in zip(lines,ys,strict=True):
                if spans.pop((x,y-1,z))!=SUPPORT:
                    raise ValueError("broken digit rail support")
                line.append(((x,y,z),spans.pop((x,y,z))))
        rails.extend(lines)
    # Preserve the first pass's native tier-major order. In the second
    # pass the two rising feeds cross several tiers and use Z order.
    if folds is MIDDLE:
        rails.sort(key=lambda line:(line[0][0][2]==4600,line[0][0][1],line[0][0][2]))
    for line in rails:
        reply = line[0][0][2]==4600
        route = _reply(line,trim) if reply else _rail(line,trim)
        if observe:
            observe("reply" if reply else "rail",line,route)
        out.extend(route)
    if spans:
        raise ValueError("unaccounted circuit in digit seam")
    return out.finish(head,trim,raw.TALL_LITERAL_BLOCKS,raw.TALL_56_SHA,role_flips=sorted(flips))


def _wrapper(head,records,counter,observe):
    palette = _palette(head)
    out = _Inventory(palette)
    rails = (5064,5072,5088,5096,5104,5112,5120)
    cut = {}
    trim = raw.RAISED_SHIFT

    def move(p):
        x,y,z = p
        return [x-trim if x>6540 else x,y,z]

    for x,y,z,k in clock.RECORD.iter_unpack(records):
        if 5600<=x<=6540 and y in (145,146) and z in rails:
            cut[x,y,z] = palette[k]
        else:
            out.add(*move((x,y,z)),palette[k])
    for z in rails:
        line = []
        for x in range(5600,6541):
            if cut.pop((x,145,z))!=SUPPORT:
                raise ValueError("missing shifted controller rail support")
            line.append(((x,146,z),cut.pop((x,146,z))))
        route = _rail(line,trim)
        if observe:
            observe("wrapper",line,route)
        out.extend(route)
    if cut:
        raise ValueError("unknown controller lead")
    head["inputs"] = {k:move(p) for k,p in head["inputs"].items()}
    head["outputs"]["time_counter"] = [counter["binary"][str(i)] for i in range(64)]
    for route in head["external_routes"].values():
        route["source"] = move(route["source"])
        route["sinks"] = [move(p) for p in route["sinks"]]
    for gate in head["wrapper_cells"].values():
        gate["origin"] = move(gate["origin"])
    return out.finish(head,trim,head["assigned"],clock.RETURN_SHA,rails=len(rails))


def _read(asset,digest):
    packed = asset.read_bytes()
    if sha256(packed).hexdigest()!=digest:
        raise ValueError("unexpected 56-tick clock source")
    data,records = lzma.decompress(packed).split(b"\n",1)
    header = json.loads(data)
    if len(records)!=header["assigned"]*raw.RECORD.size:
        raise ValueError("truncated clock source")
    return header,records


def _encode(head,records):
    return json.dumps(head,sort_keys=True,separators=(",",":")).encode()+b"\n"+records


def payloads(*,observe=None):
    """Return both uncompressed templates. Optionally expose each compared route."""
    head,records = _read(raw.TALL_56_TEMPLATE,raw.TALL_56_SHA)
    for rows,start,end in ((MIDDLE,4840,5410),(EAST,5680,6320)):
        records = _pack_rows(head,records,rows,start,end,294,observe)
    body,prior = _read(clock.RETURN_TEMPLATE,clock.RETURN_SHA)
    wiring = _wrapper(body,prior,head,observe)
    return _encode(head,records),_encode(body,wiring)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,help="New directory for uninstalled candidates")
    args = parser.parse_args()
    if args.output:
        args.output.mkdir(parents=True,exist_ok=False)
    for content,owner in zip(payloads(),(raw,clock),strict=True):
        if args.output:
            data = lzma.compress(content,preset=3)
            (args.output/owner.RAISED_TEMPLATE.name).write_bytes(data)
        else:
            data = owner.RAISED_TEMPLATE.read_bytes()
            if sha256(data).hexdigest()!=owner.RAISED_SHA or lzma.decompress(data)!=content:
                raise ValueError("raised hardware differs from its generator")
        print(owner.RAISED_TEMPLATE.name,sha256(data).hexdigest())
