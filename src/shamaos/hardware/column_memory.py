"""Shared mismatch columns for direct-addressed, persistent memory.

Each binary row provides one active-high mismatch tower. Two subtract
comparators per layer block the bank-qualified read and write enables
until this row matches. The ordinary storage contacts and locked initial
image remain inside the standard three-block staggered grid.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from ..model import Placement, Vec3
from .binary_row_decoder import binary_row_address_ports, _mismatch
from .memory import DUST, SUPPORT, StaggeredMemoryBankSpec, comparator, repeater
from .memory_backbone import (
    StackedMemoryFabricSpec, StackedMemoryTileSpec, _tower, _wire_z, _inactive_and,
    _read_lead, _stacked_read_return, stacked_bank_origin, stacked_tile_ports,
)
from .memory_streaming import iter_memory_bank_ordered
from .routing import iter_stair
from .vertical_wiring import iter_helical_wire


def _cell(point, state, label):
    yield Placement(point.offset(dy=-1), SUPPORT, label)
    yield Placement(point, state, label)


@dataclass(frozen=True)
class ColumnTile(StackedMemoryTileSpec):
    bank: StaggeredMemoryBankSpec = StaggeredMemoryBankSpec()
    banks: int = 1
    layer_pitch: int = 12
    decoder_x_offset: int = -36

    column_decoder = True

    def __post_init__(self):
        super().__post_init__()
        if (type(self.bank) is not StaggeredMemoryBankSpec or self.bank.decoder_branches != 1
                or type(self.layer_pitch) is not int or self.layer_pitch != 12
                or type(self.bank.word_bits) is not int or self.bank.word_bits not in (8,16,32)
                or type(self.bank.words) is not int or not 1 <= self.bank.words <= 1024
                or type(self.banks) is not int
                or self.tail_words is not None and type(self.tail_words) is not int
                or type(self.decoder_x_offset) is not int or self.decoder_x_offset not in (-36,-56)):
            raise ValueError("unsupported column memory geometry")

    @property
    def control_shift(self):
        # Put the two qualified enable spines at X-17. The existing
        # bank select, unlock, read and return terminals translate together.
        return 81

    def ports(self, origin):
        address = binary_row_address_ports(origin,self,decoder_x=origin.x+self.decoder_x_offset)
        return replace(stacked_tile_ports(origin,self),row_select=(),row_address=address)


@dataclass(frozen=True)
class ColumnFabric(StackedMemoryFabricSpec):
    """Keep the original logical group/layer indexing in 160-block strips."""
    bank: StaggeredMemoryBankSpec = StaggeredMemoryBankSpec()
    bank_gap_x: int = 56
    layers: int = 22
    binary_rows: bool = True
    decoder_x_offset: int = -36
    column_stagger_z: int = 16
    column_decoder = True

    def __post_init__(self):
        ColumnTile(self.bank,self.layers,self.layer_pitch,decoder_x_offset=self.decoder_x_offset)
        if (type(self.across) is not bool or self.binary_rows is not True
                or type(self.total_bytes) is not int or type(self.banks_per_row) is not int
                or self.banks_per_row < 1 or self.group_count > self.banks_per_row
                or type(self.bank_gap_x) is not int or self.bank_gap_x < 56
                or type(self.bank_gap_z) is not int or self.bank_gap_z < 32
                or type(self.column_stagger_z) is not int or self.column_stagger_z!=16):
            raise ValueError("column memory needs a single aligned strip of binary tiles")

    def tile_spec(self, group):
        base = super().tile_spec(group)
        return ColumnTile(self.bank,base.banks,self.layer_pitch,base.tail_words,self.decoder_x_offset)


def rail_ticks(spec):
    """Serial diode counts over each complete address, data and enable rail."""
    last = spec.words*6
    address = len(range(-14,last-2,16))
    # An end refresh moved two blocks north still counts as one diode.
    data = max(len(range(8+phase,last+5,16)) for phase in (0,1))
    enable = len(range(-4,last+1,16))
    return address,data,enable


def column_trunk(origin, spec, point, component):
    """A parity-opposed refresh skips every side tap with 15 dust per span."""
    if type(spec) is not StaggeredMemoryBankSpec or spec.decoder_branches!=1:
        raise ValueError("column rails need single-decoder staggered storage")
    dx = point.x-origin.x
    if point.y == origin.y+6:
        dx -= 5
    elif point.y != origin.y:
        raise ValueError("unexpected column rail height")
    bit, remainder = divmod(dx,3)
    if not 0 <= bit < spec.word_bits or remainder:
        raise ValueError("unexpected data or return rail")
    south = repeater("south")
    first = 8+(bit&1)
    end = spec.words*6+4
    for z in range(-2,end+1):
        refresh = (z-first)%16==0
        # Keep the external terminal plain dust for a short final bank.
        if (end-first)%16==0 and end-z<=2:
            refresh = z==end-2
        yield from _cell(Vec3(point.x,point.y,origin.z+z),south if refresh else DUST,component)


def ordered_storage(origin, spec, initial=None, component="column-bank"):
    """Use the original slab order, image bits and storage-cell emitter."""
    yield from iter_memory_bank_ordered(origin,spec=spec,initial=initial,component=component,
                                        column_decoder=True)


def _decoder_row(start, address, row, label, extra):
    """Carry mismatch south, over the address rails and into one tower."""
    if len(address)==1:
        yield from _cell(start,DUST,label)
    else:
        yield from iter_helical_wire(start,12*(len(address)-1),signal_upward=False,
                                     quarter_turns=2,terminal_stub=False,component=label)
    yield from _mismatch(start,address,row,label)
    for dz in (1,2,3):
        yield from _cell(start.offset(dz=dz),repeater("south") if dz==1 else DUST,label)
    bridge = start.offset(dz=4)
    yield from iter_stair(bridge,bridge.offset(6,4),axis="x",signal_forward=True,component=label)
    for dx in range(7,11):
        yield from _cell(bridge.offset(dx,4),repeater("east") if dx==8 else DUST,label)
    yield from iter_stair(bridge.offset(11,4),bridge.offset(15),axis="x",signal_forward=True,component=label)
    for dx in range(16,21+extra):
        yield from _cell(bridge.offset(dx),repeater("east") if (dx-19)%16==0 and dx<20+extra else DUST,label)
    for dz in (3,2,1):
        yield from _cell(start.offset(20+extra,0,dz),repeater("north") if dz==1 else DUST,label)


def iter_column_decoder(origin, tile, component="column-decoder", *, address_bits=None):
    address = binary_row_address_ports(origin,tile,decoder_x=origin.x+tile.decoder_x_offset,
                                       address_bits=address_bits)
    if address[-1].y > 307 or origin.y-1 < -64:
        raise ValueError("column decoder outside the storage envelope")
    for i,pin in enumerate(address):
        for dz in range(pin.z-origin.z,3+6*(tile.words-1)+1):
            yield from _cell(Vec3(pin.x,pin.y,origin.z+dz),repeater("south") if (dz-2)%16==0 else DUST,
                             f"{component}:a{i}")
    for row in range(tile.words):
        yield from _decoder_row(origin.offset(tile.decoder_x_offset,0,3+6*row),address,row,
                                f"{component}:row{row}", -36-tile.decoder_x_offset)


def _row_gate(start, terminal, read, label):
    """Q = (bank AND enable) minus (address mismatch at strength 15)."""
    side = 1 if read else -1
    y = 7 if read else 3
    gate = start.offset(-15,y,2*side)
    yield from _cell(gate.offset(dz=-side),repeater("south" if read else "north"),label)
    yield from _cell(gate.offset(-1), repeater("east"), label)
    yield from _cell(gate, comparator("east"), label)
    yield from iter_stair(gate.offset(1),terminal,axis="x",signal_forward=True,component=label)


def _qualifiers(origin, tile, component):
    taps = tuple(3+12*i for i in range(tile.banks))
    yield from _tower(origin.offset(-33,0,-10),taps[-1],taps,component)
    yield from _read_lead(origin.offset(-46,4,-4),12,component)
    yield from _tower(origin.offset(-33,4,-4),taps[-1],taps,component)
    for bank in range(tile.banks):
        base = stacked_bank_origin(origin,tile,bank)
        count = tile.bank_spec(bank).words
        yield from _tower(base.offset(-43,0,-16),7,(3,7),component)
        for y,z in ((3,-10),(7,-4)):
            yield from _inactive_and(base.offset(-38,y-1,-16),component)
            yield from _cell(base.offset(-39,y,-16),DUST,component)
            yield from _wire_z(base.x-30,base.y+y,base.z+z,base.z-16,
                               facing="north",component=component)
            for dz in range(-16,6*count+1):
                yield from _cell(base.offset(-17,y,dz),
                                 repeater("south") if (dz+4)%16==0 else DUST,component)


def iter_column_backbone(origin,tile,component="column-control", *, include_read_return=True):
    taps = tuple(3+12*i for i in range(tile.banks))
    for bit in range(tile.bank.word_bits):
        base = origin.offset(bit*3,-3,-7)
        yield from _tower(base,taps[-1],taps,component,south_taps=True)
        for dy in taps:
            yield from _wire_z(base.x,base.y+dy,origin.z-4,origin.z-1,facing="south",component=component)
    yield from _qualifiers(origin,tile,component)
    for row in range(tile.words):
        center = origin.offset(dz=3+6*row)
        last = tile.banks-1
        if row>=tile.bank_spec(last).words:
            last -= 1
        yield from _tower(center.offset(-15),7+12*last,(),component)
        for bank in range(last+1):
            point = center.offset(dy=12*bank)
            for read in (False,True):
                yield from _row_gate(point,point.offset(-6,3,2 if read else -2),read,component)
    if include_read_return:
        yield from _stacked_read_return(origin,tile,component)
