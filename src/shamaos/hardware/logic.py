from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache, partial
from typing import Callable, Iterator

from ..model import BlockState, Placement, Vec3
from .memory import DUST, SUPPORT, TORCH, comparator, repeater
from .routing import iter_stair


WALL_TORCH_E = BlockState.of("minecraft:redstone_wall_torch", facing="east", lit="true")
WALL_TORCH_N = BlockState.of("minecraft:redstone_wall_torch", facing="north", lit="true")
WALL_TORCH_W = BlockState.of("minecraft:redstone_wall_torch", facing="west", lit="true")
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


def _parity(origin: Vec3, component: str, *, invert: bool, pitch=4):
    """Join NOR and AND after five ticks on either input path.

    The inner pair of diodes isolates the OR from both input inverters.
    The output crosses above the right input at a three-block separation.
    """
    center, right, out = {2: (2, 4, 6), 3: (2, 6, 8), 4: (4, 8, 12)}[pitch]
    for x, direction, dx in ((0, "east", 1), (right, "west", -1)):
        yield from _dust(origin, x, 0, component)
        yield from _repeater(origin, x, -1, "north", component)
        yield from _dust(origin, x, -2, component)
        yield from _repeater(origin, x+dx, -2, direction, component)
        yield from _repeater(origin, x, -3, "north", component)
        yield _place(origin, x, 1, -4, SUPPORT, component)
        yield _place(origin, x, 1, -5, WALL_TORCH_N, component)
        for z in range(-6, -10, -1):
            yield from _dust(origin, x, z, component)
    for x in range(2,right-1):
        yield from _dust(origin, x, -2, component)
    yield from _repeater(origin, center, -3, "north", component, delay=2)
    yield _place(origin, center, 1, -4, SUPPORT, component)
    if pitch != 2:
        yield _place(origin, center, 1, -5, WALL_TORCH_N, component)
    for x in range(right+1):
        yield from _dust(origin, x, -10, component)
    yield from _repeater(origin, center, -9, "south", component)
    yield _place(origin, center, 1, -8, SUPPORT, component)
    if pitch == 2:
        yield from _parity_bridge(origin, component, invert=invert)
        return
    yield _place(origin, center, 1, -7, WALL_TORCH_S, component)

    yield from _dust(origin, center, -6, component)
    yield from _repeater(origin, center+1, -6, "east", component)
    yield _place(origin, center+2, 1, -6, SUPPORT, component)
    yield _place(origin, center+2, 2, -6, TORCH, component)
    yield _place(origin, center+2, 3, -6, SUPPORT, component)
    yield _place(origin, center+2, 4, -6, TORCH if invert else DUST, component)
    for x in range(center+3,out):
        yield from _dust(origin, x, -6, component, y=4)
    yield from iter_stair(origin.offset(out,4,-6), origin.offset(out,1,-3), axis="z",
                          signal_forward=True, component=component)
    yield from _dust(origin, out, -2, component)
    yield from _repeater(origin, out, -1, "south", component)
    yield from _dust(origin, out, 0, component)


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


def _return_bus(origin, component, x, z, *, invert, tight=False):
    """Restore the output before turning back to the public south face."""
    # The inverter can occupy the corner itself. An active output
    # turns directly south from the wall torch into its first dust.
    diode = x - (2 if tight else 3)
    yield from _repeater(origin, diode, z, "east", component)
    if invert:
        yield _place(origin, diode+1, 1, z, SUPPORT, component)
        yield _place(origin, diode+2, 1, z, WALL_TORCH_E, component)
    else:
        for column in range(diode+1,x):
            yield from _dust(origin, column, z, component)
    for j in range(z + int(invert and tight),1):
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


