"""Literal compact binary row decode, independent of generic gate-grid routes.

Address buses and isolated mismatch columns feed each native row input.
"""
from __future__ import annotations

from typing import Iterator

from ..model import BlockState, Box, Placement, Vec3
from .memory import DUST, SUPPORT, StaggeredMemoryBankSpec, comparator, repeater
from .memory_backbone import StackedMemoryTileSpec, stacked_tile_ports
from .routing import iter_stair
from .vertical_wiring import iter_helical_wire


def _branch_bits(tile: StackedMemoryTileSpec) -> int:
    if isinstance(tile.bank, StaggeredMemoryBankSpec):
        return tile.bank.decoder_branches.bit_length() - 1
    return 0


def binary_row_address_ports(origin: Vec3, tile: StackedMemoryTileSpec, *,
                             decoder_x: int, address_bits: int | None = None) -> tuple[Vec3, ...]:
    required = max(1, (tile.bank.words - 1).bit_length())
    bits = required if address_bits is None else address_bits
    if bits < required:
        raise ValueError("address width cannot represent every physical row")
    branches = _branch_bits(tile)
    if branches and bits <= branches:
        raise ValueError("hierarchical decoder requires at least two local rows per branch")
    rail_x = decoder_x + (24 if branches else 8)
    if tile.column_decoder and decoder_x!=origin.x+tile.decoder_x_offset:
        raise ValueError("column decoder must stay aligned with its row towers")
    # Keep address ingress outside the front bank control envelope.
    z = origin.z - (24 if tile.column_decoder else 8)
    return tuple(Vec3(rail_x, origin.y + bit * 12, z) for bit in range(bits))


def binary_row_decoder_bounds(origin: Vec3, tile: StackedMemoryTileSpec, *, decoder_x: int) -> Box:
    address = binary_row_address_ports(origin, tile, decoder_x=decoder_x)
    rows = stacked_tile_ports(origin, tile).row_select
    bounds = Box(Vec3(decoder_x - (4 if len(address) > 1 else 0), origin.y - 1, address[0].z),
                 Vec3(max(pin.x for pin in rows), max(address[-1].y, origin.y + 4), rows[-1].z + 4))
    if bounds.min.y < -64 or bounds.max.y > 307:
        raise ValueError("binary row decoder exceeds its Java routing height")
    return bounds


def binary_row_collision_bounds(origin: Vec3, tile: StackedMemoryTileSpec, *, decoder_x: int) -> tuple[Box, Box]:
    """Separate tall decode columns from low output bridges for packing.

    A single enclosing box incorrectly reserves the empty space above the
    bridges. These two conservative volumes contain every literal block,
    while allowing another fabric above a bridge and east of its columns.
    """
    bounds = binary_row_decoder_bounds(origin, tile, decoder_x=decoder_x)
    return (Box(bounds.min, Vec3(decoder_x + (24 if _branch_bits(tile) else 8), bounds.max.y, bounds.max.z)),
            Box(Vec3(decoder_x, origin.y - 1, origin.z + 3),
                Vec3(bounds.max.x, origin.y + 4, bounds.max.z)))


def binary_row_obstacle_bounds(origin: Vec3, tile: StackedMemoryTileSpec, *, decoder_x: int) -> tuple[Box, ...]:
    """Separate the narrow front buses from the dense decoder body.

    Keeping the gaps between address levels explicit allows enable leads to
    leave the native front controls without passing through a false solid wall.
    """
    address = binary_row_address_ports(origin, tile, decoder_x=decoder_x)
    rows = stacked_tile_ports(origin, tile).row_select
    body = binary_row_decoder_bounds(origin, tile, decoder_x=decoder_x)
    north = 4 if len(address) > 1 else 0
    body = Box(Vec3(body.min.x, body.min.y, rows[0].z - north), body.max)
    buses = tuple(Box(pin.offset(dy=-1), Vec3(pin.x, pin.y, rows[-1].z)) for pin in address)
    if not _branch_bits(tile):
        return (body, *buses)
    # Only the first branch helix protrudes north of the shared body.
    # Reserving the whole row width here would seal the read-enable exit.
    head = Box(Vec3(decoder_x + 12, body.min.y, rows[0].z - 7),
               Vec3(decoder_x + 16, body.max.y, body.min.z))
    return (body, *buses, head)


