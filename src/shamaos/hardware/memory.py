from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Iterable, Iterator

from ..model import BlockState, Placement, Vec3


SUPPORT = BlockState.of("minecraft:stone")


@lru_cache(maxsize=256, typed=True)
def redstone_wire(
    *,
    north: str = "side",
    east: str = "side",
    south: str = "side",
    west: str = "side",
    power: int = 0,
) -> BlockState:
    for value in (north, east, south, west):
        if value not in {"none", "side", "up"}:
            raise ValueError(f"invalid redstone-wire connection {value!r}")
    if not 0 <= power <= 15:
        raise ValueError("redstone-wire power must be 0..15")
    return BlockState.of(
        "minecraft:redstone_wire",
        north=north,
        east=east,
        south=south,
        west=west,
        power=str(power),
    )


# Horizontal buses/circuit junctions default to a valid four-way wire state.
# Empty directions do not create electrical power paths without a neighbor,
# while existing adjacent dust/repeater terminals connect deterministically.
DUST = redstone_wire()
TORCH = BlockState.of("minecraft:redstone_torch", lit="true")
TORCH_OFF = BlockState.of("minecraft:redstone_torch", lit="false")
WALL_TORCH_E = BlockState.of("minecraft:redstone_wall_torch", facing="east", lit="true")
_DIODE_INPUT_FACING = {"east": "west", "west": "east", "north": "south", "south": "north"}


@lru_cache(maxsize=128, typed=True)
def repeater(
    facing: str,
    *,
    powered: bool = False,
    locked: bool = False,
    delay: int = 1,
) -> BlockState:
    """Build a repeater whose signal travels in ``facing`` direction.

    Layouts use the output direction. Java's diode block-state ``facing`` is
    the *input* direction, so it must be inverted on serialization. Wall
    torches use a different convention and are not affected by this helper.
    """
    if not 1 <= delay <= 4:
        raise ValueError("repeater delay must be 1..4")
    if facing not in _DIODE_INPUT_FACING:
        raise ValueError(f"invalid repeater output direction {facing!r}")
    return BlockState.of(
        "minecraft:repeater",
        delay=str(delay),
        facing=_DIODE_INPUT_FACING[facing],
        powered=str(powered).lower(),
        locked=str(locked).lower(),
    )


@lru_cache(maxsize=16, typed=True)
def comparator(facing: str, *, powered: bool = False) -> BlockState:
    """Build a subtract comparator with the requested signal output direction."""
    if facing not in _DIODE_INPUT_FACING:
        raise ValueError(f"invalid comparator output direction {facing!r}")
    return BlockState.of(
        "minecraft:comparator",
        facing=_DIODE_INPUT_FACING[facing],
        mode="subtract",
        powered=str(powered).lower(),
    )


@dataclass(frozen=True)
class MemoryBankSpec:
    words: int = 1024
    word_bits: int = 32
    bit_pitch: int = 4
    word_pitch: int = 6
    data_y: int = 0
    cell_y: int = 3
    read_y: int = 6

    def bit_z_offset(self, bit: int) -> int:
        """Longitudinal offset of a storage repeater within its row."""
        return 0

    @property
    def bytes(self) -> int:
        return self.words * self.word_bits // 8

    @property
    def width(self) -> int:
        return self.word_bits * self.bit_pitch + 8

    @property
    def depth(self) -> int:
        return self.words * self.word_pitch + 8

    @property
    def height(self) -> int:
        return self.read_y + 1


@dataclass(frozen=True)
class StaggeredMemoryBankSpec(MemoryBankSpec):
    """Opt-in, fixed-pitch storage with alternate bits one block further south.

    Plain MemoryBankSpec still rejects a pitch below four. Reducing only
    the pitch would put a read riser inside the next input torch.
    """

    bit_pitch: int = 3
    decoder_branches: int = 1

    def __post_init__(self) -> None:
        if (self.bit_pitch, self.word_pitch, self.data_y, self.cell_y, self.read_y) != (3, 6, 0, 3, 6):
            raise ValueError("staggered memory requires its isolated 3 by 6 geometry and 0/3/6 planes")
        if type(self.decoder_branches) is not int or self.decoder_branches not in (1, 16, 32):
            raise ValueError("staggered decoder needs 1, 16 or 32 branches")

    def bit_z_offset(self, bit: int) -> int:
        return bit & 1


@dataclass(frozen=True)
class MemoryBankPorts:
    data_in: tuple[Vec3, ...]
    data_out: tuple[Vec3, ...]
    write_select: tuple[Vec3, ...]
    read_select: tuple[Vec3, ...]


