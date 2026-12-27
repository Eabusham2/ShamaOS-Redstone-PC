from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial
from typing import Callable, Iterator

from ..model import BlockState, Placement, Vec3
from .memory import DUST, SUPPORT, TORCH, comparator, repeater
from .routing import iter_stair


WALL_TORCH_E = BlockState.of("minecraft:redstone_wall_torch", facing="east", lit="true")
WALL_TORCH_N = BlockState.of("minecraft:redstone_wall_torch", facing="north", lit="true")
WALL_TORCH_S = BlockState.of("minecraft:redstone_wall_torch", facing="south", lit="true")
REDSTONE_BLOCK = BlockState.of("minecraft:redstone_block")


@dataclass(frozen=True)
class LogicTemplate:
    cell_type: str
    width: int
    depth: int
    pins: dict[str, Vec3]
    emitter: Callable[[Vec3, str], Iterator[Placement]]
    # Redstone ticks at the local C/D pins. External route delays are extra.
    minimum_clock_half_period: int = 0
    setup_ticks: int = 0
    hold_ticks: int = 0
    edge_triggered: bool = False


def _place(origin: Vec3, dx: int, dy: int, dz: int, block: BlockState, component: str) -> Placement:
    return Placement(origin.offset(dx, dy, dz), block, component)


def _dust(origin: Vec3, dx: int, dz: int, component: str, *, y: int = 1) -> Iterator[Placement]:
    yield _place(origin, dx, y - 1, dz, SUPPORT, component)
    yield _place(origin, dx, y, dz, DUST, component)


def _repeater(origin: Vec3, x: int, z: int, facing: str, component: str, *, delay: int = 1, locked: bool = False) -> Iterator[Placement]:
    yield _place(origin, x, 0, z, SUPPORT, component)
    yield _place(origin, x, 1, z, repeater(facing, delay=delay, locked=locked), component)


def emit_buf(origin: Vec3, component: str) -> Iterator[Placement]:
    yield from _dust(origin, 0, 0, component)
    yield from _repeater(origin, 1, 0, "east", component)
    yield from _dust(origin, 2, 0, component)
    yield from _dust(origin, 3, 0, component)


def emit_not(origin: Vec3, component: str) -> Iterator[Placement]:
    yield from _dust(origin, 0, 0, component)
    yield from _repeater(origin, 1, 0, "east", component)
    yield _place(origin, 2, 1, 0, SUPPORT, component)
    yield _place(origin, 3, 1, 0, WALL_TORCH_E, component)
    yield from _dust(origin, 4, 0, component)


def _isolated_or_bus(origin: Vec3, component: str) -> Iterator[Placement]:
    for x in (0, 8):
        yield from _dust(origin, x, 0, component)
        yield from _repeater(origin, x, -1, "north", component)
    for x in range(9):
        yield from _dust(origin, x, -2, component)
    yield from _repeater(origin, 9, -2, "east", component)


def emit_nor(origin: Vec3, component: str) -> Iterator[Placement]:
    """Isolated A/B repeaters feed an OR bus followed by an inverter.

    Output x=16 is away from both inputs. The former compact layout joined
    input B and the output torch through adjacent dust.
    """
    yield from _isolated_or_bus(origin, component)
    yield _place(origin, 10, 1, -2, SUPPORT, component)
    yield _place(origin, 11, 1, -2, WALL_TORCH_E, component)
    for x in range(12, 17):
        yield from _dust(origin, x, -2, component)
    for z in (-1, 0):
        yield from _dust(origin, 16, z, component)


def emit_clock_or(origin: Vec3, component: str) -> Iterator[Placement]:
    """Join two pulse sources without an inverter or feedback into either input."""
    yield from _isolated_or_bus(origin, component)
    for x in range(10, 17):
        yield from _dust(origin, x, -2, component)
    for z in (-1, 0):
        yield from _dust(origin, 16, z, component)