def _compound(origin, component, *, pairs, conjunction, pitch=4, positive=False):
    """Compute one or two products, or their duals, on separate short lines."""
    mid = 1 if pitch == 2 else 2
    for left in range(0, 2*pitch*pairs, 2*pitch):
        for x in (left,left+pitch):
            if conjunction:
                yield from _inverted_input(origin, component, x, invert=True)
            else:
                yield from _dust(origin, x, 0, component)
                yield from _repeater(origin, x, -1, "north", component)
                for z in (-2,-3):
                    yield from _dust(origin, x, z, component)
        for x in range(left,left+pitch+1):
            yield from _dust(origin, x, -4, component)
        yield from _repeater(origin, left+mid, -5, "north", component)
        yield _place(origin, left+mid, 1, -6, SUPPORT, component)
        yield _place(origin, left+mid, 1, -7, WALL_TORCH_N, component)
    if pairs == 1:
        # Delay the lone C input to match the first term. The dual
        # requires !C at tick three, the product form needs C at four.
        yield from _dust(origin, 2*pitch, 0, component)
        yield from _repeater(origin, 2*pitch, -1, "north", component, delay=4 if conjunction else 2)
        if not conjunction:
            yield _place(origin, 2*pitch, 1, -2, SUPPORT, component)
            yield _place(origin, 2*pitch, 1, -3, WALL_TORCH_N, component)
        for z in range(-2 if conjunction else -4,-8,-1):
            yield from _dust(origin, 2*pitch, z, component)
    tight = pitch == 2
    output = (2*pitch + (3 if tight else 4)) if pairs == 1 else 4*pitch
    for x in range(mid,output-(2 if tight else 3)):
        yield from _dust(origin, x, -8, component)
    yield from _return_bus(origin, component, output, -8, invert=conjunction and not positive, tight=tight)


def _register_compound(origin, component, *, kind):
    """Merge two registered pairs at six-column register pitch.

    Tap the two short buses toward their shared output. The longer
    return has fourteen dust positions before the restoring repeater.
    """
    for left, tap in ((0,4),(12,14)):
        for x in (left,left+6):
            if kind == "OAI4":
                yield from _dust(origin, x, 0, component)
                yield from _repeater(origin, x, -1, "north", component)
                for z in (-2,-3):
                    yield from _dust(origin, x, z, component)
            else:
                yield from _inverted_input(origin, component, x, invert=True)
        for x in range(left,left+7):
            yield from _dust(origin, x, -4, component)
        yield from _repeater(origin, tap, -5, "north", component)
        yield _place(origin, tap, 1, -6, SUPPORT, component)
        yield _place(origin, tap, 1, -7, WALL_TORCH_N, component)
    for x in range(4,18):
        yield from _dust(origin, x, -8, component)
    yield from _return_bus(origin, component, 20, -8, invert=kind=="AOI4", tight=True)


def _select(origin: Vec3, component: str, *, invert: bool, pitch=4):
    """Select A for S=0 or B for S=1. Balance all three paths."""
    # Invert A and B at tick three. The select wire forks through two
    # diodes, delivering S and its inverse at that same tick.
    for x in (0,2*pitch):
        yield from _dust(origin, x, 0, component)
        yield from _repeater(origin, x, -1, "north", component, delay=2)
        yield _place(origin, x, 1, -2, SUPPORT, component)
        yield _place(origin, x, 1, -3, WALL_TORCH_N, component)
    yield from _dust(origin, pitch, 0, component)
    yield from _repeater(origin, pitch, -1, "north", component)
    yield from _dust(origin, pitch, -2, component)
    yield from _repeater(origin, pitch-1, -2, "west", component, delay=2)
    if pitch==3:
        # This block keeps select dust off the side of the A driver.
        # Only the two product terms meet at the rear bus.
        yield _place(origin,1,1,-2,SUPPORT,component)
    else:
        yield from _dust(origin,pitch-2,-2,component)
    yield from _dust(origin,pitch-2,-3,component)
    yield from _repeater(origin, pitch+1, -2, "east", component)
    yield _place(origin, pitch+2, 1, -2, SUPPORT, component)
    yield _place(origin, pitch+2, 1, -3, WALL_TORCH_N, component)

    # The two NOR outputs are A & !S and B & S. Join them on the rear
    # bus and restore signal strength before returning to the front.
    for x,low,high in ((1,0,pitch-2),(2*pitch-1,pitch+2,2*pitch)):
        for p in range(low,high+1):
            yield from _dust(origin, p, -4, component)
        yield from _repeater(origin, x, -5, "north", component)
        yield _place(origin, x, 1, -6, SUPPORT, component)
        yield _place(origin, x, 1, -7, WALL_TORCH_N, component)
    for x in range(1,3*pitch-3):
        yield from _dust(origin, x, -8, component)
    output = 8 if pitch == 3 else 3*pitch
    yield from _return_bus(origin, component, output, -8, invert=invert, tight=pitch == 3)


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


