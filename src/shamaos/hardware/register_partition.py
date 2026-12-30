"""Physical CPU register file with shared data, feedback and debug taps.

Use the same circuit for every rigid pose. Its local clock and data arcs are
translation invariant. The shell recomputes the latency of every connection.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from functools import lru_cache

from ..model import Vec3
from ..register_links import TOP
from ..worldio import validate_position
from .interfaces import RoutingInterfaces
from .register_bank import RegisterBank


@lru_cache(maxsize=1)
def _template():
    return RegisterBank(Vec3(0, 0, 0), local_writes=True, centered_clock=True)


@lru_cache(maxsize=1)
def _inventory():
    bank = _template()
    profile = bank.profile()
    footprint = set()
    # Keep the full X/Z mask so sub-chunk translations can be re-counted.
    for block in bank.iter_placements():
        p = block.pos
        footprint.add((p.x, p.z))
    return profile, tuple(sorted(footprint))


@lru_cache(maxsize=1)
def _approach_blocks():
    """Keep the complete electrical halo of each exposed approach.

    The entire body remains a solid routing obstacle. Only a terminal's
    own straight lead may enter the box. Retain all blocks on that lead,
    their supports and neighboring positions, including vertical neighbors.
    """
    bank = _template()
    box = bank.bounds
    points = set()
    for p, (face,) in bank.access_faces().items():
        if face=="east":
            length = box.max.x-p.x
            dx,dz = 1,0
        else:
            length = p.z-box.min.z if face=="north" else box.max.z-p.z
            dx,dz = 0,-1 if face=="north" else 1
        for i in range(-1,length+2):
            for s in range(-1,2):
                x,z = p.x+dx*i+dz*s,p.z+dz*i+dx*s
                for y in range(p.y-2,p.y+3):
                    points.add((x,y,z))
    return tuple(item for item in bank.iter_placements()
                 if (item.pos.x,item.pos.y,item.pos.z) in points)


@dataclass(frozen=True)
class RegisterPartition(RegisterBank):
    surface_y: int = -61
    maximum_y: int = 287
    top = TOP

    def __post_init__(self):
        super().__post_init__()
        self.audit()

    def audit(self):
        if not (self.bits == 32 and self.local_writes and self.centered_clock):
            raise ValueError("physical CPU requires the complete matched shared-write register file")
        if not -64 <= self.surface_y < self.bounds.min.y <= self.bounds.max.y <= self.maximum_y <= 319:
            raise ValueError("CPU register file outside the above-grass component layers")
        validate_position(self.bounds.min)
        validate_position(self.bounds.max)

    def translated(self, offset):
        return replace(self, origin=self.origin.offset(offset.x, offset.y, offset.z))

    def input_clock_loads(self):
        return _template().input_clock_loads()

    def register_timing(self, *, period_ticks=None, include_transfers=True):
        return _template().register_timing(period_ticks=period_ticks, include_transfers=include_transfers)

    def routing_interfaces(self):
        access = self.access_faces()
        for port in ("read_a", "read_b", "read_d"):
            for p in self.output_ports[port]:
                access[p] = ("edge-east",)
        box = self.bounds
        x,y,z = self.origin.x,self.origin.y,self.origin.z
        blocks = tuple(replace(item,pos=item.pos.offset(x,y,z)) for item in _approach_blocks())
        return RoutingInterfaces(access,blocks,dict.fromkeys(access,box),(box,),self.surface_y+1)

    @property
    def south_landing(self):
        access = self.access_faces()
        x = sorted(p.x for p, face in access.items() if face != ("east",))
        split = x[(len(access)-1)//2]
        south = [p.x for p, face in access.items() if face == ("south",)]
        left = sum(column <= split for column in south)
        return self.bounds.max.z + 12 + 3*(max(left,len(south)-left)-1)

    def add_footprint(self, footprint):
        for x, z in _inventory()[1]:
            footprint.point(self.origin.x+x, self.origin.z+z)

    @property
    def circuit_blocks(self):
        return _inventory()[0]["literal_blocks"]

    def native_cell_counts(self):
        # Each writer includes its local return and shifted data wiring.
        groups = _inventory()[0]["groups"]
        native = sum(count for label, count in groups.items() if label not in ("clock", "source")
                     and not label.startswith("out_"))
        return dict(cells=480, physical_native_cells=480, cell_types={"REGISTER_3R":480},
                    literal_cell_placements=native, literal_unique_cell_blocks=native)

    def manifest(self):
        phase, count = self.input_clock_loads()["clk", 0]
        def pins(ports):
            return {name:[asdict(p) for p in bits] for name, bits in ports.items()}
        return dict(top=TOP, strategy="stacked-register-file", bounds=asdict(self.bounds),
                    literal_blocks=self.circuit_blocks, emitted_placements=self.circuit_blocks,
                    word_bits=32, writable_words=15, hardwired_zero=True, read_ports=3,
                    # 480 Q rows, 480 D receivers and 96 read outputs.
                    # Selects, broadcasts and the clock share one track per
                    # input. Six Q shifts run along their own bit slices.
                    net_count=2*count+96+241, routing_tracks=241+96+6*32+count,
                    cell_count=count, shared_write=True, local_round_shifts=6, clock_ticks=phase,
                    input_ports=pins(self.input_ports), output_ports=pins(self.output_ports),
                    complete_machine_runtime_verified=False)


def place_register_bank(*, surface_y=-61, maximum_y=287):
    start = _template().bounds.min
    return RegisterPartition(Vec3(-start.x, surface_y+1-start.y, -start.z),
                             local_writes=True, centered_clock=True,
                             surface_y=surface_y, maximum_y=maximum_y)