def emit_nand(origin: Vec3, component: str) -> Iterator[Placement]:
    """NAND(A,B) = OR(NOT A, NOT B), with isolated input inverters."""
    for x in (0, 8):
        yield from _dust(origin, x, 0, component)
        yield from _repeater(origin, x, -1, "north", component)
        yield _place(origin, x, 1, -2, SUPPORT, component)
        yield _place(origin, x, 1, -3, WALL_TORCH_N, component)
    for x in range(9):
        yield from _dust(origin, x, -4, component)
    yield from _repeater(origin, 9, -4, "east", component)
    for x in range(10, 17):
        yield from _dust(origin, x, -4, component)
    for z in range(-3, 1):
        yield from _dust(origin, 16, z, component)


def emit_and(origin: Vec3, component: str) -> Iterator[Placement]:
    yield from emit_nand(origin, component)
    yield from emit_not(origin.offset(17, 0, 0), component)


def _narrow_pair(origin: Vec3, component: str, *, invert: bool) -> Iterator[Placement]:
    """Two independent input diodes, a four-block bus and an output isolator."""
    for x in (0, 4):
        yield from _dust(origin, x, 0, component)
        yield from _repeater(origin, x, -1, "north", component)
        if invert:
            yield _place(origin, x, 1, -2, SUPPORT, component)
            yield _place(origin, x, 1, -3, WALL_TORCH_N, component)
    z = -4 if invert else -2
    for x in range(5):
        yield from _dust(origin, x, z, component)
    yield from _repeater(origin, 5, z, "east", component)


def emit_narrow_nor(origin: Vec3, component: str) -> Iterator[Placement]:
    yield from _narrow_pair(origin, component, invert=False)
    yield _place(origin, 6, 1, -2, SUPPORT, component)
    yield _place(origin, 7, 1, -2, WALL_TORCH_E, component)
    for z in range(-2, 1):
        yield from _dust(origin, 8, z, component)


def emit_narrow_or(origin: Vec3, component: str) -> Iterator[Placement]:
    yield from _narrow_pair(origin,component,invert=False)
    for x in range(6,9):
        yield from _dust(origin,x,-2,component)
    for z in (-1,0):
        yield from _dust(origin,8,z,component)


def emit_narrow_nand(origin: Vec3, component: str) -> Iterator[Placement]:
    yield from _narrow_pair(origin, component, invert=True)
    for x in range(6, 9):
        yield from _dust(origin, x, -4, component)
    for z in range(-3, 1):
        yield from _dust(origin, 8, z, component)


def emit_narrow_and(origin: Vec3, component: str) -> Iterator[Placement]:
    # Fold the final inverter into the southbound output leg. This keeps
    # the original five-tick delay without another five columns of logic.
    yield from _narrow_pair(origin, component, invert=True)
    for x in range(6, 9):
        yield from _dust(origin, x, -4, component)
    yield from _repeater(origin, 8, -3, "south", component)
    yield _place(origin, 8, 1, -2, SUPPORT, component)
    yield _place(origin, 8, 1, -1, WALL_TORCH_S, component)
    yield from _dust(origin, 8, 0, component)


