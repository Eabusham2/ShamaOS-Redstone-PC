"""A fixed-size, set-dominant repeater loop for each sampled control.

One diode admits a press. The loop feeds the held level back through
a subtract comparator until the receiving register acknowledges it.
A second diode isolates the output. No torches, scheduled host events
or clock-dependent chains are needed to retain an unacknowledged level.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace

from ..model import Box, Placement, Vec3
from ..worldio import validate_position
from .interfaces import RoutingInterfaces
from .memory import DUST, SUPPORT, comparator, repeater

PITCH = 4
CHANNELS = 27
SET_TICKS = 2
LOOP_TICKS = 3
CLEAR_TICKS = 6


def _lane():
    # Front terminals S and ACK face south. The held signal exits north.
    # The common node is (2,-2). The return diode points west into it.
    cells = {(0,0): DUST, (0,-1):repeater("north"), (0,-2):DUST, (1,-2):DUST}
    cells.update({(2,z):DUST for z in range(-9,-1)})
    cells[2,-8] = repeater("north")
    cells.update({(3,-5):DUST, (4,-5):DUST, (5,-5):repeater("east"),
                  (6,-5):comparator("east"), (7,-5):DUST, (8,-5):DUST,
                  (8,-4):DUST, (8,-3):DUST, (3,-2):repeater("west")})
    cells.update({(x,-2):DUST for x in range(4,9)})
    # Three input buffers give the side of the comparator full strength.
    cells.update({(12,z):DUST for z in range(-8,1)})
    cells[12,-1] = repeater("north")
    cells.update({(x,-8):DUST for x in range(6,12)})
    cells[9,-8] = repeater("west")
    cells[6,-7] = DUST
    cells[6,-6] = repeater("south")
    return tuple((x,z,block) for (x,z),block in cells.items())


CELLS = _lane()


@dataclass(frozen=True)
class InputLatchBank:
    origin: Vec3
    period_ticks: int
    surface_y: int
    maximum_y: int
    top = "shama_input_latch_bank"

    @property
    def bounds(self):
        return Box(self.origin,self.origin.offset(12,PITCH*(CHANNELS-1)+1,9))

    def _pins(self, x, z):
        return tuple(self.origin.offset(x,PITCH*i+1,z) for i in range(CHANNELS))

    @property
    def input_ports(self):
        samples, receipts = self._pins(0,9),self._pins(12,9)
        return dict(sample=samples[:-1],rst=samples[-1:],
                    feedback=receipts[:-1],feedback_reset=receipts[-1:])

    @property
    def output_ports(self):
        pins = self._pins(2,0)
        return dict(held=pins[:-1],held_reset=pins[-1:])

    @property
    def cell_origins(self):
        return {f"latch[{i}]":p.offset(dy=-1) for i,p in enumerate(self._pins(0,9))}

    @property
    def cell_types(self):
        return dict.fromkeys(self.cell_origins,"PANEL_LATCH")

    def audit(self):
        if type(self.period_ticks) is not int or self.period_ticks < 2*LOOP_TICKS:
            raise ValueError("input latch requires a complete feedback interval")
        if not -64 <= self.surface_y < self.origin.y <= self.bounds.max.y <= self.maximum_y <= 319:
            raise ValueError("input latches leave the permitted above-grass volume")
        validate_position(self.origin)
        validate_position(self.bounds.max)

    def translated(self, offset):
        result = replace(self,origin=self.origin.offset(offset.x,offset.y,offset.z))
        result.audit()
        return result

    def routing_interfaces(self):
        access = {p:(face,) for groups,face in ((self.input_ports,"south"),(self.output_ports,"north"))
                  for pts in groups.values() for p in pts}
        terminals = tuple(block for p in access for block in
                          (Placement(p,DUST,"latch-pin"),Placement(p.offset(dy=-1),SUPPORT,"latch-pin")))
        return RoutingInterfaces(access,terminals,dict.fromkeys(access,self.bounds),
                                 (self.bounds,),self.surface_y+1)

    @property
    def circuit_blocks(self):
        return 2*CHANNELS*len(CELLS)

    def iter_placements(self, *, component=None):
        self.audit()
        for i,p in enumerate(self._pins(0,9)):
            name = f"{component or self.top}:{i}"
            for x,z,state in CELLS:
                q = p.offset(x,0,z)
                yield Placement(q.offset(dy=-1),SUPPORT,name)
                yield Placement(q,state,name)

    def add_footprint(self, footprint):
        for x,z,_ in CELLS:
            footprint.point(self.origin.x+x,self.origin.z+9+z)

    def native_cell_counts(self):
        return dict(cells=CHANNELS, cell_types={"PANEL_LATCH":CHANNELS}, physical_native_cells=CHANNELS,
                    literal_cell_placements=self.circuit_blocks, literal_unique_cell_blocks=self.circuit_blocks)

    def manifest(self):
        return dict(top=self.top,strategy="acknowledged-input-latches",bounds=asdict(self.bounds),
                    cell_count=CHANNELS,net_count=3*CHANNELS,routing_tracks=0,
                    literal_blocks=self.circuit_blocks,emitted_placements=self.circuit_blocks,
                    input_ports={n:[asdict(p) for p in v] for n,v in self.input_ports.items()},
                    output_ports={n:[asdict(p) for p in v] for n,v in self.output_ports.items()},
                    timing=dict(set_ticks=SET_TICKS,loop_ticks=LOOP_TICKS,clear_ticks=CLEAR_TICKS,
                                period_ticks=self.period_ticks,native_runtime_verified=False),
                    complete_machine_runtime_verified=False,electrical_route_isolation_verified=False)


def place_input_latch_bank(*,period_ticks,surface_y=-61,maximum_y=287):
    bank = InputLatchBank(Vec3(0,surface_y+1,0),period_ticks,surface_y,maximum_y)
    bank.audit()
    return bank