def _same_polarity_riser(
    x: int,
    y: int,
    z: int,
    *,
    component: str,
) -> Iterator[Placement]:
    """Raise a digital signal three blocks using two torch inversions.

    Input must power the lower block through a directed tap. The torch pair
    restores polarity at y+3.
    """
    yield Placement(Vec3(x, y, z), SUPPORT, component)
    yield Placement(Vec3(x, y + 1, z), TORCH, component)
    yield Placement(Vec3(x, y + 2, z), SUPPORT, component)
    yield Placement(Vec3(x, y + 3, z), TORCH_OFF, component)


def _bus_z(
    x: int,
    y: int,
    z0: int,
    z1: int,
    *,
    facing: str,
    component: str,
    repeater_stride: int = 12,
) -> Iterator[Placement]:
    if z1 < z0:
        z0, z1 = z1, z0
    for idx, z in enumerate(range(z0, z1 + 1)):
        yield Placement(Vec3(x, y - 1, z), SUPPORT, component)
        if idx and idx % repeater_stride == 0:
            yield Placement(Vec3(x, y, z), repeater(facing), component)
        else:
            yield Placement(Vec3(x, y, z), DUST, component)


def _bank_trunk(origin: Vec3, spec: MemoryBankSpec, point: Vec3, component: str) -> Iterator[Placement]:
    start, end = origin.z - 2, origin.z + spec.words * spec.word_pitch + 4
    if not isinstance(spec, StaggeredMemoryBankSpec):
        yield from _bus_z(point.x, point.y, start, end, facing="south", component=component)
        return
    # Offset 8 then every 15 blocks visits only phases 2 and 5 mod 6.
    # Both cell faces (phases 3 and 4) must see dust, never a diode.
    refresh = repeater("south")
    for z in range(start, end + 1):
        pos = Vec3(point.x, point.y, z)
        yield Placement(pos.offset(dy=-1), SUPPORT, component)
        yield Placement(pos, refresh if (z - origin.z - 8) % 15 == 0 else DUST, component)


def _staggered_masks(origin: Vec3, spec: StaggeredMemoryBankSpec, cz: int,
                     component: str) -> Iterator[Placement]:
    """Route independent normally high lock and read-mask lines.

    Both external contacts stay at the standard Z. The read bus climbs
    one step behind its inverter. Its powered supports feed the read-mask
    repeaters. Cover the adjacent lower lock dust so the preceding row's
    raised read dust cannot climb down into it. At a diode on either
    line no such diagonal dust connection exists.
    """
    high = redstone_wire(power=15)
    diode = repeater("east", powered=True)
    y = origin.y + spec.cell_y
    last = (spec.word_bits - 1) * spec.bit_pitch
    start = Vec3(origin.x - 3, y, cz + 2)
    yield Placement(start.offset(dy=-1), SUPPORT, component)
    yield Placement(start, redstone_wire(south="up", power=15), component)
    for dx in range(-3, last + 4):
        # Neither refresh can be opposite a tap (2 and 0 mod 3 respectively).
        write_refresh = (dx - 10) % 15 == 0
        read_refresh = (dx - 8) % 15 == 0
        if dx <= last + 2:
            lock = Vec3(origin.x + dx, y, cz - 2)
            yield Placement(lock.offset(dy=-1), SUPPORT, component)
            yield Placement(lock, diode if write_refresh else high, component)
            if not write_refresh and not read_refresh:
                yield Placement(lock.offset(dy=1), SUPPORT, component)
        mask = Vec3(origin.x + dx, y + 1, cz + 3)
        yield Placement(mask.offset(dy=-1), SUPPORT, component)
        yield Placement(mask, diode if read_refresh else high, component)

    for bit in range(spec.word_bits):
        x = origin.x + bit * spec.bit_pitch
        # The stagger puts alternate locks or masks one step farther
        # from the shared rail. Dust, not an extra diode, spans that gap.
        tap = Vec3(x + 2, y, cz - 1) if bit & 1 else Vec3(x + 3, y + 1, cz + 2)
        yield Placement(tap.offset(dy=-1), SUPPORT, component)
        yield Placement(tap, high, component)


def _bus_x(
    x0: int,
    x1: int,
    y: int,
    z: int,
    *,
    facing: str,
    component: str,
    repeater_stride: int = 12,
    initial_powered: bool = False,
    taps: frozenset[int] = frozenset(),
) -> Iterator[Placement]:
    if x1 < x0:
        x0, x1 = x1, x0
    # A repeater refreshes the row bus but cannot also feed a perpendicular
    # lock/mask input. Keep every side tap as dust for all supported pitches.
    refresh = set()
    previous = x0
    while x1 - previous > repeater_stride:
        candidate = previous + repeater_stride
        while candidate in taps and candidate > previous:
            candidate -= 1
        if candidate == previous:
            raise ValueError("row bus has no refresh position between side taps")
        refresh.add(candidate)
        previous = candidate
    for x in range(x0, x1 + 1):
        yield Placement(Vec3(x, y - 1, z), SUPPORT, component)
        if x in refresh:
            yield Placement(Vec3(x, y, z), repeater(facing, powered=initial_powered), component)
        else:
            yield Placement(Vec3(x, y, z), redstone_wire(power=15) if initial_powered else DUST, component)