def _parity(origin: Vec3, component: str, *, invert: bool):
    """Join NOR and AND after five ticks on either input path.

    The inner pair of diodes isolates the OR from both input inverters.
    The output crosses above the right input at a three-block separation.
    """
    for x, direction, dx in ((0, "east", 1), (8, "west", -1)):
        yield from _dust(origin, x, 0, component)
        yield from _repeater(origin, x, -1, "north", component)
        yield from _dust(origin, x, -2, component)
        yield from _repeater(origin, x+dx, -2, direction, component)
        yield from _repeater(origin, x, -3, "north", component)
        yield _place(origin, x, 1, -4, SUPPORT, component)
        yield _place(origin, x, 1, -5, WALL_TORCH_N, component)
        for z in range(-6, -10, -1):
            yield from _dust(origin, x, z, component)
    for x in range(2,7):
        yield from _dust(origin, x, -2, component)
    yield from _repeater(origin, 4, -3, "north", component, delay=2)
    yield _place(origin, 4, 1, -4, SUPPORT, component)
    yield _place(origin, 4, 1, -5, WALL_TORCH_N, component)
    for x in range(9):
        yield from _dust(origin, x, -10, component)
    yield from _repeater(origin, 4, -9, "south", component)
    yield _place(origin, 4, 1, -8, SUPPORT, component)
    yield _place(origin, 4, 1, -7, WALL_TORCH_S, component)

    yield from _dust(origin, 4, -6, component)
    yield from _repeater(origin, 5, -6, "east", component)
    yield _place(origin, 6, 1, -6, SUPPORT, component)
    yield _place(origin, 6, 2, -6, TORCH, component)
    yield _place(origin, 6, 3, -6, SUPPORT, component)
    yield _place(origin, 6, 4, -6, TORCH if invert else DUST, component)
    for x in range(7,12):
        yield from _dust(origin, x, -6, component, y=4)
    yield from iter_stair(origin.offset(12,4,-6), origin.offset(12,1,-3), axis="z",
                          signal_forward=True, component=component)
    yield from _dust(origin, 12, -2, component)
    yield from _repeater(origin, 12, -1, "south", component)
    yield from _dust(origin, 12, 0, component)


def emit_xor(origin: Vec3, component: str) -> Iterator[Placement]:
    yield from _parity(origin, component, invert=False)


def emit_xnor(origin: Vec3, component: str) -> Iterator[Placement]:
    yield from _parity(origin, component, invert=True)


def _inverted_input(origin, component, x, *, invert):
    """Deliver the requested polarity to the common bus in two ticks."""
    yield from _dust(origin, x, 0, component)
    yield from _repeater(origin, x, -1, "north", component, delay=1 if invert else 2)
    if invert:
        yield _place(origin, x, 1, -2, SUPPORT, component)
        yield _place(origin, x, 1, -3, WALL_TORCH_N, component)
    else:
        yield from _dust(origin, x, -2, component)
        yield from _dust(origin, x, -3, component)


def _return_bus(origin, component, x, z, *, invert):
    """Restore the output before turning back to the public south face."""
    yield from _repeater(origin, x-3, z, "east", component)
    if invert:
        yield _place(origin, x-2, 1, z, SUPPORT, component)
        yield _place(origin, x-1, 1, z, WALL_TORCH_E, component)
    else:
        yield from _dust(origin, x-2, z, component)
        yield from _dust(origin, x-1, z, component)
    for j in range(z,1):
        yield from _dust(origin, x, j, component)


def _one_inverted(origin, component, *, conjunction):
    # A & !B = !(!A | B). A | !B uses the same bus with opposite inputs.
    yield from _inverted_input(origin, component, 0, invert=conjunction)
    yield from _inverted_input(origin, component, 4, invert=not conjunction)
    for x in range(5):
        yield from _dust(origin, x, -4, component)
    yield from _return_bus(origin, component, 8, -4, invert=conjunction)


def emit_andnot(origin, component):
    yield from _one_inverted(origin, component, conjunction=True)


def emit_ornot(origin, component):
    yield from _one_inverted(origin, component, conjunction=False)