def iter_binary_row_terminal_keepouts(origin: Vec3, tile: StackedMemoryTileSpec, *,
                                      decoder_x: int) -> Iterator[Placement]:
    for bit, pin in enumerate(binary_row_address_ports(origin, tile, decoder_x=decoder_x)):
        for dz in range(4):
            point = pin.offset(dz=dz)
            yield Placement(point.offset(dy=-1), SUPPORT, f"binary-address{bit}")
            yield Placement(point, DUST, f"binary-address{bit}")


def _cell(point: Vec3, block: BlockState, name: str) -> Iterator[Placement]:
    yield Placement(point.offset(dy=-1), SUPPORT, name)
    yield Placement(point, block, name)


def _mismatch(start: Vec3, bits: tuple[Vec3, ...], expected: int, name: str) -> Iterator[Placement]:
    """Isolated direct or inverted tests feed the side of one downward OR."""
    for bit, bus in enumerate(bits):
        for dx in range(1, 8):
            point = Vec3(start.x + dx, bus.y, start.z)
            if dx in (1, 7):
                state = repeater("west")
            elif expected >> bit & 1 and dx == 6:
                state = SUPPORT
            elif expected >> bit & 1 and dx == 5:
                state = BlockState.of("minecraft:redstone_wall_torch", facing="west", lit="true")
            else:
                state = DUST
            yield from _cell(point, state, name)


def _branch_inputs(origin: Vec3, rows: tuple[Vec3, ...], address: tuple[Vec3, ...],
                   high_bits: int, component: str) -> Iterator[Placement]:
    """Physically suppress the low-address rails in every inactive branch.

    At the head of each contiguous row group a downward helix ORs high
    mismatches. At each lower level the same signal drives the side of a
    subtract comparator through a full-strength diode. The last local rail
    carries mismatch itself, so the all-zero local address cannot alias.
    The tap immediately north of the first row clears both neighbouring
    row helices. No control logic runs in the generator at access time.
    """
    low_bits = len(address) - high_bits
    span = 1 << low_bits
    for first in range(0, len(rows), span):
        last = min(first + span, len(rows)) - 1
        name = f"{component}:branch{first // span}"
        head = Vec3(address[0].x - 8, origin.y, rows[first].z - 3)
        yield from iter_helical_wire(head, 12 * (len(address) - 1), signal_upward=False,
                                     quarter_turns=2, terminal_stub=False, component=name)
        yield from _mismatch(head, address[low_bits:], first >> low_bits, name)
        for bit in range(low_bits + 1):
            gate = head.offset(dy=12 * bit, dz=3)
            yield from _cell(gate.offset(dz=-2), DUST, name)
            yield from _cell(gate.offset(dz=-1), repeater("south"), name)
            if bit < low_bits:
                for dx in range(1, 8):
                    yield from _cell(gate.offset(dx=dx), repeater("west") if dx in (1, 7) else DUST, name)
                yield from _cell(gate, comparator("west"), name)
            else:
                yield from _cell(gate, DUST, name)
            for dx in range(1, 8):
                yield from _cell(gate.offset(dx=-dx), repeater("west") if dx == 7 else DUST, name)
            for dz in range(rows[last].z - gate.z + 1):
                # Phases 4 and 1 mod 6 are strictly between row taps.
                state = repeater("south") if (dz - 10) % 15 == 0 else DUST
                yield from _cell(gate.offset(dx=-8, dz=dz), state, name)


