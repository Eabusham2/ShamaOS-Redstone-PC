"""Verify the optional south return beneath the tall counter's upper digit."""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
import json
import lzma

from ..model import BlockState, Vec3
from .logic import _pose_block
from .memory import DUST, SUPPORT, repeater
from .routing import _wire_for_point


def _read(blob,digest):
    from .clock_control import RECORD
    if sha256(blob).hexdigest()!=digest:
        raise ValueError("unrecognized clock return source")
    meta,data = lzma.decompress(blob).split(b"\n",1)
    head = json.loads(meta)
    palette = [BlockState.of(b["name"],**b["properties"]) for b in head["palette"]]
    states = {(x,y,z):palette[k] for x,y,z,k in RECORD.iter_unpack(data)}
    if head["assigned"]!=len(states) or len(data)!=len(states)*RECORD.size:
        raise ValueError("duplicate or missing clock return block")
    return head,states


def _signature(line,leaving):
    """Check the actual directed wire including coupled stages and end dust."""
    points = [Vec3(*pos) for pos,_ in line]
    stages,delays = [],[]
    for i,(p,(_,block)) in enumerate(zip(points,line,strict=True)):
        if block.name==DUST.name:
            if block!=_wire_for_point(points,i):
                raise ValueError("incorrect climbing arm on clock return")
            continue
        a = points[i-1] if i else p.offset(dz=-1)
        b = points[i+1] if i+1<len(points) else p.offset(dz=leaving)
        dz = p.z-a.z
        if (not a.x==p.x==b.x or not a.y==p.y==b.y or abs(dz)!=1 or b.z-p.z!=dz
                or block not in (repeater("north"),repeater("south"))):
            raise ValueError("clock return diode moved onto a step or turn")
        stages.append(i)
        delays.append(dz if block==repeater("south") else -dz)
    gaps = [b-a for a,b in zip(stages,stages[1:])]
    if not gaps or min(gaps)<2 or max(gaps)>14 or len(set(delays))!=1:
        raise ValueError("coupled, weak or reversed clock return")
    return stages[0],len(line)-1-stages[-1],tuple(delays)


def _neighbors(p):
    x,y,z = p
    for dx,dz in ((1,0),(-1,0),(0,1),(0,-1)):
        for dy in (-1,0,1):
            yield x+dx,y+dy,z+dz


def _inspect(before,after):
    """Partition the two block streams independently of the route generator."""
    sockets = sorted((x,y) for (x,y,z),state in before.items() if z==5611 and state!=SUPPORT)
    if len(sockets)!=33:
        raise ValueError("changed controller lead inventory")
    old = {}
    for x,y in sockets:
        # These are the last flat approaches of each of the three families.
        start = 5119+2*y if y>70 else 5492 if 6771<=x<=6851 else 5152
        line = []
        for z in range(start,5612):
            if before.pop((x,y-1,z))!=SUPPORT:
                raise ValueError("clock return source is unsupported")
            line.append(((x,y,z),before.pop((x,y,z))))
        old[x,y,start]=line

    groups = {}
    reflected = {state:_pose_block(state,True,2) for state in set(before.values())}
    for (x,y,z),state in before.items():
        moving = z>=5612
        site = (x+2,y-12,10736-z) if moving else (x,y,z)
        expected = reflected[state] if moving else state
        if after.pop(site,None)!=expected:
            raise ValueError("controller changed outside the 33 approved turns")
        groups[site] = int(moving)

    wires = {p for p,s in after.items() if s!=SUPPORT}
    if {(x,y-1,z) for x,y,z in wires}!={p for p,s in after.items() if s==SUPPORT}:
        raise ValueError("clock return support is missing or stray")
    remaining = wires.copy()
    contacts = set()
    count = 0
    for start,line in old.items():
        x,y,z = start
        end = (x+2,y-12,5125)
        for a,b,c in (start,end):
            contacts.add((a,b,c))
            contacts.add((a,b-1,c))
        p,previous = start,None
        new = []
        while True:
            if p not in remaining:
                raise ValueError("broken or shared clock turn")
            remaining.remove(p)
            groups[p] = groups[p[0],p[1]-1,p[2]] = x
            new.append((p,after[p]))
            neighbors = [q for q in _neighbors(p) if q in wires and q!=previous]
            if p==end and not neighbors:
                break
            if len(neighbors)!=1 or p==end:
                raise ValueError("additional branch on clock return")
            previous,p = p,neighbors[0]
        signature = _signature(new,-1)
        if signature!=_signature(line,1):
            raise ValueError("clock return changed a delay, direction or boundary refresh")
        count += len(signature[2])
    if remaining:
        raise ValueError("untraced conductor on clock return")

    # Supports count too. Only the two flat socket columns of each arm may
    # touch the fixed or reflected assembly. Every moved block stays above
    # the three low children and below the counter's three elevated leads.
    for p,group in groups.items():
        if not group:
            continue
        x,y,z = p
        if not (3275<=x<=7194 and 57<=y<=152 and 4850<=z<=5533):
            raise ValueError("return left the reserved controller volume")
        for q in (*_neighbors(p),(x,y-1,z),(x,y+1,z)):
            other = groups.get(q)
            if other is None or other>=group:
                continue
            if not (group>1 and other<=1 and p in contacts and q[0]==x and q[2]==z-1):
                raise ValueError("unintended contact between clock return sections")
    return count


@lru_cache(maxsize=1)
def check_return_step(tall,packed):
    from . import clock_control as clock
    from .clock_height import check_tall_step
    source = check_tall_step(clock.COMPACT_TEMPLATE.read_bytes(),tall)
    base,original = _read(tall,clock.TALL_SHA)
    new,states = _read(packed,clock.RETURN_SHA)
    expected = dict(source_sha256=clock.TALL_SHA,seam=5612,lanes=33,x=2,y=-12,z_sum=10736,
                    blocks_saved=clock.RETURN_BLOCKS_SAVED)
    base["max"][2] = 5533
    base["assigned"] -= clock.RETURN_BLOCKS_SAVED
    if new!=dict(base,palette=new["palette"],return_routing=expected):
        raise ValueError("controller return metadata or child binding differs")
    if _inspect(original,states)!=2361:
        raise ValueError("changed clock return delay inventory")
    return source
