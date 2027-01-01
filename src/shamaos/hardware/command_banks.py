"""Place the four GPU command memories across the graphics connector.

Rotate the entire stack-bank circuit about Y, including its locked
repeaters, isolated supplies and binary address rails. Interleave the
four decoder towers by staggering the storage planes in both Y and Z.
"""
from __future__ import annotations

from dataclasses import asdict,dataclass,replace
from functools import cached_property
from itertools import combinations

from ..model import Box,Vec3
from ..worldio import validate_position
from .contours import isolated
from .side_ports import _state
from .stack_bank import StackBank


QUEUES = tuple(f"u_gpu_queue_{i}" for i in range(4))


@dataclass(frozen=True)
class QueueBank:
    circuit: StackBank
    offset: Vec3 = Vec3(0,0,0)
    top = StackBank.top

    def __post_init__(self):
        if type(self.circuit) is not StackBank or not self.circuit.staggered:
            raise ValueError("a transverse queue needs a physical staggered memory bank")
        if not self.surface_y < self.bounds.min.y <= self.bounds.max.y <= self.maximum_y:
            raise ValueError("command bank leaves its above-grass envelope")
        validate_position(self.bounds.min)
        validate_position(self.bounds.max)

    @property
    def surface_y(self): return self.circuit.surface_y
    @property
    def maximum_y(self): return self.circuit.maximum_y
    @property
    def fabric(self): return self.circuit.fabric
    @property
    def origin(self): return self.bounds.min
    @property
    def circuit_blocks(self): return self.circuit.circuit_blocks
    @property
    def cell_types(self): return self.circuit.cell_types
    @property
    def cell_origins(self): return {k:self.point(p) for k,p in self.circuit.cell_origins.items()}

    def point(self,p):
        return self.offset.offset(-p.z,p.y,p.x)

    def box(self,b):
        a,c = self.point(b.min),self.point(b.max)
        return Box(Vec3(c.x,a.y,a.z),Vec3(a.x,c.y,c.z))

    def _block(self,op):
        return replace(op,pos=self.point(op.pos),block=_state(op.block,1))

    @cached_property
    def bounds(self):
        return self.box(self.circuit.bounds)

    @cached_property
    def collision_boxes(self):
        return tuple(map(self.box,self.circuit.collision_boxes))

    def isolated_from(self,other):
        return isolated(self.collision_boxes,getattr(other,"collision_boxes",(other.bounds,)))

    def _ports(self,ports):
        return {key:tuple(map(self.point,row)) for key,row in ports.items()}

    @cached_property
    def input_ports(self): return self._ports(self.circuit.input_ports)
    @cached_property
    def output_ports(self): return self._ports(self.circuit.output_ports)

    def translated(self,offset):
        return replace(self,offset=self.offset.offset(offset.x,offset.y,offset.z))

    def routing_interfaces(self):
        old = self.circuit.routing_interfaces()
        faces = {("north",):("edge-east",),("south",):("edge-west",)}
        return replace(old,access={self.point(p):faces[face] for p,face in old.access.items()},
                       obstacles=tuple(map(self._block,old.obstacles)),
                       endpoint_bounds={self.point(p):self.box(b) for p,b in old.endpoint_bounds.items()},
                       obstacle_bounds=tuple(map(self.box,old.obstacle_bounds)))

    def audit(self):
        self.circuit.audit()
        pins = {p for table in (self.input_ports,self.output_ports) for row in table.values() for p in row}
        if self.routing_interfaces().access.keys()!=pins:
            raise ValueError("a command bank lost a terminal")

    def native_cell_counts(self):
        return self.circuit.native_cell_counts()

    def manifest(self):
        data = self.circuit.manifest()
        data.update(bounds=asdict(self.bounds),quarter_turns=1,
                    input_ports={k:[asdict(p) for p in v] for k,v in self.input_ports.items()},
                    output_ports={k:[asdict(p) for p in v] for k,v in self.output_ports.items()},
                    constant_high={k:asdict(self.point(Vec3(**p))) for k,p in data["constant_high"].items()})
        return data

    def resource_counts(self):
        # Count the exact touched columns after rotation, including a
        # sub-chunk shift. The circuit and its decoder counts are unchanged.
        from ..placement_footprint import ChunkFootprint
        mask = ChunkFootprint()
        self.add_footprint(mask)
        result = self.circuit.resource_counts()
        result.update(self.manifest())
        counts = mask.report()
        result["routing"].update(minimum_route_chunks=counts["occupied_horizontal_chunks"],
                                 minimum_route_region_bytes=counts["minimum_anvil_bytes"],
                                 chunk_bound_method="complete transverse bank")
        return result

    def iter_placements(self,*,component=None):
        self.audit()
        yield from map(self._block,self.circuit.iter_placements(component=component))

    def add_footprint(self,target):
        # Round after translation. floor((dx-z)/16) = -floor((z+15-dx)/16).
        # Shift the local bank to the exact sub-chunk phase before using
        # its existing analytic data, decoder and tap projection.
        dx,dz = self.offset.x,self.offset.z
        sx,sz = dz%16,(15-dx)%16
        bx,bz = (dx+sz-15)//16,(dz-sx)//16
        class Projection:
            @staticmethod
            def point(x,z):
                target.point(16*(bx-z//16),16*(bz+x//16))
        self.circuit.translated(Vec3(sx,0,sz)).add_footprint(Projection())


def command_stack(parts):
    banks = tuple(parts[k] for k in QUEUES)
    if (any(type(q) is not QueueBank or q.circuit.words!=256 for q in banks)
            or any(not a.isolated_from(b) for a,b in combinations(banks,2))
            or any(len(q.routing_interfaces().access)!=73 for q in banks)):
        raise ValueError("the GPU requires four isolated 256-word command banks")
    return banks