def _compound(origin, component, *, pairs, conjunction):
    """Compute one or two products, or their duals, on separate short lines."""
    for left in range(0, 8*pairs, 8):
        for x in (left,left+4):
            if conjunction:
                yield from _inverted_input(origin, component, x, invert=True)
            else:
                yield from _dust(origin, x, 0, component)
                yield from _repeater(origin, x, -1, "north", component)
                for z in (-2,-3):
                    yield from _dust(origin, x, z, component)
        for x in range(left,left+5):
            yield from _dust(origin, x, -4, component)
        yield from _repeater(origin, left+2, -5, "north", component)
        yield _place(origin, left+2, 1, -6, SUPPORT, component)
        yield _place(origin, left+2, 1, -7, WALL_TORCH_N, component)
    if pairs == 1:
        # Delay the lone C input to match the first term. The dual
        # requires !C at tick three, the product form needs C at four.
        yield from _dust(origin, 8, 0, component)
        yield from _repeater(origin, 8, -1, "north", component, delay=4 if conjunction else 2)
        if not conjunction:
            yield _place(origin, 8, 1, -2, SUPPORT, component)
            yield _place(origin, 8, 1, -3, WALL_TORCH_N, component)
        for z in range(-2 if conjunction else -4,-8,-1):
            yield from _dust(origin, 8, z, component)
    output = 12 if pairs == 1 else 16
    for x in range(2,output-3):
        yield from _dust(origin, x, -8, component)
    yield from _return_bus(origin, component, output, -8, invert=conjunction)


def _select(origin: Vec3, component: str, *, invert: bool):
    """Select A for S=0 or B for S=1. Balance all three paths."""
    # Invert A and B at tick three. The select wire forks through two
    # diodes, delivering S and its inverse at that same tick.
    for x in (0,8):
        yield from _dust(origin, x, 0, component)
        yield from _repeater(origin, x, -1, "north", component, delay=2)
        yield _place(origin, x, 1, -2, SUPPORT, component)
        yield _place(origin, x, 1, -3, WALL_TORCH_N, component)
    yield from _dust(origin, 4, 0, component)
    yield from _repeater(origin, 4, -1, "north", component)
    yield from _dust(origin, 4, -2, component)
    yield from _repeater(origin, 3, -2, "west", component, delay=2)
    yield from _dust(origin, 2, -2, component)
    yield from _dust(origin, 2, -3, component)
    yield from _repeater(origin, 5, -2, "east", component)
    yield _place(origin, 6, 1, -2, SUPPORT, component)
    yield _place(origin, 6, 1, -3, WALL_TORCH_N, component)

    # The two NOR outputs are A & !S and B & S. Join them on the rear
    # bus and restore signal strength before returning to the front.
    for x in (1,7):
        for p in range(x-1, x+2):
            yield from _dust(origin, p, -4, component)
        yield from _repeater(origin, x, -5, "north", component)
        yield _place(origin, x, 1, -6, SUPPORT, component)
        yield _place(origin, x, 1, -7, WALL_TORCH_N, component)
    for x in range(1,9):
        yield from _dust(origin, x, -8, component)
    yield from _return_bus(origin, component, 12, -8, invert=invert)


def emit_mux(origin, component):
    yield from _select(origin, component, invert=False)


def emit_nmux(origin, component):
    yield from _select(origin, component, invert=True)


def emit_write_guard(origin: Vec3, component: str) -> Iterator[Placement]:
    """Pass A while B is low, for write strobes and clock pulses.

    Both inputs reach the subtract comparator through repeaters at strength
    15. The comparator and its drive path start unpowered.
    """
    yield from _dust(origin, 0, 0, component)
    for x in range(1, 6):
        yield from _dust(origin, x, 0, component)
    yield from _repeater(origin, 5, -1, "north", component)
    yield _place(origin, 5, 0, -2, SUPPORT, component)
    yield _place(origin, 5, 1, -2, comparator("north"), component)
    for x in range(9, 7, -1):
        yield from _dust(origin, x, 0, component)
    for z in (-1, -2):
        yield from _dust(origin, 9, z, component)
    yield from _dust(origin, 8, -2, component)
    yield from _dust(origin, 7, -2, component)
    yield from _repeater(origin, 6, -2, "west", component)
    for z in (-3, -4):
        yield from _dust(origin, 5, z, component)
    for x in range(6, 15):
        yield from _dust(origin, x, -4, component)
    for z in range(-3, 1):
        yield from _dust(origin, 14, z, component)


