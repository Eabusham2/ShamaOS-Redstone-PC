"""Turn an audited, south-facing circuit onto an east or west connector.

The same transformation applies to every solid, stateful block, wire,
side attachment, terminal and keepout. Keep the sealed circuit in its
original coordinates and transform the emission as it streams out.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from functools import lru_cache

from ..model import Box, Vec3
from ..placement_footprint import ChunkFootprint
from ..worldio import validate_position
from .pulse import rotate_block


@lru_cache(maxsize=1024)
def _state(block,turns):
    return rotate_block(block,turns)


@dataclass(frozen=True)
class SidePorts:
    circuit: object
    turns: int
    offset: Vec3 = Vec3(0,0,0)

    def __post_init__(self):
        from ..bounded_checkpoint import FileBackedPartition
        if (type(self.circuit) is not FileBackedPartition or self.circuit.use_contours
                or type(self.turns) is not int or self.turns not in (1,3)):
            raise ValueError("a side connector needs a sealed, rectangular circuit and one quarter turn")
        if not self.surface_y < self.bounds.min.y <= self.bounds.max.y <= self.maximum_y:
            raise ValueError("turned component leaves its above-grass envelope")
        validate_position(self.bounds.min)
        validate_position(self.bounds.max)

    @property
    def top(self): return self.circuit.top
    @property
    def origin(self): return self.bounds.min
    @property
    def surface_y(self): return self.circuit.surface_y
    @property
    def maximum_y(self): return self.circuit.maximum_y
    @property
    def cell_types(self): return self.circuit.cell_types
    @property
    def cell_origins(self):
        return {name:self.point(p) for name,p in self.circuit.cell_origins.items()}
    @property
    def circuit_blocks(self): return self.circuit.circuit_blocks
    @property
    def _proof(self): return self.circuit._proof

    def input_clock_loads(self): return self.circuit.input_clock_loads()
    def register_timing(self): return self.circuit.register_timing()
    def native_cell_counts(self): return self.circuit.native_cell_counts()

    def point(self,p):
        sign = 1 if self.turns==1 else -1
        return self.offset.offset(-sign*p.z,p.y,sign*p.x)

    def box(self,b):
        a,c = self.point(b.min),self.point(b.max)
        return Box(Vec3(min(a.x,c.x),a.y,min(a.z,c.z)),Vec3(max(a.x,c.x),c.y,max(a.z,c.z)))

    @property
    def bounds(self): return self.box(self.circuit.bounds)

    def _ports(self,ports):
        return {key:tuple(map(self.point,pins)) for key,pins in ports.items()}

    @property
    def input_ports(self): return self._ports(self.circuit.input_ports)
    @property
    def output_ports(self): return self._ports(self.circuit.output_ports)

    def translated(self,delta):
        return replace(self,offset=self.offset.offset(delta.x,delta.y,delta.z))

    def manifest(self):
        result = self.circuit.manifest()
        result.update(bounds=asdict(self.bounds),quarter_turns=self.turns,
                      input_ports={name:list(map(asdict,row)) for name,row in self.input_ports.items()},
                      output_ports={name:list(map(asdict,row)) for name,row in self.output_ports.items()})
        return result

    def _block(self,op):
        return replace(op,pos=self.point(op.pos),block=_state(op.block,self.turns))

    def routing_interfaces(self):
        old = self.circuit.routing_interfaces()
        edge = "edge-west" if self.turns==1 else "edge-east"
        if (any(modes!=("south",) or p.z!=self.circuit.bounds.max.z for p,modes in old.access.items())
                or old.obstacle_bounds!=(self.circuit.bounds,)
                or any(owner!=self.circuit.bounds for owner in old.endpoint_bounds.values())):
            raise ValueError("an original pin left the common connector face")
        return replace(old,access={self.point(p):(edge,) for p in old.access},
                       obstacles=tuple(map(self._block,old.obstacles)),obstacle_bounds=(self.bounds,),
                       endpoint_bounds={self.point(p):self.box(b) for p,b in old.endpoint_bounds.items()})

    def audit(self):
        self.circuit.audit()
        ports = [p for group in (self.input_ports,self.output_ports) for row in group.values() for p in row]
        access = self.routing_interfaces().access
        edge = self.bounds.min.x if self.turns==1 else self.bounds.max.x
        if len(ports)!=len(access) or set(ports)!=access.keys() or any(p.x!=edge for p in ports):
            raise ValueError("turned component lost a connector pin")

    def iter_placements(self,*,component=None):
        self.audit()
        yield from map(self._block,self.circuit.iter_placements(component=component))

    def add_footprint(self,target):
        # Turn before rounding to chunk coordinates, including for
        # negative positions and a different placement of the same chip.
        sign = 1 if self.turns==1 else -1
        dx,dz = self.offset.x,self.offset.z

        class Project(ChunkFootprint):
            def point(self,x,z):
                target.point(dx-sign*z,dz+sign*x)

            def horizontal(self,z,start,end):
                target.vertical(dx-sign*z,dz+sign*start,dz+sign*end)

            def vertical(self,x,start,end):
                target.horizontal(dz+sign*x,dx-sign*start,dx-sign*end)

        self.circuit.add_footprint(Project())
