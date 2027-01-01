"""Source-bound physical implementation of the two-clock input capture ring.

Only the original compact mapped capture graph is accepted. The graph and
the actual emitted conductors are checked separately. Both the general
register analysis and the mailbox-specific setup and hold analysis use the
same measured routes, with no generated clocks or substituted observations.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from functools import lru_cache
from hashlib import sha256
import json
import lzma
from pathlib import Path

from ..model import Box, Placement, Vec3
from ..worldio import validate_position
from .capture_wiring import assemble, WIDTH, HEIGHT, DEPTH, COUNT, RECORD
from .interfaces import RoutingInterfaces
from .memory import DUST, SUPPORT
from .partition_planner import Graph, load_mapped_module
from .pulse import rotate_block
from .route_timing import RouteDelay, input_clock_loads

TOP = "shama_input_capture"
_GRAPH = "91d196929bc195deae25f8e82f473f0166a552e7ef748dbc9dabf62d1ec26ad8"
_LAYOUT = "26a92a20fb24a9282e845d413c3e0c3eef6e23e38e37dceb73661531ca390031"
_DELAYS = "039d8908189e5c4c0cfbbe085caa33e8c96033b6a976fc33320b8b9db992606a"


def _encoded(value):
    return json.dumps(value,sort_keys=True,separators=(",",":")).encode()


def _digest(value):
    return sha256(_encoded(value)).hexdigest()


def _identity(path):
    info = path.stat()
    return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns


def _mapped(path):
    module,source = load_mapped_module(path,TOP)
    # Source location and generated cell names may differ between builds.
    # Scalar pin bindings, register labels, synthesis parameters, initial
    # states, clock identities and public vector ordering may not differ.
    normalized = dict(
        ports={k:(v["direction"],v["bits"]) for k,v in module["ports"].items()},
        cells=[(v["type"],v["connections"],v.get("parameters",{})) for v in module["cells"].values()],
        roles={k:v["bits"] for k,v in module["netnames"].items() if not k.startswith("$")},
        initials=sorted((v["bits"],v["attributes"]["init"]) for v in module["netnames"].values()
                        if "init" in v.get("attributes",{})))
    if _digest(normalized)!=_GRAPH:
        raise ValueError("the capture matrix requires the complete original compact capture graph")
    return module,source


class _MatrixRoutes:
    """Bind measured, traced arrivals to original named graph endpoints."""
    __slots__ = ("_plan_key","_rows","plan")

    def __init__(self,path,source,measurements):
        graph = Graph.read(path,TOP)
        if graph.source!=source or graph.constants or graph.cell_count!=3524:
            raise ValueError("unmatched capture source or unsupported tie")
        if _digest(sorted(((str(k),pin),value) for (k,pin),value in measurements.items()))!=_DELAYS:
            raise ValueError("unqualified input capture delay inventory")
        drivers = {signal.source.entity:bit for bit,signal in graph.signals.items()}
        uses = sum(len(signal.sinks) for signal in graph.signals.values())
        self.plan = dict(direct_capture=True,source=source,entities=graph.entities,
                         signals=[dict(bit=b,source=s.source.record(),sinks=[p.record() for p in s.sinks])
                                  for b,s in graph.signals.items()],
                         constants=[],summary=dict(original_sink_uses=uses))
        self._plan_key = _digest(self.plan)
        deliveries = []
        for bit,signal in graph.signals.items():
            for end in signal.sinks:
                entity = graph.entities[end.entity]
                endpoint = ((drivers[end.entity],end.pin) if entity["kind"]=="cell"
                            else (end.pin,end.index))
                clock = end.pin=="C" and entity.get("cell_type")=="DFF"
                deliveries.append(RouteDelay(bit,signal.source,end,clock,measurements[endpoint],0,0))
        self._rows = tuple(deliveries)
        if len(deliveries)!=len(measurements) or len(measurements)!=9295:
            raise ValueError("capture timing left a native pin uncovered")

    def iter_route_delays(self,plan,*,clock_inputs_only=False):
        if plan is not self.plan or _digest(plan)!=self._plan_key:
            raise ValueError("changed capture plan in physical timing analysis")
        for row in self._rows:
            if row.is_clock or not clock_inputs_only:
                yield row


@dataclass(frozen=True)
class _Proof:
    path: Path
    identity: tuple
    source_digest: str
    packed: bytes = field(repr=False)
    palette: tuple
    cells: tuple = field(repr=False)
    contacts: tuple
    clock_loads: tuple
    timing: bytes = field(repr=False)
    inventory: bytes
    counts: bytes
    projection: tuple = field(repr=False)


def _geometry(records,palette):
    colors = [dict(name=b.name,properties=dict(b.properties)) for b in palette]
    if (len(records)!=COUNT*RECORD.size
            or sha256(_encoded(colors)+records).hexdigest()!=_LAYOUT):
        raise ValueError("capture matrix differs from the native geometry")


def _projection(records):
    """Project actual placed positions, before any rotation or chunk rounding."""
    rows = [bytearray(WIDTH) for _ in range(DEPTH)]
    for x,y,z,k in RECORD.iter_unpack(records):
        rows[z][x] = 1
    intervals = []
    for z,line in enumerate(rows):
        start = line.find(b"\x01")
        while start>=0:
            end = line.find(b"\x00",start)
            if end<0:
                end = WIDTH
            intervals.append((z,start,end-1))
            start = line.find(b"\x01",end)
    return tuple(intervals)


@lru_cache(maxsize=2)
def _build(path,identity):
    from ..resource_accounting import native_cell_inventory
    from .capture_timing import analyze_capture_timing
    from .register_timing import analyze_register_timing
    module,source = _mapped(path)
    records,palette,cells,face,delays,inventory = assemble(module)
    _geometry(records,palette)
    routes = _MatrixRoutes(path,source,delays)
    timing = analyze_register_timing(routes.plan,routes,period_ticks=70,include_transfers=True)
    timing["mailboxes"] = detail = analyze_capture_timing(routes.plan,routes,module=module)
    if (not detail["hold_ok"] or not detail["controls_ok"] or detail["control_faults"]
            or timing["registers"]!=1156 or timing["unsupported_cells"] or timing["generated_clock_domains"]
            or any(d["clock_skew_ticks"] for d in timing["domains"])):
        raise ValueError("unqualified capture clocks or mailbox authority")
    clocks = input_clock_loads(routes.plan,routes)
    if clocks!={("clk",0):(199,1027),("queue_clk",0):(191,129)}:
        raise ValueError("capture clock tree changed")
    counts = native_cell_inventory(Counter((k,False,True,True) for _,k in cells.values()))
    if counts["literal_unique_cell_blocks"]!=inventory["native_blocks"]:
        raise ValueError("capture cell inventory mismatch")
    contacts = tuple((v["direction"],name,tuple(face[name,i] for i in range(len(v["bits"]))))
                     for name,v in sorted(module["ports"].items()))
    if _identity(path)!=identity or sha256(path.read_bytes()).hexdigest()!=source["container_sha256"]:
        raise ValueError("capture map changed during assembly")
    return _Proof(path,identity,source["container_sha256"],lzma.compress(records,preset=1),palette,
                  tuple(cells.items()),contacts,tuple(clocks.items()),_encoded(timing),
                  _encoded(inventory),_encoded(counts),_projection(records))


@dataclass(frozen=True)
class CaptureMatrix:
    _proof: _Proof = field(repr=False)
    origin: Vec3
    surface_y: int = -61
    maximum_y: int = 285
    turns: int = 0

    top = TOP
    circuit_blocks = COUNT
    literal_blocks = COUNT
    use_contours = False

    @property
    def bounds(self):
        x,z = (WIDTH,DEPTH) if self.turns==0 else (DEPTH,WIDTH)
        return Box(self.origin,self.origin.offset(x-1,HEIGHT-1,z-1))

    @property
    def collision_boxes(self):
        return (self.bounds,)

    def point(self,x,y,z):
        if self.turns==1:
            return self.origin.offset(DEPTH-1-z,y,x)
        if self.turns==3:
            return self.origin.offset(z,y,WIDTH-1-x)
        return self.origin.offset(x,y,z)

    def _ports(self,direction):
        return {key:tuple(self.point(*p) for p in points)
                for d,key,points in self._proof.contacts if d==direction}

    @property
    def input_ports(self):
        return self._ports("input")

    @property
    def output_ports(self):
        return self._ports("output")

    @property
    def cell_types(self):
        return {name:kind for name,(p,kind) in self._proof.cells}

    @property
    def cell_origins(self):
        return {name:self.point(*p) for name,(p,kind) in self._proof.cells}

    def turned(self,turns):
        """Rotate coordinates and all states around the same origin as SidePorts."""
        if self.turns or type(turns) is not int or turns not in (1,3):
            raise ValueError("turn the south capture face once to the west or east")
        box = self.bounds
        anchor = (Vec3(-box.max.z,box.min.y,box.min.x) if turns==1
                  else Vec3(box.min.z,box.min.y,-box.max.x))
        result = replace(self,origin=anchor,turns=turns)
        result.audit()
        return result

    def translated(self,delta):
        result = replace(self,origin=self.origin.offset(delta.x,delta.y,delta.z))
        result.audit()
        return result

    def audit(self):
        proof = self._proof
        if (_identity(proof.path)!=proof.identity or sha256(proof.path.read_bytes()).hexdigest()!=proof.source_digest
                or _identity(proof.path)!=proof.identity):
            raise ValueError("capture source changed after physical timing")
        box = self.bounds
        validate_position(box.min)
        validate_position(box.max)
        if type(self.turns) is not int or self.turns not in (0,1,3):
            raise ValueError("unsupported capture orientation")
        if not -64<=self.surface_y<box.min.y<=box.max.y<=self.maximum_y<=319:
            raise ValueError("capture matrix exceeds its reserved height")
        pins = {p for group in (self.input_ports,self.output_ports) for bus in group.values() for p in bus}
        if len(pins)!=85 or not all(p.z==box.max.z if not self.turns else
                                   p.x==(box.min.x if self.turns==1 else box.max.x) for p in pins):
            raise ValueError("capture matrix must retain every original port on the selected face")

    def input_clock_loads(self):
        self.audit()
        return dict(self._proof.clock_loads)

    def register_timing(self):
        self.audit()
        return json.loads(self._proof.timing)

    def native_cell_counts(self):
        self.audit()
        return json.loads(self._proof.counts)

    def routing_interfaces(self):
        self.audit()
        box = self.bounds
        side = {0:"south",1:"edge-west",3:"edge-east"}[self.turns]
        pins = [p for group in (self.input_ports,self.output_ports) for bus in group.values() for p in bus]
        blocks = tuple(op for p in pins for op in (Placement(p,DUST,"capture-port"),
                                                    Placement(p.offset(dy=-1),SUPPORT,"capture-port")))
        return RoutingInterfaces(dict.fromkeys(pins,(side,)),blocks,
                                 dict.fromkeys(pins,box),(box,),self.surface_y+1)

    def add_footprint(self,target):
        self.audit()
        for z,a,b in self._proof.projection:
            left,right = self.point(a,0,z),self.point(b,0,z)
            if self.turns:
                target.vertical(left.x,min(left.z,right.z),max(left.z,right.z))
            else:
                target.horizontal(left.z,left.x,right.x)

    def iter_placements(self,*,component=None):
        self.audit()
        records = lzma.decompress(self._proof.packed)
        _geometry(records,self._proof.palette)
        palette = tuple(rotate_block(s,self.turns) for s in self._proof.palette)
        for x,y,z,k in RECORD.iter_unpack(records):
            yield Placement(self.point(x,y,z),palette[k],component or "input-capture")
        self.audit()

    def manifest(self):
        self.audit()
        return dict(top=self.top,strategy="layered-input-capture",cell_count=len(self._proof.cells),
                    net_count=3553,routing_tracks=43,circuit_blocks=COUNT,bounds=asdict(self.bounds),
                    quarter_turns=self.turns,source_sha256=self._proof.source_digest,
                    layout_sha256=_LAYOUT,signal_audit=json.loads(self._proof.inventory),
                    input_ports={k:[asdict(p) for p in pins] for k,pins in self.input_ports.items()},
                    output_ports={k:[asdict(p) for p in pins] for k,pins in self.output_ports.items()},
                    complete_machine_runtime_verified=False)

    def resource_counts(self):
        from ..placement_footprint import ChunkFootprint
        footprint = ChunkFootprint()
        self.add_footprint(footprint)
        counts = self.native_cell_counts()
        total = footprint.report()["occupied_horizontal_chunks"]
        return {**self.manifest(),**counts,"exact_child_route_chunks":total,
                "routing":dict(minimum_route_chunks=total,
                    minimum_emitted_route_placements=COUNT-counts["literal_unique_cell_blocks"],
                    maximum_single_net_delay_lower_bound_redstone_ticks=0)}


def place_capture_matrix(mapped,*,origin=Vec3(0,-60,0),surface_y=-61,maximum_y=285):
    path = Path(mapped).resolve()
    proof = _build(path,_identity(path))
    result = CaptureMatrix(proof,origin,surface_y,maximum_y)
    result.audit()
    return result
