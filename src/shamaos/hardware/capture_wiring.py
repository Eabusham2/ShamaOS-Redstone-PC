"""Native gate, clock and data routing for the repeated capture matrix."""
from __future__ import annotations

from array import array
from collections import Counter
from hashlib import sha256
from struct import Struct

from ..model import BlockState, Vec3
from .capture_rows import Rows, template
from .memory import DUST, SUPPORT, redstone_wire, repeater
from .routing import _wire_for_point

GATE_Z = 14
WIDTH, HEIGHT, DEPTH = 1249,296,168
COUNT = 2766774
RECORD = Struct("<hhhB")
_STEPS = ((0,0,0),(1,1,0),(2,2,0),(2,2,1),(2,2,2),(2,3,3),(2,4,4),(1,5,4),
          (0,5,4),(-1,5,4),(-2,6,4),(-2,7,3),(-2,7,2),(-2,7,1),(-2,8,0),(-1,9,0))
_DIRECTION = {(1,0):"east",(-1,0):"west",(0,1):"south",(0,-1):"north"}


def tower(x,y,z,source,bottom,top):
    """Connect north-facing taps with three refreshes per nine-block level."""
    if not bottom<=source<=top or bottom==top:
        raise ValueError("invalid capture tower extent")
    path = [Vec3(x+a,y+9*i+b,z+c) for i in range(bottom,top) for a,b,c in _STEPS]
    path.append(Vec3(x,y+9*top,z))
    for j,p in enumerate(path):
        if j%16 in (3,8,12):
            # A driver in the middle sends its pulse in both directions.
            q = path[j+1] if bottom+j//16>=source else path[j-1]
            state = repeater(_DIRECTION[q.x-p.x,q.z-p.z])
        else:
            state = _wire_for_point(path,j)
        yield p,state


def _depth(rank):
    # Leave the two contiguous clock tracks at 65 and 68. There is
    # enough private wire between either track and every C input.
    return 8+3*(rank+2*(rank>=19))


def _floor(level):
    return 1+9*level


def _runs(n):
    if n<7:
        raise ValueError("insufficient clearance for a capture lead")
    return 1+(n-5+11)//12


def _distance(end,z,front):
    return z if end.gate else front-z+(0 if end.tower else 8)


def _trunk(x,others):
    """Drive away from the source and never place a repeater at a tap."""
    positions = set()
    for direction in (-1,1):
        taps = {(v-x)*direction for v in others if (v-x)*direction>0}
        if not taps:
            continue
        last = max(taps)
        at = 1
        if at in taps:
            raise ValueError("no room for isolated horizontal driver")
        positions.add(x+direction)
        while last-at>8:
            i = min(at+10,last-1)
            while i in taps:
                i -= 1
            if i<=at:
                raise ValueError("no room for horizontal refresh")
            positions.add(x+i*direction)
            at = i
    return positions


def _balance(rows,routing):
    """Compute unpadded deliveries, then program only private final leads."""
    edges,towers,tracks,depth = routing
    front = _depth(depth-1)+8
    launch,stages,ticks = {},{},{}
    records = []
    for layer in range(33):
        group = [(b,_depth(rank),ends) for b,rank,ends in tracks[layer]]
        for index,key in enumerate(rows.clocks):
            if layer in edges[key]:
                group.append((key,65+3*index,edges[key][layer]))
        for b,z,ends in group:
            src, = (end for end in ends if end.source)
            sinks = [end for end in ends if not end.source]
            positions = _trunk(src.x,[v.x for v in sinks])
            records.append((layer,b,z,src,sinks,positions))
            for end in ends:
                stages[layer,end] = _runs(_distance(end,z,front))
            for end in sinks:
                lo,hi = sorted((src.x,end.x))
                crossing = sum(lo<x<hi for x in positions)
                ticks[layer,end] = stages[layer,src]+crossing+stages[layer,end]
            if b in towers and layer==rows.levels[b]:
                tap, = (end for end in sinks if end.tower)
                launch[b] = ticks[layer,tap]
    matches = Counter()
    arrivals = {}
    for level,b,z,src,sinks,positions in records:
        for end in sinks:
            if end.tower:
                continue
            latency = ticks[level,end]
            if src.tower:
                latency += launch[b]+3*abs(level-rows.levels[b])
            if (b in rows.drivers and rows.drivers[b][1]=="DFF" and end.gate
                    and end.key[1]=="D" and latency<9):
                # Seven ticks of C-to-Q plus nine ticks of wire allow
                # four ticks of hold margin with the strict input aperture.
                stages[level,end] += 9-latency
                latency = 9
            arrivals[end.key] = latency
            if b in rows.clocks:
                matches[b] = max(matches[b],latency)
    for level,b,z,src,sinks,positions in records:
        if b not in rows.clocks:
            continue
        for end in sinks:
            if end.tower:
                continue
            stages[level,end] += matches[b]-arrivals[end.key]
            if stages[level,end]>4*(_distance(end,z,front)-4):
                raise ValueError("insufficient private capture clock capacity")
            arrivals[end.key] = matches[b]
    return records,stages,arrivals,front


