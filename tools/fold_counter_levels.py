"""Fold the qualified 64-bit counter into three planes with timed stair returns.

The source clock, reset receiver, selector and STEP wiring stay in the original
coordinate frame. Only three isolated wires connect each pair of digit banks.
No world writer, placement process or game engine is needed for the conversion.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
import lzma
from pathlib import Path

from shamaos.hardware import raw_counter as raw
from shamaos.hardware.logic import _pose_block
from shamaos.hardware.memory import SUPPORT, DUST, repeater
from shamaos.hardware.routing import _wire_for_point
from shamaos.model import BlockState,Vec3

# These three upstream lanes have no side taps for at least 1,013 blocks.
# The extra length lets the stairs preserve all direct repeater pairs.
EXTENSION = 1000
LANES = (4141,4161,4251)
SIGNAL = {(1,0):"east",(-1,0):"west",(0,1):"south",(0,-1):"north"}


@dataclass(frozen=True)
class Level:
    left: int
    right: int
    sign: int
    bias: int
    rise: int

    def x(self, x):
        return self.sign*x+self.bias

    def point(self, p):
        x,y,z=p
        if not self.left <= x < self.right:
            raise ValueError("point lies outside this counter plane")
        return [self.x(x),y+self.rise,z]


def levels(after=(4,9), pitch=68, offsets=(-650,-183)):
    """Digit indices are zero based. Each seam previously occupied 18 columns."""
    planes=[]
    left,sign,bias,rise=-124,1,0,0
    if offsets is None:
        offsets=(0,)*len(after)
    for d,delta in zip(after,offsets,strict=True):
        start=7117+(d-4)*1189
        if not 4 <= d <= 14 or start<=left or pitch<64 or pitch%2:
            raise ValueError("unsafe cut or rise")
        planes.append(Level(left,start,sign,bias,rise))
        bias+=sign*(2*start+17)+delta
        left,sign,rise=start+18,-sign,rise+pitch
    planes.append(Level(left,20196,sign,bias,rise))
    return tuple(planes)


def _read(asset, digest):
    packed=asset.read_bytes()
    if sha256(packed).hexdigest()!=digest:
        raise ValueError("counter source changed")
    header, records=lzma.decompress(packed).split(b"\n",1)
    header=json.loads(header)
    if len(records)!=header["assigned"]*raw.RECORD.size:
        raise ValueError("truncated clock template")
    palette=[BlockState.of(item["name"], **item["properties"]) for item in header["palette"]]
    return header, palette, records


def _original_lanes(section, start):
    active={p:b for p,b in section.items() if b!=SUPPORT}
    if len(section)!=2*len(active) or any(section.get((x,y-1,z))!=SUPPORT for x,y,z in active):
        raise ValueError("unexpected seam supports")
    for z0 in LANES:
        pt=(start-EXTENSION,-59,z0)
        line=[]
        while True:
            x,y,z=pt
            if pt not in active:
                raise ValueError("disconnected seam")
            line.append((pt,active.pop(pt)))
            candidates=[(x+a,y,z+b) for a,b in SIGNAL if (x+a,y,z+b) in active]
            if not candidates:
                break
            if len(candidates)!=1:
                raise ValueError("branch in source seam")
            pt=candidates[0]
        if pt!=(start+17,-59,z0):
            raise ValueError("counter lane moved at cut")
        yield z0,line
    if active:
        raise ValueError("unassigned circuit in counter seam")


def signature(line, entering, leaving):
    """Read the actual ordered pulse and both dust margins from a driven path."""
    stages=[]
    previous=None
    for i,((x,y,z),block) in enumerate(line):
        back = line[i-1][0] if i else (x-entering,y,z)
        ahead = line[i+1][0] if i+1<len(line) else (x+leaving,y,z)
        direction=(x-back[0],z-back[2])
        if direction not in SIGNAL or abs(y-back[1])>1:
            raise ValueError("non-cardinal or discontinuous counter path")
        if block.name==DUST.name:
            continue
        settings=dict(block.properties)
        delay=int(settings.get("delay",0))
        if (y!=back[1] or y!=ahead[1] or direction!=(ahead[0]-x,ahead[2]-z)
                or delay not in (1,2,3,4) or block!=repeater(SIGNAL[direction],delay=delay)):
            raise ValueError("diode at a turn, reversed diode or unrecognized circuit")
        if previous is not None and i-previous>14:
            raise ValueError("unrefreshed wire too long")
        stages.append((i,delay))
        previous=i
    if not stages:
        raise ValueError("missing counter diodes")
    return stages[0][0],len(line)-1-stages[-1][0],tuple(delay for i,delay in stages)


def _intervals(original, span):
    """Stretch only the existing dust gaps, preserving directly coupled stages."""
    gaps=[b-a for a,b in zip(original,original[1:])]
    if not all(1<=g<=14 for g in gaps):
        raise ValueError("unexpected original refresh spacing")
    free=[i for i,g in enumerate(gaps) if g>1]
    if not len(gaps)+len(free)<=span<=len(gaps)+13*len(free):
        raise ValueError("insufficient isolated refreshes for this overlap")
    # Allocate at least one dust position per originally separated pair.
    # Exactly one edge remains between each directly coupled pair.
    extra=span-len(gaps)-len(free)
    for n,i in enumerate(free):
        gaps[i]=2+(n+1)*extra//len(free)-n*extra//len(free)
    return gaps


def bridge(a,b,z0,source):
    """Rise through a tapped straight lane, turn over it and enter the next level."""
    lead,tail,delays=signature(source,1,1)
    hot=[i for i,(_,s) in enumerate(source) if s!=DUST]
    direction=a.sign
    start=a.x(source[0][0][0])
    end=b.x(b.left-1)
    y0,y1=a.rise-59,b.rise-59
    climb=y1-y0-8
    if climb<0 or b.sign!=-direction:
        raise ValueError("mismatched tier orientation")
    # The last uncoupled pair brackets a square eight-step turn.
    # Both legs are otherwise straight in X. The entry and exit refreshes
    # retain the exact old directions relative to their respective digit.
    split=max(i for i in range(len(hot)-1) if hot[i+1]-hot[i]>1)
    back=tail+len(delays)-split-1
    span=(end-start)*direction+back
    gaps=_intervals(hot[:split+1],span-1-lead)
    available=sum(max(0,d-2) for d in gaps)
    if available<climb:
        raise ValueError("insufficient headroom for clock riser")
    heights=[0]*(lead+1)
    places=[lead]
    free=0
    for gap in gaps:
        # Refresh and the wires immediately ahead and behind stay level.
        for j in range(1,gap+1):
            free+=1<j<gap
            heights.append(climb*free//available)
        places.append(len(heights)-1)
    heights.append(climb)
    if len(heights)!=span+1 or heights[-1]!=climb:
        raise ValueError("incorrect stair extent")
    top=start+direction*span
    path=[Vec3(start+i*direction,y0+v,z0) for i,v in enumerate(heights)]
    for j,(x,z) in enumerate(((1,0),(2,0),(2,1),(2,2),(1,2),(0,2),(0,1),(0,0)),1):
        path.append(Vec3(top+x*direction,y0+climb+j,z0+z))
    places.extend(range(len(path),len(path)+back-tail))
    path.extend(Vec3(top-direction*i,y1,z0) for i in range(1,back+1))
    states=[_wire_for_point(path,i) for i in range(len(path))]
    for i,delay in zip(places,delays,strict=True):
        pulse=direction if i<span else -direction
        states[i]=repeater("east" if pulse>0 else "west",delay=delay)
    line=[((p.x,p.y,p.z),state) for p,state in zip(path,states,strict=True)]
    if signature(line,direction,-direction)!=(lead,tail,delays):
        raise ValueError("counter bridge changed a pulse or an end segment")
    if [j-i==1 for i,j in zip(hot,hot[1:])]!=[j-i==1 for i,j in zip(places,places[1:])]:
        raise ValueError("changed a coupled repeater pair")
    return line


def transform(header, planes):
    def owner(p):
        return next(t for t in planes if t.left<=p[0]<t.right)
    reflected=sorted({name.partition(".")[0] for name,p in header["logical_cell_origins"].items()
                      if owner(p).sign<0})
    for name in ("source","source_tag","binary","logical_cell_origins"):
        header[name]={k:owner(p).point(p) for k,p in header[name].items()}
    for item in header["auxiliary"]:
        level=owner(item["origin"])
        item["origin"]=level.point(item["origin"])
        if level.sign<0:
            item["mirror"]=True
    return reflected


def pack(planes=None):
    if planes is None:
        planes=levels()
    header,palette,records=_read(raw.COMPACT_TEMPLATE,raw.COMPACT_SHA)
    reflected=transform(header,planes)
    ids={b:i for i,b in enumerate(palette)}
    mirrored=[ids.setdefault(_pose_block(b,True,0),len(ids)) for b in palette]
    mapping={}
    cuts={}
    extended={}
    for n,p in enumerate(planes):
        for x in range(p.left,p.right):
            mapping[x]=p.x(x),p.rise,mirrored if p.sign<0 else None
        if n+1<len(planes):
            for x in range(p.right-EXTENSION,p.right): extended[x]=n
            for x in range(p.right,p.right+18):
                cuts[x]=n
    sections=[{} for _ in planes[:-1]]
    result=bytearray()
    write=raw.RECORD.pack
    east=max(max(p.x(p.left),p.x(p.right-1)) for p in planes)
    for x,y,z,k in raw.RECORD.iter_unpack(records):
        placement=mapping.get(x)
        if x in extended and z in LANES and y in (-60,-59):
            sections[extended[x]][x,y,z]=palette[k]
            continue
        if placement is None:
            section=sections[cuts[x]]
            if (x,y,z) in section:
                raise ValueError("overlapping source rows")
            section[x,y,z]=palette[k]
            continue
        x,rise,trans=placement
        result.extend(write(x,y+rise,z,trans[k] if trans else k))
    bridges=[]
    for lower,upper,section in zip(planes[:-1],planes[1:],sections,strict=True):
        for z,old in _original_lanes(section,lower.right):
            path=bridge(lower,upper,z,old)
            for (x,y,z0),block in path:
                result.extend(write(x,y-1,z0,ids[SUPPORT]))
                result.extend(write(x,y,z0,ids.setdefault(block,len(ids))))
                east=max(east,x)
            bridges.append((lower,upper,z,old,path))
    header["assigned"]=len(result)//raw.RECORD.size
    header["max"]=[east,1+planes[-1].rise,4617]
    header["palette"]=[dict(name=q.name,properties=dict(q.properties)) for q in ids]
    header["stacking"]=dict(mirrored_digits=reflected,source_sha256=raw.COMPACT_SHA,levels=[vars(p) for p in planes],
                            blocks_saved=raw.COMPACT_LITERAL_BLOCKS-header["assigned"],
                            bridge_count=len(bridges),native_runtime_verified=False)
    return header,result,bridges


def encode(header,records):
    return lzma.compress(json.dumps(header,sort_keys=True,separators=(",",":")).encode()+b"\n"+records,preset=3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New .blocks.xz file")
    args = parser.parse_args()
    metadata, records, bridges = pack()
    encoded = encode(metadata, records)
    # Never overwrite a pinned source or an existing comparison.
    with args.output.open("xb") as output:
        output.write(encoded)
    print(json.dumps(dict(blocks=metadata["assigned"], bridges=len(bridges),
                          sha256=sha256(encoded).hexdigest()), sort_keys=True))
