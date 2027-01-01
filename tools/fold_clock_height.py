"""Fold the counter over the reset receiver and return seven clock leads.

All changes are relative to the same pinned flat, compact sources. Keep
the two receipt outputs and both independent runs of coupled delay diodes
at their full lengths. The last digit uses the air above the STEP island.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from hashlib import sha256
from itertools import accumulate
from pathlib import Path

from shamaos.hardware import raw_counter as raw, clock_control as clock
from shamaos.hardware.logic import _pose_block
from shamaos.hardware.memory import DUST, SUPPORT, repeater
from shamaos.hardware.routing import _wire_for_point
from shamaos.model import Vec3
if __package__:
    from . import fold_counter_levels as tiers
else:
    import fold_counter_levels as tiers


AXIS = 3500
FIRST, LAST = 260, AXIS
RAILS = (5616,5624,5632,5640,5648,5664,5672)
WEST_TURN = 3485
UPPER = 916
TOP = (267,274,281)


@dataclass(frozen=True)
class Slab:
    left: int
    right: int
    first: int
    sign: int
    rise: int
    shift: int = 0

    def x(self,x):
        return self.first + self.sign*(x-self.left)

    def point(self,p):
        x,y,z = p
        return [self.x(x),y+self.rise,z+self.shift]


# Three straight 285-block corridors shrink to 70, preserving both
# refresh positions and every directly coupled pair. Adjacent slabs
# at different heights use the previous 1,000 blocks to climb.
SLABS = (
    Slab(-124,1148,7124,-1,0),
    Slab(1433,2652,5782,-1,0),
    Slab(2937,4156,4493,-1,0),
    Slab(4441,5660,3300,1,68),
    Slab(5945,8306,4589,1,68),
    Slab(8324,11873,6850,-1,132),
    Slab(11891,15440,3320,1,196),
    Slab(15458,19007,6890,-1,260),
    Slab(19025,20196,4380,1,224,UPPER),
)


def _wire(points, positions, delays, forward=True):
    states = [_wire_for_point(points,i) for i in range(len(points))]
    for i,delay in zip(positions,delays,strict=True):
        a,b = (points[i-1],points[i]) if i else points[:2]
        step = 1 if forward else -1
        states[i] = repeater(tiers.SIGNAL[step*(b.x-a.x),step*(b.z-a.z)],delay=delay)
    return [((p.x,p.y,p.z),b) for p,b in zip(points,states,strict=True)]


def _indices(items):
    return [i for i,(_,s) in enumerate(items) if s.name!=DUST.name]


def _available(gaps):
    return sum(max(0,g-2) for g in gaps)


def _ramp(start, gaps, rise):
    """Remain level on both edges at every diode."""
    capacity = _available(gaps)
    if capacity < abs(rise):
        raise ValueError("insufficient dust edges for a clock ramp")
    y,used = [start],0
    for g in gaps:
        for step in range(1,g+1):
            used += 1 < step < g
            y.append(start + (rise*used//capacity if capacity else 0))
    return y


def _flat(a,b,z,old):
    lead,tail,delays = tiers.signature(old,1,1)
    start = a.x(a.right)
    width = (b.first-start)*a.sign
    gaps = tiers._intervals(_indices(old),width-1-lead-tail)
    points = [Vec3(start+a.sign*i,a.rise-59,z) for i in range(width)]
    return _wire(points,accumulate(gaps,initial=lead),delays)


def _last(a,b,z,old):
    """Climb over the south taps, then descend beside the final digit."""
    lead,tail,delays = tiers.signature(old,1,1)
    hot = _indices(old)
    lane = tiers.LANES.index(z)
    start = a.x(a.right-tiers.EXTENSION)
    corner = (4180,4200,4220)[lane]
    span,back = start-corner,b.first-1-corner
    roof = TOP[lane]
    rise,drop = roof-a.rise+59,roof-b.rise+59
    free = [i for i,j in enumerate(hot[:-1]) if hot[i+1]-j>1]
    options = []
    for i in free:
        for j in reversed(free):
            if j<=i+1:
                break
            try:
                up = tiers._intervals(hot[:i+1],span-lead-1)
                cross = tiers._intervals(hot[i+1:j+1],b.shift-2)
                down = tiers._intervals(hot[j+1:],back-1-tail)
            except ValueError:
                continue
            if _available(up)>=rise and _available(down)>=drop:
                options.append((max(up+cross+down),i,-j,up,cross,down))
    if not options:
        raise ValueError(f"insufficient room for the last digit on lane {z}")
    _,_,_,up,cross,down = min(options)
    heights = ([a.rise-59]*lead + _ramp(a.rise-59,up,rise) + [roof]
               + [roof]*(b.shift-1) + [roof] + _ramp(roof,down,-drop) + [b.rise-59]*tail)
    coords = ([(start-j,z) for j in range(span+1)]
              + [(corner,z+j) for j in range(1,b.shift+1)]
              + [(corner+j,z+b.shift) for j in range(1,back+1)])
    points = [Vec3(x,y,q) for (x,q),y in zip(coords,heights,strict=True)]
    return _wire(points,accumulate(up+[2]+cross+[2]+down,initial=lead),delays)


def _lanes(a,b,section):
    if a.right>=7117:
        yield from tiers._original_lanes(section,a.right)
        return
    extension = tiers.EXTENSION if a.rise!=b.rise else 0
    for z in tiers.LANES:
        old = []
        for x in range(a.right-extension,b.left):
            if section.pop((x,-60,z))!=SUPPORT:
                raise ValueError("lost early counter lane support")
            p = (x,-59,z)
            old.append((p,section.pop(p)))
        yield z,old
    if section:
        raise ValueError("unexpected early counter lane tap")


def _ids(palette):
    ids = {b:i for i,b in enumerate(palette)}
    mirror = [ids.setdefault(_pose_block(b,True,0),len(ids)) for b in palette]
    return ids,mirror


def _append(result,ids,path):
    for (x,y,z),state in path:
        result.extend(raw.RECORD.pack(x,y-1,z,ids[SUPPORT]))
        result.extend(raw.RECORD.pack(x,y,z,ids.setdefault(state,len(ids))))


def _palette(ids):
    return [dict(name=s.name,properties=dict(s.properties)) for s in ids]


def _pack_raw():
    h,palette,records = tiers._read(raw.COMPACT_TEMPLATE,raw.COMPACT_SHA)
    ids,mirror = _ids(palette)
    at = {x:a for a in SLABS for x in range(a.left,a.right)}
    reflected = sorted({k.partition(".")[0] for k,p in h["logical_cell_origins"].items()
                        if at[p[0]].sign<0})
    for key in ("source","source_tag","logical_cell_origins","binary"):
        h[key] = {k:at[p[0]].point(p) for k,p in h[key].items()}
    for cell in h["auxiliary"]:
        a = at[cell["origin"][0]]
        cell["origin"] = a.point(cell["origin"])
        if a.sign<0:
            cell["mirror"] = True
    parts = [{} for a in SLABS[:-1]]
    cuts,extended = {},{}
    for i,(a,b) in enumerate(zip(SLABS,SLABS[1:])):
        cuts.update(dict.fromkeys(range(a.right,b.left),i))
        if a.rise!=b.rise:
            extended.update(dict.fromkeys(range(a.right-tiers.EXTENSION,a.right),i))
    mapping = {x:(a.x(x),a.rise,a.shift,mirror if a.sign<0 else None) for x,a in at.items()}
    result = bytearray()
    put = raw.RECORD.pack
    for x,y,z,code in raw.RECORD.iter_unpack(records):
        if y>1:
            # The two acknowledgement delays and the ticket DFF remain
            # intact. The two fixed exits lie on the reflection axis.
            result.extend(put(2*AXIS-x,y,z,mirror[code]))
        elif x in cuts:
            parts[cuts[x]][x,y,z]=palette[code]
        elif x in extended and y in (-60,-59) and z in tiers.LANES:
            parts[extended[x]][x,y,z]=palette[code]
        else:
            xx,rise,delta,flip = mapping[x]
            result.extend(put(xx,y+rise,z+delta,flip[code] if flip else code))
    changes = []
    for a,b,part in zip(SLABS[:-1],SLABS[1:],parts,strict=True):
        for z,old in _lanes(a,b,part):
            build = _flat if a.rise==b.rise else _last if b.shift else tiers.bridge
            path = build(a,b,z,old)
            check_path(old,path,a.sign,b.sign)
            _append(result,ids,path)
            changes.append((a,b,z,old,path))
    h["min"] = [min(min(p.first,p.x(p.right-1)) for p in SLABS),-60,3717]
    h["max"] = [7124,max(TOP),4617+UPPER]
    h["palette"] = _palette(ids)
    h["assigned"] = len(result)//raw.RECORD.size
    h["stacking"] = dict(mirrored_digits=reflected,source_sha256=raw.COMPACT_SHA,
        levels=[vars(p) for p in SLABS],blocks_saved=raw.COMPACT_LITERAL_BLOCKS-h["assigned"],
        bridge_count=len(changes),native_runtime_verified=False)
    return h,result,changes


def check_path(old,new,start,end,forward=True):
    """Compare driven pulse order and all diode coupling in the right direction."""
    if not forward:
        old,new,start,end = old[::-1],new[::-1],-end,-start
    sign = 1 if forward else -1
    if tiers.signature(old,sign,sign)!=tiers.signature(new,start,end):
        raise ValueError("changed clock line delay, diode order or end refresh")
    def paired(items):
        hot = _indices(items)
        return [i+1==j for i,j in zip(hot,hot[1:])]
    if paired(old)!=paired(new):
        raise ValueError("counter changed a directly coupled pair")


def _controller_line(z,old):
    """Cross the fixed island on a raised outbound lane and turn down."""
    hot = _indices(old)
    forward = dict(old[hot[0]][1].properties)["facing"]=="west"
    lead,tail = hot[0],len(old)-1-hot[-1]
    delays = [int(dict(old[i][1].properties)["delay"]) for i in hot]
    start = 2*AXIS-FIRST
    left = start-WEST_TURN
    right = LAST-1-WEST_TURN
    split = len(hot)-2
    a = tiers._intervals(hot[:split],left-lead-1)
    b = tiers._intervals(hot[split:],right-tail-1)
    # All seven rails pass over the wrapper. Only the last 200 blocks
    # of the inbound run descend. The outward leg has two flat edges
    # before its first rising stair and after its last falling stair.
    first = _ramp(74,a[:18],84)
    last = _ramp(158,a[-18:],-76)
    top = [74]*lead + first
    top.extend([158]*(left-len(top)-len(last)))
    top.extend(last+[82])
    if len(top)!=left+1:
        raise ValueError("unexpected crossover extent")
    points = [Vec3(start-j,y,z) for j,y in enumerate(top)]
    for i,(dx,dz) in enumerate(((-1,0),(-2,0),(-2,1),(-2,2),(-1,2),(0,2),(0,1),(0,0)),1):
        points.append(Vec3(WEST_TURN+dx,82-i,z+dz))
    points.extend(Vec3(WEST_TURN+j,74,z) for j in range(1,right+1))
    places = [*accumulate(a,initial=lead),*accumulate(b,initial=left+9)]
    path = _wire(points,places,delays,forward)
    check_path(old,path,-1,1,forward)
    return forward,path


def _reflect(p):
    x,y,z=p
    return [2*AXIS-x if x<AXIS else x,y,z]


def _pack_control(counter):
    h,palette,records = tiers._read(clock.COMPACT_TEMPLATE,clock.COMPACT_SHA)
    ids,mirror = _ids(palette)
    for k,p in h["inputs"].items():
        h["inputs"][k] = _reflect(p)
    for k,points in h["outputs"].items():
        h["outputs"][k] = [_reflect(p) for p in points]
    h["outputs"]["time_counter"] = [counter["binary"][str(i)] for i in range(64)]
    for cell in h["wrapper_cells"].values():
        if cell["origin"][0]<AXIS:
            cell.update(origin=_reflect(cell["origin"]),mirror=True)
    for path in h["external_routes"].values():
        path.update(source=_reflect(path["source"]),sinks=[_reflect(p) for p in path["sinks"]])
    h["child_origins"]["u_raw_counter"] = counter["min"]
    h["min"] = [min(counter["min"][0],WEST_TURN-2),-60,3717]
    h["max"] = [7194,max(TOP),5886]
    result = bytearray()
    sections = {}
    for x,y,z,k in clock.RECORD.iter_unpack(records):
        if FIRST<=x<LAST:
            sections[x,y,z]=palette[k]
        elif x<FIRST:
            result.extend(clock.RECORD.pack(2*AXIS-x,y,z,mirror[k]))
        else:
            result.extend(clock.RECORD.pack(x,y,z,k))
    changes = []
    for z in RAILS:
        old = []
        for x in range(FIRST,LAST):
            if sections.pop((x,73,z))!=SUPPORT:
                raise ValueError("wrapper rail lacks its support")
            pt = x,74,z
            old.append((pt,sections.pop(pt)))
        forward,path = _controller_line(z,old)
        _append(result,ids,path)
        changes.append((z,forward,old,path))
    if sections:
        raise ValueError("a lateral branch crosses the seven control rails")
    h["palette"] = _palette(ids)
    h["assigned"] = len(result)//clock.RECORD.size
    h["overpass"] = dict(source_sha256=clock.COMPACT_SHA,lanes=len(changes),axis=AXIS)
    return h,result,changes


def assets():
    counter,low,bridges = _pack_raw()
    wrapper,high,lanes = _pack_control(counter)
    return (tiers.encode(counter,low),tiers.encode(wrapper,high))


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=False)
    for filename,data in zip(("tall_counter.blocks.xz","tall_clock_control.blocks.xz"),assets(),strict=True):
        target = args.output/filename
        with target.open("xb") as f:
            f.write(data)
        print(filename,sha256(data).hexdigest())
