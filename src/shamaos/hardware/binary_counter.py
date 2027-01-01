"""A physical 64-bit binary counter with a delayed pulse at each bit.

For one input edge, bit i samples q XOR carry (or zero on reset), the
next carry samples q AND carry, and a third register forwards reset. Bit
zero has a permanent carry-in. Every stage uses the previous stage's
registered carry and reset from the same edge. No extra input clock is
needed to finish a count, even if the user turns the clock off.

The west thirty-two stages climb, then the east stages descend. The
outward leads equalize the staggered launches to a single time word.
Only redstone blocks implement state, arithmetic and delays.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from hashlib import sha256
import json
import lzma
from pathlib import Path
from typing import Iterator

from ..model import BlockState, Box, Placement, Vec3
from ..worldio import validate_position
from .clock import PROFILE_42, PROFILE_56
from .interfaces import RoutingInterfaces
from .logic import REDSTONE_BLOCK, _pose_block, template_for
from .memory import DUST, SUPPORT, repeater
from .partition_planner import load_mapped_module
from .raw_counter import RECORD, _counter_cells, _identity
from .routing import _wire_for_point

TOP = "shama_raw_counter"
SIZE = Vec3(169,267,217)
PUBLICATION_TICKS = 3729
VALID_TICKS = PUBLICATION_TICKS+219
TICKET_TICKS = PUBLICATION_TICKS+140
LITERAL_BLOCKS = 190801
_GEOMETRY_SHA256 = "2cbd40c543f4506a3f1357e399a353e9d20f4ad2d7680bbbfaf2614245adec0f"
_Z = 16
_EDGE = SIZE.z-1-_Z
_EAST = SIZE.x-1
_CLOCK = 27
_CARRY = 48
_RESET = 66
_DIRECTION = {(1,0):"east",(-1,0):"west",(0,1):"south",(0,-1):"north"}
_CELLS = (("apply","WRITE_GUARD",4),("q","DFF",12),("next","XOR",19),
          ("both","AND",28),("emit","DFF",35),("delay","DFF",43))


def _template(kind):
    return template_for(kind,packed=True,folded=True)


def _position(bit):
    return (0 if bit<32 else _EAST,9+8*min(bit,63-bit),_Z,bit>=32)


def _column(bit):
    return 24+4*(min(bit,63-bit)%8)


def _xyz(p):
    return p.x,p.y,p.z


def counter_ports(origin):
    """Original three input and sixty-six output contacts, all facing south."""
    def pin(x,y):
        return origin.offset(x,y,SIZE.z-1)

    inputs = {name:(pin(x,1),) for name,x in (("clk",74),("rst",66),("request_ticket",58))}
    bits = []
    for i in range(64):
        x,y,_,flipped = _position(i)
        bits.append(pin(x-_column(i) if flipped else x+_column(i),y))
    return inputs,dict(value=tuple(bits),cleared_valid=(pin(22,1),),cleared_ticket=(pin(50,1),))


def _step(a,b):
    return 1 if b>a else -1


def _span(a,b):
    return range(a,b+_step(a,b),_step(a,b))


def _spacing(a,b,maximum=12):
    if a==b:
        return [a]
    hops = (abs(a-b)+maximum-1)//maximum
    return [a+(b-a)*i//hops for i in range(hops+1)]


def _delays(hot,delay=None):
    if delay is None:
        return dict.fromkeys(hot,1)
    count = len(hot)
    if not count<=delay<=4*count:
        raise ValueError("insufficient legal repeater capacity")
    return {slot:(i+1)*delay//count-i*delay//count for i,slot in enumerate(hot)}


class _Tile:
    def __init__(self):
        self.blocks = {}
        self.probes = {}
        self.cells = {}

    def put(self,p,state):
        old = self.blocks.setdefault(p,state)
        if old==state:
            return
        if old.name==state.name==DUST.name:
            # The foot of the descending carry and reset joins the
            # horizontal rail. Retain each explicitly climbing wire arm.
            props = dict(old.properties)
            props.update({k:v for k,v in state.properties if v=="up"})
            self.blocks[p] = BlockState.of(DUST.name,**props)
            return
        raise ValueError(f"conflicting time counter positions at {p}")

    def cell(self,key,kind,x):
        origin = Vec3(x,-1,0)
        spec = _template(kind)
        self.cells[key] = kind,_xyz(origin),False
        for op in spec.emitter(origin,key):
            self.put(_xyz(op.pos),op.block)
        for name,offset in spec.pins.items():
            self.probes[key+"."+name] = _xyz(origin.offset(*_xyz(offset)))

    def append(self,other,x0,y0,z0,flip=False,*,tag=""):
        palette = {b:_pose_block(b,flip,0) for b in set(other.blocks.values())}

        def move(p):
            x,y,z = p
            return x0-x if flip else x0+x,y+y0,z+z0

        for p,state in other.blocks.items():
            self.put(move(p),palette[state])
        self.probes.update({tag+k:move(p) for k,p in other.probes.items()})
        for key,(kind,p,mirror) in other.cells.items():
            self.cells[tag+key] = kind,move(p),mirror!=flip

    def wire(self,coords,hot):
        points = [Vec3(*p) for p in coords]
        if not isinstance(hot,dict):
            hot = dict.fromkeys(hot,1)
        for i,pt in enumerate(points):
            if i in hot:
                a,b = points[i-1],points[i+1]
                if a.y!=pt.y or b.y!=pt.y or (pt.x-a.x,pt.z-a.z)!=(b.x-pt.x,b.z-pt.z):
                    raise ValueError("counter diode placed on a corner or stair")
                state = repeater(_DIRECTION[pt.x-a.x,pt.z-a.z],delay=hot[i])
            else:
                state = _wire_for_point(points,i)
            self.put((pt.x,pt.y-1,pt.z),SUPPORT)
            self.put(_xyz(pt),state)

    def lead(self,x,depth,*,out=True,offset=0,height=3,delay=None):
        sign = 1 if height>0 else -1
        coords = [(x,offset+sign*max(0,z+abs(height)-depth),z) for z in range(depth+1)]
        hot = _delays(_spacing(1,depth-abs(height)-1),delay)
        if not out:
            coords.reverse()
            hot = {depth-i:value for i,value in hot.items()}
        self.wire(coords,hot)

    def rail(self,depth,source,sinks,hot):
        for side in (-1,1):
            pins = sorted((k for k in sinks if (k-source)*side>0),reverse=side<0)
            if not pins:
                continue
            if any(p in hot for p in pins):
                raise ValueError("repeater at counter junction")
            line = [(x,3,depth) for x in _span(source,pins[-1])]
            self.wire(line,{i:1 for i,(x,_,_) in enumerate(line) if x in hot})

    def bus(self,depth,src,sinks,hot,*,delta=0):
        self.lead(src,depth,offset=-delta,height=3+delta)
        self.rail(depth,src,sinks,hot)
        for p in sinks:
            self.lead(p,depth,out=False)

    def local_clock(self):
        hot = (59,50,40,31,21,15)
        self.rail(_CLOCK,60,(14,37,45),hot)
        for x in (14,37,45):
            self.lead(x,_CLOCK,out=False,delay=9-sum(i>x for i in hot))

    def advance(self,delta=8,*,overpass=False):
        # A continuous diode path carries each pulse up or down one
        # complete stage. The entrance rises over the raw reset lead.
        arc = [(60,3+(max(0,min(3,20-z,z-7)) if overpass else 0),z)
               for z in _span(_CLOCK,5)]
        arc.extend((x,3,5) for x in range(61,73))
        sign = 1 if delta>0 else -1
        arc.extend((72,3+sign*min(8,max(0,z-7)),z) for z in range(6,_CLOCK+1))
        arc.extend((x,3+delta,_CLOCK) for x in range(71,59,-1))
        slots = ({(60,z) for z in (26,21,16,11,6)} | {(x,5) for x in (61,66,71)}
                 | {(72,z) for z in (6,17,22,26)} | {(x,_CLOCK) for x in (71,66,61)})
        hot = [i for i,(x,y,z) in enumerate(arc) if (x,z) in slots]
        self.wire(arc,_delays(hot,PROFILE_56))


def _bit(i):
    t = _Tile()
    delta = 8 if i<32 else -8
    for role,kind,x in _CELLS:
        t.cell(role,kind,x)
    t.local_clock()
    if i not in (31,63):
        t.advance(delta)
    t.bus(7,9,(12,),(10,))
    t.bus(12,25,(4,),(24,14,5))
    t.lead(16,17)
    t.rail(17,16,(0,19,28),(15,7,1,17,24,27))
    for x in (19,28):
        t.lead(x,17,out=False)
    t.wire([(0,max(0,20-z),z) for z in range(17,27)],(5,))
    t.bus(22,32,(35,),(33,))
    # The first carry is true. The two incoming rails at bit 32 have
    # already crossed the top of the stacks instead of climbing.
    if i in (0,32):
        if i==0:
            t.put((40,3,_CARRY),REDSTONE_BLOCK)
            t.put((39,3,_CARRY),DUST)
            t.put((39,2,_CARRY),SUPPORT)
        t.rail(_CARRY,39,(23,30),(38,31,24))
        for x in (23,30):
            t.lead(x,_CARRY,out=False)
    else:
        t.bus(_CARRY,39,(23,30),(38,31,24),delta=delta)
    if i==32:
        t.rail(_RESET,47,(7,43),(46,39,29,19,10))
        for x in (7,43):
            t.lead(x,_RESET,out=False)
    else:
        t.bus(_RESET,47,(7,43),(46,39,29,19,10),delta=delta)
    return t


def _crossing():
    t = _Tile()
    arc = ([(60,3,z) for z in range(27,32)]+[(x,3,31) for x in range(61,109)]
           +[(108,3,z) for z in range(30,26,-1)])
    hot = [i for i,(x,_,z) in enumerate(arc) if z in (28,30) or z==31 and x in range(61,108,4)]
    t.wire(arc,_delays(hot,64))
    for source,depth in ((39,_CARRY),(47,_RESET)):
        dest = _EAST-source
        rise = depth-15
        arc = [(source,min(9,max(0,z-rise)),z) for z in range(depth+1)]
        arc.extend((x,max(3,9-max(0,x-dest+8)),depth) for x in range(source+1,dest+1))
        first = _spacing(1,rise-1)+[depth-4,depth-1]
        second = [depth+x-source for x in _spacing(source+1,dest-9)+[dest-1]]
        t.wire(arc,first+second)
    return t


def _header():
    t = _Tile()
    t.cell("valid","DFF",43)
    t.cell("ticket","DFF",35)
    t.advance(overpass=True)

    def incoming(name,x,z,total):
        length = _EDGE-z
        line = [(x,max(0,i+3-length),_EDGE-i) for i in range(length+1)]
        t.wire(line,_delays(_spacing(1,length-4),total))
        t.probes[name] = x,0,_EDGE

    incoming("clk",74,27,15)
    t.rail(27,74,(60,),(73,61))
    t.rail(_CLOCK,60,(37,45),(59,50,40))
    t.lead(45,27,out=False,delay=7)
    arc = [(37,max(0,z-24),z) for z in range(27,-1,-1)]
    t.wire(arc,_delays([27-i for i in _spacing(1,23,4)],21))
    for x,z,d,name in ((66,14,21,"rst"),(58,8,45,"request_ticket")):
        incoming(name,x,z,d)
        t.rail(z,x,(x-23,),(x-1,x-11,x-22))
        t.lead(x-23,z,out=False)

    # Take the valid reply from the level section before the reset
    # rises to bit zero. The separate ticket path does not drive the count.
    row = [(47,0,36),(46,0,36)]
    row.extend((x,min(3,max(0,45-x)),36) for x in range(45,-1,-1))
    row.extend((0,max(0,39-z),z) for z in range(37,44))
    t.wire(row,[47-x for x in (46,41,31,21,11,1)]+[52])
    row = [(39,0,z) for z in range(44)]+[(x,0,43) for x in range(38,27,-1)]
    t.wire(row,[1,11,21,31,41,44,53])
    _outward(t,0,43,22,VALID_TICKS-44,"cleared_valid")
    _outward(t,28,43,50,TICKET_TICKS-55,"cleared_ticket")
    return t


def _trace(x0,start,x_end,rows,reach):
    edge = 172
    north = edge-reach
    line = [(x0,0,z) for z in _span(start,edge)]
    z = edge
    for i in range(rows-1):
        x = x0+2*i
        endpoint = north if z==edge else edge
        line.extend(((x+1,0,z),(x+2,0,z)))
        step = _step(z,endpoint)
        line.extend((x+2,0,q) for q in range(z+step,endpoint+step,step))
        z = endpoint
    if z!=edge or x0+2*(rows-1)>=x_end:
        raise ValueError("missing room at timing lead exit")
    line.extend((x,0,edge) for x in range(x0+2*(rows-1)+1,x_end+1))
    line.extend((x_end,0,q) for q in range(edge+1,_EDGE+1))
    return line


def _outward(tile,x,start,target,delay,name):
    """Keep the final 28 blocks straight and reserve dust for every corner."""
    for rows in (1,3,5,7,9,11):
        spare = (delay+3)//4+4+rows*2-_EDGE+start-target+x
        reach = 6 if rows==1 else min(100,max(6,(spare+rows-2)//(rows-1)))
        line = _trace(x,start,target,rows,reach)
        available = [i for i in range(1,len(line)-1) if line[i-1][0]==line[i+1][0]
                     or line[i-1][2]==line[i+1][2]]
        count = max((delay+3)//4,2+(len(line)-1)//9)
        if len(available)<count or count>delay:
            continue
        hot = [available[i*(len(available)-1)//(count-1)] for i in range(count)]
        if max(b-a for a,b in zip(hot,hot[1:]))>13:
            continue
        tile.wire(line,_delays(hot,delay))
        tile.probes[name] = target,0,_EDGE
        return
    raise ValueError("unachievable matched output delay")


def _build():
    t = _Tile()
    for i in range(64):
        section = _bit(i)
        # A reset sample takes 26 ticks. Stages are spaced 56 ticks
        # except for one 64-tick crossing. Each Q requires seven ticks
        # to launch and six more to get to the beginning of this lead.
        arrival = 26+(i+1)*PROFILE_56+8*(i>=32)+7+6
        _outward(section,0,26,_column(i),PUBLICATION_TICKS-arrival,"value")
        t.append(section,*_position(i),tag=f"{i}/")
    t.append(_crossing(),0,257,_Z)
    t.append(_header(),0,1,_Z,tag="gate/")
    return t


def _canonical(tile):
    ids = {}
    records = bytearray()
    for (x,y,z),state in sorted(tile.blocks.items()):
        if not (0<=x<SIZE.x and 0<=y<SIZE.y and 0<=z<SIZE.z):
            raise ValueError("binary counter leaves the declared box")
        records.extend(RECORD.pack(x,y,z,ids.setdefault(state,len(ids))))
    head = dict(format="shama-binary-clock-v1",top=TOP,assigned=len(tile.blocks),
                min=[0,0,0],max=[SIZE.x-1,SIZE.y-1,SIZE.z-1],cells=tile.cells,
                pins=tile.probes,palette=[dict(name=s.name,properties=dict(s.properties)) for s in ids])
    encoded = json.dumps(head,sort_keys=True,separators=(",",":")).encode()+b"\n"
    return encoded+records


def _inventory(tile):
    """Verify every cell block and its true reflected orientation."""
    used = set()
    for name,(kind,point,flip) in tile.cells.items():
        x,y,z = point
        spec = _template(kind)
        def position(p):
            return x-p.x if flip else x+p.x,y+p.y,z+p.z

        for op in spec.emitter(Vec3(0,0,0),name):
            key = position(op.pos)
            if key in used or tile.blocks.get(key)!=_pose_block(op.block,flip,0):
                raise ValueError(f"overlapping or changed counter cell {name}")
            used.add(key)
        for pin,delta in spec.pins.items():
            if tile.probes[name+"."+pin]!=position(delta):
                raise ValueError(f"misplaced counter pin {name}.{pin}")
    return used


@dataclass(frozen=True)
class _Design:
    layout: bytes
    fingerprint: str
    proof: str
    cells: tuple
    probes: tuple
    cell_blocks: frozenset


@lru_cache(maxsize=1)
def _design():
    from .binary_timing import trace_counter
    tile = _build()
    body = _canonical(tile)
    digest = sha256(body).hexdigest()
    if digest!=_GEOMETRY_SHA256 or len(tile.blocks)!=LITERAL_BLOCKS:
        raise ValueError("binary timer changed since native timing validation")
    cells = _inventory(tile)
    verified = trace_counter(tile,cells)
    return _Design(lzma.compress(body,preset=3),digest,json.dumps(verified,sort_keys=True),
                   tuple(tile.cells.items()),tuple(tile.probes.items()),frozenset(cells))


@lru_cache(maxsize=1)
def _short_interval():
    """Keep the 56 tick spatial stage spacing while overlapping pulses.

    Pulse i+1 follows pulse i by 42 ticks on every wire. Recalculate
    every feedback setup and same-wave hold using that actual interval.
    """
    from .binary_timing import trace_counter
    tile = _build()
    if sha256(_canonical(tile)).hexdigest()!=_design().fingerprint:
        raise ValueError("timer recheck differs from the emitted geometry")
    return json.dumps(trace_counter(tile,_inventory(tile),period=PROFILE_42),sort_keys=True)


def _records():
    meta,data = lzma.decompress(_design().layout).split(b"\n",1)
    palette = [BlockState.of(v["name"],**v["properties"]) for v in json.loads(meta)["palette"]]
    for x,y,z,code in RECORD.iter_unpack(data):
        yield x,y,z,palette[code]


def emit_binary_counter(origin,component="raw-counter") -> Iterator[Placement]:
    """Emit only supported redstone components, including both reset replies."""
    validate_position(origin)
    validate_position(origin.offset(SIZE.x-1,SIZE.y-1,SIZE.z-1))
    for x,y,z,state in _records():
        yield Placement(origin.offset(x,y,z),state,component)


@dataclass(frozen=True)
class BinaryCounterPartition:
    """A qualified physical macro for the unchanged mapped timer interface."""

    mapped: Path
    source_identity: tuple
    source_digest: str
    source_cells: int
    origin: Vec3
    surface_y: int
    maximum_y: int

    top = TOP
    literal_blocks = LITERAL_BLOCKS
    raw_period_ticks: int = PROFILE_56

    @property
    def bounds(self):
        return Box(self.origin,self.origin.offset(SIZE.x-1,SIZE.y-1,SIZE.z-1))

    @property
    def translation(self):
        return self.origin

    @property
    def layout(self):
        return _design().layout

    @property
    def metadata(self):
        return json.loads(lzma.decompress(self.layout).split(b"\n",1)[0])

    @property
    def input_ports(self):
        return counter_ports(self.origin)[0]

    @property
    def output_ports(self):
        return counter_ports(self.origin)[1]

    @property
    def cell_types(self):
        return {k:kind for k,(kind,p,flip) in _design().cells}

    @property
    def cell_origins(self):
        return {k:self.origin.offset(*p) for k,(kind,p,flip) in _design().cells}

    @property
    def reflected_cells(self):
        return frozenset(k for k,(kind,p,flip) in _design().cells if flip)

    @property
    def probes(self):
        return {k:self.origin.offset(*p) for k,p in _design().probes}

    def audit(self):
        if (_identity(self.mapped)!=self.source_identity
                or sha256(self.mapped.read_bytes()).hexdigest()!=self.source_digest
                or _identity(self.mapped)!=self.source_identity):
            raise ValueError("binary counter source changed after mapping")
        box = self.bounds
        validate_position(box.min)
        validate_position(box.max)
        if not -64<=self.surface_y<box.min.y<=box.max.y<=self.maximum_y<=319:
            raise ValueError("binary timer leaves its build-height envelope")
        points = [p for ports in (self.input_ports,self.output_ports) for bus in ports.values() for p in bus]
        if len(set(points))!=69 or any(p.z!=box.max.z for p in points):
            raise ValueError("missing or aliased binary timer pin")
        if type(self.raw_period_ticks) is not int or self.raw_period_ticks not in (PROFILE_56,PROFILE_42):
            raise ValueError("unknown binary counter interval")
        if self.raw_period_ticks==PROFILE_42:
            _short_interval()
        if _design().fingerprint!=_GEOMETRY_SHA256:
            raise ValueError("unrecognized binary timer")

    def translated(self,offset):
        moved = replace(self,origin=self.origin.offset(*_xyz(offset)),
                        surface_y=self.surface_y+offset.y,maximum_y=self.maximum_y+offset.y)
        moved.audit()
        return moved

    def routing_interfaces(self):
        self.audit()
        box = self.bounds
        points = [p for ports in (self.input_ports,self.output_ports) for bus in ports.values() for p in bus]
        blocks = tuple(op for p in points for op in (
            Placement(p.offset(dy=-1),SUPPORT,"binary-counter-port"),
            Placement(p,DUST,"binary-counter-port")))
        return RoutingInterfaces(dict.fromkeys(points,("south",)),blocks,
                                 dict.fromkeys(points,box),(box,),self.surface_y+1)

    def iter_placements(self,*,component="raw-counter"):
        self.audit()
        yield from emit_binary_counter(self.origin,component=component)
        self.audit()

    def add_footprint(self,footprint):
        self.audit()
        footprint.add_packed(self.layout,self.metadata,self.origin,RECORD)

    def _native_cell_inventory(self):
        cells = {self.origin.offset(*p) for p in _design().cell_blocks}
        return cells,Counter(self.cell_types.values()),len(cells)

    def native_cell_counts(self):
        kinds = Counter(self.cell_types.values())
        blocks = len(_design().cell_blocks)
        return dict(cells=sum(kinds.values()),cell_types=dict(kinds),physical_native_cells=sum(kinds.values()),
                    literal_cell_placements=blocks,literal_unique_cell_blocks=blocks)

    def publication(self):
        """Return a new receipt from the immutable, electrically traced geometry."""
        self.audit()
        geometry = _design()
        return dict(layout=sha256(geometry.layout).hexdigest(),geometry_sha256=geometry.fingerprint,
                    **json.loads(geometry.proof if self.raw_period_ticks==PROFILE_56 else _short_interval()))

    def manifest(self):
        proof = self.publication()
        return dict(top=self.top,strategy="native-pipelined-binary-counter",bounds=asdict(self.bounds),
                    cell_count=len(self.cell_types),mapped_cell_count=self.source_cells,
                    mapped_source_sha256=self.source_digest,layout_sha256=proof["layout"],
                    literal_blocks=self.literal_blocks,net_count=proof["drivers"],
                    input_ports={k:[asdict(p) for p in bus] for k,bus in self.input_ports.items()},
                    output_ports={k:[asdict(p) for p in bus] for k,bus in self.output_ports.items()},
                    publication=proof,complete_machine_runtime_verified=False,
                    native_timing=dict(raw_period_redstone_ticks=self.raw_period_ticks,raw_high_redstone_ticks=self.raw_period_ticks//2,
                        sample_clock_relative_redstone_ticks={"cleared_ticket/C":15,"value":3703,
                            "cleared_valid":3922,"cleared_ticket":3843},
                        routed_warm_raw_counter_input_redstone_ticks={"cleared_valid/C":26,
                            "value":PUBLICATION_TICKS,"cleared_valid":VALID_TICKS,"cleared_ticket":TICKET_TICKS}))

    def resource_counts(self):
        cells,kinds,occupied = self._native_cell_inventory()
        chunks = set()
        wires = 0
        for item in self.iter_placements():
            if item.pos not in cells:
                chunks.add((item.pos.x//16,item.pos.z//16))
                wires += 1
        if wires+occupied!=self.literal_blocks:
            raise ValueError("binary timer native cell inventory changed")
        regions = {(x//32,z//32) for x,z in chunks}
        return {**self.manifest(),**self.native_cell_counts(),
                "exact_child_route_chunks":len(chunks),
                "routing":dict(minimum_route_chunks=len(chunks),
                    minimum_route_region_bytes=4096*len(chunks)+8192*len(regions),
                    minimum_emitted_route_placements=wires,
                    maximum_single_net_delay_lower_bound_redstone_ticks=0)}


def place_binary_counter(mapped,*,origin=Vec3(0,-60,0),surface_y=-61,maximum_y=285,raw_period_ticks=PROFILE_56):
    """Check the complete original timer map before selecting the binary macro."""
    path = Path(mapped).resolve()
    identity = _identity(path)
    module,source = load_mapped_module(path,TOP)
    roles = _counter_cells(module)
    result = BinaryCounterPartition(path,identity,source["container_sha256"],len(roles),
                                     origin,surface_y,maximum_y,raw_period_ticks)
    result.audit()
    return result