def emit_narrow_write_guard(origin: Vec3, component: str, *, pitch=4) -> Iterator[Placement]:
    """Two full-strength inputs drive a subtract comparator from cold zero."""
    yield from _dust(origin,0,0,component)
    yield from _dust(origin,1,0,component)
    yield from _repeater(origin,1,-1,"north",component)
    yield _place(origin,1,0,-2,SUPPORT,component)
    yield _place(origin,1,1,-2,comparator("north"),component)
    for z in (0,-1,-2):
        yield from _dust(origin,pitch,z,component)
    if pitch==4:
        yield from _dust(origin,3,-2,component)
    yield from _repeater(origin,2,-2,"west",component)
    yield from _dust(origin,1,-3,component)
    output = 5 if pitch == 3 else 2*pitch
    for x in range(1,output+1):
        yield from _dust(origin,x,-4,component)
    for z in range(-3,1):
        yield from _dust(origin,output,z,component)


def emit_carry_join(origin: Vec3, component: str, *, packed=False) -> Iterator[Placement]:
    """Pass the incoming carry A unless B cancels it, then join generator C."""
    side, generator, output = (3, 5, 7) if packed else (4, 8, 12)
    # Both comparator inputs receive full strength after one tick.
    for x in (0, 1):
        yield from _dust(origin, x, 0, component)
    yield from _repeater(origin, 1, -1, "north", component)
    yield _place(origin, 1, 0, -2, SUPPORT, component)
    yield _place(origin, 1, 1, -2, comparator("north"), component)
    for z in (0, -1, -2):
        yield from _dust(origin, side, z, component)
    for x in range(3, side):
        yield from _dust(origin, x, -2, component)
    yield from _repeater(origin, 2, -2, "west", component)
    # Isolate the generator and match the comparator path at tick two.
    yield from _dust(origin, generator, 0, component)
    for z in (-1, -2):
        yield from _repeater(origin, generator, z, "north", component)
    for x in (1, generator):
        yield from _dust(origin, x, -3, component)
    for x in range(1, generator+1):
        yield from _dust(origin, x, -4, component)
    yield from _repeater(origin, generator+1, -4, "east", component)
    for x in range(generator+2, output):
        yield from _dust(origin, x, -4, component)
    for z in range(-4, 1):
        yield from _dust(origin, output, z, component)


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

    # In a five-column register the clock split sits on the center line.
    # Feed the slave inverter directly behind the master lock's dust.
    bend = -3 if clock == 2 else -2
    yield from _repeater(origin, clock, bend, "north", component)
    yield _place(origin, clock, 1, bend-1, SUPPORT, component)
    yield _place(origin, clock, 1, bend-2, WALL_TORCH_N, component)
    if clock != 2:
        for x in range(2, clock+1):
            yield from _dust(origin, x, -5, component)
    yield from _dust(origin, 2, -6, component)
    yield from _repeater(origin, 1, -6, "west", component)

    for z in range(-7, -back-1, -1):
        yield from _dust(origin, 0, z, component)
    step = -1 if output < 0 else 1
    for x in range(step, output+step, step):
        if x == output//2:
            yield from _repeater(origin, x, -back, "east" if step > 0 else "west", component)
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
    "CARRY_JOIN": LogicTemplate("CARRY_JOIN", 13, 5,
        {"A": Vec3(0, 1, 0), "B": Vec3(4, 1, 0), "C": Vec3(8, 1, 0), "Y": Vec3(12, 1, 0)},
        emit_carry_join),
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


# A gated word may be paired with an already selected bit or another
# gated word. Both terms reach the OR bus at tick four, its output at five.
for _n, _pairs in (("AO21",1),("AO22",2)):
    TEMPLATES[_n] = replace(TEMPLATES["AOI"+str(_pairs+2)], cell_type=_n,
        emitter=partial(_compound, pairs=_pairs, conjunction=True, positive=True))


