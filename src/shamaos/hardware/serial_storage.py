"""An eight-byte recirculating line and a bounded cache traffic experiment.

This is a physical serial line, not a substitute for a random-access port.
The cache policy below quantifies traffic separately from the literal circuit.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator

from ..model import Placement, Vec3
from .memory import DUST, SUPPORT, WALL_TORCH_E, comparator, redstone_wire, repeater


LINE_BYTES = 8
LINE_BITS = LINE_BYTES * 8
PHASE_TICKS = 14


def _cell(pos, block, component):
    yield Placement(pos.offset(dy=-1), SUPPORT, component)
    yield Placement(pos, block, component)


@dataclass(frozen=True)
class SerialLine:
    """Shift a selected line using two non-overlapping unlock phases.

    Assert sample, release it, assert advance, release it. The first set of
    locked repeaters captures the previous bit. The second set commits the
    captured bit. With clear and set low the final bit recirculates. Pulsing
    either replacement input writes the position leaving the line.
    """

    origin: Vec3
    initial: bytes = bytes(LINE_BYTES)

    def __post_init__(self):
        if type(self.initial) is not bytes or len(self.initial) != LINE_BYTES:
            raise ValueError("a physical serial line contains exactly eight bytes")
        if not -63 <= self.origin.y <= 307:
            raise ValueError("serial line exceeds the Java routing envelope")

    @property
    def inputs(self) -> dict[str, Vec3]:
        return {"sample": self.origin.offset(-6, 0, -2), "advance": self.origin.offset(-6, 0, 2),
                "clear": self.origin.offset(-13, 0, 2), "set": self.origin.offset(-12, 0, -2)}

    @property
    def serial_out(self) -> Vec3:
        return self.origin.offset(dx=2 * LINE_BITS)

    @property
    def storage(self) -> tuple[Vec3, ...]:
        # The byte stream leaves least significant bit first.
        return tuple(self.origin.offset(dx=2 * LINE_BITS - 1 - 2*i) for i in range(LINE_BITS))

    def iter_placements(self, component="serial-line") -> Iterator[Placement]:
        at = self.origin.offset
        high = redstone_wire(power=15)
        for z, first in ((-2, 9), (2, 10)):
            yield from _cell(at(-6, 0, z), DUST, component)
            yield Placement(at(-5, 0, z), SUPPORT, component)
            yield Placement(at(-4, 0, z), WALL_TORCH_E, component)
            for x in range(-3, 2*LINE_BITS):
                refresh = (x - first) % 14 == 0
                yield from _cell(at(x, 0, z), repeater("east", powered=True) if refresh else high, component)
        data = int.from_bytes(self.initial, "little")
        for index, point in enumerate(self.storage):
            bit = bool(data >> index & 1)
            for position in (point.offset(dx=-1), point):
                yield from _cell(position, repeater("east", locked=True, powered=bit), component)
            yield from _cell(point.offset(-1, 0, -1), repeater("south", powered=True), component)
            yield from _cell(point.offset(dz=1), repeater("north", powered=True), component)

        # The feedback loop stays two clear blocks away from the lock lines.
        edge = 2 * LINE_BITS
        for x in range(edge, edge + 5):
            yield from _cell(at(dx=x), repeater("east") if x == edge + 1 else DUST, component)
        for z in range(-1, -6, -1):
            yield from _cell(at(edge + 4, 0, z), repeater("north") if z == -3 else DUST, component)
        for x in range(edge + 4, -15, -1):
            refresh = (edge + 1 - x) % 14 == 0
            yield from _cell(at(x, 0, -6), repeater("west") if refresh else DUST, component)
        for z in range(-5, 1):
            yield from _cell(at(-14, 0, z), repeater("south") if z == -3 else DUST, component)
        # Suppress or override only the returning bit. These two write
        # controls are one-hot, and are both inactive during every read.
        yield from _cell(at(-13, 0, 0), comparator("east"), component)
        yield from _cell(at(-13, 0, 1), repeater("north"), component)
        yield from _cell(at(-12, 0, -1), repeater("south"), component)
        for name in ("clear", "set"):
            yield from _cell(self.inputs[name], DUST, component)
        for x in range(-12, 0):
            yield from _cell(at(dx=x), repeater("east") if x == -9 else DUST, component)


def line_phases(replacement: int | None = None) -> tuple[dict[str, bool], ...]:
    """One bit transfer, with a full release interval between the strobes."""
    if replacement is not None and (type(replacement) is not int or replacement not in (0, 1)):
        raise ValueError("serial replacement must be one bit or None to circulate")
    return tuple(dict(sample=i == 0, advance=i == 2, clear=replacement == 0, set=replacement == 1)
                 for i in range(4))


def serial_cache_bank():
    """Eight lines of two 32-bit words, with the same physical read/write guard."""
    from .stack_bank import place_stack_bank
    return place_stack_bank(words=16, staggered=True)


class SerialCacheTraffic:
    """Traffic model of eight fully associative, write-through lines.

    No model values enter the generator. Each miss and every write performs
    a complete circulation to restore the canonical bit position. Writes can
    replace a bit while shifting out the old bit, including on a cache miss.
    This is optimistic about tag, decode, RAM and serial conversion latency.
    """

    def __init__(self, backing: bytes):
        if type(backing) is not bytes or not backing or len(backing) % LINE_BYTES:
            raise ValueError("the serial backing image must consist of complete lines")
        self._lines = [int.from_bytes(backing[i:i+LINE_BYTES], "little")
                       for i in range(0, len(backing), LINE_BYTES)]
        self._resident = {}
        self.hits = self.misses = self.transfers = 0

    def access(self, address: int, *, write: int | None = None, byte_mask: int = 15) -> int:
        """Access one aligned byte address. Return the resulting 32-bit word."""
        if (type(address) is not int or address % 4 or not 0 <= address < len(self._lines)*LINE_BYTES
                or type(byte_mask) is not int or not 0 <= byte_mask <= 15
                or write is not None and (type(write) is not int or not 0 <= write < 1 << 32)):
            raise ValueError("invalid address or data for a serial cache trial")
        tag, offset = divmod(address, LINE_BYTES)
        resident = self._resident.pop(tag, None)
        if resident is None:
            self.misses += 1
        else:
            self.hits += 1
        if resident is None or write is not None:
            line = self._lines[tag]
            mask = sum(255 << (8 * lane) for lane in range(4) if byte_mask >> lane & 1)
            for position in range(LINE_BITS):
                index = position - 8 * offset
                bit = line & 1
                if write is not None and 0 <= index < 32 and mask >> index & 1:
                    bit = write >> index & 1
                line = (line >> 1) | (bit << (LINE_BITS - 1))
            self._lines[tag] = resident = line
            self.transfers += 1
        if len(self._resident) == 8:
            del self._resident[next(iter(self._resident))]
        self._resident[tag] = resident
        return (resident >> (8 * offset)) & 0xFFFFFFFF

    def image(self):
        return b"".join(value.to_bytes(LINE_BYTES, "little") for value in self._lines)

    def report(self):
        shifts = self.transfers * LINE_BITS
        return dict(hits=self.hits, misses=self.misses, line_transfers=self.transfers, shifts=shifts,
                    serial_ticks=shifts * len(line_phases()) * PHASE_TICKS)


def serial_storage_report() -> dict:
    """Compare equal backing capacity and explicitly charge the payload cache."""
    capacity = 4096
    line = SerialLine(Vec3(32, 8, 16))
    blocks = {b.pos: b.block for b in line.iter_placements()}
    cache = serial_cache_bank()
    profiles = {}
    for name, accesses in (
        ("resident", [(4*i, None) for _ in range(2) for i in range(16)]),
        ("sequential", [(4*i, None) for i in range(32)]),
        ("thrashing", [(8*(i % 9), None) for i in range(32)]),
        ("write_through", [(4*(i % 2), i) for i in range(32)]),
    ):
        trace = SerialCacheTraffic(bytes(capacity))
        for address, write in accesses:
            trace.access(address, write=write)
        profiles[name] = trace.report()
    lines = capacity // LINE_BYTES
    bits = (lines - 1).bit_length()
    return dict(backing_bytes=capacity, backing_lines=lines, line_bytes=LINE_BYTES,
                line_nonair_blocks=len(blocks), line_inputs=tuple(line.inputs), serial_outputs=1,
                line_size=[max(getattr(p,k) for p in blocks) - min(getattr(p,k) for p in blocks) + 1
                           for k in "xyz"],
                payload_cache_bytes=cache.fabric.total_bytes, cache_ways=8, tag_bits_per_line=bits,
                cache_tag_valid_rank_bits=8 * (bits + 1 + 3), cache_payload_blocks=cache.literal_blocks,
                known_payload_blocks=lines * len(blocks) + cache.literal_blocks,
                phase_ticks=PHASE_TICKS, phases_per_shift=len(line_phases()),
                serial_ticks_per_miss=PHASE_TICKS * len(line_phases()) * LINE_BITS,
                traffic=profiles, immediate_parallel_miss=False, connected=False, selected=False,
                reason="A miss or write shifts 64 bits before the canonical line position is restored.",
                missing_costs=["line-select wiring", "clock control", "serial conversion", "tags and LRU logic"],
                scope="Physical line and payload cache, traffic model only for replacement and transfers.")