def emit_narrow_write_guard(origin: Vec3, component: str) -> Iterator[Placement]:
    """Two full-strength inputs drive a subtract comparator from cold zero."""
    yield from _dust(origin,0,0,component)
    yield from _dust(origin,1,0,component)
    yield from _repeater(origin,1,-1,"north",component)
    yield _place(origin,1,0,-2,SUPPORT,component)
    yield _place(origin,1,1,-2,comparator("north"),component)
    for z in (0,-1,-2):
        yield from _dust(origin,4,z,component)
    yield from _dust(origin,3,-2,component)
    yield from _repeater(origin,2,-2,"west",component)
    yield from _dust(origin,1,-3,component)
    for x in range(1,9):
        yield from _dust(origin,x,-4,component)
    for z in range(-3,1):
        yield from _dust(origin,8,z,component)


def emit_clock_guard(origin: Vec3, component: str) -> Iterator[Placement]:
    """Hold the inhibit input at the clock source's actual high phase."""
    # Two directional copies of A lock B early and unlock it late. The
    # subtract comparator's rear receives A through a three-tick repeater.
    for x in range(7):
        yield from _dust(origin, x, 0, component)
    yield from _repeater(origin, 0, -1, "north", component, delay=3)
    for z in range(-2, -10, -1):
        yield from _dust(origin, 0, z, component)
    yield from _repeater(origin, 2, -1, "north", component)
    yield from _repeater(origin, 5, -1, "north", component, delay=4)
    for x in range(2, 6):
        yield from _dust(origin, x, -2, component)
    yield from _dust(origin, 3, -3, component)
    for x in range(3, 7):
        yield from _dust(origin, x, -4, component)
    yield from _repeater(origin, 7, -4, "east", component)

    for z in range(0, -4, -1):
        yield from _dust(origin, 8, z, component)
    yield from _repeater(origin, 8, -4, "north", component)
    for z in range(-5, -10, -1):
        yield from _dust(origin, 8, z, component)
    yield from emit_write_guard(origin.offset(dz=-10), component)
    yield from _repeater(origin, 14, -9, "south", component)
    for z in range(-8, 1):
        yield from _dust(origin, 14, z, component)


def emit_clock_guard_ack(origin: Vec3, component: str) -> Iterator[Placement]:
    yield from emit_clock_guard(origin, component)
    # Observe the stored mask after the lockable repeater. Isolate the tap so
    # the external acknowledgment wire cannot feed the comparator or its latch.
    yield from _repeater(origin, 9, -6, "east", component)
    yield from _dust(origin, 10, -6, component)
    for z in range(-6, 1):
        yield from _dust(origin, 11, z, component)