class _Matrix:
    """Compact temporary coordinates and a one-block air halo on every side."""
    def __init__(self):
        self.Y = DEPTH+2
        self.X = (HEIGHT+2)*self.Y
        self.array = bytearray((WIDTH+2)*self.X)
        self.sites = array("I")
        self.palette,self.states = {},[None]
        self.support = self.code(SUPPORT)
        self.dust = self.code(DUST)
        self.reps = {(d,i):self.code(repeater(d,delay=i)) for d in ("north","south","east","west")
                     for i in (1,2,3,4)}
        rises = {d:self.code(redstone_wire(**{d:"up"})) for d in ("north","south","east","west")}
        self.up = rises["south"]
        self.positions,self.fronts,self.gates = {},{},{}

    def key(self,x,y,z):
        return (x+1)*self.X+(y+1)*self.Y+z+1

    def point(self,k):
        x,m = divmod(k,self.X)
        y,z = divmod(m,self.Y)
        return x-1,y-1,z-1

    def code(self,block):
        code = self.palette.get(block)
        if code is None:
            code = len(self.states)
            self.palette[block] = code
            self.states.append(block)
        return code

    def put(self,key,code):
        before = self.array[key]
        if not before:
            self.array[key] = code
            self.sites.append(key)
        elif before!=code:
            a,b = self.states[before],self.states[code]
            if a.name!=DUST.name or b.name!=DUST.name:
                raise ValueError("conflicting capture states")
            changes = {k:v for k,v in b.properties if v=="up"}
            self.array[key] = self.code(BlockState.of(a.name,**(dict(a.properties)|changes)))

    def pair(self,key,code):
        self.put(key,code)
        self.put(key-self.Y,self.support)

    def place(self,rows,pos,towers):
        patterns = {}
        for bit,(gate,kind) in rows.drivers.items():
            spec = template(kind)
            if kind not in patterns:
                patterns[kind] = tuple((op.pos.x*self.X+op.pos.y*self.Y+op.pos.z,self.code(op.block))
                                       for op in spec.emitter(Vec3(0,0,0),"gate"))
            root = self.key(pos[bit],_floor(rows.levels[bit])-1,GATE_Z)
            self.gates[gate] = root,kind
            for delta,code in patterns[kind]:
                self.put(root+delta,code)
            for pin,p in spec.pins.items():
                self.positions[bit,pin] = root+p.x*self.X+p.y*self.Y+p.z
        for x,root,lo,hi in towers.values():
            for p,state in tower(x,7,DEPTH-9,root,lo,hi):
                self.pair(self.key(p.x,p.y,p.z),self.code(state))
        for bit,(name,i,x,src) in rows.ports.items():
            contact = self.key(x,_floor(rows.levels[bit])+6,DEPTH-1)
            self.positions[name,i] = self.fronts[name,i] = contact

    def route(self,records,stages,front):
        for level,bit,z,source,sinks,positions in records:
            y = _floor(level)
            ends = [source,*sinks]
            for end in ends:
                count = stages[level,end]
                length = _distance(end,z,front)
                direction = 1 if end.gate else -1
                facing = "south" if (direction>0)==end.source else "north"
                step = self.Y*direction
                n = max(_runs(length),(count+3)//4)
                start = self.key(end.x,y if end.gate else y+6,
                                 GATE_Z+(0 if end.gate else front+(0 if end.tower else 8)))
                if not end.tower and self.positions[end.key]!=start:
                    raise ValueError("capture endpoint left its cell pin")
                last = -1
                for j in range(n):
                    mark = 1+(length-5)*j//(n-1)
                    for k in range(last+1,mark):
                        self.pair(start+k*direction,self.dust)
                    delay = (j+1)*count//n-j*count//n
                    self.pair(start+mark*direction,self.reps[facing,delay])
                    last = mark
                for i in range(4):
                    key = start+(length-3+i)*direction+i*step
                    climb = i<3 if end.gate else i>0
                    self.pair(key,self.up if climb else self.dust)
            for x in range(min(p.x for p in ends),max(p.x for p in ends)+1):
                code = self.reps["east" if x>source.x else "west",1] if x in positions else self.dust
                self.pair(self.key(x,y+3,z+GATE_Z),code)

    def verify(self,rows,planned):
        """Trace each actual signal, checking both directions on every tower."""
        drivers = {bit:(bit,"Q" if kind=="DFF" else "Y") for bit,(_,kind) in rows.drivers.items()}
        targets = {b:set(rows.sinks[b]) for b in rows.sinks.keys()|rows.drivers.keys()}
        for bit,(name,i,x,drive) in rows.ports.items():
            if drive:
                drivers[bit] = name,i
            else:
                targets[bit].add((name,i))
        pins = {p:key for key,p in self.positions.items()}
        if len(pins)!=len(self.positions) or len(drivers)!=3553 or len(pins)!=12848:
            raise ValueError("incomplete or aliased capture pin inventory")
        a = self.array
        y = self.Y
        x = self.X
        facing = {"east":x,"west":-x,"north":-1,"south":1}
        table = []
        active = {}
        for k,state in enumerate(self.states):
            if state is None:
                table.append(None)
                continue
            props = dict(state.properties)
            if state.name in ("minecraft:repeater","minecraft:comparator"):
                active[k] = facing[props["facing"]]
            if state.name=="minecraft:repeater":
                table.append((active[k],int(props["delay"])))
            else:
                table.append((0,0) if state.name==DUST.name else None)
        seen = bytearray(len(a))
        steps = (-x,x,-1,1)
        halo = (0,-y,y)
        deliveries = {}
        longest = 0
        for bit,owner in drivers.items():
            root = self.positions[owner]
            work = [(root,0,15,0)]
            visited,loads = {},set()
            while work:
                p,ticks,power,previous = work.pop()
                if seen[p]:
                    if visited.get(p)==ticks:
                        continue
                    raise ValueError("shared matrix conductor or unequal arrival")
                seen[p] = 1
                seen[p-y] = 2
                visited[p] = ticks
                if a[p-y]!=self.support:
                    raise ValueError("unsupported matrix wire")
                if p!=root and p in pins:
                    key = pins[p]
                    if ticks<=0 or key in deliveries or planned.get(key)!=ticks:
                        raise ValueError("unexpected or duplicate matrix receiver delay")
                    deliveries[key] = ticks
                    loads.add(key)
                    continue
                back,_ = table[a[p]]
                for step in ((-back,) if back else steps):
                    for rise in ((0,) if back else halo):
                        q = p+step+rise
                        if q==previous:
                            continue
                        dest = table[a[q]]
                        if dest is None:
                            continue
                        direction,delay = dest
                        if direction and (rise or direction!=-step):
                            continue
                        if (rise>0 and a[p+y]) or (rise<0 and a[q+y]):
                            continue
                        strength = 15 if back or direction else power-1
                        if strength<=0:
                            raise ValueError("capture route loses power")
                        longest = max(longest,15-strength)
                        work.append((q,ticks+delay,strength,p))
            if loads!=targets[bit]:
                raise ValueError("capture signal differs from the mapped net")
        if len(deliveries)!=9295 or deliveries!=planned or longest>14:
            raise ValueError("incomplete capture receiver trace")

        cell = {}
        for name,(root,kind) in self.gates.items():
            for op in template(kind).emitter(Vec3(0,0,0),"matrix"):
                p = root+op.pos.x*x+op.pos.y*y+op.pos.z
                if self.states[a[p]]!=op.block or cell.setdefault(p,name)!=name:
                    raise ValueError("overlapping or altered capture gate")
        side = Counter()
        for p in self.sites:
            if not seen[p] and p not in cell:
                raise ValueError("capture block unaccounted for by signal traversal")
            if a[p] in active:
                q = p-active[a[p]]
                if a[p-y]!=self.support:
                    raise ValueError("missing diode support")
                if a[q] in active and abs(active[a[p]])!=abs(active[a[q]]):
                    if p not in cell or cell[p]!=cell.get(q):
                        raise ValueError("unintended diode lock on a capture route")
                    side[self.gates[cell[p]][1]] += 1
        if side!=dict(DFF=2312,WRITE_GUARD=118) or len(cell)!=178516:
            raise ValueError("capture native contact counts changed")
        for p in self.fronts.values():
            if self.point(p)[2]!=DEPTH-1 or a[p]!=self.dust or a[p-y]!=self.support:
                raise ValueError("missing south capture terminal")
        return deliveries,dict(drivers=len(drivers),receivers=len(deliveries),longest_dust_run=longest,
                               conductors=seen.count(1),native_blocks=len(cell),side_contacts=dict(side))

    def seal(self):
        if len(self.sites)!=COUNT:
            raise ValueError("capture row count changed")
        records = bytearray()
        for key in self.sites:
            x,y,z = self.point(key)
            if not (0<=x<WIDTH and 0<=y<HEIGHT and 0<=z<DEPTH):
                raise ValueError("capture conductor leaves its reserved envelope")
            records.extend(RECORD.pack(x,y,z,self.array[key]-1))
        return bytes(records)


def assemble(module):
    rows = Rows(module)
    positions,routing = rows.positions()
    records,stages,arrivals,front = _balance(rows,routing)
    if front+GATE_Z+9!=DEPTH or len(routing[1])!=223:
        raise ValueError("capture plan differs from its qualified physical envelope")
    matrix = _Matrix()
    matrix.place(rows,positions,routing[1])
    matrix.route(records,stages,front)
    measured,proof = matrix.verify(rows,arrivals)
    origins = {name:(matrix.point(p),kind) for name,(p,kind) in matrix.gates.items()}
    face = {key:matrix.point(p) for key,p in matrix.fronts.items()}
    return matrix.seal(),tuple(matrix.states[1:]),origins,face,measured,proof