def _reduction(origin, component, *, size, negative, invert, pitch=3):
    """One isolated OR bus. Inverted input lanes precede positive lanes."""
    out = pitch*size
    # Past four inputs, tap the center rather than the far end. Even
    # with the ordinary pitch the longest arm is four gaps (12 dust).
    center = size//2 if size > 4 else size
    row = -4 if negative or invert else -2
    for i in range(size):
        x = pitch*(i + int(i >= center))
        if negative:
            yield from _inverted_input(origin, component, x, invert=i < negative)
        else:
            yield from _dust(origin, x, 0, component)
            yield from _repeater(origin, x, -1, "north", component)
            for z in range(-2, row, -1):
                yield from _dust(origin, x, z, component)
    for x in range(out+1):
        if center == size and x == out-pitch+1 and not invert:
            yield from _repeater(origin, x, row, "east", component)
        else:
            yield from _dust(origin, x, row, component)
    out = center*pitch
    if invert:
        yield from _repeater(origin, out, -3, "south", component)
        yield _place(origin, out, 1, -2, SUPPORT, component)
        yield _place(origin, out, 1, -1, WALL_TORCH_S, component)
        yield from _dust(origin, out, 0, component)
    else:
        for z in range(row+1, 1):
            if center != size and z == row+1:
                yield from _repeater(origin,out,z,"south",component)
            else:
                yield from _dust(origin, out, z, component)


def reduction_kind(size: int, negative: int, invert: bool) -> str:
    """Name for an OR with a given number of low-active input pins."""
    if negative == size:
        return ("AND" if invert else "NAND") + str(size)
    prefix = "NOR" if invert else "OR"
    return prefix + str(size) + (f"_INV{negative}" if negative else "")


REDUCTION_INPUTS = "ABCDEFGH"
REDUCTION_LAYOUTS = {}
REDUCTION_DELAYS = {}