def _register(origin: Vec3, component: str, *, clock: int, output: int, back: int) -> Iterator[Placement]:
    """Positive-edge master/slave storage with isolated, refreshed Q.

    The direct clock locks the master after one redstone tick. Its buffered
    inverter locks/unlocks the slave after three ticks. A delay-four repeater
    between latches prevents the falling-edge race: new data cannot reach the
    slave before its lock engages. Respect the template's setup/hold and clock
    high/low requirements, in addition to any external route delays.

    Q returns beyond the slave lock, with the same three buffer stages
    on either footprint. Its dust never meets the two clock paths.
    """
    yield from _dust(origin, 0, 0, component)  # D
    yield from _dust(origin, clock, 0, component)  # C
    yield from _dust(origin, 0, -1, component)
    yield from _repeater(origin, 0, -2, "north", component, locked=True)
    yield from _dust(origin, 0, -3, component)
    yield from _repeater(origin, 0, -4, "north", component, delay=4)
    yield from _dust(origin, 0, -5, component)
    yield from _repeater(origin, 0, -6, "north", component, locked=True)

    for x in range(2, clock+1):
        yield from _dust(origin, x, -1, component)
    yield from _dust(origin, 2, -2, component)
    yield from _repeater(origin, 1, -2, "west", component)

    yield from _repeater(origin, clock, -2, "north", component)
    yield _place(origin, clock, 1, -3, SUPPORT, component)
    yield _place(origin, clock, 1, -4, WALL_TORCH_N, component)
    for x in range(2, clock+1):
        yield from _dust(origin, x, -5, component)
    yield from _dust(origin, 2, -6, component)
    yield from _repeater(origin, 1, -6, "west", component)

    for z in range(-7, -back-1, -1):
        yield from _dust(origin, 0, z, component)
    for x in range(1, output+1):
        if x == output//2:
            yield from _repeater(origin, x, -back, "east", component)
        else:
            yield from _dust(origin, x, -back, component)
    for z in range(1-back, 1):
        if z in (-back//2, -1):
            yield from _repeater(origin, output, z, "south", component)
        else:
            yield from _dust(origin, output, z, component)


def emit_dff(origin: Vec3, component: str) -> Iterator[Placement]:
    yield from _register(origin,component,clock=6,output=16,back=10)


def emit_narrow_dff(origin: Vec3, component: str) -> Iterator[Placement]:
    yield from _register(origin,component,clock=4,output=8,back=8)


def emit_dff_clock_receipt(origin: Vec3, component: str) -> Iterator[Placement]:
    """Tap C through one east-facing repeater within the existing DFF footprint."""
    yield from emit_dff(origin, component)
    yield from _repeater(origin, 7, 0, "east", component)
    for x in range(8, 11):
        yield from _dust(origin, x, 0, component)


TEMPLATES: dict[str, LogicTemplate] = {
    "BUF": LogicTemplate("BUF", 4, 2, {"A": Vec3(0, 1, 0), "Y": Vec3(3, 1, 0)}, emit_buf),
    "NOT": LogicTemplate("NOT", 5, 2, {"A": Vec3(0, 1, 0), "Y": Vec3(4, 1, 0)}, emit_not),
    "NAND": LogicTemplate("NAND", 17, 6, {"A": Vec3(0, 1, 0), "B": Vec3(8, 1, 0), "Y": Vec3(16, 1, 0)}, emit_nand),
    "NOR": LogicTemplate("NOR", 17, 4, {"A": Vec3(0, 1, 0), "B": Vec3(8, 1, 0), "Y": Vec3(16, 1, 0)}, emit_nor),
    "CLOCK_OR": LogicTemplate("CLOCK_OR", 17, 4,
        {"A": Vec3(0, 1, 0), "B": Vec3(8, 1, 0), "Y": Vec3(16, 1, 0)}, emit_clock_or),
    "MUX": LogicTemplate("MUX", 13, 9,
        {"A": Vec3(0,1,0), "S": Vec3(4,1,0), "B": Vec3(8,1,0), "Y": Vec3(12,1,0)}, emit_mux),
    "AND": LogicTemplate("AND", 22, 6, {"A": Vec3(0, 1, 0), "B": Vec3(8, 1, 0), "Y": Vec3(21, 1, 0)}, emit_and),
    "CLOCK_GUARD_ACK": LogicTemplate("CLOCK_GUARD_ACK", 15, 16,
        {"A": Vec3(0, 1, 0), "B": Vec3(8, 1, 0), "Y": Vec3(14, 1, 0), "Q": Vec3(11, 1, 0)}, emit_clock_guard_ack),
    "CLOCK_GUARD": LogicTemplate("CLOCK_GUARD", 15, 16,
        {"A": Vec3(0, 1, 0), "B": Vec3(8, 1, 0), "Y": Vec3(14, 1, 0)}, emit_clock_guard),
    "WRITE_GUARD": LogicTemplate("WRITE_GUARD", 15, 6,
        {"A": Vec3(0, 1, 0), "B": Vec3(8, 1, 0), "Y": Vec3(14, 1, 0)}, emit_write_guard),
    "DFF": LogicTemplate(
        "DFF", 17, 12, {"D": Vec3(0, 1, 0), "C": Vec3(6, 1, 0), "Q": Vec3(16, 1, 0)}, emit_dff,
        minimum_clock_half_period=12, setup_ticks=8, hold_ticks=2, edge_triggered=True,
    ),
}

TEMPLATES["DFF_CLOCK_RECEIPT"] = replace(
    TEMPLATES["DFF"], cell_type="DFF_CLOCK_RECEIPT",
    pins={**TEMPLATES["DFF"].pins, "Y": Vec3(10, 1, 0)}, emitter=emit_dff_clock_receipt,
)
TEMPLATES["OR"] = replace(TEMPLATES["CLOCK_OR"], cell_type="OR")
TEMPLATES["NMUX"] = replace(TEMPLATES["MUX"], cell_type="NMUX", emitter=emit_nmux)
for _kind, _emit in (("ANDNOT", emit_andnot), ("ORNOT", emit_ornot)):
    TEMPLATES[_kind] = LogicTemplate(_kind, 9, 5,
        {"A": Vec3(0,1,0), "B": Vec3(4,1,0), "Y": Vec3(8,1,0)}, _emit)
for _kind, _emit in (("XOR", emit_xor), ("XNOR", emit_xnor)):
    TEMPLATES[_kind] = LogicTemplate(_kind, 13, 11,
        {"A": Vec3(0,1,0), "B": Vec3(8,1,0), "Y": Vec3(12,1,0)}, _emit)
for _size in (3, 4):
    for _prefix in ("AOI","OAI"):
        _kind = _prefix + str(_size)
        _pins = {pin: Vec3(4*i,1,0) for i, pin in enumerate("ABCD"[:_size]+"Y")}
        TEMPLATES[_kind] = LogicTemplate(_kind, 4*_size+1, 9, _pins,
            partial(_compound, pairs=_size-2, conjunction=_prefix=="AOI"))


def normalize_cell_type(cell_type: str) -> str:
    key = cell_type.lstrip("\\").upper()
    aliases = {
        "$_BUF_": "BUF", "$_NOT_": "NOT", "$_NAND_": "NAND",
        "$_NOR_": "NOR", "$_AND_": "AND", "$_DFF_P_": "DFF",
        "$_OR_": "OR", "$_XOR_": "XOR", "$_XNOR_": "XNOR", "$_MUX_": "MUX",
        "$_NMUX_": "NMUX", "$_ANDNOT_": "ANDNOT", "$_ORNOT_": "ORNOT",
        "$_AOI3_": "AOI3", "$_OAI3_": "OAI3", "$_AOI4_": "AOI4", "$_OAI4_": "OAI4",
    }
    # Negative clocks/resets/enables must be semantically lowered before use.
    return aliases.get(key, key)


NARROW_TEMPLATES = {
    kind: replace(TEMPLATES[kind], width=9,
                  pins={"A": Vec3(0, 1, 0), "B": Vec3(4, 1, 0), "Y": Vec3(8, 1, 0)},
                  emitter=emit)
    for kind, emit in (("NOR", emit_narrow_nor), ("NAND", emit_narrow_nand), ("AND", emit_narrow_and),
                       ("WRITE_GUARD", emit_narrow_write_guard), ("CLOCK_OR", emit_narrow_or),
                       ("OR", emit_narrow_or))
}
NARROW_TEMPLATES["DFF"] = replace(
    TEMPLATES["DFF"], width=9, depth=9, emitter=emit_narrow_dff,
    pins={"D":Vec3(0,1,0),"C":Vec3(4,1,0),"Q":Vec3(8,1,0)},
)


def template_for(cell_type: str, *, narrow: bool = False) -> LogicTemplate:
    key = normalize_cell_type(cell_type)
    if narrow and key in NARROW_TEMPLATES:
        return NARROW_TEMPLATES[key]
    try:
        return TEMPLATES[key]
    except KeyError as exc:
        raise KeyError(f"unsupported physical redstone cell {cell_type!r}") from exc