def _initial_bit(data: bytes | None, word: int, bit: int, word_bits: int) -> int:
    if not data:
        return 0
    absolute_bit = word * word_bits + bit
    byte_index = absolute_bit // 8
    if byte_index >= len(data):
        return 0
    return (data[byte_index] >> (absolute_bit & 7)) & 1


def bank_ports(origin: Vec3, spec: MemoryBankSpec) -> MemoryBankPorts:
    data_in = []
    data_out = []
    for bit in range(spec.word_bits):
        bx = origin.x + bit * spec.bit_pitch
        data_in.append(Vec3(bx, origin.y + spec.data_y, origin.z - 1))
        data_out.append(Vec3(bx + 5, origin.y + spec.read_y, origin.z + spec.words * spec.word_pitch + 4))

    write_select = []
    read_select = []
    for word in range(spec.words):
        cz = origin.z + 3 + word * spec.word_pitch
        write_select.append(Vec3(origin.x - 6, origin.y + spec.cell_y, cz - 2))
        read_select.append(Vec3(origin.x - 6, origin.y + spec.cell_y, cz + 2))

    return MemoryBankPorts(
        tuple(data_in), tuple(data_out), tuple(write_select), tuple(read_select)
    )


def iter_memory_bank(
    origin: Vec3,
    *,
    spec: MemoryBankSpec = MemoryBankSpec(),
    initial: bytes | None = None,
    component: str = "memory-bank",
) -> Iterator[Placement]:
    """Emit a regular writable/readable locked-repeater memory bank.

    Per stored bit:
      * a broadcast data column feeds a two-torch non-inverting riser;
      * an east-facing repeater is the actual locked storage element;
      * the row write line powers a side repeater, locking all non-written rows;
      * a subtract-mode comparator gates reads using an independently inverted
        row-select mask;
      * the selected value rises to a southbound read bus and rear terminal.

    External decode/control logic drives active-high write_select/read_select
    terminals.  Local wall-torch inverters make storage locked/read-masked by
    default, which is important during boot and chunk loading.
    """
    if spec.words <= 0 or spec.word_bits <= 0 or spec.word_bits % 8:
        raise ValueError("memory bank geometry must be positive and byte aligned")
    staggered = isinstance(spec, StaggeredMemoryBankSpec)
    if not staggered and (spec.bit_pitch < 4 or spec.word_pitch < 6):
        raise ValueError("memory bank pitch must isolate neighboring bits and words")
    if spec.cell_y != spec.data_y + 3 or spec.read_y != spec.cell_y + 3:
        raise ValueError("memory bank risers require three blocks between bus planes")
    if initial is not None and len(initial) > spec.bytes:
        raise ValueError("initial image is larger than memory bank")

    oy = origin.y
    x_end = origin.x + (spec.word_bits - 1) * spec.bit_pitch + 5

    # The ordered and column-first streams use identical trunk phases.
    ports = bank_ports(origin, spec)
    for data, read in zip(ports.data_in, ports.data_out, strict=True):
        yield from _bank_trunk(origin, spec, data, component)
        yield from _bank_trunk(origin, spec, read, component)

    for word in range(spec.words):
        cz = origin.z + 3 + word * spec.word_pitch
        write_z = cz - 2
        read_z = cz + 2

        # Active-high external select -> torch inversion -> normally-high
        # lock/mask lines.
        for select_z in (write_z, read_z):
            yield Placement(Vec3(origin.x - 5, oy + spec.cell_y, select_z), SUPPORT, component)
            yield Placement(Vec3(origin.x - 4, oy + spec.cell_y, select_z), WALL_TORCH_E, component)
            if staggered:
                continue
            yield from _bus_x(
                origin.x - 3,
                x_end,
                oy + spec.cell_y,
                select_z,
                facing="east",
                component=component,
                initial_powered=True,
                taps=frozenset(origin.x + bit * spec.bit_pitch + tap
                               for bit in range(spec.word_bits) for tap in (2, 3)),
            )

        if staggered:
            yield from _staggered_masks(origin, spec, cz, component)

        for bit in range(spec.word_bits):
            bx = origin.x + bit * spec.bit_pitch
            cell_z = cz + spec.bit_z_offset(bit)
            bit_value = bool(_initial_bit(initial, word, bit, spec.word_bits))

            # A target makes the N/S data column connect east into this
            # riser without a separate dust branch. The input remains weak
            # power, so the torch pair cannot feed back into the data column.
            yield Placement(Vec3(bx+1,oy+spec.data_y,cell_z),BlockState.of("minecraft:target",power="0"),component)
            yield Placement(Vec3(bx+1,oy+spec.data_y+1,cell_z),TORCH,component)
            yield Placement(Vec3(bx+1,oy+spec.data_y+2,cell_z),SUPPORT,component)
            yield Placement(Vec3(bx+1,oy+spec.data_y+3,cell_z),TORCH_OFF,component)

            # Storage repeater.  It is initialized locked and with the requested
            # powered state so flash/RAM images can be preloaded directly.
            yield Placement(Vec3(bx + 2, oy + spec.cell_y - 1, cell_z), SUPPORT, component)
            yield Placement(
                Vec3(bx + 2, oy + spec.cell_y, cell_z),
                repeater("east", powered=bit_value, locked=True),
                component,
            )

            # Side lock repeater: write mask line -> south into storage.
            yield Placement(Vec3(bx + 2, oy + spec.cell_y - 1, cell_z - 1), SUPPORT, component)
            yield Placement(
                Vec3(bx + 2, oy + spec.cell_y, cell_z - 1),
                repeater("south", powered=True),
                component,
            )

            # Subtract comparator gates read value.  Side input is normally 15
            # (masked); selected row drops it to zero.
            yield Placement(Vec3(bx + 3, oy + spec.cell_y - 1, cell_z), SUPPORT, component)
            yield Placement(
                Vec3(bx + 3, oy + spec.cell_y, cell_z),
                comparator("east"),
                component,
            )
            yield Placement(Vec3(bx + 3, oy + spec.cell_y - 1, cell_z + 1), SUPPORT, component)
            yield Placement(
                Vec3(bx + 3, oy + spec.cell_y, cell_z + 1),
                repeater("north", powered=True),
                component,
            )

            # The comparator directly powers the read riser. This directed input
            # cannot backfeed its rear storage input and avoids two blocks per
            # bit; the read trunk overlaps the next bit only in X, on a
            # separate Y plane. The next input column runs below the read riser.
            yield from _same_polarity_riser(
                bx + 4, oy + spec.cell_y, cell_z, component=component
            )

    # Port marker supports (actual redstone terminal dust is supplied by buses).
    for p in (*ports.write_select, *ports.read_select):
        yield Placement(Vec3(p.x, p.y - 1, p.z), SUPPORT, component)
        yield Placement(p, DUST, component)