def iter_binary_row_decoder(origin: Vec3, tile: StackedMemoryTileSpec, *,
                            decoder_x: int, address_bits: int | None = None,
                            component: str = "binary-row-decoder") -> Iterator[Placement]:
    """Decode every row with an isolated wired-OR of its mismatching bits.

    Ten vertically separated address buses serve 1,024 physical rows. Each
    row has a small downward spiral that merges isolated mismatch tests.
    One final inverter selects that row only when every address bit matches.
    """
    if tile.column_decoder:
        from .column_memory import iter_column_decoder
        if decoder_x!=origin.x+tile.decoder_x_offset:
            raise ValueError("column decoder must stay aligned with its row towers")
        yield from iter_column_decoder(origin,tile,component,address_bits=address_bits)
        return
    rows = stacked_tile_ports(origin, tile).row_select
    high_bits = _branch_bits(tile)
    extra = 16 if high_bits else 0
    if decoder_x + 20 + extra >= min(pin.x for pin in rows):
        raise ValueError("binary decoder needs its output bridge west of the row input")
    address = binary_row_address_ports(origin, tile, decoder_x=decoder_x, address_bits=address_bits)
    if address[-1].y > 307 or origin.y - 1 < -64:
        raise ValueError("binary row decoder exceeds its Java routing height")

    for bit, pin in enumerate(address):
        for z in range(pin.z, rows[-1].z + 1):
            point = Vec3(pin.x, pin.y, z)
            if isinstance(tile.bank, StaggeredMemoryBankSpec):
                # Phases 2 and 5 miss both head (0) and row (3) taps.
                refresh = (z - origin.z - 2) % 15 == 0
            else:
                refresh = z != pin.z and z != rows[-1].z and (z - origin.z) % 12 == 0
            yield from _cell(point, repeater("south") if refresh else DUST, f"{component}:address{bit}")

    if high_bits:
        yield from _branch_inputs(origin, rows, address, high_bits, component)
        # The local mismatch rail is active high, expected zero.
        address = address[:len(address) - high_bits + 1]

    for row, pin in enumerate(rows):
        name = f"{component}:row{row}"
        start = Vec3(decoder_x, origin.y, pin.z)
        if len(address) > 1:
            yield from iter_helical_wire(start, (len(address) - 1) * 12, signal_upward=False,
                                        quarter_turns=2, terminal_stub=False, component=name)
        else:
            yield from _cell(start, DUST, name)
        expected = row & ((1 << (len(address) - 1)) - 1) if high_bits else row
        yield from _mismatch(start, address, expected, name)
        # Invert mismatch, cross above address bit zero, then return to the
        # native row-input plane before entering any local bank gate.
        for dz, state in ((1, repeater("south")), (2, SUPPORT),
                          (3, BlockState.of("minecraft:redstone_wall_torch", facing="south", lit="true"))):
            yield from _cell(start.offset(dz=dz), state, name)
        bridge = start.offset(dz=4)
        yield from iter_stair(bridge, bridge.offset(6, 4, 0), axis="x", signal_forward=True, component=name)
        for dx in range(7, 12 + extra):
            yield from _cell(bridge.offset(dx, 4, 0), repeater("east") if dx in (8, 18, 26) else DUST, name)
        yield from iter_stair(bridge.offset(12 + extra, 4, 0), bridge.offset(18 + extra, 0, 0), axis="x", signal_forward=True, component=name)
        for x in range(decoder_x + 19 + extra, pin.x + 1):
            refresh = x != pin.x and ((x - decoder_x - 19 - extra) % 10 == 0 or x == pin.x - 1)
            yield from _cell(Vec3(x, origin.y, bridge.z), repeater("east") if refresh else DUST, name)
        for z in range(pin.z, bridge.z):
            yield from _cell(Vec3(pin.x, pin.y, z), repeater("north") if z == pin.z + 1 else DUST, name)
