"""Try a second row of complete vertical stacks with existing port orientations.

The outer groups can turn back behind the middle of a long machine. Ranking
uses only pin vectors. The winning trial must still be reconnected, clock
matched and compared by occupied chunks and actual wire operations.
"""
from __future__ import annotations

from itertools import chain
import re

from .model import Vec3


def _groups(parts, shell, width):
    """Project overlapping vertical tiers into inseparable X intervals."""
    intervals = sorted((p.bounds.min.x,p.bounds.max.x,name) for name,p in parts.items())
    stacks = []
    for left,right,name in intervals:
        if not (right < shell.x or left > shell.x+width):
            raise ValueError("cannot fold a component through the native shell")
        if parts[name].bounds.max.z != shell.z:
            raise ValueError("folding needs a common original south face")
        if stacks and left <= stacks[-1][1]:
            stacks[-1][1] = max(stacks[-1][1],right)
            stacks[-1][2].append(name)
        else:
            stacks.append([left,right,[name]])
    return stacks


def _spans(provisional, parts, owner, shell, *, port_pitch=None, device_slots=None):
    """Keep the actual pin ordering on each shared clock, bus and fanout."""
    ports = {name:(part.input_ports,part.output_ports) for name,part in parts.items()}
    contacts = {}
    if device_slots:
        pins = sorted(device_slots)
        start = (pins[0].x+pins[-1].x-min(device_slots.values())-max(device_slots.values()))//2
        contacts = {p:start+x for p,x in device_slots.items()}
    elif port_pitch is not None:
        pins = sorted(p for bank in (provisional.input_ports,provisional.output_ports)
                      for vector in bank.values() for p in vector)
        if pins:
            start = (pins[0].x + pins[-1].x - (len(pins)-1)*port_pitch)//2
            contacts = {p:start+i*port_pitch for i,p in enumerate(pins)}
    for net in provisional.nets:
        spans = {}
        for end in chain((net.source,),net.sinks):
            if end.name.startswith("macro:"):
                match = re.fullmatch(r"macro:\\?(.+)\[(\d+)\]",end.name)
                if not match:
                    raise ValueError("unsupported provisional macro endpoint")
                name = match[1]
                p = ports[name][int(end.is_source)][end.pin][int(match[2])]
                i,x,z = owner[name],p.x,p.z
            else:
                i = -1
                pin = contacts.get(end.pos,end.pos.x) if end.name.startswith("port:") else end.pos.x
                x = shell.x+pin-provisional.origin.x
                z = shell.z+(16 if end.name.startswith("port:") else end.pos.z-provisional.origin.z)
            a,b,c,total,count = spans.get(i,(x,x,z,0,0))
            spans[i] = min(x,a), max(x,b), min(c,z),total+z,count+1
        if len(spans)>1:
            yield tuple((i,*values) for i,values in spans.items())


def _distance(spans, offsets):
    # One X trunk and one branch per contact. All automatic branches
    # approach from the north of the northernmost landing of this net.
    result = 0
    for net in spans:
        total = count = 0
        left, right, back = 10**12, -10**12, 10**12
        for i, a,b,c,z,n in net:
            dx,dz = offsets[i]
            left, right, back = min(left,a+dx),max(right,b+dx),min(back,c+dz)
            count += n
            total += z + n*dz
        result += right-left + total-count*back
    return result


def _ceil_chunk(offset):
    return ((offset+15)//16)*16


def fold_components(parts, *, provisional, shell_origin, native_width, clearance=48, gate_edge=None):
    """Rank clockwise and counterclockwise folds using a compact contact graph."""
    # The outer strip is on its own front face. In a tight row the local
    # gates alone obstruct space behind it. Actual terminal coordinates for
    # ranking still use the original netlist origin.
    gate_x, gate_z = (shell_origin.x,shell_origin.z-32) if gate_edge is None else gate_edge
    gate = Vec3(gate_x, shell_origin.y, shell_origin.z)
    stacks = _groups(parts,gate,native_width)
    n = len(stacks)
    if n < 2:
        return None
    split = sum(right < gate.x for _,right,_ in stacks)
    owner = {name:i for i,(_,_,names) in enumerate(stacks) for name in names}
    spans = tuple(_spans(provisional,parts,owner,shell_origin))
    # The last slot, indexed by -1, is the stationary shell.
    best = (_distance(spans,[(0,0)]*(n+1)), 10**30)
    winner = None
    north = [min(parts[key].bounds.min.z for key in group) for _,_,group in stacks]
    original = max(stacks[-1][1],gate.x+native_width)-min(stacks[0][0],gate.x)+1
    clearances = [clearance]*n
    if gate_edge is not None:
        # South-facing contacts on each distinct tier can require a
        # six-block escape lane. Leave three more blocks for isolation.
        # The real stair allocator can reject this estimate before use.
        for i, (_, _, group) in enumerate(stacks):
            levels = {p.y for name in group for bank in (parts[name].input_ports,parts[name].output_ports)
                      for pins in bank.values() for p in pins if p.z == shell_origin.z}
            clearances[i] = max(12,6*len(levels)+3)
    for west in range(split+1):
        for east in range(split,n+1):
            if not west and east==n:
                continue
            front = [(gate.x,gate.x+native_width,gate_z)]
            front.extend((stacks[i][0],stacks[i][1],north[i]) for i in range(west,east))
            left = min(a for a,_,_ in front)
            right = max(b for _,b,_ in front)
            # Reverse the packing order when a run turns behind its neighbor.
            order = (*reversed(range(west)),*reversed(range(east,n)))
            span = sum(stacks[i][1]-stacks[i][0]+5 for i in order)-4
            if span>=original:
                continue
            for start in {left,right-span+1,(left+right-span+1)//2}:
                offsets = [(0,0)]*(n+1)
                cursor = start
                max_depth = shell_origin.z-min(c for _,_,c in front)+1
                for i in order:
                    a,b,_ = stacks[i]
                    dx = _ceil_chunk(cursor-a) if gate_edge is None else cursor-a
                    cursor = b+dx+5
                    # A rear stack descends only as far as its own footprint
                    # needs. The shared escape allocator checks actual stairs.
                    border = min((z for lo,hi,z in front if a+dx<=hi+4 and b+dx>=lo-4),
                                 default=shell_origin.z)
                    required = shell_origin.z-border+clearances[i]
                    dz = -_ceil_chunk(required) if gate_edge is None else -required
                    offsets[i] = dx,dz
                    max_depth = max(max_depth,shell_origin.z-(north[i]+dz)+1)
                width = max(right,cursor-5)-min(left,start)+1
                if width>=original:
                    continue
                rank = _distance(spans,offsets), width*max_depth
                if rank < best:
                    best, winner = rank, offsets
    if winner is None:
        return None
    result = {}
    for name, part in parts.items():
        dx,dz = winner[owner[name]]
        delta = Vec3(dx,0,dz)
        moved = part.translated(delta) if dx or dz else part
        if (moved.bounds.min != part.bounds.min.offset(dx,0,dz)
                or moved.bounds.size != part.bounds.size or moved.top != part.top
                or part.surface_y != moved.surface_y):
            raise ValueError("fold changed a complete component")
        for before,after in ((part.input_ports,moved.input_ports),(part.output_ports,moved.output_ports)):
            if {k:tuple(p.offset(dx,0,dz) for p in v) for k,v in before.items()} != after:
                raise ValueError("fold changed a routed terminal")
        result[name] = moved
    return result