def _reduction_template(name,size,negative,invert,pitch):
    lanes = list(REDUCTION_INPUTS[:size])
    lanes.insert(size//2 if size > 4 else size, "Y")
    pins = {p:Vec3(pitch*i,1,0) for i,p in enumerate(lanes)}
    return LogicTemplate(name, pitch*size+1, 5 if negative or invert else 3, pins,
        partial(_reduction,size=size,negative=negative,invert=invert,pitch=pitch))


for _size in range(3, len(REDUCTION_INPUTS)+1):
    for _negative in range(_size+1):
        for _invert in (False, True):
            _kind = reduction_kind(_size, _negative, _invert)
            TEMPLATES[_kind] = _reduction_template(_kind,_size,_negative,_invert,3)
            REDUCTION_LAYOUTS[_kind] = _size, _negative, _invert
            REDUCTION_DELAYS[_kind] = 2 + int(_negative > 0) + _invert


def normalize_cell_type(cell_type: str) -> str:
    key = cell_type.lstrip("\\").upper()
    aliases = {
        "$_BUF_": "BUF", "$_NOT_": "NOT", "$_NAND_": "NAND",
        "$_NOR_": "NOR", "$_AND_": "AND", "$_DFF_P_": "DFF",
        "$_OR_": "OR", "$_XOR_": "XOR", "$_XNOR_": "XNOR", "$_MUX_": "MUX",
        "$_NMUX_": "NMUX", "$_ANDNOT_": "ANDNOT", "$_ORNOT_": "ORNOT",
        "$_AOI3_": "AOI3", "$_OAI3_": "OAI3", "$_AOI4_": "AOI4", "$_OAI4_": "OAI4",
        "$_AO21_": "AO21", "$_AO22_": "AO22",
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


def _short_pair(origin,component,*,kind,pitch=2):
    """Two inputs and one output, aligned for a gate or a register row."""
    out = pitch+2
    for x in (0,pitch):
        if kind in ("OR","NOR","CLOCK_OR"):
            yield from _dust(origin,x,0,component)
            yield from _repeater(origin,x,-1,"north",component)
            if kind=="NOR":
                for z in (-2,-3):
                    yield from _dust(origin,x,z,component)
        else:
            negative = (kind in ("AND","NAND") or (kind=="ANDNOT" and x==0)
                        or (kind=="ORNOT" and x==pitch))
            yield from _inverted_input(origin,component,x,invert=negative)
    z = -2 if kind in ("OR","CLOCK_OR") else -4
    for x in range(out+1):
        if x==out-1 and kind not in ("NOR","ANDNOT"):
            yield from _repeater(origin,x,z,"east",component)
        else:
            yield from _dust(origin,x,z,component)
    if kind in ("AND","NOR","ANDNOT"):
        yield from _repeater(origin,out,-3,"south",component)
        yield _place(origin,out,1,-2,SUPPORT,component)
        yield _place(origin,out,1,-1,WALL_TORCH_S,component)
        yield from _dust(origin,out,0,component)
    else:
        for row in range(z+1,1):
            yield from _dust(origin,out,row,component)


# Actual names and input order are identical across the three footprints.
# Older netlists and the timing-pinned startup cells retain their geometry.
def _short_template(kind,pins,emitter):
    source = NARROW_TEMPLATES.get(kind,TEMPLATES[kind])
    # The packed NOR turns its output toward the front two rows later.
    return replace(source,width=max(pins.values())+1,depth=5 if kind=="NOR" else source.depth,
                   pins={k:Vec3(x,1,0) for k,x in pins.items()},emitter=emitter)


PACKED_TEMPLATES = {
    key:_short_template(key,{"A":0,"B":2,"Y":4},partial(_short_pair,kind=key))
    for key in ("NOR","NAND","AND","OR","CLOCK_OR","ANDNOT","ORNOT")
}
for _kind, _shape in REDUCTION_LAYOUTS.items():
    PACKED_TEMPLATES[_kind] = _reduction_template(_kind,*_shape,2)
PACKED_TEMPLATES["DFF"] = _short_template("DFF",{"D":0,"C":3,"Q":5},
                                          partial(_register,clock=3,output=5,back=8))
PACKED_TEMPLATES["CARRY_JOIN"] = _short_template("CARRY_JOIN", {"A":0,"B":3,"C":5,"Y":7},
                                               partial(emit_carry_join, packed=True))
PACKED_TEMPLATES["WRITE_GUARD"] = _short_template("WRITE_GUARD",{"A":0,"B":3,"Y":5},
                                                  partial(emit_narrow_write_guard,pitch=3))
for _kind in ("MUX","NMUX"):
    PACKED_TEMPLATES[_kind] = _short_template(_kind,{"A":0,"S":3,"B":6,"Y":8},
                                              partial(_select,invert=_kind=="NMUX",pitch=3))
for _kind in ("XOR","XNOR"):
    PACKED_TEMPLATES[_kind] = _short_template(_kind,{"A":0,"B":6,"Y":8},
                                              partial(_parity,invert=_kind=="XNOR",pitch=3))
for _size in (3,4):
    for _prefix in ("AOI","OAI"):
        _kind = _prefix+str(_size)
        _pins = {k:2*i for i,k in enumerate("ABCD"[:_size])}
        _pins["Y"] = 7 if _size==3 else 8
        PACKED_TEMPLATES[_kind] = _short_template(_kind,_pins,
            partial(_compound,pairs=_size-2,conjunction=_prefix=="AOI",pitch=2))


for _n, _pairs in (("AO21",1),("AO22",2)):
    PACKED_TEMPLATES[_n] = replace(PACKED_TEMPLATES["AOI"+str(_pairs+2)], cell_type=_n,
        emitter=partial(_compound, pairs=_pairs, conjunction=True, pitch=2, positive=True))


def _folded_select(origin, component, *, invert, reverse=False, pitch=2):
    """Merge the select at the data inputs and turn both products inward."""
    # At tick two the two dust lanes carry (A | S) and (B | !S).
    # They are isolated from each input by a diode or the selector torch.
    right, out = pitch*2, pitch*2+2
    for x in (0, right):
        yield from _dust(origin, x, 0, component)
        yield from _repeater(origin, x, -1, "north", component, delay=2)
        yield from _dust(origin, x, -2, component)
        yield from _repeater(origin, x, -3, "north", component)
        yield _place(origin, x, 1, -4, SUPPORT, component)
    yield from _dust(origin, pitch, 0, component)
    yield from _repeater(origin, pitch, -1, "north", component)
    yield _place(origin, pitch, 1, -2, SUPPORT, component)
    if reverse:
        yield _place(origin, pitch-1, 1, -2, WALL_TORCH_W, component)
        yield from _repeater(origin, pitch+1, -2, "east", component)
    else:
        yield from _repeater(origin, pitch-1, -2, "west", component)
        yield _place(origin, pitch+1, 1, -2, WALL_TORCH_E, component)
    for x in range(1,pitch-1):
        yield from _dust(origin,x,-2,component)
        yield from _dust(origin,right-x,-2,component)

    # Their NOR outputs form the complement of the selected bit at tick
    # four. Restore the specified polarity and exact six/seven-tick delay.
    yield _place(origin, 1, 1, -4, WALL_TORCH_E, component)
    yield _place(origin, right-1, 1, -4, WALL_TORCH_W, component)
    for x in range(1, right):
        yield from _dust(origin, x, -5, component)
    if not invert:
        yield from _return_bus(origin, component, out, -5, invert=True, tight=True)
        return
    yield from _repeater(origin, right, -5, "east", component)
    yield from _dust(origin, right+1, -5, component)
    yield from _dust(origin, out, -5, component)
    for z in range(-4, 1):
        if z in (-3, -1):
            yield from _repeater(origin, out, z, "south", component)
        else:
            yield from _dust(origin, out, z, component)


def _parity_bridge(origin, component, *, invert):
    """Join NOR and AND on their roofs, above the two independent input rails."""
    for z in (-4, -8):
        yield _place(origin, 2, 2, z, TORCH, component)
        yield _place(origin, 2, 3, z, SUPPORT, component)
        yield _place(origin, 2, 4, z, DUST, component)
    for z in range(-5, -8, -1):
        yield from _dust(origin, 2, z, component, y=4)
    for x in range(3, 6):
        yield from _dust(origin, x, -8, component, y=4)
    yield from iter_stair(origin.offset(6, 4, -8), origin.offset(6, 1, -5), axis="z",
                          signal_forward=True, component=component)
    yield from _repeater(origin, 6, -4, "south", component)
    if invert:
        yield from _repeater(origin, 6, -3, "south", component)
        yield from _repeater(origin, 6, -2, "south", component)
    else:
        yield _place(origin, 6, 1, -3, SUPPORT, component)
        yield _place(origin, 6, 1, -2, WALL_TORCH_S, component)
    yield from _repeater(origin, 6, -1, "south", component)
    yield from _dust(origin, 6, 0, component)


def _folded_buffer(origin, component):
    yield from _dust(origin, 0, 0, component)
    yield from _repeater(origin, 1, 0, "east", component)
    yield from _dust(origin, 2, 0, component)


# An explicit selection keeps prior checkpoints and their pin positions
# reproducible. Production chooses these only after routing the complete row.
FOLDED_TEMPLATES = {
    "BUF": _short_template("BUF", {"A": 0, "Y": 2}, _folded_buffer),
    "DFF": _short_template("DFF", {"D": 0, "C": 2, "Q": 4},
                           partial(_register, clock=2, output=4, back=8)),
}
for _kind in ("MUX", "NMUX"):
    FOLDED_TEMPLATES[_kind] = replace(_short_template(
        _kind, {"A": 0, "S": 2, "B": 4, "Y": 6},
        partial(_folded_select, invert=_kind == "NMUX")), depth=6)
for _kind in ("XOR", "XNOR"):
    FOLDED_TEMPLATES[_kind] = _short_template(
        _kind, {"A": 0, "B": 4, "Y": 6}, partial(_parity, invert=_kind == "XNOR", pitch=2))


def template_for(cell_type: str, *, narrow: bool = False, packed: bool = False,
                 folded: bool = False) -> LogicTemplate:
    key = normalize_cell_type(cell_type)
    if folded and packed and key in FOLDED_TEMPLATES:
        return FOLDED_TEMPLATES[key]
    if packed and key in PACKED_TEMPLATES:
        return PACKED_TEMPLATES[key]
    if narrow and key in NARROW_TEMPLATES:
        return NARROW_TEMPLATES[key]
    try:
        return TEMPLATES[key]
    except KeyError as exc:
        raise KeyError(f"unsupported physical redstone cell {cell_type!r}") from exc


def equivalent_inputs(kind: str) -> tuple[str, ...]:
    """Pins which can trade physical positions without changing the function."""
    kind = normalize_cell_type(kind)
    if kind in REDUCTION_LAYOUTS:
        count, negative, _ = REDUCTION_LAYOUTS[kind]
        return tuple(g for g in (REDUCTION_INPUTS[:negative], REDUCTION_INPUTS[negative:count])
                     if len(g) > 1)
    if kind in ("AOI4", "OAI4", "AO22"):
        return "AB", "CD"
    if kind in ("AND", "OR", "NAND", "NOR", "XOR", "XNOR", "AOI3", "OAI3", "AO21"):
        return ("AB",)
    return ()


def _pose_point(point, width, depth, mirror, turns):
    x, z = (width - 1 - point.x if mirror else point.x), point.z
    for _ in range(turns):
        x, z, width, depth = -z, x - width + 1, depth, width
    return Vec3(x, point.y, z)


@lru_cache(maxsize=512)
def _pose_block(state, mirror, turns):
    # The repeater helper stores Minecraft's block-state orientation. Reflect
    # the saved facing itself and every directional wire arm together.
    compass = ("north", "east", "south", "west")
    def direction(value):
        if value not in compass:
            return value
        i = compass.index(value)
        return compass[((-i if mirror else i) + turns) % 4]
    props = {direction(k): direction(v) if k == "facing" else v for k, v in state.properties}
    return BlockState.of(state.name, **props)


def _emit_pattern(origin, component, *, pattern):
    for p, block in pattern:
        yield Placement(origin.offset(p.x, p.y, p.z), block, component)


@lru_cache(maxsize=1024)
def oriented_template(kind, narrow, packed, folded, pose, turns=0):
    """Orient a complete native circuit with a permitted pin permutation.

    F and M select the normal or mirrored body. The remaining letters give
    physical input locations for each logical pin in alphabetic order.
    A quarter turn changes the access face. A register row can put a
    matching gate across its private data pins, on a higher north face.
    """
    source = template_for(kind, narrow=narrow, packed=packed, folded=folded)
    if (pose == "north-register" and type(turns) is int and turns == 0 and packed):
        key = normalize_cell_type(kind)
        if key in ("XOR", "XNOR"):
            source = PACKED_TEMPLATES[key]
        elif key in ("MUX", "NMUX"):
            source = replace(PACKED_TEMPLATES[key], width=15, depth=6,
                pins={k: Vec3(x,1,0) for k,x in (("A",0),("S",6),("B",12),("Y",14))},
                emitter=partial(_folded_select, invert=key == "NMUX", pitch=6))
        elif key in ("AO22","AOI4","OAI4"):
            source = replace(PACKED_TEMPLATES[key], width=21, depth=9,
                pins={k: Vec3(x,1,0) for k,x in (("A",0),("B",6),("C",12),("D",18),("Y",20))},
                emitter=partial(_register_compound, kind=key))
        elif key in ("AND","OR","NOR","NAND","ANDNOT","ORNOT"):
            source = replace(PACKED_TEMPLATES[key], width=9, depth=3 if key == "OR" else 5,
                pins={k: Vec3(x,1,0) for k,x in (("A",0),("B",6),("Y",8))},
                emitter=partial(_short_pair, kind=key, pitch=6))
        else:
            raise ValueError("gate has no register-aligned north face")
        # Half-turn plus reflection preserves the lane order.
        pose, turns = "M" + "".join(sorted(source.pins.keys()-{"Y"})), 2
    if (type(pose) is str and pose.startswith(("return", "reverse-data"))
            and type(turns) is int and turns == 0 and packed and folded):
        from .register_pair import pair_template
        return pair_template(source, pose)
    names = ''.join(sorted(set(source.pins) - {"Y"}))
    if (type(pose) is not str or not pose or pose[0] not in ("F", "M")
            or sorted(pose[1:]) != list(names) or "Y" not in source.pins
            or source.edge_triggered or normalize_cell_type(kind) in ("CLOCK_OR", "CLOCK_GUARD", "WRITE_GUARD")
            or type(turns) is not int or not 0 <= turns < 4):
        raise ValueError("invalid native circuit orientation or pin list")
    renames = dict(zip(names, pose[1:], strict=True))
    for a, b in renames.items():
        if a != b and not any(a in group and b in group for group in equivalent_inputs(kind)):
            raise ValueError("pin exchange changes the gate function")
    mirror = pose[0] == "M"
    def move(p):
        return _pose_point(p, source.width, source.depth, mirror, turns)
    pins = {name: move(source.pins[renames.get(name, name)]) for name in source.pins}
    pattern = tuple((move(p.pos), _pose_block(p.block, mirror, turns))
                    for p in source.emitter(Vec3(0, 0, 0), kind))
    w, d = (source.depth, source.width) if turns % 2 else (source.width, source.depth)
    if any(not (0 <= p.x < w and -d < p.z <= 0) for p, _ in pattern):
        raise ValueError("rotated circuit outside its declared footprint")
    return replace(source, width=w, depth=d, pins=pins, emitter=partial(_emit_pattern, pattern=pattern))