@dataclass(frozen=True)
class MemoryFabricSpec:
    total_bytes: int
    bank: MemoryBankSpec = MemoryBankSpec()
    banks_per_row: int = 16
    bank_gap_x: int = 192
    bank_gap_z: int = 128

    @property
    def bank_count(self) -> int:
        if self.bank.word_bits <= 0 or self.bank.word_bits % 8 or self.bank.words <= 0:
            raise ValueError("memory fabric banks need whole-byte words")
        if self.total_bytes <= 0 or self.total_bytes % (self.bank.word_bits // 8):
            raise ValueError("memory size must contain a positive whole number of words")
        return (self.total_bytes + self.bank.bytes - 1) // self.bank.bytes

    def bank_spec(self, index: int) -> MemoryBankSpec:
        """Literal bank geometry, including an exact shorter final bank."""
        if not 0 <= index < self.bank_count:
            raise IndexError("bank index outside physical capacity")
        remaining = self.total_bytes - index * self.bank.bytes
        words = min(self.bank.bytes, remaining) // (self.bank.word_bits // 8)
        return self.bank if words == self.bank.words else replace(self.bank, words=words)


def iter_memory_fabric(
    origin: Vec3,
    *,
    fabric: MemoryFabricSpec,
    initial: bytes | None = None,
    component: str = "memory",
) -> Iterator[Placement]:
    count = fabric.bank_count
    if initial is not None and len(initial) > fabric.total_bytes:
        raise ValueError("initial image exceeds fabric capacity")

    for bank_index in range(count):
        bank_spec = fabric.bank_spec(bank_index)
        grid_x = bank_index % fabric.banks_per_row
        grid_z = bank_index // fabric.banks_per_row
        bank_origin = Vec3(
            origin.x + grid_x * (fabric.bank.width + fabric.bank_gap_x),
            origin.y,
            origin.z + grid_z * (fabric.bank.depth + fabric.bank_gap_z),
        )
        start = bank_index * fabric.bank.bytes
        bank_data = None if initial is None else initial[start:start + bank_spec.bytes]
        yield from iter_memory_bank(
            bank_origin,
            spec=bank_spec,
            initial=bank_data,
            component=f"{component}-bank-{bank_index:03d}",
        )
